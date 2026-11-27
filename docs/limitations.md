# Limitations

Release 1 is a transparent historical simulation. It does not show realised or achievable revenue, and it is
not an investment case.

## Market and trading

* **Price taker.** Bids do not move the clearing price. A real battery fleet would.
* **Execution.** The schedule is assumed to be executed at the clearing prices. Real day-ahead bidding uses price-quantity
  curves; orders may be partly accepted or rejected.
* **Day-ahead only.** Intraday auctions, continuous intraday trading, FCR and aFRR are not included and are not
  added to the results. Combining them requires one model of shared power and energy across products and their
  market rules (gate closures, activation, availability). This is planned as a later release.
* **Perfect foresight is an upper bound**, not a benchmark a trader could reach.
* **Forecast.** The D-7 baseline is deliberately simple. It shows the cost of a naive information set, not the
  value of a professional forecast.

## Costs not modelled

Grid fees and levies (storage-specific exemptions in Germany depend on the site and the date of commissioning),
taxes, exchange and clearing fees, balancing and imbalance costs, auxiliary power consumption, availability and
outages, capital expenditure, financing, insurance and operation. The degradation cost is a linear proxy per MWh
discharged. Real ageing also depends on depth of discharge, C-rate, temperature and calendar time.

## Technical

* Constant efficiencies, independent of power and SoC.
* No ramp limits, no minimum power, no auxiliary loads.
* Rolling two-day horizon: perfect foresight is optimal for that horizon, not over all days at once. Planning
  beyond two days could add a little value for both strategies.

## Data

* Published prices may be revised; a run uses the vintage recorded in `results/tables/run_metadata.json`.
* Neither SMARD nor ENTSO-E had published prices for 2026-11-21 at retrieval; the day is excluded for both
  strategies (it is not filled from a secondary source).
* Hourly prices replicated to quarter-hours add no intra-hour information. Results before and after the 15-minute
  switch (autumn 2025) are not fully comparable.
* Incomplete delivery days are excluded for both strategies and listed in `results/tables/excluded_days.csv`.
* The current year is incomplete (YTD) and is not compared with full years as if it were complete.
