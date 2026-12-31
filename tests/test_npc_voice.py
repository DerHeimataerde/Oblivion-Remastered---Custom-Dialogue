import argparse
import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import custom_dialogue as cd
import npc_voice as nvc


def _obj(kind: int, body: bytes) -> bytes:
    return struct.pack("<BI", kind, len(body)) + body


def _template_bank(event: str, with_chain: bool = True) -> bytes:
    """A stock-shaped voice bank: attenuation, sound, its actor-mixer parent, play action, event."""
    event_id = nvc.fnv1_32(event)
    sound = struct.pack("<IIBII", 0x1111, 0x00140001, 0, 0x5555, 100) + b"\0" * 8 + struct.pack("<I", 0x3333)
    mixer = struct.pack("<I", 0x3333) + b"\0" * 8 + struct.pack("<II", 1, 0x1111)
    action = struct.pack("<IHIBI", 0x2222, 0x0403, 0x1111, 4, event_id)
    event_obj = struct.pack("<IBI", event_id, 1, 0x2222)
    attenuation = struct.pack("<I", 0x4444) + b"\0" * 8
    objects = [_obj(2, sound), _obj(3, action), _obj(4, event_obj)]
    if with_chain:
        objects = [_obj(14, attenuation), _obj(2, sound), _obj(7, mixer), _obj(3, action), _obj(4, event_obj)]
    hirc = struct.pack("<I", len(objects)) + b"".join(objects)
    bkhd = struct.pack("<IIIIII", 150, event_id, 7, 0x10, 0x3999, 0x1E) + b"\0" * 16
    return b"BKHD" + struct.pack("<I", len(bkhd)) + bkhd + b"HIRC" + struct.pack("<I", len(hirc)) + hirc


class NpcVoiceTests(unittest.TestCase):
    def test_build_bank_remaps_the_line_and_keeps_the_voice_chain(self):
        template = _template_bank("Play_template_1")
        bank, media = nvc.build_bank(template, "Play_template_1", "Play_new_event_1")
        for old in (0x1111, 0x2222, 0x5555, nvc.fnv1_32("Play_template_1")):
            self.assertNotIn(struct.pack("<I", old), bank)
        # the sound's actor-mixer parent and the attenuation keep their stock ids
        self.assertEqual(bank.count(struct.pack("<I", 0x3333)), 2)
        self.assertIn(struct.pack("<I", 0x4444), bank)
        new_event = struct.pack("<I", nvc.fnv1_32("Play_new_event_1"))
        self.assertEqual(bank.count(new_event), 3)  # BKHD, action's bank field, event object
        self.assertEqual(media, nvc.fnv1_32("Play_new_event_1/media"))
        sized = nvc.set_media_size(bank, 4321)
        self.assertIn(struct.pack("<I", media) + struct.pack("<I", 4321), sized)

    def test_build_bank_can_keep_an_existing_media_id(self):
        bank, media = nvc.build_bank(_template_bank("Play_template_1"), "Play_template_1", "Play_new_1",
                                     media_id=0x7777)
        self.assertEqual(media, 0x7777)
        self.assertIn(struct.pack("<I", 0x7777), bank)

    def test_build_bank_refuses_a_bank_without_voice_chain(self):
        with self.assertRaises(nvc.CopyError):
            nvc.build_bank(_template_bank("Play_template_1", with_chain=False), "Play_template_1", "Play_x_1")

    def test_build_bank_rejects_mismatched_template(self):
        with self.assertRaises(nvc.CopyError):
            nvc.build_bank(_template_bank("Play_template_1"), "Play_other_1", "Play_new_1")

    def test_mp3_format_reads_version_and_rate(self):
        id3 = b"ID3\x04\x00\x00\x00\x00\x00\x02" + b"\0\0"
        self.assertEqual(nvc.mp3_format(id3 + b"\xff\xfb\x50\xc4" + b"\0" * 8), ("MPEG1", 44100))
        self.assertEqual(nvc.mp3_format(b"\xff\xf3\x44\xc4" + b"\0" * 8), ("MPEG2", 24000))
        self.assertEqual(nvc.TIMING_MP3_ARGS[nvc.TIMING_MP3_ARGS.index("-ar") + 1], "44100")
        with self.assertRaises(nvc.CopyError):
            nvc.mp3_format(b"\0" * 16)

    def test_old_format_info_is_converted(self):
        old_condition = struct.pack("<B3sfIII", 0, b"\0\0\0", 1.0, 72, 0x123, 0)
        info = cd.Record(b"INFO", 0x10, 0, ((b"CTDT", old_condition), (b"SCHD", b"\0" * 28), (b"NAM1", b"Hi\0")))
        subs = nvc.modern_subrecords(info)
        self.assertEqual([k for k, _ in subs], [b"CTDA", b"SCHR", b"NAM1"])
        self.assertEqual(subs[0][1], old_condition + b"\0\0\0\0")
        self.assertEqual(subs[1][1], b"\0" * 20)
        self.assertEqual(nvc.parse_ctda(nvc.info_conditions(info)[0])["param1"], 0x123)
        bad = cd.Record(b"INFO", 0x11, 0, ((b"SCHD", b"\1" + b"\0" * 27),))
        with self.assertRaises(nvc.CopyError):
            nvc.modern_subrecords(bad)

    def test_find_inputs_matches_any_format_and_reports_problems(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for name in ("000801_1.wav", "000802_1.FLAC", "000803_1.ogg", "000803_1.mp3", "notes.txt", "stray.wav"):
                (folder / name).write_bytes(b"x")
            found, duplicates, extra = nvc.find_inputs(folder, {"000801_1", "000802_1", "000803_1", "000804_1"})
            self.assertEqual(sorted(found), ["000801_1", "000802_1", "000803_1"])
            self.assertEqual(duplicates, ["000803_1"])
            self.assertEqual([p.name for p in extra], ["stray.wav"])

    def test_find_inputs_searches_several_folders(self):
        with tempfile.TemporaryDirectory() as temp:
            a, b = Path(temp) / "a", Path(temp) / "b"
            a.mkdir()
            b.mkdir()
            (a / "000801_1.wav").write_bytes(b"x")
            (b / "OWN_03B673_1.flac").write_bytes(b"x")
            (b / "000801_1.mp3").write_bytes(b"x")
            found, duplicates, _ = nvc.find_inputs([a, b], {"000801_1", "OWN_03B673_1"})
        self.assertEqual(sorted(found), ["000801_1", "OWN_03B673_1"])
        self.assertEqual(duplicates, ["000801_1"])

    def test_project_file_fills_options_relative_to_itself(self):
        _, subs = nvc.build_parser()
        base = Path(tempfile.gettempdir()) / "npc_project"
        nvc.apply_project(subs, {"plan": "p.json", "masters": ["Oblivion.esm"], "start_id": "900",
                                 "ffmpeg": "C:/tools/ffmpeg.exe", "pak_folder": "5431"}, base)
        args = subs["plan"].parse_args([])
        self.assertEqual(args.plan, (base / "p.json").resolve())
        self.assertEqual(args.masters, ["Oblivion.esm"])
        self.assertEqual(args.start_id, 0x900)
        args = subs["assets"].parse_args(["--pak-folder", "1"])
        self.assertEqual((args.ffmpeg, args.pak_folder), (Path("C:/tools/ffmpeg.exe"), "1"))
        with self.assertRaises(nvc.CopyError):
            nvc.apply_project(nvc.build_parser()[1], {"ffmpge": "x"}, base)

    def test_game_dir_fills_game_paths(self):
        args = argparse.Namespace(game_dir=Path("G:/Game"), esm=None, pak=Path("own.pak"))
        nvc.fill_game_paths(args)
        self.assertEqual(args.esm, Path("G:/Game/OblivionRemastered/Content/Dev/ObvData/Data/Oblivion.esm"))
        self.assertEqual(args.pak, Path("own.pak"))

    def test_check_lists_missing_audio(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            the_plan = {"copies": [{"topic": "HELLO", "responses": [{"key": "000801_1", "text": "Hi"},
                                                                    {"key": "000801_2", "text": "There"}]}]}
            (folder / "plan.json").write_text(json.dumps(the_plan), encoding="utf-8")
            (folder / "audio").mkdir()
            (folder / "audio" / "000801_1.wav").write_bytes(b"x")
            args = argparse.Namespace(plan=folder / "plan.json", audio_dir=folder / "audio", work_dir=None, ffmpeg=None)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(nvc.check(args), 1)
            self.assertIn("CHECK_MISSING key=000801_2", output.getvalue())
            (folder / "audio" / "000801_2.flac").write_bytes(b"x")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nvc.check(args), 0)

    def test_missing_required_option_is_reported(self):
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            nvc.main(["check", "--plan", "x.json"])
        self.assertIn("--audio-dir", err.getvalue())

    def test_ruled_out_reads_subject_conditions(self):
        npc = {"form_id": 0x01000ED3, "race": 0x224FC, "female": True, "class": 5, "factions": {0x34BA}}
        male_only = nvc.ctda(nvc.FN_GET_IS_SEX, 0)
        other_race = nvc.ctda(nvc.FN_GET_IS_RACE, 0x1234)
        own_faction = nvc.ctda(nvc.FN_GET_IN_FACTION, 0x34BA)
        not_other_id = nvc.ctda(nvc.FN_GET_IS_ID, 0x777, 0.0)
        self.assertEqual(nvc.ruled_out([male_only], npc), "GetIsSex")
        self.assertEqual(nvc.ruled_out([other_race], npc), "GetIsRace")
        self.assertIsNone(nvc.ruled_out([own_faction, not_other_id], npc))
        on_target = bytes([0x02]) + other_race[1:]
        self.assertIsNone(nvc.ruled_out([on_target], npc))

    def test_get_is_id_passes_only_for_the_npc(self):
        npc = {"form_id": 0x01000ED3, "race": 0, "female": True, "class": 0, "factions": set()}
        self.assertIsNone(nvc.ruled_out([nvc.ctda(nvc.FN_GET_IS_ID, 0x01000ED3)], npc))
        self.assertEqual(nvc.ruled_out([nvc.ctda(nvc.FN_GET_IS_ID, 0x00000ED3)], npc), "GetIsID")

    def test_pick_template_prefers_numbers_then_emotion_then_length(self):
        own = [{"n": 1, "text": "x" * 20, "emotion": "Happy"}]
        candidates = [
            {"info": 1, "topic": "A", "responses": [(1, "Happy", 20), (2, "Happy", 20)]},  # two responses
            {"info": 2, "topic": "B", "responses": [(1, "Anger", 20)]},  # wrong emotion
            {"info": 3, "topic": "C", "responses": [(1, "Happy", 60)]},
            {"info": 4, "topic": "D", "responses": [(1, "Happy", 25)]},
        ]
        self.assertEqual(nvc.pick_template(own, candidates)["info"], 4)
        self.assertIsNone(nvc.pick_template([{"n": 3, "text": "", "emotion": "Happy"}], candidates))

    def test_syncmap_keeps_the_base_entries_it_does_not_replace(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp) / "base.ini"
            base.write_text("[Meshes]\n; theirs\n000AAA=/Game/a.a\n000BBB=/Game/b.b\n", encoding="utf-8")
            out = Path(temp) / "out.ini"
            nvc.write_syncmap(out, ["000bbb=/Game/new.new"], base, "own lines")
            text = out.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("[Meshes]\n"))
        self.assertEqual(text.count("[Meshes]"), 1)
        self.assertIn("000AAA=/Game/a.a", text)
        self.assertNotIn("/Game/b.b", text)
        self.assertIn("000bbb=/Game/new.new", text)

    def test_line_list_and_check_include_own_lines(self):
        the_plan = {"copies": [{"topic": "HELLO", "source_info": "00012345", "source_quest": "Q",
                                "responses": [{"n": 1, "key": "000801_1", "text": "Hi"}]}],
                    "own": [{"kind": "own", "topic": "GREETING", "quest": "MyQuest", "template_info": "00015E0A",
                             "responses": [{"n": 1, "key": "OWN_03B673_1", "text": "Hello there"}]}]}
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            nvc.write_line_list(the_plan, folder / "lines.csv")
            rows = (folder / "lines.csv").read_text(encoding="utf-8").splitlines()
            self.assertEqual(rows[0].split(",")[:2], ["file_key", "kind"])
            self.assertEqual(rows[2].split(","), ["OWN_03B673_1", "own", "GREETING", "Hello there", "", "",
                                                  "00015E0A_1", "MyQuest", "Hello there"])
            (folder / "plan.json").write_text(json.dumps(the_plan), encoding="utf-8")
            (folder / "audio").mkdir()
            (folder / "audio" / "000801_1.wav").write_bytes(b"x")
            args = argparse.Namespace(plan=folder / "plan.json", audio_dir=folder / "audio", work_dir=None, ffmpeg=None)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(nvc.check(args), 1)
            self.assertIn("CHECK_MISSING key=OWN_03B673_1", output.getvalue())

    def test_missing_animation_entries_are_added_for_the_voice(self):
        def key(name, sex, race, voice):
            return {"Name": name, "Value": [{"Name": "Sex", "Value": sex},
                                            {"Name": "Race", "Value": {"AssetPath": {"AssetName": race}}},
                                            {"Name": "VoiceType", "Value": voice}]}

        def value(name, asset):
            return {"Name": name, "Value": {"AssetPath": {"PackageName": "/Game/" + asset, "AssetName": asset}}}

        response = {"Value": [
            {"Name": "ResponseID", "Value": 1},
            {"Name": "AkAudioEvents", "Value": [[key("AkAudioEvents", "FEMALE", "Breton", "LEGACY"),
                                                 value("AkAudioEvents", "Play_breton_f_x_1")],
                                                [key("AkAudioEvents", "MALE", "Nord", "LEGACY"),
                                                 value("AkAudioEvents", "Play_nord_m_x_1")]]},
            {"Name": "Animations", "Value": [[key("Animations", "MALE", "Nord", "LEGACY"),
                                              value("Animations", "A_x_1")]]}]}
        self.assertEqual(nvc.add_missing_animation_entries(response, "Breton", "FEMALE"), 1)
        animations = response["Value"][2]["Value"]
        self.assertEqual(len(animations), 2)
        added_key, added_value = animations[1]
        self.assertEqual((added_key["Name"], added_value["Name"]), ("Animations", "Animations"))
        self.assertEqual(nvc._entry_race_sex(added_key), ("Breton", "FEMALE"))
        self.assertEqual(nvc.add_missing_animation_entries(response, "Breton", "FEMALE"), 0)  # once only
        self.assertEqual(response["Value"][1]["Value"][0][0]["Name"], "AkAudioEvents")  # audio untouched

    def test_event_names_keep_the_response_number(self):
        template = {"folder": "/Game/WwiseAudio/Events/Voice/oblivion/breton/f", "event": "Play_npcvoice_template_1",
                    "base": "Play_npcvoice_template", "media_id": 111, "wav": "000801_1.wav"}
        text = json.dumps({"NameMap": ["Event/English(US)/Play_npcvoice_template_1.bnk", "Play_npcvoice_template",
                                       "/Game/WwiseAudio/Events/Voice/oblivion/breton/f/Play_npcvoice_template",
                                       "Play_npcvoice_template_1", "000801_1.wav", "Media/English(US)/111.wem"],
                           "FolderName": "/Game/WwiseAudio/Events/Voice/oblivion/breton/f/Play_npcvoice_template_1",
                           "ObjectName": "Play_npcvoice_template_1"})
        response = {"event": "Play_breton_f_q_topic_00000b79_2", "event_base": "Play_breton_f_q_topic_00000b79",
                    "key": "000B79_2"}
        out = json.loads(nvc.rename_event_json(text, template, "breton/f", response, 222))
        self.assertEqual(out["ObjectName"], "Play_breton_f_q_topic_00000b79_2")
        self.assertTrue(out["FolderName"].endswith("/Play_breton_f_q_topic_00000b79_2"))
        self.assertIn("Event/English(US)/Play_breton_f_q_topic_00000b79_2.bnk", out["NameMap"])
        self.assertIn("Play_breton_f_q_topic_00000b79", out["NameMap"])
        self.assertIn("000B79_2.wav", out["NameMap"])
        self.assertNotIn("_1", json.dumps(out).replace("000B79", ""))

    def test_voice_names_follow_the_race_name(self):
        self.assertEqual(nvc.voice_names("Dark Elf", False),
                         {"voice": "dark_elf_m", "voice_folder": "Dark Elf/M", "event_folder": "dark_elf/m"})
        self.assertEqual(nvc.voice_names("Breton", True)["voice"], "breton_f")
        self.assertEqual(nvc.race_asset_name("Dark Elf/M"), ("DarkElf", "M"))
        self.assertEqual(nvc.race_asset_name("Breton/F"), ("Breton", "F"))

    def test_ctda_layout(self):
        raw = nvc.ctda(nvc.FN_GET_IS_ID, 0x01000ED3)
        self.assertEqual(len(raw), 24)
        parsed = nvc.parse_ctda(raw)
        self.assertEqual((parsed["op"], parsed["value"], parsed["function"], parsed["param1"]),
                         (0, 1.0, 72, 0x01000ED3))

    def test_written_records_parse(self):
        info = nvc.record(b"INFO", 0x02000801, [(b"DATA", b"\x03\x00\x02"), (b"CTDA", nvc.ctda(72, 1))])
        data = nvc.record(b"TES4", 0, [(b"HEDR", struct.pack("<fII", 1.0, 1, 0x802))]) + nvc.group(
            b"DIAL", 0, nvc.record(b"DIAL", 0xBB, [(b"EDID", b"X\0")]) + nvc.group(struct.pack("<I", 0xBB), 7, info))
        records = cd._records(cd.parse_plugin(data))
        self.assertEqual([r.signature for r in records], [b"TES4", b"DIAL", b"INFO"])
        self.assertEqual(records[2].form_id, 0x02000801)


