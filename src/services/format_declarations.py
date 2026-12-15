"""Draft ``format_options`` for a GAM product from the sizes of its synced ad units.

The admin form's "Generate formats" button calls this. It writes what an operator would
otherwise type by hand: one ``image`` declaration per banner size, with a ``v1_format_ref``
only where one of the tenant's creative agents really lists an image format for that size.
The operator reviews the text before saving, and the form's own parser checks it then.

GAM records, per ad unit size, whether it belongs to a browser or a video player
(``AdUnitSize.environmentType``) and whether it is an aspect ratio (``Size.isAspectRatio``).
The inventory sync stores them as ``environment_type`` and ``is_aspect_ratio`` beside each
size's width and height; rows synced before that have neither, and are read as unknown.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from adcp.exceptions import ADCPError

from src.core.creative_agent_registry import get_creative_agent_registry
from src.core.format_resolver import canonical_projection, format_reference
from src.core.format_satisfaction import declaration_narrows
from src.core.schemas import Format
from src.core.validation_helpers import run_async_in_sync_context

logger = logging.getLogger(__name__)

#: Sizes GAM networks commonly give video players. With no recorded environment such a size
#: is skipped: declaring a player as an image banner lets a buyer book a creative that never
#: serves, and the operator can still add it by hand after checking GAM.
TYPICAL_VIDEO_PLAYER_SIZES = frozenset({(640, 480), (640, 360), (480, 360), (854, 480), (1280, 720), (1920, 1080)})


@dataclass(frozen=True)
class InventorySize:
    """One size of a synced ad unit, with what the sync recorded about it."""

    width: int
    height: int
    environment_type: str | None = None  # "BROWSER", "VIDEO_PLAYER", or None when not recorded
    is_aspect_ratio: bool | None = None

    @property
    def label(self) -> str:
        return f"{self.width}x{self.height}"


@dataclass(frozen=True)
class SkippedSize:
    size: str
    reason: str


@dataclass
class FormatDeclarationDraft:
    declarations: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[SkippedSize] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        """The declarations as the form's ``format_options`` textarea takes them; empty when there are none."""
        return json.dumps(self.declarations, indent=2) if self.declarations else ""


def inventory_sizes(metadata: Any) -> list[InventorySize]:
    """The sizes in a synced row's ``inventory_metadata``.

    The sync writes ``{"width", "height"}`` dicts, with ``environment_type`` and
    ``is_aspect_ratio`` once it records them; older rows may hold ``"WxH"`` strings.
    Anything else is not a size and is left out.
    """
    stored = metadata.get("sizes") if isinstance(metadata, Mapping) else None
    sizes: list[InventorySize] = []
    for size in stored if isinstance(stored, list) else []:
        if isinstance(size, Mapping) and isinstance(size.get("width"), int) and isinstance(size.get("height"), int):
            sizes.append(
                InventorySize(size["width"], size["height"], size.get("environment_type"), size.get("is_aspect_ratio"))
            )
        elif isinstance(size, str):
            width, _, height = size.partition("x")
            if width.isdigit() and height.isdigit():
                sizes.append(InventorySize(int(width), int(height)))
    return sizes


def read_creative_catalogue(tenant_id: str) -> tuple[list[Format], bool]:
    """The formats the tenant's creative agents list, and whether every agent answered."""
    try:
        result = run_async_in_sync_context(get_creative_agent_registry().list_all_formats_with_errors(tenant_id))
    except (asyncio.CancelledError, TimeoutError, ADCPError, RuntimeError):
        logger.warning("Creative agent catalogue unavailable for tenant %s", tenant_id, exc_info=True)
        return [], False
    return result.formats, not result.errors


def draft_format_declarations(
    sizes: Iterable[InventorySize], catalogue: Sequence[Format], *, catalogue_complete: bool = True
) -> FormatDeclarationDraft:
    """One ``image`` declaration per banner size in *sizes*, ordered by width then height."""
    by_size: dict[tuple[int, int], list[InventorySize]] = {}
    for size in sizes:
        by_size.setdefault((size.width, size.height), []).append(size)

    draft = FormatDeclarationDraft()
    unreferenced: list[str] = []
    unknown_environment: list[str] = []
    for (width, height), occurrences in sorted(by_size.items()):
        label = occurrences[0].label
        reason = _skip_reason(width, height, occurrences)
        if reason:
            draft.skipped.append(SkippedSize(label, reason))
            continue
        if not any(size.environment_type == "BROWSER" for size in occurrences):
            unknown_environment.append(label)
        declaration: dict[str, Any] = {"format_kind": "image", "params": {"width": width, "height": height}}
        refs = _image_format_refs(width, height, catalogue)
        if refs:
            declaration["v1_format_ref"] = refs
        else:
            unreferenced.append(label)
        draft.declarations.append(declaration)

    if not catalogue_complete:
        draft.warnings.append(
            "The creative agents' format lists could not be read (or not all of them), so references to their "
            "formats may be missing. Without a v1_format_ref a declaration still works for buyers that use "
            "format_options, but buyers that select products by the older format_ids will not find it. "
            "Generate again later, or add the references by hand."
        )
    if unreferenced and catalogue:
        draft.warnings.append(
            f"No creative agent lists an image format for {', '.join(unreferenced)}: those declarations have no "
            "v1_format_ref, so buyers that select products by the older format_ids will not find them."
        )
    if unknown_environment:
        draft.warnings.append(
            f"The inventory sync did not record the environment (browser or video player) of "
            f"{', '.join(unknown_environment)}: those rows were synced before it was stored. They are declared as "
            "image banners; check them in GAM, or run a full inventory sync and generate again."
        )
    return draft


