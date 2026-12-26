"""B.Point 'Consegna Fatture' Exporter im 86-Spalten-Tracciato (1 Zeile pro Rechnung, max. 7 Artikel-Blöcke).

Unterstützt CSV (Semikolon ';', cp1252), Excel (.xlsx mit explizitem Textformat '@' für führende Nullen) oder beides.
Alle Codes (Causale, Sezionale, 4 Liv, CdC, Standard-Esigibilità) sind in den B.Point-Einstellungen konfigurierbar.
"""

import csv
import datetime
import logging
import os
import re
from typing import Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Font

from src.core.text_utils import safe_float, strip_konto_display_name

logger = logging.getLogger(__name__)

MAX_SLOTS = 7

# Exaktes 86-Spalten-Tracciato für B.Point 'Consegna Fatture'
BPOINT_HEADERS: List[str] = [
    "Id Paese",
    "Partita Iva",
    "Codice Fiscale",
    "Denominazione",
    "Cognome",
    "Nome",
    "Indirizzo",
    "Num. civico",
    "CAP",
    "Comune",
    "Provincia",
    "Causale",
    "Sezionale",
    "Tipo Doc.",
    "Data Doc.",
    "Numero Doc.",
    "Data doc. fattura origine",
    "Num. doc. fattura origine",
]
for _slot in range(1, MAX_SLOTS + 1):
    BPOINT_HEADERS.extend(
        [
            f"Descr. Articolo{_slot}",
            f"Imponibile{_slot}",
            f"Aliquota IVA{_slot}",
            f"Natura IVA{_slot}",
            f"Codice IVA{_slot}",
            f"Imposta{_slot}",
            f"Codice conto{_slot}",
            f"4 Liv{_slot}",
            f"Centro di Costo{_slot}",
        ]
    )
BPOINT_HEADERS.extend(
    [
        "Importo bollo",
        "Totale Imponibile",
        "Totale Imposta",
        "Totale Documento",
        "Esigibilita' IVA",
    ]
)

# Spalten-Indizes (1-basiert), die in Excel zwingend als Text ('@') gespeichert werden (Schutz führender Nullen!)
_TEXT_COL_INDICES: set[int] = {1, 2, 3, 8, 9, 11, 12, 13, 14, 15, 16, 17, 18, 86}
for _i in range(MAX_SLOTS):
    _base = 19 + _i * 9
    _TEXT_COL_INDICES.update({_base + 3, _base + 4, _base + 6, _base + 7, _base + 8})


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


def _trunc(val: object, max_len: int) -> str:
    s = str(val or "").replace(";", ",").replace("\r", " ").replace("\n", " ").strip()
    s = re.sub(r"\s{2,}", " ", s)
    return s[:max_len]


def _format_natura_2crt(natura: str) -> str:
    nat = str(natura or "").strip().upper()
    if not nat:
        return ""
    # Im 86-Spalten-Tracciato ist Natura IVA auf 2 Zeichen begrenzt (z. B. N3 statt N3.1, N6 statt N6.7)
    base = nat.split(".", 1)[0].strip()
    return base[:2]


def _extract_codice_conto_6num(konto_code: str) -> str:
    """Extrahiert das numerische Unterkonto (max. 6 Ziffern) für 'Codice conto'."""
    _, sottoconto = split_mastro_sottoconto(konto_code)
    if not sottoconto:
        return ""
    head = sottoconto.split("_", 1)[0].strip()
    digits = re.sub(r"\D", "", head)
    return digits[:6] if digits else _trunc(head, 6)


def _is_credit_note(tipo_doc: str, typ_label: str) -> bool:
    td = str(tipo_doc or "").strip().upper()
    return td in ("TD04", "TD08") or "Gutschrift" in str(typ_label or "")


def _is_bollo_pos(pos: dict) -> bool:
    desc = str(pos.get("Beschreibung", "") or "").lower()
    return "bollo" in desc or "stempel" in desc


