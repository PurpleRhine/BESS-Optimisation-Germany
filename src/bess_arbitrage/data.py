"""Day-ahead price data for DE-LU: ENTSO-E download, manual CSV import, validation, common UTC grid.

Conventions
-----------
* Every timestamp is the **start** of a market time unit (MTU).
* Internally all prices live on one strictly increasing, gap-checked **UTC** grid with ``grid_minutes`` spacing
  (15 minutes by default). The market time zone (Europe/Berlin) is used only to define delivery days and for
  display.
* Hourly (or 30-minute) prices are replicated onto the 15-minute grid. This creates no intra-hour information;
  the column ``source_resolution_min`` records the original resolution of every interval.
* The switch from hourly to 15-minute day-ahead prices is detected from the data (the resolution of each ENTSO-E
  period or the spacing in a CSV), not from a hard-coded date.
* Prices are in EUR/MWh. ENTSO-E documents with another currency or unit are rejected.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests

TOKEN_HELP = """\
No ENTSO-E API token found.

How to get one:
  1. Register (free) at https://transparency.entsoe.eu/ ("Login" -> "Register").
  2. Ask for API access: send an e-mail to transparency@entsoe.eu with the subject
     "Restful API access" and your account e-mail address in the body.
  3. When access is granted, generate a token under "My Account Settings" -> "Web API Security Token".
  4. Provide it as the environment variable {env_var}, e.g. in a local .env file (git-ignored):
         {env_var}=your-token-here

Without a token, use the manual CSV import instead (see docs/data_sources.md):
  place a CSV in data/raw/manual/ and run:  bess-arbitrage build-data
"""


class DataUnavailableError(RuntimeError):
    """Raised when no price data can be downloaded or imported."""


class DataValidationError(ValueError):
    """Raised when input data violate the documented format (time zone, units, duplicates)."""


# --------------------------------------------------------------------------------------------- helpers

def load_env_file(path: Path) -> None:
    """Load KEY=VALUE lines from a local .env file into os.environ (existing variables win)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def get_token(config: dict, root: Path) -> str:
    env_var = config["data"]["token_env_var"]
    load_env_file(root / ".env")
    token = os.environ.get(env_var, "").strip()
    if not token:
        raise DataUnavailableError(TOKEN_HELP.format(env_var=env_var))
    return token


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _local_midnight_utc(day: pd.Timestamp | str, tz: str) -> pd.Timestamp:
    return pd.Timestamp(pd.Timestamp(day).date()).tz_localize(tz).tz_convert("UTC")


def _resolution_minutes(text: str) -> int:
    match = re.fullmatch(r"PT(\d+)([MH])", text.strip())
    if not match:
        raise DataValidationError(f"Unsupported ENTSO-E resolution {text!r} (expected e.g. PT15M or PT60M)")
    value = int(match.group(1))
    return value * 60 if match.group(2) == "H" else value


# --------------------------------------------------------------------------------------------- ENTSO-E

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(element: ET.Element, name: str) -> ET.Element | None:
    return next((c for c in element if _local(c.tag) == name), None)


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in element if _local(c.tag) == name]


def _text(element: ET.Element, path: str) -> str | None:
    node = element
    for part in path.split("/"):
        node = _child(node, part) if node is not None else None
    return node.text.strip() if node is not None and node.text else None


