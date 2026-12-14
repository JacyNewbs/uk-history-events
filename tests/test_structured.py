"""Structured data first: Google Calendar embeds, The Events Calendar's JSON feed, and feeds overriding page reading."""
import datetime as dt

from bs4 import BeautifulSoup

from ukhe import engine as E, survey
from conftest import fixture_text, soup


def test_google_calendar_embed_gives_public_feed():
    assert E.find_ical_links(soup("google_embed.html"), "https://example.org/whats-on/") == [
        "https://calendar.google.com/calendar/ical/abcsociety%40gmail.com/public/basic.ics"]


def test_google_calendar_cid_link():
    import base64
    cid = base64.b64encode(b"history@group.calendar.google.com").decode().rstrip("=")
    s = BeautifulSoup(f'<a href="https://calendar.google.com/calendar/u/0?cid={cid}">Add to Google</a>', "lxml")
    assert E.google_calendar_feeds(s) == [
        "https://calendar.google.com/calendar/ical/history%40group.calendar.google.com/public/basic.ics"]


def test_events_calendar_json(src):
    evs = E.parse_tribe_json(fixture_text("tribe.json"), src, "https://example.org/wp-json/tribe/events/v1/events")
    talk, day = evs
    assert talk.title == "The Turnpike Roads of Dorset – a talk" and talk.start_time == "19:30"
    assert talk.postcode == "DT1 1HF" and "Corn Exchange" in talk.venue and talk.speaker == "Dr Ann Smith"
    assert talk.uid == "tribe-412" and E.source_type(talk.method) == "calendar"
    assert day.start_time == "" and day.end_date is None


def test_events_calendar_json_only_on_listing_pages():
    page = soup("jsonld.html")                        # has a tribe-events block
    assert E.tribe_rest_url(page, "https://example.org/events/").startswith(
        "https://example.org/wp-json/tribe/events/v1/events?")
    assert E.tribe_rest_url(page, "https://example.org/about/") is None


class FakeFetcher:
    """Serves fixture pages by address, so scrape_source can be tested without going online."""
    use_browser = False

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url, binary=False):
        self.asked.append(url)
        return self.pages.get(url)


def test_calendar_feed_overrides_page_reading(src, today, monkeypatch):
    monkeypatch.setattr(E, "AI", None)
    feed = "https://calendar.google.com/calendar/ical/abcsociety%40gmail.com/public/basic.ics"
    page = fixture_text("google_embed.html") + fixture_text("text.html")   # a feed plus a hand-written programme
    f = FakeFetcher({"https://example.org/whats-on/": page, feed: fixture_text("feed_uid.ics"),
                     "https://example.org/programme/": fixture_text("text.html")})
    src.Events_URL = "https://example.org/whats-on/ | https://example.org/programme/"
    evs, notes = E.scrape_source(src, f)
    assert [e.title for e in evs] == ["Turnpike roads of Dorset"]      # only the feed's events
    assert "https://example.org/programme/" not in f.asked            # the other page wasn't needed
    assert any("calendar feed found" in n for n in notes)


def test_survey_counts(src, today):
    feed = "https://calendar.google.com/calendar/ical/abcsociety%40gmail.com/public/basic.ics"
    src.Events_URL = "https://example.org/whats-on/"
    f = FakeFetcher({"https://example.org/whats-on/": fixture_text("google_embed.html"), feed: fixture_text("feed_uid.ics")})
    r = survey.survey_source(src, f)
    assert r["Best"] == "google calendar" and r["Feed_events"] == 1
    out = survey.summary([r, {"Best": "none", "Notes": "could not read x"}])
    assert "offer a calendar feed:   1" in out


class EmptyAI:
    """A model that says the page lists events, then returns none."""
    strong_model = None

    def read(self, *a, **k):
        return [], "The page lists events for 2026 and 2027."


def test_empty_ai_answer_falls_back_to_rules(src, today, monkeypatch):
    monkeypatch.setattr(E, "AI", EmptyAI())
    text = E.visible_text(soup("text.html"))
    notes = []
    assert E.read_with_ai(text, None, src, "https://example.org/programme/", notes) is None
    assert any("rules' reading was used" in n for n in notes)


SGCAPTCHA = ('<html><head><link rel="icon" href="data:;"><meta http-equiv="refresh" '
             'content="0;/.well-known/sgcaptcha/?r=%2Fevents%2F&y=ipr:1.2.3.4:1797240303.624"></meta></head></html>')


def test_bot_check_is_recognised():
    assert E.is_bot_check(SGCAPTCHA, 202) and E.is_bot_check(SGCAPTCHA, 200)
    assert E.is_bot_check("<html><body>tiny</body></html>", 202)
    assert not E.is_bot_check(fixture_text("jsonld.html"), 200)


def test_bot_checked_page_is_reported_not_read(src, today, monkeypatch):
    monkeypatch.setattr(E, "AI", None)
    f = FakeFetcher({})
    f.bot_checked = {"https://example.org/events/"}
    src.Events_URL = "https://example.org/events/"
    evs, notes = E.scrape_source(src, f)
    assert evs == [] and any("bot protection" in n for n in notes)
    assert src.how.startswith("Blocked by bot protection")


def test_partly_unread_society_keeps_its_rows(src, today, geo, monkeypatch):
    rows, _, _, _ = E.merge([ev_(src, "Talk A"), ev_(src, "Talk B", date=dt.date(2026, 11, 20))], [], geo)
    monkeypatch.setattr(E, "PARTLY_UNREAD", {E.norm(src.Organisation)})
    rows, _, _, _ = E.merge([ev_(src, "Talk A")], rows, geo)          # Talk B's page was blocked this time
    assert len(rows) == 2 and E.MERGE_STATS["stale"] == 0


def ev_(src, title, date=dt.date(2026, 11, 11)):
    return E.Event(org=src, date=date, title=title, method="text", confidence=2)
