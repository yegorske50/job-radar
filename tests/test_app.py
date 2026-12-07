from fastapi.testclient import TestClient

from app.dedupe import canonical_key, split_title
from app.main import create_app

ZAP = "https://jobs.ashbyhq.com/zapier/b942f43e-6684-47f5-8caf-36af4cbfa7e8"


class FakeProvider:
    """Returns fixed results per query and counts calls."""
    def __init__(self, by_query):
        self.by_query = by_query
        self.calls = []

    def search(self, query, window):
        self.calls.append((query, window))
        return self.by_query.get(query, [])


def res(url, title="Engineer @ Acme"):
    return {"url": url, "title": title, "snippet": "s", "date": "1 hour ago"}


DEFAULT_Q = "engineer india site:jobs.ashbyhq.com"


def with_one_search(client, query=DEFAULT_Q):
    """Clear the generated (builder) searches and add one typed search, so a test
    controls exactly what runs. Returns the client with .default_id set."""
    client.put("/api/builder", json={"sites": []})
    client.default_id = client.post("/api/searches", json={"query": query}).json()["id"]
    return client


def make_client(tmp_path, by_query, **settings):
    provider = FakeProvider(by_query)
    app = create_app({"JOB_RADAR_DB": str(tmp_path / "t.db"), **settings}, provider=provider)
    query = next(iter(by_query)) if len(by_query) == 1 else DEFAULT_Q
    return with_one_search(TestClient(app), query), provider


# ---------- dedupe keys ----------
def test_same_ashby_job_with_junk_is_one_key():
    variants = [ZAP, ZAP + "/", ZAP + "/application", ZAP + "?utm_source=x",
                ZAP + "#:~:text=foo", ZAP.replace("https://", "http://www."),
                ZAP.replace("zapier", "Zapier")]
    assert {canonical_key(v) for v in variants} == {"ashby:zapier:b942f43e-6684-47f5-8caf-36af4cbfa7e8"}


def test_greenhouse_hosts_collapse():
    a = canonical_key("https://boards.greenhouse.io/acme/jobs/123")
    b = canonical_key("https://job-boards.greenhouse.io/acme/jobs/123?gh_src=x")
    c = canonical_key("https://boards.greenhouse.io/embed/job_app?for=acme&token=123")
    assert a == b == c == "greenhouse:acme:123"


def test_lever_apply_page_collapses():
    assert canonical_key("https://jobs.lever.co/acme/abc-1/apply") == canonical_key("https://jobs.lever.co/acme/abc-1")


def test_board_pages_are_not_jobs():
    for url in ["https://jobs.ashbyhq.com/zapier", "https://boards.greenhouse.io/acme",
                "https://jobs.lever.co/acme", "not a url"]:
        assert canonical_key(url) is None


def test_title_parsing():
    assert split_title("Sr. Backend Engineer @ Zapier", "zapier") == ("Sr. Backend Engineer", "Zapier")
    assert split_title("Job Application for Data Engineer at Acme Corp", "acme") == ("Data Engineer", "Acme Corp")
    assert split_title("Senior Quantitative Developer", "true-talent") == ("Senior Quantitative Developer", "True Talent")


# ---------- app behaviour ----------
def test_builder_preloads_searches_on_first_start(tmp_path):
    client = TestClient(create_app({"JOB_RADAR_DB": str(tmp_path / "t.db")}, provider=FakeProvider({})))
    searches = client.get("/api/searches").json()
    assert len(searches) == 117 and all(x["source"] == "builder" for x in searches)
    assert searches[0]["query"] == ('software engineer (india OR bengaluru OR bangalore OR hyderabad OR pune '
                                    'OR Mumbai OR Gurugram OR Gurgaon OR Delhi) -counsel -legal -recruiter '
                                    '-"account executive" site:greenhouse.io')
    assert all(x["time_window"] == "d" for x in searches)
    sites = {q["query"].split("site:")[1].split()[0] for q in searches}
    assert {"greenhouse.io", "jobs.ashbyhq.com", "myworkdayjobs.com", "taleo.net"} <= sites


