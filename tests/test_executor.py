"""Tests for the processing of the refresh in an executor job."""

import asyncio
import contextlib
import threading
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.openmetrics.client import (
    CannotConnectError,
    ClientClosedError,
    OpenMetricsClient,
)
from custom_components.openmetrics.const import DOMAIN
from custom_components.openmetrics.coordinator import OpenMetricsDataUpdateCoordinator
from custom_components.openmetrics.metrics import filter as filter_module
from custom_components.openmetrics.metrics.filter import MetricFilter
from custom_components.openmetrics.metrics.processor import OpenMetricsProcessor

from .helpers import CONTENT_TYPE, FakeClock, load_fixture, set_value
from .test_integration import CLOCK, HOST, REQUEST, _entry
from .test_regression_providers import NODE_EXPORTER

INTERVAL = timedelta(seconds=10)
ORIGINAL_PARSE = OpenMetricsProcessor.parse_data


class Gate:
    """Block parse_data in the worker until released (deterministic sync)."""

    def __init__(self) -> None:
        """Create the gate."""
        self.started = threading.Event()
        self.release = threading.Event()
        self.threads: list[threading.Thread] = []
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self.blocking = True
        self._lock = threading.Lock()
        self.fn = lambda processor, text, content_type: self.parse(
            processor, text, content_type
        )

    def parse(self, processor, text, content_type):
        """Replace OpenMetricsProcessor.parse_data."""
        with self._lock:
            self.calls += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.threads.append(threading.current_thread())
        try:
            if self.blocking:
                self.started.set()
                assert self.release.wait(10)
            return ORIGINAL_PARSE(processor, text, content_type)
        finally:
            with self._lock:
                self.active -= 1


async def _wait(hass: HomeAssistant, event: threading.Event) -> None:
    assert await hass.async_add_executor_job(event.wait, 10)


def _client(hass: HomeAssistant) -> OpenMetricsClient:
    return OpenMetricsClient(f"http://{HOST}/metrics", False, None, None, hass)


async def _data(client: OpenMetricsClient, text: str) -> dict:
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        return await client.get_sensor_data(["sweh00"], INTERVAL)


async def test_processing_runs_outside_the_event_loop(hass: HomeAssistant):
    """Parsing, extraction and calculation run in an executor thread."""
    text = load_fixture("telegraf_sweh00.prom")
    gate = Gate()
    gate.blocking = False
    seen: dict[str, threading.Thread] = {}
    original = OpenMetricsProcessor.process_metrics

    def process(processor, metrics, interval):
        seen["process"] = threading.current_thread()
        return original(processor, metrics, interval)

    with (
        patch.object(OpenMetricsProcessor, "parse_data", gate.fn),
        patch.object(OpenMetricsProcessor, "process_metrics", process),
    ):
        client = _client(hass)
        await hass.async_add_executor_job(
            lambda: None
        )  # make sure the executor is running
        with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
            await client.get_metadata()
            await client.get_sensor_data(["sweh00"], INTERVAL)
    loop_thread = threading.main_thread()
    assert gate.calls == 2
    assert all(thread is not loop_thread for thread in gate.threads)
    assert seen["process"] is not loop_thread


async def test_event_loop_stays_responsive_during_processing(hass: HomeAssistant):
    """The loop keeps running while a worker is busy with a large payload."""
    text = load_fixture("telegraf_extended.prom")
    gate = Gate()
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            await asyncio.sleep(0)
            ticks += 1

    with patch.object(OpenMetricsProcessor, "parse_data", gate.fn):
        client = _client(hass)
        task = asyncio.create_task(_data(client, text))
        await _wait(hass, gate.started)
        tick_task = asyncio.create_task(ticker())
        before = ticks
        for _ in range(50):
            await asyncio.sleep(0)
        assert ticks - before >= 25
        assert not task.done()
        gate.release.set()
        await task
        tick_task.cancel()


