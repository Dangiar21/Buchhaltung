import os
import shutil
import tempfile
import unittest
import zipfile

from src.core.sdi_parser import collect_invoice_files, parse_sdi_xml


def _make_advanced_xml(imponibile_override: str = "104.00") -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<p:FatturaElettronica versione="FPR12" xmlns:p="http://ivaservizi.agenziaentrate.gov.it/docs/xsd/fatture/v1.2">
  <FatturaElettronicaHeader>
    <CedentePrestatore>
      <DatiAnagrafici>
        <IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>01234567890</IdCodice></IdFiscaleIVA>
        <Anagrafica><Denominazione>Studio Consulenza Srl</Denominazione></Anagrafica>
      </DatiAnagrafici>
    </CedentePrestatore>
    <CessionarioCommittente>
      <DatiAnagrafici>
        <IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>09876543210</IdCodice></IdFiscaleIVA>
        <Anagrafica><Denominazione>Muster GmbH</Denominazione></Anagrafica>
      </DatiAnagrafici>
    </CessionarioCommittente>
  </FatturaElettronicaHeader>
  <FatturaElettronicaBody>
    <DatiGenerali>
      <DatiGeneraliDocumento>
        <TipoDocumento>TD01</TipoDocumento>
        <Divisa>EUR</Divisa>
        <Data>2026-04-10</Data>
        <Numero>2026/0042</Numero>
        <DatiRitenuta>
          <TipoRitenuta>RT02</TipoRitenuta>
          <ImportoRitenuta>20.00</ImportoRitenuta>
          <AliquotaRitenuta>20.00</AliquotaRitenuta>
        </DatiRitenuta>
        <DatiCassaPrevidenziale>
          <TipoCassa>TC02</TipoCassa>
          <AlCassa>4.00</AlCassa>
          <ImportoContributoCassa>4.00</ImportoContributoCassa>
          <AliquotaIVA>22.00</AliquotaIVA>
        </DatiCassaPrevidenziale>
        <ScontoMaggiorazione>
          <Tipo>SC</Tipo>
          <Importo>10.00</Importo>
        </ScontoMaggiorazione>
        <ImportoTotaleDocumento>114.68</ImportoTotaleDocumento>
      </DatiGeneraliDocumento>
    </DatiGenerali>
    <DatiBeniServizi>
      <DettaglioLinee>
        <NumeroLinea>1</NumeroLinea>
        <CodiceArticolo>
          <CodiceTipo>FORNITORE</CodiceTipo>
          <CodiceValore>ART-9001</CodiceValore>
        </CodiceArticolo>
        <Descrizione>Consulenza fiscale trimestrale</Descrizione>
        <Quantita>1.00</Quantita>
        <PrezzoUnitario>110.00</PrezzoUnitario>
        <PrezzoTotale>110.00</PrezzoTotale>
        <AliquotaIVA>22.00</AliquotaIVA>
      </DettaglioLinee>
      <DatiRiepilogo>
        <AliquotaIVA>22.00</AliquotaIVA>
        <ImponibileImporto>{imponibile_override}</ImponibileImporto>
        <Imposta>22.88</Imposta>
        <EsigibilitaIVA>S</EsigibilitaIVA>
      </DatiRiepilogo>
    </DatiBeniServizi>
    <DatiPagamento>
      <CondizioniPagamento>TP02</CondizioniPagamento>
      <DettaglioPagamento>
        <ModalitaPagamento>MP05</ModalitaPagamento>
        <DataScadenzaPagamento>2026-05-10</DataScadenzaPagamento>
        <ImportoPagamento>94.68</ImportoPagamento>
        <IBAN>IT60 X054 2811 1010 0000 0123 456</IBAN>
      </DettaglioPagamento>
    </DatiPagamento>
  </FatturaElettronicaBody>
</p:FatturaElettronica>
"""


class TestSdiAdvancedAndZip(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_advanced_fields_and_summencheck_ok(self):
        xml_path = os.path.join(self.tmpdir, "adv.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(_make_advanced_xml(imponibile_override="104.00"))

        errors = []
        items = parse_sdi_xml(xml_path, None, None, errors, client_vat_id="09876543210")
        self.assertEqual(errors, [])
        # Line + Cassa + Dokumentrabatt = 3 items
        self.assertEqual(len(items), 3)

        line = items[0]
        self.assertEqual(line["Aktiv/Passiv"], "Passiva")
        self.assertEqual(line["Artikelcode"], "ART-9001")
        self.assertEqual(line["Esigibilita_IVA"], "S")
        self.assertEqual(line["Zahlungsart"], "MP05")
        self.assertEqual(line["Faelligkeit"], "2026-05-10")
        self.assertEqual(line["Zahlungs_IBAN"], "IT60X0542811101000000123456")
        self.assertAlmostEqual(line["Ritenuta_EUR"], 20.00)
        self.assertTrue(line["Summencheck_OK"])

        cassa = next(i for i in items if "Cassa Previdenziale" in i["Beschreibung"])
        self.assertAlmostEqual(cassa["Gesamtpreis_Roh"], 4.00)
        self.assertAlmostEqual(cassa["MwSt"], 0.22)

        sconto = next(i for i in items if "Dokumentrabatt" in i["Beschreibung"])
        self.assertAlmostEqual(sconto["Gesamtpreis_Roh"], -10.00)

    def test_summencheck_detects_mismatch(self):
        xml_path = os.path.join(self.tmpdir, "mismatch.xml")
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(_make_advanced_xml(imponibile_override="200.00"))

        errors = []
        items = parse_sdi_xml(xml_path, None, None, errors)
        self.assertEqual(len(items), 3)
        self.assertTrue(any("Summen-Warnung" in e for e in errors))
        self.assertFalse(all(i["Summencheck_OK"] for i in items))
        self.assertAlmostEqual(items[0]["Summendifferenz_EUR"], -96.00)

    def test_zip_import_and_zip_slip_rejected(self):
        safe_zip = os.path.join(self.tmpdir, "safe.zip")
        with zipfile.ZipFile(safe_zip, "w") as zf:
            zf.writestr("sub/inv1.xml", _make_advanced_xml())
            zf.writestr("ignore.txt", "nope")

        files, temp_dirs = collect_invoice_files([safe_zip])
        try:
            self.assertEqual(len(files), 1)
            self.assertTrue(files[0].endswith("inv1.xml"))
            self.assertTrue(os.path.exists(files[0]))
        finally:
            for td in temp_dirs:
                shutil.rmtree(td, ignore_errors=True)

        bad_zip = os.path.join(self.tmpdir, "evil.zip")
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("../../evil.xml", "<root/>")

        with self.assertRaises(ValueError):
            collect_invoice_files([bad_zip])


if __name__ == "__main__":
    unittest.main()
