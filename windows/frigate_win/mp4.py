"""Reads MP4 recordings and writes fragmented MP4 for HLS.

In the container nginx-vod-module serves recordings as HLS with fMP4
segments. This module provides the parts of it Frigate uses: reading the
sample tables of the MP4 files Frigate records, and writing fMP4 init and
media segments from a time range of those samples. Samples are copied, never
decoded or re-encoded.
"""

import os
import struct
from dataclasses import dataclass

from frigate_win.files import open_shared

# ISO/IEC 14496-12 sample flags
SAMPLE_FLAGS_SYNC = 0x02000000  # depends on no other sample
SAMPLE_FLAGS_NON_SYNC = 0x01010000  # depends on others, not a sync sample

UNITY_MATRIX = struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)

# trun flags: data offset, then per sample duration, size, flags and
# composition time offset
TRUN_FLAGS = 0x000001 | 0x000100 | 0x000200 | 0x000400 | 0x000800


class Mp4Error(Exception):
    pass


@dataclass
class Track:
    track_id: int
    kind: str  # "video" or "audio"
    timescale: int
    language: int
    width: int
    height: int
    stsd: bytes  # the complete stsd box, copied to the init segment
    codec: str  # RFC 6381 codec string for the HLS playlist
    dts: list[int]
    durations: list[int]
    cts: list[int]  # composition time offsets
    sizes: list[int]
    offsets: list[int]
    sync: list[bool]

    @property
    def sample_count(self) -> int:
        return len(self.sizes)

    def pts(self, index: int) -> int:
        return self.dts[index] + self.cts[index]

    @property
    def duration(self) -> int:
        if not self.dts:
            return 0
        return self.dts[-1] + self.durations[-1] - self.dts[0]


@dataclass
class Movie:
    path: str
    tracks: list[Track]

    @property
    def video(self) -> Track | None:
        return next((t for t in self.tracks if t.kind == "video"), None)

    @property
    def audio(self) -> Track | None:
        return next((t for t in self.tracks if t.kind == "audio"), None)

    def media_tracks(self) -> list[Track]:
        """The tracks that are served: the first video and audio tracks."""
        return [t for t in (self.video, self.audio) if t is not None]


def _boxes(data: bytes, start: int = 0, end: int | None = None):
    """Yield (type, box start, payload start, box end) for each child box."""
    end = len(data) if end is None else end
    pos = start

    while pos + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, pos)
        header = 8

        if size == 1:
            if pos + 16 > end:
                raise Mp4Error("truncated box header")
            (size,) = struct.unpack_from(">Q", data, pos + 8)
            header = 16
        elif size == 0:
            size = end - pos

        if size < header or pos + size > end:
            raise Mp4Error(f"invalid {kind!r} box")

        yield kind, pos, pos + header, pos + size
        pos += size


def _find(data: bytes, start: int, end: int, *path: bytes) -> tuple[int, int, int]:
    """Find a nested box, returning (box start, payload start, box end)."""
    box = (start, start, end)

    for kind in path:
        for child, box_start, payload, box_end in _boxes(data, box[1], box[2]):
            if child == kind:
                box = (box_start, payload, box_end)
                break
        else:
            raise Mp4Error(f"missing {kind!r} box")

    return box


def _find_optional(
    data: bytes, start: int, end: int, kind: bytes
) -> tuple[int, int, int] | None:
    try:
        return _find(data, start, end, kind)
    except Mp4Error:
        return None


def read_moov(path: str) -> bytes:
    """Read the moov box of an MP4 file without reading the media data."""
    with open_shared(path) as f:
        f.seek(0, os.SEEK_END)
        file_size = f.tell()
        pos = 0

        while pos + 8 <= file_size:
            f.seek(pos)
            header = f.read(16)

            if len(header) < 8:
                break

            size, kind = struct.unpack_from(">I4s", header)
            header_size = 8

            if size == 1:
                (size,) = struct.unpack_from(">Q", header, 8)
                header_size = 16
            elif size == 0:
                size = file_size - pos

            if size < header_size:
                raise Mp4Error(f"invalid {kind!r} box in {path}")

            if kind == b"moov":
                f.seek(pos + header_size)
                data = f.read(size - header_size)

                if len(data) != size - header_size:
                    raise Mp4Error(f"truncated moov box in {path}")

                return data

            pos += size

    raise Mp4Error(f"no moov box in {path}")