async def test_results_equal_synchronous_processing_and_keep_rate_state(
    hass: HomeAssistant,
):
    """Executor results equal direct calls; rates persist across refreshes."""
    text = load_fixture("telegraf_sweh00.prom")
    later = set_value(
        text, 'net_bytes_recv{host="sweh00",interface="wg-home"', "1.74172948e+08"
    )
    clock_sync, clock_exec = FakeClock(), FakeClock()
    direct = OpenMetricsProcessor()
    families = direct.parse_data(text, CONTENT_TYPE)
    metadata = direct.extract_metadata(families)
    direct.set_metrics(list(metadata.available_metrics))
    expected = []
    for payload, step in ((text, 0), (later, 5), (later, 5)):
        clock_sync.now += step
        with patch(CLOCK, clock_sync):
            parsed = direct.parse_data(payload, CONTENT_TYPE)
            metrics = direct.extract_metrics(parsed, [])
            expected.append(direct.process_metrics(metrics, 10))

    client = _client(hass)
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        await client.get_metadata()
    client.set_metrics(list(metadata.available_metrics))
    actual = []
    for payload, step in ((text, 0), (later, 5), (later, 5)):
        clock_exec.now += step
        with patch(CLOCK, clock_exec):
            actual.append(await _data(client, payload))
    assert actual == expected
    # Counter based values change with the elapsed time between refreshes
    assert actual[0] != actual[1]


async def test_generic_provider_still_works(hass: HomeAssistant):
    """Non-Telegraf providers are processed in the executor as well."""
    text = NODE_EXPORTER % {"idle": 100, "rx": 1000}
    client = _client(hass)
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        metadata = await client.get_metadata()
    assert "nas" in metadata.resources
    client.set_metrics(list(metadata.available_metrics))
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        data = await client.get_sensor_data(["nas"], INTERVAL)
    assert data["nas"]["memory_usage_pct"] == 25.0


async def test_resource_discovery_with_changing_payload(hass: HomeAssistant):
    """A new resource shows up in the metadata of a later request."""
    first = load_fixture("telegraf_sweh00.prom")
    both = first + "\n" + load_fixture("telegraf_multi_host.prom")
    client = _client(hass)
    with patch(REQUEST, return_value=(first, CONTENT_TYPE)):
        before = set((await client.get_metadata()).resources)
    with patch(REQUEST, return_value=(both, CONTENT_TYPE)):
        after = set((await client.get_metadata()).resources)
    assert before < after


class Http:
    """Fake HTTP layer: each request waits for an explicit response."""

    def __init__(self) -> None:
        """Create the fake."""
        self.calls = 0
        self.futures: list[asyncio.Future] = []
        self.active = 0
        self.max_active = 0

    async def __call__(self):
        """Replace OpenMetricsClient._async_request_data."""
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        future = asyncio.get_running_loop().create_future()
        self.futures.append(future)
        try:
            return await future
        finally:
            self.active -= 1

    def answer(self, index: int, text: str) -> None:
        """Deliver the response of one request."""
        self.futures[index].set_result((text, CONTENT_TYPE))


async def _spin(count: int = 20) -> None:
    for _ in range(count):
        await asyncio.sleep(0)


def _counter(text: str, value: float) -> str:
    return set_value(
        text, 'net_bytes_recv{host="sweh00",interface="wg-home"', repr(value)
    )


async def _prepared_client(hass: HomeAssistant, text: str) -> OpenMetricsClient:
    client = _client(hass)
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        metadata = await client.get_metadata()
    client.set_metrics(list(metadata.available_metrics))
    return client


KEY = "network_receive_bytes_wg-home"


async def test_requests_and_processing_are_chronological(hass: HomeAssistant):
    """A slow first response cannot be processed after a later request."""
    text = load_fixture("telegraf_sweh00.prom")
    clock = FakeClock()
    client = await _prepared_client(hass, text)
    http = Http()
    with patch(REQUEST, http), patch(CLOCK, clock):
        first = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        second = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        third = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        await _spin()
        # Only the first operation owns the client; no later request started
        assert http.calls == 1
        http.answer(0, _counter(text, 1000.0))
        assert KEY not in (await first)["sweh00"]
        await _spin()
        assert http.calls == 2
        clock.now += 5
        http.answer(1, _counter(text, 1500.0))
        # 500 bytes in 5 s
        assert (await second)["sweh00"][KEY] == 100.0
        await _spin()
        assert http.calls == 3
        clock.now += 10
        http.answer(2, _counter(text, 4500.0))
        # 3000 bytes in 10 s
        assert (await third)["sweh00"][KEY] == 300.0
    assert http.max_active == 1


