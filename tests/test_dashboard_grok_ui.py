"""The Grok half of the dashboard. There is no JS test runner, so the real
static/app.js is run in node against a stub DOM (tests/js/dashboard_render.js)
and these tests read what it rendered, saved and toggled."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "claude_unlimited"


@pytest.fixture(scope="module")
def rendered():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    run = subprocess.run([node, str(ROOT / "tests" / "js" / "dashboard_render.js")],
                         capture_output=True, text=True, encoding="utf-8", timeout=60,
                         env={**os.environ, "TZ": "Etc/GMT+5"})
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_cost_chart_labels_keep_bucket_dates_in_a_negative_utc_offset(rendered):
    assert rendered["stats_labels"] == rendered["expected_stats_labels"]


def test_the_cost_chart_names_its_peak_over_all_lines(rendered):
    assert "Cost over time peak $5.25 " in rendered["stats_two_lines"]   # the 27th; no single line is that high
    assert "Cost over time By model" in rendered["stats_unpriced"]       # nothing to name


def test_a_grok_card_names_its_tier_and_weekly_window_like_a_codex_one(rendered):
    assert "SuperGrok Lite" in rendered["grok_card"]
    assert "7d weekly" in rendered["grok_card"] and "exhausted" in rendered["grok_card"]
    assert "Plus" in rendered["codex_card"] and "7d weekly" in rendered["codex_card"]


def test_the_table_shows_a_gemini_key_its_token_limit_like_an_api_key(rendered):
    cells = rendered["threshold_cells"]
    assert cells["grok"] == "98%"
    assert cells["gemini"] == cells["api"] and "%" not in cells["gemini"]
    assert cells["gemini_unset"] and "%" not in cells["gemini_unset"]


PROFILES, ACTIVITY = "Could not load profiles: ", "Could not load activity: "


@pytest.mark.parametrize("name, prefix", [("profiles", PROFILES), ("profilesTableBody", PROFILES), ("projectUsageList", ""),
                                          ("activityPreview", ACTIVITY), ("activityList", ACTIVITY)])
def test_a_list_keeps_its_rows_when_a_refresh_fails(rendered, name, prefix):
    seen = rendered["lists"][name]
    assert seen["never_read"] == {"rows": prefix + "offline", "above": None}
    assert "Codex A" in seen["read"]["rows"] and seen["read"]["above"] is None
    assert seen["left"] == seen["read"]   # the page was left while it waited: no failure
    assert seen["failed"] == {"rows": seen["read"]["rows"], "above": prefix + "offline"}
    assert seen["unreadable"]["above"] == prefix + "The daemon's answer could not be read (HTTP 502)."
    assert seen["read_again"] == seen["read"]


def test_rows_of_another_filter_are_not_kept_when_it_cannot_be_read(rendered):
    assert len(rendered["other_rows"]) == 3
    for seen in rendered["other_rows"].values():
        assert seen == {"rows": PROFILES + "offline", "above": None}
    seen, error = rendered["activity"], ACTIVITY + "offline"
    assert seen["failed"] == {**seen["older"], "above": error} and seen["older"]["older_button"] == "block"
    assert seen["other_filter"] == seen["filter_taken_back"] == {"rows": error, "above": None, "older_button": "none"}


def test_an_unreadable_answer_is_told_in_every_language():
    texts = [json.loads(p.read_text(encoding="utf-8"))["error.unreadable_answer"] for p in (PKG / "locales").glob("*.json")]
    assert len(set(texts)) == len(texts) and all("{status}" in text for text in texts)


def test_a_grok_card_with_no_tier_yet_says_grok(rendered):
    assert rendered["grok_badge_no_plan"] == "Grok"


def test_the_grok_detail_modal_shows_overrides_and_saves_them_in_the_shared_fields(rendered):
    d = rendered["grok_detail"]
    assert (d["grok_fields"], d["codex_fields"]) == ("", "none")
    assert (d["model"], d["effort"]) == ("grok-x", "high")
    assert d["status"] == "exhausted" and "7d weekly" in d["bars"]
    saved = rendered["grok_detail_save"]
    assert saved["codex_model"] == "grok-y" and saved["codex_reasoning_effort"] is None
    assert rendered["codex_detail"]["grok_fields"] == "none"  # codex profiles never see them


def test_a_codex_detail_modal_shows_its_request_limits_and_saves_them(rendered):
    d, saved = rendered["codex_detail"], rendered["codex_detail_save"]
    assert (d["concurrency_fields"], d["slots"]) == ("", ["3", "1"])
    assert (saved["max_concurrency"], saved["background_max_concurrency"]) == (4, None)
    assert rendered["grok_detail"]["concurrency_fields"] == "none"
    assert "max_concurrency" not in rendered["grok_detail_save"]   # a save of it would be refused


def test_the_add_profile_dialog_has_an_ollama_card_and_the_languages_name_it():
    page = (PKG / "static" / "index.html").read_text(encoding="utf-8")
    card = re.search(r'<div class="type-card" data-type-card="ollama">.*?data-i18n="modal.add_profile.kind_ollama">([^<]*)<'
                     r'.*?data-i18n="modal.add_profile.type_ollama_desc">([^<]*)<', page, re.S)
    assert card and card.group(1) == "Ollama" and "Force model" in card.group(2)
    for code in ("en", "de", "es", "ro"):
        strings = json.loads((PKG / "locales" / f"{code}.json").read_text(encoding="utf-8"))
        assert strings["modal.add_profile.kind_ollama"] == "Ollama" and strings["modal.add_profile.type_ollama_desc"]


def test_ollama_fills_in_the_api_form_and_is_saved_as_an_api_profile(rendered):
    ollama = rendered["ollama"]
    assert ollama["picked"] == ["http://localhost:11434", "no-key-needed"] and ollama["form"] == ["", ""]
    sent = ollama["sent"]
    assert (sent["kind"], sent["base_url"], sent["credential"]) == ("api", "http://localhost:11434", "no-key-needed")
    assert len(sent["credential"]) >= 8   # a shorter one is refused as incomplete


def test_what_ollama_filled_in_goes_with_the_choice_and_what_was_edited_stays(rendered):
    ollama = rendered["ollama"]
    assert ollama["picked_again"] == ["http://192.168.1.20:11434", "no-key-needed"]
    assert ollama["edited_then_api"] == ["http://192.168.1.20:11434", ""]
    assert ollama["then_api"] == ["", ""]


def test_an_api_detail_modal_shows_the_silence_limit_and_saves_or_clears_it(rendered):
    assert rendered["api_silence"] == ["900", 1800, None]
    assert "max_silence_seconds" not in rendered["codex_detail_save"]   # a save of it would be refused


def test_the_left_out_switch_is_shown_and_saved_for_api_profiles_only(rendered):
    switch = rendered["note_left_out"]   # [display, is it off]
    assert switch["codex"] == ["none", True] and switch["api"] == ["", False]
    assert switch["saved"] == [True, False]
    assert switch["added"] == [["", True], ["none", None], ["", False]]   # api on, gemini, api off


def test_the_left_out_switch_clicks_and_a_new_profile_starts_it_off(rendered):
    switch = rendered["note_left_out"]
    assert switch["clicked"] == {"f": [True, True], "pd": [True, True]}   # on, then off again
    assert switch["reset"] is True


DISABLED = [["success", "Profile disabled", "Grok A"]]
CHANGES = {   # what each control sends, and the message after a save
    "card_switch": ({"enabled": False}, []), "table_switch": ({"enabled": False}, DISABLED),
    "menu_switch": ({"enabled": False}, DISABLED), "switch_threshold": ({"switch_threshold": 50}, []),
    "token_limit": ({"token_threshold": 2000}, []), "no_token_limit": ({"token_threshold": None}, []),
}


def test_a_refused_change_to_a_profile_says_why_and_leaves_the_page_as_it_is(rendered):
    assert {name: seen["refused"] for name, seen in rendered["changes"].items()} == {
        name: {"toasts": [["error", "Couldn't save profile", "offline"]], "sent": [change], "read_again": False}
        for name, (change, _) in CHANGES.items()}


def test_a_saved_change_to_a_profile_is_drawn(rendered):
    assert {name: seen["saved"] for name, seen in rendered["changes"].items()} == {
        name: {"toasts": toasts, "sent": [change], "read_again": True} for name, (change, toasts) in CHANGES.items()}


def test_the_model_table_merges_the_grok_list_by_claude_model_and_keeps_rows_only_in_one(rendered):
    # codex list: opus, sonnet; grok list: opus, haiku -> opus shares a row, sonnet has no Grok pair, haiku is Grok-only
    assert rendered["map_rows"] == ["gmodel_0=grok-x", "geffort_0=high", "gmodel_1=", "geffort_1=",
                                    "gmodel_2=grok-y", "geffort_2=low"]
    assert rendered["map_headers"] == {"model": "", "effort": ""}
    assert rendered["map_codex_only_row"] == ["claude-opus-5-5", "claude-sonnet-5-5"]   # Grok-only rows stay out of the Codex list
    assert rendered["map_collected"] == [{"claude_model": "claude-opus-5-5", "model": "grok-x", "effort": "high"},
                                         {"claude_model": "claude-haiku-5-5", "model": "grok-y", "effort": "low"}]


def test_the_profile_sort_list_follows_the_language(rendered):
    assert rendered["profile_sort"] == {
        "es": {"list": ["Prioridad", "Nombre", "Uso"], "closed": "Uso"},
        "en": {"list": ["Priority", "Name", "Usage"], "closed": "Usage"}}


def test_statistics_follows_the_language(rendered):
    assert rendered["stats_same_language"] == ""   # the same figures are not drawn again, the chart keeps its pointer
    assert rendered["stats_other_language"].startswith("Gasto total $1.00")


def test_the_activity_filters_follow_the_language(rendered):
    # Only setLanguage draws them the second time.
    assert rendered["activity_filters"] == {"en": "All Rotation Session Config Error",
                                            "es": "Todo Rotación Sesión Configuración Error"}


def test_adding_a_row_seeds_its_grok_pair_and_save_and_reset_write_both_settings(rendered):
    assert rendered["map_after_add"][-1] == {"claude_model": "claude-fable-5-5", "model": "grok-y", "effort": "medium"}
    [saved] = rendered["map_save"]
    assert [r["claude_model"] for r in saved["model_parity"]] == ["claude-opus-5-5", "claude-sonnet-5-5"]
    assert [r["claude_model"] for r in saved["grok_model_parity"]] == ["claude-opus-5-5"]   # blank Grok cell = not in the Grok list
    assert rendered["map_reset"] == [{"model_parity": [], "grok_model_parity": []}]


def test_without_a_grok_profile_the_columns_are_gone_and_the_grok_setting_is_left_alone(rendered):
    assert rendered["map_rows_without_grok"] == [] and rendered["map_headers_without_grok"] == "none"
    assert rendered["map_save_without_grok"] == [["model_parity"]]


def test_the_grok_cli_toggle_patches_the_setting_and_the_sections_need_a_grok_profile(rendered):
    assert rendered["cli_toggle"] == [{"grok_cli_serving": True}] and rendered["cli_toggle_off_class"] is False
    assert rendered["visible_with_grok"] == {"cli": ""}
    assert rendered["visible_without_grok"] == {"cli": "none"}


def test_a_confirmed_action_that_fails_says_so(rendered):
    assert set(rendered["refused"]) == {
        "removeProfileFromDetail", "resetAllProfiles", "regeneratePlaceholderToken", "killProcess"}
    for toasts in rendered["refused"].values():
        assert toasts == [["error", "Couldn't complete that action", "offline"]]


def test_the_project_card_is_drawn_from_the_usage_summary(rendered):
    assert rendered["project_card"] == "a-app 99.1%"


@pytest.mark.parametrize("page", ["stats", "summary"])
def test_usage_figures_belong_to_the_chosen_period(rendered, page):
    seen = rendered["periods"][page]
    assert "Usage could not be loaded." in seen["first_failed"]["text"]
    assert "$55.00" in seen["waiting"]["text"] and seen["waiting"]["busy"] == "true"   # still last week's: dimmed
    assert "$7.00" in seen["late"]["text"] and "999" not in seen["late"]["text"]
    assert seen["late"]["busy"] == "false" and seen["late_failure"] == seen["late"]
    assert "$7.00" in seen["refresh_failed"]["text"]   # one failed refresh takes nothing away
    assert seen["store_unreadable"]["text"] == "The usage store cannot be read."   # that one lasts, so it is said
    assert "Usage could not be loaded." in seen["switch_failed"]["text"]
    assert "$7.00" not in seen["switch_failed"]["text"] and seen["switch_failed"]["busy"] == "false"


def test_the_line_under_a_cost_fits_every_period(rendered):
    assert "$7.00 estimated in this period" in rendered["periods"]["summary"]["late"]["text"]


def test_a_chart_drawn_again_has_one_legend(rendered):
    assert rendered["chart_drawn_twice"] == ["stats-tip", "stats-legend"]


def test_every_grok_string_the_page_asks_for_exists_in_english():
    en = json.loads((PKG / "locales" / "en.json").read_text(encoding="utf-8"))
    page = (PKG / "static" / "app.js").read_text(encoding="utf-8") + (PKG / "static" / "index.html").read_text(encoding="utf-8")
    asked = set(re.findall(r"""['"]((?:settings\.grok|modal\.detail\.grok)[a-z0-9_.]*)['"]""", page))
    assert asked and [k for k in asked if k not in en] == []
    assert [k for k in en if k.startswith(("settings.grok", "modal.detail.grok")) and k not in asked] == []


