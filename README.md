# Buchhaltung Suite (Ollama lokal & Google Gemini API)

Ein automatisiertes Buchhaltungsprogramm zur Auswertung und KI-gestützten Kontierung von elektronischen Rechnungen im italienischen **SDI-Standard** (XML/P7M/ZIP) – zweisprachig im Parsing und in den KI-Prompts (DE/IT), mit einer aufgeräumten **deutschen Light-Mode-Oberfläche**.

Standardmäßig bleiben **alle Daten zu 100 % lokal auf deinem Rechner (Ollama)**. Optional steht die **Google Gemini API (Free Tier)** mit mehrstufigem Wasserfallmodell, sicherer API-Key-Speicherung im System-Keyring und strikter PII-Anonymisierung bereit.

---

## Funktionen
- **Dual-Backend (Ollama lokal oder Google Gemini API):**
  - **Ollama (100 % lokal):** Unbekannte Positionen werden lokal über Ollama (`format: "json"`, dynamisches `num_ctx`, `keep_alive`, `think: false`) kontiert. Empfohlen für 32 GB RAM: **`gemma4:26b`** oder **`qwen3.5:35b-a3b`**; für 16 GB RAM: **`qwen3.5:9b`** oder **`gemma4:e4b`**; für Tests auf 8 GB RAM: **`qwen3.5:2b`**.
  - **Google Gemini API (Free Tier, optional):** 2-stufiges **Wasserfallmodell** mit Konfidenz-Routing (1–10) und sofortigem HTTP-429/Quota-Failover (`gemini-3.5-flash-lite` in Stufe 1 → `gemini-4-hydrogen` → `gemini-helium` → `gemini-3.8-flash` → `gemini-3.6-flash` in Stufe 2). API-Keys werden ausschließlich im **System-Keyring (Windows Credential Manager)** bzw. per Umgebungsvariable (`GEMINI_API_KEY` / `GOOGLE_API_KEY`) gespeichert – niemals in `config.json` oder Backups.
- **Strenge Datenminimierung & Fail-Closed-Firewall:**
  - In Cloud-Prompts werden Mandantenname, Kundenname, `Partita IVA`, `Codice Fiscale`, `SDI`, `PEC`, `Adresse`, `IBAN`, Kennzeichen (`Targa`), Rechnungsnummern, Daten, Preise und Mengen entfernt; bei Ausgangsrechnungen (`AR`) ist das Feld `Lieferant` immer gesperrt.
  - Kontenvorschläge der KI werden hart gegen den geparsten Kontenplan geprüft; ohne erkennbare Konten wird keine KI-Zuordnung übernommen.
- **Hybrid-Kontierung (8-stufige Priorität):**
  1. Kunden-Kombiregel (`Lieferant` + `Stichwort` [+ optional `Natura`])
  2. Kunden-Natura-Regel (z. B. `N6.7` Reverse Charge)
  3. Kunden-Lieferantenregel
  4. Kunden-Stichwortregel
  5. Globale Kombiregel / Natura-Regel / Stichwortregel / Lieferantenregel
  6. SQLite-Cache (Exakt-Match über `Partita IVA` + `Artikelcode`, normalisierte Lieferantennamen, bestätigtes Fuzzy-Matching mit Signalwort-Veto und strikter `ER`/`AR`- & `Natura`-Kontexttrennung)
  7. KI (Ollama lokal oder Gemini API) nur als Fallback – Vorschläge landen **unbestätigt (rot)** im Cache-Editor (*Human-in-the-Loop*).
