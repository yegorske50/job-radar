"""Turn a job URL into one stable key, so the same posting found by two
different searches (or with different tracking junk on the URL) is stored once.

Known job boards are reduced to board:company:job_id. Anything else falls back
to host + path with the query string and fragment removed.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

_GOOGLE_HOST = re.compile(r"(www\.)?google\.[a-z.]+")
_BOARD_PAGE_TITLE = re.compile(r"^(jobs|careers|current openings|open positions)\b.*\bat\b", re.I)

# Trailing path parts that point at the same job as the bare posting URL.
_TRAILING_PARTS = ("application", "apply", "applications")


def _clean_path(path: str) -> list[str]:
    parts = [p for p in path.split("/") if p]
    while parts and parts[-1].lower() in _TRAILING_PARTS:
        parts.pop()
    return parts


def is_google_redirect(url: str) -> bool:
    """google.com/goto?url=... or google.com/url?q=... links that Google sometimes
    returns instead of the real result URL."""
    try:
        u = urlsplit(url.strip())
    except ValueError:
        return False
    return bool(_GOOGLE_HOST.fullmatch(u.netloc.lower())) and u.path in ("/goto", "/url")


def unwrap_google_url(url: str) -> str | None:
    """Real URL from a google.com/url?q=<url> style link, when it is in plain text."""
    if not is_google_redirect(url):
        return None
    q = parse_qs(urlsplit(url).query)
    for name in ("q", "url"):
        v = q.get(name, [""])[0]
        if v.startswith(("http://", "https://")):
            return v
    return None


def looks_like_board_page(title: str) -> bool:
    """'Jobs at Smartsheet', 'Current openings at Acme': a whole board, not one job."""
    return bool(_BOARD_PAGE_TITLE.match((title or "").strip()))


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


_WORKDAY_HOST = re.compile(r"([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com")


def board_for_host(host: str) -> str | None:
    host = host.lower()
    host = host[4:] if host.startswith("www.") else host
    if re.fullmatch(r"(job-)?boards(\.eu)?\.greenhouse\.io", host):
        return "greenhouse"
    if _WORKDAY_HOST.fullmatch(host):
        return "workday"
    return {"jobs.ashbyhq.com": "ashby", "jobs.lever.co": "lever", "jobs.eu.lever.co": "lever",
            "apply.workable.com": "workable"}.get(host)


def title_slug(raw_title: str, company_slug: str = "") -> str:
    """Normalised role name used to match the same job seen under two different links."""
    return _slug(split_title(raw_title, company_slug)[0])


def fallback_key(displayed_link: str, title: str) -> str | None:
    """Key for a result whose real URL is unknown (an unresolved Google redirect).
    Built from the shown path ('https://job-boards.greenhouse.io › couchbaseinc › jobs')
    plus the role: board:company:title-<role>, or board::title-<role> when the shown
    path has no company. The app later merges it with the real-URL copy of the job."""
    if not title or looks_like_board_page(title):
        return None
    parts = [p.strip() for p in (displayed_link or "").split("›") if p.strip()]
    if not parts:
        return None
    host = urlsplit(parts[0] if "://" in parts[0] else "https://" + parts[0]).netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    segs = [p.lower() for p in parts[1:]]
    company = segs[0] if segs and segs[0] not in ("jobs", "j") else ""
    wd = _WORKDAY_HOST.fullmatch(host)
    if wd:
        company = wd.group(1)        # tenant: illumina.wd1.myworkdayjobs.com -> illumina
    t = title_slug(title, company)
    board = board_for_host(host)
    if board:
        return f"{board}:{company}:title-{t}"
    return "url:" + host + "/" + "/".join(segs + ["~" + t])


def is_fallback_key(key: str) -> bool:
    return ":title-" in key or "/~" in key


def canonical_key(url: str) -> str | None:
    """Return the job's dedupe key, or None if the URL is not a single job posting
    (a company's whole job board page, or a Google redirect link)."""
    try:
        u = urlsplit(url.strip())
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not u.netloc:
        return None

    host = u.netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    if _GOOGLE_HOST.fullmatch(host):
        return None
    parts = _clean_path(u.path)
    query = parse_qs(u.query)

    # Ashby: jobs.ashbyhq.com/<company>/<job uuid>
    if host == "jobs.ashbyhq.com":
        if len(parts) >= 2:
            return f"ashby:{parts[0].lower()}:{parts[1].lower()}"
        return None

    # Greenhouse: boards / job-boards (and EU variants) /<company>/jobs/<id>
    if re.fullmatch(r"(job-)?boards(\.eu)?\.greenhouse\.io", host):
        if len(parts) >= 3 and parts[1] == "jobs":
            return f"greenhouse:{parts[0].lower()}:{parts[2]}"
        if parts[:2] == ["embed", "job_app"] and "for" in query and "token" in query:
            return f"greenhouse:{query['for'][0].lower()}:{query['token'][0]}"
        return None

    # Lever: jobs.lever.co/<company>/<job uuid>
    if host in ("jobs.lever.co", "jobs.eu.lever.co"):
        if len(parts) >= 2:
            return f"lever:{parts[0].lower()}:{parts[1].lower()}"
        return None

    # Workday: <tenant>.wd<N>.myworkdayjobs.com/[locale/]<site>/job/<location>/<Title>_<JobID>
    wd = _WORKDAY_HOST.fullmatch(host)
    if wd:
        low = [p.lower() for p in parts]
        if "job" not in low or low.index("job") == len(low) - 1:
            return None
        last = parts[-1]
        job_id = last.rsplit("_", 1)[1] if "_" in last else last
        return f"workday:{wd.group(1)}:{job_id.lower()}"

    # Workable: apply.workable.com/<company>/j/<id>
    if host == "apply.workable.com":
        if len(parts) >= 3 and parts[1] == "j":
            return f"workable:{parts[0].lower()}:{parts[2].upper()}"
        return None

    # Anything else: keep host + path, drop query, fragment and trailing slash.
    if not parts:
        return None
    return "url:" + host + "/" + "/".join(parts).lower()


def board_and_company(key: str) -> tuple[str, str]:
    """('ashby', 'zapier') from 'ashby:zapier:...'; ('web', host) for other sites."""
    if key.startswith("url:"):
        return "web", key[4:].split("/")[0]
    board, company, _ = key.split(":", 2)
    return board, company


def split_title(raw_title: str, company_slug: str) -> tuple[str, str]:
    """Pull role and company out of a search result title.

    Handles the common board formats:
      'Sr. Backend Engineer @ Zapier'               (Ashby)
      'Job Application for Data Engineer at Acme'   (Greenhouse)
      'Acme - Data Engineer'                        (Lever)
    Falls back to the company slug from the URL.
    """
    t = re.sub(r"\s+", " ", raw_title or "").strip()
    t = re.sub(r"\s*[|·–-]\s*(Ashby|Greenhouse|Lever|Workable|Workday|Myworkdayjobs\.com|Myworkdayjobs)\s*$",
               "", t, flags=re.I)

    if " @ " in t:
        role, company = t.rsplit(" @ ", 1)
        return role.strip(), company.strip()
    m = re.match(r"Job Application for (.+) at (.+)$", t, flags=re.I)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    if " - " in t:
        left, right = t.split(" - ", 1)
        if left.strip().lower().replace(" ", "") == company_slug.replace("-", ""):
            return right.strip(), left.strip()
    return t, company_slug.replace("-", " ").title()