async def test_at_most_one_executor_job_and_no_waiting_threads(hass: HomeAssistant):
    """Waiting callers hold no executor thread."""
    text = load_fixture("telegraf_sweh00.prom")
    client = await _prepared_client(hass, text)
    gate = Gate()
    submitted = 0
    original = client._run  # noqa: SLF001

    async def run(func, *args):
        nonlocal submitted
        submitted += 1
        return await original(func, *args)

    with (
        patch.object(OpenMetricsProcessor, "parse_data", gate.fn),
        patch.object(client, "_run", run),
        patch(REQUEST, return_value=(text, CONTENT_TYPE)),
    ):
        tasks = [
            asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
            for _ in range(6)
        ]
        await _wait(hass, gate.started)
        await _spin()
        assert submitted == 1
        gate.blocking = False
        gate.release.set()
        await asyncio.gather(*tasks)
    assert submitted == 6
    assert gate.max_active == 1


async def test_cancelled_running_operation_completes_and_updates_state(
    hass: HomeAssistant,
):
    """A cancelled caller keeps the client until its worker finished."""
    text = load_fixture("telegraf_sweh00.prom")
    client = await _prepared_client(hass, text)
    gate = Gate()
    with (
        patch.object(OpenMetricsProcessor, "parse_data", gate.fn),
        patch(CLOCK, lambda: gate.calls * 5.0),
        patch(REQUEST, return_value=(_counter(text, 1000.0), CONTENT_TYPE)),
    ):
        first = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        await _wait(hass, gate.started)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        gate.blocking = False
        with patch(REQUEST, return_value=(_counter(text, 1500.0), CONTENT_TYPE)):
            second = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
            await _spin()
            # The worker of the cancelled caller still runs
            assert gate.calls == 1 and not second.done()
            gate.release.set()
            result = await second
    # The cancelled operation's counter was recorded: a rate exists
    assert result["sweh00"][KEY] == 100.0
    assert gate.max_active == 1


async def test_cancel_while_waiting_for_admission(hass: HomeAssistant):
    """A waiting caller can be cancelled without side effects."""
    text = load_fixture("telegraf_sweh00.prom")
    client = await _prepared_client(hass, text)
    http = Http()
    with patch(REQUEST, http):
        first = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        waiting = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        await _spin()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        http.answer(0, text)
        await first
        await _spin()
        assert http.calls == 1
        third = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        await _spin()
        http.answer(1, text)
        await third
    assert http.calls == 2


async def test_repeated_cancellations_do_not_accumulate_jobs(hass: HomeAssistant):
    """Cancelled callers never add executor jobs or tasks."""
    text = load_fixture("telegraf_sweh00.prom")
    client = await _prepared_client(hass, text)
    gate = Gate()
    tasks_before = len(asyncio.all_tasks())
    with (
        patch.object(OpenMetricsProcessor, "parse_data", gate.fn),
        patch(REQUEST, return_value=(text, CONTENT_TYPE)),
    ):
        running = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        await _wait(hass, gate.started)
        for _ in range(25):
            caller = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
            await _spin(2)
            caller.cancel()
            with pytest.raises(asyncio.CancelledError):
                await caller
        await _spin()
        assert len(asyncio.all_tasks()) <= tasks_before + 2
        gate.blocking = False
        gate.release.set()
        await running
    assert gate.calls == 1


async def test_cancel_during_http_completes_operation_in_order(hass: HomeAssistant):
    """A cancelled caller's HTTP request still finishes before the next one."""
    text = load_fixture("telegraf_sweh00.prom")
    clock = FakeClock()
    client = await _prepared_client(hass, text)
    http = Http()
    with patch(REQUEST, http), patch(CLOCK, clock):
        first = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        await _spin()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        await _spin()
        assert http.calls == 1
        http.answer(0, _counter(text, 1000.0))
        await _spin()
        assert http.calls == 2
        clock.now += 5
        http.answer(1, _counter(text, 1500.0))
        assert (await second)["sweh00"][KEY] == 100.0


