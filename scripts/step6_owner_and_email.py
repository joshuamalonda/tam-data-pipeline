"""Step 6: find the owner and an email for each qualified company. Nothing paid is called here.

Owner  = a current Companies House director (preferring one also named on the website).
Emails = only addresses actually printed on the company's own pages.
If there is no named email, common formats are listed as unverified guesses.
"""

import html
import re
from concurrent.futures import ThreadPoolExecutor

from common import DATA_FOLDER, load_keys_or_stop, read_csv, website_domain, write_csv
from companies_house import current_director_records, readable_officer_name
from websites import read_site_pages, visible_text

QUALIFIED_INPUT_FILE = DATA_FOLDER / "qualified.csv"
OWNERS_OUTPUT_FILE = DATA_FOLDER / "owners.csv"
ROLE_INBOXES_OUTPUT_FILE = DATA_FOLDER / "role_inboxes.csv"
GUESSES_OUTPUT_FILE = DATA_FOLDER / "email_guesses.csv"

CONTACT_PAGE_WORDS = ["contact", "about", "team", "people", "who-we-are"]
FETCH_WORKERS = 8
NO_OWNER = "no_current_person"

EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
CLOUDFLARE_EMAIL_PATTERN = re.compile(r'data-cfemail="([0-9a-fA-F]+)"')
ROLE_WORDS = {"info", "sales", "office", "admin", "enquiries", "enquiry", "hello", "contact", "accounts",
              "service", "services", "support", "mail", "reception", "jobs", "careers", "hr", "quotes",
              "bookings", "team", "general", "help", "estimating", "tenders", "invoices", "service-desk",
              "servicedesk", "helpdesk", "maintenance", "projects", "design", "engineering", "orders"}
FREE_MAIL_DOMAINS = {"gmail.com", "googlemail.com", "hotmail.com", "hotmail.co.uk", "outlook.com", "live.co.uk",
                     "yahoo.com", "yahoo.co.uk", "btinternet.com", "icloud.com", "aol.com", "sky.com"}
IMAGE_ENDINGS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
# Email formats in the order they are most common at small UK firms.
EMAIL_FORMATS = {
    "first": "{first}", "first.last": "{first}.{last}", "firstlast": "{first}{last}",
    "flast": "{first_initial}{last}", "f.last": "{first_initial}.{last}", "first_last": "{first}_{last}",
    "last": "{last}", "firstl": "{first}{last_initial}",
}


# ---------- Owner ----------

def split_officer_name(officer_name):
    """Turn 'SMITH, John Paul' into ('John', 'Smith')."""
    surname, _, first_names = officer_name.partition(",")
    first_name = first_names.split()[0] if first_names.split() else ""
    return first_name.title(), surname.strip().title()


def is_named_on_site(officer, site_text):
    """True when the director's first name and surname appear together on the website.

    Surname alone is not enough: in family firms it is often part of the company name.
    """
    first_name, surname = split_officer_name(officer["name"])
    if not first_name or not surname:
        return False
    full_name_pattern = rf"\b{re.escape(first_name)}\s+(?:\w+\s+)?{re.escape(surname)}\b"
    return re.search(full_name_pattern, site_text, re.I) is not None


def choose_owner(directors, site_text):
    """Pick one director and say why. Returns (officer or None, source text)."""
    people = [officer for officer in directors if "," in officer["name"]]  # Skip company directors.
    if not people:
        return None, "Companies House: no current director who is a person"
    if len(people) == 1:
        return people[0], "Companies House: only current director"
    named_on_site = [officer for officer in people if is_named_on_site(officer, site_text)]
    if named_on_site:
        return named_on_site[0], f"Companies House: 1 of {len(people)} directors, also named on website"
    earliest = min(people, key=lambda officer: officer.get("appointed_on", "9999"))
    return earliest, f"Companies House: earliest appointed of {len(people)} directors (none named on website)"


def owner_title(officer):
    """'Director', plus their stated occupation when it adds something."""
    occupation = (officer.get("occupation") or "").strip().title()
    if occupation and "director" not in occupation.lower() and occupation.lower() != "none":
        return f"Director ({occupation})"
    return "Director"


