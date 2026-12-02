"""화면 공통 요소: 테마(밝게/어둡게·강조 색·글꼴·글자 크기), 아이콘, 마크다운 → 말풍선용 HTML.

색은 모두 여기서 정한다. 다른 파일은 P['text'] 처럼 지금 테마의 색을 꺼내 쓰고,
테마가 바뀌면 각 창의 apply_theme()가 스타일을 다시 입힌다.
"""
from __future__ import annotations

import html
import re
import weakref
from dataclasses import dataclass, replace

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap

# ---------------------------------------------------------------- 테마
ACCENTS = {  # 강조 색 견본
    "파랑": "#2563eb", "보라": "#7c3aed", "초록": "#059669",
    "주황": "#ea580c", "분홍": "#db2777", "청록": "#0891b2",
}
FONT_SIZES = {"작게": 13, "보통": 14, "크게": 16, "아주 크게": 18}  # 말풍선 글자 크기(px)
DEFAULT_FONT = "Malgun Gothic"

_BASE = {
    "light": {
        "bg": "#f7f7f8", "surface": "#ffffff", "border": "#e5e7eb", "input_border": "#d5d8de",
        "text": "#111827", "muted": "#6b7280", "faint": "#9ca3af", "hover": "#eef0f3", "code_bg": "#f3f4f6",
        "sidebar": "#1f2328", "sidebar_hover": "#2d323a", "sidebar_sel": "#353b45",
        "sidebar_text": "#d1d5db", "sidebar_caption": "#8b929c",
        "scroll": "#cfd3da", "scroll_hover": "#b6bcc6", "other_month": "#f9fafb",
        "danger": "#ef4444", "danger_text": "#b91c1c", "danger_soft": "#fee2e2",
        "red": "#dc2626", "blue": "#2563eb", "ok": "#16a34a", "header": "#20232a", "shadow": "#9ca3af",
    },
    "dark": {
        "bg": "#17191d", "surface": "#22252b", "border": "#33373f", "input_border": "#3d424b",
        "text": "#e6e8eb", "muted": "#9aa1ab", "faint": "#6b7280", "hover": "#2c3037", "code_bg": "#2c3037",
        "sidebar": "#111317", "sidebar_hover": "#1f2329", "sidebar_sel": "#2a2f37",
        "sidebar_text": "#cfd3d9", "sidebar_caption": "#7c838d",
        "scroll": "#3d424b", "scroll_hover": "#4b515b", "other_month": "#1c1f24",
        "danger": "#ef4444", "danger_text": "#fca5a5", "danger_soft": "#3b1d1f",
        "red": "#f87171", "blue": "#60a5fa", "ok": "#4ade80", "header": "#111317", "shadow": "#000000",
    },
}


@dataclass(frozen=True)
class Theme:
    mode: str = "light"          # light | dark
    accent: str = "#2563eb"
    font: str = DEFAULT_FONT
    size: int = 14               # 말풍선 글자 크기(px). 다른 글자는 이것을 기준으로 정한다

    @classmethod
    def from_settings(cls, s: dict) -> "Theme":
        mode = s.get("theme_mode") if s.get("theme_mode") in _BASE else "light"
        accent = s.get("theme_accent") or cls.accent
        if not QColor(accent).isValid():
            accent = cls.accent
        size = int(s.get("theme_font_size") or 14)
        return cls(mode, accent, s.get("theme_font") or DEFAULT_FONT, max(11, min(size, 22)))


def _mix(a: str, b: str, t: float) -> str:
    """a와 b를 t만큼 섞은 색 (t=0이면 b, 1이면 a)."""
    ca, cb = QColor(a), QColor(b)
    return QColor(round(ca.red() * t + cb.red() * (1 - t)),
                  round(ca.green() * t + cb.green() * (1 - t)),
                  round(ca.blue() * t + cb.blue() * (1 - t))).name()


