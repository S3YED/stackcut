"""Render an edit file into a 1080x1920 short.

layout: split   the screen on top in a rounded window, the face below, captions on the seam
layout: talk    the face fills the frame, animated graphics per line (talk.py, graphics.py)
layout: multicam  several cameras synced to the face take's mic, a view per line (multicam.py)"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import audio, captions, changes, edit as editmod, face, graphics, lipsync, media, multicam, screen, speech, talk, timeline

W, H, FPS = 1080, 1920, media.FPS
FACE_TOP = 1092              # split: face panel from here to the bottom
WIN_X, WIN_W = 40, 1000      # split: the screen window
WIN_BAND = (340, 1000)       # split: vertical room for the window
HOOK_Y, CAPTION_Y = 268, 1040
FACE_CARD = (40, FACE_TOP, 1000, H - FACE_TOP - 40)   # editorial theme: the face as a card (x, y, w, h)


@dataclass
class Piece:
    line: int
    a: float          # face-take seconds (audio)
    b: float
    screen_in: float  # screen seconds at the piece's first frame (split)
    soft_end: bool = False   # the cut falls inside joined speech: a longer fade hides it
    wa: float = -1.0         # the words the line chose: the run before its edges were settled
    wb: float = -1.0         # (a settled tail never adds a word whisper placed early to the captions)
    t0: float = 0.0   # output seconds
    t1: float = 0.0
    nr: int = 0       # which cut of the edit this is, from 1
    skip: int = 0     # and how many of its first frames a change left out


def workdir(edit_path: Path) -> Path:
    d = edit_path.resolve().parent / f".{edit_path.stem}.stackcut"
    d.mkdir(exist_ok=True)
    return d


def prepare(face_path: Path, work: Path, model: str = "large-v3-turbo", language: str | None = None):
    """The face take's proxy, audio and transcript, cached in the work folder."""
    print("· preparing sources")
    fproxy = media.make_proxy(face_path, work / "face.mp4")
    fwav = media.extract_wav(face_path, work / "face16k.wav")
    transcript = speech.transcribe(fwav, work / "transcript.json", model, language)
    return fproxy, fwav, transcript


def resolve_offset(e: editmod.Edit, face_wav: Path, work: Path) -> speech.Offsets:
    """The screen recording's offset to the face take, per stretch of the take (a recorder can drop
    half a second partway). A jump is reported, and each piece uses the offset where it sits."""
    if e.offset != "auto":
        return speech.Offsets([(0.0, float(e.offset))])
    if not any(s["codec_type"] == "audio" for s in media.probe(str(e.screen))["streams"]):
        raise SystemExit("the screen recording has no audio, so sync can't be measured: set 'offset:' by hand")
    swav = media.extract_wav(e.screen, work / "screen16k.wav")
    offs, conf = speech.sync_map(face_wav, swav)
    print(f"· sync: face = screen + {offs.at(0):.2f} s (confidence {conf:.2f})")
    if offs.spread > 1 / FPS:
        steps = [f"{o:.2f} s from {t:.0f} s" for (t, o), prev in zip(offs.points, [None] + offs.points[:-1])
                 if prev is None or abs(o - prev[1]) > 0.05]
        print(f"  the screen recording jumps along the take: {', '.join(steps)}; each piece uses its own")
    if conf < 0.3:
        print("  warning: weak sync. Were both recorded at the same time? Set 'offset:' by hand if not.")
    return offs


