import re

import pytest

import claude_unlimited.i18n as i18n


def test_list_locales_includes_en_and_es():
    codes = i18n.list_locales()
    assert "en" in codes
    assert "es" in codes


def test_load_locale_en_has_no_missing_keys_relative_to_itself():
    strings = i18n.load_locale("en")
    assert strings["nav.overview"] == "Overview"


def test_every_locale_file_covers_every_en_key():
    en_keys = set(i18n._read_locale_file("en").keys()) - {"_meta"}
    for code in i18n.list_locales():
        if code == "en":
            continue
        merged = i18n.load_locale(code)
        missing = en_keys - set(merged.keys())
        assert not missing, f"{code} is missing keys (should have fallen back): {missing}"


def test_load_locale_falls_back_to_english_for_missing_key(monkeypatch):
    monkeypatch.setattr(i18n, "_read_locale_file", lambda code: (
        {"_meta": {"language_name": "Test"}} if code == "xx" else
        {"_meta": {"language_name": "English"}, "nav.overview": "Overview"}
    ))
    monkeypatch.setattr(i18n, "list_locales", lambda: ["en", "xx"])
    merged = i18n.load_locale("xx")
    assert merged["nav.overview"] == "Overview"


def test_load_locale_unknown_code_raises():
    with pytest.raises(i18n.UnknownLocaleError):
        i18n.load_locale("zz")


def test_load_locale_rejects_path_traversal():
    with pytest.raises(i18n.UnknownLocaleError):
        i18n.load_locale("../../../etc/passwd")


def test_the_first_statistics_period_is_named_after_the_hours_it_counts():
    """It is the last 24 hours, not the day since midnight (usage_history)."""
    for code in i18n.list_locales():
        assert "24" in i18n.load_locale(code)["stats.range_1d"], code


def test_locale_display_names_has_entry_per_locale():
    names = i18n.locale_display_names()
    assert names["en"] == "English"
    assert names["es"] == "Español"


# Texts that say which system they are about.
NAMES_ITS_SYSTEM = {"help.cmd.hud", "help.cmd.install", "help.cmd.purge", "help.widget.body", "help.widget.sub",
                    "settings.only_my_user.on", "toast.kill_service_sub", "widget.unsupported"}


@pytest.mark.parametrize("code", i18n.list_locales())
def test_a_text_shown_on_every_system_does_not_name_macos(code):
    """Every system shows the same texts, so "launchd", "macOS Keychain" and
    "this Mac" were on the page on Linux and Windows too."""
    found = {key for key, text in i18n.load_locale(code).items()
             if re.search(r"\bMac\b|macOS|launchd|Keychain\b(?!-)", str(text))}
    assert found - NAMES_ITS_SYSTEM == set()