def palette(theme: Theme) -> dict:
    """테마의 모든 색. 강조 색에서 말풍선·선택·칩 색을 만들어 낸다."""
    p = dict(_BASE[theme.mode])
    dark = theme.mode == "dark"
    a = theme.accent
    p["accent"] = a
    p["accent_hover"] = _mix(a, "#000000", 0.82) if not dark else _mix(a, "#ffffff", 0.85)
    p["accent_soft"] = _mix(a, p["surface"], 0.22 if dark else 0.10)      # 선택된 칸·켜진 버튼
    p["user_bubble"] = _mix(a, p["surface"], 0.38 if dark else 0.16)
    p["user_text"] = "#f3f4f6" if dark else p["text"]
    p["event_bg"] = _mix(a, p["surface"], 0.32 if dark else 0.16)       # 달력 칸의 일정 띠
    p["event_text"] = _mix(a, "#ffffff", 0.45) if dark else _mix(a, "#000000", 0.55)
    p["chip_bg"] = _mix(a, p["surface"], 0.20 if dark else 0.10)
    p["chip_border"] = _mix(a, p["surface"], 0.45 if dark else 0.30)
    p["chip_text"] = _mix(a, "#ffffff", 0.40) if dark else _mix(a, "#000000", 0.65)
    p["link"] = _mix(a, "#ffffff", 0.65) if dark else a
    return p


T = Theme()          # 지금 테마
P = palette(T)       # 지금 테마의 색


def apply(settings: dict) -> Theme:
    """설정에서 테마를 읽어 지금 테마로 삼는다."""
    global T, P
    T = Theme.from_settings(settings)
    P = palette(T)
    return T


def font(px: int | None = None, bold: bool = False, theme: Theme | None = None) -> QFont:
    th = theme or T
    f = QFont(th.font)
    f.setPixelSize(px or th.size)
    f.setBold(bold)
    return f


def qt_palette(theme: Theme | None = None) -> QPalette:
    """설정창·메시지 상자 같은 기본 위젯에도 테마 색이 들도록 하는 앱 전체 팔레트 (Fusion 스타일과 함께)."""
    p = palette(theme or T)
    pal = QPalette()
    for role, key in ((QPalette.Window, "bg"), (QPalette.WindowText, "text"), (QPalette.Base, "surface"),
                      (QPalette.AlternateBase, "hover"), (QPalette.Text, "text"), (QPalette.Button, "surface"),
                      (QPalette.ButtonText, "text"), (QPalette.ToolTipBase, "surface"), (QPalette.ToolTipText, "text"),
                      (QPalette.Highlight, "accent"), (QPalette.Link, "link"), (QPalette.PlaceholderText, "faint")):
        pal.setColor(role, QColor(p[key]))
    pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor(p["faint"]))
    return pal