async def test_configuration_changes_use_snapshots(hass: HomeAssistant):
    """Last value wins, nothing is lost and callers' lists are copied."""
    text = load_fixture("telegraf_sweh00.prom")
    gate = Gate()
    applied: list[tuple[tuple, bool]] = []
    original = OpenMetricsProcessor.set_metrics
    original_resources = OpenMetricsProcessor.set_resources
    resources: list = []

    def set_metrics(processor, metrics):
        applied.append((tuple(metrics), gate.active > 0))
        return original(processor, metrics)

    def set_resources(processor, selection):
        resources.append(selection)
        return original_resources(processor, selection)

    with (
        patch.object(OpenMetricsProcessor, "parse_data", gate.fn),
        patch.object(OpenMetricsProcessor, "set_metrics", set_metrics),
        patch.object(OpenMetricsProcessor, "set_resources", set_resources),
    ):
        client = _client(hass)
        job = asyncio.create_task(_data(client, text))
        await _wait(hass, gate.started)
        metrics = ["a"]
        selection = {"x"}
        client.set_metrics(metrics)
        client.set_resources(selection)
        metrics.append("mutated")
        selection.add("mutated")
        client.set_metrics([*metrics[:1], "b"])
        assert applied == [] and resources == []
        gate.release.set()
        await job
        gate.blocking = False
        await _data(client, text)
        await _data(client, text)
    assert applied == [(("a", "b"), False)]
    assert resources == [frozenset({"x"})]


async def test_filters_shared_between_clients(hass: HomeAssistant):
    """Several clients process in parallel with shared class-level filters."""
    text = load_fixture("telegraf_extended.prom")
    clients = [await _prepared_client(hass, text) for _ in range(4)]

    def stable(data: dict) -> dict:
        # Ages depend on the wall clock
        return {k: v for k, v in data["sweh00"].items() if "_age_" not in k}

    reference = stable(await _data(await _prepared_client(hass, text), text))
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        results = await asyncio.gather(
            *(c.get_sensor_data(["sweh00"], INTERVAL) for c in clients)
        )
    assert all(stable(result) == reference for result in results)


async def test_metadata_is_not_shared_with_provider_state(hass: HomeAssistant):
    """Returned metadata is a copy of what the provider keeps."""
    text = load_fixture("telegraf_sweh00.prom")
    client = _client(hass)
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        first = await client.get_metadata()
        first.available_metrics.append("junk")
        second = await client.get_metadata()
    assert "junk" not in second.available_metrics


async def test_closed_client_rejects_before_http(hass: HomeAssistant):
    """No request is made once closed; closing is idempotent."""
    text = load_fixture("telegraf_sweh00.prom")
    client = await _prepared_client(hass, text)
    http = Http()
    with patch(REQUEST, http):
        pending = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        waiting = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        await _spin()
        await client.async_close()
        await client.async_close()
        with pytest.raises(ClientClosedError):
            await pending
        with pytest.raises(ClientClosedError):
            await waiting
        with pytest.raises(ClientClosedError):
            await client.get_sensor_data(["sweh00"], INTERVAL)
    assert http.calls == 1


async def test_executor_exception_is_reported_and_state_recovers(
    hass: HomeAssistant,
):
    """Worker errors become UpdateFailed and do not poison the client."""
    text = load_fixture("telegraf_sweh00.prom")
    client = _client(hass)
    coordinator = OpenMetricsDataUpdateCoordinator(hass, client, {"sweh00": None}, 10)
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        await client.get_metadata()
    with (
        patch(REQUEST, return_value=(text, CONTENT_TYPE)),
        patch.object(OpenMetricsProcessor, "parse_data", side_effect=RuntimeError("x")),
        pytest.raises(UpdateFailed, match="Unexpected error: x"),
    ):
        await coordinator._async_update_data()  # noqa: SLF001
    with (
        patch(REQUEST, return_value=(text, CONTENT_TYPE)),
        patch.object(OpenMetricsProcessor, "parse_data", side_effect=ValueError("bad")),
        pytest.raises(UpdateFailed, match="Value error: bad"),
    ):
        await coordinator._async_update_data()  # noqa: SLF001
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        assert await coordinator._async_update_data()  # noqa: SLF001


async def test_obsolete_results_are_not_published(hass: HomeAssistant):
    """A result finishing after a newer refresh does not replace newer data."""
    client = _client(hass)
    coordinator = OpenMetricsDataUpdateCoordinator(hass, client, {}, 10)
    futures = [asyncio.get_running_loop().create_future() for _ in range(2)]

    async def fake(resources, interval):
        return await futures.pop(0)

    first_future, second_future = futures
    with patch.object(client, "get_sensor_data", fake):
        first = asyncio.create_task(coordinator._async_update_data())  # noqa: SLF001
        await asyncio.sleep(0)
        second = asyncio.create_task(coordinator._async_update_data())  # noqa: SLF001
        await asyncio.sleep(0)
        second_future.set_result({"new": 1})
        assert await second == {"new": 1}
        coordinator.data = {"new": 1}
        first_future.set_result({"old": 1})
        assert await first == {"new": 1}


