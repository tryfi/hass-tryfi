"""Support for TryFi sensors."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from custom_components.tryfi.pytryfi.fiPet import FiPet
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfLength,
    UnitOfMass,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    MANUFACTURER,
    MODEL,
    SENSOR_STATS_BY_TIME,
    SENSOR_STATS_BY_TYPE,
)
from .pytryfi import PyTryFi
from .pytryfi.fiWifiNetwork import FiWifiNetwork

_LOGGER = logging.getLogger(__name__)

# Counters that reset at the start of their period, so they need a last_reset.
PERIOD_COUNTER_TYPES = frozenset({"STEPS", "DISTANCE"})


@dataclass(frozen=True, kw_only=True)
class PetSensorEntityDescription(SensorEntityDescription):
    """A generic sensor that reads a value from the pet.

    ``attr_name`` defaults to ``key``. ``compute`` derives the value from the
    pet when it is more than a plain attribute lookup, and ``options`` lists
    the allowed states of an enum sensor.
    """

    attr_name: str | None = None
    compute: Callable[[Any], Any] | None = None
    options: list[str] | None = None


@dataclass(frozen=True, kw_only=True)
class DeviceSensorEntityDescription(SensorEntityDescription):
    """A generic sensor that reads a value from one of the pet's collars.

    The values live on the device rather than the pet, and each collar slot
    (see ``DEVICE_SLOTS``) gets its own copy. ``attr_name`` defaults to ``key``.
    """

    attr_name: str | None = None
    compute: Callable[[Any], Any] | None = None


def _pet_age(pet: Any) -> int | None:
    """Return the pet's age in whole years, or None without a birth year."""
    year_of_birth = getattr(pet, "yearOfBirth", None)
    if not year_of_birth:
        return None
    return datetime.now().year - year_of_birth


def _cellular_signal_strength(device: Any) -> Any:
    """Return the signal strength, which the collar only reports over cellular."""
    if getattr(device, "connectedTo", None) != "Cellular":
        return None
    return device.connectionSignalStrength


# Pet and collar sensors that are neither battery nor period statistics.
# Entity ids are built from the description key, so keys are kept as they
# have always been even where the attribute they read is named differently.
GENERIC_SENSOR_DESCRIPTIONS: tuple[
    PetSensorEntityDescription | DeviceSensorEntityDescription, ...
] = (
    # Pet-level
    PetSensorEntityDescription(
        key="activity_type",
        name="Activity Type",
        device_class=SensorDeviceClass.ENUM,
        icon="mdi:run",
        attr_name="activityType",
        options=["OngoingWalk", "OngoingRest"],
    ),
    PetSensorEntityDescription(
        key="current_place_name",
        name="Current Place Name",
        icon="mdi:map-marker",
        attr_name="currPlaceName",
    ),
    PetSensorEntityDescription(
        key="current_place_address",
        name="Current Place Address",
        icon="mdi:home-map-marker",
        attr_name="currPlaceAddress",
    ),
    PetSensorEntityDescription(
        key="gender",
        name="Gender",
        icon="mdi:gender-male-female",
    ),
    PetSensorEntityDescription(
        key="weight",
        name="Weight",
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weight",
    ),
    PetSensorEntityDescription(
        key="age",
        name="Age",
        native_unit_of_measurement="years",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:calendar-clock",
        compute=_pet_age,
    ),
    # Collar-level, one set per slot
    DeviceSensorEntityDescription(
        key="connected_to",
        name="Connected To",
        icon="mdi:wifi",
        attr_name="connectedTo",
    ),
    DeviceSensorEntityDescription(
        key="connection_state",
        name="Connection State",
        icon="mdi:connection",
        attr_name="connectionStateType",
    ),
    DeviceSensorEntityDescription(
        key="led_color",
        name="LED Color",
        icon="mdi:palette",
        attr_name="ledColor",
    ),
    DeviceSensorEntityDescription(
        key="module_id",
        name="Module ID",
        icon="mdi:identifier",
        attr_name="moduleId",
    ),
    DeviceSensorEntityDescription(
        key="signal_strength",
        name="Signal Strength",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:signal",
        compute=_cellular_signal_strength,
    ),
)


