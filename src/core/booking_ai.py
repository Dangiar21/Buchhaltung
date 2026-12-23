import asyncio
import logging
import os
import re
import shutil
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from src.core.cache_matcher import SupplierCacheIndex, normalize_cache_lookup
from src.core.config import ConfigManager
from src.core.llm_provider import (
    PROVIDER_PRESETS,
    LLMProvider,
    LLMProviderError,
    QuotaOrLimitError,
    build_llm_provider_from_config,
    call_chat_json,
)
from src.core.privacy import (
    LLM_ALLOWED_FIELDS_LOCAL,
    build_pii_blocklist,
    redact_pii_text,
    sanitize_item_for_llm,
)
from src.core.text_utils import (
    build_cache_context,
    extract_signal_words,
    get_project_root,
    normalize_vat,
    strip_konto_display_name,
)

logger = logging.getLogger(__name__)

# Abwärtskompatibler Export der Allowlist
LLM_ALLOWED_FIELDS: Tuple[str, ...] = LLM_ALLOWED_FIELDS_LOCAL


def build_stage1_schema(valid_konten: Optional[List[str]] = None) -> dict:
    konto_prop: dict = {"type": "string"}
    if valid_konten:
        enum_vals = list(dict.fromkeys(valid_konten + ["???"]))
        konto_prop["enum"] = enum_vals
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "gedankengang": {"type": "string"},
                        "konfidenz": {"type": "integer", "minimum": 1, "maximum": 10},
                        "konto": konto_prop,
                    },
                    "required": ["id", "gedankengang", "konfidenz", "konto"],
                },
            }
        },
        "required": ["items"],
    }


def build_compact_stage1_schema(valid_konten: Optional[List[str]] = None) -> dict:
    """Kompaktes 2-Stufen-Schema OHNE ungenutztes 'gedankengang'-Feld."""
    konto_prop: dict = {"type": "string"}
    if valid_konten:
        enum_vals = list(dict.fromkeys(valid_konten + ["???"]))
        konto_prop["enum"] = enum_vals
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "konfidenz": {"type": "integer", "minimum": 1, "maximum": 10},
                        "konto": konto_prop,
                    },
                    "required": ["id", "konfidenz", "konto"],
                },
            }
        },
        "required": ["items"],
    }


def build_flat_map_schema(batch_len: int, valid_konten: Optional[List[str]] = None) -> dict:
    """Flaches JSON-Objekt {"0": "104 / 810001", ...} für minimalen Token-Output im 1-Stufen-Modus."""
    konto_prop: dict = {"type": "string"}
    if valid_konten:
        konto_prop["enum"] = list(dict.fromkeys(valid_konten + ["???"]))
    keys = [str(i) for i in range(max(0, batch_len))]
    return {
        "type": "object",
        "properties": {k: dict(konto_prop) for k in keys},
        "required": keys,
    }


def build_stage2_schema(valid_konten: Optional[List[str]] = None) -> dict:
    konto_prop: dict = {"type": "string"}
    if valid_konten:
        enum_vals = list(dict.fromkeys(valid_konten + ["???"]))
        konto_prop["enum"] = enum_vals
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "konto": konto_prop,
                    },
                    "required": ["id", "konto"],
                },
            }
        },
        "required": ["items"],
    }


STAGE1_JSON_SCHEMA: dict = build_stage1_schema()
STAGE2_JSON_SCHEMA: dict = build_stage2_schema()


def _parse_konten_entries(kontenplan_text: str) -> List[Dict[str, str]]:
    if not kontenplan_text or not kontenplan_text.strip():
        return []
    try:
        from src.ui.kontenplan_editor import parse_kontenplan

        return parse_kontenplan(kontenplan_text)
    except Exception:
        # Fallback ohne PyQt6-Abhängigkeit (gleiche tolerante Muster wie kontenplan_editor.py)
        entries: List[Dict[str, str]] = []
        header_pattern = re.compile(
            r"^(?:-\s*)?(?:Konto\s+)?(\d[\w./\-]*(?:\s*/\s*[\w./\-]+)*)\s*[:–—-]\s*(.+)$",
            re.IGNORECASE,
        )
        space_pattern = re.compile(
            r"^(?:-\s*)?(?:Konto\s+)?(\d+(?:\s*/\s*[\w.\-]+|\.\d+(?:\.\d+)*)|\d{4,})\s+([A-Za-zÄÖÜäöüß].+)$",
            re.IGNORECASE,
        )
        iso_date_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}\b")
        unit_start_pattern = re.compile(r"^(?:EUR|USD|CHF|KG|STK|PZ|LT|ML|CM|MM|PROZENT)\b", re.IGNORECASE)
        cur = None
        for line in kontenplan_text.splitlines():
            s = line.strip()
            if not s:
                continue
            if s.startswith("(") or iso_date_pattern.match(s):
                if cur:
                    cur["beschreibung"] = (cur["beschreibung"] + " " + s).strip()
                continue
            m = header_pattern.match(s)
            if m:
                if cur:
                    entries.append(cur)
                cur = {"konto": m.group(1).strip(), "name": m.group(2).strip(), "beschreibung": ""}
                continue
            m_sp = space_pattern.match(s)
            if m_sp:
                code = m_sp.group(1).strip()
                name = m_sp.group(2).strip()
                is_year = code.isdigit() and len(code) == 4 and 1900 <= int(code) <= 2099
                if not is_year and not unit_start_pattern.match(name):
                    if cur:
                        entries.append(cur)
                    cur = {"konto": code, "name": name, "beschreibung": ""}
                    continue
            if cur:
                cur["beschreibung"] = (cur["beschreibung"] + " " + s).strip()
        if cur:
            entries.append(cur)
        return entries


