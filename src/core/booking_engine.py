from collections import Counter
import hashlib
import logging
import os
import shutil
import threading
import traceback
from typing import Callable, List, Optional

from src.core import booking_ai, rules_engine
from src.core.bpoint_exporter import export_bpoint_files
from src.core.cache_matcher import SupplierCacheIndex, normalize_cache_lookup
from src.core.excel_writer import write_invoices_excel
from src.core.sdi_parser import collect_invoice_files, parse_sdi_xml
from src.core.text_utils import (
    build_cache_context,
    clean_description_for_dedup,
    get_project_root,
    is_generic_auxiliary,
    is_similar_desc,
    normalize_vat,
    safe_float,
    strip_konto_display_name,
)
from src.ui.konto_picker import format_konto_with_name, get_konto_display_map

logger = logging.getLogger(__name__)


def _file_sha256(file_path: str) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def infer_aktiv_passiv(positions: List[dict]) -> None:
    """Ermittelt fehlende Aktiv/Passiv-Werte anhand der häufigsten MwSt-Nummer im Stapel."""
    all_vats = []
    for pos in positions:
        if pos.get("Liefer ID"):
            all_vats.append(pos["Liefer ID"])
        if pos.get("Kunden ID"):
            all_vats.append(pos["Kunden ID"])
    if not all_vats:
        return
    guessed_vat = Counter(all_vats).most_common(1)[0][0]
    for pos in positions:
        if not pos.get("Aktiv/Passiv"):
            if pos.get("Liefer ID") == guessed_vat:
                pos["Aktiv/Passiv"] = "Attiva"
            elif pos.get("Kunden ID") == guessed_vat:
                pos["Aktiv/Passiv"] = "Passiva"
            else:
                pos["Aktiv/Passiv"] = "Passiva"


def find_fuzzy_cache_match(
    supplier_name: str,
    desc_to_match: str,
    db_konten_cache: Optional[dict],
    threshold: float = 0.80,
    required_context: str = "",
    supplier_vat: str = "",
    artikelcode: str = "",
    confirmed_only_fuzzy: bool = True,
) -> Optional[dict]:
    """Sucht im Konten-Cache nach einem passenden Eintrag (Artikelcode, P.IVA/Rechtsform, bestätigtes Fuzzy)."""
    if (not supplier_name and not supplier_vat) or not db_konten_cache:
        return None
    lookup = normalize_cache_lookup(db_konten_cache)
    return SupplierCacheIndex(lookup).match(
        supplier_name,
        desc_to_match,
        threshold=threshold,
        required_context=required_context,
        supplier_vat=supplier_vat,
        artikelcode=artikelcode,
        confirmed_only_fuzzy=confirmed_only_fuzzy,
    )


def _assign_account_checked(
    item: dict,
    rules_dict: dict,
    valid_er_konten: Optional[set] = None,
    valid_ar_konten: Optional[set] = None,
) -> tuple[str, bool]:
    is_er = item.get("Aktiv/Passiv", "Passiva") != "Attiva"
    fahrzeugtyp = str(item.get("Fahrzeugtyp", "") or "").strip()
    conto, is_pending = rules_engine.assign_account(
        item["Desc_Norm"],
        item["Beschreibung"],
        item["Lieferant"],
        item["Liefer ID"],
        item["Kunden ID"],
        rules_dict,
        natura=item.get("Natura", ""),
        is_er=is_er,
        fahrzeugtyp=fahrzeugtyp,
    )
    if conto != "???":
        allowed = valid_er_konten if is_er else valid_ar_konten
        if allowed:
            compact = strip_konto_display_name(conto).replace(" ", "").upper()
            if compact not in allowed:
                logger.warning(
                    "Regel-Konto '%s' existiert nicht im %s-Kontenplan des Mandanten – Treffer verworfen (Fallback auf Cache/KI).",
                    conto,
                    "ER" if is_er else "AR",
                )
                return "???", False
    return conto, is_pending


