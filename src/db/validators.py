import re
from pydantic import BaseModel, Field, field_validator


_CF_EVEN_MAP = {
    **{str(d): d for d in range(10)},
    **{chr(ord("A") + i): i for i in range(26)},
}
_CF_ODD_MAP = {
    "0": 1, "1": 0, "2": 5, "3": 7, "4": 9, "5": 13, "6": 15, "7": 17, "8": 19, "9": 21,
    "A": 1, "B": 0, "C": 5, "D": 7, "E": 9, "F": 13, "G": 15, "H": 17, "I": 19, "J": 21,
    "K": 2, "L": 4, "M": 18, "N": 20, "O": 11, "P": 3, "Q": 6, "R": 8, "S": 12, "T": 14,
    "U": 16, "V": 10, "W": 22, "X": 25, "Y": 24, "Z": 23,
}


def is_valid_partita_iva_checksum(piva: str) -> bool:
    """Prüft die italienische Partita IVA (11 Ziffern inkl. Luhn-ähnlicher Prüfziffer)."""
    if not re.fullmatch(r"\d{11}", piva):
        return False
    if piva == "00000000000":
        return False
    odd_sum = sum(int(piva[i]) for i in range(0, 10, 2))
    even_sum = 0
    for i in range(1, 10, 2):
        doubled = int(piva[i]) * 2
        if doubled > 9:
            doubled -= 9
        even_sum += doubled
    check_digit = (10 - ((odd_sum + even_sum) % 10)) % 10
    return check_digit == int(piva[10])


def is_valid_codice_fiscale(cf: str) -> bool:
    """Prüft italienischen Codice Fiscale (11 Ziffern für jur. Personen oder 16-stellig inkl. Prüfzeichen)."""
    if re.fullmatch(r"\d{11}", cf):
        return is_valid_partita_iva_checksum(cf)
    if not re.fullmatch(r"[A-Z]{6}\d{2}[ABCDEHLMPRST]\d{2}[A-Z]\d{3}[A-Z]", cf):
        return False
    total = 0
    for idx, ch in enumerate(cf[:15]):
        if idx % 2 == 0:  # 1-basierte ungerade Position
            total += _CF_ODD_MAP[ch]
        else:
            total += _CF_EVEN_MAP[ch]
    expected = chr(ord("A") + (total % 26))
    return cf[15] == expected


def is_valid_iban_mod97(iban: str) -> bool:
    """Prüft IBAN-Format und ISO-7064 Mod-97-Prüfziffer."""
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", iban):
        return False
    rearranged = iban[4:] + iban[:4]
    numeric = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in rearranged)
    return int(numeric) % 97 == 1


class ClientDataValidator(BaseModel):
    Kundenname: str = Field(..., min_length=1, description="Firmenname darf nicht leer sein.")
    Rechtsform: str = ""
    Beschreibung: str = ""
    Partita_IVA: str = ""
    Codice_Fiscale: str = ""
    Regime_Contabile: str = ""
    Liquidazione_IVA: str = ""
    Adresse: str = ""
    PEC: str = ""
    SDI: str = ""
    IBAN: str = ""

    @field_validator("Kundenname")
    @classmethod
    def validate_kundenname(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Firmenname darf nicht leer sein.")
        return v

    @field_validator("Partita_IVA")
    @classmethod
    def validate_partita_iva(cls, v: str) -> str:
        v = v.strip().upper().replace(" ", "")
        if v.startswith("IT"):
            v = v[2:]
        if not v:
            return ""
        if not re.fullmatch(r"\d{11}", v):
            raise ValueError("Partita IVA muss exakt aus 11 Ziffern bestehen.")
        if not is_valid_partita_iva_checksum(v):
            raise ValueError("Partita IVA hat eine ungültige Prüfziffer.")
        return v

    @field_validator("Codice_Fiscale")
    @classmethod
    def validate_codice_fiscale(cls, v: str) -> str:
        v = v.strip().upper().replace(" ", "")
        if not v:
            return ""
        if not is_valid_codice_fiscale(v):
            raise ValueError(
                "Codice Fiscale ist ungültig (erwartet 16 Zeichen mit gültigem Prüfzeichen oder 11 Ziffern)."
            )
        return v

    @field_validator("SDI")
    @classmethod
    def validate_sdi(cls, v: str) -> str:
        v = v.strip().upper().replace(" ", "")
        if not v:
            return ""
        if not re.fullmatch(r"[A-Z0-9]{7}", v):
            raise ValueError("SDI-Code (Codice Destinatario) muss exakt aus 7 alphanumerischen Zeichen bestehen.")
        return v

    @field_validator("PEC")
    @classmethod
    def validate_pec(cls, v: str) -> str:
        v = v.strip()
        if v and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v):
            raise ValueError("PEC muss eine gültige E-Mail-Adresse sein (mit '@' und Punkt).")
        return v

    @field_validator("IBAN")
    @classmethod
    def validate_iban(cls, v: str) -> str:
        v = v.strip().replace(" ", "").upper()
        if not v:
            return ""
        if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{11,30}", v):
            raise ValueError("IBAN hat ein ungültiges Format (z. B. IT60...).")
        if not is_valid_iban_mod97(v):
            raise ValueError("IBAN hat eine ungültige Mod-97-Prüfziffer.")
        return v