SENSOR_DESCRIPTIONS: dict[str, SensorEntityDescription] = {
    "battery": SensorEntityDescription(
        key="battery",
        name="Collar Battery Level",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    "steps": SensorEntityDescription(
        key="steps",
        name="Steps",
        native_unit_of_measurement="steps",
        state_class=SensorStateClass.TOTAL,
        icon="mdi:paw",
    ),
    "goal": SensorEntityDescription(
        key="goal",
        name="Goal",
        native_unit_of_measurement="steps",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:paw",
    ),
    "distance": SensorEntityDescription(
        key="distance",
        name="Distance",
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL,
        icon="mdi:map-marker-distance",
    ),
    "sleep": SensorEntityDescription(
        key="sleep",
        name="Sleep",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:sleep",
    ),
    "nap": SensorEntityDescription(
        key="nap",
        name="Nap",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:power-sleep",
    ),
    **{description.key: description for description in GENERIC_SENSOR_DESCRIPTIONS},
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up TryFi sensors from a config entry."""
    coordinator = hass.data[DOMAIN][config_entry.entry_id]
    tryfi: PyTryFi = coordinator.data

    entities: list[SensorEntity] = []

    _LOGGER.info(
        "Setting up TryFi sensors - found %d pets and %d bases",
        len(tryfi.pets),
        len(tryfi.bases),
    )

    # Add pet sensors
    for pet in tryfi.pets:
        _LOGGER.debug("Adding sensors for pet: %s", pet.name)

        # Current stats sensors
        for stat_type in SENSOR_STATS_BY_TYPE:
            for stat_time in SENSOR_STATS_BY_TIME:
                entities.append(PetStatsSensor(coordinator, pet, stat_type, stat_time))

        # One set of sensors per collar slot; secondary is the Fi Ultra.
        slots = ["primary"]
        if getattr(pet, "secondaryDevice", None):
            slots.append("secondary")

        for slot in slots:
            # Battery sensor
            entities.append(TryFiBatterySensor(coordinator, pet, slot))

            # Generic collar-backed sensors
            for description in GENERIC_SENSOR_DESCRIPTIONS:
                if isinstance(description, DeviceSensorEntityDescription):
                    entities.append(
                        PetGenericSensor(coordinator, pet, description, slot)
                    )

        # Pet-level sensors (not tied to a collar slot)
        for description in GENERIC_SENSOR_DESCRIPTIONS:
            if isinstance(description, PetSensorEntityDescription):
                entities.append(PetGenericSensor(coordinator, pet, description))

        # Add sleep quality score sensor
        if hasattr(pet, "device") and pet.device:
            entities.append(PetSleepQualitySensor(coordinator, pet))

            # Add behavior sensors for Series 3+ collars
            if pet.device.supportsAdvancedBehaviorStats():
                _LOGGER.debug(
                    "Adding behavior sensors for Series 3+ collar: %s", pet.name
                )
                for period in ["daily", "weekly", "monthly"]:
                    for behavior in [
                        "barking",
                        "licking",
                        "scratching",
                        "eating",
                        "drinking",
                    ]:
                        entities.append(
                            PetBehaviorSensor(
                                coordinator, pet, behavior, "count", period
                            )
                        )
                        entities.append(
                            PetBehaviorSensor(
                                coordinator, pet, behavior, "duration", period
                            )
                        )

    # Add base sensors
    for base in tryfi.bases:
        _LOGGER.debug("Adding sensors for base: %s", base.name)
        entities.extend(
            [
                TryFiBaseSensor(coordinator, base),
                TryFiBaseDiagnosticSensor(coordinator, base, "WiFi SSID"),
                TryFiBaseDiagnosticSensor(coordinator, base, "Base ID"),
                TryFiBaseDiagnosticSensor(coordinator, base, "Connection Quality"),
            ]
        )

    # Add WiFi network sensors
    known_wifi_ssids: set[str] = set()
    for network in tryfi.wifiNetworks:
        _LOGGER.debug("Adding sensors for WiFi network: %s", network.ssid)
        known_wifi_ssids.add(network.ssid)
        entities.extend(
            [
                TryFiWifiNetworkSensor(coordinator, network, "Status"),
                TryFiWifiNetworkSensor(coordinator, network, "Address"),
            ]
        )

    async_add_entities(entities)

    # Listen for new WiFi networks on coordinator updates
    def _check_new_wifi_networks() -> None:
        new_entities = []
        for network in coordinator.data.wifiNetworks:
            if network.ssid not in known_wifi_ssids:
                known_wifi_ssids.add(network.ssid)
                new_entities.extend(
                    [
                        TryFiWifiNetworkSensor(coordinator, network, "Status"),
                        TryFiWifiNetworkSensor(coordinator, network, "Address"),
                    ]
                )
        if new_entities:
            async_add_entities(new_entities)

    config_entry.async_on_unload(
        coordinator.async_add_listener(_check_new_wifi_networks)
    )


# Collar slots: primary is the pet's `device`, secondary is the Fi Ultra
# (`secondaryDevice`). Primary keeps the legacy entity ids/names.
DEVICE_SLOTS = {
    "primary": {"device_attr": "device", "unique_id_prefix": "", "name_prefix": ""},
    "secondary": {
        "device_attr": "secondaryDevice",
        "unique_id_prefix": "ultra-",
        "name_prefix": "Ultra ",
    },
}


class TryFiSensorBase(CoordinatorEntity, SensorEntity):
    """Base class for TryFi sensors."""

    _attr_has_entity_name = False

    def __init__(
        self,
        coordinator: Any,
        entity_description: SensorEntityDescription | None = None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        if entity_description:
            self.entity_description = entity_description


class TryFiBatterySensor(TryFiSensorBase):
    """Representation of a TryFi battery sensor for a collar slot."""

    def __init__(self, coordinator: Any, pet: Any, slot: str = "primary") -> None:
        """Initialize the battery sensor."""
        super().__init__(coordinator, SENSOR_DESCRIPTIONS["battery"])
        self._pet_id = pet.petId
        self._device_attr = DEVICE_SLOTS[slot]["device_attr"]
        prefix = DEVICE_SLOTS[slot]["unique_id_prefix"]
        self._attr_unique_id = f"{prefix}{pet.petId}-battery"
        self._attr_name = f"{prefix}{pet.name} Collar Battery Level"

    def _device(self) -> Any | None:
        pet = self.coordinator.data.getPet(self._pet_id)
        return getattr(pet, self._device_attr, None) if pet else None

    @property
    def device_info(self) -> dict[str, Any]:
        """Return device information."""
        pet = self.coordinator.data.getPet(self._pet_id)
        return {
            "identifiers": {(DOMAIN, pet.petId)},
            "name": pet.name,
            "manufacturer": MANUFACTURER,
            "model": MODEL,
        }

    @property
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        # TODO: Can coordinator.data ever be None?
        if self.coordinator.data is None:
            return None
        device = self._device()
        if device:
            return device.batteryPercent
        return None

    @property
    def icon(self) -> str:
        """Return the icon to use in the frontend."""
        battery_level = self.native_value
        charging = False

        device = self._device()
        if device:
            charging = device.isCharging

        return icon_for_battery_level(battery_level, charging)


class PetStatsSensor(TryFiSensorBase):
    """Representation of a TryFi pet statistics sensor."""

    def __init__(
        self,
        coordinator: Any,
        pet: Any,
        stat_type: str,
        stat_time: str,
    ) -> None:
        """Initialize the statistics sensor."""
        super().__init__(coordinator)
        self._pet_id = pet.petId
        self._stat_type = stat_type.upper()
        self._stat_time = stat_time.upper()
        self._attr_unique_id = f"{pet.petId}-{stat_time.lower()}-{stat_type.lower()}"
        self._attr_name = f"{pet.name} {stat_time.title()} {stat_type.title()}"

        # Set attributes from description
        if stat_type.lower() in SENSOR_DESCRIPTIONS:
            description = SENSOR_DESCRIPTIONS[stat_type.lower()]
            self.entity_description = description

    @property
    def device_info(self) -> dict[str, Any]:
        """Return device information."""
        pet = self.coordinator.data.getPet(self._pet_id)
        return {
            "identifiers": {(DOMAIN, pet.petId)},
            "name": pet.name,
            "manufacturer": MANUFACTURER,
            "model": MODEL,
        }

    @property
    def last_reset(self) -> datetime | None:
        """Return the start of the current period.

        These counters reset to zero at the start of their period, so they use
        state_class TOTAL. The recorder only starts a new statistics cycle for
        a TOTAL sensor when last_reset changes; without it the first zero point
        is kept forever and every later reset is summed as consumption.
        """
        if self._stat_type not in PERIOD_COUNTER_TYPES:
            return None
        return self._period_start()

    def _period_start(self) -> datetime | None:
        """Return the instant the current period began, in local time."""
        now = dt_util.now()
        if self._stat_time == "DAILY":
            return now.replace(hour=0, minute=0, second=0, microsecond=0)
        if self._stat_time == "WEEKLY":
            start = now - timedelta(days=now.weekday())
            return start.replace(hour=0, minute=0, second=0, microsecond=0)
        if self._stat_time == "MONTHLY":
            return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return None

    @property
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        pet = self.coordinator.data.getPet(self._pet_id)
        if not pet:
            return None

        # Build the attribute name from stat_time and stat_type
        # e.g., "DAILY" + "STEPS" -> "dailySteps"
        attr_name = f"{self._stat_time.lower()}{self._stat_type.title()}"

        # Special case for total distance
        if self._stat_type == "DISTANCE":
            attr_name = f"{self._stat_time.lower()}TotalDistance"

        # Try to get the attribute value
        value = getattr(pet, attr_name, None)

        # Convert distance from meters to kilometers
        if value is not None and self._stat_type == "DISTANCE":
            value = round(value / 1000, 2)

        # Convert sleep/nap from seconds to minutes
        if value is not None and (
            self._stat_type == "SLEEP" or self._stat_type == "NAP"
        ):
            value = round(value / 60, 1)

        return value


class PetGenericSensor(TryFiSensorBase):
    """Representation of a generic TryFi pet sensor.

    The entity description decides where the value comes from: a
    ``DeviceSensorEntityDescription`` reads from the collar slot, a
    ``PetSensorEntityDescription`` from the pet itself.
    """

    def __init__(
        self,
        coordinator: Any,
        pet: Any,
        description: PetSensorEntityDescription | DeviceSensorEntityDescription,
        slot: str = "primary",
    ) -> None:
        """Initialize the generic sensor."""
        self.entity_description = description
        self._pet_id = pet.petId
        key = description.key

        if isinstance(description, DeviceSensorEntityDescription):
            self._device_attr: str | None = DEVICE_SLOTS[slot]["device_attr"]
            sensor_type = DEVICE_SLOTS[slot]["name_prefix"] + description.name
            prefix = DEVICE_SLOTS[slot]["unique_id_prefix"]
        else:
            self._device_attr = None
            sensor_type = description.name
            prefix = ""

        self._attr_unique_id = f"{prefix}{pet.petId}-{key.replace('_', '-').lower()}"
        self._attr_name = f"{pet.name} {sensor_type}"
        super().__init__(coordinator, description)

    def _device(self) -> Any | None:
        pet = self.coordinator.data.getPet(self._pet_id)
        if pet and self._device_attr:
            return getattr(pet, self._device_attr, None)
        return None

    @property
    def device_info(self) -> dict[str, Any]:
        """Return device information."""
        pet = self.coordinator.data.getPet(self._pet_id)
        return {
            "identifiers": {(DOMAIN, pet.petId)},
            "name": pet.name,
            "manufacturer": MANUFACTURER,
            "model": MODEL,
        }

    @property
    def options(self) -> list[str] | None:
        description = self.entity_description
        if isinstance(description, PetSensorEntityDescription):
            return description.options
        return None

    @property
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        description = self.entity_description
        if isinstance(description, DeviceSensorEntityDescription):
            source = self._device()
        else:
            source = self.coordinator.data.getPet(self._pet_id)
        if source is None:
            return None
        if description.compute is not None:
            return description.compute(source)
        return getattr(source, description.attr_name or description.key, None)


class TryFiBaseSensor(TryFiSensorBase):
    """Representation of a TryFi base station sensor."""

    def __init__(self, coordinator: Any, base: Any) -> None:
        """Initialize the base sensor."""
        super().__init__(coordinator)
        self._base_id = base.baseId
        self._attr_unique_id = base.baseId
        self._attr_name = base.name
        self._attr_icon = "mdi:home-circle"

    @property
    def device_info(self) -> dict[str, Any]:
        """Return device information."""
        base = self.coordinator.data.getBase(self._base_id)
        return {
            "identifiers": {(DOMAIN, base.baseId)},
            "name": base.name,
            "manufacturer": MANUFACTURER,
            "model": "TryFi Base Station",
        }

    @property
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        base = self.coordinator.data.getBase(self._base_id)
        if not base:
            return None

        # Return detailed status including health
        if not base.online:
            return "Offline"
        elif hasattr(base, "onlineQuality") and base.onlineQuality == "UNHEALTHY":
            return "Unhealthy"
        else:
            return "Online"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional base station attributes."""
        base = self.coordinator.data.getBase(self._base_id)
        if not base:
            return {}

        attrs = {}

        # Network information
        if hasattr(base, "networkname") and base.networkname:
            attrs["wifi_network"] = base.networkname

        # Connection quality
        if hasattr(base, "onlineQuality"):
            attrs["connection_quality"] = base.onlineQuality

        # Last update time
        if hasattr(base, "lastUpdated"):
            attrs["last_updated"] = base.lastUpdated

        # Timestamp supplied by Fi, independent of the local refresh time.
        if hasattr(base, "infoLastUpdated"):
            attrs["info_last_updated"] = base.infoLastUpdated

        return attrs


class TryFiBaseDiagnosticSensor(TryFiSensorBase):
    """Representation of a TryFi base station diagnostic sensor."""

    def __init__(self, coordinator: Any, base: Any, sensor_type: str) -> None:
        """Initialize the diagnostic sensor."""
        super().__init__(coordinator)
        self._base_id = base.baseId
        self._key = sensor_type
        self._attr_unique_id = f"{base.baseId}-{sensor_type.replace(' ', '-').lower()}"
        self._attr_name = f"{base.name} {sensor_type}"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_icon = self._get_icon()

    def _get_icon(self) -> str:
        """Get icon based on sensor type."""
        icons = {
            "WiFi SSID": "mdi:wifi",
            "Base ID": "mdi:identifier",
            "Connection Quality": "mdi:signal",
        }
        return icons.get(self._key, "mdi:information")

    @property
    def device_info(self) -> dict[str, Any]:
        """Return device information."""
        base = self.coordinator.data.getBase(self._base_id)
        return {
            "identifiers": {(DOMAIN, base.baseId)},
            "name": base.name,
            "manufacturer": MANUFACTURER,
            "model": "TryFi Base Station",
        }

    @property
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        base = self.coordinator.data.getBase(self._base_id)
        if not base:
            return None

        if self._key == "WiFi SSID":
            return getattr(base, "networkname", None)
        elif self._key == "Base ID":
            return getattr(base, "baseId", None)
        elif self._key == "Connection Quality":
            return getattr(base, "onlineQuality", None)

        return None


class PetSleepQualitySensor(TryFiSensorBase):
    """Representation of a TryFi pet sleep quality sensor."""

    def __init__(self, coordinator: Any, pet: Any) -> None:
        """Initialize the sleep quality sensor."""
        super().__init__(coordinator)
        self._pet_id = pet.petId
        self._attr_unique_id = f"{pet.petId}-sleep-quality"
        self._attr_name = f"{pet.name} Sleep Quality Score"
        self._attr_icon = "mdi:sleep"
        self._attr_native_unit_of_measurement = PERCENTAGE
        self._attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def device_info(self) -> dict[str, Any]:
        """Return device information."""
        pet = self.coordinator.data.getPet(self._pet_id)
        return {
            "identifiers": {(DOMAIN, pet.petId)},
            "name": pet.name,
            "manufacturer": MANUFACTURER,
            "model": MODEL,
        }

    @property
    def native_value(self) -> StateType:
        """Calculate sleep quality score based on sleep patterns."""
        pet = self.coordinator.data.getPet(self._pet_id)
        if not pet:
            return None

        # Get daily sleep and nap in seconds from API
        daily_sleep_seconds = getattr(pet, "dailySleep", 0)
        daily_nap_seconds = getattr(pet, "dailyNap", 0)

        if daily_sleep_seconds is None:
            daily_sleep_seconds = 0
        if daily_nap_seconds is None:
            daily_nap_seconds = 0

        # Convert to minutes for calculation
        daily_sleep = daily_sleep_seconds / 60
        daily_nap = daily_nap_seconds / 60

        # Total rest in minutes
        total_rest = daily_sleep + daily_nap

        # Dogs typically need 12-14 hours of sleep per day (720-840 minutes)
        # Puppies and older dogs need more (up to 18-20 hours)
        optimal_rest = 780  # 13 hours as baseline

        if total_rest == 0:
            return 0

        # Calculate score based on how close to optimal
        if total_rest >= optimal_rest:
            # Good amount of rest
            score = min(100, 80 + (total_rest - optimal_rest) / 30)
        else:
            # Less than optimal
            score = max(0, (total_rest / optimal_rest) * 80)

        # Bonus points for good sleep/nap balance
        if daily_sleep > 0 and daily_nap > 0:
            balance_ratio = min(daily_sleep, daily_nap) / max(daily_sleep, daily_nap)
            score = min(100, score + (balance_ratio * 20))

        return round(score)


class PetBehaviorSensor(TryFiSensorBase):
    """Behavior tracking sensor for Series 3+ collars."""

    def __init__(
        self,
        coordinator: Any,
        pet: FiPet,
        behavior_type: str,
        metric_type: str,
        period: str = "daily",
    ) -> None:
        """Initialize the behavior sensor."""
        super().__init__(coordinator)
        self._pet_id = pet.petId
        self._behavior_type = behavior_type
        self._metric_type = metric_type
        self._period = period

        # Create unique ID and name
        self._attr_unique_id = (
            f"tryfi-pet-{pet.petId}-{period}-{behavior_type}-{metric_type}"
        )

        # Create human-readable name
        behavior_name = behavior_type.replace("_", " ").title()
        metric_name = "Count" if metric_type == "count" else "Duration"
        self._attr_name = f"{pet.name} {period.title()} {behavior_name} {metric_name}"

        # Set appropriate icon
        icon_map = {
            "barking": "mdi:dog",
            "licking": "mdi:water",
            "scratching": "mdi:paw",
            "eating": "mdi:food-drumstick",
            "drinking": "mdi:cup-water",
        }
        self._attr_icon = icon_map.get(behavior_type, "mdi:dog")

        # Set units and device class
        if metric_type == "count":
            self._attr_native_unit_of_measurement = "events"
            self._attr_state_class = SensorStateClass.MEASUREMENT
        else:  # duration
            self._attr_native_unit_of_measurement = UnitOfTime.MINUTES
            self._attr_device_class = SensorDeviceClass.DURATION
            self._attr_state_class = SensorStateClass.MEASUREMENT

        # Set device info — only identifiers, so the device registry
        # merges with the main pet device instead of overriding model/name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, pet.petId)},
        )

    def _fipet_attr_name(self) -> str:
        attr_name = f"{self._period}{self._behavior_type.title()}{'Count' if self._metric_type == 'count' else 'Duration'}"

        return attr_name

    @property
    def native_value(self) -> StateType:
        """Return the behavior metric value."""
        pet = self.coordinator.data.getPet(self._pet_id)
        if not pet:
            return None

        # Build attribute name
        attr_name = self._fipet_attr_name()

        # Get the value from the pet object
        value = getattr(pet, attr_name, None)

        # Return 0 if None
        return value if value is not None else 0


class TryFiWifiNetworkSensor(TryFiSensorBase):
    """Representation of a TryFi WiFi network sensor."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: Any, network: FiWifiNetwork, sensor_type: str
    ) -> None:
        """Initialize the WiFi network sensor."""
        super().__init__(coordinator)
        self._ssid = network.ssid
        self._sensor_type = sensor_type
        self._attr_unique_id = f"wifi-{network.ssid}-{sensor_type.lower()}"
        self._attr_name = sensor_type
        self._attr_icon = (
            "mdi:wifi-settings" if sensor_type == "Status" else "mdi:map-marker-outline"
        )

    @property
    def network(self) -> FiWifiNetwork | None:
        """Get the WiFi network object from coordinator data."""
        return self.coordinator.data.getWifiNetwork(self._ssid)

    @property
    def device_info(self) -> dict[str, Any]:
        """Return device information."""
        network = self.network
        if not network:
            return {}
        return {
            "identifiers": {(DOMAIN, f"wifi-{network.ssid}")},
            "name": f"WiFi {network.ssid}",
            "manufacturer": MANUFACTURER,
            "model": "WiFi Network",
        }

    @property
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        network = self.network
        if not network:
            return None

        if self._sensor_type == "Status":
            return network.state
        elif self._sensor_type == "Address":
            return network.addressLabel

        return None


def icon_for_battery_level(battery_level: int | None, charging: bool = False) -> str:
    """Return battery icon based on level and charging status."""
    if battery_level is None:
        return "mdi:battery-unknown"

    if charging:
        return "mdi:battery-charging"

    if battery_level >= 90:
        return "mdi:battery"
    elif battery_level >= 70:
        return "mdi:battery-80"
    elif battery_level >= 50:
        return "mdi:battery-60"
    elif battery_level >= 30:
        return "mdi:battery-40"
    elif battery_level >= 10:
        return "mdi:battery-20"
    else:
        return "mdi:battery-alert"