def _npc_plugin(with_dial: bool = True) -> bytes:
    """A small NPC mod plugin: its NPC, its own quest, and its own GREETING line (a DIAL override)."""
    header = nvc.record(b"TES4", 0, [(b"HEDR", struct.pack("<fII", 1.0, 4, 0x903)),
                                     (b"MAST", b"Oblivion.esm\0"), (b"DATA", b"\0" * 8)])
    npc = nvc.group(b"NPC_", 0, nvc.record(b"NPC_", 0x01000ED3, [(b"EDID", b"MyNpc\0")]))
    dial = nvc.group(b"DIAL", 0, nvc.record(b"DIAL", 0xC8, [(b"EDID", b"GREETING\0"), (b"QSTI", struct.pack("<I", 0x01000900)),
                                                            (b"DATA", b"\x00")])
                     + nvc.group(struct.pack("<I", 0xC8), 7, nvc.record(b"INFO", 0x01000901, [(b"DATA", b"\0\0\0")])))
    quest = nvc.group(b"QUST", 0, nvc.record(b"QUST", 0x01000900, [(b"EDID", b"MyNpcQuest\0")]))
    return header + npc + (dial if with_dial else b"") + quest


def _esm_dial(form: int, name: bytes) -> cd.Record:
    raw = nvc.record(b"DIAL", form, [(b"EDID", name + b"\0"), (b"QSTI", struct.pack("<I", 0x10602)), (b"DATA", b"\x00")])
    return cd._parse_nodes(raw, 0, len(raw))[0]


