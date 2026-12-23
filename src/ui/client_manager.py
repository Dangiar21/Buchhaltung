import os
from PyQt6.QtCore import Qt
import qtawesome as qta
from src.ui.theme import ui_font
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class ClientManager:
    def __init__(self, parent, controller, config_manager, on_client_selected):
        self.parent = parent
        self.controller = controller
        self.config_manager = config_manager
        self.on_client_selected = on_client_selected
        self.all_clients = []
        self.current_client = None

    def open_new_client_dialog(self, edit_client_name=None):
        is_edit = edit_client_name is not None
        dialog = QDialog(self.parent)
        dialog.setWindowTitle("Kunde bearbeiten" if is_edit else "Neuer Kunde")
        dialog.resize(560, 670)
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 20, 20, 20)

        lbl_title = QLabel(f"Kunde '{edit_client_name}' bearbeiten" if is_edit else "Neuen Kunden anlegen")
        lbl_title.setFont(ui_font(18, bold=True))
        layout.addWidget(lbl_title)

        tabview = QTabWidget()
        layout.addWidget(tabview)

        # Tab 1: Basis & KI
        tab1 = QWidget()
        form1 = QFormLayout(tab1)
        form1.setContentsMargins(20, 20, 20, 20)

        name_entry = QLineEdit()
        if is_edit:
            name_row = QHBoxLayout()
            name_row.addWidget(name_entry, stretch=1)
            btn_rename = QPushButton(" Umbenennen...")
            btn_rename.setIcon(qta.icon("fa5s.pen", color="#475569"))
            name_row.addWidget(btn_rename)
            form1.addRow("Firmenname (Ordnername) *", name_row)
        else:
            btn_rename = None
            form1.addRow("Firmenname (Ordnername) *", name_entry)

        forma_combo = QComboBox()
        forma_combo.addItems(["Srl", "SpA", "Snc", "Sas", "Ditta Individuale", "Libero Professionista", "Altro"])
        forma_combo.setCurrentText("Srl")
        form1.addRow("Rechtsform", forma_combo)

        template_combo = QComboBox()
        if not is_edit:
            available_templates = self.controller.get_available_templates()
            template_combo.addItems(available_templates)
            if "Codice_Civile_2424" in available_templates:
                template_combo.setCurrentText("Codice_Civile_2424")
            elif available_templates:
                template_combo.setCurrentIndex(0)

            from src.ui.kontenplan_editor import KontenplanEditorDialog

            def preview_selected_template():
                cur_tmpl = template_combo.currentText()
                if not cur_tmpl:
                    return
                dlg_typ = QDialog(dialog)
                dlg_typ.setWindowTitle(f"Vorlage '{cur_tmpl}' ansehen")
                dl = QVBoxLayout(dlg_typ)
                dl.addWidget(QLabel(f"Welchen Teil der Vorlage <b>'{cur_tmpl}'</b> möchten Sie prüfen/bearbeiten?"))
                btn_h = QHBoxLayout()
                b_er = QPushButton("Eingangsrechnungen (ER)")
                b_ar = QPushButton("Ausgangsrechnungen (AR)")
                btn_h.addWidget(b_er)
                btn_h.addWidget(b_ar)
                dl.addLayout(btn_h)

                def open_t(typ):
                    dlg_typ.accept()
                    ed = KontenplanEditorDialog(
                        parent=dialog,
                        file_path=self.controller.get_template_path(cur_tmpl, typ),
                        client_name=f"Vorlage: {cur_tmpl}",
                        typ=typ,
                    )
                    ed.exec()

                b_er.clicked.connect(lambda: open_t("ER"))
                b_ar.clicked.connect(lambda: open_t("AR"))
                dlg_typ.exec()

            tmpl_row = QHBoxLayout()
            tmpl_row.addWidget(template_combo, stretch=1)
            btn_view_tmpl = QPushButton(" Vorlage prüfen")
            btn_view_tmpl.setIcon(qta.icon("fa5s.search", color="#475569"))
            btn_view_tmpl.clicked.connect(preview_selected_template)
            tmpl_row.addWidget(btn_view_tmpl)
            form1.addRow("Kontenplan Vorlage (ER & AR)", tmpl_row)
        else:
            from src.ui.kontenplan_editor import KontenplanEditorDialog

            def open_editor(typ):
                client_dir = self.controller.get_client_dir(edit_client_name)
                file_path = os.path.join(client_dir, "Nutzerdaten", f"{typ}_Kontenplan.txt")
                KontenplanEditorDialog(
                    parent=dialog,
                    file_path=file_path,
                    client_name=edit_client_name,
                    typ=typ,
                ).exec()

            btn_layout = QHBoxLayout()
            btn_edit_er = QPushButton("ER-Kontenplan bearbeiten")
            btn_edit_er.clicked.connect(lambda: open_editor("ER"))
            btn_layout.addWidget(btn_edit_er)
            btn_edit_ar = QPushButton("AR-Kontenplan bearbeiten")
            btn_edit_ar.clicked.connect(lambda: open_editor("AR"))
            btn_layout.addWidget(btn_edit_ar)
            form1.addRow("", btn_layout)

        desc_text = QTextEdit()
        desc_text.setFixedHeight(150)
        desc_text.setPlaceholderText("z. B. Metzgerei, Baugewerbe, IT-Beratung – wird zur besseren Kontierung an das KI-Modell übergeben.")
        form1.addRow("Beschreibung\n(Wichtig für KI)", desc_text)
        tabview.addTab(tab1, "Basis & KI")

        # Tab 2: Steuerdaten
        tab2 = QWidget()
        form2 = QFormLayout(tab2)
        form2.setContentsMargins(20, 20, 20, 20)
        piva_entry = QLineEdit()
        piva_entry.setPlaceholderText("11 Ziffern inkl. Prüfziffer (optional mit IT)")
        form2.addRow("Partita IVA (MwSt.-Nr.)", piva_entry)
        cf_entry = QLineEdit()
        cf_entry.setPlaceholderText("16 Zeichen (Prüfzeichen) oder 11 Ziffern")
        form2.addRow("Codice Fiscale", cf_entry)
        tabview.addTab(tab2, "Steuerdaten")

        # Tab 3: Buchhaltung
        tab3 = QWidget()
        form3 = QFormLayout(tab3)
        form3.setContentsMargins(20, 20, 20, 20)
        regime_combo = QComboBox()
        regime_combo.addItems(["Ordinaria", "Semplificata", "Forfettario"])
        form3.addRow("Regime Contabile", regime_combo)
        liq_combo = QComboBox()
        liq_combo.addItems(["Mensile", "Trimestrale"])
        form3.addRow("Liquidazione IVA", liq_combo)
        tabview.addTab(tab3, "Buchhaltung")

        # Tab 4: Kontakt
        tab4 = QWidget()
        form4 = QFormLayout(tab4)
        form4.setContentsMargins(20, 20, 20, 20)
        addr_entry = QLineEdit()
        form4.addRow("Adresse (Sede Legale)", addr_entry)
        pec_entry = QLineEdit()
        form4.addRow("PEC", pec_entry)
        sdi_entry = QLineEdit()
        sdi_entry.setPlaceholderText("7 Zeichen, z. B. 0000000")
        form4.addRow("Codice Destinatario (SDI)", sdi_entry)
        iban_entry = QLineEdit()
        iban_entry.setPlaceholderText("z. B. IT60X0542811101000000123456")
        form4.addRow("IBAN", iban_entry)
        tabview.addTab(tab4, "Kontakt")

        if is_edit:
            name_entry.setText(edit_client_name)
            name_entry.setEnabled(False)
            data = self.controller.get_client_data(edit_client_name)
            if data:
                if data.get("Rechtsform"):
                    rf = str(data["Rechtsform"]).strip()
                    idx_rf = forma_combo.findText(rf, Qt.MatchFlag.MatchFixedString)
                    if idx_rf >= 0:
                        forma_combo.setCurrentIndex(idx_rf)
                    else:
                        forma_combo.setCurrentText(rf)
                if data.get("Beschreibung"):
                    desc_text.setPlainText(data["Beschreibung"])
                if data.get("Partita_IVA"):
                    piva_entry.setText(data["Partita_IVA"])
                if data.get("Codice_Fiscale"):
                    cf_entry.setText(data["Codice_Fiscale"])
                if data.get("Regime_Contabile"):
                    regime_combo.setCurrentText(data["Regime_Contabile"])
                if data.get("Liquidazione_IVA"):
                    liq_combo.setCurrentText(data["Liquidazione_IVA"])
                if data.get("Adresse"):
                    addr_entry.setText(data["Adresse"])
                if data.get("PEC"):
                    pec_entry.setText(data["PEC"])
                if data.get("SDI"):
                    sdi_entry.setText(data["SDI"])
                if data.get("IBAN"):
                    iban_entry.setText(data["IBAN"])

        error_label = QLabel("")
        error_label.setStyleSheet("color: #dc2626; font-weight: bold;")
        error_label.setWordWrap(True)
        layout.addWidget(error_label)

        def save_client():
            error_label.setText("")
            name_raw = name_entry.text().strip()
            if not name_raw:
                error_label.setText("Fehler: Firmenname darf nicht leer sein!")
                return
            client_data = {
                "Kundenname": name_raw,
                "Rechtsform": forma_combo.currentText(),
                "Beschreibung": desc_text.toPlainText().strip(),
                "Partita_IVA": piva_entry.text().strip(),
                "Codice_Fiscale": cf_entry.text().strip(),
                "Regime_Contabile": regime_combo.currentText(),
                "Liquidazione_IVA": liq_combo.currentText(),
                "Adresse": addr_entry.text().strip(),
                "PEC": pec_entry.text().strip(),
                "SDI": sdi_entry.text().strip(),
                "IBAN": iban_entry.text().strip(),
            }
            template_name = template_combo.currentText() if not is_edit else None
            success, msg = self.controller.save_client(name_raw, is_edit, client_data, template_name)
            if success:
                self.on_client_selected(msg)
                dialog.accept()
            else:
                error_label.setText(f"Fehler: {msg}")

        btn_save = QPushButton("Speichern")
        btn_save.setObjectName("PrimaryBtn")
        btn_save.setMinimumHeight(40)
        btn_save.clicked.connect(save_client)
        layout.addWidget(btn_save)

        if is_edit:
            def rename_client():
                new_name, ok = QInputDialog.getText(
                    dialog, "Kunde umbenennen", f"Neuer Name für '{edit_client_name}':", text=edit_client_name
                )
                if ok and new_name.strip() and new_name.strip() != edit_client_name:
                    success, res = self.controller.rename_client(edit_client_name, new_name.strip())
                    if success:
                        if hasattr(self.parent, "refresh_clients"):
                            self.parent.refresh_clients()
                        self.on_client_selected(res)
                        dialog.accept()
                    else:
                        QMessageBox.warning(dialog, "Fehler", str(res))

            def delete_client():
                reply = QMessageBox.warning(
                    dialog,
                    "Kunde löschen?",
                    f"Möchtest du den Kunden '{edit_client_name}' wirklich aus der Datenbank entfernen?\n"
                    "Zugehörige Regeln und KI-Cache-Einträge werden per CASCADE mitgelöscht.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
                del_files_reply = QMessageBox.question(
                    dialog,
                    "Ordner ebenfalls löschen?",
                    f"Soll auch der Ordner 'Kunden/{edit_client_name}' (inkl. Rechnungen & Excel-Dateien) gelöscht werden?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                success, res = self.controller.delete_client(
                    edit_client_name, delete_files=(del_files_reply == QMessageBox.StandardButton.Yes)
                )
                if success:
                    if hasattr(self.parent, "refresh_clients"):
                        self.parent.refresh_clients()
                    dialog.accept()
                else:
                    QMessageBox.warning(dialog, "Fehler", str(res))

            if btn_rename is not None:
                btn_rename.clicked.connect(rename_client)

            mgmt_row = QHBoxLayout()
            mgmt_row.addStretch()
            btn_delete = QPushButton(" Kunde löschen")
            btn_delete.setIcon(qta.icon("fa5s.trash-alt", color="#ffffff"))
            btn_delete.setObjectName("DangerBtn")
            btn_delete.clicked.connect(delete_client)
            mgmt_row.addWidget(btn_delete)
            layout.addLayout(mgmt_row)

        dialog.exec()
