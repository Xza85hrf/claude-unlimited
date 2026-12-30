"""The cards of Statistics that stand beside each other start on one line,
and the legend of the cost chart stays inside its card.

These read the stylesheet; nothing here opens a page.
"""

import re
from pathlib import Path

import pytest

import claude_unlimited

HTML = (Path(claude_unlimited.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
CSS = re.sub(r"/\*.*?\*/", "", HTML[HTML.index("<style>"):HTML.index("</style>")], flags=re.S)


def _rules(selector):
    """The declarations of every rule that names `selector`, with their place in the file."""
    return [(m.start(), m.group(2)) for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", CSS)
            if selector in [s.strip() for s in m.group(1).split(",")]]


@pytest.mark.parametrize("row", [".stats-hero", ".stats-cols"])
def test_cards_in_a_row_are_spaced_by_the_grid_alone(row):
    stacked = _rules(".panel + .panel")
    assert len(stacked) == 1 and "margin-top" in stacked[0][1]
    # Both selectors weigh the same, so the later one in the file wins.
    assert any(re.search(r"margin-top:\s*0", body) and place > stacked[0][0]
               for place, body in _rules(f"{row} > .panel"))


def test_the_chart_box_grows_with_its_legend():
    body = " ".join(body for _, body in _rules(".stats-line"))
    assert re.search(r"min-height:\s*\d+px", body)
    assert not re.search(r"(?<![-\w])(max-)?height:", body)
