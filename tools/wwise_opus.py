"""Wwise Opus WEM encoding: ffmpeg Ogg Opus -> the external .wem the Remaster's voice banks use.

A stock voice WEM is RIFF/WAVE with format 0x3041 (Wwise Opus), 48 kHz mono, 20 ms frames, a
seek table of frame sizes, an MD5 'hash' chunk of the audio, then the raw Opus packets. Stock
lines are about 70 kbps; we encode at 72 kbps VBR.
"""

from __future__ import annotations

import hashlib
import struct
import subprocess
from pathlib import Path


OPUS_PLUGIN_ID = 0x00140001
OPUS_WEM_FORMAT = 0x3041
SAMPLE_RATE = 48000
OPUS_BITRATE = "72k"  # stock voice WEMs are ~70-72 kbps mono Opus
FRAME_SAMPLES = 960
CHANNEL_CONFIG_MONO = 0x4101


def _chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    result = []
    offset = 0
    while offset < len(data):
        if offset + 8 > len(data):
            raise ValueError("truncated bank chunk header")
        tag, size = struct.unpack_from("<4sI", data, offset)
        start = offset + 8
        end = start + size
        if end > len(data):
            raise ValueError(f"truncated {tag!r} bank chunk")
        result.append((tag, data[start:end]))
        offset = end
    return result


def _riff_chunk(tag: bytes, payload: bytes) -> bytes:
    chunk = tag + struct.pack("<I", len(payload)) + payload
    return chunk + (b"\0" if len(payload) & 1 else b"")


def _wem_chunks(wem: bytes) -> dict[bytes, bytes]:
    if len(wem) < 12 or wem[:4] != b"RIFF" or wem[8:12] != b"WAVE":
        raise ValueError("invalid Wwise WEM RIFF header")
    if struct.unpack_from("<I", wem, 4)[0] != len(wem) - 8:
        raise ValueError("WEM RIFF size does not match file size")
    result = {}
    offset = 12
    while offset < len(wem):
        if offset + 8 > len(wem):
            raise ValueError("truncated WEM chunk header")
        tag, size = struct.unpack_from("<4sI", wem, offset)
        start = offset + 8
        end = start + size
        padded_end = end + (size & 1)
        if padded_end > len(wem):
            raise ValueError(f"truncated WEM {tag!r} chunk")
        if tag in result:
            raise ValueError(f"duplicate WEM chunk {tag!r}")
        result[tag] = wem[start:end]
        offset = padded_end
    return result


def validate_opus_wem(wem: bytes) -> None:
    chunks = _wem_chunks(wem)
    if not all(tag in chunks for tag in (b"fmt ", b"hash", b"seek", b"data")):
        raise ValueError("WEM must contain fmt, hash, seek, and data chunks")
    fmt = chunks[b"fmt "]
    if len(fmt) != 36:
        raise ValueError("unexpected Wwise Opus fmt chunk size")
    tag, channels, rate = struct.unpack_from("<HHI", fmt)
    if (tag, channels, rate) != (OPUS_WEM_FORMAT, 1, SAMPLE_RATE):
        raise ValueError("WEM is not 48 kHz mono Wwise Opus")
    frame_samples, channel_config, sample_count, frame_count, pre_skip, version, mapping = struct.unpack_from(
        "<HIIIHBB", fmt, 18
    )
    if frame_samples != FRAME_SAMPLES or channel_config != CHANNEL_CONFIG_MONO or version != 1 or mapping != 0:
        raise ValueError("unsupported Wwise Opus channel or frame configuration")
    if sample_count <= 0 or pre_skip >= sample_count or frame_count <= 0:
        raise ValueError("invalid Wwise Opus sample or frame counts")
    if len(chunks[b"seek"]) != frame_count * 2:
        raise ValueError("Wwise Opus seek table length does not match frame count")
    frame_sizes = struct.unpack("<" + "H" * frame_count, chunks[b"seek"])
    if sum(frame_sizes) != len(chunks[b"data"]):
        raise ValueError("Wwise Opus seek table does not match data length")
    if len(chunks[b"hash"]) != 16 or chunks[b"hash"] != hashlib.md5(chunks[b"data"]).digest():
        raise ValueError("Wwise Opus hash does not match data")


