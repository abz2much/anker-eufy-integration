"""One ``hvc1`` sample entry per picture format in a remuxed HEVC MP4.

A battery camera opens its stream small and steps up (720p, 1080p, 1296p in its first
seconds), each step a keyframe with new VPS/SPS/PPS in band. ffmpeg describes the whole
track with one sample entry: ``hvc1``, whose parameter sets live only in the entry, plays
no further than the first change; ``hev1``, which keeps them in band, Apple's players do
not play. ISO/IEC 14496-15 gives the other form: a sample entry of its own for each set
of parameter sets. :func:`split_sample_entries` rewrites the MP4 ffmpeg wrote with
``hev1`` into that form; the samples are not touched, only moved when the ``moov`` in
front of them grows.
"""

from __future__ import annotations

import os
from bisect import bisect_right
from pathlib import Path
from typing import BinaryIO, Final, cast

from .recording_hls import _Bits, _rbsp

# The boxes that hold boxes, on the way to the sample tables.
_CONTAINERS: Final = frozenset({b"moov", b"trak", b"mdia", b"minf", b"stbl"})
# HEVC NAL unit types: below 32 a picture's slices; 32-34 the VPS, SPS and PPS.
_FIRST_NON_VCL: Final = 32
_SETS: Final = (32, 33, 34)
# A visual sample entry's fixed fields, after the box header: width and height at 24,
# its child boxes (``hvcC`` among them) from 78.
_ENTRY_SIZE_AT: Final = 24
_ENTRY_CHILDREN_AT: Final = 78
_MOVE_BLOCK: Final = 1 << 20

type _Box = list  # [type, bytes | list[_Box]]


def split_sample_entries(path: Path, old: bytes, new: bytes) -> None:
    """Give ``path``'s ``old`` video track one ``new`` sample entry per parameter-set group.

    A clip with no parameter sets in its samples keeps its entry, renamed. ValueError when
    the MP4 holds no ``old`` track or is not laid out as ffmpeg writes it.
    """
    try:
        _split_file(path, old, new)
    except (IndexError, StopIteration) as err:
        # A table or sample shorter than its counts say.
        raise ValueError(f"truncated MP4 data ({err!r})") from err


def _split_file(path: Path, old: bytes, new: bytes) -> None:
    with path.open("r+b") as file:
        end = file.seek(0, os.SEEK_END)
        moov_start, moov_end = _find_moov(file, end)
        file.seek(moov_start)
        old_moov = file.read(moov_end - moov_start)
        moov = _parse(old_moov)[0][1]
        stbl = _video_stbl(moov, old)
        stsd = _child(stbl, b"stsd")
        # The first entry's body, after its size and type.
        entry = stsd[1][16 : 8 + int.from_bytes(stsd[1][8:12])]
        groups = _groups(file, stbl, entry)
        if groups:
            _split(stbl, entry, new, groups)
        else:
            stsd[1] = stsd[1][:12] + new + stsd[1][16:]
        new_moov = _serialize([[b"moov", moov]])
        delta = len(new_moov) - len(old_moov)
        if delta < 0:
            raise ValueError("moov shrank")
        if delta:
            # Every chunk past the ``moov`` moves with the bytes after it.
            for trak in (box for box in moov if box[0] == b"trak"):
                _shift_chunks(_stbl(trak), moov_end, delta)
            new_moov = _serialize([[b"moov", moov]])
            _move(file, moov_end, end, delta)
        file.seek(moov_start)
        file.write(new_moov)


def _find_moov(file: BinaryIO, end: int) -> tuple[int, int]:
    position = 0
    while position < end:
        file.seek(position)
        head = file.read(16)
        size, _header = _box_size(head, end - position)
        if head[4:8] == b"moov":
            return position, position + size
        position += size
    raise ValueError("no moov box")


def _box_size(head: bytes, left: int) -> tuple[int, int]:
    if len(head) < 8:
        raise ValueError("truncated box")
    size, header = int.from_bytes(head[:4]), 8
    if size == 1:
        size, header = int.from_bytes(head[8:16]), 16
    elif size == 0:
        size = left
    if size < header or size > left:
        raise ValueError("malformed box")
    return size, header


def _parse(data: bytes) -> list[_Box]:
    boxes: list[_Box] = []
    position = 0
    while position < len(data):
        size, header = _box_size(data[position : position + 16], len(data) - position)
        kind, body = data[position + 4 : position + 8], data[position + header : position + size]
        boxes.append([kind, _parse(body) if kind in _CONTAINERS else body])
        position += size
    return boxes


def _serialize(boxes: list[_Box]) -> bytes:
    out = []
    for kind, body in boxes:
        payload = _serialize(body) if isinstance(body, list) else body
        out.append((8 + len(payload)).to_bytes(4) + kind + payload)
    return b"".join(out)