def _read_descriptor(data: bytes, pos: int) -> tuple[int, int, int]:
    """Read an MPEG-4 descriptor header, returning (tag, payload, end)."""
    tag = data[pos]
    pos += 1
    length = 0

    for _ in range(4):
        byte = data[pos]
        pos += 1
        length = (length << 7) | (byte & 0x7F)

        if not byte & 0x80:
            break

    return tag, pos, pos + length


def _aac_codec(esds: bytes) -> str:
    """Return the codec string of an esds box payload."""
    try:
        tag, pos, end = _read_descriptor(esds, 4)

        if tag != 0x03:
            return "mp4a.40.2"

        flags = esds[pos + 2]
        pos += 3

        if flags & 0x80:
            pos += 2
        if flags & 0x40:
            pos += 1 + esds[pos]
        if flags & 0x20:
            pos += 2

        tag, pos, end = _read_descriptor(esds, pos)

        if tag != 0x04:
            return "mp4a.40.2"

        object_type = esds[pos]

        if object_type != 0x40:
            return f"mp4a.{object_type:02x}"

        tag, pos, end = _read_descriptor(esds, pos + 13)

        if tag != 0x05 or end <= pos:
            return "mp4a.40.2"

        audio_object_type = esds[pos] >> 3

        if audio_object_type == 31 and end > pos + 1:
            audio_object_type = 32 + (((esds[pos] & 0x07) << 3) | (esds[pos + 1] >> 5))

        return f"mp4a.40.{audio_object_type}"
    except IndexError:
        return "mp4a.40.2"


def _hevc_codec(fourcc: str, config: bytes) -> str:
    """Return the codec string of an hvcC box payload (ISO/IEC 14496-15 E.3)."""
    if len(config) < 13:
        return fourcc

    profile_space = config[1] >> 6
    tier = (config[1] >> 5) & 1
    profile_idc = config[1] & 0x1F
    compatibility = int(f"{int.from_bytes(config[2:6], 'big'):032b}"[::-1], 2)
    constraints = bytes(config[6:12]).rstrip(b"\x00")
    level = config[12]

    codec = (
        f"{fourcc}.{('', 'A', 'B', 'C')[profile_space]}{profile_idc}"
        f".{compatibility:X}.{'H' if tier else 'L'}{level}"
    )

    for byte in constraints:
        codec += f".{byte:X}"

    return codec


def _codec_string(stsd: bytes, kind: str) -> str:
    """Return the codec string of the first sample entry of an stsd box."""
    # stsd box header, version and flags, entry count
    entry_start = 16
    entry = next(_boxes(stsd, entry_start), None)

    if entry is None:
        raise Mp4Error("empty stsd box")

    fourcc_bytes, _, payload, entry_end = entry
    fourcc = fourcc_bytes.decode("latin-1")
    # fields of a visual or an audio sample entry before its child boxes
    children = payload + (78 if kind == "video" else 28)

    def child(name: bytes) -> bytes | None:
        try:
            for child_kind, _, child_payload, child_end in _boxes(
                stsd, children, entry_end
            ):
                if child_kind == name:
                    return stsd[child_payload:child_end]
        except Mp4Error:
            pass
        return None

    if fourcc in ("avc1", "avc3"):
        avcc = child(b"avcC")
        if avcc and len(avcc) >= 4:
            return f"{fourcc}.{avcc[1]:02x}{avcc[2]:02x}{avcc[3]:02x}"
        return fourcc

    if fourcc in ("hvc1", "hev1"):
        hvcc = child(b"hvcC")
        return _hevc_codec(fourcc, hvcc) if hvcc else fourcc

    if fourcc == "mp4a":
        esds = child(b"esds")
        return _aac_codec(esds) if esds else "mp4a.40.2"

    return {"Opus": "opus", "fLaC": "flac", "mp4v": "mp4v.20"}.get(fourcc, fourcc)


