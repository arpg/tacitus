"""remote_llm riding out a reload (the section "A reload" in the module).

The owner's model server keeps one model loaded; another user's request
evicts it, and the next call makes the server load it again (about 3.5
minutes). A stub server plays what the call log shows meanwhile (a 503 that
a switch is in progress, a 503 that the backend was reloaded N seconds ago,
a request held until the model is up or cut by its read timeout, a switcher
that cannot be reached) on a clock the test drives: callers scheduled on the
clock run inside the loader's wait, as other processes would.

Made-up model, endpoint and switcher names; nothing reaches the network,
the real private dir or a hosted model."""
import heapq
import io
import json
import sys
import types
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import model_routing as mr  # noqa: E402
import owner_trust  # noqa: E402
import remote_llm as rl  # noqa: E402
import retry_policy  # noqa: E402
import status_light as L  # noqa: E402

T0 = 1_900_000_000.0
MODEL = "m-1"
SWITCHING = ("model-switcher could not make 'm-1' ready (profile=m-1): HTTP 409 "
             "{\"detail\":\"a switch is already in progress; retry shortly\"}")
SWITCHER_DOWN = ("model-switcher unreachable at http://switcher.example:8090 while loading 'm-1': "
                 "ConnectError: [Errno -3] Temporary failure in name resolution")


def reloaded(n: int) -> str:
    return f"backend for 'm-1' is down and was reloaded {n}s ago; not reloading again for {max(0, 180 - n)}s"


class Clock:
    """Virtual time. `sleep` runs the callers due before it ends, as other
    processes would run meanwhile."""

    def __init__(self, t: float = T0):
        self.t, self.events, self.n, self.sleeps = t, [], 0, []

    def time(self) -> float:
        return self.t

    def at(self, when: float, fn) -> None:
        heapq.heappush(self.events, (when, self.n, fn))
        self.n += 1

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.run_until(self.t + max(0.0, s))

    def run_until(self, end: float) -> None:
        while self.events and self.events[0][0] <= end:
            when, _n, fn = heapq.heappop(self.events)
            self.t = max(self.t, when)
            fn()
        self.t = max(self.t, end)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _http(code: int, message: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://llm.example.edu/v1/chat/completions", code, "err", {},
                                  io.BytesIO(json.dumps({"error": {"message": message}}).encode()))


class Server:
    """The model server. One model; `evict()` (or a time in `evict_at`)
    swaps it out, and the first request after that starts a load of
    `load_s`. During the load a request gets, with hold False, a 503 "switch
    in progress" for the first 120 s and "reloaded N s ago" after; with hold
    True it is held until the model is up when its read timeout reaches that
    far, and times out at its timeout otherwise. `down` = (from, to): every
    request in that window gets the unreachable-switcher 503."""

    def __init__(self, clock: Clock, *, load_s: float = 210, hold: bool = False,
                 evict_at=(), down=None):
        self.clock, self.load_s, self.hold, self.down = clock, load_s, hold, down
        self.evict_at = sorted(evict_at)
        self.loaded, self.load_start = True, None
        self.requests: list[dict] = []
        self.loads = 0

    def evict(self) -> None:
        self.loaded, self.load_start = False, None

    def __call__(self, req, timeout=None):
        t = self.clock.t
        row = {"t": t, "timeout": timeout, "model": json.loads(req.data).get("model"), "answer": "ok"}
        self.requests.append(row)
        while self.evict_at and self.evict_at[0] <= t:
            self.evict_at.pop(0)
            self.evict()
        if self.down and self.down[0] <= t < self.down[1]:
            row["answer"] = "switcher"
            raise _http(503, SWITCHER_DOWN)
        if not self.loaded:
            if self.load_start is None:
                self.load_start = t
                self.loads += 1
            left = self.load_start + self.load_s - t
            if left > 0:
                if self.hold:
                    if (timeout or 0) < left:
                        self.clock.sleep(timeout)
                        row["answer"] = "timeout"
                        raise TimeoutError("The read operation timed out")
                    self.clock.sleep(left)
                else:
                    n = int(t - self.load_start)
                    row["answer"] = "switching" if n < 120 else "reloaded"
                    raise _http(503, SWITCHING if n < 120 else reloaded(n))
            self.loaded = True
        return _Resp(json.dumps({"model": MODEL, "choices": [{"message": {"content": "ok"},
                                                              "finish_reason": "stop"}],
                                 "usage": {"prompt_tokens": 3, "completion_tokens": 1}}).encode())


