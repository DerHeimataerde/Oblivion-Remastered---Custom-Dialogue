#!/usr/bin/env python3
"""Generate keyed WAV dialogue with the local CosyVoice 3 model."""

from __future__ import annotations

import argparse
import importlib
import json
import re
import sys
from pathlib import Path
from typing import Any


STAGE_CUE_PATTERN = re.compile(r"\*([^*]+)\*")
STAGE_CUE_EFFECTS = {
    "BLUSH": ("", "soft"),
    "LAUGH": ("[laughter]", None),
}
DELIVERY_INSTRUCTIONS = {
    "neutral": "You are a helpful assistant.<|endofprompt|>",
    "soft": (
        "You are a helpful assistant. Please say a sentence in a very soft voice."
        "<|endofprompt|>"
    ),
    "angry": (
        "You are a helpful assistant. 请非常生气地说一句话。<|endofprompt|>"
    ),
}


class VoiceGenerationError(Exception):
    """An invalid voice script or unavailable generation runtime."""


def resolve_delivery(delivery: str) -> str:
    normalized = re.sub(r"\s+", " ", delivery.strip().casefold()).rstrip(".,!")
    if normalized in DELIVERY_INSTRUCTIONS:
        return normalized
    if normalized.startswith("angry "):
        return "angry"
    raise VoiceGenerationError(
        f"unsupported delivery {delivery!r}; use neutral, soft, or angry"
    )


def load_voice_entries(path: Path) -> list[dict[str, Any]]:
    try:
        voice_script = json.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise VoiceGenerationError(f"voice script is not valid UTF-8: {path}") from exc
    except json.JSONDecodeError as exc:
        raise VoiceGenerationError(f"invalid JSON in {path}: {exc}") from exc

    if not isinstance(voice_script, dict):
        raise VoiceGenerationError("voice script root must be a JSON object")
    version = voice_script.get("version")
    if (
        voice_script.get("format") != "custom-dialogue-voice-script"
        or not isinstance(version, int)
        or isinstance(version, bool)
        or version != 1
    ):
        raise VoiceGenerationError("unsupported voice script format or version")
    entries = voice_script.get("entries")
    if not isinstance(entries, list) or not entries:
        raise VoiceGenerationError("voice script entries must be a non-empty list")

    seen_keys: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise VoiceGenerationError("voice script entries must be objects")
        voice_key = entry.get("voice_key")
        if not isinstance(voice_key, str) or not re.fullmatch(r"[0-9A-Fa-f]{6}", voice_key):
            raise VoiceGenerationError(f"invalid voice_key: {voice_key!r}")
        normalized_key = voice_key.upper()
        if normalized_key in seen_keys:
            raise VoiceGenerationError(f"duplicate voice_key: {normalized_key}")
        seen_keys.add(normalized_key)
        text = entry.get("text")
        if not isinstance(text, str) or not text.strip():
            raise VoiceGenerationError(f"voice {normalized_key} has no text")
        delivery = entry.get("delivery")
        if delivery is not None and (not isinstance(delivery, str) or not delivery.strip()):
            raise VoiceGenerationError(
                f"voice {normalized_key} delivery must be a non-empty string"
            )
        if delivery is not None:
            resolve_delivery(delivery)
    return entries


def make_instruction(delivery: str) -> str:
    return DELIVERY_INSTRUCTIONS[resolve_delivery(delivery)]


