import csv
import os
import re
import threading
from typing import Any, Callable, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Font


def clean_number(val: Any):
    """Konvertiert typische DE/EN-Zahlenstrings zuverlässig in echte int/float-Werte."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return val

    val_str = str(val).strip()
    if not val_str:
        return ""

    # Keine Konvertierung für offensichtliche Texte, IDs mit führenden Nullen oder IBANs/Daten
    if re.fullmatch(r"0\d+", val_str):
        return val_str
    if re.fullmatch(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", val_str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", val_str):
        return val_str

    cleaned = re.sub(r"[€$\s]", "", val_str)
    if not re.fullmatch(r"-?[\d.,]+", cleaned):
        return val_str
    if not any(c.isdigit() for c in cleaned):
        return val_str

    if re.fullmatch(r"-?\d+", cleaned):
        try:
            return int(cleaned)
        except ValueError:
            return val_str

    num_dots = cleaned.count(".")
    num_commas = cleaned.count(",")

    if num_dots > 0 and num_commas > 0:
        if cleaned.rfind(".") > cleaned.rfind(","):
            cleaned = cleaned.replace(",", "")
        else:
            cleaned = cleaned.replace(".", "").replace(",", ".")
    elif num_dots > 0:
        if num_dots == 1:
            parts = cleaned.split(".")
            if len(parts[1]) == 3 and len(parts[0].lstrip("-")) >= 1:
                cleaned = cleaned.replace(".", "")
        else:
            cleaned = cleaned.replace(".", "")
    elif num_commas > 0:
        if num_commas == 1:
            parts = cleaned.split(",")
            if len(parts[1]) == 3 and len(parts[0].lstrip("-")) >= 1:
                cleaned = cleaned.replace(",", "")
            else:
                cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")

    try:
        return float(cleaned) if "." in cleaned else int(cleaned)
    except ValueError:
        return val_str


def _read_csv_rows(csv_path: str) -> Tuple[List[List[str]], str]:
    raw_text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            with open(csv_path, "r", encoding=enc, newline="") as f:
                raw_text = f.read()
            break
        except UnicodeDecodeError:
            continue
    if raw_text is None:
        with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
            raw_text = f.read()

    sample = raw_text[:10000]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=";,\t|").delimiter
    except csv.Error:
        delimiter = ";" if sample.count(";") >= sample.count(",") else ","

    reader = csv.reader(raw_text.splitlines(), delimiter=delimiter)
    return list(reader), delimiter


def process_csv(csv_path: str, output_dir: Optional[str] = None) -> Tuple[bool, str]:
    """Konvertiert eine CSV-Datei in eine saubere Excel-Datei mit echten numerischen Zelltypen."""
    try:
        rows, _ = _read_csv_rows(csv_path)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Daten"

        col_max_len: dict[int, int] = {}
        for r_idx, row in enumerate(rows, start=1):
            for c_idx, raw_val in enumerate(row, start=1):
                value = raw_val.strip() if r_idx == 1 else clean_number(raw_val)
                cell = ws.cell(row=r_idx, column=c_idx, value=value)
                if r_idx == 1:
                    cell.font = Font(bold=True)
                elif isinstance(value, float):
                    cell.number_format = "#,##0.00"
                val_len = len(str(value)) if value is not None else 0
                if r_idx <= 50:
                    col_max_len[c_idx] = max(col_max_len.get(c_idx, 0), val_len)

        for c_idx, max_len in col_max_len.items():
            letter = openpyxl.utils.get_column_letter(c_idx)
            ws.column_dimensions[letter].width = min(max(max_len + 4, 10), 60)

        base_name = os.path.splitext(os.path.basename(csv_path))[0] + "_cleaned.xlsx"
        target_dir = output_dir or os.path.dirname(os.path.abspath(csv_path))
        os.makedirs(target_dir, exist_ok=True)
        output_path = os.path.join(target_dir, base_name)
        wb.save(output_path)
        return True, output_path
    except Exception as e:
        return False, str(e)


def run_conversion(
    input_paths: List[str],
    output_dir: Optional[str] = None,
    nutzerdaten_dir: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
    progress_callback: Optional[Callable[[int], None]] = None,
    **_ignored,
) -> List[str]:
    if not input_paths:
        print("Keine Dateien ausgewählt.")
        return []

    csv_files: List[str] = []
    for path in input_paths:
        if os.path.isdir(path):
            for root, _, files in os.walk(path):
                for file in files:
                    if file.lower().endswith(".csv"):
                        csv_files.append(os.path.join(root, file))
        elif os.path.isfile(path) and path.lower().endswith(".csv"):
            csv_files.append(path)

    if not csv_files:
        print("Keine CSV-Dateien gefunden.")
        return []

    total = len(csv_files)
    print(f"Starte Konvertierung von {total} CSV-Dateien...")
    generated: List[str] = []

    for i, csv_file in enumerate(csv_files):
        if cancel_event and cancel_event.is_set():
            break
        print(f"-> Verarbeite: {os.path.basename(csv_file)}")
        success, result = process_csv(csv_file, output_dir=output_dir)
        if success:
            print(f"   Erfolgreich erstellt: {os.path.basename(result)}")
            generated.append(result)
        else:
            print(f"   Fehler: {result}")

        pct = int(((i + 1) / total) * 100)
        if progress_callback:
            progress_callback(pct)
        else:
            print(f"[PROGRESS:{pct}]")

    print(f"\nFertig! {len(generated)} von {total} Dateien konvertiert.")
    return generated
