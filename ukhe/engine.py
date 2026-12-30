#!/usr/bin/env python3
"""
UK history events: the scraping engine
=====================================

Reads a region's sources file (one row per organisation), visits each organisation's events or
programme page, pulls out forthcoming events, geocodes them from their postcode, and merges the
results into that region's events.csv.

Ways of finding events, tried on every page in this order:

  1. schema.org "Event" data (JSON-LD), used by most WordPress event plugins.
  2. iCalendar feeds (.ics / ?ical=1) linked from the page.
  3. <time datetime="..."> tags inside event-like containers.
  4. AI reading of hand-written pages and PDF programmes (see ukhe/ai), when it is switched on.
  5. Plain-text rules: dates found in the page text, with the title, speaker, time, venue and
     postcode worked out from the words around them. Used when AI reading is off or unavailable.

If the events page gives little, linked pages on the same site whose link text looks like a
programme are tried too, and so are linked PDF programmes. Pages that refuse a normal request,
or that build their content with JavaScript, are opened in a hidden browser.

New events are added marked "New – check"; rows a person has checked are never overwritten.
Events whose date has passed move to events_archive.csv.

This file began as the Southern History Society's scrape_events.py ("OriginalScraper").
Run it through the command line tool:  python -m ukhe run --region south
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import difflib
import hashlib
import html as html_lib
import io
import json
import logging
import os
import re
import sys
import time
import urllib.parse
import urllib.robotparser
from collections import Counter, defaultdict
from dataclasses import dataclass, field, asdict
from typing import Iterable, Optional

try:
    import requests
    from bs4 import BeautifulSoup, Tag
except ImportError:  # pragma: no cover
    sys.exit("Missing libraries. Run:  pip install requests beautifulsoup4 lxml pypdf")

from . import ai as ai_reader

AI = None   # set in main() when an API key is available

try:
    import pypdf  # optional, for PDF programmes
except ImportError:  # pragma: no cover
    pypdf = None

# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

HERE = os.path.dirname(os.path.abspath(__file__))
USER_AGENT = ("UKHistoryEventsBot/0.1 (history talks listing; "
              "+https://github.com/JacyNewbs/uk-history-events/issues)")
REQUEST_TIMEOUT = 25          # seconds
DELAY_PER_HOST = 1.5          # polite pause between requests to one site
MAX_PAGES_PER_SOURCE = 6      # events page + follow-on pages
MAX_PDFS_PER_SOURCE = 2
LOOKAHEAD_MONTHS = 18         # ignore events further ahead than this
TODAY = dt.date.today()

CSV_COLUMNS = ["id", "Organisation", "Organisation_URL", "Event_date", "End_date",
               "Start_time", "Event_type", "Event_title", "Speaker", "Description",
               "Online_or_InPerson", "Access", "Venue_address", "Town", "County",
               "Postcode", "Latitude", "Longitude", "Event_URL", "Still_to_confirm",
               "Shown_on_map",
               # where it came from (see docs/data-dictionary.md)
               "Event_ID", "Source_type", "Source_method", "Source_URL", "Source_UID", "Region",
               "First_seen", "Last_seen"]

# Where an event came from, best first. A better source replaces the details of an unchecked row
# found by a worse one (keeping the row's Event_ID); rows a person has checked are never replaced.
SOURCE_RANK = {"confirmed": 6,    # confirmed by the society itself
               "submitted": 5,    # sent in by the society (future submission route)
               "calendar": 4,     # the society's own .ics calendar feed
               "structured": 3,   # schema.org event data in the page
               "ai": 2,           # read by the AI model, with a quote checked against the page
               "page": 1,         # read from the page by the text rules, <time> tags or a PDF
               "carried-over": 2} # carried over from OriginalScraper: often read by its AI, so treated as an AI reading
METHOD_TO_SOURCE = {"ical": "calendar", "jsonld": "structured", "ai": "ai", "ai-pdf": "ai",
                    "time-tag": "page", "card": "page", "text": "page", "pdf": "page", "submitted": "submitted",
                    "confirmed": "confirmed"}
REGION_NAME = ""   # set by run_region

SOURCE_COLUMNS = ["Organisation", "Organisation_URL", "Events_URL", "County",
                  "Default_venue", "Default_town", "Default_postcode", "Default_time",
                  "Default_type", "Access", "Mode", "Enabled", "Read", "Include", "Exclude", "Notes", "Layout", "Kind"]

FOLLOW_WORDS = re.compile(r"programme|program\b|talks?\b|lectures?\b|events?\b|what'?s[\s-]*on|"
                          r"diary|meetings?\b|calendar|forthcoming|coming up|whats-on", re.I)
PDF_WORDS = re.compile(r"programme|program|talks|events|diary|calendar|season|\d{4}", re.I)
# PDFs that aren't programmes, even when their link mentions a year or events
PDF_SKIP = re.compile(r"quiz|newsletter|bulletin|magazine|journal|minutes|agenda|accounts|annual.?report|report|"
                      r"membership|application|booking.?form|\bform\b|constitution|policy|privacy|gift.?aid|"
                      r"risk|trail|walk.?leaflet|\bmap\b|menu|price.?list", re.I)

MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
MONTH_RE = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|" \
           r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
WEEKDAY_RE = r"(?:(mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?s?\.?,?\s+)?"
WEEKDAYS = {"mon": 0, "tue": 1, "tues": 1, "wed": 2, "wednes": 2, "thu": 3, "thur": 3, "thurs": 3,
            "fri": 4, "sat": 5, "satur": 5, "sun": 6}
DAY_RE = r"(\d{1,2})(?:st|nd|rd|th)?"

# "Wednesday 28th October 2026", "28 Oct", "Wed 28 October"
RE_DMY = re.compile(WEEKDAY_RE + r"\b" + DAY_RE + r"\s*(?:of\s+)?" + MONTH_RE + r"\b\.?,?(?:\s+'?(\d{4}|\d{2})(?!\d|[:.]\d))?", re.I)
# "October 28th, 2026", "October 28"
RE_MDY = re.compile(WEEKDAY_RE + r"\b" + MONTH_RE + r"\.?\s+" + DAY_RE + r"\b(?:,?\s+(\d{4})(?!\d|[:.]\d))?", re.I)
# 28/10/2026, 28.10.26, 2026-10-28
RE_NUM = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})\b")
RE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
# "13–15 June 2026", "13 June – 14 June 2027", "13 June to 14 June"
RE_RANGE_SAME_MONTH = re.compile(r"\b" + DAY_RE + r"\s*(?:–|-|—|to|until|till|and|&)\s*" + DAY_RE + r"\s+" + MONTH_RE +
                                 r"\.?,?(?:\s+(\d{4}))?\b", re.I)

RE_TIME = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.|noon)\b|"
                     r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b(?!\s*(?:am|pm))", re.I)
RE_POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b")
RE_PARTIAL_POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\b(?!\s*\d[A-Z]{2})")
RE_SEASON_YEAR = re.compile(r"\b(20\d\d)\s*[/–-]\s*(20)?(\d\d)\b|"
                            r"(?:\b(?:programme|program|events|calendar|talks|lectures|meetings|season|diary|visits)(?:\s+(?:of|for)(?:\s+\w+)?)?\s+|^[ \t]*)(20\d\d)(?=[ \t]*(?:$|[:.\n]|\s+(?:programme|events|talks|visits|lectures|meetings|season)\b))|"
                            r"\b(autumn|winter|spring|summer)\s+(20\d\d)\b", re.I | re.M)

HONORIFIC = r"(?:Dr|Prof(?:essor)?|Mr|Mrs|Ms|Miss|Rev(?:d|erend)?|Sir|Dame|Lady|Lord|Canon|Col(?:onel)?|Capt(?:ain)?|Major|Cllr)\.?\s+"
NAME = r"((?:" + HONORIFIC + r")?(?:[A-Z][\w'’-]+|[A-Z]\.)(?:[ \t]+(?:[A-Z][\w'’-]+|[A-Z]\.|de|van|von|le|la|of))*)"
SPEAKER_VERBS = r"(?:will[ \t]+(?:be[ \t]+)?)?(?:talk|speak|give|present|explore|discuss|tell|describe|lead|take|look|examine|recount|share|introduce|trace|reveal)s?(?:ing)?\b"
RE_SPEAKER = [
    re.compile(r"\b(?i:by|with|speaker|speakers?:|presented by|given by|talk by|lecture by|led by|guide:?|from)[ \t:]+" + NAME),
    re.compile(NAME + r"[ \t]+" + SPEAKER_VERBS),
]
RE_TITLE_PHRASE = re.compile(r"(?i:talk|lecture|presentation|address)[ \t]+(?i:on|about|entitled|titled|called)[ \t]+[“\"‘']?(.+?)[”\"’']?(?:\.|;|$|[ \t]+(?i:by|at|in the|which|followed)\b)")
RE_TYPE_WORD = re.compile(r"^(?:talks?|lectures?|visits?|courses?|walks?|events?|exhibitions?|workshops?|meetings?|outings?|agm|date|time|venue|when|where|cost|price|location|speaker|title|details|programme|"
                          r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?|online|in person|zoom|"
                          r"(?:an?\s+)?(?:illustrated\s+)?(?:talk|lecture|presentation)|museum talks?|special talks and tours|"
                          r"talks (?:\+|and|&) tours|families|family events|exhibitions? special|friends|members)[.:]?$", re.I)
RE_QUOTED = [re.compile(r'"([^"]{4,160})"'), re.compile(r"“([^”]{4,160})”"),
             re.compile(r"(?<![\w])‘([^’\n]{4,140})’(?![\w])"), re.compile(r"(?<![\w])'([^'\n]{4,140})'(?![\w])")]
RE_BAD_TITLE = re.compile(r"^(?:leave a comment.*|\d{1,2}[.:]\d{2}\s*(?:[ap]m)?(?:\s*for\s*\d{1,2}[.:]\d{2}\s*(?:[ap]m)?)?|designed by .*|visitors are (?:always )?welcome.*|breakfast.*|to see .*|(?:full |parish |annual parish )?council meeting.*|miscellaneous.*|back to (?:the )?top|information on .*|details tbc|recent events|open days?|show all|hits\s*:.*|.*,\s*chaired|postponed.*|to achieve this.*|the illustrated talk includes.*|.*registered charity.*|(?:with|led by|presented by)\s+(?-i:(?:Dr\.? |Prof\w*\.? )?[A-Z][a-z]+(?: [A-Z][a-z\'’-]+){1,2})|click (?:the |this )?(?:link|here).*|to book.*|(?:view |download |view and download ).*(?:flyer|programme|poster|leaflet).*|contact:.*|talk \d+|.*\blink|.*\(poster link\)|reports? on (?:the )?meetings.*|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.? ?[\'’]?\d{2}|\d{1,2}[.:]\d{2}\s*(?:am|pm)?(?:,| and ).*|and \d{1,2}[.:]\d{2}.*|[\d.]+ miles.*|the (?:tour|walk|talk|event) (?:should )?(?:lasts?|will last).*|the programme for the day|future events|events\s*/.*|guidelines for .*|issues? \d+.*|tender opportunit.*|.*(?:programme|newsletter) 20[12]\d|drop[ -]ins?|google streetview|menu|search|back|next|previous|more|read more|see more.*|book now|tickets?|sold out|"
                          r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?:.*|opening (?:times|hours).*|closed.*|"
                          r".*(?:cloudflare|ray id|error \d{3,4}).*|"
                          r"(?:read|learn|find out|see|view) more.*|more info.*|more\s*→|details|plan your visit|"
                          r"book (?:now|tickets|here|online).*|example link|useful links|skip to content|today|tomorrow|now|"
                          r"select date\.?|events from .*|loading view.*|coming soon|latest news|\d+ tickets? available|"
                          r"dates?:?|times?:?|location:.*|website (?:design|by).*|all day|cancelled|closure|closed|"
                          r"more information will appear.*|when confirmed.*|to be confirmed.*|tba|tbc|"
                          r"about (?:the|us)\b.*|home|membership|contact(?: us)?|view location|get directions|map|"
                          r"charity (?:registration|no).*|opening hours.*|all welcome.*|continue reading|powered .*|"
                          r"(?:view|see) (?:all|our|the|more).*|see .* page|details\s*[»>]?|become a member.*|join (?:us|now|today).*|"
                          r"upcoming events.*|forthcoming events.*|contact details|bottom menu|top menu|stop press|"
                          r"art and craft|children.{0,4}family.*|.*\s[»>›]|"
                          r"date|time|venue|when|where|cost|price|location|speaker|title|details|tba|tbc|audience.*|"
                          r"(?:the |our )?next (?:meeting|talk|lecture)(?: will be)?:?|"
                          r"share|print|events?|news|programme|post date|post author|by\b|categories|tags|"
                          r"doors open.*|free|members?['’]?\s*(?:only|free|£|welcome|and guests|& guests|and non|& non|\d|:).*|members|non-members.*|all welcome.*|refreshments.*|"
                          r"admission.*|entry.*|£.*|tel.*|email.*|www\..*|https?://.*|"
                          r"view event.*|google calendar|ics|exhibitions?,? talks|(?:local|national)\s*/\s*community|"
                          r".*\bno meeting\b.*|.*subscriptions?\b.*|agendas? (?:for|of)\b.*|minutes\b.*|"
                          r"the (?:society|committee|association) shall.*|.*membership (?:fees|was due|renewal).*|"
                          r"explore .*membership|limited to \d+.*|please book.*|.*\breport$|"
                          # sentence fragments that stop mid-phrase ('All meetings this year will be held in')
                          r".*\s(?-i:in|a|an|the|of|to|us|and|for|with|by|at|on|from|be|is|are|was|were|our|their|its)|"
                          r"note:.*|please .*|parking .*|for (?:programme|more|further) (?:information|details).*|"
                          r"current exhibitions.*|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? 20\d\d|"
                          r"\([^)]*\)|"
                          r"no (?:talk|meeting|lecture)s?\b.*|send to a friend|share this.*|dates for 20\d\d.*|seats are .*|"
                          r"open (?:daily|every|from)\b.*|olympus digital camera|image \d+|screenshot|"
                          r"evening talk at .*|an? (?:online )?(?:talk|lecture|presentation)|lecture|"
                          r"buy tickets?.*|plus more dates.*|next (?:seven|7) days|calendar of events|for \d+ days|"
                          r"online via zoom.*|subs\b.*|trustees?(?: meeting)?|meet (?:by|at|outside|in)\b.*|"
                          r".*\blecture programme\b.*|/?\d{2}\s+(?:winter|summer|autumn|spring)?\s*programme.*|"
                          r"(?:mon|tues|wednes|thurs|fri|satur|sun)day\s*/.*|"
                          # a bare place ('Sandwich, Kent', 'Broad Chalke, Salisbury')
                          r"(?-i:[A-Z][a-z]+(?: [A-Z][a-z]+)?, [A-Z][a-z]+(?: [A-Z][a-z]+)?)|"
                          # a venue line taken for a title ('Church Hall, St. George's, Bickley Park Road')
                          r"[\w'’. ]{0,20}\b(?:church|village|parish|memorial|community|town|jubilee|victory|methodist|masonic|"
                          r"scout|assembly|reading|mission|shed|heritage|guild|market|united reformed|urc)\s+"
                          r"(?:hall|halls|rooms|room|centre|center|studio|house)\b\s*[,(].*)$", re.I)
RE_NOISE_LINE = re.compile(r"cookie|privacy|copyright|©|all rights reserved|powered by|log ?in|subscribe|website design", re.I)

# Words that mark a date as something that has already happened, not a forthcoming event
RE_PAST_TENSE = re.compile(r"\b(?:took place|was held|were held|we had|we enjoyed|was (?:well|very well) attended|"
                           r"well attended|there was|there were|thank(?:s| you)\b|was given|gave (?:an?|us)\b|"
                           r"postponed from|was postponed|was cancelled|last (?:month|week|year)|we welcomed|"
                           r"spoke to us|told us|showed us|was entitled|were treated)\b", re.I)
RE_EVENT_WORD = re.compile(r"\b(?:talk|lecture|meeting|agm|visit|walk|tour|exhibition|event|presentation|outing|"
                           r"excursion|conference|study day|open day|social|party|quiz|workshop|seminar|members'? evening)\b", re.I)

# Default exclusions: family/children's and shop/catering items on museum sites.
# A source's Include column overrides these for that source.
DEFAULT_EXCLUDE = re.compile(r"farmers'? market|\bdisco\b|\bjazz\b|\bswing\b|concert|\bchoir\b|\bchoral\b|handbell|\byoga\b|pilates|"
                             r"craft(?:s| fair| club| workshop)|\bclay\b|mending club|toddler|\bbaby\b|litter ?pick|"
                             r"meet your councillors|\bcert(?:ificate)? (?:12a?|15|18|pg|u)\b|film screening|"
                             r"variety show|comedy|pantomime|\bpanto\b|tribute (?:act|band)|silent disco|"
                             r"snowman|dragon hunt|trail\b.*half|"
                             r"half[- ]term|halloween|spooky|santa|father christmas|grotto|lego|crayon|colouring|"
                             r"clay modelling|wreath|afternoon tea|breakfast with|ceilidh|pumpkin|easter (?:egg|arts)|"
                             r"\bclosure\b|\bclosed\b|opening (?:times|hours)|volunteer recruitment|bookshop|"
                             r"\bfor (?:kids|children)\b|children'?s|family fun|toddler|under[- ]?5s|ages? \d+\s*[-–]\s*\d+", re.I)
RE_HISTORY_TITLE = re.compile(r"\b(?:talk|lecture|tour|guided|history|historic|heritage|archaeolog\w*|archives?|"
                              r"medieval|roman|tudor|victorian|georgian|saxon|norman|war\b|ww[12i]+|centenary|"
                              r"anniversary|study day|conference|symposium|exhibition|walk)\b", re.I)
RE_NEWSPOST = re.compile(r"post(?:ed)? (?:on|date|author)|published|written by|\bcomments?\b|leave a reply|"
                         r"last updated|updated on|newsletter dated", re.I)

TYPE_WORDS = [
    ("Exhibition", r"exhibition|display\b|on show"),
    ("Walk", r"\bwalk\b|guided walk|town trail|ramble"),
    ("Visit / outing", r"\bvisit\b|outing|excursion|coach trip|field trip|tour of|guided tour"),
    ("Conference / study day", r"conference|study day|symposium|day school|summer school"),
    ("Workshop", r"workshop|training|course\b|masterclass"),
    ("AGM", r"\bagm\b|annual general meeting"),
    ("Lecture", r"\blecture\b"),
    ("Talk", r"\btalk\b|presentation|illustrated"),
]

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("shs")


# --------------------------------------------------------------------------
# Data classes
# --------------------------------------------------------------------------

@dataclass
class Source:
    Organisation: str
    Organisation_URL: str = ""
    Events_URL: str = ""
    County: str = ""
    Default_venue: str = ""
    Default_town: str = ""
    Default_postcode: str = ""
    Default_time: str = ""
    Default_type: str = ""
    Access: str = ""
    Mode: str = ""
    Enabled: str = "Yes"
    Read: str = ""            # "structured" = only trust JSON-LD/iCal/time tags; "browser" = always open in hidden browser
    Include: str = ""         # regex: keep only events matching (e.g. "history|talk" on a village what's-on page)
    Exclude: str = ""         # regex: drop events matching
    Notes: str = ""
    Layout: str = ""          # "before" = programme lists Title/Speaker/Date; "after" = Date/Title; blank = work it out
    Kind: str = ""            # programme / museum / news / village – what sort of page Events_URL is
    how: str = field(default="", compare=False)   # filled in after scraping: how the site publishes events

    def event_urls(self) -> list[str]:
        urls = [u.strip() for u in re.split(r"\s*\|\s*|\s*;\s*|\n", self.Events_URL or "") if u.strip()]
        if not urls and self.Organisation_URL:
            urls = [self.Organisation_URL.strip()]
        return urls


@dataclass
class Event:
    org: Source
    date: dt.date
    title: str
    end_date: Optional[dt.date] = None
    start_time: str = ""
    speaker: str = ""
    description: str = ""
    event_type: str = ""
    mode: str = ""
    access: str = ""
    venue: str = ""
    postcode: str = ""
    lat: str = ""
    lon: str = ""
    url: str = ""
    source_url: str = ""
    method: str = ""          # jsonld / ical / time-tag / text / pdf
    confidence: int = 0
    year_assumed: bool = False
    notes: list = field(default_factory=list)
    context: str = ""         # the words the decision rests on (for review)
    reliability: str = ""     # high / medium / low – set when the row is written
    uid: str = ""             # the feed's own ID for the event (iCal UID, schema.org @id), when it gives one

    def key(self) -> tuple:
        return (norm(self.org.Organisation), self.date.isoformat(), norm_title(self.title)[:40])


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def norm_title(s: str) -> str:
    s = re.sub(r"[“”\"‘’']", "", s or "")
    s = re.sub(r"^(?:talk|lecture|event|exhibition)\s*[:\-–]\s*", "", s, flags=re.I)
    return norm(s)


def clean(s: str) -> str:
    s = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", html_lib.unescape(s or "")).replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\s*\n\s*", "\n", s)
    return s.strip(" \n\t-–—:;,.")


def within_window(d: dt.date, end: Optional[dt.date] = None) -> bool:
    """Forthcoming, or still running (an exhibition that opened last month), and not absurdly far off."""
    last = end if (end and end > d) else d
    return last >= TODAY and d <= TODAY + dt.timedelta(days=30 * LOOKAHEAD_MONTHS)


SHARED_HOSTS: set[str] = set()   # hosts with more than one source on them (a parent body's site), set by run_region
RE_BRANCH_PATH = re.compile(r"/(?:branch(?:es)?|member-societies|members?|groups?|societies|affiliates?)/", re.I)


def host_of(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().replace("www.", "")


def link_scope(start_url: str) -> Optional[str]:
    """For a branch or member society whose page sits on a parent body's site, the path its links must stay under,
    so the scraper doesn't wander onto the parent's site-wide calendar. None means any page on the site will do."""
    parts = urllib.parse.urlsplit(start_url)
    if host_of(start_url) not in SHARED_HOSTS and not RE_BRANCH_PATH.search(parts.path):
        return None
    path = parts.path if parts.path.endswith("/") else parts.path.rsplit("/", 1)[0] + "/"
    return path if path.count("/") >= 3 else parts.path.rstrip("/") + "/"


def same_host(a: str, b: str) -> bool:
    ha = urllib.parse.urlsplit(a).netloc.lower().replace("www.", "")
    hb = urllib.parse.urlsplit(b).netloc.lower().replace("www.", "")
    return ha == hb


def parse_time(s: str, default: str = "") -> str:
    """Return HH:MM (24h) for the first sensible time in s, skipping 'doors open' times."""
    if not s:
        return default
    prev_end = 0
    for m in RE_TIME.finditer(s):
        before = s[max(prev_end, m.start() - 22):m.start()].lower()
        prev_end = m.end()
        if "door" in before or "open" in before:
            continue
        if m.group(3):                      # 12-hour clock
            h = int(m.group(1)); mi = int(m.group(2) or 0); ap = m.group(3).lower().replace(".", "")
            if ap == "noon":
                return "12:00"
            if h > 12 or mi > 59:
                continue
            if ap == "pm" and h != 12:
                h += 12
            if ap == "am" and h == 12:
                h = 0
            return f"{h:02d}:{mi:02d}"
        else:                               # 24-hour clock
            h = int(m.group(4)); mi = int(m.group(5))
            # "7.30" written with a dot and no am/pm: society meetings are in the
            # evening, so 1.00–8.59 is read as pm. "19:30" style is left alone.
            if 1 <= h <= 8:
                h += 12
            if 0 <= h <= 23 and 0 <= mi <= 59:
                return f"{h:02d}:{mi:02d}"
    return default


def find_postcode(s: str) -> str:
    m = RE_POSTCODE.search(s or "")
    return f"{m.group(1)} {m.group(2)}".upper() if m else ""


def guess_type(text: str, default: str = "Talk") -> str:
    low = (text or "").lower()
    for name, pat in TYPE_WORDS:
        if re.search(pat, low):
            return name
    return default or "Talk"


def guess_mode(text: str, default: str = "In Person") -> str:
    low = (text or "").lower()
    if re.search(r"hybrid|in person and (?:on ?line|streamed|via zoom)|also (?:streamed|on zoom|via zoom|available (?:on|via) zoom)|"
                 r"zoom (?:link )?(?:also|as well)|(?:via|on) zoom as well|and (?:via|on) zoom|streamed", low):
        return "In person and streamed"
    if re.search(r"\bzoom\b|on ?line|webinar|virtual|teams meeting|livestream", low) and \
            not re.search(r"village hall|church|museum|library|centre|hall\b|room\b", low):
        return "Online"
    return default or "In Person"


def guess_access(text: str, default: str = "") -> str:
    low = (text or "").lower()
    if re.search(r"members only|for members only|members-only", low):
        return "Members only"
    if re.search(r"members and (?:their )?guests|members & guests", low):
        return "Members & guests"
    return default


def _good_name(name: str) -> bool:
    words = name.split()
    if name == name.upper():
        return False
    return 2 <= len(words) <= 5 and not re.search(
        r"\d|society|museum|group|hall|church|history|centre|association|trust|the\b|room|street|road|"
        r"calendar|council|england|google|ticket|link|book|club|library|post office|regis|art\b|sketching|"
        r"workshop|tour|exhibition|archive|university|college|harbour|master|"
        r"january|february|march|april|may|june|july|august|september|october|november|december|"
        r"monday|tuesday|wednesday|thursday|friday|saturday|sunday", name, re.I)


TRAILING_NOT_NAME = re.compile(r"(?:\s+(?:Artist|Designer|Come|Join|Pull|Will|Is|And|The|For|At|On|In|From|Talk|Book|"
                               r"Tickets?|Free|Members?|Museum|Gallery|Society|Group|Hall))+$")


def tidy_name(name: str) -> str:
    return clean(TRAILING_NOT_NAME.sub("", clean(name)))


RE_SPEAKER_COLON = re.compile(r"(?m)^[ \t]*" + NAME + r"[ \t]*(?:\([^)\n]{0,60}\))?[ \t]*[:–—-][ \t]*[‘'\"“]")


def speaker_from(text: str) -> str:
    m = RE_SPEAKER_COLON.search(text or "")
    if m and _good_name(tidy_name(m.group(1))):
        return tidy_name(m.group(1))
    for rx in RE_SPEAKER:
        for m in rx.finditer(text or ""):
            name = tidy_name(m.group(1))
            if _good_name(name) and not RE_BAD_TITLE.match(name):
                return name
    return ""


def quoted_in(text: str) -> list[str]:
    out = []
    for rx in RE_QUOTED:
        out += [clean(q) for q in rx.findall(text or "")]
    return [q for q in out if len(q) >= 4]


def split_title_speaker(seg: str) -> tuple[str, str]:
    """'Midsummer in Cornwall by Kathy Wallis' -> ('Midsummer in Cornwall', 'Kathy Wallis')"""
    seg = re.sub(r"^(?:talks?|lectures?|events?|exhibitions?|meetings?|visits?|walks?)\s*[:\-–]\s*", "", clean(seg), flags=re.I)
    # 'Windsor and Shakespeare Dr David Lewis' – a titled name tacked on the end
    m = re.search(r"^(.{4,}?)\s+(" + HONORIFIC + r"[A-Z][\w'’-]+(?:\s+[A-Z][\w'’-]+){0,2})$", seg)
    if m and _good_name(clean(m.group(2))):
        return clean(m.group(1)).rstrip(" –-,"), clean(m.group(2))
    m = re.search(r"^(.{4,}?)[\s,]+(?i:by|with|–|-)\s+" + NAME + r"\.?$", seg)
    if m and _good_name(clean(m.group(2))):
        return clean(m.group(1)), clean(m.group(2))
    return seg, ""


RE_SENTENCE_START = re.compile(r"^(?:join|this|these|we|you|our|for the|bookings?|please|look out|adults|access|discover|"
                               r"come|step|treat|create|if|it|there|friends get|honorary|whilst|while|all children|"
                               r"in this|did the|find out|book|tickets|free entry|entry|price|admission)\b", re.I)
RE_VENUE_WORD = re.compile(r"\b(?:church|hall|museum|centre|center|room|library|post office|inn|club|chapel|pavilion|"
                           r"institute|school|barn|hotel|theatre|gallery)\b", re.I)


def plausible_title(s: str, allow_name: bool = False) -> bool:
    s = clean(s)
    if s[:1].islower() and not allow_name:      # a fragment of a sentence, not a title
        return False
    words = s.split()
    if len(words) < 2 and not allow_name:
        return False
    if RE_SENTENCE_START.match(s) and not allow_name:
        return False
    if len(words) >= 12 and re.search(r"\b(?:will|shall|is|are|was|were|can|must|have|has|please)\b", s, re.I):
        return False
    if len(words) <= 6 and ":" not in s and RE_VENUE_WORD.search(s) and \
            not re.search(r"\b(?:history|story|tour|talk|visit|walk|exhibition|of|and)\b", s, re.I):
        return False                            # 'St Marys Church Birdlip' is where, not what
    return 4 <= len(s) <= 140 and not RE_BAD_TITLE.match(s) and not RE_TYPE_WORD.match(s) \
        and not RE_NOISE_LINE.search(s) and not find_dates(s) and not RE_TIME.fullmatch(s) \
        and not RE_POSTCODE.search(s) and (allow_name or not looks_like_name(s)) \
        and len(re.findall(r"[A-Za-z]", s)) >= max(3, len(s) // 3) \
        and not re.search(r"\b(?:by|on|at|to|for|of|the|and|&|from|with)$", s, re.I) \
        and not re.fullmatch(r"programme\s*\d{4}(?:\s*[/–-]\s*\d{2,4})?", s, re.I) \
        and not re.fullmatch(r"(?:[A-Z][\w'’&.-]*\s+){0,4}(?:Hall|Centre|Center|Church|Museum|Library|Rooms?|Institute|School|Club|Chapel|Pavilion)", s) \
        and not re.match(r"^(?:on|at|in|venue|time|cost|price|speaker|by|doors|admission|entry|free|£)\b", s, re.I)


def venue_from(text: str) -> str:
    tm = RE_TIME.search(text or "")
    if tm:
        v = _venue_in(text[tm.end():tm.end() + 160])
        if v:
            return v
    return _venue_in(text)


def _venue_in(text: str) -> str:
    m = re.search(r"(?:@|\b(?i:at|in|venue:?|held at|meet at))[ \t]+((?:[A-Z][\w'’&.-]*[ \t]+){0,5}"
                  r"(?:Hall|Centre|Center|Church|Museum|Library|Rooms?|Institute|School|Club|House|Chapel|Pavilion|Theatre|Barn|Inn|Hotel|College|Gallery)\b"
                  r"(?:,?[ \t]+[A-Z][\w'’&.-]+(?:[ \t]+[A-Z][\w'’&.-]+){0,3}){0,2})", text or "")
    if not m:
        return ""
    v = re.split(r",?\s+(?:" + MONTH_RE + r")\b", m.group(1), flags=re.I)[0]
    return clean(v)


NOT_NAME_WORDS = {"about", "his", "her", "their", "our", "the", "and", "in", "on", "at", "for", "to", "with", "from",
                  "a", "an", "history", "story", "life", "times", "war", "house", "work", "talking", "tales", "day",
                  "night", "christmas", "party", "evening", "walk", "visit", "tour", "new", "old", "great", "lost",
                  "secret", "secrets", "early", "first", "last", "after", "before", "village", "town", "county",
                  "england", "english", "dorset", "devon", "cornwall", "kent", "sussex", "surrey", "wiltshire",
                  "somerset", "hampshire", "berkshire", "gloucestershire", "bristol", "oxfordshire", "buckinghamshire",
                  "hertfordshire", "bedfordshire", "essex", "london", "middlesex", "warwickshire", "northamptonshire",
                  "roman", "medieval", "victorian", "tudor"}


def looks_like_name(s: str) -> bool:
    s = clean(s).rstrip(",")
    parts = re.split(r"\s+(?:and|&)\s+", s)
    if len(parts) > 1:                           # 'Chris Brown and Chris Mills'
        return all(looks_like_name(p) for p in parts) if len(parts) <= 3 else False
    if any(w.lower().strip("’'.,") in NOT_NAME_WORDS for w in s.split()):
        return False
    return bool(re.fullmatch(NAME, s)) and _good_name(s) and s != s.upper()


def name_with_role(s: str) -> str:
    """'Robert Phillpot, ATCVA Outreach Officer' -> 'Robert Phillpot'"""
    m = re.match(r"^([^,]{4,40}),\s+\S", clean(s))
    return clean(m.group(1)) if m and looks_like_name(m.group(1)) else ""


# --------------------------------------------------------------------------
# Date finding
# --------------------------------------------------------------------------

@dataclass
class DateHit:
    start: int
    end: int
    date: dt.date
    end_date: Optional[dt.date] = None
    had_year: bool = True
    weekday_ok: Optional[bool] = None


def _year_for(month: int, day: int, weekday: Optional[int], hint_year: Optional[int]) -> tuple[int, Optional[bool]]:
    """Pick a year for a date given without one."""
    candidates = []
    base = [hint_year] if hint_year else []
    base += [TODAY.year - 1, TODAY.year, TODAY.year + 1, TODAY.year + 2]
    seen = set()
    for y in base:
        if y in seen:
            continue
        seen.add(y)
        try:
            d = dt.date(y, month, day)
        except ValueError:
            continue
        ok = (d.weekday() == weekday) if weekday is not None else None
        candidates.append((d, ok))
    if weekday is not None:
        good = [c for c in candidates if c[1]]
        if good:
            fut = [c for c in good if c[0] >= TODAY]
            pick = min(fut, key=lambda c: c[0]) if fut else max(good, key=lambda c: c[0])
            return pick[0].year, True
    if hint_year:
        try:
            hd = dt.date(hint_year, month, day)
            return hint_year, (hd.weekday() == weekday) if weekday is not None else None
        except ValueError:
            pass
    # No weekday to check: nearest date that is not more than ~2 months in the past
    for d, ok in sorted(candidates, key=lambda c: c[0]):
        if d >= TODAY - dt.timedelta(days=60):
            return d.year, ok
    return TODAY.year, None


def find_dates(text: str, hint_year: Optional[int] = None, markers: Optional[list] = None) -> list[DateHit]:
    hits: list[DateHit] = []
    taken: list[tuple[int, int]] = []
    mk = markers if markers is not None else season_markers(text)

    def hint(pos, month):
        return hint_at(mk, pos, month) or hint_year

    def free(a, b):
        return not any(a < t1 and b > t0 for t0, t1 in taken)

    def add(a, b, d, e=None, had_year=True, wk=None):
        if d and free(a, b):
            hits.append(DateHit(a, b, d, e, had_year, wk)); taken.append((a, b))

    for m in RE_RANGE_SAME_MONTH.finditer(text):
        d1, d2, mon, yr = int(m.group(1)), int(m.group(2)), MONTHS[m.group(3)[:3].lower()], m.group(4)
        y = int(yr) if yr else _year_for(mon, d1, None, hint(m.start(), mon))[0]
        try:
            add(m.start(), m.end(), dt.date(y, mon, d1), dt.date(y, mon, d2), bool(yr))
        except ValueError:
            pass
    for m in RE_DMY.finditer(text):
        wd = WEEKDAYS.get((m.group(1) or "").lower()[:5]) if m.group(1) else None
        if wd is None and m.group(1):
            wd = WEEKDAYS.get(m.group(1).lower()[:3])
        day, mon, yr = int(m.group(2)), MONTHS[m.group(3)[:3].lower()], m.group(4)
        if not 1 <= day <= 31:
            continue
        if yr:
            y, ok = int(yr), None
            y = y + 2000 if y < 100 else y
            try:
                ok = dt.date(y, mon, day).weekday() == wd if wd is not None else None
            except ValueError:
                continue
        else:
            y, ok = _year_for(mon, day, wd, hint(m.start(), mon))
        try:
            add(m.start(), m.end(), dt.date(y, mon, day), None, bool(yr), ok)
        except ValueError:
            pass
    for m in RE_MDY.finditer(text):
        wd = WEEKDAYS.get(m.group(1).lower()[:3]) if m.group(1) else None
        mon, day, yr = MONTHS[m.group(2)[:3].lower()], int(m.group(3)), m.group(4)
        if not 1 <= day <= 31:
            continue
        y, ok = (int(yr), None) if yr else _year_for(mon, day, wd, hint(m.start(), mon))
        try:
            add(m.start(), m.end(), dt.date(y, mon, day), None, bool(yr), ok)
        except ValueError:
            pass
    for m in RE_ISO.finditer(text):
        try:
            add(m.start(), m.end(), dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            pass
    for m in RE_NUM.finditer(text):
        if re.search(r"(?:until|till|to|–|-)\s*$", text[max(0, m.start() - 8):m.start()], re.I) and \
                RE_NUM.search(text[max(0, m.start() - 40):m.start()]):
            continue
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y = y + 2000 if y < 100 else y
        try:
            add(m.start(), m.end(), dt.date(y, mo, d))
        except ValueError:
            pass
    hits.sort(key=lambda h: h.start)
    return hits


def season_markers(text: str) -> list[tuple[int, int, Optional[int]]]:
    """Positions of 'Programme 2026/27', 'Autumn 2026', 'Spring 2027' style markers: (pos, year, second_year)."""
    out = []
    for m in RE_SEASON_YEAR.finditer(text or ""):
        if m.group(1):
            y1, y2 = int(m.group(1)), 2000 + int(m.group(3))
            if y2 == y1 + 1:                       # '2026/27' – not an ISO date like 2026-10-28
                out.append((m.start(), y1, y2))
        elif m.group(4):
            out.append((m.start(), int(m.group(4)), None))
        elif m.group(6):
            out.append((m.start(), int(m.group(6)), None))
    return out


def season_hint(text: str) -> Optional[int]:
    mk = season_markers(text[:4000] if text else "")
    return mk[0][1] if mk else None


def hint_at(markers: list[tuple[int, int, Optional[int]]], pos: int, month: int) -> Optional[int]:
    """Year suggested by the nearest marker before pos (a season heading above a list of dates)."""
    best = None
    for p, y1, y2 in markers:
        if p <= pos and pos - p < 6000:
            best = (y1, y2)
    if not best:
        return None
    y1, y2 = best
    if y2 and month <= 8:          # '2026/27' – Jan–Aug dates belong to the second year
        return y2
    return y1


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

class Fetcher:
    def __init__(self, delay: float = DELAY_PER_HOST, use_browser: bool = True):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-GB,en;q=0.8"})
        self.last: dict[str, float] = {}
        self.robots: dict[str, Optional[urllib.robotparser.RobotFileParser]] = {}
        self.delay = delay
        self.use_browser = use_browser
        self.bot_checked: set[str] = set()     # pages that answered with a bot check instead of the page

    def allowed(self, url: str) -> bool:
        host = urllib.parse.urlsplit(url).netloc
        if host not in self.robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = self.s.get(urllib.parse.urljoin(url, "/robots.txt"), timeout=10)
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                    self.robots[host] = rp
                else:
                    self.robots[host] = None
            except requests.RequestException:
                self.robots[host] = None
        rp = self.robots[host]
        return True if rp is None else rp.can_fetch(USER_AGENT, url) or rp.can_fetch("*", url)

    def get(self, url: str, binary: bool = False) -> Optional[bytes | str]:
        if not self.allowed(url):
            log.info("  robots.txt disallows %s", url)
            return None
        host = urllib.parse.urlsplit(url).netloc
        wait = self.delay - (time.time() - self.last.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        for attempt in range(2):
            try:
                r = self.s.get(url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
                self.last[host] = time.time()
                if r.status_code >= 400:
                    log.info("  HTTP %s for %s", r.status_code, url)
                    return None
                if not binary and is_bot_check(r.text, r.status_code):
                    log.info("  bot check (HTTP %s) for %s", r.status_code, url)
                    self.bot_checked.add(url)
                    return None
                if binary:
                    return r.content
                if not r.encoding or r.encoding.lower() == "iso-8859-1":
                    r.encoding = r.apparent_encoding or "utf-8"
                return r.text
            except requests.RequestException as e:
                if attempt == 1:
                    log.info("  failed %s: %s", url, e)
                    return None
                time.sleep(3)
        return None

    # -- Hidden browser, for pages that build their content with JavaScript -----
    browser_ok: bool = True        # False after a failed start, so we only warn once
    _pw = None
    _browser = None

    def get_rendered(self, url: str) -> Optional[str]:
        """Open the page in a hidden Chromium (Playwright) and return the HTML after scripts have run."""
        if not Fetcher.browser_ok:
            return None
        if not self.allowed(url):
            return None
        try:
            if Fetcher._browser is None:
                from playwright.sync_api import sync_playwright   # optional dependency
                if Fetcher._pw is None:
                    Fetcher._pw = sync_playwright().start()
                try:
                    Fetcher._browser = Fetcher._pw.chromium.launch()
                except Exception as e:
                    # Usually: Playwright is installed but its browser hasn't been downloaded on this computer.
                    # Shut Playwright down cleanly and carry on without the browser for this run.
                    Fetcher.close()
                    Fetcher._pw = Fetcher._browser = None
                    Fetcher.browser_ok = False
                    log.warning("  The hidden browser couldn't start, so pages that need one are skipped this run (%s).\n"
                                "  To fix it, run once:  py -m playwright install chromium", str(e).splitlines()[0][:160])
                    return None
            page = Fetcher._browser.new_page(user_agent=USER_AGENT, locale="en-GB")
            try:
                page.goto(url, timeout=45000, wait_until="domcontentloaded")
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass
                page.wait_for_timeout(1500)
                return page.content()
            finally:
                page.close()
        except ImportError:
            log.warning("  Playwright is not installed, so pages that need a browser are skipped. "
                        "Install it with:  py -m pip install playwright  then  py -m playwright install chromium")
            Fetcher.browser_ok = False
        except Exception as e:
            log.info("  browser failed on %s: %s", url, e)
        return None

    @classmethod
    def close(cls) -> None:
        try:
            if cls._browser:
                cls._browser.close()
            if cls._pw:
                cls._pw.stop()
        except Exception:
            pass


# A bot check served instead of the page: SiteGround's "sgcaptcha" redirect, Cloudflare's challenge and the like.
# Sites tend to show these to data-centre addresses (such as GitHub's), rarely to home connections.
BOT_CHECK = re.compile(r"sgcaptcha|/\.well-known/[a-z]*captcha|cf-chl|challenge-platform|just a moment\.\.\.|"
                       r"checking your browser|ray id|access denied|attention required", re.I)


def is_bot_check(html: str, status: int = 200) -> bool:
    return bool(html) and len(html) < 6000 and (status == 202 or bool(BOT_CHECK.search(html)))


def needs_browser(html: str) -> bool:
    """True when a page looks like it draws its content with JavaScript (Wix, Squarespace calendars, app shells)."""
    soup = BeautifulSoup(html, "lxml")
    text = visible_text(soup)
    if len(text) < 600:
        return True
    if re.search(r"static\.wixstatic\.com|wix-bolt|thunderbolt|_wixCssImports", html) and not re.search(r"\b20[2-3]\d\b", text):
        return True
    if re.search(r"please enable javascript|you need to enable javascript|requires javascript", text, re.I) and len(text) < 3000:
        return True
    return False


# --------------------------------------------------------------------------
# Extraction method 1 – JSON-LD
# --------------------------------------------------------------------------

def _walk_json(obj) -> Iterable[dict]:
    if isinstance(obj, dict):
        t = obj.get("@type")
        types = t if isinstance(t, list) else [t]
        if any(isinstance(x, str) and ("Event" in x) for x in types):
            yield obj
        for v in obj.values():
            yield from _walk_json(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_json(v)


def _iso_date(s) -> Optional[dt.date]:
    if not s or not isinstance(s, str):
        return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None
    except ValueError:
        return None


def _iso_time(s) -> str:
    m = re.search(r"T(\d{2}):(\d{2})", s or "")
    if not m or (m.group(1), m.group(2)) == ("00", "00"):      # midnight = an all-day item
        return ""
    return f"{m.group(1)}:{m.group(2)}"


def extract_jsonld(soup: BeautifulSoup, src: Source, page_url: str) -> list[Event]:
    out = []
    for tag in soup.find_all("script", type=re.compile("ld\\+json", re.I)):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except (json.JSONDecodeError, TypeError):
            continue
        for ev in _walk_json(data):
            d = _iso_date(ev.get("startDate"))
            name = clean(str(ev.get("name") or ""))
            if not d or not name:
                continue
            loc = ev.get("location") or {}
            if isinstance(loc, list):
                loc = loc[0] if loc else {}
            addr = loc.get("address") if isinstance(loc, dict) else None
            venue_parts = []
            postcode = ""
            if isinstance(loc, dict) and loc.get("name"):
                venue_parts.append(str(loc["name"]))
            if isinstance(addr, dict):
                for k in ("streetAddress", "addressLocality"):
                    if addr.get(k):
                        venue_parts.append(str(addr[k]))
                postcode = str(addr.get("postalCode") or "")
            elif isinstance(addr, str):
                venue_parts.append(addr)
            geo = loc.get("geo") if isinstance(loc, dict) else None
            perf = ev.get("performer")
            if isinstance(perf, list):
                perf = perf[0] if perf else None
            speaker = clean(str(perf.get("name"))) if isinstance(perf, dict) and perf.get("name") else ""
            att = str(ev.get("eventAttendanceMode") or "")
            mode = "Online" if "Online" in att else ("In person and streamed" if "Mixed" in att else "")
            # some calendar plugins mark every event "online"; a real venue and no mention of Zoom etc. means in person
            if mode == "Online" and (venue_parts or postcode or isinstance(geo, dict)) and \
                    str(loc.get("@type", "") if isinstance(loc, dict) else "") != "VirtualLocation" and \
                    not re.search(r"\bzoom\b|on ?line|webinar|virtual|livestream", (name + " " + str(ev.get("description") or "")).lower()):
                mode = "In Person"
            desc = clean(BeautifulSoup(str(ev.get("description") or ""), "lxml").get_text(" "))
            types = ev.get("@type"); types = types if isinstance(types, list) else [types]
            kind = "Exhibition" if any("Exhibition" in str(x) for x in types) else ""
            e = Event(org=src, date=d, title=name, end_date=_iso_date(ev.get("endDate")), event_type=kind,
                      start_time=_iso_time(ev.get("startDate")),
                      speaker=speaker or speaker_from(desc), description=desc[:400],
                      mode=mode, venue=clean(", ".join(venue_parts)),
                      postcode=postcode.upper() or find_postcode(" ".join(venue_parts) + " " + desc),
                      lat=str(geo.get("latitude", "")) if isinstance(geo, dict) else "",
                      lon=str(geo.get("longitude", "")) if isinstance(geo, dict) else "",
                      url=str(ev.get("url") or page_url), source_url=page_url, method="jsonld",
                      confidence=3, uid=str(ev.get("@id") or ""), context=f"JSON-LD Event on {page_url}")
            if e.end_date and e.end_date == e.date:
                e.end_date = None
            out.append(e)
    return out


# --------------------------------------------------------------------------
# Extraction method 2 – iCalendar
# --------------------------------------------------------------------------

def find_ical_links(soup: BeautifulSoup, page_url: str) -> list[str]:
    links = []
    listing = bool(re.search(r"event|calendar|what.?s|diary|programme|talks|meetings",
                             urllib.parse.urlsplit(page_url).path.lower()))
    for l in soup.find_all("link", rel=True):
        # a <link> in the page head is usually the whole site's feed – only trust it on an events listing
        if "text/calendar" in (l.get("type") or "") and listing:
            links.append(urllib.parse.urljoin(page_url, l.get("href")))
    for a in soup.find_all("a", href=True):
        h = a["href"]
        if re.search(r"\.ics(\?|$)|[?&]ical=1|/ical/?$|format=ical|webcal:", h, re.I):
            links.append(urllib.parse.urljoin(page_url, h.replace("webcal:", "https:")))
    # The Events Calendar (WordPress) always offers this site-wide feed. Only use it when the page is
    # itself an events listing: on a member/club page of a bigger site (e.g. one Old Cornwall Society's
    # page on the Kernow Goth site) the feed holds everybody's events, not just this society's.
    path = urllib.parse.urlsplit(page_url).path.lower()
    if soup.find(class_=re.compile(r"tribe-events|tribe_events")) and re.search(r"event|calendar|what.?s|diary", path):
        links.append(urllib.parse.urljoin(page_url, "/events/?ical=1"))
    links += google_calendar_feeds(soup)
    seen, out = set(), []
    for l in links:
        if l not in seen:
            seen.add(l); out.append(l)
    return out[:3]


def ical_unescape(v: str) -> str:
    """iCalendar text escapes: \\n newline, \\, \\; \\\\ (RFC 5545 3.3.11)."""
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v or "")


def google_calendar_feeds(soup: BeautifulSoup) -> list[str]:
    """A Google Calendar shown in the page (an embed, or a link to one) has a public .ics feed at a fixed address."""
    out = []
    for tag in soup.find_all(["iframe", "a"]):
        u = tag.get("src") or tag.get("href") or ""
        if "calendar.google.com/calendar" not in u:
            continue
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(html_lib.unescape(u)).query)
        for cal in q.get("src", []) + q.get("cid", []):
            cal = cal.strip()
            if cal and "@" not in cal and "." not in cal:      # a cid can be base64 of the address
                try:
                    import base64
                    cal = base64.b64decode(cal + "=" * (-len(cal) % 4)).decode("utf-8")
                except Exception:
                    continue
            if cal:
                out.append(f"https://calendar.google.com/calendar/ical/{urllib.parse.quote(cal, safe='')}/public/basic.ics")
    return out


def tribe_rest_url(soup: BeautifulSoup, page_url: str) -> Optional[str]:
    """The Events Calendar (WordPress) also offers its events as JSON, used when its .ics feed gives nothing."""
    if not soup.find(class_=re.compile(r"tribe-events|tribe_events")):
        return None
    if not re.search(r"event|calendar|what.?s|diary", urllib.parse.urlsplit(page_url).path.lower()):
        return None
    return urllib.parse.urljoin(page_url, f"/wp-json/tribe/events/v1/events?per_page=50&start_date={TODAY.isoformat()}")


def parse_tribe_json(text: str, src: Source, feed_url: str) -> list[Event]:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return []
    out = []
    for ev in (data.get("events") or []) if isinstance(data, dict) else []:
        start = str(ev.get("start_date") or "").replace(" ", "T")
        d, title = _iso_date(start), clean(html_lib.unescape(str(ev.get("title") or "")))
        if not d or not title:
            continue
        end = _iso_date(str(ev.get("end_date") or ""))
        v = ev.get("venue") if isinstance(ev.get("venue"), dict) else {}
        venue = clean(", ".join(str(v.get(k)) for k in ("venue", "address", "city") if v.get(k)))
        desc = clean(BeautifulSoup(str(ev.get("description") or ""), "lxml").get_text(" "))
        out.append(Event(org=src, date=d, title=title, end_date=end if end and end != d else None,
                         start_time="" if ev.get("all_day") else _iso_time(start), speaker=speaker_from(desc),
                         description=desc[:400], venue=venue,
                         postcode=str(v.get("zip") or "").upper().strip() or find_postcode(venue + " " + desc),
                         url=str(ev.get("url") or ""), source_url=feed_url, method="ical", confidence=3,
                         uid=f"tribe-{ev.get('id')}" if ev.get("id") else "", context=f"Events Calendar feed {feed_url}"))
    return out


def parse_ical(text: str, src: Source, feed_url: str) -> list[Event]:
    # unfold lines
    lines = []
    for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if ln[:1] in (" ", "\t") and lines:
            lines[-1] += ln[1:]
        else:
            lines.append(ln)
    out, cur = [], None
    for ln in lines:
        if ln.startswith("BEGIN:VEVENT"):
            cur = {}
        elif ln.startswith("END:VEVENT") and cur is not None:
            d = cur.get("DTSTART")
            if d and cur.get("SUMMARY"):
                date = _iso_date(f"{d[:4]}-{d[4:6]}-{d[6:8]}")
                end = cur.get("DTEND")
                end_date = _iso_date(f"{end[:4]}-{end[4:6]}-{end[6:8]}") if end else None
                if end_date and (end_date == date or (len(end) == 8 and end_date == date + dt.timedelta(days=1))):
                    end_date = None
                t = f"{d[9:11]}:{d[11:13]}" if "T" in d else ""
                desc = ical_unescape(cur.get("DESCRIPTION", ""))
                loc = ical_unescape(cur.get("LOCATION", ""))
                if date:
                    out.append(Event(org=src, date=date, end_date=end_date, title=clean(ical_unescape(cur["SUMMARY"])),
                                     start_time=t, speaker=speaker_from(desc), description=clean(desc)[:400],
                                     venue=clean(loc), postcode=find_postcode(loc + " " + desc),
                                     url=cur.get("URL", ""), source_url=feed_url, method="ical", confidence=3,
                                     uid=cur.get("UID", ""), context=f"iCal feed {feed_url}"))
            cur = None
        elif cur is not None and ":" in ln:
            k, v = ln.split(":", 1)
            k = k.split(";")[0].upper()
            cur[k] = v.strip()
    return out


# --------------------------------------------------------------------------
# Extraction method 3 – <time datetime> inside event containers
# --------------------------------------------------------------------------

def extract_time_tags(soup: BeautifulSoup, src: Source, page_url: str) -> list[Event]:
    out = []
    for t in soup.find_all("time", attrs={"datetime": True}):
        d = _iso_date(t["datetime"])
        if not d:
            continue
        box = t
        for _ in range(6):
            if box.parent is None or box.parent.name in ("body", "html"):
                break
            box = box.parent
            if box.name in ("article", "li") or re.search(r"event|tribe|mec-|calendar|programme|talk|item|card",
                                                           " ".join(box.get("class", []) or []), re.I):
                break
        text = clean(box.get_text("\n"))
        if RE_NEWSPOST.search(text[:200]) and not re.search(r"event|talk|lecture|meeting", text[:300], re.I):
            continue
        h = box.find(re.compile(r"^h[1-6]$")) or box.find("a", href=True)
        title = clean(h.get_text(" ")) if h else ""
        if not title or RE_BAD_TITLE.match(title):
            continue
        a = h if (h and h.name == "a") else box.find("a", href=True)
        url = urllib.parse.urljoin(page_url, a["href"]) if a else page_url
        out.append(Event(org=src, date=d, title=title, start_time=_iso_time(t["datetime"]) or parse_time(text),
                         speaker=speaker_from(text), venue=venue_from(text), postcode=find_postcode(text),
                         event_type=guess_type(title + " " + text[:200], ""), mode=guess_mode(text, ""),
                         access=guess_access(text, ""),
                         url=url, source_url=page_url, method="time-tag", confidence=2,
                         context=text[:200].replace("\n", " | ")))
    return out


# --------------------------------------------------------------------------
# Extraction method 3b – Next.js page data and repeated event cards
# --------------------------------------------------------------------------
# Some big sites build their events pages with Next.js and carry the events as JSON in a
# <script id="__NEXT_DATA__"> block (the National Trust's property pages, for one). That is the site's own
# data, as reliable as schema.org, so it counts as structured (method "jsonld").

_NEXT_DATE_KEYS = ("fromDate", "startDate", "start_date", "startDateTime", "start", "date", "eventDate")
_NEXT_END_KEYS = ("toDate", "endDate", "end_date", "finishDateTime", "end")


def _next_items(obj) -> Iterable[list]:
    """Lists of dicts that look like events: each has a title and a start date."""
    if isinstance(obj, list):
        evs = [x for x in obj if isinstance(x, dict) and isinstance(x.get("title") or x.get("name"), str)
               and any(_iso_date(x.get(k)) for k in _NEXT_DATE_KEYS if isinstance(x.get(k), str))]
        if len(evs) >= 2:
            yield evs
            return
        for x in obj:
            yield from _next_items(x)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _next_items(v)


def extract_next_data(soup: BeautifulSoup, src: Source, page_url: str) -> list[Event]:
    tag = soup.find("script", id="__NEXT_DATA__")
    if not tag:
        return []
    try:
        data = json.loads(tag.get_text())
    except ValueError:
        return []
    out = []
    for items in _next_items(data):
        for x in items:
            title = clean(x.get("title") or x.get("name") or "")
            nxt = ((x.get("_embedded") or {}).get("nextOccurrence") or {}) if isinstance(x.get("_embedded"), dict) else {}
            start = nxt.get("startDateTime") or next((x[k] for k in _NEXT_DATE_KEYS if isinstance(x.get(k), str)
                                                       and _iso_date(x[k])), "")
            d = _iso_date(start)
            if not title or not d:
                continue
            end = next((_iso_date(x[k]) for k in _NEXT_END_KEYS if isinstance(x.get(k), str) and _iso_date(x[k])), None)
            t = _iso_time(start) if "T" in str(start) else ""
            if t in ("00:00", "01:00"):         # placeholders, not real start times
                t = ""
            link = x.get("webpage") or x.get("url") or x.get("webpagePath") or x.get("path") or ""
            desc = clean(str(x.get("summary") or x.get("description") or ""))[:300]
            out.append(Event(org=src, date=d, end_date=end if end and end > d else None, title=title, start_time=t,
                             description=desc, event_type=guess_type(title + " " + desc, ""),
                             url=urllib.parse.urljoin(page_url, link) if isinstance(link, str) and link else page_url,
                             source_url=page_url, method="jsonld", confidence=3, uid=str(x.get("eventId") or x.get("id") or ""),
                             context="Next.js page data: " + title[:120]))
    return out


# Museum and archive sites often list events as repeated "cards": a heading, a date and a short summary in one
# box, sometimes with a category label (Talk, Tour, Exhibition). Read only when there are at least three cards
# of the same shape, so a single dated heading in an article isn't taken for an event list.
RE_CARD_CATEGORY = re.compile(r"\b(?:talks?|lectures?|tours?|walks?|visits?|conferences?|study days?|seminars?)\b", re.I)


def extract_cards(soup: BeautifulSoup, src: Source, page_url: str) -> list[Event]:
    found = []
    for h in soup.find_all(["h2", "h3", "h4"]):
        title = clean(h.get_text(" "))
        if not title or len(title) > 130 or RE_BAD_TITLE.match(title):
            continue
        box = h
        for _ in range(4):
            box = box.parent
            if box is None or box.name in ("body", "html", "main"):
                box = None
                break
            if len(box.find_all(h.name)) > 1:      # reached the list itself, not one card
                box = None
                break
            text = clean(box.get_text("\n"))
            rest = text.replace(title, " ")
            hits = find_dates(rest)
            if hits:
                hit = hits[0]
                # '17 Nov 2026 – 18 Apr 2027': a run of dates across months is one event's start and end
                if len(hits) > 1 and not hit.end_date and hits[1].date > hit.date and \
                        re.fullmatch(r"\s*(?:–|—|-|to|until)\s*", rest[hit.end:hits[1].start], re.I):
                    hit = DateHit(hit.start, hits[1].end, hit.date, hits[1].date, hit.had_year)
                found.append((box, h, title, hit, text))
                break
    groups: dict = defaultdict(list)
    for item in found:
        box = item[0]
        groups[(box.name, tuple((box.get("class") or [])[:1]))].append(item)
    out = []
    for items in groups.values():
        if len(items) < 3:
            continue
        for box, h, title, hit, text in items:
            cat_el, wrap = None, box
            for _ in range(3):        # the label can sit beside the details, on the card's picture
                cat_el = wrap.find(class_=re.compile(r"categor|tag|type|label|kicker|eyebrow", re.I))
                if cat_el or wrap.parent is None or len(wrap.parent.find_all(h.name)) > 1:
                    break
                wrap = wrap.parent
            category = clean(cat_el.get_text(" ")) if cat_el and len(cat_el.get_text(" ").split()) <= 4 else ""
            a = h.find("a", href=True) or (h.find_parent("a", href=True)) or box.find("a", href=True)
            p = box.find("p")
            e = Event(org=src, date=hit.date, end_date=hit.end_date, title=title, start_time=parse_time(text),
                      speaker=speaker_from(text), venue=venue_from(text), postcode=find_postcode(text),
                      description=clean(p.get_text(" "))[:300] if p else "",
                      event_type=guess_type(category or (title + " " + text[:200]), ""),
                      mode=guess_mode(text, ""), access=guess_access(text, ""),
                      url=urllib.parse.urljoin(page_url, a["href"]) if a else page_url, source_url=page_url,
                      method="card", confidence=2, year_assumed=not hit.had_year,
                      context=text[:200].replace("\n", " | "))
            if category:
                e.context = ("card category: " + category + " | " + e.context)[:240]
            out.append(e)
    return out


# --------------------------------------------------------------------------
# Extraction method 4 – plain text
# --------------------------------------------------------------------------

def visible_text(soup: BeautifulSoup) -> str:
    for t in soup(["script", "style", "noscript", "svg", "nav", "form", "iframe"]):
        t.decompose()
    for t in soup.find_all(["br", "p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "td", "th",
                            "section", "article", "blockquote", "dt", "dd", "header", "footer"]):
        t.insert_before("\n")
        t.insert_after("\n")
    text = soup.get_text()
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text


def _lines_around(text: str, pos: int, prev_end: int = 0, next_start: Optional[int] = None,
                  before: int = 450, after: int = 600) -> tuple[str, str, str]:
    """Return (text before the date, the date's own line, text after).

    The region is bounded by the previous and next dates on the page (so that one
    event's details are not read as another's) and by a character limit."""
    line_start = text.rfind("\n", 0, pos) + 1
    line_end = text.find("\n", pos)
    line_end = len(text) if line_end < 0 else line_end
    start = max(prev_end, pos - before, 0)
    end = min(next_start if next_start is not None else len(text), pos + after, len(text))
    end = max(end, line_end)
    return text[start:line_start], text[line_start:line_end], text[line_end:end]


def _candidate_title(lines: list[str], exclude: Iterable[str]) -> str:
    ex = {norm(x) for x in exclude if x}
    for ln in lines:
        s = clean(ln)
        if norm(s) in ex or RE_TIME.search(s) or not plausible_title(s):
            continue
        return s
    return ""


def _title_line(s: str) -> bool:
    """A line that could be a talk title (not a name, speaker credit, venue, time or heading)."""
    s = clean(s).strip("“”\"'‘’ ")
    if re.match(r"^(?:an?\s+)?(?:illustrated\s+)?(?:talk|lecture|presentation|walk|tour)s?\s+(?:by|from|with|led by)\b", s, re.I):
        return False                                                  # 'Talk by Nick Pollard' – a credit line
    s = split_title_speaker(re.sub(r"[“”\"'‘’]", "", s))[0]          # "'Pluckley' by Ed Adams" → Pluckley…
    if RE_TYPE_WORD.match(s):
        return False
    if re.search(r"\b(?:programme|program|upcoming|forthcoming|lectures|meetings|events|subject to change|"
                 r"diary|calendar|season|what'?s on|dates for)\b", s, re.I) and len(s.split()) <= 6:
        return False                                                  # a heading, not a talk
    if len(s.split()) == 1 and len(s) >= 4 and s[0].isupper():
        return True                                                   # one-word titles: 'Pluckley'
    head = re.split(r"\s*\(", s)[0]
    if looks_like_name(head) or looks_like_name(re.sub(r"^(?:Dr|Prof|Mr|Mrs|Ms|Rev)\.?\s+", "", head)):
        return False                                                  # 'Dr. Sam Edwards (Loughborough University)'
    if re.search(r"\b(?:are|is|will be|were) (?:held|run|open|free|welcome)|\btakes? place\b|\bstarts? at\b|"
                 r"\bdoors open\b|\bplease\b|\bwe\b|\byou\b", s, re.I):
        return False                                                  # a sentence of housekeeping
    return plausible_title(s) and not looks_like_name(s) and not name_with_role(s) and not RE_TIME.search(s) \
        and not re.match(r"^(?:an?\s+)?(?:illustrated\s+)?(?:talk|lecture|presentation|walk|tour)\s+(?:by|from|with)\b", s, re.I) \
        and not re.match(r"^(?:speaker|venue|location|where|time|cost)\b", s, re.I) \
        and not RE_SEASON_YEAR.search(s)


def detect_layout(text: str, hits: list) -> Optional[str]:
    """Programme lists come in two shapes:
         'after'  \u2013  Date / Title / Speaker      (the title follows its date)
         'before' \u2013  Title / Speaker / Date      (the title comes first)
    Reading a 'before' list as 'after' gives every talk the next one's title. The two ends of the list
    tell them apart: in a 'before' list there is a title above the first date and nothing after the last."""
    hits = [h for h in hits if within_window(h.date, h.end_date)]
    if len(hits) < 3:
        return None
    def bare(h):          # the date's line holds little besides the date (no title on the same line)
        ls, le = text.rfind("\n", 0, h.start) + 1, text.find("\n", h.end)
        rest = clean((text[ls:h.start] + " " + text[h.end:le if le >= 0 else len(text)]))
        rest = RE_TIME.sub(" ", rest)
        return len(re.sub(r"[\W\d_]+|\b(?:am|pm|at|on|mon|tue|wed|thu|fri|sat|sun)\w*\b", "", rest, flags=re.I)) < 8
    if sum(bare(h) for h in hits) < len(hits) * 0.7:
        return None
    def lines_between(a: int, b: int) -> list[str]:
        return [clean(l) for l in text[a:b].split("\n") if clean(l)]
    first, last = hits[0], hits[-1]
    above_first = lines_between(text.rfind("\n", 0, max(0, first.start - 400)) + 1, text.rfind("\n", 0, first.start))[-4:]
    le = text.find("\n", last.end)
    below_last = lines_between(le if le >= 0 else len(text), min(len(text), (le if le >= 0 else len(text)) + 400))[:4]
    # stop at the first line that is plainly page furniture
    cut = next((i for i, l in enumerate(below_last) if RE_NOISE_LINE.search(l) or RE_BAD_TITLE.match(l)), len(below_last))
    below_last = below_last[:cut]
    t_above = any(_title_line(l) for l in above_first[-3:])
    t_below = any(_title_line(l) for l in below_last[:3])
    # inner blocks: in a 'before' list each gap between dates holds the NEXT talk's title then its speaker
    if t_above and not t_below:
        return "before"
    if t_below and not t_above:
        return "after"
    return None


def extract_text_events(text: str, src: Source, page_url: str, method: str = "text") -> list[Event]:
    out: list[Event] = []
    text = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", (text or "").replace("\xa0", " "))
    text = re.sub(r"(20\d\d)(?=\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z])", r"\1 ", text)
    hits = find_dates(text)
    layout = (src.Layout or "").lower() or detect_layout(text, hits)
    used_titles: set[str] = set()
    for n, hit in enumerate(hits):
        if not within_window(hit.date, hit.end_date):
            continue
        prev_end = 0
        if n:
            pe = text.find("\n", hits[n - 1].end)
            prev_end = (pe if pe >= 0 else len(text)) if (pe < 0 or pe < hit.start) else hits[n - 1].end
        nxt = None
        if n + 1 < len(hits):
            ns = text.rfind("\n", 0, hits[n + 1].start) + 1
            nxt = ns if ns > hit.end else hits[n + 1].start
        before, line, after = _lines_around(text, hit.start, prev_end, nxt)
        if re.search(r"\bUTC\b|\bGMT\b|published time", line, re.I):
            continue
        if RE_NEWSPOST.search(line) or RE_NEWSPOST.search(before[-80:]) or RE_NEWSPOST.search(after[:150]):
            # "Posted on 3 March 2027" is almost always a blog date, not an event
            if not re.search(r"talk|lecture|meeting|event|exhibition|walk|visit|agm", line + after[:120], re.I):
                continue
        if re.search(r"opening (?:hours|times)|open every day|we aim to be open|last entry|aim to open|"
                     r"between \w+ \d{1,2}\w* \w+ and", before[-120:] + line, re.I):
            continue
        # Reports of past meetings ("We had a full house on 4th February...") are not events
        around = (before[-160:] + line + after[:120])
        if RE_PAST_TENSE.search(line) or (not hit.had_year and RE_PAST_TENSE.search(around)):
            continue
        # A date inside a long paragraph of prose with no event word is history, not a listing
        if len(line) > 220 and not RE_EVENT_WORD.search(line) and not RE_TIME.search(line):
            continue
        date_text = text[hit.start:hit.end]
        line_wo_date = clean(line.replace(date_text, " "))
        next_line = next((l for l in after.split("\n") if l.strip()), "")
        prev_lines = [l for l in before.split("\n") if l.strip()][::-1][:4]
        next_lines = [l for l in after.split("\n") if l.strip()][:5]
        title, speaker, how = "", "", ""
        next_cells = [c for ln in next_lines for c in ln.split("\t") if c.strip()]
        # Heading-above-date layouts: the last line before the next date is that event's heading
        heading_above = bool(prev_lines) and len(clean(prev_lines[0])) < 90 and \
            not re.search(r"[.!?][”\"’]?\s+[A-Z]", prev_lines[0]) and plausible_title(prev_lines[0]) and \
            not re.match(r"^(?:an?\s+)?(?:illustrated\s+)?(?:talk|lecture|presentation)\s+by\b", clean(prev_lines[0]), re.I)
        if heading_above and nxt is not None and len(next_cells) >= 1:
            next_cells = next_cells[:-1]
        tail = clean(before[-220:])
        if re.search(r"(?:\bon|\bdate:?|\bwhen:?)\s*$", tail, re.I):
            q = [x for x in quoted_in(tail) if plausible_title(x, allow_name=True)]
            if q:
                title, how = q[-1], "quoted"
                speaker = speaker_from(tail)
        # (a) a phrase such as 'a talk on X by Y' in the date's line or the next one
        for cand in (line_wo_date, next_line):
            m = RE_TITLE_PHRASE.search(cand)
            if m and plausible_title(m.group(1), allow_name=True):
                title, how = clean(m.group(1)), "phrase"
                break
        # (b) quoted title on the date's own line, then the next line, then nearby
        from_next = False
        if not title:
            for k, cand in enumerate((line_wo_date, next_line, "\n".join(next_lines[:3]),
                                      before[-200:] if len(next_lines) < 2 else "")):
                q = [x for x in quoted_in(cand) if plausible_title(x, allow_name=True)]
                if q:
                    title, how = max(q, key=len), "quoted"
                    from_next = k in (1, 2)
                    break
        # (c) segments of the date's line: 'Wed 28 Oct – Title – Speaker'
        raw_line = line.replace(date_text, " ", 1)
        segs = [clean(x) for x in re.split(r"\s+[–—|•·]\s+|\s{2,}|:\s+(?=[A-Z“\"‘'])|\t|\s+-\s+", raw_line) if clean(x)]
        segs = [x for x in segs if not RE_TIME.fullmatch(x) and not RE_TYPE_WORD.match(x)]
        for seg in segs:
            t, sp = split_title_speaker(seg)
            if sp and not speaker:
                speaker = sp
            nr = name_with_role(t)
            if (looks_like_name(t) or nr) and not speaker:
                speaker = nr or t.rstrip(",")
            elif not title and plausible_title(t) and not nr:
                title, how = t, "line"
        if not title:
            raw = [clean(x) for x in re.split(r"\s+[–—|•·]\s+|\s+-\s+|:\s+", line_wo_date) if clean(x)]
            tw = [x for x in raw if RE_TYPE_WORD.match(x) and x.lower() not in ("date", "time", "venue", "when", "where", "cost", "price", "location", "speaker", "title", "details", "programme")]
            if tw and not any(plausible_title(x) for x in raw):
                title, how = (tw[0].upper() if tw[0].lower() == "agm" else tw[0].capitalize()), "line"
        if not title:
            # 'date / Title / A talk by Name' – the line before the 'talk by' line is the title,
            # even when it looks like a name ('Mr Gayden's Smock')
            for k, ln in enumerate(next_lines[:4]):
                if find_dates(ln):
                    break
                mby = re.match(r"^(?:an?\s+)?(?:illustrated\s+)?(?:talk|lecture|presentation|walk|tour)\s+(?:by|from|with|led by)\s+" + NAME, clean(ln), re.I)
                if mby and k >= 1:
                    cand = clean(next_lines[k - 1])
                    if 4 <= len(cand) <= 140 and not RE_TIME.search(cand) and not RE_BAD_TITLE.match(cand):
                        title, how, from_next = cand, "talk-by", True
                        speaker = speaker or tidy_name(mby.group(1))
                    break
        if not title:
            # table layouts: date / title / speaker (or date / speaker / title) on successive lines
            cands = []
            for ln in next_cells[:6]:
                if find_dates(ln):
                    break
                t, sp = split_title_speaker(ln)
                if sp and not speaker:
                    speaker = sp
                nr = name_with_role(t)
                if looks_like_name(t) or nr:
                    if not speaker:
                        speaker = nr or t.rstrip(",")
                elif plausible_title(t) and not RE_TIME.search(t):
                    cands.append(t)
            # prefer a line that starts with a capital and is not shouted in capitals
            good = [c for c in cands if c[0].isupper() and c != c.upper()] or [c for c in cands if c[0].isupper()] or cands
            if good:
                title, how, from_next = good[0], "next-line", True
        if not speaker:
            for ln in next_lines[:3]:
                if find_dates(ln):
                    break
                if looks_like_name(clean(ln).rstrip(",")) and norm(clean(ln)) != norm(title):
                    speaker = clean(ln).rstrip(",")
                    break
        if from_next and not speaker:
            for ln in next_lines[1:4]:
                if find_dates(ln):
                    break
                if looks_like_name(ln):
                    speaker = clean(ln)
                    break
                m = re.match(r"^(?:an?\s+)?(?:illustrated\s+)?(?:talk|lecture|presentation|walk|tour)\s+(?:by|from|with|led by)\s+" + NAME, clean(ln), re.I)
                if m and _good_name(tidy_name(m.group(1))):
                    speaker = tidy_name(m.group(1))
                    break
        # A 'Title / Speaker / Date' list: the title is in the block above the date, not below it
        if layout == "before" and how not in ("line", "phrase") and not (how == "quoted" and not from_next):
            blk = [clean(l) for l in before.split("\n")[1:] if clean(l)]
            cands = [l for l in blk if _title_line(l)]
            if cands:
                # the title nearest the date – above it may be the page heading or the previous talk's blurb
                title, how, from_next = cands[-1], "next-line", False
                spk = ""
                for l in blk[len(blk) - 1 - blk[::-1].index(cands[-1]) + 1:]:
                    t2, sp2 = split_title_speaker(l)
                    nm = speaker_from(l) or name_with_role(l) or (clean(l).rstrip(",") if looks_like_name(l) else "")
                    if nm:
                        spk = nm
                        break
                speaker = spk or (speaker if speaker and speaker in "\n".join(blk) else "")
        # (d) a heading just before the date, or a line just after it
        if not title:
            title = _candidate_title(prev_lines, [speaker]) or _candidate_title(next_lines, [speaker])
            how = "nearby" if title else ""
        if not title:
            continue
        title = re.sub(r"\s+", " ", title)
        # strip list numbering ('3. ', '- ') but not a number that is part of the title ('1000 Years of…')
        title = re.sub(r"^(?:\d{1,2}[.)]\s+|[.,;:)\-–—\s]+|\((?:mon|tue|wed|thu|fri|sat|sun)[^)]*\)\s*)", "", title, flags=re.I).strip()
        title = re.sub(r"^(?:talks?|lectures?|events?|exhibitions?|meetings?)\b\s*(?:[:\-–]\s*|(?=[A-Z“\"‘']))", "", title, flags=re.I).strip()
        # 'Conversations with Art Join us for a lively...' – a heading run into its blurb
        title = re.split(r"\s+(?=(?:Join us|Discover|Come along|Come and|This (?:tour|session|talk|exhibition|event)|In this|Did the|Step |Treat |Book now)\b)", title)[0].strip()
        m = re.match(r"^(?:our|the)\s+(.{4,60}?)\s+(?:will|is|are|takes?|has|have)\b", title, re.I)
        if m:
            title = m.group(1)[0].upper() + m.group(1)[1:]
            conf_pen = 1
        else:
            conf_pen = 0
        if re.fullmatch(r"(?i:annual general meeting)", title):
            title = "AGM"
        if speaker:
            title = re.sub(r"[\s,]+(?:by|with)\s+" + re.escape(speaker) + r"\.?$", "", title).strip()
        title = title.rstrip(" .,:;-–")
        if len(title) < 4 or (looks_like_name(title) and how not in ("quoted", "phrase", "talk-by")):
            continue
        local = line + "\n" + after[:300]
        near = line + "\n" + (next_line if not find_dates(next_line) else "")
        speaker = speaker or speaker_from(near)
        pc = find_postcode(local)
        venue = venue_from(local)
        if venue:
            title = re.sub(r"\s*(?:@|\bat)\s+" + re.escape(venue) + r".*$", "", title).strip() or title
        conf = 1
        conf += 1 if how in ("phrase", "quoted", "line", "next-line", "talk-by") else 0
        conf += 1 if RE_TIME.search(local[:300]) else 0
        if hit.weekday_ok is False:
            conf -= 2            # the weekday given does not match the date we worked out
        if len(title) > 90:
            conf -= 1
        conf -= conf_pen
        if norm(title) in used_titles and how == "nearby":
            continue
        used_titles.add(norm(title))
        e = Event(org=src, date=hit.date, end_date=hit.end_date, title=title,
                  start_time=parse_time(local), speaker=speaker,
                  event_type=guess_type(title + " " + line_wo_date + " " + next_line, ""),
                  mode=guess_mode(local, ""), access=guess_access(local, ""),
                  venue=venue, postcode=pc, url=page_url, source_url=page_url, method=method, confidence=conf,
                  year_assumed=not hit.had_year,
                  context=clean(before[-120:] + " " + line + " " + after[:220]).replace("\n", " | ")[:300])
        out.append(e)
    return out


def extract_pdf_text(data: bytes) -> str:
    if not pypdf:
        return ""
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        return "\n\n".join((p.extract_text() or "") for p in reader.pages[:12])
    except Exception as e:  # pragma: no cover
        log.info("  could not read PDF: %s", e)
        return ""


# --------------------------------------------------------------------------
# Per-source driver
# --------------------------------------------------------------------------

def _prefix_of(a: str, b: str) -> bool:
    """'Daughters of Devon' and 'Daughters of Devon – the wives, sisters…' are one talk."""
    a, b = sorted((a, b), key=len)
    return len(a) >= 8 and b.startswith(a)


RE_BLURB = re.compile(r"^(?i:an?|join us|join|come and|enjoy|discover|explore)\s+[a-z]")    # next word in lower case: a sentence


def is_blurb_of(blurb: "Event", main: "Event") -> bool:
    """'Visit to the London Mithraeum' with 'A visit to the ruins of the Roman Temple of Mithras…' under it on the same
    day of the same page: the second line is the event's description, not a second event. Text and PDF readings only."""
    if blurb.method not in ("text", "pdf") or main.method not in ("text", "pdf") or blurb.url != main.url:
        return False
    if blurb.start_time and main.start_time and blurb.start_time != main.start_time:
        return False
    return bool(RE_BLURB.match(blurb.title)) and len(blurb.title.split()) >= 6 and len(blurb.title) > len(main.title)


def dedupe(events: list[Event]) -> list[Event]:
    """Within one source: same day + similar title → keep the richest."""
    kept: list[Event] = []
    for e in sorted(events, key=lambda x: (-x.confidence, -len(x.speaker), -len(x.start_time))):
        dup = False
        for i, k in enumerate(kept):
            if k.date == e.date and (is_blurb_of(e, k) or is_blurb_of(k, e)):
                main, blurb = (k, e) if is_blurb_of(e, k) else (e, k)
                if not main.description:
                    main.description = blurb.title
                for f in ("speaker", "start_time", "postcode", "venue", "end_date"):
                    if not getattr(main, f) and getattr(blurb, f):
                        setattr(main, f, getattr(blurb, f))
                kept[i] = main
                dup = True
                break
            if k.date == e.date and (k.url == e.url and k.method == e.method == "jsonld" or
                                     difflib.SequenceMatcher(None, norm_title(k.title), norm_title(e.title)).ratio() > 0.6 or
                                     _prefix_of(norm_title(k.title), norm_title(e.title)) or
                                     (k.start_time and k.start_time == e.start_time and k.org is e.org
                                      and e.method in ("text", "pdf") and k.method in ("text", "pdf"))):
                # fill gaps
                for f in ("speaker", "start_time", "postcode", "venue", "description", "end_date"):
                    if not getattr(k, f) and getattr(e, f):
                        setattr(k, f, getattr(e, f))
                dup = True
                break
        if not dup:
            kept.append(e)
    return kept


GENERIC_NAME_WORDS = set("""old cornwall cornish society societies history historical local district and the of
group association heritage museum museums branch friends trust archaeological archaeology archive archives
civic research centre center club area community village parish town city county records record study
industrial natural family people project collection collections st saint upon on in at for with""".split())


def name_keys(org: str) -> list[str]:
    """Distinctive words of an organisation's name – 'Truro Old Cornwall Society' → ['truro']."""
    words = re.findall(r"[a-z]+", org.lower().replace("&", " "))
    keys = [w for w in words if w not in GENERIC_NAME_WORDS and len(w) > 2]
    # 'East Woodhay' → 'woodhay' first: 'east' on its own would match half the events in Kent
    vague = {"east", "west", "north", "south", "upper", "lower", "great", "little", "new", "royal", "mid"}
    return [k for k in keys if k not in vague] + [k for k in keys if k in vague]


def dedupe_across(per_source: list) -> int:
    """The same event (same day, near-identical title) found under several organisations usually comes from a
    shared page or calendar – a federation's calendar, a heritage forum, a joint website. Give it to the
    organisation(s) whose name appears in the event's own words; if none does, keep it only once.
    Returns how many duplicates were removed."""
    groups: dict = defaultdict(list)
    for si, (src, evs, notes) in enumerate(per_source):
        for e in evs:
            groups[(e.date, norm_title(e.title)[:40])].append((si, e))
    drop: set = set()
    for (_, _), items in groups.items():
        orgs = {si for si, _ in items}
        if len(orgs) < 2:
            continue
        def mentions(si, e):
            hay = " ".join([e.title, e.speaker, e.venue, e.description, e.context]).lower()
            keys = name_keys(per_source[si][0].Organisation)
            return bool(keys) and re.search(r"\b" + re.escape(keys[0]) + r"\b", hay) is not None
        winners = {si for si, e in items if mentions(si, e)}
        if not winners:
            # nobody named: it belongs to the aggregator (federation, forum) – the organisation with the most events
            winners = {max(orgs, key=lambda si: len(per_source[si][1]))}
        for si, e in items:
            if si not in winners:
                drop.add(id(e))
    removed = 0
    for i, (src, evs, notes) in enumerate(per_source):
        keep = [e for e in evs if id(e) not in drop]
        if len(keep) != len(evs):
            notes.append(f"{len(evs) - len(keep)} events left out as they belong to another organisation on a shared page")
            removed += len(evs) - len(keep)
            per_source[i] = (src, keep, notes)
    return removed


def page_links(soup: BeautifulSoup, page_url: str) -> list[tuple[str, str]]:
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        u = urllib.parse.urljoin(page_url, a["href"].split("#")[0])
        t = clean(a.get_text(" "))
        if not u.startswith("http") or u in seen or not t or len(t) < 3:
            continue
        seen.add(u); out.append((t, u))
    return out


def ai_events(items: list[dict], text: str, src: Source, page_url: str, method: str = "ai") -> list[Event]:
    """Turn the AI's answer into Events, checking each one against the page."""
    out = []
    for it in items:
        try:
            d = dt.date.fromisoformat(str(it.get("date", ""))[:10])
        except ValueError:
            continue
        end = None
        if it.get("end_date"):
            try:
                end = dt.date.fromisoformat(str(it["end_date"])[:10])
            except ValueError:
                end = None
        title = clean(str(it.get("title") or ""))
        if not title:
            continue
        if it.get("history_event") is False:      # crafts, concerts, car shows, café openings… on museum and village pages
            continue
        quote = str(it.get("quote") or "")
        dtext = str(it.get("date_text") or "")
        ok = ai_reader.quote_found(quote, text) or ai_reader.quote_found(title, text)
        notes = []
        if not ok:
            notes.append("AI's quote not found on the page – check the event is real")
        # the date as written must be on the page and agree with the date given (catches a date from the wrong line)
        elif not dtext or not ai_reader.quote_found(dtext, text, min_len=3):
            notes.append("the date as written wasn't found on the page – check the date")
        elif not re.search(rf"(?<!\d)0?{d.day}(?!\d)", dtext) and not re.search(r"(?i)\b(today|tomorrow|every|each|first|second|third|fourth|last)\b", dtext):
            notes.append("date on the page doesn't match – check the date")
        st = parse_time(str(it.get("start_time") or ""))
        pc = find_postcode(str(it.get("postcode") or "")) or find_postcode(str(it.get("venue") or ""))
        etype = str(it.get("event_type") or "")
        # only exhibitions, conferences and courses really run over several days; a talk given an end date
        # (or one months away) has been misread, and would otherwise stay "running" on the map
        if end and (end - d).days > (366 if etype in ("Exhibition", "Workshop / course") else 6):
            end = None
        if end and etype not in ("Exhibition", "Conference / study day", "Workshop / course", "Fieldwork", "Visit / outing"):
            end = None
        ev = Event(org=src, date=d, title=title, end_date=end if end and end > d else None, start_time=st,
                   speaker=clean(str(it.get("speaker") or "")), description=clean(str(it.get("description") or ""))[:400],
                   event_type=str(it.get("event_type") or ""), mode=str(it.get("attend") or ""),
                   access=str(it.get("access") or ""), venue=clean(str(it.get("venue") or "")), postcode=pc,
                   url=str(it.get("url") or ""), source_url=page_url, method=method,
                   confidence=3 if (ok and not notes) else (2 if ok else 1),
                   year_assumed=not bool(it.get("year_stated")), notes=notes,
                   context=(dtext + " – " + quote) if dtext and dtext not in quote else quote)
        if it.get("details_from_site"):
            ev.notes.append("venue/time taken from the society's general meeting details")
        if ev.url and not ev.url.startswith("http"):
            ev.url = ""
        out.append(ev)
    return out


SITE_WORDS = re.compile(r"\b(about|meetings?|where we meet|venue|join|membership|visit(?:ing)? us|contact|programme info|our talks)\b", re.I)
SITE_CHARS = 7000


def site_context(src: Source, fetcher: Fetcher, events_urls: list[str]) -> str:
    """General information from the society's home page (and its 'about'/'meetings' page): where and when it
    usually meets, admission, membership. Given to the AI so events pages that leave those out still get them."""
    home = (src.Organisation_URL or "").strip()
    if not home:
        return ""
    parts, done = [], set(u.rstrip("/") for u in events_urls)
    html = fetcher.get(home) if home.rstrip("/") not in done else None
    soup = BeautifulSoup(html, "lxml") if html else None
    if soup is not None:
        parts.append(f"[Home page {home}]\n" + visible_text(soup)[:4000])
        for a in soup.find_all("a", href=True):
            label = clean(a.get_text(" "))
            target = urllib.parse.urljoin(home, a["href"].split("#")[0])
            if target.rstrip("/") in done or not same_host(target, home) or target.lower().endswith(".pdf"):
                continue
            if SITE_WORDS.search(label) and not FOLLOW_WORDS.search(label) or re.search(r"/(about|meetings?|membership|join|contact)/?$", target, re.I):
                page = fetcher.get(target)
                if page:
                    parts.append(f"[{label or 'About'} page {target}]\n" + visible_text(BeautifulSoup(page, "lxml"))[:3000])
                break
    return "\n\n".join(parts)[:SITE_CHARS]


def read_with_ai(text: str, soup, src: Source, url: str, notes: list[str], method: str = "ai", site: str = "") -> Optional[list[Event]]:
    """AI reading of one page; None means 'use the ordinary rules instead'."""
    global AI
    if AI is None:
        return None
    try:
        res = AI.read(src, url, text, page_links(soup, url) if soup is not None else [], TODAY, site)
    except ai_reader.AIKeyError as e:
        log.error("%s – carrying on without AI reading", e)
        AI = None
        return None
    if res is None:
        return None
    items, note = res
    evs = ai_events(items, text, src, url, method)
    # Cross-check against the old rules: if they see clearly more forthcoming dated items than the AI returned,
    # the quick model probably stopped short – ask the stronger model to read the page again.
    try:
        rule_n = len({x.date for x in extract_text_events(text, src, url, method="pdf" if method == "ai-pdf" else "text")
                      if x.confidence >= 2 and within_window(x.date, x.end_date)})
    except Exception:
        rule_n = 0
    ai_n = len({x.date for x in evs if within_window(x.date, x.end_date)})
    if rule_n >= 2 and ai_n < rule_n * 0.6 and AI is not None and AI.strong_model:
        try:
            res2 = AI.read(src, url, text, page_links(soup, url) if soup is not None else [], TODAY, site, model=AI.strong_model)
        except ai_reader.AIKeyError:
            res2 = None
        if res2 is not None:
            AI.rereads += 1
            evs2 = ai_events(res2[0], text, src, url, method)
            if len({x.date for x in evs2 if within_window(x.date, x.end_date)}) > ai_n:
                evs, note = evs2, res2[1]
                notes.append(f"{url}: re-read with {AI.strong_model}")
    if note:
        notes.append(f"AI: {note}")
    if not evs and rule_n >= 1:
        # A small model sometimes says a page lists events and then returns none. Don't let an empty answer
        # hide what the ordinary rules can see: use their reading instead.
        notes.append(f"{url}: the AI found nothing but the rules found {rule_n} dated item(s), so the rules' reading was used")
        return None
    return evs


def scrape_source(src: Source, fetcher: Fetcher) -> tuple[list[Event], list[str]]:
    notes: list[str] = []
    found: list[Event] = []
    queue = src.event_urls()
    start_urls = list(queue)
    visited: set[str] = set()
    pdfs_done = 0
    pages = 0
    used_browser = False
    have_feed = False        # once the society's own calendar feed has given events, it overrides reading pages
    site_ctx = None          # fetched the first time a page goes to the AI
    def site() -> str:
        nonlocal site_ctx
        if site_ctx is None:
            try:
                site_ctx = site_context(src, fetcher, src.event_urls()) if AI is not None else ""
            except Exception as e:  # never let this stop the scrape
                log.info("  couldn't read the home page: %s", e)
                site_ctx = ""
        return site_ctx
    while queue and pages < MAX_PAGES_PER_SOURCE and not have_feed:
        url = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        pages += 1
        if url.lower().endswith(".pdf"):
            if pdfs_done >= MAX_PDFS_PER_SOURCE or have_feed:
                continue
            pdfs_done += 1
            data = fetcher.get(url, binary=True)
            if data:
                txt = extract_pdf_text(data)
                evs = read_with_ai(txt, None, src, url, notes, method="ai-pdf", site=site() if AI is not None else "")
                if evs is None:
                    evs = extract_text_events(txt, src, url, method="pdf")
                evs = [e for e in evs if within_window(e.date, e.end_date)]
                notes.append(f"PDF {url}: {len(evs)} dated items")
                found += evs
            continue
        read = src.Read.lower()
        html = None if read == "browser" else fetcher.get(url)
        if url in getattr(fetcher, "bot_checked", ()):
            # Don't try to get past it: report it, and keep this society's existing events.
            notes.append(f"{url}: blocked by the site's bot protection – check by hand")
            continue
        # If the site refused the normal request (an error such as 403, or no answer), try the hidden browser,
        # which some sites accept when they block simple requests.
        refused = read != "browser" and not html and fetcher.use_browser
        if read == "browser" or refused or (html and fetcher.use_browser and needs_browser(html)):
            r_html = fetcher.get_rendered(url)
            if r_html:
                # Only count the browser as needed if it actually revealed more of the page
                before = len(visible_text(BeautifulSoup(html, "lxml"))) if html else 0
                after = len(visible_text(BeautifulSoup(r_html, "lxml")))
                if read == "browser" or refused or after > before * 1.3 + 200:
                    html = r_html
                    used_browser = True
                    if refused:
                        notes.append(f"{url}: refused the normal request, so it was read in the hidden browser")
        if not html:
            notes.append(f"could not read {url}")
            continue
        if is_bot_check(html) or (len(html) < 4000 and re.search(r"cloudflare|enable javascript", html, re.I)):
            notes.append(f"{url}: blocked by the site's bot protection – check by hand")
            continue
        soup = BeautifulSoup(html, "lxml")
        got: list[Event] = []
        got += extract_jsonld(soup, src, url)
        got += extract_next_data(soup, src, url)
        for feed in find_ical_links(soup, url):
            if feed in visited:
                continue
            visited.add(feed)
            txt = fetcher.get(feed)
            if txt and "BEGIN:VEVENT" in txt:
                got += parse_ical(txt, src, feed)
        rest = tribe_rest_url(soup, url)
        if rest and not any(e.method == "ical" for e in got) and rest not in visited:
            visited.add(rest)
            txt = fetcher.get(rest)
            got += parse_tribe_json(txt, src, rest) if txt else []
        if any(e.method == "ical" and within_window(e.date, e.end_date) for e in got):
            if not have_feed:
                notes.append(f"{url}: calendar feed found, so other pages of this society are not read")
            have_feed = True
        structured = bool(got) or have_feed
        if not got:
            got += extract_time_tags(soup, src, url)
            structured = len(got) >= 2          # a page with several marked-up dates is reliable too
        if not got:
            # repeated event cards (heading, date and summary in one box): trusted only when at least three are
            # forthcoming, otherwise they're probably news items and the page is read as usual
            cards = [e for e in extract_cards(soup, src, url) if within_window(e.date, e.end_date)]
            if len(cards) >= 3:
                got, structured = cards, True
        # When the page publishes proper event data, trust it and skip plain reading,
        # which on such pages mostly picks up menus, filters and calendar widgets.
        if not structured and src.Read.lower() != "structured":
            text = visible_text(BeautifulSoup(html, "lxml"))
            ai_got = read_with_ai(text, soup, src, url, notes, site=site() if AI is not None else "")
            got += ai_got if ai_got is not None else extract_text_events(text, src, url)
        got = [e for e in got if within_window(e.date, e.end_date)]
        notes.append(f"{url}: {len(got)} dated items")
        found += got
        # Follow likely programme/events links on the same site when this page gave little
        if not have_feed and len([e for e in got if e.confidence >= 2]) < 2:
            scope = link_scope(start_urls[0]) if start_urls else None
            for a in soup.find_all("a", href=True):
                label = (a.get_text(" ") + " " + a["href"]).strip()
                target = urllib.parse.urljoin(url, a["href"].split("#")[0])
                if not target.startswith("http") or target in visited or not same_host(target, url):
                    continue
                if scope and not urllib.parse.urlsplit(target).path.startswith(scope):
                    continue          # stay inside the branch's own section of the parent body's site
                if re.search(r"/(?:sso|account|basket|cart|checkout)\b|log-?in|sign-?in|redirect_to=", target, re.I):
                    continue
                if target.lower().endswith(".pdf"):
                    fname = urllib.parse.unquote(target.rsplit("/", 1)[-1])
                    if PDF_WORDS.search(label) and target not in queue and not PDF_SKIP.search(label + " " + fname) \
                            and not old_year_in(label) and not old_year_in(fname):
                        queue.append(target)
                elif FOLLOW_WORDS.search(label) and target not in queue \
                        and not re.search(r"past|archive|previous|\d{4}/\d{2}/\d{2}|[?&](?:jsf|tax|filter|action~)|/action~", target, re.I) \
                        and not old_year_in(label):
                    queue.append(target)
    # tidy first, then judge: polishing can turn 'A talk by X' into 'A talk', which must be judged as such
    found = [e for e in (polish(e) for e in found) if keep_event(e)]
    blocked = any("bot protection" in n for n in notes)
    src.how = how_published(found, used_browser, blocked, notes)
    sdays = {e.date for e in found if e.method in ("jsonld", "ical")}
    found = [e for e in found if not (e.method in ("text", "pdf", "time-tag", "card", "ai", "ai-pdf") and e.date in sdays)]
    if have_feed:      # the society's own calendar feed overrides what was read from its pages
        found = [e for e in found if e.method in ("ical", "jsonld")]
    found = dedupe(found)
    # A tour or drop-in repeated every week would swamp the map: keep the next four of each
    seen_titles: dict = defaultdict(int)
    kept = []
    for e in sorted(found, key=lambda x: x.date):
        k = norm_title(e.title)
        seen_titles[k] += 1
        if seen_titles[k] <= 4:
            kept.append(e)
    if len(kept) < len(found):
        notes.append(f"{len(found) - len(kept)} later repeats of regular events left out")
    found = kept
    return found, notes


def how_published(found: list, used_browser: bool, blocked: bool, notes: list[str]) -> str:
    """One-line description of how a site publishes its events, for the report and sources_status.csv."""
    if blocked and not found:
        return "Blocked by bot protection – check by hand"
    if not found:
        if any(n.startswith("could not read") for n in notes) and not any("dated items" in n for n in notes):
            return "Page could not be read"
        return "No forthcoming events found"
    kinds = defaultdict(int)
    for e in found:
        kinds[e.method] += 1
    names = {"jsonld": "built-in event data", "ical": "calendar feed", "time-tag": "marked-up dates",
             "text": "hand-written page", "pdf": "PDF programme", "ai": "hand-written page, read by AI",
             "ai-pdf": "PDF programme, read by AI"}
    main_kind = max(kinds, key=kinds.get)
    out = names.get(main_kind, main_kind)
    others = [names.get(k, k) for k in kinds if k != main_kind]
    if others:
        out += " (+ " + ", ".join(others) + ")"
    if used_browser:
        out += ", needs browser"
    return out[0].upper() + out[1:]


def polish(e: Event) -> Event:
    """Final tidying that applies whichever method found the event."""
    e.title = clean(e.title)
    e.title = re.sub(r"^[•·▪●◦►▶*]+\s*", "", e.title)          # '• Alveston lights up' – a bullet from a list
    e.title = re.sub(r"\s*\((?:please note|note)[^)]*\)", "", e.title, flags=re.I).strip()
    e.title = e.title.strip("“”\"'‘’ ")
    # 'Purbeck Society Talk: “Local Marine Archaeology' – the society's name and the kind of event go; the type is kept
    m = re.match(r"^(?:the\s+)?[\w&'’.\- ]{0,50}?\b(?:society|group|association|club|trust|museum)\s+"
                 r"(talk|lecture|outing|visit|walk|meeting|event|excursion)s?\s*[:–-]\s*(?=\S)", e.title, re.I)
    if m:
        e.title = e.title[m.end():].strip("“”\"'‘’ ")
    e.title = re.sub(r"^\d{1,2}[.:]\d{2}\s*(?:[ap]m)?(?:\s*for\s*\d{1,2}[.:]\d{2}\s*(?:[ap]m)?)?\s*(?:20\d\d\s+)?[,–-]\s*|"
                     r"^\d{1,2}[.:]\d{2}\s*[ap]m\s+(?:20\d\d\s+)?(?=[A-Z])", "", e.title, flags=re.I).strip()
    # 'Title to be confirmed', 'Subject and speaker, arranged by…' – the meeting is real, the topic isn't out yet
    if re.match(r"^(?:title|subject|topic|details|speaker|programme)\b.{0,30}\b(?:to be (?:confirmed|announced|arranged)|tba|tbc|arranged by)\b",
                e.title, re.I):
        e.title = "Meeting – topic to be announced"
    # Programmes typed in capitals read badly on the map: 'THE WORK OF THE CWGC' → 'The Work of the CWGC'
    if len(e.title) > 8 and e.title.upper() == e.title and re.search(r"[A-Z]{3}", e.title):
        small = {"a", "an", "and", "the", "of", "in", "on", "at", "to", "for", "by", "or", "with", "from"}
        acronyms = {"WWI", "WWII", "WW1", "WW2", "RAF", "RN", "NHS", "BBC", "UK", "USA", "US", "HMS", "RNLI", "GWR",
                    "LSWR", "AGM", "II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII", "NT", "MP", "OBE", "MBE"}
        def fix(i, w):
            core = re.sub(r"[^\w]", "", w)
            if core in acronyms or (2 <= len(core) <= 5 and not re.search(r"[AEIOUY]", core)):
                return w
            if i and w.lower() in small and not words[i - 1].endswith((":", "–", "-", "?", "!")):
                return w.lower()
            return w[:1] + w[1:].lower() if w[:1].isalpha() else w[:2] + w[2:].lower()
        words = e.title.split()
        e.title = " ".join(fix(i, w) for i, w in enumerate(words))
    if e.speaker and e.speaker.upper() == e.speaker and len(e.speaker) > 4:
        e.speaker = " ".join(w.capitalize() for w in e.speaker.split())
    if not e.speaker:
        t, sp = split_title_speaker(e.title)
        if sp:
            e.title, e.speaker = t, sp
    # 'Armour of the Fifteenth Century – A Live Talk with' → drop the dangling tail
    e.title = re.sub(r"\s+[-–]\s+[^-–]{0,30}\b(?:with|by|from)$", "", e.title).strip()
    # 'A talk by Steven White of MOLA' with no subject: keep it, titled by its speaker
    if e.speaker and re.fullmatch(r"(?:an? )?(?:online |zoom |illustrated )?(?:talk|lecture|presentation)", e.title, re.I):
        e.title = f"Talk by {e.speaker}"
    if e.speaker and (RE_BAD_TITLE.match(e.speaker) or not _good_name(e.speaker) or _is_org_name(e.speaker, e.org.Organisation)):
        e.speaker = ""
    # Times such as 02:30 are almost always a 2.30pm talk entered without am/pm
    m = re.fullmatch(r"(\d{2}):(\d{2})", e.start_time or "")
    if m and 1 <= int(m.group(1)) <= 6:
        e.start_time = f"{int(m.group(1)) + 12:02d}:{m.group(2)}"
        e.notes.append("time on the page looked like am; read as pm")
    if not e.event_type:
        e.event_type = guess_type(e.title, "")
    return e


def old_year_in(s: str) -> bool:
    """A link such as 'Talks Programme 2024' or /2025-programme/ points at a past season."""
    years = [int(y) for y in re.findall(r"(?<!\d)(20[12]\d)(?!\d)", s or "")]
    return bool(years) and max(years) < TODAY.year


def _is_org_name(text: str, org: str) -> bool:
    """'Sandwich History Society' as a title under Sandwich Local History Society is a heading, not a talk."""
    t = set(re.findall(r"[a-z]+", (text or "").lower())) - {"the", "and", "of"}
    o = set(re.findall(r"[a-z]+", (org or "").lower())) | {"society", "history", "local", "group"}
    return bool(t) and t <= o


# Titles that the text rules pick up from page furniture rather than events (built from the second full
# trial's results). Only applied to events read by the rules (text, pdf, time-tag): feeds and the AI are trusted more.
RE_JUNK_TITLE = re.compile(
    # navigation, page furniture and site notices
    r"older entries|newer entries|^click |\bclick on\b|^browse |view (?:past )?(?:details|events)|^past events?(?: archive)?$|"
    r"^(?:coming|indoor|future|recent|external) (?:events|meetings)|news (?:and|&) events|^events\s*[—–-]|^home\s*›|"
    r"follow us on|website (?:created|designed)|^\(c\)|©|\bmfp image\b|^\d+ events? found|^no items$|leave feedback|"
    r"to have an event included|^clubs (?:&|and) societies$|^meet us|^welcome to |^serving the |^where is it\??$|^recent even$|^download\b|booking form|^(?:annual )?membership\b|^join us$|^(?:he|she|they|we|you) (?:is|are|was|were|will|has|have)\b|^this is\b|^see (?:also\b|\w+[’']s talk)|\bprogramme\s*[-–]|\bprepare calendar$|"
    # placeholders
    r"^information to be added|^to be (?:advised|announced|confirmed)$|^further (?:details|information)\b|save the date|"
    r"date for your diary|^the talk: \d|"
    # admin, contact details and things that aren't events
    r"account number|sort code|\b0\d{3,4} ?\d{6}\b|bin collection|youth club|parish meeting|planning application|in planning\b|^•? ?\d+/\d+/[A-Z]+|"
    r"price of tickets|^status:|^cancelled|no further bookings|now sold out|^added by public demand|staff training|"
    r"trustee meeting|^ec meeting|payments will|^to receive |van parking|"
    # a whole programme or page heading rather than one event
    r"^(?:the )?(?:\w+ )?(?:\d{4} )?(?:season of )?(?:programme|talks|calendar|events)(?: (?:and|&) visits)?(?: \d{4})?$|"
    r"(?:programme|talks|calendar|newsbrief)\b.*\b20\d\d\b(?!.*\b(?:talk|lecture) on)|\b20\d\d\b.*\b(?:programme|calendar)$|"
    r"calendar (?:of|for) (?:forthcoming|the week)|^planned visits|^(?:spring|summer|autumn|winter) talks$|"
    r"^(?:[A-Z] ){4,}|"
    # sentences from the page rather than titles
    r"^(?:enjoy|explore|take a|learn |go back|celebrate|wishing|everyone is|all (?:society )?members|walks will|following the|"
    r"they will|the walk starts|guided tours will|maybe you|further information|open to all|for anyone|a look at how|"
    r"as well as|the property was|her talk will|the talk looks|everyone welcome)\b.{25,}|"
    # fragments: trailing ellipsis or a word that can't end a title, unbalanced brackets, leading time
    r"^.{60,}(?:…|\.\.\.)$|\b(?:and|of|the|their|by|see|with|for|to|from|as)\.?$|\bby (?:dr|prof|mr|mrs|ms)\.?$|^[^(]*\)$|^[^)]*\([^)]*$|^@|"
    r"^\d{1,2}(?:[.:]\d{2})? ?[ap]\.?m\b(?!,\s*(?-i:[A-Z]))|"
    r"^\b$",          # (placeholder: keeps the pattern above well formed)
    re.I)
# another organisation's name rather than an event (only for new readings: an old row titled with a speaker's
# organisation, such as "Cornwall Wildlife Trust", is usually a real talk with a poor title)
RE_ORG_TITLE = re.compile(
    r"^(?!.*\b(?:of|at|to|around|tour|visit|behind|meets?|talk|by)\b)(?!.+\sthe\s)(?:[\w&'’.-]+ ){0,5}"
    r"(?:society|group|trust|association|club|branch|museum|centre|center|archive|ocs|ambulance|singers|"
    r"scout group|network)$", re.I)
RULE_METHODS = ("text", "pdf", "time-tag", "card")
RE_CHRISTMAS = re.compile(r"\b(?:christmas|xmas|carols?|festive|yule)\b", re.I)
RE_RECURRING = re.compile(r"open days?|festival|\bfair\b|programme|program\b|calendar|diary|season|christmas|"
                          r"\bshow\b|week(?:end)?\b|trips?\b|talks\b", re.I)


def title_problem(title: str, date: dt.date, strict: bool = True) -> str:
    """Why a title read by the rules can't be a real event on this date, or "" if it looks fine.
    strict is for new readings; old rows carried over are judged a little more gently."""
    t = title or ""
    if RE_JUNK_TITLE.search(t) or RE_BAD_TITLE.match(t) or (strict and RE_ORG_TITLE.search(t)):
        return "title looks like page text, not an event"
    if len(t) > (130 if strict else 220):
        return "title too long to be an event title"
    # a recent past year on its own, as in "Heritage Open Days 2024" dated 2027 or "Programme 2026" in 2027.
    # Not a year in a range ("1939 to 2013"), a length ("2000 years") or "rescheduled from October 2026".
    years = [int(m.group(1)) for m in re.finditer(r"(?<![\d/–-])(?<!to )(?<!from )(?<!since )(20\d\d)(?![\d/–-])(?! years?)", t)
             if not re.search(r"(?:from|rescheduled|postponed)\s+(?:\w+\s+)?$", t[:m.start()], re.I)]
    years = [y for y in years if date and date.year - 5 <= y < date.year]
    if years and RE_RECURRING.search(t) and not re.search(rf"\b{date.year}\b", t):
        return f"title names an earlier year ({max(years)}) than the event's date"
    if date and RE_CHRISTMAS.search(t) and date.month not in (11, 12, 1):
        return "Christmas event on a date outside the Christmas season"
    return ""


def keep_event(e: Event) -> bool:
    src = e.org
    if e.confidence <= 0:
        return False
    if e.method in ("text", "pdf") and (e.title[:1].islower() or len(e.title.split()) < 2):
        return False
    # A hand-written date more than ~13 months off, whose year the page never states, is nearly always an
    # old programme whose weekday happens to fit a future year (e.g. 'Wednesday 12th April' under 'Visits 2023').
    if e.method in ("text", "pdf") and e.date > TODAY + dt.timedelta(days=400) and str(e.date.year) not in e.context:
        return False
    if RE_BAD_TITLE.match(e.title or ""):
        return False
    if e.method in RULE_METHODS and title_problem(e.title, e.date):
        return False
    if _is_org_name(e.title, src.Organisation):
        return False
    hay = f"{e.title} {e.description} {e.context} {e.venue}"
    # For AI-read pages, topic words ("history|talk") are left to the AI, which already picks the society's own
    # events; an Include written with capitals (place names on a shared page, e.g. "Dorset|Wessex") still applies.
    if src.Include and not re.search(src.Include, hay, re.I) and not (
            e.method in ("ai", "ai-pdf") and src.Include == src.Include.lower()):
        return False
    # Museums, venues and archives list everything they do; from their pages keep only events whose own
    # title says talk / tour / history, unless the site published proper event data.
    # (The AI is told to make this choice itself, so its events are not filtered again.)
    # A card's own category label ("Talk", "Tours") counts as the title saying so.
    card_cat = e.context.split(" | ", 1)[0] if e.method == "card" and e.context.startswith("card category:") else ""
    if src.Kind.lower() == "museum" and e.method not in ("jsonld", "ical", "ai", "ai-pdf") and not RE_HISTORY_TITLE.search(e.title) \
            and not RE_CARD_CATEGORY.search(card_cat):
        return False
    if src.Exclude and re.search(src.Exclude, e.title + " " + e.description, re.I):
        return False
    if not src.Include and DEFAULT_EXCLUDE.search(e.title if e.method in ("ai", "ai-pdf") else e.title + " " + e.description):
        return False
    return True


# --------------------------------------------------------------------------
# Geocoding (postcodes.io – free, no key)
# --------------------------------------------------------------------------

# Straight line from NE Gloucestershire (52.130, -1.790) to Mersea Island, Essex (51.790, 0.995)
REGION_BOUNDARY = "south"   # "south" keeps places south of the Southern History Society's line; "" = no limit


def south_of_boundary(lat: float, lon: float) -> bool:
    if REGION_BOUNDARY != "south":
        return True
    max_lat = 52.130 - 0.12208 * (lon + 1.790)
    return lat <= max_lat + 0.02


COUNTY_BOX = {  # lat_min, lat_max, lon_min, lon_max – generous outlines (historic county + unitary areas)
    "Cornwall": (49.85, 50.95, -6.5, -4.15), "Isles of Scilly": (49.85, 50.0, -6.5, -6.2), "Devon": (50.2, 51.25, -4.7, -2.85),
    "Dorset": (50.5, 51.1, -3.0, -1.65), "Somerset": (50.8, 51.55, -3.85, -2.2),
    "Wiltshire": (50.9, 51.75, -2.4, -1.45), "Gloucestershire": (51.35, 52.15, -2.75, -1.6),
    "Hampshire": (50.7, 51.4, -1.97, -0.7), "Isle of Wight": (50.55, 50.8, -1.6, -1.05),
    "Berkshire": (51.3, 51.72, -1.75, -0.5), "Surrey": (51.05, 51.5, -0.9, 0.1),
    "Kent": (50.9, 51.5, -0.05, 1.45), "Sussex": (50.7, 51.2, -0.98, 0.9),
    "Bristol": (51.40, 51.55, -2.72, -2.50),
    "Oxfordshire": (51.45, 52.17, -1.72, -0.87),
    "Buckinghamshire": (51.48, 52.20, -1.15, -0.45),
    "Greater London": (51.28, 51.70, -0.52, 0.34),
    "Hertfordshire": (51.60, 52.08, -0.75, 0.16),
    "Bedfordshire": (51.80, 52.32, -0.70, -0.14),
    "Essex": (51.45, 52.09, -0.05, 1.30),
    "Warwickshire": (51.95, 52.35, -1.95, -1.20),
    "Northamptonshire": (51.97, 52.35, -1.35, -0.65),
    "Jersey": (49.15, 49.29, -2.27, -1.98),
    "Guernsey": (49.38, 49.76, -2.72, -2.10),     # Bailiwick of Guernsey: Guernsey, Alderney, Sark, Herm
}

# postcodes.io has the Channel Islands' postcodes but no coordinates for them, and its place search
# confuses St Helier with the London suburb. So the islands use this table instead: the centre of each
# postcode district, and the main parishes and places.
CI_DISTRICTS = {
    "JE1": (49.1860, -2.1060, "St Helier"), "JE2": (49.1900, -2.0750, "St Helier"),
    "JE3": (49.2050, -2.1750, "St Lawrence"), "JE4": (49.1860, -2.1060, "St Helier"),
    "JE5": (49.1860, -2.1060, "St Helier"),
    "GY1": (49.4560, -2.5370, "St Peter Port"), "GY2": (49.4800, -2.5300, "St Sampson"),
    "GY3": (49.4900, -2.5350, "Vale"), "GY4": (49.4330, -2.5500, "St Martin"),
    "GY5": (49.4700, -2.5900, "Castel"), "GY6": (49.4500, -2.6400, "St Pierre du Bois"),
    "GY7": (49.4430, -2.6450, "St Saviour"), "GY8": (49.4300, -2.6000, "Forest"),
    "GY9": (49.7140, -2.1980, "Alderney"), "GY10": (49.4300, -2.3600, "Sark"),
}
CI_PLACES = {
    "Jersey": {"st helier": (49.1860, -2.1060), "gorey": (49.1990, -2.0210), "st aubin": (49.1890, -2.1680),
               "st brelade": (49.1850, -2.2000), "st ouen": (49.2330, -2.2120), "st mary": (49.2380, -2.1610),
               "st john": (49.2440, -2.1350), "trinity": (49.2370, -2.0900), "st martin": (49.2150, -2.0500),
               "grouville": (49.1800, -2.0350), "st clement": (49.1700, -2.0750), "st saviour": (49.1950, -2.0900),
               "st lawrence": (49.2080, -2.1400), "st peter": (49.2050, -2.1900), "jersey": (49.2100, -2.1300)},
    "Guernsey": {"st peter port": (49.4560, -2.5370), "st sampson": (49.4800, -2.5300), "vale": (49.4950, -2.5300),
                 "castel": (49.4650, -2.5850), "st martin": (49.4330, -2.5500), "st andrew": (49.4450, -2.5650),
                 "st saviour": (49.4430, -2.6300), "st pierre du bois": (49.4450, -2.6450), "torteval": (49.4300, -2.6600),
                 "forest": (49.4300, -2.6000), "alderney": (49.7140, -2.1980), "st anne": (49.7140, -2.1980),
                 "sark": (49.4300, -2.3600), "herm": (49.4700, -2.4500), "guernsey": (49.4580, -2.5800)},
}


def ci_postcode(pc: str) -> Optional[dict]:
    m = re.match(r"^(JE\d|GY\d{1,2})\s", pc or "")
    d = CI_DISTRICTS.get(m.group(1)) if m else None
    return {"lat": d[0], "lon": d[1], "town": d[2], "district": ""} if d else None


def in_county(lat: float, lon: float, county: str) -> bool:
    if not south_of_boundary(lat, lon):
        return False
    b = COUNTY_BOX.get(county)
    if not b:      # unknown county: at least somewhere in the catchment area (Channel Islands and Scilly included)
        return 49.1 <= lat <= 52.15 and -6.5 <= lon <= 1.5
    return b[0] <= lat <= b[1] and b[2] <= lon <= b[3]


class Geocoder:
    def __init__(self, cache_path: str, enabled: bool = True):
        self.path = cache_path
        self.enabled = enabled
        try:
            with open(cache_path, encoding="utf-8") as f:
                self.cache = json.load(f)
        except (OSError, json.JSONDecodeError):
            self.cache = {}

    def lookup(self, postcodes: Iterable[str]) -> None:
        todo = sorted({p for p in postcodes if p and p not in self.cache})
        for p in [p for p in todo if ci_postcode(p)]:     # Channel Islands: from the table above
            self.cache[p] = ci_postcode(p)
        todo = [p for p in todo if p not in self.cache]
        if not todo or not self.enabled:
            return
        for i in range(0, len(todo), 100):
            batch = todo[i:i + 100]
            try:
                r = requests.post("https://api.postcodes.io/postcodes", json={"postcodes": batch},
                                  timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
                r.raise_for_status()
                for item in r.json().get("result", []):
                    q, res = item.get("query"), item.get("result")
                    if res and res.get("latitude") is not None and res.get("longitude") is not None:
                        town = res.get("parish") or res.get("admin_ward") or ""
                        if re.search(r"unparished", town or "", re.I):
                            town = res.get("admin_ward") or ""
                        self.cache[q] = {"lat": round(res["latitude"], 5), "lon": round(res["longitude"], 5),
                                         "town": town, "district": res.get("admin_district", "")}
                    else:
                        self.cache[q] = None
            except (requests.RequestException, ValueError) as e:
                log.warning("postcodes.io failed: %s", e)
                return
        # terminated postcodes still have coordinates
        for p in [p for p in todo if self.cache.get(p) is None]:
            try:
                r = requests.get(f"https://api.postcodes.io/terminated_postcodes/{urllib.parse.quote(p)}",
                                 timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
                if r.status_code == 200 and r.json().get("result"):
                    res = r.json()["result"]
                    self.cache[p] = {"lat": round(res["latitude"], 5), "lon": round(res["longitude"], 5), "town": "",
                                     "district": ""}
            except (requests.RequestException, ValueError):
                pass
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.cache, f, indent=1, sort_keys=True)
        except OSError:
            pass

    def get(self, postcode: str) -> Optional[dict]:
        return self.cache.get(postcode) if postcode else None

    # -- Town-level fallback, for events with no postcode --------------------------------
    def lookup_places(self, towns: Iterable[tuple[str, str]]) -> None:
        """Find a town's centre via postcodes.io's place-name search (Ordnance Survey Open Names)."""
        todo = sorted({(t, c) for t, c in towns if t and (f"place:{t}|{c}" not in self.cache or (
            self.cache[f"place:{t}|{c}"] and not self.place(t, c)))})
        if not todo or not self.enabled:
            return
        not_place = {"royal", "historic", "south", "west", "east", "north", "new", "old", "upper", "lower", "great",
                     "little", "friends", "council", "past", "landscape", "remembering", "sussex", "surrey", "kent",
                     "wiltshire", "somerset", "dorset", "devon", "cornwall", "hampshire", "berkshire", "gloucestershire",
                     "bristol radical", "oxfordshire", "buckinghamshire", "hertfordshire", "bedfordshire", "essex",
                     "london", "middlesex", "warwickshire", "northamptonshire"}
        for town, county in [tc for tc in todo if tc[1] in CI_PLACES]:   # Channel Islands: from the table
            places = CI_PLACES[county]
            t = re.sub(r"[.’']", "", town.lower()).replace("saint ", "st ")
            hit = next((k for k in sorted(places, key=len, reverse=True) if k in t), None) or county.lower()
            lat, lon = places[hit]
            self.cache[f"place:{town}|{county}"] = {"lat": lat, "lon": lon, "town": hit.title().replace("St ", "St "),
                                                    "district": county}
        todo = [tc for tc in todo if tc[1] not in CI_PLACES]
        for town, county in todo:
            key = f"place:{town}|{county}"
            # 'Fowey Harbour' → try 'Fowey Harbour' then 'Fowey'; 'Sandbanks, Poole' → 'Sandbanks', 'Poole'
            names = []
            for part in [town] + [p.strip() for p in town.split(",") if p.strip()]:
                words = part.split()
                for n in range(len(words), 0, -1):
                    cand = " ".join(words[:n])
                    if cand.lower() not in not_place and cand not in names and len(cand) > 2:
                        names.append(cand)
            found = None
            for name in names[:4]:
                found = self._place_query(name, county)
                if found is False:
                    return
                if found:
                    break
            self.cache[key] = found or None
            time.sleep(0.2)
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(self.cache, f, indent=1, sort_keys=True)
        except OSError:
            pass

    def _place_query(self, town: str, county: str):
        """One postcodes.io place search. Returns a dict, None (no good match) or False (service unreachable)."""
        if True:
            try:
                r = requests.get("https://api.postcodes.io/places", params={"q": town, "limit": 20},
                                 timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT})
                res = (r.json().get("result") or []) if r.status_code == 200 else []
            except (requests.RequestException, ValueError) as e:
                log.warning("postcodes.io place search failed: %s", e)
                return False
            def pn(s):   # 'Bradford-on-Avon', 'St. Ives' and 'Bradford on Avon', 'St Ives' compare equal
                return re.sub(r"\s+", " ", re.sub(r"[-.’']", " ", (s or "").lower())).strip()
            want = pn(town)
            def score(p):
                s = 0
                if pn(p.get("name_1")) == want:
                    s += 4
                if county and county.lower() in " ".join(str(p.get(k) or "") for k in
                                                          ("county_unitary", "region", "district_borough")).lower():
                    s += 3
                # must lie inside the society's county – rules out the many namesakes elsewhere
                if in_county(p.get("latitude", 0), p.get("longitude", 0), county):
                    s += 2
                s += {"City": 1.5, "Town": 1.5, "Village": 1, "Suburban Area": 0.5, "Hamlet": 0.5}.get(p.get("local_type"), 0)
                return s
            res = [p for p in res if p.get("latitude") and in_county(p["latitude"], p["longitude"], county)]
            best = max(res, key=score) if res else None
            ok = best and pn(best.get("name_1")) == want and score(best) >= 6
            return ({"lat": round(best["latitude"], 5), "lon": round(best["longitude"], 5),
                     "town": best.get("name_1", town), "district": best.get("district_borough") or ""}
                    if ok else None)

    def place(self, town: str, county: str) -> Optional[dict]:
        p = self.cache.get(f"place:{town}|{county}") if town else None
        # ignore anything an older version of the program cached outside the county
        return p if p and in_county(p["lat"], p["lon"], county) else None


# --------------------------------------------------------------------------
# CSV merge
# --------------------------------------------------------------------------

def load_sources(path: str) -> list[Source]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
        if not r.get("Organisation"):
            continue
        out.append(Source(**{k: r.get(k, "") for k in SOURCE_COLUMNS}))
    return out


def _iso_day(v: str) -> str:
    """Excel re-saves dates as 27/10/2026, 27/10/26 or 2026/10/27 – turn them back into 2026-10-27."""
    v = (v or "").strip()
    if not v or re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return v
    m = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2}|\d{4})(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?", v)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y += 2000 if y < 100 else 0
        try:
            return dt.date(y, mo, d).isoformat()
        except ValueError:
            return v
    m = re.fullmatch(r"(\d{4})[/.](\d{1,2})[/.](\d{1,2})", v)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return v
    return v


def _hhmm(v: str) -> str:
    """'19:30:00' or '7:30 PM' (Excel) back to '19:30'."""
    v = (v or "").strip()
    if not v or re.fullmatch(r"\d{2}:\d{2}", v):
        return v
    t = parse_time(v)
    return t or v


def load_events_csv(path: str) -> list[dict]:
    if not os.path.exists(path):
        log.warning("%s not found – a new file will be started", path)
        return []
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    rows = [dict(r) for r in csv.DictReader(io.StringIO(text, newline=""))]
    fixed = 0
    for r in rows:
        for col in ("Event_date", "End_date"):
            if r.get(col) and _iso_day(r[col]) != r[col]:
                r[col] = _iso_day(r[col]); fixed += 1
        if r.get("Start_time") and _hhmm(r["Start_time"]) != r["Start_time"]:
            r["Start_time"] = _hhmm(r["Start_time"]); fixed += 1
    past = sum(1 for r in rows if _row_past(r))
    log.info("%s: %d events (%d already past)%s", os.path.basename(path), len(rows), past,
             f"; {fixed} dates/times put back into the standard form (the file had been saved by Excel)" if fixed else "")
    return rows


def write_csv(path: str, rows: list[dict], columns: list[str]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in columns})


