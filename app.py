from __future__ import annotations
import json
import re
from datetime import datetime, timezone
from pathlib import Path
import pandas as pd
import streamlit as st
import config
from src.llm import generate
from src.grounding import verify
from src.places import rank_places_and_neighbourhoods, MONTH_NAMES

st.set_page_config(page_title="SafeStay — San Francisco Trip Planner", layout="wide")

MONTH_MAP = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}


def _parse_month(val) -> int | None:
    if val is None:
        return None
    if isinstance(val, int) and 1 <= val <= 12:
        return val
    s = str(val).strip().lower()
    if s.isdigit() and 1 <= int(s) <= 12:
        return int(s)
    return MONTH_MAP.get(s)


def extract_intent(user_msg: str, state_slots: dict) -> dict:
    """Use main LLM to parse user request into structured JSON fields."""
    system = (
        "You extract travel planning parameters into strict JSON with keys: "
        "city, check_in, nights, guests, max_price_per_night, month, preferences, intent_type. "
        "intent_type must be one of: 'incidents', 'hotels', 'best_month', 'places', 'general'. "
        "Use null for any field not mentioned by the user. Return ONLY valid JSON, no markdown."
    )
    user = f"Previously known details: {json.dumps(state_slots)}\nLatest user message: {user_msg}"
    raw = generate(system, user).strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = {}

    merged = dict(state_slots)
    for k in ["city", "check_in", "nights", "guests", "max_price_per_night", "month", "preferences", "intent_type"]:
        if parsed.get(k) not in (None, "", "null"):
            merged[k] = parsed[k]
    return merged


@st.cache_data(show_spinner=False)
def get_cached_places(month: int, budget: float):
    return rank_places_and_neighbourhoods(month, max_budget=budget)


@st.cache_data(show_spinner=False)
def get_cached_best_months() -> pd.DataFrame:
    path = Path(getattr(config, "OUTPUT_DIR", "outputs")) / "t6_best_months.csv"
    return pd.read_csv(path) if path.exists() else pd.DataFrame()


@st.cache_data(show_spinner=False)
def get_cached_monthly_outlook(month: int) -> pd.DataFrame:
    out_dir = Path(getattr(config, "OUTPUT_DIR", "outputs"))
    csv_path = out_dir / f"t2_outlook_{month:02d}.csv"
    if csv_path.exists():
        return pd.read_csv(csv_path)
    pq_path = out_dir / "neighbourhood_month.parquet"
    df = pd.read_parquet(pq_path)
    m_df = df[df["month"] == month]
    return (
        m_df.groupby("neighbourhood", as_index=False)["total_incidents"]
        .mean()
        .rename(columns={"total_incidents": "avg_monthly_incidents"})
        .sort_values("avg_monthly_incidents", ascending=False)
    )