def resolve_av_offset(e: editmod.Edit, pieces: list, work: Path) -> float:
    """How late the face take's sound is against its lips, and the gate: with a measurement at hand,
    a set av_offset more than one frame off the lips stops the render."""
    a0 = min(p.a for p in pieces)
    a1 = min(max(p.b for p in pieces), a0 + 150)
    cache = work / "lipsync.json"
    key = f"{e.face.name}:{a0:.2f}-{a1:.2f}"
    seen = json.loads(cache.read_text()) if cache.exists() else {}
    m = seen.get(key)
    if m is None:
        try:
            print(f"· lip sync: measuring the face take ({a0:.0f}-{a1:.0f} s)")
            m = lipsync.measure(e.face, a0, a1, ffmpeg=media.ffmpeg())
        except lipsync.Unavailable as err:
            if e.av_offset == "auto":
                raise SystemExit(f"av_offset: auto needs a lip-sync measurement ({err}). Or set av_offset by hand: "
                                 "0 for a phone recording")
            print(f"  lip sync not checked ({err})")
            return float(e.av_offset)
        seen[key] = m
        cache.write_text(json.dumps(seen))
    print(f"  the take's sound is {m['lag'] * 1000:+.0f} ms against the lips (r {m['r']:.2f}, "
          f"80% range {m['lo'] * 1000:+.0f} to {m['hi'] * 1000:+.0f} ms)")
    if m["r"] < lipsync.MIN_R:
        if e.av_offset == "auto":
            raise SystemExit("lip sync: lips and sound don't line up clearly enough to measure; set av_offset by hand")
        print("  too unclear to check; using av_offset as set")
        return float(e.av_offset)
    if e.av_offset == "auto":
        return float(m["lag"])
    off = float(m["lag"]) - float(e.av_offset)
    if abs(off) > 1 / FPS:
        raise SystemExit(f"lip sync gate: with av_offset {e.av_offset} the sound would be {off * 1000:+.0f} ms off the "
                         f"lips, more than one frame. Set av_offset: {m['lag']:.3f}")
    return float(e.av_offset)


SEAM = 0.15   # a line that starts this close to where the one before it ended continues the same sentence


def source_of(e: editmod.Edit, ln: editmod.Line) -> str | None:
    """What plays in the line's picture besides the face: "screen", a clip angle's name, or None
    (the face alone, or a camera angle that follows the face take's own time)."""
    if e.layout != "multicam" or ln.view == "split":
        return "screen" if e.screen else None
    name = ln.view.split(":", 1)[-1]
    return name if e.angles.get(name, {}).get("clip") else None


def cut(e: editmod.Edit, fwav: Path, words_all: list[dict], offset: speech.Offsets,
        durations: dict[str, float]) -> list[Piece]:
    """Every line, with its pauses cut out, laid on the output timeline.

    Each cut is moved onto the real edges of its words (whisper's word times end early), and two
    lines that follow each other in the take join without a cut: no overlap, no fade."""
    st = e.style
    runs_by_line = []
    for ln in e.lines:
        runs_by_line.append(speech.tighten(fwav, words_all, ln.start, ln.end, ln.pad_in, st.get("tightness", "normal"))
                            if ln.tight else [(ln.start, ln.end)])
    seam = [i + 1 < len(runs_by_line) and abs(runs_by_line[i + 1][0][0] - runs_by_line[i][-1][1]) < SEAM
            for i in range(len(runs_by_line))]
    moved = []
    for i, runs in enumerate(runs_by_line):
        out = []
        for k, (a0, b0) in enumerate(runs):
            a, b, note, soft = speech.settle_edges(fwav, words_all, a0, b0, keep_a=k == 0 and i > 0 and seam[i - 1],
                                                   keep_b=k == len(runs) - 1 and seam[i])
            if note:
                moved.append(f"line {i + 1}: {note}")
            if out and a <= out[-1][1] + 0.02:        # settled into the next run: one piece
                out[-1] = (out[-1][0], max(out[-1][1], b), soft, out[-1][3], b0)
            else:
                out.append((a, b, soft, a0, b0))
        ln = e.lines[i]
        if ln.beat and out and not seam[i] and not out[-1][2]:   # a held pause after the line: the take's own silence
            a, b, soft, a0, b0 = out[-1]
            nxt = min((w["s"] for w in words_all if w["s"] >= b), default=b + ln.beat)
            out[-1] = (a, max(b, min(b + ln.beat, nxt - 0.02)), soft, a0, b0)
        runs_by_line[i] = out
    if moved:
        print(f"  word edges: {len(moved)} cuts moved onto the words' real edges")
        for m in moved:
            print(f"    {m}")
    pieces: list[Piece] = []
    last_at: dict[str, float] = {}
    for i, (ln, runs) in enumerate(zip(e.lines, runs_by_line)):
        src = source_of(e, ln)
        base = ln.screen_at
        if base == "continue":
            base = last_at.get(src or "", 0.0)
        elif base is None and src not in (None, "screen"):
            base = 0.0                                # a clip plays from its start unless told otherwise
        used = 0.0
        for k, (a, b, soft, a0, b0) in enumerate(runs):
            if k == 0 and i > 0 and seam[i - 1] and pieces:
                a = pieces[-1].b                      # continue the sound exactly where the last line stopped
            n = max(1, int(round((b - a) * FPS)))
            b = a + n / FPS                           # whole frames: the sound and the picture cut together
            dur = durations.get(src or "", 0.0)
            s_in = (base + used) if base is not None else a - offset.at(a)
            pieces.append(Piece(i, a, b, min(max(0.0, s_in), max(0.0, dur - 0.1)), soft, a0, b0))
            used += n / FPS
        if src and base is not None:
            last_at[src] = base + used
    t = 0.0
    for i, p in enumerate(pieces):
        n = int(round((p.b - p.a) * FPS))
        p.t0, p.t1, p.nr = t, t + n / FPS, i + 1
        t = p.t1
    return pieces