def _skip_reason(width: int, height: int, occurrences: list[InventorySize]) -> str | None:
    environments = {size.environment_type for size in occurrences}
    if any(size.is_aspect_ratio for size in occurrences):
        return "an aspect ratio, not a pixel size"
    if (width, height) == (1, 1):
        return "1x1 is used for out-of-page, fluid and tracking slots, not a banner size"
    if "BROWSER" in environments:
        return None
    if "VIDEO_PLAYER" in environments:
        return "a video player size in GAM, not an image banner"
    if (width, height) in TYPICAL_VIDEO_PLAYER_SIZES:
        return (
            "a common video player size, and the sync did not record its environment; add it by hand if GAM "
            "lists it as a browser size, or run a full inventory sync"
        )
    return None


def _image_format_refs(width: int, height: int, catalogue: Sequence[Format]) -> list[dict[str, Any]]:
    """One reference per agent to an image format it lists that takes a buyer's image at *width* x *height*.

    A size-parameterized format (``accepts_parameters`` names ``dimensions``) is preferred and
    referenced with the size; otherwise a fixed format whose primary render is that size. The
    format must take exactly one required image (a click URL aside), at 1x, and its reference
    must narrow to the declaration (``declaration_narrows``), so a reference never claims more
    than the declaration states.
    """
    best: dict[str, tuple[int, str, dict[str, Any]]] = {}
    for fmt in catalogue:
        ref = _candidate_ref(fmt, width, height)
        if ref is None:
            continue
        rank = (0 if "width" in ref else 1, ref["id"])
        agent = ref["agent_url"]
        if agent not in best or rank < best[agent][:2]:
            best[agent] = (*rank, ref)
    return [best[agent][2] for agent in sorted(best)]


def _candidate_ref(fmt: Format, width: int, height: int) -> dict[str, Any] | None:
    try:
        if canonical_projection(fmt.format_id, spec=fmt).kind != "image":
            return None
    except ValueError:
        return None
    image = _single_required_image(fmt)
    if image is None:
        return None
    ref: dict[str, Any] = {"agent_url": str(fmt.format_id.agent_url), "id": fmt.format_id.id}
    if any(getattr(parameter, "value", parameter) == "dimensions" for parameter in fmt.accepts_parameters or []):
        ref.update(width=width, height=height)
    elif not _renders_at(fmt, width, height) or _states_other_size(image, width, height):
        return None
    if not declaration_narrows("image", {"width": width, "height": height}, format_reference(ref)):
        return None
    return ref


def _single_required_image(fmt: Format) -> Any | None:
    """The one required image asset, when the format requires nothing else but a click URL."""
    required = [asset for asset in fmt.assets or [] if getattr(asset, "required", False)]
    images = [asset for asset in required if getattr(asset, "asset_type", None) == "image"]
    if len(images) != 1 or any(getattr(asset, "asset_type", None) not in {"image", "url"} for asset in required):
        return None
    return images[0]


def _renders_at(fmt: Format, width: int, height: int) -> bool:
    for render in fmt.renders or []:
        dimensions = getattr(render, "dimensions", None)
        if getattr(render, "role", None) == "primary" and dimensions is not None:
            responsive = getattr(dimensions, "responsive", None)
            return (
                dimensions.width == width
                and dimensions.height == height
                and not getattr(responsive, "width", False)
                and not getattr(responsive, "height", False)
            )
    return False


def _states_other_size(image: Any, width: int, height: int) -> bool:
    """Whether the image asset names pixel dimensions other than the render's (a 2x variant does)."""
    requirements = getattr(image, "requirements", None)
    stated = (getattr(requirements, "width", None), getattr(requirements, "height", None))
    return stated not in {(None, None), (width, height)}
