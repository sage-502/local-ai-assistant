"""알림 카드: 화면 오른쪽 아래에 뜨는 앱 자체 알림.

윈도우 기본 알림(토스트)은 서너 줄이 넘으면 잘려서 브리핑 같은 긴 내용에 맞지 않는다.
이 카드는 내용 전체를 보여주고(길면 스크롤), 직접 닫을 때까지 남아 있으며, 떠도 포커스를 빼앗지 않는다.
"""
from __future__ import annotations

import math
from datetime import datetime

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QTextDocument
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import style

WIDTH = 400
MARGIN = 10      # 그림자 자리
GAP = 8          # 카드 사이 간격
_open_cards: list["NotifyCard"] = []


def _qss() -> str:
    p = style.P
    s = style.T.size
    return f"""
QFrame#card {{ background: {p['surface']}; border: 1px solid {p['border']}; border-radius: 14px; }}
QWidget#cardHead {{ background: {p['accent']}; border-top-left-radius: 14px; border-top-right-radius: 14px; }}
QLabel#cardTitle {{ color: white; font-weight: bold; font-size: {s}px; }}
QLabel#cardTime {{ color: rgba(255,255,255,0.8); font-size: {s - 3}px; }}
QPushButton#cardClose {{ background: transparent; border: none; border-radius: 6px; padding: 4px; }}
QPushButton#cardClose:hover {{ background: rgba(255,255,255,0.18); }}
QScrollArea {{ background: transparent; border: none; }}
QWidget#cardBody {{ background: transparent; }}
QLabel#cardText {{ color: {p['text']}; background: transparent; }}
QPushButton#cardPrimary {{ background: {p['accent']}; color: white; border: none; border-radius: 8px; padding: 6px 12px; font-weight: bold; }}
QPushButton#cardPrimary:hover {{ background: {p['accent_hover']}; }}
QPushButton#cardSecondary {{ background: transparent; color: {p['muted']}; border: 1px solid {p['border']}; border-radius: 8px; padding: 6px 12px; }}
QPushButton#cardSecondary:hover {{ background: {p['hover']}; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {p['scroll']}; border-radius: 3px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
"""


class NotifyCard(QWidget):
    open_requested = Signal()

    def __init__(self, title: str, text: str, open_label: str = "대화에서 보기", extra=None):
        """extra: (버튼 글, 눌렀을 때 할 일) — 예: ("5분 뒤 다시", 다시 알리기)"""
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint  # Tool: 작업 표시줄에 안 뜸
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)  # 떠도 지금 쓰던 창의 포커스를 빼앗지 않게
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setStyleSheet(_qss())
        self.setFixedWidth(WIDTH + MARGIN * 2)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(MARGIN, MARGIN, MARGIN, MARGIN)
        card = QFrame(objectName="card")
        shadow = QGraphicsDropShadowEffect(blurRadius=20, xOffset=0, yOffset=3)
        shadow.setColor(QColor(style.P["shadow"]))
        card.setGraphicsEffect(shadow)
        outer.addWidget(card)
        v = QVBoxLayout(card)
        v.setContentsMargins(0, 0, 0, 12)
        v.setSpacing(0)

        head = QWidget(objectName="cardHead")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(14, 8, 6, 8)
        t = QLabel(title, objectName="cardTitle")
        when = QLabel(datetime.now().strftime("%H:%M"), objectName="cardTime")
        close = QPushButton(objectName="cardClose")
        close.setToolTip("닫기")
        close.setCursor(Qt.PointingHandCursor)
        style.set_icon(close, "close", "white", 12)
        close.clicked.connect(self.dismiss)
        hl.addWidget(t, 1)
        hl.addWidget(when)
        hl.addWidget(close)
        v.addWidget(head)

        # 내용: 말풍선과 같은 방식(마크다운 → HTML)으로 그린다. 길면 스크롤
        self.text = QLabel(objectName="cardText")
        self.text.setTextFormat(Qt.RichText)
        self.text.setWordWrap(True)
        self.text.setOpenExternalLinks(True)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        self.text.setFont(style.font())
        html = style.to_html(text)
        self.text.setText(html)
        body = QWidget(objectName="cardBody")
        bl = QVBoxLayout(body)
        bl.setContentsMargins(16, 12, 16, 4)
        bl.addWidget(self.text)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(body)
        v.addWidget(self.scroll)

        # 내용 높이에 맞추되 화면의 60%까지만 (넘으면 스크롤)
        doc = QTextDocument()
        doc.setDefaultFont(self.text.font())
        doc.setDocumentMargin(0)
        doc.setHtml(html)
        doc.setTextWidth(WIDTH - 32 - 10)
        screen = QGuiApplication.primaryScreen().availableGeometry()
        want = math.ceil(doc.size().height()) + 24
        self.scroll.setFixedHeight(max(60, min(want, int(screen.height() * 0.6))))

        btns = QHBoxLayout()
        btns.setContentsMargins(16, 8, 16, 0)
        btns.addStretch(1)
        later = QPushButton("닫기", objectName="cardSecondary")
        later.setCursor(Qt.PointingHandCursor)
        later.clicked.connect(self.dismiss)
        open_btn = QPushButton(open_label, objectName="cardPrimary")
        open_btn.setCursor(Qt.PointingHandCursor)
        open_btn.clicked.connect(self._open)
        btns.addWidget(later)
        if extra:
            label, fn = extra
            extra_btn = QPushButton(label, objectName="cardSecondary")
            extra_btn.setCursor(Qt.PointingHandCursor)
            extra_btn.clicked.connect(lambda: (fn(), self.dismiss()))
            btns.addWidget(extra_btn)
        btns.addWidget(open_btn)
        v.addLayout(btns)

    # ---- 띄우기·닫기 ----
    def popup(self):
        """화면 오른쪽 아래(작업 표시줄 위)에, 이미 떠 있는 카드가 있으면 그 위에 쌓아서 띄운다."""
        self.adjustSize()
        screen = QGuiApplication.primaryScreen().availableGeometry()
        bottom = screen.bottom() - 4
        for c in _open_cards:
            bottom = min(bottom, c.geometry().top() - GAP + MARGIN)
        x = screen.right() - self.width() - 4
        y = max(screen.top(), bottom - self.height())
        self.move(x, y)
        _open_cards.append(self)
        self.setWindowOpacity(0.0)
        self.show()
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(220)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(QEasingCurve.OutCubic)
        self._fade.start()

    def _open(self):
        self.open_requested.emit()
        self.dismiss()

    def dismiss(self):
        if self in _open_cards:
            _open_cards.remove(self)
        self.close()


def show_card(title: str, text: str, on_open=None, extra=None) -> NotifyCard:
    card = NotifyCard(title, text, extra=extra)
    if on_open:
        card.open_requested.connect(on_open)
    card.popup()
    return card


def close_all():
    for c in list(_open_cards):
        c.dismiss()
