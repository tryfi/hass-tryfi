import datetime
import json
import logging
import pytest
import requests
import responses
import urllib.parse
from unittest.mock import patch

from custom_components.tryfi.pytryfi import FiPet, FiDevice
from custom_components.tryfi.pytryfi.exceptions import ApiNotAuthorizedError
from custom_components.tryfi.pytryfi.fiPet import BEHAVIOR_AUTH_FAILURE_LIMIT
from .utils import (
    mock_graphql,
    GRAPHQL_FIXTURE_PET_ALL_INFO,
    GRAPHQL_PARTIAL_PET,
    REQ_PET_ALL_INFO,
)


class TestParseBehaviorDuration:
    """Tests for _parseBehaviorDuration method - GitHub Issue #30."""

    def test_parse_minutes_only(self):
        pet = FiPet("test-pet")
        assert pet._parseBehaviorDuration("46min") == 46

    def test_parse_hours_decimal(self):
        pet = FiPet("test-pet")
        assert pet._parseBehaviorDuration("1.5hr") == 90

    def test_parse_less_than_minute(self):
        pet = FiPet("test-pet")
        assert pet._parseBehaviorDuration("<1min") == 0

    def test_parse_decimal_minutes(self):
        pet = FiPet("test-pet")
        assert pet._parseBehaviorDuration("10.1") == 10

    def test_parse_hours_and_minutes_with_space(self):
        """Test parsing 'Xhr Ymin' format (e.g., '1hr 5min') - GitHub Issue #30."""
        pet = FiPet("test-pet")
        assert pet._parseBehaviorDuration("1hr 5min") == 65

    def test_parse_hours_and_minutes_single_digits(self):
        """Test parsing 'Xhr Ymin' with single digit values - GitHub Issue #30."""
        pet = FiPet("test-pet")
        assert pet._parseBehaviorDuration("1hr 1min") == 61

    def test_parse_hours_and_minutes_multiple_hours(self):
        """Test parsing longer durations with multiple hours."""
        pet = FiPet("test-pet")
        assert pet._parseBehaviorDuration("6hr 20min") == 380
        assert pet._parseBehaviorDuration("7hr 28min") == 448


@responses.activate
def test_load_location():
    mock_graphql(
        query=REQ_PET_ALL_INFO, status=200, response=GRAPHQL_FIXTURE_PET_ALL_INFO
    )

    pet = FiPet("test-pet")
    pet._device = FiDevice("device-id")
    pet.updateAllDetails(requests.Session())

    assert pet.currLatitude == -40
    assert pet.currLongitude == 16


@responses.activate
def test_get_sleep():
    mock_graphql(
        query=REQ_PET_ALL_INFO, status=200, response=GRAPHQL_FIXTURE_PET_ALL_INFO
    )

    pet = FiPet("test-pet")
    pet._device = FiDevice("device-id")
    pet.updateAllDetails(requests.Session())

    assert pet.dailySleep == 60
    assert pet.dailyNap == 30


@responses.activate
def test_update_behavior_stats():
    with open("tests/pytryfi/fixture_petHealthTrends.json", "r") as f:
        health_trends_fixture = json.load(f)

    behavior_trends_response = {
        "getPetHealthTrendsForPet": {"behaviorTrends": health_trends_fixture}
    }

    qString = """
    query PetHealthTrends {
        getPetHealthTrendsForPet(petId: "test-pet", period: DAY) {
            behaviorTrends {
                __typename
                title
                summaryComponents {
                    __typename
                    eventsSummary
                    durationSummary
                }
            }
        }
    }
    """
    url = f"https://api.tryfi.com/graphql?query={urllib.parse.quote_plus(qString)}"
    responses.add(
        method=responses.GET,
        url=url,
        status=200,
        json={"data": behavior_trends_response},
    )

    pet = FiPet("test-pet")
    pet._device = FiDevice("device-id")
    pet.updateBehaviorStats(requests.Session())

    assert pet.dailyBarkingCount == 24
    assert pet.dailyBarkingDuration == 46
    assert pet.dailyEatingCount == 6
    assert pet.dailyEatingDuration == 6
    assert pet.dailyDrinkingCount == 3
    assert pet.dailyDrinkingDuration == 0
    assert pet.dailyLickingCount == 6
    assert pet.dailyLickingDuration == 6
    assert pet.dailyScratchingCount == 4
    assert pet.dailyScratchingDuration == 1


@responses.activate
def test_set_weight_success():
    """Test setWeight updates the pet's weight via the API."""
    responses.add(
        method=responses.POST,
        url="https://api.tryfi.com/graphql",
        status=200,
        json={"data": {"updatePet": {"__typename": "BasePet", "weight": 14.2}}},
    )

    pet = FiPet("test-pet")
    pet._name = "Buddy"
    result = pet.setWeight(requests.Session(), 14.2)

    assert result is True
    assert pet.weight == 14.2


