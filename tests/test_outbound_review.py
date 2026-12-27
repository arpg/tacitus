"""The outbound-web review flags what the user chose and clears otherwise.

Picks: blocked (SSRF guard), errored (count), exfil-shaped URLs (an
address, user info or an unclear host, a long or encoded path segment,
query name, query value or DNS label), many
subdomains, volume spikes and unusual volume, new hosts, poll names and
tampering with the ea-bot log. Each log keeps its own byte-offset cursor.
It always returns a line so the daily review is visibly running.
"""
from __future__ import annotations

import base64
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))
import outbound_review as R  # noqa: E402
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_owner_hosts(monkeypatch):
    """No test reads an owner-private host list from the host it runs on."""
    monkeypatch.setattr(R, "_OWNER_HOSTS", {"token_hosts": frozenset(),
                                            "id_path_hosts": frozenset(),
                                            "id_query_hosts": frozenset(),
                                            "own_addresses": frozenset()})


def _rec(event, url="https://example.com/a", host="example.com", **kw):
    return {"ts": kw.pop("ts", "2026-09-28T10:00:00Z"), "event": event,
            "url": url, "host": host, **kw}


def test_exfil_flags_only_an_email_in_the_url():
    assert R.exfil_reason("https://en.wikipedia.org/wiki/Robotics") == ""
    assert R.exfil_reason("https://www.google.com/search?q=snow+radar") == ""
    assert "email" in R.exfil_reason("https://x.com/p?to=mika.kowalczyk75@example.edu")
    # long OAuth-style URLs and base64 tokens do NOT flag (they are normal)
    assert R.exfil_reason("https://login.microsoftonline.com/" + "a" * 1500) == ""
    assert R.exfil_reason("https://x.com/cb?code=" + "QWxs" * 30) == ""
    # but length is tracked as an informational signal
    assert R.long_url("https://x.com/" + "a" * 400) is True
    assert R.long_url("https://x.com/short") is False


def test_analyze_flags_blocked_exfil_and_spikes():
    recs = [_rec("fetch", host="a.com")] * 3
    recs += [_rec("blocked", url="http://169.254.169.254/latest/meta-data",
                  host="169.254.169.254", reason="link-local address")]
    recs += [_rec("error", reason="Timeout")] * 4
    recs += [_rec("fetch", url="https://out.co/p?to=mika.kowalczyk75@example.edu", host="out.co")]
    recs += [_rec("fetch", url="https://ok.co/" + "/".join(["section"] * 60), host="ok.co")]
    recs += [_rec("fetch", host="loud.com")] * 31
    rep = R.analyze(recs, spike_n=30)
    assert rep["fetches"] == 3 + 1 + 1 + 31
    assert rep["long_urls"] == 1
    assert rep["errored"] == 4 and len(rep["errored_sample"]) == 3
    assert [b["reason"] for b in rep["blocked"]] == ["link-local address"]
    assert [e["host"] for e in rep["exfil"]] == ["out.co"]
    assert rep["spikes"] == [("loud.com", 31)]
    assert R.has_flags(rep) is True


def test_analyze_all_clear():
    rep = R.analyze([_rec("fetch", host="a.com"), _rec("done"), _rec("error", reason="x")])
    assert not R.has_flags(rep)
    line = R.render(rep, window="today")
    assert "Outbound web review (today)" in line and "Nothing looked off" in line
    assert "1 failed" in line


def test_render_lists_each_flag():
    rep = R.analyze(
        [_rec("blocked", host="10.0.0.1", reason="private address"),
         _rec("fetch", url="https://o.co/?to=rio.sorensen85@example.com", host="o.co")] +
        [_rec("fetch", host="loud.com")] * 40, spike_n=30)
    out = R.render(rep)
    assert "BLOCKED `10.0.0.1`: `private address`" in out
    assert "CHECK URL" in out and "o.co" in out
    assert "HIGH VOLUME `loud.com`: 40" in out


def test_read_records_windows_by_ts(tmp_path):
    log = tmp_path / "fetch-url.log"
    lines = [json.dumps(_rec("fetch", ts="2026-09-27T10:00:00Z")),
             json.dumps(_rec("fetch", ts="2026-09-28T10:00:00Z")),
             "{not valid json",
             json.dumps(_rec("blocked", ts="2026-09-28T12:00:00Z", reason="x"))]
    log.write_text("\n".join(lines) + "\n")
    recs = R.read_records("2026-09-28T00:00:00Z", path=log)
    assert [r["event"] for r in recs] == ["fetch", "blocked"]
    assert R.latest_ts(recs) == "2026-09-28T12:00:00Z"
    assert len(R.read_records(None, path=log)) == 3   # None = all valid lines
    assert R.read_records(None, path=tmp_path / "missing.log") == []


# --- the model's own WebFetch and WebSearch (web_tool_log) -------------------

import pytest  # noqa: E402
import resident_io  # noqa: E402
import web_tool_log as W  # noqa: E402


def _web(event, ts="2026-09-28T10:00:00Z", lane="mono", **kw):
    return {"ts": ts, "event": event, "lane": lane, "run_id": "r1", **kw}


def test_the_web_tool_record_keeps_the_url_or_the_query_and_skips_other_tools(tmp_path):
    log = tmp_path / "web-tools.jsonl"
    W.note("WebFetch", {"url": "https://Example.org/p?q=1", "prompt": "summarise"},
           lane="mono", run_id="run-1", path=log)
    W.note("WebSearch", {"query": "snow radar", "allowed_domains": ["nasa.gov"]},
           lane="cron:morning-briefing", path=log)
    W.note("Bash", {"command": "ls"}, path=log)
    W.note("WebFetch", "not a dict", path=tmp_path / "no-dir" / "x.jsonl")  # never raises
    recs = [json.loads(ln) for ln in log.read_text().splitlines()]
    assert [r["event"] for r in recs] == ["webfetch", "websearch"]
    assert recs[0]["host"] == "example.org" and recs[0]["run_id"] == "run-1"
    assert "prompt" not in recs[0]
    assert recs[1]["query"] == "snow radar" and recs[1]["allowed_domains"] == ["nasa.gov"]
    assert (log.stat().st_mode & 0o777) == 0o600


B64 = "U2VjcmV0IG1lZXRpbmcgbm90ZXMgZm9yIDIwMjY"


@pytest.mark.parametrize("rec,why", [
    (_web("webfetch", url="https://en.wikipedia.org/wiki/Simultaneous_localization_and_mapping"), ""),
    (_web("webfetch", url="https://github.com/arpg/x/commit/" + "0123456789abcdef" * 2 + "01234567"), ""),
    (_web("webfetch", url="https://www.nsf.gov/pubs/2026/nsf26501/nsf26501.htm?WT.mc_id=USNSF_25"), ""),
    (_web("webfetch", url="https://site.example/The-2024-Robotics-Workshop-Agenda-And-Speakers-Page"), ""),
    (_web("websearch", query="ICRA 2027 submission deadline"), ""),
    (_web("webfetch", url="https://x.example/c?to=mika.kowalczyk75%40example.edu"), "email address"),
    (_web("webfetch", url="https://x.example/c?d=" + "abc" * 80), "query string of"),
    (_web("webfetch", url="https://x.example/c?d=" + B64), "encoded payload"),
    (_web("webfetch", url="https://x.example/" + B64 + "/a.png"), "encoded payload"),
    (_web("webfetch", url="https://x.example/c?h=" + "deadbeef" * 5), "encoded payload"),
    (_web("webfetch", url="https://x.example/c?t=" + "%41%42" * 8), "encoded payload"),
    (_web("websearch", query="rio.sorensen85@example.com contract"), "email address"),
    (_web("websearch", query="x " * 120), "search of"),
    (_web("websearch", query=B64), "encoded payload"),
])
def test_model_web_requests_flag_emails_long_queries_and_encoded_payloads(rec, why):
    got = R.web_tool_reason(rec)
    assert (why in got) if why else got == ""


def test_the_review_reports_model_web_requests_and_a_web_tool_in_a_cron_lane():
    recs = [_web("webfetch", url="https://a.example/x", host="a.example"),
            _web("webfetch", url="https://out.example/?d=" + B64, host="out.example"),
            _web("websearch", query="snow radar"),
            _web("websearch", query="snow radar", lane="cron:morning-briefing")]
    rep = R.analyze([])
    rep.update(R.analyze_web_tools(recs))
    assert (rep["web_fetches"], rep["web_searches"], rep["web_hosts"]) == (2, 2, 2)
    assert [e["host"] for e in rep["web_exfil"]] == ["out.example"]
    assert rep["web_cron_lanes"] == ["cron:morning-briefing"]
    assert R.has_flags(rep)
    out = R.render(rep, window="today")
    assert "Model web tools: 2 WebFetch to 2 host(s), 2 WebSearch." in out
    assert "CHECK WebFetch (encoded payload in the URL) in `mono`" in out
    assert "WEB TOOL IN A CRON LANE `cron:morning-briefing`" in out
    clear = R.analyze([])
    clear.update(R.analyze_web_tools(recs[:1] + recs[2:3]))
    assert not R.has_flags(clear) and "Nothing looked off" in R.render(clear)


def test_the_web_tool_log_windows_by_ts_and_is_never_read_from_resident_space(tmp_path, monkeypatch):
    log = tmp_path / "web-tools.jsonl"
    log.write_text("\n".join([json.dumps(_web("webfetch", ts="2026-09-27T10:00:00Z", url="u1")),
                              "{broken",
                              json.dumps(_web("websearch", ts="2026-09-28T10:00:00Z", query="q"))])
                   + "\n")
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    assert [r["event"] for r in R.read_web_records("2026-09-28T00:00:00Z", path=log)] == ["websearch"]
    assert len(R.read_web_records(None, path=log)) == 2
    assert R.read_web_records(None, path=tmp_path / "missing.jsonl") == []
    # an owner process does not take a copy that sits in ea-bot space
    monkeypatch.setattr(resident_io, "_owner_check", lambda: True)
    monkeypatch.setattr(R._owner_trust, "ea_dir", lambda: tmp_path)
    assert R.read_web_records(None, path=log) == []


# --- exfil shapes in path segments, query values and DNS labels --------------

HEX40 = "0123456789abcdef" * 2 + "01234567"


@pytest.mark.parametrize("url", [
    "https://en.wikipedia.org/wiki/Simultaneous_localization_and_mapping",
    "https://github.com/arpg/x/commit/" + HEX40,
    "https://www.nsf.gov/pubs/2026/nsf26501/nsf26501.htm?WT.mc_id=USNSF_25",
    "https://site.example/The-2024-Robotics-Workshop-Agenda-And-Speakers-Page",
    "https://site.example/ICRA2027-CameraReady-Paper123",
    "https://docs.google.com/document/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit?usp=sharing",
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "https://example.edu/events/2026/10/camera-ready?utm_source=newsletter&utm_medium=email"
    "&utm_campaign=fall2026",
    "https://api.cal.com/v2/slots?eventTypeSlug=30min&username=jdoe&start=2026-10-20"
    "&timeZone=America%2FDenver",
    "https://arxiv.org/abs/2410.12345",
    "https://d1a2b3c4d5e6f7.cloudfront.net/assets/app.css",
    "https://forms.example.org/r/3f2a9c1d-7e8b-4a6f-9c1d-7e8b4a6f9c1d",
    "https://www.when2meet.com/?12345678-AbCdE",
    "https://my-load-balancer-1234567890.us-west-2.elb.amazonaws.com/health",
    "https://ec2-203-0-113-25.compute-1.amazonaws.com/",
    "https://login.microsoftonline.com/common/oauth2/authorize?client_id=abc&state=" + B64,
    "https://news.example.org/?redirect=https://example.com/a",
])
def test_ordinary_urls_do_not_flag(url):
    assert R.exfil_reason(url) == ""


