"""The simulated delivery of one package: a pure function of the stored package and a time window.

``simulate_package_delivery`` is what the mock adapter reports for a buy it reads from the
seller's store (``BookedBuy``), so its figures must behave like an ad server's: nothing
before the flight starts, growth over the flight that never reverses, an end at about the
package budget and never above it, spend priced at the package's own rate, a stable click
share, and the same answer for the same question.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from src.adapters.base import BookedPackage
from src.adapters.mock_ad_server import simulate_package_delivery

FLIGHT_START = datetime(2026, 3, 1, tzinfo=UTC)
FLIGHT_END = datetime(2026, 3, 31, tzinfo=UTC)
MID_FLIGHT = FLIGHT_START + (FLIGHT_END - FLIGHT_START) / 2


def _cpm_package(budget: float = 5000.0, rate: float = 5.0, package_id: str = "pkg_001") -> BookedPackage:
    return BookedPackage(
        package_id=package_id,
        budget=budget,
        pricing_info={"pricing_model": "cpm", "rate": rate, "currency": "USD", "is_fixed": True, "bid_price": None},
    )


def _deliver(package: BookedPackage, until: datetime, since: datetime = FLIGHT_START, media_buy_id: str = "mb_1"):
    return simulate_package_delivery(media_buy_id, package, flight=(FLIGHT_START, FLIGHT_END), since=since, until=until)


def test_nothing_is_delivered_before_the_flight_starts():
    delivery = _deliver(_cpm_package(), until=FLIGHT_START - timedelta(days=1), since=FLIGHT_START - timedelta(days=5))

    assert (delivery.impressions, delivery.spend, delivery.clicks) == (0, 0.0, 0)


def test_half_the_flight_delivers_about_half_the_budget_at_the_package_rate():
    delivery = _deliver(_cpm_package(budget=5000.0, rate=5.0), until=MID_FLIGHT)

    assert 0.45 * 5000.0 <= delivery.spend <= 0.5 * 5000.0
    # CPM: the spend is what the delivered impressions cost at 5.00 per thousand.
    assert delivery.spend == pytest.approx(delivery.impressions * 5.0 / 1000, abs=0.01)
    # A plausible display click share, well under one percent.
    assert 0 < delivery.clicks < 0.01 * delivery.impressions


def test_a_finished_flight_ends_near_the_budget_and_never_above_it():
    package = _cpm_package(budget=5000.0, rate=5.0)

    at_end = _deliver(package, until=FLIGHT_END)
    long_after = _deliver(package, until=FLIGHT_END + timedelta(days=60))

    assert 0.9 * 5000.0 <= at_end.spend <= 5000.0
    assert long_after == at_end


def test_the_same_question_gets_the_same_answer():
    package = _cpm_package()

    assert _deliver(package, until=MID_FLIGHT) == _deliver(package, until=MID_FLIGHT)


def test_delivery_never_falls_as_the_flight_goes_on():
    package = _cpm_package()
    readings = [_deliver(package, until=FLIGHT_START + timedelta(hours=hours)) for hours in range(0, 24 * 32, 7)]

    for earlier, later in zip(readings, readings[1:], strict=False):
        assert later.impressions >= earlier.impressions
        assert later.spend >= earlier.spend
        assert later.clicks >= earlier.clicks


def test_two_adjacent_windows_add_up_to_the_window_they_split():
    package = _cpm_package()
    first = _deliver(package, since=FLIGHT_START, until=MID_FLIGHT)
    second = _deliver(package, since=MID_FLIGHT, until=FLIGHT_END)
    whole = _deliver(package, since=FLIGHT_START, until=FLIGHT_END)

    assert first.impressions + second.impressions == whole.impressions
    assert first.clicks + second.clicks == whole.clicks
    assert first.spend + second.spend == pytest.approx(whole.spend, abs=0.01)


def test_different_buys_differ_slightly_by_id():
    package = _cpm_package()

    one = _deliver(package, until=FLIGHT_END, media_buy_id="mb_1")
    other = _deliver(package, until=FLIGHT_END, media_buy_id="mb_2")

    assert one != other
    assert abs(one.spend - other.spend) <= 0.1 * 5000.0


def test_a_cpc_package_is_billed_per_click():
    package = BookedPackage(
        package_id="pkg_cpc",
        budget=1000.0,
        pricing_info={"pricing_model": "cpc", "rate": 0.5, "currency": "USD", "is_fixed": True, "bid_price": None},
    )

    delivery = _deliver(package, until=MID_FLIGHT)

    assert delivery.clicks > 0
    assert delivery.spend == pytest.approx(delivery.clicks * 0.5, abs=0.01)
    assert delivery.impressions > delivery.clicks


def test_a_package_without_a_per_unit_price_spends_its_budget_over_time():
    package = BookedPackage(
        package_id="pkg_flat",
        budget=3000.0,
        pricing_info={"pricing_model": "flat_rate", "rate": 3000.0, "currency": "USD", "is_fixed": True},
    )

    delivery = _deliver(package, until=MID_FLIGHT)

    assert 0.45 * 3000.0 <= delivery.spend <= 0.5 * 3000.0
    assert delivery.impressions > 0
