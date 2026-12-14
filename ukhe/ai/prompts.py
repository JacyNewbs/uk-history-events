"""Prompts and the answer format used when an AI model reads an events page.

Shared by every backend (local model, OpenRouter, Claude), so the same instructions and the
same checks apply whichever model does the reading.
"""
from __future__ import annotations

import datetime as dt

TYPES = ["Talk", "Conference / study day", "Visit / outing", "Walk", "Exhibition", "Workshop / course", "Fieldwork", "AGM", "Social"]

TOOL = {
    "name": "record_events",
    "description": "Record the forthcoming events found on the page.",
    "input_schema": {
        "type": "object",
        "properties": {
            "events": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "The talk's or event's own title, as written on the page. No date, time, speaker name or 'Talk:' prefix. If the page gives no subject, use 'Talk by <speaker>' or 'Meeting – topic to be announced'."},
                        "date": {"type": "string", "description": "YYYY-MM-DD"},
                        "end_date": {"type": "string", "description": "YYYY-MM-DD for events lasting several days (exhibitions, conferences), else empty"},
                        "start_time": {"type": "string", "description": "24-hour HH:MM, or empty if the page gives none"},
                        "speaker": {"type": "string", "description": "Speaker or leader's name (with title such as Dr if given), else empty"},
                        "description": {"type": "string", "description": "One or two sentences from the page about the event, else empty. Max 300 characters."},
                        "event_type": {"type": "string", "enum": TYPES},
                        "venue": {"type": "string", "description": "Venue name and address as given on the page for this event, else empty"},
                        "postcode": {"type": "string", "description": "Venue postcode if written on the page, else empty"},
                        "attend": {"type": "string", "enum": ["In Person", "Online", "In person and streamed"]},
                        "access": {"type": "string", "enum": ["", "Members only", "Members & guests"]},
                        "url": {"type": "string", "description": "Link to this event's own page or booking page, if one is listed in the LINKS section, else empty"},
                        "history_event": {"type": "boolean", "description": "true for a talk, lecture, tour, guided walk, visit, exhibition, study day, conference, dig or fieldwork about history, heritage or archaeology, and for a history society's own meetings, AGMs and socials. false for craft or making workshops, art classes, concerts and carols, shows and fairs, car or steam rallies, cruises and trips for fun, sport, cafe or garden openings, quiet or relaxed openings, children's and family activities, games, community or council meetings, training, litter picks and the like."},
                        "details_from_site": {"type": "boolean", "description": "true if the venue, postcode or start time came from the SITE INFORMATION section rather than from this event's own listing"},
                        "year_stated": {"type": "boolean", "description": "true if the page states the year for this event (in the date or in a heading such as '2026/27 programme')"},
                        "date_text": {"type": "string", "description": "The date exactly as written on the page for this event, copied character for character (e.g. 'Wed 4th Nov', '16 Jan \'27', '4 February 2027'). Include the weekday if the page gives one."},
                        "quote": {"type": "string", "description": "A short exact quote (copied character for character, 10–160 characters) from the page text containing this event's title."},
                    },
                    "required": ["title", "date", "date_text", "event_type", "attend", "history_event", "year_stated", "quote"],
                },
            },
            "page_note": {"type": "string", "description": "Optional: one short sentence if the page clearly has no forthcoming events (e.g. 'programme for 2027 not yet published'), else empty."},
        },
        "required": ["events"],
    },
}


def _system(today: dt.date) -> str:
    return f"""You read the events pages of local history societies, museums and heritage groups in the United Kingdom and list their events for a public listing of history talks and events.

Today is {today.strftime('%A %d %B %Y')}.

Rules:
- List EVERY event the page gives a date for from {(today - dt.timedelta(days=90)).strftime('%d %B %Y')} onwards – the whole current programme, in the order the page gives it. Don't stop early and don't skip recent past ones: the program removes past events itself. Ignore anything older (archives of earlier years) and write-ups of past meetings that aren't programme entries.
- If the layout is unclear (e.g. which title goes with which date), still give your best reading rather than leaving events out; the results are checked by a person.
- List only events run by the named organisation, or held at its venue if it is a museum or venue. On pages that also list other groups' events, leave those out unless the organisation is the host.
- Keep talks, lectures, conferences and study days, visits and outings, guided walks and tours, exhibitions, workshops and courses, fieldwork and digs, and AGMs. Socials (parties, quiz nights, dinners) may be listed with event_type Social.
- Leave out children's and family craft activities, half-term activities, concerts, film screenings, markets and fairs, shop and café notices, opening hours, closures and volunteer recruitment.
- Never invent anything. Every value must come from the page. If something is not given, leave it empty.
- Dates: where the page gives no year, use the next date after today that fits (and the weekday, if one is given), and set year_stated to false.
- Repeated events (e.g. every Tuesday) – list at most the next four dates.
- date_text and quote must be copied exactly from the page text so they can be found again.
- You may also be given SITE INFORMATION from the society's other pages (home page, "about" or "meetings" page). Use it to fill in the usual venue, postcode, start time and who can attend for events whose own listing doesn't say, and set details_from_site to true when you do. Don't fill in a venue or time that clearly doesn't apply (an outing, a visit elsewhere, an online talk). Never list events that appear only in the SITE INFORMATION.
- If the page lists no dated events, return an empty list and say why in page_note."""


def _user(src, page_url: str, text: str, links: list[tuple[str, str]], part: str, site: str = "") -> str:
    kind = (src.Kind or "programme").lower()
    kinds = {"programme": "a society's own programme or events page", "museum": "a museum, venue or archive's what's-on page",
             "news": "a news or blog page", "village": "a village, parish or community page that lists many local activities"}
    defaults = "; ".join(f"{k}: {v}" for k, v in (("usual venue", src.Default_venue), ("usual town", src.Default_town),
                                                  ("usual postcode", src.Default_postcode), ("usual start time", src.Default_time)) if v)
    link_lines = "\n".join(f"- {t[:90]} -> {u}" for t, u in links[:120])
    return f"""Organisation: {src.Organisation}
County: {src.County}
This page is {kinds.get(kind, kinds['programme'])}.
{('Society defaults (use only if the page itself does not say otherwise): ' + defaults) if defaults else ''}
Page address: {page_url} {part}

PAGE TEXT
---------
{text}

LINKS ON THE PAGE
-----------------
{link_lines or '(none)'}
""" + (f"""
SITE INFORMATION (from the society's other pages – for usual venue, time and admission only)
----------------
{site}
""" if site else "")


# A shorter answer format for small local models: the same fields minus the long descriptions,
# which keeps the reply short (small models on a CPU write roughly five words a second).
def lite_schema() -> dict:
    import copy
    sch = copy.deepcopy(TOOL["input_schema"])
    item = sch["properties"]["events"]["items"]
    item["properties"].pop("description", None)
    for p in item["properties"].values():
        if isinstance(p, dict) and len(p.get("description", "")) > 120:
            p["description"] = p["description"][:117].rsplit(" ", 1)[0] + "..."
    return sch
