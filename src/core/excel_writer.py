import os
from typing import Dict, List, Tuple

from openpyxl.styles import Font, PatternFill
import pandas as pd

from src.core.text_utils import safe_float

_INTERNAL_COLS = (
    "_is_ai",
    "_is_aux",
    "_rechnung_kontext",
    "_bpoint_cedente",
    "_bpoint_cessionario",
    "Ref_Doc_Data",
    "Ref_Doc_Numero",
    "TipoDocumento",
    "Ritenuta_Prozent",
    "Dokument_Brutto_XML",
    "Summencheck_OK",
    "Dateiname",
)

_OPTIONAL_COLS = (
    "Kennzeichen",
    "Fahrzeugtyp",
    "Artikelcode",
    "Esigibilita_IVA",
    "Zahlungsart",
    "Faelligkeit",
    "Zahlungs_IBAN",
    "Ritenuta_EUR",
    "Summendifferenz_EUR",
    "Dublette",
)


def _get_price_cols(columns) -> Tuple[str | None, str | None]:
    einzel = next((c for c in columns if str(c).startswith("Einzelpreis")), None)
    gesamt = next((c for c in columns if str(c).startswith("Gesamtpreis")), None)
    return einzel, gesamt


def _natura_hint(natura: str, esig: str) -> str:
    nat = str(natura or "").strip().upper()
    if esig == "S":
        return "Split Payment (Art. 17-ter)"
    if nat.startswith("N6"):
        return "Reverse Charge – Integrationsbuchung prüfen"
    if nat == "N3.1":
        return "Steuerfreie Ausfuhr (Drittland)"
    if nat == "N3.2":
        return "Innergemeinschaftliche Lieferung (EU)"
    if nat == "N1":
        return "Ausgenommen Art. 15 DPR 633/72 (z. B. Bollo)"
    if nat == "N4":
        return "Steuerbefreit Art. 10"
    if nat.startswith("N2"):
        return "Nicht steuerbar"
    return ""


def _build_mwst_summary_df(positions: List[dict]) -> pd.DataFrame:
    agg: Dict[Tuple[str, float, str, str], dict] = {}
    for pos in positions:
        richtung = "Eingang (ER)" if pos.get("Aktiv/Passiv", "Passiva") == "Passiva" else "Ausgang (AR)"
        mwst = round(safe_float(pos.get("MwSt (%)", 0.0), 0.0), 4)
        natura = str(pos.get("Natura", "") or "").strip().upper()
        esig = str(pos.get("Esigibilita_IVA", "") or "").strip().upper()
        _, gesamt_col = _get_price_cols(pos.keys())
        netto = safe_float(pos.get(gesamt_col, 0.0), 0.0) if gesamt_col else 0.0
        steuer = netto * mwst

        key = (richtung, mwst, natura, esig)
        if key not in agg:
            agg[key] = {
                "Richtung": richtung,
                "MwSt (%)": mwst,
                "Natura": natura,
                "Esigibilita_IVA": esig,
                "Positionen": 0,
                "Netto (EUR)": 0.0,
                "MwSt (EUR)": 0.0,
                "Brutto (EUR)": 0.0,
                "Hinweis": _natura_hint(natura, esig),
            }
        agg[key]["Positionen"] += 1
        agg[key]["Netto (EUR)"] += netto
        agg[key]["MwSt (EUR)"] += steuer
        agg[key]["Brutto (EUR)"] += netto + steuer

    rows = []
    for data in agg.values():
        data["Netto (EUR)"] = round(data["Netto (EUR)"], 2)
        data["MwSt (EUR)"] = round(data["MwSt (EUR)"], 2)
        data["Brutto (EUR)"] = round(data["Brutto (EUR)"], 2)
        rows.append(data)
    rows.sort(key=lambda r: (r["Richtung"], -r["MwSt (%)"], r["Natura"]))
    return pd.DataFrame(rows)


def _build_accounts_summary_df(positions: List[dict]) -> pd.DataFrame:
    agg: Dict[Tuple[str, str], dict] = {}
    for pos in positions:
        richtung = "Eingang (ER)" if pos.get("Aktiv/Passiv", "Passiva") == "Passiva" else "Ausgang (AR)"
        konto = str(pos.get("Unterkonto", "???") or "???")
        _, gesamt_col = _get_price_cols(pos.keys())
        netto = safe_float(pos.get(gesamt_col, 0.0), 0.0) if gesamt_col else 0.0
        key = (richtung, konto)
        if key not in agg:
            agg[key] = {"Richtung": richtung, "Unterkonto": konto, "Positionen": 0, "Netto Summe (EUR)": 0.0}
        agg[key]["Positionen"] += 1
        agg[key]["Netto Summe (EUR)"] += netto
    rows = [
        {**v, "Netto Summe (EUR)": round(v["Netto Summe (EUR)"], 2)}
        for v in sorted(agg.values(), key=lambda r: (r["Richtung"], r["Unterkonto"]))
    ]
    return pd.DataFrame(rows)


