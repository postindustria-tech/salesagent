"""A product that targets GAM placements sends them in the field GAM's API has.

GAM's ``InventoryTargeting`` has three fields: ``targetedAdUnits``, ``excludedAdUnits`` and
``targetedPlacementIds``, a list of numbers (read from the LineItemService WSDL, v202602).
The adapter sent ``targetedPlacements: [{"placementId": ...}]``, which is not in the schema:
the Google client library refused the payload with ``KeyError: 'targetedPlacements'`` before
any request reached GAM, so every buy on a product that targets a placement failed after its
order was created. Observed on a live network on 2026-12-09.

WHY A UNIT TEST: the subject is the payload ``GAMOrdersManager.create_line_items`` sends to
the ad server, which a buyer never sees. The only stub is the GAM SOAP client.
"""

from datetime import UTC, datetime
from typing import Any

import pytest

from src.adapters.gam.managers.orders import GAMOrdersManager
from src.core.exceptions import AdCPConfigurationError
from src.core.schemas import MediaPackage

# The fields of GAM's InventoryTargeting type. The client library refuses any other key.
GAM_INVENTORY_TARGETING_FIELDS = {"targetedAdUnits", "excludedAdUnits", "targetedPlacementIds"}


class _LineItemService:
    """The GAM ``LineItemService``, recording each line item it is sent."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def createLineItems(self, line_items: list[dict[str, Any]]) -> list[dict[str, Any]]:  # noqa: N802
        self.sent.extend(line_items)
        return [{"id": 5000 + position} for position, _ in enumerate(line_items)]


class _ClientManager:
    def __init__(self, line_item_service: _LineItemService) -> None:
        self._line_item_service = line_item_service

    def get_service(self, name: str) -> _LineItemService:
        assert name == "LineItemService", f"unexpected GAM service requested: {name}"
        return self._line_item_service


def _create_line_item(service: _LineItemService, implementation_config: dict[str, Any]) -> None:
    manager = GAMOrdersManager(_ClientManager(service), advertiser_id="adv_1", trafficker_id="traf_1")
    package = MediaPackage(
        package_id="pkg_1",
        name="Package pkg_1",
        delivery_type="non_guaranteed",
        cpm=5.0,
        impressions=1000,
        format_ids=[],
        product_id="prod_1",
    )
    manager.create_line_items(
        order_id="99887766",
        packages=[package],
        start_time=datetime(2026, 1, 1, tzinfo=UTC),
        end_time=datetime(2026, 1, 31, tzinfo=UTC),
        network_time_zone="America/New_York",
        products_map={
            "pkg_1": {
                "implementation_config": {
                    "creative_placeholders": [{"width": 300, "height": 250, "expected_creative_count": 1}],
                    **implementation_config,
                }
            }
        },
        package_pricing_info={"pkg_1": {"pricing_model": "cpm", "rate": 5.0, "currency": "USD", "is_fixed": True}},
    )


def test_a_placement_is_sent_as_a_number_in_the_field_gam_has() -> None:
    service = _LineItemService()

    _create_line_item(service, {"targeted_placement_ids": ["32179980", "32179981"]})

    inventory_targeting = service.sent[0]["targeting"]["inventoryTargeting"]
    assert inventory_targeting == {"targetedPlacementIds": [32179980, 32179981]}


def test_placements_and_ad_units_together_use_only_fields_gam_has() -> None:
    service = _LineItemService()

    _create_line_item(service, {"targeted_ad_unit_ids": ["23312403859"], "targeted_placement_ids": ["32179980"]})

    inventory_targeting = service.sent[0]["targeting"]["inventoryTargeting"]
    assert set(inventory_targeting) <= GAM_INVENTORY_TARGETING_FIELDS
    assert inventory_targeting["targetedPlacementIds"] == [32179980]
    assert inventory_targeting["targetedAdUnits"] == [{"adUnitId": "23312403859", "includeDescendants": True}]


@pytest.mark.parametrize(
    "placement_ids",
    [
        pytest.param(["a_placement_name"], id="a name in place of an id"),
        pytest.param(["32179980", "\u00b2"], id="a digit character that is not a number"),
        pytest.param("32179980", id="one id as a string in place of a list"),
    ],
)
def test_placement_ids_that_are_not_a_list_of_numbers_fail_as_a_configuration_error_and_send_nothing(
    placement_ids: object,
) -> None:
    service = _LineItemService()

    with pytest.raises(AdCPConfigurationError):
        _create_line_item(service, {"targeted_placement_ids": placement_ids})

    assert service.sent == []
