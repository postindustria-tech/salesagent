"""What the GAM inventory sync records about an ad unit, and which units it asks GAM for.

``AdUnit.from_gam_object`` turns one ``InventoryService`` ad unit into the row the sync
stores. ``inventory_statement`` builds the PQL statement both ad unit and placement
discovery send. Field names follow the Ad Manager API reference for ``AdUnit``,
``AdUnitSize`` and ``Size``.
"""

from datetime import UTC, datetime

import pytest

from src.adapters.gam_inventory_discovery import AdUnit, AdUnitStatus, inventory_statement


def _gam_ad_unit(**overrides):
    """A serialized GAM ad unit with the fields the sync reads."""
    unit = {
        "id": "1001",
        "name": "Sports",
        "adUnitCode": "sports",
        "parentId": "1",
        "status": "ACTIVE",
        "adUnitSizes": [],
    }
    unit.update(overrides)
    return unit


class TestAdUnitStatus:
    @pytest.mark.parametrize("gam_status", ["ACTIVE", "INACTIVE", "ARCHIVED"])
    def test_stores_the_status_gam_reports(self, gam_status):
        unit = AdUnit.from_gam_object(_gam_ad_unit(status=gam_status))

        assert unit.status is AdUnitStatus(gam_status)

    @pytest.mark.parametrize("gam_status", [None, "SOMETHING_NEW"])
    def test_an_absent_or_unrecognised_status_is_unknown_not_active(self, gam_status):
        unit = AdUnit.from_gam_object(_gam_ad_unit(status=gam_status))

        assert unit.status is AdUnitStatus.UNKNOWN

    def test_a_unit_without_a_status_key_is_unknown(self):
        gam_unit = _gam_ad_unit()
        del gam_unit["status"]

        assert AdUnit.from_gam_object(gam_unit).status is AdUnitStatus.UNKNOWN


class TestAdUnitSizes:
    def test_each_size_keeps_its_environment_type_and_aspect_ratio_flag(self):
        unit = AdUnit.from_gam_object(
            _gam_ad_unit(
                adUnitSizes=[
                    {"size": {"width": 300, "height": 250, "isAspectRatio": False}, "environmentType": "BROWSER"},
                    {"size": {"width": 640, "height": 480, "isAspectRatio": False}, "environmentType": "VIDEO_PLAYER"},
                    {"size": {"width": 16, "height": 9, "isAspectRatio": True}, "environmentType": "BROWSER"},
                ]
            )
        )

        assert unit.sizes == [
            {"width": 300, "height": 250, "environment_type": "BROWSER", "is_aspect_ratio": False},
            {"width": 640, "height": 480, "environment_type": "VIDEO_PLAYER", "is_aspect_ratio": False},
            {"width": 16, "height": 9, "environment_type": "BROWSER", "is_aspect_ratio": True},
        ]

    def test_a_size_without_the_fields_records_them_as_unknown(self):
        unit = AdUnit.from_gam_object(_gam_ad_unit(adUnitSizes=[{"size": {"width": 728, "height": 90}}]))

        assert unit.sizes == [{"width": 728, "height": 90, "environment_type": None, "is_aspect_ratio": None}]


class TestInventoryStatement:
    def test_a_full_sync_leaves_out_archived_inventory(self):
        statement = inventory_statement(since=None).ToStatement()

        assert statement["query"].startswith("WHERE status != :archived ")
        assert {"key": "archived", "value": {"value": "ARCHIVED", "xsi_type": "TextValue"}} in statement["values"]

    def test_an_incremental_sync_also_asks_for_archived_inventory(self):
        """An item archived since the last sync must come back, or its row stays ACTIVE."""
        statement = inventory_statement(since=datetime(2026, 12, 1, 8, 30, tzinfo=UTC)).ToStatement()

        assert statement["query"].startswith("WHERE lastModifiedDateTime > :since ")
        assert "archived" not in statement["query"].lower()
        since_values = [value for value in statement["values"] if value["key"] == "since"]
        assert since_values[0]["value"]["value"]["hour"] == 8
        assert since_values[0]["value"]["value"]["timeZoneId"] == "UTC"

    def test_a_naive_since_is_read_as_utc(self):
        statement = inventory_statement(since=datetime(2026, 12, 1, 8, 30)).ToStatement()

        since_values = [value for value in statement["values"] if value["key"] == "since"]
        assert since_values[0]["value"]["value"]["minute"] == 30
        assert since_values[0]["value"]["value"]["timeZoneId"] == "UTC"
