#Task 6: best month to visit = comfortable temperature + fewer reported incidents.

from pathlib import Path

import pandas as pd

import config
import outlook

CITY = "San Francisco"
STATE = "California"
TEMP_YEARS = [2020, 2021, 2022, 2023, 2024]
INCIDENT_YEARS = config.YEARS                      
COMFORT_F = 70.0
W_TEMP = 0.6
W_INCIDENTS = 0.4
TOP_N = 3
MISSING_BELOW_F = -50                              
TEMPERATURE_CSV = getattr(config, "TEMPERATURE_CSV", config.DATA_DIR / "city_temperature.csv")

MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July",
               "August", "September", "October", "November", "December"]


#  temperatures
def _find(cols, *candidates):
    low = {c.lower().replace("_", "").replace(" ", ""): c for c in cols}
    for cand in candidates:
        if cand in low:
            return low[cand]
    return None


def load_city_temperatures(path: Path = TEMPERATURE_CSV) -> pd.DataFrame:
    """Return one row per day for our city: year, month, temp_f."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Copy city_temperature.csv from Homework 2/4 into data/, "
            f"or pass --temps <path>.")
    header = pd.read_csv(path, nrows=0).columns
    city_c = _find(header, "city")
    state_c = _find(header, "state")
    temp_c = _find(header, "avgtemperature", "temperature", "avgtemp", "temp", "tavg")
    year_c, month_c = _find(header, "year"), _find(header, "month")
    date_c = _find(header, "date")
    if not city_c or not temp_c or not ((year_c and month_c) or date_c):
        raise ValueError(f"Unexpected columns in {path.name}: {list(header)}")

    use = [c for c in (city_c, state_c, temp_c, year_c, month_c, date_c) if c]
    parts = []
    
    for chunk in pd.read_csv(path, usecols=use, chunksize=500_000, low_memory=False):
        keep = chunk[city_c].astype(str).str.strip().str.lower() == CITY.lower()
        if state_c:
            keep &= chunk[state_c].astype(str).str.strip().str.lower().isin(
                [STATE.lower(), "ca", "nan", ""])
        parts.append(chunk[keep])
    df = pd.concat(parts, ignore_index=True)
    if df.empty:
        raise ValueError(f"No rows for {CITY} in {path.name}")

    if year_c and month_c:
        out = pd.DataFrame({"year": pd.to_numeric(df[year_c], errors="coerce"),
                            "month": pd.to_numeric(df[month_c], errors="coerce")})
    else:
        d = pd.to_datetime(df[date_c], errors="coerce")
        out = pd.DataFrame({"year": d.dt.year, "month": d.dt.month})
    out["temp_f"] = pd.to_numeric(df[temp_c], errors="coerce")
    rows_city = len(out)
    out = out.dropna()
    out = out[out["temp_f"] > MISSING_BELOW_F]          
    out = out[out["year"].isin(TEMP_YEARS) & out["month"].between(1, 12)]
    out = out.astype({"year": int, "month": int})
    print(f"[temps] {CITY}: {rows_city:,} daily rows, {len(out):,} valid in {TEMP_YEARS[0]}-{TEMP_YEARS[-1]}")
    if out.empty:
        raise ValueError(f"No valid {CITY} temperatures for {TEMP_YEARS}")
    if out["temp_f"].median() < 40:
        print("[temps] WARNING: values look like Celsius; this code expects Fahrenheit.")
    return out


def monthly_temperatures(days: pd.DataFrame) -> pd.DataFrame:
    """Average of the daily values for each calendar month over all years present."""
    g = days.groupby("month").agg(avg_temp_f=("temp_f", "mean"),
                                  temp_days_used=("temp_f", "size"),
                                  temp_years_used=("year", "nunique")).reset_index()
    found = sorted(days["year"].unique())
    missing = [y for y in TEMP_YEARS if y not in found]
    if missing:
        print(f"[temps] NOTE: no data for years {missing}; averages use {found}")
    return g


#  incidents
def monthly_incidents() -> pd.DataFrame:
    """City-wide incident total per calendar month, averaged over 2022-2024."""
    full = outlook.complete_grid(outlook.load_table())
    city = full.groupby(["year", "month"])["total_incidents"].sum().reset_index()
    city = city[city["year"].isin(INCIDENT_YEARS)]
    return (city.groupby("month")["total_incidents"].mean()
                .rename("avg_monthly_incidents").reset_index())


#  scoring
def _minmax_good_low(s: pd.Series) -> pd.Series:
    span = s.max() - s.min()
    return pd.Series(1.0, index=s.index) if span == 0 else 1 - (s - s.min()) / span


def score_months(temps: pd.DataFrame, incidents: pd.DataFrame,
                 w_temp: float = W_TEMP, w_inc: float = W_INCIDENTS) -> pd.DataFrame:
    t = temps.merge(incidents, on="month", how="inner")
    if len(t) != 12:
        print(f"[score] WARNING: only {len(t)} months have both temperature and incident data")
    t["month_name"] = t["month"].map(lambda m: MONTH_NAMES[m - 1])
    t["distance_from_70"] = (t["avg_temp_f"] - COMFORT_F).abs()
    t["temp_score"] = _minmax_good_low(t["distance_from_70"])
    t["incident_score"] = _minmax_good_low(t["avg_monthly_incidents"])
    t["score"] = w_temp * t["temp_score"] + w_inc * t["incident_score"]
    t = t.sort_values(["score", "distance_from_70"], ascending=[False, True]).reset_index(drop=True)
    t["rank"] = range(1, len(t) + 1)
    t["recommended"] = t["rank"] <= TOP_N
    cols = ["rank", "month", "month_name", "avg_temp_f", "distance_from_70",
            "avg_monthly_incidents", "temp_score", "incident_score", "score",
            "recommended", "temp_days_used", "temp_years_used"]
    return t[cols]


def best_months(temps_path: Path = TEMPERATURE_CSV) -> pd.DataFrame:
    """Full Task 6 table (used by run_task6.py and by the Task 5 assistant)."""
    return score_months(monthly_temperatures(load_city_temperatures(temps_path)),
                        monthly_incidents())


def sensitivity(table: pd.DataFrame, weights=((0.5, 0.5), (0.6, 0.4), (0.7, 0.3), (1.0, 0.0))):
    """Top 3 months under other weightings, to show how robust the choice is."""
    temps = table[["month", "avg_temp_f", "temp_days_used", "temp_years_used"]]
    inc = table[["month", "avg_monthly_incidents"]]
    out = []
    for wt, wi in weights:
        top = score_months(temps, inc, wt, wi).head(TOP_N)["month_name"].tolist()
        out.append({"w_temp": wt, "w_incidents": wi, "top3": ", ".join(top)})
    return pd.DataFrame(out)
