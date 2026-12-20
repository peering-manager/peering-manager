from django.test import SimpleTestCase

from ..functions import parse_asn


class ParseASNTestCase(SimpleTestCase):
    def test_valid(self):
        for value in ("64512", "AS64512", "as64512", "As64512", " AS64512 ", "+64512", "64_512"):
            with self.subTest(value=value):
                self.assertEqual(64512, parse_asn(value))

    def test_invalid(self):
        for value in ("", "AS", "ASX", "AS-SET-1", "Router 1", "AS²", "1" * 5000):
            with self.subTest(value=value):
                self.assertIsNone(parse_asn(value))