def _parse_trak(data: bytes, start: int, end: int) -> Track | None:
    _, tkhd, tkhd_end = _find(data, start, end, b"tkhd")
    version = data[tkhd]
    track_id_pos = tkhd + (20 if version == 1 else 12)
    (track_id,) = struct.unpack_from(">I", data, track_id_pos)
    width, height = struct.unpack_from(">II", data, tkhd_end - 8)

    _, mdia, mdia_end = _find(data, start, end, b"mdia")
    _, mdhd, _ = _find(data, mdia, mdia_end, b"mdhd")

    if data[mdhd] == 1:
        timescale, _, language = struct.unpack_from(">IQH", data, mdhd + 20)
    else:
        timescale, _, language = struct.unpack_from(">IIH", data, mdhd + 12)

    _, hdlr, _ = _find(data, mdia, mdia_end, b"hdlr")
    handler = data[hdlr + 8 : hdlr + 12]
    kind = {b"vide": "video", b"soun": "audio"}.get(handler)

    if kind is None or timescale == 0:
        return None

    _, stbl, stbl_end = _find(data, mdia, mdia_end, b"minf", b"stbl")
    stsd_start, _, stsd_end = _find(data, stbl, stbl_end, b"stsd")
    stsd = data[stsd_start:stsd_end]

    # decoding times
    _, stts, _ = _find(data, stbl, stbl_end, b"stts")
    (count,) = struct.unpack_from(">I", data, stts + 4)
    durations: list[int] = []

    for i in range(count):
        sample_count, delta = struct.unpack_from(">II", data, stts + 8 + i * 8)
        durations.extend([delta] * sample_count)

    # sample sizes
    _, stsz, _ = _find(data, stbl, stbl_end, b"stsz")
    sample_size, sample_count = struct.unpack_from(">II", data, stsz + 4)

    if sample_size:
        sizes = [sample_size] * sample_count
    else:
        sizes = list(struct.unpack_from(f">{sample_count}I", data, stsz + 12))

    if len(durations) < sample_count:
        raise Mp4Error("stts does not cover all samples")

    durations = durations[:sample_count]
    dts = []
    time = 0

    for duration in durations:
        dts.append(time)
        time += duration

    # composition offsets
    cts = [0] * sample_count
    ctts = _find_optional(data, stbl, stbl_end, b"ctts")

    if ctts is not None:
        (count,) = struct.unpack_from(">I", data, ctts[1] + 4)
        index = 0

        for i in range(count):
            run, offset = struct.unpack_from(">Ii", data, ctts[1] + 8 + i * 8)

            for _ in range(run):
                if index >= sample_count:
                    break
                cts[index] = offset
                index += 1

    # sync samples, all samples are sync samples without an stss box
    stss = _find_optional(data, stbl, stbl_end, b"stss")

    if stss is None:
        sync = [True] * sample_count
    else:
        sync = [False] * sample_count
        (count,) = struct.unpack_from(">I", data, stss[1] + 4)

        for number in struct.unpack_from(f">{count}I", data, stss[1] + 8):
            if 0 < number <= sample_count:
                sync[number - 1] = True

    # sample offsets from the chunk offsets and the samples per chunk
    stco = _find_optional(data, stbl, stbl_end, b"stco")

    if stco is not None:
        (count,) = struct.unpack_from(">I", data, stco[1] + 4)
        chunk_offsets = struct.unpack_from(f">{count}I", data, stco[1] + 8)
    else:
        _, co64, _ = _find(data, stbl, stbl_end, b"co64")
        (count,) = struct.unpack_from(">I", data, co64 + 4)
        chunk_offsets = struct.unpack_from(f">{count}Q", data, co64 + 8)

    _, stsc, _ = _find(data, stbl, stbl_end, b"stsc")
    (count,) = struct.unpack_from(">I", data, stsc + 4)
    runs = [struct.unpack_from(">III", data, stsc + 8 + i * 12) for i in range(count)]
    offsets: list[int] = []
    sample = 0

    for i, (first_chunk, samples_per_chunk, _) in enumerate(runs):
        last_chunk = runs[i + 1][0] - 1 if i + 1 < len(runs) else len(chunk_offsets)

        for chunk in range(first_chunk, last_chunk + 1):
            if chunk - 1 >= len(chunk_offsets):
                break

            offset = chunk_offsets[chunk - 1]

            for _ in range(samples_per_chunk):
                if sample >= sample_count:
                    break
                offsets.append(offset)
                offset += sizes[sample]
                sample += 1

    if len(offsets) != sample_count:
        raise Mp4Error("chunk tables do not cover all samples")

    return Track(
        track_id=track_id,
        kind=kind,
        timescale=timescale,
        language=language,
        width=width >> 16,
        height=height >> 16,
        stsd=stsd,
        codec=_codec_string(stsd, kind),
        dts=dts,
        durations=durations,
        cts=cts,
        sizes=sizes,
        offsets=offsets,
        sync=sync,
    )


