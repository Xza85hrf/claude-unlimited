"""An api Profile's max_silence_seconds: how long its server may send nothing
during a request (upstream.py has the limits without it)."""

import json
from pathlib import Path

import pytest

import claude_unlimited.gateway as gateway_module
import claude_unlimited.profiles as profile_repo
from claude_unlimited import config, connectors, daemon, export_import
from claude_unlimited.config import Pool, load_pool, save_pool
from claude_unlimited.gateway import Gateway
from claude_unlimited.proxy import build_upstream_request, retry_without_rejected_thinking
from test_declared_context_window import SERVER_URL, _claude, _drain, _server, store  # noqa: F401
from test_profile_concurrency_limits import _gateway, _turn
from test_thinking_signature_repair import REJECTION, _history


def _slow(**overrides):
    return _server(**{"context_window": None, "max_output_tokens": None, "max_silence_seconds": 1800, **overrides})


def test_every_request_to_the_server_carries_the_limit(store, monkeypatch):  # noqa: F811
    monkeypatch.setattr(gateway_module, "NETWORK_RETRY_DELAY_SECONDS", 0)
    save_pool(Pool(profiles=[_slow(), _claude()]))
    seen = []

    def transport(req):
        seen.append(req.max_silence)
        raise ConnectionResetError

    Gateway(transport=transport).handle("POST", "/v1/messages", {}, _turn())
    assert seen == [1800, 1800, None, None]   # each account twice; the Claude one keeps the usual limits


def test_the_request_without_refused_thinking_keeps_the_limit():
    req = build_upstream_request(_slow(base_url=None), "k", "POST", "/v1/messages", {}, json.dumps(_history()).encode())
    repaired = retry_without_rejected_thinking(req, 400, json.dumps(REJECTION).encode())
    assert repaired.max_silence == 1800 and repaired.body != req.body


def test_the_connectors_list_it_for_api_profiles_only():
    assert [kind for kind, spec in connectors.CONNECTORS.items() if "max_silence_seconds" in spec.profile_fields] == ["api"]


def test_it_is_saved_checked_and_cleared(store):  # noqa: F811
    p = profile_repo.create_profile(name="Server", kind="api", credential="test-key-1234", base_url=SERVER_URL,
                                    max_silence_seconds=3600)
    assert load_pool().get(p.id).max_silence_seconds == 3600
    assert daemon._profile_to_public_dict(p)["max_silence_seconds"] == 3600
    for bad in (0, 3601, 1.5, True, "900"):
        with pytest.raises(profile_repo.ValidationError, match="max_silence_seconds"):
            profile_repo.update_profile(p.id, max_silence_seconds=bad)
    assert profile_repo.update_profile(p.id, max_silence_seconds=None).max_silence_seconds is None
    with pytest.raises(profile_repo.ValidationError, match="API profiles only"):
        profile_repo.create_profile(name="Sub", kind="oauth", credential="test-key-1234", account_uuid="u1",
                                    max_silence_seconds=900)
    with pytest.raises(profile_repo.ValidationError, match="at most 3600"):
        profile_repo.create_profile(name="Server 2", kind="api", credential="test-key-1234", max_silence_seconds=3601)


@pytest.mark.parametrize("fields", [{"max_silence_seconds": 3601}, {"max_silence_seconds": "900"},
                                    {"kind": "oauth", "base_url": None}])
def test_a_value_no_save_would_take_loads_as_unset(store, fields):  # noqa: F811
    save_pool(Pool(profiles=[_slow()]))
    data = json.loads(config.CONFIG_FILE.read_text())
    data["profiles"][0].update(fields)
    config.CONFIG_FILE.write_text(json.dumps(data))
    assert profile_repo.update_profile("s", name="Renamed").max_silence_seconds is None


@pytest.mark.parametrize("there_already", [False, True])
def test_export_and_import_carry_it(store, there_already):  # noqa: F811
    save_pool(Pool(profiles=[_slow(account_uuid="u1")]))
    bundle = export_import.build_export_bundle(include_profiles=True, include_settings=False,
                                               include_activity=False, passphrase="a passphrase for tests")
    parsed = export_import.import_bundle(bundle, passphrase="a passphrase for tests")
    old = [_slow(name="Old", account_uuid="u1", max_silence_seconds=None)]
    save_pool(Pool(profiles=old if there_already else []))
    export_import.apply_import(parsed, import_profiles=True, import_settings=False, conflict_strategy="use_imported")
    assert [(p.name, p.max_silence_seconds) for p in load_pool().profiles] == [("Server", 1800)]


def test_the_edit_dialog_has_the_field_and_every_language_its_words():
    package = Path(daemon.__file__).parent
    assert 'id="pd_max_silence_input"' in (package / "static" / "index.html").read_text(encoding="utf-8")
    for path in (package / "locales").glob("*.json"):
        words = json.loads(path.read_text(encoding="utf-8"))
        assert words["modal.detail.max_silence_label"] and "3600" in words["modal.detail.max_silence_help"], path.name


def test_a_server_silent_within_its_limit_keeps_its_slot_and_the_pool_busy(store, monkeypatch):  # noqa: F811
    """A slot taken for leaked lets one request too many through, and an idle
    pool lets a downloaded update restart the daemon."""
    save_pool(Pool(profiles=[_slow(max_concurrency=1)]))
    gw = _gateway([], wait=0.0)
    now = [1000.0]
    monkeypatch.setattr(gateway_module.time, "monotonic", lambda: now[0])
    held = gw.handle("POST", "/v1/messages", {}, _turn())

    now[0] += 1800
    assert gw.serving_now_ids() == {"s"} and gw.seconds_since_last_activity() == 0.0
    assert gw.handle("POST", "/v1/messages", {}, _turn()).error == "profile_busy"

    now[0] += 661   # past what a request of any other account gets
    assert gw.serving_now_ids() == set()
    assert _drain(gw.handle("POST", "/v1/messages", {}, _turn())).status == 200
    assert held.status == 200
