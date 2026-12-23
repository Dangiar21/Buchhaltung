import os

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
import qtawesome as qta

from src.core.config import is_in_onedrive
from src.core.llm_provider import PROVIDER_PRESETS, is_local_url
from src.ui.audit_log_dialog import AuditLogDialog
from src.ui.theme import ui_font


class RestoreBackupDialog(QDialog):
    def __init__(self, parent, controller, config_manager):
        super().__init__(parent)
        self.controller = controller
        self.config_manager = config_manager
        self.selected_backup_path = None

        self.setWindowTitle("Backup wiederherstellen")
        self.resize(560, 420)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        title = QLabel("Backup wiederherstellen")
        title.setFont(ui_font(15, bold=True))
        layout.addWidget(title)

        desc = QLabel("Wähle ein Backup aus, um den Datenstand (Mandanten, Rechnungen, KI-Cache, Regeln) wiederherzustellen:")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        self.list_widget = QListWidget()
        layout.addWidget(self.list_widget, 1)

        self.backups = self.controller.get_available_backups()
        for b in self.backups:
            size_str = f"{b['size_kb']:.1f} KB" if b["size_kb"] < 1024 else f"{b['size_kb']/1024.0:.1f} MB"
            item = QListWidgetItem(f"{b['filename']}  ({b['formatted_time']} – {size_str})")
            item.setData(Qt.ItemDataRole.UserRole, b["path"])
            self.list_widget.addItem(item)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

        btn_browse = QPushButton("  Andere ZIP-Datei auswählen...")
        btn_browse.setObjectName("ToolBtnSecondary")
        btn_browse.setIcon(qta.icon("fa5s.folder-open", color="#2563a6"))
        btn_browse.clicked.connect(self.browse_external)
        layout.addWidget(btn_browse)

        btn_box = QHBoxLayout()
        btn_box.addStretch()
        btn_cancel = QPushButton("Abbrechen")
        btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(btn_cancel)
        btn_confirm = QPushButton("Wiederherstellen")
        btn_confirm.setObjectName("PrimaryBtn")
        btn_confirm.clicked.connect(self.accept_selection)
        btn_box.addWidget(btn_confirm)
        layout.addLayout(btn_box)

    def browse_external(self):
        backup_dir = os.path.join(self.controller.base_dir, "Backups")
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Backup-ZIP auswählen", backup_dir if os.path.exists(backup_dir) else "", "ZIP-Dateien (*.zip)"
        )
        if file_path:
            self.selected_backup_path = file_path
            self.accept()

    def accept_selection(self):
        current_item = self.list_widget.currentItem()
        if not current_item and not self.selected_backup_path:
            QMessageBox.warning(self, "Keine Auswahl", "Bitte wähle ein Backup aus.")
            return
        if current_item:
            self.selected_backup_path = current_item.data(Qt.ItemDataRole.UserRole)
        self.accept()


class DashboardFrame(QWidget):
    backup_finished_signal = pyqtSignal(bool, str)
    restore_finished_signal = pyqtSignal(bool, str)

    def __init__(self, parent, config_manager, controller):
        super().__init__(parent)
        self.config_manager = config_manager
        self.controller = controller
        self.backup_finished_signal.connect(self._on_backup_finished)
        self.restore_finished_signal.connect(self._on_restore_finished)

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(32, 28, 32, 28)
        self.main_layout.setSpacing(20)

        head_row = QHBoxLayout()
        title = QLabel("Übersicht")
        title.setObjectName("DashboardTitle")
        head_row.addWidget(title)
        head_row.addStretch()
        self.btn_quick_booking = QPushButton("  Buchung erstellen")
        self.btn_quick_booking.setObjectName("PrimaryBtn")
        self.btn_quick_booking.setIcon(qta.icon("fa5s.play", color="white"))
        self.btn_quick_booking.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_quick_booking.clicked.connect(self._open_booking_tool)
        head_row.addWidget(self.btn_quick_booking)
        self.main_layout.addLayout(head_row)

        # OneDrive-Datenschutz-Warnbanner
        self.onedrive_banner = QFrame()
        self.onedrive_banner.setObjectName("WarningBanner")
        banner_layout = QHBoxLayout(self.onedrive_banner)
        banner_layout.setContentsMargins(8, 6, 8, 6)
        self.lbl_onedrive_warn = QLabel(
            "Datenschutz-Hinweis: Das Datenverzeichnis liegt in OneDrive. Lege echte Mandantendaten am besten in einen rein lokalen Ordner (z. B. C:\\BuchhaltungDaten)."
        )
        self.lbl_onedrive_warn.setFont(ui_font(9, bold=True))
        self.lbl_onedrive_warn.setWordWrap(True)
        banner_layout.addWidget(self.lbl_onedrive_warn)
        self.main_layout.addWidget(self.onedrive_banner)

        stats_layout = QHBoxLayout()
        stats_layout.setSpacing(20)

        # Karte 1: Mandanten & Bestand
        self.card_clients, body_clients = self.create_card("Mandanten", "Blue", "fa5s.users")
        self.lbl_client_count = QLabel("-")
        self.lbl_client_count.setFont(ui_font(34, bold=True))
        self.lbl_client_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body_clients.layout().addWidget(self.lbl_client_count)
        self.lbl_db_meta = QLabel("")
        self.lbl_db_meta.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_db_meta.setStyleSheet("color: #64748b; font-size: 9.5pt;")
        body_clients.layout().addWidget(self.lbl_db_meta)
        body_clients.layout().addStretch()
        stats_layout.addWidget(self.card_clients)

        # Karte 2: Backup & Wiederherstellung
        self.card_backup, body_backup = self.create_card("Letztes Backup", "Blue", "fa5s.cloud-upload-alt")
        self.lbl_last_backup = QLabel("-")
        self.lbl_last_backup.setFont(ui_font(14, bold=True))
        self.lbl_last_backup.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body_backup.layout().addWidget(self.lbl_last_backup)

        self.btn_create_backup = QPushButton("  Jetzt Backup erstellen")
        self.btn_create_backup.setObjectName("ToolBtn")
        self.btn_create_backup.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_create_backup.setIcon(qta.icon("fa5s.save", color="white"))
        self.btn_create_backup.clicked.connect(self.trigger_backup)
        body_backup.layout().addWidget(self.btn_create_backup)

        self.btn_restore_backup = QPushButton("  Backup wiederherstellen")
        self.btn_restore_backup.setObjectName("ToolBtnSecondary")
        self.btn_restore_backup.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_restore_backup.setIcon(qta.icon("fa5s.history", color="#2563a6"))
        self.btn_restore_backup.clicked.connect(self.trigger_restore)
        body_backup.layout().addWidget(self.btn_restore_backup)
        stats_layout.addWidget(self.card_backup)

        # Karte 3: Zuletzt genutzt & KI-Status
        self.card_recent, body_recent = self.create_card("Zuletzt & KI", "Green", "fa5s.shield-alt")
        self.recent_container = QWidget()
        self.recent_layout = QVBoxLayout(self.recent_container)
        self.recent_layout.setContentsMargins(0, 0, 0, 0)
        self.recent_layout.setSpacing(4)
        body_recent.layout().addWidget(self.recent_container)

        self.lbl_ai_status = QLabel("")
        self.lbl_ai_status.setWordWrap(True)
        self.lbl_ai_status.setStyleSheet("color: #16a34a; font-weight: bold; font-size: 9.5pt;")
        body_recent.layout().addWidget(self.lbl_ai_status)

        self.lbl_active_client_status = QLabel("")
        self.lbl_active_client_status.setWordWrap(True)
        self.lbl_active_client_status.setStyleSheet("color: #64748b; font-size: 9pt;")
        body_recent.layout().addWidget(self.lbl_active_client_status)

        self.btn_audit_log = QPushButton("  Audit-Log öffnen")
        self.btn_audit_log.setObjectName("ToolBtnSecondary")
        self.btn_audit_log.setIcon(qta.icon("fa5s.clipboard-list", color="#2563a6"))
        self.btn_audit_log.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_audit_log.clicked.connect(self.open_audit_log)
        body_recent.layout().addWidget(self.btn_audit_log)
        stats_layout.addWidget(self.card_recent)

        self.main_layout.addLayout(stats_layout)
        self.main_layout.addStretch()

    def create_card(self, title_text: str, color_theme: str = "Blue", icon_name: str = "fa5s.users"):
        card = QFrame()
        card.setObjectName("DashboardCard")
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(18)
        shadow.setColor(QColor(15, 23, 42, 22))
        shadow.setOffset(0, 4)
        card.setGraphicsEffect(shadow)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame()
        header.setObjectName(f"CardHeader{color_theme}")
        header.setFixedHeight(48)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(16, 0, 16, 0)
        icon_label = QLabel()
        icon_label.setPixmap(qta.icon(icon_name, color="white").pixmap(18, 18))
        header_layout.addWidget(icon_label)
        lbl_title = QLabel(title_text)
        lbl_title.setObjectName("CardTitle")
        header_layout.addWidget(lbl_title)
        header_layout.addStretch()

        body = QFrame()
        body.setObjectName("CardBody")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(20, 18, 20, 20)
        body_layout.setSpacing(10)
        layout.addWidget(header)
        layout.addWidget(body, 1)
        return card, body

    def _open_booking_tool(self):
        main_win = self.window()
        if hasattr(main_win, "show_tool"):
            main_win.show_tool("buchung_erstellen")

    def _select_recent_client(self, client_name: str):
        main_win = self.window()
        if hasattr(main_win, "select_client_from_list"):
            main_win.select_client_from_list(client_name)

    def trigger_backup(self):
        self.btn_create_backup.setEnabled(False)
        self.btn_create_backup.setText("  Erstelle Backup...")
        self.controller.create_backup(on_finish=lambda ok, res: self.backup_finished_signal.emit(ok, str(res)))

    def _on_backup_finished(self, success, res):
        self.btn_create_backup.setEnabled(True)
        self.btn_create_backup.setText("  Jetzt Backup erstellen")
        self.refresh()
        if success:
            QMessageBox.information(
                self,
                "Backup erfolgreich",
                f"Das Backup wurde erfolgreich erstellt:\n\n{os.path.basename(res)}\n\n(Ordner 'Backups')",
            )
        else:
            QMessageBox.critical(self, "Backup-Fehler", f"Fehler beim Backup:\n\n{res}")

    def trigger_restore(self):
        dialog = RestoreBackupDialog(self, self.controller, self.config_manager)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected_backup_path:
            zip_path = dialog.selected_backup_path
            reply = QMessageBox.warning(
                self,
                "Backup wiederherstellen?",
                f"Möchtest du wirklich den Datenstand aus folgendem Backup wiederherstellen?\n\n{os.path.basename(zip_path)}\n\n"
                "Alle aktuellen Daten (Rechnungen, Mandanten, KI-Cache, Regeln) werden überschrieben!",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.btn_create_backup.setEnabled(False)
                self.btn_restore_backup.setEnabled(False)
                self.btn_restore_backup.setText("  Stelle Backup wieder her...")
                self.controller.restore_backup(
                    zip_path, on_finish=lambda ok, res: self.restore_finished_signal.emit(ok, str(res))
                )

    def _on_restore_finished(self, success, res):
        self.btn_create_backup.setEnabled(True)
        self.btn_restore_backup.setEnabled(True)
        self.btn_restore_backup.setText("  Backup wiederherstellen")
        self.refresh()
        main_win = self.window()
        if hasattr(main_win, "refresh_clients"):
            main_win.refresh_clients()
        if hasattr(main_win, "rules_vehicles_frame") and main_win.rules_vehicles_frame:
            main_win.rules_vehicles_frame.refresh_all()
        if hasattr(main_win, "settings_frame") and main_win.settings_frame:
            main_win.settings_frame.refresh_templates()
        if hasattr(main_win, "update_window_title"):
            main_win.update_window_title()
        if success:
            QMessageBox.information(
                self,
                "Wiederherstellung erfolgreich",
                f"Das Backup wurde erfolgreich wiederhergestellt:\n\n{os.path.basename(res)}",
            )
        else:
            QMessageBox.critical(self, "Wiederherstellungs-Fehler", f"Fehler bei der Wiederherstellung:\n\n{res}")

    def open_audit_log(self):
        main_win = self.window()
        cur = getattr(main_win, "current_client", None)
        if cur in ("Kein Kunde", "Kein Kunde gefunden"):
            cur = None
        dlg = AuditLogDialog(self, self.controller.db, initial_client=cur)
        dlg.exec()

    def refresh(self):
        stats = self.controller.get_dashboard_stats()
        self.lbl_client_count.setText(str(stats.get("client_count", 0)))
        self.lbl_db_meta.setText(
            f"{stats.get('rules_count', 0)} Regeln · {stats.get('vehicles_count', 0)} Fahrzeuge"
        )
        self.lbl_last_backup.setText(stats.get("last_backup", "Nie"))

        # Anklickbare "Zuletzt genutzt"-Mandantenliste
        while self.recent_layout.count():
            child = self.recent_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
        recent = self.config_manager.get("recent_clients", [])
        if recent:
            for cname in recent[:3]:
                btn = QPushButton(f"  {cname}")
                btn.setFlat(True)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setIcon(qta.icon("fa5s.building", color="#3a7ebf"))
                btn.setStyleSheet(
                    "QPushButton { text-align: left; border: none; padding: 3px 4px; color: #2563a6; background: transparent; }"
                    "QPushButton:hover { background-color: #e4f0fa; border-radius: 4px; }"
                )
                btn.clicked.connect(lambda _checked=False, n=cname: self._select_recent_client(n))
                self.recent_layout.addWidget(btn)
        else:
            lbl_none = QLabel("Noch keine Mandanten geöffnet")
            lbl_none.setStyleSheet("color: #64748b; font-size: 9.5pt;")
            self.recent_layout.addWidget(lbl_none)

        ai_provider = str(self.config_manager.get("ai_provider", "ollama") or "ollama").strip().lower()
        if ai_provider == "ollama" or ai_provider not in PROVIDER_PRESETS:
            model = self.config_manager.get("ollama_model_stage1", "gemma4:26b")
            base_url = self.config_manager.get("ollama_base_url", "http://127.0.0.1:11434")
            if is_local_url(base_url):
                self.lbl_ai_status.setText(f"● 100 % Lokal (Ollama)\nModell: {model}")
                self.lbl_ai_status.setStyleSheet("color: #16a34a; font-weight: bold; font-size: 9.5pt;")
            else:
                self.lbl_ai_status.setText(f"● Remote-Endpoint: {base_url}\nModell: {model}")
                self.lbl_ai_status.setStyleSheet("color: #d97706; font-weight: bold; font-size: 9.5pt;")
        else:
            preset = PROVIDER_PRESETS[ai_provider]
            model = self.config_manager.get("api_model_stage1") or preset.get("default_model", "")
            wf = bool(self.config_manager.get("api_waterfall_enabled", True))
            suffix = " + Wasserfall" if wf else ""
            self.lbl_ai_status.setText(f"● Cloud-API ({preset.get('label', ai_provider)}) · anonymisiert\nModell: {model}{suffix}")
            self.lbl_ai_status.setStyleSheet("color: #d97706; font-weight: bold; font-size: 9.5pt;")

        in_onedrive = is_in_onedrive(self.controller.base_dir)
        self.onedrive_banner.setVisible(in_onedrive)

        main_win = self.window()
        cur = getattr(main_win, "current_client", None)
        if cur and cur not in ("Kein Kunde", "Kein Kunde gefunden"):
            try:
                proc_cnt = self.controller.db.count_processed_invoices(cur)
                unconf_cnt = sum(1 for e in self.controller.db.get_cache_entries(cur) if not e.get("confirmed"))
                self.lbl_active_client_status.setText(
                    f"Aktiv ({cur}): {proc_cnt} verarbeitete Rechnungen · {unconf_cnt} offen im KI-Cache"
                )
            except Exception:
                self.lbl_active_client_status.setText("")
        else:
            self.lbl_active_client_status.setText("")
