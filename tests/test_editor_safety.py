import os
import shutil
import tempfile
import unittest

from PyQt6.QtWidgets import QApplication

from src.db.database import DatabaseService
from src.ui.kontenplan_editor import KontenplanEditorDialog

app = QApplication.instance() or QApplication([])


class TestEditorSafety(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.kontenplan_file = os.path.join(self.temp_dir, "ER_Kontenplan.txt")
        with open(self.kontenplan_file, "w", encoding="utf-8") as f:
            f.write("100 / 801001 – Wareneinkauf\n(Z. B. Fleisch, Wurst)\n")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_kontenplan_dirty_flag_and_title(self):
        editor = KontenplanEditorDialog(file_path=self.kontenplan_file, client_name="TestKunde", typ="ER")
        self.assertFalse(editor.is_dirty)
        editor.set_dirty(True)
        self.assertTrue(editor.is_dirty)
        self.assertTrue(editor.windowTitle().startswith("*"))
        self.assertIn("(ungespeichert)", editor.windowTitle())
        editor.set_dirty(False)
        self.assertFalse(editor.is_dirty)

    def test_kontenplan_sort_sets_dirty(self):
        editor = KontenplanEditorDialog(file_path=self.kontenplan_file, client_name="TestKunde", typ="ER")
        editor.entries.append({"konto": "100 / 801000", "name": "A-Konto", "beschreibung": ""})
        editor.sort_by_konto()
        self.assertTrue(editor.is_dirty)

    def test_kontenplan_save_resets_dirty(self):
        editor = KontenplanEditorDialog(file_path=self.kontenplan_file, client_name="TestKunde", typ="ER")
        editor.entries.append({"konto": "100 / 801002", "name": "Diesel LKW", "beschreibung": "Treibstoff"})
        editor.set_dirty(True)
        self.assertTrue(editor.save_and_close())
        self.assertFalse(editor.is_dirty)
        with open(self.kontenplan_file, "r", encoding="utf-8") as f:
            saved = f.read()
        self.assertIn("801002", saved)
        self.assertIn("Diesel LKW", saved)

    def test_cache_database_auto_save(self):
        db = DatabaseService(os.path.join(self.temp_dir, "test_cache.db"))
        try:
            db.upsert_client({"Kundenname": "TestKunde"})
            db.upsert_cache_batch(
                "TestKunde",
                [{"supplier": "ENI", "description": "DIESEL", "context": "LKW", "konto_code": "104 / 813002", "confirmed": True, "source": "manuell"}],
            )
            lookup = db.get_cache_lookup("TestKunde")
            self.assertIn(("ENI", "DIESEL", "LKW"), lookup)
            self.assertEqual(lookup[("ENI", "DIESEL", "LKW")]["value"], "104 / 813002")
            self.assertTrue(lookup[("ENI", "DIESEL", "LKW")]["confirmed"])
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
