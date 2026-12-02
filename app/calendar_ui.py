"""캘린더 창.

+----------------------------+--------+
|                            |  일정  |   ← 고른 날의 일정 (시간·제목·메모), 바로 추가
|          달력              |________|
|  (날짜 칸에 일정 제목)      | 할 일  |   ← 고른 날의 체크리스트
+----------------------------+--------+
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from PySide6.QtCore import QDate, QEvent, QRect, Qt, QTime
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QCalendarWidget,
    QHeaderView,
    QTableView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from . import calendar_store as cal
from . import style
from .clock import WEEKDAYS

def _qdate(s: str) -> QDate:
    return QDate.fromString(s, "yyyy-MM-dd")


def _iso(d: QDate) -> str:
    return d.toString("yyyy-MM-dd")


# ---------------------------------------------------------------- 달력
class MonthView(QCalendarWidget):
    """날짜 칸 안에 그날 일정 제목을 작은 글씨로 그려주는 달력."""

    def __init__(self):
        super().__init__()
        self.events: dict[str, list[dict]] = {}  # 날짜 → 일정들
        self.todo_counts: dict[str, tuple[int, int]] = {}  # 날짜 → (완료, 전체)
        self.setGridVisible(False)
        self.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        self.setHorizontalHeaderFormat(QCalendarWidget.ShortDayNames)
        self.setFirstDayOfWeek(Qt.Sunday)
        self.setNavigationBarVisible(False)  # 위쪽에 직접 만든 이동 막대를 쓴다
        self.setMinimumSize(560, 460)
        self.apply_weekday_colors()
        self._view = self.findChild(QTableView)
        if self._view:
            vh = self._view.verticalHeader()
            vh.setMinimumSectionSize(20)
            vh.setSectionResizeMode(QHeaderView.Fixed)
            self._view.viewport().installEventFilter(self)

    def apply_weekday_colors(self):
        """요일 머리글 색 (토 파랑, 일 빨강, 나머지 글자색)."""
        P = style.P
        for day in (Qt.Monday, Qt.Tuesday, Qt.Wednesday, Qt.Thursday, Qt.Friday, Qt.Saturday, Qt.Sunday):
            fmt = self.weekdayTextFormat(day)
            fmt.setForeground(QBrush(QColor(P["blue"] if day == Qt.Saturday else P["red"] if day == Qt.Sunday else P["muted"])))
            self.setWeekdayTextFormat(day, fmt)

    def eventFilter(self, obj, e):
        # 안쪽 표가 실제로 크기를 바꿀 때마다 줄 높이를 다시 맞춘다
        try:
            if e.type() == QEvent.Resize and self._view and obj is self._view.viewport():
                self._fit_rows()
        except RuntimeError:  # 창이 닫히며 안쪽 위젯이 먼저 사라진 경우
            return False
        return False

    def _fit_rows(self):
        """0번 줄(요일 이름)은 26px, 나머지 6주는 남은 높이를 똑같이."""
        if not self._view:
            return
        vh = self._view.verticalHeader()
        rows = self._view.model().rowCount()
        if rows < 2:
            return
        head = 26
        body = max(40, (self._view.viewport().height() - head) // (rows - 1))
        vh.resizeSection(0, head)
        for r in range(1, rows):
            vh.resizeSection(r, body)

    def paintCell(self, p: QPainter, rect: QRect, d: QDate):
        p.save()
        iso = _iso(d)
        today = QDate.currentDate()
        in_month = d.month() == self.monthShown()
        selected = d == self.selectedDate()

        # 배경과 칸 테두리
        P = style.P
        p.fillRect(rect, QColor(P["accent_soft"] if selected else (P["surface"] if in_month else P["other_month"])))
        p.setPen(QPen(QColor(P["border"])))
        p.drawRect(rect.adjusted(0, 0, -1, -1))
        if selected:
            p.setPen(QPen(QColor(P["accent"]), 2))
            p.drawRect(rect.adjusted(1, 1, -2, -2))

        # 날짜 숫자 (오늘은 빨간 동그라미)
        num_font = QFont(self.font())
        num_font.setPixelSize(style.T.size - 1)
        num_font.setBold(d == today)
        p.setFont(num_font)
        nfm = QFontMetrics(num_font)
        num_h = nfm.height()
        num_rect = QRect(rect.left() + 4, rect.top() + 3, nfm.horizontalAdvance("00") + 8, num_h)
        if d == today:
            p.setBrush(QColor(P["red"]))
            p.setPen(Qt.NoPen)
            side = num_h + 2
            p.drawEllipse(QRect(num_rect.left() - 1, num_rect.top() - 1, side, side))
            p.setPen(QColor("white"))
            p.drawText(QRect(num_rect.left() - 1, num_rect.top() - 1, side, side), Qt.AlignCenter, str(d.day()))
        else:
            if not in_month:
                color = P["faint"]
            elif d.dayOfWeek() == 7:
                color = P["red"]
            elif d.dayOfWeek() == 6:
                color = P["blue"]
            else:
                color = P["text"]
            p.setPen(QColor(color))
            p.drawText(num_rect, Qt.AlignLeft | Qt.AlignVCenter, str(d.day()))

        small = QFont(self.font())
        small.setPixelSize(max(9, style.T.size - 4))
        p.setFont(small)
        fm = QFontMetrics(small)

        # 할 일 진행 (오른쪽 위)
        if iso in self.todo_counts:
            done, total = self.todo_counts[iso]
            color = QColor(P["ok"] if done == total else P["faint"])
            label = f"{done}/{total}"
            tw = fm.horizontalAdvance(label)
            right = rect.right() - 5
            p.setPen(color)
            p.drawText(QRect(right - tw, rect.top() + 3, tw + 1, num_h), Qt.AlignRight | Qt.AlignVCenter, label)
            dot = 7
            p.setBrush(color if done == total else Qt.NoBrush)
            p.setPen(QPen(color, 1.2))
            p.drawEllipse(right - tw - dot - 3, rect.top() + 3 + (num_h - dot) // 2, dot, dot)

        # 일정 제목들
        line_h = fm.height() + 2
        y = rect.top() + num_h + 6
        events = self.events.get(iso, [])
        room = max(0, (rect.bottom() - 2 - y) // line_h)
        for i, e in enumerate(events):
            if i >= room:
                break
            last_line = i == room - 1 and len(events) > room
            text = f"+{len(events) - i}개 더" if last_line else (f"{e['time']} " if e.get("time") else "") + e["title"]
            box = QRect(rect.left() + 3, y, rect.width() - 6, line_h - 1)
            if not last_line:
                p.fillRect(box, QColor(P["event_bg"] if in_month else P["hover"]))
            p.setPen(QColor(P["event_text"] if in_month else P["faint"]) if not last_line else QColor(P["muted"]))
            p.drawText(box.adjusted(3, 0, -2, 0), Qt.AlignLeft | Qt.AlignVCenter,
                       fm.elidedText(text, Qt.ElideRight, box.width() - 5))
            y += line_h
        p.restore()


# ---------------------------------------------------------------- 일정 수정 대화상자
class EventDialog(QDialog):
    def __init__(self, parent, event: dict):
        super().__init__(parent)
        self.setWindowTitle("일정 수정")
        self.resize(380, 0)
        e = event
        form = QFormLayout(self)
        self.title = QLineEdit(e.get("title", ""))
        self.date = QDateEdit(_qdate(e["date"]))
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("yyyy-MM-dd (ddd)")
        self.has_time = QCheckBox("시간")
        self.time = QTimeEdit(QTime.fromString(e["time"], "HH:mm") if e.get("time") else QTime(9, 0))
        self.time.setDisplayFormat("HH:mm")
        self.has_end = QCheckBox("끝나는 시간")
        self.end_time = QTimeEdit(QTime.fromString(e["end_time"], "HH:mm") if e.get("end_time") else QTime(10, 0))
        self.end_time.setDisplayFormat("HH:mm")
        self.has_time.setChecked(bool(e.get("time")))
        self.has_end.setChecked(bool(e.get("end_time")))
        self.has_time.toggled.connect(self._sync)
        self.has_end.toggled.connect(self._sync)
        self.note = QLineEdit(e.get("note", ""))
        self.repeat = QComboBox()
        for k, label in cal.REPEATS.items():
            self.repeat.addItem(label, k)
        self.repeat.setCurrentIndex(list(cal.REPEATS).index(e.get("repeat") or ""))
        self.has_until = QCheckBox("끝나는 날")
        self.until = QDateEdit(_qdate(e["repeat_until"]) if e.get("repeat_until") else _qdate(e["date"]).addMonths(3))
        self.until.setCalendarPopup(True)
        self.until.setDisplayFormat("yyyy-MM-dd (ddd)")
        self.has_until.setChecked(bool(e.get("repeat_until")))
        self.repeat.currentIndexChanged.connect(self._sync)
        self.has_until.toggled.connect(self._sync)
        row3 = QHBoxLayout()
        row3.addWidget(self.repeat)
        row3.addWidget(self.has_until)
        row3.addWidget(self.until)
        row3.addStretch(1)
        row1, row2 = QHBoxLayout(), QHBoxLayout()
        row1.addWidget(self.has_time); row1.addWidget(self.time); row1.addStretch(1)
        row2.addWidget(self.has_end); row2.addWidget(self.end_time); row2.addStretch(1)
        form.addRow("제목", self.title)
        form.addRow("시작 날짜" if e.get("repeat") else "날짜", self.date)
        form.addRow("시작", row1)
        form.addRow("끝", row2)
        form.addRow("메모", self.note)
        form.addRow("반복", row3)
        if e.get("repeat"):
            hint = QLabel("반복 일정은 고치면 반복 전체가 바뀌어요.", objectName="panelSub")
            form.addRow("", hint)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("저장")
        buttons.button(QDialogButtonBox.Cancel).setText("취소")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self._sync()

    def _sync(self):
        self.time.setEnabled(self.has_time.isChecked())
        self.has_end.setEnabled(self.has_time.isChecked())
        self.end_time.setEnabled(self.has_time.isChecked() and self.has_end.isChecked())
        repeating = bool(self.repeat.currentData())
        self.has_until.setEnabled(repeating)
        self.until.setEnabled(repeating and self.has_until.isChecked())

    def _accept(self):
        if not self.title.text().strip():
            QMessageBox.warning(self, "일정", "제목을 입력해 주세요.")
            return
        self.accept()

    def values(self) -> dict:
        timed = self.has_time.isChecked()
        return {
            "title": self.title.text().strip(),
            "date": _iso(self.date.date()),
            "time": self.time.time().toString("HH:mm") if timed else "",
            "end_time": self.end_time.time().toString("HH:mm") if timed and self.has_end.isChecked() else "",
            "note": self.note.text().strip(),
            "repeat": self.repeat.currentData(),
            "repeat_until": _iso(self.until.date()) if self.repeat.currentData() and self.has_until.isChecked() else "",
        }


# ---------------------------------------------------------------- 캘린더 창
class CalendarDialog(QDialog):
    """대화하면서 같이 볼 수 있도록 모달이 아닌 창으로 연다."""

    def __init__(self, db_path: Path, parent=None):
        super().__init__(parent)
        self.store = cal.CalendarStore(db_path)
        self.setWindowTitle("📅 캘린더")
        self.setStyleSheet(style.calendar_qss())
        self.resize(1180, 740)
        self.setWindowFlag(Qt.WindowMinMaxButtonsHint, True)

        split = QSplitter(Qt.Horizontal)
        split.addWidget(self._build_calendar())
        right = QSplitter(Qt.Vertical)
        right.addWidget(self._build_events_panel())
        right.addWidget(self._build_todos_panel())
        right.setSizes([380, 360])
        right.setChildrenCollapsible(False)
        split.addWidget(right)
        split.setSizes([800, 360])
        split.setChildrenCollapsible(False)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.addWidget(split)
        self.reload()

    # ---- 왼쪽: 달력 ----
    def _build_calendar(self) -> QWidget:
        w = QFrame(objectName="panel")
        v = QVBoxLayout(w)
        v.setContentsMargins(10, 10, 10, 10)
        nav = QHBoxLayout()
        prev_btn = QPushButton("◀", objectName="navBtn")
        next_btn = QPushButton("▶", objectName="navBtn")
        today_btn = QPushButton("오늘", objectName="navBtn")
        self.month_label = QLabel(objectName="monthTitle")
        nav.addWidget(self.month_label)
        nav.addStretch(1)
        nav.addWidget(prev_btn)
        nav.addWidget(today_btn)
        nav.addWidget(next_btn)
        v.addLayout(nav)

        self.calendar = MonthView()
        self.calendar.selectionChanged.connect(self._day_changed)
        self.calendar.currentPageChanged.connect(lambda *_: self._month_changed())
        prev_btn.clicked.connect(self.calendar.showPreviousMonth)
        next_btn.clicked.connect(self.calendar.showNextMonth)
        today_btn.clicked.connect(lambda: (self.calendar.setSelectedDate(QDate.currentDate()),
                                           self.calendar.showToday()))
        v.addWidget(self.calendar, 1)
        return w

    def _month_changed(self):
        self.month_label.setText(f"{self.calendar.yearShown()}년 {self.calendar.monthShown()}월")
        self._load_month()

    def _load_month(self):
        """보이는 6주(앞뒤 달 일부 포함)의 일정과 할 일 개수를 불러와 달력에 넘긴다."""
        y, m = self.calendar.yearShown(), self.calendar.monthShown()
        start = date(y, m, 1) - timedelta(days=7)
        end = date(y + (m == 12), m % 12 + 1, 1) + timedelta(days=14)
        events: dict[str, list[dict]] = {}
        for e in self.store.events_between(start.isoformat(), end.isoformat()):
            events.setdefault(e["date"], []).append(e)
        counts: dict[str, list[int]] = {}
        for t in self.store.todos_between(start.isoformat(), end.isoformat()):
            c = counts.setdefault(t["due_date"], [0, 0])
            c[0] += bool(t["done"])
            c[1] += 1
        self.calendar.events = events
        self.calendar.todo_counts = {k: (a, b) for k, (a, b) in counts.items()}
        self.calendar.updateCells()

    # ---- 오른쪽 위: 일정 ----
    def _build_events_panel(self) -> QWidget:
        w = QFrame(objectName="panel")
        v = QVBoxLayout(w)
        v.setContentsMargins(12, 10, 12, 10)
        self.events_title = QLabel(objectName="panelTitle")
        v.addWidget(self.events_title)
        self.event_list = QListWidget()
        self.event_list.setWordWrap(True)
        self.event_list.itemDoubleClicked.connect(lambda *_: self.edit_event())
        self.event_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.event_list.customContextMenuRequested.connect(self._event_menu)
        v.addWidget(self.event_list, 1)

        # 바로 추가하는 칸: [□ 시간 09:00] [제목] / [메모] [추가]
        row1 = QHBoxLayout()
        self.ev_has_time = QCheckBox("시간")
        self.ev_time = QTimeEdit(QTime(9, 0))
        self.ev_time.setDisplayFormat("HH:mm")
        self.ev_time.setEnabled(False)
        self.ev_has_time.toggled.connect(self.ev_time.setEnabled)
        self.ev_title = QLineEdit()
        self.ev_title.setPlaceholderText("일정 (예: 운영체제 기말시험)")
        row1.addWidget(self.ev_has_time)
        row1.addWidget(self.ev_time)
        row1.addWidget(self.ev_title, 1)
        row2 = QHBoxLayout()
        self.ev_note = QLineEdit()
        self.ev_note.setPlaceholderText("메모 (선택)")
        self.ev_repeat = QComboBox()
        for k, label in cal.REPEATS.items():
            self.ev_repeat.addItem(label, k)
        self.ev_repeat.setToolTip("반복 일정 (예: 매주 수업, 매월 카드값)")
        add = QPushButton("추가", objectName="addBtn")
        add.clicked.connect(self.add_event)
        self.ev_title.returnPressed.connect(self.add_event)
        self.ev_note.returnPressed.connect(self.add_event)
        row2.addWidget(self.ev_repeat)
        row2.addWidget(self.ev_note, 1)
        row2.addWidget(add)
        v.addLayout(row1)
        v.addLayout(row2)
        hint = QLabel("더블클릭: 수정 · 우클릭: 삭제", objectName="panelSub")
        v.addWidget(hint)
        return w

    def _reload_events(self):
        d = self.calendar.selectedDate()
        self.events_title.setText(f"📅 {d.month()}월 {d.day()}일 ({WEEKDAYS[d.dayOfWeek() - 1]}) 일정")
        self.event_list.clear()
        for e in self.store.events_between(_iso(d), _iso(d)):
            when = (e["time"] + (f"~{e['end_time']}" if e.get("end_time") else "")) if e.get("time") else "하루 종일"
            rep = f"   🔁 {cal.repeat_label(e)}" if e.get("repeat") else ""
            it = QListWidgetItem(f"{when}   {e['title']}{rep}" + (f"\n          {e['note']}" if e.get("note") else ""))
            it.setData(Qt.UserRole, e["id"])
            self.event_list.addItem(it)
        if not self.event_list.count():
            it = QListWidgetItem("일정이 없어요")
            it.setFlags(Qt.NoItemFlags)
            it.setForeground(QBrush(QColor(style.P["faint"])))
            self.event_list.addItem(it)

    def add_event(self):
        title = self.ev_title.text().strip()
        if not title:
            self.ev_title.setFocus()
            return
        time_ = self.ev_time.time().toString("HH:mm") if self.ev_has_time.isChecked() else None
        if self._try(lambda: self.store.add_event(title, _iso(self.calendar.selectedDate()), time_,
                                                  note=self.ev_note.text().strip(),
                                                  repeat=self.ev_repeat.currentData())):
            self.ev_title.clear()
            self.ev_note.clear()
            self.ev_repeat.setCurrentIndex(0)
            self.ev_title.setFocus()

    def edit_event(self):
        eid = self._selected_id(self.event_list)
        if eid is None:
            return
        dlg = EventDialog(self, self.store.get_event(eid))
        if dlg.exec():
            v = dlg.values()
            self._try(lambda: self.store.update_event(eid, **v))
            if not v["repeat"]:
                self.calendar.setSelectedDate(_qdate(v["date"]))

    def delete_event(self):
        eid = self._selected_id(self.event_list)
        if eid is None:
            return
        e = self.store.get_event(eid)
        if e.get("repeat"):
            day = _iso(self.calendar.selectedDate())
            box = QMessageBox(QMessageBox.Question, "반복 일정 삭제",
                              f"'{e['title']}'은(는) 반복 일정이에요 ({cal.repeat_label(e)}).", parent=self)
            only = box.addButton("이 날만 삭제", QMessageBox.AcceptRole)
            all_ = box.addButton("반복 전체 삭제", QMessageBox.DestructiveRole)
            box.addButton("취소", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is only:
                self._try(lambda: self.store.skip_occurrence(eid, day))
            elif box.clickedButton() is all_:
                self._try(lambda: self.store.delete_event(eid))
            return
        if QMessageBox.question(self, "일정 삭제", f"'{e['title']}' 일정을 삭제할까요?") == QMessageBox.Yes:
            self._try(lambda: self.store.delete_event(eid))

    def _event_menu(self, pos):
        if self._selected_id(self.event_list) is None:
            return
        menu = QMenu(self)
        menu.addAction("수정", self.edit_event)
        menu.addAction("삭제", self.delete_event)
        menu.exec(self.event_list.mapToGlobal(pos))

    # ---- 오른쪽 아래: 할 일 ----
    def _build_todos_panel(self) -> QWidget:
        w = QFrame(objectName="panel")
        v = QVBoxLayout(w)
        v.setContentsMargins(12, 10, 12, 10)
        head = QHBoxLayout()
        self.todos_title = QLabel(objectName="panelTitle")
        self.todos_progress = QLabel(objectName="panelSub")
        head.addWidget(self.todos_title)
        head.addStretch(1)
        head.addWidget(self.todos_progress)
        v.addLayout(head)
        self.todo_list = QListWidget()
        self.todo_list.itemChanged.connect(self._todo_changed)
        self.todo_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.todo_list.customContextMenuRequested.connect(self._todo_menu)
        v.addWidget(self.todo_list, 1)
        self.todo_input = QLineEdit()
        self.todo_input.setPlaceholderText("할 일 입력 후 Enter")
        self.todo_input.returnPressed.connect(self.add_todo)
        v.addWidget(self.todo_input)
        v.addWidget(QLabel("체크: 했음 · 더블클릭: 고치기 · 우클릭: 삭제", objectName="panelSub"))
        return w

    def _reload_todos(self):
        d = self.calendar.selectedDate()
        self.todos_title.setText(f"✅ {d.month()}월 {d.day()}일 할 일")
        todos = self.store.todos_between(_iso(d), _iso(d))
        self.todos_progress.setText(f"{sum(t['done'] for t in todos)}/{len(todos)} 완료" if todos else "")
        self.todo_list.blockSignals(True)
        self.todo_list.clear()
        for t in todos:
            it = QListWidgetItem(t["title"])
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsEditable)
            it.setCheckState(Qt.Checked if t["done"] else Qt.Unchecked)
            it.setData(Qt.UserRole, t["id"])
            it.setData(Qt.UserRole + 1, (t["title"], bool(t["done"])))  # 무엇이 바뀌었는지 비교용
            if t["done"]:
                f = it.font(); f.setStrikeOut(True); it.setFont(f)
                it.setForeground(QBrush(QColor(style.P["faint"])))
            self.todo_list.addItem(it)
        if not todos:
            it = QListWidgetItem("할 일이 없어요")
            it.setFlags(Qt.NoItemFlags)
            it.setForeground(QBrush(QColor(style.P["faint"])))
            self.todo_list.addItem(it)
        self.todo_list.blockSignals(False)

    def add_todo(self):
        title = self.todo_input.text().strip()
        if title and self._try(lambda: self.store.add_todo(title, _iso(self.calendar.selectedDate()))):
            self.todo_input.clear()

    def _todo_changed(self, it: QListWidgetItem):
        tid = it.data(Qt.UserRole)
        if tid is None:
            return
        old_title, old_done = it.data(Qt.UserRole + 1)
        title, done = it.text().strip(), it.checkState() == Qt.Checked
        if done != old_done:
            self._try(lambda: self.store.update_todo(tid, done=done))
        elif title != old_title:
            if title:
                self._try(lambda: self.store.update_todo(tid, title=title))
            else:
                self.reload()  # 비우면 되돌림

    def delete_todo(self):
        tid = self._selected_id(self.todo_list)
        if tid is not None:
            self._try(lambda: self.store.delete_todo(tid))

    def _todo_menu(self, pos):
        if self._selected_id(self.todo_list) is None:
            return
        menu = QMenu(self)
        menu.addAction("고치기", lambda: self.todo_list.editItem(self.todo_list.currentItem()))
        menu.addAction("내일로 미루기", self._todo_to_tomorrow)
        menu.addAction("삭제", self.delete_todo)
        menu.exec(self.todo_list.mapToGlobal(pos))

    def _todo_to_tomorrow(self):
        tid = self._selected_id(self.todo_list)
        if tid is not None:
            nxt = _iso(self.calendar.selectedDate().addDays(1))
            self._try(lambda: self.store.update_todo(tid, due_date=nxt))

    # ---- 공통 ----
    def _selected_id(self, lst: QListWidget):
        it = lst.currentItem()
        return it.data(Qt.UserRole) if it and it.data(Qt.UserRole) is not None else None

    def _try(self, fn) -> bool:
        try:
            fn()
            ok = True
        except cal.CalendarError as e:
            QMessageBox.warning(self, "캘린더", str(e))
            ok = False
        self.reload()
        return ok

    def _day_changed(self):
        self._reload_events()
        self._reload_todos()
        self.calendar.updateCells()

    def apply_theme(self):
        self.setStyleSheet(style.calendar_qss())
        self.calendar.apply_weekday_colors()
        self.reload()

    def reload(self):
        """AI가 캘린더를 바꿨을 때도 불린다."""
        self._month_changed()
        self._reload_events()
        self._reload_todos()

    def closeEvent(self, e):
        self.hide()  # 닫아도 다시 열 때 빠르게
        e.ignore()
