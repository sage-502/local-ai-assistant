"""반복 작업 관리 창: 목록(켜기/끄기), 추가·수정·삭제, 지금 실행해 보기."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import (
    QCheckBox,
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


class RoutineDialog(QDialog):
    """main: MainWindow (지금 실행해 보기에 쓴다)."""

    def __init__(self, store: R.RoutineStore, main, parent=None):
        super().__init__(parent)
        self.store, self.main = store, main
        self.setWindowTitle("반복 작업")
        self.resize(560, 380)
        v = QVBoxLayout(self)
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
        close = QPushButton("닫기")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        v.addLayout(row)
        if main.tray_available() and not main.settings.get("close_to_tray"):
            warn = QLabel("팁: ⚙ 설정에서 '창을 닫아도 트레이에서 계속 실행'을 켜 두면 창을 닫아도 알림이 와요.")
            warn.setStyleSheet(f"color: {style.P['muted']};")
            warn.setWordWrap(True)
            v.addWidget(warn)
        self.reload()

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
