"""Regression tests for missing CHMI station catalogs and observations."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.chmi_weather import api, config_flow

STATION = "0-203-0-11521"
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def upstream(monkeypatch):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 9, 12, tzinfo=UTC).astimezone(tz)

    documents = {}
    requests = []

    async def get_json(self, url):
        path = url.split("/climate/")[1]
        requests.append(path)
        if path not in documents:
            raise api.ChmiApiNotFoundError(f"CHMI file not found: {url}")
        return documents[path]

    monkeypatch.setattr(api, "datetime", FrozenDatetime)
    monkeypatch.setattr(api.ChmiApiClient, "_async_get_json", get_json)
    return documents, requests


def fixture(name):
    return json.loads((FIXTURES / name).read_bytes())


def test_discovery_and_selection_during_partial_outage(upstream):
    documents, requests = upstream
    documents["recent/metadata/meta1-20261206.json"] = fixture("chmi_meta1_recent.json")
    documents["now/metadata/meta2-20261209.json"] = fixture("chmi_meta2_current.json")
    flow = config_flow.ChmiWeatherConfigFlow()
    flow.hass = SimpleNamespace(session=None)
    form = asyncio.run(flow.async_step_user({"latitude": 49.931, "longitude": 14.275}))
    assert form["step_id"] == "station"
    assert [s.station.station_id for s in flow._nearest_stations] == [STATION]
    assert requests[:2] == [
        "now/metadata/meta1-20261209.json",
        "now/metadata/meta1-20261208.json",
    ]
    form = asyncio.run(flow.async_step_station({"station_id": STATION}))
    assert form["step_id"] == "station"
    assert form["errors"] == {"base": "observations_missing"}
    documents[f"now/data/10m-{STATION}-20261209.json"] = fixture(
        "chmi_dobrichovice_current.json"
    )
    assert (
        asyncio.run(flow.async_step_station({"station_id": STATION}))["type"]
        == "create_entry"
    )


def test_discovery_reports_catalog_outage(upstream):
    flow = config_flow.ChmiWeatherConfigFlow()
    flow.hass = SimpleNamespace(session=None)
    form = asyncio.run(flow.async_step_user({"latitude": 49.931, "longitude": 14.275}))
    assert form["step_id"] == "user"
    assert form["errors"] == {"base": "catalog_unavailable"}


def test_daily_catalog_is_preferred(upstream):
    documents, requests = upstream
    documents["now/metadata/meta1-20261209.json"] = fixture("chmi_meta1_current.json")
    stations = asyncio.run(api.ChmiApiClient(None).async_get_all_station_metadata())
    assert stations
    assert requests == ["now/metadata/meta1-20261209.json"]


@pytest.mark.parametrize("empty_today", [False, True])
def test_observation_error_identifies_station_and_both_dates(upstream, empty_today):
    documents, _ = upstream
    if empty_today:
        documents[f"now/data/10m-{STATION}-20261209.json"] = {"values": []}
    error = api.ChmiApiDataError if empty_today else api.ChmiApiNotFoundError
    with pytest.raises(error) as exc:
        asyncio.run(api.ChmiApiClient(None).async_get_current_observations(STATION))
    message = str(exc.value)
    assert STATION in message
    assert "2026-12-09" in message and "2026-12-08" in message
    assert "404" in message
    if empty_today:
        assert "does not contain observation rows" in message
