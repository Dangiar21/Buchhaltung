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
    QFrame,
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
from src.core.llm_provider import PROVIDER_PRESETS
from src.core.logger import setup_logger
from src.core.text_utils import get_project_root
from src.ui.cache_editor import CacheEditorFrame
from src.ui.client_manager import ClientManager
from src.ui.dashboard import DashboardFrame
from src.ui.invoice_preview_dialog import InvoicePreviewDialog
from src.ui.rules_vehicles_frame import RulesVehiclesFrame
from src.ui.settings import SettingsFrame
from src.ui.theme import apply_theme, ui_font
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
        logger.warning("Konnte Datei/Ordner nicht automatisch öffnen (%s): %s", path, e)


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

        self.setMinimumSize(1024, 680)
        self.resize(1180, 740)
        apply_theme(QApplication.instance())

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
        self._build_right_area()

        self.update_window_title()
        self.refresh_clients()
        self.process_print_queue()
        self.show_dashboard()

    def update_window_title(self) -> None:
        ai_provider = str(self.config_manager.get("ai_provider", "ollama") or "ollama").strip().lower()
        if ai_provider == "gemini" and ai_provider in PROVIDER_PRESETS:
            mode_str = "Gemini API"
        else:
            mode_str = "Ollama lokal"
        self.setWindowTitle(f"Buchhaltung Suite – {mode_str}")

    def _build_sidebar(self):
        self.sidebar_frame = QWidget()
        self.sidebar_frame.setFixedWidth(250)
        self.sidebar_frame.setObjectName("SidebarFrame")
        self.sidebar_layout = QVBoxLayout(self.sidebar_frame)
        self.sidebar_layout.setContentsMargins(14, 18, 14, 16)
        self.sidebar_layout.setSpacing(6)
        self.main_layout.addWidget(self.sidebar_frame)

        self.logo_label = QLabel("Buchhaltung Suite")
        self.logo_label.setObjectName("SidebarTitle")
        self.sidebar_layout.addWidget(self.logo_label)

        self.btn_dashboard = QPushButton("  Übersicht")
        self.btn_dashboard.setObjectName("SidebarBtn")
        self.btn_dashboard.setIcon(qta.icon("fa5s.home", color="#64748b"))
        self.btn_dashboard.clicked.connect(self.show_dashboard)
        self.sidebar_layout.addWidget(self.btn_dashboard)

        lbl_clients = QLabel("MANDANTEN")
        lbl_clients.setObjectName("SidebarSectionLabel")
        self.sidebar_layout.addWidget(lbl_clients)

        # Suchfeld ist strikt vom aktiven Mandanten getrennt!
        self.search_client_entry = QLineEdit()
        self.search_client_entry.setPlaceholderText("Kunden filtern...")
        self.search_client_entry.setClearButtonEnabled(True)
        self.search_client_entry.addAction(
            qta.icon("fa5s.search", color="#94a3b8"), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search_client_entry.textChanged.connect(self.filter_clients)

        client_search_layout = QHBoxLayout()
        client_search_layout.setContentsMargins(0, 0, 0, 0)
        client_search_layout.setSpacing(6)
        client_search_layout.addWidget(self.search_client_entry, 1)
        btn_add_client = QPushButton()
        btn_add_client.setObjectName("ActionBtn")
        btn_add_client.setIcon(qta.icon("fa5s.plus", color="#334155"))
        btn_add_client.setToolTip("Neuen Mandanten anlegen")
        btn_add_client.setFixedWidth(32)
        btn_add_client.clicked.connect(lambda: self.client_manager.open_new_client_dialog())
        client_search_layout.addWidget(btn_add_client)
        self.sidebar_layout.addLayout(client_search_layout)

        self.client_scroll = QScrollArea()
        self.client_scroll.setWidgetResizable(True)
        self.client_scroll.setMinimumHeight(140)
        self.client_list_widget = QWidget()
        self.client_list_layout = QVBoxLayout(self.client_list_widget)
        self.client_list_layout.setContentsMargins(0, 2, 0, 2)
        self.client_list_layout.setSpacing(2)
        self.client_list_layout.addStretch()
        self.client_scroll.setWidget(self.client_list_widget)
        self.sidebar_layout.addWidget(self.client_scroll, 1)

        self.btn_edit_client = QPushButton("  Mandant bearbeiten")
        self.btn_edit_client.setObjectName("ActionBtn")
        self.btn_edit_client.setIcon(qta.icon("fa5s.user-edit", color="#475569"))
        self.btn_edit_client.clicked.connect(
            lambda: self.client_manager.open_new_client_dialog(edit_client_name=self.current_client)
            if self.current_client and self.current_client != "Kein Kunde"
            else QMessageBox.information(self, "Kein Mandant", "Bitte wähle zuerst einen Mandanten aus.")
        )
        self.sidebar_layout.addWidget(self.btn_edit_client)

        lbl_tools = QLabel("WERKZEUGE")
        lbl_tools.setObjectName("SidebarSectionLabel")
        self.sidebar_layout.addWidget(lbl_tools)

        self.sidebar_btn_2 = QPushButton("  XML zu Excel")
        self.sidebar_btn_2.setObjectName("SidebarBtn")
        self.sidebar_btn_2.setIcon(qta.icon("fa5s.file-excel", color="#64748b"))
        self.sidebar_btn_2.clicked.connect(lambda: self.show_tool("xml_to_excel"))
        self.sidebar_layout.addWidget(self.sidebar_btn_2)

        self.sidebar_btn_csv = QPushButton("  CSV zu Excel")
        self.sidebar_btn_csv.setObjectName("SidebarBtn")
        self.sidebar_btn_csv.setIcon(qta.icon("fa5s.file-csv", color="#64748b"))
        self.sidebar_btn_csv.clicked.connect(lambda: self.show_tool("csv_to_excel"))
        self.sidebar_layout.addWidget(self.sidebar_btn_csv)

        self.sidebar_btn_3 = QPushButton("  Buchung erstellen")
        self.sidebar_btn_3.setObjectName("SidebarBtn")
        self.sidebar_btn_3.setIcon(qta.icon("fa5s.edit", color="#64748b"))
        self.sidebar_btn_3.clicked.connect(lambda: self.show_tool("buchung_erstellen"))
        self.sidebar_layout.addWidget(self.sidebar_btn_3)

        self.sidebar_btn_preview = QPushButton("  Rechnungsvorschau ↗")
        self.sidebar_btn_preview.setObjectName("SidebarBtn")
        self.sidebar_btn_preview.setToolTip("Öffnet ein separates Vorschaufenster für XML/P7M-Dateien")
        self.sidebar_btn_preview.setIcon(qta.icon("fa5s.eye", color="#64748b"))
        self.sidebar_btn_preview.clicked.connect(self.show_invoice_preview)
        self.sidebar_layout.addWidget(self.sidebar_btn_preview)

        lbl_system = QLabel("SYSTEM")
        lbl_system.setObjectName("SidebarSectionLabel")
        self.sidebar_layout.addWidget(lbl_system)

        self.sidebar_btn_5 = QPushButton("  KI-Training (Cache)")
        self.sidebar_btn_5.setObjectName("SidebarBtn")
        self.sidebar_btn_5.setIcon(qta.icon("fa5s.database", color="#64748b"))
        self.sidebar_btn_5.clicked.connect(self.show_cache_editor)
        self.sidebar_layout.addWidget(self.sidebar_btn_5)

        self.sidebar_btn_rules = QPushButton("  Regeln & B.Point")
        self.sidebar_btn_rules.setObjectName("SidebarBtn")
        self.sidebar_btn_rules.setIcon(qta.icon("fa5s.sliders-h", color="#64748b"))
        self.sidebar_btn_rules.clicked.connect(self.show_rules_vehicles)
        self.sidebar_layout.addWidget(self.sidebar_btn_rules)

        self.sidebar_btn_learner = QPushButton("  KI-Beispiel-Generator ↗")
        self.sidebar_btn_learner.setObjectName("SidebarBtn")
        self.sidebar_btn_learner.setToolTip("Öffnet den Assistenten als separates Fenster")
        self.sidebar_btn_learner.setIcon(qta.icon("fa5s.magic", color="#64748b"))
        self.sidebar_btn_learner.clicked.connect(self.show_kontenplan_learner)
        self.sidebar_layout.addWidget(self.sidebar_btn_learner)

        self.btn_settings = QPushButton("  Einstellungen")
        self.btn_settings.setObjectName("SettingsBtn")
        self.btn_settings.setIcon(qta.icon("fa5s.cog", color="#475569"))
        self.btn_settings.clicked.connect(self.show_settings)
        self.sidebar_layout.addSpacing(6)
        self.sidebar_layout.addWidget(self.btn_settings)

    def _build_right_area(self):
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # Persistente Kopfzeile zeigt den aktiven Mandanten auf allen Arbeitsseiten
        self.client_banner = QFrame()
        self.client_banner.setObjectName("ActiveClientBanner")
        self.client_banner.setFixedHeight(42)
        cb_layout = QHBoxLayout(self.client_banner)
        cb_layout.setContentsMargins(20, 0, 20, 0)
        cb_layout.setSpacing(8)
        cb_icon = QLabel()
        cb_icon.setPixmap(qta.icon("fa5s.building", color="#3a7ebf").pixmap(15, 15))
        cb_layout.addWidget(cb_icon)
        self.lbl_active_client_banner = QLabel("Aktiver Mandant: –")
        self.lbl_active_client_banner.setFont(ui_font(10, bold=True))
        cb_layout.addWidget(self.lbl_active_client_banner)
        cb_layout.addStretch()
        self.lbl_banner_cache_status = QLabel("")
        self.lbl_banner_cache_status.setStyleSheet("font-size: 9pt; color: #64748b;")
        cb_layout.addWidget(self.lbl_banner_cache_status)
        right_layout.addWidget(self.client_banner)

        self.container = QStackedWidget()
        right_layout.addWidget(self.container, 1)
        self.main_layout.addWidget(right_panel, 1)

        self.dashboard_frame = DashboardFrame(self.container, self.config_manager, self.controller)
        self.container.addWidget(self.dashboard_frame)

        self.settings_frame = SettingsFrame(self.container, self.config_manager, self)
        self.container.addWidget(self.settings_frame)

        self.tool_frames = {}
        for tool_id in ("buchung_erstellen", "xml_to_excel", "csv_to_excel"):
            frame = QWidget()
            parts = build_tool_frame(frame, self, tool_id)
            self.container.addWidget(frame)
            self.tool_frames[tool_id] = parts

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

    def _update_active_client_banner(self):
        cur = self.current_client
        show_banner = self.active_tool in ("buchung_erstellen", "xml_to_excel", "csv_to_excel", "cache_editor", "rules_vehicles")
        self.client_banner.setVisible(show_banner)
        if not cur or cur in ("Kein Kunde", "Kein Kunde gefunden"):
            self.lbl_active_client_banner.setText("Aktiver Mandant: keiner ausgewählt")
            self.lbl_banner_cache_status.setText("")
            return
        self.lbl_active_client_banner.setText(f"Aktiver Mandant: {cur}")
        try:
            unconf = sum(1 for e in self.controller.db.get_cache_entries(cur) if not e.get("confirmed"))
            if unconf > 0:
                self.lbl_banner_cache_status.setText(f"● {unconf} offene KI-Vorschläge im Cache")
                self.lbl_banner_cache_status.setStyleSheet("font-size: 9pt; color: #dc2626; font-weight: bold;")
            else:
                self.lbl_banner_cache_status.setText("● Cache vollständig bestätigt")
                self.lbl_banner_cache_status.setStyleSheet("font-size: 9pt; color: #16a34a;")
        except Exception:
            self.lbl_banner_cache_status.setText("")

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
            parts = self.tool_frames[tool_id]
            parts["btn_f"].setEnabled(False)
            parts["btn_d"].setEnabled(False)
            parts["btn_c"].show()
            parts["result_banner"].hide()
            parts["prog"].setValue(0)

    def _on_task_progress(self, tool_id: str, percent: int):
        if tool_id in self.tool_frames:
            self.tool_frames[tool_id]["prog"].setValue(max(0, min(100, percent)))

    def _on_task_finished(self, tool_id: str, success: bool, generated_files: list, error_msg: str):
        if tool_id in self.tool_frames:
            parts = self.tool_frames[tool_id]
            parts["btn_f"].setEnabled(True)
            parts["btn_d"].setEnabled(True)
            parts["btn_c"].hide()
            if success and generated_files:
                names = ", ".join(os.path.basename(p) for p in generated_files[:3])
                if len(generated_files) > 3:
                    names += f" (+{len(generated_files) - 3})"
                out_dir = os.path.dirname(generated_files[0])
                parts["result_label"].setText(f"Fertig: {names}")
                parts["result_dir"] = out_dir
                parts["result_banner"].show()
        self._running_tool_id = None
        self.render_client_list()
        self._update_active_client_banner()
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
            color = "#2563a6" if is_active else "#64748b"
            btn.setIcon(qta.icon(icon_name, color=color))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def show_dashboard(self):
        self.active_tool = "dashboard"
        self.container.setCurrentWidget(self.dashboard_frame)
        self.dashboard_frame.refresh()
        self._update_active_client_banner()
        self.reset_sidebar_buttons()

    def show_tool(self, tool_id):
        self.active_tool = tool_id
        self.container.setCurrentWidget(self.tool_frames[tool_id]["frame"])
        self._update_active_client_banner()
        self.reset_sidebar_buttons()
        logger.info("Bereit. Ziehe Dateien oder Ordner einfach in den Bereich oben.")

    def show_cache_editor(self):
        self.active_tool = "cache_editor"
        self.container.setCurrentWidget(self.cache_editor_frame)
        self._update_active_client_banner()
        self.reset_sidebar_buttons()
        self.cache_editor_frame.load_data()

    def show_rules_vehicles(self):
        self.active_tool = "rules_vehicles"
        self.container.setCurrentWidget(self.rules_vehicles_frame)
        self._update_active_client_banner()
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
        self._update_active_client_banner()
        self.reset_sidebar_buttons()

    def refresh_clients(self):
        self.client_manager.all_clients = self.controller.get_all_clients()
        if not self.client_manager.all_clients:
            self.on_client_changed(None)
        else:
            saved_client = self.config_manager.get("last_client")
            if saved_client and saved_client in self.client_manager.all_clients:
                self.current_client = saved_client
            elif getattr(self, "current_client", None) not in self.client_manager.all_clients:
                self.current_client = self.client_manager.all_clients[0]
            self.on_client_changed(self.current_client)
        self.filter_clients(self.search_client_entry.text())
        self._update_active_client_banner()

    def render_client_list(self, filtered_clients=None):
        for i in reversed(range(self.client_list_layout.count())):
            item = self.client_list_layout.itemAt(i)
            if item.widget():
                item.widget().setParent(None)
            elif item.spacerItem():
                self.client_list_layout.removeItem(item)

        clients_to_show = filtered_clients if filtered_clients is not None else self.client_manager.all_clients
        if not clients_to_show:
            lbl = QLabel("Kein Mandant gefunden")
            lbl.setStyleSheet("color: #64748b; padding: 6px;")
            self.client_list_layout.addWidget(lbl)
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
            item_layout.setContentsMargins(8, 6, 8, 6)

            is_active = c == self.current_client
            avatar = QLabel()
            avatar.setPixmap(qta.icon("fa5s.user-circle", color="#2563a6" if is_active else "#94a3b8").pixmap(16, 16))
            item_layout.addWidget(avatar)

            lbl_name = QLabel(c)
            lbl_name.setObjectName("ClientName")
            item_widget.setProperty("active", "true" if is_active else "false")
            lbl_name.setProperty("active", "true" if is_active else "false")
            item_layout.addWidget(lbl_name)
            item_layout.addStretch()

            has_open = c in unconfirmed_set
            dot = QLabel()
            dot.setPixmap(qta.icon("fa5s.circle", color="#dc2626" if has_open else "#16a34a").pixmap(8, 8))
            dot.setToolTip(
                "Offene KI-Vorschläge im Cache (bitte prüfen)" if has_open else "Alle Cache-Einträge bestätigt"
            )
            item_layout.addWidget(dot)

            item_widget.mousePressEvent = lambda event, name=c: self.select_client_from_list(name)
            item_widget.setCursor(Qt.CursorShape.PointingHandCursor)
            self.client_list_layout.addWidget(item_widget)

        self.client_list_layout.addStretch()

    def filter_clients(self, text: str):
        query = (text or "").lower().strip()
        filtered = (
            self.client_manager.all_clients
            if not query
            else [c for c in self.client_manager.all_clients if query in c.lower()]
        )
        self.render_client_list(filtered_clients=filtered)

    def select_client_from_list(self, choice: str):
        self.on_client_changed(choice)
        self.filter_clients(self.search_client_entry.text())

    @property
    def current_client(self):
        return self.client_manager.current_client

    @current_client.setter
    def current_client(self, value):
        self.client_manager.current_client = value

    def on_client_changed(self, choice):
        if choice and choice not in ("Kein Kunde", "Kein Kunde gefunden"):
            if choice not in self.client_manager.all_clients:
                self.client_manager.all_clients = self.controller.get_all_clients()
            self.current_client = choice
            logger.info("\nMandant gewechselt zu: %s", self.current_client)
            self.config_manager.set("last_client", self.current_client)
            self.config_manager.add_recent_client(self.current_client)
            self._update_active_client_banner()
            if self.active_tool == "dashboard":
                self.dashboard_frame.refresh()
            elif self.active_tool == "cache_editor":
                self.cache_editor_frame.load_data()
            elif self.active_tool == "rules_vehicles":
                self.rules_vehicles_frame.refresh_all()
        else:
            self.current_client = None
            self._update_active_client_banner()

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
        if self.active_tool in self.tool_frames and event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        if self.active_tool not in self.tool_frames:
            event.ignore()
            return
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