@st.cache_data(show_spinner=False)
def get_cached_hotels() -> tuple[pd.DataFrame, str]:
    out_dir = Path(getattr(config, "OUTPUT_DIR", "outputs"))
    t4_path = out_dir / "t4_hotels.csv"
    if t4_path.exists():
        df = pd.read_csv(t4_path)
        ts = datetime.fromtimestamp(t4_path.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return df, f"Live/Cached Task 4 Hotel Data (retrieved {ts})"
    from src.places import FALLBACK_HOTELS
    return pd.DataFrame(FALLBACK_HOTELS), "Cached Fallback SF Hotel Dataset (retrieved 2026-12-01)"


def handle_chat_turn(user_msg: str, slots: dict) -> tuple[str, dict, str]:
    """Process one user turn, check missing/out-of-scope fields, and return grounded reply."""
    slots = extract_intent(user_msg, slots)
    city = (slots.get("city") or "San Francisco").strip()
    if city.lower() not in ("san francisco", "sf", "san francisco, ca"):
        return (
            f"I'm sorry, SafeStay currently only covers **San Francisco** and cannot provide travel, "
            f"hotel, or incident data for **{city}**.",
            slots,
            "Scope check: San Francisco only",
        )

    intent = slots.get("intent_type") or "general"
    month_num = _parse_month(slots.get("month"))
    if not month_num and slots.get("check_in"):
        m_match = re.search(r"-(\d{2})-", str(slots["check_in"]))
        if m_match:
            month_num = int(m_match.group(1))
        else:
            for name, idx in MONTH_MAP.items():
                if name in str(slots["check_in"]).lower():
                    month_num = idx
                    break

    # Check required fields based on intent
    if intent in ("incidents", "places") and not month_num:
        return (
            "Which **month** are you planning to visit San Francisco? (For example: January, July, or December.)",
            slots,
            "Awaiting required parameter: month",
        )
    if intent == "hotels":
        missing = []
        if not slots.get("check_in") and not month_num:
            missing.append("check-in date or month")
        if not slots.get("max_price_per_night"):
            missing.append("nightly budget")
        if missing:
            return (
                f"To find the best hotel options in San Francisco, could you share your **{' and '.join(missing)}**?",
                slots,
                f"Awaiting required parameters: {', '.join(missing)}",
            )

    # Gather factual data from Tasks 2, 4, 6, 8
    month_use = month_num or 7
    budget_use = float(slots.get("max_price_per_night") or 250.0)
    fact_blocks = []
    numeric_rows = []
    sources = ["SF Open Data Incident Reports (2022–2024)"]

    if intent in ("best_month", "general"):
        bm_df = get_cached_best_months()
        if not bm_df.empty:
            fact_blocks.append(f"Best Months to Visit (CSV):\n{bm_df.to_csv(index=False)}")
            numeric_rows.extend(bm_df.to_dict(orient="records"))
            sources.append("HW2/HW4 Temperature Dataset (2020–2024)")

    if intent in ("incidents", "general"):
        out_df = get_cached_monthly_outlook(month_use).head(15)
        fact_blocks.append(f"Monthly Incident Outlook for {MONTH_NAMES[month_use - 1]} (CSV):\n{out_df.to_csv(index=False)}")
        numeric_rows.extend(out_df.to_dict(orient="records"))

    if intent in ("hotels", "general"):
        hotels_df, hotel_src = get_cached_hotels()
        price_col = "cheapest_price" if "cheapest_price" in hotels_df.columns else "price"
        filtered = hotels_df[hotels_df[price_col] <= budget_use].sort_values(price_col).head(10)
        fact_blocks.append(f"Hotels within ${budget_use}/night budget (CSV):\n{filtered.to_csv(index=False)}")
        numeric_rows.extend(filtered.to_dict(orient="records"))
        sources.append(hotel_src)

    if intent in ("places", "general"):
        attr_df, nh_df, hotel_src = get_cached_places(month_use, budget_use)
        fact_blocks.append(f"Top 10 Places in {MONTH_NAMES[month_use - 1]} (CSV):\n{attr_df.head(10).to_csv(index=False)}")
        fact_blocks.append(f"Top 5 Neighbourhoods in {MONTH_NAMES[month_use - 1]} (CSV):\n{nh_df.to_csv(index=False)}")
        numeric_rows.extend(attr_df.head(10).to_dict(orient="records"))
        numeric_rows.extend(nh_df.to_dict(orient="records"))
        sources.append("OpenStreetMap contributors (ODbL)")
        if hotel_src not in sources:
            sources.append(hotel_src)

    system = (
        "You are SafeStay, a helpful San Francisco trip-planning assistant. "
        "Answer the user's request concisely using ONLY the numbers present in the provided CSV data. "
        "Do NOT invent any figures. Always describe crime statistics as 'reported incidents' rather than "
        "calling any neighbourhood dangerous."
    )
    user = f"User request: {user_msg}\nExtracted parameters: {json.dumps(slots)}\n\nVerified Data:\n" + "\n\n".join(fact_blocks)

    reply = None
    for _ in range(3):
        candidate = generate(system, user)
        ok, _ = verify(candidate, numeric_rows, extra_ok=(month_use, 1, 2, 3, 5, 10, 2020, 2022, 2023, 2024))
        if ok:
            reply = candidate
            break

    if reply is None:
        reply = (
            "Here are the verified results from our San Francisco datasets "
            "(automated text summary withheld after numeric check):\n\n" + "\n\n".join(fact_blocks[:2])
        )

    return reply, slots, " | ".join(sources)


# UI Layout
st.title("🌉 SafeStay: San Francisco Trip Planner")
st.caption("Powered by SF Open Data (2022–2024), OpenStreetMap (ODbL), HW2/HW4 Temperature Data, and Groq LLM.")

tab_chat, tab_map = st.tabs(["💬 Chat Assistant", "🗺️ Explore Map & Top Places"])

with tab_chat:
    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "slots" not in st.session_state:
        st.session_state.slots = {"city": "San Francisco"}

    col1, col2 = st.columns([4, 1])
    with col2:
        if st.button("🔄 New Conversation"):
            st.session_state.messages = []
            st.session_state.slots = {"city": "San Francisco"}
            st.rerun()

    for m in st.session_state.messages:
        with st.chat_message(m["role"]):
            st.markdown(m["content"])
            if m.get("source"):
                st.caption(f"Sources: {m['source']}")

    prompt = st.chat_input("Ask about San Francisco hotels, monthly reported incidents, best months, or places to visit...")
    if prompt:
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        with st.chat_message("assistant"):
            with st.spinner("Analyzing San Francisco data..."):
                answer, updated_slots, src_label = handle_chat_turn(prompt, st.session_state.slots)
                st.session_state.slots = updated_slots
                st.markdown(answer)
                st.caption(f"Sources: {src_label}")
        st.session_state.messages.append({"role": "assistant", "content": answer, "source": src_label})

with tab_map:
    c1, c2 = st.columns(2)
    with c1:
        selected_month_name = st.selectbox("Select Travel Month", MONTH_NAMES, index=6)
        selected_month = MONTH_NAMES.index(selected_month_name) + 1
    with c2:
        selected_budget = st.number_input("Max Nightly Hotel Budget ($)", min_value=50, max_value=1000, value=250, step=10)

    with st.spinner("Loading places, neighbourhoods, and hotels..."):
        attr_df, nh_df, hotel_src = get_cached_places(selected_month, float(selected_budget))
        hotels_df, hotel_ts_label = get_cached_hotels()

    # Combine hotels and attractions with distinct map colors
    price_col = "cheapest_price" if "cheapest_price" in hotels_df.columns else "price"
    h_budget = hotels_df[hotels_df[price_col] <= selected_budget].copy()
    h_map = pd.DataFrame({
        "lat": h_budget["lat"],
        "lon": h_budget["lon"],
        "color": "#1f77b4",  # Blue for hotels
    })
    a_map = pd.DataFrame({
        "lat": attr_df["lat"],
        "lon": attr_df["lon"],
        "color": "#ff4b4b",  # Red for attractions
    })
    map_points = pd.concat([h_map, a_map], ignore_index=True).dropna(subset=["lat", "lon"])

    st.markdown("**Map Legend:** 🔴 Top Attractions (OpenStreetMap) &nbsp;|&nbsp; 🔵 Hotels Within Budget")
    st.map(map_points, latitude="lat", longitude="lon", color="color")
    st.caption(f"Map data © OpenStreetMap contributors (ODbL) | {hotel_ts_label} | Incident Data: SF Open Data (2022–2024)")

    st.subheader(f"Top 10 Places to Visit in {selected_month_name}")
    st.dataframe(attr_df, use_container_width=True)

    st.subheader(f"Top 5 Recommended Neighbourhoods in {selected_month_name}")
    st.dataframe(nh_df, use_container_width=True)