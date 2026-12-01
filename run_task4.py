#!/usr/bin/env python3

import argparse
import csv
import hashlib
import json
import math
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

XOTELO = "https://data.xotelo.com/api"
SERPAPI = "https://serpapi.com/search"
USER_AGENT = "SafeStay-CS4371-student-project/1.0"

CITY_NAME = "San Francisco"
LOCATION_KEY = "g60713"  
BOUNDARIES_URL = "https://data.sfgov.org/resource/j2bu-swwd.geojson?$limit=5000"
NAME_FIELD = "nhood"


class ServiceError(Exception):
    """An API call failed and there is no saved response to fall back on."""


def now_utc():
    return datetime.now(timezone.utc)


def age_text(iso_time):
    seconds = max(0, int((now_utc() - datetime.fromisoformat(iso_time)).total_seconds()))
    if seconds < 3600:
        return f"{seconds // 60} min old"
    if seconds < 86400:
        return f"{seconds // 3600} h {seconds % 3600 // 60} min old"
    return f"{seconds // 86400} d {seconds % 86400 // 3600} h old"


class CachedClient:
    """GET JSON with an on-disk cache, a per-host delay and an outage breaker.

    mode 'cache'   : use a saved response if there is one, otherwise call the API
    mode 'live'    : call the API; fall back to the saved response if the call fails
    mode 'offline' : saved responses only
    """

    def __init__(self, cache_dir="cache", mode="cache", delay=1.1, max_failures=3):
        self.dir = Path(cache_dir)
        self.mode = mode
        self.delay = delay
        self.max_failures = max_failures
        self.last_call = {}
        self.failures = {}
        self.api_calls = 0

    def _folder(self, url, params):
        public = {k: v for k, v in params.items() if k != "api_key"}
        raw = json.dumps([url, public], sort_keys=True)
        digest = hashlib.sha256(raw.encode()).hexdigest()[:24]
        return self.dir / urlparse(url).netloc / digest, public

    @staticmethod
    def _latest(folder):
        files = sorted(folder.glob("*.json"))
        return json.loads(files[-1].read_text(encoding="utf-8")) if files else None

    @staticmethod
    def _save(folder, record):
        folder.mkdir(parents=True, exist_ok=True)
        stamp = now_utc().strftime("%Y%m%dT%H%M%S%fZ")
        (folder / f"{stamp}.json").write_text(json.dumps(record), encoding="utf-8")

    def get(self, url, params=None, check=None):
        """Return (data, meta). `check(data)` returns an error string or None."""
        params = params or {}
        folder, public = self._folder(url, params)
        saved = self._latest(folder)

        def from_cache(reason):
            meta = {"source": "cached", "retrieved_at": saved["received_at"], "reason": reason}
            return saved["data"], meta

        if saved and self.mode in ("cache", "offline"):
            return from_cache("saved response reused")
        if self.mode == "offline":
            raise ServiceError("offline mode and no saved response for this request")

        host = urlparse(url).netloc
        if self.failures.get(host, 0) >= self.max_failures:
            if saved:
                return from_cache(f"{host} is not answering")
            raise ServiceError(f"{host} is not answering and nothing is cached")

        wait = self.delay - (time.monotonic() - self.last_call.get(host, time.monotonic()))
        if wait > 0 or host not in self.last_call:
            time.sleep(wait if host in self.last_call else self.delay)

        status, body = None, ""
        try:
            self.api_calls += 1
            response = requests.get(url, params=params, timeout=30,
                                    headers={"User-Agent": USER_AGENT})
            status, body = response.status_code, response.text[:2000]
            response.raise_for_status()
            data = response.json()
            problem = check(data) if check else None
            if problem:
                raise ValueError(problem)
        except (requests.RequestException, ValueError) as exc:
            reason = f"HTTP {status}" if status and status >= 400 else str(exc)
            if params.get("api_key"):
                reason = reason.replace(params["api_key"], "***")
                body = body.replace(params["api_key"], "***")
            self._save(self.dir / "errors" / host,
                       {"received_at": now_utc().isoformat(), "url": url, "params": public,
                        "status": status, "error": reason, "body": body})
            self.failures[host] = self.failures.get(host, 0) + 1
            if saved:
                print(f"WARNING: {host} failed ({reason}); using cached data "
                      f"({age_text(saved['received_at'])}).", file=sys.stderr)
                return from_cache(reason)
            raise ServiceError(f"{host} failed: {reason}") from None
        finally:
            self.last_call[host] = time.monotonic()

        self.failures[host] = 0
        received = now_utc().isoformat()
        self._save(folder, {"received_at": received, "url": url, "params": public, "data": data})
        return data, {"source": "live", "retrieved_at": received, "reason": ""}


