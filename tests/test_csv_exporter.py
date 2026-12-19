import os
import shutil
import tempfile
import unittest

import openpyxl

from src.core.csv_exporter import clean_number, process_csv


class TestCSVExporter(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_clean_number_types(self):
        self.assertEqual(clean_number("1.234,56 €"), 1234.56)
        self.assertEqual(clean_number("1,234.56"), 1234.56)
        self.assertEqual(clean_number("42"), 42)
        self.assertEqual(clean_number("00123"), "00123")
        self.assertEqual(clean_number("2026-05-10"), "2026-05-10")

    def test_process_csv_writes_real_numeric_cells(self):
        csv_path = os.path.join(self.tmp_dir, "sales.csv")
        with open(csv_path, "w", encoding="utf-8") as f:
            f.write("Artikel;Menge;Betrag;Datum\nKaffee;3;12,50 €;2026-08-01\n")

        ok, out_path = process_csv(csv_path, output_dir=self.tmp_dir)
        self.assertTrue(ok)
        self.assertTrue(os.path.exists(out_path))

        wb = openpyxl.load_workbook(out_path)
        ws = wb["Daten"]
        self.assertEqual(ws.cell(2, 1).value, "Kaffee")
        self.assertIsInstance(ws.cell(2, 2).value, int)
        self.assertEqual(ws.cell(2, 2).value, 3)
        self.assertIsInstance(ws.cell(2, 3).value, float)
        self.assertAlmostEqual(ws.cell(2, 3).value, 12.5)
        wb.close()


if __name__ == "__main__":
    unittest.main()
