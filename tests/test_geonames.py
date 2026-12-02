"""Offline tests for parsing GeoNames archives and publishing a complete snapshot."""

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import requests

from src.extract import geonames


def row(country: str, feature_class: str = "P", feature_code: str = "PPL") -> str:
    """Build a 19-field source row with a quoted UTF-8 name and empty population."""
    return "\t".join(["123", '"Baĥré', "Bahre", "بحر", "34", "36", feature_class,
                      feature_code, country, "CY", "01", "", "", "", "", "", "37",
                      "Asia/Beirut", "2026-01-01"])


def archive_bytes(member: str, content: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(member, content)
        archive.writestr("readme.txt", b"Archive information")
    return buffer.getvalue()


def response(code: str, body: bytes, status: int = 200) -> requests.Response:
    result = requests.Response()
    result.url = f"{geonames.DUMP_URL}/{code}.zip"
    result.status_code = status
    result.headers["Content-Length"] = str(len(body))
    result.raw = io.BytesIO(body)
    return result


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "LB.zip"

    def test_count_all_rows_and_only_feature_class_p(self):
        rows = [row("LB"), row("LB", "A", "PPL"), row("LB", "P", "PPLC"), row("LB", "H", "STM")]
        self.path.write_bytes(archive_bytes("LB.txt", "\r\n".join(rows).encode()))
        self.assertEqual(geonames.count_records(self.path, "LB"), (4, 2))

    def test_wrong_primary_country_even_when_alternate_country_matches(self):
        self.path.write_bytes(archive_bytes("CY.txt", row("TR").encode()))
        with self.assertRaisesRegex(ValueError, "CY.txt line 1: expected country CY, found 'TR'"):
            geonames.count_records(self.path, "CY")

    def test_reject_unreadable_zip_and_bad_member_crc(self):
        data = archive_bytes("LB.txt", row("LB").encode())
        for broken in (b"not a zip", data[:-30]):
            with self.subTest(broken=broken[:12]), self.assertRaises(zipfile.BadZipFile):
                self.path.write_bytes(broken)
                geonames.count_records(self.path, "LB")
        self.path.write_bytes(data.replace(b"Archive information", b"Archive informatioX"))
        with self.assertRaisesRegex(ValueError, "CRC check failed for readme.txt"):
            geonames.count_records(self.path, "LB")

    def test_reject_wrong_member_bad_width_empty_and_invalid_utf8(self):
        for name, content in (("TR.txt", row("TR").encode()), ("LB.txt", b""),
                              ("LB.txt", (row("LB") + "\nshort\trow").encode()),
                              ("LB.txt", row("LB").encode() + b"\xff")):
            with self.subTest(name=name, content=content), self.assertRaises(ValueError):
                self.path.write_bytes(archive_bytes(name, content))
                geonames.count_records(self.path, "LB")


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "geonames"
        self.session = Mock(spec=requests.Session)

    def replies(self, copies=1):
        return [response(code, archive_bytes(f"{code}.txt", ((row(code) + "\n") * copies).encode()))
                for code in geonames.COUNTRIES]

    def run_extract(self, replies):
        self.session.get.side_effect = replies
        return geonames.extract(self.session, self.output)

    def files(self):
        return {p.name: p.read_bytes() for p in self.output.iterdir()}

    def test_rerun_replaces_snapshot_and_verifies_manifest(self):
        path = self.run_extract(self.replies())
        replies = self.replies(copies=2)
        originals = [reply.raw.getvalue() for reply in replies]
        self.assertEqual(self.run_extract(replies), path)
        files = self.files()
        self.assertEqual(set(files), {"manifest.json", "LB.zip", "TR.zip", "CY.zip"})
        manifest = json.loads(files["manifest.json"])
        self.assertEqual(manifest["total_records"], 6)
        self.assertEqual(manifest["populated_place_records"], 6)
        for code, original, entry in zip(geonames.COUNTRIES, originals, manifest["countries"], strict=True):
            self.assertEqual(entry["country_code"], code)
            self.assertEqual(entry["source_url"], f"{geonames.DUMP_URL}/{code}.zip")
            self.assertEqual(datetime.fromisoformat(entry["downloaded_at_utc"]).tzinfo, UTC)
            self.assertEqual(files[entry["path"]], original)
            self.assertEqual(entry["size_bytes"], len(original))
            self.assertEqual(entry["sha256"], hashlib.sha256(original).hexdigest())
            self.assertEqual((entry["total_records"], entry["populated_place_records"]), (2, 2))
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_late_failures_preserve_previous_files(self):
        self.run_extract(self.replies())
        before = self.files()
        short = self.replies()[-1]
        short.headers["Content-Length"] = str(int(short.headers["Content-Length"]) + 1)
        for failure in (short, response("CY", b"", 503), requests.Timeout("timed out"),
                        response("CY", b"truncated ZIP"), response("CY", b"partial", 206)):
            with self.subTest(failure=failure), self.assertRaisesRegex(geonames.ExtractionError, "CY"):
                self.run_extract([*self.replies(copies=2)[:2], failure])
            self.assertEqual(self.files(), before)
            self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_failed_first_run_does_not_publish_partial_snapshot(self):
        with self.assertRaisesRegex(geonames.ExtractionError, "TR"):
            self.run_extract([self.replies()[0], requests.ConnectionError("interrupted")])
        self.assertEqual(list(self.output.parent.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
