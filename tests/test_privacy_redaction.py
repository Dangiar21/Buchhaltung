import asyncio
import unittest

from src.core import booking_ai
from src.core.kontenplan_learner import synthesize_terms_for_chunk
from src.core.llm_provider import LLMProvider
from src.core.privacy import (
    build_pii_blocklist,
    build_sample_cloud_payload_preview,
    redact_pii_text,
    sanitize_item_for_llm,
)


class _CloudCaptureProvider(LLMProvider):
    is_cloud = True
    provider_id = "gemini"

    def __init__(self):
        self.calls = []

    @property
    def default_model(self) -> str:
        return "gemini-3.5-flash-lite"

    async def chat_json(self, system_prompt, user_prompt, json_schema, model=None, temperature=0.1):
        self.calls.append({"system": system_prompt, "user": user_prompt, "schema": json_schema})
        return {"begriffe": ["Energie", "Strom"]}

    def list_models(self):
        return ["gemini-3.5-flash-lite"]

    def check_health(self, required_model=None):
        return True, "OK"


class TestPrivacyRedaction(unittest.TestCase):
    def test_redact_pii_text_scrubs_sensitive_patterns_and_keeps_accounting_tokens(self):
        blocklist = build_pii_blocklist(
            client_name="Alpen Metzgerei GmbH",
            client_data={
                "Kundenname": "Alpen Metzgerei GmbH",
                "Partita_IVA": "IT01234567890",
                "Codice_Fiscale": "RSSMRA80A01B123X",
                "SDI_Code": "M5UXCR1",
                "IBAN": "IT60X0542811101000000123456",
            },
        )
        raw = (
            "Lieferung für Alpen Metzgerei GmbH, CF RSSMRA80A01B123X, "
            "P.IVA: IT01234567890, UID ATU12345678, DE123456789, 98765432101, "
            "IBAN IT60 X054 2811 1010 0000 0123 456, mail test@example.it, "
            "Tel. +39 0471 123456, Targa BZ123AB, "
            "Schrauben M8 Papier A4 Motoröl 5W30 MwSt 22% N6.7"
        )
        red = redact_pii_text(raw, blocklist)
        for forbidden in (
            "Alpen Metzgerei",
            "RSSMRA80A01B123X",
            "01234567890",
            "ATU12345678",
            "DE123456789",
            "98765432101",
            "IT60",
            "test@example.it",
            "0471",
            "BZ123AB",
        ):
            self.assertNotIn(forbidden, red)
        for keep in ("Schrauben", "M8", "Papier", "A4", "5W30", "22%", "N6.7"):
            self.assertIn(keep, red)

    def test_sanitize_item_ar_never_leaks_client_name_as_supplier(self):
        ar_item = {
            "Lieferant": "Mein Eigener Mandant Srl",
            "Liefer ID": "IT01234567890",
            "Kunde": "Endkunde Meier KG",
            "Kunden ID": "IT09876543210",
            "Rechnungsnummer": "AR-2026-99",
            "Datum": "2026-12-01",
            "Kennzeichen": "BZ999ZZ",
            "Zahlungs_IBAN": "IT60X0542811101000000123456",
            "Menge": 2,
            "Einzelpreis (EUR)": 500.0,
            "Gesamtpreis (EUR)": 1000.0,
            "Beschreibung": "Roh Beschreibung Endkunde Meier KG Mein Eigener Mandant Srl 01.12.2026",
            "Desc_Norm": "BERATUNG ENDKUNDE MEIER KG MEIN EIGENER MANDANT SRL",
            "MwSt (%)": "22%",
        }
        bl = build_pii_blocklist(client_name="Mein Eigener Mandant Srl", client_data={"Partita_IVA": "IT01234567890"})
        out = sanitize_item_for_llm(ar_item, is_er=False, strict_cloud=True, send_supplier=True, blocklist=bl)
        self.assertNotIn("Lieferant", out)
        self.assertNotIn("Desc_Norm", out)  # wird kompakt als "Beschreibung" ausgegeben
        rendered = str(out)
        for forbidden in (
            "Mein Eigener Mandant",
            "Endkunde Meier",
            "01234567890",
            "09876543210",
            "AR-2026-99",
            "2026-12-01",
            "BZ999ZZ",
            "IT60X05428",
            "1000.0",
            "500.0",
            "Roh Beschreibung",
        ):
            self.assertNotIn(forbidden, rendered)
        self.assertIn("BERATUNG", rendered)

    def test_sanitize_item_er_supplier_toggle(self):
        er_item = {
            "Lieferant": "Alperia Smart Services Srl",
            "Desc_Norm": "FORNITURA ENERGIA ELETTRICA",
            "Beschreibung": "Rohbeschreibung 01/2026",
            "MwSt (%)": "22%",
        }
        hidden = sanitize_item_for_llm(er_item, is_er=True, strict_cloud=True, send_supplier=False)
        self.assertNotIn("Lieferant", hidden)
        self.assertNotIn("Alperia", str(hidden))
        self.assertIn("FORNITURA ENERGIA ELETTRICA", str(hidden))

        shown = sanitize_item_for_llm(er_item, is_er=True, strict_cloud=True, send_supplier=True)
        self.assertEqual(shown.get("Lieferant"), "Alperia Smart Services Srl")

    def test_few_shot_examples_redacted_and_hide_supplier_on_cloud(self):
        confirmed = [
            {
                "supplier": "MEIER MAXIMILIAN",
                "description": "DIESEL BZ123AB P.IVA IT01234567890",
                "context": "LKW BZ123AB",
                "konto_code": "104 / 813002",
            }
        ]
        out = booking_ai.select_few_shot_examples(
            confirmed,
            [{"Beschreibung": "Diesel LKW", "Desc_Norm": "DIESEL LKW"}],
            is_er=True,
            strict_cloud=True,
            send_supplier=False,
        )
        self.assertNotIn("MEIER MAXIMILIAN", out)
        self.assertNotIn("BZ123AB", out)
        self.assertNotIn("01234567890", out)
        self.assertIn("104 / 813002", out)

    def test_kontenplan_learner_cloud_strips_supplier_and_pii(self):
        provider = _CloudCaptureProvider()
        bl = build_pii_blocklist(client_name="TestKunde GmbH", client_data={"Partita_IVA": "IT01234567890"})
        asyncio.run(
            synthesize_terms_for_chunk(
                provider,
                "104 / 810001",
                [
                    {
                        "beschreibung": "Stromlieferung TestKunde GmbH IT01234567890 mail a@b.it",
                        "lieferant": "Max Mustermann Kundenname",
                    }
                ],
                blocklist=bl,
                send_supplier=False,
            )
        )
        self.assertEqual(len(provider.calls), 1)
        sent = provider.calls[0]["user"]
        for forbidden in ("TestKunde", "01234567890", "a@b.it", "Max Mustermann", "Lieferant:"):
            self.assertNotIn(forbidden, sent)
        self.assertIn("STROMLIEFERUNG", sent)

    def test_sample_preview_contains_no_pii_in_after_sections(self):
        preview = build_sample_cloud_payload_preview(send_supplier=False, client_name="SuperGeheim GmbH")
        self.assertIn("NACHHER", preview)
        after_er = preview.split("--- EINGANGSRECHNUNG (ER) – NACHHER")[1].split("--- AUSGANGSRECHNUNG")[0]
        self.assertNotIn("SuperGeheim", after_er)
        self.assertNotIn("Alperia", after_er)
        self.assertNotIn("BZ123AB", after_er)
        self.assertNotIn("01234567890", after_er)

    def test_build_pii_blocklist_scrubs_db_client_sdi_pec_adresse(self):
        client_data = {
            "Kundenname": "Bergbauernhof KG",
            "folder_name": "Bergbauernhof KG",
            "Partita_IVA": "01234567890",
            "Codice_Fiscale": "01234567890",
            "SDI": "KRRH6B9",
            "PEC": "buchhaltung@bergbauernhof-pec.it",
            "Adresse": "Musterweg 42, 39100 Bozen",
            "IBAN": "IT60X0542811101000000123456",
        }
        bl = build_pii_blocklist(client_name="Bergbauernhof KG", client_data=client_data)
        raw = "Lieferung Musterweg 42, 39100 Bozen SDI KRRH6B9 PEC buchhaltung@bergbauernhof-pec.it Diesel"
        red = redact_pii_text(raw, bl)
        for forbidden in ("Musterweg 42", "KRRH6B9", "bergbauernhof-pec.it"):
            self.assertNotIn(forbidden, red)
        self.assertIn("Diesel", red)


if __name__ == "__main__":
    unittest.main()
