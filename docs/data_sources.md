# Data sources

The default source is **SMARD** (no registration). ENTSO-E is supported as an alternative and will be used for
an additional cross-check once a token is available. `data.source` in `config.yaml` selects the source; only one
source feeds the price grid in a run.

## Day-ahead prices DE-LU: SMARD (default)

| Item | Value |
|---|---|
| Publisher | Bundesnetzagentur, SMARD.de, "Grosshandelspreise", series "Marktpreis Deutschland/Luxemburg" (filter `4169`) |
| Endpoint | `https://www.smard.de/app/chart_data/4169/DE/4169_DE_quarterhour_<timestamp>.json`, one file per week |
| Coverage | from 2018-10-01 (start of the DE-LU bidding zone) |
| Time stamps | Unix milliseconds (UTC), interval start |
| Unit | EUR/MWh (documented by SMARD; the API response does not state the unit) |
| Licence | CC BY 4.0, attribution "Bundesnetzagentur \| SMARD.de" |

```bash
bess-arbitrage download
```

The weekly JSON files are stored unchanged in `data/raw/smard/`, together with a `download.meta.json` record.
The two most recent weeks are re-downloaded on every run.

**Hourly vs 15-minute days.** SMARD's quarter-hour series repeats each hourly price four times before the
15-minute auction. The loader therefore marks a delivery day as hourly when its quarter-hours are constant within
every hour, and keeps the original 15-minute values otherwise. In the data used here, the first day with native
15-minute prices is 2025-10-01. SMARD's separate hourly series is not used after the switch: it contains hourly
values that equal the arithmetic mean of the four quarter-hour prices (checked on sample hours), not auction
prices.

**Cross-check against ENTSO-E.** `bess-arbitrage crosscheck-entsoe` (needs a token) compares every quarter-hour of
the SMARD grid with ENTSO-E. Result for 2018-12-24 to 2026-11-28: 278,016 quarter-hours, all identical (maximum
difference 0.00 EUR/MWh), no interval in only one source; both sources lack 2026-11-21
(`results/tables/entsoe_smard_crosscheck_summary.json`).

**Cross-check against Energy-Charts.** `bess-arbitrage crosscheck` compares the processed grid with Energy-Charts (Fraunhofer ISE,
`api.energy-charts.info/price`) on the sample days listed in `config.yaml`, including all DST switch days and the
15-minute transition (`results/tables/source_crosscheck.csv`). Energy-Charts names SMARD as its source, so the
check verifies this project's parsing, time zones and DST handling rather than the underlying values
independently.


## Day-ahead prices DE-LU: ENTSO-E Transparency Platform (alternative, token required)

| Item | Value |
|---|---|
| Data item | Day-ahead Prices [12.1.D], document type `A44` |
| Area | DE-LU bidding zone, EIC `10Y1001A1001A82H` (exists since 2018-10-01) |
| Endpoint | `https://web-api.tp.entsoe.eu/api` |
| Request window | one local calendar year per request (`periodStart`/`periodEnd` in UTC, `yyyyMMddHHmm`) |
| Unit | EUR/MWh (documents with another unit are rejected) |
| Time stamps | UTC period start/end; positions counted in `resolution` steps (PT60M or PT15M) |
| Curve type | A03: positions with the same price as the previous one may be omitted and are forward-filled |
| Terms | ENTSO-E Transparency Platform terms and conditions. Raw data are not redistributed in this repository. |

### Several price series per file

ENTSO-E A44 documents for DE-LU contain two price series, distinguished by
`classificationSequence_AttributeInstanceComponent.position`:

| Sequence | Resolution | Comparison with SMARD (2018-2026) |
|---|---|---|
| 1 | hourly until 2025-09-30, 15 minutes from 2025-10-01 | identical (maximum difference 0.00 EUR/MWh) |
| 2 | 15 minutes since 2018 | mean absolute difference 7-37 EUR/MWh per year, peaks near 3,000 EUR/MWh |

