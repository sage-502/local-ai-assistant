"""데스크톱 채팅 화면 (PySide6)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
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
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from . import agent, clock, files, memory, tts, voice, web
from . import calendar_store as cal
from .calendar_ui import CalendarDialog
from .mini_ui import MiniWindow
from .ollama_client import OllamaClient, OllamaError, split_thinking
from .storage import Storage

STYLE = """
QMainWindow, QWidget#chatArea { background: #f7f7f8; }
QWidget#sidebar { background: #20232a; }
QWidget#sidebar QListWidget { background: transparent; color: #e6e6e6; border: none; font-size: 13px; }
QWidget#sidebar QListWidget::item { padding: 8px 6px; border-radius: 6px; }
QWidget#sidebar QListWidget::item:selected { background: #3a3f4b; }
QWidget#sidebar QPushButton { background: #3a3f4b; color: white; border: none; padding: 8px; border-radius: 6px; }
QWidget#sidebar QPushButton:hover { background: #4a5060; }
QFrame#userBubble { background: #dbeafe; border-radius: 12px; }
QFrame#assistantBubble { background: white; border: 1px solid #e5e7eb; border-radius: 12px; }
QPlainTextEdit#input { background: white; border: 1px solid #d1d5db; border-radius: 10px; padding: 6px; font-size: 14px; }
QPushButton#send { background: #2563eb; color: white; border: none; border-radius: 8px; padding: 8px 18px; font-weight: bold; }
QPushButton#send:disabled { background: #9ca3af; }
QPushButton#attach { background: white; border: 1px solid #d1d5db; border-radius: 8px; padding: 8px 10px; font-size: 15px; }
QPushButton#attach:hover { background: #f3f4f6; }
QPushButton#mic { background: white; border: 1px solid #d1d5db; border-radius: 8px; padding: 8px 10px; font-size: 15px; }
QPushButton#mic:hover { background: #f3f4f6; }
QPushButton#mic[recording="true"] { background: #fee2e2; border-color: #ef4444; color: #b91c1c; font-weight: bold; }
QPushButton#speak { background: transparent; border: none; color: #6b7280; padding: 2px 4px; font-size: 12px; }
QPushButton#speak:hover { color: #2563eb; }
QCheckBox#autoTts { color: #374151; }
QPushButton#chip { background: #eef2ff; color: #3730a3; border: 1px solid #c7d2fe; border-radius: 12px; padding: 4px 10px; }
QPushButton#chip:hover { background: #fee2e2; color: #991b1b; border-color: #fecaca; }
QPushButton#stop { background: #ef4444; color: white; border: none; border-radius: 8px; padding: 8px 18px; font-weight: bold; }
"""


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
        info.setStyleSheet("color: #6b7280;")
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
    speak_requested = Signal(object)

    def __init__(self, role: str, text: str = ""):
        super().__init__()
        self.raw = ""
        self.speak_btn = None
        self.setObjectName("userBubble" if role == "user" else "assistantBubble")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.MarkdownText)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        self.label.setOpenExternalLinks(True)
        self.label.setStyleSheet("font-size: 14px; color: #111827;")
        lay.addWidget(self.label)
        if role == "assistant":
            self.speak_btn = QPushButton("🔊 읽기", objectName="speak")
            self.speak_btn.setCursor(Qt.PointingHandCursor)
            self.speak_btn.clicked.connect(lambda: self.speak_requested.emit(self))
            lay.addWidget(self.speak_btn, 0, Qt.AlignRight)
        self.set_text(text)

    def set_text(self, text: str):
        self.raw = text
        self.label.setText(text or "…")

    def set_speakable(self, on: bool):
        if self.speak_btn:
            self.speak_btn.setVisible(on)

    def set_speaking(self, on: bool):
        if self.speak_btn:
            self.speak_btn.setText("⏹ 멈추기" if on else "🔊 읽기")


class ChatView(QScrollArea):
    speak_requested = Signal(object)

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        inner.setObjectName("chatArea")
        self.vbox = QVBoxLayout(inner)
        self.vbox.setContentsMargins(24, 16, 24, 16)
        self.vbox.setSpacing(12)
        self.vbox.addStretch(1)
        self.setWidget(inner)
        self.verticalScrollBar().rangeChanged.connect(self._maybe_scroll)
        self._follow = True

    def set_compact(self, compact: bool):
        self.vbox.setContentsMargins(*((10, 8, 10, 8) if compact else (24, 16, 24, 16)))
        self.vbox.setSpacing(8 if compact else 12)

    def clear(self):
        while self.vbox.count() > 1:
            w = self.vbox.takeAt(0).widget()
            if w:
                w.deleteLater()

    def add(self, role: str, text: str = "") -> Bubble:
        if role == "user":
            text = files.display_text(text)
        bubble = Bubble(role, text)
        bubble.speak_requested.connect(self.speak_requested)
        row = QHBoxLayout()
        holder = QWidget()
        holder.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        if role == "user":
            row.addStretch(1)
            row.addWidget(bubble, 4)
        else:
            row.addWidget(bubble, 5)
            row.addStretch(1)
        self.vbox.insertWidget(self.vbox.count() - 1, holder)
        self._follow = True
        return bubble

    def show_placeholder(self, text: str):
        lbl = QLabel(text)
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setStyleSheet("color: #6b7280; font-size: 15px;")
        self.vbox.insertWidget(self.vbox.count() - 1, lbl)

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
    def __init__(self, settings: dict, parent=None, voices: list[str] | None = None):
        super().__init__(parent)
        self.setWindowTitle("설정")
        self.resize(520, 380)
        form = QFormLayout(self)
        self.host = QLineEdit(settings["host"])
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
        form.addRow("Ollama 주소", self.host)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self) -> dict:
        return {
            "host": self.host.text().strip(),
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
        }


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
        self.last_user_text = ""
        self.answer_bubble: Bubble | None = None
        self.answer_text = ""
        self.thinking = False

        self.setWindowTitle("로컬 AI 비서")
        self.resize(1100, 760)
        self.setStyleSheet(STYLE)
        self._build()

        # 스트리밍 중 화면 갱신을 50ms 단위로 묶어서 부드럽게
        self.render_timer = QTimer(self, interval=50)
        self.render_timer.timeout.connect(self._render_answer)
        self.speak_timer = QTimer(self, interval=250)
        self.speak_timer.timeout.connect(self._check_speaking)

        QTimer.singleShot(0, self._startup)

    # ---- 화면 구성 ----
    def _build(self):
        sidebar = QWidget(objectName="sidebar")
        sv = QVBoxLayout(sidebar)
        sv.setContentsMargins(10, 10, 10, 10)
        new_btn = QPushButton("+ 새 대화")
        new_btn.clicked.connect(self.new_conversation)
        self.conv_list = QListWidget()
        self.conv_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.conv_list.setTextElideMode(Qt.ElideRight)
        self.conv_list.itemClicked.connect(lambda it: self.open_conversation(it.data(Qt.UserRole)))
        self.conv_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.conv_list.customContextMenuRequested.connect(self._conv_menu)
        memory_btn = QPushButton("🧠 나에 대한 기억")
        memory_btn.clicked.connect(lambda: MemoryDialog(self.storage, self).exec())
        settings_btn = QPushButton("⚙ 설정")
        settings_btn.clicked.connect(self.open_settings)
        sv.addWidget(new_btn)
        sv.addWidget(self.conv_list, 1)
        calendar_btn = QPushButton("📅 캘린더")
        calendar_btn.clicked.connect(self.open_calendar)
        sv.addWidget(calendar_btn)
        sv.addWidget(memory_btn)
        sv.addWidget(settings_btn)

        main = QWidget()
        mv = QVBoxLayout(main)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.setSpacing(0)

        top = QHBoxLayout()
        top.setContentsMargins(16, 10, 16, 10)
        top.addWidget(QLabel("모델:"))
        self.model_box = QComboBox()
        self.model_box.setMinimumWidth(220)
        self.model_box.currentTextChanged.connect(self._model_changed)
        refresh = QPushButton("새로고침")
        refresh.clicked.connect(self.refresh_models)
        self.status = QLabel()
        self.status.setStyleSheet("color: #6b7280;")
        top.addWidget(self.model_box)
        top.addWidget(refresh)
        self.auto_tts = QCheckBox("🔊 자동 읽기", objectName="autoTts")
        self.auto_tts.setToolTip("답변이 끝나면 소리 내어 읽어줘요")
        self.auto_tts.setChecked(bool(self.settings["auto_tts"]))
        self.auto_tts.toggled.connect(self._auto_tts_toggled)
        top.addSpacing(12)
        top.addWidget(self.auto_tts)
        top.addStretch(1)
        top.addWidget(self.status)
        mini_btn = QPushButton("🗗 미니")
        mini_btn.setToolTip("작은 창으로 구석에 띄우기 (Ctrl+Shift+M)")
        mini_btn.clicked.connect(self.enter_mini)
        top.addWidget(mini_btn)
        mv.addLayout(top)

        # 대화 화면(말풍선 + 첨부 칩 + 입력줄)을 한 묶음으로 → 미니 창으로 통째로 옮길 수 있게
        self.main_layout = mv
        self.chat_panel = QWidget(objectName="chatPanel")
        self.chat_panel.setStyleSheet(STYLE)  # 미니 창으로 옮겨가도 말풍선·버튼 모양이 유지되게
        cp = QVBoxLayout(self.chat_panel)
        cp.setContentsMargins(0, 0, 0, 0)
        cp.setSpacing(0)
        mv.addWidget(self.chat_panel, 1)

        self.chat = ChatView()
        self.chat.speak_requested.connect(self.toggle_speak)
        cp.addWidget(self.chat, 1)

        self.chips = QWidget()
        self.chips_row = QHBoxLayout(self.chips)
        self.chips_row.setContentsMargins(16, 6, 16, 0)
        self.chips.hide()
        cp.addWidget(self.chips)

        bottom = QHBoxLayout()
        self.bottom_row = bottom
        bottom.setContentsMargins(16, 10, 16, 16)
        attach_btn = QPushButton("📎", objectName="attach")
        attach_btn.setToolTip("txt, md 파일 첨부 (창에 끌어다 놓아도 돼요)")
        attach_btn.clicked.connect(self.pick_files)
        bottom.addWidget(attach_btn, 0, Qt.AlignBottom)
        self.mic_btn = QPushButton("🎤", objectName="mic")
        self.mic_btn.setToolTip("음성 입력 (Ctrl+M) — 누르고 말한 뒤 다시 누르세요")
        self.mic_btn.clicked.connect(self.toggle_recording)
        bottom.addWidget(self.mic_btn, 0, Qt.AlignBottom)
        # 미니 창에서도 되도록 앱 전체 단축키로
        QShortcut(QKeySequence("Ctrl+M"), self, activated=self.toggle_recording, context=Qt.ApplicationShortcut)
        QShortcut(QKeySequence("Ctrl+Shift+M"), self, activated=self.toggle_mini, context=Qt.ApplicationShortcut)
        self.rec_timer = QTimer(self, interval=100)
        self.rec_timer.timeout.connect(self._update_recording)
        self.input = InputBox(objectName="input")
        self.input.setPlaceholderText("메시지를 입력하세요 (Enter 보내기, Shift+Enter 줄바꿈, 📎 또는 끌어다 놓기로 파일 첨부)")
        self.input.setFixedHeight(80)
        self.input.submitted.connect(self.send)
        self.input.files_dropped.connect(self.add_files)
        self.send_btn = QPushButton("보내기", objectName="send")
        self.send_btn.clicked.connect(self.send)
        self.stop_btn = QPushButton("중지", objectName="stop")
        self.stop_btn.clicked.connect(self.stop)
        self.stop_btn.hide()
        bottom.addWidget(self.input, 1)
        bottom.addWidget(self.send_btn)
        bottom.addWidget(self.stop_btn)
        cp.addLayout(bottom)

        split = QSplitter()
        split.addWidget(sidebar)
        split.addWidget(main)
        split.setSizes([240, 860])
        split.setChildrenCollapsible(False)
        self.setAcceptDrops(True)
        self.setCentralWidget(split)

    # ---- 미니 창 ----
    def toggle_mini(self):
        if self.mini and self.mini.isVisible():
            self.exit_mini()
        else:
            self.enter_mini()

    def _style_for(self, mini: bool):
        self.chat.set_compact(mini)
        self.input.setFixedHeight(46 if mini else 80)
        self.input.setPlaceholderText(
            "메시지 입력 (Enter)" if mini
            else "메시지를 입력하세요 (Enter 보내기, Shift+Enter 줄바꿈, 📎 또는 끌어다 놓기로 파일 첨부)"
        )
        self.bottom_row.setContentsMargins(*((8, 6, 8, 4) if mini else (16, 10, 16, 16)))
        self.chips_row.setContentsMargins(*((8, 4, 8, 0) if mini else (16, 6, 16, 0)))

    def enter_mini(self):
        if self.mini is None:
            self.mini = MiniWindow()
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
        self.chat.show_placeholder("무엇이든 물어보세요 🙂\n모든 대화는 이 PC 안에서만 처리돼요.")

    def new_conversation(self):
        if self.worker:
            return
        self.stop_speaking()
        self.conv_id = None
        self.conv_list.clearSelection()
        self._show_empty()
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
        dlg = SettingsDialog(self.settings, self, speaker.voice_names() if speaker else [])
        if dlg.exec():
            vals = dlg.values()
            self.settings.update(vals)
            self.storage.save_settings(vals)
            self.client = OllamaClient(self.settings["host"], int(self.settings["num_ctx"]))
            self.refresh_models()
            self._prefetch_weather()  # 기본 지역이 바뀌었을 수 있어서
            self._apply_tts_settings()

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

        if self.conv_id is None:
            self.chat.clear()
            title = typed.replace("\n", " ") if typed else attached[0].name
            self.conv_id = self.storage.create_conversation(title[:30] + ("…" if len(title) > 30 else ""))
        self.storage.add_message(self.conv_id, "user", text)
        self.reload_conversations()
        self.input.clear()
        self.attachments = []
        self._render_chips()
        self.chat.add("user", text)

        history = [
            {"role": m["role"], "content": agent.strip_action_lines(m["content"]) if m["role"] == "assistant" else m["content"]}
            for m in self.storage.get_messages(self.conv_id)
        ]
        system = memory.build_system_prompt(
            self.settings.get("system_prompt", "").strip(),
            [(m["content"], m["created_at"]) for m in self.storage.list_memories()],
        ).strip()
        system += "\n\n" + clock.time_context()  # 보낼 때마다 지금 시각으로 새로 만든다
        if any("<<<첨부 파일:" in m["content"] for m in history):
            system += (
                "\n\n사용자 메시지 안의 <<<첨부 파일: 이름>>> 부터 <<<첨부 파일 끝>>> 까지는 "
                "사용자가 첨부한 파일의 실제 내용입니다. 그 내용을 근거로 답하세요."
            )
        self.last_user_text = typed  # 기억은 파일 내용이 아니라 사용자가 직접 쓴 말에서만 뽑는다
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
                                 calendar_db=self.storage.path, plan_message=typed,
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
        self.mic_btn.setText(f"⏹ {int(secs) // 60}:{int(secs) % 60:02d} {bars:<5}")
        if secs >= voice.MAX_SECONDS:
            self._stop_recording()

    def _stop_recording(self):
        self.rec_timer.stop()
        audio = self.recorder.stop()
        self.mic_btn.setProperty("recording", False)
        self.mic_btn.setText("…")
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
        self.mic_btn.setText("🎤")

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
            chip = QPushButton(f"📄 {a.name}  ({len(a.text):,}자)  ✕", objectName="chip")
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
        super().closeEvent(e)
