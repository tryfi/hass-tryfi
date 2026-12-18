"""Regression tests for the Fi base station's API timestamp."""

from __future__ import annotations

import datetime
from unittest.mock import Mock

import pytest

from custom_components.tryfi.pytryfi.fiBase import FiBase
from custom_components.tryfi.sensor import TryFiBaseSensor


BASE_PAYLOAD = {
    "name": "Test Base",
    "position": None,
    "online": True,
    "onlineQuality": "UNHEALTHY",
    "networkName": "test-network",
}


def _make_base(payload):
    base = FiBase("test-base")
    base.setBaseDetailsJSON(payload)
    return base


def test_api_timestamp_is_preserved_separately_from_local_refresh_time():
    payload = BASE_PAYLOAD | {"infoLastUpdated": "2026-12-15T18:00:00Z"}

    base = _make_base(payload)

    assert base.infoLastUpdated == "2026-12-15T18:00:00Z"
    assert isinstance(base.lastUpdated, datetime.datetime)
    assert base.lastupdate == base.lastUpdated


def test_missing_api_timestamp_does_not_break_base():
    base = _make_base(BASE_PAYLOAD)

    assert base.infoLastUpdated is None
    assert isinstance(base.lastUpdated, datetime.datetime)


@pytest.mark.parametrize("api_timestamp", ["2026-12-15T18:00:00Z", None])
def test_base_sensor_exposes_both_timestamps(api_timestamp):
    base = _make_base(BASE_PAYLOAD | {"infoLastUpdated": api_timestamp})
    coordinator = Mock()
    coordinator.data.getBase.return_value = base

    sensor = TryFiBaseSensor(coordinator, base)
    attrs = sensor.extra_state_attributes

    assert attrs["info_last_updated"] == api_timestamp
    assert attrs["last_updated"] == base.lastUpdated
