# UK history events

> **🚧 Under construction.** This project is being built and tested, and isn't in use yet. The event data here is unchecked and may be wrong or out of date, so please don't rely on it or reuse it for now. Always check details on the organiser's own website.
>
> If you run a society or are a speaker and want an event changed or removed, please [raise an issue](https://github.com/JacyNewbs/uk-history-events/issues/new/choose) here on GitHub.

Gathers local history talks and events from society websites and publishes them as open data, one set per county, in CSV, JSON and calendar (.ics) form. It feeds the Southern History Society talks map.

## How it reads a society's events, best first

1. The society's own calendar feed, if it has one: an .ics link, an embedded Google Calendar, or The Events Calendar's feed on WordPress sites. When a society has one, its other pages aren't read.
2. Event data built into the page (schema.org).
3. `<time>` tags on events pages.
4. A small open AI model (run by Ollama inside GitHub Actions), which must quote the page for every event it finds.
5. Text rules, for whatever is left.

Every event records where it came from and keeps a stable ID, so a better source can update it later. See [docs/data-dictionary.md](docs/data-dictionary.md).

## Commands

```
pip install -r requirements.txt
python -m ukhe check                              # look for problems in the sources files
python -m ukhe survey --region south              # count sources with calendar feeds or other structured data
python -m ukhe sample --region south --n 50       # reliability check: random events tested against their pages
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
| `tools/sources-and-events-editor.html` | Offline editor for the sources and events files: open it in Chrome or Edge, open a CSV, edit, save. |
| `settings.toml` | Settings. Keys never go here, they go in GitHub secrets. |
| `.github/workflows/` | `tests` on every code change, `scrape` weekly on Mondays (or by hand), `survey` by hand from the Actions tab. |

## Running it

The scrape runs every Monday. To run it by hand, open the Actions tab, choose **scrape**, then **Run workflow**. For a trial, choose "trial branch" under "Where to save the results": the results go to the `trial` branch, `main` is left alone, and 50 random events are checked against their pages.

The repository is public, so GitHub Actions minutes on the standard runners are free and unlimited. A single run must still finish within 6 hours.