def test_set_weight_failure():
    """Test setWeight returns False on API failure."""
    pet = FiPet("test-pet")
    pet._name = "Buddy"

    with patch(
        "custom_components.tryfi.pytryfi.common.query.updatePetWeight",
        side_effect=Exception("API error"),
    ):
        result = pet.setWeight(requests.Session(), 10.0)

    assert result is False


def test_pet_set_current_location_ongoing_walk():
    """Test setCurrentLocation with OngoingWalk activity."""
    pet = FiPet("test-pet")
    activity_json = {
        "__typename": "OngoingWalk",
        "areaName": "Downtown Park",
        "lastReportTimestamp": "2026-06-26T12:00:00.000Z",
        "start": "2026-06-26T11:30:00.000Z",
        "positions": [
            {
                "errorRadius": 5.5,
                "position": {"latitude": 37.7749, "longitude": -122.4194},
            }
        ],
        "place": {
            "name": "Dog Park",
            "address": "123 Bark St",
        },
    }
    pet.setCurrentLocation(activity_json)

    assert pet.activityType == "OngoingWalk"
    assert pet.areaName == "Downtown Park"
    assert pet.currLatitude == 37.7749
    assert pet.currLongitude == -122.4194
    assert pet.positionAccuracy == 5.5
    assert pet.currPlaceName == "Dog Park"
    assert pet.currPlaceAddress == "123 Bark St"
    assert pet.getCurrPlaceName() == "Dog Park"
    assert pet.getCurrPlaceAddress() == "123 Bark St"
    assert pet.getActivityType() == "OngoingWalk"


def test_pet_set_current_location_ongoing_rest_with_place():
    """Test setCurrentLocation with OngoingRest and place present."""
    pet = FiPet("test-pet-rest-place")
    pet._device = FiDevice("dev-id-2")
    activity_json = {
        "__typename": "OngoingRest",
        "areaName": "Home",
        "lastReportTimestamp": "2026-06-26T12:00:00.000Z",
        "start": "2026-06-26T11:30:00.000Z",
        "position": {"latitude": 37.0, "longitude": -122.0},
        "place": {
            "name": "Cozy Home",
            "address": "456 Home Rd",
            "radius": 15.0,
        },
    }
    pet.setCurrentLocation(activity_json)

    assert pet.activityType == "OngoingRest"
    assert pet.positionAccuracy == 15.0
    assert pet.currPlaceName == "Cozy Home"
    assert pet.currPlaceAddress == "456 Home Rd"
    assert pet.locationLastUpdate is not None


def test_pet_set_current_location_ongoing_rest_no_place():
    """Test setCurrentLocation with OngoingRest and no place."""
    pet = FiPet("test-pet")
    pet._device = FiDevice("dev-id")
    device_json = {
        "moduleId": "FC1001",
        "info": {"buildId": "1.0", "batteryPercent": "90"},
        "operationParams": {"ledOffAt": None, "ledEnabled": False, "mode": "NORMAL"},
        "ledColor": {"name": "Red", "hexCode": "#FF0000"},
        "lastConnectionState": {
            "__typename": "ConnectedToCellular",
            "date": "2026-06-26T00:00:00.000Z",
            "signalStrengthPercent": 80,
        },
        "nextLocationUpdateExpectedBy": "2026-06-26T01:00:00.000Z",
    }
    pet._device.setDeviceDetailsJSON(device_json)

    activity_json = {
        "__typename": "OngoingRest",
        "areaName": "Home",
        "lastReportTimestamp": "2026-06-26T12:00:00.000Z",
        "start": "2026-06-26T11:30:00.000Z",
        "position": {"latitude": 37.0, "longitude": -122.0},
        "place": None,
    }
    pet.setCurrentLocation(activity_json)

    assert pet.activityType == "OngoingRest"
    assert pet.positionAccuracy == 0
    assert pet.currPlaceName is None
    assert pet.currPlaceAddress is None

    # Test __str__
    str_repr = str(pet)
    assert "Pet ID: test-pet" in str_repr


def test_pet_set_stats_and_getters():
    """Test setStats with daily, weekly, and monthly data, and test getters."""
    pet = FiPet("test-pet")
    daily = {
        "stepSummary": {
            "stepGoal": "5000",
            "totalSteps": "4200",
            "totalWalkDistanceMeters": "3100.5",
        }
    }
    weekly = {
        "stepSummary": {
            "stepGoal": "35000",
            "totalSteps": "28000",
            "totalWalkDistanceMeters": "21000.0",
        }
    }
    monthly = {
        "stepSummary": {
            "stepGoal": "150000",
            "totalSteps": "120000",
            "totalWalkDistanceMeters": "90000.0",
        }
    }

    pet.setStats(daily, weekly, monthly)

    assert pet.dailyGoal == 5000
    assert pet.dailySteps == 4200
    assert pet.dailyTotalDistance == 3100.5
    assert pet.weeklyGoal == 35000
    assert pet.weeklySteps == 28000
    assert pet.weeklyTotalDistance == 21000.0
    assert pet.monthlyGoal == 150000
    assert pet.monthlySteps == 120000
    assert pet.monthlyTotalDistance == 90000.0

    # Getters
    assert pet.getDailySteps() == 4200
    assert pet.getDailyGoal() == 5000
    assert pet.getDailyDistance() == 3100.5
    assert pet.getWeeklySteps() == 28000
    assert pet.getWeeklyGoal() == 35000
    assert pet.getWeeklyDistance() == 21000.0
    assert pet.getMonthlySteps() == 120000
    assert pet.getMonthlyGoal() == 150000
    assert pet.getMonthlyDistance() == 90000.0


