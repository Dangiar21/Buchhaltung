import logging
import os
from typing import Callable, Optional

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
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.core import booking_ai
from src.core.rules_engine import (
    export_rules_to_excel,
    export_targa_db_to_excel,
    format_rule_priority_label,
    import_excel_rules_to_db,
    import_targa_excel_to_db,
    normalize_richtung,
)
from src.core.text_utils import strip_konto_display_name
from src.ui.konto_picker import KontoPickerDialog
from src.ui.theme import ui_font

logger = logging.getLogger(__name__)

NATURA_OPTIONS = [
    "", "N1", "N2", "N2.1", "N2.2",
    "N3", "N3.1", "N3.2", "N3.3", "N3.4", "N3.5", "N3.6",
    "N4", "N5",
    "N6", "N6.1", "N6.2", "N6.3", "N6.4", "N6.5", "N6.6", "N6.7", "N6.8", "N6.9",
    "N7",
]
RICHTUNG_OPTIONS = ["BEIDE", "ER", "AR"]
VEHICLE_TYPES = ["UNBEKANNT", "PKW", "LKW", "Transporter", "Traktor", "Motorrad", "Bagger", "Sonstiges"]
RULE_VEHICLE_OPTIONS = ["", "PKW", "LKW", "Transporter", "Traktor", "Motorrad", "Bagger", "Sonstiges"]


def _get_client_valid_konten(controller, client_name: Optional[str], richtung: str = "BEIDE") -> set:
    if not controller or not client_name:
        return set()
    try:
        nutzerdaten_dir = os.path.join(controller.get_client_dir(client_name), "Nutzerdaten")
    except Exception:
        return set()
    codes = set()
    r = normalize_richtung(richtung)
    if r in ("ER", "BEIDE"):
        codes.update(
            c.replace(" ", "").upper()
            for c in booking_ai.extract_valid_konten(booking_ai.read_kontenplan_text(nutzerdaten_dir, is_er=True))
        )
    if r in ("AR", "BEIDE"):
        codes.update(
            c.replace(" ", "").upper()
            for c in booking_ai.extract_valid_konten(booking_ai.read_kontenplan_text(nutzerdaten_dir, is_er=False))
        )
    return codes


