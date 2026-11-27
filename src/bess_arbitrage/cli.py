"""Command-line interface.

    bess-arbitrage download [--refresh]   download raw prices for data.source (smard: no token; entsoe: token)
    bess-arbitrage build-data             raw files -> validated UTC grid in data/processed
    bess-arbitrage crosscheck             compare the grid with Energy-Charts on sample days
    bess-arbitrage crosscheck-entsoe      compare the SMARD grid with ENTSO-E on every quarter-hour (needs a token)
    bess-arbitrage inspect-entsoe         list the price series in downloaded ENTSO-E files, compared with SMARD
    bess-arbitrage backtest               base configuration -> tables and figures 1-4
    bess-arbitrage compare                forecast benchmarks, rolling vs daily SoC, 15-min counterfactual -> fig. 6
    bess-arbitrage sensitivity            sensitivity and break-even runs -> table and figure 5
    bess-arbitrage demo                   offline demo on the bundled SMARD sample (examples/), no download
    bess-arbitrage all                    download, build-data, crosscheck, backtest, compare, sensitivity

Every result file is produced from one reproducible run; results/tables/run_metadata.json records the
configuration, data checksums, software versions and the git commit.
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import pandas as pd  # noqa: E402
import scipy  # noqa: E402
import yaml  # noqa: E402

from . import plots  # noqa: E402
from .backtest import (  # noqa: E402
    BacktestResult,
    assign_resolution_period,
    assign_split,
    example_day_dispatch,
    hourly_average_grid,
    run_backtest,
)
from .battery import BatteryConfig  # noqa: E402
from .data import (  # noqa: E402
    DataUnavailableError,
    build_grid_for_source,
    build_processed_prices,
    compare_grids,
    crosscheck_energy_charts,
    delivery_day_table,
    download_entsoe,
    download_smard,
    inspect_entsoe_series,
    load_processed_prices,
    year_coverage,
)
from .forecast import ForecastTiming  # noqa: E402
from .metrics import forecast_metrics_by, summarize, total_row  # noqa: E402
from .optimize import SolverSettings  # noqa: E402


def load_config(path: Path) -> dict:
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _git_state(root: Path) -> dict:
    """Commit hash and whether tracked source files differed from it (results are reproducible only if not)."""
    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True,
                                check=True).stdout.strip()
        changed = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no", "--", "src", "config.yaml"],
                                 cwd=root, capture_output=True, text=True, check=True).stdout.strip()
        return {"git_commit": commit, "git_source_modified": bool(changed)}
    except (OSError, subprocess.CalledProcessError):
        return {"git_commit": None, "git_source_modified": None}


def _battery_label(battery: BatteryConfig) -> str:
    return f"{battery.power_mw:g} MW / {battery.energy_mwh:g} MWh, RTE {battery.round_trip_efficiency:.1%}"


def _period(daily: pd.DataFrame) -> str:
    return f"{daily.index.min()} to {daily.index.max()}"


def write_metadata(config: dict, root: Path, extra: dict) -> None:
    tables = root / config["output"]["tables_dir"]
    tables.mkdir(parents=True, exist_ok=True)
    report_path = root / config["data"]["processed_dir"] / "prices_de_lu_grid.report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
    metadata = {
        "run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **_git_state(root),
        "python": platform.python_version(), "pandas": pd.__version__, "scipy": scipy.__version__,
        "config": config,
        "data_sources": report.get("sources", []),
        "data_first_interval_utc": report.get("first_interval_utc"),
        "data_last_interval_utc": report.get("last_interval_utc"),
        **extra,
    }
    (tables / "run_metadata.json").write_text(json.dumps(metadata, indent=2, default=str), encoding="utf-8")


def _coverage(grid: pd.DataFrame, config: dict) -> pd.DataFrame:
    """Year status (full / ytd / incomplete) of the evaluation window."""
    tz = config["market"]["market_timezone"]
    days = delivery_day_table(grid, tz, config["data"]["grid_minutes"])
    first_day = pd.Timestamp(config["backtest"]["first_delivery_day"]).date()
    return year_coverage(days[days.index >= first_day], config["data"]["min_year_coverage"])


def annual_table(result: BacktestResult, grid: pd.DataFrame, config: dict, battery: BatteryConfig) -> pd.DataFrame:
    coverage = _coverage(grid, config)
    years = pd.Series(pd.to_datetime(result.daily.index).year, index=result.daily.index)
    annual = summarize(result.daily, years, battery.power_mw, config["metrics"]["min_pf_net_eur_per_mw"])
    annual.index.name = "year"
    return annual.join(coverage[["status", "coverage"]])


def _backtest_options(config: dict, **overrides) -> dict:
    """Mode, horizon and forecast method of a run (from config.yaml unless overridden)."""
    options = {"mode": config["backtest"].get("mode", "daily_neutral"),
               "horizon_days": config["backtest"].get("horizon_days", 2),
               "forecast_method": config["forecast"]["method"]}
    options.update(overrides)
    return options


def _run(config: dict, grid: pd.DataFrame, battery: BatteryConfig, days: list | None = None, **overrides):
    first_day = pd.Timestamp(config["backtest"]["first_delivery_day"]).date()
    return run_backtest(grid, battery, SolverSettings.from_config(config), ForecastTiming.from_config(config),
                        config["data"]["grid_minutes"], days=days, first_day=first_day,
                        **_backtest_options(config, **overrides))


def _full_year_days(grid: pd.DataFrame, config: dict, years: list[int] | None = None) -> tuple[list, list[int]]:
    coverage = _coverage(grid, config)
    full_years = [int(y) for y in coverage.index[coverage["status"] == "full"]]
    if years:
        full_years = [y for y in full_years if y in years]
    if not full_years:
        raise DataUnavailableError("No full calendar year available.")
    days = [d for d in pd.date_range(f"{min(full_years)}-01-01", f"{max(full_years)}-12-31").date
            if d.year in full_years]
    return days, full_years


def command_backtest(config: dict, root: Path) -> BacktestResult:
    grid = load_processed_prices(config, root)
    battery = BatteryConfig.from_config(config)
    settings = SolverSettings.from_config(config)
    first_day = pd.Timestamp(config["backtest"]["first_delivery_day"]).date()
    result = _run(config, grid, battery)
    if result.daily.empty:
        raise DataUnavailableError("No delivery day could be evaluated; check data coverage.")

    tables = root / config["output"]["tables_dir"]
    figures = root / config["output"]["figures_dir"]
    tables.mkdir(parents=True, exist_ok=True)
    (root / config["data"]["processed_dir"]).mkdir(parents=True, exist_ok=True)
    result.daily.to_csv(root / config["data"]["processed_dir"] / "daily_results_base.csv")
    result.excluded.to_csv(tables / "excluded_days.csv", index=False)

    min_pf = config["metrics"]["min_pf_net_eur_per_mw"]
    annual = annual_table(result, grid, config, battery)
    annual.to_csv(tables / "annual_summary.csv", float_format="%.4f")
    splits = assign_split(result.daily.index, config["splits"])
    split_table = pd.concat([summarize(result.daily, splits, battery.power_mw, min_pf),
                             total_row(result.daily, battery.power_mw, min_pf)])
    split_table.to_csv(tables / "split_summary.csv", float_format="%.4f")
    periods = assign_resolution_period(result.daily)
    resolution_table = summarize(result.daily, periods, battery.power_mw, min_pf)
    for strategy in ("pf", "fc"):
        resolution_table[f"{strategy}_net_eur_per_mw_per_day"] = (resolution_table[f"{strategy}_net_eur_per_mw"]
                                                                  / resolution_table["days"])
    resolution_table.to_csv(tables / "resolution_period_summary.csv", float_format="%.4f")
    years = pd.Series(pd.to_datetime(result.daily.index).year.astype(str), index=result.daily.index)
    forecast_table = pd.concat({"split": forecast_metrics_by(result.intervals, splits),
                                "year": forecast_metrics_by(result.intervals, years)})
    forecast_table.to_csv(tables / "forecast_metrics.csv", float_format="%.4f")

    tz = config["market"]["market_timezone"]
    period = _period(result.daily)
    label = _battery_label(battery)
    dpi = config["output"]["dpi"]
    overall = float(split_table.loc["all days", "capture_rate"])
    plots.save(plots.plot_annual_values(annual, label, period), figures / "01_annual_net_value.png", dpi)
    plots.save(plots.plot_capture_and_gap(annual, overall, period), figures / "02_capture_rate.png", dpi)
    test_days = result.daily[splits == "test"] if (splits == "test").any() else result.daily
    median_day = (test_days["pf_net_eur"] - test_days["pf_net_eur"].median()).abs().idxmin()
    example = example_day_dispatch(result, median_day)
    plots.save(plots.plot_example_day(example, str(median_day), tz, label), figures / "03_example_day.png", dpi)
    evaluated = grid.loc[pd.Timestamp(first_day).tz_localize(tz).tz_convert("UTC"):]
    plots.save(plots.plot_price_profiles(evaluated.loc[evaluated["price_eur_mwh"].notna()], tz, period),
               figures / "04_price_profiles.png", dpi)

    write_metadata(config, root, {"battery": asdict(battery), "solver": asdict(settings),
                                  "backtest": _backtest_options(config),
                                  "evaluated_days": len(result.daily), "excluded_days": len(result.excluded),
                                  "chain_resets": int(result.daily["chain_reset"].sum()),
                                  "example_day": str(median_day),
                                  "lp_relaxation_exact_days": int((result.daily["pf_method"] == "lp_relaxation_exact")
                                                                  .sum())})
    print(f"backtest: {len(result.daily)} days evaluated, {len(result.excluded)} excluded; tables in {tables}")
    return result


def command_compare(config: dict, root: Path) -> None:
    """Forecast benchmarks, rolling vs daily-neutral SoC, and the 15-minute resolution counterfactual."""
    grid = load_processed_prices(config, root)
    battery = BatteryConfig.from_config(config)
    min_pf = config["metrics"]["min_pf_net_eur_per_mw"]
    tables = root / config["output"]["tables_dir"]
    tables.mkdir(parents=True, exist_ok=True)

    # 1. Forecast benchmarks on identical days (days evaluable for every method).
    results = {m: _run(config, grid, battery, forecast_method=m) for m in config["forecast"]["compare_methods"]}
    common = sorted(set.intersection(*(set(r.daily.index) for r in results.values())))
    rows = []
    for method, result in results.items():
        daily = result.daily.loc[common]
        intervals = result.intervals[result.intervals["delivery_day"].isin(common)]
        splits = assign_split(daily.index, config["splits"])
        summary = pd.concat([summarize(daily, splits, battery.power_mw, min_pf),
                             total_row(daily, battery.power_mw, min_pf)])
        errors = pd.concat([forecast_metrics_by(intervals, splits),
                            forecast_metrics_by(intervals, pd.Series("all days", index=daily.index))])
        for split, row in summary.iterrows():
            rows.append({"method": method, "split": split, "days": int(row["days"]),
                         "pf_net_eur_per_mw_per_day": row["pf_net_eur_per_mw"] / row["days"],
                         "fc_net_eur_per_mw_per_day": row["fc_net_eur_per_mw"] / row["days"],
                         "capture_rate": row["capture_rate"],
                         "value_gap_eur_per_mw_per_day": row["value_gap_eur_per_mw_per_day"],
                         "fc_negative_days": int(row["fc_negative_days"]),
                         "fc_cycles_per_day": row["fc_cycles_per_day"],
                         "mae": errors.loc[split, "mae"], "spread_mae": errors.loc[split, "spread_mae"]})
    forecasts = pd.DataFrame(rows)
    selection_split = config["forecast"].get("selection_split", "validation")
    chosen = forecasts[forecasts["split"] == selection_split].set_index("method")["capture_rate"].idxmax()
    forecasts["selected_on_" + selection_split] = forecasts["method"] == chosen
    forecasts.to_csv(tables / "forecast_comparison.csv", index=False, float_format="%.4f")

    # 2. Rolling SoC vs the release-1.0 daily energy-neutral convention (base forecast, full years).
    days, full_years = _full_year_days(grid, config)
    mode_rows = []
    for mode in ("daily_neutral", "rolling"):
        result = _run(config, grid, battery, days=days, mode=mode)
        total = total_row(result.daily, battery.power_mw, min_pf).iloc[0]
        mode_rows.append({"mode": mode, "days": int(total["days"]), "full_years": len(full_years),
                          "pf_net_eur_per_mw_per_year": total["pf_net_eur_per_mw"] / len(full_years),
                          "fc_net_eur_per_mw_per_year": total["fc_net_eur_per_mw"] / len(full_years),
                          "capture_rate": total["capture_rate"],
                          "pf_cycles_per_day": total["pf_cycles_per_day"],
                          "fc_cycles_per_day": total["fc_cycles_per_day"]})
    pd.DataFrame(mode_rows).to_csv(tables / "mode_comparison.csv", index=False, float_format="%.4f")

    # 3. Resolution counterfactual: the 15-minute period once with native prices, once with hourly means.
    base = results[config["forecast"]["method"]] if config["forecast"]["method"] in results else _run(
        config, grid, battery)
    quarter_days = sorted(base.daily.index[base.daily["source_resolution_min"] <= 15])
    resolution_rows = []
    if quarter_days:
        start_utc = pd.Timestamp(quarter_days[0]).tz_localize(config["market"]["market_timezone"]).tz_convert("UTC")
        for label, prices in (("native 15-minute prices", grid),
                              ("hourly means of the same prices", hourly_average_grid(grid, start_utc))):
            result = _run(config, prices, battery, days=quarter_days)
            total = total_row(result.daily, battery.power_mw, min_pf).iloc[0]
            resolution_rows.append({"variant": label, "first_day": str(quarter_days[0]),
                                    "last_day": str(quarter_days[-1]), "days": int(total["days"]),
                                    "pf_net_eur_per_mw_per_day": total["pf_net_eur_per_mw"] / total["days"],
                                    "fc_net_eur_per_mw_per_day": total["fc_net_eur_per_mw"] / total["days"],
                                    "capture_rate": total["capture_rate"]})
    resolution = pd.DataFrame(resolution_rows)
    resolution.to_csv(tables / "resolution_counterfactual.csv", index=False, float_format="%.4f")

    plots.save(plots.plot_drivers(forecasts, resolution, config["forecast"]["method"]),
               root / config["output"]["figures_dir"] / "06_forecasts_and_resolution.png", config["output"]["dpi"])
    print(f"compare: forecast selected on {selection_split}: {chosen}; tables in {tables}")


def command_crosscheck_entsoe(config: dict, root: Path, refresh: bool = False) -> dict:
    """Download ENTSO-E, build its grid and compare it with the processed SMARD grid on every quarter-hour."""
    if config["data"].get("source") != "smard":
        raise DataUnavailableError("crosscheck-entsoe compares SMARD (data.source: smard) against ENTSO-E")
    smard = load_processed_prices(config, root)
    paths = download_entsoe(config, root, refresh=refresh)
    entsoe, report = build_grid_for_source(config, root, "entsoe")
    tz = config["market"]["market_timezone"]
    summary, flagged = compare_grids(smard, entsoe, tz)
    summary.update({"reference": "SMARD", "other": "ENTSO-E", "entsoe_files": len(paths),
                    "entsoe_first_15min_day": report.first_full_15min_day,
                    "entsoe_incomplete_days": report.incomplete_days})
    tables = root / config["output"]["tables_dir"]
    tables.mkdir(parents=True, exist_ok=True)
    (tables / "entsoe_smard_crosscheck_summary.json").write_text(json.dumps(summary, indent=2, default=str),
                                                                 encoding="utf-8")
    flagged.to_csv(tables / "entsoe_smard_crosscheck_flagged_days.csv", float_format="%.4f")
    print(json.dumps(summary, indent=2, default=str))
    return summary


def sensitivity_variants(config: dict, base: BatteryConfig) -> list[dict]:
    sens = config["sensitivities"]
    variants = []
    for duration in sens["durations_h"]:
        for degradation in sens["degradation_eur_per_mwh"]:
            variants.append({"group": "duration_x_degradation",
                             "battery": replace(base.with_duration(duration), degradation_eur_per_mwh=degradation)})
    for rte in sens["round_trip_efficiency"]:
        variants.append({"group": "round_trip_efficiency", "battery": base.with_round_trip_efficiency(rte)})
    for cycles in sens["max_cycles_per_day"]:
        variants.append({"group": "cycle_limit", "battery": replace(base, max_cycles_per_day=cycles)})
    for degradation in sens.get("breakeven_degradation_eur_per_mwh", []):
        variants.append({"group": "degradation_breakeven",
                         "battery": replace(base, degradation_eur_per_mwh=degradation)})
    return variants


def command_sensitivity(config: dict, root: Path, years: list[int] | None = None) -> pd.DataFrame:
    grid = load_processed_prices(config, root)
    base = BatteryConfig.from_config(config)
    days, full_years = _full_year_days(grid, config, years)

    rows = []
    for variant in sensitivity_variants(config, base):
        battery = variant["battery"]
        result = _run(config, grid, battery, days=days)
        total = total_row(result.daily, battery.power_mw, config["metrics"]["min_pf_net_eur_per_mw"]).iloc[0]
        rows.append({"group": variant["group"], "duration_h": battery.duration_h,
                     "round_trip_efficiency": battery.round_trip_efficiency,
                     "degradation_eur_per_mwh": battery.degradation_eur_per_mwh,
                     "max_cycles_per_day": battery.max_cycles_per_day, "days": int(total["days"]),
                     "full_years": len(full_years),
                     "pf_net_eur_per_mw_per_year": total["pf_net_eur_per_mw"] / len(full_years),
                     "fc_net_eur_per_mw_per_year": total["fc_net_eur_per_mw"] / len(full_years),
                     "capture_rate": total["capture_rate"],
                     "fc_negative_days": int(total["fc_negative_days"]),
                     "pf_cycles_per_day": total["pf_cycles_per_day"], "fc_cycles_per_day": total["fc_cycles_per_day"]})
        print(f"sensitivity {variant['group']}: {battery.duration_h:g} h, RTE {battery.round_trip_efficiency:.3f}, "
              f"deg {battery.degradation_eur_per_mwh:g}, cycles {battery.max_cycles_per_day} done")
    table = pd.DataFrame(rows)
    tables = root / config["output"]["tables_dir"]
    table.to_csv(tables / "sensitivity_summary.csv", index=False, float_format="%.4f")
    period = f"full years {min(full_years)}-{max(full_years)}"
    plots.save(plots.plot_sensitivity(table[table["group"] == "duration_x_degradation"], period),
               root / config["output"]["figures_dir"] / "05_sensitivity_duration_degradation.png",
               config["output"]["dpi"])
    return table


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bess-arbitrage", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = ["download", "build-data", "crosscheck", "crosscheck-entsoe", "inspect-entsoe", "backtest",
                "compare", "sensitivity", "demo", "all"]
    parser.add_argument("command", choices=commands)
    parser.add_argument("--config", default="config.yaml", type=Path)
    parser.add_argument("--root", default=".", type=Path, help="project root (data/ and results/ live here)")
    parser.add_argument("--refresh", action="store_true", help="re-download existing raw files")
    parser.add_argument("--years", type=int, nargs="*", help="restrict the sensitivity runs to these full years")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.command == "demo" and args.config == Path("config.yaml"):
        args.config = Path("config.demo.yaml")
    config = load_config(root / args.config if not args.config.is_absolute() else args.config)
    plots.set_data_source(config["data"].get("source", "entsoe"))
    try:
        if args.command == "demo":
            grid, report = build_processed_prices(config, root)
            print(f"demo build-data: {report.intervals} intervals from {len(report.sources)} bundled source(s); "
                  f"first native 15-min day: {report.first_full_15min_day}")
            command_backtest(config, root)
            print(f"demo outputs (not committed): {root / config['output']['figures_dir']}")
            return 0
        if args.command in ("download", "all"):
            try:
                source = config["data"].get("source", "entsoe")
                if source == "smard":
                    paths = download_smard(config, root, refresh=args.refresh)
                elif source == "entsoe":
                    paths = download_entsoe(config, root, refresh=args.refresh)
                else:
                    paths = []
                print(f"download ({source}): {len(paths)} raw files in {root / config['data']['raw_dir']}")
            except DataUnavailableError as error:
                if args.command == "download":
                    raise
                print(f"[info] ENTSO-E download skipped: {error.args[0].splitlines()[0]}")
        if args.command in ("build-data", "all"):
            grid, report = build_processed_prices(config, root)
            print(f"build-data: {report.intervals} intervals, {report.missing_intervals} missing, "
                  f"{len(report.incomplete_days)} incomplete days, first native 15-min day: "
                  f"{report.first_full_15min_day}")
        if args.command in ("crosscheck", "all"):
            table = crosscheck_energy_charts(load_processed_prices(config, root), config)
            tables = root / config["output"]["tables_dir"]
            tables.mkdir(parents=True, exist_ok=True)
            table.to_csv(tables / "source_crosscheck.csv", index=False, float_format="%.4f")
            print(f"crosscheck: max abs difference {table['max_abs_diff_eur_mwh'].max():.4f} EUR/MWh "
                  f"over {table['matched_points'].sum()} points on {len(table)} days")
        if args.command == "inspect-entsoe":
            table = inspect_entsoe_series(config, root, load_processed_prices(config, root))
            tables = root / config["output"]["tables_dir"]
            tables.mkdir(parents=True, exist_ok=True)
            table.to_csv(tables / "entsoe_series_inspection.csv", index=False, float_format="%.4f")
            with pd.option_context("display.width", 200, "display.max_columns", 20):
                print(table.to_string(index=False))
        if args.command == "crosscheck-entsoe":
            command_crosscheck_entsoe(config, root, args.refresh)
        if args.command in ("backtest", "all"):
            command_backtest(config, root)
        if args.command in ("compare", "all"):
            command_compare(config, root)
        if args.command in ("sensitivity", "all"):
            command_sensitivity(config, root, args.years)
    except DataUnavailableError as error:
        print(f"\nERROR: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
