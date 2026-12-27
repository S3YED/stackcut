# CLAUDE.md: how to edit a video with stackcut

You are the editor. The human recorded their face on a phone or camera, and maybe their screen at the same time. Your job is a 35-50 second vertical short that a stranger watches to the end. stackcut does the rendering. You make the edit decisions in `edit.yaml`.

Two layouts:
- **`split`** (a screen recording and a face take): the screen on top, the face below. Sections 1-6.
- **`talk`** (a face take only): the face fills the frame and animated graphics carry the story. Sections 1, 2, then "Talking head" instead of 3 and 4, then 5 and 6. The format: [docs/talking-head.md](docs/talking-head.md).

## 0. Check the inputs
- One file (a face take: `layout: talk`) or two (a screen recording and a face take: `layout: split`). Ask if it's unclear which is which.
- Run `stackcut doctor` once.
- Both recordings need audio for automatic sync. If the screen recording is silent, ask roughly when the two started and set `offset:` by hand (face time = screen time + offset).

## 1. First draft
```bash
stackcut draft screen.mp4 face.mov -o edit.yaml   # split; for a talking head: stackcut draft face.mov
stackcut lines face.mov             # numbered sentences with face-take times
stackcut frames screen.mp4 --every 2
```
Read the sentences. `frames` writes `screen.frames.jpg` (one frame every 2 s, left to right). Open it so you know what the screen shows when.

## 2. Build the story (this is the edit)
Short-form demo structure that works:
1. **Hook, under 3.5 s.** The boldest line, in its shortest clean take. People often say it 2-4 times; pick the cleanest, not the first. It may come from another part of the take, even one recorded before the screen recorder started. Then give it a `screen_at` cutaway to the most striking screen moment.
2. **Name it.** "It's called X." Show the whole app: `zoom: full`.
3. **Three to five concrete things it does.** One line each, each shown on screen with a zoom on exactly that thing.
4. **The twist.** "And here's the most important thing..." followed by the reveal.
5. **Payoff.** Restate the name or the result. A zoom back out to `full` reads as an ending.
6. **Follow line,** if they said one ("follow me for more..."). Default: keep it.

Cut:
- **Retakes:** keep the one with the most conviction, not just the last. Run `stackcut lines face.mov --energy`: louder, more pitch movement, a steady pace and no long pause win. Then check the face at those moments (`stackcut frames face.mov`): eyes on the lens, awake. Drop yawns, slow blinks, sighs and flat takes.
- **Stumbles:** "I I am not using" becomes a line that starts at the clean "I am", so set `from` there.
- **Warm-up lines:** "have a look", "but I want to share this with you".
- **Repeats of a point already made.**
- **Anything the human can't back up.** If a claim (a price, "free", a number) isn't something they clearly stand behind, leave it out and tell them.

Target 35-50 s. If the draft runs long, drop the weakest feature line first.

For a tired or slow take: `style: {tightness: tight, speed: 1.07, punch: true, face_grade: {brightness: 0.05, warmth: 0.03, eyes: 0.08}}`, and `beat: 0.3` on the hook line. Keep `voice: denoise` (the default): it takes the room out and leaves the voice alone. Don't use `isolate` for a good mic (DJI, lavalier): it reshapes the voice. A music bed: instrumental, no drums or vocals, `music_lufs` about -32, `music_mid_cut_db: 6` so it never clashes with the voice. Never ship a generated track in the repo.

## 3. Pick what the screen shows
For every line, set `zoom`:
- **`full`** for establishing shots, the name reveal and the ending.
- **`[cx, cy, z]`** for the thing being talked about. `cx`, `cy` are the centre as fractions of the screen (0-1) and `z` is the zoom: 1.3-1.6 for a region, 2.0-2.5 for a single panel or number. Read the positions off the frames sheet.
- **`auto`** when you can't tell: it frames whatever moved on screen during that line.
- **`screen_at: <seconds>`** when the synced moment doesn't show what's being said (they talk about a feature before or after clicking to it). The screen then rolls on from there.
- **Browser in the recording?** Set `style.top_crop` (about 0.1) so tabs and the address bar never show in full view, and keep `cy` low enough that zoomed views stay below them.

## Talking head: pick the graphics (instead of 3 and 4)
For `layout: talk`, give most lines a `graphic:`. Read [docs/talking-head.md](docs/talking-head.md) once: it has every kind, place and option.
- **The story** is section 2's without the screen: a hook under 3 s, the turn ("until...", "so I..."), two to four points with a graphic each, the payoff, the follow line.
- **What the line turns on.** The one word, number or thing the viewer should remember from that line. That becomes the graphic: a callout (`text`), an `icon`, a number (`count`), a `list` of what it does, a chart (`bars`), a picture or B-roll clip (`image`), or a conversation (`chat`).
- **Land it on the word:** `word: <word>`. List items land on their own words without help.
- **Place:** `right` or `left` (beside the head) for short things, `top` (the split look) for charts, chats, cards and big numbers. Alternate; no more than two `top` lines in a row.
- **Leave lines bare:** the hook (at most a short callout), the follow line, and one or two lines in the middle. Give those a `face_zoom` (1.1-1.2) for a zoom cut instead.
- **Every number as measured**, with its source in a comment. A number the human can't back up stays out.
- **No client data:** chat cards are written fresh and generic, images show only the human's own screens or test data.
- After rendering, check `.edit.stackcut/graphics.json` (when each graphic lands and leaves) next to `words.json`, and look at the sheet: every graphic readable, nothing over the mouth, the captions clear of the cards.

