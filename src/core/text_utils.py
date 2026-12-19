import io
import os
import re
from difflib import SequenceMatcher
from typing import Tuple

SIGNAL_ROOTS = {
    # Energie & Versorgung (DE & IT)
    "GAS": lambda w: (w.startswith("GAS") and not w.startswith("GAST")) or w.endswith("GAS") or w == "GAS" or "ERDGAS" in w,
    "METANO": lambda w: "METANO" in w,
    "STROM": lambda w: "STROM" in w or "ELETTRIC" in w or "ELETTRO" in w,
    "ENERGIE": lambda w: "ENERGIE" in w or "ENERGIA" in w,
    "WASSER": lambda w: "WASSER" in w or "ACQUA" in w or "IDRIC" in w,
    "FERNWÄRME": lambda w: "FERNWÄRME" in w or "TELERISCALD" in w,
    "PELLETS": lambda w: "PELLET" in w,
    "HOLZ": lambda w: "HOLZ" in w or "LEGNA" in w,
    "MÜLL": lambda w: "MÜLL" in w or "RIFIUT" in w or "TARI" in w,
    # Treibstoffe (DE & IT)
    "DIESEL": lambda w: "DIESEL" in w or "GASOLIO" in w,
    "BENZIN": lambda w: "BENZIN" in w,
    "ADBLUE": lambda w: "ADBLUE" in w,
    "LPG": lambda w: w in ("LPG", "GPL"),
    # Fleisch & Lebensmittel (DE & IT)
    "RIND": lambda w: "RIND" in w or "BOVIN" in w or "MANZO" in w,
    "KALB": lambda w: "KALB" in w or "VITELL" in w,
    "SCHWEIN": lambda w: "SCHWEIN" in w or "SUIN" in w or "MAIALE" in w,
    "GEFLÜGEL": lambda w: "GEFLÜGEL" in w or "POLLAM" in w,
    "HUHN": lambda w: "HUHN" in w or "HÄHNCHEN" in w or "POLLO" in w,
    "LAMM": lambda w: "LAMM" in w or "AGNELL" in w,
    "FISCH": lambda w: "FISCH" in w or "PESCE" in w,
    "BROT": lambda w: "BROT" in w or w == "PANE",
    "MEHL": lambda w: "MEHL" in w or "FARINA" in w,
    "MILCH": lambda w: "MILCH" in w or "LATTE" in w,
    "KÄSE": lambda w: "KÄSE" in w or "FORMAGG" in w,
    # Kostenarten & Dienstleistungen
    "MIETE": lambda w: "MIET" in w or "LOCAZION" in w or "AFFITT" in w,
    "VERSICHERUNG": lambda w: "VERSICHER" in w or "ASSICURAZ" in w,
    "ZINSEN": lambda w: "ZINS" in w or "INTERESS" in w,
    "TELEFON": lambda w: "TELEFON" in w,
    "INTERNET": lambda w: "INTERNET" in w or "CONNECTIV" in w,
    "BERATUNG": lambda w: "BERATUNG" in w or "CONSULENZ" in w,
    "REINIGUNG": lambda w: "REINIG" in w or "PULIZI" in w,
    "WARTUNG": lambda w: "WARTUNG" in w or "MANUTENZ" in w,
    "REPARATUR": lambda w: "REPARATUR" in w or "RIPARAZ" in w,
    "LEASING": lambda w: "LEASING" in w or "NOLEGG" in w,
    # IT, Handwerk, Bau, Büro, Reise & Bewirtung (DE & IT)
    "SOFTWARE": lambda w: "SOFTWARE" in w or "LIZENZ" in w or "LICENZ" in w or "CLOUD" in w or "SAAS" in w or "HOSTING" in w or "DOMAIN" in w or "DOMINIO" in w,
    "HARDWARE": lambda w: "HARDWARE" in w or "LAPTOP" in w or "NOTEBOOK" in w or "COMPUTER" in w or "MONITOR" in w or "DRUCKER" in w or "STAMPANT" in w or "SERVER" in w or "TABLET" in w or "SMARTPHONE" in w or "TASTATUR" in w or "TASTIER" in w,
    "WERKZEUG": lambda w: "WERKZEUG" in w or "ATTREZZ" in w or "UTENSIL" in w or "BOHRER" in w or "TRAPANO" in w,
    "BAUMATERIAL": lambda w: "ZEMENT" in w or "CEMENTO" in w or "BETON" in w or "CALCESTRUZZ" in w or "ZIEGEL" in w or "MATTON" in w or "MÖRTEL" in w or "MALTA" in w or "BAUMATERIAL" in w or "EDILIZ" in w,
    "BÜROMATERIAL": lambda w: "TONER" in w or "PAPIER" in w or "CARTA" in w or "CANCELLERI" in w or "BÜROMATERIAL" in w or "PATRONE" in w or "CARTUCCI" in w,
    "REISE": lambda w: "HOTEL" in w or "ALBERGO" in w or "FLUG" in w or "VOLO" in w or "BAHN" in w or "TRENO" in w or "MAUT" in w or "PEDAGG" in w or "AUTOBAHN" in w or "AUTOSTRAD" in w or "PARKEN" in w or "PARCHEGG" in w,
    "BEWIRTUNG": lambda w: "RESTAURANT" in w or "RISTORANT" in w or "GASTHAUS" in w or "PIZZERI" in w or "CATERING" in w or "MITTAGESSEN" in w or "PRANZO" in w or "CENA" in w or "KAFFEE" in w or "CAFFÈ" in w or "CAFFE" in w,
    "WERBUNG": lambda w: "WERBUNG" in w or "PUBBLICIT" in w or "MARKETING" in w or "ANZEIGE" in w or "INSERZION" in w or "FLYER" in w or "VOLANTIN" in w,
    "REIFEN": lambda w: "REIFEN" in w or "PNEUMATIC" in w or "GOMME" in w,
    "ERSATZTEIL": lambda w: "ERSATZTEIL" in w or "RICAMB" in w,
}

