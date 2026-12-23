#!/usr/bin/env python3
"""Read and write the Remaster's cooked facial animations (lip sync), standard library only.

A dialogue line's mouth movement is a curves-only AnimSequence on SKEL_HumanoidHeadRig, one per
race/sex/voice type and response, referenced from the line's TESTopicInfo `Animations` map. It
drives ~160 face-rig controls (CTRL_expressions_jawOpen, ..._mouthFunnelUL, ..., FRM_WMmultipliers_*).

Cooked layout of the export after its tagged properties (UE 5.3, legacy package from retoc):
  FGuid, strip flags (2 bytes), bool32 cooked, int32 raw size, TArray track map (empty: no bones),
  TArray<FName> curve names, 3 x int32 0, FString curve codec path, TArray<uint8> curve stream,
  int32 trailer.
The curve stream (AnimCurveCompressionCodec_CompressedRichCurve): per curve a 12-byte descriptor
  uint8 format (3 = cubic), uint8 key time format (1 = float32), uint8 pre/post extrapolation,
  int32 key count, int32 offset of its keys in the stream;
then per cubic curve: N float32 key times, then N x (value, arrive tangent, leave tangent).

Writing keeps a stock animation's header (skeleton, codec) and replaces the curve name list and
the curve stream; the package's name map and sizes are then rewritten by UAssetGUI.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

CODEC_PATH = (b"/Engine/Animation/DefaultAnimCurveCompressionSettings.DefaultAnimCurveCompressionSettings"
              b":CurveCompressionCodec\x00")
FPS = 30.0


class FaceAnimError(ValueError):
    pass


def read_name_map(uasset: bytes) -> list[str]:
    """The name map of a legacy UE5 package summary."""
    o = 4  # tag
    legacy = struct.unpack_from("<i", uasset, o)[0]
    o += 4
    if legacy != -4:
        o += 4  # LegacyUE3Version
    o += 4  # FileVersionUE4
    if legacy <= -8:
        o += 4  # FileVersionUE5
    o += 4  # FileVersionLicenseeUE4
    custom = struct.unpack_from("<i", uasset, o)[0]
    o += 4 + custom * 20
    o += 4  # TotalHeaderSize
    length = struct.unpack_from("<i", uasset, o)[0]
    o += 4 + (length if length >= 0 else -length * 2)  # PackageName
    o += 4  # PackageFlags
    count, offset = struct.unpack_from("<ii", uasset, o)
    names = []
    o = offset
    for _ in range(count):
        length = struct.unpack_from("<i", uasset, o)[0]
        o += 4
        if length >= 0:
            names.append(uasset[o:o + length - 1].decode("latin-1"))
            o += length
        else:
            names.append(uasset[o:o - length * 2 - 2].decode("utf-16-le"))
            o += -length * 2
        o += 4  # two 16-bit hashes
    return names


@dataclass
class Curve:
    name: str
    times: list[float]
    values: list[float]
    arrive: list[float] = field(default_factory=list)
    leave: list[float] = field(default_factory=list)

    def sample(self, t: float) -> float:
        """Value at time t (cubic Hermite between keys, constant outside)."""
        times, values = self.times, self.values
        if not times:
            return 0.0
        if t <= times[0]:
            return values[0]
        if t >= times[-1]:
            return values[-1]
        lo, hi = 0, len(times) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if times[mid] <= t:
                lo = mid
            else:
                hi = mid
        dt = times[hi] - times[lo]
        if dt <= 0:
            return values[hi]
        s = (t - times[lo]) / dt
        p0, p1 = values[lo], values[hi]
        m0, m1 = self.leave[lo] * dt, self.arrive[hi] * dt
        s2, s3 = s * s, s * s * s
        return (2 * s3 - 3 * s2 + 1) * p0 + (s3 - 2 * s2 + s) * m0 + (-2 * s3 + 3 * s2) * p1 + (s3 - s2) * m1


@dataclass
class FaceAnim:
    curves: list[Curve]

    @property
    def names(self) -> list[str]:
        return [c.name for c in self.curves]

    @property
    def length(self) -> float:
        """The last key time (stock animations key their first and last frame)."""
        return max((c.times[-1] for c in self.curves if c.times), default=0.0)

    def frames(self, fps: float = FPS) -> list[list[float]]:
        """Every curve sampled at fps from 0 to the length: frames x curves."""
        count = int(round(self.length * fps)) + 1
        return [[c.sample(i / fps) for c in self.curves] for i in range(count)]


def _layout(data: bytes, what: str) -> dict[str, int]:
    """Offsets of the curve name list and the curve stream in export data (.uexp or Extras)."""
    codec = data.find(CODEC_PATH)
    if codec < 0:
        raise FaceAnimError(f"{what}: no curve codec path (not a curve animation?)")
    path_at = codec - 4
    stream_at = codec + len(CODEC_PATH)
    size = struct.unpack_from("<i", data, stream_at)[0]
    count = struct.unpack_from("<i", data, stream_at + 4 + 8)[0] // 12 if size >= 12 else 0
    names_end = path_at - 12
    names_at = names_end - count * 8
    if struct.unpack_from("<i", data, names_at - 4)[0] != count or data[names_end:path_at] != bytes(12):
        raise FaceAnimError(f"{what}: unexpected header before the curve codec")
    return {"count": count, "count_at": names_at - 4, "names_at": names_at, "names_end": names_end,
            "stream_at": stream_at, "stream_end": stream_at + 4 + size}


def decode_stream(stream: bytes, names: list[str], what: str = "animation") -> list[Curve]:
    """The curves of a curve stream, given their names in order."""
    curves = []
    for c, name in enumerate(names):
        fmt, time_fmt, _pre, _post, keys, offset = struct.unpack_from("<4B2i", stream, c * 12)
        if fmt == 0:
            curves.append(Curve(name, [], []))
        elif fmt == 1:  # constant: the value sits in the key count's place
            value = struct.unpack_from("<f", stream, c * 12 + 4)[0]
            curves.append(Curve(name, [0.0], [value], [0.0], [0.0]))
        elif fmt == 3 and time_fmt == 1:
            times = list(struct.unpack_from(f"<{keys}f", stream, offset))
            data = struct.unpack_from(f"<{keys * 3}f", stream, offset + keys * 4)
            curves.append(Curve(name, times, list(data[0::3]), list(data[1::3]), list(data[2::3])))
        else:
            raise FaceAnimError(f"{what}: curve {name} format {fmt}/{time_fmt} not supported")
    return curves


def read(uasset_path: Path) -> FaceAnim:
    uasset = uasset_path.read_bytes()
    uexp = uasset_path.with_suffix(".uexp").read_bytes()
    names = read_name_map(uasset)
    at = _layout(uexp, uasset_path.name)
    curve_names = []
    for c in range(at["count"]):
        index, number = struct.unpack_from("<ii", uexp, at["names_at"] + c * 8)
        curve_names.append(names[index] + (f"_{number - 1}" if number else ""))
    stream = uexp[at["stream_at"] + 4:at["stream_end"]]
    return FaceAnim(decode_stream(stream, curve_names, uasset_path.name))


def tangents(times: list[float], values: list[float]) -> list[float]:
    """Catmull-Rom style slopes (value per second), flattened at extremes to avoid overshoot."""
    n = len(times)
    out = []
    for i in range(n):
        if i == 0 or i == n - 1:
            out.append(0.0)
            continue
        a, b, c = values[i - 1], values[i], values[i + 1]
        if (b - a) * (c - b) <= 0:
            out.append(0.0)
        else:
            out.append((c - a) / (times[i + 1] - times[i - 1]))
    return out


def encode_stream(curves: list[Curve]) -> bytes:
    """The curve stream for these curves, all cubic with float32 key times."""
    head = bytearray()
    body = bytearray()
    offset = len(curves) * 12
    for curve in curves:
        n = len(curve.times)
        arrive = curve.arrive if len(curve.arrive) == n else tangents(curve.times, curve.values)
        leave = curve.leave if len(curve.leave) == n else arrive
        head += struct.pack("<4B2i", 3, 1, 4, 4, n, offset)
        keys = struct.pack(f"<{n}f", *curve.times)
        for v, a, lv in zip(curve.values, arrive, leave):
            keys += struct.pack("<3f", v, a, lv)
        body += keys
        offset += len(keys)
    return bytes(head + body)


def from_frames(names: list[str], frames: list[list[float]], fps: float = FPS,
                tolerance: float = 0.002) -> list[Curve]:
    """Curves from frames x curves samples. Keys every frame, minus those a straight line between
    their neighbours predicts within `tolerance` (the stock animations are keyed the same way)."""
    curves = []
    count = len(frames)
    for c, name in enumerate(names):
        values = [frames[i][c] for i in range(count)]
        keep = [0]
        for i in range(1, count - 1):
            a, b = keep[-1], i + 1
            predicted = values[a] + (values[b] - values[a]) * (i - a) / (b - a)
            if abs(values[i] - predicted) > tolerance:
                keep.append(i)
        if count > 1:
            keep.append(count - 1)
        times = [i / fps for i in keep]
        kept = [values[i] for i in keep]
        slopes = tangents(times, kept)
        curves.append(Curve(name, times, kept, slopes, slopes))
    return curves


def rebuild(data: bytes, curves: list[Curve], name_index: dict[str, int]) -> bytes:
    """A template's export data (.uexp or UAssetGUI's Extras) with these curves in place of its
    own: a new curve name list (indexes into the package name map, `name_index`) and stream.
    The package header's sizes and name map must then be rewritten, e.g. by UAssetGUI fromjson."""
    at = _layout(data, "template")
    names = struct.pack("<i", len(curves)) + b"".join(struct.pack("<ii", name_index[c.name], 0) for c in curves)
    stream = encode_stream(curves)
    return (data[:at["count_at"]] + names + data[at["names_end"]:at["stream_at"]]
            + struct.pack("<i", len(stream)) + stream + data[at["stream_end"]:])


def read_lipsync(path: Path) -> tuple[dict, list[Curve]]:
    """A line's curves as the lipsync step wrote them (<work>/lipsync/<file_key>.json)."""
    import json

    data = json.loads(path.read_text(encoding="utf-8"))
    curves = []
    for c in data["curves"]:
        slopes = tangents(c["times"], c["values"])
        curves.append(Curve(c["name"], c["times"], c["values"], slopes, slopes))
    return data, curves
