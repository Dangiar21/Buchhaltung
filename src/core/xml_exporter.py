import logging
import os
import shutil
import threading
import traceback
from typing import Callable, List, Optional

from src.core.booking_engine import infer_aktiv_passiv
from src.core.excel_writer import write_invoices_excel
from src.core.sdi_parser import collect_invoice_files, parse_sdi_xml
from src.core.text_utils import get_project_root

logger = logging.getLogger(__name__)


def parse_xml_to_list(
    xml_path: str,
    targa_dict: Optional[dict] = None,
    neue_targas_set: Optional[set] = None,
    fehler_log: Optional[list] = None,
    shorten_description: bool = False,
    client_vat_id: str = "",
) -> List[dict]:
    if targa_dict is None:
        targa_dict = {}
    if neue_targas_set is None:
        neue_targas_set = set()
    if fehler_log is None:
        fehler_log = []

    logger.info("Lese: %s", os.path.basename(xml_path))
    try:
        parsed_items = parse_sdi_xml(xml_path, targa_dict, neue_targas_set, fehler_log, shorten_description, client_vat_id)
        rows = []
        for item in parsed_items:
            waehrung = item.get("Waehrung", "EUR")
            rows.append(
                {
                    "Aktiv/Passiv": item["Aktiv/Passiv"],
                    "Typ": item["Typ"],
                    "Rechnungsnummer": item["Rechnungsnummer"],
                    "Datum": item["Datum"],
                    "Lieferant": item["Lieferant"],
                    "Liefer ID": item["Liefer ID"],
                    "Kunde": item["Kunde"],
                    "Kunden ID": item["Kunden ID"],
                    "Beschreibung": item["Beschreibung"],
                    "Artikelcode": item.get("Artikelcode", ""),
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
                    "Summencheck_OK": item.get("Summencheck_OK", True),
                    "Summendifferenz_EUR": item.get("Summendifferenz_EUR", 0.0),
                }
            )
        return rows
    except Exception as e:
        error_msg = f"Fehler beim Parsen von {os.path.basename(xml_path)}: {e}"
        logger.error(error_msg)
        logger.debug(traceback.format_exc())
        fehler_log.append(error_msg)
        return []


def run_conversion(
    paths: List[str],
    output_dir: Optional[str] = None,
    nutzerdaten_dir: Optional[str] = None,
    db=None,
    client_name: Optional[str] = None,
    config: Optional[dict] = None,
    cancel_event: Optional[threading.Event] = None,
    progress_callback: Optional[Callable[[int], None]] = None,
    **_ignored,
) -> List[str]:
    """Konvertiert XML/P7M/ZIP-Rechnungen nach Excel inkl. MwSt-Kontrolle & Fälligkeiten."""
    if not paths:
        logger.info("Keine Dateien oder Ordner übergeben.")
        return []

    alle_positionen: List[dict] = []
    ausgabe_ordner = output_dir
    for pfad in paths:
        if not ausgabe_ordner:
            ausgabe_ordner = os.path.dirname(pfad) if os.path.isfile(pfad) else pfad

    resolved_client = (
        client_name
        or (os.path.basename(os.path.dirname(nutzerdaten_dir)) if nutzerdaten_dir else "Unbekannt")
    )
    targa_dict = db.get_all_vehicles() if db is not None else {}
    client_vat_id = ""
    if db is not None and resolved_client and resolved_client != "Unbekannt":
        c_data = db.get_client(resolved_client)
        if c_data:
            client_vat_id = (c_data.get("Partita_IVA") or c_data.get("Codice_Fiscale") or "").strip()

    shorten_description = bool((config or {}).get("shorten_desc", False))
    neue_targas_set: set = set()
    fehler_log: list = []
    temp_dirs: List[str] = []

    try:
        xml_files, temp_dirs = collect_invoice_files(paths)
        total = len(xml_files)
        for i, xml_file in enumerate(xml_files):
            if cancel_event and cancel_event.is_set():
                break
            alle_positionen.extend(
                parse_xml_to_list(xml_file, targa_dict, neue_targas_set, fehler_log, shorten_description, client_vat_id)
            )
            pct = int(((i + 1) / total) * 100) if total > 0 else 100
            if progress_callback:
                progress_callback(pct)
            else:
                logger.info("[PROGRESS:%d]", pct)

        if not alle_positionen:
            logger.info("Es wurden keine gültigen Rechnungspositionen gefunden.")
            return []

        infer_aktiv_passiv(alle_positionen)

        sammlung_ordner = ausgabe_ordner or os.path.join(get_project_root(), "Excel_Sammlung")
        os.makedirs(sammlung_ordner, exist_ok=True)
        excel_path = os.path.join(sammlung_ordner, "Gesammelte_XML_Daten.xlsx")
        counter = 1
        while os.path.exists(excel_path):
            excel_path = os.path.join(sammlung_ordner, f"Gesammelte_XML_Daten_{counter}.xlsx")
            counter += 1

        write_invoices_excel(alle_positionen, excel_path, include_account_summary=False)
        logger.info("Erfolgreich gespeichert unter: %s", excel_path)

        if db is not None and neue_targas_set:
            db.upsert_vehicles({kz: "UNBEKANNT" for kz in neue_targas_set})

        if fehler_log:
            log_pfad = os.path.join(sammlung_ordner, "Fehlgeschlagen.txt")
            with open(log_pfad, "w", encoding="utf-8") as f:
                f.write("Folgende Hinweise/Warnungen traten beim Verarbeiten auf:\n\n")
                for err in fehler_log:
                    f.write(f"- {err}\n")

        return [excel_path]
    finally:
        for td in temp_dirs:
            shutil.rmtree(td, ignore_errors=True)