def test_pet_set_stats_missing_fields():
    """setStats survives summaries missing stepGoal/other fields."""
    pet = FiPet("test-pet")
    daily = {"stepSummary": {"totalSteps": "4200"}}
    weekly = {"stepSummary": {"stepGoal": None, "totalSteps": "28000"}}
    monthly = {"stepSummary": {}}

    pet.setStats(daily, weekly, monthly)

    assert pet.dailyGoal is None
    assert pet.dailySteps == 4200
    assert pet.dailyTotalDistance is None
    assert pet.weeklyGoal is None
    assert pet.weeklySteps == 28000
    assert pet.monthlyGoal is None
    assert pet.monthlySteps is None
    assert pet.monthlyTotalDistance is None


@pytest.mark.parametrize(
    ("fake_now", "expected_days"),
    [
        (datetime.datetime(2026, 11, 18, 12, 0, 0), 30),  # 30-day month
        (datetime.datetime(2026, 12, 18, 12, 0, 0), 31),  # 31-day month
        (datetime.datetime(2026, 2, 18, 12, 0, 0), 28),  # Feb non-leap year
        (datetime.datetime(2028, 2, 18, 12, 0, 0), 29),  # Feb leap year
    ],
)
def test_pet_set_stats_weekly_monthly_goal_fallback(fake_now, expected_days):
    """Fall back to scaling dailyGoal when weekly/monthly stepGoal is None."""
    pet = FiPet("test-pet")
    daily = {
        "__typename": "StepFeed",
        "stepSummary": {
            "__typename": "StepSummary",
            "totalSteps": 1983,
            "stepGoal": 27500,
            "totalWalkDistanceMeters": 0,
        },
    }
    weekly = {
        "__typename": "StepFeed",
        "stepSummary": {
            "__typename": "StepSummary",
            "totalSteps": 69775,
            "stepGoal": None,
            "totalWalkDistanceMeters": 21035,
        },
    }
    monthly = {
        "__typename": "StepFeed",
        "stepSummary": {
            "__typename": "StepSummary",
            "totalSteps": 531021,
            "stepGoal": None,
            "totalWalkDistanceMeters": 139396,
        },
    }

    with patch("custom_components.tryfi.pytryfi.fiPet.datetime") as mock_dt:
        mock_dt.datetime.now.return_value = fake_now
        pet.setStats(daily, weekly, monthly)

    assert pet.dailyGoal == 27500
    assert pet.weeklyGoal == 27500 * 7
    assert pet.monthlyGoal == 27500 * expected_days
    assert pet.weeklySteps == 69775
    assert pet.monthlySteps == 531021


def test_pet_set_stats_preserves_explicit_weekly_monthly_goals():
    """Explicit non-None weekly/monthly stepGoal values from API are preserved."""
    pet = FiPet("test-pet")
    daily = {"stepSummary": {"stepGoal": 5000, "totalSteps": 1000}}
    weekly = {"stepSummary": {"stepGoal": 40000, "totalSteps": 20000}}
    monthly = {"stepSummary": {"stepGoal": 0, "totalSteps": 50000}}

    pet.setStats(daily, weekly, monthly)

    assert pet.dailyGoal == 5000
    assert pet.weeklyGoal == 40000
    assert pet.monthlyGoal == 0


def test_pet_set_stats_zero_daily_goal_fallback():
    """Zero dailyGoal scales to 0 (not None) for missing weekly/monthly goals."""
    pet = FiPet("test-pet")
    daily = {"stepSummary": {"stepGoal": 0, "totalSteps": 100}}
    weekly = {"stepSummary": {"stepGoal": None, "totalSteps": 500}}
    monthly = {"stepSummary": {"stepGoal": None, "totalSteps": 2000}}

    pet.setStats(daily, weekly, monthly)

    assert pet.dailyGoal == 0
    assert pet.weeklyGoal == 0
    assert pet.monthlyGoal == 0