_MATCH_STOPWORDS = {
    "DE", "DI", "DA", "PER", "CON", "DEL", "DELLA", "DEI", "DELLE", "DELLO",
    "DER", "DIE", "DAS", "DES", "DEM", "DEN", "UND", "ODER", "FÜR", "FUER",
    "MIT", "VON", "VOM", "AUS", "IN", "IM", "AM", "AN", "AUF", "BEI",
    "ZU", "ZUM", "ZUR", "AL", "ALL", "ALLA", "ALLE", "NEL", "NELLA",
    "LA", "IL", "LO", "LE", "GLI", "UN", "UNA", "E", "O", "A", "ED",
}

_SUPPLIER_LEGAL_PHRASES = (
    "A SOCIO UNICO",
    "SOCIETA COOPERATIVA",
    "SOCIETÀ COOPERATIVA",
    "IN LIQUIDAZIONE",
    "GMBH CO KG",
    "GMBH UND CO KG",
    "CO KG",
    "SOC COOP",
    "S R L S",
    "S R L U",
    "S R L",
    "S P A",
    "S N C",
    "S A S",
    "S A P A",
    "S S",
    "E U",
)

_SUPPLIER_LEGAL_TOKENS = {
    "SRL", "SRLS", "SRLU", "SPA", "SNC", "SAS", "SAPA", "SS", "COOP",
    "GMBH", "OHG", "KG", "AG", "UG", "MBH", "LTD", "LIMITED", "INC",
    "SARL", "BV", "NV", "SE", "UNIPERSONALE", "DITTA", "IMPRESA", "SOC", "CO", "EU",
}

GENERIC_AUXILIARY_KEYWORDS = {
    # Netzausgaben & Transport / Zähler
    "NETZAUSGABEN", "NETZKOSTEN", "NETZENTGELT", "TRASPORTO", "CONTATORE", "CONTATORI",
    # Systemaufwendungen
    "SYSTEMAUFWENDUNGEN", "SYSTEMKOSTEN", "SYSTEMGEBÜHREN", "ONERI", "ONERE",
    # Steuern, Gebühren & Abgaben
    "STEUERN", "STEUER", "GEBÜHREN", "GEBÜHR", "ABGABEN", "ABGABE", "IMPOSTE", "IMPOSTA", "TASSE", "TASSA",
    "ACCISE", "ACCISA", "ADDIZIONALE", "ADDIZIONALI", "CANONE", "CANONI", "BOLLO", "BOLLI", "MARCA",
    # Allgemeine Spesen & Nebenkosten
    "SPESEN", "SPESE", "SPESA", "NEBENKOSTEN", "RUNDUNG", "RUNDUNGEN", "VERSAND", "FRACHT", "PORTO", "SPEDIZIONE", "INCASSO",
}

HARDWARE_AUX_EXCEPTIONS = {
    "TASSELLO", "TASSELLI", "NETZTEIL", "NETZWERK", "STEUERGERÄT", "STEUERKETTE",
    "STEUERUNG", "STEUERKABEL", "STEUERVENTIL",
}


