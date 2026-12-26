import copy
import json
import os
from typing import Any

SECRET_CONFIG_KEYS = (
    "gemini_api_key",
    "api_key",
    "llm_api_key",
    "groq_api_key",
    "openrouter_api_key",
    "mistral_api_key",
)


def is_in_onedrive(path: str) -> bool:
    """Prüft, ob ein Dateipfad innerhalb eines OneDrive-Verzeichnisses liegt."""
    if not path:
        return False
    norm_parts = os.path.normpath(os.path.abspath(path)).lower().split(os.sep)
    return any("onedrive" in part for part in norm_parts)


class ConfigManager:
    def __init__(self, config_path: str = "config.json"):
        self.config_path = config_path
        self.default_config: dict[str, Any] = {
            "last_client": None,
            "recent_clients": [],
            "shorten_desc": False,
            "confidence_threshold": 8,
            "data_dir": "",
            "ai_provider": "ollama",
            "ollama_base_url": "http://127.0.0.1:11434",
            "ollama_model_stage1": "gemma4:26b",
            "ollama_model_stage2": "",
            "ollama_think": False,
            "ollama_fast_json": True,
            "ollama_batch_size": 20,
            "ollama_timeout_sec": 180,
            "ollama_num_ctx": 8192,
            "ollama_keep_alive": "10m",
            "api_base_url": "",
            "api_model_stage1": "gemini-3.5-flash-lite",
            "api_model_stage2": "",
            "api_waterfall_enabled": True,
            "api_stage2_waterfall": [
                "gemini-4-hydrogen",
                "gemini-helium",
                "gemini-3.8-flash",
                "gemini-3.6-flash",
            ],
            "api_batch_size": 25,
            "api_stage2_batch_size": 25,
            "api_include_reasoning": True,
            "api_timeout_sec": 90,
            "api_min_delay_sec": 1.2,
            "api_send_supplier_name": False,
            "api_privacy_confirmed": False,
            "skip_duplicate_invoices": False,
            "bpoint_export_enabled": True,
            "bpoint_export_format": "csv",
            "bpoint_causale_er_ft": "01200",
            "bpoint_causale_er_nc": "01201",
            "bpoint_causale_ar_ft": "01100",
            "bpoint_causale_ar_nc": "01101",
            "bpoint_sezionale": "",
            "bpoint_default_4liv": "",
            "bpoint_default_cdc": "",
            "bpoint_default_esigibilita": "I",
            "bpoint_aggregate_lines": True,
            "bpoint_only_confirmed": False,
        }
        self._secret_keys = SECRET_CONFIG_KEYS
        self.config = self.load()

    def load(self) -> dict[str, Any]:
        if not os.path.exists(self.config_path):
            cfg = copy.deepcopy(self.default_config)
            self.save(cfg)
            return cfg
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return copy.deepcopy(self.default_config)

            # Sicherheit: alte Klartext-API-Keys automatisch entfernen
            removed_secret = False
            for secret_key in self._secret_keys:
                if secret_key in data:
                    data.pop(secret_key, None)
                    removed_secret = True

            for k, v in self.default_config.items():
                if k not in data:
                    data[k] = copy.deepcopy(v)

            if removed_secret:
                self.save(data)
            return data
        except Exception as e:
            print(f"Fehler beim Laden der Konfiguration: {e}")
            return copy.deepcopy(self.default_config)

    def save(self, data: dict[str, Any] | None = None) -> None:
        if data is not None:
            self.config = dict(data)
        for secret_key in self._secret_keys:
            self.config.pop(secret_key, None)
        try:
            parent = os.path.dirname(os.path.abspath(self.config_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=4, ensure_ascii=False)
        except Exception as e:
            print(f"Fehler beim Speichern der Konfiguration: {e}")

    def get(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.config[key] = value
        self.save()

    def add_recent_client(self, client_name: str) -> None:
        recents = list(self.get("recent_clients", []))
        if client_name in recents:
            recents.remove(client_name)
        recents.insert(0, client_name)
        self.set("recent_clients", recents[:3])

    def rename_recent_client(self, old_name: str, new_name: str) -> None:
        recents = list(self.get("recent_clients", []))
        updated = list(dict.fromkeys(new_name if c == old_name else c for c in recents))
        self.config["recent_clients"] = updated
        if self.config.get("last_client") == old_name:
            self.config["last_client"] = new_name
        self.save()

    def remove_recent_client(self, name: str) -> None:
        recents = [c for c in self.get("recent_clients", []) if c != name]
        self.config["recent_clients"] = recents
        if self.config.get("last_client") == name:
            self.config["last_client"] = None
        self.save()
