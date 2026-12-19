import os
import shutil
import tempfile
import unittest

from src.core.controller import AppController
from src.ui.kontenplan_editor import parse_kontenplan, serialize_kontenplan


class TestTemplateManagement(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.kunden_dir = os.path.join(self.test_dir, "Kunden")
        self.controller = AppController(self.kunden_dir)
        self.temp_templates = os.path.join(self.test_dir, "Systemdaten", "Templates")
        os.makedirs(self.temp_templates, exist_ok=True)
        self.controller.templates_dir = self.temp_templates
        with open(os.path.join(self.temp_templates, "ER_Standard.txt"), "w", encoding="utf-8") as f:
            f.write("- Konto 5000: Wareneinkauf\n- Konto 7000: Dienstleistungen\n")
        with open(os.path.join(self.temp_templates, "AR_Standard.txt"), "w", encoding="utf-8") as f:
            f.write("- Konto 4000: Umsatzerlöse\n")

    def tearDown(self):
        self.controller.shutdown()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_create_duplicate_rename_delete_template(self):
        ok, name = self.controller.create_template("Handel", base_template="Standard")
        self.assertTrue(ok)
        self.assertEqual(name, "Handel")
        self.assertTrue(self.controller.duplicate_template("Handel", "Handel_Kopie")[0])
        self.assertTrue(self.controller.rename_template("Handel_Kopie", "Handel_Neu")[0])
        self.assertIn("Handel_Neu", self.controller.get_available_templates())
        self.assertTrue(self.controller.delete_template("Handel")[0])
        self.assertTrue(self.controller.delete_template("Handel_Neu")[0])

    def test_client_lifecycle_create_rename_delete(self):
        self.controller.create_template("CustomTemplate", base_template="Standard")
        client_data = {
            "Kundenname": "Test GmbH",
            "Partita_IVA": "12345678903",  # gültige italienische Prüfziffer
            "Rechtsform": "Srl",
            "Beschreibung": "Handelsbetrieb",
        }
        ok, final_name = self.controller.save_client("Test GmbH", False, client_data, "CustomTemplate")
        self.assertTrue(ok, final_name)
        er_target = os.path.join(self.kunden_dir, "Test GmbH", "Nutzerdaten", "ER_Kontenplan.txt")
        self.assertTrue(os.path.exists(er_target))

        ok_r, new_name = self.controller.rename_client("Test GmbH", "Test Neu GmbH")
        self.assertTrue(ok_r, new_name)
        self.assertIn("Test Neu GmbH", self.controller.get_all_clients())
        self.assertTrue(os.path.exists(os.path.join(self.kunden_dir, "Test Neu GmbH", "Nutzerdaten", "ER_Kontenplan.txt")))

        ok_d, _ = self.controller.delete_client("Test Neu GmbH", delete_files=True)
        self.assertTrue(ok_d)
        self.assertNotIn("Test Neu GmbH", self.controller.get_all_clients())
        self.assertFalse(os.path.exists(os.path.join(self.kunden_dir, "Test Neu GmbH")))

    def test_parse_and_serialize_kontenplan(self):
        sample = "- Konto 1000: Kasse\n- Konto 1200: Bank\n"
        entries = parse_kontenplan(sample)
        self.assertEqual(len(entries), 2)
        serialized = serialize_kontenplan(entries)
        self.assertIn("1000", serialized)
        self.assertIn("Bank", serialized)


if __name__ == "__main__":
    unittest.main()
