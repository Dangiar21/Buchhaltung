from typing import Dict, List, Optional, Tuple

from src.core.text_utils import (
    description_similarity_score,
    is_generic_auxiliary,
    normalize_supplier_name,
    normalize_vat,
    split_legacy_context,
)


def normalize_cache_lookup(db_konten_cache: Optional[dict]) -> Dict[Tuple[str, str, str], dict]:
    """Konvertiert sowohl neue Tupel-Keys als auch Legacy-String-Keys sauber in Tupel-Keys."""
    normalized: Dict[Tuple[str, str, str], dict] = {}
    if not db_konten_cache:
        return normalized
    for key, data in db_konten_cache.items():
        if isinstance(key, tuple) and len(key) == 3:
            normalized[(str(key[0]).strip().upper(), str(key[1]).strip().upper(), str(key[2]).strip().upper())] = data
        elif isinstance(key, str) and " | " in key:
            k_supp, k_desc_raw = key.split(" | ", 1)
            k_desc, k_ctx = split_legacy_context(k_desc_raw)
            normalized[(k_supp.strip().upper(), k_desc.strip().upper(), k_ctx.strip().upper())] = data
    return normalized


class SupplierCacheIndex:
    """Vorindexierter Cache-Matcher mit Partita-IVA-, Artikelcode-, Rechtsform- und bestätigtem Fuzzy-Abgleich."""

    def __init__(self, cache_lookup: Dict[Tuple[str, str, str], dict]):
        self.by_vat: Dict[str, List[Tuple[str, str, dict]]] = {}
        self.by_supplier_norm: Dict[str, List[Tuple[str, str, dict]]] = {}
        self.by_context: Dict[str, List[Tuple[str, str, dict]]] = {}
        self.by_vat_artikel: Dict[Tuple[str, str, str], dict] = {}
        self.by_supplier_artikel: Dict[Tuple[str, str, str], dict] = {}

        for (k_supp, k_desc, k_ctx), data in cache_lookup.items():
            self.add(
                supplier_name=k_supp,
                desc=k_desc,
                context=k_ctx,
                data=data,
                supplier_vat=str(data.get("supplier_vat", "") or ""),
                artikelcode=str(data.get("artikelcode", "") or ""),
            )

    @staticmethod
    def _prefer_entry(existing: Optional[dict], candidate: dict) -> dict:
        if existing is None:
            return candidate
        if candidate.get("confirmed") and not existing.get("confirmed"):
            return candidate
        return existing

    def add(
        self,
        supplier_name: str,
        desc: str,
        context: str,
        data: dict,
        supplier_vat: str = "",
        artikelcode: str = "",
    ) -> None:
        sup_norm = normalize_supplier_name(supplier_name)
        desc_u = str(desc or "").strip().upper()
        ctx_u = str(context or "").strip().upper()
        vat_norm = normalize_vat(supplier_vat or str(data.get("supplier_vat", "") or ""))
        art_u = str(artikelcode or data.get("artikelcode", "") or "").strip().upper()

        if art_u and len(art_u) >= 2:
            if vat_norm:
                k_va = (vat_norm, art_u, ctx_u)
                self.by_vat_artikel[k_va] = self._prefer_entry(self.by_vat_artikel.get(k_va), data)
            if sup_norm:
                k_sa = (sup_norm, art_u, ctx_u)
                self.by_supplier_artikel[k_sa] = self._prefer_entry(self.by_supplier_artikel.get(k_sa), data)

        if not desc_u:
            return
        if vat_norm:
            self.by_vat.setdefault(vat_norm, []).append((desc_u, ctx_u, data))
        if sup_norm:
            self.by_supplier_norm.setdefault(sup_norm, []).append((desc_u, ctx_u, data))
            self.by_context.setdefault(ctx_u, []).append((sup_norm, desc_u, data))

    def match(
        self,
        supplier_name: str,
        desc_to_match: str,
        threshold: float = 0.80,
        required_context: str = "",
        supplier_vat: str = "",
        artikelcode: str = "",
        confirmed_only_fuzzy: bool = True,
    ) -> Optional[dict]:
        """Sucht einen passenden Cache-Eintrag nach Priorität:
        1. Exakt über (Partita IVA / normalisierter Lieferant + Artikelcode + Kontext)
        2. Exakter Beschreibungstreffer über Partita IVA oder normalisierten Lieferantennamen
        3. Token-basiertes Fuzzy-Matching (standardmäßig NUR gegen bestätigte Einträge)
        """
        ctx_u = str(required_context or "").strip().upper()
        vat_norm = normalize_vat(supplier_vat)
        sup_norm = normalize_supplier_name(supplier_name)
        art_u = str(artikelcode or "").strip().upper()
        desc_u = str(desc_to_match or "").strip().upper()

        if not sup_norm and not vat_norm:
            return None

        is_aux = bool(desc_u) and is_generic_auxiliary(desc_u)

        # 1. Exakter Artikelcode-Treffer (höchste Präzision bei Großhändlern/Stammartikeln)
        if art_u and len(art_u) >= 2 and not is_aux:
            if vat_norm and (vat_norm, art_u, ctx_u) in self.by_vat_artikel:
                return self.by_vat_artikel[(vat_norm, art_u, ctx_u)]
            if sup_norm and (sup_norm, art_u, ctx_u) in self.by_supplier_artikel:
                return self.by_supplier_artikel[(sup_norm, art_u, ctx_u)]

        if not desc_u or is_aux:
            return None

        # 2. Kandidatensammlung nach Partita IVA und normalisiertem Lieferantenname
        candidates: List[Tuple[str, dict]] = []
        seen_ids = set()

        def _collect(entries: List[Tuple[str, str, dict]]) -> None:
            for k_desc, k_ctx, data in entries:
                if k_ctx != ctx_u:
                    continue
                marker = (k_desc, id(data))
                if marker not in seen_ids:
                    seen_ids.add(marker)
                    candidates.append((k_desc, data))

        if vat_norm:
            _collect(self.by_vat.get(vat_norm, []))
        if sup_norm:
            _collect(self.by_supplier_norm.get(sup_norm, []))

        # Teilstring-Fallback auf normalisierte Namen (z. B. "ALPERIA" vs. "ALPERIA SMART SERVICES")
        if not candidates and sup_norm:
            for k_supp_norm, k_desc, data in self.by_context.get(ctx_u, []):
                if len(k_supp_norm) >= 5 and len(sup_norm) >= 5 and (k_supp_norm in sup_norm or sup_norm in k_supp_norm):
                    marker = (k_desc, id(data))
                    if marker not in seen_ids:
                        seen_ids.add(marker)
                        candidates.append((k_desc, data))

        if not candidates:
            return None

        # 3. Exakter Beschreibungstreffer (auch bei unterschiedlicher Rechtsform-Schreibweise / gleicher P.IVA)
        exact_hit: Optional[dict] = None
        for k_desc, data in candidates:
            if k_desc == desc_u:
                exact_hit = self._prefer_entry(exact_hit, data)
        if exact_hit is not None:
            return exact_hit

        # 4. Token-basiertes Fuzzy-Matching (standardmäßig nur aus bestätigten Einträgen!)
        best_match: Optional[dict] = None
        highest_score = 0.0
        for k_desc, data in candidates:
            if confirmed_only_fuzzy and not data.get("confirmed", False):
                continue
            score = description_similarity_score(desc_u, k_desc)
            if score >= threshold:
                is_better = score > highest_score or (
                    score == highest_score
                    and best_match is not None
                    and data.get("confirmed")
                    and not best_match.get("confirmed")
                )
                if is_better:
                    highest_score = score
                    best_match = data

        return best_match
