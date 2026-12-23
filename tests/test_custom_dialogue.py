import json
import struct
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import custom_dialogue


def subrecord(signature, value):
    return signature + struct.pack("<H", len(value)) + value


def record(signature, form_id, subs, compressed=False):
    body = b"".join(subrecord(key, value) for key, value in subs)
    flags = 0
    if compressed:
        body = struct.pack("<I", len(body)) + zlib.compress(body)
        flags = 0x40000
    return signature + struct.pack("<IIII", len(body), flags, form_id, 0) + body


def group(label, group_type, children):
    body = b"".join(children)
    return b"GRUP" + struct.pack("<I", len(body) + 20) + label + struct.pack("<iI", group_type, 0) + body


def sample_plugin():
    quest_id = 0x0200083D
    quest = record(b"QUST", quest_id, [(b"EDID", b"DUSTalk\0")])
    topic = record(
        b"DIAL",
        0x02000D00,
        [(b"EDID", b"DUSTalkExample\0"), (b"QSTI", struct.pack("<I", quest_id))],
    )
    info = record(
        b"INFO",
        0x02000D40,
        [
            (b"EDID", b"INFOExample\0"),
            (b"QSTI", struct.pack("<I", quest_id)),
            (b"NAM1", b"A voiced response.\0"),
        ],
        compressed=True,
    )
    empty_info = record(b"INFO", 0x02000D41, [(b"EDID", b"INFOEmpty\0")])
    info_group = group(struct.pack("<I", 0x02000D00), 7, [info, empty_info])
    return record(b"TES4", 0, []) + quest + group(b"DIAL", 0, [topic, info_group])


