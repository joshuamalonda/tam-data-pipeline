"""Small Companies House API client: search, profile, directors and filed turnover."""

import os
import re
import time

import requests

API_BASE = "https://api.company-information.service.gov.uk"
# The API allows 600 requests per five minutes, so wait half a second between calls.
SECONDS_BETWEEN_REQUESTS = 0.5
TIMEOUT_RETRIES = 3
SECONDS_AFTER_TIMEOUT = 30
# Inline XBRL tags that hold turnover in UK accounts.
TURNOVER_TAG_NAMES = ["TurnoverRevenue", "Turnover", "Revenue"]


def get_with_timeout_retries(url, params=None, headers=None):
    """GET a URL with the API key; if the server is slow to answer, wait and try again a few times."""
    for attempt in range(1, TIMEOUT_RETRIES + 1):
        try:
            return requests.get(url, params=params, headers=headers,
                                auth=(os.environ["COMPANIES_HOUSE_API_KEY"], ""), timeout=60)
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            if attempt == TIMEOUT_RETRIES:
                raise
            print(f"  Companies House did not answer; waiting {SECONDS_AFTER_TIMEOUT}s (attempt {attempt})")
            time.sleep(SECONDS_AFTER_TIMEOUT)


def get_json(url, params=None):
    """GET a Companies House URL with the API key and return JSON, or None if not found."""
    time.sleep(SECONDS_BETWEEN_REQUESTS)
    response = get_with_timeout_retries(url, params)
    if response.status_code == 429:
        # Rate limited: wait for the five-minute window to clear, then try once more.
        time.sleep(60)
        return get_json(url, params)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


def search_companies(name):
    """Return up to 10 search results for a company name."""
    results = get_json(f"{API_BASE}/search/companies", {"q": name, "items_per_page": 10})
    return results.get("items", []) if results else []


def company_profile(company_number):
    """Return the full company profile."""
    return get_json(f"{API_BASE}/company/{company_number}") or {}


def readable_officer_name(officer_name):
    """Turn 'SMITH, John Paul' into 'John Paul Smith'."""
    surname, _, first_names = officer_name.partition(",")
    return f"{first_names.strip()} {surname.strip().title()}".strip()


def current_director_records(company_number):
    """Return the directors who have not resigned, as Companies House officer records."""
    officers = get_json(f"{API_BASE}/company/{company_number}/officers", {"items_per_page": 100}) or {}
    return [officer for officer in officers.get("items", [])
            if officer.get("officer_role") == "director" and not officer.get("resigned_on")]


def current_directors(company_number):
    """Return 'Name (appointed date)' for each current director, joined into one string."""
    return "; ".join(f"{readable_officer_name(officer['name'])} (appointed {officer.get('appointed_on', '?')})"
                     for officer in current_director_records(company_number))


def latest_accounts_document_url(company_number):
    """Return the document-metadata URL of the latest accounts filing, or ''."""
    history = get_json(f"{API_BASE}/company/{company_number}/filing-history",
                       {"category": "accounts", "items_per_page": 1}) or {}
    items = history.get("items", [])
    return items[0].get("links", {}).get("document_metadata", "") if items else ""


def turnover_from_ixbrl(document_text):
    """Find the first turnover figure in inline XBRL accounts, or return ''.

    The current year is normally tagged before the previous year, so the first match is used.
    """
    for tag_name in TURNOVER_TAG_NAMES:
        pattern = rf'<ix:nonFraction[^>]*name="[^"]*:{tag_name}"[^>]*>([^<]*)<'
        match = re.search(pattern, document_text, re.IGNORECASE)
        if not match:
            continue
        digits = re.sub(r"[^\d.]", "", match.group(1))
        if not digits:
            continue
        # A 'scale' attribute of 3 means the figure is shown in thousands.
        scale_match = re.search(r'scale="(-?\d+)"', match.group(0))
        scale = int(scale_match.group(1)) if scale_match else 0
        return str(round(float(digits) * 10 ** scale))
    return ""


def filed_turnover(company_number):
    """Return turnover from the latest accounts if they were filed electronically and show it."""
    metadata_url = latest_accounts_document_url(company_number)
    if not metadata_url:
        return ""
    metadata = get_json(metadata_url) or {}
    if "application/xhtml+xml" not in metadata.get("resources", {}):
        return ""  # Paper or PDF-only filing: no machine-readable figures.
    time.sleep(SECONDS_BETWEEN_REQUESTS)
    try:
        response = get_with_timeout_retries(f"{metadata_url}/content", headers={"Accept": "application/xhtml+xml"})
    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
        # Turnover is a nice-to-have: if the accounts document will not download, leave it blank and carry on.
        return ""
    return turnover_from_ixbrl(response.text) if response.ok else ""
