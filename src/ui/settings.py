import logging
import os
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.core.llm_provider import OllamaProvider, is_local_url
from src.core.rules_engine import (
    export_rules_to_excel,
    export_targa_db_to_excel,
    import_excel_rules_to_db,
    import_targa_excel_to_db,
)
from src.core.text_utils import sanitize_filename
from src.core.translations import translator
from src.ui.kontenplan_editor import KontenplanEditorDialog, parse_kontenplan
from src.ui.theme import apply_theme, ui_font

logger = logging.getLogger(__name__)

RECOMMENDED_MODELS = ["qwen3.5:35b-a3b", "gemma4:26b", "qwen3.5:9b", "gemma4:e4b", "qwen3.5:2b"]


class NewTemplateDialog(QDialog):
    """Dialog zur Neuanlage einer globalen Kontenplan-Vorlage."""

    def __init__(self, parent=None, existing_templates=None):
        super().__init__(parent)
        self.existing_templates = existing_templates or []
        self.setWindowTitle("Neue Kontenplan-Vorlage anlegen")
        self.resize(450, 220)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(15)

        lbl_title = QLabel("Neue Kontenplan-Vorlage")
        lbl_title.setFont(ui_font(14, bold=True))
        layout.addWidget(lbl_title)

        form = QFormLayout()
        form.setSpacing(12)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("z. B. Handel, Handwerk, Gastronomie...")
        form.addRow("Vorlagenname *:", self.name_edit)

        self.base_combo = QComboBox()
        self.base_combo.addItem("Standard-Grundgerüst (neu)", None)
        for t in self.existing_templates:
            self.base_combo.addItem(f"Kopie von '{t}'", t)
        form.addRow("Basierend auf:", self.base_combo)
        layout.addLayout(form)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color: red; font-weight: bold;")
        layout.addWidget(self.error_label)

        btn_box = QHBoxLayout()
        btn_box.addStretch()
        btn_cancel = QPushButton("Abbrechen")
        btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(btn_cancel)
        btn_create = QPushButton("Vorlage erstellen")
        btn_create.setObjectName("PrimaryBtn")
        btn_create.setDefault(True)
        btn_create.clicked.connect(self.validate_and_accept)
        btn_box.addWidget(btn_create)
        layout.addLayout(btn_box)

    def validate_and_accept(self):
        clean_name = sanitize_filename(self.name_edit.text().strip())
        if not clean_name:
            self.error_label.setText("Fehler: Bitte geben Sie einen Namen ein.")
            return
        if clean_name in self.existing_templates:
            self.error_label.setText(f"Fehler: Eine Vorlage namens '{clean_name}' existiert bereits.")
            return
        self.accept()

    def get_data(self):
        return sanitize_filename(self.name_edit.text().strip()), self.base_combo.currentData()