def point_in_ring(lon, lat, ring):
    """Ray casting: count the edges crossed by a ray going east from the point.
    An odd count means the point is inside the ring."""
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat):
            x_cross = xi + (lat - yi) * (xj - xi) / (yj - yi)
            if lon < x_cross:
                inside = not inside
        j = i
    return inside


def point_in_polygon(lon, lat, polygon):
    """polygon = [outer_ring, hole1, hole2, ...]"""
    if not polygon or not point_in_ring(lon, lat, polygon[0]):
        return False
    return not any(point_in_ring(lon, lat, hole) for hole in polygon[1:])


def haversine_km(lat1, lon1, lat2, lon2):
    radius = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def parse_boundaries(geojson):
    areas = []
    for feature in geojson.get("features", []):
        props, geom = feature.get("properties") or {}, feature.get("geometry") or {}
        name = str(props.get(NAME_FIELD) or "").strip()
        if geom.get("type") == "Polygon":
            polygons = [geom["coordinates"]]
        elif geom.get("type") == "MultiPolygon":
            polygons = geom["coordinates"]
        else:
            continue
        if not name:
            raise ValueError(f"Boundary feature has no '{NAME_FIELD}' property; "
                             f"found: {sorted(props)}")
        if abs(polygons[0][0][0][0]) > 180:
            raise ValueError("Boundary file is not in longitude/latitude (WGS84).")
        areas.append({"name": name, "polygons": polygons})
    if not areas:
        raise ValueError("No polygons found in the boundary file.")
    return areas


def find_area(lat, lon, areas):
    for area in areas:
        if any(point_in_polygon(lon, lat, p) for p in area["polygons"]):
            return area
    return None


def make_hotel(key, name, lat, lon, area):
    return {"hotel_key": key, "name": name, "lat": lat, "lon": lon,
            "neighbourhood": area["name"],
            "prices": {}, "taxes": {}, "cheapest_site": "", "cheapest_price": None,
            "total": None, "retrieved_at": "", "price_source": "", "status": "not requested"}


def set_prices(hotel, offers, meta, nights, rooms):
    """offers = list of (site, nightly_price_per_room, tax_or_None)."""
    for site, price, tax in offers:
        if site and isinstance(price, (int, float)) and price > 0:
            if site not in hotel["prices"] or price < hotel["prices"][site]:
                hotel["prices"][site] = float(price)
                hotel["taxes"][site] = tax
    hotel["retrieved_at"] = meta["retrieved_at"]
    hotel["price_source"] = meta["source"]
    if hotel["prices"]:
        site = min(hotel["prices"], key=hotel["prices"].get)
        hotel["cheapest_site"] = site
        hotel["cheapest_price"] = hotel["prices"][site]
        hotel["total"] = round(hotel["cheapest_price"] * nights * rooms, 2)
        hotel["status"] = "priced"
    else:
        hotel["status"] = "no price returned"


def xotelo_check(data):
    if not isinstance(data, dict):
        return "unexpected response format"
    if data.get("error"):
        return f"API error: {data['error']}"
    if not isinstance(data.get("result"), dict):
        return "response has no result"
    return None


