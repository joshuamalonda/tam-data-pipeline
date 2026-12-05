# tam-data-pipeline

Maps every company in a B2B niche from public data. It finds businesses on Google Maps, matches them to Companies House, uses an AI model to read each website and keep only real players in the niche, then finds the owner and a verified email for each.

The niche itself (search terms, towns, regions and the classifier's rules) lives in `config.json`, so the same code works for any niche and area in the UK.

The pipeline is a set of numbered scripts. Each one reads the previous step's CSV from the data folder and writes its own.

## How it works

```mermaid
flowchart TB
    config[/"config.json<br/>search terms, towns, regions, classifier rules"/]
    step1["1. Scrape<br/>Google Maps listings per town and search term,<br/>plus grid searches around big cities"]
    step2["2. Dedupe<br/>merge duplicates, drop chains,<br/>keep postcodes inside the target area"]
    step3["3. Companies House<br/>match each business, keep active limited companies,<br/>add directors, accounts type and turnover"]
    step4["4. AI classification<br/>read each website, keyword pre-filter,<br/>AI model decides if the niche is a main line of work"]
    step5["5. Output<br/>Google Sheets-ready CSV and Excel file,<br/>largest companies first"]
    step6["6. Owner and email<br/>pick the owner from current directors,<br/>collect and guess email addresses"]
    step7["7. Verify emails<br/>MillionVerifier, then BounceBan for catch-all domains,<br/>role inbox as a fallback"]

    config --> step1
    step1 --> step2 --> step3 --> step4 --> step5 --> step6 --> step7
```

## Cost controls

- **`--confirm`**: every paid step (1, 4 and 7) first shows its request count or cost estimate, then stops. Nothing is spent until you run it again with `--confirm`.
- **Caching**: paid answers are saved and reused, so nothing is paid for twice. AI classifications are saved in `classifications_v<rules_version>.json`, email checks in `verification_cache.json` and website text in `homepages/`.
- **Request cap**: step 1 reads the API's own quota headers and stops by itself before 25,000 requests in a month.
- **Resumable**: step 1 saves each town as it finishes and skips towns already saved. Steps 3, 4 and 7 save progress after every company. A stopped run picks up where it left off.

## Setup

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.json config.json
```

Then fill in `config.json` for your niche (see below). It is listed in `.gitignore`, so your niche stays private.

Create a `.env` file in this folder with these key names. Never commit it and never paste its values anywhere.

| Key name | Used for |
|---|---|
| `RAPIDAPI_KEY` | Google Maps listings (RapidAPI "Maps Data API") |
| `COMPANIES_HOUSE_API_KEY` | Company matching, directors, filed accounts |
| `OPENAI_API_KEY` | Classifying websites (step 4) |
| `MILLIONVERIFIER_API_KEY` | Email verification (step 7) |
| `BOUNCEBAN_API_KEY` | Catch-all email confirmation (step 7) |

Each script checks that the keys it needs exist (it prints names only, never values) and stops if any are missing.

## Filling in config.json

| Setting | What it is |
|---|---|
| `search.search_terms` | What to type into Google Maps, e.g. "your niche keyword". Each term is searched in every town. |
| `search.towns_by_region` | The towns to search, grouped under region names of your choice. |
| `search.city_grids` | Big towns that also get "nearby" searches on a grid: centre latitude, longitude and the radius in km to cover. |
| `search.grid_spacing_km`, `search.grid_zoom` | Distance between grid points and the map zoom used for grid searches. |
| `area.area_name` | The name of your target area, used in the step 2 summary. |
| `area.districts_by_region` | Local authority names (as postcodes.io returns them) for each region. Step 2 drops any business whose postcode falls outside these. |
| `classifier.instructions` | The rule the AI model follows to decide whether the niche is a main line of the company's work. |
| `classifier.answer_field` | The name of the model's yes / no / unsure answer. It is also a column name in the step 4 files. |
| `classifier.match_label` | A short description of a match, used in notes such as "model: not target match". |
| `classifier.commercial_keywords`, `classifier.domestic_keywords` | Keyword pre-filter (regular expressions). A site that mentions domestic words but no commercial words is dropped before the AI is called. |
| `classifier.rules_version` | Bump this whenever you change the instructions, so old cached answers are not reused. |
| `website_fetching.user_agent` | The user agent sent when reading websites and checking robots.txt. |
| `output.sheet_tab_name` | The name of the first tab in the Excel file. |

## Running it

Run from this folder. Each paid step shows its cost first; add `--confirm` to go ahead.

```
.venv/bin/python scripts/step1_scrape.py --towns "Town A"   # estimate for one town
.venv/bin/python scripts/step1_scrape.py --confirm          # every town in config.json
.venv/bin/python scripts/step2_dedupe.py
.venv/bin/python scripts/step3_companies_house.py
.venv/bin/python scripts/step4_commercial_filter.py         # shows the AI cost estimate
.venv/bin/python scripts/step4_commercial_filter.py --confirm
.venv/bin/python scripts/step5_output.py
.venv/bin/python scripts/step6_owner_and_email.py
.venv/bin/python scripts/step7_verify_emails.py             # shows the verification cost
.venv/bin/python scripts/step7_verify_emails.py --confirm
```

| Step | Script | Output (in `data/`) |
|---|---|---|
| 1 | `step1_scrape.py` | `towns/<town>.csv`, `raw_maps.csv` |
| 2 | `step2_dedupe.py` | `deduped.csv` |
| 3 | `step3_companies_house.py` | `companies_house.csv`, `companies_house_low_confidence.csv`, `companies_house_unmatched.csv` |
| 4 | `step4_commercial_filter.py` | `qualified.csv`, `unsure_review.csv`, `rejected.csv` |
| 5 | `step5_output.py` | `output/tam.csv`, `output/tam_unsure_review.csv`, `output/tam.xlsx` |
| 6 | `step6_owner_and_email.py` | `owners.csv`, `role_inboxes.csv`, `email_guesses.csv` |
| 7 | `step7_verify_emails.py` | `verified_contacts.csv` |

To test on a single town without touching your main data, set `TAM_DATA_FOLDER=data/one_town_test` and run the chain with `--towns "Town A"`.

## How the owner is chosen (step 6)

- Only current Companies House directors are considered. Corporate directors are skipped.
- If there is one current director, that is the owner.
- If there are several, the one whose full name also appears on the website is preferred. Otherwise, it is the director appointed earliest.
- If there is no current person, the owner is `no_current_person`. An owner or email is never invented.
- The company's email format (for example `first.last@`) is worked out from colleague emails found on the site.

## How emails are verified (step 7)

For each owner, the candidates are the email found on the website, then the guessed formats.

1. MillionVerifier checks candidates one at a time and stops at the first valid one.
2. If the domain is catch-all, only the single most likely address goes to BounceBan.
3. If BounceBan cannot confirm it, the company's role inbox (info@ and similar) is used.

Each owner ends up with a status of `valid`, `catch_all_confirmed`, `role_inbox` or `none`, plus the source of the email.

## Rules the code follows

- Respects robots.txt when fetching websites. No job boards.
- Owner and email data comes only from Companies House and the company's own website.
- `data/` and `output/` hold business data and are never committed (see `.gitignore`).

## Shared code

- `common.py`: paths, loading `config.json`, key checking, CSV helpers, the `--confirm` gate.
- `locations.py`: towns, city grids and the district-to-region map, read from `config.json`.
- `companies_house.py`: Companies House search, profile, directors and filed turnover, with retries on timeouts.
- `websites.py`: respectful page fetching and text extraction.

## Known limits

- Google Maps categories are imperfect: some businesses are listed under a neighbouring category and are missed by search.
- Turnover is only available when accounts were filed electronically and are not micro-entity or dormant.
- Cost figures in the scripts (OpenAI model price, MillionVerifier $39 per 10,000 credits) were checked on 2026-12-04 and may change.
