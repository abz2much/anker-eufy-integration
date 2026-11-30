"""Doorbell quick responses: the replies a doorbell lists, played by id.

Which doorbells play them is the library's call (``Station.quick_response_support``: the
model's thing description, as the eufy app decides). At setup the doorbell's own list is
read once (``Station.async_quick_responses``) and each reply gets a button named as the
doorbell names it; a list that cannot be read gives no buttons. The ``quick_response``
action on the doorbell's camera plays any reply by its id (a 32-bit int, as the app reads
it). The play is ``Station.async_play_quick_response`` (1706 with the id on the doorbell's
channel, over the local P2P session; verified on an E340 behind a HomeBase 3).
"""

from __future__ import annotations

import logging
from typing import Any, Final, override

import probatio as vol
from homeassistant.components.button import ButtonEntity
from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from anker_eufy_security import (
    CommandRejectedError,
    EufySecurityError,
    QuickResponse,
    QuickResponseUnsupportedError,
)
from anker_eufy_security.devices import Support

from . import errors
from .const import DOMAIN, EXC_SESSION_REPLACED_SEE_REPAIRS
from .coordinator import StationCoordinator
from .entity import EufyDeviceEntity, EufyPushAvailability

_LOGGER = logging.getLogger(__name__)

# The doorbells whose talkback ``play_audio`` sends (proven on an E340).
TALKBACK_MODELS: Final = frozenset({"T8214"})
SERVICE_QUICK_RESPONSE: Final = "quick_response"
ATTR_VOICE_ID: Final = "voice_id"
QUICK_RESPONSE_SCHEMA: Final[dict[str | vol.Marker, Any]] = {
    vol.Required(ATTR_VOICE_ID): vol.All(vol.Coerce(int), vol.Range(min=-(2**31), max=2**31 - 1))
}


def doorbell_channel(coordinator: StationCoordinator, device_sn: str | None) -> int | None:
    """The channel of a paired doorbell that ``play_audio`` talks through; None otherwise."""
    station = coordinator.station
    for device in station.devices:
        if (
            device.device_sn == device_sn
            and device.device_sn[:5] in TALKBACK_MODELS
            and device.device_sn != station.serial
        ):
            return device.channel
    return None


def plays_quick_responses(coordinator: StationCoordinator, device_sn: str | None) -> bool:
    """Whether ``device_sn`` is a paired device whose model plays quick responses."""
    station = coordinator.station
    if device_sn is None or device_sn == station.serial:
        return False
    if not any(device.device_sn == device_sn for device in station.devices):
        return False
    return station.quick_response_support(device_sn).support is not Support.UNKNOWN


async def async_quick_response_buttons(
    coordinator: StationCoordinator,
) -> list[EufyQuickResponseButton]:
    """A button per reply each quick-response doorbell lists; none where the list
    cannot be read (the action still plays by id)."""
    station = coordinator.station
    buttons: list[EufyQuickResponseButton] = []
    for device in station.devices:
        serial = device.device_sn
        if not plays_quick_responses(coordinator, serial):
            continue
        if station.quick_response_list_support(serial).support is Support.UNKNOWN:
            continue
        try:
            responses = await station.async_quick_responses(serial)
        except EufySecurityError as err:
            _LOGGER.warning(
                "%s: could not read the doorbell's quick responses (%s); "
                "no reply buttons until the next reload",
                errors.station_display_name(coordinator),
                err,
            )
            continue
        buttons.extend(EufyQuickResponseButton(coordinator, serial, r) for r in responses)
    return buttons


async def async_play(
    coordinator: StationCoordinator, device_sn: str | None, voice_id: int, target: str
) -> None:
    """Play reply ``voice_id`` at the doorbell; a failure raises a translated error."""
    if not plays_quick_responses(coordinator, device_sn):
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="quick_response_not_a_doorbell"
        )
    assert device_sn is not None
    try:
        await coordinator.station.async_play_quick_response(device_sn, voice_id)
    except QuickResponseUnsupportedError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="quick_response_not_a_doorbell"
        ) from err
    except EufySecurityError as err:
        raise _failed(coordinator, err, target) from err


def _failed(
    coordinator: StationCoordinator, err: EufySecurityError, target: str
) -> HomeAssistantError:
    if errors.is_session_replaced_failure(err):
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=EXC_SESSION_REPLACED_SEE_REPAIRS,
            translation_placeholders={"target": target},
        )
    key = (
        "quick_response_rejected"
        if isinstance(err, CommandRejectedError)
        else "quick_response_no_answer"
    )
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={"station": errors.station_display_name(coordinator)},
    )


async def async_handle_quick_response(entity: EufyDeviceEntity, call: ServiceCall) -> None:
    """The ``quick_response`` action on a camera: only a quick-response doorbell plays."""
    name = entity.name if isinstance(entity.name, str) else SERVICE_QUICK_RESPONSE
    await async_play(entity.coordinator, entity._device_sn, call.data[ATTR_VOICE_ID], name)


class EufyQuickResponseButton(EufyPushAvailability, EufyDeviceEntity, ButtonEntity):
    """Play one reply the doorbell lists."""

    def __init__(
        self, coordinator: StationCoordinator, device_sn: str, response: QuickResponse
    ) -> None:
        super().__init__(coordinator, device_sn, f"quick_response_{response.voice_id}")
        self._attr_translation_key = "quick_response"
        self._serial = device_sn
        self._voice_id = response.voice_id
        self._attr_translation_placeholders = {"reply": response.name or str(response.voice_id)}

    @override
    async def async_press(self) -> None:
        name = self.name if isinstance(self.name, str) else SERVICE_QUICK_RESPONSE
        await async_play(self.coordinator, self._serial, self._voice_id, name)
