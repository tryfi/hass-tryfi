"""Regression test for the Fi base station's API timestamp."""

from __future__ import annotations

from custom_components.tryfi.pytryfi.fiBase import FiBase


def test_last_updated_is_the_api_timestamp():
    base = FiBase("test-base")
    base.setBaseDetailsJSON(
        {
            "name": "Test Base",
            "position": None,
            "online": True,
            "onlineQuality": "UNHEALTHY",
            "networkName": "test-network",
            "infoLastUpdated": "2026-12-15T18:00:00Z",
        }
    )

    assert base.lastUpdated == "2026-12-15T18:00:00Z"
    assert base.lastupdate == "2026-12-15T18:00:00Z"
