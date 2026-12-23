#!/usr/bin/env python3
"""Find npc_voice's programs and install the missing ones where you say.

  python -I tools\\setup_tools.py               find, then ask where and how to install what is missing
  python -I tools\\setup_tools.py --check       only report
  python -I tools\\setup_tools.py --dir D:\\VoiceTools --mode portable --yes    no questions
  python -I tools\\setup_tools.py --cosyvoice   also install CosyVoice 3 (about 12 GB with its model)

Nothing is installed without a folder and a way, asked for (or given as --dir and --mode):
  portable   everything in that folder (default: the tool's bin folder) and nothing anywhere else:
             UAssetGUI runs portable (its mappings in its Data folder), numpy goes in
             <folder>\\pylib-cpXY, CosyVoice gets its own Python (from uv) in <folder>\\python.
  installed  the programs in that folder (default: %LOCALAPPDATA%\\Programs\\NPC Voice tools), and
             their folders added to your user PATH; UAssetGUI keeps its mappings in its usual place
             (%LOCALAPPDATA%\\UAssetGUI); numpy goes into this Python; CosyVoice's venv uses your
             Python 3.10/3.11 (py launcher), else uv's Python in <folder>\\python.
Either way, downloads and caches (pip, Hugging Face, uv) stay in the tool's cache folder.

What it installs, from each project's own releases: ffmpeg (BtbN's Windows builds, with
libmp3lame and libopus), repak, retoc, UAssetGUI, vgmstream, and numpy for this Python. repak and
retoc fetch the Oodle dll they need themselves on first use, beside themselves. It copies UAssetGUI's
mappings from the game folder if UE4SS has dumped them there. CosyVoice 3: its source at a tested
commit, a Python 3.10/3.11 venv, its requirements, and the Fun-CosyVoice3-0.5B model from Hugging Face.

Logs: SETUP_FOUND / SETUP_MISSING / SETUP_INSTALLED / SETUP_NEEDS (something to do, or an answer
needed) per item, SETUP_CHOICE dir= mode=, SETUP_PATH_ADDED, SETUP_STEP for CosyVoice's steps,
then SETUP_DONE.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tool_paths as tp  # noqa: E402

USER_AGENT = "npc-voice-setup"
# (GitHub repo, asset name pattern)
RELEASES = {
    "ffmpeg": ("BtbN/FFmpeg-Builds", r"^ffmpeg-n(\d+)\.(\d+).*-win64-gpl-shared-[\d.]+\.zip$"),
    "repak": ("trumank/repak", r"^repak_cli-x86_64-pc-windows-msvc\.zip$"),
    "retoc": ("trumank/retoc", r"^retoc_cli-x86_64-pc-windows-msvc\.zip$"),
    "uassetgui": ("atenfyr/UAssetGUI", r"^UAssetGUI\.exe$"),
    "vgmstream": ("vgmstream/vgmstream", r"^vgmstream-win64\.zip$"),
}
UV = ("astral-sh/uv", r"^uv-x86_64-pc-windows-msvc\.zip$")
# The CosyVoice commit npc_voice was tested with, and its Matcha-TTS submodule
COSYVOICE = ("FunAudioLLM/CosyVoice", "06becc8476ae40d1cb9afe8143e7311e650a301c")
MATCHA = ("shivammehta25/Matcha-TTS", "dd9105b34bf2be2230f4aa1e4769fb586a3c824e")
MODEL_REPO = "FunAudioLLM/Fun-CosyVoice3-0.5B-2512"
# what CosyVoice 3 inference loads (the repo also holds TensorRT and RL files it doesn't need)
MODEL_FILES = ["*.json", "*.yaml", "*.md", "campplus.onnx", "speech_tokenizer_v3.onnx", "flow.pt", "hift.pt",
               "llm.pt", "CosyVoice-BlankEN/*"]
DOTNET8 = "https://dotnet.microsoft.com/download/dotnet/8.0 (.NET Desktop Runtime 8, x64)"
DOWNLOADS = tp.CACHE / "downloads"


class SetupError(Exception):
    pass


def log(line: str) -> None:
    print(line, flush=True)


def fetch_json(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def pick_asset(release: dict[str, Any], pattern: str) -> dict[str, Any]:
    """The release asset whose name matches; for several (ffmpeg versions), the highest version."""
    hits = [a for a in release.get("assets", []) if re.match(pattern, a["name"])]
    if not hits:
        raise SetupError(f"release {release.get('tag_name')} has no file matching {pattern}")

    def version(asset: dict[str, Any]) -> tuple[int, ...]:
        groups = re.match(pattern, asset["name"]).groups()
        return tuple(int(g) for g in groups) if groups else ()

    return max(hits, key=version)


def download(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response, part.open("wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        done, shown = 0, -1
        while True:
            block = response.read(1 << 20)
            if not block:
                break
            out.write(block)
            done += len(block)
            step = done * 10 // total if total else done >> 26
            if step != shown:
                shown = step
                log(f"SETUP_DOWNLOAD file={dest.name} mb={done >> 20}" + (f" of={total >> 20}" if total else ""))
    part.replace(dest)
    return dest


def unpack(archive: Path, dest: Path) -> None:
    """Unzip into dest (replacing it). zipfile drops absolute paths and '..' parts."""
    if dest.exists():
        shutil.rmtree(dest)
    with zipfile.ZipFile(archive) as z:
        z.extractall(dest)


# ---------------------------------------------------------------- installed: the user PATH

def merged_path(current: str, folder: str) -> str | None:
    """current PATH with folder added at the end; None if it is there already."""
    parts = [p for p in current.split(os.pathsep) if p]
    if any(os.path.normcase(os.path.normpath(p)) == os.path.normcase(os.path.normpath(folder)) for p in parts):
        return None
    return os.pathsep.join(parts + [folder])


def add_to_user_path(folder: Path) -> None:
    """Add folder to the user's PATH (HKCU\\Environment), for an installed program; new windows see it."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            current, kind = winreg.QueryValueEx(key, "Path")
        except OSError:
            current, kind = "", winreg.REG_EXPAND_SZ
        new = merged_path(current, str(folder))
        if new is None:
            log(f"SETUP_PATH_ADDED folder={folder} (already in your PATH)")
            return
        winreg.SetValueEx(key, "Path", 0, kind, new)
    try:  # tell running programs (Explorer) the environment changed
        import ctypes
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, None)
    except (OSError, AttributeError):
        pass
    os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + str(folder)
    log(f"SETUP_PATH_ADDED folder={folder} (your user PATH; open windows started before keep the old one)")