def _child(boxes: list[_Box], kind: bytes) -> _Box:
    for box in boxes:
        if box[0] == kind:
            return box
    raise ValueError(f"no {kind.decode()} box")


def _stbl(trak: _Box) -> list[_Box]:
    minf = _child(_child(trak[1], b"mdia")[1], b"minf")
    return cast(list[_Box], _child(minf[1], b"stbl")[1])


def _video_stbl(moov: list[_Box], old: bytes) -> list[_Box]:
    for trak in (box for box in moov if box[0] == b"trak"):
        stbl = _stbl(trak)
        if _child(stbl, b"stsd")[1][12:16] == old:
            return stbl
    raise ValueError(f"no {old.decode()} sample entry")


def _table(body: bytes, skip: int, width: int = 4) -> list[int]:
    """A box's table of ``width``-byte values, its count after ``skip`` bytes."""
    count = int.from_bytes(body[skip : skip + 4])
    start = skip + 4
    return [
        int.from_bytes(body[at : at + width]) for at in range(start, start + count * width, width)
    ]


def _chunk_offsets(stbl: list[_Box]) -> tuple[bytes, list[int]]:
    for kind, width in ((b"stco", 4), (b"co64", 8)):
        for box in stbl:
            if box[0] == kind:
                return kind, _table(box[1], 4, width)
    raise ValueError("no chunk offsets")


def _chunks(stbl: list[_Box]) -> list[list[tuple[int, int]]]:
    """Each chunk's samples as (offset, size)."""
    stsz = _child(stbl, b"stsz")[1]
    fixed, count = int.from_bytes(stsz[4:8]), int.from_bytes(stsz[8:12])
    sizes = [fixed] * count if fixed else _table(stsz, 8)
    stsc = _child(stbl, b"stsc")[1]
    rows = [
        (int.from_bytes(stsc[at : at + 4]), int.from_bytes(stsc[at + 4 : at + 8]))
        for at in range(8, 8 + 12 * int.from_bytes(stsc[4:8]), 12)
    ]
    offsets = _chunk_offsets(stbl)[1]
    chunks, sample = [], 0
    for index, offset in enumerate(offsets, 1):
        per_chunk = next(n for first, n in reversed(rows) if first <= index)
        chunk = []
        for size in sizes[sample : sample + per_chunk]:
            chunk.append((offset, size))
            offset += size
        chunks.append(chunk)
        sample += per_chunk
    if sample != len(sizes):
        raise ValueError("sample tables disagree")
    return chunks


def _groups(file: BinaryIO, stbl: list[_Box], entry: bytes) -> list[tuple[int, tuple[bytes, ...]]]:
    """(first sample, parameter sets) wherever a keyframe's sets differ from the last."""
    samples = [sample for chunk in _chunks(stbl) for sample in chunk]
    if not samples:
        return []
    stss = next((box[1] for box in stbl if box[0] == b"stss"), None)
    keyframes = [n - 1 for n in _table(stss, 4)] if stss is not None else range(len(samples))
    hvcc = cast(bytes, _child(_parse(entry[_ENTRY_CHILDREN_AT:]), b"hvcC")[1])
    length_size = (hvcc[21] & 3) + 1
    groups: list[tuple[int, tuple[bytes, ...]]] = []
    for index in keyframes:
        sets = _sample_sets(file, *samples[index], length_size)
        # An entry is sized from an SPS: sets without one keep the entry there is.
        has_sps = any((unit[0] >> 1) & 0x3F == 33 for unit in sets)
        if has_sps and (not groups or sets != groups[-1][1]):
            groups.append((index if groups else 0, sets))
    return groups


def _sample_sets(file: BinaryIO, offset: int, size: int, length_size: int) -> tuple[bytes, ...]:
    """The VPS/SPS/PPS that lead the access unit at ``offset``."""
    sets, position, end = [], offset, offset + size
    while position + length_size < end:
        file.seek(position)
        head = file.read(length_size + 1)
        length, kind = int.from_bytes(head[:length_size]), (head[length_size] >> 1) & 0x3F
        if position + length_size + length > end:
            raise ValueError("NAL past its sample")
        if kind < _FIRST_NON_VCL:
            break
        if kind in _SETS:
            file.seek(position + length_size)
            sets.append(file.read(length))
        position += length_size + length
    return tuple(sets)


