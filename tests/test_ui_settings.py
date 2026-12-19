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


class DummyBuchhaltungApp:
    def __init__(self, controller):
        self.lang = "DE"
        self.controller = controller

    def change_language(self, lang):
        self.lang = lang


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
        self.assertEqual(sf.tab_widget.count(), 3)
        self.assertEqual(sf.ollama_url_edit.text(), "http://127.0.0.1:11434")
        self.assertEqual(sf.model_stage1_combo.currentText(), "gemma4:26b")
        self.assertFalse(sf.ollama_think_check.isChecked())
        self.assertEqual(sf.batch_size_spin.value(), 8)
        self.assertEqual(sf.confidence_spin.value(), 8)

        sf.model_stage1_combo.setCurrentText("qwen3.5:9b")
        sf.model_stage2_combo.setCurrentText("gemma4:26b")
        sf.batch_size_spin.setValue(6)
        sf.confidence_spin.setValue(9)
        with patch("src.ui.settings.QMessageBox.information"):
            sf.save_settings()

        self.assertEqual(self.config_manager.get("ollama_model_stage1"), "qwen3.5:9b")
        self.assertEqual(self.config_manager.get("ollama_model_stage2"), "gemma4:26b")
        self.assertEqual(self.config_manager.get("ollama_batch_size"), 6)
        self.assertEqual(self.config_manager.get("confidence_threshold"), 9)


if __name__ == "__main__":
    unittest.main()
