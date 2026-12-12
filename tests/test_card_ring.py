"""The camera card's ``live_on_detection`` on a doorbell ring, run in node.

The card file is loaded into a bare node context (stub HTMLElement, customElements,
window and document) and its ``_checkDetection`` and ``_userStop`` run on a card whose
live view start and stop are recorded instead of opening a stream.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from custom_components.anker_eufy_integration import card

_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const defs = {};
class HTMLElement {}
const noop = () => {};
const sandbox = {
  HTMLElement, console: { info: noop, log: noop, warn: noop, error: noop, debug: noop },
  setTimeout: () => 0, clearTimeout: noop, setInterval: () => 0, clearInterval: noop,
  customElements: { define: (n, c) => { defs[n] = c; }, get: (n) => defs[n] },
  document: { visibilityState: 'visible', addEventListener: noop, removeEventListener: noop },
  localStorage: { getItem: () => null, setItem: noop },
  Date, Math, JSON, Map, Set, Promise, isNaN, parseFloat, parseInt, Number, String,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
// A classic script has no import.meta; the card reads it only to load its talkback module.
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8').replace(/import\.meta\.url/g, "'http://localhost/card.js'"), sandbox);
const Card = defs['anker-eufy-camera-card'];

const RING = 'event.front_door_ring', PERSON = 'binary_sensor.front_door_person';

function makeCard(withDetection) {
  const c = Object.create(Card.prototype);
  Object.assign(c, {
    _config: { entity: 'camera.front_door', live_on_detection: true },
    _detActive: null, _detStopped: false, _live: null, _ringSeen: undefined, _ringStop: null,
    starts: 0, states: {},
  });
  c._entities = () => (withDetection ? { ring: RING, person: PERSON } : { ring: RING });
  c._st = (id) => c.states[id];
  c._isCardVisible = () => true;
  c._start = () => { if (!c._live) { c.starts += 1; c._live = {}; } };
  c._stop = () => { c._live = null; };
  return c;
}

function look(c, states) {
  const prev = { states: { ...c.states } };
  c.states = { ...c.states, ...states };
  c._checkDetection(prev);
}

const ago = (s) => new Date(Date.now() - s * 1000).toISOString();
const ring = (t) => ({ [RING]: { state: t } });
const person = (on) => ({ [PERSON]: { state: on ? 'on' : 'off' } });
const out = {};

// A doorbell without detection sensors: the first look records, a new recent ring starts
let c = makeCard(false);
look(c, ring(ago(600)));
out.first_look = c.starts;
look(c, ring(ago(1)));
out.new_ring = c.starts;
look(c, ring(c.states[RING].state));
out.same_ring = c.starts;

// A ring the dashboard receives late (after a reconnect) starts nothing
c = makeCard(false);
look(c, ring(ago(600)));
look(c, ring(ago(120)));
out.late_ring = c.starts;

// An unavailable ring entity keeps the last ring time: its return is no new ring
c = makeCard(false);
look(c, ring(ago(2)));
look(c, { [RING]: { state: 'unavailable' } });
look(c, ring(c._ringSeen));
out.after_unavailable = c.starts;

// A Stop during a ring-started view holds against the detection the press sets off,
// and the next ring starts again
c = makeCard(true);
look(c, { ...ring(ago(600)), ...person(false) });
look(c, ring(ago(1)));
out.ring_started = c.starts;
c._userStop();
look(c, person(true));
out.detection_after_stop = c.starts;
look(c, ring(ago(0)));
out.next_ring = c.starts;

process.stdout.write(JSON.stringify(out));
"""


def _run() -> dict[str, int]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, "-e", _HARNESS, str(card.CARD_FILE)],
        capture_output=True,
        text=True,
        timeout=50,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    out: dict[str, int] = json.loads(result.stdout)
    return out


def test_a_recent_doorbell_ring_starts_the_timed_live_view() -> None:
    """The first look only records; a new ring within the Ringing minute starts the view
    once, also on a doorbell with no detection sensors."""
    out = _run()
    assert out["first_look"] == 0
    assert out["new_ring"] == 1
    assert out["same_ring"] == 1


def test_a_late_or_returning_ring_starts_nothing() -> None:
    """A ring older than the Ringing minute, or the same ring after the entity was
    unavailable, is no new press."""
    out = _run()
    assert out["late_ring"] == 0
    assert out["after_unavailable"] == 0


def test_a_stop_during_a_ring_started_view_holds_until_the_next_ring() -> None:
    """Stop holds against the detection the same press sets off; the next ring starts."""
    out = _run()
    assert out["ring_started"] == 1
    assert out["detection_after_stop"] == 1
    assert out["next_ring"] == 2
