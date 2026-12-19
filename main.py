import os
import sys

from PyQt6.QtWidgets import QApplication

from src.ui.main_window import BuchhaltungApp


if __name__ == "__main__":
    script_dir = os.path.dirname(os.path.abspath(__file__))
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)

    qapp = QApplication(sys.argv)
    qapp.setStyle("Fusion")
    app = BuchhaltungApp()
    app.show()
    sys.exit(qapp.exec())
