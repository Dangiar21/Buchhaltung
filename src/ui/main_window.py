import logging
import os
import queue
import re
import subprocess
import sys
import threading

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
import qtawesome as qta

from src.core.config import ConfigManager
from src.core.controller import AppController
from src.core.logger import setup_logger
from src.core.text_utils import get_project_root
from src.core.translations import translator
from src.ui.cache_editor import CacheEditorFrame
from src.ui.client_manager import ClientManager
from src.ui.dashboard import DashboardFrame
from src.ui.invoice_preview_dialog import InvoicePreviewDialog
from src.ui.rules_vehicles_frame import RulesVehiclesFrame
from src.ui.settings import SettingsFrame
from src.ui.theme import apply_theme
from src.ui.tools import build_tool_frame

logger = logging.getLogger(__name__)


def _open_file_in_os(path: str) -> None:
    if not path or not os.path.exists(path):
        return
    try:
        if os.name == "nt" or sys.platform == "win32":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.run(["open", path], check=False)
        else:
            subprocess.run(["xdg-open", path], check=False)
    except Exception as e:
        logger.warning("Konnte Datei nicht automatisch öffnen (%s): %s", path, e)


class Signaller(QObject):
    log_signal = pyqtSignal(str)
    task_started_signal = pyqtSignal(str)
    task_progress_signal = pyqtSignal(str, int)
    task_finished_signal = pyqtSignal(str, bool, list, str)


class BuchhaltungApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.project_root = get_project_root()
        self.config_manager = ConfigManager(os.path.join(self.project_root, "config.json"))
        self.lang = self.config_manager.get("language", "DE")

        self.setWindowTitle("Buchhaltung Suite (Lokal / Ollama)")
        self.resize(1120, 720)

        apply_theme(QApplication.instance(), self.config_manager.get("appearance_mode", "Light"))

        configured_data_dir = str(self.config_manager.get("data_dir", "") or "").strip()
        data_root = configured_data_dir if configured_data_dir else self.project_root
        base_kunden_dir = os.path.join(data_root, "Kunden")
        self.controller = AppController(base_kunden_dir, config_manager=self.config_manager)

        self.print_queue = queue.Queue()
        setup_logger(self.print_queue, log_file=os.path.join(self.project_root, "app.log"))

        self.signaller = Signaller()
        self.signaller.log_signal.connect(self.handle_log_signal)
        self.signaller.task_started_signal.connect(self._on_task_started)
        self.signaller.task_progress_signal.connect(self._on_task_progress)
        self.signaller.task_finished_signal.connect(self._on_task_finished)

        self.setAcceptDrops(True)
        self.active_tool = None
        self._running_tool_id = None

        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.main_layout = QHBoxLayout(self.central_widget)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        self.client_manager = ClientManager(self, self.controller, self.config_manager, self.on_client_changed)
        self._build_sidebar()
        self._build_container()

        self.refresh_clients()
        self.process_print_queue()
        self.show_dashboard()

    def _build_sidebar(self):
        self.sidebar_frame = QWidget()
        self.sidebar_frame.setFixedWidth(245)
        self.sidebar_frame.setObjectName("SidebarFrame")
        self.sidebar_layout = QVBoxLayout(self.sidebar_frame)
        self.sidebar_layout.setContentsMargins(15, 20, 15, 20)
        self.sidebar_layout.setSpacing(10)
        self.main_layout.addWidget(self.sidebar_frame)

        self.logo_label = QLabel("Buchhaltung Suite")
        self.logo_label.setObjectName("SidebarTitle")
        self.sidebar_layout.addWidget(self.logo_label)

        self.btn_dashboard = QPushButton(" Dashboard")
        self.btn_dashboard.setObjectName("SidebarBtn")
        self.btn_dashboard.setIcon(qta.icon("fa5s.home", color="#8c98a4"))
        self.btn_dashboard.clicked.connect(self.show_dashboard)
        self.sidebar_layout.addWidget(self.btn_dashboard)

        self.search_client_entry = QLineEdit()
        self.search_client_entry.setPlaceholderText("Kunden suchen...")
        self.search_client_entry.addAction(
            qta.icon("fa5s.search", color="#8c98a4"), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search_client_entry.textChanged.connect(self.filter_clients)
        self.search_client_entry.editingFinished.connect(lambda: self.search_client_entry.setCursorPosition(0))

        client_search_layout = QHBoxLayout()
        client_search_layout.setContentsMargins(0, 0, 0, 0)
        client_search_layout.addWidget(self.search_client_entry)
        btn_add_client = QPushButton("+")
        btn_add_client.setObjectName("ActionBtn")
        btn_add_client.setFixedWidth(30)
        btn_add_client.clicked.connect(lambda: self.client_manager.open_new_client_dialog())
        client_search_layout.addWidget(btn_add_client)
        self.sidebar_layout.addLayout(client_search_layout)

        self.client_scroll = QScrollArea()
        self.client_scroll.setWidgetResizable(True)
        self.client_scroll.setFixedHeight(150)
        self.client_list_widget = QWidget()
        self.client_list_layout = QVBoxLayout(self.client_list_widget)
        self.client_list_layout.setContentsMargins(0, 0, 0, 0)
        self.client_list_layout.setSpacing(2)
        self.client_list_layout.addStretch()
        self.client_scroll.setWidget(self.client_list_widget)
        self.sidebar_layout.addWidget(self.client_scroll)

        self.btn_edit_client = QPushButton("Kunde bearbeiten")
        self.btn_edit_client.setObjectName("ActionBtn")
        self.btn_edit_client.clicked.connect(
            lambda: self.client_manager.open_new_client_dialog(edit_client_name=self.current_client)
            if self.current_client and self.current_client != "Kein Kunde"
            else logger.error("\nBitte wähle zuerst einen Kunden aus!")
        )
        self.sidebar_layout.addWidget(self.btn_edit_client)

        lbl_tools = QLabel("WERKZEUGE")
        lbl_tools.setObjectName("SidebarSectionLabel")
        self.sidebar_layout.addWidget(lbl_tools)

        self.sidebar_btn_2 = QPushButton(translator.get(self.lang, "btn_xml_to_excel"))
        self.sidebar_btn_2.setObjectName("SidebarBtn")
        self.sidebar_btn_2.setIcon(qta.icon("fa5s.file-excel", color="#8c98a4"))
        self.sidebar_btn_2.clicked.connect(lambda: self.show_tool("xml_to_excel"))
        self.sidebar_layout.addWidget(self.sidebar_btn_2)

        self.sidebar_btn_csv = QPushButton(translator.get(self.lang, "btn_csv_to_excel", default="CSV zu Excel"))
        self.sidebar_btn_csv.setObjectName("SidebarBtn")
        self.sidebar_btn_csv.setIcon(qta.icon("fa5s.file-csv", color="#8c98a4"))
        self.sidebar_btn_csv.clicked.connect(lambda: self.show_tool("csv_to_excel"))
        self.sidebar_layout.addWidget(self.sidebar_btn_csv)

        self.sidebar_btn_3 = QPushButton(translator.get(self.lang, "btn_buchung_erstellen"))
        self.sidebar_btn_3.setObjectName("SidebarBtn")
        self.sidebar_btn_3.setIcon(qta.icon("fa5s.edit", color="#8c98a4"))
        self.sidebar_btn_3.clicked.connect(lambda: self.show_tool("buchung_erstellen"))
        self.sidebar_layout.addWidget(self.sidebar_btn_3)

        self.sidebar_btn_preview = QPushButton(translator.get(self.lang, "btn_invoice_preview", default="Rechnungsvorschau"))
        self.sidebar_btn_preview.setObjectName("SidebarBtn")
        self.sidebar_btn_preview.setIcon(qta.icon("fa5s.eye", color="#8c98a4"))
        self.sidebar_btn_preview.clicked.connect(self.show_invoice_preview)
        self.sidebar_layout.addWidget(self.sidebar_btn_preview)

        lbl_system = QLabel("SYSTEM")
        lbl_system.setObjectName("SidebarSectionLabel")
        self.sidebar_layout.addWidget(lbl_system)

        self.sidebar_btn_5 = QPushButton("KI-Training (Cache)")
        self.sidebar_btn_5.setObjectName("SidebarBtn")
        self.sidebar_btn_5.setIcon(qta.icon("fa5s.database", color="#8c98a4"))
        self.sidebar_btn_5.clicked.connect(self.show_cache_editor)
        self.sidebar_layout.addWidget(self.sidebar_btn_5)

        self.sidebar_btn_rules = QPushButton(translator.get(self.lang, "btn_rules_bpoint", default="Regeln & B.Point"))
        self.sidebar_btn_rules.setObjectName("SidebarBtn")
        self.sidebar_btn_rules.setIcon(qta.icon("fa5s.sliders-h", color="#8c98a4"))
        self.sidebar_btn_rules.clicked.connect(self.show_rules_vehicles)
        self.sidebar_layout.addWidget(self.sidebar_btn_rules)

        self.sidebar_btn_learner = QPushButton(translator.get(self.lang, "btn_kontenplan_learner"))
        self.sidebar_btn_learner.setObjectName("SidebarBtn")
        self.sidebar_btn_learner.setIcon(qta.icon("fa5s.magic", color="#8c98a4"))
        self.sidebar_btn_learner.clicked.connect(self.show_kontenplan_learner)
        self.sidebar_layout.addWidget(self.sidebar_btn_learner)

        self.sidebar_layout.addStretch()

        self.btn_settings = QPushButton(" Einstellungen")
        self.btn_settings.setObjectName("SettingsBtn")
        self.btn_settings.setIcon(qta.icon("fa5s.cog", color="#8c98a4"))
        self.btn_settings.clicked.connect(self.show_settings)
        self.sidebar_layout.addWidget(self.btn_settings)

    def _build_container(self):
        self.container = QStackedWidget()
        self.main_layout.addWidget(self.container, 1)

        self.dashboard_frame = DashboardFrame(self.container, self.config_manager, self.controller)
        self.container.addWidget(self.dashboard_frame)

        self.settings_frame = SettingsFrame(self.container, self.config_manager, self)
        self.container.addWidget(self.settings_frame)

        self.tool_frames = {}
        for tool_id in ("buchung_erstellen", "xml_to_excel", "csv_to_excel"):
            frame = QWidget()
            lbl, btn_f, btn_d, btn_c, log_tb, prog_bar = build_tool_frame(frame, self, tool_id)
            self.container.addWidget(frame)
            self.tool_frames[tool_id] = {
                "frame": frame,
                "label": lbl,
                "btn_f": btn_f,
                "btn_d": btn_d,
                "btn_c": btn_c,
                "log": log_tb,
                "prog": prog_bar,
            }

        self.cache_editor_frame = CacheEditorFrame(
            self.container,
            lambda: getattr(self.client_manager, "current_client", None),
            controller=self.controller,
        )
        self.container.addWidget(self.cache_editor_frame)

        self.rules_vehicles_frame = RulesVehiclesFrame(
            self.container,
            controller=self.controller,
            config_manager=self.config_manager,
            get_current_client=lambda: getattr(self.client_manager, "current_client", None),
        )
        self.container.addWidget(self.rules_vehicles_frame)

    def process_print_queue(self):
        def worker():
            while True:
                msg = self.print_queue.get()
                if msg is None:
                    break
                self.signaller.log_signal.emit(msg)

        threading.Thread(target=worker, daemon=True).start()

    def handle_log_signal(self, msg: str):
        target_tool = self._running_tool_id if self._running_tool_id in self.tool_frames else self.active_tool
        if target_tool not in self.tool_frames:
            return
        target_widget = self.tool_frames[target_tool]["log"]
        target_progress = self.tool_frames[target_tool]["prog"]

        match = re.search(r"\[PROGRESS:(\d+)\]", msg)
        if match and target_progress:
            target_progress.setValue(int(match.group(1)))
            msg = re.sub(r"\[PROGRESS:\d+\]", "", msg).strip()
            if not msg:
                return
            msg += "\n"

        target_widget.insertPlainText(msg)
        target_widget.ensureCursorVisible()

    def _on_task_started(self, tool_id: str):
        self._running_tool_id = tool_id
        if tool_id in self.tool_frames:
            self.tool_frames[tool_id]["btn_c"].show()
            self.tool_frames[tool_id]["prog"].setValue(0)

    def _on_task_progress(self, tool_id: str, percent: int):
        if tool_id in self.tool_frames:
            self.tool_frames[tool_id]["prog"].setValue(max(0, min(100, percent)))

    def _on_task_finished(self, tool_id: str, success: bool, generated_files: list, error_msg: str):
        if tool_id in self.tool_frames:
            self.tool_frames[tool_id]["btn_c"].hide()
        self._running_tool_id = None
        self.render_client_list()
        if success and generated_files:
            for path in generated_files:
                if str(path).lower().endswith(".xlsx"):
                    _open_file_in_os(path)
        elif not success and error_msg:
            QMessageBox.critical(self, "Verarbeitungsfehler", error_msg)

    def reset_sidebar_buttons(self):
        buttons = [
            (self.btn_dashboard, "dashboard", "fa5s.home"),
            (self.sidebar_btn_2, "xml_to_excel", "fa5s.file-excel"),
            (self.sidebar_btn_csv, "csv_to_excel", "fa5s.file-csv"),
            (self.sidebar_btn_3, "buchung_erstellen", "fa5s.edit"),
            (self.sidebar_btn_5, "cache_editor", "fa5s.database"),
            (self.sidebar_btn_rules, "rules_vehicles", "fa5s.sliders-h"),
            (self.btn_settings, "settings", "fa5s.cog"),
        ]
        for btn, tool_id, icon_name in buttons:
            is_active = self.active_tool == tool_id
            btn.setProperty("active", "true" if is_active else "false")
            color = "#3a7ebf" if is_active else "#8c98a4"
            btn.setIcon(qta.icon(icon_name, color=color))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def show_dashboard(self):
        self.active_tool = "dashboard"
        self.container.setCurrentWidget(self.dashboard_frame)
        self.dashboard_frame.refresh()
        self.reset_sidebar_buttons()

    def show_tool(self, tool_id):
        self.active_tool = tool_id
        self.container.setCurrentWidget(self.tool_frames[tool_id]["frame"])
        self.reset_sidebar_buttons()
        logger.info(translator.get(self.lang, "welcome_msg"))

    def show_cache_editor(self):
        self.active_tool = "cache_editor"
        self.container.setCurrentWidget(self.cache_editor_frame)
        self.reset_sidebar_buttons()
        self.cache_editor_frame.load_data()

    def show_rules_vehicles(self):
        self.active_tool = "rules_vehicles"
        self.container.setCurrentWidget(self.rules_vehicles_frame)
        self.reset_sidebar_buttons()
        self.rules_vehicles_frame.refresh_all()

    def show_invoice_preview(self):
        vat_id = ""
        cur = self.current_client if self.current_client and self.current_client != "Kein Kunde" else None
        if cur:
            client_data = self.controller.db.get_client(cur)
            if client_data:
                vat_id = str(client_data.get("Partita_IVA", "") or "")
        dlg = InvoicePreviewDialog(parent=self, client_vat_id=vat_id)
        dlg.exec()

    def show_kontenplan_learner(self):
        from src.ui.kontenplan_learner_dialog import KontenplanLearnerDialog

        cur = self.current_client if self.current_client and self.current_client != "Kein Kunde" else None
        dlg = KontenplanLearnerDialog(
            parent=self,
            controller=self.controller,
            config_manager=self.config_manager,
            initial_client=cur,
            initial_typ="ER",
        )
        dlg.exec()

    def show_settings(self):
        self.active_tool = "settings"
        self.container.setCurrentWidget(self.settings_frame)
        self.settings_frame.refresh_templates()
        self.reset_sidebar_buttons()

    def change_language(self, choice):
        self.lang = choice
        self.config_manager.set("language", choice)
        self.sidebar_btn_2.setText(translator.get(self.lang, "btn_xml_to_excel"))
        self.sidebar_btn_csv.setText(translator.get(self.lang, "btn_csv_to_excel"))
        self.sidebar_btn_3.setText(translator.get(self.lang, "btn_buchung_erstellen"))
        self.sidebar_btn_preview.setText(translator.get(self.lang, "btn_invoice_preview", default="Rechnungsvorschau"))
        self.sidebar_btn_rules.setText(translator.get(self.lang, "btn_rules_bpoint", default="Regeln & B.Point"))
        self.sidebar_btn_learner.setText(translator.get(self.lang, "btn_kontenplan_learner"))
        self.settings_frame.update_ui_text(self.lang)
        self.dashboard_frame.refresh()
        for tid, t in self.tool_frames.items():
            lbl_key = "drop_label_csv" if tid == "csv_to_excel" else "drop_label"
            t["label"].setText(translator.get(self.lang, lbl_key))
            t["btn_f"].setText(translator.get(self.lang, "btn_files"))
            t["btn_d"].setText(translator.get(self.lang, "btn_folder"))

    def refresh_clients(self):
        self.client_manager.all_clients = self.controller.get_all_clients()
        if not self.client_manager.all_clients:
            self.current_client = None
            self.search_client_entry.setText("Kein Kunde")
            self.search_client_entry.setCursorPosition(0)
        else:
            saved_client = self.config_manager.get("last_client")
            if saved_client and saved_client in self.client_manager.all_clients:
                self.current_client = saved_client
            elif getattr(self, "current_client", None) not in self.client_manager.all_clients:
                self.current_client = self.client_manager.all_clients[0]
            self.search_client_entry.setText(self.current_client)
            self.search_client_entry.setCursorPosition(0)
            self.on_client_changed(self.current_client)
        self.render_client_list()

    def render_client_list(self, filtered_clients=None):
        for i in reversed(range(self.client_list_layout.count())):
            item = self.client_list_layout.itemAt(i)
            if item.widget():
                item.widget().setParent(None)
            elif item.spacerItem():
                self.client_list_layout.removeItem(item)

        clients_to_show = filtered_clients if filtered_clients is not None else self.client_manager.all_clients
        if not clients_to_show:
            self.client_list_layout.addWidget(QLabel("Kein Kunde gefunden"))
            self.client_list_layout.addStretch()
            return

        try:
            unconfirmed_set = self.controller.db.get_clients_with_unconfirmed_cache()
        except Exception as e:
            logger.error("Fehler beim Laden des Unbestätigt-Status: %s", e)
            unconfirmed_set = set()

        for c in clients_to_show:
            item_widget = QWidget()
            item_widget.setObjectName("ClientItem")
            item_layout = QHBoxLayout(item_widget)
            item_layout.setContentsMargins(5, 5, 5, 5)

            avatar = QLabel()
            avatar.setPixmap(qta.icon("fa5s.user-circle", color="#8c98a4").pixmap(18, 18))
            item_layout.addWidget(avatar)

            lbl_name = QLabel(c)
            lbl_name.setObjectName("ClientName")
            is_active = c == self.current_client
            item_widget.setProperty("active", "true" if is_active else "false")
            lbl_name.setProperty("active", "true" if is_active else "false")
            item_layout.addWidget(lbl_name)
            item_layout.addStretch()

            dot = QLabel()
            dot.setPixmap(qta.icon("fa5s.circle", color="#cc0000" if c in unconfirmed_set else "#2e9e63").pixmap(8, 8))
            item_layout.addWidget(dot)

            item_widget.mousePressEvent = lambda event, name=c: self.select_client_from_list(name)
            item_widget.setCursor(Qt.CursorShape.PointingHandCursor)
            self.client_list_layout.addWidget(item_widget)

        self.client_list_layout.addStretch()

    def filter_clients(self, text: str):
        query = text.lower()
        filtered = self.client_manager.all_clients if not query else [c for c in self.client_manager.all_clients if query in c.lower()]
        self.render_client_list(filtered_clients=filtered)

    def select_client_from_list(self, choice: str):
        self.search_client_entry.setText(choice)
        self.search_client_entry.setCursorPosition(0)
        self.on_client_changed(choice)
        self.render_client_list()

    @property
    def current_client(self):
        return self.client_manager.current_client

    @current_client.setter
    def current_client(self, value):
        self.client_manager.current_client = value

    def on_client_changed(self, choice):
        if choice and choice not in ("Kein Kunde", "Kein Kunde gefunden"):
            if choice not in self.client_manager.all_clients:
                self.refresh_clients()
            self.current_client = choice
            logger.info("\nKunde gewechselt zu: %s", self.current_client)
            self.config_manager.set("last_client", self.current_client)
            self.config_manager.add_recent_client(self.current_client)
            if self.active_tool == "dashboard":
                self.dashboard_frame.refresh()
            elif self.active_tool == "cache_editor":
                self.cache_editor_frame.load_data()
            elif self.active_tool == "rules_vehicles":
                self.rules_vehicles_frame.refresh_rules()
        else:
            self.current_client = None

    def get_initial_dir(self) -> str:
        if self.current_client and self.current_client != "Kein Kunde":
            rechnungen_dir = os.path.join(self.controller.get_client_dir(self.current_client), "Rechnungen")
            if os.path.exists(rechnungen_dir):
                return rechnungen_dir
        return os.getcwd()

    def select_files(self, tool_id=None):
        if tool_id:
            self.active_tool = tool_id
        files, _ = QFileDialog.getOpenFileNames(self, "Dateien auswählen", self.get_initial_dir())
        if files:
            self.process_paths(files, tool_id=tool_id or self.active_tool)

    def select_folder(self, tool_id=None):
        if tool_id:
            self.active_tool = tool_id
        folder = QFileDialog.getExistingDirectory(self, "Ordner auswählen", self.get_initial_dir())
        if folder:
            self.process_paths([folder], tool_id=tool_id or self.active_tool)

    def process_paths(self, paths, tool_id=None):
        tid = tool_id or self.active_tool
        if tid not in self.tool_frames:
            return
        self.controller.process_paths(
            paths=paths,
            active_tool=tid,
            current_client=self.current_client,
            on_start=lambda: self.signaller.task_started_signal.emit(tid),
            on_finish=lambda ok, files, err: self.signaller.task_finished_signal.emit(tid, ok, files, err),
            progress_callback=lambda pct: self.signaller.task_progress_signal.emit(tid, pct),
        )

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls()]
        if paths:
            self.process_paths(paths)

    def closeEvent(self, event):
        if getattr(self.cache_editor_frame, "is_dirty", False):
            reply = QMessageBox.question(
                self,
                "Ungespeicherte Änderungen",
                "Es gibt noch ungespeicherte Änderungen im KI-Cache.\nMöchtest du diese vor dem Beenden speichern?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save,
            )
            if reply == QMessageBox.StandardButton.Save:
                self.cache_editor_frame.save_data()
            elif reply == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
        self.print_queue.put(None)
        self.controller.shutdown()
        event.accept()
