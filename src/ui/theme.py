from PyQt6.QtGui import QColor, QFont, QPalette
from PyQt6.QtWidgets import QApplication
import os


def ui_font(point_size: int = -1, bold: bool = False) -> QFont:
    """Erzeugt eine Schriftart auf Basis der System-Standardschrift (vermeidet 'MS Sans Serif'-Fallback unter Windows/Qt6)."""
    font = QFont()
    if point_size > 0:
        font.setPointSize(point_size)
    if bold:
        font.setBold(True)
    return font


def get_light_palette() -> QPalette:
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#f0f4f8"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#1e293b"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#f8fafc"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#1e293b"))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#1e293b"))
    palette.setColor(QPalette.ColorRole.Button, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#1e293b"))
    palette.setColor(QPalette.ColorRole.BrightText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.Highlight, QColor("#3a7ebf"))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.Link, QColor("#3a7ebf"))
    palette.setColor(QPalette.ColorRole.Midlight, QColor("#e2e8f0"))
    palette.setColor(QPalette.ColorRole.Mid, QColor("#cbd5e1"))
    palette.setColor(QPalette.ColorRole.Dark, QColor("#94a3b8"))
    return palette


def apply_theme(qapp=None) -> None:
    """Wendet das einheitliche helle Theme der Buchhaltung Suite an."""
    if qapp is None:
        qapp = QApplication.instance()
    if qapp is None:
        return

    qapp.setPalette(get_light_palette())

    ui_dir = os.path.dirname(os.path.abspath(__file__))
    style_path = os.path.join(ui_dir, "style.qss")
    assets_dir = os.path.join(ui_dir, "assets").replace("\\", "/")

    if os.path.exists(style_path):
        with open(style_path, "r", encoding="utf-8") as f:
            qss = f.read()
        qss = qss.replace("{{ASSETS_DIR}}", assets_dir)
        qapp.setStyleSheet(qss)
