"""Loader and grid tests on SYNTHETIC inputs (hand-written XML/CSV snippets, not real market data)."""

import pandas as pd
import pytest

from bess_arbitrage.data import (
    DataValidationError,
    build_price_grid,
    delivery_day_table,
    parse_entsoe_xml,
    parse_price_csv,
    year_coverage,
)

NS = "urn:iec62325.351:tc57wg16:451-3:publicationdocument:7:3"


def entsoe_xml(periods: list[tuple[str, str, str, dict[int, float]]], curve: str = "A03",
               currency: str = "EUR", unit: str = "MWH") -> bytes:
    """SYNTHETIC A44 document: periods of (start, end, resolution, {position: price})."""
    blocks = []
    for start, end, resolution, points in periods:
        point_xml = "".join(f"<Point><position>{p}</position><price.amount>{v}</price.amount></Point>"
                            for p, v in points.items())
        blocks.append(f"<Period><timeInterval><start>{start}</start><end>{end}</end></timeInterval>"
                      f"<resolution>{resolution}</resolution>{point_xml}</Period>")
    series = (f"<TimeSeries><in_Domain.mRID>10Y1001A1001A82H</in_Domain.mRID><currency_Unit.name>{currency}"
              f"</currency_Unit.name><price_Measure_Unit.name>{unit}</price_Measure_Unit.name>"
              f"<curveType>{curve}</curveType>{''.join(blocks)}</TimeSeries>")
    return f'<Publication_MarketDocument xmlns="{NS}">{series}</Publication_MarketDocument>'.encode()


def test_a03_omitted_positions_repeat_previous_price():
    xml = entsoe_xml([("2024-01-01T23:00Z", "2024-01-02T03:00Z", "PT60M", {1: 50.0, 3: 70.0})])
    frame = parse_entsoe_xml(xml)
    assert frame["price_eur_mwh"].tolist() == [50.0, 50.0, 70.0, 70.0]
    assert frame["resolution_min"].unique().tolist() == [60]
    assert str(frame["start_utc"].iloc[0]) == "2024-01-01 23:00:00+00:00"


def test_wrong_unit_is_rejected():
    xml = entsoe_xml([("2024-01-01T23:00Z", "2024-01-02T00:00Z", "PT60M", {1: 50.0})], currency="USD")
    with pytest.raises(DataValidationError):
        parse_entsoe_xml(xml)


def test_acknowledgement_without_data_gives_empty_frame():
    xml = (b'<Acknowledgement_MarketDocument xmlns="x"><Reason><code>999</code>'
           b'<text>No matching data found for Data item</text></Reason></Acknowledgement_MarketDocument>')
    assert parse_entsoe_xml(xml).empty


def test_hourly_prices_are_replicated_to_quarter_hours(base_config):
    xml = entsoe_xml([("2024-01-01T23:00Z", "2024-01-02T01:00Z", "PT60M", {1: 40.0, 2: 80.0})])
    grid, report = build_price_grid(parse_entsoe_xml(xml), base_config)
    assert len(grid) == 8
    assert grid["price_eur_mwh"].tolist() == [40.0] * 4 + [80.0] * 4
    assert (grid["source_resolution_min"] == 60).all()
    assert report.missing_intervals == 0


def test_native_quarter_hours_replace_replicated_hourly(base_config):
    hourly = parse_entsoe_xml(entsoe_xml([("2025-10-01T00:00Z", "2025-10-01T01:00Z", "PT60M", {1: 40.0})]))
    quarter = parse_entsoe_xml(entsoe_xml([("2025-10-01T00:00Z", "2025-10-01T01:00Z", "PT15M",
                                            {1: 30.0, 2: 35.0, 3: 45.0, 4: 50.0})]))
    records = pd.concat([hourly, quarter.assign(series=1)], ignore_index=True)
    grid, report = build_price_grid(records, base_config)
    assert grid["price_eur_mwh"].tolist() == [30.0, 35.0, 45.0, 50.0]
    assert (grid["source_resolution_min"] == 15).all()
    assert report.replaced_by_finer_resolution == 4


