"""tool_paths, setup_tools, the generate routing and the web UI server (no network, no CosyVoice)."""
import argparse
import contextlib
import io
import http.client
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import npc_voice as nvc  # noqa: E402
import npc_voice_ui as ui  # noqa: E402
import setup_tools as st  # noqa: E402
import tool_paths as tp  # noqa: E402


def _wav(path: Path, seconds: float, rate: int = 16000) -> Path:
    frames = int(seconds * rate)
    data = b"\0\0" * frames
    path.write_bytes(b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate,
                     rate * 2, 2, 16) + b"data" + struct.pack("<I", len(data)) + data)
    return path


PLAN = {"copies": [{"topic": "HELLO", "source_info": "00012345", "source_quest": "Generic",
                    "responses": [{"key": "000801_1", "n": 1, "text": "Hi there", "emotion": "Neutral",
                                   "emotion_value": 50}]},
                   {"topic": "GOODBYE", "source_info": "00012346", "source_quest": "Generic",
                    "responses": [{"key": "000802_1", "n": 1, "text": "Farewell"}]}],
        "own": [{"kind": "own", "topic": "GREETING", "quest": "MyQuest", "template_info": "00015E0A",
                 "responses": [{"key": "OWN_03B673_1", "n": 1, "text": "Hello, adventurer"}]}]}


class ProgressTests(unittest.TestCase):
    def test_progress_prints_the_first_the_last_and_at_most_one_a_second(self):
        import step_progress
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            progress = step_progress.Progress("decode", 500, "stock recordings decoded")
            for _ in range(500):
                progress.step()
            step_progress.busy("pack", "packing the paks")
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "PROGRESS phase=decode done=0 total=500 what=stock recordings decoded")
        self.assertEqual(lines[-2], "PROGRESS phase=decode done=500 total=500 what=stock recordings decoded")
        self.assertEqual(lines[-1], "PROGRESS phase=pack done=0 total=0 what=packing the paks")
        self.assertLess(len(lines), 6)  # not one per item

    def test_a_one_line_run_gets_a_bar_from_how_long_earlier_lines_took(self):
        import step_progress
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            step_progress.busy("line", "making 000801_1", expect=12.345)
            step_progress.busy("line", "making 000802_1", expect=None)  # first time: no estimate
        self.assertEqual(out.getvalue().splitlines(), [
            "PROGRESS phase=line done=0 total=0 expect=12.3 what=making 000801_1",
            "PROGRESS phase=line done=0 total=0 what=making 000802_1"])
        self.assertIsNone(nvc.line_expect({}, "speak", "Hello there."))
        timing = {"speak": 0.5}
        self.assertEqual(nvc.line_expect(timing, "speak", "x" * 20), 10.0)
        timing["speak"] = nvc.blend(timing["speak"], 1.0)  # a slower line moves the average part way
        self.assertAlmostEqual(timing["speak"], 0.7)
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(nvc.gen_timing(Path(temp)), {})
            (Path(temp) / nvc.GEN_TIMING_FILE).write_text('{"load_s": 31.5, "speak": 0.2, "x": "?"}', encoding="utf-8")
            self.assertEqual(nvc.gen_timing(Path(temp)), {"load_s": 31.5, "speak": 0.2})


