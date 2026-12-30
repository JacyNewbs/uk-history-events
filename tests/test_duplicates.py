"""Duplicates found in the 30 December 2026 trial: blurb lines read as second events, bullets, shorter titles."""
import datetime as dt

from ukhe import engine as E

D = dt.date(2027, 2, 16)
URL = "https://example.org/events"


def ev(src, title, method="text", **kw):
    return E.Event(org=src, date=kw.pop("date", D), title=title, url=URL, method=method, **kw)


def test_blurb_line_becomes_the_description(src):
    out = E.dedupe([ev(src, "Visit to the London Mithraeum"),
                    ev(src, "A visit to the ruins of the Roman Temple of Mithras in the heart of the City of London")])
    assert len(out) == 1
    assert out[0].title == "Visit to the London Mithraeum"
    assert out[0].description.startswith("A visit to the ruins")


def test_two_real_talks_on_one_day_both_stay(src):
    out = E.dedupe([ev(src, "A History of Woking", start_time="14:00"),
                    ev(src, "Surrey in the Great War", start_time="19:30")])
    assert len(out) == 2


def test_title_starting_a_capital_is_not_a_blurb(src):
    out = E.dedupe([ev(src, "Film Night at the RCA"), ev(src, "A History of Battersea Park and its Festival Gardens")])
    assert len(out) == 2


def test_calendar_events_are_never_merged_as_blurbs(src):
    out = E.dedupe([ev(src, "Visit to the London Mithraeum", method="ical", uid="1"),
                    ev(src, "A visit to the ruins of the Roman Temple of Mithras in London", method="ical", uid="2")])
    assert len(out) == 2


def test_bullet_is_taken_off_a_title(src):
    assert E.polish(ev(src, "• History Talk: Bayeux Tapestry")).title.startswith("History Talk")


def test_shorter_old_title_matches_the_fuller_new_one(src):
    old = {"Organisation": src.Organisation, "Event_date": D.isoformat(), "Event_title": "Members Event", "Start_time": ""}
    assert E.match_existing(ev(src, "Members Event - Twelfth Night Social"), [old]) is old
