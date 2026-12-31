#!/usr/bin/env python3
"""A web page for npc_voice.py: set up the tools, edit a project, run the steps, listen to and
supply each line's audio.

  python -I tools\\npc_voice_ui.py [--port 8765] [--no-browser]

It takes no files: projects are opened or made in the page. It serves http://127.0.0.1:<port>/
on this PC only, and opens it in the browser. The page talks
to this server with a key made at start (in the address it opens), so other web pages can't.
Every step runs tools\\npc_voice.py (or setup_tools.py) as a separate process; its output is
shown live and kept in <work_dir>\\logs\\<command>.log. The server logs UI_* lines to its console.
Standard library only.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import string
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import npc_voice as nv  # noqa: E402
import tool_paths as tp  # noqa: E402

PAGE = TOOLS / "ui" / "index.html"
STATE_FILE = tp.SETTINGS / "ui.json"  # in the tool's folder: it is portable
OLD_STATE_FILE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "npc_voice" / "ui.json"  # read once, never written
COMMANDS = ["plan", "spoken", "audio", "generate", "check", "lipsync", "build", "esp", "assets", "audition", "sample"]
# audition is generate --audition (one line in a voice clip, to listen to), logged as audition.log
SETUP_COMMANDS = {"setup": ["--yes", "--no-cosyvoice"], "setup-cosyvoice": ["--yes", "--cosyvoice"]}
MAX_UPLOAD = 200 << 20

# The project page's fields, in groups. Kinds: path (file), dir, dirs (a list of folders), list
# (words), bool, int, choice, text, npc (one of npc_plugin's NPCs). Help is what the guide's settings
# table says. The plan and the folders the tool writes are not here: they are in the project's folder
# (nv.PROJECT_FOLDERS), shown read-only in "Where things go"; masters is worked out from npc_plugin.
FIELDS: list[tuple[str, list[tuple[str, str, str]]]] = [
    ("The NPC", [
        ("npc_plugin", "path", "The NPC mod's .esp (the plugin that defines the NPC and holds their own lines): "
                               "browse to it in the NPC mod's folder, e.g. in MO2's mods\\<NPC mod>. It is only "
                               "read."),
        ("npc", "npc", "The NPC to voice: choose them from the plugin's NPCs (their editor id is saved)."),
        ("copies_plugin", "choice", "Where the copies of stock lines go.\nnew = an add-on plugin "
                                    "of their own (output_plugin), which the player ticks.\nnpc = "
                                    "a copy of the NPC mod's plugin with the copies added, which "
                                    "replaces it (your mod below the NPC mod in MO2; a modded NPC "
                                    "only; shipping it needs the NPC author's permission)."),
        ("output_plugin", "text", "The add-on plugin's file name, by copies_plugin:\nnew = the "
                                  "file name of the add-on plugin the tool writes, e.g. My NPC "
                                  "Voice.esp.\nnpc = the NPC plugin's name is used."),
        ("prefix", "text", "A short unique word naming the copy quests, dialogue assets and events."),
        ("container", "text", "The name of your paks, without _P. Unique in the player's load order."),
        ("npc_syncmap", "path", "With own lines (or copies_plugin npc): the NPC mod's own "
                                "Data\\SyncMap\\<plugin>.ini, if it has one; its entries are kept. Leave empty if "
                                "it has none. Empty, the one beside npc_plugin is used when there is one."),
    ]),
    ("Which lines", [
        ("dial_types", "choices", "Whole dialogue types of stock lines to copy. (Topic is the type of the "
                                  "dialogue menu's topics, not the topics setting below.)"),
        ("topics", "list", "Single stock topics to add when their whole type isn't ticked, by editor id. E.g. "
                           "HELLO GOODBYE INFOGENERAL: Conversation topics, so with Conversation unticked you "
                           "get these three without the NPC chatter. A topic whose type is ticked needs no "
                           "naming here."),
        ("quests", "list", "Only copy stock lines from these quests, e.g. Generic. Empty: all."),
        ("own_lines", "bool", "Also voice the NPC plugin's own lines."),
        ("own_quests", "list", "Only own lines from these quests (editor ids). Empty: all."),
        ("no_copies", "bool", "No stock lines, only own lines (no add-on plugin then)."),
    ]),
    ("Audio: Target voice (used by both)", [
        ("target_voice", "choice", "The voice the lines are made in:\nclip = the voice clip below "
                                   "(convert_to): speak has it say the lines, convert turns its source into "
                                   "it.\nstock = the NPC's stock voice: nothing is converted. Modded Dialogue, "
                                   "and Game Dialogue set to speak, are said by the stock voice (recreated from "
                                   "the stock line each is built on); Game Dialogue set to convert keeps the "
                                   "game's recording."),
        ("convert_to", "path", "One audio file of the voice the NPC should have, e.g. voice\\stella-sample.wav: "
                               "one speaker, about 4-15 s of plain speech, no music, echo or noise (WAV or FLAC "
                               "best). speak has this voice say the lines; convert turns its source into this "
                               "voice. Every generated line takes this voice. Only use a voice you have the "
                               "rights to."),
    ]),
    ("Audio: Game Dialogue (copies of stock lines)", [
        ("copies_audio", "choice", "How Game Dialogue gets its audio:\nconvert = CosyVoice turns a "
                                   "source (copies_source) into the target voice: the same words, "
                                   "timing and acting, a new voice.\nspeak = the target voice says "
                                   "each line's words anew (CosyVoice's text to speech, with the "
                                   "Clean the spoken text step's words): nothing is "
                                   "converted.\nrecord = your own recording of each line (the "
                                   "recordings folder), used as it is."),
        ("copies_source", "choice", "convert's source for Game Dialogue:\nstock = the game's "
                                    "recording of the line.\nyours = your take of the line (the "
                                    "takes folder) or your recording of it (the recordings "
                                    "folder), in any voice; a line with neither uses the game's "
                                    "recording.\nstockvoice = the stock voice says the words anew, "
                                    "acted like the line's own recording (for lines whose words "
                                    "you changed)."),
    ]),
    ("Audio: Modded Dialogue (the NPC's own lines)", [
        ("own_audio", "choice", "How Modded Dialogue gets its audio (these lines have no stock "
                                "recording):\nspeak = the target voice says each line's words "
                                "(CosyVoice's text to speech): nothing is converted.\nconvert = "
                                "CosyVoice turns a source (own_source) into the target "
                                "voice.\nrecord = your own recording of each line (the recordings "
                                "folder), used as it is."),
        ("own_source", "choice", "convert's source for Modded Dialogue:\nstockvoice = the line "
                                 "recreated in the stock voice: CosyVoice copies the voice and "
                                 "acting of the stock line it is built on (its template: \u25b6 "
                                 "template on the Lines page) and has it say this line's "
                                 "words.\nvoice = a source voice (source_voice) says the "
                                 "words.\nyours = your take (the takes folder) or recording (the "
                                 "recordings folder) of the line, in any voice: you act it."),
        ("source_voice", "path", "own_source voice: one audio file of the voice that says the own lines before "
                                 "they are converted into the target voice: one speaker, about 4-15 s of plain "
                                 "speech (WAV or FLAC best). Its acting and timing carry over, its voice doesn't."),
    ]),
    ("Audio: Recordings", [
        ("recordings", "choice", "What a line set to convert or speak does with a recording of "
                                 "its own (your recordings folder; a line set to record always "
                                 "uses its recording as it is):\nignore = not used: the line is "
                                 "generated; the recording is one of its samples on the Lines "
                                 "page, used only if you pick it.\nas_is = the recording is used "
                                 "as it is.\nconvert = the recording is converted into the target "
                                 "voice (your words, timing and acting; generate makes it).\nLines "
                                 "without a recording are generated either way. A sample picked "
                                 "for a line on the Lines page wins over this."),
    ]),
    ("Output", [
        ("build_to", "choice", "Where the build goes:\nproject = the project's output folder (see "
                               "Where things go); copy it into MO2 or zip it on the Release "
                               "page.\nfolder = straight into mod_dir, e.g. a folder in MO2's "
                               "mods, to test without copying (close the game first)."),
        ("mod_dir", "dir", "build_to folder: the folder the build writes (Data, Paks), e.g. MO2's mods\\<NPC> "
                           "Voice. Never the NPC mod's own folder: that one is only read (npc_plugin)."),
    ]),
    ("Advanced: build", [
        ("game_dir", "dir", "The game's install folder. Found by itself for Steam and the Xbox app."),
        ("pak_folder", "text", "Optional: a subfolder inside the built mod's Paks\\~mods for the paks, e.g. "
                               "your Nexus mod id (it moves with the mod folder)."),
        ("loudness", "choice", "stock = match each line to its stock recording's loudness.\nnone = "
                               "keep yours."),
        ("jobs", "int", "Lines built at once (default 4)."),
        ("warn_priorities", "ints", "Warn when a copy quest lands on these quest priorities (your NPC's "
                                    "dialogue quest priority)."),
    ]),
    ("Advanced: programs (empty = found by themselves)", [
        ("ffmpeg", "path", "ffmpeg.exe"), ("vgmstream", "path", "vgmstream-cli.exe"),
        ("repak", "path", "repak.exe"), ("retoc", "path", "retoc.exe"), ("uassetgui", "path", "UAssetGUI.exe"),
        ("cosyvoice_root", "dir", "The CosyVoice folder (with .venv)."),
        ("model_dir", "dir", "The Fun-CosyVoice3-0.5B model folder."),
    ]),
]
PATH_KINDS = {"path", "dir", "dirs"}
NESTED_BOXES = {"Audio"}  # groups titled "<box>: <part>" share one box on the page, a part each

# When a setting is not used, as npc_voice reads them: setting -> [(conditions, reason)]. A rule
# applies when every condition holds (the setting's value, or its default, is one of those listed).
# The page greys such a setting out and says why; its value is kept, for when it is used again.
_NO_COPIES = ({"no_copies": [True]}, "no_copies is on: no stock lines are copied")
_NO_OWN = ({"own_lines": [False]}, "own_lines is off")
_ALL_RECORDED = [({"copies_audio": ["record"], "own_audio": ["record"]}, "every line is recorded: CosyVoice isn't used"),
                 ({"no_copies": [True], "own_audio": ["record"]}, "every line is recorded: CosyVoice isn't used"),
                 ({"own_lines": [False], "copies_audio": ["record"]}, "every line is recorded: CosyVoice isn't used")]
# takes are converted only from a convert set to the source yours (and as samples picked on the Lines page)
_COPIES_NO_TAKES = [{"no_copies": [True]}, {"copies_audio": ["record", "speak"]},
                    {"copies_source": ["stock", "stockvoice"]}]
_OWN_NO_TAKES = [{"own_lines": [False]}, {"own_audio": ["record", "speak"]}, {"own_source": ["stockvoice", "voice"]}]
_STOCK_TARGET = ({"target_voice": ["stock"]}, "target_voice is stock: nothing is converted")
_NO_TAKES = [(dict(c, **o), "no convert has the source yours") for c in _COPIES_NO_TAKES for o in _OWN_NO_TAKES] \
    + [_STOCK_TARGET]
UNUSED: dict[str, list[tuple[dict[str, list[Any]], str]]] = {
    "copies_plugin": [_NO_COPIES],
    "output_plugin": [({"copies_plugin": ["npc"]}, "copies_plugin is npc: the copies go into a copy of the NPC's "
                                                   "plugin, under its name"),
                      ({"no_copies": [True]}, "no_copies is on: no add-on plugin is written")],
    "npc_syncmap": [({"own_lines": [False], "copies_plugin": ["new"]},
                     "only used with own_lines, or copies_plugin npc")],
    "dial_types": [_NO_COPIES], "topics": [_NO_COPIES], "quests": [_NO_COPIES], "copies_audio": [_NO_COPIES],
    "warn_priorities": [_NO_COPIES],
    "own_quests": [_NO_OWN], "own_audio": [_NO_OWN],
    "copies_source": [_NO_COPIES, _STOCK_TARGET, ({"copies_audio": ["record", "speak"]}, "copies_audio isn't convert")],
    "own_source": [_NO_OWN, _STOCK_TARGET, ({"own_audio": ["record", "speak"]}, "own_audio isn't convert")],
    "source_voice": [_NO_OWN, _STOCK_TARGET, ({"own_audio": ["record", "speak"]}, "own_audio isn't convert"),
                     ({"own_source": ["stockvoice", "yours"]}, "own_source isn't voice")],
    "convert_to": _ALL_RECORDED + [_STOCK_TARGET],
    "cosyvoice_root": _ALL_RECORDED, "model_dir": _ALL_RECORDED, "target_voice": _ALL_RECORDED,
    "recordings": _ALL_RECORDED,
    "where:takes_dir": _NO_TAKES,  # "where:<name>": a row of "Where things go", not a field
    "mod_dir": [({"build_to": ["project"]}, "build_to is project: the build goes into the project's output "
                                            "folder")],
}


# Settings other choices fix to one value: setting -> [(conditions, value, reason)], conditions as in
# UNUSED. npc_plugin_file is npc_plugin's file name in lower case. The page sets and locks the value;
# saving sets it too.
FIXED: dict[str, list[tuple[dict[str, list[Any]], Any, str]]] = {
    "no_copies": [({"target_voice": ["stock"]}, True,
                   "target_voice is stock: the game's lines would stay as they are, so none are copied")],
    "copies_plugin": [({"npc_plugin_file": ["oblivion.esm"]}, "new",
                       "a stock NPC: Oblivion.esm is the game's own file and can't be replaced, so the copies go "
                       "in a new plugin")],
}


def rule_value(key: str, settings: dict[str, Any], defaults: dict[str, Any]) -> Any:
    if key == "npc_plugin_file":
        plugin = settings.get("npc_plugin") or ""
        return Path(str(plugin).replace("\\", "/")).name.lower() if plugin else ""
    return settings[key] if settings.get(key) not in (None, "") else defaults.get(key)


def _holds(conditions: dict[str, list[Any]], settings: dict[str, Any], defaults: dict[str, Any]) -> bool:
    return all(rule_value(k, settings, defaults) in allowed for k, allowed in conditions.items())


def unused_reason(name: str, settings: dict[str, Any], defaults: dict[str, Any]) -> str:
    """Why a setting is not used with these settings, or '' (the page does the same in JS)."""
    for conditions, reason in UNUSED.get(name, []):
        if _holds(conditions, settings, defaults):
            return reason
    return ""


def fixed_value(name: str, settings: dict[str, Any], defaults: dict[str, Any]) -> tuple[Any, str] | None:
    """(the value, why) when the other settings fix this one, else None (the page does the same in JS)."""
    for conditions, value, reason in FIXED.get(name, []):
        if _holds(conditions, settings, defaults):
            return value, reason
    return None


def log(line: str) -> None:
    print(line, file=QUIET_REAL[0] or sys.stdout, flush=True)  # past another thread's quiet()


# The page's requests run in threads that share sys.stdout. Two overlapping redirect_stdout()s can
# restore it in the wrong order and leave it on a dropped buffer, losing every later log line (seen:
# the server's UI_ lines stopped after the first requests). So the CLI helpers' chatter is hidden
# one thread at a time, and log() writes to the real stdout meanwhile.
QUIET_LOCK = threading.Lock()
QUIET_REAL: list[Any] = [None]


@contextlib.contextmanager
def quiet():
    with QUIET_LOCK:
        QUIET_REAL[0] = sys.stdout
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                yield
        finally:
            QUIET_REAL[0] = None


# ---------------------------------------------------------------- state

class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.project: Path | None = None
        self.job: dict[str, Any] | None = None
        saved = {}
        for file in (STATE_FILE, OLD_STATE_FILE):  # the old place only until the new one is written
            if file.is_file():
                with contextlib.suppress(OSError, ValueError):
                    saved = json.loads(file.read_text(encoding="utf-8"))
                break
        self.recent: list[str] = [p for p in saved.get("recent", []) if Path(p).is_file()][:10]

    def remember(self, path: Path) -> None:
        self.project = path
        text = str(path)
        self.recent = [text] + [p for p in self.recent if p != text][:9]
        with contextlib.suppress(OSError):
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps({"recent": self.recent}, indent=1), encoding="utf-8")


STATE = State()


def read_project(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("the project file must be a JSON object")
    return data


def page_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """The settings as the page shows them: a project naming mod_dir without build_to builds there
    (npc_voice reads it so), which the page shows as build_to folder."""
    out = nv.migrate_audio(raw)  # a project from before convert had a source: shown as it was made
    if raw.get("mod_dir") and "build_to" not in raw:
        out["build_to"] = "folder"
    return out


def project_args(path: Path, command: str = "assets"):
    """npc_voice's settings for a command of the project, as the command would see them (project
    file, game folder and programs found), without its console output."""
    parser, subs = nv.build_parser()
    nv.apply_project(subs, nv.load_project(path), path.resolve().parent)
    args = parser.parse_args([command])
    with quiet():
        nv.fill_game_paths(args)
        nv.fill_detected(args)
    return args


def logs_dir(path: Path | None) -> Path:
    if path is None:
        return STATE_FILE.parent / "logs"
    try:
        work = project_args(path).work_dir
    except (OSError, ValueError, nv.CopyError, SystemExit):
        work = None
    return (work / "logs") if work else path.resolve().parent / "logs"


# ---------------------------------------------------------------- jobs

def start_job(commands: list[list[str]], names: list[str], project: Path | None) -> dict[str, Any]:
    """Run commands one after the other (stopping at the first that fails), in one job."""
    with STATE.lock:
        if STATE.job and STATE.job["running"]:
            raise RuntimeError(f"'{STATE.job['name']}' is still running")
        job = {"name": " + ".join(names), "commands": names, "lines": [], "running": True, "exit": None,
               "started": time.time(), "process": None, "stopped": False, "current": names[0]}
        STATE.job = job
    folder = logs_dir(project)
    threading.Thread(target=_run_job, args=(job, commands, names, folder), daemon=True).start()
    return job


def _run_job(job: dict[str, Any], commands: list[list[str]], names: list[str], folder: Path) -> None:
    code = 0
    for command, name in zip(commands, names):
        job["current"] = name
        folder.mkdir(parents=True, exist_ok=True)
        log_path = folder / f"{name}.log"
        header = f"UI_JOB_START command={name} at={time.strftime('%Y-%m-%d %H:%M:%S')}"
        log(header)
        job["lines"].append(header)
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                       encoding="utf-8", errors="replace", cwd=str(TOOLS.parent),
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            job["lines"].append(f"UI_JOB_ERROR {exc}")
            code = 1
            break
        job["process"] = process
        with log_path.open("w", encoding="utf-8") as out:
            out.write(header + "\n")
            for line in process.stdout:
                line = line.rstrip("\r\n")
                job["lines"].append(line)
                out.write(line + "\n")
                out.flush()
            code = process.wait()
            end = f"UI_JOB_END command={name} exit={code}" + (" stopped" if job["stopped"] else "")
            out.write(end + "\n")
        job["lines"].append(end)
        log(end)
        if code or job["stopped"]:
            break
    job["exit"] = code
    job["running"] = False
    job["process"] = None


def stop_job() -> bool:
    job = STATE.job
    if not job or not job["running"] or not job["process"]:
        return False
    job["stopped"] = True
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(job["process"].pid)], capture_output=True)
    return True


def tool_command(name: str, project: Path | None, extra: list[str]) -> list[str]:
    python = [sys.executable, "-I", "-u", "-X", "utf8"]
    if name in SETUP_COMMANDS:
        cmd = python + [str(TOOLS / "setup_tools.py"), *SETUP_COMMANDS[name], *extra]
        return cmd + (["--project", str(project)] if project else [])
    if project is None:
        raise ValueError("open a project first")
    command = ["generate", "--audition"] if name == "audition" else [name]
    return python + [str(TOOLS / "npc_voice.py"), *command, "--project", str(project), *extra]


# ---------------------------------------------------------------- lines

def wav_seconds(path: Path) -> float | None:
    """A WAV's length from its header (other formats: None)."""
    if path.suffix.lower() != ".wav":
        return None
    try:
        with path.open("rb") as f:
            head = f.read(12)
            if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return None
            rate = block = None
            while True:
                chunk = f.read(8)
                if len(chunk) < 8:
                    return None
                cid, size = chunk[:4], struct.unpack("<I", chunk[4:])[0]
                if cid == b"fmt ":
                    fmt = f.read(size)
                    rate, block = struct.unpack_from("<I", fmt, 4)[0], struct.unpack_from("<H", fmt, 12)[0]
                elif cid == b"data":
                    return round(size / (rate * block), 3) if rate and block else None
                else:
                    f.seek(size + (size & 1), 1)
    except (OSError, struct.error, ZeroDivisionError):
        return None


