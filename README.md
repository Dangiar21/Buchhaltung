# 📚 Buchhaltung Suite (100 % Lokal mit Ollama)

Ein automatisiertes, zweisprachiges (DE/IT) Buchhaltungsprogramm zur Auswertung und KI-gestützten Kontierung von elektronischen Rechnungen im italienischen **SDI-Standard** (XML/P7M).

**Alle Daten bleiben zu 100 % lokal auf deinem Rechner** – kein Google Gemini, kein API-Key, keine Cloud-Pflicht.

---

## 🚀 Funktionen
- **Lokale KI via Ollama:** Unbekannte Rechnungspositionen werden lokal über **Ollama** (`format`-JSON-Schema mit dynamischem Konten-`enum`, `keep_alive`, dynamischem `num_ctx` und `think: false`) kontiert. Halluzinierte Kontocodes werden automatisch abgefangen. Empfohlen für 32 GB RAM: **`gemma4:26b`** oder **`qwen3.5:35b-a3b`**; für 16 GB RAM: **`qwen3.5:9b`** oder **`gemma4:e4b`**; für Tests auf 8 GB RAM: **`qwen3.5:2b`**.
- **Strenge Datenminimierung:** An das lokale Modell gehen per Allowlist nur relevante Buchungshinweise (`Lieferant`, `Beschreibung`, `Artikelcode`, `Fahrzeugtyp`, `MwSt (%)`, `Natura`, `Esigibilita_IVA`, `CdC`, `Kontext`) – **niemals** `Kunde`, `Rechnungsnummer`, `Datum`, `Kennzeichen (Targa)`, `IBAN` oder `USt-IdNrn.`
- **Hybrid-Kontierung (8-stufige Priorität):**
  1. Kunden-Kombiregel (`Lieferant` + `Stichwort` [+ optional `Natura`])
  2. Kunden-Natura-Regel (z. B. `N6.7` Reverse Charge)
  3. Kunden-Lieferantenregel
  4. Kunden-Stichwortregel
  5. Globale Kombiregel / Natura-Regel / Stichwortregel / Lieferantenregel
  6. SQLite-Cache (Exakt-Match über `Partita IVA` + `Artikelcode`, normalisierte Lieferantennamen, Token-basiertes Fuzzy-Matching ausschließlich auf bestätigten Einträgen mit Signalwort-Veto und strikter `ER`/`AR`- & `Natura`-Kontexttrennung)
  7. Lokales LLM (Ollama) nur als Fallback – Vorschläge landen **unbestätigt (rot)** im Cache-Editor (*Human-in-the-Loop*).
- **Einheitliche SQLite-Datenbank (`Systemdaten/buchhaltung.db`):** SQLAlchemy 2.x mit `WAL`-Modus, `PRAGMA foreign_keys=ON`, Alembic-Migrationen (`0001_initial_schema`, `0002_invoices_and_bpoint_iva`, `0003_cache_matching_metadata`), `processed_invoices` (Dublettenschutz per SHA-256 & Metadaten), `bpoint_iva_mappings` und `audit_logs`.
- **Erweiterter SDI-Parser & ZIP-Import:** Unterstützt `.xml`, `.p7m` und `.zip` (mit Zip-Slip-Schutz), `DatiCassaPrevidenziale`, dokumentweite `ScontoMaggiorazione`, `DatiRitenuta`, `EsigibilitaIVA` (z. B. Split Payment `S`), `CodiceArticolo`, `DatiPagamento` (Zahlungsart, Fälligkeit, IBAN) sowie einen automatischen Summen-Plausibilitätscheck gegen `DatiRiepilogo` / `ImportoTotaleDocumento`.
- **Excel-Auswertung & B.Point-CSV-Export:** Gemeinsamer Excel-Writer (`Eingangsrechnungen`, `Ausgangsrechnungen`, `MwSt_Kontrolle` / *Liquidazione IVA*, `Konten_Summen`, `Faelligkeiten`) sowie optionaler **B.Point-CSV-Export** (`cp1252`, `;`, `TT/MM/JJJJ`, Dezimalkomma, `Cod. IVA`-Mapping und `Stato_Controllo`).
- **Regeln-, Fahrzeug- & B.Point-Editor:** Direktes Pflegen von globalen/kundenbezogenen Kontenregeln (inkl. Live-Tester & Auto-Regelvorschlägen), Kennzeichen/Fahrzeugtypen (Targa) und B.Point-MwSt-Codes (`Cod. IVA`).
- **Rechnungsvorschau & Audit-Log-Viewer:** Drag-&-Drop-Vorschau für einzelne XML/P7M-Dateien inkl. Summencheck-Badge sowie durchsuchbarer Audit-Log-Dialog mit CSV-Export.
- **Hot-Reload des Datenverzeichnisses:** Wechsel des Datenordners in den Einstellungen ohne App-Neustart.
- **Sicheres Backup & Restore:** WAL-sicherer Snapshot via `sqlite3.Connection.backup()`, Ausschluss von Secrets/WAL-Dateien und Zip-Slip-Schutz beim Wiederherstellen.
- **CSV- & XML/P7M-Konverter:** Echte numerische Werte im CSV→Excel-Export (ohne `polars`), XXE-Schutz via `defusedxml`, P7M-Entpackung via `asn1crypto`.
- **Kundenverwaltung:** Anlegen, Bearbeiten, **Umbenennen** und **Löschen** (inkl. Prüfziffer-Validierung für `Partita IVA`, `Codice Fiscale`, `SDI` und `IBAN` Mod-97).

