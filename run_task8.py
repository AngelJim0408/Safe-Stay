import argparse
from pathlib import Path
import config
from src.places import rank_places_and_neighbourhoods, summarize_places, MONTH_NAMES


def run(month: int, budget: float = 250.0, skip_llm: bool = False) -> None:
    out_dir = getattr(config, "OUTPUT_DIR", Path("outputs"))
    out_dir.mkdir(parents=True, exist_ok=True)
    m_tag = f"{month:02d}"

    attr_df, nh_df, hotel_source = rank_places_and_neighbourhoods(month, max_budget=budget)
    attr_path = out_dir / f"t8_attractions_{m_tag}.csv"
    nh_path = out_dir / f"t8_neighbourhoods_{m_tag}.csv"
    sum_path = out_dir / f"t8_summary_{m_tag}.md"

    attr_df.to_csv(attr_path, index=False)
    nh_df.to_csv(nh_path, index=False)

    if skip_llm:
        summary = f"Summary skipped (--no-llm) for {MONTH_NAMES[month - 1]}."
    else:
        summary = summarize_places(month, attr_df, nh_df)

    header = (
        f"# Task 8: Best Places & Neighbourhoods — {MONTH_NAMES[month - 1]}\n\n"
        f"*Data sources: OpenStreetMap Overpass API (ODbL), SF Open Data (2022–2024), {hotel_source}.*\n\n"
    )
    sum_path.write_text(header + summary + "\n", encoding="utf-8")
    print(f"[Task 8] Saved {attr_path}, {nh_path}, and {sum_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Task 8: Places to Visit & Best Neighbourhoods")
    parser.add_argument("--month", type=int, default=7, help="Month number (1-12)")
    parser.add_argument("--budget", type=float, default=250.0, help="Max nightly hotel budget ($)")
    parser.add_argument("--no-llm", action="store_true", help="Skip Groq LLM summary call")
    args = parser.parse_args()
    run(args.month, budget=args.budget, skip_llm=args.no_llm)