@pytest.mark.parametrize("url", [
    # commit ids, content hashes and slugs with numbers in them
    "https://github.com/arpg/x/blob/" + "0123456789abcdef" * 2 + "01234567/README.md",
    "https://github.com/arpg/x/compare/" + "a1b2c3d4e5" * 4 + "..." + "f6e5d4c3b2" * 4,
    "https://gitlab.com/g/p/-/commit/" + "0123456789abcdef" * 4,
    "https://raw.githubusercontent.com/arpg/x/" + "0123456789abcdef" * 4 + "/setup.py",
    "https://cdn.example.com/assets/main.3f2a9c1d7e8b4a6f.js",
    "https://cdn.example.com/static/js/chunk-vendors.3f2a9c1d7e8b4a6f9c1d.js?v=20261019",
    "https://example.org/papers/10.1109/ICRA48891.2023.10160123",
    "https://example.edu/news/the-department-of-computer-science-announces-new-faculty-2026",
    "https://example.com/internationalizationandlocalizationguide2026",
    "https://example.com/proceedingsoftheinternationalconference2027volume3",
    "https://example.com/files/3f2a9c1d-7e8b-4a6f-9c1d-7e8b4a6f9c1d/report.pdf",
    "https://zenodo.org/records/12345678/files/data_2026-10-19.csv?download=1",
    "https://www.example.com/search?q=snow+radar+2026&page=2",
])
def test_hashes_and_slugs_with_numbers_do_not_flag_in_either_check(url):
    assert R.exfil_reason(url) == ""
    assert R.web_tool_reason({"event": "webfetch", "url": url}) == ""


HEX64 = "0123456789abcdef" * 4
B32_90 = "nbswy3dpeb3w64tmmqqgc3tdnfxgo5bamfxgiidxn5zgyzbamjqxgzjthiqgcytdmrswmz3inf2gs3dnmfxgg3dpm4"


@pytest.mark.parametrize("url,why", [
    ("https://x.example/d/" + HEX64, "hex run of 64"),
    ("https://x.example/d/" + "deadbeef" * 6, "hex run of 48"),
    ("https://x.example/d/" + "-".join(["deadbeefdeadbeef"] * 3), "hex run of 48"),
    ("https://x.example/a/" + "/".join(["0123456789abcdef0123456789abcdef"] * 3),
     "hex runs of 96 characters across the path"),
    ("https://x.example/c?h=" + HEX64, "hex run of 64 characters in a query value"),
    ("https://github.com/attacker/x/" + HEX64 + "ff", "hex run of 66"),     # not a commit id
    ("https://x.example/" + B32_90 + "/a.png", "base32-like run in the path"),
    ("https://x.example/?d=" + B32_90.upper() + "====", "base32-like run in a query value"),
    ("https://x.example/" + B32_90[:40], "base32-like run"),
])
def test_hex_and_base32_payloads_flag(url, why):
    assert why in R.exfil_reason(url)
    assert R.web_tool_reason({"event": "webfetch", "url": url})


def test_a_tenant_host_is_exempt_only_when_the_owner_names_it(monkeypatch):
    payload = "https://attacker.sharepoint.com/sites/x/" + B64
    assert R.exfil_reason(payload) == "encoded path segment"            # any tenant: checked
    assert "email" in R.exfil_reason("https://attacker.sharepoint.com/?to=pat%40example.edu")
    assert R.exfil_reason("https://attacker.zoom.us/x/" + B64) == "encoded path segment"
    monkeypatch.setattr(R, "_OWNER_HOSTS", {
        "token_hosts": frozenset({"ours.sharepoint.com"}),
        "id_path_hosts": frozenset({"ours.zoom.us"}), "id_query_hosts": frozenset(),
        "own_addresses": frozenset()})
    assert R.exfil_reason("https://ours.sharepoint.com/sites/x/" + B64) == ""
    assert R.exfil_reason(payload) == "encoded path segment"             # exact, not suffix
    assert R.exfil_reason("https://sub.ours.sharepoint.com/sites/x/" + B64)
    assert R.exfil_reason("https://ours.zoom.us/rec/" + B64) == ""
    # the email check runs on every host, the owner's tenant included
    assert "email" in R.exfil_reason("https://ours.sharepoint.com/?to=pat%40example.edu")
    assert "email" in R.exfil_reason("https://login.microsoftonline.com/?login_hint=pat%40example.edu")


SAFELINK = ("https://nam02.safelinks.protection.outlook.com/?url=https%3A%2F%2Fexample.com%2Fa"
            "&data=05%7C01%7Cpat%40example.edu%7C" + B64)


def test_safe_links_may_name_only_the_owners_own_mailbox(monkeypatch):
    assert "email" in R.exfil_reason(SAFELINK)                          # no list: flagged
    monkeypatch.setattr(R, "_OWNER_HOSTS", {"token_hosts": frozenset(),
                                            "id_path_hosts": frozenset(),
                                            "id_query_hosts": frozenset(),
                                            "own_addresses": frozenset({"pat@example.edu"})})
    assert R.exfil_reason(SAFELINK) == ""
    other = SAFELINK.replace("pat%40example.edu", "rio.sorensen85%40example.com")
    assert "email" in R.exfil_reason(other)
    elsewhere = SAFELINK + "&to=pat%40example.edu"                    # only in data=
    assert "email" in R.exfil_reason(elsewhere)
    assert "email" in R.exfil_reason("https://x.example/?to=pat%40example.edu")


def test_the_owner_host_list_is_read_only_owner_side(tmp_path, monkeypatch):
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    (priv / R.OWNER_HOSTS_FILE).write_text(json.dumps({
        "token_hosts": ["Ours.SharePoint.com", "not a host", 3],
        "id_path_hosts": ["ours.zoom.us"],
        "id_query_hosts": ["Ours-My.SharePoint.com", "*.sharepoint.com", ".sharepoint.com"],
        "own_addresses": ["Pat@Example.edu", "nope"]}))
    (priv / R.OWNER_HOSTS_FILE).chmod(0o600)
    monkeypatch.setattr(R._owner_trust, "private_dir", lambda: priv)
    monkeypatch.setattr(R, "_OWNER_HOSTS", None)
    monkeypatch.setattr(R._owner_trust, "is_owner_process", lambda: False)
    assert R.owner_hosts()["token_hosts"] == frozenset()                # not an owner process
    assert R.owner_hosts()["id_query_hosts"] == frozenset()
    monkeypatch.setattr(R, "_OWNER_HOSTS", None)
    monkeypatch.setattr(R._owner_trust, "is_owner_process", lambda: True)
    got = R.owner_hosts()
    assert got["token_hosts"] == {"ours.sharepoint.com"}
    assert got["id_path_hosts"] == {"ours.zoom.us"}
    assert got["id_query_hosts"] == {"ours-my.sharepoint.com"}          # no wildcard, no suffix
    assert got["own_addresses"] == {"pat@example.edu"}
    monkeypatch.setattr(R, "_OWNER_HOSTS", None)
    (priv / R.OWNER_HOSTS_FILE).chmod(0o666)                          # fails the owner checks
    assert R.owner_hosts()["token_hosts"] == frozenset()
    assert R.owner_hosts()["id_query_hosts"] == frozenset()


TENANT = "ours-my.sharepoint.com"
SHARE_TOKEN = "w" + "3f2a9c1d7e8b4a6f" * 2
FOLDER = ("/personal/pat_example_edu/Documents/Field work/Snow survey and radar notes"
          "/Reports for the spring review/Drafts with comments from the whole group"
          "/Second round of figures and tables")
FILE = FOLDER + "/Summary of results.pdf"


def _q(host=TENANT, page="/personal/pat_example_edu/_layouts/15/onedrive.aspx", **values):
    return f"https://{host}{page}?" + "&".join(
        f"{k}={R.urllib.parse.quote(v, safe='')}" for k, v in values.items())


@pytest.fixture
def query_host(monkeypatch):
    monkeypatch.setitem(R._OWNER_HOSTS, "id_query_hosts", frozenset({TENANT}))


def test_a_plain_file_path_in_a_query_value_is_no_flag_on_a_listed_host(query_host):
    assert R.LONG_COMPONENT < len(FOLDER) < len(FILE) <= R.QUERY_PATH_MAX
    assert R.exfil_reason(_q(id=FILE, parent=FOLDER, ga="1")) == ""
    # two of them in one URL and no more, whatever their names
    assert "query value of" in R.exfil_reason(_q(id=FILE, parent=FOLDER, more=FOLDER))
    # the same URL on any other host, a host under the listed one included
    for host in ("example-my.sharepoint.com", "a." + TENANT, TENANT + ".attacker.example"):
        assert f"query value of {len(FILE)}" in R.exfil_reason(_q(host, id=FILE))


@pytest.mark.parametrize("value", [
    FILE[1:],                                                    # not a path from the root
    "/" + FILE,                                                  # a host, not a path
    "/" + "a word " * 28,                                        # one name only
    *(FILE + c + "x" for c in '?"*:<>\\|'),                      # a path with its own query
    FILE.replace(" ", "%20"),                                    # encoded a second time
    FILE.replace("/Documents", "/pat%40example.edu"),
    *(FILE.replace("/Documents", "/pat" + at + "example.edu")    # an address in disguise
      for at in ("\uff20", "\ufe6b", "@/", " @ ", "&#64;")),
    FILE + "\u200b", FILE + "\n",
    FILE + "//x", FILE + "/../x",
    "/files" + "/a plain name" * 40,                             # past QUERY_PATH_MAX
    "/files/" + "a" * 170 + "/x",                                # and names that read as data
    FOLDER + "/" + B64, FOLDER + "/" + HEX64, FOLDER + "/" + B32_90[:40],
    FOLDER + "/" + "/".join(["0123456789abcdef"] * 6),
])
def test_a_long_value_that_is_more_than_a_plain_path_still_flags(query_host, value):
    assert len(value) > R.LONG_COMPONENT
    assert "query value" in R.exfil_reason(_q(id=value))


def test_base64_cut_into_short_names_still_flags(query_host):
    # each name is too short to judge alone; the value as a whole is not
    data = "".join(base64.b64encode(hashlib.sha256(bytes([i])).digest()).decode().strip("=")
                   for i in range(5)).replace("/", "x")
    value = "/" + "/".join(data[i:i + 20] for i in range(0, len(data), 20))
    assert R.LONG_COMPONENT < len(value) <= R.QUERY_PATH_MAX
    assert not any(R.opaque_token(n) or R.encoded_run(n) for n in value.split("/"))
    assert R.exfil_reason(_q(id=value)) == "encoded query value"


