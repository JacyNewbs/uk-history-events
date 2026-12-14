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


JUNK = ["Information to be added", "Click on a talk title (or the + sign) for more details of the talk", "« Older Entries",
        "Account number: 56913297 sort code: 23 05 80", "Bridport History Society talks 2026", "Presidential Lecture by Dr",
        "Chris Littledale (Founder", "Thames Valley branch", "Locke King Road – Amazon van parking", "Winter 2027 Programme",
        "Black Bin Collection - see link for full collection details and dates", "T O R B A Y C I V I C S O C I E T Y",
        "Enjoy an early morning walk in our wildlife areas in the company of experienced guides", "Follow us on Facebook",
        "7 pm, this online…", "Save the date. More details to follow soon", "See also: Post an event • Key events • Newsletter"]
REAL = ["Visit to the London Mithraeum", "Talk by Antonia Thomas", "The Battle of Great Torrington 1646 (Bideford & N Devon Branch)",
        "Arsenic in the Tamar Valley by Rick Stewart", "Members' Christmas Social -details to be advised", "Town planning in Victorian Bath",
        "Kernow to the Crystal Palace. The Remarkable Ramblings of a Cornish Fishwife: Mary Kelynack and the Great Exhibition",
        "Diary date for a lecture by Duncan Garrow, Islands of Stone. Further details to follow", "AGM and President’s Address",
        "Explaining the draft Programme of Study for history", "Tudor festivities at Anne of Cleves House this Christmas",
        "Society AGM, followed by Pipe Line Under The Ocean (P.L.U.T.O.)", "Margaret Lloyd George - her political life and welfare work"]


def test_junk_titles_from_the_rules_are_dropped(src):
    for t in JUNK:
        assert not E.keep_event(E.Event(org=src, date=dt.date(2027, 1, 20), title=t, method="text", confidence=2)), t
    for t in REAL:
        assert E.keep_event(E.Event(org=src, date=dt.date(2027, 1, 20), title=t, method="text", confidence=2)), t


def test_junk_rules_leave_feeds_alone(src):
    assert E.keep_event(E.Event(org=src, date=dt.date(2027, 1, 20), title="Winter 2027 Programme", method="ical", confidence=3))


def test_branch_links_stay_in_their_section(monkeypatch):
    monkeypatch.setattr(E, "SHARED_HOSTS", {"history.org.uk"})
    assert E.link_scope("https://www.history.org.uk/branches/resource/1193/buckinghamshire-branch-programme") == "/branches/resource/1193/"
    assert E.link_scope("https://www.westernfrontassociation.com/branches/united-kingdom/southend-on-sea/events/") == \
        "/branches/united-kingdom/southend-on-sea/events/"
    assert E.link_scope("https://www.mysociety.org.uk/whats-on/") is None


def test_branch_page_does_not_follow_to_national_calendar(src, today, monkeypatch):
    monkeypatch.setattr(E, "AI", None)
    monkeypatch.setattr(E, "SHARED_HOSTS", {"history.org.uk"})
    start = "https://www.history.org.uk/branches/resource/1193/bucks-branch-programme"
    page = ('<html><body><h1>Branch programme</h1><a href="/events/calendar">Events calendar</a>'
            '<a href="/branches/resource/1193/bucks-branch-programme/talks">Our talks programme</a></body></html>')
    f = FakeFetcher({start: page})
    src.Events_URL = start
    E.scrape_source(src, f)
    assert "https://www.history.org.uk/events/calendar" not in f.asked
    assert "https://www.history.org.uk/branches/resource/1193/bucks-branch-programme/talks" in f.asked


def test_login_links_are_not_followed(src, today, monkeypatch):
    monkeypatch.setattr(E, "AI", None)
    start = "https://hahg.org.uk/lectures-coming/"
    page = ('<html><body><h1>Lectures</h1><a href="/wp-login.php?redirect_to=%2Flectures-coming%2F">Log in to see events</a>'
            '<a href="/lectures-recent">Lecture programme</a></body></html>')
    f = FakeFetcher({start: page})
    src.Events_URL = start
    E.scrape_source(src, f)
    assert not any("login" in u for u in f.asked)