def sanitize_filename(name: str) -> str:
    """Bereinigt einen String für sichere Dateinamen/Ordnernamen unter Windows/macOS/Linux."""
    cleaned = re.sub(r'[<>:"/\\|?*]', "_", str(name)).strip()
    return cleaned.rstrip(".")


def strip_konto_display_name(konto_val: str) -> str:
    """Entfernt angehängte Display-Bezeichnungen (' – Bezeichnung' / ' - Bezeichnung').

    Beispiele:
        '100 / 801001 – Materialeinkauf' -> '100 / 801001'
        '100 / 801006_Kalb - Ware'       -> '100 / 801006_Kalb'
        '???'                            -> '???'
    """
    if konto_val is None:
        return ""
    raw = str(konto_val).strip()
    if not raw or raw == "???":
        return raw
    if raw.lower() in ("nan", "none"):
        return ""
    # Trenne an Gedankenstrich oder Bindestrich mit Leerzeichen
    if " – " in raw:
        raw = raw.split(" – ", 1)[0].strip()
    elif " - " in raw:
        raw = raw.split(" - ", 1)[0].strip()
    elif "–" in raw:
        raw = raw.split("–", 1)[0].strip()
    if raw.endswith(".0") and raw[:-2].isdigit():
        raw = raw[:-2]
    return raw


def split_legacy_context(desc: str) -> Tuple[str, str]:
    """Extrahiert optionales '[KONTEXT: ...]' aus einer Legacy-Cache-Beschreibung."""
    if not desc:
        return "", ""
    m = re.search(r"\s*\[KONTEXT:\s*(.*?)\]\s*$", str(desc), flags=re.IGNORECASE)
    if m:
        ctx = m.group(1).strip()
        clean = str(desc)[: m.start()].strip()
        return clean, ctx
    return str(desc).strip(), ""


def normalize_vat(val: str) -> str:
    if not val:
        return ""
    s = str(val).strip().upper().replace(" ", "")
    if s.startswith("IT"):
        s = s[2:]
    return s


