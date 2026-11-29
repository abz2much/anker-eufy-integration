"""The config entry's diagnostics download: session health, and nobody identified.

Every test sets the entry up through Home Assistant on
``anker_eufy_security.testing`` (a real ``EufySecurity`` wired to ``FakeCloud`` and a
loopback ``FakeStation``) and downloads diagnostics through Home Assistant's own
diagnostics endpoint, so the payload checked is the one a user attaches to a bug
report.

No test here uses ``freezer``: a FakeStation-backed entry hangs under it (measured).
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, Final

import pytest
from anker_eufy_security import (
    DEFAULT_STATION_SESSIONS,
    DetectionType,
    EufySecurity,
    FrameCipher,
    redact_serial,
)
from anker_eufy_security.diagnostics import (
    CAMERA_INFO_PARAM,
    SECURITY_DEVICES,
    SECURITY_STATIONS,
)
from anker_eufy_security.exceptions import CommunicationError
from anker_eufy_security.p2p import FrameType
from anker_eufy_security.testing import (
    SYNTHETIC,
    FakeCloud,
    FakeStation,
    camera_device,
    security_device,
    security_station,
)
from conftest import (
    detection_event,
    entity_id_for,
    now_ms,
    set_up_warm,
    setting_param,
    wait_until,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import (
    _get_diagnostics_for_config_entry,
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.anker_eufy_integration.const import DOMAIN

_TOP_LEVEL_KEYS = frozenset(
    {
        "cache",
        "stations",
        "stations_served_elsewhere",
        "skipped_devices",
        "models",
        "push",
        "deduplicator",
        "station_recordings",
        "options",
        "account_report",
        "firmware_checks",
        "thing_descriptions",
    }
)
# A HomeBase 2 and its camera that only the security realm lists: synthetic serials.
_HB2_SN: Final = "T8010P2000054321"
_HB2_CAMERA_SN: Final = "T8114P2000054321"
_HB2_DID: Final = "EUPRAMA-654321-ABCDE"
_ECC_KEY: Final = "ab" * 32
# A T8223 behind the synthetic HomeBase 3, which the library opens no live stream for there.
_NO_LIVE_CAMERA_SN: Final = "T8223P0000000001"
# An entry sensor on the same HomeBase: no camera, so no live-stream grade.
_ENTRY_SENSOR_SN: Final = "T8900P0000000001"
# The owner account a mismatched station stamps on its records: synthetic, 40 hex
# characters, and never the account id the library sends.
_OTHER_ACCOUNT_ID: Final = "f" * 40
_MISMATCH_KEY: Final = "account_id_mismatch"
# The synthetic camera's nickname, which as_redacted_dict() keeps under "name".
_CAMERA_NICKNAME: Final = "Front"


def _station_block(data: Any) -> dict[str, Any]:
    """The synthetic station's block of a diagnostics ``data`` part."""
    assert isinstance(data, dict)
    stations = data["stations"]
    assert isinstance(stations, dict)
    block = stations[redact_serial(SYNTHETIC.station_sn)]
    assert isinstance(block, dict)
    return block


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_the_diagnostics_download_has_the_cache_summary_and_session_health(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The library's redacted cache view and each station's session health."""
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert isinstance(data, dict)
    assert set(data) == _TOP_LEVEL_KEYS
    cache = data["cache"]
    assert isinstance(cache, dict)
    assert "cloud_status" in cache
    regions = cache["cloud_status"]["regions"]
    assert regions["eu"]["suspended"] is False
    assert regions["us"]["suspended"] is True

    stations = data["stations"]
    assert isinstance(stations, dict)
    assert list(stations) == [redact_serial(SYNTHETIC.station_sn)]
    station = stations[redact_serial(SYNTHETIC.station_sn)]
    assert isinstance(station, dict)
    assert station["model"] == "T8030"
    assert station["connected"] is True
    assert station["last_error"] is None
    assert station["local_events"] == "verified"
    warnings = station["lan_path_warnings"]
    assert isinstance(warnings, list)
    assert all(isinstance(warning, str) for warning in warnings)

    session = station["session"]
    assert isinstance(session, dict)
    assert "ecb_state_refused" in session
    assert "frames_by_cipher" in session
    assert session["extra_live_sessions"] == 0
    assert session["extra_live_sessions_open"] == 0
    assert session["media_slot_channel"] is None
    assert station["max_sessions"] == DEFAULT_STATION_SESSIONS
    assert station["unread_dump_keys"] == []

    sub_devices = station["sub_devices"]
    assert isinstance(sub_devices, list)
    ((camera),) = sub_devices
    assert isinstance(camera, dict)
    assert camera["device_sn"] == redact_serial(SYNTHETIC.camera_sn)
    assert camera["name"] == "**REDACTED**"
    assert camera["region"] == "eu", "each device names the cloud region that listed it"

    assert data["push"] == {"running": False, "error": None}
    assert data["deduplicator"] == {"dropped_duplicates": 0, "dropped_repeats": 0}
    assert data["options"] == {}
    models = {model["product_code"]: model for model in data["models"]}
    assert models["T8030"]["state"] == "bundled"
    assert models["T8160"]["state"] == "bundled"
    assert models["T8030"]["newer_vendor_data"] is False

    await _unload(hass, entry)


async def test_the_diagnostics_download_names_the_dump_keys_the_library_does_not_read(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A top-level dump key the library reads nowhere is listed under its station, sorted."""
    fake_station.dump_extra = {"zz_unknown_list": [], "aa_unknown_flag": 1}
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    station = data["stations"][redact_serial(SYNTHETIC.station_sn)]
    assert station["unread_dump_keys"] == ["aa_unknown_flag", "zz_unknown_list"]
    await _unload(hass, entry)


async def test_the_download_lists_the_ids_of_station_settings_read_from_the_cloud(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A station setting only the cloud's device list carries is named by its id, no value;
    its entity says ``value_source: cloud``."""
    param = setting_param("alarm_volume_value", model="T8030")
    station_entry = next(d for d in fake_cloud.devices if d["device_sn"] == SYNTHETIC.station_sn)
    station_entry.setdefault("params", []).append(
        {"param_type": param, "param_value": "20", "update_time": 1.7e9}
    )
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    station = data["stations"][redact_serial(SYNTHETIC.station_sn)]
    assert param in station["cloud_param_ids"]
    assert all(isinstance(i, int) for i in station["cloud_param_ids"])
    volume = hass.states.get(
        entity_id_for(hass, "number", SYNTHETIC.station_sn, "alarm_volume_value")
    )
    assert volume is not None
    assert float(volume.state) == 20
    assert volume.attributes["value_source"] == "cloud"
    await _unload(hass, entry)


async def test_the_download_has_the_storage_figures_and_nothing_that_names_the_disk(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Each station's last storage record, without any medium's serial or label or the
    format id: the eMMC's are left out as the disk's are."""
    fake_station.storage["format_transaction"] = "synthetic-format-request"
    fake_station.storage["emmc_info"]["serial_number"] = "synthetic-emmc-serial"
    fake_station.storage["emmc_info"]["hdd_label"] = "synthetic-emmc-label"
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    storage = _station_block(data)["storage"]
    assert isinstance(storage, dict)
    assert storage["storage_days"] == 30
    assert "format_transaction" not in storage
    disk = storage["disk"]
    assert isinstance(disk, dict)
    assert disk["size_mib"] == 238475
    assert disk["temperature_c"] == 38
    assert "serial" not in disk
    assert "label" not in disk
    emmc = storage["emmc"]
    assert isinstance(emmc, dict)
    assert emmc["wear_percent"] == 2
    assert "serial" not in emmc
    assert "label" not in emmc
    text = json.dumps(data)
    for secret in (
        SYNTHETIC.disk_serial,
        SYNTHETIC.disk_label,
        "synthetic-format-request",
        "synthetic-emmc-serial",
        "synthetic-emmc-label",
    ):
        assert secret not in text

    await _unload(hass, entry)


async def test_the_download_grades_each_cameras_live_stream_with_its_reason(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """``Station.live_support`` per camera, by its redacted label: the grade, the source
    and the note, as the library gives them; never a serial, and nothing for a sensor."""
    fake_cloud.devices.append(
        camera_device(
            _NO_LIVE_CAMERA_SN, station_sn=fake_station.serial, channel=1, name="Doorbell"
        )
    )
    fake_cloud.devices.append(
        camera_device(_ENTRY_SENSOR_SN, station_sn=fake_station.serial, channel=2, name="Door")
    )
    entry = await set_up_warm(hass, seed_warm_cache)
    station = entry.runtime_data.coordinators[SYNTHETIC.station_sn].station

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    live = _station_block(data)["live_support"]
    assert set(live) == {redact_serial(SYNTHETIC.camera_sn), redact_serial(_NO_LIVE_CAMERA_SN)}
    for serial in (SYNTHETIC.camera_sn, _NO_LIVE_CAMERA_SN):
        evidence = station.live_support(serial)
        assert live[redact_serial(serial)] == {
            "support": evidence.support.value,
            "source": evidence.source,
            "note": evidence.note,
        }
    assert live[redact_serial(SYNTHETIC.camera_sn)]["support"] != "unknown"
    assert live[redact_serial(_NO_LIVE_CAMERA_SN)]["support"] == "unknown"
    assert "WebRTC" in live[redact_serial(_NO_LIVE_CAMERA_SN)]["source"]
    assert _NO_LIVE_CAMERA_SN not in json.dumps(data)

    await _unload(hass, entry)


def test_diagnostics_are_config_entry_only() -> None:
    """A download for the whole entry, and none per device."""
    diagnostics = importlib.import_module("custom_components.anker_eufy_integration.diagnostics")

    assert callable(diagnostics.async_get_config_entry_diagnostics)
    assert not hasattr(diagnostics, "async_get_device_diagnostics")


async def test_diagnostics_count_events_received_by_cipher_after_deduplication(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Every event the router received, by cipher, after the library's dedupe.

    A copy the library dropped is not counted; an enriching copy, which fires nothing,
    is.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    deduplicator = built_clients[-1].deduplicator
    assert deduplicator is not None
    router = entry.runtime_data.router

    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: router.events_received_by_cipher(SYNTHETIC.station_sn)["gcm"] == 1)
    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: deduplicator.dropped_duplicates == 1)
    # A new occurrence under ECB: another time (one second is one occurrence, any kind).
    motion = {
        "msg_type": 18,
        "event_type": int(DetectionType.MOTION),
        "device_sn": SYNTHETIC.camera_sn,
        "channel": 0,
        "trigger_time": now_ms(),
    }
    fake_station.send_json(
        FrameType.NOTIFY_PAYLOAD,
        {"cmd": 2037, "payload": json.dumps(motion)},
        cipher=FrameCipher.ECB,
    )
    await wait_until(lambda: router.events_received_by_cipher(SYNTHETIC.station_sn)["ecb"] == 1)

    router.handle(detection_event(DetectionType.PERSON, t_ms=now_ms(), cipher=None))
    router.handle(detection_event(DetectionType.PERSON, t_ms=now_ms(), enriches=True))
    await hass.async_block_till_done()

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    block = _station_block(data)
    assert block["events_received_by_cipher"] == {"gcm": 2, "ecb": 1, "cloud": 1}
    assert isinstance(data, dict)
    deduplicated = data["deduplicator"]
    assert isinstance(deduplicated, dict)
    assert deduplicated["dropped_duplicates"] == 1

    await _unload(hass, entry)


async def test_the_diagnostics_download_names_no_identifier_or_secret(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The whole downloaded payload, issues included, identifies nobody.

    A push under the right account first, so the counters and session statistics are
    non-trivial; then a push stamped by another account, so the mismatch issue is in
    the payload. The fake's account id changes only after setup.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    router = entry.runtime_data.router
    fake_station.push_camera_event(DetectionType.PERSON)
    await wait_until(lambda: router.events_received_by_cipher(SYNTHETIC.station_sn)["gcm"] == 1)

    fake_station.account_id = _OTHER_ACCOUNT_ID
    # A different type, so the library does not merge it with the first push.
    fake_station.push_camera_event(DetectionType.MOTION)

    def mismatch_issue_ids() -> list[str]:
        return [
            issue_id
            for (domain, issue_id), issue in ir.async_get(hass).issues.items()
            if domain == DOMAIN and issue.translation_key == _MISMATCH_KEY
        ]

    await wait_until(lambda: len(mismatch_issue_ids()) == 1, timeout=10)

    payload = await _get_diagnostics_for_config_entry(hass, hass_client, entry)
    text = json.dumps(payload)

    # Non-vacuity: the issue and the station's redacted key are in what was searched.
    # HA serialises a non-persistent issue without its translation key, so the issue
    # is matched by its id, which the registry above ties to account_id_mismatch.
    assert isinstance(payload, dict)
    assert "issues" in payload
    issues = payload["issues"]
    assert isinstance(issues, list)
    listed = [issue["issue_id"] for issue in issues if isinstance(issue, dict)]
    assert mismatch_issue_ids()[0] in listed
    assert redact_serial(SYNTHETIC.station_sn) in text

    for secret in (
        SYNTHETIC.station_sn,
        SYNTHETIC.camera_sn,
        SYNTHETIC.did,
        SYNTHETIC.account_id,
        SYNTHETIC.email,
        SYNTHETIC.password,
        SYNTHETIC.station_ip,
        _OTHER_ACCOUNT_ID,
    ):
        assert secret not in text
    assert _CAMERA_NICKNAME not in json.dumps(payload["data"])

    await _unload(hass, entry)


async def test_diagnostics_spend_no_sign_in_and_never_load_the_account_store(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A download asks the account report's lists on the held sessions, never logs in,
    and never reads the password's document."""
    entry = await set_up_warm(hass, seed_warm_cache)
    account_loads = 0
    original_load = Store.async_load

    async def counting_load(self: Store[Any]) -> Any:
        nonlocal account_loads
        if self.key.startswith(f"{DOMAIN}."):
            account_loads += 1
        return await original_load(self)

    monkeypatch.setattr(Store, "async_load", counting_load)
    cloud_calls = len(fake_cloud.calls)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert isinstance(data, dict)
    assert "cache" in data
    download_calls = fake_cloud.calls[cloud_calls:]
    assert "security_stations" in download_calls, "the report asked the cloud"
    assert not [call for call in download_calls if call.startswith("login")]
    assert account_loads == 0

    await _unload(hass, entry)


async def test_the_account_report_names_a_station_only_the_security_lists_name(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The library's account report, as it is: a station the house list leaves out is
    there, unserved, with its cipher state; no serial, DID or key in the download."""
    fake_cloud.security_stations = [
        security_station(_HB2_SN, did=_HB2_DID, params={CAMERA_INFO_PARAM: "5"})
    ]
    fake_cloud.security_devices = [security_device(_HB2_CAMERA_SN, station_sn=_HB2_SN)]
    fake_cloud.cipher_records = {98: {"ecc_private_key": _ECC_KEY}}
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert isinstance(data, dict)
    report = data["account_report"]
    assert isinstance(report, dict)
    assert report["stopped"] is None
    devices = {device["device_sn"]: device for device in report["devices"]}
    hb2 = devices[redact_serial(_HB2_SN)]
    assert hb2["listed_by"] == [SECURITY_STATIONS]
    assert hb2["served"] is False
    assert hb2["camera_info"] == 5
    assert devices[redact_serial(_HB2_CAMERA_SN)]["listed_by"] == [SECURITY_DEVICES]
    assert devices[redact_serial(SYNTHETIC.station_sn)]["served"] is True
    cipher_ids = [c["cipher_id"] for owner in report["ciphers"] for c in owner["ciphers"]]
    assert 98 in cipher_ids
    text = json.dumps(data)
    for secret in (_HB2_SN, _HB2_CAMERA_SN, _HB2_DID, _ECC_KEY, SYNTHETIC.station_sn):
        assert secret not in text

    await _unload(hass, entry)


async def test_a_failed_account_report_leaves_the_download_and_names_only_the_error_type(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A library error becomes the report's error type; its message is not copied."""
    entry = await set_up_warm(hass, seed_warm_cache)

    async def failing_report(*, ciphers: bool = True) -> Any:
        del ciphers
        raise CommunicationError("synthetic-message-text")

    monkeypatch.setattr(entry.runtime_data.eufy, "async_account_report", failing_report)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert isinstance(data, dict)
    assert data["account_report"] == {"error": "CommunicationError"}
    assert "stations" in data
    assert "synthetic-message-text" not in json.dumps(data)

    await _unload(hass, entry)


async def test_an_account_that_lists_no_device_still_downloads_its_account_report(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """An entry whose every region lists nothing loads, and its download carries the
    report of the lists that do name the account's station."""
    fake_cloud.devices = []
    fake_cloud.security_stations = [security_station(_HB2_SN, did=_HB2_DID)]
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert isinstance(data, dict)
    assert data["stations"] == {}
    report = data["account_report"]
    assert isinstance(report, dict)
    (device,) = report["devices"]
    assert device["device_sn"] == redact_serial(_HB2_SN)
    assert device["listed_by"] == [SECURITY_STATIONS]

    await _unload(hass, entry)


# A param id no model reads, on the synthetic camera's block, with a value that must
# never reach the download.
_PROOF_PARAM: Final = 9871
_PROOF_VALUE: Final = "proof-value-must-not-leak"


async def test_the_download_lists_each_devices_local_param_ids_and_no_values(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Each station's and each paired device's local param ids, sorted; values left out."""
    fake_station.params[0][_PROOF_PARAM] = _PROOF_VALUE
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    ids = _station_block(data)["local_param_ids"]
    assert isinstance(ids, dict)
    assert 1216 in ids["station"]
    assert ids["station"] == sorted(ids["station"])
    (camera,) = [d for d in ids["devices"] if d["channel"] == 0]
    assert camera["device"] == redact_serial(SYNTHETIC.camera_sn)
    assert _PROOF_PARAM in camera["param_ids"]
    assert camera["param_ids"] == sorted(camera["param_ids"])
    assert all(isinstance(i, int) for i in camera["param_ids"])
    assert _PROOF_VALUE not in json.dumps(data)

    await _unload(hass, entry)


async def test_a_device_block_without_a_serial_is_listed_by_channel(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A dump block on a channel the cloud list does not name keeps its ids, device null."""
    fake_station.params[5] = {1101: "50"}
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    devices = _station_block(data)["local_param_ids"]["devices"]
    (unnamed,) = [d for d in devices if d["channel"] == 5]
    assert unnamed["device"] is None
    assert 1101 in unnamed["param_ids"]

    await _unload(hass, entry)


async def test_local_param_ids_are_null_before_the_first_read(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A served station with no state read yet reports no ids rather than failing."""
    entry = await set_up_warm(hass, seed_warm_cache)
    coordinators: dict[str, Any] = entry.runtime_data.coordinators
    other_sn = f"{SYNTHETIC.station_sn[:5]}{'Z' * (len(SYNTHETIC.station_sn) - 5)}"
    coordinators[other_sn] = _stand_in_coordinator(
        other_sn, coordinators[SYNTHETIC.station_sn].station
    )
    try:
        data = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    finally:
        del coordinators[other_sn]

    stations = data["stations"]
    assert stations[redact_serial(other_sn)]["local_param_ids"] is None

    await _unload(hass, entry)


async def test_the_download_has_the_firmware_check_per_device(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_cloud: FakeCloud,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """One firmware answer per HomeBase device, with no package URL or checksum."""
    camera = next(d for d in fake_cloud.devices if d["device_sn"] == SYNTHETIC.camera_sn)
    camera["main_sw_version"] = "3.4.3.0"
    fake_cloud.firmware_offers = {SYNTHETIC.camera_sn: "3.5.0.0"}
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    checks = {c["device_sn"]: c for c in data["firmware_checks"]}
    assert checks[redact_serial(SYNTHETIC.station_sn)]["outcome"] == "current"
    offered = checks[redact_serial(SYNTHETIC.camera_sn)]
    assert offered["outcome"] == "update"
    assert offered["asked_version"] == "3.4.3.0"
    assert offered["offered_version"] == "3.5.0.0"
    text = json.dumps(data["firmware_checks"])
    for leak in ("file_path", "md5", "http", SYNTHETIC.camera_sn):
        assert leak not in text

    await _unload(hass, entry)


async def test_a_failed_firmware_check_leaves_the_download(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    monkeypatch: pytest.MonkeyPatch,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """A library error becomes the checks' error type; its message is not copied."""
    entry = await set_up_warm(hass, seed_warm_cache)

    async def failing_checks(*, refresh: bool = False) -> Any:
        del refresh
        raise CommunicationError("synthetic-firmware-text")

    monkeypatch.setattr(entry.runtime_data.eufy, "async_firmware_checks", failing_checks)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert data["firmware_checks"] == {"error": "CommunicationError"}
    assert "stations" in data
    assert "synthetic-firmware-text" not in json.dumps(data)

    await _unload(hass, entry)


def _stand_in_coordinator(serial: str, like: Any) -> Any:
    """A served station with ``serial`` and nothing to report, beside the synthetic one."""
    station = SimpleNamespace(
        serial=serial,
        model=None,
        connected=False,
        last_error=None,
        lan_path=SimpleNamespace(warnings=[]),
        local_events=like.local_events,
        # A HomeBase-like stand-in: held session, not standalone.
        is_standalone=False,
        connects_on_demand=False,
        sub_devices=[],
        devices=[],
        stats=like.stats,
        session=SimpleNamespace(unread_dump_keys=frozenset()),
        max_sessions=like.max_sessions,
        storage=None,
        # No configuration before a state read.
        config=None,
    )
    # No state read yet.
    return SimpleNamespace(station=station, data=None)


async def test_station_labels_name_the_same_station_as_the_cache_labels(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """Colliding labels are numbered as the cache numbers them, not as served.

    Three stations share a redacted label. The synthetic one is served first and has
    its cipher cached. A second, whose serial sorts before it, is in the cache with
    nothing cached, so the cache calls it ``label`` and the synthetic one ``label#2``.
    A third is served but not in the cache at all. Each station block must sit under
    the label its cache flags sit under, and the uncached one under a label the
    cache does not use.
    """
    entry = await set_up_warm(hass, seed_warm_cache)
    runtime_data = entry.runtime_data
    coordinators: dict[str, Any] = runtime_data.coordinators
    synthetic = coordinators[SYNTHETIC.station_sn].station
    prefix, tail = SYNTHETIC.station_sn[:5], SYNTHETIC.station_sn[-4:]
    padding = len(SYNTHETIC.station_sn) - 9
    cached_sn = f"{prefix}{'0' * padding}{tail}"
    uncached_sn = f"{prefix}{'Z' * padding}{tail}"
    assert cached_sn < SYNTHETIC.station_sn < uncached_sn
    cache_stations = runtime_data.eufy.cache.section("stations")
    cache_stations[cached_sn] = {}
    coordinators[cached_sn] = _stand_in_coordinator(cached_sn, synthetic)
    coordinators[uncached_sn] = _stand_in_coordinator(uncached_sn, synthetic)
    try:
        data = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    finally:
        del coordinators[cached_sn], coordinators[uncached_sn]
        del cache_stations[cached_sn]

    label = redact_serial(SYNTHETIC.station_sn)
    assert isinstance(data, dict)
    stations = data["stations"]
    cached = data["cache"]["stations"]
    assert set(stations) == {label, f"{label}#2", f"{label}#3"}
    assert set(cached) == {label, f"{label}#2"}
    for key in cached:
        is_synthetic = stations[key]["model"] == "T8030"
        assert cached[key]["cipher_cached"] is is_synthetic, key
    assert stations[f"{label}#3"]["model"] is None

    await _unload(hass, entry)


async def test_the_download_carries_each_models_cloud_description_unredacted(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_station: FakeStation,
    fake_cloud: FakeCloud,
    built_clients: list[EufySecurity],
    seed_warm_cache: Callable[..., None],
) -> None:
    """The thing description the start-up scan fetched for each model, by product code,
    as the cloud sent it: its ``name`` keys are setting names, not personal data, so
    they are not redacted."""
    td = {
        "profile": {"product_code": "T8160"},
        "properties": [{"identifier": "sensor_door_bypass_status", "name": "Bypass"}],
        "large_version": 7,
        "version": "1.0",
    }
    fake_cloud.things["T8160"] = td
    entry = await set_up_warm(hass, seed_warm_cache)

    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert data["thing_descriptions"]["T8160"] == td
    await _unload(hass, entry)
