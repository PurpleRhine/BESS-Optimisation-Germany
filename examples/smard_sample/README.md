# Sample data (demo only)

Eight weekly files of SMARD day-ahead prices for DE-LU, 2025-09-15 to 2025-11-09, stored exactly as downloaded
from `https://www.smard.de/app/chart_data/4169/DE/4169_DE_quarterhour_<timestamp>.json`.

* **Source and licence:** Bundesnetzagentur | SMARD.de, licence CC BY 4.0
  (<https://creativecommons.org/licenses/by/4.0/>). Redistributed here unchanged under that licence.
* **Purpose:** an offline demo of the full pipeline (`bess-arbitrage demo`). The sample contains the switch from
  hourly to 15-minute day-ahead prices (2025-10-01) and a DST change (2025-10-26).
* **Not for results:** the headline results in the main README come from the full dataset (2019-2026), never
  from this sample. Demo outputs go to `results/demo/`, which is not committed.
