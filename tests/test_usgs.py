"""Offline tests for the production extractor using synthetic USGS response bodies."""

import hashlib
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import UTC, date, datetime
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from src.extract import usgs


JAN = date(2024, 1, 31)
FEB = date(2024, 2, 1)
WINDOW = next(usgs.monthly_windows(JAN, JAN))
FILTERS = {"eventtype": "earthquake", "minmagnitude": 4.0, "minlatitude": 32,
           "maxlatitude": 43, "minlongitude": 27, "maxlongitude": 43}


def feature(event_id="first", when=WINDOW.start):
    return {"type": "Feature", "id": event_id,
            "properties": {"time": (when - usgs.EPOCH) // usgs.MS, "mag": 4.0},
            "geometry": {"type": "Point", "coordinates": [35, 36, 7]}}


def collection(*events):
    return {"type": "FeatureCollection", "metadata": {"count": len(events)}, "features": events}


def response(doc=None, status=200):
    result = requests.Response()
    result.status_code = status
    result.url = "https://example.test/usgs"
    result._content = b"" if doc is None else (json.dumps(doc, indent=1) + "\r\n").encode()
    return result


class WindowTests(unittest.TestCase):
    def test_leap_day_partial_months_and_year_rollover(self):
        windows = list(usgs.monthly_windows(date(2023, 12, 31), date(2024, 3, 2)))
        self.assertEqual([w.filename_stem() for w in windows], [
            "2023-12-31_2023-12-31", "2024-01-01_2024-01-31",
            "2024-02-01_2024-02-29", "2024-03-01_2024-03-02"])
        for first, second in zip(windows, windows[1:]):
            last = datetime.fromisoformat(first.parameters()["endtime"])
            self.assertEqual(last + usgs.MS, second.start)

    def test_reversed_range(self):
        with self.assertRaises(ValueError):
            list(usgs.monthly_windows(FEB, JAN))

    def test_dry_run_is_offline(self):
        with patch.object(usgs, "make_session") as session, redirect_stdout(StringIO()) as output:
            self.assertEqual(usgs.main(["--start-date", str(JAN), "--end-date", str(FEB), "--dry-run"]), 0)
        session.assert_not_called()
        self.assertEqual(len(output.getvalue().splitlines()), 2)


class ValidationTests(unittest.TestCase):
    def test_closed_and_open_endpoints(self):
        for when in (WINDOW.start, WINDOW.stop - usgs.MS):
            self.assertEqual(usgs.validate_geojson(response(collection(feature(when=when))).content,
                                                  WINDOW, 1), ["first"])
        with self.assertRaisesRegex(ValueError, "out-of-window"):
            usgs.validate_geojson(response(collection(feature(when=WINDOW.stop))).content, WINDOW, 1)

    def test_malformed_envelopes_features_counts_and_ids(self):
        valid = collection(feature())
        for doc in ([], {}, {**valid, "features": {}}, {**valid, "metadata": {"count": True}},
                    collection(None), collection(feature(" ")), collection({**feature(), "geometry": {}}),
                    collection({**feature(), "type": "Point"}), collection({**feature(), "properties": None})):
            with self.subTest(doc=doc), self.assertRaises(ValueError):
                usgs.validate_geojson(response(doc).content, WINDOW, 1)
        with self.assertRaisesRegex(ValueError, "count disagreement"):
            usgs.validate_geojson(response(valid).content, WINDOW, 2)
        with self.assertRaises(ValueError):
            usgs.validate_geojson(b'{"type":', WINDOW, 1)


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.session = Mock(spec=requests.Session)

    def extract(self, replies, end=JAN):
        self.session.get.side_effect = replies
        return usgs.extract(self.session, JAN, end, FILTERS, self.root)

    def test_raw_bytes_provenance_rerun_and_empty_window(self):
        count, event = response({"count": 1}), response(collection(feature()))
        path = self.extract([count, event, response({"count": 0}), response(status=204)], FEB)
        manifest = json.loads(path.read_bytes())
        self.assertEqual(manifest["summary"], {"source_count": 1, "retrieved_count": 1,
                         "unique_event_ids": 1, "duplicate_event_ids": {}})
        for source, entry in [(event, manifest["event_responses"][0]), (count, manifest["count_responses"][0])]:
            self.assertEqual((path.parent / entry["path"]).read_bytes(), source.content)
            self.assertEqual(entry["sha256"], hashlib.sha256(source.content).hexdigest())
            self.assertEqual(entry["url"], source.url)
            self.assertEqual(datetime.fromisoformat(entry["extracted_at_utc"]).tzinfo, UTC)
        calls = self.session.get.call_args_list
        self.assertEqual(calls[0].args, (usgs.SERVICE + "/count",))
        self.assertEqual(calls[1].kwargs["params"], {**FILTERS, **WINDOW.parameters(),
                                                    "format": "geojson", "orderby": "time-asc"})
        self.assertEqual((path.parent / manifest["event_responses"][1]["path"]).read_bytes(), b"")
        self.assertEqual(path, self.extract([count, event, response({"count": 0}), response(collection())], FEB))
        self.assertEqual(len(list(path.parent.glob("*.geojson"))), 2)
        self.assertFalse(list(path.parent.glob("*.empty")))

    def test_failed_second_window_preserves_previous_snapshot(self):
        count, event = response({"count": 1}), response(collection(feature()))
        path = self.extract([count, event, response({"count": 0}), response(collection())], FEB)
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        for failure in (response(status=400), requests.Timeout("timed out"), response({"count": -1})):
            with self.subTest(failure=failure), self.assertRaisesRegex(usgs.ExtractionError, str(FEB)):
                self.extract([count, event, failure], FEB)
            self.assertEqual({p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}, before)
        self.assertEqual(list(self.root.iterdir()), [path.parent])

    def test_duplicate_ids_across_windows_prevent_publication(self):
        count = response({"count": 1})
        with self.assertRaisesRegex(usgs.ExtractionError, "Duplicate event IDs.*'first': 2"):
            self.extract([count, response(collection(feature())), count,
                          response(collection(feature(when=WINDOW.stop)))], FEB)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_open_period_is_marked_provisional(self):
        future = date(9998, 1, 1)
        self.session.get.side_effect = [response({"count": 0}), response(collection())]
        path = usgs.extract(self.session, future, future, FILTERS, self.root)
        self.assertEqual(json.loads(path.read_bytes())["status"], "provisional")

    @patch.object(usgs, "MAX_EVENTS", 1)
    def test_oversized_window_splits_and_reconciles_parent(self):
        count = response({"count": 1})
        replies = [response({"count": 2}), count, response(collection(feature())), count,
                   response(collection(feature("second", WINDOW.stop - usgs.MS)))]
        manifest = json.loads(self.extract(replies).read_bytes())
        self.assertEqual(manifest["summary"]["source_count"], 2)
        self.assertEqual(len(manifest["count_responses"]), 3)
        first, second = [r["parameters"] for r in manifest["event_responses"]]
        self.assertEqual(datetime.fromisoformat(first["endtime"]) + usgs.MS,
                         datetime.fromisoformat(second["starttime"]))
        replies[0] = response({"count": 3})
        with self.assertRaisesRegex(usgs.ExtractionError, "differs from parent"):
            self.extract(replies)


if __name__ == "__main__":
    unittest.main()
