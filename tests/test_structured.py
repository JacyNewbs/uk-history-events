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


def test_title_problems_from_the_reliability_check():
    d = dt.date(2027, 9, 6)
    assert E.title_problem("Heritage Open Days 2024 ( )", d)
    assert E.title_problem("Christmas Event TBC", dt.date(2027, 9, 15))
    assert E.title_problem("He is the Patron", dt.date(2027, 2, 3))
    assert E.title_problem("Account (see insert) payment method as", dt.date(2027, 1, 4))
    assert not E.title_problem("Christmas social", dt.date(2026, 12, 10))
    assert not E.title_problem("The Battle of Lewes, 1264", dt.date(2027, 4, 1))
    assert not E.title_problem("King Henry III and the Battle of Lewes", dt.date(2027, 4, 1))
    assert not E.title_problem("Heritage Open Days 2027", d)


def test_carried_over_rows_are_judged(today):
    rows = [{"Organisation": "Sibfords History Society", "Event_date": "2027-02-03", "Event_title": "He is the Patron",
             "Still_to_confirm": "New – check (scraped 2026-12-06)"},
            {"Organisation": "X", "Event_date": "2027-02-03", "Event_title": "Tithe maps of Oxfordshire",
             "Still_to_confirm": "New – check (scraped 2026-12-06)"},
            {"Organisation": "Y", "Event_date": "2027-02-03", "Event_title": "He is the Patron", "Still_to_confirm": ""}]
    E.ensure_provenance(rows, "south")
    assert E.reject_bad_carried_over(rows) == 1
    assert rows[0]["Still_to_confirm"].startswith("Rejected (automatic") and rows[0]["Shown_on_map"] == "No"
    assert rows[1]["Still_to_confirm"].startswith("New")
    assert rows[2]["Still_to_confirm"] == ""            # checked by a person: left alone


def test_pdfs_that_are_not_programmes_are_skipped(src, today, monkeypatch):
    monkeypatch.setattr(E, "AI", None)
    start = "https://thesibfords.uk/clubs/shs"
    page = ('<html><body><h1>History Society</h1>'
            '<a href="/wp-content/uploads/2024/03/2024-quiz-booklet.pdf">2024 quiz</a>'
            '<a href="/wp-content/uploads/2026/12/Newsletter-No-103.pdf">Newsletter 103</a>'
            '<a href="/wp-content/uploads/2026/12/Talks-programme-2027.pdf">Talks programme 2027</a></body></html>')
    f = FakeFetcher({start: page})
    src.Events_URL = start
    E.scrape_source(src, f)
    assert not any("quiz" in u or "Newsletter" in u for u in f.asked)
    assert any("Talks-programme-2027" in u for u in f.asked)


def test_carried_over_judging_is_not_too_blunt():
    keep = [("The Admiralty in Bath 1939 to 2013", "2027-01-18"), ("The 2000 year history of London in 12 Secret Places", "2027-02-24"),
            ("It’s Hell on Wheels being a Driving Instructor", "2027-03-25"), ("We've all life before us - A love story", "2027-05-10"),
            ("A Kiwi Drops In", "2027-05-07"), ("History of Mullion Cricket Club", "2027-04-12"), ("Meeting – topic to be announced", "2027-03-18"),
            ("AGM followed by talk by Carolyn Kirby", "2027-04-21"), ("Petersfield Big Dig 2026", "2027-02-17"),
            ("9pm, Records of the Poor", "2027-01-22"), ("Cornwall Wildlife Trust", "2027-03-01"), ("The Centenary of the RH & DR", "2027-05-17"),
            ("Stories from the Victorian era - Tony Conder (talk rescheduled from October 2026)", "2027-02-23"),
            ("Brimscombe Mill 1086-2025 – A history in pictures", "2027-03-18")]
    for t, d in keep:
        assert not E.title_problem(t, dt.date.fromisoformat(d), strict=False), t
    drop = [("Dates for your diary 2026", "2027-09-14"), ("Storyboat Trips Christmas 2026", "2027-12-31"), ("6pm Note earlier time", "2027-05-10"),
            ("12:00 pm (6) Book Now", "2027-09-05"), ("Christmas Miscellany & Mulled Wine Reception", "2027-06-30"), ("2PM TBC", "2027-04-07")]
    for t, d in drop:
        assert E.title_problem(t, dt.date.fromisoformat(d), strict=False), t


def test_society_name_prefix_is_removed(src):
    for before, after in [("Purbeck Society Talk: “Local Marine Archaeology", "Local Marine Archaeology"),
                          ("Purbeck Society Outing: “Children’s memories of Studland", "Children’s memories of Studland"),
                          ("Wessex Group Visit – Corfe Castle", "Corfe Castle"),
                          ("Society AGM, followed by Pipe Line Under The Ocean (P.L.U.T.O.)", "Society AGM, followed by Pipe Line Under The Ocean (P.L.U.T.O.)"),
                          ("The Fire Society Talk Series", "The Fire Society Talk Series")]:
        assert E.polish(E.Event(org=src, date=dt.date(2027, 1, 8), title=before)).title == after