def parse_entsoe_xml(content: bytes, expected_eic: str | None = None) -> pd.DataFrame:
    """Parse an ENTSO-E A44 (day-ahead prices) document.

    Returns one row per MTU: ``start_utc``, ``price_eur_mwh``, ``resolution_min``, ``series``.
    ENTSO-E uses curve type A03 ("variable sized block"): a point is omitted when the price equals the previous
    one, so missing positions are filled with the last published price of the same period.
    An acknowledgement document ("no matching data") yields an empty frame.
    """
    root = ET.fromstring(content)
    if _local(root.tag).startswith("Acknowledgement"):
        reason = " ".join(t.text or "" for t in root.iter() if _local(t.tag) == "text")
        if "No matching data" in reason:
            return pd.DataFrame(columns=["start_utc", "price_eur_mwh", "resolution_min", "series", "sequence",
                                     "auction_type"])
        raise DataUnavailableError(f"ENTSO-E returned an acknowledgement instead of data: {reason.strip()}")

    rows = []
    for series_no, series in enumerate(_children(root, "TimeSeries")):
        currency = _text(series, "currency_Unit.name")
        unit = _text(series, "price_Measure_Unit.name")
        if currency != "EUR" or unit != "MWH":
            raise DataValidationError(f"Unexpected unit {currency}/{unit} in TimeSeries {series_no}; expected EUR/MWH")
        domain = _text(series, "in_Domain.mRID")
        if expected_eic and domain and domain != expected_eic:
            raise DataValidationError(f"TimeSeries {series_no} is for area {domain}, expected {expected_eic}")
        curve = _text(series, "curveType") or "A01"
        # Since the 15-minute go-live, A44 documents can hold several price series for the same area and MTU,
        # distinguished by a classification sequence. It is kept so that one series can be selected explicitly.
        sequence = _text(series, "classificationSequence_AttributeInstanceComponent.position") or ""
        auction_type = _text(series, "auction.type") or ""
        for period in _children(series, "Period"):
            start = pd.Timestamp(_text(period, "timeInterval/start"))
            end = pd.Timestamp(_text(period, "timeInterval/end"))
            if start.tzinfo is None or end.tzinfo is None:
                raise DataValidationError("ENTSO-E period without a UTC time zone designator")
            resolution = _resolution_minutes(_text(period, "resolution") or "")
            n_positions = int((end - start) / pd.Timedelta(minutes=resolution))
            points = {int(_text(p, "position")): float(_text(p, "price.amount"))
                      for p in _children(period, "Point")}
            if not points:
                continue
            if max(points) > n_positions:
                raise DataValidationError(f"Point position {max(points)} beyond period length {n_positions}")
            prices = pd.Series(points).reindex(range(1, n_positions + 1))
            if curve == "A03":
                prices = prices.ffill()          # omitted positions repeat the previous price
            elif prices.isna().any():
                raise DataValidationError(f"Curve type {curve} with missing positions in period starting {start}")
            starts = start + pd.to_timedelta((np.arange(n_positions)) * resolution, unit="min")
            rows.append(pd.DataFrame({"start_utc": starts.tz_convert("UTC"), "price_eur_mwh": prices.to_numpy(),
                                      "resolution_min": resolution, "series": series_no, "sequence": sequence,
                                      "auction_type": auction_type}))
    if not rows:
        return pd.DataFrame(columns=["start_utc", "price_eur_mwh", "resolution_min", "series", "sequence",
                                     "auction_type"])
    return pd.concat(rows, ignore_index=True)


