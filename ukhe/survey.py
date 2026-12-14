"""Survey: which sources already publish structured event data (a calendar feed, a Google Calendar,
The Events Calendar's WordPress feed, schema.org event data or <time> tags)?

Reads only each source's events pages, with no browser and no AI, so a full survey is quick.
Writes data/<region>/structured_survey.csv and prints a summary.
"""
from __future__ import annotations

import collections
import logging
import os
import re

from bs4 import BeautifulSoup

from . import engine as E

log = logging.getLogger("scrape")
COLUMNS = ["Organisation", "County", "Events_URL", "Best", "Feed_URL", "Feed_events", "Schema_events",
           "Time_tags", "WordPress", "Notes"]


def survey_source(src: E.Source, fetcher: E.Fetcher) -> dict:
    row = {"Organisation": src.Organisation, "County": src.County, "Events_URL": src.Events_URL,
           "Best": "none", "Feed_URL": "", "Feed_events": 0, "Schema_events": 0, "Time_tags": 0,
           "WordPress": "no", "Notes": ""}
    notes = []
    for url in [u for u in src.event_urls() if not u.lower().endswith(".pdf")][:3]:
        html = fetcher.get(url)
        if not html:
            notes.append(f"could not read {url}")
            continue
        soup = BeautifulSoup(html, "lxml")
        if "wp-content" in html or "wp-json" in html:
            row["WordPress"] = "yes"
        row["Schema_events"] += len([e for e in E.extract_jsonld(soup, src, url) if E.within_window(e.date, e.end_date)])
        row["Time_tags"] += len(E.extract_time_tags(soup, src, url))
        feeds = E.find_ical_links(soup, url)
        rest = E.tribe_rest_url(soup, url)
        for feed in feeds + ([rest] if rest else []):
            if row["Feed_URL"]:
                break
            txt = fetcher.get(feed)
            if not txt:
                continue
            evs = E.parse_ical(txt, src, feed) if "BEGIN:VEVENT" in txt else (E.parse_tribe_json(txt, src, feed) if feed == rest else [])
            if evs or "BEGIN:VCALENDAR" in txt:
                row["Feed_URL"] = feed
                row["Feed_events"] = len([e for e in evs if E.within_window(e.date, e.end_date)])
    if row["Feed_URL"]:
        row["Best"] = ("google calendar" if "calendar.google.com" in row["Feed_URL"] else
                       "events calendar (wordpress)" if re.search(r"ical=1|tribe/events", row["Feed_URL"]) else "calendar feed")
    elif row["Schema_events"]:
        row["Best"] = "schema.org"
    elif row["Time_tags"] >= 2:
        row["Best"] = "time tags"
    row["Notes"] = "; ".join(notes)
    return row


def run_survey(sources_path: str, region_dir: str, limit: int = 0, only: str = "", delay: float = E.DELAY_PER_HOST) -> list[dict]:
    sources = [s for s in E.load_sources(sources_path) if s.Enabled.lower() not in ("no", "n", "0", "false")]
    if only:
        sources = [s for s in sources if only.lower() in s.Organisation.lower()]
    if limit:
        sources = sources[:limit]
    fetcher = E.Fetcher(delay=delay, use_browser=False)
    rows = []
    for i, s in enumerate(sources, 1):
        try:
            r = survey_source(s, fetcher)
        except Exception as e:  # keep going whatever one site does
            r = {"Organisation": s.Organisation, "County": s.County, "Events_URL": s.Events_URL, "Best": "none",
                 "Notes": f"error: {e}"}
        log.info("[%d/%d] %s: %s", i, len(sources), s.Organisation, r["Best"])
        rows.append(r)
    os.makedirs(region_dir, exist_ok=True)
    E.write_csv(os.path.join(region_dir, "structured_survey.csv"), rows, COLUMNS)
    print(summary(rows))
    return rows


def summary(rows: list[dict]) -> str:
    c = collections.Counter(r["Best"] for r in rows)
    n = len(rows) or 1
    unread = sum(1 for r in rows if r.get("Notes", "").startswith(("could not read", "error")))
    L = [f"Structured data survey: {len(rows)} sources", ""]
    for k in ("calendar feed", "google calendar", "events calendar (wordpress)", "schema.org", "time tags", "none"):
        L.append(f"  {k:30s} {c.get(k, 0):5d}  ({100 * c.get(k, 0) / n:.0f}%)")
    feeds = sum(c.get(k, 0) for k in ("calendar feed", "google calendar", "events calendar (wordpress)"))
    L += ["", f"  offer a calendar feed:   {feeds}",
          f"  any structured data:     {len(rows) - c.get('none', 0)}",
          f"  on WordPress:            {sum(1 for r in rows if r.get('WordPress') == 'yes')}",
          f"  pages that couldn't be read without the browser: {unread}"]
    return "\n".join(L)
