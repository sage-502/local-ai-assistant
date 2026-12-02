"""미니 창: 화면 구석에 작게 떠 있는 대화 창 (항상 위, 끌어서 옮기기, 접기).

+-----------------+
|   대화          |   ← 펼치면 막대 위쪽으로 열린다
|                 |
|-----------------|
| AI 비서     ▲   |   ← 막대는 아래에 고정. 접으면 이것만 남는다
+-----------------+

대화 화면(말풍선·입력창 묶음)은 새로 만들지 않고 전체 창에서 옮겨 끼운다. 그래서 음성 입력,
파일 첨부, 읽어주기, 캘린더 연동이 전체 창과 똑같이 동작한다.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QFontMetrics, QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizeGrip,
    QVBoxLayout,
    QWidget,
)

STYLE = """
QFrame#miniFrame { background: #f7f7f8; border: 1px solid #d1d5db; border-radius: 12px; }
QWidget#miniHeader { background: #20232a; border-bottom-left-radius: 12px; border-bottom-right-radius: 12px; }
QWidget#miniHeader[collapsed="true"] { border-top-left-radius: 12px; border-top-right-radius: 12px; }
QLabel#miniTitle { color: white; font-weight: bold; }
QLabel#miniPreview { color: #cbd5e1; }
QPushButton#miniBtn { color: #e5e7eb; background: transparent; border: none; font-size: 14px; padding: 2px 6px; border-radius: 6px; }
QPushButton#miniBtn:hover { background: #3a3f4b; }
"""

HEADER_H = 36
MARGIN = 8  # 그림자 자리


class MiniWindow(QWidget):
    restore_requested = Signal()
    close_requested = Signal()
    geometry_changed = Signal()

    def __init__(self):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("로컬 AI 비서")
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(300)
        self.collapsed = False
        self._expanded_h = 300
        self._drag: QPoint | None = None
        self._closing = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(MARGIN, MARGIN, MARGIN, MARGIN)
        self.frame = QFrame(objectName="miniFrame")
        shadow = QGraphicsDropShadowEffect(blurRadius=18, xOffset=0, yOffset=2)
        shadow.setColor(Qt.gray)
        self.frame.setGraphicsEffect(shadow)
        outer.addWidget(self.frame)
        v = QVBoxLayout(self.frame)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        # 머리줄: 끌어서 옮기기, 제목/미리보기, 접기·전체 창·닫기
        self.header = QWidget(objectName="miniHeader")
        self.header.setFixedHeight(HEADER_H)
        self.header.setCursor(Qt.SizeAllCursor)
        h = QHBoxLayout(self.header)
        h.setContentsMargins(12, 0, 6, 0)
        self.title = QLabel("🤖 로컬 AI 비서", objectName="miniTitle")
        self.preview = QLabel(objectName="miniPreview")
        self.preview.hide()
        h.addWidget(self.title)
        h.addWidget(self.preview, 1)
        h.addStretch(0)
        h.addWidget(self._btn("⤢", "전체 창으로 (Ctrl+Shift+M)", self.restore_requested.emit))
        h.addWidget(self._btn("✕", "앱 닫기", self.close_requested.emit))
        self.fold_btn = self._btn("▼", "대화 접기", self.toggle_collapsed)
        h.addWidget(self.fold_btn)

        # 몸통(위): 전체 창에서 옮겨 온 대화 화면이 들어갈 자리
        self.body = QWidget()
        body_v = QVBoxLayout(self.body)
        body_v.setContentsMargins(0, 0, 0, 0)
        body_v.setSpacing(0)
        # 창이 위로 자라므로 크기 손잡이는 오른쪽 위 모서리
        grip_row = QHBoxLayout()
        grip_row.setContentsMargins(0, 2, 2, 0)
        grip_row.addStretch(1)
        self.grip = QSizeGrip(self.body)
        self.grip.setToolTip("끌어서 크기 바꾸기")
        grip_row.addWidget(self.grip, 0, Qt.AlignRight | Qt.AlignTop)
        body_v.addLayout(grip_row)
        self.body_layout = QVBoxLayout()
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        body_v.addLayout(self.body_layout, 1)
        v.addWidget(self.body, 1)
        v.addWidget(self.header)  # 막대는 맨 아래

    def _btn(self, text: str, tip: str, slot) -> QPushButton:
        b = QPushButton(text, objectName="miniBtn")
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(slot)
        return b

    # ---- 대화 화면 끼우기 / 빼기 ----
    def set_panel(self, panel: QWidget):
        self.body_layout.addWidget(panel)
        panel.show()

    def take_panel(self, panel: QWidget):
        self.body_layout.removeWidget(panel)

    # ---- 접기 ----
    def toggle_collapsed(self):
        self.set_collapsed(not self.collapsed)

    def set_collapsed(self, collapsed: bool):
        if collapsed == self.collapsed:
            return
        bottom = self.geometry().bottom()  # 막대 위치를 그대로 두기 위해
        if collapsed:
            self._expanded_h = self.height()
        self.collapsed = collapsed
        self.body.setVisible(not collapsed)
        self.fold_btn.setText("▲" if collapsed else "▼")
        self.fold_btn.setToolTip("대화 펼치기" if collapsed else "대화 접기")
        self.header.setProperty("collapsed", collapsed)
        self.header.style().unpolish(self.header)
        self.header.style().polish(self.header)
        if collapsed:
            h = HEADER_H + MARGIN * 2
            self.setFixedHeight(h)
        else:
            self.setMinimumHeight(220)
            self.setMaximumHeight(16777215)
            h = max(self._expanded_h, 220)
            self.resize(self.width(), h)
            self.show_preview("")
        self.move(self.x(), bottom - h + 1)  # 아래 끝 고정 → 위로 열리고 아래로 닫힘
        self.geometry_changed.emit()

    def show_preview(self, text: str):
        """접혀 있을 때 머리줄에 짧게 보여줄 내용 (새 답의 첫 줄, '답하는 중…' 등)."""
        text = " ".join(text.split())
        if not text or not self.collapsed:
            self.preview.hide()
            self.title.setText("🤖 로컬 AI 비서")
            return
        self.title.setText("🤖")
        fm = QFontMetrics(self.preview.font())
        self.preview.setText(fm.elidedText(text, Qt.ElideRight, max(80, self.width() - 140)))
        self.preview.setToolTip(text)
        self.preview.show()

    # ---- 위치 ----
    def place_default(self):
        """처음엔 화면 오른쪽 아래 구석."""
        screen = QGuiApplication.primaryScreen().availableGeometry()
        w, h = 380, 340
        self.setGeometry(screen.right() - w - 16, screen.bottom() - h - 16, w, h)

    def restore_geometry(self, geo: list | None, collapsed: bool):
        """geo = [x, 막대 아래 끝 y, 너비, 펼쳤을 때 높이]"""
        if geo and len(geo) == 4:
            x, bottom, w, h = geo
            rect = QRect(x, bottom - h + 1, w, h)
            # 모니터 구성이 바뀌어 화면 밖이면 기본 위치로
            if any(s.availableGeometry().intersects(rect) for s in QGuiApplication.screens()):
                self.setGeometry(rect)
                self._expanded_h = h
            else:
                self.place_default()
        else:
            self.place_default()
        if collapsed:
            self.set_collapsed(True)

    def saved_geometry(self) -> list[int]:
        g = self.geometry()
        return [g.x(), g.bottom(), g.width(), self._expanded_h if self.collapsed else g.height()]

    # ---- 머리줄 끌어서 옮기기 ----
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.header.geometry().translated(self.frame.pos()).contains(e.position().toPoint()):
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            self._drag = None
            self.geometry_changed.emit()
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        # 머리줄을 더블클릭해도 접기/펼치기
        if self.header.geometry().translated(self.frame.pos()).contains(e.position().toPoint()):
            self.toggle_collapsed()
        super().mouseDoubleClickEvent(e)

    def closeEvent(self, e):
        # Alt+F4 등으로 닫으면 앱 전체를 닫는다 (전체 창이 숨겨져 있으므로)
        if not self._closing:
            e.ignore()
            self.close_requested.emit()
            return
        super().closeEvent(e)

    def force_close(self):
        self._closing = True
        self.close()
