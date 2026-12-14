# UK history events

Gathers local history talks and events from society websites and publishes them as open data, one set per county, in CSV, JSON and calendar (.ics) form. It feeds the Southern History Society talks map.

## How it reads a society's events, best first

1. The society's own calendar feed (.ics), if it has one.
2. Event data built into the page (schema.org).
3. `<time>` tags on events pages.
4. A small open AI model (run by Ollama inside GitHub Actions), which must quote the page for every event it finds.
5. Text rules, for whatever is left.

Every event records where it came from and keeps a stable ID, so a better source can update it later. See [docs/data-dictionary.md](docs/data-dictionary.md).

## Commands

```
pip install -r requirements.txt
python -m ukhe check                              # look for problems in the sources files
python -m ukhe run --region south --limit 10      # trial run on the first 10 sources
python -m ukhe run --region south --ai none       # full run without AI
python -m ukhe build                              # rebuild public/
python -m pytest -q                               # tests (pip install -r requirements-dev.txt)
```

## Where things are

| Path | What |
|---|---|
| `sources/south.csv` | Sources for the south. Copied from `G:\SiteScraper\sources.csv` with `scripts/sync-sources.ps1`. |
| `data/south/` | Working events file, caches, last report. |
| `public/` | The published files. |
| `settings.toml` | Settings. Keys never go here, they go in GitHub secrets. |
| `.github/workflows/` | `tests` on every code change, `scrape` weekly on Mondays (or by hand from the Actions tab). |

## Running it

The scrape runs every Monday. To run it by hand, open the Actions tab, choose **scrape**, then **Run workflow**. For a trial, set a limit such as 20 and leave "Commit the results" unticked: the report and events file are kept as a download on the run's page.

A private repository gets 2,000 free Actions minutes a month. Each weekly run uses roughly 270 to 300, so about 1,200 to 1,400 a month.
