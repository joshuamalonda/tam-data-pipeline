"""Step 1: pull Google Maps listings for every town from the RapidAPI "Maps Data" API.

Every town gets a text search per search term. Big cities also get "nearby" searches on a grid.

Usage:
    python scripts/step1_scrape.py --towns "Town A"            # show the request estimate only
    python scripts/step1_scrape.py --towns "Town A" --confirm  # actually run
    python scripts/step1_scrape.py --confirm                   # every town in config.json
"""

import math
import os
import re
import sys
import time
from datetime import date

import requests

from common import CONFIG, DATA_FOLDER, ask_for_confirmation_flag, load_keys_or_stop, read_csv, write_csv
from locations import CITY_GRIDS, all_towns, region_for_town

API_HOST = "maps-data.p.rapidapi.com"
SEARCH_TERMS = CONFIG["search"]["search_terms"]
RESULTS_PER_PAGE = 20          # The most the API returns in one request.
MAX_PAGES_PER_SEARCH = 3       # Up to 60 places per search, close to the old Apify limit of 50.
GRID_SPACING_KM = CONFIG["search"]["grid_spacing_km"]
GRID_ZOOM = CONFIG["search"]["grid_zoom"]
# The plan allows 30,000 requests a month; stop well before that.
MONTHLY_REQUEST_LIMIT = 25_000
SECONDS_BETWEEN_REQUESTS = 0.3

TOWNS_FOLDER = DATA_FOLDER / "towns"
RAW_OUTPUT_FILE = DATA_FOLDER / "raw_maps.csv"
UK_POSTCODE_PATTERN = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", re.I)
COLUMNS = ["place_id", "name", "google_category", "address", "postcode", "phone", "website", "rating",
           "review_count", "date_pulled", "town", "region", "search_term", "search_method"]


class RequestCounter:
    """Counts requests made by this run and stops before the monthly limit is reached."""

    def __init__(self):
        self.made_this_run = 0
        self.used_this_month = 0

    def record(self, response):
        """Update the counts from the API's own quota headers, and stop if we are at the limit."""
        self.made_this_run += 1
        plan_limit = response.headers.get("X-RateLimit-Requests-Limit")
        remaining = response.headers.get("X-RateLimit-Requests-Remaining")
        if plan_limit and remaining:
            self.used_this_month = int(plan_limit) - int(remaining)
        if self.used_this_month >= MONTHLY_REQUEST_LIMIT:
            sys.exit(f"Stopping: {self.used_this_month:,} requests used this month (limit {MONTHLY_REQUEST_LIMIT:,}).")


def call_api(counter, endpoint, params):
    """GET one API endpoint and return its list of places."""
    time.sleep(SECONDS_BETWEEN_REQUESTS)
    headers = {"x-rapidapi-key": os.environ["RAPIDAPI_KEY"], "x-rapidapi-host": API_HOST}
    response = requests.get(f"https://{API_HOST}/{endpoint}", headers=headers, params=params, timeout=60)
    counter.record(response)
    response.raise_for_status()
    return response.json().get("data") or []


def search_all_pages(counter, endpoint, params):
    """Page through one search until a page is short or adds nothing new."""
    places_by_id = {}
    for page in range(MAX_PAGES_PER_SEARCH):
        page_places = call_api(counter, endpoint, {**params, "limit": RESULTS_PER_PAGE,
                                                    "offset": page * RESULTS_PER_PAGE})
        new_places = [place for place in page_places if place.get("place_id") not in places_by_id]
        places_by_id.update({place.get("place_id"): place for place in new_places})
        if len(page_places) < RESULTS_PER_PAGE or not new_places:
            break
    return list(places_by_id.values())