class ResumeTests(unittest.TestCase):
    def test_unpack_carries_on_after_the_last_batch_that_finished(self):
        import stock_voice_refs as svr
        paths = [f"Banks/b{i:03}.bnk" for i in range(120)]
        calls = []

        def fake_repak(command, **_):
            asked = [command[i + 1] for i, a in enumerate(command) if a == "-i"]
            calls.append(asked)
            if len(calls) == 2 and fail["second"]:
                return mock.Mock(returncode=1, stderr="stopped")
            out = Path(command[command.index("-o") + 1])
            for p in asked:
                (out / p).parent.mkdir(parents=True, exist_ok=True)
                (out / p).write_bytes(b"BKHD")
            return mock.Mock(returncode=0, stderr="")

        fail = {"second": True}
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(svr.subprocess, "run", fake_repak), \
                mock.patch.object(svr, "pak_reader", lambda *_: None):  # the repak way, as when the pak can't be read
            out = Path(temp)
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(svr.RefError):  # the second batch of 80 fails (a stop, say)
                    svr.unpack(Path("repak"), Path("game.pak"), paths, out, "banks")
            self.assertEqual(len(json.loads((out / "unpacked.json").read_text(encoding="utf-8"))), 80)
            fail["second"] = False
            calls.clear()
            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                svr.unpack(Path("repak"), Path("game.pak"), paths, out, "banks")
            self.assertEqual(calls, [paths[80:]])  # only what the stopped run hadn't taken
            self.assertIn("AUDIO_RESUME unpacked_before=80 to_unpack=40 what=banks", log.getvalue())

    def test_files_are_read_straight_from_a_pak_like_repak_takes_them_out(self):
        import subprocess
        import stock_voice_refs as svr
        repak, _ = tp.find_program("repak")
        if not repak:
            self.skipTest("repak not found")
        files = {"Game/Content/WwiseAudio/Event/a.bnk": b"BKHD" + bytes(range(256)) * 300,
                 "Game/Content/WwiseAudio/Media/b.wem": b"RIFF" + b"\x01\x02" * 70000}
        for compression in (None, "Oodle", "Zlib"):
            with self.subTest(compression=compression), tempfile.TemporaryDirectory() as temp:
                src, out = Path(temp) / "src", Path(temp) / "out"
                for name, data in files.items():
                    (src / name).parent.mkdir(parents=True, exist_ok=True)
                    (src / name).write_bytes(data)
                pak = Path(temp) / "test.pak"
                command = [str(repak), "pack", "--version", "V11", "--mount-point", "../../../"]
                command += ["--compression", compression] if compression else []
                if subprocess.run(command + [str(src), str(pak)], capture_output=True).returncode:
                    self.skipTest(f"repak could not pack with {compression}")
                svr.close_pak_readers()
                log = io.StringIO()
                with contextlib.redirect_stdout(log), \
                        mock.patch.object(svr.subprocess, "run", side_effect=AssertionError("repak was run")):
                    svr.unpack(repak, pak, list(files) + ["Game/missing.bnk"], out, "test")
                for name, data in files.items():
                    self.assertEqual((out / name).read_bytes(), data)
                self.assertIn("AUDIO_UNPACK method=pak_reader files=2 not_in_pak=1", log.getvalue())
                svr.close_pak_readers()

    def test_a_lines_build_stamp_follows_its_audio_and_lip_sync(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            wav = work / "a.wav"
            _wav(wav, 0.2)
            args = argparse.Namespace(work_dir=work, template_event=None, mappings="OR", mod_dir=work / "mod")
            entry = {"kind": "copy", "form_id": "01000800", "responses": [{"key": "000800_1", "n": 1}]}
            plan = {"voice": "breton_f", "container": "X"}
            first = nvc.asset_stamp(args, plan, entry, {"000800_1": wav})
            self.assertEqual(first, nvc.asset_stamp(args, plan, dict(entry, _asset_entries_changed=2),
                                                    {"000800_1": wav}))
            (work / "lipsync").mkdir()
            (work / "lipsync" / "000800_1.json").write_text("{}", encoding="utf-8")
            self.assertNotEqual(first, nvc.asset_stamp(args, plan, entry, {"000800_1": wav}))
            _wav(wav, 0.3)
            self.assertNotEqual(first, nvc.asset_stamp(args, plan, entry, {"000800_1": wav}))


class ToolPathsTests(unittest.TestCase):
    def test_finds_a_program_nested_in_bin(self):
        with tempfile.TemporaryDirectory() as temp:
            nested = Path(temp) / "ffmpeg" / "ffmpeg-n9.1-win64" / "bin"
            nested.mkdir(parents=True)
            (nested / "ffmpeg.exe").write_bytes(b"")
            with mock.patch.object(tp, "BIN", Path(temp)):
                path, where = tp.find_program("ffmpeg")
            self.assertEqual(path, nested / "ffmpeg.exe")
            self.assertEqual(where, "bin")

    def test_a_given_path_wins_and_a_wrong_one_is_not_found(self):
        with tempfile.TemporaryDirectory() as temp:
            exe = Path(temp) / "repak.exe"
            exe.write_bytes(b"")
            self.assertEqual(tp.find_program("repak", exe), (exe, "project"))
            self.assertEqual(tp.find_program("repak", Path(temp) / "nope.exe"), (None, ""))

    def test_game_pak_prefers_steam_then_the_largest(self):
        with tempfile.TemporaryDirectory() as temp:
            paks = Path(temp) / "OblivionRemastered" / "Content" / "Paks"
            paks.mkdir(parents=True)
            (paks / "OblivionRemastered-WinGDK.pak").write_bytes(b"x" * 10)
            (paks / "OblivionRemastered-Small.pak").write_bytes(b"x")
            self.assertEqual(tp.game_pak(Path(temp)).name, "OblivionRemastered-WinGDK.pak")
            (paks / "OblivionRemastered-Windows.pak").write_bytes(b"")
            self.assertEqual(tp.game_pak(Path(temp)).name, "OblivionRemastered-Windows.pak")

    def test_cosyvoice_needs_its_venv_and_model(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "CosyVoice"
            (root / "cosyvoice" / "cli").mkdir(parents=True)
            self.assertEqual(tp.find_cosyvoice(root)["problem"], "no .venv")
            python = tp.venv_python(root)
            python.parent.mkdir(parents=True)
            python.write_bytes(b"")
            self.assertIn("no model", tp.find_cosyvoice(root)["problem"])
            model = root / "pretrained_models" / tp.COSYVOICE_MODEL
            model.mkdir(parents=True)
            (model / "llm.pt").write_bytes(b"")
            self.assertTrue(tp.find_cosyvoice(root)["ok"])


class SetupTests(unittest.TestCase):
    def test_pick_asset_takes_the_newest_ffmpeg_release_build(self):
        release = {"tag_name": "autobuild", "assets": [{"name": n} for n in (
            "ffmpeg-N-130566-g43ba638651-win64-gpl-shared.zip",
            "ffmpeg-n8.1.4-43-gfc652537fd-win64-gpl-shared-8.1.zip",
            "ffmpeg-n9.1-55-g7b14643730-win64-gpl-shared-9.1.zip",
            "ffmpeg-n9.1-55-g7b14643730-win64-lgpl-shared-9.1.zip",
            "ffmpeg-n10.0-1-gabc-win64-gpl-10.0.zip")]}
        self.assertEqual(st.pick_asset(release, st.RELEASES["ffmpeg"][1])["name"],
                         "ffmpeg-n9.1-55-g7b14643730-win64-gpl-shared-9.1.zip")

    def test_pick_asset_fails_clearly(self):
        with self.assertRaises(st.SetupError):
            st.pick_asset({"tag_name": "v1", "assets": [{"name": "repak.msi"}]}, st.RELEASES["repak"][1])


class PortableTests(unittest.TestCase):
    """The tool keeps its downloads, caches and state in its own folder; setup installs only where it
    is told, portable or installed (the user, 2026-12-23)."""

    def test_caches_and_state_stay_in_the_tools_folder(self):
        env = tp.local_cache_env()
        for name in ("PIP_CACHE_DIR", "HF_HOME", "MODELSCOPE_CACHE", "TORCH_HOME", "UV_CACHE_DIR", "XDG_CACHE_HOME"):
            self.assertTrue(Path(env[name]).is_relative_to(tp.ROOT / "cache"), name)
        with mock.patch.dict(os.environ, {"HF_HOME": "D:/mine"}, clear=False):
            os.environ.pop("MODELSCOPE_CACHE", None)
            tp.use_local_caches()
            self.assertEqual(os.environ["HF_HOME"], "D:/mine")  # set by you: kept
            self.assertEqual(os.environ["MODELSCOPE_CACHE"], env["MODELSCOPE_CACHE"])
        self.assertTrue(ui.STATE_FILE.is_relative_to(tp.ROOT / "settings"))
        self.assertTrue(st.DOWNLOADS.is_relative_to(tp.ROOT / "cache"))

    def test_a_portable_uassetgui_keeps_its_mappings_beside_it(self):
        with tempfile.TemporaryDirectory() as temp:
            exe = Path(temp) / "uassetgui" / "UAssetGUI.exe"
            exe.parent.mkdir()
            exe.write_bytes(b"")
            self.assertFalse(tp.uassetgui_portable(exe))
            self.assertFalse(tp.mappings_path(exe).is_relative_to(Path(temp)))  # %LOCALAPPDATA%\UAssetGUI
            tp.make_uassetgui_portable(exe)
            self.assertIn("UAssetGUI", (exe.parent / "Data" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(tp.mappings_path(exe), exe.parent / "Data" / "Mappings" / "OblivionRemastered.usmap")

    def test_programs_are_found_where_setup_installed_them(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "my tools"
            (folder / "repak").mkdir(parents=True)
            (folder / "repak" / "repak.exe").write_bytes(b"")
            settings = Path(temp) / "settings"
            with mock.patch.object(tp, "SETTINGS", settings), \
                    mock.patch.object(tp, "SETUP_FILE", settings / "setup.json"), \
                    mock.patch.object(tp, "BIN", Path(temp) / "bin"):
                self.assertEqual(tp.find_program("repak")[1] == str(folder), False)
                tp.remember_install(folder, "portable")
                tp.remember_install(folder, "installed")  # the same folder again: one entry, the newest way
                self.assertEqual(tp.setup_installs(), [{"dir": str(folder.resolve()), "mode": "installed"}])
                self.assertEqual(tp.find_program("repak"), (folder / "repak" / "repak.exe", str(folder.resolve())))
                self.assertEqual(tp.numpy_lib(folder).parent, folder)

    def test_the_user_path_gets_a_folder_once(self):
        self.assertEqual(st.merged_path("C:\\a;C:\\b", "D:\\tools\\ffmpeg"), "C:\\a;C:\\b;D:\\tools\\ffmpeg")
        self.assertIsNone(st.merged_path("C:\\a;d:\\Tools\\ffmpeg\\", "D:\\tools\\ffmpeg"))
        self.assertEqual(st.merged_path("", "D:\\t"), "D:\\t")

    def run_setup(self, *argv, programs=None, dumped=None, mappings=None):
        found = {n: {"path": "x.exe", "where": "bin"} for n in tp.PROGRAMS}
        found.update(programs or {})
        report = {"programs": found, "game_dir": {"path": "G", "where": "Steam"}, "numpy": True,
                  "cosyvoice": {"ok": True, "root": "C"}, "mappings": {"ok": mappings is None}, "dotnet8": True}
        out = io.StringIO()
        with mock.patch.object(st.tp, "report", return_value=report), \
                mock.patch.object(st, "interactive", return_value=False), \
                mock.patch.object(st, "install_program") as install, \
                mock.patch.object(st.tp, "remember_install") as remember, \
                mock.patch.object(st, "find_dumped_mappings", return_value=dumped), \
                mock.patch.object(st.tp, "mappings_path", return_value=mappings or Path("M.usmap")), \
                mock.patch.object(st.os, "name", "nt"), contextlib.redirect_stdout(out):
            st.main(list(argv))
        return out.getvalue(), install, remember

    def test_setup_installs_nothing_until_told_where_and_how(self):
        log, install, _ = self.run_setup("--yes", "--no-cosyvoice", programs={"ffmpeg": {"path": None, "where": ""}})
        self.assertIn("SETUP_NEEDS name=install_choice", log)
        install.assert_not_called()
        with tempfile.TemporaryDirectory() as temp:
            log, install, remember = self.run_setup("--yes", "--no-cosyvoice", "--dir", temp, "--mode", "portable",
                                                    programs={"ffmpeg": {"path": None, "where": ""}})
            self.assertIn(f"SETUP_CHOICE dir={Path(temp).resolve()} mode=portable", log)
            install.assert_called_once_with("ffmpeg", Path(temp).resolve(), "portable")
            remember.assert_called_once_with(Path(temp).resolve(), "portable")

    def test_mappings_go_outside_the_tool_only_when_installed_is_chosen(self):
        with tempfile.TemporaryDirectory() as temp:
            dumped = Path(temp) / "Mappings.usmap"
            dumped.write_bytes(b"usmap")
            outside = Path(temp) / "LocalAppData" / "UAssetGUI" / "Mappings" / "OblivionRemastered.usmap"
            log, _, _ = self.run_setup("--yes", "--no-cosyvoice", dumped=dumped, mappings=outside)
            self.assertIn("SETUP_NEEDS name=mappings_copy", log)
            self.assertFalse(outside.exists())
            log, _, _ = self.run_setup("--yes", "--no-cosyvoice", "--dir", temp, "--mode", "installed",
                                       dumped=dumped, mappings=outside)
            self.assertIn("SETUP_INSTALLED name=mappings", log)
            self.assertEqual(outside.read_bytes(), b"usmap")

    def test_a_portable_uassetgui_install_is_made_portable_and_installed_ones_go_on_path(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)

            def fake_download(_url, dest):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"exe")
                return dest

            release = {"tag_name": "v1", "assets": [{"name": "UAssetGUI.exe", "browser_download_url": "u"}]}
            with mock.patch.object(st, "fetch_json", return_value=release), \
                    mock.patch.object(st, "download", fake_download), \
                    mock.patch.object(st, "DOWNLOADS", folder / "dl"), \
                    mock.patch.object(st, "add_to_user_path") as add, contextlib.redirect_stdout(io.StringIO()):
                exe = st.install_program("uassetgui", folder / "portable", "portable")
                self.assertTrue(tp.uassetgui_portable(exe))
                add.assert_not_called()
                exe = st.install_program("uassetgui", folder / "installed", "installed")
                self.assertFalse(tp.uassetgui_portable(exe))
                add.assert_called_once_with(exe.parent)

    def test_the_page_asks_where_and_how_before_setup_runs(self):
        self.assertEqual(ui.tool_command("setup", None, ["--dir", "D:/t", "--mode", "portable"])[-6:],
                         ["--yes", "--no-cosyvoice", "--dir", "D:/t", "--mode", "portable"])


class GenerateRoutingTests(unittest.TestCase):
    def args(self, copies, own, work, **more):
        return argparse.Namespace(copies_audio=copies, own_audio=own, work_dir=work, **more)

    def test_speak_is_the_target_voice_saying_the_words(self):
        # the user, 2026-12-30: speak = the lines spoken anew in the target voice (CosyVoice's TTS), both kinds
        work, clip = Path("W"), Path("voices/ex04_default_long.wav")
        args = self.args("speak", "speak", work, convert_to=clip)
        jobs = {j["key"]: j for j in nvc.generation_jobs(PLAN, args, set(), {})}
        for key in ("000801_1", "OWN_03B673_1"):
            job = jobs[key]
            self.assertEqual((job["mode"], job["source"], job["sample"], job["skip"]),
                             ("speak", "target", "voice-ex04_default_long", ""))
            self.assertEqual((job["dest"], job["stale"]), (work / "tts" / f"{key}.wav", [work / "vc" / f"{key}.wav"]))
        self.assertEqual(nvc.generated_dirs(args), [work / "tts"])

    def test_convert_turns_the_source_chosen_for_each_kind_into_the_target_voice(self):
        work = Path("W")
        with tempfile.TemporaryDirectory() as temp:
            clip = Path(temp) / "source.wav"
            clip.write_bytes(b"RIFF source")
            take, rec = Path("takes/000801_1.wav"), Path("rec/000802_1.wav")

            def jobs(copies_source=None, own_source=None, source_voice=None, recorded=(), takes=None, have=None):
                args = self.args("convert", "convert", work, copies_source=copies_source, own_source=own_source,
                                 source_voice=source_voice)
                return {j["key"]: j for j in nvc.generation_jobs(PLAN, args, set(recorded), takes or {}, None, {},
                                                                 have or {})}
            # copies: the game's recording by default, whatever takes there are
            j = jobs(takes={"000801_1": take})
            self.assertEqual((j["000801_1"]["source"], j["000801_1"]["dest"]), ("stock", work / "vc" / "000801_1.wav"))
            # yours: a take, else a recording (with recordings ignore), else the game's recording
            j = jobs("yours", recorded={"000802_1"}, takes={"000801_1": take}, have={"000802_1": {"recording": rec}})
            self.assertEqual((j["000801_1"]["source"], j["000801_1"]["take"]), ("take", take))
            self.assertEqual((j["000802_1"]["source"], j["000802_1"]["sample"], j["000802_1"]["take"]),
                             ("sample", "recording", rec))
            self.assertEqual(jobs("yours")["000801_1"]["source"], "stock")
            # the stock voice says the words anew (what speak was): its speech goes with the spoken ones
            j = jobs("stockvoice")["000801_1"]
            self.assertEqual((j["source"], j["sample"], j["dest"]), ("stockvoice", "stockvoice", work / "tts" / "000801_1.wav"))
            # own lines: recreated in the stock voice by default
            own = jobs()["OWN_03B673_1"]
            self.assertEqual((own["source"], own["dest"]), ("stockvoice", work / "tts" / "OWN_03B673_1.wav"))
            # a source voice says them: none set, or a missing clip, is missing; a clip is its voice-<clip> sample
            self.assertEqual(jobs(own_source="voice")["OWN_03B673_1"]["skip"], "no_source_voice")
            self.assertEqual(jobs(own_source="voice", source_voice=Path(temp) / "gone.wav")["OWN_03B673_1"]["skip"],
                             "no_source_voice")
            own = jobs(own_source="voice", source_voice=clip)["OWN_03B673_1"]
            self.assertEqual((own["source"], own["sample"], own["voice_clip"], own["skip"]),
                             ("voice", "voice-source", clip, ""))
            self.assertEqual(own["dest"], work / "tts" / "OWN_03B673_1.wav")
            # yours: your take, else your recording; neither is missing
            self.assertEqual(jobs(own_source="yours")["OWN_03B673_1"]["skip"], "no_take")
            args = self.args("record", "convert", work, own_source="voice")
            self.assertEqual(nvc.generated_dirs(args), [work / "tts"])
            args.own_source = "yours"
            self.assertEqual(nvc.generated_dirs(args), [work / "vc"])

    def test_the_stock_voice_as_target_converts_nothing(self):
        # the user, 2026-12-30: stock voice as the target voice: no convert, the modded lines in the stock voice
        work = Path("W")
        for own in ("speak", "convert"):
            args = self.args("convert", own, work, target_voice="stock", copies_source="yours", own_source="voice")
            have = {"000801_1": {"stock": Path("stock/a.wav")}}
            jobs = {j["key"]: j for j in nvc.generation_jobs(PLAN, args, set(), {}, None, {}, have)}
            self.assertEqual((jobs["000801_1"]["skip"], jobs["000801_1"]["sample"]), ("as_is", "stock"))  # the game's
            mine = jobs["OWN_03B673_1"]
            self.assertEqual((mine["source"], mine["as_is"], mine["skip"]), ("stockvoice", True, ""))
            self.assertEqual(mine["dest"], nvc.sample_dir(work, "OWN_03B673_1") / "stockvoice.wav")
            self.assertEqual(nvc.generated_dirs(args), [])
        args = self.args("speak", "record", work, target_voice="stock")  # copies spoken anew by the stock voice
        job = nvc.generation_jobs(PLAN, args, set(), {})[0]
        self.assertEqual((job["source"], job["as_is"]), ("stockvoice", True))
        # a picked sample is used as it is; the stock voice's is made if missing
        nvc_choices = {"000801_1": {"sample": "rec-1", "use": "convert"}, "OWN_03B673_1": {"sample": "stockvoice", "use": "convert"}}
        jobs = {j["key"]: j for j in nvc.generation_jobs(PLAN, args, set(), {}, None, nvc_choices, {})}
        self.assertEqual(jobs["000801_1"]["skip"], "as_is")
        self.assertTrue(jobs["OWN_03B673_1"]["as_is"])
        self.assertEqual(nvc.target_label(args), "stock voice")
        # and the game's lines would stay as they are, so none are copied: no_copies is fixed on
        fixed = ui.fixed_value("no_copies", {"target_voice": "stock"}, ui.setting_defaults())
        self.assertEqual(fixed[0], True)
        self.assertIsNone(ui.fixed_value("no_copies", {"target_voice": "clip"}, ui.setting_defaults()))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "stock.json"
            path.write_text(json.dumps({"target_voice": "stock", "own_lines": True}), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertTrue(nvc.load_project(path, report=True)["no_copies"])
            self.assertIn("PROJECT_NO_COPIES target_voice=stock", out.getvalue())

    def test_an_old_project_is_read_as_it_was_made(self):
        # 1.0.0's speak was the stock voice saying the words, then converted; its own-line convert was your take
        self.assertEqual(nvc.migrate_audio({"copies_audio": "speak", "own_audio": "speak"}),
                         {"copies_audio": "convert", "copies_source": "stockvoice",
                          "own_audio": "convert", "own_source": "stockvoice"})
        self.assertEqual(nvc.migrate_audio({"copies_audio": "convert", "own_audio": "convert"}),
                         {"copies_audio": "convert", "own_audio": "convert", "own_source": "yours"})
        new = {"copies_audio": "speak", "copies_source": "stock", "own_audio": "speak", "own_source": "stockvoice"}
        self.assertEqual(nvc.migrate_audio(new), new)  # a project naming its sources is the new speak
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "old.json"
            path.write_text(json.dumps({"copies_audio": "convert", "own_audio": "speak"}), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(nvc.load_project(path)["own_source"], "stockvoice")  # the page's: no line
                self.assertEqual(out.getvalue(), "")
                nvc.load_project(path, report=True)
            self.assertIn("PROJECT_AUDIO_MIGRATED own_audio=convert own_source=stockvoice", out.getvalue())
            self.assertEqual(ui.page_settings(json.loads(path.read_text(encoding="utf-8")))["own_audio"], "convert")
            fresh = ui.starter_project(Path(temp), "Anna")
            self.assertEqual((fresh["copies_source"], fresh["own_source"]), ("stock", "stockvoice"))

    def test_each_mode_goes_to_its_folder_and_a_recording_does_not_stop_it(self):
        work = Path("W")
        jobs = {j["key"]: j for j in nvc.generation_jobs(PLAN, self.args("convert", "speak", work), {"000802_1"}, {})}
        self.assertEqual(jobs["000801_1"]["source"], "stock")
        self.assertEqual(jobs["000801_1"]["dest"], work / "vc" / "000801_1.wav")
        self.assertEqual(jobs["000801_1"]["stale"], [work / "tts" / "000801_1.wav"])
        # a recording is a sample: the line is still made its kind's way (the user, 2026-12-23)
        self.assertEqual((jobs["000802_1"]["skip"], jobs["000802_1"]["dest"]), ("", work / "vc" / "000802_1.wav"))
        self.assertEqual(jobs["OWN_03B673_1"]["dest"], work / "tts" / "OWN_03B673_1.wav")

    def test_converting_an_own_line_needs_your_take(self):
        args = self.args("record", "convert", Path("W"), own_source="yours")
        jobs = {j["key"]: j for j in nvc.generation_jobs(PLAN, args, set(), {})}
        self.assertEqual(jobs["000801_1"]["skip"], "recorded_mode")
        self.assertEqual(jobs["OWN_03B673_1"]["skip"], "no_take")
        take = Path("takes/OWN_03B673_1.flac")
        jobs = {j["key"]: j for j in nvc.generation_jobs(PLAN, args, set(), {"OWN_03B673_1": take})}
        self.assertEqual((jobs["OWN_03B673_1"]["source"], jobs["OWN_03B673_1"]["take"]), ("take", take))

    def test_an_audition_makes_any_line_in_the_clips_voice_apart_from_the_build(self):
        args = argparse.Namespace(copies_audio="record", own_audio="record", work_dir=Path("W"),
                                  convert_to=Path("voices/ex04_default_long.wav"))
        jobs = {j["key"]: j for j in nvc.audition_jobs(PLAN, args, {})}
        folder = Path("W") / "audition" / "ex04_default_long"
        self.assertEqual((jobs["000801_1"]["mode"], jobs["000801_1"]["source"]), ("convert", "stock"))
        self.assertEqual(jobs["000801_1"]["dest"], folder / "000801_1.wav")
        own = jobs["OWN_03B673_1"]  # an own line set to record is spoken, by the clip's voice itself
        self.assertEqual((own["mode"], own["source"], own["dest"]), ("speak", "target", folder / "OWN_03B673_1.wav"))
        self.assertFalse(any(j["skip"] or j["stale"] for j in jobs.values()))
        self.assertNotIn(folder, nvc.generated_dirs(args))
        args.own_audio, args.own_source = "convert", "yours"
        self.assertEqual(nvc.audition_jobs(PLAN, args, {})[-1]["skip"], "no_take")

    def test_an_audition_needs_lines_and_a_clip(self):
        base = dict(audition=True, copies_audio="convert", own_audio="record", argv=[])
        with self.assertRaisesRegex(nvc.CopyError, "needs --keys"):
            nvc.generate(argparse.Namespace(keys=None, convert_to=Path("x.wav"), **base))
        with self.assertRaisesRegex(nvc.CopyError, "needs --convert-to"):
            nvc.generate(argparse.Namespace(keys=["000801_1"], convert_to=Path("missing.wav"), **base))

    def test_the_projects_way_is_made_by_even_with_a_recording(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rec, work = root / "rec", root / "work"
            rec.mkdir()
            (work / "vc").mkdir(parents=True)
            (work / "tts").mkdir()
            _wav(rec / "000801_1.wav", 0.1)
            _wav(rec / "000801_1.ogg", 0.1)  # two recordings: only a fault for a line that uses them
            _wav(rec / "OWN_03B673_1.wav", 0.1)
            _wav(work / "vc" / "000801_1.wav", 0.2)
            plan = root / "plan.json"
            plan.write_text(json.dumps(PLAN), encoding="utf-8")
            args = argparse.Namespace(plan=plan, work_dir=work, audio_dir=rec, takes_dir=None,
                                      copies_audio="convert", own_audio="record")
            inputs, duplicates, _ = nvc.line_inputs(args, PLAN)
            self.assertEqual(inputs["000801_1"], work / "vc" / "000801_1.wav")  # convert: not the recording
            self.assertEqual(inputs["OWN_03B673_1"], rec / "OWN_03B673_1.wav")  # record: the recording
            self.assertNotIn("000802_1", inputs)  # convert, not made yet: no audio
            self.assertEqual(duplicates, [])
            nvc.set_choice(plan, "000801_1", "recording", "as_is")  # picked on the Lines page
            inputs, duplicates, _ = nvc.line_inputs(args, PLAN)
            self.assertEqual(inputs["000801_1"].parent, rec)
            self.assertEqual(duplicates, ["000801_1"])

    def test_generated_audio_is_a_fallback_not_a_duplicate(self):
        with tempfile.TemporaryDirectory() as temp:
            rec, gen = Path(temp) / "rec", Path(temp) / "work" / "vc"
            rec.mkdir()
            gen.mkdir(parents=True)
            _wav(rec / "000801_1.wav", 0.1)
            _wav(gen / "000801_1.wav", 0.1)
            _wav(gen / "000802_1.wav", 0.1)
            _wav(gen / "ZZZ.wav", 0.1)
            args = self.args("convert", "record", Path(temp) / "work")
            self.assertEqual(nvc.generated_dirs(args), [gen])
            found, duplicates, extra = nvc.find_inputs(rec, {"000801_1", "000802_1"}, nvc.generated_dirs(args))
            self.assertEqual(found["000801_1"].parent, rec)
            self.assertEqual(found["000802_1"].parent, gen)
            self.assertEqual((duplicates, extra), ([], []))


MO2_INI_TEXT = ("[General]\ngameName=Oblivion Remastered\n"
                "gamePath=@ByteArray(d:\\\\games\\\\Oblivion Remastered)\n[Settings]\nlog_level=1\n")


class Mo2Tests(unittest.TestCase):
    def test_finds_the_instance_above_a_project_path_and_its_mods_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            mo2 = Path(temp) / "MO2"
            (mo2 / "mods" / "NPC Mod" / "Data").mkdir(parents=True)
            (mo2 / "ModOrganizer.ini").write_text(MO2_INI_TEXT, encoding="utf-8")
            plugin = mo2 / "mods" / "NPC Mod" / "Data" / "npc.esp"
            with mock.patch.object(tp, "_nxm_handler_dir", return_value=None), \
                    mock.patch.dict(os.environ, {"LOCALAPPDATA": str(Path(temp) / "none")}):
                found, how = tp.find_mo2([plugin])
                self.assertEqual((found["mods"], found["game"]), (mo2 / "mods", "Oblivion Remastered"))
                self.assertIn("above", how)
                (mo2 / "ModOrganizer.ini").write_text(MO2_INI_TEXT.replace("Oblivion Remastered", "Skyrim"),
                                                      encoding="utf-8")
                self.assertEqual(tp.find_mo2([plugin]), (None, ""))  # another game's MO2
                (mo2 / "ModOrganizer.ini").write_text(MO2_INI_TEXT + "base_directory=" + str(Path(temp) / "base")
                                                      .replace("\\", "/") + "\n", encoding="utf-8")
                self.assertEqual(tp.find_mo2([plugin]), (None, ""))  # its base_directory has no mods folder

    def test_install_copies_in_place_removes_its_old_files_and_asks_about_a_foreign_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            mo2 = root / "MO2"
            (mo2 / "mods").mkdir(parents=True)
            (mo2 / "ModOrganizer.ini").write_text(MO2_INI_TEXT, encoding="utf-8")
            (root / "voice-plan.json").write_text(json.dumps(PLAN), encoding="utf-8")
            project = root / "my-npc.json"
            project.write_text(json.dumps({"plan": "voice-plan.json", "output_plugin": "My NPC Voice.esp",
                                           "copies_audio": "record"}), encoding="utf-8")
            out = root / "output"
            (out / "Data" / "Sound").mkdir(parents=True)
            (out / "Data" / "My NPC Voice.esp").write_bytes(b"TES4")
            (out / "Data" / "Sound" / "a.mp3").write_bytes(b"one")
            (out / "Data" / "Sound" / "old.mp3").write_bytes(b"old")
            (out / "Data" / "Old Name.esp").write_bytes(b"TES4")
            dest = mo2 / "mods" / "My NPC Voice"
            log = io.StringIO()
            with mock.patch.object(tp, "find_mo2", return_value=(tp.mo2_instance(mo2), "test")), \
                    mock.patch.object(tp, "game_running", return_value=False), \
                    mock.patch.object(tp, "mo2_running", return_value=False), contextlib.redirect_stdout(log):
                self.assertEqual(ui.mo2_target(project)["dest"], str(dest))
                first = ui.install_in_mo2(project)
                self.assertEqual((first["copied"], first["new"]), (4, True))
                self.assertEqual((dest / "Data" / "Sound" / "a.mp3").read_bytes(), b"one")
                (out / "Data" / "Sound" / "a.mp3").write_bytes(b"two")
                (out / "Data" / "Sound" / "old.mp3").unlink()
                (out / "Data" / "Old Name.esp").unlink()
                (dest / "meta.ini").write_text("[General]\n", encoding="utf-8")  # MO2's own
                second = ui.install_in_mo2(project)
                self.assertEqual((second["copied"], second["unchanged"], second["new"]), (1, 1, False))
                self.assertEqual(second["removed"], ["Data/Sound/old.mp3"])
                self.assertEqual(second["kept"], ["Data/Old Name.esp"])  # a plugin is never deleted
                self.assertTrue((dest / "Data" / "Old Name.esp").is_file())
                self.assertEqual((dest / "Data" / "Sound" / "a.mp3").read_bytes(), b"two")
                (mo2 / "mods" / "My NPC Voice" / "Data" / "theirs.txt").write_text("x", encoding="utf-8")
                with self.assertRaises(RuntimeError):  # not this build's: the page asks first
                    ui.install_in_mo2(project)
                third = ui.install_in_mo2(project, confirm=True)
                self.assertEqual((third["foreign"], third["copied"]), (1, 0))
                self.assertTrue((dest / "Data" / "theirs.txt").is_file())
                (dest / "Data" / "Sound" / "8846").mkdir()
                (dest / "Data" / "Sound" / "8846" / "a.mp3").write_bytes(b"two")  # the same file elsewhere
                self.assertEqual(ui.mo2_target(project)["doubles"], ["Data/Sound/8846/a.mp3"])
                with self.assertRaises(ValueError):  # both would load: refused even with confirm
                    ui.install_in_mo2(project, confirm=True)
                with mock.patch.object(tp, "game_running", return_value=True), self.assertRaises(ValueError):
                    ui.install_in_mo2(project)
            text = log.getvalue()
            self.assertIn(f"UI_MO2_INSTALL dest={dest} copied=4 unchanged=0 removed=0", text)
            self.assertIn("UI_MO2_INSTALL dest=", text)
            self.assertIn("copied=1 unchanged=1 removed=1 kept_plugins=1", text)
            self.assertIn("UI_MO2_INSTALL_ASK", text)
            self.assertIn("UI_MO2_INSTALL_REFUSED reason=doubles", text)
            self.assertIn("UI_MO2_INSTALL_REFUSED reason=game_running", text)


class UiServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        root = Path(cls.temp.name)
        cls.root = root
        (root / "voice-plan.json").write_text(json.dumps(PLAN), encoding="utf-8")
        (root / "recordings").mkdir()
        _wav(root / "recordings" / "000801_1.wav", 0.5)
        cls.project = root / "my-npc.json"
        cls.project.write_text(json.dumps({"_about": "kept", "plan": "voice-plan.json", "work_dir": "work",
                                           "audio_dir": "recordings", "mod_dir": "My Voice",
                                           "copies_audio": "record"}), encoding="utf-8")
        cls.state = mock.patch.object(ui, "STATE_FILE", root / "ui-state" / "ui.json")
        cls.state.start()
        ui.STATE.__init__()
        ui.STATE.remember(cls.project)
        ui.Handler.token = "test-key"
        cls.server = ui.ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.state.stop()
        cls.temp.cleanup()

    def call(self, method, path, body=None, key="test-key", raw=False, host="127.0.0.1"):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=30)
        headers = {"X-Token": key, "Host": host}
        data = body if raw else (json.dumps(body).encode() if body is not None else None)
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        payload = r.read()
        conn.close()
        try:
            return r.status, json.loads(payload)
        except ValueError:
            return r.status, payload

    def test_needs_the_key_and_a_local_host(self):
        self.assertEqual(self.call("GET", "/api/schema", key="wrong")[0], 403)
        self.assertEqual(self.call("GET", "/api/schema", host="evil.example")[0], 403)
        self.assertEqual(self.call("POST", "/api/stop", {}, key="")[0], 403)
        self.assertEqual(self.call("GET", "/api/schema")[0], 200)

    def test_a_refreshed_page_drops_its_requests_without_a_traceback(self):
        # Refreshing aborts the page's open requests: writing the answer raises ConnectionAbortedError.
        real_send = ui.Handler._send

        def gone(handler, code, body, *rest, **kw):
            if handler.path.startswith("/api/lines"):
                raise ConnectionAbortedError(10053, "An established connection was aborted")
            return real_send(handler, code, body, *rest, **kw)

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ui.Handler, "_send", gone), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            with self.assertRaises((http.client.HTTPException, OSError)):
                self.call("GET", "/api/lines")
            self.assertEqual(self.call("GET", "/api/schema")[0], 200)  # the server goes on
        self.assertIn("UI_REQUEST_DROPPED path=/api/lines (ConnectionAbortedError", out.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        self.assertNotIn("Exception occurred", err.getvalue())

    def test_lines_report_sources_and_lengths(self):
        status, report = self.call("GET", "/api/lines")
        self.assertEqual(status, 200)
        rows = {r["key"]: r for r in report["rows"]}
        self.assertEqual(rows["000801_1"]["source"], "recorded")
        self.assertAlmostEqual(rows["000801_1"]["seconds"], 0.5, places=2)
        self.assertEqual(rows["000802_1"]["file"], "")
        self.assertEqual(rows["OWN_03B673_1"]["stock_line"], "00015E0A_1")

    def test_the_script_exports_and_an_edited_one_imports_after_a_dry_run(self):
        out = io.StringIO()
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=30)
        with contextlib.redirect_stdout(out):
            conn.request("GET", "/api/script", headers={"X-Token": "test-key", "Host": "127.0.0.1"})
            r = conn.getresponse()
            data = r.read()
        conn.close()
        self.assertEqual(r.status, 200)
        self.assertEqual((r.getheader("X-File-Name"), r.getheader("X-Lines")), ("my-npc%20-%20script.csv", "3"))
        text = data.decode("utf-8-sig")
        self.assertIn("000802_1,copy,GOODBYE,Generic,,Farewell,Farewell,", text)
        edited = text.replace("Farewell,Farewell,", "Farewell,Farewell then.,").encode("utf-8")
        with contextlib.redirect_stdout(out):
            status, dry = self.call("POST", "/api/script?dry=1&name=mine.csv", edited, raw=True)
            self.assertEqual((status, [e["key"] for e in dry["edited"]], dry["dry_run"]), (200, ["000802_1"], True))
            self.assertNotIn("000802_1", nvc.load_spoken(self.root / "voice-plan.json"))
            status, done = self.call("POST", "/api/script?name=mine.csv", edited, raw=True)
        self.assertEqual(status, 200, done)
        self.assertEqual(nvc.load_spoken(self.root / "voice-plan.json")["000802_1"]["spoken"], "Farewell then.")
        log = out.getvalue()
        self.assertIn("UI_SCRIPT_EXPORT lines=3 edited=0", log)
        self.assertIn("dry_run=yes file=mine.csv", log)
        self.assertNotIn("UI_SCRIPT_IMPORT_EDIT", log.split("dry_run=yes")[0])  # a dry run logs no line by line
        self.assertIn("UI_SCRIPT_IMPORT_EDIT key=000802_1 was='Farewell' now='Farewell then.'", log)
        self.assertEqual(self.call("POST", "/api/script", b"nonsense", raw=True)[0], 400)
        with contextlib.redirect_stdout(io.StringIO()):
            nvc.set_spoken(self.root / "voice-plan.json", "000802_1", None)  # as it was, for the other tests

    def test_upload_keeps_the_old_file_aside(self):
        _wav(self.root / "recordings" / "000802_1.mp3", 0.1)  # not really an mp3: only its name matters
        status, out = self.call("POST", "/api/upload?key=000802_1&ext=wav", _wav(self.root / "x.wav", 0.2).read_bytes(),
                                raw=True)
        self.assertEqual(status, 200, out)
        self.assertTrue((self.root / "recordings" / "000802_1.wav").is_file())
        self.assertFalse((self.root / "recordings" / "000802_1.mp3").exists())
        self.assertEqual(len(list((self.root / "recordings" / "_replaced").rglob("000802_1.mp3"))), 1)
        self.assertEqual(self.call("POST", "/api/upload?key=NOT_A_LINE&ext=wav", b"x", raw=True)[0], 400)
        self.assertNotIn("000802_1", nvc.load_choices(self.root / "voice-plan.json"))  # record: Made by uses it
        saved = self.project.read_text(encoding="utf-8")
        self.project.write_text(json.dumps(dict(json.loads(saved), own_audio="speak")), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status, _ = self.call("POST", "/api/upload?key=OWN_03B673_1&ext=wav",
                                  _wav(self.root / "y.wav", 0.2).read_bytes(), raw=True)
        try:
            # recordings ignore (the default): kept as a sample, not picked
            self.assertEqual(status, 200)
            self.assertNotIn("OWN_03B673_1", nvc.load_choices(self.root / "voice-plan.json"))
            self.assertIn("UI_RECORDING_NOT_USED key=OWN_03B673_1", out.getvalue())
            self.project.write_text(json.dumps(dict(json.loads(saved), own_audio="speak", recordings="convert")),
                                    encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status, _ = self.call("POST", "/api/upload?key=OWN_03B673_1&ext=wav",
                                      _wav(self.root / "y.wav", 0.2).read_bytes(), raw=True)
            self.assertEqual(status, 200)
            self.assertIn("UI_RECORDING_USED key=OWN_03B673_1 recordings=convert", out.getvalue())
            row = {r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}["OWN_03B673_1"]
            self.assertEqual(row["choice"], {"sample": "recording", "use": "convert", "explicit": False})
            self.assertTrue(row["needs_convert"])
        finally:
            self.project.write_text(saved, encoding="utf-8")
            (self.root / "recordings" / "OWN_03B673_1.wav").unlink(missing_ok=True)
            nvc.choices_path(self.root / "voice-plan.json").unlink(missing_ok=True)
        self.assertEqual(self.call("POST", "/api/upload?key=000801_1&ext=exe", b"x", raw=True)[0], 400)

    def test_audio_serves_only_lines_of_the_plan(self):
        status, body = self.call("GET", "/api/audio?which=yours&key=000801_1")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"RIFF"))
        self.assertEqual(self.call("GET", "/api/audio?which=yours&key=..%5C..%5Cmy-npc")[0], 404)

    def test_save_keeps_notes_and_drops_empty_values(self):
        status, out = self.call("POST", "/api/project", {"settings": {
            "plan": "voice-plan.json", "work_dir": "work", "audio_dir": "recordings", "mod_dir": "My Voice",
            "copies_audio": "convert", "convert_to": "", "topics": []}})
        self.assertEqual(status, 200, out)
        saved = json.loads(self.project.read_text(encoding="utf-8"))
        self.assertEqual(saved["_about"], "kept")
        self.assertEqual(saved["copies_audio"], "convert")
        self.assertNotIn("convert_to", saved)
        self.assertEqual(self.call("GET", "/api/audio?which=voice&key=-")[0], 404)  # no target voice yet
        out = io.StringIO()
        with contextlib.redirect_stdout(out):  # the Lines page sets the target voice
            status, _ = self.call("POST", "/api/project", {"settings": dict(saved, convert_to="recordings/000801_1.wav")})
        self.assertEqual(status, 200)
        self.assertIn("UI_TARGET_VOICE convert_to=recordings/000801_1.wav was=None", out.getvalue())
        status, body = self.call("GET", "/api/audio?which=voice&key=-")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"RIFF"))
        bad = self.call("POST", "/api/project", {"settings": {"copies_audio": "sing"}})
        self.assertEqual(bad[0], 400)
        self.project.write_text(json.dumps({"_about": "kept", "plan": "voice-plan.json", "work_dir": "work",
                                            "audio_dir": "recordings", "mod_dir": "My Voice",
                                            "copies_audio": "record"}), encoding="utf-8")

    def test_setup_from_the_page_needs_where_and_how(self):
        self.assertEqual(self.call("POST", "/api/run", {"commands": ["setup"]})[0], 400)
        self.assertEqual(self.call("POST", "/api/run", {"commands": ["setup"], "install_mode": "sideways",
                                                        "install_dir": "D:/t"})[0], 400)
        out = io.StringIO()
        with mock.patch.object(ui, "start_job", return_value={"name": "setup"}) as start, \
                contextlib.redirect_stdout(out):
            status, _ = self.call("POST", "/api/run", {"commands": ["setup-cosyvoice"], "install_mode": "installed",
                                                       "install_dir": "D:/voice tools"})
        self.assertEqual(status, 200)
        cmd = start.call_args[0][0][0]
        self.assertEqual(cmd[cmd.index("--dir"):cmd.index("--dir") + 4], ["--dir", str(Path("D:/voice tools")),
                                                                          "--mode", "installed"])
        self.assertIn("UI_SETUP_CHOICE dir=D:/voice tools mode=installed", out.getvalue())
        self.assertEqual(set(self.call("GET", "/api/status")[1]["install_defaults"]), {"portable", "installed"})

    def test_run_refuses_unknown_commands(self):
        status, out = self.call("POST", "/api/run", {"commands": ["plan; del *"]})
        self.assertEqual(status, 400)
        self.assertIn("unknown command", out["error"])

    def test_new_projects_stay_out_of_mod_folders(self):
        mod = self.root / "mods" / "Some NPC"
        mod.mkdir(parents=True)
        (mod / "meta.ini").write_text("[General]", encoding="utf-8")
        self.assertIn("MO2 mod folder", ui.mod_folder_reason(mod / "project"))
        (mod / "Some NPC.esp").write_bytes(b"")
        self.assertIn("plugin", ui.mod_folder_reason(mod))
        self.assertEqual(ui.mod_folder_reason(self.root / "VoiceProjects" / "NPC"), "")
        status, out = self.call("POST", "/api/open", {"path": str(mod / "p.json"), "create": True})
        self.assertEqual(status, 400)
        self.assertTrue(out["error"].startswith("MOD_FOLDER"))
        self.assertFalse((mod / "p.json").exists())

    def test_wav_seconds_reads_the_header(self):
        self.assertAlmostEqual(ui.wav_seconds(_wav(self.root / "len.wav", 1.25)), 1.25, places=3)
        self.assertIsNone(ui.wav_seconds(self.root / "voice-plan.json"))

    def test_npcs_lists_the_plugins_npcs(self):
        from test_npc_voice import _two_npc_plugin
        (self.root / "My Npc.esp").write_bytes(_two_npc_plugin())
        status, out = self.call("GET", "/api/npcs?plugin=My%20Npc.esp")  # relative to the project
        self.assertEqual(status, 200, out)
        self.assertEqual([n["editor_id"] for n in out["npcs"]], ["MyNpc", "StockGuard"])
        self.assertEqual(self.call("GET", "/api/npcs?plugin=none.esp")[0], 400)

    def test_save_sets_fixed_values(self):
        before = self.project.read_text(encoding="utf-8")
        try:
            status, out = self.call("POST", "/api/project", {"settings": {"npc_plugin": "Oblivion.esm",
                                                                          "copies_plugin": "npc"}})
            self.assertEqual(status, 200, out)
            self.assertEqual(out["settings"]["copies_plugin"], "new")
        finally:
            self.project.write_text(before, encoding="utf-8")

    def test_auditions_are_listed_and_served_by_voice_name_only(self):
        folder = self.root / "work" / "audition" / "ex04_default_long"
        folder.mkdir(parents=True, exist_ok=True)
        _wav(folder / "000801_1.wav", 0.3)
        rows = {r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}
        self.assertEqual(rows["000801_1"]["auditions"], ["ex04_default_long"])
        self.assertEqual(rows["000802_1"]["auditions"], [])
        status, body = self.call("GET", "/api/audio?which=audition&key=000801_1&voice=ex04_default_long")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"RIFF"))
        self.assertEqual(self.call("GET", "/api/audio?which=audition&key=000801_1&voice=..%5C..%5Cvoice-plan")[0], 404)

    def test_an_audition_run_is_generate_audition_for_given_lines(self):
        cmd = ui.tool_command("audition", self.project, ["--keys", "000801_1"])
        self.assertEqual(cmd[-6:], ["generate", "--audition", "--project", str(self.project), "--keys", "000801_1"])
        self.assertEqual(self.call("POST", "/api/run", {"commands": ["audition"]})[0], 400)
        self.assertEqual(self.call("POST", "/api/run", {"commands": ["audition"], "keys": ["000801_1"],
                                                        "convert_to": "nothing-here.wav"})[0], 400)

    def test_a_lines_words_are_edited_reset_and_shown(self):
        status, body = self.call("POST", "/api/spoken", {"key": "000802_1", "spoken": "Fare thee well."})
        self.assertEqual(status, 200)
        self.assertEqual(body["entry"]["spoken"], "Fare thee well.")
        rows = {r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}
        self.assertEqual((rows["000802_1"]["spoken"], rows["000802_1"]["spoken_edited"]), ("Fare thee well.", True))
        self.assertIsNone(rows["000801_1"]["spoken"])  # no directions, no edit: the words are the text
        self.assertEqual(self.call("POST", "/api/spoken", {"key": "000802_1", "spoken": None})[1], {"entry": None})
        self.assertEqual(self.call("POST", "/api/spoken", {"key": "000802_1", "spoken": 5})[0], 400)
        self.assertEqual(ui.tool_command("spoken", self.project, [])[-3:], ["spoken", "--project", str(self.project)])

    def test_the_plan_review_lists_every_line_by_topic(self):
        status, body = self.call("GET", "/api/review")
        self.assertEqual(status, 200)
        self.assertEqual([(r["key"], r["kind"], r["topic"]) for r in body["rows"]],
                         [("000801_1", "copy", "HELLO"), ("000802_1", "copy", "GOODBYE"),
                          ("OWN_03B673_1", "own", "GREETING")])
        self.assertEqual((body["rows"][0]["text"], body["rows"][0]["quest"]), ("Hi there", "Generic"))

    def test_lines_made_in_another_voice_are_marked_and_can_be_made_again(self):
        import shutil
        _wav(self.root / "voiceA.wav", 0.3)
        _wav(self.root / "voiceB.wav", 0.4)  # other content: another voice
        vc = self.root / "work" / "vc"
        vc.mkdir(parents=True, exist_ok=True)
        _wav(vc / "000802_1.wav", 0.5)  # made before voices were recorded per line
        _wav(vc / "000801_1.wav", 0.5)  # (its recording doesn't stop it being converted)
        saved = self.project.read_text(encoding="utf-8")
        try:
            settings = dict(json.loads(saved), copies_audio="convert", convert_to="voiceA.wav")
            self.assertEqual(self.call("POST", "/api/project", {"settings": settings})[0], 200)
            rows = {r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}
            self.assertFalse(rows["000802_1"]["other_voice"])  # unknown voice: not flagged
            out = io.StringIO()
            with contextlib.redirect_stdout(out):  # the Lines page's target voice: B
                self.call("POST", "/api/project", {"settings": dict(settings, convert_to="voiceB.wav")})
            self.assertIn("UI_VOICE_STAMPED lines=2 voice=voiceA", out.getvalue())
            body = self.call("GET", "/api/lines")[1]
            row = {r["key"]: r for r in body["rows"]}["000802_1"]
            self.assertEqual((row["made_in"], row["other_voice"], body["target_voice"]), ("voiceA", True, "voiceB"))
            generate = ui.step_states(self.project)["generate"]
            self.assertEqual((generate["state"], generate["other_voice"], generate["voice"]), ("stale", 2, "voiceB"))
            with mock.patch.object(ui, "start_job", return_value={"name": "generate"}) as start:
                status, _ = self.call("POST", "/api/run", {"commands": ["generate"], "remake_other_voice": True})
            self.assertEqual(status, 200)
            self.assertIn("--remake-other-voice", start.call_args[0][0][0])
            shutil.copy(self.root / "voiceA.wav", self.root / "voiceB.wav")  # the same clip again: the same voice
            self.assertFalse({r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}["000802_1"]["other_voice"])
        finally:
            self.project.write_text(saved, encoding="utf-8")
            shutil.rmtree(vc)
            (self.root / "work" / nvc.LINE_VOICES_FILE).unlink(missing_ok=True)

    def test_log_lines_survive_requests_running_at_once(self):
        """Overlapping stdout redirects in request threads once left the server logging into a dropped buffer."""
        real = sys.stdout
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            threads = [threading.Thread(target=ui.project_args, args=(self.project,)) for _ in range(12)]
            for t in threads:
                t.start()
            ui.log("UI_TEST during the requests")
            for t in threads:
                t.join()
            ui.log("UI_TEST after the requests")
            self.assertIs(sys.stdout, out)
        self.assertIs(sys.stdout, real)
        self.assertIn("UI_TEST during the requests", out.getvalue())
        self.assertIn("UI_TEST after the requests", out.getvalue())

    def test_x_deletes_a_lines_generated_audio_or_one_audition_never_a_recording(self):
        import shutil
        work = self.root / "work"
        tts = work / "tts"
        (tts / "styled").mkdir(parents=True, exist_ok=True)
        _wav(tts / "OWN_03B673_1.wav", 0.4)
        _wav(tts / "styled" / "OWN_03B673_1.wav", 0.5)  # speak's middle step: the stock voice
        _wav(tts / "styled" / "prompt_00015E0A_1.wav", 0.5)  # shared by lines: kept
        for voice in ("ex01", "ex02"):
            (work / "audition" / voice).mkdir(parents=True, exist_ok=True)
            _wav(work / "audition" / voice / "OWN_03B673_1.wav", 0.3)
        _wav(work / "audition" / "ex01" / "000802_1.part.wav", 0.3)  # being made: not an audition yet
        nvc.save_line_voices(work, {"OWN_03B673_1": {"voice": "a.wav", "sha1": "1"}})
        saved = self.project.read_text(encoding="utf-8")
        try:
            self.project.write_text(json.dumps(dict(json.loads(saved), own_audio="speak")), encoding="utf-8")
            rows = {r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}
            self.assertEqual((rows["OWN_03B673_1"]["source"], rows["OWN_03B673_1"]["styled"]), ("generated", True))
            self.assertEqual(rows["OWN_03B673_1"]["auditions"], ["ex01", "ex02"])
            self.assertEqual(rows["000802_1"]["auditions"], [])
            status, body = self.call("GET", "/api/audio?which=styled&key=OWN_03B673_1")
            self.assertEqual((status, len(body)), (200, (tts / "styled" / "OWN_03B673_1.wav").stat().st_size))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status, body = self.call("POST", "/api/clear", {"key": "own_03b673_1", "which": "audition", "voice": "ex01"})
                self.assertEqual((status, len(body["removed"])), (200, 1))
                self.assertEqual(self.call("POST", "/api/clear", {"key": "OWN_03B673_1", "which": "generated"})[0], 200)
            self.assertIn("UI_CLEARED key=OWN_03B673_1 which=audition voice=ex01 files=1", out.getvalue())
            self.assertIn("UI_CLEARED key=OWN_03B673_1 which=generated files=2", out.getvalue())
            self.assertFalse((tts / "OWN_03B673_1.wav").exists() or (tts / "styled" / "OWN_03B673_1.wav").exists())
            self.assertTrue((tts / "styled" / "prompt_00015E0A_1.wav").exists())
            self.assertTrue((work / "audition" / "ex02" / "OWN_03B673_1.wav").exists())  # the other audition stays
            self.assertNotIn("OWN_03B673_1", nvc.line_voices(work))
            self.assertTrue((self.root / "recordings" / "000801_1.wav").exists())
            # a recording can't be cleared; nor a line or voice the page didn't list
            self.assertEqual(self.call("POST", "/api/clear", {"key": "000801_1", "which": "recorded"})[0], 400)
            self.assertEqual(self.call("POST", "/api/clear", {"key": "..\\my-npc", "which": "generated"})[0], 400)
            bad = self.call("POST", "/api/clear", {"key": "OWN_03B673_1", "which": "audition", "voice": "..\\..\\recordings"})
            self.assertEqual(bad[0], 400)
            self.assertTrue((self.root / "recordings" / "000801_1.wav").exists())
        finally:
            self.project.write_text(saved, encoding="utf-8")
            shutil.rmtree(tts, ignore_errors=True)
            shutil.rmtree(work / "audition", ignore_errors=True)
            (work / nvc.LINE_VOICES_FILE).unlink(missing_ok=True)

    def test_a_lines_samples_are_recorded_chosen_played_made_and_deleted(self):
        import shutil
        work = self.root / "work"
        key = "OWN_03B673_1"
        choices = nvc.choices_path(self.root / "voice-plan.json")
        _wav(self.root / "voiceA.wav", 0.3)
        try:
            # recorded on the page: a sample of the line, chosen as it is (the own lines' way is record)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status, body = self.call("POST", f"/api/upload?key={key.lower()}&ext=wav&as=rec",
                                         _wav(self.root / "x.wav", 0.6).read_bytes(), raw=True)
            self.assertEqual(status, 200, body)
            saved = Path(body["file"])
            name = saved.stem
            self.assertEqual(saved.parent, work / "samples" / key)
            self.assertRegex(name, r"^rec-\d{8}-\d{6}$")
            self.assertIn(f"UI_SAMPLE_SAVED key={key} name={name}", out.getvalue())
            self.assertIn(f"UI_CHOICE key={key} sample={name} use=as_is", out.getvalue())
            row = {r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}[key]
            self.assertEqual([x["name"] for x in row["samples"]], [name])
            self.assertTrue(row["samples"][0]["deletable"])
            self.assertEqual((row["choice"]["sample"], row["choice"]["use"], row["choice"]["explicit"]),
                             (name, "as_is", True))
            self.assertEqual((row["source"], row["file"], row["needs_convert"]), ("recorded", saved.name, False))
            self.assertEqual(ui.step_states(self.project)["generate"]["state"], "skipped")  # nothing to convert
            # played by its name only
            status, audio = self.call("GET", f"/api/audio?which=sample&key={key}&voice={name}")
            self.assertEqual((status, audio[:4]), (200, b"RIFF"))
            self.assertEqual(self.call("GET", f"/api/audio?which=sample&key={key}&voice=..%5C..%5Cvoice-plan")[0], 404)
            # chosen to convert: not made yet, so it needs converting and generate has work
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status, body = self.call("POST", "/api/choice", {"key": key, "sample": name, "use": "convert"})
            self.assertEqual((status, body["choice"]), (200, {"sample": name, "use": "convert"}))
            self.assertIn(f"UI_CHOICE key={key} sample={name} use=convert", out.getvalue())
            row = {r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}[key]
            self.assertEqual((row["file"], row["needs_convert"]), ("", True))
            # what "use project default" would give it, beside the pick
            self.assertEqual((row["choice"]["explicit"], row["default"]["explicit"]), (True, False))
            self.assertNotEqual(row["default"].get("sample"), name)
            # ▶ line: the sample selected for use, as it is until it is converted (not the recordings folder's)
            self.assertEqual(row["play_line"], name)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status, audio = self.call("GET", f"/api/audio?which=yours&key={key}")
            self.assertEqual((status, audio), (200, saved.read_bytes()))
            self.assertIn(f"UI_PLAY_LINE key={key} file={saved.name} sample={name}", out.getvalue())
            generate = ui.step_states(self.project)["generate"]
            self.assertEqual((generate["state"], generate["total"]), ("not_run", 1))
            self.assertEqual(self.call("POST", "/api/choice", {"key": key, "sample": "voice-nope"})[0], 400)
            self.assertEqual(self.call("POST", "/api/choice", {"key": key, "sample": name, "use": "sing"})[0], 400)
            # made: in the stock voice, or a clip's voice (the audition voice); alone, for given lines
            with mock.patch.object(ui, "start_job", return_value={"name": "sample"}) as start:
                self.assertEqual(self.call("POST", "/api/run", {"commands": ["sample"], "keys": [key],
                                                                "source": "voice", "voice_clip": "voiceA.wav"})[0], 200)
                cmd = start.call_args[0][0][0]
                self.assertEqual(cmd[cmd.index("sample"):], ["sample", "--project", str(self.project), "--keys", key,
                                                             "--source", "voice", "--voice-clip",
                                                             str(self.root / "voiceA.wav")])
                self.assertEqual(self.call("POST", "/api/run", {"commands": ["sample"], "keys": [key]})[0], 200)
                self.assertEqual(start.call_args[0][0][0][-2:], ["--source", "stockvoice"])
            self.assertEqual(self.call("POST", "/api/run", {"commands": ["sample"]})[0], 400)
            self.assertEqual(self.call("POST", "/api/run", {"commands": ["sample", "check"], "keys": [key]})[0], 400)
            self.assertEqual(self.call("POST", "/api/run", {"commands": ["sample"], "keys": [key], "source": "voice",
                                                            "voice_clip": "nothing-here.wav"})[0], 400)
            # deleted: the choice goes back to the project's way; a recording of yours is never deleted here
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status, body = self.call("POST", "/api/clear", {"key": key, "which": "sample", "voice": name})
            self.assertEqual((status, len(body["removed"])), (200, 1))
            self.assertIn(f"UI_CHOICE key={key} reset", out.getvalue())
            self.assertFalse(saved.exists())
            self.assertNotIn(key, nvc.load_choices(self.root / "voice-plan.json"))
            # a recording in your recordings folder: x moves it aside, into _replaced beside it
            recording = self.root / "recordings" / "000801_1.wav"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status, body = self.call("POST", "/api/clear", {"key": "000801_1", "which": "sample",
                                                                "voice": "recording"})
            self.assertEqual(status, 200, body)
            moved = Path(body["removed"][0])
            self.assertEqual((moved.parent.parent, moved.name), (recording.parent / "_replaced", recording.name))
            self.assertIn("UI_REPLACED key=000801_1", out.getvalue())
            self.assertFalse(recording.exists())
            moved.replace(recording)
            self.assertEqual(self.call("POST", "/api/clear", {"key": "000801_1", "which": "sample",
                                                              "voice": "stock"})[0], 400)  # the game's
        finally:
            shutil.rmtree(work / "samples", ignore_errors=True)
            choices.unlink(missing_ok=True)

    def test_each_conversion_is_an_entry_and_the_radio_picks_the_one_used(self):
        import shutil
        work = self.root / "work"
        key = "OWN_03B673_1"
        _wav(self.root / "voiceA.wav", 0.3)
        _wav(self.root / "voiceB.wav", 0.4)
        try:
            status, body = self.call("POST", f"/api/upload?key={key}&ext=wav&as=upload",
                                     _wav(self.root / "x.wav", 0.6).read_bytes(), raw=True)
            name = Path(body["file"]).stem
            self.assertEqual(self.call("POST", "/api/choice", {"key": key, "sample": name, "use": "convert"})[0], 200)
            vc = work / "vc"
            vc.mkdir(parents=True, exist_ok=True)

            def converted_into(voice, seconds):  # what generate does: the line's audio, kept as a sample
                part = vc / f"{key}.part.wav"
                _wav(part, seconds)
                os.replace(part, vc / f"{key}.wav")
                nvc.save_line_voices(work, {key: dict(nvc.voice_record(self.root / f"{voice}.wav"), sample=name,
                                                      sample_stamp=nvc.sample_stamp(name, Path(body["file"])))})
                return nvc.keep_conversion(work, key, name, self.root / f"{voice}.wav", vc / f"{key}.wav")

            into_a = converted_into("voiceA", 0.7)
            into_b = converted_into("voiceB", 0.8)  # converted again: the voiceA one stays to choose
            row = {r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}[key]
            entries = {s["name"]: s for s in row["samples"]}
            self.assertEqual(sorted(entries), sorted([name, into_a, into_b]))  # no "converted": each one is kept
            self.assertEqual((entries[into_a]["from"], entries[into_a]["into"]), (name, "voiceA"))
            self.assertEqual([n for n, s in entries.items() if s["in_use"]], [into_b])
            self.assertAlmostEqual(entries[into_a]["seconds"], 0.7, places=2)
            self.assertEqual(entries[into_a]["select"], {"sample": into_a, "use": "as_is"})
            # picked with its radio button: the line uses that conversion as it is
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(self.call("POST", "/api/choice", entries[into_a]["select"] | {"key": key})[0], 200)
            self.assertIn(f"UI_CHOICE key={key} sample={into_a} use=as_is", out.getvalue())
            row = {r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}[key]
            self.assertEqual((row["file"], row["needs_convert"]), (f"{into_a}.wav", False))
            self.assertEqual([s["name"] for s in row["samples"] if s["in_use"]], [into_a])
            # deleting the conversion that is the line's converted audio deletes that too
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status, cleared = self.call("POST", "/api/clear", {"key": key, "which": "sample", "voice": into_b})
            self.assertEqual((status, len(cleared["removed"])), (200, 2))
            self.assertFalse((vc / f"{key}.wav").exists())
            self.assertNotIn(key, nvc.line_voices(work))
            # a line converted before conversions were kept: one "converted" entry, picked by its sample
            _wav(vc / f"{key}.wav", 0.5)
            nvc.save_line_voices(work, {key: dict(nvc.voice_record(self.root / "voiceA.wav"), sample=name)})
            row = {r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}[key]
            old = {s["name"]: s for s in row["samples"]}["converted"]
            self.assertEqual((old["from"], old["into"], old["select"]), (name, "voiceA", {"sample": name, "use": "convert"}))
            status, audio = self.call("GET", f"/api/audio?which=sample&key={key}&voice=converted")
            self.assertEqual((status, audio[:4]), (200, b"RIFF"))
            # the audition voice plays like the target voice: an audio file only, relative to the project
            status, audio = self.call("GET", "/api/audio?which=clip&key=-&voice=voiceB.wav")
            self.assertEqual((status, audio[:4]), (200, b"RIFF"))
            self.assertEqual(self.call("GET", "/api/audio?which=clip&key=-&voice=my-npc.json")[0], 404)
            self.assertEqual(self.call("GET", "/api/audio?which=clip&key=-&voice=nothing.wav")[0], 404)
        finally:
            shutil.rmtree(work / "samples", ignore_errors=True)
            shutil.rmtree(work / "vc", ignore_errors=True)
            (work / nvc.LINE_VOICES_FILE).unlink(missing_ok=True)
            nvc.choices_path(self.root / "voice-plan.json").unlink(missing_ok=True)

    def test_a_sample_is_cleaned_up_and_plays_at_the_builds_loudness(self):
        import shutil
        work = self.root / "work"
        refs = work / "refs.json"
        key = "000801_1"
        try:
            import math
            import wave
            tone = self.root / "tone.wav"
            with wave.open(str(tone), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(i / 7)) if 8000 <= i < 16000 else 0)
                                       for i in range(40000)))
            status, saved = self.call("POST", f"/api/upload?key={key}&ext=wav&as=upload", tone.read_bytes(), raw=True)
            name = Path(saved["file"]).stem
            # cleaned up: a new sample under the upload, its edges cut to the stock lengths
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status, body = self.call("POST", "/api/clean", {"key": key, "sample": name})
            self.assertEqual(status, 200, body)
            self.assertEqual(body["name"], f"clean-{name}")
            self.assertIn(f"UI_CLEAN_OK key={key} sample={name} name=clean-{name} lead_s=0.5", out.getvalue())
            row = {r["key"]: r for r in self.call("GET", "/api/lines")[1]["rows"]}[key]
            clean = {s["name"]: s for s in row["samples"]}[f"clean-{name}"]
            self.assertEqual((clean["from"], clean["deletable"]), (name, True))
            self.assertEqual(self.call("POST", "/api/clean", {"key": key, "sample": "recording"})[0], 400)  # silent
            self.assertEqual(self.call("POST", "/api/clean", {"key": key, "sample": "nope"})[0], 400)
            # normalised: no stock loudness known yet, so played as it is
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status, audio = self.call("GET", f"/api/audio?which=sample&key={key}&voice=clean-{name}&norm=1")
            self.assertEqual((status, audio[:4]), (200, b"RIFF"))
            self.assertIn("skipped=no_target", out.getvalue())
            work.mkdir(parents=True, exist_ok=True)
            refs.write_text(json.dumps({"references": {"R": {"wav": "none.wav", "lufs": -18.0, "seconds": 1.0}},
                                        "assignments": {key: {"reference": "R"}}}), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status, audio = self.call("GET", f"/api/audio?which=yours&key={key}&norm=1")
                again = self.call("GET", f"/api/audio?which=yours&key={key}&norm=1")
            self.assertEqual((status, audio[:4], again[0]), (200, b"RIFF", 200))
            self.assertIn(f"UI_NORMALISED key={key} sample=line target_lufs=-18.0", out.getvalue())
            self.assertEqual(out.getvalue().count("UI_NORMALISED"), 1)  # the second play: kept
            self.assertTrue((work / "preview" / key / "line.wav").is_file())
        finally:
            shutil.rmtree(work / "samples", ignore_errors=True)
            shutil.rmtree(work / "preview", ignore_errors=True)
            refs.unlink(missing_ok=True)
            nvc.choices_path(self.root / "voice-plan.json").unlink(missing_ok=True)

    def test_step_states_come_from_the_files_left(self):
        states = ui.step_states(self.project)
        self.assertEqual((states["plan"]["state"], states["plan"]["total"]), ("done", 3))
        self.assertEqual(states["audio"]["state"], "not_run")
        stock = self.root / "work" / "stock"
        stock.mkdir(parents=True, exist_ok=True)
        _wav(stock / "00012345_1.wav", 0.2)  # one of the three stock recordings, as a stopped audio run leaves
        try:
            audio = ui.step_states(self.project)["audio"]
            self.assertEqual((audio["state"], audio["done"], audio["total"]), ("incomplete", 1, 3))
            self.assertEqual(audio["note"], "1 of 3 stock recordings fetched")
            self.assertIn("states", self.call("GET", "/api/status")[1])
        finally:
            (stock / "00012345_1.wav").unlink()

    def test_topics_check_and_type_help_reach_the_page(self):
        status, body = self.call("GET", "/api/topics")
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {"types", "problem"})
        schema = self.call("GET", "/api/schema")[1]
        self.assertEqual(set(schema["dial_type_help"]), set(schema["dial_types"]))

    def test_project_comes_with_where_things_go(self):
        status, out = self.call("GET", "/api/project")
        self.assertEqual(status, 200, out)
        rows = {r["name"]: r for r in out["where"]}
        self.assertTrue(rows["plan"]["set"])  # this project names its plan
        self.assertEqual(rows["takes_dir"]["values"], [str((self.root / "takes").resolve())])
        self.assertFalse(rows["takes_dir"]["set"])
        self.assertEqual(rows["masters"]["values"], [])