@pytest.fixture
def env(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("REMOTE_LLM_API_KEY", "test-key")
    monkeypatch.delenv("EA_GRAPH_LANE", raising=False)
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_work_record", lambda *a, **k: None)
    monkeypatch.setattr(retry_policy, "STATE_FILE", tmp_path / "circuit-breakers.json")
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, json.dumps(
        {"endpoint": "https://llm.example.edu/v1", "model": MODEL}).encode(), mode=0o600)
    clock = Clock()
    monkeypatch.setattr(rl, "_clock", clock.time)
    monkeypatch.setattr(rl, "_sleep", clock.sleep)
    return types.SimpleNamespace(priv=priv, clock=clock, mp=monkeypatch, outcomes=[])


def ask(env, server, purpose, *, wait=None, timeout=rl.TIMEOUT_S, label=""):
    """One caller's call; its outcome goes into env.outcomes."""
    t = env.clock.t
    try:
        rl.chat([{"role": "user", "content": "q"}], purpose=purpose, opener=server, wait=wait,
                timeout=timeout)
        out = {"ok": True}
    except rl.ModelLoadingError as e:
        out = {"ok": False, "loading": True, "sent": e.sent, "msg": str(e)}
    except rl.RemoteLLMError as e:
        out = {"ok": False, "loading": False, "msg": str(e), "class": getattr(e, "load_class", "")}
    out.update(purpose=label or purpose, t=t, waited=env.clock.t - t)
    env.outcomes.append(out)
    return out


def warm(env, server):
    """A success before the scenario, as the lanes make all day."""
    assert ask(env, server, "mail-tag", label="warm")["ok"]
    env.outcomes.clear()
    server.requests.clear()


def breaker_failures() -> dict:
    return {k: v.get("failures", 0) for k, v in retry_policy._load_all().items()}


def light(env):
    return L.src_local(types.SimpleNamespace(now=env.clock.t))


def calls():
    return rl.read("calls.jsonl")


# ── the classification ────────────────────────────────────────────────

def test_each_answer_of_the_server_gets_its_class():
    now = T0
    fresh = {"last_ok": now - 600}
    assert rl.classify("HTTP 503: " + reloaded(9), {}, now) == ("loading", "reloaded", (9, 171))
    assert rl.classify("HTTP 503: " + SWITCHING, {}, now)[:2] == ("loading", "switching")
    # A timeout or an unreachable switcher: a load when the last call
    # succeeded or a load is on, else the server down.
    assert rl.classify("request failed: The read operation timed out", fresh, now)[0] == "loading"
    assert rl.classify("HTTP 503: " + SWITCHER_DOWN, fresh, now)[:2] == ("loading", "switcher")
    assert rl.classify("request failed: timed out", {}, now)[0] == "down"
    assert rl.classify("request failed: timed out", {"last_ok": now - 600, "last_bad": now - 60}, now)[0] == "down"
    assert rl.classify("request failed: timed out", {"last_ok": now - 2 * rl.RECENT_OK_S}, now)[0] == "down"
    # A backend that dropped its connection is part of a swap; another 500
    # is a load only while one is on.
    conn = "HTTP 500: litellm.InternalServerError: OpenAIException - Connection error."
    assert rl.classify(conn, fresh, now)[:2] == ("loading", "connection")
    assert rl.classify("HTTP 500: boom", fresh, now)[:2] == ("error", "server-error")
    young = {"episode": {"since": now - 60, "until": now + 160, "seen": now - 30}}
    assert rl.classify("HTTP 500: boom", young, now)[0] == "loading"
    # The server down whatever the state: refused, no name, a refused key.
    assert rl.classify("request failed: <urlopen error [Errno 111] Connection refused>", fresh, now)[:2] == \
        ("down", "refused")
    assert rl.classify("request failed: <urlopen error [Errno -2] Name or service not known>", fresh, now)[:2] == \
        ("down", "dns")
    assert rl.classify("HTTP 401: bad key", fresh, now)[:2] == ("down", "auth")
    # Loading answers past a load's worth of time: down.
    old = {"episode": {"since": now - rl.DOWN_AFTER_S - 5, "until": now - 30, "seen": now - 40}}
    assert rl.classify("HTTP 503: " + reloaded(30), old, now)[0] == "down"
    assert rl.classify("answered by other, not m-1", fresh, now)[0] == "error"


