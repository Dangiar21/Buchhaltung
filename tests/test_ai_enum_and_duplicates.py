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

    def test_fail_closed_when_valid_konten_empty(self):
        self.assertIsNone(_normalize_konto_against_valid("999999", []))
        self.assertIsNone(_normalize_konto_against_valid("100 / 801001", []))

    def test_unparseable_kontenplan_aborts_without_calling_llm(self):
        from src.core import booking_ai
        from src.core.llm_provider import LLMProvider

        class BoomProvider(LLMProvider):
            called = False

            @property
            def default_model(self):
                return "m"

            async def chat_json(self, system_prompt, user_prompt, json_schema, model=None, temperature=0.1):
                BoomProvider.called = True
                return {"0": "999/999999"}

            def list_models(self):
                return ["m"]

            def check_health(self, required_model=None):
                return True, "OK"

        nd = os.path.join(self.tmpdir, "nd_bad")
        os.makedirs(nd, exist_ok=True)
        with open(os.path.join(nd, "ER_Kontenplan.txt"), "w", encoding="utf-8") as f:
            f.write("Nur Freitext ohne erkennbare Kontonummern\n")

        res = booking_ai.classify_items_sync(
            items_to_classify=[{"id": "er_0", "Lieferant": "A", "Beschreibung": "Test", "Desc_Norm": "TEST"}],
            client_name="",
            nutzerdaten_dir=nd,
            provider=BoomProvider(),
            config={"ai_provider": "ollama", "ollama_model_stage1": "m"},
        )
        self.assertEqual(res, {})
        self.assertFalse(BoomProvider.called)

    def test_hardened_parse_kontenplan_variants(self):
        from src.ui.kontenplan_editor import parse_kontenplan

        sample = (
            "100.801001 – Strom und Energie\n"
            "(Z. B. 2026 Energie, kWh)\n"
            "100/801001/01: Gaslieferung\n"
            "6000 Löhne und Gehälter\n"
            "2026 Energie Notiz sollte kein Konto sein\n"
        )
        entries = parse_kontenplan(sample)
        codes = [e["konto"] for e in entries]
        self.assertEqual(codes, ["100.801001", "100/801001/01", "6000"])

    def test_flat_json_parsing_and_single_prefilter_kv_cache(self):
        from src.core import booking_ai
        from src.core.llm_provider import LLMProvider

        class CaptureProvider(LLMProvider):
            def __init__(self, is_cloud=False):
                self.is_cloud = is_cloud
                self.calls = []

            @property
            def default_model(self):
                return "m"

            async def chat_json(self, system_prompt, user_prompt, json_schema, model=None, temperature=0.1):
                self.calls.append((system_prompt, json_schema))
                return {"0": "104/810000", "1": "104/810001"}

            def list_models(self):
                return ["m"]

            def check_health(self, required_model=None):
                return True, "OK"

        nd = os.path.join(self.tmpdir, "nd_big")
        os.makedirs(nd, exist_ok=True)
        with open(os.path.join(nd, "ER_Kontenplan.txt"), "w", encoding="utf-8") as f:
            for i in range(65):
                f.write(f"104 / {810000 + i} – Konto {i}\nBeschreibung {i}\n\n")

        items = [
            {"id": f"er_{i}", "Lieferant": f"L{i}", "Beschreibung": f"Pos {i}", "Desc_Norm": f"POS {i}"}
            for i in range(4)
        ]

        # Lokal (>60 Konten): einmalig vorgefiltert -> identischer System-Prompt über alle Batches!
        p_local = CaptureProvider(is_cloud=False)
        res_local = booking_ai.classify_items_sync(
            items_to_classify=items,
            client_name="",
            nutzerdaten_dir=nd,
            provider=p_local,
            config={"ai_provider": "ollama", "ollama_model_stage1": "m", "ollama_batch_size": 2, "ollama_fast_json": True},
        )
        self.assertEqual(len(p_local.calls), 2)
        self.assertEqual(p_local.calls[0][0], p_local.calls[1][0])
        self.assertIsNone(p_local.calls[0][1])
        self.assertEqual(res_local["er_0"], "104 / 810000")
        self.assertEqual(res_local["er_1"], "104 / 810001")

        # Cloud: erhält ALLE 65 Konten (kein Abschneiden!)
        p_cloud = CaptureProvider(is_cloud=True)
        booking_ai.classify_items_sync(
            items_to_classify=items[:2],
            client_name="",
            nutzerdaten_dir=nd,
            provider=p_cloud,
            config={"ai_provider": "gemini", "api_model_stage1": "m", "api_privacy_confirmed": True, "api_batch_size": 2},
        )
        self.assertIn("104 / 810064", p_cloud.calls[0][0])

    def test_ar_cache_supplier_stored_without_leaking_to_llm(self):
        from src.core import booking_ai
        from src.core.llm_provider import LLMProvider

        class CaptureARProvider(LLMProvider):
            is_cloud = True

            def __init__(self):
                self.prompts = []

            @property
            def default_model(self):
                return "gemini-3.5-flash-lite"

            async def chat_json(self, system_prompt, user_prompt, json_schema, model=None, temperature=0.1):
                self.prompts.append(user_prompt)
                return {"0": "200 / 401001"}

            def list_models(self):
                return ["gemini-3.5-flash-lite"]

            def check_health(self, required_model=None):
                return True, "OK"

        nd = os.path.join(self.tmpdir, "nd_ar")
        os.makedirs(nd, exist_ok=True)
        with open(os.path.join(nd, "AR_Kontenplan.txt"), "w", encoding="utf-8") as f:
            f.write("200 / 401001 – Umsatzerlöse\n")

        client = "EigenerMandantGmbH"
        self.db.upsert_client({"Kundenname": client})
        item = {
            "id": "ar_0",
            "Desc_Norm": "BERATUNGSLEISTUNG PROJEKT",
            "Beschreibung": "BERATUNGSLEISTUNG PROJEKT",
            "_cache_supplier": client,
            "MwSt (%)": 0.22,
        }
        provider = CaptureARProvider()
        res1 = booking_ai.classify_items_sync(
            items_to_classify=[item],
            client_name=client,
            nutzerdaten_dir=nd,
            db=self.db,
            provider=provider,
            is_er=False,
            config={
                "ai_provider": "gemini",
                "api_model_stage1": "gemini-3.5-flash-lite",
                "api_waterfall_enabled": False,
                "api_privacy_confirmed": True,
            },
        )
        self.assertEqual(res1["ar_0"], "200 / 401001")
        self.assertEqual(len(provider.prompts), 1)
        self.assertNotIn(client, provider.prompts[0])
        self.assertNotIn("_cache_supplier", provider.prompts[0])

        entries = self.db.get_cache_entries(client)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["supplier"], client.upper())
        self.assertNotEqual(entries[0]["supplier"], "UNBEKANNT")

        # Zweiter Lauf trifft den SQLite-Cache ohne weiteren LLM-Call
        res2 = booking_ai.classify_items_sync(
            items_to_classify=[item],
            client_name=client,
            nutzerdaten_dir=nd,
            db=self.db,
            provider=provider,
            is_er=False,
            config={
                "ai_provider": "gemini",
                "api_model_stage1": "gemini-3.5-flash-lite",
                "api_waterfall_enabled": False,
                "api_privacy_confirmed": True,
            },
        )
        self.assertEqual(res2["ar_0"], "200 / 401001")
        self.assertEqual(len(provider.prompts), 1)

    def test_non_aux_vehicle_row_not_overwritten_by_main_conto_and_aux_scoped_to_invoice(self):
        from src.core import booking_engine

        # XML mit Hauptposition (Material 500 EUR, durch Regel gelöst) + separater PKW-Position (50 EUR, kein Aux!)
        # + echter Nebenposition (Versand 15 EUR, Aux -> soll main_conto erben).
        xml_path = os.path.join(self.tmpdir, "veh_mix.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(
                """<?xml version="1.0" encoding="UTF-8"?>
<FatturaElettronica>
  <FatturaElettronicaHeader>
    <CedentePrestatore><DatiAnagrafici>
      <IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>01111111111</IdCodice></IdFiscaleIVA>
      <Anagrafica><Denominazione>Lieferant A</Denominazione></Anagrafica>
    </DatiAnagrafici></CedentePrestatore>
    <CessionarioCommittente><DatiAnagrafici>
      <IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>02222222222</IdCodice></IdFiscaleIVA>
      <Anagrafica><Denominazione>Kunde B</Denominazione></Anagrafica>
    </DatiAnagrafici></CessionarioCommittente>
  </FatturaElettronicaHeader>
  <FatturaElettronicaBody>
    <DatiGenerali><DatiGeneraliDocumento>
      <TipoDocumento>TD01</TipoDocumento><Data>2026-05-01</Data><Numero>10</Numero>
    </DatiGeneraliDocumento></DatiGenerali>
    <DatiBeniServizi>
      <DettaglioLinee>
        <NumeroLinea>1</NumeroLinea><Descrizione>Stahltraeger</Descrizione>
        <Quantita>1</Quantita><PrezzoUnitario>500</PrezzoUnitario><PrezzoTotale>500</PrezzoTotale>
        <AliquotaIVA>22</AliquotaIVA>
      </DettaglioLinee>
      <DettaglioLinee>
        <NumeroLinea>2</NumeroLinea><Descrizione>Motorreinigung</Descrizione>
        <Quantita>1</Quantita><PrezzoUnitario>50</PrezzoUnitario><PrezzoTotale>50</PrezzoTotale>
        <AliquotaIVA>22</AliquotaIVA>
        <AltriDatiGestionali><TipoDato>TARGA</TipoDato><RiferimentoTesto>BZ123AB</RiferimentoTesto></AltriDatiGestionali>
      </DettaglioLinee>
      <DettaglioLinee>
        <NumeroLinea>3</NumeroLinea><Descrizione>Versand</Descrizione>
        <Quantita>1</Quantita><PrezzoUnitario>15</PrezzoUnitario><PrezzoTotale>15</PrezzoTotale>
        <AliquotaIVA>22</AliquotaIVA>
      </DettaglioLinee>
      <DatiRiepilogo><AliquotaIVA>22</AliquotaIVA><ImponibileImporto>565</ImponibileImporto><Imposta>124.30</Imposta></DatiRiepilogo>
    </DatiBeniServizi>
  </FatturaElettronicaBody>
</FatturaElettronica>"""
            )
        rules = {
            "client_kombi": [], "client_natura": [], "client_lieferant": [],
            "client_stichwort": [{"suchbegriff": "stahltraeger", "konto_code": "100 / 801001", "richtung": "ER"}],
            "global_kombi": [], "global_natura": [], "global_stichwort": [], "global_lieferant": [],
        }
        rows = booking_engine.parse_xml_to_list(
            xml_path,
            targa_dict={"BZ123AB": "PKW"},
            neue_targas_set=set(),
            fehler_log=[],
            rules_dict=rules,
            client_vat_id="02222222222",
        )
        by_desc = {r["Beschreibung"]: r for r in rows}
        self.assertEqual(by_desc["Stahltraeger"]["Unterkonto"], "100 / 801001")
        self.assertFalse(by_desc["Motorreinigung"]["_is_aux"])
        self.assertEqual(by_desc["Motorreinigung"]["Unterkonto"], "???")
        self.assertTrue(by_desc["Versand"]["_is_aux"])
        self.assertEqual(by_desc["Versand"]["Unterkonto"], "100 / 801001")


if __name__ == "__main__":
    unittest.main()
