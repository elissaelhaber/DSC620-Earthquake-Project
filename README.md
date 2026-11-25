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

Milestone 1 establishes the project organization and initial configuration only. The full transformation, quality, SQLite loading, automated pipeline runner, tests, and dashboard have not yet been implemented.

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

The directly required dependency recorded for the current preliminary script is `requests==2.34.2`. No packages are installed by this repository setup step.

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
src/             Future extraction, transformation, quality, and loading modules
tests/           Future pytest tests
dashboard/       Future Plotly Dash application
docs/            Project documentation and proposal files
```
