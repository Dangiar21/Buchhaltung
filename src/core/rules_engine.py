import os
import re
from typing import Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Font
import pandas as pd

from src.core.text_utils import normalize_vat, strip_konto_display_name

# Kuratiertes Starter-Regelset für den Standard-Kontenplan (ER/AR Codice Civile 2424)
STARTER_RULES: List[dict] = [
    {"lieferant": "alperia*", "suchbegriff": "*strom*|energia elettrica|luce", "natura_code": "", "richtung": "ER", "fahrzeugtyp": "", "konto_code": "104 / 810001"},
    {"lieferant": "alperia*", "suchbegriff": "gas|erdgas|metano|teleriscald*", "natura_code": "", "richtung": "ER", "fahrzeugtyp": "", "konto_code": "104 / 810002"},
    {"lieferant": "telekom|tim|vodafone|windtre|fastweb", "suchbegriff": "", "natura_code": "", "richtung": "ER", "fahrzeugtyp": "", "konto_code": "104 / 811001"},
    {"lieferant": "telepass|autostrad*|brennerautobahn|a22", "suchbegriff": "", "natura_code": "", "richtung": "ER", "fahrzeugtyp": "", "konto_code": "104 / 813004"},
    {"lieferant": "", "suchbegriff": "pedaggio|pedaggi|maut|parkgebühr*", "natura_code": "", "richtung": "ER", "fahrzeugtyp": "", "konto_code": "104 / 813004"},
    {"lieferant": "", "suchbegriff": "diesel|gasolio|benzin|carburante", "natura_code": "", "richtung": "ER", "fahrzeugtyp": "PKW", "konto_code": "104 / 813001"},
    {"lieferant": "", "suchbegriff": "diesel|gasolio|adblue", "natura_code": "", "richtung": "ER", "fahrzeugtyp": "LKW", "konto_code": "104 / 813002"},
    {"lieferant": "", "suchbegriff": "toner|kopierpapier|druckerpapier|cancelleria", "natura_code": "", "richtung": "ER", "fahrzeugtyp": "", "konto_code": "104 / 818001"},
    {"lieferant": "", "suchbegriff": "kontoführung*|commissioni bancarie|pos-gebühr*", "natura_code": "", "richtung": "ER", "fahrzeugtyp": "", "konto_code": "104 / 817001"},
    {"lieferant": "", "suchbegriff": "marca da bollo|bollo virtuale|stempelmarke*", "natura_code": "", "richtung": "ER", "fahrzeugtyp": "", "konto_code": "104 / 824001"},
    {"lieferant": "", "suchbegriff": "marca da bollo|bollo virtuale|stempelmarke*", "natura_code": "", "richtung": "AR", "fahrzeugtyp": "", "konto_code": "200 / 404001"},
    {"lieferant": "", "suchbegriff": "", "natura_code": "N3.1", "richtung": "AR", "fahrzeugtyp": "", "konto_code": "200 / 401003"},
    {"lieferant": "", "suchbegriff": "", "natura_code": "N3.2", "richtung": "AR", "fahrzeugtyp": "", "konto_code": "200 / 401002"},
]


def normalize_id(val) -> str:
    """Robuste ID-/USt-IdNr.-Normalisierung (entfernt IT-Präfix, Leerzeichen, .0-Suffix & führende Nullen)."""
    if pd.isna(val):
        return ""
    s = str(val).strip()
    if s.lower() in ("nan", ""):
        return ""
    if s.endswith(".0"):
        s = s[:-2]
    # Länderpräfix IT (und Whitespace) via normalize_vat bereinigen
    s = normalize_vat(s).lower()
    if s.isdigit():
        stripped = s.lstrip("0")
        return "0" if not stripped else stripped
    return s


def normalize_richtung(richtung: str) -> str:
    r = str(richtung or "BEIDE").strip().upper()
    if r in ("ER", "EINGANG", "PASSIVA"):
        return "ER"
    if r in ("AR", "AUSGANG", "ATTIVA"):
        return "AR"
    return "BEIDE"


