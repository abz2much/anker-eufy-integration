"""The sample-entry split (``mp4_sample_entries.py``) on MP4s it must refuse or rename.

The split of a real clip that changes size is in ``test_history.py``, through the remux.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fake_ffmpeg import _magic

from custom_components.anker_eufy_integration.mp4_sample_entries import split_sample_entries


def test_a_clip_of_no_samples_has_its_entry_renamed(tmp_path: Path) -> None:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(_magic(b"hev1") + b"rest")

    split_sample_entries(clip, b"hev1", b"hvc1")

    assert clip.read_bytes() == _magic(b"hvc1") + b"rest"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"\x00\x00\x00\x10free12345678", "no moov box"),
        (b"\x00\x00\x00\x04moov", "malformed box"),
        (b"\x00\x00\x01\x00moov", "malformed box"),
        (_magic(b"hvc1"), "no hev1 sample entry"),
    ],
    ids=["no moov", "box smaller than its header", "box past the file", "no hev1 entry"],
)
def test_an_mp4_not_as_ffmpeg_writes_it_is_refused(
    tmp_path: Path, data: bytes, message: str
) -> None:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(data)

    with pytest.raises(ValueError, match=message):
        split_sample_entries(clip, b"hev1", b"hvc1")

    assert clip.read_bytes() == data
