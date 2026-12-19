import json
import os
from typing import Any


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
            "language": "DE",
            "appearance_mode": "Light",
            "last_client": None,
            "recent_clients": [],
            "shorten_desc": False,
            "confidence_threshold": 8,
            "data_dir": "",
            "ollama_base_url": "http://127.0.0.1:11434",
            "ollama_model_stage1": "gemma4:26b",
            "ollama_model_stage2": "",
            "ollama_think": False,
            "ollama_batch_size": 8,
            "ollama_timeout_sec": 180,
            "ollama_num_ctx": 8192,
            "ollama_keep_alive": "10m",
            "skip_duplicate_invoices": False,
            "bpoint_export_enabled": True,
        }
        self.config = self.load()

    def load(self) -> dict[str, Any]:
        if not os.path.exists(self.config_path):
            cfg = dict(self.default_config)
            self.save(cfg)
            return cfg
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return dict(self.default_config)

            # Sicherheit: alte Klartext-API-Keys automatisch entfernen
            removed_secret = False
            for secret_key in ("gemini_api_key", "api_key"):
                if secret_key in data:
                    data.pop(secret_key, None)
                    removed_secret = True

            for k, v in self.default_config.items():
                if k not in data:
                    data[k] = list(v) if isinstance(v, list) else v

            if removed_secret:
                self.save(data)
            return data
        except Exception as e:
            print(f"Fehler beim Laden der Konfiguration: {e}")
            return dict(self.default_config)

    def save(self, data: dict[str, Any] | None = None) -> None:
        if data is not None:
            self.config = dict(data)
        self.config.pop("gemini_api_key", None)
        self.config.pop("api_key", None)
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
        updated = [new_name if c == old_name else c for c in recents]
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