def _resolve_causale(is_er: bool, tipo_doc: str, typ_label: str, cfg: dict) -> str:
    is_nc = _is_credit_note(tipo_doc, typ_label)
    if is_er:
        val = cfg.get("bpoint_causale_er_nc", "01201") if is_nc else cfg.get("bpoint_causale_er_ft", "01200")
    else:
        val = cfg.get("bpoint_causale_ar_nc", "01101") if is_nc else cfg.get("bpoint_causale_ar_ft", "01100")
    return _trunc(val, 5)


def _resolve_party_info(first_pos: dict, is_er: bool) -> dict:
    info = first_pos.get("_bpoint_cedente") if is_er else first_pos.get("_bpoint_cessionario")
    if isinstance(info, dict) and (info.get("piva") or info.get("denominazione") or info.get("cognome") or info.get("cf")):
        return info
    # Fallback für schlanke Test-Dicts ohne _bpoint_cedente/_bpoint_cessionario
    raw_vat = str(first_pos.get("Liefer ID", "") if is_er else first_pos.get("Kunden ID", "") or "").strip().upper()
    id_paese = "IT" if raw_vat else ""
    piva = raw_vat
    if len(raw_vat) > 2 and raw_vat[:2].isalpha():
        id_paese = raw_vat[:2]
        piva = raw_vat[2:]
    return {
        "id_paese": id_paese,
        "piva": piva,
        "cf": "",
        "denominazione": str(first_pos.get("Lieferant", "") if is_er else first_pos.get("Kunde", "") or "").strip(),
        "cognome": "",
        "nome": "",
        "indirizzo": "",
        "civico": "",
        "cap": "",
        "comune": "",
        "provincia": "",
    }


