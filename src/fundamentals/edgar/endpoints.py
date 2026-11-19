"""URL builders for the SEC endpoints this project uses."""

from __future__ import annotations

from datetime import date

DATA_SEC = "https://data.sec.gov"
ARCHIVES = "https://www.sec.gov/Archives/edgar"
COMPANY_TICKERS_EXCHANGE = "https://www.sec.gov/files/company_tickers_exchange.json"

BULK_ARCHIVES = {
    "companyfacts": f"{ARCHIVES}/daily-index/bulkdata/companyfacts.zip",
    "submissions": f"{ARCHIVES}/daily-index/bulkdata/submissions.zip",
}


def normalize_cik(cik: int | str) -> str:
    """10-digit zero-padded CIK, as used in data.sec.gov paths."""
    digits = str(cik).strip().upper().removeprefix("CIK")
    if not digits.isdigit() or len(digits) > 10:
        raise ValueError(f"not a valid CIK: {cik!r}")
    return digits.zfill(10)


def submissions_url(cik: int | str) -> str:
    return f"{DATA_SEC}/submissions/CIK{normalize_cik(cik)}.json"


def submissions_page_url(name: str) -> str:
    """Older-filings page listed in a submissions file's `filings.files` (e.g. CIK...-001.json)."""
    if not (name.startswith("CIK") and name.endswith(".json")) or "/" in name:
        raise ValueError(f"not a submissions page name: {name!r}")
    return f"{DATA_SEC}/submissions/{name}"


def filing_file_url(cik: int | str, accession: str, filename: str) -> str:
    """A file inside a filing's folder, e.g. the rendered XBRL cover page R1.htm."""
    return f"{ARCHIVES}/data/{int(normalize_cik(cik))}/{accession.replace('-', '')}/{filename}"


def companyfacts_url(cik: int | str) -> str:
    return f"{DATA_SEC}/api/xbrl/companyfacts/CIK{normalize_cik(cik)}.json"


def bulk_url(name: str) -> str:
    try:
        return BULK_ARCHIVES[name]
    except KeyError:
        raise ValueError(
            f"unknown bulk archive {name!r}; expected one of {sorted(BULK_ARCHIVES)}"
        ) from None


def _quarter(d: date) -> int:
    return (d.month - 1) // 3 + 1


def daily_form_index_url(day: date) -> str:
    """Daily form-type index. Only exists for business days SEC was open (404 otherwise)."""
    return f"{ARCHIVES}/daily-index/{day.year}/QTR{_quarter(day)}/form.{day:%Y%m%d}.idx"


def quarterly_form_index_url(year: int, quarter: int) -> str:
    if quarter not in (1, 2, 3, 4):
        raise ValueError(f"quarter must be 1-4; got {quarter}")
    return f"{ARCHIVES}/full-index/{year}/QTR{quarter}/form.idx"
