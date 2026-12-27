"""Changes made by hand on a finished video, rendered without touching edit.yaml.

A viewer shows `<video>.timeline.json` and lets somebody cut, move, reword. What they did comes back as
a small file, and `stackcut render edit.yaml --changes edit.changes.json` renders the same edit with it:

  edit      which edit.yaml and which cuts it was made on: {"file": "edit.yaml", "id": "..."}
  cuts      everything that plays, in order: {"cut": 5, "from": 0, "to": 41}. A cut of the edit as
            stackcut makes it (1 is the first), and which of its frames, before the speed-up.
  hook      the line on top; "" is none
  graphics  everything that shows: {"base": 4, "kind": "text", "place": "left", "start": 300, "end": 360,
            "content": {"text": "Zero *apps*"}}. `base` is the line of edit.yaml that has the graphic, null
            for a new one. Start and end are frames of the new video, before the speed-up.
  words     captions put right in one spot: {"take": 12.34, "text": "Clark"}. The word that is said at
            that second of the face take; "" hides it.

The file is the whole result, never a difference, so rendering it twice gives the same video. A cut made by
hand stays on its frame: it is not moved onto a word's edge."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path

from . import graphics

VERSION = 1
CONTENT = {"text": ("text",), "count": ("count", "label"), "list": ("list",), "icon": ("icon", "label")}


@dataclass
class Changes:
    id: str
    cuts: list[tuple[int, int, int]]
    hook: str
    graphics: list[dict]
    words: dict[float, str]


def load(path: Path) -> Changes:
    try:
        d = json.loads(path.read_text())
        if d.get("format") != "stackcut-changes" or d.get("version") != VERSION:
            raise SystemExit(f"{path.name}: not a changes file this stackcut knows")
        c = Changes(str(d["edit"]["id"]), [(int(x["cut"]), int(x["from"]), int(x["to"])) for x in d["cuts"]],
                    str(d["hook"]), [dict(g) for g in d["graphics"]],
                    {round(float(w["take"]), 3): str(w["text"]).strip() for w in d["words"]})
    except (ValueError, KeyError, TypeError, AttributeError) as err:
        raise SystemExit(f"{path.name}: not a whole changes file ({type(err).__name__}: {err})") from None
    if not c.cuts:
        raise SystemExit(f"{path.name}: nothing plays")
    return c


def edit_id(edit_path: Path, pieces, fps: int) -> str:
    """The edit file and the cuts it gave. Another transcript can cut the same file elsewhere."""
    cuts = [[p.line, round(p.a, 3), round((p.b - p.a) * fps)] for p in pieces]
    return hashlib.sha256(edit_path.read_bytes() + json.dumps(cuts).encode()).hexdigest()[:16]


def cut(e, pieces, ch: Changes, fps: int):
    """The pieces that play now, and a line for every stretch that plays on: (lines, pieces)."""
    out, lines, last = [], [], None
    for i, (nr, a, b) in enumerate(ch.cuts):
        if not 1 <= nr <= len(pieces):
            raise SystemExit(f"changes: cut {nr} does not exist, the edit has {len(pieces)}")
        p = pieces[nr - 1]
        n = round((p.b - p.a) * fps)
        if not 0 <= a < b <= n:
            raise SystemExit(f"changes: cut {nr} has frames 0 to {n}, not {a} to {b}")
        start, end = p.a + a / fps, p.a + b / fps
        first, stop = p.wa if p.wa >= 0 else p.a, p.wb if p.wb >= 0 else p.b
        onward = last is not None and last[0] == p.line and (nr, a) >= last[1]
        if not onward:
            ln = e.lines[p.line]
            lines.append(replace(ln, graphic=None, join=ln.join and last is not None and last[0] == p.line - 1))
        last = (p.line, (nr, b))
        out.append(replace(p, line=len(lines) - 1, a=start, b=end, screen_in=p.screen_in + a / fps,
                           soft_end=p.soft_end if b == n else True, wa=max(first, start) if a else first,
                           wb=min(stop, end) if b < n else stop, skip=a))
    t = 0
    for p in out:
        n = round((p.b - p.a) * fps)
        p.t0, p.t1, t = t / fps, (t + n) / fps, t + n
    return lines, out


def plan(e, old_lines, pieces, words, ch: Changes, fps: int) -> list[graphics.Graphic]:
    """The graphics with the times somebody gave them. List items still land on their own word."""
    gs, busy = [], 0
    total = round(pieces[-1].t1 * fps)
    for i, g in enumerate(sorted(ch.graphics, key=lambda g: g.get("start", 0))):
        where = f"changes, graphic {i + 1}"
        try:
            kind, place, a, b, base = str(g["kind"]), str(g["place"]), int(g["start"]), int(g["end"]), g.get("base")
        except (KeyError, TypeError, ValueError):
            raise SystemExit(f"{where}: needs kind, place, start and end") from None
        if not 0 <= a < b <= total:
            raise SystemExit(f"{where}: frames {a} to {b} are not in this video of {total}")
        if a < busy:
            raise SystemExit(f"{where}: starts while another graphic is still there")
        busy = b
        spec = {}
        if base is not None:
            own = old_lines[base - 1].graphic if isinstance(base, int) and 1 <= base <= len(old_lines) else None
            if own is None or own[0] != kind:
                raise SystemExit(f"{where}: line {base} of the edit has no {kind} graphic")
            spec = own[1]
        content = g.get("content")
        if content is None and base is not None:
            if kind in graphics.TOP_ONLY and place != "top" or place not in graphics.PLACES:
                raise SystemExit(f"{where}: a {kind} graphic cannot go {place}")
        else:
            if kind not in CONTENT or not isinstance(content, dict) or set(content) - set(CONTENT[kind]):
                raise SystemExit(f"{where}: this content does not go with {kind}")
            # A file on this computer only ever comes from edit.yaml, never from a changes file.
            if kind == "icon" and "icon" in content and not graphics.EMOJI.fullmatch(str(content["icon"]).strip()):
                raise SystemExit(f"{where}: a new icon is an emoji")
            kind, spec, place = graphics.parse({**spec, **content, "at": place}, e.root, where)
        t0, t1 = a / fps, b / fps
        line = next(p.line for p in pieces if p.t0 - 1e-6 <= t0 < p.t1 - 1e-6)
        said = [(graphics.core(w.text), w.start) for w in words if t0 - 0.1 <= w.start < t1]
        made = graphics.Graphic(kind, spec, place, line, base=base)
        graphics.schedule(made, t0, t1, said, start=t0)
        gs.append(made)
    return gs