# ---------------------------------------------------------------- 창별 스타일시트
def main_qss(theme: Theme | None = None) -> str:
    th = theme or T
    p = palette(th)
    s = th.size
    return f"""
QMainWindow, QWidget#chatArea, QWidget#chatPanel, QWidget#mainArea {{ background: {p['bg']}; }}

/* 사이드바: 어두운 바탕, '새 대화'만 강조 색으로 */
QWidget#sidebar {{ background: {p['sidebar']}; }}
QWidget#sidebar QListWidget {{ background: transparent; color: {p['sidebar_text']}; border: none; font-size: {s - 1}px; outline: none; }}
QWidget#sidebar QListWidget::item {{ padding: 9px 10px; border-radius: 8px; margin: 1px 0; }}
QWidget#sidebar QListWidget::item:hover {{ background: {p['sidebar_hover']}; }}
QWidget#sidebar QListWidget::item:selected {{ background: {p['sidebar_sel']}; color: white; }}
QLabel#sideCaption {{ color: {p['sidebar_caption']}; font-size: {s - 3}px; padding: 10px 10px 4px 10px; }}
QPushButton#newChat {{ background: {p['accent']}; color: white; border: none; border-radius: 10px; padding: 10px; font-weight: bold; text-align: left; padding-left: 14px; font-size: {s - 1}px; }}
QPushButton#newChat:hover {{ background: {p['accent_hover']}; }}
QPushButton#navBtn {{ background: transparent; color: {p['sidebar_text']}; border: none; border-radius: 8px; padding: 9px 10px; text-align: left; font-size: {s - 1}px; }}
QPushButton#navBtn:hover {{ background: {p['sidebar_hover']}; color: white; }}

/* 위쪽 막대 */
QWidget#topBar {{ background: {p['bg']}; border-bottom: 1px solid {p['border']}; }}
QLabel#convTitle {{ color: {p['text']}; font-size: {s + 1}px; font-weight: bold; }}
QLabel#statusLabel {{ color: {p['muted']}; font-size: {s - 2}px; }}
QPushButton#iconBtn {{ background: transparent; border: none; border-radius: 8px; padding: 6px; }}
QPushButton#iconBtn:hover {{ background: {p['hover']}; }}
QPushButton#iconBtn:checked {{ background: {p['accent_soft']}; }}

/* 말풍선 */
QFrame#userBubble {{ background: {p['user_bubble']}; border-radius: 14px; }}
QFrame#userBubble QLabel {{ color: {p['user_text']}; background: transparent; }}
QFrame#assistantBubble {{ background: {p['surface']}; border: 1px solid {p['border']}; border-radius: 14px; }}
QFrame#assistantBubble QLabel {{ color: {p['text']}; background: transparent; }}
QLabel#placeholder {{ color: {p['muted']}; font-size: {s + 1}px; }}
QPushButton#speak {{ background: transparent; border: none; border-radius: 6px; padding: 3px; }}
QPushButton#speak:hover {{ background: {p['hover']}; }}

/* 입력줄: 하나의 둥근 상자 안에 첨부·마이크·입력칸·보내기 */
QFrame#composer {{ background: {p['surface']}; border: 1px solid {p['input_border']}; border-radius: 16px; }}
QPlainTextEdit#input {{ background: transparent; border: none; font-size: {s}px; color: {p['text']}; padding: 4px 2px; }}
QPushButton#tool {{ background: transparent; border: none; border-radius: 10px; padding: 0 6px; color: {p['muted']}; min-height: 34px; }}
QPushButton#tool:hover {{ background: {p['hover']}; }}
QPushButton#tool[recording="true"] {{ background: {p['danger_soft']}; color: {p['danger_text']}; font-weight: bold; }}
QPushButton#send {{ background: {p['accent']}; border: none; border-radius: 17px; }}
QPushButton#send:hover {{ background: {p['accent_hover']}; }}
QPushButton#stop {{ background: {p['danger']}; border: none; border-radius: 17px; }}
QPushButton#chip {{ background: {p['chip_bg']}; color: {p['chip_text']}; border: 1px solid {p['chip_border']}; border-radius: 12px; padding: 4px 10px; }}
QPushButton#chip:hover {{ background: {p['danger_soft']}; color: {p['danger_text']}; border-color: {p['danger_soft']}; }}
QFrame#clipBar {{ background: {p['accent_soft']}; border: 1px solid {p['border']}; border-radius: 12px; }}
QLabel#clipLabel {{ color: {p['text']}; background: transparent; font-size: {s - 1}px; }}
QPushButton#clipBtn {{ background: {p['surface']}; color: {p['accent']}; border: 1px solid {p['border']}; border-radius: 11px; padding: 3px 10px; font-size: {s - 1}px; }}
QPushButton#clipBtn:hover {{ background: {p['accent']}; color: white; border-color: {p['accent']}; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {p['scroll']}; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {p['scroll_hover']}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
"""


def mini_qss(theme: Theme | None = None) -> str:
    p = palette(theme or T)
    return f"""
QFrame#miniFrame {{ background: {p['bg']}; border: 1px solid {p['input_border']}; border-radius: 12px; }}
QWidget#miniHeader {{ background: {p['header']}; border-bottom-left-radius: 12px; border-bottom-right-radius: 12px; }}
QWidget#miniHeader[collapsed="true"] {{ border-top-left-radius: 12px; border-top-right-radius: 12px; }}
QLabel#miniTitle {{ color: white; font-weight: bold; }}
QLabel#miniPreview {{ color: #cbd5e1; }}
QPushButton#miniBtn {{ background: transparent; border: none; padding: 5px; border-radius: 6px; }}
QPushButton#miniBtn:hover {{ background: #3a3f4b; }}
"""


