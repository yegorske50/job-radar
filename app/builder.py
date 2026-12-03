"""Search builder: turns short lists (roles, locations, sites, words to exclude)
into Google searches, so nobody types searches one by one.

Searches are grouped with OR, one per site:
    ("software engineer" OR backend OR python) (india OR bengaluru) site:greenhouse.io -sales
That keeps a run to roughly one search per site instead of roles x locations x sites.
Google reads at most 32 words of a query, so a group that would be longer is split
into several searches (the roles are divided between them)."""
from __future__ import annotations

DEFAULTS: dict = {
    "roles": [
        "software engineer", "backend", "python", "data engineer", "machine learning",
        "MLOps", "AI engineer", "devops", "platform engineer", "cloud engineer",
    ],
    "locations": ["india", "bengaluru", "bangalore", "hyderabad", "pune"],
    # From the Hidden Job Board Playbook list of hiring systems.
    "sites": [
        "greenhouse.io", "jobs.lever.co", "myworkdayjobs.com", "jobs.ashbyhq.com",
        "jobs.smartrecruiters.com", "recruitee.com", "oraclecloud.com", "taleo.net",
        "successfactors.com",
    ],
    "excludes": ["sales", "marketing", "counsel", "legal", "recruiter", "account executive"],
    "time_window": "d",
}

MAX_WORDS = 32


def _term(text: str) -> str:
    text = text.strip()
    return f'"{text}"' if " " in text else text


def _words(text: str) -> int:
    return len(text.replace('"', " ").split())


def _group(items: list[str]) -> str:
    terms = [_term(i) for i in items]
    return terms[0] if len(terms) == 1 else "(" + " OR ".join(terms) + ")"


def clean(values) -> list[str]:
    """Strip, drop blanks and case-insensitive duplicates, keep order."""
    out, seen = [], set()
    for v in values or []:
        v = str(v).strip()
        if v and v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    return out


def generate(cfg: dict) -> list[str]:
    roles, locations = clean(cfg.get("roles")), clean(cfg.get("locations"))
    sites, excludes = clean(cfg.get("sites")), clean(cfg.get("excludes"))
    if not sites:
        return []
    tail_excl = " ".join("-" + _term(e) for e in excludes)
    queries: list[str] = []

    def build(role_chunk: list[str], site: str) -> str:
        parts = []
        if role_chunk:
            parts.append(_group(role_chunk))
        if locations:
            parts.append(_group(locations))
        parts.append(f"site:{site}")
        if tail_excl:
            parts.append(tail_excl)
        return " ".join(parts)

    def split(role_chunk: list[str], site: str) -> None:
        q = build(role_chunk, site)
        if _words(q) <= MAX_WORDS or len(role_chunk) <= 1:
            queries.append(q)
            return
        mid = len(role_chunk) // 2
        split(role_chunk[:mid], site)
        split(role_chunk[mid:], site)

    for site in sites:
        split(roles, site)
    return queries
