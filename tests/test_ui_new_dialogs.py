import os
import shutil
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from src.core.config import ConfigManager
from src.core.controller import AppController
from src.ui.audit_log_dialog import AuditLogDialog
from src.ui.invoice_preview_dialog import InvoicePreviewDialog
from src.ui.rules_vehicles_frame import RulesVehiclesFrame


class TestUiNewDialogs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.cfg = ConfigManager(os.path.join(self.tmpdir, "config.json"))
        self.controller = AppController(os.path.join(self.tmpdir, "Kunden"), config_manager=self.cfg)
        self.controller.db.upsert_client({"Kundenname": "DemoGmbH"})
        self.controller.db.log_audit("test_action", "Beispiel-Details", client_name="DemoGmbH")

    def tearDown(self):
        self.controller.shutdown()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_rules_vehicles_frame_tabs_and_crud(self):
        frame = RulesVehiclesFrame(None, self.controller, self.cfg, lambda: "DemoGmbH")
        self.assertEqual(frame.tab_widget.count(), 3)

        # Add rule via form
        frame.rule_lief_edit.setText("Alperia")
        frame.rule_konto_edit.setText("104 / 810001")
        frame.add_rule_from_form()
        self.assertEqual(frame.rules_table.rowCount(), 1)

        # Live rule tester
        frame.test_lief_edit.setText("Alperia AG")
        frame.test_desc_edit.setText("Strom")
        frame.run_live_rule_test()
        self.assertIn("104 / 810001", frame.lbl_test_result.text())

        # Add vehicle & unknown filter
        frame.vehicle_kz_edit.setText("AB123CD")
        frame.vehicle_typ_combo.setCurrentText("UNBEKANNT")
        frame.add_vehicle_from_form()
        frame.chk_only_unknown.setChecked(True)
        self.assertEqual(frame.vehicles_table.rowCount(), 1)

        # B.Point IVA table seeded
        self.assertGreaterEqual(frame.bpoint_table.rowCount(), 10)
        frame.close()

    def test_invoice_preview_dialog_loads_xml(self):
        xml_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "Kunden",
            "hanbs",
            "Rechnungen",
            "02_Eingang_ENI_Toner_N6.xml",
        )
        if not os.path.exists(xml_path):
            xml_path = os.path.join(self.tmpdir, "sample.xml")
            with open(xml_path, "w", encoding="utf-8") as f:
                f.write(
                    "<FatturaElettronica><FatturaElettronicaHeader>"
                    "<CedentePrestatore><DatiAnagrafici><Anagrafica><Denominazione>Test</Denominazione></Anagrafica></DatiAnagrafici></CedentePrestatore>"
                    "<CessionarioCommittente><DatiAnagrafici><Anagrafica><Denominazione>Kunde</Denominazione></Anagrafica></DatiAnagrafici></CessionarioCommittente>"
                    "</FatturaElettronicaHeader><FatturaElettronicaBody>"
                    "<DatiGenerali><DatiGeneraliDocumento><TipoDocumento>TD01</TipoDocumento><Data>2026-01-01</Data><Numero>1</Numero></DatiGeneraliDocumento></DatiGenerali>"
                    "<DatiBeniServizi><DettaglioLinee><Descrizione>Artikel</Descrizione><Quantita>1</Quantita><PrezzoUnitario>10</PrezzoUnitario><PrezzoTotale>10</PrezzoTotale><AliquotaIVA>22</AliquotaIVA></DettaglioLinee>"
                    "<DatiRiepilogo><AliquotaIVA>22</AliquotaIVA><ImponibileImporto>10</ImponibileImporto><Imposta>2.20</Imposta></DatiRiepilogo></DatiBeniServizi>"
                    "</FatturaElettronicaBody></FatturaElettronica>"
                )
        dlg = InvoicePreviewDialog(None, initial_path=xml_path)
        self.assertGreater(dlg.pos_table.rowCount(), 0)
        self.assertIn("OK", dlg.lbl_check_badge.text())
        dlg.close()

    def test_audit_log_dialog_filters(self):
        dlg = AuditLogDialog(None, self.controller.db, initial_client="DemoGmbH")
        self.assertEqual(dlg.table.rowCount(), 1)
        dlg.search_edit.setText("nichtvorhanden")
        self.assertEqual(dlg.table.rowCount(), 0)
        dlg.search_edit.setText("Beispiel")
        self.assertEqual(dlg.table.rowCount(), 1)
        dlg.close()


if __name__ == "__main__":
    unittest.main()