def extract_valid_konten(kontenplan_text: str) -> List[str]:
    """Extrahiert alle deduplizierten Kontocodes aus einem Kontenplan-Text."""
    entries = _parse_konten_entries(kontenplan_text)
    codes: List[str] = []
    seen = set()
    for e in entries:
        code = strip_konto_display_name(e.get("konto", ""))
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def _tokenize_for_scoring(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zäöüß0-9]{3,}", (text or "").lower())}


def filter_kontenplan_for_batch(
    kontenplan_text: str,
    chunk: List[Dict[str, Any]],
    max_accounts: int = 35,
) -> Tuple[str, List[str]]:
    """Filtert sehr große Kontenpläne (> max_accounts) auf die Top-Kandidatenkonten vor.

    Bei Kontenplänen <= max_accounts bleibt der Text bit-identisch (optimaler KV-Prefix-Cache!).
    """
    entries = _parse_konten_entries(kontenplan_text)
    if not entries:
        return kontenplan_text, []
    if len(entries) <= max_accounts:
        codes = []
        seen = set()
        for e in entries:
            c = strip_konto_display_name(e.get("konto", ""))
            if c and c not in seen:
                seen.add(c)
                codes.append(c)
        return kontenplan_text, codes

    batch_text = " ".join(
        f"{it.get('Lieferant', '')} {it.get('Beschreibung', '')} {it.get('Desc_Norm', '')} "
        f"{it.get('Rechnung_Kontext', '')} {it.get('Fahrzeugtyp', '')}"
        for it in chunk
    )
    batch_tokens = _tokenize_for_scoring(batch_text)
    batch_signals = extract_signal_words(batch_text)

    scored = []
    for idx, e in enumerate(entries):
        e_text = f"{e.get('konto', '')} {e.get('name', '')} {e.get('beschreibung', '')}"
        e_tokens = _tokenize_for_scoring(e_text)
        e_signals = extract_signal_words(e_text)
        score = len(batch_signals & e_signals) * 6 + len(batch_tokens & e_tokens) * 2
        e_lower = e_text.lower()
        for tok in batch_tokens:
            if len(tok) >= 4 and tok[:5] in e_lower:
                score += 1
        scored.append((score, idx, e))

    scored.sort(key=lambda t: (-t[0], t[1]))
    selected_entries = [e for _, _, e in sorted(scored[:max_accounts], key=lambda t: t[1])]

    lines = []
    valid_codes: List[str] = []
    seen = set()
    for e in selected_entries:
        code = strip_konto_display_name(e.get("konto", ""))
        name = e.get("name", "").strip()
        desc = e.get("beschreibung", "").strip()
        if code and code not in seen:
            seen.add(code)
            valid_codes.append(code)
        block = f"{code} – {name}" if name else code
        if desc:
            block += f"\n{desc}"
        lines.append(block)
    return "\n\n".join(lines), valid_codes


def select_few_shot_examples(
    confirmed_entries: List[Dict[str, Any]],
    chunk: List[Dict[str, Any]],
    max_examples: int = 8,
    *,
    is_er: bool = True,
    strict_cloud: bool = False,
    send_supplier: bool = True,
    blocklist: Optional[Iterable[str]] = None,
) -> str:
    """Wählt relevante bestätigte Cache-Einträge als kompakte, PII-bereinigte Few-Shot-Beispiele."""
    if not confirmed_entries or not chunk:
        return ""

    allow_supplier = bool(is_er and send_supplier)
    chunk_suppliers = {str(it.get("Lieferant", "")).strip().upper() for it in chunk if it.get("Lieferant")}
    chunk_text = " ".join(f"{it.get('Beschreibung', '')} {it.get('Desc_Norm', '')}" for it in chunk)
    chunk_tokens = _tokenize_for_scoring(chunk_text)
    chunk_signals = extract_signal_words(chunk_text)

    scored = []
    for e in confirmed_entries:
        sup = str(e.get("supplier", "")).strip().upper()
        desc = str(e.get("description", "")).strip()
        ctx = str(e.get("context", "")).strip()
        code = strip_konto_display_name(e.get("konto_code", ""))
        if not code:
            continue
        score = 0
        if allow_supplier and sup and sup in chunk_suppliers:
            score += 5
        e_signals = extract_signal_words(desc)
        score += len(chunk_signals & e_signals) * 3
        score += len(chunk_tokens & _tokenize_for_scoring(desc))
        if score > 0:
            scored.append((score, sup, desc, ctx, code))

    if not scored:
        return ""
    scored.sort(key=lambda x: -x[0])

    extra_blocklist = list(blocklist or ())
    if strict_cloud and not allow_supplier:
        extra_blocklist.extend(sup for _, sup, _, _, _ in scored[:max_examples] if sup)
    active_blocklist = build_pii_blocklist(extra_terms=extra_blocklist) if (strict_cloud or blocklist) else []

    lines = ["BESTÄTIGTE REFERENZBEISPIELE:"]
    for _, sup, desc, ctx, code in scored[:max_examples]:
        desc_out = redact_pii_text(desc, active_blocklist) if active_blocklist else desc
        ctx_out = redact_pii_text(ctx, active_blocklist) if (active_blocklist and ctx) else ctx
        if not desc_out:
            continue
        ctx_part = f" [Kontext: {ctx_out}]" if ctx_out else ""
        if allow_supplier and sup:
            sup_out = redact_pii_text(sup, active_blocklist) if active_blocklist else sup
            prefix = f"{sup_out} | " if sup_out else ""
        else:
            prefix = ""
        lines.append(f"- {prefix}{desc_out}{ctx_part} -> {code}")
    return "\n".join(lines) if len(lines) > 1 else ""