def caption_words(e: editmod.Edit, pieces: list[Piece], words_all: list[dict],
                  by_hand: dict[float, str] | None = None) -> tuple[list[speech.Word], list[int]]:
    """The spoken words on the output timeline (with the edit's fixes), and the line each belongs to.
    `by_hand`: what one word shows, by the second of the take it is said at; nothing hides it."""
    words, lines, seen = [], [], set()
    for k, p in enumerate(pieces):
        for w in speech.words_in(words_all, p.wa if p.wa >= 0 else p.a, p.wb if p.wb >= 0 else p.b):
            if (w["s"], w["w"]) in seen:
                continue
            seen.add((w["s"], w["w"]))
            a = p.t0 + max(0.0, w["s"] - p.a)
            b = p.t0 + min(p.b, w["e"]) - p.a
            text = w["w"]
            core = re.sub(r"[^\w'-]", "", text).lower()
            if core in e.fix and not e.fix[core]:   # fixed to nothing: a split word ("Next" ".js") shows once
                continue
            if core in e.fix:   # caption correction from the edit file, punctuation kept
                text = re.sub(re.escape(re.sub(r"[^\w'-]", "", text)), e.fix[core], text, count=1)
            if not words or re.search(r"[.?!]$", words[-1].text):   # a sentence starts: capital letter
                text = text[:1].upper() + text[1:]
            text = (by_hand or {}).get(round(w["s"], 3), text)
            if not text:
                continue
            words.append(speech.Word(text, a, max(a + 0.08, b), round(w["s"], 3)))
            lines.append(p.line)
        nxt = pieces[k + 1] if k + 1 < len(pieces) else None
        joined = nxt is not None and (nxt.line == p.line or e.lines[nxt.line].join)
        if words and not joined and not re.search(r"[.?!]$", words[-1].text):
            words[-1].text = re.sub(r"[,;:]+$", "", words[-1].text) + "."   # a line that ends mid-sentence ends here
    return words, lines