def prepare_line(text: str, voice_key: str, delivery: str) -> tuple[str, str]:
    delivery_mode = resolve_delivery(delivery)
    spoken_prefixes: list[str] = []
    stage_delivery_modes: list[str] = []
    starts_with_stage_cue = text.lstrip().startswith("*")

    def remove_stage_cue(match: re.Match[str]) -> str:
        cue = re.sub(r"\s+", " ", match.group(1).strip())
        effect = STAGE_CUE_EFFECTS.get(cue.upper())
        if effect is None:
            raise VoiceGenerationError(
                f"voice {voice_key.upper()} has unsupported stage direction {cue!r}"
            )
        spoken_prefix, stage_delivery = effect
        if spoken_prefix:
            spoken_prefixes.append(spoken_prefix)
        if stage_delivery:
            stage_delivery_modes.append(stage_delivery)
        return ""

    spoken_text = STAGE_CUE_PATTERN.sub(remove_stage_cue, text)
    spoken_text = re.sub(r"\s+", " ", spoken_text).strip()
    if not spoken_text:
        raise VoiceGenerationError(
            f"voice {voice_key.upper()} has no spoken dialogue after stage directions"
        )
    if stage_delivery_modes:
        if len(set(stage_delivery_modes)) != 1:
            raise VoiceGenerationError(
                f"voice {voice_key.upper()} has conflicting stage directions"
            )
        stage_delivery_mode = stage_delivery_modes[0]
        if delivery_mode not in ("neutral", stage_delivery_mode):
            raise VoiceGenerationError(
                f"voice {voice_key.upper()} has conflicting delivery and stage directions"
            )
        delivery_mode = stage_delivery_mode
    if starts_with_stage_cue and spoken_text[0].islower():
        spoken_text = spoken_text[0].upper() + spoken_text[1:]
    if spoken_prefixes:
        spoken_text = " ".join((*spoken_prefixes, spoken_text))
    return spoken_text, delivery_mode


def select_entries(
    entries: list[dict[str, Any]], voice_keys: list[str] | None
) -> list[dict[str, Any]]:
    if not voice_keys:
        return entries
    normalized_keys = {voice_key.upper() for voice_key in voice_keys}
    selected = [
        entry
        for entry in entries
        if entry["voice_key"].upper() in normalized_keys
    ]
    selected_keys = {entry["voice_key"].upper() for entry in selected}
    missing_keys = normalized_keys - selected_keys
    if missing_keys:
        raise VoiceGenerationError(
            f"voice_key(s) not in the voice script: {', '.join(sorted(missing_keys))}"
        )
    return selected


def load_runtime(cosyvoice_root: Path, model_dir: Path) -> tuple[Any, Any, Any]:
    if not cosyvoice_root.is_dir():
        raise VoiceGenerationError(f"CosyVoice source directory does not exist: {cosyvoice_root}")
    if not model_dir.is_dir():
        raise VoiceGenerationError(f"CosyVoice model directory does not exist: {model_dir}")

    sys.path.insert(0, str(cosyvoice_root.resolve()))
    matcha_root = cosyvoice_root / "third_party" / "Matcha-TTS"
    if matcha_root.is_dir():
        sys.path.insert(0, str(matcha_root.resolve()))

    try:
        torch = importlib.import_module("torch")
        torchaudio = importlib.import_module("torchaudio")
        cosyvoice = importlib.import_module("cosyvoice.cli.cosyvoice")
    except ImportError as exc:
        raise VoiceGenerationError(
            "CosyVoice dependencies are unavailable; run this script in the "
            "CosyVoice Python environment"
        ) from exc

    return torch, torchaudio, cosyvoice.AutoModel(model_dir=str(model_dir))


def _write_line(
    entry: dict[str, Any],
    model: Any,
    torch: Any,
    torchaudio: Any,
    reference_audio: Path,
    output_path: Path,
    default_delivery: str,
) -> None:
    delivery = entry.get("delivery", default_delivery)
    spoken_text, delivery_mode = prepare_line(
        entry["text"], entry["voice_key"], delivery
    )
    instruction = make_instruction(delivery_mode)
    chunks = model.inference_instruct2(
        spoken_text,
        instruction,
        str(reference_audio),
        stream=False,
    )
    waveforms = [chunk["tts_speech"] for chunk in chunks]
    if not waveforms:
        raise VoiceGenerationError(f"CosyVoice returned no audio for {entry['voice_key']}")

    waveform = torch.cat(waveforms, dim=-1).detach().cpu()
    if waveform.ndim == 1:
        waveform = waveform.unsqueeze(0)
    if waveform.ndim != 2:
        raise VoiceGenerationError(
            f"CosyVoice returned an invalid waveform shape for {entry['voice_key']}: "
            f"{tuple(waveform.shape)}"
        )

    temporary_path = output_path.with_name(output_path.stem + ".tmp.wav")
    try:
        torchaudio.save(str(temporary_path), waveform, model.sample_rate)
        temporary_path.replace(output_path)
    finally:
        temporary_path.unlink(missing_ok=True)


