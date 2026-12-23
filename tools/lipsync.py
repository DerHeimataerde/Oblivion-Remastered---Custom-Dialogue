#!/usr/bin/env python3
"""Mouth movement for new voice lines, learned from the game's own lip sync. Needs numpy.

The stock facial animations of a voice (face_anim.py reads them) and that voice's stock recordings
are a training set: audio in, ~160 mouth, jaw, lip and tongue curves out, 30 frames a second.

- A copied line (same words as its stock line) keeps the stock animation, retimed to the new
  recording: dynamic time warping matches the two recordings frame by frame. When the timing
  already matches (a voice-converted stock recording), the stock animation is used as is.
- An NPC's own line (new words) gets its mouth from a small network trained on the training set
  (log-mel context in, curves out), and its brows, eyes and the rest of the face from the
  borrowed stock line's animation, stretched to the new length.
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
from pathlib import Path
from typing import Any

import numpy as np

import face_anim as fa
from step_progress import Progress

FPS = 30
SUB = 4  # feature frames per animation frame (120 a second)
CTX = 6  # context each side, in animation frames (+-200 ms)
MELS = 40
MODEL_VERSION = 3
# Curves the audio drives; the rest (brows, eyes, nose, ...) come from the stock line.
MOUTH = re.compile(r"jaw|mouth|lip|tongue|teeth|chin|purse|smile|neck|cheek", re.I)


# ---------------------------------------------------------------- audio features

def read_wav(path: Path) -> tuple[np.ndarray, int]:
    """Mono samples in -1..1 and the rate, from 16/32-bit PCM or 32/64-bit float WAV."""
    raw = path.read_bytes()
    if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise ValueError(f"{path.name}: not a WAV file")
    at, fmt, data = 12, None, None
    while at + 8 <= len(raw):
        chunk, size = raw[at:at + 4], struct.unpack_from("<I", raw, at + 4)[0]
        if chunk == b"fmt ":
            tag, channels, rate = struct.unpack_from("<HHI", raw, at + 8)
            bits = struct.unpack_from("<H", raw, at + 22)[0]
            if tag == 0xFFFE:  # extensible: the sub-format's first two bytes are the tag
                tag = struct.unpack_from("<H", raw, at + 32)[0]
            fmt = (tag, channels, rate, bits)
        elif chunk == b"data":
            data = raw[at + 8:at + 8 + size]
        at += 8 + size + (size & 1)
    if fmt is None or data is None:
        raise ValueError(f"{path.name}: no fmt or data chunk")
    tag, channels, rate, bits = fmt
    kinds = {(1, 16): (np.int16, 32768.0), (1, 32): (np.int32, 2147483648.0), (3, 32): (np.float32, 1.0),
             (3, 64): (np.float64, 1.0)}
    if (tag, bits) not in kinds:
        raise ValueError(f"{path.name}: WAV format {tag}, {bits} bits not supported")
    dtype, scale = kinds[(tag, bits)]
    samples = np.frombuffer(data[: len(data) // (bits // 8) * (bits // 8)], dtype=dtype).astype(np.float32)
    return samples[: len(samples) // channels * channels].reshape(-1, channels).mean(1) / scale, rate


_BANKS: dict[tuple[int, int], np.ndarray] = {}


def _mel_bank(rate: int, nfft: int) -> np.ndarray:
    if (rate, nfft) not in _BANKS:
        to_hz = lambda m: 700 * (10 ** (m / 2595) - 1)  # noqa: E731
        to_mel = lambda f: 2595 * np.log10(1 + f / 700)  # noqa: E731
        points = to_hz(np.linspace(to_mel(60), to_mel(min(8000, rate / 2)), MELS + 2))
        bins = np.floor((nfft + 1) * points / rate).astype(int)
        bank = np.zeros((MELS, nfft // 2 + 1))
        for i in range(MELS):
            a, b, c = bins[i], bins[i + 1], bins[i + 2]
            bank[i, a:b] = (np.arange(a, b) - a) / max(b - a, 1)
            bank[i, b:c] = (c - np.arange(b, c)) / max(c - b, 1)
        _BANKS[(rate, nfft)] = bank
    return _BANKS[(rate, nfft)]


def log_mel(samples: np.ndarray, rate: int) -> np.ndarray:
    """(frames at FPS*SUB a second) x (MELS + 1): per-utterance normalised log-mel and loudness."""
    hop = rate / (FPS * SUB)
    window = int(rate * 0.025)
    nfft = 1 << (window - 1).bit_length()
    count = int(len(samples) / hop) + 1
    padded = np.pad(samples, (window, window + nfft))
    index = (np.arange(count) * hop).astype(int)[:, None] + np.arange(window)[None, :] + window - window // 2
    spectrum = np.abs(np.fft.rfft(padded[index] * np.hanning(window), nfft)) ** 2
    mel = np.log(spectrum @ _mel_bank(rate, nfft).T + 1e-8)
    energy = mel.max(1)
    mel = (mel - mel.mean(0)) / (mel.std(0) + 1e-3)
    return np.concatenate([mel, (energy - energy.max())[:, None] / 10.0], 1).astype(np.float32)


def features(samples: np.ndarray, rate: int, count: int) -> np.ndarray:
    """count animation frames x stacked context of log-mel frames."""
    mel = log_mel(samples, rate)
    padded = np.pad(mel, ((CTX * SUB + 2, CTX * SUB + SUB + 2 + max(0, count * SUB - len(mel))), (0, 0)),
                    mode="edge")
    half = (padded[:-1] + padded[1:]) / 2
    centre = np.arange(count) * SUB + CTX * SUB + 2
    offsets = np.arange(-2 * CTX, 2 * CTX + 1) * (SUB // 2)
    return half[centre[:, None] + offsets[None, :]].reshape(count, -1)


def frame_count(seconds: float) -> int:
    return int(round(seconds * FPS)) + 1


# ---------------------------------------------------------------- curves as arrays

def sample_curves(anim: fa.FaceAnim, names: list[str], count: int, times: np.ndarray | None = None) -> np.ndarray:
    """count x len(names): each named curve at `times` (default i/FPS); absent curves are 0."""
    times = np.arange(count) / FPS if times is None else times
    out = np.zeros((len(times), len(names)), dtype=np.float32)
    by_name = {c.name: c for c in anim.curves}
    for j, name in enumerate(names):
        curve = by_name.get(name)
        if curve is None or not curve.times:
            continue
        t = np.asarray(curve.times)
        v, arrive, leave = np.asarray(curve.values), np.asarray(curve.arrive), np.asarray(curve.leave)
        if len(t) == 1:
            out[:, j] = v[0]
            continue
        x = np.clip(times, t[0], t[-1])
        hi = np.clip(np.searchsorted(t, x, side="right"), 1, len(t) - 1)
        lo = hi - 1
        dt = np.maximum(t[hi] - t[lo], 1e-9)
        s = (x - t[lo]) / dt
        s2, s3 = s * s, s * s * s
        out[:, j] = ((2 * s3 - 3 * s2 + 1) * v[lo] + (s3 - 2 * s2 + s) * leave[lo] * dt
                     + (-2 * s3 + 3 * s2) * v[hi] + (s3 - s2) * arrive[hi] * dt)
    return out


# ---------------------------------------------------------------- the mouth model

class MouthModel:
    """Two hidden layers (GELU), trained with Adam and dropout; numpy only."""

    def __init__(self, params: dict[str, np.ndarray], names: list[str], meta: dict[str, Any]):
        self.p = params
        self.names = names
        self.meta = meta

    def predict(self, x: np.ndarray) -> np.ndarray:
        p = self.p
        h = (x - p["mu"]) / p["sd"]
        h = _gelu(h @ p["w1"] + p["b1"])
        h = _gelu(h @ p["w2"] + p["b2"])
        y = h @ p["w3"] + p["b3"]
        if "gain" in p:  # undo the regression's pull towards the average (see train)
            y = p["centre"] + p["gain"] * (y - p["centre"])
        return np.clip(y, p["ymin"], p["ymax"])

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as handle:
            np.savez_compressed(handle, names=np.array(self.names), meta=np.array(json.dumps(self.meta)), **self.p)

    @classmethod
    def load(cls, path: Path) -> "MouthModel":
        with np.load(path, allow_pickle=False) as data:
            params = {k: data[k] for k in data.files if k not in ("names", "meta")}
            return cls(params, [str(n) for n in data["names"]], json.loads(str(data["meta"])))


def _gelu(x: np.ndarray) -> np.ndarray:
    return 0.5 * x * (1 + np.tanh(0.7978845608 * (x + 0.044715 * x ** 3)))


def _gelu_grad(x: np.ndarray) -> np.ndarray:
    t = np.tanh(0.7978845608 * (x + 0.044715 * x ** 3))
    return 0.5 * (1 + t) + 0.5 * x * (1 - t * t) * 0.7978845608 * (1 + 3 * 0.044715 * x * x)


def train(x: np.ndarray, y: np.ndarray, groups: np.ndarray, names: list[str], epochs: int = 20,
          hidden: int = 512, seed: int = 0, log=print) -> MouthModel:
    """Fit on all groups (lines) but every 10th, report held-out correlations, then return the
    model (trained on the 9/10)."""
    rng = np.random.default_rng(seed)
    test = groups % 10 == 0
    mu, sd = x[~test].mean(0), x[~test].std(0) + 1e-6
    xt, yt = ((x[~test] - mu) / sd).astype(np.float32), y[~test].astype(np.float32)
    xv, yv = ((x[test] - mu) / sd).astype(np.float32), y[test]
    size = [xt.shape[1], hidden, hidden, yt.shape[1]]
    p = {}
    for i in range(3):
        bound = 1.0 / np.sqrt(size[i])  # as torch.nn.Linear
        p[f"w{i + 1}"] = rng.uniform(-bound, bound, (size[i], size[i + 1])).astype(np.float32)
        p[f"b{i + 1}"] = rng.uniform(-bound, bound, size[i + 1]).astype(np.float32)
    m = {k: np.zeros_like(v) for k, v in p.items()}
    v2 = {k: np.zeros_like(v) for k, v in p.items()}
    lr, beta1, beta2, decay, drop, batch = 1e-3, 0.9, 0.999, 1e-4, 0.2, 512
    step = 0
    steps = epochs * ((len(xt) + batch - 1) // batch)
    for epoch in range(epochs):
        order = rng.permutation(len(xt))
        total = 0.0
        for start in range(0, len(xt), batch):
            idx = order[start:start + batch]
            a0 = xt[idx] * ((rng.random((len(idx), size[0]), dtype=np.float32) > drop) / np.float32(1 - drop))
            z1 = a0 @ p["w1"] + p["b1"]
            a1 = _gelu(z1)
            mask1 = (rng.random(a1.shape, dtype=np.float32) > drop) / np.float32(1 - drop)
            a1d = a1 * mask1
            z2 = a1d @ p["w2"] + p["b2"]
            a2 = _gelu(z2)
            out = a2 @ p["w3"] + p["b3"]
            err = out - yt[idx]
            total += float((err ** 2).mean()) * len(idx)
            g_out = 2 * err / err.size
            grads = {"w3": a2.T @ g_out, "b3": g_out.sum(0)}
            g2 = (g_out @ p["w3"].T) * _gelu_grad(z2)
            grads["w2"], grads["b2"] = a1d.T @ g2, g2.sum(0)
            g1 = (g2 @ p["w2"].T) * mask1 * _gelu_grad(z1)
            grads["w1"], grads["b1"] = a0.T @ g1, g1.sum(0)
            step += 1
            # constant, then a cosine decay over the last third
            rate = lr * (1.0 if step < steps * 2 / 3 else 0.5 * (1 + np.cos(np.pi * (3 * step / steps - 2))))
            for k in p:
                g = grads[k]
                if k.startswith("w"):
                    p[k] *= 1 - rate * decay  # decoupled weight decay (AdamW)
                m[k] = beta1 * m[k] + (1 - beta1) * g
                v2[k] = beta2 * v2[k] + (1 - beta2) * g * g
                p[k] -= rate * (m[k] / (1 - beta1 ** step)) / (np.sqrt(v2[k] / (1 - beta2 ** step)) + 1e-8)
        log(f"LIPSYNC_TRAIN epoch={epoch + 1} loss={total / len(xt):.5f}")
        log(f"PROGRESS phase=train done={epoch + 1} total={epochs} what=training rounds (mouth model)")
    p.update(mu=mu.astype(np.float32), sd=sd.astype(np.float32),
             ymin=y.min(0).astype(np.float32), ymax=y.max(0).astype(np.float32))
    model = MouthModel(p, names, {})
    # A regression model moves less than the real face (it averages towards the middle): scale
    # each curve around its mean so its spread on the held-out lines matches the real one.
    raw = model.predict(x[test])
    p["centre"] = y[~test].mean(0).astype(np.float32)
    p["gain"] = np.clip(yv.std(0) / (raw.std(0) + 1e-6), 1.0, 2.0).astype(np.float32)
    predicted = model.predict(x[test])
    scores = {}
    for j, name in enumerate(names):
        a, b = predicted[:, j] - predicted[:, j].mean(), yv[:, j] - yv[:, j].mean()
        denominator = np.sqrt((a * a).sum() * (b * b).sum())
        if denominator > 1e-9:
            scores[name] = float((a * b).sum() / denominator)
    model.meta = {"version": MODEL_VERSION, "held_out_lines": int(len(np.unique(groups[test]))),
                  "median_gain": round(float(np.median(p["gain"])), 2),
                  "train_lines": int(len(np.unique(groups[~test]))), "scores": scores}
    return model


def build_training_set(pairs: list[tuple[Path, Path]], log=print) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[str]]:
    """pairs of (stock wav, its facial animation .uasset) -> features, mouth curves, line index,
    curve names."""
    anims = [(wav, fa.read(path)) for wav, path in pairs]
    names = sorted({n for _, anim in anims for n in anim.names if MOUTH.search(n)})
    xs, ys, groups = [], [], []
    progress = Progress("features", len(anims), "training lines read (mouth model)")
    for index, (wav, anim) in enumerate(anims):
        progress.step()
        samples, rate = read_wav(wav)
        count = frame_count(anim.length)
        xs.append(features(samples, rate, count))
        ys.append(sample_curves(anim, names, count))
        groups.append(np.full(count, index))
    log(f"LIPSYNC_DATA lines={len(pairs)} frames={sum(len(g) for g in groups)} mouth_curves={len(names)}")
    return np.concatenate(xs), np.concatenate(ys), np.concatenate(groups), names


def training_key(pairs: list[tuple[Path, Any]]) -> str:
    digest = hashlib.sha1(f"v{MODEL_VERSION}".encode())
    for wav, _ in sorted(pairs, key=lambda p: p[0].name):
        digest.update(wav.name.encode())
    return digest.hexdigest()[:16]


def load_or_train(pairs: list[tuple[Path, Path]], path: Path, retrain: bool = False,
                  log=print) -> MouthModel:
    key = training_key(pairs)
    if path.is_file() and not retrain:
        model = MouthModel.load(path)
        if model.meta.get("training_key") == key:
            log(f"LIPSYNC_MODEL cached={path.name} {score_summary(model)}")
            return model
    x, y, groups, names = build_training_set(pairs, log)
    model = train(x, y, groups, names, log=log)
    model.meta["training_key"] = key
    model.save(path)
    log(f"LIPSYNC_MODEL trained={path.name} {score_summary(model)}")
    return model


def score_summary(model: MouthModel) -> str:
    scores = model.meta.get("scores", {})
    shown = ["CTRL_expressions_jawOpen", "CTRL_expressions_mouthFunnelUL", "CTRL_expressions_mouthLipsPurseUL",
             "CTRL_expressions_mouthLipsTogetherUL", "CTRL_expressions_mouthCornerPullL"]
    parts = [f"{n.replace('CTRL_expressions_', '')}={scores[n]:.2f}" for n in shown if n in scores]
    mean = float(np.mean(list(scores.values()))) if scores else 0.0
    return (f"held_out_lines={model.meta.get('held_out_lines')} mean_r={mean:.2f} "
            f"median_gain={model.meta.get('median_gain')} " + " ".join(parts))


# ---------------------------------------------------------------- one line

def dtw_path(a: np.ndarray, b: np.ndarray) -> list[tuple[int, int]]:
    """Dynamic time warping of two feature sequences (frames x dims), cosine distance."""
    an = a / (np.linalg.norm(a, axis=1, keepdims=True) + 1e-9)
    bn = b / (np.linalg.norm(b, axis=1, keepdims=True) + 1e-9)
    cost = 1 - an @ bn.T
    n, m = cost.shape
    acc = np.full((n + 1, m + 1), np.inf)
    acc[0, 0] = 0
    for i in range(1, n + 1):
        row, prev, here = cost[i - 1], acc[i - 1], acc[i]
        best = np.minimum(prev[1:], prev[:-1]) + row
        # the horizontal move (same i) is sequential
        for j in range(1, m + 1):
            here[j] = min(best[j - 1], here[j - 1] + row[j - 1])
    path = []
    i, j = n, m
    while i > 0 and j > 0:
        path.append((i - 1, j - 1))
        moves = (acc[i - 1, j - 1], acc[i - 1, j], acc[i, j - 1])
        k = int(np.argmin(moves))
        i, j = (i - 1, j - 1) if k == 0 else (i - 1, j) if k == 1 else (i, j - 1)
    return path[::-1]


def _frames_for_dtw(samples: np.ndarray, rate: int, count: int) -> np.ndarray:
    mel = log_mel(samples, rate)
    mel = np.pad(mel, ((0, max(0, count * SUB - len(mel))), (0, 0)), mode="edge")
    return mel[: count * SUB].reshape(count, SUB, -1).mean(1)


def retime(stock_wav: Path, new_wav: Path, stock_anim: fa.FaceAnim) -> tuple[np.ndarray | None, dict[str, float]]:
    """Stock-animation time (s) for each frame of the new recording, or None when the new timing
    already matches the stock one (within a frame)."""
    a, ra = read_wav(stock_wav)
    b, rb = read_wav(new_wav)
    na, nb = frame_count(len(a) / ra), frame_count(len(b) / rb)
    path = dtw_path(_frames_for_dtw(a, ra, na), _frames_for_dtw(b, rb, nb))
    stock_of_new = np.zeros(nb)
    hits = np.zeros(nb)
    for i, j in path:
        stock_of_new[j] += i
        hits[j] += 1
    stock_of_new /= np.maximum(hits, 1)
    # smooth and keep it moving forward
    kernel = np.array([1, 2, 3, 2, 1], float) / 9
    smooth = np.convolve(np.pad(stock_of_new, 2, mode="edge"), kernel, mode="valid")
    smooth = np.maximum.accumulate(smooth)
    deviation = float(np.abs(smooth - np.arange(nb) * (na - 1) / max(nb - 1, 1)).max()) if nb > 1 else 0.0
    stats = {"stock_s": round(len(a) / ra, 3), "new_s": round(len(b) / rb, 3),
             "max_shift_frames": round(float(np.abs(smooth - np.arange(nb)).max()), 2),
             "nonlinear_frames": round(deviation, 2)}
    if abs(na - nb) <= 1 and stats["max_shift_frames"] <= 1.0:
        return None, stats
    return np.clip(smooth / FPS, 0, stock_anim.length), stats


def own_line_frames(model: MouthModel, new_wav: Path, template: fa.FaceAnim) -> tuple[list[str], np.ndarray, float]:
    """Curves for a new line: the model's mouth, the borrowed line's other curves stretched."""
    samples, rate = read_wav(new_wav)
    seconds = len(samples) / rate
    count = frame_count(seconds)
    mouth = model.predict(features(samples, rate, count))
    # light smoothing: the stock curves are smooth, frame-wise predictions jitter
    kernel = np.array([0.25, 0.5, 0.25])
    mouth = np.stack([np.convolve(np.pad(mouth[:, j], 1, mode="edge"), kernel, mode="valid")
                      for j in range(mouth.shape[1])], 1)
    others = [n for n in template.names if n not in set(model.names)]
    stretch = np.arange(count) / FPS * (template.length / max(seconds, 1e-6))
    rest = sample_curves(template, others, count, stretch)
    return model.names + others, np.concatenate([mouth, rest], 1), seconds


def write_line(path: Path, info: dict[str, Any], names: list[str], frames: np.ndarray, seconds: float) -> None:
    curves = fa.from_frames(names, frames.round(5).tolist())
    data = {**info, "format": "custom-dialogue-lipsync", "version": 1, "seconds": round(seconds, 4),
            "curves": [{"name": c.name, "times": [round(t, 5) for t in c.times],
                        "values": [round(v, 5) for v in c.values]} for c in curves
                       if any(abs(v) > 1e-4 for v in c.values)]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