def _normalize_konto_against_valid(konto_raw: str, valid_konten: List[str]) -> Optional[str]:
    """Fail-Closed-Firewall: prüft ein LLM-Konto hart gegen den Kontenplan.

    Gibt None zurück, wenn valid_konten leer ist oder der Code nicht eindeutig im Plan existiert.
    """
    raw = str(konto_raw or "").strip().strip("`\"'")
    cleaned = strip_konto_display_name(raw)
    if not cleaned or cleaned == "???":
        return None
    if not valid_konten:
        # Fail-Closed: ohne geparsten Kontenplan niemals ungeprüfte LLM-Konten übernehmen!
        return None
    if cleaned in valid_konten:
        return cleaned

    # Vergleich ohne Leerzeichen (z. B. "104/810001" vs "104 / 810001")
    compact = cleaned.replace(" ", "").upper()
    for v in valid_konten:
        if v.replace(" ", "").upper() == compact:
            return v

    # Eindeutiges Unterkonto (z. B. Modell gab "810001" statt "104 / 810001" zurück)
    matches = [v for v in valid_konten if "/" in v and v.split("/", 1)[1].strip().upper() == cleaned.upper()]
    if len(matches) == 1:
        return matches[0]

    return None


def ensure_konten_template(nutzerdaten_dir: str, base_dir: Optional[str] = None) -> None:
    root = base_dir or get_project_root()
    os.makedirs(nutzerdaten_dir, exist_ok=True)
    for typ in ("ER", "AR"):
        txt_path = os.path.join(nutzerdaten_dir, f"{typ}_Kontenplan.txt")
        if not os.path.exists(txt_path):
            template_path = os.path.join(root, "Systemdaten", "Templates", f"{typ}_Codice_Civile_2424.txt")
            if os.path.exists(template_path):
                shutil.copy2(template_path, txt_path)


def read_kontenplan_text(nutzerdaten_dir: str, is_er: bool = True) -> str:
    typ_prefix = "ER" if is_er else "AR"
    txt_path = os.path.join(nutzerdaten_dir, f"{typ_prefix}_Kontenplan.txt")
    if os.path.exists(txt_path):
        try:
            with open(txt_path, "r", encoding="utf-8") as f:
                return f.read()
        except Exception as e:
            logger.warning("Kontenplan konnte nicht gelesen werden (%s): %s", txt_path, e)
    return ""


def build_system_instruction(
    kontenplan_text: str,
    client_description: str = "",
    client_rechtsform: str = "",
    is_stage2: bool = False,
    is_er: bool = True,
    output_mode: Optional[str] = None,
    blocklist: Optional[Iterable[str]] = None,
) -> str:
    typ_prefix = "ER" if is_er else "AR"
    mode = output_mode or ("stage2" if is_stage2 else "flat")

    safe_desc = redact_pii_text(client_description, blocklist) if (client_description and blocklist) else client_description
    client_lines = []
    if client_rechtsform and client_rechtsform.strip():
        client_lines.append(f"Rechtsform: {client_rechtsform.strip()}")
    if safe_desc and safe_desc.strip():
        client_lines.append(f"Branche/Tätigkeit: {safe_desc.strip()}")
    client_info = ""
    if client_lines:
        client_info = "Informationen zum Kundenunternehmen:\n" + "\n".join(client_lines) + "\n\n"

    instruction = (
        "Du bist ein KI-Buchhalter für den italienischen SDI-Standard (Südtirol, DE & IT).\n"
        "Deine Aufgabe ist es, Rechnungs-Artikel exakt einem vorhandenen FIBU-Konto zuzuordnen.\n\n"
        "SPRACHHINWEIS (DEUTSCH & ITALIENISCH):\n"
        "- Beschreibungen und Kontenpläne können in Deutsch, Italienisch oder gemischt vorliegen.\n"
        "- Analysiere Begriffe in beiden Sprachen gleichwertig.\n\n"
        f"{client_info}"
        f"HINTERGRUND ({typ_prefix}-Kontenplan):\n"
        f"{kontenplan_text or 'Kein Kontenplan hinterlegt.'}\n\n"
        "REGELN FÜR DIE AUSGABE:\n"
        "1. Du erhältst eine Liste von Artikeln im Format: ID: [id] | Eigenschaft: Wert | ...\n"
        "2. Bestimme für JEDEN Artikel das passendste Konto AUSSCHLIESSLICH aus dem obigen Kontenplan.\n"
        "   Erfinde NIEMALS eine Kontonummer. Ist kein Konto passend/klar, gib '???' aus.\n"
        "3. Antworte AUSSCHLIESSLICH mit gültigem, kompaktem JSON ohne Zusatztext oder Begründung.\n"
        "4. Gib nur die exakte Kontonummer an (z. B. '104/810001' oder '104 / 810001'), ohne Bezeichnung.\n"
        "5. Berücksichtige zwingend Branche, Fahrzeugtyp/Kontext sowie MwSt/Natura/Esigibilita_IVA.\n"
    )
    if mode == "two_stage_s1_reasoning":
        instruction += (
            "6. JSON-Format: {\"items\":[{\"id\":\"0\",\"gedankengang\":\"1 kurzer Satz\",\"konfidenz\":9,\"konto\":\"104/810001\"},...]}\n"
            "   (konfidenz = ehrliche Ganzzahl 1-10: 9-10 sehr sicher, 6-8 eher sicher, 1-5 unsicher/'???').\n"
        )
    elif mode == "two_stage_s1":
        instruction += (
            "6. JSON-Format: {\"items\":[{\"id\":\"0\",\"konfidenz\":9,\"konto\":\"104/810001\"},...]}\n"
            "   (konfidenz = ehrliche Ganzzahl 1-10; kein gedankengang!).\n"
        )
    elif mode == "stage2":
        instruction += (
            "6. JSON-Format: {\"0\":\"104/810001\",\"1\":\"104/810002\",...} "
            "(für jede ID das passendste vorhandene Konto oder '???').\n"
        )
    else:
        instruction += (
            "6. JSON-Format: {\"0\":\"104/810001\",\"1\":\"104/810002\",...} "
            "(genau ein Schlüssel pro ID, kein Wrapper-Array, keine Begründung).\n"
        )
    return instruction


