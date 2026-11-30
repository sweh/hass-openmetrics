"""Simulations of windowed counter rates for infrequently collected counters.

Home Assistant polls every 10 s while Telegraf's exec inputs update their
counters only every 60 or 120 s and the exposition has no sample timestamps.
"""

import bisect
import random

import pytest

from custom_components.openmetrics.providers.telegraf_rates import (
    MAX_WINDOW_POINTS,
    RateTracker,
)

WINDOW = 300.0
GROUP = ("h", "unit", "a", "systemd_accounting")
NAME = "cpu"


def simulate(
    load,
    collected,
    total=3600,
    poll=10.0,
    collection_jitter=0.0,
    poll_jitter=0.0,
    seed=1,
    units=1,
):
    """Return (cumulative CPU seconds per second, [(poll time, counter value)])."""
    rnd = random.Random(seed)
    cumulative = [0.0]
    for second in range(total + 1):
        cumulative.append(cumulative[-1] + load(second))
    updates = []
    moment = rnd.uniform(0, collected)
    while moment < total + collected:
        updates.append(moment)
        moment += collected + rnd.uniform(-collection_jitter, collection_jitter)
    samples = []
    moment = 0.0
    while moment <= total:
        i = bisect.bisect_right(updates, moment) - 1
        value = 0.0
        if i >= 0:
            whole = int(updates[i])
            fraction = updates[i] - whole
            value = cumulative[whole] + load(whole) * fraction
        samples.append((moment, value))
        moment += poll + rnd.uniform(-poll_jitter, poll_jitter)
    return cumulative, samples


def two_polls(samples):
    """Rates of the previous implementation (rate between consecutive polls)."""
    tracker = RateTracker()
    rates = []
    for moment, value in samples:
        tracker.begin()
        rates.append(tracker.observe_group(GROUP, {NAME: value}, moment)[NAME].rate)
    return rates


def windowed(samples, window=WINDOW):
    """Return the windowed rate for every sample."""
    tracker = RateTracker()
    rates = []
    for moment, value in samples:
        tracker.begin()
        rates.append(
            tracker.observe_window(GROUP, {NAME: value}, moment, window)[NAME].rate
        )
    return rates


def steady(rate):
    """Return a constant load profile."""
    return lambda second: rate


def test_previous_two_poll_rate_alternates_between_zero_and_spikes():
    """Documents the defect: 60 s counters polled every 10 s."""
    _, samples = simulate(steady(0.5), collected=60)
    rates = [r for r in two_polls(samples) if r is not None]
    assert sum(r == 0 for r in rates) > len(rates) * 0.8
    assert max(rates) == pytest.approx(3.0, rel=0.05)  # six times the true rate
    _, samples = simulate(steady(0.5), collected=120)
    assert max(r for r in two_polls(samples) if r is not None) > 5.5


@pytest.mark.parametrize("collected", [60, 120])
def test_windowed_rate_of_a_steady_load(collected):
    """A steady load never overshoots and is at worst biased low by the lag.

    The newest change can lag the true counter by up to one collection
    interval, so the average oscillates between about 1 - collected / window
    and 1 times the true rate.
    """
    _, samples = simulate(steady(0.5), collected)
    rates = windowed(samples)
    first = next(i for i, r in enumerate(rates) if r is not None)
    assert samples[first][0] <= 2 * collected + 10
    known = [r for r in rates[first:] if r is not None]
    assert max(known) <= 0.5 * 1.05
    lower = 0.5 * (1 - (collected + 10) / WINDOW)
    assert all(
        r >= lower for (t, _), r in zip(samples, rates, strict=True) if r and t > WINDOW
    )


@pytest.mark.parametrize(
    ("collected", "collection_jitter", "poll_jitter"),
    [(60, 10, 2), (120, 30, 3), (60, 0, 4)],
)
def test_windowed_rate_tolerates_irregular_collection_and_polling(
    collected, collection_jitter, poll_jitter
):
    """Jitter adds only a few percent above the true rate."""
    _, samples = simulate(
        steady(0.5),
        collected,
        collection_jitter=collection_jitter,
        poll_jitter=poll_jitter,
    )
    known = [
        r
        for (t, _), r in zip(samples, windowed(samples), strict=True)
        if r is not None and t > WINDOW
    ]
    assert known
    assert max(known) < 0.5 * 1.1
    assert min(known) > 0.5 * (1 - (collected + collection_jitter + 20) / WINDOW)


def test_windowed_rate_of_very_low_load():
    """Very low loads keep their order of magnitude."""
    _, samples = simulate(steady(0.005), collected=60)
    known = [r for r in windowed(samples) if r is not None]
    assert all(0.005 * 0.5 <= r <= 0.005 * 1.01 for r in known)


def test_windowed_rate_of_a_genuinely_idle_unit():
    """No value for one window, then a real zero; never a made-up rate."""
    _, samples = simulate(steady(0.0), collected=60, total=900)
    rates = windowed(samples)
    for (moment, _), rate in zip(samples, rates, strict=True):
        assert rate is None if moment < WINDOW else rate == 0