def test_pet_set_stats_none_daily_goal_stays_none():
    """When dailyGoal is also None, weekly/monthly goals remain None without crashing."""
    pet = FiPet("test-pet")
    daily = {"stepSummary": {"stepGoal": None, "totalSteps": 100}}
    weekly = {"stepSummary": {"stepGoal": None, "totalSteps": 500}}
    monthly = {"stepSummary": {"stepGoal": None, "totalSteps": 2000}}

    pet.setStats(daily, weekly, monthly)

    assert pet.dailyGoal is None
    assert pet.weeklyGoal is None
    assert pet.monthlyGoal is None


def test_pet_update_stats_success_and_failure():
    """Test updateStats success and exception paths."""
    pet = FiPet("test-pet")

    stats_response = {
        "dailyStat": {
            "stepSummary": {
                "stepGoal": "5000",
                "totalSteps": "1000",
                "totalWalkDistanceMeters": "500.0",
            }
        },
        "weeklyStat": None,
        "monthlyStat": None,
    }

    with patch(
        "custom_components.tryfi.pytryfi.common.query.getCurrentPetStats",
        return_value=stats_response,
    ):
        assert pet.updateStats(requests.Session()) is True
        assert pet.dailySteps == 1000
        assert getattr(pet, "_weeklyGoal", None) is None

    with patch(
        "custom_components.tryfi.pytryfi.common.query.getCurrentPetStats",
        side_effect=Exception("Error"),
    ):
        assert pet.updateStats(requests.Session()) is False


def test_pet_extract_sleep_missing_amounts():
    """Test _extractSleep returning None, None when restSummary is missing."""
    pet = FiPet("test-pet")
    rest_obj = {"restSummary": {}}
    sleep, nap = pet._extractSleep(rest_obj)
    assert sleep is None
    assert nap is None
    assert pet._extractSleep(None) == (None, None)


@pytest.mark.parametrize("summary", [None, {}])
def test_pet_extract_sleep_unavailable_is_not_a_warning(summary, caplog):
    """An unavailable rest summary should not alarm users on every poll."""
    pet = FiPet("test-pet")
    with caplog.at_level(logging.DEBUG, logger="custom_components.tryfi.pytryfi.fiPet"):
        assert pet._extractSleep({"restSummary": summary}) == (None, None)
    assert any(
        record.levelno == logging.DEBUG and "unavailable" in record.getMessage()
        for record in caplog.records
    )
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_pet_extract_sleep_missing_field_still_warns_without_logging_payload(caplog):
    """A missing response field can indicate schema drift and should remain visible."""
    pet = FiPet("test-pet")
    with caplog.at_level(logging.WARNING, logger="custom_components.tryfi.pytryfi.fiPet"):
        assert pet._extractSleep({"example": "private-fixture-value"}) == (None, None)
    assert len(caplog.records) == 1
    assert "restSummary" in caplog.records[0].getMessage()
    assert "private-fixture-value" not in caplog.text


def test_pet_extract_sleep_available_values_do_not_warn(caplog):
    """A zero value in a present summary remains zero."""
    pet = FiPet("test-pet")
    with caplog.at_level(logging.WARNING, logger="custom_components.tryfi.pytryfi.fiPet"):
        assert pet._extractSleep(
            {"restSummary": {"sleepSecondsTotal": "0", "napSecondsTotal": "60"}}
        ) == (0, 60)
    assert not caplog.records


@pytest.mark.parametrize("summary", [[], "", 0, False, ["unexpected"], "unexpected"])
def test_pet_extract_sleep_malformed_summary_warns(summary, caplog):
    """Malformed summaries should not look like normal unavailability."""
    pet = FiPet("test-pet")
    with caplog.at_level(logging.WARNING, logger="custom_components.tryfi.pytryfi.fiPet"):
        assert pet._extractSleep({"restSummary": summary}) == (None, None)
    assert len(caplog.records) == 1
    assert "malformed" in caplog.records[0].getMessage()


def test_pet_update_rest_stats_with_one_unavailable_period():
    """Unavailable daily data clears stale values while other periods update."""
    pet = FiPet("test-pet")
    pet._dailySleep, pet._dailyNap = 111, 222
    stats = {
        "dailyStat": {"restSummary": None},
        "weeklyStat": {
            "restSummary": {"sleepSecondsTotal": "42", "napSecondsTotal": "3"}
        },
        "monthlyStat": {
            "restSummary": {"sleepSecondsTotal": "84", "napSecondsTotal": "6"}
        },
    }
    with patch(
        "custom_components.tryfi.pytryfi.common.query.getCurrentPetRestStats",
        return_value=stats,
    ):
        assert pet.updateRestStats(requests.Session()) is True
    assert (pet.dailySleep, pet.dailyNap) == (None, None)
    assert (pet.weeklySleep, pet.weeklyNap) == (42, 3)
    assert (pet.monthlySleep, pet.monthlyNap) == (84, 6)