def xotelo_hotels(client, areas, wanted):
    """Page through /list until `wanted` hotels inside the city have been found."""
    hotels, seen, offset = [], set(), 0
    while len(hotels) < wanted and offset < 1000:
        try:
            data, meta = client.get(f"{XOTELO}/list", {
                "location_key": LOCATION_KEY, "offset": offset, "limit": 100},
                check=xotelo_check)
        except ServiceError as exc:
            if hotels:
                print(f"WARNING: hotel list is incomplete: {exc}", file=sys.stderr)
                break
            raise
        page = data["result"].get("list") or []
        if not page:
            break
        for item in page:
            geo = item.get("geo") or {}
            try:
                lat, lon = float(geo["latitude"]), float(geo["longitude"])
            except (KeyError, TypeError, ValueError):
                continue
            key = item.get("key")
            area = find_area(lat, lon, areas)
            if not key or key in seen or area is None:
                continue
            seen.add(key)
            hotels.append(make_hotel(key, item.get("name", key), lat, lon, area))
            if len(hotels) == wanted:
                break
        offset += len(page)
        if offset >= data["result"].get("total_count", offset + 1):
            break
    return hotels


def xotelo_prices(client, hotels, check_in, nights, guests, rooms):
    check_out = check_in + timedelta(days=nights)
    for number, hotel in enumerate(hotels, 1):
        print(f"\r  prices {number}/{len(hotels)}", end="", file=sys.stderr, flush=True)
        params = {"hotel_key": hotel["hotel_key"], "chk_in": check_in.isoformat(),
                  "chk_out": check_out.isoformat(), "adults": guests,
                  "rooms": rooms, "currency": "USD"}
        try:
            data, meta = client.get(f"{XOTELO}/rates", params, check=xotelo_check)
        except ServiceError as exc:
            hotel["status"] = f"unavailable: {exc}"
            continue
        offers = [(r.get("name") or r.get("code"), r.get("rate"), r.get("tax"))
                  for r in data["result"].get("rates") or []]
        set_prices(hotel, offers, meta, nights, rooms)
    print(file=sys.stderr)


def serpapi_check(data):
    if not isinstance(data, dict):
        return "unexpected response format"
    return f"API error: {data['error']}" if data.get("error") else None


def serpapi_search(client, areas, wanted, check_in, nights, guests, rooms):
    """Google Hotels search. SerpApi's `adults` is the party size; room count is
    not sent, so this source is only used for one-room searches."""
    if rooms != 1:
        raise ServiceError("the SerpApi backup supports one-room searches only")
    key = os.environ.get("SERPAPI_KEY", "")
    if not key and client.mode != "offline":
        print("Note: SERPAPI_KEY is not set; only cached backup data can be used.",
              file=sys.stderr)
        client = CachedClient(client.dir, "offline")
    hotels, seen, token = [], set(), None
    for _ in range(6):
        params = {"engine": "google_hotels", "q": f"hotels in {CITY_NAME}",
                  "check_in_date": check_in.isoformat(),
                  "check_out_date": (check_in + timedelta(days=nights)).isoformat(),
                  "adults": guests, "currency": "USD", "gl": "us", "hl": "en",
                  "api_key": key}
        if token:
            params["next_page_token"] = token
        try:
            data, meta = client.get(SERPAPI, params, check=serpapi_check)
        except ServiceError as exc:
            if hotels:
                print(f"WARNING: backup list is incomplete: {exc}", file=sys.stderr)
                break
            raise
        for item in data.get("properties") or []:
            gps = item.get("gps_coordinates") or {}
            lat, lon = gps.get("latitude"), gps.get("longitude")
            if lat is None or lon is None:
                continue
            area = find_area(lat, lon, areas)
            ident = item.get("property_token") or f"{item.get('name')}|{lat}|{lon}"
            if area is None or ident in seen:
                continue
            seen.add(ident)
            hotel = make_hotel(ident, item.get("name", ident), lat, lon, area)
            offers = [(p.get("source"), (p.get("rate_per_night") or {}).get("extracted_lowest"), None)
                      for p in item.get("prices") or []]
            if not any(isinstance(price, (int, float)) for _, price, _ in offers):
                lowest = (item.get("rate_per_night") or {}).get("extracted_lowest")
                offers = [("Google Hotels (site not given)", lowest, None)]
            set_prices(hotel, offers, meta, nights, rooms)
            hotels.append(hotel)
            if len(hotels) == wanted:
                return hotels
        token = (data.get("serpapi_pagination") or {}).get("next_page_token")
        if not token:
            break
    return hotels


def normalise(text):
    return str(text).strip().lower()