def read_movie(path: str) -> Movie:
    """Read the tracks and sample tables of an MP4 file."""
    moov = read_moov(path)
    tracks = []

    try:
        for kind, start, payload, end in _boxes(moov):
            if kind == b"trak":
                track = _parse_trak(moov, payload, end)
                if track is not None and track.sample_count:
                    tracks.append(track)
    except (struct.error, IndexError) as e:
        raise Mp4Error(f"invalid sample tables in {path}: {e}") from e

    if not tracks:
        raise Mp4Error(f"no audio or video in {path}")

    return Movie(path=path, tracks=tracks)


def _box(kind: bytes, *payload: bytes) -> bytes:
    body = b"".join(payload)
    return struct.pack(">I4s", 8 + len(body), kind) + body


def _full_box(kind: bytes, version: int, flags: int, *payload: bytes) -> bytes:
    return _box(kind, struct.pack(">I", (version << 24) | flags), *payload)


def _trak(track: Track) -> bytes:
    audio = track.kind == "audio"
    tkhd = _full_box(
        b"tkhd",
        0,
        3,  # enabled, in movie
        struct.pack(">IIIII", 0, 0, track.track_id, 0, 0),
        bytes(8),
        struct.pack(">hhhH", 0, 0, 0x0100 if audio else 0, 0),
        UNITY_MATRIX,
        struct.pack(">II", track.width << 16, track.height << 16),
    )
    mdhd = _full_box(
        b"mdhd",
        0,
        0,
        struct.pack(">IIIIHH", 0, 0, track.timescale, 0, track.language, 0),
    )
    handler, name = (
        (b"soun", b"SoundHandler\0") if audio else (b"vide", b"VideoHandler\0")
    )
    hdlr = _full_box(b"hdlr", 0, 0, struct.pack(">I4s", 0, handler), bytes(12), name)
    media_header = (
        _full_box(b"smhd", 0, 0, bytes(4))
        if audio
        else _full_box(b"vmhd", 0, 1, bytes(8))
    )
    dinf = _box(
        b"dinf",
        _full_box(b"dref", 0, 0, struct.pack(">I", 1), _full_box(b"url ", 0, 1)),
    )
    stbl = _box(
        b"stbl",
        track.stsd,
        _full_box(b"stts", 0, 0, bytes(4)),
        _full_box(b"stsc", 0, 0, bytes(4)),
        _full_box(b"stsz", 0, 0, bytes(8)),
        _full_box(b"stco", 0, 0, bytes(4)),
    )
    minf = _box(b"minf", media_header, dinf, stbl)
    return _box(b"trak", tkhd, _box(b"mdia", mdhd, hdlr, minf))


def init_segment(tracks: list[Track]) -> bytes:
    """Write the fMP4 initialization segment for the tracks."""
    ftyp = _box(b"ftyp", b"iso5", struct.pack(">I", 512), b"iso5iso6mp41")
    mvhd = _full_box(
        b"mvhd",
        0,
        0,
        struct.pack(">IIII", 0, 0, 1000, 0),
        struct.pack(">IH", 0x00010000, 0x0100),
        bytes(10),
        UNITY_MATRIX,
        bytes(24),
        struct.pack(">I", max(t.track_id for t in tracks) + 1),
    )
    mvex = _box(
        b"mvex",
        *(
            _full_box(b"trex", 0, 0, struct.pack(">IIIII", t.track_id, 1, 0, 0, 0))
            for t in tracks
        ),
    )
    return ftyp + _box(b"moov", mvhd, *(_trak(t) for t in tracks), mvex)


@dataclass
class Fragment:
    """The samples of one track in a media segment, in output timing."""

    track_id: int
    base_time: int
    durations: list[int]
    cts: list[int]
    flags: list[int]
    sizes: list[int]
    offsets: list[int]  # where the samples are in the source file


