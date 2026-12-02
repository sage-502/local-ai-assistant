"""반복 작업 관리 창: 목록(켜기/끄기), 추가·수정·삭제, 지금 실행해 보기."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QDateTime, Qt, QTime
from PySide6.QtWidgets import (
    QCheckBox,
    QDateTimeEdit,
    QSpinBox,
    QTabWidget,
    QWidget,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTimeEdit,
    QVBoxLayout,
)

from . import reminders as RM
from . import routines as R
from . import style
from .clock import WEEKDAYS


class RoutineEditDialog(QDialog):
    def __init__(self, parent, r: R.Routine):
        super().__init__(parent)
        self.r = r
        self.setWindowTitle("반복 작업 수정" if r.id else "반복 작업 추가")
        self.resize(460, 0)
        form = QFormLayout(self)
        form.setVerticalSpacing(10)

        self.name = QLineEdit(r.name)
        self.name.setPlaceholderText("예: 아침 브리핑")
        form.addRow("이름", self.name)

        self.kind = QComboBox()
        for k, label in R.KINDS.items():
            self.kind.addItem(label, k)
        self.kind.setCurrentIndex(list(R.KINDS).index(r.kind))
        self.time = QTimeEdit(QTime.fromString(r.time, "HH:mm"))
        self.time.setDisplayFormat("HH:mm")
        when = QHBoxLayout()
        when.addWidget(self.time)
        when.addWidget(self.kind, 1)
        form.addRow("언제", when)

        days = QHBoxLayout()
        self.day_boxes = []
        for i, name in enumerate(WEEKDAYS):
            cb = QCheckBox(name)
            cb.setChecked(r.days[i] == "1")
            self.day_boxes.append(cb)
            days.addWidget(cb)
        form.addRow("요일", days)
        quick = QHBoxLayout()
        for label, mask in (("매일", "1111111"), ("평일", "1111100"), ("주말", "0000011")):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, m=mask: [cb.setChecked(m[i] == "1") for i, cb in enumerate(self.day_boxes)])
            quick.addWidget(b)
        quick.addStretch(1)
        form.addRow("", quick)

        self.content = QComboBox()
        for k, label in R.CONTENTS.items():
            self.content.addItem(label, k)
        self.content.setCurrentIndex(list(R.CONTENTS).index(r.content))
        form.addRow("알릴 내용", self.content)
        self.message = QLineEdit(r.message)
        self.message.setPlaceholderText("예: 물 마실 시간이에요 💧")
        form.addRow("메시지", self.message)
        self.weather = QCheckBox("브리핑에 오늘 날씨 넣기 (날씨·웹 검색이 켜져 있을 때)")
        self.weather.setChecked(r.weather)
        form.addRow("", self.weather)

        self.notify = QCheckBox("알림 카드 (화면 오른쪽 아래에 전체 내용, 닫을 때까지 유지)")
        self.notify.setChecked(r.notify)
        self.speak = QCheckBox("소리 내어 읽기")
        self.speak.setChecked(r.speak)
        self.popup = QCheckBox("앱 창 띄우기")
        self.popup.setChecked(r.popup)
        how = QVBoxLayout()
        for cb in (self.notify, self.speak, self.popup):
            how.addWidget(cb)
        form.addRow("알리는 방법", how)
        hint = QLabel("알림은 언제나 사이드바의 '🔔 반복 알림' 대화에도 남아요.")
        hint.setStyleSheet(f"color: {style.P['muted']};")
        form.addRow("", hint)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("저장")
        buttons.button(QDialogButtonBox.Cancel).setText("취소")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.content.currentIndexChanged.connect(self._sync)
        self._sync()

    def _sync(self):
        c = self.content.currentData()
        self.message.setEnabled(c == "custom")
        self.weather.setEnabled(c == "briefing")

    def _accept(self):
        if not self.name.text().strip():
            QMessageBox.warning(self, "반복 작업", "이름을 입력해 주세요.")
            return
        if not any(cb.isChecked() for cb in self.day_boxes):
            QMessageBox.warning(self, "반복 작업", "요일을 하나 이상 골라 주세요.")
            return
        if self.content.currentData() == "custom" and not self.message.text().strip():
            QMessageBox.warning(self, "반복 작업", "알릴 메시지를 입력해 주세요.")
            return
        self.accept()

    def routine(self) -> R.Routine:
        r = self.r
        r.name = self.name.text().strip()
        r.kind = self.kind.currentData()
        new_time = self.time.time().toString("HH:mm")
        if new_time != r.time:
            r.last_run = ""  # 시각을 바꾸면 오늘 다시 알릴 수 있게
        r.time = new_time
        r.days = "".join("1" if cb.isChecked() else "0" for cb in self.day_boxes)
        r.content = self.content.currentData()
        r.message = self.message.text().strip()
        r.weather = self.weather.isChecked()
        r.notify, r.speak, r.popup = self.notify.isChecked(), self.speak.isChecked(), self.popup.isChecked()
        return r


class ReminderEditDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("알림 추가")
        form = QFormLayout(self)
        self.text = QLineEdit()
        self.text.setPlaceholderText("예: 빨래 꺼내기")
        form.addRow("알릴 말", self.text)
        self.when = QDateTimeEdit(QDateTime.currentDateTime().addSecs(30 * 60))
        self.when.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.when.setCalendarPopup(True)
        form.addRow("언제", self.when)
        hint = QLabel("대화창에 \"30분 뒤에 빨래 꺼내라고 알려줘\"처럼 말해도 돼요.")
        hint.setStyleSheet(f"color: {style.P['muted']};")
        form.addRow("", hint)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("저장")
        buttons.button(QDialogButtonBox.Cancel).setText("취소")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _accept(self):
        if not self.text.text().strip():
            QMessageBox.warning(self, "알림", "알릴 말을 입력해 주세요.")
            return
        if self.due() <= datetime.now():
            QMessageBox.warning(self, "알림", "지금보다 뒤의 시각을 골라 주세요.")
            return
        self.accept()

    def due(self) -> datetime:
        return self.when.dateTime().toPython().replace(second=0, microsecond=0)


class RoutineDialog(QDialog):
    """main: MainWindow (지금 실행해 보기, 알림 저장소·설정에 쓴다)."""

    def __init__(self, store: R.RoutineStore, main, parent=None):
        super().__init__(parent)
        self.store, self.main = store, main
        self.setWindowTitle("알림과 반복 작업")
        self.resize(580, 440)
        outer = QVBoxLayout(self)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)

        # ---- 반복 작업 탭 ----
        page = QWidget()
        v = QVBoxLayout(page)
        info = QLabel("정해진 때가 되면 알려줘요. 체크를 끄면 쉬어요. (앱이 켜져 있어야 동작해요)")
        info.setStyleSheet(f"color: {style.P['muted']};")
        info.setWordWrap(True)
        v.addWidget(info)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.itemChanged.connect(self._toggled)
        self.list.itemDoubleClicked.connect(lambda *_: self.edit())
        v.addWidget(self.list, 1)
        row = QHBoxLayout()
        for text, fn in (("추가", self.add), ("수정", self.edit), ("삭제", self.delete), ("지금 실행해 보기", self.try_now)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        self.tabs.addTab(page, "반복 작업")

        # ---- 알림 탭: 한 번만 울리는 알림 + 일정 시작 전 알림 ----
        page = QWidget()
        v = QVBoxLayout(page)
        info = QLabel("한 번만 울리는 알림이에요. 대화창에 \"30분 뒤에 빨래 꺼내라고 알려줘\", "
                      "\"내일 9시에 은행 가라고 알려줘\"처럼 말해도 예약돼요.")
        info.setStyleSheet(f"color: {style.P['muted']};")
        info.setWordWrap(True)
        v.addWidget(info)
        self.rem_list = QListWidget()
        v.addWidget(self.rem_list, 1)
        row = QHBoxLayout()
        for text, fn in (("추가", self.add_reminder), ("삭제", self.delete_reminder)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        ev = QHBoxLayout()
        ev.addWidget(QLabel("캘린더 일정 시작"))
        self.alert_min = QSpinBox()
        self.alert_min.setRange(0, 180)
        self.alert_min.setSuffix("분 전")
        self.alert_min.setSpecialValueText("알리지 않음")
        self.alert_min.setValue(int(main.settings.get("event_alert_minutes") or 0))
        self.alert_min.valueChanged.connect(self._alert_min_changed)
        ev.addWidget(self.alert_min)
        ev.addWidget(QLabel("에 알림 카드 띄우기 (시각이 있는 일정만)"))
        ev.addStretch(1)
        v.addLayout(ev)
        self.tabs.addTab(page, "알림")

        bottom = QHBoxLayout()
        if main.tray_available() and not main.settings.get("close_to_tray"):
            warn = QLabel("팁: ⚙ 설정에서 '창을 닫아도 트레이에서 계속 실행'을 켜 두면 창을 닫아도 알림이 와요.")
            warn.setStyleSheet(f"color: {style.P['muted']};")
            warn.setWordWrap(True)
            bottom.addWidget(warn, 1)
        else:
            bottom.addStretch(1)
        close = QPushButton("닫기")
        close.clicked.connect(self.accept)
        bottom.addWidget(close)
        outer.addLayout(bottom)
        self.reload()
        self.reload_reminders()

    # ---- 알림 ----
    def reload_reminders(self):
        self.rem_list.clear()
        items = self.main.reminder_store.pending()
        for r in items:
            due = datetime.fromtimestamp(r["due_at"])
            it = QListWidgetItem(f"⏰ {RM.when_text(due)}  ·  {r['text']}")
            it.setData(Qt.UserRole, r["id"])
            self.rem_list.addItem(it)
        if not items:
            it = QListWidgetItem("예약된 알림이 없어요.")
            it.setFlags(Qt.NoItemFlags)
            self.rem_list.addItem(it)

    def add_reminder(self):
        dlg = ReminderEditDialog(self)
        if dlg.exec():
            self.main.reminder_store.add(dlg.text.text().strip(), dlg.due())
            self.reload_reminders()

    def delete_reminder(self):
        it = self.rem_list.currentItem()
        if it and it.data(Qt.UserRole):
            self.main.reminder_store.delete(it.data(Qt.UserRole))
            self.reload_reminders()

    def _alert_min_changed(self, v: int):
        self.main.settings["event_alert_minutes"] = v
        self.main.storage.save_settings({"event_alert_minutes": v})

    def reload(self):
        self.list.blockSignals(True)
        self.list.clear()
        for r in self.store.all():
            what = R.CONTENTS[r.content] if r.content != "custom" else f"“{r.message}”"
            it = QListWidgetItem(f"{r.name}\n    {r.when_text()} · {what}")
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if r.enabled else Qt.Unchecked)
            it.setData(Qt.UserRole, r.id)
            self.list.addItem(it)
        self.list.blockSignals(False)

    def _selected(self) -> R.Routine | None:
        it = self.list.currentItem()
        return self.store.get(it.data(Qt.UserRole)) if it else None

    def _toggled(self, it: QListWidgetItem):
        r = self.store.get(it.data(Qt.UserRole))
        r.enabled = it.checkState() == Qt.Checked
        self.store.save(r)

    def add(self):
        dlg = RoutineEditDialog(self, R.Routine(name=""))
        if dlg.exec():
            self.store.save(dlg.routine())
            self.reload()

    def edit(self):
        r = self._selected()
        if r:
            dlg = RoutineEditDialog(self, r)
            if dlg.exec():
                self.store.save(dlg.routine())
                self.reload()

    def delete(self):
        r = self._selected()
        if r and QMessageBox.question(self, "반복 작업", f"'{r.name}'을(를) 삭제할까요?") == QMessageBox.Yes:
            self.store.delete(r.id)
            self.reload()

    def try_now(self):
        r = self._selected()
        if r:
            self.main.run_routine(r, test=True)