ZERO_SHOT_PREFIX = "You are a helpful assistant.<|endofprompt|>"


def load_references(path: Path) -> dict[str, Any]:
    try:
        refs = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VoiceGenerationError(f"invalid references file {path}: {exc}") from exc
    if refs.get("format") != "custom-dialogue-stock-references" or refs.get("version") != 1:
        raise VoiceGenerationError("unsupported references format or version")
    return refs


def _save(torch: Any, torchaudio: Any, chunks: Any, rate: int, output_path: Path, key: str) -> None:
    waveforms = [chunk["tts_speech"] for chunk in chunks]
    if not waveforms:
        raise VoiceGenerationError(f"CosyVoice returned no audio for {key}")
    waveform = torch.cat(waveforms, dim=-1).detach().cpu()
    if waveform.ndim == 1:
        waveform = waveform.unsqueeze(0)
    temporary_path = output_path.with_name(output_path.stem + ".tmp.wav")
    try:
        torchaudio.save(str(temporary_path), waveform, rate)
        temporary_path.replace(output_path)
    finally:
        temporary_path.unlink(missing_ok=True)


TRIM_FRAME_S = 0.02
TRIM_THRESHOLD = 0.03  # of the loudest frame's RMS
TRIM_PAD_S = 0.06
FADE_IN_S = 0.01
FADE_OUT_S = 0.04
# The silence trim_file leaves (or pads to) before and after speech; npc_voice sets them to what the
# voice's stock recordings usually have (stock_edges).
EDGE_LEAD_S = TRIM_PAD_S
EDGE_TAIL_S = TRIM_PAD_S
# A pop: a blip before the speech or after it, set apart from it, short, and mostly under 400 Hz (a
# breath thump on the microphone, or a plosive that voice conversion turned into a thump). It is
# silenced, and the edges are measured from the speech, not from it (the user, 2026-12-23). A real
# consonant at an edge (the t of "rot.") is mostly high frequencies, so it stays.
POP_FRAME_S = 0.01
POP_MAX_S = 0.05  # at most this long...
POP_GAP_S = 0.06  # ...with at least this much quiet between it and the speech...
POP_LOW_HZ = 400
POP_LOW_SHARE = 0.5  # ...and at least this share of its energy under POP_LOW_HZ


def edge_pops(rms: list[float], low_rms: list[float], threshold: float = TRIM_THRESHOLD) -> list[tuple[int, int]]:
    """Frame ranges [a, b) of the pops at the edges, from each POP_FRAME_S frame's RMS, all and under
    POP_LOW_HZ. Plain Python: npc_voice uses it too."""
    top = max(rms, default=0)
    if top <= 0:
        return []
    gap, longest = round(POP_GAP_S / POP_FRAME_S), round(POP_MAX_S / POP_FRAME_S)
    islands: list[list[int]] = []  # runs of loud frames, split by at least `gap` quiet ones
    for i, value in enumerate(rms):
        if value > top * threshold:
            if islands and i - islands[-1][1] < gap:
                islands[-1][1] = i + 1
            else:
                islands.append([i, i + 1])

    def is_pop(a: int, b: int) -> bool:
        total = sum(r * r for r in rms[a:b])
        return b - a <= longest and total > 0 and sum(r * r for r in low_rms[a:b]) / total >= POP_LOW_SHARE

    pops = []
    while len(islands) > 1 and is_pop(*islands[0]):
        pops.append(tuple(islands.pop(0)))
    while len(islands) > 1 and is_pop(*islands[-1]):
        pops.append(tuple(islands.pop()))
    return sorted(pops)


def pop_ranges(rms: list[float], low_rms: list[float], frame: int, length: int) -> list[tuple[int, int]]:
    """edge_pops as sample ranges, widened by a frame each side (the blip's own edges)."""
    return [(max(0, (a - 1) * frame), min(length, (b + 1) * frame)) for a, b in edge_pops(rms, low_rms)]


