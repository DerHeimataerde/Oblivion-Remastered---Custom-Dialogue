#!/usr/bin/env python3
"""Give one NPC a voice of their own: for the stock lines they speak, and for their own plugin's lines.

The Remaster picks a line's audio by sex/race/voice-type from the line's TESTopicInfo asset, so
a stock line can't be revoiced for one NPC without touching every NPC of that race. Instead:
an add-on plugin holds a copy of each stock INFO the NPC can say, with the stock conditions plus
`GetIsID <npc> == 1`, `GetQuestRunning <source quest> == 1` and the source quest's own conditions,
in a quest one priority step above the source quest. The NPC's own lines (new INFOs in their
plugin) are voiced where they are, each borrowing a stock line's lip sync and voice bank.
With copies_plugin npc (a modded NPC), the copies go into a copy of the NPC mod's own plugin
instead of an add-on: every record of it kept as it was, the copy quests and INFOs added.

Each line is voiced through: SyncMap -> cloned stock TESTopicInfo (keeps the stock lip-sync
animation) -> new AkAudioEvent -> Wwise bank (a copy of the stock line's, keeping the game's
voice chain) -> external Opus WEM, plus a loose 44.1 kHz timing MP3. The creator supplies one
recording per line; the tool matches it to the stock line's loudness.

Commands (each logs what it did; see the *_DONE lines). docs/GUIDE.md has the walkthrough.
  plan    choose the lines: stock INFOs to copy, and (--own-lines) the NPC plugin's own; assign
          form ids, file keys, asset and event names -> plan.json and <plan>-lines.csv (the
          script: one row per audio file to supply)
  spoken  the words each line is said with: its text without stage directions (*LAUGH*,
          [Gasp!]): a laugh or a breath for CosyVoice where one stood -> <plan>-spoken.json
  script  --export FILE: every line's text and spoken words as a CSV, to edit outside (e.g. in a
          spreadsheet); --import FILE: its spoken column read back (--dry-run: only say what changes)
  esp     write the add-on plugin from the plan (nothing when there are no copies), or with
          copies_plugin npc the NPC's plugin with the copies added
  audio   pull and decode each line's stock recording (loudness and length references; vc/tts input)
  sample  optional (CosyVoice): speak lines as samples to choose from on the Lines page: in the
          stock voice, or in any voice clip's; a line's chosen sample is converted by generate
  generate optional (CosyVoice): make the audio instead of recording it, as --copies-audio and
          --own-audio say: speak (the target voice says the words) or convert (a source turned into
          the target voice: --copies-source / --own-source: the game's recording, your take or
          recording, the stock voice saying the words, or --source-voice saying them). Each line's
          voice clip is recorded; --remake-other-voice makes again the lines made in another one
  vc      optional (CosyVoice): convert the copies' stock recordings to a target voice
  tts     optional (CosyVoice): speak the own lines in the target voice
  lipsync optional (needs numpy): mouth movement for the new audio: stock lip sync retimed for
          copies, generated for own lines (a model trained on the voice's stock lip sync)
  check   list missing, duplicate and unmatched audio files, and copies far from the stock length
  assets  from your audio (any format ffmpeg reads): dialogue and event assets, banks, WEMs,
          timing MP3s, the IoStore container, the voice pak and the SyncMaps
  build   esp, then assets
Settings can come from a JSON project file (--project); command-line options win over it.
Programs, the game folder and CosyVoice not given are looked for (tool_paths.py); setup_tools.py
installs what is missing. vc, tts, generate and lipsync re-run themselves with a Python that can
run them (the CosyVoice Python; numpy from setup_tools.py) when this one can't.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
import zlib
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import custom_dialogue as cd  # noqa: E402
import stock_voice_refs as svr  # noqa: E402
import face_anim as fa  # noqa: E402
import tool_paths as tp  # noqa: E402
import wwise_opus  # noqa: E402
from step_progress import Progress, busy  # noqa: E402

FN_GET_QUEST_RUNNING = 56
FN_GET_IS_CLASS, FN_GET_IS_RACE, FN_GET_IS_SEX, FN_GET_IN_FACTION, FN_GET_IS_ID = 68, 69, 70, 71, 72
FN_GET_IS_REFERENCE = 136
DIALOG_DIR = "OblivionRemastered/Content/Forms/miscellaneous/dialog"
FACE_DIR = "OblivionRemastered/Content/Art/Animation/Humanoid/Facial"
FACE_PACKAGE_DIR = "/Game/Art/Animation/Humanoid/Facial"
EVENT_PACKAGE_DIR = "/Game/WwiseAudio/Events/Voice/oblivion"
CONTENT = "OblivionRemastered/Content"


class CopyError(Exception):
    pass


# The legacy engine reads a line's loose MP3 before the Remaster plays its Wwise event. In testing,
# a 24 kHz (MPEG-2) MP3 left a line silent; the same audio as a 44.1 kHz MPEG-1 MP3 played.
# Stock timing MP3s are 44.1 kHz mono 32 kbps.
TIMING_MP3_ARGS = ["-ac", "1", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "32k"]


def encode_timing_mp3(ffmpeg: Path, wav: Path, mp3: Path) -> None:
    """Write the line's loose timing MP3 (44.1 kHz MPEG-1 Layer III, mono, 32 kbps)."""
    temporary = mp3.with_suffix(".tmp.mp3")
    result = subprocess.run([str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                             "-i", str(wav), *TIMING_MP3_ARGS, str(temporary)], capture_output=True, text=True)
    if result.returncode:
        temporary.unlink(missing_ok=True)
        raise CopyError(f"mp3 encode failed for {wav.name}: {result.stderr.strip()}")
    temporary.replace(mp3)


def mp3_format(mp3: bytes) -> tuple[str, int]:
    """(MPEG version, sample rate) of the first frame, skipping an ID3v2 tag."""
    offset = 0
    if mp3[:3] == b"ID3":
        offset = 10 + ((mp3[6] << 21) | (mp3[7] << 14) | (mp3[8] << 7) | mp3[9])
    while offset + 2 < len(mp3) and not (mp3[offset] == 0xFF and mp3[offset + 1] & 0xE0 == 0xE0):
        offset += 1
    if offset + 2 >= len(mp3):
        raise CopyError("no MPEG frame found")
    version = {3: "MPEG1", 2: "MPEG2", 0: "MPEG2.5"}.get((mp3[offset + 1] >> 3) & 3, "reserved")
    rates = {"MPEG1": (44100, 48000, 32000), "MPEG2": (22050, 24000, 16000), "MPEG2.5": (11025, 12000, 8000)}
    index = (mp3[offset + 2] >> 2) & 3
    if version not in rates or index == 3:
        raise CopyError("bad MPEG frame header")
    return version, rates[version][index]


def fnv1_32(text: str) -> int:
    value = 2166136261
    for byte in text.lower().encode("utf-8"):
        value = (value * 16777619) & 0xFFFFFFFF
        value ^= byte
    return value


# ======================================================================== plan

def npc_profile(plugin: Path, npc_local: int) -> dict[str, Any]:
    for record in cd._records(cd.parse_plugin(plugin.read_bytes())):
        if record.signature == b"NPC_" and record.form_id & 0xFFFFFF == npc_local:
            acbs = record.get_all(b"ACBS")[0]
            return {
                "editor_id": record.editor_id(),
                "form_id": record.form_id,
                "female": bool(struct.unpack_from("<I", acbs)[0] & 1),
                "race": struct.unpack("<I", record.get_all(b"RNAM")[0])[0],
                "class": struct.unpack("<I", record.get_all(b"CNAM")[0])[0],
                "factions": {struct.unpack_from("<I", v)[0] for v in record.get_all(b"SNAM")},
            }
    raise CopyError(f"NPC {npc_local:06X} not found in {plugin.name}")


def plugin_npcs(plugin: Path) -> list[dict[str, Any]]:
    """The NPC_ records of a plugin: its own NPCs first, then the stock (or other masters') NPCs it
    changes, each by name. `defined_in` is the file the NPC belongs to."""
    data = plugin.read_bytes()
    masters = plugin_header(data)["masters"]
    out = []
    for record in cd._records(cd.parse_plugin(data)):
        if record.signature != b"NPC_":
            continue
        index = record.form_id >> 24
        full = record.get_all(b"FULL")
        acbs = record.get_all(b"ACBS")
        out.append({"editor_id": record.editor_id(), "local": f"{record.form_id & 0xFFFFFF:06X}",
                    "form_id": f"{record.form_id:08X}",
                    "name": full[0].split(b"\0")[0].decode("cp1252", "replace") if full else "",
                    "female": bool(acbs and struct.unpack_from("<I", acbs[0])[0] & 1),
                    "defined_in": masters[index] if index < len(masters) else plugin.name})
    return sorted(out, key=lambda n: (n["defined_in"] != plugin.name, (n["name"] or n["editor_id"]).lower()))