def load_task2_top5(path):
    """Expected CSV columns: list, neighbourhood. The rows of the 'most incidents'
    list must have list = top5_most. Use Analysis Neighborhood names."""
    with open(path, newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    top = [r["neighbourhood"] for r in rows
           if (r.get("list") or "").strip().lower() == "top5_most" and r.get("neighbourhood")]
    if len(top) != 5:
        raise ValueError(f"{path}: expected 5 rows with list=top5_most, found {len(top)}.")
    return top


def check_top5(top5, areas):
    """Fail loudly on a name that matches nothing, so no exclusion is silently skipped."""
    known = {normalise(a["name"]) for a in areas}
    unknown = [t for t in top5 if normalise(t) not in known]
    if len({normalise(t) for t in top5}) != 5:
        raise ValueError("The top-5 list contains a repeated neighbourhood.")
    if unknown:
        raise ValueError(f"Top-5 entries not found in the boundary file: {unknown}")
    return {normalise(t) for t in top5}


def priced_sorted(hotels):
    return sorted((h for h in hotels if h["cheapest_price"] is not None),
                  key=lambda h: (h["cheapest_price"], h["name"]))


def cheapest_options(hotels, budget, excluded):
    within = [h for h in priced_sorted(hotels) if h["cheapest_price"] <= budget]
    best = within[0] if within else None
    calmer = None
    if excluded is not None:
        calmer = next((h for h in within
                       if normalise(h["neighbourhood"]) not in excluded), None)
    return best, calmer


def pick_hotel(hotels, query):
    q = query.strip().lower()
    exact = [h for h in hotels if q in (h["hotel_key"].lower(), h["name"].lower())]
    matches = exact or [h for h in hotels if q in h["name"].lower()]
    if len(matches) != 1:
        names = ", ".join(h["name"] for h in matches[:6]) or "none"
        raise ValueError(f"'{query}' must match exactly one hotel (matches: {names}).")
    return matches[0]


def nearby_hotels(anchor, hotels, radius_km=2.0):
    """Every other hotel within the radius, cheapest first; unpriced ones last."""
    found = []
    for hotel in hotels:
        if hotel["hotel_key"] == anchor["hotel_key"]:
            continue
        distance = haversine_km(anchor["lat"], anchor["lon"], hotel["lat"], hotel["lon"])
        if distance <= radius_km:
            found.append((hotel, distance))
    return sorted(found, key=lambda x: (x[0]["cheapest_price"] is None,
                                        x[0]["cheapest_price"] or 0, x[1]))


def freshness(hotel):
    if not hotel["retrieved_at"]:
        return hotel["status"]
    return f"{hotel['price_source']}, retrieved {hotel['retrieved_at']}, {age_text(hotel['retrieved_at'])}"


def price_columns(hotel):
    return {"price_source": hotel["price_source"], "retrieved_at": hotel["retrieved_at"],
            "price_age": age_text(hotel["retrieved_at"]) if hotel["retrieved_at"] else "",
            "status": hotel["status"]}


def blank(value):
    return "" if value is None else value


def write_csv(path, columns, rows):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, restval="")
        writer.writeheader()
        writer.writerows(rows)


def save_hotels(path, hotels, query, api):
    sites = sorted({s for h in hotels for s in h["prices"]})
    taxed = sorted({s for h in hotels for s, t in h["taxes"].items() if t is not None})
    rows = []
    for h in priced_sorted(hotels) + [h for h in hotels if h["cheapest_price"] is None]:
        row = {**query, "api": api, "hotel_key": h["hotel_key"], "hotel": h["name"],
               "latitude": h["lat"], "longitude": h["lon"],
               "neighbourhood": h["neighbourhood"],
               "cheapest_site": h["cheapest_site"],
               "cheapest_nightly_usd": blank(h["cheapest_price"]),
               "stay_total_usd": blank(h["total"]), **price_columns(h)}
        row.update({f"price_{s}": blank(h["prices"].get(s)) for s in sites})
        row.update({f"tax_{s}": blank(h["taxes"].get(s)) for s in taxed})
        rows.append(row)
    columns = (list(query) + ["api", "hotel_key", "hotel", "latitude", "longitude",
               "neighbourhood"] + [f"price_{s}" for s in sites]
               + [f"tax_{s}" for s in taxed]
               + ["cheapest_site", "cheapest_nightly_usd", "stay_total_usd",
                  "price_source", "retrieved_at", "price_age", "status"])
    write_csv(path, columns, rows)


