"""Play an audio file at the E340 doorbell (talkback).

Proven on hardware through bropat's eufy-security-client: with the doorbell's live
stream open, start talkback (1700 ``{"commandType":1001}`` on the doorbell's channel),
send each AAC-LC ADTS frame as an XZYH 1301 frame on P2P channel 1 at real time, then
end talkback (1700 ``{"commandType":1002}``) and close the stream.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

import pytest
from anker_eufy_security import DeviceTimeoutError, EufySecurity, Station, entity_unique_id
from anker_eufy_security.p2p.messages import decode_json_payload
from anker_eufy_security.testing import SYNTHETIC, FakeCloud, FakeStation, camera_device
from conftest import set_up_warm
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.anker_eufy_integration import play_audio

pytestmark = pytest.mark.usefixtures("short_commands")

_DOORBELL_SN: Final = "T8214P0000000001"
_DOORBELL_CHANNEL: Final = 1
_DOMAIN: Final = "anker_eufy_integration"


def _adts(payload: bytes) -> bytes:
    """One ADTS frame (7-byte header, no CRC) around ``payload``: AAC-LC, 16 kHz, mono."""
    length = 7 + len(payload)
    return (
        bytes(
            [
                0xFF,
                0xF1,
                0x60,  # AAC-LC, 16 kHz (index 8), private 0
                0x40 | ((length >> 11) & 0x03),  # mono
                (length >> 3) & 0xFF,
                ((length & 0x07) << 5) | 0x1F,
                0xFC,
            ]
        )
        + payload
    )


# ── the wire ─────────────────────────────────────────────────────────────────


# ── the action ────────────────────────────────────────────────────────────────


def _add_doorbell(station: FakeStation, cloud: FakeCloud) -> None:
    cloud.devices.append(
        camera_device(
            _DOORBELL_SN, station_sn=station.serial, channel=_DOORBELL_CHANNEL, name="Door"
        )
    )


def _camera(hass: HomeAssistant, serial: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        CAMERA_DOMAIN, _DOMAIN, entity_unique_id(serial, "camera")
    )
    assert entity_id is not None
    return entity_id


async def _play(hass: HomeAssistant, entity_id: str, path: str) -> None:
    await hass.services.async_call(
        _DOMAIN,
        "play_audio",
        {ATTR_ENTITY_ID: entity_id, "media_path": path},
        blocking=True,
    )


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def audio_file(hass: HomeAssistant, tmp_path: Path) -> str:
    path = tmp_path / "hello.mp3"
    path.write_bytes(b"pretend audio")
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    return str(path)


async def test_the_action_plays_the_file_on_the_doorbell(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    audio_file: str,
) -> None:
    _add_doorbell(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    calls: list[Any] = []

    async def transcode(_hass: HomeAssistant, path: str) -> bytes:
        calls.append(("transcode", path))
        return _adts(b"one") + _adts(b"two")

    monkeypatch.setattr(play_audio, "async_transcode", transcode)

    await _play(hass, _camera(hass, _DOORBELL_SN), audio_file)

    assert calls == [("transcode", audio_file)]
    # Through the library's talkback, at the fake HomeBase: start, two frames, end.
    commands = [decode_json_payload(body) or {} for *_, body in fake_station.talkback_commands]
    assert [c.get("commandType") for c in commands] == [1001, 1002]
    assert len(fake_station.talkback_audio) == 2
    await _unload(hass, entry)


async def test_the_action_refuses_a_camera_that_is_no_doorbell(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    audio_file: str,
) -> None:
    _add_doorbell(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)

    with pytest.raises(ServiceValidationError) as raised:
        await _play(hass, _camera(hass, SYNTHETIC.camera_sn), audio_file)

    assert raised.value.translation_key == "play_audio_not_a_doorbell"
    await _unload(hass, entry)


async def test_the_action_refuses_a_file_outside_the_allowed_folders(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    tmp_path: Path,
) -> None:
    _add_doorbell(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)
    outside = tmp_path / "secret.mp3"
    outside.write_bytes(b"x")
    hass.config.allowlist_external_dirs = set()

    with pytest.raises(ServiceValidationError) as raised:
        await _play(hass, _camera(hass, _DOORBELL_SN), str(outside))

    assert raised.value.translation_key == "play_audio_path_not_allowed"
    await _unload(hass, entry)


async def test_a_station_failure_raises_a_translated_error(
    hass: HomeAssistant,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    audio_file: str,
) -> None:
    _add_doorbell(fake_station, fake_cloud)
    entry = await set_up_warm(hass, seed_warm_cache)

    async def transcode(_hass: HomeAssistant, path: str) -> bytes:
        return _adts(b"one")

    async def talk(*args: Any, **kwargs: Any) -> None:
        raise DeviceTimeoutError("no answer")

    monkeypatch.setattr(play_audio, "async_transcode", transcode)
    monkeypatch.setattr(Station, "async_talk", talk)

    with pytest.raises(HomeAssistantError) as raised:
        await _play(hass, _camera(hass, _DOORBELL_SN), audio_file)

    assert raised.value.translation_key == "play_audio_failed"
    await _unload(hass, entry)