def _build_due_dates_df(positions: List[dict]) -> pd.DataFrame:
    invoices: Dict[Tuple[str, str, str, str], dict] = {}
    has_payment_info = False
    for pos in positions:
        richtung = "Eingang (ER)" if pos.get("Aktiv/Passiv", "Passiva") == "Passiva" else "Ausgang (AR)"
        num = str(pos.get("Rechnungsnummer", "") or "")
        datum = str(pos.get("Datum", "") or "")
        partner = str(pos.get("Lieferant", "") if richtung.startswith("Eingang") else pos.get("Kunde", ""))
        key = (richtung, partner, num, datum)
        _, gesamt_col = _get_price_cols(pos.keys())
        netto = safe_float(pos.get(gesamt_col, 0.0), 0.0) if gesamt_col else 0.0
        mwst = safe_float(pos.get("MwSt (%)", 0.0), 0.0)
        faell = str(pos.get("Faelligkeit", "") or "")
        z_art = str(pos.get("Zahlungsart", "") or "")
        iban = str(pos.get("Zahlungs_IBAN", "") or "")
        ritenuta = safe_float(pos.get("Ritenuta_EUR", 0.0), 0.0)
        if faell or z_art or iban or ritenuta:
            has_payment_info = True

        if key not in invoices:
            invoices[key] = {
                "Richtung": richtung,
                "Partner": partner,
                "Rechnungsnummer": num,
                "Rechnungsdatum": datum,
                "Faelligkeit": faell,
                "Zahlungsart": z_art,
                "IBAN": iban,
                "Brutto (EUR)": 0.0,
                "Ritenuta (EUR)": ritenuta,
                "Zahlbetrag (EUR)": 0.0,
                "Summencheck": "OK" if pos.get("Summencheck_OK", True) else "WARNUNG",
            }
        invoices[key]["Brutto (EUR)"] += netto * (1.0 + mwst)

    if not has_payment_info:
        return pd.DataFrame()

    rows = []
    for inv in invoices.values():
        brutto = round(inv["Brutto (EUR)"], 2)
        rit = round(inv["Ritenuta (EUR)"], 2)
        inv["Brutto (EUR)"] = brutto
        inv["Ritenuta (EUR)"] = rit
        inv["Zahlbetrag (EUR)"] = round(inv["Brutto (EUR)"] - rit, 2)
        rows.append(inv)
    rows.sort(key=lambda r: (r["Faelligkeit"] or "9999-99-99", r["Rechnungsnummer"]))
    return pd.DataFrame(rows)


def _autosize_and_format_sheet(ws, euro_cols: Tuple[str, ...] = (), pct_cols: Tuple[str, ...] = ()) -> dict:
    bold_font = Font(bold=True)
    for cell in ws[1]:
        cell.font = bold_font

    for column_cells in ws.columns:
        max_len = 0
        letter = column_cells[0].column_letter
        for cell in column_cells[:60]:
            if cell.value is not None:
                max_len = max(max_len, len(str(cell.value)))
        ws.column_dimensions[letter].width = min(max(max_len + 5, 10), 70)

    col_indices = {cell.value: idx for idx, cell in enumerate(ws[1], start=1)}
    euro_fmt = "#,##0.00 €"
    pct_fmt = "0.00%"
    for row in range(2, ws.max_row + 1):
        for col_name in euro_cols:
            cidx = col_indices.get(col_name)
            if cidx:
                ws.cell(row=row, column=cidx).number_format = euro_fmt
        for col_name in pct_cols:
            cidx = col_indices.get(col_name)
            if cidx:
                ws.cell(row=row, column=cidx).number_format = pct_fmt
    return col_indices