def save_nearby(path, results):
    columns = ["selected_hotel", "nearby_hotel", "distance_km", "neighbourhood",
               "cheapest_nightly_usd", "cheapest_site", "stay_total_usd",
               "within_budget", "price_source", "retrieved_at", "price_age", "status"]
    rows = []
    for anchor, found, budget in results:
        for h, distance in found:
            price = h["cheapest_price"]
            rows.append({"selected_hotel": anchor["name"], "nearby_hotel": h["name"],
                         "distance_km": f"{distance:.3f}", "neighbourhood": h["neighbourhood"],
                         "cheapest_nightly_usd": blank(price),
                         "cheapest_site": h["cheapest_site"],
                         "stay_total_usd": blank(h["total"]),
                         "within_budget": "" if price is None else price <= budget,
                         **price_columns(h)})
    write_csv(path, columns, rows)


def show_option(label, hotel):
    if hotel is None:
        print(f"\n{label}: no priced hotel qualifies.")
        return
    print(f"\n{label}: {hotel['name']} ({hotel['neighbourhood']})")
    print(f"  ${hotel['cheapest_price']:,.2f} per room per night on {hotel['cheapest_site']}; "
          f"stay total ${hotel['total']:,.2f}")
    print("  By site: " + ", ".join(f"{s} ${p:,.2f}" for s, p in
                                    sorted(hotel["prices"].items(), key=lambda x: x[1])))
    print(f"  Price data: {freshness(hotel)}")


def search(client, check_in, nights, guests, rooms, wanted,
           boundaries_file=None, source="auto"):
    """Return (hotels, areas, api_name). Task 5 can import and call this."""
    if boundaries_file:
        geojson = json.loads(Path(boundaries_file).read_text(encoding="utf-8"))
    else:
        previous_mode = client.mode
        if previous_mode == "live":
            client.mode = "cache"
        try:
            geojson, _ = client.get(BOUNDARIES_URL)
        finally:
            client.mode = previous_mode
    areas = parse_boundaries(geojson)

    if source in ("auto", "xotelo"):
        hotels = []
        try:
            hotels = xotelo_hotels(client, areas, wanted)
        except ServiceError as exc:
            print(f"WARNING: Xotelo hotel list unavailable: {exc}", file=sys.stderr)
        if hotels:
            xotelo_prices(client, hotels, check_in, nights, guests, rooms)
        failed = not hotels or all(h["status"].startswith("unavailable") for h in hotels)
        if not failed or source == "xotelo":
            return hotels, areas, "Xotelo"
        print("The Xotelo hotel API is not answering and has no cached prices for this "
              "request. Trying the SerpApi backup.", file=sys.stderr)
        try:
            backup = serpapi_search(client, areas, wanted, check_in, nights, guests, rooms)
        except ServiceError as exc:
            print(f"WARNING: backup unavailable: {exc}", file=sys.stderr)
            backup = []
        return (backup, areas, "SerpApi Google Hotels") if backup else (hotels, areas, "Xotelo")

    return (serpapi_search(client, areas, wanted, check_in, nights, guests, rooms),
            areas, "SerpApi Google Hotels")


