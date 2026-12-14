"""Guard: admin pages copy text through the one helper that has a fallback.

WHY THIS EXISTS. Every copy button in the admin UI called ``navigator.clipboard.writeText``
directly. A browser may refuse that call (a permissions policy, a denied permission, an
insecure context), and then the button did one of two things: it showed an error, or, where
the call had no ``.catch``, nothing at all. The Copy Config buttons of an advertiser were
unusable that way, with no other route to the text they copy.

``static/clipboard.js`` holds the one function, ``copyTextWithFallback``. When the Clipboard
API refuses, it tries the selection-based copy, and if that fails too it shows the text in a
panel to copy by hand. This guard keeps the direct call from coming back: a new copy button
written against the browser's own clipboard calls would again have no fallback.

It grades the SOURCE, deliberately, and only under ``templates/`` and ``static/``: markup
built from a Python string is not seen. Whether a browser accepts the copy is not something
a scan can tell, and no browser test covers the copy buttons yet.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HELPER = REPO_ROOT / "static" / "clipboard.js"
SCANNED = (REPO_ROOT / "templates", REPO_ROOT / "static")
# Any reach for the Clipboard API (also aliased, optional-chained or wrapped across lines)
# and the selection-based copy. Only the helper may use either.
DIRECT_CLIPBOARD_USE = re.compile(r"navigator\s*\??\.\s*clipboard\b|execCommand\s*\(")


def _files_with_direct_clipboard_use() -> list[str]:
    found = []
    for root in SCANNED:
        for path in sorted(root.rglob("*")):
            if path.suffix not in {".html", ".js"} or path == HELPER:
                continue
            if DIRECT_CLIPBOARD_USE.search(path.read_text(encoding="utf-8")):
                found.append(str(path.relative_to(REPO_ROOT)))
    return found


def test_no_admin_page_uses_the_clipboard_directly():
    assert _files_with_direct_clipboard_use() == [], (
        "These files reach for navigator.clipboard or execCommand directly, so the copy has no "
        "fallback when the browser refuses it. Call copyTextWithFallback(text, label) from "
        "static/clipboard.js."
    )


def test_guard_pattern_sees_the_common_spellings():
    for spelling in (
        "navigator.clipboard.writeText(x)",
        "navigator.clipboard?.writeText(x)",
        "const clip = navigator.clipboard; clip.writeText(x)",
        "navigator\n    .clipboard\n    .writeText(x)",
        "navigator.clipboard.write([item])",
        "document.execCommand('copy')",
    ):
        assert DIRECT_CLIPBOARD_USE.search(spelling), spelling


def test_helper_makes_all_three_attempts():
    source = HELPER.read_text(encoding="utf-8")
    assert "function copyTextWithFallback(text, label)" in source
    assert "attempt = navigator.clipboard.writeText(text);" in source, "first: the Clipboard API"
    assert "copied = document.execCommand('copy');" in source, "second: selection-based copy"
    assert "showForManualCopy();" in source, "last: show the text to copy by hand"


def test_base_template_loads_the_helper():
    base = (REPO_ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    assert "/static/clipboard.js" in base, "every admin page gets the helper from base.html"
