import tempfile
from pathlib import Path

from django.test import TestCase

from core.models import DataFile, DataSource


class DataFileTest(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        self.outside = Path(tmp.name, "outside.txt")
        self.outside.write_text("secret")
        self.root = Path(tmp.name, "root")
        self.root.mkdir()

        Path(self.root, "inside.txt").write_text("data")
        Path(self.root, "file_link.txt").symlink_to(self.outside)
        Path(self.root, "dir_link").symlink_to(tmp.name)

        self.source = DataSource.objects.create(name="Local", type="local", source_url=str(self.root))

    def test_skip_outside_source(self):
        self.source.synchronise()
        files = list(self.source.datafiles.values_list("path", flat=True))
        self.assertEqual(files, ["inside.txt"])

    def test_write_refused_outside_source(self):
        for path in ("file_link.txt", "dir_link/outside.txt", "../outside.txt", str(self.outside)):
            with self.subTest(path=path), self.assertRaises(FileNotFoundError):
                DataFile(source=self.source, path=path, data=b"pushed").write_to_disk(self.root, overwrite=True)
        self.assertEqual(self.outside.read_text(), "secret")

        DataFile(source=self.source, path="inside.txt", data=b"pushed").write_to_disk(self.root, overwrite=True)
        self.assertEqual(Path(self.root, "inside.txt").read_text(), "pushed")
