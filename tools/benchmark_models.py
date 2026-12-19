"""Standalone-Benchmark für lokal installierte Ollama-Modelle.

Testet anonymisierte DE/IT-Rechnungspositionen mit dem echten Enum-JSON-Schema
aus src.core.booking_ai und misst Trefferquote, JSON-Validität und Laufzeit.

Beispiel:
    python tools/benchmark_models.py
    python tools/benchmark_models.py --models qwen3.5:2b gemma4:26b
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
    _normalize_konto_against_valid,
    build_stage1_schema,
    extract_valid_konten,
)
from src.core.llm_provider import OllamaProvider  # noqa: E402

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
    {"id": "1", "lieferant": "Stadtwerke Nord AG", "beschreibung": "Fornitura energia elettrica mese 03/2026", "mwst": "22%", "natura": "", "expected": "104 / 810001"},
    {"id": "2", "lieferant": "AlpenGas Srl", "beschreibung": "Gas naturale riscaldamento sede", "mwst": "22%", "natura": "", "expected": "104 / 810002"},
    {"id": "3", "lieferant": "Office Depot GmbH", "beschreibung": "Drucker-Toner schwarz und Kopierpapier A4", "mwst": "22%", "natura": "", "expected": "104 / 810003"},
    {"id": "4", "lieferant": "Tankstelle Brenner", "beschreibung": "Diesel rifornimento autocarro", "mwst": "22%", "natura": "", "expected": "104 / 810004"},
    {"id": "5", "lieferant": "Officina Muster Srl", "beschreibung": "Tagliando freni e cambio olio", "mwst": "22%", "natura": "", "expected": "104 / 810005"},
    {"id": "6", "lieferant": "Telecom Alpine Spa", "beschreibung": "Fibra ottica e linea telefonica ufficio", "mwst": "22%", "natura": "", "expected": "104 / 810006"},
    {"id": "7", "lieferant": "SoftCloud GmbH", "beschreibung": "Abbonamento annuale software gestionale", "mwst": "22%", "natura": "", "expected": "104 / 810007"},
    {"id": "8", "lieferant": "Assicurazioni Südtirol", "beschreibung": "Premio polizza RC auto", "mwst": "0%", "natura": "N4", "expected": "104 / 810008"},
]


async def benchmark_single_model(base_url: str, model: str, think: bool) -> dict:
    valid_konten = extract_valid_konten(SAMPLE_KONTENPLAN)
    schema = build_stage1_schema(valid_konten)
    system_prompt = (
        "Du bist ein Buchhaltungsassistent für Südtirol (DE/IT). "
        "Ordne jede Position exakt einem Konto aus dem Kontenplan zu.\n\n"
        f"Kontenplan:\n{SAMPLE_KONTENPLAN}"
    )
    lines = [
        f"ID={item['id']} | Lieferant={item['lieferant']} | Beschreibung={item['beschreibung']} | "
        f"MwSt={item['mwst']} | Natura={item['natura']}"
        for item in BENCHMARK_ITEMS
    ]
    user_prompt = "Klassifiziere folgende Positionen als JSON:\n" + "\n".join(lines)

    provider = OllamaProvider(
        base_url=base_url,
        model=model,
        think=think,
        timeout_sec=300,
        num_ctx=4096,
    )
    t0 = time.perf_counter()
    try:
        async with provider:
            data = await provider.chat_json(system_prompt, user_prompt, schema, model=model, temperature=0.1)
        elapsed = time.perf_counter() - t0
    except Exception as e:
        return {"model": model, "ok": False, "error": str(e), "elapsed": time.perf_counter() - t0}

    raw_items = data.get("items", []) if isinstance(data, dict) else []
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
    parser = argparse.ArgumentParser(description="Benchmark lokaler Ollama-Modelle für Buchhaltungs-Kontierung")
    parser.add_argument("--url", default="http://127.0.0.1:11434", help="Ollama Server-URL")
    parser.add_argument("--models", nargs="*", help="Zu testende Modellnamen (Standard: alle lokal installierten)")
    parser.add_argument("--think", action="store_true", help="Thinking-Modus aktivieren")
    args = parser.parse_args()

    probe = OllamaProvider(base_url=args.url)
    ok, msg = probe.check_health()
    if not ok:
        print(f"Fehler: Ollama nicht erreichbar ({msg})")
        sys.exit(1)

    models = args.models if args.models else probe.list_models()
    if not models:
        print("Keine lokalen Ollama-Modelle gefunden.")
        sys.exit(1)

    print(f"Teste {len(models)} Modell(e) gegen {args.url} ({len(BENCHMARK_ITEMS)} anonymisierte DE/IT-Fälle)...\n")
    print(f"{'Modell':<24} {'Score':>10} {'JSON OK':>9} {'Ungültig':>9} {'Zeit (s)':>10}")
    print("-" * 68)
    for model in models:
        res = asyncio.run(benchmark_single_model(args.url, model, think=args.think))
        if not res["ok"]:
            print(f"{model:<24} {'FEHLER':>10} {'-':>9} {'-':>9} {res['elapsed']:>10.1f}  ({res['error']})")
            continue
        score_str = f"{res['correct']}/{res['total']} ({res['score_pct']}%)"
        json_str = "Ja" if res["json_valid"] else "Teilw."
        print(f"{model:<24} {score_str:>10} {json_str:>9} {res['invalid']:>9} {res['elapsed']:>10.2f}")


if __name__ == "__main__":
    main()