def _ogg_opus_packets(ogg: bytes) -> tuple[list[bytes], int]:
    packets: list[bytes] = []
    packet = bytearray()
    offset = 0
    last_granule = None
    serial = None

    while offset < len(ogg):
        if offset + 27 > len(ogg) or ogg[offset : offset + 4] != b"OggS":
            raise ValueError(f"invalid Ogg page at byte {offset}")
        if ogg[offset + 4] != 0:
            raise ValueError("unsupported Ogg bitstream version")
        page_serial = struct.unpack_from("<I", ogg, offset + 14)[0]
        if serial is None:
            serial = page_serial
        elif page_serial != serial:
            raise ValueError("chained or multiplexed Ogg streams are unsupported")

        segment_count = ogg[offset + 26]
        table_start = offset + 27
        body_start = table_start + segment_count
        if body_start > len(ogg):
            raise ValueError("truncated Ogg segment table")
        lacing = ogg[table_start:body_start]
        body_offset = body_start
        granule = struct.unpack_from("<q", ogg, offset + 6)[0]
        if granule >= 0:
            last_granule = granule

        for segment_size in lacing:
            end = body_offset + segment_size
            if end > len(ogg):
                raise ValueError("truncated Ogg packet")
            packet.extend(ogg[body_offset:end])
            body_offset = end
            if segment_size < 255:
                packets.append(bytes(packet))
                packet.clear()
        offset = body_offset

    if packet:
        raise ValueError("incomplete final Ogg packet")
    if last_granule is None:
        raise ValueError("Ogg stream has no completed audio page")
    return packets, last_granule


def opus_ogg_to_wem(ogg: bytes) -> bytes:
    packets, last_granule = _ogg_opus_packets(ogg)
    if len(packets) < 3 or not packets[0].startswith(b"OpusHead") or not packets[1].startswith(b"OpusTags"):
        raise ValueError("expected an Ogg Opus stream with OpusHead and OpusTags")

    head = packets[0]
    if len(head) < 19 or head[8] != 1 or head[9] != 1:
        raise ValueError("only version-1 mono Opus streams are supported")
    pre_skip = struct.unpack_from("<H", head, 10)[0]
    sample_count = last_granule - pre_skip
    frames = [packet for packet in packets[2:] if packet]
    if sample_count <= 0 or not frames:
        raise ValueError("Opus stream has no playable samples")
    if any(len(frame) > 0xFFFF for frame in frames):
        raise ValueError("Opus packet exceeds Wwise seek-table limits")

    audio = b"".join(frames)
    average_bytes_per_second = len(audio) * SAMPLE_RATE // sample_count
    extra = struct.pack(
        "<HIIIHBB",
        FRAME_SAMPLES,
        CHANNEL_CONFIG_MONO,
        sample_count,
        len(frames),
        pre_skip,
        1,
        0,
    )
    fmt = struct.pack(
        "<HHIIHHH",
        OPUS_WEM_FORMAT,
        1,
        SAMPLE_RATE,
        average_bytes_per_second,
        0,
        0,
        len(extra),
    ) + extra
    seek = struct.pack("<" + "H" * len(frames), *(len(frame) for frame in frames))
    digest = hashlib.md5(audio).digest()
    riff_body = (
        b"WAVE"
        + _riff_chunk(b"fmt ", fmt)
        + _riff_chunk(b"hash", digest)
        + _riff_chunk(b"seek", seek)
        + _riff_chunk(b"data", audio)
    )
    wem = b"RIFF" + struct.pack("<I", len(riff_body)) + riff_body
    validate_opus_wem(wem)
    return wem


def encode_wem(ffmpeg: Path | str, audio_path: Path) -> bytes:
    """Encode any audio ffmpeg can read to a validated Wwise Opus WEM (48 kHz mono, 72 kbps)."""
    command = [str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(audio_path),
               "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "libopus", "-b:a", OPUS_BITRATE, "-vbr", "on",
               "-frame_duration", "20", "-application", "audio", "-f", "ogg", "pipe:1"]
    result = subprocess.run(command, check=False, capture_output=True)
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"ffmpeg failed for {audio_path.name}: {detail}")
    return opus_ogg_to_wem(result.stdout)