def find_pops(waveform: Any, rate: int, torchaudio: Any) -> list[tuple[int, int]]:
    """Sample ranges of the pops at the edges of a (channels, samples) tensor."""
    import numpy as np

    low = waveform[:1]
    for _ in range(2):  # 24 dB/octave
        low = torchaudio.functional.lowpass_biquad(low, rate, POP_LOW_HZ)
    frame = max(1, int(rate * POP_FRAME_S))

    def frame_rms(x: Any) -> list[float]:
        data = x[0].numpy().astype("float64")
        count = len(data) // frame
        return np.sqrt(np.mean(data[: count * frame].reshape(count, frame) ** 2, axis=1)).tolist() if count else []

    return pop_ranges(frame_rms(waveform[:1]), frame_rms(low), frame, waveform.shape[1])
# Plausible speech span for a line: CHARS_PER_S_FAST..SLOW characters per second, plus slack
CHARS_PER_S_FAST = 22.0
CHARS_PER_S_SLOW = 6.0
SPAN_SLACK_S = 0.35
MIN_SPEECH_S = 0.25
STYLED_ATTEMPTS = 4


def speech_bounds(samples: Any, rate: int, pad_s: float = TRIM_PAD_S) -> tuple[int, int]:
    """First and last sample of speech by frame RMS, widened by pad_s each side; (0, 0) if silent."""
    import numpy as np

    data = np.asarray(samples, dtype="float64").reshape(-1)
    frame = max(1, int(rate * TRIM_FRAME_S))
    count = len(data) // frame
    if count == 0:
        return 0, 0
    rms = np.sqrt(np.mean(data[: count * frame].reshape(count, frame) ** 2, axis=1))
    loud = np.where(rms > rms.max() * TRIM_THRESHOLD)[0] if rms.max() > 0 else []
    if len(loud) == 0:
        return 0, 0
    pad = int(rate * pad_s)
    return max(0, loud[0] * frame - pad), min(len(data), (loud[-1] + 1) * frame + pad)


def trim_file(path: Path, torchaudio: Any) -> float:
    """Cut (or pad with silence) the edges in place to EDGE_LEAD_S before and EDGE_TAIL_S after the
    speech; returns the length in seconds."""
    waveform, rate = torchaudio.load(str(path))
    pops = find_pops(waveform, rate, torchaudio)
    for a, b in pops:
        waveform[:, a:b] = 0
    if pops:
        print(f"POP_REMOVED file={path.name} at_s={','.join(f'{a / rate:.2f}-{b / rate:.2f}' for a, b in pops)} "
              f"(a short low thump apart from the speech, silenced)", flush=True)
    start, end = speech_bounds(waveform[0].numpy(), rate, 0.0)
    if end <= start:
        return 0.0
    start -= int(rate * EDGE_LEAD_S)
    end += int(rate * EDGE_TAIL_S)
    before, after = max(0, -start), max(0, end - waveform.shape[1])
    clip = waveform[:, max(0, start):min(end, waveform.shape[1])].clone()
    fade_in = min(clip.shape[1], int(rate * FADE_IN_S))
    fade_out = min(clip.shape[1], int(rate * FADE_OUT_S))
    if fade_in:
        clip[:, :fade_in] *= torch_linspace(clip, 0.0, 1.0, fade_in)
    if fade_out:
        clip[:, -fade_out:] *= torch_linspace(clip, 1.0, 0.0, fade_out)
    if before or after:  # less silence than stock has: padded to it
        import torch
        clip = torch.cat([clip.new_zeros((clip.shape[0], before)), clip, clip.new_zeros((clip.shape[0], after))], dim=1)
    torchaudio.save(str(path), clip, rate)
    return clip.shape[1] / rate


def torch_linspace(like: Any, first: float, last: float, count: int) -> Any:
    """A linear ramp on the same device and dtype as `like` (fades kill edge clicks left by VC)."""
    import torch

    return torch.linspace(first, last, count, dtype=like.dtype, device=like.device)


