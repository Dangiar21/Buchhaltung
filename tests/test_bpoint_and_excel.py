import csv
import os
import shutil
import tempfile
import unittest

import openpyxl

from src.core.bpoint_exporter import export_bpoint_csv, split_mastro_sottoconto
from src.core.excel_writer import write_invoices_excel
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

    def test_export_bpoint_csv_format_and_status(self):
        positions = [
            {
                "Aktiv/Passiv": "Passiva",
                "TipoDocumento": "TD01",
                "Typ": "Rechnung",
                "Datum": "2026-04-10",
                "Rechnungsnummer": "F-1",
                "Liefer ID": "01234567890",
                "Lieferant": "Müller AG; Süd",
                "Unterkonto": "104 / 810001 – Strom",
                "MwSt (%)": 0.22,
                "Natura": "",
                "Esigibilita_IVA": "",
                "Gesamtpreis (EUR)": 100.50,
                "Beschreibung": "Energie",
                "Faelligkeit": "2026-05-10",
                "Zahlungsart": "MP05",
                "Ritenuta_EUR": 0.0,
                "Summencheck_OK": True,
                "_is_ai": False,
            },
            {
                "Aktiv/Passiv": "Passiva",
                "TipoDocumento": "TD01",
                "Typ": "Rechnung",
                "Datum": "2026-04-11",
                "Rechnungsnummer": "F-2",
                "Liefer ID": "01234567891",
                "Lieferant": "Toner GmbH",
                "Unterkonto": "104 / 810003",
                "MwSt (%)": 0.0,
                "Natura": "N6.7",
                "Gesamtpreis (EUR)": 50.00,
                "Beschreibung": "Toner",
                "Summencheck_OK": True,
                "_is_ai": True,
            },
            {
                "Aktiv/Passiv": "Passiva",
                "TipoDocumento": "TD01",
                "Typ": "Rechnung",
                "Datum": "2026-04-12",
                "Rechnungsnummer": "F-3",
                "Liefer ID": "01234567892",
                "Lieferant": "Bad Sum",
                "Unterkonto": "104 / 810001",
                "MwSt (%)": 0.22,
                "Natura": "",
                "Gesamtpreis (EUR)": 10.00,
                "Beschreibung": "Check",
                "Summencheck_OK": False,
                "_is_ai": False,
            },
            {
                "Aktiv/Passiv": "Passiva",
                "TipoDocumento": "TD01",
                "Typ": "Rechnung",
                "Datum": "2026-04-13",
                "Rechnungsnummer": "F-4",
                "Liefer ID": "01234567893",
                "Lieferant": "Missing",
                "Unterkonto": "???",
                "MwSt (%)": 0.22,
                "Natura": "",
                "Gesamtpreis (EUR)": 10.00,
                "Beschreibung": "No konto",
                "Summencheck_OK": True,
                "_is_ai": False,
            },
            {
                "Aktiv/Passiv": "Passiva",
                "TipoDocumento": "TD01",
                "Typ": "Rechnung",
                "Datum": "2026-04-14",
                "Rechnungsnummer": "F-5",
                "Liefer ID": "01234567894",
                "Lieferant": "Dup",
                "Unterkonto": "104 / 810001",
                "MwSt (%)": 0.22,
                "Natura": "",
                "Gesamtpreis (EUR)": 10.00,
                "Beschreibung": "Duplicate",
                "Dublette": "JA",
                "Summencheck_OK": True,
                "_is_ai": False,
            },
        ]

        out_csv = os.path.join(self.tmpdir, "export_BPoint.csv")
        res = export_bpoint_csv(positions, out_csv, db=self.db)
        self.assertEqual(res, out_csv)

        with open(out_csv, "r", encoding="cp1252", newline="") as f:
            rows = list(csv.reader(f, delimiter=";"))

        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0][-1], "Stato_Controllo")

        # Row 1: OK, date formatted, decimal comma, semicolon sanitized
        self.assertEqual(rows[1][2], "10/04/2026")
        self.assertEqual(rows[1][5], "Müller AG, Süd")
        self.assertEqual(rows[1][6], "104")
        self.assertEqual(rows[1][7], "810001")
        self.assertEqual(rows[1][8], "22")
        self.assertEqual(rows[1][12], "100,50")
        self.assertEqual(rows[1][13], "22,11")
        self.assertEqual(rows[1][18], "OK")

        # Status checks
        self.assertEqual(rows[2][8], "RC67")
        self.assertEqual(rows[2][18], "DA_CONFERMARE_AI")
        self.assertEqual(rows[3][18], "SQUADRATURA")
        self.assertEqual(rows[4][18], "CONTO_MANCANTE")
        self.assertEqual(rows[5][18], "DUPLICATO")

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
