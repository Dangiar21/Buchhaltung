import concurrent.futures
import datetime
import fnmatch
import inspect
import logging
import os
import shutil
import tempfile
import threading
import time
import zipfile
from typing import Callable, List, Optional, Tuple

from pydantic import ValidationError

from src.core import booking_ai, booking_engine, csv_exporter, xml_exporter
from src.core.config import ConfigManager, SECRET_CONFIG_KEYS
from src.core.llm_provider import build_llm_provider_from_config
from src.core.text_utils import get_project_root, sanitize_filename
from src.db.database import DatabaseService
from src.db.validators import ClientDataValidator

logger = logging.getLogger(__name__)

_BACKUP_EXCLUDE_PATTERNS = (
    "*.env",
    "*api_key*",
    "*.db-wal",
    "*.db-shm",
    "*.pyc",
    "*.pyo",
)
_BACKUP_EXCLUDE_DIRS = {"__pycache__", ".venv", "venv", ".git", ".pytest_cache"}


def _is_excluded_from_backup(rel_path: str, filename: str) -> bool:
    parts = {p.lower() for p in rel_path.replace("\\", "/").split("/")}
    if parts & _BACKUP_EXCLUDE_DIRS:
        return True
    lower_name = filename.lower()
    if any(fnmatch.fnmatch(lower_name, pat) for pat in _BACKUP_EXCLUDE_PATTERNS):
        return True
    # Alte kunden.db nicht mehr mitsichern (einheitliche DB liegt in Systemdaten/buchhaltung.db)
    if rel_path.replace("\\", "/").lower() == "kunden/kunden.db":
        return True
    return False


def _safe_extract_zip(zf: zipfile.ZipFile, target_dir: str) -> None:
    """Entpackt eine ZIP-Datei mit Zip-Slip-Schutz gegen Pfad-Ausbruch."""
    target_abs = os.path.abspath(target_dir)
    for member in zf.infolist():
        member_path = os.path.abspath(os.path.join(target_abs, member.filename))
        if os.path.commonpath([target_abs, member_path]) != target_abs:
            raise ValueError(f"Unsicherer Pfad im Backup-Archiv erkannt: {member.filename}")
    zf.extractall(target_abs)


def _invoke_callback(cb: Optional[Callable], *args) -> None:
    if not cb:
        return
    try:
        sig = inspect.signature(cb)
        params = list(sig.parameters.values())
        if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
            cb(*args)
        else:
            cb(*args[: len(params)])
    except Exception as e:
        logger.error("Fehler im Callback: %s", e)


