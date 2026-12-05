"""Step 2: merge duplicate listings, drop national chains and drop places outside the target area."""

from collections import defaultdict

import requests

from common import (CONFIG, DATA_FOLDER, normalise_company_name, normalise_phone, normalise_postcode,
                    read_csv, website_domain, write_csv)
from locations import region_for_district

RAW_INPUT_FILE = DATA_FOLDER / "raw_maps.csv"
DEDUPED_OUTPUT_FILE = DATA_FOLDER / "deduped.csv"
POSTCODE_LOOKUP_URL = "https://api.postcodes.io/postcodes"
AREA_NAME = CONFIG["area"]["area_name"]
# A website with this many different addresses is treated as a national chain or branch network.
BRANCH_LIMIT = 5
COLUMNS = ["place_id", "name", "address", "postcode", "phone", "website", "domain", "google_category", "rating",
           "review_count", "date_pulled", "town", "region", "found_in_towns", "found_by_terms", "notes"]


def find_group_leader(leaders, index):
    """Follow the chain of links to the first row of the group this row belongs to."""
    while leaders[index] != index:
        index = leaders[index]
    return index


def group_duplicates(rows):
    """Return lists of row positions that share a place_id, a domain, a phone, or a name + postcode."""
    leaders = list(range(len(rows)))
    first_row_with_value = {}
    for index, row in enumerate(rows):
        match_keys = [
            ("place_id", row.get("place_id", "")),
            ("domain", website_domain(row["website"])),
            ("phone", normalise_phone(row["phone"])),
            ("name_postcode", normalise_company_name(row["name"]) + "|" + normalise_postcode(row["postcode"])),
        ]
        for key_type, value in match_keys:
            if not value or value.startswith("|") or value.endswith("|"):
                continue  # Skip blank values so unrelated rows are not merged.
            earlier_index = first_row_with_value.setdefault((key_type, value), index)
            leaders[find_group_leader(leaders, index)] = find_group_leader(leaders, earlier_index)

    groups = defaultdict(list)
    for index in range(len(rows)):
        groups[find_group_leader(leaders, index)].append(index)
    return list(groups.values())


def merge_group(rows):
    """Combine duplicate rows into one, keeping the most complete row and every town/term."""
    best_row = max(rows, key=lambda row: sum(1 for value in row.values() if value))
    merged = dict(best_row)
    merged["domain"] = website_domain(best_row["website"])
    merged["found_in_towns"] = "; ".join(sorted({row["town"] for row in rows}))
    merged["found_by_terms"] = "; ".join(sorted({row["search_term"] for row in rows}))
    merged["notes"] = ""
    return merged


def domains_with_many_branches(raw_rows):
    """Return the domains listed at BRANCH_LIMIT or more different addresses."""
    addresses_by_domain = defaultdict(set)
    for row in raw_rows:
        domain = website_domain(row["website"])
        if domain:
            addresses_by_domain[domain].add(normalise_postcode(row["postcode"]) or row["address"])
    return {domain for domain, addresses in addresses_by_domain.items() if len(addresses) >= BRANCH_LIMIT}


def look_up_districts(postcodes):
    """Return {postcode: local authority name} using postcodes.io, 100 postcodes per request."""
    districts = {}
    unique_postcodes = sorted({postcode for postcode in postcodes if postcode})
    for start in range(0, len(unique_postcodes), 100):
        batch = unique_postcodes[start:start + 100]
        response = requests.post(POSTCODE_LOOKUP_URL, json={"postcodes": batch}, timeout=30)
        response.raise_for_status()
        for item in response.json()["result"]:
            found = item["result"]
            districts[item["query"]] = found["admin_district"] if found else None
    return districts


def keep_target_area_only(rows):
    """Drop rows whose postcode is outside the target area; set each kept row's region from its postcode."""
    districts = look_up_districts(normalise_postcode(row["postcode"]) for row in rows)
    kept_rows = []
    for row in rows:
        postcode = normalise_postcode(row["postcode"])
        if not postcode:
            row["notes"] = "no postcode on Google; region taken from search town"
            kept_rows.append(row)
        elif districts.get(postcode) is None:
            row["notes"] = "postcode not recognised; region taken from search town"
            kept_rows.append(row)
        elif region_for_district(districts[postcode]):
            row["region"] = region_for_district(districts[postcode])
            kept_rows.append(row)
    return kept_rows


def main():
    raw_rows = read_csv(RAW_INPUT_FILE)
    merged_rows = [merge_group([raw_rows[index] for index in group]) for group in group_duplicates(raw_rows)]

    chain_domains = domains_with_many_branches(raw_rows)
    local_rows = [row for row in merged_rows if row["domain"] not in chain_domains]
    in_area_rows = keep_target_area_only(local_rows)

    write_csv(DEDUPED_OUTPUT_FILE, in_area_rows, COLUMNS)
    print(f"Raw listings:                 {len(raw_rows)}")
    print(f"After merging duplicates:     {len(merged_rows)}")
    print(f"After dropping chains ({len(chain_domains)} domains): {len(local_rows)}")
    print(f"After {AREA_NAME} postcode check: {len(in_area_rows)}")
    print(f"Saved {DEDUPED_OUTPUT_FILE}")


if __name__ == "__main__":
    main()
