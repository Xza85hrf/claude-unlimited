"""Dark or light. The real static/theme.js and static/app.js are run in node
against a stub DOM (tests/js/dashboard_theme.js) and these tests read the theme
that is on after each step."""
import json
import re
import shutil
import subprocess
import threading
import urllib.request
from pathlib import Path

import pytest

import claude_unlimited.daemon as daemon

ROOT = Path(__file__).resolve().parent.parent


def _on(theme, stored):
    # the <html> element, the app, the button that is marked, what the browser keeps
    return [theme, theme, theme, stored]


@pytest.fixture(scope="module")
def theme():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    run = subprocess.run([node, str(ROOT / "tests" / "js" / "dashboard_theme.js")],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@pytest.mark.parametrize("system", ["light", "dark"])
@pytest.mark.parametrize("picked", [None, "light", "dark"])
def test_the_page_opens_in_the_picked_theme_or_in_that_of_the_system(theme, system, picked):
    before_the_page, *opened = theme["opened"][f"{system} system, {picked or 'null'} picked"]
    assert before_the_page == (picked or system), "the page would be painted in the other theme first"
    assert opened == _on(picked or system, picked), "opening the page must not count as a pick"


def test_a_change_of_the_system_is_followed_while_the_page_is_open(theme):
    assert theme["system_changes"] == [_on("dark", None), _on("light", None)]


def test_a_picked_theme_stays_when_the_system_changes(theme):
    dark, light = _on("dark", "dark"), _on("light", "light")
    assert theme["picked"] == [dark, dark, dark, light, light]


def test_the_statistics_chart_is_drawn_again_in_the_new_colours(theme):
    chart = theme["chart"]
    # With the same numbers the poll would leave the canvas alone: after a change it must not.
    assert chart["flags_after_change"] == [None, 0]
    # The legend and tooltip of the chart before go before the new ones are added.
    assert chart["children_after_remount"] == 2
    assert chart["stroke"] == ["#09669B", "#09669B"], "the chart after the change is in the light colours"
    assert "#09669B" in chart["legend"], "the legend left is the new one"


def test_the_theme_is_set_before_the_first_paint_and_every_file_of_the_page_is_served():
    server = daemon.make_server(host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as response:
            page = response.read().decode("utf-8")
        head = page.split("</head>", 1)[0]
        # A plain script in <head>: with defer or async the page could be painted first.
        assert '<script src="/theme.js"></script>' in head
        files = re.findall(r'<(?:script|link)\b[^>]*\b(?:src|href)="(/[^"]*)"', page)
        assert {"/theme.js", "/app.js"} <= set(files)
        for file in files:
            with urllib.request.urlopen(base + file, timeout=5) as response:
                served = response.read().decode("utf-8")
            name = file.rsplit("/", 1)[1]
            if name in ("theme.js", "app.js"):
                assert served == (daemon._STATIC_DIR / name).read_text(encoding="utf-8")
    finally:
        server.shutdown()
        server.server_close()
