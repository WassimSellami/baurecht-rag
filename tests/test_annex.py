import pytest

from ingest.load_all import load_passau_statute, parking_annex
from store.passages import build_passages


@pytest.mark.parametrize("width", [25, 30])
def test_wrapped_annex_cells_and_distinct_citations(width):
    def line(number, use, cars, bikes):
        return f"{number:<10}{use:<{width}}{cars:<25}{bikes}"

    table = "\n".join(
        [
            line("Nr.", "Nutzung", "Kfz", "Fahrrad"),
            line("1.1", "Beispiel", "2 je Einheit", "1 je Einheit"),
            line("", "bis 20 m²", "mindestens 3", ""),
            line("1.10", "Test", "0,5 je Einheit", "-"),
        ]
    )
    text = parking_annex([table])
    rows = build_passages("v", "law", "Anlage 1", text)
    assert [r["citation"] for r in rows] == ["Anlage 1 Nr. 1.1", "Anlage 1 Nr. 1.10"]
    assert "bis 20 m² | Kfz: 2 je Einheit mindestens 3 | Fahrrad: 1 je Einheit" in rows[0]["text"]
    assert rows[0]["chunk_id"] != rows[1]["chunk_id"]
    with pytest.raises(ValueError):
        parking_annex([table, table])


def test_reject_flat_table():
    with pytest.raises(ValueError):
        parking_annex(["Nr. Nutzung Kfz Fahrrad\n1 Beispiel 1 2"])


def test_local_parking_pdf():
    records, _ = load_passau_statute("passau_stpls_articles_metadata.json", "by-passau/stpls")
    if not records:
        pytest.skip("Optional municipal PDF not present")
    closing, annex = records[-2:]
    assert closing.article_number == "9"
    assert "Oberbürgermeister" not in closing.text and "Richtzahlenliste" not in closing.text
    rows = build_passages(annex.version_id, annex.law_id, annex.article_number, annex.text)
    assert len(rows) == len({row["citation"] for row in rows}) == 53
    assert sum(row["text"].count("|") == 2 for row in rows) == 40
    assert rows[5]["citation"] == "Anlage 1 Nr. 1.5"
    assert not annex.effective_date_verified
