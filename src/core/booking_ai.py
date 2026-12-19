import asyncio
import logging
import os
import re
import shutil
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.cache_matcher import SupplierCacheIndex, normalize_cache_lookup
from src.core.config import ConfigManager
from src.core.llm_provider import LLMProvider, LLMProviderError, build_ollama_provider_from_config
from src.core.text_utils import (
    build_cache_context,
    extract_signal_words,
    get_project_root,
    normalize_vat,
    strip_konto_display_name,
)

logger = logging.getLogger(__name__)

# Strenge Datenschutz-Allowlist: NUR diese Felder dürfen jemals an das LLM gehen.
# NICHT erlaubt: Kunde, Kunden ID, Liefer ID, Rechnungsnummer, Datum, Kennzeichen (Targa),
# Einzelpreis, Gesamtpreis, Menge, Dateiname, Zahlungs_IBAN.
LLM_ALLOWED_FIELDS: Tuple[str, ...] = (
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
        # Fallback ohne PyQt6-Abhängigkeit
        entries: List[Dict[str, str]] = []
        pattern = re.compile(r"^(?:-\s*)?(?:Konto\s+)?(\d+(?:\s*/\s*[\w]+)?)\s*[:–-]\s*(.+)$", re.IGNORECASE)
        cur = None
        for line in kontenplan_text.splitlines():
            s = line.strip()
            if not s:
                continue
            m = pattern.match(s)
            if m:
                if cur:
                    entries.append(cur)
                cur = {"konto": m.group(1).strip(), "name": m.group(2).strip(), "beschreibung": ""}
            elif cur:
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
    """Filtert große Kontenpläne (> max_accounts) pro Batch auf die Top-Kandidatenkonten vor.

    Bei kleinen Kontenplänen (<= max_accounts) bleibt der Text bit-identisch (optimaler KV-Prefix-Cache!).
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

    # Suchbegriffe & Signalwörter des gesamten Batches sammeln
    batch_text = " ".join(
        f"{it.get('Lieferant', '')} {it.get('Beschreibung', '')} {it.get('Desc_Norm', '')} {it.get('Rechnung_Kontext', '')} {it.get('Fahrzeugtyp', '')}"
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
        # Teilstring-Bonus für kurze wichtige Wortstämme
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
) -> str:
    """Wählt relevante bestätigte Cache-Einträge als kompakte Few-Shot-Beispiele für den Prompt."""
    if not confirmed_entries or not chunk:
        return ""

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
        if sup and sup in chunk_suppliers:
            score += 5
        e_signals = extract_signal_words(desc)
        score += len(chunk_signals & e_signals) * 3
        score += len(chunk_tokens & _tokenize_for_scoring(desc))
        if score > 0:
            scored.append((score, sup, desc, ctx, code))

    if not scored:
        return ""
    scored.sort(key=lambda x: -x[0])
    lines = ["BESTÄTIGTE REFERENZBEISPIELE DIESES MANDANTEN:"]
    for _, sup, desc, ctx, code in scored[:max_examples]:
        ctx_part = f" [Kontext: {ctx}]" if ctx else ""
        lines.append(f"- {sup} | {desc}{ctx_part} -> {code}")
    return "\n".join(lines)


def _normalize_konto_against_valid(konto_raw: str, valid_konten: List[str]) -> Optional[str]:
    """Prüft ein LLM-Konto hart gegen den Kontenplan und normalisiert eindeutige Unterkonten."""
    cleaned = strip_konto_display_name(konto_raw)
    if not cleaned or cleaned == "???":
        return None
    if not valid_konten:
        return cleaned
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


def sanitize_item_for_llm(item: Dict[str, Any]) -> Dict[str, Any]:
    """Filtert ein Positions-Dict strikt auf die Datenschutz-Allowlist."""
    sanitized: Dict[str, Any] = {}
    for field in LLM_ALLOWED_FIELDS:
        if field in item and item[field] is not None and str(item[field]).strip() != "":
            sanitized[field] = item[field]
    return sanitized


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
    return "Kein Kontenplan hinterlegt."


def build_system_instruction(
    kontenplan_text: str,
    client_description: str = "",
    client_rechtsform: str = "",
    is_stage2: bool = False,
    is_er: bool = True,
) -> str:
    typ_prefix = "ER" if is_er else "AR"
    client_lines = []
    if client_rechtsform and client_rechtsform.strip():
        client_lines.append(f"Rechtsform: {client_rechtsform.strip()}")
    if client_description and client_description.strip():
        client_lines.append(f"Branche/Tätigkeit: {client_description.strip()}")
    client_info = ""
    if client_lines:
        client_info = "Informationen zum Kundenunternehmen:\n" + "\n".join(client_lines) + "\n\n"

    instruction = (
        "Du bist ein lokaler KI-Buchhalter für den italienischen SDI-Standard (Südtirol, DE & IT).\n"
        "Deine Aufgabe ist es, Rechnungs-Artikel einem passenden FIBU-Konto zuzuordnen.\n\n"
        "SPRACHHINWEIS (DEUTSCH & ITALIENISCH):\n"
        "- Beschreibungen, Lieferanten und Kontenpläne können in Deutsch, Italienisch oder gemischt vorliegen.\n"
        "- Analysiere Begriffe in beiden Sprachen gleichwertig.\n\n"
        f"{client_info}"
        f"HINTERGRUND ({typ_prefix}-Kontenplan):\n"
        f"{kontenplan_text or 'Kein Kontenplan hinterlegt.'}\n\n"
        "REGELN FÜR DIE AUSGABE:\n"
        "1. Du erhältst eine Liste von Artikeln im Format: ID: [id] | Eigenschaft: Wert | ...\n"
        "2. Bestimme für JEDEN Artikel das passendste Konto AUSSCHLIESSLICH aus dem obigen Kontenplan.\n"
        "3. Antworte AUSSCHLIESSLICH mit dem geforderten JSON-Schema.\n"
        "4. Gib nur die exakte Kontonummer aus dem Kontenplan an (z. B. '100 / 801001'), ohne Bezeichnung.\n"
        "5. Berücksichtige zwingend Branche, Lieferant, Fahrzeugtyp/Kontext sowie MwSt/Natura/Esigibilita_IVA.\n"
    )
    if not is_stage2:
        instruction += (
            "6. Für jeden Artikel im Array 'items': 'id' (String), 'gedankengang' (1 kurzer Satz), "
            "'konfidenz' (Ganzzahl 1-10) und 'konto' (exakte Kontonummer oder '???' falls völlig unklar).\n"
        )
    else:
        instruction += (
            "6. Für jeden Artikel im Array 'items': 'id' (String) und 'konto' (exakte Kontonummer). "
            "Wähle das wahrscheinlichste vorhandene Konto.\n"
        )
    return instruction


def format_items_prompt(chunk: List[Dict[str, Any]], header: str, few_shot_block: str = "") -> str:
    """Baut den Prompt-Text ausschließlich aus sanitizeten Allowlist-Feldern (+ optionalen Few-Shot-Beispielen)."""
    lines = []
    if few_shot_block:
        lines.append(few_shot_block)
        lines.append("")
    lines.append(header)
    for local_idx, item in enumerate(chunk):
        safe_item = sanitize_item_for_llm(item)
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


def _extract_items_list(response_obj: Any) -> List[dict]:
    if isinstance(response_obj, dict):
        if isinstance(response_obj.get("items"), list):
            return [x for x in response_obj["items"] if isinstance(x, dict)]
        out = []
        for k, v in response_obj.items():
            if str(k).isdigit():
                if isinstance(v, dict):
                    entry = dict(v)
                    entry.setdefault("id", str(k))
                    out.append(entry)
                elif isinstance(v, str):
                    out.append({"id": str(k), "konto": v})
        return out
    if isinstance(response_obj, list):
        return [x for x in response_obj if isinstance(x, dict)]
    return []


def _load_runtime_ai_settings(config: Optional[dict] = None) -> dict:
    if config is not None:
        cfg = dict(config)
    else:
        cfg = ConfigManager(os.path.join(get_project_root(), "config.json")).config
    return {
        "stage1_model": str(cfg.get("ollama_model_stage1") or "gemma4:26b").strip(),
        "stage2_model": str(cfg.get("ollama_model_stage2") or "").strip(),
        "confidence_threshold": max(1, min(10, int(cfg.get("confidence_threshold", 8)))),
        "batch_size": max(1, min(30, int(cfg.get("ollama_batch_size", 8)))),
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
    """Klassifiziert unbekannte Artikel lokal via Ollama (enum-Schema, Vorfilterung, Few-Shot, ETA)."""
    if not items_to_classify:
        return {}

    settings = _load_runtime_ai_settings(config)
    stage1_model = settings["stage1_model"]
    stage2_model = settings["stage2_model"]
    threshold = settings["confidence_threshold"]
    batch_size = settings["batch_size"]
    use_two_stage = bool(stage2_model and stage2_model != stage1_model)

    cache_lookup: Dict[Tuple[str, str, str], dict] = {}
    confirmed_examples: List[dict] = []
    if db is not None and client_name:
        cache_lookup = normalize_cache_lookup(db.get_cache_lookup(client_name))
        if hasattr(db, "get_confirmed_cache_examples"):
            confirmed_examples = db.get_confirmed_cache_examples(client_name, limit=60)
    cache_index = SupplierCacheIndex(cache_lookup)

    results: Dict[str, str] = {}
    meta_by_id: Dict[str, dict] = {}
    items_for_llm: List[Dict[str, Any]] = []

    # 1. Cache-Prüfung (exakt, Artikelcode, P.IVA/Name & bestätigtes Fuzzy)
    for item in items_to_classify:
        supplier = str(item.get("Lieferant", "Unbekannt") or "Unbekannt").strip().upper()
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

    active_provider = provider or build_ollama_provider_from_config(settings["config"], model_override=stage1_model)

    ok, msg = active_provider.check_health(required_model=stage1_model)
    if not ok:
        logger.warning("[KI übersprungen] %s", msg)
        return results

    full_kontenplan_text = read_kontenplan_text(nutzerdaten_dir, is_er=is_er)
    chunks_s1 = [items_for_llm[i : i + batch_size] for i in range(0, len(items_for_llm), batch_size)]
    sem = asyncio.Semaphore(1)
    uncertain_items: List[Dict[str, Any]] = []

    logger.info(
        "Analysiere %d neue Positionen lokal mit Ollama (%s, %d Batch(es) à max. %d)...",
        len(items_for_llm),
        stage1_model,
        len(chunks_s1),
        batch_size,
    )

    async with active_provider:
        elapsed_total = 0.0
        for idx, chunk in enumerate(chunks_s1):
            if cancel_event and cancel_event.is_set():
                break

            filtered_text, valid_konten = filter_kontenplan_for_batch(full_kontenplan_text, chunk, max_accounts=35)
            sys_prompt_s1 = build_system_instruction(
                kontenplan_text=filtered_text,
                client_description=client_description,
                client_rechtsform=client_rechtsform,
                is_stage2=False,
                is_er=is_er,
            )
            stage1_schema = build_stage1_schema(valid_konten)
            few_shot = select_few_shot_examples(confirmed_examples, chunk, max_examples=8)
            user_prompt = format_items_prompt(
                chunk,
                "Bitte klassifiziere folgende Rechnungspositionen (DE/IT):",
                few_shot_block=few_shot,
            )

            t0 = time.perf_counter()
            async with sem:
                try:
                    response_obj = await active_provider.chat_json(
                        system_prompt=sys_prompt_s1,
                        user_prompt=user_prompt,
                        json_schema=stage1_schema,
                        model=stage1_model,
                        temperature=0.1,
                    )
                except LLMProviderError as e:
                    logger.error("Lokaler KI-Fehler (Stufe 1 Batch %d/%d): %s", idx + 1, len(chunks_s1), e)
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
                normalized_konto = _normalize_konto_against_valid(raw_konto, valid_konten)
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

        # Optionale Stufe 2
        if use_two_stage and uncertain_items and not (cancel_event and cancel_event.is_set()):
            s2_ok, s2_msg = active_provider.check_health(required_model=stage2_model)
            if not s2_ok:
                logger.warning("[Stufe 2 übersprungen] %s", s2_msg)
            else:
                s2_batch_size = max(1, min(batch_size, 6))
                chunks_s2 = [uncertain_items[i : i + s2_batch_size] for i in range(0, len(uncertain_items), s2_batch_size)]
                logger.info("Stufe 2 (%s): prüfe %d unsichere Fälle...", stage2_model, len(uncertain_items))

                for idx, chunk in enumerate(chunks_s2):
                    if cancel_event and cancel_event.is_set():
                        break
                    filtered_text, valid_konten = filter_kontenplan_for_batch(full_kontenplan_text, chunk, max_accounts=35)
                    sys_prompt_s2 = build_system_instruction(
                        kontenplan_text=filtered_text,
                        client_description=client_description,
                        client_rechtsform=client_rechtsform,
                        is_stage2=True,
                        is_er=is_er,
                    )
                    stage2_schema = build_stage2_schema(valid_konten)
                    few_shot = select_few_shot_examples(confirmed_examples, chunk, max_examples=8)
                    user_prompt = format_items_prompt(
                        chunk,
                        "Bitte analysiere folgende schwierige Rechnungspositionen (DE/IT):",
                        few_shot_block=few_shot,
                    )
                    async with sem:
                        try:
                            response_obj = await active_provider.chat_json(
                                system_prompt=sys_prompt_s2,
                                user_prompt=user_prompt,
                                json_schema=stage2_schema,
                                model=stage2_model,
                                temperature=0.1,
                            )
                        except LLMProviderError as e:
                            logger.error("Lokaler KI-Fehler (Stufe 2 Batch %d/%d): %s", idx + 1, len(chunks_s2), e)
                            continue

                        solved = 0
                        for entry in _extract_items_list(response_obj):
                            local_id = str(entry.get("id", "")).strip()
                            if not local_id.isdigit():
                                continue
                            local_idx = int(local_id)
                            if not (0 <= local_idx < len(chunk)):
                                continue
                            raw_konto = str(entry.get("konto", "")).strip()
                            normalized_konto = _normalize_konto_against_valid(raw_konto, valid_konten)
                            if not normalized_konto:
                                if raw_konto and raw_konto != "???":
                                    logger.warning("Stufe 2: ungültiges Konto '%s' verworfen.", raw_konto)
                                continue
                            global_id = chunk[local_idx]["id"]
                            results[global_id] = normalized_konto
                            meta_by_id[global_id] = {
                                "model_name": stage2_model,
                                "confidence": None,
                            }
                            solved += 1
                        logger.info(
                            "<- Stufe 2 Batch %d/%d fertig: %d/%d zugeordnet.",
                            idx + 1,
                            len(chunks_s2),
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
            db.log_audit(
                action="ai_classification_saved",
                details=f"{saved} neue Vorschläge ({'ER' if is_er else 'AR'}) mit {stage1_model}"
                + (f" / {stage2_model}" if use_two_stage else ""),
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
