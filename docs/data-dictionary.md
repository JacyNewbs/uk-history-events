# Data dictionary

## Public files (`public/`)

These column names are stable. Anyone using the data can rely on them.

| Column | Meaning |
|---|---|
| `id` | Stable event ID, such as `ev-3f2a9c1b7d4e`. It never changes once given, even when a better source later updates the event. |
| `title`, `event_type`, `speaker`, `description` | What the event is. Descriptions are cut to a short summary, the full text belongs on the organiser's page. |
| `date`, `end_date`, `start_time` | ISO dates (`2026-11-19`) and 24 hour time (`19:30`). `end_date` is only set for events lasting more than a day. |
| `attendance` | `in_person`, `online` or `hybrid`. |
| `access` | Booking, price or membership notes. |
| `venue`, `town`, `county`, `postcode`, `latitude`, `longitude` | Where it is. |
| `region` | The scraping region it belongs to, such as `south`. |
| `event_url`, `organisation`, `organisation_url` | Who runs it, and where to check details. |
| `checked` | `true` if a person has looked at the event, `false` if it is still the scraper's own reading. |
| `confidence` | `high`, `medium` or `low`, how far to trust an unchecked event. |
| `notes` | Plain warnings, such as "year assumed" or "location approximate". |
| `source_type` | Where it came from, best first: `confirmed` (by the society), `submitted` (sent in by the society), `calendar` (the society's .ics feed), `structured` (schema.org event data in the page), `ai` (read by the AI model, with a quote checked against the page), `page` (read from the page by rules), `carried-over` (from OriginalScraper, method not recorded, ranked with `ai` because OriginalScraper read many pages with AI). |
| `source_url` | The page or feed the event was read from. |
| `first_seen`, `last_seen` | When the scraper first and most recently found it. |

## Working file (`data/<region>/events.csv`)

The working columns of OriginalScraper, plus:

| Column | Meaning |
|---|---|
| `Event_ID` | The stable ID. Made from the feed's own UID where there is one, otherwise from region, organisation, date and title. Stored, so it is kept when the details change. |
| `Source_type`, `Source_method` | As above, plus the exact reader used (`ical`, `jsonld`, `time-tag`, `text`, `pdf`, `ai`, `ai-pdf`). |
| `Source_URL`, `Source_UID` | The page or feed, and the feed's own ID for the event. An event with a UID is followed even if it moves to another day. |
| `Region`, `First_seen`, `Last_seen` | As above. |

## Which source wins

When the same event is found again, an unchecked row is replaced by the new reading only if the new source is at least as good (`ai` or better). Its `Event_ID`, `id` and `First_seen` are kept. A row a person has checked is never replaced, only its empty cells are filled in. An unchecked row that isn't found again is removed only when this run read the society by an equal or better method.
