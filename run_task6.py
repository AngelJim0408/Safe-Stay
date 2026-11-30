
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

import config  
import best_month as bm  


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--temps", default=str(bm.TEMPERATURE_CSV),
                    help="path to city_temperature.csv from Homework 2/4")
    args = ap.parse_args()

    config.ensure_dirs()
    table = bm.best_months(Path(args.temps))
    out = config.OUTPUT_DIR / "t6_best_months.csv"
    table.round(3).to_csv(out, index=False)

    show = table[["rank", "month_name", "avg_temp_f", "distance_from_70",
                  "avg_monthly_incidents", "temp_score", "incident_score", "score"]]
    print(f"\nScoring rule: score = {bm.W_TEMP} x temp_score + {bm.W_INCIDENTS} x incident_score "
          f"(both min-max scaled, 1 = best)\n")
    print(show.round(2).to_string(index=False))
    top = table[table["recommended"]]["month_name"].tolist()
    print(f"\nRecommended months: {', '.join(top)}")
    print("\nSensitivity check (top 3 under other weights):")
    print(bm.sensitivity(table).to_string(index=False))
    print(f"\nWrote {out}")
    print(f"Sources: {Path(args.temps).name} ({bm.TEMP_YEARS[0]}-{bm.TEMP_YEARS[-1]}); "
          f"Task 1 neighbourhood_month.parquet ({bm.INCIDENT_YEARS[0]}-{bm.INCIDENT_YEARS[-1]}).")


if __name__ == "__main__":
    main()
