"""Step 3: match each business to Companies House and keep only active limited companies.

Progress is saved after every business, so a stopped run carries on where it left off.
"""

import json
import re
from difflib import SequenceMatcher

from common import (DATA_FOLDER, load_keys_or_stop, normalise_company_name, normalise_postcode,
                    postcode_outward_code, read_csv, with_note, write_csv)
from companies_house import company_profile, current_directors, filed_turnover, search_companies

DEDUPED_INPUT_FILE = DATA_FOLDER / "deduped.csv"
MATCHED_OUTPUT_FILE = DATA_FOLDER / "companies_house.csv"
UNMATCHED_OUTPUT_FILE = DATA_FOLDER / "companies_house_unmatched.csv"
LOW_CONFIDENCE_OUTPUT_FILE = DATA_FOLDER / "companies_house_low_confidence.csv"
PROGRESS_FILE = DATA_FOLDER / "companies_house_progress.jsonl"

LIMITED_COMPANY_TYPES = {"ltd", "plc", "private-limited-guarant-nsc",
                         "private-limited-guarant-nsc-limited-exemption",
                         "private-limited-shares-section-30-exemption"}
# Accounts types that never show turnover, so we do not spend API calls looking.
ACCOUNTS_WITHOUT_TURNOVER = {"micro-entity", "dormant", ""}
MATCH_COLUMNS = ["company_number", "company_name", "match_confidence", "match_reason", "sic_codes",
                 "incorporated_on", "accounts_type", "turnover", "directors"]


def search_name_variants(google_name):
    """Return the Google name, plus a shorter version without a ' - tagline' or ' | tagline'."""
    short_name = re.split(r"\s+[-|–:]\s+", google_name)[0].strip()
    return [google_name] if short_name == google_name else [google_name, short_name]


def name_similarity(first_name, second_name):
    """Score two names from 0 to 1 after removing punctuation and words like 'Ltd'.

    If every word of the shorter name (at least two words) appears in the longer one,
    e.g. 'Acme Group (AG)' inside 'Acme Group Services (AG)', it scores at least 0.9.
    """
    first_clean, second_clean = normalise_company_name(first_name), normalise_company_name(second_name)
    letter_score = SequenceMatcher(None, first_clean, second_clean).ratio()
    shorter_words, longer_words = sorted([set(first_clean.split()), set(second_clean.split())], key=len)
    if len(shorter_words) >= 2 and shorter_words <= longer_words:
        return max(letter_score, 0.9)
    return letter_score


def postcode_agreement(business_postcode, candidate):
    """Return 'full', 'area' or '' depending on how well the registered office postcode matches."""
    candidate_postcode = candidate.get("address", {}).get("postal_code", "")
    if not business_postcode or not candidate_postcode:
        return ""
    if normalise_postcode(business_postcode) == normalise_postcode(candidate_postcode):
        return "full"
    if postcode_outward_code(business_postcode) == postcode_outward_code(candidate_postcode):
        return "area"
    return ""


def confidence_level(similarity, postcode_match):
    """Turn name similarity and postcode agreement into high / medium / low."""
    if similarity >= 0.9 and postcode_match:
        return "high"
    if similarity >= 0.9 or (similarity >= 0.75 and postcode_match == "full"):
        return "medium"
    return "low"


def candidate_rank(scored_candidate):
    """Sort key: best name first, then a full postcode match, then an area match, then active."""
    candidate, similarity, postcode_match = scored_candidate
    return (round(similarity, 2), postcode_match == "full", bool(postcode_match),
            candidate.get("company_status") == "active")


def best_candidate(business):
    """Search Companies House and return (candidate, similarity, postcode_match) for the best hit."""
    name_variants = search_name_variants(business["name"])
    scored_candidates = []
    for search_name in name_variants:
        for candidate in search_companies(search_name):
            similarity = max(name_similarity(name, candidate["title"]) for name in name_variants)
            postcode_match = postcode_agreement(business["postcode"], candidate)
            scored_candidates.append((candidate, similarity, postcode_match))
    if not scored_candidates:
        return None, 0.0, ""
    return max(scored_candidates, key=candidate_rank)