def _rescale(value: int, source: int, target: int) -> int:
    if source == target:
        return value
    return (value * target + source // 2) // source


def select_fragment(
    source: Track,
    target: Track,
    window_start: float,
    duration: float,
    base_seconds: float,
) -> tuple[Fragment, float] | None:
    """Select the samples presented in a time window of a source track.

    The window starts at window_start seconds of the source media and lasts
    duration seconds. Video starts at the last sync sample at or before the
    window start, and the window is moved to start there. Output times are in
    the timescale of the target track, the one in the init segment, starting
    at base_seconds so that segments line up with the playlist.

    Returns the fragment and the start of the window in seconds of the source.
    """
    ts = source.timescale
    start = round(window_start * ts)
    count = source.sample_count
    video = source.kind == "video"

    if video:
        # a millisecond of tolerance for the rounding of the window start
        tolerance = max(1, ts // 1000)
        first = 0

        for i in range(count):
            if source.pts(i) > start + tolerance:
                break
            if source.sync[i]:
                first = i

        origin = source.pts(first)
        end = origin + round(duration * ts)
        last = first

        for i in range(first, count):
            if source.pts(i) < end:
                last = i
    else:
        origin = start
        end = origin + round(duration * ts)
        indexes = [i for i in range(count) if origin <= source.pts(i) < end]

        if not indexes:
            return None

        first, last = indexes[0], indexes[-1]

    out_ts = target.timescale
    base = round(base_seconds * out_ts)
    samples = range(first, last + 1)

    if video:
        # the first sample is a sync sample presented at the base time
        first_dts = source.dts[first]
        first_cts = source.cts[first]
        dts = [base + _rescale(source.dts[i] - first_dts, ts, out_ts) for i in samples]
        cts = [_rescale(source.cts[i] - first_cts, ts, out_ts) for i in samples]
        flags = [
            SAMPLE_FLAGS_SYNC if source.sync[i] else SAMPLE_FLAGS_NON_SYNC
            for i in samples
        ]
    else:
        dts = [base + _rescale(source.dts[i] - origin, ts, out_ts) for i in samples]
        cts = [_rescale(source.cts[i], ts, out_ts) for i in samples]
        flags = [SAMPLE_FLAGS_SYNC] * len(samples)

    if dts[0] < 0:
        return None

    durations = [dts[i + 1] - dts[i] for i in range(len(dts) - 1)]
    durations.append(max(1, _rescale(source.durations[last], ts, out_ts)))

    if video:
        # extend the last frame to the end of the window, so there is no gap
        # in the buffered video before the next segment
        end_time = base + _rescale(end - origin, ts, out_ts)
        if dts[-1] + durations[-1] < end_time:
            durations[-1] = end_time - dts[-1]

    fragment = Fragment(
        track_id=target.track_id,
        base_time=dts[0],
        durations=durations,
        cts=cts,
        flags=flags,
        sizes=source.sizes[first : last + 1],
        offsets=source.offsets[first : last + 1],
    )
    return fragment, origin / ts


def media_segment(path: str, sequence: int, fragments: list[Fragment]) -> bytes:
    """Write an fMP4 media segment with the samples of the fragments."""
    fragments = [f for f in fragments if f.sizes]

    if not fragments:
        raise Mp4Error("no samples in segment")

    # the size of the moof box, to know the data offsets before writing it
    moof_size = 8 + 16
    for fragment in fragments:
        moof_size += 8 + 16 + 20 + 20 + 16 * len(fragment.sizes)

    trafs = []
    data_offset = moof_size + 8

    for fragment in fragments:
        samples = b"".join(
            struct.pack(">IIIi", duration, size, flags, cts)
            for duration, size, flags, cts in zip(
                fragment.durations, fragment.sizes, fragment.flags, fragment.cts
            )
        )
        trafs.append(
            _box(
                b"traf",
                # default-base-is-moof, data offsets are relative to the moof
                _full_box(b"tfhd", 0, 0x020000, struct.pack(">I", fragment.track_id)),
                _full_box(b"tfdt", 1, 0, struct.pack(">Q", fragment.base_time)),
                _full_box(
                    b"trun",
                    1,
                    TRUN_FLAGS,
                    struct.pack(">Ii", len(fragment.sizes), data_offset),
                    samples,
                ),
            )
        )
        data_offset += sum(fragment.sizes)

    moof = _box(b"moof", _full_box(b"mfhd", 0, 0, struct.pack(">I", sequence)), *trafs)

    if len(moof) != moof_size:
        raise Mp4Error("unexpected moof size")

    # read the media data of the segment at once, the tracks are interleaved
    start = min(min(f.offsets) for f in fragments)
    end = max(max(o + s for o, s in zip(f.offsets, f.sizes)) for f in fragments)

    with open_shared(path) as file:
        file.seek(start)
        data = file.read(end - start)

    if len(data) != end - start:
        raise Mp4Error(f"truncated media data in {path}")

    view = memoryview(data)
    payload = [
        view[offset - start : offset - start + size]
        for fragment in fragments
        for offset, size in zip(fragment.offsets, fragment.sizes)
    ]

    mdat_size = 8 + sum(len(p) for p in payload)
    return b"".join([moof, struct.pack(">I4s", mdat_size, b"mdat"), *payload])
