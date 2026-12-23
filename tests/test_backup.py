import os
import shutil
import tempfile
import threading
import unittest
import zipfile

from src.core.controller import AppController


class TestBackup(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.kunden_dir = os.path.join(self.test_dir, "Kunden")
        os.makedirs(self.kunden_dir, exist_ok=True)
        self.sys_dir = os.path.join(self.test_dir, "Systemdaten")
        os.makedirs(self.sys_dir, exist_ok=True)
        # Sensible Altdatei anlegen -> darf NICHT ins Backup gelangen!
        with open(os.path.join(self.sys_dir, "gemini_key.env"), "w", encoding="utf-8") as f:
            f.write("GEMINI_API_KEY=SECRET_MUST_NOT_BE_BACKED_UP")
        with open(os.path.join(self.test_dir, "config.json"), "w", encoding="utf-8") as f:
            f.write('{"gemini_api_key": "SHOULD_BE_STRIPPED", "llm_api_key": "ALSO_STRIPPED"}')
        self.controller = AppController(self.kunden_dir)

    def tearDown(self):
        self.controller.shutdown()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_config_manager_load_uses_deepcopy_for_list_defaults(self):
        from src.core.config import ConfigManager

        cfg_path = os.path.join(self.test_dir, "bad_cfg.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write("{invalid json")
        cm1 = ConfigManager(cfg_path)
        cm1.config["recent_clients"].append("MutatedClient")
        cm1.config["api_stage2_waterfall"].append("mutated-model")
        self.assertNotIn("MutatedClient", cm1.default_config["recent_clients"])
        self.assertNotIn("mutated-model", cm1.default_config["api_stage2_waterfall"])

    def test_create_backup_excludes_secrets_and_uses_snapshot(self):
        self.controller.db.upsert_client({"Kundenname": "BackupKunde"})
        done = threading.Event()
        result = {}

        self.controller.create_backup(on_finish=lambda ok, res: (result.update(ok=ok, res=res), done.set()))
        self.assertTrue(done.wait(timeout=10))
        self.assertTrue(result.get("ok"), result.get("res"))

        backup_zip = result["res"]
        with zipfile.ZipFile(backup_zip, "r") as zf:
            names = [n.replace("\\", "/") for n in zf.namelist()]
            self.assertIn("Systemdaten/buchhaltung.db", names)
            self.assertIn("config.json", names)
            self.assertNotIn("Systemdaten/gemini_key.env", names)
            self.assertNotIn("Kunden/kunden.db", names)
            cfg_content = zf.read("config.json").decode("utf-8")
            self.assertNotIn("SHOULD_BE_STRIPPED", cfg_content)
            self.assertNotIn("ALSO_STRIPPED", cfg_content)

    def test_restore_backup_and_reload_db(self):
        self.controller.db.upsert_client({"Kundenname": "OriginalKunde"})
        done = threading.Event()
        res_b = {}
        self.controller.create_backup(on_finish=lambda ok, res: (res_b.update(ok=ok, res=res), done.set()))
        self.assertTrue(done.wait(timeout=10))
        self.assertTrue(res_b.get("ok"))
        backup_zip = res_b["res"]

        # Zustand verändern
        self.controller.db.upsert_client({"Kundenname": "SpaeterAngelegt"})
        self.assertEqual(self.controller.db.count_clients(), 2)

        done_r = threading.Event()
        res_r = {}
        self.controller.restore_backup(backup_zip, on_finish=lambda ok, res: (res_r.update(ok=ok, res=res), done_r.set()))
        self.assertTrue(done_r.wait(timeout=10))
        self.assertTrue(res_r.get("ok"), res_r.get("res"))
        self.assertEqual(self.controller.get_all_clients(), ["OriginalKunde"])

    def test_restore_blocks_zip_slip(self):
        evil_zip = os.path.join(self.test_dir, "evil.zip")
        with zipfile.ZipFile(evil_zip, "w") as zf:
            zf.writestr("../outside_evil.txt", "boom")

        done = threading.Event()
        res = {}
        self.controller.restore_backup(evil_zip, on_finish=lambda ok, r: (res.update(ok=ok, r=r), done.set()))
        self.assertTrue(done.wait(timeout=10))
        self.assertFalse(res.get("ok"))
        self.assertIn("Unsicherer Pfad", res.get("r", ""))


if __name__ == "__main__":
    unittest.main()
