"""Where npc_voice's programs, files and Pythons are.

Each is looked for, in order: the project's setting; the tool's own bin folder; the folders
setup_tools.py installed into (settings/setup.json); the folders in the NPC_VOICE_TOOLS
environment variable; C:/Tools; a "uetools" folder beside one of the tool's parent folders; PATH.
Standard library only.

The tool is portable: what it downloads, and every cache of the programs it runs (pip, Hugging
Face, ModelScope, torch, uv), goes in its own cache folder (use_local_caches), and the page's
state in its settings folder. Only setup_tools.py installs anything, where the user says.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
BIN = ROOT / "bin"  # the default place for a portable install
CACHE = ROOT / "cache"  # downloads and caches, and temporary files of our own
SETTINGS = ROOT / "settings"  # the page's state; setup.json: where setup_tools.py installed things
SETUP_FILE = SETTINGS / "setup.json"
INSTALL_MODES = ("portable", "installed")
UASSETGUI_PORTABLE_NOTE = '{"_note": "UAssetGUI portable mode: its data (Mappings) in this Data folder. Made by npc_voice setup."}\n'

# setting -> the program's file name
PROGRAMS = {
    "ffmpeg": "ffmpeg.exe",
    "vgmstream": "vgmstream-cli.exe",
    "repak": "repak.exe",
    "retoc": "retoc.exe",
    "uassetgui": "UAssetGUI.exe",
}
GAME_ESM = Path("OblivionRemastered/Content/Dev/ObvData/Data/Oblivion.esm")
COSYVOICE_MODEL = "Fun-CosyVoice3-0.5B"


def version() -> str:
    """The tool's version, from its VERSION file ("dev" without one)."""
    try:
        return (ROOT / "VERSION").read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


def local_cache_env() -> dict[str, str]:
    """Environment variables that keep the caches of pip, Hugging Face, ModelScope, torch, uv and
    friends in the tool's cache folder."""
    return {"PIP_CACHE_DIR": str(CACHE / "pip"), "HF_HOME": str(CACHE / "huggingface"),
            "MODELSCOPE_CACHE": str(CACHE / "modelscope"), "TORCH_HOME": str(CACHE / "torch"),
            "XDG_CACHE_HOME": str(CACHE / "xdg"), "UV_CACHE_DIR": str(CACHE / "uv"),
            "MPLCONFIGDIR": str(CACHE / "matplotlib"), "NUMBA_CACHE_DIR": str(CACHE / "numba"),
            "TRITON_CACHE_DIR": str(CACHE / "triton")}


def use_local_caches() -> None:
    """Point this process's (and its children's) caches into the tool's cache folder. A variable
    you have set yourself is left alone."""
    for name, value in local_cache_env().items():
        os.environ.setdefault(name, value)


def temp_dir(prefix: str) -> Path:
    """A new temporary folder of our own, in the cache folder."""
    import tempfile
    (CACHE / "tmp").mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=CACHE / "tmp"))