def format_items_prompt(
    chunk: List[Dict[str, Any]],
    header: str,
    few_shot_block: str = "",
    *,
    is_er: bool = True,
    strict_cloud: bool = False,
    send_supplier: bool = True,
    blocklist: Optional[Iterable[str]] = None,
) -> str:
    """Baut den Prompt-Text ausschließlich aus sanitizeten Allowlist-Feldern (+ optionalen Few-Shot-Beispielen)."""
    lines = []
    if few_shot_block:
        lines.append(few_shot_block)
        lines.append("")
    lines.append(header)
    for local_idx, item in enumerate(chunk):
        safe_item = sanitize_item_for_llm(
            item,
            is_er=is_er,
            strict_cloud=strict_cloud,
            send_supplier=send_supplier,
            blocklist=blocklist,
        )
        parts = [f"ID: {local_idx}"]
        ctx = str(safe_item.get("Rechnung_Kontext", "")).strip()
        for k, v in safe_item.items():
            val_str = str(v).strip()
            if not val_str:
                continue
            if k == "Rechnung_Kontext":
                parts.append(f"Kontext: {val_str}")
            elif k == "Beschreibung" and ctx and "[KONTEXT:" not in val_str.upper():
                parts.append(f"Beschreibung: {val_str} [Kontext: {ctx}]")
            else:
                parts.append(f"{k}: {val_str}")
        lines.append(" | ".join(parts))
    return "\n".join(lines)


def _normalize_entry_dict(entry: dict) -> dict:
    """Normalisiert kompakte ('k'/'c') und klassische ('konto'/'konfidenz') Antwort-Keys."""
    out = dict(entry)
    if "konto" not in out and "k" in out:
        out["konto"] = out["k"]
    if "konfidenz" not in out and "c" in out:
        out["konfidenz"] = out["c"]
    return out


def _extract_items_list(response_obj: Any) -> List[dict]:
    if isinstance(response_obj, dict):
        if isinstance(response_obj.get("items"), list):
            return [_normalize_entry_dict(x) for x in response_obj["items"] if isinstance(x, dict)]
        out = []
        for k, v in response_obj.items():
            key_s = str(k).strip()
            if key_s.isdigit():
                if isinstance(v, dict):
                    entry = _normalize_entry_dict(v)
                    entry.setdefault("id", key_s)
                    out.append(entry)
                elif isinstance(v, str):
                    out.append({"id": key_s, "konto": v})
        return out
    if isinstance(response_obj, list):
        return [_normalize_entry_dict(x) for x in response_obj if isinstance(x, dict)]
    return []