def source_type(method: str) -> str:
    return METHOD_TO_SOURCE.get((method or "").lower(), "page")


def source_rank(st: str) -> int:
    return SOURCE_RANK.get((st or "").lower(), 1)


def make_event_id(region: str, org: str, date: str, title: str, uid: str = "") -> str:
    """A stable ID: the same event from the same organisation always gets the same ID. When the feed gives its
    own UID that is used, so an event keeps its ID even if it is moved to another day or renamed.
    Once given, an ID is stored in events.csv and kept by the row whatever better source later updates it."""
    key = f"uid|{norm(org)}|{uid.strip()}" if uid.strip() else f"{norm(region)}|{norm(org)}|{date}|{norm_title(title)[:60]}"
    return "ev-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def reject_bad_carried_over(rows: list[dict]) -> int:
    """Rows carried over from OriginalScraper were never judged by the newer title checks. Judge the unchecked,
    forthcoming ones now. A failed row is kept in events.csv but marked Rejected, so it leaves the public files
    and the map; clearing the note brings it back."""
    n = 0
    for r in rows:
        if r.get("Source_type") != "carried-over" or not unreviewed(r):
            continue
        try:
            d = dt.date.fromisoformat(r.get("Event_date", ""))
        except ValueError:
            continue
        if (r.get("End_date") or r.get("Event_date", "")) < TODAY.isoformat():
            continue
        title = r.get("Event_title", "")
        # tidy what OriginalScraper cut short: "History of Tea (30 minute" -> "History of Tea"
        tidy = re.sub(r"\s*\([^)]*$", "", title).rstrip(" ….").strip() or title
        if tidy != title and not title_problem(tidy, d, strict=False):
            r["Event_title"] = tidy
            continue
        why = title_problem(title, d, strict=False)
        if why:
            r["Still_to_confirm"] = f"Rejected (automatic, {TODAY.isoformat()}): {why}"
            r["Shown_on_map"] = "No"
            n += 1
    MERGE_STATS["set_aside"] = n
    return n


