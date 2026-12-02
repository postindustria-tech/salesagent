"""Flight edges stated relative to the day the test runs: one phrase grammar for all steps.

``today``, ``in N days`` and ``N days ago``. A Given that places a flight relative to today
takes its edges in this grammar and resolves them here, so no step module carries its own
parser.
"""

from __future__ import annotations

import re
from datetime import date

from tests.factories.media_buy import days_from_today

_DAY_OFFSETS = {"today": 0}


def day_offset(phrase: str) -> int:
    """Parse a flight-window edge stated RELATIVE to the day the test runs.

    Accepts ``today``, ``in N days`` and ``N days ago`` (``day`` singular too).
    Returns the signed number of days from today.

    Relative, because the alternative does not survive the transport it matters on.
    Stating an absolute date obliges the scenario to pin the clock, and the only
    lever available for that is ``unittest.mock.patch`` on a production module --
    which reaches production ONLY while production shares this process. Over
    e2e_rest it does not: the server runs in its own container against the real
    clock, so the patch is inert and the seeded window is judged against whatever
    day the suite happens to run. The named boundary is then never exercised, and
    the row passes or fails on the calendar. Expressing the edge as an offset needs
    no clock control at all, so ONE scenario grades the same boundary identically on
    a2a, mcp, rest and e2e_rest -- which is what BDD rule 1 (transport-independent by
    construction, tests/CLAUDE.md) asks for.
    """
    text = phrase.strip()
    if text in _DAY_OFFSETS:
        return _DAY_OFFSETS[text]
    ago = re.fullmatch(r"(\d+)\s+days?\s+ago", text)
    if ago:
        return -int(ago.group(1))
    ahead = re.fullmatch(r"in\s+(\d+)\s+days?", text)
    if ahead:
        return int(ahead.group(1))
    raise ValueError(f"unrecognized relative day {phrase!r}; expected 'today', 'in N days' or 'N days ago'")


def relative_day(phrase: str) -> date:
    """The calendar day (UTC) that a relative-day phrase names."""
    return days_from_today(day_offset(phrase))