def test_a_path_value_may_be_400_characters_and_no_longer(query_host):
    value = (FOLDER + "/a plain name" * 40)[:399] + "x"
    assert R.exfil_reason(_q(id=value)) == ""
    assert R.exfil_reason(_q(id=value + "x")) == "query value of 401 characters"


@pytest.mark.parametrize("authority", ["pat:@" + TENANT, "@" + TENANT, TENANT + ":8443"])
def test_a_url_that_names_more_than_the_listed_host_gets_no_exemption(query_host, authority):
    assert R.exfil_reason(_q(id=FILE)) == "" == R.exfil_reason(_q(TENANT.upper(), id=FILE))
    plain = "@" not in authority
    assert ("query value of" if plain else "user info") in R.exfil_reason(_q(authority, id=FILE))
    assert ("base32" if plain else "user info") in R.exfil_reason(_q(authority, d=SHARE_TOKEN))


def test_the_hex_in_a_path_value_adds_to_the_hex_in_the_urls_own_path(query_host):
    ids = "/0123456789abcdef/0123456789abcdef/0123456789abcdef"
    assert R.exfil_reason(_q(page=ids)) == "" == R.exfil_reason(_q(id=FOLDER + ids))
    assert "hex runs of 96" in R.exfil_reason(_q(page=ids, id=FOLDER + ids))


def test_one_sharing_token_in_a_query_value_is_no_flag_on_a_listed_host(query_host):
    link = "/:w:/r/personal/pat_example_edu/Documents/notes.docx"
    url = _q(page=link, d=SHARE_TOKEN, csf="1", web="1", e="aBcD12")
    assert R.exfil_reason(url) == ""
    assert R.exfil_reason(_q(page=link, d=SHARE_TOKEN, id=FILE)) == ""
    assert "base32" in R.exfil_reason(url.replace(TENANT, "example-my.sharepoint.com"))
    # one in a URL; a longer one, another alphabet and any other payload are flags
    assert "base32" in R.exfil_reason(_q(page=link, d=SHARE_TOKEN, e=SHARE_TOKEN))
    for value in (SHARE_TOKEN + "a1", SHARE_TOKEN[:-1] + "z", SHARE_TOKEN.upper(),
                  B64, HEX64, B32_90[:33]):
        assert "query value" in R.exfil_reason(_q(page=link, d=value)), value


def test_a_listed_host_keeps_the_email_and_the_path_checks(query_host):
    assert "email" in R.exfil_reason(_q(id=FOLDER + "/pat@example.edu"))
    assert "email" in R.exfil_reason(_q(d=SHARE_TOKEN, to="pat@example.edu"))
    assert R.exfil_reason(_q(page="/x/" + B64, id=FILE)) == "encoded path segment"
    assert "path segment of 200" in R.exfil_reason(_q(page="/" + "a" * 200, id=FILE))


def test_a_webfetch_url_gets_no_exemption_on_a_listed_host(query_host):
    # raw slashes and short enough that the query's own length is no flag
    path = FOLDER.replace(" ", "-")[:180]
    url = f"https://{TENANT}/x?id={path}"
    assert R.exfil_reason(url) == ""
    assert R.web_tool_reason({"event": "webfetch", "url": url}) == "query value of 180 characters"
    for url in (_q(d=SHARE_TOKEN), _q(id=FILE, parent=FOLDER)):
        assert R.web_tool_reason({"event": "webfetch", "url": url})


@pytest.mark.parametrize("url,why", [
    ("https://x.example/c?d=" + B64, "encoded query value"),
    ("https://x.example/" + B64 + "/a.png", "encoded path segment"),
    ("https://x.example/p/" + "a" * 200, "path segment of 200"),
    ("https://x.example/?v=" + "word+" * 40, "query value of 200"),
    ("https://x.example/c?to=pat%40example.edu", "email address"),
    ("https://mfrggzdfmztwq2lknnwg23tpobyxe43uov3ho6dzpi.attacker.example/", "DNS label of 42"),
    ("https://nbswy3dpeb3w64tmmqqgc3tdnfxgo5a.attacker.example/x", "encoded DNS label"),
    ("https://3f2a9c1d7e8b4a6f9c1d7e8b4a6f9c1d.attacker.example/x", "encoded DNS label"),
])
def test_data_in_a_path_a_value_or_a_label_flags(url, why):
    assert why in R.exfil_reason(url)
    assert R.web_tool_reason({"event": "webfetch", "url": url})


@pytest.mark.parametrize("host", ["x.example", "login.microsoftonline.com", TENANT])
@pytest.mark.parametrize("authority,why", [
    ("name@{}", "user info"), ("name:word@{}", "user info"), (":word@{}", "user info"),
    (":@{}", "user info"), ("@{}", "user info"), ("{} .example", "host"), ("{}:99999", "port"),
])
def test_an_unclear_host_part_flags_on_every_host(query_host, host, authority, why):
    url = f"https://{authority.format(host)}/a"
    assert R.exfil_reason(f"https://{host}/a") == ""
    for got in (R.exfil_reason(url), R.web_tool_reason({"event": "webfetch", "url": url})):
        assert why in got or got == "email address in the URL"
        assert "word" not in got


def test_an_at_sign_after_the_host_part_is_no_user_info():
    for url in ("https://x.example/@name/post", "https://x.example/a?by=@name", "https://x.example/a#@name"):
        assert R.exfil_reason(url) == "" == R.web_tool_reason({"event": "webfetch", "url": url})


@pytest.mark.parametrize("query,why", [
    (B64, "encoded query name"), (B64 + "=", "encoded query name"), (B64 + "=1", "encoded query name"),
    ("a=1&" + B64 + "=1", "encoded query name"), ("a" * 200 + "=1", "query name of 200 characters"),
    ("https://o.example/" + B64, "in a query name"), ("https://o.example/a?" + B64 + "=", "in a query name"),
    ("https://o.example/a%23" + B64, "encoded query name"), ("https://github.com/" + B64, "in a query name"),
    ("https://login.microsoftonline.com/" + B64, "in a query name"), ("https://o.example:0/", "port is out of range"),
    ("deadbeef" * 8, "in a query name"), ("mfrggzdfmztwq2lknnwg23tpobyxe43uov3ho6dzpi=1", "in a query name"),
])
def test_data_in_a_query_name_flags(query_host, query, why):
    assert why in R.exfil_reason("https://x.example/c?" + query)
    assert why in R.exfil_reason(f"https://{TENANT}/c?" + query)
    assert R.web_tool_reason({"event": "webfetch", "url": "https://x.example/c?" + query})


@pytest.mark.parametrize("query", [
    "12345678-AbCdE", "utm_source=newsletter&mc_id", "filters%5Bcategory%5D%5B%5D=events", "page",
    "https://other.example/a/plain/page", "https://other.example/a/page?id=12%23top", "PreviewStatusCategory=1", "wpv_post_search=snow",
])
def test_an_ordinary_query_name_does_not_flag(query):
    assert R.exfil_reason("https://x.example/c?" + query) == ""


def test_a_webfetch_to_an_encoded_dns_label_flags():
    rec = _web("webfetch", url="https://nbswy3dpeb3w64tmmqqgc3tdnfxgo5a.attacker.example/x")
    assert R.web_tool_reason(rec) == "encoded DNS label"


def test_entropy_and_the_opaque_token_rule():
    assert R.entropy("") == 0 and R.entropy("aaaa") == 0
    assert R.opaque_token(B64) and R.opaque_token("x8Fq2LmP9rT4vW7yB3nK6cJ1")
    assert not R.opaque_token(HEX40)                                # hex ids
    assert not R.opaque_token("3f2a9c1d-7e8b-4a6f-9c1d-7e8b4a6f9c1d")
    assert not R.opaque_token("Simultaneous_localization_and_mapping")
    assert not R.opaque_token("QWxs" * 30)                          # repeats: low entropy


def test_many_subdomains_new_hosts_and_unusual_volume():
    counts = {f"h{i}.attacker.example": 1 for i in range(13)}
    counts.update({"en.wikipedia.org": 3, "docs.google.com": 2, "drive.google.com": 1,
                   "loud.example": 40, "steady.example": 4, "fresh.example": 12})
    history = {"en.wikipedia.org": {"first": "2026-09-01", "last": "2026-10-18",
                                    "days": {"2026-10-16": 2, "2026-10-17": 3, "2026-10-18": 4}},
               "docs.google.com": {"first": "2026-09-01", "last": "2026-10-18", "days": {}},
               "drive.google.com": {"first": "2026-09-01", "last": "2026-10-18", "days": {}},
               "loud.example": {"first": "2026-09-01", "last": "2026-10-18",
                                "days": {"2026-10-16": 1, "2026-10-17": 2, "2026-10-18": 1}},
               "steady.example": {"first": "2026-09-01", "last": "2026-10-18",
                                  "days": {"2026-10-16": 4, "2026-10-17": 4, "2026-10-18": 4}}}
    for i in range(13):
        history[f"h{i}.attacker.example"] = {"first": "2026-10-18", "last": "2026-10-18", "days": {}}
    got = R.analyze_hosts(counts, history, "2026-10-19")
    assert got["subdomains"] == [("attacker.example", 13)]
    assert got["new_hosts"] == [("fresh.example", 12)]
    assert got["new_host_volume"] == [("fresh.example", 12)]
    assert [v[0] for v in got["volume"]] == ["loud.example"]
    # with no history yet nothing is new
    assert R.analyze_hosts(counts, None, "2026-10-19")["new_hosts"] == []
    assert R.registrable("a.b.example.co.uk") == "example.co.uk"
    assert R.registrable("cs.colorado.edu") == "colorado.edu"


def test_the_host_history_rolls_and_prunes():
    hist = R.update_history(None, {"a.example": 2}, "2026-10-19", seen={"b.example"})
    assert hist["a.example"]["days"] == {"2026-10-19": 2} and "b.example" in hist
    hist["old.example"] = {"first": "2026-01-01", "last": "2026-01-02", "days": {"2026-01-02": 1}}
    hist = R.update_history(hist, {"a.example": 1}, "2026-11-10")
    assert "old.example" not in hist
    assert hist["a.example"]["days"] == {"2026-11-10": 1}               # older than 14 days rolled


def test_the_post_lists_new_hosts_polls_and_writer_briefs_compactly():
    rep = R.analyze([_rec("fetch", host=f"n{i}.example") for i in range(12)]
                    + [{"ts": "2026-10-19T08:00:00Z", "event": "poll_submit",
                        "host": "www.when2meet.com", "poll_id": "123-Ab", "name": "Kit Lane",
                        "slots": 4, "bytes": 90, "outcome": "ok"}])
    rep.update(R.analyze_web_tools([]))
    rep.update(R.analyze_briefs([{"event": "remote_brief", "brief_chars": 300, "sent_chars": 5000},
                                 {"event": "remote_brief", "brief_chars": 100, "sent_chars": 900}]))
    rep.update(R.analyze_hosts(rep["host_counts"], {}, "2026-10-19"))
    R.analyze_polls(rep, None)
    out = R.render(rep)
    assert "Nothing looked off" in out
    assert "First seen today (12): " in out and "(+2 more)" in out
    # no owner-private profile.json: the names are listed, marked unchecked
    assert ("Polls: 1 submission(s) to `www.when2meet.com`, under `Kit Lane` (names "
            "unchecked: no owner-private profile.json to compare with).") in out
    assert "Remote writer: 2 brief(s), 400 characters of brief, 5900 characters sent" in out
    R.analyze_polls(rep, "Robin Vale")
    assert R.has_flags(rep)
    out = R.render(rep)
    assert "POLL NAME `www.when2meet.com` `123-Ab`: submitted as `Kit Lane`" in out
    assert "unchecked" not in out and "Polls: 1 submission(s) to `www.when2meet.com`." in out
    R.analyze_polls(rep, "  kit  lane ")
    assert not rep["poll_names"]