def ensure_provenance(rows: list[dict], region: str = "") -> int:
    """Give rows from older files (OriginalScraper) an Event_ID and the source fields. Returns how many changed."""
    n, seen = 0, set()
    for r in rows:
        changed = False
        if not r.get("Event_ID"):
            r["Event_ID"] = make_event_id(r.get("Region") or region, r.get("Organisation", ""), r.get("Event_date", ""),
                                          r.get("Event_title", ""), r.get("Source_UID", ""))
            changed = True
        base, k = r["Event_ID"], 2
        while r["Event_ID"] in seen:          # two rows that would get the same ID: number the later ones
            r["Event_ID"] = f"{base}-{k}"; k += 1; changed = True
        seen.add(r["Event_ID"])
        if not r.get("Source_type"):
            r["Source_type"] = "carried-over"; r["Source_method"] = r.get("Source_method") or "OriginalScraper"; changed = True
        if not r.get("Region") and region:
            r["Region"] = region; changed = True
        n += changed
    return n


def to_row(e: Event, geo: Geocoder, new_id: int) -> dict:
    src = e.org
    pc = e.postcode or src.Default_postcode
    g = geo.get(pc)
    lat, lon = (e.lat, e.lon) if (e.lat and e.lon) else ((str(g["lat"]), str(g["lon"])) if g else ("", ""))
    by_town = False
    if not (lat and lon) and e.mode != "Online" and src.Mode != "Online":
        p = geo.place(src.Default_town, src.County)
        if p:
            lat, lon, by_town = str(p["lat"]), str(p["lon"]), p.get("town") or src.Default_town
    venue = e.venue or (src.Default_venue if (not e.postcode or e.postcode == src.Default_postcode) else "")
    town = src.Default_town if (not e.postcode or e.postcode == src.Default_postcode) else (g["town"] if g else "")
    # How far to trust it: proper event data > a society's own programme page > museum/news/village pages
    kind = (src.Kind or "programme").lower()
    if e.method in ("jsonld", "ical"):
        rel = "high"
    elif e.method in ("ai", "ai-pdf"):
        # AI-read: high when its quote was found on the page with the date in it and the year was stated
        rel = "high" if e.confidence >= 3 and not e.year_assumed else ("medium" if e.confidence >= 2 else "low")
    elif kind in ("museum", "news", "village") or e.confidence < 2:
        rel = "low"
    else:
        rel = "medium"
    e.reliability = rel
    flags = [f"New – check (scraped {TODAY.isoformat()}; reliability {rel})"]
    if e.confidence < 2 and e.method not in ("ai", "ai-pdf"):
        flags.append("low confidence")
    if e.year_assumed:
        flags.append("year assumed (page gave none)")
    flags += e.notes
    if by_town:
        flags.append(f"no postcode – pinned at the centre of {by_town} (approximate)")
    elif not pc:
        flags.append("no postcode found; not shown on map until one is added")
    elif not g:
        flags.append("postcode not recognised")
    if not e.start_time and not src.Default_time and (e.event_type or src.Default_type) != "Exhibition":
        flags.append("time not found")
    if not e.speaker and (e.event_type or src.Default_type or "Talk") in ("Talk", "Lecture"):
        flags.append("speaker not found")
    return {
        "id": str(new_id),
        "Organisation": src.Organisation,
        "Organisation_URL": src.Organisation_URL,
        "Event_date": e.date.isoformat(),
        "End_date": e.end_date.isoformat() if e.end_date else "",
        "Start_time": e.start_time or src.Default_time,
        "Event_type": e.event_type or src.Default_type or guess_type(e.title + " " + e.description, "Talk"),
        "Event_title": e.title,
        "Speaker": e.speaker,
        "Description": e.description,
        "Online_or_InPerson": e.mode or src.Mode or "In Person",
        "Access": e.access or src.Access,
        "Venue_address": venue,
        "Town": town,
        "County": src.County,
        "Postcode": pc,
        "Latitude": lat,
        "Longitude": lon,
        "Event_URL": e.url or e.source_url,
        "Still_to_confirm": "; ".join(flags),
        # an AI-read event whose quote couldn't be found on the page may not be real: keep it in the file, off the map
        "Shown_on_map": "Yes" if lat and lon and not (e.method in ("ai", "ai-pdf") and e.confidence < 2) else "No",
        "Event_ID": make_event_id(REGION_NAME, src.Organisation, e.date.isoformat(), e.title, e.uid),
        "Source_type": source_type(e.method),
        "Source_method": e.method,
        "Source_URL": e.source_url or e.url,
        "Source_UID": e.uid,
        "Region": REGION_NAME,
        "First_seen": TODAY.isoformat(),
        "Last_seen": TODAY.isoformat(),
    }


