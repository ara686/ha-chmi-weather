"""Tests for CHMI Weather coordinator."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.chmi_weather.api import ChmiApiDataError
from custom_components.chmi_weather.const import (
    CONF_OBSERVATION_INTERVAL_MINUTES,
    CONF_STATION_ID,
    CONF_SUPPORTED_ELEMENTS_BY_INTERVAL,
    CONF_UPDATE_INTERVAL,
)
from custom_components.chmi_weather.coordinator import ChmiDataUpdateCoordinator
from custom_components.chmi_weather.models import (
    ChmiDailySummary,
    ChmiObservation,
    ChmiPrecipitationSample,
)


def _observation() -> ChmiObservation:
    return ChmiObservation(
        station_id="0-203-0-11521",
        observed_at=datetime(2026, 6, 26, 8, 50, tzinfo=UTC),
        temperature=32.7,
        humidity=37.0,
        pressure=None,
        precipitation_10m=0.0,
        wind_speed=1.3,
        wind_gust=2.9,
        wind_direction=222.0,
    )


class SuccessfulClient:
    """Client that returns one observation."""

    def __init__(self) -> None:
        """Initialize call recording."""
        self.calls = []
        self.daily_calls = []

    async def async_get_current_observations(
        self,
        station_id: str,
        *,
        interval_minutes: int,
        precipitation_timezone,
        precipitation_1h_interval_minutes,
        weather_condition_interval_minutes,
    ):
        self.calls.append(
            (
                station_id,
                interval_minutes,
                precipitation_timezone,
                precipitation_1h_interval_minutes,
                weather_condition_interval_minutes,
            )
        )
        return _observation()

    async def async_get_recent_daily_summary(self, station_id: str, summary_date):
        self.daily_calls.append((station_id, summary_date))
        return ChmiDailySummary(
            station_id=station_id,
            summary_date=summary_date,
            yesterday_precipitation=0.8,
            yesterday_temperature_max=30.4,
            yesterday_temperature_min=13.2,
            yesterday_wind_gust_max=6.8,
            month_precipitation_chmi=3.4,
        )


class FailingClient:
    """Client that always fails."""

    async def async_get_current_observations(
        self,
        station_id: str,
        *,
        interval_minutes: int,
        precipitation_timezone,
        precipitation_1h_interval_minutes,
        weather_condition_interval_minutes,
    ):
        raise ChmiApiDataError("bad data")


class DailySummaryFailingClient(SuccessfulClient):
    """Client that returns current data but fails for recent daily summary."""

    async def async_get_recent_daily_summary(self, station_id: str, summary_date):
        self.daily_calls.append((station_id, summary_date))
        raise ChmiApiDataError("bad daily data")


class DailySummaryWithoutMonthlyPrecipitationClient(SuccessfulClient):
    """Client that returns daily values without a usable monthly rainfall total."""

    async def async_get_recent_daily_summary(self, station_id: str, summary_date):
        self.daily_calls.append((station_id, summary_date))
        return ChmiDailySummary(
            station_id=station_id,
            summary_date=summary_date,
            yesterday_precipitation=0.0,
            yesterday_temperature_max=29.4,
            yesterday_temperature_min=12.2,
            yesterday_wind_gust_max=5.8,
            month_precipitation_chmi=None,
        )


class MissingDailyPrecipitationClient(SuccessfulClient):
    """Client with current rainfall but missing daily SRA."""

    async def async_get_current_observations(
        self,
        station_id: str,
        *,
        interval_minutes: int,
        precipitation_timezone,
        precipitation_1h_interval_minutes,
        weather_condition_interval_minutes,
    ):
        observation = await super().async_get_current_observations(
            station_id,
            interval_minutes=interval_minutes,
            precipitation_timezone=precipitation_timezone,
            precipitation_1h_interval_minutes=precipitation_1h_interval_minutes,
            weather_condition_interval_minutes=weather_condition_interval_minutes,
        )
        precipitation_start = datetime.combine(
            datetime.now(UTC).date() - timedelta(days=1),
            datetime.min.time(),
            UTC,
        )
        observation.precipitation_samples = (
            ChmiPrecipitationSample(
                precipitation_start + timedelta(hours=8),
                10.4,
            ),
            ChmiPrecipitationSample(
                precipitation_start + timedelta(hours=9),
                16.0,
            ),
            ChmiPrecipitationSample(
                precipitation_start + timedelta(days=1, hours=9),
                2.0,
            ),
        )
        return observation

    async def async_get_recent_daily_summary(self, station_id: str, summary_date):
        self.daily_calls.append((station_id, summary_date))
        return ChmiDailySummary(
            station_id=station_id,
            summary_date=summary_date,
            yesterday_precipitation=None,
            yesterday_temperature_max=29.4,
            yesterday_temperature_min=12.2,
            yesterday_wind_gust_max=5.8,
            month_precipitation_chmi=None,
        )


def _config_entry(*, options=None):
    return SimpleNamespace(
        data={
            CONF_STATION_ID: "0-203-0-11521",
            CONF_OBSERVATION_INTERVAL_MINUTES: 10,
            CONF_SUPPORTED_ELEMENTS_BY_INTERVAL: {"10": ["SRA10M"], "60": ["SRA1H"]},
        },
        options=options or {},
    )


def test_coordinator_raises_update_failed_on_api_error() -> None:
    coordinator = ChmiDataUpdateCoordinator(
        hass=SimpleNamespace(),
        config_entry=_config_entry(),
        client=FailingClient(),
    )

    with pytest.raises(UpdateFailed):
        asyncio.run(coordinator._async_update_data())


def test_coordinator_allows_update_interval_up_to_60_minutes() -> None:
    coordinator = ChmiDataUpdateCoordinator(
        hass=SimpleNamespace(),
        config_entry=_config_entry(options={CONF_UPDATE_INTERVAL: 60}),
        client=SuccessfulClient(),
    )

    assert coordinator.update_interval_minutes == 60
    assert coordinator.kwargs["update_interval"] == timedelta(minutes=60)


def test_coordinator_defaults_update_interval_to_10_minutes() -> None:
    coordinator = ChmiDataUpdateCoordinator(
        hass=SimpleNamespace(),
        config_entry=_config_entry(options={}),
        client=SuccessfulClient(),
    )

    assert coordinator.update_interval_minutes == 10
    assert coordinator.kwargs["update_interval"] == timedelta(minutes=10)


def test_coordinator_records_last_successful_poll() -> None:
    client = SuccessfulClient()
    coordinator = ChmiDataUpdateCoordinator(
        hass=SimpleNamespace(),
        config_entry=_config_entry(),
        client=client,
    )

    observation = asyncio.run(coordinator._async_update_data())

    assert observation.temperature == _observation().temperature
    assert coordinator.last_observation == observation
    assert coordinator.last_successful_poll is not None
    assert coordinator.last_successful_poll.tzinfo == UTC
    assert client.calls == [("0-203-0-11521", 10, UTC, 60, None)]
    assert client.daily_calls == [("0-203-0-11521", observation.daily_summary_date)]
    assert observation.yesterday_precipitation == 0.8
    assert observation.yesterday_temperature_max == 30.4
    assert observation.yesterday_temperature_min == 13.2
    assert observation.yesterday_wind_gust_max == 6.8
    assert observation.month_precipitation_chmi == 3.4


def test_coordinator_passes_home_assistant_timezone() -> None:
    client = SuccessfulClient()
    coordinator = ChmiDataUpdateCoordinator(
        hass=SimpleNamespace(config=SimpleNamespace(time_zone="Europe/Prague")),
        config_entry=_config_entry(),
        client=client,
    )

    asyncio.run(coordinator._async_update_data())

    assert client.calls[0][2].key == "Europe/Prague"


def test_coordinator_passes_weather_condition_interval() -> None:
    client = SuccessfulClient()
    entry = _config_entry()
    entry.data[CONF_SUPPORTED_ELEMENTS_BY_INTERVAL]["60"].append("ww")
    coordinator = ChmiDataUpdateCoordinator(
        hass=SimpleNamespace(),
        config_entry=entry,
        client=client,
    )

    asyncio.run(coordinator._async_update_data())

    assert client.calls[0][4] == 60


def test_coordinator_keeps_current_observation_when_daily_summary_fails() -> None:
    client = DailySummaryFailingClient()
    coordinator = ChmiDataUpdateCoordinator(
        hass=SimpleNamespace(),
        config_entry=_config_entry(),
        client=client,
    )

    observation = asyncio.run(coordinator._async_update_data())

    assert observation.temperature == 32.7
    assert observation.yesterday_precipitation is None
    assert client.daily_calls


def test_coordinator_keeps_previous_month_precipitation() -> None:
    coordinator = ChmiDataUpdateCoordinator(
        hass=SimpleNamespace(),
        config_entry=_config_entry(),
        client=SuccessfulClient(),
    )
    first_observation = asyncio.run(coordinator._async_update_data())
    coordinator.client = DailySummaryWithoutMonthlyPrecipitationClient()

    second_observation = asyncio.run(coordinator._async_update_data())

    assert first_observation.month_precipitation_chmi == 3.4
    assert second_observation.yesterday_temperature_max == 29.4
    assert second_observation.month_precipitation_chmi == 3.4


def test_coordinator_uses_current_rainfall_when_daily_sra_is_missing() -> None:
    coordinator = ChmiDataUpdateCoordinator(
        hass=SimpleNamespace(
            config=SimpleNamespace(time_zone="UTC"),
        ),
        config_entry=_config_entry(),
        client=MissingDailyPrecipitationClient(),
    )

    observation = asyncio.run(coordinator._async_update_data())

    assert observation.yesterday_precipitation is None
    assert observation.month_precipitation_chmi == 26.4
