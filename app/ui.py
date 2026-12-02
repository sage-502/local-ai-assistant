"""데스크톱 채팅 화면 (PySide6)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import math

from PySide6.QtCore import QSize, QThread, QTimer, Qt, Signal
import html
import re

from PySide6.QtGui import QAction, QColor, QFont, QFontDatabase, QFontMetrics, QKeyEvent, QKeySequence, QShortcut, QTextDocument
from PySide6.QtWidgets import QGraphicsOpacityEffect
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QFontComboBox,
    QKeySequenceEdit,
    QRadioButton,
    QTabWidget,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSystemTrayIcon,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from datetime import datetime, timedelta

from . import agent, clock, files, hotkey, memory, persona, quick, reminders, routines, style, system, tts, voice, web
from .routine_ui import RoutineDialog
from . import notify_ui
from . import calendar_store as cal
from .calendar_ui import CalendarDialog
from .mini_ui import MiniWindow
from .ollama_client import OllamaClient, OllamaError, split_thinking
from .storage import Storage

# ---------------------------------------------------------------- 백그라운드 작업
class ChatWorker(QThread):
    chunk = Signal(str, str)  # kind, text
    failed = Signal(str)
    done = Signal(str)  # 최종 답변 전체
    calendar_changed = Signal(list)  # 이번 메시지로 실제로 바뀐 캘린더 항목 요약

    def __init__(self, client: OllamaClient, model: str, messages: list[dict], options: dict, think: bool,
                 calendar_db: Path | None = None, plan_message: str = "",
                 web_enabled: bool = False, weather_place: str = "서울"):
        super().__init__()
        self.client, self.model, self.messages = client, model, messages
        self.options, self.think = options, think
        self.calendar_db, self.plan_message = calendar_db, plan_message
        self.web_enabled, self.weather_place = web_enabled, weather_place
        self.changes: list[str] = []
        self.footers: list[str] = []  # 답 아래에 붙일 줄 (🌐 출처 등)
        self._stop = False

    def stop(self):
        self._stop = True

    def _prepare_calendar(self) -> str | None:
        """캘린더 관련 메시지면 판단·실행해서 코드가 만든 답을 돌려준다.
        아니면 None을 돌려주고, 대화 모델이 볼 수 있게 캘린더 요약을 시스템 프롬프트에 붙인다."""
        store = cal.CalendarStore(self.calendar_db)  # 이 스레드 전용 연결
        try:
            if self.plan_message and agent.might_be_calendar(self.plan_message):
                self.chunk.emit("thinking", "")  # 판단하는 동안 "생각하는 중…" 표시
                try:
                    actions = agent.quick_read(self.plan_message)  # 단순 조회면 모델 없이
                    if actions is None:
                        actions = agent.plan(self.client, self.model, store, self.plan_message, self.messages[1:-1])
                    self.changes, views = agent.apply(store, actions, self.plan_message)
                except Exception as e:  # 판단이 실패해도 대화는 계속한다
                    print("캘린더 판단 실패:", e)
                    views = []
                if self.changes:
                    self.calendar_changed.emit(self.changes)
                answer = agent.reply(self.changes, views)
                if answer:
                    return answer
            extra = "\n\n" + store.snapshot() + "\n\n" + agent.CHAT_CONTEXT
        finally:
            store.close()
        self.messages = [dict(self.messages[0], content=self.messages[0]["content"] + extra)] + self.messages[1:]
        return None

    def _fit_context(self):
        """기억 길이(num_ctx)를 바꾸면 모델을 다시 불러와서 느려진다. 그래서 대화가 길어지면
        오래된 메시지부터 빼서 맞추고, 그래도 안 들어갈 때(큰 첨부 파일)만 기억 길이를 늘린다."""
        base = self.options["num_ctx"]
        tokens = lambda ms: sum(files.estimate_tokens(m["content"]) for m in ms) + 1024  # 답 쓸 자리
        while tokens(self.messages) > base and len(self.messages) > 2:
            del self.messages[1]  # 시스템 다음의 가장 오래된 메시지
        need = tokens(self.messages)
        if need > base:
            self.options = dict(self.options, num_ctx=min(((need + 1023) // 1024) * 1024, 32768))

    def _web(self) -> str | None:
        """날씨면 코드가 바로 답하고(None 아님), 검색이면 결과를 시스템 프롬프트에 붙인다."""
        msg = self.plan_message
        if web.wants_weather(msg):
            self.chunk.emit("status", "🌐 날씨 가져오는 중…")
            try:
                w = web.weather(msg, self.weather_place)
            except web.WebError as e:
                return f"⚠ {e}"
            self.footers.append(f"🌐 Open-Meteo 날씨 정보예요 (지역: {w.place}). 기본 지역은 ⚙ 설정에서 바꿀 수 있어요.")
            return w.text
        if web.wants_search(msg):
            query = web.search_query(msg)
            self.chunk.emit("status", f"🌐 '{query}' 검색하는 중…")
            try:
                results = web.search(query)
            except web.WebError as e:
                return f"⚠ {e}"
            self.messages = [dict(self.messages[0], content=self.messages[0]["content"] + "\n\n" + web.search_context(query, results))] + self.messages[1:]
            self.footers += web.sources(results)
        return None

    def _answer_now(self, answer: str):
        self.chunk.emit("content", answer)
        self.done.emit(answer)

    def run(self):
        parts: list[str] = []
        try:
            if self.calendar_db and self.plan_message:
                answer = reminders.handle(self.plan_message, self.calendar_db)  # 알림 예약·목록·취소 (모델 없이)
                if answer:
                    self._answer_now(answer)
                    return
            if self.web_enabled and self.plan_message and web.wants_weather(self.plan_message):
                self._answer_now(self._web())  # 날씨는 캘린더 판단 없이 바로
                return
            if self.calendar_db:
                answer = self._prepare_calendar()
                if answer:
                    self._answer_now(answer)
                    return
            if self.web_enabled and self.plan_message:
                answer = self._web()
                if answer:
                    self._answer_now(answer)
                    return
            self._fit_context()
            for kind, text in self.client.chat_stream(self.model, self.messages, self.options, self.think):
                if self._stop:
                    break
                if kind == "content":
                    parts.append(text)
                self.chunk.emit(kind, text)
        except OllamaError as e:
            self.failed.emit(str(e))
            return
        except Exception as e:  # 예상 못한 오류도 화면에 보여준다
            self.failed.emit(f"{type(e).__name__}: {e}")
            return
        self.done.emit("".join(parts))


class RoutineWorker(QThread):
    ready = Signal(object, str, bool)  # 반복 작업, 알릴 글, 테스트 실행인지

    def __init__(self, r, db_path: Path, settings: dict, test: bool):
        super().__init__()
        self.r, self.db_path, self.settings, self.test = r, db_path, settings, test

    def run(self):
        weather_text = None
        if self.r.content == "briefing" and self.r.weather and self.settings.get("web_enabled"):
            try:
                weather_text = web.weather("오늘 날씨", self.settings.get("weather_place") or "서울").text
            except web.WebError:
                weather_text = None
        store = cal.CalendarStore(self.db_path)
        try:
            text = routines.compose(self.r, store, datetime.now(), self.settings.get("user_nickname", ""), weather_text)
        finally:
            store.close()
        self.ready.emit(self.r, text, self.test)


class TranscribeWorker(QThread):
    """녹음된 오디오를 글자로 바꾼다. audio가 None이면 모델만 미리 불러온다."""

    text_ready = Signal(str)
    failed = Signal(str)

    def __init__(self, transcriber: voice.Transcriber, audio=None):
        super().__init__()
        self.transcriber, self.audio = transcriber, audio

    def run(self):
        try:
            if self.audio is None:
                self.transcriber.load()
                return
            self.text_ready.emit(self.transcriber.transcribe(self.audio))
        except Exception as e:
            self.failed.emit(f"{type(e).__name__}: {e}")


class MemoryWorker(QThread):
    """사용자 메시지에서 기억할 사실을 뽑는다 (답변이 끝난 뒤 백그라운드에서)."""

    result = Signal(list, list)  # 새 사실들, 지울 기억 번호들

    def __init__(self, client: OllamaClient, model: str, message: str, existing: list[tuple[int, str]]):
        super().__init__()
        self.client, self.model, self.message, self.existing = client, model, message, existing

    def run(self):
        try:
            facts, outdated = memory.extract(self.client, self.model, self.message, self.existing)
        except Exception:
            return  # 기억 추출 실패는 대화에 영향을 주지 않는다
        self.result.emit(facts, outdated)


class MemoryDialog(QDialog):
    """기억 보기, 추가, 수정, 삭제."""

    def __init__(self, storage: Storage, parent=None):
        super().__init__(parent)
        self.storage = storage
        self.setWindowTitle("🧠 나에 대한 기억")
        self.resize(560, 440)
        lay = QVBoxLayout(self)
        info = QLabel("비서가 대화에서 기억한 내용이에요. 더블클릭하면 수정할 수 있어요.\n이 내용은 PC 안에만 저장돼요.")
        info.setStyleSheet(f"color: {style.P['muted']};")
        lay.addWidget(info)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.itemDoubleClicked.connect(self.edit)
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        for text, fn in (("추가", self.add), ("수정", self.edit), ("삭제", self.delete), ("모두 삭제", self.clear_all)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        close = QPushButton("닫기")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        self.reload()

    def reload(self):
        self.list.clear()
        for m in self.storage.list_memories():
            it = QListWidgetItem(m["content"])
            it.setData(Qt.UserRole, m["id"])
            self.list.addItem(it)
        if not self.list.count():
            it = QListWidgetItem("(아직 기억한 내용이 없어요)")
            it.setFlags(Qt.NoItemFlags)
            self.list.addItem(it)

    def _current(self):
        it = self.list.currentItem()
        return it if it and it.data(Qt.UserRole) is not None else None

    def add(self):
        text, ok = QInputDialog.getText(self, "기억 추가", "기억할 내용:", text="사용자는 ")
        if ok and text.strip():
            self.storage.add_memory(text.strip())
            self.reload()

    def edit(self, *_):
        it = self._current()
        if not it:
            return
        text, ok = QInputDialog.getText(self, "기억 수정", "내용:", text=it.text())
        if ok and text.strip():
            self.storage.update_memory(it.data(Qt.UserRole), text.strip())
            self.reload()

    def delete(self):
        it = self._current()
        if it:
            self.storage.delete_memory(it.data(Qt.UserRole))
            self.reload()

    def clear_all(self):
        mems = self.storage.list_memories()
        if not mems:
            return
        if QMessageBox.question(self, "모두 삭제", f"기억 {len(mems)}개를 모두 지울까요?\n되돌릴 수 없어요.") == QMessageBox.Yes:
            for m in mems:
                self.storage.delete_memory(m["id"])
            self.reload()


# ---------------------------------------------------------------- 위젯
class Bubble(QFrame):
    """말풍선. 폭은 내용에 맞추되 max_width를 넘지 않는다."""

    speak_requested = Signal(object)
    PAD_X = 14

    def __init__(self, role: str, text: str = "", max_width: int = 600):
        super().__init__()
        self.raw = ""
        self.role = role
        self.max_width = max_width
        self.speaking = False
        self.speak_btn = None
        self.setObjectName("userBubble" if role == "user" else "assistantBubble")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(self.PAD_X, 10, self.PAD_X, 10)
        lay.setSpacing(2)
        self.label = QLabel()
        self.label.setFont(style.font())
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.RichText)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        self.label.setOpenExternalLinks(True)
        lay.addWidget(self.label)
        if role == "assistant":
            # 읽기 버튼은 평소엔 투명, 말풍선에 마우스를 올리거나 읽는 중일 때만 보인다
            self.speak_btn = QPushButton(objectName="speak")
            self.speak_btn.setCursor(Qt.PointingHandCursor)
            self.speak_btn.setToolTip("소리 내어 읽기")
            style.set_icon(self.speak_btn, "volume", "muted", 14)
            self.speak_btn.clicked.connect(lambda: self.speak_requested.emit(self))
            self.speak_btn.setFixedSize(26, 26)
            self._fade = QGraphicsOpacityEffect(self.speak_btn)
            self._fade.setOpacity(0.0)
            self.speak_btn.setGraphicsEffect(self._fade)
            self.speak_btn.installEventFilter(self)  # 버튼 위에 마우스가 있어도 보이게
            # 버튼은 말풍선 밖(옆)에 둔다 → ChatView.add가 같은 줄에 붙인다
        self.set_text(text)

    def eventFilter(self, obj, e):
        if obj is self.speak_btn and e.type() in (e.Type.Enter, e.Type.Leave):
            self._fade.setOpacity(1.0 if e.type() == e.Type.Enter or self.speaking or self.underMouse() else 0.0)
        return False

    def set_text(self, text: str):
        self.raw = text
        self.label.setText(style.to_html(text) if text else f'<span style="color:{style.P["muted"]};">…</span>')
        self._fit()

    def restyle(self):
        """테마가 바뀌었을 때: 글꼴과 (테마 색이 들어간) HTML을 다시 만든다."""
        self.label.setFont(style.font())
        self.set_text(self.raw)

    def set_max_width(self, w: int):
        if w != self.max_width:
            self.max_width = w
            self._fit()

    def _fit(self):
        """글 길이에 맞는 폭: 줄바꿈 없이 그렸을 때의 폭과 최대 폭 중 작은 쪽."""
        doc = QTextDocument()
        doc.setDefaultFont(self.label.font())
        doc.setDocumentMargin(0)
        doc.setHtml(self.label.text())
        inner_max = self.max_width - self.PAD_X * 2
        ideal = math.ceil(doc.idealWidth()) + 4
        # 코드 상자는 '가득 채우기' 표라서 위 계산에선 가장 좁게 잡힌다 → 코드 줄 길이를 따로 잰다
        if "<pre" in self.label.text():
            mono = QFont("Consolas")
            mono.setPixelSize(style.T.size - 2)
            fm = QFontMetrics(mono)
            code = re.findall(r"<pre[^>]*>(.*?)</pre>", self.label.text(), re.S)
            longest = max((fm.horizontalAdvance(html.unescape(re.sub(r"<[^>]+>", "", line)))
                           for block in code for line in block.split("\n")), default=0)
            ideal = max(ideal, longest + 24)  # 상자 안쪽 여백
        width = min(ideal, inner_max)
        self.label.setFixedWidth(max(width, 24))

    def set_speakable(self, on: bool):
        if self.speak_btn:
            self.speak_btn.setVisible(on)

    def set_speaking(self, on: bool):
        if self.speak_btn:
            self.speaking = on
            style.set_icon(self.speak_btn, "stop" if on else "volume", "accent" if on else "muted", 14)
            self.speak_btn.setToolTip("읽기 멈추기" if on else "소리 내어 읽기")
            self._fade.setOpacity(1.0 if on or self.underMouse() else 0.0)

    def enterEvent(self, e):
        if self.speak_btn:
            self._fade.setOpacity(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):
        if self.speak_btn and not self.speaking:
            self._fade.setOpacity(0.0)
        super().leaveEvent(e)


class ChatView(QScrollArea):
    speak_requested = Signal(object)
    COLUMN = 820  # 넓은 창에서도 대화 줄이 너무 길어지지 않게 가운데 기둥 폭

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("chatArea")
        self.vbox = QVBoxLayout(inner)
        self.vbox.setSpacing(14)
        self.vbox.addStretch(1)
        self.setWidget(inner)
        self.verticalScrollBar().rangeChanged.connect(self._maybe_scroll)
        self._follow = True
        self.compact = False
        self.bubbles: list[Bubble] = []
        self._layout_margins()

    def set_compact(self, compact: bool):
        self.compact = compact
        self.vbox.setSpacing(8 if compact else 14)
        self._layout_margins()

    def _layout_margins(self):
        w = self.viewport().width()
        side = 10 if self.compact else max(24, (w - self.COLUMN) // 2)
        self.vbox.setContentsMargins(side, 8 if self.compact else 20, side, 8 if self.compact else 20)
        for b in self.bubbles:
            b.set_max_width(self._bubble_max(b.role))

    def _bubble_max(self, role: str) -> int:
        col = min(self.viewport().width(), self.COLUMN) - (20 if self.compact else 48)
        return max(160, int(col * (0.85 if role == "user" else 0.92)) - (0 if role == "user" else 30))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._layout_margins()

    def clear(self):
        self.bubbles.clear()
        while self.vbox.count() > 1:
            w = self.vbox.takeAt(0).widget()
            if w:
                w.hide()  # 지워지기를 기다리는 동안 잠깐 겹쳐 보이지 않게
                w.deleteLater()

    def add(self, role: str, text: str = "") -> Bubble:
        if role == "user":
            text = files.display_text(text)
        bubble = Bubble(role, text, self._bubble_max(role))
        bubble.speak_requested.connect(self.speak_requested)
        bubble.destroyed.connect(lambda *_, b=bubble: self.bubbles.remove(b) if b in self.bubbles else None)
        self.bubbles.append(bubble)
        row = QHBoxLayout()
        holder = QWidget()
        holder.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        if role == "user":
            row.addStretch(1)
            row.addWidget(bubble)
        else:
            row.addWidget(bubble)
            if bubble.speak_btn:
                row.addWidget(bubble.speak_btn, 0, Qt.AlignBottom)
            row.addStretch(1)
        self.vbox.insertWidget(self.vbox.count() - 1, holder)
        self._follow = True
        return bubble

    def show_placeholder(self, text: str):
        lbl = QLabel(text, objectName="placeholder")
        lbl.setAlignment(Qt.AlignCenter)
        self.vbox.insertWidget(self.vbox.count() - 1, lbl)

    def restyle(self):
        for b in self.bubbles:
            b.restyle()

    def _maybe_scroll(self, _min, maximum):
        if self._follow:
            self.verticalScrollBar().setValue(maximum)


class InputBox(QPlainTextEdit):
    submitted = Signal()
    files_dropped = Signal(list)

    def canInsertFromMimeData(self, source):
        return source.hasUrls() or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        if source.hasUrls():
            self.files_dropped.emit([u.toLocalFile() for u in source.urls() if u.isLocalFile()])
            return
        super().insertFromMimeData(source)

    def keyPressEvent(self, e: QKeyEvent):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and not (e.modifiers() & Qt.ShiftModifier):
            self.submitted.emit()
            return
        super().keyPressEvent(e)


class SettingsDialog(QDialog):
    def __init__(self, settings: dict, parent=None, voices: list[str] | None = None,
                 models: list[str] | None = None, refresh=None):
        super().__init__(parent)
        self.setWindowTitle("설정")
        self.resize(600, 520)
        general = QWidget()
        form = QFormLayout(general)
        # 대화 모델 (예전엔 위쪽 막대에 있었다)
        self.model = QComboBox()
        self._refresh = refresh
        self._fill_models(models or [], settings.get("model", ""))
        model_row = QHBoxLayout()
        model_row.addWidget(self.model, 1)
        refresh_btn = QPushButton("새로고침")
        refresh_btn.setToolTip("Ollama에 새로 받은 모델 목록 다시 읽기")
        refresh_btn.clicked.connect(self._on_refresh)
        model_row.addWidget(refresh_btn)
        self.host = QLineEdit(settings["host"])
        self.user_nickname = QLineEdit(settings.get("user_nickname", ""))
        self.user_nickname.setPlaceholderText("비서가 나를 부르는 이름 (예: 지은, 대장님)")
        self.user_nickname.setMaxLength(12)
        self.assistant_name = QLineEdit(settings.get("assistant_name", ""))
        self.assistant_name.setPlaceholderText(f"비워두면 '{persona.DEFAULT_ASSISTANT}' (예: 루나)")
        self.assistant_name.setMaxLength(12)
        self.system = QPlainTextEdit(settings["system_prompt"])
        self.temp = QDoubleSpinBox()
        self.temp.setRange(0.0, 2.0)
        self.temp.setSingleStep(0.1)
        self.temp.setValue(float(settings["temperature"]))
        self.ctx = QSpinBox()
        self.ctx.setRange(1024, 131072)
        self.ctx.setSingleStep(1024)
        self.ctx.setValue(int(settings["num_ctx"]))
        self.think = QCheckBox("모델이 답하기 전에 생각하게 하기 (더 정확하지만 느림)")
        self.think.setChecked(bool(settings["think"]))
        self.auto_memory = QCheckBox("대화에서 나에 대한 사실을 자동으로 기억하기")
        self.auto_memory.setChecked(bool(settings["auto_memory"]))
        self.voice_auto_send = QCheckBox("음성 입력이 끝나면 바로 보내기")
        self.voice_auto_send.setChecked(bool(settings["voice_auto_send"]))
        self.tts_voice = QComboBox()
        self.tts_voice.addItems(voices or ["(사용할 수 있는 목소리 없음)"])
        if settings.get("tts_voice") in (voices or []):
            self.tts_voice.setCurrentText(settings["tts_voice"])
        self.tts_voice.setEnabled(bool(voices))
        self.tts_rate = QSpinBox()
        self.tts_rate.setRange(-10, 10)
        self.tts_rate.setValue(int(settings["tts_rate"]))
        self.tts_rate.setToolTip("-10 아주 느리게, 0 보통, 10 아주 빠르게")
        self.web_enabled = QCheckBox("날씨·웹 검색 사용 (검색어와 지역만 인터넷으로 나가요)")
        self.web_enabled.setChecked(bool(settings.get("web_enabled", True)))
        self.weather_place = QLineEdit(settings.get("weather_place", "서울"))
        self.weather_place.setPlaceholderText("예: 서울, 부산, 제주")
        self.close_to_tray = QCheckBox("창을 닫아도 트레이에서 계속 실행 (반복 알림을 받으려면 켜 두세요)")
        self.close_to_tray.setChecked(bool(settings.get("close_to_tray")))
        self.autostart = QCheckBox("윈도우를 켜면 앱 자동 실행")
        self.autostart.setChecked(system.is_autostart())
        self.hotkey = QKeySequenceEdit(QKeySequence(settings.get("global_hotkey") or ""))
        self.hotkey.setMaximumSequenceLength(1)
        self.hotkey.setClearButtonEnabled(True)
        self.hotkey.setToolTip("칸을 누르고 원하는 조합(Ctrl·Alt·Shift·Win + 키)을 누르세요. 지우면 꺼져요.")
        self.clipboard_bar = QCheckBox("복사한 글이 있으면 요약·번역·다듬기 버튼 보여주기")
        self.clipboard_bar.setChecked(bool(settings.get("clipboard_bar", True)))
        form.addRow("대화 모델", model_row)
        form.addRow("내 닉네임", self.user_nickname)
        form.addRow("비서 이름", self.assistant_name)
        form.addRow("비서 성격 (시스템 프롬프트)", self.system)
        form.addRow("창의성 (temperature)", self.temp)
        form.addRow("기억 길이 (num_ctx)", self.ctx)
        form.addRow("", self.think)
        form.addRow("", self.auto_memory)
        form.addRow("", self.voice_auto_send)
        form.addRow("읽어주는 목소리", self.tts_voice)
        form.addRow("읽는 속도 (-10 ~ 10)", self.tts_rate)
        form.addRow("", self.web_enabled)
        form.addRow("날씨 기본 지역", self.weather_place)
        form.addRow("", self.close_to_tray)
        form.addRow("", self.autostart)
        form.addRow("비서 부르기 단축키", self.hotkey)
        form.addRow("", self.clipboard_bar)
        form.addRow("Ollama 주소", self.host)

        tabs = QTabWidget()
        tabs.addTab(general, "일반")
        tabs.addTab(self._build_theme_tab(settings), "테마")
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("저장")
        buttons.button(QDialogButtonBox.Cancel).setText("취소")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer = QVBoxLayout(self)
        outer.addWidget(tabs)
        outer.addWidget(buttons)

    # ---- 테마 탭 ----
    def _build_theme_tab(self, settings: dict) -> QWidget:
        th = style.Theme.from_settings(settings)
        w = QWidget()
        form = QFormLayout(w)
        form.setVerticalSpacing(12)

        mode_row = QHBoxLayout()
        self.mode_light = QRadioButton("밝게")
        self.mode_dark = QRadioButton("어둡게")
        (self.mode_dark if th.mode == "dark" else self.mode_light).setChecked(True)
        mode_row.addWidget(self.mode_light)
        mode_row.addWidget(self.mode_dark)
        mode_row.addStretch(1)
        form.addRow("화면 모드", mode_row)

        # 강조 색: 견본 + 직접 고르기
        self.accent = th.accent
        accent_row = QHBoxLayout()
        accent_row.setSpacing(8)
        self.accent_group = QButtonGroup(self)
        for name, hexv in style.ACCENTS.items():
            b = QPushButton()
            b.setCheckable(True)
            b.setFixedSize(28, 28)
            b.setToolTip(name)
            b.setCursor(Qt.PointingHandCursor)
            b.setProperty("hex", hexv)
            b.setStyleSheet(self._swatch_qss(hexv))
            self.accent_group.addButton(b)
            accent_row.addWidget(b)
            if hexv.lower() == th.accent.lower():
                b.setChecked(True)
        self.accent_group.buttonClicked.connect(lambda b: self._set_accent(b.property("hex"), from_swatch=True))
        self.custom_swatch = QPushButton("직접 고르기…")
        self.custom_swatch.setCursor(Qt.PointingHandCursor)
        self.custom_swatch.clicked.connect(self._pick_accent)
        accent_row.addSpacing(6)
        accent_row.addWidget(self.custom_swatch)
        accent_row.addStretch(1)
        form.addRow("강조 색", accent_row)

        self.font_box = QFontComboBox()
        self.font_box.setWritingSystem(QFontDatabase.WritingSystem.Korean)  # 한글이 되는 글꼴만
        self.font_box.setCurrentFont(QFont(th.font))
        form.addRow("글꼴", self.font_box)

        self.size_box = QComboBox()
        for label, px in style.FONT_SIZES.items():
            self.size_box.addItem(f"{label} ({px}px)", px)
        nearest = min(range(self.size_box.count()), key=lambda i: abs(self.size_box.itemData(i) - th.size))
        self.size_box.setCurrentIndex(nearest)
        form.addRow("글자 크기", self.size_box)

        self.preview = ThemePreview()
        form.addRow("미리보기", self.preview)

        for sig in (self.mode_light.toggled, self.font_box.currentFontChanged, self.size_box.currentIndexChanged):
            sig.connect(lambda *_: self._update_preview())
        self._update_custom_label()
        self._update_preview()
        return w

    @staticmethod
    def _swatch_qss(hexv: str) -> str:
        return (f"QPushButton {{ background: {hexv}; border: 2px solid transparent; border-radius: 14px; }}"
                f"QPushButton:checked {{ border: 3px solid palette(window-text); }}")

    def _set_accent(self, hexv: str, from_swatch: bool = False):
        self.accent = hexv
        if not from_swatch:  # 직접 고른 색이면 견본 선택을 모두 끈다
            self.accent_group.setExclusive(False)
            for b in self.accent_group.buttons():
                b.setChecked(b.property("hex").lower() == hexv.lower())
            self.accent_group.setExclusive(True)
        self._update_custom_label()
        self._update_preview()

    def _pick_accent(self):
        c = QColorDialog.getColor(QColor(self.accent), self, "강조 색 고르기")
        if c.isValid():
            self._set_accent(c.name())

    def _update_custom_label(self):
        preset = any(self.accent.lower() == h.lower() for h in style.ACCENTS.values())
        self.custom_swatch.setText("직접 고르기…" if preset else f"직접 고른 색 {self.accent}")

    def _theme(self) -> style.Theme:
        return style.Theme("dark" if self.mode_dark.isChecked() else "light", self.accent,
                           self.font_box.currentFont().family(), int(self.size_box.currentData()))

    def _update_preview(self):
        self.preview.set_theme(self._theme())

    def _fill_models(self, models: list[str], current: str):
        self.model.clear()
        self.model.addItems(models or ["(모델 없음 — Ollama 확인)"])
        self.model.setEnabled(bool(models))
        if current in models:
            self.model.setCurrentText(current)

    def _on_refresh(self):
        if self._refresh:
            self._fill_models(self._refresh(), self.model.currentText())

    def values(self) -> dict:
        return {
            **({"model": self.model.currentText()} if self.model.isEnabled() else {}),
            "host": self.host.text().strip(),
            "user_nickname": self.user_nickname.text().strip(),
            "assistant_name": self.assistant_name.text().strip(),
            "system_prompt": self.system.toPlainText().strip(),
            "temperature": self.temp.value(),
            "num_ctx": self.ctx.value(),
            "think": self.think.isChecked(),
            "auto_memory": self.auto_memory.isChecked(),
            "voice_auto_send": self.voice_auto_send.isChecked(),
            "tts_voice": self.tts_voice.currentText() if self.tts_voice.isEnabled() else "",
            "tts_rate": self.tts_rate.value(),
            "web_enabled": self.web_enabled.isChecked(),
            "weather_place": self.weather_place.text().strip() or "서울",
            "close_to_tray": self.close_to_tray.isChecked(),
            "autostart": self.autostart.isChecked(),
            "global_hotkey": self.hotkey.keySequence().toString(QKeySequence.PortableText),
            "clipboard_bar": self.clipboard_bar.isChecked(),
            "theme_mode": self._theme().mode,
            "theme_accent": self._theme().accent,
            "theme_font": self._theme().font,
            "theme_font_size": self._theme().size,
        }


class ThemePreview(QFrame):
    """설정창 테마 탭의 미리보기: 실제 화면과 같은 스타일시트로 말풍선·버튼을 작게 그린다."""

    def __init__(self):
        super().__init__()
        self.setObjectName("chatArea")
        self.setMinimumHeight(180)
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(10)
        self.labels = []
        for role, text in (("user", "내일 일정 알려줘"), ("assistant", "12/3(목) 14:00 치과 예약이 있어요.\n잊지 않게 알려드릴게요!")):
            bubble = QFrame(objectName="userBubble" if role == "user" else "assistantBubble")
            bl = QVBoxLayout(bubble)
            bl.setContentsMargins(12, 8, 12, 8)
            lbl = QLabel(text)
            bl.addWidget(lbl)
            self.labels.append(lbl)
            row = QHBoxLayout()
            if role == "user":
                row.addStretch(1)
            row.addWidget(bubble)
            if role != "user":
                row.addStretch(1)
            v.addLayout(row)
        row = QHBoxLayout()
        self.new_btn = QPushButton("새 대화", objectName="newChat")
        self.send_btn = QPushButton(objectName="send")
        self.send_btn.setFixedSize(34, 34)
        style.set_icon(self.send_btn, "send", "white", 15)
        row.addWidget(self.new_btn)
        row.addStretch(1)
        row.addWidget(self.send_btn)
        v.addLayout(row)

    def set_theme(self, th: "style.Theme"):
        p = style.palette(th)
        self.setStyleSheet(style.main_qss(th) + f"QFrame#chatArea {{ background: {p['bg']}; border: 1px solid {p['border']}; border-radius: 10px; }}")
        for lbl in self.labels:
            lbl.setFont(style.font(theme=th))
        self.new_btn.setFont(style.font(th.size - 1, bold=True, theme=th))


# ---------------------------------------------------------------- 메인 창
class MainWindow(QMainWindow):
    def __init__(self, storage: Storage):
        super().__init__()
        self.storage = storage
        self.settings = storage.get_settings()
        self.client = OllamaClient(self.settings["host"], int(self.settings["num_ctx"]))
        self.conv_id: int | None = None
        self.worker: ChatWorker | None = None
        self.mem_worker: MemoryWorker | None = None
        self.attachments: list[files.Attachment] = []
        self.recorder = voice.Recorder()
        self.transcriber = voice.Transcriber()
        self.stt_workers: list[TranscribeWorker] = []
        self.transcribing = False
        self.speaker: tts.Speaker | None = None
        self.speaker_failed = False
        self.speaking_bubble: Bubble | None = None
        self.calendar_dialog = None
        self.mini: MiniWindow | None = None
        self.routine_store = routines.RoutineStore(storage.path)
        self.reminder_store = reminders.ReminderStore(storage.path)
        self.cal_store = cal.CalendarStore(storage.path)  # 일정 시작 전 알림 확인용 (메인 스레드 전용)
        self.routine_workers: list[RoutineWorker] = []
        self.tray: QSystemTrayIcon | None = None
        self.quitting = False
        self._tray_hint_shown = False
        self.last_user_text = ""
        self.hotkey: hotkey.GlobalHotkey | None = None
        self._quick = False          # 다음 send()가 복사한 글 빠른 작업인지
        self._clip_text = ""         # 막대에 보여주는 복사한 글
        self._clip_seen = ""         # 이미 보여줬거나 쓴 글 (같은 글을 또 권하지 않게)
        self._clip_time = 0.0        # 클립보드가 마지막으로 바뀐 때
        self.answer_bubble: Bubble | None = None
        self.answer_text = ""
        self.thinking = False

        self.setWindowTitle(persona.display_name(self.settings.get("assistant_name", "")))
        self.resize(1100, 760)
        self._build()
        self.apply_theme()

        # 스트리밍 중 화면 갱신을 50ms 단위로 묶어서 부드럽게
        self.render_timer = QTimer(self, interval=50)
        self.render_timer.timeout.connect(self._render_answer)
        self.speak_timer = QTimer(self, interval=250)
        self.speak_timer.timeout.connect(self._check_speaking)

        QTimer.singleShot(0, self._startup)

    # ---- 화면 구성 ----
    def _build(self):
        style.icon_family()  # 아이콘 글꼴 불러오기

        # ---- 사이드바 ----
        sidebar = QWidget(objectName="sidebar")
        sidebar.setMinimumWidth(200)
        sv = QVBoxLayout(sidebar)
        sv.setContentsMargins(10, 12, 10, 10)
        sv.setSpacing(2)
        new_btn = QPushButton("새 대화", objectName="newChat")
        style.set_icon(new_btn, "add", "white", 14, "새 대화")
        new_btn.setCursor(Qt.PointingHandCursor)
        new_btn.clicked.connect(self.new_conversation)
        sv.addWidget(new_btn)
        sv.addWidget(QLabel("대화", objectName="sideCaption"))
        self.conv_list = QListWidget()
        self.conv_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.conv_list.setTextElideMode(Qt.ElideRight)
        self.conv_list.itemClicked.connect(lambda it: self.open_conversation(it.data(Qt.UserRole)))
        self.conv_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.conv_list.customContextMenuRequested.connect(self._conv_menu)
        sv.addWidget(self.conv_list, 1)
        for name, text, slot in (("calendar", "캘린더", self.open_calendar),
                                 ("memory", "나에 대한 기억", lambda: MemoryDialog(self.storage, self).exec()),
                                 ("routine", "알림·반복 작업", self.open_routines),
                                 ("settings", "설정", self.open_settings)):
            b = QPushButton(objectName="navBtn")
            style.set_icon(b, name, "sidebar_text", 16, "  " + text)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(slot)
            sv.addWidget(b)

        main = QWidget(objectName="mainArea")
        mv = QVBoxLayout(main)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.setSpacing(0)

        # ---- 위쪽 막대: 대화 제목 + 상태 + 아이콘 버튼 (모델 선택은 설정으로 옮김) ----
        top_bar = QWidget(objectName="topBar")
        top = QHBoxLayout(top_bar)
        top.setContentsMargins(20, 10, 12, 10)
        self.conv_title = QLabel(objectName="convTitle")
        self.status = QLabel(objectName="statusLabel")
        top.addWidget(self.conv_title, 1)
        top.addWidget(self.status)
        top.addSpacing(8)
        self.auto_tts = QPushButton(objectName="iconBtn")
        self.auto_tts.setCheckable(True)
        self.auto_tts.setChecked(bool(self.settings["auto_tts"]))
        self.auto_tts.setToolTip("자동 읽기: 답변이 끝나면 소리 내어 읽어요")
        self.auto_tts.setCursor(Qt.PointingHandCursor)
        style.set_icon(self.auto_tts, "volume", "muted", 16)
        self.auto_tts.toggled.connect(self._auto_tts_toggled)
        top.addWidget(self.auto_tts)
        mini_btn = QPushButton(objectName="iconBtn")
        mini_btn.setToolTip("미니 창으로 구석에 띄우기 (Ctrl+Shift+M)")
        mini_btn.setCursor(Qt.PointingHandCursor)
        style.set_icon(mini_btn, "mini", "muted", 16)
        mini_btn.clicked.connect(self.enter_mini)
        top.addWidget(mini_btn)
        mv.addWidget(top_bar)

        # 대화 모델 목록은 화면에 보이지 않게 들고 있다 (설정창에서 고름)
        self.model_box = QComboBox(self)
        self.model_box.hide()
        self.model_box.currentTextChanged.connect(self._model_changed)

        # 대화 화면(말풍선 + 첨부 칩 + 입력줄)을 한 묶음으로 → 미니 창으로 통째로 옮길 수 있게
        self.main_layout = mv
        self.chat_panel = QWidget(objectName="chatPanel")  # 스타일은 apply_theme()가 입힌다
        cp = QVBoxLayout(self.chat_panel)
        cp.setContentsMargins(0, 0, 0, 0)
        cp.setSpacing(0)
        mv.addWidget(self.chat_panel, 1)

        self.chat = ChatView()
        self.chat.speak_requested.connect(self.toggle_speak)
        cp.addWidget(self.chat, 1)

        self.clip_bar = self._build_clip_bar()
        self.clip_wrap = QHBoxLayout()
        self.clip_wrap.addWidget(self.clip_bar)
        cp.addLayout(self.clip_wrap)

        self.chips = QWidget()
        self.chips_row = QHBoxLayout(self.chips)
        self.chips_row.setContentsMargins(16, 6, 16, 0)
        self.chips.hide()
        cp.addWidget(self.chips)

        # ---- 입력줄: 둥근 상자 하나에 [첨부][마이크] 입력칸 [보내기] ----
        bottom = QHBoxLayout()
        self.bottom_row = bottom
        composer = QFrame(objectName="composer")
        self.composer = composer
        row = QHBoxLayout(composer)
        row.setContentsMargins(8, 6, 6, 6)
        row.setSpacing(2)
        attach_btn = QPushButton(objectName="tool")
        attach_btn.setToolTip("txt, md 파일 첨부 (창에 끌어다 놓아도 돼요)")
        attach_btn.setCursor(Qt.PointingHandCursor)
        style.set_icon(attach_btn, "attach", "muted", 17)
        attach_btn.setFixedSize(34, 34)
        attach_btn.clicked.connect(self.pick_files)
        self.mic_btn = QPushButton(objectName="tool")
        self.mic_btn.setToolTip("음성 입력 (Ctrl+M) — 누르고 말한 뒤 다시 누르세요")
        self.mic_btn.setCursor(Qt.PointingHandCursor)
        style.set_icon(self.mic_btn, "mic", "muted", 17)
        self.mic_btn.setFixedHeight(34)
        self.mic_btn.setMinimumWidth(34)
        self.mic_btn.setMaximumWidth(34)  # 녹음 중에만 시간 표시를 위해 넓어진다
        self.mic_btn.clicked.connect(self.toggle_recording)
        # 미니 창에서도 되도록 앱 전체 단축키로
        QShortcut(QKeySequence("Ctrl+M"), self, activated=self.toggle_recording, context=Qt.ApplicationShortcut)
        QShortcut(QKeySequence("Ctrl+Shift+M"), self, activated=self.toggle_mini, context=Qt.ApplicationShortcut)
        self.rec_timer = QTimer(self, interval=100)
        self.rec_timer.timeout.connect(self._update_recording)
        self.input = InputBox(objectName="input")
        self.input.setToolTip("Enter 보내기 · Shift+Enter 줄바꿈 · 파일은 끌어다 놓기")
        self.input.submitted.connect(self.send)
        self.input.files_dropped.connect(self.add_files)
        self.input.document().setDocumentMargin(6)
        self.input.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # 높이가 저절로 늘어나므로 막대 불필요
        self.input.textChanged.connect(self._grow_input)
        self.send_btn = QPushButton(objectName="send")
        self.send_btn.setToolTip("보내기 (Enter)")
        self.send_btn.setCursor(Qt.PointingHandCursor)
        style.set_icon(self.send_btn, "send", "white", 15)
        self.send_btn.setFixedSize(34, 34)
        self.send_btn.clicked.connect(self.send)
        self.stop_btn = QPushButton(objectName="stop")
        self.stop_btn.setToolTip("답변 멈추기")
        self.stop_btn.setCursor(Qt.PointingHandCursor)
        style.set_icon(self.stop_btn, "stop", "white", 13)
        self.stop_btn.setFixedSize(34, 34)
        self.stop_btn.clicked.connect(self.stop)
        self.stop_btn.hide()
        row.addWidget(attach_btn, 0, Qt.AlignBottom)
        row.addWidget(self.mic_btn, 0, Qt.AlignBottom)
        row.addWidget(self.input, 1)
        row.addWidget(self.send_btn, 0, Qt.AlignBottom)
        row.addWidget(self.stop_btn, 0, Qt.AlignBottom)
        bottom.addWidget(composer)
        cp.addLayout(bottom)
        self._style_for(mini=False)

        split = QSplitter()
        split.setHandleWidth(1)
        split.addWidget(sidebar)
        split.addWidget(main)
        split.setSizes([230, 870])
        split.setChildrenCollapsible(False)
        self.setAcceptDrops(True)
        self.setCentralWidget(split)

    def _build_clip_bar(self) -> QFrame:
        bar = QFrame(objectName="clipBar")
        self.clip_grid = QGridLayout(bar)
        self.clip_grid.setContentsMargins(12, 6, 6, 6)
        self.clip_grid.setHorizontalSpacing(6)
        self.clip_grid.setVerticalSpacing(4)
        self.clip_label = QLabel(objectName="clipLabel")
        self.clip_label.setMinimumWidth(60)
        self.clip_btns = QWidget()
        bh = QHBoxLayout(self.clip_btns)
        bh.setContentsMargins(0, 0, 0, 0)
        bh.setSpacing(6)
        for key, (label, _) in quick.ACTIONS.items():
            b = QPushButton(label, objectName="clipBtn")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.run_quick(k))
            bh.addWidget(b)
        bh.addStretch(1)
        self.clip_close = QPushButton(objectName="iconBtn")
        self.clip_close.setToolTip("닫기")
        self.clip_close.setCursor(Qt.PointingHandCursor)
        style.set_icon(self.clip_close, "close", "muted", 11)
        self.clip_close.clicked.connect(self._dismiss_clip)
        self._layout_clip_bar(mini=False)
        bar.hide()
        return bar

    def _layout_clip_bar(self, mini: bool):
        """넓으면 한 줄 [글 · 버튼들 · ✕], 미니 창처럼 좁으면 두 줄 (버튼은 아랫줄)."""
        g = self.clip_grid
        for w in (self.clip_label, self.clip_btns, self.clip_close):
            g.removeWidget(w)
        g.addWidget(self.clip_label, 0, 0)
        if mini:
            g.addWidget(self.clip_close, 0, 1)
            g.addWidget(self.clip_btns, 1, 0, 1, 2)
        else:
            g.addWidget(self.clip_btns, 0, 1)
            g.addWidget(self.clip_close, 0, 2)
        g.setColumnStretch(0, 1)

    def _grow_input(self):
        """입력칸 높이를 글 줄 수에 맞춘다 (한 줄 34px ~ 최대 _input_max)."""
        doc = self.input.document()
        # 이 입력칸(QPlainTextEdit)은 문서 높이를 픽셀이 아니라 '줄 수'로 알려준다
        lines = max(1, int(doc.size().height()))
        h = lines * self.input.fontMetrics().lineSpacing() + int(doc.documentMargin() * 2) + 10
        self.input.setFixedHeight(max(34, min(h, getattr(self, "_input_max", 160))))

    def apply_theme(self):
        """설정의 테마(밝게/어둡게·강조 색·글꼴·크기)를 모든 창에 입힌다. 다시 켤 필요 없음."""
        style.apply(self.settings)
        app = QApplication.instance()
        if app:
            app.setPalette(style.qt_palette())  # 설정창·메시지 상자 같은 기본 위젯
            app.setFont(style.font(style.T.size - 1))
        qss = style.main_qss()
        self.setStyleSheet(qss)
        self.chat_panel.setStyleSheet(qss)  # 미니 창으로 옮겨가도 모양이 유지되게
        style.refresh_icons()
        self.input.setFont(style.font())
        self.chat.restyle()
        self._grow_input()
        if self.mini:
            self.mini.apply_theme()
        if self.calendar_dialog:
            self.calendar_dialog.apply_theme()

    def _update_title(self):
        title = ""
        if self.conv_id is not None:
            row = next((c for c in self.storage.list_conversations() if c["id"] == self.conv_id), None)
            title = row["title"] if row else ""
        self.conv_title.setText(title or "새 대화")

    # ---- 이름 ----
    def _apply_names(self):
        name = persona.display_name(self.settings.get("assistant_name", ""))
        self.setWindowTitle(name)
        if self.mini:
            self.mini.set_name(name)
        if self.conv_id is None and not self.worker:
            self._show_empty()

    def _handle_name_change(self, typed: str) -> bool:
        """'나를 ○○라고 불러줘', '네 이름은 ○○로 하자' → 설정을 바꾸고 코드가 바로 답한다."""
        changes = persona.detect(typed)
        if not changes:
            return False
        self.settings.update(changes)
        self.storage.save_settings(changes)
        answer = persona.reply(changes)
        self.storage.add_message(self.conv_id, "assistant", answer)
        bubble = self.chat.add("assistant", answer)
        self._apply_names()
        self.status.setText("✏ 이름 설정을 바꿨어요")
        if self.settings.get("auto_tts"):
            self.speak_bubble(bubble)
        self._mini_preview("💬 " + answer)
        return True

    # ---- 트레이 (작업 표시줄 오른쪽 아래 아이콘) ----
    def tray_available(self) -> bool:
        return QSystemTrayIcon.isSystemTrayAvailable()

    def _setup_tray(self):
        if self.tray or not self.tray_available():
            return
        self.tray = QSystemTrayIcon(style.icon("chat", "accent", 32), self)
        self.tray.setToolTip(persona.display_name(self.settings.get("assistant_name", "")))
        menu = QMenu()
        menu.addAction("열기", self._show_from_tray)
        menu.addAction("알림·반복 작업", self.open_routines)
        menu.addSeparator()
        menu.addAction("종료", self.quit_app)
        self.tray.setContextMenu(menu)
        self._tray_menu = menu
        self.tray.activated.connect(
            lambda reason: self._show_from_tray() if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) else None)
        self.tray.messageClicked.connect(self._open_routine_conversation)
        self.tray.show()
        # 창이 모두 숨어도(트레이 상주) 대화상자 하나 닫았다고 앱이 꺼지지 않게. 끌 때는 직접 quit
        QApplication.instance().setQuitOnLastWindowClosed(False)

    def _show_from_tray(self):
        if self.settings.get("ui_mode") == "mini":
            if self.mini and self.chat_panel.parent() is self.mini.body:
                self.mini.show()
                self.mini.raise_()
                self.mini.activateWindow()
            else:
                self.enter_mini()
        else:
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def quit_app(self):
        self.quitting = True
        self.close()

    # ---- 전역 단축키: 어디서든 비서 부르기 ----
    def _setup_hotkey(self):
        seq = (self.settings.get("global_hotkey") or "").strip()
        if self.hotkey is None:
            self.hotkey = hotkey.GlobalHotkey()
            QApplication.instance().installNativeEventFilter(self.hotkey)
            self.hotkey.activated.connect(self.summon)
        if not seq:
            self.hotkey.unregister()
            return
        if not self.hotkey.register(int(self.winId()), seq):
            self.status.setText(f"⚠ 단축키 {seq}를 쓸 수 없어요 (다른 프로그램이 쓰는 중이거나 잘못된 조합). ⚙ 설정에서 바꿔 주세요.")

    def summon(self):
        """단축키: 숨어 있으면 앞으로 불러오고, 이미 앞에 있으면 치운다."""
        active = QApplication.activeWindow()
        if self.settings.get("ui_mode") == "mini":
            if self.mini and self.mini.isVisible() and active is self.mini and not self.mini.collapsed:
                self.mini.set_collapsed(True)
                return
            if not (self.mini and self.chat_panel.parent() is self.mini.body):
                self.enter_mini()
            self.mini.show()
            self.mini.set_collapsed(False)
            target = self.mini
        else:
            if self.isVisible() and active is self and not self.isMinimized():
                self.showMinimized()
                return
            self.showNormal()
            target = self
        target.raise_()
        target.activateWindow()
        hotkey.bring_to_front(int(target.winId()))
        self.input.setFocus()
        # 방금(3분 안에) 복사한 글이 있으면 빠른 작업 막대를 보여준다
        import time
        if time.time() - self._clip_time < 180:
            self._offer_clipboard()

    # ---- 복사한 글 빠른 작업 ----
    def _clipboard_text(self) -> str:
        md = QApplication.clipboard().mimeData()
        if md is None or not md.hasText() or md.hasUrls():
            return ""
        return md.text().strip()

    def _windows_visible(self) -> bool:
        return self.isVisible() or bool(self.mini and self.mini.isVisible())

    def _on_clipboard_changed(self):
        import time
        self._clip_time = time.time()
        if QApplication.applicationState() == Qt.ApplicationActive:
            self._clip_seen = self._clipboard_text()  # 이 앱 안에서 복사한 건 권하지 않는다
            return
        if self._windows_visible():
            self._offer_clipboard()

    def _offer_clipboard(self):
        if not self.settings.get("clipboard_bar", True) or self.worker:
            return
        text = self._clipboard_text()
        if len(text) < quick.MIN_CHARS or text == self._clip_seen:
            return
        self._clip_text = text
        self.clip_label.setText(f"📋 복사한 글 {len(text):,}자 · “{quick.preview(text, 30)}”")
        self.clip_label.setToolTip(quick.preview(text, 300))
        self.clip_bar.show()
        self._mini_preview("📋 복사한 글: " + quick.preview(text, 30))

    def _dismiss_clip(self):
        self._clip_seen = self._clip_text
        self.clip_bar.hide()

    def run_quick(self, key: str):
        if self.worker or not self._clip_text:
            return
        text = self._clip_text
        self._dismiss_clip()
        self.attachments = [quick.attachment(text)]
        self._render_chips()
        self.input.setPlainText(quick.instruction(key, text))
        self._quick = (key, text)
        self.send()

    # ---- 반복 작업 ----
    def open_routines(self):
        self._show_from_tray()
        RoutineDialog(self.routine_store, self, self).exec()

    def _check_routines(self):
        now = datetime.now()
        for r in self.routine_store.all():
            if routines.is_due(r, now):
                self.routine_store.mark_run(r.id, now.date())  # 두 번 알리지 않게 먼저 표시
                self.run_routine(r)
        self._check_reminders(now)

    # ---- 한 번만 울리는 알림 · 일정 시작 전 알림 ----
    def _check_reminders(self, now: datetime | None = None):
        now = now or datetime.now()
        for r in self.reminder_store.due(now):
            self.reminder_store.mark_done(r["id"])  # 두 번 알리지 않게 먼저 표시
            due = datetime.fromtimestamp(r["due_at"])
            late = now - due > timedelta(minutes=2)
            text = f"⏰ **{r['text']}**"
            if late:  # 앱이 꺼져 있어서 제때 못 알린 것
                text += f"\n\n(원래 {reminders.when_text(due, now)}에 알려드릴 알림이었어요. 앱이 꺼져 있어서 늦었어요.)"
            self._alert("⏰ 알림", text, snooze_text=r["text"])
        minutes = int(self.settings.get("event_alert_minutes") or 0)
        for key, e, start in reminders.due_event_alerts(self.cal_store, self.reminder_store, minutes, now):
            self.reminder_store.mark_alerted(key)
            self._alert("📅 곧 일정", reminders.event_alert_text(e, start, now))

    def _snooze(self, text: str, minutes: int = 5):
        due = datetime.now().replace(microsecond=0) + timedelta(minutes=minutes)
        self.reminder_store.add(text, due)
        self.status.setText(f"⏰ {minutes}분 뒤에 다시 알려드릴게요")

    def _alert(self, title: str, text: str, snooze_text: str | None = None):
        """알림 카드 + 소리 + '🔔 반복 알림' 대화에 기록."""
        conv = self._routine_conversation()
        self.storage.add_message(conv, "assistant", text)
        if self.conv_id == conv and not self.worker:
            self.chat.add("assistant", text)
        self.reload_conversations()
        extra = ("5분 뒤 다시", lambda t=snooze_text: self._snooze(t)) if snooze_text else None
        notify_ui.show_card(title, text, self._open_routine_conversation, extra=extra)
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            pass
        if self.settings.get("auto_tts"):
            speaker = self._get_speaker()
            if speaker:
                speaker.speak(text)
        summary = routines.summary_line(text, 60)
        self.status.setText(summary)
        self._mini_preview(summary)

    def run_routine(self, r, test: bool = False):
        w = RoutineWorker(r, self.storage.path, dict(self.settings), test)
        w.ready.connect(self._deliver_routine)
        w.finished.connect(lambda w=w: (self.routine_workers.remove(w) if w in self.routine_workers else None, w.deleteLater()))
        self.routine_workers.append(w)
        w.start()

    def _routine_conversation(self) -> int:
        """'🔔 반복 알림' 대화 (없으면 만든다)."""
        cid = self.settings.get("routine_conv_id")
        if not cid or not any(c["id"] == cid for c in self.storage.list_conversations()):
            cid = self.storage.create_conversation("🔔 반복 알림")
            self.settings["routine_conv_id"] = cid
            self.storage.save_settings({"routine_conv_id": cid})
        return cid

    def _open_routine_conversation(self):
        self._show_from_tray()
        if not self.worker:
            self.open_conversation(self._routine_conversation())

    def _deliver_routine(self, r, text: str, test: bool):
        conv = self._routine_conversation()
        self.storage.add_message(conv, "assistant", text)
        if self.conv_id == conv and not self.worker:
            self.chat.add("assistant", text)
        self.reload_conversations()
        title = ("[미리보기] " if test else "") + r.name
        summary = routines.summary_line(text)
        if r.notify:
            # 윈도우 기본 알림은 긴 글이 잘려서, 내용 전체를 보여주는 앱 자체 알림 카드를 띄운다
            notify_ui.show_card(title, text, self._open_routine_conversation)
        if r.popup:
            self._show_from_tray()
        if r.speak:
            speaker = self._get_speaker()
            if speaker:
                speaker.speak(text)
        self.status.setText(f"🔔 {title}")
        self._mini_preview(f"🔔 {summary}")

    # ---- 미니 창 ----
    def toggle_mini(self):
        if self.mini and self.mini.isVisible():
            self.exit_mini()
        else:
            self.enter_mini()

    def _style_for(self, mini: bool):
        self.chat.set_compact(mini)
        self._input_max = 90 if mini else 160
        self._grow_input()
        self.input.setPlaceholderText("메시지 입력" if mini else "메시지를 입력하세요")
        if mini:
            self.bottom_row.setContentsMargins(8, 6, 8, 6)
            self.composer.setMaximumWidth(16777215)
        else:
            self.bottom_row.setContentsMargins(24, 8, 24, 18)
            self.composer.setMaximumWidth(ChatView.COLUMN - 48)  # 말풍선 기둥과 폭을 맞춘다
        self.chips_row.setContentsMargins(*((8, 4, 8, 0) if mini else (24, 6, 24, 0)))
        self.clip_wrap.setContentsMargins(*((8, 4, 8, 0) if mini else (24, 6, 24, 0)))
        self.clip_bar.setMaximumWidth(16777215 if mini else ChatView.COLUMN - 48)
        self._layout_clip_bar(mini)

    def enter_mini(self):
        if self.mini is None:
            self.mini = MiniWindow()
            self.mini.set_name(persona.display_name(self.settings.get("assistant_name", "")))
            self.mini.restore_requested.connect(self.exit_mini)
            self.mini.close_requested.connect(self.close)
            self.mini.geometry_changed.connect(self._save_mini_geometry)
            self.mini.setAcceptDrops(True)
            self.mini.dragEnterEvent = self.dragEnterEvent
            self.mini.dropEvent = self.dropEvent
            self.mini.restore_geometry(self.settings.get("mini_geometry"), bool(self.settings.get("mini_collapsed")))
        self.main_layout.removeWidget(self.chat_panel)
        self.mini.set_panel(self.chat_panel)
        self._style_for(mini=True)
        self.hide()
        self.mini.show()
        self.mini.raise_()
        self.mini.activateWindow()
        if not self.mini.collapsed:
            self.input.setFocus()
        self._set_mode("mini")

    def exit_mini(self):
        if not self.mini:
            return
        self._save_mini_geometry()
        self.mini.take_panel(self.chat_panel)
        self.main_layout.addWidget(self.chat_panel, 1)
        self._style_for(mini=False)
        self.mini.hide()
        self.show()
        self.raise_()
        self.activateWindow()
        self.input.setFocus()
        self._set_mode("full")

    def _set_mode(self, mode: str):
        self.settings["ui_mode"] = mode
        self.storage.save_settings({"ui_mode": mode})

    def _save_mini_geometry(self):
        if self.mini:
            vals = {"mini_geometry": self.mini.saved_geometry(), "mini_collapsed": self.mini.collapsed}
            self.settings.update(vals)
            self.storage.save_settings(vals)

    def _mini_preview(self, text: str):
        """미니 창이 접혀 있으면 머리줄에 짧게 보여준다."""
        if self.mini and self.mini.isVisible() and self.mini.collapsed:
            self.mini.show_preview(text)

    # ---- 시작 ----
    def _startup(self):
        if not self.client.is_running():
            self._try_start_ollama()
        self.refresh_models()
        self._warm_up()
        # 기본 지역 날씨를 지금 한 번, 그 뒤 9분마다 미리 받아둔다 (켜져 있을 때만)
        self.weather_timer = QTimer(self, interval=9 * 60 * 1000)
        self.weather_timer.timeout.connect(self._prefetch_weather)
        self.weather_timer.start()
        self._prefetch_weather()
        self._setup_tray()
        self._setup_hotkey()
        clip = QApplication.clipboard()
        self._clip_seen = self._clipboard_text()  # 앱을 켜기 전에 복사해 둔 글은 권하지 않는다
        clip.dataChanged.connect(self._on_clipboard_changed)
        # 반복 작업·알림: 10초마다 확인, 시작하고 몇 초 뒤 한 번 (창이 다 뜬 다음에)
        self.routine_timer = QTimer(self, interval=10 * 1000)
        self.routine_timer.timeout.connect(self._check_routines)
        self.routine_timer.start()
        QTimer.singleShot(4000, self._check_routines)
        self.reload_conversations()
        convs = self.storage.list_conversations()
        if convs:
            self.open_conversation(convs[0]["id"])
        else:
            self._show_empty()

    def _warm_up(self):
        """첫 메시지가 느리지 않게 모델을 미리 올려둔다 (백그라운드)."""
        model = self.model_box.currentText()
        if model:
            import threading
            threading.Thread(target=self.client.warm_up, args=(model,), daemon=True).start()

    def _prefetch_weather(self):
        if self.settings.get("web_enabled"):
            import threading
            place = self.settings.get("weather_place") or "서울"
            threading.Thread(target=web.prefetch, args=(place,), daemon=True).start()

    def _try_start_ollama(self):
        exe = shutil.which("ollama")
        if not exe:
            fallback = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
            if not fallback.exists():
                return
            exe = str(fallback)
        self.status.setText("Ollama 시작 중…")
        subprocess.Popen(
            [exe, "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for _ in range(20):
            QThread.msleep(250)
            if self.client.is_running():
                return

    def refresh_models(self):
        try:
            models = self.client.list_models()
        except OllamaError:
            self.status.setText("⚠ Ollama가 실행 중이 아니에요")
            return
        self.model_box.blockSignals(True)
        self.model_box.clear()
        self.model_box.addItems(models)
        self.model_box.blockSignals(False)
        if not models:
            self.status.setText("⚠ 설치된 모델이 없어요 (ollama pull <모델>)")
            return
        saved = self.settings.get("model")
        self.model_box.setCurrentText(saved if saved in models else models[0])
        self._model_changed(self.model_box.currentText())
        self.status.setText("● 연결됨")

    def _model_changed(self, name: str):
        if name:
            self.settings["model"] = name
            self.storage.save_settings({"model": name})

    # ---- 대화 목록 ----
    def reload_conversations(self):
        self.conv_list.clear()
        for c in self.storage.list_conversations():
            it = QListWidgetItem(c["title"])
            it.setData(Qt.UserRole, c["id"])
            self.conv_list.addItem(it)
            if c["id"] == self.conv_id:
                it.setSelected(True)

    def _show_empty(self):
        self.chat.clear()
        nick = self.settings.get("user_nickname", "")
        name = persona.display_name(self.settings.get("assistant_name", ""))
        intro = f"저는 {name}{'이에요' if persona.has_batchim(name) else '예요'}."
        self.chat.show_placeholder(f"안녕하세요{', ' + nick if nick else ''}! 🙂\n{intro} 무엇이든 물어보세요.\n모든 대화는 이 PC 안에서만 처리돼요.")

    def new_conversation(self):
        if self.worker:
            return
        self.stop_speaking()
        self.conv_id = None
        self.conv_list.clearSelection()
        self._show_empty()
        self._update_title()
        self.input.setFocus()

    def open_conversation(self, conv_id: int):
        if self.worker:
            return
        self.stop_speaking()
        self.conv_id = conv_id
        self.chat.clear()
        for m in self.storage.get_messages(conv_id):
            self.chat.add(m["role"], m["content"])
        self.reload_conversations()
        self._update_title()

    def _conv_menu(self, pos):
        it = self.conv_list.itemAt(pos)
        if not it or self.worker:
            return
        conv_id = it.data(Qt.UserRole)
        menu = QMenu(self)
        rename = QAction("이름 바꾸기", menu)
        delete = QAction("삭제", menu)
        menu.addAction(rename)
        menu.addAction(delete)
        chosen = menu.exec(self.conv_list.mapToGlobal(pos))
        if chosen is rename:
            title, ok = QInputDialog.getText(self, "이름 바꾸기", "새 이름:", text=it.text())
            if ok and title.strip():
                self.storage.rename_conversation(conv_id, title.strip())
                self.reload_conversations()
        elif chosen is delete:
            if QMessageBox.question(self, "삭제", f"'{it.text()}' 대화를 삭제할까요?\n되돌릴 수 없어요.") == QMessageBox.Yes:
                self.storage.delete_conversation(conv_id)
                if conv_id == self.conv_id:
                    self.new_conversation()
                self.reload_conversations()

    # ---- 설정 ----
    def open_settings(self):
        speaker = self._get_speaker()
        models = [self.model_box.itemText(i) for i in range(self.model_box.count())]

        def refresh():
            self.refresh_models()
            return [self.model_box.itemText(i) for i in range(self.model_box.count())]

        dlg = SettingsDialog(self.settings, self, speaker.voice_names() if speaker else [], models, refresh)
        if dlg.exec():
            vals = dlg.values()
            want_autostart = vals.pop("autostart")
            if want_autostart != system.is_autostart() and not system.set_autostart(want_autostart):
                QMessageBox.warning(self, "설정", "윈도우 시작 시 자동 실행 설정을 바꾸지 못했어요.")
            if vals.get("model") and vals["model"] != self.model_box.currentText():
                self.model_box.setCurrentText(vals["model"])
                self._warm_up()
            self.settings.update(vals)
            self.storage.save_settings(vals)
            self.client = OllamaClient(self.settings["host"], int(self.settings["num_ctx"]))
            self.refresh_models()
            self._prefetch_weather()  # 기본 지역이 바뀌었을 수 있어서
            self._apply_names()
            self._apply_tts_settings()
            self._setup_hotkey()
            if not self.settings.get("clipboard_bar", True):
                self.clip_bar.hide()
            self.apply_theme()

    # ---- 채팅 ----
    def send(self):
        typed = self.input.toPlainText().strip()
        if (not typed and not self.attachments) or self.worker:
            return
        model = self.model_box.currentText()
        if not model:
            QMessageBox.warning(self, "모델 없음", "사용할 모델이 없어요. Ollama와 모델 설치를 확인해 주세요.")
            return

        attached = self.attachments
        question = typed or "이 파일의 내용을 핵심만 요약해줘."
        text = files.compose_message(question, attached)
        quick_job, self._quick = self._quick, False

        if self.conv_id is None:
            self.chat.clear()
            title = typed.replace("\n", " ") if typed else attached[0].name
            if quick_job:
                title = f"📋 {quick.ACTIONS[quick_job[0]][0]}: {quick.preview(quick_job[1], 20)}"
            self.conv_id = self.storage.create_conversation(title[:30] + ("…" if len(title) > 30 else ""))
            self._update_title()
        self.storage.add_message(self.conv_id, "user", text)
        self.reload_conversations()
        self.input.clear()
        self.attachments = []
        self._render_chips()
        self.chat.add("user", text)
        if typed and not attached and self._handle_name_change(typed):
            return

        history = [
            {"role": m["role"], "content": agent.strip_action_lines(m["content"]) if m["role"] == "assistant" else m["content"]}
            for m in self.storage.get_messages(self.conv_id)
        ]
        names = persona.system_prompt(self.settings.get("user_nickname", ""), self.settings.get("assistant_name", ""))
        system = memory.build_system_prompt(
            ((names + "\n") if names else "") + self.settings.get("system_prompt", "").strip(),
            [(m["content"], m["created_at"]) for m in self.storage.list_memories()],
        ).strip()
        system += "\n\n" + clock.time_context()  # 보낼 때마다 지금 시각으로 새로 만든다
        if any("<<<첨부 파일:" in m["content"] for m in history):
            system += (
                "\n\n사용자 메시지 안의 <<<첨부 파일: 이름>>> 부터 <<<첨부 파일 끝>>> 까지는 "
                "사용자가 첨부한 파일의 실제 내용입니다. 그 내용을 근거로 답하세요."
            )
        self.last_user_text = "" if quick_job else typed  # 기억은 파일 내용이 아니라 사용자가 직접 쓴 말에서만 뽑는다
        messages = [{"role": "system", "content": system}] + history

        self.answer_text = ""
        self.thinking = False
        self.answer_hint = ""
        self.stop_speaking()
        self.answer_bubble = self.chat.add("assistant", "")
        self.answer_bubble.set_speakable(False)
        self._mini_preview("답하는 중…")
        options = {"temperature": self.settings["temperature"], "num_ctx": int(self.settings["num_ctx"])}
        self.worker = ChatWorker(self.client, model, messages, options, bool(self.settings["think"]),
                                 calendar_db=None if quick_job else self.storage.path,
                                 plan_message="" if quick_job else typed,
                                 web_enabled=bool(self.settings.get("web_enabled")),
                                 weather_place=self.settings.get("weather_place") or "서울")
        self.worker.calendar_changed.connect(self._on_calendar_changed)
        self.worker.chunk.connect(self._on_chunk)
        self.worker.done.connect(self._on_done)
        self.worker.failed.connect(self._on_failed)
        self._set_busy(True)
        self.worker.start()
        self.render_timer.start()

    def stop(self):
        if self.worker:
            self.worker.stop()

    # ---- 음성 출력 ----
    def _get_speaker(self) -> tts.Speaker | None:
        if self.speaker is None and not self.speaker_failed:
            try:
                self.speaker = tts.Speaker()
                self._apply_tts_settings()
            except Exception as e:
                self.speaker_failed = True
                self.status.setText("⚠ 음성 출력을 쓸 수 없어요")
                print("TTS 초기화 실패:", e)
        return self.speaker

    def _apply_tts_settings(self):
        if self.speaker:
            self.speaker.set_voice(self.settings.get("tts_voice", ""))
            self.speaker.set_rate(self.settings.get("tts_rate", 0))

    def _auto_tts_toggled(self, on: bool):
        self.settings["auto_tts"] = on
        self.storage.save_settings({"auto_tts": on})
        if not on:
            self.stop_speaking()

    def toggle_speak(self, bubble: Bubble):
        if self.speaking_bubble is bubble:
            self.stop_speaking()
        else:
            self.speak_bubble(bubble)

    def speak_bubble(self, bubble: Bubble):
        speaker = self._get_speaker()
        if not speaker:
            return
        self.stop_speaking()
        if bubble.raw.startswith("⚠") or not speaker.speak(bubble.raw):
            return
        self.speaking_bubble = bubble
        bubble.set_speaking(True)
        self._speak_started = False
        self._speak_ticks = 0
        self.speak_timer.start()

    def stop_speaking(self):
        if self.speaker:
            self.speaker.stop()
        self._clear_speaking()

    def _clear_speaking(self):
        self.speak_timer.stop()
        if self.speaking_bubble:
            try:
                self.speaking_bubble.set_speaking(False)
            except RuntimeError:
                pass  # 대화를 바꿔서 말풍선이 이미 사라짐
        self.speaking_bubble = None

    def _check_speaking(self):
        """읽기가 끝나면 버튼을 원래대로. 시작 직후엔 아직 상태가 안 바뀌었을 수 있어 3초까지 기다린다."""
        self._speak_ticks += 1
        if self.speaker and self.speaker.speaking:
            self._speak_started = True
        elif self._speak_started or self._speak_ticks > 12:
            self._clear_speaking()

    # ---- 음성 입력 ----
    def toggle_recording(self):
        if self.transcribing:
            return
        if self.recorder.recording:
            self._stop_recording()
            return
        self.stop_speaking()
        try:
            self.recorder.start()
        except voice.VoiceError as e:
            QMessageBox.warning(self, "음성 입력", str(e))
            return
        self.mic_btn.setProperty("recording", True)
        self._restyle(self.mic_btn)
        self.rec_timer.start()
        self._update_recording()
        if not self.transcriber.loaded:
            # 말하는 동안 음성 인식 모델을 미리 불러온다
            self.status.setText("🎤 듣는 중… (처음엔 음성 인식 모델을 준비해요)")
            self._run_stt(None)

    def _update_recording(self):
        secs = self.recorder.seconds
        bars = "▮" * max(1, round(self.recorder.level * 5))
        self.mic_btn.setMaximumWidth(16777215)
        style.set_icon(self.mic_btn, "stop", "danger_text", 14, f"{int(secs) // 60}:{int(secs) % 60:02d} {bars:<5}")
        if secs >= voice.MAX_SECONDS:
            self._stop_recording()

    def _stop_recording(self):
        self.rec_timer.stop()
        audio = self.recorder.stop()
        self.mic_btn.setProperty("recording", False)
        style.set_icon(self.mic_btn, "mic", "muted", 17, "…")
        self._restyle(self.mic_btn)
        self.transcribing = True
        self.status.setText("🎤 받아쓰는 중…" if self.transcriber.loaded else "🎤 음성 인식 모델 준비 중… (처음 한 번만)")
        self._run_stt(audio)

    def _run_stt(self, audio):
        w = TranscribeWorker(self.transcriber, audio)
        if audio is not None:
            w.text_ready.connect(self._on_transcribed)
            w.failed.connect(self._on_stt_failed)
        w.finished.connect(lambda w=w: self._stt_finished(w))
        self.stt_workers.append(w)
        w.start()

    def _stt_finished(self, w):
        if w in self.stt_workers:
            self.stt_workers.remove(w)
        w.deleteLater()

    def _on_transcribed(self, text: str):
        self._reset_mic()
        if not text:
            self.status.setText("🎤 알아들은 말이 없어요 (마이크 음량이나 입력 장치를 확인해 보세요)")
            return
        current = self.input.toPlainText().rstrip()
        self.input.setPlainText(f"{current} {text}".strip())
        cursor = self.input.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.input.setTextCursor(cursor)
        self.input.setFocus()
        self.status.setText("🎤 받아썼어요")
        if self.settings.get("voice_auto_send") and not self.worker:
            self.send()

    def _on_stt_failed(self, msg: str):
        self._reset_mic()
        self.status.setText("⚠ 음성 인식 실패")
        QMessageBox.warning(self, "음성 입력", f"음성을 글자로 바꾸지 못했어요.\n{msg}")

    def _reset_mic(self):
        self.transcribing = False
        style.set_icon(self.mic_btn, "mic", "muted", 17)
        self.mic_btn.setMaximumWidth(34)

    @staticmethod
    def _restyle(w):
        w.style().unpolish(w)
        w.style().polish(w)

    # ---- 파일 첨부 ----
    def pick_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "파일 첨부", "", "텍스트 파일 (*.txt *.md *.markdown)")
        self.add_files(paths)

    def add_files(self, paths: list[str]):
        errors, notes = [], []
        for path in paths:
            try:
                a = files.read_attachment(path)
            except files.FileReadError as e:
                errors.append(str(e))
                continue
            self.attachments = [x for x in self.attachments if x.name != a.name] + [a]
            if a.truncated:
                notes.append(f"{a.name}: 너무 길어서 앞부분 {files.MAX_CHARS:,}자만 읽어요 (전체 {a.original_chars:,}자)")
        self._render_chips()
        if errors:
            QMessageBox.warning(self, "파일을 읽지 못했어요", "\n".join(errors))
        if notes:
            self.status.setText("⚠ " + " / ".join(notes))
        self.input.setFocus()

    def _render_chips(self):
        while self.chips_row.count():
            w = self.chips_row.takeAt(0).widget()
            if w:
                w.deleteLater()
        for a in self.attachments:
            chip = QPushButton(f"{a.name}  ·  {len(a.text):,}자   ✕", objectName="chip")
            chip.setToolTip("눌러서 첨부 취소")
            chip.clicked.connect(lambda _=False, n=a.name: self._remove_attachment(n))
            self.chips_row.addWidget(chip)
        self.chips_row.addStretch(1)
        self.chips.setVisible(bool(self.attachments))

    def _remove_attachment(self, name: str):
        self.attachments = [a for a in self.attachments if a.name != name]
        self._render_chips()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add_files([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

    def _on_chunk(self, kind: str, text: str):
        if kind == "status":
            self.answer_hint = text
            return
        if kind == "thinking":
            self.thinking = True
        else:
            self.thinking = False
            self.answer_text += text

    def _render_answer(self):
        if not self.answer_bubble:
            return
        visible, in_think = split_thinking(self.answer_text)
        if visible:
            self.answer_bubble.set_text(visible + " ▍")
        elif self.answer_hint:
            self.answer_bubble.set_text(f"_{self.answer_hint}_")
        elif self.thinking or in_think or self.answer_text:
            self.answer_bubble.set_text("_생각하는 중…_")

    def _on_done(self, full: str):
        stopped = self.worker is not None and self.worker._stop
        text, _ = split_thinking(full or self.answer_text)
        if stopped:
            text += "\n\n_(중지됨)_"
        changes = list(self.worker.changes) if self.worker else []
        if not changes and agent.false_claim(text):
            changes = [agent.NOT_CHANGED_NOTE]
        changes += self.worker.footers if self.worker else []
        text = agent.with_actions(text, changes)
        bubble = self.answer_bubble
        self._finish(text)
        self._mini_preview("💬 " + agent.strip_action_lines(text).strip().split("\n")[0])
        if bubble:
            bubble.set_speakable(True)
            if not stopped and self.settings.get("auto_tts"):
                self.speak_bubble(bubble)
        if text.strip() and self.conv_id is not None:
            self.storage.add_message(self.conv_id, "assistant", text)
            self.reload_conversations()
        if not stopped and self.last_user_text and self.settings.get("auto_memory") and self.mem_worker is None:
            self._start_memory_extraction(self.last_user_text)

    def _start_memory_extraction(self, message: str):
        existing = [(m["id"], m["content"]) for m in self.storage.list_memories()]
        self.mem_worker = MemoryWorker(self.client, self.model_box.currentText(), message, existing)
        self.mem_worker.result.connect(self._on_memory)
        self.mem_worker.finished.connect(self._memory_finished)
        self.mem_worker.start()

    def _on_memory(self, facts: list, outdated: list):
        for mem_id in outdated:
            self.storage.delete_memory(mem_id)
        for f in facts:
            self.storage.add_memory(f)
        if facts:
            self.status.setText("🧠 기억했어요: " + " / ".join(facts)[:80])
        elif outdated:
            self.status.setText(f"🧠 기억 {len(outdated)}개를 정리했어요")

    def _memory_finished(self):
        if self.mem_worker:
            self.mem_worker.deleteLater()
        self.mem_worker = None

    def _on_failed(self, msg: str):
        self._finish(agent.with_actions(f"⚠ 오류: {msg}", self.worker.changes if self.worker else []))

    def open_calendar(self):
        if self.calendar_dialog is None:
            self.calendar_dialog = CalendarDialog(self.storage.path, self)
        self.calendar_dialog.reload()
        self.calendar_dialog.show()
        self.calendar_dialog.raise_()
        self.calendar_dialog.activateWindow()

    def _on_calendar_changed(self, changes: list):
        self.status.setText(changes[0][:70] + (f" 외 {len(changes) - 1}건" if len(changes) > 1 else ""))
        if self.calendar_dialog and self.calendar_dialog.isVisible():
            self.calendar_dialog.reload()

    def _finish(self, text: str):
        self.render_timer.stop()
        if self.answer_bubble:
            self.answer_bubble.set_text(text)
        self.answer_bubble = None
        if self.worker:
            self.worker.wait(2000)
            self.worker.deleteLater()
        self.worker = None
        self._set_busy(False)
        self.input.setFocus()

    def _set_busy(self, busy: bool):
        self.send_btn.setVisible(not busy)
        self.stop_btn.setVisible(busy)
        self.model_box.setEnabled(not busy)

    def closeEvent(self, e):
        if self.settings.get("close_to_tray") and self.tray and not self.quitting:
            # 트레이에서 계속 실행: 창만 숨긴다 (반복 알림이 계속 오도록)
            e.ignore()
            if self.mini:
                self._save_mini_geometry()
                self.mini.hide()
            self.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.showMessage(persona.display_name(self.settings.get("assistant_name", "")),
                                      "트레이에서 계속 실행 중이에요. 완전히 끄려면 트레이 아이콘을 우클릭 → 종료.",
                                      QSystemTrayIcon.Information, 5000)
            return
        if self.mini:
            self._save_mini_geometry()
            self.mini.force_close()
        if self.worker:
            self.worker.stop()
            self.worker.wait(3000)
        if self.mem_worker:
            self.mem_worker.wait(5000)
        if self.recorder.recording:
            self.recorder.stop()
        if self.speaker:
            self.speaker.stop()
        for w in list(self.stt_workers):
            w.wait(10000)
        for w in list(self.routine_workers):
            w.wait(10000)
        notify_ui.close_all()
        if self.hotkey:
            self.hotkey.unregister()
        if self.tray:
            self.tray.hide()
        super().closeEvent(e)
        QApplication.quit()
