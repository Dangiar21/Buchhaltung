import contextlib
import datetime
import logging
import os
import sqlite3
from typing import Dict, List, Optional, Tuple

import pandas as pd
from sqlalchemy import create_engine, event, func, inspect
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from src.core.text_utils import normalize_vat, sanitize_filename, split_legacy_context, strip_konto_display_name
from src.db.models import (
    AuditLog,
    BPointIvaMapping,
    Base,
    CacheKonto,
    Fahrzeug,
    KontenRegel,
    Kunde,
    ProcessedInvoice,
)

logger = logging.getLogger(__name__)

CURRENT_ALEMBIC_HEAD = "0004_rules_direction_vehicle"

DEFAULT_BPOINT_IVA_MAPPINGS: List[Tuple[str, str, str, str]] = [
    ("22.00", "", "22", "IVA ordinaria 22%"),
    ("10.00", "", "10", "IVA ridotta 10%"),
    ("5.00", "", "05", "IVA ridotta 5%"),
    ("4.00", "", "04", "IVA minima 4%"),
    ("0.00", "N1", "E15", "Escluso Art. 15 (z. B. Bollo)"),
    ("0.00", "N2.1", "FC", "Non soggetto Art. 7-7septies"),
    ("0.00", "N2.2", "NS", "Non soggetto altri casi (z. B. Forfettario)"),
    ("0.00", "N3.1", "NI8", "Non imponibile Esportazione"),
    ("0.00", "N3.2", "NI41", "Non imponibile Cessione intra-UE"),
    ("0.00", "N4", "ES10", "Esente Art. 10"),
    ("0.00", "N5", "RM", "Regime del margine"),
    ("0.00", "N6", "RC", "Inversione contabile / Reverse Charge (Allgemein)"),
    ("0.00", "N6.7", "RC67", "Reverse Charge Bauleistungen / Edilizia"),
    ("0.00", "N7", "N7", "IVA assolta in altro stato UE"),
]


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _configure_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
    finally:
        cursor.close()


def _parse_legacy_rules_excel(file_path: str) -> List[dict]:
    """Minimales Excel-Parsing für initiale Migration ohne zirkulären Import."""
    if not file_path or not os.path.exists(file_path):
        return []
    from src.core.rules_engine import parse_excel_rules

    return parse_excel_rules(file_path)


def _parse_legacy_targa_excel(file_path: str) -> Dict[str, str]:
    vehicles: Dict[str, str] = {}
    if not file_path or not os.path.exists(file_path):
        return vehicles
    try:
        with pd.ExcelFile(file_path) as xl:
            sheet = "Fahrzeuge" if "Fahrzeuge" in xl.sheet_names else xl.sheet_names[0]
            df = pd.read_excel(xl, sheet_name=sheet)
        for _, row in df.iterrows():
            kz = str(row.get("Kennzeichen", "")).strip().upper().replace(" ", "")
            typ = str(row.get("Typ", "")).strip()
            if kz and kz != "NAN":
                vehicles[kz] = typ if typ and typ.upper() != "NAN" else "UNBEKANNT"
    except Exception as e:
        logger.warning("Konnte Legacy-TargaListe nicht einlesen (%s): %s", file_path, e)
    return vehicles


def _normalize_richtung(richtung: str) -> str:
    r = str(richtung or "BEIDE").strip().upper()
    if r in ("ER", "EINGANG", "PASSIVA"):
        return "ER"
    if r in ("AR", "AUSGANG", "ATTIVA"):
        return "AR"
    return "BEIDE"


def _priority_for_rule(
    is_client: bool,
    lieferant: str,
    suchbegriff: str,
    natura_code: str,
    richtung: str = "BEIDE",
    fahrzeugtyp: str = "",
) -> int:
    has_lief = bool(lieferant.strip())
    has_stich = bool(suchbegriff.strip())
    has_nat = bool(natura_code.strip())
    base = 0 if is_client else 40
    if has_lief and has_stich:
        tier = 10
    elif has_nat:
        tier = 20
    elif has_lief:
        tier = 30
    else:
        tier = 40
    # Konsistente Priorisierung bei Kunde & Global:
    # Exaktes ER/AR bzw. Fahrzeugtyp zieht innerhalb der jeweiligen Klasse nach vorne.
    spec_bonus = 0
    if _normalize_richtung(richtung) != "BEIDE":
        spec_bonus -= 1
    if str(fahrzeugtyp or "").strip():
        spec_bonus -= 2
    return base + tier + spec_bonus