def find_npc(plugin: Path, text: str, npcs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """An NPC of the plugin by editor id, or by form id (the last 6 digits, or all 8)."""
    wanted = text.strip()
    npcs = plugin_npcs(plugin) if npcs is None else npcs
    for npc in npcs:
        if npc["editor_id"].lower() == wanted.lower():
            return npc
    if re.fullmatch(r"[0-9A-Fa-f]{1,8}", wanted):
        local = int(wanted, 16) & 0xFFFFFF
        hits = [n for n in npcs if int(n["local"], 16) == local]
        if hits:
            return hits[0]
    raise CopyError(f"npc {text!r}: {plugin.name} has no NPC with that editor id or form id")


def derived_masters(npc_plugin: Path, npc: dict[str, Any]) -> list[str]:
    """An add-on's masters: Oblivion.esm, the file the NPC belongs to, then the NPC's plugin."""
    masters = ["Oblivion.esm"]
    for name in (npc["defined_in"], npc_plugin.name):
        if name.lower() not in (m.lower() for m in masters):
            masters.append(name)
    return masters


def npc_form_id(args: argparse.Namespace, npc: dict[str, Any]) -> int:
    """The NPC's form id as the add-on sees it (its masters' numbering)."""
    lower = [m.lower() for m in args.masters]
    if npc["defined_in"].lower() not in lower:
        raise CopyError(f"masters {args.masters} lack {npc['defined_in']}, the file the NPC "
                        f"{npc['editor_id']} belongs to. Remove masters from the project: the tool works them "
                        f"out from npc_plugin")
    form = lower.index(npc["defined_in"].lower()) << 24 | int(npc["local"], 16)
    if re.fullmatch(r"[0-9A-Fa-f]{8}", args.npc.strip()) and int(args.npc, 16) != form:
        raise CopyError(f"npc {args.npc}: with masters {args.masters} the NPC {npc['editor_id']} is {form:08X}. "
                        f"Give the editor id ({npc['editor_id']}) or the last 6 digits ({npc['local']}) instead")
    return form


def parse_ctda(value: bytes) -> dict[str, Any]:
    kind = value[0]
    compare, function, param1, param2 = struct.unpack_from("<fIII", value, 4)
    return {"op": kind >> 5, "or": bool(kind & 1), "target": bool(kind & 2), "global": bool(kind & 4),
            "value": compare, "function": function, "param1": param1, "param2": param2}


def ruled_out(conditions: list[bytes], npc: dict[str, Any]) -> str | None:
    """A reason the NPC can never pass these conditions, judged only on plain AND conditions."""
    for raw in conditions:
        if len(raw) < 20:
            continue
        c = parse_ctda(raw)
        if c["or"] or c["target"] or c["global"]:
            continue
        def passes(subject_true: bool) -> bool:
            x = 1.0 if subject_true else 0.0
            return {0: x == c["value"], 1: x != c["value"], 2: x > c["value"], 3: x >= c["value"],
                    4: x < c["value"], 5: x <= c["value"]}.get(c["op"], True)
        f, p = c["function"], c["param1"]
        # form ids compare as the NPC's plugin numbers them (its first master is Oblivion.esm)
        if f == FN_GET_IS_ID and not passes(p == npc["form_id"]):
            return "GetIsID"
        if f == FN_GET_IS_REFERENCE and not passes(False):
            return "GetIsReference"
        if f == FN_GET_IS_RACE and not passes(p == npc["race"]):
            return "GetIsRace"
        if f == FN_GET_IS_SEX and not passes((p == 1) == npc["female"]):
            return "GetIsSex"
        if f == FN_GET_IN_FACTION and not passes(p in npc["factions"]):
            return "GetInFaction"
        if f == FN_GET_IS_CLASS and not passes(p == npc["class"]):
            return "GetIsClass"
    return None


DIAL_TYPES = ["Topic", "Conversation", "Combat", "Persuasion", "Detection", "Service", "Misc"]


def modern_subrecords(info: cd.Record) -> list[tuple[bytes, bytes]]:
    """The INFO's subrecords with old-format ones converted: CTDT (20-byte condition) becomes CTDA
    (the same fields plus 4 unused bytes), an empty SCHD (old script header) becomes an empty SCHR.
    47 Oblivion.esm INFOs use the old format; none has a non-empty SCHD."""
    out = []
    for key, value in info.subrecords:
        if key == b"CTDT":
            if len(value) != 20:
                raise CopyError(f"INFO {info.form_id:08X}: CTDT of {len(value)} bytes")
            key, value = b"CTDA", value + b"\0\0\0\0"
        elif key == b"SCHD":
            if any(value):
                raise CopyError(f"INFO {info.form_id:08X}: non-empty old script header (SCHD)")
            key, value = b"SCHR", b"\0" * 20
        out.append((key, value))
    return out


def info_conditions(info: cd.Record) -> list[bytes]:
    return [v for k, v in modern_subrecords(info) if k == b"CTDA"]


def quest_conditions(record: cd.Record) -> list[bytes]:
    found = []
    for key, value in record.subrecords:
        if key == b"INDX":
            break
        if key == b"CTDA":
            found.append(value)
    return found


def game_pak_list(args: argparse.Namespace) -> Path:
    """The game pak's file list ('repak list'), given or made once and cached in the work dir."""
    if getattr(args, "pak_list", None):
        return args.pak_list
    if not (args.pak and args.repak and args.work_dir):
        raise CopyError("plan needs --pak-list, or --pak (or --game-dir), --repak and --work-dir to make one")
    cached = args.work_dir / "game-pak-list.txt"
    if not cached.is_file():
        result = subprocess.run([str(args.repak), "list", str(args.pak)], capture_output=True, text=True)
        if result.returncode:
            raise CopyError(f"repak list failed: {result.stderr.strip()}")
        args.work_dir.mkdir(parents=True, exist_ok=True)
        cached.write_text(result.stdout, encoding="utf-8")
    return cached


def dial_info_groups(nodes: list[Any]):
    """(DIAL record, its INFO children group) for every topic in a parsed plugin."""
    for top in cd._find_groups(nodes, b"DIAL"):
        dial = None
        for node in top.children:
            if isinstance(node, cd.Record) and node.signature == b"DIAL":
                dial = node
            elif isinstance(node, cd.Group) and node.group_type == 7 and dial is not None:
                yield dial, node


def emotion_name(emotion: int) -> str:
    return svr.EMOTIONS[emotion] if emotion < len(svr.EMOTIONS) else str(emotion)


def stock_voice_lines(nodes: list[Any], banks: dict[tuple[int, int], str]) -> list[dict[str, Any]]:
    """Every stock INFO with a recording in this voice for each response: the candidates for an own
    line's template (its lip-sync animation, voice bank and loudness reference)."""
    lines = []
    for dial, info_group in dial_info_groups(nodes):
        for info in info_group.children:
            if not isinstance(info, cd.Record) or info.signature != b"INFO":
                continue
            responses = svr.info_emotions_from_record(info)
            if not responses or any((info.form_id, n) not in banks for n, _, _, _ in responses):
                continue
            lines.append({"info": info.form_id, "topic": dial.editor_id(),
                          "responses": [(n, emotion_name(e), len(t)) for n, e, _, t in responses]})
    return lines


def pick_template(responses: list[dict[str, Any]], candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The stock line most like an own line: the same response numbers, then the same emotion for
    each response, then the closest text length (a stand-in for the spoken length)."""
    numbers = [r["n"] for r in responses]
    best = None
    for candidate in candidates:
        if [n for n, _, _ in candidate["responses"]] != numbers:
            continue
        score = sum((0 if emotion == r["emotion"] else 1000) + abs(length - len(r["text"]))
                    for r, (_, emotion, length) in zip(responses, candidate["responses"]))
        if best is None or (score, candidate["info"]) < best[0]:
            best = ((score, candidate["info"]), candidate)
    return best[1] if best else None


def plan_own_lines(args: argparse.Namespace, npc_form: int, npc: dict[str, Any], esm_quests: dict[int, Any],
                   banks: dict[tuple[int, int], str], candidates: list[dict[str, Any]],
                   previous: dict[str, Any] | None) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The NPC plugin's own voiced lines: its new INFOs that the NPC can say and that have text.
    They are voiced where they are (no copies): their dialogue assets are mapped in the NPC
    plugin's SyncMap, their timing MP3s go in its voice folder."""
    if args.npc_plugin.resolve() == args.esm.resolve():
        raise CopyError("--own-lines needs the NPC's own plugin; a stock NPC has no own lines")
    nodes = cd.parse_plugin(args.npc_plugin.read_bytes())
    records = cd._records(nodes)
    own_index = len(records[0].get_all(b"MAST"))
    quests = {**esm_quests, **{r.form_id: r for r in records if r.signature == b"QUST"}}
    old = {e["form_id"]: e for e in (previous or {}).get("own", [])}
    by_info = {c["info"]: c for c in candidates}
    race_folder, sex_folder = args.voice_folder.split("/")
    own_quests = set(args.own_quests or [])
    own: list[dict[str, Any]] = []
    skipped: dict[str, int] = {}
    for dial, info_group in dial_info_groups(nodes):
        for info in info_group.children:
            if not isinstance(info, cd.Record) or info.signature != b"INFO" or info.form_id >> 24 != own_index:
                continue
            qsti = info.get_all(b"QSTI")
            quest = quests.get(struct.unpack("<I", qsti[0])[0]) if qsti else None
            if own_quests and (quest is None or quest.editor_id() not in own_quests):
                continue
            conditions = info_conditions(info) + (quest_conditions(quest) if quest else [])
            reason = ruled_out(conditions, npc)
            responses = [{"n": n, "text": t, "emotion": emotion_name(e), "emotion_value": v}
                         for n, e, v, t in svr.info_emotions_from_record(info) if t.strip()]
            if not responses:
                reason = reason or "no_text"
            template = None
            if not reason:
                kept = old.get(f"{info.form_id:08X}")
                if kept and int(kept["template_info"], 16) in by_info and \
                        [r["n"] for r in kept["responses"]] == [r["n"] for r in responses]:
                    template = by_info[int(kept["template_info"], 16)]
                template = template or pick_template(responses, candidates)
                if template is None:
                    reason = "no_template"
            if reason:
                skipped[reason] = skipped.get(reason, 0) + 1
                continue
            parsed = [parse_ctda(c) for c in conditions]
            restricted = any(c["function"] == FN_GET_IS_ID and c["param1"] & 0xFFFFFF == npc_form & 0xFFFFFF
                             and not c["or"] for c in parsed)
            local = info.form_id & 0xFFFFFF
            topic = dial.editor_id()
            token = f"{topic.lower()}_{local:08x}"
            event_base = f"Play_{args.voice}_{args.prefix.lower()}own_{token}"
            quest_id = quest.editor_id() if quest else ""
            for response in responses:
                n = response["n"]
                mp3 = [f"{race_folder}/{sex_folder}/{topic}_{local:08X}_{n}.mp3"]
                if quest_id:
                    mp3.insert(0, f"{race_folder}/{sex_folder}/{quest_id}_{topic}_{local:08X}_{n}.mp3")
                response.update({"key": f"OWN_{local:06X}_{n}", "event": f"{event_base}_{n}",
                                 "event_base": event_base, "stock_bank": banks[(template["info"], n)], "mp3": mp3})
            own.append({"kind": "own", "form_id": f"{info.form_id:08X}", "local": f"{local:06X}", "topic": topic,
                        "quest": quest_id, "template_info": f"{template['info']:08X}",
                        "template_topic": template["topic"], "dialog_asset": f"{args.prefix.lower()}_own_{token}",
                        "speaker_condition": restricted, "responses": responses})
    return own, skipped


def voice_names(race_name: str, female: bool) -> dict[str, str]:
    """The names one stock voice goes by, from the voice race's name ("Dark Elf") and sex:
    voice (event names: dark_elf_f), voice_folder (the legacy voice files: Dark Elf/F) and
    event_folder (the event packages: dark_elf/f)."""
    sex = "f" if female else "m"
    word = race_name.strip().lower().replace(" ", "_")
    return {"voice": f"{word}_{sex}", "voice_folder": f"{race_name.strip()}/{sex.upper()}",
            "event_folder": f"{word}/{sex}"}


def race_asset_name(voice_folder: str) -> tuple[str, str]:
    """(race asset name, sex) as the dialogue and face assets name them: ("DarkElf", "F")."""
    race, sex = voice_folder.split("/")
    return race.replace(" ", ""), sex.upper()


def race_table(records: Any) -> dict[int, dict[str, Any]]:
    """Races by form id: editor id, name (FULL) and voice races (VNAM: male, female; 0 = its own)."""
    out = {}
    for r in records:
        if r.signature != b"RACE":
            continue
        full, vnam = r.get_all(b"FULL"), r.get_all(b"VNAM")
        out[r.form_id] = {"editor_id": r.editor_id(),
                          "name": full[0].split(b"\0")[0].decode("latin-1") if full else "",
                          "voices": struct.unpack_from("<II", vnam[0]) if vnam and len(vnam[0]) >= 8 else (0, 0)}
    return out


# What each dialogue type holds, for the page (from Oblivion.esm's topics of each type)
DIAL_TYPE_HELP = {
    "Topic": "GREETING and the topics the player picks in the menu (quests, places, people)",
    "Conversation": "HELLO, GOODBYE, rumors (INFOGENERAL) and NPC-to-NPC chatter",
    "Combat": "battle cries, hits, fleeing, yielding (Attack, Hit, Flee ...)",
    "Persuasion": "the persuasion wheel (admire, boast, joke, coerce) and bribes",
    "Detection": "noticing you sneak (Noticed, Seen, Unseen, Lost)",
    "Service": "barter, repair, training, recharging",
    "Misc": "idle remarks, corpses, refusals, time to go",
}


def topic_types(esm: Path) -> dict[str, str]:
    """Oblivion.esm's dialogue topics: editor id in upper case -> dialogue type. Reads only the DIAL
    records, skipping their lines: quick."""
    data = esm.read_bytes()
    out: dict[str, str] = {}
    offset = 20 + struct.unpack_from("<I", data, 4)[0]  # past the TES4 record
    while offset + 20 <= len(data):
        size = struct.unpack_from("<I", data, offset + 4)[0]
        if data[offset:offset + 4] == b"GRUP" and data[offset + 8:offset + 12] == b"DIAL":
            o, end = offset + 20, offset + size
            while o + 20 <= end:
                sig, n = data[o:o + 4], struct.unpack_from("<I", data, o + 4)[0]
                if sig == b"GRUP":  # a topic's lines
                    o += n
                    continue
                if sig == b"DIAL":
                    body = data[o + 20:o + 20 + n]
                    if struct.unpack_from("<I", data, o + 8)[0] & 0x40000:  # compressed
                        body = zlib.decompress(body[4:])
                    fields, p = {}, 0
                    while p + 6 <= len(body):
                        length = struct.unpack_from("<H", body, p + 4)[0]
                        fields.setdefault(body[p:p + 4], body[p + 6:p + 6 + length])
                        p += 6 + length
                    if b"EDID" in fields:
                        kind = (fields.get(b"DATA") or b"\0")[0]
                        out[fields[b"EDID"].split(b"\0")[0].decode("latin-1").upper()] = (
                            DIAL_TYPES[kind] if kind < len(DIAL_TYPES) else str(kind))
                o += 20 + n
            return out
        offset += size
    return out


def topics_report(topics: list[str], dial_types: list[str], types: dict[str, str]) -> dict[str, list[str]]:
    """The topics setting against the ticked dial_types: extra (copied because they are named),
    covered ("HELLO:Conversation": their type is ticked anyway, so naming them changes nothing)
    and unknown (no such topic in Oblivion.esm). The page shows the same."""
    ticked = set(dial_types or [])
    out: dict[str, list[str]] = {"extra": [], "covered": [], "unknown": []}
    for topic in topics or []:
        kind = types.get(topic.upper())
        if kind is None:
            out["unknown"].append(topic)
        elif kind in ticked:
            out["covered"].append(f"{topic}:{kind}")
        else:
            out["extra"].append(topic)
    return out


def stock_races(esm: Path) -> dict[int, dict[str, Any]]:
    """Oblivion.esm's races (race_table), reading only its RACE group: quick, unlike a full parse."""
    data = esm.read_bytes()
    offset = 20 + struct.unpack_from("<I", data, 4)[0]  # past the TES4 record
    while offset + 20 <= len(data):
        size = struct.unpack_from("<I", data, offset + 4)[0]
        if data[offset:offset + 4] == b"GRUP" and data[offset + 8:offset + 12] == b"RACE":
            return race_table(cd._records(cd._parse_nodes(data, offset, offset + size)))
        offset += size
    return {}


def npc_voice(npc_plugin: Path, npc: dict[str, Any], races: dict[int, dict[str, Any]]) -> tuple[dict[str, str], str]:
    """The stock voice the NPC speaks with, read from the plugins: (voice_names, where from).
    A stock race: its own name. (Not its VNAM voice race: that was the original game's voice
    sharing, e.g. Breton women used Imperial voices; the Remaster recorded every race and keys its
    dialogue assets by the speaker's own race.) A custom race in npc_plugin: the stock race its
    VNAM names for the NPC's sex, as the game borrows that race's voice for it."""
    data = npc_plugin.read_bytes()
    masters = [] if npc_plugin.name.lower() == "oblivion.esm" else plugin_header(data)["masters"]

    def stock(form: int) -> dict[str, Any] | None:  # a form id as npc_plugin numbers it -> a stock race
        index = form >> 24
        owner = masters[index] if index < len(masters) else npc_plugin.name
        return races.get(form & 0xFFFFFF) if owner.lower() == "oblivion.esm" else None

    race = stock(npc["race"])
    if race:
        if not race["name"]:
            raise CopyError(f"race {race['editor_id']} has no name: give voice, voice_folder and event_folder")
        return voice_names(race["name"], npc["female"]), f"the NPC's race, {race['name']}"
    custom = race_table(cd._records(cd.parse_plugin(data))).get(npc["race"])
    if custom is None:
        raise CopyError(f"the NPC's race {npc['race']:08X} is neither a stock race nor in {npc_plugin.name}: give "
                        f"voice, voice_folder and event_folder (the stock voice it should sound like)")
    target = stock(custom["voices"][1 if npc["female"] else 0] or npc["race"])
    if not target or not target["name"]:
        raise CopyError(f"the NPC's custom race {custom['editor_id']} names no stock voice race (VNAM) for "
                        f"{'women' if npc['female'] else 'men'}: give voice, voice_folder and event_folder (the "
                        f"stock voice it should sound like)")
    return (voice_names(target["name"], npc["female"]),
            f"the custom race {custom['editor_id']}'s voice race, {target['name']}")


def fill_voice_names(args: argparse.Namespace, npc: dict[str, Any], records: list[Any]) -> None:
    """--voice, --voice-folder and --event-folder default to the NPC's voice, read from the plugins
    (npc_voice). Given by hand (all three), they win."""
    if args.voice and args.voice_folder and args.event_folder:
        names, source = None, "as given"
    else:
        names, source = npc_voice(args.npc_plugin, npc, race_table(records))
        source = "from " + source
        for key, value in names.items():
            if not getattr(args, key):
                setattr(args, key, value)
    race, _ = args.voice_folder.split("/")
    if race.replace(" ", "").lower() in ("darkelf", "highelf", "woodelf") and " " not in race:
        raise CopyError(f"--voice-folder {args.voice_folder}: the voice files' folder has a space "
                        f"('{race[:-3]} Elf/...'), as the race's name")
    print(f"PLAN_VOICE voice={args.voice} voice_folder={args.voice_folder} event_folder={args.event_folder} "
          f"({source})", flush=True)


def plan(args: argparse.Namespace) -> int:
    found = find_npc(args.npc_plugin, args.npc)
    if args.copies_plugin == "npc":
        npc_form = int(found["form_id"], 16)  # the NPC plugin's own numbering; masters are its own (below)
    else:
        if not args.masters:
            args.masters = derived_masters(args.npc_plugin, found)
            print(f"PLAN_MASTERS masters={args.masters} (worked out from npc_plugin)", flush=True)
        npc_form = npc_form_id(args, found)
    print(f"PLAN_NPC editor_id={found['editor_id']} name={found['name']!r} defined_in={found['defined_in']} "
          f"form_id={npc_form:08X}", flush=True)
    npc = npc_profile(args.npc_plugin, npc_form & 0xFFFFFF)
    busy("read", "reading Oblivion.esm and the game pak's voice list")
    nodes = cd.parse_plugin(args.esm.read_bytes())
    records = cd._records(nodes)
    fill_voice_names(args, npc, records)
    quests = {r.form_id: r for r in records if r.signature == b"QUST"}
    banks = svr.pak_banks(game_pak_list(args), args.voice)
    topics = {t.upper() for t in args.topics or []}  # editor ids match in any case, as in the game
    if topics:
        report = topics_report(args.topics, args.dial_types, topic_types(args.esm))
        print(f"PLAN_TOPICS extra={report['extra']} already_in_dial_types={report['covered']} "
              f"unknown={report['unknown']}", flush=True)
    source_quests = set(args.quests or [])
    dial_types = {DIAL_TYPES.index(t) for t in (args.dial_types or [])}

    copies = []
    skipped: dict[str, int] = {}
    old_format = 0
    groups = [] if args.no_copies else list(dial_info_groups(nodes))
    progress = Progress("topics", len(groups), "stock topics checked for lines the NPC can say") if groups else None
    for dial, info_group in groups:
        progress.step()
        # a topic is copied when it is named in --topics or of a type in --dial-types
        named = dial.editor_id().upper() in topics
        typed = (dial.get_all(b"DATA") or [b"\0"])[0][0] in dial_types
        if (topics or dial_types) and not (named or typed):
            continue
        for info in info_group.children:
            if not isinstance(info, cd.Record) or info.signature != b"INFO":
                continue
            quest_id = struct.unpack("<I", info.get_all(b"QSTI")[0])[0]
            quest = quests.get(quest_id)
            if quest is None or (source_quests and quest.editor_id() not in source_quests):
                continue
            reason = ruled_out(info_conditions(info), npc) or ruled_out(quest_conditions(quest), npc)
            responses = []
            for number, emotion, level, text in svr.info_emotions_from_record(info):
                responses.append({"n": number, "text": text, "emotion": svr.EMOTIONS[emotion]
                                  if emotion < len(svr.EMOTIONS) else str(emotion), "emotion_value": level,
                                  "stock_bank": banks.get((info.form_id, number))})
            if not reason and (not responses or any(r["stock_bank"] is None for r in responses)):
                reason = "no_stock_voice"
            if reason:
                skipped[reason] = skipped.get(reason, 0) + 1
                continue
            if info.get_all(b"CTDT") or info.get_all(b"SCHD"):
                old_format += 1
            copies.append({"source_info": f"{info.form_id:08X}", "topic": dial.editor_id(),
                           "topic_form": f"{dial.form_id:08X}", "source_quest": quest.editor_id(),
                           "source_quest_form": f"{quest.form_id:08X}",
                           "priority": quest.get_all(b"DATA")[0][1], "quest_flags": quest.get_all(b"DATA")[0][0],
                           "responses": responses})

    # Where the copies go: a new add-on plugin, or (npc) a copy of the NPC mod's own plugin with them added.
    taken: set[int] = set()
    start = args.start_id
    if args.copies_plugin == "npc":
        npc_data = args.npc_plugin.read_bytes()
        header = plugin_header(npc_data)
        if not header["masters"] or header["masters"][0].lower() != "oblivion.esm":
            raise CopyError(f"copies_plugin npc: {args.npc_plugin.name} is not a mod plugin with Oblivion.esm as "
                            f"its first master (for a stock NPC use copies_plugin new)")
        merged = merged_copy_quests(npc_data, args.prefix)
        if merged:
            raise CopyError(f"{args.npc_plugin} already holds copy quests ({merged[0]}): it is a copy this tool "
                            f"made. Set npc_plugin to the NPC mod's original plugin")
        args.output_plugin = args.npc_plugin.name
        args.masters = header["masters"]
        npc_form = npc["form_id"]  # as the NPC's own plugin sees it
        taken = plugin_own_ids(npc_data)
        start = max(start, header["next_id"])
        print(f"PLAN_TARGET copies_plugin=npc plugin={args.output_plugin} masters={args.masters} "
              f"its_records={len(taken)} first_free_from={start:06X} npc={npc_form:08X}")

    # Form ids already handed out (an earlier plan at --out) are kept: saves refer to them.
    own_index = len(args.masters) << 24
    previous = json.loads(args.plan.read_text(encoding="utf-8")) if args.plan.is_file() and not args.fresh_ids else None
    reuse = previous or {}
    if previous and previous.get("output_plugin") != args.output_plugin:
        print(f"PLAN_WARNING the copies move from {previous.get('output_plugin')} to {args.output_plugin}: "
              f"they get new form ids")
        reuse = {}
    old_quests = {q["priority"]: q for q in reuse.get("quests", [])}
    old_copies = {c["source_info"]: c for c in reuse.get("copies", [])}
    for name, old in (("quest", old_quests), ("copy", old_copies)):
        for key in [k for k, v in old.items() if int(v["form_id"], 16) & 0xFFFFFF in taken]:
            print(f"PLAN_WARNING {name} {old[key]['form_id']} is now used by {args.output_plugin}: it gets a new id")
            del old[key]
    used = ({int(q["form_id"], 16) & 0xFFFFFF for q in old_quests.values()}
            | {int(c["form_id"], 16) & 0xFFFFFF for c in old_copies.values()})
    next_id = max([start - 1, *used]) + 1

    def take_id() -> int:
        nonlocal next_id
        while next_id in taken:
            next_id += 1
        next_id += 1
        return next_id - 1

    # one copy quest per source priority (+1), so the NPC's own quests keep their standing
    copy_quests: dict[int, dict[str, Any]] = {}
    for copy in copies:
        priority = copy["priority"] + 1
        if priority > 255:
            raise CopyError(f"source quest {copy['source_quest']} is already at priority 255")
        if priority not in copy_quests and priority in old_quests:
            copy_quests[priority] = dict(old_quests[priority])
        if priority not in copy_quests:
            copy_quests[priority] = {"form_id": f"{own_index | take_id():08X}",
                                     "editor_id": f"{args.prefix}Copies{priority:03d}",
                                     "priority": priority, "flags": copy["quest_flags"]}
        copy["quest"] = copy_quests[priority]["editor_id"]
        copy["quest_form"] = copy_quests[priority]["form_id"]
    for priority in sorted(copy_quests):
        if priority in args.warn_priorities:
            print(f"PLAN_WARNING copy quest priority {priority} ties a protected quest; check line order")
    race_folder, sex_folder = args.voice_folder.split("/")
    kept = 0
    for copy in copies:
        if copy["source_info"] in old_copies:
            local = int(old_copies[copy["source_info"]]["form_id"], 16) & 0xFFFFFF
            kept += 1
        else:
            local = take_id()
        copy["form_id"] = f"{own_index | local:08X}"
        copy["local"] = f"{local:06X}"
        token = f"{copy['topic'].lower()}_{local:08x}"
        copy["dialog_asset"] = f"{args.prefix.lower()}_{token}"
        event_base = f"Play_{args.voice}_{copy['quest'].lower()}_{token}"
        for response in copy["responses"]:
            response["event"] = f"{event_base}_{response['n']}"
            response["event_base"] = event_base
            response["key"] = f"{local:06X}_{response['n']}"
            response["mp3"] = f"{race_folder}/{sex_folder}/{copy['quest']}_{copy['topic']}_{local:08X}_{response['n']}.mp3"
    own: list[dict[str, Any]] = []
    own_skipped: dict[str, int] = {}
    if args.own_lines:
        candidates = stock_voice_lines(nodes, banks)
        own, own_skipped = plan_own_lines(args, npc_form, npc, quests, banks, candidates, previous)
    out = {
        "format": "custom-dialogue-npc-voice", "version": 2,
        "output_plugin": args.output_plugin, "copies_plugin": args.copies_plugin, "masters": args.masters,
        "npc": f"{npc_form:08X}",
        "npc_editor_id": npc["editor_id"], "npc_plugin": args.npc_plugin.name, "voice": args.voice,
        "voice_folder": args.voice_folder, "event_folder": args.event_folder, "container": args.container,
        "prefix": args.prefix, "quests": [copy_quests[p] for p in sorted(copy_quests)], "copies": copies,
        "own": own,
    }
    args.plan.parent.mkdir(parents=True, exist_ok=True)
    args.plan.write_text(json.dumps(out, indent=1), encoding="utf-8")
    write_line_list(out, args.plan.with_name(args.plan.stem + "-lines.csv"),
                    {k: e["spoken"] for k, e in spoken_entries(out, load_spoken(args.plan)).items()})
    responses = sum(len(c["responses"]) for c in copies)
    by_topic: dict[str, int] = {}
    for copy in copies:
        by_topic[copy["topic"]] = by_topic.get(copy["topic"], 0) + 1
    dropped = sorted(set(old_copies) - {c["source_info"] for c in copies})
    if dropped:
        print(f"PLAN_WARNING {len(dropped)} copies of the earlier plan are gone (first {dropped[0]}); "
              f"their form ids are retired, not reused")
    copies.sort(key=lambda c: int(c["form_id"], 16))
    unrestricted = [e["form_id"] for e in own if not e["speaker_condition"]]
    if unrestricted:
        print(f"PLAN_WARNING {len(unrestricted)} own lines have no GetIsID condition for the NPC (first "
              f"{unrestricted[0]}): anyone of this race and sex who says them gets the new voice")
    own_responses = sum(len(e["responses"]) for e in own)
    print(f"PLAN_DONE copies={len(copies)} responses={responses} quests={len(copy_quests)} "
          f"kept_ids={kept} new_ids={len(copies) - kept} old_format_converted={old_format} "
          f"own_lines={len(own)} own_responses={own_responses} own_skipped={own_skipped} "
          f"by_topic={by_topic} skipped={skipped} out={args.plan}")
    return 0


def plan_lines(the_plan: dict[str, Any]):
    """(entry, response) for every line to voice: the copies, then the NPC's own lines."""
    for entry in the_plan["copies"]:
        for response in entry["responses"]:
            yield entry, response
    for entry in the_plan.get("own", []):
        for response in entry["responses"]:
            yield entry, response


def stock_line_of(entry: dict[str, Any], response: dict[str, Any]) -> tuple[int, int]:
    """The stock (INFO, response) behind a line: the copied line, or an own line's template."""
    return int(entry.get("template_info", entry.get("source_info")), 16), response["n"]


def write_line_list(the_plan: dict[str, Any], path: Path, spoken: dict[str, str] | None = None) -> None:
    """The creator's script: one row per audio file to supply, named <file_key>.<ext>. spoken: the
    words to say where they aren't the text (default: the text cleaned of its directions)."""
    import csv

    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["file_key", "kind", "topic", "text", "emotion", "emotion_value", "stock_line", "stock_quest",
                         "spoken"])
        for entry, response in plan_lines(the_plan):
            info, n = stock_line_of(entry, response)
            kind = entry.get("kind", "copy")
            said = spoken[response["key"]] if spoken and response["key"] in spoken else \
                clean_spoken(response["text"])[0]
            writer.writerow([response["key"], kind, entry["topic"], response["text"], response.get("emotion", ""),
                             response.get("emotion_value", ""), f"{info:08X}_{n}",
                             entry["source_quest"] if kind == "copy" else entry["quest"], said])


# ======================================================================== esp

def subrecord(signature: bytes, payload: bytes) -> bytes:
    if len(payload) > 0xFFFF:
        return b"XXXX" + struct.pack("<HI", 4, len(payload)) + signature + struct.pack("<H", 0) + payload
    return signature + struct.pack("<H", len(payload)) + payload


def record(signature: bytes, form_id: int, subrecords: list[tuple[bytes, bytes]], flags: int = 0) -> bytes:
    body = b"".join(subrecord(k, v) for k, v in subrecords)
    return signature + struct.pack("<IIII", len(body), flags, form_id, 0) + body


def group(label: bytes, group_type: int, children: bytes) -> bytes:
    return b"GRUP" + struct.pack("<I", 20 + len(children)) + label + struct.pack("<iI", group_type, 0) + children


COPIES_PLUGIN = ["new", "npc"]
# the top groups of an Oblivion plugin, in the order the Construction Set writes them
TOP_GROUPS = [b"GMST", b"GLOB", b"CLAS", b"FACT", b"HAIR", b"EYES", b"RACE", b"SOUN", b"SKIL", b"MGEF", b"SCPT",
              b"LTEX", b"ENCH", b"SPEL", b"BSGN", b"ACTI", b"APPA", b"ARMO", b"BOOK", b"CLOT", b"CONT", b"DOOR",
              b"INGR", b"LIGH", b"MISC", b"STAT", b"GRAS", b"TREE", b"FLOR", b"FURN", b"WEAP", b"AMMO", b"NPC_",
              b"CREA", b"LVLC", b"SLGM", b"KEYM", b"ALCH", b"SBSP", b"SGST", b"LVLI", b"WTHR", b"CLMT", b"REGN",
              b"CELL", b"WRLD", b"DIAL", b"QUST", b"IDLE", b"PACK", b"CSTY", b"LSCR", b"LVSP", b"ANIO", b"WATR",
              b"EFSH"]


def plugin_header(data: bytes) -> dict[str, Any]:
    """A plugin's TES4 header: masters, record count, next object id, and its own records' index."""
    if data[:4] != b"TES4":
        raise CopyError("not a plugin (no TES4 header)")
    head = cd._parse_nodes(data, 0, 20 + struct.unpack_from("<I", data, 4)[0])[0]
    masters = [cd._decode(v) for v in head.get_all(b"MAST")]
    hedr = head.get_all(b"HEDR")
    version, count, next_id = struct.unpack_from("<fII", hedr[0]) if hedr else (1.0, 0, 0x800)
    return {"record": head, "masters": masters, "version": version, "count": count,
            "next_id": next_id & 0xFFFFFF, "own_index": len(masters)}


def plugin_own_ids(data: bytes) -> set[int]:
    """Local ids (low 24 bits) of the records a plugin adds itself (not its changes to its masters' records)."""
    own = plugin_header(data)["own_index"]
    return {r.form_id & 0xFFFFFF for r in cd._records(cd.parse_plugin(data))
            if r.signature != b"TES4" and r.form_id >> 24 == own}


def merged_copy_quests(data: bytes, prefix: str) -> list[str]:
    """Copy quests of ours already in a plugin: then it is a copy this tool made, not the NPC mod's original."""
    tag = f"{prefix}Copies".lower()
    return [r.editor_id() for r in cd._records(cd.parse_plugin(data))
            if r.signature == b"QUST" and r.editor_id().lower().startswith(tag)]


def _node_spans(data: bytes, start: int, end: int) -> list[tuple[int, int, bytes, Any, int]]:
    """(offset, length, signature, form id or group label, group type or -1) of each node in data[start:end]."""
    spans = []
    offset = start
    while offset < end:
        signature = data[offset:offset + 4]
        size = struct.unpack_from("<I", data, offset + 4)[0]
        if signature == b"GRUP":
            spans.append((offset, size, signature, data[offset + 8:offset + 12],
                          struct.unpack_from("<i", data, offset + 12)[0]))
            offset += size
        else:
            spans.append((offset, 20 + size, signature, struct.unpack_from("<I", data, offset + 12)[0], -1))
            offset += 20 + size
    if offset != end:
        raise CopyError("plugin structure: a node runs past its group")
    return spans


def _regroup(data: bytes, offset: int, children: bytes) -> bytes:
    """A group of the plugin with new children: its own header kept, the size set."""
    head = bytearray(data[offset:offset + 20])
    struct.pack_into("<I", head, 4, 20 + len(children))
    return bytes(head) + children


def _merge_dial_children(data: bytes, start: int, end: int, topics: dict[int, Any]) -> tuple[bytes, int, int]:
    """The DIAL top group's children with our topics in: a topic the plugin already has gets our quests in
    its QSTI list and our INFOs after its own; the others are added at the end. -> (children, nodes added,
    topics merged)."""
    spans = _node_spans(data, start, end)
    out: list[bytes] = []
    added = 0
    done: set[int] = set()
    i = 0
    while i < len(spans):
        offset, length, signature, ident, _ = spans[i]
        if signature == b"DIAL" and ident in topics:
            make_dial, infos, count = topics[ident]
            out.append(make_dial(cd._parse_nodes(data, offset, offset + length)[0]))
            following = spans[i + 1] if i + 1 < len(spans) else None
            if following and following[2] == b"GRUP" and following[4] == 7 and \
                    following[3] == struct.pack("<I", ident):
                out.append(_regroup(data, following[0], data[following[0] + 20:following[0] + following[1]] + infos))
                i += 2
            else:
                out.append(group(struct.pack("<I", ident), 7, infos))
                added += 1
                i += 1
            added += count
            done.add(ident)
            continue
        out.append(data[offset:offset + length])
        i += 1
    for ident, (make_dial, infos, count) in topics.items():
        if ident not in done:
            out.append(make_dial(None) + group(struct.pack("<I", ident), 7, infos))
            added += count + 2
    return b"".join(out), added, len(done)


def merge_copies(data: bytes, quest_records: bytes, quest_count: int, topics: dict[int, Any],
                 next_object: int) -> tuple[bytes, dict[str, int]]:
    """A plugin's bytes with our copy quests and topics added. Every other record and group is kept byte for
    byte; the header's record count and next object id are brought up to date."""
    spans = _node_spans(data, 0, len(data))
    if not spans or spans[0][2] != b"TES4":
        raise CopyError("not a plugin (no TES4 header)")
    added = quest_count
    merged = 0
    parts: list[tuple[bytes, bytes]] = []
    have = set()
    for offset, length, signature, ident, _ in spans[1:]:
        if signature == b"GRUP" and ident == b"QUST":
            parts.append((ident, _regroup(data, offset, data[offset + 20:offset + length] + quest_records)))
        elif signature == b"GRUP" and ident == b"DIAL":
            children, count, merged = _merge_dial_children(data, offset + 20, offset + length, topics)
            parts.append((ident, _regroup(data, offset, children)))
            added += count
        else:
            parts.append((ident if signature == b"GRUP" else b"", data[offset:offset + length]))
        if signature == b"GRUP":
            have.add(ident)

    def insert(label: bytes, body: bytes) -> None:
        rank = TOP_GROUPS.index(label)
        for index, (other, _) in enumerate(parts):
            if other in TOP_GROUPS and TOP_GROUPS.index(other) > rank:
                parts.insert(index, (label, body))
                return
        parts.append((label, body))

    if b"DIAL" not in have:
        children, count, _ = _merge_dial_children(b"", 0, 0, topics)
        insert(b"DIAL", group(b"DIAL", 0, children))
        added += count + 1
    if b"QUST" not in have:
        insert(b"QUST", group(b"QUST", 0, quest_records))
        added += 1
    header = plugin_header(data)
    subs = [(k, struct.pack("<fII", header["version"], header["count"] + added, max(header["next_id"], next_object))
             if k == b"HEDR" else v) for k, v in header["record"].subrecords]
    body = b"".join(subrecord(k, v) for k, v in subs)
    head = bytearray(data[:20])
    struct.pack_into("<I", head, 4, len(body))
    out = bytes(head) + body + b"".join(part for _, part in parts)
    return out, {"added": added, "merged_topics": merged, "new_topics": len(topics) - merged}


def check_merge(before: bytes, after: bytes, changed_dials: set[int]) -> int:
    """Every record of the original plugin is in the merged one unchanged; the DIALs we joined differ only by
    QSTI entries added. -> the number of original records checked."""
    old = [r for r in cd._records(cd.parse_plugin(before)) if r.signature != b"TES4"]
    new = {(r.signature, r.form_id): r for r in cd._records(cd.parse_plugin(after))}
    for r in old:
        n = new.get((r.signature, r.form_id))
        if n is None:
            raise CopyError(f"merge self-check: {r.signature.decode()} {r.form_id:08X} went missing")
        if r.signature == b"DIAL" and r.form_id in changed_dials:
            same = [s for s in n.subrecords if s[0] != b"QSTI"] == [s for s in r.subrecords if s[0] != b"QSTI"]
            if not same or not set(r.get_all(b"QSTI")) <= set(n.get_all(b"QSTI")):
                raise CopyError(f"merge self-check: DIAL {r.form_id:08X} changed beyond its quest list")
        elif n.subrecords != r.subrecords or n.flags != r.flags:
            raise CopyError(f"merge self-check: {r.signature.decode()} {r.form_id:08X} changed")
    return len(old)


def ctda(function: int, param1: int, value: float = 1.0) -> bytes:
    return struct.pack("<B3sfIII4s", 0, b"\0\0\0", value, function, param1, 0, b"\0\0\0\0")


def refuse_npc_mod_dir(args: argparse.Namespace) -> None:
    """mod_dir is the voice mod's own, new folder: never the NPC mod's (or a folder holding it), whose plugin,
    SyncMap and voice files the build would overwrite."""
    mod_dir, npc_plugin = getattr(args, "mod_dir", None), getattr(args, "npc_plugin", None)
    if not mod_dir or not npc_plugin:
        return
    try:
        npc_plugin.resolve().relative_to(mod_dir.resolve())
    except ValueError:
        return
    raise CopyError(f"mod_dir {mod_dir} holds the NPC's plugin {npc_plugin}: that is the NPC mod's folder. mod_dir "
                    f"is your voice mod's own folder (a new one, e.g. MO2's mods\\<NPC> Voice); the NPC mod is only "
                    f"read")


def build_esp(args: argparse.Namespace) -> int:
    refuse_npc_mod_dir(args)
    the_plan = json.loads(args.plan.read_text(encoding="utf-8"))
    if not the_plan["copies"]:
        print("ESP_SKIPPED the plan has no copies (own lines need no add-on plugin)")
        return 0
    if args.esp is None:
        if not args.mod_dir:
            raise CopyError("esp needs --esp or --mod-dir")
        args.esp = args.mod_dir / "Data" / the_plan["output_plugin"]
    nodes = cd.parse_plugin(args.esm.read_bytes())
    records = {r.form_id: r for r in cd._records(nodes) if r.signature in (b"INFO", b"DIAL", b"QUST")}
    npc_form = int(the_plan["npc"], 16)

    quest_bytes = b""
    for quest in the_plan["quests"]:
        quest_bytes += record(b"QUST", int(quest["form_id"], 16), [
            (b"EDID", quest["editor_id"].encode() + b"\0"),
            (b"DATA", bytes([quest["flags"], quest["priority"]])),
        ])

    by_topic: dict[str, list[dict[str, Any]]] = {}
    for copy in the_plan["copies"]:
        by_topic.setdefault(copy["topic_form"], []).append(copy)
    random_end: set[str] = set()
    runs = {"closed": 0, "broadest_last": 0, "condition_groups": 0, "already_closed": 0}
    for topic_form in by_topic:
        by_topic[topic_form] = close_random_runs(by_topic[topic_form], records, random_end, runs)
    print(f"ESP_RANDOM_END closed={runs['closed']} by_broadest_line={runs['broadest_last']} "
          f"by_condition_group={runs['condition_groups']} already_closed={runs['already_closed']}")
    topics: dict[int, tuple[list[int], bytes, int]] = {}
    for topic_form, copies in by_topic.items():
        infos = b"".join(copy_info_record(copy, records, npc_form, copy["form_id"] in random_end) for copy in copies)
        topics[int(topic_form, 16)] = (sorted({int(c["quest_form"], 16) for c in copies}), infos, len(copies))
    if the_plan.get("copies_plugin") == "npc":
        return write_merged_esp(args, the_plan, records, quest_bytes, topics)

    dial_bytes = b""
    count = len(the_plan["quests"])
    for form, (our_quests, infos, infos_count) in topics.items():
        dial_bytes += dial_override(records[form], our_quests) + group(struct.pack("<I", form), 7, infos)
        count += infos_count + 2
    count += 2  # top groups
    body = group(b"QUST", 0, quest_bytes) + group(b"DIAL", 0, dial_bytes)
    all_ids = [int(q["form_id"], 16) for q in the_plan["quests"]] + [int(c["form_id"], 16) for c in the_plan["copies"]]
    header_subs = [(b"HEDR", struct.pack("<fII", 1.0, count, (max(all_ids) & 0xFFFFFF) + 1)),
                   (b"CNAM", b"Custom Dialogue\0"),
                   (b"SNAM", f"{the_plan['npc_editor_id']}-only voiced copies of stock dialogue.".encode() + b"\0")]
    for master in the_plan["masters"]:
        header_subs += [(b"MAST", master.encode() + b"\0"), (b"DATA", b"\0" * 8)]
    data = record(b"TES4", 0, header_subs) + body
    cd.parse_plugin(data)  # must re-parse cleanly
    args.esp.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.esp.with_suffix(".tmp")
    temporary.write_bytes(data)
    temporary.replace(args.esp)
    print(f"ESP_DONE plugin={args.esp.name} copies_plugin=new quests={len(the_plan['quests'])} "
          f"topics={len(by_topic)} infos={len(the_plan['copies'])} records={count} bytes={len(data)}")
    return 0


INFO_RANDOM = 0x02
INFO_RANDOM_END = 0x20


def info_flags(info: Any) -> int:
    data = info.get_all(b"DATA")
    return data[0][2] if data and len(data[0]) > 2 else 0


def close_random_runs(copies: list[dict[str, Any]], records: dict[int, Any], random_end: set[str],
                      runs: dict[str, int]) -> list[dict[str, Any]]:
    """One topic's copies, ordered and marked so that every run of Random copies in a copy quest ends with a
    Random End line. The game pools consecutive Random lines that pass and picks one, until a Random End: left
    open, the NPC's pool runs on into the source quest's stock lines and some come out in the stock voice.
    A run is closed by a line whose conditions are a subset of every other's in the run, when there is one
    (it passes whenever any of them does). Else (disposition bands, for one) the run is split into groups of
    lines with the same conditions, which pass or fail together, the most specific group first, and each
    group's last line closes it: the pool is then the first group that passes. The form ids that get the
    flag are added to `random_end`."""
    by_quest: dict[str, list[dict[str, Any]]] = {}
    for copy in copies:
        by_quest.setdefault(copy["quest_form"], []).append(copy)
    ordered: list[dict[str, Any]] = []

    def close(run: list[dict[str, Any]]) -> None:
        if not run:
            return
        conditions = [frozenset(info_conditions(records[int(c["source_info"], 16)])) for c in run]
        broadest = next((i for i, a in enumerate(conditions) if all(a <= b for b in conditions)), None)
        if broadest is not None:
            run.append(run.pop(broadest))
            random_end.add(run[-1]["form_id"])
            runs["broadest_last"] += 1
            runs["closed"] += 1
            ordered.extend(run)
            return
        groups: dict[frozenset, list[dict[str, Any]]] = {}
        for copy, conds in zip(run, conditions):
            groups.setdefault(conds, []).append(copy)
        for conds in sorted(groups, key=len, reverse=True):  # stable: equal sizes keep their order
            random_end.add(groups[conds][-1]["form_id"])
            runs["closed"] += 1
            runs["condition_groups"] += 1
            ordered.extend(groups[conds])

    for quest_copies in by_quest.values():
        run: list[dict[str, Any]] = []
        for copy in quest_copies:
            flags = info_flags(records[int(copy["source_info"], 16)])
            if flags & INFO_RANDOM and flags & INFO_RANDOM_END:  # closed where the stock group is closed
                ordered.extend(run + [copy])
                runs["already_closed"] += 1
                run = []
            elif flags & INFO_RANDOM:
                run.append(copy)
            else:
                close(run)
                run = []
                ordered.append(copy)
        close(run)
    return ordered


def copy_info_record(copy: dict[str, Any], records: dict[int, Any], npc_form: int, random_end: bool = False) -> bytes:
    """The INFO of one copy: the stock INFO's subrecords in our quest, with the NPC, source quest and source
    quest conditions added before the stock conditions; `random_end` sets its Random End flag."""
    info = records[int(copy["source_info"], 16)]
    quest = records[int(copy["source_quest_form"], 16)]
    added_conditions = [
        (b"CTDA", ctda(FN_GET_IS_ID, npc_form)),
        (b"CTDA", ctda(FN_GET_QUEST_RUNNING, int(copy["source_quest_form"], 16))),
    ] + [(b"CTDA", v) for v in quest_conditions(quest)]
    new_subs = []
    inserted = False
    for key, value in modern_subrecords(info):
        if key == b"QSTI":
            value = struct.pack("<I", int(copy["quest_form"], 16))
        if key == b"PNAM":
            continue
        if key == b"DATA" and random_end and len(value) > 2:
            value = value[:2] + bytes([value[2] | INFO_RANDOM_END]) + value[3:]
        if not inserted and key in (b"CTDA", b"TCLT", b"TCLF", b"SCHR", b"SCDA", b"SCTX", b"SCRO", b"SCRV"):
            new_subs += added_conditions
            inserted = True
        new_subs.append((key, value))
    if not inserted:
        new_subs += added_conditions
    return record(b"INFO", int(copy["form_id"], 16), new_subs, info.flags & ~0x40000)


def dial_override(base: Any, our_quests: list[int]) -> bytes:
    """A topic's DIAL with our copy quests added to its QSTI list (its quests, then ours, after EDID)."""
    stock_qsti = [v for k, v in base.subrecords if k == b"QSTI"]
    have = {struct.unpack("<I", v)[0] for v in stock_qsti}
    others = [(k, v) for k, v in base.subrecords if k not in (b"QSTI", b"EDID")]
    subs = [(b"EDID", base.get_all(b"EDID")[0])]
    subs += [(b"QSTI", v) for v in stock_qsti]
    subs += [(b"QSTI", struct.pack("<I", q)) for q in our_quests if q not in have]
    subs += others
    return record(b"DIAL", base.form_id, subs, base.flags & ~0x40000)


def write_merged_esp(args: argparse.Namespace, the_plan: dict[str, Any], records: dict[int, Any],
                     quest_bytes: bytes, topics: dict[int, tuple[list[int], bytes, int]]) -> int:
    """copies_plugin npc: the NPC mod's plugin, every record kept, with the copy quests and INFOs added, written
    to our mod folder under the same name (it wins over the NPC mod's copy in the load order)."""
    if args.npc_plugin is None:
        raise CopyError("copies_plugin npc: esp needs npc_plugin (the NPC mod's original plugin)")
    if args.esp.name.lower() != args.npc_plugin.name.lower():
        raise CopyError(f"copies_plugin npc: the plugin must keep the NPC plugin's name {args.npc_plugin.name}, "
                        f"not {args.esp.name}")
    if args.esp.exists() and args.esp.resolve() == args.npc_plugin.resolve():
        raise CopyError(f"refusing to write over the NPC mod's own file {args.npc_plugin}: mod_dir must be your "
                        f"mod's folder, not the NPC mod's")
    data = args.npc_plugin.read_bytes()
    header = plugin_header(data)
    if header["masters"] != the_plan["masters"]:
        raise CopyError(f"{args.npc_plugin.name}'s masters are now {header['masters']}, the plan has "
                        f"{the_plan['masters']}: the NPC mod changed; run plan again")
    merged = merged_copy_quests(data, the_plan["prefix"])
    if merged:
        raise CopyError(f"{args.npc_plugin} already holds copy quests ({merged[0]}): it is a copy this tool made. "
                        f"Set npc_plugin to the NPC mod's original plugin")
    taken = plugin_own_ids(data)
    ours = [int(q["form_id"], 16) for q in the_plan["quests"]] + [int(c["form_id"], 16) for c in the_plan["copies"]]
    clash = [f for f in ours if f & 0xFFFFFF in taken]
    if clash:
        raise CopyError(f"{len(clash)} form ids of the plan are now used by {args.npc_plugin.name} (first "
                        f"{clash[0]:08X}): the NPC mod changed; run plan again")
    join = {form: ((lambda existing, f=form, q=quests: dial_override(existing if existing is not None else records[f],
                                                                      q)), infos, count)
            for form, (quests, infos, count) in topics.items()}
    out, counts = merge_copies(data, quest_bytes, len(the_plan["quests"]), join,
                               max(f & 0xFFFFFF for f in ours) + 1)
    checked = check_merge(data, out, set(topics))
    args.esp.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.esp.with_suffix(".tmp")
    temporary.write_bytes(out)
    temporary.replace(args.esp)
    print(f"ESP_DONE plugin={args.esp.name} copies_plugin=npc base={args.npc_plugin} kept_records={checked} "
          f"quests={len(the_plan['quests'])} infos={len(the_plan['copies'])} topics_joined={counts['merged_topics']} "
          f"topics_added={counts['new_topics']} records_added={counts['added']} bytes={len(data)}->{len(out)}")
    return 0


# ======================================================================== audio

def stock_infos(args: argparse.Namespace, keys: list[tuple[int, int]]) -> list[Any]:
    """The stock INFO records behind these (INFO, response) keys (their text is the reference text)."""
    wanted = {info for info, _ in keys}
    return [r for r in cd._records(cd.parse_plugin(args.esm.read_bytes()))
            if r.signature == b"INFO" and r.form_id in wanted]


def audio(args: argparse.Namespace) -> int:
    the_plan = json.loads(args.plan.read_text(encoding="utf-8"))
    banks = {}
    keys = []
    for entry, response in plan_lines(the_plan):
        key = stock_line_of(entry, response)
        if key not in banks:
            keys.append(key)
        banks[key] = response["stock_bank"]
    stock_dir = args.work_dir / "stock"
    stock_dir.mkdir(parents=True, exist_ok=True)
    fetch_args = argparse.Namespace(repak=args.repak, pak=args.pak, vgmstream=args.vgmstream, ffmpeg=args.ffmpeg)
    measured = svr.fetch_clips(keys, banks, fetch_args, args.work_dir / "extract", stock_dir)
    missing = [k for k in keys if k not in measured]
    if missing:
        raise CopyError(f"{len(missing)} stock recordings missing, first {missing[0][0]:08X}_{missing[0][1]}")
    refs = {"format": "custom-dialogue-stock-references", "version": 1, "voice": the_plan["voice"],
            "loudness_targets": {}, "references": {}, "assignments": {}}
    texts = {(info.form_id, n): t for info in stock_infos(args, keys) for n, _, _, t in
             svr.info_emotions_from_record(info)}
    for entry, response in plan_lines(the_plan):
        key = stock_line_of(entry, response)
        name = f"{key[0]:08X}_{key[1]}"
        refs["references"][name] = {"wav": str((stock_dir / f"{name}.wav").resolve()), "text": texts[key],
                                    **measured[key]}
        refs["assignments"][response["key"]] = {"reference": name, "match_source": True,
                                                "emotion": response.get("emotion", ""),
                                                "value": response.get("emotion_value", 0)}
    (args.work_dir / "refs.json").write_text(json.dumps(refs, indent=1), encoding="utf-8")
    print(f"AUDIO_DONE recordings={len(keys)} lines={sum(1 for _ in plan_lines(the_plan))} "
          f"refs={args.work_dir / 'refs.json'}")
    return 0


def vc(args: argparse.Namespace) -> int:
    """Run with the CosyVoice Python. Keeps the stock timing: no trimming, only edge fades."""
    switched = cosyvoice_python_needed(args, args.argv)
    if switched is not None:
        return switched
    the_plan = json.loads(args.plan.read_text(encoding="utf-8"))
    refs = json.loads((args.work_dir / "refs.json").read_text(encoding="utf-8"))
    out_dir = args.work_dir / "vc"
    out_dir.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(args.cosyvoice_root))
    sys.path.insert(0, str(args.cosyvoice_root / "third_party" / "Matcha-TTS"))
    import torch
    import torchaudio
    from cosyvoice.cli.cosyvoice import AutoModel
    import cosyvoice_batch

    model = AutoModel(model_dir=str(args.model_dir))
    done = 0
    for copy in the_plan["copies"]:
        for response in copy["responses"]:
            dest = out_dir / f"{response['key']}.wav"
            if dest.exists() and not args.force:
                done += 1
                continue
            source = refs["references"][refs["assignments"][response["key"]]["reference"]]
            chunks = [c["tts_speech"] for c in model.inference_vc(source["wav"], str(args.convert_to), stream=False)]
            speech = torch.cat(chunks, dim=-1).detach().cpu()
            fade_in = int(model.sample_rate * cosyvoice_batch.FADE_IN_S)
            fade_out = int(model.sample_rate * cosyvoice_batch.FADE_OUT_S)
            speech[:, :fade_in] *= torch.linspace(0, 1, fade_in)
            speech[:, -fade_out:] *= torch.linspace(1, 0, fade_out)
            torchaudio.save(str(dest), speech, model.sample_rate)
            out_s = speech.shape[1] / model.sample_rate
            print(f"VC_OK key={response['key']} source={copy['source_info']} src_s={source['seconds']:.2f} "
                  f"out_s={out_s:.2f} text={response['text'][:40]!r}", flush=True)
            done += 1
    print(f"VC_DONE lines={done} out={out_dir}")
    return 0