def calendar_qss(theme: Theme | None = None) -> str:
    th = theme or T
    p = palette(th)
    return f"""
QDialog {{ background: {p['bg']}; }}
QFrame#panel {{ background: {p['surface']}; border: 1px solid {p['border']}; border-radius: 10px; }}
QLabel#panelTitle {{ font-size: {th.size + 1}px; font-weight: bold; color: {p['text']}; }}
QLabel#monthTitle {{ font-size: {th.size + 4}px; font-weight: bold; color: {p['text']}; }}
QLabel#panelSub {{ color: {p['muted']}; font-size: {th.size - 2}px; }}
QListWidget {{ border: none; font-size: {th.size - 1}px; background: transparent; color: {p['text']}; }}
QListWidget::item {{ padding: 6px 4px; border-bottom: 1px solid {p['border']}; }}
QListWidget::item:selected {{ background: {p['accent_soft']}; color: {p['text']}; }}
QLineEdit, QTimeEdit {{ border: 1px solid {p['input_border']}; border-radius: 6px; padding: 4px 6px; background: {p['surface']}; color: {p['text']}; }}
QPushButton#addBtn {{ background: {p['accent']}; color: white; border: none; border-radius: 6px; padding: 5px 12px; font-weight: bold; }}
QPushButton#addBtn:hover {{ background: {p['accent_hover']}; }}
QPushButton#navBtn {{ border: 1px solid {p['input_border']}; border-radius: 6px; padding: 4px 10px; background: {p['surface']}; color: {p['text']}; }}
QPushButton#navBtn:hover {{ background: {p['hover']}; }}
QCalendarWidget QWidget {{ alternate-background-color: {p['surface']}; }}
QCalendarWidget QAbstractItemView {{ background: {p['surface']}; color: {p['text']}; selection-background-color: transparent; }}
"""


# ---------------------------------------------------------------- 아이콘
# 윈도우 11 'Segoe Fluent Icons'(SegoeIcons.ttf), 윈도우 10 'Segoe MDL2 Assets'는 같은 코드 포인트를 쓴다
GLYPHS = {
    "add": "\uE710", "send": "\uE724", "stop": "\uE71A", "attach": "\uE723", "mic": "\uE720",
    "volume": "\uE767", "settings": "\uE713", "calendar": "\uE787", "memory": "\uEA80",
    "mini": "\uE73F", "full": "\uE740", "close": "\uE8BB", "up": "\uE70E", "down": "\uE70D",
    "refresh": "\uE72C", "chat": "\uE8BD", "routine": "\uE823",
}
FALLBACK = {  # 아이콘 글꼴이 없을 때 대신 쓸 글자
    "add": "+", "send": "➤", "stop": "■", "attach": "📎", "mic": "🎤", "volume": "🔊",
    "settings": "⚙", "calendar": "📅", "memory": "🧠", "mini": "🗗", "full": "⤢", "close": "✕",
    "up": "▲", "down": "▼", "refresh": "↻", "chat": "💬", "routine": "⏰",
}
_icon_family: str | None = None
_icon_checked = False
_icon_buttons: "weakref.WeakSet" = weakref.WeakSet()  # 테마가 바뀌면 색을 다시 칠할 버튼들


def icon_family() -> str | None:
    """아이콘 글꼴 이름. 처음 부를 때 한 번 불러온다."""
    global _icon_family, _icon_checked
    if _icon_checked:
        return _icon_family
    _icon_checked = True
    for path in (r"C:\Windows\Fonts\SegoeIcons.ttf", r"C:\Windows\Fonts\segmdl2.ttf"):
        fid = QFontDatabase.addApplicationFont(path)
        if fid >= 0:
            fams = QFontDatabase.applicationFontFamilies(fid)
            if fams:
                _icon_family = fams[0]
                break
    return _icon_family


def color(c: str) -> str:
    """'muted'처럼 테마 색 이름이면 지금 테마의 색으로, '#...'나 'white'면 그대로."""
    return P.get(c, c)


