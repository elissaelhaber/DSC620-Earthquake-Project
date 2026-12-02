# Earthquake Activity and Nearby Populated Places in the Eastern Mediterranean (2020-2026)

Individual DSC 620 Data Engineering course project examining earthquake activity in the Eastern Mediterranean and its relationship to nearby populated places.

## Research question

How did earthquake activity in the Eastern Mediterranean from 2020 through 2026 vary over time and geography, and which populated places were closest to recorded events?

## Data sources

- [USGS Earthquake Catalog](https://earthquake.usgs.gov/fdsnws/event/1/) REST API, returned as GeoJSON.
- [GeoNames geographical data](https://download.geonames.org/export/dump/) downloaded as ZIP/TXT files. The preliminary extraction uses Lebanon (`LB.zip`).

Neither public source requires an API key for the planned use.

## Planned pipeline

1. Extract source data while preserving raw files and source metadata.
2. Transform source-specific records into cleaned staging datasets.
3. Validate records and quarantine failures with their reasons.
4. Load an idempotent SQLite star schema with an earthquake fact table and dimensions.
5. Present warehouse data in a Plotly Dash dashboard.

## Current status

Milestone 1 established the proposal proof. Milestone 2 adds production USGS and GeoNames extraction, an integrated command, and offline verification. The production USGS snapshot covers January 1, 2020 through December 1, 2026 inclusive. GeoNames supplies whole-country snapshots for Lebanon, Turkey and Cyprus.

The preliminary extraction proof has already produced:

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

Run these commands from the project root. The first previews the monthly windows offline. The second downloads a small sample across a month boundary.

```powershell
.\.venv\Scripts\python.exe -m src.extract.usgs --start-date 2020-01-01 --end-date 2026-12-02 --dry-run
.\.venv\Scripts\python.exe -m src.extract.usgs --start-date 2023-02-28 --end-date 2023-03-01
```

For the full extraction through December 2, run the following after that UTC day ends. An earlier run that includes an open day is marked `provisional`.

```powershell
.\.venv\Scripts\python.exe -m src.extract.usgs --start-date 2020-01-01 --end-date 2026-12-02
```

Both dates are inclusive. Defaults select earthquakes of magnitude 4.0 and above in the proposal's Eastern Mediterranean study rectangle, 32–43° N and 27–43° E. These coordinates define the study region independently of the national boundaries of Lebanon, Turkey and Cyprus. Use `--help` for magnitude and geographic options.

Each monthly window gets a source count. Windows above 20,000 events are split and their counts reconciled. Event files preserve the original GeoJSON bytes. A zero-count HTTP 204 response is stored as an empty `.empty` file. Count mismatches, invalid responses, and duplicate event IDs fail the run.

Open `data/raw/usgs/<start-date>_<end-date>/manifest.json` for the filters, request URLs, timestamps, checksums and totals. File paths in the manifest are relative to its directory. A verified rerun replaces the snapshot for those dates, including when filters change. Different date ranges have separate snapshots and may overlap. If publication is interrupted, inspect any matching `.lock` and `.previous` entries before retrying. The latter holds the previous snapshot.

Run the offline tests with `.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_usgs.py -v`.

## Preserved preliminary extraction script

The original proof script is now located at `src/extract/proposal_proof.py`. Its extraction logic is unchanged and it uses paths relative to the project root. Run it only from the project root:

```powershell
.\.venv\Scripts\python.exe src\extract\proposal_proof.py
```

> Warning: the script replaces its raw downloads, proof CSVs, and manifest when it runs. Do not execute it unless you intend to refresh those artifacts. Robust project-root path handling is planned for Milestone 2.

## Project layout

```text
data/raw/        Original source downloads and extraction manifest
data/proof/      Preserved evidence samples
data/staging/    Future cleaned intermediate outputs
data/quarantine/ Future invalid records and rejection reasons
data/warehouse/  Future SQLite warehouse database
src/             Extractors and packages for later pipeline stages
tests/           Offline extraction and integration tests collected by pytest
logs/            Per-run extraction logs and unified JSON summaries
dashboard/       Future Plotly Dash application
docs/            Project documentation and proposal files
```
