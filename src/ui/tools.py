import os
import subprocess
import sys

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)
import qtawesome as qta

from src.ui.theme import ui_font


def _open_folder(path: str) -> None:
    if not path or not os.path.exists(path):
        return
    try:
        if os.name == "nt" or sys.platform == "win32":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.run(["open", path], check=False)
        else:
            subprocess.run(["xdg-open", path], check=False)
    except Exception:
        pass


class DropZoneFrame(QFrame):
    def __init__(self, parent, app, tool_id):
        super().__init__(parent)
        self.app = app
        self.tool_id = tool_id
        self.setAcceptDrops(True)

        self.setObjectName("DropZone")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setProperty("dragActive", False)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            self.setProperty("dragActive", True)
            self.style().unpolish(self)
            self.style().polish(self)
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self.setProperty("dragActive", False)
        self.style().unpolish(self)
        self.style().polish(self)

    def dropEvent(self, event):
        self.setProperty("dragActive", False)
        self.style().unpolish(self)
        self.style().polish(self)
        paths = [url.toLocalFile() for url in event.mimeData().urls()]
        if paths:
            self.app.process_paths(paths, tool_id=self.tool_id)


def build_tool_frame(parent_frame, app, tool_id) -> dict:
    layout = QVBoxLayout(parent_frame)
    layout.setContentsMargins(24, 20, 24, 20)
    layout.setSpacing(14)

    title_map = {
        "buchung_erstellen": "Buchung erstellen",
        "xml_to_excel": "XML zu Excel",
        "csv_to_excel": "CSV zu Excel",
    }
    lbl_heading = QLabel(title_map.get(tool_id, tool_id))
    lbl_heading.setFont(ui_font(18, bold=True))
    layout.addWidget(lbl_heading)

    drop_frame = DropZoneFrame(parent_frame, app, tool_id)
    drop_layout = QVBoxLayout(drop_frame)
    drop_layout.setContentsMargins(24, 38, 24, 38)
    drop_layout.setSpacing(14)

    icon_lbl = QLabel()
    icon_name = "fa5s.file-csv" if tool_id == "csv_to_excel" else "fa5s.cloud-upload-alt"
    icon_lbl.setPixmap(qta.icon(icon_name, color="#3a7ebf").pixmap(40, 40))
    icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    drop_layout.addWidget(icon_lbl)

    lbl_text = (
        "CSV-Dateien (z. B. Shopify) hier ablegen\n(Drag & Drop)"
        if tool_id == "csv_to_excel"
        else "Ordner oder XML-/P7M-/ZIP-Dateien hier ablegen\n(Drag & Drop)"
    )
    drop_label = QLabel(lbl_text)
    drop_label.setFont(ui_font(13, bold=False))
    drop_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    drop_layout.addWidget(drop_label)

    btn_layout = QHBoxLayout()
    btn_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
    btn_layout.setSpacing(10)

    btn_files = QPushButton("  Dateien auswählen")
    btn_files.setObjectName("ToolBtn")
    btn_files.setIcon(qta.icon("fa5s.file", color="white"))
    btn_files.clicked.connect(lambda: app.select_files(tool_id))
    btn_layout.addWidget(btn_files)

    btn_folder = QPushButton("  Ordner auswählen")
    btn_folder.setObjectName("ToolBtnSecondary")
    btn_folder.setIcon(qta.icon("fa5s.folder-open", color="#2563a6"))
    btn_folder.clicked.connect(lambda: app.select_folder(tool_id))
    btn_layout.addWidget(btn_folder)

    btn_cancel = QPushButton("  Abbrechen & Speichern")
    btn_cancel.setObjectName("DangerBtn")
    btn_cancel.setIcon(qta.icon("fa5s.stop", color="white"))
    btn_cancel.clicked.connect(app.controller.cancel_task)
    btn_cancel.hide()
    btn_layout.addWidget(btn_cancel)

    drop_layout.addLayout(btn_layout)
    layout.addWidget(drop_frame, stretch=2)

    # Ergebnis-Banner nach Abschluss mit Schnellzugriff auf Ausgabeordner
    result_banner = QFrame()
    result_banner.setObjectName("SuccessBanner")
    rb_layout = QHBoxLayout(result_banner)
    rb_layout.setContentsMargins(12, 8, 12, 8)
    result_label = QLabel("")
    result_label.setFont(ui_font(9, bold=True))
    rb_layout.addWidget(result_label, 1)
    parts_ref: dict = {"result_dir": ""}
    btn_open_dir = QPushButton("  Ausgabeordner öffnen")
    btn_open_dir.setIcon(qta.icon("fa5s.folder-open", color="#166534"))
    btn_open_dir.clicked.connect(lambda: _open_folder(parts_ref["result_dir"]))
    rb_layout.addWidget(btn_open_dir)
    result_banner.hide()
    layout.addWidget(result_banner)

    log_textbox = QTextEdit()
    log_textbox.setReadOnly(True)
    log_textbox.setPlaceholderText("Verarbeitungsprotokoll erscheint hier...")
    layout.addWidget(log_textbox, stretch=1)

    progress_bar = QProgressBar()
    progress_bar.setRange(0, 100)
    progress_bar.setValue(0)
    layout.addWidget(progress_bar)

    parts_ref.update(
        {
            "frame": parent_frame,
            "label": drop_label,
            "btn_f": btn_files,
            "btn_d": btn_folder,
            "btn_c": btn_cancel,
            "log": log_textbox,
            "prog": progress_bar,
            "result_banner": result_banner,
            "result_label": result_label,
        }
    )
    return parts_ref
