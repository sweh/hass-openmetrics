"""Counter handling for the Telegraf provider.

Rates are calculated from the difference of two cumulative values divided by
the monotonic time between the two observations. Counters are observed per
*group* (all counters of one disk, unit, ...). Restarts of the host, unit or
instance drop the whole group. Counters which are combined by one calculation
(latency = time / operations, share of hits in hits + misses) are *linked*: a
reset, an invalid or a first sample (also after being missing) of any member re-baselines all members at
the same moment, so derived values never combine different intervals. Counters
which are not linked stay independent. An unchanged counter is a genuine zero: Home Assistant cannot
reliably distinguish a cached sample of Telegraf's Prometheus output from
inactivity, since neither source timestamps nor collection intervals are
exposed. A rate is therefore never held, and a cached sample may cause a rate
of zero followed by one averaged over a single polling interval.

Counters which Telegraf refreshes much less often than Home Assistant polls
(e.g. systemd accounting; collection intervals are configurable and differ
between installations) use ``observe_window`` instead. Only the points at
which the value changed are kept, for one time window and at most
``MAX_WINDOW_POINTS``. The result is an approximate rolling average: the
counter increase within the window divided by the elapsed time, where
unchanged polls count as elapsed time. Without source timestamps it is an
estimate, not a measurement.
"""

import math
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

# Shorter intervals between two measurements are not suitable to calculate rates
MIN_ELAPSED_SECONDS = 0.1
# Upper limit of the change points kept per windowed counter
MAX_WINDOW_POINTS = 64
# Values at or above this limit are no real counters (unset uint64 properties)
MAX_VALID_VALUE = 2.0**63