---

## ⚙️ Installation & Einrichtung

### 1. Python-Pakete installieren
Führe **`install_dependencies.bat`** aus (oder manuell in einer `.venv`):
```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Ollama installieren (einmalig)
1. [Ollama](https://ollama.com) installieren und starten (läuft lokal unter `http://127.0.0.1:11434`).
2. Modell herunterladen:
   - **Empfohlen bei 32 GB RAM (z. B. Dell Pro 16 Plus / LIFEBOOK 32 GB):**
     ```powershell
     ollama pull gemma4:26b
     ```
   - **Schnellere Alternative / 16 GB RAM:**
     ```powershell
     ollama pull qwen3.5:9b
     # oder
     ollama pull gemma4:e4b
     ```
3. In der App unter **Einstellungen → Allgemein & Lokale KI** auf **„Verbindung testen & Modelle laden“** klicken.

*(Optional: Zweites Experten-Modell in Stufe 2 eintragen – leer lassen nutzt den schnellen 1-Stufen-Modus.)*

---

## 🔒 Datenschutz-Hinweise
- **OneDrive vermeiden:** Lege echte Mandantendaten am besten in einen rein lokalen Ordner (z. B. `C:\BuchhaltungDaten`) und trage ihn in den **Einstellungen → Datenverzeichnis** ein. Das Dashboard warnt automatisch, falls das Datenverzeichnis in OneDrive liegt.
- **Berufsgeheimnis & KI-Kennzeichnung:** Alle KI-Zuweisungen werden in Excel rot markiert und bleiben im Cache-Editor unbestätigt, bis sie fachlich geprüft und freigegeben werden.

---

## 💻 Start & Tests
- **App starten:** `start.bat` (oder `.\.venv\Scripts\python.exe main.py`)
- **Tests ausführen:**
  ```powershell
  .\.venv\Scripts\python.exe -m unittest discover -s tests -v
  ```
- **Alembic-Migration ausführen:**
  ```powershell
  .\.venv\Scripts\python.exe -m alembic upgrade head
  ```
- **Lokale Ollama-Modelle benchmarken:**
  ```powershell
  .\.venv\Scripts\python.exe tools\benchmark_models.py
  ```

---

## 📁 Projektstruktur
```text
main.py                    # Einstiegspunkt (PyQt6)
alembic/versions/          # Datenbank-Migrationen (0001–0003)
tools/                     # Standalone-Helfer (benchmark_models.py)
src/
  core/                    # Controller, Ollama-Provider, SDI-Parser, Booking-Engine, Excel-Writer, B.Point-Exporter, Regeln
  db/                      # SQLAlchemy-Modelle, DatabaseService, Validatoren (P.IVA/CF/SDI/IBAN)
  locales/                 # Übersetzungen (DE / IT)
  ui/                      # PyQt6-Oberfläche (Dashboard, Regeln & B.Point, Vorschau, Audit-Log, Cache-Editor, Settings)
Systemdaten/Templates/     # Zweispachige Kontenplan-Vorlagen (ER & AR)
tests/                     # Unit- und UI-Tests
```