def plan_graphics(e: editmod.Edit, pieces: list[Piece], words: list[speech.Word], word_lines: list[int]):
    """Each line's graphic with its timing: it covers `span` lines, up to the next line with its own."""
    starts = [min(p.t0 for p in pieces if p.line == i) for i in range(len(e.lines))]
    ends = [max(p.t1 for p in pieces if p.line == i) for i in range(len(e.lines))]
    gs = []
    for i, ln in enumerate(e.lines):
        if ln.graphic is None:
            continue
        kind, spec, at = ln.graphic
        last = i
        for j in range(i + 1, min(len(e.lines), i + int(spec.get("span", 1)))):
            if e.lines[j].graphic is not None:
                break
            last = j
        g = graphics.Graphic(kind, spec, at, i, base=ln.number)
        said = [(graphics.core(w.text), w.start) for w, li in zip(words, word_lines) if i <= li <= last]
        graphics.schedule(g, starts[i], ends[last], said)
        gs.append(g)
    return gs, starts


class Split:
    """layout: split. The screen in a rounded window that eases to each line's zoom, the face below."""

    def __init__(self, e: editmod.Edit, sproxy: Path, pieces: list[Piece], look: face.Look):
        st = e.style
        self.e, self.sproxy, self.look = e, sproxy, look
        self.top_crop = float(st.get("top_crop", 0.0))
        self.sw, self.sh = media.size(sproxy)
        win_h, win_w = round(WIN_W * self.sh / self.sw), WIN_W
        if win_h > WIN_BAND[1] - WIN_BAND[0]:             # a tall screen recording: fit the height
            win_h = WIN_BAND[1] - WIN_BAND[0]
            win_w = round(win_h * self.sw / self.sh)
        win_y = WIN_BAND[0] + (WIN_BAND[1] - WIN_BAND[0] - win_h) // 2
        self.card = st.get("theme") == "editorial"
        self.win = screen.Window(W, H, (W - win_w) // 2, win_y, win_w, win_h, 28, st["background"], st["base"],
                                 cards=[FACE_CARD] if self.card else ())
        self.blurs = [(r["rect"], float(r.get("from", 0)), float(r.get("to", 1e9))) for r in e.privacy]
        self.fade = np.linspace(0.55, 0, 90, dtype=np.float32)[:, None, None]
        self.targets = []
        for i, ln in enumerate(e.lines):   # the zoom target per line
            if ln.view not in ("", "split"):   # multicam: this line doesn't show the screen
                self.targets.append([0.5, 0.5, 1.0])
                continue
            if ln.zoom == "full":
                z = [0.5, 1.0, 1 / (1 - self.top_crop)] if self.top_crop else [0.5, 0.5, 1.0]
            elif ln.zoom == "auto":
                ps = [p for p in pieces if p.line == i]
                z = screen.auto_zoom(sproxy, ps[0].screen_in, ps[-1].screen_in + (ps[-1].b - ps[-1].a),
                                     top_crop=self.top_crop)
            else:
                z = [float(v) for v in ln.zoom]
            self.targets.append(z)
        self.cam, self.cur_line, self.line_t0, self.line_start_cam = None, -1, 0.0, None

    def start(self, p: Piece, n: int) -> None:
        if p.line != self.cur_line:
            self.cur_line = p.line
            self.line_start_cam = (tuple(self.targets[p.line]) if self.cam is None or self.e.lines[p.line].cut
                                   else self.cam)
            self.line_t0 = p.t0
        self.p, self.target = p, tuple(self.targets[p.line])
        self.frames = media.frames(self.sproxy, p.screen_in, n, self.sw, self.sh)

    def draw(self, k: int, tt: float, ff: np.ndarray | None, cam_at: tuple, fill: float) -> tuple[np.ndarray, int, float]:
        sf = next(self.frames)
        e_k = screen.ease((tt - self.line_t0) / 0.6)
        self.cam = tuple(a0 + (b0 - a0) * e_k for a0, b0 in zip(self.line_start_cam, self.target))
        canvas = self.win.bg.copy()
        if sf is not None:
            s_t = self.p.screen_in + k / FPS
            rects = [r for r, a, b in self.blurs if a <= s_t <= b]
            if rects:
                sf = screen.blur(sf, rects)
            self.win.draw(canvas, screen.view(sf, *self.cam, self.win.w, self.win.h, self.top_crop))
        if ff is not None and self.card:
            x, y, w, h = FACE_CARD
            screen.put_card(canvas, self.look.panel(ff, cam_at, w, h, fill), x, y, 28)
        elif ff is not None:
            fpanel = self.look.panel(ff, cam_at, W, H - FACE_TOP, fill).astype(np.float32)
            fpanel[:90] *= 1 - self.fade
            canvas[FACE_TOP:] = fpanel.astype(np.uint8)
        return canvas, CAPTION_Y, 1.0