def test_job_found_by_two_searches_is_shown_once(tmp_path):
    client, _ = make_client(tmp_path, {
        "engineer india site:jobs.ashbyhq.com": [res(ZAP, "Sr. Backend Engineer @ Zapier")],
        "backend bengaluru site:jobs.ashbyhq.com": [res(ZAP + "/application?utm=1"),
                                                     res("https://jobs.ashbyhq.com/acme/1111")],
    })
    client.post("/api/searches", json={"query": "backend bengaluru site:jobs.ashbyhq.com"})
    out = client.post("/api/run").json()
    assert out["raw_results"] == 3
    assert out["unique_jobs"] == 2
    zap = [j for j in out["jobs"] if j["company"] == "Zapier"]
    assert len(zap) == 1
    assert sorted(zap[0]["matched_by"]) == ["backend bengaluru site:jobs.ashbyhq.com",
                                           "engineer india site:jobs.ashbyhq.com"]


def test_marked_jobs_never_come_back(tmp_path):
    client, _ = make_client(tmp_path, {
        "engineer india site:jobs.ashbyhq.com": [res(ZAP), res("https://jobs.ashbyhq.com/acme/2222")],
    })
    first = client.post("/api/run").json()
    assert first["shown"] == 2 and first["new_jobs"] == 2
    key = first["jobs"][0]["key"]
    assert client.post("/api/jobs/status", json={"key": key, "status": "rejected"}).status_code == 200

    second = client.post("/api/run").json()
    assert key not in [j["key"] for j in second["jobs"]]
    assert second["shown"] == 1 and second["hidden_already_marked"] == 1
    assert second["new_jobs"] == 0                     # nothing new on a repeat run
    assert key not in [j["key"] for j in client.get("/api/jobs?view=open").json()]
    assert key in [j["key"] for j in client.get("/api/jobs?view=rejected").json()]

    # A later run must not reset the mark back to open.
    client.post("/api/run")
    assert key in [j["key"] for j in client.get("/api/jobs?view=rejected").json()]

    # Undo puts it back.
    client.post("/api/jobs/status", json={"key": key, "status": "open"})
    assert key in [j["key"] for j in client.post("/api/run").json()["jobs"]]


def test_board_pages_skipped_and_counted(tmp_path):
    client, _ = make_client(tmp_path, {
        "engineer india site:jobs.ashbyhq.com": [res("https://jobs.ashbyhq.com/zapier"), res(ZAP)]})
    out = client.post("/api/run").json()
    assert out["skipped_not_a_job"] == 1 and out["shown"] == 1


def test_disabled_search_not_run_and_window_passed(tmp_path):
    client, provider = make_client(tmp_path, {})
    sid = client.post("/api/searches", json={"query": "dev pune site:jobs.lever.co",
                                              "time_window": "w"}).json()["id"]
    client.patch(f"/api/searches/{client.default_id}", json={"enabled": False})
    client.post("/api/run")
    assert provider.calls == [("dev pune site:jobs.lever.co", "w")]
    client.delete(f"/api/searches/{sid}")
    assert client.post("/api/run").status_code == 400  # nothing enabled


def test_bad_status_and_unknown_job_rejected(tmp_path):
    client, _ = make_client(tmp_path, {})
    assert client.post("/api/jobs/status", json={"key": "x", "status": "maybe"}).status_code == 422
    assert client.post("/api/jobs/status", json={"key": "nope", "status": "applied"}).status_code == 404


def test_one_failing_search_does_not_kill_the_run(tmp_path):
    from app.providers import SearchError

    class Flaky(FakeProvider):
        def search(self, query, window):
            if "greenhouse" in query:
                raise SearchError("rate limited")
            return [res(ZAP)]

    app = create_app({"JOB_RADAR_DB": str(tmp_path / "t.db")}, provider=Flaky({}))
    client = with_one_search(TestClient(app))
    client.post("/api/searches", json={"query": "engineer india site:greenhouse.io"})
    out = client.post("/api/run").json()
    assert out["shown"] == 1 and len(out["errors"]) == 1


