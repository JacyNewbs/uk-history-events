# uk-history-events: handover and roadmap

Written 14 December 2026, at the end of a long chat, so a fresh chat can pick up the work.
Start the new chat by attaching or pointing to this folder (D:\ukhistorytalks) and asking Claude to read this file first.

## What this project is

A public GitHub repository, **JacyNewbs/uk-history-events** (private for now), that gathers local history talks and events from society websites, reads them with rules and a small free AI model running inside GitHub Actions, and publishes clean event data (CSV, JSON and calendar .ics files, one set per county) that the Southern History Society talks map can use.

OriginalScraper, in G:\SiteScraper, keeps running the website until this repo is proven reliable. Nothing has been pushed to GitHub yet.

## Where things live

| What | Where |
|---|---|
| This work in progress | `uk-history-events-wip.zip` in this folder (unzip it to get the repo) |
| Live list of sources to use | `G:\SiteScraper\sources.csv` (Jacob's current list, use this rather than the copy in the zip) |
| OriginalScraper (the scraper that runs the site now) | `G:\SiteScraper` (scrape_events.py, ai_reader.py, events.csv) |
| Website copy of the events | `C:\Users\jacyn\Documents\GitHub\southernhistorytestsite\events.csv` |
| GitHub repository | https://github.com/JacyNewbs/uk-history-events (connected, empty) |

## What's in the zip

- `ukhe/engine.py`: the scraper engine, ported from OriginalScraper. Already reads calendar (.ics) links, schema.org event data in pages and `<time>` tags before falling back to text rules and AI. Has the Southern History Society boundary, geocoding by postcode, de-duplication and merging with existing events. `run_region()` runs one region.
- `ukhe/ai/`: the AI reader. Backends for a local model through Ollama (default, free), any OpenAI-compatible service such as OpenRouter, and Claude. Has a page budget, a time budget and a 90-day cache. Every event the AI finds must quote text from the page, or it's dropped.
- `ukhe/outputs.py`: builds the public files, all events and one set per county, in CSV, JSON and .ics.
- `ukhe/cli.py`: commands `run` (scrape a region), `build` (make the public files) and `check` (look for problems in the sources list).
- `settings.toml`: settings. Local model `qwen3:4b` (Apache 2.0), alternative `phi4-mini`. Keys never go in this file.
- `sources/south.csv`: a copy of the south sources (1,123 rows) from Dec 2026.
- `data/south/events.csv`: 2,909 events carried over, plus a postcode cache.
- `public/`: example output from a test build.
- `tests/fixtures/`: sample pages (calendar, schema.org, time tags, plain text). The tests themselves still need writing.
- `.github/`, `docs/`, `scripts/`: empty folders, still to be filled.

## Known issues

- `check` found duplicate sources: **Alresford** (two rows, both enabled) and **Andover**.
- In OriginalScraper's last full run (6 Dec), the AI read only about 90 of 914 sites, and pages read by rules produced junk titles.
- The local model couldn't be tested in the cloud workspace (its download sites were blocked), so it needs testing in GitHub Actions itself.

## Decisions already made

- Private repository for now.
- A small open model running inside GitHub Actions, not a paid API.
- OriginalScraper stays in charge of the website until the repo has run reliably for a while and matched or beaten it.
- Order: build and test first, then the removal and privacy policy, then the rest.
- Every event records **where it came from** (scraped page, calendar feed, submitted, confirmed by the society) and a **stable ID**, so better sources can override worse ones later.
- Every event records its **county and region**, so expanding to all of England, then the UK, is mostly adding sources.

## Roadmap (to-do list)

1. **Build the repo.**
   - Add the "where it came from" fields and stable IDs.
   - Write the tests using the fixtures.
   - Write the GitHub Actions workflows:
     - install Ollama and cache the model between runs;
     - run on a schedule;
     - remember that a private repo gets 2,000 free Actions minutes a month.
   - Use `G:\SiteScraper\sources.csv` as the sources list.
   - Push to JacyNewbs/uk-history-events. Claude must attach the repo with push access first.
   - Trial it against OriginalScraper and compare results.
2. **Structured data first.** For each source, check for a calendar link, schema.org event data or a WordPress events feed (The Events Calendar has one) before rules or AI. Calendar feeds override scraping of the same society's website. Report how many existing sources already offer one.
3. **iCalendar guide for societies.**
   - A plain English web page linked from the talks map ("Get your society's events on the map"), plus a one-page PDF to email to societies.
   - Contents:
     - why it helps;
     - make a separate public calendar;
     - step-by-step instructions with screenshots for Google Calendar ("Public address in iCal format", not the secret address), Outlook ("Publish calendar"), iCloud and WordPress;
     - what to put in each event (title, speaker, times, full address with postcode, "Online" plus the link, price and booking);
     - what not to include (personal phone numbers or emails);
     - how to test the link;
     - how to send it in and what happens next.
   - Add a link checker that confirms a new calendar link works and flags events missing postcodes before it goes live.
   - Making a calendar link is free on all these platforms.
4. **Removal and privacy policy.**
   - A privacy notice, using "legitimate interests" as the lawful basis for public event listings.
   - How societies and speakers ask to be removed or opt out.
   - Fix the Alresford and Andover duplicates.
5. **Future idea, not to build yet: the society submission platform.**
   - Jacob would own and run it. England first, then the UK.
   - Societies could stop keeping a website just to list events.
   - Calendar links are the main route in. If logins are needed, use a simple code or an email sign-in link, with rate limiting.
   - Moderation by county volunteers.
   - Societies can always download their data, which is published under an open licence.
   - Plan for succession, so it doesn't depend on one person.
   - GDPR still applies to event listings and contact lists even without accounts.
   - Jacob may need to pay the ICO data protection fee.

## Rules Jacob has set

- Never overwrite a file on his computer without first checking its modified time and merging his changes.
- Don't control his computer (screenshots, clicks, opening apps) without asking each time.
- Treat downloaded files as untrusted, and don't run code from downloaded repositories.
- Keys and passwords never go in chat or in files. They go in GitHub secrets or a key file on his PC.
- In writing for him, avoid semicolons and dashes, and prefer commas.

## Progress, 14 December 2026 (step 1)

- Done: provenance fields and stable IDs (`Event_ID`, `Source_type` and friends, see docs/data-dictionary.md). The 2,704 carried-over events were given IDs.
- Done: 21 tests plus 2 known gaps marked as expected failures (the text rules don't carry a programme's general time or venue postcode to its table rows). Fixed a bug found by the tests: `\;` in calendar feeds wasn't unescaped.
- Done: workflows `tests` (every code change) and `scrape` (Mondays 02:17 UTC, or by hand). Ollama installs and the model is cached between runs.
- Done: sources/south.csv is now Jacob's live list. `scripts/sync-sources.ps1` copies it in again.
- Done: pushed to JacyNewbs/uk-history-events (private, branch main).
- Trial 1 (first 25 sources, local AI for 30 minutes): ran without errors in 42 minutes. Found 52 forthcoming events against OriginalScraper's 66 for the same sources. Matched or beat it for most Berkshire societies, found nothing for the four Bedfordshire groups (Caddington, Dunstable, Leighton Buzzard, Luton).
- **Problem:** the local model on GitHub's 2 core private runner read only 5 pages in 35 minutes (about 7 minutes a page). At that speed a weekly run reads 10 to 15 pages. Fetching alone takes about 12 seconds a source, so about 3 hours for the full list.
- Still to do in step 1: decide how to make AI reading fast enough, find out why the Bedfordshire sources gave nothing, then a full trial against OriginalScraper.

### Later the same night

- The repository is now public, with an "under construction" notice at the top of the README.
- The local model is now `qwen3:1.7b` (faster). The AI budget per run is 100 minutes.
- Structured data first (roadmap step 2): Google Calendar embeds and The Events Calendar's JSON feed are now read as calendar feeds. When a society has a calendar feed, its other pages aren't read and anything read from them is dropped. New `survey` command and workflow count which sources offer structured data.
- Survey of all 980 sources: 50 offer a calendar feed (14 .ics links, 36 The Events Calendar on WordPress, 0 Google Calendar embeds found), 13 more have schema.org data and 29 more have time tags. 92 in all (9%). 476 sources (49%) are on WordPress. 95 pages couldn't be read without the browser.
- Trial 2 (same 25 sources, qwen3:1.7b): about 2.5 minutes a page instead of 7. Found 57 events (trial 1: 52, OriginalScraper: 66). Two requests hung for 15 minutes each.
- Fixed after trial 2: an empty AI answer no longer hides what the rules can see (this is why Dunstable, Leighton Buzzard and Luton gave nothing). The model's answer length is capped and a timed-out request isn't retried. The AI time budget now counts the model's own time, not fetching. A run stops starting new sources after 290 minutes and saves.
- Trial 3 (same 25 sources, after the fixes): 68 events against OriginalScraper's 66 (trial 1: 52, trial 2: 57). 22 pages read by the AI in 30 minutes, no hangs, run took 35 minutes. Dunstable, Leighton Buzzard and Luton now come through (by the rules, after the AI returned nothing). Still behind OriginalScraper for Marcham Society (3 against 10) and Mid Thames (3 against 6). Five AI answers were cut short, so max_tokens went up to 3072.
- The small model often answers "the page lists events" and then gives none. The rules fallback covers it, but it means the AI is adding less than hoped. Worth watching in the full trial.
- Next: full trial of all sources without committing, then compare with OriginalScraper in detail (titles as well as counts).

## Full trial, 14 December 2026

- All 980 sources in 4 hours 9 minutes, without errors. Found 1,869 forthcoming events against OriginalScraper's 2,432 for the same sources. 205 societies gave nothing where OriginalScraper had events (801 events between them).
- Cause: many society sites are hosted by SiteGround, which answers some visitors from data-centre addresses (GitHub's) with a bot check (HTTP 202, a redirect to `/.well-known/sgcaptcha/`) instead of the page. It comes and goes. The scraper was treating the check as a page with no events. OriginalScraper runs from a home connection, so it rarely meets it.
- Fixed: bot checks are now recognised and reported as "Blocked by bot protection, check by hand", the page isn't opened in the browser, and the society's existing events are kept (also when only one of its pages was blocked). We don't try to get past bot checks.
- The AI read only 29 pages in its 100 minutes during the full run (about 3.5 minutes a page, slower than the trials).
- Contact for societies is now GitHub issues (form in .github/ISSUE_TEMPLATE), not email. The email is still in older commits.
- To decide: where the weekly scrape runs. A self-hosted Actions runner on Jacob's PC would use his home connection (no bot checks) and his own processor for the AI.

## Second full trial, 14 December 2026 (after the bot check fix)

- 4 hours 15 minutes, no errors. 2,440 events against OriginalScraper's 2,432 for the same sources. 674 societies match exactly, 158 have more, 147 fewer, 71 gave nothing where OriginalScraper had events (215 events). Only 5 sources met a bot check this time (run 1, at 3.30am, met far more), so bot checks come and go with the time of day.
- The AI read 49 pages in its 100 minutes. 1,742 pages were left to the text rules.
- Quality is the problem now, not quantity. Of 672 new events about 14% have junk titles ("Information to be added", "« Older Entries", "Click on a talk title"), and spot checks show more: events belonging to other groups on shared sites (Western Front Association branches, Old Cornwall societies), a national calendar picked up by a branch (Historical Association Buckinghamshire, 57 events, by following links to history.org.uk/events), and notices that aren't events (Weybridge Society "Amazon van parking").
- 427 unchecked OriginalScraper rows were removed as "no longer found". With the rules doing most of the reading this may be losing better rows than it adds.
- Not ready to replace OriginalScraper. Next: tighten the junk title rules, stop following links off a branch page onto a parent body's site-wide calendar, only remove an old row when this run read the society by an equal or better method, then trial again.
- Fixes after the second trial: (1) new junk-title rules for events read by the text rules (built from the trial's 672 new titles, with tests for real titles that must survive), and titles over 130 characters dropped; (2) a branch or member society on a parent body's site (a site with more than one source, or a /branches/ style address) only follows links inside its own section, and login pages are never followed; (3) an unchecked row that isn't found again is removed only if this run read the society by an equal or better method. Rows carried over from OriginalScraper now rank with AI readings, so the text rules alone can't remove them.

## Third full trial, 14 December 2026 (after the junk, branch and removal fixes)

- Started 15:19, 4 hours 38 minutes. 1,996 events against OriginalScraper's 2,432. 649 societies match exactly, 99 have more, 231 fewer.
- Quality much better: 423 new events, of which about 4% still look like junk (run 2: 672 new, about 10 to 14%). Only 7 old rows removed (run 2: 427).
- The fall in total is mostly bot checks and junk now dropped. 52 sources were blocked by bot checks this afternoon (run 2: 4, run 1 at 3.30am: many). 32 societies gave nothing because of that, holding 155 of OriginalScraper's events, which are now kept rather than removed. Spot checks of other drops show correct results: Whitchurch & Goring's 11 run 2 "events" were the village diary (bins, youth club), the Western Front Association page listed every branch's events, and Bude's 19 were the Old Cornwall federation's whole calendar.
- Fixed after: WordPress login links (wp-login.php) were still being followed.
- The AI read 28 pages in its 100 minutes. It adds little at this speed.
- Bot checks vary a lot from run to run, which is the strongest argument for a self-hosted runner on Jacob's PC.

## 14 December 2026, late

- Cancelled the scheduled Monday run (it started late, at 17:27, and would have committed to main).
- AI turned off (settings.toml provider = "none", and the workflow's default). Across three full runs it read 28 to 49 pages and supplied under 1% of events. In OriginalScraper on Jacob's PC its AI read 152 societies and 736 events (27%), so those societies are the ones that suffer without it.
- New `sample` command: picks random events from the latest run and tests each against the page it came from (title, date, time, and title and date close together). Writes data/<region>/sample_check.csv with columns for checking by eye.
- The scrape workflow can now save to a `trial` branch instead of main ("Where to save the results"), and then runs a 100-event check.

## Fourth full trial and reliability check, 15 December 2026 (AI off)

- Started 23:51, 2 hours 2 minutes. 2,172 events found, 497 new, 8 old rows removed, only 4 sources blocked by bot checks (night run). Results on the `trial` branch.
- Check of 50 random events against their pages: 41 confirmed automatically (title and date close together on the page). All 34 start times checked were on the page. 4 of 4 calendar-feed events confirmed.
- The other 9 by eye: 4 look fine (Soane and Southampton tours with several dates on one page, Langton Matravers "Meeting, topic to be announced"), 1 uncertain (Uckfield, Battle of Lewes talk, date not on the page checked), 4 wrong: Sibfords "He is the Patron" (from a 2024 quiz booklet PDF), Devon & Exeter Institution "Heritage Open Days 2024" given a 2027 date, Moretonhampstead "Christmas Event TBC" dated 15 September 2027 (from a PDF), London Topographical Society "Account (see insert) payment method as" (from a newsletter PDF).
- So roughly 9 in 10 right, about 1 in 12 clearly wrong. Three of the four wrong ones came from PDFs, and two were carried over from OriginalScraper (the new junk rules only judge new readings, not old rows).
- Next ideas: apply the junk rules to carried-over rows too, be stricter with PDFs (skip documents that aren't programmes: quiz booklets, newsletters), and reject titles naming an earlier year than the event's date.

## 15 December 2026, fixes after the reliability check

- Weekly schedule paused (commented out in scrape.yml) while testing.
- PDFs: a link is no longer followed just because it mentions a year, and documents that aren't programmes are skipped (quiz, newsletter, minutes, agenda, accounts, reports, forms, membership, policies, maps, trails). PDFs named for a past year are skipped.
- Title checks gathered into `title_problem`: junk patterns, too long, a recurring event (open days, programme, diary, Christmas, trips…) naming a recent past year, and a Christmas event dated outside November to January.
- Carried-over rows (from OriginalScraper) are now judged too, a little more gently (no organisation-name rule, longer titles allowed, titles cut mid-bracket are trimmed rather than rejected). Failures stay in events.csv marked "Rejected (automatic, date): reason", off the map and out of the public files. Clearing the note brings a row back. On the fourth trial's data this sets aside about 30 rows (bin collections, booking forms, "Everyone Is Welcome at Our Meetings!", "2PM TBC", a Christmas reception dated June).

## Fifth full trial and comparison with OriginalScraper, 30 December 2026

- GitHub run (AI off, saved to `trial`): 981 sources in 2 hours 14 minutes, 7 blocked by bot checks, 37 unreadable. Home run of OriginalScraper (with AI) the same day.
- Forthcoming events: GitHub 3,017, home 2,839. 2,295 society-and-date pairs appear in both. 378 societies match exactly, GitHub has more for 156 and fewer for 119. For the 254 societies home reads with AI, GitHub's rules found 1,323 events against home's 1,261.
- 100-event check: 80 confirmed automatically. Some of the rest are calendar-feed events the checker can't match to a page.
- Better on GitHub: calendar feeds (Devonshire Association 44 against 3), and junk titles dropped that home still shows ("Follow us on Facebook", "Black Bin Collection").
- Worse on GitHub: 217 extra rows sharing a society and date (home 117). Mostly a carried-over OriginalScraper row beside a new reading with a different title (104), and blurb lines read as second events (Battersea Society). Alveston's what's-on page is the whole town's diary. Kingston Lacy (National Trust), Foundling Museum, National Army Museum, Institute of Historical Research and the Western Front Association's Southend branch gave nothing (home's AI reads them). Alresford couldn't be read.
- Also noticed: carried-over rows are protected from removal by the text rules, so some stale OriginalScraper rows stay (Woking History Society: 12 on GitHub, 1 at home now).

### Fixes after the fifth trial (branch `fixes-2026-12-30`)

- A sentence-like line under an event's title on the same page and day ("A visit to the ruins of…", "A special screening of…") becomes that event's description instead of a second event. Text and PDF readings only, never calendar feeds or two different start times.
- Bullets are taken off the start of titles.
- A shorter old title matches a fuller new one on the same day ("Members Event" and "Members Event - Twelfth Night Social"), and an unchecked row takes the fuller title.
- Sources: the two Alresford rows merged into one, the old Andover row removed, Alveston given Include "history". `G:\SiteScraper\sources.csv` updated to match.
- Looked at the five big sites in the browser (30 December):
  - Kingston Lacy (National Trust): the events are in the page's Next.js data (`__NEXT_DATA__`). New reader `extract_next_data` reads them as structured data, which should cover other National Trust properties too.
  - Foundling Museum and National Army Museum: events are repeated "cards" (heading, date, summary, category label). New reader `extract_cards`, used when a page has no feed, schema.org data or time tags, and trusted only when at least three cards are forthcoming. A card's category ("Talks", "Tour") counts for the museum filter, so "Medals and Memory" (a NAM talk) is kept and the Foundling's concerts are not.
  - Western Front Association, Southend branch: the branch `/events/` page now gives 404. Its three real upcoming talks are on the branch page, so Events_URL now points there. Home's 15 events for this branch look like other branches' talks.
  - Institute of Historical Research: behind Cloudflare, and the event list is loaded afterwards from `/api/listing/26567` (JSON holding the cards' HTML). Not fixed. Needs a reader for that JSON, or the AI from a home connection.
- Still to do: the IHR, and a rule for stale carried-over rows.