def parse_xml_to_list(
    xml_path: str,
    targa_dict: dict,
    neue_targas_set: set,
    fehler_log: list,
    rules_dict: dict,
    shorten_description: bool = False,
    client_vat_id: str = "",
    db_konten_cache: Optional[dict] = None,
    cache_index: Optional[SupplierCacheIndex] = None,
    valid_er_konten: Optional[set] = None,
    valid_ar_konten: Optional[set] = None,
) -> List[dict]:
    cache_lookup = normalize_cache_lookup(db_konten_cache)
    active_index = cache_index or SupplierCacheIndex(cache_lookup)
    logger.info("Lese: %s", os.path.basename(xml_path))

    parsed_items = parse_sdi_xml(xml_path, targa_dict, neue_targas_set, fehler_log, shorten_description, client_vat_id)
    rechnungspositionen: List[dict] = []

    # 1. Hauptleistung ermitteln (größte nicht-generische Position)
    invoice_main_desc = ""
    invoice_main_item = None
    max_amount = -1.0
    for it in parsed_items:
        it_clean = clean_description_for_dedup(it.get("Beschreibung", "").strip())
        it_amount = abs(safe_float(str(it.get("Gesamtpreis_Roh", 0.0)), 0.0))
        if not is_generic_auxiliary(it_clean) and it_amount > max_amount and it_clean:
            max_amount = it_amount
            invoice_main_desc = it_clean
            invoice_main_item = it

    if not invoice_main_desc and parsed_items:
        for it in parsed_items:
            it_clean = clean_description_for_dedup(it.get("Beschreibung", "").strip())
            it_amount = abs(safe_float(str(it.get("Gesamtpreis_Roh", 0.0)), 0.0))
            if it_amount > max_amount and it_clean:
                max_amount = it_amount
                invoice_main_desc = it_clean
                invoice_main_item = it

    # 2. Konto der Hauptleistung vorab ermitteln
    main_conto = "???"
    main_is_pending = True
    if invoice_main_item:
        main_clean = clean_description_for_dedup(invoice_main_item.get("Beschreibung", ""))
        m_conto, m_pending = _assign_account_checked(
            invoice_main_item,
            rules_dict,
            valid_er_konten=valid_er_konten,
            valid_ar_konten=valid_ar_konten,
        )
        if m_conto != "???":
            main_conto = m_conto
            main_is_pending = m_pending
        else:
            main_fahrzeug = str(invoice_main_item.get("Fahrzeugtyp", "")).strip()
            main_base_ctx = main_fahrzeug.upper() if (main_fahrzeug and main_fahrzeug.upper() != "UNBEKANNT") else ""
            main_is_er = invoice_main_item.get("Aktiv/Passiv", "Passiva") != "Attiva"
            main_ctx = build_cache_context(
                main_base_ctx,
                natura=invoice_main_item.get("Natura", ""),
                is_er=main_is_er,
            )
            m_sup = str(invoice_main_item["Lieferant"]).strip().upper()
            m_raw = str(invoice_main_item["Beschreibung"]).strip().upper()
            k_ctx = (m_sup, main_clean.upper(), main_ctx)
            k_raw = (m_sup, m_raw, main_ctx)

            if k_ctx in cache_lookup:
                main_conto = strip_konto_display_name(cache_lookup[k_ctx]["value"])
                main_is_pending = not cache_lookup[k_ctx]["confirmed"]
            elif k_raw in cache_lookup:
                main_conto = strip_konto_display_name(cache_lookup[k_raw]["value"])
                main_is_pending = not cache_lookup[k_raw]["confirmed"]
            else:
                m_match = active_index.match(
                    invoice_main_item["Lieferant"],
                    main_clean,
                    required_context=main_ctx,
                    supplier_vat=invoice_main_item.get("Liefer ID", ""),
                    artikelcode=invoice_main_item.get("Artikelcode", ""),
                    confirmed_only_fuzzy=True,
                )
                if m_match:
                    main_conto = strip_konto_display_name(m_match["value"])
                    main_is_pending = not m_match["confirmed"]

    for item in parsed_items:
        clean_desc = clean_description_for_dedup(item["Beschreibung"])
        is_aux = is_generic_auxiliary(clean_desc)
        rechnung_kontext = invoice_main_desc if (is_aux and invoice_main_desc and invoice_main_desc != clean_desc) else ""
        fahrzeugtyp = str(item.get("Fahrzeugtyp", "")).strip()
        if fahrzeugtyp and fahrzeugtyp.upper() != "UNBEKANNT":
            rechnung_kontext = f"{rechnung_kontext} | {fahrzeugtyp}" if rechnung_kontext else fahrzeugtyp

        # 1. Priorität: Regeln (inkl. Natura, ER/AR, Fahrzeugtyp & Kontenplan-Check)
        conto, is_pending = _assign_account_checked(
            item,
            rules_dict,
            valid_er_konten=valid_er_konten,
            valid_ar_konten=valid_ar_konten,
        )

        # 2. Priorität: SQLite-Cache (Artikelcode, P.IVA/Name, bestätigtes Fuzzy) oder Vererbung von Hauptleistung
        if conto == "???":
            sup_u = str(item["Lieferant"]).strip().upper()
            clean_u = clean_desc.strip().upper()
            raw_u = str(item["Beschreibung"]).strip().upper()
            is_er_item = item.get("Aktiv/Passiv", "Passiva") != "Attiva"
            ctx_u = build_cache_context(
                rechnung_kontext,
                natura=item.get("Natura", ""),
                is_er=is_er_item,
            )

            if is_aux:
                k_ctx = (sup_u, clean_u, ctx_u)
                if ctx_u and k_ctx in cache_lookup:
                    conto = strip_konto_display_name(cache_lookup[k_ctx]["value"])
                    is_pending = not cache_lookup[k_ctx]["confirmed"]
                elif main_conto != "???":
                    conto = main_conto
                    is_pending = main_is_pending
                    if ctx_u:
                        cache_lookup[k_ctx] = {"value": main_conto, "confirmed": not main_is_pending}
                        active_index.add(
                            sup_u,
                            clean_u,
                            ctx_u,
                            cache_lookup[k_ctx],
                            supplier_vat=item.get("Liefer ID", ""),
                        )
            else:
                k_clean = (sup_u, clean_u, ctx_u)
                k_raw = (sup_u, raw_u, ctx_u)
                if k_clean in cache_lookup:
                    conto = strip_konto_display_name(cache_lookup[k_clean]["value"])
                    is_pending = not cache_lookup[k_clean]["confirmed"]
                elif k_raw in cache_lookup:
                    conto = strip_konto_display_name(cache_lookup[k_raw]["value"])
                    is_pending = not cache_lookup[k_raw]["confirmed"]
                else:
                    matched_cache = active_index.match(
                        item["Lieferant"],
                        clean_desc,
                        required_context=ctx_u,
                        supplier_vat=item.get("Liefer ID", ""),
                        artikelcode=item.get("Artikelcode", ""),
                        confirmed_only_fuzzy=True,
                    )
                    if matched_cache:
                        conto = strip_konto_display_name(matched_cache["value"])
                        is_pending = not matched_cache["confirmed"]
                        cache_lookup[k_clean] = matched_cache
                        active_index.add(
                            sup_u,
                            clean_u,
                            ctx_u,
                            matched_cache,
                            supplier_vat=item.get("Liefer ID", ""),
                            artikelcode=item.get("Artikelcode", ""),
                        )
                        if clean_desc == invoice_main_desc and main_conto == "???":
                            main_conto = conto
                            main_is_pending = is_pending

        waehrung = item.get("Waehrung", "EUR")
        rechnungspositionen.append(
            {
                "Aktiv/Passiv": item["Aktiv/Passiv"],
                "Typ": item["Typ"],
                "TipoDocumento": item.get("TipoDocumento", "TD01"),
                "Rechnungsnummer": item["Rechnungsnummer"],
                "Datum": item["Datum"],
                "Lieferant": item["Lieferant"],
                "Liefer ID": item["Liefer ID"],
                "Kunde": item["Kunde"],
                "Kunden ID": item["Kunden ID"],
                "Beschreibung": item["Beschreibung"],
                "Artikelcode": item.get("Artikelcode", ""),
                "Unterkonto": conto,
                "Hauptkonto": "",
                "is_pending": is_pending,
                "_is_aux": is_aux,
                "_rechnung_kontext": rechnung_kontext,
                "CdC": item["CdC"],
                "Kennzeichen": item["Kennzeichen"],
                "Fahrzeugtyp": item["Fahrzeugtyp"],
                "Menge": item["Menge"],
                f"Einzelpreis ({waehrung})": item["Einzelpreis_Roh"],
                f"Gesamtpreis ({waehrung})": item["Gesamtpreis_Roh"],
                "MwSt (%)": item["MwSt"],
                "Natura": item.get("Natura", ""),
                "Esigibilita_IVA": item.get("Esigibilita_IVA", ""),
                "Zahlungsart": item.get("Zahlungsart", ""),
                "Faelligkeit": item.get("Faelligkeit", ""),
                "Zahlungs_IBAN": item.get("Zahlungs_IBAN", ""),
                "Ritenuta_EUR": item.get("Ritenuta_EUR", 0.0),
                "Ritenuta_Prozent": item.get("Ritenuta_Prozent", 0.0),
                "Dokument_Brutto_XML": item.get("Dokument_Brutto_XML"),
                "Summencheck_OK": item.get("Summencheck_OK", True),
                "Summendifferenz_EUR": item.get("Summendifferenz_EUR", 0.0),
                "Dublette": "",
                "Dateiname": item.get("Dateiname", os.path.basename(xml_path)),
                "_bpoint_cedente": item.get("_bpoint_cedente"),
                "_bpoint_cessionario": item.get("_bpoint_cessionario"),
                "Ref_Doc_Data": item.get("Ref_Doc_Data", ""),
                "Ref_Doc_Numero": item.get("Ref_Doc_Numero", ""),
            }
        )

    if main_conto != "???":
        for pos in rechnungspositionen:
            if pos["Unterkonto"] == "???" and pos.get("_is_aux") and pos.get("_rechnung_kontext"):
                pos["Unterkonto"] = main_conto
                pos["is_pending"] = main_is_pending

    return rechnungspositionen