# ---------------------------------------------------------------- programs

def install_program(name: str, folder: Path, mode: str) -> Path:
    repo, pattern = RELEASES[name]
    release = fetch_json(f"https://api.github.com/repos/{repo}/releases/latest")
    asset = pick_asset(release, pattern)
    file = download(asset["browser_download_url"], DOWNLOADS / asset["name"])
    target = folder / name
    if file.suffix.lower() == ".zip":
        unpack(file, target)
    else:
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, target / tp.PROGRAMS[name])
    exe = tp._search(target, tp.PROGRAMS[name])
    if exe is None:
        raise SetupError(f"{asset['name']} has no {tp.PROGRAMS[name]}")
    file.unlink()
    if name == "uassetgui" and mode == "portable":
        log(f"SETUP_STEP uassetgui=portable data={tp.make_uassetgui_portable(exe)} (its mappings live there)")
    log(f"SETUP_INSTALLED name={name} version={release.get('tag_name')} path={exe} mode={mode}")
    if mode == "installed":
        add_to_user_path(exe.parent)
    return exe


def find_dumped_mappings() -> Path | None:
    """A Mappings.usmap UE4SS wrote under the game's Binaries\\Win64 (Ctrl+Numpad 6)."""
    game, _ = tp.find_game_dir()
    if not game:
        return None
    win64 = game / "OblivionRemastered" / "Binaries" / "Win64"
    hits = [p for p in (win64 / "Mappings.usmap", win64 / "ue4ss" / "Mappings.usmap") if p.is_file()]
    return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