def number(value: Any) -> float | None:
    """Return value as finite float or None if it is not a valid number."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def non_negative(value: Any) -> float | None:
    """Return value as finite non-negative float or None."""
    result = number(value)
    return result if result is not None and 0 <= result < MAX_VALID_VALUE else None


@dataclass
class Observation:
    """Result of the observation of a single counter."""

    rate: float | None = None
    delta: float | None = None


@dataclass
class _Window:
    """Change points of a counter that is observed over a time window."""

    last: float
    since: float
    points: deque = field(default_factory=deque)


@dataclass
class _Series:
    value: float
    time: float
    result: Observation


class RateTracker:
    """Calculate reset-aware rates from cumulative counters."""

    def __init__(self) -> None:
        """Initialize the tracker."""
        self._series: dict[tuple, _Series | _Window] = {}
        self._seen: set[tuple] = set()

    def begin(self) -> None:
        """Start a new polling cycle."""
        self._seen = set()

    def end(self, scope: tuple) -> None:
        """Forget series starting with scope that were not observed."""
        size = len(scope)
        for key in [k for k in self._series if k[:size] == scope]:
            if key not in self._seen:
                del self._series[key]

    def keep_hosts(self, hosts: set[str]) -> None:
        """Forget everything of hosts which are not in ``hosts``."""
        for key in [k for k in self._series if k[0] not in hosts]:
            del self._series[key]

    def keep_collections(self, collections: set[str]) -> None:
        """Forget series whose collection (fourth key element) is not listed."""
        for key in [k for k in self._series if k[3] not in collections]:
            del self._series[key]

    def reset(self, prefix: tuple) -> None:
        """Drop all baselines whose key starts with prefix (restart or reboot)."""
        size = len(prefix)
        for key in [k for k in self._series if k[:size] == prefix]:
            del self._series[key]

    def observe_window(
        self, group: tuple, values: dict[str, Any], now: float, window: float
    ) -> dict[str, Observation]:
        """Observe counters that are updated less often than they are polled.

        Without source timestamps an unchanged value is either a cached sample
        or no activity, so the result is an approximate rolling average: the
        counter increase over the last ``window`` seconds divided by the
        elapsed time. Only the points at which the value changed are kept;
        between two of them closer than ``window`` the counter is assumed to
        grow linearly, which interpolates its value at the window start. After
        a longer pause the increase is attributed to the change itself, so an
        isolated burst is not spread over the idle time before it. Unchanged observations
        count as elapsed time, so the average fades out after activity stops
        and never reports the same increase for longer than one window. While
        the history is shorter than the window the average starts at the
        oldest observed change. A first change needs no second one if the counter
        was observed unchanged for a whole window before: the idle value is then
        the baseline. The newest value can lag the true counter by
        up to one collection interval, so the result is biased low and
        oscillates for steady loads. Until two changes have been seen there is
        no rate. Resets and invalid samples start a new history. At most
        ``MAX_WINDOW_POINTS`` changes are kept per counter.
        """
        results: dict[str, Observation] = {}
        for name, raw in values.items():
            key = (*group, name)
            value = non_negative(raw)
            if value is None:
                self._series.pop(key, None)
                results[name] = Observation()
                continue
            self._seen.add(key)
            state = self._series.get(key)
            if not isinstance(state, _Window) or value < state.last:
                self._series[key] = _Window(value, now)
                results[name] = Observation()
                continue
            points = state.points
            if value != state.last:
                if not points and now - state.since >= window:
                    # Unchanged for a whole window: the idle value is a baseline
                    points.append((state.since, state.last))
                points.append((now, value))
                state.last = value
            while len(points) > MAX_WINDOW_POINTS or (
                len(points) > 1 and points[1][0] <= now - window
            ):
                points.popleft()
            start = now - window
            if (points[-1][0] if points else state.since) <= start:
                results[name] = Observation(rate=0.0, delta=0.0)
            elif len(points) > 1:
                (t0, v0), (t1, v1) = points[0], points[1]
                if t0 <= start:
                    if t1 - t0 <= window:
                        v0 += (v1 - v0) * (start - t0) / (t1 - t0)
                    t0 = start
                increase = state.last - v0
                if now - t0 >= MIN_ELAPSED_SECONDS:
                    results[name] = Observation(
                        rate=increase / (now - t0), delta=increase
                    )
                else:
                    results[name] = Observation()
            else:
                results[name] = Observation()
        return results

    def observe_group(
        self,
        group: tuple,
        values: dict[str, Any],
        now: float,
        linked: Iterable[tuple[str, ...]] = (),
    ) -> dict[str, Observation]:
        """Observe the counters of one group and return their observations.

        ``values`` maps a series name to its raw value. Series are stored below
        the group key, so ``reset`` and ``end`` work with group key prefixes.
        ``linked`` lists sets of series which are used together; if any member
        has no usable rate because of a reset, an invalid or a first sample
        (a member that was missing is first again when it returns), all members start a new baseline.
        """
        results: dict[str, Observation] = {}
        fresh: set[str] = set()
        for name, raw in values.items():
            key = (*group, name)
            value = non_negative(raw)
            if value is None:
                # Invalid samples are neither zero nor a baseline
                self._series.pop(key, None)
                results[name] = Observation()
                fresh.add(name)
                continue
            self._seen.add(key)
            series = self._series.get(key)
            if series is None or value < series.value:
                # First sample or counter reset: new baseline, no rate
                self._series[key] = _Series(value, now, Observation())
                results[name] = Observation()
                fresh.add(name)
                continue
            elapsed = now - series.time
            if elapsed < MIN_ELAPSED_SECONDS:
                # Keep the older baseline to measure over a valid interval
                results[name] = series.result
                continue
            delta = value - series.value
            result = Observation(rate=delta / elapsed, delta=delta)
            self._series[key] = _Series(value, now, result)
            results[name] = result
        for members in linked:
            if not fresh.intersection(members):
                continue
            for name in members:
                value = non_negative(values.get(name))
                if value is not None:
                    self._series[(*group, name)] = _Series(value, now, Observation())
                    results[name] = Observation()
        return results
