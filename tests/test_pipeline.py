"""End-to-end tests use real stages, temporary SQLite files and synthetic HTTP bodies."""

import io
import json
import sqlite3
from contextlib import closing
from urllib.parse import urlencode
from zipfile import ZipFile

import pytest
import requests

import run_pipeline as pipeline
from src.load import sqlite_loader
from src.transform import sqlite_staging

DATES = ["--start-date", "2024-01-01", "--end-date", "2024-01-01"]


def mock_sources(magnitude=4.5):
    def get(session, url, *, params=None, **kwargs):
        response = requests.Response()
        response.status_code = 200
        response.url = url
        if url.endswith(".zip"):
            code = url.split("/")[-1][:2]
            identifier = {"LB": 1, "TR": 3, "CY": 5}[code]
            data = io.BytesIO()
            with ZipFile(data, "w") as archive:
                rows = ["\t".join([str(identifier+i), "Town", "", "", "34", str(34+i), kind, feature,
                                  code, "", "", "", "", "", "0", "", "", "", "2024-01-01"])
                        for i, (kind, feature) in enumerate([("P", "PPL"), ("S", "BLDG")])]
                archive.writestr(f"{code}.txt", "\n".join(rows))
            data.seek(0)
            response.raw = data
        else:
            response.url += "?" + urlencode(params)
            events = [{"type": "Feature", "id": f"event-{i}",
                       "properties": {"time": 1704067200000+i, "type": "earthquake", "mag": magnitude, "place": "Town"},
                       "geometry": {"type": "Point", "coordinates": [34, 34, depth]}}
                      for i, depth in enumerate([10, 5, -1])]
            body = {"count": 3} if url.endswith("/count") else {
                "type": "FeatureCollection", "metadata": {"count": 3}, "features": events}
            response._content = json.dumps(body).encode()
        return response
    return get


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project with spaces"
    monkeypatch.setattr(pipeline, "PROJECT", root)
    # Any unexpected HTTP path, including a request through another Session method, fails.
    monkeypatch.setattr(requests.Session, "send", lambda *a, **kw: pytest.fail("unexpected network access"))
    monkeypatch.setattr(requests.Session, "get", mock_sources())
    return root


def cli(project, *options, code=0):
    prior = set((project/"logs").glob("pipeline-*"))
    assert pipeline.main([*DATES, *options]) == code
    folder, = set((project/"logs").glob("pipeline-*")) - prior
    report = json.loads((folder/"summary.json").read_bytes())
    assert report["run_id"] == folder.name and report["duration_seconds"] >= 0
    return report, (folder/"run.log").read_text(encoding="utf-8")


def database_state(project):
    with closing(sqlite3.connect((project/"data/warehouse/earthquakes.db").resolve().as_uri()+"?mode=ro", uri=True)) as db:
        return list(db.iterdump())


def test_fresh_full_and_repeated_offline_execution(project, monkeypatch):
    report, log = cli(project)
    assert report["mode"] == "full" and report["status"] == "passed"
    stages = report["stages"]
    assert list(stages) == ["extraction", "transformation", "quality", "warehouse"]
    last = report["started_at_utc"]
    for name, s in stages.items():
        assert s["status"] == "passed" and s["duration_seconds"] >= 0 and f"Starting {name}" in log
        assert last <= s["started_at_utc"] <= s["finished_at_utc"] <= report["finished_at_utc"]
        last = s["finished_at_utc"]
    assert stages["extraction"]["sources"]["USGS"]["retrieved_count"] == 3
    assert stages["transformation"]["scope"] == {"excluded": 3, "candidate": 3, "undetermined": 0}
    assert stages["quality"]["quarantined_records"] == 2
    assert stages["warehouse"]["fact_earthquake"] == 2
    assert stages["warehouse"]["dim_date"] == 1 and stages["warehouse"]["dim_populated_place"] == 3
    assert stages["warehouse"]["snapshot_id"] == stages["quality"]["snapshot_id"]
    assert stages["warehouse"]["integrity_check"] == "ok" and stages["warehouse"]["foreign_key_check"] == []
    before = database_state(project)
    raw = pipeline.protected_files(project, True)
    monkeypatch.setattr(requests.Session, "get", lambda *a, **kw: pytest.fail("offline HTTP request"))
    for _ in range(2):
        offline, _ = cli(project, "--reuse-raw")
        assert offline["mode"] == "reuse-raw" and offline["stages"]["warehouse"]["operation"] == "verified"
        assert database_state(project) == before and pipeline.protected_files(project, True) == raw