def grid_points(centre_latitude, centre_longitude, radius_km):
    """Return (latitude, longitude) points GRID_SPACING_KM apart, covering a circle around the centre."""
    kilometres_per_degree_latitude = 111.0
    kilometres_per_degree_longitude = 111.0 * math.cos(math.radians(centre_latitude))
    steps = int(radius_km // GRID_SPACING_KM)
    points = []
    for north_step in range(-steps, steps + 1):
        for east_step in range(-steps, steps + 1):
            north_km, east_km = north_step * GRID_SPACING_KM, east_step * GRID_SPACING_KM
            if math.hypot(north_km, east_km) <= radius_km:
                points.append((round(centre_latitude + north_km / kilometres_per_degree_latitude, 5),
                               round(centre_longitude + east_km / kilometres_per_degree_longitude, 5)))
    return points


def postcode_from_address(address):
    """Take the UK postcode from the end of an address, e.g. '... Town A AB1 2CD' -> 'AB1 2CD'."""
    matches = UK_POSTCODE_PATTERN.findall(address or "")
    return matches[-1].upper() if matches else ""


def place_to_row(place, town, search_term, search_method):
    """Pick the columns we keep from one place."""
    return {
        "place_id": place.get("place_id") or "",
        "name": place.get("name") or "",
        "google_category": "; ".join(place.get("types") or []),
        "address": place.get("full_address") or "",
        "postcode": postcode_from_address(place.get("full_address")),
        "phone": place.get("phone_number") or "",
        "website": place.get("website") or "",
        "rating": place.get("rating") or "",
        "review_count": place.get("review_count") or "",
        "date_pulled": date.today().isoformat(),
        "town": town,
        "region": region_for_town(town),
        "search_term": search_term,
        "search_method": search_method,
    }


def scrape_town(counter, town):
    """Run every search for one town and return one row per unique place_id."""
    rows_by_place_id = {}

    def add_places(places, search_term, search_method):
        for place in places:
            if place.get("is_permanently_closed"):
                continue
            # The first search to find a place is the one recorded.
            rows_by_place_id.setdefault(place.get("place_id"), place_to_row(place, town, search_term, search_method))

    for search_term in SEARCH_TERMS:
        text_params = {"query": f"{search_term} in {town}, United Kingdom", "country": "gb", "lang": "en"}
        add_places(search_all_pages(counter, "searchmaps.php", text_params), search_term, "searchmaps")
        if town in CITY_GRIDS:
            for latitude, longitude in grid_points(*CITY_GRIDS[town]):
                nearby_params = {"query": search_term, "lat": latitude, "lng": longitude,
                                 "zoom": GRID_ZOOM, "country": "gb", "lang": "en"}
                add_places(search_all_pages(counter, "nearby.php", nearby_params), search_term, "nearby grid")
    return list(rows_by_place_id.values())


def most_requests_for(towns):
    """The most requests these towns could need if every search used all its pages."""
    searches = sum(1 + len(grid_points(*CITY_GRIDS[town])) if town in CITY_GRIDS else 1 for town in towns)
    return searches * len(SEARCH_TERMS) * MAX_PAGES_PER_SEARCH


def chosen_towns():
    """Return the towns named after --towns (comma separated), or all towns."""
    if "--towns" not in sys.argv:
        return all_towns()
    requested = sys.argv[sys.argv.index("--towns") + 1].split(",")
    unknown = [town for town in requested if town not in all_towns()]
    if unknown:
        sys.exit(f"Unknown towns: {', '.join(unknown)}")
    return requested


def town_file(town):
    """Return the path where one town's results are saved."""
    return TOWNS_FOLDER / f"{town.lower().replace(' ', '_')}.csv"


def combine_town_files():
    """Join every saved town file into data/raw_maps.csv."""
    town_files = sorted(TOWNS_FOLDER.glob("*.csv"))
    rows = [row for path in town_files for row in read_csv(path)]
    write_csv(RAW_OUTPUT_FILE, rows, COLUMNS)
    print(f"Combined {len(rows)} rows from {len(town_files)} towns into {RAW_OUTPUT_FILE}")


def main():
    load_keys_or_stop()
    # Towns already saved are skipped, so a failed run can be restarted without repeating requests.
    towns_to_run = [town for town in chosen_towns() if not town_file(town).exists()]
    ask_for_confirmation_flag(
        f"Towns to search: {len(towns_to_run)} ({', '.join(towns_to_run) or 'none'})\n"
        f"Most requests: {most_requests_for(towns_to_run):,} (usually far fewer: most searches end after 1 page)\n"
        f"The run stops by itself once {MONTHLY_REQUEST_LIMIT:,} requests are used this month."
    )

    counter = RequestCounter()
    for town in towns_to_run:
        print(f"Searching {town}...")
        rows = scrape_town(counter, town)
        # Save each town as soon as it finishes, so a later failure loses nothing.
        write_csv(town_file(town), rows, COLUMNS)
        print(f"  saved {len(rows)} places | requests this run: {counter.made_this_run} "
              f"| used this month: {counter.used_this_month:,}")
    combine_town_files()


if __name__ == "__main__":
    main()
