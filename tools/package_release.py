r"""Packages Custom Dialogue for release: the Nexus zip, the Nexus description, and a clean GitHub copy.

  python -I tools\package_release.py [--out DIR] [--github DIR] [--repo-url URL] [--author "Name <email>"]

- The public files: the files git tracks or would add (not ignored), without STATUS.md (working
  notes), plus the reference voices (references\*\*.wav and .flac: not in git, downloaded data with
  their own licences, named in each folder's source.txt).
- The Nexus zip: <out>\Custom Dialogue <version>.zip, all in one folder "Custom Dialogue\", without
  tests\ and .gitignore. The version is the VERSION file's.
- The Nexus description: <out>\Custom Dialogue - Nexus description.txt, README.md in Nexus BBCode.
  Links to the tool's own files (docs/GUIDE.md) point into the GitHub repo (--repo-url, default
  REPO_URL; empty: they name the file in the download).
- The Nexus upload: the tool is downloaded from GitHub only, so Nexus gets a pointer, <out>\Custom
  Dialogue <version> - download from GitHub.txt, and the same file zipped (Nexus takes archives).
- The GitHub copy (default <out>\github\Custom-Dialogue): the public files with the tests, in a git
  repo of its own, without this one's history. Its old files are replaced and its .git kept, so a
  later version is a new commit on top. It is committed only with --author, so the commit carries the
  name you choose; otherwise the files are left staged.

<out> is the workspace's releases\CustomDialogue when the tool sits in a mods\ folder beside one,
else the tool's dist\ folder. Logs PACKAGE_FILES, PACKAGE_ZIP, PACKAGE_NEXUS, PACKAGE_POINTER,
PACKAGE_GITHUB and PACKAGE_DONE. Standard library only.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "Custom Dialogue"
REPO_URL = "https://github.com/DerHeimataerde/Oblivion-Remastered---Custom-Dialogue"
PRIVATE = {"STATUS.md"}  # working notes: not in a release
NOT_FOR_NEXUS = ("tests/", ".gitignore")
VOICE_AUDIO = (".wav", ".flac")


def version(root: Path = ROOT) -> str:
    try:
        return (root / "VERSION").read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


def default_out(root: Path = ROOT) -> Path:
    releases = root.parent.parent / "releases"
    return releases / "CustomDialogue" if root.parent.name == "mods" and releases.is_dir() else root / "dist"


# ---------------------------------------------------------------- files

def git_files(root: Path) -> list[str]:
    """What git tracks or would add (not ignored), that is still on disk."""
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root,
                         capture_output=True, check=True).stdout.decode("utf-8")
    return [f for f in out.split("\0") if f and (root / f).is_file()]


def public_files(root: Path, listed: list[str]) -> list[str]:
    files = {f for f in listed if f not in PRIVATE and not f.startswith(("dist/", "out/"))}
    refs = root / "references"
    if refs.is_dir():
        files |= {p.relative_to(root).as_posix() for p in refs.rglob("*") if p.suffix.lower() in VOICE_AUDIO}
    return sorted(files)


def nexus_files(files: list[str]) -> list[str]:
    return [f for f in files if not f.startswith(NOT_FOR_NEXUS)]


def public_gitignore(text: str) -> str:
    """The GitHub copy's .gitignore: the reference voices are in that repo, so they aren't ignored."""
    return "".join(line for line in text.splitlines(keepends=True) if not line.startswith("references/"))


# ---------------------------------------------------------------- Markdown to Nexus BBCode

def inline(text: str, repo_url: str = "") -> str:
    codes: list[str] = []

    def keep(m: re.Match) -> str:
        codes.append(m.group(1))
        return f"\x00{len(codes) - 1}\x00"

    def link(m: re.Match) -> str:
        words, target = m.group(1), m.group(2)
        if re.match(r"https?://", target):
            return f"[url={target}]{words}[/url]"
        if repo_url:
            return f"[url={repo_url.rstrip('/')}/blob/main/{target}]{words}[/url]"
        return f"{words} ({target.replace('/', chr(92))} in the download)"

    t = re.sub(r"`([^`]+)`", keep, text)
    t = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, t)
    t = re.sub(r"\*\*(.+?)\*\*", r"[b]\1[/b]", t)
    t = re.sub(r"(?<![\w*])\*(?![\s*])(.+?)(?<![\s*])\*(?![\w*])", r"[i]\1[/i]", t)
    t = re.sub(r"(?<![=\w])(https?://[^\s\[\]<>]*[^\s\[\]<>.,;:)])", r"[url]\1[/url]", t)
    return re.sub("\x00(\\d+)\x00", lambda m: f"[font=Courier New]{codes[int(m.group(1))]}[/font]", t)


def md_to_bbcode(md: str, repo_url: str = "") -> str:
    """The README's Markdown as Nexus BBCode: headings, paragraphs (their lines joined: Nexus keeps a
    line break as one), lists (nested by indent), code blocks, bold, italics, code, links, bare URLs."""
    blocks: list[str] = []
    para: list[str] = []
    lst: list[str] = []  # the open list's lines
    stack: list[tuple[int, str]] = []  # (indent, "list" | "list=1")
    item: list[str] | None = None
    fence: list[str] | None = None
    blank = False

    def flush_para() -> None:
        if para:
            blocks.append(inline(" ".join(para), repo_url))
            para.clear()

    def flush_item() -> None:
        nonlocal item
        if item is not None:
            lst.append("[*]" + inline("".join(item).strip(), repo_url))
            item = None

    def close_to(indent: int) -> None:
        flush_item()
        while stack and stack[-1][0] > indent:
            lst.append("[/list]")
            stack.pop()

    def close_lists() -> None:
        close_to(-1)
        if lst:
            blocks.append("\n".join(lst))
            lst.clear()

    for line in md.replace("\r\n", "\n").split("\n"):
        if fence is not None:
            if line.strip().startswith("```"):
                blocks.append("[code]" + "\n".join(fence) + "[/code]")
                fence = None
            else:
                fence.append(line)
            continue
        if line.strip().startswith("```"):
            flush_para()
            close_lists()
            fence = []
            continue
        heading = re.match(r"^(#{1,6}) +(.*)$", line)
        if heading:
            flush_para()
            close_lists()
            size = {1: 6, 2: 5, 3: 4}.get(len(heading.group(1)), 3)
            blocks.append(f"[size={size}][b]{inline(heading.group(2), repo_url)}[/b][/size]")
            continue
        if line.strip() in ("---", "***"):
            flush_para()
            close_lists()
            blocks.append("[line]")
            continue
        if not line.strip():
            flush_para()
            blank = True
            continue
        bullet = re.match(r"^( *)([-*]|\d+\.) +(.*)$", line)
        if bullet:
            flush_para()
            indent, tag = len(bullet.group(1)), "list=1" if bullet.group(2)[0].isdigit() else "list"
            close_to(indent)
            if stack and stack[-1][0] == indent and stack[-1][1] != tag:  # a list of the other kind
                lst.append("[/list]")
                stack.pop()
            if not stack or stack[-1][0] < indent:
                lst.append(f"[{tag}]")
                stack.append((indent, tag))
            item, blank = [bullet.group(3)], False
            continue
        if stack and line.startswith("  "):  # more of the item, or a paragraph of it after a blank line
            if item is None:
                item = []
            item.append(("\n" if blank else " ") + line.strip())
            blank = False
            continue
        close_lists()
        para.append(line.strip())
        blank = False
    flush_para()
    close_lists()
    return "\n\n".join(blocks) + "\n"


# ---------------------------------------------------------------- outputs

def make_zip(root: Path, files: list[str], dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(root / f, f"{NAME}/{f}")
    return dest


def git(folder: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True, check=True)


def github_copy(root: Path, files: list[str], dest: Path, author: str = "") -> dict:
    """The public files in a repo of their own at dest (its .git kept between versions)."""
    dest = dest.resolve()
    if dest == root.resolve() or root.resolve() in dest.parents:
        raise SystemExit(f"package_release: the GitHub copy can't go inside the tool's own folder ({dest})")
    dest.mkdir(parents=True, exist_ok=True)
    for child in dest.iterdir():
        if child.name == ".git":
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    for f in files:
        (dest / f).parent.mkdir(parents=True, exist_ok=True)
        if f == ".gitignore":
            (dest / f).write_text(public_gitignore((root / f).read_text(encoding="utf-8")), encoding="utf-8")
        else:
            shutil.copy2(root / f, dest / f)
    if not (dest / ".git").exists():
        git(dest, "init", "-q")
        git(dest, "symbolic-ref", "HEAD", "refs/heads/main")
    git(dest, "add", "-A")
    changed = bool(git(dest, "status", "--porcelain").stdout.strip())
    committed = False
    if author and changed:
        m = re.match(r"^\s*(.+?)\s*<([^>]+)>\s*$", author)
        if not m:
            raise SystemExit('package_release: --author must read "Name <email>"')
        git(dest, "-c", f"user.name={m.group(1)}", "-c", f"user.email={m.group(2)}", "commit", "-q",
            "-m", f"{NAME} {version(root)}")
        committed = True
    return {"dest": dest, "changed": changed, "committed": committed}


def pointer_text(ver: str, repo_url: str) -> str:
    """The Nexus upload: where to get the tool (it is downloaded from GitHub only)."""
    url = repo_url.rstrip("/")
    return (f"{NAME} {ver}\r\n\r\n"
            f"{NAME} is downloaded from GitHub, not from Nexus. Get the latest release here:\r\n"
            f"  {url}/releases/latest\r\n\r\n"
            f"Download the zip under Assets, unzip it anywhere (not into the game's folder or MO2's mods\r\n"
            f"folder) and run \"Start {NAME}.bat\". The README there explains the setup:\r\n"
            f"  {url}\r\n\r\n"
            f"This file is only a pointer, not a mod: don't install it with a mod manager.\r\n")


def make_pointer(out: Path, ver: str, repo_url: str) -> tuple[Path, Path]:
    text = out / f"{NAME} {ver} - download from GitHub.txt"
    text.parent.mkdir(parents=True, exist_ok=True)
    text.write_bytes(pointer_text(ver, repo_url).encode("utf-8"))
    zipped = text.with_suffix(".zip")
    with zipfile.ZipFile(zipped, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(text, text.name)
    return text, zipped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, help="where the zip and the description go (default: see above)")
    parser.add_argument("--github", type=Path, help="the GitHub copy's folder (default <out>\\github\\Custom-Dialogue)")
    parser.add_argument("--repo-url", default=REPO_URL, help="the GitHub repo's address (default %(default)s; "
                        "empty: no links into it, no Nexus pointer)")
    parser.add_argument("--author", default="", help='commit the GitHub copy as "Name <email>"')
    args = parser.parse_args(argv)
    ver = version()
    out = args.out or default_out()
    files = public_files(ROOT, git_files(ROOT))
    nexus = nexus_files(files)
    print(f"PACKAGE_FILES version={ver} public={len(files)} nexus={len(nexus)} left_out={sorted(PRIVATE)}")
    zipped = make_zip(ROOT, nexus, out / f"{NAME} {ver}.zip")
    print(f"PACKAGE_ZIP file={zipped} files={len(nexus)} bytes={zipped.stat().st_size} for=github_release")
    description = out / f"{NAME} - Nexus description.txt"
    description.write_text(md_to_bbcode((ROOT / "README.md").read_text(encoding="utf-8"), args.repo_url),
                           encoding="utf-8")
    print(f"PACKAGE_NEXUS file={description} chars={len(description.read_text(encoding='utf-8'))}"
          f" links={'repo' if args.repo_url else 'download'}")
    if args.repo_url:
        text, zipped_text = make_pointer(out, ver, args.repo_url)
        print(f"PACKAGE_POINTER file={text} zip={zipped_text} to={args.repo_url.rstrip('/')}/releases/latest")
    else:
        print("PACKAGE_POINTER skipped=no_repo_url")
    gh = github_copy(ROOT, files, args.github or out / "github" / "Custom-Dialogue", args.author)
    print(f"PACKAGE_GITHUB folder={gh['dest']} files={len(files)} changed={gh['changed']} "
          f"committed={gh['committed']}" + ("" if gh["committed"] or not gh["changed"] else
                                             ' (staged: commit there with git commit -m "Custom Dialogue '
                                             f'{ver}", as the name you want shown)'))
    print(f"PACKAGE_DONE version={ver}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