def test_pet_update_rest_stats_success_and_failure():
    """Test updateRestStats success and exception paths."""
    pet = FiPet("test-pet")

    rest_stats = {
        "dailyStat": {"restSummary": {"sleepSecondsTotal": 480, "napSecondsTotal": 60}},
        "weeklyStat": {
            "restSummary": {"sleepSecondsTotal": 3360, "napSecondsTotal": 420}
        },
        "monthlyStat": {
            "restSummary": {"sleepSecondsTotal": 14400, "napSecondsTotal": 1800}
        },
    }

    with patch(
        "custom_components.tryfi.pytryfi.common.query.getCurrentPetRestStats",
        return_value=rest_stats,
    ):
        assert pet.updateRestStats(requests.Session()) is True
        assert pet.dailySleep == 480
        assert pet.dailyNap == 60
        assert pet.weeklySleep == 3360
        assert pet.weeklyNap == 420
        assert pet.monthlySleep == 14400
        assert pet.monthlyNap == 1800

    with patch(
        "custom_components.tryfi.pytryfi.common.query.getCurrentPetRestStats",
        side_effect=Exception("Error"),
    ):
        assert pet.updateRestStats(requests.Session()) is False


def test_pet_update_pet_location_and_device_details():
    """Test updatePetLocation and updateDeviceDetails success and failure."""
    pet = FiPet("test-pet")
    device = FiDevice("dev-1")
    pet._device = device

    loc_response = {
        "__typename": "OngoingRest",
        "areaName": "Home",
        "lastReportTimestamp": "2026-06-26T12:00:00.000Z",
        "start": "2026-06-26T11:30:00.000Z",
        "position": {"latitude": 10.0, "longitude": 20.0},
    }
    with patch(
        "custom_components.tryfi.pytryfi.common.query.getCurrentPetLocation",
        return_value=loc_response,
    ):
        assert pet.updatePetLocation(requests.Session()) is True
        assert pet.currLatitude == 10.0

    with patch(
        "custom_components.tryfi.pytryfi.common.query.getCurrentPetLocation",
        side_effect=Exception("Error"),
    ):
        assert pet.updatePetLocation(requests.Session()) is False

    device_response = {
        "device": {
            "moduleId": "FC1001",
            "info": {"buildId": "1.0", "batteryPercent": "90"},
            "operationParams": {
                "ledOffAt": None,
                "ledEnabled": False,
                "mode": "NORMAL",
            },
            "ledColor": {"name": "Red", "hexCode": "#FF0000"},
            "lastConnectionState": {
                "__typename": "ConnectedToCellular",
                "date": "2026-06-26T00:00:00.000Z",
                "signalStrengthPercent": 80,
            },
            "nextLocationUpdateExpectedBy": "2026-06-26T01:00:00.000Z",
        }
    }
    with patch(
        "custom_components.tryfi.pytryfi.common.query.getDevicedetails",
        return_value=device_response,
    ):
        assert pet.updateDeviceDetails(requests.Session()) is True
        assert pet.device.moduleId == "FC1001"

    with patch(
        "custom_components.tryfi.pytryfi.common.query.getDevicedetails",
        side_effect=Exception("Error"),
    ):
        assert pet.updateDeviceDetails(requests.Session()) is False


def test_pet_update_all_details_behavior_warning():
    """Test updateAllDetails when updateBehaviorStats raises a warning exception."""
    pet = FiPet("test-pet")
    pet._device = FiDevice("dev-series3")
    pet._device._moduleId = "FC3001"  # supports advanced behavior stats

    with (
        patch(
            "custom_components.tryfi.pytryfi.common.query.getPetAllInfo",
            return_value=GRAPHQL_PARTIAL_PET,
        ),
        patch.object(
            pet, "updateBehaviorStats", side_effect=Exception("Behavior error")
        ),
    ):
        pet.updateAllDetails(requests.Session())
        assert pet.currLatitude is not None


def test_pet_set_behavior_stats_from_trends_edge_cases():
    """Test setBehaviorStatsFromTrends with non-dict items and missing summaries."""
    pet = FiPet("test-pet")

    behavior_trends = [
        "invalid_string_item",  # Non-dict item
        {
            "title": "Barking",
            "summaryComponents": {
                "eventsSummary": None,  # None eventsSummary
            },
        },
        {
            "title": "Eating",
            "summaryComponents": {
                "eventsSummary": "5 events",
                "durationSummary": None,
            },
        },
    ]

    pet.setBehaviorStatsFromTrends(behavior_trends, "DAY")
    assert pet.dailyBarkingCount == 0
    assert pet.dailyEatingCount == 5
    assert pet.dailyEatingDuration == 0


def test_pet_update_behavior_stats_exception():
    """Test updateBehaviorStats exception logging during period iterations."""
    pet = FiPet("test-pet")
    with patch(
        "custom_components.tryfi.pytryfi.common.query.getPetHealthTrends",
        side_effect=Exception("Trend error"),
    ):
        # Should not raise exception
        pet.updateBehaviorStats(requests.Session())


