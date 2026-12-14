"""The reliability check's matching of titles, dates and times against a page."""
import datetime as dt

from ukhe import sample

PAGE = ("Programme 2026-27. Wednesday 11th November: The Cerne Giant re-dated, Dr Mike Allen, 7.30pm at the village hall. "
        + "x " * 400 + "Wednesday 13 January 2027 Lost houses of Dorset")


def row(title, date, time=""):
    return {"Event_title": title, "Event_date": date, "Start_time": time}


def test_confirmed_with_time():
    r = sample.check_row(row("The Cerne Giant re-dated", "2026-11-11", "19:30"), PAGE)
    assert r["Verdict"] == "confirmed" and r["Time_found"] == "yes"


def test_title_and_date_apart():
    r = sample.check_row(row("The Cerne Giant re-dated", "2027-01-13"), PAGE)
    assert r["Verdict"] == "title and date both on page, apart"


def test_wrong_date():
    r = sample.check_row(row("Lost houses of Dorset", "2027-02-10"), PAGE)
    assert r["Verdict"] == "date not on page"


def test_junk_title():
    r = sample.check_row(row("Information to be added", "2026-11-11"), PAGE)
    assert r["Verdict"] == "title not on page"


def test_time_wrong():
    r = sample.check_row(row("The Cerne Giant re-dated", "2026-11-11", "14:30"), PAGE)
    assert r["Verdict"] == "confirmed, time not seen"


def test_date_formats():
    import re
    d = dt.date(2027, 3, 4)
    for text in ["4th March", "4 Mar 2027", "March 4th", "04/03/2027", "4.3.27", "2027-03-04", "DTSTART:20270304T193000"]:
        assert any(re.search(p, text, re.I) for p in sample.date_patterns(d)), text


def test_summary():
    out = [{"Verdict": "confirmed", "Source_type": "page"}, {"Verdict": "date not on page", "Source_type": "page"},
           {"Verdict": "page could not be fetched", "Source_type": "page"}]
    s = sample.summary(out, "2026-12-15", 1000)
    assert "1 of 2 pages fetched (50%)" in s
