# Job Radar

A small local website that runs your saved job searches. It stores every result in SQLite and shows each job once, even when several searches find it. Once you mark a job **Applied** or **Rejected**, it is never shown again.

## What it does

- **Search builder.** Four lists you edit on the page (roles, locations, sites, words to exclude). Every role × location × site becomes its own search, written like a typed one: `software engineer india -sales -marketing -"account executive" site:greenhouse.io`. Preloaded with 13 roles (including the generic `engineer` and `developer`), 9 Indian city names and the 9 hiring systems from the Hidden Job Board Playbook. **Combine locations into one search** is on by default: the locations are joined with OR, giving one search per role and site (117 searches). Untick it for one search per role × location × site (1,053). **Reset to defaults** reloads the built-in lists. Typed **Extra searches** still work for anything else.
- **Free searching in your own Chrome.** With `SEARCH_PROVIDER=browser`, pressing Run hands the searches to the Job Radar Collector extension, which opens each Google results page in a background tab at a human pace and sends the results to the app. No API, no credits, real job links.

- **Saved searches.** Each one is a query plus a time window, e.g. `engineer india site:jobs.ashbyhq.com` with *Past 24 hours*. The first start adds that search for you. Add, edit, switch off or delete searches on the page.
- **Run.** One button runs every enabled search through Google (via serper.dev) and stores the results.
- **Dedupe.** Every result URL is turned into one key before it is stored, e.g. `ashby:zapier:<job id>`. The bare posting, its `/application` page, `?utm_...` links, `#:~:text=` highlights, `www.` and upper/lower case all map to the same key. Greenhouse's `boards.`, `job-boards.` and embed URLs collapse the same way, and so do Lever and Workable. Company board home pages (e.g. `jobs.ashbyhq.com/zapier`) are skipped because they are not a single job.
- **Marks.** Applied and Rejected are stored in the database. Every list the backend returns filters them out, and a later run never resets them. The *Applied* and *Rejected* tabs let you undo a mark.
- **Export.** "Export all as CSV" downloads every job with its status, for a spreadsheet.

## Setup (once)

You need Python 3.10 or newer (`python --version`).

1. Unzip and open a terminal in the `job-radar` folder.
2. Create a virtual environment:
   - Windows: `python -m venv .venv` then `.venv\Scripts\activate`
   - macOS / Linux: `python3 -m venv .venv` then `source .venv/bin/activate`
3. Install: `pip install -r requirements.txt`
4. Copy the settings file:
   - Windows: `copy .env.example .env`
   - macOS / Linux: `cp .env.example .env`

## Install the Chrome extension (once)

1. **Use a separate Chrome profile that is not signed in to Google** (Chrome menu → profile icon → Add). Automated searching is against Google's terms; keeping it away from your Google account limits the risk to that account.
2. In that profile open `chrome://extensions`, switch on **Developer mode** (top right).
3. Click **Load unpacked** and choose the `extension` folder inside `job-radar`.
4. Open http://localhost:8000 in that same profile and press **Run all searches**. A Google tab opens in the background; leave Chrome open until the run finishes. Progress shows on the page, and **Stop** ends the run after the current page.
5. **If Google shows "unusual traffic" / a CAPTCHA**, the run pauses, the Google tab comes to the front, and it waits up to 10 minutes for you to solve it, then continues by itself. The extension never solves or skips these checks.

**When Google limits you.** Google sometimes stops showing real results to a connection it considers automated, without a CAPTCHA: searches come back "did not match any documents" (even `engineer site:jobs.lever.co`), page 2 is empty, or it ignores `site:` and shows news and videos. Results from other sites are dropped automatically. If 30% or more of a run's searches return nothing, the page warns that the run is incomplete. Wait a few hours, use longer delays, or run in a Chrome profile that is signed in to Google.

**Order and resuming.** Searches run in rotation across sites (Greenhouse, Lever, Workday, …), so a run cut short still covers every site. If a run stops early (Stop, a closed tab, or a Google check left unsolved for 10 minutes), the next Run skips searches that already finished in the last `RESUME_HOURS` (default 12) and does the rest. Tick **Force full re-run** to run everything again. The summary shows how many jobs each site produced.

After `git pull`, if files in `extension/` changed, press the reload icon on the extension's card in `chrome://extensions`.

**Speed:** about 10 seconds per Google page. The page shows an estimate under the builder: the 117 default searches take about 20 minutes; with locations not combined (1,053) about 3 hours. Hundreds of searches in a row also make Google's "unusual traffic" check much more likely.

## Try it with demo data first

Set `SEARCH_PROVIDER=demo` in `.env` to use saved sample results without any searching.