def normalize_supplier_name(name: str) -> str:
    """Normalisiert einen Lieferantennamen durch Entfernen von Satzzeichen und DE/IT-Rechtsformen."""
    if not name:
        return ""
    cleaned = re.sub(r"[.,;:\-/&'\"()\[\]]+", " ", str(name).upper())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return ""

    stripped = cleaned
    for phrase in _SUPPLIER_LEGAL_PHRASES:
        stripped = re.sub(rf"\b{re.escape(phrase)}\b", " ", stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip()

    tokens = stripped.split()
    while tokens and tokens[-1] in _SUPPLIER_LEGAL_TOKENS:
        tokens.pop()
    # Führende Bezeichnungen wie "DITTA" / "IMPRESA" ebenfalls entfernen
    while tokens and tokens[0] in ("DITTA", "IMPRESA"):
        tokens.pop(0)

    result = " ".join(tokens).strip()
    return result if len(result) >= 2 else cleaned


def build_cache_context(base_context: str = "", natura: str = "", is_er: bool = True) -> str:
    """Erzeugt den kanonischen Cache-Kontext inkl. Richtung (AR vs. ER) und Natura-Code.

    Reguläre ER-Positionen ohne Natura behalten exakt ihren bestehenden Kontext (abwärtskompatibel).
    """
    parts = []
    seen = set()

    def _add(part: str) -> None:
        p = str(part or "").strip().upper()
        if p and p not in seen:
            seen.add(p)
            parts.append(p)

    if not is_er:
        _add("AR")

    nat = str(natura or "").strip().upper()
    if nat:
        _add(f"NATURA:{nat}")

    raw_base = str(base_context or "").strip().upper()
    if raw_base:
        for seg in raw_base.split("|"):
            _add(seg)

    return " | ".join(parts)


def extract_signal_words(text: str) -> set:
    if not text:
        return set()
    words = re.findall(r"[A-ZÄÖÜa-zäöü0-9]+", text.upper())
    matched = set()
    for w in words:
        for root, matcher in SIGNAL_ROOTS.items():
            if matcher(w):
                matched.add(root)
    return matched


def is_generic_auxiliary(desc: str) -> bool:
    """Prüft, ob eine Beschreibung ein reiner, unspezifischer Nebenkostenbegriff ist."""
    if not desc:
        return False
    desc_clean = desc.upper().strip()

    sig_words = extract_signal_words(desc_clean)
    commodity_signals = sig_words - {"TRANSPORT", "SPEDIZIONE", "FRACHT", "PORTO"}
    if commodity_signals:
        return False

    words = set(re.findall(r"[A-ZÄÖÜa-zäöü0-9]+", desc_clean))
    if words & HARDWARE_AUX_EXCEPTIONS:
        words = words - HARDWARE_AUX_EXCEPTIONS
        if not words:
            return False

    for w in words:
        if w in GENERIC_AUXILIARY_KEYWORDS:
            return True
        if any(
            w.startswith(p)
            for p in (
                "NETZAUSGABE",
                "NETZKOSTE",
                "NETZENTGELT",
                "SYSTEMAUFWENDUNG",
                "SYSTEMKOSTE",
                "MESSGEBÜHR",
                "ZÄHLERGEBÜHR",
            )
        ):
            return True
        if (
            w.endswith("STEUER")
            or w.endswith("STEUERN")
            or w.endswith("GEBÜHR")
            or w.endswith("GEBÜHREN")
            or w.endswith("ABGABE")
            or w.endswith("ABGABEN")
        ):
            return True

    return False


def _tokenize_for_matching(text: str) -> list:
    tokens = re.findall(r"[A-ZÄÖÜ0-9]+", text.upper())
    filtered = [t for t in tokens if t not in _MATCH_STOPWORDS]
    return filtered if filtered else tokens


def description_similarity_score(d1: str, d2: str) -> float:
    """Berechnet einen kombinierten Ähnlichkeits-Score (0.0..1.0) mit Signalwort-Veto und Token-Matching."""
    if not d1 or not d2:
        return 1.0 if d1 == d2 else 0.0
    d1_clean = d1.strip().upper()
    d2_clean = d2.strip().upper()
    if d1_clean == d2_clean:
        return 1.0

    # 1. Hard Veto: Signalwörter müssen exakt übereinstimmen
    if extract_signal_words(d1_clean) != extract_signal_words(d2_clean):
        return 0.0

    # 2. Zeichen-Ratio (SequenceMatcher)
    seq_ratio = SequenceMatcher(None, d1_clean, d2_clean).ratio()

    # 3. Token-Sort-Ratio (unempfindlich gegen umgestellte Wortreihenfolge & Füllwörter)
    toks1 = _tokenize_for_matching(d1_clean)
    toks2 = _tokenize_for_matching(d2_clean)
    token_ratio = 0.0
    if toks1 and toks2:
        token_ratio = SequenceMatcher(None, " ".join(sorted(toks1)), " ".join(sorted(toks2))).ratio()

    best = max(seq_ratio, token_ratio)

    # 4. Entschärfter Startswith-Check: nur bei hinreichender Spezifität (keine kurzen 1-Wort-Präfixe wie 'MATERIAL')
    shorter, longer = (d1_clean, d2_clean) if len(d1_clean) <= len(d2_clean) else (d2_clean, d1_clean)
    if longer.startswith(shorter):
        shorter_words = shorter.split()
        if (len(shorter) >= 12 and len(shorter_words) >= 2) or (len(shorter) >= 6 and (len(shorter) / len(longer)) >= 0.75):
            best = max(best, 0.80)

    return best


def is_similar_desc(d1: str, d2: str, threshold: float = 0.80) -> bool:
    return description_similarity_score(d1, d2) >= threshold


def clean_description_for_dedup(desc: str) -> str:
    if not desc:
        return ""
    desc_upper = desc.upper()

    original_for_fallback = re.sub(r"[\r\n\t]", " ", desc_upper)
    original_for_fallback = re.sub(r"[^\w\s.,-]", " ", original_for_fallback)
    original_for_fallback = re.sub(r"\s+", " ", original_for_fallback).strip()

    # Datumsmuster entfernen
    cleaned = re.sub(r"\b(\d{1,2}[\./-]\d{1,2}[\./-]\d{2,4}|\d{4}[\./-]\d{1,2}[\./-]\d{1,2})\b", " ", desc_upper)

    # Monatsnamen (DE & IT) mit optionalem Jahr entfernen
    months_de = (
        r"JANUAR|FEBRUAR|MÄRZ|APRIL|MAI|JUNI|JULI|AUGUST|SEPTEMBER|OKTOBER|NOVEMBER|DEZEMBER"
        r"|JAN|FEB|MÄR|APR|JUN|JUL|AUG|SEP|OKT|NOV|DEZ"
    )
    months_it = (
        r"GENNAIO|FEBBRAIO|MARZO|APRILE|MAGGIO|GIUGNO|LUGLIO|AGOSTO|SETTEMBRE|OTTOBRE|NOVEMBRE|DICEMBRE"
        r"|GEN|MAG|GIU|LUG|AGO|SET|OTT|DIC"
    )
    cleaned = re.sub(rf"\b({months_de}|{months_it})\b(\s*\d{{2,4}})?", " ", cleaned)

    # Mengenangaben mit expliziten Maßeinheiten entfernen
    cleaned = re.sub(r"\b\d+([.,]\d+)*\s*(KG|G|L|LT|ML|CM|MM|M|STK|STÜCK|PZ|%)\b", " ", cleaned)

    # Amtliche IDs / Ohrmarken entfernen
    cleaned = re.sub(r"\b(IT|DE|AT|FR|NL)\s*\d{7,14}\b", " ", cleaned)

    # Seriennummer-Präfixe entfernen
    cleaned = re.sub(r"\b(S/N|SN|MATR|MATRICOLA)[\s.:]*[A-Z0-9-]+\b", " ", cleaned)

    # Variable Beleg-, Liefer-, Bestell- & Zählernummern (nur wenn ein Code mit mindestens einer Ziffer folgt!)
    cleaned = re.sub(
        r"\b(?:D\.?D\.?T\.?|BOLLA|ORD(?:INE)?\.?|AUFTRAG|BESTELLUNG|RIF\.?|REF\.?|POD|PDR|CONTATORE|ZÄHLER|LIEFERSCHEIN|LOTTO?|COMM(?:ESSA)?\.?|CIG|CUP)(?:\s+N(?:R|O)?\.?)?\s*[:#/\-]?\s*(?=[A-Z0-9/\-\.]*\d)[A-Z0-9][A-Z0-9/\-\.]*\b",
        " ",
        cleaned,
    )
    cleaned = re.sub(r"\b(?:NR\.?|N\.|NO\.)\s*[:#/\-]?\s*\d[\d/\-\.]*\b", " ", cleaned)

    # Alleinstehende lange Nummern-IDs (>= 5 Ziffern) entfernen; kurze Specs (A4, M8, 5W30, 1000) bleiben erhalten
    cleaned = re.sub(r"\b\d{5,}\b", " ", cleaned)

    # Reine Jahreszahlen am Textende entfernen
    cleaned = re.sub(r"\b(19\d{2}|20\d{2})\s*$", " ", cleaned)

    # Satzzeichen & Trennzeichen in Leerzeichen
    cleaned = re.sub(r"[()/\-:;\[\]{}+*?!~\"'`_]", " ", cleaned)
    cleaned = re.sub(r"(?<!\d)[.,]|[.,](?!\d)", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-")

    # Sicherheits-Guard: Mindestens 2 Buchstaben, sonst Fallback auf bereinigtes Original
    if len(re.findall(r"[A-ZÄÖÜa-zäöü]", cleaned)) < 2:
        if original_for_fallback:
            return original_for_fallback
        return desc.strip()

    return cleaned


def get_text(node, xpath: str, default: str = "") -> str:
    if node is None:
        return default
    child = node.find(xpath)
    return child.text if child is not None and child.text else default


def safe_float(val, default: float = 0.0, factor: float = 1.0) -> float:
    try:
        return float(val) * factor
    except (ValueError, TypeError):
        return default


def read_xml_or_p7m(file_path: str):
    """Öffnet eine XML-Datei direkt oder extrahiert die XML-Payload aus einer signierten P7M-Datei."""
    if file_path.lower().endswith(".p7m"):
        with open(file_path, "rb") as f:
            der_data = f.read()

        xml_bytes = None
        try:
            from asn1crypto import cms

            content_info = cms.ContentInfo.load(der_data)
            if content_info["content_type"].native == "signed_data":
                signed_data = content_info["content"]
                encap_content_info = signed_data["encap_content_info"]
                if encap_content_info["content"].native:
                    xml_bytes = encap_content_info["content"].native
        except Exception:
            pass

        if xml_bytes is not None:
            return io.BytesIO(xml_bytes)

        # Fallback: Byte-Slicing auf bekannte FatturaPA-Root-Tags (wird danach per defusedxml geparst)
        start_tags = [
            b"<?xml",
            b"<p:FatturaElettronica",
            b"<FatturaElettronica",
            b"<ns2:FatturaElettronica",
            b"<ns3:FatturaElettronica",
        ]
        start = -1
        for tag in start_tags:
            start = der_data.find(tag)
            if start != -1:
                break

        if start != -1:
            end = der_data.rfind(b">") + 1
            if end > start:
                return io.BytesIO(der_data[start:end])

        return None

    return file_path


def get_project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
