import io
from contextlib import redirect_stdout
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cosyvoice_batch
import stock_voice_refs as svr


def _chunk(tag: bytes, payload: bytes) -> bytes:
    return tag + struct.pack("<I", len(payload)) + payload


def _sound(source_id: int) -> bytes:
    body = struct.pack("<IIBII", 77, 0x00140001, 2, source_id, 0)
    return struct.pack("<BI", 2, len(body)) + body


class StockVoiceRefsTests(unittest.TestCase):
    def test_bank_media_reads_external_source_id(self):
        bank = _chunk(b"BKHD", b"\0" * 40) + _chunk(b"HIRC", struct.pack("<I", 1) + _sound(123456))
        self.assertEqual(svr.bank_media(bank), (123456, None))

    def test_bank_media_returns_embedded_wem(self):
        wem = b"RIFF" + b"x" * 12
        bank = (
            _chunk(b"BKHD", b"\0" * 40)
            + _chunk(b"DIDX", struct.pack("<III", 99, 0, len(wem)))
            + _chunk(b"DATA", wem)
            + _chunk(b"HIRC", struct.pack("<I", 1) + _sound(99))
        )
        self.assertEqual(svr.bank_media(bank), (99, wem))

    def test_pak_banks_skips_altvoice_and_other_voices(self):
        prefix = "OblivionRemastered/Content/WwiseAudio/Event/English(US)/"
        lines = [
            prefix + "Play_breton_f_generic_persuasionenter_0018b2e5_1.bnk",
            prefix + "Play_breton_f_altvoice_generic_persuasionenter_0018b2e5_1.bnk",
            prefix + "Play_breton_m_generic_persuasionenter_0018b2e5_1.bnk",
            prefix + "Play_breton_f_mq00_greeting_00012345_2.bnk",
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            listing = Path(temp_dir) / "list.txt"
            listing.write_text("\n".join(lines), encoding="utf-8")
            banks = svr.pak_banks(listing, "breton_f")
        self.assertEqual(set(banks), {(0x0018B2E5, 1), (0x00012345, 2)})
        self.assertNotIn("altvoice", banks[(0x0018B2E5, 1)])

    def test_usable_text_rejects_cues_and_extremes(self):
        self.assertTrue(svr.usable_text("Hrota Cave? I believe it's a bit north of here."))
        self.assertFalse(svr.usable_text("Too short."))
        self.assertFalse(svr.usable_text("*LAUGH* That is a very funny thing you said there."))
        self.assertFalse(svr.usable_text("x" * 161))


class StyledGenerationTests(unittest.TestCase):
    def test_styled_line_prompts_with_reference_then_converts(self):
        refs = {
            "assignments": {"00DB98": {"reference": "00003430_1", "emotion": "Neutral", "value": 50}},
            "references": {"00003430_1": {"wav": "ref.wav", "text": "Hrota Cave? North of here."}},
        }
        model = Mock(sample_rate=24000)
        model.inference_zero_shot.return_value = [{"tts_speech": "a"}]
        model.inference_vc.return_value = [{"tts_speech": "b"}]
        saved = []
        spans = iter([0.05, 0.9, 0.95])  # first styled take implausibly short -> retried
        originals = (cosyvoice_batch._save, cosyvoice_batch.trim_file)
        cosyvoice_batch._save = lambda torch, ta, chunks, rate, path, key: saved.append(path)
        cosyvoice_batch.trim_file = lambda path, ta: next(spans)
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                out = Path(temp_dir) / "00DB98.wav"
                (out.parent / "styled").mkdir()
                (out.parent / "styled" / "prompt_00003430_1.wav").write_bytes(b"")
                with redirect_stdout(io.StringIO()) as log:
                    message = cosyvoice_batch._write_styled_line(
                        {"voice_key": "00db98", "text": "*LAUGH* So funny!"},
                        model, None, None, refs, Path("ex02.wav"), out,
                    )
        finally:
            cosyvoice_batch._save, cosyvoice_batch.trim_file = originals
        args = model.inference_zero_shot.call_args[0]
        self.assertEqual(args[0], "[laughter] So funny!")
        self.assertEqual(args[1], cosyvoice_batch.ZERO_SHOT_PREFIX + "Hrota Cave? North of here.")
        self.assertEqual(Path(args[2]).name, "prompt_00003430_1.wav")
        self.assertEqual(model.inference_zero_shot.call_count, 2)
        self.assertIn("STYLED_RETRY line=00DB98 attempt=1", log.getvalue())
        self.assertEqual(model.inference_vc.call_args[0][1], "ex02.wav")
        self.assertEqual([p.name for p in saved], ["00DB98.wav"] * 3)
        self.assertIn("STYLED line=00DB98 ref=00003430_1", message)
        self.assertIn("attempts=2", message)

    def test_plausible_span_bounds(self):
        self.assertFalse(cosyvoice_batch.plausible_span("Yes.", 0.16))
        self.assertTrue(cosyvoice_batch.plausible_span("Yes.", 0.4))
        self.assertFalse(cosyvoice_batch.plausible_span("Thanks!", 3.0))
        self.assertTrue(cosyvoice_batch.plausible_span("[laughter] So funny!", 1.0))

    def test_speech_bounds_trims_edge_silence(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("needs numpy (run with CosyVoice's Python)")
        rate = 1000
        samples = np.concatenate([np.zeros(500), np.ones(300) * 0.5, np.zeros(400)])
        start, end = cosyvoice_batch.speech_bounds(samples, rate)
        self.assertEqual((start, end), (500 - 60, 800 + 60))


if __name__ == "__main__":
    unittest.main()