def test_a_refused_key_counts_and_a_bad_request_does_not():
    assert not rl._client_fault(rl.RemoteLLMError("HTTP 401: bad key"))
    assert not rl._client_fault(rl.RemoteLLMError("HTTP 403: no"))
    assert rl._client_fault(rl.RemoteLLMError("HTTP 400: context"))
    assert mr._signal({"ok": False, "error": "HTTP 401: bad key"}) is False


def test_a_load_no_one_followed_up_is_forgotten_and_an_outage_is_not():
    since = T0
    young = {"episode": {"since": since, "until": since + 220, "seen": since}}
    assert rl.live_episode(young, since + 220 + rl.DOWN_AFTER_S - 1)
    assert rl.live_episode(young, since + 220 + rl.DOWN_AFTER_S + 1) is None
    down = {"episode": {"since": since, "until": since + 900, "seen": since + rl.DOWN_AFTER_S + 60}}
    assert rl.live_episode(down, since + rl.DOWN_AFTER_S + 60 + rl.STALE_S - 1)
    assert rl.live_episode(down, since + rl.DOWN_AFTER_S + 60 + rl.STALE_S + 1) is None


# ── a load: no breaker, one waiter, the others skip, the light quiet ──

def test_a_load_with_both_503_forms_opens_no_breaker_and_one_caller_waits(env):
    clock = env.clock
    server = Server(clock, load_s=230)     # 3.5 to 4 minutes, as measured
    warm(env, server)
    server.evict()
    quiet = []
    # Other processes while the first caller waits: two ticks, a job that
    # only looks, the bot's small job and the writer for a card.
    clock.at(T0 + 60, lambda: ask(env, server, "mail-tag", label="tag-2"))
    clock.at(T0 + 90, lambda: ask(env, server, "chat-home", wait=False, label="chat"))
    clock.at(T0 + 120, lambda: quiet.append(light(env)))
    clock.at(T0 + 150, lambda: ask(env, server, "draft-writer", wait=False, label="writer"))
    clock.at(T0 + 180, lambda: ask(env, server, "mail-extract", label="extract"))
    clock.at(T0 + 240, lambda: quiet.append(light(env)))
    first = ask(env, server, "mail-tag", label="loader")
    assert first["ok"], env.outcomes
    # The server saw the loader alone: the switch in progress, the reload
    # hint, then the answer once the model was up.
    assert [r["answer"] for r in server.requests] == ["switching", "reloaded", "ok"]
    assert server.requests[-1]["timeout"] >= rl.LOAD_MAX_S, "the loader's ask fits a first answer"
    others = [o for o in env.outcomes if o["purpose"] != "loader"]
    assert [o["purpose"] for o in others] == ["tag-2", "chat", "writer", "extract"]
    assert all(o["loading"] and not o["sent"] and o["waited"] == 0 for o in others), others
    assert all("your own model is loading, about" in o["msg"] for o in others)
    assert first["waited"] < rl.LOADER_TIMEOUT_S
    # No breaker counted a thing, and the light said nothing meanwhile.
    assert all(n == 0 for n in breaker_failures().values()), breaker_failures()
    assert quiet == [[], []]
    st = mr.local_status()
    assert st["reachable"] is True and not st.get("loading")
    # The call log: each loading answer by class and form, and the answer
    # that ended the load with its cost.
    rows = calls()
    assert [(r.get("class"), r.get("form")) for r in rows if not r["ok"]] == \
        [("loading", "switching"), ("loading", "reloaded")]
    assert rows[-1]["ok"] and 200 <= rows[-1]["reload_s"] <= 300 and rows[-1]["reload_skips"] == 4
    assert rl.reload_status()["state"] == ""