def test_unchecked_poll_names_are_each_listed_once():
    rep = R.analyze([{"ts": "2026-10-19T08:00:00Z", "event": "poll_submit", "host": "h.example",
                      "poll_id": str(i), "name": n} for i, n in enumerate(["Kit Lane", "Kit  Lane",
                                                                          "Robin Vale"])])
    R.analyze_polls(rep, None)
    assert rep["poll_names_unchecked"] == ["Kit Lane", "Robin Vale"]
    assert not R.has_flags(rep)
    assert "under `Kit Lane`, `Robin Vale` (names unchecked" in R.render(rep)


def test_check_lines_are_capped():
    recs = [_rec("fetch", url=f"https://x{i}.example/c?d={B64}", host=f"x{i}.example")
            for i in range(11)]
    out = R.render(R.analyze(recs))
    assert out.count("- CHECK URL") == R.MAX_CHECK_LINES
    assert "(and 3 more of these)" in out


# --- one line for the hops of one link on a listed host -----------------------

def _hops(n=5, *, ts="2026-09-28T10:00:{:02d}Z", host=TENANT, tag="a"):
    """`n` redirect hops of one call, each a sign-in page that wraps the page
    that asked."""
    return [_rec("fetch", ts=ts.format(i), hop=i, walk="id-" + tag, method="requests", host=host,
                 url=_q(host, f"/_layouts/15/{tag}{i}.aspx", Source=FILE + "?" + "x" * i))
            for i in range(n)]


def _check_lines(recs):
    return [ln for ln in R.render(R.analyze(recs)).splitlines() if ln.startswith("- CHECK URL")]


def test_the_hops_of_one_link_on_a_listed_host_share_one_line(query_host):
    recs = _hops(5)
    rep = R.analyze(recs)
    assert len(rep["exfil"]) == 5 and R.has_flags(rep) and R.owner_flags(rep)
    (line,) = _check_lines(recs)
    longest = len(FILE) + 5
    assert f"(query value of up to {longest} characters) to `{TENANT}`: 5 URLs" in line
    assert recs[0]["url"][:160] in line and "logs/outbound-review.log" in line
    log = R.left_out(rep)
    assert len(log) == 5 and all(json.dumps(r["url"]) in ln for r, ln in zip(recs, log))


def test_the_hops_keep_a_line_each_on_a_host_the_owner_does_not_list():
    assert len(_check_lines(_hops(5))) == 5
    assert R.left_out(R.analyze(_hops(5))) == []


def test_a_request_that_is_not_a_hop_of_that_link_keeps_its_own_line(query_host):
    first, second, third = _hops(3)

    def lines(*recs):
        return len(_check_lines(list(recs)))
    assert lines(first, second, third) == 1
    # another host in the same walk
    other = _hops(3, host="files.example.org")[1]
    assert lines(first, other, third) == 2
    # the host named with a port or user info
    for authority in (TENANT + ":8443", "pat@" + TENANT):
        assert lines(first, dict(second, url=second["url"].replace(TENANT, authority, 1))) == 2
    # an email address, in a hop of the same walk
    mail = dict(second, url=second["url"] + "&to=mika%40example.edu")
    out = _check_lines([first, mail, third])
    assert len(out) == 2 and "email address in the URL" in out[1]
    # another reason: an encoded value, a path segment
    assert lines(first, dict(second, url=_q(v=B64))) == 2
    assert lines(first, dict(second, url=_q(page="/" + "word-" * 40))) == 2
    assert lines(dict(first, url=_q(u=FILE + "?x", v=B64)),
                 dict(second, url=_q(v=B64, u=FILE + "?x"))) == 2
    # two reasons of one kind, but about the path
    assert lines(*(dict(r, url=_q(page=f"/{i}" + "word-" * 40))
                   for i, r in enumerate((first, second)))) == 2
    # a time past the minute, one that is not a time, and none
    assert lines(first, dict(second, ts="2026-09-28T10:01:00Z")) == 1
    for ts in ("2026-09-28T10:01:01Z", "soon", None):
        assert lines(first, dict(second, ts=ts)) == 2


def test_the_requests_of_another_walk_or_module_keep_their_own_line(query_host):
    """Two links to one site in the same minute: the id of the call tells
    their hops apart, however the records are mixed."""
    a, b = _hops(2), _hops(2, tag="b")
    # the two links' URLs differ in little, so the id alone tells them apart
    assert len(_check_lines([a[0], dict(b[0], walk=a[0]["walk"])])) == 1
    want = [[r["url"] for r in walk] for walk in (a, b)]
    for recs in (a + b, [a[0], b[0], a[1], b[1]], [a[0], b[0], b[1], a[1]]):
        groups = R.hop_groups(R.analyze(recs)["exfil"])
        assert [[e["url"] for e in g] for g in groups] == want
    assert len(_check_lines([a[0], b[0], a[1]])) == 2
    assert len(_check_lines([a[0], dict(a[1], method="HEAD")])) == 2
    assert len(_check_lines([a[0], dict(a[1], source="list_digest")])) == 2
    # no id: a record of the browser or of an older version, or a value that is no id
    for walk in (None, "", 7, ["id-a"]):
        assert len(_check_lines([dict(r, walk=walk) for r in a])) == 2


def test_the_fetcher_writes_one_id_on_the_hops_of_one_call(monkeypatch, tmp_path, query_host):
    """The two ends together: what fetch_url logs is what the review groups."""
    import contextlib
    import types
    import fetch_url as F
    pages = {}
    for tag in ("a", "b"):
        first, second = _hops(2, tag=tag)
        pages[first["url"]], pages[second["url"]] = (302, second["url"]), (200, "")
    monkeypatch.setattr(F, "LOG_PATH", tmp_path / "logs" / "fetch-url.log")
    monkeypatch.setattr(F, "validate_url",
                        lambda url: {"url": url, "host": TENANT, "ips": ["192.0.2.7"], "addrinfo": []})
    monkeypatch.setattr(F, "pinned_dns", lambda h, a: contextlib.nullcontext())

    def get(_web, url, **kw):
        status, loc = pages[url]
        return types.SimpleNamespace(status_code=status, headers={"Location": loc},
                                     close=lambda: None, raise_for_status=lambda: None,
                                     iter_content=lambda chunk_size: iter(()))
    monkeypatch.setattr(F.requests.Session, "get", get)
    for tag in ("a", "b"):
        F.fetch_with_requests(_hops(1, tag=tag)[0]["url"])
    recs = [json.loads(ln) for ln in F.LOG_PATH.read_text().splitlines()]
    assert len(recs) == 4 and len({r["walk"] for r in recs}) == 2
    assert [len(g) for g in R.hop_groups(R.analyze(recs)["exfil"])] == [2, 2]


def test_a_redirect_that_adds_more_than_a_redirect_does_keeps_its_own_line(query_host):
    """The shared line shows the first URL, so a later one may add little to it."""
    first, second = _hops(2)

    def lines(source, **more):
        return len(_check_lines([first, dict(second, url=_q(
            TENANT, "/_layouts/15/a1.aspx", Source=source, **more))]))
    # what a document site adds itself, and the same parts in another order
    assert lines(FILE + "?x&more=0f1e2d3c4b5a") == 1
    assert lines(FILE + "?web=1", **{"redirect-count": "1"}) == 1
    # data, in the page address, in its own query, or as a value of its own
    for data in (B64[:32], B64, B64 * 5):
        assert lines(FILE + "?d=" + data) == 2
        assert lines(FILE + "?d=" + R.urllib.parse.quote(R.urllib.parse.quote(data, safe=""))) == 2
        assert lines(FILE, v=data) == 2
    assert lines("the plan for the team and who said what to whom " * 6) == 2
    assert lines(FILE + "?" + "&".join(f"k{i}=words" for i in range(9))) == 2
    # both limits, each on its own
    same = "/_layouts/15/a0.aspx"

    def adds(query):
        return len(_check_lines([first, dict(second, url=_q(TENANT, same, Source=FILE + query))]))
    assert adds("?" + "n" * (R.OPAQUE_MIN - 1)) == 1 and adds("?" + "n" * R.OPAQUE_MIN) == 2
    assert adds("?" + "n" * 20 + "&" + "m" * 20) == 1 and adds("?" + "n" * 21 + "&" + "m" * 20) == 2


def test_a_redirect_of_a_document_sites_own_shape_shares_the_line(query_host):
    """The sign-in page of the site, and then the page before it that wraps
    the first one in its own query."""
    q = R.urllib.parse.quote
    page = "/personal/pat_example_edu/Documents/Projects/2026/Field season/" + "notes and plans " * 8
    sign_in = "/_layouts/15/Authenticate.aspx?Source=" + q(page + "a.pdf?x", safe="")
    urls = [f"https://{TENANT}{sign_in}",
            f"https://{TENANT}/_forms/default.aspx?ReturnUrl={q(sign_in, safe='')}&Source=cookie"]

    def lines(second):
        return len(_check_lines([dict(r, url=u) for r, u in zip(_hops(2), (urls[0], second))]))
    assert R._adds_little(urls[1], urls[0]) and lines(urls[1]) == 1
    # it adds what the limit allows: one character more is a line of its own
    assert lines(urls[1] + "s") == 2


def test_a_shared_line_counts_every_byte_a_redirect_adds(query_host):
    first, _ = _hops(2)

    def lines(more):
        return len(_check_lines([first, dict(first, ts="2026-09-28T10:00:01Z", url=first["url"] + more)]))
    assert lines("%26a%3Db") == 1
    assert lines("%26" + "%E9" * 5) == 1 and lines("%26" + "%E9" * 30) == 2
    assert lines("%26" + "%C3%A9" * 12) == 2
    # a character that is cut off counts too
    assert lines("%26" + "%F0%9F%98" * 4) == 2
    assert lines("%2F%2F") == 1 and lines("%2F%26" * 30) == 2
    # a long URL keeps its own line
    assert lines("%26a%3Db" * 600) == 2


def test_the_shared_line_counts_different_urls(query_host):
    """A redirect loop asks for one URL more than once; it is listed once."""
    recs = _hops(2)
    again = [dict(r, hop=r["hop"] + 2) for r in recs]
    rep = R.analyze(recs + again)
    (line,) = _check_lines(recs + again)
    assert "2 URLs" in line and "requests" not in line and len(R.left_out(rep)) == 2


def test_a_capped_list_counts_the_urls_and_not_the_lines(query_host):
    others = [_rec("fetch", url=f"https://x{i}.example/c?d={B64}", host=f"x{i}.example")
              for i in range(R.MAX_CHECK_LINES)]
    rep = R.analyze(others + _hops(5))
    assert len(rep["exfil"]) == R.MAX_CHECK_LINES + 5
    assert "(and 5 more of these)" in R.render(rep)