def write_invoices_excel(
    positions: List[dict],
    excel_path: str,
    include_account_summary: bool = True,
) -> str:
    """Schreibt Rechnungspositionen samt MwSt-Kontrolle, Konten-Summen und Fälligkeiten nach Excel."""
    os.makedirs(os.path.dirname(os.path.abspath(excel_path)), exist_ok=True)
    df = pd.DataFrame(positions)

    # Leere/unauffällige optionale Spalten ausblenden
    for col in _OPTIONAL_COLS:
        if col not in df.columns:
            continue
        series = df[col]
        if col in ("Ritenuta_EUR", "Summendifferenz_EUR"):
            if all(abs(safe_float(v, 0.0)) < 0.001 for v in series.tolist()):
                df = df.drop(columns=[col])
        else:
            if all(str(v or "").strip() == "" for v in series.tolist()):
                df = df.drop(columns=[col])

    if "Aktiv/Passiv" in df.columns:
        df_eingang = df[df["Aktiv/Passiv"] == "Passiva"].copy().reset_index(drop=True).drop(columns=["Aktiv/Passiv"])
        df_ausgang = df[df["Aktiv/Passiv"] == "Attiva"].copy().reset_index(drop=True).drop(columns=["Aktiv/Passiv"])
    else:
        df_eingang = df.copy().reset_index(drop=True)
        df_ausgang = pd.DataFrame(columns=df.columns)

    with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
        sheets_to_style = []
        if not df_eingang.empty or df_ausgang.empty:
            drop_er = [c for c in _INTERNAL_COLS if c in df_eingang.columns]
            df_eingang.drop(columns=drop_er).to_excel(writer, index=False, sheet_name="Eingangsrechnungen")
            sheets_to_style.append(("Eingangsrechnungen", df_eingang))
        if not df_ausgang.empty:
            drop_ar = [c for c in _INTERNAL_COLS if c in df_ausgang.columns]
            df_ausgang.drop(columns=drop_ar).to_excel(writer, index=False, sheet_name="Ausgangsrechnungen")
            sheets_to_style.append(("Ausgangsrechnungen", df_ausgang))

        red_font = Font(color="FF0000", bold=True)
        warn_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")

        for sheet_name, df_sheet in sheets_to_style:
            ws = writer.sheets[sheet_name]
            price_cols = [c for c in df_sheet.columns if str(c).startswith(("Einzelpreis", "Gesamtpreis"))]
            euro_names = tuple(
                [*price_cols, *[c for c in ("Ritenuta_EUR", "Summendifferenz_EUR") if c in df_sheet.columns]]
            )
            col_indices = _autosize_and_format_sheet(ws, euro_cols=euro_names, pct_cols=("MwSt (%)",))
            conto_col = col_indices.get("Unterkonto")

            ai_rows = set()
            if "_is_ai" in df_sheet.columns:
                ai_rows = set(df_sheet.index[df_sheet["_is_ai"] == True].tolist())  # noqa: E712
            warn_rows = set()
            if "Summencheck_OK" in df_sheet.columns:
                warn_rows = set(df_sheet.index[df_sheet["Summencheck_OK"] == False].tolist())  # noqa: E712
            if "Dublette" in df_sheet.columns:
                warn_rows |= set(df_sheet.index[df_sheet["Dublette"] == "JA"].tolist())

            for row in range(2, ws.max_row + 1):
                df_idx = row - 2
                if conto_col and df_idx in ai_rows:
                    ws.cell(row=row, column=conto_col).font = red_font
                if df_idx in warn_rows:
                    for c in range(1, ws.max_column + 1):
                        ws.cell(row=row, column=c).fill = warn_fill

        # Kontrollblatt 1: MwSt_Kontrolle (Liquidazione IVA)
        df_mwst = _build_mwst_summary_df(positions)
        if not df_mwst.empty:
            df_mwst.to_excel(writer, index=False, sheet_name="MwSt_Kontrolle")
            _autosize_and_format_sheet(
                writer.sheets["MwSt_Kontrolle"],
                euro_cols=("Netto (EUR)", "MwSt (EUR)", "Brutto (EUR)"),
                pct_cols=("MwSt (%)",),
            )

        # Kontrollblatt 2: Konten_Summen
        if include_account_summary and "Unterkonto" in df.columns:
            df_konten = _build_accounts_summary_df(positions)
            if not df_konten.empty:
                df_konten.to_excel(writer, index=False, sheet_name="Konten_Summen")
                _autosize_and_format_sheet(
                    writer.sheets["Konten_Summen"],
                    euro_cols=("Netto Summe (EUR)",),
                )

        # Kontrollblatt 3: Fälligkeiten (nur wenn Zahlungs-/Ritenutadaten vorhanden)
        df_due = _build_due_dates_df(positions)
        if not df_due.empty:
            df_due.to_excel(writer, index=False, sheet_name="Faelligkeiten")
            _autosize_and_format_sheet(
                writer.sheets["Faelligkeiten"],
                euro_cols=("Brutto (EUR)", "Ritenuta (EUR)", "Zahlbetrag (EUR)"),
            )

    return excel_path