def test_a_held_first_call_cut_by_its_timeout_is_asked_again_with_room(env):
    """The tagger's 120-second read timeout cuts the call that started the
    load; it becomes the loader and asks again with a timeout the first
    answer after a load fits, instead of failing and counting."""
    clock = env.clock
    server = Server(clock, hold=True)
    warm(env, server)
    server.evict()
    out = ask(env, server, "mail-tag", timeout=120)
    assert out["ok"]
    assert [r["answer"] for r in server.requests] == ["timeout", "ok"]
    assert server.requests[0]["timeout"] == 120 and server.requests[1]["timeout"] >= rl.LOAD_MAX_S
    assert out["waited"] <= rl.LOAD_S + 30
    assert all(n == 0 for n in breaker_failures().values())
    assert [r.get("class") for r in calls() if not r["ok"]] == ["loading"]


def test_a_job_waits_for_the_loader_without_asking(env):
    """A briefing that finds another process loading asks nothing until the
    load is over, then makes its one call."""
    clock = env.clock
    server = Server(clock)
    warm(env, server)
    rl._edit_reload(lambda st: st.update(episode={"since": T0 - 30, "until": T0 + 190, "seen": T0 - 30,
                                                  "answers": 1, "form": "switching"}))
    held = rl._take_loader()                 # another process is the loader
    assert held is not None

    def loader_done():
        rl._edit_reload(lambda st: rl.apply_ok(st, clock.t))
        rl._let_go(held)
    clock.at(T0 + 200, loader_done)
    out = ask(env, server, "briefing-morning")
    assert out["ok"] and len(server.requests) == 1 and server.requests[0]["t"] >= T0 + 200
    assert set(clock.sleeps) == {rl.POLL_S}


def test_answers_now_says_what_an_interactive_call_would_meet(env):
    """`answers_now` promises a call: it says yes when _gate lets one go out."""
    def sent():
        try:
            return rl._gate(rl.INTERACTIVE, "mail-ask") is None
        except rl.ModelLoadingError:
            return False

    def load(since, until, seen):
        rl._edit_reload(lambda st: st.update(episode={"since": since, "until": until, "seen": seen}))
    assert rl.answers_now() is sent() is True
    load(T0 - 30, T0 + 190, T0 - 30)
    assert rl.answers_now() is sent() is False
    load(T0 - 300, T0 - 80, T0 - 90)         # past its estimate: the next call is the probe
    assert rl.answers_now() is sent() is True
    held = rl._take_loader()                 # another process is the loader
    assert rl.answers_now() is sent() is False
    load(T0 - rl.DOWN_AFTER_S - 60, T0 + 100, T0 - 10)      # past a load: down, the breaker's case
    assert rl.answers_now() is sent() is True
    rl._let_go(held)


# ── a real outage: the breaker opens and the light warns, as today ────

