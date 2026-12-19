import asyncio
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from src.core import booking_ai
from src.core.llm_provider import LLMProvider, OllamaProvider, is_local_url
from src.db.database import DatabaseService


class FakeLLMProvider(LLMProvider):
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    @property
    def default_model(self) -> str:
        return "fake-local:1b"

    async def chat_json(self, system_prompt, user_prompt, json_schema, model=None, temperature=0.1):
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "json_schema": json_schema,
                "model": model,
            }
        )
        return self.responses.pop(0) if self.responses else {"items": []}

    def list_models(self):
        return ["gemma4:26b", "qwen3.5:9b"]

    def check_health(self, required_model=None):
        return True, "OK"


class TestLLMProviderAndBookingAI(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp_dir, "buchhaltung.db")
        self.db = DatabaseService(self.db_path)
        self.nutzerdaten = os.path.join(self.tmp_dir, "Kunden", "TestMetzger", "Nutzerdaten")
        os.makedirs(self.nutzerdaten, exist_ok=True)
        with open(os.path.join(self.nutzerdaten, "ER_Kontenplan.txt"), "w", encoding="utf-8") as f:
            f.write("100 / 801001 – Wareneinkauf\n104 / 810001 – Strom\n")
        self.db.upsert_client({"Kundenname": "TestMetzger", "Rechtsform": "Srl", "Beschreibung": "Metzgerei & Fleischverarbeitung"})

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_is_local_url(self):
        self.assertTrue(is_local_url("http://127.0.0.1:11434"))
        self.assertTrue(is_local_url("http://localhost:11434"))
        self.assertFalse(is_local_url("https://api.example.com"))

    def test_data_minimization_allowlist_strips_pii(self):
        raw_item = {
            "id": "er_0",
            "Lieferant": "Baeckerei Maier",
            "Beschreibung": "Brot fuer Verkauf",
            "Desc_Norm": "BROT FUER VERKAUF",
            "Fahrzeugtyp": "LKW",
            "MwSt (%)": 0.04,
            "Natura": "",
            "Kunde": "GEHEIMER_MANDANT_NAME",
            "Kunden ID": "IT12345678903",
            "Liefer ID": "IT99999999999",
            "Rechnungsnummer": "RE-SECRET-2026-42",
            "Datum": "2026-08-19",
            "Kennzeichen": "BZ123AB",
            "Einzelpreis (EUR)": 99.5,
            "Gesamtpreis (EUR)": 199.0,
        }
        prompt = booking_ai.format_items_prompt([raw_item], "Test Header:")
        self.assertIn("Baeckerei Maier", prompt)
        self.assertIn("BROT FUER VERKAUF", prompt)
        self.assertIn("LKW", prompt)
        # Sensible/unnötige Felder dürfen NIEMALS im Prompt landen!
        for forbidden in ("GEHEIMER_MANDANT_NAME", "IT12345678903", "IT99999999999", "RE-SECRET-2026-42", "2026-08-19", "BZ123AB"):
            self.assertNotIn(forbidden, prompt)

    def test_cache_hits_preserved_when_mixed_with_new_items(self):
        """Regressionstest gegen den früheren 'results = {}' Bug!"""
        self.db.upsert_cache_batch(
            "TestMetzger",
            [{"supplier": "ALPERIA", "description": "STROM", "context": "", "konto_code": "104 / 810001", "confirmed": True}],
        )
        items = [
            {"id": "er_0", "Lieferant": "ALPERIA", "Beschreibung": "Strom", "Desc_Norm": "STROM"},
            {"id": "er_1", "Lieferant": "BAECKER", "Beschreibung": "Semmeln", "Desc_Norm": "SEMMELN"},
        ]
        fake = FakeLLMProvider([{"items": [{"id": "0", "gedankengang": "Ware", "konfidenz": 9, "konto": "100 / 801001"}]}])
        res = booking_ai.classify_items_sync(
            items_to_classify=items,
            client_name="TestMetzger",
            nutzerdaten_dir=self.nutzerdaten,
            db=self.db,
            provider=fake,
            is_er=True,
            client_description="Metzgerei & Fleischverarbeitung",
            client_rechtsform="Srl",
            config={"ollama_model_stage1": "gemma4:26b", "ollama_model_stage2": "", "ollama_batch_size": 8},
        )
        self.assertEqual(res.get("er_0"), "104 / 810001")
        self.assertEqual(res.get("er_1"), "100 / 801001")
        self.assertEqual(len(fake.calls), 1)
        # Regressionstest info.json-Bug: Kundenbeschreibung aus DB muss im System-Prompt stehen!
        self.assertIn("Metzgerei & Fleischverarbeitung", fake.calls[0]["system_prompt"])
        self.assertIn("Srl", fake.calls[0]["system_prompt"])

    def test_two_stage_routing(self):
        items = [
            {"id": "er_0", "Lieferant": "SHOP A", "Beschreibung": "Unklar", "Desc_Norm": "UNKLAR"},
        ]
        fake = FakeLLMProvider(
            [
                {"items": [{"id": "0", "gedankengang": "Unsicher", "konfidenz": 4, "konto": "100 / 801001"}]},
                {"items": [{"id": "0", "konto": "104 / 810001"}]},
            ]
        )
        res = booking_ai.classify_items_sync(
            items_to_classify=items,
            client_name="TestMetzger",
            nutzerdaten_dir=self.nutzerdaten,
            db=self.db,
            provider=fake,
            is_er=True,
            config={
                "ollama_model_stage1": "gemma4:e4b",
                "ollama_model_stage2": "gemma4:26b",
                "confidence_threshold": 8,
                "ollama_batch_size": 8,
            },
        )
        self.assertEqual(res["er_0"], "104 / 810001")
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(fake.calls[0]["model"], "gemma4:e4b")
        self.assertEqual(fake.calls[1]["model"], "gemma4:26b")

    def test_ollama_provider_payload_think_false_and_schema(self):
        captured = {}

        class MockResponse:
            status_code = 200
            text = ""

            def json(self):
                return {"message": {"content": json.dumps({"items": [{"id": "0", "konto": "100 / 801001"}]})}}

        async def mock_post(url, json=None):
            captured["url"] = url
            captured["payload"] = json
            return MockResponse()

        mock_client = MagicMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = AsyncMock(side_effect=mock_post)

        provider = OllamaProvider(base_url="http://127.0.0.1:11434", model="gemma4:26b", think=False)
        with patch("src.core.llm_provider.httpx.AsyncClient", return_value=mock_client):
            result = asyncio.run(
                provider.chat_json("sys", "user", booking_ai.STAGE2_JSON_SCHEMA)
            )

        self.assertEqual(captured["url"], "http://127.0.0.1:11434/api/chat")
        self.assertFalse(captured["payload"]["stream"])
        self.assertFalse(captured["payload"]["think"])
        self.assertEqual(captured["payload"]["format"], booking_ai.STAGE2_JSON_SCHEMA)
        self.assertEqual(captured["payload"]["model"], "gemma4:26b")
        self.assertEqual(result["items"][0]["konto"], "100 / 801001")


if __name__ == "__main__":
    unittest.main()