def run_conversion(
    paths: List[str],
    output_dir: Optional[str] = None,
    nutzerdaten_dir: Optional[str] = None,
    db=None,
    client_name: Optional[str] = None,
    config: Optional[dict] = None,
    provider=None,
    cancel_event: Optional[threading.Event] = None,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> List[str]:
    """Konvertiert XML/P7M/ZIP-Rechnungen zu Excel (+ optional B.Point-CSV) inkl. Dublettenschutz."""
    if not paths:
        logger.info("Keine Dateien oder Ordner übergeben.")
        return []

    alle_positionen: List[dict] = []
    ausgabe_ordner = output_dir
    generated_files: List[str] = []
    temp_dirs: List[str] = []

    try:
        for pfad in paths:
            if not ausgabe_ordner:
                ausgabe_ordner = os.path.dirname(pfad) if os.path.isfile(pfad) else pfad

        base_dir = get_project_root()
        cfg = config or {}
        resolved_client = (
            client_name
            or (os.path.basename(os.path.dirname(nutzerdaten_dir)) if nutzerdaten_dir else "Unbekannt")
        )

        targa_dict: dict = {}
        client_vat_id = ""
        client_description = ""
        client_rechtsform = ""
        rules_dict: dict = {}
        db_konten_cache: dict = {}

        if db is not None:
            targa_dict = db.get_all_vehicles()
            if resolved_client and resolved_client != "Unbekannt":
                c_data = db.get_client(resolved_client)
                if c_data:
                    client_vat_id = (c_data.get("Partita_IVA") or c_data.get("Codice_Fiscale") or "").strip()
                    client_description = (c_data.get("Beschreibung") or "").strip()
                    client_rechtsform = (c_data.get("Rechtsform") or "").strip()
                db_konten_cache = db.get_cache_lookup(resolved_client)
            rules_dict = db.get_rules_for_client(resolved_client if resolved_client != "Unbekannt" else None)

        cache_index = SupplierCacheIndex(normalize_cache_lookup(db_konten_cache))

        display_map = {}
        if resolved_client and resolved_client != "Unbekannt":
            try:
                kunden_base = (
                    os.path.dirname(os.path.dirname(os.path.dirname(nutzerdaten_dir)))
                    if nutzerdaten_dir
                    else base_dir
                )
                display_map = get_konto_display_map(resolved_client, base_dir=kunden_base)
            except Exception as e:
                logger.warning("Fehler beim Laden des Kontenplans: %s", e)

        shorten_description = bool(cfg.get("shorten_desc", False))
        skip_duplicates = bool(cfg.get("skip_duplicate_invoices", False))
        bpoint_enabled = bool(cfg.get("bpoint_export_enabled", True))
        neue_targas_set: set = set()
        fehler_log: list = []
        processed_records: List[dict] = []
        duplicate_count = 0

        valid_er_konten: Optional[set] = None
        valid_ar_konten: Optional[set] = None
        if nutzerdaten_dir:
            er_codes = booking_ai.extract_valid_konten(booking_ai.read_kontenplan_text(nutzerdaten_dir, is_er=True))
            ar_codes = booking_ai.extract_valid_konten(booking_ai.read_kontenplan_text(nutzerdaten_dir, is_er=False))
            if er_codes:
                valid_er_konten = {c.replace(" ", "").upper() for c in er_codes}
            if ar_codes:
                valid_ar_konten = {c.replace(" ", "").upper() for c in ar_codes}

        xml_files_to_process, temp_dirs = collect_invoice_files(paths)
        total_files = len(xml_files_to_process)

        for i, xml_file in enumerate(xml_files_to_process):
            if cancel_event and cancel_event.is_set():
                break

            file_hash = _file_sha256(xml_file)
            is_dup = False
            if db is not None and resolved_client != "Unbekannt" and hasattr(db, "check_duplicate_invoice"):
                dup_info = db.check_duplicate_invoice(resolved_client, sha256=file_hash)
                if dup_info:
                    is_dup = True
                    duplicate_count += 1
                    logger.warning(
                        "Dublette erkannt (%s): '%s' wurde bereits verarbeitet am %s.",
                        dup_info["reason"],
                        os.path.basename(xml_file),
                        dup_info.get("processed_at", "")[:10],
                    )
                    if skip_duplicates:
                        continue

            items = parse_xml_to_list(
                xml_file,
                targa_dict,
                neue_targas_set,
                fehler_log,
                rules_dict,
                shorten_description,
                client_vat_id,
                db_konten_cache,
                cache_index=cache_index,
                valid_er_konten=valid_er_konten,
                valid_ar_konten=valid_ar_konten,
            )

            if items:
                first = items[0]
                if not is_dup and db is not None and resolved_client != "Unbekannt" and hasattr(db, "check_duplicate_invoice"):
                    dup_meta = db.check_duplicate_invoice(
                        resolved_client,
                        sha256="",
                        supplier_vat=first.get("Liefer ID", ""),
                        invoice_number=first.get("Rechnungsnummer", ""),
                        invoice_date=first.get("Datum", ""),
                    )
                    if dup_meta:
                        is_dup = True
                        duplicate_count += 1
                        logger.warning(
                            "Dublette erkannt (Belegnummer): '%s' (%s vom %s) bereits vorhanden.",
                            os.path.basename(xml_file),
                            first.get("Rechnungsnummer", ""),
                            first.get("Datum", ""),
                        )
                        if skip_duplicates:
                            continue

                for pos in items:
                    pos["Dublette"] = "JA" if is_dup else ""

                processed_records.append(
                    {
                        "sha256": file_hash,
                        "supplier_vat": first.get("Liefer ID", ""),
                        "invoice_number": first.get("Rechnungsnummer", ""),
                        "invoice_date": first.get("Datum", ""),
                        "doc_type": first.get("TipoDocumento", ""),
                        "total_amount": str(first.get("Dokument_Brutto_XML") or ""),
                        "filename": os.path.basename(xml_file),
                    }
                )
                alle_positionen.extend(items)

            percent = int(((i + 1) / total_files) * 20) if total_files > 0 else 20
            if progress_callback:
                progress_callback(percent)
            else:
                logger.info("[PROGRESS:%d]", percent)

        if not alle_positionen:
            if duplicate_count:
                logger.info("Alle %d Datei(en) wurden als Dubletten übersprungen.", duplicate_count)
            else:
                logger.info("Es wurden keine gültigen Rechnungspositionen gefunden.")
            return []

        infer_aktiv_passiv(alle_positionen)

        unique_unknowns_er: dict = {}
        unique_unknowns_ar: dict = {}

        for i, pos in enumerate(alle_positionen):
            if pos.pop("is_pending", False):
                pos["_is_ai"] = True

            if pos.get("Unterkonto") == "???":
                desc_norm = clean_description_for_dedup(pos.get("Beschreibung", ""))
                liefer_id = pos.get("Liefer ID", "")
                kunden_id = pos.get("Kunden ID", "")
                natura = str(pos.get("Natura", "") or "").strip().upper()
                rechnung_kontext = pos.get("_rechnung_kontext", "")
                is_er = pos.get("Aktiv/Passiv", "Passiva") == "Passiva"
                target_dict = unique_unknowns_er if is_er else unique_unknowns_ar

                matched_key = None
                for existing_key in target_dict.keys():
                    e_liefer, e_desc, e_kunden, e_kontext, e_natura = existing_key
                    if e_liefer == liefer_id and e_kunden == kunden_id and e_kontext == rechnung_kontext and e_natura == natura:
                        if is_similar_desc(e_desc, desc_norm):
                            matched_key = existing_key
                            break

                if not matched_key:
                    matched_key = (liefer_id, desc_norm, kunden_id, rechnung_kontext, natura)
                    item_id = f"er_{len(unique_unknowns_er)}" if is_er else f"ar_{len(unique_unknowns_ar)}"
                    item_data = booking_ai.sanitize_item_for_llm(pos, is_er=is_er)
                    item_data["id"] = item_id
                    item_data["Desc_Norm"] = desc_norm
                    item_data["_cache_supplier"] = str(pos.get("Lieferant", "") or "").strip()
                    item_data["_supplier_vat"] = normalize_vat(liefer_id)
                    redact_terms = [
                        str(pos.get(k)).strip()
                        for k in ("Kunde", "Liefer ID", "Kunden ID", "Kennzeichen", "Zahlungs_IBAN", "Rechnungsnummer")
                        if pos.get(k) and str(pos.get(k)).strip()
                    ]
                    if not is_er and pos.get("Lieferant"):
                        redact_terms.append(str(pos.get("Lieferant")).strip())
                    if redact_terms:
                        item_data["_redact_terms"] = redact_terms
                    if rechnung_kontext:
                        item_data["Rechnung_Kontext"] = rechnung_kontext
                    target_dict[matched_key] = {"item": item_data, "indices": []}

                target_dict[matched_key]["indices"].append(i)

        if nutzerdaten_dir and (unique_unknowns_er or unique_unknowns_ar) and not (cancel_event and cancel_event.is_set()):
            for is_er, unknown_dict, label in (
                (True, unique_unknowns_er, "Eingangsrechnungs"),
                (False, unique_unknowns_ar, "Ausgangsrechnungs"),
            ):
                if not unknown_dict or (cancel_event and cancel_event.is_set()):
                    continue
                items_to_send = [u["item"] for u in unknown_dict.values()]
                total_dups = sum(len(u["indices"]) for u in unknown_dict.values())
                logger.info(
                    "Klassifiziere %d %s-Artikel per KI (dedupliziert von %d Positionen)...",
                    len(items_to_send),
                    label,
                    total_dups,
                )
                ai_results = booking_ai.classify_items_sync(
                    items_to_classify=items_to_send,
                    client_name=resolved_client,
                    nutzerdaten_dir=nutzerdaten_dir,
                    db=db,
                    provider=provider,
                    is_er=is_er,
                    client_description=client_description,
                    client_rechtsform=client_rechtsform,
                    config=cfg,
                    cancel_event=cancel_event,
                    progress_callback=progress_callback,
                )
                for data in unknown_dict.values():
                    uid = data["item"]["id"]
                    if uid in ai_results:
                        for original_i in data["indices"]:
                            alle_positionen[original_i]["Unterkonto"] = ai_results[uid]
                            alle_positionen[original_i]["_is_ai"] = True

            # Post-AI: Nebenpositionen erben Konto der Hauptposition derselben Rechnung
            for pos in alle_positionen:
                if pos.get("Unterkonto") == "???" and pos.get("_is_aux"):
                    ctx = pos.get("_rechnung_kontext", "")
                    ctx_base = ctx.split(" | ", 1)[0] if ctx else ""
                    rechnungs_nr = pos.get("Rechnungsnummer", "")
                    dateiname = pos.get("Dateiname", "")
                    liefer_id = pos.get("Liefer ID", "")
                    if ctx_base and rechnungs_nr:
                        for other in alle_positionen:
                            if (
                                other.get("Dateiname") == dateiname
                                and other.get("Rechnungsnummer") == rechnungs_nr
                                and other.get("Liefer ID") == liefer_id
                                and other.get("Unterkonto") != "???"
                                and not other.get("_is_aux")
                            ):
                                clean_other = clean_description_for_dedup(other.get("Beschreibung", ""))
                                if clean_other == ctx_base:
                                    pos["Unterkonto"] = other["Unterkonto"]
                                    pos["_is_ai"] = True
                                    break

        # Kontenplan-Anreicherung NUR für den Excel-Export
        for pos in alle_positionen:
            raw_konto = strip_konto_display_name(pos.get("Unterkonto"))
            enriched = format_konto_with_name(raw_konto, display_map) if (raw_konto and raw_konto != "???") else (raw_konto or "???")
            pos["Unterkonto"] = enriched
            if isinstance(enriched, str):
                if " – " in enriched:
                    konto_part, name_part = enriched.split(" – ", 1)
                    haupt_base = konto_part.split("_")[0].strip()
                    hauptkonto = f"{haupt_base} – {name_part}" if name_part else haupt_base
                elif "_" in enriched:
                    hauptkonto = enriched.split("_")[0].strip()
                else:
                    hauptkonto = enriched
                pos["Hauptkonto"] = int(hauptkonto) if isinstance(hauptkonto, str) and hauptkonto.isdigit() else hauptkonto
                if enriched.isdigit():
                    pos["Unterkonto"] = int(enriched)
            else:
                pos["Hauptkonto"] = enriched

        sammlung_ordner = ausgabe_ordner or os.path.join(base_dir, "Excel_Sammlung")
        os.makedirs(sammlung_ordner, exist_ok=True)

        excel_path = os.path.join(sammlung_ordner, "Gesammelte_Buchungen.xlsx")
        counter = 1
        while os.path.exists(excel_path):
            excel_path = os.path.join(sammlung_ordner, f"Gesammelte_Buchungen_{counter}.xlsx")
            counter += 1

        logger.info("Erstelle Excel-Datei mit %d Positionen...", len(alle_positionen))
        write_invoices_excel(alle_positionen, excel_path, include_account_summary=True)
        generated_files.append(excel_path)
        logger.info("[OK] Excel erfolgreich generiert: %s", excel_path)

        # B.Point-Export (86-Spalten-Tracciato neben der Excel-Datei)
        if bpoint_enabled:
            base_bp = os.path.splitext(excel_path)[0] + "_BPoint"
            created_bps = export_bpoint_files(alle_positionen, base_bp, db=db, config=cfg)
            for bp_file in created_bps:
                generated_files.append(bp_file)
                logger.info("[OK] B.Point-Export erstellt: %s", bp_file)

        if db is not None and neue_targas_set:
            db.upsert_vehicles({kz: "UNBEKANNT" for kz in neue_targas_set})
            logger.info("%d neue Kennzeichen in der Datenbank gespeichert.", len(neue_targas_set))

        if db is not None and resolved_client != "Unbekannt" and processed_records and hasattr(db, "record_processed_invoices"):
            db.record_processed_invoices(resolved_client, processed_records)

        if db is not None:
            db.log_audit(
                action="booking_run_completed",
                details=(
                    f"{len(alle_positionen)} Positionen, {len(processed_records)} Rechnungen"
                    + (f", {duplicate_count} Dubletten" if duplicate_count else "")
                    + f" -> {os.path.basename(excel_path)}"
                ),
                client_name=resolved_client if resolved_client != "Unbekannt" else None,
            )

        if fehler_log:
            log_pfad = os.path.join(sammlung_ordner, "Fehlgeschlagen.txt")
            with open(log_pfad, "w", encoding="utf-8") as f:
                f.write("Folgende Hinweise/Warnungen traten beim Verarbeiten auf:\n\n")
                for err in fehler_log:
                    f.write(f"- {err}\n")
            logger.warning("Achtung: %d Hinweis(e)/Warnung(en). Details siehe: %s", len(fehler_log), log_pfad)

        if progress_callback:
            progress_callback(100)
        else:
            logger.info("[PROGRESS:100]")

        return generated_files

    except Exception as e:
        logger.error("Ein unerwarteter Fehler ist aufgetreten: %s", e)
        logger.debug(traceback.format_exc())
        raise
    finally:
        for td in temp_dirs:
            shutil.rmtree(td, ignore_errors=True)
