"""An api Profile's health_url: read while the user is active, with no
credential, and folded into rotation as a cooldown that a passing read
lifts."""

import json
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import claude_unlimited.gateway as gateway_module
import claude_unlimited.profiles as profile_repo
from claude_unlimited import config, daemon, export_import, upstream
from claude_unlimited.config import Pool, Profile, load_pool, save_pool
from claude_unlimited.gateway import Gateway
from claude_unlimited.observation import BudgetUnavailable, ShortRateLimit
from claude_unlimited.router import ProfileState
from claude_unlimited.upstream import UpstreamResponse


class FakeSecretStore:
    def __init__(self):
        self.tokens = {"a": "test-key-server", "b": "test-key-backup"}

    def get_token(self, profile_id):
        return self.tokens[profile_id]

    def set_token(self, profile_id, value):
        self.tokens[profile_id] = value

    def delete_token(self, profile_id):
        self.tokens.pop(profile_id, None)

    def has_token(self, profile_id):
        return profile_id in self.tokens


@pytest.fixture
def store(monkeypatch):
    fake = FakeSecretStore()
    monkeypatch.setattr(gateway_module, "secret_store", fake)
    monkeypatch.setattr(profile_repo, "secret_store", fake)
    monkeypatch.setattr(export_import, "secret_store", fake)
    return fake


def _api(**overrides) -> Profile:
    fields = dict(id="a", name="Server", kind="api", base_url="http://model.test", priority=1,
                  automatic=True, enabled=True, health_url="http://model.test/health")
    fields.update(overrides)
    return Profile(**fields)


def _backup(**overrides) -> Profile:
    return _api(**{"id": "b", "name": "Backup", "priority": 2, "health_url": None, **overrides})


def _turn() -> bytes:
    return json.dumps({"model": "claude-opus-5", "max_tokens": 1024, "stream": False,
                       "messages": [{"role": "user", "content": "hi"}]}).encode()


def _gateway() -> Gateway:
    return Gateway(transport=lambda req: UpstreamResponse(
        status=200, headers={}, body_chunks=iter([b"{}"]), connection=None))


@pytest.fixture
def server():
    seen = []
    answer = {"status": 200, "headers": {}}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, {k.lower() for k in self.headers.keys()}))
            self.send_response(answer["status"])
            for key, value in answer["headers"].items():
                self.send_header(key, value)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", seen, answer
    httpd.shutdown()
    httpd.server_close()


def test_a_2xx_answer_is_up_and_no_credential_is_sent(server):
    url, seen, _ = server

    assert upstream.check_health(f"{url}/health?ready=1") == (True, "HTTP 200")
    path, headers = seen[0]
    assert path == "/health?ready=1"
    assert not headers & {"authorization", "x-api-key", "cookie"}


def test_any_other_answer_is_down_and_a_redirect_is_not_followed(server):
    url, seen, answer = server
    answer["status"] = 503
    assert upstream.check_health(f"{url}/health") == (False, "HTTP 503")

    answer.update(status=302, headers={"Location": f"{url}/elsewhere"})
    assert upstream.check_health(f"{url}/health") == (False, "HTTP 302")
    assert [path for path, _ in seen] == ["/health", "/health"]


def test_no_answer_is_down_and_never_raises():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        ok, detail = upstream.check_health(f"http://127.0.0.1:{port}/health", timeout=0.2)
    finally:
        listener.close()
    assert ok is False and detail

    ok, detail = upstream.check_health(f"http://127.0.0.1:{port}/health", timeout=0.2)
    assert ok is False and detail


@pytest.mark.parametrize("opening, repeated", [
    (b"HTTP/1.1 200 OK\r\n", b"X-Filler: 1\r\n"),
    (b"", b"H"),
])
def test_the_timeout_bounds_the_whole_read_not_each_step_of_it(opening, repeated):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    hung_up = threading.Event()

    def drip():
        conn, _ = listener.accept()
        try:
            conn.recv(4096)
            conn.sendall(opening)
            for _ in range(60):
                conn.sendall(repeated)
                time.sleep(0.1)
        except OSError:
            hung_up.set()

    threading.Thread(target=drip, daemon=True).start()
    started = time.monotonic()
    try:
        answer = upstream.check_health(f"http://127.0.0.1:{listener.getsockname()[1]}/health", timeout=0.3)
        took = time.monotonic() - started
        assert answer == (False, "no answer within 0.3 s")
        assert took < 2
        assert hung_up.wait(3), "the abandoned read must let go of its connection"
    finally:
        listener.close()