def format_rule_priority_label(is_client: bool, rule: dict) -> str:
    """Erzeugt eine verständliche Klartext-Bezeichnung für die Regel-Ebene."""
    scope = "Kunde" if is_client else "Global"
    has_lief = bool(str(rule.get("lieferant", "") or "").strip())
    has_stich = bool(str(rule.get("suchbegriff", "") or "").strip())
    has_nat = bool(str(rule.get("natura_code", "") or "").strip())
    if has_lief and has_stich:
        kind = "Kombi"
    elif has_nat:
        kind = "Natura"
    elif has_lief:
        kind = "Lieferant"
    else:
        kind = "Stichwort"
    extras = []
    if str(rule.get("fahrzeugtyp", "") or "").strip():
        extras.append(str(rule["fahrzeugtyp"]).strip().upper())
    richt = normalize_richtung(rule.get("richtung", "BEIDE"))
    if richt != "BEIDE":
        extras.append(richt)
    suffix = f" ({', '.join(extras)})" if extras else ""
    return f"{scope} · {kind}{suffix}"


def ensure_rule_file(file_path: str) -> None:
    """Erstellt oder migriert eine Excel-Regeldatei auf den Reiter 'Regeln' (inkl. Natura/Richtung/Fahrzeugtyp)."""
    modified = False

    if os.path.exists(file_path):
        wb = openpyxl.load_workbook(file_path)
    else:
        wb = openpyxl.Workbook()
        if "Sheet" in wb.sheetnames:
            del wb["Sheet"]
        modified = True

    headers = [
        "Lieferant (Name oder MwSt-Nr)",
        "Stichwort in Beschreibung",
        "Konto",
        "Natura (optional)",
        "Richtung (ER/AR/BEIDE)",
        "Fahrzeugtyp (optional)",
    ]

    if "Regeln" not in wb.sheetnames:
        ws_regeln = wb.create_sheet("Regeln")
        ws_regeln.append(headers)
        for cell in ws_regeln[1]:
            cell.font = Font(bold=True)
        ws_regeln.column_dimensions["A"].width = 35
        ws_regeln.column_dimensions["B"].width = 35
        ws_regeln.column_dimensions["C"].width = 18
        ws_regeln.column_dimensions["D"].width = 18
        ws_regeln.column_dimensions["E"].width = 20
        ws_regeln.column_dimensions["F"].width = 20
        modified = True

        if "Lieferanten-Regeln" in wb.sheetnames:
            for row in wb["Lieferanten-Regeln"].iter_rows(min_row=2, values_only=True):
                if row and len(row) >= 2:
                    lief = str(row[0]).strip() if row[0] is not None else ""
                    konto = str(row[1]).strip() if row[1] is not None else ""
                    if lief and lief.lower() != "nan" and konto and konto.lower() != "nan":
                        ws_regeln.append([lief, "", konto, "", "BEIDE", ""])
                        modified = True

        if "Stichwort-Regeln" in wb.sheetnames:
            for row in wb["Stichwort-Regeln"].iter_rows(min_row=2, values_only=True):
                if row and len(row) >= 2:
                    stich = str(row[0]).strip() if row[0] is not None else ""
                    konto = str(row[1]).strip() if row[1] is not None else ""
                    if stich and stich.lower() != "nan" and konto and konto.lower() != "nan":
                        ws_regeln.append(["", stich, konto, "", "BEIDE", ""])
                        modified = True
    else:
        ws_regeln = wb["Regeln"]
        if ws_regeln.max_row == 0 or ws_regeln.cell(1, 1).value is None:
            ws_regeln.append(headers)
            for cell in ws_regeln[1]:
                cell.font = Font(bold=True)
            modified = True

    obsolete_sheets = ["Lieferanten-Regeln", "Stichwort-Regeln", "Kontenplan", "Sheet1", "KI-Zuweisungen", "Sheet"]
    for old_sheet in obsolete_sheets:
        if old_sheet in wb.sheetnames and len(wb.sheetnames) > 1:
            del wb[old_sheet]
            modified = True

    if modified:
        parent = os.path.dirname(os.path.abspath(file_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        try:
            wb.save(file_path)
        except (PermissionError, OSError) as e:
            print(f"Warnung: Konnte {file_path} nicht aktualisieren (evtl. in Excel geöffnet): {e}")


def parse_excel_rules(file_path: str) -> List[dict]:
    """Parst Regeln aus Excel (inkl. optionaler Spalten Natura, Richtung und Fahrzeugtyp)."""
    rules_list: List[dict] = []
    if not file_path or not os.path.exists(file_path):
        return rules_list

    try:
        with pd.ExcelFile(file_path) as xl:
            sheet_to_use = None
            for name in ("Regeln", "Kontenregeln"):
                if name in xl.sheet_names:
                    sheet_to_use = name
                    break

            if sheet_to_use:
                df = pd.read_excel(xl, sheet_name=sheet_to_use)
                lief_col = None
                stich_col = None
                konto_col = None
                natura_col = None
                richtung_col = None
                fzg_col = None

                for col in df.columns:
                    c_lower = str(col).lower()
                    if "lieferant" in c_lower or "mwst" in c_lower:
                        lief_col = col
                    elif "stichwort" in c_lower or "wort" in c_lower or "beschreib" in c_lower:
                        stich_col = col
                    elif "natura" in c_lower:
                        natura_col = col
                    elif "richtung" in c_lower or "er/ar" in c_lower:
                        richtung_col = col
                    elif "fahrzeug" in c_lower or "targa" in c_lower:
                        fzg_col = col
                    elif "konto" in c_lower:
                        konto_col = col

                for _, row in df.iterrows():
                    lief = str(row[lief_col]).strip() if lief_col and pd.notna(row[lief_col]) else ""
                    if not lief_col and len(row) > 0 and pd.notna(row.iloc[0]):
                        lief = str(row.iloc[0]).strip()
                    if lief.lower() in ("nan", "none", ""):
                        lief = ""

                    stich = str(row[stich_col]).strip() if stich_col and pd.notna(row[stich_col]) else ""
                    if not stich_col and len(row) > 1 and pd.notna(row.iloc[1]):
                        stich = str(row.iloc[1]).strip()
                    if stich.lower() in ("nan", "none", ""):
                        stich = ""

                    konto_raw = str(row[konto_col]).strip() if konto_col and pd.notna(row[konto_col]) else ""
                    if not konto_col and len(row) > 2 and pd.notna(row.iloc[2]):
                        konto_raw = str(row.iloc[2]).strip()
                    konto = strip_konto_display_name(konto_raw)

                    natura = str(row[natura_col]).strip().upper() if natura_col and pd.notna(row[natura_col]) else ""
                    if natura.lower() in ("nan", "none"):
                        natura = ""

                    richtung_raw = str(row[richtung_col]).strip() if richtung_col and pd.notna(row[richtung_col]) else "BEIDE"
                    richtung = normalize_richtung(richtung_raw)

                    fzg = str(row[fzg_col]).strip().upper() if fzg_col and pd.notna(row[fzg_col]) else ""
                    if fzg.lower() in ("nan", "none"):
                        fzg = ""

                    if not konto or (not lief and not stich and not natura):
                        continue

                    if lief and stich:
                        r_type = "kombi"
                    elif natura:
                        r_type = "natura"
                    elif lief:
                        r_type = "lieferant"
                    else:
                        r_type = "stichwort"

                    rules_list.append(
                        {
                            "lieferant": lief.lower(),
                            "suchbegriff": stich.lower(),
                            "natura_code": natura,
                            "richtung": richtung,
                            "fahrzeugtyp": fzg,
                            "konto": konto,
                            "konto_code": konto,
                            "typ": r_type,
                        }
                    )
            else:
                if "Lieferanten-Regeln" in xl.sheet_names:
                    df_l = pd.read_excel(xl, sheet_name="Lieferanten-Regeln")
                    for _, row in df_l.iterrows():
                        lief = str(row.iloc[0]).strip().lower() if len(row) > 0 and pd.notna(row.iloc[0]) else ""
                        k = strip_konto_display_name(str(row.iloc[1]).strip()) if len(row) > 1 and pd.notna(row.iloc[1]) else ""
                        if lief and lief not in ("nan", "") and k:
                            rules_list.append(
                                {
                                    "lieferant": lief,
                                    "suchbegriff": "",
                                    "natura_code": "",
                                    "richtung": "BEIDE",
                                    "fahrzeugtyp": "",
                                    "konto": k,
                                    "konto_code": k,
                                    "typ": "lieferant",
                                }
                            )
                if "Stichwort-Regeln" in xl.sheet_names:
                    df_s = pd.read_excel(xl, sheet_name="Stichwort-Regeln")
                    for _, row in df_s.iterrows():
                        stich = str(row.iloc[0]).strip().lower() if len(row) > 0 and pd.notna(row.iloc[0]) else ""
                        k = strip_konto_display_name(str(row.iloc[1]).strip()) if len(row) > 1 and pd.notna(row.iloc[1]) else ""
                        if stich and stich not in ("nan", "") and k:
                            rules_list.append(
                                {
                                    "lieferant": "",
                                    "suchbegriff": stich,
                                    "natura_code": "",
                                    "richtung": "BEIDE",
                                    "fahrzeugtyp": "",
                                    "konto": k,
                                    "konto_code": k,
                                    "typ": "stichwort",
                                }
                            )
    except Exception as e:
        print(f"Fehler beim Parsen der Regeln aus {file_path}: {e}")

    return rules_list


def import_excel_rules_to_db(
    db,
    file_path: str,
    client_name: Optional[str] = None,
    mode: str = "append",
) -> Tuple[int, int]:
    """Importiert Regeln aus einer Excel-Datei in SQLite ('append' mit Dublettenschutz oder 'replace').

    Gibt (hinzugefügt, übersprungen) zurück.
    """
    parsed = parse_excel_rules(file_path)
    if mode == "replace":
        inserted = db.replace_rules(client_name, parsed)
        return inserted, max(0, len(parsed) - inserted)
    return db.append_rules(client_name, parsed)


def export_rules_to_excel(db, file_path: str, client_name: Optional[str] = None) -> int:
    """Exportiert Regeln aus der SQLite-Datenbank als Excel-Datei (inkl. Richtung & Fahrzeugtyp)."""
    rules = db.list_rules(client_name)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Regeln"
    ws.append(
        [
            "Lieferant (Name oder MwSt-Nr)",
            "Stichwort in Beschreibung",
            "Konto",
            "Natura (optional)",
            "Richtung (ER/AR/BEIDE)",
            "Fahrzeugtyp (optional)",
        ]
    )
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for r in rules:
        ws.append(
            [
                r.get("lieferant", ""),
                r.get("suchbegriff", ""),
                r.get("konto_code", ""),
                r.get("natura_code", ""),
                normalize_richtung(r.get("richtung", "BEIDE")),
                r.get("fahrzeugtyp", ""),
            ]
        )
    ws.column_dimensions["A"].width = 35
    ws.column_dimensions["B"].width = 35
    ws.column_dimensions["C"].width = 18
    ws.column_dimensions["D"].width = 18
    ws.column_dimensions["E"].width = 20
    ws.column_dimensions["F"].width = 20
    os.makedirs(os.path.dirname(os.path.abspath(file_path)), exist_ok=True)
    wb.save(file_path)
    return len(rules)


def import_targa_excel_to_db(db, file_path: str) -> int:
    """Importiert Kennzeichen/Fahrzeugtypen aus einer Excel-Datei in SQLite."""
    if not os.path.exists(file_path):
        return 0
    vehicles: Dict[str, str] = {}
    with pd.ExcelFile(file_path) as xl:
        sheet = "Fahrzeuge" if "Fahrzeuge" in xl.sheet_names else xl.sheet_names[0]
        df = pd.read_excel(xl, sheet_name=sheet)
    for _, row in df.iterrows():
        kz = str(row.get("Kennzeichen", "")).strip().upper().replace(" ", "")
        typ = str(row.get("Typ", "")).strip()
        if kz and kz != "NAN":
            vehicles[kz] = typ if typ and typ.upper() != "NAN" else "UNBEKANNT"
    return db.upsert_vehicles(vehicles)


def export_targa_db_to_excel(db, file_path: str) -> int:
    """Exportiert die Fahrzeugliste aus SQLite als Excel-Datei."""
    vehicles = db.get_all_vehicles()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Fahrzeuge"
    ws.append(["Kennzeichen", "Typ"])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for kz, typ in sorted(vehicles.items()):
        ws.append([kz, typ])
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 22
    os.makedirs(os.path.dirname(os.path.abspath(file_path)), exist_ok=True)
    wb.save(file_path)
    return len(vehicles)


def _match_pattern_token(pattern_token: str, text: str) -> bool:
    """Wortgrenzen-Matching mit optionalem '*'-Wildcard (z. B. 'wartung*' oder '*energie')."""
    tok = pattern_token.strip().lower()
    if not tok or not text:
        return False
    # '*' wird zu alphanumerischem Wildcard übersetzt
    escaped = re.escape(tok).replace(r"\*", r"[a-zäöüß0-9\-]*")
    regex = rf"(?<![a-zäöüß0-9]){escaped}(?![a-zäöüß0-9])"
    return re.search(regex, text) is not None


def _match_or_expression(rule_expr: str, text: str) -> bool:
    """Unterstützt ODER-Alternativen über '|' (z. B. 'diesel|gasolio')."""
    if not rule_expr or not text:
        return False
    parts = [p.strip() for p in rule_expr.split("|") if p.strip()]
    return any(_match_pattern_token(p, text) for p in parts)


def _match_supplier(rule_lief: str, supplier_name: str, raw_supplier_vat: str, norm_supplier_vat: str) -> bool:
    if not rule_lief:
        return False
    for alt in (p.strip() for p in rule_lief.split("|") if p.strip()):
        # 1. Exakter P.IVA-/ID-Match (inkl. IT-Präfix-Entfernung & führende Nullen!)
        norm_rule = normalize_id(alt)
        if norm_rule and norm_supplier_vat and norm_rule == norm_supplier_vat:
            return True
        if raw_supplier_vat and _match_pattern_token(alt, raw_supplier_vat):
            return True
        # 2. Wortgrenzen-/Wildcard-Match auf Lieferantenname ('eni' trifft nicht 'ingenieur'!)
        if supplier_name and _match_pattern_token(alt, supplier_name):
            return True
    return False


def _match_keyword(rule_stich: str, desc: str, desc_norm: str) -> bool:
    if not rule_stich:
        return False
    return _match_or_expression(rule_stich, desc) or _match_or_expression(rule_stich, desc_norm)


def _match_natura(rule_natura: str, item_natura: str) -> bool:
    if not rule_natura or not item_natura:
        return False
    rn = rule_natura.strip().upper()
    in_ = item_natura.strip().upper()
    # Exakter Match (z. B. 'N6.7') oder Präfix-Match für Hauptkategorie (z. B. Regel 'N6' trifft 'N6.7')
    return in_ == rn or in_.startswith(rn + ".")


def assign_account(
    desc_norm: str,
    desc: str,
    supplier_name: str,
    supplier_vat: str,
    kunden_id: str,
    rules: dict,
    natura: str = "",
    is_er: Optional[bool] = None,
    fahrzeugtyp: str = "",
) -> Tuple[str, bool]:
    """Weist das Konto anhand der erweiterten Prioritätskette zu (inkl. ER/AR & Fahrzeugtyp):
      1. Kunde – Kombination (Lieferant UND Stichwort [+ optional Natura])
      2. Kunde – Natura (optional mit Lieferant/Stichwort)
      3. Kunde – Nur Lieferant
      4. Kunde – Nur Stichwort
      5. Global – Kombination
      6. Global – Natura
      7. Global – Stichwort
      8. Global – Lieferant
    Innerhalb einer Ebene gewinnen spezifischere Regeln (Fahrzeugtyp / exaktes ER oder AR) zuerst.
    """
    desc_l = str(desc or "").lower()
    desc_norm_l = str(desc_norm or "").lower()
    supplier_l = str(supplier_name or "").lower()
    norm_supplier_vat = normalize_id(supplier_vat)
    raw_supplier_vat = normalize_vat(str(supplier_vat or "")).lower()
    item_natura = str(natura or "").strip().upper()
    item_fzg = str(fahrzeugtyp or "").strip().upper()

    def _matches_context(r: dict) -> bool:
        r_richt = normalize_richtung(r.get("richtung", "BEIDE"))
        if is_er is True and r_richt == "AR":
            return False
        if is_er is False and r_richt == "ER":
            return False
        r_fzg = str(r.get("fahrzeugtyp", "") or "").strip().upper()
        if r_fzg and r_fzg != item_fzg:
            return False
        return True

    def _specificity_key(r: dict) -> int:
        score = 0
        if str(r.get("fahrzeugtyp", "") or "").strip():
            score += 2
        if normalize_richtung(r.get("richtung", "BEIDE")) != "BEIDE":
            score += 1
        return -score

    def _eval(item_list: list, mode: str) -> Optional[str]:
        candidates = sorted(
            (r for r in item_list if isinstance(r, dict)),
            key=_specificity_key,
        )
        for r in candidates:
            if not _matches_context(r):
                continue
            r_lief = str(r.get("lieferant", "") or "").lower()
            r_stich = str(r.get("suchbegriff", "") or "").lower()
            r_nat = str(r.get("natura_code", "") or "").upper()
            r_konto = strip_konto_display_name(r.get("konto_code", r.get("konto", "")))
            if not r_konto:
                continue

            if mode == "kombi":
                if (
                    _match_supplier(r_lief, supplier_l, raw_supplier_vat, norm_supplier_vat)
                    and _match_keyword(r_stich, desc_l, desc_norm_l)
                    and (not r_nat or _match_natura(r_nat, item_natura))
                ):
                    return r_konto
            elif mode == "natura":
                if not _match_natura(r_nat, item_natura):
                    continue
                if r_lief and not _match_supplier(r_lief, supplier_l, raw_supplier_vat, norm_supplier_vat):
                    continue
                if r_stich and not _match_keyword(r_stich, desc_l, desc_norm_l):
                    continue
                return r_konto
            elif mode == "lieferant":
                if _match_supplier(r_lief, supplier_l, raw_supplier_vat, norm_supplier_vat):
                    return r_konto
            elif mode == "stichwort":
                if _match_keyword(r_stich, desc_l, desc_norm_l):
                    return r_konto
        return None

    chain = (
        ("client_kombi", "kombi"),
        ("client_natura", "natura"),
        ("client_lieferant", "lieferant"),
        ("client_stichwort", "stichwort"),
        ("global_kombi", "kombi"),
        ("global_natura", "natura"),
        ("global_stichwort", "stichwort"),
        ("global_lieferant", "lieferant"),
    )
    for bucket, mode in chain:
        hit = _eval(rules.get(bucket, []), mode)
        if hit:
            return hit, False

    return "???", False