def icon(name: str, c: str = "text", size: int = 16) -> QIcon:
    """아이콘 글꼴의 글자를 그림으로 그려 QIcon으로 만든다 (버튼에 글자와 함께 쓸 수 있게)."""
    fam = icon_family()
    if not fam:
        return QIcon()
    scale = 2  # 고해상도 화면에서도 선명하게
    pm = QPixmap(size * scale, size * scale)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    f = QFont(fam)
    f.setPixelSize(int(size * scale * 0.9))
    p.setFont(f)
    p.setPen(QColor(color(c)))
    p.drawText(QRect(0, 0, size * scale, size * scale), Qt.AlignCenter, GLYPHS[name])
    p.end()
    pm.setDevicePixelRatio(scale)
    return QIcon(pm)


def set_icon(button, name: str, c: str = "text", size: int = 16, text: str = ""):
    """버튼에 아이콘을 단다. c는 테마 색 이름('muted' 등)이나 색 값.
    테마 색 이름을 쓰면 테마가 바뀔 때 refresh_icons()가 새 색으로 다시 칠한다."""
    button._icon_spec = (name, c, size, text)
    _icon_buttons.add(button)
    ic = icon(name, c, size)
    if ic.isNull():
        button.setText((FALLBACK[name] + (" " + text if text else "")).strip())
    else:
        button.setIcon(ic)
        button.setIconSize(QSize(size, size))
        button.setText(text)


def refresh_icons():
    for b in list(_icon_buttons):
        try:
            set_icon(b, *b._icon_spec)
        except RuntimeError:  # 이미 사라진 버튼
            pass


# ---------------------------------------------------------------- 마크다운 → HTML
_ACTION_RE = re.compile(r"^> ?((?:📅|✅|⚠|🌐|⏰).*)$", re.M)
_LINK_MD_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


def _footer_html(line: str) -> str:
    """답 아래의 변경 기록·출처 줄 → 작은 회색 글씨."""
    muted = P["muted"]
    line = line.strip()
    m = _LINK_MD_RE.search(line)
    if m:  # 출처 링크
        before, after = html.escape(line[:m.start()]), html.escape(line[m.end():])
        line = f'{before}<a href="{html.escape(m.group(2))}" style="color:{muted};">{html.escape(m.group(1))}</a>{after}'
    else:
        line = html.escape(line)
    return f'<div style="color:{muted}; font-size:{T.size - 2}px; margin-top:2px;">{line}</div>'


def to_html(text: str) -> str:
    """말풍선에 그릴 HTML. Qt의 기본 마크다운 표시는 코드·인용을 엉성하게 그려서 직접 변환한다."""
    import markdown

    code_bg = P["code_bg"]
    footers = [_footer_html(m.group(1)) for m in _ACTION_RE.finditer(text)]
    body = _ACTION_RE.sub("", text).rstrip()
    out = markdown.markdown(body, extensions=["fenced_code", "nl2br", "sane_lists"], output_format="html")

    # 코드 블록: 회색 상자 + 고정폭 글꼴 (Qt 서식은 표 칸에 배경·여백을 줄 때 가장 안정적)
    def code_block(m):
        return (f'<table width="100%" cellpadding="8" cellspacing="0" style="background-color:{code_bg}; margin:4px 0;">'
                f'<tr><td><pre style="font-family:Consolas,monospace; font-size:{T.size - 2}px; margin:0;">{m.group(1)}</pre></td></tr></table>')

    out = re.sub(r"<pre><code[^>]*>(.*?)</code></pre>", code_block, out, flags=re.S)
    out = re.sub(r"<code>(.*?)</code>",
                 rf'<code style="font-family:Consolas,monospace; background-color:{code_bg};">&nbsp;\1&nbsp;</code>', out)
    out = out.replace("<p>", '<p style="margin:0 0 6px 0;">')
    out = out.replace("<a ", f'<a style="color:{P["link"]};" ')
    if footers:
        out += f'<div style="margin-top:6px;">{"".join(footers)}</div>'
    return out
