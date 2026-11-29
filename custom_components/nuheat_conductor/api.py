"""REST API client for Nuheat Conductor thermostats."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.helpers import config_entry_oauth2_flow

from .const import API_URL

_LOGGER = logging.getLogger(__name__)


class NuheatConductorApiError(Exception):
    """A request to the Nuheat API failed (as opposed to returning no data)."""


class NuheatConductorAPI:
    """API client for Nuheat Conductor thermostats using OAuth2 session."""

    def __init__(
        self,
        session: config_entry_oauth2_flow.OAuth2Session,
        websession,
    ) -> None:
        """Initialize the API client."""
        self._oauth_session = session
        self._websession = websession

    async def _get_access_token(self) -> str:
        """Get a valid access token."""
        await self._oauth_session.async_ensure_token_valid()
        return self._oauth_session.token["access_token"]

    async def _make_request(
        self, method: str, endpoint: str, *, strict: bool = False, **kwargs: Any
    ) -> dict | list | None:
        """Make an authenticated API request.

        Returns None on any failure. With strict=True a failure raises
        NuheatConductorApiError instead, so the caller can tell "the request
        failed" apart from "the request succeeded and returned nothing".
        """
        try:
            return await self._request(method, endpoint, **kwargs)
        except NuheatConductorApiError:
            if strict:
                raise
            return None

    async def _request(
        self, method: str, endpoint: str, **kwargs: Any
    ) -> dict | list:
        """Make an authenticated API request, raising NuheatConductorApiError on failure."""
        try:
            access_token = await self._get_access_token()
        except Exception as err:
            _LOGGER.exception("Failed to get access token")
            raise NuheatConductorApiError("Failed to get access token") from err

        headers = kwargs.pop("headers", {})
        headers["Authorization"] = f"Bearer {access_token}"
        headers["Accept"] = "application/json"

        url = f"{API_URL}{endpoint}"

        try:
            async with (
                asyncio.timeout(10),
                self._websession.request(
                    method, url, headers=headers, **kwargs
                ) as resp,
            ):
                if resp.status == 401:
                    _LOGGER.warning("Received 401, token may be invalid")
                    raise NuheatConductorApiError(f"{endpoint} returned 401")
                if resp.status == 200:
                    return await resp.json()
                if resp.status == 204:
                    # 204 No Content - success with no body (common for PUT/POST)
                    return {}
                # Log detailed error information for non-success responses
                error_body = await resp.text()
                _LOGGER.error(
                    "Request to %s failed: %s - Response: %s",
                    endpoint,
                    resp.status,
                    error_body,
                )
                raise NuheatConductorApiError(f"{endpoint} returned {resp.status}")
        except NuheatConductorApiError:
            raise
        except TimeoutError as err:
            _LOGGER.error("Timeout during request to %s", endpoint)
            raise NuheatConductorApiError(f"Timeout during request to {endpoint}") from err
        except Exception as err:
            _LOGGER.exception("Error during request to %s", endpoint)
            raise NuheatConductorApiError(f"Error during request to {endpoint}") from err

    async def get_thermostats(self, *, strict: bool = False) -> list[Any]:
        """Get list of thermostats.

        With strict=True a failed request, or a response that is not a list,
        raises NuheatConductorApiError; an empty list then really means the
        account has no thermostats.
        """
        data = await self._make_request("GET", "/api/v1/Thermostat", strict=strict)
        if isinstance(data, list):
            return data
        if strict:
            raise NuheatConductorApiError("Unexpected response from /api/v1/Thermostat")
        return []

    async def get_groups(self, *, strict: bool = False) -> list[Any]:
        """Get list of thermostat groups (strict as for get_thermostats)."""
        data = await self._make_request("GET", "/api/v1/Group", strict=strict)
        if isinstance(data, list):
            return data
        if strict:
            raise NuheatConductorApiError("Unexpected response from /api/v1/Group")
        return []

    async def set_group_away_mode(self, group_id: str, away_mode: bool) -> bool:
        """Set away mode for a group.

        Args:
            group_id: The group ID
            away_mode: True to enable away mode, False to disable

        """
        data = {"groupId": group_id, "awayMode": away_mode}
        _LOGGER.debug("Setting group away mode: %s", data)
        result = await self._make_request("PUT", "/api/v1/Group", json=data)
        return result is not None

    async def get_account_info(self) -> dict | None:
        """Get account information including temperature scale preference."""
        data = await self._make_request("GET", "/api/v1/Account")
        if isinstance(data, dict):
            return data
        return None

    async def get_thermostat_data(self, thermostat_id: str) -> dict | None:
        """Get data for a specific thermostat."""
        data = await self._make_request("GET", f"/api/v1/Thermostat/{thermostat_id}")
        if isinstance(data, dict):
            return data
        return None

    async def set_target_temperature(
        self, thermostat_id: str, temperature: float, name: str = "", mode: int = 2
    ) -> bool:
        """Set target temperature for a thermostat.

        Args:
            thermostat_id: The thermostat serial number
            temperature: Target temperature in user's preferred unit (Celsius or Fahrenheit)
            name: The thermostat name
            mode: Schedule mode (1=schedule, 2=temporary hold, 3=permanent hold)

        """
        # Convert temperature to integer format (30.0 = 3000)
        temp_int = int(temperature * 100)
        _LOGGER.debug(
            "API set_target_temperature: temp_float=%s, temp_int=%s, mode=%s",
            temperature,
            temp_int,
            mode,
        )
        # Include all fields from the API schema
        data = {
            "serialNumber": thermostat_id,
            "name": name,
            "setPointTemp": temp_int,
            "scheduleMode": mode,
            "holdSetPointDateTime": None,  # null for temporary/permanent hold
        }
        _LOGGER.debug("Sending to API: %s", data)
        result = await self._make_request("PUT", "/api/v1/Thermostat", json=data)
        return result is not None

    async def set_schedule_mode(
        self,
        thermostat_id: str,
        mode: int,
        name: str = "",
        current_temp: float | None = None,
    ) -> bool:
        """Set the schedule mode for a thermostat.

        When switching to Hold or Permanent Hold, the current setpoint must be
        included in the payload or the API may reset the temperature to 0.
        """
        data: dict = {"serialNumber": thermostat_id, "scheduleMode": mode}
        if name:
            data["name"] = name
        # Always include the setpoint when switching to Hold or Permanent Hold
        # to prevent the API from resetting the temperature to 0
        if current_temp is not None and mode in (2, 3):
            data["setPointTemp"] = int(current_temp * 100)
            data["holdSetPointDateTime"] = None
        _LOGGER.debug("Setting schedule mode: %s", data)
        result = await self._make_request("PUT", "/api/v1/Thermostat", json=data)
        return result is not None
