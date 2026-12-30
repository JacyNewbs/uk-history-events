"""Readers added after the 30 December 2026 trial: Next.js page data and repeated event cards."""
import datetime as dt

import pytest

from ukhe import engine as E

from conftest import soup


@pytest.fixture
def museum(src):
    src.Kind = "museum"
    return src


def test_next_data_events(src):
    evs = E.extract_next_data(soup("next_data.html"), src, "https://www.nationaltrust.org.uk/visit/dorset/kingston-lacy/events")
    assert [e.title for e in evs] == ["A Starlit Christmas Ball", "Early Morning Snowdrop Walks", "Introduction to Wood Engraving"]
    ball, walks, _ = evs
    assert ball.date == dt.date(2026, 12, 30) and ball.end_date == dt.date(2027, 1, 3) and ball.start_time == "10:30"
    assert walks.start_time == ""                       # 01:00 is a placeholder
    assert ball.url.endswith("/kingston-lacy/events/a1") and ball.method == "jsonld"


def test_page_without_next_data(src):
    assert E.extract_next_data(soup("cards_nam.html"), src, "https://example.org") == []


def test_cards_foundling(museum, today):
    today(dt.date(2026, 12, 30))
    evs = E.extract_cards(soup("cards_foundling.html"), museum, "https://example.org/whats-on/")
    by = {e.title: e for e in evs}
    assert len(evs) == 4
    assert by["Where We Grow: nature, nurture & childhood"].end_date == dt.date(2027, 4, 18)
    assert by["Sunday Drop-In Tours"].date == dt.date(2027, 1, 10)
    assert by["Sunday Drop-In Tours"].url == "https://example.org/event/sunday-tours/"
    kept = {e.title for e in evs if E.keep_event(e)}
    assert "Meet the Experts: Learning in the gardens of the Foundling Hospital" in kept    # category "Talks"
    assert "Young Artists’ Platform: Clara Gatti Comini" not in kept                         # a concert


def test_cards_nam(museum, today):
    today(dt.date(2026, 12, 30))
    evs = E.extract_cards(soup("cards_nam.html"), museum, "https://www.nam.ac.uk/whats-on")
    assert [e.date for e in evs] == [dt.date(2027, 1, 2), dt.date(2027, 1, 8), dt.date(2027, 1, 15)]
    assert evs[0].end_date == dt.date(2027, 1, 3)
    assert evs[1].url == "https://www.nam.ac.uk/whats-on/medals-and-memory"
    assert all(E.keep_event(e) for e in evs)


def test_fewer_than_three_cards_are_not_a_list(src):
    html = "<html><body><div class='card'><h3>Annual report</h3><span>12 March 2027</span></div></body></html>"
    from bs4 import BeautifulSoup
    assert E.extract_cards(BeautifulSoup(html, "lxml"), src, "https://example.org") == []
