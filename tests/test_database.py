import os
import shutil
import sqlite3
import tempfile
import threading
import unittest

from src.db.database import DatabaseService


class TestUnifiedDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp_dir, "buchhaltung.db")
        self.db = DatabaseService(self.db_path)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_wal_and_foreign_keys_enabled(self):
        with self.db.session_scope() as session:
            mode = session.connection().exec_driver_sql("PRAGMA journal_mode;").scalar()
            fk = session.connection().exec_driver_sql("PRAGMA foreign_keys;").scalar()
        self.assertEqual(str(mode).lower(), "wal")
        self.assertEqual(fk, 1)

    def test_cache_strips_display_name_and_separates_context(self):
        self.db.upsert_client({"Kundenname": "Muster GmbH"})
        self.db.upsert_cache_batch(
            "Muster GmbH",
            [
                {
                    "supplier": "ENI",
                    "description": "Diesel",
                    "context": "LKW",
                    "konto_code": "104 / 813002 – Treibstoff LKW",
                    "confirmed": False,
                    "source": "ki",
                    "model_name": "gemma4:26b",
                    "confidence": 9,
                },
                {
                    "supplier": "ENI",
                    "description": "Diesel",
                    "context": "PKW",
                    "konto_code": "104 / 813001 - Treibstoff PKW",
                    "confirmed": True,
                    "source": "manuell",
                },
            ],
        )

        entries = self.db.get_cache_entries("Muster GmbH")
        self.assertEqual(len(entries), 2)
        lookup = self.db.get_cache_lookup("Muster GmbH")
        self.assertEqual(lookup[("ENI", "DIESEL", "LKW")]["value"], "104 / 813002")
        self.assertEqual(lookup[("ENI", "DIESEL", "PKW")]["value"], "104 / 813001")
        self.assertFalse(lookup[("ENI", "DIESEL", "LKW")]["confirmed"])
        self.assertTrue(lookup[("ENI", "DIESEL", "PKW")]["confirmed"])
        self.assertEqual(self.db.get_clients_with_unconfirmed_cache(), {"Muster GmbH"})

    def test_rename_and_cascade_delete_client(self):
        self.db.upsert_client({"Kundenname": "Alt GmbH", "Beschreibung": "Handwerk"})
        self.db.upsert_cache_batch(
            "Alt GmbH",
            [{"supplier": "WUERTH", "description": "Schrauben", "konto_code": "100 / 801002", "confirmed": True}],
        )
        self.db.add_rule("104 / 810001", lieferant="alperia", client_name="Alt GmbH")

        ok, res = self.db.rename_client("Alt GmbH", "Neu GmbH", "Neu GmbH")
        self.assertTrue(ok)
        self.assertEqual(res, "Neu GmbH")
        self.assertEqual(len(self.db.get_cache_entries("Neu GmbH")), 1)
        self.assertEqual(self.db.count_rules("Neu GmbH"), 1)

        ok_del, _ = self.db.delete_client("Neu GmbH")
        self.assertTrue(ok_del)
        self.assertEqual(self.db.count_clients(), 0)
        self.assertEqual(self.db.count_rules(include_all=True), 0)

    def test_legacy_migration_from_old_tables(self):
        legacy_db_path = os.path.join(self.tmp_dir, "legacy_buchhaltung.db")
        conn = sqlite3.connect(legacy_db_path)
        conn.execute(
            "CREATE TABLE cache_konten ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, kunden_id TEXT NOT NULL, supplier TEXT NOT NULL, "
            "description TEXT NOT NULL, konto TEXT NOT NULL, confirmed INTEGER DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO cache_konten (kunden_id, supplier, description, konto, confirmed) "
            "VALUES ('LegacyClient', 'ENI', 'DIESEL [KONTEXT: LKW]', '104 / 813002 – Treibstoff', 1)"
        )
        conn.execute(
            "CREATE TABLE kontenregeln ("
            "kunden_id TEXT NOT NULL, regel_typ TEXT NOT NULL, prioritaet INTEGER, "
            "lieferant TEXT, suchbegriff TEXT, konto TEXT)"
        )
        conn.execute(
            "INSERT INTO kontenregeln (kunden_id, regel_typ, prioritaet, lieferant, suchbegriff, konto) "
            "VALUES ('GLOBAL', 'global_lieferant', 6, 'alperia', '', '104 / 810001')"
        )
        conn.commit()
        conn.close()

        legacy_kunden = os.path.join(self.tmp_dir, "kunden.db")
        kconn = sqlite3.connect(legacy_kunden)
        kconn.execute(
            "CREATE TABLE kunden (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, rechtsform TEXT, "
            "beschreibung TEXT, partita_iva TEXT, codice_fiscale TEXT, regime_contabile TEXT, "
            "liquidazione_iva TEXT, adresse TEXT, pec TEXT, sdi TEXT, iban TEXT)"
        )
        kconn.execute(
            "INSERT INTO kunden (name, rechtsform, beschreibung, partita_iva, codice_fiscale, "
            "regime_contabile, liquidazione_iva, adresse, pec, sdi, iban) "
            "VALUES ('LegacyClient', 'Srl', 'Metzgerei', '12345678903', '', 'Ordinaria', 'Mensile', '', '', '', '')"
        )
        kconn.commit()
        kconn.close()

        migrated = DatabaseService(legacy_db_path)
        try:
            migrated.migrate_legacy_data(legacy_kunden_db_path=legacy_kunden)
            c = migrated.get_client("LegacyClient")
            self.assertIsNotNone(c)
            self.assertEqual(c["Beschreibung"], "Metzgerei")
            entries = migrated.get_cache_entries("LegacyClient")
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["description"], "DIESEL")
            self.assertEqual(entries[0]["context"], "LKW")
            self.assertEqual(entries[0]["konto_code"], "104 / 813002")
            self.assertEqual(migrated.count_rules(None), 1)
        finally:
            migrated.close()

    def test_thread_safety_concurrent_writes(self):
        self.db.upsert_client({"Kundenname": "ThreadTest"})
        errors = []

        def worker(idx):
            try:
                for j in range(15):
                    self.db.upsert_cache_batch(
                        "ThreadTest",
                        [{"supplier": f"SUP_{idx}", "description": f"ITEM_{j}", "konto_code": "100 / 801001"}],
                    )
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.db.get_cache_entries("ThreadTest")), 60)

    def test_audit_log(self):
        self.db.upsert_client({"Kundenname": "AuditKunde"})
        self.db.log_audit("test_action", "Details hier", client_name="AuditKunde")
        logs = self.db.get_recent_audit_logs(limit=5)
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["action"], "test_action")
        self.assertEqual(logs[0]["details"], "Details hier")


if __name__ == "__main__":
    unittest.main()
