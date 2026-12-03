"""Search providers. Each one takes a query and a time window and returns raw
results: [{"url", "title", "snippet", "date"}]. The rest of the app never
talks to a search engine directly, so swapping providers touches only this file.
"""
from __future__ import annotations

import json
from pathlib import Path

import re

import httpx

from .dedupe import is_google_redirect, unwrap_google_url

# Google's own time filter values (the tbs=qdr:* parameter).
WINDOWS = {"h": "Past hour", "d": "Past 24 hours", "w": "Past week",
           "m": "Past month", "y": "Past year", "any": "Any time"}


_JOB_URL_IN_HTML = re.compile(
    r"https://(?:job-boards(?:\.eu)?\.greenhouse\.io|boards(?:\.eu)?\.greenhouse\.io|jobs\.ashbyhq\.com|"
    r"jobs(?:\.eu)?\.lever\.co|apply\.workable\.com|[a-z0-9-]+\.(?:wd\d+\.)?myworkdayjobs\.com|"
    r"jobs\.smartrecruiters\.com|[a-z0-9-]+\.recruitee\.com)/[^\s\"'<>]+")


class SearchError(Exception):
    pass


class SerperProvider:
    """Google results through serper.dev. One page of 10 results = 1 credit."""

    URL = "https://google.serper.dev/search"

    def __init__(self, api_key: str, countries: list[str] | None = None,
                 max_pages: int = 5, timeout: float = 20.0,
                 transport: httpx.BaseTransport | None = None):
        if not api_key:
            raise SearchError("SERPER_API_KEY is empty. Put your key in the .env file.")
        self.api_key = api_key
        # [] = don't send a country at all. Several = run each, merge results.
        self.countries = countries or []
        self.max_pages = max_pages
        self.client = httpx.Client(timeout=timeout, transport=transport)
        self.credits_used = 0   # running total, read by the app after each search

    @property
    def signature(self) -> str:
        """Settings that change what a search returns. A cached result is reused
        only if these are the same as when it was fetched."""
        return f"serper|gl={','.join(self.countries)}|pages={self.max_pages}"

    def search(self, query: str, window: str) -> list[dict]:
        results: list[dict] = []
        seen: set[str] = set()
        for country in (self.countries or [None]):
            for item in self._search_one(query, window, country):
                if item["url"] not in seen:       # same URL from two countries
                    seen.add(item["url"])
                    results.append(item)
        return results

    def _search_one(self, query: str, window: str, country: str | None) -> list[dict]:
        results: list[dict] = []
        seen: set[str] = set()
        for page in range(1, self.max_pages + 1):
            body = {"q": query, "num": 10, "page": page}
            if country:
                body["gl"] = country
            if window and window != "any":
                body["tbs"] = f"qdr:{window}"
            try:
                r = self.client.post(self.URL, json=body,
                                     headers={"X-API-KEY": self.api_key})
            except httpx.HTTPError as e:
                raise SearchError(f"Could not reach serper.dev: {e}") from e
            if r.status_code in (401, 403):
                raise SearchError("serper.dev rejected the API key (check SERPER_API_KEY).")
            if r.status_code == 429:
                raise SearchError("serper.dev rate limit or credits used up.")
            if r.status_code >= 400:
                raise SearchError(f"serper.dev returned HTTP {r.status_code}: {r.text[:200]}")
            data = r.json()
            self.credits_used += int(data.get("credits", 1) or 1)
            organic = data.get("organic", [])
            new = 0
            for item in organic:
                link = item.get("link", "")
                if link in seen:
                    continue
                seen.add(link)
                new += 1
                results.append({
                    "url": self._resolve(link),
                    "title": item.get("title", ""),
                    "snippet": item.get("snippet", ""),
                    "date": item.get("date", ""),
                    "displayed": item.get("displayedLink", ""),
                })
            # Google often returns 8-9 results on a page that is NOT the last one (it
            # drops near-duplicates), so a short page is not proof of the end. Stop only
            # when a page is clearly the tail (under 5 results) or adds nothing new.
            if len(organic) < 5 or new == 0:
                break
        return results


    def _resolve(self, link: str) -> str:
        """Google sometimes returns google.com/goto?url=... instead of the job URL.
        Follow that one redirect (without loading the job page) to get the real
        URL. If that fails, keep the redirect; the app then dedupes by company + title."""
        if not is_google_redirect(link):
            return link
        plain = unwrap_google_url(link)
        if plain:
            return plain
        try:
            r = self.client.get(link, follow_redirects=False, timeout=10)
        except httpx.HTTPError:
            return link
        loc = r.headers.get("location", "")
        if 300 <= r.status_code < 400 and loc:
            loc = unwrap_google_url(loc) or loc
            if loc.startswith(("http://", "https://")) and not is_google_redirect(loc):
                return loc
        if r.status_code == 200:
            # Some redirect pages answer 200 with the target in the HTML
            # (meta refresh or a link) instead of a Location header.
            m = _JOB_URL_IN_HTML.search(r.text[:20000])
            if m:
                return m.group(0).replace("&amp;", "&")
        return link


class DemoProvider:
    """Offline provider for trying the app without a key. Returns saved results
    from demo_results.json for any query whose site matches."""

    signature = "demo"
    credits_used = 0

    def __init__(self, path: Path):
        self.data = json.loads(path.read_text(encoding="utf-8"))

    def search(self, query: str, window: str) -> list[dict]:
        q = query.lower()
        return [r for r in self.data if r.get("site", "") in q]


def parse_countries(value: str) -> list[str]:
    """'' -> [] (no country sent); 'in, us' -> ['in', 'us']."""
    return [c.strip().lower() for c in (value or "").split(",") if c.strip()]


def make_provider(settings: dict):
    name = settings.get("SEARCH_PROVIDER", "demo").lower()
    if name == "serper":
        return SerperProvider(
            api_key=settings.get("SERPER_API_KEY", ""),
            countries=parse_countries(settings.get("SERPER_COUNTRY", "")),
            max_pages=int(settings.get("MAX_PAGES_PER_SEARCH", "5")),
        )
    if name == "demo":
        return DemoProvider(Path(__file__).parent / "demo_results.json")
    raise SearchError(f"Unknown SEARCH_PROVIDER '{name}'. Use 'browser', 'serper' or 'demo'.")