def _load_runtime_ai_settings(config: Optional[dict] = None) -> dict:
    if config is not None:
        cfg = dict(config)
    else:
        cfg = ConfigManager(os.path.join(get_project_root(), "config.json")).config

    provider_id = str(cfg.get("ai_provider") or "ollama").strip().lower()
    if provider_id not in PROVIDER_PRESETS:
        provider_id = "ollama"
    preset = PROVIDER_PRESETS[provider_id]

    if provider_id == "ollama":
        stage1_model = str(cfg.get("ollama_model_stage1") or "gemma4:26b").strip()
        s2_single = str(cfg.get("ollama_model_stage2") or "").strip()
        stage2_models = [s2_single] if (s2_single and s2_single != stage1_model) else []
        batch_size = max(1, min(50, int(cfg.get("ollama_batch_size", 20))))
        stage2_batch_size = max(1, min(batch_size, 15))
        fast_json = bool(cfg.get("ollama_fast_json", True))
        include_reasoning = False
        send_supplier = True
        privacy_confirmed = True
        waterfall_enabled = bool(stage2_models)
    else:
        stage1_model = str(cfg.get("api_model_stage1") or preset.get("default_model") or "").strip()
        waterfall_enabled = bool(cfg.get("api_waterfall_enabled", True))
        raw_wf = cfg.get("api_stage2_waterfall")
        if isinstance(raw_wf, str):
            wf_list = [m.strip() for m in raw_wf.split(",") if m.strip()]
        elif isinstance(raw_wf, (list, tuple)):
            wf_list = [str(m).strip() for m in raw_wf if str(m).strip()]
        else:
            wf_list = ["gemini-4-hydrogen", "gemini-helium", "gemini-3.8-flash", "gemini-3.6-flash"]
        legacy_s2 = str(cfg.get("api_model_stage2") or "").strip()
        if waterfall_enabled:
            stage2_models = [m for m in dict.fromkeys(wf_list) if m and m != stage1_model]
            if not stage2_models and legacy_s2 and legacy_s2 != stage1_model:
                stage2_models = [legacy_s2]
        else:
            stage2_models = [legacy_s2] if (legacy_s2 and legacy_s2 != stage1_model) else []
        batch_size = max(1, min(50, int(cfg.get("api_batch_size", 25))))
        stage2_batch_size = max(1, min(50, int(cfg.get("api_stage2_batch_size", 25))))
        fast_json = True
        include_reasoning = bool(cfg.get("api_include_reasoning", True)) and bool(stage2_models)
        send_supplier = bool(cfg.get("api_send_supplier_name", False))
        privacy_confirmed = bool(cfg.get("api_privacy_confirmed", False))

    return {
        "provider_id": provider_id,
        "provider_label": str(preset.get("label") or provider_id),
        "stage1_model": stage1_model,
        "stage2_model": stage2_models[0] if stage2_models else "",
        "stage2_models": stage2_models,
        "waterfall_enabled": waterfall_enabled,
        "include_reasoning": include_reasoning,
        "confidence_threshold": max(1, min(10, int(cfg.get("confidence_threshold", 8)))),
        "batch_size": batch_size,
        "stage2_batch_size": stage2_batch_size,
        "fast_json": fast_json,
        "send_supplier": send_supplier,
        "privacy_confirmed": privacy_confirmed,
        "config": cfg,
    }


def _format_eta(seconds_left: float) -> str:
    secs = max(0, int(round(seconds_left)))
    if secs >= 60:
        return f"{secs // 60} Min. {secs % 60} s"
    return f"{secs} s"