def test_a_health_url_that_streams_forever_is_up_as_soon_as_it_says_so():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def stream():
        conn, _ = listener.accept()
        try:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n")
            for _ in range(60):
                conn.sendall(b":\n\n")
                time.sleep(0.1)
        except OSError:
            pass

    threading.Thread(target=stream, daemon=True).start()
    try:
        assert upstream.check_health(f"http://127.0.0.1:{listener.getsockname()[1]}/events",
                                     timeout=2.0) == (True, "HTTP 200")
    finally:
        listener.close()


def test_a_malformed_url_is_a_failed_read_and_never_raises():
    ok, detail = upstream.check_health("http://[::1/health")
    assert ok is False and "Invalid IPv6 URL" in detail


def test_two_failed_reads_take_the_profile_out_of_rotation_and_a_passing_one_puts_it_back(store):
    save_pool(Pool(profiles=[_api(), _backup()]))
    gw = _gateway()
    server = load_pool().get("a")

    gw.record_health(server, False, "HTTP 503")
    served = gw.handle("POST", "/v1/messages", {}, _turn())
    assert served.profile_id == "a", "one failed read is not enough"
    list(served.body_chunks)

    gw.record_health(server, False, "HTTP 503")
    assert gw._runtime["a"].state == ProfileState.COOLDOWN
    assert gw.handle("POST", "/v1/messages", {}, _turn()).profile_id == "b"

    gw.record_health(server, True, "HTTP 200")
    assert gw._runtime["a"].state == ProfileState.ELIGIBLE
    assert gw._runtime["a"].cooldown_until is None


def test_each_further_failed_read_renews_the_cooldown(store):
    save_pool(Pool(profiles=[_api(), _backup()]))
    gw = _gateway()
    server = load_pool().get("a")
    gw.record_health(server, False, "HTTP 503")
    gw.record_health(server, False, "HTTP 503")
    first = gw._runtime["a"].cooldown_until

    gw.record_health(server, False, "HTTP 503")

    assert gw._runtime["a"].state == ProfileState.COOLDOWN
    assert gw._runtime["a"].cooldown_until >= first


def test_a_failed_read_never_shortens_a_longer_cooldown(store):
    save_pool(Pool(profiles=[_api(), _backup()]))
    gw = _gateway()
    gw._sync_snapshot(load_pool())
    gw._observe("a", ShortRateLimit(retry_after_seconds=1200), datetime.now(timezone.utc))
    longer = gw._runtime["a"].cooldown_until
    server = load_pool().get("a")

    gw.record_health(server, False, "HTTP 503")
    gw.record_health(server, False, "HTTP 503")

    assert gw._runtime["a"].cooldown_until == longer


def test_a_passing_read_does_not_lift_a_cooldown_a_request_set_since(store):
    save_pool(Pool(profiles=[_api(), _backup()]))
    gw = _gateway()
    server = load_pool().get("a")
    gw.record_health(server, False, "HTTP 503")
    gw.record_health(server, False, "HTTP 503")
    gw._observe("a", ShortRateLimit(retry_after_seconds=600), datetime.now(timezone.utc))

    gw.record_health(server, True, "HTTP 200")

    assert gw._runtime["a"].state == ProfileState.COOLDOWN
    assert gw._runtime["a"].cooldown_until > datetime.now(timezone.utc) + timedelta(seconds=300)


@pytest.mark.parametrize("others", [[], [{"automatic": False}], [{"enabled": False}]])
def test_the_only_profile_that_can_serve_stays_in_use(store, others):
    """The check may be wrong (a mistyped path answers 404) or the server just
    slow; with nowhere else to go, cooling it would refuse every turn."""
    save_pool(Pool(profiles=[_api(), *(_backup(**fields) for fields in others)]))
    gw = _gateway()
    server = load_pool().get("a")

    for _ in range(3):
        gw.record_health(server, False, "HTTP 404")

    assert gw.handle("POST", "/v1/messages", {}, _turn()).status == 200


