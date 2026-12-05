"""Step 7: verify owner emails with MillionVerifier, and catch-all domains with BounceBan.

For each owner, candidate emails are (in order): the owner's email found on the website,
then the guesses from step 6 (one guess if the company's format is known).
  1. MillionVerifier checks candidates one by one and stops at the first 'ok'.
  2. If the domain is catch-all, only the most likely candidate goes to BounceBan.
  3. If nothing is confirmed, the company's role inbox (info@ etc.) is used instead.

Usage:
    python scripts/step7_verify_emails.py            # show checks per provider and cost only
    python scripts/step7_verify_emails.py --confirm  # actually verify
"""

import json
import os
import time

import requests

from common import DATA_FOLDER, ask_for_confirmation_flag, load_keys_or_stop, read_csv, write_csv

OWNERS_INPUT_FILE = DATA_FOLDER / "owners.csv"
GUESSES_INPUT_FILE = DATA_FOLDER / "email_guesses.csv"
VERIFIED_OUTPUT_FILE = DATA_FOLDER / "verified_contacts.csv"
# Every answer is saved, so no email is ever paid for twice.
VERIFICATION_CACHE = DATA_FOLDER / "verification_cache.json"

MILLIONVERIFIER_URL = "https://api.millionverifier.com/api/v3/"
MILLIONVERIFIER_CREDITS_URL = "https://api.millionverifier.com/api/v3/credits"
BOUNCEBAN_URL = "https://api-waterfall.bounceban.com/v1/verify/single"
BOUNCEBAN_ACCOUNT_URL = "https://api.bounceban.com/v1/account"
# MillionVerifier's smallest pack: $39 for 10,000 credits. Catch-all and unknown answers are not charged.
MILLIONVERIFIER_DOLLARS_PER_CHECK = 39 / 10_000
BOUNCEBAN_TIMEOUT_RETRIES = 3
NO_OWNER = "no_current_person"
OUTPUT_COLUMNS = ["company", "company_number", "owner_name", "owner_title", "email", "status", "source",
                  "checks_made"]


# ---------- Provider calls ----------

def load_cache():
    """Return earlier answers: {"millionverifier:<email>": answer, "bounceban:<email>": answer}."""
    return json.loads(VERIFICATION_CACHE.read_text()) if VERIFICATION_CACHE.exists() else {}


def save_cache(cache):
    """Write answers to disk straight away, so an interruption keeps what was paid for."""
    VERIFICATION_CACHE.write_text(json.dumps(cache, indent=1))


def millionverifier_check(email):
    """Return MillionVerifier's answer: result is ok, catch_all, unknown, invalid, disposable or error."""
    response = requests.get(MILLIONVERIFIER_URL, timeout=70,
                            params={"api": os.environ["MILLIONVERIFIER_API_KEY"], "email": email, "timeout": 20})
    answer = response.json()
    if answer.get("error"):
        raise SystemExit(f"MillionVerifier error: {answer['error']}")
    return {"result": answer.get("result"), "subresult": answer.get("subresult")}


def bounceban_check(email):
    """Return BounceBan's answer: result is deliverable, risky, undeliverable or unknown.

    'deepverify' mode is for emails at the person's own company domain, which is our case.
    On a timeout the same request is sent again; BounceBan does not charge again within 30 minutes.
    """
    headers = {"Authorization": os.environ["BOUNCEBAN_API_KEY"]}
    for _ in range(BOUNCEBAN_TIMEOUT_RETRIES):
        response = requests.get(BOUNCEBAN_URL, headers=headers, timeout=120,
                                params={"email": email, "mode": "deepverify"})
        if response.status_code == 408:
            continue
        response.raise_for_status()
        answer = response.json()
        return {"result": answer.get("result"), "score": answer.get("score"),
                "credits_consumed": answer.get("credits_consumed", 0)}
    return {"result": "unknown", "score": None, "credits_consumed": 0}


def cached_check(cache, provider_name, check_function, email):
    """Use a saved answer if there is one; otherwise ask the provider and save the answer."""
    key = f"{provider_name}:{email}"
    if key not in cache:
        cache[key] = check_function(email)
        save_cache(cache)
    return cache[key]


def millionverifier_credits():
    """Return the MillionVerifier credit balance (this call is free)."""
    response = requests.get(MILLIONVERIFIER_CREDITS_URL, params={"api": os.environ["MILLIONVERIFIER_API_KEY"]},
                            timeout=30)
    return response.json().get("credits")


def bounceban_credits():
    """Return the BounceBan credit balance (this call is free), or None if it is not in the answer."""
    response = requests.get(BOUNCEBAN_ACCOUNT_URL, headers={"Authorization": os.environ["BOUNCEBAN_API_KEY"]},
                            timeout=30)
    return response.json().get("available_credits")


# ---------- Deciding each owner's contact ----------

def candidate_emails(owner_row, guesses_by_company):
    """The owner's emails to try, most likely first: one found on the site, then the guesses."""
    found_on_site = [owner_row["owner_email"]] if owner_row["owner_email"] else []
    return found_on_site + guesses_by_company.get(owner_row["company_number"], [])


