#!/usr/bin/env python3
"""Inventory and validate custom voiced dialogue asset mappings."""

from __future__ import annotations

import argparse
import json
import re
import struct
import subprocess
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any


class DialogueError(Exception):
    """An invalid plugin, manifest, or asset mapping."""


@dataclass(frozen=True)
class Record:
    signature: bytes
    form_id: int
    flags: int
    subrecords: tuple[tuple[bytes, bytes], ...]

    def get_all(self, signature: bytes) -> list[bytes]:
        return [value for key, value in self.subrecords if key == signature]

    def editor_id(self) -> str:
        values = self.get_all(b"EDID")
        return _decode(values[0]) if values else ""


@dataclass(frozen=True)
class Group:
    label: bytes
    group_type: int
    children: tuple[Record | Group, ...]


Node = Record | Group


def _decode(value: bytes) -> str:
    return value.split(b"\0", 1)[0].decode("latin-1")


def _parse_subrecords(data: bytes, start: int, end: int) -> tuple[tuple[bytes, bytes], ...]:
    result: list[tuple[bytes, bytes]] = []
    offset = start
    extended_size: int | None = None
    while offset < end:
        if end - offset < 6:
            raise DialogueError("truncated ESP subrecord header")
        signature = data[offset : offset + 4]
        size = struct.unpack_from("<H", data, offset + 4)[0]
        offset += 6
        if signature == b"XXXX":
            if size != 4 or end - offset < 4:
                raise DialogueError("invalid XXXX extended-size subrecord")
            extended_size = struct.unpack_from("<I", data, offset)[0]
            offset += 4
            continue
        if extended_size is not None:
            size = extended_size
            extended_size = None
        if size > end - offset:
            raise DialogueError(f"subrecord {signature!r} extends past its record")
        result.append((signature, data[offset : offset + size]))
        offset += size
    if extended_size is not None:
        raise DialogueError("XXXX subrecord has no following data subrecord")
    return tuple(result)


def _parse_nodes(data: bytes, start: int, end: int) -> tuple[Node, ...]:
    nodes: list[Node] = []
    offset = start
    while offset < end:
        if end - offset < 8:
            raise DialogueError("truncated ESP node header")
        signature = data[offset : offset + 4]
        size = struct.unpack_from("<I", data, offset + 4)[0]
        if signature == b"GRUP":
            if size < 20 or size > end - offset:
                raise DialogueError("invalid ESP group size")
            label = data[offset + 8 : offset + 12]
            group_type = struct.unpack_from("<i", data, offset + 12)[0]
            children = _parse_nodes(data, offset + 20, offset + size)
            nodes.append(Group(label, group_type, children))
            offset += size
            continue
        if end - offset < 20 or size > end - offset - 20:
            raise DialogueError(f"invalid {signature!r} record size")
        flags, form_id = struct.unpack_from("<II", data, offset + 8)
        body_start = offset + 20
        body_end = body_start + size
        body = data[body_start:body_end]
        if flags & 0x40000:
            if len(body) < 4:
                raise DialogueError(f"compressed {signature!r} record has no size prefix")
            expected_size = struct.unpack_from("<I", body)[0]
            try:
                body = zlib.decompress(body[4:])
            except zlib.error as exc:
                raise DialogueError(f"cannot decompress {signature!r} record: {exc}") from exc
            if len(body) != expected_size:
                raise DialogueError(f"decompressed {signature!r} record has the wrong size")
        subrecords = _parse_subrecords(body, 0, len(body))
        nodes.append(Record(signature, form_id, flags, subrecords))
        offset = body_end
    return tuple(nodes)


def parse_plugin(data: bytes) -> tuple[Node, ...]:
    if not data:
        raise DialogueError("plugin is empty")
    return _parse_nodes(data, 0, len(data))


def _find_groups(nodes: tuple[Node, ...], label: bytes) -> list[Group]:
    found: list[Group] = []
    for node in nodes:
        if isinstance(node, Group):
            if node.label == label:
                found.append(node)
            found.extend(_find_groups(node.children, label))
    return found


def _records(nodes: tuple[Node, ...]) -> list[Record]:
    found: list[Record] = []
    for node in nodes:
        if isinstance(node, Record):
            found.append(node)
        else:
            found.extend(_records(node.children))
    return found


