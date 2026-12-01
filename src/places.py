from __future__ import annotations
import json
import time
from datetime import datetime, timezone
from pathlib import Path
import pandas as pd
import requests
import config
from src.geo_utils import get_sf_neighborhoods, find_neighborhood, haversine_km
from src.llm import generate
from src.grounding import verify

OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December"
]

FALLBACK_HOTELS = [
    {"hotel": "HI San Francisco Downtown Hostel", "lat": 37.7867, "lon": -122.4086, "neighbourhood": "Tenderloin", "cheapest_price": 95.0},
    {"hotel": "Chancellor Hotel on Union Square", "lat": 37.7886, "lon": -122.4083, "neighbourhood": "Financial District/South Beach", "cheapest_price": 159.0},
    {"hotel": "Cow Hollow Inn and Suites", "lat": 37.7989, "lon": -122.4357, "neighbourhood": "Marina", "cheapest_price": 165.0},
    {"hotel": "Hotel Zephyr San Francisco", "lat": 37.8077, "lon": -122.4163, "neighbourhood": "North Beach", "cheapest_price": 189.0},
    {"hotel": "Beck's Motor Lodge", "lat": 37.7649, "lon": -122.4316, "neighbourhood": "Castro/Upper Market", "cheapest_price": 175.0},
    {"hotel": "Stanyan Park Hotel", "lat": 37.7689, "lon": -122.4533, "neighbourhood": "Haight Ashbury", "cheapest_price": 195.0},
    {"hotel": "The Grove Inn", "lat": 37.7755, "lon": -122.4342, "neighbourhood": "Hayes Valley", "cheapest_price": 148.0},
    {"hotel": "Hotel Kabuki", "lat": 37.7856, "lon": -122.4328, "neighbourhood": "Japantown", "cheapest_price": 215.0},
]


def fetch_osm_attractions() -> list[dict]:
    """Query Overpass API (with mirror fallbacks) for SF attractions and cache to disk."""
    raw_dir = getattr(config, "RAW_DIR", Path("data/raw"))
    raw_dir.mkdir(parents=True, exist_ok=True)
    cache_file = raw_dir / "osm_sf_attractions.json"

    if cache_file.exists():
        payload = json.loads(cache_file.read_text(encoding="utf-8"))
    else:
        bbox = f"{config.LAT_MIN},{config.LON_MIN},{config.LAT_MAX},{config.LON_MAX}"
        query = f"""
        [out:json][timeout:30];
        (
          node["tourism"~"museum|gallery|viewpoint|zoo|aquarium|theme_park|attraction"]["name"]({bbox});
          way["tourism"~"museum|gallery|viewpoint|zoo|aquarium|theme_park|attraction"]["name"]({bbox});
          node["leisure"="park"]["name"]({bbox});
          way["leisure"="park"]["name"]({bbox});
        );
        out center;
        """
        headers = {"User-Agent": f"SafeStay-CS4371/1.0 ({config.CONTACT_EMAIL})"}
        raw_json = None
        last_err = None
        for url in OVERPASS_URLS:
            try:
                print(f"[Task 8] Querying Overpass mirror: {url} ...")
                resp = requests.post(url, data={"data": query}, headers=headers, timeout=45)
                resp.raise_for_status()
                raw_json = resp.json()
                break
            except Exception as exc:
                last_err = exc
                print(f"[Task 8] Mirror failed ({exc}), trying next...")
                time.sleep(1.5)
        if raw_json is None:
            raise RuntimeError(f"All Overpass mirrors failed: {last_err}")

        payload = {
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "data": raw_json,
        }
        cache_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        time.sleep(1)

    geojson = get_sf_neighborhoods(raw_dir)
    seen = set()
    places = []
    for el in payload.get("data", {}).get("elements", []):
        tags = el.get("tags", {})
        name = tags.get("name", "").strip()
        if not name or name.lower() in seen:
            continue
        lat = el.get("lat") or el.get("center", {}).get("lat")
        lon = el.get("lon") or el.get("center", {}).get("lon")
        if lat is None or lon is None:
            continue
        nhood = find_neighborhood(float(lat), float(lon), geojson)
        if not nhood:
            continue
        seen.add(name.lower())
        category = tags.get("tourism") or tags.get("leisure") or "attraction"
        has_wiki = bool(tags.get("wikipedia") or tags.get("wikidata"))
        places.append({
            "name": name,
            "category": category,
            "neighbourhood": nhood,
            "lat": round(float(lat), 6),
            "lon": round(float(lon), 6),
            "has_wikipedia": has_wiki,
        })
    return places


