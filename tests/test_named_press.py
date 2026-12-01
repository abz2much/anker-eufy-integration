"""A doorbell press that names the visitor.

Live on an E340 (T8214) behind a HomeBase 3 (wire capture, 1 Dec 2026): when the
HomeBase recognises a face before the press it sends a 3111 with ``nick_name`` and
``person_id``; when it recognises it only by the press, the name travels on the press
(3103) itself, over the local session within half a second, and again on the press's
cloud copy. Both share the visit's ``unique_id``. These tests give the router events of
those shapes (``msg_type`` 18, a shared ``unique_id``; names and ids made up) and check
that a name on a press identifies the visitor once per visit, before the ring, and
never rings again.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

import pytest
from anker_eufy_security import (
    DetectionType,
    EufySecurity,
    FrameCipher,
    PushMessageType,
    SecurityEvent,
)
from conftest import SYNTHETIC, detection_event, entity_id_for, now_ms, set_up_warm, state_of
from homeassistant.components.event import DOMAIN as EVENT_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from pytest_homeassistant.common import MockConfigEntry

from custom_components.anker_eufy_integration import detections
from custom_components.anker_eufy_integration.const import (
    DETECTION_EVENT_KEY,
    DOORBELL_EVENT_KEY,
)

_VISIT: Final = "0123456789abcdef0123456789abcdef"
_LAST_VISITOR_KEY: Final = "last_visitor"


@pytest.fixture(autouse=True)
def _ringing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The synthetic camera rings: the integration's own lookup is replaced, the
    library is not (as in test_event.py)."""
    original = detections.has_doorbell_entity

    def rings(serial: str) -> bool:
        return serial == SYNTHETIC.camera_sn or original(serial)

    monkeypatch.setattr(detections, "has_doorbell_entity", rings)


def _event(
    event_type: DetectionType,
    t_ms: int,
    *,
    name: str | None = None,
    cloud: bool = False,
    enriches: bool = False,
    unique_id: str | None = _VISIT,
    cipher: FrameCipher = FrameCipher.GCM,
    device_sn: str = SYNTHETIC.camera_sn,
) -> SecurityEvent:
    """A HomeBase 3 push of the visit: msg_type 18, its unique_id, over P2P or cloud."""
    fields: dict[str, Any] = {
        "unique_id": unique_id,
        "enriches": enriches,
        "cipher": cipher,
        "device_sn": device_sn,
    }
    if name is not None:
        fields["person_name"] = name
    if cloud:
        fields["cipher"] = None
    return detection_event(event_type, t_ms=t_ms, msg_type=PushMessageType.INDOOR, **fields)