Sequence 1 is the SDAC day-ahead price and is selected with `data.entsoe_sequence: 1`. The origin of sequence 2
was not verified; it is a different price series. Without an explicit sequence, the loader stops if a file holds
more than one. A rule such as "prefer the finest resolution" would have silently picked sequence 2 for
2018-2025. `bess-arbitrage inspect-entsoe` lists every series per file and its difference to SMARD
(`results/tables/entsoe_series_inspection.csv`).

### Getting an API token

1. Register (free) at <https://transparency.entsoe.eu/>.
2. Request API access by e-mail to `transparency@entsoe.eu` with the subject "Restful API access" and the
   account e-mail address in the body.
3. Once access is granted, generate a token under "My Account Settings" -> "Web API Security Token".
4. Put it into a local `.env` file (git-ignored), or export it as an environment variable:

```bash
cp .env.example .env
```

Then edit `.env` and set `ENTSOE_API_TOKEN=...`. The token is sent only as a request parameter. It is never written
to logs, metadata or result files.

### Download

```bash
bess-arbitrage download
```

The raw XML responses are stored unchanged in `data/raw/entsoe/entsoe_A44_DE-LU_<year>.xml`. Each file has a
`.meta.json` sidecar with the request parameters (without the token), retrieval time and SHA-256 checksum. The
current year is downloaded again on every run; `--refresh` re-downloads all years.

## Manual CSV import (no token)

Place one or more CSV files in `data/raw/manual/`, then run `bess-arbitrage build-data`.

**Canonical format (recommended):**

```
timestamp_utc,price_eur_mwh,resolution_minutes
2024-01-01T00:00:00Z,39.91,60
2024-01-01T01:00:00Z,36.42,60
```

* `timestamp_utc`: start of the market time unit, ISO 8601 with a zone designator (naive times are rejected).
* `price_eur_mwh`: day-ahead price in EUR/MWh.
* `resolution_minutes` (optional): 15, 30 or 60. If missing, it is inferred from the spacing of the timestamps.

**ENTSO-E website export (best effort):** a CSV with an `MTU ...` column (`dd.mm.yyyy HH:MM - dd.mm.yyyy HH:MM`,
local time, optionally with `(CET)`/`(CEST)` markers) and a price column whose name states EUR/MWh. Ambiguous
autumn hours are resolved from the row order. If parsing fails, convert the file to the canonical format.

Files from other sources (for example SMARD or exchange data) can be used in the canonical format if their terms
permit it. Record the source in the file name and check that the values are DE-LU day-ahead prices in EUR/MWh.

## Validation performed by `build-data`

* All time stamps converted to UTC; the market time zone (Europe/Berlin) defines delivery days only.
* Expected intervals per local delivery day: 92 (spring DST), 96, 100 (autumn DST) quarter-hours.
* Duplicates: identical values are dropped; different values at the same resolution stop the run.
* Hourly and 15-minute data for the same quarter-hour: the native 15-minute value wins.
* Gaps stay missing. Incomplete days are listed and excluded from the backtest for both strategies.
* Prices outside the warning range (default -500 to 5000 EUR/MWh) are kept and counted.
* The report `data/processed/prices_de_lu_grid.report.json` lists sources, checksums, gaps, conflicts, the
  number of days per source resolution and the first day with native 15-minute prices.

## Hourly vs 15-minute prices

The DE-LU day-ahead auction moved from hourly to 15-minute market time units in autumn 2025. The code does not
rely on that date: it reads the resolution of every ENTSO-E period (or the spacing of a CSV) and records the
first complete day with native 15-minute prices. Before the switch, each hourly price is copied to its four
quarter-hours. This keeps one common time axis but adds no information within the hour. Arbitrage values before
and after the switch are therefore not fully comparable: 15-minute prices allow finer schedules.
