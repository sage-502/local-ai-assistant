"""윈도우 연동: 윈도우를 켜면 앱 자동 실행 (현재 사용자의 '시작 프로그램' 레지스트리 항목).

HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run 에 값 하나를 넣고 빼기만 한다.
관리자 권한이 필요 없고, 삭제 스크립트(uninstall.ps1)도 이 값을 지운다.
"""
from __future__ import annotations

import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "LocalAIAssistant"
STARTUP_ARG = "--startup"  # 윈도우가 켜면서 실행했다는 표시 (트레이 상주 설정이면 창 없이 시작)


def launch_command() -> str:
    """이 앱을 창 없는 파이썬(pythonw)으로 실행하는 명령."""
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe") if exe.name.lower() == "python.exe" else exe
    main = Path(__file__).resolve().parent.parent / "main.py"
    return f'"{pyw}" "{main}" {STARTUP_ARG}'


def is_autostart(key_path: str = RUN_KEY, name: str = VALUE_NAME) -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as k:
            winreg.QueryValueEx(k, name)
        return True
    except OSError:
        return False


def set_autostart(on: bool, key_path: str = RUN_KEY, name: str = VALUE_NAME) -> bool:
    """켜거나 끈다. 성공하면 True. (key_path/name은 테스트용으로 바꿀 수 있게 열어 둠)"""
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as k:
            if on:
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, launch_command())
            else:
                try:
                    winreg.DeleteValue(k, name)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