def positive_int(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def build_parser():
    p = argparse.ArgumentParser(description="SafeStay Task 4: San Francisco hotel search")
    p.add_argument("--check-in", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    p.add_argument("--nights", required=True, type=positive_int)
    p.add_argument("--guests", required=True, type=positive_int, help="adults (max 32)")
    p.add_argument("--rooms", type=positive_int, default=1)
    p.add_argument("--budget", required=True, type=float, help="max USD per room per night")
    p.add_argument("--max-hotels", type=positive_int, default=60,
                   help="use 60 for submission; 20 for the live demo")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--task2", help="Task 2 CSV for the check-in month")
    group.add_argument("--top5", help="five neighbourhood names, separated by ';'")
    p.add_argument("--nearby", action="append", default=[],
                   help="hotel name or key; repeat for several hotels")
    p.add_argument("--source", choices=["auto", "xotelo", "serpapi"], default="auto")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="call the API again")
    mode.add_argument("--offline", action="store_true", help="cache only")
    p.add_argument("--boundaries", help="local GeoJSON file instead of downloading")
    p.add_argument("--cache-dir", default="cache")
    p.add_argument("--out-dir", default=".")
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    today = date.today()
    if not today < args.check_in <= today + timedelta(days=330):
        parser.error("check-in must be in the future and within about 11 months")
    if args.guests > 32 or args.rooms > 8:
        parser.error("Xotelo allows at most 32 adults and 8 rooms")
    if not (math.isfinite(args.budget) and args.budget > 0):
        parser.error("budget must be a positive number")

    mode = "live" if args.live else "offline" if args.offline else "cache"
    client = CachedClient(args.cache_dir, mode)
    started = time.monotonic()
    try:
        top5 = None
        if args.task2:
            top5 = load_task2_top5(args.task2)
        elif args.top5:
            top5 = [t.strip() for t in args.top5.split(";") if t.strip()]
            if len(top5) != 5:
                raise ValueError("--top5 needs exactly five entries separated by ';'")

        hotels, areas, api = search(client, args.check_in, args.nights,
                                    args.guests, args.rooms, args.max_hotels,
                                    args.boundaries, args.source)
        if not hotels:
            raise ServiceError("no hotels could be retrieved from the APIs or the cache")
        excluded = check_top5(top5, areas) if top5 else None
    except (ServiceError, ValueError, OSError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    query = {"city": CITY_NAME, "check_in": args.check_in.isoformat(),
             "nights": args.nights, "guests": args.guests, "rooms": args.rooms}
    save_hotels(out / "t4_hotels.csv", hotels, query, api)

    priced = priced_sorted(hotels)
    cached = sum(h["price_source"] == "cached" for h in hotels)
    live = sum(h["price_source"] == "live" for h in hotels)
    print(f"\nSource: {api}. Hotels in city: {len(hotels)}; with prices: {len(priced)}; "
          f"price responses live: {live}, cached: {cached}.")
    if api != "Xotelo":
        print("SerpApi results come with their hotel list; 'live'/'cached' describes that response.")
    if cached:
        oldest = min(h["retrieved_at"] for h in hotels if h["price_source"] == "cached")
        print(f"Oldest cached price data: {age_text(oldest)} (retrieved {oldest}).")
    missing = sum(h["status"].startswith("unavailable") for h in hotels)
    if missing:
        print(f"WARNING: prices unavailable for {missing} hotels, so results are incomplete.")
    if len(hotels) < 50:
        print("NOTE: fewer than 50 hotels. Task 4's submitted output needs at least 50.")

    best, calmer = cheapest_options(hotels, args.budget, excluded)
    show_option(f"Cheapest within ${args.budget:,.2f}", best)
    if excluded is None:
        print("\nCalmer-area option: not computed. Give --task2 or --top5 for the check-in month.")
    else:
        show_option("Cheapest within budget outside the month's top-5 reported-incident areas", calmer)

    try:
        if args.nearby:
            anchors = [pick_hotel(hotels, q) for q in args.nearby]
        else:
            anchors = []
            for h in [best, calmer] + priced + hotels:
                if h is not None and h not in anchors and len(anchors) < 2:
                    anchors.append(h)
            print("\nNo --nearby given, so two hotels were chosen automatically.")
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    results = []
    for anchor in anchors:
        found = nearby_hotels(anchor, hotels)
        results.append((anchor, found, args.budget))
        print(f"\nWithin 2 km of {anchor['name']} ({len(found)} hotels in the retrieved list):")
        for h, distance in found:
            price = "no price" if h["cheapest_price"] is None else f"${h['cheapest_price']:,.2f}"
            print(f"  {price:>10}  {distance:5.2f} km  {h['name']} "
                  f"[{h['neighbourhood']}] ({freshness(h)})")
    save_nearby(out / "t4_nearby.csv", results)

    print(f"\nSaved {out / 't4_hotels.csv'} and {out / 't4_nearby.csv'}")
    print(f"API calls: {client.api_calls}; time: {time.monotonic() - started:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
