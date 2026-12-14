"""The extractors, best source first: calendar feeds, schema.org data, <time> tags, then plain text."""
import datetime as dt

import pytest

from ukhe import engine as E
from conftest import fixture_text, soup


def test_calendar_feed(src):
    evs = E.parse_ical(fixture_text("feed.ics"), src, "https://example.org/feed.ics")
    assert [e.title for e in evs] == ["The Stover Canal, Creation and Decline", "Members' Day"]
    talk, day = evs
    assert talk.date == dt.date(2026, 11, 19) and talk.start_time == "19:30"
    assert talk.speaker == "Dr Peter Brown"
    assert talk.postcode == "TQ12 3BW"
    assert talk.url == "https://example.org/stover"
    assert day.start_time == "" and day.end_date is None      # one all-day event, not two days
    assert {e.method for e in evs} == {"ical"}


def test_calendar_uid_kept(src):
    (e,) = E.parse_ical(fixture_text("feed_uid.ics"), src, "https://example.org/feed.ics")
    assert e.uid == "abc123@example.org"
    assert e.postcode == "DT1 1HF"


def test_schema_org(src):
    evs = E.extract_jsonld(soup("jsonld.html"), src, "https://example.org/events/")
    assert len(evs) == 2
    talk, exhib = evs
    assert talk.title == "Teas and Talks: The Black Death in Weymouth"
    assert talk.start_time == "14:30" and talk.speaker == "Jane Smith"
    assert talk.postcode == "DT4 8TR" and "Weymouth Museum" in talk.venue
    assert talk.description.startswith("A talk by Jane Smith")   # HTML stripped
    assert exhib.event_type == "Exhibition"
    assert exhib.end_date == dt.date(2027, 3, 28)
    assert exhib.postcode == "DT1 1RN"


def test_events_calendar_feed_link_found():
    # The Events Calendar (WordPress) offers a site-wide feed when the page is an events listing
    assert E.find_ical_links(soup("jsonld.html"), "https://example.org/events/") == ["https://example.org/events/?ical=1"]
    # ...but not on a page that isn't one
    assert E.find_ical_links(soup("jsonld.html"), "https://example.org/about/") == []


def test_time_tags(src):
    evs = E.extract_time_tags(soup("timetags.html"), src, "https://example.org/events/")
    titles = [e.title for e in evs]
    assert titles == ["Roman Dorset: new finds", "Christmas social"]   # the newsletter post is left out
    roman = evs[0]
    assert roman.date == dt.date(2026, 12, 3) and roman.start_time == "19:30"
    assert roman.speaker == "Dr Miles Russell" and roman.postcode == "DT2 8RY"
    assert roman.url == "https://example.org/events/roman-dorset"


def text_events(src):
    return E.extract_text_events(E.visible_text(soup("text.html")), src, "https://example.org/programme/")


def test_plain_text_programme(src, today):
    evs = {e.title: e for e in text_events(src)}
    assert {"The Cerne Giant re-dated", "Christmas social", "Lost houses of Dorset",
            "Smugglers of the Purbeck coast"} <= set(evs)
    assert evs["The Cerne Giant re-dated"].date == dt.date(2026, 11, 11)
    assert evs["The Cerne Giant re-dated"].speaker == "Dr Mike Allen"
    assert evs["Lost houses of Dorset"].date == dt.date(2027, 1, 13)       # the year rolls over in January
    smug = evs["Smugglers of the Purbeck coast"]
    assert smug.date == dt.date(2026, 11, 26) and smug.start_time == "14:30" and smug.speaker == "Mary Jones"
    assert smug.mode == "In person and streamed"                           # "Via Zoom as well"


def test_plain_text_skips_past_events(src, today):
    today(dt.date(2026, 12, 14))
    assert [e.title for e in text_events(src)] == ["Lost houses of Dorset"]


def test_plain_text_ignores_post_dates(src, today):
    assert all(e.date != dt.date(2027, 1, 5) for e in text_events(src))    # "Posted on 5 January 2027"


@pytest.mark.xfail(reason="known gap: the programme's general meeting time isn't carried to its table rows", strict=False)
def test_plain_text_general_time(src, today):
    evs = {e.title: e for e in text_events(src)}
    assert evs["The Cerne Giant re-dated"].start_time == "19:30"


@pytest.mark.xfail(reason="known gap: the programme's venue postcode isn't carried to its table rows", strict=False)
def test_plain_text_general_postcode(src, today):
    evs = {e.title: e for e in text_events(src)}
    assert evs["The Cerne Giant re-dated"].postcode == "DT2 7GY"


def test_calendar_unescaping():
    assert E.ical_unescape(r"Tea\, cake\; talk\nAll welcome \\ more") == "Tea, cake; talk\nAll welcome \\ more"
