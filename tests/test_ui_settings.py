import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication

from src.core.config import ConfigManager
from src.core.controller import AppController
from src.ui.settings import SettingsFrame

app = QApplication.instance() or QApplication([])


class DummyRulesFrame:
    def __init__(self):
        self.refresh_bpoint_called = 0

    def refresh_bpoint(self):
        self.refresh_bpoint_called += 1


class DummyBuchhaltungApp:
    def __init__(self, controller):
        self.controller = controller
        self.title_updated = 0
        self.rules_vehicles_frame = DummyRulesFrame()

    def update_window_title(self):
        self.title_updated += 1


class TestSettingsUI(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.kunden_dir = os.path.join(self.test_dir, "Kunden")
        self.controller = AppController(self.kunden_dir)
        self.config_manager = ConfigManager(config_path=os.path.join(self.test_dir, "config.json"))
        self.dummy_app = DummyBuchhaltungApp(self.controller)

    def tearDown(self):
        self.controller.shutdown()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_settings_frame_ollama_controls_and_save(self):
        sf = SettingsFrame(None, self.config_manager, self.dummy_app)
        self.assertEqual(sf.tab_widget.count(), 4)
        self.assertEqual(sf.tab_widget.tabText(0), "Allgemein")
        self.assertEqual(sf.tab_widget.tabText(1), "KI & Datenschutz")
        self.assertEqual(sf.tab_widget.tabText(2), "B.Point")
        self.assertEqual(sf.tab_widget.tabText(3), "Globale Kontenpläne")
        self.assertFalse(hasattr(sf, "settings_mode_switch"))
        self.assertFalse(hasattr(sf, "settings_lang"))
        self.assertEqual(sf.ollama_url_edit.text(), "http://127.0.0.1:11434")
        self.assertEqual(sf.model_stage1_combo.currentText(), "gemma4:26b")
        self.assertFalse(sf.ollama_think_check.isChecked())
        self.assertTrue(sf.ollama_fast_json_check.isChecked())
        self.assertEqual(sf.batch_size_spin.value(), 20)
        self.assertEqual(sf.confidence_spin.value(), 8)
        self.assertFalse(sf.confidence_spin.isEnabled())
        self.assertFalse(sf.api_send_supplier_check.isChecked())

        sf.model_stage1_combo.setCurrentText("qwen3.5:9b")
        sf.model_stage2_combo.setCurrentText("gemma4:26b")
        self.assertTrue(sf.confidence_spin.isEnabled())
        sf.batch_size_spin.setValue(6)
        sf.confidence_spin.setValue(9)
        sf.bpoint_export_check.setChecked(False)
        sf.bpoint_format_combo.setCurrentIndex(sf.bpoint_format_combo.findData("both"))
        sf.bpoint_causale_er_ft_edit.setText("01234")
        sf.bpoint_sezionale_edit.setText("02")
        sf.bpoint_4liv_edit.setText("0001")
        sf.bpoint_cdc_edit.setText("100")
        sf.bpoint_esig_combo.setCurrentIndex(sf.bpoint_esig_combo.findData("D"))
        sf.bpoint_only_confirmed_check.setChecked(True)
        with patch("src.ui.settings.QMessageBox.information"):
            sf.save_settings()

        self.assertEqual(self.config_manager.get("ollama_model_stage1"), "qwen3.5:9b")
        self.assertEqual(self.config_manager.get("ollama_model_stage2"), "gemma4:26b")
        self.assertEqual(self.config_manager.get("ollama_batch_size"), 6)
        self.assertEqual(self.config_manager.get("confidence_threshold"), 9)
        self.assertFalse(self.config_manager.get("bpoint_export_enabled"))
        self.assertEqual(self.config_manager.get("bpoint_export_format"), "both")
        self.assertEqual(self.config_manager.get("bpoint_causale_er_ft"), "01234")
        self.assertEqual(self.config_manager.get("bpoint_sezionale"), "02")
        self.assertEqual(self.config_manager.get("bpoint_default_4liv"), "0001")
        self.assertEqual(self.config_manager.get("bpoint_default_cdc"), "100")
        self.assertEqual(self.config_manager.get("bpoint_default_esigibilita"), "D")
        self.assertTrue(self.config_manager.get("bpoint_only_confirmed"))
        self.assertGreaterEqual(self.dummy_app.title_updated, 1)
        self.assertGreaterEqual(self.dummy_app.rules_vehicles_frame.refresh_bpoint_called, 1)

    def test_settings_frame_cloud_provider_never_writes_key_to_config(self):
        sf = SettingsFrame(None, self.config_manager, self.dummy_app)
        idx = sf.provider_combo.findData("gemini")
        self.assertGreaterEqual(idx, 0)
        sf.provider_combo.setCurrentIndex(idx)
        sf.api_key_edit.setText("secret_gemini_key_xyz")
        sf.api_privacy_check.setChecked(True)
        sf.api_send_supplier_check.setChecked(False)
        sf.api_waterfall_check.setChecked(True)
        self.assertTrue(sf.confidence_spin.isEnabled())
        sf.api_stage2_waterfall_edit.setText("gemini-4-hydrogen, gemini-helium, unknown-model-99")
        self.assertIn("unknown-model-99", sf.lbl_waterfall_validation.text())
        sf.api_stage2_waterfall_edit.setText("gemini-4-hydrogen, gemini-helium, gemini-3.8-flash")
        self.assertIn("OK:", sf.lbl_waterfall_validation.text())
        sf.api_stage2_batch_spin.setValue(25)

        with patch("src.ui.settings.set_api_key", return_value=(True, "OK")) as mock_set_key, patch(
            "src.ui.settings.QMessageBox.information"
        ):
            sf.save_settings()

        mock_set_key.assert_called_once_with("gemini", "secret_gemini_key_xyz")
        self.assertEqual(self.config_manager.get("ai_provider"), "gemini")
        self.assertTrue(self.config_manager.get("api_privacy_confirmed"))
        self.assertFalse(self.config_manager.get("api_send_supplier_name"))
        self.assertTrue(self.config_manager.get("api_waterfall_enabled"))
        self.assertEqual(
            self.config_manager.get("api_stage2_waterfall"),
            ["gemini-4-hydrogen", "gemini-helium", "gemini-3.8-flash"],
        )
        self.assertEqual(self.config_manager.get("api_stage2_batch_size"), 25)
        with open(self.config_manager.config_path, "r", encoding="utf-8") as f:
            raw_cfg = f.read()
        self.assertNotIn("secret_gemini_key_xyz", raw_cfg)


if __name__ == "__main__":
    unittest.main()
