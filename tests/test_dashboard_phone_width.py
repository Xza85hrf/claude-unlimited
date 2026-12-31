"""No page may be wider than a phone. A line or a row of buttons that cannot
wrap widens the whole page, and what a panel clips cannot be reached at all."""
import re
from pathlib import Path

import pytest

PAGE = (Path(__file__).resolve().parent.parent / "claude_unlimited" / "static" / "index.html").read_text(encoding="utf-8")
STYLE = re.sub(r"/\*.*?\*/", "", PAGE.split("<style>")[1].split("</style>")[0], flags=re.S)
BEFORE, PHONE = STYLE.rsplit("@media (max-width: 640px) {", 1)


def _has(css, selector, declaration):
    return any(selector in (s.strip() for s in selectors.split(",")) and declaration in body
               for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css))


def test_a_long_line_does_not_widen_the_page():
    assert _has(BEFORE, ".main", "min-width: 0")
    assert _has(BEFORE, ".row-name-text", "overflow-wrap: anywhere")   # nor lie over the next column
    assert _has(BEFORE, ".col-activity .usage-grid", "minmax(0, 1fr)")
    assert 'class="col-activity" style="flex:1 1 320px;min-width:min(280px, 100%);"' in PAGE


def test_the_profile_table_scrolls_inside_its_card():
    # Its last column holds the switch and the menu of the account.
    assert _has(BEFORE, ".table", "overflow-x: auto")
    # Not the whole body: a message like "No profiles yet." has to stay in sight.
    assert not _has(BEFORE, ".table > *", "min-width")


@pytest.mark.parametrize("selector", [".table-head", ".table .row"])
def test_the_profile_table_scrolls_where_its_columns_do_not_fit(selector):
    # The "Forced in subagents" badge needs 600 px; a window of 1024 has room for the usual columns.
    wide, narrow = BEFORE.split("@media (max-width: 1023px) {", 1)
    assert _has(narrow, selector, "min-width: 600px")
    assert not _has(wide, selector, "min-width")
    # A badge breaks between its words, never inside one.
    assert ".table .used-now-pill, .table .subagent-tag { white-space: normal; overflow-wrap: normal; }" in narrow


def test_two_choices_side_by_side_in_a_dialog_wrap():
    # The Spanish ones need a window of 680 px, more than a phone has.
    assert "@media (max-width: 761px) { .modal .seg-row { flex-wrap: wrap; } }" in BEFORE


@pytest.mark.parametrize("selector, declaration", [
    (".main", "padding-left: 16px; padding-right: 16px"),   # leaves the date fields of Activity enough room
    (".stat-strip", "grid-template-columns: 1fr"),
    (".topbar", "flex-wrap: wrap"),
    (".filter-chips", "flex-wrap: wrap"),
    (".topbar .seg-row", "flex-wrap: wrap"),
    (".cmd-row .code-row", "flex-wrap: wrap"),
    (".chart-head", "flex-wrap: wrap"),
    (".modal .seg-row .seg-btn", "flex-basis: auto; white-space: normal"),
    (".modal .field-label", "overflow-wrap: anywhere"),   # a long word of a translation
    ("#importPane .check-row", "flex-wrap: wrap"),   # its button lay over the text
    ("#importPane .btn", "flex-basis: 100%"),
    (".topbar-actions", "flex-shrink: 1"),
    (".cmd-row .code-row code", "flex-shrink: 1"),
    (".cmd-row .code-row code", "white-space: normal; overflow-wrap: anywhere"),
    (".activity-text", "white-space: normal; overflow-wrap: anywhere"),
    (".model-name", "flex-basis: 45%"),
    ('[data-view-panel="help"] .model-map-table', "overflow-x: auto"),
])
def test_a_wide_row_fits_a_phone(selector, declaration):
    assert _has(PHONE, selector, declaration)


def test_the_phone_rules_come_last():
    # They weigh as much as the rules they replace, so only the order decides.
    assert re.fullmatch(r"[^{}]*(\{[^{}]*\}[^{}]*)*\}\s*", PHONE)