class CustomDialogueTests(unittest.TestCase):
    def setUp(self):
        self.inventory = custom_dialogue.inventory_plugin(sample_plugin(), "Example.esp")
        self.manifest = self.inventory.copy()
        self.manifest["entries"] = [dict(entry) for entry in self.inventory["entries"]]
        self.manifest["entries"][0].update(
            {
                "enabled": True,
                "dialogue_asset": (
                    "/Game/Forms/miscellaneous/dialog/EXAMPLE_000D40.EXAMPLE_000D40"
                ),
                "voice_event_asset": (
                    "/Game/WwiseAudio/Events/Voice/oblivion/Nord/M/Play_nord_m_example_000d40"
                ),
                "voice_files": ["Nord/M/DUSTalk_DUSTalkExample_00000D40_1.mp3"],
            }
        )

    def test_inventory_reads_compressed_info_and_response_text(self):
        entry = self.inventory["entries"][0]
        self.assertEqual(entry["form_id"], "02000D40")
        self.assertEqual(entry["syncmap_id"], "000D40")
        self.assertEqual(entry["topic_editor_id"], "DUSTalkExample")
        self.assertEqual(entry["quest_editor_id"], "DUSTalk")
        self.assertEqual(
            entry["expected_voice_filename"],
            "DUSTalk_DUSTalkExample_00000D40_1.mp3",
        )
        self.assertEqual(entry["response_texts"], ["A voiced response."])
        self.assertFalse(entry["enabled"])

    def test_syncmap_uses_six_digit_local_form_ids(self):
        content, count, skipped = custom_dialogue.make_syncmap(
            self.inventory, self.manifest
        )
        self.assertEqual(count, 1)
        self.assertEqual(skipped, [
            "loose voice files (no --voice-root)",
            "UE assets (no --utoc/--retoc)",
            "Wwise banks (no --voice-pak/--repak)",
        ])
        self.assertEqual(
            content,
            "[Meshes]\r\n"
            "000D40=/Game/Forms/miscellaneous/dialog/EXAMPLE_000D40.EXAMPLE_000D40\r\n",
        )

    def test_syncmap_rejects_info_without_a_single_response(self):
        self.inventory["entries"][0]["response_texts"] = ["first", "second"]
        with self.assertRaisesRegex(custom_dialogue.DialogueError, "2 NAM1 responses"):
            custom_dialogue.make_syncmap(self.inventory, self.manifest)

    def test_syncmap_rejects_unlisted_plugin_form_id(self):
        self.manifest["entries"][0]["form_id"] = "02001234"
        with self.assertRaisesRegex(custom_dialogue.DialogueError, "not present"):
            custom_dialogue.make_syncmap(self.inventory, self.manifest)

    def test_syncmap_rejects_voice_filename_without_quest_prefix(self):
        self.manifest["entries"][0]["voice_files"] = [
            "Nord/M/EXAMPLE_00000D40_1.mp3"
        ]
        with self.assertRaisesRegex(
            custom_dialogue.DialogueError,
            "DUSTalk_DUSTalkExample_00000D40_1.mp3",
        ):
            custom_dialogue.make_syncmap(self.inventory, self.manifest)

    def test_voice_script_exports_only_selected_lines(self):
        self.manifest["entries"][0]["enabled"] = True
        voice_script, skipped = custom_dialogue.export_voice_script(
            self.inventory, self.manifest
        )
        self.assertEqual(skipped, [])
        self.assertEqual(voice_script["format"], "custom-dialogue-voice-script")
        self.assertEqual(
            voice_script["entries"],
            [
                {
                    "voice_key": "000D40",
                    "form_id": "02000D40",
                    "topic_editor_id": "DUSTalkExample",
                    "quest_editor_id": "DUSTalk",
                    "expected_voice_filename": "DUSTalk_DUSTalkExample_00000D40_1.mp3",
                    "info_editor_id": "INFOExample",
                    "text": "A voiced response.",
                }
            ],
        )

    def test_voice_script_all_text_reports_empty_lines(self):
        voice_script, skipped = custom_dialogue.export_voice_script(
            self.inventory, self.manifest, all_text=True
        )
        self.assertEqual(len(voice_script["entries"]), 1)
        self.assertEqual(skipped, [("02000D41", "0 NAM1 responses")])

    def test_voice_script_preserves_delivery_as_generation_metadata(self):
        self.manifest["entries"][0].update(
            {"enabled": True, "delivery": "Angry, with controlled urgency."}
        )
        voice_script, _ = custom_dialogue.export_voice_script(
            self.inventory, self.manifest
        )
        self.assertEqual(voice_script["entries"][0]["text"], "A voiced response.")
        self.assertEqual(
            voice_script["entries"][0]["delivery"],
            "Angry, with controlled urgency.",
        )

    def test_voice_script_rejects_empty_delivery_metadata(self):
        self.manifest["entries"][0].update({"enabled": True, "delivery": " "})
        with self.assertRaisesRegex(custom_dialogue.DialogueError, "delivery"):
            custom_dialogue.export_voice_script(self.inventory, self.manifest)

    def test_voice_script_requires_selection_by_default(self):
        self.manifest["entries"][0]["enabled"] = False
        with self.assertRaisesRegex(custom_dialogue.DialogueError, "no lines are selected"):
            custom_dialogue.export_voice_script(self.inventory, self.manifest)

    def test_package_paths_match_stock_asset_layout(self):
        self.assertEqual(
            custom_dialogue._asset_package_path(
                "/Game/Forms/miscellaneous/dialog/VOICE_000123.VOICE_000123"
            ),
            "OblivionRemastered/Content/Forms/miscellaneous/dialog/VOICE_000123.uasset",
        )
        self.assertEqual(
            custom_dialogue._asset_package_path(
                "/Game/WwiseAudio/Events/Voice/oblivion/Nord/M/Play_voice_000123"
            ),
            "OblivionRemastered/Content/WwiseAudio/Events/Voice/oblivion/Nord/M/"
            "Play_voice_000123.uasset",
        )
        self.assertEqual(
            custom_dialogue._bank_package_path(
                "/Game/WwiseAudio/Events/Voice/oblivion/Nord/M/Play_voice_000123"
            ),
            "OblivionRemastered/Content/WwiseAudio/Event/English(US)/Play_voice_000123.bnk",
        )
        index = custom_dialogue._normalized_asset_index(
            "pkg ExportBundleData ../../../OblivionRemastered/Content/Forms/"
            "miscellaneous/dialog/VOICE_000123.uasset"
        )
        self.assertIn(
            "oblivionremastered/content/forms/miscellaneous/dialog/voice_000123.uasset",
            index,
        )

    def test_scan_command_writes_manifest(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plugin = Path(temp_dir) / "Example.esp"
            output = Path(temp_dir) / "voice-manifest.json"
            plugin.write_bytes(sample_plugin())
            self.assertEqual(
                custom_dialogue.main(
                    ["scan", str(plugin), "--output", str(output)]
                ),
                0,
            )
            manifest = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(manifest["plugin"], "Example.esp")
        self.assertEqual(manifest["entries"][0]["syncmap_id"], "000D40")
        self.assertEqual(
            manifest["entries"][0]["expected_voice_filename"],
            "DUSTalk_DUSTalkExample_00000D40_1.mp3",
        )

    def test_scan_never_overwrites_its_plugin(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plugin = Path(temp_dir) / "Example.esp"
            plugin.write_bytes(sample_plugin())
            original = plugin.read_bytes()
            with redirect_stderr(StringIO()):
                self.assertEqual(
                    custom_dialogue.main(
                        ["scan", str(plugin), "--output", str(plugin), "--force"]
                    ),
                    1,
                )
            self.assertEqual(plugin.read_bytes(), original)

    def test_syncmap_validates_voice_and_package_files(self):
        dialogue_asset = self.manifest["entries"][0]["dialogue_asset"]
        event_asset = self.manifest["entries"][0]["voice_event_asset"]
        dialogue_package = custom_dialogue._asset_package_path(dialogue_asset).casefold()
        event_package = custom_dialogue._asset_package_path(event_asset).casefold()
        bank_package = custom_dialogue._bank_package_path(event_asset).casefold()
        with tempfile.TemporaryDirectory() as temp_dir:
            voice_root = Path(temp_dir)
            voice_file = (
                voice_root / "Nord" / "M" / "DUSTalk_DUSTalkExample_00000D40_1.mp3"
            )
            voice_file.parent.mkdir(parents=True)
            voice_file.write_bytes(b"fixture")
            _, count, skipped = custom_dialogue.make_syncmap(
                self.inventory,
                self.manifest,
                voice_root,
                {dialogue_package, event_package},
                {bank_package},
            )
        self.assertEqual(count, 1)
        self.assertEqual(skipped, [])


if __name__ == "__main__":
    unittest.main()
