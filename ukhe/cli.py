"""Command line: python -m ukhe <command>

  run    --region south [--only NAME] [--limit N] [--ai local|openrouter|claude|none] [--dry-run]
         scrape a region and update data/<region>/events.csv
  build  rebuild the public files in public/ from every region's events.csv
  check  check the sources files for mistakes (missing addresses, duplicates, bad values)
  sample --region south [--n 50]
         reliability check: a random sample of events tested against the pages they came from
  survey --region south [--limit N]
         count which sources publish structured event data (calendar feeds, schema.org)
"""
from __future__ import annotations

import argparse
import csv
import logging
import os
import sys

try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib

from . import engine, outputs, sample, survey

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def settings(path: str) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def cmd_run(a, cfg) -> int:
    reg = cfg.get("regions", {}).get(a.region)
    if not reg:
        sys.exit(f"Unknown region '{a.region}'. Regions in settings.toml: {', '.join(cfg.get('regions', {}))}")
    engine.REGION_BOUNDARY = reg.get("boundary", "")
    ai_cfg = dict(cfg.get("ai", {}))
    if a.ai:
        ai_cfg["provider"] = a.ai
    if a.ai_minutes is not None:
        ai_cfg["max_minutes"] = a.ai_minutes
    run = cfg.get("run", {})
    engine.run_region(os.path.join(ROOT, reg["sources"]), os.path.join(ROOT, "data", a.region), ai_cfg,
                      only=a.only, dry_run=a.dry_run, no_geocode=a.no_geocode,
                      delay=float(run.get("delay_per_site", engine.DELAY_PER_HOST)),
                      use_browser=bool(run.get("use_browser", True)) and not a.no_browser, limit=a.limit,
                      max_minutes=a.max_minutes)
    return 0


def cmd_build(a, cfg) -> int:
    idx = outputs.build(os.path.join(ROOT, "data"), os.path.join(ROOT, "public"))
    logging.getLogger("scrape").info("built public files: %d events", idx["total"])
    return 0


def cmd_survey(a, cfg) -> int:
    reg = cfg.get("regions", {}).get(a.region)
    if not reg:
        sys.exit(f"Unknown region '{a.region}'.")
    survey.run_survey(os.path.join(ROOT, reg["sources"]), os.path.join(ROOT, "data", a.region), limit=a.limit,
                      only=a.only, delay=float(cfg.get("run", {}).get("delay_per_site", engine.DELAY_PER_HOST)))
    return 0


def cmd_sample(a, cfg) -> int:
    reg = cfg.get("regions", {}).get(a.region)
    if not reg:
        sys.exit(f"Unknown region '{a.region}'.")
    sample.run_sample(os.path.join(ROOT, "data", a.region), os.path.join(ROOT, reg["sources"]), n=a.n, seed=a.seed,
                      use_browser=not a.no_browser)
    return 0


REQUIRED = ["Organisation", "Events_URL", "County", "Enabled"]


def cmd_check(a, cfg) -> int:
    problems = 0
    for name, reg in cfg.get("regions", {}).items():
        path = os.path.join(ROOT, reg["sources"])
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        missing = [c for c in REQUIRED if c not in (rows[0].keys() if rows else [])]
        if missing:
            print(f"{path}: missing columns {missing}"); problems += 1; continue
        seen = {}
        for i, r in enumerate(rows, 2):
            org = (r["Organisation"] or "").strip()
            if not org:
                print(f"{path}:{i}: no organisation name"); problems += 1
            if org.lower() in seen:
                print(f"{path}:{i}: '{org}' is also on line {seen[org.lower()]}"); problems += 1
            seen.setdefault(org.lower(), i)
            if (r.get("Enabled") or "").strip().lower() in ("yes", "y", "1", "true"):
                urls = [u.strip() for u in (r["Events_URL"] or "").split("|") if u.strip()]
                if not urls or any(not u.startswith(("http://", "https://")) for u in urls):
                    print(f"{path}:{i}: '{org}' has no valid events address"); problems += 1
            if (r.get("Read") or "").strip().lower() not in ("", "browser", "structured", "rules"):
                print(f"{path}:{i}: Read must be empty, browser, structured or rules"); problems += 1
        print(f"{path}: {len(rows)} organisations checked")
    print("no problems found" if not problems else f"{problems} problem(s) found")
    return 1 if problems else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ukhe", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--settings", default=os.path.join(ROOT, "settings.toml"))
    ap.add_argument("--quiet", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="scrape a region")
    r.add_argument("--region", required=True)
    r.add_argument("--only", default="", help="only organisations whose name contains this text")
    r.add_argument("--limit", type=int, default=0, help="only the first N organisations (for testing)")
    r.add_argument("--ai", choices=["local", "openrouter", "claude", "none"], help="override the AI provider")
    r.add_argument("--ai-minutes", type=float, default=None, help="override the AI time budget")
    r.add_argument("--max-minutes", type=float, default=0, help="stop starting new sources after this long, and save")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--no-geocode", action="store_true")
    r.add_argument("--no-browser", action="store_true")
    sub.add_parser("build", help="rebuild the public files")
    sub.add_parser("check", help="check the sources files")
    sp = sub.add_parser("sample", help="check a random sample of events against their pages")
    sp.add_argument("--region", required=True)
    sp.add_argument("--n", type=int, default=50)
    sp.add_argument("--seed", type=int, default=0)
    sp.add_argument("--no-browser", action="store_true")
    sv = sub.add_parser("survey", help="count sources with structured event data")
    sv.add_argument("--region", required=True)
    sv.add_argument("--limit", type=int, default=0)
    sv.add_argument("--only", default="")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING if a.quiet else logging.INFO, format="%(message)s")
    cfg = settings(a.settings)
    return {"run": cmd_run, "build": cmd_build, "check": cmd_check, "survey": cmd_survey, "sample": cmd_sample}[a.cmd](a, cfg)