def download_entsoe_year(year: int, config: dict, root: Path, refresh: bool = False) -> Path:
    """Download one local calendar year of DE-LU day-ahead prices and store the response unchanged."""
    market, data_cfg = config["market"], config["data"]
    tz = market["market_timezone"]
    raw_dir = root / data_cfg["raw_dir"] / "entsoe"
    raw_dir.mkdir(parents=True, exist_ok=True)
    path = raw_dir / f"entsoe_A44_{market['bidding_zone']}_{year}.xml"
    if path.exists() and not refresh:
        return path

    start = _local_midnight_utc(f"{year}-01-01", tz)
    end = _local_midnight_utc(f"{year + 1}-01-01", tz)
    latest = pd.Timestamp.now(tz="UTC").floor("h") + pd.Timedelta(days=2)   # day-ahead covers at most tomorrow
    end = min(end, latest)
    params = {"documentType": "A44", "in_Domain": market["eic_code"], "out_Domain": market["eic_code"],
              "periodStart": start.strftime("%Y%m%d%H%M"), "periodEnd": end.strftime("%Y%m%d%H%M")}
    token = get_token(config, root)
    try:
        response = requests.get(data_cfg["entsoe_api_url"], params={**params, "securityToken": token},
                                timeout=data_cfg["request_timeout_s"])
    except requests.RequestException as error:
        raise DataUnavailableError(f"ENTSO-E request for {year} failed: {error}") from error
    if response.status_code == 401:
        raise DataUnavailableError("ENTSO-E rejected the token (HTTP 401). Check " + data_cfg["token_env_var"])
    if response.status_code != 200:
        raise DataUnavailableError(f"ENTSO-E returned HTTP {response.status_code} for {year}: {response.text[:300]}")
    path.write_bytes(response.content)
    meta = {"source": "ENTSO-E Transparency Platform, Day-ahead Prices [12.1.D], documentType A44",
            "request": params,  # the token is deliberately not stored
            "retrieved_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sha256": file_sha256(path), "bytes": path.stat().st_size,
            "terms": "ENTSO-E Transparency Platform terms and conditions; data not redistributed in this repo"}
    path.with_suffix(".meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return path


def download_entsoe(config: dict, root: Path, refresh: bool = False) -> list[Path]:
    tz = config["market"]["market_timezone"]
    first = pd.Timestamp(config["market"]["start_date"]).year
    last_date = config["market"]["end_date"] or pd.Timestamp.now(tz=tz).date()
    paths = []
    for year in range(first, pd.Timestamp(last_date).year + 1):
        current_year = year == pd.Timestamp.now(tz=tz).year
        paths.append(download_entsoe_year(year, config, root, refresh=refresh or current_year))
    return paths


# --------------------------------------------------------------------------------------------- SMARD

SMARD_TERMS = "Bundesnetzagentur | SMARD.de, licence CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)"


def _get_json_bytes(url: str, timeout: float) -> bytes:
    try:
        response = requests.get(url, timeout=timeout)
    except requests.RequestException as error:
        raise DataUnavailableError(f"Request failed: {url}: {error}") from error
    if response.status_code != 200:
        raise DataUnavailableError(f"HTTP {response.status_code} for {url}")
    return response.content


def download_smard(config: dict, root: Path, refresh: bool = False) -> list[Path]:
    """Download SMARD day-ahead prices (quarter-hour series) as weekly JSON chunks, stored unchanged.

    SMARD publishes one file per week (Monday 00:00 local time). Existing files are reused, except the two most
    recent weeks, which are always downloaded again because they may still be incomplete.
    """
    data_cfg, market = config["data"], config["market"]
    base = f"{data_cfg['smard_base_url']}/{data_cfg['smard_filter']}/{data_cfg['smard_region']}"
    timeout = data_cfg["request_timeout_s"]
    index = json.loads(_get_json_bytes(f"{base}/index_quarterhour.json", timeout))["timestamps"]
    first_needed = _local_midnight_utc(market["start_date"], market["market_timezone"]) - pd.Timedelta(days=7)
    raw_dir = root / data_cfg["raw_dir"] / "smard"
    raw_dir.mkdir(parents=True, exist_ok=True)
    wanted = [ts for ts in index if pd.Timestamp(ts, unit="ms", tz="UTC") >= first_needed]
    paths = []
    for position, ts in enumerate(wanted):
        path = raw_dir / f"{data_cfg['smard_filter']}_{data_cfg['smard_region']}_quarterhour_{ts}.json"
        recent = position >= len(wanted) - 2
        if refresh or recent or not path.exists():
            path.write_bytes(_get_json_bytes(
                f"{base}/{data_cfg['smard_filter']}_{data_cfg['smard_region']}_quarterhour_{ts}.json", timeout))
        paths.append(path)
    meta = {"source": "SMARD.de (Bundesnetzagentur), Grosshandelspreise, Marktpreis Deutschland/Luxemburg, "
                      f"filter {data_cfg['smard_filter']}, quarter-hour series",
            "url_pattern": f"{base}/{data_cfg['smard_filter']}_{data_cfg['smard_region']}_quarterhour_<timestamp>.json",
            "unit": "EUR/MWh (documented by SMARD; not stated in the API response)",
            "retrieved_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "files": len(paths), "terms": SMARD_TERMS}
    (raw_dir / "download.meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return paths


def parse_smard_chunk(content: bytes) -> pd.DataFrame:
    """One SMARD JSON chunk -> quarter-hour records (``null`` values, i.e. future intervals, are dropped)."""
    payload = json.loads(content)
    series = payload.get("series")
    if series is None:
        raise DataValidationError("SMARD file without a 'series' field")
    frame = pd.DataFrame(series, columns=["ms", "price_eur_mwh"]).dropna()
    return pd.DataFrame({"start_utc": pd.to_datetime(frame["ms"], unit="ms", utc=True),
                         "price_eur_mwh": frame["price_eur_mwh"].astype(float), "resolution_min": 15, "series": 0})


def smard_records(quarter_hours: pd.DataFrame, tz: str) -> pd.DataFrame:
    """Restore the original market time unit of each delivery day from SMARD's quarter-hour series.

    Before the 15-minute day-ahead auction, SMARD repeats each hourly price for its four quarter-hours. A delivery
    day whose quarter-hours are constant within every hour is therefore treated as an hourly day and returned as
    hourly records (resolution 60); all other days keep resolution 15. This decision is made from the data, day by
    day, not from a fixed switch date.
    """
    frame = quarter_hours.drop_duplicates("start_utc").sort_values("start_utc").reset_index(drop=True)
    frame["day"] = frame["start_utc"].dt.tz_convert(tz).dt.date
    frame["hour"] = frame["start_utc"].dt.floor("h")
    per_hour = frame.groupby(["day", "hour"])["price_eur_mwh"].agg(["nunique", "size"])
    constant = (per_hour["nunique"] == 1).groupby(level="day").all()
    full_hours = (per_hour["size"] == 4).groupby(level="day").all()
    hourly_day = constant & full_hours
    is_hourly = frame["day"].map(hourly_day).fillna(False).astype(bool)
    hourly = frame[is_hourly & (frame["start_utc"] == frame["hour"])].assign(resolution_min=60)
    quarter = frame[~is_hourly]
    return pd.concat([hourly, quarter])[["start_utc", "price_eur_mwh", "resolution_min", "series"]] \
        .sort_values("start_utc").reset_index(drop=True)


def energy_charts_day(day: str, config: dict) -> pd.Series:
    """Day-ahead prices of one local delivery day from Energy-Charts (Fraunhofer ISE), UTC index, EUR/MWh."""
    url = config["data"]["energy_charts_url"]
    try:
        response = requests.get(url, params={"bzn": config["market"]["bidding_zone"], "start": day, "end": day},
                                timeout=config["data"]["request_timeout_s"])
        response.raise_for_status()
    except requests.RequestException as error:
        raise DataUnavailableError(f"Energy-Charts request for {day} failed: {error}") from error
    payload = response.json()
    if "EUR" not in str(payload.get("unit", "")) or "MWh" not in str(payload.get("unit", "")):
        raise DataValidationError(f"Energy-Charts unit {payload.get('unit')!r} is not EUR/MWh")
    index = pd.to_datetime(payload["unix_seconds"], unit="s", utc=True)
    return pd.Series(payload["price"], index=index, dtype=float, name="energy_charts")


def crosscheck_energy_charts(grid: pd.DataFrame, config: dict) -> pd.DataFrame:
    """Compare the processed grid with Energy-Charts on the configured sample days.

    Energy-Charts states SMARD as its source, so agreement checks this project's parsing, time-zone and DST
    handling, not the underlying data independently. Comparison at Energy-Charts' native time steps.
    """
    rows = []
    for day in config["data"]["crosscheck_days"]:
        reference = energy_charts_day(day, config)
        ours = grid["price_eur_mwh"].reindex(reference.index)
        diff = (ours - reference).abs()
        step = int((reference.index[1] - reference.index[0]).total_seconds() / 60) if len(reference) > 1 else None
        rows.append({"delivery_day": day, "energy_charts_points": len(reference), "step_minutes": step,
                     "matched_points": int(ours.notna().sum()), "max_abs_diff_eur_mwh": float(diff.max()),
                     "mean_abs_diff_eur_mwh": float(diff.mean())})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------------------------- CSV import

def _parse_canonical_csv(frame: pd.DataFrame) -> pd.DataFrame:
    try:
        starts = pd.to_datetime(frame["timestamp_utc"], utc=False)
    except (ValueError, TypeError) as error:
        raise DataValidationError(f"Cannot parse timestamp_utc: {error}") from error
    if getattr(starts.dt, "tz", None) is None:
        raise DataValidationError("timestamp_utc must carry a time zone (e.g. 2024-01-01T00:00:00Z)")
    starts = starts.dt.tz_convert("UTC")
    if "resolution_minutes" in frame:
        resolution = frame["resolution_minutes"].astype(int)
    else:
        spacing = starts.diff().dt.total_seconds().div(60)
        resolution = spacing.bfill().round().astype(int)
    return pd.DataFrame({"start_utc": starts, "price_eur_mwh": pd.to_numeric(frame["price_eur_mwh"], errors="coerce"),
                         "resolution_min": resolution, "series": 0})


def _parse_entsoe_export(frame: pd.DataFrame, mtu_col: str, price_col: str, tz: str) -> pd.DataFrame:
    """Best-effort parser for the ENTSO-E website export ("MTU" interval column, local time)."""
    text = frame[mtu_col].astype(str)
    parts = text.str.split(" - ", n=1, expand=True)
    if parts.shape[1] != 2:
        raise DataValidationError(f"Cannot split MTU column {mtu_col!r} into start and end")
    suffix = parts[1].str.extract(r"\((CET|CEST|UTC)\)", expand=False)
    clean = lambda s: s.str.replace(r"\s*\((CET|CEST|UTC)\)", "", regex=True).str.strip()  # noqa: E731
    start_naive = pd.to_datetime(clean(parts[0]), dayfirst=True)
    end_naive = pd.to_datetime(clean(parts[1]), dayfirst=True)
    resolution = ((end_naive - start_naive).dt.total_seconds() / 60).round().astype(int)
    if "UTC" in mtu_col or suffix.eq("UTC").all():
        starts = start_naive.dt.tz_localize("UTC")
    elif suffix.notna().all():
        offsets = suffix.map({"CET": pd.Timedelta(hours=1), "CEST": pd.Timedelta(hours=2)})
        starts = (start_naive - offsets).dt.tz_localize("UTC")
    else:
        starts = start_naive.dt.tz_localize(tz, ambiguous="infer", nonexistent="raise").dt.tz_convert("UTC")
    # Across a DST switch the naive (wall-clock) end-start difference is wrong for one interval
    # (e.g. 01:00-03:00 or 02:45-02:00); such values are replaced by the file's most common MTU length.
    valid = resolution.isin([15, 30, 60])
    if not valid.any():
        raise DataValidationError("Could not infer the MTU length from the MTU column")
    resolution = resolution.where(valid, resolution[valid].mode().iloc[0]).astype(int)
    price = pd.to_numeric(frame[price_col], errors="coerce")
    return pd.DataFrame({"start_utc": starts, "price_eur_mwh": price, "resolution_min": resolution, "series": 0})


def parse_price_csv(path: Path, tz: str) -> pd.DataFrame:
    """Read a manual price CSV.

    Canonical schema (recommended): ``timestamp_utc`` (ISO 8601 with zone, MTU start), ``price_eur_mwh``,
    optional ``resolution_minutes``. The ENTSO-E website export (an "MTU ..." column and a "Day-ahead Price"
    column in EUR/MWh) is also accepted on a best-effort basis.
    """
    frame = pd.read_csv(path, sep=None, engine="python")
    frame.columns = [str(c).strip() for c in frame.columns]
    if {"timestamp_utc", "price_eur_mwh"} <= set(frame.columns):
        parsed = _parse_canonical_csv(frame)
    else:
        mtu = next((c for c in frame.columns if c.upper().startswith("MTU")), None)
        price = next((c for c in frame.columns if "price" in c.lower()), None)
        if mtu is None or price is None:
            raise DataValidationError(
                f"{path.name}: unknown CSV layout {list(frame.columns)}. Use the columns "
                "timestamp_utc, price_eur_mwh[, resolution_minutes] (see docs/data_sources.md).")
        if "EUR" not in price.upper() or "MWH" not in price.upper():
            raise DataValidationError(f"{path.name}: price column {price!r} does not state EUR/MWh")
        parsed = _parse_entsoe_export(frame, mtu, price, tz)
    dropped = int(parsed["price_eur_mwh"].isna().sum())
    parsed = parsed.dropna(subset=["price_eur_mwh"])
    parsed.attrs["dropped_rows"] = dropped
    return parsed


# --------------------------------------------------------------------------------------------- common grid

@dataclass
class ValidationReport:
    """Facts about the cleaned price grid; written to results/tables/data_report.json."""

    sources: list[dict[str, Any]] = field(default_factory=list)
    first_interval_utc: str = ""
    last_interval_utc: str = ""
    intervals: int = 0
    missing_intervals: int = 0
    duplicate_same_price: int = 0
    duplicate_conflicts: int = 0
    replaced_by_finer_resolution: int = 0
    first_full_15min_day: str | None = None
    resolution_days: dict[str, int] = field(default_factory=dict)
    price_warnings: int = 0
    min_price: float = float("nan")
    max_price: float = float("nan")
    incomplete_days: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def build_price_grid(records: pd.DataFrame, config: dict) -> tuple[pd.DataFrame, ValidationReport]:
    """Combine raw MTU records into one validated UTC grid.

    * Each record is expanded to ``grid_minutes`` steps (hourly prices -> 4 identical quarter-hours).
    * Where a quarter-hour is covered by several records, the finest original resolution wins (native
      15-minute prices replace replicated hourly prices). Equal-resolution duplicates must have the same price;
      different prices raise a ``DataValidationError`` listing the first conflicts.
    * Missing quarter-hours stay NaN; incomplete delivery days are reported and excluded later.
    """
    grid_minutes = config["data"]["grid_minutes"]
    tz = config["market"]["market_timezone"]
    report = ValidationReport()
    if records.empty:
        raise DataUnavailableError("No price records to build a grid from")
    if records["start_utc"].dt.tz is None:
        raise DataValidationError("start_utc must be timezone-aware")
    if (records["resolution_min"] % grid_minutes != 0).any():
        raise DataValidationError(f"Resolutions {sorted(records['resolution_min'].unique())} are not multiples "
                                  f"of the {grid_minutes}-minute grid")

    repeats = (records["resolution_min"] // grid_minutes).astype(int).to_numpy()
    expanded = records.loc[records.index.repeat(repeats)].reset_index(drop=True)   # unique labels for filtering
    offset = np.concatenate([np.arange(r) for r in repeats]) * grid_minutes
    expanded["start_utc"] = expanded["start_utc"].dt.tz_convert("UTC") + pd.to_timedelta(offset, unit="min")
    expanded = expanded.sort_values(["start_utc", "resolution_min", "series"])

    finest = expanded.groupby("start_utc")["resolution_min"].transform("min")
    report.replaced_by_finer_resolution = int((expanded["resolution_min"] > finest).sum())
    expanded = expanded[expanded["resolution_min"] == finest]
    duplicated = expanded.duplicated("start_utc", keep=False)
    if duplicated.any():
        spread = expanded[duplicated].groupby("start_utc")["price_eur_mwh"].agg(lambda s: s.max() - s.min())
        conflicts = spread[spread > 1e-9]
        report.duplicate_conflicts = int(len(conflicts))
        report.duplicate_same_price = int(len(spread) - len(conflicts))
        if len(conflicts):
            raise DataValidationError(f"{len(conflicts)} quarter-hours have conflicting prices at the same "
                                      f"resolution, e.g. {list(conflicts.index[:3])}")
    expanded = expanded.drop_duplicates("start_utc", keep="first").set_index("start_utc")

    full_index = pd.date_range(expanded.index.min(), expanded.index.max(), freq=f"{grid_minutes}min", tz="UTC",
                               name="start_utc")
    grid = expanded[["price_eur_mwh", "resolution_min"]].reindex(full_index)
    grid = grid.rename(columns={"resolution_min": "source_resolution_min"})
    if not grid.index.is_monotonic_increasing or grid.index.has_duplicates:
        raise DataValidationError("UTC grid is not strictly increasing")

    low, high = config["data"]["price_warning_range_eur_mwh"]
    prices = grid["price_eur_mwh"]
    report.intervals = int(prices.notna().sum())
    report.missing_intervals = int(prices.isna().sum())
    report.price_warnings = int(((prices < low) | (prices > high)).sum())
    report.min_price, report.max_price = float(prices.min()), float(prices.max())
    report.first_interval_utc, report.last_interval_utc = str(grid.index.min()), str(grid.index.max())

    days = delivery_day_table(grid, tz, grid_minutes)
    report.incomplete_days = [str(d) for d in days.index[~days["complete"]]]
    report.resolution_days = {str(k): int(v) for k, v in days.loc[days["complete"], "source_resolution_min"]
                              .value_counts().sort_index().items()}
    native_15 = days[days["complete"] & (days["source_resolution_min"] == grid_minutes)]
    report.first_full_15min_day = str(native_15.index.min()) if len(native_15) else None
    return grid, report


def delivery_day_table(grid: pd.DataFrame, tz: str, grid_minutes: int = 15) -> pd.DataFrame:
    """One row per local delivery day: expected vs present intervals, completeness, coarsest source resolution.

    Expected intervals follow the local day length: 92 (spring DST switch), 96, or 100 (autumn switch)
    quarter-hours.
    """
    local_day = grid.index.tz_convert(tz).normalize().tz_localize(None).date
    table = grid.assign(day=local_day).groupby("day").agg(
        present=("price_eur_mwh", "count"), source_resolution_min=("source_resolution_min", "max"))
    starts = pd.DatetimeIndex(pd.to_datetime(table.index)).tz_localize(tz)
    ends = pd.DatetimeIndex(pd.to_datetime(table.index) + pd.Timedelta(days=1)).tz_localize(tz)
    table["expected"] = ((ends.tz_convert("UTC") - starts.tz_convert("UTC")) / pd.Timedelta(minutes=grid_minutes)
                         ).astype(int)
    table["complete"] = table["present"] == table["expected"]
    table.index.name = "delivery_day"
    return table


def year_coverage(days: pd.DataFrame, min_coverage: float) -> pd.DataFrame:
    """Classify each calendar year as 'full', 'ytd' (current or last year in the data) or 'incomplete'."""
    index = pd.to_datetime(days.index)
    table = days.assign(year=index.year).groupby("year").agg(complete_days=("complete", "sum"),
                                                             days_present=("complete", "size"))
    table["days_in_year"] = [366 if pd.Timestamp(f"{y}-12-31").is_leap_year else 365 for y in table.index]
    table["coverage"] = table["complete_days"] / table["days_in_year"]
    last_day = index.max()
    status = []
    for year, row in table.iterrows():
        if year == last_day.year and last_day < pd.Timestamp(f"{year}-12-31"):
            status.append("ytd")
        elif row["coverage"] >= min_coverage:
            status.append("full")
        else:
            status.append("incomplete")
    table["status"] = status
    return table


# --------------------------------------------------------------------------------------------- orchestration

def collect_records(config: dict, root: Path) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Read every raw source present: ENTSO-E XML files and manual CSVs in data/raw/manual/."""
    raw_dir = root / config["data"]["raw_dir"]
    tz, eic = config["market"]["market_timezone"], config["market"]["eic_code"]
    source = config["data"].get("source", "entsoe")
    if source not in ("smard", "entsoe", "manual"):
        raise ValueError(f"data.source must be smard, entsoe or manual, got {source!r}")
    frames, sources = [], []
    if source == "smard":
        chunks = sorted((raw_dir / "smard").glob("*_quarterhour_*.json"))
        if chunks:
            quarter_hours = pd.concat([parse_smard_chunk(p.read_bytes()) for p in chunks], ignore_index=True)
            frames.append(smard_records(quarter_hours, tz))
            sources.append({"file": str((raw_dir / "smard").relative_to(root)), "kind": "smard_json",
                            "files": len(chunks), "rows": len(quarter_hours),
                            "sha256_of_file_checksums": hashlib.sha256(
                                "".join(file_sha256(p) for p in chunks).encode()).hexdigest()})
    wanted_sequence = config["data"].get("entsoe_sequence")
    for path in (sorted((raw_dir / "entsoe").glob("*.xml")) if source == "entsoe" else []):
        frame = parse_entsoe_xml(path.read_bytes(), expected_eic=eic)
        sequences = sorted(set(frame["sequence"]) - {""})
        if wanted_sequence is not None:
            frame = frame[(frame["sequence"] == str(wanted_sequence)) | (frame["sequence"] == "")]
        elif len(sequences) > 1:
            raise DataValidationError(
                f"{path.name} contains price series with classification sequences {sequences}. Run "
                "'bess-arbitrage inspect-entsoe' to see which series matches the day-ahead auction, then set "
                "data.entsoe_sequence in config.yaml.")
        frames.append(frame.assign(series=frame["series"].astype(int) + 1000 * len(frames)))
        sources.append({"file": str(path.relative_to(root)), "kind": "entsoe_xml", "rows": len(frame),
                        "sha256": file_sha256(path)})
    for path in (sorted((raw_dir / "manual").glob("*.csv")) if source == "manual" else []):
        frame = parse_price_csv(path, tz)
        frames.append(frame.assign(series=1000 * len(frames)))
        sources.append({"file": str(path.relative_to(root)), "kind": "manual_csv", "rows": len(frame),
                        "dropped_rows": frame.attrs.get("dropped_rows", 0), "sha256": file_sha256(path)})
    if not frames:
        raise DataUnavailableError(
            f"No raw price files for data.source={source!r} in {raw_dir}.\n"
            "Run 'bess-arbitrage download' (smard: no token; entsoe: needs ENTSOE_API_TOKEN) or set "
            "data.source: manual and place a CSV in data/raw/manual/. See docs/data_sources.md.")
    return pd.concat(frames, ignore_index=True), sources


def build_grid_for_source(config: dict, root: Path, source: str) -> tuple[pd.DataFrame, ValidationReport]:
    """Validated grid from one raw source (smard, entsoe or manual) without saving it."""
    return _build_window_grid({**config, "data": {**config["data"], "source": source}}, root)


def inspect_entsoe_series(config: dict, root: Path, reference: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per ENTSO-E raw file x classification sequence x resolution, optionally compared with a grid.

    The comparison uses the reference grid's price at each series' MTU start (for hourly series the first
    quarter-hour of the hour, which equals the replicated hourly price).
    """
    rows = []
    eic = config["market"]["eic_code"]
    for path in sorted((root / config["data"]["raw_dir"] / "entsoe").glob("*.xml")):
        frame = parse_entsoe_xml(path.read_bytes(), expected_eic=eic)
        for (sequence, auction, resolution), part in frame.groupby(["sequence", "auction_type", "resolution_min"]):
            row = {"file": path.name, "sequence": sequence or "(none)", "auction_type": auction or "(none)",
                   "resolution_min": int(resolution), "points": len(part),
                   "first_utc": str(part["start_utc"].min()), "last_utc": str(part["start_utc"].max())}
            if reference is not None:
                ref = reference["price_eur_mwh"].reindex(pd.DatetimeIndex(part["start_utc"]))
                diff = (part["price_eur_mwh"].to_numpy() - ref.to_numpy())
                matched = ~np.isnan(diff)
                row.update({"matched_points": int(matched.sum()),
                            "mean_abs_diff": float(np.abs(diff[matched]).mean()) if matched.any() else float("nan"),
                            "max_abs_diff": float(np.abs(diff[matched]).max()) if matched.any() else float("nan")})
            rows.append(row)
    return pd.DataFrame(rows)


def compare_grids(reference: pd.DataFrame, other: pd.DataFrame, tz: str,
                  tolerance: float = 0.005) -> tuple[dict[str, Any], pd.DataFrame]:
    """Compare two price grids quarter-hour by quarter-hour.

    Returns an overall summary and one row per local delivery day where the sources differ by more than
    ``tolerance`` EUR/MWh or where only one source has data.
    """
    both = pd.DataFrame({"reference": reference["price_eur_mwh"], "other": other["price_eur_mwh"]})
    both["day"] = both.index.tz_convert(tz).date
    both["diff"] = (both["other"] - both["reference"]).abs()
    common = both.dropna(subset=["reference", "other"])
    only_reference = both["reference"].notna() & both["other"].isna()
    only_other = both["other"].notna() & both["reference"].isna()
    per_day = both.assign(only_reference=only_reference, only_other=only_other,
                          mismatch=both["diff"] > tolerance).groupby("day").agg(
        compared=("diff", "count"), max_abs_diff_eur_mwh=("diff", "max"), mismatches=("mismatch", "sum"),
        only_reference=("only_reference", "sum"), only_other=("only_other", "sum"))
    flagged = per_day[(per_day["mismatches"] > 0) | (per_day["only_reference"] > 0) | (per_day["only_other"] > 0)]
    summary = {
        "first_common_interval_utc": str(common.index.min()), "last_common_interval_utc": str(common.index.max()),
        "compared_quarter_hours": int(len(common)), "compared_days": int((per_day["compared"] > 0).sum()),
        "max_abs_diff_eur_mwh": float(common["diff"].max()) if len(common) else float("nan"),
        "quarter_hours_above_tolerance": int((common["diff"] > tolerance).sum()), "tolerance_eur_mwh": tolerance,
        "quarter_hours_only_in_reference": int(only_reference.sum()),
        "quarter_hours_only_in_other": int(only_other.sum()), "days_flagged": int(len(flagged)),
    }
    return summary, flagged


def _build_window_grid(config: dict, root: Path) -> tuple[pd.DataFrame, ValidationReport]:
    records, sources = collect_records(config, root)
    tz = config["market"]["market_timezone"]
    start = _local_midnight_utc(config["market"]["start_date"], tz)
    end_date = config["market"]["end_date"]
    keep = records["start_utc"] >= start
    if end_date:
        keep &= records["start_utc"] < _local_midnight_utc(pd.Timestamp(end_date) + pd.Timedelta(days=1), tz)
    grid, report = build_price_grid(records[keep].reset_index(drop=True), config)   # report covers the window
    report.sources = sources
    return grid, report


def build_processed_prices(config: dict, root: Path) -> tuple[pd.DataFrame, ValidationReport]:
    """Raw files of ``data.source`` -> validated grid of the configured window, saved to data/processed."""
    grid, report = _build_window_grid(config, root)
    out = root / config["data"]["processed_dir"]
    out.mkdir(parents=True, exist_ok=True)
    grid.to_csv(out / "prices_de_lu_grid.csv.gz", date_format="%Y-%m-%dT%H:%M:%SZ")
    (out / "prices_de_lu_grid.report.json").write_text(json.dumps(report.to_dict(), indent=2, default=str),
                                                       encoding="utf-8")
    return grid, report


def load_processed_prices(config: dict, root: Path) -> pd.DataFrame:
    path = root / config["data"]["processed_dir"] / "prices_de_lu_grid.csv.gz"
    if not path.exists():
        raise DataUnavailableError(f"{path} not found. Run 'bess-arbitrage build-data' first.")
    grid = pd.read_csv(path, index_col="start_utc")
    grid.index = pd.to_datetime(grid.index, utc=True)
    return grid
