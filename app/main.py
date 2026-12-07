"""Job Radar: run saved searches, store every result in SQLite, show each job
once, and never show a job again after you mark it applied or rejected."""
from __future__ import annotations

import csv
import io
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import builder, db
from .dedupe import (board_and_company, canonical_key, fallback_key, is_fallback_key,
                     is_google_redirect, looks_like_board_page, split_title, title_slug)
from .providers import WINDOWS, SearchError, make_provider

ROOT = Path(__file__).resolve().parent.parent

Window = Literal["h", "d", "w", "m", "y", "any"]


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    time_window: Window = "d"
    enabled: bool = True

class SearchPatch(BaseModel):
    query: str | None = Field(default=None, min_length=1, max_length=500)
    time_window: Window | None = None
    enabled: bool | None = None

class BuilderIn(BaseModel):
    roles: list[str] = []
    locations: list[str] = []
    sites: list[str] = []
    excludes: list[str] = []
    time_window: Window = "d"
    combine_locations: bool = True


class PageIn(BaseModel):
    """One Google results page sent by the browser extension."""
    search_id: int
    page: int = 1
    results: list[dict] = []
    last: bool = False            # True on the final page of this search


class FinishIn(BaseModel):
    errors: list[str] = []
    stopped: bool = False


class StatusMsgIn(BaseModel):
    message: str = Field(default="", max_length=300)


class StatusIn(BaseModel):
    key: str
    status: Literal["open", "applied", "rejected"]



def site_of(query: str) -> str:
    """'engineer india site:jobs.lever.co' -> 'jobs.lever.co'."""
    for word in query.split():
        if word.lower().startswith("site:"):
            return word[5:].lower().lstrip("*.").rstrip("/")
    return ""