def tts(args: argparse.Namespace) -> int:
    """Run with the CosyVoice Python. Each own line is spoken in the manner of its template's stock
    recording (emotion and pacing), then converted to the target voice; edges are trimmed."""
    switched = cosyvoice_python_needed(args, args.argv)
    if switched is not None:
        return switched
    the_plan = json.loads(args.plan.read_text(encoding="utf-8"))
    refs = json.loads((args.work_dir / "refs.json").read_text(encoding="utf-8"))
    out_dir = args.work_dir / "tts"
    out_dir.mkdir(parents=True, exist_ok=True)
    import cosyvoice_batch

    torch, torchaudio, model = cosyvoice_batch.load_runtime(args.cosyvoice_root, args.model_dir)
    done = 0
    said = spoken_texts(args.plan, the_plan)
    for entry in the_plan.get("own", []):
        for response in entry["responses"]:
            dest = out_dir / f"{response['key']}.wav"
            if (dest.exists() and not args.force) or not said[response["key"]]:
                done += 1
                continue
            line = cosyvoice_batch._write_styled_line({"voice_key": response["key"], "text": said[response["key"]]},
                                                      model, torch, torchaudio, refs, args.convert_to, dest)
            print(f"TTS_OK {line} text={response['text'][:40]!r}", flush=True)
            done += 1
    print(f"TTS_DONE lines={done} out={out_dir}")
    return 0


# ---------------------------------------------------------------- spoken text: the words to say

# Stage directions in a line's text: *LAUGH*, [Gasp!], <sobbing in pain>, and (Hic) when its first word
# is a direction word (other words in brackets are said, e.g. "(not to be confused with the OC)").
DIRECTION = re.compile(r"\*([^*\n]{1,80})\*|\[([^\]\n]{1,80})\]|<([^>\n]{1,80})>|\(([^)\n]{1,80})\)")
# CosyVoice 3's documented sounds (its README and example.py): a direction with one of these first
# words becomes the sound where it stood. Other directions are left out of the speech.
DIRECTION_SOUNDS = {
    "[laughter]": {"laugh", "laughs", "laughing", "laughter", "chuckle", "chuckles", "chuckling", "giggle",
                   "giggles", "giggling", "snicker", "snickers", "cackle", "cackles", "cackling"},
    "[breath]": {"gasp", "gasps", "gasping", "sigh", "sighs", "sighing", "breath", "breathe", "breathes",
                 "inhale", "inhales", "exhale", "exhales", "pant", "pants", "panting"},
}
DIRECTION_WORDS = set().union(*DIRECTION_SOUNDS.values()) | {
    "hic", "cough", "coughs", "coughing", "clears", "sniff", "sniffs", "sniffle", "sniffles", "yawn", "yawns",
    "snort", "snorts", "burp", "burps", "sob", "sobs", "sobbing", "cry", "cries", "crying", "weep", "weeps",
    "weeping", "scream", "screams", "screaming", "groan", "groans", "grunt", "grunts", "moan", "moans",
    "whimper", "whimpers", "whisper", "whispers", "whispering", "mutter", "mutters", "muttering", "shout",
    "shouts", "shouting", "yell", "yells", "blush", "blushes", "blushing", "smile", "smiles", "smiling", "grin",
    "grins", "sneeze", "sneezes", "spit", "spits", "gulp", "gulps", "hmph", "aside", "pause", "pauses", "beat",
    "softly", "quietly", "angrily", "sarcastically", "nervously", "sadly", "coldly",
}
SPOKEN_FORMAT = "npc-voice-spoken-text"


def direction_cue(text: str) -> str:
    """A direction's first word, lower case (looked up in DIRECTION_SOUNDS and DIRECTION_WORDS)."""
    m = re.match(r"[^A-Za-z]*([A-Za-z]+)", text)
    return m.group(1).lower() if m else ""


def clean_spoken(text: str) -> tuple[str, list[str]]:
    """A line's text as it is to be said: its stage directions taken out, a laugh or a breath
    ([laughter], [breath]) where one stood. Returns (spoken, directions as written). A line with
    no directions comes back unchanged; one that is only directions comes back as ""."""
    directions: list[str] = []

    def take(m: re.Match[str]) -> str:
        inner = next(g for g in m.groups() if g is not None)
        cue = direction_cue(inner)
        if m.group(4) is not None and cue not in DIRECTION_WORDS:
            return m.group(0)  # words in brackets that are said
        directions.append(inner.strip())
        sound = next((token for token, words in DIRECTION_SOUNDS.items() if cue in words), "")
        return f" {sound} " if sound else " "

    spoken = DIRECTION.sub(take, text)
    if not directions:
        return text, []
    spoken = re.sub(r"\s+", " ", spoken).strip()
    spoken = re.sub(r"\s+([,.!?;:])", r"\1", spoken)
    spoken = re.sub(r"^((?:\[[a-z_]+\] )*)[,.;:!?]+\s*", r"\1", spoken)  # "*Gasp*! Here" -> "Here"
    if not re.sub(r"\[[a-z_]+\]", "", spoken).strip(" .,!?;:-"):
        return "", directions  # nothing to say: only directions
    if DIRECTION.match(text.lstrip()):  # "*BLUSH* oh, thank you" -> "Oh, thank you"
        spoken = re.sub(r"^((?:\[[a-z_]+\] )*)([a-z])", lambda m: m.group(1) + m.group(2).upper(), spoken)
    return spoken, directions


def spoken_path(plan_path: Path) -> Path:
    """Beside the plan, like its -lines.csv: the spoken text of the lines whose words aren't their text."""
    return plan_path.with_name(plan_path.stem + "-spoken.json")


def load_spoken(plan_path: Path) -> dict[str, dict[str, Any]]:
    path = spoken_path(plan_path)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("format") != SPOKEN_FORMAT:
        raise CopyError(f"{path} is not a spoken-text file")
    return data.get("lines", {})