def test_generated_snapshot_text_is_utf8_lf_and_repeatable(project):
    first, _ = cli(project)
    data = project / "data"
    stage = data / "staging/milestone3"
    quality = data / "staging/milestone4" / first["stages"]["quality"]["snapshot_id"]
    paths = [p for p in stage.iterdir() if p.suffix != ".db"] + list(quality.iterdir())
    paths.extend((data / "raw").rglob("manifest.json"))
    original = {p: p.read_bytes() for p in paths}
    for report in (first, cli(project, "--reuse-raw")[0]):
        assert report["stages"]["quality"]["snapshot_id"] == quality.name
        summary = (project / "logs" / report["run_id"] / "summary.json").read_bytes()
        for body in [*original.values(), summary]:
            assert body.decode("utf-8").endswith("\n")
            assert b"\r" not in body and not body.startswith(b"\xef\xbb\xbf")
    assert original == {p: p.read_bytes() for p in paths}


def test_failed_sql_insert_keeps_published_snapshot_and_stops_pipeline(project, monkeypatch):
    cli(project)
    stage = project / "data/staging/milestone3"
    before = {p.name: p.read_bytes() for p in stage.iterdir()}
    warehouse = database_state(project)
    real_rows = sqlite_staging.sql_rows

    def duplicate_locator(lines):
        for row in real_rows(lines):
            yield row
            yield row

    monkeypatch.setattr(sqlite_staging, "sql_rows", duplicate_locator)
    report, _ = cli(project, "--reuse-raw", code=1)
    assert "UNIQUE constraint failed" in report["error"]
    assert report["stages"]["transformation"]["status"] == "failed"
    assert all(report["stages"][s]["status"] == "not_run" for s in ("quality", "warehouse"))
    assert before == {p.name: p.read_bytes() for p in stage.iterdir()}
    assert database_state(project) == warehouse


@pytest.mark.parametrize(("target", "stage_name"), [("transform", "transformation"),
                         ("run_quality", "quality"), ("load_current", "warehouse")])
def test_failed_stage_stops_pipeline_and_returns_nonzero(project, monkeypatch, target, stage_name):
    def fail(*args, **kwargs):
        raise RuntimeError("induced stage error")
    monkeypatch.setattr(pipeline, target, fail)
    result, log = cli(project, code=1)
    assert result["status"] == "failed" and "induced stage error" in result["error"]
    assert "Traceback" in log and "induced stage error" in log
    names = list(pipeline.STAGES)
    for index, name in enumerate(names):
        status = result["stages"][name]["status"]
        if index < names.index(stage_name):
            assert status == "passed"
        else:
            assert status == ("failed" if name == stage_name else "not_run")


def test_extraction_failure_never_uses_old_artifacts(project, monkeypatch):
    cli(project)
    before = database_state(project)
    calls = []
    def fail(session, url, **kwargs):
        calls.append(url)
        raise requests.ConnectionError("unavailable")
    monkeypatch.setattr(requests.Session, "get", fail)
    result, log = cli(project, code=1)
    assert len(calls) == 1 and calls[0].endswith("/count")
    assert result["stages"]["extraction"]["status"] == "failed" and "unavailable" in log
    assert result["stages"]["transformation"]["status"] == "not_run"
    assert database_state(project) == before


def test_new_snapshot_load_failure_preserves_entire_previous_database(project, monkeypatch):
    initial, _ = cli(project)
    before = database_state(project)
    monkeypatch.setattr(requests.Session, "get", mock_sources(magnitude=5.5))
    real_load = sqlite_loader.load_rows
    def fail_after_writes(db, data):
        real_load(db, data)
        raise sqlite3.IntegrityError("synthetic warehouse write failure")
    monkeypatch.setattr(sqlite_loader, "load_rows", fail_after_writes)
    result, _ = cli(project, code=1)
    assert result["stages"]["quality"]["snapshot_id"] != initial["stages"]["quality"]["snapshot_id"]
    assert result["stages"]["warehouse"]["status"] == "failed"
    assert database_state(project) == before


def test_corrupt_raw_fails_offline_verification(project):
    cli(project)
    path, = (project/"data/raw/usgs").rglob("events_*.geojson")
    path.write_bytes(path.read_bytes()+b" ")
    report, _ = cli(project, "--reuse-raw", code=1)
    assert report["stages"]["transformation"]["status"] == "not_run"
    assert "SHA-256" in report["error"]