def test_a_real_outage_opens_the_breaker_and_the_light_says_which(env):
    clock = env.clock
    server = Server(clock, down=(T0 + 1, T0 + 3600))
    warm(env, server)
    for k in range(12):                      # the tagger, every two minutes
        clock.at(T0 + 60 + 120 * k, lambda: ask(env, server, "mail-tag", label="tag"))
    clock.at(T0 + 300, lambda: env.outcomes.append({"light": light(env), "t": clock.t}))
    clock.run_until(T0 + 60 + 120 * 12)
    looks = [o for o in env.outcomes if "light" in o]
    assert looks[0]["light"] == [], "a few minutes of loading answers say nothing"
    assert retry_policy.CircuitBreaker("remote-llm").is_open()
    [c] = light(env)
    assert c.id == "local" and c.grace_s == 0, "the load already used the grace"
    assert c.since == T0 + 60
    detail = mr.local_status(verbose=True)["detail"]
    assert "could not reach its model switcher" in detail and "Down for" in detail
    tags = [o for o in env.outcomes if o.get("purpose") == "tag"]
    assert any(o.get("class") == "down" for o in tags)
    # Bounded: no more requests than the ticks made, the loader's asks
    # among them.
    assert len(server.requests) <= 12
    assert all(r.get("class") in ("loading", "down") for r in calls() if not r["ok"])


# ── a flap: an hour of loads and answers ──────────────────────────────

def test_an_hour_of_evictions_waits_a_bounded_time_and_never_hammers(env):
    clock = env.clock
    evictions = [T0 + 300 + 480 * k for k in range(7)]        # every eight minutes
    server = Server(clock, evict_at=evictions)
    warm(env, server)
    looks = []
    for k in range(30):
        clock.at(T0 + 120 * k, lambda: ask(env, server, "mail-tag", label="tag"))
    for k in range(6):
        clock.at(T0 + 600 * k + 5, lambda: ask(env, server, "mail-extract", label="extract"))
    for k in range(4):
        clock.at(T0 + 900 * k + 40, lambda: ask(env, server, "chat-home", wait=False, label="chat"))
        clock.at(T0 + 900 * k + 70, lambda: ask(env, server, "chat-thread-state", wait=False, label="state"))
    for k in range(60):
        clock.at(T0 + 60 * k + 30, lambda: looks.append(light(env)))
    clock.run_until(T0 + 3600)
    asks = [o for o in env.outcomes if "purpose" in o]
    assert len(asks) == 30 + 6 + 8
    # Every load the server made cost one 503 and the loader's one more ask.
    failed = [r for r in server.requests if r["answer"] != "ok"]
    assert server.loads == len(failed) and server.loads >= 6
    assert len(server.requests) <= len([o for o in asks if o.get("ok")]) + server.loads
    assert max(o["waited"] for o in asks) <= rl.LOADER_TIMEOUT_S
    assert all(n == 0 for n in breaker_failures().values()), breaker_failures()
    assert all(x == [] for x in looks), "the light never warned"
    stats = rl.reload_stats(days=1, now=clock.t)
    assert stats["reloads"] == server.loads and stats["down"] == stats["error"] == 0
    assert stats["loading"] == len(failed)


# ── interactive callers get the plain answer at once ──────────────────

def test_an_interactive_caller_gets_the_load_at_once_and_sends_nothing(env):
    clock = env.clock
    server = Server(clock)
    warm(env, server)
    server.evict()
    # The first to meet the load is the chat lane on the local tier: one
    # request, no wait, the plain words.
    out = ask(env, server, "tool-gateway")
    assert out["loading"] and out["sent"] and out["waited"] == 0
    assert out["msg"] == "your own model is loading, about 4 minutes"
    # Meanwhile every interactive caller is told without a request.
    clock.run_until(T0 + 100)
    n = len(server.requests)
    for purpose in ("tool-gateway", "draft-writer", "mail-ask", "commute-reading"):
        o = ask(env, server, purpose)
        assert o["loading"] and not o["sent"] and o["msg"] == "your own model is loading, about 2 minutes"
    env.mp.setenv("EA_GRAPH_LANE", "interactive")      # the bot's own process, or a chat turn's
    assert ask(env, server, "sched-agent")["loading"]
    assert ask(env, server, "chat-thread-state")["loading"]
    assert len(server.requests) == n
    assert all(o["waited"] == 0 for o in env.outcomes)
    # Past the estimate, with no one loading, the next call is the probe.
    clock.run_until(T0 + 260)
    assert ask(env, server, "chat-home")["ok"]