def spoken_entries(the_plan: dict[str, Any], saved: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """{key: {text, spoken, directions, edited, text_changed}} for every line whose spoken text
    isn't its text: an edit (kept; text_changed when the line's text is no longer the one it was
    edited for), else the text cleaned of its directions now."""
    out = {}
    for _, response in plan_lines(the_plan):
        key, text = response["key"], response.get("text", "")
        old = saved.get(key)
        if old and old.get("edited"):
            out[key] = {"text": old.get("text", text), "spoken": old["spoken"],
                        "directions": clean_spoken(text)[1], "edited": True,
                        "text_changed": old.get("text", text) != text}
            continue
        said, directions = clean_spoken(text)
        if directions:
            out[key] = {"text": text, "spoken": said, "directions": directions, "edited": False,
                        "text_changed": False}
    return out


def spoken_texts(plan_path: Path, the_plan: dict[str, Any]) -> dict[str, str]:
    """Every line's words to say: the spoken-text file's edits, else its text cleaned now."""
    entries = spoken_entries(the_plan, load_spoken(plan_path))
    return {r["key"]: entries[r["key"]]["spoken"] if r["key"] in entries else r.get("text", "")
            for _, r in plan_lines(the_plan)}


def write_spoken(plan_path: Path, the_plan: dict[str, Any], entries: dict[str, dict[str, Any]]) -> Path:
    path = spoken_path(plan_path)
    lines = {k: {"text": e["text"], "spoken": e["spoken"], "directions": e["directions"],
                 **({"edited": True} if e["edited"] else {})} for k, e in entries.items()}
    path.write_text(json.dumps({"format": SPOKEN_FORMAT, "version": 1, "lines": lines}, indent=1,
                               ensure_ascii=False), encoding="utf-8")
    write_line_list(the_plan, plan_path.with_name(plan_path.stem + "-lines.csv"),
                    {k: e["spoken"] for k, e in entries.items()})
    return path


def set_spoken(plan_path: Path, key: str, spoken: str | None) -> dict[str, Any] | None:
    """The Lines page's edit of one line's spoken text (None: back to the text cleaned of its
    directions). Returns the line's entry, None when its spoken text is its text."""
    the_plan = json.loads(plan_path.read_text(encoding="utf-8"))
    texts = {r["key"]: r.get("text", "") for _, r in plan_lines(the_plan)}
    key = key.upper()
    if key not in texts:
        raise CopyError(f"{key} is not a line of the plan")
    saved = load_spoken(plan_path)
    saved.pop(key, None)
    if spoken is not None:
        spoken = re.sub(r"\s+", " ", spoken).strip()
        if not spoken:
            raise CopyError("the spoken text is empty: give the words to say (or reset it)")
        saved[key] = {"text": texts[key], "spoken": spoken, "edited": True}
    entries = spoken_entries(the_plan, saved)
    write_spoken(plan_path, the_plan, entries)
    return entries.get(key)


def spoken(args: argparse.Namespace) -> int:
    """The words each line is to be said with: its text without stage directions (the subtitles
    keep them). Edits made on the Lines page are kept."""
    the_plan = json.loads(args.plan.read_text(encoding="utf-8"))
    entries = spoken_entries(the_plan, load_spoken(args.plan))
    counts = {"cleaned": 0, "edited": 0, "text_changed": 0, "nothing_to_say": 0}
    for key, e in entries.items():
        if e["edited"]:
            counts["edited"] += 1
            print(f"SPOKEN_EDITED key={key} spoken={e['spoken']!r}", flush=True)
            if e["text_changed"]:
                counts["text_changed"] += 1
                print(f"SPOKEN_TEXT_CHANGED key={key} edited_for={e['text']!r} (the line's text changed since: "
                      f"check the edit on the Lines page)", flush=True)
        elif e["spoken"]:
            counts["cleaned"] += 1
            print(f"SPOKEN_LINE key={key} directions={e['directions']} spoken={e['spoken']!r}", flush=True)
        else:
            counts["nothing_to_say"] += 1
            print(f"SPOKEN_NOTHING_TO_SAY key={key} text={e['text']!r} (only directions: record it, or give "
                  f"it words on the Lines page)", flush=True)
    path = write_spoken(args.plan, the_plan, entries)
    print(f"SPOKEN_DONE lines={sum(1 for _ in plan_lines(the_plan))} cleaned={counts['cleaned']} "
          f"edited={counts['edited']} text_changed={counts['text_changed']} "
          f"nothing_to_say={counts['nothing_to_say']} file={path}", flush=True)
    return 0


# ---------------------------------------------------------------- the script: every line's words, out and back in
# (the user, 2026-12-24: the whole script exported, edited outside, e.g. in a spreadsheet, and imported).
# Only the spoken column is read back: a line's text is its subtitle, which comes from the plugins.

SCRIPT_COLUMNS = ["file_key", "kind", "topic", "quest", "emotion", "text", "spoken", "edited"]


def script_csv(plan_path: Path) -> tuple[bytes, dict[str, int]]:
    """The script as CSV (UTF-8 with a BOM, so Excel reads accents): one row per line, its text and
    the words it is said with (spoken). Returns (the file's bytes, {lines, edited})."""
    import csv
    import io

    if not Path(plan_path).is_file():
        raise CopyError(f"no plan yet ({plan_path}): run the Plan step first")
    the_plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    entries = spoken_entries(the_plan, load_spoken(plan_path))
    handle = io.StringIO()
    writer = csv.writer(handle)
    writer.writerow(SCRIPT_COLUMNS)
    counts = {"lines": 0, "edited": 0}
    for entry, response in plan_lines(the_plan):
        key, text = response["key"], response.get("text", "")
        e = entries.get(key)
        kind = entry.get("kind", "copy")
        writer.writerow([key, kind, entry.get("topic", ""),
                         entry.get("source_quest", "") if kind == "copy" else entry.get("quest", ""),
                         response.get("emotion", ""), text, e["spoken"] if e else text,
                         "yes" if e and e["edited"] else ""])
        counts["lines"] += 1
        counts["edited"] += bool(e and e["edited"])
    return handle.getvalue().encode("utf-8-sig"), counts


def read_script(data: bytes) -> tuple[list[dict[str, str]], str, str]:
    """An edited script's rows ({column: cell}, column names in lower case), its encoding and its
    delimiter. UTF-8 (with or without a BOM), else Windows-1252 (Excel's plain "CSV"); comma,
    semicolon (Excel in many countries) or tab. Needs the header row with file_key and spoken."""
    import csv
    import io

    try:
        text, encoding = data.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        text, encoding = data.decode("cp1252", errors="replace"), "cp1252"
    lines = text.splitlines()
    first = lines[0] if lines else ""
    for delimiter in (",", ";", "\t"):
        header = [c.strip().lower() for c in next(csv.reader([first], delimiter=delimiter), [])]
        if {"file_key", "spoken"} <= set(header):
            break
    else:
        raise CopyError("not a script: its first row must name the columns, with file_key and spoken (as the "
                        "export writes them)")
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    next(reader)
    rows = [dict(zip(header, cells)) for cells in reader if any(c.strip() for c in cells)]
    return rows, encoding, {"\t": "tab"}.get(delimiter, delimiter)


def import_script(plan_path: Path, data: bytes, dry_run: bool = False) -> dict[str, Any]:
    """An edited script's spoken column read back into the spoken-text file, as one edit each (the
    Lines page's ✎ words): a cell that is the line's text without its directions, or empty, puts the
    line back to that. Rows of keys the plan doesn't have are skipped; lines the file lacks are left as
    they are; a changed text column is ignored (the subtitle comes from the plugins). Nothing is
    written on a dry run, or when nothing changes. Raises CopyError for a key given twice."""
    if not Path(plan_path).is_file():
        raise CopyError(f"no plan yet ({plan_path}): run the Plan step first")
    the_plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    texts = {r["key"]: r.get("text", "") for _, r in plan_lines(the_plan)}
    rows, encoding, delimiter = read_script(data)
    saved = load_spoken(plan_path)
    entries = spoken_entries(the_plan, saved)
    squash = lambda s: re.sub(r"\s+", " ", s or "").strip()  # noqa: E731
    out: dict[str, Any] = {"rows": len(rows), "edited": [], "reset": [], "unchanged": 0, "unknown": [],
                           "text_ignored": [], "encoding": encoding, "delimiter": delimiter, "dry_run": dry_run}
    seen: dict[str, int] = {}
    for number, row in enumerate(rows, 2):  # row 1 is the header
        key = squash(row.get("file_key")).upper()
        if key not in texts:
            out["unknown"].append(key or f"(row {number}: no file_key)")
            continue
        if key in seen:
            raise CopyError(f"{key} is in the file twice (rows {seen[key]} and {number}): keep one of them")
        seen[key] = number
        text, said = texts[key], squash(row.get("spoken"))
        if "text" in row and squash(row["text"]) != squash(text):
            out["text_ignored"].append(key)
        current = entries[key]["spoken"] if key in entries else text
        default = clean_spoken(text)[0]
        # spaces don't count: a stock text's "news?  Dar-Ma's" comes back from the file as it went out
        if said == squash(current) or (not said and squash(current) == squash(default)):
            out["unchanged"] += 1
        elif not said or said == squash(default):
            saved.pop(key, None)
            out["reset"].append({"key": key, "was": current, "now": default})
        else:
            saved[key] = {"text": text, "spoken": said, "edited": True}
            out["edited"].append({"key": key, "was": current, "now": said})
    out["not_in_file"] = len(texts) - len(seen)
    if not dry_run and (out["edited"] or out["reset"]):
        write_spoken(plan_path, the_plan, spoken_entries(the_plan, saved))
    return out


def script_import_log(result: dict[str, Any], source: str, each: bool = True) -> list[str]:
    """The log lines of an import (each: one per changed line too)."""
    lines = []
    if each:
        lines += [f"SCRIPT_IMPORT_EDIT key={e['key']} was={e['was']!r} now={e['now']!r}" for e in result["edited"]]
        lines += [f"SCRIPT_IMPORT_RESET key={e['key']} now={e['now']!r} (back to its text without directions)"
                  for e in result["reset"]]
    if result["unknown"]:
        lines.append(f"SCRIPT_IMPORT_UNKNOWN rows={len(result['unknown'])} keys={','.join(result['unknown'][:8])} "
                     f"(not lines of this plan: skipped)")
    if result["text_ignored"]:
        lines.append(f"SCRIPT_IMPORT_TEXT_IGNORED rows={len(result['text_ignored'])} "
                     f"keys={','.join(result['text_ignored'][:8])} (the text column is the subtitle, which comes "
                     f"from the plugins: only the spoken column is read)")
    lines.append(f"SCRIPT_IMPORT_DONE rows={result['rows']} edited={len(result['edited'])} "
                 f"reset={len(result['reset'])} unchanged={result['unchanged']} not_in_file={result['not_in_file']} "
                 f"unknown={len(result['unknown'])} text_ignored={len(result['text_ignored'])} "
                 f"encoding={result['encoding']} delimiter={result['delimiter']!r} "
                 f"dry_run={'yes' if result['dry_run'] else 'no'} file={source}")
    return lines


def script(args: argparse.Namespace) -> int:
    """Export the script (every line's text and words to say) to a CSV, or import an edited one."""
    if bool(args.export_to) == bool(args.import_from):
        raise CopyError("script needs one of --export FILE or --import FILE")
    if args.export_to:
        data, counts = script_csv(args.plan)
        Path(args.export_to).parent.mkdir(parents=True, exist_ok=True)
        Path(args.export_to).write_bytes(data)
        print(f"SCRIPT_EXPORT lines={counts['lines']} edited={counts['edited']} file={args.export_to}", flush=True)
        return 0
    result = import_script(args.plan, Path(args.import_from).read_bytes(), args.dry_run)
    for line in script_import_log(result, str(args.import_from)):
        print(line, flush=True)
    return 0


# ---------------------------------------------------------------- generate: audio from CosyVoice

# speak for a copy reads its words anew, acted like its own stock recording: convert keeps that recording's
# timing and acting more closely, speak is for when its words were changed or convert keeps too much of the old voice
AUDIO_SOURCES = {"copy": ["record", "convert", "speak"], "own": ["record", "speak", "convert"]}
# (the user, 2026-12-30) speak: the target voice says the line's words itself (CosyVoice's text to speech,
# nothing converted). convert: a source is turned into the target voice; the source is copies_source /
# own_source: stock = the game's recording of the copy; yours = your take (takes folder) or recording
# (recordings folder) of the line, for a copy without one the game's recording; stockvoice = the stock
# voice says the words anew (a copy: like its own recording; an own line: like its template) - what speak
# was before; voice = a source voice clip (source_voice) says them. The first of each list is the default.
CONVERT_SOURCES = {"copy": ["stock", "yours", "stockvoice"], "own": ["stockvoice", "voice", "yours"]}
SPEECH_SOURCES = ("target", "stockvoice", "voice")
TARGET_VOICES = ["clip", "stock"]  # target_voice: the convert_to clip, or the NPC's stock voice (nothing converted)  # made by speaking the words: into <work>/tts
# recordings: what a line set to convert or speak does with a recording of its own in audio_dir
# (the user, 2026-12-23): ignore = not used (the line is generated; the recording is one of its
# samples, to pick); as_is = used as it is; convert = converted into the target voice.
RECORDINGS_USE = ["ignore", "as_is", "convert"]
RECORDINGS_OLD = {"generate": "ignore", "use": "as_is"}  # the names in the first version (2026-12-23)
GENERATED_FOLDER = {"convert": "vc", "speak": "tts"}
AUDITION_FOLDER = "audition"  # <work>/audition/<voice clip name>/<key>.wav: to listen to, never built


def audition_dir(work_dir: Path, convert_to: Path) -> Path:
    return work_dir / AUDITION_FOLDER / Path(convert_to).stem


def audition_jobs(the_plan: dict[str, Any], args: argparse.Namespace,
                  takes: dict[str, Path], said: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """generate --audition: the lines in the voice of --convert-to, into audition_dir, whatever
    their audio mode and recordings: a line set to record is converted from stock (a copy) or
    spoken (an own line), to hear what the voice would make of it."""
    folder = audition_dir(args.work_dir, args.convert_to)
    jobs = []
    for entry, response in plan_lines(the_plan):
        kind = entry.get("kind", "copy")
        mode = line_audio_mode(args, kind)
        if mode == "record":
            mode = "convert" if kind == "copy" else "speak"
        key = response["key"]
        text = said[key] if said is not None else clean_spoken(response["text"])[0]
        job = {"key": key, "kind": kind, "mode": mode, "text": text, "source": None, "take": None,
               "dest": None, "stale": [], "skip": "", "sample": None, "sample_path": None}
        default_source(job, args, kind, takes, {})  # (samples aren't reused: an audition is made anew)
        job["dest"], job["stale"] = folder / f"{key}.wav", []
        jobs.append(job)
    return jobs


def line_audio_mode(args: argparse.Namespace, kind: str) -> str:
    return getattr(args, "copies_audio" if kind == "copy" else "own_audio", None) or "record"


def line_source(args: argparse.Namespace, kind: str) -> str:
    """What convert turns into the target voice for this kind of line (CONVERT_SOURCES)."""
    value = getattr(args, "copies_source" if kind == "copy" else "own_source", None)
    return value if value in CONVERT_SOURCES[kind] else CONVERT_SOURCES[kind][0]


def migrate_audio(project: dict[str, Any]) -> dict[str, Any]:
    """A project from before convert had a source (1.0.0) is read as it was made: its speak was the
    stock voice saying the words, then converted (now convert from stockvoice), and an own line's
    convert was your take (now convert from yours). A project naming a source is left as it is."""
    out = dict(project)
    for kind, mode, source in (("copy", "copies_audio", "copies_source"), ("own", "own_audio", "own_source")):
        if out.get(source):
            continue
        if out.get(mode) == "speak":
            out[mode], out[source] = "convert", "stockvoice"
        elif out.get(mode) == "convert" and kind == "own":
            out[source] = "yours"
    return out


def default_source(job: dict[str, Any], args: argparse.Namespace, kind: str, takes: dict[str, Path],
                   have: dict[str, Path]) -> None:
    """Fill a line's job for its kind's way (no sample picked): speak = the target voice says it;
    convert = its source (line_source) into the target voice. Sets source, sample, sample_path, take,
    dest and stale, or skip (no_take, no_source_voice, nothing_to_say)."""
    key, mode = job["key"], job["mode"]
    if mode == "speak":
        clip = getattr(args, "convert_to", None)
        name = voice_sample_name(clip) if clip else None
        job.update(source="target", sample=name, sample_path=have.get(name) if name else None)
        if not job["text"]:
            job["skip"] = "nothing_to_say"
    else:
        source = line_source(args, kind)
        if source == "yours" and key in takes:
            job.update(source="take", take=takes[key], sample="take", sample_path=takes[key])
        elif source == "yours" and kind != "copy":
            job["skip"] = "no_take"
        elif source == "stockvoice":
            job.update(source="stockvoice", sample="stockvoice", sample_path=have.get("stockvoice"))
        elif source == "voice":
            clip = getattr(args, "source_voice", None)
            name = voice_sample_name(clip) if clip else None
            job.update(source="voice", voice_clip=Path(clip) if clip else None, sample=name,
                       sample_path=have.get(name) if name else None)
            if not clip or not Path(clip).is_file():
                job["skip"] = "no_source_voice"
        else:  # the game's recording (a copy set to yours that has neither a take nor a recording too)
            job.update(source="stock", sample="stock", sample_path=have.get("stock"))
        if not job["skip"] and job["source"] in ("stockvoice", "voice") and not job["text"] \
                and job["sample_path"] is None:
            job["skip"] = "nothing_to_say"
    folder = GENERATED_FOLDER["speak" if job["source"] in SPEECH_SOURCES else "convert"]
    work = Path(args.work_dir)
    job["dest"] = work / folder / f"{key}.wav"
    job["stale"] = [work / other / f"{key}.wav" for other in GENERATED_FOLDER.values() if other != folder]


def stock_target(args: argparse.Namespace) -> bool:
    """target_voice stock (the user, 2026-12-30): the lines stay in the NPC's stock voice; nothing is converted."""
    return getattr(args, "target_voice", None) == "stock"


STOCK_VOICE = {"voice": "stock voice", "sha1": "stock"}  # the voice record of a line left in the stock voice


def target_record(args: argparse.Namespace) -> dict[str, str]:
    """The voice the lines are made in now: the stock voice, or the convert_to clip."""
    if stock_target(args):
        return dict(STOCK_VOICE)
    clip = getattr(args, "convert_to", None)
    return voice_record(Path(clip)) if clip else {"voice": "", "sha1": ""}


def target_label(args: argparse.Namespace) -> str:
    if stock_target(args):
        return "stock voice"
    clip = getattr(args, "convert_to", None)
    return Path(clip).stem if clip else "the target voice"


def stock_voice_job(job: dict[str, Any], args: argparse.Namespace, kind: str, choice: dict[str, str] | None,
                    have: dict[str, Path], recorded: set[str]) -> None:
    """A line's job with target_voice stock: nothing is converted. Modded Dialogue (speak or convert)
    and Game Dialogue set to speak: the stock voice says the words (its stockvoice sample), used as it
    is. Game Dialogue set to convert: the game's recording, as it is. A picked sample is used as it is
    (the stock voice's, made if missing)."""
    key, work = job["key"], Path(args.work_dir)
    if choice:
        job.update(choice=True, sample=choice["sample"])
        if choice["sample"] != "stockvoice":
            job["skip"] = "as_is"
            return
    elif job["mode"] == "record":
        job["skip"] = "recorded_mode"
        return
    elif key in recorded and recordings_use(args) != "ignore":  # as_is or convert: as it is (nothing to convert into)
        job["skip"] = "has_recording"
        return
    elif kind == "copy" and job["mode"] == "convert":
        job.update(sample="stock", sample_path=have.get("stock"), skip="as_is")
        return
    # the stockvoice sample is the line's audio itself (the converted files in vc/tts are left for a clip again)
    job.update(mode="speak", source="stockvoice", sample="stockvoice", sample_path=have.get("stockvoice"),
               as_is=True, dest=sample_dir(work, key) / "stockvoice.wav", stale=[])
    if not job["text"] and job["sample_path"] is None:
        job["skip"] = "nothing_to_say"


def default_folder(args: argparse.Namespace, kind: str) -> str | None:
    """The folder of <work> a line of this kind is generated into by its kind's way (None: record)."""
    mode = line_audio_mode(args, kind)
    if mode == "record" or stock_target(args):
        return None  # (with the stock voice as the target, a line's audio is a sample or the game's recording)
    speech = mode == "speak" or line_source(args, kind) in SPEECH_SOURCES
    return GENERATED_FOLDER["speak" if speech else "convert"]


def converts_yours(args: argparse.Namespace, kind: str) -> bool:
    return line_audio_mode(args, kind) == "convert" and line_source(args, kind) == "yours"


def recordings_use(args: argparse.Namespace) -> str:
    """What a line set to convert or speak does with a recording of its own: ignore, as_is or convert."""
    value = getattr(args, "recordings", None) or "ignore"
    return RECORDINGS_OLD.get(value, value)


def generated_dirs(args: argparse.Namespace) -> list[Path]:
    """The folders `generate` writes to for the modes in use: audio there counts for a line that has
    no recording in audio_dir."""
    work = getattr(args, "work_dir", None)
    if not work:
        return []
    folders = {default_folder(args, "copy"), default_folder(args, "own")} - {None}
    return [work / f for f in sorted(folders, key=lambda f: list(GENERATED_FOLDER.values()).index(f))]


def find_takes(takes_dir: Path | list[Path] | None, keys: set[str]) -> dict[str, Path]:
    """Your takes to convert (<file_key>.<ext> in takes_dir)."""
    found, _, _ = find_inputs(takes_dir, keys) if takes_dir else ({}, [], [])
    return found


def generation_jobs(the_plan: dict[str, Any], args: argparse.Namespace, recorded: set[str],
                    takes: dict[str, Path], said: dict[str, str] | None = None,
                    choices: dict[str, dict[str, str]] | None = None,
                    samples: dict[str, dict[str, Path]] | None = None) -> list[dict[str, Any]]:
    """What `generate` makes for each line: {key, kind, mode, source ('stock'|'take'|'stockvoice'|
    'voice'|'target'|'sample'|None), take, sample (its name), sample_path, dest, stale (the same line's
    file from the other mode), text (the words to say: said, else the text cleaned of its directions),
    skip (why not)}. source target: the target voice says the words (speak); the others are converted
    into the target voice. A line's choice (choices: the Lines page) wins over its kind's way."""
    jobs = []
    for entry, response in plan_lines(the_plan):
        kind = entry.get("kind", "copy")
        mode = line_audio_mode(args, kind)
        key = response["key"]
        text = said[key] if said is not None else clean_spoken(response["text"])[0]
        have = (samples or {}).get(key, {})
        job = {"key": key, "kind": kind, "mode": mode, "text": text, "source": None,
               "take": None, "dest": None, "stale": [], "skip": "", "sample": None, "sample_path": None}
        choice = (choices or {}).get(key)
        if stock_target(args):
            stock_voice_job(job, args, kind, choice, have, recorded)
            jobs.append(job)
            continue
        if choice:
            name = choice["sample"]
            job.update(sample=name, mode="convert", choice=True)  # a picked sample is converted (or used as is)
            if choice["use"] == "as_is":
                job["skip"] = "as_is"
            else:
                job["dest"] = final_path(args.work_dir, key, name)
                job["stale"] = [args.work_dir / folder / f"{key}.wav" for folder in GENERATED_FOLDER.values()
                                if args.work_dir / folder != job["dest"].parent]
                job["sample_path"] = have.get(name)
                if name == "stockvoice":
                    job["source"] = "stockvoice"
                    if not text and job["sample_path"] is None:
                        job["skip"] = "nothing_to_say"
                elif name == "stock" and job["sample_path"] is not None:
                    job["source"] = "stock"
                elif job["sample_path"] is not None:
                    job["source"] = "take" if name == "take" else "sample"
                    job["take"] = job["sample_path"]
                else:
                    job["skip"] = "no_sample"
            jobs.append(job)
            continue
        if mode == "record":
            job["skip"] = "recorded_mode"
        elif key in recorded and recordings_use(args) == "as_is":
            job["skip"] = "has_recording"
        elif key in recorded and (recordings_use(args) == "convert" or (
                converts_yours(args, kind) and key not in takes)):  # its recording, into the target voice
            path = have.get("recording")
            job.update(mode="convert", sample="recording", sample_path=path, take=path,
                       source="sample" if path else None, skip="" if path else "no_sample",
                       dest=final_path(args.work_dir, key, "recording"))
            job["stale"] = [args.work_dir / folder / f"{key}.wav" for folder in GENERATED_FOLDER.values()
                            if args.work_dir / folder != job["dest"].parent]
        else:  # (a recording of the line is one of its samples: it doesn't stop the project default)
            default_source(job, args, kind, takes, have)
        jobs.append(job)
    return jobs


def cosyvoice_python_needed(args: argparse.Namespace, argv: list[str]) -> int | None:
    """Re-run this command with the CosyVoice Python when this Python lacks torch. Returns the
    child's exit code, or None to go on here."""
    if importlib.util.find_spec("torch") is not None:
        return None
    python = args.cosyvoice_root / ".venv" / "Scripts" / "python.exe" if args.cosyvoice_root else None
    if python is None or not python.is_file() or Path(sys.executable).resolve() == python.resolve():
        raise CopyError("CosyVoice is not installed (or has no .venv): run tools\\setup_tools.py --cosyvoice, "
                        "or give --cosyvoice-root")
    return rerun_with(python, argv, "cosyvoice")


def rerun_with(python: Path, argv: list[str], reason: str) -> int:
    print(f"PYTHON_SWITCH to={python} reason={reason}", flush=True)
    return subprocess.call([str(python), "-I", "-u", "-X", "utf8", str(TOOLS / "npc_voice.py"), *argv])


LINE_VOICES_FILE = "generated-voices.json"  # in work_dir: {key: {voice, sha1}}: the clip each line was made in


def voice_record(clip: Path) -> dict[str, str]:
    """Which voice clip: its path, and its content's sha1 (a clip renamed or moved is still the same voice)."""
    clip = Path(clip)
    sha1 = hashlib.sha1(clip.read_bytes()).hexdigest()[:16] if clip.is_file() else ""
    return {"voice": str(clip), "sha1": sha1}


def same_voice(made: dict[str, str] | None, current: dict[str, str]) -> bool:
    """True when made is current, or unknown (a line made before voices were recorded)."""
    if not made:
        return True
    if made.get("sha1") and current.get("sha1"):
        return made["sha1"] == current["sha1"]
    return Path(made.get("voice", "")).as_posix().lower() == Path(current.get("voice", "")).as_posix().lower()


def line_voices(work_dir: Path | None) -> dict[str, dict[str, str]]:
    try:
        voices = json.loads((Path(work_dir) / LINE_VOICES_FILE).read_text(encoding="utf-8"))
        return voices if isinstance(voices, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_line_voices(work_dir: Path, voices: dict[str, dict[str, str]]) -> None:
    path = Path(work_dir) / LINE_VOICES_FILE
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(voices, indent=1, sort_keys=True), encoding="utf-8")
    part.replace(path)


def stamp_line_voices(work_dir: Path, clip: Path) -> int:
    """Record clip as the voice of every generated line that has no voice recorded (lines made before
    voices were recorded, found when the target voice changes: they were made in the old one)."""
    voices = line_voices(work_dir)
    record = voice_record(clip)
    stamped = 0
    for folder in GENERATED_FOLDER.values():
        for wav in sorted((Path(work_dir) / folder).glob("*.wav")) if (Path(work_dir) / folder).is_dir() else []:
            key = wav.stem.upper()
            if not key.endswith(".PART") and key not in voices:
                voices[key] = dict(record, stamped="1")
                stamped += 1
    if stamped:
        save_line_voices(work_dir, voices)
    return stamped


# ---------------------------------------------------------------- samples: what a line's audio is made from
#
# Each line can have samples to choose from (the Lines page): the game's recording of a copy
# ("stock"), the stock voice saying the line ("stockvoice", speak's first half), the line spoken in
# a voice clip's voice ("voice-<clip>"), your recordings and uploads ("rec-<time>", "upload-<time>"),
# a recording in audio_dir ("recording"), a take in takes_dir ("take"), an old audition
# ("audition-<clip>"). A line's choice ({sample, use: convert | as_is}, in <plan>-choices.json)
# says which one its audio is: that sample converted into the target voice, or the sample as it is.
# Lines with no choice follow copies_audio/own_audio as before.

SAMPLES_FOLDER = "samples"  # <work>/samples/<KEY>/<name>.<ext>; <work>/samples/_prompts: the stock voice's prompts
SAMPLE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,120}")
CHOICES_FORMAT = "npc-voice-line-choices"
SAMPLE_USES = ("convert", "as_is")


def sample_dir(work_dir: Path, key: str) -> Path:
    return Path(work_dir) / SAMPLES_FOLDER / key.upper()


def voice_sample_name(clip: Path) -> str:
    return "voice-" + re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(clip).stem)[:60]


def converted_name(sample: str, voice: Path | str) -> str:
    """The sample a conversion is kept as: conv-<sample>-to-<voice clip name>."""
    return f"conv-{sample}-to-" + re.sub(r"[^A-Za-z0-9_.]+", "_", Path(voice).stem)[:40]


def parse_converted(name: str) -> tuple[str, str] | None:
    """(sample, voice) of a kept conversion's name, else None."""
    if not name.startswith("conv-") or "-to-" not in name:
        return None
    sample, voice = name[5:].rsplit("-to-", 1)
    return sample, voice


def keep_conversion(work_dir: Path, key: str, sample: str, voice: Path | str, made: Path) -> str:
    """Keep a line's conversion as one of its samples (a hard link: no space; a copy where links fail),
    so each conversion stays to choose from after the line is converted again."""
    name = converted_name(sample, voice)
    keep_sample(work_dir, key, name, made)
    return name


def keep_sample(work_dir: Path, key: str, name: str, made: Path) -> Path:
    """made, kept as the line's sample <name> (a hard link, else a copy). Returns the sample's file."""
    dest = sample_dir(work_dir, key) / f"{name}.wav"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.unlink(missing_ok=True)
    try:
        os.link(made, dest)
    except OSError:
        shutil.copy2(made, dest)
    return dest


def is_speech_sample(name: str) -> bool:
    """Made by speaking the text (not a recording of the line): its conversion goes to <work>/tts."""
    return name == "stockvoice" or name.startswith(("voice-", "audition-"))


def final_path(work_dir: Path, key: str, sample: str) -> Path:
    """Where a line converted from this sample goes (the folders speak and convert always used)."""
    return Path(work_dir) / GENERATED_FOLDER["speak" if is_speech_sample(sample) else "convert"] / f"{key.upper()}.wav"


def restore_conversions(args: argparse.Namespace, the_plan: dict[str, Any], keys: set[str] | None = None) -> list[str]:
    """Where a line's generated file holds another sample's conversion (a pick since forgotten, or the
    project default changed), put back the conversion of the sample its job converts, if one was kept
    (conv-<sample>-to-<target voice>, not older than its sample). Logs LINE_AUDIO_RESTORED; returns
    the keys put back."""
    work, convert_to = getattr(args, "work_dir", None), getattr(args, "convert_to", None)
    if not work or not convert_to or not Path(convert_to).is_file() or stock_target(args):
        return []
    every = {r["key"] for _, r in plan_lines(the_plan)}
    recorded, _, _ = find_inputs(getattr(args, "audio_dir", None) or [], every)
    jobs = generation_jobs(the_plan, args, set(recorded), find_takes(getattr(args, "takes_dir", None), every), None,
                           load_choices(getattr(args, "plan", None)), line_samples(args, the_plan))
    voices, current, done = line_voices(work), voice_record(Path(convert_to)), []
    for job in jobs:
        key, dest, sample = job["key"], job.get("dest"), job.get("sample")
        if (keys is not None and key not in keys) or job["skip"] or not sample or not dest or not dest.is_file():
            continue
        made = voices.get(key)
        if not made or not made.get("sample") or made["sample"] == sample:
            continue
        kept = sample_dir(work, key) / f"{converted_name(sample, convert_to)}.wav"
        source = job.get("sample_path")
        if not kept.is_file() or (sample != "stock" and source and Path(source).is_file()
                                  and Path(source).stat().st_mtime > kept.stat().st_mtime):
            continue  # none kept, or its sample was changed since
        part = dest.with_name(dest.stem + ".part.wav")
        part.unlink(missing_ok=True)
        try:
            os.link(kept, part)
        except OSError:
            shutil.copy2(kept, part)
        part.replace(dest)
        voices[key] = dict(current, sample=sample, sample_stamp=sample_stamp(sample, source))
        done.append(key)
        print(f"LINE_AUDIO_RESTORED key={key} sample={sample} from={kept.name} was={made['sample']} (its earlier "
              f"conversion into this voice, put back as the line's audio)", flush=True)
    if done:
        save_line_voices(work, voices)
    return done


def sample_stamp(name: str, path: Path | None) -> str:
    """What a conversion was made from: the stock recording by name (it is decoded again by each
    audio run), anything else by its content."""
    if name == "stock" or path is None or not Path(path).is_file():
        return name
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()[:16]


def choices_path(plan: Path) -> Path:
    return Path(plan).with_name(Path(plan).stem + "-choices.json")


def load_choices(plan: Path | None) -> dict[str, dict[str, str]]:
    path = choices_path(plan) if plan else None
    if path is None or not path.is_file():
        return {}
    try:
        lines = json.loads(path.read_text(encoding="utf-8")).get("lines", {})
    except (OSError, ValueError, AttributeError):
        return {}
    return {k.upper(): v for k, v in lines.items()
            if isinstance(v, dict) and v.get("use") in SAMPLE_USES and isinstance(v.get("sample"), str)}


