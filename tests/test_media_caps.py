"""Each media cap sits a few seconds above the library's worst case, term by term.

The library bounds each step itself; a cap only catches a path it leaves unbounded. A cap
below the library's worst case would end a job in a bare timeout before the library's own
failure (upstream #279). The terms are this library's: its preset re-read after a live
image runs after the stream's stop, so it first waits for that stop's receipt.
"""

from __future__ import annotations

import pytest
from anker_eufy_security.p2p import session as session_module
from anker_eufy_security.station import (
    CAMERA_IMAGE_DAYS,
    FRESH_KEYFRAME_WINDOW,
    FULL_RESOLUTION_TIMEOUT,
    LENS_READ_TIMEOUT,
    PRESET_SETTLE_SECONDS,
    PTZ_BUSY_ATTEMPTS,
    PTZ_BUSY_DELAY,
)

from custom_components.anker_eufy_integration import snapshots
from custom_components.anker_eufy_integration.const import (
    LIVE_SNAPSHOT_TIMEOUT_SECONDS,
    PRESET_CAPTURE_TIMEOUT_SECONDS,
    PRESET_REFRESH_TIMEOUT_SECONDS,
    REFRESH_THUMBNAIL_TIMEOUT_SECONDS,
    REFRESH_TRIGGER_FRAME_TIMEOUT_SECONDS,
    THUMBNAIL_TIMEOUT_SECONDS,
    TRIGGER_FRAME_TIMEOUT_SECONDS,
)

# A media cap sits above the library's worst case by at most this much.
CAP_MARGIN = 5.0


def _live_open() -> float:
    """Up to a live stream's first frame: the wait for a pending live stop's receipt, then
    on a multi-camera open behind a HomeBase 3 the lens read (its timeout and the parameter
    settle) and the drain after it, then the first frame."""
    return (
        session_module.MEDIA_STOP_RECEIPT_WAIT
        + LENS_READ_TIMEOUT
        + session_module.PARAM_SETTLE
        + session_module.MEDIA_DRAIN_MAX
        + session_module.MEDIA_LIVE_FIRST_FRAME_TIMEOUT
    )


def _slot_query() -> float:
    """One slot query: every attempt's busy answer at the command bound, with the pauses
    between them."""
    return (
        PTZ_BUSY_ATTEMPTS * session_module.COMMAND_TIMEOUT
        + (PTZ_BUSY_ATTEMPTS - 1) * PTZ_BUSY_DELAY
    )


def _reread_after_stop() -> float:
    """The preset re-read of a pan/tilt camera after its live image: the stream's stop is
    pending, so the query waits for its receipt first."""
    return session_module.MEDIA_STOP_RECEIPT_WAIT + _slot_query()


def test_the_live_keyframe_cap_covers_the_open_and_its_keyframe_window() -> None:
    """The automatic live keyframe (``Station.async_snapshot``, no preset re-read)."""
    assert LIVE_SNAPSHOT_TIMEOUT_SECONDS == 59
    bound = _live_open() + FRESH_KEYFRAME_WINDOW
    assert 0 < LIVE_SNAPSHOT_TIMEOUT_SECONDS - bound <= CAP_MARGIN


@pytest.mark.parametrize(
    ("full", "hold"), [(False, FRESH_KEYFRAME_WINDOW), (True, FULL_RESOLUTION_TIMEOUT)]
)
def test_the_live_image_cap_covers_the_preset_reread_after_the_stop(
    full: bool, hold: float
) -> None:
    """A live image of a pan/tilt camera: the open, the keyframe window or the
    full-resolution hold, then the preset re-read after the stream's stop."""
    bound = _live_open() + hold + _reread_after_stop()
    assert 0 < snapshots.capture_timeout(full) - bound <= CAP_MARGIN


def test_the_slot_read_cap_covers_the_stop_receipt_wait_and_query() -> None:
    assert PRESET_REFRESH_TIMEOUT_SECONDS == 57
    bound = session_module.MEDIA_STOP_RECEIPT_WAIT + _slot_query()
    assert 0 < PRESET_REFRESH_TIMEOUT_SECONDS - bound <= CAP_MARGIN


def test_the_preset_capture_cap_covers_the_goto_stream_and_reread_after_the_stop() -> None:
    """The go-to after a pending live stop (sent once, no busy retry), the preset stream's
    open (its settle falls inside the first frame), then the re-read after its stop."""
    assert PRESET_SETTLE_SECONDS <= session_module.MEDIA_LIVE_FIRST_FRAME_TIMEOUT
    bound = session_module.COMMAND_TIMEOUT + _live_open() + _reread_after_stop()
    assert 0 < PRESET_CAPTURE_TIMEOUT_SECONDS - bound <= CAP_MARGIN


def test_the_thumbnail_cap_covers_the_stop_receipt_query_and_fetch() -> None:
    assert THUMBNAIL_TIMEOUT_SECONDS == 50
    assert THUMBNAIL_TIMEOUT_SECONDS >= (
        session_module.MEDIA_STOP_RECEIPT_WAIT
        + session_module.HISTORY_QUERY_TIMEOUT
        + session_module.STILL_FETCH_TIMEOUT
    )


@pytest.mark.parametrize(
    ("cap", "fetch"),
    [
        (REFRESH_THUMBNAIL_TIMEOUT_SECONDS, session_module.STILL_FETCH_TIMEOUT),
        (REFRESH_TRIGGER_FRAME_TIMEOUT_SECONDS, TRIGGER_FRAME_TIMEOUT_SECONDS),
    ],
    ids=["thumbnail", "trigger_frame"],
)
def test_the_refresh_caps_cover_the_stop_receipt_the_history_walk_and_the_fetch(
    cap: float, fetch: float
) -> None:
    assert (REFRESH_THUMBNAIL_TIMEOUT_SECONDS, REFRESH_TRIGGER_FRAME_TIMEOUT_SECONDS) == (140, 170)
    assert cap >= (
        session_module.MEDIA_STOP_RECEIPT_WAIT
        + CAMERA_IMAGE_DAYS * session_module.HISTORY_QUERY_TIMEOUT
        + fetch
    )
