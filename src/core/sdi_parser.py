import logging
import os
import re
import tempfile
import traceback
import zipfile
from collections import Counter
from typing import Dict, List, Tuple

import defusedxml.ElementTree as ET

from src.core.text_utils import get_text, normalize_vat, read_xml_or_p7m, safe_float

logger = logging.getLogger(__name__)

MAX_ZIP_EXTRACT_BYTES = 200 * 1024 * 1024  # 200 MB Schutzlimit gegen Zip-Bomben


def collect_invoice_files(paths: List[str]) -> Tuple[List[str], List[str]]:
    """Sammelt .xml/.p7m-Dateien aus Dateien, Ordnern und .zip-Archiven (z. B. Cassetto Fiscale).

    Gibt (xml_file_paths, temp_dirs_to_cleanup) zurück.
    """
    collected: List[str] = []
    temp_dirs: List[str] = []

    for pfad in paths:
        if os.path.isfile(pfad):
            lower = pfad.lower()
            if lower.endswith((".xml", ".p7m")):
                collected.append(pfad)
            elif lower.endswith(".zip"):
                try:
                    tmp_dir = tempfile.mkdtemp(prefix="bh_sdi_zip_")
                    temp_dirs.append(tmp_dir)
                    target_abs = os.path.abspath(tmp_dir)
                    total_bytes = 0
                    with zipfile.ZipFile(pfad, "r") as zf:
                        for info in zf.infolist():
                            if info.is_dir():
                                continue
                            if not info.filename.lower().endswith((".xml", ".p7m")):
                                continue
                            member_path = os.path.abspath(os.path.join(target_abs, info.filename))
                            if os.path.commonpath([target_abs, member_path]) != target_abs:
                                raise ValueError(f"Unsicherer Pfad im ZIP-Archiv: {info.filename}")
                            remaining = MAX_ZIP_EXTRACT_BYTES - total_bytes
                            os.makedirs(os.path.dirname(member_path), exist_ok=True)
                            with zf.open(info, "r") as src:
                                data = src.read(remaining + 1)
                            if len(data) > remaining:
                                raise ValueError(
                                    f"ZIP-Archiv überschreitet das Sicherheitslimit ({MAX_ZIP_EXTRACT_BYTES // (1024 * 1024)} MB)."
                                )
                            total_bytes += len(data)
                            with open(member_path, "wb") as dst:
                                dst.write(data)
                            collected.append(member_path)
                    logger.info("ZIP-Archiv '%s' sicher geprüft und extrahiert.", os.path.basename(pfad))
                except Exception as e:
                    logger.error("Fehler beim Lesen des ZIP-Archivs '%s': %s", pfad, e)
                    raise
        elif os.path.isdir(pfad):
            logger.info("Durchsuche Ordner (inkl. Unterordner): %s", pfad)
            for root_dir, _, files in os.walk(pfad):
                for filename in sorted(files):
                    if filename.lower().endswith((".xml", ".p7m")):
                        collected.append(os.path.join(root_dir, filename))
        else:
            logger.info("Überspringe: %s (Keine XML/P7M/ZIP oder Ordner)", pfad)

    return collected, temp_dirs