def set_choice(plan: Path, key: str, sample: str | None, use: str = "convert") -> dict[str, str] | None:
    """A line's audio: sample converted into the target voice (use convert) or as it is (as_is);
    sample None: back to the project default for its kind."""
    the_plan = json.loads(Path(plan).read_text(encoding="utf-8"))
    key = key.upper()
    if key not in {r["key"] for _, r in plan_lines(the_plan)}:
        raise CopyError(f"{key} is not a line of the plan")
    choices = load_choices(plan)
    if sample is None:
        choices.pop(key, None)
    else:
        if use not in SAMPLE_USES:
            raise CopyError(f"use must be one of {', '.join(SAMPLE_USES)}")
        if not SAMPLE_NAME.fullmatch(sample):
            raise CopyError(f"{sample!r} is not a sample name")
        choices[key] = {"sample": sample, "use": use}
    path = choices_path(plan)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps({"format": CHOICES_FORMAT, "version": 1, "lines": dict(sorted(choices.items()))},
                               indent=1), encoding="utf-8")
    part.replace(path)
    return choices.get(key)


def line_samples(args: argparse.Namespace, the_plan: dict[str, Any]) -> dict[str, dict[str, Path]]:
    """key -> {sample name: file} for every line of the plan (see the section's comment)."""
    lines = list(plan_lines(the_plan))
    keys = {r["key"] for _, r in lines}
    work = Path(args.work_dir) if getattr(args, "work_dir", None) else None
    stock = stock_measurements(work)
    audio_dir = getattr(args, "audio_dir", None)
    recorded = find_inputs(audio_dir, keys)[0] if audio_dir else {}
    takes = find_takes(getattr(args, "takes_dir", None), keys)
    legacy_styled = work / GENERATED_FOLDER["speak"] / "styled" if work else None
    styled = {p.stem.upper(): p for p in legacy_styled.glob("*.wav")} if legacy_styled and legacy_styled.is_dir() else {}
    auditions: dict[str, dict[str, Path]] = {}
    audition_root = work / AUDITION_FOLDER if work else None
    if audition_root and audition_root.is_dir():
        for folder in sorted(audition_root.iterdir()):
            if folder.is_dir():
                for wav in folder.glob("*.wav"):
                    if not wav.stem.lower().endswith((".part", ".tmp")):
                        auditions.setdefault(wav.stem.upper(), {})["audition-" + folder.name] = wav
    root = work / SAMPLES_FOLDER if work else None
    made = {p.name.upper(): p for p in root.iterdir() if p.is_dir()} if root and root.is_dir() else {}
    out: dict[str, dict[str, Path]] = {}
    for entry, response in lines:
        key = response["key"]
        have: dict[str, Path] = {}
        wav = stock.get(key, {}).get("wav")
        if entry.get("kind", "copy") == "copy" and wav and Path(wav).is_file():
            have["stock"] = Path(wav)
        if key in recorded:
            have["recording"] = recorded[key]
        if key in takes:
            have["take"] = takes[key]
        if key in styled:
            have["stockvoice"] = styled[key]
        have.update(auditions.get(key, {}))
        if key in made:
            for file in sorted(made[key].iterdir()):
                if file.is_file() and file.suffix.lower() in AUDIO_EXTENSIONS and \
                        not file.stem.lower().endswith((".part", ".tmp")) and SAMPLE_NAME.fullmatch(file.stem):
                    have[file.stem] = file
        out[key] = have
    return out


def line_inputs(args: argparse.Namespace, the_plan: dict[str, Any]) -> tuple[dict[str, Path], list[str], list[Path]]:
    """Each line's audio for check and the build: its choice on the Lines page (a sample as it is, or
    a sample converted into the target voice), else the project default for its kind (Made by):
    record -> its recording in audio_dir; convert or speak -> what generate made, or for a line with
    a recording, with recordings as_is that recording, with recordings convert its conversion (with
    recordings ignore a recording is one of the line's samples, used only when chosen). Returns
    key -> file, the lines using a recording that have two, stray files."""
    lines = list(plan_lines(the_plan))
    keys = {r["key"] for _, r in lines}
    audio_dir = getattr(args, "audio_dir", None)
    recorded, duplicates, extra = find_inputs(audio_dir if audio_dir else [], keys)
    choices = {k: v for k, v in load_choices(getattr(args, "plan", None)).items() if k in keys}
    samples = line_samples(args, the_plan) if choices else {}
    work = getattr(args, "work_dir", None)
    inputs: dict[str, Path] = {}
    uses_recording = set()
    voices = line_voices(work) if work else {}
    jobs: dict[str, dict[str, Any]] | None = None

    def made_from_another(key: str) -> bool:
        """The line's generated file was converted from another sample than its job's (a pick since
        forgotten, or another project default): not its audio until converted again."""
        nonlocal jobs
        made = voices.get(key)
        if not made or not made.get("sample"):
            return False  # made before samples were recorded: taken as made from its sample
        if jobs is None:
            jobs = {j["key"]: j for j in generation_jobs(the_plan, args, set(recorded), find_takes(
                getattr(args, "takes_dir", None), keys), None, choices, line_samples(args, the_plan))}
        job = jobs.get(key) or {}
        if made.get("source") == "target" and job.get("source") == "target":
            return False  # spoken in the target voice (another voice since: still its audio, as a conversion's)
        return bool(job.get("sample")) and made["sample"] != job["sample"]

    if stock_target(args):  # nothing converted: a sample (the stock voice's), the game's recording or yours
        samples = line_samples(args, the_plan)
        for job in generation_jobs(the_plan, args, set(recorded), {}, None, choices, samples):
            key = job["key"]
            if job["skip"] in ("recorded_mode", "has_recording"):
                path = recorded.get(key)
                uses_recording.add(key)
            elif job["skip"] == "as_is":
                path = samples.get(key, {}).get(job["sample"])
                if job["sample"] == "recording":
                    uses_recording.add(key)
            else:
                path = job["dest"]
            if path is not None and Path(path).is_file():
                inputs[key] = Path(path)
        return inputs, [k for k in duplicates if k in uses_recording], extra
    takes = find_takes(getattr(args, "takes_dir", None), keys) \
        if converts_yours(args, "copy") or converts_yours(args, "own") else {}
    for entry, response in lines:
        key = response["key"]
        kind = entry.get("kind", "copy")
        choice = choices.get(key)
        if choice and choice["use"] == "as_is":
            path = samples.get(key, {}).get(choice["sample"])
            if choice["sample"] == "recording":
                uses_recording.add(key)
        elif choice:
            path = final_path(work, key, choice["sample"]) if work else None
            path = None if path is not None and path.is_file() and made_from_another(key) else path
        elif line_audio_mode(args, kind) == "record" or (key in recorded and recordings_use(args) == "as_is"):
            path = recorded.get(key)
            uses_recording.add(key)
        elif key in recorded and (recordings_use(args) == "convert" or (
                converts_yours(args, kind) and key not in takes)):
            path = final_path(work, key, "recording") if work else None
            path = None if path is not None and path.is_file() and made_from_another(key) else path
        else:
            path = Path(work) / default_folder(args, kind) / f"{key}.wav" if work else None
            path = None if path is not None and path.is_file() and made_from_another(key) else path
        if path is not None and Path(path).is_file():
            inputs[key] = Path(path)
    return inputs, [k for k in duplicates if k in uses_recording], extra


def sample_changed(made: dict[str, str] | None, job: dict[str, Any]) -> bool:
    """The line was converted from another sample than its job's, or that sample was made again."""
    if not made or "sample" not in made or not job.get("sample"):
        return False  # made before samples were recorded: taken as made from its sample
    if made.get("source") == "target" and job.get("source") == "target":
        return False  # spoken by the target voice of its day: another voice since is GEN_OTHER_VOICE's matter
    if made["sample"] != job["sample"]:
        return True
    path = job.get("sample_path")
    return bool(made.get("sample_stamp") and path and Path(path).is_file()
                and sample_stamp(job["sample"], path) != made["sample_stamp"])


# ---------------------------------------------------------------- clean-up and edge silence
# A sample can be cleaned up (the Lines page's "clean up"): rumble and steady noise taken out, and the
# silence before and after the speech cut (or padded) to what this voice's stock recordings usually
# have, into a new sample clean-<sample>. Generated speech is trimmed to the same edges.

STOCK_EDGES_S = (0.10, 0.18)  # silence before / after speech in stock recordings: medians over 80 lines
#                                each of two voices (Stella's and Sulida's), measured 2026-12-23
STOCK_EDGES_FILE = "edges.json"  # in <work>/stock: this project's own medians
EDGES_SAMPLE = 80  # stock recordings measured for them
# rumble under 80 Hz out; moderate noise reduction; clicks out (t=8: no click found in clean stock
# recordings, where the default t=2 marks 3-6% of normal speech)
CLEAN_FILTERS = "highpass=f=80,afftdn=nr=12:nf=-45:tn=1,adeclick=t=8"
EDGE_RATE = 48000


