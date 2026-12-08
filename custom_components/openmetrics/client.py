"""Class for interacting with OpenMetrics."""

import asyncio
import copy
from collections.abc import Callable, Sequence
from datetime import timedelta
from http import HTTPStatus
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import CONTENT_TYPE_OPENMETRICS
from .metrics.data import MetadataData
from .metrics.processor import OpenMetricsProcessor


class RequestError(HomeAssistantError):
    """Error to indicate a client request error."""


class InvalidAuthError(HomeAssistantError):
    """Error to indicate there is invalid auth."""


class CannotConnectError(HomeAssistantError):
    """Error to indicate we cannot connect."""


class ClientError(HomeAssistantError):
    """Base class for client errors."""


class ClientClosedError(ClientError):
    """Error to indicate the client was closed (e.g. the entry was unloaded)."""


class OpenMetricsClient:
    """Class for interacting with OpenMetrics.

    Operation ownership: every operation (HTTP request plus processing) owns the
    client exclusively from admission until its executor job has finished.
    Operations are admitted one at a time in FIFO order on the event loop
    (``_admission``), so requests, samples and the stateful processing (rate
    trackers, previous samples) are strictly chronological and at most one
    executor job per client exists. Waiting callers hold no executor thread.

    An admitted operation runs as its own task and is shielded from caller
    cancellation: a cancelled caller does not abort it, the operation completes
    (including its updates of the rate state) and only then releases the client.
    Callers still waiting for admission can be cancelled without side effects.
    Closing cancels only a running HTTP request (no state is touched yet) and
    waits for a running executor job.

    The processor and all provider state belong to the running executor job.
    Configuration is owned by the event loop and handed to the job as an
    immutable snapshot when the operation is submitted. Results are copied in
    the worker, so no mutable object is shared with the processor.
    """

    def __init__(
        self,
        url: str,
        verify_ssl: bool,
        username=None,
        password=None,
        hass: HomeAssistant | None = None,
    ) -> None:
        """Initialize the OpenMetrics client."""
        self.url = url
        self.verify_ssl = verify_ssl
        self.username = username
        self.password = password
        self.processor = OpenMetricsProcessor()
        self._hass = hass
        self._closed = False
        self._admission = asyncio.Lock()
        self._operation_task: asyncio.Task | None = None
        self._request_task: asyncio.Future | None = None
        # Configuration changes not yet handed to a job (last value wins)
        self._config: dict[str, Any] = {}

    def _ensure_open(self) -> None:
        if self._closed:
            raise ClientClosedError("Client closed")

    async def _run(self, func: Callable[..., Any], *args: Any) -> Any:
        """Run a function in an executor thread."""
        if self._hass is not None:
            return await self._hass.async_add_executor_job(func, *args)
        return await asyncio.get_running_loop().run_in_executor(None, func, *args)

    async def _execute(
        self,
        work: Callable[[str, str | None, list[str]], Any],
        resources: Sequence[str] | Callable[[], Sequence[str]] = (),
    ) -> Any:
        """Request the data and process it in one exclusive operation."""
        self._ensure_open()
        await self._admission.acquire()
        try:
            self._ensure_open()
            task = asyncio.get_running_loop().create_task(
                self._operation(work, resources)
            )
        except BaseException:
            self._admission.release()
            raise
        self._operation_task = task
        task.add_done_callback(self._operation_finished)
        # The operation continues if the caller is cancelled
        return await asyncio.shield(task)

    def _operation_finished(self, task: asyncio.Task) -> None:
        if self._operation_task is task:
            self._operation_task = None
        self._admission.release()
        if not task.cancelled():
            # Mark the exception as retrieved if the caller is gone
            task.exception()

    async def _operation(
        self,
        work: Callable[[str, str | None, list[str]], Any],
        resources: Sequence[str] | Callable[[], Sequence[str]],
    ) -> Any:
        # The client may have been closed after admission, before the task started
        self._ensure_open()
        request = asyncio.ensure_future(self._async_request_data())
        self._request_task = request
        try:
            text, content_type = await request
        except asyncio.CancelledError:
            if self._closed:
                raise ClientClosedError("Client closed") from None
            raise
        finally:
            self._request_task = None
        self._ensure_open()
        # Snapshot of the loop-owned inputs at the boundary to the worker
        config, self._config = self._config, {}
        names = list(resources() if callable(resources) else resources)
        return await self._run(self._worker, config, work, text, content_type, names)

    def _worker(
        self,
        config: dict[str, Any],
        work: Callable[[str, str | None, list[str]], Any],
        text: str,
        content_type: str | None,
        resources: list[str],
    ) -> Any:
        """Run in the executor with exclusive ownership of the processor."""
        if "metrics" in config:
            self.processor.set_metrics(list(config["metrics"]))
        if "resources" in config:
            self.processor.set_resources(config["resources"])
        return work(text, content_type, resources)

    async def async_close(self) -> None:
        """Reject new operations and wait for a running executor job."""
        self._closed = True
        self._config = {}
        if self._request_task is not None:
            self._request_task.cancel()
        task = self._operation_task
        if task is not None:
            await asyncio.wait([task])

    async def _make_request(
        self,
        session: aiohttp.ClientSession,
        method: str,
        url: str,
        headers: dict | None = None,
        data: dict | None = None,
    ) -> aiohttp.ClientResponse:
        """Make an HTTP request."""
        return await session.request(
            method, url, headers=headers, data=data, ssl=self.verify_ssl
        )

    async def _async_request_data(self) -> tuple[str, str | None]:
        """Request data from metrics provider."""
        async with aiohttp.ClientSession() as session:
            # Define request headers
            headers = {"Accept": f"{CONTENT_TYPE_OPENMETRICS};charset=utf-8"}
            if self.username and self.password:
                auth = aiohttp.BasicAuth(self.username, self.password)
                headers["Authorization"] = auth.encode()
            # Make request
            try:
                response = await self._make_request(session, "GET", self.url, headers)
            except aiohttp.ClientConnectionError as e:
                raise CannotConnectError(str(e)) from e
            except aiohttp.ClientError as e:
                raise RequestError(str(e)) from e
            # Process response
            if response.status == HTTPStatus.OK.value:
                # Return response text and content type
                return (await response.text(), response.headers.get("Content-Type"))
            if response.status == HTTPStatus.UNAUTHORIZED.value:
                raise InvalidAuthError(f"Invalid auth for {self.url}")
            raise RequestError(
                f"Request failed with status code '{response.status}' and reason '{response.reason}'"
            )

    async def check_connection(self) -> bool:
        """Check connection to the metrics provider."""
        response_text, content_type = await self._async_request_data()
        if response_text and content_type:
            return True
        return False

    async def get_metadata(self) -> MetadataData:
        """Get metadata from a metrics provider."""
        return await self._execute(self._metadata_work)

    def _metadata_work(
        self, text: str, content_type: str | None, resources: list[str]
    ) -> MetadataData:
        families = self.processor.parse_data(text, content_type)
        # Copy: the provider keeps references to the extracted objects
        return copy.deepcopy(self.processor.extract_metadata(families))

    def set_metrics(self, metrics: list[str]) -> None:
        """Set the selected metrics (applied by the next operation)."""
        if not self._closed:
            self._config["metrics"] = tuple(metrics)

    def set_resources(self, selection: frozenset[str] | None) -> None:
        """Set the selected resources (applied by the next operation)."""
        if not self._closed:
            self._config["resources"] = (
                None if selection is None else frozenset(selection)
            )

    @staticmethod
    def _check_interval(update_interval: timedelta | None) -> int:
        if update_interval is None or update_interval.seconds <= 0:
            raise ValueError("Update interval must be positive")
        return update_interval.seconds

    async def get_metrics(self, resources: list[str]) -> dict:
        """Get metrics from a metrics provider."""
        return await self._execute(self._metrics_work, resources)

    def _metrics_work(
        self, text: str, content_type: str | None, resources: list[str]
    ) -> dict:
        families = self.processor.parse_data(text, content_type)
        return copy.deepcopy(self.processor.extract_metrics(families, resources))

    async def get_sensor_data(
        self,
        resources: Sequence[str] | Callable[[], Sequence[str]],
        update_interval: timedelta | None,
    ) -> dict:
        """Fetch, parse, extract and process the sensor data of one refresh."""
        seconds = self._check_interval(update_interval)

        def work(text: str, content_type: str | None, names: list[str]) -> dict:
            families = self.processor.parse_data(text, content_type)
            metrics = self.processor.extract_metrics(families, names)
            return copy.deepcopy(self.processor.process_metrics(metrics, seconds))

        return await self._execute(work, resources)