- **Einheitliche SQLite-Datenbank (`Systemdaten/buchhaltung.db`):** SQLAlchemy 2.x mit `WAL`-Modus, `PRAGMA foreign_keys=ON`, Alembic-Migrationen (`0001_initial_schema` bis `0004_rules_direction_vehicle`), `processed_invoices` (Dublettenschutz per SHA-256 & Metadaten), `bpoint_iva_mappings` und `audit_logs`.
- **Erweiterter SDI-Parser & ZIP-Import:** Unterstützt `.xml`, `.p7m` und `.zip` (mit Zip-Slip-Schutz und echtem Byte-Limit gegen Zip-Bomben), `DatiCassaPrevidenziale`, dokumentweite `ScontoMaggiorazione`, `DatiRitenuta`, `EsigibilitaIVA` (z. B. Split Payment `S`), `CodiceArticolo`, `DatiPagamento` (Zahlungsart, Fälligkeit, IBAN) sowie einen automatischen Summen-Plausibilitätscheck gegen `DatiRiepilogo` / `ImportoTotaleDocumento`.
- **Excel-Auswertung & B.Point-CSV-Export:** Gemeinsamer Excel-Writer (`Eingangsrechnungen`, `Ausgangsrechnungen`, `MwSt_Kontrolle` / *Liquidazione IVA*, `Konten_Summen`, `Faelligkeiten`) sowie optionaler **B.Point-CSV-Export** (`cp1252`, `;`, `TT/MM/JJJJ`, Dezimalkomma, `Cod. IVA`-Mapping und `Stato_Controllo`).
- **Regeln-, Fahrzeug- & B.Point-Editor:** Pflege globaler und kundenbezogener Kontenregeln (mit `ER`/`AR`-Richtung, Fahrzeugtyp-Filter, Wortgrenzen-/`*`/`|`-Matching, Starter-Regeln, sicherem Excel-Import mit Hinzufügen/Ersetzen und Auto-Regelvorschlägen), Kennzeichen/Fahrzeugtypen (Targa) und B.Point-MwSt-Codes (`Cod. IVA`).
- **Einstellungen (3 Tabs):** `Allgemein`, `KI & Datenschutz` (inkl. Beispiel-Payload-Vorschau, Datenschutz-Bestätigung & Live-Validierung der Stufe-2-Kette) und `Globale Kontenpläne`.
- **Rechnungsvorschau, KI-Beispiel-Generator & Audit-Log-Viewer:** Drag-&-Drop-Vorschau für einzelne XML/P7M-Dateien inkl. Summencheck-Badge und deutschem Zahlenformat, KI-gestützte Kontenplan-Beispiel-Extraktion aus Excel sowie durchsuchbarer Audit-Log-Dialog mit CSV-Export.
- **Hot-Reload & Sicheres Backup/Restore:** Wechsel des Datenordners ohne Neustart, WAL-sicherer Snapshot via `sqlite3.Connection.backup()`, Ausschluss sämtlicher Secret-Keys und Zip-Slip-Schutz beim Wiederherstellen.
- **Mandantenverwaltung:** Anlegen, Bearbeiten, **Umbenennen** und **Löschen** (inkl. Prüfziffer-Validierung für `Partita IVA`, `Codice Fiscale`, `SDI` und `IBAN` Mod-97).

---

## Installation & Einrichtung

### 1. Python-Pakete installieren
Führe **`install_dependencies.bat`** aus (oder manuell in einer `.venv`):
```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. KI-Backend wählen
- **Option A – Ollama (lokal, Standard):**
  1. [Ollama](https://ollama.com) installieren und starten (`http://127.0.0.1:11434`).
  2. Modell herunterladen, z. B. `ollama pull gemma4:26b` (32 GB RAM) oder `ollama pull qwen3.5:9b` (16 GB RAM).
  3. In **Einstellungen → KI & Datenschutz** auf **„Verbindung testen & Modelle laden“** klicken.
- **Option B – Google Gemini API (Free Tier, optional):**
  1. In **Einstellungen → KI & Datenschutz** als Provider *Google Gemini API (Free Tier)* wählen.
  2. API-Key eintragen (wird sicher im Windows Credential Manager gespeichert).
  3. Datenschutz-Hinweis prüfen, Beispiel-Payload ansehen, bestätigen und speichern.

---

## Datenschutz-Hinweise
- **OneDrive vermeiden:** Lege echte Mandantendaten am besten in einen rein lokalen Ordner (z. B. `C:\BuchhaltungDaten`) und trage ihn in den **Einstellungen → Allgemein → Datenverzeichnis** ein. Das Dashboard warnt automatisch, falls das Datenverzeichnis in OneDrive liegt.
- **Berufsgeheimnis & KI-Kennzeichnung:** Alle KI-Zuweisungen werden in Excel rot markiert und bleiben im Cache-Editor unbestätigt, bis sie fachlich geprüft und freigegeben werden.

---

## Start & Tests
- **App starten:** `start.bat` (oder `.\.venv\Scripts\python.exe main.py`)
- **Tests ausführen:**
  ```powershell
  .\.venv\Scripts\python.exe -m unittest discover -s tests -v
  ```
- **Alembic-Migration ausführen:**
  ```powershell
  .\.venv\Scripts\python.exe -m alembic upgrade head
  ```
- **Modelle benchmarken:**
  ```powershell
  .\.venv\Scripts\python.exe tools\benchmark_models.py --fast
  .\.venv\Scripts\python.exe tools\benchmark_models.py --provider gemini --models gemini-3.5-flash-lite --fast
  ```

---

## Projektstruktur
```text
main.py                    # Einstiegspunkt (PyQt6)
alembic/versions/          # Datenbank-Migrationen (0001–0004)
tools/                     # Standalone-Helfer (benchmark_models.py)
src/
  core/                    # Controller, LLM-Provider (Ollama/Gemini), Privacy, Secret-Store, SDI-Parser, Booking-Engine, Excel-Writer, B.Point-Exporter, Regeln
  db/                      # SQLAlchemy-Modelle, DatabaseService, Validatoren (P.IVA/CF/SDI/IBAN)
  ui/                      # PyQt6-Oberfläche (Light Mode, Deutsch: Dashboard, Regeln & B.Point, Vorschau, Audit-Log, Cache-Editor, Settings)
Systemdaten/Templates/     # Zweisprachige Kontenplan-Vorlagen (ER & AR)
tests/                     # Unit- und UI-Tests
```