class _Timeline:
    """The detection and ring events written, in order, as (entity key, event_type,
    attributes)."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._ids = {
            entity_id_for(hass, EVENT_DOMAIN, SYNTHETIC.camera_sn, key): key
            for key in (DETECTION_EVENT_KEY, DOORBELL_EVENT_KEY)
        }
        self.fired: list[tuple[str, str, dict[str, Any]]] = []
        hass.bus.async_listen(EVENT_STATE_CHANGED, self._on_change)

    @callback
    def _on_change(self, event: Event[Any]) -> None:
        key = self._ids.get(event.data[ATTR_ENTITY_ID])
        new = event.data["new_state"]
        if key is None or new is None or new.state in ("unknown", "unavailable"):
            return
        self.fired.append((key, new.attributes["event_type"], dict(new.attributes)))

    def of(self, key: str) -> list[str]:
        return [event_type for fired_key, event_type, _ in self.fired if fired_key == key]


async def _handle(hass: HomeAssistant, entry: MockConfigEntry, *events: SecurityEvent) -> None:
    for event in events:
        entry.runtime_data.router.handle(event)
    await hass.async_block_till_done()


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _last_visitor(hass: HomeAssistant) -> str:
    return entity_id_for(hass, SENSOR_DOMAIN, SYNTHETIC.camera_sn, _LAST_VISITOR_KEY)


async def test_a_named_press_identifies_the_visitor_before_the_ring(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    """A nameless person detection, then the press carrying the name (the 07:58 order;
    the local press's name is from the 08:25 wire capture, the 07:58 local press was
    not captured). The detection event fires identified_person with the name, then the
    ring fires once with the name; the Last visitor sensor takes it."""
    entry = await set_up_warm(hass, seed_warm_cache)
    timeline = _Timeline(hass)
    t = now_ms()

    await _handle(
        hass,
        entry,
        _event(DetectionType.PERSON, t - 10_000),
        _event(DetectionType.DOORBELL_PRESS, t, name="Alice"),
    )

    assert [(key, kind) for key, kind, _ in timeline.fired] == [
        (DETECTION_EVENT_KEY, "person"),
        (DETECTION_EVENT_KEY, "identified_person"),
        (DOORBELL_EVENT_KEY, "ring"),
    ]
    identified = timeline.fired[1][2]
    assert identified["person_name"] == "Alice"
    ring = timeline.fired[2][2]
    assert ring["person_name"] == "Alice"
    assert state_of(hass, _last_visitor(hass)) == "Alice"
    await _unload(hass, entry)


async def test_a_visitor_identified_before_the_press_is_not_identified_again(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    """08:25 shape: a 3111 with the name, then the press with the same name: one
    identified_person, one ring."""
    entry = await set_up_warm(hass, seed_warm_cache)
    timeline = _Timeline(hass)
    t = now_ms()

    await _handle(
        hass,
        entry,
        _event(DetectionType.IDENTITY_PERSON, t - 3_000, name="Alice"),
        _event(DetectionType.DOORBELL_PRESS, t, name="Alice"),
    )

    assert timeline.of(DETECTION_EVENT_KEY) == ["identified_person"]
    assert timeline.of(DOORBELL_EVENT_KEY) == ["ring"]
    await _unload(hass, entry)


async def test_the_cloud_copy_of_a_named_press_fires_nothing_again(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    """The local named press, then its cloud copy admitted as an enrichment."""
    entry = await set_up_warm(hass, seed_warm_cache)
    t = now_ms()
    await _handle(hass, entry, _event(DetectionType.DOORBELL_PRESS, t, name="Alice"))
    timeline = _Timeline(hass)

    await _handle(
        hass,
        entry,
        _event(DetectionType.DOORBELL_PRESS, t, name="Alice", cloud=True, enriches=True),
    )

    assert timeline.fired == []
    await _unload(hass, entry)


async def test_a_name_only_on_the_cloud_copy_identifies_without_a_second_ring(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    """A nameless local press, then its cloud copy with the name: identified_person
    once, no second ring."""
    entry = await set_up_warm(hass, seed_warm_cache)
    timeline = _Timeline(hass)
    t = now_ms()

    await _handle(
        hass,
        entry,
        _event(DetectionType.DOORBELL_PRESS, t),
        _event(DetectionType.DOORBELL_PRESS, t, name="Alice", cloud=True, enriches=True),
    )

    assert timeline.of(DOORBELL_EVENT_KEY) == ["ring"]
    assert timeline.of(DETECTION_EVENT_KEY) == ["identified_person"]
    assert state_of(hass, _last_visitor(hass)) == "Alice"
    await _unload(hass, entry)


async def test_a_press_without_a_name_identifies_nobody(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    timeline = _Timeline(hass)

    await _handle(hass, entry, _event(DetectionType.DOORBELL_PRESS, now_ms()))

    assert timeline.of(DETECTION_EVENT_KEY) == []
    assert "person_name" not in timeline.fired[0][2]
    await _unload(hass, entry)


async def test_a_name_from_an_older_visit_does_not_replace_the_last_visitor(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    """A late cloud copy of an earlier visit arrives after a newer visit was named."""
    entry = await set_up_warm(hass, seed_warm_cache)
    t = now_ms()
    await _handle(hass, entry, _event(DetectionType.IDENTITY_PERSON, t, name="Bob"))

    await _handle(
        hass,
        entry,
        _event(
            DetectionType.DOORBELL_PRESS,
            t - 60_000,
            name="Alice",
            cloud=True,
            unique_id="fedcba9876543210fedcba9876543210",
        ),
    )

    assert state_of(hass, _last_visitor(hass)) == "Bob"
    await _unload(hass, entry)


async def test_a_cloud_copy_that_only_adds_the_name_reaches_the_entities(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    """Through the library's deduplicator, as the client delivers: the cloud copy adds
    no picture or path, only the name, and is still admitted and identifies once."""
    entry = await set_up_warm(hass, seed_warm_cache)
    deduplicator = built_clients[-1].deduplicator
    assert deduplicator is not None
    timeline = _Timeline(hass)
    t = now_ms()

    for event in (
        _event(DetectionType.DOORBELL_PRESS, t),
        _event(DetectionType.DOORBELL_PRESS, t, name="Alice", cloud=True),
    ):
        admitted = deduplicator.admit(event)
        if admitted is not None:
            entry.runtime_data.router.handle(admitted)
    await hass.async_block_till_done()

    assert timeline.of(DOORBELL_EVENT_KEY) == ["ring"]
    assert timeline.of(DETECTION_EVENT_KEY) == ["identified_person"]
    await _unload(hass, entry)


async def test_a_recognised_person_push_after_the_named_press_is_not_identified_again(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    """A named press first, then the visit's 3111 with the same name and nothing of the
    visit before the press: the library sees the 3111 as new, the router does not."""
    entry = await set_up_warm(hass, seed_warm_cache)
    timeline = _Timeline(hass)
    t = now_ms()

    await _handle(
        hass,
        entry,
        _event(DetectionType.DOORBELL_PRESS, t, name="Alice"),
        _event(DetectionType.IDENTITY_PERSON, t + 1_000, name="Alice"),
    )

    assert timeline.of(DETECTION_EVENT_KEY) == ["identified_person"]
    await _unload(hass, entry)


async def test_a_press_naming_someone_else_identifies_that_person(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    """The 3111 named Alice, the press names Bob: the later recognition wins on every
    entity, so the detection event, the ring and Last visitor agree."""
    entry = await set_up_warm(hass, seed_warm_cache)
    timeline = _Timeline(hass)
    t = now_ms()

    await _handle(
        hass,
        entry,
        _event(DetectionType.IDENTITY_PERSON, t - 3_000, name="Alice"),
        _event(DetectionType.DOORBELL_PRESS, t, name="Bob"),
    )

    names = [attrs.get("person_name") for _key, _kind, attrs in timeline.fired]
    assert timeline.of(DETECTION_EVENT_KEY) == ["identified_person", "identified_person"]
    assert names == ["Alice", "Bob", "Bob"]
    assert state_of(hass, _last_visitor(hass)) == "Bob"
    await _unload(hass, entry)


async def test_a_name_on_an_unauthenticated_press_is_not_used(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    """A press under the static ECB key, which anyone on the LAN can forge, still rings
    but names nobody: no identification, no name on the ring."""
    entry = await set_up_warm(hass, seed_warm_cache)
    timeline = _Timeline(hass)

    await _handle(
        hass,
        entry,
        _event(DetectionType.DOORBELL_PRESS, now_ms(), name="Mallory", cipher=FrameCipher.ECB),
    )

    assert timeline.of(DOORBELL_EVENT_KEY) == ["ring"]
    assert timeline.of(DETECTION_EVENT_KEY) == []
    assert "person_name" not in timeline.fired[0][2]
    await _unload(hass, entry)


async def test_a_named_press_of_a_device_the_station_does_not_pair_names_nobody(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    timeline = _Timeline(hass)

    await _handle(
        hass,
        entry,
        _event(
            DetectionType.DOORBELL_PRESS, now_ms(), name="Mallory", device_sn="T8214P0000000999"
        ),
    )

    assert timeline.fired == []
    assert state_of(hass, _last_visitor(hass)) == "unknown"
    await _unload(hass, entry)


async def test_a_named_press_outside_the_consuming_window_names_nobody(
    hass: HomeAssistant, built_clients: list[EufySecurity], seed_warm_cache: Callable[..., None]
) -> None:
    entry = await set_up_warm(hass, seed_warm_cache)
    router = entry.runtime_data.router
    router.async_stop_consuming()
    timeline = _Timeline(hass)

    await _handle(hass, entry, _event(DetectionType.DOORBELL_PRESS, now_ms(), name="Alice"))

    assert timeline.of(DETECTION_EVENT_KEY) == []
    assert state_of(hass, _last_visitor(hass)) != "Alice"
    await _unload(hass, entry)