def test_csv_export(tmp_path):
    client, _ = make_client(tmp_path, {"engineer india site:jobs.ashbyhq.com": [res(ZAP)]})
    client.post("/api/run")
    text = client.get("/api/export.csv").text
    assert "status,title,company" in text and ZAP in text


def test_country_setting():
    from app.providers import SerperProvider, parse_countries
    assert parse_countries("") == [] and parse_countries(" IN, us ,") == ["in", "us"]

    sent = []

    class P(SerperProvider):
        def _search_one(self, query, window, country):
            sent.append(country)
            return [{"url": "https://x/1", "title": "", "snippet": "", "date": ""}]

    assert P("k").search("q", "d") == [{"url": "https://x/1", "title": "", "snippet": "", "date": ""}]
    assert sent == [None]                      # default: no country sent
    sent.clear()
    assert len(P("k", ["in", "us"]).search("q", "d")) == 1   # merged, no duplicate
    assert sent == ["in", "us"]


# ---------- Google redirect links ----------
GOTO_A = "https://www.google.com/goto?url=CAESeAAA&gsessionid=s1"
GOTO_B = "https://www.google.com/goto?url=CAESdBBB&gsessionid=s1"


def gres(url, title, displayed):
    return {"url": url, "title": title, "snippet": "", "date": "1 hour ago", "displayed": displayed}


def test_redirect_links_are_not_merged_into_one_job(tmp_path):
    client, _ = make_client(tmp_path, {"engineer india site:greenhouse.io": [
        gres(GOTO_A, "Job Application for Sr Software Engineer at Couchbase, Inc.",
             "https://job-boards.greenhouse.io › couchbaseinc › jobs"),
        gres(GOTO_B, "Job Application for Software Engineer, Data at StarTree",
             "https://job-boards.greenhouse.io › startree › jobs"),
        gres(GOTO_B + "x", "Jobs at Smartsheet", "https://job-boards.greenhouse.io › smartsheet"),
    ]})
    out = client.post("/api/run").json()
    assert out["shown"] == 2 and out["skipped_not_a_job"] == 1
    assert sorted(j["company"] for j in out["jobs"]) == ["Couchbase, Inc.", "StarTree"]
    assert all(j["key"].startswith("greenhouse:") for j in out["jobs"])


def test_same_redirect_job_twice_is_one_job(tmp_path):
    t, d = "Senior SDET I", "https://job-boards.greenhouse.io › blinkhealth › jobs"
    client, _ = make_client(tmp_path, {"engineer india site:greenhouse.io": [
        gres(GOTO_A, t, d), gres(GOTO_B, t, d)]})
    assert client.post("/api/run").json()["shown"] == 1


def test_provider_follows_goto_redirect_and_paginates():
    import httpx
    from app.providers import SerperProvider
    real = "https://job-boards.greenhouse.io/couchbaseinc/jobs/123"
    pages_asked = []

    def handler(request):
        if request.url.host == "google.serper.dev":
            import json
            body = json.loads(request.content)
            pages_asked.append(body["page"])
            n = 10 if body["page"] == 1 else 3          # page 1 full, page 2 partial
            return httpx.Response(200, json={"organic": [
                {"link": GOTO_A if i == 0 else f"https://job-boards.greenhouse.io/x/jobs/{body['page']}{i}",
                 "title": f"Job {i}", "displayedLink": "d"} for i in range(n)]})
        if request.url.host == "www.google.com":
            return httpx.Response(302, headers={"location": real})
        return httpx.Response(404)

    p = SerperProvider("key", max_pages=5, transport=httpx.MockTransport(handler))
    results = p.search("q", "d")
    assert pages_asked == [1, 2]                        # stopped after the partial page
    assert len(results) == 12 and results[0]["url"] == real   # same redirect on both pages = 1


def test_unwrap_plain_google_url():
    from app.dedupe import unwrap_google_url
    assert unwrap_google_url("https://www.google.com/url?q=https://jobs.lever.co/a/b&sa=U") == "https://jobs.lever.co/a/b"
    assert unwrap_google_url(GOTO_A) is None


