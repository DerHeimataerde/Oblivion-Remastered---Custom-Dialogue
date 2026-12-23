import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cosyvoice_batch


class CosyVoiceBatchTests(unittest.TestCase):
    def test_load_voice_entries_validates_script_and_metadata(self):
        voice_script = {
            "format": "custom-dialogue-voice-script",
            "version": 1,
            "entries": [
                {
                    "voice_key": "00db98",
                    "text": "We will hunt them down!",
                    "delivery": "Angry and determined.",
                }
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "voice-script.json"
            path.write_text(json.dumps(voice_script), encoding="utf-8")
            entries = cosyvoice_batch.load_voice_entries(path)
        self.assertEqual(entries[0]["voice_key"], "00db98")
        self.assertEqual(entries[0]["delivery"], "Angry and determined.")
        self.assertEqual(
            cosyvoice_batch.resolve_delivery(entries[0]["delivery"]), "angry"
        )

    def test_load_voice_entries_rejects_duplicate_voice_keys(self):
        voice_script = {
            "format": "custom-dialogue-voice-script",
            "version": 1,
            "entries": [
                {"voice_key": "00db98", "text": "First."},
                {"voice_key": "00DB98", "text": "Second."},
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "voice-script.json"
            path.write_text(json.dumps(voice_script), encoding="utf-8")
            with self.assertRaisesRegex(cosyvoice_batch.VoiceGenerationError, "duplicate"):
                cosyvoice_batch.load_voice_entries(path)

    def test_instruction_uses_only_model_supported_templates(self):
        self.assertEqual(
            cosyvoice_batch.make_instruction("neutral"),
            "You are a helpful assistant.<|endofprompt|>",
        )
        self.assertEqual(
            cosyvoice_batch.make_instruction("soft"),
            "You are a helpful assistant. Please say a sentence in a very soft voice."
            "<|endofprompt|>",
        )
        self.assertEqual(
            cosyvoice_batch.make_instruction("angry"),
            "You are a helpful assistant. 请非常生气地说一句话。<|endofprompt|>",
        )
        self.assertNotIn("Voice actor", cosyvoice_batch.make_instruction("neutral"))
        with self.assertRaisesRegex(
            cosyvoice_batch.VoiceGenerationError, "unsupported delivery"
        ):
            cosyvoice_batch.make_instruction("Speak as an in-character voice actor.")

    def test_laugh_cue_becomes_supported_nonverbal_token(self):
        spoken_text, delivery = cosyvoice_batch.prepare_line(
            "*LAUGH* You are so funny my dear!", "020EF9", "neutral"
        )
        self.assertEqual(spoken_text, "[laughter] You are so funny my dear!")
        self.assertEqual(delivery, "neutral")

    def test_leading_cue_cleanup_capitalizes_lowercase_spoken_text(self):
        spoken_text, delivery = cosyvoice_batch.prepare_line(
            "*BLUSH* oh, thank you!", "020EF5", "neutral"
        )
        self.assertEqual(spoken_text, "Oh, thank you!")
        self.assertEqual(delivery, "soft")

    def test_unknown_stage_cue_is_rejected(self):
        with self.assertRaisesRegex(
            cosyvoice_batch.VoiceGenerationError, "unsupported stage direction"
        ):
            cosyvoice_batch.prepare_line("*SIGH* I suppose so.", "000001", "neutral")

    def test_write_line_passes_only_speech_and_supported_instruction(self):
        waveform = Mock()
        waveform.ndim = 2
        waveform.shape = (1, 4)
        waveform.detach.return_value = waveform
        waveform.cpu.return_value = waveform
        model = Mock()
        model.sample_rate = 24000
        model.inference_instruct2.return_value = [{"tts_speech": waveform}]
        torch = Mock()
        torch.cat.return_value = waveform
        torchaudio = Mock()

        with tempfile.TemporaryDirectory() as temp_dir:
            reference = Path(temp_dir) / "reference.wav"
            reference.write_bytes(b"reference")
            output = Path(temp_dir) / "00DB98.wav"
            torchaudio.save.side_effect = lambda *args: Path(args[0]).write_bytes(b"wave")
            cosyvoice_batch._write_line(
                {
                    "voice_key": "020EF5",
                    "text": "*BLUSH* oh, thank you my dear!",
                },
                model,
                torch,
                torchaudio,
                reference,
                output,
                "neutral",
            )
            model.inference_instruct2.assert_called_once_with(
                "Oh, thank you my dear!",
                "You are a helpful assistant. Please say a sentence in a very soft voice."
                "<|endofprompt|>",
                str(reference),
                stream=False,
            )
            self.assertEqual(output.read_bytes(), b"wave")

    def test_stage_cues_without_speech_are_rejected(self):
        with self.assertRaisesRegex(
            cosyvoice_batch.VoiceGenerationError, "no spoken dialogue after stage directions"
        ):
            cosyvoice_batch.prepare_line("*LAUGH*", "020EF9", "neutral")

    def test_dry_run_selects_multiple_lines_without_loading_model(self):
        voice_script = {
            "format": "custom-dialogue-voice-script",
            "version": 1,
            "entries": [
                {
                    "voice_key": "00DB98",
                    "text": "We will hunt them down!",
                    "delivery": "angry",
                },
                {"voice_key": "00DB9A", "text": "Another line."},
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "voice-script.json"
            path.write_text(json.dumps(voice_script), encoding="utf-8")
            output = io.StringIO()
            with redirect_stdout(output):
                result = cosyvoice_batch.main(
                    [
                        str(path),
                        "--output-dir",
                        str(Path(temp_dir) / "audio"),
                        "--voice-key",
                        "00db98",
                        "--voice-key",
                        "00db9a",
                        "--dry-run",
                    ]
                )
        self.assertEqual(result, 0)
        self.assertIn("00DB98:", output.getvalue())
        self.assertIn("00DB9A:", output.getvalue())
        self.assertIn(r"\u8bf7", output.getvalue())


if __name__ == "__main__":
    unittest.main()