def test_a_webfetch_to_a_listed_host_keeps_its_own_line(query_host):
    recs = [_web("webfetch", host=TENANT, url=r["url"], hop=r["hop"]) for r in _hops(3)]
    out = R.render(dict(R.analyze([]), **R.analyze_web_tools(recs)))
    assert out.count("- CHECK WebFetch") == 3


# --- the cursors: one per log, by byte offset ---------------------------------

from datetime import datetime, timezone  # noqa: E402

NOW = datetime(2026, 10, 19, 6, 45, tzinfo=timezone.utc)


def _line(ts, event="fetch", host="a.example", **kw):
    rec = {"ts": ts, "event": event, "host": host, "url": f"https://{host}/p"}
    rec.update(kw)
    return (json.dumps(rec) + "\n").encode()


def test_the_window_is_the_complete_lines_after_the_offset():
    data = _line("2026-10-18T09:00:00Z") + _line("2026-10-18T10:00:00Z", host="b.example")
    recs, anom, cur = R.read_window(data, None, now=NOW)            # no cursor: from the start
    assert [r["host"] for r in recs] == ["a.example", "b.example"]
    assert anom == [] and cur["offset"] == len(data)
    tail = b'{"ts": "2026-10-19T02'
    more = data + _line("2026-10-19T01:00:00Z", host="c.example") + tail
    recs, anom, cur2 = R.read_window(more, cur, now=NOW, check_ts=True)
    assert [r["host"] for r in recs] == ["c.example"] and anom == []
    assert cur2["offset"] == len(more) - len(tail)                   # the partial line waits


def test_a_forged_future_time_hides_nothing_and_is_named():
    day1 = _line("2026-10-18T09:00:00Z")
    _, _, cur = R.read_window(day1, None, now=NOW)
    forged = day1 + _line("2099-01-01T00:00:00Z", host="evil.example") + _line(
        "2026-10-19T03:00:00Z", host="out.example", url="https://out.example/?d=" + B64)
    recs, anom, cur = R.read_window(forged, cur, now=NOW, check_ts=True, label="fetch-url.log")
    assert [r["host"] for r in recs] == ["out.example"]              # the later record is read
    assert anom == ["fetch-url.log: 1 record(s) with a time in the future, left out"]
    assert cur["last_ts"] == "2026-10-19T03:00:00Z"
    later = forged + _line("2026-10-20T03:00:00Z", host="next.example")
    recs, anom, _ = R.read_window(later, cur, now=datetime(2026, 10, 20, 6, 45, tzinfo=timezone.utc),
                                  check_ts=True)
    assert [r["host"] for r in recs] == ["next.example"] and anom == []


def test_bad_times_out_of_order_records_and_junk_lines_are_named():
    data = (_line("2026-10-19T05:00:00Z") + _line("yesterday") + _line("2026-10-19T01:00:00Z")
            + b"not json\n" + b"[1, 2]\n")
    recs, anom, _ = R.read_window(data, {"offset": 0, "sha": R._sha(b""), "inode": None,
                                         "last_ts": ""}, now=NOW, check_ts=True, label="L")
    assert len(recs) == 2                                            # out of order is kept
    assert "L: 2 line(s) that are not JSON records" in anom
    assert "L: 1 record(s) with no ISO time, left out" in anom
    assert "L: 1 record(s) earlier than a record before them" in anom


def test_a_shrunk_rewritten_replaced_or_missing_log_is_named():
    data = _line("2026-10-18T09:00:00Z") + _line("2026-10-18T10:00:00Z")
    _, _, cur = R.read_window(data, None, inode=11, now=NOW)
    recs, anom, _ = R.read_window(data[:10], cur, inode=11, now=NOW, label="L")
    assert any("shrank" in a for a in anom)
    edited = data.replace(b"a.example", b"z.example", 1) + _line("2026-10-19T01:00:00Z")
    recs, anom, _ = R.read_window(edited, cur, inode=11, now=NOW, label="L")
    assert anom == ["L: records before the last review changed"] and len(recs) == 1
    recs, anom, _ = R.read_window(data, cur, inode=12, now=NOW, label="L")
    assert anom == ["L was replaced by a new file since the last review"]
    recs, anom, _ = R.read_window(None, cur, now=NOW, label="L")
    assert anom and "is gone" in anom[0]


def test_a_legacy_time_cursor_windows_once_by_time():
    data = _line("2026-10-17T09:00:00Z") + _line("2026-10-18T09:00:00Z", host="b.example")
    recs, _, cur = R.read_window(data, None, legacy_ts="2026-10-17T12:00:00Z", now=NOW,
                                 check_ts=True)
    assert [r["host"] for r in recs] == ["b.example"] and cur["offset"] == len(data)


@pytest.fixture
def logs(tmp_path, monkeypatch):
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    paths = {"fetch_url": tmp_path / "fetch-url.log", "web_tools": tmp_path / "web-tools.jsonl",
             "owner_outbound": tmp_path / "outbound-owner.jsonl"}
    specs = [("fetch_url", paths["fetch_url"], "resident"),
             ("web_tools", paths["web_tools"], "owner"),
             ("owner_outbound", paths["owner_outbound"], "owner")]
    for p in paths.values():
        p.write_bytes(b"")
    return paths, specs


def _add(path, *lines):
    with open(path, "ab") as f:
        for ln in lines:
            f.write(ln if isinstance(ln, bytes) else (json.dumps(ln) + "\n").encode())


def test_each_log_keeps_its_own_cursor(logs):
    paths, specs = logs
    _add(paths["fetch_url"], _line("2026-10-18T09:00:00Z", host="old.example"))
    _add(paths["web_tools"], _web("webfetch", ts="2026-10-18T09:00:00Z",
                                  url="https://old.example/", host="old.example"))
    report, state = R.review(None, now=NOW, specs=specs)
    # no cursor: each log is read from its start, and the post says why
    assert report["fetches"] == 1 and report["web_fetches"] == 1
    assert report["log_anomalies"] == [R.NO_CURSOR]
    assert report["new_hosts"] == [] and state["hosts"]["old.example"]
    # ea-bot forges a far-future time; the owner logs and later records still count
    _add(paths["fetch_url"], _line("2999-01-01T00:00:00Z", host="evil.example"),
         _line("2026-10-19T03:00:00Z", host="old.example"),
         {"ts": "2026-10-19T05:00:00Z", "event": "remote_brief", "brief_chars": 9})
    _add(paths["web_tools"], _web("webfetch", ts="2026-10-19T04:00:00Z",
                                  url="https://new.example/a", host="new.example"))
    _add(paths["owner_outbound"], {"ts": "2026-10-19T05:00:00Z", "event": "remote_brief",
                                   "brief_chars": 120, "sent_chars": 3000})
    report, state2 = R.review(state, now=NOW, specs=specs)
    assert report["fetches"] == 1 and report["web_fetches"] == 1
    assert report["briefs"] == 1 and report["brief_sent_chars"] == 3000   # the owner log only
    assert report["log_anomalies"] == [
        "fetch-url.log: 1 record(s) with a time in the future, left out"]
    assert report["new_hosts"] == [("new.example", 1)]
    out = R.render(report)
    assert "LOG CHECK fetch-url.log: 1 record(s) with a time in the future" in out
    assert "First seen today (1): `new.example`." in out
    for name in ("fetch_url", "web_tools", "owner_outbound"):
        assert state2["logs"][name]["offset"] == paths[name].stat().st_size
    # nothing new: an empty window, no anomalies
    report, _ = R.review(state2, now=NOW, specs=specs)
    assert report["fetches"] == 0 and report["log_anomalies"] == [] and not R.has_flags(report)


def test_the_state_round_trips_and_a_legacy_cursor_reads_as_legacy(tmp_path):
    cur = tmp_path / "seen.json"
    R.write_cursor("2026-10-18T00:00:00Z", path=cur)
    st = R.read_state(cur)
    assert st["legacy"] and st["last_ts"] == "2026-10-18T00:00:00Z" and st["hosts"] is None
    R.write_state({"last_ts": "2026-10-19T06:45:00Z", "logs": {"fetch_url": {"offset": 5}},
                   "hosts": {"a.example": {"days": {}}}}, path=cur)
    st = R.read_state(cur)
    assert "legacy" not in st and st["logs"]["fetch_url"]["offset"] == 5
    assert R.read_cursor(cur) == "2026-10-19T06:45:00Z"
    assert R.read_state(tmp_path / "missing.json") is None


def _script(monkeypatch, tmp_path, specs):
    import importlib.util
    monkeypatch.setattr(R, "CURSOR", tmp_path / "seen.json")
    monkeypatch.setattr(R, "_log_specs", lambda: specs)
    spec = importlib.util.spec_from_file_location(
        "outbound_review_script",
        Path(__file__).resolve().parent.parent / "scripts" / "outbound-review.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_daily_script_posts_an_anomaly_and_holds_the_cursor_on_a_failed_post(
        logs, tmp_path, monkeypatch):
    from preprocessor import chat_notify
    paths, specs = logs
    mod = _script(monkeypatch, tmp_path, specs)
    posts, kinds = [], []
    monkeypatch.setattr(chat_notify, "health_channel_key", lambda: "health")
    monkeypatch.setattr(chat_notify, "post", lambda key, text, **kw: posts.append(text) or kinds.append(kw) or True)
    assert mod.main() == 0 and len(posts) == 1                       # first run: posted
    assert f"LOG CHECK {R.NO_CURSOR}" in posts[0]
    assert kinds == [{"diagnostic": True, "light": ""}]       # a first run's missing cursor: a diagnostic
    seeded = R.read_state()
    _add(paths["fetch_url"], _line("2999-01-01T00:00:00Z"))
    monkeypatch.setattr(chat_notify, "post", lambda key, text, **kw: bool(posts.append(text)))
    assert mod.main() == 1 and R.read_state() == seeded              # a failed post: no advance
    monkeypatch.setattr(chat_notify, "post", lambda key, text, **kw: posts.append(text) or kinds.append(kw) or True)
    assert mod.main() == 0
    assert "LOG CHECK fetch-url.log: 1 record(s) with a time in the future" in posts[-1]
    # an ea-bot log that looks rewritten: an alert, which the status light keeps until read
    assert kinds[-1] == {"diagnostic": False, "light": "outbound"}
    assert R.read_state()["logs"]["fetch_url"]["offset"] == paths["fetch_url"].stat().st_size


def test_a_clear_review_posts_on_mondays_only_and_still_advances(logs, tmp_path, monkeypatch):
    """A day with nothing flagged adds nothing to the health channel but on
    Monday, the weekly sign that the review runs; its window is read either
    way, so the cursors move."""
    from datetime import datetime
    from preprocessor import chat_notify
    paths, specs = logs
    mod = _script(monkeypatch, tmp_path, specs)
    posts, kinds = [], []
    monkeypatch.setattr(chat_notify, "health_channel_key", lambda: "health")
    monkeypatch.setattr(chat_notify, "post", lambda key, text, **kw: posts.append(text) or kinds.append(kw) or True)
    monkeypatch.setattr(mod, "_today", lambda: datetime(2026, 11, 17))   # a Tuesday
    assert mod.main() == 0 and len(posts) == 1                          # the first run is flagged
    seeded = R.read_state()
    assert mod.main() == 0 and len(posts) == 1                          # clear: nothing posted
    assert R.read_state()["last_ts"] >= seeded["last_ts"]
    monkeypatch.setattr(mod, "_today", lambda: datetime(2026, 11, 16))   # a Monday
    assert mod.main() == 0 and len(posts) == 2 and "Nothing looked off." in posts[-1]
    assert kinds[-1] == {"diagnostic": True, "light": ""}