# ---------- cache: repeat runs don't call the API ----------
def test_second_run_reuses_results_without_calling_api(tmp_path):
    client, provider = make_client(tmp_path, {"engineer india site:jobs.ashbyhq.com": [res(ZAP)]})
    first = client.post("/api/run").json()
    second = client.post("/api/run").json()
    assert len(provider.calls) == 1                     # API hit once only
    assert first["from_cache"] == 0 and second["from_cache"] == 1
    assert second["shown"] == 1                          # same jobs shown


def test_marks_apply_to_cached_results(tmp_path):
    client, provider = make_client(tmp_path, {"engineer india site:jobs.ashbyhq.com": [res(ZAP)]})
    key = client.post("/api/run").json()["jobs"][0]["key"]
    client.post("/api/jobs/status", json={"key": key, "status": "rejected"})
    out = client.post("/api/run").json()
    assert len(provider.calls) == 1 and out["shown"] == 0 and out["hidden_already_marked"] == 1


def test_force_and_edited_search_call_api_again(tmp_path):
    client, provider = make_client(tmp_path, {})
    client.post("/api/run")
    client.post("/api/run?force=true")
    assert len(provider.calls) == 2                      # force ignores the cache
    client.patch(f"/api/searches/{client.default_id}", json={"time_window": "w"})
    client.post("/api/run")
    assert provider.calls[-1] == ("engineer india site:jobs.ashbyhq.com", "w")
    assert len(provider.calls) == 3                      # edited search = new search


def test_failed_search_is_not_cached(tmp_path):
    from app.providers import SearchError

    class FailOnce(FakeProvider):
        def search(self, query, window):
            self.calls.append((query, window))
            if len(self.calls) == 1:
                raise SearchError("rate limited")
            return [res(ZAP)]

    app = create_app({"JOB_RADAR_DB": str(tmp_path / "t.db")}, provider=FailOnce({}))
    client = with_one_search(TestClient(app))
    assert len(client.post("/api/run").json()["errors"]) == 1
    assert client.post("/api/run").json()["shown"] == 1   # retried, not served from cache


def test_cache_expires(tmp_path):
    provider = FakeProvider({})
    app = create_app({"JOB_RADAR_DB": str(tmp_path / "t.db"), "CACHE_MINUTES": "0"}, provider=provider)
    client = with_one_search(TestClient(app))
    client.post("/api/run"); client.post("/api/run")
    assert len(provider.calls) == 2                      # 0 = cache off


def test_serper_counts_credits_and_signature():
    import httpx
    from app.providers import SerperProvider

    def handler(request):
        return httpx.Response(200, json={"organic": [], "credits": 1})

    p = SerperProvider("k", ["in"], max_pages=5, transport=httpx.MockTransport(handler))
    p.search("q", "d")
    assert p.credits_used == 1 and p.signature == "serper|gl=in|pages=5"


# ---------- same job as real URL + unresolved redirect (from real exports) ----------
OKTA_REAL = "https://job-boards.greenhouse.io/okta/jobs/8353207"
OKTA_T = "Senior Manager, Site Reliability Engineering"
OKTA_D = "https://job-boards.greenhouse.io › okta › jobs"


def test_redirect_first_then_real_url(tmp_path):
    provider = FakeProvider({})
    app = create_app({"JOB_RADAR_DB": str(tmp_path / "t.db"), "CACHE_MINUTES": "0"}, provider=provider)
    q = "engineer india site:greenhouse.io"
    client = with_one_search(TestClient(app), q)
    provider.by_query[q] = [gres(GOTO_A, OKTA_T, OKTA_D)]
    key = client.post("/api/run").json()["jobs"][0]["key"]
    assert key.startswith("greenhouse:okta:title-")
    client.post("/api/jobs/status", json={"key": key, "status": "rejected"})
    provider.by_query[q] = [gres(OKTA_REAL, OKTA_T, OKTA_D)]
    out = client.post("/api/run").json()
    assert out["shown"] == 0 and out["hidden_already_marked"] == 1     # mark carried over
    rejected = client.get("/api/jobs?view=rejected").json()
    assert len(rejected) == 1 and rejected[0]["url"] == OKTA_REAL       # real link kept
    assert client.get("/api/jobs?view=open").json() == []