async def _setup(hass: HomeAssistant, text: str):
    entry = _entry(["cpu_usage_pct"], ["sweh00"])
    entry.add_to_hass(hass)
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    return entry, hass.data[DOMAIN][entry.entry_id]["coordinator"]


async def test_unload_during_worker_waits_and_publishes_nothing(hass: HomeAssistant):
    """The real unload path waits for a running job and drops its result."""
    text = load_fixture("telegraf_sweh00.prom")
    entry, coordinator = await _setup(hass, text)
    published = coordinator.data
    gate = Gate()
    with (
        patch.object(OpenMetricsProcessor, "parse_data", gate.fn),
        patch(REQUEST, return_value=(text, CONTENT_TYPE)),
    ):
        refresh = asyncio.create_task(coordinator.async_refresh())
        await _wait(hass, gate.started)
        unload = asyncio.create_task(hass.config_entries.async_unload(entry.entry_id))
        await _spin()
        assert not unload.done()
        gate.release.set()
        assert await unload
        await refresh
    assert coordinator.data is published
    with pytest.raises(ClientClosedError):
        await coordinator._client.get_sensor_data([], INTERVAL)  # noqa: SLF001


async def test_unload_during_http_cancels_request(hass: HomeAssistant):
    """Unload while the HTTP request is pending aborts it without processing."""
    text = load_fixture("telegraf_sweh00.prom")
    entry, coordinator = await _setup(hass, text)
    published = coordinator.data
    http = Http()
    gate = Gate()
    gate.blocking = False
    with (
        patch(REQUEST, http),
        patch.object(OpenMetricsProcessor, "parse_data", gate.fn),
    ):
        refresh = asyncio.create_task(coordinator.async_refresh())
        await _spin()
        assert http.calls == 1
        assert await hass.config_entries.async_unload(entry.entry_id)
        await refresh
        await _spin()
        # A queued refresh after unload does not even start a request
        await coordinator.async_refresh()
    assert http.calls == 1
    assert gate.calls == 0
    assert http.active == 0
    assert coordinator.data is published


async def test_reload_while_old_operation_finishes(hass: HomeAssistant):
    """A reload waits for the old job; the new entry owns fresh state."""
    text = load_fixture("telegraf_sweh00.prom")
    entry, old = await _setup(hass, text)
    old_client = old._client  # noqa: SLF001
    gate = Gate()
    with (
        patch.object(OpenMetricsProcessor, "parse_data", gate.fn),
        patch(REQUEST, return_value=(text, CONTENT_TYPE)),
    ):
        stale = asyncio.create_task(old.async_refresh())
        await _wait(hass, gate.started)
        reload = asyncio.create_task(hass.config_entries.async_reload(entry.entry_id))
        await _spin()
        assert not reload.done()
        gate.blocking = False
        gate.release.set()
        assert await reload
        await stale
        await hass.async_block_till_done(wait_background_tasks=True)
    new = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    assert new is not old
    assert new._client is not old_client  # noqa: SLF001
    assert new.last_update_success
    assert new.data["sweh00"]["cpu_usage_pct"]
    assert old_client._closed  # noqa: SLF001