def inventory_plugin(data: bytes, plugin_name: str) -> dict[str, Any]:
    nodes = parse_plugin(data)
    dialogue_groups = _find_groups(nodes, b"DIAL")
    if not dialogue_groups:
        raise DialogueError("plugin has no DIAL group")

    quest_editor_ids = {
        record.form_id: record.editor_id()
        for record in _records(nodes)
        if record.signature == b"QUST" and record.editor_id()
    }
    entries: list[dict[str, Any]] = []
    seen_form_ids: set[int] = set()
    for dialogue_group in dialogue_groups:
        current_topic = ""
        for node in dialogue_group.children:
            if isinstance(node, Record) and node.signature == b"DIAL":
                current_topic = node.editor_id()
                continue
            if not isinstance(node, Group) or node.group_type != 7:
                continue
            if not current_topic:
                raise DialogueError("found INFO group before a DIAL topic record")
            for info in node.children:
                if not isinstance(info, Record) or info.signature != b"INFO":
                    continue
                if info.form_id in seen_form_ids:
                    raise DialogueError(f"duplicate INFO form ID 0x{info.form_id:08X}")
                seen_form_ids.add(info.form_id)
                quest_values = info.get_all(b"QSTI")
                if quest_values and len(quest_values[0]) != 4:
                    raise DialogueError(f"INFO 0x{info.form_id:08X} has an invalid QSTI subrecord")
                quest_id = struct.unpack("<I", quest_values[0])[0] if quest_values else None
                quest_editor_id = quest_editor_ids.get(quest_id, "") if quest_id is not None else ""
                expected_voice_filename = (
                    f"{quest_editor_id}_{current_topic}_{info.form_id & 0xFFFFFF:08X}_1.mp3"
                    if quest_editor_id
                    else ""
                )
                entries.append(
                    {
                        "form_id": f"{info.form_id:08X}",
                        "syncmap_id": f"{info.form_id & 0xFFFFFF:06X}",
                        "topic_editor_id": current_topic,
                        "quest_editor_id": quest_editor_id,
                        "expected_voice_filename": expected_voice_filename,
                        "info_editor_id": info.editor_id(),
                        "response_texts": [_decode(value) for value in info.get_all(b"NAM1")],
                        "enabled": False,
                        "dialogue_asset": "",
                        "voice_event_asset": "",
                        "voice_files": [],
                    }
                )
    if not entries:
        raise DialogueError("plugin has no INFO records under its DIAL group")
    return {
        "format": "custom-dialogue-voice-manifest",
        "version": 1,
        "plugin": Path(plugin_name).name,
        "entries": entries,
    }


def _validate_object_path(
    value: Any, prefix: str, field: str, require_object_suffix: bool = True
) -> str:
    if not isinstance(value, str) or not value.startswith(prefix):
        raise DialogueError(f"{field} must start with {prefix}")
    if "\\" in value or any(part in ("", ".", "..") for part in value.split("/")[1:]):
        raise DialogueError(f"{field} contains an invalid package path")
    package, separator, object_name = value.rpartition(".")
    if not separator and not require_object_suffix:
        return value
    if not separator or not package or not object_name or object_name != package.rsplit("/", 1)[-1]:
        raise DialogueError(f"{field} must be a full UE object path ending in .<object name>")
    return value


def _asset_package_path(object_path: str) -> str:
    package = object_path.rsplit(".", 1)[0] if "." in object_path else object_path
    return "OblivionRemastered/Content/" + package.removeprefix("/Game/") + ".uasset"


def _bank_package_path(event_path: str) -> str:
    event_name = event_path.rsplit(".", 1)[0].rsplit("/", 1)[-1]
    return f"OblivionRemastered/Content/WwiseAudio/Event/English(US)/{event_name}.bnk"


def _normalized_asset_index(lines: str) -> set[str]:
    index: set[str] = set()
    pattern = re.compile(r"(?:\.\./)*OblivionRemastered/Content/[^\s]+", re.IGNORECASE)
    for line in lines.splitlines():
        match = pattern.search(line.replace("\\", "/"))
        if match:
            path = match.group(0).replace("\\", "/")
            path = path[path.casefold().find("oblivionremastered/content/") :]
            index.add(path.casefold())
    return index


