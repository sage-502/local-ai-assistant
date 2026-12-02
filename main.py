import sys

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from app.storage import Storage
from app.ui import MainWindow


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("로컬 AI 비서")
    app.setStyle("Fusion")  # 테마 색(특히 어두운 모드)이 설정창 같은 기본 위젯에도 고르게 들도록
    app.setFont(QFont("Malgun Gothic", 10))
    win = MainWindow(Storage())
    from app.system import STARTUP_ARG
    if STARTUP_ARG in sys.argv and win.settings.get("close_to_tray"):
        pass  # 윈도우를 켜면서 실행됐고 트레이 상주 설정이면 창 없이 트레이에서 시작
    elif win.settings.get("ui_mode") == "mini":
        win.enter_mini()  # 마지막에 미니 창으로 썼으면 미니 창으로 시작
    else:
        win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