def test_conflicting_duplicates_are_an_error(base_config):
    first = parse_entsoe_xml(entsoe_xml([("2024-01-01T23:00Z", "2024-01-02T00:00Z", "PT60M", {1: 40.0})]))
    records = pd.concat([first, first.assign(series=1, price_eur_mwh=41.0)], ignore_index=True)
    with pytest.raises(DataValidationError):
        build_price_grid(records, base_config)


@pytest.mark.parametrize("day, expected", [("2024-03-31", 92), ("2024-10-27", 100), ("2024-06-15", 96)])
def test_dst_days_have_no_duplicate_or_missing_utc_intervals(base_config, day, expected):
    start = pd.Timestamp(day).tz_localize("Europe/Berlin").tz_convert("UTC")
    end = (pd.Timestamp(day) + pd.Timedelta(days=1)).tz_localize("Europe/Berlin").tz_convert("UTC")
    hours = int((end - start) / pd.Timedelta(hours=1))
    records = pd.DataFrame({"start_utc": pd.date_range(start, periods=hours, freq="60min"),
                            "price_eur_mwh": 50.0, "resolution_min": 60, "series": 0})
    grid, report = build_price_grid(records, base_config)
    assert grid.index.is_unique and grid.index.is_monotonic_increasing
    assert report.missing_intervals == 0
    days = delivery_day_table(grid, "Europe/Berlin")
    assert days.loc[pd.Timestamp(day).date(), "expected"] == expected
    assert days.loc[pd.Timestamp(day).date(), "complete"]


def test_canonical_csv_requires_time_zone(tmp_path):
    path = tmp_path / "prices.csv"
    path.write_text("timestamp_utc,price_eur_mwh\n2024-01-01 00:00,50\n2024-01-01 01:00,55\n")
    with pytest.raises(DataValidationError):
        parse_price_csv(path, "Europe/Berlin")
    path.write_text("timestamp_utc,price_eur_mwh\n2024-01-01T00:00:00Z,50\n2024-01-01T01:00:00Z,55\n")
    frame = parse_price_csv(path, "Europe/Berlin")
    assert frame["resolution_min"].tolist() == [60, 60]


def test_year_coverage_marks_ytd():
    days = pd.DataFrame({"complete": True}, index=pd.date_range("2024-01-01", "2025-03-31").date)
    coverage = year_coverage(days, 0.995)
    assert coverage.loc[2024, "status"] == "full"
    assert coverage.loc[2025, "status"] == "ytd"


def smard_chunk(start_utc: str, values: list[float | None]) -> bytes:
    """SYNTHETIC SMARD quarter-hour chunk: consecutive 15-minute values from ``start_utc``."""
    import json

    start_ms = int(pd.Timestamp(start_utc).timestamp() * 1000)
    series = [[start_ms + i * 900_000, v] for i, v in enumerate(values)]
    return json.dumps({"meta_data": {"version": 1}, "series": series}).encode()


def test_smard_hourly_day_is_detected_and_collapsed():
    from bess_arbitrage.data import parse_smard_chunk, smard_records

    hourly = [float(h) for h in range(24) for _ in range(4)]            # each hour repeated four times
    frame = smard_records(parse_smard_chunk(smard_chunk("2024-06-14T22:00Z", hourly)), "Europe/Berlin")
    assert len(frame) == 24
    assert (frame["resolution_min"] == 60).all()
    assert frame["price_eur_mwh"].tolist() == [float(h) for h in range(24)]


def test_smard_quarter_hour_day_keeps_15_minutes_and_drops_nulls():
    from bess_arbitrage.data import parse_smard_chunk, smard_records

    values = [float(i) for i in range(96)] + [None] * 4                 # next day not yet published
    frame = smard_records(parse_smard_chunk(smard_chunk("2025-10-04T22:00Z", values)), "Europe/Berlin")
    assert len(frame) == 96
    assert (frame["resolution_min"] == 15).all()