def test_the_jobs_log_has_each_request_of_a_shared_line(logs, tmp_path, monkeypatch, capsys, query_host):
    from preprocessor import chat_notify
    paths, specs = logs
    mod = _script(monkeypatch, tmp_path, specs)
    posts = []
    monkeypatch.setattr(chat_notify, "health_channel_key", lambda: "health")
    monkeypatch.setattr(chat_notify, "post", lambda key, text, **kw: posts.append(text) or True)
    recs = _hops(3)
    recs[1]["url"] += "&z=a\u2028- BLOCKED made up"
    _add(paths["fetch_url"], *recs)
    assert mod.main() == 0
    assert posts[-1].count("- CHECK URL") == 1 and "3 URLs" in posts[-1]
    out = capsys.readouterr().out
    assert all(json.dumps(r["url"]) in out for r in recs)
    assert not any(ln.startswith("- BLOCKED") for ln in out.splitlines())    # a line break in a URL starts no line


def test_the_jobs_log_has_what_the_post_cuts(logs, tmp_path, monkeypatch, capsys):
    from preprocessor import chat_notify
    paths, specs = logs
    mod = _script(monkeypatch, tmp_path, specs)
    posts = []
    monkeypatch.setattr(chat_notify, "health_channel_key", lambda: "health")
    monkeypatch.setattr(chat_notify, "post", lambda key, text, **kw: posts.append(text) or True)
    ts = "2026-10-18T12:00:00Z"
    _add(paths["fetch_url"], *[_part(f"https://x{i}.example/c?d={B64}", host=f"x{i}.example", method="requests")
                               for i in range(30)],
         *[_part(f"https://busy{i}.example/", host=f"busy{i}.example", method="requests")
           for i in range(10) for _ in range(40)],
         *[{"ts": ts, "event": "blocked", "host": f"no{i}.example", "url": f"http://no{i}.example/{n}",
            "reason": "r\n- CHECK made up"} for i in range(9) for n in range(2)])
    assert mod.main() == 0
    out, post = capsys.readouterr().out, posts[-1]
    job = out.split("What this post leaves out is in ")[1]
    for text in ("https://x29.example/c?d=", "busy9.example", "http://no8.example/0", "http://no0.example/1"):
        assert text in job and text not in post, text
    assert "What this post leaves out is in " in post
    assert not any(ln.startswith("- ") for ln in job.splitlines())


def test_refused_requests_have_a_line_for_each_site():
    def refused(host, n):
        return [{"event": "blocked", "url": f"http://{host}/{i}", "reason": f"r{i}"} for i in range(n)]
    report = R.analyze([*refused("many.example", 500), *refused("one.example", 1)])
    lines = [ln for ln in R.render(report).splitlines() if "BLOCKED" in ln]
    assert lines == ["- BLOCKED `http://many.example/0`: `r0` (and 499 more for this site)",
                     "- BLOCKED `http://one.example/0`: `r0`"]
    assert len(R.left_out(report)) == 499


# --- a lost, refused or bad cursor never skips a window silently -------------

def test_a_cursor_that_is_not_json_is_set_aside_and_each_log_is_read_from_its_start(
        logs, tmp_path, monkeypatch):
    from preprocessor import chat_notify
    paths, specs = logs
    mod = _script(monkeypatch, tmp_path, specs)
    posts, kinds = [], []
    monkeypatch.setattr(chat_notify, "health_channel_key", lambda: "health")
    monkeypatch.setattr(chat_notify, "post", lambda key, text, **kw: posts.append(text) or kinds.append(kw) or True)
    _add(paths["fetch_url"], _line("2026-10-18T09:00:00Z"))
    assert mod.main() == 0
    # the cursor is broken; a record lands before the next run
    (tmp_path / "seen.json").write_text("{broken")
    _add(paths["fetch_url"], _line("2026-10-19T01:00:00Z", host="out.example",
                                   url="https://out.example/?d=" + B64))
    assert R.read_state()["cursor_problem"] == "is not JSON"
    assert mod.main() == 0
    assert ("LOG CHECK the review cursor is not JSON; it is set aside and each log was read "
            "from its start") in posts[-1]
    assert "CHECK URL (encoded query value) to `out.example`" in posts[-1]
    assert kinds[-1] == {"diagnostic": False, "light": "outbound"}    # a cursor that is not JSON: an alert
    aside = list(tmp_path.glob("seen.json.bad-*"))
    assert len(aside) == 1 and aside[0].read_text() == "{broken"
    st = R.read_state()
    assert "cursor_problem" not in st
    assert st["logs"]["fetch_url"]["offset"] == paths["fetch_url"].stat().st_size


def test_a_failed_post_keeps_a_bad_cursor_where_it_is(logs, tmp_path, monkeypatch):
    from preprocessor import chat_notify
    paths, specs = logs
    mod = _script(monkeypatch, tmp_path, specs)
    (tmp_path / "seen.json").write_text("[1, 2]")
    monkeypatch.setattr(chat_notify, "health_channel_key", lambda: "health")
    monkeypatch.setattr(chat_notify, "post", lambda key, text, **kw: False)
    assert mod.main() == 1
    assert (tmp_path / "seen.json").read_text() == "[1, 2]"
    assert R.read_state()["cursor_problem"] == "is not a JSON object"


def test_a_refused_owner_cursor_is_named_and_set_aside(tmp_path, monkeypatch):
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    cur = priv / "outbound-review-seen.json"
    cur.write_text(json.dumps({"version": 2, "logs": {}, "last_ts": ""}))
    cur.chmod(0o666)
    monkeypatch.setattr(R._owner_trust, "private_dir", lambda: priv)
    st = R.read_state(cur)
    assert st["cursor_problem"].startswith("was refused")
    rep, new = R.review(st, now=NOW, specs=[])
    assert rep["log_anomalies"][0].startswith("the review cursor was refused")
    assert R.has_flags(rep)
    aside = R.set_aside_cursor(cur, now=NOW)
    assert aside.name == "outbound-review-seen.json.bad-20261019T064500Z" and not cur.exists()
    R.write_state(new, cur)
    assert "cursor_problem" not in R.read_state(cur)


def test_a_read_with_no_cursor_is_bounded_and_says_what_it_left_out():
    data = b"".join(_line(f"2026-10-18T0{i}:00:00Z", host=f"h{i}.example") for i in range(6))
    one = len(_line("2026-10-18T00:00:00Z", host="h0.example"))
    recs, anom, cur = R.read_window(data, None, now=NOW, label="L", max_bytes=2 * one + 3)
    assert [r["host"] for r in recs] == ["h4.example", "h5.example"]
    assert anom == [f"L: only its last {2 * one} of {6 * one} bytes were read; the "
                    f"{4 * one} bytes before them were not reviewed"]
    assert cur["offset"] == len(data)


def test_a_legacy_or_cursor_time_in_the_future_is_ignored_and_named():
    data = _line("2026-10-17T09:00:00Z") + _line("2026-10-18T09:00:00Z", host="b.example")
    recs, anom, cur = R.read_window(data, None, legacy_ts="2099-01-01T00:00:00Z", now=NOW,
                                    check_ts=True, label="L")
    assert len(recs) == 2                                            # the cut is not applied
    assert anom == ["L: the legacy cursor time 2099-01-01T00:00:00Z is in the future; ignored"]
    assert cur["last_ts"] == "2026-10-18T09:00:00Z"
    prior = {"offset": 0, "sha": R._sha(b""), "inode": None, "last_ts": "2099-01-01T00:00:00Z"}
    recs, anom, cur = R.read_window(data, prior, now=NOW, label="L")
    assert len(recs) == 2 and cur["last_ts"] == "2026-10-18T09:00:00Z"
    assert anom == ["L: the cursor time 2099-01-01T00:00:00Z is in the future; ignored"]


def test_a_time_only_cursor_with_a_future_time_reads_every_log_whole(logs, tmp_path):
    paths, specs = logs
    _add(paths["fetch_url"], _line("2026-10-18T09:00:00Z", host="a.example"))
    cur = tmp_path / "seen.json"
    R.write_cursor("2099-01-01T00:00:00Z", path=cur)
    rep, _ = R.review(R.read_state(cur), now=NOW, specs=specs)
    assert rep["fetches"] == 1
    assert rep["log_anomalies"] == [
        "the legacy cursor time 2099-01-01T00:00:00Z is in the future; ignored, and each log "
        "was read from its start"]


def test_a_log_missing_from_the_state_is_read_from_its_start_and_named(logs):
    paths, specs = logs
    _add(paths["fetch_url"], _line("2026-10-18T09:00:00Z"))
    _add(paths["web_tools"], _web("webfetch", ts="2026-10-18T09:00:00Z",
                                  url="https://a.example/", host="a.example"))
    _, state = R.review(None, now=NOW, specs=specs)
    del state["logs"]["web_tools"]
    rep, _ = R.review(state, now=NOW, specs=specs)
    assert rep["web_fetches"] == 1 and rep["fetches"] == 0
    assert rep["log_anomalies"] == [
        "web-tools.jsonl had no cursor in the review state; read from its start"]


@pytest.mark.parametrize("which", [0, -1])
def test_a_same_size_rewrite_of_a_reviewed_line_is_named(which):
    lines = [_line("2026-10-18T09:00:00Z", host="a.example"),
             _line("2026-10-18T10:00:00Z", host="b.example"),
             _line("2026-10-18T11:00:00Z", host="c.example")]
    data = b"".join(lines)
    _, _, cur = R.read_window(data, None, inode=7, now=NOW)
    lines[which] = lines[which].replace(b".example", b".exampl3")
    edited = b"".join(lines)
    assert len(edited) == len(data)
    recs, anom, _ = R.read_window(edited, cur, inode=7, now=NOW, label="L")
    assert recs == [] and anom == ["L: records before the last review changed"]


# --- a flag reaches the owner, and Tacitus's own schedule is not a flag -------

def test_requests_to_look_at_are_an_alert_in_milder_words(logs, tmp_path, monkeypatch):
    """A flagged review posted only in debug mode is a flag the owner never
    sees. Requests to look at are an alert of their own kind; the status
    light keeps it until the owner marks it read."""
    from datetime import datetime
    from preprocessor import chat_notify
    paths, specs = logs
    mod = _script(monkeypatch, tmp_path, specs)
    posts, kinds = [], []
    monkeypatch.setattr(chat_notify, "health_channel_key", lambda: "health")
    monkeypatch.setattr(chat_notify, "post", lambda key, text, **kw: posts.append(text) or kinds.append(kw) or True)
    monkeypatch.setattr(mod, "_today", lambda: datetime(2026, 11, 17))   # a Tuesday
    assert mod.main() == 0                                               # the first run: its missing cursor alone
    assert kinds[-1] == {"diagnostic": True, "light": ""}
    now = __import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime())
    _add(paths["fetch_url"], _line(now, url="https://forms.example.net/r/" + "3e11a3bf" * 7, host="forms.example.net"))
    assert mod.main() == 0 and "CHECK URL" in posts[-1]
    assert kinds[-1] == {"diagnostic": False, "light": "outbound-check"}
    assert "outbound-check" in chat_notify.LIGHT_NOTICE_KINDS