def decode_pcm(ffmpeg: Path | str, source: Path, filters: str | None = None, rate: int = EDGE_RATE) -> "array":
    """source as 16-bit mono samples at rate (through filters, if given)."""
    from array import array
    command = [str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(source), "-ac", "1",
               "-ar", str(rate)] + (["-af", filters] if filters else []) + ["-f", "s16le", "-"]
    result = subprocess.run(command, capture_output=True)
    if result.returncode:
        raise CopyError(f"cannot read {Path(source).name}: {result.stderr.decode(errors='replace').strip()[-300:]}")
    data = array("h")
    data.frombytes(result.stdout[: len(result.stdout) // 2 * 2])
    if sys.byteorder == "big":
        data.byteswap()
    return data


def speech_span(data: Any, rate: int) -> tuple[int, int] | None:
    """First and last sample of speech by 20 ms frames louder than 3% of the loudest one's RMS (as
    the generated speech is trimmed); None for silence."""
    import math
    frame = max(1, int(rate * 0.02))
    count = len(data) // frame
    rms = [math.sqrt(sum(x * x for x in data[i * frame:(i + 1) * frame]) / frame) for i in range(count)]
    top = max(rms, default=0)
    loud = [i for i, r in enumerate(rms) if r > top * 0.03] if top > 0 else []
    return (loud[0] * frame, (loud[-1] + 1) * frame) if loud else None


def frame_rms(data: Any, frame: int) -> list[float]:
    import math
    return [math.sqrt(sum(x * x for x in data[i * frame:(i + 1) * frame]) / frame) for i in range(len(data) // frame)]


def find_pops(data: Any, low: Any, rate: int) -> list[tuple[int, int]]:
    """Sample ranges of the pops at the edges (cosyvoice_batch.edge_pops): data, and low, the same
    audio under cosyvoice_batch.POP_LOW_HZ."""
    import cosyvoice_batch as cb
    frame = max(1, int(rate * cb.POP_FRAME_S))
    return cb.pop_ranges(frame_rms(data, frame), frame_rms(low, frame), frame, len(data))


def fit_edges(data: Any, rate: int, lead_s: float, tail_s: float,
              pops: list[tuple[int, int]] = ()) -> tuple[Any, dict[str, Any]]:
    """data with lead_s of silence before the speech and tail_s after: cut, or padded with silence,
    with short fades at the edges kept. The pops (sample ranges) are silenced first."""
    from array import array
    for a, b in pops:
        data[a:b] = array("h", bytes(2 * (b - a)))
    span = speech_span(data, rate)
    if span is None:
        raise CopyError("no speech found (the file is silent)")
    start, end = span[0] - int(rate * lead_s), span[1] + int(rate * tail_s)
    body = data[max(0, start):min(end, len(data))]
    fade_in, fade_out = min(len(body), int(rate * 0.01)), min(len(body), int(rate * 0.04))
    for i in range(fade_in):
        body[i] = int(body[i] * i / fade_in)
    for i in range(fade_out):
        body[len(body) - 1 - i] = int(body[len(body) - 1 - i] * i / fade_out)
    out = array("h", bytes(2 * max(0, -start))) + body + array("h", bytes(2 * max(0, end - len(data))))
    return out, {"pops": [(round(a / rate, 3), round(b / rate, 3)) for a, b in pops],
                 "lead_before": span[0] / rate, "tail_before": (len(data) - span[1]) / rate,
                 "lead_after": lead_s, "tail_after": tail_s, "seconds_before": len(data) / rate,
                 "seconds_after": len(out) / rate}


def write_pcm_wav(dest: Path, data: Any, rate: int) -> None:
    import wave
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.stem + ".part.wav")
    with wave.open(str(part), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.tobytes())  # little-endian, as WAV wants (Windows)
    part.replace(dest)


def stock_edges(args: argparse.Namespace) -> tuple[float, float, str]:
    """(lead, tail, where): the silence this voice's stock recordings usually have before and after
    the speech (the median of up to EDGES_SAMPLE of them, measured once and kept in
    <work>/stock/edges.json), else STOCK_EDGES_S."""
    work = getattr(args, "work_dir", None)
    stock = Path(work) / "stock" if work else None
    files = sorted(p for p in stock.glob("*.wav") if not p.stem.endswith(".part")) if stock and stock.is_dir() else []
    ffmpeg = getattr(args, "ffmpeg", None) or tp.find_program("ffmpeg")[0]
    if not files or not ffmpeg:
        return (*STOCK_EDGES_S, "default")
    kept = stock / STOCK_EDGES_FILE
    try:
        saved = json.loads(kept.read_text(encoding="utf-8"))
        if saved.get("files") == len(files):
            return saved["lead"], saved["tail"], "project"
    except (OSError, ValueError, KeyError):
        pass
    import statistics
    leads, tails = [], []
    for wav in files[:: max(1, len(files) // EDGES_SAMPLE)][:EDGES_SAMPLE]:
        try:
            data = decode_pcm(ffmpeg, wav, rate=24000)
        except CopyError:
            continue
        span = speech_span(data, 24000)
        if span:
            leads.append(span[0] / 24000)
            tails.append((len(data) - span[1]) / 24000)
    if not leads:
        return (*STOCK_EDGES_S, "default")
    lead, tail = round(statistics.median(leads), 3), round(statistics.median(tails), 3)
    kept.write_text(json.dumps({"files": len(files), "measured": len(leads), "lead": lead, "tail": tail}), encoding="utf-8")
    print(f"STOCK_EDGES lead_s={lead:.3f} tail_s={tail:.3f} measured={len(leads)} (the silence before and after "
          f"speech in this voice's stock recordings; kept in {kept})", flush=True)
    return lead, tail, "project"


def clean_sample(args: argparse.Namespace, key: str, name: str, source: Path) -> dict[str, Any]:
    """clean-<name>: the sample with rumble and steady noise taken out (CLEAN_FILTERS) and its edge
    silence cut or padded to the stock recordings' (stock_edges). Logs CLEAN_OK."""
    if name.startswith("clean-"):
        raise CopyError(f"{name} is cleaned up already")
    ffmpeg = getattr(args, "ffmpeg", None) or tp.find_program("ffmpeg")[0]
    if not ffmpeg:
        raise CopyError("cleaning up needs ffmpeg (Setup)")
    lead, tail, where = stock_edges(args)
    import cosyvoice_batch as cb
    data = decode_pcm(ffmpeg, source, CLEAN_FILTERS)
    low = decode_pcm(ffmpeg, source, f"{CLEAN_FILTERS},lowpass=f={cb.POP_LOW_HZ},lowpass=f={cb.POP_LOW_HZ}")
    data, info = fit_edges(data, EDGE_RATE, lead, tail, find_pops(data, low[:len(data)], EDGE_RATE))
    dest = sample_dir(args.work_dir, key) / f"clean-{name}.wav"
    write_pcm_wav(dest, data, EDGE_RATE)
    info.update(key=key.upper(), sample=name, name=dest.stem, file=str(dest), edges_from=where)
    info["log"] = (f"CLEAN_OK key={key.upper()} sample={name} name={dest.stem} lead_s={info['lead_before']:.2f}->"
                   f"{lead:.2f} tail_s={info['tail_before']:.2f}->{tail:.2f} seconds={info['seconds_before']:.2f}->"
                   f"{info['seconds_after']:.2f} pops={len(info['pops'])}"
                   f"{'@' + ','.join(f'{a:.2f}-{b:.2f}' for a, b in info['pops']) if info['pops'] else ''} "
                   f"edges_from={where} filters={CLEAN_FILTERS}")
    print(info["log"], flush=True)
    return info


GEN_TIMING_FILE = "generate-timing.json"  # in work_dir: how long loading and lines took, for the bars


def gen_timing(work_dir: Path) -> dict[str, float]:
    """{"load_s": seconds to load the model, "speak"/"convert": seconds a character of text}: running
    averages of earlier runs, so a one-line run (the Lines page) can show a bar that fills."""
    try:
        timing = json.loads((work_dir / GEN_TIMING_FILE).read_text(encoding="utf-8"))
        return {k: float(v) for k, v in timing.items() if isinstance(v, (int, float))}
    except (OSError, ValueError, AttributeError):
        return {}


def blend(old: float | None, new: float) -> float:
    return new if not old else 0.6 * old + 0.4 * new


def line_expect(timing: dict[str, float], mode: str, text: str) -> float | None:
    rate = timing.get(mode)
    return rate * max(len(text), 1) if rate else None


def generate(args: argparse.Namespace) -> int:
    """Make the audio of every line whose mode is convert or speak, and has no recording. With
    --audition, the --keys lines in the --convert-to voice, to listen to (audition_jobs)."""
    if args.audition:
        if not args.keys:
            raise CopyError("generate --audition needs --keys: the lines to audition")
        if not args.convert_to or not Path(args.convert_to).is_file():
            raise CopyError(f"generate --audition needs --convert-to: the voice clip to try ({args.convert_to})")
    elif not args.keys and line_audio_mode(args, "copy") == line_audio_mode(args, "own") == "record" and \
            not any(c["use"] == "convert" for c in load_choices(args.plan).values()):
        print("GEN_DONE converted=0 spoken=0 kept=0 skipped=0 missing=0 failed=0 (copies_audio and own_audio "
              "are both 'record': nothing to generate)", flush=True)
        return 0
    switched = cosyvoice_python_needed(args, args.argv)
    if switched is not None:
        return switched
    the_plan = json.loads(args.plan.read_text(encoding="utf-8"))
    keys = {r["key"] for _, r in plan_lines(the_plan)}
    recorded, _, _ = find_inputs(args.audio_dir, keys)
    takes = find_takes(args.takes_dir, keys)
    said = spoken_texts(args.plan, the_plan)
    samples = line_samples(args, the_plan)
    jobs = audition_jobs(the_plan, args, takes, said) if args.audition else \
        generation_jobs(the_plan, args, set(recorded), takes, said, load_choices(args.plan), samples)
    if args.keys:
        wanted = {k.upper() for k in args.keys}
        jobs = [j for j in jobs if j["key"] in wanted]
    todo = [j for j in jobs if not j["skip"]]
    counts = {"converted": 0, "spoken": 0, "kept": 0, "skipped": 0, "missing": 0, "failed": 0}
    for job in jobs:
        if job["skip"] == "no_take":
            counts["missing"] += 1
            print(f"GEN_MISSING key={job['key']} kind={job['kind']} mode=convert reason=no_take "
                  f"(source yours: put <file_key>.<ext> in takes_dir or the recordings folder)", flush=True)
        elif job["skip"] == "no_source_voice":
            counts["missing"] += 1
            print(f"GEN_MISSING key={job['key']} kind={job['kind']} mode=convert reason=no_source_voice "
                  f"(own_source voice: set source_voice to a voice clip; now {getattr(args, 'source_voice', None)})",
                  flush=True)
        elif job["skip"] == "no_sample":
            counts["missing"] += 1
            print(f"GEN_MISSING key={job['key']} kind={job['kind']} sample={job['sample']} reason=no_sample "
                  f"(the sample chosen for it on the Lines page is gone: choose or make another)", flush=True)
        elif job["skip"] == "nothing_to_say":
            counts["missing"] += 1
            print(f"GEN_MISSING key={job['key']} kind={job['kind']} mode={job['mode']} reason=nothing_to_say (its text is "
                  f"only stage directions: record it, or give it words on the Lines page)", flush=True)
        elif job["skip"]:
            counts["skipped"] += 1
            if job["skip"] == "has_recording":
                print(f"GEN_SKIP key={job['key']} reason=has_recording (recordings as_is: its recording is used, "
                      f"as it is)", flush=True)
    if not todo:
        print(f"GEN_DONE converted=0 spoken=0 kept=0 skipped={counts['skipped']} missing={counts['missing']} "
              f"failed=0", flush=True)
        return 1 if counts["missing"] else 0
    if not stock_target(args) and (not args.convert_to or not Path(args.convert_to).is_file()):
        raise CopyError(f"generate needs --convert-to: a recording of the target voice ({args.convert_to})")
    if stock_target(args):
        print("GEN_TARGET voice=stock (target_voice stock: the lines stay in the stock voice, nothing is converted)",
              flush=True)
    refs_path = args.work_dir / "refs.json"
    refs = json.loads(refs_path.read_text(encoding="utf-8")) if refs_path.is_file() else {}
    if not refs and any(j["source"] == "stock" or (j["source"] == "stockvoice" and not (
            j.get("sample_path") and Path(j["sample_path"]).is_file())) for j in todo):
        raise CopyError("the game's recordings and the stock voice need the stock references: run Fetch the stock "
                        "references (audio) first")
    import cosyvoice_batch

    if not args.audition:
        restore_conversions(args, the_plan)  # a conversion kept earlier is put back, not made again
    voices = {} if args.audition else line_voices(args.work_dir)
    current = target_record(args) if not args.audition else voice_record(args.convert_to)
    other = {j["key"] for j in todo if j["dest"].exists() and not j.get("as_is")
             and not same_voice(voices.get(j["key"]), current)}
    if other:
        print(f"GEN_OTHER_VOICE lines={len(other)} voice={target_label(args)} "
              f"{'remake=yes (made again in this voice)' if args.remake_other_voice else 'remake=no (kept: --remake-other-voice makes them again in this voice)'}"
              f" made_in={','.join(sorted({Path(voices[k]['voice']).stem for k in other}))}", flush=True)
    remake = other if args.remake_other_voice else set()
    changed = set() if args.audition else \
        {j["key"] for j in todo if j["dest"].exists() and not j.get("as_is") and sample_changed(voices.get(j["key"]), j)}
    if changed:
        print(f"GEN_SAMPLE_CHANGED lines={len(changed)} (made again: converted before from another sample, or "
              f"their sample was made again) keys={','.join(sorted(changed)[:8])}", flush=True)
    remake |= changed
    timing = gen_timing(args.work_dir)
    busy("load", "loading CosyVoice and its voice model", expect=timing.get("load_s"))
    started = time.monotonic()
    torch, torchaudio, model = cosyvoice_batch.load_runtime(args.cosyvoice_root, args.model_dir)
    load_s = time.monotonic() - started
    print(f"GEN_TIMING phase=load seconds={load_s:.1f} expected={timing.get('load_s', 0):.1f}", flush=True)
    timing["load_s"] = round(blend(timing.get("load_s"), load_s), 2)
    try:
        return generate_lines(args, todo, counts, refs, torch, torchaudio, model, timing, voices, current, remake)
    finally:
        try:
            (args.work_dir / GEN_TIMING_FILE).write_text(json.dumps(timing, indent=1), encoding="utf-8")
            if not args.audition:
                save_line_voices(args.work_dir, voices)
        except OSError:
            pass


def generate_lines(args: argparse.Namespace, todo: list[dict[str, Any]], counts: dict[str, int],
                   refs: dict[str, Any], torch: Any, torchaudio: Any, model: Any, timing: dict[str, float],
                   voices: dict[str, dict[str, str]], current: dict[str, str], remake: set[str]) -> int:
    """generate()'s lines, once CosyVoice is loaded; timing is updated with how long each took, voices
    with the clip each line is made in. remake: lines made in another voice, to make again."""
    import cosyvoice_batch
    lead, tail, where = stock_edges(args)
    cosyvoice_batch.EDGE_LEAD_S, cosyvoice_batch.EDGE_TAIL_S = lead, tail
    print(f"GEN_EDGES lead_s={lead:.2f} tail_s={tail:.2f} from={where} (silence kept before and after trimmed "
          f"speech, as in stock recordings)", flush=True)
    takes_wav = args.work_dir / "takes"
    made = sum(1 for j in todo if j["dest"].exists() and j["key"] not in remake)
    if made and not args.force and not args.audition:
        print(f"GEN_RESUME already_made={made} to_make={len(todo) - made} (lines made before are kept; "
              f"--force makes them again)", flush=True)
    single = len(todo) == 1  # one line (the Lines page's generate or audition): a bar that fills over its time
    progress = None if single else Progress("generate", len(todo), "lines made with CosyVoice")
    for job in todo:
        if progress:
            progress.step()
        dest = job["dest"]
        if dest.exists() and not args.force and not args.audition and job["key"] not in remake:
            counts["kept"] += 1  # (an audition, and a line made in another voice with remake, are made again)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        if job.get("as_is"):  # target_voice stock: the stock voice says it, and that is the line's audio
            started = time.monotonic()
            try:
                attempts, seconds, assignment = make_stock_voice(cosyvoice_batch, model, torch, torchaudio, refs,
                                                                 job["key"], job["text"], args.work_dir)
            except Exception as exc:  # one bad line must not stop a long run
                counts["failed"] += 1
                print(f"GEN_FAIL key={job['key']} mode={job['mode']} error={exc}", flush=True)
                continue
            counts["spoken"] += 1
            timing["speak"] = round(blend(timing.get("speak"), (time.monotonic() - started) / max(len(job["text"]), 1)), 4)
            print(f"GEN_OK key={job['key']} kind={job['kind']} mode={job['mode']} source=stockvoice converted=no "
                  f"attempts={attempts} ref={assignment['reference']} out_s={seconds:.2f} file={dest} "
                  f"text={job['text'][:40]!r}", flush=True)
            continue
        part = dest.with_name(dest.stem + ".part.wav")  # renamed when whole: a stopped run leaves no half line
        rate = "speak" if job["source"] in SPEECH_SOURCES else "convert"  # seconds per character, by kind of work
        expect = line_expect(timing, rate, job["text"])
        if single:
            voice = target_label(args) if not args.audition else Path(args.convert_to).stem
            busy("line", f"making {job['key']} in {voice} ({job['mode']}, {len(job['text'])} characters)", expect)
        started = time.monotonic()
        try:
            if job["source"] == "target":  # speak: the target voice says the words, nothing converted
                sample = job.get("sample_path")
                reused = bool(sample and Path(sample).is_file() and not args.force and not args.audition)
                if reused:  # the line spoken in this voice before (its voice-<clip> sample): used again
                    shutil.copyfile(sample, part)
                    seconds = wav_seconds(part) or 0.0
                else:
                    seconds = cosyvoice_batch.write_in_voice({"voice_key": job["key"], "text": job["text"]}, model,
                                                             torch, torchaudio, Path(args.convert_to), part)
                counts["spoken"] += 1
                detail = f"source=target voice={Path(args.convert_to).stem} reused={'yes' if reused else 'no'} " \
                         f"out_s={seconds:.2f}"
            elif job["source"] in ("stockvoice", "voice"):  # it says the words (made now if missing), then converted
                sample = job.get("sample_path")
                if not (sample and Path(sample).is_file()):
                    if job["source"] == "stockvoice":
                        sample = sample_dir(args.work_dir, job["key"]) / "stockvoice.wav"
                        attempts, styled_s, assignment = make_stock_voice(cosyvoice_batch, model, torch, torchaudio,
                                                                         refs, job["key"], job["text"], args.work_dir)
                        print(f"SAMPLE_OK key={job['key']} name=stockvoice seconds={styled_s:.2f} attempts={attempts} "
                              f"ref={assignment['reference']} file={sample}", flush=True)
                    else:
                        sample = sample_dir(args.work_dir, job["key"]) / f"{job['sample']}.wav"
                        styled_s = make_voice_sample(cosyvoice_batch, model, torch, torchaudio, job["key"], job["text"],
                                                     job["voice_clip"], sample)
                        print(f"SAMPLE_OK key={job['key']} name={job['sample']} seconds={styled_s:.2f} "
                              f"voice={job['voice_clip'].stem} file={sample}", flush=True)
                    job["sample_path"] = sample
                seconds = convert_file(model, torch, torchaudio, Path(sample), Path(args.convert_to), part, trim=True)
                counts["spoken"] += 1
                detail = f"source={job['source']}" + (f" sample={job['sample']}" if job["source"] == "voice" else "") + \
                    f" out_s={seconds:.2f}"
            else:
                if job["source"] in ("take", "sample"):
                    takes_wav.mkdir(parents=True, exist_ok=True)
                    source = takes_wav / f"{job['key']}.wav"
                    to_wav(args.ffmpeg, job["take"], source)
                else:
                    source = Path(refs["references"][refs["assignments"][job["key"]]["reference"]]["wav"])
                # your take's, a recording's or a spoken sample's edges, unlike the stock timing, may hold silence
                seconds = convert_file(model, torch, torchaudio, source, Path(args.convert_to), part,
                                       trim=job["source"] != "stock")
                counts["converted"] += 1
                detail = f"source={job['source']}" + (f" sample={job['sample']}" if job.get("choice")
                                                      or job["source"] == "sample" else "") + \
                    f" out_s={seconds:.2f}"
            part.replace(dest)
            if not args.audition and job["source"] == "target" and job.get("sample"):
                if "reused=no" in detail:  # the speech is itself a sample of the line, in the target voice
                    job["sample_path"] = keep_sample(args.work_dir, job["key"], job["sample"], dest)
                    detail += f" kept_as={job['sample']}"
            elif not args.audition and job.get("sample"):
                detail += f" kept_as={keep_conversion(args.work_dir, job['key'], job['sample'], args.convert_to, dest)}"
            took = time.monotonic() - started
            print(f"GEN_TIMING phase=line key={job['key']} mode={job['mode']} chars={len(job['text'])} "
                  f"seconds={took:.1f} expected={expect or 0:.1f}", flush=True)
            if not (job["source"] == "target" and "reused=yes" in detail):  # a copy says nothing of the time
                timing[rate] = round(blend(timing.get(rate), took / max(len(job["text"]), 1)), 4)
            if not args.audition:
                voices[job["key"]] = dict(current, sample=job.get("sample") or "", source=job["source"] or "",
                                          sample_stamp=sample_stamp(job.get("sample") or "", job.get("sample_path")))
                if (counts["converted"] + counts["spoken"]) % 20 == 0:
                    save_line_voices(args.work_dir, voices)  # now and then: a stopped run keeps them
        except Exception as exc:  # one bad line must not stop a long run
            counts["failed"] += 1
            part.unlink(missing_ok=True)
            print(f"GEN_FAIL key={job['key']} mode={job['mode']} error={exc}", flush=True)
            continue
        for old in job["stale"]:
            if old.exists():
                old.unlink()
                print(f"GEN_REMOVED file={old} (made by the other mode)", flush=True)
        print(f"GEN_OK key={job['key']} kind={job['kind']} mode={job['mode']} {detail} "
              f"text={job['text'][:40]!r}", flush=True)
        if args.audition:
            print(f"GEN_AUDITION key={job['key']} voice={Path(args.convert_to).stem} file={dest} "
                  f"(to listen to: the build doesn't use it)", flush=True)
    print(f"GEN_DONE converted={counts['converted']} spoken={counts['spoken']} kept={counts['kept']} "
          f"skipped={counts['skipped']} missing={counts['missing']} failed={counts['failed']}", flush=True)
    return 1 if counts["failed"] or counts["missing"] else 0


def convert_file(model: Any, torch: Any, torchaudio: Any, source: Path, voice: Path, dest: Path, trim: bool) -> float:
    """source in voice's voice (CosyVoice's voice conversion), faded in and out; trim: cut edge silence.
    Returns the length in seconds."""
    import cosyvoice_batch
    chunks = [c["tts_speech"] for c in model.inference_vc(str(source), str(voice), stream=False)]
    speech = torch.cat(chunks, dim=-1).detach().cpu()
    fade_in = int(model.sample_rate * cosyvoice_batch.FADE_IN_S)
    fade_out = int(model.sample_rate * cosyvoice_batch.FADE_OUT_S)
    speech[:, :fade_in] *= torch.linspace(0, 1, fade_in)
    speech[:, -fade_out:] *= torch.linspace(1, 0, fade_out)
    torchaudio.save(str(dest), speech, model.sample_rate)
    return cosyvoice_batch.trim_file(dest, torchaudio) if trim else speech.shape[1] / model.sample_rate


def make_stock_voice(cosyvoice_batch: Any, model: Any, torch: Any, torchaudio: Any, refs: dict[str, Any], key: str,
                     text: str, work_dir: Path) -> tuple[int, float, dict[str, Any]]:
    """The line's stockvoice sample: the stock voice saying text (written whole, then renamed)."""
    dest = sample_dir(work_dir, key) / "stockvoice.wav"
    part = dest.with_name("stockvoice.part.wav")
    try:
        result = cosyvoice_batch.write_stock_voice({"voice_key": key, "text": text}, model, torch, torchaudio, refs,
                                                   part, Path(work_dir) / SAMPLES_FOLDER / "_prompts")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    return result


def make_voice_sample(cosyvoice_batch: Any, model: Any, torch: Any, torchaudio: Any, key: str, text: str,
                      clip: Path, dest: Path) -> float:
    """The line's voice-<clip> sample: clip's voice saying text (written whole, then renamed). Returns seconds."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.stem + ".part.wav")
    try:
        seconds = cosyvoice_batch.write_in_voice({"voice_key": key, "text": text}, model, torch, torchaudio,
                                                 Path(clip), part)
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    return seconds


def make_samples(args: argparse.Namespace) -> int:
    """sample: the --keys lines spoken as samples to choose from on the Lines page, in the stock voice
    (--source stockvoice) or in a voice clip's voice (--source voice --voice-clip), into
    <work>/samples/<KEY>/. Nothing is converted or built: choose a sample, then convert it."""
    if not args.keys:
        raise CopyError("sample needs --keys: the lines to make samples of")
    if args.source == "voice" and (not args.voice_clip or not Path(args.voice_clip).is_file()):
        raise CopyError(f"sample --source voice needs --voice-clip: the voice to speak in ({args.voice_clip})")
    switched = cosyvoice_python_needed(args, args.argv)
    if switched is not None:
        return switched
    the_plan = json.loads(args.plan.read_text(encoding="utf-8"))
    said = spoken_texts(args.plan, the_plan)
    wanted = [k.upper() for k in args.keys]
    unknown = [k for k in wanted if k not in said]
    if unknown:
        raise CopyError(f"not lines of the plan: {', '.join(unknown)}")
    refs = None
    if args.source == "stockvoice":
        refs_path = args.work_dir / "refs.json"
        if not refs_path.is_file():
            raise CopyError("the stock voice needs the stock references: run Fetch the stock references (audio) first")
        refs = json.loads(refs_path.read_text(encoding="utf-8"))
    name = "stockvoice" if args.source == "stockvoice" else voice_sample_name(args.voice_clip)
    label = "the stock voice" if args.source == "stockvoice" else Path(args.voice_clip).stem
    import cosyvoice_batch
    lead, tail, where = stock_edges(args)
    cosyvoice_batch.EDGE_LEAD_S, cosyvoice_batch.EDGE_TAIL_S = lead, tail
    print(f"GEN_EDGES lead_s={lead:.2f} tail_s={tail:.2f} from={where}", flush=True)

    timing = gen_timing(args.work_dir)
    busy("load", "loading CosyVoice and its voice model", expect=timing.get("load_s"))
    started = time.monotonic()
    torch, torchaudio, model = cosyvoice_batch.load_runtime(args.cosyvoice_root, args.model_dir)
    load_s = time.monotonic() - started
    print(f"GEN_TIMING phase=load seconds={load_s:.1f} expected={timing.get('load_s', 0):.1f}", flush=True)
    timing["load_s"] = round(blend(timing.get("load_s"), load_s), 2)
    made = failed = 0
    rate_key = "sample_" + args.source
    progress = Progress("samples", len(wanted), f"samples spoken in {label}") if len(wanted) > 1 else None
    try:
        for key in wanted:
            text = said[key]
            if not text:
                failed += 1
                print(f"SAMPLE_FAIL key={key} name={name} reason=nothing_to_say (only stage directions: give it "
                      f"words on the Lines page)", flush=True)
                continue
            expect = line_expect(timing, rate_key, text)
            if progress:
                progress.step()
            else:
                busy("line", f"speaking {key} in {label} ({len(text)} characters)", expect)
            dest = sample_dir(args.work_dir, key) / f"{name}.wav"
            part = dest.with_name(f"{name}.part.wav")
            started = time.monotonic()
            try:
                if refs is not None:
                    attempts, seconds, _ = make_stock_voice(cosyvoice_batch, model, torch, torchaudio, refs, key, text,
                                                            args.work_dir)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    seconds = cosyvoice_batch.write_in_voice({"voice_key": key, "text": text}, model, torch, torchaudio,
                                                             Path(args.voice_clip), part)
                    part.replace(dest)
            except Exception as exc:  # one bad line must not stop the rest
                part.unlink(missing_ok=True)
                failed += 1
                print(f"SAMPLE_FAIL key={key} name={name} error={exc}", flush=True)
                continue
            took = time.monotonic() - started
            made += 1
            timing[rate_key] = round(blend(timing.get(rate_key), took / max(len(text), 1)), 4)
            print(f"GEN_TIMING phase=line key={key} mode={rate_key} chars={len(text)} seconds={took:.1f} "
                  f"expected={expect or 0:.1f}", flush=True)
            print(f"SAMPLE_OK key={key} name={name} seconds={seconds:.2f} file={dest}", flush=True)
    finally:
        try:
            (args.work_dir / GEN_TIMING_FILE).write_text(json.dumps(timing, indent=1), encoding="utf-8")
        except OSError:
            pass
    print(f"SAMPLE_DONE made={made} failed={failed} name={name} (choose a sample on the Lines page, then "
          f"convert it)", flush=True)
    return 1 if failed else 0


# ======================================================================== assets

# UAssetGUI is not safe to run several times at once: in a test, 8 parallel `fromjson` runs wrote
# one asset without its property header (2 bytes short) and no file at all for 6, with exit code 0.
# So its runs are serialized, and each must leave a fresh output file.
UASSETGUI_LOCK = threading.Lock()


WRITTEN = threading.local()  # .files: what the line being built (in this thread) has written


def written(*paths: Path) -> None:
    if getattr(WRITTEN, "files", None) is not None:
        WRITTEN.files.extend(str(p) for p in paths)


def uassetgui(exe: Path, command: str, source: str, dest: str, *rest: str) -> None:
    out = Path(dest)
    if command == "fromjson":
        written(out, out.with_suffix(".uexp"))
    with UASSETGUI_LOCK:
        out.unlink(missing_ok=True)
        if command == "fromjson":
            out.with_suffix(".uexp").unlink(missing_ok=True)
        result = subprocess.run([str(exe), command, source, dest, *rest], capture_output=True, text=True)
    if result.returncode:
        raise CopyError(f"UAssetGUI {command} failed: {result.stdout.strip()} {result.stderr.strip()}")
    if not out.is_file() or (command == "fromjson" and not out.with_suffix(".uexp").is_file()):
        raise CopyError(f"UAssetGUI {command} wrote no {out.name}: {result.stdout.strip()} {result.stderr.strip()}")


# Own lines can share a stock line, so two threads may want the same stock asset at once.
_EXTRACT_LOCKS: dict[str, threading.Lock] = {}
_EXTRACT_LOCKS_GUARD = threading.Lock()


def extract_stock_dialog(args: argparse.Namespace, copy: dict[str, Any], legacy_dir: Path) -> Path:
    """The stock dialogue asset to clone: the copied line's, or an own line's template's."""
    name = f"{copy.get('template_topic', copy['topic'])}_{int(copy.get('template_info', copy.get('source_info')), 16):08x}"
    with _EXTRACT_LOCKS_GUARD:
        lock = _EXTRACT_LOCKS.setdefault(name.lower(), threading.Lock())
    with lock:
        return _extract_stock_dialog(args, name, legacy_dir)


def _extract_stock_dialog(args: argparse.Namespace, name: str, legacy_dir: Path) -> Path:
    found = [p for p in (legacy_dir / DIALOG_DIR).glob("*.uasset") if p.stem.lower() == name.lower()] \
        if (legacy_dir / DIALOG_DIR).is_dir() else []
    if not found:
        result = subprocess.run([str(args.retoc), "to-legacy", "--no-shaders", "--no-script-objects",
                                 "-f", name, str(args.game_paks), str(legacy_dir)], capture_output=True, text=True)
        if result.returncode:
            raise CopyError(f"retoc to-legacy {name}: {result.stderr.strip()}")
        found = [p for p in (legacy_dir / DIALOG_DIR).glob("*.uasset") if p.stem.lower() == name.lower()]
    if not found:
        raise CopyError(f"stock dialogue asset {name} not found in the game paks")
    return found[0]


def add_export_names(asset: dict[str, Any], new_names: list[str]) -> int:
    """Add names the export data uses to a UAssetGUI json's name map. A zen package keeps only the
    first NamesReferencedFromExportDataCount names for export data, so they are inserted there,
    never appended (an appended one fails at load: 'Bad name index'). UAssetGUI itself writes
    nothing, silently, for a soft path whose names are missing. Returns the number added."""
    names = asset["NameMap"]
    limit = asset["NamesReferencedFromExportDataCount"]
    added = 0
    for name in new_names:
        if name not in names:
            names.insert(limit, name)
            limit += 1
            added += 1
    asset["NamesReferencedFromExportDataCount"] = limit
    return added


def _entry_race_sex(key: dict[str, Any]) -> tuple[str, str]:
    fields = {q["Name"]: q["Value"] for q in key["Value"]}
    race = fields["Race"]["AssetPath"]["AssetName"] if isinstance(fields["Race"], dict) else ""
    return race, fields["Sex"]


def _renamed(prop: Any, name: str) -> Any:
    """A deep copy of a property tree with every top-level property Name set to `name`."""
    import copy as copy_module

    out = copy_module.deepcopy(prop)
    out["Name"] = name
    return out


def add_missing_animation_entries(response: dict[str, Any], race: str, sex: str) -> int:
    """Some stock lines have audio but no facial animation for a race/sex (no lip movement). Give
    the response an Animations entry for each of this race/sex's audio entries (same keys), so a
    new animation can be set on them. Returns the number added."""
    props = {p["Name"]: p for p in response["Value"]}
    events, animations = props.get("AkAudioEvents"), props.get("Animations")
    if events is None or animations is None:
        return 0
    have = {json.dumps(k["Value"], sort_keys=True) for k, _ in animations["Value"]
            if _entry_race_sex(k) == (race, sex)}
    added = 0
    for key, value in events["Value"]:
        if _entry_race_sex(key) != (race, sex) or json.dumps(key["Value"], sort_keys=True) in have:
            continue
        animations["Value"].append([_renamed(key, "Animations"), _renamed(value, "Animations")])
        added += 1
    return added


def clone_dialog(args: argparse.Namespace, the_plan: dict, copy: dict[str, Any], source: Path,
                 work: Path, staging: Path, anims: dict[int, tuple[str, str]] | None = None) -> None:
    """Clone the stock dialogue asset for this line: the NPC's race/sex entries play the line's
    events and, where `anims` has one for a response (package, asset name), its new animation."""
    stock_json = work / f"{source.stem}.for_{copy['local']}.json"  # one per line: own lines can share a stock asset
    uassetgui(args.uassetgui, "tojson", str(source), str(stock_json), "VER_UE5_3", args.mappings)
    text = stock_json.read_text(encoding="utf-8")
    voice_dir = f"{EVENT_PACKAGE_DIR}/{the_plan['event_folder']}"
    old_name = source.stem
    new_name = copy["dialog_asset"]
    # The NPC's voice: stock event names of this race/sex (not altvoice) -> the copy's events
    data = json.loads(text)
    old_events = sorted({n for n in data["NameMap"]
                         if re.fullmatch(rf"Play_{re.escape(the_plan['voice'])}_(?!altvoice_)\w+", n)})
    if len(old_events) != 1:
        raise CopyError(f"{old_name}: expected one {the_plan['voice']} event base name, found {old_events}")
    new_event_base = copy["responses"][0]["event_base"]
    text = text.replace(old_events[0], new_event_base)
    text = text.replace(old_name, new_name)
    data = json.loads(text)
    if new_event_base not in data["NameMap"] or new_name not in data["NameMap"]:
        raise CopyError(f"{old_name}: renamed names missing from the name map")
    new_event_path = f"{voice_dir}/{new_event_base}"
    if new_event_path not in data["NameMap"]:
        raise CopyError(f"{old_name}: event package path {new_event_path} not in the name map")
    # point every voice type of this race/sex (LEGACY, ALTVOICE, ...) at the copy's event
    race, sex_letter = race_asset_name(the_plan["voice_folder"])
    sex = "FEMALE" if sex_letter == "F" else "MALE"
    changed = 0
    anims = anims or {}
    for response in data["Exports"][0]["Data"][0]["Value"]:
        number = next(p["Value"] for p in response["Value"] if p["Name"] == "ResponseID")
        if number in anims:
            add_missing_animation_entries(response, race, sex)
        for prop in response["Value"]:
            if prop["Name"] not in ("AkAudioEvents", "Animations"):
                continue
            if prop["Name"] == "Animations" and number not in anims:
                continue  # keeps the stock (or borrowed) animation
            for key, value in prop["Value"]:
                fields = {q["Name"]: q["Value"] for q in key["Value"]}
                race_path = fields["Race"]["AssetPath"]["AssetName"] if isinstance(fields["Race"], dict) else ""
                if fields["Sex"] != sex or race_path != race:
                    continue
                if prop["Name"] == "AkAudioEvents":
                    value["Value"]["AssetPath"]["PackageName"] = f"{new_event_path}_{number}"
                    value["Value"]["AssetPath"]["AssetName"] = f"{new_event_base}_{number}"
                    changed += 1
                else:
                    package, asset = anims[number]
                    value["Value"]["AssetPath"]["PackageName"] = package
                    value["Value"]["AssetPath"]["AssetName"] = asset
    if changed == 0:
        raise CopyError(f"{old_name}: no {sex}/{race} audio entries")
    # an FName string "<base>_<n>" is stored as <base> with a number: the map needs the base
    add_export_names(data, [re.sub(r"_(0|[1-9]\d*)$", "", name) for pair in anims.values() for name in pair])
    out_json = work / f"{new_name}.json"
    out_json.write_text(json.dumps(data), encoding="utf-8")
    dest = staging / DIALOG_DIR / f"{new_name}.uasset"
    dest.parent.mkdir(parents=True, exist_ok=True)
    uassetgui(args.uassetgui, "fromjson", str(out_json), str(dest), args.mappings)
    copy["_asset_entries_changed"] = changed


def rename_event_json(text: str, template: dict[str, Any], event_folder: str, response: dict[str, Any],
                      media_id: int) -> str:
    """The template event's JSON with the response's names. The full name first: the template is
    "<base>_1", and a line's second response must become "<base>_2" (its package name, object name
    and bank), not keep the _1 (two packages of one name: the container keeps only one)."""
    text = text.replace(template["folder"] + "/", f"{EVENT_PACKAGE_DIR}/{event_folder}/")
    text = re.sub(re.escape(template["event"]) + r"(?![0-9])", response["event"], text)
    text = text.replace(template["base"], response["event_base"])
    text = text.replace(str(template["media_id"]), str(media_id))
    return text.replace(template["wav"], f"{response['key']}.wav")


def clone_event(args: argparse.Namespace, the_plan: dict, template: dict[str, Any], response: dict[str, Any],
                media_id: int, seconds: float, work: Path, staging: Path) -> None:
    text = rename_event_json(json.dumps(template["json"]), template, the_plan["event_folder"], response, media_id)
    data = json.loads(text)
    if response["event"] not in data["NameMap"]:
        raise CopyError(f"event {response['event']}: its name is missing from the cloned asset")
    export = data["Exports"][0]
    raw = bytearray(base64.b64decode(export["Extras"]))
    old_hash = struct.pack("<I", fnv1_32(template["event"]))
    new_hash = struct.pack("<I", fnv1_32(response["event"]))
    hashes = raw.count(old_hash)
    raw = bytearray(bytes(raw).replace(old_hash, new_hash))
    old_media = struct.pack("<I", template["media_id"])
    if raw.count(old_media) != 1 or hashes != 3:
        raise CopyError(f"event template layout changed: hashes={hashes} media={raw.count(old_media)}")
    raw = bytearray(bytes(raw).replace(old_media, struct.pack("<I", media_id)))
    duration = struct.pack("<f", template["seconds"])
    if raw.count(duration) != 2:
        raise CopyError("event template duration fields not found")
    raw = bytearray(bytes(raw).replace(duration, struct.pack("<f", seconds)))
    export["Extras"] = base64.b64encode(bytes(raw)).decode()
    out_json = work / f"{response['event']}.json"
    out_json.write_text(json.dumps(data), encoding="utf-8")
    # package paths are case-insensitive; the folder matches the existing custom events
    dest = staging / CONTENT / "WwiseAudio/Events/Voice/oblivion" / the_plan["event_folder"] / f"{response['event']}.uasset"
    dest.parent.mkdir(parents=True, exist_ok=True)
    uassetgui(args.uassetgui, "fromjson", str(out_json), str(dest), args.mappings)


def build_bank(template: bytes, template_event: str, event: str, media_id: int | None = None) -> tuple[bytes, int]:
    """Copy a stock single-line voice bank for a new event.

    Only the line's own objects get new ids (derived from the event name): the sound, the play
    action, the event and the media. The game's voice chain in the bank (actor-mixers, distance
    attenuation, effects, voice bus) is kept as it is, so the line plays like stock dialogue: in 3D,
    attenuated with distance, through the voice volume. A bank without that chain plays straight
    to the master bus at full level, so it is refused. `media_id` keeps an existing media id.
    """
    chunks = []
    offset = 0
    while offset + 8 <= len(template):
        tag, size = template[offset:offset + 4], struct.unpack_from("<I", template, offset + 4)[0]
        chunks.append((tag, bytearray(template[offset + 8: offset + 8 + size])))
        offset += 8 + size
    tags = [t for t, _ in chunks]
    if tags != [b"BKHD", b"HIRC"]:
        raise CopyError(f"template bank must be external-media BKHD+HIRC, got {tags}")
    hirc = chunks[1][1]
    count = struct.unpack_from("<I", hirc)[0]
    position = 4
    ids: dict[Any, int] = {}
    kinds: list[int] = []
    for _ in range(count):
        kind, size = struct.unpack_from("<BI", hirc, position)
        object_id = struct.unpack_from("<I", hirc, position + 5)[0]
        kinds.append(kind)
        if kind in (2, 3, 4):
            if kind in ids:
                raise CopyError(f"template bank has more than one object of type {kind}")
            ids[kind] = object_id
        if kind == 2:
            ids["media"] = struct.unpack_from("<I", hirc, position + 5 + 9)[0]
        position += 5 + size
    if any(k not in ids for k in (2, 3, 4)) or ids[4] != fnv1_32(template_event):
        raise CopyError("template bank needs one sound, action and event, the event named like the bank")
    if 7 not in kinds or 14 not in kinds:
        raise CopyError("template bank has no voice chain (actor-mixers and attenuation): use a stock voice bank")
    new_media = media_id if media_id is not None else fnv1_32(f"{event}/media")
    mapping = {ids[4]: fnv1_32(event), ids[2]: fnv1_32(f"{event}/sound"),
               ids[3]: fnv1_32(f"{event}/action"), ids["media"]: new_media}
    data = bytes(hirc)
    for old, new in mapping.items():
        data = data.replace(struct.pack("<I", old), struct.pack("<I", new))
    bkhd = bytes(chunks[0][1])
    bkhd = bkhd[:4] + struct.pack("<I", mapping[ids[4]]) + bkhd[8:24] + uuid.uuid5(
        uuid.NAMESPACE_URL, f"custom-dialogue/{event}").bytes_le
    return b"BKHD" + struct.pack("<I", len(bkhd)) + bkhd + b"HIRC" + struct.pack("<I", len(data)) + data, new_media


def set_media_size(bank: bytes, size: int) -> bytes:
    data = bytearray(bank)
    hirc_at = data.index(b"HIRC") + 8
    count = struct.unpack_from("<I", data, hirc_at)[0]
    position = hirc_at + 4
    for _ in range(count):
        kind, object_size = struct.unpack_from("<BI", data, position)
        if kind == 2:
            struct.pack_into("<I", data, position + 5 + 13, size)
        position += 5 + object_size
    return bytes(data)


# ======================================================================== creator audio

AUDIO_EXTENSIONS = (".wav", ".flac", ".ogg", ".opus", ".mp3", ".m4a", ".aac", ".wma", ".webm")
# The copies reuse the stock line's lip-sync animation, so a line much longer or shorter than the
# stock recording moves the mouth out of step: warn past 0.25 s or 15 % of the stock length.
LENGTH_WARN_S = 0.25
LENGTH_WARN_RATIO = 0.15


def audio_dirs(value: Path | list[Path] | None) -> list[Path]:
    """--audio-dir takes one folder or several (a list in the project file)."""
    return [] if value is None else [value] if isinstance(value, Path) else list(value)


def find_inputs(audio_dir: Path | list[Path], keys: set[str],
                fallback: list[Path] | None = None) -> tuple[dict[str, Path], list[str], list[Path]]:
    """Match the creator's audio files to lines by file name (<file_key>.<ext>, any case), in one
    folder or several. Returns key -> file, the keys with more than one file (in any of the
    folders), and audio files matching no key. `fallback` folders (generated audio) only count
    for keys no recording has, and their extra files are not reported."""
    found: dict[str, list[Path]] = {}
    extra: list[Path] = []
    paths = [p for folder in audio_dirs(audio_dir) if folder.is_dir() for p in sorted(folder.iterdir())]
    for path in paths:
        if not path.is_file() or path.suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        key = path.stem.upper()
        if key in keys:
            found.setdefault(key, []).append(path)
        else:
            extra.append(path)
    recorded = set(found)
    for folder in fallback or []:
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            key = path.stem.upper()
            if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS and key in keys and key not in recorded:
                found.setdefault(key, []).append(path)
    duplicates = sorted(k for k, v in found.items() if len(v) > 1)
    return {k: v[0] for k, v in found.items()}, duplicates, extra


def stock_measurements(work_dir: Path | None) -> dict[str, dict[str, Any]]:
    """file_key -> the stock recording's loudness (lufs) and length (seconds), from the audio step."""
    refs_path = work_dir / "refs.json" if work_dir else None
    if refs_path is None or not refs_path.is_file():
        return {}
    refs = json.loads(refs_path.read_text(encoding="utf-8"))
    return {key: refs["references"][a["reference"]] for key, a in refs["assignments"].items()}


def to_wav(ffmpeg: Path, source: Path, dest: Path) -> None:
    result = subprocess.run([str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
                             "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(dest)], capture_output=True, text=True)
    if result.returncode:
        raise CopyError(f"cannot read {source.name}: {result.stderr.strip()}")


def check(args: argparse.Namespace) -> int:
    """Report what the creator still has to supply, and lines whose length is far from stock."""
    the_plan = json.loads(args.plan.read_text(encoding="utf-8"))
    lines = {r["key"]: (c, r) for c, r in plan_lines(the_plan)}
    inputs, duplicates, extra = line_inputs(args, the_plan)
    missing = sorted(set(lines) - set(inputs))
    for key in missing:
        copy, response = lines[key]
        print(f"CHECK_MISSING key={key} topic={copy['topic']} text={response['text'][:70]!r}")
    for key in duplicates:
        files = [str(p) for d in audio_dirs(args.audio_dir) + generated_dirs(args) for p in d.glob(key + ".*")]
        print(f"CHECK_DUPLICATE key={key} files={files}")
    for path in extra:
        print(f"CHECK_EXTRA file={path.name} (matches no file_key in the plan)")
    stock = stock_measurements(args.work_dir)
    warnings = 0
    if args.ffmpeg and stock:
        progress = Progress("measure", len(inputs), "recordings measured against the stock length")
        for key, path in sorted(inputs.items()):
            progress.step()
            if key not in stock or lines[key][0].get("kind") == "own":
                continue  # an own line's template is a different line: its length means nothing here
            yours = svr.measure(args.ffmpeg, path)["seconds"]
            theirs = stock[key]["seconds"]
            if abs(yours - theirs) > max(LENGTH_WARN_S, LENGTH_WARN_RATIO * theirs):
                warnings += 1
                print(f"CHECK_LENGTH key={key} stock_s={theirs:.2f} yours_s={yours:.2f} "
                      f"text={lines[key][1]['text'][:60]!r}")
    lengths = "checked" if args.ffmpeg and stock else "not_checked (needs --ffmpeg and the audio step's refs.json)"
    ok = not missing and not duplicates
    print(f"CHECK_DONE lines={len(lines)} supplied={len(inputs)} missing={len(missing)} duplicates={len(duplicates)} "
          f"extra={len(extra)} length_warnings={warnings} lengths={lengths} ready={'yes' if ok else 'no'}")
    return 0 if ok else 1


def prepare_audio(args: argparse.Namespace, the_plan: dict[str, Any]) -> dict[str, Path]:
    """Each line's audio as 48 kHz mono 16-bit WAV in <work>/ready, at its stock recording's
    loudness (--loudness stock) or as supplied (--loudness none). Cached by input file and target."""
    keys = {r["key"] for _, r in plan_lines(the_plan)}
    inputs, duplicates, _ = line_inputs(args, the_plan)
    missing = sorted(keys - set(inputs))
    if duplicates or missing:
        raise CopyError(f"{len(missing)} lines have no audio file and {len(duplicates)} have more than one; "
                        f"run 'check' for the list")
    stock = stock_measurements(args.work_dir)
    if args.loudness == "stock" and not stock:
        raise CopyError("--loudness stock needs the stock recordings' loudness: run the 'audio' command first, "
                        "or pass --loudness none to keep your own levels")
    ready_dir = args.work_dir / "ready"
    ready_dir.mkdir(parents=True, exist_ok=True)
    cache_path = ready_dir / "cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.is_file() else {}
    ready: dict[str, Path] = {}
    counts = {"converted": 0, "cached": 0, "capped": 0}
    progress = Progress("ready", len(keys), "lines' audio brought to the stock loudness (cached ones are quick)")
    for key in sorted(keys):
        progress.step()
        source = inputs[key]
        target = round(stock[key]["lufs"], 2) if args.loudness == "stock" else None
        stat = source.stat()
        stamp = [str(source.resolve()), stat.st_size, int(stat.st_mtime), target]
        dest = ready_dir / f"{key}.wav"
        if cache.get(key) == stamp and dest.is_file():
            ready[key] = dest
            counts["cached"] += 1
            continue
        plain = ready_dir / f"{key}.input.wav"
        to_wav(args.ffmpeg, source, plain)
        if target is None:
            plain.replace(dest)
            print(f"AUDIO_READY key={key} source={source.name} loudness=as_supplied", flush=True)
        else:
            result = svr.match_loudness(args.ffmpeg, plain, dest, target)
            plain.unlink()
            counts["capped"] += result["capped"]
            print(f"AUDIO_READY key={key} source={source.name} target_lufs={target:.1f} "
                  f"before_lufs={result['before_lufs']:.1f} after_lufs={result['after_lufs']:.1f} "
                  f"limited_db={result['limited_db']:.1f}" + (" LOUDNESS_CAPPED" if result["capped"] else ""),
                  flush=True)
        cache[key] = stamp
        ready[key] = dest
        counts["converted"] += 1
        if counts["converted"] % 50 == 0:
            cache_path.write_text(json.dumps(cache), encoding="utf-8")
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    print(f"AUDIO_PREPARED lines={len(ready)} converted={counts['converted']} cached={counts['cached']} "
          f"loudness={args.loudness} capped={counts['capped']}", flush=True)
    return ready


# ======================================================================== assets

def stock_bank(args: argparse.Namespace, pak_path: str) -> bytes:
    """A stock voice bank, from the audio step's extract folder or straight from the game pak."""
    local = args.stock_bank_dir / pak_path
    if not local.is_file():
        svr.unpack(args.repak, args.pak, [pak_path], args.stock_bank_dir)
    if not local.is_file():
        raise CopyError(f"stock bank {pak_path} not found in {args.pak}")
    return local.read_bytes()


def load_event_template(args: argparse.Namespace, work: Path) -> dict[str, Any]:
    template_json = work / "event_template.json"
    uassetgui(args.uassetgui, "tojson", str(args.template_event), str(template_json), "VER_UE5_3", args.mappings)
    template = {"json": json.loads(template_json.read_text(encoding="utf-8")), "event": args.template_event.stem}
    template["base"] = template["event"].rsplit("_", 1)[0]
    names = template["json"]["NameMap"]
    template["media_id"] = int(next(re.search(r"(\d+)\.wem$", n).group(1) for n in names if n.endswith(".wem")))
    template["wav"] = next(n for n in names if n.endswith(".wav"))
    template["folder"] = next(n for n in names if n.startswith(EVENT_PACKAGE_DIR + "/")).rsplit("/", 1)[0]
    raw = base64.b64decode(template["json"]["Exports"][0]["Extras"])
    template["seconds"] = struct.unpack_from("<f", raw, len(raw) - 12)[0]
    return template


def assets(args: argparse.Namespace) -> int:
    refuse_npc_mod_dir(args)
    the_plan = json.loads(args.plan.read_text(encoding="utf-8"))
    ready = prepare_audio(args, the_plan)
    work = args.work_dir / "assets"
    staging = args.work_dir / "staging_zen"
    voice_staging = args.work_dir / "staging_voice"
    mod = args.mod_dir
    work.mkdir(parents=True, exist_ok=True)
    # lines built before, with the inputs they were built from and the files they wrote: a stopped or
    # repeated build keeps the lines whose inputs are unchanged and whose files are all there
    built_path = work / "built.json"
    built = json.loads(built_path.read_text(encoding="utf-8")) if built_path.is_file() else {}
    if built.get("version") != ASSET_CACHE_VERSION:
        built = {"version": ASSET_CACHE_VERSION, "lines": {}}
    stamps = {line_id(c): asset_stamp(args, the_plan, c, ready) for c in the_plan["copies"] + the_plan.get("own", [])}
    if not built["lines"]:  # nothing to keep: start from empty staging, as a first build
        for folder in (staging, voice_staging):
            if folder.exists():
                shutil.rmtree(folder)
    removed = 0
    for ident, line in list(built["lines"].items()):
        if stamps.get(ident) != line["stamp"] or not all(Path(f).is_file() for f in line["files"]):
            for f in line["files"]:
                Path(f).unlink(missing_ok=True)
            del built["lines"][ident]
            removed += 1
    kept_lines = {i for i in stamps if i in built["lines"]}
    if built["lines"] or removed:
        print(f"ASSET_RESUME kept={len(kept_lines)} to_build={len(stamps) - len(kept_lines)} removed={removed} "
              f"(lines built before from the same audio, lip sync and plan are kept: {built_path})", flush=True)
    built_lock = threading.Lock()
    legacy_dir = args.work_dir / "stock_legacy"
    template = load_event_template(args, work)
    bank_dir = voice_staging / CONTENT / "WwiseAudio/Event/English(US)"
    media_dir = voice_staging / CONTENT / "WwiseAudio/Media/English(US)"
    bank_dir.mkdir(parents=True, exist_ok=True)
    media_dir.mkdir(parents=True, exist_ok=True)

    voice_root = mod / "Data" / "Sound" / "Voice" / the_plan["output_plugin"]
    # media ids come from the event names: check them all before building anything
    media_ids: dict[int, str] = {}
    for _, response in plan_lines(the_plan):
        media_id = fnv1_32(f"{response['event']}/media")
        if media_id in media_ids:
            raise CopyError(f"media id collision: {response['event']} and {media_ids[media_id]}")
        media_ids[media_id] = response["event"]

    def build_copy(copy: dict[str, Any]) -> str:
        ident = line_id(copy)
        syncmap_line = f"{copy['local']}=/Game/Forms/miscellaneous/dialog/{copy['dialog_asset']}.{copy['dialog_asset']}"
        if ident in kept_lines:
            line = built["lines"][ident]
            with built_lock:
                counts["animations"] += line.get("animations", 0)
            progress.step()
            print(f"ASSET_KEPT kind={copy.get('kind', 'copy')} line={copy['form_id']} topic={copy['topic']} "
                  f"asset={copy['dialog_asset']} event={copy['responses'][0]['event']} (built before, inputs unchanged)",
                  flush=True)
            return syncmap_line
        WRITTEN.files = []
        source = extract_stock_dialog(args, copy, legacy_dir)
        anims = {}
        for response in copy["responses"]:
            anim = build_face_anim(args, the_plan, response, ready[response["key"]], work, staging)
            if anim:
                anims[response["n"]] = anim
                counts["animations"] += 1
        clone_dialog(args, the_plan, copy, source, work, staging, anims)
        for response in copy["responses"]:
            wav = ready[response["key"]]
            wem = wwise_opus.encode_wem(args.ffmpeg, wav)
            bank, media_id = build_bank(stock_bank(args, response["stock_bank"]), Path(response["stock_bank"]).stem,
                                        response["event"])
            bank = set_media_size(bank, len(wem))
            (bank_dir / f"{response['event']}.bnk").write_bytes(bank)
            (media_dir / f"{media_id}.wem").write_bytes(wem)
            written(bank_dir / f"{response['event']}.bnk", media_dir / f"{media_id}.wem")
            seconds = svr.measure(args.ffmpeg, wav)["seconds"]
            clone_event(args, the_plan, template, response, media_id, seconds, work, staging)
            own = copy.get("kind") == "own"
            for name in (response["mp3"] if own else [response["mp3"]]):
                mp3 = (own_voice_root if own else voice_root) / name
                mp3.parent.mkdir(parents=True, exist_ok=True)
                encode_timing_mp3(args.ffmpeg, wav, mp3)
                written(mp3)
        source_line = copy.get("template_info", copy.get("source_info"))
        progress.step()
        print(f"ASSET_OK kind={copy.get('kind', 'copy')} line={copy['form_id']} stock={source_line} "
              f"topic={copy['topic']} asset={copy['dialog_asset']} voice_entries={copy.pop('_asset_entries_changed')} "
              f"new_animations={len(anims)} event={copy['responses'][0]['event']}", flush=True)
        with built_lock:
            built["lines"][ident] = {"stamp": stamps[ident], "files": sorted(set(WRITTEN.files)),
                                     "animations": len(anims)}
            if len(built["lines"]) % 10 == 0:
                svr.save_json(built_path, built)
        WRITTEN.files = None
        return syncmap_line

    # each line is independent; the external tools (UAssetGUI above all) are the slow part
    counts = {"animations": 0}
    own_entries = the_plan.get("own", [])
    progress = Progress("assets", len(the_plan["copies"]) + len(own_entries),
                        "lines built (dialogue asset, event, bank, timing file)")
    own_voice_root = mod / "Data" / "Sound" / "Voice" / the_plan.get("npc_plugin", "")
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
            syncmap_lines = list(pool.map(build_copy, the_plan["copies"]))
            own_syncmap_lines = list(pool.map(build_copy, own_entries))
    finally:  # what was built so far is kept for the next run, even when a line failed
        built["lines"] = {i: v for i, v in built["lines"].items() if i in stamps}
        svr.save_json(built_path, built)

    paks = mod / "Paks" / "~mods" / args.pak_folder
    paks.mkdir(parents=True, exist_ok=True)
    utoc = paks / f"{the_plan['container']}_P.utoc"
    busy("pack", "packing the paks (retoc, then repak): can take a minute or two with no output")
    result = subprocess.run([str(args.retoc), "to-zen", "--version", "UE5_3", str(staging), str(utoc)],
                            capture_output=True, text=True)
    if result.returncode:
        raise CopyError(f"retoc to-zen failed: {result.stderr.strip()}")
    verify = subprocess.run([str(args.retoc), "verify", str(utoc)], capture_output=True, text=True)
    if verify.returncode:
        raise CopyError(f"retoc verify failed: {verify.stdout.strip()} {verify.stderr.strip()}")
    voice_pak = paks / f"{the_plan['container']}Voice_P.pak"
    result = subprocess.run([str(args.repak), "pack", "--mount-point", "../../../", "--version", "V11",
                             "--path-hash-seed", "0", str(voice_staging), str(voice_pak)],
                            capture_output=True, text=True)
    if result.returncode:
        raise CopyError(f"repak pack failed: {result.stderr.strip()}")
    syncmaps = []
    if the_plan.get("copies_plugin") == "npc":
        # copies and own lines are records of the same plugin: one SyncMap, the NPC mod's entries kept
        own_syncmap_lines = syncmap_lines + own_syncmap_lines
        syncmap_lines = []
    if own_syncmap_lines and args.npc_syncmap is None:
        print(f"ASSETS_NOTE no npc_syncmap set or found beside npc_plugin: ours is the only SyncMap for "
              f"{the_plan['npc_plugin']}. Fine if the NPC's mod has none; if it ships Data\\SyncMap\\"
              f"{Path(the_plan['npc_plugin']).stem}.ini elsewhere, set npc_syncmap so its entries are kept",
              flush=True)
    if syncmap_lines:
        syncmap = mod / "Data" / "SyncMap" / (Path(the_plan["output_plugin"]).stem + ".ini")
        write_syncmap(syncmap, syncmap_lines, None, "NPC-only copies of stock dialogue")
        syncmaps.append(syncmap.name)
    if own_syncmap_lines:
        syncmap = mod / "Data" / "SyncMap" / (Path(the_plan["npc_plugin"]).stem + ".ini")
        write_syncmap(syncmap, own_syncmap_lines, args.npc_syncmap,
                      "copies of stock dialogue and the NPC's own lines" if the_plan.get("copies_plugin") == "npc"
                      else "the NPC's own lines")
        syncmaps.append(syncmap.name)
    lines = sum(1 for _ in plan_lines(the_plan))
    mp3s = sum(len(r["mp3"]) if isinstance(r["mp3"], list) else 1 for _, r in plan_lines(the_plan))
    print(f"ASSETS_DONE copies={len(the_plan['copies'])} own={len(own_entries)} events={lines} banks={lines} "
          f"wem={lines} mp3={mp3s} animations={counts['animations']} utoc={utoc.name} voice_pak={voice_pak.name} "
          f"syncmaps={syncmaps}")
    return 0


def file_sha1(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


ASSET_CACHE_VERSION = 1  # raise when what a line's build writes changes: every line is built again


def line_id(entry: dict[str, Any]) -> str:
    return f"{entry.get('kind', 'copy')}:{entry['form_id']}"


def asset_stamp(args: argparse.Namespace, the_plan: dict[str, Any], entry: dict[str, Any],
                ready: dict[str, Path]) -> str:
    """What a line's build depends on: its plan entry, its audio, its lip sync, the plan's names and
    the mod folder its timing files go to."""
    lipsync = args.work_dir / "lipsync"
    parts = {
        "entry": {k: v for k, v in entry.items() if not k.startswith("_")},
        "audio": [file_sha1(ready[r["key"]]) for r in entry["responses"]],
        "lipsync": [file_sha1(lipsync / f"{r['key']}.json") if (lipsync / f"{r['key']}.json").is_file() else None
                    for r in entry["responses"]],
        "plan": {k: the_plan.get(k) for k in ("voice", "voice_folder", "event_folder", "container", "prefix",
                                              "output_plugin", "npc_plugin", "copies_plugin")},
        "template": [str(args.template_event), Path(args.template_event).stat().st_size
                     if args.template_event and Path(args.template_event).is_file() else None],
        "mappings": args.mappings, "mod": str(Path(args.mod_dir).resolve()),
    }
    return hashlib.sha1(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()


def build_face_anim(args: argparse.Namespace, the_plan: dict, response: dict[str, Any], ready_wav: Path,
                    work: Path, staging: Path) -> tuple[str, str] | None:
    """The line's facial animation from <work>/lipsync/<key>.json (the lipsync step), built on the
    stock animation it came from. None when there is none, or it was made for other audio."""
    path = args.work_dir / "lipsync" / f"{response['key']}.json"
    if not path.is_file():
        return None
    data, curves = fa.read_lipsync(path)
    if data.get("audio_sha1") != file_sha1(ready_wav):
        print(f"ANIM_STALE key={response['key']} (the audio changed since lipsync: run lipsync again); "
              f"keeping the stock animation", flush=True)
        return None
    template = Path(data["stock_anim"])
    template_json = work / f"{template.stem}.for_{response['key']}.json"
    uassetgui(args.uassetgui, "tojson", str(template), str(template_json), "VER_UE5_3", args.mappings)
    text = template_json.read_text(encoding="utf-8")
    old_base = template.stem.rsplit("_", 1)[0]
    number = response["n"]
    names = json.loads(text)["NameMap"]
    packages = [n for n in names if n.startswith(FACE_PACKAGE_DIR + "/") and n.endswith("/" + old_base)]
    if len(packages) != 1:
        raise CopyError(f"{template.name}: expected one package name ending /{old_base}, found {packages}")
    face_folder = "/".join(race_asset_name(the_plan["voice_folder"]))
    new_folder = f"{FACE_PACKAGE_DIR}/{the_plan['container']}/{face_folder}"
    new_base = "A_" + response["event_base"][len("Play_"):].lower()
    # FName strings with a number ("<base>_1") first: the borrowed line's response may differ
    text = text.replace(f'"{packages[0]}_', f'"{new_folder}/{new_base}_')
    text = text.replace(f'"{old_base}_', f'"{new_base}_')
    text = re.sub(rf'"({re.escape(new_folder)}/)?{re.escape(new_base)}_\d+"',
                  lambda m: f'"{m.group(1) or ""}{new_base}_{number}"', text)
    text = text.replace(f'"{packages[0]}"', f'"{new_folder}/{new_base}"').replace(f'"{old_base}"', f'"{new_base}"')
    if old_base in text:
        raise CopyError(f"{template.name}: the name {old_base} is left after renaming")
    asset = json.loads(text)
    add_export_names(asset, [c.name for c in curves])
    index = {n: i for i, n in enumerate(asset["NameMap"])}
    export = asset["Exports"][0]
    export["Extras"] = base64.b64encode(fa.rebuild(base64.b64decode(export["Extras"]), curves, index)).decode()
    seconds = max((c.times[-1] for c in curves if c.times), default=0.0)
    lengths = [prop for prop in export["Data"] if prop["Name"] == "SequenceLength"]
    if len(lengths) != 1:
        raise CopyError(f"{template.name}: no SequenceLength property")
    lengths[0]["Value"] = seconds
    out_json = work / f"{new_base}_{number}.json"
    out_json.write_text(json.dumps(asset), encoding="utf-8")
    dest = staging / FACE_DIR / the_plan["container"] / face_folder / f"{new_base}_{number}.uasset"
    dest.parent.mkdir(parents=True, exist_ok=True)
    uassetgui(args.uassetgui, "fromjson", str(out_json), str(dest), args.mappings)
    print(f"ANIM_OK key={response['key']} method={data.get('method')} curves={len(curves)} seconds={seconds:.2f} "
          f"asset={new_base}_{number} from={template.stem}", flush=True)
    return f"{new_folder}/{new_base}_{number}", f"{new_base}_{number}"


ANIM_KEY = re.compile(r"_([0-9a-f]{8})_(\d+)$", re.I)


def stock_face_anims(args: argparse.Namespace, the_plan: dict) -> dict[tuple[int, int], Path]:
    """The voice's stock facial animations, (INFO, response) -> legacy .uasset, extracted once
    into <work>/face. Only the plain voice's (not altvoice or beggar)."""
    race, sex = race_asset_name(the_plan["voice_folder"])
    face = args.work_dir / "face"
    legacy = face / "stock_legacy"
    marker = face / f"extracted_{race}_{sex}.txt".lower()
    if not marker.is_file():
        result = subprocess.run([str(args.retoc), "to-legacy", "--no-shaders", "--no-script-objects", "-f",
                                 f"{race}/{sex}/A_", str(args.game_paks), str(legacy)], capture_output=True, text=True)
        if result.returncode:
            raise CopyError(f"retoc to-legacy (facial animations): {result.stderr.strip()}")
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(result.stdout + result.stderr, encoding="utf-8")
    found = {}
    for path in (legacy / FACE_DIR).rglob("*.uasset") if (legacy / FACE_DIR).is_dir() else []:
        if path.parent.name.lower() != sex.lower() or path.parent.parent.name.lower() != race.lower():
            continue
        match = ANIM_KEY.search(path.stem)
        if match:
            found[(int(match.group(1), 16), int(match.group(2)))] = path
    return found


def anim_lengths(anims: dict[tuple[int, int], Path], cache: Path) -> dict[tuple[int, int], float]:
    """Each stock animation's length, cached by file name."""
    known = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else {}
    lengths = {}
    for key, path in anims.items():
        if path.stem not in known:
            known[path.stem] = fa.read(path).length
        lengths[key] = known[path.stem]
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(known), encoding="utf-8")
    return lengths


def lipsync(args: argparse.Namespace) -> int:
    """Run with a Python that has numpy. Writes <work>/lipsync/<file_key>.json for the lines that
    need a new animation; `assets` builds them."""
    if not tp.ensure_numpy_path():
        cosy = tp.find_cosyvoice(args.cosyvoice_root)
        if cosy["python"] and Path(cosy["python"]).is_file() and \
                Path(sys.executable).resolve() != Path(cosy["python"]).resolve():
            return rerun_with(Path(cosy["python"]), args.argv, "numpy")
        raise CopyError("lipsync needs numpy: run tools\\setup_tools.py (it installs numpy for this Python)")
    try:
        import lipsync as ls
    except ImportError as exc:
        raise CopyError(f"lipsync needs numpy ({exc}): run tools\\setup_tools.py") from exc
    the_plan = json.loads(args.plan.read_text(encoding="utf-8"))
    ready = prepare_audio(args, the_plan)
    anims = stock_face_anims(args, the_plan)
    stock_dir = args.work_dir / "stock"
    out_dir = args.work_dir / "lipsync"
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"LIPSYNC_STOCK animations={len(anims)} voice={the_plan['voice_folder']}", flush=True)
    lengths = anim_lengths(anims, args.work_dir / "face" / "lengths.json")
    needs_model = bool(the_plan.get("own")) or any(stock_line_of(e, r) not in anims for e, r in plan_lines(the_plan))
    model = None
    if needs_model:
        # training set: this voice's stock lines that have both a recording and an animation
        banks = svr.pak_banks(game_pak_list(args), the_plan["voice"])
        keys = sorted(k for k in anims if k in banks)
        missing = [k for k in keys if not (stock_dir / f"{k[0]:08X}_{k[1]}.wav").is_file()]
        if missing:
            print(f"LIPSYNC_FETCH recordings={len(missing)} (training set, once)", flush=True)
            stock_dir.mkdir(parents=True, exist_ok=True)
            fetch_args = argparse.Namespace(repak=args.repak, pak=args.pak, vgmstream=args.vgmstream, ffmpeg=args.ffmpeg)
            svr.fetch_clips(missing, banks, fetch_args, args.work_dir / "extract", stock_dir)
        pairs = [(stock_dir / f"{k[0]:08X}_{k[1]}.wav", anims[k]) for k in keys
                 if (stock_dir / f"{k[0]:08X}_{k[1]}.wav").is_file()]
        model = ls.load_or_train(pairs, out_dir / f"model_{the_plan['voice']}.npz", args.retrain,
                                 log=lambda m: print(m, flush=True))
    counts = {"generated": 0, "retimed": 0, "stock": 0, "kept": 0}
    # each line's inputs when it was done (audio, stock animation, model): a stopped or repeated run
    # keeps the lines whose inputs are unchanged
    cache_path = out_dir / "cache.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.is_file() else {}
    if cache:
        print(f"LIPSYNC_RESUME cached_lines={len(cache)} (lines whose audio and stock animation are unchanged "
              f"are kept; --retrain does them all again)", flush=True)
    if args.retrain:
        cache = {}
    fresh = 0
    progress = Progress("lipsync", sum(1 for _ in plan_lines(the_plan)), "lines' mouth movement")
    for entry, response in plan_lines(the_plan):
        progress.step()
        key, kind = response["key"], entry.get("kind", "copy")
        stock_key = stock_line_of(entry, response)
        dest = out_dir / f"{key}.json"
        wav = ready[key]
        anim_path = anims.get(stock_key)
        reason = "own_line" if kind == "own" else ""
        if anim_path is None:
            # the stock line has no animation for this voice (no lip movement in the base game):
            # the mouth from the model, the rest of the face from the stock animation closest in length
            samples, rate = ls.read_wav(wav)
            seconds = len(samples) / rate
            anim_path = anims[min(lengths, key=lambda k: (abs(lengths[k] - seconds), k))]
            reason = "no_stock_animation"
        info = {"key": key, "kind": kind, "stock_anim": str(anim_path), "audio_sha1": file_sha1(wav)}
        stamp = {"v": 1, "audio_sha1": info["audio_sha1"], "stock_anim": info["stock_anim"],
                 "model": model.meta.get("training_key") if (reason and model is not None) else None}
        old = cache.get(key)
        if old and {k: old.get(k) for k in stamp} == stamp and (old.get("method") == "stock" or dest.is_file()):
            counts[old["method"]] += 1
            counts["kept"] += 1
            continue
        if fresh and fresh % 20 == 0:
            svr.save_json(cache_path, cache)
        fresh += 1
        stock_anim = fa.read(anim_path)
        if reason:
            names, frames, seconds = ls.own_line_frames(model, wav, stock_anim)
            ls.write_line(dest, {**info, "method": "generated", "why": reason}, names, frames, seconds)
            counts["generated"] += 1
            cache[key] = {**stamp, "method": "generated"}
            print(f"LIPSYNC_OK key={key} kind={kind} method=generated why={reason} seconds={seconds:.2f} "
                  f"face_from={anim_path.stem}", flush=True)
            continue
        stock_wav = stock_dir / f"{stock_key[0]:08X}_{stock_key[1]}.wav"
        warp, stats = ls.retime(stock_wav, wav, stock_anim)
        details = " ".join(f"{k}={v}" for k, v in stats.items())
        if warp is None:
            dest.unlink(missing_ok=True)
            counts["stock"] += 1
            cache[key] = {**stamp, "method": "stock"}
            print(f"LIPSYNC_OK key={key} kind=copy method=stock {details}", flush=True)
            continue
        frames = ls.sample_curves(stock_anim, stock_anim.names, len(warp), warp)
        ls.write_line(dest, {**info, "method": "retimed", **stats}, stock_anim.names, frames, stats["new_s"])
        counts["retimed"] += 1
        cache[key] = {**stamp, "method": "retimed"}
        print(f"LIPSYNC_OK key={key} kind=copy method=retimed {details}", flush=True)
    svr.save_json(cache_path, {k: v for k, v in cache.items() if k in {r["key"] for _, r in plan_lines(the_plan)}})
    print(f"LIPSYNC_DONE generated={counts['generated']} retimed={counts['retimed']} stock={counts['stock']} "
          f"kept={counts['kept']} out={out_dir}")
    return 0


def write_syncmap(path: Path, lines: list[str], base: Path | None, what: str) -> None:
    """Write a SyncMap ini. With `base` (the NPC mod's own SyncMap for its plugin, which this file
    replaces in the load order), every entry of it is kept except the lines we map."""
    ours = {line.split("=", 1)[0].upper() for line in lines}
    kept: list[str] = []
    if base is not None:
        for raw in base.read_text(encoding="utf-8-sig").splitlines():
            text = raw.strip()
            if text.lower() == "[meshes]" or (text and not text.startswith(";") and "=" in text
                                              and text.split("=", 1)[0].strip().upper() in ours):
                continue
            kept.append(raw.rstrip())
        while kept and not kept[-1]:
            kept.pop()
        while kept and not kept[0]:
            kept.pop(0)
    body = ["[Meshes]", ""] + ([*kept, ""] if kept else []) + [f"; Voice mappings (npc_voice.py): {what}", *lines]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(body) + "\n", encoding="utf-8")


def build(args: argparse.Namespace) -> int:
    return build_esp(args) or assets(args)


# ======================================================================== main

TEMPLATE_EVENT = TOOLS / "templates" / "Play_npcvoice_template_1.uasset"

# With a project file, these are in its folder unless the project names them. The built mod goes in
# output, unless the project sets build_to folder (then mod_dir, e.g. a folder in MO2's mods).
PROJECT_FOLDERS = {"plan": "voice-plan.json", "work_dir": "work", "audio_dir": "recordings", "takes_dir": "takes",
                   "mod_dir": "output"}
BUILD_TO = ["project", "folder"]

# What each command needs, after the command line, the project file and --game-dir are merged.
REQUIRED = {
    "plan": ["plan", "esm", "npc_plugin", "npc", "output_plugin", "prefix", "container"],
    "esp": ["plan", "esm"],
    "audio": ["plan", "work_dir", "esm", "pak", "repak", "vgmstream", "ffmpeg"],
    "vc": ["plan", "work_dir", "cosyvoice_root", "model_dir", "convert_to"],
    "tts": ["plan", "work_dir", "cosyvoice_root", "model_dir", "convert_to"],
    "generate": ["plan", "work_dir", "cosyvoice_root", "model_dir", "ffmpeg"],
    "lipsync": ["plan", "work_dir", "audio_dir", "game_paks", "pak", "retoc", "repak", "vgmstream", "ffmpeg"],
    "check": ["plan", "audio_dir"],
    "spoken": ["plan"],
    "script": ["plan"],
    "sample": ["plan", "work_dir", "cosyvoice_root", "model_dir"],
    "assets": ["plan", "work_dir", "audio_dir", "mod_dir", "game_paks", "pak", "uassetgui", "retoc", "repak",
               "ffmpeg"],
}
REQUIRED["build"] = sorted(set(REQUIRED["esp"]) | set(REQUIRED["assets"]))


def build_parser() -> tuple[argparse.ArgumentParser, dict[str, argparse.ArgumentParser]]:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    subs: dict[str, argparse.ArgumentParser] = {}

    def command(name: str, text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=text, description=text)
        sub.add_argument("--project", type=Path, help="JSON settings file; command-line options win over it")
        sub.add_argument("--plan", type=Path, help="the plan file (plan writes it, the others read it)")
        subs[name] = sub
        return sub

    def game(sub: argparse.ArgumentParser, *names: str) -> None:
        sub.add_argument("--game-dir", type=Path, help="Oblivion Remastered install folder (fills --esm/--pak/"
                                                         "--game-paks)")
        helps = {"esm": "Oblivion.esm", "pak": "OblivionRemastered-Windows.pak", "game-paks": "the game's Paks folder"}
        for name in names:
            sub.add_argument(f"--{name}", type=Path, help=helps[name])

    def tools(sub: argparse.ArgumentParser, *names: str) -> None:
        for name in names:
            sub.add_argument(f"--{name}", type=Path, help=f"path to {name}")

    def build_to(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--build-to", choices=BUILD_TO, default="project",
                         help="with a project file: project (default) = build into <project>/output; folder = "
                              "into mod_dir, e.g. a folder in MO2's mods (a project naming mod_dir without "
                              "build_to also builds there)")

    def esp_args(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--esp", "--out", dest="esp", type=Path,
                         help="plugin to write (default: <mod-dir>/Data/<output plugin>)")

    def source_args(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--target-voice", choices=TARGET_VOICES, default=TARGET_VOICES[0],
                         help="the voice the lines are made in: clip (default) = the --convert-to voice clip; "
                              "stock = the NPC's stock voice: nothing is converted (Modded Dialogue and Game "
                              "Dialogue set to speak are said by the stock voice, Game Dialogue set to convert "
                              "keeps the game's recording)")
        sub.add_argument("--copies-audio", choices=AUDIO_SOURCES["copy"], default="record",
                         help="the copies' audio: record (your files), convert (CosyVoice: --copies-source "
                              "turned into the target voice) or speak (CosyVoice: the target voice says the words)")
        sub.add_argument("--copies-source", choices=CONVERT_SOURCES["copy"], default=CONVERT_SOURCES["copy"][0],
                         help="what convert turns into the target voice for the copies: stock (default) = the "
                              "game's recording; yours = your take or recording of the line, else the game's "
                              "recording; stockvoice = the stock voice says the words anew")
        sub.add_argument("--own-audio", choices=AUDIO_SOURCES["own"], default="record",
                         help="the own lines' audio: record, speak (the target voice says the words) or convert "
                              "(--own-source turned into the target voice)")
        sub.add_argument("--own-source", choices=CONVERT_SOURCES["own"], default=CONVERT_SOURCES["own"][0],
                         help="what convert turns into the target voice for the own lines: stockvoice (default) "
                              "= the stock voice says them, acted like their template; voice = --source-voice "
                              "says them; yours = your take or recording of the line")
        sub.add_argument("--source-voice", type=Path,
                         help="own-source voice: the voice clip that says the own lines before they are converted")
        sub.add_argument("--recordings", choices=RECORDINGS_USE, default="ignore",
                         help="a line set to convert or speak that has a recording in audio_dir: ignore "
                              "(default) = not used, the line is generated (the recording is a sample to "
                              "pick); as_is = its recording, as it is; convert = its recording converted "
                              "into the target voice")
        sub.add_argument("--takes-dir", type=Path, nargs="+", help="your takes to convert (<file_key>.<ext>)")

    def asset_args(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--work-dir", type=Path, help="scratch folder (stock clips, caches, staging)")
        sub.add_argument("--audio-dir", type=Path, nargs="+",
                         help="your audio, one file per line named <file_key>.<ext>, in one folder or several")
        sub.add_argument("--mod-dir", type=Path, help="the mod's folder in MO2 layout (Data, Paks)")
        build_to(sub)
        sub.add_argument("--pak-folder", default="", help="subfolder of Paks/~mods for the paks (default none)")
        sub.add_argument("--loudness", choices=["stock", "none"], default="stock",
                         help="stock: match each line to its stock recording (needs the audio step); none: as is")
        sub.add_argument("--template-event", type=Path, default=TEMPLATE_EVENT,
                         help="legacy .uasset of a working voice event (default: the one shipped in templates/)")
        sub.add_argument("--stock-bank-dir", type=Path, help="stock banks by pak path (default <work-dir>/extract)")
        sub.add_argument("--mappings", default="OblivionRemastered", help="UAssetGUI mappings name")
        sub.add_argument("--jobs", type=int, default=4, help="lines built at once (default 4)")
        sub.add_argument("--npc-syncmap", type=Path,
                         help="the NPC mod's own SyncMap for its plugin, merged into ours (own lines, and copies "
                              "with copies_plugin npc)")
        sub.add_argument("--npc-plugin", type=Path, help="the NPC mod's original plugin (read only)")
        game(sub, "esm", "pak", "game-paks")
        tools(sub, "uassetgui", "retoc", "repak", "ffmpeg")

    p = command("plan", "choose the stock lines the NPC can say; assign form ids, files and names")
    game(p, "esm", "pak")
    p.add_argument("--npc-plugin", type=Path, help="the plugin that defines the NPC")
    p.add_argument("--npc", help="the NPC: its editor id, e.g. StellaCastenier, or its form id in npc_plugin "
                                 "(the last 6 digits, e.g. 000ED3)")
    p.add_argument("--masters", nargs="+", help="output plugin masters, in order (default: Oblivion.esm, then the "
                                                "NPC's plugin)")
    p.add_argument("--copies-plugin", choices=COPIES_PLUGIN, default="new",
                   help="where the copies of stock lines go: new = an add-on plugin (--output-plugin); npc = a copy "
                        "of the NPC mod's plugin with them added, which replaces it (a modded NPC only)")
    p.add_argument("--output-plugin", help="file name of the add-on plugin, e.g. 'My NPC Voice.esp' "
                                           "(copies_plugin new)")
    p.add_argument("--prefix", help="editor-id/asset prefix, e.g. MyNpcVO")
    p.add_argument("--voice", help="the stock voice, e.g. breton_f, dark_elf_m (default: the NPC's)")
    p.add_argument("--voice-folder", help="its voice files' folder, e.g. Breton/F, Dark Elf/M (default: the NPC's)")
    p.add_argument("--event-folder", help="its event folder, e.g. breton/f, dark_elf/m (default: the NPC's)")
    p.add_argument("--container", help="pak name without _P, e.g. MyNpcVoice")
    p.add_argument("--pak-list", type=Path, help="'repak list' of the game pak (default: made and cached in "
                                                  "--work-dir from --pak and --repak)")
    p.add_argument("--work-dir", type=Path)
    tools(p, "repak")
    p.add_argument("--topics", nargs="*", help="copy these topics (editor ids)")
    p.add_argument("--dial-types", nargs="*", choices=DIAL_TYPES,
                   help="copy topics of these dialogue types; with --topics, a topic in either is copied")
    p.add_argument("--quests", nargs="*", help="only copy lines from these source quests")
    p.add_argument("--own-lines", action="store_true",
                   help="also voice the NPC plugin's own lines (its new INFOs the NPC can say)")
    p.add_argument("--own-quests", nargs="*", help="only own lines from these quests (editor ids)")
    p.add_argument("--no-copies", action="store_true", help="no copies of stock lines (own lines only)")
    p.add_argument("--start-id", type=lambda v: int(v, 16), default=0x800)
    p.add_argument("--fresh-ids", action="store_true",
                   help="ignore an existing plan (new form ids; breaks saves that used the old ones)")
    p.add_argument("--warn-priorities", type=int, nargs="*", default=[],
                   help="warn when a copy quest lands on one of these priorities (e.g. the NPC's own quest)")

    command("spoken", "the words each line is said with: its text without stage directions (a laugh or a "
                      "breath for CosyVoice where one stood); keeps the Lines page's edits")

    s = command("script", "export every line's text and spoken words to a CSV, or import an edited one's "
                          "spoken column (the text column is the subtitle, from the plugins: not read back)")
    s.add_argument("--export", dest="export_to", type=Path, help="write the script to this CSV file")
    s.add_argument("--import", dest="import_from", type=Path, help="read an edited script's spoken column")
    s.add_argument("--dry-run", action="store_true", help="with --import: say what would change, change nothing")

    e = command("esp", "write the add-on plugin from the plan (copies_plugin npc: the NPC's plugin with the "
                       "copies added)")
    game(e, "esm")
    esp_args(e)
    e.add_argument("--mod-dir", type=Path)
    build_to(e)
    e.add_argument("--npc-plugin", type=Path, help="the NPC mod's original plugin (copies_plugin npc)")

    a = command("audio", "fetch and decode each copied line's stock recording (for loudness, lengths, and vc)")
    a.add_argument("--work-dir", type=Path)
    game(a, "esm", "pak")
    tools(a, "repak", "vgmstream", "ffmpeg")

    v = command("vc", "optional: convert the stock recordings to a target voice with CosyVoice 3")
    v.add_argument("--work-dir", type=Path)
    v.add_argument("--cosyvoice-root", type=Path)
    v.add_argument("--model-dir", type=Path)
    v.add_argument("--convert-to", type=Path, help="a recording of the target voice")
    v.add_argument("--force", action="store_true")

    t = command("tts", "optional: speak the NPC's own lines with CosyVoice 3, styled on stock lines")
    t.add_argument("--work-dir", type=Path)
    t.add_argument("--cosyvoice-root", type=Path)
    t.add_argument("--model-dir", type=Path)
    t.add_argument("--convert-to", type=Path, help="a recording of the target voice")
    t.add_argument("--force", action="store_true")

    gen = command("generate", "optional: make the audio with CosyVoice 3 (convert or speak), as --copies-audio "
                              "and --own-audio say; lines with a recording are left alone")
    gen.add_argument("--work-dir", type=Path)
    gen.add_argument("--audio-dir", type=Path, nargs="+")
    source_args(gen)
    gen.add_argument("--cosyvoice-root", type=Path)
    gen.add_argument("--model-dir", type=Path)
    gen.add_argument("--convert-to", type=Path, help="a recording of the target voice")
    gen.add_argument("--keys", nargs="+", help="only these lines (file keys)")
    gen.add_argument("--force", action="store_true", help="make lines again that were already made")
    gen.add_argument("--remake-other-voice", action="store_true",
                     help="make again the lines made in a voice clip other than --convert-to (kept otherwise)")
    gen.add_argument("--audition", action="store_true",
                     help="make the --keys lines in the --convert-to voice into <work-dir>/audition/<clip name>/, "
                          "to listen to (even lines set to record); the build never uses them")
    tools(gen, "ffmpeg")

    smp = command("sample", "optional: speak --keys lines as samples to choose from (the Lines page): in the "
                            "stock voice, or in a voice clip's voice; then choose one and convert it")
    smp.add_argument("--work-dir", type=Path)
    smp.add_argument("--cosyvoice-root", type=Path)
    smp.add_argument("--model-dir", type=Path)
    smp.add_argument("--keys", nargs="+", help="the lines (file keys)")
    smp.add_argument("--source", choices=["stockvoice", "voice"], default="stockvoice",
                     help="stockvoice: the stock voice says it (copied from the line's stock reference); voice: "
                          "spoken straight in --voice-clip's voice")
    smp.add_argument("--voice-clip", type=Path, help="the voice to speak in, for --source voice")

    ls_cmd = command("lipsync", "optional (needs numpy): mouth movement for the new audio; then run assets")
    asset_args(ls_cmd)
    source_args(ls_cmd)
    tools(ls_cmd, "vgmstream")
    ls_cmd.add_argument("--cosyvoice-root", type=Path, help="(its Python is used when this one has no numpy)")
    ls_cmd.add_argument("--retrain", action="store_true", help="train the mouth model again")

    c = command("check", "list missing, duplicate and unmatched audio files, and lines far from stock length")
    c.add_argument("--audio-dir", type=Path, nargs="+")
    c.add_argument("--work-dir", type=Path)
    source_args(c)
    tools(c, "ffmpeg")

    s = command("assets", "build everything the game needs from your audio (paks, SyncMap, MP3s)")
    asset_args(s)
    source_args(s)

    b = command("build", "esp then assets")
    asset_args(b)
    source_args(b)
    esp_args(b)
    return parser, subs


def load_project(path: Path, report: bool = False) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise CopyError(f"{path}: the project file must be a JSON object")
    project = {k.replace("-", "_"): v for k, v in data.items() if not k.startswith("_")}
    if project.get("recordings") in RECORDINGS_OLD:
        project["recordings"] = RECORDINGS_OLD[project["recordings"]]
    migrated = migrate_audio(project)
    if migrated != project and report:
        print("PROJECT_AUDIO_MIGRATED " + " ".join(f"{k}={migrated[k]}" for k in sorted(migrated)
                                                    if migrated[k] != project.get(k))
              + " (a project from before convert had a source: read as it was made)", flush=True)
    if migrated.get("target_voice") == "stock" and not migrated.get("no_copies"):
        # the stock voice as target: the game's lines would stay as they are, so none are copied (the user, 2026-12-30)
        migrated["no_copies"] = True
        if report:
            print("PROJECT_NO_COPIES target_voice=stock (the game's lines would be unchanged: none are copied)",
                  flush=True)
    return migrated


def project_folders(base: Path) -> dict[str, Path]:
    """Where a project keeps its files when it doesn't name them: in the project file's folder."""
    return {name: (base / place).resolve() for name, place in PROJECT_FOLDERS.items()}


def apply_project(subs: dict[str, argparse.ArgumentParser], project: dict[str, Any], base: Path) -> None:
    """Make the project file's settings the defaults of every command that has them. Relative paths
    are relative to the project file. The plan and the folders the project doesn't name are in its
    folder (PROJECT_FOLDERS)."""
    known = set()
    implicit = project_folders(base)
    for sub in subs.values():
        dests = {action.dest for action in sub._actions}
        defaults: dict[str, Any] = {name: path for name, path in implicit.items()
                                    if name in dests and name not in project}
        if "audio_dir" in defaults:
            defaults["audio_dir_implicit"] = defaults["audio_dir"]
        # mod_dir is only used with build_to folder (or named without build_to, as before build_to)
        build_to = project.get("build_to", "folder" if project.get("mod_dir") else "project")
        if "mod_dir" in dests and build_to == "folder" and not project.get("mod_dir"):
            defaults.pop("mod_dir", None)  # build_to folder needs mod_dir: the command says it's missing
        for action in sub._actions:
            if action.dest not in project:
                continue
            known.add(action.dest)
            value = project[action.dest]
            if action.type is Path:
                resolve = lambda v: Path(v) if Path(v).is_absolute() else (base / v).resolve()  # noqa: E731
                value = [resolve(v) for v in value] if isinstance(value, list) else resolve(value)
            elif isinstance(value, str) and callable(action.type) and action.type is not str:
                value = action.type(value)
            if action.choices:
                for item in value if isinstance(value, list) else [value]:
                    if item not in action.choices:
                        raise CopyError(f"{action.dest}: {item!r} is not one of "
                                        f"{', '.join(map(str, action.choices))}")
            defaults[action.dest] = value
        if "mod_dir" in dests and build_to == "project":
            defaults["mod_dir"] = implicit["mod_dir"]
        sub.set_defaults(**defaults)
    unknown = sorted(set(project) - known)
    if unknown:
        raise CopyError(f"unknown project settings: {unknown}")


def fill_game_paths(args: argparse.Namespace) -> None:
    game_dir = getattr(args, "game_dir", None)
    wants = [n for n in ("esm", "pak", "game_paks") if hasattr(args, n) and getattr(args, n) is None]
    if not game_dir and wants:
        game_dir, where = tp.find_game_dir()
        if game_dir:
            print(f"TOOLS_DETECTED game_dir={game_dir} ({where})", flush=True)
    if not game_dir:
        return
    content = game_dir / "OblivionRemastered" / "Content"
    derived = {"esm": content / "Dev" / "ObvData" / "Data" / "Oblivion.esm", "game_paks": content / "Paks",
               "pak": tp.game_pak(game_dir)}
    for name, path in derived.items():
        if hasattr(args, name) and getattr(args, name) is None:
            setattr(args, name, path)


def npc_syncmap_beside(npc_plugin: Path) -> Path | None:
    """The NPC mod's own SyncMap where it usually is: SyncMap/<plugin stem>.ini in the plugin's Data folder."""
    candidate = npc_plugin.parent / "SyncMap" / f"{npc_plugin.stem}.ini"
    return candidate if candidate.is_file() else None


def fill_detected(args: argparse.Namespace) -> None:
    """Programs and CosyVoice the settings don't name, from tool_paths' search."""
    found = []
    for setting in tp.PROGRAMS:
        if hasattr(args, setting) and getattr(args, setting) is None:
            path, where = tp.find_program(setting)
            if path:
                setattr(args, setting, path)
                found.append(f"{setting}={path}")
    if hasattr(args, "cosyvoice_root") and args.cosyvoice_root is None:
        cosy = tp.find_cosyvoice(None, getattr(args, "model_dir", None))
        if cosy["root"]:
            args.cosyvoice_root = cosy["root"]
            found.append(f"cosyvoice_root={cosy['root']}")
            if hasattr(args, "model_dir") and args.model_dir is None:
                args.model_dir = cosy["model"]
    if getattr(args, "npc_syncmap", "unset") is None and getattr(args, "npc_plugin", None):
        beside = npc_syncmap_beside(args.npc_plugin)
        if beside:
            args.npc_syncmap = beside
            found.append(f"npc_syncmap={beside}")
    if found:
        print("TOOLS_DETECTED " + " ".join(found), flush=True)
    if hasattr(args, "audio_dir"):
        # with every line generated, no recordings folder is needed
        # (the project's own recordings folder, when it was never made, counts as none)
        unset = args.audio_dir in (None, []) or (
            args.audio_dir == getattr(args, "audio_dir_implicit", None) and not args.audio_dir.is_dir())
        if unset and (generated_dirs(args) or stock_target(args)) and \
                "record" not in (line_audio_mode(args, "copy"), line_audio_mode(args, "own")):
            args.audio_dir = []
            args.audio_dir_optional = True


def main(argv: list[str] | None = None) -> int:
    tp.use_local_caches()  # CosyVoice's downloads (ModelScope, Hugging Face, torch) stay in the tool's folder
    parser, subs = build_parser()
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--project", type=Path)
    known, _ = pre.parse_known_args(argv)
    try:
        if known.project:
            apply_project(subs, load_project(known.project, report=True), known.project.resolve().parent)
    except (OSError, ValueError, CopyError) as exc:
        print(f"npc_voice: error: project file: {exc}", file=sys.stderr)
        return 2
    args = parser.parse_args(argv)
    if getattr(args, "target_voice", None) == "stock" and hasattr(args, "no_copies"):
        args.no_copies = True  # (as load_project does for a project file)
    args.argv = list(sys.argv[1:] if argv is None else argv)
    fill_game_paths(args)
    fill_detected(args)
    if getattr(args, "stock_bank_dir", "unset") is None and getattr(args, "work_dir", None):
        args.stock_bank_dir = args.work_dir / "extract"
    from_npc_plugin = {"output_plugin"} if getattr(args, "copies_plugin", "new") == "npc" else set()
    missing = [name for name in REQUIRED[args.command] if getattr(args, name, None) in (None, [], "")
               and not (name == "audio_dir" and getattr(args, "audio_dir_optional", False))
               and name not in from_npc_plugin]
    if missing:
        subs[args.command].error("missing " + ", ".join("--" + m.replace("_", "-") for m in missing)
                                 + " (on the command line or in the project file)")
    handlers = {"plan": plan, "spoken": spoken, "script": script, "sample": make_samples, "esp": build_esp, "audio": audio, "vc": vc, "tts": tts, "generate": generate,
                "lipsync": lipsync,
                "check": check, "assets": assets, "build": build}
    try:
        return handlers[args.command](args)
    except (OSError, CopyError, svr.RefError, cd.DialogueError, RuntimeError) as exc:
        print(f"npc_voice: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