def last_log_keys(folder: Path, name: str, pattern: str) -> dict[str, str]:
    """key -> the rest of the last matching line, from a command's log."""
    path = folder / f"{name}.log"
    found = {}
    if path.is_file():
        rx = re.compile(pattern)
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            m = rx.match(line)
            if m:
                found[m.group(1).upper()] = line
    return found


def line_files(path: Path) -> dict[str, Any]:
    """Everything the lines page and the audio/upload calls need about the project's lines."""
    args = project_args(path)
    the_plan = json.loads(args.plan.read_text(encoding="utf-8"))
    lines = list(nv.plan_lines(the_plan))
    keys = {r["key"] for _, r in lines}
    recorded, duplicates, _ = nv.find_inputs(args.audio_dir, keys)
    generated, _, _ = nv.find_inputs([], keys, nv.generated_dirs(args))
    takes = nv.find_takes(args.takes_dir, keys)
    stock = nv.stock_measurements(args.work_dir)
    samples = nv.line_samples(args, the_plan) if args.work_dir else {}
    choices = nv.load_choices(args.plan)
    jobs = {j["key"]: j for j in nv.generation_jobs(the_plan, args, set(recorded), takes, None, choices, samples)} \
        if args.work_dir else {}
    inputs, duplicates_now, _ = nv.line_inputs(args, the_plan)
    if args.work_dir:  # the line's conversion made before conversions were kept as samples: listed as "converted"
        for key in keys:
            have = samples.setdefault(key, {})
            made = [args.work_dir / folder / f"{key}.wav" for folder in sorted(set(nv.GENERATED_FOLDER.values()))]
            made = [f for f in made if f.is_file() and not any(same_file(f, s) for s in have.values())]
            if made:
                have["converted"] = inputs[key] if inputs.get(key) in made else max(made, key=lambda f: f.stat().st_mtime)
    return {"args": args, "lines": lines, "recorded": recorded, "duplicates": set(duplicates_now),
            "generated": generated, "takes": takes, "stock": stock, "auditions": auditions(args.work_dir),
            "spoken": nv.spoken_entries(the_plan, nv.load_spoken(args.plan)), "samples": samples,
            "choices": choices, "jobs": jobs, "inputs": inputs}


