"""Build the public data files from every region's events.csv.

public/
  events.csv, events.json        every forthcoming event
  events.ics                     the same as a calendar feed
  counties/<county>.csv|json|ics one set per county
  index.json                     what was built, when, and how many events each file holds

The public files use their own, stable column names (see docs/data-dictionary.md), so the working
columns in data/<region>/events.csv can change without breaking anyone who uses the data.
"""
from __future__ import annotations

import csv
import datetime as dt
import glob
import hashlib
import json
import os
import re
from typing import Iterable

PUBLIC_COLUMNS = ["id", "title", "event_type", "date", "end_date", "start_time", "speaker", "description",
                  "attendance", "access", "venue", "town", "county", "postcode", "latitude", "longitude",
                  "event_url", "organisation", "organisation_url", "region", "checked", "confidence", "notes",
                  "source_type", "source_url", "first_seen", "last_seen"]

ATTEND = {"in person": "in_person", "online": "online", "in person and streamed": "hybrid", "hybrid": "hybrid"}
DESCRIPTION_LIMIT = 300        # keep descriptions to a short summary; the full text belongs to the society's page


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-") or "unknown"


def _status(r: dict) -> tuple[bool, str]:
    """(checked, confidence) from the working Still_to_confirm column."""
    s = (r.get("Still_to_confirm") or "").strip()
    # same rule as the engine: anything but the scraper's own "New – check" note means a person has looked at it
    checked = not re.match(r"new\s*[–-]\s*check", s, re.I)
    m = re.search(r"reliability (low|medium|high)", s, re.I)
    conf = "high" if checked else (m.group(1).lower() if m else "medium")
    if "low confidence" in s.lower():
        conf = "low"
    return checked, conf


def _notes(r: dict) -> str:
    """Plain warnings worth passing on (approximate location, assumed year), not internal workflow text."""
    s = (r.get("Still_to_confirm") or "").lower()
    out = []
    if "year assumed" in s:
        out.append("year assumed")
    if "approximate" in s or "placed at the venue's town" in s:
        out.append("location approximate")
    if "time not found" in s and not r.get("Start_time"):
        out.append("time not given")
    return "; ".join(out)


def public_row(r: dict, region: str) -> dict:
    checked, conf = _status(r)
    desc = re.sub(r"\s+", " ", r.get("Description") or "").strip()
    if len(desc) > DESCRIPTION_LIMIT:
        desc = desc[:DESCRIPTION_LIMIT - 1].rsplit(" ", 1)[0] + "…"
    org = r.get("Organisation") or ""
    # the stable Event_ID; older files without one fall back to a hash of their row number
    rid = r.get("Event_ID") or hashlib.sha1(f"{region}|{r.get('id')}|{org}".encode("utf-8")).hexdigest()[:12]
    return {"id": rid, "title": r.get("Event_title") or "", "event_type": r.get("Event_type") or "",
            "date": r.get("Event_date") or "", "end_date": r.get("End_date") or "", "start_time": r.get("Start_time") or "",
            "speaker": r.get("Speaker") or "", "description": desc,
            "attendance": ATTEND.get((r.get("Online_or_InPerson") or "").strip().lower(), "in_person"),
            "access": r.get("Access") or "", "venue": r.get("Venue_address") or "", "town": r.get("Town") or "",
            "county": r.get("County") or "", "postcode": r.get("Postcode") or "",
            "latitude": r.get("Latitude") or "", "longitude": r.get("Longitude") or "",
            "event_url": r.get("Event_URL") or "", "organisation": org, "organisation_url": r.get("Organisation_URL") or "",
            "region": r.get("Region") or region, "checked": "true" if checked else "false", "confidence": conf,
            "notes": _notes(r), "source_type": r.get("Source_type") or "carried-over",
            "source_url": r.get("Source_URL") or "", "first_seen": r.get("First_seen") or "",
            "last_seen": r.get("Last_seen") or ""}


def keep(r: dict, today: dt.date) -> bool:
    s = (r.get("Still_to_confirm") or "").lower()
    if s.startswith("rejected") or s.startswith("duplicate of row"):
        return False
    if not r.get("Event_date") or not r.get("Event_title"):
        return False
    last = r.get("End_date") or r.get("Event_date")
    return last >= today.isoformat()


def load_all(data_dir: str, today: dt.date) -> list[dict]:
    rows = []
    for path in sorted(glob.glob(os.path.join(data_dir, "*", "events.csv"))):
        region = os.path.basename(os.path.dirname(path))
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows += [public_row(r, region) for r in csv.DictReader(f) if keep(r, today)]
    rows.sort(key=lambda r: (r["date"], r["start_time"], r["organisation"], r["title"]))
    return rows


# ---------------------------------------------------------------------------
# Writers
# ---------------------------------------------------------------------------