def test_a_cooled_profile_is_used_again_when_no_other_is_left(store):
    save_pool(Pool(profiles=[_api(), _backup()]))
    gw = _gateway()
    server = load_pool().get("a")
    gw.record_health(server, False, "HTTP 503")
    gw.record_health(server, False, "HTTP 503")
    assert gw._runtime["a"].state == ProfileState.COOLDOWN
    gw._observe("b", ShortRateLimit(retry_after_seconds=600), datetime.now(timezone.utc))

    gw.record_health(server, False, "HTTP 503")

    assert gw.handle("POST", "/v1/messages", {}, _turn()).profile_id == "a"


def test_a_failed_read_while_the_profile_answers_a_turn_is_not_counted(store):
    save_pool(Pool(profiles=[_api(), _backup()]))
    gw = _gateway()
    server = load_pool().get("a")
    streaming = gw.handle("POST", "/v1/messages", {}, _turn())

    for _ in range(3):
        gw.record_health(server, False, "no answer within 5 s")
    assert gw._runtime["a"].state == ProfileState.ELIGIBLE

    list(streaming.body_chunks)
    gw.record_health(server, False, "HTTP 503")
    assert gw._runtime["a"].state == ProfileState.ELIGIBLE, "the first read that counts"
    gw.record_health(server, False, "HTTP 503")
    assert gw._runtime["a"].state == ProfileState.COOLDOWN


def test_a_pinned_turn_on_a_profile_found_down_does_not_let_its_cooldown_run_out(store):
    save_pool(Pool(profiles=[_api(), _backup()]))
    gw = _gateway()
    server = load_pool().get("a")
    gw.record_health(server, False, "HTTP 503")
    gw.record_health(server, False, "HTTP 503")
    first = gw._runtime["a"].cooldown_until
    pinned = gw.handle("POST", "/v1/messages", {}, _turn(), forced_profile_id="a")

    gw.record_health(server, False, "HTTP 503")

    assert pinned.status == 200
    assert gw._runtime["a"].cooldown_until > first


def test_a_passing_read_gives_back_the_rest_of_a_cooldown_a_request_set_before(store):
    save_pool(Pool(profiles=[_api(), _backup()]))
    gw = _gateway()
    gw._sync_snapshot(load_pool())
    gw._observe("a", ShortRateLimit(retry_after_seconds=60), datetime.now(timezone.utc))
    asked_for = gw._runtime["a"].cooldown_until
    server = load_pool().get("a")
    for _ in range(3):
        gw.record_health(server, False, "HTTP 503")
    assert gw._runtime["a"].cooldown_until > asked_for

    gw.record_health(server, True, "HTTP 200")

    assert gw._runtime["a"].state == ProfileState.COOLDOWN
    assert gw._runtime["a"].cooldown_until == asked_for


@pytest.mark.parametrize("left, status", [(60.0, 402), (0.2, 200)])
def test_a_402_keeps_its_own_hour_and_the_flag_goes_with_it(store, left, status):
    """The flag refuses pinned turns, so it must not outlive the cooldown it
    came with, nor be cleared before that ends."""
    save_pool(Pool(profiles=[_api(), _backup()]))
    gw = _gateway()
    gw._sync_snapshot(load_pool())
    gw._observe("a", BudgetUnavailable(), datetime.now(timezone.utc) - timedelta(hours=1) + timedelta(seconds=left))
    server = load_pool().get("a")
    gw.record_health(server, False, "HTTP 503")
    gw.record_health(server, False, "HTTP 503")
    if left < 1:
        time.sleep(left + 0.05)
    gw.record_health(server, False, "HTTP 503")
    assert gw._runtime["a"].budget_unavailable is (status == 402)

    gw.record_health(server, True, "HTTP 200")

    assert gw._runtime["a"].state == (ProfileState.COOLDOWN if status == 402 else ProfileState.ELIGIBLE)
    assert gw.handle("POST", "/v1/messages", {}, _turn(), forced_profile_id="a").status == status


def test_the_state_file_is_written_only_when_a_read_changes_something(store, monkeypatch):
    save_pool(Pool(profiles=[_api(), _backup()]))
    gw = _gateway()
    server = load_pool().get("a")
    writes = []
    monkeypatch.setattr(gw, "_persist", lambda: writes.append(1))

    for ok in (True, True, False, True):
        gw.record_health(server, ok, "")
    assert writes == []

    for ok in (False, False, True, True):
        gw.record_health(server, ok, "")
    assert len(writes) == 2, "once when it is cooled, once when it is back"

    save_pool(Pool(profiles=[_api()]))
    for _ in range(3):
        gw.record_health(server, False, "")
    assert len(writes) == 2, "the only profile is not cooled, so nothing changed"


