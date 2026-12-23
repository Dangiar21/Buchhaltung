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
        self.assertFalse(hasattr(frame, "test_lief_edit"))
        self.assertIn("N6.9", [frame.rule_natura_combo.itemText(i) for i in range(frame.rule_natura_combo.count())])

        # Add rule via form (mit Richtung & Fahrzeugtyp)
        frame.rule_lief_edit.setText("Alperia")
        frame.rule_richtung_combo.setCurrentText("ER")
        frame.rule_fahrzeug_combo.setCurrentText("LKW")
        frame.rule_konto_edit.setText("104 / 810001")
        frame.add_rule_from_form()
        self.assertEqual(frame.rules_table.rowCount(), 1)
        self.assertEqual(frame.rules_table.item(0, 3).text(), "ER")
        self.assertEqual(frame.rules_table.item(0, 4).text(), "LKW")

        # Duplicate rule is ignored
        frame.rule_lief_edit.setText("Alperia")
        frame.rule_richtung_combo.setCurrentText("ER")
        frame.rule_fahrzeug_combo.setCurrentText("LKW")
        frame.rule_konto_edit.setText("104 / 810001")
        frame.add_rule_from_form()
        self.assertEqual(frame.rules_table.rowCount(), 1)

        # Search & direction filter
        frame.rule_search_edit.setText("nichtvorhanden")
        self.assertEqual(frame.rules_table.rowCount(), 0)
        frame.rule_search_edit.setText("Alperia")
        self.assertEqual(frame.rules_table.rowCount(), 1)
        frame.rule_filter_richtung.setCurrentIndex(frame.rule_filter_richtung.findData("AR"))
        self.assertEqual(frame.rules_table.rowCount(), 0)
        frame.rule_filter_richtung.setCurrentIndex(0)
        frame.rule_search_edit.clear()

        # Update rule & starter rules & cache defaults
        rid = self.controller.db.list_rules(None)[0]["id"]
        self.assertTrue(
            self.controller.db.update_rule(rid, "104 / 810002", lieferant="alperia*", suchbegriff="gas", richtung="ER")
        )
        added, _ = self.controller.db.seed_starter_rules(None)
        self.assertGreater(added, 5)
        frame.refresh_rules()
        self.assertGreater(frame.rules_table.rowCount(), 5)

        from src.ui.cache_editor import CacheEditorFrame

        defaults = CacheEditorFrame.build_rule_defaults_from_cache(
            "Eigener Mandant", "Exportware", "AR | NATURA:N3.1 | LKW", "200 / 401003"
        )
        self.assertEqual(defaults["richtung"], "AR")
        self.assertEqual(defaults["lieferant"], "")
        self.assertEqual(defaults["natura_code"], "N3.1")
        self.assertEqual(defaults["fahrzeugtyp"], "LKW")

        # Add vehicle & unknown filter
        frame.vehicle_kz_edit.setText("AB123CD")
        frame.vehicle_typ_combo.setCurrentText("UNBEKANNT")
        frame.add_vehicle_from_form()
        frame.chk_only_unknown.setChecked(True)
        self.assertEqual(frame.vehicles_table.rowCount(), 1)

        # B.Point IVA table seeded
        self.assertGreaterEqual(frame.bpoint_table.rowCount(), 10)

        # CacheEditorFrame exposes single-row highlight & German autosave hint
        cache_frame = CacheEditorFrame(None, lambda: "DemoGmbH", controller=self.controller)
        self.assertEqual(cache_frame.table_view.selectionMode(), cache_frame.table_view.SelectionMode.SingleSelection)
        cache_frame.close()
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
        self.assertIn(",", dlg.lbl_summary.text())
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
