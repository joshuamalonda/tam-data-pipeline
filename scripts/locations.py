"""The towns to search, grouped by region. The values come from config.json."""

from common import CONFIG

TOWNS_BY_REGION = CONFIG["search"]["towns_by_region"]

# Big cities also get "nearby" searches on a grid of points, so places near borders are not missed.
# Each entry is (centre latitude, centre longitude, radius in km to cover).
CITY_GRIDS = {
    town: (grid["latitude"], grid["longitude"], grid["radius_km"])
    for town, grid in CONFIG["search"]["city_grids"].items()
}

# Local authority names (as postcodes.io returns them) that make up each region of the target area.
DISTRICTS_BY_REGION = CONFIG["area"]["districts_by_region"]


def all_towns():
    """Return every town name in one list."""
    return [town for towns in TOWNS_BY_REGION.values() for town in towns]


def region_for_town(town):
    """Return the region name for a town in the list."""
    for region, towns in TOWNS_BY_REGION.items():
        if town in towns:
            return region
    return ""


def region_for_district(district):
    """Return the region for a local authority name, or '' if it is outside the target area."""
    for region, districts in DISTRICTS_BY_REGION.items():
        if district in districts:
            return region
    return ""
