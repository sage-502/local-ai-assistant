"""전역 단축키: 다른 프로그램을 쓰는 중에도 단축키로 비서를 부른다 (윈도우 RegisterHotKey).

단축키를 누르면 윈도우가 이 앱의 창으로 WM_HOTKEY 메시지를 보내고, Qt의 네이티브 이벤트 필터가 받는다.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal

WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
HOTKEY_ID = 0xA11  # 이 앱 안에서만 쓰는 번호

_VK_NAMES = {"SPACE": 0x20, "ENTER": 0x0D, "RETURN": 0x0D, "TAB": 0x09, "ESC": 0x1B, "ESCAPE": 0x1B,
             "INSERT": 0x2D, "INS": 0x2D, "HOME": 0x24, "END": 0x23, "PGUP": 0x21, "PGDOWN": 0x22,
             "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE,
             ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC}
_MOD_NAMES = {"CTRL": MOD_CONTROL, "CONTROL": MOD_CONTROL, "ALT": MOD_ALT, "SHIFT": MOD_SHIFT,
              "WIN": MOD_WIN, "META": MOD_WIN}


def parse(seq: str) -> tuple[int, int] | None:
    """'Ctrl+Shift+Space' → (수식키, 가상 키 코드). 알 수 없거나 수식키가 없으면 None."""
    parts = [p.strip().upper() for p in (seq or "").replace(" ", "").split("+") if p.strip()]
    if not parts:
        return None
    mods, key = 0, None
    for p in parts:
        if p in _MOD_NAMES:
            mods |= _MOD_NAMES[p]
        elif key is None:
            key = p
        else:
            return None
    if not mods or key is None:
        return None  # 수식키 없는 전역 단축키는 다른 프로그램 입력을 망친다
    if len(key) == 1 and key.isascii() and key.isalnum():
        vk = ord(key)
    elif key in _VK_NAMES:
        vk = _VK_NAMES[key]
    elif key.startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x70 + int(key[1:]) - 1
    else:
        return None
    return mods, vk


class GlobalHotkey(QObject, QAbstractNativeEventFilter):
    """register(창 핸들, 'Ctrl+Shift+Space') → 눌릴 때마다 activated 신호."""

    activated = Signal()

    def __init__(self):
        QObject.__init__(self)
        QAbstractNativeEventFilter.__init__(self)
        self.hwnd = None
        self.registered = False
        self.user32 = ctypes.windll.user32 if sys.platform == "win32" else None

    def register(self, hwnd: int, seq: str) -> bool:
        self.unregister()
        parsed = parse(seq)
        if not parsed or not self.user32:
            return False
        mods, vk = parsed
        self.hwnd = hwnd
        self.registered = bool(self.user32.RegisterHotKey(wintypes.HWND(hwnd), HOTKEY_ID, mods | MOD_NOREPEAT, vk))
        return self.registered

    def unregister(self):
        if self.registered and self.user32:
            self.user32.UnregisterHotKey(wintypes.HWND(self.hwnd), HOTKEY_ID)
        self.registered = False

    def nativeEventFilter(self, event_type, message):
        if self.registered and event_type in (b"windows_generic_MSG", "windows_generic_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                self.activated.emit()
                return True, 0
        return False, 0


def bring_to_front(hwnd: int):
    """단축키를 받은 직후에는 윈도우가 이 앱이 앞으로 나오는 것을 허락한다."""
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(hwnd))
        except Exception:
            pass
