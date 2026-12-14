"""The public files: CSV, JSON and calendar, all events and one set per county."""
import csv
import datetime as dt
import json

from ukhe import engine as E, outputs as O


def write_region(tmp_path, rows):
    d = tmp_path / "data" / "south"
    d.mkdir(parents=True)
    E.write_csv(str(d / "events.csv"), rows, E.CSV_COLUMNS)
    return tmp_path / "data"


ROWS = [
    {"id": "1", "Event_ID": "ev-aaaaaaaaaaaa", "Organisation": "Cerne Society", "Event_date": "2026-11-11",
     "Start_time": "19:30", "Event_title": "The Cerne Giant; re-dated, again", "Speaker": "Dr Mike Allen",
     "County": "Dorset", "Postcode": "DT2 7GY", "Latitude": "50.81", "Longitude": "-2.48",
     "Online_or_InPerson": "In Person", "Still_to_confirm": "New – check (scraped 2026-10-01; reliability high)",
     "Source_type": "calendar", "Source_URL": "https://example.org/feed.ics", "Region": "south",
     "First_seen": "2026-10-01", "Last_seen": "2026-10-08", "Description": "x" * 500},
    {"id": "2", "Event_ID": "ev-bbbbbbbbbbbb", "Organisation": "Exeter Group", "Event_date": "2026-12-01",
     "Event_title": "Online talk", "County": "Devon", "Online_or_InPerson": "Online", "Still_to_confirm": ""},
    {"id": "3", "Event_ID": "ev-cccccccccccc", "Organisation": "Old Society", "Event_date": "2026-01-01",
     "Event_title": "Past talk", "County": "Dorset"},
    {"id": "4", "Event_ID": "ev-dddddddddddd", "Organisation": "Junk", "Event_date": "2026-12-01",
     "Event_title": "Rejected thing", "County": "Dorset", "Still_to_confirm": "Rejected"},
]


def test_build(tmp_path):
    data = write_region(tmp_path, ROWS)
    out = tmp_path / "public"
    idx = O.build(str(data), str(out), today=dt.date(2026, 10, 1))
    assert idx["total"] == 2                                       # past and rejected rows left out
    rows = list(csv.DictReader(open(out / "events.csv", encoding="utf-8")))
    assert [r["id"] for r in rows] == ["ev-aaaaaaaaaaaa", "ev-bbbbbbbbbbbb"]   # public id is the stable Event_ID
    first = rows[0]
    assert first["source_type"] == "calendar" and first["source_url"].endswith("feed.ics")
    assert first["region"] == "south" and first["county"] == "Dorset"
    assert first["confidence"] == "high" and first["checked"] == "false"
    assert len(first["description"]) <= O.DESCRIPTION_LIMIT
    assert rows[1]["attendance"] == "online" and rows[1]["checked"] == "true"
    assert rows[1]["source_type"] == "carried-over"
    assert (out / "counties" / "dorset.csv").exists() and (out / "counties" / "devon.ics").exists()
    j = json.load(open(out / "events.json", encoding="utf-8"))
    assert j["count"] == 2 and j["events"][0]["latitude"] == 50.81 and j["events"][0]["checked"] is False


def test_calendar_file_is_valid(tmp_path):
    data = write_region(tmp_path, ROWS)
    out = tmp_path / "public"
    O.build(str(data), str(out), today=dt.date(2026, 10, 1))
    raw = open(out / "events.ics", "rb").read().decode("utf-8")
    assert raw.startswith("BEGIN:VCALENDAR\r\n") and raw.endswith("END:VCALENDAR\r\n")
    lines = raw.split("\r\n")
    assert all(len(l.encode("utf-8")) <= 75 for l in lines)          # folded as the standard requires
    assert "UID:ev-aaaaaaaaaaaa@uk-history-events" in lines
    assert "DTSTART;TZID=Europe/London:20261111T193000" in lines
    unfolded = raw.replace("\r\n ", "")
    assert r"SUMMARY:The Cerne Giant\; re-dated\, again (Dr Mike Allen)" in unfolded
    assert "DTSTART;VALUE=DATE:20261201" in unfolded                  # no time: an all-day entry
    # and the scraper's own calendar reader can read the file back
    src = E.Source(Organisation="x")
    back = E.parse_ical(raw, src, "file")
    assert [e.title for e in back][0].startswith("The Cerne Giant; re-dated, again")
