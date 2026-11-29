"""An Entry Sensor T8900's tamper state, which the library reads beyond its app data."""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from anker_eufy_security import EufySecurity
from anker_eufy_security.testing import FakeCloud, FakeStation, camera_device
from conftest import add_entry, setup_entry
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.anker_eufy_integration.const import DOMAIN

_ENTRY_SENSOR_SN: Final = "T8900P0000000002"
_CHANNEL: Final = 1
_TAMPER_PARAM: Final = 61015


def _tamper_entity(hass: HomeAssistant) -> str | None:
    for entity in er.async_get(hass).entities.values():
        if (
            entity.platform == DOMAIN
            and entity.domain == "binary_sensor"
            and entity.unique_id.startswith(_ENTRY_SENSOR_SN)
            and entity.original_device_class == BinarySensorDeviceClass.TAMPER
        ):
            return entity.entity_id
    return None


async def _set_up(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    seed: Callable[..., None],
    value: str,
) -> str:
    fake_cloud.devices.append(
        camera_device(_ENTRY_SENSOR_SN, station_sn=fake_station.serial, channel=_CHANNEL)
    )
    fake_station.params[_CHANNEL] = {1550: "0", _TAMPER_PARAM: value}
    seed()
    entry = add_entry(hass)
    assert await setup_entry(hass, entry)
    await hass.async_block_till_done()
    entity_id = _tamper_entity(hass)
    assert entity_id is not None, "the T8900 has a tamper sensor"
    return entity_id


async def test_an_entry_sensor_t8900_shows_tamper_when_taken_off_its_mount(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entity_id = await _set_up(hass, fake_station, fake_cloud, seed_warm_cache, "1")
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON


async def test_an_entry_sensor_t8900_on_its_mount_is_not_tampered(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    entity_id = await _set_up(hass, fake_station, fake_cloud, seed_warm_cache, "0")
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF
