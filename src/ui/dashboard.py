import os
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont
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
from src.core.llm_provider import is_local_url
from src.core.translations import translator
from src.ui.audit_log_dialog import AuditLogDialog


class RestoreBackupDialog(QDialog):
    def __init__(self, parent, controller, config_manager):
        super().__init__(parent)
        self.controller = controller
        self.config_manager = config_manager
        self.lang = self.config_manager.get("language", "DE")
        self.selected_backup_path = None

        self.setWindowTitle(translator.get(self.lang, "restore_dialog_title", "Backup wiederherstellen"))
        self.resize(550, 400)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(15)

        title = QLabel(translator.get(self.lang, "restore_dialog_title", "Backup wiederherstellen"))
        title.setFont(QFont("Segoe UI", 16, QFont.Weight.Bold))
        layout.addWidget(title)

        desc = QLabel(translator.get(self.lang, "restore_dialog_desc"))
        desc.setWordWrap(True)
        layout.addWidget(desc)

        self.list_widget = QListWidget()
        layout.addWidget(self.list_widget)

        self.backups = self.controller.get_available_backups()
        for b in self.backups:
            size_str = f"{b['size_kb']:.1f} KB" if b["size_kb"] < 1024 else f"{b['size_kb']/1024.0:.1f} MB"
            item = QListWidgetItem(f"📦 {b['filename']}  ({b['formatted_time']} - {size_str})")
            item.setData(Qt.ItemDataRole.UserRole, b["path"])
            self.list_widget.addItem(item)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

        btn_browse = QPushButton(translator.get(self.lang, "btn_browse_backup"))
        btn_browse.setObjectName("ToolBtnSecondary")
        btn_browse.clicked.connect(self.browse_external)
        layout.addWidget(btn_browse)

        btn_box = QHBoxLayout()
        btn_box.addStretch()
        btn_cancel = QPushButton("Abbrechen")
        btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(btn_cancel)
        btn_confirm = QPushButton(translator.get(self.lang, "btn_restore"))
        btn_confirm.setObjectName("ToolBtn")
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
        self.main_layout.setContentsMargins(40, 35, 40, 35)
        self.main_layout.setSpacing(22)

        title = QLabel("Dashboard Overview")
        title.setObjectName("DashboardTitle")
        self.main_layout.addWidget(title)

        # OneDrive-Datenschutz-Warnbanner
        self.onedrive_banner = QFrame()
        self.onedrive_banner.setStyleSheet(
            "QFrame { background-color: #fef3c7; border: 1px solid #f59e0b; border-radius: 8px; padding: 10px; }"
        )
        banner_layout = QHBoxLayout(self.onedrive_banner)
        self.lbl_onedrive_warn = QLabel("")
        self.lbl_onedrive_warn.setStyleSheet("color: #92400e; font-weight: bold; border: none;")
        self.lbl_onedrive_warn.setWordWrap(True)
        banner_layout.addWidget(self.lbl_onedrive_warn)
        self.main_layout.addWidget(self.onedrive_banner)

        stats_layout = QHBoxLayout()
        stats_layout.setSpacing(25)

        self.card_clients, body_clients = self.create_card("Gesamte Kunden", "Blue")
        self.lbl_client_count = QLabel("-")
        self.lbl_client_count.setFont(QFont("Segoe UI", 36, QFont.Weight.Bold))
        self.lbl_client_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body_clients.layout().addWidget(self.lbl_client_count)
        self.lbl_db_meta = QLabel("")
        self.lbl_db_meta.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_db_meta.setStyleSheet("color: #64748b; font-size: 9.5pt;")
        body_clients.layout().addWidget(self.lbl_db_meta)
        stats_layout.addWidget(self.card_clients)

        self.card_backup, body_backup = self.create_card("Letztes Backup", "Blue")
        self.lbl_last_backup = QLabel("-")
        self.lbl_last_backup.setFont(QFont("Segoe UI", 16, QFont.Weight.Medium))
        self.lbl_last_backup.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body_backup.layout().addWidget(self.lbl_last_backup)

        lang = self.config_manager.get("language", "DE")
        self.btn_create_backup = QPushButton(translator.get(lang, "btn_create_backup"))
        self.btn_create_backup.setObjectName("ToolBtn")
        self.btn_create_backup.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_create_backup.setIcon(qta.icon("fa5s.save", color="white"))
        self.btn_create_backup.clicked.connect(self.trigger_backup)
        body_backup.layout().addWidget(self.btn_create_backup)

        self.btn_restore_backup = QPushButton(translator.get(lang, "btn_restore_backup"))
        self.btn_restore_backup.setObjectName("ToolBtnSecondary")
        self.btn_restore_backup.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_restore_backup.setIcon(qta.icon("fa5s.history", color="#3b82f6"))
        self.btn_restore_backup.clicked.connect(self.trigger_restore)
        body_backup.layout().addWidget(self.btn_restore_backup)
        stats_layout.addWidget(self.card_backup)

        self.card_recent, body_recent = self.create_card("Zuletzt & Lokale KI", "Green")
        self.lbl_recent_clients = QLabel("-")
        self.lbl_recent_clients.setFont(QFont("Segoe UI", 11))
        self.lbl_recent_clients.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        body_recent.layout().addWidget(self.lbl_recent_clients)
        self.lbl_ai_status = QLabel("")
        self.lbl_ai_status.setWordWrap(True)
        self.lbl_ai_status.setStyleSheet("color: #16a34a; font-weight: bold; font-size: 9.5pt;")
        body_recent.layout().addWidget(self.lbl_ai_status)

        self.lbl_active_client_status = QLabel("")
        self.lbl_active_client_status.setWordWrap(True)
        self.lbl_active_client_status.setStyleSheet("color: #64748b; font-size: 9.5pt;")
        body_recent.layout().addWidget(self.lbl_active_client_status)

        self.btn_audit_log = QPushButton(translator.get(lang, "btn_audit_log", default="📜 Audit-Log"))
        self.btn_audit_log.setObjectName("ToolBtnSecondary")
        self.btn_audit_log.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_audit_log.clicked.connect(self.open_audit_log)
        body_recent.layout().addWidget(self.btn_audit_log)
        stats_layout.addWidget(self.card_recent)

        self.main_layout.addLayout(stats_layout)
        self.main_layout.addStretch()

    def create_card(self, title_text, color_theme="Blue"):
        card = QFrame()
        card.setObjectName("DashboardCard")
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(20)
        shadow.setColor(QColor(0, 0, 0, 30))
        shadow.setOffset(0, 6)
        card.setGraphicsEffect(shadow)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame()
        header.setObjectName(f"CardHeader{color_theme}")
        header.setFixedHeight(50)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(15, 0, 15, 0)
        icon_label = QLabel()
        if "Kunden" in title_text:
            icon_label.setPixmap(qta.icon("fa5s.users", color="white").pixmap(20, 20))
        elif "Backup" in title_text:
            icon_label.setPixmap(qta.icon("fa5s.cloud-upload-alt", color="white").pixmap(20, 20))
        else:
            icon_label.setPixmap(qta.icon("fa5s.shield-alt", color="white").pixmap(20, 20))
        header_layout.addWidget(icon_label)
        lbl_title = QLabel(title_text)
        lbl_title.setObjectName("CardTitle")
        header_layout.addWidget(lbl_title)
        header_layout.addStretch()

        body = QFrame()
        body.setObjectName("CardBody")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(20, 22, 20, 22)
        body_layout.setSpacing(10)
        layout.addWidget(header)
        layout.addWidget(body)
        return card, body

    def trigger_backup(self):
        lang = self.config_manager.get("language", "DE")
        self.btn_create_backup.setEnabled(False)
        self.btn_create_backup.setText(translator.get(lang, "backup_in_progress"))
        self.controller.create_backup(on_finish=lambda ok, res: self.backup_finished_signal.emit(ok, str(res)))

    def _on_backup_finished(self, success, res):
        lang = self.config_manager.get("language", "DE")
        self.btn_create_backup.setEnabled(True)
        self.btn_create_backup.setText(translator.get(lang, "btn_create_backup"))
        self.refresh()
        if success:
            QMessageBox.information(
                self,
                "Backup erfolgreich",
                f"✅ {translator.get(lang, 'backup_success')}\n\n{os.path.basename(res)}\n\n(Ordner 'Backups')",
            )
        else:
            QMessageBox.critical(self, "Backup-Fehler", f"❌ Fehler beim Backup:\n\n{res}")

    def trigger_restore(self):
        dialog = RestoreBackupDialog(self, self.controller, self.config_manager)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected_backup_path:
            zip_path = dialog.selected_backup_path
            lang = self.config_manager.get("language", "DE")
            reply = QMessageBox.warning(
                self,
                translator.get(lang, "restore_confirm_title"),
                translator.get(lang, "restore_confirm_msg").format(filename=os.path.basename(zip_path)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.btn_create_backup.setEnabled(False)
                self.btn_restore_backup.setEnabled(False)
                self.btn_restore_backup.setText(translator.get(lang, "restore_in_progress"))
                self.controller.restore_backup(zip_path, on_finish=lambda ok, res: self.restore_finished_signal.emit(ok, str(res)))

    def _on_restore_finished(self, success, res):
        lang = self.config_manager.get("language", "DE")
        self.btn_create_backup.setEnabled(True)
        self.btn_restore_backup.setEnabled(True)
        self.btn_restore_backup.setText(translator.get(lang, "btn_restore_backup"))
        self.refresh()
        main_win = self.window()
        if hasattr(main_win, "refresh_clients"):
            main_win.refresh_clients()
        if success:
            QMessageBox.information(
                self,
                "Wiederherstellung erfolgreich",
                f"✅ {translator.get(lang, 'restore_success')}\n\n{os.path.basename(res)}",
            )
        else:
            QMessageBox.critical(self, "Wiederherstellungs-Fehler", f"❌ {translator.get(lang, 'restore_error')}\n\n{res}")

    def open_audit_log(self):
        main_win = self.window()
        cur = getattr(main_win, "current_client", None)
        if cur in ("Kein Kunde", "Kein Kunde gefunden"):
            cur = None
        dlg = AuditLogDialog(self, self.controller.db, initial_client=cur)
        dlg.exec()

    def refresh(self):
        lang = self.config_manager.get("language", "DE")
        stats = self.controller.get_dashboard_stats()
        self.lbl_client_count.setText(str(stats.get("client_count", 0)))
        self.lbl_db_meta.setText(
            f"{stats.get('rules_count', 0)} Regeln · {stats.get('vehicles_count', 0)} Fahrzeuge"
        )
        self.lbl_last_backup.setText(stats.get("last_backup", "Nie"))

        recent = self.config_manager.get("recent_clients", [])
        self.lbl_recent_clients.setText("\n".join(recent) if recent else "Keine")

        model = self.config_manager.get("ollama_model_stage1", "gemma4:26b")
        base_url = self.config_manager.get("ollama_base_url", "http://127.0.0.1:11434")
        if is_local_url(base_url):
            self.lbl_ai_status.setText(f"🟢 {translator.get(lang, 'local_ai_badge')}\nModell: {model}")
            self.lbl_ai_status.setStyleSheet("color: #16a34a; font-weight: bold; font-size: 9.5pt;")
        else:
            self.lbl_ai_status.setText(f"🟡 Remote-Endpoint: {base_url}\nModell: {model}")
            self.lbl_ai_status.setStyleSheet("color: #d97706; font-weight: bold; font-size: 9.5pt;")

        in_onedrive = is_in_onedrive(self.controller.base_dir)
        self.onedrive_banner.setVisible(in_onedrive)
        if in_onedrive:
            self.lbl_onedrive_warn.setText(translator.get(lang, "onedrive_warning"))

        main_win = self.window()
        cur = getattr(main_win, "current_client", None)
        if cur and cur not in ("Kein Kunde", "Kein Kunde gefunden"):
            try:
                proc_cnt = self.controller.db.count_processed_invoices(cur)
                unconf_cnt = sum(1 for e in self.controller.db.get_cache_entries(cur) if not e.get("confirmed"))
                self.lbl_active_client_status.setText(
                    f"Aktiver Kunde ({cur}): {proc_cnt} verarbeitete Rechnungen · {unconf_cnt} offen im KI-Cache"
                )
            except Exception:
                self.lbl_active_client_status.setText("")
        else:
            self.lbl_active_client_status.setText("")

        self.btn_create_backup.setText(translator.get(lang, "btn_create_backup"))
        self.btn_restore_backup.setText(translator.get(lang, "btn_restore_backup"))
        self.btn_audit_log.setText(translator.get(lang, "btn_audit_log", default="📜 Audit-Log"))
