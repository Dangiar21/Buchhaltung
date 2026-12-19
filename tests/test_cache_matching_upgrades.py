import os
import shutil
import tempfile
import unittest

from src.core.booking_engine import SupplierCacheIndex, find_fuzzy_cache_match
from src.core.text_utils import (
    build_cache_context,
    clean_description_for_dedup,
    description_similarity_score,
    is_similar_desc,
    normalize_supplier_name,
)
from src.db.database import DatabaseService


class TestCacheMatchingUpgrades(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.db = DatabaseService(os.path.join(self.tmpdir, "test.db"))

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_token_matching_and_safer_startswith(self):
        # Wortreihenfolge egal
        self.assertTrue(is_similar_desc("LIEFERUNG TONER SCHWARZ", "TONER SCHWARZ LIEFERUNG"))
        self.assertGreaterEqual(description_similarity_score("SCHRAUBEN EDELSTAHL M8", "EDELSTAHL SCHRAUBEN M8"), 0.99)

        # Kurzes generisches 1-Wort-Präfix darf NICHT auf verschiedene Unterarten matchen
        self.assertFalse(is_similar_desc("MATERIAL", "MATERIAL BAUSTELLE"))
        self.assertFalse(is_similar_desc("MATERIAL", "MATERIAL BÜRO"))

        # Spezifisches Mehrwort-Präfix (>= 12 Zeichen) matcht weiterhin
        self.assertTrue(is_similar_desc("KOPIERPAPIER A4 WEISS", "KOPIERPAPIER A4 WEISS 80G BOX"))

        # Neue branchenübergreifende Signalwort-Vetos
        self.assertFalse(is_similar_desc("SOFTWARE LIZENZ MONAT", "HARDWARE LIZENZ MONAT"))
        self.assertFalse(is_similar_desc("REIFEN WECHSEL SERVICE", "ERSATZTEIL WECHSEL SERVICE"))

    def test_clean_description_strips_reference_numbers_safely(self):
        self.assertEqual(clean_description_for_dedup("DDT 48219 Lieferung Toner Schwarz"), "LIEFERUNG TONER SCHWARZ")
        self.assertEqual(clean_description_for_dedup("Ord. 99412/2026 Kopierpapier A4"), "KOPIERPAPIER A4")
        self.assertEqual(clean_description_for_dedup("Rif. 2026/118 Consulenza mensile"), "CONSULENZA MENSILE")
        self.assertEqual(clean_description_for_dedup("Zähler 00412981 Stromverbrauch"), "STROMVERBRAUCH")
        # Keine Entfernung normaler Wörter ohne Ziffern
        self.assertEqual(clean_description_for_dedup("Ordine Materiale Ufficio"), "ORDINE MATERIALE UFFICIO")
        # Kurze Spezifikationen wie 5W30 bleiben erhalten
        self.assertEqual(clean_description_for_dedup("Motoröl 5W30 5 L"), "MOTORÖL 5W30")

    def test_supplier_normalization_vat_and_artikelcode_match(self):
        self.assertEqual(
            normalize_supplier_name("Alperia Smart Services S.r.l."),
            normalize_supplier_name("ALPERIA SMART SERVICES SRL"),
        )
        self.assertEqual(normalize_supplier_name("Bäckerei Maier GmbH & Co. KG"), "BÄCKEREI MAIER")

        cache = {
            ("ALPERIA SMART SERVICES S.R.L.", "STROM LIEFERUNG", ""): {
                "value": "104 / 810001",
                "confirmed": True,
                "supplier_vat": "01234567890",
                "artikelcode": "EL-100",
            }
        }
        idx = SupplierCacheIndex(cache)

        # 1. Rechtsform-Schreibweise anders -> exakter Treffer
        hit_legal = idx.match("ALPERIA SMART SERVICES SRL", "STROM LIEFERUNG")
        self.assertIsNotNone(hit_legal)
        self.assertEqual(hit_legal["value"], "104 / 810001")

        # 2. Komplett geänderter Firmenname, aber gleiche Partita IVA -> Treffer
        hit_vat = idx.match("NEUE ALPERIA GMBH", "STROM LIEFERUNG", supplier_vat="IT01234567890")
        self.assertIsNotNone(hit_vat)
        self.assertEqual(hit_vat["value"], "104 / 810001")

        # 3. Exakter Artikelcode-Treffer trotz ganz anderer Beschreibung
        hit_art = idx.match(
            "NEUE ALPERIA GMBH",
            "KOMPLETT ANDERER TEXT",
            supplier_vat="01234567890",
            artikelcode="el-100",
        )
        self.assertIsNotNone(hit_art)
        self.assertEqual(hit_art["value"], "104 / 810001")

    def test_confirmed_only_fuzzy_prevents_ai_error_propagation(self):
        cache = {
            ("OFFICE DEPOT SRL", "TONER SCHWARZ ORIGINAL", ""): {
                "value": "104 / 810099",
                "confirmed": False,  # Unbestätigter KI-Vorschlag!
            }
        }
        # Fuzzy auf abweichende Wortstellung wird NICHT aus unbestätigtem Eintrag übernommen
        self.assertIsNone(
            find_fuzzy_cache_match("OFFICE DEPOT SRL", "ORIGINAL TONER SCHWARZ", cache, confirmed_only_fuzzy=True)
        )
        # Exakter Treffer bleibt erhalten (vermeidet doppelten LLM-Call für dieselbe Position)
        exact = find_fuzzy_cache_match("OFFICE DEPOT SRL", "TONER SCHWARZ ORIGINAL", cache, confirmed_only_fuzzy=True)
        self.assertIsNotNone(exact)
        self.assertFalse(exact["confirmed"])

        # Nach Bestätigung greift das Fuzzy-Matching
        cache[("OFFICE DEPOT SRL", "TONER SCHWARZ ORIGINAL", "")]["confirmed"] = True
        hit = find_fuzzy_cache_match("OFFICE DEPOT SRL", "ORIGINAL TONER SCHWARZ", cache, confirmed_only_fuzzy=True)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["value"], "104 / 810099")

    def test_er_ar_and_natura_context_separation_and_db_persistence(self):
        self.assertEqual(build_cache_context("", "", is_er=True), "")
        self.assertEqual(build_cache_context("LKW", "", is_er=True), "LKW")
        self.assertEqual(build_cache_context("", "N6.7", is_er=True), "NATURA:N6.7")
        self.assertEqual(build_cache_context("", "", is_er=False), "AR")
        self.assertEqual(build_cache_context("LKW", "N3.1", is_er=False), "AR | NATURA:N3.1 | LKW")

        # DB speichert supplier_vat & artikelcode und überschreibt sie nicht mit leerem Wert
        self.db.upsert_client({"Kundenname": "MatchGmbH"})
        self.db.upsert_cache_batch(
            "MatchGmbH",
            [
                {
                    "supplier": "MUSTER SRL",
                    "supplier_vat": "IT01234567890",
                    "artikelcode": "ART-42",
                    "description": "BAULEISTUNG",
                    "context": build_cache_context("", "N6.7", is_er=True),
                    "konto_code": "104 / 810050",
                    "confirmed": True,
                },
                {
                    "supplier": "MUSTER SRL",
                    "supplier_vat": "IT01234567890",
                    "description": "BAULEISTUNG",
                    "context": build_cache_context("", "", is_er=True),
                    "konto_code": "104 / 810010",
                    "confirmed": True,
                },
            ],
        )
        # Zweiter Upsert ohne supplier_vat/artikelcode darf bestehende Metadaten nicht löschen
        self.db.upsert_cache_batch(
            "MatchGmbH",
            [
                {
                    "supplier": "MUSTER SRL",
                    "description": "BAULEISTUNG",
                    "context": "NATURA:N6.7",
                    "konto_code": "104 / 810050",
                    "confirmed": True,
                }
            ],
        )

        lookup = self.db.get_cache_lookup("MatchGmbH")
        rc_entry = lookup[("MUSTER SRL", "BAULEISTUNG", "NATURA:N6.7")]
        self.assertEqual(rc_entry["supplier_vat"], "01234567890")
        self.assertEqual(rc_entry["artikelcode"], "ART-42")

        # Strikt getrennt: N6.7 zieht 810050, reguläre 22%-Rechnung zieht 810010, AR zieht None
        idx = SupplierCacheIndex(lookup)
        self.assertEqual(
            idx.match("MUSTER SRL", "BAULEISTUNG", required_context=build_cache_context("", "N6.7", is_er=True))["value"],
            "104 / 810050",
        )
        self.assertEqual(
            idx.match("MUSTER SRL", "BAULEISTUNG", required_context=build_cache_context("", "", is_er=True))["value"],
            "104 / 810010",
        )
        self.assertIsNone(
            idx.match("MUSTER SRL", "BAULEISTUNG", required_context=build_cache_context("", "", is_er=False))
        )


if __name__ == "__main__":
    unittest.main()
