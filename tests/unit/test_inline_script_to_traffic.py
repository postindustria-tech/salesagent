"""An inline ``javascript`` asset as the trafficking reader carries it, and what GAM is handed.

Pinned spec, read at the tag the installed SDK reports:

- ``core/assets/javascript-asset.json``: "Inline JavaScript content asset", ``content`` is
  "JavaScript content", ``module_type`` is one of ``esm``, ``commonjs``, ``script``.
- The reference catalog's ``display_js`` format requires one ``javascript`` slot
  (``js_creative``) and declares ``canonical: {"kind": "display_tag"}``.
- ``formats/canonical/display_tag.json``: "a single ad-request URL, byte-preserved inline
  markup, or an atomic paired redirect".

The schema points new senders to ``display_tag`` inline markup; ``display_js`` is the legacy
format that still declares the ``javascript`` slot. Google Ad Manager's third-party creative
takes markup, so this seller carries the script inside a ``script`` element with its bytes
unchanged, and refuses a script that element could not run. ``read_creative_to_traffic`` and
``plan_gam_creative`` are pure functions, so: unit.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from src.adapters.gam.creative_plan import GamCreativePlan, plan_gam_creative
from src.core.creative_to_traffic import TrafficRefusal, TrafficRefusalReason, read_creative_to_traffic
from src.core.traffic_carrier import (
    CreativeToTraffic,
    HtmlRepresentation,
    InlineMarkupRepresentation,
    MediaRepresentation,
    TrafficSize,
)

#: A document.write tag with every character an HTML escaper would touch.
SCRIPT = (
    """document.write('<a href="https://example.com/?a=1&b=2" target="_blank">"""
    """<img src="https://cdn.example.com/banner.png" width="728" height="90" border="0"></a>');"""
)
LEADERBOARD = TrafficSize(width=728, height=90)

#: The catalog's ``display_js`` as far as the reader looks at it. It declares no render: the
#: format "supports any dimensions", so a creative's size comes from the product's option.
DISPLAY_JS = SimpleNamespace(output_format_ids=None, assets=None, renders=None)

#: The product option a ``display_js`` creative resolves to: a 728x90 display tag.
LEADERBOARD_OPTION = SimpleNamespace(params={"width": 728, "height": 90})


def _read(kind: str = "display_tag", **assets: dict[str, Any]) -> CreativeToTraffic | TrafficRefusal:
    """A stored creative of *kind*, its root ``url`` the creative agent's preview page as sync records it."""
    data = {"url": "https://preview.example.com/cr", "width": 728, "height": 90, "assets": assets}
    return read_creative_to_traffic("cr", data, kind, format_spec=DISPLAY_JS, declarations=(LEADERBOARD_OPTION,))


def _carried(kind: str = "display_tag", **assets: dict[str, Any]) -> CreativeToTraffic:
    read = _read(kind, **assets)
    assert isinstance(read, CreativeToTraffic), read
    return read


def _javascript(content: str = SCRIPT, **members: Any) -> dict[str, Any]:
    return {"asset_type": "javascript", "content": content, **members}


@pytest.mark.parametrize("members", [{}, {"module_type": "script"}], ids=["no module type", "script"])
def test_javascript_asset_is_carried_as_a_script_element_around_its_content(members: dict[str, Any]) -> None:
    carried = _carried(js_creative=_javascript(**members))

    assert carried.representation == InlineMarkupRepresentation(
        markup=f"<script>{SCRIPT}</script>", markup_type="javascript"
    )


def test_esm_javascript_asset_is_carried_as_a_module_script() -> None:
    carried = _carried(js_creative=_javascript(module_type="esm"))

    assert carried.representation == InlineMarkupRepresentation(
        markup=f'<script type="module">{SCRIPT}</script>', markup_type="javascript"
    )


@pytest.mark.parametrize(
    "asset",
    [
        _javascript("document.write('<script src=\"https://ads.example.com/a.js\"></script>');"),
        _javascript("var tag = '</SCRIPT >';"),
        _javascript("<!-- document.write('x'); //-->"),
        _javascript("   \n"),
        _javascript(""),
        _javascript("module.exports = function () {};", module_type="commonjs"),
    ],
    ids=["ends the element", "ends the element, other case", "opens a comment", "blank", "empty", "commonjs"],
)
def test_script_a_script_element_cannot_run_is_refused(asset: dict[str, Any]) -> None:
    assert _read(js_creative=asset) == TrafficRefusal("cr", TrafficRefusalReason.NO_SERVING_CONTENT)


def test_javascript_creative_takes_its_size_from_the_product_option() -> None:
    carried = _carried(js_creative=_javascript())

    assert carried.sizes == (LEADERBOARD,)


def test_html_asset_is_carried_ahead_of_a_javascript_asset() -> None:
    carried = _carried(
        a_script=_javascript(),
        html_creative={"asset_type": "html", "content": "<div>Example ad</div>"},
    )

    assert carried.representation == HtmlRepresentation(content="<div>Example ad</div>")


def test_javascript_asset_is_carried_ahead_of_an_ad_request_url() -> None:
    carried = _carried(
        js_creative=_javascript(),
        tag_url={"asset_type": "url", "url": "https://ads.example.com/tag.js", "url_type": "ad_request"},
    )

    assert carried.representation == InlineMarkupRepresentation(
        markup=f"<script>{SCRIPT}</script>", markup_type="javascript"
    )


def test_image_creative_with_a_javascript_asset_is_still_carried_as_its_image() -> None:
    carried = _carried(
        "image",
        image_main={
            "asset_type": "image",
            "url": "https://cdn.example.com/banner.png",
            "width": 728,
            "height": 90,
        },
        a_script=_javascript(),
    )

    assert carried.representation == MediaRepresentation(asset_type="image", url="https://cdn.example.com/banner.png")


def test_gam_serves_a_javascript_creative_as_a_third_party_creative_running_its_script() -> None:
    carried = _carried(js_creative=_javascript())

    plan = plan_gam_creative(carried, (LEADERBOARD,))

    assert plan == GamCreativePlan(
        creative={
            "size": {"width": 728, "height": 90},
            "xsi_type": "ThirdPartyCreative",
            "snippet": f"<script>{SCRIPT}</script>",
        }
    )


def test_first_javascript_asset_in_manifest_order_is_carried() -> None:
    carried = _carried(first=_javascript("window.first = true;"), second=_javascript("window.second = true;"))

    assert carried.representation == InlineMarkupRepresentation(
        markup="<script>window.first = true;</script>", markup_type="javascript"
    )