def plausible_span(text: str, seconds: float) -> bool:
    spoken = len(re.sub(r"\[[a-z]+\]|[^A-Za-z0-9]", "", text))
    low = max(MIN_SPEECH_S, spoken / CHARS_PER_S_FAST)
    high = spoken / CHARS_PER_S_SLOW + SPAN_SLACK_S
    return low <= seconds <= high


def write_stock_voice(
    entry: dict[str, Any],
    model: Any,
    torch: Any,
    torchaudio: Any,
    refs: dict[str, Any],
    styled_path: Path,
    prompt_dir: Path,
) -> tuple[int, float, dict[str, Any]]:
    """The stock voice saying the line: CosyVoice copies the voice and acting of the line's stock
    reference (zero-shot, with that recording's words as its transcript) and speaks entry's text
    into styled_path. Trimmed of edge silence; a take whose speech span is implausible for its
    text is made again (STYLED_RETRY). Returns (attempts, seconds, the reference assignment)."""
    key = entry["voice_key"].upper()
    assignment = refs["assignments"].get(key)
    if assignment is None:
        raise VoiceGenerationError(f"voice {key} has no reference assignment")
    reference = refs["references"][assignment["reference"]]
    spoken_text, _ = prepare_line(entry["text"], entry["voice_key"], "neutral")
    prompt_dir.mkdir(parents=True, exist_ok=True)
    prompt_path = prompt_dir / f"prompt_{assignment['reference']}.wav"
    if not prompt_path.exists():
        waveform, rate = torchaudio.load(reference["wav"])
        start, end = speech_bounds(waveform[0].numpy(), rate)
        torchaudio.save(str(prompt_path), waveform[:, start:end].contiguous(), rate)
    styled_path.parent.mkdir(parents=True, exist_ok=True)
    styled_seconds = 0.0
    for attempt in range(1, STYLED_ATTEMPTS + 1):
        chunks = model.inference_zero_shot(
            spoken_text, ZERO_SHOT_PREFIX + reference["text"], str(prompt_path), stream=False
        )
        _save(torch, torchaudio, chunks, model.sample_rate, styled_path, key)
        styled_seconds = trim_file(styled_path, torchaudio)
        if plausible_span(spoken_text, styled_seconds):
            break
        print(f"STYLED_RETRY line={key} attempt={attempt} speech_s={styled_seconds:.2f} text={spoken_text!r}")
    else:
        raise VoiceGenerationError(
            f"voice {key}: no plausible take in {STYLED_ATTEMPTS} attempts (last {styled_seconds:.2f}s)"
        )
    return attempt, styled_seconds, assignment


def write_in_voice(entry: dict[str, Any], model: Any, torch: Any, torchaudio: Any, clip: Path, dest: Path) -> float:
    """The line spoken straight in a voice clip's voice (no transcript of the clip needed: instruct2,
    plain delivery). Trimmed of edge silence; returns its length in seconds."""
    spoken_text, delivery = prepare_line(entry["text"], entry["voice_key"], "neutral")
    chunks = model.inference_instruct2(spoken_text, make_instruction(delivery), str(clip), stream=False)
    _save(torch, torchaudio, chunks, model.sample_rate, dest, entry["voice_key"].upper())
    return trim_file(dest, torchaudio)