def _split(
    stbl: list[_Box], entry: bytes, new: bytes, groups: list[tuple[int, tuple[bytes, ...]]]
) -> None:
    """Write one entry per group and point every sample at its group's entry."""
    entries = b"".join(_entry(entry, new, sets) for _first, sets in groups)
    stsd = _child(stbl, b"stsd")
    stsd[1] = stsd[1][:4] + len(groups).to_bytes(4) + entries
    starts = [first for first, _sets in groups]
    offsets: list[int] = []
    rows: list[tuple[int, int, int]] = []
    sample = 0
    for chunk in _chunks(stbl):
        # A chunk whose samples span two groups becomes two chunks.
        run_group, run_offset, run_count = 0, 0, 0
        for offset, _size in chunk:
            group = bisect_right(starts, sample)
            if run_count and group != run_group:
                offsets.append(run_offset)
                rows.append((len(offsets), run_count, run_group))
                run_count = 0
            if not run_count:
                run_group, run_offset = group, offset
            run_count += 1
            sample += 1
        offsets.append(run_offset)
        rows.append((len(offsets), run_count, run_group))
    packed = [row for i, row in enumerate(rows) if not i or rows[i - 1][1:] != row[1:]]
    stsc = _child(stbl, b"stsc")
    stsc[1] = (
        stsc[1][:4]
        + len(packed).to_bytes(4)
        + b"".join(value.to_bytes(4) for row in packed for value in row)
    )
    _set_chunk_offsets(stbl, offsets)


def _entry(template: bytes, new: bytes, sets: tuple[bytes, ...]) -> bytes:
    """``template`` named ``new``, sized and configured by ``sets``."""
    sps = next(unit for unit in sets if (unit[0] >> 1) & 0x3F == 33)
    width, height = _sps_size(sps)
    children = _parse(template[_ENTRY_CHILDREN_AT:])
    hvcc = _child(children, b"hvcC")
    arrays = []
    for kind in _SETS:
        units = [unit for unit in sets if (unit[0] >> 1) & 0x3F == kind]
        if units:
            # array_completeness 1: every set of this type is in the entry.
            arrays.append(
                bytes([0x80 | kind])
                + len(units).to_bytes(2)
                + b"".join(len(unit).to_bytes(2) + unit for unit in units)
            )
    # The SPS's general profile, tier and level, after its first byte, are hvcC's.
    profile = _rbsp(sps[2:40])[1:13]
    hvcc[1] = hvcc[1][:1] + profile + hvcc[1][13:22] + bytes([len(arrays)]) + b"".join(arrays)
    body = (
        template[:_ENTRY_SIZE_AT]
        + width.to_bytes(2)
        + height.to_bytes(2)
        + template[_ENTRY_SIZE_AT + 4 : _ENTRY_CHILDREN_AT]
        + _serialize(children)
    )
    return (8 + len(body)).to_bytes(4) + new + body


def _sps_size(sps: bytes) -> tuple[int, int]:
    """The picture size an HEVC SPS declares, its conformance window cropped."""
    bits = _Bits(_rbsp(sps[2:]))
    bits.u(4)
    sub_layers = bits.u(3)
    bits.u(1)
    bits.u(96)
    flags = [(bits.u(1), bits.u(1)) for _ in range(sub_layers)]
    if sub_layers:
        bits.u(2 * (8 - sub_layers))
    for profile, level in flags:
        bits.u(88 * profile + 8 * level)
    bits.ue()
    chroma = bits.ue()
    if chroma == 3:
        bits.u(1)
    width, height = bits.ue(), bits.ue()
    if bits.u(1):
        sub_x, sub_y = {1: (2, 2), 2: (2, 1)}.get(chroma, (1, 1))
        left, right, top, bottom = bits.ue(), bits.ue(), bits.ue(), bits.ue()
        width -= sub_x * (left + right)
        height -= sub_y * (top + bottom)
    return width, height


def _set_chunk_offsets(stbl: list[_Box], offsets: list[int]) -> None:
    kind, _old = _chunk_offsets(stbl)
    width = 4 if kind == b"stco" else 8
    if width == 4 and offsets and max(offsets) >= 1 << 32:
        raise ValueError("chunk offset past 4 GiB in stco")
    box = _child(stbl, kind)
    box[1] = box[1][:4] + len(offsets).to_bytes(4) + b"".join(o.to_bytes(width) for o in offsets)


def _shift_chunks(stbl: list[_Box], after: int, delta: int) -> None:
    offsets = _chunk_offsets(stbl)[1]
    _set_chunk_offsets(stbl, [o + delta if o >= after else o for o in offsets])


def _move(file: BinaryIO, start: int, end: int, delta: int) -> None:
    """Move the bytes from ``start`` to ``end`` forward by ``delta``, last block first."""
    position = end
    while position > start:
        count = min(_MOVE_BLOCK, position - start)
        position -= count
        file.seek(position)
        block = file.read(count)
        file.seek(position + delta)
        file.write(block)