SAMPLE_ORDER = ["stock", "recording", "take", "stockvoice", "voice", "audition", "rec", "upload", "clean", "conv",
                "converted"]
# never the game's recording or your takes; a recording in your recordings folder is moved aside, not deleted
SAMPLE_DELETABLE = {"stockvoice", "voice", "audition", "rec", "upload", "conv", "converted", "recording", "clean"}


def sample_kind(name: str) -> str:
    return name if name in ("stock", "recording", "take", "stockvoice", "converted") else name.split("-", 1)[0]


def same_file(a: Path | None, b: Path | None) -> bool:
    try:
        return bool(a and b) and os.path.samefile(a, b)
    except OSError:
        return False


def samples_report(have: dict[str, Path], line_file: Path | None, made: dict[str, str] | None) -> list[dict[str, Any]]:
    """A line's samples for the page: in_use (the line's audio is this file), from/into (a conversion's
    sample and voice) and select: the choice that makes it the line's audio ({sample, use}; sample
    None: the project default; select None: it can't be chosen)."""
    rows = []
    for name, file in have.items():
        kind = sample_kind(name)
        row = {"name": name, "kind": kind, "deletable": kind in SAMPLE_DELETABLE, "seconds": wav_seconds(file),
               "in_use": same_file(line_file, file), "select": {"sample": name, "use": "as_is"}}
        if kind == "conv":
            row["from"], row["into"] = nv.parse_converted(name) or ("", "")
        elif kind == "clean":  # a sample cleaned up: listed under it
            row["from"] = name[len("clean-"):]
        elif kind == "converted":  # the line's conversion from before: chosen again by its sample
            source = (made or {}).get("sample") or None
            row["from"], row["into"] = source, Path(made["voice"]).stem if made and made.get("voice") else ""
            row["select"] = {"sample": source, "use": "convert"} if source and (source in have or source == "stockvoice") \
                else ({"sample": None} if not source else None)
        rows.append(row)
    order = {k: i for i, k in enumerate(SAMPLE_ORDER)}
    return sorted(rows, key=lambda r: (order.get(r["kind"], 99), r["name"]))


def restore_line_audio(args: Any, keys: set[str] | None = None) -> list[str]:
    """nv.restore_conversions, logged as UI_LINE_AUDIO_RESTORED."""
    if not args.work_dir or not args.plan or not Path(args.plan).is_file():
        return []
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        done = nv.restore_conversions(args, json.loads(Path(args.plan).read_text(encoding="utf-8")), keys)
    for line in out.getvalue().splitlines():
        if line.startswith("LINE_AUDIO_RESTORED"):
            log("UI_" + line)
    return done


def line_choice(info: dict[str, Any], key: str, chosen: bool = True) -> dict[str, Any]:
    """The line's audio: {sample, use (convert | as_is), explicit (chosen on the Lines page)}; sample None:
    nothing to make it from yet (a recording to supply, or a take). chosen False: the project default,
    whatever the line's choice."""
    if chosen and key in info["choices"]:
        return dict(info["choices"][key], explicit=True)
    if not chosen and key in info["choices"]:  # what the line's job would be with no choice
        args = info["args"]
        entry, response = next((e, r) for e, r in info["lines"] if r["key"] == key)
        one = [dict(entry, responses=[response])]
        copy = entry.get("kind", "copy") == "copy"
        jobs = nv.generation_jobs({"copies": one if copy else [], "own": [] if copy else one}, args,
                                  set(info["recorded"]), info["takes"], None, {}, info["samples"])
        job = jobs[0] if jobs else {}
    else:
        job = info["jobs"].get(key, {})
    if not job or job.get("skip") in ("recorded_mode", "has_recording"):  # the recording, if any
        return {"sample": "recording" if key in info["recorded"] else None, "use": "as_is", "explicit": False}
    if job.get("skip") == "as_is" or job.get("as_is"):  # target_voice stock: kept in the stock voice, as it is
        return {"sample": job.get("sample"), "use": "as_is", "explicit": False}
    out = {"sample": job.get("sample"), "use": "convert", "explicit": False}
    if job.get("source") == "target":  # speak: the target voice says it (its speech is kept as that sample)
        out["speak"] = True
    return out


def auditions(work_dir: Path | None) -> dict[str, dict[str, Path]]:
    """key -> {voice clip name: its audition}, from <work>/audition/<clip name>/<key>.wav."""
    out: dict[str, dict[str, Path]] = {}
    folder = work_dir / nv.AUDITION_FOLDER if work_dir else None
    if folder is None or not folder.is_dir():
        return out
    for voice in sorted(folder.iterdir()):
        if voice.is_dir():
            for wav in voice.glob("*.wav"):
                if not wav.stem.lower().endswith(".part"):  # one being made
                    out.setdefault(wav.stem.upper(), {})[voice.name] = wav
    return out


def lines_report(path: Path) -> dict[str, Any]:
    info = line_files(path)
    args = info["args"]
    folder = logs_dir(path)
    lipsync = last_log_keys(folder, "lipsync", r"LIPSYNC_OK key=(\S+)")
    lengths = last_log_keys(folder, "check", r"CHECK_LENGTH key=(\S+)")
    built = last_log_keys(folder, "build", r"ASSET_OK .*?key=(\S+)")
    built.update(last_log_keys(folder, "assets", r"ASSET_OK .*?key=(\S+)"))
    failed = last_log_keys(folder, "generate", r"GEN_FAIL key=(\S+)")
    generating = project_args(path, "generate")
    target = generating.convert_to
    current = nv.target_record(generating) if target or nv.stock_target(generating) else None
    voices = nv.line_voices(args.work_dir) if args.work_dir else {}
    rows = []
    for entry, response in info["lines"]:
        key = response["key"]
        kind = entry.get("kind", "copy")
        stock_info, n = nv.stock_line_of(entry, response)
        file = info["inputs"].get(key)
        choice = line_choice(info, key)
        source = "" if file is None else "recorded" if choice["use"] == "as_is" else "generated"
        job = info["jobs"].get(key, {})
        needs_convert = choice["use"] == "convert" and choice["sample"] is not None and (
            file is None or nv.sample_changed(voices.get(key), job))
        m = re.search(r"method=(\w+)", lipsync.get(key, ""))
        stock = info["stock"].get(key, {})
        said = info["spoken"].get(key)  # None: the words are the text
        made = voices.get(key) if source == "generated" else None
        rows.append({
            "key": key, "kind": kind, "topic": entry.get("topic", ""), "text": response.get("text", ""),
            "emotion": response.get("emotion", ""), "emotion_value": response.get("emotion_value", ""),
            "stock_line": f"{stock_info:08X}_{n}",
            "quest": entry.get("source_quest", "") if kind == "copy" else entry.get("quest", ""),
            "mode": nv.line_audio_mode(args, kind), "source": source,
            "file": file.name if file else "", "duplicate": key in info["duplicates"],
            "seconds": wav_seconds(file) if file else None,
            "stock_seconds": round(stock["seconds"], 3) if stock.get("seconds") else None,
            "has_stock": bool(stock.get("wav")) and Path(stock["wav"]).is_file(),
            "take": key in info["takes"], "lipsync": m.group(1) if m else "",
            "auditions": sorted(info["auditions"].get(key, {})),
            "length_warning": key in lengths, "built": key in built, "gen_failed": key in failed,
            "spoken": said["spoken"] if said else None, "directions": said["directions"] if said else [],
            "spoken_edited": bool(said and said["edited"]), "spoken_text_changed": bool(said and said["text_changed"]),
            "made_in": Path(made["voice"]).stem if made else None,
            "made_from": made.get("sample") if made else None,
            "made_by": made.get("source") if made else None,  # target: spoken by the target voice, not converted
            "samples": samples_report(info["samples"].get(key, {}), file, voices.get(key)), "choice": choice,
            "default": choice if not choice["explicit"] else line_choice(info, key, chosen=False),
            "play_line": line_playback(info, key)[1],
            "needs_convert": needs_convert,
            "styled": bool(file and source == "generated" and (file.parent / "styled" / file.name).is_file()),
            "other_voice": bool(made and current and not nv.same_voice(made, current)),
        })
    return {"rows": rows, "modes": {"copy": nv.line_audio_mode(args, "copy"), "own": nv.line_audio_mode(args, "own")},
            "sources": {"copy": nv.line_source(args, "copy"), "own": nv.line_source(args, "own")},
            "target_voice": nv.target_label(generating) if target or nv.stock_target(generating) else None,
            "stock_target": nv.stock_target(generating),
            "audio_dirs": [str(d) for d in nv.audio_dirs(args.audio_dir)]}