def test_pet_led_and_lost_mode_controls():
    """Test setLedColorCode, turnOnOffLed, and setLostDogMode success, inner warning, and outer exception."""
    pet = FiPet("test-pet")
    pet._device = FiDevice("dev-led")
    pet.device._moduleId = "FC3001"

    # setLedColorCode success
    with patch(
        "custom_components.tryfi.pytryfi.common.query.setLedColor",
        return_value={
            "setDeviceLed": {
                "moduleId": "FC3001",
                "info": {"buildId": "1.0", "batteryPercent": "90"},
                "operationParams": {
                    "ledOffAt": None,
                    "ledEnabled": True,
                    "mode": "NORMAL",
                },
                "ledColor": {"name": "Green", "hexCode": "#00FF00"},
                "lastConnectionState": {
                    "__typename": "ConnectedToCellular",
                    "date": "2026-06-26T00:00:00.000Z",
                    "signalStrengthPercent": 80,
                },
                "nextLocationUpdateExpectedBy": "2026-06-26T01:00:00.000Z",
            }
        },
    ):
        assert pet.setLedColorCode(requests.Session(), 2) is True

    # setLedColorCode inner exception (setDeviceDetailsJSON fail)
    with patch(
        "custom_components.tryfi.pytryfi.common.query.setLedColor",
        return_value={"setDeviceLed": None},
    ):
        assert pet.setLedColorCode(requests.Session(), 2) is True

    # setLedColorCode outer exception
    with patch(
        "custom_components.tryfi.pytryfi.common.query.setLedColor",
        side_effect=Exception("API error"),
    ):
        assert pet.setLedColorCode(requests.Session(), 2) is False

    # turnOnOffLed success
    with patch(
        "custom_components.tryfi.pytryfi.common.query.turnOnOffLed",
        return_value={
            "updateDeviceOperationParams": {
                "moduleId": "FC3001",
                "info": {"buildId": "1.0", "batteryPercent": "90"},
                "operationParams": {
                    "ledOffAt": None,
                    "ledEnabled": True,
                    "mode": "NORMAL",
                },
                "ledColor": {"name": "Green", "hexCode": "#00FF00"},
                "lastConnectionState": {
                    "__typename": "ConnectedToCellular",
                    "date": "2026-06-26T00:00:00.000Z",
                    "signalStrengthPercent": 80,
                },
                "nextLocationUpdateExpectedBy": "2026-06-26T01:00:00.000Z",
            }
        },
    ):
        assert pet.turnOnOffLed(requests.Session(), True) is True

    # turnOnOffLed inner exception
    with patch(
        "custom_components.tryfi.pytryfi.common.query.turnOnOffLed",
        return_value={"updateDeviceOperationParams": None},
    ):
        assert pet.turnOnOffLed(requests.Session(), True) is True

    # turnOnOffLed outer exception
    with patch(
        "custom_components.tryfi.pytryfi.common.query.turnOnOffLed",
        side_effect=Exception("API error"),
    ):
        assert pet.turnOnOffLed(requests.Session(), True) is False

    # setLostDogMode success
    with patch(
        "custom_components.tryfi.pytryfi.common.query.setLostDogMode",
        return_value={
            "updateDeviceOperationParams": {
                "moduleId": "FC3001",
                "info": {"buildId": "1.0", "batteryPercent": "90"},
                "operationParams": {
                    "ledOffAt": None,
                    "ledEnabled": True,
                    "mode": "LOST_DOG",
                },
                "ledColor": {"name": "Red", "hexCode": "#FF0000"},
                "lastConnectionState": {
                    "__typename": "ConnectedToCellular",
                    "date": "2026-06-26T00:00:00.000Z",
                    "signalStrengthPercent": 80,
                },
                "nextLocationUpdateExpectedBy": "2026-06-26T01:00:00.000Z",
            }
        },
    ):
        assert pet.setLostDogMode(requests.Session(), True) is True

    # setLostDogMode inner exception
    with patch(
        "custom_components.tryfi.pytryfi.common.query.setLostDogMode",
        return_value={"updateDeviceOperationParams": None},
    ):
        assert pet.setLostDogMode(requests.Session(), True) is True

    # setLostDogMode outer exception
    with patch(
        "custom_components.tryfi.pytryfi.common.query.setLostDogMode",
        side_effect=Exception("API error"),
    ):
        assert pet.setLostDogMode(requests.Session(), True) is False


