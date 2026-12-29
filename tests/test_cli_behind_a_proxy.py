"""With http_proxy set, the way to the daemon on 127.0.0.1 stays on this computer."""

import json
import os
import re
import shutil
import subprocess
import threading
import types
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import pytest

import claude_unlimited.cli as cli
from claude_unlimited.config import Pool, Profile, Settings

NAMES = [spelling for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")
         for spelling in (name, name.upper())]
ANSWER = {"status": "ok", "version": "1.2.3", "token": "local", "csrf_token": "c", "profiles": [], "data": []}


@pytest.fixture(autouse=True)
def environment():
    """No proxy settings of the machine, and nothing a launch sets stays behind."""
    with mock.patch.dict(os.environ):
        for name in NAMES:
            os.environ.pop(name, None)
        yield


@contextmanager
def _server():
    """Answers everything as the daemon would; yields its port and the paths it was asked for."""
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            asked.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(ANSWER).encode())

        do_POST = do_GET

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield server.server_address[1], asked
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("ask, paths", [
    (lambda port: cli._running_version("127.0.0.1", port, timeout=30), ["/health"]),
    (lambda port: cli._request_models_refresh("127.0.0.1", port, timeout=30), ["/api/models/refresh"]),
    (lambda port: cli._fetch_placeholder_token("127.0.0.1", port, timeout=30), ["/api/placeholder-token"]),
    (lambda port: cli._fetch_session_token("127.0.0.1", port, "a", timeout=30), ["/api/session-token?profile_id=a"]),
    (lambda port: cli._fetch_distribute_token("127.0.0.1", port, timeout=30), ["/api/session-token?mode=distribute"]),
    (lambda port: cli._fetch_parity_labels("127.0.0.1", port, "local", timeout=30), ["/v1/models"]),
    (lambda port: cli._fetch_live_profiles("127.0.0.1", port, timeout=30), ["/api/profiles"]),
    (lambda port: cli._prime_via_daemon("a", port, timeout=30), ["/api/status", "/api/profiles/a/refresh"]),
], ids=lambda value: value[-1] if isinstance(value, list) else "")
def test_the_daemon_is_asked_directly(monkeypatch, ask, paths):
    # A default opener remembers the proxies it was made with.
    monkeypatch.setattr(urllib.request, "_opener", None)
    with _server() as (port, daemon_asked), _server() as (proxy_port, proxy_asked):
        os.environ["http_proxy"] = f"http://127.0.0.1:{proxy_port}"
        ask(port)
    assert (daemon_asked, proxy_asked) == (paths, [])


@pytest.mark.skipif(os.name != "posix" or not shutil.which("bash") or not shutil.which("curl"),
                    reason="needs bash and curl")
def test_the_installer_asks_the_daemon_directly():
    script = (Path(__file__).resolve().parents[1] / "install.sh").read_text(encoding="utf-8")
    checks = re.findall(r'curl [^"\n]*"\$\{URL\}health"', script)
    with _server() as (port, daemon_asked), _server() as (proxy_port, proxy_asked):
        for check in checks:
            subprocess.run(["bash", "-c", re.sub(r"--max-time \d+", "--max-time 30", check)],
                           env={"PATH": os.environ["PATH"], "URL": f"http://127.0.0.1:{port}/",
                                "http_proxy": f"http://127.0.0.1:{proxy_port}"})
    assert (daemon_asked, proxy_asked) == (["/health", "/health"], [])


@pytest.fixture
def launched(monkeypatch, tmp_path):
    """Runs a launch command and returns the proxy variables its program would start with."""
    seen = []

    def start(*args, **kwargs):
        # Asked one by one: on Windows both spellings are one variable.
        seen.append({name: os.environ[name] for name in NAMES if name in os.environ})
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    pool = Pool(profiles=[
        Profile(id="a", name="A", kind="codex", auth_mode="chatgpt_subscription", automatic=True, enabled=True),
        Profile(id="b", name="B", kind="grok", auth_mode="grok_subscription", automatic=True, enabled=True),
    ], settings=Settings(codex_cli_serving=True, grok_cli_serving=True))
    monkeypatch.setattr("claude_unlimited.config.APP_DIR", tmp_path)
    monkeypatch.setattr(cli, "load_pool", lambda: pool)
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(cli, "_ensure_daemon", lambda port: True)
    monkeypatch.setattr(cli, "_request_models_refresh", lambda *a: None)
    monkeypatch.setattr(cli, "_fetch_parity_labels", lambda *a, **k: {})
    monkeypatch.setattr(cli, "_fetch_placeholder_token", lambda *a: "local")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False, raising=False)
    monkeypatch.setattr(cli.os, "execvp", start)
    monkeypatch.setattr(cli, "_run_tool", start)
    # `desktop`: only the start of the app counts here.
    for name in ("_desktop_app_running", "_backup_desktop_config", "_configure_desktop_app"):
        monkeypatch.setattr(cli, name, lambda *a: None)
    monkeypatch.setattr(cli, "_desktop_app_installed", lambda: True)

    def launch(command="code"):
        if command == "desktop":
            monkeypatch.setattr(cli.sys, "platform", "darwin")
            monkeypatch.setattr(cli.subprocess, "run", start)
        seen.clear()
        assert cli.main([command]) == 0
        return seen[-1]
    return launch


@pytest.mark.parametrize("command, proxy", [
    ("code", "http_proxy"), ("codex", "http_proxy"), ("grok", "http_proxy"), ("desktop", "http_proxy"),
    ("code", "HTTP_PROXY"), ("code", "https_proxy"), ("code", "all_proxy"),
])
def test_a_launched_program_asks_the_daemon_directly(launched, command, proxy):
    os.environ[proxy] = "http://proxy.example:3128"
    env = launched(command)
    assert env.get("no_proxy") == env.get("NO_PROXY") == "127.0.0.1,localhost"
    assert env[proxy] == "http://proxy.example:3128"   # every other address still takes it


@pytest.mark.parametrize("name, mine, result", [
    ("no_proxy", "corp.example", "corp.example,127.0.0.1,localhost"),
    ("NO_PROXY", "corp.example", "corp.example,127.0.0.1,localhost"),
    ("NO_PROXY", "localhost, 127.0.0.1", "localhost, 127.0.0.1"),
    ("NO_PROXY", "*", "*"),   # with anything beside it, it no longer means every host
])
def test_the_users_own_no_proxy_stays(launched, name, mine, result):
    os.environ.update({"http_proxy": "http://proxy.example:3128", name: mine})
    env = launched()
    assert (env.get("no_proxy"), env.get("NO_PROXY")) == (result, result)


@pytest.mark.skipif(os.name == "nt", reason="names of variables have no case there")
def test_two_different_lists_are_not_mixed(launched):
    os.environ.update({"http_proxy": "http://proxy.example:3128", "no_proxy": "a.example", "NO_PROXY": "b.example"})
    env = launched()
    assert env["no_proxy"] == "a.example,127.0.0.1,localhost"
    assert env["NO_PROXY"] == "b.example,127.0.0.1,localhost"


def test_without_a_proxy_nothing_is_set(launched):
    assert not {"no_proxy", "NO_PROXY"} & set(launched())