def test_the_bots_small_jobs_never_fall_back_on_kept_mail(env):
    """A Home briefing of a kept item asks the owner's own model alone; a
    load is a failed local call, never a hosted one."""
    import home_deeper as D
    server = Server(env.clock)
    warm(env, server)
    server.evict()
    env.mp.setenv("EA_GRAPH_LANE", "interactive")
    assert ask(env, server, "chat-home")["loading"]
    got = D._ask_local("brief this")
    assert not got["ok"] and "ModelLoadingError" in got["reason"]
    assert D.route("facts", cfg={"endpoint": "https://llm.example.edu/v1", "model": MODEL}) == ["local"]
    assert D.route("local", cfg={"endpoint": "https://llm.example.edu/v1", "model": MODEL}) == ["local"]


def test_a_ping_always_asks_and_names_the_class(env, capsys):
    server = Server(env.clock)
    warm(env, server)
    server.evict()
    env.mp.setattr(rl.urllib.request, "urlopen", server)
    assert rl.main(["ping"]) == 1
    assert "ping failed (loading: switching)" in capsys.readouterr().err
    assert len(server.requests) == 1


# ── the light's words ─────────────────────────────────────────────────

def test_the_lights_words_are_about_his_own_model(env, monkeypatch):
    state = {"configured": True, "model": "local-model", "reachable": False, "detail": "No answer."}
    monkeypatch.setattr(mr, "local_status", lambda verbose=False: dict(state))
    monkeypatch.setattr(mr, "hosted_default", lambda routing=None: "codex")
    [c] = light(env)
    assert c.title == "Your own AI model is not answering"
    assert "Codex" not in c.title + c.line and "Claude" not in c.title + c.line
    sentences = [s.strip() for s in c.todo.split(". ") if s.strip()]
    hosted = [s for s in sentences if "Codex" in s]
    assert len(hosted) == 1 and "not answering" not in hosted[0] and "Open Models" in hosted[0]
    assert c.grace_s == L.LOCAL_GRACE_S == rl.DOWN_AFTER_S
    state.update(reachable=None, loading=True)
    assert light(env) == []


# ── the weekly line and the measurement ───────────────────────────────

def _rec(t, ok=True, error="", purpose="mail-tag", latency_ms=500, **kw):
    from datetime import datetime
    return {"ts": datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds"),
            "purpose": purpose, "ok": ok, "latency_ms": latency_ms,
            **({"error": error} if error else {}), **kw}


def test_reload_stats_tell_reloads_from_failures_in_an_old_log():
    t = T0
    recs = [_rec(t), _rec(t + 600, False, "HTTP 503: " + SWITCHING),
            _rec(t + 720, False, "HTTP 503: " + reloaded(120)),
            _rec(t + 820, latency_ms=4000),                           # the load ends
            _rec(t + 900, False, "HTTP 400: bad request"),             # says nothing of the server
            _rec(t + 1000, False, "request failed: <urlopen error [Errno 111] Connection refused>"),
            _rec(t + 2000),
            # An outage: loading answers well past a load's worth of time.
            _rec(t + 3000, False, "HTTP 503: " + SWITCHER_DOWN),
            _rec(t + 3400, False, "HTTP 503: " + SWITCHER_DOWN),
            _rec(t + 3800, False, "HTTP 503: " + SWITCHER_DOWN),
            _rec(t + 4400)]
    st = rl.reload_stats(recs, days=1, now=t + 5000)
    assert (st["reloads"], st["outages"], st["loading"], st["down"], st["error"]) == (1, 1, 4, 2, 0)
    assert 200 <= st["lost_s"] <= 230 and st["outage_s"] == 1400
    rows = rl.replay(recs)
    assert [r.get("class") for r in rows if not r["ok"]] == \
        ["loading", "loading", "down", "loading", "loading", "down"]


