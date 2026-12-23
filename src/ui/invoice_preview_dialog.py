import os
from typing import Optional

from PyQt6.QtCore import Qt
from src.ui.theme import ui_font
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from src.core.sdi_parser import parse_sdi_xml


def _fmt_de(value: float, decimals: int = 2, signed: bool = False) -> str:
    fmt = f"{{:+,.{decimals}f}}" if signed else f"{{:,.{decimals}f}}"
    return fmt.format(float(value)).replace(",", "_").replace(".", ",").replace("_", ".")


class InvoicePreviewDialog(QDialog):
    """Vorschau-Dialog für einzelne FatturaPA XML/P7M-Dateien inkl. Summen-Plausibilitätscheck."""

    def __init__(self, parent=None, initial_path: Optional[str] = None, client_vat_id: str = ""):
        super().__init__(parent)
        self.client_vat_id = client_vat_id or ""
        self.setWindowTitle("Rechnungsvorschau (XML / P7M)")
        self.resize(980, 650)
        self.setAcceptDrops(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        top_row = QHBoxLayout()
        title = QLabel("Rechnungsvorschau (FatturaPA)")
        title.setFont(ui_font(16, bold=True))
        top_row.addWidget(title)
        top_row.addStretch()

        self.btn_open = QPushButton("XML / P7M öffnen...")
        self.btn_open.setObjectName("PrimaryBtn")
        self.btn_open.clicked.connect(self.browse_file)
        top_row.addWidget(self.btn_open)
        layout.addLayout(top_row)

        self.drop_hint_frame = QFrame()
        self.drop_hint_frame.setObjectName("DropZone")
        self.drop_hint_frame.setProperty("dragActive", "false")
        dh_layout = QHBoxLayout(self.drop_hint_frame)
        dh_layout.setContentsMargins(14, 10, 14, 10)
        self.lbl_hint = QLabel("Datei hierher ziehen (Drag & Drop) oder oben über 'XML / P7M öffnen...' auswählen.")
        self.lbl_hint.setStyleSheet("color: #64748b;")
        dh_layout.addWidget(self.lbl_hint)
        layout.addWidget(self.drop_hint_frame)

        # Kopfdaten-Karte
        self.header_card = QFrame()
        self.header_card.setObjectName("SettingsFrame")
        header_layout = QVBoxLayout(self.header_card)
        header_layout.setContentsMargins(14, 10, 14, 10)
        self.lbl_header_info = QLabel("Keine Datei geladen.")
        self.lbl_header_info.setWordWrap(True)
        header_layout.addWidget(self.lbl_header_info)
        self.lbl_check_badge = QLabel("")
        self.lbl_check_badge.setStyleSheet("font-weight: bold;")
        header_layout.addWidget(self.lbl_check_badge)
        layout.addWidget(self.header_card)

        # Positionstabelle
        self.pos_table = QTableWidget()
        self.pos_table.setColumnCount(9)
        self.pos_table.setHorizontalHeaderLabels(
            ["Beschreibung", "Artikelcode", "Menge", "Einzelpreis", "Netto (EUR)", "MwSt %", "Natura", "Esigibilità", "Targa"]
        )
        self.pos_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.pos_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.pos_table.setAlternatingRowColors(True)
        self.pos_table.verticalHeader().setVisible(False)
        hdr = self.pos_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 9):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.pos_table, 1)

        # Summen- & Zahlungskarte
        self.summary_card = QFrame()
        self.summary_card.setObjectName("SettingsFrame")
        sum_layout = QVBoxLayout(self.summary_card)
        sum_layout.setContentsMargins(14, 10, 14, 10)
        self.lbl_summary = QLabel("-")
        self.lbl_summary.setWordWrap(True)
        sum_layout.addWidget(self.lbl_summary)
        self.lbl_errors = QLabel("")
        self.lbl_errors.setWordWrap(True)
        self.lbl_errors.setStyleSheet("color: #dc2626;")
        sum_layout.addWidget(self.lbl_errors)
        layout.addWidget(self.summary_card)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_close = QPushButton("Schließen")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        layout.addLayout(btn_row)

        if initial_path and os.path.exists(initial_path):
            self.load_invoice(initial_path)

    def _set_drag_active(self, active: bool):
        self.drop_hint_frame.setProperty("dragActive", "true" if active else "false")
        self.drop_hint_frame.style().unpolish(self.drop_hint_frame)
        self.drop_hint_frame.style().polish(self.drop_hint_frame)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            self._set_drag_active(True)
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._set_drag_active(False)
        urls = event.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if path and os.path.isfile(path):
                self.load_invoice(path)

    def browse_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Rechnung auswählen",
            "",
            "FatturaPA (*.xml *.p7m *.XML *.P7M);;Alle Dateien (*.*)",
        )
        if path:
            self.load_invoice(path)

    def load_invoice(self, file_path: str):
        errors: list[str] = []
        items = parse_sdi_xml(
            file_path,
            targa_dict=None,
            neue_targas_set=None,
            fehler_log=errors,
            shorten_description=False,
            client_vat_id=self.client_vat_id,
        )
        self.lbl_hint.setText(f"Datei: {file_path}")
        self.lbl_errors.setText("\n".join(errors) if errors else "")

        if not items:
            self.pos_table.setRowCount(0)
            self.lbl_header_info.setText("Keine Rechnungspositionen gefunden.")
            self.lbl_check_badge.setText("Prüfung fehlgeschlagen")
            self.lbl_check_badge.setStyleSheet("color: #dc2626; font-weight: bold;")
            self.lbl_summary.setText("-")
            return

        first = items[0]
        self.lbl_header_info.setText(
            f"<b>Lieferant:</b> {first.get('Lieferant', '')} ({first.get('Liefer ID', '')})  |  "
            f"<b>Kunde:</b> {first.get('Kunde', '')} ({first.get('Kunden ID', '')})<br>"
            f"<b>Typ:</b> {first.get('Aktiv/Passiv', '')} · {first.get('Typ', '')} ({first.get('TipoDocumento', '')})  |  "
            f"<b>Nr.:</b> {first.get('Rechnungsnummer', '')}  |  <b>Datum:</b> {first.get('Datum', '')}"
        )

        check_ok = all(bool(i.get("Summencheck_OK", True)) for i in items)
        diff_val = float(first.get("Summendifferenz_EUR", 0.0) or 0.0)
        if check_ok:
            self.lbl_check_badge.setText("Summencheck: OK")
            self.lbl_check_badge.setStyleSheet("color: #16a34a; font-weight: bold;")
        else:
            self.lbl_check_badge.setText(f"Summencheck: Abweichung {_fmt_de(diff_val, signed=True)} EUR")
            self.lbl_check_badge.setStyleSheet("color: #dc2626; font-weight: bold;")

        self.pos_table.setRowCount(len(items))
        netto_sum = 0.0
        mwst_sum = 0.0
        cassa_sum = 0.0
        bollo_sum = 0.0

        for row, p in enumerate(items):
            desc = str(p.get("Beschreibung_Full") or p.get("Beschreibung", ""))
            total = float(p.get("Gesamtpreis_Roh", 0.0) or 0.0)
            mwst_frac = float(p.get("MwSt", 0.0) or 0.0)
            netto_sum += total
            mwst_sum += total * mwst_frac
            if "cassa previdenziale" in desc.lower():
                cassa_sum += total
            if "bollo" in desc.lower():
                bollo_sum += total

            self.pos_table.setItem(row, 0, QTableWidgetItem(desc))
            self.pos_table.setItem(row, 1, QTableWidgetItem(str(p.get("Artikelcode", ""))))
            qty_item = QTableWidgetItem(_fmt_de(float(p.get("Menge", 0.0))))
            qty_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.pos_table.setItem(row, 2, qty_item)
            price_item = QTableWidgetItem(_fmt_de(float(p.get("Einzelpreis_Roh", 0.0))))
            price_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.pos_table.setItem(row, 3, price_item)
            net_item = QTableWidgetItem(_fmt_de(total))
            net_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.pos_table.setItem(row, 4, net_item)
            self.pos_table.setItem(row, 5, QTableWidgetItem(f"{mwst_frac * 100:.0f}%"))
            self.pos_table.setItem(row, 6, QTableWidgetItem(str(p.get("Natura", ""))))
            self.pos_table.setItem(row, 7, QTableWidgetItem(str(p.get("Esigibilita_IVA", ""))))
            self.pos_table.setItem(row, 8, QTableWidgetItem(str(p.get("Kennzeichen", ""))))

        ritenuta = float(first.get("Ritenuta_EUR", 0.0) or 0.0)
        brutto_calc = netto_sum + mwst_sum
        brutto_xml = first.get("Dokument_Brutto_XML")
        brutto_xml_str = f"{_fmt_de(float(brutto_xml))} EUR" if brutto_xml is not None else "-"
        zahl_art = first.get("Zahlungsart", "") or "-"
        faell = first.get("Faelligkeit", "") or "-"
        iban = first.get("Zahlungs_IBAN", "") or "-"

        self.lbl_summary.setText(
            f"<b>Netto gesamt:</b> {_fmt_de(netto_sum)} EUR  |  <b>MwSt:</b> {_fmt_de(mwst_sum)} EUR  |  "
            f"<b>Brutto berechnet:</b> {_fmt_de(brutto_calc)} EUR  |  <b>XML-Brutto:</b> {brutto_xml_str}<br>"
            f"<b>Cassa:</b> {_fmt_de(cassa_sum)} EUR  |  <b>Bollo:</b> {_fmt_de(bollo_sum)} EUR  |  "
            f"<b>Ritenuta:</b> {_fmt_de(ritenuta)} EUR<br>"
            f"<b>Zahlungsart:</b> {zahl_art}  |  <b>Fälligkeit:</b> {faell}  |  <b>IBAN:</b> {iban}"
        )