class AppController:
    """Zentraler Anwendungscontroller mit einheitlicher SQLite-DB, sicherem Backup & lokalem Ollama-LLM."""

    def __init__(self, base_kunden_dir: str, config_manager: Optional[ConfigManager] = None):
        self.base_kunden_dir = os.path.abspath(base_kunden_dir)
        os.makedirs(self.base_kunden_dir, exist_ok=True)
        self.base_dir = os.path.dirname(self.base_kunden_dir)
        self.project_root = get_project_root()
        self.config_manager = config_manager

        self.system_dir = os.path.join(self.base_dir, "Systemdaten")
        os.makedirs(self.system_dir, exist_ok=True)
        self.templates_dir = os.path.join(self.system_dir, "Templates")
        os.makedirs(self.templates_dir, exist_ok=True)

        # Einheitliche SQLite-Datenbank
        self.db_path = os.path.join(self.system_dir, "buchhaltung.db")
        self.db = DatabaseService(self.db_path)

        # Einmalige/automatische Migration aus Alt-DBs & Excel-Stammdaten
        legacy_kunden_db = os.path.join(self.base_kunden_dir, "kunden.db")
        legacy_rules_xlsx = os.path.join(self.system_dir, "Globale_KontenRegeln.xlsx")
        legacy_targa_xlsx = os.path.join(self.system_dir, "TargaListe.xlsx")
        self.db.migrate_legacy_data(
            legacy_kunden_db_path=legacy_kunden_db,
            legacy_rules_excel=legacy_rules_xlsx,
            legacy_targa_excel=legacy_targa_xlsx,
        )

        # Sicherstellen, dass Standard-Templates existieren (bei frischem Datenverzeichnis kopieren)
        self._bootstrap_templates_from_project()

        self.executor = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        self._active_cancel_event: Optional[threading.Event] = None
        self._task_lock = threading.Lock()
        self._task_running = False

    def _bootstrap_templates_from_project(self) -> None:
        proj_templates = os.path.join(self.project_root, "Systemdaten", "Templates")
        if os.path.abspath(proj_templates) == os.path.abspath(self.templates_dir):
            return
        if not os.path.exists(proj_templates):
            return
        existing = [f for f in os.listdir(self.templates_dir) if f.endswith(".txt")]
        if existing:
            return
        for fname in os.listdir(proj_templates):
            if fname.endswith(".txt"):
                shutil.copy2(os.path.join(proj_templates, fname), os.path.join(self.templates_dir, fname))

    def shutdown(self) -> None:
        self.cancel_task()
        self.executor.shutdown(wait=False, cancel_futures=False)
        self.db.close()

    def switch_data_dir(self, new_data_root: str) -> None:
        """Wechselt das aktive Datenverzeichnis (Hot-Reload ohne App-Neustart)."""
        target_root = os.path.abspath(new_data_root.strip()) if new_data_root and new_data_root.strip() else self.project_root
        new_kunden_dir = os.path.join(target_root, "Kunden")
        new_sys_dir = os.path.join(target_root, "Systemdaten")
        new_templates_dir = os.path.join(new_sys_dir, "Templates")
        new_db_path = os.path.join(new_sys_dir, "buchhaltung.db")

        if os.path.abspath(new_db_path) == os.path.abspath(self.db_path):
            return

        os.makedirs(new_kunden_dir, exist_ok=True)
        os.makedirs(new_sys_dir, exist_ok=True)
        os.makedirs(new_templates_dir, exist_ok=True)

        self.db.close()
        self.base_dir = target_root
        self.base_kunden_dir = new_kunden_dir
        self.system_dir = new_sys_dir
        self.templates_dir = new_templates_dir
        self.db_path = new_db_path
        self.db = DatabaseService(self.db_path)
        self.db.migrate_legacy_data(
            legacy_kunden_db_path=os.path.join(self.base_kunden_dir, "kunden.db"),
            legacy_rules_excel=os.path.join(self.system_dir, "Globale_KontenRegeln.xlsx"),
            legacy_targa_excel=os.path.join(self.system_dir, "TargaListe.xlsx"),
        )
        self._bootstrap_templates_from_project()
        logger.info("Datenverzeichnis gewechselt auf: %s", self.base_dir)

    # ------------------------------------------------------------------
    # KONTENPLAN-VORLAGEN
    # ------------------------------------------------------------------
    def get_templates_dir(self) -> str:
        return self.templates_dir

    def get_available_templates(self) -> List[str]:
        templates = set()
        if os.path.exists(self.templates_dir):
            for fname in os.listdir(self.templates_dir):
                if (fname.startswith("ER_") or fname.startswith("AR_")) and fname.endswith(".txt"):
                    name = fname[3:-4].strip()
                    if name:
                        templates.add(name)
        result = sorted(templates)
        if not result:
            result = ["Standard"]
            self.ensure_template_files("Standard")
        return result

    def get_template_path(self, template_name: str, typ: str) -> str:
        clean_name = sanitize_filename(template_name)
        file_path = os.path.join(self.templates_dir, f"{typ}_{clean_name}.txt")
        if not os.path.exists(file_path):
            os.makedirs(self.templates_dir, exist_ok=True)
            with open(file_path, "w", encoding="utf-8") as f:
                if typ == "ER":
                    f.write("100 / 801001 – Wareneinkauf / Acquisto merci\n")
                else:
                    f.write("200 / 401001 – Umsatzerlöse / Ricavi vendite\n")
        return file_path

    def ensure_template_files(self, template_name: str) -> None:
        for typ in ("ER", "AR"):
            self.get_template_path(template_name, typ)

    def create_template(self, template_name: str, base_template: Optional[str] = None) -> Tuple[bool, str]:
        clean_name = sanitize_filename(template_name)
        if not clean_name:
            return False, "Der Vorlagenname darf nicht leer sein."

        er_path = os.path.join(self.templates_dir, f"ER_{clean_name}.txt")
        ar_path = os.path.join(self.templates_dir, f"AR_{clean_name}.txt")
        if os.path.exists(er_path) or os.path.exists(ar_path):
            return False, f"Eine Vorlage mit dem Namen '{clean_name}' existiert bereits."

        try:
            os.makedirs(self.templates_dir, exist_ok=True)
            if base_template and base_template in self.get_available_templates():
                shutil.copy2(self.get_template_path(base_template, "ER"), er_path)
                shutil.copy2(self.get_template_path(base_template, "AR"), ar_path)
            else:
                with open(er_path, "w", encoding="utf-8") as f:
                    f.write("100 / 801001 – Wareneinkauf / Acquisto merci\n")
                with open(ar_path, "w", encoding="utf-8") as f:
                    f.write("200 / 401001 – Umsatzerlöse / Ricavi vendite\n")
            return True, clean_name
        except Exception as e:
            logger.error("Fehler beim Erstellen der Vorlage '%s': %s", clean_name, e)
            return False, str(e)

    def duplicate_template(self, source_name: str, new_name: str) -> Tuple[bool, str]:
        return self.create_template(new_name, base_template=source_name)

    def rename_template(self, old_name: str, new_name: str) -> Tuple[bool, str]:
        clean_old = sanitize_filename(old_name)
        clean_new = sanitize_filename(new_name)
        if not clean_new:
            return False, "Der neue Vorlagenname darf nicht leer sein."
        if clean_old == clean_new:
            return True, clean_new

        new_er = os.path.join(self.templates_dir, f"ER_{clean_new}.txt")
        new_ar = os.path.join(self.templates_dir, f"AR_{clean_new}.txt")
        if os.path.exists(new_er) or os.path.exists(new_ar):
            return False, f"Eine Vorlage mit dem Namen '{clean_new}' existiert bereits."

        try:
            shutil.move(self.get_template_path(clean_old, "ER"), new_er)
            shutil.move(self.get_template_path(clean_old, "AR"), new_ar)
            return True, clean_new
        except Exception as e:
            logger.error("Fehler beim Umbenennen der Vorlage '%s' zu '%s': %s", clean_old, clean_new, e)
            return False, str(e)

    def delete_template(self, template_name: str) -> Tuple[bool, str]:
        if len(self.get_available_templates()) <= 1:
            return False, "Die letzte verbleibende Vorlage kann nicht gelöscht werden."
        clean_name = sanitize_filename(template_name)
        try:
            for typ in ("ER", "AR"):
                p = os.path.join(self.templates_dir, f"{typ}_{clean_name}.txt")
                if os.path.exists(p):
                    os.remove(p)
            return True, clean_name
        except Exception as e:
            logger.error("Fehler beim Löschen der Vorlage '%s': %s", clean_name, e)
            return False, str(e)

    # ------------------------------------------------------------------
    # KUNDEN
    # ------------------------------------------------------------------
    def get_all_clients(self) -> List[str]:
        try:
            return self.db.list_clients()
        except Exception as e:
            logger.error("Fehler beim Laden der Kunden: %s", e)
            return []

    def get_client_data(self, name: str) -> dict:
        try:
            return self.db.get_client(name) or {}
        except Exception as e:
            logger.error("Fehler beim Laden der Kundendaten: %s", e)
            return {}

    def get_client_dir(self, client_name: str) -> str:
        c_data = self.db.get_client(client_name)
        folder = c_data["folder_name"] if c_data else sanitize_filename(client_name)
        return os.path.join(self.base_kunden_dir, folder)

    def save_client(self, name_raw: str, is_edit: bool, client_data: dict, template_name: Optional[str]) -> Tuple[bool, str]:
        try:
            to_validate = dict(client_data)
            to_validate["Kundenname"] = name_raw
            validated = ClientDataValidator(**to_validate)
        except ValidationError as e:
            error_msg = e.errors()[0]["msg"].replace("Value error, ", "")
            logger.error("Validierungsfehler: %s", error_msg)
            return False, error_msg

        clean_data = validated.model_dump()
        name = sanitize_filename(clean_data["Kundenname"])
        clean_data["Kundenname"] = name
        client_dir = os.path.join(self.base_kunden_dir, name)
        nutzerdaten_dir = os.path.join(client_dir, "Nutzerdaten")

        if not is_edit and self.db.get_client(name) is not None:
            logger.error("Kunde '%s' existiert bereits!", name)
            return False, f"Kunde '{name}' existiert bereits!"

        if not is_edit:
            os.makedirs(os.path.join(client_dir, "Rechnungen"), exist_ok=True)
            os.makedirs(os.path.join(client_dir, "Buchhaltung"), exist_ok=True)
            os.makedirs(os.path.join(client_dir, "Analyse"), exist_ok=True)
            os.makedirs(nutzerdaten_dir, exist_ok=True)

            if template_name:
                for typ in ("ER", "AR"):
                    template_path = self.get_template_path(template_name, typ)
                    target_txt = os.path.join(nutzerdaten_dir, f"{typ}_Kontenplan.txt")
                    if os.path.exists(template_path):
                        shutil.copy2(template_path, target_txt)
            else:
                booking_ai.ensure_konten_template(nutzerdaten_dir, base_dir=self.base_dir)

        ok, res, kid = self.db.upsert_client(clean_data, is_edit=is_edit)
        if not ok:
            return False, res

        action = "client_updated" if is_edit else "client_created"
        self.db.log_audit(action=action, details=f"Kunde '{res}' gespeichert.", kunde_id=kid)
        logger.info("\n=> Kunde '%s' erfolgreich %s!", res, "aktualisiert" if is_edit else "angelegt")
        return True, res

    def rename_client(self, old_name: str, new_name_raw: str) -> Tuple[bool, str]:
        new_name = sanitize_filename(new_name_raw)
        if not new_name:
            return False, "Der neue Kundenname darf nicht leer sein."
        if old_name == new_name:
            return True, new_name

        c_data = self.db.get_client(old_name)
        if not c_data:
            return False, f"Kunde '{old_name}' nicht gefunden."

        old_dir = os.path.join(self.base_kunden_dir, c_data["folder_name"])
        new_dir = os.path.join(self.base_kunden_dir, new_name)
        if os.path.exists(new_dir):
            return False, f"Der Zielordner '{new_name}' existiert bereits."

        ok, msg = self.db.rename_client(old_name, new_name, new_name)
        if not ok:
            return False, msg

        try:
            if os.path.exists(old_dir):
                shutil.move(old_dir, new_dir)
        except Exception as e:
            # Rollback in DB
            self.db.rename_client(new_name, old_name, c_data["folder_name"])
            return False, f"Ordner konnte nicht umbenannt werden: {e}"

        if self.config_manager:
            self.config_manager.rename_recent_client(old_name, new_name)
        self.db.log_audit(action="client_renamed", details=f"'{old_name}' -> '{new_name}'", client_name=new_name)
        return True, new_name

    def delete_client(self, name: str, delete_files: bool = True) -> Tuple[bool, str]:
        ok, folder_or_err = self.db.delete_client(name)
        if not ok:
            return False, folder_or_err

        if delete_files:
            client_dir = os.path.join(self.base_kunden_dir, folder_or_err)
            if os.path.exists(client_dir):
                try:
                    shutil.rmtree(client_dir)
                except Exception as e:
                    logger.warning("Kundenordner konnte nicht vollständig gelöscht werden (%s): %s", client_dir, e)

        if self.config_manager:
            self.config_manager.remove_recent_client(name)
        self.db.log_audit(action="client_deleted", details=f"Kunde '{name}' gelöscht (Dateien={delete_files}).")
        return True, name

    # ------------------------------------------------------------------
    # DASHBOARD STATS
    # ------------------------------------------------------------------
    def get_dashboard_stats(self) -> dict:
        try:
            client_count = self.db.count_clients()
            backup_dir = os.path.join(self.base_dir, "Backups")
            last_backup = "Nie"
            if os.path.exists(backup_dir):
                backups = [f for f in os.listdir(backup_dir) if f.endswith(".zip")]
                if backups:
                    backups.sort(key=lambda x: os.path.getmtime(os.path.join(backup_dir, x)), reverse=True)
                    mod_time = os.path.getmtime(os.path.join(backup_dir, backups[0]))
                    last_backup = time.strftime("%d.%m.%Y %H:%M", time.localtime(mod_time))
            return {
                "client_count": client_count,
                "last_backup": last_backup,
                "rules_count": self.db.count_rules(include_all=True),
                "vehicles_count": self.db.count_vehicles(),
            }
        except Exception as e:
            logger.error("Fehler beim Laden der Dashboard-Stats: %s", e)
            return {"client_count": 0, "last_backup": "Fehler", "rules_count": 0, "vehicles_count": 0}

    # ------------------------------------------------------------------
    # SICHERES BACKUP & RESTORE
    # ------------------------------------------------------------------
    def create_backup(self, on_finish: Optional[Callable] = None) -> bool:
        try:
            backup_dir = os.path.join(self.base_dir, "Backups")
            os.makedirs(backup_dir, exist_ok=True)
            timestamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            backup_path = os.path.join(backup_dir, f"Backup_Buchhaltung_{timestamp}.zip")

            logger.info("\nStarte vollständiges Backup nach %s...", backup_path)

            def _backup_thread():
                tmp_dir = tempfile.mkdtemp(prefix="bh_backup_")
                try:
                    # 1. Atomarer SQLite-Snapshot (WAL-sicher!)
                    snapshot_db = os.path.join(tmp_dir, "buchhaltung.db")
                    if os.path.exists(self.db_path):
                        self.db.backup_to_file(snapshot_db)

                    with zipfile.ZipFile(backup_path, "w", zipfile.ZIP_DEFLATED) as zf:
                        # SQLite Snapshot einpacken
                        if os.path.exists(snapshot_db):
                            zf.write(snapshot_db, arcname="Systemdaten/buchhaltung.db")

                        # Kunden/ (ohne alte kunden.db, Secrets, WAL/SHM)
                        if os.path.exists(self.base_kunden_dir):
                            for root, dirs, files in os.walk(self.base_kunden_dir):
                                dirs[:] = [d for d in dirs if d.lower() not in _BACKUP_EXCLUDE_DIRS]
                                for f in files:
                                    full_path = os.path.join(root, f)
                                    rel_path = os.path.relpath(full_path, self.base_dir)
                                    if _is_excluded_from_backup(rel_path, f):
                                        continue
                                    zf.write(full_path, arcname=rel_path)

                        # Systemdaten/ (außer buchhaltung.db, Secrets, WAL/SHM)
                        if os.path.exists(self.system_dir):
                            for root, dirs, files in os.walk(self.system_dir):
                                dirs[:] = [d for d in dirs if d.lower() not in _BACKUP_EXCLUDE_DIRS]
                                for f in files:
                                    full_path = os.path.join(root, f)
                                    rel_path = os.path.relpath(full_path, self.base_dir)
                                    if rel_path.replace("\\", "/").lower() == "systemdaten/buchhaltung.db":
                                        continue
                                    if _is_excluded_from_backup(rel_path, f):
                                        continue
                                    zf.write(full_path, arcname=rel_path)

                        # config.json (falls vorhanden, garantiert ohne Klartext-Keys)
                        cfg_file = os.path.join(self.base_dir, "config.json")
                        if not os.path.exists(cfg_file) and self.config_manager is not None:
                            candidate = self.config_manager.config_path
                            if candidate and os.path.exists(candidate):
                                cfg_file = candidate
                        if os.path.exists(cfg_file):
                            import json

                            with open(cfg_file, "r", encoding="utf-8") as cf:
                                cfg_data = json.load(cf)
                            if isinstance(cfg_data, dict):
                                for secret_key in SECRET_CONFIG_KEYS:
                                    cfg_data.pop(secret_key, None)
                                zf.writestr("config.json", json.dumps(cfg_data, indent=4, ensure_ascii=False))

                    self.db.log_audit(action="backup_created", details=f"Backup erstellt: {os.path.basename(backup_path)}")
                    logger.info("\nBackup erfolgreich erstellt unter:\n%s", backup_path)
                    return True, backup_path
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)

            future = self.executor.submit(_backup_thread)

            def _done(f):
                try:
                    success, res = f.result()
                except Exception as err:
                    success, res = False, str(err)
                _invoke_callback(on_finish, success, res)

            future.add_done_callback(_done)
            future.add_done_callback(self._future_error_handler)
            return True
        except Exception as e:
            logger.error("Fehler beim Initialisieren des Backups: %s", e)
            _invoke_callback(on_finish, False, str(e))
            return False

    def get_available_backups(self) -> List[dict]:
        backup_dir = os.path.join(self.base_dir, "Backups")
        if not os.path.exists(backup_dir):
            return []
        result = []
        for f in os.listdir(backup_dir):
            if not f.endswith(".zip"):
                continue
            full_path = os.path.join(backup_dir, f)
            try:
                stat = os.stat(full_path)
                result.append(
                    {
                        "filename": f,
                        "path": full_path,
                        "mtime": stat.st_mtime,
                        "formatted_time": time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(stat.st_mtime)),
                        "size_kb": stat.st_size / 1024.0,
                    }
                )
            except Exception:
                pass
        result.sort(key=lambda x: x["mtime"], reverse=True)
        return result

    def restore_backup(self, zip_path: str, on_finish: Optional[Callable] = None) -> bool:
        try:
            if not os.path.exists(zip_path):
                raise FileNotFoundError(f"Backup-Datei nicht gefunden: {zip_path}")

            def _restore_thread():
                logger.info("\nStarte Wiederherstellung aus %s...", zip_path)
                # Zip-Slip-Prüfung VOR dem Schließen der DB!
                with zipfile.ZipFile(zip_path, "r") as zf:
                    target_abs = os.path.abspath(self.base_dir)
                    for member in zf.infolist():
                        member_path = os.path.abspath(os.path.join(target_abs, member.filename))
                        if os.path.commonpath([target_abs, member_path]) != target_abs:
                            raise ValueError(f"Unsicherer Pfad im Backup-Archiv: {member.filename}")

                self.db.close()
                try:
                    # Alte WAL/SHM-Dateien entfernen, damit wiederhergestellte DB sauber öffnet
                    for suffix in ("-wal", "-shm"):
                        p = self.db_path + suffix
                        if os.path.exists(p):
                            os.remove(p)

                    with zipfile.ZipFile(zip_path, "r") as zf:
                        _safe_extract_zip(zf, self.base_dir)
                finally:
                    self.db.reinit()

                if self.config_manager is not None:
                    self.config_manager.config = self.config_manager.load()

                self.db.log_audit(action="backup_restored", details=f"Wiederhergestellt aus: {os.path.basename(zip_path)}")
                logger.info("\nBackup erfolgreich wiederhergestellt aus:\n%s", zip_path)
                return True, zip_path

            future = self.executor.submit(_restore_thread)

            def _done(f):
                try:
                    success, res = f.result()
                except Exception as err:
                    success, res = False, str(err)
                _invoke_callback(on_finish, success, res)

            future.add_done_callback(_done)
            future.add_done_callback(self._future_error_handler)
            return True
        except Exception as e:
            logger.error("Fehler beim Initialisieren der Wiederherstellung: %s", e)
            _invoke_callback(on_finish, False, str(e))
            return False

    # ------------------------------------------------------------------
    # TASK-AUSFÜHRUNG (THREAD-SICHER)
    # ------------------------------------------------------------------
    def cancel_task(self) -> None:
        if self._active_cancel_event and not self._active_cancel_event.is_set():
            logger.info("\n[!] Abbruch angefordert! Die aktuelle Verarbeitung wird nach dem laufenden Batch beendet.")
            self._active_cancel_event.set()

    def process_paths(
        self,
        paths: List[str],
        active_tool: str,
        current_client: Optional[str],
        on_start: Optional[Callable] = None,
        on_finish: Optional[Callable] = None,
        progress_callback: Optional[Callable[[int], None]] = None,
    ) -> None:
        if not current_client or current_client == "Kein Kunde":
            logger.error("\nBitte wähle zuerst einen Kunden in der Seitenleiste aus!")
            return

        logger.info("\n--- Starte Verarbeitung für Kunde: %s (%d Elemente erkannt) ---", current_client, len(paths))
        client_dir = self.get_client_dir(current_client)
        output_dir = os.path.join(client_dir, "Buchhaltung")
        nutzerdaten_dir = os.path.join(client_dir, "Nutzerdaten")
        os.makedirs(output_dir, exist_ok=True)
        os.makedirs(nutzerdaten_dir, exist_ok=True)

        tool_map = {
            "buchung_erstellen": booking_engine.run_conversion,
            "xml_to_excel": xml_exporter.run_conversion,
            "csv_to_excel": csv_exporter.run_conversion,
        }
        func = tool_map.get(active_tool)
        if not func:
            logger.error("Fehler: Unbekanntes Tool '%s'.", active_tool)
            return

        with self._task_lock:
            if self._task_running:
                logger.warning(
                    "Es läuft bereits eine Verarbeitung – bitte erst abschließen oder abbrechen."
                )
                return
            self._task_running = True
            cancel_event = threading.Event()
            self._active_cancel_event = cancel_event

        cfg = dict(self.config_manager.config) if self.config_manager else {}
        provider = build_llm_provider_from_config(cfg) if active_tool == "buchung_erstellen" else None

        def _worker():
            _invoke_callback(on_start)
            generated: List[str] = []
            try:
                if active_tool == "buchung_erstellen":
                    generated = func(
                        paths,
                        output_dir=output_dir,
                        nutzerdaten_dir=nutzerdaten_dir,
                        db=self.db,
                        client_name=current_client,
                        config=cfg,
                        provider=provider,
                        cancel_event=cancel_event,
                        progress_callback=progress_callback,
                    )
                elif active_tool == "xml_to_excel":
                    generated = func(
                        paths,
                        output_dir=output_dir,
                        nutzerdaten_dir=nutzerdaten_dir,
                        db=self.db,
                        client_name=current_client,
                        config=cfg,
                        cancel_event=cancel_event,
                        progress_callback=progress_callback,
                    )
                else:
                    generated = func(
                        paths,
                        output_dir=output_dir,
                        nutzerdaten_dir=nutzerdaten_dir,
                        cancel_event=cancel_event,
                        progress_callback=progress_callback,
                    )

                if cancel_event.is_set():
                    logger.warning("\nVerarbeitung wurde vorzeitig abgebrochen. Bisherige Ergebnisse wurden gespeichert.")
                else:
                    logger.info("\nVerarbeitung abgeschlossen.")
                return True, generated, ""
            except Exception as e:
                logger.error("\nEin unerwarteter Fehler ist aufgetreten: %s", e)
                return False, generated, str(e)
            finally:
                with self._task_lock:
                    self._task_running = False
                    if self._active_cancel_event is cancel_event:
                        self._active_cancel_event = None

        future = self.executor.submit(_worker)

        def _done(f):
            try:
                success, generated, err = f.result()
            except Exception as e:
                success, generated, err = False, [], str(e)
            _invoke_callback(on_finish, success, generated, err)
            self._future_error_handler(f)

        future.add_done_callback(_done)

    def _future_error_handler(self, future) -> None:
        try:
            future.result()
        except Exception as e:
            logger.error("\nUnerwarteter Thread-Fehler: %s", e)