5. Start it: `run.bat` (Windows) or `./run.sh` (macOS / Linux).
6. Open http://localhost:8000 and press **Run all searches**.

## Optional: use serper.dev instead of the extension

7. Sign up at https://serper.dev and copy your API key.
8. Edit `.env`:
   ```
   SEARCH_PROVIDER=serper
   SERPER_API_KEY=your-key-here
   ```
9. Delete `jobs.db` so the demo jobs don't mix with real ones, then restart.

**Credits:** each page of 10 results costs 1 credit, and a search fetches up to `MAX_PAGES_PER_SEARCH` pages (default 5), stopping at a page with fewer than 5 results or nothing new. 11 searches cost at most 55 credits a run; narrow past-24-hour searches usually cost 1–3 each. Each extra country in `SERPER_COUNTRY` multiplies that.

**Country:** `SERPER_COUNTRY` is empty by default, so no country is sent. Google's country setting reorders results; it doesn't drop pages from other countries. To be extra safe you can list several (`in,us`); each is searched and the results merged.

**Repeat runs are free.** Every API result set is saved. If you press Run again within `CACHE_MINUTES` (default 60), the same search with the same settings reuses the saved results and spends 0 credits. Your Applied/Rejected marks still apply, so a quick rerun after marking jobs just hides them. Tick **Force fresh search** to call the API anyway. Editing a search's text or time window counts as a new search, so it is fetched.

## Things to know

- **Results won't exactly match your own Google.** Your browser results are personalised (signed in, location). The API results are not.
- **"Past 24 hours" means Google indexed or updated the page in the last day.** It does not mean the job was posted then. Check the date on the posting.
- **Only the search snippet is stored, not the full posting.** Open the link before deciding.
- **Google redirect links.** Google sometimes returns `google.com/goto?url=...` instead of the job URL. The app follows that one redirect to get the real job link. If it can't, it keeps the redirect link and dedupes that job by company + title instead.
- **Results vary between runs, even seconds apart.** Every API call can hit a different Google server, and deep result pages are not stable. In a test of 3 identical runs, each run found about 75% of the jobs that all 3 runs found together. Running the same search again (Force fresh search) adds the missing ones and dedupe merges them, but no number of Google runs is guaranteed complete.
- **Redirect copies are merged.** If one run gets a job's real link and another gets a Google redirect for the same job, they are merged by company + role, and the real link and any Applied/Rejected mark are kept.
- **Paging** continues past pages with 5-9 results (Google often trims a page that isn't the last) and stops at a page with under 5 results or nothing new. This costs at most 1 extra credit per search.
- **The same job on two different boards** (say, Ashby and the company's own site) gets two keys and shows twice. Same board, same job = once.
- **There is no login.** It listens on `127.0.0.1` only, so only your computer can reach it. Don't host it publicly as is.
- **Your data lives in `jobs.db`** (SQLite). Back it up if you care about your marks. You can open it with any SQLite viewer.

## API (what the page calls)

| Method | Path | Does |
|---|---|---|
| GET | `/api/searches` | list saved searches |
| POST | `/api/searches` | add `{query, time_window, enabled}` |
| PATCH | `/api/searches/{id}` | change any of those fields |
| DELETE | `/api/searches/{id}` | delete a search (its jobs stay) |
| POST | `/api/run` | (serper/demo mode) run all enabled searches, return the unique open jobs from this run |
| GET / PUT | `/api/builder` | the builder lists, and the searches they generate |
| POST | `/api/runs/start`, `/api/runs/{id}/page`, `/api/runs/{id}/status`, `/api/runs/{id}/finish` | used by the extension: get the plan, send each results page, report progress, finish |
| GET | `/api/runs/current`, `/api/runs/{id}/summary` | progress of a running browser run; summary of a finished one |
| GET | `/api/jobs?view=latest\|open\|applied\|rejected` | list jobs |
| POST | `/api/jobs/status` | `{key, status: open\|applied\|rejected}` |
| GET | `/api/export.csv` | every job as CSV |

`time_window` is `h`, `d`, `w`, `m`, `y` or `any` (Google's past hour, day, week, month, year).

## Tests

`python -m pytest -q` covers URL dedupe, a job found by two searches showing once, marks surviving reruns, board pages being skipped, one failing search not stopping the run, and CSV export.

## Files

```
app/builder.py     search builder: lists -> grouped Google searches
app/dedupe.py      URL -> dedupe key, title/company parsing
app/providers.py   serper.dev and demo search providers
app/db.py          SQLite schema
app/main.py        API and run logic
app/server.py      entry point for uvicorn
static/index.html  the page
extension/         Job Radar Collector Chrome extension (runs the Google searches)
tests/test_app.py  tests
```
