"""The finished video as a timeline: what plays when, in seconds of the file that came out.

edit.yaml says which sentences play; the final times are only known after the pauses are cut, the
cuts are moved onto word edges and the speed is applied. So the render writes down what it did, next
to the video (`out.timeline.json`), for a viewer or an editor to draw. It is a report: changing it
changes nothing. What an editor sends back is a changes file (changes.py); `cut`, `from` and `to` of a
cut, `base` and `content` of a graphic and `take` of a word are there to write one. File names only,
never a path."""
from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np

from . import captions, graphics as graphicsmod
from .changes import CONTENT

VERSION = 1
STEP = 0.1        # seconds per voice level


def _label(kind: str, spec: dict) -> str:
    """What a graphic says, in one line."""
    v = spec[kind]
    if kind == "text":
        return str(v).replace("*", "")
    if kind == "count":
        return " ".join(str(x) for x in (f"{v:g}", spec.get("label")) if x)
    if kind == "list":
        return ", ".join(v)
    if kind == "chat":
        return " / ".join(m["text"] for m in v)
    if kind == "bars":
        return ", ".join(f"{x:g}" for x in v)
    return str(spec.get("caption") or spec.get("label") or Path(str(v)).name)


def _content(kind: str, spec: dict) -> dict | None:
    """The words of a graphic an editor can change. A logo file keeps its picture; only its label is words."""
    if kind not in CONTENT:
        return None
    if kind == "icon":
        emoji = {"icon": spec["icon"]} if graphicsmod.EMOJI.fullmatch(str(spec["icon"])) else {}
        return {**emoji, "label": str(spec.get("label") or "")}
    if kind == "count":
        return {"count": spec["count"], "label": str(spec.get("label") or "")}
    return {kind: spec[kind]}


def levels(wav: Path, total: float) -> list[int]:
    """The voice's loudness per step of the output, 0-99."""
    with wave.open(str(wav)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32).reshape(-1, w.getnchannels())
    n = max(1, int(np.ceil(total / STEP)))
    rms = np.array([np.sqrt((c ** 2).mean()) if len(c) else 0.0 for c in np.array_split(x.mean(1), n)])
    return [int(v) for v in np.round(99 * rms / max(float(rms.max()), 1.0))]


def _effects(cues, speed: float, dur: float) -> list[dict]:
    """The sounds audio.sfx_track lays down: its own three, and the cues it keeps."""
    out = [(0.0, "impact"), (0.02, "pop"), (max(0.0, dur - 0.12), "pop")]
    out += [(t / speed, kind) for t, kind in cues if 0.3 < t / speed < dur - 0.3]
    return [{"at": round(float(t), 3), "kind": kind} for t, kind in sorted(out)]


def _hidden(e, pieces) -> list[tuple[float, float, str]]:
    """When a blurred area is in the picture. A box on the screen has its own time window."""
    out = []
    for p in pieces:
        view = e.lines[p.line].view or e.layout
        n = p.t1 - p.t0
        if view == "split":
            for r in e.privacy:
                a, b = max(p.screen_in, float(r.get("from", 0))), min(p.screen_in + n, float(r.get("to", 1e9)))
                if a < b:
                    out.append((p.t0 + a - p.screen_in, p.t0 + b - p.screen_in, "screen"))
        elif e.angles.get(view.split(":", 1)[-1], {}).get("blur"):
            out.append((p.t0, p.t1, view.split(":", 1)[-1]))
    merged: list[tuple[float, float, str]] = []
    for a, b, where in sorted(out):
        if merged and merged[-1][2] == where and a <= merged[-1][1] + 1e-6:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b), where)
        else:
            merged.append((a, b, where))
    return merged


def build(e, pieces, pages, graphics, cues, voice: Path, out: Path, *, speed: float, av: float, fps: int,
          size: tuple[int, int], angles: dict | None = None, preview: bool = False,
          edit: dict | None = None) -> dict:
    """Every layer in seconds of the finished file. Whatever is in the picture starts and ends on the frame
    where the picture changes: the drawn frame lands on the nearest frame after the speed-up, as in
    ffmpeg's fps filter. The sound cues keep their own time."""
    def s(t: float) -> float:
        drawn = math.ceil(float(t) * fps - 1e-6)
        return round(math.floor(drawn / speed + 0.5) / fps, 4)

    total = pieces[-1].t1
    cuts = []
    for p in pieces:
        ln = e.lines[p.line]
        view = ln.view or ("split" if e.layout == "split" else "face")
        name = "screen" if view == "split" else view.split(":", 1)[-1] if view != "face" else None
        ang = (angles or {}).get(name)
        at = None if name is None else p.screen_in if ang is None or ang.clip else p.a - ang.offsets.at(p.a)
        cuts.append({"line": ln.number, "cut": p.nr, "from": p.skip, "to": p.skip + round((p.b - p.a) * fps), "start": s(p.t0), "end": s(p.t1), "view": view, "source": name,
                     "take": round(p.a - av, 3), "at": None if at is None else round(at, 3), "zoom": ln.face_zoom})
    return {
        "format": "stackcut-timeline", "version": VERSION,
        "video": {"file": out.name, "duration": s(total), "fps": fps, "width": size[0], "height": size[1],
                  "preview": preview},
        "edit": edit, "layout": e.layout, "speed": speed, "hook": e.hook, "cuts": cuts,
        "graphics": [{"line": e.lines[g.line].number, "base": g.base, "kind": g.kind, "content": _content(g.kind, g.spec), "text": _label(g.kind, g.spec), "place": g.at,
                      "start": s(g.t0), "end": s(g.t1)} for g in graphics],
        "captions": [{"start": s(p.start), "end": s(min(p.end, total)),
                      "text": " ".join(captions.display(w.text) for w in p.words),
                      "words": [{"take": w.take, "start": s(w.start), "text": captions.display(w.text)} for w in p.words]}
                     for p in pages if p.start < total],
        "voice": {"step": STEP, "levels": levels(voice, total / speed)},
        "music": {"file": e.music.name, "lufs": float(e.style["music_lufs"]),
                  "duck_db": float(e.style["music_duck_db"])} if e.music else None,
        "effects": _effects(cues, speed, total / speed) if e.style.get("sfx", True) else [],
        "hidden": [{"start": s(a), "end": s(b), "where": where} for a, b, where in _hidden(e, pieces)],
    }
