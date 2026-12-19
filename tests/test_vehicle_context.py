import unittest

from src.core import booking_ai, booking_engine


class TestVehicleContext(unittest.TestCase):
    def test_fuzzy_cache_match_context_separation_tuple_keys(self):
        cache = {
            ("ENI", "DIESEL", "LKW"): {"value": "810005", "confirmed": True},
            ("ENI", "DIESEL", "PKW"): {"value": "810001", "confirmed": True},
            ("ENI", "DIESEL", "TRAKTOR"): {"value": "810007", "confirmed": True},
            ("ENI", "BENZIN", ""): {"value": "810000", "confirmed": True},
        }
        self.assertEqual(booking_engine.find_fuzzy_cache_match("ENI", "Diesel", cache, required_context="LKW")["value"], "810005")
        self.assertEqual(booking_engine.find_fuzzy_cache_match("ENI", "Diesel", cache, required_context="PKW")["value"], "810001")
        self.assertEqual(booking_engine.find_fuzzy_cache_match("ENI", "Diesel", cache, required_context="Traktor")["value"], "810007")
        self.assertIsNone(booking_engine.find_fuzzy_cache_match("ENI", "Diesel", cache, required_context="Bagger"))
        self.assertIsNone(booking_engine.find_fuzzy_cache_match("ENI", "Diesel", cache, required_context=""))
        self.assertEqual(booking_engine.find_fuzzy_cache_match("ENI", "Benzin", cache, required_context="")["value"], "810000")

    def test_prompt_generation_includes_context_in_description(self):
        chunk = [
            {"id": "er_0", "Desc_Norm": "DIESEL", "Rechnung_Kontext": "LKW", "Lieferant": "ENI", "Beschreibung": "Diesel Kraftstoff", "Fahrzeugtyp": "LKW"},
            {"id": "er_1", "Desc_Norm": "PAPIER A4", "Lieferant": "Bürobedarf", "Beschreibung": "Kopierpapier"},
        ]
        prompt = booking_ai.format_items_prompt(chunk, "Header:")
        self.assertIn("Beschreibung: Diesel Kraftstoff [Kontext: LKW]", prompt)
        self.assertIn("Kontext: LKW", prompt)
        self.assertIn("Beschreibung: Kopierpapier", prompt)
        self.assertNotIn("Kopierpapier [Kontext:", prompt)


if __name__ == "__main__":
    unittest.main()
