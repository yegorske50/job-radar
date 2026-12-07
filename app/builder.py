"""Search builder: turns short lists (roles, locations, sites, words to exclude)
into Google searches, written the same way as a typed search:

    software engineer india -sales -marketing -"account executive" site:greenhouse.io

By default every role x location x site gets its own search. With
combine_locations on, all locations go into one search per role and site:

    software engineer (india OR bengaluru OR pune) -sales site:greenhouse.io
"""
from __future__ import annotations

DEFAULTS: dict = {
    "roles": [
        "software engineer", "backend", "python", "data engineer", "machine learning",
        "MLOps", "AI engineer", "devops", "platform engineer", "cloud engineer", "GTM engineer",
        "engineer", "developer",
    ],
    "locations": [
        "india", "bengaluru", "bangalore", "hyderabad", "pune",
        "Mumbai", "Gurugram", "Gurgaon", "Delhi",
    ],
    # From the Hidden Job Board Playbook list of hiring systems.
    "sites": [
        "greenhouse.io", "jobs.lever.co", "myworkdayjobs.com", "jobs.ashbyhq.com",
        "jobs.smartrecruiters.com", "recruitee.com", "oraclecloud.com", "taleo.net",
        "successfactors.com",
    ],
    "excludes": ["counsel", "legal", "recruiter", "account executive"],
    "time_window": "d",
    "combine_locations": True,
}


# Earlier built-in default lists. A database still holding exactly one of these
# (never edited) moves to the current defaults on startup; edited lists are kept.
_SITES = DEFAULTS["sites"]
_OLD_EXCLUDES = ["sales", "marketing", "counsel", "legal", "recruiter", "account executive"]
PREVIOUS_DEFAULT_LISTS = [
    {   # until Dec 7 2026
        "roles": ["software engineer", "backend", "python", "data engineer", "machine learning",
                  "MLOps", "AI engineer", "devops", "platform engineer", "cloud engineer"],
        "locations": ["india", "bengaluru", "bangalore", "hyderabad", "pune"],
        "sites": _SITES, "excludes": _OLD_EXCLUDES,
    },
    {   # Dec 7 2026, first version
        "roles": ["software engineer", "backend", "python", "data engineer", "machine learning",
                  "MLOps", "AI engineer", "devops", "platform engineer", "cloud engineer", "GTM"],
        "locations": DEFAULTS["locations"], "sites": _SITES, "excludes": _OLD_EXCLUDES,
    },
    {   # Dec 7 2026, second version
        "roles": ["software engineer", "backend", "python", "data engineer", "machine learning",
                  "MLOps", "AI engineer", "devops", "platform engineer", "cloud engineer", "GTM engineer"],
        "locations": DEFAULTS["locations"], "sites": _SITES,
        "excludes": ["counsel", "legal", "recruiter", "account executive"],
    },
]


def is_previous_default(cfg: dict) -> bool:
    return any(all(cfg.get(k) == v for k, v in old.items()) for old in PREVIOUS_DEFAULT_LISTS)


def clean(values) -> list[str]:
    """Strip, drop blanks and case-insensitive duplicates, keep order."""
    out, seen = [], set()
    for v in values or []:
        v = str(v).strip()
        if v and v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    return out


def _exclude(word: str) -> str:
    # A multi-word exclusion must be quoted: -account executive would only drop "account".
    return f'-"{word}"' if " " in word else f"-{word}"


def _location_group(locations: list[str]) -> str:
    return locations[0] if len(locations) == 1 else "(" + " OR ".join(locations) + ")"


def generate(cfg: dict) -> list[str]:
    roles = clean(cfg.get("roles")) or [""]
    locations = clean(cfg.get("locations"))
    sites = clean(cfg.get("sites"))
    excludes = " ".join(_exclude(e) for e in clean(cfg.get("excludes")))
    if not sites:
        return []
    if cfg.get("combine_locations") and locations:
        location_terms = [_location_group(locations)]
    else:
        location_terms = locations or [""]

    queries = []
    for site in sites:
        for role in roles:
            for loc in location_terms:
                parts = [role, loc, excludes, f"site:{site}"]
                queries.append(" ".join(p for p in parts if p))
    return queries