def test_pet_properties_and_getters_coverage():
    """Test remaining FiPet properties and getters."""
    pet = FiPet("test-pet-props")
    pet_json = {
        "name": "Max",
        "yearOfBirth": 2020,
        "monthOfBirth": 5,
        "dayOfBirth": 15,
        "gender": "MALE",
        "weight": 25.4,
        "breed": {"name": "Golden Retriever"},
        "photos": {"first": {"image": {"fullSize": "http://example.com/photo.jpg"}}},
        "device": {
            "id": "dev-999",
            "moduleId": "FC3001",
            "info": {"buildId": "1.0", "batteryPercent": "95"},
            "operationParams": {
                "ledOffAt": None,
                "ledEnabled": False,
                "mode": "NORMAL",
            },
            "ledColor": {"name": "Yellow", "hexCode": "#FFFF00"},
            "lastConnectionState": {
                "__typename": "ConnectedToCellular",
                "date": "2026-06-26T00:00:00.000Z",
                "signalStrengthPercent": 90,
            },
            "nextLocationUpdateExpectedBy": "2026-06-26T01:00:00.000Z",
        },
    }
    pet.setPetDetailsJSON(pet_json)

    assert pet.name == "Max"
    assert pet.yearOfBirth == 2020
    assert pet.monthOfBirth == 5
    assert pet.dayOfBirth == 15
    assert pet.getBirthDate() == datetime.datetime(2020, 5, 15)
    assert pet.gender == "MALE"
    assert pet.weight == 25.4
    assert pet.breed == "Golden Retriever"
    assert pet.photoLink == "http://example.com/photo.jpg"
    assert pet.locationNextEstimatedUpdate is not None
    assert pet.isLost is False
    pet._connectionSignalStrength = 90
    assert pet.signalStrength == 90

    # Test photo default when missing
    pet_json_no_photo = dict(pet_json)
    pet_json_no_photo["photos"] = {}
    pet.setPetDetailsJSON(pet_json_no_photo)
    assert pet.photoLink == ""

    # Test all behavior metric properties
    pet._weeklyBarkingCount = 10
    pet._weeklyBarkingDuration = 20
    pet._monthlyBarkingCount = 30
    pet._monthlyBarkingDuration = 60

    pet._weeklyLickingCount = 11
    pet._weeklyLickingDuration = 21
    pet._monthlyLickingCount = 31
    pet._monthlyLickingDuration = 61

    pet._weeklyScratchingCount = 12
    pet._weeklyScratchingDuration = 22
    pet._monthlyScratchingCount = 32
    pet._monthlyScratchingDuration = 62

    pet._weeklyEatingCount = 13
    pet._weeklyEatingDuration = 23
    pet._monthlyEatingCount = 33
    pet._monthlyEatingDuration = 63

    pet._weeklyDrinkingCount = 14
    pet._weeklyDrinkingDuration = 24
    pet._monthlyDrinkingCount = 34
    pet._monthlyDrinkingDuration = 64

    assert pet.weeklyBarkingCount == 10
    assert pet.weeklyBarkingDuration == 20
    assert pet.monthlyBarkingCount == 30
    assert pet.monthlyBarkingDuration == 60

    assert pet.weeklyLickingCount == 11
    assert pet.weeklyLickingDuration == 21
    assert pet.monthlyLickingCount == 31
    assert pet.monthlyLickingDuration == 61

    assert pet.weeklyScratchingCount == 12
    assert pet.weeklyScratchingDuration == 22
    assert pet.monthlyScratchingCount == 32
    assert pet.monthlyScratchingDuration == 62

    assert pet.weeklyEatingCount == 13
    assert pet.weeklyEatingDuration == 23
    assert pet.monthlyEatingCount == 33
    assert pet.monthlyEatingDuration == 63

    assert pet.weeklyDrinkingCount == 14
    assert pet.weeklyDrinkingDuration == 24
    assert pet.monthlyDrinkingCount == 34
    assert pet.monthlyDrinkingDuration == 64


