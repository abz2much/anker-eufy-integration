"""A stand-in for the ffmpeg binary, reached through a command prefix.

``hevc_to_jpeg`` takes a command prefix rather than a binary, which is what
lets a test substitute this script: ``FAKE_FFMPEG_PREFIX`` runs it with the
suite's own interpreter, and the prefix goes through the same ``shlex.split``
a real ``ffmpeg`` path does.

Two modes, chosen by the ``-i`` argument:

- ``-i pipe:0`` (a keyframe decode) reads all of stdin. Data in the input format
  ``-f`` names (``hevc``: the Annex-B VPS start ``00 00 00 01 40 01``; ``h264``: the SPS
  start ``00 00 00 01 67``) can only have come out of a keyframe that really
  decrypted, so it answers with a minimal JPEG declaring 3840x2160 and exits 0.
  Anything else, a keyframe read in the wrong format included, exits 69, as a decoder
  given garbage fails.
- ``-i <file> ... <output>`` (a clip remux) writes :data:`REMUX_MAGIC` and then the
  input's bytes to the last argument and exits 0; an input that does not start with
  an MPEG-TS sync byte exits 69. :data:`REMUX_MAGIC` is a minimal MP4 box tree with no
  samples, whose one sample entry is ``hvc1``; a ``-tag:v`` names that entry instead, as
  ffmpeg would.

Environment knobs, read by the child process:

``FAKE_FFMPEG_SLEEP``  seconds to sleep before answering (timeout tests).
``FAKE_FFMPEG_FAIL``   when set, exit 1; a remux first writes a partial output.
``FAKE_FFMPEG_ARGV``   a file each run appends its arguments to, one JSON list a line.
"""

from __future__ import annotations

import json
import os
import shlex
import struct
import sys
import time
from pathlib import Path

__all__ = ["FAKE_FFMPEG_PREFIX", "REMUX_MAGIC", "main"]

FAKE_FFMPEG_PREFIX = f"{shlex.quote(sys.executable)} {shlex.quote(str(Path(__file__).resolve()))}"


def _box(kind: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4) + kind + payload


def _magic(entry: bytes) -> bytes:
    # A ``free`` box marks the file as the fake's; the moov path holds one sample entry
    # and empty sample tables.
    box = _box(b"stsd", b"\x00" * 4 + (1).to_bytes(4) + _box(entry, b""))
    box += _box(b"stsz", b"\x00" * 12) + _box(b"stsc", b"\x00" * 8) + _box(b"stco", b"\x00" * 8)
    for kind in (b"stbl", b"minf", b"mdia", b"trak", b"moov"):
        box = _box(kind, box)
    return _box(b"free", b"FAKE-MP4") + box


# What a remuxed file starts with, before the copied input bytes.
REMUX_MAGIC = _magic(b"hvc1")

_ANNEX_B_VPS = b"\x00\x00\x00\x01\x40\x01"
_ANNEX_B_SPS_H264 = b"\x00\x00\x00\x01\x67"
# A keyframe's first bytes per ``-f`` input format.
_PICTURE_START: dict[str, bytes] = {"hevc": _ANNEX_B_VPS, "h264": _ANNEX_B_SPS_H264}
_SOF0_3840_2160 = b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 2160, 3840) + b"\x03" + b"\x00" * 9
_TS_SYNC = 0x47


def _sleep() -> None:
    if sleep := os.environ.get("FAKE_FFMPEG_SLEEP"):
        time.sleep(float(sleep))


def _remux(source: str, target: str, tag: str | None) -> int:
    data = Path(source).read_bytes()
    magic = REMUX_MAGIC if tag is None else _magic(tag.encode())
    _sleep()
    if os.environ.get("FAKE_FFMPEG_FAIL"):
        Path(target).write_bytes(magic)
        return 1
    if not data or data[0] != _TS_SYNC:
        return 69
    Path(target).write_bytes(magic + data)
    return 0


def main() -> int:
    args = sys.argv[1:]
    if log := os.environ.get("FAKE_FFMPEG_ARGV"):
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(args) + "\n")
    source = args[args.index("-i") + 1] if "-i" in args[:-1] else "pipe:0"
    if source != "pipe:0":
        tag = args[args.index("-tag:v") + 1] if "-tag:v" in args else None
        return _remux(source, args[-1], tag)
    data = sys.stdin.buffer.read()
    _sleep()
    if os.environ.get("FAKE_FFMPEG_FAIL"):
        return 1
    start = _PICTURE_START.get(args[args.index("-f") + 1]) if "-f" in args else None
    if start is None or not data.startswith(start):
        return 69
    sys.stdout.buffer.write(b"\xff\xd8" + _SOF0_3840_2160 + b"\xff\xd9")
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
