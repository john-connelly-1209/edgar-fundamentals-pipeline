"""Arrow schemas for the tables in README Section 4."""

import pyarrow as pa

COMPANIES = pa.schema(
    [
        ("cik", pa.string()),  # 10-digit zero-padded
        ("ticker", pa.string()),  # current, or last observed on a cover page
        ("name", pa.string()),
        ("sic", pa.string()),
        ("fiscal_year_end", pa.string()),  # MMDD
        ("status", pa.string()),  # active / delisted / acquired / bankrupt
        ("status_evidence", pa.string()),  # the filings the status rule relied on
        ("first_seen", pa.date32()),  # first EDGAR filing date
        ("last_seen", pa.date32()),  # latest EDGAR filing date
    ]
)

# One row per contiguous run of a (ticker, cik) pairing.
# valid_from / valid_to are *observed* bounds: the first and last filings (or the
# SEC ticker-file snapshot) showing the pairing. valid_to null = still current.
TICKER_HISTORY = pa.schema(
    [
        ("ticker", pa.string()),
        ("cik", pa.string()),
        ("valid_from", pa.date32()),
        ("valid_to", pa.date32()),
        ("source", pa.string()),  # xbrl_cover / sec_ticker_file / xbrl_cover+sec_ticker_file
        ("security_title", pa.string()),
        ("exchange", pa.string()),
        ("first_accession", pa.string()),
        ("last_accession", pa.string()),
        ("observations", pa.int32()),  # filings (or snapshots) supporting this row
    ]
)

INDEX_MEMBERSHIP = pa.schema(
    [
        ("cik", pa.string()),
        ("index_name", pa.string()),
        ("start_date", pa.date32()),
        ("end_date", pa.date32()),
        ("source", pa.string()),
    ]
)
