"""The simulated delivery of one package: a pure function of the stored package and a time window.

``simulate_package_delivery`` is what the mock adapter reports for a buy it reads from the
seller's store (``BookedBuy``), so its figures must behave like an ad server's: nothing
before the flight starts, growth over the flight that never reverses, an end at about the
package budget and never above it, spend priced at the package's own rate, a stable click
share, and the same answer for the same question.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import pytest

from src.adapters.base import BookedBuy, BookedPackage
from src.adapters.mock_ad_server import MockAdServer, simulate_package_delivery
from src.adapters.test_scenario_parser import ScenarioSpec
from src.core.schemas import Principal
from src.core.schemas.delivery import ReportingPeriod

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


# --- The mock adapter's report over a window, read at a given clock time -------------------

BUDGET = 5000.0


def _adapter(scenario: ScenarioSpec | None = None, media_buy_id: str = "mb_1") -> MockAdServer:
    adapter = MockAdServer(
        config={},
        principal=Principal(principal_id="p_1", name="Buyer", platform_mappings={}),
        tenant_id="tenant_1",
        order_name_template=None,
        tenant_ai_config=None,
    )
    # No seeded-delivery row to look up: the figures come from the simulation alone.
    adapter.tenant_id = None
    # The record of buys is one dict shared by every MockAdServer in the process. Each adapter
    # here gets its own, so a scenario neither leaks into another test nor is inherited from one.
    adapter._media_buys = {}
    if scenario is not None:
        adapter._media_buys[media_buy_id] = {"test_scenario": asdict(scenario)}
    return adapter


def _booked(flight_end: datetime = FLIGHT_END, media_buy_id: str = "mb_1") -> BookedBuy:
    return BookedBuy(
        media_buy_id=media_buy_id,
        flight_start=FLIGHT_START,
        flight_end=flight_end,
        status="active",
        last_changed_at=None,
        packages=(_cpm_package(budget=BUDGET),),
    )


def _report(adapter: MockAdServer, booked: BookedBuy, since: datetime, today: datetime):
    response = adapter.get_media_buy_delivery(
        booked.media_buy_id, ReportingPeriod(start=since, end=today), today, booked=booked
    )
    return response.totals.impressions, response.totals.spend, response.totals.clicks


#: How the window's start is chosen from the clock time of the read. "rolling" is the report's
#: default window, the last 30 days up to now, which starts inside this flight late in it.
WINDOW_STARTS = {
    "before the flight": lambda today: FLIGHT_START - timedelta(days=3, minutes=17),
    "at the flight start": lambda today: FLIGHT_START,
    "inside the flight": lambda today: FLIGHT_START + timedelta(days=4, minutes=23),
    "rolling, inside the flight": lambda today: today - timedelta(days=12),
}


@pytest.mark.parametrize("window_start", WINDOW_STARTS.values(), ids=WINDOW_STARTS.keys())
def test_reads_in_the_same_hour_report_the_same_numbers(window_start):
    adapter, booked = _adapter(), _booked()
    hour = datetime(2026, 3, 20, 14, tzinfo=UTC)

    readings = {
        minute: _report(
            adapter, booked, window_start(hour + timedelta(minutes=minute)), hour + timedelta(minutes=minute)
        )
        for minute in (0, 1, 17, 33, 59)
    }

    assert len(set(readings.values())) == 1, f"numbers moved within one hour: {readings}"


@pytest.mark.parametrize(
    "window_start",
    [WINDOW_STARTS[name] for name in ("before the flight", "at the flight start", "inside the flight")],
    ids=["before the flight", "at the flight start", "inside the flight"],
)
def test_a_window_with_a_fixed_start_never_falls_from_one_hour_to_the_next(window_start):
    adapter, booked = _adapter(), _booked()
    readings = [
        _report(adapter, booked, window_start(today), today)
        for today in (FLIGHT_START + timedelta(hours=hours, minutes=hours % 60) for hours in range(0, 24 * 32, 5))
    ]

    for earlier, later in zip(readings, readings[1:], strict=False):
        assert all(after >= before for before, after in zip(earlier, later, strict=True)), (earlier, later)


def test_adjacent_windows_inside_one_hour_add_up_to_that_hour():
    """Both ends of a window are taken to the hour, so no part of an hour is reported twice."""
    adapter, booked = _adapter(), _booked()
    today = datetime(2026, 3, 25, tzinfo=UTC)
    hour = datetime(2026, 3, 20, 10, tzinfo=UTC)
    half, end = hour + timedelta(minutes=30), hour + timedelta(hours=1)

    def window(start: datetime, stop: datetime) -> int:
        response = adapter.get_media_buy_delivery(
            booked.media_buy_id, ReportingPeriod(start=start, end=stop), today, booked=booked
        )
        return response.totals.impressions

    assert window(hour, end) > 0
    assert window(hour, half) + window(half, end) == window(hour, end)


# --- Test scenarios a buy can carry ([DELIVERY:profile], [DELIVERY%:N]) ---------------------

#: A flight of eight and a half days: its last half day is past the whole days the profiles count.
SHORT_FLIGHT_END = FLIGHT_START + timedelta(days=8, hours=12)

SCENARIOS = {
    "slow": ScenarioSpec(delivery_profile="slow"),
    "fast": ScenarioSpec(delivery_profile="fast"),
    "uneven": ScenarioSpec(delivery_profile="uneven"),
    "normal": ScenarioSpec(delivery_profile="normal"),
    "unknown profile": ScenarioSpec(delivery_profile="sideways"),
    "40 percent": ScenarioSpec(delivery_percentage=40.0),
    "150 percent": ScenarioSpec(delivery_percentage=150.0),
}


def _hourly_reports(scenario: ScenarioSpec, flight_end: datetime):
    """Cumulative figures read every hour from before the flight to a day after it."""
    adapter, booked = _adapter(scenario), _booked(flight_end)
    since = FLIGHT_START - timedelta(days=1)
    hours = int((flight_end - since).total_seconds() // 3600) + 48
    return [(_report(adapter, booked, since, since + timedelta(hours=hour))) for hour in range(hours)]


@pytest.mark.parametrize("scenario", SCENARIOS.values(), ids=SCENARIOS.keys())
@pytest.mark.parametrize("flight_end", [SHORT_FLIGHT_END, FLIGHT_END], ids=["8.5-day flight", "30-day flight"])
def test_a_scenario_never_overspends_and_its_delivery_never_falls(scenario, flight_end):
    readings = _hourly_reports(scenario, flight_end)

    for impressions, spend, clicks in readings:
        assert spend <= BUDGET, f"spent {spend} of a {BUDGET} budget"
        assert impressions >= 0 and clicks >= 0 and spend >= 0
    for earlier, later in zip(readings, readings[1:], strict=False):
        # The hour between two reads is itself a window: it never reports a negative figure.
        assert all(after >= before for before, after in zip(earlier, later, strict=True)), (earlier, later)


@pytest.mark.parametrize("scenario", SCENARIOS.values(), ids=SCENARIOS.keys())
def test_a_scenario_gives_the_same_answer_to_the_same_question(scenario):
    since, today = FLIGHT_START, FLIGHT_START + timedelta(days=9, hours=5)

    readings = {_report(_adapter(scenario), _booked(), since, today) for _ in range(5)}

    assert len(readings) == 1, f"the same read gave different numbers: {readings}"


def _cumulative_at(scenario: ScenarioSpec | None, fraction: float) -> int:
    today = FLIGHT_START + (FLIGHT_END - FLIGHT_START) * fraction
    return _report(_adapter(scenario), _booked(), FLIGHT_START, today)[0]


@pytest.mark.parametrize("fraction", [0.05, 0.1, 0.25, 0.5, 0.75])
def test_slow_delivers_less_than_even_pacing_and_fast_more(fraction):
    even = _cumulative_at(None, fraction)

    assert _cumulative_at(SCENARIOS["slow"], fraction) < even
    assert _cumulative_at(SCENARIOS["fast"], fraction) > even


def test_uneven_delivers_different_amounts_from_day_to_day():
    adapter, booked = _adapter(SCENARIOS["uneven"]), _booked()
    days = [FLIGHT_START + timedelta(days=day) for day in range(31)]
    daily = [_report(adapter, booked, start, end)[0] for start, end in zip(days, days[1:], strict=False)]

    assert min(daily) > 0
    assert max(daily) > 1.3 * min(daily), daily
