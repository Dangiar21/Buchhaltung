import os
import shutil
import tempfile
import unittest

from src.core.booking_ai import (
    _normalize_konto_against_valid,
    build_stage1_schema,
    build_stage2_schema,
    filter_kontenplan_for_batch,
    select_few_shot_examples,
)
from src.db.database import DatabaseService


class TestAiEnumAndDuplicates(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.db = DatabaseService(os.path.join(self.tmpdir, "test.db"))

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_dynamic_enum_schema(self):
        s1 = build_stage1_schema(["104 / 810001", "104 / 810002"])
        konto_enum1 = s1["properties"]["items"]["items"]["properties"]["konto"]["enum"]
        self.assertEqual(konto_enum1, ["104 / 810001", "104 / 810002", "???"])

        s2 = build_stage2_schema(["104 / 810001"])
        konto_enum2 = s2["properties"]["items"]["items"]["properties"]["konto"]["enum"]
        self.assertEqual(konto_enum2, ["104 / 810001", "???"])

    def test_normalize_konto_rejects_hallucination_and_resolves_subaccount(self):
        valid = ["104 / 810001", "104 / 810002", "105 / 990001"]
        self.assertIsNone(_normalize_konto_against_valid("999999", valid))
        self.assertEqual(_normalize_konto_against_valid("810001", valid), "104 / 810001")
        self.assertEqual(_normalize_konto_against_valid("104/810002", valid), "104 / 810002")
        self.assertIsNone(_normalize_konto_against_valid("???", valid))

    def test_filter_kontenplan_for_large_plans(self):
        blocks = [f"104 / {810000 + i} – Allgemeine Kosten {i}\nSonstiges Konto {i}" for i in range(45)]
        blocks.append("104 / 819999 – Strom und Energie\nElektrische Energie, Alperia, Kilowatt")
        big_plan = "\n\n".join(blocks)

        filtered_text, valid_codes = filter_kontenplan_for_batch(
            big_plan,
            [{"Lieferant": "Alperia AG", "Beschreibung": "Fornitura energia elettrica Strom"}],
            max_accounts=35,
        )
        self.assertEqual(len(valid_codes), 35)
        self.assertIn("104 / 819999", valid_codes)
        self.assertIn("Strom und Energie", filtered_text)

    def test_select_few_shot_examples(self):
        confirmed = [
            {"supplier": "ALPERIA AG", "description": "STROM LIEFERUNG", "context": "", "konto_code": "104 / 810001"},
            {"supplier": "OTHER SRL", "description": "TELEFON", "context": "", "konto_code": "104 / 810006"},
        ]
        result = select_few_shot_examples(
            confirmed,
            [{"Lieferant": "Alperia AG", "Beschreibung": "Stromrechnung April"}],
            max_examples=5,
        )
        self.assertIn("ALPERIA AG", result)
        self.assertIn("104 / 810001", result)

    def test_rule_suggestions(self):
        client = "TestMandant"
        self.db.upsert_client({"Kundenname": client})
        entries = [
            {"supplier": "ALPERIA", "description": f"POS {i}", "context": "", "konto_code": "104 / 810001", "confirmed": True}
            for i in range(3)
        ]
        self.db.upsert_cache_batch(client, entries)
        suggestions = self.db.get_rule_suggestions(client, min_confirmations=3)
        self.assertEqual(len(suggestions), 1)
        self.assertEqual(suggestions[0]["lieferant"], "ALPERIA")
        self.assertEqual(suggestions[0]["konto_code"], "104 / 810001")
        self.assertEqual(suggestions[0]["count"], 3)

    def test_processed_invoices_duplicate_detection(self):
        client = "DupMandant"
        self.db.upsert_client({"Kundenname": client})
        self.db.record_processed_invoices(
            client,
            [
                {
                    "sha256": "abc123",
                    "supplier_vat": "IT01234567890",
                    "invoice_number": "2026/10",
                    "invoice_date": "2026-04-01",
                    "doc_type": "TD01",
                    "total_amount": "122.00",
                    "filename": "inv1.xml",
                }
            ],
        )
        self.assertEqual(self.db.count_processed_invoices(client), 1)
        hit_hash = self.db.check_duplicate_invoice(client, "abc123")
        self.assertIsNotNone(hit_hash)
        self.assertEqual(hit_hash["reason"], "hash")

        hit_meta = self.db.check_duplicate_invoice(
            client, "different_hash", supplier_vat="IT01234567890", invoice_number="2026/10", invoice_date="2026-04-01"
        )
        self.assertIsNotNone(hit_meta)
        self.assertEqual(hit_meta["reason"], "metadata")

        self.assertIsNone(self.db.check_duplicate_invoice(client, "other", "IT999", "99", "2026-01-01"))
        self.assertEqual(self.db.clear_processed_invoices(client), 1)
        self.assertEqual(self.db.count_processed_invoices(client), 0)


if __name__ == "__main__":
    unittest.main()