def company_details(company_number):
    """Pull the profile, directors and (if filed) turnover for one company."""
    profile = company_profile(company_number)
    accounts_type = profile.get("accounts", {}).get("last_accounts", {}).get("type", "")
    return {
        "company_number": company_number,
        "company_name": profile.get("company_name", ""),
        "company_status": profile.get("company_status", ""),
        "company_type": profile.get("type", ""),
        "sic_codes": "; ".join(profile.get("sic_codes", [])),
        "incorporated_on": profile.get("date_of_creation", ""),
        "accounts_type": accounts_type,
        "turnover": "" if accounts_type in ACCOUNTS_WITHOUT_TURNOVER else filed_turnover(company_number),
        "directors": current_directors(company_number),
    }


def match_business(business):
    """Return the business row with Companies House columns added, or None if no usable match."""
    candidate, similarity, postcode_match = best_candidate(business)
    if candidate is None or similarity < 0.6:
        return None
    confidence = confidence_level(similarity, postcode_match)
    reason = f"name {similarity:.0%} similar to '{candidate['title']}'; postcode match: {postcode_match or 'none'}"
    return {**business, **company_details(candidate["company_number"]),
            "match_confidence": confidence, "match_reason": reason}


def is_active_limited(company):
    """True for an active limited company."""
    return company["company_status"] == "active" and company["company_type"] in LIMITED_COMPANY_TYPES


def progress_key(business):
    """A stable id for one business, used to skip it if the run is restarted."""
    return business.get("place_id") or f"{business['name']}|{business['postcode']}"


def load_progress():
    """Return {business key: (outcome, row)} for every business already checked."""
    if not PROGRESS_FILE.exists():
        return {}
    progress = {}
    for line in PROGRESS_FILE.read_text(encoding="utf-8").splitlines():
        saved = json.loads(line)
        progress[saved["key"]] = (saved["outcome"], saved["row"])
    return progress


def check_business(business):
    """Return (outcome, row) for one business: 'matched', 'low_confidence' or 'unmatched'."""
    company = match_business(business)
    if company is None:
        return "unmatched", with_note(business, "no similar company found")
    if not is_active_limited(company):
        return "unmatched", with_note(business, f"best match {company['company_name']} is "
                                                f"{company['company_status']} {company['company_type']}")
    if company["match_confidence"] == "low":
        # A weak match is not trusted: it goes to a review file instead of the main list.
        return "low_confidence", with_note(company, f"unconfirmed match: {company['match_reason']}")
    return "matched", company


def main():
    load_keys_or_stop()
    businesses = read_csv(DEDUPED_INPUT_FILE)
    progress = load_progress()
    print(f"Already checked in an earlier run: {sum(1 for business in businesses if progress_key(business) in progress)}")
    with open(PROGRESS_FILE, "a", encoding="utf-8") as progress_file:
        for position, business in enumerate(businesses, start=1):
            key = progress_key(business)
            if key in progress:
                continue
            print(f"[{position}/{len(businesses)}] {business['name']}")
            outcome, row = check_business(business)
            progress[key] = (outcome, row)
            # Save each result straight away, so a crash or restart loses nothing.
            progress_file.write(json.dumps({"key": key, "outcome": outcome, "row": row}) + "\n")
            progress_file.flush()

    results = [progress[progress_key(business)] for business in businesses]
    matched_rows = [row for outcome, row in results if outcome == "matched"]
    low_confidence_rows = [row for outcome, row in results if outcome == "low_confidence"]
    unmatched_rows = [row for outcome, row in results if outcome == "unmatched"]

    business_columns = list(businesses[0].keys()) if businesses else []
    write_csv(MATCHED_OUTPUT_FILE, matched_rows, business_columns + MATCH_COLUMNS)
    write_csv(LOW_CONFIDENCE_OUTPUT_FILE, low_confidence_rows, business_columns + MATCH_COLUMNS)
    write_csv(UNMATCHED_OUTPUT_FILE, unmatched_rows, business_columns)
    print(f"Active limited companies (high/medium match): {len(matched_rows)}")
    print(f"Low-confidence matches for review: {len(low_confidence_rows)} (see {LOW_CONFIDENCE_OUTPUT_FILE.name})")
    print(f"Not matched or not active limited: {len(unmatched_rows)} (see {UNMATCHED_OUTPUT_FILE.name})")


if __name__ == "__main__":
    main()
