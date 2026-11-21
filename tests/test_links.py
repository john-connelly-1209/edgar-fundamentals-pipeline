from datetime import date

import pytest

from fundamentals.universe.links import COLUMNS, CikLink, entity_ciks, load_links


def link(a, b):
    return CikLink(a, b, date(2026, 7, 1), "reorg", "x", "u")


def test_entity_follows_chain_from_any_member():
    links = [link("0000000002", "0000000003"), link("0000000001", "0000000002")]
    want = ["0000000001", "0000000002", "0000000003"]
    for c in want:
        assert entity_ciks(c, links) == want


def test_unlinked_cik_is_its_own_entity():
    assert entity_ciks("42", []) == ["0000000042"]


def test_load_links(tmp_path):
    p = tmp_path / "links.csv"
    p.write_text(",".join(COLUMNS) + "\n34088,2115436,2026-07-01,reorg,acc,url\n")
    (x,) = load_links(p)
    assert (x.predecessor_cik, x.successor_cik) == ("0000034088", "0002115436")
    assert x.effective_date == date(2026, 7, 1)
    assert load_links(tmp_path / "missing.csv") == []


def test_load_links_rejects_bad_columns(tmp_path):
    p = tmp_path / "links.csv"
    p.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError):
        load_links(p)


def test_repo_links_file_parses():
    links = load_links()
    assert all(x.predecessor_cik != x.successor_cik for x in links)
