# Earthquake Activity and Nearby Populated Places in the Eastern Mediterranean (2020-2026)

Individual DSC 620 Data Engineering course project examining earthquake activity in the Eastern Mediterranean and its relationship to nearby populated places.

## Research question

How have the frequency and geographic distribution of earthquakes of magnitude 4.0 or greater changed in the Eastern Mediterranean from 2020 to 2026, and which populated places in Lebanon, Turkey and Cyprus are closest to their epicenters?

## Data sources

- **USGS** provides the earthquake catalog records, retrieved as GeoJSON through the [USGS Earthquake Catalog API](https://earthquake.usgs.gov/fdsnws/event/1/).
- **GeoNames** provides the populated-place data under the **Creative Commons Attribution 4.0 International** license. The project selects populated places from the country ZIP files for Lebanon (`LB`), Turkey (`TR`) and Cyprus (`CY`) and matches them to earthquake epicenters. [GeoNames gazetteer extracts](https://www.geonames.org/export/) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
- **Natural Earth** provides the public-domain country boundaries used in the dashboard’s offline map, from the 1:50m Admin 0 Countries dataset, version 5.1.1. [Map data](https://www.naturalearthdata.com/downloads/50m-cultural-vectors/50m-admin-0-countries-2/) · [Terms of use](https://www.naturalearthdata.com/about/terms-of-use/)

The USGS and GeoNames extractors run without an API key. The pipeline requires no project environment variables or `.env` file. The source URLs and production country list are constants in the extractors. The runner accepts the date range and offline mode as command-line options.

## Run the complete pipeline

From a fresh clone, open Windows PowerShell in the repository root. Create the Python 3.11 environment (tested with 3.11.9), install the pinned dependencies and run:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_pipeline.py
```

The default **full** run downloads the USGS catalog for January 1, 2020 through December 1, 2026 inclusive and the LB, TR and CY GeoNames archives. It verifies both sources, builds staging and nearest-place matches, validates and quarantines rows, then loads and verifies the warehouse. The runner creates the output directories and database as needed. Full runs require internet access and can produce different results when the providers revise their data.

To specify the production period explicitly, pass both dates as shown below. For another closed UTC range, change those dates. A full run refreshes the project’s GeoNames snapshot and publishes the warehouse for the selected period. Use a separate checkout for small live experiments when preserving a presentation warehouse.

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --start-date 2020-01-01 --end-date 2026-12-01
```

For an **offline demonstration**, use the matching local USGS range directory and the local GeoNames production snapshot. This verifies the existing raw files, then executes the same transformation, quality and warehouse stages.

```powershell
.\.venv\Scripts\python.exe run_pipeline.py --reuse-raw --start-date 2020-01-01 --end-date 2026-12-01
.\.venv\Scripts\python.exe -m src.load --verify-only
.\.venv\Scripts\python.exe -m pytest
```

| Stage | Output | Verification |
|---|---|---|
| Extract and verify | `data/raw/usgs/<start>_<end>/` and `data/raw/geonames/` | Source counts, checksums, date windows, event IDs, ZIP integrity, country codes and populated-place counts. |
| Transform and join | `data/staging/milestone3/` | Manifest hashes, profile, scope counts, one analytical row per earthquake and SQLite counts reconciled with JSONL. |
| Quality | `data/staging/milestone4/<snapshot_id>/` and SQLite quality tables | Input profile hash, accepted parents, quarantine findings and row reconciliation. |
| Load and verify | `data/warehouse/earthquakes.db` | Current quality snapshot, complete row projections against accepted inputs, unique keys, database integrity and foreign keys. |

Each execution writes a unique `logs/pipeline-<UTC timestamp>-<suffix>/` directory containing `run.log` and `summary.json`. The directory name is the run identifier. The console prints the result and summary path. The JSON records mode, dates, timings, stage statuses, source manifests, profile and snapshot identifiers, counts and SQLite checks. A failed stage stops the run with a nonzero exit status. The log retains error details and later stages are marked `not_run`.

Quality metadata and the warehouse load share a SQLite transaction in the integrated runner. If loading or final verification fails, the previous database selection and analytical rows remain intact. Completed raw and staging files may remain for diagnosis or a retry. Consumers select warehouse data through the committed snapshot metadata. Identical offline reruns may create fresh execution logs while retaining the same analytical rows and keys.

Generated datasets, SQLite files, backups, run logs and the local virtual environment are intentionally excluded from Git. A fresh clone can build the warehouse with the full command above. The dashboard uses the committed local warehouse.

## Continuous Integration (Bonus Extension)

The `Earthquake Explorer CI` workflow runs on every push, on pull requests and on manual runs from the Actions tab. One GitHub-hosted Ubuntu job sets up Python 3.11, installs and checks `requirements.txt`, runs the complete pytest suite, then runs the small end-to-end pipeline as a separate step. These two automatic checks on each push implement the DSC 620 CI bonus.

The smoke test calls the production pipeline CLI with a temporary project directory. Synthetic HTTP responses supply three USGS events and six GeoNames records across the Lebanon, Turkey and Cyprus ZIP files. This keeps the check reproducible from a clean clone and independent of live catalog revisions. The real extractors save the raw bytes and verify their manifests. Transformation stages three earthquakes, three populated places and three nearest-place rows. Quality quarantines the negative-depth event and its match. The loader produces two facts, three places and one date.

The test checks the event-to-place and date relationships, business keys, SQLite integrity and foreign keys. It repeats the extraction and compares every fact and dimension column, including surrogate keys. Two further runs reuse the preserved raw files and compare the complete warehouse state. All pipeline files, logs and backups live under pytest's temporary directory.

To reproduce the workflow from the repository root with a Python 3.11 virtual environment active, run:

```shell
python -m pip install -r requirements.txt
python -m pip check
python -m pytest
python -m pytest -q -s tests/test_pipeline.py::test_ci_smoke
```

**Verified run.** Earthquake Explorer CI succeeded for commit `e4abf25` on GitHub-hosted Ubuntu with Python 3.11. The complete pytest suite passed all 121 tests. The dedicated end-to-end smoke step passed its one test, covering extraction, transformation, quality validation, quarantine, warehouse loading and idempotency. [Workflow run 47151458273](https://github.com/elissaelhaber/DSC620-Earthquake-Project/actions/runs/47151458273) · [Pytest screenshot](docs/screenshots/github-actions-pytest.png) · [Smoke-test screenshot](docs/screenshots/github-actions-smoke-test.png)

For later pushes, open **Actions → Earthquake Explorer CI**, select the run for your commit, then open **Tests and pipeline smoke**. Expand either test step to inspect its log. A failing check marks the step and job red.

## Milestone 7 dashboard

From the project root, install the pinned dependencies in the Python 3.11 environment and start the application. These commands work in Windows CMD and PowerShell.

```bat
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe dashboard/app.py
```

Open the [local earthquake explorer](http://127.0.0.1:8050/). Press Ctrl+C in the terminal to stop the server. Install packages before an offline demonstration. The application serves its scripts, styles and map locally.

![Running earthquake explorer showing the monthly frequency spike, epicenters, magnitude distribution and event records](docs/screenshots/earthquake-explorer.png)

Select a UTC year, minimum magnitude and country of the **nearest matched populated place**. The three filters update the event count, maximum and average magnitude, matched count, all charts and the event table together. **Reset filters** also clears the table search.

| View | How to read it |
|---|---|
| Monthly earthquake frequency | Each bar counts events in one UTC month, including zero-count months. Hover to inspect a count. February 2023 had the highest count in this snapshot, with 469 of the 1,414 events. December 2026 covers December 1 only. |
| Earthquake epicenters | Points use the stored epicenter coordinates. Color and size show magnitude. Hover for UTC time, depth, nearest place, its country and surface distance. |
| Magnitude distribution | Bars count events in half-magnitude intervals. For example, the first bin includes 4.0 and ends just below 4.5. |
| Earthquake records | Rows initially show the newest event first. Click a heading to sort, use the page controls to browse, or search for a place, country or USGS event ID. Search narrows the table alone. Depth and distance are displayed to two decimals. |

**Warehouse dependency.** Each filter update opens `data/warehouse/earthquakes.db` with SQLite `mode=ro`, checks the current quality and warehouse receipts, and joins the fact table to both dimensions in one read transaction. Connections close after reading. Events are read fresh on each filter change or browser refresh. The dashboard caches only the bundled map geometry. If the database is missing or the receipts disagree, the page displays setup instructions.

**Time coverage.** The warehouse records event dates and a snapshot ID. For the verified production receipts, the dashboard uses the documented January 1, 2020–December 1, 2026 observation window, including the final month with zero events. For an unfamiliar receipt, it labels the first and last stored event dates and fills only the intervening months. The partial 2026 count needs a comparable observation window for year-to-year comparisons.

**Geographic interpretation.** The fixed USGS rectangle spans 32–43° N and 27–43° E, with minimum magnitude 4.0. Matches use eligible GeoNames candidates in Lebanon, Turkey and Cyprus. An epicenter may be offshore or across a border from its matched place, and a settlement outside these three datasets may be closer. Reported zero population does not establish that a place is uninhabited. Proximity alone cannot establish damage, exposure or seismic risk. The results describe the stored snapshot and may differ from later source revisions.

Run the dashboard tests against temporary synthetic warehouses, or run the full project suite.

```bat
.\.venv\Scripts\python.exe -m pytest tests/test_dashboard.py
.\.venv\Scripts\python.exe -m pytest
```

## Current status

Milestones 1–8 are complete, including the dashboard and GitHub Actions CI. The verified production USGS snapshot covers January 1, 2020 through December 1, 2026 inclusive (UTC), so 2026 is a partial observation year. The production GeoNames snapshots cover Lebanon, Turkey and Cyprus.

Milestone 6.5 added relational staging and standardized generated text. In two verified Windows runs with `--reuse-raw`, the first LF build advanced the quality snapshot from `6f15a3e836fd…` to `491b804d2083…`. The second reused that ID. Both matched the pre-change warehouse rows and keys exactly, with 1,414 facts, 59,622 places and 686 dates.

The original proposal used a USGS query with `starttime=2024-01-01`, `endtime=2026-11-10` and a 200-event limit. Its GeoNames sample covered Lebanon alone. The preserved proposal evidence includes:

- 200 USGS earthquake records in `data/raw/usgs_earthquakes.geojson`.
- 3,723 GeoNames Lebanon populated-place records in `data/raw/geonames_LB.zip`.
- Two 50-record proof CSVs in `data/proof/`.
- `data/raw/manifest.json`, recording source URLs, checksums, record counts, and extraction details.

## Environment

The existing local virtual environment uses Python 3.11.9. Activate it on Windows PowerShell with:

```powershell
.\.venv\Scripts\Activate.ps1
```

The extractors use the existing `requests==2.34.2` installation and its urllib3 dependency.

## Milestone 3 profile, staging and nearest-place join

From the project root, run the offline transformation and test suite with Python 3.11.9:

```powershell
.\.venv\Scripts\python.exe -m src.transform --start-date 2020-01-01 --end-date 2026-12-01
.\.venv\Scripts\python.exe -m pytest
```

The dates select one complete production USGS snapshot. The transformer reads the three country ZIPs from the GeoNames production manifest. It checks the manifest-listed file hashes and reconciles input counts before publishing the full output directory at `data/staging/milestone3/`. A rerun replaces that directory as a unit. The Python standard library supplies the parser, profiler, and geographic index.

| Output | Contents |
|---|---|
| `earthquakes.jsonl` | One typed row per source feature, including invalid and duplicate rows. |
| `populated_places.jsonl` | One typed row per class-P record, including flagged candidates. |
| `earthquake_nearest_places.jsonl` | One row per earthquake with its attributes, match status, nearest ID, country, name and distance in km. |
| `staging.db` | Relational copy of the three typed JSONL datasets. The two source tables and the derived match table are built before publishing the directory. |
| `source_issues.jsonl` | Source rows with a blocking issue or an advisory warning, including out-of-scope geographic rows with independent quality issues. |
| `profile.md` and `profile.json` | Readable findings and machine-readable counts, distributions, input manifest hashes and join reconciliation. |

### Inspect staging in DBeaver

Create a **New Database Connection**, select **SQLite**, and browse to `data/staging/milestone3/staging.db`. Expand **Tables** or open a SQL Editor on this connection. Disconnect before rerunning the pipeline on Windows so the snapshot directory can be replaced, then reconnect to see the new tables.

| SQLite table | JSONL dataset | Verified rows |
|---|---|---:|
| `stg_usgs_earthquakes` | `earthquakes.jsonl` | 1,414 |
| `stg_geonames_populated_places` | `populated_places.jsonl` | 59,622 |
| `stg_earthquake_nearest_places` | `earthquake_nearest_places.jsonl` | 1,414 |

```sql
SELECT 'USGS earthquakes' AS dataset, COUNT(*) AS rows FROM stg_usgs_earthquakes
UNION ALL SELECT 'GeoNames candidates', COUNT(*) FROM stg_geonames_populated_places
UNION ALL SELECT 'Nearest-place matches', COUNT(*) FROM stg_earthquake_nearest_places;
```

The tables represent the existing two sources and their derived join. Each row has a primary key of `(source_file, source_row)` and a nonunique index on its source business key. Nullable columns expose text, integers and measured values directly. The `issues` and `warnings` columns contain JSON arrays. `record_json` retains the complete staged line, including the exact decimal value if a source integer falls outside SQLite's signed 64-bit range and its SQL projection is NULL. Milestone 4 continues to validate the JSONL files.

Of 134,863 geographic records, 75,241 belonged to known feature classes outside class P. The profile and quality report count these as scope exclusions. All 59,622 class-P candidates passed quality validation. A table build or count failure stops transformation before publication, preserving the prior snapshot.

### Snapshot portability

New production manifests, staging and quality text files, and JSON run summaries use UTF-8 with LF line endings. Offline runs use the original manifest and source bytes. The quality ID includes hashes of staged and accepted files, so rebuilding a Windows CRLF snapshot with LF can produce a new ID once. Earlier quality snapshots retain their files and validation timestamps.

Identical inputs on the same platform reproduce the analytical state. Across platforms, math-library differences can affect the last digits of unrounded Haversine distances and consequently the snapshot ID. Compare source keys, match assignments and measurements when checking another platform. The quality rule checks distance against the endpoint calculation within 0.000001 km. Execution times, run identifiers and local paths can differ between runs.

### Transformation rules

| Rule | Implementation and reason |
|---|---|
| Study cohort | An eligible event has type `earthquake`, magnitude ≥ 4.0, latitude 32–43° N and longitude 27–43° E, with endpoints included. These reproduce the proposal's extraction rectangle. Candidate places can be anywhere in the three selected countries, including outside the rectangle. |
| Time | Interpret integer Unix milliseconds in UTC. Derive the calendar date and year from the UTC instant and check the inclusive study dates. This avoids local-time shifts at midnight. |
| Typed staging | JSON Lines stores numeric measurements as numbers, GeoNames IDs and population as integers, and USGS IDs as strings. Times use UTC ISO 8601 with milliseconds and dates use YYYY-MM-DD. Unparseable or absent measurements become JSON null. Finite parsed out-of-range values remain visible with flags. |
| Required earthquake fields | ID, timestamp, magnitude, depth, both coordinates, event type and valid feature/point structure determine eligibility. A missing place description receives an advisory warning. Milestone 3 preserves depth relative to the source reference level and flags negative values during staging. In Milestone 4, a negative depth fails the nonnegative-depth rule, so both the rejected earthquake and its dependent earthquake-to-place match are quarantined. Milestone 5 loads only accepted analytical records. Source descriptions do not determine a match. |
| Place scope | The official feature class `P` selects populated-place candidates. Other recognized classes contribute to explicit out-of-scope counts. Unknown classes have their own count and flag. Neither an administrative area nor a building becomes a place candidate based on its name. |
| Place quality | Require a positive integer ID, nonblank name, country matching the ZIP, feature code, usable coordinates and well-formed source row. Coordinates must be finite with latitude in [−90, 90] and longitude in [−180, 180]. Malformed UTF-8, field counts, feature codes and invalid numeric values are flagged. Unexpected optional elevation, DEM and modification-date formats receive warnings. |
| Population | Preserve positive and zero integers and label them separately. A reported zero does not establish that a settlement is uninhabited. A blank becomes null with status `missing`; it remains eligible because population is optional for spatial matching. Negative integers are retained and flagged. Malformed population text becomes null with status `invalid`. Both cases block matching. No population threshold or imputation is applied. |
| Duplicate IDs | Flag every occurrence, including the first. Check USGS IDs across all selected event files and numeric GeoNames IDs across all classes and countries. This prevents an arbitrary source row from winning a match. |
| Audit trail | Every projected row carries a raw-relative `source_file` and a one-based `source_row`: feature position for GeoJSON or line number in the ZIP's country text member. These locate the original values. Blocking flags are listed in `issues`; advisory `warnings` leave the row eligible. The issue listing is available for Milestone 4 review. |
| Surface distance | Calculate Haversine great-circle distance using the earthquake's epicenter, the place coordinates and mean Earth radius 6,371.0088 km. Distance uses latitude and longitude only. No maximum distance is imposed. |
| Nearest candidate | Search eligible places in one-degree groups. For each group, center distance minus the group's maximum radius is a lower bound by the triangle inequality. Search groups in that order and stop when the rest cannot improve the best distance. Equal computed distances select the smallest numeric GeoNames ID. The result is limited to the three country datasets; a settlement elsewhere may be closer. |
| Join cardinality | Preserve each earthquake source row exactly once, in source order. Invalid earthquakes and events with no eligible candidates retain null match fields and an explicit reason. Several earthquakes may share a nearest place. Matched plus unmatched must equal the staged earthquake count. |

The profile summarizes finite parsed measurements using minimum, quartiles, median, mean, 95th percentile and maximum. Percentiles use linear interpolation. Distance statistics include matched rows only.

## Milestone 4 quality checks and SQLite quarantine

Run the quality stage from the project root against an existing Milestone 3 snapshot. It reads the three staged datasets, the source-issues file, the profile and its two pinned production manifests. The command prints the path to the published quality report.

```powershell
.\.venv\Scripts\python.exe -m src.quality
.\.venv\Scripts\python.exe -m pytest
```

| Dataset | Blocking checks and purpose |
|---|---|
| Earthquakes | Require a unique nonblank event ID, earthquake type, UTC timestamp in the inclusive extraction period, and a matching calendar date. Require finite magnitude ≥ 4.0 and coordinates within both geographic and study bounds (32–43° N, 27–43° E). These checks preserve the study cohort. A supplied depth must be finite and nonnegative. Absent depth alone is allowed at this stage. |
| Populated places | Require a unique positive integer GeoNames ID, a nonblank name, LB/TR/CY country code, class P, candidate scope and finite coordinates within global bounds. A supplied population must be a nonnegative integer and agree with its staged status. Both zero and missing population are allowed. |
| Analytical matches | Require at most one row per event ID, a matched status and keys present in both accepted parent datasets. Check that copied earthquake attributes and place labels agree with those parents. Require finite nonnegative distance and agreement with the endpoint Haversine calculation within 0.000001 km for numerical precision. An invalidated relationship goes to quarantine with its reasons. |
| Reconciliation | Check counts against the source manifests identified by the Milestone 3 profile, including the candidate/other/undetermined partition per country. Check analytical coverage against physical earthquake source rows so a missing event cannot hide behind an equal total. An inconsistent snapshot fails publication. |

Each physical staging row goes to either its accepted dataset or quarantine. Duplicate keys reject every occurrence. Applicable Milestone 3 blocking flags carry forward, including flags for invalid source text that became null during parsing. Missing depth alone is treated as optional. Other known GeoNames feature classes contribute to scope-exclusion counts. Their source issues are recorded as advisories. A record with undetermined feature class is accounted for separately and sent to quarantine.

**Verified production results, January 1, 2020 through December 1, 2026.** All 1,414 earthquake rows, 59,622 candidate rows and 1,414 analytical rows passed. All events matched, with zero orphan relationships and zero quarantined records. The 134,863 GeoNames source rows reconciled to 59,622 candidates and 75,241 scope exclusions.

| Review warning | Verified occurrences | Interpretation |
|---|---:|---|
| Reported zero population | 47,252 | One advisory per candidate. Zero alone cannot establish that a settlement is uninhabited. The other 12,370 candidates reported positive population. |
| Nearest-place distance ≥ 100 km | 96 | Review geographic coverage of the three country datasets. The threshold leaves the match eligible. |
| Missing feature code outside scope | 2 | Hipodrom in Turkey and Paphos in Cyprus have known non-P classes. Their locators are in the warning log. |
| Concentration at exactly 10 km depth | 1 | One dataset-level advisory when at least half of measured nonnegative depths equal 10 km. Here 859 of 1,414 did. All 859 remain eligible. |

The two review thresholds are project choices. The warning total is **47,351 occurrences**, including the single distribution-level observation. The report retains both the number of rejected records and the number of blocking rule findings.

### Outputs for warehouse loading

The directory `data/staging/milestone4/<snapshot_id>/` contains `accepted_earthquakes.jsonl`, `accepted_populated_places.jsonl`, `accepted_earthquake_nearest_places.jsonl`, `warnings.jsonl`, `quality_report.json` and `summary.md`. The JSON report records the period, input and accepted-file checksums, per-country scope counts, acceptance and quarantine counts, match counts, review thresholds and warning totals. Each detailed warning points to its dataset and physical staging line, or to a dataset-level observation.

In `data/warehouse/earthquakes.db`, `quality_quarantine` stores the snapshot, dataset, physical staging line, source record ID and locator, rule ID, rejection reason, staged JSON and UTC validation timestamp. Multiple rule findings share the same record locator and count as one rejected row. `quality_snapshots` records the first successful validation time and identifies the current published snapshot:

```sql
SELECT snapshot_id, validated_at_utc
FROM quality_snapshots
WHERE is_current = 1;
```

The stage prepares complete files in a temporary directory, then publishes the snapshot selection and quarantine findings in a single SQLite transaction. Consumers use the ID returned by this query to locate the accepted files and filter quarantine findings. Revalidating identical inputs checks the files again and reuses their snapshot ID and timestamp. Earlier published snapshots remain available for audit.

## Milestone 5 SQLite warehouse

Run the loader from the project root with the virtual environment active. Verification-only opens the database read-only and compares the stored rows with the accepted files.

```powershell
python -m src.load
python -m src.load --verify-only
python -m pytest
```

**Fact grain:** one row per unique USGS event with an accepted analytical match. Each fact references exactly one UTC calendar date and one nearest accepted GeoNames place. A date or a populated place can be referenced by many earthquakes.

| Table | Keys and contents | Verified rows |
|---|---|---:|
| `dim_date` | Integer `date_key` (YYYYMMDD) is the primary key. Unique UTC dates from accepted earthquakes carry year, quarter, month, month name and day. | 686 |
| `dim_populated_place` | Integer `place_key` is the primary key. Unique `geoname_id` identifies the source place. Includes name, country, coordinates, population and feature code, including places with no matching fact. | 59,622 |
| `fact_earthquake` | Integer `earthquake_key` is the primary key. Unique `event_id` identifies the source event. Indexed foreign keys reference `dim_date.date_key` and `dim_populated_place.place_key`. Measures and description come from the accepted event and match. | 1,414 |
| `warehouse_snapshot` | A single metadata row references the quality snapshot successfully loaded into the star. | 1 |

The loader checks the current quality metadata, recomputes the report identity and verifies all three accepted JSONL checksums and counts. Duplicate source keys, missing parents, empty datasets and inconsistent matches fail the load. All 1,414 current events have accepted matches. A future accepted event without an accepted analytical match can contribute a calendar date but cannot produce a fact. Distances describe matches within the Lebanon, Turkey and Cyprus datasets. All 47,252 reported zero populations are preserved.

**Snapshot policy.** The star represents one complete accepted snapshot at a time. Before a state-changing load, the loader checks database integrity, fingerprints the quality tables and creates a verified online SQLite backup under `.local_backup/warehouse/`. The backup includes committed WAL data. The loader reserves the writer transaction while selecting the snapshot, upserts dimensions and facts by their stable source keys, and removes obsolete facts before obsolete dimension members. Retained source keys keep their surrogate keys. The warehouse snapshot reference commits with the star only after row-by-row reconciliation and both SQLite checks pass. Any failure rolls back the transaction. An identical rerun verifies the existing state and skips warehouse writes.

The Milestone 5 production rerun matched every date, place and fact attribute, including surrogate keys and relationships. SQLite returned `ok` for the integrity check and zero foreign-key violations. At that milestone the quality history contained one snapshot and zero quarantine findings. Loading and verification use Python's built-in SQLite support (tested on SQLite 3.45.1).

### Inspect the warehouse in DBeaver

Refresh the **Tables** node for the existing `data/warehouse/earthquakes.db` connection after loading. If the old schema is still displayed, reconnect to the same file. Finish any open write transaction before starting the loader.

```sql
-- Warehouse counts and distinct business keys
SELECT 'dim_date' AS table_name, COUNT(*) AS rows FROM dim_date
UNION ALL SELECT 'dim_populated_place', COUNT(*) FROM dim_populated_place
UNION ALL SELECT 'fact_earthquake', COUNT(*) FROM fact_earthquake;

SELECT COUNT(DISTINCT event_id) AS unique_events FROM fact_earthquake;
SELECT COUNT(DISTINCT geoname_id) AS unique_places FROM dim_populated_place;

-- Earthquake counts by UTC calendar year
SELECT d.year, COUNT(*) AS earthquakes
FROM fact_earthquake f JOIN dim_date d ON d.date_key = f.date_key
GROUP BY d.year ORDER BY d.year;

-- Strongest events and the nearest accepted populated place
SELECT f.event_id, f.event_time_utc, f.magnitude, p.place_name, p.country_code,
       f.distance_to_nearest_place_km
FROM fact_earthquake f
JOIN dim_populated_place p ON p.place_key = f.nearest_place_key
ORDER BY f.magnitude DESC, f.event_id LIMIT 10;

-- A healthy database returns 'ok', followed by zero violation rows.
PRAGMA integrity_check;
PRAGMA foreign_key_check;
SELECT name FROM sqlite_schema WHERE type = 'table' AND name = 'quality_quarantine';
SELECT COUNT(*) AS quarantine_findings FROM quality_quarantine;
```

## Integrated extraction and verification

From the project root with the virtual environment active, verify the saved production snapshots and print a JSON summary. This command reads the two source manifests and their files. It makes no network requests and writes no reports or logs.

```powershell
python -m src.extract.integrated verify --start-date 2020-01-01 --end-date 2026-12-01
```

To keep a verification record, use the offline `report` command. It creates a fresh directory under `logs/` containing `summary.json` and `run.log`. Omitting the dates selects the production range shown above.

```powershell
python -m src.extract.integrated report
```

Use `extract` when a live refresh is intended. It downloads USGS for the specified inclusive UTC dates, refreshes all three GeoNames ZIPs, verifies each snapshot, and saves a run log and summary.

```powershell
python -m src.extract.integrated extract --start-date 2020-01-01 --end-date 2026-12-01
```

The summary records each source's status, URLs, timestamps, manifest location, record counts, and validation results or failure reason. All commands return exit code 0 when both sources pass and a nonzero code on failure. Verification requires a complete USGS snapshot for the selected dates. It reconciles the archived count responses with the event files, including split windows and empty responses. For GeoNames it checks archive integrity, country codes and the counts of all rows and feature-class `P` rows.

Run the entire offline suite, including both extractor suites and the integration tests, with the project test dependency listed in `requirements.txt`.

```powershell
python -m pytest
```

## Production USGS extraction

For the complete production run, use `run_pipeline.py` as shown above. These stand-alone USGS commands illustrate two extractor operations. The first previews the production windows offline. The second is a historical example of a two-day download across a month boundary.

```powershell
.\.venv\Scripts\python.exe -m src.extract.usgs --start-date 2020-01-01 --end-date 2026-12-01 --dry-run
.\.venv\Scripts\python.exe -m src.extract.usgs --start-date 2023-02-28 --end-date 2023-03-01
```

To refresh only the USGS snapshot for the verified production period, use the following command. The extractor marks a range that includes an open UTC day as `provisional`.

```powershell
.\.venv\Scripts\python.exe -m src.extract.usgs --start-date 2020-01-01 --end-date 2026-12-01
```

Both dates are inclusive. Defaults select earthquakes of magnitude 4.0 and above in the proposal's Eastern Mediterranean study rectangle, 32–43° N and 27–43° E. These coordinates define the study region independently of the national boundaries of Lebanon, Turkey and Cyprus. Use `--help` for magnitude and geographic options.

Each monthly window gets a source count. Windows above 20,000 events are split and their counts reconciled. Event files preserve the original GeoJSON bytes. A zero-count HTTP 204 response is stored as an empty `.empty` file. Count mismatches, invalid responses, and duplicate event IDs fail the run.

Open `data/raw/usgs/<start-date>_<end-date>/manifest.json` for the filters, request URLs, timestamps, checksums and totals. File paths in the manifest are relative to its directory. A verified rerun replaces the snapshot for those dates, including when filters change. Different date ranges have separate snapshots and may overlap. If publication is interrupted, inspect any matching `.lock` and `.previous` entries before retrying. The latter holds the previous snapshot.

Run the offline tests with `.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_usgs.py -v`.

## Preserved preliminary extraction script

The command below reproduces the original proposal proof. The script resolves its output paths relative to the working directory, so run it from the repository root only when refreshing that evidence.

```powershell
.\.venv\Scripts\python.exe src\extract\proposal_proof.py
```

> Rerunning this historical script replaces the proposal raw downloads, both proof CSVs and their manifest.

## Project layout

```text
data/raw/        Original source downloads and extraction manifest
data/proof/      Preserved evidence samples
data/staging/    Milestone 3 staging and Milestone 4 validated snapshot directories
data/warehouse/  SQLite star schema, quality quarantine and snapshot metadata
src/             Extraction, transformation, quality validation and warehouse loading
tests/           Offline extraction, transformation, quality and warehouse tests
logs/            Per-run extraction logs and unified JSON summaries
dashboard/       Read-only Plotly Dash explorer and local map geometry
docs/            Project documentation and proposal files
```
