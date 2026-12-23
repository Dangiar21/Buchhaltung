"""Sichere API-Key-Verwaltung über Umgebungsvariablen und System-Keyring (Windows Credential Manager).

Es werden niemals API-Keys im Klartext in config.json, Backups oder Projektdateien gespeichert.
"""

import os
from typing import Dict, Tuple

SERVICE_NAME = "BuchhaltungSuite"

PROVIDER_ENV_VARS: Dict[str, Tuple[str, ...]] = {
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
}


def _keyring_account(provider_id: str) -> str:
    clean = str(provider_id or "").strip().lower()
    return f"api_key_{clean}"


def is_keyring_available() -> bool:
    """Prüft, ob ein funktionierender System-Keyring verfügbar ist."""
    try:
        import keyring
        from keyring.backends import fail

        backend = keyring.get_keyring()
        return not isinstance(backend, fail.Keyring)
    except Exception:
        return False


def get_api_key_with_source(provider_id: str) -> Tuple[str, str]:
    """Liefert (api_key, source) mit source in {'env:<NAME>', 'keyring', 'none'}.

    Umgebungsvariablen haben Vorrang vor dem System-Keyring.
    """
    pid = str(provider_id or "").strip().lower()
    if pid == "ollama" or not pid:
        return "", "none"

    for env_name in PROVIDER_ENV_VARS.get(pid, ("LLM_API_KEY",)):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            return val, f"env:{env_name}"

    try:
        import keyring

        val = keyring.get_password(SERVICE_NAME, _keyring_account(pid))
        if val and val.strip():
            return val.strip(), "keyring"
    except Exception:
        pass

    return "", "none"


def get_api_key(provider_id: str) -> str:
    """Liefert nur den API-Key (oder einen leeren String)."""
    return get_api_key_with_source(provider_id)[0]


def set_api_key(provider_id: str, api_key: str) -> Tuple[bool, str]:
    """Speichert einen API-Key sicher im System-Keyring (kein Klartext-Fallback!)."""
    pid = str(provider_id or "").strip().lower()
    cleaned = str(api_key or "").strip()
    if not pid or pid == "ollama":
        return False, "Für Ollama wird kein API-Key benötigt."
    if not cleaned:
        return delete_api_key(pid)

    if not is_keyring_available():
        env_hint = ", ".join(PROVIDER_ENV_VARS.get(pid, ("LLM_API_KEY",)))
        return (
            False,
            "Kein System-Keyring (Windows Credential Manager) verfügbar. "
            f"Aus Sicherheitsgründen wird kein Klartext gespeichert – bitte setze stattdessen die Umgebungsvariable ({env_hint}).",
        )

    try:
        import keyring

        keyring.set_password(SERVICE_NAME, _keyring_account(pid), cleaned)
        return True, "API-Key sicher im System-Keyring gespeichert."
    except Exception as e:
        return False, f"API-Key konnte nicht im System-Keyring gespeichert werden: {e}"


def delete_api_key(provider_id: str) -> Tuple[bool, str]:
    """Entfernt einen gespeicherten API-Key aus dem System-Keyring."""
    pid = str(provider_id or "").strip().lower()
    if not pid or pid == "ollama":
        return True, ""

    try:
        import keyring
        from keyring.errors import PasswordDeleteError

        try:
            keyring.delete_password(SERVICE_NAME, _keyring_account(pid))
        except PasswordDeleteError:
            pass
        return True, "API-Key aus dem System-Keyring entfernt."
    except ImportError:
        return True, "Kein Keyring-Modul installiert – nichts zu löschen."
    except Exception as e:
        # Auch Backend-Fehler "not found" freundlich behandeln
        if "not found" in str(e).lower() or "nicht gefunden" in str(e).lower():
            return True, "Kein gespeicherter API-Key vorhanden."
        return False, f"API-Key konnte nicht gelöscht werden: {e}"