def test_the_weekly_report_has_a_reload_line():
    import mail_privacy as mp
    line = mp._reload_line({"days": 7, "reloads": 14, "lost_s": 3300, "outages": 1, "outage_s": 1500,
                            "loading": 20, "down": 3, "error": 1,
                            "by_day": {"2026-12-01": {"reloads": 2, "loading": 3},
                                       "2026-12-02": {"reloads": 0, "loading": 0}}})
    assert line == ("Own model reloads: 14 in 7 days (2.0 a day; 12-01 2), 55 min lost to them, "
                    "20 answers while loading. Failures apart from reloads: 4 (1 outage, 25 min).")
    assert mp._reload_line({}) == ""


# ── the light's grace, from the loads measured here (#883) ────────────
# On a server that other users switch to other models, a load is often two
# or three in a row, so one load's length (LOAD_MAX_S) is no measure of a
# normal one. The light waits as long as the loads measured over the last
# two weeks run (their 95th percentile and a minute), never less than two
# slow loads and never more than GRACE_MAX_S.

DAY = 86400.0


def _history(lengths, now=T0, spread=DAY):
    """Made-up loads, evenly spaced over `spread` seconds before `now`."""
    step = spread / max(1, len(lengths))
    return {"loads": [[now - (i + 1) * step, float(s)] for i, s in enumerate(reversed(lengths))]}


def test_with_few_loads_measured_the_grace_is_two_slow_loads():
    assert rl.load_grace_s({}, T0) == rl.DOWN_AFTER_S
    assert rl.load_grace_s(_history([900] * (rl.GRACE_MIN_N - 1)), T0) == rl.DOWN_AFTER_S


def test_single_and_double_loads_keep_the_floor():
    hist = _history([218, 221, 437, 440, 219, 436, 222, 437, 218, 437, 220, 445] * 2)
    assert rl.load_grace_s(hist, T0) == rl.DOWN_AFTER_S


def test_triple_loads_raise_the_grace_past_them():
    """One episode in seven is three loads in a row (657 s), as on the
    install that filed #883: the grace covers them, so none of them shows."""
    lengths = [218] * 8 + [437] * 9 + [657] * 3
    g = rl.load_grace_s(_history(lengths), T0)
    assert g == 657 + rl.GRACE_PAD_S
    assert all(s < g for s in lengths)


def test_a_reload_longer_than_the_measured_ones_still_shows():
    lengths = [218] * 30 + [437] * 30 + [657] * 6 + [880, 963]
    g = rl.load_grace_s(_history(lengths), T0)
    assert 657 < g < 963
    # Frequent long outages never lift it past the ceiling.
    assert rl.load_grace_s(_history([3 * 3600] * 50), T0) == rl.GRACE_MAX_S


def test_loads_older_than_the_window_do_not_count():
    old = _history([900] * 40, now=T0 - (rl.GRACE_DAYS + 1) * DAY)
    recent = _history([218] * 20)
    assert rl.load_grace_s({"loads": old["loads"] + recent["loads"]}, T0) == rl.DOWN_AFTER_S
    st = dict(old)
    rl.keep_load(st, T0, 437)
    assert st["loads"] == [[round(T0), 437]]
    rl.keep_load(st, T0 + 1, 10 * 3600)
    assert st["loads"][-1] == [round(T0 + 1), rl.GRACE_MAX_S]


def test_the_state_keeps_its_loads_and_drops_what_is_not_one():
    raw = {"last_ok": T0, "loads": [[T0, 437], [T0, "x"], ["y", 1], [T0, -5], [T0], [T0, 218.0]]}
    assert rl._clean_state(raw)["loads"] == [[T0, 437.0], [T0, 218.0]]
    raw["loads"] = [[T0 + i, 1] for i in range(rl.LOADS_KEPT + 20)]
    assert len(rl._clean_state(raw)["loads"]) == rl.LOADS_KEPT