async def test_obsolete_operation_does_not_change_availability(hass: HomeAssistant):
    """A failure of an operation that was closed does not mark data unavailable."""
    text = load_fixture("telegraf_sweh00.prom")
    entry, coordinator = await _setup(hass, text)
    http = Http()
    with patch(REQUEST, http):
        refresh = asyncio.create_task(coordinator.async_refresh())
        await _spin()
        await coordinator.async_shutdown()
        await coordinator.async_shutdown()
        await refresh
    assert coordinator.last_update_success
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_failed_setup_closes_client(hass: HomeAssistant):
    """A failing setup leaves no entry data and closes the client."""
    entry = _entry(["cpu_usage_pct"], ["sweh00"])
    entry.add_to_hass(hass)
    closed = []
    original = OpenMetricsClient.async_close

    async def close(client):
        closed.append(client)
        await original(client)

    with (
        patch(REQUEST, side_effect=CannotConnectError("down")),
        patch.object(OpenMetricsClient, "async_close", close),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
    assert len(closed) == 1
    assert entry.entry_id not in hass.data.get(DOMAIN, {})


async def test_filter_cache_is_bounded_under_concurrent_access(monkeypatch):
    """Threads sharing one filter keep the cache bounded and results correct."""
    monkeypatch.setattr(filter_module, "MAX_CACHED_NAMES", 50)
    metric_filter = MetricFilter(metric_key="^cpu_")
    errors: list[str] = []
    barrier = threading.Barrier(8)

    def work(index: int) -> None:
        barrier.wait()
        for number in range(2000):
            name = f"{'cpu' if number % 2 else 'mem'}_{index}_{number}"
            if metric_filter.matches_metric(name) != name.startswith("cpu_"):
                errors.append(name)
            if len(metric_filter._name_matches) > 50:  # noqa: SLF001
                errors.append("unbounded")

    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors


async def test_operation_started_after_close_issues_no_request(hass: HomeAssistant):
    """Closing between admission and the start of the operation sends nothing."""
    text = load_fixture("telegraf_sweh00.prom")
    client = await _prepared_client(hass, text)
    http = Http()
    with patch(REQUEST, http):
        caller = asyncio.create_task(client.get_sensor_data(["sweh00"], INTERVAL))
        # Admission and task creation take place; the operation has not started
        while client._operation_task is None:  # noqa: SLF001
            await asyncio.sleep(0)
        assert client._request_task is None  # noqa: SLF001
        await client.async_close()
        with pytest.raises(ClientClosedError):
            await caller
    assert http.calls == 0


@pytest.mark.parametrize("failed_before", [False, True])
async def test_refresh_after_shutdown_leaves_coordinator_untouched(
    hass: HomeAssistant, failed_before: bool
):
    """A refresh finishing after shutdown changes nothing and notifies nobody."""
    text = load_fixture("telegraf_sweh00.prom")
    entry, coordinator = await _setup(hass, text)
    if failed_before:
        with patch(REQUEST, side_effect=CannotConnectError("down")):
            await coordinator.async_refresh()
        assert not coordinator.last_update_success
    data = coordinator.data
    success = coordinator.last_update_success
    exception = coordinator.last_exception
    notifications = []
    coordinator.async_add_listener(lambda: notifications.append(1))
    gate = Gate()
    with (
        patch.object(OpenMetricsProcessor, "parse_data", gate.fn),
        patch(REQUEST, return_value=(text, CONTENT_TYPE)),
    ):
        refresh = asyncio.create_task(coordinator.async_refresh())
        await _wait(hass, gate.started)
        shutdown = asyncio.create_task(coordinator.async_shutdown())
        await _spin()
        assert not shutdown.done()
        gate.release.set()
        await shutdown
        await refresh
    assert coordinator.data is data
    assert coordinator.last_update_success is success
    assert coordinator.last_exception is exception
    assert notifications == []
    assert coordinator._unsub_refresh is None  # noqa: SLF001
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_cancelled_during_initial_refresh_cleans_up(hass: HomeAssistant):
    """Cancelling the initial refresh closes client, platforms and entry data."""
    text = load_fixture("telegraf_sweh00.prom")
    entry = _entry(["cpu_usage_pct"], ["sweh00"])
    entry.add_to_hass(hass)
    closed: list[OpenMetricsClient] = []
    original = OpenMetricsClient.async_close

    async def close(client):
        closed.append(client)
        await original(client)

    calls = 0

    async def request(client):
        nonlocal calls
        calls += 1
        if calls == 1:
            return text, CONTENT_TYPE
        await asyncio.Event().wait()

    with (
        patch(REQUEST, request),
        patch.object(OpenMetricsClient, "async_close", close),
    ):
        setup = asyncio.create_task(hass.config_entries.async_setup(entry.entry_id))
        while calls < 2:
            await asyncio.sleep(0)
        setup.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await setup
    # Closing is idempotent, the coordinator and the cleanup both close
    assert len({id(client) for client in closed}) == 1
    assert closed[0]._closed  # noqa: SLF001
    assert entry.entry_id not in hass.data.get(DOMAIN, {})
