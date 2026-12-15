"""Image format declarations drafted from the sizes of synced GAM ad units.

``draft_format_declarations`` is a pure function of the sizes and a creative agent
catalogue. The catalogue here is the checked-in capture of the reference creative agent,
so the ``v1_format_ref`` choices are graded against real catalogue entries.
"""

import json

import pytest

from src.admin.blueprints.products import _parse_authored_format_options
from src.core.format_cache import load_reference_formats
from src.services.format_declarations import InventorySize, draft_format_declarations, inventory_sizes

REFERENCE = load_reference_formats()
REFERENCE_AGENT = str(next(fmt for fmt in REFERENCE if fmt.format_id.id == "display_image").format_id.agent_url)
#: The reference catalogue without its size-parameterized formats: only fixed-size ids are left.
FIXED_ONLY = tuple(fmt for fmt in REFERENCE if not fmt.accepts_parameters)


def _banner(width: int, height: int, environment_type: str | None = "BROWSER") -> InventorySize:
    return InventorySize(width=width, height=height, environment_type=environment_type)


def _sizes_of(draft) -> list[tuple[int, int]]:
    return [(d["params"]["width"], d["params"]["height"]) for d in draft.declarations]


class TestInventorySizes:
    def test_reads_dict_sizes_with_and_without_the_sync_facts(self):
        metadata = {
            "sizes": [
                {"width": 300, "height": 250, "environment_type": "BROWSER", "is_aspect_ratio": False},
                {"width": 728, "height": 90},
            ]
        }

        assert inventory_sizes(metadata) == [
            InventorySize(300, 250, "BROWSER", False),
            InventorySize(728, 90, None, None),
        ]

    def test_reads_legacy_strings_and_ignores_what_is_not_a_size(self):
        metadata = {"sizes": ["970x250", "fluid", {"width": "x"}, None]}

        assert inventory_sizes(metadata) == [InventorySize(970, 250)]

    @pytest.mark.parametrize("metadata", [None, {}, {"sizes": None}, "not a dict"])
    def test_no_metadata_has_no_sizes(self, metadata):
        assert inventory_sizes(metadata) == []


class TestDeclarations:
    def test_one_image_declaration_per_size_sorted_and_deduplicated(self):
        draft = draft_format_declarations([_banner(728, 90), _banner(300, 250), _banner(728, 90)], REFERENCE)

        assert _sizes_of(draft) == [(300, 250), (728, 90)]
        assert all(d["format_kind"] == "image" for d in draft.declarations)

    def test_a_size_parameterized_agent_format_is_referenced_with_the_size(self):
        draft = draft_format_declarations([_banner(300, 250)], REFERENCE)

        assert draft.declarations == [
            {
                "format_kind": "image",
                "params": {"width": 300, "height": 250},
                "v1_format_ref": [{"agent_url": REFERENCE_AGENT, "id": "display_image", "width": 300, "height": 250}],
            }
        ]

    def test_without_a_parameterized_format_the_fixed_1x_image_format_is_referenced(self):
        """Not the 2x or 1x+2x variants of the same size, which need other image assets."""
        draft = draft_format_declarations([_banner(300, 250)], FIXED_ONLY)

        assert draft.declarations[0]["v1_format_ref"] == [{"agent_url": REFERENCE_AGENT, "id": "display_300x250_image"}]

    def test_a_size_no_agent_lists_gets_no_reference_and_a_warning(self):
        draft = draft_format_declarations([_banner(300, 250), _banner(123, 45)], FIXED_ONLY)

        assert draft.declarations[0] == {"format_kind": "image", "params": {"width": 123, "height": 45}}
        assert any("123x45" in warning and "format_ids" in warning for warning in draft.warnings)

    def test_the_agent_url_comes_from_the_catalogue_entry(self):
        peer = "https://creatives.example.com"
        display_image = next(fmt for fmt in REFERENCE if fmt.format_id.id == "display_image")
        peer_format = display_image.model_copy(
            update={"format_id": display_image.format_id.model_copy(update={"agent_url": peer})}
        )

        draft = draft_format_declarations([_banner(300, 250)], [peer_format])

        assert draft.declarations[0]["v1_format_ref"] == [
            {"agent_url": str(peer_format.format_id.agent_url), "id": "display_image", "width": 300, "height": 250}
        ]

    def test_formats_that_do_not_take_one_buyer_image_are_never_referenced(self):
        """Generative (a text prompt) and native (text and images) formats of the right size are left out."""
        catalogue = [fmt for fmt in REFERENCE if fmt.format_id.id in {"display_300x250_generative", "native_standard"}]

        draft = draft_format_declarations([_banner(300, 250)], catalogue)

        assert "v1_format_ref" not in draft.declarations[0]

    def test_an_unreadable_catalogue_still_drafts_and_says_what_older_buyers_miss(self):
        draft = draft_format_declarations([_banner(300, 250)], [], catalogue_complete=False)

        assert draft.declarations == [{"format_kind": "image", "params": {"width": 300, "height": 250}}]
        assert any("could not be read" in warning and "format_ids" in warning for warning in draft.warnings)

    def test_the_text_passes_the_forms_own_parser(self):
        draft = draft_format_declarations([_banner(300, 250), _banner(728, 90), _banner(123, 45)], REFERENCE)

        assert _parse_authored_format_options(draft.text) == draft.declarations
        assert json.loads(draft.text) == draft.declarations

    def test_nothing_left_after_skipping_has_no_text(self):
        draft = draft_format_declarations([_banner(1, 1)], REFERENCE)

        assert draft.declarations == []
        assert draft.text == ""


class TestSkippedSizes:
    @pytest.mark.parametrize(
        ("size", "reason_part"),
        [
            (_banner(1, 1), "1x1"),
            (InventorySize(16, 9, "BROWSER", True), "aspect ratio"),
            (_banner(640, 480, "VIDEO_PLAYER"), "video player"),
            (_banner(640, 480, None), "video player"),
            (_banner(1920, 1080, None), "video player"),
        ],
    )
    def test_skipped_with_a_reason(self, size, reason_part):
        draft = draft_format_declarations([size], REFERENCE)

        assert draft.declarations == []
        assert [skipped.size for skipped in draft.skipped] == [f"{size.width}x{size.height}"]
        assert reason_part in draft.skipped[0].reason

    def test_a_typical_video_size_gam_records_as_a_browser_size_is_declared(self):
        draft = draft_format_declarations([_banner(640, 480, "BROWSER"), _banner(640, 480, "VIDEO_PLAYER")], REFERENCE)

        assert _sizes_of(draft) == [(640, 480)]
        assert draft.skipped == []

    def test_a_banner_size_without_a_recorded_environment_is_declared_with_a_warning(self):
        draft = draft_format_declarations([_banner(300, 250, None)], REFERENCE)

        assert _sizes_of(draft) == [(300, 250)]
        assert any("300x250" in warning and "environment" in warning for warning in draft.warnings)
