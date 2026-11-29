"""Play an audio file at the E340 (T8214) doorbell: talkback.

The file is transcoded to AAC-LC ADTS (16 kHz mono, at most 60 s) with Home
Assistant's ffmpeg, then spoken through the doorbell by the library's
``Station.async_talk`` (start talkback, the frames at real time, end talkback).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, Final

import probatio as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from anker_eufy_security import EufySecurityError
from anker_eufy_security.talkback import MAX_TALK_SECONDS, adts_frames

from . import errors
from .const import DOMAIN
from .entity import EufyDeviceEntity
from .quick_response import doorbell_channel

_ha_ffmpeg_binary: Callable[[HomeAssistant], str] | None
try:
    from homeassistant.components.ffmpeg import get_ffmpeg_manager
except ImportError:
    _ha_ffmpeg_binary = None
else:

    def _manager_binary(hass: HomeAssistant) -> str:
        return get_ffmpeg_manager(hass).binary

    _ha_ffmpeg_binary = _manager_binary

SERVICE_PLAY_AUDIO: Final = "play_audio"
ATTR_MEDIA_PATH: Final = "media_path"
PLAY_AUDIO_SCHEMA: Final[dict[str | vol.Marker, Any]] = {vol.Required(ATTR_MEDIA_PATH): str}

MAX_SECONDS: Final = MAX_TALK_SECONDS
TRANSCODE_TIMEOUT: Final = 30.0


async def async_transcode(hass: HomeAssistant, path: str) -> bytes:
    """``path`` as AAC-LC ADTS, 16 kHz mono, at most 60 s, with Home Assistant's ffmpeg."""
    binary = _ha_ffmpeg_binary(hass) if _ha_ffmpeg_binary is not None else "ffmpeg"
    process = await asyncio.create_subprocess_exec(
        binary,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        path,
        "-t",
        str(MAX_SECONDS),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "aac",
        "-b:a",
        "32k",
        "-f",
        "adts",
        "pipe:1",
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(process.communicate(), TRANSCODE_TIMEOUT)
    except TimeoutError:
        process.kill()
        raise
    if process.returncode != 0 or not out:
        raise ValueError("ffmpeg produced no audio")
    return out


async def async_handle_play_audio(entity: EufyDeviceEntity, call: ServiceCall) -> None:
    """The ``play_audio`` action on a camera: only a talkback doorbell plays."""
    coordinator = entity.coordinator
    device_sn = entity._device_sn
    channel = doorbell_channel(coordinator, device_sn)
    if channel is None or device_sn is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="play_audio_not_a_doorbell"
        )
    path = call.data[ATTR_MEDIA_PATH]
    if not entity.hass.config.is_allowed_path(path):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="play_audio_path_not_allowed",
            translation_placeholders={"path": path},
        )
    try:
        frames = adts_frames(await async_transcode(entity.hass, path))
    except (OSError, ValueError, TimeoutError) as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="play_audio_unreadable",
            translation_placeholders={"path": path},
        ) from err
    try:
        await coordinator.station.async_talk(device_sn, frames)
    except EufySecurityError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="play_audio_failed",
            translation_placeholders={"station": errors.station_display_name(coordinator)},
        ) from err