def describe_source(email, owner_row):
    """Say where an email came from: printed on the website, or built from a format."""
    if email == owner_row["owner_email"]:
        return "found on website"
    if owner_row.get("email_format"):
        return f"guessed using company format {owner_row['email_format']}"
    return "guessed from common formats"


def verify_owner(owner_row, candidates, cache):
    """Return (email, status, source, checks made) for one owner, following the waterfall."""
    checks_made = []
    for email in candidates:
        answer = cached_check(cache, "millionverifier", millionverifier_check, email)
        checks_made.append(f"MillionVerifier {email}: {answer['result']}")
        if answer["result"] == "ok":
            return email, "valid", f"{describe_source(email, owner_row)}; MillionVerifier ok", checks_made
        if answer["result"] == "catch_all":
            # Every address at a catch-all domain looks the same, so only the most likely one goes on.
            most_likely = candidates[0]
            bounceban_answer = cached_check(cache, "bounceban", bounceban_check, most_likely)
            checks_made.append(f"BounceBan {most_likely}: {bounceban_answer['result']}")
            if bounceban_answer["result"] == "deliverable":
                return (most_likely, "catch_all_confirmed",
                        f"{describe_source(most_likely, owner_row)}; catch-all domain; BounceBan deliverable",
                        checks_made)
            break
    return role_inbox_fallback(owner_row, checks_made)


def role_inbox_fallback(owner_row, checks_made):
    """Use the company's first role inbox if no owner email was confirmed; otherwise no contact."""
    role_inboxes = [email for email in owner_row["role_inboxes"].split("; ") if email]
    if role_inboxes:
        return role_inboxes[0], "role_inbox", "role inbox from website (owner email not confirmed)", checks_made
    return "", "none", "no confirmed email and no role inbox", checks_made


def contact_row(owner_row, email, status, source, checks_made):
    """One line of the output file."""
    return {"company": owner_row["company_name"], "company_number": owner_row["company_number"],
            "owner_name": owner_row["owner_name"], "owner_title": owner_row["owner_title"],
            "email": email, "status": status, "source": source, "checks_made": " | ".join(checks_made)}


# ---------- Estimate and run ----------

def show_estimate_and_ask(owner_rows, guesses_by_company, cache):
    """Print the most checks each provider could need, and their cost, then stop unless --confirm."""
    people = [row for row in owner_rows if row["owner_name"] != NO_OWNER]
    millionverifier_most = sum(
        1 for row in people for email in candidate_emails(row, guesses_by_company)
        if f"millionverifier:{email}" not in cache)
    bounceban_most = sum(1 for row in people if candidate_emails(row, guesses_by_company))
    ask_for_confirmation_flag(
        f"Owners to verify: {len(people)}\n"
        f"MillionVerifier: at most {millionverifier_most} checks (stops at first valid per owner), "
        f"at most ${millionverifier_most * MILLIONVERIFIER_DOLLARS_PER_CHECK:.2f} at $39/10,000; "
        f"catch-all and unknown answers are free. Credits now: {millionverifier_credits()}\n"
        f"BounceBan: at most {bounceban_most} checks (1 per owner, catch-all domains only), "
        f"from your free credits. Credits now: {bounceban_credits()}"
    )


def main():
    load_keys_or_stop(extra_key_names=["MILLIONVERIFIER_API_KEY", "BOUNCEBAN_API_KEY"])
    owner_rows = read_csv(OWNERS_INPUT_FILE)
    guesses_by_company = {}
    for guess in read_csv(GUESSES_INPUT_FILE):
        guesses_by_company.setdefault(guess["company_number"], []).append(guess["guessed_email"])
    cache = load_cache()
    show_estimate_and_ask(owner_rows, guesses_by_company, cache)

    bounceban_credits_before = bounceban_credits()
    output_rows = []
    for row in owner_rows:
        if row["owner_name"] == NO_OWNER:
            output_rows.append(contact_row(row, *role_inbox_fallback(row, [])))
            continue
        print(f"Verifying {row['company_name']} ({row['owner_name']})...")
        output_rows.append(contact_row(row, *verify_owner(row, candidate_emails(row, guesses_by_company), cache)))
        time.sleep(0.2)
    write_csv(VERIFIED_OUTPUT_FILE, output_rows, OUTPUT_COLUMNS)

    statuses = [row["status"] for row in output_rows]
    catch_all_owners = sum(1 for row in output_rows if "catch_all" in row["checks_made"])
    bounceban_credits_after = bounceban_credits()
    print(f"Owners:                  {sum(1 for row in owner_rows if row['owner_name'] != NO_OWNER)}")
    print(f"Verified emails (valid): {statuses.count('valid')}")
    print(f"Catch-all domains:       {catch_all_owners} ({statuses.count('catch_all_confirmed')} confirmed by BounceBan)")
    print(f"Role inbox fallbacks:    {statuses.count('role_inbox')}")
    print(f"No contact:              {statuses.count('none')}")
    if isinstance(bounceban_credits_before, (int, float)) and isinstance(bounceban_credits_after, (int, float)):
        print(f"BounceBan credits used:  {bounceban_credits_before - bounceban_credits_after:g} "
              f"({bounceban_credits_after:g} left)")
    print(f"MillionVerifier credits left: {millionverifier_credits()}")
    print(f"Saved {VERIFIED_OUTPUT_FILE}")


if __name__ == "__main__":
    main()
