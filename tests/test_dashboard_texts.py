"""Texts that static/app.js puts together itself, in each language: the times in
Activity, the status line of the daemon and the 1M line in Settings, the line under the banner,
Import current login and the import preview. tests/js/dashboard_render.js runs
the real file in node."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def texts():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    run = subprocess.run([node, str(Path(__file__).parent / "js" / "dashboard_render.js")],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)["texts"]


def test_english_reads_as_before(texts):
    said = dict(texts["en"])
    # The short English form, not the long one ("5 min. ago").
    assert said.pop("times") == ["5m ago", "3h ago", "2d ago", "2w ago", "1mo ago", "1y ago"]
    said["preview"] = said["preview"].replace("&#39;", "'")
    del said["daemon_kept"], said["context1m_kept"]   # no language was chosen before
    assert said == {
        "daemon": "up 3h 0m \u00b7 listening on cu.test:4317 \u00b7 installed (auto-start on login)",
        "daemon_stopped": "up 3h 0m \u00b7 listening on cu.test:4317 \u00b7 installed but not running",
        "context1m": "Right now: 200K, as you asked.",
        "banner": "cu.test:4317 isn't responding \u2014 showing the last known state",
        "looking": "Looking for a Claude Code login on this machine\u2026",
        "imported": "Imported a@example.com \u00b7 Org $&.",
        "no_file": "Choose a bundle file first.",
        "unreadable": "Could not read the file.",
        "preview": "<div><strong>2</strong> profile(s): A &amp; B, {n} $&amp;</div><div>Includes settings.</div>"
                   "<div>2 activity event(s) (not importable \u2014 a machine's own history is its own).</div>",
        "preview_empty": "<div>No profiles in this bundle.</div><div>No settings in this bundle.</div>",
    }


@pytest.mark.parametrize("code, ago", [("de", "vor "), ("es", "hace "), ("ro", "acum ")])
def test_no_english_is_left_in_another_language(texts, code, ago):
    said, english = texts[code], texts["en"]
    assert all(text.startswith(ago) for text in said["times"]), said["times"]
    assert [name for name in said if said[name] == english[name]] == []
    for name in ("daemon", "daemon_stopped"):
        parts = said[name].split(" \u00b7 ")
        assert len(parts) == 3 and "3h 0m" in parts[0] and "cu.test:4317" in parts[1]
        assert not set(parts) & set(english[name].split(" \u00b7 "))
    # These two change with the language, without another read.
    assert said["daemon_kept"] == said["daemon_stopped"] and said["context1m_kept"] == said["context1m"]
    assert "cu.test:4317" in said["banner"] and "a@example.com \u00b7 Org $&" in said["imported"]
    assert "<strong>2</strong>" in said["preview"] and "A &amp; B, {n} $&amp;" in said["preview"]
    lines = [re.findall("<div>(.*?)</div>", said[name]) for name in ("preview", "preview_empty")]
    assert [len(found) for found in lines] == [3, 2]
    for found, name in zip(lines, ("preview", "preview_empty")):
        assert not set(found) & set(re.findall("<div>(.*?)</div>", english[name]))