def test_windowed_rate_of_intermittent_activity():
    """Bursts of 20 s every 100 s average to 0.16 CPUs without spikes."""
    _, samples = simulate(lambda s: 0.8 if s % 100 < 20 else 0.0, collected=60)
    known = [
        r for (t, _), r in zip(samples, windowed(samples), strict=True) if r and t > 600
    ]
    assert max(known) < 0.16 * 1.3
    assert min(known) > 0.16 * 0.4


def test_windowed_rate_when_a_unit_stops_consuming_cpu():
    """The rate fades out and no activity is reported for longer than a window."""
    _, samples = simulate(lambda s: 0.5 if s < 1800 else 0.0, collected=60)
    rates = windowed(samples)
    after = [
        (m, r) for (m, _), r in zip(samples, rates, strict=True) if m >= 1800 + 60 + 10
    ]
    values = [r for _, r in after]
    assert values == sorted(values, reverse=True)
    assert all(r <= 0.5 * 1.001 for r in values)
    assert all(r == 0 for m, r in after if m >= 1800 + WINDOW + 60 + 10)
    assert any(0 < r < 0.5 * 0.5 for _, r in after)


def test_windowed_rates_do_not_hold_the_rate_after_activity_stops():
    """Regression: the rate between two changes was held for a whole window.

    The counter rises by 30 CPU seconds at t=60 and t=120 and then stays
    unchanged (10 s polls). Holding 0.5 until t=420 integrated to 150 CPU
    seconds although the counter only rose by 60.
    """
    samples = [
        (t * 10.0, 0.0 if t < 6 else 30.0 if t < 12 else 60.0) for t in range(100)
    ]
    rates = windowed(samples)
    integral = sum(
        (r or 0) * (samples[i][0] - samples[i - 1][0]) for i, r in enumerate(rates) if i
    )
    assert integral < 60
    assert integral > 30
    by_time = {m: r for (m, _), r in zip(samples, rates, strict=True)}
    assert by_time[120.0] == pytest.approx(0.5)
    assert by_time[240.0] == pytest.approx(30 / 180)
    assert by_time[300.0] == pytest.approx(30 / 240)
    assert by_time[360.0] == pytest.approx(30 / 300)
    assert by_time[390.0] == pytest.approx(15 / 300)
    assert by_time[420.0] == 0


@pytest.mark.parametrize(("before", "after"), [(0.1, 0.9), (0.9, 0.1)])
def test_windowed_rate_follows_sudden_load_changes(before, after):
    """The new load is reached within a window and a collection interval."""
    _, samples = simulate(lambda s: before if s < 1800 else after, collected=60)
    rates = windowed(samples)
    low, high = min(before, after), max(before, after)
    for (moment, _), rate in zip(samples, rates, strict=True):
        if rate is None or moment < 400:
            continue
        assert low * 0.7 <= rate <= high * 1.001
        if 600 < moment < 1800:
            assert before * 0.75 <= rate <= before * 1.001
        if moment > 1800 + WINDOW + 60 + 10:
            assert after * 0.75 <= rate <= after * 1.001


def _integral(samples, rates):
    return sum(
        (rates[i] or 0) * (samples[i][0] - samples[i - 1][0])
        for i in range(1, len(samples))
    )