class Talk:
    """layout: talk, adapted to the frame loop (talk.Talk does the drawing)."""

    def __init__(self, layout: talk.Talk):
        self.layout = layout

    def start(self, p: Piece, n: int) -> None:
        pass

    def draw(self, k: int, tt: float, ff: np.ndarray | None, cam_at: tuple, fill: float) -> tuple[np.ndarray, int, float]:
        return self.layout.draw(tt, ff, cam_at, fill)


def render(edit_path: Path, out: Path, model: str = "large-v3-turbo", preview: bool = False,
           changes_path: Path | None = None) -> Path:
    e = editmod.load(edit_path)
    ch = changes.load(changes_path) if changes_path else None
    st = e.style
    work = workdir(edit_path)
    fproxy, fwav, tr = prepare(e.face, work, model, e.language)
    words_all = tr["words"]
    sproxy = media.make_proxy(e.screen, work / "screen.mp4") if e.screen else None
    offset = resolve_offset(e, fwav, work) if sproxy else speech.Offsets([(0.0, 0.0)])
    durations = {"screen": media.duration(sproxy) if sproxy else 0.0}
    durations.update({name: media.duration(a["file"]) for name, a in e.angles.items() if a.get("clip")})

    pieces = cut(e, fwav, words_all, offset, durations)
    made_on = changes.edit_id(edit_path, pieces, FPS)
    av = resolve_av_offset(e, pieces, work)   # the picture is taken that much earlier than the sound
    old_lines = e.lines
    if ch:
        if ch.id != made_on:
            raise SystemExit(f"{changes_path.name} was made on another version of {edit_path.name}: the file or its cuts "
                             "are different now. Render it again without --changes and make the changes on that video")
        if ch.graphics and e.layout == "split":
            raise SystemExit("layout: split has no graphics")
        for i, ln in enumerate(e.lines):      # what is cut away must not change the zoom of what stays
            if ln.zoom == "auto" and ln.view in ("", "split") and sproxy and e.layout != "talk":
                ps = [p for p in pieces if p.line == i]
                ln.zoom = screen.auto_zoom(sproxy, ps[0].screen_in, ps[-1].screen_in + (ps[-1].b - ps[-1].a),
                                           top_crop=float(st.get("top_crop", 0.0)))
        e.lines, pieces = changes.cut(e, pieces, ch, FPS)
        e.hook = ch.hook
        print(f"· with {changes_path.name}")
    total = pieces[-1].t1
    print(f"· {e.layout} layout: {len(e.lines)} lines -> {len(pieces)} pieces, {total:.1f} s")
    words, word_lines = caption_words(e, pieces, words_all, ch.words if ch else None)
    pages = captions.paginate(words, int(st["caption_words"]), int(st["caption_chars"]))
    (work / "words.json").write_text(json.dumps([{"t": w.text, "s": round(w.start, 2), "e": round(w.end, 2)}
                                                  for w in words], ensure_ascii=False))

    accent = tuple(int(st["accent"].lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    cam_track = face.Smooth(face.track(fproxy, work / "face_track.json"))
    fg = st["face_grade"]
    look = face.Look(face.grade_lut(face.white_balance(fproxy, cam_track, float(st["white_balance"])),
                                    float(fg["brightness"]), float(fg["warmth"])), float(fg["eyes"]))
    speed = float(st.get("speed", 1.0))
    cues: list[tuple[float, str]] = []
    gs, angles = [], {}
    def planned():
        if not ch:
            return plan_graphics(e, pieces, words, word_lines)
        return (changes.plan(e, old_lines, pieces, words, ch, FPS),
                [min(p.t0 for p in pieces if p.line == i) for i in range(len(e.lines))])
    if e.layout == "talk":
        gs, starts = planned()
        layout = talk.Talk(gs, starts, [ln.cut for ln in e.lines], st, look, accent, tr.get("language") or "en")
        cues = [c for g in gs for c in graphics.cues(g)] + [(t, "whoosh") for t in layout.moves()]
        frame_layout = Talk(layout)
        (work / "graphics.json").write_text(json.dumps(
            [{"line": g.line + 1, "kind": g.kind, "at": g.at, "t0": round(g.t0, 2), "t1": round(g.t1, 2),
              "beats": [round(b, 2) for b in g.beats]} for g in gs]))
        print(f"  {len(gs)} graphics")
    elif e.layout == "multicam":
        angles = {name: multicam.Angle(name, spec, work, fwav) for name, spec in e.angles.items()}
        gs, starts = planned()
        tk = talk.Talk(gs, starts, [ln.cut for ln in e.lines], st, look, accent, tr.get("language") or "en")
        cues = [c for g in gs for c in graphics.cues(g)] + [(t, "whoosh") for t in tk.moves()]
        sp = Split(e, sproxy, pieces, look) if sproxy else None
        win = sp.win if sp else screen.Window(W, H, (W - WIN_W) // 2, WIN_BAND[0], WIN_W, round(WIN_W * 9 / 16), 28,
                                              st["background"], st["base"],
                                              cards=[FACE_CARD] if st.get("theme") == "editorial" else ())
        frame_layout = multicam.Multi(e, sp, tk.draw, angles, look, win, FACE_CARD if st.get("theme") == "editorial" else None)
        views = {}
        for ln in e.lines:
            views[ln.view] = views.get(ln.view, 0) + 1
        for i in range(1, len(e.lines)):   # a soft swish as the picture changes view
            if e.lines[i].view != e.lines[i - 1].view:
                cues.append((max(0.0, starts[i] - 0.06), "swish"))
        print("  views: " + ", ".join(f"{v} x{n}" for v, n in views.items()) + (f", {len(gs)} graphics" if gs else ""))
    else:
        frame_layout = Split(e, sproxy, pieces, look)
        (work / "zoom.json").write_text(json.dumps(frame_layout.targets))

    # sound
    print("· sound")
    voice = audio.cut_voice(e.face, [(p.a, p.a + (p.t1 - p.t0), p.soft_end) for p in pieces], work / "voice.wav")
    cleaned = (audio.isolate(voice, work / "voice_isolated.mp3") if st["voice"] == "isolate" else
               audio.denoise(voice, work / "voice_denoised.wav", float(st["denoise_db"])) if st["voice"] == "denoise"
               else None)
    mix = work / "mix.wav"
    levels = audio.master(voice, mix, e.music, float(st["music_lufs"]), cleaned, bool(st.get("sfx", True)),
                          chain="clean" if st["voice"] == "clean" else "light", speed=speed,
                          music_start=float(st["music_start"]), duck_db=float(st["music_duck_db"]),
                          mid_cut_db=float(st["music_mid_cut_db"]), cues=[(t / speed, kind) for t, kind in cues],
                          sfx_pack=(e.root / str(st["sfx_pack"])) if st.get("sfx_pack") else None)
    if "bed_lufs" in levels:
        print(f"  voice {levels['voice_lufs']:.1f} LUFS, music bed {levels['bed_lufs']:.1f} LUFS "
              f"({levels['voice_lufs'] - levels['bed_lufs']:.0f} dB under the voice)")

    # picture
    print("· picture")
    fw, fh = media.size(fproxy)
    fill = float(st["face_fill"])
    # punch-ins: the face steps in a little on key words, at most every 2.2 s, so a jump cut reads as a beat
    punches, last = [], -1e9
    if st.get("punch"):
        for pg in pages:
            if pg.start - last >= 2.2:
                punches.append(pg.start)
                last = pg.start
    def punch_at(t: float) -> float:
        n = sum(1 for x in punches if x <= t)
        return 1.10 if n % 2 else 1.0
    accent_bgr = accent[::-1]
    theme = st.get("theme", "classic")
    cap_accent = accent
    if st.get("caption_accent"):
        cap_accent = tuple(int(str(st["caption_accent"]).lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    hook = captions.sticker(e.hook, look=theme) if e.hook else None

    venc = media.video_encoder("preview" if preview else "final")
    # speed: the frames go in a touch faster and come out at 30 fps, matching the sped-up mix (one encode)
    enc = subprocess.Popen([media.ffmpeg(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                            "-s", f"{W}x{H}", "-r", f"{FPS * speed:.4f}", "-i", "-", "-i", str(mix),
                            "-map", "0:v", "-map", "1:a", "-vf", f"fps={FPS}",
                            *venc, "-pix_fmt", "yuv420p", *media.BT709, "-af", "apad", "-c:a", "aac", "-b:a", "320k",
                            "-t", f"{total / speed:.3f}", "-movflags", "+faststart", str(out)], stdin=subprocess.PIPE)
    frame_i = 0
    try:
        for p in pieces:
            n = int(round((p.t1 - p.t0) * FPS))
            frame_layout.start(p, n)
            ff_iter = media.frames(fproxy, p.a - av, n, fw, fh)
            zoom = e.lines[p.line].face_zoom
            for k in range(n):
                tt = p.t0 + k / FPS
                canvas, cap_y, cap_a = frame_layout.draw(k, tt, next(ff_iter), cam_track.at(p.a - av + k / FPS),
                                                         fill * zoom * punch_at(tt))
                captions.progress(canvas, (frame_i + 1) / (total * FPS), accent_bgr,
                                  thick=3 if theme == "editorial" else 6)
                if hook is not None:
                    captions.blend(canvas, hook, W // 2, HOOK_Y)
                cap = captions.caption_at(pages, tt, cap_accent, theme)
                if cap is not None and cap_a > 0.01:
                    captions.blend(canvas, cap, W // 2, cap_y, cap_a)
                enc.stdin.write(canvas.tobytes())
                frame_i += 1
    finally:
        enc.stdin.close()
        enc.wait()
    out.with_suffix(".timeline.json").write_text(json.dumps(timeline.build(
        e, pieces, pages, gs, cues, voice, out, speed=speed, av=av, fps=FPS, size=(W, H), angles=angles,
        preview=preview, edit={"file": edit_path.name, "id": made_on, "words": [
            {"take": k, "text": v} for k, v in (ch.words if ch else {}).items()]}), ensure_ascii=False))
    total /= speed
    sheet(out, out.with_suffix(".sheet.jpg"))
    print(f"✓ {out}  ({total:.1f} s, {len(words)} words, {audio.loudness(out):.1f} LUFS)")
    print(f"  review: {out.with_suffix('.sheet.jpg')} and {work / 'words.json'}")
    return out


def sheet(video: Path, out: Path, every: float = 0.5, cols: int = 10) -> Path:
    """Contact sheet: one frame every `every` seconds. Read it before you post."""
    n = int(media.duration(video) / every) + 1
    rows = (n + cols - 1) // cols
    media.run([media.ffmpeg(), "-v", "error", "-y", "-i", str(video), "-vf",
               f"fps={1 / every},scale=180:320,tile={cols}x{rows}", "-frames:v", "1", str(out)])
    return out