def test_company_less_redirect_merges_with_real(tmp_path):
    # Export showed "Community Engineer" twice: real canonical_managed_posts URL and a
    # redirect whose shown path had no company ("job-boards.greenhouse.io › jobs").
    t = "Community Engineer (multiple roles and seniority levels)"
    client, _ = make_client(tmp_path, {"engineer india site:greenhouse.io": [
        gres("https://job-boards.greenhouse.io/canonical_managed_posts/jobs/8374291", t,
             "https://job-boards.greenhouse.io › canonical_managed_posts › jobs"),
        gres(GOTO_B, t, "https://job-boards.greenhouse.io › jobs")]})
    assert client.post("/api/run").json()["shown"] == 1


def test_job_application_title_matches_plain_title(tmp_path):
    client, _ = make_client(tmp_path, {"engineer india site:greenhouse.io": [
        gres("https://job-boards.greenhouse.io/couchbaseinc/jobs/4729241006",
             "Job Application for Sr Software Engineer at Couchbase, Inc.",
             "https://job-boards.greenhouse.io › couchbaseinc › jobs"),
        gres(GOTO_A, "Sr Software Engineer", "https://job-boards.greenhouse.io › couchbaseinc › jobs")]})
    assert client.post("/api/run").json()["shown"] == 1


def test_two_different_jobs_same_company_stay_separate(tmp_path):
    client, _ = make_client(tmp_path, {"engineer india site:greenhouse.io": [
        gres(OKTA_REAL, OKTA_T, OKTA_D),
        gres(GOTO_A, "Senior Software Engineer", OKTA_D)]})
    assert client.post("/api/run").json()["shown"] == 2


# ---------- pagination: don't stop on a short-but-not-last page ----------
def _paging_provider(sizes):
    import httpx, json
    from app.providers import SerperProvider
    asked = []

    def handler(request):
        page = json.loads(request.content)["page"]
        asked.append(page)
        n = sizes[page - 1] if page <= len(sizes) else 0
        return httpx.Response(200, json={"credits": 1, "organic": [
            {"link": f"https://jobs.lever.co/a/{page}-{i}", "title": "t"} for i in range(n)]})
    return SerperProvider("k", max_pages=5, transport=httpx.MockTransport(handler)), asked


def test_short_page_does_not_stop_paging():
    p, asked = _paging_provider([10, 9, 10, 3])
    assert len(p.search("q", "d")) == 32 and asked == [1, 2, 3, 4]


def test_paging_stops_on_repeat_page():
    import httpx
    from app.providers import SerperProvider

    def handler(request):          # Google repeating page 1 forever
        return httpx.Response(200, json={"organic": [
            {"link": f"https://jobs.lever.co/a/{i}", "title": "t"} for i in range(9)]})
    p = SerperProvider("k", max_pages=5, transport=httpx.MockTransport(handler))
    assert len(p.search("q", "d")) == 9 and p.credits_used == 2


def test_redirect_resolved_from_html_body():
    import httpx
    from app.providers import SerperProvider
    real = "https://job-boards.greenhouse.io/okta/jobs/8353207"

    def handler(request):
        if request.url.host == "google.serper.dev":
            return httpx.Response(200, json={"organic": [{"link": GOTO_A, "title": "t"}]})
        return httpx.Response(200, text=f'<meta http-equiv="refresh" content="0;url={real}">')
    p = SerperProvider("k", transport=httpx.MockTransport(handler))
    assert p.search("q", "d")[0]["url"] == real