class TestBehaviorAuthBackoff:
    """A collar refused health trends stops costing calls, without affecting others."""

    def _pet(self, name="TestPet"):
        pet = FiPet("pet-1")
        pet._name = name
        return pet

    def test_success_resets_the_counter(self):
        pet = self._pet()
        pet._behaviorAuthFailures = 2
        with patch(
            "custom_components.tryfi.pytryfi.common.query.getPetHealthTrends",
            return_value={"behaviorTrends": []},
        ):
            pet.updateBehaviorStats(requests.Session())
        assert pet._behaviorAuthFailures == 0
        assert pet._behaviorAuthRetryAt is None

    def test_one_refusal_asks_once_not_three_times(self):
        """The refusal is per collar, so WEEK/MONTH fail the same way."""
        pet = self._pet()
        with patch(
            "custom_components.tryfi.pytryfi.common.query.getPetHealthTrends",
            side_effect=ApiNotAuthorizedError("GraphQL: Unauthorized"),
        ) as mocked:
            pet.updateBehaviorStats(requests.Session())
        assert mocked.call_count == 1

    def test_repeated_refusals_start_a_backoff(self):
        pet = self._pet()
        with patch(
            "custom_components.tryfi.pytryfi.common.query.getPetHealthTrends",
            side_effect=ApiNotAuthorizedError("GraphQL: Unauthorized"),
        ) as mocked:
            for _ in range(BEHAVIOR_AUTH_FAILURE_LIMIT):
                pet.updateBehaviorStats(requests.Session())
            assert pet._behaviorAuthRetryAt is not None
            calls_before = mocked.call_count
            # While the backoff is live, no further calls are made.
            pet.updateBehaviorStats(requests.Session())
            assert mocked.call_count == calls_before

    def test_calls_resume_after_the_backoff_expires(self):
        pet = self._pet()
        pet._behaviorAuthRetryAt = datetime.datetime.now(
            datetime.timezone.utc
        ) - datetime.timedelta(seconds=1)
        pet._behaviorAuthFailures = BEHAVIOR_AUTH_FAILURE_LIMIT
        with patch(
            "custom_components.tryfi.pytryfi.common.query.getPetHealthTrends",
            return_value={"behaviorTrends": []},
        ) as mocked:
            pet.updateBehaviorStats(requests.Session())
        assert mocked.call_count == 3
        assert pet._behaviorAuthFailures == 0

    def test_backoff_is_per_pet(self):
        """A refused collar must not silence a working one."""
        refused = self._pet("Refused")
        working = self._pet("Working")
        refused._behaviorAuthRetryAt = datetime.datetime.now(
            datetime.timezone.utc
        ) + datetime.timedelta(minutes=10)

        def trends(session, pet_id, period):
            if pet_id == "pet-1":
                raise ApiNotAuthorizedError("GraphQL: Unauthorized")
            return {"behaviorTrends": []}

        with patch(
            "custom_components.tryfi.pytryfi.common.query.getPetHealthTrends",
            side_effect=trends,
        ) as mocked:
            refused.updateBehaviorStats(requests.Session())
            assert mocked.call_count == 0
            working._petId = "pet-2"
            working.updateBehaviorStats(requests.Session())
            assert mocked.call_count == 3


def test_api_not_authorized_error_always_has_a_message():
    """str() of the error is never empty, so log lines do not end at the colon."""
    assert str(ApiNotAuthorizedError())


class TestSecondaryDevice:
    """Fi Ultra collars arrive as a secondaryDevice on the Pet (GitHub Issue #49)."""

    def _pet_json(self):
        pet_json = dict(GRAPHQL_PARTIAL_PET)
        pet_json["secondaryDevice"] = {
            "id": "ULTRA-ID",
            "moduleId": "ULTRA-ID",
            "info": {"buildId": "2.0.0", "batteryPercent": "77", "isCharging": True},
            "operationParams": {
                "ledOffAt": None,
                "ledEnabled": False,
                "mode": "NORMAL",
            },
            "ledColor": {"name": "Red", "hexCode": "#FF0000"},
            "lastConnectionState": {
                "__typename": "ConnectedToCellular",
                "date": "2026-06-26T00:00:00.000Z",
                "signalStrengthPercent": 60,
            },
            "nextLocationUpdateExpectedBy": "2026-06-26T01:00:00.000Z",
        }
        return pet_json

    def test_set_pet_details_parses_secondary_device(self):
        pet = FiPet("test-pet")
        pet.setPetDetailsJSON(self._pet_json())

        assert pet.secondaryDevice is not None
        assert pet.secondaryDevice.deviceId == "ULTRA-ID"
        assert pet.secondaryDevice.batteryPercent == 77
        assert pet.secondaryDevice.isCharging is True
        assert pet.secondaryDevice.connectedTo == "Cellular"
        assert pet.secondaryDevice.connectionSignalStrength == 60
        # The primary collar is unaffected.
        assert pet.device.deviceId == "DEVICEID"

    def test_set_pet_details_without_secondary_device(self):
        pet = FiPet("test-pet")
        pet_json = dict(GRAPHQL_PARTIAL_PET)
        pet_json.pop("secondaryDevice", None)
        pet.setPetDetailsJSON(pet_json)
        assert pet.secondaryDevice is None

    def test_update_all_details_parses_secondary_device(self):
        pet = FiPet("test-pet")
        pet._device = FiDevice("device-id")
        with (
            patch(
                "custom_components.tryfi.pytryfi.common.query.getPetAllInfo",
                return_value=self._pet_json(),
            ),
            patch.object(pet, "updateBehaviorStats"),
        ):
            pet.updateAllDetails(requests.Session())

        assert pet.secondaryDevice is not None
        assert pet.secondaryDevice.batteryPercent == 77

    def test_update_all_details_clears_removed_secondary_device(self):
        pet = FiPet("test-pet")
        pet._device = FiDevice("device-id")
        pet._secondaryDevice = FiDevice("stale")
        pet_json = dict(GRAPHQL_PARTIAL_PET)
        pet_json.pop("secondaryDevice", None)
        with (
            patch(
                "custom_components.tryfi.pytryfi.common.query.getPetAllInfo",
                return_value=pet_json,
            ),
            patch.object(pet, "updateBehaviorStats"),
        ):
            pet.updateAllDetails(requests.Session())
        assert pet.secondaryDevice is None