def _run_asset_listing(executable: Path, args: list[str], description: str) -> set[str]:
    try:
        result = subprocess.run(
            [str(executable), *args],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise DialogueError(f"{description} executable not found: {executable}") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or exc.stdout.strip() or f"exit code {exc.returncode}"
        raise DialogueError(f"{description} failed: {detail}") from exc
    return _normalized_asset_index(result.stdout)


def _validate_voice_files(voice_root: Path, relative_files: list[str], form_id: str) -> None:
    root = voice_root.resolve()
    for relative in relative_files:
        if not isinstance(relative, str) or not relative.strip():
            raise DialogueError(f"INFO 0x{form_id} has an empty voice_files entry")
        normalized = relative.replace("\\", "/")
        path = PurePosixPath(normalized)
        if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
            raise DialogueError(f"unsafe voice_files path for INFO 0x{form_id}: {relative}")
        candidate = root.joinpath(*path.parts).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise DialogueError(f"voice_files path escapes --voice-root: {relative}") from exc
        if not candidate.is_file():
            raise DialogueError(f"voice file missing for INFO 0x{form_id}: {candidate}")


def _manifest_entries_for_plugin(
    plugin_inventory: dict[str, Any], manifest: dict[str, Any]
) -> list[dict[str, Any]]:
    plugin_name = plugin_inventory["plugin"]
    version = manifest.get("version")
    if (
        manifest.get("format") != "custom-dialogue-voice-manifest"
        or not isinstance(version, int)
        or isinstance(version, bool)
        or version != 1
    ):
        raise DialogueError("unsupported manifest format or version")
    if not isinstance(manifest.get("plugin"), str) or manifest["plugin"].casefold() != plugin_name.casefold():
        raise DialogueError(
            f"manifest plugin {manifest.get('plugin')!r} does not match {plugin_name!r}"
        )
    entries = manifest.get("entries")
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise DialogueError("manifest entries must be a list of objects")
    return entries


def export_voice_script(
    plugin_inventory: dict[str, Any],
    manifest: dict[str, Any],
    all_text: bool = False,
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    manifest_entries = _manifest_entries_for_plugin(plugin_inventory, manifest)
    plugin_entries = {entry["form_id"]: entry for entry in plugin_inventory["entries"]}
    exported: list[dict[str, str]] = []
    skipped: list[tuple[str, str]] = []
    seen_local_ids: set[str] = set()

    for entry in manifest_entries:
        enabled = entry.get("enabled")
        if not isinstance(enabled, bool):
            raise DialogueError(f"INFO {entry.get('form_id', '<unknown>')} must have a boolean enabled field")
        if not all_text and not enabled:
            continue
        form_id = entry.get("form_id")
        if not isinstance(form_id, str) or not re.fullmatch(r"[0-9A-Fa-f]{8}", form_id):
            raise DialogueError(f"invalid INFO form_id: {form_id!r}")
        form_id = form_id.upper()
        if form_id not in plugin_entries:
            raise DialogueError(f"INFO 0x{form_id} is not present in {plugin_inventory['plugin']}")
        source = plugin_entries[form_id]
        syncmap_id = source["syncmap_id"]
        manifest_syncmap_id = entry.get("syncmap_id", syncmap_id)
        if not isinstance(manifest_syncmap_id, str) or manifest_syncmap_id.upper() != syncmap_id:
            raise DialogueError(f"INFO 0x{form_id} has a mismatched syncmap_id")
        responses = source["response_texts"]
        if len(responses) != 1 or not responses[0].strip():
            reason = (
                f"{len(responses)} NAM1 responses"
                if len(responses) != 1
                else "empty NAM1 response"
            )
            if all_text and not enabled:
                skipped.append((form_id, reason))
                continue
            raise DialogueError(f"INFO 0x{form_id} cannot be exported: {reason}")
        if syncmap_id in seen_local_ids:
            raise DialogueError(f"duplicate voice key {syncmap_id}")
        seen_local_ids.add(syncmap_id)
        voice_line = {
            "voice_key": syncmap_id,
            "form_id": form_id,
            "topic_editor_id": source["topic_editor_id"],
            "info_editor_id": source["info_editor_id"],
            "text": responses[0].strip(),
        }
        if source["expected_voice_filename"]:
            voice_line["quest_editor_id"] = source["quest_editor_id"]
            voice_line["expected_voice_filename"] = source["expected_voice_filename"]
        delivery = entry.get("delivery")
        if delivery is not None:
            if not isinstance(delivery, str) or not delivery.strip():
                raise DialogueError(f"INFO 0x{form_id} delivery must be a non-empty string")
            voice_line["delivery"] = delivery.strip()
        exported.append(voice_line)

    if not exported:
        selection_hint = "all-text export found no eligible responses" if all_text else (
            "no lines are selected; set enabled=true or pass --all-text"
        )
        raise DialogueError(selection_hint)
    return (
        {
            "format": "custom-dialogue-voice-script",
            "version": 1,
            "plugin": plugin_inventory["plugin"],
            "entries": exported,
        },
        skipped,
    )


def make_syncmap(
    plugin_inventory: dict[str, Any],
    manifest: dict[str, Any],
    voice_root: Path | None = None,
    iostore_assets: set[str] | None = None,
    voice_banks: set[str] | None = None,
) -> tuple[str, int, list[str]]:
    plugin_name = plugin_inventory["plugin"]
    manifest_entries = _manifest_entries_for_plugin(plugin_inventory, manifest)
    plugin_entries = {entry["form_id"]: entry for entry in plugin_inventory["entries"]}
    mappings: dict[str, str] = {}
    skipped_checks: list[str] = []

    for entry in manifest_entries:
        enabled = entry.get("enabled")
        if not isinstance(enabled, bool):
            raise DialogueError(f"INFO {entry.get('form_id', '<unknown>')} must have a boolean enabled field")
        if not enabled:
            continue
        form_id = entry.get("form_id")
        if not isinstance(form_id, str) or not re.fullmatch(r"[0-9A-Fa-f]{8}", form_id):
            raise DialogueError(f"invalid enabled INFO form_id: {form_id!r}")
        form_id = form_id.upper()
        if form_id not in plugin_entries:
            raise DialogueError(f"INFO 0x{form_id} is not present in {plugin_name}")
        inventory_entry = plugin_entries[form_id]
        local_id = inventory_entry["syncmap_id"]
        manifest_local_id = entry.get("syncmap_id", local_id)
        if not isinstance(manifest_local_id, str) or manifest_local_id.upper() != local_id:
            raise DialogueError(f"INFO 0x{form_id} has a mismatched syncmap_id")
        if len(inventory_entry["response_texts"]) != 1:
            raise DialogueError(
                f"INFO 0x{form_id} has {len(inventory_entry['response_texts'])} NAM1 responses; "
                "one TESTopicInfo asset can represent only one response"
            )

        dialogue_asset = _validate_object_path(
            entry.get("dialogue_asset"), "/Game/Forms/miscellaneous/dialog/", "dialogue_asset"
        )
        voice_event_asset = _validate_object_path(
            entry.get("voice_event_asset"),
            "/Game/WwiseAudio/Events/Voice/",
            "voice_event_asset",
            require_object_suffix=False,
        )
        voice_files = entry.get("voice_files")
        if not isinstance(voice_files, list) or not voice_files:
            raise DialogueError(f"INFO 0x{form_id} must have at least one voice_files path")
        expected_voice_filename = inventory_entry["expected_voice_filename"]
        if expected_voice_filename and not any(
            isinstance(path, str)
            and PurePosixPath(path.replace("\\", "/")).name.casefold()
            == expected_voice_filename.casefold()
            for path in voice_files
        ):
            raise DialogueError(
                f"INFO 0x{form_id} voice_files must include the <quest>_<topic>_<id>_<n> filename "
                f"{expected_voice_filename}"
            )
        if voice_root is not None:
            _validate_voice_files(voice_root, voice_files, form_id)

        dialogue_package = _asset_package_path(dialogue_asset)
        event_package = _asset_package_path(voice_event_asset)
        for package in (dialogue_package, event_package):
            if iostore_assets is not None and package.casefold() not in iostore_assets:
                raise DialogueError(f"UE asset missing from IoStore container: {package}")
        bank_package = _bank_package_path(voice_event_asset)
        if voice_banks is not None and bank_package.casefold() not in voice_banks:
            raise DialogueError(f"Wwise bank missing from voice pak: {bank_package}")

        if local_id in mappings:
            raise DialogueError(f"duplicate SyncMap form ID {local_id}")
        mappings[local_id] = dialogue_asset

    if not mappings:
        raise DialogueError("manifest has no enabled INFO entries")
    if voice_root is None:
        skipped_checks.append("loose voice files (no --voice-root)")
    if iostore_assets is None:
        skipped_checks.append("UE assets (no --utoc/--retoc)")
    if voice_banks is None:
        skipped_checks.append("Wwise banks (no --voice-pak/--repak)")
    lines = ["[Meshes]"]
    lines.extend(f"{form_id}={mappings[form_id]}" for form_id in sorted(mappings))
    return "\r\n".join(lines) + "\r\n", len(mappings), skipped_checks


def _load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise DialogueError(f"manifest is not valid UTF-8: {path}") from exc
    except json.JSONDecodeError as exc:
        raise DialogueError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise DialogueError("manifest root must be a JSON object")
    return value


def _write_output(path: Path, content: str, force: bool) -> None:
    if path.exists() and not force:
        raise DialogueError(f"output already exists (use --force to replace it): {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="")


def _ensure_output_is_not_input(output: Path, inputs: list[Path]) -> None:
    output_path = output.resolve()
    if any(output_path == input_path.resolve() for input_path in inputs):
        raise DialogueError(f"output path would overwrite an input file: {output}")


def _scan_command(args: argparse.Namespace) -> None:
    plugin = Path(args.plugin)
    output = Path(args.output)
    _ensure_output_is_not_input(output, [plugin])
    manifest = inventory_plugin(plugin.read_bytes(), plugin.name)
    content = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    _write_output(output, content, args.force)
    print(f"Wrote {len(manifest['entries'])} INFO records to {args.output}")


def _voice_script_command(args: argparse.Namespace) -> None:
    plugin = Path(args.plugin)
    manifest_path = Path(args.manifest)
    output_path = Path(args.output)
    _ensure_output_is_not_input(output_path, [plugin, manifest_path])
    inventory = inventory_plugin(plugin.read_bytes(), plugin.name)
    manifest = _load_json(manifest_path)
    voice_script, skipped = export_voice_script(inventory, manifest, args.all_text)
    content = json.dumps(voice_script, ensure_ascii=False, indent=2) + "\n"
    _write_output(output_path, content, args.force)
    print(f"Wrote {len(voice_script['entries'])} voice lines to {args.output}")
    for form_id, reason in skipped:
        print(f"Skipped INFO 0x{form_id}: {reason}")


def _syncmap_command(args: argparse.Namespace) -> None:
    plugin = Path(args.plugin)
    manifest_path = Path(args.manifest)
    output_path = Path(args.output)
    _ensure_output_is_not_input(output_path, [plugin, manifest_path])
    inventory = inventory_plugin(plugin.read_bytes(), plugin.name)
    manifest = _load_json(manifest_path)

    iostore_assets = None
    if args.utoc:
        iostore_assets = _run_asset_listing(Path(args.retoc), ["list", "--path", args.utoc], "retoc")
    voice_banks = None
    if args.voice_pak:
        voice_banks = _run_asset_listing(Path(args.repak), ["list", args.voice_pak], "repak")
    output, count, skipped = make_syncmap(
        inventory,
        manifest,
        Path(args.voice_root) if args.voice_root else None,
        iostore_assets,
        voice_banks,
    )
    _write_output(output_path, output, args.force)
    print(f"Wrote {count} SyncMap entries to {args.output}")
    if skipped:
        print("Skipped checks: " + "; ".join(skipped))
    else:
        print("Validated loose voice files, IoStore assets, and Wwise banks.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    scan = commands.add_parser("scan", help="inventory DIAL topics and INFO responses")
    scan.add_argument("plugin", help="input ESP/ESM plugin")
    scan.add_argument("--output", required=True, help="output JSON manifest")
    scan.add_argument("--force", action="store_true", help="replace an existing output file")
    scan.set_defaults(run=_scan_command)

    voice_script = commands.add_parser(
        "voice-script", help="export selected INFO text for an external voice generator"
    )
    voice_script.add_argument("plugin", help="ESP/ESM plugin described by the manifest")
    voice_script.add_argument("manifest", help="edited JSON manifest created by scan")
    voice_script.add_argument("--output", required=True, help="output JSON voice script")
    voice_script.add_argument(
        "--all-text",
        action="store_true",
        help="export every INFO with one non-empty NAM1 response, ignoring enabled",
    )
    voice_script.add_argument("--force", action="store_true", help="replace an existing output file")
    voice_script.set_defaults(run=_voice_script_command)

    syncmap = commands.add_parser("syncmap", help="validate a manifest and write its SyncMap")
    syncmap.add_argument("plugin", help="ESP/ESM plugin described by the manifest")
    syncmap.add_argument("manifest", help="edited JSON manifest created by scan")
    syncmap.add_argument("--output", required=True, help="output SyncMap INI")
    syncmap.add_argument("--voice-root", help="Data\\Sound\\Voice\\<plugin> directory")
    syncmap.add_argument("--utoc", help="IoStore .utoc containing UE assets")
    syncmap.add_argument("--retoc", help="path to retoc.exe; required with --utoc")
    syncmap.add_argument("--voice-pak", help="regular .pak containing Wwise banks")
    syncmap.add_argument("--repak", help="path to repak.exe; required with --voice-pak")
    syncmap.add_argument("--force", action="store_true", help="replace an existing output file")
    syncmap.set_defaults(run=_syncmap_command)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "syncmap":
        if bool(args.utoc) != bool(args.retoc):
            parser.error("--utoc and --retoc must be provided together")
        if bool(args.voice_pak) != bool(args.repak):
            parser.error("--voice-pak and --repak must be provided together")
    try:
        args.run(args)
    except (DialogueError, OSError) as exc:
        print(f"custom_dialogue: error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
