import sys

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from app.storage import Storage
from app.ui import MainWindow


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("로컬 AI 비서")
    app.setFont(QFont("Malgun Gothic", 10))
    win = MainWindow(Storage())
    if win.settings.get("ui_mode") == "mini":
        win.enter_mini()  # 마지막에 미니 창으로 썼으면 미니 창으로 시작
    else:
        win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