# ---------- Emails ----------

def decode_cloudflare_email(encoded):
    """Cloudflare hides emails as hex; the first byte is a key that each later byte is XOR-ed with."""
    key = int(encoded[:2], 16)
    return "".join(chr(int(encoded[position:position + 2], 16) ^ key) for position in range(2, len(encoded), 2))


def emails_on_page(source):
    """Return every email address on a page, including mailto links and Cloudflare-hidden ones."""
    found = set(EMAIL_PATTERN.findall(html.unescape(source)))
    found.update(decode_cloudflare_email(encoded) for encoded in CLOUDFLARE_EMAIL_PATTERN.findall(source))
    return {email.lower().strip(".") for email in found}


def belongs_to_company(email, site_domain):
    """Keep emails at the company's own domain or a free mail service; drop web designers' and junk."""
    email_domain = email.split("@")[-1]
    if email.endswith(IMAGE_ENDINGS):
        return False
    return email_domain == site_domain or email_domain.endswith("." + site_domain) or email_domain in FREE_MAIL_DOMAINS


def is_role_inbox(email):
    """True for shared inboxes like info@, sales@ or office.north@."""
    local_part = email.split("@")[0]
    first_word = re.split(r"[^a-z]", local_part)[0]
    return local_part in ROLE_WORDS or first_word in ROLE_WORDS


def is_owner_email(email, first_name, surname):
    """True when the part before @ clearly contains the owner's first name or surname."""
    local_part = re.sub(r"[^a-z]", "", email.split("@")[0])
    first, last = clean_name_part(first_name), clean_name_part(surname)
    return (len(first) >= 3 and first in local_part) or (len(last) >= 3 and last in local_part)


def clean_name_part(name_part):
    """Lower case with only letters, ready to use in an email address."""
    return re.sub(r"[^a-z]", "", name_part.lower())


def infer_email_format(colleague_email, site_text):
    """Work out the company's email format from a colleague's address, or return ''.

    'j.smith' -> 'f.last', 'john.smith' -> 'first.last', 'john_smith' -> 'first_last'.
    A single word is only trusted if it appears as a name on the site:
    'john' with 'John' on the site -> 'first'; 'msmith' with 'Smith' on the site -> 'flast'.
    """
    local_part = colleague_email.split("@")[0].lower()
    if re.fullmatch(r"[a-z]\.[a-z]+", local_part):
        return "f.last"
    if re.fullmatch(r"[a-z]{2,}\.[a-z]+", local_part):
        return "first.last"
    if re.fullmatch(r"[a-z]+_[a-z]+", local_part):
        return "first_last"
    if not local_part.isalpha():
        return ""
    # Remove email addresses first, or the colleague's own address would count as their name.
    text_without_emails = EMAIL_PATTERN.sub(" ", site_text)
    words_on_site = set(re.findall(r"[a-z]+", text_without_emails.lower()))
    if local_part in words_on_site:
        return "first"
    if len(local_part) > 3 and local_part[1:] in words_on_site:
        return "flast"
    return ""


def guessed_emails(first_name, surname, domain, known_format=""):
    """Email guesses built from a real name and domain, most likely first. These are guesses, not facts.

    If the company's format is known, only that one guess is returned.
    """
    first, last = clean_name_part(first_name), clean_name_part(surname)
    if not first or not last:
        return []
    name_parts = {"first": first, "last": last, "first_initial": first[0], "last_initial": last[0]}
    formats = [known_format] if known_format else list(EMAIL_FORMATS)
    return [f"{EMAIL_FORMATS[format_name].format(**name_parts)}@{domain}" for format_name in formats]


# ---------- Putting it together ----------

def collect_site(company):
    """Fetch the homepage and contact/about/team pages. Returns {url: source} (empty if none)."""
    if not company["website"]:
        return {}
    _, pages = read_site_pages(company["website"], CONTACT_PAGE_WORDS)
    return pages


def sorted_company_emails(pages, site_domain):
    """Return [(email, page url)] for each company email found, first sighting kept."""
    first_page_for_email = {}
    for url, source in pages.items():
        for email in sorted(emails_on_page(source)):
            if belongs_to_company(email, site_domain):
                first_page_for_email.setdefault(email, url)
    return list(first_page_for_email.items())