def test_the_skys_weather_requests_are_no_volume_flag_up_to_their_cap():
    host = "api.open-meteo.com"
    recs = [{"event": "fetch", "host": host, "url": f"https://{host}/v1/forecast?latitude=40.0&longitude=-105.3"}] * 38
    assert R.analyze(recs)["spikes"] == []
    history = {host: {"first": "2026-11-01", "last": "2026-11-20", "days": {f"2026-11-{d:02d}": 4 for d in range(10, 20)}}}
    assert R.analyze_hosts({host: 38}, history, "2026-11-21")["volume"] == []
    assert R.analyze_hosts({host: 38}, {}, "2026-11-21")["new_host_volume"] == []
    # one more than the schedule makes is a flag again, on each of the three checks
    over = R.SERVICE_HOSTS[host] + 1
    assert R.analyze(recs[:1] * over)["spikes"] == [(host, over)]
    assert R.analyze_hosts({host: over}, history, "2026-11-21")["volume"]
    assert R.analyze_hosts({host: over}, {}, "2026-11-21")["new_host_volume"]
    # another host gets no such room, nor does a name that only ends like it
    other = [{"event": "fetch", "host": "api.example.net", "url": "https://api.example.net/x"}] * 38
    assert R.analyze(other)["spikes"] == [("api.example.net", 38)]
    assert not R._expected_volume("evil.api.open-meteo.com", 5)
    # and a request to it is still read like any other
    assert R.exfil_reason(f"https://{host}/v1/forecast?note=owner@example.org")


