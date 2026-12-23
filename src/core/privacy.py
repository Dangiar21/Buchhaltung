"""Datenschutz- & Anonymisierungsschicht für ausgehende LLM-/API-Prompts.

Stellt sicher, dass keine personenbezogenen oder unnötigen Stammdaten
(Mandantenname, Kundenname, Partita IVA, Codice Fiscale, IBAN, Kennzeichen,
Rechnungsnummer, Datum, E-Mail, Telefon, Preise, Mengen) an Cloud-APIs gehen.
"""

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.core.text_utils import (
    clean_description_for_dedup,
    normalize_supplier_name,
    normalize_vat,
)

# Abwärtskompatible Allowlist für lokales Ollama
LLM_ALLOWED_FIELDS_LOCAL: Tuple[str, ...] = (
    "Lieferant",
    "Beschreibung",
    "Desc_Norm",
    "Artikelcode",
    "Fahrzeugtyp",
    "MwSt (%)",
    "Natura",
    "Esigibilita_IVA",
    "CdC",
    "Rechnung_Kontext",
)

# Strikt minimierte Allowlist für Cloud-APIs:
# - Keine rohe "Beschreibung" (nur bereinigte Desc_Norm als "Beschreibung")
# - Kein "Lieferant" (bei AR ist Lieferant = eigener Mandant! Bei ER nur optional via send_supplier=True)
LLM_ALLOWED_FIELDS_CLOUD: Tuple[str, ...] = (
    "Desc_Norm",
    "Artikelcode",
    "Fahrzeugtyp",
    "MwSt (%)",
    "Natura",
    "Esigibilita_IVA",
    "CdC",
    "Rechnung_Kontext",
)

# Zu kurze/generische Begriffe niemals allein als Blocklist-Term verwenden
_BLOCKLIST_GENERIC_SKIP = {
    "srl", "srls", "srlu", "spa", "snc", "sas", "sapa", "gmbh", "ohg", "kg", "ag",
    "ug", "mbh", "ltd", "inc", "coop", "ditta", "impresa", "eur", "usd", "chf",
    "mwst", "iva", "netto", "brutto", "rechnung", "fattura", "konto", "conto",
}

# Vorkompilierte PII-Redaktionsmuster (erhalten 22%, N6.7, A4, M8, 5W30, 4x40)
_RE_CODICE_FISCALE = re.compile(
    r"\b[A-Z]{6}\d{2}[ABCDEHLMPRST]\d{2}[A-Z]\d{3}[A-Z]\b",
    re.IGNORECASE,
)
_RE_LABELED_TAX_ID = re.compile(
    r"\b(?:P\.?\s*IVA|PARTITA\s+IVA|C\.?\s*F\.?|COD(?:ICE)?\.?\s*FISCALE|UST[\-\s]?ID(?:NR)?\.?|"
    r"STEUERNR\.?|STEUERNUMMER|UID|SDI[\-\s]?CODE?)\s*[:#\-]?\s*[A-Z0-9\-\./]{5,20}\b",
    re.IGNORECASE,
)
_RE_PREFIXED_VAT = re.compile(
    r"\b(?:IT\s*\d{11}|ATU\s*\d{8}|DE\s*\d{9}|CHE[\s\-]?\d{3}\.?\d{3}\.?\d{3})\b",
    re.IGNORECASE,
)
_RE_STANDALONE_PIVA = re.compile(r"\b\d{11}\b")
_RE_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]){11,30}\b", re.IGNORECASE)
_RE_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_RE_LABELED_PHONE = re.compile(
    r"\b(?:TEL(?:EFON|EFONO)?|FAX|MOBIL|CELL(?:ULARE)?)\.?\s*[:#\-]?\s*[+\d][\d\s\-/()]{5,20}\b",
    re.IGNORECASE,
)
_RE_INTL_PHONE = re.compile(r"(?<!\w)(?:\+|00)\d{1,3}[\s\-/]?\d{2,4}[\s\-/]?\d{3,10}\b")
_RE_LABELED_TARGA = re.compile(
    r"\b(?:TARGA|KENNZEICHEN|KFZ[\-\s]?NR\.?)\s*[:#\-]?\s*[A-Z0-9\-]{4,12}\b",
    re.IGNORECASE,
)
_RE_IT_TARGA = re.compile(r"\b[A-Z]{2}\s?\d{3}\s?[A-Z]{2}\b")


