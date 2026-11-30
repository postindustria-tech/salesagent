"""``extract_html_markup``: the markup an ad server serves for a creative's inline asset.

Pinned spec, read at the tag the installed SDK reports:

- ``core/assets/html-asset.json``: "Inline HTML content asset", the markup in ``content``.
- ``core/assets/javascript-asset.json``: "Inline JavaScript content asset", ``content`` is
  "JavaScript content", ``module_type`` is one of ``esm``, ``commonjs``, ``script``.
- The reference catalog's ``display_js`` format requires one ``javascript`` slot
  (``js_creative``) and declares ``canonical: {"kind": "display_tag"}``; that kind is a
  "Third-party-served display creative" (``formats/canonical/display_tag.json``).

The spec does not say how a seller serves the script. Google Ad Manager's third-party creative
takes markup, so this seller serves script content inside a ``script`` element with its bytes
unchanged, and gives no markup for a script that element could not run.
"""

import pytest

from src.core.helpers.creative_helpers import extract_html_markup

#: A document.write tag with every character an HTML escaper would touch.
SCRIPT = (
    """document.write('<a href="https://example.com/?a=1&b=2" target="_blank">"""
    """<img src="https://cdn.example.com/banner.png" width="728" height="90" border="0"></a>');"""
)


def _creative(**assets: dict) -> dict:
    return {"url": "https://preview.example.com/cr", "width": 728, "height": 90, "assets": assets}


@pytest.mark.parametrize("members", [{}, {"module_type": "script"}], ids=["no module type", "script"])
def test_javascript_asset_is_served_as_a_script_element_around_its_content(members: dict):
    data = _creative(js_creative={"asset_type": "javascript", "content": SCRIPT, **members})

    assert extract_html_markup(data) == f"<script>{SCRIPT}</script>"


def test_esm_javascript_asset_is_served_as_a_module_script():
    data = _creative(js_creative={"asset_type": "javascript", "content": SCRIPT, "module_type": "esm"})

    assert extract_html_markup(data) == f'<script type="module">{SCRIPT}</script>'


def test_html_asset_is_served_as_its_own_content():
    data = _creative(html_creative={"asset_type": "html", "content": "<div>Example ad</div>"})

    assert extract_html_markup(data) == "<div>Example ad</div>"


def test_html_asset_is_served_ahead_of_a_javascript_asset():
    data = _creative(
        js_creative={"asset_type": "javascript", "content": SCRIPT},
        html_creative={"asset_type": "html", "content": "<div>Example ad</div>"},
    )

    assert extract_html_markup(data) == "<div>Example ad</div>"


def test_creative_with_no_inline_asset_has_no_markup():
    data = _creative(banner_image={"asset_type": "image", "url": "https://example.com/a.png"})

    assert extract_html_markup(data) is None


@pytest.mark.parametrize(
    "asset",
    [
        {"content": "document.write('<script src=\"https://ads.example.com/a.js\"></script>');"},
        {"content": "var tag = '</SCRIPT >';"},
        {"content": "<!-- document.write('x'); //-->"},
        {"content": "   \n"},
        {"content": ""},
        {"content": "module.exports = function () {};", "module_type": "commonjs"},
    ],
    ids=["ends the element", "ends the element, other case", "opens a comment", "blank", "empty", "commonjs"],
)
def test_script_a_script_element_cannot_run_gives_no_markup(asset: dict):
    data = _creative(js_creative={"asset_type": "javascript", **asset})

    assert extract_html_markup(data) is None


def test_first_javascript_asset_in_manifest_order_is_served():
    data = _creative(
        first={"asset_type": "javascript", "content": "window.first = true;"},
        second={"asset_type": "javascript", "content": "window.second = true;"},
    )

    assert extract_html_markup(data) == "<script>window.first = true;</script>"


def test_display_tag_creative_serves_its_javascript_asset():
    data = _creative(js_creative={"asset_type": "javascript", "content": SCRIPT})

    assert extract_html_markup(data, "display_tag") == f"<script>{SCRIPT}</script>"


def test_creative_of_another_kind_does_not_serve_a_javascript_asset():
    data = _creative(
        image_main={"asset_type": "image", "url": "https://example.com/a.png"},
        a_script={"asset_type": "javascript", "content": SCRIPT},
    )

    assert extract_html_markup(data, "image") is None
