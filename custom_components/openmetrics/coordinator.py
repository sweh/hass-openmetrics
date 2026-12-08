"""Coordinator for OpenMetrics."""

import logging
from datetime import timedelta

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from custom_components.openmetrics.metrics.data import ResourceInfoData

from .client import (
    CannotConnectError,
    ClientError,
    InvalidAuthError,
    OpenMetricsClient,
    RequestError,
)
from .const import (
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class OpenMetricsDataUpdateCoordinator(DataUpdateCoordinator):
    """Define an object to manage OpenMetrics data update coordination."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: OpenMetricsClient,
        resources: dict[str, ResourceInfoData],
        update_interval: int,
    ) -> None:
        """Initialize the data update coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=update_interval),
        )
        self._client = client
        self.resources = resources
        self.network_interfaces = None
        # Selected resources of high-cardinality scopes (None: default policy)
        self.selected_resources: frozenset[str] | None = None
        self._closed = False
        self._update_seq = 0
        self._applied_seq = 0

    def set_metrics(self, metrics: list[str]) -> None:
        """Set the selected metrics of the client."""
        self._client.set_metrics(metrics)

    def set_resources(self, selection: frozenset[str] | None) -> None:
        """Set the selected resources of high-cardinality scopes."""
        self.selected_resources = selection
        self._client.set_resources(selection)

    async def async_shutdown(self) -> None:
        """Stop publishing results and wait for a running processing job."""
        self._closed = True
        await super().async_shutdown()
        await self._client.async_close()

    async def _async_refresh(self, *args, **kwargs) -> None:
        """Refresh, leaving an unloaded coordinator completely untouched.

        A refresh that finishes after shutdown must not change the data or the
        availability, notify listeners or restart polling. The parent class does
        all of these unconditionally, so state is restored and the two outputs
        (listener notification and polling) are suppressed while closed. A running
        executor job is never cancelled; its result is simply dropped.
        """
        previous = (self.data, self.last_update_success, self.last_exception)
        try:
            await super()._async_refresh(*args, **kwargs)
        finally:
            if self._closed:
                self.data, self.last_update_success, self.last_exception = previous
                self._async_unsub_refresh()

    @callback
    def async_update_listeners(self) -> None:
        """Do not notify listeners of an unloaded coordinator."""
        if not self._closed:
            super().async_update_listeners()

    @callback
    def _schedule_refresh(self) -> None:
        """Do not restart polling of an unloaded coordinator."""
        if not self._closed:
            super()._schedule_refresh()

    async def _async_update_data(self):
        """Fetch OpenMetrics data and drop obsolete results."""
        self._update_seq += 1
        seq = self._update_seq
        try:
            sensor_data = await self._async_fetch()
        except UpdateFailed:
            if self._closed:
                # Unloaded while processing, nothing is published anymore
                return self.data
            raise
        if self._closed or seq < self._applied_seq:
            # Obsolete result of an unloaded entry or a superseded refresh
            return self.data
        self._applied_seq = seq
        return sensor_data

    async def _async_fetch(self):
        """Fetch OpenMetrics data.

        Failures are raised as UpdateFailed instead of being logged while returning
        None. Home Assistant then marks the entities as unavailable (instead of
        showing a stale "unknown" state), logs the outage only once and retries
        with the regular scan interval until the endpoint recovers.
        """
        try:
            _LOGGER.debug(
                "Started fetching %s data from %s", self.name, self._client.url
            )
            # The request runs in the event loop, the processing in one executor job
            sensor_data = await self._client.get_sensor_data(
                lambda: list(self.resources), self.update_interval
            )
        except CannotConnectError as e:
            raise UpdateFailed(f"Failed to connect: {e}") from e
        except InvalidAuthError as e:
            raise UpdateFailed(f"Authentication failed: {e}") from e
        except RequestError as e:
            raise UpdateFailed(f"Resources error: {e}") from e
        except ClientError as e:
            raise UpdateFailed(f"Processing error: {e}") from e
        except ValueError as e:
            raise UpdateFailed(f"Value error: {e}") from e
        except Exception as e:
            # UpdateFailed is logged without a traceback, so keep it for bugs
            _LOGGER.exception("Unexpected error while updating %s data", self.name)
            raise UpdateFailed(f"Unexpected error: {e}") from e
        else:
            return sensor_data