def _load_monthly_incidents(month: int) -> pd.DataFrame:
    """Load average monthly incidents per neighbourhood for the chosen month."""
    out_dir = getattr(config, "OUTPUT_DIR", Path("outputs"))
    parquet_path = out_dir / "neighbourhood_month.parquet"
    df = pd.read_parquet(parquet_path)
    m_df = df[df["month"] == month]
    grouped = (
        m_df.groupby("neighbourhood", as_index=False)["total_incidents"]
        .mean()
        .rename(columns={"total_incidents": "avg_monthly_incidents"})
    )
    grouped["avg_monthly_incidents"] = grouped["avg_monthly_incidents"].round(1)
    return grouped


def _load_hotels() -> tuple[pd.DataFrame, str]:
    """Load Task 4 hotels if available; otherwise return structured fallback."""
    out_dir = getattr(config, "OUTPUT_DIR", Path("outputs"))
    t4_path = out_dir / "t4_hotels.csv"
    if t4_path.exists():
        df = pd.read_csv(t4_path)
        price_col = "cheapest_price" if "cheapest_price" in df.columns else "price"
        df = df.rename(columns={price_col: "cheapest_price"})
        return df, "Task 4 hotel dataset (t4_hotels.csv)"
    return pd.DataFrame(FALLBACK_HOTELS), "Fallback SF hotel sample (pending Task 4 merge)"