def match_existing(e: Event, existing: list[dict]) -> Optional[dict]:
    if e.uid:   # the same feed entry, even if it has since moved to another day
        for r in existing:
            if r.get("Source_UID") == e.uid and norm(r.get("Organisation")) == norm(e.org.Organisation):
                return r
    for r in existing:
        if norm(r.get("Organisation")) != norm(e.org.Organisation) or r.get("Event_date") != e.date.isoformat():
            continue
        if e.url and e.url == r.get("Event_URL") and e.method in ("jsonld", "ical"):
            return r
        if difflib.SequenceMatcher(None, norm_title(r.get("Event_title", "")), norm_title(e.title)).ratio() > 0.6:
            return r
        if _prefix_of(norm_title(r.get("Event_title", "")), norm_title(e.title)):    # 'Members Event' / 'Members Event - Twelfth Night Social'
            return r
        if r.get("Start_time") and r.get("Start_time") == e.start_time:
            return r
    return None


# --------------------------------------------------------------------------
# Town names for the map
# --------------------------------------------------------------------------
# postcodes.io gives ward or parish names ("Ferndown Town", "Kingsholm and Wotton", "Regency"), and a society's
# default town can be wrong for an event held elsewhere. Where the Town doesn't look like a real nearby place,
# it is replaced by the nearest town or large village (GeoNames places of 1,000+ people, in uk_places.csv).

