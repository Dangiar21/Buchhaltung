"""Standalone-Benchmark für lokale Ollama-Modelle und optionale Gratis-Cloud-APIs.

Vergleicht wahlweise das alte Schema (mit gedankengang + enum) gegen den neuen
Schnellmodus (--fast: flaches JSON ohne gedankengang, format="json").

Beispiele:
    python tools/benchmark_models.py --models qwen3.5:2b --fast
    python tools/benchmark_models.py --provider gemini --models gemini-3.5-flash-lite --fast
"""

import argparse
import asyncio
import os
import sys
import time

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.core.booking_ai import (  # noqa: E402
    _extract_items_list,
    _normalize_konto_against_valid,
    build_stage1_schema,
    build_system_instruction,
    extract_valid_konten,
)
from src.core.llm_provider import (  # noqa: E402
    PROVIDER_PRESETS,
    build_llm_provider_from_config,
    call_chat_json,
)

SAMPLE_KONTENPLAN = """
104 / 810001 : Strom und elektrische Energie
104 / 810002 : Gas und Heizung
104 / 810003 : Bueromaterial und Toner
104 / 810004 : Treibstoff Diesel/Benzin
104 / 810005 : Fahrzeugreparatur und Wartung
104 / 810006 : Telefon und Internet
104 / 810007 : IT-Software und Cloud-Abos
104 / 810008 : Versicherungen
""".strip()

BENCHMARK_ITEMS = [
    {"id": "0", "lieferant": "Stadtwerke Nord AG", "beschreibung": "Fornitura energia elettrica mese 03/2026", "mwst": "22%", "natura": "", "expected": "104 / 810001"},
    {"id": "1", "lieferant": "AlpenGas Srl", "beschreibung": "Gas naturale riscaldamento sede", "mwst": "22%", "natura": "", "expected": "104 / 810002"},
    {"id": "2", "lieferant": "Office Depot GmbH", "beschreibung": "Drucker-Toner schwarz und Kopierpapier A4", "mwst": "22%", "natura": "", "expected": "104 / 810003"},
    {"id": "3", "lieferant": "Tankstelle Brenner", "beschreibung": "Diesel rifornimento autocarro", "mwst": "22%", "natura": "", "expected": "104 / 810004"},
    {"id": "4", "lieferant": "Officina Muster Srl", "beschreibung": "Tagliando freni e cambio olio", "mwst": "22%", "natura": "", "expected": "104 / 810005"},
    {"id": "5", "lieferant": "Telecom Alpine Spa", "beschreibung": "Fibra ottica e linea telefonica ufficio", "mwst": "22%", "natura": "", "expected": "104 / 810006"},
    {"id": "6", "lieferant": "SoftCloud GmbH", "beschreibung": "Abbonamento annuale software gestionale", "mwst": "22%", "natura": "", "expected": "104 / 810007"},
    {"id": "7", "lieferant": "Assicurazioni Südtirol", "beschreibung": "Premio polizza RC auto", "mwst": "0%", "natura": "N4", "expected": "104 / 810008"},
]


