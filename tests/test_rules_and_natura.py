import os
import shutil
import tempfile
import unittest

import openpyxl

from src.core import rules_engine
from src.core.sdi_parser import parse_sdi_xml


class TestRulesAndNatura(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_rule_matching_priorities_and_natura(self):
        rules = {
            "client_kombi": [
                {"lieferant": "amazon", "suchbegriff": "monitor", "konto_code": "0650"},
                {"lieferant": "amazon", "suchbegriff": "papier", "konto_code": "4000"},
            ],
            "client_natura": [
                {"lieferant": "", "suchbegriff": "", "natura_code": "N6.7", "konto_code": "810099"},
            ],
            "client_lieferant": [
                {"lieferant": "eni", "suchbegriff": "", "konto_code": "4300"},
                {"lieferant": "amazon", "suchbegriff": "", "konto_code": "4999"},
            ],
            "client_stichwort": [
                {"lieferant": "", "suchbegriff": "diesel", "konto_code": "4300"},
            ],
            "global_kombi": [
                {"lieferant": "telekom", "suchbegriff": "router", "konto_code": "0651"},
            ],
            "global_natura": [
                {"lieferant": "", "suchbegriff": "", "natura_code": "N3", "konto_code": "401003"},
            ],
            "global_stichwort": [
                {"lieferant": "", "suchbegriff": "*miete", "konto_code": "7100"},
            ],
            "global_lieferant": [
                {"lieferant": "telekom", "suchbegriff": "", "konto_code": "7300"},
            ],
        }

        self.assertEqual(
            rules_engine.assign_account("DELL MONITOR", "Dell Monitor", "Amazon EU", "LU123456", "K1", rules)[0], "0650"
        )
        # Client Natura Regel (exakt N6.7)
        self.assertEqual(
            rules_engine.assign_account("BAULEISTUNG", "Bauleistung", "Bau GmbH", "", "K1", rules, natura="N6.7")[0],
            "810099",
        )
        # Global Natura Präfix-Match (Regel N3 trifft N3.1)
        self.assertEqual(
            rules_engine.assign_account("EXPORT SCHWEIZ", "Export Schweiz", "Fremd", "", "K1", rules, natura="N3.1")[0],
            "401003",
        )
        self.assertEqual(
            rules_engine.assign_account("KAFFEE", "Kaffee", "Amazon EU", "LU123456", "K1", rules)[0], "4999"
        )
        self.assertEqual(
            rules_engine.assign_account("DIESEL EXTRA", "Diesel Extra", "Freie", "", "K1", rules)[0], "4300"
        )
        self.assertEqual(
            rules_engine.assign_account("ROUTER", "Router", "Telekom", "", "K1", rules)[0], "0651"
        )
        self.assertEqual(
            rules_engine.assign_account("BUEROMIETE", "Bueromiete", "Immo", "", "K1", rules)[0], "7100"
        )
        self.assertEqual(
            rules_engine.assign_account("TELEFONIE", "Telefonie", "Telekom", "", "K1", rules)[0], "7300"
        )
        self.assertEqual(
            rules_engine.assign_account("UNBEKANNT", "Unbekannt", "Unbekannt", "", "K1", rules)[0], "???"
        )

    def test_ensure_rule_file_migration(self):
        old_file = os.path.join(self.test_dir, "OldRules.xlsx")
        wb = openpyxl.Workbook()
        ws_lief = wb.active
        ws_lief.title = "Lieferanten-Regeln"
        ws_lief.append(["Lieferant (Name oder MwSt-Nr)", "Konto"])
        ws_lief.append(["Eni SpA", "4300"])
        ws_lief.append(["IT01234567890", "7000"])

        ws_stich = wb.create_sheet("Stichwort-Regeln")
        ws_stich.append(["Stichwort in Beschreibung", "Konto"])
        ws_stich.append(["Diesel", "4300"])
        ws_stich.append(["Porto", "7400"])
        wb.create_sheet("KI-Zuweisungen").append(["Dummy", "Daten"])
        wb.save(old_file)

        rules_engine.ensure_rule_file(old_file)
        wb_m = openpyxl.load_workbook(old_file)
        self.assertEqual(wb_m.sheetnames, ["Regeln"])
        wb_m.close()

        parsed = rules_engine.parse_excel_rules(old_file)
        self.assertEqual(len(parsed), 4)

    def test_xml_natura_extraction(self):
        xml_content = """<?xml version="1.0" encoding="UTF-8"?>
<p:FatturaElettronica xmlns:p="http://ivaservizi.agenziaentrate.gov.it/docs/xsd/fatture/v1.2" versione="FPR12">
    <FatturaElettronicaHeader>
        <CedentePrestatore>
            <DatiAnagrafici>
                <IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>01234567890</IdCodice></IdFiscaleIVA>
                <Anagrafica><Denominazione>Test Lieferant GmbH</Denominazione></Anagrafica>
            </DatiAnagrafici>
        </CedentePrestatore>
        <CessionarioCommittente>
            <DatiAnagrafici>
                <IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>09876543210</IdCodice></IdFiscaleIVA>
                <Anagrafica><Denominazione>Test Kunde SpA</Denominazione></Anagrafica>
            </DatiAnagrafici>
        </CessionarioCommittente>
    </FatturaElettronicaHeader>
    <FatturaElettronicaBody>
        <DatiGenerali>
            <DatiGeneraliDocumento>
                <TipoDocumento>TD01</TipoDocumento>
                <Divisa>EUR</Divisa>
                <Data>2026-08-15</Data>
                <Numero>123/2026</Numero>
                <DatiBollo>
                    <BolloVirtuale>SI</BolloVirtuale>
                    <ImportoBollo>2.00</ImportoBollo>
                </DatiBollo>
            </DatiGeneraliDocumento>
        </DatiGenerali>
        <DatiBeniServizi>
            <DettaglioLinee>
                <NumeroLinea>1</NumeroLinea>
                <Descrizione>Exportware nach Schweiz</Descrizione>
                <Quantita>1.00</Quantita>
                <PrezzoUnitario>1000.00</PrezzoUnitario>
                <PrezzoTotale>1000.00</PrezzoTotale>
                <AliquotaIVA>0.00</AliquotaIVA>
                <Natura>N3.1</Natura>
            </DettaglioLinee>
            <DettaglioLinee>
                <NumeroLinea>2</NumeroLinea>
                <Descrizione>Reverse Charge Bauleistung</Descrizione>
                <Quantita>1.00</Quantita>
                <PrezzoUnitario>500.00</PrezzoUnitario>
                <PrezzoTotale>500.00</PrezzoTotale>
                <AliquotaIVA>0.00</AliquotaIVA>
            </DettaglioLinee>
            <DettaglioLinee>
                <NumeroLinea>3</NumeroLinea>
                <Descrizione>Normale Ware 22%</Descrizione>
                <Quantita>1.00</Quantita>
                <PrezzoUnitario>200.00</PrezzoUnitario>
                <PrezzoTotale>200.00</PrezzoTotale>
                <AliquotaIVA>22.00</AliquotaIVA>
            </DettaglioLinee>
            <DatiRiepilogo>
                <AliquotaIVA>0.00</AliquotaIVA>
                <Natura>N6.7</Natura>
                <ImponibileImporto>500.00</ImponibileImporto>
                <Imposta>0.00</Imposta>
            </DatiRiepilogo>
            <DatiRiepilogo>
                <AliquotaIVA>22.00</AliquotaIVA>
                <ImponibileImporto>200.00</ImponibileImporto>
                <Imposta>44.00</Imposta>
            </DatiRiepilogo>
        </DatiBeniServizi>
    </FatturaElettronicaBody>
</p:FatturaElettronica>
"""
        xml_path = os.path.join(self.test_dir, "test_natura.xml")
        with open(xml_path, "w", encoding="utf-8") as fp:
            fp.write(xml_content)

        items = parse_sdi_xml(xml_path, {}, set(), [])
        self.assertEqual(len(items), 4)
        self.assertEqual(items[0]["Natura"], "N3.1")
        self.assertEqual(items[1]["Natura"], "N6.7")
        self.assertEqual(items[2]["Natura"], "")
        self.assertEqual(items[3]["Beschreibung"], "Marca da Bollo")
        self.assertEqual(items[3]["Natura"], "")

    def test_it_prefix_word_boundaries_wildcards_and_or(self):
        self.assertEqual(rules_engine.normalize_id("IT01234567890"), rules_engine.normalize_id("01234567890"))
        rules = {
            "global_stichwort": [
                {"lieferant": "", "suchbegriff": "gas", "konto_code": "104 / 810002"},
                {"lieferant": "", "suchbegriff": "diesel|gasolio", "konto_code": "104 / 813001"},
                {"lieferant": "", "suchbegriff": "wartung*", "konto_code": "104 / 814001"},
                {"lieferant": "", "suchbegriff": "art", "konto_code": "999 / 999999"},
            ],
            "global_lieferant": [
                {"lieferant": "eni", "suchbegriff": "", "konto_code": "104 / 813001"},
                {"lieferant": "IT01234567890", "suchbegriff": "", "konto_code": "104 / 810001"},
            ],
        }
        # Wortgrenzen: 'gas' darf NICHT 'gasolio' oder 'gasthaus' treffen!
        self.assertEqual(
            rules_engine.assign_account("GASOLIO AUTOTRAZIONE", "Gasolio autotrazione", "Frei", "", "", rules)[0],
            "104 / 813001",
        )
        self.assertEqual(
            rules_engine.assign_account("GASTHAUS MITTAGESSEN", "Gasthaus Mittagessen", "Wirt", "", "", rules)[0],
            "???",
        )
        # Wortgrenzen: 'eni' darf NICHT 'ingenieur' oder 'scenic' treffen!
        self.assertEqual(
            rules_engine.assign_account("BERATUNG", "Beratung", "Ingenieur Müller", "", "", rules)[0],
            "???",
        )
        self.assertEqual(
            rules_engine.assign_account("KARTON", "Karton", "Verpackung", "", "", rules)[0],
            "???",
        )
        # Wildcard 'wartung*' trifft 'wartungsarbeiten'
        self.assertEqual(
            rules_engine.assign_account("WARTUNGSARBEITEN", "Wartungsarbeiten", "Firma", "", "", rules)[0],
            "104 / 814001",
        )
        # IT-Präfix-Match: Regel mit 'IT01234567890' trifft SDI-ID '01234567890'
        self.assertEqual(
            rules_engine.assign_account("SONSTIGES", "Sonstiges", "Strom AG", "01234567890", "", rules)[0],
            "104 / 810001",
        )

    def test_direction_and_vehicle_filtering(self):
        rules = {
            "global_natura": [
                {"lieferant": "", "suchbegriff": "", "natura_code": "N3.1", "richtung": "AR", "konto_code": "200 / 401003"},
            ],
            "global_lieferant": [
                {"lieferant": "eni", "suchbegriff": "", "richtung": "ER", "fahrzeugtyp": "", "konto_code": "104 / 813001"},
                {"lieferant": "eni", "suchbegriff": "", "richtung": "ER", "fahrzeugtyp": "LKW", "konto_code": "104 / 813002"},
            ],
        }
        # AR-Regel darf NICHT auf ER greifen
        self.assertEqual(
            rules_engine.assign_account("EXPORT", "Export", "Fremd", "", "", rules, natura="N3.1", is_er=True)[0],
            "???",
        )
        self.assertEqual(
            rules_engine.assign_account("EXPORT", "Export", "Fremd", "", "", rules, natura="N3.1", is_er=False)[0],
            "200 / 401003",
        )
        # Fahrzeugtyp-spezifische Regel gewinnt vor allgemeiner Regel
        self.assertEqual(
            rules_engine.assign_account("DIESEL", "Diesel", "ENI Spa", "", "", rules, is_er=True, fahrzeugtyp="LKW")[0],
            "104 / 813002",
        )
        self.assertEqual(
            rules_engine.assign_account("BENZIN", "Benzin", "ENI Spa", "", "", rules, is_er=True, fahrzeugtyp="PKW")[0],
            "104 / 813001",
        )

    def test_booking_engine_rejects_global_rule_account_not_in_client_plan(self):
        from src.core import booking_engine

        xml_path = os.path.join(self.test_dir, "rule_check.xml")
        with open(xml_path, "w", encoding="utf-8") as fp:
            fp.write(
                """<?xml version="1.0" encoding="UTF-8"?>
<p:FatturaElettronica xmlns:p="http://ivaservizi.agenziaentrate.gov.it/docs/xsd/fatture/v1.2" versione="FPR12">
  <FatturaElettronicaHeader>
    <CedentePrestatore><DatiAnagrafici><IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>01234567890</IdCodice></IdFiscaleIVA>
    <Anagrafica><Denominazione>Alperia AG</Denominazione></Anagrafica></DatiAnagrafici></CedentePrestatore>
    <CessionarioCommittente><DatiAnagrafici><IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>09876543210</IdCodice></IdFiscaleIVA>
    <Anagrafica><Denominazione>Kunde GmbH</Denominazione></Anagrafica></DatiAnagrafici></CessionarioCommittente>
  </FatturaElettronicaHeader>
  <FatturaElettronicaBody>
    <DatiGenerali><DatiGeneraliDocumento><TipoDocumento>TD01</TipoDocumento><Divisa>EUR</Divisa>
    <Data>2026-08-15</Data><Numero>1/2026</Numero></DatiGeneraliDocumento></DatiGenerali>
    <DatiBeniServizi>
      <DettaglioLinee><NumeroLinea>1</NumeroLinea><Descrizione>Stromlieferung</Descrizione>
      <Quantita>1</Quantita><PrezzoUnitario>100</PrezzoUnitario><PrezzoTotale>100</PrezzoTotale><AliquotaIVA>22</AliquotaIVA></DettaglioLinee>
      <DatiRiepilogo><AliquotaIVA>22</AliquotaIVA><ImponibileImporto>100</ImponibileImporto><Imposta>22</Imposta></DatiRiepilogo>
    </DatiBeniServizi>
  </FatturaElettronicaBody>
</p:FatturaElettronica>"""
            )
        rules = {"global_lieferant": [{"lieferant": "alperia", "suchbegriff": "", "richtung": "ER", "konto_code": "104 / 810001"}]}
        rows = booking_engine.parse_xml_to_list(
            xml_path, {}, set(), [], rules, client_vat_id="09876543210", valid_er_konten={"6000"}
        )
        self.assertEqual(rows[0]["Unterkonto"], "???")


if __name__ == "__main__":
    unittest.main()