def _add_term(target: List[str], seen: set, value: Any) -> None:
    if value is None:
        return
    raw = str(value).strip()
    if len(raw) < 4:
        return
    low = raw.lower()
    if low in _BLOCKLIST_GENERIC_SKIP or low in seen:
        return
    seen.add(low)
    target.append(raw)


def _is_id_like(term: str) -> bool:
    """Erkennt ID-artige Strings (P.IVA, CF, IBAN, SDI, Kennzeichen), die Leerzeichen/Bindestriche variieren können."""
    compact = re.sub(r"[\s\-./]", "", term)
    return len(compact) >= 5 and any(ch.isdigit() for ch in compact) and compact.isalnum()


def build_pii_blocklist(
    client_name: str = "",
    client_data: Optional[dict] = None,
    extra_terms: Optional[Iterable[str]] = None,
) -> List[str]:
    """Erzeugt eine deduplizierte, längensortierte Sperrliste bekannter Mandanten-/Belegdaten."""
    terms: List[str] = []
    seen = set()

    def _add_with_variants(val: Any) -> None:
        if val is None:
            return
        s = str(val).strip()
        if not s:
            return
        _add_term(terms, seen, s)
        # Kompakte ID-Variante (z. B. ohne Leerzeichen/Bindestriche) und normalisierte USt-IdNr.
        compact = re.sub(r"[\s\-./]+", "", s)
        if any(ch.isdigit() for ch in compact):
            _add_term(terms, seen, compact)
            vat = normalize_vat(s)
            if vat and vat != s.upper():
                _add_term(terms, seen, vat)
        else:
            # Firmenname ohne Rechtsform (z. B. "Muster GmbH" -> "Muster")
            norm_sup = normalize_supplier_name(s)
            if norm_sup and len(norm_sup) >= 4:
                _add_term(terms, seen, norm_sup)

    _add_with_variants(client_name)

    if isinstance(client_data, dict):
        for key in (
            "Kundenname",
            "folder_name",
            "Partita_IVA",
            "Codice_Fiscale",
            "SDI",
            "SDI_Code",
            "PEC",
            "Adresse",
            "IBAN",
            "Email",
            "Telefon",
        ):
            _add_with_variants(client_data.get(key))

    if extra_terms:
        for t in extra_terms:
            _add_with_variants(t)

    terms.sort(key=len, reverse=True)
    return terms


def _build_blocklist_pattern(term: str) -> re.Pattern:
    if _is_id_like(term):
        compact = re.sub(r"[\s\-./]+", "", term)
        inner = r"[\s\-./]*".join(re.escape(ch) for ch in compact)
        return re.compile(rf"(?<![A-Za-z0-9]){inner}(?![A-Za-z0-9])", re.IGNORECASE)
    return re.compile(rf"(?<![A-Za-zÄÖÜäöüß0-9]){re.escape(term)}(?![A-Za-zÄÖÜäöüß0-9])", re.IGNORECASE)


