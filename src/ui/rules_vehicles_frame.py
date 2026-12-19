import logging
import os
from typing import Callable, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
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

from src.core.rules_engine import (
    assign_account,
    export_rules_to_excel,
    export_targa_db_to_excel,
    import_excel_rules_to_db,
    import_targa_excel_to_db,
)
from src.core.text_utils import strip_konto_display_name
from src.ui.konto_picker import KontoPickerDialog
from src.ui.theme import ui_font

logger = logging.getLogger(__name__)

NATURA_OPTIONS = ["", "N1", "N2.1", "N2.2", "N3.1", "N3.2", "N4", "N5", "N6", "N6.7", "N7"]
VEHICLE_TYPES = ["UNBEKANNT", "PKW", "LKW", "Transporter", "Traktor", "Motorrad", "Bagger", "Sonstiges"]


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

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(30, 25, 30, 25)
        self.main_layout.setSpacing(14)

        title = QLabel("Regeln, Fahrzeuge & B.Point")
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

        # Toolbar: Geltungsbereich & Excel Import/Export
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("<b>Geltungsbereich:</b>"))
        self.scope_combo = QComboBox()
        self.scope_combo.addItem("Globale Regeln (alle Kunden)", "global")
        self.scope_combo.addItem("Aktiver Kunde", "client")
        self.scope_combo.currentIndexChanged.connect(self.refresh_rules)
        toolbar.addWidget(self.scope_combo)

        self.lbl_rules_scope_info = QLabel("")
        self.lbl_rules_scope_info.setStyleSheet("color: #64748b;")
        toolbar.addWidget(self.lbl_rules_scope_info)
        toolbar.addStretch()

        self.btn_rules_import = QPushButton("Excel-Import")
        self.btn_rules_import.clicked.connect(self.import_rules_excel)
        toolbar.addWidget(self.btn_rules_import)

        self.btn_rules_export = QPushButton("Excel-Export")
        self.btn_rules_export.clicked.connect(self.export_rules_excel)
        toolbar.addWidget(self.btn_rules_export)

        self.btn_delete_rule = QPushButton("Ausgewählte Regel löschen")
        self.btn_delete_rule.clicked.connect(self.delete_selected_rule)
        toolbar.addWidget(self.btn_delete_rule)
        layout.addLayout(toolbar)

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

        # Regel-Tabelle
        self.rules_table = QTableWidget()
        self.rules_table.setColumnCount(6)
        self.rules_table.setHorizontalHeaderLabels(["ID", "Lieferant / MwSt-Nr", "Stichwort", "Natura", "Konto", "Priorität"])
        self.rules_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.rules_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.rules_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.rules_table.setAlternatingRowColors(True)
        self.rules_table.verticalHeader().setVisible(False)
        hdr = self.rules_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.rules_table, 1)

        # Neue Regel hinzufügen
        add_card = QFrame()
        add_card.setObjectName("SettingsFrame")
        add_layout = QHBoxLayout(add_card)
        add_layout.setContentsMargins(12, 10, 12, 10)
        add_layout.setSpacing(8)

        self.rule_lief_edit = QLineEdit()
        self.rule_lief_edit.setPlaceholderText("Lieferant oder MwSt-Nr")
        add_layout.addWidget(self.rule_lief_edit, 2)

        self.rule_stich_edit = QLineEdit()
        self.rule_stich_edit.setPlaceholderText("Stichwort in Beschreibung")
        add_layout.addWidget(self.rule_stich_edit, 2)

        self.rule_natura_combo = QComboBox()
        self.rule_natura_combo.addItems(NATURA_OPTIONS)
        self.rule_natura_combo.setToolTip("Optionaler Natura-Code (z. B. N6.7)")
        self.rule_natura_combo.setMinimumWidth(85)
        add_layout.addWidget(self.rule_natura_combo)

        self.rule_konto_edit = QLineEdit()
        self.rule_konto_edit.setPlaceholderText("Konto (z. B. 104 / 810001)")
        add_layout.addWidget(self.rule_konto_edit, 2)

        self.btn_pick_konto = QPushButton("Konto...")
        self.btn_pick_konto.clicked.connect(self.open_konto_picker_for_rule)
        add_layout.addWidget(self.btn_pick_konto)

        self.btn_add_rule = QPushButton("Regel hinzufügen")
        self.btn_add_rule.setObjectName("PrimaryBtn")
        self.btn_add_rule.clicked.connect(self.add_rule_from_form)
        add_layout.addWidget(self.btn_add_rule)
        layout.addWidget(add_card)

        # Live-Regeltester
        test_card = QFrame()
        test_card.setObjectName("SettingsFrame")
        test_layout = QHBoxLayout(test_card)
        test_layout.setContentsMargins(12, 8, 12, 8)
        test_layout.setSpacing(8)
        test_layout.addWidget(QLabel("<b>Live-Tester:</b>"))
        self.test_lief_edit = QLineEdit()
        self.test_lief_edit.setPlaceholderText("Lieferant")
        test_layout.addWidget(self.test_lief_edit, 2)
        self.test_desc_edit = QLineEdit()
        self.test_desc_edit.setPlaceholderText("Positionsbeschreibung")
        test_layout.addWidget(self.test_desc_edit, 3)
        self.test_natura_combo = QComboBox()
        self.test_natura_combo.addItems(NATURA_OPTIONS)
        self.test_natura_combo.setMinimumWidth(80)
        test_layout.addWidget(self.test_natura_combo)
        self.btn_test_rule = QPushButton("Prüfen")
        self.btn_test_rule.clicked.connect(self.run_live_rule_test)
        test_layout.addWidget(self.btn_test_rule)
        self.lbl_test_result = QLabel("Ergebnis: -")
        self.lbl_test_result.setMinimumWidth(140)
        self.lbl_test_result.setStyleSheet("font-weight: bold;")
        test_layout.addWidget(self.lbl_test_result)
        layout.addWidget(test_card)

    def refresh_rules(self):
        client = self._active_client()
        self.scope_combo.setItemText(1, f"Aktiver Kunde ({client})" if client else "Aktiver Kunde (keiner gewählt)")

        is_client_scope = self.scope_combo.currentData() == "client"
        if is_client_scope and not client:
            self.rules_table.setRowCount(0)
            self.lbl_rules_scope_info.setText("Bitte zuerst einen Kunden auswählen.")
            self.suggestions_bar.setVisible(False)
            return

        target_client = client if is_client_scope else None
        rules = self.controller.db.list_rules(target_client)
        self.lbl_rules_scope_info.setText(f"{len(rules)} Regeln")
        self.rules_table.setRowCount(len(rules))
        for row, r in enumerate(rules):
            id_item = QTableWidgetItem(str(r["id"]))
            id_item.setData(Qt.ItemDataRole.UserRole, r["id"])
            self.rules_table.setItem(row, 0, id_item)
            self.rules_table.setItem(row, 1, QTableWidgetItem(r.get("lieferant", "")))
            self.rules_table.setItem(row, 2, QTableWidgetItem(r.get("suchbegriff", "")))
            self.rules_table.setItem(row, 3, QTableWidgetItem(r.get("natura_code", "")))
            k_item = QTableWidgetItem(r.get("konto_code", ""))
            k_item.setFont(ui_font(bold=True))
            self.rules_table.setItem(row, 4, k_item)
            self.rules_table.setItem(row, 5, QTableWidgetItem(str(r.get("prioritaet", ""))))

        self._refresh_rule_suggestions(client)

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
            f"<b>Auto-Regelvorschläge ({len(suggestions)}):</b> Wiederkehrend bestätigte Lieferanten für <b>{client}</b>"
        )
        self.suggestions_combo.clear()
        for s in suggestions:
            label = f"{s['lieferant']} -> {s['konto_code']} ({s['count']}x bestätigt)"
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
            client_name=client,
        )
        self.controller.db.log_audit(
            "rule_added",
            f"Vorschlag übernommen: {data['lieferant']} -> {data['konto_code']}",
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
        konto = strip_konto_display_name(self.rule_konto_edit.text().strip())

        if not konto or (not lief and not stich and not nat):
            QMessageBox.warning(
                self,
                "Unvollständige Regel",
                "Bitte mindestens ein Konto sowie Lieferant, Stichwort oder Natura-Code angeben.",
            )
            return

        rid = self.controller.db.add_rule(
            konto_code=konto,
            lieferant=lief,
            suchbegriff=stich,
            natura_code=nat,
            client_name=target_client,
        )
        if rid is None:
            QMessageBox.warning(self, "Fehler", "Regel konnte nicht gespeichert werden.")
            return

        scope_lbl = target_client or "Global"
        self.controller.db.log_audit(
            "rule_added",
            f"[{scope_lbl}] {lief} | {stich} | {nat} -> {konto}",
            client_name=target_client,
        )
        self.rule_lief_edit.clear()
        self.rule_stich_edit.clear()
        self.rule_natura_combo.setCurrentIndex(0)
        self.rule_konto_edit.clear()
        self.refresh_rules()

    def delete_selected_rule(self):
        row = self.rules_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Hinweis", "Bitte zuerst eine Regel in der Tabelle auswählen.")
            return
        item = self.rules_table.item(row, 0)
        rule_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        if rule_id is None:
            return
        self.controller.db.delete_rule(int(rule_id))
        target_client = self._selected_rules_scope_client()
        self.controller.db.log_audit("rule_deleted", f"Regel-ID {rule_id} gelöscht", client_name=target_client)
        self.refresh_rules()

    def import_rules_excel(self):
        is_client_scope = self.scope_combo.currentData() == "client"
        target_client = self._active_client() if is_client_scope else None
        if is_client_scope and not target_client:
            QMessageBox.warning(self, "Kein Kunde", "Bitte zuerst einen Kunden auswählen.")
            return
        path, _ = QFileDialog.getOpenFileName(self, "Regeln (Excel) importieren", "", "Excel (*.xlsx *.xls)")
        if not path:
            return
        count = import_excel_rules_to_db(self.controller.db, path, client_name=target_client)
        self.controller.db.log_audit(
            "rules_imported",
            f"{count} Regeln aus {os.path.basename(path)}",
            client_name=target_client,
        )
        self.refresh_rules()
        QMessageBox.information(self, "Import erfolgreich", f"{count} Regeln wurden übernommen.")

    def export_rules_excel(self):
        target_client = self._selected_rules_scope_client()
        default_name = f"{target_client}_KontenRegeln.xlsx" if target_client else "Globale_KontenRegeln.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, "Regeln exportieren", default_name, "Excel (*.xlsx)")
        if not path:
            return
        count = export_rules_to_excel(self.controller.db, path, client_name=target_client)
        QMessageBox.information(self, "Export erfolgreich", f"{count} Regeln exportiert nach:\n{path}")

    def run_live_rule_test(self):
        client = self._active_client()
        rules = self.controller.db.get_rules_for_client(client)
        lief = self.test_lief_edit.text().strip()
        desc = self.test_desc_edit.text().strip()
        nat = self.test_natura_combo.currentText().strip()
        konto, _ = assign_account(
            desc_norm=desc.upper(),
            desc=desc,
            supplier_name=lief,
            supplier_vat=lief,
            kunden_id="",
            rules=rules,
            natura=nat,
        )
        if konto == "???":
            self.lbl_test_result.setText("Ergebnis: Keine Regel (KI)")
            self.lbl_test_result.setStyleSheet("color: #d97706; font-weight: bold;")
        else:
            self.lbl_test_result.setText(f"Ergebnis: {konto}")
            self.lbl_test_result.setStyleSheet("color: #16a34a; font-weight: bold;")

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