def test_statistics_displays_missing_prices_and_keeps_known_zero(rendered):
    assert "Total spend — " in rendered["stats_unpriced"]
    assert "$0.00" not in rendered["stats_unpriced"]
    mixed = rendered["stats_mixed"]
    assert "mixed $1.00 · 100% · Unpriced requests: 2" in mixed
    assert "zero $0.00 · 0%" in mixed
    assert mixed.count("unpriced — · Unpriced requests: 2") == 4


def test_disabling_autostart_warns_and_requires_confirmation(rendered):
    autostart = rendered["autostart"]
    assert autostart["opened"]
    assert "Open sessions lose their connection" in autostart["warning"]
    assert autostart["before_confirm"] == autostart["without_word"] == autostart["after_cancel"] == []
    assert autostart["enabled_after_cancel"]
    assert [call["url"] for call in autostart["after_confirm"]] == ["/api/service/uninstall"]
    assert [call["url"] for call in autostart["after_enable"]] == [
        "/api/service/uninstall", "/api/service/install",
    ]


def test_a_daemon_that_stops_before_it_answers_is_not_reported_as_a_failure(rendered):
    assert rendered["autostart"]["no_answer"] == []
    assert rendered["autostart"]["no_answer_but_running"] == ["Couldn't change auto-start"]
    assert rendered["autostart"]["refused"] == ["Couldn't change auto-start"]