def setup_installs() -> list[dict[str, str]]:
    """[{dir, mode}] of the folders setup_tools.py installed into, newest first."""
    try:
        data = json.loads(SETUP_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [i for i in data.get("installs", []) if isinstance(i, dict) and i.get("dir") and
            i.get("mode") in INSTALL_MODES]


def remember_install(folder: Path, mode: str) -> None:
    installs = [i for i in setup_installs() if Path(i["dir"]).resolve() != Path(folder).resolve()]
    SETTINGS.mkdir(parents=True, exist_ok=True)
    SETUP_FILE.write_text(json.dumps({"installs": [{"dir": str(Path(folder).resolve()), "mode": mode}] + installs},
                                     indent=1), encoding="utf-8")


def install_dirs() -> list[Path]:
    return [Path(i["dir"]) for i in setup_installs()]


def default_install_dir(mode: str) -> Path:
    """Portable: the tool's bin folder. Installed: the user's programs folder."""
    if mode == "installed":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Programs" / "NPC Voice tools"
    return BIN


def uassetgui_portable(exe: Path | str | None) -> bool:
    """UAssetGUI keeps its data (Mappings) in a Data folder beside it when Data/config.json there
    mentions UAssetGUI; else in %LOCALAPPDATA%/UAssetGUI."""
    if not exe:
        return False
    config = Path(exe).parent / "Data" / "config.json"
    try:
        return config.is_file() and "UAssetGUI" in config.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def make_uassetgui_portable(exe: Path) -> Path:
    data = Path(exe).parent / "Data"
    (data / "Mappings").mkdir(parents=True, exist_ok=True)
    if not uassetgui_portable(exe):
        (data / "config.json").write_text(UASSETGUI_PORTABLE_NOTE, encoding="utf-8")
    return data


def mappings_path(uassetgui: Path | str | None = None) -> Path:
    """The usmap UAssetGUI reads for the mappings name 'OblivionRemastered': in its Data folder when
    it is portable, else in %LOCALAPPDATA%/UAssetGUI."""
    exe = Path(uassetgui) if uassetgui else find_program("uassetgui")[0]
    if uassetgui_portable(exe):
        return Path(exe).parent / "Data" / "Mappings" / "OblivionRemastered.usmap"
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "UAssetGUI" / "Mappings" / "OblivionRemastered.usmap"


def _extra_dirs() -> list[Path]:
    dirs = install_dirs()
    dirs += [Path(p) for p in os.environ.get("NPC_VOICE_TOOLS", "").split(os.pathsep) if p]
    dirs.append(Path("C:/Tools"))
    for parent in list(ROOT.parents)[:4]:
        dirs.append(parent / "uetools")
        dirs.append(parent / "shared" / "uetools")
    return dirs


def _search(folder: Path, name: str, depth: int = 3) -> Path | None:
    """`name` in `folder` or up to `depth` folders below it (unpacked zips nest: ffmpeg/x/bin)."""
    if not folder.is_dir():
        return None
    level = [folder]
    for _ in range(depth + 1):
        nxt = []
        for d in level:
            hit = d / name
            if hit.is_file():
                return hit
            try:
                nxt += sorted(p for p in d.iterdir() if p.is_dir() and not p.name.startswith((".", "_")))
            except OSError:
                pass
        level = nxt
    return None


def find_program(setting: str, given: Path | str | None = None) -> tuple[Path | None, str]:
    """(path, where it was found) for one of PROGRAMS; (None, "") if nowhere."""
    if given:
        path = Path(given)
        return (path, "project") if path.is_file() else (None, "")
    name = PROGRAMS[setting]
    hit = _search(BIN / setting, name) or _search(BIN, name, 0)
    if hit:
        return hit, "bin"
    for folder in _extra_dirs():
        hit = _search(folder / setting, name, 2) or _search(folder, name, 0)
        if hit:
            return hit, str(folder)
    which = shutil.which(name) or shutil.which(Path(name).stem)
    return (Path(which), "PATH") if which else (None, "")


# ---------------------------------------------------------------- the game

def _steam_libraries() -> list[Path]:
    roots = []
    try:
        import winreg

        for hive, key in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    for value in ("SteamPath", "InstallPath"):
                        try:
                            roots.append(Path(winreg.QueryValueEx(k, value)[0]))
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass
    roots.append(Path("C:/Program Files (x86)/Steam"))
    libraries = []
    for root in roots:
        vdf = root / "steamapps" / "libraryfolders.vdf"
        if vdf.is_file():
            text = vdf.read_text(encoding="utf-8", errors="replace")
            libraries += [Path(m.replace("\\\\", "\\")) for m in re.findall(r'"path"\s+"([^"]+)"', text)]
        libraries.append(root)
    return libraries


def is_game_dir(path: Path | None) -> bool:
    return bool(path) and (Path(path) / GAME_ESM).is_file()


def find_game_dir(given: Path | str | None = None) -> tuple[Path | None, str]:
    """The Oblivion Remastered install folder: the one given, Steam's, or an Xbox app install."""
    if given:
        return (Path(given), "project") if is_game_dir(Path(given)) else (None, "")
    for library in _steam_libraries():
        path = library / "steamapps" / "common" / "Oblivion Remastered"
        if is_game_dir(path):
            return path, "Steam"
    for drive in "CDEFGH":
        for path in (Path(f"{drive}:/XboxGames/The Elder Scrolls IV- Oblivion Remastered/Content"),
                     Path(f"{drive}:/XboxGames/Oblivion Remastered/Content")):
            if is_game_dir(path):
                return path, "Xbox app"
    return None, ""


def game_pak(game_dir: Path) -> Path:
    """The game's main pak (OblivionRemastered-Windows.pak on Steam; other stores may name it differently)."""
    paks = game_dir / "OblivionRemastered" / "Content" / "Paks"
    steam = paks / "OblivionRemastered-Windows.pak"
    if steam.is_file() or not paks.is_dir():
        return steam
    others = sorted(paks.glob("OblivionRemastered-*.pak"), key=lambda p: -p.stat().st_size)
    return others[0] if others else steam


def game_running() -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq OblivionRemastered*"], capture_output=True,
                             text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "oblivionremastered" in out.lower()


# ---------------------------------------------------------------- Mod Organizer 2

MO2_INI = "ModOrganizer.ini"


def _ini_value(text: str, section: str, key: str) -> str:
    """One value of a Qt-style ini (MO2's): @ByteArray(...) unwrapped, doubled backslashes undone."""
    current = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
        elif current == section and line.partition("=")[0].strip() == key:
            value = line.partition("=")[2].strip()
            if value.startswith("@ByteArray(") and value.endswith(")"):
                value = value[len("@ByteArray("):-1]
            return value.replace("\\\\", "\\").strip('"')
    return ""


def mo2_instance(folder: Path) -> dict[str, Any] | None:
    """An MO2 instance folder (it holds ModOrganizer.ini) that manages Oblivion Remastered: its mods
    folder (Settings mod_directory, %BASE_DIR% = Settings base_directory or the instance folder)."""
    ini = folder / MO2_INI
    try:
        text = ini.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    game = _ini_value(text, "General", "gameName")
    if "oblivion remastered" not in game.lower():
        return None
    base = Path(_ini_value(text, "Settings", "base_directory") or folder)
    mods = _ini_value(text, "Settings", "mod_directory").replace("%BASE_DIR%", str(base))
    mods_dir = Path(mods) if mods else base / "mods"
    if not mods_dir.is_dir():
        return None
    return {"instance": folder, "mods": mods_dir, "game": game,
            "exe": folder / "ModOrganizer.exe" if (folder / "ModOrganizer.exe").is_file() else None}


def _nxm_handler_dir() -> Path | None:
    """The folder of the program registered for nxm:// links (MO2's nxmhandler.exe), or None."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\nxm\shell\open\command") as k:
            command = winreg.QueryValueEx(k, "")[0]
    except (ImportError, OSError):
        return None
    m = re.match(r'\s*"([^"]+)"|\s*(\S+)', command or "")
    exe = (m.group(1) or m.group(2)) if m else ""
    return Path(exe).parent if exe else None


def find_mo2(hints: list[Path] | None = None) -> tuple[dict[str, Any] | None, str]:
    """The MO2 instance for Oblivion Remastered, and how it was found: a folder above one of the
    project's paths (e.g. the NPC's plugin in MO2's mods), the nxm link handler's folder (a portable
    MO2), or a global instance in %LOCALAPPDATA%/ModOrganizer."""
    for hint in hints or []:
        for folder in list(Path(hint).parents)[:6]:
            found = mo2_instance(folder)
            if found:
                return found, f"above {hint}"
    handler = _nxm_handler_dir()
    if handler:
        found = mo2_instance(handler)
        if found:
            return found, "MO2's nxm link handler"
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "ModOrganizer"
    if local.is_dir():
        for folder in sorted(p for p in local.iterdir() if p.is_dir()):
            found = mo2_instance(folder)
            if found:
                return found, f"MO2 instance {folder.name}"
    return None, ""


def mo2_running() -> bool:
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq ModOrganizer.exe"], capture_output=True,
                             text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "modorganizer.exe" in out.lower()


# ---------------------------------------------------------------- Pythons

def numpy_lib(base: Path | None = None) -> Path:
    """Where a portable setup installs numpy for this Python version (outside site-packages, so
    'python -I' sees it): <install folder>/pylib-cpXY."""
    return (base or BIN) / f"pylib-cp{sys.version_info[0]}{sys.version_info[1]}"


def ensure_numpy_path() -> bool:
    """Make numpy importable if it is installed in this Python or in a numpy_lib(); True if it is."""
    if importlib.util.find_spec("numpy"):
        return True
    for base in [BIN, *install_dirs()]:
        lib = numpy_lib(base)
        if (lib / "numpy").is_dir():
            sys.path.insert(0, str(lib))
            importlib.invalidate_caches()
            return importlib.util.find_spec("numpy") is not None
    return False


def venv_python(root: Path) -> Path:
    return root / ".venv" / "Scripts" / "python.exe"


def find_cosyvoice(root: Path | str | None = None, model: Path | str | None = None) -> dict[str, Any]:
    """{root, model, python, ok, problem}: a CosyVoice 3 checkout with its venv and model."""
    candidates = [Path(root)] if root else [BIN / "CosyVoice"] + [p / "CosyVoice" for p in _extra_dirs()] + [
        parent / "shared" / "CosyVoice" for parent in list(ROOT.parents)[:4]]
    for cand in candidates:
        if not (cand / "cosyvoice" / "cli").is_dir():
            continue
        model_dir = Path(model) if model else cand / "pretrained_models" / COSYVOICE_MODEL
        python = venv_python(cand)
        problem = ("" if python.is_file() and (model_dir / "llm.pt").is_file()
                   else "no .venv" if not python.is_file() else f"no model in {model_dir}")
        return {"root": cand, "model": model_dir, "python": python, "ok": not problem, "problem": problem}
    return {"root": None, "model": None, "python": None, "ok": False, "problem": "not installed"}


def dotnet_desktop_8() -> bool:
    """UAssetGUI needs the .NET 8 desktop runtime."""
    try:
        out = subprocess.run(["dotnet", "--list-runtimes"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(re.search(r"Microsoft\.WindowsDesktop\.App 8\.", out))


def report(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Everything at once, for setup_tools.py and the web UI."""
    settings = settings or {}
    programs = {}
    for setting in PROGRAMS:
        path, where = find_program(setting, settings.get(setting))
        programs[setting] = {"path": str(path) if path else None, "where": where}
    game, game_where = find_game_dir(settings.get("game_dir"))
    cosy = find_cosyvoice(settings.get("cosyvoice_root"), settings.get("model_dir"))
    usmap = mappings_path(programs["uassetgui"]["path"])
    return {
        "programs": programs,
        "mappings": {"path": str(usmap), "ok": usmap.is_file(),
                     "portable": uassetgui_portable(programs["uassetgui"]["path"])},
        "cache": str(CACHE), "installs": setup_installs(),
        "dotnet8": dotnet_desktop_8(),
        "numpy": ensure_numpy_path(),
        "game_dir": {"path": str(game) if game else None, "where": game_where},
        "cosyvoice": {k: (str(v) if isinstance(v, Path) else v) for k, v in cosy.items()},
        "python": sys.executable,
    }
