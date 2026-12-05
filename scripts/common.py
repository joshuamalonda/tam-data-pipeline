"""Shared helpers used by every step of the pipeline."""

import csv
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
# Set TAM_DATA_FOLDER (e.g. data/one_town_test) to run a step on a separate set of files.
DATA_FOLDER = PROJECT_ROOT / os.getenv("TAM_DATA_FOLDER", "data")
OUTPUT_FOLDER = PROJECT_ROOT / "output"
CONFIG_FILE = PROJECT_ROOT / "config.json"

REQUIRED_KEY_NAMES = ["RAPIDAPI_KEY", "COMPANIES_HOUSE_API_KEY", "OPENAI_API_KEY"]


def load_config():
    """Return the niche settings from config.json (search terms, towns, classifier rules and so on)."""
    if not CONFIG_FILE.exists():
        sys.exit("Stopping: config.json is missing. Copy config.example.json to config.json and fill it in.")
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


CONFIG = load_config()


def load_keys_or_stop(extra_key_names=()):
    """Load .env and stop the script if any required key name is missing or blank.

    Only key names are ever printed, never their values.
    """
    load_dotenv(PROJECT_ROOT / ".env")
    missing_names = [name for name in [*REQUIRED_KEY_NAMES, *extra_key_names] if not os.getenv(name)]
    if missing_names:
        sys.exit(f"Stopping: these keys are missing or blank in .env: {', '.join(missing_names)}")


def read_csv(path):
    """Return the rows of a CSV file as a list of dictionaries."""
    with open(path, newline="", encoding="utf-8") as csv_file:
        return list(csv.DictReader(csv_file))


def write_csv(path, rows, column_names=None):
    """Write a list of dictionaries to a CSV file, creating folders as needed."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if column_names is None:
        column_names = list(rows[0].keys()) if rows else []
    with open(path, "w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=column_names, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def website_domain(website):
    """Turn a website address into a bare domain, e.g. 'https://www.abc.co.uk/x' -> 'abc.co.uk'."""
    if not website:
        return ""
    if "://" not in website:
        website = "http://" + website
    host = urlparse(website).netloc.lower().split(":")[0]
    return host.removeprefix("www.")


def normalise_phone(phone):
    """Keep only digits and write UK numbers in the 0xxxx form, so duplicates compare equal."""
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("44"):
        digits = "0" + digits[2:]
    return digits


def normalise_postcode(postcode):
    """Upper-case a postcode and remove spaces, e.g. 'ab1 2cd' -> 'AB12CD'."""
    return re.sub(r"\s", "", postcode or "").upper()


def postcode_outward_code(postcode):
    """Return the first half of a UK postcode, e.g. 'AB1 2CD' -> 'AB1'."""
    compact = normalise_postcode(postcode)
    # The inward code is always the last three characters.
    return compact[:-3] if len(compact) > 3 else compact


def normalise_company_name(name):
    """Simplify a business name for comparison: lower case, no punctuation or 'ltd'-style words."""
    words = re.sub(r"[^a-z0-9& ]", " ", (name or "").lower()).replace("&", " and ").split()
    filler_words = {"ltd", "limited", "plc", "llp", "uk", "the", "co", "company"}
    return " ".join(word for word in words if word not in filler_words)


def ask_for_confirmation_flag(message):
    """Stop unless the script was started with --confirm, so nothing paid runs by accident."""
    if "--confirm" not in sys.argv:
        print(message)
        sys.exit("Not run. Re-run with --confirm to go ahead.")


def with_note(row, note):
    """Return a copy of the row with a note added after any existing notes."""
    existing_note = row.get("notes", "")
    return {**row, "notes": "; ".join(part for part in [existing_note, note] if part)}