def review_report(path: Path) -> dict[str, Any]:
    """Every planned line's text, in plan order (copies by topic, then own lines), with the words it
    is said with where they differ: the Plan step's review. Reads only the plan, not the audio."""
    args = project_args(path)
    if not args.plan or not Path(args.plan).is_file():
        raise ValueError("no plan yet: run Plan the lines first")
    the_plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    said = nv.spoken_entries(the_plan, nv.load_spoken(Path(args.plan)))
    rows = []
    for entry, response in nv.plan_lines(the_plan):
        kind, e = entry.get("kind", "copy"), said.get(response["key"])
        rows.append({"key": response["key"], "kind": kind, "topic": entry.get("topic", ""),
                     "quest": entry.get("source_quest", "") if kind == "copy" else entry.get("quest", ""),
                     "emotion": response.get("emotion", ""), "emotion_value": response.get("emotion_value", ""),
                     "text": response.get("text", ""), "spoken": e["spoken"] if e else None,
                     "directions": e["directions"] if e else [], "edited": bool(e and e["edited"])})
    copies = sum(r["kind"] == "copy" for r in rows)
    log(f"UI_REVIEW lines={len(rows)} copies={copies} own={len(rows) - copies} "
        f"topics={len({(r['kind'], r['topic']) for r in rows})} with_directions={sum(bool(r['directions']) for r in rows)} "
        f"edited={sum(r['edited'] for r in rows)} plan={args.plan}")
    return {"rows": rows, "plan": str(args.plan)}


def audio_file(path: Path, key: str, which: str, voice: str = "") -> Path | None:
    if which == "voice":  # the project's target voice clip (convert_to): never a path from the request
        clip = project_args(path, "generate").convert_to
        return Path(clip) if clip else None
    if which == "clip":  # the audition voice typed or browsed on the Lines page: an audio file, nothing else
        clip = project_path(path, voice) if voice else None
        return clip if clip and clip.suffix.lower() in nv.AUDIO_EXTENSIONS and clip.is_file() else None
    info = line_files(path)
    key = key.upper()
    if which == "sample":  # only a sample listed for the line: never a path from the request
        return info["samples"].get(key, {}).get(voice)
    if which == "audition":  # only a voice listed there: never a path from the request
        return info["auditions"].get(key, {}).get(voice)
    if which == "stock":
        wav = info["stock"].get(key, {}).get("wav")
        return Path(wav) if wav else None
    if which == "take":
        return info["takes"].get(key)
    if which == "styled":  # speak's middle step: the stock voice saying the line, before conversion
        made = info["generated"].get(key)
        return made.parent / "styled" / made.name if made else None
    return line_playback(info, key)[0]


def line_playback(info: dict[str, Any], key: str) -> tuple[Path | None, str]:
    """What ▶ line plays: the line's audio as the build uses it (the sample selected for use, or its
    conversion), else, before it is converted, the selected sample itself. (file, what: line | the
    sample's name | "")."""
    line = info["inputs"].get(key)
    if line is not None:
        return line, "line"
    sample = line_choice(info, key).get("sample")
    file = info["samples"].get(key, {}).get(sample) if sample else None
    return (file, sample) if file is not None and file.is_file() else (None, "")


