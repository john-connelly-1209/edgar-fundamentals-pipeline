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

# The point-in-time fact store. One row per (fact, filing that reported it).
FACT_VALUE = pa.decimal128(38, 6)  # every Tier 1 value fits exactly (max 16 int / 6 frac digits)
FACTS_RAW = pa.schema(
    [
        ("fact_id", pa.string()),  # sha256 of (cik, taxonomy, tag, unit, period, dims, accession)
        ("cik", pa.string()),
        ("taxonomy", pa.string()),  # us-gaap, dei, srt, ecd, ... (custom prefixes: see Stage 3)
        ("tag", pa.string()),
        ("unit", pa.string()),
        ("period_start", pa.date32()),  # null for instant facts
        ("period_end", pa.date32()),
        ("period_type", pa.string()),  # duration / instant
        ("dimensions", pa.string()),  # canonical JSON {axis: member}; null = no dimensions
        ("value", FACT_VALUE),
        ("accession", pa.string()),
        ("form", pa.string()),
        ("fy", pa.int32()),  # as tagged by the filer for the *filing*, not the fact's period
        ("fp", pa.string()),
        ("filed_date", pa.date32()),  # EDGAR filing date
        ("filed_at", pa.timestamp("us", tz="UTC")),  # EDGAR acceptance time: the PIT key
        ("filed_at_source", pa.string()),
        ("frame", pa.string()),  # SEC's calendar frame, e.g. CY2023Q4I (null if not framed)
        ("source", pa.string()),  # companyfacts (future: filing_xbrl for dimensional facts)
        ("ingested_at", pa.timestamp("us", tz="UTC")),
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
