"""Exercise both real extractors through the integrated entry point with offline responses."""

import hashlib
import io
import json
from datetime import date, datetime
from urllib.parse import urlencode
from zipfile import ZipFile

import pytest
import requests

from src.extract import integrated, usgs

START, END = date(2024, 1, 31), date(2024, 2, 1)
CLI_DATES = ["--start-date", str(START), "--end-date", str(END)]


def country_zip(code):
    buf = io.BytesIO()
    fields = ["1", "Place", "", "", "35", "34", "P", "PPL", code, "",
              "", "", "", "", "", "", "", "", "2024-01-01"]
    with ZipFile(buf, "w") as archive:
        archive.writestr(f"{code}.txt", "\t".join(fields).encode())
    return buf.getvalue()


def fake_get(session, url, *, params=None, **kwargs):
    response = requests.Response()
    response.url = url
    response.status_code = 200
    if url.endswith(".zip"):
        response.raw = io.BytesIO(country_zip(url.split("/")[-1][:2]))
        return response
    response.url += "?" + urlencode(params)
    first, last = [datetime.fromisoformat(params[k]) for k in ("starttime", "endtime")]
    events = []
    for hour in (0, 12):
        when = datetime(2024, 1, 31, hour, tzinfo=first.tzinfo)
        if first <= when <= last:
            events.append({"type": "Feature", "id": f"event-{hour}",
                           "properties": {"time": (when - usgs.EPOCH) // usgs.MS, "mag": 4, "type": "earthquake"},
                           "geometry": {"type": "Point", "coordinates": [35, 34]}})
    if url.endswith("/count"):
        body = {"count": len(events)}
    elif events:
        body = {"type": "FeatureCollection", "metadata": {"count": len(events)}, "features": events}
    else:
        response.status_code = 204
        response._content = b""
        return response
    response._content = json.dumps(body).encode()
    return response


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    # Exercise the source's split-window and empty-response formats on tiny fixtures.
    monkeypatch.setattr(usgs, "MAX_EVENTS", 1)
    monkeypatch.setattr(integrated, "PROJECT", tmp_path)
    monkeypatch.setattr(requests.Session, "get", fake_get)
    raw = tmp_path / "data" / "raw"
    summary = integrated.run_sources(START, END, raw, download=True)
    assert summary["status"] == "passed", summary
    return raw


def test_read_only_cli_never_uses_network_or_writes(snapshot, monkeypatch, capsys):
    def forbidden():
        pytest.fail("verification attempted to create an HTTP session")

    monkeypatch.setattr(usgs, "make_session", forbidden)

    def state():
        return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in snapshot.rglob("*") if p.is_file()}

    before = state()
    assert integrated.main(["verify", *CLI_DATES]) == 0
    sources = json.loads(capsys.readouterr().out)["sources"]
    assert sources["USGS"]["unique_event_ids"] == 2
    assert sources["USGS"]["checksums_passed"] == 7
    assert sources["GeoNames"]["populated_place_records"] == 3
    assert before == state()
    assert not (integrated.PROJECT / "logs").exists()


def manifest_path(raw):
    return raw / "usgs" / f"{START}_{END}" / "manifest.json"


@pytest.mark.parametrize(("damage", "message"), [
    ("missing file", "FileNotFoundError"), ("checksum", "SHA-256"), ("missing window", "count_"),
    ("boundary", "request parameters"), ("duplicate", "duplicate event IDs"),
    ("parent count", "child counts"), ("summary", "unique_event_ids"), ("location", "study rectangle"),
])
def test_detects_usgs_discrepancy_and_still_checks_geonames(snapshot, damage, message):
    path = manifest_path(snapshot)
    manifest = json.loads(path.read_bytes())
    entry = manifest["event_responses"][0]
    event_file = path.with_name(entry["path"])
    if damage == "missing file":
        event_file.unlink()
    elif damage == "checksum":
        event_file.write_bytes(event_file.read_bytes() + b" ")
    elif damage == "missing window":
        manifest["count_responses"].pop()
    elif damage == "boundary":
        entry["parameters"]["endtime"] = entry["parameters"]["starttime"]
    elif damage in ("duplicate", "location"):
        doc = json.loads(event_file.read_bytes())
        if damage == "duplicate":
            doc["features"][0]["id"] = "event-12"
        else:
            doc["features"][0]["geometry"]["coordinates"][0] = 0
        body = json.dumps(doc).encode()
        event_file.write_bytes(body)
        entry["sha256"] = hashlib.sha256(body).hexdigest()
    elif damage == "parent count":
        count = manifest["count_responses"][0]
        body = b'{"count": 3}'
        path.with_name(count["path"]).write_bytes(body)
        count.update(record_count=3, sha256=hashlib.sha256(body).hexdigest())
    else:
        manifest["summary"]["unique_event_ids"] += 1
    path.write_text(json.dumps(manifest), encoding="utf-8")
    report = integrated.run_sources(START, END, snapshot)
    assert report["status"] == "failed"
    assert message in report["sources"]["USGS"]["error"]
    assert report["sources"]["GeoNames"]["status"] == "passed"


def test_reports_country_failure_and_keeps_prior_reports(snapshot, capsys):
    path = snapshot / "geonames" / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["countries"][1]["populated_place_records"] += 1
    path.write_text(json.dumps(manifest), encoding="utf-8")
    for _ in range(2):
        assert integrated.main(["report", *CLI_DATES]) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["sources"]["USGS"]["status"] == "passed"
        assert "TR populated places" in result["sources"]["GeoNames"]["error"]
    reports = list((integrated.PROJECT / "logs").glob("*/summary.json"))
    assert len(reports) == 2
    for report in reports:
        assert json.loads(report.read_bytes())["status"] == "failed"
        assert report.with_name("run.log").is_file()


def test_failed_extraction_cannot_pass_using_previous_snapshot(snapshot, monkeypatch, capsys):
    def fail(*args):
        raise usgs.ExtractionError("simulated network outage")

    monkeypatch.setattr(usgs, "extract", fail)
    assert integrated.main(["extract", *CLI_DATES]) == 1
    sources = json.loads(capsys.readouterr().out)["sources"]
    assert sources["USGS"]["failed_phase"] == "extraction"
    assert "simulated network outage" in sources["USGS"]["error"]
    assert sources["GeoNames"]["status"] == "passed"