def build_bpoint_rows(
    positions: List[dict],
    db=None,
    only_confirmed: bool = False,
    config: Optional[dict] = None,
) -> List[List[str]]:
    """Gruppiert Rechnungspositionen zu fertigen 86-Spalten-Zeilen für B.Point 'Consegna Fatture'."""
    if not positions:
        return []

    cfg = config or {}
    skip_ai = bool(only_confirmed or cfg.get("bpoint_only_confirmed", False))
    aggregate = bool(cfg.get("bpoint_aggregate_lines", True))
    sezionale = _trunc(cfg.get("bpoint_sezionale", ""), 2)
    default_4liv = _trunc(cfg.get("bpoint_default_4liv", ""), 4)
    default_cdc = _trunc(cfg.get("bpoint_default_cdc", ""), 3)
    default_esig = _trunc(cfg.get("bpoint_default_esigibilita", "I") or "I", 1).upper()

    # Gruppiere alle Positionen je Rechnung
    grouped_invoices: Dict[Tuple[str, str, str, str, str], List[dict]] = {}
    for pos in positions:
        if skip_ai and bool(pos.get("_is_ai", False)):
            continue
        aktiv_passiv = str(pos.get("Aktiv/Passiv", "Passiva") or "Passiva")
        is_er = aktiv_passiv == "Passiva"
        partner_id = str(pos.get("Liefer ID", "") if is_er else pos.get("Kunden ID", "") or "").strip().upper()
        key = (
            "ER" if is_er else "AR",
            str(pos.get("Dateiname", "") or ""),
            partner_id,
            str(pos.get("Rechnungsnummer", "") or ""),
            str(pos.get("Datum", "") or ""),
        )
        grouped_invoices.setdefault(key, []).append(pos)

    rows_out: List[List[str]] = []

    for (_, _, _, inv_num, inv_date), inv_positions in grouped_invoices.items():
        first = inv_positions[0]
        is_er = str(first.get("Aktiv/Passiv", "Passiva") or "Passiva") == "Passiva"
        tipo_doc = _trunc(first.get("TipoDocumento", "TD01") or "TD01", 4).upper()
        typ_label = str(first.get("Typ", "") or "")
        causale = _resolve_causale(is_er, tipo_doc, typ_label, cfg)
        party = _resolve_party_info(first, is_er)

        # Bollo separat in Spalte 82 ('Importo bollo') sammeln
        bollo_sum = 0.0
        line_entries: List[dict] = []
        esig_value = ""

        for pos in inv_positions:
            gesamt_col = next((k for k in pos.keys() if str(k).startswith("Gesamtpreis")), None)
            imponibile = safe_float(pos.get(gesamt_col, 0.0), 0.0) if gesamt_col else 0.0
            if _is_bollo_pos(pos):
                bollo_sum += imponibile
                continue

            mwst_frac = safe_float(pos.get("MwSt (%)", 0.0), 0.0)
            mwst_pct = mwst_frac * 100.0 if 0.0 < abs(mwst_frac) <= 1.0 else mwst_frac
            natura_full = str(pos.get("Natura", "") or "").strip().upper()
            natura_2 = _format_natura_2crt(natura_full)

            if db is not None and hasattr(db, "resolve_bpoint_iva_code"):
                cod_iva = db.resolve_bpoint_iva_code(mwst_frac, natura_full)
            else:
                cod_iva = natura_2 if natura_2 else f"{int(round(mwst_pct)):02d}"

            if not esig_value:
                esig_value = _trunc(pos.get("Esigibilita_IVA", ""), 1).upper()

            cod_conto = _extract_codice_conto_6num(pos.get("Unterkonto", ""))
            cdc = _trunc(pos.get("CdC", "") or default_cdc, 3)
            imposta = round(imponibile * (mwst_pct / 100.0), 2)
            line_entries.append(
                {
                    "desc": _trunc(pos.get("Beschreibung", ""), 50),
                    "imponibile": imponibile,
                    "mwst_pct": mwst_pct,
                    "natura_2": natura_2,
                    "cod_iva": _trunc(cod_iva, 3),
                    "imposta": imposta,
                    "cod_conto": cod_conto,
                    "liv4": default_4liv,
                    "cdc": cdc,
                }
            )

        # Optional nach (Konto, MwSt %, Natura, Cod. IVA, CdC) aggregieren (passt meist in 1 Zeile à 7 Slots)
        if aggregate and len(line_entries) > 1:
            agg_map: Dict[Tuple[str, float, str, str, str], dict] = {}
            for le in line_entries:
                ak = (le["cod_conto"], round(le["mwst_pct"], 2), le["natura_2"], le["cod_iva"], le["cdc"])
                if ak not in agg_map:
                    agg_map[ak] = dict(le)
                else:
                    existing = agg_map[ak]
                    existing["imponibile"] += le["imponibile"]
                    existing["imposta"] += le["imposta"]
                    if le["desc"] and le["desc"] not in existing["desc"] and len(existing["desc"]) < 40:
                        existing["desc"] = _trunc(f"{existing['desc']} / {le['desc']}", 50)
            line_entries = list(agg_map.values())

        # Falls keine regulären Zeilen (z. B. reine Bollo-Rechnung), eine leere Zeile mit Bollo ausgeben
        chunks = (
            [line_entries[i : i + MAX_SLOTS] for i in range(0, len(line_entries), MAX_SLOTS)]
            if line_entries
            else [[]]
        )
        if len(chunks) > 1:
            logger.warning(
                "B.Point-Export: Rechnung '%s' hat %d Positionsgruppen (>%d) – auf %d Importzeilen aufgeteilt.",
                inv_num,
                len(line_entries),
                MAX_SLOTS,
                len(chunks),
            )

        final_esig = esig_value or default_esig
        ref_date = _format_date_it(first.get("Ref_Doc_Data", ""))
        ref_num = _trunc(first.get("Ref_Doc_Numero", ""), 7)

        for chunk_idx, chunk in enumerate(chunks):
            row: List[str] = [
                _trunc(party.get("id_paese", ""), 2).upper(),
                _trunc(party.get("piva", ""), 11),
                _trunc(party.get("cf", ""), 16).upper(),
                _trunc(party.get("denominazione", ""), 50),
                _trunc(party.get("cognome", ""), 30),
                _trunc(party.get("nome", ""), 20),
                _trunc(party.get("indirizzo", ""), 28),
                _trunc(party.get("civico", ""), 7),
                _trunc(party.get("cap", ""), 5),
                _trunc(party.get("comune", ""), 35),
                _trunc(party.get("provincia", ""), 2).upper(),
                causale,
                sezionale,
                tipo_doc,
                _format_date_it(inv_date),
                _trunc(inv_num, 15),
                ref_date,
                ref_num,
            ]

            tot_imp = 0.0
            tot_iva = 0.0
            for slot_idx in range(MAX_SLOTS):
                if slot_idx < len(chunk):
                    le = chunk[slot_idx]
                    imp_r = round(le["imponibile"], 2)
                    iva_r = round(le["imposta"], 2)
                    tot_imp += imp_r
                    tot_iva += iva_r
                    row.extend(
                        [
                            le["desc"],
                            _format_decimal_it(imp_r),
                            _format_decimal_it(le["mwst_pct"]),
                            le["natura_2"],
                            le["cod_iva"],
                            _format_decimal_it(iva_r),
                            le["cod_conto"],
                            le["liv4"],
                            le["cdc"],
                        ]
                    )
                else:
                    row.extend(["", "", "", "", "", "", "", "", ""])

            row_bollo = round(bollo_sum, 2) if chunk_idx == 0 else 0.0
            tot_doc = round(tot_imp + tot_iva + row_bollo, 2)
            row.extend(
                [
                    _format_decimal_it(row_bollo) if row_bollo else "",
                    _format_decimal_it(tot_imp),
                    _format_decimal_it(tot_iva),
                    _format_decimal_it(tot_doc),
                    final_esig,
                ]
            )
            rows_out.append(row)

    return rows_out


