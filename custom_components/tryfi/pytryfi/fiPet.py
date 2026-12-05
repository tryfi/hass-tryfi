import calendar
import datetime
from dataclasses import dataclass
import logging
import requests
from .common import query
from .const import PET_ACTIVITY_ONGOINGWALK
from .fiDevice import FiDevice
from .common.response_handlers import parse_fi_date
from .exceptions import ApiNotAuthorizedError

LOGGER = logging.getLogger(__name__)

# A collar can be permanently refused health trends while the rest of the
# account works (TryFi answers 200 with a GraphQL "Unauthorized"). Retrying it
# every poll costs three calls per cycle indefinitely, so stop asking that
# collar after repeated refusals and try again later. State is per pet, so a
# refusal for one never suppresses another.
BEHAVIOR_AUTH_FAILURE_LIMIT = 3
BEHAVIOR_AUTH_BACKOFF = datetime.timedelta(minutes=30)


@dataclass(frozen=True)
class BehaviorRefresh:
    """Outcome of an attempted behavior refresh."""

    error_type: str | None = None


class FiPet(object):
    def __init__(self, petId):
        self._petId = petId
        self._behaviorAuthFailures = 0
        self._behaviorAuthRetryAt = None
        self._name = None
        self._yearOfBirth = None
        self._monthOfBirth = None
        self._gender = None
        self._currPlaceName = None
        self._currPlaceAddress = None
        self._device = None
        self._secondaryDevice = None
        self._weight = None
        self._lastUpdated = None
        self._locationLastUpdate = None
        self._posAccuracy = None

        # Initialize behavior metrics (Series 3+ only)
        self._dailyBarkingCount = 0
        self._dailyBarkingDuration = 0
        self._weeklyBarkingCount = 0
        self._weeklyBarkingDuration = 0
        self._monthlyBarkingCount = 0
        self._monthlyBarkingDuration = 0

        self._dailyLickingCount = 0
        self._dailyLickingDuration = 0
        self._weeklyLickingCount = 0
        self._weeklyLickingDuration = 0
        self._monthlyLickingCount = 0
        self._monthlyLickingDuration = 0

        self._dailyScratchingCount = 0
        self._dailyScratchingDuration = 0
        self._weeklyScratchingCount = 0
        self._weeklyScratchingDuration = 0
        self._monthlyScratchingCount = 0
        self._monthlyScratchingDuration = 0

        self._dailyEatingCount = 0
        self._dailyEatingDuration = 0
        self._weeklyEatingCount = 0
        self._weeklyEatingDuration = 0
        self._monthlyEatingCount = 0
        self._monthlyEatingDuration = 0

        self._dailyDrinkingCount = 0
        self._dailyDrinkingDuration = 0
        self._weeklyDrinkingCount = 0
        self._weeklyDrinkingDuration = 0
        self._monthlyDrinkingCount = 0
        self._monthlyDrinkingDuration = 0

    def setPetDetailsJSON(self, petJSON: dict):
        self._name = petJSON.get("name")
        self._yearOfBirth = petJSON["yearOfBirth"]
        self._monthOfBirth = int(petJSON["monthOfBirth"])
        self._dayOfBirth = int(petJSON["dayOfBirth"])
        self._gender = petJSON.get("gender")
        self._weight = float(petJSON["weight"]) if "weight" in petJSON else None
        self._breed = petJSON["breed"].get("name") if "breed" in petJSON else None
        try:
            self._photoLink = petJSON["photos"]["first"]["image"]["fullSize"]
        except Exception:
            LOGGER.warning("Cannot find photo of your pet. Defaulting to empty string.")
            self._photoLink = ""
        self._device = FiDevice(petJSON["device"]["id"])
        self._device.setDeviceDetailsJSON(petJSON["device"])

        secondaryDeviceJSON = petJSON.get("secondaryDevice")
        if secondaryDeviceJSON:
            self._secondaryDevice = FiDevice(secondaryDeviceJSON.get("id"))
            self._secondaryDevice.setDeviceDetailsJSON(secondaryDeviceJSON)
        else:
            self._secondaryDevice = None

        self._lastUpdated = datetime.datetime.now()

    def __str__(self):
        return f"Last Updated - {self.lastUpdated} - Pet ID: {self.petId} Name: {self.name} Is Lost: {self.isLost} ActivityType: {self.activityType} Located: {self.currLatitude},{self.currLongitude} Last Updated: {self.currStartTime}\n \
            using Device/Collar: {self._device}"

    # set the Pet's current location details
    def setCurrentLocation(self, activityJSON):
        activityType = activityJSON["__typename"]
        self._activityType = activityType
        self._areaName = activityJSON["areaName"]
        self._locationLastUpdate = parse_fi_date(activityJSON["lastReportTimestamp"])
        if activityType == PET_ACTIVITY_ONGOINGWALK:
            currentLocation = activityJSON["positions"][-1]
            self._posAccuracy = (
                currentLocation["errorRadius"]
                if "errorRadius" in currentLocation
                else None
            )
            currentPosition = currentLocation["position"]
        else:  # OngoingRest
            currentPosition = activityJSON["position"]
            if "place" in activityJSON and activityJSON["place"] is not None:
                self._posAccuracy = activityJSON["place"]["radius"]
            else:
                self._posAccuracy = 0

        self._currLongitude = currentPosition["longitude"]
        self._currLatitude = currentPosition["latitude"]
        self._currStartTime = datetime.datetime.fromisoformat(
            activityJSON["start"].replace("Z", "+00:00")
        )

        if "place" in activityJSON and activityJSON["place"] is not None:
            self._currPlaceName = activityJSON["place"]["name"]
            self._currPlaceAddress = activityJSON["place"]["address"]
        else:
            self._currPlaceName = None
            self._currPlaceAddress = None
        self._lastUpdated = datetime.datetime.now()

    # set the Pet's current steps, goals and distance details for daily, weekly and monthly
    def setStats(self, activityJSONDaily, activityJSONWeekly, activityJSONMonthly):
        # distance is in metres
        def summary_values(stepObject):
            if not stepObject:
                return None, None, None
            summary = stepObject.get("stepSummary") or {}
            goal = summary.get("stepGoal")
            steps = summary.get("totalSteps")
            distance = summary.get("totalWalkDistanceMeters")
            return (
                int(goal) if goal is not None else None,
                int(steps) if steps is not None else None,
                float(distance) if distance is not None else None,
            )

        now = datetime.datetime.now()
        (
            self._dailyGoal,
            self._dailySteps,
            self._dailyTotalDistance,
        ) = summary_values(activityJSONDaily)
        if activityJSONWeekly:
            (
                self._weeklyGoal,
                self._weeklySteps,
                self._weeklyTotalDistance,
            ) = summary_values(activityJSONWeekly)
            # Fi's API may return stepGoal=None for weekly/monthly summaries;
            # fall back to scaling the daily goal when available.
            if self._weeklyGoal is None and self._dailyGoal is not None:
                self._weeklyGoal = self._dailyGoal * 7
        if activityJSONMonthly:
            (
                self._monthlyGoal,
                self._monthlySteps,
                self._monthlyTotalDistance,
            ) = summary_values(activityJSONMonthly)
            if self._monthlyGoal is None and self._dailyGoal is not None:
                days_in_month = calendar.monthrange(now.year, now.month)[1]
                self._monthlyGoal = self._dailyGoal * days_in_month

        self._lastUpdated = now

    # Update the Stats of the pet
    def updateStats(self, sessionId: requests.Session):
        try:
            pStatsJSON = query.getCurrentPetStats(sessionId, self.petId)
            self.setStats(
                pStatsJSON["dailyStat"],
                pStatsJSON["weeklyStat"],
                pStatsJSON["monthlyStat"],
            )
            return True
        except Exception as e:
            LOGGER.error(f"Could not update stats for Pet {self.name}.\n{e}")
            return False

    def _extractSleep(self, restObject: dict | None) -> tuple[int | None, int | None]:
        if restObject is None:
            return None, None
        if "restSummary" not in restObject:
            LOGGER.warning("Can't extract sleep because restSummary is missing")
            return None, None
        restSummary = restObject["restSummary"]
        if restSummary is None:
            LOGGER.debug("Sleep data is unavailable in the rest feed")
            return None, None
        if not isinstance(restSummary, dict):
            LOGGER.warning("Can't extract sleep because restSummary is malformed")
            return None, None
        if not restSummary:
            LOGGER.debug("Sleep data is unavailable in the rest feed")
            return None, None
        sleep = restSummary.get("sleepSecondsTotal")
        nap = restSummary.get("napSecondsTotal")
        sleep = int(sleep) if sleep is not None else 0
        nap = int(nap) if nap is not None else 0
        return sleep, nap

    # Update the Stats of the pet
    def updateRestStats(self, sessionId: requests.Session):
        pRestStatsJSON = None
        try:
            pRestStatsJSON = query.getCurrentPetRestStats(sessionId, self.petId)
            self._dailySleep, self._dailyNap = self._extractSleep(
                pRestStatsJSON["dailyStat"]
            )
            self._weeklySleep, self._weeklyNap = self._extractSleep(
                pRestStatsJSON["weeklyStat"]
            )
            self._monthlySleep, self._monthlyNap = self._extractSleep(
                pRestStatsJSON["monthlyStat"]
            )
            return True
        except Exception as e:
            LOGGER.error(
                f"Could not update rest stats for Pet {self.name}\n{pRestStatsJSON}.\n{e}",
                exc_info=True,
            )
            return False

    # Update the Pet's GPS location
    def updatePetLocation(self, sessionId: requests.Session):
        try:
            pLocJSON = query.getCurrentPetLocation(sessionId, self.petId)
            self.setCurrentLocation(pLocJSON)
            return True
        except Exception as e:
            LOGGER.error(f"Could not update Pet: {self.name}'s location.\n{e}")
            return False

    # Update the device/collar details for this pet
    def updateDeviceDetails(self, sessionId: requests.Session):
        try:
            deviceJSON = query.getDevicedetails(sessionId, self.petId)
            self.device.setDeviceDetailsJSON(deviceJSON["device"])
            return True
        except Exception as e:
            LOGGER.error(
                f"Could not update Device/Collar information for Pet: {self.name}\n{e}"
            )
            return False

    # Update all details regarding this pet
    def updateAllDetails(self, session: requests.Session) -> BehaviorRefresh | None:
        petJson = query.getPetAllInfo(session, self.petId)
        self.device.setDeviceDetailsJSON(petJson["device"])
        secondaryDeviceJSON = petJson.get("secondaryDevice")
        if secondaryDeviceJSON:
            if self._secondaryDevice is None:
                self._secondaryDevice = FiDevice(secondaryDeviceJSON.get("id"))
            self._secondaryDevice.setDeviceDetailsJSON(secondaryDeviceJSON)
        else:
            self._secondaryDevice = None
        self.setCurrentLocation(petJson["ongoingActivity"])
        self.setStats(
            petJson["dailyStepStat"],
            petJson["weeklyStepStat"],
            petJson["monthlyStepStat"],
        )
        self._dailySleep, self._dailyNap = self._extractSleep(petJson["dailySleepStat"])
        self._weeklySleep, self._weeklyNap = self._extractSleep(
            petJson["weeklySleepStat"]
        )
        self._monthlySleep, self._monthlyNap = self._extractSleep(
            petJson["monthlySleepStat"]
        )

        if self.device.supportsAdvancedBehaviorStats():
            # Try to fetch behavior data for Series 3+ collars
            try:
                return self.updateBehaviorStats(session)
            except Exception as e:
                LOGGER.warning(
                    f"Could not update behavior stats for Pet {self.name}.\n{e}"
                )
                return BehaviorRefresh(type(e).__name__)
        return None

    # Update behavior stats for Series 3+ collars
    def updateBehaviorStats(
        self, sessionId: requests.Session
    ) -> BehaviorRefresh | None:
        """Update behavior statistics for Series 3+ collars."""
        now = datetime.datetime.now(datetime.timezone.utc)
        if self._behaviorAuthRetryAt is not None and now < self._behaviorAuthRetryAt:
            return None
        error_type = None
        for period in ["DAY", "WEEK", "MONTH"]:
            try:
                healthTrendsJSON = query.getPetHealthTrends(
                    sessionId, self.petId, period
                )
                behavior_trends = healthTrendsJSON.get("behaviorTrends", [])
                self.setBehaviorStatsFromTrends(behavior_trends, period)
                self._behaviorAuthFailures = 0
                self._behaviorAuthRetryAt = None
            except ApiNotAuthorizedError as e:
                # The refusal is per collar, not per period, so the remaining
                # periods fail identically; ask once per cycle, not three times.
                self._behaviorAuthFailures += 1
                if self._behaviorAuthFailures >= BEHAVIOR_AUTH_FAILURE_LIMIT:
                    self._behaviorAuthRetryAt = now + BEHAVIOR_AUTH_BACKOFF
                    LOGGER.warning(
                        f"Behavior trends for {self.name} refused "
                        f"{self._behaviorAuthFailures} times in a row: {e}. "
                        f"Not asking again for {BEHAVIOR_AUTH_BACKOFF}."
                    )
                else:
                    LOGGER.warning(
                        f"Could not fetch {period} behavior trends for {self.name}: {e}"
                    )
                return BehaviorRefresh(error_type or type(e).__name__)
            except Exception as e:
                LOGGER.warning(
                    f"Could not fetch {period} behavior trends for {self.name}: {e}"
                )
                error_type = error_type or type(e).__name__
        return BehaviorRefresh(error_type)

    def _parseBehaviorDuration(self, input: str) -> int:
        # examples: '1hr 5min', '46min', '1.5hr', '<1min', '10.1'
        if input.startswith("<"):
            return 0
        elif "hr " in input and "min" in input:
            parts = input.split()
            hours = 0
            minutes = 0
            for part in parts:
                if part.endswith("hr"):
                    hours = float(part.replace("hr", ""))
                elif part.endswith("min"):
                    minutes = float(part.replace("min", ""))
            return round(hours * 60 + minutes)
        elif input.endswith("min"):
            return round(float(input.replace("min", "")))
        elif input.endswith("hr"):
            return round(float(input.replace("hr", "")) * 60)
        else:
            return round(float(input))

    def setBehaviorStatsFromTrends(self, behaviorTrends, period: str = "DAY"):
        """Parse behavior data from health trends API."""
        PERIOD_PREFIX_MAP = {
            "DAY": "daily",
            "WEEK": "weekly",
            "MONTH": "monthly",
        }
        prefix = PERIOD_PREFIX_MAP.get(period, "daily")

        # Map from API trend title to our attribute name fragment.
        # The API no longer exposes a stable `id` on health trends (v3.128.0);
        # the human-readable `title` is the only identifier returned.
        BEHAVIOR_MAP = {
            "barking": "Barking",
            "licking": "Licking",
            "cleaning_self": "Licking",
            "scratching": "Scratching",
            "eating": "Eating",
            "drinking": "Drinking",
        }

        # Reset metrics for this period
        for attr_suffix in set(BEHAVIOR_MAP.values()):
            setattr(self, f"_{prefix}{attr_suffix}Count", 0)
            setattr(self, f"_{prefix}{attr_suffix}Duration", 0)

        for trend in behaviorTrends:
            if not isinstance(trend, dict):
                LOGGER.warning(
                    f"Found non-dict item ('{type(trend)}') in behaviorTrends. Skipping."
                )
                continue

            title = trend.get("title", "")
            summary = trend.get("summaryComponents", {})

            # Extract events count
            events_summary = summary.get("eventsSummary")
            events_count = 0
            if events_summary is None:
                # This will be None when the collar doesn't support the stat
                continue
            if events_summary and "event" in events_summary:
                events_count = round(float(events_summary.split()[0]))

            # Extract duration
            duration_summary = summary.get("durationSummary")
            duration_minutes = 0
            if duration_summary:
                duration_minutes = self._parseBehaviorDuration(duration_summary)

            # Identify the behavior by its title (e.g. "Barking" -> "Barking")
            behavior_key = title.strip().lower()
            attr_suffix = BEHAVIOR_MAP.get(behavior_key)
            if attr_suffix:
                setattr(self, f"_{prefix}{attr_suffix}Count", events_count)
                setattr(self, f"_{prefix}{attr_suffix}Duration", duration_minutes)

    def setWeight(self, session: requests.Session, weight_kg: float):
        try:
            updated_weight = query.updatePetWeight(session, self.petId, weight_kg)
            self._weight = float(updated_weight)
            return True
        except Exception as e:
            LOGGER.error(f"Could not update weight for Pet {self.name}.\n{e}")
            return False

    # set the color code of the led light on the pet collar
    def setLedColorCode(self, session: requests.Session, colorCode):
        try:
            moduleId = self.device.moduleId
            ledColorCode = int(colorCode)
            setColorJSON = query.setLedColor(session, moduleId, ledColorCode)
            try:
                self.device.setDeviceDetailsJSON(setColorJSON["setDeviceLed"])
            except Exception as e:
                LOGGER.warning(
                    f"Updated LED Color but could not get current status for Pet: {self.name}\nException: {e}"
                )
            return True
        except Exception as e:
            LOGGER.error(f"Could not complete Led Color request:\n{e}")
            return False

    # turn on or off the led light. action = True will enable the light, false turns off the light
    def turnOnOffLed(self, sessionId, action):
        try:
            moduleId = self.device.moduleId
            onOffResponse = query.turnOnOffLed(sessionId, moduleId, action)
            try:
                self.device.setDeviceDetailsJSON(
                    onOffResponse["updateDeviceOperationParams"]
                )
            except Exception:
                LOGGER.warning(
                    f"Action: {action} was successful however unable to get current status for Pet: {self.name}"
                )
            return True
        except Exception as e:
            LOGGER.error(f"Could not complete LED request:\n{e}")
            return False

    # set the lost dog mode to Normal or Lost Dog. Action is true for lost dog and false for normal (not lost)
    def setLostDogMode(self, sessionId, action):
        try:
            moduleId = self.device.moduleId
            petModeResponse = query.setLostDogMode(sessionId, moduleId, action)
            try:
                self.device.setDeviceDetailsJSON(
                    petModeResponse["updateDeviceOperationParams"]
                )
            except Exception:
                LOGGER.warning(
                    f"Action: {action} was successful however unable to get current status for Pet: {self.name}"
                )
            return True
        except Exception as e:
            LOGGER.error(
                f"Could not complete turn on/off light where ledEnable is {action}.\nException: {e}"
            )
            return False

    @property
    def device(self):
        return self._device

    @property
    def secondaryDevice(self):
        return self._secondaryDevice

    @property
    def petId(self):
        return self._petId

    @property
    def name(self):
        return self._name

    @property
    def yearOfBirth(self):
        return self._yearOfBirth

    @property
    def monthOfBirth(self):
        return self._monthOfBirth

    @property
    def dayOfBirth(self):
        return self._dayOfBirth

    @property
    def gender(self):
        return self._gender

    @property
    def weight(self):
        return self._weight

    @property
    def breed(self):
        return self._breed

    @property
    def photoLink(self) -> str | None:
        return self._photoLink

    @property
    def currLongitude(self) -> float | None:
        return self._currLongitude

    @property
    def currLatitude(self) -> float | None:
        return self._currLatitude

    @property
    def positionAccuracy(self) -> float | None:
        return self._posAccuracy

    @property
    def currStartTime(self):
        return self._currStartTime

    @property
    def currPlaceName(self):
        return self._currPlaceName

    @property
    def currPlaceAddress(self):
        return self._currPlaceAddress

    @property
    def dailyGoal(self):
        return self._dailyGoal

    @property
    def dailySteps(self):
        return self._dailySteps

    @property
    def dailyTotalDistance(self):
        return self._dailyTotalDistance

    @property
    def weeklyGoal(self):
        return self._weeklyGoal

    @property
    def weeklySteps(self):
        return self._weeklySteps

    @property
    def weeklyTotalDistance(self):
        return self._weeklyTotalDistance

    @property
    def monthlyGoal(self):
        return self._monthlyGoal

    @property
    def monthlySteps(self):
        return self._monthlySteps

    @property
    def monthlyTotalDistance(self):
        return self._monthlyTotalDistance

    @property
    def dailySleep(self):
        return self._dailySleep

    @property
    def weeklySleep(self):
        return self._weeklySleep

    @property
    def monthlySleep(self):
        return self._monthlySleep

    @property
    def dailyNap(self):
        return self._dailyNap

    @property
    def weeklyNap(self):
        return self._weeklyNap

    @property
    def monthlyNap(self):
        return self._monthlyNap

    @property
    def locationLastUpdate(self):
        return self._locationLastUpdate

    @property
    def locationNextEstimatedUpdate(self):
        return self._device._nextLocationUpdatedExpectedBy

    @property
    def lastUpdated(self):
        return self._lastUpdated

    @property
    def isLost(self):
        return self.device.isLost

    @property
    def activityType(self):
        return self._activityType

    @property
    def areaName(self):
        return self._areaName

    @property
    def signalStrength(self):
        return self._connectionSignalStrength

    def getCurrPlaceName(self):
        return self.currPlaceName

    def getCurrPlaceAddress(self):
        return self.currPlaceAddress

    def getActivityType(self):
        return self.activityType

    def getBirthDate(self):
        return datetime.datetime(self.yearOfBirth, self.monthOfBirth, self.dayOfBirth)

    def getDailySteps(self):
        return self.dailySteps

    def getDailyGoal(self):
        return self.dailyGoal

    def getDailyDistance(self):
        return self.dailyTotalDistance

    def getWeeklySteps(self):
        return self.weeklySteps

    def getWeeklyGoal(self):
        return self.weeklyGoal

    def getWeeklyDistance(self):
        return self.weeklyTotalDistance

    def getMonthlySteps(self):
        return self.monthlySteps

    def getMonthlyGoal(self):
        return self.monthlyGoal

    def getMonthlyDistance(self):
        return self.monthlyTotalDistance

    # Behavior properties (Series 3+ only)
    @property
    def dailyBarkingCount(self):
        return self._dailyBarkingCount

    @property
    def dailyBarkingDuration(self):
        return self._dailyBarkingDuration

    @property
    def weeklyBarkingCount(self):
        return self._weeklyBarkingCount

    @property
    def weeklyBarkingDuration(self):
        return self._weeklyBarkingDuration

    @property
    def monthlyBarkingCount(self):
        return self._monthlyBarkingCount

    @property
    def monthlyBarkingDuration(self):
        return self._monthlyBarkingDuration

    @property
    def dailyLickingCount(self):
        return self._dailyLickingCount

    @property
    def dailyLickingDuration(self):
        return self._dailyLickingDuration

    @property
    def weeklyLickingCount(self):
        return self._weeklyLickingCount

    @property
    def weeklyLickingDuration(self):
        return self._weeklyLickingDuration

    @property
    def monthlyLickingCount(self):
        return self._monthlyLickingCount

    @property
    def monthlyLickingDuration(self):
        return self._monthlyLickingDuration

    @property
    def dailyScratchingCount(self):
        return self._dailyScratchingCount

    @property
    def dailyScratchingDuration(self):
        return self._dailyScratchingDuration

    @property
    def weeklyScratchingCount(self):
        return self._weeklyScratchingCount

    @property
    def weeklyScratchingDuration(self):
        return self._weeklyScratchingDuration

    @property
    def monthlyScratchingCount(self):
        return self._monthlyScratchingCount

    @property
    def monthlyScratchingDuration(self):
        return self._monthlyScratchingDuration

    @property
    def dailyEatingCount(self):
        return self._dailyEatingCount

    @property
    def dailyEatingDuration(self):
        return self._dailyEatingDuration

    @property
    def weeklyEatingCount(self):
        return self._weeklyEatingCount

    @property
    def weeklyEatingDuration(self):
        return self._weeklyEatingDuration

    @property
    def monthlyEatingCount(self):
        return self._monthlyEatingCount

    @property
    def monthlyEatingDuration(self):
        return self._monthlyEatingDuration

    @property
    def dailyDrinkingCount(self):
        return self._dailyDrinkingCount

    @property
    def dailyDrinkingDuration(self):
        return self._dailyDrinkingDuration

    @property
    def weeklyDrinkingCount(self):
        return self._weeklyDrinkingCount

    @property
    def weeklyDrinkingDuration(self):
        return self._weeklyDrinkingDuration

    @property
    def monthlyDrinkingCount(self):
        return self._monthlyDrinkingCount

    @property
    def monthlyDrinkingDuration(self):
        return self._monthlyDrinkingDuration
