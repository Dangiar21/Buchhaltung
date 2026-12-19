import csv
import datetime
import logging
import os
from typing import List, Optional, Tuple

from src.core.text_utils import safe_float, strip_konto_display_name

logger = logging.getLogger(__name__)

BPOINT_HEADERS = [
    "Tipo_Registro",
    "Causale",
    "Data_Doc",
    "Num_Doc",
    "Partita_IVA_CliFor",
    "Ragione_Sociale",
    "Mastro",
    "Sottoconto",
    "Cod_IVA",
    "Aliquota_IVA",
    "Natura_SDI",
    "Esigibilita_IVA",
    "Imponibile",
    "Imposta",
    "Descrizione",
    "Scadenza",
    "Modalita_Pag",
    "Ritenuta",
    "Stato_Controllo",
]


def split_mastro_sottoconto(konto_code: str) -> Tuple[str, str]:
    """Trennt ein B.Point-Konto wie '104 / 810001' in ('104', '810001')."""
    clean = strip_konto_display_name(konto_code)
    if not clean or clean == "???":
        return "", ""
    if "/" in clean:
        left, right = clean.split("/", 1)
        return left.strip(), right.strip()
    return "", clean.strip()


def _format_date_it(date_str: str) -> str:
    s = str(date_str or "").strip()
    if not s:
        return ""
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.datetime.strptime(s[:10], fmt).strftime("%d/%m/%Y")
        except ValueError:
            continue
    return s


def _format_decimal_it(val: float) -> str:
    return f"{float(val):.2f}".replace(".", ",")


def _clean_csv_text(val: str) -> str:
    s = str(val or "").replace(";", ",").replace("\r", " ").replace("\n", " ").strip()
    return s


def _causale_for_doc(tipo_doc: str, typ_label: str) -> str:
    td = str(tipo_doc or "").strip().upper()
    if td in ("TD04", "TD08") or "Gutschrift" in str(typ_label or ""):
        return "NC"
    if td == "TD05" or "Belastung" in str(typ_label or ""):
        return "ND"
    return "FT"


def export_bpoint_csv(
    positions: List[dict],
    output_path: str,
    db=None,
    only_confirmed: bool = False,
) -> Optional[str]:
    """Exportiert Rechnungspositionen als B.Point-kompatible CSV-Datei (cp1252, ';', DD/MM/YYYY, Dezimalkomma)."""
    if not positions:
        return None

    rows_out = []
    for pos in positions:
        is_ai = bool(pos.get("_is_ai", False))
        if only_confirmed and is_ai:
            continue

        aktiv_passiv = str(pos.get("Aktiv/Passiv", "Passiva") or "Passiva")
        is_er = aktiv_passiv == "Passiva"
        tipo_registro = "ACQ" if is_er else "VEN"
        causale = _causale_for_doc(pos.get("TipoDocumento", ""), pos.get("Typ", ""))

        partner_name = pos.get("Lieferant", "") if is_er else pos.get("Kunde", "")
        partner_vat = pos.get("Liefer ID", "") if is_er else pos.get("Kunden ID", "")

        konto_code = strip_konto_display_name(pos.get("Unterkonto", ""))
        mastro, sottoconto = split_mastro_sottoconto(konto_code)

        mwst_frac = safe_float(pos.get("MwSt (%)", 0.0), 0.0)
        mwst_pct = mwst_frac * 100.0 if 0.0 < mwst_frac <= 1.0 else mwst_frac
        natura = str(pos.get("Natura", "") or "").strip().upper()

        if db is not None and hasattr(db, "resolve_bpoint_iva_code"):
            cod_iva = db.resolve_bpoint_iva_code(mwst_frac, natura)
        else:
            cod_iva = natura if natura else f"{int(round(mwst_pct)):02d}"

        gesamt_col = next((k for k in pos.keys() if str(k).startswith("Gesamtpreis")), None)
        imponibile = safe_float(pos.get(gesamt_col, 0.0), 0.0) if gesamt_col else 0.0
        imposta = round(imponibile * (mwst_pct / 100.0), 2)
        ritenuta = safe_float(pos.get("Ritenuta_EUR", 0.0), 0.0)

        if pos.get("Summencheck_OK", True) is False:
            stato = "SQUADRATURA"
        elif not sottoconto:
            stato = "CONTO_MANCANTE"
        elif pos.get("Dublette") == "JA":
            stato = "DUPLICATO"
        elif is_ai:
            stato = "DA_CONFERMARE_AI"
        else:
            stato = "OK"

        rows_out.append(
            [
                tipo_registro,
                causale,
                _format_date_it(pos.get("Datum", "")),
                _clean_csv_text(pos.get("Rechnungsnummer", "")),
                _clean_csv_text(partner_vat),
                _clean_csv_text(partner_name),
                mastro,
                sottoconto,
                cod_iva,
                _format_decimal_it(mwst_pct),
                natura,
                _clean_csv_text(pos.get("Esigibilita_IVA", "")),
                _format_decimal_it(imponibile),
                _format_decimal_it(imposta),
                _clean_csv_text(pos.get("Beschreibung", "")),
                _format_date_it(pos.get("Faelligkeit", "")),
                _clean_csv_text(pos.get("Zahlungsart", "")),
                _format_decimal_it(ritenuta) if ritenuta else "",
                stato,
            ]
        )

    if not rows_out:
        return None

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="cp1252", errors="replace", newline="") as f:
        writer = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(BPOINT_HEADERS)
        writer.writerows(rows_out)

    logger.info("B.Point-Export erstellt (%d Zeilen): %s", len(rows_out), output_path)
    return output_path
