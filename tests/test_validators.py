import unittest

from pydantic import ValidationError

from src.db.validators import (
    ClientDataValidator,
    is_valid_codice_fiscale,
    is_valid_iban_mod97,
    is_valid_partita_iva_checksum,
)


class TestValidators(unittest.TestCase):
    def test_partita_iva_checksum(self):
        self.assertTrue(is_valid_partita_iva_checksum("12345678903"))
        self.assertFalse(is_valid_partita_iva_checksum("12345678901"))
        self.assertFalse(is_valid_partita_iva_checksum("00000000000"))

        v = ClientDataValidator(Kundenname="Firma", Partita_IVA="IT 12345678903")
        self.assertEqual(v.Partita_IVA, "12345678903")

        with self.assertRaises(ValidationError):
            ClientDataValidator(Kundenname="Firma", Partita_IVA="12345678901")

    def test_codice_fiscale(self):
        self.assertTrue(is_valid_codice_fiscale("RSSMRA85T10A562S"))
        self.assertTrue(is_valid_codice_fiscale("12345678903"))
        self.assertFalse(is_valid_codice_fiscale("RSSMRA85T10A562Z"))

        with self.assertRaises(ValidationError):
            ClientDataValidator(Kundenname="Firma", Codice_Fiscale="UNGUELTIG")

    def test_sdi_code(self):
        v = ClientDataValidator(Kundenname="Firma", SDI="m5uxcr1")
        self.assertEqual(v.SDI, "M5UXCR1")
        with self.assertRaises(ValidationError):
            ClientDataValidator(Kundenname="Firma", SDI="12345")

    def test_iban_mod97(self):
        self.assertTrue(is_valid_iban_mod97("IT60X0542811101000000123456"))
        self.assertFalse(is_valid_iban_mod97("IT61X0542811101000000123456"))
        v = ClientDataValidator(Kundenname="Firma", IBAN="it60 x054 2811 1010 0000 0123 456")
        self.assertEqual(v.IBAN, "IT60X0542811101000000123456")


if __name__ == "__main__":
    unittest.main()