def owner_and_email_row(company, pages):
    """Return (owner row, role inbox rows, guess rows) for one company."""
    site_domain = website_domain(company["website"])
    site_text = " ".join(visible_text(source) for source in pages.values())
    owner, source_note = choose_owner(current_director_records(company["company_number"]), site_text)
    first_name, surname = split_officer_name(owner["name"]) if owner else ("", "")

    company_emails = sorted_company_emails(pages, site_domain)
    role_inboxes = [(email, url) for email, url in company_emails if is_role_inbox(email)]
    personal_emails = [email for email, _ in company_emails if not is_role_inbox(email)]
    owner_emails = [email for email in personal_emails if owner and is_owner_email(email, first_name, surname)]
    other_emails = [email for email in personal_emails if email not in owner_emails]

    # Only colleague emails at the company's own domain show the company's format.
    colleague_formats = [(email, infer_email_format(email, site_text)) for email in other_emails
                         if email.endswith("@" + site_domain)]
    known_formats = [(email, format_name) for email, format_name in colleague_formats if format_name]
    known_format = known_formats[0][1] if known_formats else ""

    can_guess = owner and not owner_emails and site_domain and site_domain not in FREE_MAIL_DOMAINS
    guesses = guessed_emails(first_name, surname, site_domain, known_format) if can_guess else []

    owner_row = {**company,
                 "owner_name": readable_officer_name(owner["name"]) if owner else NO_OWNER,
                 "owner_title": owner_title(owner) if owner else "",
                 "owner_source": source_note,
                 "owner_email": owner_emails[0] if owner_emails else "",
                 "other_emails_on_site": "; ".join(other_emails),
                 "role_inboxes": "; ".join(email for email, _ in role_inboxes),
                 "email_format": f"{known_format} (from {known_formats[0][0]})" if known_format else "",
                 "email_guess_count": len(guesses),
                 "pages_checked": len(pages)}
    role_rows = [{"company_number": company["company_number"], "company": company["company_name"],
                  "domain": site_domain, "email": email, "found_on": url} for email, url in role_inboxes]
    guess_rows = [{"company_number": company["company_number"], "company": company["company_name"],
                   "owner_name": owner_row["owner_name"], "guessed_email": guess, "verified": "not yet"}
                  for guess in guesses]
    return owner_row, role_rows, guess_rows


def main():
    load_keys_or_stop()
    companies = read_csv(QUALIFIED_INPUT_FILE)
    print(f"Fetching contact/about/team pages for {len(companies)} companies (robots.txt respected)...")
    with ThreadPoolExecutor(FETCH_WORKERS) as pool:
        all_pages = list(pool.map(collect_site, companies))

    owner_rows, role_rows, guess_rows = [], [], []
    for company, pages in zip(companies, all_pages):
        owner_row, company_role_rows, company_guess_rows = owner_and_email_row(company, pages)
        owner_rows.append(owner_row)
        role_rows.extend(company_role_rows)
        guess_rows.extend(company_guess_rows)

    write_csv(OWNERS_OUTPUT_FILE, owner_rows)
    write_csv(ROLE_INBOXES_OUTPUT_FILE, role_rows, ["company_number", "company", "domain", "email", "found_on"])
    write_csv(GUESSES_OUTPUT_FILE, guess_rows, ["company_number", "company", "owner_name", "guessed_email", "verified"])

    rows_needing_guesses = sum(1 for row in owner_rows if row["email_guess_count"])
    print(f"Qualified rows:            {len(owner_rows)}")
    print(f"Owners found:              {sum(1 for row in owner_rows if row['owner_name'] != NO_OWNER)}")
    print(f"Named owner emails found:  {sum(1 for row in owner_rows if row['owner_email'])}")
    print(f"Role inboxes:              {len(role_rows)} (across {len({row['company_number'] for row in role_rows})} companies)")
    print(f"Rows needing email guesses: {rows_needing_guesses} ({len(guess_rows)} unverified guesses in {GUESSES_OUTPUT_FILE.name})")


if __name__ == "__main__":
    main()
