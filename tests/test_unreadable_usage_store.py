"""A usage store that cannot be read is unknown usage, not zero usage.

Every failed read used to come back as "no rows". Statistics then showed a day
with no requests and no cost, and a token budget counted from an empty table:
one failed read while the lifetime totals were being built, and an account far
past its cap was served again until the next restart. These tests make the
reads fail and require each figure to say so. Nothing here touches the network.
"""

import json
import sqlite3
import threading
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

import claude_unlimited.daemon as daemon
import claude_unlimited.db as db
import claude_unlimited.usage_history as usage_history
from claude_unlimited.config import Pool, Profile, load_pool, save_pool
from claude_unlimited.gateway import Gateway
from claude_unlimited.router import ProfileState
from claude_unlimited.upstream import UpstreamResponse


class _Conn:
    def close(self):
        pass


@pytest.fixture
def served(monkeypatch, tmp_path):
    """A gateway environment; the list holds the Profile of every request that went out."""
    monkeypatch.setattr("claude_unlimited.config.APP_DIR", tmp_path)
    monkeypatch.setattr("claude_unlimited.config.CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr("claude_unlimited.gateway.runtime_state.RUNTIME_STATE_FILE", tmp_path / "runtime_state.json")
    monkeypatch.setattr(usage_history, "ROLLUP_RETRY_SECONDS", 0.0, raising=False)

    class Store:
        def get_token(self, profile_id):
            return "real-token"

    monkeypatch.setattr("claude_unlimited.gateway.secret_store", Store())
    db.close_this_thread()
    yield []
    db.close_this_thread()


@pytest.fixture
def broken(monkeypatch):
    """broken(True) makes every read fail, broken(False) lets them through again,
    and broken("some SQL") fails the next read holding that text, once."""
    real = db._ReadPool.run
    state = {"fail": False, "reads": 0}

    def run(self, sql, params):
        state["reads"] += 1
        if state["fail"] is True or (state["fail"] and state["fail"] in sql):
            state["fail"] = state["fail"] is True
            raise sqlite3.DatabaseError("database disk image is malformed")
        return real(self, sql, params)

    monkeypatch.setattr(db._ReadPool, "run", run)

    def switch(fail):
        state["fail"] = fail
        return state
    return switch


def _budgeted(tokens_used, budget=1000):
    save_pool(Pool(profiles=[Profile(id="a", name="A", kind="api", priority=1, automatic=True, enabled=True,
                                     token_threshold=budget)]))
    usage_history.record("a", None, "claude-sonnet-5", {"input_tokens": tokens_used, "output_tokens": 0})


def _gateway(served):
    def transport(req):
        served.append("a")
        return UpstreamResponse(status=200, headers={}, body_chunks=iter([b"ok"]), connection=_Conn())
    return Gateway(transport=transport)


def _ask(gw):
    return gw.handle("POST", "/v1/messages", {}, b"{}")


# ---- token budgets ----------------------------------------------------------

def test_one_failed_read_does_not_switch_a_spent_token_budget_off(served, broken):
    _budgeted(1100)
    gw = _gateway(served)
    broken("GROUP BY profile_id")
    assert [_ask(gw).status for _ in range(3)] == [503, 503, 503]
    assert served == []


def test_an_account_under_its_budget_is_held_only_while_the_count_is_unknown(served, broken, monkeypatch):
    said = []
    monkeypatch.setattr("claude_unlimited.notifications.send_linux_notification", lambda title, text: said.append(text))
    _budgeted(150)
    gw = _gateway(served)
    broken(True)
    assert _ask(gw).status == 503
    assert _ask(gw).status == 503
    assert gw.runtime_snapshot()["a"].state == ProfileState.EXHAUSTED
    assert [text for text in said if "token count cannot be read" in text] == [
        "A is held: its token count cannot be read, so its token budget cannot be checked."]

    broken(False)
    assert _ask(gw).profile_id == "a"
    assert served == ["a"]


def test_an_account_under_its_monthly_cap_is_held_only_while_its_cost_is_unknown(served, broken, monkeypatch):
    said = []
    monkeypatch.setattr("claude_unlimited.notifications.send_linux_notification", lambda title, text: said.append(text))
    save_pool(Pool(profiles=[Profile(id="a", name="A", kind="api", automatic=True, enabled=True,
                                     monthly_budget_cap=100.0)]))
    gw = _gateway(served)
    broken(True)
    assert [_ask(gw).status, _ask(gw).status] == [503, 503]
    assert [text for text in said if "cost this month" in text] == [
        "A is held: its cost this month cannot be read, so its monthly budget cap cannot be checked."]
    broken(False)
    assert _ask(gw).profile_id == "a"


@pytest.mark.parametrize("unreadable", [True, False])
def test_removing_the_budget_brings_the_account_back(served, broken, unreadable):
    _budgeted(1100)
    gw = _gateway(served)
    broken(unreadable)
    assert _ask(gw).status == 503
    save_pool(Pool(profiles=[Profile(id="a", name="A", kind="api", automatic=True, enabled=True)]))
    assert _ask(gw).profile_id == "a"


def test_an_account_whose_own_quota_is_spent_is_not_brought_back(served):
    save_pool(Pool(profiles=[Profile(id="a", name="A", kind="api", automatic=True, enabled=True)]))
    gw = _gateway(served)
    gw.runtime_snapshot()
    gw._runtime["a"] = replace(gw._runtime["a"], state=ProfileState.EXHAUSTED)
    assert _ask(gw).status == 503


def test_an_account_without_a_token_budget_is_served_either_way(served, broken):
    save_pool(Pool(profiles=[Profile(id="a", name="A", kind="api", automatic=True, enabled=True)]))
    gw = _gateway(served)
    broken(True)
    assert _ask(gw).profile_id == "a"


def test_a_count_that_can_be_read_again_does_not_end_a_cooldown(served, broken):
    _budgeted(150)
    gw = _gateway(served)
    gw.runtime_snapshot()
    until = datetime.now(timezone.utc) + timedelta(minutes=5)
    gw._runtime["a"] = replace(gw._runtime["a"], state=ProfileState.COOLDOWN, cooldown_until=until)
    broken(True)
    assert gw.runtime_snapshot()["a"].state == ProfileState.EXHAUSTED
    broken(False)
    held = gw.runtime_snapshot()["a"]
    assert (held.state, held.cooldown_until) == (ProfileState.COOLDOWN, until)


def test_a_health_check_that_passes_while_the_count_is_unknown_ends_its_cooldown(served, broken):
    save_pool(Pool(profiles=[
        Profile(id="a", name="A", kind="api", automatic=True, enabled=True, token_threshold=1000,
                base_url="http://model.test:8000", health_url="http://model.test:9000/health"),
        Profile(id="b", name="B", kind="api", priority=2, automatic=True, enabled=True)]))
    gw = _gateway(served)
    gw.runtime_snapshot()
    a = load_pool().get("a")
    for _ in range(gw.HEALTH_FAILURES_TO_COOL):
        gw.record_health(a, False, "HTTP 503")
    assert gw.runtime_snapshot()["a"].state == ProfileState.COOLDOWN
    broken(True)
    assert gw.runtime_snapshot()["a"].state == ProfileState.EXHAUSTED
    gw.record_health(a, True, "")
    assert gw.runtime_snapshot()["a"].state == ProfileState.EXHAUSTED    # still held for its budget
    broken(False)
    assert gw.runtime_snapshot()["a"].state == ProfileState.ELIGIBLE


def test_totals_that_failed_to_build_are_not_kept_and_not_rebuilt_at_once(served, broken, monkeypatch):
    monkeypatch.setattr(usage_history, "ROLLUP_RETRY_SECONDS", 60.0)
    _budgeted(150)
    state = broken(True)
    for _ in range(3):
        with pytest.raises(db.StoreError):
            usage_history.totals_by_profile()
    assert state["reads"] == 1        # routing asks on every request; each build is a pass over the table

    broken(False)
    monkeypatch.setattr(usage_history.time, "monotonic", lambda real=usage_history.time.monotonic: real() + 61)
    assert usage_history.totals_by_profile()["a"]["tokens"] == 150


# ---- what the Dashboard is told ---------------------------------------------

@pytest.fixture
def get(served, monkeypatch, tmp_path):
    server = daemon.make_server(host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def fetch(path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}{path}", timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())
    yield fetch
    server.shutdown()
    thread.join(timeout=2)
    server.server_close()


@pytest.mark.parametrize("path", ["/api/usage/stats", "/api/usage/summary", "/api/usage/projects"])
def test_a_report_that_cannot_be_read_is_an_error_not_zeros(get, broken, path):
    _budgeted(150)
    broken(True)
    status, body = get(path)
    assert (status, body["error"]) == (503, "store_unreadable")
    assert "malformed" in body["message"]
    broken(False)
    assert get(path)[0] == 200


def test_the_profiles_are_still_listed_with_their_figures_unknown(get, broken):
    _budgeted(150)
    broken(True)
    status, body = get("/api/profiles")
    assert status == 200
    assert (body["profiles"][0]["tokens_total"], body["profiles"][0]["cost_usd_total"]) == (None, None)
    broken(False)
    assert get("/api/profiles")[1]["profiles"][0]["tokens_total"] == 150
