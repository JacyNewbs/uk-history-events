"""Reliability check: pick events at random from the latest scrape, go back to the page each came from, and test
whether its title, date and time really appear there, close together. Also writes the sample as a list a person
can check by eye. Writes data/<region>/sample_check.csv and prints a summary.
"""
from __future__ import annotations

import collections
import datetime as dt
import os
import random
import re

from bs4 import BeautifulSoup

from . import engine as E

COLUMNS = ["Verdict", "Organisation", "Event_date", "Start_time", "Event_title", "Source_type", "Checked_URL",
           "Title_found", "Date_found", "Close_together", "Time_found", "Your_verdict", "Your_notes"]
NEAR = 600          # characters: how close the title and date must be on the page


def date_patterns(d: dt.date) -> list[str]:
    """Ways a page might write the date, as regular expressions."""
    day, mon, mon3 = d.day, d.strftime("%B"), d.strftime("%b")
    nth = rf"{day}(?:st|nd|rd|th)?"
    return [rf"\b{nth}\s*(?:of\s+)?{mon3}\w*\b", rf"\b{mon3}\w*\.?\s+{nth}\b",
            rf"\b0?{day}[/.-]0?{d.month}[/.-](?:{d.year}|{d.year % 100:02d})\b", rf"\b{d.isoformat()}\b",
            rf"\b{d.strftime('%Y%m%d')}"]


def time_patterns(t: str) -> list[str]:
    m = re.match(r"(\d{1,2}):(\d{2})", t or "")
    if not m:
        return []
    h, mi = int(m.group(1)), m.group(2)
    h12 = h - 12 if h > 12 else h
    return [rf"\b{h}[:.]{mi}\b", rf"\b0?{h12}[:.]{mi}\s*(?:[ap]\.?m)", rf"\b0?{h12}\s*[ap]\.?m\b" if mi == "00" else r"^\b$",
            rf"T{h:02d}{mi}"]


def title_words(title: str) -> list[str]:
    return [w for w in re.findall(r"[A-Za-z][A-Za-z'’-]{3,}", title or "")
            if w.lower() not in {"talk", "with", "from", "about", "event", "society", "meeting", "this", "that"}]


def check_row(r: dict, text: str) -> dict:
    low = text.lower()
    words = title_words(r.get("Event_title", ""))
    hits = [low.find(w.lower()) for w in words]
    found = [h for h in hits if h >= 0]
    title_ok = bool(words) and len(found) / len(words) >= 0.7
    d = dt.date.fromisoformat(r["Event_date"])
    dpos = [m.start() for p in date_patterns(d) for m in re.finditer(p, text, re.I)]
    close = title_ok and any(abs(a - b) <= NEAR for a in found for b in dpos)
    tpats = time_patterns(r.get("Start_time", ""))
    time_ok = "" if not tpats else ("yes" if any(re.search(p, text, re.I) for p in tpats) else "no")
    verdict = ("confirmed" if close and time_ok != "no" else
               "confirmed, time not seen" if close else
               "title and date both on page, apart" if title_ok and dpos else
               "date not on page" if title_ok else
               "title not on page" if dpos else "neither on page")
    return {"Verdict": verdict, "Title_found": "yes" if title_ok else "no", "Date_found": "yes" if dpos else "no",
            "Close_together": "yes" if close else "no", "Time_found": time_ok}


def run_sample(region_dir: str, sources_path: str, n: int = 50, seed: int = 0, use_browser: bool = True) -> list[dict]:
    rows = E.load_events_csv(os.path.join(region_dir, "events.csv"))
    latest = max((r.get("Last_seen") or "" for r in rows), default="")
    today = E.TODAY.isoformat()
    pool = [r for r in rows if r.get("Last_seen") == latest and (r.get("End_date") or r.get("Event_date", "")) >= today
            and not re.match(r"rejected|duplicate", r.get("Still_to_confirm", ""), re.I)]
    events_url = {s.Organisation: (s.event_urls() or [""])[0] for s in E.load_sources(sources_path)}
    random.Random(seed or None).shuffle(pool)
    fetcher = E.Fetcher(delay=E.DELAY_PER_HOST, use_browser=use_browser)
    out = []
    for r in pool[:n]:
        url = r.get("Source_URL") or r.get("Event_URL") or events_url.get(r.get("Organisation", ""), "")
        raw = fetcher.get(url) if url else None
        if raw and use_browser and E.needs_browser(raw):
            raw = fetcher.get_rendered(url) or raw
        row = {k: r.get(k, "") for k in ("Organisation", "Event_date", "Start_time", "Event_title", "Source_type")}
        row.update({"Checked_URL": url, "Your_verdict": "", "Your_notes": ""})
        if not raw:
            row.update({"Verdict": "page could not be fetched", "Title_found": "", "Date_found": "", "Close_together": "",
                        "Time_found": ""})
        else:
            text = raw if "BEGIN:VCALENDAR" in raw else E.visible_text(BeautifulSoup(raw, "lxml"))
            if "BEGIN:VCALENDAR" in raw:
                text = E.ical_unescape(re.sub(r"\r?\n[ \t]", "", raw))
            row.update(check_row(r, text))
        out.append(row)
        E.log.info("%s | %s | %s", row["Verdict"], r.get("Organisation", "")[:40], r.get("Event_title", "")[:60])
    E.write_csv(os.path.join(region_dir, "sample_check.csv"), out, COLUMNS)
    print(summary(out, latest, len(pool)))
    return out


def summary(out: list[dict], latest: str = "", pool: int = 0) -> str:
    c = collections.Counter(r["Verdict"] for r in out)
    n = len(out) or 1
    fetched = [r for r in out if r["Verdict"] != "page could not be fetched"]
    good = sum(1 for r in fetched if r["Verdict"].startswith("confirmed"))
    L = [f"Reliability check: {len(out)} events picked at random from {pool} found in the run of {latest}", ""]
    for k, v in c.most_common():
        L.append(f"  {k:40s} {v:4d}  ({100 * v / n:.0f}%)")
    if fetched:
        L += ["", f"  title and date confirmed close together on the page: {good} of {len(fetched)} pages fetched "
                  f"({100 * good / len(fetched):.0f}%)"]
    by = collections.defaultdict(lambda: [0, 0])
    for r in fetched:
        by[r["Source_type"] or "?"][1] += 1
        by[r["Source_type"] or "?"][0] += r["Verdict"].startswith("confirmed")
    L += ["", "  by source type:"] + [f"    {k:14s} {a} of {b} confirmed" for k, (a, b) in sorted(by.items())]
    L += ["", "  Automatic check only: 'confirmed' means the page shows this title and date near each other.",
          "  The list in sample_check.csv has columns for checking each one by eye."]
    return "\n".join(L)
