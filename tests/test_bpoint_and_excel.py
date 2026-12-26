import csv
import os
import shutil
import tempfile
import unittest

import openpyxl

from src.core.bpoint_exporter import (
    BPOINT_HEADERS,
    export_bpoint_csv,
    export_bpoint_files,
    split_mastro_sottoconto,
)
from src.core.excel_writer import write_invoices_excel
from src.core.sdi_parser import parse_sdi_xml
from src.db.database import DatabaseService


class TestBPointAndExcel(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmpdir, "test.db")
        self.db = DatabaseService(self.db_path)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_split_mastro_sottoconto(self):
        self.assertEqual(split_mastro_sottoconto("104 / 810001 – Strom"), ("104", "810001"))
        self.assertEqual(split_mastro_sottoconto("810001"), ("", "810001"))
        self.assertEqual(split_mastro_sottoconto("???"), ("", ""))

    def test_resolve_bpoint_iva_codes(self):
        self.assertEqual(self.db.resolve_bpoint_iva_code(0.22, ""), "22")
        self.assertEqual(self.db.resolve_bpoint_iva_code(0.0, "N6.7"), "RC67")
        self.assertEqual(self.db.resolve_bpoint_iva_code(0.0, "N6.3"), "RC")
        self.assertEqual(self.db.resolve_bpoint_iva_code(0.0, "N3.1"), "NI8")

    def test_bpoint_86_column_csv_and_excel_export(self):
        self.assertEqual(len(BPOINT_HEADERS), 86)
        self.assertEqual(BPOINT_HEADERS[0], "Id Paese")
        self.assertEqual(BPOINT_HEADERS[-1], "Esigibilita' IVA")

        positions = [
            {
                "Aktiv/Passiv": "Passiva",
                "TipoDocumento": "TD01",
                "Typ": "Rechnung",
                "Datum": "2026-04-10",
                "Rechnungsnummer": "F-100",
                "Dateiname": "f100.xml",
                "Liefer ID": "01234567890",
                "Lieferant": "Müller AG; Süd",
                "Unterkonto": "104 / 810001 – Strom",
                "MwSt (%)": 0.22,
                "Natura": "",
                "Esigibilita_IVA": "I",
                "Gesamtpreis (EUR)": 100.50,
                "Beschreibung": "Energie Teil 1",
                "_is_ai": False,
                "_bpoint_cedente": {
                    "id_paese": "IT",
                    "piva": "01234567890",
                    "cf": "01234567890",
                    "denominazione": "Müller AG; Süd",
                    "cognome": "",
                    "nome": "",
                    "indirizzo": "Via Roma",
                    "civico": "12",
                    "cap": "39100",
                    "comune": "Bolzano",
                    "provincia": "BZ",
                },
            },
            # Zweite Position mit selbem Konto/MwSt -> wird in Slot 1 zusammengefasst
            {
                "Aktiv/Passiv": "Passiva",
                "TipoDocumento": "TD01",
                "Typ": "Rechnung",
                "Datum": "2026-04-10",
                "Rechnungsnummer": "F-100",
                "Dateiname": "f100.xml",
                "Liefer ID": "01234567890",
                "Lieferant": "Müller AG; Süd",
                "Unterkonto": "104 / 810001 – Strom",
                "MwSt (%)": 0.22,
                "Natura": "",
                "Esigibilita_IVA": "I",
                "Gesamtpreis (EUR)": 50.00,
                "Beschreibung": "Energie Teil 2",
                "_is_ai": False,
            },
            # Reverse-Charge-Position -> Slot 2, Natura IVA auf 2 Zeichen ('N6') gekürzt
            {
                "Aktiv/Passiv": "Passiva",
                "TipoDocumento": "TD01",
                "Typ": "Rechnung",
                "Datum": "2026-04-10",
                "Rechnungsnummer": "F-100",
                "Dateiname": "f100.xml",
                "Liefer ID": "01234567890",
                "Lieferant": "Müller AG; Süd",
                "Unterkonto": "104 / 810003",
                "MwSt (%)": 0.0,
                "Natura": "N6.7",
                "Esigibilita_IVA": "I",
                "Gesamtpreis (EUR)": 40.00,
                "Beschreibung": "Bauleistung RC",
                "_is_ai": False,
            },
            # Bollo -> landet in Spalte 82 ('Importo bollo')
            {
                "Aktiv/Passiv": "Passiva",
                "TipoDocumento": "TD01",
                "Typ": "Rechnung",
                "Datum": "2026-04-10",
                "Rechnungsnummer": "F-100",
                "Dateiname": "f100.xml",
                "Liefer ID": "01234567890",
                "Lieferant": "Müller AG; Süd",
                "Unterkonto": "104 / 824001",
                "MwSt (%)": 0.0,
                "Natura": "N1",
                "Gesamtpreis (EUR)": 2.00,
                "Beschreibung": "Marca da Bollo",
                "_is_ai": False,
            },
        ]

        cfg = {
            "bpoint_export_format": "both",
            "bpoint_causale_er_ft": "01200",
            "bpoint_sezionale": "01",
            "bpoint_default_4liv": "0001",
            "bpoint_default_cdc": "099",
            "bpoint_default_esigibilita": "I",
            "bpoint_aggregate_lines": True,
        }
        base_out = os.path.join(self.tmpdir, "export_BPoint")
        created = export_bpoint_files(positions, base_out, db=self.db, config=cfg)
        self.assertEqual(len(created), 2)

        with open(base_out + ".csv", "r", encoding="cp1252", newline="") as f:
            rows = list(csv.reader(f, delimiter=";"))

        self.assertEqual(len(rows), 2)
        self.assertEqual(len(rows[0]), 86)
        self.assertEqual(len(rows[1]), 86)

        row_map = dict(zip(rows[0], rows[1]))
        self.assertEqual(row_map["Id Paese"], "IT")
        self.assertEqual(row_map["Partita Iva"], "01234567890")
        self.assertEqual(row_map["Denominazione"], "Müller AG, Süd")
        self.assertEqual(row_map["CAP"], "39100")
        self.assertEqual(row_map["Provincia"], "BZ")
        self.assertEqual(row_map["Causale"], "01200")
        self.assertEqual(row_map["Sezionale"], "01")
        self.assertEqual(row_map["Tipo Doc."], "TD01")
        self.assertEqual(row_map["Data Doc."], "10/04/2026")
        self.assertEqual(row_map["Numero Doc."], "F-100")

        # Slot 1 (aggregiert: 100.50 + 50.00 = 150.50)
        self.assertEqual(row_map["Imponibile1"], "150,50")
        self.assertEqual(row_map["Aliquota IVA1"], "22,00")
        self.assertEqual(row_map["Codice IVA1"], "22")
        self.assertEqual(row_map["Imposta1"], "33,11")
        self.assertEqual(row_map["Codice conto1"], "810001")
        self.assertEqual(row_map["4 Liv1"], "0001")
        self.assertEqual(row_map["Centro di Costo1"], "099")

        # Slot 2 (Reverse Charge -> Natura IVA 2 chars 'N6', Codice IVA 'RC6' truncated to 3 chars)
        self.assertEqual(row_map["Imponibile2"], "40,00")
        self.assertEqual(row_map["Natura IVA2"], "N6")
        self.assertEqual(row_map["Codice conto2"], "810003")

        # Trailer
        self.assertEqual(row_map["Importo bollo"], "2,00")
        self.assertEqual(row_map["Totale Imponibile"], "190,50")
        self.assertEqual(row_map["Totale Imposta"], "33,11")
        self.assertEqual(row_map["Totale Documento"], "225,61")
        self.assertEqual(row_map["Esigibilita' IVA"], "I")

        # Excel keeps leading zeros via '@' text format
        wb = openpyxl.load_workbook(base_out + ".xlsx")
        try:
            ws = wb["Fatture"]
            self.assertEqual(ws.max_column, 86)
            self.assertEqual(ws.cell(row=2, column=12).value, "01200")
            self.assertEqual(ws.cell(row=2, column=12).number_format, "@")
            self.assertEqual(ws.cell(row=2, column=26).value, "0001")
            self.assertEqual(ws.cell(row=2, column=26).number_format, "@")
        finally:
            wb.close()

    def test_bpoint_splits_more_than_7_groups_and_skips_ai_when_confirmed_only(self):
        positions = [
            {
                "Aktiv/Passiv": "Passiva",
                "TipoDocumento": "TD01",
                "Typ": "Rechnung",
                "Datum": "2026-04-10",
                "Rechnungsnummer": "BIG-1",
                "Dateiname": "big1.xml",
                "Liefer ID": "01234567890",
                "Lieferant": "Grosshändler",
                "Unterkonto": f"104 / {810000 + i}",
                "MwSt (%)": 0.22,
                "Natura": "",
                "Gesamtpreis (EUR)": 10.0,
                "Beschreibung": f"Pos {i}",
                "_is_ai": (i == 9),
            }
            for i in range(10)
        ]
        out_csv = os.path.join(self.tmpdir, "big_bp.csv")
        export_bpoint_csv(positions, out_csv, db=self.db, only_confirmed=True)
        with open(out_csv, "r", encoding="cp1252", newline="") as f:
            rows = list(csv.reader(f, delimiter=";"))
        # 9 confirmed distinct accounts -> 7 in row 1 + 2 in row 2 (AI row skipped!)
        self.assertEqual(len(rows), 3)
        self.assertEqual(dict(zip(rows[0], rows[1]))["Totale Imponibile"], "70,00")
        self.assertEqual(dict(zip(rows[0], rows[2]))["Totale Imponibile"], "20,00")

    def test_sdi_parser_extracts_party_address_and_credit_note_ref(self):
        xml_path = os.path.join(self.tmpdir, "nc_addr.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(
                """<?xml version="1.0" encoding="UTF-8"?>
<FatturaElettronica>
  <FatturaElettronicaHeader>
    <CedentePrestatore>
      <DatiAnagrafici>
        <IdFiscaleIVA><IdPaese>DE</IdPaese><IdCodice>123456789</IdCodice></IdFiscaleIVA>
        <CodiceFiscale>ABCDEF80A01Z112X</CodiceFiscale>
        <Anagrafica><Denominazione>Lieferant DE GmbH</Denominazione></Anagrafica>
      </DatiAnagrafici>
      <Sede>
        <Indirizzo>Hauptstraße</Indirizzo><NumeroCivico>7A</NumeroCivico>
        <CAP>80331</CAP><Comune>Muenchen</Comune><Provincia>BY</Provincia>
      </Sede>
    </CedentePrestatore>
    <CessionarioCommittente>
      <DatiAnagrafici>
        <IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>09876543210</IdCodice></IdFiscaleIVA>
        <Anagrafica><Denominazione>Kunde IT Srl</Denominazione></Anagrafica>
      </DatiAnagrafici>
    </CessionarioCommittente>
  </FatturaElettronicaHeader>
  <FatturaElettronicaBody>
    <DatiGenerali>
      <DatiGeneraliDocumento>
        <TipoDocumento>TD04</TipoDocumento><Data>2026-06-01</Data><Numero>NC-5</Numero>
      </DatiGeneraliDocumento>
      <DatiFatturaCollegata>
        <IdDocumento>FT-100</IdDocumento><Data>2026-05-01</Data>
      </DatiFatturaCollegata>
    </DatiGenerali>
    <DatiBeniServizi>
      <DettaglioLinee>
        <Descrizione>Gutschrift Ware</Descrizione><Quantita>1</Quantita>
        <PrezzoUnitario>20</PrezzoUnitario><PrezzoTotale>20</PrezzoTotale><AliquotaIVA>22</AliquotaIVA>
      </DettaglioLinee>
      <DatiRiepilogo><AliquotaIVA>22</AliquotaIVA><ImponibileImporto>20</ImponibileImporto><Imposta>4.40</Imposta></DatiRiepilogo>
    </DatiBeniServizi>
  </FatturaElettronicaBody>
</FatturaElettronica>"""
            )
        items = parse_sdi_xml(xml_path, None, None, [], client_vat_id="09876543210")
        self.assertEqual(len(items), 1)
        ced = items[0]["_bpoint_cedente"]
        self.assertEqual(ced["id_paese"], "DE")
        self.assertEqual(ced["cf"], "ABCDEF80A01Z112X")
        self.assertEqual(ced["indirizzo"], "Hauptstraße")
        self.assertEqual(ced["civico"], "7A")
        self.assertEqual(ced["cap"], "80331")
        self.assertEqual(ced["provincia"], "BY")
        self.assertEqual(items[0]["Ref_Doc_Numero"], "FT-100")
        self.assertEqual(items[0]["Ref_Doc_Data"], "2026-05-01")

    def test_write_invoices_excel_sheets_and_totals(self):
        positions = [
            {
                "Aktiv/Passiv": "Passiva",
                "Typ": "Rechnung",
                "Rechnungsnummer": "ER-1",
                "Datum": "2026-04-01",
                "Lieferant": "Alperia",
                "Liefer ID": "IT111",
                "Beschreibung": "Strom",
                "Unterkonto": "104 / 810001",
                "Einzelpreis (EUR)": 100.0,
                "Gesamtpreis (EUR)": 100.0,
                "MwSt (%)": 0.22,
                "Natura": "",
                "Esigibilita_IVA": "",
                "Zahlungsart": "MP05",
                "Faelligkeit": "2026-05-01",
                "Ritenuta_EUR": 0.0,
                "Kennzeichen": "",
                "Fahrzeugtyp": "",
                "Artikelcode": "",
                "Zahlungs_IBAN": "",
                "Summendifferenz_EUR": 0.0,
                "Dublette": "",
                "Summencheck_OK": True,
                "_is_ai": True,
            }
        ]
        xlsx_path = os.path.join(self.tmpdir, "out.xlsx")
        write_invoices_excel(positions, xlsx_path, include_account_summary=True)

        wb = openpyxl.load_workbook(xlsx_path)
        try:
            self.assertIn("Eingangsrechnungen", wb.sheetnames)
            self.assertIn("MwSt_Kontrolle", wb.sheetnames)
            self.assertIn("Konten_Summen", wb.sheetnames)
            self.assertIn("Faelligkeiten", wb.sheetnames)

            ws_er = wb["Eingangsrechnungen"]
            headers = [c.value for c in ws_er[1]]
            self.assertNotIn("Kennzeichen", headers)  # empty optional column hidden
            konto_idx = headers.index("Unterkonto") + 1
            self.assertEqual(ws_er.cell(row=2, column=konto_idx).font.color.rgb[-6:], "FF0000")

            ws_mwst = wb["MwSt_Kontrolle"]
            mwst_headers = [c.value for c in ws_mwst[1]]
            self.assertAlmostEqual(ws_mwst.cell(row=2, column=mwst_headers.index("Netto (EUR)") + 1).value, 100.0)
            self.assertAlmostEqual(ws_mwst.cell(row=2, column=mwst_headers.index("MwSt (EUR)") + 1).value, 22.0)
            self.assertAlmostEqual(ws_mwst.cell(row=2, column=mwst_headers.index("Brutto (EUR)") + 1).value, 122.0)
        finally:
            wb.close()


if __name__ == "__main__":
    unittest.main()