def test_each_episode_that_ends_in_an_answer_is_kept():
    st = {}
    rl.apply_failure(st, "HTTP 503: " + SWITCHING, T0)
    got = rl.apply_ok(st, T0 + 437, T0 + 330)          # asked near the estimate
    assert got["reload_s"] == 437 and st["loads"] == [[round(T0 + 437), 437]]
    for t in (T0 + 1000, T0 + 1400, T0 + 1800):
        rl.apply_failure(st, "HTTP 503: " + SWITCHER_DOWN, t)
    got = rl.apply_ok(st, T0 + 2000, T0 + 1990)
    assert got["outage_s"] == 1000 and st["loads"][-1] == [round(T0 + 2000), 1000]
    rl.apply_ok(st, T0 + 2100)                       # no episode: nothing kept
    assert len(st["loads"]) == 2


def test_an_install_from_before_takes_its_loads_from_the_call_log(env):
    t = env.clock.t - 3 * DAY
    for i in range(12):
        base = t + i * 3600
        for rec in (_rec(base), _rec(base + 600, False, "HTTP 503: " + SWITCHING),
                    _rec(base + 1257, latency_ms=4000)):
            rl.append("calls.jsonl", rec)
    owner_trust.write_owner_file(rl.store_dir() / rl.RELOAD_FILE, json.dumps(
        {"last_ok": env.clock.t - 900, "episode": {"since": env.clock.t - 437, "seen": env.clock.t - 200,
                                                   "until": env.clock.t, "answers": 2}}).encode(), mode=0o600)
    got = rl._note_ok(started=env.clock.t - 5)
    assert got["reload_s"] == 437
    st = rl.reload_state()
    assert len(st["loads"]) == 13 and st["loads"][-1][1] == 437
    # The log's twelve loads, as replay measures them (no one asked near
    # their end, so each is the estimate), then this one.
    assert [x[1] for x in st["loads"][:-1]] == [rl.LOAD_S] * 12
    assert rl.load_grace_s(st) == rl.DOWN_AFTER_S
    assert rl.reload_stats(days=7, now=env.clock.t)["grace_s"] == rl.DOWN_AFTER_S


def test_the_light_waits_as_long_as_the_loads_measured_here(env, monkeypatch):
    """An episode inside the measured grace stays off the light; one that
    outlasts it shows at once; with nothing measured it is two slow loads."""
    now = env.clock.t
    lengths = [218] * 8 + [437] * 9 + [657] * 3
    owner_trust.write_owner_file(rl.store_dir() / rl.RELOAD_FILE,
                                 json.dumps(_history(lengths, now)).encode(), mode=0o600)
    g = rl.load_grace_s()
    assert g == 657 + rl.GRACE_PAD_S and L.local_grace_s() == g
    state = {"configured": True, "model": "local-model", "reachable": False, "detail": "Down."}
    monkeypatch.setattr(mr, "local_status", lambda verbose=False: dict(state))
    monkeypatch.setattr(mr, "hosted_default", lambda routing=None: "codex")
    state["down_since"] = now - 660                  # a triple load, past DOWN_AFTER_S
    assert light(env) == []
    state["down_since"] = now - g - 1                # longer than any measured
    [c] = light(env)
    assert c.grace_s == 0 and c.since == now - g - 1
    # No episode (the breaker paused calls): the grace from first sight.
    state.pop("down_since")
    [c] = light(env)
    assert c.grace_s == g
    # Nothing measured: the old grace.
    owner_trust.write_owner_file(rl.store_dir() / rl.RELOAD_FILE, b"{}\n", mode=0o600)
    state["down_since"] = now - rl.DOWN_AFTER_S + 30
    assert light(env) == []
    state["down_since"] = now - rl.DOWN_AFTER_S - 1
    assert len(light(env)) == 1


def test_the_report_says_how_long_the_light_lets_a_load_run():
    import mail_privacy as mp
    line = mp._reload_line({"days": 7, "reloads": 3, "lost_s": 900, "outages": 0, "outage_s": 0,
                            "loading": 4, "down": 0, "error": 0, "by_day": {}, "grace_s": 720})
    assert line.endswith(f"Failures apart from reloads: 0. The status light lets a load run 12 min "
                         f"(the loads of the last {rl.GRACE_DAYS} days).")