def redact_pii_text(text: Any, blocklist: Optional[Iterable[str]] = None) -> str:
    """Schwärzt bekannte Sperrlisten-Begriffe sowie typische PII-Muster aus einem Freitext."""
    if text is None:
        return ""
    cleaned = str(text)
    if not cleaned.strip():
        return ""

    # 1. Explizite Sperrliste (Mandantenname, P.IVA, CF, IBAN, Gegenpartei etc.)
    if blocklist:
        for term in sorted({str(t).strip() for t in blocklist if t and len(str(t).strip()) >= 4}, key=len, reverse=True):
            if term.lower() in _BLOCKLIST_GENERIC_SKIP:
                continue
            pat = _build_blocklist_pattern(term)
            cleaned = pat.sub(" ", cleaned)

    # 2. Strukturierte PII-Muster
    cleaned = _RE_EMAIL.sub(" ", cleaned)
    cleaned = _RE_IBAN.sub(" ", cleaned)
    cleaned = _RE_CODICE_FISCALE.sub(" ", cleaned)
    cleaned = _RE_LABELED_TAX_ID.sub(" ", cleaned)
    cleaned = _RE_PREFIXED_VAT.sub(" ", cleaned)
    cleaned = _RE_LABELED_TARGA.sub(" ", cleaned)
    cleaned = _RE_LABELED_PHONE.sub(" ", cleaned)
    cleaned = _RE_INTL_PHONE.sub(" ", cleaned)
    cleaned = _RE_IT_TARGA.sub(" ", cleaned)
    cleaned = _RE_STANDALONE_PIVA.sub(" ", cleaned)

    # 3. Mehrfach-Leerzeichen & verwaiste Trennzeichen bereinigen
    cleaned = re.sub(r"\s*\|\s*(?=\||$)", " ", cleaned)
    cleaned = re.sub(r"^\s*[|:,\-–]+\s*", "", cleaned)
    cleaned = re.sub(r"\s*[|:,\-–]+\s*$", "", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def sanitize_item_for_llm(
    item: Dict[str, Any],
    *,
    is_er: bool = True,
    strict_cloud: bool = False,
    send_supplier: bool = True,
    blocklist: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Filtert ein Positions-Dict strikt auf die Allowlist und schwärzt bei Cloud-APIs alle PII-Reste.

    Wichtig:
    - Bei Ausgangsrechnungen (is_er=False) wird "Lieferant" niemals mitgesendet, weil
      CedentePrestatore im SDI-XML dort der eigene Mandantenname ist.
    - Bei strict_cloud=True wird ausschließlich die bereinigte Desc_Norm (unter dem Key
      "Beschreibung") übertragen und jedes Textfeld durch redact_pii_text geschleust.
    """
    allow_supplier = bool(is_er and send_supplier)

    if not strict_cloud:
        sanitized: Dict[str, Any] = {}
        active_blocklist = list(blocklist) if blocklist else []
        for field in LLM_ALLOWED_FIELDS_LOCAL:
            if field == "Lieferant" and not allow_supplier:
                continue
            if field in item and item[field] is not None and str(item[field]).strip() != "":
                val = item[field]
                if active_blocklist and isinstance(val, str) and field not in ("MwSt (%)", "Natura", "Esigibilita_IVA"):
                    val = redact_pii_text(val, active_blocklist)
                    if not val:
                        continue
                sanitized[field] = val
        return sanitized

    # Strikt minimierter Cloud-Modus
    extra_terms: List[str] = []
    for k in ("Kunde", "Kunden ID", "Liefer ID", "Kennzeichen", "Zahlungs_IBAN", "Rechnungsnummer"):
        v = item.get(k)
        if v:
            extra_terms.append(str(v))
    redact_terms = item.get("_redact_terms")
    if isinstance(redact_terms, (list, tuple, set)):
        extra_terms.extend(str(t) for t in redact_terms if t)
    if not allow_supplier and item.get("Lieferant"):
        extra_terms.append(str(item.get("Lieferant")))

    combined_blocklist = build_pii_blocklist(extra_terms=list(blocklist or ()) + extra_terms)

    sanitized_cloud: Dict[str, Any] = {}
    if allow_supplier and item.get("Lieferant"):
        sup = redact_pii_text(item.get("Lieferant"), combined_blocklist)
        if sup:
            sanitized_cloud["Lieferant"] = sup

    desc_norm = str(item.get("Desc_Norm") or "").strip()
    if not desc_norm and item.get("Beschreibung"):
        desc_norm = clean_description_for_dedup(str(item.get("Beschreibung")))
    if desc_norm:
        desc_clean = redact_pii_text(desc_norm, combined_blocklist)
        if desc_clean:
            sanitized_cloud["Beschreibung"] = desc_clean

    for field in ("Artikelcode", "Fahrzeugtyp", "MwSt (%)", "Natura", "Esigibilita_IVA", "CdC", "Rechnung_Kontext"):
        val = item.get(field)
        if val is None or str(val).strip() == "":
            continue
        if field in ("MwSt (%)", "Natura", "Esigibilita_IVA"):
            sanitized_cloud[field] = val
        else:
            red = redact_pii_text(val, combined_blocklist)
            if red:
                sanitized_cloud[field] = red

    return sanitized_cloud


def build_sample_cloud_payload_preview(
    send_supplier: bool = False,
    client_name: str = "Muster GmbH",
    client_data: Optional[dict] = None,
) -> str:
    """Erstellt eine transparente Vorher/Nachher-Vorschau für den Einstellungs-Dialog."""
    sample_client = client_data or {
        "Kundenname": client_name or "Muster GmbH",
        "Partita_IVA": "IT01234567890",
        "Codice_Fiscale": "RSSMRA80A01B123X",
        "SDI_Code": "M5UXCR1",
        "IBAN": "IT60X0542811101000000123456",
    }
    blocklist = build_pii_blocklist(client_name=sample_client.get("Kundenname", ""), client_data=sample_client)

    sample_er = {
        "Lieferant": "Alperia Smart Services Srl",
        "Liefer ID": "IT02975420214",
        "Kunde": sample_client.get("Kundenname", "Muster GmbH"),
        "Kunden ID": "IT01234567890",
        "Rechnungsnummer": "RE-2026-0042",
        "Datum": "2026-11-05",
        "Kennzeichen": "BZ123AB",
        "Zahlungs_IBAN": "IT60X0542811101000000123456",
        "Menge": 1,
        "Einzelpreis (EUR)": 245.50,
        "Gesamtpreis (EUR)": 245.50,
        "Beschreibung": "Fornitura energia elettrica BZ123AB P.IVA IT01234567890 Muster GmbH 10/2026",
        "Desc_Norm": "FORNITURA ENERGIA ELETTRICA BZ123AB P IVA IT01234567890 MUSTER GMBH",
        "MwSt (%)": "22%",
        "Natura": "",
        "Fahrzeugtyp": "LKW",
        "Rechnung_Kontext": "LKW",
    }
    sample_ar = {
        "Lieferant": sample_client.get("Kundenname", "Muster GmbH"),
        "Liefer ID": "IT01234567890",
        "Kunde": "Beispiel Kunde AG",
        "Kunden ID": "IT09876543210",
        "Rechnungsnummer": "AR-2026-0118",
        "Datum": "2026-11-06",
        "Gesamtpreis (EUR)": 1200.00,
        "Beschreibung": "Beratungsleistung für Beispiel Kunde AG CF RSSMRA80A01B123X tel +39 0471 123456",
        "Desc_Norm": "BERATUNGSLEISTUNG FÜR BEISPIEL KUNDE AG CF RSSMRA80A01B123X TEL +39 0471 123456",
        "MwSt (%)": "22%",
        "Natura": "",
    }

    sanitized_er = sanitize_item_for_llm(
        sample_er, is_er=True, strict_cloud=True, send_supplier=send_supplier, blocklist=blocklist
    )
    sanitized_ar = sanitize_item_for_llm(
        sample_ar, is_er=False, strict_cloud=True, send_supplier=send_supplier, blocklist=blocklist
    )

    sup_note = (
        "AKTIV (nur bei Eingangsrechnungen; bei Ausgangsrechnungen immer gesperrt)"
        if send_supplier
        else "AUS (Standard – maximale Privatsphäre)"
    )
    return (
        f"Lieferantennamen bei ER mitsenden: {sup_note}\n"
        "Niemals übertragen: Mandantenname, Kundenname, Partita IVA, Codice Fiscale, SDI-Code, "
        "IBAN, E-Mail, Telefon, Kennzeichen (Targa), Rechnungsnummer, Datum, Preise, Mengen, Dateiname.\n\n"
        "--- EINGANGSRECHNUNG (ER) – Beispiel VORHER (aus XML) ---\n"
        f"{json.dumps({k: sample_er[k] for k in ('Lieferant', 'Kunde', 'Kunden ID', 'Rechnungsnummer', 'Datum', 'Kennzeichen', 'Zahlungs_IBAN', 'Gesamtpreis (EUR)', 'Beschreibung')}, ensure_ascii=False, indent=2)}\n\n"
        "--- EINGANGSRECHNUNG (ER) – NACHHER (an Cloud-API gesendet) ---\n"
        f"{json.dumps(sanitized_er, ensure_ascii=False, indent=2)}\n\n"
        "--- AUSGANGSRECHNUNG (AR) – Beispiel VORHER (aus XML) ---\n"
        f"{json.dumps({k: sample_ar[k] for k in ('Lieferant', 'Kunde', 'Kunden ID', 'Rechnungsnummer', 'Datum', 'Gesamtpreis (EUR)', 'Beschreibung')}, ensure_ascii=False, indent=2)}\n\n"
        "--- AUSGANGSRECHNUNG (AR) – NACHHER (an Cloud-API gesendet) ---\n"
        f"{json.dumps(sanitized_ar, ensure_ascii=False, indent=2)}"
    )