@pytest.mark.parametrize("collected", [60, 120])
def test_windowed_rates_conserve_cpu_time_of_a_changing_load(collected):
    """Integrating the rates recovers the CPU time of a long, changing load."""
    cumulative, samples = simulate(
        lambda s: 0.3 + 0.2 * ((s // 700) % 2) if s < 6600 else 0.0,
        collected,
        total=7200,
        collection_jitter=10,
        poll_jitter=2,
    )
    rates = windowed(samples)
    first = next(i for i, r in enumerate(rates) if r is not None)
    increase = samples[-1][1] - samples[first][1]
    # The end of the window lags the counter by half a collection interval
    # on average, which leaves the integral short by about collected / 600
    ratio = _integral(samples, rates) / increase
    assert 1 - collected / (2 * WINDOW) - 0.05 <= ratio <= 1.05


@pytest.mark.parametrize("collected", [60, 120])
@pytest.mark.parametrize(
    "load",
    [
        # isolated bursts after a long idle period
        lambda s: 0.5
        if s < 600
        else 0.8
        if 2000 <= s < 2060 or 3200 <= s < 3240
        else 0,
        # repeated intermittent activity with idle periods longer than the window
        lambda s: 0.5 if s < 600 else 0.8 if s % 800 < 90 else 0,
        # a long steady phase followed by a long idle period
        lambda s: 0.5 if s < 900 else 0.0,
    ],
    ids=["isolated-bursts", "repeated-intermittent", "stop-then-idle"],
)
def test_windowed_rates_conserve_cpu_time_of_bursts(load, collected):
    """The integral over bursts and idle periods stays within 30% of the CPU time.

    Rolling averages cannot be exact without source timestamps: the increase
    is placed by the observed changes, so the result is an approximation.
    """
    for seed in (1, 2, 3):
        _, samples = simulate(
            load, collected, total=5400, collection_jitter=collected // 6, seed=seed
        )
        rates = windowed(samples)
        first = next(i for i, r in enumerate(rates) if r is not None)
        increase = samples[-1][1] - samples[first][1]
        assert _integral(samples, rates) == pytest.approx(increase, rel=0.3)


def test_units_with_different_patterns_are_independent():
    """Units with different activity patterns do not influence each other."""
    tracker = RateTracker()
    _, busy = simulate(steady(0.8), 60, total=900)
    _, quiet = simulate(steady(0.01), 120, total=900, seed=2)
    _, idle = simulate(steady(0.0), 60, total=900, seed=3)
    results = {}
    for i in range(len(busy)):
        tracker.begin()
        for name, series in (("busy", busy), ("quiet", quiet), ("idle", idle)):
            _, value = series[i]
            results[name] = tracker.observe_window(
                (*GROUP[:2], name, GROUP[3]), {NAME: value}, busy[i][0], WINDOW
            )[NAME].rate
    assert 0.8 * 0.7 <= results["busy"] <= 0.8 * 1.001
    assert 0.01 * 0.5 <= results["quiet"] <= 0.01 * 1.001
    assert results["idle"] == 0


def test_first_burst_after_an_established_idle_baseline_is_reported():
    """Regression: a burst after a long idle start was never reported.

    The counter is 0 for 600 s, rises to 30 at t=600 and stays there.
    """
    samples = [(t * 10.0, 0.0 if t < 60 else 30.0) for t in range(120)]
    rates = windowed(samples)
    by_time = {m: r for (m, _), r in zip(samples, rates, strict=True)}
    assert by_time[290.0] is None
    assert by_time[300.0] == 0
    assert by_time[590.0] == 0
    assert by_time[600.0] == pytest.approx(30 / 300)
    assert by_time[890.0] == pytest.approx(30 / 300)
    assert by_time[900.0] == 0
    assert _integral(samples, rates) == pytest.approx(30, rel=0.02)


def test_first_change_without_an_idle_baseline_is_still_not_reported():
    """A counter of unknown age must not produce a startup spike."""
    samples = [(t * 10.0, 0.0 if t < 20 else 30.0) for t in range(60)]
    rates = windowed(samples)
    # Only a full idle window afterwards makes the unchanged counter a zero
    assert all(r is None for (m, _), r in zip(samples, rates, strict=True) if m < 500)


def _observe(tracker, moment, value, window=WINDOW):
    tracker.begin()
    return tracker.observe_window(GROUP, {NAME: value}, moment, window)[NAME]


def test_window_reset_and_invalid_samples_start_a_new_history():
    """Window reset and invalid samples start a new history."""
    tracker = RateTracker()
    _, samples = simulate(steady(0.5), 60, total=600)
    for moment, value in samples:
        last = _observe(tracker, moment, value).rate
    assert last == pytest.approx(0.5, rel=0.25)
    # A counter reset gives no rate and never a negative or inflated one
    assert _observe(tracker, 610, 5.0).rate is None
    assert _observe(tracker, 620, 5.0).rate is None
    assert _observe(tracker, 630, 35.0).rate is None
    assert _observe(tracker, 690, 65.0).rate == pytest.approx(30 / 60)
    # Invalid samples are neither zero nor a baseline
    assert _observe(tracker, 700, float("nan")).rate is None
    assert _observe(tracker, 710, 95.0).rate is None
    assert _observe(tracker, 770, 125.0).rate is None


def test_window_series_missing_from_a_poll_is_forgotten():
    """Window series missing from a poll is forgotten."""
    tracker = RateTracker()
    _, samples = simulate(steady(0.5), 60, total=600)
    for moment, value in samples[:40]:
        _observe(tracker, moment, value)
    tracker.begin()
    tracker.end(GROUP[:1])
    assert _observe(tracker, 410, samples[41][1]).rate is None


def test_window_history_is_bounded_by_time_and_count():
    """Window history is bounded by time and count."""
    tracker = RateTracker()
    # Counter changes at every poll for an hour at 10 s and again at 1 s polls
    for second in range(0, 3600, 10):
        _observe(tracker, float(second), second * 1.0)
    points = tracker._series[(*GROUP, NAME)].points  # noqa: SLF001
    assert len(points) <= WINDOW / 10 + 2
    for second in range(3600, 3900):
        rate = _observe(tracker, float(second), second * 1.0).rate
    assert len(points) <= MAX_WINDOW_POINTS
    assert rate == pytest.approx(1.0)


def test_window_requires_two_observed_changes():
    """The first value of a counter has an unknown age and is no baseline."""
    tracker = RateTracker()
    assert _observe(tracker, 0, 1000.0).rate is None
    assert _observe(tracker, 10, 1000.0).rate is None
    assert _observe(tracker, 20, 1600.0).rate is None
    assert _observe(tracker, 30, 1600.0).rate is None
    assert _observe(tracker, 80, 2200.0).rate == pytest.approx(600 / 60)
