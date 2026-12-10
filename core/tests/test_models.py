from django.core.exceptions import ValidationError
from django.test import TestCase

from core.models import DataSource


class DataSourceCleanTest(TestCase):
    def test_clean_unknown_backend_type(self):
        data_source = DataSource(name="Test", type="svn", source_url="https://example.com/repo")
        with self.assertRaisesMessage(ValidationError, "Unknown backend type: svn") as cm:
            data_source.clean()
        self.assertEqual(["type"], list(cm.exception.message_dict))

    def test_clean_local_source_with_remote_scheme(self):
        for source_url in ("https://example.com/data", "http://example.com/data", "git://example.com/data", "FTP://x"):
            with self.subTest(source_url=source_url):
                data_source = DataSource(name="Test", type="local", source_url=source_url)
                with self.assertRaisesMessage(
                    ValidationError, "URLs for local sources must start with file:// (or should not have one)"
                ) as cm:
                    data_source.clean()
                self.assertEqual(["source_url"], list(cm.exception.message_dict))

    def test_clean(self):
        cases = {
            "local with file scheme": ("local", "file:///tmp/data"),
            "local with upper case file scheme": ("local", "FILE:///tmp/data"),
            "local without scheme": ("local", "/tmp/data"),
            "git with https": ("git", "https://example.com/repo.git"),
            "git with ssh": ("git", "ssh://git@example.com/repo.git"),
        }
        for label, (type_, source_url) in cases.items():
            with self.subTest(label):
                DataSource(name="Test", type=type_, source_url=source_url).clean()

    def test_clean_empty_type(self):
        # A blank type is reported by field validation, `clean()` must not crash on it
        DataSource(name="Test", type="", source_url="https://example.com/repo").clean()

    def test_full_clean_empty_type(self):
        with self.assertRaisesMessage(ValidationError, "This field cannot be blank.") as cm:
            DataSource(name="Test", type="", source_url="https://example.com/repo").full_clean()
        self.assertEqual(["type"], list(cm.exception.message_dict))