def write_csv(path: str, rows: list[dict]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=PUBLIC_COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def write_json(path: str, rows: list[dict], meta: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    out = dict(meta, count=len(rows), events=[{k: (v == "true" if k == "checked" else
                                                  (float(v) if k in ("latitude", "longitude") and v else (v or None)))
                                              for k, v in r.items()} for r in rows])
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


def _ics_text(s: str) -> str:
    s = (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")
    return s


def _fold(line: str) -> Iterable[str]:
    """iCalendar lines longer than 75 octets are folded onto continuation lines starting with a space."""
    b = line.encode("utf-8")
    if len(b) <= 75:
        yield line
        return
    cur = ""
    for ch in line:
        if len((cur + ch).encode("utf-8")) > (75 if not cur.startswith(" ") else 75):
            yield cur
            cur = " " + ch
        else:
            cur += ch
    if cur:
        yield cur


def write_ics(path: str, rows: list[dict], name: str, stamp: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//UK history events//EN", "CALSCALE:GREGORIAN",
         f"X-WR-CALNAME:{_ics_text(name)}", "X-WR-TIMEZONE:Europe/London",
         "BEGIN:VTIMEZONE", "TZID:Europe/London",
         "BEGIN:DAYLIGHT", "TZOFFSETFROM:+0000", "TZOFFSETTO:+0100", "TZNAME:BST", "DTSTART:19700329T010000",
         "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU", "END:DAYLIGHT",
         "BEGIN:STANDARD", "TZOFFSETFROM:+0100", "TZOFFSETTO:+0000", "TZNAME:GMT", "DTSTART:19701025T020000",
         "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU", "END:STANDARD", "END:VTIMEZONE"]
    for r in rows:
        d = r["date"].replace("-", "")
        L += ["BEGIN:VEVENT", f"UID:{r['id']}@uk-history-events", f"DTSTAMP:{stamp}"]
        if r["start_time"]:
            hh, mm = r["start_time"].split(":")[:2]
            start = dt.datetime.strptime(d + hh + mm, "%Y%m%d%H%M")
            L += [f"DTSTART;TZID=Europe/London:{start:%Y%m%dT%H%M%S}",
                  f"DTEND;TZID=Europe/London:{start + dt.timedelta(minutes=90):%Y%m%dT%H%M%S}"]
        else:
            end = dt.date.fromisoformat(r["end_date"] or r["date"]) + dt.timedelta(days=1)
            L += [f"DTSTART;VALUE=DATE:{d}", f"DTEND;VALUE=DATE:{end:%Y%m%d}"]
        title = r["title"] + (f" ({r['speaker']})" if r["speaker"] and r["speaker"] not in r["title"] else "")
        L.append("SUMMARY:" + _ics_text(title))
        where = "Online" if r["attendance"] == "online" else ", ".join(x for x in (r["venue"], r["town"], r["postcode"]) if x)
        if where:
            L.append("LOCATION:" + _ics_text(where))
        desc = "\n".join(x for x in (r["organisation"], r["description"],
                                     "Check details on the organiser's page before travelling." if r["checked"] != "true" else "") if x)
        L.append("DESCRIPTION:" + _ics_text(desc))
        if r["event_url"] or r["organisation_url"]:
            L.append("URL:" + (r["event_url"] or r["organisation_url"]))
        if r["latitude"] and r["longitude"]:
            L.append(f"GEO:{r['latitude']};{r['longitude']}")
        L.append("END:VEVENT")
    L.append("END:VCALENDAR")
    with open(path, "w", encoding="utf-8", newline="") as f:
        for line in L:
            for part in _fold(line):
                f.write(part + "\r\n")


def build(data_dir: str, out_dir: str, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    rows = load_all(data_dir, today)
    now = dt.datetime.now(dt.timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    meta = {"generated": now.isoformat(timespec="seconds"), "licence": "See LICENCE-DATA.md",
            "source": "Scraped from the organisations' own websites. Always check details on the organiser's page."}
    files = {}
    write_csv(os.path.join(out_dir, "events.csv"), rows)
    write_json(os.path.join(out_dir, "events.json"), rows, meta)
    write_ics(os.path.join(out_dir, "events.ics"), rows, "History talks and events", stamp)
    files["events"] = len(rows)
    counties: dict = {}
    for r in rows:
        counties.setdefault(r["county"] or "Unknown", []).append(r)
    for county, rs in sorted(counties.items()):
        s = slug(county)
        write_csv(os.path.join(out_dir, "counties", s + ".csv"), rs)
        write_json(os.path.join(out_dir, "counties", s + ".json"), rs, dict(meta, county=county))
        write_ics(os.path.join(out_dir, "counties", s + ".ics"), rs, f"History talks and events: {county}", stamp)
        files[f"counties/{s}"] = len(rs)
    index = dict(meta, total=len(rows), files={k + ext: n for k, n in files.items() for ext in (".csv", ".json", ".ics")})
    with open(os.path.join(out_dir, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    return index
