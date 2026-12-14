"""Stable IDs, 'where it came from', and better sources overriding worse ones."""
import datetime as dt

from ukhe import engine as E
from conftest import fixture_text


def ev(src, title="The Cerne Giant", method="text", date=dt.date(2026, 11, 11), **kw):
    return E.Event(org=src, date=date, title=title, method=method, confidence=2, **kw)


def test_event_id_is_stable_and_ignores_small_differences():
    a = E.make_event_id("south", "Test Society", "2026-11-11", "Talk: The Cerne Giant")
    b = E.make_event_id("south", "  test society ", "2026-11-11", "“The Cerne Giant”")
    assert a == b and a.startswith("ev-") and len(a) == 15
    assert a != E.make_event_id("south", "Test Society", "2026-11-12", "The Cerne Giant")


def test_event_id_from_feed_uid_survives_a_move():
    a = E.make_event_id("south", "Test Society", "2026-11-11", "Old title", uid="abc@x")
    b = E.make_event_id("south", "Test Society", "2027-01-20", "New title", uid="abc@x")
    assert a == b


def test_source_types():
    assert E.source_type("ical") == "calendar"
    assert E.source_type("jsonld") == "structured"
    assert E.source_type("ai-pdf") == "ai"
    assert E.source_type("time-tag") == E.source_type("text") == "page"
    assert E.source_rank("calendar") > E.source_rank("structured") > E.source_rank("ai") > E.source_rank("page")
    assert E.source_rank("confirmed") > E.source_rank("submitted") > E.source_rank("calendar")


def test_new_row_records_where_it_came_from(src, today, geo, monkeypatch):
    monkeypatch.setattr(E, "REGION_NAME", "south")
    (e,) = E.parse_ical(fixture_text("feed_uid.ics"), src, "https://example.org/feed.ics")
    rows, new, _, _ = E.merge([e], [], geo)
    (r,) = new
    assert r["Source_type"] == "calendar" and r["Source_method"] == "ical"
    assert r["Source_URL"] == "https://example.org/feed.ics" and r["Source_UID"] == "abc123@example.org"
    assert r["Region"] == "south" and r["County"] == "Dorset"
    assert r["First_seen"] == r["Last_seen"] == "2026-10-01"
    assert r["Event_ID"] == E.make_event_id("south", "Test Society", "2027-03-18", "", "abc123@example.org")
    assert r["Shown_on_map"] == "Yes"


def test_better_source_replaces_unchecked_row_but_keeps_id(src, today, geo):
    rows, new, _, _ = E.merge([ev(src, "Cerne Giant talk")], [], geo)
    old_id, old_eid = new[0]["id"], new[0]["Event_ID"]
    today(dt.date(2026, 10, 8))
    better = ev(src, "The Cerne Giant re-dated", method="ical", start_time="19:30", speaker="Dr Mike Allen")
    rows, new, updated, _ = E.merge([better], rows, geo)
    assert not new and len(updated) == 1
    (r,) = rows
    assert r["Event_title"] == "The Cerne Giant re-dated" and r["Source_type"] == "calendar"
    assert r["id"] == old_id and r["Event_ID"] == old_eid
    assert r["First_seen"] == "2026-10-01" and r["Last_seen"] == "2026-10-08"


def test_worse_source_does_not_replace_better(src, today, geo):
    rows, _, _, _ = E.merge([ev(src, "The Cerne Giant re-dated", method="ical", start_time="19:30")], [], geo)
    worse = ev(src, "Cerne Giant re-dated junk title", method="ai", start_time="19:30")
    rows, new, _, _ = E.merge([worse], rows, geo)
    assert not new
    assert rows[0]["Event_title"] == "The Cerne Giant re-dated" and rows[0]["Source_type"] == "calendar"


def test_checked_rows_are_never_replaced(src, today, geo):
    rows, _, _, _ = E.merge([ev(src, "Cerne Giant")], [], geo)
    rows[0]["Still_to_confirm"] = ""                     # a person has checked it
    rows[0]["Event_title"] = "The Cerne Giant (checked)"
    rows, _, _, _ = E.merge([ev(src, "Cerne Giant", method="ical", speaker="Dr Mike Allen")], rows, geo)
    assert rows[0]["Event_title"] == "The Cerne Giant (checked)"
    assert rows[0]["Speaker"] == "Dr Mike Allen"         # empty cells are still filled in


def test_uid_match_follows_a_moved_event(src, today, geo):
    first = ev(src, "Turnpike roads", method="ical", uid="abc@x")
    rows, _, _, _ = E.merge([first], [], geo)
    eid = rows[0]["Event_ID"]
    moved = ev(src, "Turnpike roads of Dorset", method="ical", uid="abc@x", date=dt.date(2026, 12, 2))
    rows, new, _, _ = E.merge([moved], rows, geo)
    assert not new and len(rows) == 1
    assert rows[0]["Event_date"] == "2026-12-02" and rows[0]["Event_ID"] == eid


def test_carried_over_rows_get_ids(today):
    rows = [{"id": "3344", "Organisation": "Steam Museum", "Event_date": "2026-11-01", "Event_title": "Last Blast"},
            {"id": "3345", "Organisation": "Steam Museum", "Event_date": "2026-11-01", "Event_title": "Last Blast"}]
    assert E.ensure_provenance(rows, "south") == 2
    assert rows[0]["Source_type"] == "carried-over" and rows[0]["Region"] == "south"
    assert rows[1]["Event_ID"] == rows[0]["Event_ID"] + "-2"          # IDs stay unique
    assert E.ensure_provenance(rows, "south") == 0                      # and are kept on the next load


def test_rules_reading_does_not_remove_better_rows(src, today, geo):
    rows, _, _, _ = E.merge([ev(src, "Turnpike roads", method="ical", date=dt.date(2026, 11, 20))], [], geo)
    rows, _, _, _ = E.merge([ev(src, "Cerne Giant", method="text")], rows, geo)   # the feed row isn't found this time
    assert len(rows) == 2 and E.MERGE_STATS["stale"] == 0
    rows, _, _, _ = E.merge([ev(src, "Cerne Giant", method="ical")], rows, geo)   # a feed reading can remove it
    assert E.MERGE_STATS["stale"] == 1


def test_carried_over_rows_kept_by_rules_reading(src, today, geo):
    old = [{"id": "1", "Organisation": "Test Society", "Event_date": "2026-11-20", "Event_title": "Old AI-read talk",
            "Still_to_confirm": "New – check (scraped 2026-12-06)", "County": "Dorset"}]
    E.ensure_provenance(old, "south")
    rows, _, _, _ = E.merge([ev(src, "Cerne Giant", method="text")], old, geo)
    assert any(r["Event_title"] == "Old AI-read talk" for r in rows)