def install_numpy(folder: Path, mode: str) -> None:
    if mode == "portable":  # beside the programs, outside this Python
        lib = tp.numpy_lib(folder)
        command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--target", str(lib), "numpy"]
    else:  # into this Python
        lib = Path(sys.executable).parent
        command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "numpy"]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise SetupError(f"pip install numpy failed: {(result.stderr or result.stdout).strip()[-400:]}")
    log(f"SETUP_INSTALLED name=numpy path={lib} mode={mode}")


# ---------------------------------------------------------------- CosyVoice

def run_logged(command: list[str], what: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    log(f"SETUP_STEP cosyvoice={what} command={' '.join(command[:4])} ...")
    process = subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               encoding="utf-8", errors="replace", env=env)
    for line in process.stdout:
        line = line.rstrip()
        if line:
            print(f"  {line}", flush=True)
    if process.wait():
        raise SetupError(f"CosyVoice {what} failed (exit {process.returncode}); see the lines above")


def system_python() -> str | None:
    """A Python 3.10 or 3.11 from the py launcher (CosyVoice's pinned packages need one of them)."""
    for version in ("3.11", "3.10"):
        try:
            out = subprocess.run(["py", f"-{version}", "-c", "import sys; print(sys.executable)"],
                                 capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    return None


def get_uv(folder: Path) -> Path:
    uv = tp._search(folder / "uv", "uv.exe")
    if uv is None:
        release = fetch_json(f"https://api.github.com/repos/{UV[0]}/releases/latest")
        asset = pick_asset(release, UV[1])
        file = download(asset["browser_download_url"], DOWNLOADS / asset["name"])
        unpack(file, folder / "uv")
        file.unlink()
        uv = tp._search(folder / "uv", "uv.exe")
        log(f"SETUP_INSTALLED name=uv version={release.get('tag_name')} path={uv}")
    return uv


def uv_env(folder: Path) -> dict[str, str]:
    """uv keeps the Python it fetches in <folder>\\python (never %APPDATA%) and only uses its own."""
    return dict(os.environ, UV_PYTHON_INSTALL_DIR=str(folder / "python"), UV_PYTHON_PREFERENCE="only-managed",
                UV_CACHE_DIR=str(tp.CACHE / "uv"))


def install_cosyvoice(folder: Path, mode: str) -> None:
    root = folder / "CosyVoice"
    if not (root / "cosyvoice" / "cli").is_dir():
        for (repo, commit), where in ((COSYVOICE, root), (MATCHA, root / "third_party" / "Matcha-TTS")):
            file = download(f"https://codeload.github.com/{repo}/zip/{commit}", DOWNLOADS / f"{repo.split('/')[1]}.zip")
            unpack(file, where.with_name(where.name + "_unpacked"))
            inner = next((where.with_name(where.name + "_unpacked")).iterdir())
            if where.exists():
                shutil.rmtree(where)
            where.parent.mkdir(parents=True, exist_ok=True)
            inner.replace(where)
            shutil.rmtree(where.with_name(where.name + "_unpacked"))
            file.unlink()
        log(f"SETUP_STEP cosyvoice=source path={root} commit={COSYVOICE[1][:7]}")
    python = tp.venv_python(root)
    if not python.is_file():
        base = system_python() if mode == "installed" else None
        if base:
            run_logged([base, "-m", "venv", str(root / ".venv")], "venv")
        else:  # portable (or no Python 3.10/3.11 here): uv's own Python, kept in <folder>\python
            run_logged([str(get_uv(folder)), "venv", "--python", "3.11", "--seed", str(root / ".venv")], "venv",
                       env=uv_env(folder))
    marker = root / ".venv" / "npc_voice_requirements.ok"
    if not marker.is_file():
        run_logged([str(python), "-m", "pip", "install", "--disable-pip-version-check", "-r",
                    str(root / "requirements.txt")], "requirements", cwd=root)
        marker.write_text("ok\n", encoding="utf-8")
    model = root / "pretrained_models" / tp.COSYVOICE_MODEL
    if not (model / "llm.pt").is_file():
        code = ("import sys; from huggingface_hub import snapshot_download; "
                "snapshot_download(sys.argv[1], local_dir=sys.argv[2], allow_patterns=sys.argv[3].split(','))")
        run_logged([str(python), "-c", code, MODEL_REPO, str(model), ",".join(MODEL_FILES)], "model")
    gpu = shutil.which("nvidia-smi") is not None
    log(f"SETUP_INSTALLED name=cosyvoice path={root} model={model} mode={mode} "
        f"gpu={'nvidia' if gpu else 'none (slow: CPU)'}")


# ---------------------------------------------------------------- main

def interactive() -> bool:
    return bool(sys.stdin) and sys.stdin.isatty()


def ask(question: str, yes: bool) -> bool:
    if yes:
        return True
    if not interactive():
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def choose_install(args: argparse.Namespace) -> tuple[Path, str] | None:
    """Where and how to install: --dir and --mode, else asked; None if neither (nothing is installed)."""
    mode = args.mode
    if mode is None and interactive():
        answer = input("Install portable (everything in one folder, nothing else on this PC changes) or installed "
                       "(the programs' folders go on your PATH, UAssetGUI's mappings in %LOCALAPPDATA%, numpy "
                       "into this Python)? [p/i] ").strip().lower()
        mode = "installed" if answer.startswith("i") else "portable" if answer.startswith("p") else None
    if mode is None:
        return None
    folder = args.dir
    if folder is None and interactive():
        default = tp.default_install_dir(mode)
        answer = input(f"Install into which folder? [{default}] ").strip().strip('"')
        folder = Path(answer) if answer else default
    if folder is None:
        return None
    return Path(folder).expanduser().resolve(), mode


def project_settings(path: Path | None) -> dict[str, Any]:
    if not path:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    base = path.resolve().parent
    out = {}
    for key, value in data.items():
        if key in tp.PROGRAMS or key in ("game_dir", "cosyvoice_root", "model_dir"):
            out[key] = value if Path(value).is_absolute() else str((base / value).resolve())
    return out


def inside(path: Path, folders: list[Path]) -> bool:
    path = Path(path).resolve()
    return any(path == f.resolve() or f.resolve() in path.parents for f in folders)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only report what is found and missing")
    parser.add_argument("--yes", action="store_true", help="install without asking whether to")
    parser.add_argument("--dir", "--bin", dest="dir", type=Path,
                        help=f"where to install (asked if not given; portable default {tp.BIN})")
    parser.add_argument("--mode", choices=tp.INSTALL_MODES, help="portable or installed (asked if not given)")
    parser.add_argument("--cosyvoice", action="store_true", help="also install CosyVoice 3 if it isn't found")
    parser.add_argument("--no-cosyvoice", action="store_true", help="don't offer CosyVoice")
    parser.add_argument("--project", type=Path, help="a project file: its tool paths count as found")
    args = parser.parse_args(argv)
    if os.name != "nt":
        log("SETUP_NEEDS name=windows (the installer fetches Windows builds; install the programs by hand)")
        return 2
    tp.use_local_caches()
    try:
        report = tp.report(project_settings(args.project))
    except (OSError, ValueError) as exc:
        log(f"SETUP_ERROR project={args.project} error={exc}")
        return 2
    missing = []
    for name, found in report["programs"].items():
        if found["path"]:
            log(f"SETUP_FOUND name={name} path={found['path']} where={found['where']}")
        else:
            missing.append(name)
            log(f"SETUP_MISSING name={name}")
    log(f"SETUP_{'FOUND' if report['game_dir']['path'] else 'NEEDS'} name=game_dir "
        + (f"path={report['game_dir']['path']}" if report['game_dir']['path']
           else "(not found in Steam or the Xbox app: give game_dir in the project file)"))
    needs_numpy = not report["numpy"]
    log(f"SETUP_{'MISSING' if needs_numpy else 'FOUND'} name=numpy python={sys.executable}")
    cosy = report["cosyvoice"]
    log(f"SETUP_{'FOUND' if cosy['ok'] else 'MISSING'} name=cosyvoice "
        + (f"path={cosy['root']}" if cosy["ok"] else f"({cosy['problem']}; optional, for generated voices)"))
    dumped = None if report["mappings"]["ok"] else find_dumped_mappings()
    want_cosy = not args.check and not cosy["ok"] and not args.no_cosyvoice and (
        args.cosyvoice or ask("Install CosyVoice 3 for generated voices (about 12 GB download)?", False))
    failures = 0
    choice = None
    if not args.check and (missing or needs_numpy or want_cosy):
        choice = choose_install(args)
        if choice is None:
            log("SETUP_NEEDS name=install_choice (nothing installed: say where and how, --dir <folder> --mode "
                "portable|installed, or choose them on the page's Setup tab)")
        else:
            log(f"SETUP_CHOICE dir={choice[0]} mode={choice[1]}")
    folder, mode = choice if choice else (None, None)
    things = missing + (["numpy"] if needs_numpy else [])
    if folder and things and ask(f"Install {', '.join(things)} into {folder} ({mode})?", args.yes):
        folder.mkdir(parents=True, exist_ok=True)
        tp.remember_install(folder, mode)
        for name in missing:
            try:
                install_program(name, folder, mode)
            except (OSError, SetupError, ValueError) as exc:
                failures += 1
                log(f"SETUP_FAILED name={name} error={exc}")
        if needs_numpy:
            try:
                install_numpy(folder, mode)
            except (OSError, SetupError) as exc:
                failures += 1
                log(f"SETUP_FAILED name=numpy error={exc}")
    if not args.check and dumped:
        target = tp.mappings_path()
        # a portable UAssetGUI (or one in a folder setup made) keeps them beside it; else they go in
        # %LOCALAPPDATA%\UAssetGUI: only with "installed" chosen, or asked
        if inside(target, [tp.ROOT, *tp.install_dirs()]) or (mode or args.mode) == "installed" or \
                ask(f"Copy the game's mappings into {target.parent} (UAssetGUI's folder outside this tool)?", False):
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dumped, target)
            log(f"SETUP_INSTALLED name=mappings path={target} from={dumped}")
        else:
            log(f"SETUP_NEEDS name=mappings_copy from={dumped} to={target} (outside this tool: choose installed, "
                f"or copy it yourself)")
    if tp.mappings_path().is_file():
        log(f"SETUP_FOUND name=mappings path={tp.mappings_path()}")
    elif not dumped:
        log(f"SETUP_NEEDS name=mappings path={tp.mappings_path()} how=with UE4SS installed, start the game, load a "
            f"save, press Ctrl+Numpad 6, then run setup again (it copies the dumped Mappings.usmap)")
    if not report["dotnet8"]:
        log(f"SETUP_NEEDS name=dotnet8 for=UAssetGUI get={DOTNET8}")
    if want_cosy and folder:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            tp.remember_install(folder, mode)
            install_cosyvoice(folder, mode)
        except (OSError, SetupError, ValueError, StopIteration) as exc:
            failures += 1
            log(f"SETUP_FAILED name=cosyvoice error={exc} (run setup again to resume)")
    final = tp.report(project_settings(args.project))
    still = [n for n, f in final["programs"].items() if not f["path"]]
    still += [] if final["numpy"] else ["numpy"]
    still += [] if final["mappings"]["ok"] else ["mappings"]
    still += [] if final["dotnet8"] else ["dotnet8"]
    log(f"SETUP_DONE missing={','.join(still) or 'none'} cosyvoice={'yes' if final['cosyvoice']['ok'] else 'no'} "
        f"failed={failures}")
    return 1 if failures or still else 0


if __name__ == "__main__":
    raise SystemExit(main())