async def benchmark_single_model(provider_id: str, base_url: str, model: str, think: bool, fast: bool) -> dict:
    valid_konten = extract_valid_konten(SAMPLE_KONTENPLAN)
    if fast:
        schema = None
        system_prompt = build_system_instruction(SAMPLE_KONTENPLAN, output_mode="flat", is_er=True)
        max_out = max(160, len(BENCHMARK_ITEMS) * 24 + 64)
    else:
        schema = build_stage1_schema(valid_konten)
        system_prompt = (
            "Du bist ein Buchhaltungsassistent für Südtirol (DE/IT). "
            "Ordne jede Position exakt einem Konto aus dem Kontenplan zu.\n\n"
            f"Kontenplan:\n{SAMPLE_KONTENPLAN}"
        )
        max_out = None

    lines = [
        f"ID: {item['id']} | Beschreibung: {item['beschreibung']} | "
        f"MwSt (%): {item['mwst']}" + (f" | Natura: {item['natura']}" if item["natura"] else "")
        for item in BENCHMARK_ITEMS
    ]
    user_prompt = "Klassifiziere folgende Positionen als JSON:\n" + "\n".join(lines)

    cfg = {
        "ai_provider": provider_id,
        "ollama_base_url": base_url,
        "ollama_model_stage1": model,
        "ollama_think": think,
        "ollama_timeout_sec": 300,
        "ollama_num_ctx": 4096,
        "api_base_url": base_url if provider_id != "ollama" else "",
        "api_model_stage1": model,
        "api_timeout_sec": 120,
    }
    provider = build_llm_provider_from_config(cfg, model_override=model)

    t0 = time.perf_counter()
    try:
        async with provider:
            data = await call_chat_json(
                provider,
                system_prompt,
                user_prompt,
                schema,
                model=model,
                temperature=0.1,
                max_output_tokens=max_out,
            )
        elapsed = time.perf_counter() - t0
    except Exception as e:
        return {"model": model, "ok": False, "error": str(e), "elapsed": time.perf_counter() - t0}

    raw_items = _extract_items_list(data)
    by_id = {str(x.get("id", "")): x for x in raw_items if isinstance(x, dict)}
    correct = 0
    invalid = 0
    details = []
    for item in BENCHMARK_ITEMS:
        got_raw = str(by_id.get(item["id"], {}).get("konto", "???"))
        got = _normalize_konto_against_valid(got_raw, valid_konten)
        is_ok = got == item["expected"]
        if got is None and got_raw not in ("", "???"):
            invalid += 1
        if is_ok:
            correct += 1
        details.append((item["id"], item["expected"], got_raw, is_ok))

    total = len(BENCHMARK_ITEMS)
    return {
        "model": model,
        "ok": True,
        "correct": correct,
        "total": total,
        "score_pct": round((correct / total) * 100.0, 1),
        "invalid": invalid,
        "json_valid": isinstance(data, dict) and len(raw_items) == total,
        "elapsed": round(elapsed, 2),
        "details": details,
    }


def main():
    parser = argparse.ArgumentParser(description="Benchmark von Ollama- und Gratis-API-Modellen")
    parser.add_argument(
        "--provider",
        default="ollama",
        choices=sorted(PROVIDER_PRESETS.keys()),
        help="Provider-ID (Standard: ollama)",
    )
    parser.add_argument("--url", default="", help="Optionale Server-URL (Standard: Preset)")
    parser.add_argument("--models", nargs="*", help="Zu testende Modellnamen")
    parser.add_argument("--think", action="store_true", help="Thinking-Modus für Ollama aktivieren")
    parser.add_argument("--fast", action="store_true", help="Flaches JSON ohne gedankengang & ohne Enum-Bremse testen")
    args = parser.parse_args()

    preset = PROVIDER_PRESETS[args.provider]
    base_url = args.url or str(preset.get("base_url") or "")

    probe_cfg = {
        "ai_provider": args.provider,
        "ollama_base_url": base_url,
        "api_base_url": base_url if args.provider != "ollama" else "",
    }
    probe = build_llm_provider_from_config(probe_cfg)
    ok, msg = probe.check_health()
    if not ok and not args.models:
        print(f"Fehler: Provider '{args.provider}' nicht bereit ({msg})")
        sys.exit(1)

    if args.models:
        models = args.models
    elif args.provider == "ollama":
        models = probe.list_models()
    else:
        models = [str(preset.get("default_model") or "")]

    if not models or not any(models):
        print("Keine Modelle gefunden.")
        sys.exit(1)

    mode = "FAST (flaches JSON, ohne gedankengang)" if args.fast else "LEGACY (gedankengang + enum)"
    print(f"Provider: {args.provider} | Modus: {mode} | Fälle: {len(BENCHMARK_ITEMS)}\n")
    print(f"{'Modell':<28} {'Score':>12} {'JSON OK':>9} {'Ungültig':>9} {'Zeit (s)':>10}")
    print("-" * 72)
    for model in models:
        res = asyncio.run(benchmark_single_model(args.provider, base_url, model, think=args.think, fast=args.fast))
        if not res["ok"]:
            print(f"{model:<28} {'FEHLER':>12} {'-':>9} {'-':>9} {res['elapsed']:>10.1f}  ({res['error']})")
            continue
        score_str = f"{res['correct']}/{res['total']} ({res['score_pct']}%)"
        json_str = "Ja" if res["json_valid"] else "Teilw."
        print(f"{model:<28} {score_str:>12} {json_str:>9} {res['invalid']:>9} {res['elapsed']:>10.2f}")


if __name__ == "__main__":
    main()