class SpokenTextTests(unittest.TestCase):
    PLAN = {"copies": [{"topic": "INFOGENERAL", "source_info": "00012345", "source_quest": "Generic",
                        "responses": [{"key": "000801_1", "n": 1, "text": "[Gasp!] What's going on?"},
                                      {"key": "000801_2", "n": 2, "text": "[COUGH]"}]}],
            "own": [{"kind": "own", "topic": "GREETING", "quest": "Q", "template_info": "00015E0A",
                     "responses": [{"key": "OWN_000A01_1", "n": 1, "text": "*BLUSH* oh, thank you!"},
                                   {"key": "OWN_000A02_1", "n": 1, "text": "Hello (not to be confused)."}]}]}

    def test_directions_come_out_and_laughs_and_breaths_stay_as_sounds(self):
        cases = {
            "*LAUGH* You are so funny my dear!": ("[laughter] You are so funny my dear!", ["LAUGH"]),
            "*BLUSH* oh, thank you my dear!": ("Oh, thank you my dear!", ["BLUSH"]),
            "[Gasp!] Why you dirty little thief!": ("[breath] Why you dirty little thief!", ["Gasp!"]),
            "Yes, that's it. *hic* Aren't you?": ("Yes, that's it. Aren't you?", ["hic"]),
            "(Hic) Eh?": ("Eh?", ["Hic"]),
            "I can be sure... [Scribbles something on a piece of paper.]": ("I can be sure...",
                                                                             ["Scribbles something on a piece of paper."]),
            "<screaming in pain>": ("", ["screaming in pain"]),
            "We are from the IC (not to be confused with the OC).": (
                "We are from the IC (not to be confused with the OC).", []),
            "I don't know ... may the gods guide you.": ("I don't know ... may the gods guide you.", []),
        }
        for text, expected in cases.items():
            self.assertEqual(nvc.clean_spoken(text), expected, text)

    def test_the_step_writes_the_cleaned_lines_and_keeps_edits(self):
        with tempfile.TemporaryDirectory() as temp:
            plan = Path(temp) / "voice-plan.json"
            plan.write_text(json.dumps(self.PLAN), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                nvc.spoken(argparse.Namespace(plan=plan))
            log = out.getvalue()
            self.assertIn("SPOKEN_LINE key=000801_1 directions=['Gasp!'] spoken=\"[breath] What's going on?\"", log)
            self.assertIn("SPOKEN_NOTHING_TO_SAY key=000801_2", log)
            self.assertIn("SPOKEN_DONE lines=4 cleaned=2 edited=0 text_changed=0 nothing_to_say=1", log)
            saved = json.loads(nvc.spoken_path(plan).read_text(encoding="utf-8"))["lines"]
            self.assertEqual(sorted(saved), ["000801_1", "000801_2", "OWN_000A01_1"])
            entry = nvc.set_spoken(plan, "own_000a02_1", "  Hello there.  ")
            self.assertEqual((entry["spoken"], entry["edited"]), ("Hello there.", True))
            self.assertEqual(nvc.spoken_texts(plan, self.PLAN)["OWN_000A02_1"], "Hello there.")
            changed = json.loads(json.dumps(self.PLAN))
            changed["own"][0]["responses"][1]["text"] = "Hello, friend."  # the NPC mod changed the line
            plan.write_text(json.dumps(changed), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                nvc.spoken(argparse.Namespace(plan=plan))
            self.assertIn("SPOKEN_TEXT_CHANGED key=OWN_000A02_1 edited_for='Hello (not to be confused).'",
                          out.getvalue())
            self.assertEqual(nvc.spoken_texts(plan, changed)["OWN_000A02_1"], "Hello there.")  # the edit is kept
            plan.write_text(json.dumps(self.PLAN), encoding="utf-8")
            self.assertIsNone(nvc.set_spoken(plan, "OWN_000A02_1", None))  # reset: the words are the text again
            with self.assertRaisesRegex(nvc.CopyError, "empty"):
                nvc.set_spoken(plan, "OWN_000A02_1", "  ")
            with self.assertRaisesRegex(nvc.CopyError, "not a line"):
                nvc.set_spoken(plan, "NOPE_1", "x")
            csv_rows = plan.with_name("voice-plan-lines.csv").read_text(encoding="utf-8").splitlines()
            self.assertTrue(csv_rows[0].endswith(",spoken"))
            self.assertTrue(csv_rows[3].endswith(",\"Oh, thank you!\""), csv_rows[3])

    def test_the_script_goes_out_and_its_spoken_column_comes_back(self):
        import csv
        with tempfile.TemporaryDirectory() as temp:
            plan = Path(temp) / "voice-plan.json"
            plan.write_text(json.dumps(self.PLAN), encoding="utf-8")
            nvc.set_spoken(plan, "OWN_000A02_1", "Hello there.")
            data, counts = nvc.script_csv(plan)
            self.assertEqual(counts, {"lines": 4, "edited": 1})
            self.assertTrue(data.startswith(b"\xef\xbb\xbf"))  # a BOM: Excel reads it as UTF-8
            rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
            self.assertEqual(list(rows[0]), nvc.SCRIPT_COLUMNS)
            by_key = {r["file_key"]: r for r in rows}
            self.assertEqual(by_key["000801_1"]["spoken"], "[breath] What's going on?")
            self.assertEqual((by_key["OWN_000A02_1"]["spoken"], by_key["OWN_000A02_1"]["edited"]),
                             ("Hello there.", "yes"))
            self.assertEqual((by_key["OWN_000A01_1"]["kind"], by_key["OWN_000A01_1"]["quest"]), ("own", "Q"))
            # edited outside: Excel's semicolons and Windows-1252, a new line, a reset, a text change, a stray row
            by_key["000801_1"]["spoken"] = "[breath] What’s happening?"
            by_key["OWN_000A02_1"]["spoken"] = ""  # empty: back to the text
            by_key["OWN_000A01_1"]["text"] = "Changed subtitle"
            out = io.StringIO()
            writer = csv.DictWriter(out, nvc.SCRIPT_COLUMNS, delimiter=";")
            writer.writeheader()
            writer.writerows(list(by_key.values()) + [dict(by_key["000801_2"], file_key="NOPE_1")])
            edited = out.getvalue().encode("cp1252")
            dry = nvc.import_script(plan, edited, dry_run=True)
            self.assertEqual((dry["encoding"], dry["delimiter"]), ("cp1252", ";"))
            self.assertEqual(dry["edited"], [{"key": "000801_1", "was": "[breath] What's going on?",
                                              "now": "[breath] What’s happening?"}])
            self.assertEqual([e["key"] for e in dry["reset"]], ["OWN_000A02_1"])
            self.assertEqual((dry["unchanged"], dry["unknown"], dry["text_ignored"], dry["not_in_file"]),
                             (2, ["NOPE_1"], ["OWN_000A01_1"], 0))
            self.assertEqual(nvc.spoken_texts(plan, self.PLAN)["OWN_000A02_1"], "Hello there.")  # dry: unchanged
            result = nvc.import_script(plan, edited)
            said = nvc.spoken_texts(plan, self.PLAN)
            self.assertEqual(said["000801_1"], "[breath] What’s happening?")
            self.assertEqual(said["OWN_000A02_1"], "Hello (not to be confused).")
            self.assertEqual(said["OWN_000A01_1"], "Oh, thank you!")  # the text column is not read
            log = nvc.script_import_log(result, "edited.csv")
            self.assertIn("SCRIPT_IMPORT_EDIT key=000801_1 was=\"[breath] What's going on?\" "
                          "now='[breath] What’s happening?'", log)
            self.assertIn("SCRIPT_IMPORT_RESET key=OWN_000A02_1 now='Hello (not to be confused).' (back to its "
                          "text without directions)", log)
            self.assertEqual(log[-1], "SCRIPT_IMPORT_DONE rows=5 edited=1 reset=1 unchanged=2 not_in_file=0 "
                                      "unknown=1 text_ignored=1 encoding=cp1252 delimiter=';' dry_run=no "
                                      "file=edited.csv")
            again = nvc.import_script(plan, nvc.script_csv(plan)[0])  # its own export changes nothing
            self.assertEqual((again["edited"], again["reset"], again["unchanged"]), ([], [], 4))
            partial = "file_key,spoken\r\n000801_2,Ahem.\r\n".encode("utf-8")  # two columns, one line
            self.assertEqual(nvc.import_script(plan, partial)["not_in_file"], 3)
            self.assertEqual(nvc.spoken_texts(plan, self.PLAN)["000801_2"], "Ahem.")
            with self.assertRaisesRegex(nvc.CopyError, "twice"):
                nvc.import_script(plan, b"file_key,spoken\n000801_1,a\n000801_1,b\n")
            with self.assertRaisesRegex(nvc.CopyError, "not a script"):
                nvc.import_script(plan, b"key,words\n000801_1,a\n")
            spaced = json.loads(json.dumps(self.PLAN))  # stock texts have two spaces after a full stop
            spaced["copies"][0]["responses"][1]["text"] = "Bad news?  Dar-Ma's daughter. "
            plan.write_text(json.dumps(spaced), encoding="utf-8")
            self.assertEqual(nvc.import_script(plan, nvc.script_csv(plan)[0], dry_run=True)["edited"], [])

    def test_generate_speaks_the_words_and_skips_a_line_with_none(self):
        args = argparse.Namespace(copies_audio="convert", own_audio="speak", work_dir=Path("W"))
        said = {"000801_1": "[breath] What's going on?", "000801_2": "", "OWN_000A01_1": "",
                "OWN_000A02_1": "Hello there."}
        jobs = {j["key"]: j for j in nvc.generation_jobs(self.PLAN, args, set(), {}, said)}
        self.assertEqual(jobs["OWN_000A02_1"]["text"], "Hello there.")
        self.assertEqual(jobs["OWN_000A01_1"]["skip"], "nothing_to_say")
        self.assertEqual(jobs["000801_2"]["skip"], "")  # a copy is converted from its stock recording
        default = {j["key"]: j for j in nvc.generation_jobs(self.PLAN, args, set(), {})}
        self.assertEqual(default["OWN_000A01_1"]["text"], "Oh, thank you!")


class ModDirTests(unittest.TestCase):
    def test_mod_dir_may_not_be_the_npc_mods_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            npc_mod = Path(tmp) / "mods" / "My Follower"
            plugin = npc_mod / "Data" / "MyFollower.esp"
            plugin.parent.mkdir(parents=True)
            plugin.write_bytes(_npc_plugin())
            for wrong in (npc_mod, npc_mod / "Data", Path(tmp) / "mods"):
                with self.assertRaisesRegex(nvc.CopyError, "NPC mod's folder"):
                    nvc.refuse_npc_mod_dir(argparse.Namespace(mod_dir=wrong, npc_plugin=plugin))
                with self.assertRaisesRegex(nvc.CopyError, "NPC mod's folder"):
                    nvc.build_esp(argparse.Namespace(mod_dir=wrong, npc_plugin=plugin, plan=Path(tmp) / "none.json"))
            nvc.refuse_npc_mod_dir(argparse.Namespace(mod_dir=Path(tmp) / "mods" / "My Follower Voice",
                                                      npc_plugin=plugin))  # its own folder: fine
            nvc.refuse_npc_mod_dir(argparse.Namespace(mod_dir=None, npc_plugin=plugin))


class LineVoiceTests(unittest.TestCase):
    def test_a_voice_is_its_clips_content_and_old_lines_take_the_old_voice(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            a, b = work / "a.wav", work / "b.wav"
            a.write_bytes(b"RIFF voice a")
            b.write_bytes(b"RIFF voice b")
            record = nvc.voice_record(a)
            self.assertTrue(nvc.same_voice(None, record))  # unknown: not another voice
            moved = work / "renamed.wav"
            moved.write_bytes(a.read_bytes())
            self.assertTrue(nvc.same_voice(nvc.voice_record(moved), record))  # renamed, the same clip
            self.assertFalse(nvc.same_voice(nvc.voice_record(b), record))
            (work / "tts").mkdir()
            (work / "tts" / "own_03b673_1.wav").write_bytes(b"x")
            (work / "tts" / "OWN_03B674_1.part.wav").write_bytes(b"x")  # half made: not a line
            nvc.save_line_voices(work, {"OWN_03B675_1": nvc.voice_record(b)})
            self.assertEqual(nvc.stamp_line_voices(work, a), 1)
            voices = nvc.line_voices(work)
            self.assertEqual(voices["OWN_03B673_1"]["sha1"], record["sha1"])
            self.assertEqual(voices["OWN_03B675_1"]["voice"], str(b))  # a recorded voice is kept
            self.assertEqual(nvc.stamp_line_voices(work, b), 0)

    def test_generate_makes_again_only_the_lines_made_in_another_voice_when_asked(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            work = root / "work"
            (work / "tts").mkdir(parents=True)
            (work / "refs.json").write_text('{"references": {}, "assignments": {}}', encoding="utf-8")
            plan = root / "plan.json"
            plan.write_text(json.dumps({"copies": [], "own": [
                {"kind": "own", "topic": "GREETING", "quest": "Q", "template_info": "00015E0A",
                 "responses": [{"key": "OWN_000001_1", "n": 1, "text": "Hello there."}]},
                {"kind": "own", "topic": "GREETING", "quest": "Q", "template_info": "00015E0A",
                 "responses": [{"key": "OWN_000002_1", "n": 1, "text": "Goodbye now."}]}]}), encoding="utf-8")
            old, new = root / "old.wav", root / "new.wav"
            old.write_bytes(b"RIFF old voice")
            new.write_bytes(b"RIFF new voice")
            for key in ("OWN_000001_1", "OWN_000002_1"):
                (work / "tts" / f"{key}.wav").write_bytes(b"made before")
            nvc.save_line_voices(work, {"OWN_000001_1": nvc.voice_record(old), "OWN_000002_1": nvc.voice_record(new)})
            made = []

            def stock_voice(_cb, _model, _torch, _ta, _refs, key, _text, _work):  # the stock voice says it
                made.append(key)
                return 1, 1.0, {"reference": "00015E0A_1"}

            def convert(_model, _torch, _ta, _source, voice, dest, trim):  # then into the target voice
                dest.write_bytes(b"made now in " + voice.stem.encode())
                return 1.0

            def run(*extra):
                parser, _ = nvc.build_parser()
                args = parser.parse_args(["generate", "--plan", str(plan), "--work-dir", str(work), "--own-audio",
                                          "convert", "--convert-to", str(new), *extra])  # (own-source stockvoice)
                args.argv = []
                fake = mock.Mock(load_runtime=mock.Mock(return_value=(None, None, None)))
                out = io.StringIO()
                with mock.patch.dict(sys.modules, {"cosyvoice_batch": fake}), \
                        mock.patch.object(nvc, "make_stock_voice", stock_voice), \
                        mock.patch.object(nvc, "convert_file", convert), \
                        mock.patch.object(nvc, "cosyvoice_python_needed", return_value=None), \
                        contextlib.redirect_stdout(out):
                    nvc.generate(args)
                return out.getvalue()

            log = run()
            self.assertIn("GEN_OTHER_VOICE lines=1 voice=new remake=no", log)
            self.assertEqual(made, [])  # kept: the run was not asked to make them again
            log = run("--remake-other-voice")
            self.assertIn("GEN_OTHER_VOICE lines=1 voice=new remake=yes", log)
            self.assertEqual(made, ["OWN_000001_1"])  # only the one in the old voice
            self.assertEqual(nvc.line_voices(work)["OWN_000001_1"]["sha1"], nvc.voice_record(new)["sha1"])
            self.assertNotIn("GEN_OTHER_VOICE", run())
            # each conversion is kept as a sample of the line, and stays when the line is converted again
            self.assertIn("kept_as=conv-stockvoice-to-new", log)
            kept_new = nvc.sample_dir(work, "OWN_000001_1") / "conv-stockvoice-to-new.wav"
            self.assertTrue(os.path.samefile(kept_new, work / "tts" / "OWN_000001_1.wav"))
            parser, _ = nvc.build_parser()
            log = run("--keys", "OWN_000001_1", "--force")
            self.assertIn("kept_as=conv-stockvoice-to-new", log)
            self.assertEqual(kept_new.read_bytes(), b"made now in new")
            self.assertEqual(nvc.parse_converted("conv-voice-ex02-to-ex01_happy"), ("voice-ex02", "ex01_happy"))
            self.assertIsNone(nvc.parse_converted("voice-ex02"))
            self.assertEqual(nvc.converted_name("rec-20261223-101500", Path("my voice.wav")),
                             "conv-rec-20261223-101500-to-my_voice")

    def test_the_stock_voice_as_target_says_the_modded_lines_and_converts_nothing(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            work = root / "work"
            work.mkdir()
            (work / "refs.json").write_text('{"references": {}, "assignments": {}}', encoding="utf-8")
            plan = root / "plan.json"
            plan.write_text(json.dumps({"copies": [], "own": [
                {"kind": "own", "topic": "GREETING", "quest": "Q", "template_info": "00015E0A",
                 "responses": [{"key": "OWN_000001_1", "n": 1, "text": "Hello there."}]}]}), encoding="utf-8")
            made = []

            def stock_voice(_cb, _model, _torch, _ta, _refs, key, _text, work_dir):
                made.append(key)
                dest = nvc.sample_dir(work_dir, key) / "stockvoice.wav"
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"the stock voice")
                return 1, 1.5, {"reference": "00015E0A_1"}

            def run(*extra):
                parser, _ = nvc.build_parser()
                args = parser.parse_args(["generate", "--plan", str(plan), "--work-dir", str(work), "--own-audio",
                                          "speak", "--target-voice", "stock", *extra])  # no --convert-to needed
                args.argv = []
                fake = mock.Mock(load_runtime=mock.Mock(return_value=(None, None, None)))
                out = io.StringIO()
                with mock.patch.dict(sys.modules, {"cosyvoice_batch": fake}), \
                        mock.patch.object(nvc, "make_stock_voice", stock_voice), \
                        mock.patch.object(nvc, "convert_file", side_effect=AssertionError("converted")), \
                        mock.patch.object(nvc, "cosyvoice_python_needed", return_value=None), \
                        contextlib.redirect_stdout(out):
                    nvc.generate(args)
                return out.getvalue(), args

            log, args = run()
            self.assertIn("GEN_TARGET voice=stock", log)
            self.assertIn("GEN_OK key=OWN_000001_1 kind=own mode=speak source=stockvoice converted=no", log)
            self.assertEqual(made, ["OWN_000001_1"])
            # the stock voice's sample is the line's audio; no voice record is written for it
            sample = nvc.sample_dir(work, "OWN_000001_1") / "stockvoice.wav"
            self.assertEqual(nvc.line_inputs(args, json.loads(plan.read_text(encoding="utf-8")))[0],
                             {"OWN_000001_1": sample})
            self.assertNotIn("OWN_000001_1", nvc.line_voices(work))
            self.assertIn("GEN_DONE converted=0 spoken=0 kept=1", run()[0])  # made: kept
            self.assertEqual(made, ["OWN_000001_1"])

    def test_speak_has_the_target_voice_say_it_and_a_source_voice_is_said_then_converted(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            work = root / "work"
            work.mkdir()  # no refs.json: neither the target voice nor a source voice needs the stock references
            plan = root / "plan.json"
            plan.write_text(json.dumps({"copies": [], "own": [
                {"kind": "own", "topic": "GREETING", "quest": "Q", "template_info": "00015E0A",
                 "responses": [{"key": "OWN_000001_1", "n": 1, "text": "Hello there."}]}]}), encoding="utf-8")
            target, other, source = root / "target.wav", root / "other.wav", root / "source.wav"
            for clip in (target, other, source):
                clip.write_bytes(b"RIFF " + clip.stem.encode())
            said = []

            def in_voice(entry, _model, _torch, _ta, clip, dest):  # CosyVoice's text to speech, in clip's voice
                said.append((entry["voice_key"], clip.stem))
                dest.write_bytes(b"said by " + clip.stem.encode())
                return 1.0

            def convert(_model, _torch, _ta, source_file, voice, dest, trim):
                dest.write_bytes(b"converted " + Path(source_file).read_bytes() + b" into " + voice.stem.encode())
                return 1.0

            def run(*extra, voice=target):
                parser, _ = nvc.build_parser()
                args = parser.parse_args(["generate", "--plan", str(plan), "--work-dir", str(work),
                                          "--convert-to", str(voice), *extra])
                args.argv = []
                fake = mock.Mock(load_runtime=mock.Mock(return_value=(None, None, None)), write_in_voice=in_voice)
                out = io.StringIO()
                with mock.patch.dict(sys.modules, {"cosyvoice_batch": fake}), \
                        mock.patch.object(nvc, "convert_file", convert), \
                        mock.patch.object(nvc, "cosyvoice_python_needed", return_value=None), \
                        contextlib.redirect_stdout(out):
                    nvc.generate(args)
                return out.getvalue()

            line = work / "tts" / "OWN_000001_1.wav"
            log = run("--own-audio", "speak")
            self.assertIn("GEN_OK key=OWN_000001_1 kind=own mode=speak source=target voice=target reused=no", log)
            self.assertIn("kept_as=voice-target", log)
            self.assertEqual((said, line.read_bytes()), ([("OWN_000001_1", "target")], b"said by target"))
            kept = nvc.sample_dir(work, "OWN_000001_1") / "voice-target.wav"
            self.assertTrue(os.path.samefile(kept, line))  # the speech is the line's voice-target sample too
            self.assertEqual(nvc.line_voices(work)["OWN_000001_1"]["source"], "target")
            self.assertIn("GEN_DONE converted=0 spoken=0 kept=1", run("--own-audio", "speak"))  # made: kept
            # another target voice: the line is the old voice's, made again only when asked (as a conversion is)
            log = run("--own-audio", "speak", voice=other)
            self.assertIn("GEN_OTHER_VOICE lines=1 voice=other remake=no", log)
            self.assertNotIn("GEN_SAMPLE_CHANGED", log)
            log = run("--own-audio", "speak", "--remake-other-voice", voice=other)
            self.assertIn("source=target voice=other reused=no", log)
            self.assertEqual(line.read_bytes(), b"said by other")
            # convert from a source voice: the clip says it (kept as its voice-source sample), then converted
            said.clear()
            log = run("--own-audio", "convert", "--own-source", "voice", "--source-voice", str(source))
            self.assertIn("SAMPLE_OK key=OWN_000001_1 name=voice-source", log)
            self.assertIn("mode=convert source=voice sample=voice-source", log)
            self.assertIn("kept_as=conv-voice-source-to-target", log)
            self.assertEqual(said, [("OWN_000001_1", "source")])
            self.assertEqual(line.read_bytes(), b"converted said by source into target")
            # the stock voice needs the stock references, and says so
            with self.assertRaisesRegex(nvc.CopyError, "Fetch the stock references"):
                run("--own-audio", "convert", "--own-source", "stockvoice", "--force")


def _tone_wav(path: Path, parts, rate: int = 24000) -> Path:
    """A WAV of (seconds, amplitude[, hz]) parts: a tone (220 Hz unless given), or silence for amplitude 0."""
    import math
    import wave
    from array import array
    data = array("h")
    for seconds, amplitude, *hz in parts:
        tone = hz[0] if hz else 220
        data.extend(int(amplitude * math.sin(2 * math.pi * tone * i / rate)) for i in range(int(seconds * rate)))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.tobytes())
    return path


class EdgeSilenceTests(unittest.TestCase):
    """Clean up: edge silence cut or padded to what the stock recordings have (the user, 2026-12-23)."""

    def test_edges_are_cut_or_padded_to_the_stock_lengths(self):
        from array import array
        rate = 1000
        data = array("h", [0] * 500 + [8000] * 300 + [0] * 400)
        out, info = nvc.fit_edges(data, rate, 0.1, 0.18)
        self.assertEqual(len(out), 100 + 300 + 180)
        self.assertEqual((info["lead_before"], info["tail_before"]), (0.5, 0.4))
        tight = array("h", [0] * 20 + [8000] * 300 + [0] * 20)  # less silence than stock: padded
        out, info = nvc.fit_edges(tight, rate, 0.1, 0.18)
        self.assertEqual(len(out), 100 + 300 + 180)
        self.assertEqual(set(out[:80]), {0})
        self.assertEqual(nvc.speech_span(out, rate), (100, 400))
        with self.assertRaisesRegex(nvc.CopyError, "no speech"):
            nvc.fit_edges(array("h", [0] * 300), rate, 0.1, 0.18)

    def test_a_pop_is_a_short_low_blip_apart_from_the_speech(self):
        import cosyvoice_batch as cb
        speech = [0.0] * 10 + [1000.0] * 50 + [0.0] * 10
        low_blip = [0.0] * 3 + [800.0] * 2 + [0.0] * 5  # 20 ms, 50 ms of quiet before the speech
        rms = low_blip + speech
        self.assertEqual(cb.edge_pops(rms, rms), [(3, 5)])
        self.assertEqual(cb.edge_pops(rms, [r * 0.3 for r in rms]), [])  # mostly high: a consonant, kept
        close = [0.0] * 6 + [800.0] * 2 + [0.0] * 2 + [1000.0] * 50  # 20 ms from the speech: part of it
        self.assertEqual(cb.edge_pops(close, close), [])
        long = [800.0] * 8 + [0.0] * 10 + [1000.0] * 50  # 80 ms: a word, not a pop
        self.assertEqual(cb.edge_pops(long, long), [])
        self.assertEqual(cb.edge_pops(speech + low_blip, speech + low_blip), [(73, 75)])  # after the speech too
        self.assertEqual(cb.edge_pops(low_blip, low_blip), [])  # nothing else: it is the speech

    def ffmpeg(self):
        found = nvc.tp.find_program("ffmpeg")[0]
        if not found:
            self.skipTest("needs ffmpeg")
        return found

    def test_the_stock_edges_are_measured_once_per_project(self):
        ffmpeg = self.ffmpeg()
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp) / "work"
            args = argparse.Namespace(work_dir=work, ffmpeg=ffmpeg)
            self.assertEqual(nvc.stock_edges(args), (*nvc.STOCK_EDGES_S, "default"))  # no stock yet
            for n in range(3):
                _tone_wav(work / "stock" / f"0001000{n}_1.wav", [(0.2, 0), (0.3, 9000), (0.3, 0)])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                lead, tail, where = nvc.stock_edges(args)
            self.assertEqual(where, "project")
            self.assertAlmostEqual(lead, 0.2, delta=0.021)
            self.assertAlmostEqual(tail, 0.3, delta=0.021)
            self.assertIn("STOCK_EDGES lead_s=", out.getvalue())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(nvc.stock_edges(args), (lead, tail, "project"))
            self.assertEqual(out.getvalue(), "")  # kept: not measured again

    def test_clean_up_makes_a_new_sample_with_stock_edges(self):
        ffmpeg = self.ffmpeg()
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp) / "work"
            args = argparse.Namespace(work_dir=work, ffmpeg=ffmpeg)
            take = _tone_wav(Path(temp) / "mine.wav", [(0.9, 0), (0.5, 9000), (1.4, 0)], rate=44100)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                info = nvc.clean_sample(args, "own_000a01_1", "rec-20261223-101500", take)
            dest = nvc.sample_dir(work, "OWN_000A01_1") / "clean-rec-20261223-101500.wav"
            self.assertEqual(Path(info["file"]), dest)
            # (speech is found in 20 ms frames, after the filters: within a frame or so of the tone)
            self.assertRegex(out.getvalue(), r"CLEAN_OK key=OWN_000A01_1 sample=rec-20261223-101500 "
                                             r"name=clean-rec-20261223-101500 lead_s=0\.9\d->0\.10 tail_s=1\.[34]\d->0\.18 ")
            data = nvc.decode_pcm(ffmpeg, dest)
            start, end = nvc.speech_span(data, nvc.EDGE_RATE)
            self.assertAlmostEqual(start / nvc.EDGE_RATE, 0.10, delta=0.021)
            self.assertAlmostEqual((len(data) - end) / nvc.EDGE_RATE, 0.18, delta=0.021)
            self.assertIn(dest.stem, nvc.line_samples(argparse.Namespace(
                work_dir=work, audio_dir=None, takes_dir=None), {"copies": [], "own": [{"kind": "own", "responses": [
                    {"key": "OWN_000A01_1", "n": 1, "text": "Hi."}]}]})["OWN_000A01_1"])
            with self.assertRaisesRegex(nvc.CopyError, "cleaned up already"):
                nvc.clean_sample(args, "OWN_000A01_1", dest.stem, dest)

    def test_clean_up_silences_a_pop_and_keeps_a_consonant(self):
        ffmpeg = self.ffmpeg()
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp) / "work"
            args = argparse.Namespace(work_dir=work, ffmpeg=ffmpeg)
            # a 20 ms thump, 0.1 s before the speech; after it, a pause and a short high t
            take = _tone_wav(Path(temp) / "mine.wav", [(0.5, 0), (0.02, 9000, 150), (0.1, 0), (0.6, 6000),
                                                       (0.1, 0), (0.03, 6000, 3000), (0.5, 0)], rate=44100)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                info = nvc.clean_sample(args, "000801_1", "recording", take)
            self.assertRegex(out.getvalue(), r"CLEAN_OK key=000801_1 sample=recording name=clean-recording "
                                             r"lead_s=0\.6\d->0\.10 tail_s=0\.[45]\d->0\.18 .*pops=1@0\.[45]\d-0\.5\d ")
            self.assertEqual(len(info["pops"]), 1)
            data = nvc.decode_pcm(ffmpeg, Path(info["file"]))
            start, end = nvc.speech_span(data, nvc.EDGE_RATE)
            self.assertAlmostEqual(start / nvc.EDGE_RATE, 0.10, delta=0.021)  # from the speech, the pop gone
            self.assertAlmostEqual((len(data) - end) / nvc.EDGE_RATE, 0.18, delta=0.021)  # after the t


class LineSampleTests(unittest.TestCase):
    """A line's samples (stock, stock voice, a voice clip's, your recordings and uploads) and its choice:
    which sample its audio is, converted into the target voice or as it is."""
    PLAN = {"copies": [{"kind": "copy", "topic": "HELLO", "source_info": "00012345",
                        "responses": [{"key": "000801_1", "n": 1, "text": "Hi there."}]}],
            "own": [{"kind": "own", "topic": "GREETING", "template_info": "00015E0A",
                     "responses": [{"key": "OWN_000A01_1", "n": 1, "text": "Hello, friend."}]}]}

    def project(self, root: Path, copies="convert", own="convert"):  # own convert: from the stock voice
        from unittest import mock
        work = root / "work"
        (work / "stock").mkdir(parents=True)
        (work / "stock" / "00012345_1.wav").write_bytes(b"RIFF stock")
        (work / "stock" / "00015E0A_1.wav").write_bytes(b"RIFF template")
        (work / "refs.json").write_text(json.dumps({"references": {
            "00012345_1": {"wav": str(work / "stock" / "00012345_1.wav"), "text": "Hi there.", "seconds": 1.0},
            "00015E0A_1": {"wav": str(work / "stock" / "00015E0A_1.wav"), "text": "Well met.", "seconds": 1.0}},
            "assignments": {"000801_1": {"reference": "00012345_1"}, "OWN_000A01_1": {"reference": "00015E0A_1"}}}),
            encoding="utf-8")
        plan = root / "voice-plan.json"
        plan.write_text(json.dumps(self.PLAN), encoding="utf-8")
        (root / "recordings").mkdir()
        return argparse.Namespace(plan=plan, work_dir=work, audio_dir=root / "recordings", takes_dir=None,
                                  copies_audio=copies, own_audio=own)

    def test_samples_choices_and_the_audio_each_line_gets(self):
        with tempfile.TemporaryDirectory() as temp:
            args = self.project(Path(temp))
            work = args.work_dir
            the_plan = self.PLAN
            samples = nvc.line_samples(args, the_plan)
            self.assertEqual(list(samples["000801_1"]), ["stock"])
            self.assertEqual(samples["OWN_000A01_1"], {})  # an own line's template is other words: no sample
            own = nvc.sample_dir(work, "OWN_000A01_1")
            own.mkdir(parents=True)
            for name in ("stockvoice.wav", "voice-ex04.wav", "rec-20261223-101500.ogg", "voice-x.part.wav"):
                (own / name).write_bytes(b"RIFF " + name.encode())
            self.assertEqual(sorted(nvc.line_samples(args, the_plan)["OWN_000A01_1"]),
                             ["rec-20261223-101500", "stockvoice", "voice-ex04"])
            # no choice: the kind's way (own convert from stockvoice -> the stock voice's sample, then converted)
            jobs = {j["key"]: j for j in nvc.generation_jobs(the_plan, args, set(), {}, None, {},
                                                             nvc.line_samples(args, the_plan))}
            self.assertEqual((jobs["OWN_000A01_1"]["source"], jobs["OWN_000A01_1"]["sample_path"]),
                             ("stockvoice", own / "stockvoice.wav"))
            self.assertEqual(jobs["000801_1"]["sample"], "stock")
            # a choice wins: your recording converted, or a voice clip's sample used as it is
            nvc.set_choice(args.plan, "own_000a01_1", "rec-20261223-101500", "convert")
            nvc.set_choice(args.plan, "000801_1", "stock", "as_is")
            choices = nvc.load_choices(args.plan)
            jobs = {j["key"]: j for j in nvc.generation_jobs(the_plan, args, set(), {}, None, choices,
                                                             nvc.line_samples(args, the_plan))}
            own_job = jobs["OWN_000A01_1"]
            self.assertEqual((own_job["source"], own_job["mode"], own_job["take"]),
                             ("sample", "convert", own / "rec-20261223-101500.ogg"))
            self.assertEqual(own_job["dest"], work / "vc" / "OWN_000A01_1.wav")
            self.assertEqual(own_job["stale"], [work / "tts" / "OWN_000A01_1.wav"])
            self.assertEqual(jobs["000801_1"]["skip"], "as_is")
            # what the build reads: the stock recording as it is; the own line once converted
            (work / "tts").mkdir()
            (work / "tts" / "OWN_000A01_1.wav").write_bytes(b"made by speak before")
            inputs, duplicates, _ = nvc.line_inputs(args, the_plan)
            self.assertEqual(inputs, {"000801_1": work / "stock" / "00012345_1.wav"})  # tts no longer counts
            (work / "vc").mkdir()
            (work / "vc" / "OWN_000A01_1.wav").write_bytes(b"converted")
            self.assertEqual(nvc.line_inputs(args, the_plan)[0]["OWN_000A01_1"], work / "vc" / "OWN_000A01_1.wav")
            # a choice of a voice clip's sample: its conversion goes with the spoken ones
            nvc.set_choice(args.plan, "OWN_000A01_1", "voice-ex04")
            self.assertEqual(nvc.final_path(work, "OWN_000A01_1", "voice-ex04"), work / "tts" / "OWN_000A01_1.wav")
            # back to the project's way; bad choices refused
            self.assertIsNone(nvc.set_choice(args.plan, "OWN_000A01_1", None))
            self.assertNotIn("OWN_000A01_1", nvc.load_choices(args.plan))
            with self.assertRaisesRegex(nvc.CopyError, "not a line"):
                nvc.set_choice(args.plan, "NOPE_1", "stock")
            with self.assertRaisesRegex(nvc.CopyError, "not a sample name"):
                nvc.set_choice(args.plan, "000801_1", "..\\..\\x")
            with self.assertRaisesRegex(nvc.CopyError, "use must be"):
                nvc.set_choice(args.plan, "000801_1", "stock", "sing")

    def test_recordings_ignore_as_is_or_convert_decides_a_recorded_lines_default(self):
        with tempfile.TemporaryDirectory() as temp:
            args = self.project(Path(temp))
            work, the_plan = args.work_dir, self.PLAN
            mine = args.audio_dir / "OWN_000A01_1.wav"
            mine.write_bytes(b"RIFF mine")
            (work / "tts").mkdir()
            (work / "tts" / "OWN_000A01_1.wav").write_bytes(b"spoken")
            recorded = {"OWN_000A01_1"}
            # ignore (the default, also with no setting or the old name): generated, the recording only a sample
            for setting in (None, "ignore", "generate"):
                args.recordings = setting
                job = {j["key"]: j for j in nvc.generation_jobs(the_plan, args, recorded, {}, None, {}, {})}["OWN_000A01_1"]
                self.assertEqual((job["skip"], job["source"]), ("", "stockvoice"))
                self.assertEqual(nvc.line_inputs(args, the_plan)[0]["OWN_000A01_1"], work / "tts" / "OWN_000A01_1.wav")
            # as_is (or the old use): the recording, as it is; nothing generated for the line; one without still is
            for setting in ("as_is", "use"):
                args.recordings = setting
                jobs = {j["key"]: j for j in nvc.generation_jobs(the_plan, args, recorded, {}, None, {}, {})}
                self.assertEqual(jobs["OWN_000A01_1"]["skip"], "has_recording")
                self.assertEqual(jobs["000801_1"]["skip"], "")
                self.assertEqual(nvc.line_inputs(args, the_plan)[0]["OWN_000A01_1"], mine)
            # convert: the recording converted into the target voice, kept like a picked sample's conversion
            args.recordings = "convert"
            samples = nvc.line_samples(args, the_plan)
            self.assertEqual(samples["OWN_000A01_1"]["recording"], mine)
            job = {j["key"]: j for j in nvc.generation_jobs(the_plan, args, recorded, {}, None, {}, samples)}["OWN_000A01_1"]
            self.assertEqual((job["skip"], job["mode"], job["source"], job["sample"], job["take"]),
                             ("", "convert", "sample", "recording", mine))
            self.assertEqual((job["dest"], job["stale"]), (work / "vc" / "OWN_000A01_1.wav", [work / "tts" / "OWN_000A01_1.wav"]))
            self.assertNotIn("OWN_000A01_1", nvc.line_inputs(args, the_plan)[0])  # not converted yet
            (work / "vc").mkdir()
            (work / "vc" / "OWN_000A01_1.wav").write_bytes(b"converted")
            self.assertEqual(nvc.line_inputs(args, the_plan)[0]["OWN_000A01_1"], work / "vc" / "OWN_000A01_1.wav")
            # a pick still wins over either
            nvc.set_choice(args.plan, "OWN_000A01_1", "stockvoice", "as_is")
            self.assertEqual(nvc.line_inputs(args, the_plan)[0].get("OWN_000A01_1"), None)  # no stockvoice sample yet
            self.assertEqual(nvc.build_parser()[1]["generate"].get_default("recordings"), "ignore")
            project = Path(temp) / "p.json"
            project.write_text(json.dumps({"recordings": "use"}), encoding="utf-8")
            self.assertEqual(nvc.load_project(project)["recordings"], "as_is")  # the first version's name

    def test_the_project_default_puts_back_its_own_conversion(self):
        import os
        with tempfile.TemporaryDirectory() as temp:
            args = self.project(Path(temp), copies="convert")
            work, the_plan = args.work_dir, self.PLAN
            args.convert_to = Path(temp) / "T.wav"
            args.convert_to.write_bytes(b"RIFF target voice")
            folder = nvc.sample_dir(work, "000801_1")
            folder.mkdir(parents=True)
            (folder / "rec-20261223-101500.wav").write_bytes(b"RIFF mine")
            (folder / "conv-rec-20261223-101500-to-T.wav").write_bytes(b"RIFF mine in T")
            (folder / "conv-stock-to-T.wav").write_bytes(b"RIFF stock in T")
            # the line's file: the picked recording's conversion; then the pick is forgotten
            (work / "vc").mkdir()
            os.link(folder / "conv-rec-20261223-101500-to-T.wav", work / "vc" / "000801_1.wav")
            nvc.save_line_voices(work, {"000801_1": dict(nvc.voice_record(args.convert_to), sample="rec-20261223-101500")})
            # not the default's audio: the game's recording converted is
            self.assertNotIn("000801_1", nvc.line_inputs(args, the_plan)[0])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(nvc.restore_conversions(args, the_plan), ["000801_1"])
            self.assertIn("LINE_AUDIO_RESTORED key=000801_1 sample=stock from=conv-stock-to-T.wav "
                          "was=rec-20261223-101500", out.getvalue())
            line = nvc.line_inputs(args, the_plan)[0]["000801_1"]
            self.assertTrue(os.path.samefile(line, folder / "conv-stock-to-T.wav"))
            self.assertEqual(nvc.line_voices(work)["000801_1"]["sample"], "stock")
            self.assertTrue((folder / "conv-rec-20261223-101500-to-T.wav").is_file())  # still there to pick
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nvc.restore_conversions(args, the_plan), [])  # nothing left to put back
            # none kept: the old file is not the line's audio; it is converted again by generate
            nvc.save_line_voices(work, {"000801_1": dict(nvc.voice_record(args.convert_to), sample="rec-20261223-101500")})
            (folder / "conv-stock-to-T.wav").unlink()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nvc.restore_conversions(args, the_plan), [])
            self.assertNotIn("000801_1", nvc.line_inputs(args, the_plan)[0])

    def test_a_line_converted_from_another_sample_is_made_again(self):
        made = {"voice": "t.wav", "sha1": "1", "sample": "stockvoice", "sample_stamp": "aaaa"}
        with tempfile.TemporaryDirectory() as temp:
            sample = Path(temp) / "stockvoice.wav"
            sample.write_bytes(b"one take")
            self.assertTrue(nvc.sample_changed(made, {"sample": "rec-1", "sample_path": sample}))
            self.assertTrue(nvc.sample_changed(made, {"sample": "stockvoice", "sample_path": sample}))  # made again
            made["sample_stamp"] = nvc.sample_stamp("stockvoice", sample)
            self.assertFalse(nvc.sample_changed(made, {"sample": "stockvoice", "sample_path": sample}))
            self.assertFalse(nvc.sample_changed({"voice": "t.wav"}, {"sample": "stock"}))  # made before samples
            self.assertEqual(nvc.sample_stamp("stock", sample), "stock")  # decoded again by each audio run

    def test_the_sample_command_speaks_lines_in_the_stock_voice_or_a_clips(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            args = self.project(root)
            clip = root / "ex04_default_long.wav"
            clip.write_bytes(b"RIFF voice")
            calls = []

            def in_voice(entry, _m, _t, _ta, voice, dest):
                calls.append(("voice", entry["voice_key"], entry["text"], voice))
                dest.write_bytes(b"spoken")
                return 1.5

            def stock_voice(entry, _m, _t, _ta, refs, dest, prompts):
                calls.append(("stockvoice", entry["voice_key"], refs["assignments"][entry["voice_key"]]["reference"]))
                dest.write_bytes(b"stock voice")
                return 1, 1.2, {"reference": "00015E0A_1"}

            fake = mock.Mock(load_runtime=mock.Mock(return_value=(None, None, None)), write_in_voice=in_voice,
                             write_stock_voice=stock_voice)

            def run(*extra):
                parser, _ = nvc.build_parser()
                a = parser.parse_args(["sample", "--plan", str(args.plan), "--work-dir", str(args.work_dir), *extra])
                a.argv = []
                out = io.StringIO()
                with mock.patch.dict(sys.modules, {"cosyvoice_batch": fake}), \
                        mock.patch.object(nvc, "cosyvoice_python_needed", return_value=None), \
                        contextlib.redirect_stdout(out):
                    code = nvc.make_samples(a)
                return code, out.getvalue()

            code, log = run("--keys", "OWN_000A01_1", "--source", "voice", "--voice-clip", str(clip))
            self.assertEqual(code, 0, log)
            self.assertIn("SAMPLE_OK key=OWN_000A01_1 name=voice-ex04_default_long", log)
            self.assertIn("PROGRESS phase=line done=0 total=0 what=speaking OWN_000A01_1 in ex04_default_long", log)
            code, log = run("--keys", "OWN_000A01_1")
            self.assertIn("SAMPLE_OK key=OWN_000A01_1 name=stockvoice", log)
            self.assertEqual(calls[1], ("stockvoice", "OWN_000A01_1", "00015E0A_1"))
            self.assertEqual(sorted(nvc.line_samples(args, self.PLAN)["OWN_000A01_1"]),
                             ["stockvoice", "voice-ex04_default_long"])
            self.assertEqual(calls[0][2], "Hello, friend.")
            with self.assertRaisesRegex(nvc.CopyError, "not lines of the plan"):
                run("--keys", "NOPE_1")


class ProjectChoiceTests(unittest.TestCase):
    def test_project_values_are_checked_against_the_choices(self):
        _, subs = nvc.build_parser()
        with self.assertRaisesRegex(nvc.CopyError, "copies_audio"):
            nvc.apply_project(subs, {"copies_audio": "sing"}, Path("."))
        nvc.apply_project(subs, {"copies_audio": "speak"}, Path("."))  # the copies read anew, in the target voice
        _, subs = nvc.build_parser()
        with self.assertRaisesRegex(nvc.CopyError, "own_audio"):
            nvc.apply_project(subs, {"own_audio": "sing"}, Path("."))
        _, subs = nvc.build_parser()
        nvc.apply_project(subs, {"copies_audio": "convert", "own_audio": "speak", "dial_types": ["Topic", "Combat"]},
                          Path("."))


class NpcSyncmapTests(unittest.TestCase):
    def test_the_syncmap_beside_the_plugin_is_found_and_an_empty_setting_is_fine(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin = Path(tmp) / "Data" / "My Follower.esp"
            plugin.parent.mkdir(parents=True)
            plugin.write_bytes(_npc_plugin())
            args = argparse.Namespace(npc_syncmap=None, npc_plugin=plugin)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                nvc.fill_detected(args)
            self.assertIsNone(args.npc_syncmap)  # the NPC's mod has none: stays empty, nothing logged
            self.assertNotIn("npc_syncmap", out.getvalue())
            syncmap = plugin.parent / "SyncMap" / "My Follower.ini"
            syncmap.parent.mkdir()
            syncmap.write_text("[Meshes]\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                nvc.fill_detected(args)
            self.assertEqual(args.npc_syncmap, syncmap)
            self.assertIn("TOOLS_DETECTED npc_syncmap=", out.getvalue())
            given = Path(tmp) / "elsewhere.ini"
            args = argparse.Namespace(npc_syncmap=given, npc_plugin=plugin)
            nvc.fill_detected(args)
            self.assertEqual(args.npc_syncmap, given)  # a setting always wins


class RandomEndTests(unittest.TestCase):
    @staticmethod
    def _info(form: int, flags: int, *conditions: int) -> cd.Record:
        subs = [(b"DATA", bytes([0, 0, flags]))] + [(b"CTDA", nvc.ctda(76, 0, float(c))) for c in conditions]
        raw = nvc.record(b"INFO", form, subs)
        return cd._parse_nodes(raw, 0, len(raw))[0]

    def test_each_run_of_random_copies_ends_with_random_end(self):
        R, END = nvc.INFO_RANDOM, nvc.INFO_RANDOM_END
        records = {
            0x10: self._info(0x10, R, 1, 2),       # run 1: 0x11 has the fewest conditions (a subset of the others)
            0x11: self._info(0x11, R, 1),
            0x12: self._info(0x12, R, 1, 3),
            0x13: self._info(0x13, 0),             # not random: ends run 1
            0x14: self._info(0x14, R, 4, 7),       # run 2: no broadest line -> one group per condition set,
            0x15: self._info(0x15, R, 5),          # the more specific first, each closed by its last line
            0x18: self._info(0x18, R, 4, 7),
            0x16: self._info(0x16, 0),             # not random: ends run 2
            0x17: self._info(0x17, R | END, 6),    # run 3: already closed by the stock Random End
        }
        sequence = [0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x18, 0x16, 0x17]
        copies = [{"source_info": f"{f:08X}", "form_id": f"0200{f:04X}", "quest_form": "02000800"} for f in sequence]
        copies.insert(2, {"source_info": "00000010", "form_id": "0300AAAA", "quest_form": "02000801"})  # other quest
        ends: set[str] = set()
        runs = {"closed": 0, "broadest_last": 0, "condition_groups": 0, "already_closed": 0}
        ordered = nvc.close_random_runs(copies, records, ends, runs)
        order = [c["form_id"] for c in ordered]
        self.assertEqual(order[:9], ["02000010", "02000012", "02000011", "02000013", "02000014", "02000018",
                                     "02000015", "02000016", "02000017"])
        self.assertEqual(ends, {"02000011", "02000018", "02000015", "0300AAAA"})
        self.assertEqual(runs, {"closed": 4, "broadest_last": 2, "condition_groups": 2, "already_closed": 1})
        flagged = nvc.copy_info_record({"source_info": "00000011", "form_id": "02000011", "quest_form": "02000800",
                                        "source_quest_form": "00000099"},
                                       {**records, 0x99: cd._parse_nodes(q := nvc.record(b"QUST", 0x99, []), 0,
                                                                         len(q))[0]}, 0x01000ED3, True)
        info = cd._parse_nodes(flagged, 0, len(flagged))[0]
        self.assertEqual(nvc.info_flags(info), R | END)


class MergeIntoNpcPluginTests(unittest.TestCase):
    def _topics(self):
        esm = {0xC8: _esm_dial(0xC8, b"GREETING"), 0xAA: _esm_dial(0xAA, b"HELLO")}
        info = lambda form: nvc.record(b"INFO", form, [(b"DATA", b"\0\0\0")])  # noqa: E731
        return {form: ((lambda existing, f=form: nvc.dial_override(existing if existing is not None else esm[f],
                                                                   [0x01000A00])), info(local), 1)
                for form, local in ((0xC8, 0x01000A01), (0xAA, 0x01000A02))}

    def test_merge_keeps_every_record_and_adds_the_copies(self):
        before = _npc_plugin()
        quest = nvc.record(b"QUST", 0x01000A00, [(b"EDID", b"MyNpcVOCopies006\0"), (b"DATA", b"\x05\x06")])
        after, counts = nvc.merge_copies(before, quest, 1, self._topics(), 0xA03)
        self.assertEqual(nvc.check_merge(before, after, {0xC8, 0xAA}), 4)  # NPC_, DIAL, INFO, QUST unchanged
        self.assertEqual((counts["merged_topics"], counts["new_topics"]), (1, 1))
        npc_group = nvc.group(b"NPC_", 0, nvc.record(b"NPC_", 0x01000ED3, [(b"EDID", b"MyNpc\0")]))
        self.assertIn(npc_group, after)  # byte for byte
        records = cd._records(cd.parse_plugin(after))
        by_id = {r.form_id: r for r in records if r.signature != b"TES4"}
        greeting = by_id[0xC8]
        self.assertEqual([struct.unpack("<I", v)[0] for v in greeting.get_all(b"QSTI")], [0x01000900, 0x01000A00])
        order = [r.form_id for r in records]
        self.assertLess(order.index(0x01000901), order.index(0x01000A01))  # their line first, ours after it
        self.assertLess(order.index(0xC8), order.index(0xAA))
        self.assertIn(0x01000A00, by_id)
        hedr = struct.unpack("<fII", nvc.plugin_header(after)["record"].get_all(b"HEDR")[0])
        self.assertEqual(hedr[1:], (4 + counts["added"], 0xA03))
        self.assertEqual(counts["added"], 1 + 1 + 3)  # quest; GREETING's INFO; HELLO's DIAL, group, INFO
        self.assertEqual(nvc.plugin_header(after)["masters"], ["Oblivion.esm"])

    def test_merge_adds_missing_top_groups_in_order(self):
        before = _npc_plugin(with_dial=False)
        after, _ = nvc.merge_copies(before, b"", 0, self._topics(), 0xA03)
        labels = [n.label for n in cd.parse_plugin(after) if isinstance(n, cd.Group)]
        self.assertEqual(labels, [b"NPC_", b"DIAL", b"QUST"])

    def test_check_merge_catches_a_changed_record(self):
        before = _npc_plugin()
        after = before.replace(b"MyNpcQuest", b"MyNpcQuesX")
        with self.assertRaises(nvc.CopyError):
            nvc.check_merge(before, after, set())

    def test_own_ids_and_merged_copy_detection(self):
        data = _npc_plugin()
        self.assertEqual(nvc.plugin_own_ids(data), {0xED3, 0x900, 0x901})  # the DIAL override is Oblivion.esm's
        self.assertEqual(nvc.merged_copy_quests(data, "MyNpcVO"), [])
        merged, _ = nvc.merge_copies(data, nvc.record(b"QUST", 0x01000A00, [(b"EDID", b"MyNpcVOCopies006\0")]), 1,
                                     {}, 0xA01)
        self.assertEqual(nvc.merged_copy_quests(merged, "MyNpcVO"), ["MyNpcVOCopies006"])

    def test_merged_esp_refuses_the_npc_mods_own_file_and_clashing_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            npc_plugin = Path(tmp) / "MyNpc.esp"
            npc_plugin.write_bytes(_npc_plugin())
            plan = {"masters": ["Oblivion.esm"], "prefix": "MyNpcVO", "copies_plugin": "npc",
                    "quests": [{"form_id": "01000A00", "editor_id": "MyNpcVOCopies006", "priority": 6, "flags": 5}],
                    "copies": [{"form_id": "01000A01"}]}
            args = argparse.Namespace(npc_plugin=npc_plugin, esp=npc_plugin)
            with self.assertRaisesRegex(nvc.CopyError, "own file"):
                nvc.write_merged_esp(args, plan, {}, b"", {})
            args.esp = Path(tmp) / "mine" / "Data" / "MyNpc.esp"
            clash = dict(plan, copies=[{"form_id": "01000901"}])
            with self.assertRaisesRegex(nvc.CopyError, "now used by"):
                nvc.write_merged_esp(args, clash, {}, b"", {})
            moved = dict(plan, masters=["Oblivion.esm", "Other.esp"])
            with self.assertRaisesRegex(nvc.CopyError, "masters"):
                nvc.write_merged_esp(args, moved, {}, b"", {})
            esm = {0xC8: _esm_dial(0xC8, b"GREETING")}
            topics = {0xC8: ([0x01000A00], nvc.record(b"INFO", 0x01000A01, [(b"DATA", b"\0\0\0")]), 1)}
            quest = nvc.record(b"QUST", 0x01000A00, [(b"EDID", b"MyNpcVOCopies006\0")])
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(nvc.write_merged_esp(args, plan, esm, quest, topics), 0)
            self.assertIn("copies_plugin=npc", out.getvalue())
            self.assertIn("kept_records=4", out.getvalue())
            self.assertEqual(npc_plugin.read_bytes(), _npc_plugin())  # the NPC mod's file untouched
            ids = {r.form_id for r in cd._records(cd.parse_plugin(args.esp.read_bytes()))}
            self.assertTrue({0x01000A00, 0x01000A01, 0x01000901, 0x01000ED3} <= ids)



def _two_npc_plugin() -> bytes:
    """A mod plugin with its own NPC (MyNpc, 000ED3) and a change to a stock NPC (00023456)."""
    header = nvc.record(b"TES4", 0, [(b"HEDR", struct.pack("<fII", 1.0, 2, 0x903)),
                                     (b"MAST", b"Oblivion.esm\0"), (b"DATA", b"\0" * 8)])
    own = nvc.record(b"NPC_", 0x01000ED3, [(b"EDID", b"MyNpc\0"), (b"FULL", b"My Npc\0"),
                                           (b"ACBS", struct.pack("<I", 1) + b"\0" * 12)])
    stock = nvc.record(b"NPC_", 0x00023456, [(b"EDID", b"StockGuard\0"), (b"FULL", b"Guard\0"),
                                             (b"ACBS", b"\0" * 16)])
    return header + nvc.group(b"NPC_", 0, own + stock)


class NpcLookupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.plugin = Path(self.tmp.name) / "My Npc.esp"
        self.plugin.write_bytes(_two_npc_plugin())

    def tearDown(self):
        self.tmp.cleanup()

    def test_lists_own_npcs_first_with_where_they_belong(self):
        npcs = nvc.plugin_npcs(self.plugin)
        self.assertEqual([n["editor_id"] for n in npcs], ["MyNpc", "StockGuard"])
        self.assertEqual((npcs[0]["name"], npcs[0]["female"], npcs[0]["local"], npcs[0]["defined_in"]),
                         ("My Npc", True, "000ED3", "My Npc.esp"))
        self.assertEqual(npcs[1]["defined_in"], "Oblivion.esm")

    def test_finds_by_editor_id_or_form_id(self):
        for text in ("MyNpc", "mynpc", "000ED3", "ED3", "01000ED3"):
            self.assertEqual(nvc.find_npc(self.plugin, text)["editor_id"], "MyNpc", text)
        with self.assertRaisesRegex(nvc.CopyError, "no NPC"):
            nvc.find_npc(self.plugin, "Nobody")

    def test_masters_and_form_id_are_worked_out(self):
        npc = nvc.find_npc(self.plugin, "MyNpc")
        masters = nvc.derived_masters(self.plugin, npc)
        self.assertEqual(masters, ["Oblivion.esm", "My Npc.esp"])
        self.assertEqual(nvc.npc_form_id(argparse.Namespace(masters=masters, npc="MyNpc"), npc), 0x01000ED3)
        guard = nvc.find_npc(self.plugin, "StockGuard")
        self.assertEqual(nvc.npc_form_id(argparse.Namespace(masters=masters, npc="StockGuard"), guard), 0x00023456)

    def test_voice_is_read_from_the_race(self):
        esm_races = {0x224FC: {"editor_id": "Breton", "name": "Breton", "voices": (0, 0x907)},
                     0x907: {"editor_id": "Imperial", "name": "Imperial", "voices": (0, 0)}}
        names, source = nvc.npc_voice(self.plugin, {"race": 0x000224FC, "female": True}, esm_races)
        self.assertEqual(names["voice"], "breton_f")  # its own race, not the VNAM (the Remaster has every race)
        self.assertIn("Breton", source)

    def test_a_custom_race_speaks_with_its_voice_race(self):
        header = nvc.record(b"TES4", 0, [(b"HEDR", struct.pack("<fII", 1.0, 1, 0x903)),
                                         (b"MAST", b"Oblivion.esm\0"), (b"DATA", b"\0" * 8)])
        race = nvc.record(b"RACE", 0x01000901, [(b"EDID", b"MyElfRace\0"), (b"FULL", b"Snow Elf\0"),
                                                (b"VNAM", struct.pack("<II", 0x000224FD, 0x00019204))])
        plugin = Path(self.tmp.name) / "Race.esp"
        plugin.write_bytes(header + nvc.group(b"RACE", 0, race))
        esm_races = {0x224FD: {"editor_id": "Nord", "name": "Nord", "voices": (0, 0)},
                     0x19204: {"editor_id": "HighElf", "name": "High Elf", "voices": (0, 0)}}
        names, source = nvc.npc_voice(plugin, {"race": 0x01000901, "female": True}, esm_races)
        self.assertEqual(names, {"voice": "high_elf_f", "voice_folder": "High Elf/F", "event_folder": "high_elf/f"})
        self.assertIn("MyElfRace", source)
        self.assertEqual(nvc.npc_voice(plugin, {"race": 0x01000901, "female": False}, esm_races)[0]["voice"], "nord_m")
        with self.assertRaisesRegex(nvc.CopyError, "neither a stock race"):
            nvc.npc_voice(plugin, {"race": 0x01000999, "female": True}, esm_races)

    def test_stock_races_reads_only_the_race_group(self):
        header = nvc.record(b"TES4", 0, [(b"HEDR", struct.pack("<fII", 1.0, 2, 0x903)), (b"DATA", b"\0" * 8)])
        gmst = nvc.group(b"GMST", 0, nvc.record(b"GMST", 0x10, [(b"EDID", b"sX\0")]))
        race = nvc.group(b"RACE", 0, nvc.record(b"RACE", 0x224FC, [(b"EDID", b"Breton\0"), (b"FULL", b"Breton\0")]))
        esm = Path(self.tmp.name) / "Oblivion.esm"
        esm.write_bytes(header + gmst + race)
        self.assertEqual(nvc.stock_races(esm)[0x224FC]["name"], "Breton")

    def test_topic_types_reads_the_dial_records_compressed_or_not(self):
        import zlib
        header = nvc.record(b"TES4", 0, [(b"HEDR", struct.pack("<fII", 1.0, 4, 0x903)), (b"DATA", b"\0" * 8)])
        hello = nvc.record(b"DIAL", 0xC9, [(b"EDID", b"HELLO\0"), (b"DATA", b"\x01")])
        lines = nvc.group(struct.pack("<I", 0xC9), 7, nvc.record(b"INFO", 0x901, [(b"DATA", b"\0\0\0")]))
        body = b"".join(sig + struct.pack("<H", len(v)) + v for sig, v in [(b"EDID", b"Attack\0"), (b"DATA", b"\x02")])
        packed = struct.pack("<I", len(body)) + zlib.compress(body)
        attack = b"DIAL" + struct.pack("<III", len(packed), 0x40000, 0xCA) + b"\0" * 4 + packed
        greeting = nvc.record(b"DIAL", 0xC8, [(b"EDID", b"GREETING\0"), (b"DATA", b"\x00")])
        esm = Path(self.tmp.name) / "Oblivion.esm"
        esm.write_bytes(header + nvc.group(b"DIAL", 0, hello + lines + attack + greeting))
        self.assertEqual(nvc.topic_types(esm), {"HELLO": "Conversation", "ATTACK": "Combat", "GREETING": "Topic"})

    def test_topics_report_names_what_a_ticked_type_covers(self):
        types = {"HELLO": "Conversation", "GOODBYE": "Conversation", "GREETING": "Topic"}
        report = nvc.topics_report(["hello", "GREETING", "Nope"], ["Conversation"], types)
        self.assertEqual(report, {"extra": ["GREETING"], "covered": ["hello:Conversation"], "unknown": ["Nope"]})
        self.assertEqual(nvc.topics_report([], ["Topic"], types), {"extra": [], "covered": [], "unknown": []})

    def test_wrong_masters_or_form_id_are_refused(self):
        npc = nvc.find_npc(self.plugin, "MyNpc")
        with self.assertRaisesRegex(nvc.CopyError, "Remove masters"):
            nvc.npc_form_id(argparse.Namespace(masters=["Oblivion.esm"], npc="MyNpc"), npc)
        with self.assertRaisesRegex(nvc.CopyError, "01000ED3"):
            nvc.npc_form_id(argparse.Namespace(masters=["Oblivion.esm", "Other.esp", "My Npc.esp"],
                                               npc="01000ED3"), npc)


class ProjectFolderTests(unittest.TestCase):
    def test_plan_and_folders_default_to_the_project_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            parser, subs = nvc.build_parser()
            nvc.apply_project(subs, {"plan": "mine.json", "own_audio": "speak"}, base)
            build = parser.parse_args(["build"])
            self.assertEqual(build.plan, base / "mine.json")  # named: kept
            self.assertEqual((build.work_dir, build.audio_dir, build.takes_dir, build.mod_dir),
                             (base / "work", base / "recordings", base / "takes", base / "output"))
            self.assertEqual(parser.parse_args(["plan"]).work_dir, base / "work")

    def test_the_build_goes_elsewhere_only_with_build_to_folder(self):
        base = Path(".").resolve()
        cases = [({"mod_dir": "E:/MO2/mods/My Voice", "build_to": "project"}, base / "output"),
                 ({"mod_dir": "E:/MO2/mods/My Voice", "build_to": "folder"}, Path("E:/MO2/mods/My Voice")),
                 ({"mod_dir": "E:/MO2/mods/My Voice"}, Path("E:/MO2/mods/My Voice")),  # named before build_to
                 ({"build_to": "folder"}, None),  # mod_dir missing: the command says so
                 ({}, base / "output")]
        for project, expected in cases:
            parser, subs = nvc.build_parser()
            nvc.apply_project(subs, project, base)
            for command in ("esp", "assets", "build"):
                self.assertEqual(parser.parse_args([command]).mod_dir, expected, (project, command))

    def test_a_recordings_folder_never_made_counts_as_none_when_all_is_generated(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            parser, subs = nvc.build_parser()
            nvc.apply_project(subs, {"copies_audio": "convert", "own_audio": "speak"}, base)
            args = parser.parse_args(["check"])
            with contextlib.redirect_stdout(io.StringIO()):
                nvc.fill_detected(args)
            self.assertEqual(args.audio_dir, [])
            self.assertTrue(args.audio_dir_optional)
            (base / "recordings").mkdir()
            args = parser.parse_args(["check"])
            with contextlib.redirect_stdout(io.StringIO()):
                nvc.fill_detected(args)
            self.assertEqual(args.audio_dir, base / "recordings")


if __name__ == "__main__":
    unittest.main()