def test_old_database_is_migrated(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("""CREATE TABLE jobs (key TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL,
        company TEXT NOT NULL, board TEXT NOT NULL, snippet TEXT, google_age TEXT,
        status TEXT NOT NULL DEFAULT 'open', first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
        first_run_id INTEGER, status_changed_at TEXT);
        INSERT INTO jobs VALUES ('greenhouse:okta:8353207','u','Senior Manager, Site Reliability Engineering',
        'Okta','greenhouse','',' ','rejected','t','t',1,NULL);""")
    old.commit(); old.close()
    provider = FakeProvider({"engineer india site:greenhouse.io": [gres(GOTO_A, OKTA_T, OKTA_D)]})
    client = with_one_search(TestClient(create_app({"JOB_RADAR_DB": str(path)}, provider=provider)),
                             "engineer india site:greenhouse.io")
    out = client.post("/api/run").json()
    assert out["shown"] == 0 and out["hidden_already_marked"] == 1   # matched the old rejected row


# ---------- search builder ----------
def test_builder_one_search_per_role_location_site():
    from app.builder import generate
    qs = generate({"roles": ["software engineer", "python"], "locations": ["india", "pune"],
                   "sites": ["greenhouse.io", "jobs.lever.co"], "excludes": ["sales", "account executive"]})
    assert len(qs) == 8
    assert qs[0] == 'software engineer india -sales -"account executive" site:greenhouse.io'
    assert qs[1] == 'software engineer pune -sales -"account executive" site:greenhouse.io'
    assert qs[-1] == 'python pune -sales -"account executive" site:jobs.lever.co'


def test_builder_combined_locations_and_empty_lists():
    from app.builder import generate
    assert generate({"roles": ["python"], "locations": ["india", "pune"], "sites": ["x.io"],
                     "combine_locations": True}) == ["python (india OR pune) site:x.io"]
    assert generate({"roles": [], "locations": [], "sites": ["x.io"], "excludes": ["sales"]}) == ["-sales site:x.io"]
    assert generate({"roles": ["python"], "sites": []}) == []


def test_old_default_lists_upgrade_but_edited_lists_stay(tmp_path):
    import json, sqlite3
    from app import builder
    count = [0]

    def start_with(saved):
        count[0] += 1
        path = tmp_path / f"db{count[0]}.db"
        c = TestClient(create_app({"JOB_RADAR_DB": str(path)}, provider=FakeProvider({})))
        con = sqlite3.connect(path)
        con.execute("UPDATE settings SET value=? WHERE key='builder'", (json.dumps(saved),)); con.commit(); con.close()
        return TestClient(create_app({"JOB_RADAR_DB": str(path)}, provider=FakeProvider({}))).get("/api/builder").json()
    for prev in builder.PREVIOUS_DEFAULT_LISTS:
        up = start_with(dict(prev, time_window="w"))
        assert "GTM engineer" in up["roles"] and "sales" not in up["excludes"]
        assert "engineer" in up["roles"] and "developer" in up["roles"]
        assert up["combine_locations"] is True and up["time_window"] == "w" and len(up["queries"]) == 117
    mine = dict(builder.PREVIOUS_DEFAULT_LISTS[0], roles=["python"], combine_locations=False, time_window="d")
    kept = start_with(mine)
    assert kept["roles"] == ["python"] and kept["queries"][0].startswith("python india -sales")


def test_builder_save_replaces_generated_but_keeps_typed_searches(tmp_path):
    client, _ = make_client(tmp_path, {})
    r = client.put("/api/builder", json={"roles": ["python", " python ", ""], "locations": ["pune"],
                                         "sites": ["jobs.lever.co"], "excludes": [], "time_window": "w"}).json()
    assert r["roles"] == ["python"] and r["queries"] == ["python pune site:jobs.lever.co"]
    assert client.get("/api/builder/defaults").json()["roles"][-2:] == ["engineer", "developer"]
    s = client.get("/api/searches").json()
    assert sorted((x["source"], x["query"], x["time_window"]) for x in s) == [
        ("builder", "python pune site:jobs.lever.co", "w"), ("manual", DEFAULT_Q, "d")]
    assert client.get("/api/builder").json()["roles"] == ["python"]


# ---------- browser-extension run flow ----------
def browser_client(tmp_path):
    app = create_app({"JOB_RADAR_DB": str(tmp_path / "t.db"), "SEARCH_PROVIDER": "browser",
                      "MAX_PAGES_PER_SEARCH": "4"}, provider=FakeProvider({}))
    return with_one_search(TestClient(app))


def test_browser_run_full_flow(tmp_path):
    client = browser_client(tmp_path)
    assert client.post("/api/run").status_code == 400          # server can't run in browser mode
    plan = client.post("/api/runs/start").json()
    assert plan["max_pages"] == 4 and plan["searches"][0]["tbs"] == "qdr:d"
    sid, rid = plan["searches"][0]["id"], plan["run_id"]
    assert client.post("/api/runs/start").status_code == 409  # one run at a time
    client.post(f"/api/runs/{rid}/status", json={"message": "Search 1/1, page 1"})
    cur = client.get("/api/runs/current").json()
    assert cur["active"] and cur["message"] == "Search 1/1, page 1"
    client.post(f"/api/runs/{rid}/page", json={"search_id": sid, "page": 1, "results": [
        res(ZAP, "Sr. Backend Engineer @ Zapier"), res("https://jobs.ashbyhq.com/zapier")]})
    client.post(f"/api/runs/{rid}/page", json={"search_id": sid, "page": 2, "last": True, "results": [
        res(ZAP + "/application"), res("https://jobs.ashbyhq.com/acme/1111")]})
    out = client.post(f"/api/runs/{rid}/finish", json={"errors": []}).json()
    assert out["pages"] == 2 and out["raw_results"] == 4 and out["skipped_not_a_job"] == 1
    assert out["shown"] == 2 and out["new_jobs"] == 2 and out["searches_run"] == 1
    assert client.get("/api/runs/current").json()["active"] is False
    assert client.get(f"/api/runs/{rid}/summary").json()["shown"] == 2
    # Marks hold for browser runs too.
    client.post("/api/jobs/status", json={"key": out["jobs"][0]["key"], "status": "rejected"})
    assert client.post("/api/runs/start").status_code == 400    # already finished recently
    client.post("/api/runs/full-next")
    rid2 = client.post("/api/runs/start").json()["run_id"]
    client.post(f"/api/runs/{rid2}/page", json={"search_id": sid, "last": True, "results": [
        res(ZAP), res("https://jobs.ashbyhq.com/acme/1111")]})
    out2 = client.post(f"/api/runs/{rid2}/finish", json={"stopped": True}).json()
    assert out2["shown"] == 1 and out2["hidden_already_marked"] == 1 and out2["new_jobs"] == 0
    assert out2["errors"] == ["Stopped before all searches finished."]


def test_posting_to_finished_or_unknown_run_is_refused(tmp_path):
    client = browser_client(tmp_path)
    rid = client.post("/api/runs/start").json()["run_id"]
    client.post(f"/api/runs/{rid}/finish", json={})
    assert client.post(f"/api/runs/{rid}/page", json={"search_id": 1}).status_code == 409
    assert client.post("/api/runs/999/finish", json={}).status_code == 409


def test_stale_browser_run_can_be_replaced(tmp_path, monkeypatch):
    import app.main as m
    client = browser_client(tmp_path)
    client.post("/api/runs/start")
    real = m.time.time
    monkeypatch.setattr(m.time, "time", lambda: real() + 600)   # extension died 10 min ago
    assert client.get("/api/runs/current").json()["active"] is False
    assert client.post("/api/runs/start").status_code == 200


def test_browser_plan_interleaves_sites_and_resumes(tmp_path):
    app = create_app({"JOB_RADAR_DB": str(tmp_path / "t.db"), "SEARCH_PROVIDER": "browser"},
                     provider=FakeProvider({}))
    client = TestClient(app)
    client.put("/api/builder", json={"roles": ["python", "backend"], "locations": ["pune"],
                                     "sites": ["greenhouse.io", "jobs.lever.co", "myworkdayjobs.com"],
                                     "excludes": []})
    client.post("/api/searches", json={"query": "typed one site:x.io"})
    plan = client.post("/api/runs/start").json()
    order = [s["query"] for s in plan["searches"]]
    assert order[0] == "typed one site:x.io"                      # typed searches first
    assert [q.split("site:")[1] for q in order[1:]] == [
        "greenhouse.io", "jobs.lever.co", "myworkdayjobs.com"] * 2  # sites in rotation
    rid = plan["run_id"]
    # Two searches finish, then Google blocks the run and it stops.
    for s in plan["searches"][:2]:
        client.post(f"/api/runs/{rid}/page", json={"search_id": s["id"], "last": True, "results": []})
    client.post(f"/api/runs/{rid}/page", json={"search_id": plan["searches"][2]["id"], "results": []})
    out = client.post(f"/api/runs/{rid}/finish", json={"stopped": True}).json()
    assert out["searches_run"] == 2 and out["searches_total"] == 7
    # Next run resumes: only the 5 unfinished searches.
    plan2 = client.post("/api/runs/start").json()
    assert plan2["skipped_recent"] == 2 and len(plan2["searches"]) == 5
    assert {q["query"].split("site:")[1] for q in plan2["searches"][:3]} == {
        "greenhouse.io", "jobs.lever.co", "myworkdayjobs.com"}        # still rotating sites
    client.post(f"/api/runs/{plan2['run_id']}/finish", json={})
    client.post("/api/runs/full-next")                          # Force full re-run
    plan3 = client.post("/api/runs/start").json()
    assert len(plan3["searches"]) == 7 and plan3["skipped_recent"] == 0


def test_summary_counts_jobs_per_site(tmp_path):
    client = browser_client(tmp_path)
    plan = client.post("/api/runs/start").json()
    sid, rid = plan["searches"][0]["id"], plan["run_id"]
    client.post(f"/api/runs/{rid}/page", json={"search_id": sid, "last": True, "results": [
        res(ZAP), res("https://jobs.ashbyhq.com/acme/1111")]})
    out = client.post(f"/api/runs/{rid}/finish", json={}).json()
    assert out["jobs_by_site"] == {"jobs.ashbyhq.com": 2}


# ---------- site filter, Workday, empty-search warning (from live Google test, Dec 7) ----------
def test_off_site_results_are_dropped(tmp_path):
    # Google sometimes ignores site: and returns news/videos.
    client, _ = make_client(tmp_path, {"engineer india site:myworkdayjobs.com": [
        res("https://www.hotstar.com/in/sports/cricket/live", "Majhi Mumbai vs Ahmedabad Lions"),
        gres(GOTO_A, "DevOps Engineer 1 - Myworkdayjobs.com",
             "https://illumina.wd1.myworkdayjobs.com › job › DevOp..."),
        gres(GOTO_B, "Some video", "https://www.youtube.com › watch")]})
    out = client.post("/api/run").json()
    assert out["shown"] == 1 and out["skipped_not_a_job"] == 2
    job = out["jobs"][0]
    assert job["board"] == "workday" and job["title"] == "DevOps Engineer 1"
    assert job["key"] == "workday:illumina:title-devops-engineer-1"


def test_workday_real_url_keys():
    from app.dedupe import canonical_key, board_for_host
    u = "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/India-Bengaluru/Senior-Engineer_JR1234567"
    assert canonical_key(u) == "workday:nvidia:jr1234567"
    assert canonical_key(u + "/apply") == "workday:nvidia:jr1234567"
    assert canonical_key("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite") is None
    assert board_for_host("intel.wd1.myworkdayjobs.com") == "workday"


def test_site_with_subdomains_is_kept(tmp_path):
    client, _ = make_client(tmp_path, {"engineer india site:greenhouse.io": [
        res("https://job-boards.greenhouse.io/okta/jobs/1"), res("https://boards.eu.greenhouse.io/x/jobs/2")]})
    assert client.post("/api/run").json()["shown"] == 2


def test_zero_result_searches_are_counted(tmp_path):
    client = browser_client(tmp_path)
    client.post("/api/searches", json={"query": "python site:jobs.lever.co"})
    plan = client.post("/api/runs/start").json()
    rid = plan["run_id"]
    a, b = plan["searches"][0]["id"], plan["searches"][1]["id"]
    client.post(f"/api/runs/{rid}/page", json={"search_id": a, "results": [res(ZAP)]})
    client.post(f"/api/runs/{rid}/page", json={"search_id": a, "last": True, "results": []})
    client.post(f"/api/runs/{rid}/page", json={"search_id": b, "last": True, "results": []})
    out = client.post(f"/api/runs/{rid}/finish", json={}).json()
    assert out["zero_result_searches"] == 1 and out["searches_run"] == 2