async def async_classify_items_with_ai(
    items_to_classify: List[Dict[str, Any]],
    client_name: str,
    nutzerdaten_dir: str,
    db=None,
    provider: Optional[LLMProvider] = None,
    is_er: bool = True,
    client_description: str = "",
    client_rechtsform: str = "",
    config: Optional[dict] = None,
    cancel_event: Optional[threading.Event] = None,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> Dict[str, str]:
    """Klassifiziert unbekannte Artikel via lokalem Ollama oder optionaler Cloud-API.

    Sicherheitsgarantien:
    - Fail-Closed-Firewall: ohne geparsten Kontenplan oder bei ungültigen Konten wird nichts übernommen.
    - Strikte Datenminimierung & PII-Redaktion (bei AR wird "Lieferant" niemals übertragen!).
    - Flaches JSON ohne 'gedankengang' + KV-Prefix-Cache-Erhalt durch einmalige Vorfilterung.
    """
    if not items_to_classify:
        return {}

    settings = _load_runtime_ai_settings(config)
    stage1_model = settings["stage1_model"]
    stage2_models = list(settings["stage2_models"])
    stage2_batch_size = settings["stage2_batch_size"]
    include_reasoning = settings["include_reasoning"]
    threshold = settings["confidence_threshold"]
    batch_size = settings["batch_size"]
    fast_json = settings["fast_json"]
    send_supplier = settings["send_supplier"]
    use_two_stage = bool(stage2_models)

    cache_lookup: Dict[Tuple[str, str, str], dict] = {}
    confirmed_examples: List[dict] = []
    client_data: Optional[dict] = None
    if db is not None and client_name:
        cache_lookup = normalize_cache_lookup(db.get_cache_lookup(client_name))
        if hasattr(db, "get_confirmed_cache_examples"):
            confirmed_examples = db.get_confirmed_cache_examples(client_name, limit=60)
        if hasattr(db, "get_client"):
            client_data = db.get_client(client_name)
    cache_index = SupplierCacheIndex(cache_lookup)

    results: Dict[str, str] = {}
    meta_by_id: Dict[str, dict] = {}
    items_for_llm: List[Dict[str, Any]] = []

    # 1. Cache-Prüfung (exakt, Artikelcode, P.IVA/Name & bestätigtes Fuzzy)
    for item in items_to_classify:
        supplier = str(item.get("_cache_supplier") or item.get("Lieferant") or "Unbekannt").strip().upper()
        desc = str(item.get("Desc_Norm") or item.get("Beschreibung") or "").strip().upper()
        raw_ctx = str(item.get("Rechnung_Kontext") or "").strip().upper()
        cache_ctx = build_cache_context(raw_ctx, natura=item.get("Natura", ""), is_er=is_er)
        supplier_vat = normalize_vat(str(item.get("_supplier_vat") or item.get("Liefer ID") or ""))
        artikelcode = str(item.get("Artikelcode") or "").strip().upper()
        cache_key = (supplier, desc, cache_ctx)

        if cache_key in cache_lookup:
            results[item["id"]] = strip_konto_display_name(cache_lookup[cache_key]["value"])
        else:
            fuzzy_hit = cache_index.match(
                supplier,
                desc,
                required_context=cache_ctx,
                supplier_vat=supplier_vat,
                artikelcode=artikelcode,
                confirmed_only_fuzzy=True,
            )
            if fuzzy_hit:
                konto_code = strip_konto_display_name(fuzzy_hit["value"])
                results[item["id"]] = konto_code
                cache_lookup[cache_key] = fuzzy_hit
                cache_index.add(
                    supplier,
                    desc,
                    cache_ctx,
                    fuzzy_hit,
                    supplier_vat=supplier_vat,
                    artikelcode=artikelcode,
                )
            else:
                copy_item = dict(item)
                copy_item["_cache_tuple"] = cache_key
                copy_item["_supplier_vat"] = supplier_vat
                copy_item["_artikelcode"] = artikelcode
                items_for_llm.append(copy_item)

    if not items_for_llm:
        logger.info("Alle %d Positionen waren bereits im Cache!", len(items_to_classify))
        return results

    # 2. Fail-Closed Kontenplan-Prüfung VOR jedem KI-Aufruf
    full_kontenplan_text = read_kontenplan_text(nutzerdaten_dir, is_er=is_er)
    full_valid_konten = extract_valid_konten(full_kontenplan_text)
    if not full_valid_konten:
        logger.error(
            "[KI abgebrochen] Kontenplan (%s) enthält 0 erkennbare Konten. "
            "Zur Vermeidung erfundener Konten wird keine KI-Zuordnung durchgeführt.",
            "ER" if is_er else "AR",
        )
        return results

    # 3. Provider initialisieren & Datenschutz-Gate prüfen
    active_provider = provider or build_llm_provider_from_config(settings["config"], model_override=stage1_model)
    is_cloud = bool(getattr(active_provider, "is_cloud", False))

    if is_cloud and not settings["privacy_confirmed"]:
        if provider is None or settings["config"].get("api_privacy_confirmed") is False:
            logger.warning(
                "[KI übersprungen] Cloud-API ist gewählt, aber der Datenschutz-Hinweis in den Einstellungen "
                "wurde noch nicht bestätigt."
            )
            return results

    ok, msg = active_provider.check_health(required_model=stage1_model)
    if not ok:
        logger.warning("[KI übersprungen] %s", msg)
        return results

    # 4. PII-Sperrliste (Mandantenname, P.IVA, CF, IBAN, SDI) nur lokal für Redaktion!
    pii_blocklist = build_pii_blocklist(client_name=client_name, client_data=client_data)

    # 5. Kontenplan vorbereiten:
    #    - Cloud-API: IMMER vollständiger Kontenplan (kein blindes Wegfiltern!)
    #    - Ollama: vollständig bis 60 Konten; >60 EINMAL pro Lauf vorfiltern (erhält KV-Prefix-Cache!)
    if is_cloud or len(full_valid_konten) <= 60:
        plan_text_s1 = full_kontenplan_text
        valid_konten_s1 = full_valid_konten
    else:
        plan_text_s1, valid_konten_s1 = filter_kontenplan_for_batch(
            full_kontenplan_text, items_for_llm, max_accounts=60
        )

    if use_two_stage:
        s1_output_mode = "two_stage_s1_reasoning" if (include_reasoning and is_cloud) else "two_stage_s1"
    else:
        s1_output_mode = "flat"
    sys_prompt_s1 = build_system_instruction(
        kontenplan_text=plan_text_s1,
        client_description=client_description,
        client_rechtsform=client_rechtsform,
        is_stage2=False,
        is_er=is_er,
        output_mode=s1_output_mode,
        blocklist=pii_blocklist if is_cloud else None,
    )

    chunks_s1 = [items_for_llm[i : i + batch_size] for i in range(0, len(items_for_llm), batch_size)]
    sem = asyncio.Semaphore(1)
    uncertain_items: List[Dict[str, Any]] = []
    mode_label = "Cloud-API" if is_cloud else "lokal"

    logger.info(
        "Analysiere %d neue Positionen (%s: %s, %d Batch(es) à max. %d, %d Konten)...",
        len(items_for_llm),
        mode_label,
        stage1_model,
        len(chunks_s1),
        batch_size,
        len(valid_konten_s1),
    )

    async with active_provider:
        elapsed_total = 0.0
        for idx, chunk in enumerate(chunks_s1):
            if cancel_event and cancel_event.is_set():
                break

            if fast_json:
                stage1_schema = None
            elif use_two_stage:
                stage1_schema = build_compact_stage1_schema(valid_konten_s1)
            else:
                stage1_schema = build_flat_map_schema(len(chunk), valid_konten_s1)

            if use_two_stage:
                max_out_tokens = (
                    max(512, len(chunk) * 90 + 128)
                    if (include_reasoning and is_cloud)
                    else max(256, len(chunk) * 48 + 64)
                )
            else:
                max_out_tokens = max(160, len(chunk) * 24 + 64)
            few_shot = select_few_shot_examples(
                confirmed_examples,
                chunk,
                max_examples=8,
                is_er=is_er,
                strict_cloud=is_cloud,
                send_supplier=send_supplier,
                blocklist=pii_blocklist if is_cloud else None,
            )
            user_prompt = format_items_prompt(
                chunk,
                "Bitte klassifiziere folgende Rechnungspositionen (DE/IT):",
                few_shot_block=few_shot,
                is_er=is_er,
                strict_cloud=is_cloud,
                send_supplier=send_supplier,
                blocklist=pii_blocklist if is_cloud else None,
            )

            t0 = time.perf_counter()
            async with sem:
                try:
                    response_obj = await call_chat_json(
                        active_provider,
                        system_prompt=sys_prompt_s1,
                        user_prompt=user_prompt,
                        json_schema=stage1_schema,
                        model=stage1_model,
                        temperature=0.1,
                        max_output_tokens=max_out_tokens,
                    )
                except LLMProviderError as e:
                    logger.error("KI-Fehler (Stufe 1 Batch %d/%d): %s", idx + 1, len(chunks_s1), e)
                    continue
            dt = time.perf_counter() - t0
            elapsed_total += dt

            solved_indices = set()
            rejected_hallucinations = 0
            for entry in _extract_items_list(response_obj):
                local_id = str(entry.get("id", "")).strip()
                if not local_id.isdigit():
                    continue
                local_idx = int(local_id)
                if not (0 <= local_idx < len(chunk)):
                    continue
                raw_konto = str(entry.get("konto", "")).strip()
                normalized_konto = _normalize_konto_against_valid(raw_konto, valid_konten_s1)
                if not normalized_konto:
                    if raw_konto and raw_konto != "???":
                        rejected_hallucinations += 1
                        logger.warning(
                            "Halluziniertes/ungültiges Konto '%s' verworfen (nicht im Kontenplan).", raw_konto
                        )
                    continue
                try:
                    conf = int(entry.get("konfidenz", 0))
                except (ValueError, TypeError):
                    conf = 0

                global_id = chunk[local_idx]["id"]
                if use_two_stage and conf < threshold:
                    continue

                results[global_id] = normalized_konto
                meta_by_id[global_id] = {
                    "model_name": stage1_model,
                    "confidence": conf if conf > 0 else None,
                }
                solved_indices.add(local_idx)

            for local_idx, item in enumerate(chunk):
                if local_idx not in solved_indices and use_two_stage:
                    uncertain_items.append(item)

            remaining = len(chunks_s1) - (idx + 1)
            eta_info = ""
            if remaining > 0:
                avg = elapsed_total / (idx + 1)
                eta_info = f" | ETA: ca. {_format_eta(avg * remaining)}"
            hall_info = f" ({rejected_hallucinations} ungültige verworfen)" if rejected_hallucinations else ""
            logger.info(
                "<- Stufe 1 Batch %d/%d fertig (%.1fs): %d/%d zugeordnet%s%s",
                idx + 1,
                len(chunks_s1),
                dt,
                len(solved_indices),
                len(chunk),
                hall_info,
                eta_info,
            )

            pct = 20 + int(((idx + 1) / len(chunks_s1)) * (45 if use_two_stage else 70))
            if progress_callback:
                progress_callback(pct)
            else:
                logger.info("[PROGRESS:%d]", pct)

        # Optionale Stufe 2 (Wasserfall über stage2_models mit sofortigem Quoten-Failover)
        s1_solved_count = sum(1 for item in items_for_llm if item["id"] in results)
        s2_solved_count = 0
        s2_used_models: List[str] = []
        if use_two_stage and uncertain_items and not (cancel_event and cancel_event.is_set()):
            logger.info(
                "Stufe 1 beendet: %d/%d Positionen direkt gelöst (Konfidenz >= %d/10), %d für Stufe 2 vorgemerkt.",
                s1_solved_count,
                len(items_for_llm),
                threshold,
                len(uncertain_items),
            )
            # Bei lokalem Ollama vorher Health-Check auf dem Zielmodell; bei Cloud direkt Wasserfall-Failover!
            available_s2 = list(stage2_models)
            if not is_cloud:
                s2_ok, s2_msg = active_provider.check_health(required_model=available_s2[0])
                if not s2_ok:
                    logger.warning("[Stufe 2 übersprungen] %s", s2_msg)
                    available_s2 = []

            if available_s2:
                s2_batch_sz = max(1, min(stage2_batch_size, 50))
                chunks_s2 = [
                    uncertain_items[i : i + s2_batch_sz]
                    for i in range(0, len(uncertain_items), s2_batch_sz)
                ]
                sys_prompt_s2 = build_system_instruction(
                    kontenplan_text=plan_text_s1,
                    client_description=client_description,
                    client_rechtsform=client_rechtsform,
                    is_stage2=True,
                    is_er=is_er,
                    output_mode="stage2",
                    blocklist=pii_blocklist if is_cloud else None,
                )
                logger.info(
                    "Stufe 2 Wasserfall (%s): prüfe %d unsichere Fälle in %d Batch(es) à max. %d...",
                    " -> ".join(available_s2),
                    len(uncertain_items),
                    len(chunks_s2),
                    s2_batch_sz,
                )

                active_wf_idx = 0
                exhausted_all = False
                for idx, chunk in enumerate(chunks_s2):
                    if exhausted_all or (cancel_event and cancel_event.is_set()):
                        break
                    stage2_schema = None if fast_json else build_flat_map_schema(len(chunk), valid_konten_s1)
                    max_out_s2 = max(512, len(chunk) * 40 + 256) if is_cloud else max(192, len(chunk) * 28 + 64)
                    few_shot = select_few_shot_examples(
                        confirmed_examples,
                        chunk,
                        max_examples=8,
                        is_er=is_er,
                        strict_cloud=is_cloud,
                        send_supplier=send_supplier,
                        blocklist=pii_blocklist if is_cloud else None,
                    )
                    user_prompt = format_items_prompt(
                        chunk,
                        "Bitte analysiere folgende schwierige Rechnungspositionen (DE/IT):",
                        few_shot_block=few_shot,
                        is_er=is_er,
                        strict_cloud=is_cloud,
                        send_supplier=send_supplier,
                        blocklist=pii_blocklist if is_cloud else None,
                    )

                    response_obj = None
                    used_model = ""
                    t0_s2 = time.perf_counter()
                    while active_wf_idx < len(available_s2):
                        candidate_model = available_s2[active_wf_idx]
                        async with sem:
                            try:
                                response_obj = await call_chat_json(
                                    active_provider,
                                    system_prompt=sys_prompt_s2,
                                    user_prompt=user_prompt,
                                    json_schema=stage2_schema,
                                    model=candidate_model,
                                    temperature=0.1,
                                    max_output_tokens=max_out_s2,
                                    raise_on_quota_fast=is_cloud,
                                )
                                used_model = candidate_model
                                break
                            except QuotaOrLimitError as e:
                                next_idx = active_wf_idx + 1
                                if next_idx < len(available_s2):
                                    logger.warning(
                                        "[Wasserfall] %s erschöpft/nicht verfügbar (HTTP %d) -> wechsle zu %s",
                                        candidate_model,
                                        e.status_code,
                                        available_s2[next_idx],
                                    )
                                    active_wf_idx = next_idx
                                    continue
                                logger.error(
                                    "[Wasserfall] Alle Stufe-2-Modelle sind erschöpft/nicht verfügbar: %s", e
                                )
                                exhausted_all = True
                                break
                            except LLMProviderError as e:
                                logger.error(
                                    "KI-Fehler (Stufe 2 Batch %d/%d, %s): %s",
                                    idx + 1,
                                    len(chunks_s2),
                                    candidate_model,
                                    e,
                                )
                                break
                    dt_s2 = time.perf_counter() - t0_s2

                    if response_obj is not None and used_model:
                        if used_model not in s2_used_models:
                            s2_used_models.append(used_model)
                        solved = 0
                        for entry in _extract_items_list(response_obj):
                            local_id = str(entry.get("id", "")).strip()
                            if not local_id.isdigit():
                                continue
                            local_idx = int(local_id)
                            if not (0 <= local_idx < len(chunk)):
                                continue
                            raw_konto = str(entry.get("konto", "")).strip()
                            normalized_konto = _normalize_konto_against_valid(raw_konto, valid_konten_s1)
                            if not normalized_konto:
                                if raw_konto and raw_konto != "???":
                                    logger.warning("Stufe 2 (%s): ungültiges Konto '%s' verworfen.", used_model, raw_konto)
                                continue
                            global_id = chunk[local_idx]["id"]
                            results[global_id] = normalized_konto
                            meta_by_id[global_id] = {
                                "model_name": used_model,
                                "confidence": None,
                            }
                            solved += 1
                            s2_solved_count += 1
                        logger.info(
                            "<- Stufe 2 Batch %d/%d fertig (%.1fs, %s): %d/%d zugeordnet.",
                            idx + 1,
                            len(chunks_s2),
                            dt_s2,
                            used_model,
                            solved,
                            len(chunk),
                        )

                    pct = 65 + int(((idx + 1) / len(chunks_s2)) * 25)
                    if progress_callback:
                        progress_callback(pct)
                    else:
                        logger.info("[PROGRESS:%d]", pct)

    if db is not None and client_name:
        new_db_entries = []
        for item in items_for_llm:
            gid = item["id"]
            if gid in results:
                supplier, desc, ctx = item["_cache_tuple"]
                meta = meta_by_id.get(gid, {})
                new_db_entries.append(
                    {
                        "supplier": supplier,
                        "supplier_vat": item.get("_supplier_vat", ""),
                        "artikelcode": item.get("_artikelcode", ""),
                        "description": desc,
                        "context": ctx,
                        "konto_code": results[gid],
                        "confirmed": False,
                        "source": "ki",
                        "model_name": meta.get("model_name", stage1_model),
                        "confidence": meta.get("confidence"),
                    }
                )
        if new_db_entries:
            saved = db.upsert_cache_batch(client_name, new_db_entries)
            s2_summary = f" / {', '.join(s2_used_models)}" if s2_used_models else ""
            audit_details = (
                f"{saved} neue Vorschläge ({'ER' if is_er else 'AR'}) – "
                f"Stufe 1: {s1_solved_count} ({stage1_model})"
                + (f", Stufe 2: {s2_solved_count}{s2_summary}" if use_two_stage else "")
                + f" [{settings['provider_id']}]"
            )
            db.log_audit(
                action="ai_classification_saved",
                details=audit_details,
                client_name=client_name,
            )
            logger.info("SQLite-Cache aktualisiert (%d neue KI-Vorschläge).", saved)

    return results


def classify_items_sync(
    items_to_classify: List[Dict[str, Any]],
    client_name: str,
    nutzerdaten_dir: str,
    db=None,
    provider: Optional[LLMProvider] = None,
    is_er: bool = True,
    client_description: str = "",
    client_rechtsform: str = "",
    config: Optional[dict] = None,
    cancel_event: Optional[threading.Event] = None,
    progress_callback: Optional[Callable[[int], None]] = None,
) -> Dict[str, str]:
    """Synchroner Wrapper für async_classify_items_with_ai."""
    return asyncio.run(
        async_classify_items_with_ai(
            items_to_classify=items_to_classify,
            client_name=client_name,
            nutzerdaten_dir=nutzerdaten_dir,
            db=db,
            provider=provider,
            is_er=is_er,
            client_description=client_description,
            client_rechtsform=client_rechtsform,
            config=config,
            cancel_event=cancel_event,
            progress_callback=progress_callback,
        )
    )
