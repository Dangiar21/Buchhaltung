import os
from typing import Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Font
import pandas as pd

from src.core.text_utils import strip_konto_display_name


def normalize_id(val) -> str:
    """Robuste ID-Normalisierung (NaN, .0-Suffixe, Groß-/Kleinschreibung, führende Nullen)."""
    if pd.isna(val):
        return ""
    s = str(val).strip().lower()
    if s in ("nan", ""):
        return ""
    if s.endswith(".0"):
        s = s[:-2]
    stripped = s.lstrip("0")
    return "0" if not stripped else stripped


def ensure_rule_file(file_path: str) -> None:
    """Erstellt oder migriert eine Excel-Regeldatei auf den Reiter 'Regeln' (inkl. optionaler Natura-Spalte)."""
    modified = False

    if os.path.exists(file_path):
        wb = openpyxl.load_workbook(file_path)
    else:
        wb = openpyxl.Workbook()
        if "Sheet" in wb.sheetnames:
            del wb["Sheet"]
        modified = True

    if "Regeln" not in wb.sheetnames:
        ws_regeln = wb.create_sheet("Regeln")
        ws_regeln.append(["Lieferant (Name oder MwSt-Nr)", "Stichwort in Beschreibung", "Konto", "Natura (optional)"])
        for cell in ws_regeln[1]:
            cell.font = Font(bold=True)
        ws_regeln.column_dimensions["A"].width = 35
        ws_regeln.column_dimensions["B"].width = 35
        ws_regeln.column_dimensions["C"].width = 18
        ws_regeln.column_dimensions["D"].width = 18
        modified = True

        if "Lieferanten-Regeln" in wb.sheetnames:
            for row in wb["Lieferanten-Regeln"].iter_rows(min_row=2, values_only=True):
                if row and len(row) >= 2:
                    lief = str(row[0]).strip() if row[0] is not None else ""
                    konto = str(row[1]).strip() if row[1] is not None else ""
                    if lief and lief.lower() != "nan" and konto and konto.lower() != "nan":
                        ws_regeln.append([lief, "", konto, ""])
                        modified = True

        if "Stichwort-Regeln" in wb.sheetnames:
            for row in wb["Stichwort-Regeln"].iter_rows(min_row=2, values_only=True):
                if row and len(row) >= 2:
                    stich = str(row[0]).strip() if row[0] is not None else ""
                    konto = str(row[1]).strip() if row[1] is not None else ""
                    if stich and stich.lower() != "nan" and konto and konto.lower() != "nan":
                        ws_regeln.append(["", stich, konto, ""])
                        modified = True
    else:
        ws_regeln = wb["Regeln"]
        if ws_regeln.max_row == 0 or ws_regeln.cell(1, 1).value is None:
            ws_regeln.append(["Lieferant (Name oder MwSt-Nr)", "Stichwort in Beschreibung", "Konto", "Natura (optional)"])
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
    """Parst Regeln aus Excel (Reiter 'Regeln' oder Legacy-2-Reiter-Format), inkl. optionaler Spalte 'Natura'."""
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

                for col in df.columns:
                    c_lower = str(col).lower()
                    if "lieferant" in c_lower or "mwst" in c_lower:
                        lief_col = col
                    elif "stichwort" in c_lower or "wort" in c_lower or "beschreib" in c_lower:
                        stich_col = col
                    elif "natura" in c_lower:
                        natura_col = col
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
                                {"lieferant": lief, "suchbegriff": "", "natura_code": "", "konto": k, "konto_code": k, "typ": "lieferant"}
                            )
                if "Stichwort-Regeln" in xl.sheet_names:
                    df_s = pd.read_excel(xl, sheet_name="Stichwort-Regeln")
                    for _, row in df_s.iterrows():
                        stich = str(row.iloc[0]).strip().lower() if len(row) > 0 and pd.notna(row.iloc[0]) else ""
                        k = strip_konto_display_name(str(row.iloc[1]).strip()) if len(row) > 1 and pd.notna(row.iloc[1]) else ""
                        if stich and stich not in ("nan", "") and k:
                            rules_list.append(
                                {"lieferant": "", "suchbegriff": stich, "natura_code": "", "konto": k, "konto_code": k, "typ": "stichwort"}
                            )
    except Exception as e:
        print(f"Fehler beim Parsen der Regeln aus {file_path}: {e}")

    return rules_list


def import_excel_rules_to_db(db, file_path: str, client_name: Optional[str] = None) -> int:
    """Importiert Regeln aus einer Excel-Datei explizit in die SQLite-Datenbank."""
    parsed = parse_excel_rules(file_path)
    return db.replace_rules(client_name, parsed)


def export_rules_to_excel(db, file_path: str, client_name: Optional[str] = None) -> int:
    """Exportiert Regeln aus der SQLite-Datenbank als Excel-Datei."""
    rules = db.list_rules(client_name)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Regeln"
    ws.append(["Lieferant (Name oder MwSt-Nr)", "Stichwort in Beschreibung", "Konto", "Natura (optional)"])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for r in rules:
        ws.append([r.get("lieferant", ""), r.get("suchbegriff", ""), r.get("konto_code", ""), r.get("natura_code", "")])
    ws.column_dimensions["A"].width = 35
    ws.column_dimensions["B"].width = 35
    ws.column_dimensions["C"].width = 18
    ws.column_dimensions["D"].width = 18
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


def _match_supplier(rule_lief: str, supplier_name: str, raw_supplier_vat: str, norm_supplier_vat: str) -> bool:
    if not rule_lief:
        return False
    norm_rule = normalize_id(rule_lief)
    return (
        (rule_lief in supplier_name)
        or (bool(raw_supplier_vat) and rule_lief in raw_supplier_vat)
        or (bool(norm_rule) and norm_rule == norm_supplier_vat)
    )


def _match_keyword(rule_stich: str, desc: str, desc_norm: str) -> bool:
    if not rule_stich:
        return False
    return (rule_stich in desc) or (rule_stich in desc_norm)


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
) -> Tuple[str, bool]:
    """Weist das Konto anhand der erweiterten Prioritätskette zu:
      1. Kunde – Kombination (Lieferant UND Stichwort [+ optional Natura])
      2. Kunde – Natura (optional mit Lieferant/Stichwort)
      3. Kunde – Nur Lieferant
      4. Kunde – Nur Stichwort
      5. Global – Kombination (Lieferant UND Stichwort [+ optional Natura])
      6. Global – Natura (optional mit Lieferant/Stichwort)
      7. Global – Nur Stichwort
      8. Global – Nur Lieferant
    Gibt (konto_code, is_pending) zurück.
    """
    desc_l = str(desc or "").lower()
    desc_norm_l = str(desc_norm or "").lower()
    supplier_l = str(supplier_name or "").lower()
    norm_supplier_vat = normalize_id(supplier_vat)
    raw_supplier_vat = str(supplier_vat or "").strip().lower()
    item_natura = str(natura or "").strip().upper()

    def _eval(item_list: list, mode: str) -> Optional[str]:
        for r in item_list:
            if not isinstance(r, dict):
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