def rank_places_and_neighbourhoods(
    month: int, max_budget: float = 250.0
) -> tuple[pd.DataFrame, pd.DataFrame, str]:
    """Compute top 10 attractions and top 5 neighbourhoods for a month and budget."""
    places = fetch_osm_attractions()
    inc_df = _load_monthly_incidents(month)
    hotels_df, hotel_source = _load_hotels()

    inc_map = dict(zip(inc_df["neighbourhood"], inc_df["avg_monthly_incidents"]))
    max_inc = max(inc_map.values()) if inc_map else 1.0

    # 1. Enrich and score attractions
    enriched = []
    for p in places:
        avg_inc = inc_map.get(p["neighbourhood"], 0.0)
        nearby = []
        for _, h in hotels_df.iterrows():
            dist = haversine_km(p["lat"], p["lon"], float(h["lat"]), float(h["lon"]))
            if dist <= 1.0:
                nearby.append((float(h["cheapest_price"]), h["hotel"]))
        nearby.sort(key=lambda x: x[0])
        cheapest_price = round(nearby[0][0], 2) if nearby else None
        cheapest_hotel = nearby[0][1] if nearby else "None within 1 km"

        # Scoring rule: Wikipedia notability (0.45) + hotel convenience (0.25) + lower reported incidents (0.30)
        wiki_score = 1.0 if p["has_wikipedia"] else 0.0
        hotel_score = min(len(nearby) / 5.0, 1.0)
        calm_score = max(0.0, 1.0 - (avg_inc / max_inc))
        score = round(0.45 * wiki_score + 0.25 * hotel_score + 0.30 * calm_score, 4)

        enriched.append({
            "rank": 0,
            "name": p["name"],
            "category": p["category"],
            "neighbourhood": p["neighbourhood"],
            "lat": p["lat"],
            "lon": p["lon"],
            "has_wikipedia": p["has_wikipedia"],
            "avg_monthly_incidents": avg_inc,
            "hotels_within_1km": len(nearby),
            "cheapest_nearby_hotel": cheapest_hotel,
            "cheapest_nearby_price": cheapest_price,
            "score": score,
        })

    attr_df = pd.DataFrame(enriched).sort_values(
        by=["score", "has_wikipedia", "hotels_within_1km"], ascending=[False, False, False]
    ).head(10).reset_index(drop=True)
    attr_df["rank"] = attr_df.index + 1

    # 2. Score and rank neighbourhoods
    all_places_df = pd.DataFrame(enriched)
    nhood_counts = (
        all_places_df.groupby("neighbourhood", as_index=False)
        .size()
        .rename(columns={"size": "attraction_count"})
    )
    budget_hotels = hotels_df[hotels_df["cheapest_price"] <= max_budget]
    hotel_stats = (
        budget_hotels.groupby("neighbourhood", as_index=False)
        .agg(
            hotels_in_budget=("hotel", "count"),
            median_nightly_price=("cheapest_price", "median"),
        )
    )

    nh_df = nhood_counts.merge(inc_df, on="neighbourhood", how="left").merge(
        hotel_stats, on="neighbourhood", how="left"
    )
    nh_df["avg_monthly_incidents"] = nh_df["avg_monthly_incidents"].fillna(0.0)
    nh_df["hotels_in_budget"] = nh_df["hotels_in_budget"].fillna(0).astype(int)
    nh_df["median_nightly_price"] = nh_df["median_nightly_price"].round(2)

    max_attr = max(nh_df["attraction_count"].max(), 1)
    max_hot = max(nh_df["hotels_in_budget"].max(), 1)

    # Neighbourhood scoring rule: attractions (0.40) + budget hotels (0.30) + lower reported incidents (0.30)
    nh_df["score"] = (
        0.40 * (nh_df["attraction_count"] / max_attr)
        + 0.30 * (nh_df["hotels_in_budget"] / max_hot)
        + 0.30 * (1.0 - nh_df["avg_monthly_incidents"] / max_inc).clip(lower=0.0)
    ).round(4)

    top_nh_df = nh_df.sort_values(
        by=["score", "attraction_count"], ascending=[False, False]
    ).head(5).reset_index(drop=True)
    top_nh_df["rank"] = top_nh_df.index + 1
    top_nh_df = top_nh_df[[
        "rank", "neighbourhood", "attraction_count", "avg_monthly_incidents",
        "hotels_in_budget", "median_nightly_price", "score"
    ]]

    return attr_df, top_nh_df, hotel_source


def summarize_places(month: int, attr_df: pd.DataFrame, nh_df: pd.DataFrame) -> str:
    """Generate a grounded traveler summary and verify all numbers."""
    month_name = MONTH_NAMES[month - 1]
    rows = attr_df.to_dict(orient="records") + nh_df.to_dict(orient="records")
    system = (
        "You are a helpful San Francisco travel assistant. Write a concise, traveler-friendly summary "
        "of the top places to visit and best neighbourhoods using ONLY the numbers provided in the data. "
        "Do NOT invent or estimate any numbers. Always say 'reported incidents' rather than calling any area dangerous."
    )
    user = (
        f"Month: {month_name}\n\n"
        f"Top 10 Attractions (CSV):\n{attr_df.to_csv(index=False)}\n\n"
        f"Top 5 Neighbourhoods (CSV):\n{nh_df.to_csv(index=False)}"
    )
    for _ in range(3):
        summary = generate(system, user)
        ok, bad = verify(summary, rows, extra_ok=(month, 1, 5, 10, 2022, 2023, 2024))
        if ok:
            return summary
    return (
        f"### Top San Francisco Places & Neighbourhoods for {month_name}\n\n"
        f"(LLM summary omitted after failing numeric verification; see verified tables below.)\n\n"
        f"{attr_df[['rank', 'name', 'neighbourhood', 'avg_monthly_incidents', 'hotels_within_1km']].to_markdown(index=False)}"
    )