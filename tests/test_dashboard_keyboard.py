"""The dashboard from the keyboard. The real static/app.js is run in node
against a stub DOM (tests/js/dashboard_keyboard.js) and these tests read which
controls took the focus and what the keys did."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "claude_unlimited" / "static"

# Clickable, but a real <a> or <button>, or a row whose checkbox takes the focus.
NATIVE = {".floating-repo", ".floating-support", ".parity-del", ".eye-btn", ".tag-dot", ".check-row"}


@pytest.fixture(scope="module")
def keyboard():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    run = subprocess.run([node, str(ROOT / "tests" / "js" / "dashboard_keyboard.js")],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_every_clickable_class_is_reachable_from_the_keyboard(keyboard):
    """A control styled `cursor: pointer` that is missing from
    INTERACTIVE_SELECTOR works with a mouse only."""
    css = re.search(r"<style>(.*?)</style>", (STATIC / "index.html").read_text(encoding="utf-8"), re.S).group(1)
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    clickable = {rule.split()[-1] for rule, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
                 if re.search(r"cursor:\s*pointer", body)}
    assert len(clickable) > 20, "the stylesheet was not read"
    assert sorted(clickable - NATIVE - set(keyboard["interactive"])) == []


def test_a_control_takes_the_focus_and_answers_to_enter_and_space(keyboard):
    pressed = {"role": "button", "tabindex": "0", "checked": None, "clicks": 2, "left_to_browser": [False, False]}
    controls = keyboard["controls"]
    assert controls["chip"] == controls["select"] == controls["type"] == pressed
    assert controls["ticked"] == {**pressed, "role": "checkbox", "checked": "true"}
    assert controls["unticked"] == {**pressed, "role": "checkbox", "checked": "false"}
    assert controls["native"] == {"role": None, "tabindex": None, "checked": None, "clicks": 0,
                                  "left_to_browser": [True, True]}


def test_a_screen_reader_is_told_which_button_of_a_row_is_chosen(keyboard):
    """Every control the stylesheet draws differently as `.on` or `.sel`."""
    css = (STATIC / "index.html").read_text(encoding="utf-8")
    marked = {name for name in keyboard["interactive"] if re.search(re.escape(name) + r"\.(on|sel)\b", css)}
    marked -= {".checkbox", ".select-pop-item"}   # these say aria-checked and aria-selected
    assert {".seg-btn", ".seg2-item", ".filter-chip", ".type-card"} < marked
    assert {name: said for name, said in keyboard["pressed"].items() if said != [None] * 3} == {
        name: ["true", "true", "false"] for name in marked}


def test_a_switch_is_named_by_the_title_beside_it(keyboard):
    assert keyboard["switches"] == {
        "field-row": "field-title", "toggle-row": "toggle-row-title", "notif-row": "field-title",
        "row": None,   # a profile's row has no such title, and a made-up name would be worse than none
    }


def test_a_redrawn_row_keeps_its_switch_in_the_tab_order(keyboard):
    assert keyboard["redrawn"] == ["switch", "0", "false"]


def test_a_popup_is_used_with_the_arrow_keys_and_gives_the_focus_back(keyboard):
    popup = keyboard["popup"]
    assert popup["opened"] == 1   # the selected item
    # key, where the focus is, times closed, default prevented, kept from the dialog underneath
    assert popup["steps"] == [
        ["ArrowDown", 2, 0, True, False], ["ArrowDown", 0, 0, True, False], ["ArrowUp", 2, 0, True, False],
        ["Home", 0, 0, True, False], ["End", 2, 0, True, False], ["a", 2, 0, False, False],
        ["Escape", "anchor", 1, False, True],
        ["Tab", "anchor", 2, False, True],   # not prevented: the browser moves on from the control
    ]


def test_a_screen_reader_is_told_the_language_and_which_profile_a_control_belongs_to(keyboard):
    assert '<html lang="en">' in (STATIC / "index.html").read_text(encoding="utf-8")
    assert keyboard["language"] == "es"
    name = "A &amp; &quot;B&quot; $&amp;"
    assert keyboard["names"] == [[f"on: {name}", f"menu: {name}"]] * 2


def test_the_menu_of_a_row_changes_the_order(keyboard):
    """The order is a, c, b; c and b share a priority. The focus follows the row."""
    assert keyboard["moves"] == {
        "first_up": ["no move"], "last_down": ["no move"],
        "first_down": ["/api/profiles/c = 1", "/api/profiles/a = 2", "/api/profiles/b = 3",
                       "success = now 2", "focus kept"],
        "last_up": ["/api/profiles/c = 3", "success = now 2", "focus kept"],
    }
