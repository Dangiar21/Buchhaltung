import logging
import os

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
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
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
import qtawesome as qta

from src.core.llm_provider import (
    PROVIDER_PRESETS,
    build_llm_provider_from_config,
    is_local_url,
)
from src.core.privacy import build_sample_cloud_payload_preview
from src.core.secret_store import (
    PROVIDER_ENV_VARS,
    delete_api_key,
    get_api_key_with_source,
    is_keyring_available,
    set_api_key,
)
from src.core.text_utils import sanitize_filename
from src.ui.kontenplan_editor import KontenplanEditorDialog, parse_kontenplan
from src.ui.theme import ui_font

logger = logging.getLogger(__name__)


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
        self.error_label.setStyleSheet("color: #dc2626; font-weight: bold;")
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
            self.error_label.setText("Fehler: Bitte einen Namen eingeben.")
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
        self._known_models: dict[str, list[str]] = {
            pid: list(meta.get("models") or []) for pid, meta in PROVIDER_PRESETS.items()
        }

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(30, 24, 30, 24)
        self.main_layout.setSpacing(14)

        title = QLabel("Einstellungen")
        title.setFont(ui_font(22, bold=True))
        self.main_layout.addWidget(title)

        self.tab_widget = QTabWidget()
        self.main_layout.addWidget(self.tab_widget, 1)

        self.tab_general = QWidget()
        self._build_general_tab()
        self.tab_widget.addTab(self.tab_general, "Allgemein")

        self.tab_ai = QWidget()
        self._build_ai_tab()
        self.tab_widget.addTab(self.tab_ai, "KI & Datenschutz")

        self.tab_bpoint = QWidget()
        self._build_bpoint_tab()
        self.tab_widget.addTab(self.tab_bpoint, "B.Point")

        self.tab_templates = QWidget()
        self._build_templates_tab()
        self.tab_widget.addTab(self.tab_templates, "Globale Kontenpläne")

        self.refresh_db_counts()

    # -------------------------------------------------------------
    # TAB 1: ALLGEMEIN
    # -------------------------------------------------------------
    def _build_general_tab(self):
        layout = QVBoxLayout(self.tab_general)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)

        system_card = QFrame()
        system_card.setObjectName("SectionCard")
        sys_outer = QVBoxLayout(system_card)
        sys_outer.setContentsMargins(20, 18, 20, 18)
        sys_outer.setSpacing(12)

        lbl_sys = QLabel("System & Verarbeitung")
        lbl_sys.setFont(ui_font(12, bold=True))
        sys_outer.addWidget(lbl_sys)

        form_gen = QFormLayout()
        form_gen.setSpacing(14)

        data_dir_row = QHBoxLayout()
        self.data_dir_edit = QLineEdit(str(self.config_manager.get("data_dir", "") or ""))
        self.data_dir_edit.setPlaceholderText("Leer = Projektverzeichnis (wird beim Speichern live neu geladen)")
        data_dir_row.addWidget(self.data_dir_edit, stretch=1)
        btn_browse_data = QPushButton(" Ordner...")
        btn_browse_data.setIcon(qta.icon("fa5s.folder-open", color="#475569"))
        btn_browse_data.clicked.connect(self.browse_data_dir)
        data_dir_row.addWidget(btn_browse_data)
        form_gen.addRow(QLabel("<b>Datenverzeichnis:</b>"), data_dir_row)

        self.skip_duplicates_check = QCheckBox("Bereits verarbeitete Rechnungen automatisch überspringen")
        self.skip_duplicates_check.setChecked(bool(self.config_manager.get("skip_duplicate_invoices", False)))
        form_gen.addRow(QLabel("<b>Dublettenschutz:</b>"), self.skip_duplicates_check)

        sys_outer.addLayout(form_gen)
        layout.addWidget(system_card)

        # Kurzinfo + Direktlink zur zentralen Verwaltung (ersetzt den redundanten alten Tab 3)
        rules_card = QFrame()
        rules_card.setObjectName("SectionCard")
        rules_layout = QVBoxLayout(rules_card)
        rules_layout.setContentsMargins(20, 18, 20, 18)
        rules_layout.setSpacing(10)

        lbl_rules_head = QLabel("Regeln")
        lbl_rules_head.setFont(ui_font(12, bold=True))
        rules_layout.addWidget(lbl_rules_head)

        lbl_rules_desc = QLabel(
            "Kontenregeln (inkl. sicherem Excel-Import mit Hinzufügen/Ersetzen), Fahrzeuge (Targa) "
            "und B.Point MwSt-Codes werden zentral in der Ansicht 'Regeln' verwaltet."
        )
        lbl_rules_desc.setWordWrap(True)
        lbl_rules_desc.setStyleSheet("color: #64748b;")
        rules_layout.addWidget(lbl_rules_desc)

        self.lbl_db_counts = QLabel("")
        self.lbl_db_counts.setFont(ui_font(10, bold=True))
        rules_layout.addWidget(self.lbl_db_counts)

        rules_btn_row = QHBoxLayout()
        self.btn_open_rules_editor = QPushButton(" Regeln öffnen")
        self.btn_open_rules_editor.setIcon(qta.icon("fa5s.sliders-h", color="#ffffff"))
        self.btn_open_rules_editor.setObjectName("PrimaryBtn")
        self.btn_open_rules_editor.clicked.connect(
            lambda: self.app.show_rules_vehicles() if hasattr(self.app, "show_rules_vehicles") else None
        )
        rules_btn_row.addWidget(self.btn_open_rules_editor)
        rules_btn_row.addStretch()
        rules_layout.addLayout(rules_btn_row)

        layout.addWidget(rules_card)

        btn_save_row = QHBoxLayout()
        btn_save_row.addStretch()
        btn_save_gen = QPushButton(" Speichern")
        btn_save_gen.setIcon(qta.icon("fa5s.save", color="#ffffff"))
        btn_save_gen.setFixedWidth(160)
        btn_save_gen.setObjectName("PrimaryBtn")
        btn_save_gen.clicked.connect(self.save_settings)
        btn_save_row.addWidget(btn_save_gen)
        layout.addLayout(btn_save_row)
        layout.addStretch()

    # -------------------------------------------------------------
    # TAB 2: KI & DATENSCHUTZ
    # -------------------------------------------------------------
    def _build_ai_tab(self):
        outer_layout = QVBoxLayout(self.tab_ai)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll_content = QWidget()
        layout = QVBoxLayout(scroll_content)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        self._active_provider_drafts = {
            "ollama_m1": str(self.config_manager.get("ollama_model_stage1", "gemma4:26b") or "gemma4:26b"),
            "ollama_m2": str(self.config_manager.get("ollama_model_stage2", "") or ""),
            "ollama_batch": int(self.config_manager.get("ollama_batch_size", 20)),
            "api_m1": str(self.config_manager.get("api_model_stage1", "") or ""),
            "api_m2": str(self.config_manager.get("api_model_stage2", "") or ""),
            "api_batch": int(self.config_manager.get("api_batch_size", 25)),
            "api_url": str(self.config_manager.get("api_base_url", "") or ""),
        }
        self._current_provider_id = str(self.config_manager.get("ai_provider", "ollama") or "ollama").strip().lower()
        if self._current_provider_id not in PROVIDER_PRESETS:
            self._current_provider_id = "ollama"

        # --- Gruppe 1: Provider & Verbindung ---
        conn_card = QFrame()
        conn_card.setObjectName("SectionCard")
        conn_outer = QVBoxLayout(conn_card)
        conn_outer.setContentsMargins(20, 16, 20, 16)
        conn_outer.setSpacing(10)

        lbl_conn = QLabel("Provider & Verbindung")
        lbl_conn.setFont(ui_font(12, bold=True))
        conn_outer.addWidget(lbl_conn)

        form_conn = QFormLayout()
        form_conn.setSpacing(12)

        self.provider_combo = QComboBox()
        for pid, meta in PROVIDER_PRESETS.items():
            self.provider_combo.addItem(meta["label"], pid)
        p_idx = self.provider_combo.findData(self._current_provider_id)
        if p_idx >= 0:
            self.provider_combo.setCurrentIndex(p_idx)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        form_conn.addRow(QLabel("<b>KI-Provider:</b>"), self.provider_combo)

        # Ollama Server-URL
        self.ollama_url_widget = QWidget()
        url_box = QVBoxLayout(self.ollama_url_widget)
        url_box.setContentsMargins(0, 0, 0, 0)
        url_box.setSpacing(4)
        self.ollama_url_edit = QLineEdit(str(self.config_manager.get("ollama_base_url", "http://127.0.0.1:11434")))
        self.ollama_url_edit.setMinimumWidth(280)
        self.ollama_url_edit.textChanged.connect(self._update_privacy_label)
        url_box.addWidget(self.ollama_url_edit)
        self.lbl_privacy_status = QLabel("")
        self.lbl_privacy_status.setStyleSheet("font-size: 9pt;")
        url_box.addWidget(self.lbl_privacy_status)
        self.lbl_ollama_url_row = QLabel("<b>Ollama Server-URL:</b>")
        form_conn.addRow(self.lbl_ollama_url_row, self.ollama_url_widget)

        # Cloud API Base-URL als dezentes Info-Label statt read-only QLineEdit
        self.lbl_api_base_url = QLabel("")
        self.lbl_api_base_url.setStyleSheet("color: #64748b; font-size: 9.5pt;")
        self.lbl_api_base_url.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_api_url_row = QLabel("<b>API-Endpunkt:</b>")
        form_conn.addRow(self.lbl_api_url_row, self.lbl_api_base_url)

        # Cloud API Key (Windows Credential Manager / Env-Var – niemals config.json!)
        self.api_key_widget = QWidget()
        key_box = QVBoxLayout(self.api_key_widget)
        key_box.setContentsMargins(0, 0, 0, 0)
        key_box.setSpacing(4)
        key_row = QHBoxLayout()
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("Neuen API-Key eingeben (wird im System-Keyring gespeichert)...")
        key_row.addWidget(self.api_key_edit, stretch=1)
        self.btn_delete_api_key = QPushButton(" Key löschen")
        self.btn_delete_api_key.setIcon(qta.icon("fa5s.trash-alt", color="#475569"))
        self.btn_delete_api_key.clicked.connect(self._delete_current_api_key)
        key_row.addWidget(self.btn_delete_api_key)
        key_box.addLayout(key_row)
        self.lbl_api_key_status = QLabel("")
        self.lbl_api_key_status.setStyleSheet("font-size: 9pt;")
        key_box.addWidget(self.lbl_api_key_status)
        self.lbl_api_key_row = QLabel("<b>API-Key (sicher):</b>")
        form_conn.addRow(self.lbl_api_key_row, self.api_key_widget)

        # Verbindungstest
        test_row = QHBoxLayout()
        test_row.setContentsMargins(0, 0, 0, 0)
        test_row.setSpacing(10)
        self.btn_test_ollama = QPushButton(" Verbindung testen & Modelle laden")
        self.btn_test_ollama.setIcon(qta.icon("fa5s.plug", color="#475569"))
        self.btn_test_ollama.clicked.connect(self.test_ollama_connection)
        test_row.addWidget(self.btn_test_ollama)
        self.lbl_ollama_status = QLabel("")
        self.lbl_ollama_status.setWordWrap(True)
        test_row.addWidget(self.lbl_ollama_status, 1)
        self._test_row_widget = QWidget()
        self._test_row_widget.setLayout(test_row)
        form_conn.addRow(QLabel("<b>Verbindung:</b>"), self._test_row_widget)

        conn_outer.addLayout(form_conn)
        layout.addWidget(conn_card)

        # --- Gruppe 2: Modelle & Wasserfall ---
        model_card = QFrame()
        model_card.setObjectName("SectionCard")
        model_outer = QVBoxLayout(model_card)
        model_outer.setContentsMargins(20, 16, 20, 16)
        model_outer.setSpacing(10)

        lbl_models = QLabel("Modelle & Wasserfall")
        lbl_models.setFont(ui_font(12, bold=True))
        model_outer.addWidget(lbl_models)

        form_models = QFormLayout()
        form_models.setSpacing(12)

        self.model_stage1_combo = QComboBox()
        self.model_stage1_combo.setEditable(True)
        form_models.addRow(QLabel("<b>Hauptmodell (Stufe 1):</b>"), self.model_stage1_combo)

        self.model_stage2_combo = QComboBox()
        self.model_stage2_combo.setEditable(True)
        self.model_stage2_combo.setToolTip("Leer lassen für den schnellen 1-Stufen-Modus (empfohlen bei Ollama).")
        self.model_stage2_combo.currentTextChanged.connect(self._update_confidence_enabled)
        self.lbl_model_stage2_row = QLabel("<b>Experten-Modell (Stufe 2, opt.):</b>")
        form_models.addRow(self.lbl_model_stage2_row, self.model_stage2_combo)

        # Gemini Wasserfall-Optionen
        self.api_waterfall_check = QCheckBox(
            "Mehrstufiges Wasserfallmodell aktivieren (Konfidenz-Routing & Auto-Failover)"
        )
        self.api_waterfall_check.setChecked(bool(self.config_manager.get("api_waterfall_enabled", True)))
        self.api_waterfall_check.toggled.connect(self._update_confidence_enabled)
        self.lbl_api_wf_row = QLabel("<b>Wasserfallmodell:</b>")
        form_models.addRow(self.lbl_api_wf_row, self.api_waterfall_check)

        wf_default = self.config_manager.get(
            "api_stage2_waterfall",
            ["gemini-4-hydrogen", "gemini-helium", "gemini-3.8-flash", "gemini-3.6-flash"],
        )
        wf_text = ", ".join(wf_default) if isinstance(wf_default, list) else str(wf_default or "")
        self.wf_widget = QWidget()
        wf_box = QVBoxLayout(self.wf_widget)
        wf_box.setContentsMargins(0, 0, 0, 0)
        wf_box.setSpacing(4)
        self.api_stage2_waterfall_edit = QLineEdit(wf_text)
        self.api_stage2_waterfall_edit.setPlaceholderText(
            "gemini-4-hydrogen, gemini-helium, gemini-3.8-flash, gemini-3.6-flash"
        )
        self.api_stage2_waterfall_edit.setToolTip(
            "Reihenfolge für Stufe 2 (Komma-getrennt). Bei HTTP 429/Quota wird automatisch auf das nächste Modell gewechselt."
        )
        self.api_stage2_waterfall_edit.textChanged.connect(self._validate_waterfall_models)
        wf_box.addWidget(self.api_stage2_waterfall_edit)
        self.lbl_waterfall_validation = QLabel("")
        self.lbl_waterfall_validation.setStyleSheet("font-size: 9pt;")
        self.lbl_waterfall_validation.setWordWrap(True)
        wf_box.addWidget(self.lbl_waterfall_validation)
        self.lbl_api_wf_list_row = QLabel("<b>Stufe-2-Kette (Failover):</b>")
        form_models.addRow(self.lbl_api_wf_list_row, self.wf_widget)

        self.api_reasoning_check = QCheckBox(
            "Internen Gedankengang (1 Satz) in Stufe 1 für bessere Konfidenz nutzen (nicht gespeichert)"
        )
        self.api_reasoning_check.setChecked(bool(self.config_manager.get("api_include_reasoning", True)))
        self.lbl_api_reasoning_row = QLabel("<b>Konfidenz-Hilfe:</b>")
        form_models.addRow(self.lbl_api_reasoning_row, self.api_reasoning_check)

        # Ollama-spezifische Optionen
        self.ollama_think_check = QCheckBox("Thinking-Modus aktivieren (für Laptops deaktiviert lassen – schneller)")
        self.ollama_think_check.setChecked(bool(self.config_manager.get("ollama_think", False)))
        self.lbl_think_row = QLabel("<b>Reasoning / Thinking:</b>")
        form_models.addRow(self.lbl_think_row, self.ollama_think_check)

        self.ollama_fast_json_check = QCheckBox(
            "Schnellmodus (ohne Begründungstext & Enum-Bremse, ca. 5× schneller)"
        )
        self.ollama_fast_json_check.setChecked(bool(self.config_manager.get("ollama_fast_json", True)))
        self.lbl_fast_row = QLabel("<b>Ollama-Geschwindigkeit:</b>")
        form_models.addRow(self.lbl_fast_row, self.ollama_fast_json_check)

        # Feinabstimmung auf 2 luftigen Zeilen
        params_container = QWidget()
        params_vbox = QVBoxLayout(params_container)
        params_vbox.setContentsMargins(0, 0, 0, 0)
        params_vbox.setSpacing(8)

        row_p1 = QHBoxLayout()
        row_p1.setSpacing(10)
        row_p1.addWidget(QLabel("Batch-Größe (Stufe 1):"))
        self.batch_size_spin = QSpinBox()
        self.batch_size_spin.setRange(1, 50)
        self.batch_size_spin.setValue(int(self.config_manager.get("ollama_batch_size", 20)))
        self.batch_size_spin.setFixedWidth(74)
        row_p1.addWidget(self.batch_size_spin)
        row_p1.addSpacing(22)
        self.lbl_confidence = QLabel("Mindest-Konfidenz (Stufe 2):")
        row_p1.addWidget(self.lbl_confidence)
        self.confidence_spin = QSpinBox()
        self.confidence_spin.setRange(1, 10)
        self.confidence_spin.setValue(int(self.config_manager.get("confidence_threshold", 8)))
        self.confidence_spin.setFixedWidth(74)
        self.confidence_spin.setToolTip(
            "Positionen mit geringerer Konfidenz werden an Stufe 2 übergeben (nur aktiv mit Stufe-2-Modell/Wasserfall)."
        )
        row_p1.addWidget(self.confidence_spin)
        row_p1.addStretch()
        params_vbox.addLayout(row_p1)

        self.row_p2_widget = QWidget()
        row_p2 = QHBoxLayout(self.row_p2_widget)
        row_p2.setContentsMargins(0, 0, 0, 0)
        row_p2.setSpacing(10)
        self.lbl_api_delay = QLabel("Pause zwischen Requests (s):")
        row_p2.addWidget(self.lbl_api_delay)
        self.api_delay_spin = QDoubleSpinBox()
        self.api_delay_spin.setRange(0.0, 10.0)
        self.api_delay_spin.setSingleStep(0.1)
        self.api_delay_spin.setValue(float(self.config_manager.get("api_min_delay_sec", 1.2)))
        self.api_delay_spin.setFixedWidth(74)
        self.api_delay_spin.setToolTip("Mindestpause zwischen Gemini-API-Requests zur Einhaltung der Free-Tier-Limits.")
        row_p2.addWidget(self.api_delay_spin)
        row_p2.addSpacing(22)
        self.lbl_api_s2_batch = QLabel("Batch-Größe (Stufe 2):")
        row_p2.addWidget(self.lbl_api_s2_batch)
        self.api_stage2_batch_spin = QSpinBox()
        self.api_stage2_batch_spin.setRange(1, 50)
        self.api_stage2_batch_spin.setValue(int(self.config_manager.get("api_stage2_batch_size", 25)))
        self.api_stage2_batch_spin.setFixedWidth(74)
        self.api_stage2_batch_spin.setToolTip("Batch-Größe für Stufe 2 (25 spart die 20-RPD-Free-Tier-Limits).")
        row_p2.addWidget(self.api_stage2_batch_spin)
        row_p2.addStretch()
        params_vbox.addWidget(self.row_p2_widget)

        form_models.addRow(QLabel("<b>Feinabstimmung:</b>"), params_container)
        model_outer.addLayout(form_models)
        layout.addWidget(model_card)

        # --- Gruppe 3: Datenschutz (Cloud-API) ---
        self.cloud_privacy_widget = QFrame()
        self.cloud_privacy_widget.setObjectName("WarningBanner")
        cp_layout = QVBoxLayout(self.cloud_privacy_widget)
        cp_layout.setContentsMargins(18, 14, 18, 14)
        cp_layout.setSpacing(8)

        lbl_cp_head = QLabel("Datenschutz (Cloud-API)")
        lbl_cp_head.setFont(ui_font(11, bold=True))
        lbl_cp_head.setStyleSheet("color: #92400e; background: transparent; border: none;")
        cp_layout.addWidget(lbl_cp_head)

        self.lbl_api_privacy_warn = QLabel(
            "Bei Nutzung der Google Gemini API werden ausschließlich bereinigte Positionsdaten "
            "(Artikeltext, Menge, MwSt, Natura-Code, Fahrzeugtyp) sowie der Kontenplan übermittelt. "
            "Kundennamen, Steuernummern, P.IVA, IBAN, Rechnungsnummern und Lieferantennamen werden entfernt."
        )
        self.lbl_api_privacy_warn.setWordWrap(True)
        self.lbl_api_privacy_warn.setStyleSheet("color: #92400e; background: transparent; border: none; font-size: 9.5pt;")
        cp_layout.addWidget(self.lbl_api_privacy_warn)

        sup_row = QHBoxLayout()
        self.api_send_supplier_check = QCheckBox("Lieferantennamen bei ER mitsenden (optional)")
        self.api_send_supplier_check.setChecked(bool(self.config_manager.get("api_send_supplier_name", False)))
        self.api_send_supplier_check.setStyleSheet("color: #78350f; background: transparent; border: none;")
        sup_row.addWidget(self.api_send_supplier_check)
        sup_row.addStretch()
        self.btn_preview_payload = QPushButton(" Beispiel-Payload anzeigen")
        self.btn_preview_payload.setIcon(qta.icon("fa5s.eye", color="#475569"))
        self.btn_preview_payload.clicked.connect(self.show_payload_preview)
        sup_row.addWidget(self.btn_preview_payload)
        cp_layout.addLayout(sup_row)

        self.api_privacy_check = QCheckBox(
            "Ich habe den Datenschutz-Hinweis gelesen und bin mit der bereinigten Übermittlung einverstanden."
        )
        self.api_privacy_check.setChecked(bool(self.config_manager.get("api_privacy_confirmed", False)))
        self.api_privacy_check.setStyleSheet("color: #78350f; font-weight: bold; background: transparent; border: none;")
        cp_layout.addWidget(self.api_privacy_check)

        layout.addWidget(self.cloud_privacy_widget)

        btn_save_row = QHBoxLayout()
        btn_save_row.addStretch()
        btn_save = QPushButton(" Speichern")
        btn_save.setIcon(qta.icon("fa5s.save", color="#ffffff"))
        btn_save.setFixedWidth(160)
        btn_save.setObjectName("PrimaryBtn")
        btn_save.clicked.connect(self.save_settings)
        btn_save_row.addWidget(btn_save)
        layout.addLayout(btn_save_row)
        layout.addStretch()

        scroll.setWidget(scroll_content)
        outer_layout.addWidget(scroll)

        self._apply_provider_ui(self._current_provider_id, load_drafts=True)
        self._update_privacy_label(self.ollama_url_edit.text())

    def _selected_provider_id(self) -> str:
        return str(self.provider_combo.currentData() or "ollama").strip().lower()

    def _stash_current_provider_drafts(self, pid: str) -> None:
        if pid == "ollama":
            self._active_provider_drafts["ollama_m1"] = self.model_stage1_combo.currentText().strip()
            self._active_provider_drafts["ollama_m2"] = self.model_stage2_combo.currentText().strip()
            self._active_provider_drafts["ollama_batch"] = int(self.batch_size_spin.value())
        else:
            self._active_provider_drafts["api_m1"] = self.model_stage1_combo.currentText().strip()
            self._active_provider_drafts["api_m2"] = self.model_stage2_combo.currentText().strip()
            self._active_provider_drafts["api_batch"] = int(self.batch_size_spin.value())

    def _update_confidence_enabled(self) -> None:
        is_ollama = self._selected_provider_id() == "ollama"
        if is_ollama:
            enabled = bool(self.model_stage2_combo.currentText().strip())
        else:
            enabled = bool(self.api_waterfall_check.isChecked())
        self.confidence_spin.setEnabled(enabled)
        self.lbl_confidence.setEnabled(enabled)

    def _validate_waterfall_models(self) -> None:
        pid = self._selected_provider_id()
        if pid == "ollama":
            self.lbl_waterfall_validation.setText("")
            return
        entered = [m.strip() for m in self.api_stage2_waterfall_edit.text().split(",") if m.strip()]
        if not entered:
            self.lbl_waterfall_validation.setText("Keine Stufe-2-Modelle eingetragen – nur Stufe 1 wird genutzt.")
            self.lbl_waterfall_validation.setStyleSheet("color: #d97706; font-size: 9pt;")
            return
        known = set(self._known_models.get(pid) or [])
        if not known:
            self.lbl_waterfall_validation.setText(
                f"{len(entered)} Modell(e) konfiguriert – bitte Verbindung testen zum Prüfen."
            )
            self.lbl_waterfall_validation.setStyleSheet("color: #64748b; font-size: 9pt;")
            return
        unknown = [m for m in entered if m not in known]
        if not unknown:
            self.lbl_waterfall_validation.setText(f"OK: Alle {len(entered)} Modelle in der Liste verfügbar.")
            self.lbl_waterfall_validation.setStyleSheet("color: #16a34a; font-size: 9pt; font-weight: bold;")
        else:
            self.lbl_waterfall_validation.setText(
                f"Hinweis: Unbekannte Modell-ID(s): {', '.join(unknown)}"
            )
            self.lbl_waterfall_validation.setStyleSheet("color: #d97706; font-size: 9pt; font-weight: bold;")

    def _refresh_api_key_status(self, pid: str) -> None:
        if pid == "ollama":
            return
        key, source = get_api_key_with_source(pid)
        env_hint = ", ".join(PROVIDER_ENV_VARS.get(pid, ("LLM_API_KEY",)))
        if source.startswith("env:"):
            self.lbl_api_key_status.setText(f"Aus Umgebungsvariable geladen ({source[4:]})")
            self.lbl_api_key_status.setStyleSheet("color: #16a34a; font-size: 9pt;")
        elif source == "keyring" and key:
            self.lbl_api_key_status.setText("Sicher im System-Keyring gespeichert (nicht in config.json)")
            self.lbl_api_key_status.setStyleSheet("color: #16a34a; font-size: 9pt;")
        elif not is_keyring_available():
            self.lbl_api_key_status.setText(
                f"Kein System-Keyring verfügbar – bitte Umgebungsvariable setzen: {env_hint}"
            )
            self.lbl_api_key_status.setStyleSheet("color: #d97706; font-size: 9pt;")
        else:
            self.lbl_api_key_status.setText(f"Noch kein API-Key hinterlegt (oder Env-Var {env_hint})")
            self.lbl_api_key_status.setStyleSheet("color: #d97706; font-size: 9pt;")

    def _apply_provider_ui(self, pid: str, load_drafts: bool = False) -> None:
        preset = PROVIDER_PRESETS.get(pid, PROVIDER_PRESETS["ollama"])
        is_ollama = pid == "ollama"

        self.lbl_ollama_url_row.setVisible(is_ollama)
        self.ollama_url_widget.setVisible(is_ollama)
        self.lbl_think_row.setVisible(is_ollama)
        self.ollama_think_check.setVisible(is_ollama)
        self.lbl_fast_row.setVisible(is_ollama)
        self.ollama_fast_json_check.setVisible(is_ollama)
        self.lbl_model_stage2_row.setVisible(is_ollama)
        self.model_stage2_combo.setVisible(is_ollama)

        self.lbl_api_url_row.setVisible(not is_ollama)
        self.lbl_api_base_url.setVisible(not is_ollama)
        self.lbl_api_key_row.setVisible(not is_ollama)
        self.api_key_widget.setVisible(not is_ollama)
        self.row_p2_widget.setVisible(not is_ollama)
        self.lbl_api_wf_row.setVisible(not is_ollama)
        self.api_waterfall_check.setVisible(not is_ollama)
        self.lbl_api_wf_list_row.setVisible(not is_ollama)
        self.wf_widget.setVisible(not is_ollama)
        self.lbl_api_reasoning_row.setVisible(not is_ollama)
        self.api_reasoning_check.setVisible(not is_ollama)
        self.cloud_privacy_widget.setVisible(not is_ollama)

        models = list(self._known_models.get(pid) or preset.get("models") or [])
        if is_ollama:
            cur_m1 = self._active_provider_drafts["ollama_m1"] or str(preset.get("default_model") or "gemma4:26b")
            cur_m2 = self._active_provider_drafts["ollama_m2"]
            self.batch_size_spin.setValue(int(self._active_provider_drafts["ollama_batch"]))
        else:
            preset_url = str(preset.get("base_url") or "")
            if load_drafts and self._active_provider_drafts["api_url"] and pid == self._current_provider_id:
                api_url = self._active_provider_drafts["api_url"]
            else:
                api_url = preset_url
                self._active_provider_drafts["api_url"] = api_url
            self.lbl_api_base_url.setText(api_url)
            if load_drafts and self._active_provider_drafts["api_m1"]:
                cur_m1 = self._active_provider_drafts["api_m1"]
                cur_m2 = self._active_provider_drafts["api_m2"]
            else:
                cur_m1 = str(preset.get("default_model") or "")
                cur_m2 = ""
            self.batch_size_spin.setValue(int(self._active_provider_drafts["api_batch"]))
            if not load_drafts:
                self.api_delay_spin.setValue(float(preset.get("default_delay", 0.5)))
            self._refresh_api_key_status(pid)

        self.model_stage1_combo.blockSignals(True)
        self.model_stage2_combo.blockSignals(True)
        self.model_stage1_combo.clear()
        self.model_stage1_combo.addItems(models)
        if cur_m1 and self.model_stage1_combo.findText(cur_m1) < 0:
            self.model_stage1_combo.addItem(cur_m1)
        self.model_stage1_combo.setCurrentText(cur_m1)

        self.model_stage2_combo.clear()
        self.model_stage2_combo.addItem("")
        self.model_stage2_combo.addItems(models)
        if cur_m2 and self.model_stage2_combo.findText(cur_m2) < 0:
            self.model_stage2_combo.addItem(cur_m2)
        self.model_stage2_combo.setCurrentText(cur_m2)
        self.model_stage1_combo.blockSignals(False)
        self.model_stage2_combo.blockSignals(False)
        self.lbl_ollama_status.setText("")
        self._update_confidence_enabled()
        self._validate_waterfall_models()

    def _on_provider_changed(self):
        new_pid = self._selected_provider_id()
        if new_pid == self._current_provider_id:
            return
        self._stash_current_provider_drafts(self._current_provider_id)
        self._current_provider_id = new_pid
        self.api_key_edit.clear()
        self._apply_provider_ui(new_pid, load_drafts=False)

    def _delete_current_api_key(self):
        pid = self._selected_provider_id()
        ok, msg = delete_api_key(pid)
        self.api_key_edit.clear()
        self._refresh_api_key_status(pid)
        if ok:
            QMessageBox.information(self, "API-Key", msg or "API-Key entfernt.")
        else:
            QMessageBox.warning(self, "API-Key", msg)

    def show_payload_preview(self):
        client_name = "Muster GmbH"
        client_data = None
        if self.controller and hasattr(self.app, "current_client"):
            cur = getattr(self.app, "current_client", None)
            if cur and cur not in ("Kein Kunde", "Kein Kunde gefunden"):
                client_name = cur
                try:
                    client_data = self.controller.db.get_client(cur)
                except Exception:
                    client_data = None
        preview = build_sample_cloud_payload_preview(
            send_supplier=bool(self.api_send_supplier_check.isChecked()),
            client_name=client_name,
            client_data=client_data,
        )
        dlg = QDialog(self)
        dlg.setWindowTitle("Beispiel-Payload an Cloud-API (Datenschutz-Vorschau)")
        dlg.resize(700, 560)
        v = QVBoxLayout(dlg)
        txt = QTextEdit()
        txt.setReadOnly(True)
        txt.setPlainText(preview)
        v.addWidget(txt)
        btn_close = QPushButton("Schließen")
        btn_close.clicked.connect(dlg.accept)
        v.addWidget(btn_close, alignment=Qt.AlignmentFlag.AlignRight)
        dlg.exec()

    def _update_privacy_label(self, url_text: str):
        if is_local_url(url_text):
            self.lbl_privacy_status.setText("Lokal – Rechnungsdaten verlassen diesen Computer nicht.")
            self.lbl_privacy_status.setStyleSheet("color: #16a34a; font-size: 9pt;")
        else:
            self.lbl_privacy_status.setText("Achtung: Keine lokale Adresse – Daten werden an einen entfernten Server gesendet.")
            self.lbl_privacy_status.setStyleSheet("color: #d97706; font-size: 9pt;")

    def browse_data_dir(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Lokales Datenverzeichnis wählen", self.data_dir_edit.text().strip()
        )
        if folder:
            self.data_dir_edit.setText(folder)

    def test_ollama_connection(self):
        pid = self._selected_provider_id()
        temp_cfg = dict(self.config_manager.config)
        temp_cfg["ai_provider"] = pid
        if pid == "ollama":
            temp_cfg["ollama_base_url"] = self.ollama_url_edit.text().strip() or "http://127.0.0.1:11434"
            temp_cfg["ollama_model_stage1"] = self.model_stage1_combo.currentText().strip() or "gemma4:26b"
            key_override = None
        else:
            temp_cfg["api_base_url"] = self._active_provider_drafts["api_url"] or str(
                PROVIDER_PRESETS.get(pid, {}).get("base_url") or ""
            )
            temp_cfg["api_model_stage1"] = self.model_stage1_combo.currentText().strip()
            entered_key = self.api_key_edit.text().strip()
            key_override = entered_key if entered_key else None

        provider = build_llm_provider_from_config(temp_cfg, api_key_override=key_override)
        ok, msg = provider.check_health(required_model=self.model_stage1_combo.currentText().strip())
        try:
            models = provider.list_models()
        except Exception:
            models = []

        if models:
            self._known_models[pid] = list(models)
            cur1 = self.model_stage1_combo.currentText().strip()
            cur2 = self.model_stage2_combo.currentText().strip()
            self.model_stage1_combo.blockSignals(True)
            self.model_stage2_combo.blockSignals(True)
            self.model_stage1_combo.clear()
            self.model_stage1_combo.addItems(models)
            self.model_stage1_combo.setCurrentText(cur1 if cur1 in models else models[0])
            self.model_stage2_combo.clear()
            self.model_stage2_combo.addItem("")
            self.model_stage2_combo.addItems(models)
            self.model_stage2_combo.setCurrentText(cur2 if cur2 in models else "")
            self.model_stage1_combo.blockSignals(False)
            self.model_stage2_combo.blockSignals(False)
            self._update_confidence_enabled()
            self._validate_waterfall_models()

        if ok:
            self.lbl_ollama_status.setText(msg)
            self.lbl_ollama_status.setStyleSheet("color: #16a34a; font-weight: bold;")
        else:
            self.lbl_ollama_status.setText(msg)
            self.lbl_ollama_status.setStyleSheet("color: #d97706; font-weight: bold;")

    # -------------------------------------------------------------
    # TAB 3: B.POINT (86-SPALTEN-TRACCIATO)
    # -------------------------------------------------------------
    def _build_bpoint_tab(self):
        outer_layout = QVBoxLayout(self.tab_bpoint)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll_content = QWidget()
        layout = QVBoxLayout(scroll_content)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        # Hinweis-Banner
        info_banner = QFrame()
        info_banner.setObjectName("WarningBanner")
        ib_layout = QVBoxLayout(info_banner)
        ib_layout.setContentsMargins(14, 10, 14, 10)
        lbl_ib = QLabel(
            "Diese Werte sind Vorbelegungen für das 86-Spalten-Tracciato ('Consegna Fatture', max. 7 Artikel-Blöcke pro Zeile). "
            "Bitte Causale, Sezionale, 4. Ebene (4 Liv) und MwSt-Codes einmalig mit eurem B.Point-Mandanten abgleichen."
        )
        lbl_ib.setWordWrap(True)
        lbl_ib.setStyleSheet("color: #92400e; background: transparent; border: none; font-size: 9.5pt;")
        ib_layout.addWidget(lbl_ib)
        layout.addWidget(info_banner)

        # Gruppe 1: Export-Einstellungen
        exp_card = QFrame()
        exp_card.setObjectName("SectionCard")
        exp_outer = QVBoxLayout(exp_card)
        exp_outer.setContentsMargins(20, 16, 20, 16)
        exp_outer.setSpacing(10)

        lbl_exp = QLabel("Export-Einstellungen")
        lbl_exp.setFont(ui_font(12, bold=True))
        exp_outer.addWidget(lbl_exp)

        form_exp = QFormLayout()
        form_exp.setSpacing(12)

        self.bpoint_export_check = QCheckBox(
            "Automatischen B.Point-Export bei 'Buchung erstellen' aktivieren"
        )
        self.bpoint_export_check.setChecked(bool(self.config_manager.get("bpoint_export_enabled", True)))
        form_exp.addRow(QLabel("<b>Aktiv:</b>"), self.bpoint_export_check)

        self.bpoint_format_combo = QComboBox()
        self.bpoint_format_combo.addItem("CSV (Semikolon ';', cp1252) – empfohlen", "csv")
        self.bpoint_format_combo.addItem("Excel (.xlsx, Textformat für führende Nullen)", "xlsx")
        self.bpoint_format_combo.addItem("Beide (CSV + Excel)", "both")
        cur_fmt = str(self.config_manager.get("bpoint_export_format", "csv") or "csv").strip().lower()
        fmt_idx = self.bpoint_format_combo.findData(cur_fmt)
        if fmt_idx >= 0:
            self.bpoint_format_combo.setCurrentIndex(fmt_idx)
        form_exp.addRow(QLabel("<b>Dateiformat:</b>"), self.bpoint_format_combo)

        self.bpoint_aggregate_check = QCheckBox(
            "Positionen mit gleichem Konto, MwSt, Natura & Cod. IVA zusammenfassen (empfohlen für max. 7 Blöcke)"
        )
        self.bpoint_aggregate_check.setChecked(bool(self.config_manager.get("bpoint_aggregate_lines", True)))
        form_exp.addRow(QLabel("<b>Gruppierung:</b>"), self.bpoint_aggregate_check)

        self.bpoint_only_confirmed_check = QCheckBox(
            "Unbestätigte KI-Vorschläge im B.Point-Export überspringen"
        )
        self.bpoint_only_confirmed_check.setChecked(bool(self.config_manager.get("bpoint_only_confirmed", False)))
        form_exp.addRow(QLabel("<b>Sicherheitsfilter:</b>"), self.bpoint_only_confirmed_check)

        exp_outer.addLayout(form_exp)
        layout.addWidget(exp_card)

        # Gruppe 2: Belegkopf & Standardwerte
        head_card = QFrame()
        head_card.setObjectName("SectionCard")
        head_outer = QVBoxLayout(head_card)
        head_outer.setContentsMargins(20, 16, 20, 16)
        head_outer.setSpacing(10)

        lbl_head = QLabel("Buchungs- & Konten-Standardwerte")
        lbl_head.setFont(ui_font(12, bold=True))
        head_outer.addWidget(lbl_head)

        form_head = QFormLayout()
        form_head.setSpacing(12)

        caus_er_row = QHBoxLayout()
        caus_er_row.setSpacing(10)
        caus_er_row.addWidget(QLabel("Rechnung (FT):"))
        self.bpoint_causale_er_ft_edit = QLineEdit(str(self.config_manager.get("bpoint_causale_er_ft", "01200") or ""))
        self.bpoint_causale_er_ft_edit.setMaxLength(5)
        self.bpoint_causale_er_ft_edit.setFixedWidth(90)
        self.bpoint_causale_er_ft_edit.setPlaceholderText("01200")
        caus_er_row.addWidget(self.bpoint_causale_er_ft_edit)
        caus_er_row.addSpacing(16)
        caus_er_row.addWidget(QLabel("Gutschrift (NC):"))
        self.bpoint_causale_er_nc_edit = QLineEdit(str(self.config_manager.get("bpoint_causale_er_nc", "01201") or ""))
        self.bpoint_causale_er_nc_edit.setMaxLength(5)
        self.bpoint_causale_er_nc_edit.setFixedWidth(90)
        self.bpoint_causale_er_nc_edit.setPlaceholderText("01201")
        caus_er_row.addWidget(self.bpoint_causale_er_nc_edit)
        caus_er_row.addStretch()
        form_head.addRow(QLabel("<b>Causale ER (5-stellig):</b>"), caus_er_row)

        caus_ar_row = QHBoxLayout()
        caus_ar_row.setSpacing(10)
        caus_ar_row.addWidget(QLabel("Rechnung (FT):"))
        self.bpoint_causale_ar_ft_edit = QLineEdit(str(self.config_manager.get("bpoint_causale_ar_ft", "01100") or ""))
        self.bpoint_causale_ar_ft_edit.setMaxLength(5)
        self.bpoint_causale_ar_ft_edit.setFixedWidth(90)
        self.bpoint_causale_ar_ft_edit.setPlaceholderText("01100")
        caus_ar_row.addWidget(self.bpoint_causale_ar_ft_edit)
        caus_ar_row.addSpacing(16)
        caus_ar_row.addWidget(QLabel("Gutschrift (NC):"))
        self.bpoint_causale_ar_nc_edit = QLineEdit(str(self.config_manager.get("bpoint_causale_ar_nc", "01101") or ""))
        self.bpoint_causale_ar_nc_edit.setMaxLength(5)
        self.bpoint_causale_ar_nc_edit.setFixedWidth(90)
        self.bpoint_causale_ar_nc_edit.setPlaceholderText("01101")
        caus_ar_row.addWidget(self.bpoint_causale_ar_nc_edit)
        caus_ar_row.addStretch()
        form_head.addRow(QLabel("<b>Causale AR (5-stellig):</b>"), caus_ar_row)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(10)
        meta_row.addWidget(QLabel("Sezionale:"))
        self.bpoint_sezionale_edit = QLineEdit(str(self.config_manager.get("bpoint_sezionale", "") or ""))
        self.bpoint_sezionale_edit.setMaxLength(2)
        self.bpoint_sezionale_edit.setFixedWidth(70)
        self.bpoint_sezionale_edit.setPlaceholderText("z. B. 01")
        meta_row.addWidget(self.bpoint_sezionale_edit)
        meta_row.addSpacing(16)
        meta_row.addWidget(QLabel("4 Liv:"))
        self.bpoint_4liv_edit = QLineEdit(str(self.config_manager.get("bpoint_default_4liv", "") or ""))
        self.bpoint_4liv_edit.setMaxLength(4)
        self.bpoint_4liv_edit.setFixedWidth(85)
        self.bpoint_4liv_edit.setPlaceholderText("z. B. 0001")
        meta_row.addWidget(self.bpoint_4liv_edit)
        meta_row.addSpacing(16)
        meta_row.addWidget(QLabel("CdC:"))
        self.bpoint_cdc_edit = QLineEdit(str(self.config_manager.get("bpoint_default_cdc", "") or ""))
        self.bpoint_cdc_edit.setMaxLength(3)
        self.bpoint_cdc_edit.setFixedWidth(75)
        self.bpoint_cdc_edit.setPlaceholderText("3-st.")
        meta_row.addWidget(self.bpoint_cdc_edit)
        meta_row.addStretch()
        form_head.addRow(QLabel("<b>Optionale Felder:</b>"), meta_row)

        self.bpoint_esig_combo = QComboBox()
        self.bpoint_esig_combo.addItem("I – Sofort (Immediata)", "I")
        self.bpoint_esig_combo.addItem("D – Aufgeschoben (Differita)", "D")
        self.bpoint_esig_combo.addItem("S – Split Payment (Scissione pagamenti)", "S")
        cur_esig = str(self.config_manager.get("bpoint_default_esigibilita", "I") or "I").strip().upper()
        esig_idx = self.bpoint_esig_combo.findData(cur_esig)
        if esig_idx >= 0:
            self.bpoint_esig_combo.setCurrentIndex(esig_idx)
        self.bpoint_esig_combo.setMaximumWidth(320)
        form_head.addRow(QLabel("<b>Standard Esigibilità IVA:</b>"), self.bpoint_esig_combo)

        head_outer.addLayout(form_head)
        layout.addWidget(head_card)

        # Gruppe 3: Kontierung & MwSt-Codes
        map_card = QFrame()
        map_card.setObjectName("SectionCard")
        map_layout = QVBoxLayout(map_card)
        map_layout.setContentsMargins(20, 16, 20, 16)
        map_layout.setSpacing(10)

        lbl_map = QLabel("Kontierung & MwSt-Codes (Cod. IVA)")
        lbl_map.setFont(ui_font(12, bold=True))
        map_layout.addWidget(lbl_map)

        lbl_map_desc = QLabel(
            "Die Kontonummern in 'Codice conto1..7' stammen automatisch aus deinen Regeln, dem Cache und der KI. "
            "Die Zuordnung von MwSt-% und Natura-Code zu 'Codice IVA1..7' pflegst du in der Ansicht 'Regeln'."
        )
        lbl_map_desc.setWordWrap(True)
        lbl_map_desc.setStyleSheet("color: #64748b;")
        map_layout.addWidget(lbl_map_desc)

        map_btn_row = QHBoxLayout()
        btn_open_iva = QPushButton(" MwSt-Codes (Cod. IVA) öffnen")
        btn_open_iva.setIcon(qta.icon("fa5s.sliders-h", color="#475569"))
        btn_open_iva.clicked.connect(self._open_bpoint_iva_tab)
        map_btn_row.addWidget(btn_open_iva)
        map_btn_row.addStretch()
        map_layout.addLayout(map_btn_row)
        layout.addWidget(map_card)

        btn_save_row = QHBoxLayout()
        btn_save_row.addStretch()
        btn_save_bp = QPushButton(" Speichern")
        btn_save_bp.setIcon(qta.icon("fa5s.save", color="#ffffff"))
        btn_save_bp.setFixedWidth(160)
        btn_save_bp.setObjectName("PrimaryBtn")
        btn_save_bp.clicked.connect(self.save_settings)
        btn_save_row.addWidget(btn_save_bp)
        layout.addLayout(btn_save_row)
        layout.addStretch()

        scroll.setWidget(scroll_content)
        outer_layout.addWidget(scroll)

    def _open_bpoint_iva_tab(self):
        if hasattr(self.app, "show_rules_vehicles"):
            self.app.show_rules_vehicles()
        rf = getattr(self.app, "rules_vehicles_frame", None)
        if rf is not None and hasattr(rf, "tab_widget"):
            rf.tab_widget.setCurrentIndex(2)

    # -------------------------------------------------------------
    # TAB 4: GLOBALE KONTENPLAN-VORLAGEN
    # -------------------------------------------------------------
    def _build_templates_tab(self):
        layout = QVBoxLayout(self.tab_templates)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        lbl_header = QLabel("Globale Kontenplan-Vorlagen verwalten")
        lbl_header.setFont(ui_font(13, bold=True))
        layout.addWidget(lbl_header)

        lbl_desc = QLabel(
            "Diese Vorlagen stehen beim Erstellen eines neuen Mandanten zur Auswahl bereit.\n"
            "Bearbeite hier die Standardkonten für Eingangsrechnungen (ER) und Ausgangsrechnungen (AR)."
        )
        lbl_desc.setStyleSheet("color: #64748b; font-size: 9.5pt;")
        layout.addWidget(lbl_desc)

        toolbar_frame = QFrame()
        toolbar_frame.setObjectName("SectionCard")
        tb_layout = QHBoxLayout(toolbar_frame)
        tb_layout.setContentsMargins(14, 10, 14, 10)
        tb_layout.setSpacing(8)

        tb_layout.addWidget(QLabel("<b>Aktive Vorlage:</b>"))
        self.template_combo = QComboBox()
        self.template_combo.setMinimumWidth(220)
        self.template_combo.currentIndexChanged.connect(self.refresh_preview)
        tb_layout.addWidget(self.template_combo)
        tb_layout.addSpacing(8)

        for icon_name, text, slot in (
            ("fa5s.plus", " Neu", self.add_new_template),
            ("fa5s.copy", " Duplizieren", self.duplicate_template),
            ("fa5s.pen", " Umbenennen", self.rename_template),
            ("fa5s.trash-alt", " Löschen", self.delete_template),
        ):
            btn = QPushButton(text)
            btn.setIcon(qta.icon(icon_name, color="#475569"))
            btn.clicked.connect(slot)
            tb_layout.addWidget(btn)
        tb_layout.addStretch()
        layout.addWidget(toolbar_frame)

        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(14)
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
        card.setObjectName("SectionCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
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

        btn_edit = QPushButton(f" {typ}-Kontenplan bearbeiten")
        btn_edit.setIcon(qta.icon("fa5s.pen", color="#475569"))
        btn_edit.setMinimumHeight(34)
        btn_edit.clicked.connect(lambda: self.open_kontenplan_editor(typ))
        table.doubleClicked.connect(lambda: self.open_kontenplan_editor(typ))
        card_layout.addWidget(btn_edit)
        return card, lbl_count, table, btn_edit

    def refresh_db_counts(self):
        if not self.controller or not hasattr(self, "lbl_db_counts"):
            return
        g_rules = self.controller.db.count_rules(None)
        all_rules = self.controller.db.count_rules(include_all=True)
        vehicles = self.controller.db.count_vehicles()
        self.lbl_db_counts.setText(
            f"Aktuell in SQLite: {g_rules} globale Regeln ({all_rules} gesamt) · {vehicles} Fahrzeuge"
        )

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
        new_name, ok = QInputDialog.getText(
            self, "Vorlage duplizieren", f"Name für Kopie von '{cur}':", text=f"{cur}_Kopie"
        )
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
    # SPEICHERN
    # -------------------------------------------------------------
    def save_settings(self):
        old_data_dir = str(self.config_manager.get("data_dir", "") or "").strip()
        new_data_dir = self.data_dir_edit.text().strip()
        pid = self._selected_provider_id()
        self._stash_current_provider_drafts(pid)

        cfg = dict(self.config_manager.config)
        cfg["ai_provider"] = pid
        cfg["ollama_base_url"] = self.ollama_url_edit.text().strip() or "http://127.0.0.1:11434"
        cfg["ollama_model_stage1"] = self._active_provider_drafts["ollama_m1"] or "gemma4:26b"
        cfg["ollama_model_stage2"] = self._active_provider_drafts["ollama_m2"]
        cfg["ollama_think"] = bool(self.ollama_think_check.isChecked())
        cfg["ollama_fast_json"] = bool(self.ollama_fast_json_check.isChecked())
        cfg["ollama_batch_size"] = int(self._active_provider_drafts["ollama_batch"])

        cfg["api_base_url"] = self._active_provider_drafts["api_url"] or str(
            PROVIDER_PRESETS.get("gemini", {}).get("base_url") or ""
        )
        cfg["api_model_stage1"] = self._active_provider_drafts["api_m1"]
        cfg["api_model_stage2"] = self._active_provider_drafts["api_m2"]
        cfg["api_waterfall_enabled"] = bool(self.api_waterfall_check.isChecked())
        cfg["api_stage2_waterfall"] = [
            m.strip() for m in self.api_stage2_waterfall_edit.text().split(",") if m.strip()
        ]
        cfg["api_batch_size"] = int(self._active_provider_drafts["api_batch"])
        cfg["api_stage2_batch_size"] = int(self.api_stage2_batch_spin.value())
        cfg["api_include_reasoning"] = bool(self.api_reasoning_check.isChecked())
        cfg["api_min_delay_sec"] = float(self.api_delay_spin.value())
        cfg["api_send_supplier_name"] = bool(self.api_send_supplier_check.isChecked())
        cfg["api_privacy_confirmed"] = bool(self.api_privacy_check.isChecked())

        cfg["confidence_threshold"] = int(self.confidence_spin.value())
        cfg["data_dir"] = new_data_dir
        cfg["skip_duplicate_invoices"] = bool(self.skip_duplicates_check.isChecked())
        cfg["bpoint_export_enabled"] = bool(self.bpoint_export_check.isChecked())
        cfg["bpoint_export_format"] = str(self.bpoint_format_combo.currentData() or "csv")
        cfg["bpoint_aggregate_lines"] = bool(self.bpoint_aggregate_check.isChecked())
        cfg["bpoint_only_confirmed"] = bool(self.bpoint_only_confirmed_check.isChecked())
        cfg["bpoint_causale_er_ft"] = self.bpoint_causale_er_ft_edit.text().strip()
        cfg["bpoint_causale_er_nc"] = self.bpoint_causale_er_nc_edit.text().strip()
        cfg["bpoint_causale_ar_ft"] = self.bpoint_causale_ar_ft_edit.text().strip()
        cfg["bpoint_causale_ar_nc"] = self.bpoint_causale_ar_nc_edit.text().strip()
        cfg["bpoint_sezionale"] = self.bpoint_sezionale_edit.text().strip()
        cfg["bpoint_default_4liv"] = self.bpoint_4liv_edit.text().strip()
        cfg["bpoint_default_cdc"] = self.bpoint_cdc_edit.text().strip()
        cfg["bpoint_default_esigibilita"] = str(self.bpoint_esig_combo.currentData() or "I")
        self.config_manager.save(cfg)

        key_warning = ""
        if pid != "ollama":
            entered_key = self.api_key_edit.text().strip()
            if entered_key:
                ok_key, msg_key = set_api_key(pid, entered_key)
                if ok_key:
                    self.api_key_edit.clear()
                else:
                    key_warning = f"\n\nHinweis zum API-Key: {msg_key}"
            self._refresh_api_key_status(pid)

        if hasattr(self.app, "update_window_title"):
            self.app.update_window_title()
        if hasattr(self.app, "dashboard_frame") and self.app.dashboard_frame:
            self.app.dashboard_frame.refresh()
        if hasattr(self.app, "rules_vehicles_frame") and self.app.rules_vehicles_frame:
            self.app.rules_vehicles_frame.refresh_bpoint()

        if old_data_dir != new_data_dir and self.controller and hasattr(self.controller, "switch_data_dir"):
            self.controller.switch_data_dir(new_data_dir)
            if hasattr(self.app, "refresh_clients"):
                self.app.refresh_clients()
            if hasattr(self.app, "dashboard_frame") and self.app.dashboard_frame:
                self.app.dashboard_frame.refresh()
            if hasattr(self.app, "rules_vehicles_frame") and self.app.rules_vehicles_frame:
                self.app.rules_vehicles_frame.refresh_all()
            self.refresh_templates()
            self.refresh_db_counts()
            QMessageBox.information(
                self,
                "Erfolg",
                f"Einstellungen gespeichert und Datenverzeichnis live neu geladen!{key_warning}",
            )
            return

        if key_warning:
            QMessageBox.warning(self, "Teilweise gespeichert", f"Einstellungen gespeichert.{key_warning}")
        else:
            QMessageBox.information(self, "Erfolg", "Einstellungen gespeichert!")