class DatabaseService:
    """Zentraler, thread-sicherer Zugriff auf die einheitliche SQLite-Datenbank."""

    def __init__(self, db_path: str, auto_migrate: bool = True):
        self.db_path = os.path.abspath(db_path)
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self.engine = None
        self._session_factory = None
        self._init_engine()
        if auto_migrate:
            self._ensure_schema()

    def _init_engine(self) -> None:
        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"timeout": 15, "check_same_thread": False},
            future=True,
        )
        event.listen(self.engine, "connect", _configure_sqlite_pragmas)
        self._session_factory = sessionmaker(
            bind=self.engine,
            expire_on_commit=False,
            class_=Session,
            future=True,
        )

    @contextlib.contextmanager
    def session_scope(self):
        session: Session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def close(self) -> None:
        if self.engine is not None:
            self.engine.dispose()

    def reinit(self) -> None:
        self.close()
        self._init_engine()
        self._ensure_schema()

    def backup_to_file(self, target_path: str) -> None:
        """Erstellt einen atomaren, WAL-sicheren SQLite-Snapshot via Connection.backup()."""
        os.makedirs(os.path.dirname(os.path.abspath(target_path)), exist_ok=True)
        with contextlib.closing(sqlite3.connect(self.db_path, timeout=15)) as src:
            with contextlib.closing(sqlite3.connect(target_path, timeout=15)) as dst:
                src.backup(dst)

    def _ensure_schema(self) -> None:
        """Erkennt Legacy-Tabellen, migriert sie verlustfrei und legt das aktuelle Schema an."""
        legacy_cache_rows: List[Tuple] = []
        legacy_rule_rows: List[Tuple] = []
        had_legacy_cache = False
        had_legacy_rules = False

        insp = inspect(self.engine)
        existing_tables = set(insp.get_table_names())

        # Legacy cache_konten (kunden_id TEXT statt kunde_id INTEGER) erkennen
        if "cache_konten" in existing_tables:
            cols = {c["name"] for c in insp.get_columns("cache_konten")}
            if "kunden_id" in cols and "kunde_id" not in cols:
                had_legacy_cache = True
                with contextlib.closing(sqlite3.connect(self.db_path, timeout=15)) as conn:
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT kunden_id, supplier, description, konto, COALESCE(confirmed, 0) FROM cache_konten"
                    )
                    legacy_cache_rows = cur.fetchall()
                    cur.execute("DROP TABLE IF EXISTS _legacy_cache_konten")
                    cur.execute("ALTER TABLE cache_konten RENAME TO _legacy_cache_konten")
                    conn.commit()

        # Legacy kontenregeln (kunden_id TEXT statt kunde_id INTEGER) erkennen
        if "kontenregeln" in existing_tables:
            cols = {c["name"] for c in insp.get_columns("kontenregeln")}
            if "kunden_id" in cols and "kunde_id" not in cols:
                had_legacy_rules = True
                with contextlib.closing(sqlite3.connect(self.db_path, timeout=15)) as conn:
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT kunden_id, lieferant, suchbegriff, konto, COALESCE(prioritaet, 50) FROM kontenregeln"
                    )
                    legacy_rule_rows = cur.fetchall()
                    cur.execute("DROP TABLE IF EXISTS _legacy_kontenregeln")
                    cur.execute("ALTER TABLE kontenregeln RENAME TO _legacy_kontenregeln")
                    conn.commit()

        Base.metadata.create_all(self.engine)

        # Bestehende cache_konten ggf. um supplier_vat & artikelcode erweitern (0003)
        with contextlib.closing(sqlite3.connect(self.db_path, timeout=15)) as conn:
            cur = conn.cursor()
            cur.execute("PRAGMA table_info(cache_konten)")
            cache_cols = {row[1] for row in cur.fetchall()}
            if "supplier_vat" not in cache_cols:
                cur.execute("ALTER TABLE cache_konten ADD COLUMN supplier_vat VARCHAR(50) NOT NULL DEFAULT ''")
            if "artikelcode" not in cache_cols:
                cur.execute("ALTER TABLE cache_konten ADD COLUMN artikelcode VARCHAR(120) NOT NULL DEFAULT ''")
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_cache_kunde_vat_art ON cache_konten (kunde_id, supplier_vat, artikelcode)"
            )

            # Bestehende kontenregeln ggf. um richtung & fahrzeugtyp erweitern (0004)
            cur.execute("PRAGMA table_info(kontenregeln)")
            rule_cols = {row[1] for row in cur.fetchall()}
            if "richtung" not in rule_cols:
                cur.execute("ALTER TABLE kontenregeln ADD COLUMN richtung VARCHAR(10) NOT NULL DEFAULT 'BEIDE'")
            if "fahrzeugtyp" not in rule_cols:
                cur.execute("ALTER TABLE kontenregeln ADD COLUMN fahrzeugtyp VARCHAR(64) NOT NULL DEFAULT ''")

            # alembic_version auf aktuelle Revision setzen/aktualisieren
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='alembic_version'")
            if cur.fetchone() is None:
                cur.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
                cur.execute("INSERT INTO alembic_version (version_num) VALUES (?)", (CURRENT_ALEMBIC_HEAD,))
            else:
                cur.execute("DELETE FROM alembic_version")
                cur.execute("INSERT INTO alembic_version (version_num) VALUES (?)", (CURRENT_ALEMBIC_HEAD,))
            conn.commit()

        self._seed_default_bpoint_iva_mappings()

        if had_legacy_cache and legacy_cache_rows:
            self._import_legacy_cache_rows(legacy_cache_rows)
        if had_legacy_rules and legacy_rule_rows:
            self._import_legacy_rule_rows(legacy_rule_rows)

    def _seed_default_bpoint_iva_mappings(self) -> None:
        with self.session_scope() as session:
            if session.query(BPointIvaMapping).count() > 0:
                return
            for mwst_rate, natura_code, bpoint_code, description in DEFAULT_BPOINT_IVA_MAPPINGS:
                session.add(
                    BPointIvaMapping(
                        mwst_rate=mwst_rate,
                        natura_code=natura_code,
                        bpoint_code=bpoint_code,
                        description=description,
                    )
                )

    def _get_or_create_client_id(self, session: Session, name: str) -> int:
        clean_name = name.strip()
        kunde = session.query(Kunde).filter_by(name=clean_name).first()
        if kunde:
            return kunde.id
        folder = sanitize_filename(clean_name) or "Unbekannt"
        existing_folder = session.query(Kunde).filter_by(folder_name=folder).first()
        if existing_folder:
            return existing_folder.id
        kunde = Kunde(name=clean_name, folder_name=folder)
        session.add(kunde)
        session.flush()
        return kunde.id

    def _import_legacy_cache_rows(self, rows: List[Tuple]) -> None:
        with self.session_scope() as session:
            for kunden_id_txt, supplier, description, konto, confirmed in rows:
                if not kunden_id_txt or not konto:
                    continue
                kid = self._get_or_create_client_id(session, str(kunden_id_txt))
                desc_clean, ctx = split_legacy_context(str(description or ""))
                code = strip_konto_display_name(str(konto))
                if not code:
                    continue
                stmt = sqlite_insert(CacheKonto).values(
                    kunde_id=kid,
                    supplier=str(supplier or "").strip().upper(),
                    description=desc_clean.strip().upper(),
                    context=ctx.strip().upper(),
                    konto_code=code,
                    confirmed=bool(confirmed),
                    source="migration",
                    model_name="",
                    updated_at=_utcnow(),
                )
                stmt = stmt.on_conflict_do_nothing(index_elements=["kunde_id", "supplier", "description", "context"])
                session.execute(stmt)
        logger.info("Legacy cache_konten erfolgreich migriert (%d Zeilen).", len(rows))

    def _import_legacy_rule_rows(self, rows: List[Tuple]) -> None:
        with self.session_scope() as session:
            for kunden_id_txt, lieferant, suchbegriff, konto, prio in rows:
                code = strip_konto_display_name(str(konto or ""))
                lief = str(lieferant or "").strip().lower()
                stich = str(suchbegriff or "").strip().lower()
                if not code or (not lief and not stich):
                    continue
                is_global = str(kunden_id_txt or "").strip().upper() == "GLOBAL"
                kid = None if is_global else self._get_or_create_client_id(session, str(kunden_id_txt))
                session.add(
                    KontenRegel(
                        kunde_id=kid,
                        lieferant=lief,
                        suchbegriff=stich,
                        natura_code="",
                        konto_code=code,
                        prioritaet=_priority_for_rule(not is_global, lief, stich, ""),
                    )
                )
        logger.info("Legacy kontenregeln erfolgreich migriert (%d Zeilen).", len(rows))

    def migrate_legacy_data(
        self,
        legacy_kunden_db_path: Optional[str] = None,
        legacy_rules_excel: Optional[str] = None,
        legacy_targa_excel: Optional[str] = None,
    ) -> None:
        """Migriert optional Daten aus einer früheren Kunden/kunden.db sowie Excel-Stammdaten."""
        # 1. Legacy Kunden/kunden.db
        if legacy_kunden_db_path and os.path.exists(legacy_kunden_db_path):
            if os.path.abspath(legacy_kunden_db_path) != self.db_path:
                try:
                    with contextlib.closing(sqlite3.connect(legacy_kunden_db_path, timeout=10)) as conn:
                        cur = conn.cursor()
                        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='kunden'")
                        if cur.fetchone():
                            cur.execute(
                                "SELECT name, rechtsform, beschreibung, partita_iva, codice_fiscale, "
                                "regime_contabile, liquidazione_iva, adresse, pec, sdi, iban FROM kunden"
                            )
                            rows = cur.fetchall()
                            with self.session_scope() as session:
                                for row in rows:
                                    name = str(row[0] or "").strip()
                                    if not name:
                                        continue
                                    existing = session.query(Kunde).filter_by(name=name).first()
                                    if existing:
                                        # Leere Felder ergänzen, ohne neuere Daten zu überschreiben
                                        if not existing.beschreibung and row[2]:
                                            existing.beschreibung = str(row[2])
                                        if not existing.partita_iva and row[3]:
                                            existing.partita_iva = str(row[3])
                                        if not existing.codice_fiscale and row[4]:
                                            existing.codice_fiscale = str(row[4])
                                        if not existing.rechtsform and row[1]:
                                            existing.rechtsform = str(row[1])
                                        if not existing.regime_contabile and row[5]:
                                            existing.regime_contabile = str(row[5])
                                        if not existing.liquidazione_iva and row[6]:
                                            existing.liquidazione_iva = str(row[6])
                                        if not existing.adresse and row[7]:
                                            existing.adresse = str(row[7])
                                        if not existing.pec and row[8]:
                                            existing.pec = str(row[8])
                                        if not existing.sdi and row[9]:
                                            existing.sdi = str(row[9])
                                        if not existing.iban and row[10]:
                                            existing.iban = str(row[10])
                                    else:
                                        session.add(
                                            Kunde(
                                                name=name,
                                                folder_name=sanitize_filename(name) or "Unbekannt",
                                                rechtsform=str(row[1] or ""),
                                                beschreibung=str(row[2] or ""),
                                                partita_iva=str(row[3] or ""),
                                                codice_fiscale=str(row[4] or ""),
                                                regime_contabile=str(row[5] or ""),
                                                liquidazione_iva=str(row[6] or ""),
                                                adresse=str(row[7] or ""),
                                                pec=str(row[8] or ""),
                                                sdi=str(row[9] or ""),
                                                iban=str(row[10] or ""),
                                            )
                                        )
                            if rows:
                                logger.info("Legacy kunden.db migriert (%d Kunden).", len(rows))
                except Exception as e:
                    logger.warning("Migration aus %s fehlgeschlagen: %s", legacy_kunden_db_path, e)

        # 2. Initiale Globale Kontenregeln aus Excel (nur falls globale Regeln in DB noch leer)
        if legacy_rules_excel and os.path.exists(legacy_rules_excel):
            with self.session_scope() as session:
                global_count = session.query(KontenRegel).filter(KontenRegel.kunde_id.is_(None)).count()
            if global_count == 0:
                parsed = _parse_legacy_rules_excel(legacy_rules_excel)
                if parsed:
                    self.replace_rules(None, parsed)
                    logger.info("Globale Kontenregeln aus Excel initial importiert (%d).", len(parsed))

        # 3. Initiale Fahrzeuge aus TargaListe.xlsx (nur falls Tabelle leer)
        if legacy_targa_excel and os.path.exists(legacy_targa_excel):
            with self.session_scope() as session:
                veh_count = session.query(Fahrzeug).count()
            if veh_count == 0:
                vehicles = _parse_legacy_targa_excel(legacy_targa_excel)
                if vehicles:
                    self.upsert_vehicles(vehicles)
                    logger.info("Fahrzeuge aus TargaListe.xlsx initial importiert (%d).", len(vehicles))

    # ------------------------------------------------------------------
    # KUNDEN
    # ------------------------------------------------------------------
    def list_clients(self) -> List[str]:
        with self.session_scope() as session:
            rows = session.query(Kunde.name).order_by(Kunde.name.asc()).all()
            return [r[0] for r in rows]

    def count_clients(self) -> int:
        with self.session_scope() as session:
            return session.query(Kunde).count()

    def get_client(self, name: str) -> Optional[dict]:
        if not name:
            return None
        with self.session_scope() as session:
            kunde = session.query(Kunde).filter((Kunde.name == name) | (Kunde.folder_name == name)).first()
            if not kunde:
                return None
            return self._client_to_dict(kunde)

    @staticmethod
    def _client_to_dict(kunde: Kunde) -> dict:
        return {
            "id": kunde.id,
            "Kundenname": kunde.name,
            "folder_name": kunde.folder_name,
            "Rechtsform": kunde.rechtsform or "",
            "Beschreibung": kunde.beschreibung or "",
            "Partita_IVA": kunde.partita_iva or "",
            "Codice_Fiscale": kunde.codice_fiscale or "",
            "Regime_Contabile": kunde.regime_contabile or "",
            "Liquidazione_IVA": kunde.liquidazione_iva or "",
            "Adresse": kunde.adresse or "",
            "PEC": kunde.pec or "",
            "SDI": kunde.sdi or "",
            "IBAN": kunde.iban or "",
        }

    def upsert_client(self, client_data: dict, is_edit: bool = False) -> Tuple[bool, str, Optional[int]]:
        name = str(client_data.get("Kundenname", "")).strip()
        folder = sanitize_filename(name)
        if not name or not folder:
            return False, "Firmenname darf nicht leer sein.", None

        with self.session_scope() as session:
            kunde = session.query(Kunde).filter((Kunde.name == name) | (Kunde.folder_name == folder)).first()
            if not is_edit and kunde is not None:
                return False, f"Kunde '{name}' existiert bereits!", None
            if kunde is None:
                kunde = Kunde(name=name, folder_name=folder)
                session.add(kunde)

            kunde.rechtsform = str(client_data.get("Rechtsform", "") or "")
            kunde.beschreibung = str(client_data.get("Beschreibung", "") or "")
            kunde.partita_iva = str(client_data.get("Partita_IVA", "") or "")
            kunde.codice_fiscale = str(client_data.get("Codice_Fiscale", "") or "")
            kunde.regime_contabile = str(client_data.get("Regime_Contabile", "") or "")
            kunde.liquidazione_iva = str(client_data.get("Liquidazione_IVA", "") or "")
            kunde.adresse = str(client_data.get("Adresse", "") or "")
            kunde.pec = str(client_data.get("PEC", "") or "")
            kunde.sdi = str(client_data.get("SDI", "") or "")
            kunde.iban = str(client_data.get("IBAN", "") or "")
            kunde.updated_at = _utcnow()
            session.flush()
            kid = kunde.id
            final_name = kunde.name
        return True, final_name, kid

    def rename_client(self, old_name: str, new_name: str, new_folder_name: str) -> Tuple[bool, str]:
        with self.session_scope() as session:
            kunde = session.query(Kunde).filter_by(name=old_name).first()
            if not kunde:
                return False, f"Kunde '{old_name}' nicht gefunden."
            conflict = (
                session.query(Kunde)
                .filter(((Kunde.name == new_name) | (Kunde.folder_name == new_folder_name)) & (Kunde.id != kunde.id))
                .first()
            )
            if conflict:
                return False, f"Ein Kunde mit dem Namen '{new_name}' existiert bereits."
            kunde.name = new_name
            kunde.folder_name = new_folder_name
            kunde.updated_at = _utcnow()
        return True, new_name

    def delete_client(self, name: str) -> Tuple[bool, str]:
        with self.session_scope() as session:
            kunde = session.query(Kunde).filter((Kunde.name == name) | (Kunde.folder_name == name)).first()
            if not kunde:
                return False, f"Kunde '{name}' nicht gefunden."
            folder = kunde.folder_name
            session.delete(kunde)
        return True, folder

    # ------------------------------------------------------------------
    # CACHE KONTEN
    # ------------------------------------------------------------------
    def get_cache_entries(self, client_name: str) -> List[dict]:
        with self.session_scope() as session:
            kunde = session.query(Kunde).filter((Kunde.name == client_name) | (Kunde.folder_name == client_name)).first()
            if not kunde:
                return []
            rows = (
                session.query(CacheKonto)
                .filter_by(kunde_id=kunde.id)
                .order_by(CacheKonto.supplier.asc(), CacheKonto.description.asc())
                .all()
            )
            return [
                {
                    "id": r.id,
                    "supplier": r.supplier,
                    "supplier_vat": r.supplier_vat or "",
                    "artikelcode": r.artikelcode or "",
                    "description": r.description,
                    "context": r.context or "",
                    "konto_code": r.konto_code,
                    "confirmed": bool(r.confirmed),
                    "source": r.source or "ki",
                    "model_name": r.model_name or "",
                    "confidence": r.confidence,
                    "updated_at": r.updated_at.isoformat() if r.updated_at else "",
                }
                for r in rows
            ]

    def get_cache_lookup(self, client_name: str) -> Dict[Tuple[str, str, str], dict]:
        """Liefert Lookup-Dict mit Tupel-Key (SUPPLIER, DESCRIPTION, CONTEXT)."""
        entries = self.get_cache_entries(client_name)
        lookup: Dict[Tuple[str, str, str], dict] = {}
        for e in entries:
            key = (
                e["supplier"].strip().upper(),
                e["description"].strip().upper(),
                e["context"].strip().upper(),
            )
            lookup[key] = {
                "id": e["id"],
                "value": e["konto_code"],
                "confirmed": e["confirmed"],
                "source": e["source"],
                "model_name": e["model_name"],
                "confidence": e["confidence"],
                "supplier_vat": e.get("supplier_vat", ""),
                "artikelcode": e.get("artikelcode", ""),
            }
        return lookup

    def upsert_cache_batch(self, client_name: str, entries: List[dict]) -> int:
        if not entries or not client_name:
            return 0
        count = 0
        with self.session_scope() as session:
            kid = self._get_or_create_client_id(session, client_name)
            for item in entries:
                supplier = str(item.get("supplier", "")).strip().upper()
                supplier_vat = normalize_vat(str(item.get("supplier_vat", "") or ""))
                artikelcode = str(item.get("artikelcode", "") or "").strip().upper()
                description = str(item.get("description", "")).strip().upper()
                context = str(item.get("context", "") or "").strip().upper()
                konto_code = strip_konto_display_name(item.get("konto_code", item.get("value", "")))
                if not supplier and not description:
                    continue
                if not konto_code or konto_code == "???":
                    continue
                confirmed = bool(item.get("confirmed", False))
                source = str(item.get("source", "ki") or "ki")
                model_name = str(item.get("model_name", "") or "")
                confidence = item.get("confidence", None)
                if confidence is not None:
                    try:
                        confidence = int(confidence)
                    except (ValueError, TypeError):
                        confidence = None

                stmt = sqlite_insert(CacheKonto).values(
                    kunde_id=kid,
                    supplier=supplier,
                    supplier_vat=supplier_vat,
                    artikelcode=artikelcode,
                    description=description,
                    context=context,
                    konto_code=konto_code,
                    confirmed=confirmed,
                    source=source,
                    model_name=model_name,
                    confidence=confidence,
                    updated_at=_utcnow(),
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=["kunde_id", "supplier", "description", "context"],
                    set_={
                        "supplier_vat": func.coalesce(func.nullif(stmt.excluded.supplier_vat, ""), CacheKonto.supplier_vat),
                        "artikelcode": func.coalesce(func.nullif(stmt.excluded.artikelcode, ""), CacheKonto.artikelcode),
                        "konto_code": stmt.excluded.konto_code,
                        "confirmed": stmt.excluded.confirmed,
                        "source": stmt.excluded.source,
                        "model_name": stmt.excluded.model_name,
                        "confidence": stmt.excluded.confidence,
                        "updated_at": stmt.excluded.updated_at,
                    },
                )
                session.execute(stmt)
                count += 1
        return count

    def update_cache_entry(
        self,
        entry_id: int,
        konto_code: Optional[str] = None,
        confirmed: Optional[bool] = None,
        source: Optional[str] = None,
    ) -> bool:
        with self.session_scope() as session:
            row = session.query(CacheKonto).filter_by(id=entry_id).first()
            if not row:
                return False
            if konto_code is not None:
                clean_code = strip_konto_display_name(konto_code)
                if clean_code:
                    row.konto_code = clean_code
            if confirmed is not None:
                row.confirmed = bool(confirmed)
            if source is not None:
                row.source = source
            row.updated_at = _utcnow()
            return True

    def delete_cache_entries(self, entry_ids: List[int]) -> int:
        if not entry_ids:
            return 0
        with self.session_scope() as session:
            deleted = session.query(CacheKonto).filter(CacheKonto.id.in_(entry_ids)).delete(synchronize_session=False)
            return int(deleted)

    def get_clients_with_unconfirmed_cache(self) -> set[str]:
        with self.session_scope() as session:
            rows = (
                session.query(Kunde.name)
                .join(CacheKonto, CacheKonto.kunde_id == Kunde.id)
                .filter(CacheKonto.confirmed.is_(False))
                .distinct()
                .all()
            )
            return {r[0] for r in rows}

    # ------------------------------------------------------------------
    # REGELN
    # ------------------------------------------------------------------
    def list_rules(self, client_name: Optional[str] = None) -> List[dict]:
        with self.session_scope() as session:
            q = session.query(KontenRegel)
            if client_name is None:
                q = q.filter(KontenRegel.kunde_id.is_(None))
            else:
                kunde = session.query(Kunde).filter((Kunde.name == client_name) | (Kunde.folder_name == client_name)).first()
                if not kunde:
                    return []
                q = q.filter(KontenRegel.kunde_id == kunde.id)
            rows = q.order_by(KontenRegel.prioritaet.asc(), KontenRegel.id.asc()).all()
            return [
                {
                    "id": r.id,
                    "kunde_id": r.kunde_id,
                    "lieferant": r.lieferant or "",
                    "suchbegriff": r.suchbegriff or "",
                    "natura_code": r.natura_code or "",
                    "richtung": _normalize_richtung(getattr(r, "richtung", "BEIDE")),
                    "fahrzeugtyp": (getattr(r, "fahrzeugtyp", "") or "").strip().upper(),
                    "konto": r.konto_code,
                    "konto_code": r.konto_code,
                    "prioritaet": r.prioritaet,
                }
                for r in rows
            ]

    def count_rules(self, client_name: Optional[str] = None, include_all: bool = False) -> int:
        with self.session_scope() as session:
            q = session.query(KontenRegel)
            if not include_all:
                if client_name is None:
                    q = q.filter(KontenRegel.kunde_id.is_(None))
                else:
                    kunde = (
                        session.query(Kunde)
                        .filter((Kunde.name == client_name) | (Kunde.folder_name == client_name))
                        .first()
                    )
                    if not kunde:
                        return 0
                    q = q.filter(KontenRegel.kunde_id == kunde.id)
            return q.count()

    def replace_rules(self, client_name: Optional[str], rules_list: List[dict]) -> int:
        with self.session_scope() as session:
            is_client = client_name is not None
            kid = self._get_or_create_client_id(session, client_name) if is_client else None
            if kid is None:
                session.query(KontenRegel).filter(KontenRegel.kunde_id.is_(None)).delete(synchronize_session=False)
            else:
                session.query(KontenRegel).filter(KontenRegel.kunde_id == kid).delete(synchronize_session=False)

            inserted = 0
            seen_sigs = set()
            for r in rules_list:
                lief = str(r.get("lieferant", "") or "").strip().lower()
                stich = str(r.get("suchbegriff", "") or "").strip().lower()
                natura = str(r.get("natura_code", r.get("natura", "")) or "").strip().upper()
                richtung = _normalize_richtung(r.get("richtung", "BEIDE"))
                fzg = str(r.get("fahrzeugtyp", "") or "").strip().upper()
                code = strip_konto_display_name(r.get("konto_code", r.get("konto", "")))
                if not code or (not lief and not stich and not natura):
                    continue
                sig = (lief, stich, natura, richtung, fzg)
                if sig in seen_sigs:
                    continue
                seen_sigs.add(sig)
                prio = int(r.get("prioritaet") or _priority_for_rule(is_client, lief, stich, natura, richtung, fzg))
                session.add(
                    KontenRegel(
                        kunde_id=kid,
                        lieferant=lief,
                        suchbegriff=stich,
                        natura_code=natura,
                        richtung=richtung,
                        fahrzeugtyp=fzg,
                        konto_code=code,
                        prioritaet=prio,
                    )
                )
                inserted += 1
            return inserted

    def append_rules(self, client_name: Optional[str], rules_list: List[dict]) -> Tuple[int, int]:
        """Fügt neue Regeln hinzu und überspringt Dubletten. Gibt (hinzugefügt, übersprungen) zurück."""
        added = 0
        skipped = 0
        with self.session_scope() as session:
            is_client = client_name is not None
            kid = self._get_or_create_client_id(session, client_name) if is_client else None
            q = session.query(KontenRegel)
            q = q.filter(KontenRegel.kunde_id.is_(None)) if kid is None else q.filter(KontenRegel.kunde_id == kid)
            existing_sigs = {
                (
                    (row.lieferant or "").strip().lower(),
                    (row.suchbegriff or "").strip().lower(),
                    (row.natura_code or "").strip().upper(),
                    _normalize_richtung(getattr(row, "richtung", "BEIDE")),
                    (getattr(row, "fahrzeugtyp", "") or "").strip().upper(),
                )
                for row in q.all()
            }
            for r in rules_list:
                lief = str(r.get("lieferant", "") or "").strip().lower()
                stich = str(r.get("suchbegriff", "") or "").strip().lower()
                natura = str(r.get("natura_code", r.get("natura", "")) or "").strip().upper()
                richtung = _normalize_richtung(r.get("richtung", "BEIDE"))
                fzg = str(r.get("fahrzeugtyp", "") or "").strip().upper()
                code = strip_konto_display_name(r.get("konto_code", r.get("konto", "")))
                if not code or (not lief and not stich and not natura):
                    skipped += 1
                    continue
                sig = (lief, stich, natura, richtung, fzg)
                if sig in existing_sigs:
                    skipped += 1
                    continue
                existing_sigs.add(sig)
                session.add(
                    KontenRegel(
                        kunde_id=kid,
                        lieferant=lief,
                        suchbegriff=stich,
                        natura_code=natura,
                        richtung=richtung,
                        fahrzeugtyp=fzg,
                        konto_code=code,
                        prioritaet=_priority_for_rule(is_client, lief, stich, natura, richtung, fzg),
                    )
                )
                added += 1
        return added, skipped

    def add_rule(
        self,
        konto_code: str,
        lieferant: str = "",
        suchbegriff: str = "",
        natura_code: str = "",
        client_name: Optional[str] = None,
        richtung: str = "BEIDE",
        fahrzeugtyp: str = "",
        skip_duplicates: bool = True,
    ) -> Optional[int]:
        lief = lieferant.strip().lower()
        stich = suchbegriff.strip().lower()
        natura = natura_code.strip().upper()
        richtung_n = _normalize_richtung(richtung)
        fzg = str(fahrzeugtyp or "").strip().upper()
        code = strip_konto_display_name(konto_code)
        if not code or (not lief and not stich and not natura):
            return None
        with self.session_scope() as session:
            is_client = client_name is not None
            kid = self._get_or_create_client_id(session, client_name) if is_client else None
            if skip_duplicates:
                q = session.query(KontenRegel)
                q = q.filter(KontenRegel.kunde_id.is_(None)) if kid is None else q.filter(KontenRegel.kunde_id == kid)
                existing = (
                    q.filter(
                        KontenRegel.lieferant == lief,
                        KontenRegel.suchbegriff == stich,
                        KontenRegel.natura_code == natura,
                        KontenRegel.richtung == richtung_n,
                        KontenRegel.fahrzeugtyp == fzg,
                    ).first()
                )
                if existing:
                    return existing.id
            regel = KontenRegel(
                kunde_id=kid,
                lieferant=lief,
                suchbegriff=stich,
                natura_code=natura,
                richtung=richtung_n,
                fahrzeugtyp=fzg,
                konto_code=code,
                prioritaet=_priority_for_rule(is_client, lief, stich, natura, richtung_n, fzg),
            )
            session.add(regel)
            session.flush()
            return regel.id

    def update_rule(
        self,
        rule_id: int,
        konto_code: str,
        lieferant: str = "",
        suchbegriff: str = "",
        natura_code: str = "",
        richtung: str = "BEIDE",
        fahrzeugtyp: str = "",
    ) -> bool:
        lief = lieferant.strip().lower()
        stich = suchbegriff.strip().lower()
        natura = natura_code.strip().upper()
        richtung_n = _normalize_richtung(richtung)
        fzg = str(fahrzeugtyp or "").strip().upper()
        code = strip_konto_display_name(konto_code)
        if not code or (not lief and not stich and not natura):
            return False
        with self.session_scope() as session:
            regel = session.query(KontenRegel).filter_by(id=int(rule_id)).first()
            if not regel:
                return False
            is_client = regel.kunde_id is not None
            regel.lieferant = lief
            regel.suchbegriff = stich
            regel.natura_code = natura
            regel.richtung = richtung_n
            regel.fahrzeugtyp = fzg
            regel.konto_code = code
            regel.prioritaet = _priority_for_rule(is_client, lief, stich, natura, richtung_n, fzg)
            return True

    def seed_starter_rules(
        self,
        client_name: Optional[str] = None,
        valid_er_konten: Optional[List[str]] = None,
        valid_ar_konten: Optional[List[str]] = None,
    ) -> Tuple[int, int]:
        """Lädt das kuratierte Südtiroler Starter-Regelset mit Dubletten- & optionalem Kontenplan-Schutz."""
        from src.core.rules_engine import STARTER_RULES

        filtered: List[dict] = []
        er_set = {k.replace(" ", "").upper() for k in (valid_er_konten or [])}
        ar_set = {k.replace(" ", "").upper() for k in (valid_ar_konten or [])}
        for r in STARTER_RULES:
            code_compact = strip_konto_display_name(r["konto_code"]).replace(" ", "").upper()
            richt = _normalize_richtung(r.get("richtung", "BEIDE"))
            if richt == "ER" and er_set and code_compact not in er_set:
                continue
            if richt == "AR" and ar_set and code_compact not in ar_set:
                continue
            filtered.append(r)
        return self.append_rules(client_name, filtered)

    def delete_rule(self, rule_id: int) -> bool:
        with self.session_scope() as session:
            deleted = session.query(KontenRegel).filter_by(id=rule_id).delete(synchronize_session=False)
            return deleted > 0

    def get_rules_for_client(self, client_name: Optional[str]) -> dict:
        buckets: dict[str, list[dict]] = {
            "client_kombi": [],
            "client_natura": [],
            "client_lieferant": [],
            "client_stichwort": [],
            "global_kombi": [],
            "global_natura": [],
            "global_stichwort": [],
            "global_lieferant": [],
        }

        def _bucket(prefix: str, r: dict) -> str:
            if r["lieferant"] and r["suchbegriff"]:
                return f"{prefix}_kombi"
            if r["natura_code"]:
                return f"{prefix}_natura"
            if r["lieferant"]:
                return f"{prefix}_lieferant"
            return f"{prefix}_stichwort"

        if client_name:
            for r in self.list_rules(client_name):
                buckets[_bucket("client", r)].append(r)

        for r in self.list_rules(None):
            buckets[_bucket("global", r)].append(r)

        return buckets

    # ------------------------------------------------------------------
    # FAHRZEUGE (TARGA)
    # ------------------------------------------------------------------
    def get_all_vehicles(self) -> Dict[str, str]:
        with self.session_scope() as session:
            rows = session.query(Fahrzeug).order_by(Fahrzeug.kennzeichen.asc()).all()
            return {r.kennzeichen: r.fahrzeugtyp for r in rows}

    def count_vehicles(self) -> int:
        with self.session_scope() as session:
            return session.query(Fahrzeug).count()

    def upsert_vehicles(self, vehicles: Dict[str, str]) -> int:
        if not vehicles:
            return 0
        count = 0
        with self.session_scope() as session:
            for raw_kz, raw_typ in vehicles.items():
                kz = str(raw_kz or "").strip().upper().replace(" ", "")
                if not kz:
                    continue
                typ = str(raw_typ or "UNBEKANNT").strip() or "UNBEKANNT"
                existing = session.query(Fahrzeug).filter_by(kennzeichen=kz).first()
                if existing:
                    # Bekannten Typ niemals mit UNBEKANNT überschreiben
                    if typ.upper() != "UNBEKANNT" or existing.fahrzeugtyp.upper() == "UNBEKANNT":
                        existing.fahrzeugtyp = typ
                        existing.updated_at = _utcnow()
                else:
                    session.add(Fahrzeug(kennzeichen=kz, fahrzeugtyp=typ, updated_at=_utcnow()))
                count += 1
        return count

    def delete_vehicle(self, kennzeichen: str) -> bool:
        kz = str(kennzeichen or "").strip().upper().replace(" ", "")
        if not kz:
            return False
        with self.session_scope() as session:
            deleted = session.query(Fahrzeug).filter_by(kennzeichen=kz).delete(synchronize_session=False)
            return deleted > 0

    # ------------------------------------------------------------------
    # VERARBEITETE RECHNUNGEN (DUBLETTENSCHUTZ)
    # ------------------------------------------------------------------
    def check_duplicate_invoice(
        self,
        client_name: str,
        sha256: str,
        supplier_vat: str = "",
        invoice_number: str = "",
        invoice_date: str = "",
    ) -> Optional[dict]:
        if not client_name:
            return None
        with self.session_scope() as session:
            kunde = session.query(Kunde).filter((Kunde.name == client_name) | (Kunde.folder_name == client_name)).first()
            if not kunde:
                return None

            row = None
            reason = ""
            if sha256:
                row = (
                    session.query(ProcessedInvoice)
                    .filter_by(kunde_id=kunde.id, sha256=sha256.strip().lower())
                    .first()
                )
                if row:
                    reason = "hash"

            sup_u = str(supplier_vat or "").strip().upper()
            num_u = str(invoice_number or "").strip().upper()
            date_u = str(invoice_date or "").strip()
            if row is None and sup_u and num_u and date_u:
                row = (
                    session.query(ProcessedInvoice)
                    .filter_by(
                        kunde_id=kunde.id,
                        supplier_vat=sup_u,
                        invoice_number=num_u,
                        invoice_date=date_u,
                    )
                    .first()
                )
                if row:
                    reason = "metadata"

            if not row:
                return None
            return {
                "id": row.id,
                "reason": reason,
                "sha256": row.sha256,
                "supplier_vat": row.supplier_vat,
                "invoice_number": row.invoice_number,
                "invoice_date": row.invoice_date,
                "filename": row.filename,
                "processed_at": row.processed_at.isoformat() if row.processed_at else "",
            }

    def record_processed_invoices(self, client_name: str, records: List[dict]) -> int:
        if not client_name or not records:
            return 0
        count = 0
        with self.session_scope() as session:
            kid = self._get_or_create_client_id(session, client_name)
            for rec in records:
                sha = str(rec.get("sha256", "") or "").strip().lower()
                if not sha:
                    continue
                stmt = sqlite_insert(ProcessedInvoice).values(
                    kunde_id=kid,
                    sha256=sha,
                    supplier_vat=str(rec.get("supplier_vat", "") or "").strip().upper(),
                    invoice_number=str(rec.get("invoice_number", "") or "").strip().upper(),
                    invoice_date=str(rec.get("invoice_date", "") or "").strip(),
                    doc_type=str(rec.get("doc_type", "") or "").strip(),
                    total_amount=str(rec.get("total_amount", "") or "").strip(),
                    filename=str(rec.get("filename", "") or "").strip(),
                    processed_at=_utcnow(),
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=["kunde_id", "sha256"],
                    set_={
                        "supplier_vat": stmt.excluded.supplier_vat,
                        "invoice_number": stmt.excluded.invoice_number,
                        "invoice_date": stmt.excluded.invoice_date,
                        "doc_type": stmt.excluded.doc_type,
                        "total_amount": stmt.excluded.total_amount,
                        "filename": stmt.excluded.filename,
                        "processed_at": stmt.excluded.processed_at,
                    },
                )
                session.execute(stmt)
                count += 1
        return count

    def count_processed_invoices(self, client_name: Optional[str] = None) -> int:
        with self.session_scope() as session:
            q = session.query(ProcessedInvoice)
            if client_name:
                kunde = session.query(Kunde).filter((Kunde.name == client_name) | (Kunde.folder_name == client_name)).first()
                if not kunde:
                    return 0
                q = q.filter(ProcessedInvoice.kunde_id == kunde.id)
            return q.count()

    def clear_processed_invoices(self, client_name: Optional[str] = None) -> int:
        with self.session_scope() as session:
            q = session.query(ProcessedInvoice)
            if client_name:
                kunde = session.query(Kunde).filter((Kunde.name == client_name) | (Kunde.folder_name == client_name)).first()
                if not kunde:
                    return 0
                q = q.filter(ProcessedInvoice.kunde_id == kunde.id)
            return int(q.delete(synchronize_session=False))

    # ------------------------------------------------------------------
    # B.POINT IVA MAPPINGS
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_mwst_rate_str(mwst_value) -> str:
        try:
            num = float(str(mwst_value).strip().replace(",", "."))
        except (ValueError, TypeError):
            num = 0.0
        # Wenn als Bruch (z. B. 0.22) übergeben, auf Prozent (22.00) umrechnen
        if 0.0 < abs(num) <= 1.0:
            num *= 100.0
        return f"{num:.2f}"

    def list_bpoint_iva_mappings(self) -> List[dict]:
        with self.session_scope() as session:
            rows = (
                session.query(BPointIvaMapping)
                .order_by(BPointIvaMapping.mwst_rate.desc(), BPointIvaMapping.natura_code.asc())
                .all()
            )
            return [
                {
                    "id": r.id,
                    "mwst_rate": r.mwst_rate,
                    "natura_code": r.natura_code or "",
                    "bpoint_code": r.bpoint_code,
                    "description": r.description or "",
                }
                for r in rows
            ]

    def upsert_bpoint_iva_mapping(
        self,
        mwst_rate,
        natura_code: str,
        bpoint_code: str,
        description: str = "",
    ) -> Optional[int]:
        rate_str = self._normalize_mwst_rate_str(mwst_rate)
        nat = str(natura_code or "").strip().upper()
        bp = str(bpoint_code or "").strip().upper()
        if not bp:
            return None
        with self.session_scope() as session:
            stmt = sqlite_insert(BPointIvaMapping).values(
                mwst_rate=rate_str,
                natura_code=nat,
                bpoint_code=bp,
                description=str(description or "").strip(),
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["mwst_rate", "natura_code"],
                set_={
                    "bpoint_code": stmt.excluded.bpoint_code,
                    "description": stmt.excluded.description,
                },
            )
            session.execute(stmt)
            row = session.query(BPointIvaMapping).filter_by(mwst_rate=rate_str, natura_code=nat).first()
            return row.id if row else None

    def delete_bpoint_iva_mapping(self, mapping_id: int) -> bool:
        with self.session_scope() as session:
            deleted = session.query(BPointIvaMapping).filter_by(id=mapping_id).delete(synchronize_session=False)
            return deleted > 0

    def resolve_bpoint_iva_code(self, mwst_fraction: float, natura_code: str = "") -> str:
        rate_str = self._normalize_mwst_rate_str(mwst_fraction)
        nat = str(natura_code or "").strip().upper()
        mappings = {(m["mwst_rate"], m["natura_code"].upper()): m["bpoint_code"] for m in self.list_bpoint_iva_mappings()}

        # 1. Exakter Treffer (Rate + Natura)
        if (rate_str, nat) in mappings:
            return mappings[(rate_str, nat)]
        # 2. Präfix-Treffer bei Natura (z. B. N6.3 -> N6)
        if nat and "." in nat:
            prefix = nat.split(".", 1)[0]
            if (rate_str, prefix) in mappings:
                return mappings[(rate_str, prefix)]
            if ("0.00", prefix) in mappings:
                return mappings[("0.00", prefix)]
        # 3. Falls keine Natura -> nur nach Rate
        if not nat and (rate_str, "") in mappings:
            return mappings[(rate_str, "")]
        # 4. Fallback
        if nat:
            return nat
        try:
            pct = int(round(float(rate_str)))
            return f"{pct:02d}" if pct < 10 else str(pct)
        except ValueError:
            return rate_str

    # ------------------------------------------------------------------
    # AUTO-REGELVORSCHLÄGE & FEW-SHOT BEISPIELE
    # ------------------------------------------------------------------
    def get_rule_suggestions(self, client_name: str, min_confirmations: int = 3) -> List[dict]:
        """Schlägt feste Lieferantenregeln (nur ER!) vor, wenn ein Lieferant >= N× bestätigt dasselbe Konto hat.

        AR-Einträge werden bewusst ausgeschlossen, da dort der eigene Mandant im Feld 'supplier' steht.
        """
        if not client_name:
            return []
        entries = self.get_cache_entries(client_name)
        existing_lief = {
            r["lieferant"].strip().lower()
            for r in self.list_rules(client_name)
            if r["lieferant"]
            and not r["suchbegriff"]
            and not r["natura_code"]
            and _normalize_richtung(r.get("richtung", "BEIDE")) in ("ER", "BEIDE")
        }
        grouped: Dict[str, List[str]] = {}
        for e in entries:
            if not e.get("confirmed"):
                continue
            ctx_parts = {p.strip().upper() for p in str(e.get("context", "") or "").split("|") if p.strip()}
            if "AR" in ctx_parts:
                continue
            sup = str(e.get("supplier", "") or "").strip()
            code = strip_konto_display_name(e.get("konto_code", ""))
            if not sup or not code:
                continue
            if sup.lower() in existing_lief:
                continue
            grouped.setdefault(sup, []).append(code)

        suggestions: List[dict] = []
        for sup, codes in sorted(grouped.items()):
            if len(codes) >= min_confirmations and len(set(codes)) == 1:
                suggestions.append(
                    {
                        "lieferant": sup,
                        "konto_code": codes[0],
                        "count": len(codes),
                        "richtung": "ER",
                    }
                )
        return suggestions

    def get_confirmed_cache_examples(self, client_name: str, limit: int = 60) -> List[dict]:
        if not client_name:
            return []
        with self.session_scope() as session:
            kunde = session.query(Kunde).filter((Kunde.name == client_name) | (Kunde.folder_name == client_name)).first()
            if not kunde:
                return []
            rows = (
                session.query(CacheKonto)
                .filter(CacheKonto.kunde_id == kunde.id, CacheKonto.confirmed.is_(True))
                .order_by(CacheKonto.updated_at.desc())
                .limit(limit)
                .all()
            )
            return [
                {
                    "supplier": r.supplier,
                    "description": r.description,
                    "context": r.context or "",
                    "konto_code": r.konto_code,
                }
                for r in rows
            ]

    # ------------------------------------------------------------------
    # AUDIT LOG
    # ------------------------------------------------------------------
    def log_audit(
        self,
        action: str,
        details: str = "",
        client_name: Optional[str] = None,
        kunde_id: Optional[int] = None,
    ) -> None:
        with self.session_scope() as session:
            kid = kunde_id
            if kid is None and client_name:
                kunde = session.query(Kunde).filter((Kunde.name == client_name) | (Kunde.folder_name == client_name)).first()
                kid = kunde.id if kunde else None
            session.add(AuditLog(kunde_id=kid, action=action, details=details, timestamp=_utcnow()))

    def get_recent_audit_logs(self, limit: int = 100) -> List[dict]:
        return self.get_audit_logs(client_name=None, limit=limit)

    def get_audit_logs(self, client_name: Optional[str] = None, limit: int = 250) -> List[dict]:
        with self.session_scope() as session:
            q = session.query(AuditLog, Kunde.name).outerjoin(Kunde, AuditLog.kunde_id == Kunde.id)
            if client_name:
                q = q.filter((Kunde.name == client_name) | (Kunde.folder_name == client_name))
            rows = q.order_by(AuditLog.timestamp.desc()).limit(limit).all()
            return [
                {
                    "id": log_row.id,
                    "timestamp": log_row.timestamp.isoformat() if log_row.timestamp else "",
                    "kunde_id": log_row.kunde_id,
                    "client_name": kunde_name or "",
                    "action": log_row.action,
                    "details": log_row.details,
                }
                for log_row, kunde_name in rows
            ]
