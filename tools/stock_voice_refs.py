#!/usr/bin/env python3
"""Stock voice references and loudness targets for generated dialogue.

Commands
  pick       For each line of a voice script, choose a stock recording of the same
             race/sex voice with the same ESP emotion (type, nearest value), pull it
             from the game pak, decode it and record its transcript. Also measures a
             sample of that voice's stock lines per emotion for loudness targets.
             Writes <out-dir>/refs.json and <out-dir>/wav/<INFO>.wav.
  normalize  Scale generated WAVs to the stock loudness target of their emotion
             (or, for lines converted from a stock recording, to that recording's
             own loudness), keeping the sample peak at or below -1 dBFS.

Every decision is logged (PICK / LOUDNESS_TARGET / NORMALIZED lines) so a run can be
checked from its output alone.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import custom_dialogue as cd  # noqa: E402
from step_progress import Progress  # noqa: E402

EMOTIONS = ["Neutral", "Anger", "Disgust", "Fear", "Sad", "Happy", "Surprise"]
PAK_PREFIX = "OblivionRemastered/Content/WwiseAudio/"
PEAK_CEILING_DB = -0.5  # stock Breton/F lines peak near 0 dBFS
MAX_LIMIT_DB = 9.0


class RefError(Exception):
    pass


# ---------------------------------------------------------------- plugin data

def info_emotions(plugin: Path) -> dict[int, dict[str, Any]]:
    """INFO form id -> {quest, topic, responses: [(number, emotion, value, text)]}."""
    nodes = cd.parse_plugin(plugin.read_bytes())
    quest_ids = {r.form_id: r.editor_id() for r in cd._records(nodes) if r.signature == b"QUST"}
    result: dict[int, dict[str, Any]] = {}
    for group in cd._find_groups(nodes, b"DIAL"):
        topic = ""
        for node in group.children:
            if isinstance(node, cd.Record) and node.signature == b"DIAL":
                topic = node.editor_id()
                continue
            if not isinstance(node, cd.Group) or node.group_type != 7:
                continue
            for info in node.children:
                if not isinstance(info, cd.Record) or info.signature != b"INFO":
                    continue
                qsti = info.get_all(b"QSTI")
                quest = quest_ids.get(struct.unpack("<I", qsti[0])[0], "") if qsti else ""
                result[info.form_id] = {"quest": quest, "topic": topic,
                                        "responses": info_emotions_from_record(info)}
    return result


def info_emotions_from_record(info: cd.Record) -> list[tuple[int, int, int, str]]:
    """(response number, emotion type, emotion value, text) for each TRDT/NAM1 pair of an INFO."""
    responses = []
    pending = None
    for key, value in info.subrecords:
        if key == b"TRDT" and len(value) >= 13:
            emotion, level = struct.unpack_from("<Ii", value)
            pending = (value[12], emotion, level)
        elif key == b"NAM1" and pending is not None:
            responses.append((pending[0], pending[1], pending[2], cd._decode(value).strip()))
            pending = None
    return responses


# ---------------------------------------------------------------- pak access

def pak_banks(pak_list: Path, voice: str) -> dict[tuple[int, int], str]:
    """(INFO id, response number) -> bank path, for one race_sex voice (not altvoice)."""
    pattern = re.compile(
        r"^OblivionRemastered/Content/WwiseAudio/Event/English\(US\)/Play_" + re.escape(voice)
        + r"_(?!altvoice_)[a-z0-9_]+_([0-9a-f]{8})_(\d+)\.bnk$"
    )
    banks = {}
    for line in pak_list.read_text(encoding="utf-8", errors="replace").splitlines():
        match = pattern.match(line.strip())
        if match:
            banks[(int(match.group(1), 16), int(match.group(2)))] = line.strip()
    if not banks:
        raise RefError(f"no Play_{voice}_*.bnk entries in {pak_list}")
    return banks


def save_json(path: Path, data: Any) -> None:
    """Write JSON whole or not at all (a stopped run leaves the last complete copy)."""
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(data), encoding="utf-8")
    part.replace(path)


class PakReader:
    """Reads files straight out of an unencrypted version 11 pak (the game's), decompressing Oodle with
    the oo2core dll repak ships beside itself (zlib needs nothing). About 2 ms a file, where 'repak unpack
    -i' takes about 0.9 s for each file named, as it checks every name against all 241,000 entries."""

    MAGIC = 0x5A6F12E1

    def __init__(self, pak: Path, oodle_dirs: list[Path]):
        import threading
        self.pak = pak
        self.lock = threading.Lock()
        self.file = open(pak, "rb")
        self.file.seek(0, 2)
        size = self.file.tell()
        self.file.seek(max(0, size - 512))
        tail = self.file.read(512)
        at = tail.rfind(struct.pack("<I", self.MAGIC))
        if at < 1:
            raise RefError("not a pak (no footer)")
        _, version, index_offset, index_size = struct.unpack_from("<IIQQ", tail, at)
        if version != 11 or tail[at - 1]:
            raise RefError(f"pak version {version}{', encrypted index' if tail[at - 1] else ''}: only unencrypted version 11 is read here")
        self.methods = [tail[at + 44 + i * 32 : at + 76 + i * 32].split(b"\0")[0].decode("ascii", "replace") for i in range(5)]
        self.file.seek(index_offset)
        index = self.file.read(index_size)
        mount, o = self._fstring(index, 0)
        o += 12  # entry count, path hash seed
        has_hash_index = struct.unpack_from("<I", index, o)[0]
        o += 4 + (36 if has_hash_index else 0)  # its offset, size and sha1
        has_directory = struct.unpack_from("<I", index, o)[0]
        o += 4
        if not has_directory:
            raise RefError("pak has no full directory index")
        dir_offset, dir_size = struct.unpack_from("<QQ", index, o)
        o += 36
        encoded_size = struct.unpack_from("<I", index, o)[0]
        self.encoded = index[o + 4 : o + 4 + encoded_size]
        self.file.seek(dir_offset)
        directory = self.file.read(dir_size)
        prefix = mount.replace("\\", "/").lstrip("./") if mount.replace("\\", "/").strip("./") else ""
        self.entries: dict[str, int] = {}
        o = 4
        for _ in range(struct.unpack_from("<I", directory, 0)[0]):
            folder, o = self._fstring(directory, o)
            count = struct.unpack_from("<I", directory, o)[0]
            o += 4
            for _ in range(count):
                name, o = self._fstring(directory, o)
                self.entries[(prefix + folder + name).lstrip("/")] = struct.unpack_from("<i", directory, o)[0]
                o += 4
        self.oodle = None
        self.oodle_dirs = oodle_dirs

    @staticmethod
    def _fstring(data: bytes, o: int) -> tuple[str, int]:
        n = struct.unpack_from("<i", data, o)[0]
        o += 4
        if n >= 0:
            return data[o : o + max(n - 1, 0)].decode("utf-8", "replace"), o + n
        return data[o : o - 2 * n - 2].decode("utf-16-le"), o - 2 * n

    def _entry(self, at: int) -> dict[str, int]:
        flags = struct.unpack_from("<I", self.encoded, at)[0]
        at += 4
        if flags & 0x3F == 0x3F:
            at += 4  # block size, read again from the entry's own header
        values = []
        for bit in (31, 30, 29):
            if bit == 29 and not (flags >> 23) & 0x3F:
                values.append(values[1])
            elif flags & (1 << bit):
                values.append(struct.unpack_from("<I", self.encoded, at)[0])
                at += 4
            else:
                values.append(struct.unpack_from("<Q", self.encoded, at)[0])
                at += 8
        return {"offset": values[0], "size": values[1], "packed": values[2], "method": (flags >> 23) & 0x3F,
                "blocks": (flags >> 6) & 0xFFFF, "encrypted": (flags >> 22) & 1}

    def _decompress(self, method: str, data: bytes, size: int) -> bytes:
        if method.lower() == "zlib":
            import zlib
            return zlib.decompress(data)
        if method.lower() != "oodle":
            raise RefError(f"pak compression {method!r} is not read here")
        if self.oodle is None:
            import ctypes
            dll = next((d / "oo2core_9_win64.dll" for d in self.oodle_dirs if (d / "oo2core_9_win64.dll").is_file()), None)
            if dll is None:
                raise RefError("no oo2core_9_win64.dll beside repak")
            self.oodle = ctypes.WinDLL(str(dll)).OodleLZ_Decompress
            self.oodle.restype = ctypes.c_ssize_t
            self.oodle.argtypes = [ctypes.c_char_p, ctypes.c_ssize_t, ctypes.c_char_p, ctypes.c_ssize_t] + \
                [ctypes.c_int] * 3 + [ctypes.c_void_p, ctypes.c_ssize_t] + [ctypes.c_void_p] * 3 + \
                [ctypes.c_ssize_t, ctypes.c_int]
        import ctypes
        out = ctypes.create_string_buffer(size)
        if self.oodle(data, len(data), out, size, 1, 0, 0, None, 0, None, None, None, 0, 3) != size:
            raise RefError("Oodle could not decompress a block")
        return out.raw

    def has(self, path: str) -> bool:
        return path in self.entries

    def read(self, path: str) -> bytes:
        e = self._entry(self.entries[path])
        if e["encrypted"]:
            raise RefError(f"{path} is encrypted")
        with self.lock:
            self.file.seek(e["offset"])
            if not e["method"]:
                self.file.read(53)  # the entry's header: offsets, sizes, hash, flags, block size
                return self.file.read(e["size"])
            head = self.file.read(57 + 16 * e["blocks"])
            count = struct.unpack_from("<I", head, 48)[0]
            blocks = [struct.unpack_from("<QQ", head, 52 + 16 * i) for i in range(count)]
            block_size = struct.unpack_from("<I", head, 53 + 16 * count)[0]
            parts = []
            for start, end in blocks:
                self.file.seek(e["offset"] + start)
                parts.append(self.file.read(end - start))
        method = self.methods[e["method"] - 1]
        out = bytearray()
        for data in parts:
            want = min(block_size, e["size"] - len(out)) if block_size else e["size"]
            out += self._decompress(method, data, want)
        if len(out) != e["size"]:
            raise RefError(f"{path}: {len(out)} bytes read, {e['size']} expected")
        return bytes(out)


PAK_READERS: dict[str, "PakReader | RefError"] = {}


def close_pak_readers() -> None:
    for reader in PAK_READERS.values():
        if isinstance(reader, PakReader):
            reader.file.close()
    PAK_READERS.clear()


def pak_reader(repak: Path, pak: Path) -> PakReader | None:
    """One reader per pak for the run (its index takes about a second to read); None if it can't read this pak."""
    key = str(Path(pak).resolve())
    if key not in PAK_READERS:
        try:
            PAK_READERS[key] = PakReader(Path(pak), [Path(repak).parent])
        except (OSError, RefError, struct.error, ValueError) as error:
            PAK_READERS[key] = RefError(str(error))
    reader = PAK_READERS[key]
    return None if isinstance(reader, RefError) else reader


def unpack(repak: Path, pak: Path, paths: list[str], out_dir: Path, what: str = "") -> None:
    """Take these files out of the pak into out_dir: read straight from the pak when it can
    (PakReader), else with repak, 80 names a call. Each file is written whole under a .part name and
    renamed; what finished is listed in out_dir/unpacked.json, so a stopped run carries on."""
    done_path = out_dir / "unpacked.json"
    done = set(json.loads(done_path.read_text(encoding="utf-8"))) if done_path.is_file() else set()
    before = len(paths)
    paths = [p for p in paths if not (p in done and (out_dir / p).is_file())]
    if what and before > len(paths):
        print(f"AUDIO_RESUME unpacked_before={before - len(paths)} to_unpack={len(paths)} what={what}", flush=True)
    if not paths:
        return
    reader = pak_reader(repak, pak)
    if reader is not None:
        try:
            unpack_direct(reader, paths, out_dir, what, done, done_path)
            return
        except RefError as error:  # a compression it doesn't know, say: repak does the rest
            print(f"AUDIO_UNPACK method=repak reason=pak_reader_failed error={error}", flush=True)
            paths = [p for p in paths if p not in done]
    elif what:
        print(f"AUDIO_UNPACK method=repak reason={PAK_READERS.get(str(Path(pak).resolve()), 'no pak reader')}", flush=True)
    progress = Progress("unpack", len(paths), what + " (repak: 80 a call, about a minute each)") if what else None
    for start in range(0, len(paths), 80):
        command = [str(repak), "unpack", "-q", "-f", "-o", str(out_dir)]
        for path in paths[start : start + 80]:
            command += ["-i", path]
        command.append(str(pak))
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode:
            raise RefError(f"repak unpack failed: {result.stderr.strip()}")
        done.update(paths[start : start + 80])
        out_dir.mkdir(parents=True, exist_ok=True)
        save_json(done_path, sorted(done))
        if progress:
            progress.step(len(paths[start : start + 80]))


def unpack_direct(reader: PakReader, paths: list[str], out_dir: Path, what: str, done: set, done_path: Path) -> None:
    """unpack() with the PakReader: a file not in the pak is left out, as repak does."""
    import time
    started = time.monotonic()
    progress = Progress("unpack", len(paths), what + " (read straight from the pak)") if what else None
    missing = 0
    try:
        for n, path in enumerate(paths, 1):
            if reader.has(path):
                dest = out_dir / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                part = dest.with_name(dest.name + ".part")
                part.write_bytes(reader.read(path))
                part.replace(dest)
                done.add(path)
            else:
                missing += 1
            if progress:
                progress.step()
            if n % 200 == 0:
                save_json(done_path, sorted(done))
    finally:
        out_dir.mkdir(parents=True, exist_ok=True)
        save_json(done_path, sorted(done))
    if what:
        print(f"AUDIO_UNPACK method=pak_reader files={len(paths) - missing} not_in_pak={missing} "
              f"seconds={time.monotonic() - started:.1f} what={what}", flush=True)


def bank_media(bank: bytes) -> tuple[int, bytes | None]:
    """Return (media id, embedded WEM or None) for a single-sound voice bank."""
    chunks = {}
    offset = 0
    while offset + 8 <= len(bank):
        tag, size = bank[offset : offset + 4], struct.unpack_from("<I", bank, offset + 4)[0]
        chunks[tag] = bank[offset + 8 : offset + 8 + size]
        offset += 8 + size
    hirc = chunks.get(b"HIRC")
    if not hirc:
        raise RefError("bank has no HIRC")
    count = struct.unpack_from("<I", hirc)[0]
    position = 4
    source_id = None
    for _ in range(count):
        kind, size = struct.unpack_from("<BI", hirc, position)
        if kind == 2 and source_id is None:
            source_id = struct.unpack_from("<I", hirc, position + 5 + 9)[0]
        position += 5 + size
    if source_id is None:
        raise RefError("bank has no sound object")
    if b"DIDX" in chunks and b"DATA" in chunks:
        didx = chunks[b"DIDX"]
        for entry in range(0, len(didx), 12):
            media_id, media_offset, media_size = struct.unpack_from("<III", didx, entry)
            if media_id == source_id:
                return source_id, chunks[b"DATA"][media_offset : media_offset + media_size]
    return source_id, None


# ---------------------------------------------------------------- audio

def decode(vgmstream: Path, wem: Path, wav: Path) -> None:
    """Decode to <name>.part.wav, then rename: a stopped run never leaves a half wav that looks done."""
    part = wav.with_name(wav.stem + ".part.wav")
    result = subprocess.run([str(vgmstream), "-o", str(part), str(wem)], capture_output=True, text=True)
    if result.returncode or not part.is_file():
        raise RefError(f"vgmstream could not decode {wem.name}: {result.stderr.strip()}")
    part.replace(wav)


def measure(ffmpeg: Path, wav: Path) -> dict[str, float]:
    """Integrated loudness (LUFS), sample peak (dBFS) and duration (s) via ffmpeg."""
    result = subprocess.run(
        [str(ffmpeg), "-nostdin", "-hide_banner", "-nostats", "-i", str(wav),
         "-af", "ebur128=peak=sample", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    text = result.stderr
    summary = text[text.rfind("Summary:"):]
    loud = re.search(r"I:\s+(-?[\d.]+|-inf) LUFS", summary)
    peak = re.search(r"Peak:\s+(-?[\d.]+|-inf) dBFS", summary)
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
    if not (loud and peak and dur):
        raise RefError(f"ffmpeg ebur128 gave no summary for {wav}")
    seconds = int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3))
    return {
        "lufs": float(loud.group(1)) if loud.group(1) != "-inf" else float("-inf"),
        "peak_db": float(peak.group(1)) if peak.group(1) != "-inf" else float("-inf"),
        "seconds": round(seconds, 3),
    }


def fetch_clips(keys: list[tuple[int, int]], banks: dict, args: argparse.Namespace, work: Path, wav_dir: Path) -> dict:
    """Extract, decode and measure stock clips; returns key -> measurement (missing on failure)."""
    wanted = [k for k in keys if not (wav_dir / f"{k[0]:08X}_{k[1]}.wav").is_file()]
    unpack(args.repak, args.pak, [banks[k] for k in wanted], work, "stock voice banks taken from the game pak")
    media_paths = {}
    for key in wanted:
        bank_file = work / banks[key]
        if not bank_file.is_file():
            print(f"SKIP {key[0]:08X}_{key[1]} reason=bank_not_extracted")
            continue
        media_id, embedded = bank_media(bank_file.read_bytes())
        wem = work / f"{key[0]:08X}_{key[1]}.wem"
        if embedded is not None:
            wem.write_bytes(embedded)
        else:
            media_paths[key] = f"{PAK_PREFIX}Media/English(US)/{media_id}.wem"
    unpack(args.repak, args.pak, sorted(set(media_paths.values())), work, "stock recordings taken from the game pak")
    for key, media in media_paths.items():
        source = work / media
        if source.is_file():
            (work / f"{key[0]:08X}_{key[1]}.wem").write_bytes(source.read_bytes())
    measured = {}
    # measurements of the wavs as they are (size and time): a stopped run keeps those it made
    cache_path = wav_dir / "measured.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.is_file() else {}
    found = len(keys) - len(wanted)
    if found:
        print(f"AUDIO_RESUME recordings_found={found} of {len(keys)} measured_before={len(cache)} "
              f"(decoded before: kept)", flush=True)
    progress = Progress("decode", len(keys), "stock recordings decoded and measured")
    fresh = 0
    for key in keys:
        progress.step()
        name = f"{key[0]:08X}_{key[1]}"
        wav = wav_dir / f"{name}.wav"
        if not wav.is_file():
            wem = work / f"{name}.wem"
            if not wem.is_file():
                print(f"SKIP {name} reason=media_not_found")
                continue
            decode(args.vgmstream, wem, wav)
        stat = wav.stat()
        stamp = [stat.st_size, stat.st_mtime_ns]
        if cache.get(name, [None])[:2] == stamp:
            measured[key] = cache[name][2]
            continue
        measured[key] = measure(args.ffmpeg, wav)
        cache[name] = stamp + [measured[key]]
        fresh += 1
        if fresh % 25 == 0:
            save_json(cache_path, cache)
    save_json(cache_path, cache)
    return measured


# ---------------------------------------------------------------- pick

def usable_text(text: str) -> bool:
    return 25 <= len(text) <= 160 and not re.search(r"[*<>\[\]{}]", text) and text.isascii()


def pick(args: argparse.Namespace) -> int:
    voice_script = json.loads(args.voice_script.read_text(encoding="utf-8"))
    lines = voice_script["entries"]
    plugin_infos = info_emotions(args.plugin)
    stock = info_emotions(args.esm)
    banks = pak_banks(args.pak_list, args.voice)

    # emotion of each script line, from its own INFO
    line_emotion = {}
    for line in lines:
        info = plugin_infos.get(int(line["form_id"], 16))
        if not info or not info["responses"]:
            raise RefError(f"INFO {line['form_id']} not found in {args.plugin.name}")
        _, emotion, value, _ = info["responses"][0]
        line_emotion[line["voice_key"]] = (emotion, value)

    # stock clips of this voice, with usable transcripts
    pool = []
    for (form_id, number), bank in banks.items():
        info = stock.get(form_id)
        if not info:
            continue
        for resp_number, emotion, value, text in info["responses"]:
            if resp_number == number and usable_text(text):
                pool.append({"key": (form_id, number), "emotion": emotion, "value": value, "text": text,
                             "quest": info["quest"], "topic": info["topic"]})
    print(f"POOL voice={args.voice} banks={len(banks)} usable_clips={len(pool)}")

    import tool_paths
    work = tool_paths.temp_dir("stock_voice_refs_")  # in the tool's cache folder, not the system's
    wav_dir = args.out_dir / "wav"
    wav_dir.mkdir(parents=True, exist_ok=True)

    # candidate references per (emotion, value) bucket, nearest value first
    buckets = sorted(set(line_emotion.values()))
    candidates = {}
    for emotion, value in buckets:
        same = [c for c in pool if c["emotion"] == emotion]
        same.sort(key=lambda c: (abs(c["value"] - value), len(c["text"]) < 50, c["key"]))
        candidates[(emotion, value)] = same[: args.candidates]

    # loudness sample per emotion: evenly spaced through that emotion's clips
    sample = {}
    for emotion in sorted({e for e, _ in buckets}):
        same = sorted((c for c in pool if c["emotion"] == emotion), key=lambda c: c["key"])
        step = max(1, len(same) // args.loudness_sample)
        sample[emotion] = same[::step][: args.loudness_sample]

    keys = sorted({c["key"] for cs in candidates.values() for c in cs} | {c["key"] for cs in sample.values() for c in cs})
    measured = fetch_clips(keys, banks, args, work, wav_dir)

    targets = {}
    for emotion, clips in sample.items():
        values = [measured[c["key"]]["lufs"] for c in clips if c["key"] in measured and measured[c["key"]]["lufs"] > -70]
        if not values:
            raise RefError(f"no measurable stock clips for emotion {EMOTIONS[emotion]}")
        targets[EMOTIONS[emotion]] = round(statistics.median(values), 1)
        print(f"LOUDNESS_TARGET emotion={EMOTIONS[emotion]} median_lufs={targets[EMOTIONS[emotion]]} "
              f"clips={len(values)} min={min(values):.1f} max={max(values):.1f}")

    references = {}
    valid = {}
    for bucket, cs in candidates.items():
        valid[bucket] = [c for c in cs if c["key"] in measured
                         and args.min_seconds <= measured[c["key"]]["seconds"] <= args.max_seconds]
        if not valid[bucket]:
            raise RefError(f"no stock reference for {EMOTIONS[bucket[0]]} {bucket[1]} "
                           f"between {args.min_seconds}s and {args.max_seconds}s")
    used = {bucket: 0 for bucket in valid}
    assignments = {}
    for line in lines:
        bucket = line_emotion[line["voice_key"]]
        choice = valid[bucket][used[bucket] % len(valid[bucket])]
        used[bucket] += 1
        name = f"{choice['key'][0]:08X}_{choice['key'][1]}"
        references[name] = {
            "wav": str((wav_dir / f"{name}.wav").resolve()),
            "text": choice["text"], "emotion": EMOTIONS[choice["emotion"]], "value": choice["value"],
            "quest": choice["quest"], "topic": choice["topic"], **measured[choice["key"]],
        }
        assignments[line["voice_key"]] = {"reference": name, "emotion": EMOTIONS[bucket[0]], "value": bucket[1]}
        print(f"PICK line={line['voice_key']} emotion={EMOTIONS[bucket[0]]}:{bucket[1]} ref={name} "
              f"ref_emotion={EMOTIONS[choice['emotion']]}:{choice['value']} ref_s={measured[choice['key']]['seconds']} "
              f"text={choice['text']!r}")

    out = {
        "format": "custom-dialogue-stock-references", "version": 1, "voice": args.voice,
        "loudness_targets": targets, "references": references, "assignments": assignments,
    }
    (args.out_dir / "refs.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"PICK_DONE lines={len(assignments)} references={len(references)} out={args.out_dir / 'refs.json'}")
    return 0


# ---------------------------------------------------------------- normalize

def _apply_gain(ffmpeg: Path, source: Path, dest: Path, gain_db: float, limit: bool) -> None:
    chain = f"volume={gain_db:.2f}dB"
    if limit:
        ceiling = 10 ** (PEAK_CEILING_DB / 20)
        chain += f",alimiter=limit={ceiling:.4f}:attack=2:release=40:level=disabled:latency=1"
    result = subprocess.run(
        [str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
         "-af", chain, "-c:a", "pcm_f32le", str(dest)],
        capture_output=True, text=True,
    )
    if result.returncode:
        raise RefError(f"ffmpeg gain failed for {source.name}: {result.stderr.strip()}")


def match_loudness(ffmpeg: Path, wav: Path, dest: Path, target: float) -> dict[str, Any]:
    """Write `dest`: `wav` at `target` LUFS (integrated). Where the gain would push peaks past
    PEAK_CEILING_DB a fast limiter shaves the transients; it is never asked for more than
    MAX_LIMIT_DB (then the line stays quieter than the target and `capped` is set)."""
    before = measure(ffmpeg, wav)
    gain = target - before["lufs"]
    wanted_limit = max(0.0, before["peak_db"] + gain - PEAK_CEILING_DB)
    capped = wanted_limit > MAX_LIMIT_DB
    if capped:
        gain -= wanted_limit - MAX_LIMIT_DB
    limited_db = max(0.0, before["peak_db"] + gain - PEAK_CEILING_DB)
    after = None
    for _ in range(3):  # the limiter lowers loudness a little: correct up to twice
        _apply_gain(ffmpeg, wav, dest, gain, limited_db > 0)
        after = measure(ffmpeg, dest)
        if capped or abs(after["lufs"] - target) <= 0.3 or limited_db == 0:
            break
        gain += target - after["lufs"]
        limited_db = min(MAX_LIMIT_DB, max(0.0, before["peak_db"] + gain - PEAK_CEILING_DB))
    return {"before_lufs": before["lufs"], "gain_db": gain, "limited_db": limited_db, "capped": capped,
            "wanted_limit_db": wanted_limit, "after_lufs": after["lufs"], "peak_db": after["peak_db"],
            "seconds": after["seconds"]}


def normalize(args: argparse.Namespace) -> int:
    """Bring each line to its target loudness. Where the gain would push peaks past the ceiling,
    a fast limiter shaves the transients (logged as limited_db, the peak reduction asked of it)."""
    refs = json.loads(args.refs.read_text(encoding="utf-8"))
    targets = refs["loudness_targets"]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    limited = 0
    count = 0
    for wav in sorted(args.in_dir.glob("*.wav")):
        key = wav.stem.upper()
        assignment = refs["assignments"].get(key)
        if assignment is None:
            print(f"SKIP {wav.name} reason=no_assignment")
            continue
        if assignment.get("match_source"):
            target = refs["references"][assignment["reference"]]["lufs"]
            basis = "source"
        else:
            target = targets[assignment["emotion"]]
            basis = assignment["emotion"]
        result = match_loudness(args.ffmpeg, wav, args.out_dir / wav.name, target)
        if result["capped"]:
            raise RefError(f"{wav.name} needs {result['wanted_limit_db']:.1f} dB of limiting (max {MAX_LIMIT_DB})")
        limited += result["limited_db"] > 0
        count += 1
        print(f"NORMALIZED line={key} basis={basis} target_lufs={target:.1f} before_lufs={result['before_lufs']:.1f} "
              f"gain_db={result['gain_db']:+.2f} limited_db={result['limited_db']:.1f} "
              f"after_lufs={result['after_lufs']:.1f} peak_db={result['peak_db']:.1f}")
    print(f"NORMALIZE_DONE lines={count} limited={limited} ceiling_db={PEAK_CEILING_DB}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    tools = argparse.ArgumentParser(add_help=False)
    tools.add_argument("--ffmpeg", type=Path, required=True)

    p = commands.add_parser("pick", parents=[tools])
    p.add_argument("voice_script", type=Path)
    p.add_argument("--plugin", type=Path, required=True, help="plugin holding the script's INFOs (emotions)")
    p.add_argument("--esm", type=Path, required=True, help="Oblivion.esm (stock INFO text and emotions)")
    p.add_argument("--pak", type=Path, required=True, help="OblivionRemastered-Windows.pak")
    p.add_argument("--pak-list", type=Path, required=True, help="output of 'repak list' for that pak")
    p.add_argument("--repak", type=Path, required=True)
    p.add_argument("--vgmstream", type=Path, required=True)
    p.add_argument("--voice", default="breton_f", help="race_sex voice prefix, e.g. breton_f")
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--candidates", type=int, default=6, help="references tried per emotion bucket")
    p.add_argument("--loudness-sample", type=int, default=25, help="stock clips measured per emotion")
    p.add_argument("--min-seconds", type=float, default=2.0)
    p.add_argument("--max-seconds", type=float, default=9.0)

    n = commands.add_parser("normalize", parents=[tools])
    n.add_argument("--refs", type=Path, required=True)
    n.add_argument("--in-dir", type=Path, required=True)
    n.add_argument("--out-dir", type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        return pick(args) if args.command == "pick" else normalize(args)
    except (OSError, RefError, cd.DialogueError) as exc:
        print(f"stock_voice_refs: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