def _write_styled_line(
    entry: dict[str, Any],
    model: Any,
    torch: Any,
    torchaudio: Any,
    refs: dict[str, Any],
    convert_to: Path,
    output_path: Path,
) -> str:
    """Speak the line in the manner of its stock reference, then convert it to the target voice.

    The stock prompt and both outputs are trimmed of edge silence. A styled take whose speech
    span is implausible for its text is regenerated (logged as STYLED_RETRY).
    """
    key = entry["voice_key"].upper()
    styled_dir = output_path.parent / "styled"
    styled_path = styled_dir / output_path.name
    attempt, styled_seconds, assignment = write_stock_voice(entry, model, torch, torchaudio, refs, styled_path,
                                                            styled_dir)
    chunks = model.inference_vc(str(styled_path), str(convert_to), stream=False)
    _save(torch, torchaudio, chunks, model.sample_rate, output_path, key)
    final_seconds = trim_file(output_path, torchaudio)
    return (
        f"STYLED line={key} ref={assignment['reference']} "
        f"emotion={assignment['emotion']}:{assignment['value']} attempts={attempt} "
        f"styled_s={styled_seconds:.2f} final_s={final_seconds:.2f} convert_to={convert_to.name}"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("voice_script", type=Path, help="keyed JSON from voice-script")
    parser.add_argument("--output-dir", required=True, type=Path, help="directory for keyed WAV files")
    parser.add_argument("--cosyvoice-root", type=Path, help="local CosyVoice source checkout")
    parser.add_argument("--model-dir", type=Path, help="downloaded CosyVoice 3 model directory")
    parser.add_argument("--reference-audio", type=Path, help="authorized voice reference recording")
    parser.add_argument(
        "--delivery",
        choices=tuple(DELIVERY_INSTRUCTIONS),
        default="neutral",
        help="supported CosyVoice delivery mode (not free-form prompt text)",
    )
    parser.add_argument(
        "--voice-key",
        action="append",
        help="generate this six-digit voice key; may be supplied more than once",
    )
    parser.add_argument(
        "--references",
        type=Path,
        help="refs.json from stock_voice_refs.py pick: speak each line like its stock "
        "reference (zero-shot), then convert to --convert-to",
    )
    parser.add_argument(
        "--convert-to", type=Path, help="target voice recording for --references mode"
    )
    parser.add_argument("--force", action="store_true", help="replace existing WAV files")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate and list selected keys without loading the model",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import tool_paths
    tool_paths.use_local_caches()  # its downloads and caches stay in the tool's cache folder
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        entries = load_voice_entries(args.voice_script)
        entries = select_entries(entries, args.voice_key)
        output_dir = args.output_dir
        if args.dry_run:
            print(f"Validated {len(entries)} voice lines.")
            for entry in entries:
                delivery = entry.get("delivery", args.delivery)
                spoken_text, delivery_mode = prepare_line(
                    entry["text"], entry["voice_key"], delivery
                )
                instruction = make_instruction(delivery_mode)
                display_instruction = instruction.encode(
                    "ascii", errors="backslashreplace"
                ).decode("ascii")
                print(
                    f"{entry['voice_key'].upper()}: "
                    f"{spoken_text!r} | {display_instruction}"
                )
            return 0
        for entry in entries:
            prepare_line(
                entry["text"],
                entry["voice_key"],
                entry.get("delivery", args.delivery),
            )

        if args.cosyvoice_root is None or args.model_dir is None:
            raise VoiceGenerationError("--cosyvoice-root and --model-dir are required")
        refs = None
        if args.references is not None:
            refs = load_references(args.references)
            if args.convert_to is None or not args.convert_to.is_file():
                raise VoiceGenerationError("--references needs --convert-to naming an existing audio file")
            for entry in entries:
                if entry["voice_key"].upper() not in refs["assignments"]:
                    raise VoiceGenerationError(f"voice {entry['voice_key'].upper()} has no reference assignment")
        elif args.reference_audio is None or not args.reference_audio.is_file():
            raise VoiceGenerationError("--reference-audio must name an existing audio file")

        pending: list[tuple[dict[str, Any], Path]] = []
        for entry in entries:
            output_path = output_dir / f"{entry['voice_key'].upper()}.wav"
            if output_path.exists() and not args.force:
                print(f"Skipped existing {output_path} (use --force to replace it).")
                continue
            pending.append((entry, output_path))

        if not pending:
            print("No voice lines need generation.")
            return 0

        torch, torchaudio, model = load_runtime(args.cosyvoice_root, args.model_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        for entry, output_path in pending:
            print(f"Generating {entry['voice_key'].upper()}...")
            if refs is not None:
                print(_write_styled_line(
                    entry, model, torch, torchaudio, refs, args.convert_to, output_path
                ))
                print(f"Wrote {output_path}")
                continue
            _write_line(
                entry,
                model,
                torch,
                torchaudio,
                args.reference_audio,
                output_path,
                args.delivery,
            )
            print(f"Wrote {output_path}")
    except (OSError, VoiceGenerationError) as exc:
        print(f"cosyvoice_batch: error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
