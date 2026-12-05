"""Step 4: read each website and keep only firms that match the classifier rule in config.json.

Usage:
    python scripts/step4_commercial_filter.py            # fetch sites, pre-filter, show API cost estimate
    python scripts/step4_commercial_filter.py --confirm  # also call the OpenAI API
"""

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor

from openai import OpenAI

from common import (CONFIG, DATA_FOLDER, ask_for_confirmation_flag, load_keys_or_stop, read_csv, website_domain,
                    with_note, write_csv)
from websites import read_site_text

MATCHED_INPUT_FILE = DATA_FOLDER / "companies_house.csv"
HOMEPAGES_FOLDER = DATA_FOLDER / "homepages"
CLASSIFIER = CONFIG["classifier"]
# Bump rules_version in config.json when the instructions change, so old answers are not reused.
CLASSIFICATION_RULES_VERSION = CLASSIFIER["rules_version"]
# The name of the model's yes/no/unsure answer, also used as a column name.
ANSWER_FIELD = CLASSIFIER["answer_field"]
# Short description of a match, used in notes and the summary, e.g. "model: not <match label>".
MATCH_LABEL = CLASSIFIER["match_label"]
SHEET_TAB_NAME = CONFIG["output"]["sheet_tab_name"]
CLASSIFICATIONS_CACHE = DATA_FOLDER / f"classifications_v{CLASSIFICATION_RULES_VERSION}.json"
QUALIFIED_OUTPUT_FILE = DATA_FOLDER / "qualified.csv"
UNSURE_OUTPUT_FILE = DATA_FOLDER / "unsure_review.csv"
REJECTED_OUTPUT_FILE = DATA_FOLDER / "rejected.csv"

# Cheapest current (not deprecated) "mini" model on OpenAI's pricing page, checked 2026-12-04.
# gpt-4o-mini is cheaper but its snapshot shuts down on 2027-01-14, so it was not chosen.
MODEL_NAME = "gpt-5.4-mini"
INPUT_PRICE_PER_MILLION_TOKENS_USD = 0.75
OUTPUT_PRICE_PER_MILLION_TOKENS_USD = 4.50
MAXIMUM_TEXT_CHARACTERS = 12_000
EXPECTED_OUTPUT_TOKENS = 200
PROMPT_OVERHEAD_TOKENS = 350
FETCH_WORKERS = 8

COMMERCIAL_PATTERN = re.compile(CLASSIFIER["commercial_keywords"], re.I)
DOMESTIC_PATTERN = re.compile(CLASSIFIER["domestic_keywords"], re.I)

CLASSIFICATION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [ANSWER_FIELD, "domestic_only", "services", "sectors", "summary"],
    "properties": {
        ANSWER_FIELD: {"type": "string", "enum": ["yes", "no", "unsure"]},
        "domestic_only": {"type": "string", "enum": ["yes", "no"]},
        "services": {"type": "array", "items": {"type": "string"}},
        "sectors": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
}
INSTRUCTIONS = CLASSIFIER["instructions"]


def text_file_for(domain):
    """Return where a site's text is saved."""
    return HOMEPAGES_FOLDER / f"{domain}.txt"


def fetch_and_save_site(company):
    """Read the company's site (unless already saved) and return (status, text)."""
    domain = website_domain(company["website"])
    if not domain:
        return "no website", ""
    saved_file = text_file_for(domain)
    if saved_file.exists():
        return "ok", saved_file.read_text(encoding="utf-8")
    status, text = read_site_text(company["website"])
    if text:
        saved_file.parent.mkdir(parents=True, exist_ok=True)
        saved_file.write_text(text, encoding="utf-8")
    return status, text


def looks_domestic_only(text):
    """True when the site mentions domestic work but no commercial terms at all."""
    return bool(DOMESTIC_PATTERN.search(text)) and not COMMERCIAL_PATTERN.search(text)


def estimate_api_cost(texts):
    """Return (token estimate, dollar estimate) for classifying these texts. About 4 characters per token."""
    input_tokens = sum(len(text[:MAXIMUM_TEXT_CHARACTERS]) // 4 + PROMPT_OVERHEAD_TOKENS for text in texts)
    output_tokens = EXPECTED_OUTPUT_TOKENS * len(texts)
    dollars = (input_tokens * INPUT_PRICE_PER_MILLION_TOKENS_USD
               + output_tokens * OUTPUT_PRICE_PER_MILLION_TOKENS_USD) / 1_000_000
    return input_tokens + output_tokens, dollars


def check_model_is_listed(openai_client):
    """Stop if MODEL_NAME is not in the account's live model list; show the mini models that are."""
    model_ids = {model.id for model in openai_client.models.list()}
    if MODEL_NAME not in model_ids:
        mini_models = sorted(model_id for model_id in model_ids if "mini" in model_id)
        raise SystemExit(f"{MODEL_NAME} is not available. Mini models on this account: {', '.join(mini_models)}")


def classify_site(openai_client, company_name, text):
    """Ask the model to classify one website and return its JSON answer as a dictionary."""
    response = openai_client.chat.completions.create(
        model=MODEL_NAME,
        messages=[
            {"role": "system", "content": INSTRUCTIONS},
            {"role": "user", "content": f"Company: {company_name}\n\n{text[:MAXIMUM_TEXT_CHARACTERS]}"},
        ],
        response_format={"type": "json_schema",
                         "json_schema": {"name": "classification", "strict": True, "schema": CLASSIFICATION_SCHEMA}},
    )
    return json.loads(response.choices[0].message.content)


def load_cache():
    """Return earlier classifications so re-runs do not pay twice."""
    return json.loads(CLASSIFICATIONS_CACHE.read_text()) if CLASSIFICATIONS_CACHE.exists() else {}


def add_classification(company, classification):
    """Copy the model's answer onto the company row."""
    return {**company,
            ANSWER_FIELD: classification[ANSWER_FIELD],
            "domestic_only": classification["domestic_only"],
            "services": "; ".join(classification["services"]),
            "sectors": "; ".join(classification["sectors"]),
            "commercial_summary": classification["summary"]}


def main():
    load_keys_or_stop()
    companies = read_csv(MATCHED_INPUT_FILE)

    print(f"Fetching {len(companies)} websites (robots.txt respected)...")
    with ThreadPoolExecutor(FETCH_WORKERS) as pool:
        site_results = list(pool.map(fetch_and_save_site, companies))

    unsure_rows, rejected_rows, to_classify = [], [], []
    for company, (status, text) in zip(companies, site_results):
        if status != "ok":
            unsure_rows.append(with_note({**company, ANSWER_FIELD: "unsure"}, f"website: {status}"))
        elif looks_domestic_only(text):
            rejected_rows.append(with_note({**company, "domestic_only": "yes"}, "keyword pre-filter: domestic only"))
        else:
            to_classify.append((company, text))

    cache = load_cache()
    not_yet_classified = [(company, text) for company, text in to_classify if company["company_number"] not in cache]
    tokens, dollars = estimate_api_cost([text for _, text in not_yet_classified])
    print(f"Sites read: {sum(1 for status, _ in site_results if status == 'ok')} of {len(companies)}")
    print(f"Dropped by keyword pre-filter (domestic only): {len(rejected_rows)}")
    if not_yet_classified:
        ask_for_confirmation_flag(
            f"Sites to send to {MODEL_NAME}: {len(not_yet_classified)}\n"
            f"Estimated tokens: {tokens:,}  Estimated cost: ${dollars:.2f}"
            f" (at ${INPUT_PRICE_PER_MILLION_TOKENS_USD}/M input, ${OUTPUT_PRICE_PER_MILLION_TOKENS_USD}/M output)"
        )
        openai_client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
        check_model_is_listed(openai_client)
        for position, (company, text) in enumerate(not_yet_classified, start=1):
            print(f"[{position}/{len(not_yet_classified)}] {company['name']}")
            cache[company["company_number"]] = classify_site(openai_client, company["name"], text)
            # Save after every call so an interruption keeps what was already paid for.
            CLASSIFICATIONS_CACHE.write_text(json.dumps(cache, indent=1))

    qualified_rows = []
    for company, _ in to_classify:
        row = add_classification(company, cache[company["company_number"]])
        if row["domestic_only"] == "yes" or row[ANSWER_FIELD] == "no":
            rejected_rows.append(with_note(row, f"model: not {MATCH_LABEL}"))
        elif row[ANSWER_FIELD] == "unsure":
            unsure_rows.append(row)
        else:
            qualified_rows.append(row)

    all_columns = list(companies[0].keys()) + [ANSWER_FIELD, "domestic_only", "services", "sectors",
                                              "commercial_summary"] if companies else []
    write_csv(QUALIFIED_OUTPUT_FILE, qualified_rows, all_columns)
    write_csv(UNSURE_OUTPUT_FILE, unsure_rows, all_columns)
    write_csv(REJECTED_OUTPUT_FILE, rejected_rows, all_columns)
    print(f"{SHEET_TAB_NAME + ' (qualified):':<29}{len(qualified_rows)}")
    print(f"Unsure (for your review):    {len(unsure_rows)}")
    print(f"Rejected:                    {len(rejected_rows)}")


if __name__ == "__main__":
    main()