_PLACES: Optional[list] = None


def _places() -> list:
    global _PLACES
    if _PLACES is None:
        _PLACES = []
        try:
            with open(os.path.join(HERE, "uk_places.csv"), encoding="utf-8") as f:
                _PLACES = [(r["name"], float(r["lat"]), float(r["lon"])) for r in csv.DictReader(f)]
        except OSError:
            log.info("uk_places.csv not found – town names left as they are")
    return _PLACES


def _km(lat1, lon1, lat2, lon2) -> float:
    import math
    x = (lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2)) * 111.32
    y = (lat2 - lat1) * 110.57
    return (x * x + y * y) ** 0.5


def _pn(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[-.’'&,]", " ", (s or "").lower())).strip()


def nearest_town(lat: float, lon: float, limit_km: float = 15) -> str:
    best = min(((_km(lat, lon, la, lo), n) for n, la, lo in _places()), default=None)
    return best[1] if best and best[0] <= limit_km else ""


def tidy_towns(rows: list[dict], geo) -> int:
    def coords(r):
        try:
            return float(r.get("Latitude") or ""), float(r.get("Longitude") or "")
        except ValueError:
            return None

    def good(r, town, lat, lon, use_search=True) -> bool:
        t = _pn(town)
        if not t:
            return False
        if any(_pn(n) == t and _km(lat, lon, la, lo) <= 12 for n, la, lo in _places()):
            return True                                   # a real town nearby
        if len(t) > 3 and t in _pn(r.get("Venue_address")):
            return True                                   # named in the venue's own address
        p = geo.place(town, r.get("County", "")) if (geo and use_search) else None
        return bool(p and _pn(p.get("town")) == t and _km(lat, lon, p["lat"], p["lon"]) <= 4)   # a village by that name, right here

    for r in rows:   # 'Ferndown Town', 'Wareham Town' (parish councils) → 'Ferndown', 'Wareham'
        r["Town"] = re.sub(r"\s+(Town|Village)$", "", (r.get("Town") or "").strip())
    # look up the doubtful names once (Ordnance Survey place names, via postcodes.io), so real villages are kept
    doubtful = {(r["Town"], r.get("County", "")) for r in rows if coords(r) and r.get("Town")
                and not good(r, r["Town"], *coords(r), use_search=False)}
    if geo and doubtful:
        geo.lookup_places(sorted(doubtful))
    changed = 0
    for r in rows:
        c = coords(r)
        if not c or good(r, r.get("Town", ""), *c):
            continue
        # 'Bude Stratton', 'Fowey Harbour', 'Kingswear Historians' → the place the name search found there
        p = geo.place(r.get("Town", ""), r.get("County", "")) if (geo and r.get("Town")) else None
        new = p["town"] if (p and p.get("town") and _km(c[0], c[1], p["lat"], p["lon"]) <= 4) else nearest_town(*c)
        if new and new != r.get("Town"):
            r["Town"] = new
            changed += 1
    return changed


def plain_text(s: str) -> str:
    """'<p>Coming to the museum &amp; …</p>\\n' → 'Coming to the museum & …'"""
    s = (s or "").replace("\\n", "\n")
    s = re.sub(r"(?i)<\s*br\s*/?>|</p>", "\n", s)
    s = html_lib.unescape(re.sub(r"<[^>]+>", "", s))
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


def mark_duplicates(rows: list[dict]) -> int:
    """The same event listed by two organisations (a museum and a society publicising it): same day, same place,
    same or very similar title. The copy is hidden from the map and noted, so later runs leave it alone.
    The organisation whose name appears in the venue (the host) is kept."""
    def nt(t):
        t = re.sub(r"^(talk|lecture|exhibition|event)\s*[:\-–]\s*", "", plain_text(t).lower())
        return re.sub(r"[^a-z0-9]+", " ", t).strip()
    def place(r):
        return (r.get("Postcode") or "").upper().replace(" ", "") or f"{r.get('Latitude', '')[:6]},{r.get('Longitude', '')[:6]}"
    def hosts(r):
        org = re.sub(r"^(the|friends of( the)?)\s+", "", (r.get("Organisation") or "").lower())
        return bool(org) and org in (r.get("Venue_address") or "").lower()
    groups: dict = {}
    for r in rows:
        if (r.get("Shown_on_map") or "").lower() == "no" or not r.get("Event_title"):
            continue
        groups.setdefault((r.get("Event_date"), place(r)), []).append(r)
    n = 0
    for grp in groups.values():
        if len(grp) < 2:
            continue
        grp.sort(key=lambda r: (not hosts(r), not str(r.get("id", "")).isdigit(), int(r["id"]) if str(r.get("id", "")).isdigit() else 0))
        kept = []
        for r in grp:
            t = nt(r["Event_title"])
            twin = next((k for k in kept if nt(k["Event_title"]) == t or (min(len(t), len(nt(k["Event_title"]))) >= 8 and
                         (t in nt(k["Event_title"]) or nt(k["Event_title"]) in t))), None)
            if twin is None or twin.get("Organisation") == r.get("Organisation") and nt(twin["Event_title"]) != t:
                kept.append(r)
                continue
            for f in ("Description", "Speaker", "Start_time", "Event_URL", "End_date"):
                if not twin.get(f) and r.get(f):
                    twin[f] = r[f]
            r["Shown_on_map"] = "No"
            r["Still_to_confirm"] = f"Duplicate of row {twin.get('id')} ({twin.get('Organisation')})"
            n += 1
    return n


def unreviewed(r: dict) -> bool:
    return bool(re.match(r"New\s*[–-]\s*check", r.get("Still_to_confirm", "") or ""))


MERGE_STATS = {"replaced": 0, "stale": 0, "set_aside": 0}
PARTLY_UNREAD: set[str] = set()   # societies with a page that couldn't be read this run (blocked, failed): rows kept


def merge(found: list[Event], existing: list[dict], geo: Geocoder) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """Return (all rows to write, new rows, rows updated, rows archived).

    Rows a person has checked (Still_to_confirm cleared or edited) are never changed beyond filling empty cells.
    Rows still marked "New – check" are the program's own unreviewed guesses, so a better reading replaces them:
      * an AI-read event on the same society and day replaces the old row's details (same id);
      * an unchecked row from a society whose page was read successfully this time, but which wasn't found
        again, is dropped – it was junk, or the event has been taken off the programme.
    """
    archived = [r for r in existing if _row_past(r)]
    live = [r for r in existing if not _row_past(r)]
    geo.lookup([e.postcode or e.org.Default_postcode for e in found])
    geo.lookup_places([(e.org.Default_town, e.org.County) for e in found
                       if not (e.lat and e.lon) and not geo.get(e.postcode or e.org.Default_postcode)])
    next_id = max([int(r["id"]) for r in existing if str(r.get("id", "")).isdigit()] + [1000]) + 1
    new_rows, updated, touched = [], [], set()
    MERGE_STATS.update(replaced=0, stale=0)
    found_orgs = {norm(e.org.Organisation) for e in found}
    best_rank: dict[str, int] = {}      # the best method each society was read by this run
    for e in found:
        k = norm(e.org.Organisation)
        best_rank[k] = max(best_rank.get(k, 0), source_rank(source_type(e.method)))
    for e in sorted(found, key=lambda x: (x.org.Organisation, x.date, -x.confidence)):
        r = match_existing(e, [x for x in live if id(x) not in touched])
        if r is None and e.method in ("ai", "ai-pdf"):
            same_day = [x for x in live if id(x) not in touched and unreviewed(x)
                        and norm(x.get("Organisation")) == norm(e.org.Organisation) and x.get("Event_date") == e.date.isoformat()]
            r = same_day[0] if len(same_day) == 1 else None
        if r and r.get("Still_to_confirm", "").startswith("Rejected"):
            touched.add(id(r))
            continue          # deleted in the checking page: don't fill it in, don't add it again
        new_rank, old_rank = source_rank(source_type(e.method)), source_rank(r.get("Source_type") if r else "")
        if r and unreviewed(r) and new_rank >= 2 and new_rank >= old_rank:
            fresh = to_row(e, geo, int(r["id"]) if str(r.get("id", "")).isdigit() else next_id)
            fresh["Event_ID"] = r.get("Event_ID") or fresh["Event_ID"]          # the ID never changes once given
            fresh["First_seen"] = r.get("First_seen") or fresh["First_seen"]
            fresh["Region"] = r.get("Region") or fresh["Region"]
            if any(fresh[k] != r.get(k, "") for k in fresh if k not in ("id", "Still_to_confirm", "Last_seen")):
                r.update(fresh); MERGE_STATS["replaced"] += 1; updated.append(r)
            else:
                r["Last_seen"] = TODAY.isoformat()
            touched.add(id(r))
            continue
        if r:
            touched.add(id(r))
            r["Last_seen"] = TODAY.isoformat()
            if not r.get("Source_UID") and e.uid:
                r["Source_UID"] = e.uid
            cand = to_row(e, geo, 0)
            changed = False
            old_t, new_t = norm_title(r.get("Event_title", "")), norm_title(cand.get("Event_title", ""))
            if unreviewed(r) and len(new_t) > len(old_t) and _prefix_of(old_t, new_t) and len(cand["Event_title"]) <= 130:
                r["Event_title"] = cand["Event_title"]; changed = True        # the fuller title of the same event
            for col in ("Start_time", "Speaker", "Postcode", "Venue_address", "Town", "County", "Event_URL", "End_date",
                        "Description", "Event_type", "Online_or_InPerson", "Access"):
                if not r.get(col) and cand.get(col):
                    r[col] = cand[col]; changed = True
            if (not r.get("Latitude") or not r.get("Longitude")) and cand["Latitude"]:
                r["Latitude"], r["Longitude"] = cand["Latitude"], cand["Longitude"]; changed = True
                r["Shown_on_map"] = r.get("Shown_on_map") or "Yes"
            if changed:
                updated.append(r)
            continue
        row = to_row(e, geo, next_id)
        next_id += 1
        new_rows.append(row)
        live.append(row)
        touched.add(id(row))
    # An unchecked row no longer found is removed only if this run read its society by an equal or better method
    # (a page read by the text rules doesn't overrule what a calendar feed or the AI found there before).
    stale = [r for r in live if id(r) not in touched and unreviewed(r) and norm(r.get("Organisation")) in found_orgs
             and norm(r.get("Organisation")) not in PARTLY_UNREAD
             and source_rank(r.get("Source_type")) <= best_rank.get(norm(r.get("Organisation")), 0)]
    MERGE_STATS["stale"] = len(stale)
    stale_ids = {id(r) for r in stale}
    live = [r for r in live if id(r) not in stale_ids]
    live.sort(key=lambda r: (r.get("Event_date", ""), r.get("Start_time", ""), r.get("Organisation", "")))
    return live, new_rows, updated, archived


def _row_past(r: dict) -> bool:
    d = r.get("End_date") or r.get("Event_date") or ""
    try:
        return dt.date.fromisoformat(d) < TODAY
    except ValueError:
        return False


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------

ai_summary = ""


def write_report(path: str, per_source: list[tuple[Source, list[Event], list[str]]], new_rows: list[dict],
                 updated: list[dict], archived: list[dict], dry_run: bool) -> None:
    L = [f"# Scrape report – {TODAY.isoformat()}", ""]
    L.append(f"{'DRY RUN – nothing written. ' if dry_run else ''}Sources tried: {len(per_source)}. "
             f"New events: {len(new_rows)}. Existing rows filled in or improved: {len(updated)} "
             f"(of which unchecked rows re-read: {MERGE_STATS['replaced']}). "
             f"Unchecked rows no longer found and removed: {MERGE_STATS['stale']}. "
             f"Carried-over rows set aside as not events: {MERGE_STATS.get('set_aside', 0)}. Past events archived: {len(archived)}.")
    if AI is not None or ai_summary:
        L += ["", ai_summary or AI.summary()]
    L += ["", "## New events to check", "",
          "| Organisation | Date | Time | Title | Speaker | Postcode | Flags | Evidence |", "|---|---|---|---|---|---|---|---|"]
    ctx = {(r["Organisation"], r["Event_date"], r["Event_title"]): e for s, evs, _ in per_source for e in evs
           for r in new_rows if r["Organisation"] == s.Organisation and r["Event_date"] == e.date.isoformat()
           and r["Event_title"] == e.title}
    for r in new_rows:
        e = ctx.get((r["Organisation"], r["Event_date"], r["Event_title"]))
        ev = (e.context if e else "").replace("|", "/")
        L.append(f"| {r['Organisation']} | {r['Event_date']} | {r['Start_time']} | {r['Event_title'].replace('|', '/')} | "
                 f"{r['Speaker']} | {r['Postcode']} | {r['Still_to_confirm'].replace('|', '/')} | {ev[:180]} |")
    L += ["", "## Sources that gave nothing", ""]
    empties = [(s, n) for s, evs, n in per_source if not evs]
    if not empties:
        L.append("None.")
    for s, n in empties:
        L.append(f"- **{s.Organisation}** – {'; '.join(n) or 'no pages read'}. "
                 f"Try pointing Events_URL at the programme page, or add a PDF programme link.")
    L += ["", "## Everything tried", ""]
    for s, evs, n in per_source:
        L.append(f"- {s.Organisation}: {len(evs)} events – {getattr(s, 'how', '')}. " + "; ".join(n))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def write_status(path: str, per_source) -> None:
    """sources_status.csv – one line per organisation: how its site publishes events and what was found."""
    cols = ["Organisation", "County", "Events_URL", "How_published", "Events_found", "Next_event", "Checked", "Notes"]
    rows = []
    for s, evs, notes in per_source:
        nxt = min((e.date for e in evs), default=None)
        rows.append({"Organisation": s.Organisation, "County": s.County, "Events_URL": s.Events_URL,
                     "How_published": getattr(s, "how", ""), "Events_found": len(evs),
                     "Next_event": nxt.isoformat() if nxt else "", "Checked": TODAY.isoformat(),
                     "Notes": "; ".join(notes)[:300]})
    try:
        write_csv(path, rows, cols)
    except PermissionError:
        log.warning("Could not write %s – is it open in Excel?", path)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def run_region(sources_path: str, region_dir: str, ai_cfg: dict, only: str = "", dry_run: bool = False,
               no_geocode: bool = False, keep_past: bool = False, delay: float = DELAY_PER_HOST,
               use_browser: bool = True, limit: int = 0, max_minutes: float = 0) -> dict:
    """Scrape one region's sources and merge the results into <region_dir>/events.csv.
    Returns a small summary dict (also written to <region_dir>/last_run.json)."""
    global AI, ai_summary, REGION_NAME
    os.makedirs(region_dir, exist_ok=True)
    path = lambda name: os.path.join(region_dir, name)
    sources = [s for s in load_sources(sources_path) if s.Enabled.lower() not in ("no", "n", "0", "false")]
    if only:
        sources = [s for s in sources if only.lower() in s.Organisation.lower()]
    if limit:
        sources = sources[:limit]
    if not sources:
        raise SystemExit("No sources to scrape.")
    log.info("%d sources", len(sources))
    started = time.time()
    REGION_NAME = os.path.basename(os.path.normpath(region_dir))
    existing = load_events_csv(path("events.csv"))      # read first, so any problem with the file shows at the start
    n = ensure_provenance(existing, REGION_NAME)
    if n:
        log.info("%d existing rows given an Event_ID and source fields", n)
    set_aside = reject_bad_carried_over(existing)
    if set_aside:
        log.info("%d unchecked rows carried over from OriginalScraper set aside as not events", set_aside)
    AI, ai_summary = None, ""
    try:
        AI = ai_reader.make_reader(ai_cfg or {}, path("ai_cache.json"))
    except ai_reader.AIKeyError as e:
        log.warning("AI reading is OFF – %s. The ordinary rules will read every page.", e)
    if AI is not None:
        log.info("AI reading is on (%s: %s)", AI.backend.name, AI.model)
    fetcher = Fetcher(delay=delay, use_browser=use_browser)
    per_source: list[tuple[Source, list[Event], list[str]]] = []
    PARTLY_UNREAD.clear()
    SHARED_HOSTS.clear()
    hosts = Counter(host_of(u) for src in sources for u in src.event_urls()[:1])
    SHARED_HOSTS.update(h for h, k in hosts.items() if k > 1 and h not in ("facebook.com", "eventbrite.co.uk", "ticketsource.co.uk"))
    skipped = 0
    for i, s in enumerate(sources, 1):
        if max_minutes and (time.time() - started) / 60 >= max_minutes:
            skipped = len(sources) - i + 1
            log.warning("time limit of %.0f minutes reached: %d sources left for the next run (their events are kept)",
                        max_minutes, skipped)
            break
        log.info("[%d/%d] %s", i, len(sources), s.Organisation)
        try:
            evs, notes = scrape_source(s, fetcher)
        except Exception as e:  # keep going whatever one site does
            log.warning("  error on %s: %s", s.Organisation, e)
            evs, notes = [], [f"error: {e}"]
        log.info("  %d events", len(evs))
        if any("bot protection" in n or n.startswith(("could not read", "error")) for n in notes):
            PARTLY_UNREAD.add(norm(s.Organisation))
        per_source.append((s, evs, notes))
    Fetcher.close()
    if AI is not None:
        AI.save()
        ai_summary = AI.summary()
        log.info(ai_summary)
    removed = dedupe_across(per_source)
    if removed:
        log.info("%d events found under more than one organisation were given to the right one", removed)
    found = [e for _, evs, _ in per_source for e in evs]
    write_status(path("sources_status.csv"), per_source)
    geo = Geocoder(path("postcode_cache.json"), enabled=not no_geocode)
    rows, new_rows, updated, archived = merge(found, existing, geo)
    ensure_provenance(rows, REGION_NAME)                # keeps every Event_ID unique
    for r in rows:
        if "<" in (r.get("Description") or "") or "\\n" in (r.get("Description") or ""):
            r["Description"] = plain_text(r["Description"])
    d = mark_duplicates(rows)
    if d:
        log.info("%d events listed twice (by two organisations) – the copies are hidden", d)
    n = tidy_towns(rows, geo)
    if n:
        log.info("%d town names tidied", n)
    if keep_past:
        rows, archived = rows + archived, []
    write_report(path("report.md"), per_source, new_rows, updated, archived, dry_run)
    summary = {"date": TODAY.isoformat(), "sources": len(sources), "events_found": len(found), "new": len(new_rows),
               "updated": len(updated), "archived": len(archived), "rows": len(rows),
               "minutes": round((time.time() - started) / 60, 1), "ai": ai_summary or "AI reading off",
               "not_reached": skipped,
               "unreadable": sum(1 for _, evs, notes in per_source if not evs and any(n.startswith("could not read") for n in notes)),
               "blocked_by_bot_check": sum(1 for _, evs, notes in per_source if any("bot protection" in n for n in notes)),
               "carried_over_set_aside": MERGE_STATS.get("set_aside", 0)}
    if not dry_run:
        write_csv(path("events.csv"), rows, CSV_COLUMNS)
        if archived:
            arch = path("events_archive.csv")
            old = load_events_csv(arch)
            have = {(r.get("id"), r.get("Event_date")) for r in old}
            write_csv(arch, old + [r for r in archived if (r.get("id"), r.get("Event_date")) not in have], CSV_COLUMNS)
        with open(path("last_run.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=1)
    log.info("done: %s", summary)
    return summary


if __name__ == "__main__":
    sys.exit(main())