def normalised_preview(path: Path, key: str, name: str, source: Path) -> Path:
    """source at the loudness the build gives the line (its stock recording's, as prepare_audio
    does), kept in <work>/preview/<KEY>/ while the source and target are unchanged. Logs UI_NORMALISED."""
    args = project_args(path)
    key = key.upper()
    target = nv.stock_measurements(args.work_dir).get(key, {}).get("lufs") if args.work_dir else None
    if target is None or not args.ffmpeg or getattr(args, "loudness", "stock") != "stock":
        log(f"UI_NORMALISED key={key} sample={name} skipped=no_target (no stock loudness for it, or loudness none: "
            f"played as it is)")
        return source
    folder = args.work_dir / "preview" / key
    folder.mkdir(parents=True, exist_ok=True)
    dest, stamps = folder / f"{name}.wav", folder / "stamps.json"
    stat = source.stat()
    stamp = [str(source.resolve()), stat.st_size, stat.st_mtime_ns, round(target, 2)]
    try:
        kept = json.loads(stamps.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kept = {}
    if kept.get(name) == stamp and dest.is_file():
        return dest
    plain = folder / f"{name}.input.wav"
    nv.to_wav(args.ffmpeg, source, plain)
    try:
        with quiet():
            result = nv.svr.match_loudness(args.ffmpeg, plain, dest, target)
    finally:
        plain.unlink(missing_ok=True)
    kept[name] = stamp
    stamps.write_text(json.dumps(kept), encoding="utf-8")
    log(f"UI_NORMALISED key={key} sample={name} target_lufs={target:.1f} before_lufs={result['before_lufs']:.1f} "
        f"after_lufs={result['after_lufs']:.1f} limited_db={result['limited_db']:.1f}")
    return dest


def clear_line_audio(path: Path, key: str, which: str, voice: str = "") -> list[Path]:
    """Delete a line's generated audio (and speak's middle step), or one of its auditions: files in
    the work folder that generate or audition make again. Never a recording."""
    info = line_files(path)
    key = key.upper()
    if key not in {r["key"] for _, r in info["lines"]}:
        raise ValueError(f"{key} is not a line of the plan")
    work = info["args"].work_dir
    files: list[Path] = []
    moved: list[Path] = []
    if which == "generated":
        for folder in nv.GENERATED_FOLDER.values():
            files += [work / folder / f"{key}.wav", work / folder / "styled" / f"{key}.wav"]
        if info["generated"].get(key):
            files.append(info["generated"][key])
        voices = nv.line_voices(work)
        if voices.pop(key, None):
            nv.save_line_voices(work, voices)
    elif which == "sample":
        file = info["samples"].get(key, {}).get(voice)  # only a sample listed for the line
        if file is None or sample_kind(voice) not in SAMPLE_DELETABLE:
            raise ValueError(f"{key} has no sample {voice!r} that can be deleted here")
        if voice == "recording":  # yours: into _replaced\<time>\ beside it, as an upload over it does
            aside = file.parent / "_replaced" / time.strftime("%Y%m%d-%H%M%S")
            aside.mkdir(parents=True, exist_ok=True)
            file.replace(aside / file.name)
            log(f"UI_REPLACED key={key} old={file} kept={aside / file.name} (moved aside with x)")
            moved.append(aside / file.name)
        else:
            files.append(file)
        if sample_kind(voice) in ("conv", "converted"):  # and the line's audio, when it is this conversion
            for folder in set(nv.GENERATED_FOLDER.values()):
                made = work / folder / f"{key}.wav"
                if same_file(made, file):
                    files.append(made)
                    voices = nv.line_voices(work)
                    if voices.pop(key, None):
                        nv.save_line_voices(work, voices)
        if voice == "stockvoice":  # both places it has been kept
            files += [nv.sample_dir(work, key) / "stockvoice.wav", work / "tts" / "styled" / f"{key}.wav"]
        if sample_kind(voice) == "audition":
            files.append(file.parent / "styled" / file.name)
        if info["choices"].get(key, {}).get("sample") == voice:
            nv.set_choice(info["args"].plan, key, None)
            log(f"UI_CHOICE key={key} reset (its sample {voice} was deleted: back to the project default)")
    elif which == "audition":
        wav = info["auditions"].get(key, {}).get(voice)  # only an audition listed there: never a path from the request
        if wav is None:
            raise ValueError(f"no audition of {key} in {voice!r}")
        files += [wav, wav.parent / "styled" / wav.name]
    else:
        raise ValueError(f"cannot clear {which!r}")
    removed = list(moved)
    for file in dict.fromkeys(files):
        if file.is_file():
            file.unlink()
            removed.append(file)
    log(f"UI_CLEARED key={key} which={which}" + (f" voice={voice}" if voice else "") +
        f" files={len(removed)} ({', '.join(str(f) for f in removed)})")
    return removed


def save_sample(path: Path, key: str, ext: str, body: bytes, kind: str) -> Path:
    """A recording (kind rec) or an uploaded file (upload) of one line, kept as one of its samples
    and chosen: as it is for a line whose way is record, else converted into the target voice."""
    info = line_files(path)
    key = key.upper()
    entry = next((e for e, r in info["lines"] if r["key"] == key), None)
    if entry is None:
        raise ValueError(f"{key} is not a line of the plan")
    ext = "." + ext.lower().lstrip(".")
    if ext not in nv.AUDIO_EXTENSIONS:
        raise ValueError(f"{ext} is not an audio type the tool reads ({', '.join(sorted(nv.AUDIO_EXTENSIONS))})")
    if kind not in ("rec", "upload") or not info["args"].work_dir:
        raise ValueError("a sample is a recording (rec) or an upload, kept in the work folder")
    folder = nv.sample_dir(info["args"].work_dir, key)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{kind}-{time.strftime('%Y%m%d-%H%M%S')}"
    dest = folder / f"{name}{ext}"
    dest.write_bytes(body)
    use = "as_is" if nv.line_audio_mode(info["args"], entry.get("kind", "copy")) == "record" else "convert"
    nv.set_choice(info["args"].plan, key, name, use)
    log(f"UI_SAMPLE_SAVED key={key} name={name} file={dest} bytes={len(body)}")
    log(f"UI_CHOICE key={key} sample={name} use={use}")
    return dest


def save_upload(path: Path, key: str, ext: str, body: bytes) -> Path:
    info = line_files(path)
    key = key.upper()
    if key not in {r["key"] for _, r in info["lines"]}:
        raise ValueError(f"{key} is not a line of the plan")
    ext = "." + ext.lower().lstrip(".")
    if ext not in nv.AUDIO_EXTENSIONS:
        raise ValueError(f"{ext} is not an audio type the tool reads ({', '.join(sorted(nv.AUDIO_EXTENSIONS))})")
    folders = nv.audio_dirs(info["args"].audio_dir)
    if not folders:
        raise ValueError("set audio_dir (your recordings folder) in the project first")
    target = folders[0]
    target.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for folder in folders:  # an earlier recording of the line would be a duplicate: keep it aside
        if folder.is_dir():
            for old in folder.iterdir():
                if old.is_file() and old.stem.upper() == key and old.suffix.lower() in nv.AUDIO_EXTENSIONS:
                    aside = folder / "_replaced" / stamp
                    aside.mkdir(parents=True, exist_ok=True)
                    old.replace(aside / old.name)
                    log(f"UI_REPLACED key={key} old={old} kept={aside / old.name}")
    dest = target / f"{key}{ext}"
    dest.write_bytes(body)
    log(f"UI_UPLOAD key={key} file={dest} bytes={len(body)}")
    entry = next(e for e, r in info["lines"] if r["key"] == key)
    if nv.line_audio_mode(info["args"], entry.get("kind", "copy")) == "record":
        pass  # the line's recording: used as it is
    elif nv.recordings_use(info["args"]) == "ignore":
        log(f"UI_RECORDING_NOT_USED key={key} (recordings ignore: the line is generated; the recording is one "
            f"of its samples, used if you pick it)")
    else:  # as_is or convert: the project default uses it
        log(f"UI_RECORDING_USED key={key} recordings={nv.recordings_use(info['args'])}")
    return dest


# ---------------------------------------------------------------- steps

DONE = re.compile(r"^([A-Z]+_DONE|CHECK_DONE|ESP_SKIPPED|npc_voice: error:|SETUP_DONE)")


def steps_report(path: Path | None) -> dict[str, Any]:
    folder = logs_dir(path)
    out = {}
    for name in COMMANDS + list(SETUP_COMMANDS):
        log_path = folder / f"{name}.log"
        if not log_path.is_file():
            continue
        summary, end = [], ""
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if DONE.match(line):
                summary.append(line)
            elif line.startswith("UI_JOB_END"):
                end = line
        m = re.search(r"exit=(\d+)", end)
        out[name] = {"summary": summary[-3:], "exit": int(m.group(1)) if m else None,
                     "when": time.strftime("%Y-%m-%d %H:%M", time.localtime(log_path.stat().st_mtime))}
    return out


def step_states(path: Path | None) -> dict[str, Any]:
    """How far each step has got, from the files it leaves (not its log): {step: {state, done, total,
    note}}. state: done, incomplete (stopped part way: Run carries on from what is there), stale (it
    finished, but the plan was made again since), not_run, or skipped. Logs UI_STEP_STATE when a
    step's state or count changes."""
    if path is None:
        return {}
    try:
        args = project_args(path)
        plan = Path(args.plan)
        if not plan.is_file():
            return {"plan": {"state": "not_run", "done": 0, "total": 0, "note": "no plan yet"}}
        the_plan = json.loads(plan.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, nv.CopyError, SystemExit):
        return {}
    lines = list(nv.plan_lines(the_plan))
    planned = plan.stat().st_mtime
    work = Path(args.work_dir) if args.work_dir else None

    def state(done: int, total: int, finished: bool, what: str, stale: bool = False) -> dict[str, Any]:
        name = "done" if finished and done >= total else "stale" if stale and done >= total else \
            "incomplete" if done else "not_run"
        note = f"{done} of {total} {what}" + (", but the plan was made again since" if name == "stale" else "")
        return {"state": name, "done": done, "total": total, "note": note}

    out: dict[str, Any] = {"plan": {"state": "done", "done": len(lines), "total": len(lines),
                                    "note": f"{len(lines)} lines planned"}}
    spoken = nv.spoken_path(plan)
    out["spoken"] = ({"state": "done", "done": 1, "total": 1, "note": "up to date with the plan"}
                     if spoken.is_file() and spoken.stat().st_mtime >= planned else
                     {"state": "stale" if spoken.is_file() else "not_run", "done": 0, "total": 1,
                      "note": "planned again since it ran" if spoken.is_file() else "not run yet "
                      "(generate cleans the text itself meanwhile)"})
    if work is None:
        return out
    names = {f"{i:08X}_{n}" for i, n in (nv.stock_line_of(e, r) for e, r in lines)}
    have = sum((work / "stock" / f"{n}.wav").is_file() for n in names)
    refs = work / "refs.json"
    refs_ok = False
    refs_old = refs.is_file() and refs.stat().st_mtime < planned  # finished before the plan was made again
    if refs.is_file() and not refs_old:
        try:
            assigned = json.loads(refs.read_text(encoding="utf-8")).get("assignments", {})
            refs_ok = all(r["key"] in assigned for _, r in lines)
        except (OSError, ValueError):
            pass
    out["audio"] = state(have, len(names), refs_ok, "stock recordings fetched", stale=refs_old)
    keys = {r["key"] for _, r in lines}
    if nv.line_audio_mode(args, "copy") == nv.line_audio_mode(args, "own") == "record" and \
            not any(c.get("use") == "convert" for c in nv.load_choices(args.plan).values()):
        out["generate"] = {"state": "skipped", "done": 0, "total": 0, "note": "every line is set to record"}
    else:
        recorded, _, _ = nv.find_inputs(args.audio_dir, keys)
        jobs = [j for j in nv.generation_jobs(the_plan, args, set(recorded), nv.find_takes(args.takes_dir, keys),
                                              None, nv.load_choices(args.plan), nv.line_samples(args, the_plan))
                if not j["skip"]]
        made = sum(j["dest"].is_file() for j in jobs)
        out["generate"] = state(made, len(jobs), True, "lines made")
        generating = project_args(path, "generate")
        target = generating.convert_to
        if target and made and not nv.stock_target(generating):
            voices, current = nv.line_voices(work), nv.voice_record(target)
            other = sum(1 for j in jobs if j["dest"].is_file() and not nv.same_voice(voices.get(j["key"]), current))
            if other:
                out["generate"]["other_voice"] = other
                out["generate"]["voice"] = Path(target).stem
                out["generate"]["note"] += f"; {other} made in another voice"
                if made >= len(jobs):
                    out["generate"]["state"] = "stale"
    lip = work / "lipsync" / "cache.json"
    if lip.is_file():
        try:
            done = len(keys & set(json.loads(lip.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            done = 0
        out["lipsync"] = state(done, len(keys), True, "lines' mouth movement made")
    built_path = work / "assets" / "built.json"
    if built_path.is_file():
        try:
            built = json.loads(built_path.read_text(encoding="utf-8")).get("lines", {})
        except (OSError, ValueError):
            built = {}
        idents = {nv.line_id(e) for e in the_plan["copies"] + the_plan.get("own", [])}
        utoc = Path(args.mod_dir) / "Paks" / "~mods" / (args.pak_folder or "") / f"{the_plan['container']}_P.utoc" \
            if args.mod_dir else None
        packed = bool(utoc and utoc.is_file() and utoc.stat().st_mtime >= built_path.stat().st_mtime - 1)
        out["build"] = state(len(idents & set(built)), len(idents), packed, "lines built")
        if out["build"]["state"] == "incomplete" and len(idents & set(built)) == len(idents):
            out["build"]["note"] += ", not packed yet"
    for step, st in out.items():
        seen = (st["state"], st["done"], st["total"])
        if STEP_STATES_LOGGED.get((str(path), step)) != seen:
            STEP_STATES_LOGGED[(str(path), step)] = seen
            log(f"UI_STEP_STATE step={step} state={st['state']} done={st['done']} total={st['total']} note={st['note']}")
    return out


STEP_STATES_LOGGED: dict[tuple[str, str], tuple[str, int, int]] = {}


# ---------------------------------------------------------------- misc

def browse(path: str, want_files: bool) -> dict[str, Any]:
    if not path:
        drives = [f"{d}:\\" for d in string.ascii_uppercase if Path(f"{d}:\\").exists()]
        return {"path": "", "parent": None, "dirs": drives, "files": []}
    folder = Path(path)
    if folder.is_file():
        folder = folder.parent
    if not folder.is_dir():
        raise ValueError(f"no folder {folder}")
    dirs, files = [], []
    with contextlib.suppress(PermissionError):
        for p in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            with contextlib.suppress(OSError):
                if p.is_dir():
                    dirs.append(p.name)
                elif want_files:
                    files.append(p.name)
    parent = str(folder.parent) if folder.parent != folder else ""
    return {"path": str(folder), "parent": parent, "dirs": dirs, "files": files}


def built_mod(path: Path) -> tuple[Path, str]:
    """The built mod folder and the mod's name (output_plugin's stem: the folder is usually just
    "output"), for the zip and for MO2."""
    mod = project_args(path).mod_dir
    if not mod or not (mod / "Data").is_dir() and not (mod / "Paks").is_dir():
        raise ValueError("build the mod first (mod_dir has no Data or Paks)")
    named = read_project(path).get("output_plugin")
    return Path(mod), Path(named).stem if named else Path(mod).name


def make_zip(path: Path) -> Path:
    mod, name = built_mod(path)
    dest = path.resolve().parent / "release" / f"{name}.zip"
    dest.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(mod.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(mod).as_posix())
    log(f"UI_ZIP file={dest} bytes={dest.stat().st_size}")
    return dest


# ---------------------------------------------------------------- MO2

MO2_RECORD = "mo2-install.json"  # in the work folder: where the build was installed and its files
MO2_KEEP = {"meta.ini"}  # MO2's own file in each mod folder


def _files_of(folder: Path) -> list[str]:
    return sorted(f.relative_to(folder).as_posix() for f in folder.rglob("*") if f.is_file())


def mo2_target(path: Path) -> dict[str, Any]:
    """Where MO2 is and where the build would go: {found, how, instance, mods, name, dest, built,
    built_into (mod_dir is already in MO2's mods), installed, foreign (files in dest the build has
    not), mo2_running}."""
    args = project_args(path)
    hints = [Path(p) for p in (getattr(args, "npc_plugin", None), args.mod_dir, path) if p]
    mo2, how = tp.find_mo2(hints)
    out: dict[str, Any] = {"found": bool(mo2), "how": how}
    if not mo2:
        return out
    out.update(instance=str(mo2["instance"]), mods=str(mo2["mods"]), mo2_running=tp.mo2_running())
    try:
        mod, name = built_mod(path)
    except ValueError as exc:
        return dict(out, built=False, why=str(exc))
    dest = Path(mo2["mods"]) / name
    built_into = Path(mo2["mods"]).resolve() in Path(mod).resolve().parents
    built = set(_files_of(mod))
    foreign = [f for f in _files_of(dest) if f not in built and f not in MO2_KEEP] if dest.is_dir() else []
    record = _mo2_record(args)
    ours = set(record.get("files", [])) if record.get("dest") == str(dest) else set()
    names = {Path(f).name.lower() for f in built}
    foreign = [f for f in foreign if f not in ours]
    return dict(out, built=True, name=name, dest=str(dest if not built_into else mod), built_into=built_into,
                installed=dest.is_dir() and any(dest.iterdir()), foreign=foreign,
                doubles=[f for f in foreign if Path(f).name.lower() in names],  # same file elsewhere: both load
                stale=[f for f in _files_of(dest) if f in ours and f not in built] if dest.is_dir() else [])


def _mo2_record(args) -> dict[str, Any]:
    try:
        return json.loads((Path(args.work_dir) / MO2_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}


def install_in_mo2(path: Path, confirm: bool = False) -> dict[str, Any]:
    """Copies the built mod into MO2's mods\\<name>. Files are written over in place (MO2 unticks a
    plugin that disappears), unchanged ones skipped; files an earlier install of this project put
    there and the build no longer has are removed (never a plugin). A folder holding other files is
    only written to with confirm (then nothing of it is removed)."""
    def refuse(reason: str, code: str):
        log(f"UI_MO2_INSTALL_REFUSED reason={code} ({reason})")
        raise ValueError(reason)

    if tp.game_running():
        refuse("close the game first: replacing a mod's plugin or paks while it runs freezes it", "game_running")
    target = mo2_target(path)
    if not target["found"]:
        refuse("no Mod Organizer 2 instance for Oblivion Remastered found", "no_mo2")
    if not target.get("built"):
        refuse(target.get("why", "build the mod first"), "not_built")
    if target["built_into"]:
        refuse(f"the build already writes into MO2's mods ({target['dest']}): nothing to copy", "built_into")
    if target["doubles"]:
        refuse(f"{target['dest']} already has {target['doubles'][0]} (and {len(target['doubles']) - 1} more) in "
               "another folder than the build puts it: both copies would load. Remove or rename that mod in MO2 "
               "first, or give output_plugin another name", "doubles")
    if target["foreign"] and not confirm:
        log(f"UI_MO2_INSTALL_ASK dest={target['dest']} foreign={len(target['foreign'])} "
            f"first={target['foreign'][0]}")
        raise RuntimeError("mo2_foreign")
    mod, _ = built_mod(path)
    dest = Path(target["dest"])
    copied = unchanged = 0
    for rel in _files_of(mod):
        src, to = mod / rel, dest / rel
        if to.is_file() and to.stat().st_size == src.stat().st_size and to.read_bytes() == src.read_bytes():
            unchanged += 1
            continue
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, to)  # writes over in place: the file never goes missing
        copied += 1
    removed, kept = [], []
    for rel in target["stale"]:
        if rel.lower().endswith((".esp", ".esm", ".esl")):
            kept.append(rel)  # a plugin that disappears comes back unticked in MO2
            continue
        with contextlib.suppress(OSError):
            (dest / rel).unlink()
            removed.append(rel)
    args = project_args(path)
    record = Path(args.work_dir) / MO2_RECORD
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"dest": str(dest), "files": _files_of(mod) + kept,
                                  "installed": time.strftime("%Y-%m-%d %H:%M:%S")}, indent=1), encoding="utf-8")
    running = target["mo2_running"]
    log(f"UI_MO2_INSTALL dest={dest} copied={copied} unchanged={unchanged} removed={len(removed)} "
        f"kept_plugins={len(kept)} foreign_left={len(target['foreign'])} mo2={target['instance']} "
        f"found_by={target['how']!r} mo2_running={running}")
    return {"dest": str(dest), "copied": copied, "unchanged": unchanged, "removed": removed, "kept": kept,
            "foreign": len(target["foreign"]), "mo2_running": running, "new": not target["installed"]}


def open_folder(path: Path, which: str) -> Path:
    if which == "project":
        folder = path.resolve().parent
    else:
        args = project_args(path)
        value = getattr(args, which, None)
        folder = nv.audio_dirs(value)[0] if which in ("audio_dir", "takes_dir") and value else value
    if not folder:
        raise ValueError(f"{which} is not set")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    os.startfile(str(folder))  # noqa: S606 - opens Explorer on a folder of the project
    return folder


def status() -> dict[str, Any]:
    project = STATE.project
    settings = {}
    if project and project.is_file():
        with contextlib.suppress(OSError, ValueError):
            raw = read_project(project)
            base = project.resolve().parent
            for key in list(tp.PROGRAMS) + ["game_dir", "cosyvoice_root", "model_dir"]:
                if raw.get(key):
                    p = Path(raw[key])
                    settings[key] = str(p if p.is_absolute() else (base / p).resolve())
    job = STATE.job
    return {
        "tools": tp.report(settings), "game_running": tp.game_running(), "project": str(project) if project else None,
        "recent": STATE.recent, "steps": steps_report(project) if project else {},
        "states": step_states(project),
        "job": {k: job[k] for k in ("name", "commands", "running", "exit", "current", "started")} if job else None,
        "mappings_help": "With UE4SS installed, start the game, load a save and press Ctrl+Numpad 6; then run "
                         "Install missing tools: it copies the dumped Mappings.usmap.",
        "install_defaults": {m: str(tp.default_install_dir(m)) for m in tp.INSTALL_MODES},
    }


def schema() -> dict[str, Any]:
    parser, subs = nv.build_parser()
    actions = {}
    for sub in subs.values():
        for action in sub._actions:
            actions.setdefault(action.dest, action)
    groups = []
    for title, fields in FIELDS:
        items = []
        for name, kind, text in fields:
            action = actions.get(name)
            choices = list(action.choices) if action is not None and action.choices else []
            default = action.default if action is not None and not isinstance(action.default, Path) else None
            items.append({"name": name, "kind": kind, "help": text, "choices": choices,
                          "default": default if isinstance(default, (str, int, bool, list)) else None})
        box, _, part = title.partition(": ")
        nested = box in NESTED_BOXES and part
        groups.append({"title": title, "fields": items, "advanced": title.startswith("Advanced"),
                       "box": box if nested else "", "part": part if nested else ""})
    return {"groups": groups, "dial_types": list(nv.DIAL_TYPES), "dial_type_help": nv.DIAL_TYPE_HELP,
            "unused": UNUSED, "fixed": FIXED,
            "defaults": setting_defaults()}


def setting_defaults() -> dict[str, Any]:
    """The defaults the UNUSED rules compare with (npc_voice's own: own_lines off, record ...)."""
    _, subs = nv.build_parser()
    out = {}
    for sub in subs.values():
        for action in sub._actions:
            if isinstance(action.default, (bool, str)):
                out.setdefault(action.dest, action.default)
    return out


NPC_CACHE: dict[tuple[str, float], list[dict[str, Any]]] = {}
TOPIC_CACHE: dict[tuple[str, float], dict[str, str]] = {}


def topics_of(path: Path) -> dict[str, Any]:
    """Oblivion.esm's topic types for the page's topics check, or why not."""
    planned = project_args(path, "plan")
    esm = Path(planned.esm) if planned.esm else None
    if esm is None or not esm.is_file():
        return {"types": {}, "problem": "the game isn't found (Setup page): topics can't be checked"}
    key = (str(esm.resolve()).lower(), esm.stat().st_mtime)
    if key not in TOPIC_CACHE:
        TOPIC_CACHE.clear()
        TOPIC_CACHE[key] = nv.topic_types(esm)
    return {"types": TOPIC_CACHE[key], "problem": ""}


RACE_CACHE: dict[tuple[str, float], dict[int, dict[str, Any]]] = {}


def races_of(esm: Path) -> dict[int, dict[str, Any]]:
    """Oblivion.esm's races (cached while the file is unchanged)."""
    key = (str(esm.resolve()).lower(), esm.stat().st_mtime)
    if key not in RACE_CACHE:
        RACE_CACHE.clear()
        RACE_CACHE[key] = nv.stock_races(esm)
    return RACE_CACHE[key]


def voice_row(raw: dict[str, Any], planned: argparse.Namespace) -> tuple[list[str], str]:
    """The voice the NPC's lines replace, read from the plugins (or as the project file sets it)."""
    if raw.get("voice") and raw.get("voice_folder") and raw.get("event_folder"):
        return [f"{raw['voice']} ({raw['voice_folder']}, {raw['event_folder']})"], "Set in the project file."
    if not (planned.npc_plugin and planned.npc):
        return [], "Read from the NPC's race once npc_plugin and npc are set."
    with quiet():
        nv.fill_game_paths(planned)
    if not planned.esm or not Path(planned.esm).is_file():
        return [], "Read from the NPC's race once the game is found (Setup page)."
    try:
        plugin = Path(planned.npc_plugin)
        found = nv.find_npc(plugin, planned.npc, npcs_of(plugin))
        npc = nv.npc_profile(plugin, int(found["local"], 16))
        names, source = nv.npc_voice(plugin, npc, races_of(Path(planned.esm)))
    except (OSError, ValueError, IndexError, nv.CopyError, struct.error) as exc:
        return [], f"Not read yet: {exc}"
    return [f"{names['voice']} ({names['voice_folder']}, {names['event_folder']})"], f"Read from {source}."


def npcs_of(plugin: Path) -> list[dict[str, Any]]:
    """npc_plugin's NPCs (cached while the file is unchanged)."""
    key = (str(plugin.resolve()).lower(), plugin.stat().st_mtime)
    if key not in NPC_CACHE:
        NPC_CACHE.clear()
        NPC_CACHE[key] = nv.plugin_npcs(plugin)
    return NPC_CACHE[key]


def project_path(path: Path, value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (path.resolve().parent / p).resolve()


def where(path: Path) -> list[dict[str, Any]]:
    """Where the project's files are, for the page's read-only list: the plan and folders (in the
    project's folder unless the project file names them) and the add-on's masters."""
    raw = read_project(path)
    parser, subs = nv.build_parser()
    nv.apply_project(subs, nv.load_project(path), path.resolve().parent)
    build, planned = parser.parse_args(["build"]), parser.parse_args(["plan"])
    rows = []

    def row(name: str, label: str, value: Any, note: str, folder: bool = True) -> None:
        values = [str(v) for v in value] if isinstance(value, list) else [str(value)] if value else []
        rows.append({"name": name, "label": label, "values": values, "note": note, "folder": folder,
                     "set": name in raw})

    row("plan", "Plan", planned.plan, "Keep it: it holds the form ids saves remember.", folder=False)
    row("audio_dir", "Your recordings", build.audio_dir,
        "Record on the Lines page, or put files here named <file_key>.<ext>.")
    row("takes_dir", "Your takes", build.takes_dir, "For convert: your takes of lines, in any voice.")
    row("work_dir", "Work folder", build.work_dir, "Stock recordings, caches, generated audio, logs (about 1 GB).")
    if page_settings(raw).get("build_to") == "folder":
        row("mod_dir", "The built mod", build.mod_dir, "build_to folder: the build writes straight into this "
                                                       "folder (Output, mod_dir).")
    else:
        row("mod_dir", "The built mod", build.mod_dir, "Data and Paks, as MO2 lays out a mod: copy it into MO2's "
                                                       "mods, or zip it on the Release page.")
    row("release", "Release zips", path.resolve().parent / "release", "Made on the Release page.", folder=False)
    note = ""
    if planned.copies_plugin == "npc":
        note = "copies_plugin npc: the NPC plugin's own masters."
        try:
            masters = nv.plugin_header(Path(planned.npc_plugin).read_bytes())["masters"] if planned.npc_plugin else []
        except (OSError, ValueError, nv.CopyError, struct.error):
            masters = []
    elif planned.masters:
        masters = planned.masters
    elif planned.npc_plugin and planned.npc:
        try:
            plugin = Path(planned.npc_plugin)
            if plugin.name.lower() == "oblivion.esm":
                masters = ["Oblivion.esm"]
            else:
                masters = nv.derived_masters(plugin, nv.find_npc(plugin, planned.npc, npcs_of(plugin)))
        except (OSError, ValueError, nv.CopyError) as exc:
            masters, note = [], f"Not worked out yet: {exc}"
    else:
        masters, note = [], "Worked out from npc_plugin and npc once they are set."
    row("masters", "Masters of the add-on", masters, note or "Worked out from npc_plugin.", folder=False)
    voice, note = voice_row(raw, planned)
    row("voice", "Voice replaced", voice, note, folder=False)
    return rows


def mod_folder_reason(folder: Path) -> str:
    """Why a folder looks like a mod's or the game's (not a place for a project), or ''."""
    probe = folder
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    parts = [p.lower() for p in probe.resolve().parts]
    if tp.is_game_dir(probe) or "steamapps" in parts or "xboxgames" in parts:
        return f"{probe} is in the game's install folder"
    plugins = [p.name for p in probe.glob("*.es[pm]")] + [p.name for p in probe.glob("Data/*.es[pm]")]
    if plugins:
        return f"{probe} holds a plugin ({plugins[0]}): it looks like a mod's folder"
    if any((p / "meta.ini").is_file() for p in [probe, *probe.parents][:3]):  # MO2 keeps one per mod
        return f"{probe} is inside an MO2 mod folder"
    return ""


def starter_project(folder: Path, name: str) -> dict[str, Any]:
    """A new project's settings. The plan and folders are left out: they are in the project's folder
    (nv.PROJECT_FOLDERS); the recordings folder is made so it can be opened at once."""
    stem = re.sub(r"[^A-Za-z0-9]", "", name) or "MyNpc"
    (folder / nv.PROJECT_FOLDERS["audio_dir"]).mkdir(parents=True, exist_ok=True)
    return {"_about": f"npc_voice project for {name}", "npc_plugin": "", "npc": "",
            "output_plugin": f"{name} Voice.esp", "prefix": f"{stem[:8]}VO", "container": f"{stem}Voice",
            "dial_types": ["Topic", "Combat", "Persuasion", "Detection", "Service", "Misc"],
            "topics": ["HELLO", "GOODBYE", "INFOGENERAL"], "own_lines": True,
            "copies_audio": "record", "own_audio": "record",
            "copies_source": nv.CONVERT_SOURCES["copy"][0], "own_source": nv.CONVERT_SOURCES["own"][0]}


# ---------------------------------------------------------------- HTTP

CLIENT_GONE = (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)

class Handler(BaseHTTPRequestHandler):
    token = ""
    server_version = "npc_voice_ui"

    def log_message(self, fmt: str, *args: Any) -> None:  # requests aren't worth a console line each
        pass

    def handle_one_request(self) -> None:
        # Refreshing or closing the page drops its open requests (the Lines report, audio): writing the
        # answer then fails with ConnectionAbortedError (WinError 10053) or a reset. Nothing is wrong,
        # and nobody is left to answer, so one line instead of socketserver's traceback.
        self.path = ""
        try:
            super().handle_one_request()
        except CLIENT_GONE as exc:
            self.close_connection = True
            route = urllib.parse.urlsplit(self.path).path
            if route:
                log(f"UI_REQUEST_DROPPED path={route} ({type(exc).__name__}: the page went away before "
                    "the answer was sent, refreshed or closed; nothing to do)")

    # -- helpers
    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _token_ok(self, query: dict[str, list[str]]) -> bool:
        given = self.headers.get("X-Token") or (query.get("t") or [""])[0]
        return secrets.compare_digest(given, self.token)

    def _send(self, code: int, body: bytes, kind: str = "application/json", extra: dict[str, str] | None = None):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value: Any, code: int = 200) -> None:
        self._send(code, json.dumps(value, default=str).encode("utf-8"))

    def _error(self, message: str, code: int = 400) -> None:
        self._json({"error": message}, code)

    def _body(self) -> bytes:
        size = int(self.headers.get("Content-Length") or 0)
        if size > MAX_UPLOAD:
            raise ValueError("too large")
        return self.rfile.read(size) if size else b""

    def _project(self) -> Path:
        if not STATE.project:
            raise ValueError("open a project first")
        return STATE.project

    # -- routes
    def do_GET(self) -> None:
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        if not self._host_ok():
            return self._error("bad host", 403)
        if url.path in ("/", "/index.html"):
            return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8",
                              {"Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                          "script-src 'self' 'unsafe-inline'; media-src 'self' blob:"})
        if not url.path.startswith("/api/"):
            return self._error("not found", 404)
        if not self._token_ok(query):
            return self._error("bad key: open the address the server printed", 403)
        try:
            self._get(url.path, query)
        except CLIENT_GONE:
            raise  # not an error to answer: the page is gone (handle_one_request)
        except (OSError, ValueError, KeyError, nv.CopyError, SystemExit) as exc:
            self._error(str(exc) or type(exc).__name__)

    def _get(self, route: str, q: dict[str, list[str]]) -> None:
        one = lambda name, default="": (q.get(name) or [default])[0]  # noqa: E731
        if route == "/api/status":
            return self._json(status())
        if route == "/api/schema":
            return self._json(schema())
        if route == "/api/project":
            path = self._project()
            return self._json({"path": str(path), "settings": page_settings(read_project(path)),
                               "where": where(path)})
        if route == "/api/topics":
            return self._json(topics_of(self._project()))
        if route == "/api/npcs":
            plugin = project_path(self._project(), one("plugin"))
            if not plugin.is_file():
                raise ValueError(f"no plugin {plugin}")
            return self._json({"plugin": str(plugin), "npcs": npcs_of(plugin)})
        if route == "/api/browse":
            return self._json(browse(one("path"), one("files") == "1"))
        if route == "/api/job":
            job = STATE.job
            since = int(one("since", "0"))
            if not job:
                return self._json({"lines": [], "next": 0, "running": False})
            lines = job["lines"]
            return self._json({"name": job["name"], "commands": job["commands"], "current": job["current"],
                               "running": job["running"], "exit": job["exit"], "started": job["started"],
                               "lines": lines[since:], "next": len(lines)})
        if route == "/api/mo2":
            target = mo2_target(self._project())
            log(f"UI_MO2 found={target['found']} how={target.get('how')!r} mods={target.get('mods', '')} "
                f"dest={target.get('dest', '')} installed={target.get('installed', False)} "
                f"foreign={len(target.get('foreign', []))}")
            return self._json(target)
        if route == "/api/review":
            return self._json(review_report(self._project()))
        if route == "/api/lines":
            return self._json(lines_report(self._project()))
        if route == "/api/script":  # the script as CSV, to edit outside (Export on the Lines page)
            project = self._project()
            data, counts = nv.script_csv(project_args(project, "spoken").plan)
            name = f"{project.stem} - script.csv"
            log(f"UI_SCRIPT_EXPORT lines={counts['lines']} edited={counts['edited']} name={name!r}")
            return self._send(200, data, "text/csv; charset=utf-8",
                              {"X-File-Name": urllib.parse.quote(name), "X-Lines": str(counts["lines"])})
        if route == "/api/audio":
            file = audio_file(self._project(), one("key"), one("which", "yours"), one("voice"))
            if not file or not file.is_file():
                return self._error("no such recording", 404)
            if one("which", "yours") == "yours":
                info = line_files(self._project())
                what = line_playback(info, one("key").upper())[1]
                log(f"UI_PLAY_LINE key={one('key').upper()} file={file.name} " +
                    ("(the line's audio, as the build uses it)" if what == "line"
                     else f"sample={what} (selected for use, not converted yet: played as it is)"))
            if one("norm") == "1" and one("which", "yours") in ("yours", "sample"):  # as the build will have it
                file = normalised_preview(self._project(), one("key"), one("voice") or "line", file)
            kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            return self._send(200, file.read_bytes(), kind)
        self._error("not found", 404)

    def do_POST(self) -> None:
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        if not self._host_ok() or not self._token_ok(query) or not url.path.startswith("/api/"):
            size = int(self.headers.get("Content-Length") or 0)
            if 0 < size <= 1 << 20:  # read a small body first: refused unread, Windows resets the connection
                self.rfile.read(size)
            self.close_connection = True
            return self._error("forbidden", 403)
        try:
            self._post(url.path, query)
        except CLIENT_GONE:
            raise  # not an error to answer: the page is gone (handle_one_request)
        except RuntimeError as exc:
            self._error(str(exc), 409)
        except (OSError, ValueError, KeyError, nv.CopyError, SystemExit, json.JSONDecodeError) as exc:
            self._error(str(exc) or type(exc).__name__)

    def _post(self, route: str, q: dict[str, list[str]]) -> None:
        if route == "/api/upload":  # as=rec|upload: one line's sample; else into the recordings folder (many dropped)
            kind = (q.get("as") or [""])[0]
            dest = save_sample(self._project(), q["key"][0], q["ext"][0], self._body(), kind) if kind else \
                save_upload(self._project(), q["key"][0], q["ext"][0], self._body())
            return self._json({"file": str(dest)})
        if route == "/api/script":  # an edited script (raw CSV): its spoken column read back; dry=1 changes nothing
            dry = (q.get("dry") or [""])[0] == "1"
            name = (q.get("name") or ["script"])[0]
            result = nv.import_script(project_args(self._project(), "spoken").plan, self._body(), dry)
            for line in nv.script_import_log(result, name, each=not dry):
                log("UI_" + line)
            return self._json(result)
        body = json.loads(self._body() or b"{}")
        if route == "/api/clean":  # {key, sample}: a cleaned-up copy of the sample, clean-<sample>
            info = line_files(self._project())
            key, sample = str(body["key"]).upper(), str(body["sample"])
            source = info["samples"].get(key, {}).get(sample)  # only a sample listed for the line
            if source is None:
                raise ValueError(f"{key} has no sample {sample!r}")
            with quiet():
                result = nv.clean_sample(info["args"], key, sample, source)
            log("UI_" + result.pop("log"))
            return self._json(result)
        if route == "/api/choice":  # a line's audio: {key, sample (null: the project default), use: convert|as_is}
            project = self._project()
            key = str(body["key"]).upper()
            sample = body.get("sample")
            if sample is not None:
                info = line_files(project)
                if sample not in info["samples"].get(key, {}) and sample != "stockvoice":
                    raise ValueError(f"{key} has no sample {sample!r}")
            args = project_args(project, "generate")
            choice = nv.set_choice(args.plan, key, sample, str(body.get("use") or "convert"))
            log(f"UI_CHOICE key={key} " + (f"sample={choice['sample']} use={choice['use']}" if choice else
                                            "reset (the project default for its kind)"))
            restore_line_audio(args, {key})
            return self._json({"choice": choice})
        if route == "/api/clear":  # a line's generated audio, or one audition: × on the Lines page
            removed = clear_line_audio(self._project(), str(body["key"]), str(body["which"]), str(body.get("voice") or ""))
            return self._json({"removed": [str(f) for f in removed]})
        if route == "/api/spoken":  # one line's words to say (spoken null: back to the text without directions)
            said = body.get("spoken")
            if said is not None and not isinstance(said, str):
                raise ValueError("spoken must be text or null")
            entry = nv.set_spoken(project_args(self._project(), "spoken").plan, str(body["key"]), said)
            log(f"UI_SPOKEN key={str(body['key']).upper()} " + (f"spoken={said!r}" if said is not None else
                f"reset spoken={entry['spoken'] if entry else None!r}"))
            return self._json({"entry": entry})
        if route == "/api/open":
            path = Path(body["path"]).expanduser()
            if body.get("create"):
                if path.suffix.lower() != ".json":
                    path = path.with_suffix(".json")
                if path.exists():
                    raise ValueError(f"{path} already exists: open it instead")
                clash = mod_folder_reason(path.parent)
                if clash and not body.get("confirm"):
                    raise ValueError(f"MOD_FOLDER {clash}. A project needs a working folder of its own (the NPC's "
                                     f".esp is chosen in npc_plugin): the plan, recordings and build would land in "
                                     f"that mod.")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(starter_project(path.parent, body.get("name") or path.stem), indent=2)
                                + "\n", encoding="utf-8")
                log(f"UI_PROJECT_NEW file={path}")
            if not path.is_file():
                raise ValueError(f"no project file {path}")
            settings = read_project(path)
            STATE.remember(path.resolve())
            log(f"UI_PROJECT_OPEN file={path}")
            return self._json({"path": str(path.resolve()), "settings": page_settings(settings),
                               "where": where(path)})
        if route == "/api/project":
            path = self._project()
            settings = body["settings"]
            if not isinstance(settings, dict):
                raise ValueError("settings must be an object")
            known = {f[0] for _, fields in FIELDS for f in fields}
            old = read_project(path) if path.is_file() else {}
            # keep notes and settings the page doesn't show; drop the page's empty values
            merged = {k: v for k, v in old.items() if k.startswith("_") or k not in known}
            merged.update({k: v for k, v in settings.items() if k in known and v not in (None, "", [])})
            defaults = setting_defaults()
            merged = nv.migrate_audio(merged)  # (the page shows an old project migrated: this only covers a bare call)
            for name in ("copies_source", "own_source"):  # named from now on: speak is then never read as the old speak
                merged.setdefault(name, defaults[name])
            for name in FIXED:  # e.g. copies_plugin new for a stock NPC
                fixed = fixed_value(name, merged, defaults)
                if fixed and merged.get(name, defaults.get(name)) != fixed[0]:
                    log(f"UI_FIXED {name}={fixed[0]} was={merged.get(name)} ({fixed[1]})")
                    merged[name] = fixed[0]
            parser, subs = nv.build_parser()
            for sub in subs.values():  # argparse doesn't check defaults: check choices and numbers here
                for action in sub._actions:
                    value = merged.get(action.dest)
                    if value is None:
                        continue
                    values = value if isinstance(value, list) else [value]
                    if action.choices and any(v not in action.choices for v in values):
                        raise ValueError(f"{action.dest}: {value!r} is not one of {', '.join(map(str, action.choices))}")
                    if action.type is int and any(isinstance(v, bool) or not isinstance(v, int) for v in values):
                        raise ValueError(f"{action.dest}: {value!r} is not a whole number")
            nv.apply_project(subs, {k: v for k, v in merged.items() if not k.startswith("_")}, path.parent)
            text = json.dumps(merged, indent=2, ensure_ascii=False) + "\n"
            path.write_text(text, encoding="utf-8")
            log(f"UI_PROJECT_SAVE file={path} settings={len(merged)}")
            with contextlib.suppress(OSError, ValueError, nv.CopyError, SystemExit):
                restore_line_audio(project_args(path, "generate"))  # Made by, recordings or the voice changed
            if merged.get("convert_to") != old.get("convert_to"):
                log(f"UI_TARGET_VOICE convert_to={merged.get('convert_to')} was={old.get('convert_to')}")
                work = project_args(path, "generate").work_dir
                if old.get("convert_to") and work:  # lines made before voices were recorded: in the old voice
                    stamped = nv.stamp_line_voices(work, project_path(path, str(old["convert_to"])))
                    if stamped:
                        log(f"UI_VOICE_STAMPED lines={stamped} voice={Path(str(old['convert_to'])).stem} (made "
                            f"before the voice was recorded per line: taken as made in the old target voice)")
            return self._json({"path": str(path), "settings": merged, "where": where(path)})
        if route == "/api/run":
            names = body.get("commands") or [body["command"]]
            for name in names:
                if name not in COMMANDS and name not in SETUP_COMMANDS:
                    raise ValueError(f"unknown command {name}")
            project = STATE.project
            if any(n in ("build", "assets", "esp") for n in names) and tp.game_running() and not body.get("confirm"):
                raise RuntimeError("game_running")
            extra = []
            if body.get("keys"):
                extra += ["--keys", *[str(k) for k in body["keys"]]]
            if body.get("force"):
                extra.append("--force")
            if body.get("remake_other_voice"):
                extra.append("--remake-other-voice")
            install = []
            if any(n in SETUP_COMMANDS for n in names):  # where and how: the page asks, setup never guesses
                mode, folder = str(body.get("install_mode") or ""), str(body.get("install_dir") or "").strip()
                if mode not in tp.INSTALL_MODES or not folder:
                    raise ValueError("choose where to install and how (portable or installed) first")
                install = ["--dir", str(Path(folder).expanduser()), "--mode", mode]
                log(f"UI_SETUP_CHOICE dir={folder} mode={mode}")
            audition = []
            if "audition" in names:
                if len(names) != 1 or not body.get("keys"):
                    raise ValueError("an audition runs alone, for the lines in keys")
                if project is None:
                    raise ValueError("open a project first")
                audition = ["--keys", *[str(k) for k in body["keys"]]]
                if body.get("convert_to"):  # the voice clip to try; empty: the project's convert_to
                    clip = project_path(project, str(body["convert_to"]))
                    if not clip.is_file() or clip.suffix.lower() not in nv.AUDIO_EXTENSIONS:
                        raise ValueError(f"no audio file {clip}")
                    audition += ["--convert-to", str(clip)]
            if "sample" in names:  # a line spoken as a sample: in the stock voice, or in a clip's voice
                if len(names) != 1 or not body.get("keys"):
                    raise ValueError("sample runs alone, for the lines in keys")
                if project is None:
                    raise ValueError("open a project first")
                source = str(body.get("source") or "stockvoice")
                if source not in ("stockvoice", "voice"):
                    raise ValueError(f"unknown sample source {source}")
                audition = ["--keys", *[str(k) for k in body["keys"]], "--source", source]
                if source == "voice":
                    clip = project_path(project, str(body.get("voice_clip") or "")) if body.get("voice_clip") else \
                        project_args(project, "generate").convert_to
                    if not clip or not Path(clip).is_file() or Path(clip).suffix.lower() not in nv.AUDIO_EXTENSIONS:
                        raise ValueError(f"no voice clip to speak in ({clip})")
                    audition += ["--voice-clip", str(clip)]
            commands = [tool_command(n, project, extra if n == "generate" else audition if n in ("audition", "sample")
                                     else install if n in SETUP_COMMANDS else []) for n in names]
            job = start_job(commands, names, project)
            return self._json({"name": job["name"]})
        if route == "/api/stop":
            return self._json({"stopped": stop_job()})
        if route == "/api/zip":
            return self._json({"file": str(make_zip(self._project()))})
        if route == "/api/mo2_install":
            return self._json(install_in_mo2(self._project(), bool(body.get("confirm"))))
        if route == "/api/folder":
            return self._json({"folder": str(open_folder(self._project(), body["which"]))})
        self._error("not found", 404)


def serve(port: int, browser: bool) -> None:
    Handler.token = secrets.token_urlsafe(18)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{server.server_address[1]}/#key={Handler.token}"
    log(f"UI_READY version={tp.version()} url={url}")
    log("Keep this window open while you use the page; close it (or Ctrl+C) to stop.")
    if browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_job()
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    tp.use_local_caches()  # and so for every step it runs
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8765, help="port on 127.0.0.1 (default 8765; 0 = any free)")
    parser.add_argument("--no-browser", action="store_true", help="don't open the page")
    args = parser.parse_args(argv)
    try:
        serve(args.port, not args.no_browser)
    except OSError as exc:
        print(f"npc_voice_ui: error: {exc} (is it already running? try --port 0)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