class SettingsFrame(QWidget):
    def __init__(self, parent, config_manager, app_instance):
        super().__init__(parent)
        self.config_manager = config_manager
        self.app = app_instance
        self.controller = getattr(app_instance, "controller", None)

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(30, 25, 30, 25)
        self.main_layout.setSpacing(15)

        title = QLabel("Einstellungen")
        title.setFont(ui_font(24, bold=True))
        self.main_layout.addWidget(title)

        self.tab_widget = QTabWidget()
        self.main_layout.addWidget(self.tab_widget)

        self.tab_general = QWidget()
        self._build_general_tab()
        self.tab_widget.addTab(self.tab_general, "Allgemein & Lokale KI")

        self.tab_templates = QWidget()
        self._build_templates_tab()
        self.tab_widget.addTab(self.tab_templates, "Globale Kontenpläne")

        self.tab_data = QWidget()
        self._build_data_tab()
        self.tab_widget.addTab(self.tab_data, "Regeln & Fahrzeuge")

    # -------------------------------------------------------------
    # TAB 1: ALLGEMEIN & LOKALE KI (OLLAMA)
    # -------------------------------------------------------------
    def _build_general_tab(self):
        layout = QVBoxLayout(self.tab_general)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(15)

        # Erscheinungsbild & Sprache
        general_frame = QFrame()
        general_frame.setObjectName("SettingsFrame")
        form_gen = QFormLayout(general_frame)
        form_gen.setContentsMargins(20, 18, 20, 18)
        form_gen.setSpacing(14)

        self.settings_mode_switch = QCheckBox(translator.get(self.app.lang, "switch_dark"))
        self.settings_mode_switch.setChecked(self.config_manager.get("appearance_mode", "Light") == "Dark")
        self.settings_mode_switch.toggled.connect(self.toggle_appearance_mode)
        form_gen.addRow(QLabel("<b>Erscheinungsbild:</b>"), self.settings_mode_switch)

        self.settings_lang = QComboBox()
        self.settings_lang.addItems(["DE", "IT"])
        self.settings_lang.setCurrentText(self.config_manager.get("language", "DE"))
        self.settings_lang.currentTextChanged.connect(self.app.change_language)
        form_gen.addRow(QLabel("<b>Sprache:</b>"), self.settings_lang)

        data_dir_row = QHBoxLayout()
        self.data_dir_edit = QLineEdit(str(self.config_manager.get("data_dir", "") or ""))
        self.data_dir_edit.setPlaceholderText("Leer = Projektverzeichnis (Hot-Reload beim Speichern)")
        data_dir_row.addWidget(self.data_dir_edit, stretch=1)
        btn_browse_data = QPushButton("Ordner...")
        btn_browse_data.clicked.connect(self.browse_data_dir)
        data_dir_row.addWidget(btn_browse_data)
        form_gen.addRow(QLabel("<b>Datenverzeichnis:</b>"), data_dir_row)

        self.skip_duplicates_check = QCheckBox(
            translator.get(self.app.lang, "chk_skip_duplicates", default="Dubletten automatisch überspringen")
        )
        self.skip_duplicates_check.setChecked(bool(self.config_manager.get("skip_duplicate_invoices", False)))
        form_gen.addRow(QLabel("<b>Dublettenschutz:</b>"), self.skip_duplicates_check)

        self.bpoint_export_check = QCheckBox(
            translator.get(self.app.lang, "chk_bpoint_export", default="Automatischer B.Point-CSV-Export")
        )
        self.bpoint_export_check.setChecked(bool(self.config_manager.get("bpoint_export_enabled", True)))
        form_gen.addRow(QLabel("<b>B.Point-Export:</b>"), self.bpoint_export_check)

        layout.addWidget(general_frame)

        # Lokale KI (Ollama)
        ai_frame = QFrame()
        ai_frame.setObjectName("SettingsFrame")
        form_ai = QFormLayout(ai_frame)
        form_ai.setContentsMargins(20, 18, 20, 18)
        form_ai.setSpacing(14)

        lbl_ai_head = QLabel("<b>Lokale KI (Ollama) – kein API-Key erforderlich</b>")
        lbl_ai_head.setFont(ui_font(11))
        form_ai.addRow(lbl_ai_head)

        url_box = QVBoxLayout()
        url_row = QHBoxLayout()
        self.ollama_url_edit = QLineEdit(str(self.config_manager.get("ollama_base_url", "http://127.0.0.1:11434")))
        self.ollama_url_edit.setMinimumWidth(280)
        self.ollama_url_edit.textChanged.connect(self._update_privacy_label)
        url_row.addWidget(self.ollama_url_edit, stretch=1)

        self.btn_test_ollama = QPushButton(translator.get(self.app.lang, "ollama_test_btn"))
        self.btn_test_ollama.clicked.connect(self.test_ollama_connection)
        url_row.addWidget(self.btn_test_ollama)
        url_box.addLayout(url_row)

        self.lbl_privacy_status = QLabel("")
        self.lbl_privacy_status.setStyleSheet("font-size: 9.5pt;")
        url_box.addWidget(self.lbl_privacy_status)
        form_ai.addRow(QLabel("<b>Ollama Server-URL:</b>"), url_box)
        self._update_privacy_label(self.ollama_url_edit.text())

        self.model_stage1_combo = QComboBox()
        self.model_stage1_combo.setEditable(True)
        self.model_stage1_combo.addItems(RECOMMENDED_MODELS)
        cur_m1 = str(self.config_manager.get("ollama_model_stage1", "gemma4:26b"))
        if cur_m1 and self.model_stage1_combo.findText(cur_m1) < 0:
            self.model_stage1_combo.addItem(cur_m1)
        self.model_stage1_combo.setCurrentText(cur_m1)
        form_ai.addRow(QLabel("<b>Hauptmodell (Stufe 1):</b>"), self.model_stage1_combo)

        self.model_stage2_combo = QComboBox()
        self.model_stage2_combo.setEditable(True)
        self.model_stage2_combo.addItem("")
        self.model_stage2_combo.addItems(RECOMMENDED_MODELS)
        cur_m2 = str(self.config_manager.get("ollama_model_stage2", "") or "")
        if cur_m2 and self.model_stage2_combo.findText(cur_m2) < 0:
            self.model_stage2_combo.addItem(cur_m2)
        self.model_stage2_combo.setCurrentText(cur_m2)
        self.model_stage2_combo.setToolTip("Leer lassen für 1-Stufen-Modus (empfohlen bei gemma4:26b).")
        form_ai.addRow(QLabel("<b>Experten-Modell (Stufe 2, opt.):</b>"), self.model_stage2_combo)

        self.ollama_think_check = QCheckBox("Thinking-Modus aktivieren (für Laptops deaktiviert lassen -> schneller)")
        self.ollama_think_check.setChecked(bool(self.config_manager.get("ollama_think", False)))
        form_ai.addRow(QLabel("<b>Reasoning / Thinking:</b>"), self.ollama_think_check)

        params_row = QHBoxLayout()
        self.batch_size_spin = QSpinBox()
        self.batch_size_spin.setRange(1, 30)
        self.batch_size_spin.setValue(int(self.config_manager.get("ollama_batch_size", 8)))
        self.batch_size_spin.setFixedWidth(70)
        params_row.addWidget(QLabel("Batch-Größe:"))
        params_row.addWidget(self.batch_size_spin)
        params_row.addSpacing(20)

        self.confidence_spin = QSpinBox()
        self.confidence_spin.setRange(1, 10)
        self.confidence_spin.setValue(int(self.config_manager.get("confidence_threshold", 8)))
        self.confidence_spin.setFixedWidth(70)
        params_row.addWidget(QLabel("Mindest-Konfidenz (Stufe 2):"))
        params_row.addWidget(self.confidence_spin)
        params_row.addStretch()
        form_ai.addRow(QLabel("<b>Feinabstimmung:</b>"), params_row)

        self.lbl_ollama_status = QLabel("")
        self.lbl_ollama_status.setWordWrap(True)
        form_ai.addRow("", self.lbl_ollama_status)

        layout.addWidget(ai_frame)

        btn_save = QPushButton("Speichern")
        btn_save.setFixedWidth(160)
        btn_save.setObjectName("PrimaryBtn")
        btn_save.clicked.connect(self.save_settings)
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        btn_layout.addWidget(btn_save)
        layout.addLayout(btn_layout)
        layout.addStretch()

    def _update_privacy_label(self, url_text: str):
        if is_local_url(url_text):
            self.lbl_privacy_status.setText(f"🟢 {translator.get(self.app.lang, 'ollama_local_ok')}")
            self.lbl_privacy_status.setStyleSheet("color: #16a34a; font-size: 9.5pt;")
        else:
            self.lbl_privacy_status.setText(f"🟡 {translator.get(self.app.lang, 'ollama_remote_warn')}")
            self.lbl_privacy_status.setStyleSheet("color: #d97706; font-size: 9.5pt;")

    def browse_data_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "Lokales Datenverzeichnis wählen", self.data_dir_edit.text().strip())
        if folder:
            self.data_dir_edit.setText(folder)

    def test_ollama_connection(self):
        provider = OllamaProvider(
            base_url=self.ollama_url_edit.text().strip(),
            model=self.model_stage1_combo.currentText().strip() or "gemma4:26b",
        )
        ok, msg = provider.check_health(required_model=self.model_stage1_combo.currentText().strip())
        try:
            models = provider.list_models()
        except Exception:
            models = []

        if models:
            cur1 = self.model_stage1_combo.currentText().strip()
            cur2 = self.model_stage2_combo.currentText().strip()
            self.model_stage1_combo.blockSignals(True)
            self.model_stage2_combo.blockSignals(True)
            self.model_stage1_combo.clear()
            self.model_stage1_combo.addItems(models)
            self.model_stage1_combo.setCurrentText(cur1 if cur1 else models[0])
            self.model_stage2_combo.clear()
            self.model_stage2_combo.addItem("")
            self.model_stage2_combo.addItems(models)
            self.model_stage2_combo.setCurrentText(cur2)
            self.model_stage1_combo.blockSignals(False)
            self.model_stage2_combo.blockSignals(False)

        if ok:
            self.lbl_ollama_status.setText(f"✅ {msg}")
            self.lbl_ollama_status.setStyleSheet("color: #16a34a; font-weight: bold;")
        else:
            self.lbl_ollama_status.setText(f"⚠️ {msg}")
            self.lbl_ollama_status.setStyleSheet("color: #d97706; font-weight: bold;")

    # -------------------------------------------------------------
    # TAB 2: GLOBALE KONTENPLAN-VORLAGEN
    # -------------------------------------------------------------
    def _build_templates_tab(self):
        layout = QVBoxLayout(self.tab_templates)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(15)

        lbl_header = QLabel("Globale Kontenplan-Vorlagen verwalten")
        lbl_header.setFont(ui_font(13, bold=True))
        layout.addWidget(lbl_header)

        lbl_desc = QLabel(
            "Diese Vorlagen stehen beim Erstellen eines neuen Kunden zur Auswahl bereit.\n"
            "Bearbeiten Sie hier die Standardkonten für Eingangsrechnungen (ER) und Ausgangsrechnungen (AR)."
        )
        lbl_desc.setStyleSheet("color: #64748b; font-size: 10pt;")
        layout.addWidget(lbl_desc)

        toolbar_frame = QFrame()
        toolbar_frame.setObjectName("SettingsFrame")
        tb_layout = QHBoxLayout(toolbar_frame)
        tb_layout.setContentsMargins(12, 10, 12, 10)
        tb_layout.setSpacing(10)

        tb_layout.addWidget(QLabel("<b>Aktive Vorlage:</b>"))
        self.template_combo = QComboBox()
        self.template_combo.setMinimumWidth(220)
        self.template_combo.currentIndexChanged.connect(self.refresh_preview)
        tb_layout.addWidget(self.template_combo)
        tb_layout.addSpacing(10)

        for text, slot in (
            ("➕ Neu", self.add_new_template),
            ("📋 Duplizieren", self.duplicate_template),
            ("✏️ Umbenennen", self.rename_template),
            ("🗑️ Löschen", self.delete_template),
        ):
            btn = QPushButton(text)
            btn.clicked.connect(slot)
            tb_layout.addWidget(btn)
        tb_layout.addStretch()
        layout.addWidget(toolbar_frame)

        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(15)
        self.card_er, self.lbl_count_er, self.table_er, self.btn_edit_er = self._create_plan_card(
            "Eingangsrechnungen (ER)", "ER", "#2e9e63"
        )
        self.card_ar, self.lbl_count_ar, self.table_ar, self.btn_edit_ar = self._create_plan_card(
            "Ausgangsrechnungen (AR)", "AR", "#3a7ebf"
        )
        cards_layout.addWidget(self.card_er, 1)
        cards_layout.addWidget(self.card_ar, 1)
        layout.addLayout(cards_layout, 1)

        self.refresh_templates()

    def _create_plan_card(self, title, typ, accent_color):
        card = QFrame()
        card.setObjectName("SettingsFrame")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(15, 15, 15, 15)
        card_layout.setSpacing(10)

        head = QHBoxLayout()
        head.addWidget(QLabel(f"<b>{title}</b>"))
        head.addStretch()
        lbl_count = QLabel("0 Konten")
        lbl_count.setStyleSheet(f"color: {accent_color}; font-weight: bold; font-size: 9.5pt;")
        head.addWidget(lbl_count)
        card_layout.addLayout(head)

        table = QTableWidget()
        table.setColumnCount(2)
        table.setHorizontalHeaderLabels(["Konto", "Bezeichnung"])
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setVisible(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(0, 120)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        card_layout.addWidget(table, 1)

        btn_edit = QPushButton(f"✏️ {typ}-Kontenplan bearbeiten")
        btn_edit.setMinimumHeight(34)
        btn_edit.clicked.connect(lambda: self.open_kontenplan_editor(typ))
        table.doubleClicked.connect(lambda: self.open_kontenplan_editor(typ))
        card_layout.addWidget(btn_edit)
        return card, lbl_count, table, btn_edit

    # -------------------------------------------------------------
    # TAB 3: REGELN & FAHRZEUGE (EXCEL IMPORT / EXPORT -> SQLITE)
    # -------------------------------------------------------------
    def _build_data_tab(self):
        layout = QVBoxLayout(self.tab_data)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(15)

        card = QFrame()
        card.setObjectName("SettingsFrame")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 20, 20, 20)
        card_layout.setSpacing(14)

        lbl_info = QLabel(
            "Regeln (inkl. Natura-Codes wie N6.7) und Fahrzeuge werden zentral in SQLite gespeichert.\n"
            "Excel dient nur noch zum komfortablen Import und Export."
        )
        lbl_info.setStyleSheet("color: #64748b;")
        card_layout.addWidget(lbl_info)

        self.lbl_db_counts = QLabel("")
        self.lbl_db_counts.setFont(ui_font(10, bold=True))
        card_layout.addWidget(self.lbl_db_counts)

        row_rules = QHBoxLayout()
        btn_imp_global = QPushButton("📥 Globale Regeln importieren (Excel)")
        btn_imp_global.clicked.connect(self.import_global_rules)
        row_rules.addWidget(btn_imp_global)
        btn_exp_global = QPushButton("📤 Globale Regeln exportieren (Excel)")
        btn_exp_global.clicked.connect(self.export_global_rules)
        row_rules.addWidget(btn_exp_global)
        row_rules.addStretch()
        card_layout.addLayout(row_rules)

        row_targa = QHBoxLayout()
        btn_imp_targa = QPushButton("📥 Fahrzeugliste importieren (Excel)")
        btn_imp_targa.clicked.connect(self.import_vehicles)
        row_targa.addWidget(btn_imp_targa)
        btn_exp_targa = QPushButton("📤 Fahrzeugliste exportieren (Excel)")
        btn_exp_targa.clicked.connect(self.export_vehicles)
        row_targa.addWidget(btn_exp_targa)
        row_targa.addStretch()
        card_layout.addLayout(row_targa)

        self.btn_open_rules_editor = QPushButton("Regeln, Fahrzeuge & B.Point direkt bearbeiten...")
        self.btn_open_rules_editor.setObjectName("PrimaryBtn")
        self.btn_open_rules_editor.clicked.connect(
            lambda: self.app.show_rules_vehicles() if hasattr(self.app, "show_rules_vehicles") else None
        )
        card_layout.addWidget(self.btn_open_rules_editor)

        layout.addWidget(card)
        layout.addStretch()
        self.refresh_db_counts()

    def refresh_db_counts(self):
        if not self.controller or not hasattr(self, "lbl_db_counts"):
            return
        g_rules = self.controller.db.count_rules(None)
        all_rules = self.controller.db.count_rules(include_all=True)
        vehicles = self.controller.db.count_vehicles()
        self.lbl_db_counts.setText(
            f"Aktuell in SQLite: {g_rules} globale Regeln ({all_rules} gesamt) · {vehicles} Fahrzeuge"
        )

    def import_global_rules(self):
        if not self.controller:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Globale Regeln (Excel) importieren", "", "Excel (*.xlsx *.xls)")
        if not path:
            return
        count = import_excel_rules_to_db(self.controller.db, path, client_name=None)
        self.controller.db.log_audit("rules_imported", f"{count} globale Regeln aus {os.path.basename(path)}")
        self.refresh_db_counts()
        QMessageBox.information(self, "Import erfolgreich", f"{count} globale Regeln wurden in SQLite übernommen.")

    def export_global_rules(self):
        if not self.controller:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Globale Regeln exportieren", "Globale_KontenRegeln.xlsx", "Excel (*.xlsx)"
        )
        if not path:
            return
        count = export_rules_to_excel(self.controller.db, path, client_name=None)
        QMessageBox.information(self, "Export erfolgreich", f"{count} globale Regeln exportiert nach:\n{path}")

    def import_vehicles(self):
        if not self.controller:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Fahrzeugliste (Excel) importieren", "", "Excel (*.xlsx *.xls)")
        if not path:
            return
        count = import_targa_excel_to_db(self.controller.db, path)
        self.controller.db.log_audit("vehicles_imported", f"{count} Fahrzeuge aus {os.path.basename(path)}")
        self.refresh_db_counts()
        QMessageBox.information(self, "Import erfolgreich", f"{count} Fahrzeuge wurden in SQLite übernommen.")

    def export_vehicles(self):
        if not self.controller:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Fahrzeugliste exportieren", "TargaListe.xlsx", "Excel (*.xlsx)")
        if not path:
            return
        count = export_targa_db_to_excel(self.controller.db, path)
        QMessageBox.information(self, "Export erfolgreich", f"{count} Fahrzeuge exportiert nach:\n{path}")

    # -------------------------------------------------------------
    # TEMPLATE HELPERS
    # -------------------------------------------------------------
    def refresh_templates(self, select_template_name=None):
        if not self.controller:
            return
        current = select_template_name or self.template_combo.currentText()
        templates = self.controller.get_available_templates()
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        self.template_combo.addItems(templates)
        if current in templates:
            self.template_combo.setCurrentText(current)
        elif templates:
            self.template_combo.setCurrentIndex(0)
        self.template_combo.blockSignals(False)
        self.refresh_preview()
        self.refresh_db_counts()

    def refresh_preview(self):
        if not self.controller:
            return
        template_name = self.template_combo.currentText()
        if not template_name:
            self.table_er.setRowCount(0)
            self.table_ar.setRowCount(0)
            return
        self._populate_preview_table(self.controller.get_template_path(template_name, "ER"), self.table_er, self.lbl_count_er)
        self._populate_preview_table(self.controller.get_template_path(template_name, "AR"), self.table_ar, self.lbl_count_ar)

    def _populate_preview_table(self, file_path, table_widget, label_count):
        entries = []
        if os.path.exists(file_path):
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    entries = parse_kontenplan(f.read())
            except Exception as e:
                logger.error("Fehler beim Laden von %s: %s", file_path, e)
        label_count.setText(f"{len(entries)} Konto hinterlegt" if len(entries) == 1 else f"{len(entries)} Konten hinterlegt")
        table_widget.setRowCount(len(entries))
        for row, item in enumerate(entries):
            k_item = QTableWidgetItem(item.get("konto", ""))
            k_item.setFont(ui_font(bold=True))
            n_item = QTableWidgetItem(item.get("name", ""))
            desc = item.get("beschreibung", "").strip()
            if desc:
                n_item.setToolTip(desc)
            table_widget.setItem(row, 0, k_item)
            table_widget.setItem(row, 1, n_item)

    def open_kontenplan_editor(self, typ):
        template_name = self.template_combo.currentText()
        if not template_name or not self.controller:
            return
        editor = KontenplanEditorDialog(
            parent=self,
            file_path=self.controller.get_template_path(template_name, typ),
            client_name=f"Vorlage '{template_name}'",
            typ=typ,
        )
        editor.exec()
        self.refresh_preview()

    def add_new_template(self):
        if not self.controller:
            return
        dlg = NewTemplateDialog(parent=self, existing_templates=self.controller.get_available_templates())
        if dlg.exec() == QDialog.DialogCode.Accepted:
            clean_name, base_template = dlg.get_data()
            success, res = self.controller.create_template(clean_name, base_template=base_template)
            if success:
                self.refresh_templates(select_template_name=clean_name)
                QMessageBox.information(self, "Vorlage erstellt", f"Vorlage '{clean_name}' wurde angelegt.")
            else:
                QMessageBox.warning(self, "Fehler", str(res))

    def duplicate_template(self):
        if not self.controller:
            return
        cur = self.template_combo.currentText()
        if not cur:
            return
        new_name, ok = QInputDialog.getText(self, "Vorlage duplizieren", f"Name für Kopie von '{cur}':", text=f"{cur}_Kopie")
        if ok and new_name.strip():
            success, res = self.controller.duplicate_template(cur, new_name.strip())
            if success:
                self.refresh_templates(select_template_name=res)
            else:
                QMessageBox.warning(self, "Fehler", str(res))

    def rename_template(self):
        if not self.controller:
            return
        cur = self.template_combo.currentText()
        if not cur:
            return
        new_name, ok = QInputDialog.getText(self, "Vorlage umbenennen", f"Neuer Name für '{cur}':", text=cur)
        if ok and new_name.strip() and new_name.strip() != cur:
            success, res = self.controller.rename_template(cur, new_name.strip())
            if success:
                self.refresh_templates(select_template_name=res)
            else:
                QMessageBox.warning(self, "Fehler", str(res))

    def delete_template(self):
        if not self.controller:
            return
        cur = self.template_combo.currentText()
        if not cur:
            return
        reply = QMessageBox.question(
            self,
            "Vorlage löschen",
            f"Vorlage '{cur}' wirklich unwiderruflich löschen?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            success, res = self.controller.delete_template(cur)
            if success:
                self.refresh_templates()
            else:
                QMessageBox.warning(self, "Fehler", str(res))

    # -------------------------------------------------------------
    # ALLGEMEINE AKTIONEN
    # -------------------------------------------------------------
    def toggle_appearance_mode(self, checked):
        new_mode = "Dark" if checked else "Light"
        self.config_manager.set("appearance_mode", new_mode)
        apply_theme(QApplication.instance(), new_mode)

    def update_ui_text(self, lang):
        self.settings_mode_switch.setText(translator.get(lang, "switch_dark"))
        self.btn_test_ollama.setText(translator.get(lang, "ollama_test_btn"))
        self.skip_duplicates_check.setText(
            translator.get(lang, "chk_skip_duplicates", default="Dubletten automatisch überspringen")
        )
        self.bpoint_export_check.setText(
            translator.get(lang, "chk_bpoint_export", default="Automatischer B.Point-CSV-Export")
        )
        self._update_privacy_label(self.ollama_url_edit.text())

    def save_settings(self):
        old_data_dir = str(self.config_manager.get("data_dir", "") or "").strip()
        new_data_dir = self.data_dir_edit.text().strip()

        cfg = dict(self.config_manager.config)
        cfg["ollama_base_url"] = self.ollama_url_edit.text().strip() or "http://127.0.0.1:11434"
        cfg["ollama_model_stage1"] = self.model_stage1_combo.currentText().strip() or "gemma4:26b"
        cfg["ollama_model_stage2"] = self.model_stage2_combo.currentText().strip()
        cfg["ollama_think"] = bool(self.ollama_think_check.isChecked())
        cfg["ollama_batch_size"] = int(self.batch_size_spin.value())
        cfg["confidence_threshold"] = int(self.confidence_spin.value())
        cfg["data_dir"] = new_data_dir
        cfg["skip_duplicate_invoices"] = bool(self.skip_duplicates_check.isChecked())
        cfg["bpoint_export_enabled"] = bool(self.bpoint_export_check.isChecked())
        self.config_manager.save(cfg)

        if old_data_dir != new_data_dir and self.controller and hasattr(self.controller, "switch_data_dir"):
            self.controller.switch_data_dir(new_data_dir)
            if hasattr(self.app, "refresh_clients"):
                self.app.refresh_clients()
            if hasattr(self.app, "dashboard_frame"):
                self.app.dashboard_frame.refresh()
            if hasattr(self.app, "rules_vehicles_frame"):
                self.app.rules_vehicles_frame.refresh_all()
            self.refresh_templates()
            self.refresh_db_counts()
            QMessageBox.information(
                self,
                "Erfolg",
                "Einstellungen gespeichert und Datenverzeichnis live neu geladen!",
            )
            return

        QMessageBox.information(self, "Erfolg", "Einstellungen gespeichert!")