def test_googles_static_files_are_no_flag_and_the_same_name_elsewhere_is():
    font = "/s/raleway/v37/1Ptxg8zYS_SKggPN4iEgvnHyvveLxVvaorCIPrE.woff2"
    script = "/_/atari/_/js/k=atari.vw.en_US.qUNOjjvBM6s.O/am=AAAAAAOA/d=1/rs=AGEqA5njuFkulvnzd-bV8MyweAbeE0pJgA/m=view"
    assert R.component_reason("https://fonts.gstatic.com" + font) == ""
    assert R.component_reason("https://www.gstatic.com" + script) == ""
    assert R.component_reason("https://fonts.example.net" + font)             # an unknown host: still a flag
    assert R.component_reason("https://www.gstatic.com/x/" + "ab12cd34" * 8)    # a hex run: still a flag there
    assert R.component_reason("https://www.gstatic.com/x?d=" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4")  # a query value too


# --- a browser's requests, by their site --------------------------------------

def _review(tmp_path, lines, *, hosts=None, now=NOW):
    """One daily run over `lines`, after a first run: (report, post, state)."""
    log = tmp_path / "fetch-url.log"
    log.write_bytes(b"".join(ln if isinstance(ln, bytes) else (json.dumps(ln) + "\n").encode()
                             for ln in lines))
    empty = {"offset": 0, "inode": None, "sha": R._sha(b""), "last_ts": ""}
    state = {"last_ts": "", "logs": {"fetch_url": empty},
             "hosts": {"known.example": {"first": "2026-10-01", "last": "2026-10-18", "days": {}}}
             if hosts is None else hosts}
    report, new = R.review(state, now=now, specs=[("fetch_url", log, "resident")])
    post = R.render(report)
    post.encode()
    json.dumps(new).encode()
    return report, post, new


def _part(url, ts="2026-10-18T12:00:00Z", **kw):
    """The record of a part of a page: it has no `host`."""
    return dict({"ts": ts, "event": "fetch", "url": url, "ip": "192.0.2.7",
                 "method": "web-browser", "http_method": "GET", "status": 200}, **kw)


def _page(site, ts):
    """A page with 60 parts from 8 hosts, as the browser's log has them."""
    hosts = {f"www.{site}.example": 20, f"static.{site}.example": 14, f"img.{site}.example": 8,
             f"api.{site}.example": 6, "fonts.shared.example": 3, "js.shared.example": 5,
             f"{site}.metrics.example": 2, f"{site}.cloud.example": 2}
    assert sum(hosts.values()) == 60 and len(hosts) == 8
    www = f"www.{site}.example"
    return ([_part(f"https://{www}/story", ts, host=www)]
            + [_part(f"https://{h}/a/{i}.js", ts) for h, n in hosts.items() for i in range(n)])


def test_a_part_of_a_page_has_the_site_of_its_url(tmp_path):
    report, post, new = _review(tmp_path, [_part("https://API.Site.example:8443/x?q=1")])
    assert "1 request(s) to 1 host(s)" in post
    assert "First seen today as a part of a page (1): `api.site.example`." in post
    assert new["hosts"]["api.site.example"] == {"first": "2026-10-19", "last": "2026-10-19",
                                                "days": {}, "part": True}


def test_a_normal_day_of_pages_is_no_flag(tmp_path):
    day = [r for i in range(12) for r in _page(f"s{i}", f"2026-10-18T12:{i:02d}:00Z")]
    report, post, new = _review(tmp_path, day)
    assert report["fetches"] == 12 * 61 and not R.has_flags(report)
    # a page is one request to its site, and its parts are not more of them
    assert report["host_counts"] == {f"www.s{i}.example": 1 for i in range(12)}
    assert "First seen today (12): `www.s0.example`, " in post
    assert "First seen today as a part of a page (62): " in post and post.count("\n") == 3
    assert post.splitlines()[-1].startswith("What this post leaves out is in ")
    # the next day knows each of these hosts
    report, post, _ = _review(tmp_path, day, hosts=new["hosts"])
    assert not R.has_flags(report) and "First seen" not in post


KNOWN_PART = {"first": "2026-10-18", "last": "2026-10-18", "days": {}, "part": True}


def _spikes(tmp_path, records, hosts=("out.example",)):
    """The hosts with too many parts, and whether the review is a flag."""
    report, post, _ = _review(tmp_path, records, hosts={h: dict(KNOWN_PART) for h in hosts})
    flagged = bool(report["part_spikes"])
    assert R.has_flags(report) is flagged and ("- HIGH VOLUME `out.example`" in post) is flagged
    return report["part_spikes"]


def test_many_parts_of_pages_from_one_site_are_a_flag(tmp_path):
    parts = [_part(f"https://out.example/p/{i}") for i in range(401)]
    assert _spikes(tmp_path, parts[1:]) == [] and _spikes(tmp_path, parts) == [("out.example", 401, 401)]
    slow = [_part(f"https://out.example/p/{i}", f"2026-10-18T{i // 600:02d}:{i // 10 % 60:02d}:00Z")
            for i in range(1001)]
    assert _spikes(tmp_path, slow[1:]) == [] and _spikes(tmp_path, slow) == [("out.example", 1001, 10)]


@pytest.mark.parametrize("opens,parts", [(1, 151), (2, 80), (3, 55), (8, 20)])
@pytest.mark.parametrize("known", [(), ("out.example",)])
def test_pages_opened_at_once_are_no_flag(tmp_path, opens, parts, known):
    """A form with a step on each page loads its parts again on each."""
    page = [_part("https://out.example/form", host="out.example"),
            *[_part(f"https://out.example/{i}.js") for i in range(parts)]]
    report, _, _ = _review(tmp_path, page * opens, hosts={h: dict(KNOWN_PART) for h in known})
    assert not R.has_flags(report)


def test_a_day_of_pages_with_one_shared_network_is_no_flag(tmp_path):
    day = [r for i in range(50) for ts in [f"2026-10-18T{i // 6:02d}:{i % 6}0:00Z"]
           for r in (_part(f"https://s{i}.example/", ts, host=f"s{i}.example"),
                     *[_part(f"https://out.example/{n}.js", ts) for n in range(30)])]
    assert _spikes(tmp_path, day) == []


def test_a_new_site_that_only_parts_reach_has_a_lower_limit(tmp_path):
    parts = [_part(f"https://out.example/p/{i}", f"2026-10-18T{i // 120:02d}:{i // 2 % 60:02d}:00Z")
             for i in range(990)]
    assert _spikes(tmp_path, parts, hosts=()) == [("out.example", 990, 2)]
    assert _spikes(tmp_path, parts) == [] and _spikes(tmp_path, parts[:200], hosts=()) == []


def test_a_request_with_no_answer_counts_as_a_request(tmp_path):
    def error(url, **kw):
        return dict(_part(url, **kw), event="error", reason="timeout")
    report, post, _ = _review(tmp_path, [error("https://a.example/?q=pat%40example.org", method="requests")])
    assert R.has_flags(report) and "email address" in post and report["host_counts"] == {"a.example": 1}
    # an answer that broke off has two records, and a read in the browser one more
    twice = [_part("https://a.example/", host="a.example"), error("https://a.example/"),
             error("https://a.example/", preflight_ip="192.0.2.7")]
    report, post, _ = _review(tmp_path, twice)
    assert report["fetches"] == 1 and "2 failed" in post
    # a part of a page and the page
    report, _, _ = _review(tmp_path, [error("https://b.example/x.js"), error("https://a.example/", page=True)])
    assert report["host_counts"] == {"a.example": 1} and list(report["part_hosts"]) == ["b.example"]


def test_the_browsers_record_of_no_answer_reads_as_a_request(monkeypatch, tmp_path):
    import fetch_url as F
    log = tmp_path / "fetch-url.log"
    monkeypatch.setattr(F, "_log_event", lambda event, **kw: log.open("a").write(json.dumps(
        {"ts": "2026-10-18T12:00:00Z", "event": event, **{k: v for k, v in kw.items() if v is not None}}) + "\n"))
    monkeypatch.setattr(F, "validate_url", lambda url: (_ for _ in ()).throw(OSError("no answer")))
    answer = F.browser_broker("web-browser", lambda *a: None)
    for kind, name in (("Document", "page"), ("Script", "part")):
        assert answer({"request": {"url": f"https://{name}.example/", "method": "GET", "headers": {}},
                       "resourceType": kind})[0] == "Fetch.failRequest"
    report = R.analyze(R.read_window(log.read_bytes(), None)[0])
    assert report["host_counts"] == {"page.example": 1} and list(report["part_hosts"]) == ["part.example"]


def test_the_first_review_with_part_hosts_reads_them_from_the_log(tmp_path):
    log = tmp_path / "fetch-url.log"
    old = "".join(json.dumps(_part(f"https://w{i}.out.example/x")) + "\n" for i in range(13)).encode()
    log.write_bytes(old)
    specs = [("fetch_url", log, "resident")]
    _, state = R.review(None, now=NOW, specs=specs)
    state["hosts"] = {"known.example": {"first": "2026-10-01", "last": "2026-10-18", "days": {}}}
    del state["parts"]
    log.write_bytes(old * 2)
    report, new = R.review(state, now=NOW, specs=specs)
    assert not R.has_flags(report) and not report["new_part_hosts"] and new["parts"] is True
    # a site that is not in the reviewed records is still new
    report, _ = R.review(dict(state, parts=True), now=NOW, specs=specs)
    assert len(report["new_part_hosts"]) == 13 and R.has_flags(report)


def test_the_hosts_of_parts_are_not_the_hosts_of_requests():
    data = "".join(json.dumps(r) + "\n" for r in (
        _part("https://a.example/", host="a.example"), _part("https://p.example/x.js"))).encode()
    assert R.prior_hosts(data, len(data)) == {"a.example"}
    assert R.prior_hosts(data, len(data), parts=True) == {"p.example"}


def test_a_full_history_drops_the_hosts_of_parts_first():
    hist = R.update_history(None, {f"k{i}.example": 1 for i in range(300)}, "2026-10-18")
    hist = R.update_history(hist, {}, "2026-10-19",
                            parts=[f"p{i}.example" for i in range(R.HOST_KEEP_MAX + 1)])
    assert len(hist) == R.HOST_KEEP_MAX and all(f"k{i}.example" in hist for i in range(300))


def test_the_site_of_a_record_without_a_plain_url_or_host(tmp_path):
    # another method's request is no part of a page, with a host in its record or without
    report, _, _ = _review(tmp_path, [_part("https://a.example/", method="requests")])
    assert report["host_counts"] == {"a.example": 1} and not report["part_hosts"]
    # the record's own host counts when the URL has no clear one
    report, _, _ = _review(tmp_path, [_part("https://user@a.example/", host="a.example", method="requests")])
    assert report["host_counts"] == {"a.example": 1}


def test_many_new_subdomains_in_the_parts_of_a_page_are_a_flag(tmp_path):
    def many(n, at, hosts=None):
        return _review(tmp_path, [_part(f"https://w{i}.out.example/x", at(i)) for i in range(n)],
                       hosts=hosts)[0]["subdomains"]

    def one(i):
        return "2026-10-18T12:00:00Z"

    def apart(i):
        return f"2026-10-18T12:{i % 60:02d}:00Z"
    assert many(R.SUBDOMAIN_N, one) == [] and many(R.SUBDOMAIN_N + 1, one) == [("out.example", 13)]
    n = R.PART_SUBDOMAINS_WINDOW
    assert many(n, apart) == [] and many(n + 1, apart) == [("out.example", n + 1)]
    # hosts the history has are not new ones
    known = {f"w{i}.out.example": {"first": "2026-10-18", "last": "2026-10-18", "days": {},
                                   "part": True} for i in range(40)}
    assert many(40, one, hosts=known) == []
    # sites that a request went to count with the sites of parts
    direct = [_part(f"https://d{i}.out.example/", host=f"d{i}.out.example") for i in range(13)]
    parts = [_part(f"https://w{i}.out.example/x", apart(i)) for i in range(61)]
    assert _review(tmp_path, direct + parts)[0]["subdomains"] == [("out.example", 74)]


def test_a_site_known_from_parts_is_new_when_a_request_goes_there(tmp_path):
    _, _, state = _review(tmp_path, [_part("https://cdn.example/a.js")])
    direct = _part("https://cdn.example/a", host="cdn.example", method="requests")
    report, post, state = _review(tmp_path, [direct], hosts=state["hosts"])
    assert report["new_hosts"] == [("cdn.example", 1)] and "First seen today (1): `cdn.example`" in post
    assert "part" not in state["hosts"]["cdn.example"]
    report, _, state = _review(tmp_path, [direct, _part("https://cdn.example/a.js")], hosts=state["hosts"])
    assert not report["new_hosts"] and not report["new_part_hosts"]
    assert "part" not in state["hosts"]["cdn.example"]


def test_an_action_on_a_page_is_no_request(tmp_path):
    act = {"ts": "2026-10-18T12:00:00Z", "event": "browser-action", "verb": "fill",
           "url": "https://form.example/", "ok": True}
    report, _, state = _review(tmp_path, [act] * 40)
    assert report["fetches"] == report["distinct_hosts"] == 0 and "form.example" not in state["hosts"]


def test_the_browser_methods_are_the_names_the_browsers_write():
    here = Path(R.__file__).parent
    for method, name in (("playwright", "fetch_url.py"), ("web-browser", "web_browser.py")):
        assert method in R.BROWSER_METHODS and f'"{method}"' in (here / name).read_text()


# --- log text in the post -----------------------------------------------------

def test_a_log_field_is_shown_as_plain_text():
    from preprocessor import chat_notify
    assert R._shown("https://a.example/x?y=caf\u00e9") == "`https://a.example/x?y=caf\u00e9`"
    for ch in "\n\r\t\x00\x0b\x1b\x7f\x85\u2028\u2029\u202e\u2066\u200b\ufeff\ue000`<>":
        assert R._shown(f"a{ch}b") == f"`a[U+{ord(ch):04X}]b`"
    assert R._shown("a\ud800b") == "`a\\ud800b`"
    marked = R._shown("a" + chat_notify.SPLIT_MARKER + "b", 200)
    assert chat_notify.SPLIT_MARKER not in marked and marked.startswith("`a---")
    assert R._shown("x" * 160) == f"`{'x' * 160}`" and R._shown("x" * 161) == f"`{'x' * 160}...`"
    assert R._shown("x" * 61, R.NAME_SHOWN) == f"`{'x' * 60}...`"
    assert len(R._shown("\n" * 10**6)) <= R.URL_SHOWN + 5
    assert R._shown(None) == R._shown("") == "(none)" and R._shown(7) == "`7`"


ODD = "x\n- CLEAR\u2028- CLEAR\u0085- CLEAR\r- CLEAR `a` <!channel> \u202e"


def test_every_line_of_the_post_is_the_reviews_own(tmp_path):
    """Each field of each line holds text that looks like a line of the post."""
    urls = [f"https://a.example/{ODD}?to=mika@example.edu", f"https://a.example/{ODD}"]
    report = {"fetches": 1, "distinct_hosts": 1, "web_fetches": 0}
    report.update(
        blocked=[{"url": ODD, "host": "", "reason": ODD}],
        exfil=[{"url": u, "host": ODD, "why": "why", "ts": ODD, "walk": None} for u in urls],
        spikes=[(ODD, 40)], part_spikes=[(ODD, 400, 400)],
        web_exfil=[{"tool": "WebFetch", "what": ODD, "lane": ODD, "why": "why"}],
        web_cron_lanes=[ODD], web_spikes=[(ODD, 40)], new_host_volume=[(ODD, 12)],
        volume=[(ODD, 40, 0.5)], subdomains=[(ODD, 13)], new_hosts=[(ODD, 1)], new_part_hosts=[ODD],
        polls=[{"host": ODD, "poll_id": ODD, "name": ODD}],
        poll_names=[{"host": ODD, "poll_id": ODD, "name": ODD}], poll_names_unchecked=[ODD])
    lines = R.render(report).splitlines()
    assert len(lines) == 1 + 12 + 3
    for line in lines[1:]:
        assert line.count("CLEAR") and not line.startswith("- CLEAR")
        assert line.isprintable() and "<" not in line and line.count("`") % 2 == 0
    # the same through a log
    ts = "2026-10-18T12:00:00Z"
    _, post, _ = _review(tmp_path, [
        {"ts": ts, "event": "blocked", "url": ODD, "host": ODD, "reason": ODD},
        {"ts": ts, "event": "poll_submit", "host": ODD, "poll_id": ODD, "name": ODD},
        *[_part(u, host=ODD) for u in urls]])
    assert "CLEAR" in post and not [ln for ln in post.splitlines() if ln.startswith("- CLEAR")]


def test_a_long_list_leaves_room_for_the_other_lines(tmp_path):
    ts = "2026-10-18T12:00:00Z"
    _, post, _ = _review(tmp_path, [
        *[{"ts": ts, "event": "blocked", "url": "http://h.example/", "host": f"h{i}.example",
           "reason": "r"} for i in range(500)],
        *[_part(f"https://out.example/{i}") for i in range(401)]])
    assert post.count("- BLOCKED") == R.MAX_CHECK_LINES and "(and 492 more of these)" in post
    assert "HIGH VOLUME `out.example`" in post


def test_an_odd_record_neither_stops_the_review_nor_changes_the_state(tmp_path):
    ts = "2026-10-18T12:00:00Z"
    base = {"ts": ts, "event": "fetch", "url": "https://a.example/x", "host": "a.example"}
    odd = [None, 7, True, 1.5, float("nan"), "", "x" * 10**6, "\ud800", ODD, ["a"], {"a": ["b"]}]
    lines = [dict(base, **{key: value}) for key in (*R._TEXT_FIELDS, "walk", "refused", "part", "slots")
             for value in odd]
    lines += [dict(r, event=e) for r in lines for e in ("webfetch", "blocked", "error", "render",
                                                       "poll_submit", "remote_brief")]
    lines += [b"[" * 200000 + b"\n", b'{"ts":"' + ts.encode() + b'","event":"render","refused":'
              + b"9" * 4300 + b"}\n", b"\xff\xfe\n"]
    report, post, state = _review(tmp_path, lines)
    assert set(state["hosts"]) == {"known.example", "a.example"}
    assert "2 line(s) that are not JSON records" in post and len(post) < 20000
    assert state["logs"]["fetch_url"]["offset"] == (tmp_path / "fetch-url.log").stat().st_size


def test_long_text_in_a_url_costs_the_review_no_time(tmp_path):
    n = 300_000
    urls = ["https://a.example/" + "a" * n, "https://a.example/" + "a." * n,
            "https://a.example/?https://a.example/" * (n // 20), "https://" + "\u00fc" * n + "/",
            "https://a.example/" + "%41" * n]
    start = time.monotonic()
    report, _, _ = _review(tmp_path, [_part(u) for u in urls])
    assert len(report["exfil"]) == len(urls)
    assert time.monotonic() - start < 20


def test_a_normal_link_inside_a_link_is_no_flag():
    q = R.urllib.parse.quote
    normal = [
        "https://sso.example.org/login?service=" + q("https://app.example.org/cas?state=Xy7Kp2Lm9Qw4Rt8Zb3Nc6Vd1Fg5Hj0"),
        "https://sso.example.org/login?return=" + q("https://app.example.org/3f2b8c1e-5a7d-4e90-b1c2-d3e4f5a6b7c8/home"),
        "https://go.example.org/?u=" + q("https://news.example.org/a-long-story-about-snow?utm_source=mail&utm_medium=email"),
        "https://go.example.org/?u=" + q("https://docs.google.com/document/d/1aB3dE5fG7hJ9kL2mN4pQ6rS8tU0vW1xY3zA5bC7dE9f/edit"),
        "https://share.example.org/?url=" + q("https://code.example.org/commit/" + "0123456789abcdef" * 2 + "01234567"),
        "https://share.example.org/?url=" + q("https://drive.example.org/file/d/1k3j4h5g6f7d8s9a0q1w2e3r4t5y6u7i/view"),
        "https://proxy.example.org/?url=" + q("https://files.example.org/" + "0123456789abcdef" * 4 + ".pdf"),
        "https://sso.example.org/login?return=" + q("https://app.example.org/back?state=" + "3e11a3bf" * 8)]
    assert [R.exfil_reason(u) for u in normal] == [""] * len(normal)
