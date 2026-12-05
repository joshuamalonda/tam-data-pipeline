"""Step 5: build the final Google Sheets-ready list and print a summary."""

from collections import Counter

from openpyxl import Workbook

from common import CONFIG, DATA_FOLDER, OUTPUT_FOLDER, read_csv, write_csv

FINAL_CSV = OUTPUT_FOLDER / "tam.csv"
UNSURE_CSV = OUTPUT_FOLDER / "tam_unsure_review.csv"
WORKBOOK_FILE = OUTPUT_FOLDER / "tam.xlsx"
SHEET_TAB_NAME = CONFIG["output"]["sheet_tab_name"]
FINAL_COLUMNS = ["company", "region", "town", "postcode", "phone", "website", "company number",
                 "accounts type", "turnover (if filed)", "directors", "commercial summary", "sectors",
                 "match confidence", "notes"]

# Lower numbers sort first: larger companies' accounts at the top.
ACCOUNTS_SORT_ORDER = {
    "full": 0, "group": 0, "medium": 0,
    "small": 1, "total-exemption-full": 1, "total-exemption-small": 1, "abridged": 1,
    "unaudited-abridged": 1, "audit-exemption-subsidiary": 1, "filing-exemption-subsidiary": 1,
    "micro-entity": 2,
}
UNKNOWN_ACCOUNTS_RANK = 3


def final_row(company):
    """Map a pipeline row onto the final column names."""
    return {
        "company": company["company_name"] or company["name"],
        "region": company["region"],
        "town": company["town"],
        "postcode": company["postcode"],
        "phone": company["phone"],
        "website": company["website"],
        "company number": company["company_number"],
        "accounts type": company["accounts_type"],
        "turnover (if filed)": company["turnover"],
        "directors": company["directors"],
        "commercial summary": company.get("commercial_summary", ""),
        "sectors": company.get("sectors", ""),
        "match confidence": company["match_confidence"],
        "notes": company.get("notes", ""),
    }


def sort_by_accounts_size(rows):
    """Full/medium accounts first, then small, then micro, then anything else; A-Z within each."""
    return sorted(rows, key=lambda row: (ACCOUNTS_SORT_ORDER.get(row["accounts type"], UNKNOWN_ACCOUNTS_RANK),
                                         row["company"].lower()))


def save_workbook(qualified_rows, unsure_rows):
    """Save both lists as tabs in one .xlsx file, which Google Sheets imports with tabs intact."""
    workbook = Workbook()
    for sheet, rows in [(workbook.active, qualified_rows), (workbook.create_sheet(), unsure_rows)]:
        sheet.append(FINAL_COLUMNS)
        for row in rows:
            sheet.append([row[column] for column in FINAL_COLUMNS])
    workbook.worksheets[0].title = SHEET_TAB_NAME
    workbook.worksheets[1].title = "Unsure - review"
    workbook.save(WORKBOOK_FILE)


def print_count_table(title, counts):
    """Print a small 'label: count' table, largest first."""
    print(title)
    for label, count in counts.most_common():
        print(f"  {label or '(blank)':<28}{count}")


def main():
    qualified_rows = sort_by_accounts_size([final_row(row) for row in read_csv(DATA_FOLDER / "qualified.csv")])
    unsure_rows = sort_by_accounts_size([final_row(row) for row in read_csv(DATA_FOLDER / "unsure_review.csv")])
    write_csv(FINAL_CSV, qualified_rows, FINAL_COLUMNS)
    write_csv(UNSURE_CSV, unsure_rows, FINAL_COLUMNS)
    save_workbook(qualified_rows, unsure_rows)

    print(f"Raw listings:             {len(read_csv(DATA_FOLDER / 'raw_maps.csv'))}")
    print(f"After dedupe:             {len(read_csv(DATA_FOLDER / 'deduped.csv'))}")
    print(f"Active limited companies: {len(read_csv(DATA_FOLDER / 'companies_house.csv'))}")
    print(f"{SHEET_TAB_NAME + ':':<26}{len(qualified_rows)}  (+{len(unsure_rows)} unsure to review)")
    print_count_table("By region:", Counter(row["region"] for row in qualified_rows))
    print_count_table("By accounts type:", Counter(row["accounts type"] for row in qualified_rows))
    print(f"Saved {FINAL_CSV}, {UNSURE_CSV} and {WORKBOOK_FILE}")


if __name__ == "__main__":
    main()