def parse_sdi_xml(
    xml_path: str,
    targa_dict: dict | None,
    neue_targas_set: set | None,
    fehler_log: list,
    shorten_description: bool = False,
    client_vat_id: str = "",
) -> list[dict]:
    """Parst eine SDI XML- oder P7M-Datei inkl. Cassa Previdenziale, Dokumentrabatt,
    Ritenuta, EsigibilitaIVA, Zahlungsbedingungen und Summen-Plausibilitätscheck.
    """
    rechnungspositionen: list[dict] = []

    try:
        source = read_xml_or_p7m(xml_path)
        if source is None:
            msg = f"Fehler: Konnte XML nicht aus {xml_path} extrahieren."
            logger.error(msg)
            fehler_log.append(msg)
            return []

        it = ET.iterparse(source)
        for _, el in it:
            if "}" in el.tag:
                el.tag = el.tag.split("}", 1)[1]
        root = it.root

        # 1. Lieferant (CedentePrestatore)
        def _extract_party(party_root) -> dict:
            out = {
                "id_paese": "",
                "piva": "",
                "cf": "",
                "denominazione": "",
                "cognome": "",
                "nome": "",
                "indirizzo": "",
                "civico": "",
                "cap": "",
                "comune": "",
                "provincia": "",
            }
            if party_root is None:
                return out
            out["id_paese"] = get_text(party_root, ".//DatiAnagrafici//IdFiscaleIVA/IdPaese", "").strip().upper()
            out["piva"] = normalize_vat(get_text(party_root, ".//DatiAnagrafici//IdFiscaleIVA/IdCodice", ""))
            out["cf"] = get_text(party_root, ".//DatiAnagrafici//CodiceFiscale", "").strip().upper()
            anag = party_root.find(".//DatiAnagrafici//Anagrafica")
            if anag is not None:
                out["denominazione"] = get_text(anag, "Denominazione", "").strip()
                out["cognome"] = get_text(anag, "Cognome", "").strip()
                out["nome"] = get_text(anag, "Nome", "").strip()
            sede = party_root.find(".//Sede")
            if sede is not None:
                out["indirizzo"] = get_text(sede, "Indirizzo", "").strip()
                out["civico"] = get_text(sede, "NumeroCivico", "").strip()
                out["cap"] = get_text(sede, "CAP", "").strip()
                out["comune"] = get_text(sede, "Comune", "").strip()
                out["provincia"] = get_text(sede, "Provincia", "").strip().upper()
            return out

        cedente_info = _extract_party(root.find(".//CedentePrestatore"))
        lieferant_node = root.find(".//CedentePrestatore//DatiAnagrafici//Anagrafica")
        lieferant = "Unbekannter Lieferant"
        if lieferant_node is not None:
            denominazione = get_text(lieferant_node, "Denominazione")
            if denominazione:
                lieferant = denominazione
            else:
                nome = get_text(lieferant_node, "Nome")
                cognome = get_text(lieferant_node, "Cognome")
                if nome or cognome:
                    lieferant = f"{nome} {cognome}".strip()

        liefer_id = normalize_vat(get_text(root, ".//CedentePrestatore//DatiAnagrafici//IdFiscaleIVA/IdCodice"))

        # 2. Rechnungsdaten (DatiGeneraliDocumento)
        dati_generali = root.find(".//DatiGeneraliDocumento")
        rechnungs_datum = get_text(dati_generali, "Data")
        rechnungs_nummer = get_text(dati_generali, "Numero")
        waehrung = get_text(dati_generali, "Divisa", "EUR")
        importo_totale_text = get_text(dati_generali, "ImportoTotaleDocumento", "")
        importo_totale_doc = safe_float(importo_totale_text, 0.0) if importo_totale_text else None

        tipo_documento = get_text(dati_generali, "TipoDocumento", "TD01")
        dokumenttyp = "Rechnung"
        is_gutschrift = False

        if tipo_documento in ("TD04", "TD08"):
            dokumenttyp = "Gutschrift" if tipo_documento == "TD04" else "Gutschrift (vereinfacht)"
            is_gutschrift = True
        elif tipo_documento == "TD05":
            dokumenttyp = "Belastungsanzeige"

        # Ritenuta d'acconto (Quellensteuer)
        ritenuta_total = 0.0
        ritenuta_aliquota = 0.0
        if dati_generali is not None:
            for rit_node in dati_generali.findall("DatiRitenuta"):
                ritenuta_total += safe_float(get_text(rit_node, "ImportoRitenuta", "0.0"), 0.0)
                if not ritenuta_aliquota:
                    ritenuta_aliquota = safe_float(get_text(rit_node, "AliquotaRitenuta", "0.0"), 0.0)

        # Zahlungsbedingungen (DatiPagamento)
        zahlungsart = ""
        faelligkeit = ""
        zahlungs_iban = ""
        for det_pag in root.findall(".//DatiPagamento/DettaglioPagamento"):
            if not zahlungsart:
                zahlungsart = get_text(det_pag, "ModalitaPagamento", "").strip().upper()
            scad = get_text(det_pag, "DataScadenzaPagamento", "").strip()
            if scad and (not faelligkeit or scad < faelligkeit):
                faelligkeit = scad
            if not zahlungs_iban:
                zahlungs_iban = get_text(det_pag, "IBAN", "").strip().upper().replace(" ", "")

        # 3. Kunde (CessionarioCommittente)
        cessionario_info = _extract_party(root.find(".//CessionarioCommittente"))
        ref_fatt_node = root.find(".//DatiGenerali/DatiFatturaCollegata")
        ref_doc_data = get_text(ref_fatt_node, "Data", "").strip() if ref_fatt_node is not None else ""
        ref_doc_num = get_text(ref_fatt_node, "IdDocumento", "").strip() if ref_fatt_node is not None else ""

        kunde_node = root.find(".//CessionarioCommittente//DatiAnagrafici//Anagrafica")
        kunde = "Unbekannter Kunde"
        if kunde_node is not None:
            k_denominazione = get_text(kunde_node, "Denominazione")
            if k_denominazione:
                kunde = k_denominazione
            else:
                k_nome = get_text(kunde_node, "Nome")
                k_cognome = get_text(kunde_node, "Cognome")
                if k_nome or k_cognome:
                    kunde = f"{k_nome} {k_cognome}".strip()

        kunden_id = normalize_vat(get_text(root, ".//CessionarioCommittente//DatiAnagrafici//IdFiscaleIVA/IdCodice"))
        norm_client_vat = normalize_vat(client_vat_id)

        aktiv_passiv = ""
        if norm_client_vat:
            if liefer_id == norm_client_vat:
                aktiv_passiv = "Attiva"
            elif kunden_id == norm_client_vat:
                aktiv_passiv = "Passiva"

        # Pre-Index DatiRiepilogo (Natura, EsigibilitaIVA, Kontrollsummen)
        riepilogo_natura_map: Dict[str, str] = {}
        riepilogo_esigibilita_map: Dict[str, str] = {}
        zero_iva_natura_codes: List[str] = []
        riepilogo_nodes = root.findall(".//DatiRiepilogo")
        riepilogo_imponibile_sum = 0.0
        riepilogo_imposta_sum = 0.0

        for riepilogo in riepilogo_nodes:
            r_iva_str = get_text(riepilogo, "AliquotaIVA", "")
            r_natura = get_text(riepilogo, "Natura", "").strip()
            r_esig = get_text(riepilogo, "EsigibilitaIVA", "").strip().upper()
            r_iva_val = safe_float(r_iva_str, 0.0)
            key_norm = f"{r_iva_val:.2f}"

            if r_natura:
                riepilogo_natura_map[key_norm] = r_natura
                if r_iva_str:
                    riepilogo_natura_map[r_iva_str.strip()] = r_natura
                if r_iva_val == 0.0 and r_natura not in zero_iva_natura_codes:
                    zero_iva_natura_codes.append(r_natura)

            if r_esig:
                riepilogo_esigibilita_map[key_norm] = r_esig
                if r_iva_str:
                    riepilogo_esigibilita_map[r_iva_str.strip()] = r_esig

            riepilogo_imponibile_sum += safe_float(get_text(riepilogo, "ImponibileImporto", "0.0"), 0.0)
            riepilogo_imposta_sum += safe_float(get_text(riepilogo, "Imposta", "0.0"), 0.0)

        dateiname = os.path.basename(xml_path)
        bollo_in_zeilen = False
        cassa_amounts_in_lines: List[float] = []
        iva_weights: Counter = Counter()

        def _make_item(
            desc: str,
            desc_full: str,
            qty: float,
            price: float,
            total: float,
            iva_pct: float,
            natura: str,
            esigibilita: str = "",
            artikelcode: str = "",
            targa: str = "",
            fahrzeugtyp: str = "",
        ) -> dict:
            desc_norm = re.sub(r"\s+", " ", desc).strip().upper()
            return {
                "Aktiv/Passiv": aktiv_passiv,
                "Typ": dokumenttyp,
                "TipoDocumento": tipo_documento,
                "Rechnungsnummer": rechnungs_nummer,
                "Datum": rechnungs_datum,
                "Lieferant": lieferant,
                "Liefer ID": liefer_id,
                "Kunde": kunde,
                "Kunden ID": kunden_id,
                "Beschreibung": desc,
                "Beschreibung_Full": desc_full,
                "Desc_Norm": desc_norm,
                "Artikelcode": artikelcode,
                "CdC": "",
                "Kennzeichen": targa,
                "Fahrzeugtyp": fahrzeugtyp,
                "Menge": qty,
                "Einzelpreis_Roh": price,
                "Gesamtpreis_Roh": total,
                "Waehrung": waehrung,
                "MwSt": iva_pct / 100.0 if iva_pct > 0 else 0.0,
                "Natura": natura,
                "Esigibilita_IVA": esigibilita,
                "Zahlungsart": zahlungsart,
                "Faelligkeit": faelligkeit,
                "Zahlungs_IBAN": zahlungs_iban,
                "Ritenuta_EUR": round(ritenuta_total, 2) if ritenuta_total else 0.0,
                "Ritenuta_Prozent": ritenuta_aliquota if ritenuta_total else 0.0,
                "Dokument_Brutto_XML": round(importo_totale_doc, 2) if importo_totale_doc is not None else None,
                "Summencheck_OK": True,
                "Summendifferenz_EUR": 0.0,
                "Dateiname": dateiname,
                "_bpoint_cedente": cedente_info,
                "_bpoint_cessionario": cessionario_info,
                "Ref_Doc_Data": ref_doc_data,
                "Ref_Doc_Numero": ref_doc_num,
            }

        # --- DettaglioLinee ---
        for linea in root.findall(".//DettaglioLinee"):
            desc = get_text(linea, "Descrizione", "Keine Beschreibung")
            desc_short = desc.split(",", 1)[0].strip() if ("," in desc and shorten_description) else desc
            qty_raw = safe_float(get_text(linea, "Quantita", "1.0"), 1.0)
            price_raw = safe_float(get_text(linea, "PrezzoUnitario", "0.0"), 0.0)
            total_raw = safe_float(get_text(linea, "PrezzoTotale", "0.0"), 0.0)
            iva_text = get_text(linea, "AliquotaIVA", "0.0")
            iva = safe_float(iva_text, 0.0)
            natura = get_text(linea, "Natura", "").strip()

            if not natura:
                natura = riepilogo_natura_map.get(f"{iva:.2f}", riepilogo_natura_map.get(iva_text.strip(), ""))
            esigibilita = riepilogo_esigibilita_map.get(f"{iva:.2f}", riepilogo_esigibilita_map.get(iva_text.strip(), ""))

            if total_raw == 0.0:
                continue

            desc_lower = desc.lower()
            tipo_cessione = get_text(linea, "TipoCessionePrestazione", "")

            is_bollo = "bollo" in desc_lower or "stempel" in desc_lower or "marca da bollo" in desc_lower
            if is_bollo:
                bollo_in_zeilen = True
            if "cassa" in desc_lower or "inps" in desc_lower:
                cassa_amounts_in_lines.append(round(abs(total_raw), 2))

            is_rabatt = "sconto" in desc_lower or "rabatt" in desc_lower or tipo_cessione == "SC"
            abs_total = abs(total_raw)

            if is_gutschrift:
                if is_bollo:
                    total = abs_total
                    price = -abs(price_raw)
                    qty = -abs(qty_raw)
                elif is_rabatt:
                    total = abs_total
                    price = abs(price_raw)
                    qty = abs(qty_raw)
                else:
                    total = -abs_total
                    price = abs(price_raw)
                    qty = -abs(qty_raw)
            else:
                if is_rabatt:
                    total = -abs_total
                    price = abs(price_raw)
                    qty = -abs(qty_raw)
                elif is_bollo:
                    total = abs_total
                    price = abs(price_raw)
                    qty = abs(qty_raw)
                else:
                    total = total_raw
                    price = abs(price_raw)
                    qty = abs(qty_raw) if total > 0 else -abs(qty_raw)

            # Artikelcode (CodiceArticolo)
            artikelcode = ""
            cod_art_node = linea.find("CodiceArticolo")
            if cod_art_node is not None:
                artikelcode = get_text(cod_art_node, "CodiceValore", "").strip()

            # Targa (Kennzeichen)
            targa_gefunden = ""
            fahrzeugtyp = ""
            for dato in linea.findall(".//AltriDatiGestionali"):
                tipo = get_text(dato, "TipoDato").upper()
                if "TARGA" in tipo or "TAR" in tipo:
                    targa_gefunden = get_text(dato, "RiferimentoTesto")
                    break
            if not targa_gefunden and desc:
                match = re.search(r"KZ/Baust\.:\s*([A-Z0-9\s]+?)\s*(?:-|$)", desc, re.IGNORECASE)
                if match:
                    targa_gefunden = match.group(1).strip()

            if targa_gefunden and targa_dict is not None and neue_targas_set is not None:
                targa_norm = targa_gefunden.strip().upper().replace(" ", "")
                fahrzeugtyp = targa_dict.get(targa_norm, "UNBEKANNT")
                if targa_norm not in targa_dict and targa_norm not in neue_targas_set:
                    neue_targas_set.add(targa_norm)

            iva_weights[iva] += abs_total
            rechnungspositionen.append(
                _make_item(
                    desc=desc_short,
                    desc_full=desc,
                    qty=qty,
                    price=price,
                    total=total,
                    iva_pct=iva,
                    natura=natura,
                    esigibilita=esigibilita,
                    artikelcode=artikelcode,
                    targa=targa_gefunden,
                    fahrzeugtyp=fahrzeugtyp,
                )
            )

        # --- DatiCassaPrevidenziale (z. B. 4 % INPS / Cassa Commercialisti / Geometri) ---
        if dati_generali is not None:
            for cassa_node in dati_generali.findall("DatiCassaPrevidenziale"):
                imp_cassa = safe_float(get_text(cassa_node, "ImportoContributoCassa", "0.0"), 0.0)
                if imp_cassa == 0.0:
                    continue
                if round(abs(imp_cassa), 2) in cassa_amounts_in_lines:
                    continue
                tipo_cassa = get_text(cassa_node, "TipoCassa", "").strip()
                c_iva_str = get_text(cassa_node, "AliquotaIVA", "0.0")
                c_iva = safe_float(c_iva_str, 0.0)
                c_natura = get_text(cassa_node, "Natura", "").strip()
                if not c_natura:
                    c_natura = riepilogo_natura_map.get(f"{c_iva:.2f}", riepilogo_natura_map.get(c_iva_str.strip(), ""))
                c_esig = riepilogo_esigibilita_map.get(f"{c_iva:.2f}", riepilogo_esigibilita_map.get(c_iva_str.strip(), ""))
                c_total = -abs(imp_cassa) if is_gutschrift else abs(imp_cassa)
                c_qty = -1.0 if is_gutschrift else 1.0
                label = f"Cassa Previdenziale ({tipo_cassa})" if tipo_cassa else "Cassa Previdenziale"
                rechnungspositionen.append(
                    _make_item(
                        desc=label,
                        desc_full=f"{label} (aus DatiCassaPrevidenziale)",
                        qty=c_qty,
                        price=abs(imp_cassa),
                        total=c_total,
                        iva_pct=c_iva,
                        natura=c_natura,
                        esigibilita=c_esig,
                    )
                )

        # --- Dokumentweite ScontoMaggiorazione ---
        if dati_generali is not None:
            dominant_iva = iva_weights.most_common(1)[0][0] if iva_weights else 0.0
            base_lines_sum = sum(abs(p["Gesamtpreis_Roh"]) for p in rechnungspositionen)
            for sm_node in dati_generali.findall("ScontoMaggiorazione"):
                sm_tipo = get_text(sm_node, "Tipo", "").strip().upper()
                sm_imp = safe_float(get_text(sm_node, "Importo", "0.0"), 0.0)
                sm_pct = safe_float(get_text(sm_node, "Percentuale", "0.0"), 0.0)
                if sm_imp == 0.0 and sm_pct != 0.0 and base_lines_sum > 0:
                    sm_imp = round(base_lines_sum * (sm_pct / 100.0), 2)
                if sm_imp == 0.0:
                    continue

                is_sconto = sm_tipo == "SC"
                # Auf normaler Rechnung: Rabatt negativ, Zuschlag positiv; auf Gutschrift invertiert
                if is_gutschrift:
                    total_sm = abs(sm_imp) if is_sconto else -abs(sm_imp)
                else:
                    total_sm = -abs(sm_imp) if is_sconto else abs(sm_imp)

                sm_nat = riepilogo_natura_map.get(f"{dominant_iva:.2f}", "")
                sm_esig = riepilogo_esigibilita_map.get(f"{dominant_iva:.2f}", "")
                label = "Dokumentrabatt (Sconto)" if is_sconto else "Dokumentzuschlag (Maggiorazione)"
                rechnungspositionen.append(
                    _make_item(
                        desc=label,
                        desc_full=f"{label} (aus DatiGeneraliDocumento)",
                        qty=1.0 if total_sm >= 0 else -1.0,
                        price=abs(sm_imp),
                        total=total_sm,
                        iva_pct=dominant_iva,
                        natura=sm_nat,
                        esigibilita=sm_esig,
                    )
                )

        # --- DatiBollo (Dubletten-Check) ---
        bollo_added_amount = 0.0
        if not bollo_in_zeilen:
            importo_bollo_node = root.find(".//DatiGeneraliDocumento/DatiBollo/ImportoBollo")
            if importo_bollo_node is not None and importo_bollo_node.text:
                bollo_betrag_raw = safe_float(importo_bollo_node.text, 0.0)
                if bollo_betrag_raw > 0:
                    bollo_added_amount = abs(bollo_betrag_raw)
                    bollo_total = abs(bollo_betrag_raw)
                    bollo_qty = -1.0 if is_gutschrift else 1.0
                    bollo_price = -abs(bollo_betrag_raw) if is_gutschrift else abs(bollo_betrag_raw)
                    # Bollo ist niemals Reverse Charge (N6.*); bevorzugt N1 (Art. 15 DPR 633/72)
                    bollo_natura = ""
                    if "N1" in zero_iva_natura_codes:
                        bollo_natura = "N1"
                    else:
                        non_rc = [c for c in zero_iva_natura_codes if not c.upper().startswith("N6")]
                        if non_rc:
                            bollo_natura = non_rc[0]

                    rechnungspositionen.append(
                        _make_item(
                            desc="Marca da Bollo",
                            desc_full="Marca da Bollo (aus DatiBollo)",
                            qty=bollo_qty,
                            price=bollo_price,
                            total=bollo_total,
                            iva_pct=0.0,
                            natura=bollo_natura,
                        )
                    )

        # --- Summen-Plausibilitätscheck ---
        if rechnungspositionen:
            lines_net_abs = abs(sum(p["Gesamtpreis_Roh"] for p in rechnungspositionen))
            diff = 0.0
            check_ok = True

            if riepilogo_nodes:
                # DatiRiepilogo kann Bollo enthalten oder nicht – bestes Match prüfen
                expected_with_bollo = abs(riepilogo_imponibile_sum)
                diff_exact = abs(lines_net_abs - expected_with_bollo)
                diff_no_bollo = abs((lines_net_abs - bollo_added_amount) - expected_with_bollo)
                diff = min(diff_exact, diff_no_bollo) if bollo_added_amount > 0 else diff_exact
                if diff > 0.05:
                    check_ok = False
            elif importo_totale_doc is not None and importo_totale_doc > 0:
                calc_gross = abs(sum(p["Gesamtpreis_Roh"] * (1.0 + p["MwSt"]) for p in rechnungspositionen))
                diff = abs(calc_gross - abs(importo_totale_doc))
                if diff > 0.05:
                    check_ok = False

            if not check_ok:
                diff_signed = round(lines_net_abs - abs(riepilogo_imponibile_sum), 2) if riepilogo_nodes else round(diff, 2)
                warn = (
                    f"Summen-Warnung in {dateiname} (Nr. {rechnungs_nummer}): "
                    f"Abweichung {diff_signed:+.2f} EUR zu DatiRiepilogo/Dokumenttotal!"
                )
                logger.warning(warn)
                fehler_log.append(warn)
                for p in rechnungspositionen:
                    p["Summencheck_OK"] = False
                    p["Summendifferenz_EUR"] = diff_signed

    except Exception as e:
        error_msg = f"Fehler beim Parsen von {os.path.basename(xml_path)}: {e}"
        logger.error(error_msg)
        logger.debug(traceback.format_exc())
        fehler_log.append(error_msg)

    return rechnungspositionen