def load_settings() -> dict:
    """Read .env (KEY=value lines), then let real environment variables win."""
    settings: dict[str, str] = {}
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                settings[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("SEARCH_PROVIDER", "SERPER_API_KEY", "SERPER_COUNTRY",
              "MAX_PAGES_PER_SEARCH", "JOB_RADAR_DB", "CACHE_MINUTES",
              "BROWSER_DELAY_MIN", "BROWSER_DELAY_MAX", "RESUME_HOURS"):
        if os.environ.get(k):
            settings[k] = os.environ[k]
    return settings


def create_app(settings: dict | None = None, provider=None) -> FastAPI:
    settings = settings if settings is not None else load_settings()
    db_path = Path(settings.get("JOB_RADAR_DB", ROOT / "jobs.db"))
    conn = db.connect(db_path)
    conn_lock = threading.Lock()   # one writer at a time
    run_lock = threading.Lock()    # one run at a time (double clicks)
    state = {"provider": provider}
    cache_minutes = int(settings.get("CACHE_MINUTES", "60"))

    def get_provider():
        if state["provider"] is None:
            state["provider"] = make_provider(settings)
        return state["provider"]

    app = FastAPI(title="Job Radar")
    provider_name = settings.get("SEARCH_PROVIDER", "demo").lower()
    # A browser-extension run in progress (the extension drives it page by page).
    browser_run: dict = {}
    next_run_full = {"v": False}     # set by the page's "Force full re-run" before Run
    resume_hours = float(settings.get("RESUME_HOURS", "12"))

    # ---------- search builder ----------
    def get_builder() -> dict:
        row = conn.execute("SELECT value FROM settings WHERE key='builder'").fetchone()
        return json.loads(row["value"]) if row else dict(builder.DEFAULTS)

    def save_builder(cfg: dict) -> list[str]:
        """Store the lists and replace the generated searches with fresh ones."""
        cfg = {k: builder.clean(cfg.get(k)) for k in ("roles", "locations", "sites", "excludes")} | {
            "time_window": cfg.get("time_window", "d"),
            "combine_locations": bool(cfg.get("combine_locations", True))}
        queries = builder.generate(cfg)
        with conn_lock:
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('builder', ?)",
                         (json.dumps(cfg),))
            conn.execute("DELETE FROM searches WHERE source='builder'")
            ts = db.now()
            for q in queries:
                conn.execute("""INSERT INTO searches (query, time_window, enabled, created_at, source)
                                VALUES (?,?,1,?,'builder')""", (q, cfg["time_window"], ts))
            conn.commit()
        return queries

    saved = conn.execute("SELECT value FROM settings WHERE key='builder'").fetchone()
    if saved is None:
        save_builder(dict(builder.DEFAULTS))   # first start: preload the default lists
    else:
        old = json.loads(saved["value"])
        if builder.is_previous_default(old):
            # Untouched old defaults: move to the new defaults, keep the time window.
            save_builder(dict(builder.DEFAULTS) | {"time_window": old.get("time_window", "d")})
        elif "combine_locations" not in old:
            save_builder(old)                    # regenerate in the new format

    # ---------- helpers ----------
    def matched_by(keys: list[str], run_id: int | None = None) -> dict[str, list[str]]:
        if not keys:
            return {}
        marks = ",".join("?" * len(keys))
        sql = (f"SELECT DISTINCT m.job_key, COALESCE(s.query, '(deleted search)') AS q "
               f"FROM matches m LEFT JOIN searches s ON s.id = m.search_id "
               f"WHERE m.job_key IN ({marks})")
        args: list = list(keys)
        if run_id is not None:
            sql += " AND m.run_id = ?"
            args.append(run_id)
        out: dict[str, list[str]] = {k: [] for k in keys}
        for row in conn.execute(sql, args):
            out[row["job_key"]].append(row["q"])
        return out

    def job_rows(where: str, args: list, run_id: int | None = None) -> list[dict]:
        rows = [dict(r) for r in conn.execute(
            f"SELECT * FROM jobs WHERE {where} ORDER BY first_seen DESC, title", args)]
        by = matched_by([r["key"] for r in rows], run_id)
        latest = conn.execute("SELECT MAX(id) FROM runs").fetchone()[0]
        for r in rows:
            r["matched_by"] = by.get(r["key"], [])
            r["is_new"] = run_id is not None and r["first_run_id"] == run_id
            r["new_in_latest_run"] = r["first_run_id"] == latest
        return rows

    # ---------- pages ----------
    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    @app.get("/api/config")
    def config():
        return {"provider": provider_name, "windows": WINDOWS}

    # ---------- searches ----------
    @app.get("/api/searches")
    def list_searches():
        return [dict(r) for r in conn.execute("SELECT * FROM searches ORDER BY id")]

    @app.get("/api/builder")
    def read_builder():
        cfg = get_builder()
        return cfg | {"queries": builder.generate(cfg)}

    @app.get("/api/builder/defaults")
    def builder_defaults():
        return dict(builder.DEFAULTS)

    @app.put("/api/builder")
    def write_builder(body: BuilderIn):
        queries = save_builder(body.model_dump())
        return get_builder() | {"queries": queries}

    @app.post("/api/searches", status_code=201)
    def add_search(s: SearchIn):
        with conn_lock:
            cur = conn.execute(
                "INSERT INTO searches (query, time_window, enabled, created_at) VALUES (?,?,?,?)",
                (s.query.strip(), s.time_window, int(s.enabled), db.now()))
            conn.commit()
        return dict(conn.execute("SELECT * FROM searches WHERE id=?", (cur.lastrowid,)).fetchone())

    @app.patch("/api/searches/{search_id}")
    def edit_search(search_id: int, s: SearchPatch):
        fields = {k: v for k, v in s.model_dump().items() if v is not None}
        if "query" in fields:
            fields["query"] = fields["query"].strip()
        if "enabled" in fields:
            fields["enabled"] = int(fields["enabled"])
        if not fields:
            raise HTTPException(400, "Nothing to change")
        sets = ", ".join(f"{k}=?" for k in fields)
        with conn_lock:
            cur = conn.execute(f"UPDATE searches SET {sets} WHERE id=?",
                               (*fields.values(), search_id))
            conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "No such search")
        return dict(conn.execute("SELECT * FROM searches WHERE id=?", (search_id,)).fetchone())

    @app.delete("/api/searches/{search_id}", status_code=204)
    def delete_search(search_id: int):
        with conn_lock:
            cur = conn.execute("DELETE FROM searches WHERE id=?", (search_id,))
            conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "No such search")

    # ---------- run ----------
    def match_existing(key: str, board: str, company: str, tslug: str) -> str:
        """The same job can arrive once with its real URL and once as an unresolved
        Google redirect. Both copies share board + company + role, so fold them into
        one row: the real-URL key wins and keeps any Applied/Rejected mark.
        Returns the key to store this result under."""
        if not tslug:
            return key
        if is_fallback_key(key):
            # Redirect copy: reuse an existing row for the same role at the same company.
            rows = conn.execute(
                """SELECT key FROM jobs WHERE board=? AND title_slug=?
                   AND (company_slug=? OR ?='' OR company_slug='')""",
                (board, tslug, company, company)).fetchall()
            return rows[0]["key"] if len(rows) == 1 else key
        # Real URL: absorb redirect copies saved earlier.
        olds = conn.execute(
            """SELECT * FROM jobs WHERE board=? AND title_slug=? AND company_slug IN (?, '')
               AND key != ? AND (key LIKE '%:title-%' OR key LIKE '%/~%')""",
            (board, tslug, company, key)).fetchall()
        for old in olds:
            exists = conn.execute("SELECT status FROM jobs WHERE key=?", (key,)).fetchone()
            if exists is None:
                # Copy the redirect row under the real key (keeps first_seen and the mark).
                conn.execute(
                    """INSERT INTO jobs (key, url, title, company, board, snippet, google_age, status,
                                         first_seen, last_seen, first_run_id, status_changed_at,
                                         company_slug, title_slug)
                       SELECT ?, url, title, company, board, snippet, google_age, status,
                              first_seen, last_seen, first_run_id, status_changed_at,
                              company_slug, title_slug FROM jobs WHERE key=?""", (key, old["key"]))
            elif exists["status"] == "open" and old["status"] != "open":
                conn.execute("UPDATE jobs SET status=?, status_changed_at=? WHERE key=?",
                             (old["status"], old["status_changed_at"], key))
            conn.execute("UPDATE OR IGNORE matches SET job_key=? WHERE job_key=?", (key, old["key"]))
            conn.execute("DELETE FROM matches WHERE job_key=?", (old["key"],))
            conn.execute("DELETE FROM jobs WHERE key=?", (old["key"],))
        return key

    def fetch(provider, query: str, window: str, force: bool):
        """Results for one search: from the cache if the same search (same provider
        settings) ran within CACHE_MINUTES, otherwise from the provider.
        Returns (results, came_from_cache, credits_spent)."""
        sig = getattr(provider, "signature", type(provider).__name__)
        if not force and cache_minutes > 0:
            since = (datetime.now(timezone.utc) - timedelta(minutes=cache_minutes)).isoformat(timespec="seconds")
            row = conn.execute(
                """SELECT results FROM fetches WHERE query=? AND time_window=? AND signature=?
                   AND fetched_at >= ? ORDER BY fetched_at DESC LIMIT 1""",
                (query, window, sig, since)).fetchone()
            if row:
                return json.loads(row["results"]), True, 0
        before = getattr(provider, "credits_used", 0)
        results = provider.search(query, window)          # may raise SearchError: not cached
        spent = getattr(provider, "credits_used", 0) - before
        with conn_lock:
            conn.execute("INSERT INTO fetches (query, time_window, signature, fetched_at, results) VALUES (?,?,?,?,?)",
                         (query, window, sig, db.now(), json.dumps(results)))
            conn.commit()
        return results, False, spent

    def host_of(res: dict) -> str:
        """Site a result belongs to: from its real link, or from the address Google
        displays under the title when the link is a Google redirect."""
        url = str(res.get("url", "") or "")
        if is_google_redirect(url):
            url = str(res.get("displayed", "") or "").split("›")[0].strip()
            if url and "://" not in url:
                url = "https://" + url
        try:
            host = urlsplit(url).netloc.lower().split(":")[0]
        except ValueError:
            return ""
        return host[4:] if host.startswith("www.") else host

    def ingest(run_id: int, search_id: int, results: list[dict]) -> int:
        """Store one batch of results for one search. Returns how many were skipped
        (board pages, non-job links, and results from a site other than the
        search's site: Google sometimes drops site: and returns news or videos)."""
        skipped = 0
        row = conn.execute("SELECT query FROM searches WHERE id=?", (search_id,)).fetchone()
        site = site_of(row["query"]) if row else ""
        with conn_lock:
            ts = db.now()
            for res in results:
                url = str(res.get("url", "") or "")
                title = str(res.get("title", "") or "")
                if site:
                    host = host_of(res)
                    if not host or not (host == site or host.endswith("." + site)):
                        skipped += 1
                        continue
                if looks_like_board_page(title):
                    skipped += 1         # "Jobs at X": whole board, not a job
                    continue
                key = canonical_key(url)
                if key is None and is_google_redirect(url):
                    # Real URL unknown: dedupe by company + title instead.
                    key = fallback_key(str(res.get("displayed", "") or ""), title)
                if key is None:          # board home page, not a job
                    skipped += 1
                    continue
                board, slug = board_and_company(key)
                role, company = split_title(title, slug)
                if not company:
                    company = "(company unknown)"
                tslug = title_slug(title, slug)
                key = match_existing(key, board, slug, tslug)
                real_url = not is_google_redirect(url)
                conn.execute(
                    """INSERT INTO jobs (key, url, title, company, board, snippet,
                                         google_age, status, first_seen, last_seen, first_run_id,
                                         company_slug, title_slug)
                       VALUES (?,?,?,?,?,?,?,'open',?,?,?,?,?)
                       ON CONFLICT(key) DO UPDATE SET
                         last_seen  = excluded.last_seen,
                         google_age = COALESCE(NULLIF(excluded.google_age,''), jobs.google_age),
                         snippet    = COALESCE(NULLIF(excluded.snippet,''), jobs.snippet),
                         url        = CASE WHEN ? THEN excluded.url ELSE jobs.url END,
                         company    = CASE WHEN jobs.company_slug = '' THEN excluded.company ELSE jobs.company END,
                         company_slug = CASE WHEN jobs.company_slug = '' THEN excluded.company_slug ELSE jobs.company_slug END""",
                    (key, url.split("#")[0], role, company, board,
                     str(res.get("snippet", "") or "")[:600], str(res.get("date", "") or ""),
                     ts, ts, run_id, slug, tslug, int(real_url)))
                conn.execute("INSERT OR IGNORE INTO matches VALUES (?,?,?)", (key, search_id, run_id))
            conn.commit()
        return skipped

    def summary(run_id: int, errors: list[str]) -> dict:
        counts = conn.execute(
            """SELECT COUNT(*) AS unique_jobs,
                      SUM(j.status = 'open') AS shown,
                      SUM(j.status != 'open') AS hidden_marked,
                      SUM(j.first_run_id = ?) AS new_jobs
               FROM jobs j WHERE j.key IN (SELECT job_key FROM matches WHERE run_id = ?)""",
            (run_id, run_id)).fetchone()
        sites: dict[str, int] = {}
        for row in conn.execute(
                """SELECT s.query, COUNT(DISTINCT m.job_key) AS n FROM matches m
                   JOIN searches s ON s.id = m.search_id WHERE m.run_id = ? GROUP BY s.id""", (run_id,)):
            site = site_of(row["query"]) or "other"
            sites[site] = sites.get(site, 0) + row["n"]
        return {
            "run_id": run_id,
            "jobs_by_site": sites,
            "unique_jobs": counts["unique_jobs"] or 0,
            "shown": counts["shown"] or 0,
            "hidden_already_marked": counts["hidden_marked"] or 0,
            "new_jobs": counts["new_jobs"] or 0,
            "errors": errors,
            "jobs": job_rows(
                "status='open' AND key IN (SELECT job_key FROM matches WHERE run_id=?)",
                [run_id], run_id),
        }

    @app.post("/api/run")
    def run(force: bool = False):
        if provider_name == "browser":
            raise HTTPException(400, "SEARCH_PROVIDER is 'browser': runs are done by the "
                                     "Job Radar Chrome extension, not by the server.")
        if not run_lock.acquire(blocking=False):
            raise HTTPException(409, "A run is already in progress")
        try:
            try:
                provider = get_provider()
            except SearchError as e:
                raise HTTPException(400, str(e))

            searches = [dict(r) for r in conn.execute(
                "SELECT * FROM searches WHERE enabled=1 ORDER BY id")]
            if not searches:
                raise HTTPException(400, "No enabled searches. Add or enable one first.")

            with conn_lock:
                run_id = conn.execute("INSERT INTO runs (started_at) VALUES (?)",
                                      (db.now(),)).lastrowid
                conn.commit()

            raw = skipped = cached = credits = 0
            errors: list[str] = []
            for s in searches:
                try:
                    results, from_cache, spent = fetch(
                        provider, s["query"].strip(), s["time_window"], force)
                except SearchError as e:
                    errors.append(f"{s['query']}: {e}")
                    continue
                cached += from_cache
                credits += spent
                raw += len(results)
                skipped += ingest(run_id, s["id"], results)

            with conn_lock:
                conn.execute("""UPDATE runs SET finished_at=?, searches_run=?, raw_results=?,
                                skipped=?, errors=? WHERE id=?""",
                             (db.now(), len(searches), raw, skipped, "\n".join(errors), run_id))
                conn.commit()

            return summary(run_id, errors) | {
                "searches_run": len(searches), "from_cache": cached, "credits_spent": credits,
                "cache_minutes": cache_minutes, "raw_results": raw, "skipped_not_a_job": skipped}
        finally:
            run_lock.release()

    # ---------- browser-extension runs ----------
    # The extension asks for the plan, opens each Google page in Chrome, and posts
    # the results here page by page. The server only stores and dedupes.
    STALE_SECONDS = 180

    def stale() -> bool:
        return bool(browser_run) and time.time() - browser_run["touched"] > STALE_SECONDS

    def interleave(searches: list[dict]) -> list[dict]:
        """Typed searches first, then the generated ones in rotation across sites
        (greenhouse, lever, workday, ..., greenhouse, lever, ...), so a run cut short
        by Google's human check still covers every site."""
        manual = [s_ for s_ in searches if s_["source"] != "builder"]
        by_site: dict[str, list[dict]] = {}
        for s_ in searches:
            if s_["source"] == "builder":
                by_site.setdefault(site_of(s_["query"]), []).append(s_)
        queues = list(by_site.values())
        out = list(manual)
        while any(queues):
            for q in queues:
                if q:
                    out.append(q.pop(0))
        return out

    @app.post("/api/runs/full-next")
    def full_next():
        """The page calls this before Run when "Force full re-run" is ticked."""
        next_run_full["v"] = True
        return {"ok": True}

    @app.post("/api/runs/start")
    def start_browser_run():
        if browser_run and not stale():
            raise HTTPException(409, "A browser run is already in progress")
        browser_run.clear()
        full, next_run_full["v"] = next_run_full["v"], False
        searches = [dict(r) for r in conn.execute(
            "SELECT id, query, time_window, source FROM searches WHERE enabled=1 ORDER BY id")]
        if not searches:
            raise HTTPException(400, "No enabled searches. Add or enable one first.")
        skipped_recent = 0
        if not full and resume_hours > 0:
            since = (datetime.now(timezone.utc) - timedelta(hours=resume_hours)).isoformat(timespec="seconds")
            recent = {r[0] for r in conn.execute(
                "SELECT DISTINCT search_id FROM search_done WHERE done_at >= ?", (since,))}
            skipped_recent = sum(s_["id"] in recent for s_ in searches)
            searches = [s_ for s_ in searches if s_["id"] not in recent]
            if not searches:
                raise HTTPException(400, f"Every search already finished in the last {resume_hours:g} hours. "
                                         "Tick \"Force full re-run\" to run them all again.")
        searches = interleave(searches)
        with conn_lock:
            run_id = conn.execute("INSERT INTO runs (started_at) VALUES (?)", (db.now(),)).lastrowid
            conn.commit()
        browser_run.update(run_id=run_id, total=len(searches), done=0, pages=0, raw=0,
                           skipped=0, skipped_recent=skipped_recent, message="Starting",
                           touched=time.time(), per_search={}, zero=0)
        for s_ in searches:
            s_["tbs"] = "" if s_["time_window"] == "any" else f"qdr:{s_['time_window']}"
            del s_["source"]
        return {"run_id": run_id, "searches": searches, "skipped_recent": skipped_recent,
                "max_pages": int(settings.get("MAX_PAGES_PER_SEARCH", "5")),
                "delay_min": float(settings.get("BROWSER_DELAY_MIN", "6")),
                "delay_max": float(settings.get("BROWSER_DELAY_MAX", "14"))}

    def check_run(run_id: int) -> None:
        if not browser_run or browser_run["run_id"] != run_id:
            raise HTTPException(409, "That run is not active (finished or replaced)")
        browser_run["touched"] = time.time()

    @app.post("/api/runs/{run_id}/page")
    def browser_page(run_id: int, body: PageIn):
        check_run(run_id)
        browser_run["skipped"] += ingest(run_id, body.search_id, body.results)
        browser_run["raw"] += len(body.results)
        browser_run["pages"] += 1
        per = browser_run["per_search"]
        per[body.search_id] = per.get(body.search_id, 0) + len(body.results)
        if body.last:
            browser_run["done"] += 1
            if per[body.search_id] == 0:
                browser_run["zero"] += 1
            with conn_lock:
                conn.execute("INSERT OR IGNORE INTO search_done VALUES (?,?,?)",
                             (body.search_id, run_id, db.now()))
                conn.commit()
        return {"ok": True}

    @app.post("/api/runs/{run_id}/status")
    def browser_status(run_id: int, body: StatusMsgIn):
        check_run(run_id)
        browser_run["message"] = body.message
        return {"ok": True}

    @app.post("/api/runs/{run_id}/finish")
    def finish_browser_run(run_id: int, body: FinishIn):
        check_run(run_id)
        errors = list(body.errors) + (["Stopped before all searches finished."] if body.stopped else [])
        info = dict(browser_run)
        with conn_lock:
            conn.execute("""UPDATE runs SET finished_at=?, searches_run=?, raw_results=?,
                            skipped=?, errors=? WHERE id=?""",
                         (db.now(), info["done"], info["raw"], info["skipped"], "\n".join(errors), run_id))
            conn.commit()
        browser_run.clear()
        return summary(run_id, errors) | {
            "searches_run": info["done"], "searches_total": info["total"], "pages": info["pages"],
            "raw_results": info["raw"], "skipped_not_a_job": info["skipped"],
            "skipped_recent": info["skipped_recent"], "zero_result_searches": info["zero"]}

    @app.get("/api/runs/current")
    def current_run():
        if not browser_run or stale():
            last = conn.execute("SELECT id, raw_results, searches_run, skipped, errors FROM runs "
                                "WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
            return {"active": False, "last_run": dict(last) if last else None}
        return {"active": True} | {k: v for k, v in browser_run.items() if k not in ("touched", "per_search")}

    @app.get("/api/runs/{run_id}/summary")
    def run_summary(run_id: int):
        row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "No such run")
        errors = [e for e in (row["errors"] or "").split("\n") if e]
        return summary(run_id, errors) | {
            "searches_run": row["searches_run"], "raw_results": row["raw_results"],
            "skipped_not_a_job": row["skipped"]}

    # ---------- jobs ----------
    @app.get("/api/jobs")
    def list_jobs(view: Literal["latest", "open", "applied", "rejected"] = "open"):
        if view == "latest":
            run_id = conn.execute("SELECT MAX(id) FROM runs").fetchone()[0]
            if run_id is None:
                return []
            return job_rows("status='open' AND key IN (SELECT job_key FROM matches WHERE run_id=?)",
                            [run_id], run_id)
        return job_rows("status=?", [view])

    @app.post("/api/jobs/status")
    def set_status(body: StatusIn):
        with conn_lock:
            cur = conn.execute(
                "UPDATE jobs SET status=?, status_changed_at=? WHERE key=?",
                (body.status, db.now(), body.key))
            conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "No such job")
        return {"key": body.key, "status": body.status}

    @app.get("/api/export.csv")
    def export_csv():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["status", "title", "company", "board", "url", "google_age",
                    "first_seen", "last_seen", "status_changed_at", "matched_by"])
        rows = job_rows("1=1", [])
        for r in rows:
            w.writerow([r["status"], r["title"], r["company"], r["board"], r["url"],
                        r["google_age"], r["first_seen"], r["last_seen"],
                        r["status_changed_at"] or "", " | ".join(r["matched_by"])])
        buf.seek(0)
        return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                                 headers={"Content-Disposition": "attachment; filename=jobs.csv"})

    return app