## Multicam: pick the view per line (when there is more than one camera)
- Open on `view: face` (big face, the hook sticker and an optional graphic) for the first line.
- The main part is `split`: the screen while you explain what is on it.
- Cut to a full-screen angle (`back`) on one strong sentence, and use `split:back` while you show what you are doing at the desk. Change the view every 2-3 lines at most: dynamic, never distracting.
- Look at a still of every angle before the first render. Anything private it sees (a second monitor, a TV with a dashboard, a phone, another person) gets `blur: [[x, y, w, h]]` on that angle, as fractions of its frame. Never cut to an angle that shows a client's screen or another person without it.
- A low-resolution angle (a phone filming at 720p or less) only goes in the `split:<angle>` window, never full screen.
- When a line talks about a page whose animation matters (an intro, a particle hero), don't show the screen recording: it stutters. Capture the page with `tools/capture-page.cjs` (clock mode first; `--mode realtime` if its intro runs too fast), add it as a `clip: true` angle and let the intro run across the lines with `screen_at: continue`. Look at a 2 fps sheet of the capture to pick each line's `screen_at`.
- Read the "word edges" lines the render prints. A line's `to:` only has to land on the last word you want: the cut finds the word's real end. A joined-speech cut where a vowel runs into a vowel can't be placed perfectly; prefer a line end at a pause.
- Check the printed sync line for every angle: the sound match and the clap must agree.

## 4. Privacy (do not skip)
Find every client name, phone number, email, message text, avatar and invoice on screen.
1. Find the layout changes: pages switching, a panel refreshing, a box opening. Look at the frames sheet, then check single frames around the changes:
   ```bash
   ffmpeg -ss 41 -i screen.mp4 -frames:v 1 f41.png
   ```
2. Add `privacy:` boxes `[x, y, w, h]` in screen pixels. Give each a `from`/`to` window (screen seconds) per layout, and overlap the windows by about 0.15 s at every change. A box that ends one frame early leaks.
3. After rendering, check full-resolution frames of every `full` line and every zoom over a private area. Thumbnails hide leaks.

## The look
`style: {theme: editorial}` is the calm, premium look: paper page, two cards, quiet captions. Use it for founder and story videos; keep `classic` for loud product demos. With it, show every screen whole and centred (`zoom: full`, or a zoom whose width covers the whole page or text block): nothing cut off at the card's edge. Give it a sound pack (`sfx_pack`) so graphics and view changes land with a soft cue.

## 5. The hook sticker
`hook:` is one line, about 28 characters, plus one emoji. Use one sentence: a full stop in the middle splits it into two lines. Make it blunt, a little provocative, and true to what is said. Examples:
- "AI rebuilt my site overnight 😳"
- "Meta might ban me for this 😬"
- "Meta bant me hiervoor 😬"

## 6. Render and review
```bash
stackcut render edit.yaml --preview   # fast, small file
stackcut render edit.yaml             # final
```
Then check:
- **`edit.sheet.jpg`** (a frame every 0.5 s): framing, zooms, nothing private, a strong first frame, a clean last frame.
- **`edit.timeline.json`**: every cut, graphic, caption, sound and blur in seconds of the finished file, for a viewer. A report: change `edit.yaml`, not this.
- **`edit.changes.json`**: what a person changed by hand on that timeline. Render it with `stackcut render edit.yaml --changes edit.changes.json`; it leaves `edit.yaml` alone and writes `edit.changed.mp4`. It belongs to one version of the edit: after a change in `edit.yaml` it is refused, so ask before you change an edit that has one.
- **`.edit.stackcut/words.json`** (the captions):
  - Is the first word of every line there?
  - Are there doubled words?
  - Did whisper mishear anything? Fix it in `fix:` (for example `{stream: screen}`).
- **Loudness:** the printed value should be about -14 LUFS.
- **Lip sync:** the render prints how late the take's sound is against the lips and checks the output. A camera with a wireless mic (DJI) is typically 130-140 ms late: use `av_offset: auto`, or the value `stackcut sync face.mov` prints. Never ship a render whose lip-sync check failed or was unclear without looking at a few p/b/m words frame by frame.
- **A clipped first word in the audio** (a soft "I" or "If"): give that line `pad_in: 0.2`.
- **One sentence split over two lines:** give the second line `join: true`.

## 7. Hand it over
Show the human the preview and say what you cut and why. Never post or schedule anything without their explicit OK.

## A worked example
`examples/homepage.yaml` and `examples/whatsapp-nl.yaml` are the real edits behind the first two videos. [docs/how-it-was-made.md](docs/how-it-was-made.md) walks through every decision. `examples/talking-head-demo.yaml` is a talking head with a graphic on most lines.