class RuleEditDialog(QDialog):
    """Wiederverwendbarer Dialog zum Anlegen/Bearbeiten einer Kontenregel (inkl. Geltungsbereich & Kontenplan-Check)."""

    def __init__(
        self,
        parent=None,
        controller=None,
        client_name: Optional[str] = None,
        initial_data: Optional[dict] = None,
        allow_scope_choice: bool = False,
        default_scope: str = "global",
        is_edit: bool = False,
    ):
        super().__init__(parent)
        self.controller = controller
        self.client_name = client_name
        self.is_edit = is_edit
        data = initial_data or {}

        self.setWindowTitle("Regel bearbeiten" if is_edit else "Neue Kontenregel")
        self.resize(520, 340)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(10)

        self.scope_combo = QComboBox()
        self.scope_combo.addItem("Globale Regel (alle Kunden)", "global")
        if client_name:
            self.scope_combo.addItem(f"Kundenregel ({client_name})", "client")
        s_idx = self.scope_combo.findData(default_scope if client_name else "global")
        if s_idx >= 0:
            self.scope_combo.setCurrentIndex(s_idx)
        if allow_scope_choice and not is_edit:
            form.addRow("Geltungsbereich:", self.scope_combo)

        self.lief_edit = QLineEdit(str(data.get("lieferant", "") or ""))
        self.lief_edit.setPlaceholderText("z. B. alperia* oder IT01234567890 (ODER mit |)")
        form.addRow("Lieferant / MwSt-Nr:", self.lief_edit)

        self.stich_edit = QLineEdit(str(data.get("suchbegriff", "") or ""))
        self.stich_edit.setPlaceholderText("z. B. diesel|gasolio oder wartung*")
        form.addRow("Stichwort:", self.stich_edit)

        self.natura_combo = QComboBox()
        self.natura_combo.addItems(NATURA_OPTIONS)
        nat_val = str(data.get("natura_code", "") or "").strip().upper()
        if nat_val and self.natura_combo.findText(nat_val) < 0:
            self.natura_combo.addItem(nat_val)
        self.natura_combo.setCurrentText(nat_val)
        form.addRow("Natura-Code (opt.):", self.natura_combo)

        self.richtung_combo = QComboBox()
        self.richtung_combo.addItems(RICHTUNG_OPTIONS)
        self.richtung_combo.setCurrentText(normalize_richtung(data.get("richtung", "BEIDE")))
        form.addRow("Richtung:", self.richtung_combo)

        self.fahrzeug_combo = QComboBox()
        self.fahrzeug_combo.addItems(RULE_VEHICLE_OPTIONS)
        fzg_val = str(data.get("fahrzeugtyp", "") or "").strip().upper()
        if fzg_val and self.fahrzeug_combo.findText(fzg_val) < 0:
            self.fahrzeug_combo.addItem(fzg_val)
        self.fahrzeug_combo.setCurrentText(fzg_val)
        form.addRow("Fahrzeugtyp (opt.):", self.fahrzeug_combo)

        konto_row = QHBoxLayout()
        self.konto_edit = QLineEdit(strip_konto_display_name(str(data.get("konto_code", "") or "")))
        self.konto_edit.setPlaceholderText("z. B. 104 / 810001")
        konto_row.addWidget(self.konto_edit, 1)
        btn_pick = QPushButton("Konto...")
        btn_pick.clicked.connect(self._open_konto_picker)
        konto_row.addWidget(btn_pick)
        form.addRow("Zielkonto *:", konto_row)

        layout.addLayout(form)

        lbl_hint = QLabel("Hinweis: Wortgrenzen aktiv (z. B. 'gas' trifft nicht 'gasolio'). Wildcard: '*', ODER: '|'.")
        lbl_hint.setStyleSheet("color: #64748b; font-size: 9pt;")
        lbl_hint.setWordWrap(True)
        layout.addWidget(lbl_hint)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("Abbrechen")
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)
        btn_ok = QPushButton("Speichern")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self._validate_and_accept)
        btn_row.addWidget(btn_ok)
        layout.addLayout(btn_row)

    def _open_konto_picker(self):
        if not self.controller or not self.client_name:
            QMessageBox.information(self, "Konto-Picker", "Bitte wähle zuerst links einen Kunden aus.")
            return
        dlg = KontoPickerDialog(
            parent=self,
            client_name=self.client_name,
            current_konto=self.konto_edit.text().strip(),
            typ="BEIDE",
            base_dir=self.controller.base_dir,
        )
        if dlg.exec():
            selected = strip_konto_display_name(dlg.get_selected_konto())
            if selected:
                self.konto_edit.setText(selected)

    def _validate_and_accept(self):
        data = self.get_data()
        if not data["konto_code"] or (not data["lieferant"] and not data["suchbegriff"] and not data["natura_code"]):
            QMessageBox.warning(
                self,
                "Unvollständige Regel",
                "Bitte ein Zielkonto sowie mindestens Lieferant, Stichwort oder Natura-Code angeben.",
            )
            return

        if self.client_name:
            valid = _get_client_valid_konten(self.controller, self.client_name, data["richtung"])
            if valid and data["konto_code"].replace(" ", "").upper() not in valid:
                ans = QMessageBox.question(
                    self,
                    "Konto nicht im Kontenplan",
                    f"Das Konto '{data['konto_code']}' wurde im {data['richtung']}-Kontenplan von "
                    f"'{self.client_name}' nicht gefunden.\n\nTrotzdem speichern?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
        self.accept()

    def get_data(self) -> dict:
        return {
            "scope": self.scope_combo.currentData() or "global",
            "lieferant": self.lief_edit.text().strip(),
            "suchbegriff": self.stich_edit.text().strip(),
            "natura_code": self.natura_combo.currentText().strip(),
            "richtung": normalize_richtung(self.richtung_combo.currentText()),
            "fahrzeugtyp": self.fahrzeug_combo.currentText().strip().upper(),
            "konto_code": strip_konto_display_name(self.konto_edit.text().strip()),
        }


class RulesVehiclesFrame(QWidget):
    """Zentraler Editor für Kontenregeln, Fahrzeuge (Targa) und B.Point MwSt-Codes (Cod. IVA)."""

    def __init__(
        self,
        parent,
        controller,
        config_manager,
        get_current_client: Callable[[], Optional[str]],
    ):
        super().__init__(parent)
        self.controller = controller
        self.config_manager = config_manager
        self.get_current_client = get_current_client
        self._current_suggestions: list[dict] = []
        self._all_scope_rules: list[dict] = []

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(30, 25, 30, 25)
        self.main_layout.setSpacing(14)

        title = QLabel("Regeln")
        title.setFont(ui_font(22, bold=True))
        self.main_layout.addWidget(title)

        self.tab_widget = QTabWidget()
        self.main_layout.addWidget(self.tab_widget, 1)

        self.tab_rules = QWidget()
        self._build_rules_tab()
        self.tab_widget.addTab(self.tab_rules, "Kontenregeln")

        self.tab_vehicles = QWidget()
        self._build_vehicles_tab()
        self.tab_widget.addTab(self.tab_vehicles, "Fahrzeuge (Targa)")

        self.tab_bpoint = QWidget()
        self._build_bpoint_tab()
        self.tab_widget.addTab(self.tab_bpoint, "B.Point MwSt-Codes (Cod. IVA)")

        self.refresh_all()

    def _active_client(self) -> Optional[str]:
        name = self.get_current_client()
        if not name or name in ("Kein Kunde", "Kein Kunde gefunden"):
            return None
        return name

    def _selected_rules_scope_client(self) -> Optional[str]:
        if self.scope_combo.currentData() == "client":
            return self._active_client()
        return None

    # ------------------------------------------------------------------
    # TAB 1: KONTENREGELN
    # ------------------------------------------------------------------
    def _build_rules_tab(self):
        layout = QVBoxLayout(self.tab_rules)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(10)

        # Toolbar: Bereich, Starter-Set, Excel Import/Export, Bearbeiten/Löschen
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        toolbar.addWidget(QLabel("<b>Bereich:</b>"))
        self.scope_combo = QComboBox()
        self.scope_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.scope_combo.setMinimumWidth(95)
        self.scope_combo.addItem("Global", "global")
        self.scope_combo.addItem("Kunde", "client")
        self.scope_combo.currentIndexChanged.connect(self.refresh_rules)
        toolbar.addWidget(self.scope_combo)

        self.lbl_rules_scope_info = QLabel("")
        self.lbl_rules_scope_info.setStyleSheet("color: #64748b;")
        toolbar.addWidget(self.lbl_rules_scope_info)
        toolbar.addStretch()

        self.btn_starter_rules = QPushButton("Starter-Set")
        self.btn_starter_rules.setToolTip("Lädt kuratierte Südtiroler Standardregeln (ER/AR, Natura, PKW/LKW) ohne Dubletten.")
        self.btn_starter_rules.clicked.connect(self.load_starter_rules)
        toolbar.addWidget(self.btn_starter_rules)

        self.btn_rules_import = QPushButton("Import")
        self.btn_rules_import.setToolTip("Regeln aus Excel importieren (Hinzufügen oder Ersetzen)")
        self.btn_rules_import.clicked.connect(self.import_rules_excel)
        toolbar.addWidget(self.btn_rules_import)

        self.btn_rules_export = QPushButton("Export")
        self.btn_rules_export.setToolTip("Regeln nach Excel exportieren")
        self.btn_rules_export.clicked.connect(self.export_rules_excel)
        toolbar.addWidget(self.btn_rules_export)

        self.btn_edit_rule = QPushButton("Bearbeiten")
        self.btn_edit_rule.setToolTip("Ausgewählte Regel bearbeiten")
        self.btn_edit_rule.clicked.connect(self.edit_selected_rule)
        toolbar.addWidget(self.btn_edit_rule)

        self.btn_delete_rule = QPushButton("Löschen")
        self.btn_delete_rule.clicked.connect(self.delete_selected_rule)
        toolbar.addWidget(self.btn_delete_rule)
        layout.addLayout(toolbar)

        # Suche & Richtungsfilter
        filter_row = QHBoxLayout()
        self.rule_search_edit = QLineEdit()
        self.rule_search_edit.setPlaceholderText("Suche nach Lieferant, Stichwort, Konto, Natura oder Fahrzeugtyp...")
        self.rule_search_edit.textChanged.connect(self._apply_rules_filter)
        filter_row.addWidget(self.rule_search_edit, 1)

        filter_row.addWidget(QLabel("Richtung:"))
        self.rule_filter_richtung = QComboBox()
        self.rule_filter_richtung.addItem("Alle", "ALL")
        self.rule_filter_richtung.addItem("ER (Eingang)", "ER")
        self.rule_filter_richtung.addItem("AR (Ausgang)", "AR")
        self.rule_filter_richtung.addItem("BEIDE", "BEIDE")
        self.rule_filter_richtung.currentIndexChanged.connect(self._apply_rules_filter)
        filter_row.addWidget(self.rule_filter_richtung)
        layout.addLayout(filter_row)

        # Auto-Regelvorschläge
        self.suggestions_bar = QFrame()
        self.suggestions_bar.setObjectName("SettingsFrame")
        sug_layout = QHBoxLayout(self.suggestions_bar)
        sug_layout.setContentsMargins(12, 8, 12, 8)
        self.lbl_suggestions = QLabel("")
        self.lbl_suggestions.setWordWrap(True)
        sug_layout.addWidget(self.lbl_suggestions, 1)
        self.suggestions_combo = QComboBox()
        self.suggestions_combo.setMinimumWidth(260)
        sug_layout.addWidget(self.suggestions_combo)
        self.btn_apply_suggestion = QPushButton("Als Kundenregel übernehmen")
        self.btn_apply_suggestion.setObjectName("PrimaryBtn")
        self.btn_apply_suggestion.clicked.connect(self.apply_selected_suggestion)
        sug_layout.addWidget(self.btn_apply_suggestion)
        self.suggestions_bar.setVisible(False)
        layout.addWidget(self.suggestions_bar)

        # Regel-Tabelle (mit Klartext-Ebene, Richtung & Fahrzeugtyp, Doppelklick zum Bearbeiten)
        self.rules_table = QTableWidget()
        self.rules_table.setColumnCount(7)
        self.rules_table.setHorizontalHeaderLabels(
            ["Lieferant / MwSt-Nr", "Stichwort", "Natura", "Richtung", "Fahrzeugtyp", "Konto", "Ebene"]
        )
        self.rules_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rules_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.rules_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.rules_table.setAlternatingRowColors(True)
        self.rules_table.setSortingEnabled(True)
        self.rules_table.verticalHeader().setVisible(False)
        self.rules_table.cellDoubleClicked.connect(lambda _r, _c: self.edit_selected_rule())
        hdr = self.rules_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.rules_table, 1)

        # Neue Regel hinzufügen (aufgeräumtes 2-Zeilen-Layout)
        add_card = QFrame()
        add_card.setObjectName("SectionCard")
        add_vbox = QVBoxLayout(add_card)
        add_vbox.setContentsMargins(14, 12, 14, 12)
        add_vbox.setSpacing(8)

        row_add1 = QHBoxLayout()
        row_add1.setSpacing(8)
        self.rule_lief_edit = QLineEdit()
        self.rule_lief_edit.setPlaceholderText("Lieferant / P.IVA (ODER mit |)")
        row_add1.addWidget(self.rule_lief_edit, 2)

        self.rule_stich_edit = QLineEdit()
        self.rule_stich_edit.setPlaceholderText("Stichwort (Wildcard *, ODER |)")
        row_add1.addWidget(self.rule_stich_edit, 2)

        self.rule_konto_edit = QLineEdit()
        self.rule_konto_edit.setPlaceholderText("Zielkonto (z. B. 104 / 810001)")
        row_add1.addWidget(self.rule_konto_edit, 2)

        self.btn_pick_konto = QPushButton("Konto...")
        self.btn_pick_konto.clicked.connect(self.open_konto_picker_for_rule)
        row_add1.addWidget(self.btn_pick_konto)
        add_vbox.addLayout(row_add1)

        row_add2 = QHBoxLayout()
        row_add2.setSpacing(8)
        row_add2.addWidget(QLabel("Natura:"))
        self.rule_natura_combo = QComboBox()
        self.rule_natura_combo.addItems(NATURA_OPTIONS)
        self.rule_natura_combo.setToolTip("Optionaler Natura-Code (z. B. N6.7)")
        self.rule_natura_combo.setMinimumWidth(85)
        row_add2.addWidget(self.rule_natura_combo)

        row_add2.addSpacing(8)
        row_add2.addWidget(QLabel("Richtung:"))
        self.rule_richtung_combo = QComboBox()
        self.rule_richtung_combo.addItems(RICHTUNG_OPTIONS)
        self.rule_richtung_combo.setToolTip("Richtung: ER (Eingang), AR (Ausgang) oder BEIDE")
        self.rule_richtung_combo.setMinimumWidth(80)
        row_add2.addWidget(self.rule_richtung_combo)

        row_add2.addSpacing(8)
        row_add2.addWidget(QLabel("Fahrzeug:"))
        self.rule_fahrzeug_combo = QComboBox()
        self.rule_fahrzeug_combo.addItems(RULE_VEHICLE_OPTIONS)
        self.rule_fahrzeug_combo.setToolTip("Optionaler Fahrzeugtyp (z. B. PKW / LKW)")
        self.rule_fahrzeug_combo.setMinimumWidth(110)
        row_add2.addWidget(self.rule_fahrzeug_combo)

        row_add2.addStretch()
        self.btn_add_rule = QPushButton("Hinzufügen")
        self.btn_add_rule.setObjectName("PrimaryBtn")
        self.btn_add_rule.clicked.connect(self.add_rule_from_form)
        row_add2.addWidget(self.btn_add_rule)
        add_vbox.addLayout(row_add2)
        layout.addWidget(add_card)

    def refresh_rules(self):
        client = self._active_client()
        self.scope_combo.setItemText(0, "Global")
        self.scope_combo.setItemText(1, "Kunde")
        self.scope_combo.setToolTip(
            f"Global = alle Kunden · Kunde = {client}" if client else "Global = alle Kunden · Kunde = keiner gewählt"
        )

        is_client_scope = self.scope_combo.currentData() == "client"
        if is_client_scope and not client:
            self._all_scope_rules = []
            self.rules_table.setRowCount(0)
            self.lbl_rules_scope_info.setText("Bitte zuerst einen Kunden auswählen.")
            self.suggestions_bar.setVisible(False)
            return

        target_client = client if is_client_scope else None
        self._all_scope_rules = self.controller.db.list_rules(target_client)
        self._apply_rules_filter()
        self._refresh_rule_suggestions(client)

    def _apply_rules_filter(self):
        is_client_scope = self.scope_combo.currentData() == "client"
        q = self.rule_search_edit.text().strip().lower()
        r_filter = self.rule_filter_richtung.currentData() or "ALL"

        filtered = []
        for r in self._all_scope_rules:
            richt = normalize_richtung(r.get("richtung", "BEIDE"))
            if r_filter != "ALL" and richt != r_filter:
                continue
            if q:
                haystack = " ".join(
                    [
                        str(r.get("lieferant", "")),
                        str(r.get("suchbegriff", "")),
                        str(r.get("natura_code", "")),
                        str(r.get("fahrzeugtyp", "")),
                        str(r.get("konto_code", "")),
                        richt,
                    ]
                ).lower()
                if q not in haystack:
                    continue
            filtered.append(r)

        if len(filtered) == len(self._all_scope_rules):
            self.lbl_rules_scope_info.setText(f"{len(filtered)} Regeln")
        else:
            self.lbl_rules_scope_info.setText(f"{len(filtered)} / {len(self._all_scope_rules)}")
        self.rules_table.setSortingEnabled(False)
        self.rules_table.setRowCount(len(filtered))
        for row, r in enumerate(filtered):
            lief_item = QTableWidgetItem(r.get("lieferant", ""))
            lief_item.setData(Qt.ItemDataRole.UserRole, dict(r))
            self.rules_table.setItem(row, 0, lief_item)
            self.rules_table.setItem(row, 1, QTableWidgetItem(r.get("suchbegriff", "")))
            self.rules_table.setItem(row, 2, QTableWidgetItem(r.get("natura_code", "")))
            self.rules_table.setItem(row, 3, QTableWidgetItem(normalize_richtung(r.get("richtung", "BEIDE"))))
            self.rules_table.setItem(row, 4, QTableWidgetItem(r.get("fahrzeugtyp", "")))
            k_item = QTableWidgetItem(r.get("konto_code", ""))
            k_item.setFont(ui_font(bold=True))
            self.rules_table.setItem(row, 5, k_item)
            lvl_label = format_rule_priority_label(is_client_scope, r)
            self.rules_table.setItem(row, 6, QTableWidgetItem(lvl_label))
        self.rules_table.setSortingEnabled(True)

    def _refresh_rule_suggestions(self, client: Optional[str]):
        if not client:
            self._current_suggestions = []
            self.suggestions_bar.setVisible(False)
            return
        suggestions = self.controller.db.get_rule_suggestions(client)
        self._current_suggestions = suggestions
        if not suggestions:
            self.suggestions_bar.setVisible(False)
            return
        self.lbl_suggestions.setText(
            f"<b>Auto-Regelvorschläge ({len(suggestions)}):</b> Wiederkehrend bestätigte ER-Lieferanten für <b>{client}</b>"
        )
        self.suggestions_combo.clear()
        for s in suggestions:
            label = f"{s['lieferant']} -> {s['konto_code']} ({s['count']}x bestätigt, ER)"
            self.suggestions_combo.addItem(label, s)
        self.suggestions_bar.setVisible(True)

    def apply_selected_suggestion(self):
        client = self._active_client()
        data = self.suggestions_combo.currentData()
        if not client or not isinstance(data, dict):
            return
        self.controller.db.add_rule(
            konto_code=data["konto_code"],
            lieferant=data["lieferant"],
            richtung=data.get("richtung", "ER"),
            client_name=client,
        )
        self.controller.db.log_audit(
            "rule_added",
            f"Vorschlag übernommen: {data['lieferant']} ({data.get('richtung', 'ER')}) -> {data['konto_code']}",
            client_name=client,
        )
        self.scope_combo.setCurrentIndex(1)
        self.refresh_rules()

    def open_konto_picker_for_rule(self):
        client = self._active_client()
        if not client:
            QMessageBox.information(self, "Konto-Picker", "Bitte wähle zuerst links einen Kunden aus.")
            return
        dlg = KontoPickerDialog(
            parent=self,
            client_name=client,
            current_konto=self.rule_konto_edit.text().strip(),
            typ="BEIDE",
            base_dir=self.controller.base_dir,
        )
        if dlg.exec():
            selected = strip_konto_display_name(dlg.get_selected_konto())
            if selected:
                self.rule_konto_edit.setText(selected)

    def add_rule_from_form(self):
        is_client_scope = self.scope_combo.currentData() == "client"
        target_client = self._active_client() if is_client_scope else None
        if is_client_scope and not target_client:
            QMessageBox.warning(self, "Kein Kunde", "Bitte wähle zuerst einen Kunden aus oder wechsle auf Global.")
            return

        lief = self.rule_lief_edit.text().strip()
        stich = self.rule_stich_edit.text().strip()
        nat = self.rule_natura_combo.currentText().strip()
        richtung = normalize_richtung(self.rule_richtung_combo.currentText())
        fzg = self.rule_fahrzeug_combo.currentText().strip().upper()
        konto = strip_konto_display_name(self.rule_konto_edit.text().strip())

        if not konto or (not lief and not stich and not nat):
            QMessageBox.warning(
                self,
                "Unvollständige Regel",
                "Bitte mindestens ein Konto sowie Lieferant, Stichwort oder Natura-Code angeben.",
            )
            return

        # Kontenplan-Plausibilitätscheck (bei aktivem Kunden)
        check_client = target_client or self._active_client()
        if check_client:
            valid = _get_client_valid_konten(self.controller, check_client, richtung)
            if valid and konto.replace(" ", "").upper() not in valid:
                ans = QMessageBox.question(
                    self,
                    "Konto nicht im Kontenplan",
                    f"Das Konto '{konto}' existiert nicht im {richtung}-Kontenplan von '{check_client}'.\n\nTrotzdem speichern?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return

        rid = self.controller.db.add_rule(
            konto_code=konto,
            lieferant=lief,
            suchbegriff=stich,
            natura_code=nat,
            richtung=richtung,
            fahrzeugtyp=fzg,
            client_name=target_client,
        )
        if rid is None:
            QMessageBox.warning(self, "Fehler", "Regel konnte nicht gespeichert werden.")
            return

        scope_lbl = target_client or "Global"
        self.controller.db.log_audit(
            "rule_added",
            f"[{scope_lbl}] {lief} | {stich} | {nat} | {richtung} | {fzg} -> {konto}",
            client_name=target_client,
        )
        self.rule_lief_edit.clear()
        self.rule_stich_edit.clear()
        self.rule_natura_combo.setCurrentIndex(0)
        self.rule_richtung_combo.setCurrentIndex(0)
        self.rule_fahrzeug_combo.setCurrentIndex(0)
        self.rule_konto_edit.clear()
        self.refresh_rules()

    def edit_selected_rule(self):
        row = self.rules_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Hinweis", "Bitte zuerst eine Regel in der Tabelle auswählen.")
            return
        item = self.rules_table.item(row, 0)
        rule_data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(rule_data, dict):
            return
        dlg = RuleEditDialog(
            parent=self,
            controller=self.controller,
            client_name=self._active_client(),
            initial_data=rule_data,
            allow_scope_choice=False,
            is_edit=True,
        )
        if dlg.exec():
            updated = dlg.get_data()
            ok = self.controller.db.update_rule(
                rule_id=int(rule_data["id"]),
                konto_code=updated["konto_code"],
                lieferant=updated["lieferant"],
                suchbegriff=updated["suchbegriff"],
                natura_code=updated["natura_code"],
                richtung=updated["richtung"],
                fahrzeugtyp=updated["fahrzeugtyp"],
            )
            if ok:
                self.controller.db.log_audit(
                    "rule_updated",
                    f"Regel-ID {rule_data['id']} geändert -> {updated['konto_code']}",
                    client_name=self._selected_rules_scope_client(),
                )
                self.refresh_rules()

    def delete_selected_rule(self):
        row = self.rules_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Hinweis", "Bitte zuerst eine Regel in der Tabelle auswählen.")
            return
        item = self.rules_table.item(row, 0)
        rule_data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(rule_data, dict):
            return
        rule_id = rule_data["id"]
        self.controller.db.delete_rule(int(rule_id))
        target_client = self._selected_rules_scope_client()
        self.controller.db.log_audit("rule_deleted", f"Regel-ID {rule_id} gelöscht", client_name=target_client)
        self.refresh_rules()

    def load_starter_rules(self):
        is_client_scope = self.scope_combo.currentData() == "client"
        target_client = self._active_client() if is_client_scope else None
        if is_client_scope and not target_client:
            QMessageBox.warning(self, "Kein Kunde", "Bitte zuerst einen Kunden auswählen oder auf Global wechseln.")
            return
        valid_er = list(_get_client_valid_konten(self.controller, self._active_client(), "ER")) or None
        valid_ar = list(_get_client_valid_konten(self.controller, self._active_client(), "AR")) or None
        added, skipped = self.controller.db.seed_starter_rules(
            client_name=target_client,
            valid_er_konten=valid_er,
            valid_ar_konten=valid_ar,
        )
        self.controller.db.log_audit(
            "starter_rules_loaded",
            f"{added} Starter-Regeln geladen ({skipped} übersprungen)",
            client_name=target_client,
        )
        self.refresh_rules()
        QMessageBox.information(
            self,
            "Starter-Regeln",
            f"{added} Standardregeln hinzugefügt ({skipped} Dubletten übersprungen).",
        )

    def import_rules_excel(self):
        is_client_scope = self.scope_combo.currentData() == "client"
        target_client = self._active_client() if is_client_scope else None
        if is_client_scope and not target_client:
            QMessageBox.warning(self, "Kein Kunde", "Bitte zuerst einen Kunden auswählen.")
            return
        path, _ = QFileDialog.getOpenFileName(self, "Regeln (Excel) importieren", "", "Excel (*.xlsx *.xls)")
        if not path:
            return

        msg = QMessageBox(self)
        msg.setWindowTitle("Import-Modus wählen")
        msg.setText(
            "Wie sollen die Regeln aus der Excel-Datei übernommen werden?\n\n"
            "• Hinzufügen: behält bestehende Regeln und überspringt Dubletten.\n"
            "• Alle ersetzen: löscht alle bisherigen Regeln in diesem Bereich!"
        )
        btn_append = msg.addButton("Hinzufügen (empfohlen)", QMessageBox.ButtonRole.AcceptRole)
        btn_replace = msg.addButton("Alle ersetzen", QMessageBox.ButtonRole.DestructiveRole)
        btn_cancel = msg.addButton("Abbrechen", QMessageBox.ButtonRole.RejectRole)
        msg.exec()

        clicked = msg.clickedButton()
        if clicked == btn_cancel:
            return
        mode = "replace" if clicked == btn_replace else "append"

        added, skipped = import_excel_rules_to_db(self.controller.db, path, client_name=target_client, mode=mode)
        self.controller.db.log_audit(
            "rules_imported",
            f"Modus={mode}: {added} übernommen, {skipped} übersprungen ({os.path.basename(path)})",
            client_name=target_client,
        )
        self.refresh_rules()
        QMessageBox.information(
            self,
            "Import abgeschlossen",
            f"{added} Regel(n) übernommen ({skipped} übersprungen).",
        )

    def export_rules_excel(self):
        target_client = self._selected_rules_scope_client()
        default_name = f"{target_client}_KontenRegeln.xlsx" if target_client else "Globale_KontenRegeln.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, "Regeln exportieren", default_name, "Excel (*.xlsx)")
        if not path:
            return
        count = export_rules_to_excel(self.controller.db, path, client_name=target_client)
        QMessageBox.information(self, "Export erfolgreich", f"{count} Regeln exportiert nach:\n{path}")

    # ------------------------------------------------------------------
    # TAB 2: FAHRZEUGE (TARGA)
    # ------------------------------------------------------------------
    def _build_vehicles_tab(self):
        layout = QVBoxLayout(self.tab_vehicles)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(10)

        toolbar = QHBoxLayout()
        self.chk_only_unknown = QCheckBox("Nur UNBEKANNT anzeigen")
        self.chk_only_unknown.toggled.connect(self.refresh_vehicles)
        toolbar.addWidget(self.chk_only_unknown)
        self.lbl_vehicles_count = QLabel("")
        self.lbl_vehicles_count.setStyleSheet("color: #64748b;")
        toolbar.addWidget(self.lbl_vehicles_count)
        toolbar.addStretch()

        btn_imp = QPushButton("Excel-Import")
        btn_imp.clicked.connect(self.import_vehicles_excel)
        toolbar.addWidget(btn_imp)

        btn_exp = QPushButton("Excel-Export")
        btn_exp.clicked.connect(self.export_vehicles_excel)
        toolbar.addWidget(btn_exp)

        btn_del = QPushButton("Ausgewähltes löschen")
        btn_del.clicked.connect(self.delete_selected_vehicle)
        toolbar.addWidget(btn_del)
        layout.addLayout(toolbar)

        self.vehicles_table = QTableWidget()
        self.vehicles_table.setColumnCount(2)
        self.vehicles_table.setHorizontalHeaderLabels(["Kennzeichen (Targa)", "Fahrzeugtyp"])
        self.vehicles_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.vehicles_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.vehicles_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.vehicles_table.setAlternatingRowColors(True)
        self.vehicles_table.verticalHeader().setVisible(False)
        hdr = self.vehicles_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.vehicles_table, 1)

        add_card = QFrame()
        add_card.setObjectName("SettingsFrame")
        add_layout = QHBoxLayout(add_card)
        add_layout.setContentsMargins(12, 10, 12, 10)
        self.vehicle_kz_edit = QLineEdit()
        self.vehicle_kz_edit.setPlaceholderText("Kennzeichen (z. B. AB123CD)")
        add_layout.addWidget(self.vehicle_kz_edit, 2)
        self.vehicle_typ_combo = QComboBox()
        self.vehicle_typ_combo.addItems(VEHICLE_TYPES)
        self.vehicle_typ_combo.setCurrentText("PKW")
        add_layout.addWidget(self.vehicle_typ_combo, 1)
        btn_add_v = QPushButton("Fahrzeug speichern")
        btn_add_v.setObjectName("PrimaryBtn")
        btn_add_v.clicked.connect(self.add_vehicle_from_form)
        add_layout.addWidget(btn_add_v)
        layout.addWidget(add_card)

    def refresh_vehicles(self):
        all_vehicles = self.controller.db.get_all_vehicles()
        only_unknown = self.chk_only_unknown.isChecked()
        items = [
            (kz, typ)
            for kz, typ in sorted(all_vehicles.items())
            if not only_unknown or typ.strip().upper() == "UNBEKANNT"
        ]
        self.lbl_vehicles_count.setText(f"{len(items)} von {len(all_vehicles)} Fahrzeugen")
        self.vehicles_table.setRowCount(len(items))
        for row, (kz, typ) in enumerate(items):
            kz_item = QTableWidgetItem(kz)
            kz_item.setFont(ui_font(bold=True))
            self.vehicles_table.setItem(row, 0, kz_item)

            combo = QComboBox()
            combo.addItems(VEHICLE_TYPES)
            if typ and combo.findText(typ) < 0:
                combo.addItem(typ)
            combo.setCurrentText(typ or "UNBEKANNT")
            combo.currentTextChanged.connect(lambda new_typ, plate=kz: self._on_vehicle_type_changed(plate, new_typ))
            self.vehicles_table.setCellWidget(row, 1, combo)

    def _on_vehicle_type_changed(self, kennzeichen: str, new_typ: str):
        self.controller.db.upsert_vehicles({kennzeichen: new_typ})
        if self.chk_only_unknown.isChecked() and new_typ.upper() != "UNBEKANNT":
            self.refresh_vehicles()

    def add_vehicle_from_form(self):
        kz = self.vehicle_kz_edit.text().strip().upper().replace(" ", "")
        typ = self.vehicle_typ_combo.currentText().strip() or "UNBEKANNT"
        if not kz:
            QMessageBox.warning(self, "Hinweis", "Bitte ein Kennzeichen eingeben.")
            return
        self.controller.db.upsert_vehicles({kz: typ})
        self.controller.db.log_audit("vehicle_saved", f"{kz} -> {typ}")
        self.vehicle_kz_edit.clear()
        self.refresh_vehicles()

    def delete_selected_vehicle(self):
        row = self.vehicles_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Hinweis", "Bitte zuerst ein Fahrzeug auswählen.")
            return
        kz_item = self.vehicles_table.item(row, 0)
        if not kz_item:
            return
        kz = kz_item.text().strip()
        self.controller.db.delete_vehicle(kz)
        self.controller.db.log_audit("vehicle_deleted", f"{kz} entfernt")
        self.refresh_vehicles()

    def import_vehicles_excel(self):
        path, _ = QFileDialog.getOpenFileName(self, "Fahrzeugliste (Excel) importieren", "", "Excel (*.xlsx *.xls)")
        if not path:
            return
        count = import_targa_excel_to_db(self.controller.db, path)
        self.controller.db.log_audit("vehicles_imported", f"{count} Fahrzeuge aus {os.path.basename(path)}")
        self.refresh_vehicles()
        QMessageBox.information(self, "Import erfolgreich", f"{count} Fahrzeuge wurden übernommen.")

    def export_vehicles_excel(self):
        path, _ = QFileDialog.getSaveFileName(self, "Fahrzeugliste exportieren", "TargaListe.xlsx", "Excel (*.xlsx)")
        if not path:
            return
        count = export_targa_db_to_excel(self.controller.db, path)
        QMessageBox.information(self, "Export erfolgreich", f"{count} Fahrzeuge exportiert nach:\n{path}")

    # ------------------------------------------------------------------
    # TAB 3: B.POINT MWST-CODES (COD. IVA)
    # ------------------------------------------------------------------
    def _build_bpoint_tab(self):
        layout = QVBoxLayout(self.tab_bpoint)
        layout.setContentsMargins(15, 15, 15, 15)
        layout.setSpacing(10)

        top_bar = QHBoxLayout()
        self.chk_bpoint_enabled = QCheckBox("Automatischen B.Point-CSV-Export bei 'Buchung erstellen' aktivieren")
        self.chk_bpoint_enabled.setChecked(bool(self.config_manager.get("bpoint_export_enabled", True)))
        self.chk_bpoint_enabled.toggled.connect(self._on_bpoint_toggle)
        top_bar.addWidget(self.chk_bpoint_enabled)
        top_bar.addStretch()

        btn_del = QPushButton("Ausgewähltes Mapping löschen")
        btn_del.clicked.connect(self.delete_selected_iva_mapping)
        top_bar.addWidget(btn_del)
        layout.addLayout(top_bar)

        lbl_info = QLabel(
            "Ordnet FatturaPA-Steuersätze (AliquotaIVA + Natura) den jeweiligen B.Point-Steuercodes (Cod. IVA) zu. "
            "Exportformat: Semikolon (;), cp1252, Dezimalkomma, Datum TT/MM/JJJJ."
        )
        lbl_info.setStyleSheet("color: #64748b;")
        lbl_info.setWordWrap(True)
        layout.addWidget(lbl_info)

        self.bpoint_table = QTableWidget()
        self.bpoint_table.setColumnCount(4)
        self.bpoint_table.setHorizontalHeaderLabels(["MwSt-Satz (%)", "Natura-Code", "B.Point Cod. IVA", "Beschreibung"])
        self.bpoint_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.bpoint_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.bpoint_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.bpoint_table.setAlternatingRowColors(True)
        self.bpoint_table.verticalHeader().setVisible(False)
        hdr = self.bpoint_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.bpoint_table, 1)

        add_card = QFrame()
        add_card.setObjectName("SettingsFrame")
        add_layout = QHBoxLayout(add_card)
        add_layout.setContentsMargins(12, 10, 12, 10)
        add_layout.setSpacing(8)

        add_layout.addWidget(QLabel("MwSt %:"))
        self.iva_rate_spin = QDoubleSpinBox()
        self.iva_rate_spin.setRange(0.0, 100.0)
        self.iva_rate_spin.setDecimals(2)
        self.iva_rate_spin.setValue(22.0)
        self.iva_rate_spin.setFixedWidth(80)
        add_layout.addWidget(self.iva_rate_spin)

        self.iva_natura_combo = QComboBox()
        self.iva_natura_combo.addItems(NATURA_OPTIONS)
        self.iva_natura_combo.setMinimumWidth(85)
        add_layout.addWidget(self.iva_natura_combo)

        self.iva_bp_code_edit = QLineEdit()
        self.iva_bp_code_edit.setPlaceholderText("B.Point Code (z. B. 22, RC67, NI8)")
        add_layout.addWidget(self.iva_bp_code_edit, 1)

        self.iva_desc_edit = QLineEdit()
        self.iva_desc_edit.setPlaceholderText("Beschreibung (optional)")
        add_layout.addWidget(self.iva_desc_edit, 2)

        btn_save_iva = QPushButton("Mapping speichern")
        btn_save_iva.setObjectName("PrimaryBtn")
        btn_save_iva.clicked.connect(self.save_iva_mapping)
        add_layout.addWidget(btn_save_iva)
        layout.addWidget(add_card)

    def _on_bpoint_toggle(self, checked: bool):
        self.config_manager.set("bpoint_export_enabled", bool(checked))
        main_win = self.window()
        sf = getattr(main_win, "settings_frame", None)
        chk = getattr(sf, "bpoint_export_check", None) if sf is not None else None
        if chk is not None:
            chk.blockSignals(True)
            chk.setChecked(bool(checked))
            chk.blockSignals(False)

    def refresh_bpoint(self):
        self.chk_bpoint_enabled.blockSignals(True)
        self.chk_bpoint_enabled.setChecked(bool(self.config_manager.get("bpoint_export_enabled", True)))
        self.chk_bpoint_enabled.blockSignals(False)

        rows = self.controller.db.list_bpoint_iva_mappings()
        self.bpoint_table.setRowCount(len(rows))
        for idx, m in enumerate(rows):
            rate_item = QTableWidgetItem(m.get("mwst_rate", ""))
            rate_item.setData(Qt.ItemDataRole.UserRole, m["id"])
            self.bpoint_table.setItem(idx, 0, rate_item)
            self.bpoint_table.setItem(idx, 1, QTableWidgetItem(m.get("natura_code", "")))
            code_item = QTableWidgetItem(m.get("bpoint_code", ""))
            code_item.setFont(ui_font(bold=True))
            self.bpoint_table.setItem(idx, 2, code_item)
            self.bpoint_table.setItem(idx, 3, QTableWidgetItem(m.get("description", "")))

    def save_iva_mapping(self):
        code = self.iva_bp_code_edit.text().strip().upper()
        if not code:
            QMessageBox.warning(self, "Hinweis", "Bitte einen B.Point-Steuercode eingeben.")
            return
        rate = float(self.iva_rate_spin.value())
        natura = self.iva_natura_combo.currentText().strip()
        desc = self.iva_desc_edit.text().strip()
        self.controller.db.upsert_bpoint_iva_mapping(rate, natura, code, desc)
        self.controller.db.log_audit("bpoint_iva_updated", f"{rate:.2f}% / {natura or '-'} -> {code}")
        self.iva_bp_code_edit.clear()
        self.iva_desc_edit.clear()
        self.refresh_bpoint()

    def delete_selected_iva_mapping(self):
        row = self.bpoint_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Hinweis", "Bitte zuerst ein Mapping auswählen.")
            return
        item = self.bpoint_table.item(row, 0)
        mapping_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        if mapping_id is None:
            return
        self.controller.db.delete_bpoint_iva_mapping(int(mapping_id))
        self.refresh_bpoint()

    def refresh_all(self):
        self.refresh_rules()
        self.refresh_vehicles()
        self.refresh_bpoint()