class _Activity:
    def __init__(self, active):
        self.active = active

    def is_active(self):
        return self.active


class _Recorder:
    def __init__(self):
        self.calls = []

    def record_health(self, profile, ok, detail):
        self.calls.append((profile.id, ok, detail))


def test_reads_happen_only_while_the_user_is_active_and_only_for_profiles_that_set_a_url(monkeypatch):
    save_pool(Pool(profiles=[
        _api(), _api(id="off", name="Off", enabled=False), _api(id="none", name="None", health_url=None),
        Profile(id="o", name="Sub", kind="oauth", priority=3, automatic=True, enabled=True),
    ]))
    reads, recorder = [], _Recorder()
    monkeypatch.setattr(upstream, "check_health", lambda url: reads.append(url) or (False, "HTTP 503"))
    monkeypatch.setattr(daemon, "_gateway", recorder)

    monkeypatch.setattr(daemon, "_usage_probe", _Activity(False))
    daemon._run_health_checks()
    assert reads == []

    monkeypatch.setattr(daemon, "_usage_probe", _Activity(True))
    daemon._run_health_checks()
    assert reads == ["http://model.test/health"]
    assert recorder.calls == [("a", False, "HTTP 503")]


def test_one_profile_whose_check_breaks_does_not_cost_the_others_theirs(monkeypatch):
    save_pool(Pool(profiles=[_api(), _backup(health_url="http://backup.test/health")]))
    reads = []

    class Breaks:
        def record_health(self, profile, ok, detail):
            reads.append(profile.id)
            raise RuntimeError("broken")

    monkeypatch.setattr(upstream, "check_health", lambda url: (True, "HTTP 200"))
    monkeypatch.setattr(daemon, "_gateway", Breaks())
    monkeypatch.setattr(daemon, "_usage_probe", _Activity(True))

    daemon._run_health_checks()

    assert reads == ["a", "b"]


def test_the_url_is_validated_and_belongs_to_api_profiles_only(store):
    p = profile_repo.create_profile(name="Server", kind="api", credential="test-key-1234",
                                    base_url="http://model.test", health_url="http://model.test/health")
    assert load_pool().get(p.id).health_url == "http://model.test/health"

    for bad in ("ftp://model.test/health", "model.test/health", 8000, "http://localhost:99999/health",
                "http://localhost:80a/health", "http://[::1/health"):
        with pytest.raises(profile_repo.ValidationError):
            profile_repo.update_profile(p.id, health_url=bad)
    assert profile_repo.update_profile(p.id, health_url=None).health_url is None

    with pytest.raises(profile_repo.ValidationError, match="API profiles only"):
        profile_repo.create_profile(name="Sub", kind="oauth", credential="test-key-1234",
                                    account_uuid="u1", health_url="http://model.test/health")


def test_a_hand_edited_value_that_is_not_a_url_string_loads_as_unset():
    save_pool(Pool(profiles=[_api()]))
    for bad in (8000, "   "):
        data = json.loads(config.CONFIG_FILE.read_text())
        data["profiles"][0]["health_url"] = bad
        config.CONFIG_FILE.write_text(json.dumps(data))
        assert load_pool().get("a").health_url is None


def test_the_dashboard_sees_the_url():
    assert daemon._profile_to_public_dict(_api())["health_url"] == "http://model.test/health"


def test_export_and_import_carry_the_url(store):
    profile_repo.create_profile(name="Server", kind="api", credential="test-key-1234",
                                base_url="http://model.test", health_url="http://model.test/health")
    bundle = export_import.build_export_bundle(include_profiles=True, include_settings=False,
                                               include_activity=False, passphrase="a passphrase for tests")
    parsed = export_import.import_bundle(bundle, passphrase="a passphrase for tests")
    assert parsed.profiles[0]["health_url"] == "http://model.test/health"

    export_import.apply_import(parsed, import_profiles=True, import_settings=False)
    imported = [p for p in load_pool().profiles if p.name == "Server"][-1]
    assert imported.health_url == "http://model.test/health"