def export_bpoint_csv(
    positions: List[dict],
    output_path: str,
    db=None,
    only_confirmed: bool = False,
    config: Optional[dict] = None,
) -> Optional[str]:
    """Exportiert Rechnungen als B.Point 86-Spalten-CSV (cp1252, Semikolon ';', GG/MM/AAAA, Dezimalkomma)."""
    rows_out = build_bpoint_rows(positions, db=db, only_confirmed=only_confirmed, config=config)
    if not rows_out:
        return None
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="cp1252", errors="replace", newline="") as f:
        writer = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(BPOINT_HEADERS)
        writer.writerows(rows_out)
    logger.info("B.Point-CSV (86 Spalten, %d Zeilen): %s", len(rows_out), output_path)
    return output_path


def export_bpoint_excel(
    positions: List[dict],
    output_path: str,
    db=None,
    only_confirmed: bool = False,
    config: Optional[dict] = None,
) -> Optional[str]:
    """Exportiert Rechnungen als B.Point 86-Spalten-Excel (.xlsx) mit Textformat '@' für führende Nullen."""
    rows_out = build_bpoint_rows(positions, db=db, only_confirmed=only_confirmed, config=config)
    if not rows_out:
        return None

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Fatture"
    ws.append(BPOINT_HEADERS)
    for cell in ws[1]:
        cell.font = Font(bold=True)

    for r_idx, row in enumerate(rows_out, start=2):
        for c_idx, val in enumerate(row, start=1):
            cell = ws.cell(row=r_idx, column=c_idx, value=str(val))
            if c_idx in _TEXT_COL_INDICES:
                cell.number_format = "@"

    for c_idx, header in enumerate(BPOINT_HEADERS, start=1):
        letter = openpyxl.utils.get_column_letter(c_idx)
        ws.column_dimensions[letter].width = max(12, min(len(header) + 4, 30))

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    wb.save(output_path)
    logger.info("B.Point-Excel (86 Spalten, %d Zeilen): %s", len(rows_out), output_path)
    return output_path


def export_bpoint_files(
    positions: List[dict],
    base_path_without_ext: str,
    db=None,
    config: Optional[dict] = None,
) -> List[str]:
    """Erstellt je nach Einstellung 'csv', 'xlsx' oder 'both' die B.Point-Exportdateien."""
    cfg = config or {}
    fmt = str(cfg.get("bpoint_export_format", "csv") or "csv").strip().lower()
    created: List[str] = []
    if fmt in ("csv", "both"):
        p = export_bpoint_csv(positions, f"{base_path_without_ext}.csv", db=db, config=cfg)
        if p:
            created.append(p)
    if fmt in ("xlsx", "both"):
        p = export_bpoint_excel(positions, f"{base_path_without_ext}.xlsx", db=db, config=cfg)
        if p:
            created.append(p)
    return created