class StarterProjectTests(unittest.TestCase):
    def test_a_new_project_names_no_folders_and_its_where_list_fills_in(self):
        from test_npc_voice import _two_npc_plugin
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            settings = ui.starter_project(root, "Stella Castenier")
            for name in ("plan", "work_dir", "audio_dir", "mod_dir", "masters"):
                self.assertNotIn(name, settings)
            self.assertEqual(settings["output_plugin"], "Stella Castenier Voice.esp")
            self.assertTrue((root / "recordings").is_dir())
            (root / "My Npc.esp").write_bytes(_two_npc_plugin())
            settings.update(npc_plugin="My Npc.esp", npc="MyNpc")
            project = root / "stella.json"
            project.write_text(json.dumps(settings), encoding="utf-8")
            rows = {r["name"]: r for r in ui.where(project)}
            self.assertEqual(rows["plan"]["values"], [str(root / "voice-plan.json")])
            self.assertEqual(rows["mod_dir"]["values"], [str(root / "output")])
            self.assertEqual(rows["release"]["values"], [str(root / "release")])
            self.assertEqual(rows["masters"]["values"], ["Oblivion.esm", "My Npc.esp"])
            self.assertFalse(any(r["set"] for r in rows.values()))
            names = {f[0] for _, fields in ui.FIELDS for f in fields}
            self.assertFalse(names & {"plan", "work_dir", "audio_dir", "takes_dir", "masters", "voice",
                                      "voice_folder", "event_folder"})

    def test_a_project_naming_mod_dir_shows_build_to_folder(self):
        self.assertEqual(ui.page_settings({"mod_dir": "x"})["build_to"], "folder")
        self.assertEqual(ui.page_settings({"mod_dir": "x", "build_to": "project"})["build_to"], "project")
        self.assertNotIn("build_to", ui.page_settings({}))
        d = ui.setting_defaults()
        self.assertIn("build_to is project", ui.unused_reason("mod_dir", {}, d))
        self.assertEqual(ui.unused_reason("mod_dir", {"build_to": "folder"}, d), "")


class UnusedSettingsTests(unittest.TestCase):
    def test_rules_name_real_settings_and_values(self):
        schema = ui.schema()
        fields = {f["name"]: f for g in schema["groups"] for f in g["fields"]}
        for name, rules in ui.UNUSED.items():
            self.assertTrue(name in fields or name.startswith("where:"), name)
            for conditions, reason in rules:
                self.assertTrue(reason)
                for key, allowed in conditions.items():
                    f = fields[key]
                    for value in allowed:
                        self.assertTrue(value in f["choices"] if f["choices"] else isinstance(value, bool), (key, value))
        self.assertEqual(json.loads(json.dumps(schema["unused"]))["output_plugin"][0][0], {"copies_plugin": ["npc"]})

    def test_reasons_follow_the_settings(self):
        d = ui.setting_defaults()
        why = lambda name, **s: ui.unused_reason(name, s, d)  # noqa: E731
        self.assertEqual(why("output_plugin"), "")
        self.assertIn("copies_plugin is npc", why("output_plugin", copies_plugin="npc"))
        self.assertIn("no_copies", why("output_plugin", no_copies=True))
        self.assertIn("own_lines is off", why("own_audio"))  # own_lines defaults to off
        self.assertEqual(why("own_audio", own_lines=True), "")
        self.assertIn("only used with own_lines", why("npc_syncmap"))
        self.assertEqual(why("npc_syncmap", copies_plugin="npc"), "")
        self.assertIn("recorded", why("convert_to", own_lines=True))
        self.assertEqual(why("convert_to", own_lines=True, own_audio="speak"), "")
        self.assertEqual(why("convert_to", own_lines=True, own_audio="speak", no_copies=True), "")
        self.assertIn("recorded", why("convert_to", copies_audio="convert", no_copies=True, own_lines=True))
        self.assertIn("convert", why("where:takes_dir", own_lines=True, own_audio="speak"))
        self.assertIn("yours", why("where:takes_dir", copies_audio="convert"))  # from the game's recording
        self.assertEqual(why("where:takes_dir", copies_audio="convert", copies_source="yours"), "")
        self.assertEqual(why("where:takes_dir", own_lines=True, own_audio="convert", own_source="yours"), "")
        self.assertIn("yours", why("where:takes_dir", own_lines=True, own_audio="convert", own_source="voice"))
        # a source is only asked of convert; the source voice only of own lines from a voice
        self.assertIn("isn't convert", why("copies_source", copies_audio="speak"))
        self.assertEqual(why("copies_source", copies_audio="convert"), "")
        self.assertIn("own_lines is off", why("own_source", own_audio="convert"))
        self.assertIn("isn't voice", why("source_voice", own_lines=True, own_audio="convert"))
        self.assertEqual(why("source_voice", own_lines=True, own_audio="convert", own_source="voice"), "")
        # the stock voice as target: no clip, no source, no takes
        stock = dict(own_lines=True, own_audio="convert", own_source="voice", target_voice="stock")
        for name in ("convert_to", "own_source", "source_voice"):
            self.assertIn("target_voice is stock", why(name, **stock))
        self.assertIn("target_voice is stock", why("where:takes_dir", **dict(stock, own_source="yours")))
        self.assertEqual(why("target_voice", **stock), "")
        self.assertEqual(why("where:mod_dir"), "")  # the field's rule is not the row's

    def test_a_stock_npc_fixes_copies_plugin_to_new(self):
        d = ui.setting_defaults()
        fixed = ui.fixed_value("copies_plugin", {"npc_plugin": "D:\\Game\\Data\\Oblivion.esm", "copies_plugin": "npc"}, d)
        self.assertEqual(fixed[0], "new")
        self.assertIn("stock NPC", fixed[1])
        self.assertIsNone(ui.fixed_value("copies_plugin", {"npc_plugin": "E:/mods/My Npc.esp"}, d))
        self.assertIsNone(ui.fixed_value("copies_plugin", {}, d))

    def test_audio_groups_share_one_box(self):
        parts = [(g["box"], g["part"]) for g in ui.schema()["groups"] if g["box"]]
        self.assertEqual(parts, [("Audio", "Target voice (used by both)"), ("Audio", "Game Dialogue (copies of stock lines)"),
                                 ("Audio", "Modded Dialogue (the NPC's own lines)"), ("Audio", "Recordings")])


if __name__ == "__main__":
    unittest.main()
