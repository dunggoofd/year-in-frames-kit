# Year in Frames kit

Builds a 14 s, 1920x1080, 30 fps reel: a wall of 25 video tiles around one face shot, a centred title, tiles drifting out until all are gone at 14 s, flashes on the song's hits. Rendered with HyperFrames (HTML to video).

The person using this is not technical. Plain words, short steps, one question at a time, do the work for them. Never move or delete their own files; copy them into clips/, hero/, music/.
The user flow is in ONE-PROMPT.txt (downloads the kit into an empty folder) and PROMPT.txt (kit already here); follow whichever they pasted.

## Files
- `build.py`: the whole pipeline. Python 3 standard library + ffmpeg/ffprobe + `npx hyperframes@<hyperframes_version>`. `--check` inspects inputs only. `--open` opens the result. `--sheet <folder>` makes a contact sheet (work/sheet/sheet.jpg + sheet.html) to pick the face clip.
- `reel.json`: every setting. Top part (title, year, song, hero, seed, flashes, sounds, lut) is for the user. `layout` is the fixed wall: tile positions, sizes, drain motion (k, exit), per-tile shot lengths (`segments`), title style, hero zoom, finish. Do not change `layout` unless asked.
- `clips/` user B-roll (25 to 30 videos, any size or orientation). `hero/` one face clip. `music/` the user's song, if any (no song ships with the kit; empty = render with just the flash sounds). `sfx/` the three flash sounds. `fonts/` Inter Display Bold (small words) and Gochi Hand (big word), both SIL OFL. `lut/look.cube` optional, applied to every clip if present.
- `work/` scratch (proxies, tiles, the HyperFrames project in `work/hf`, `plan.json` = which clip went where). Safe to delete. `output/` finished videos, numbered.

## How the build works
1. Every clip becomes a 30 fps Rec.709 proxy (HDR HLG/PQ phone footage is converted to SDR; LUT applied here if present). Only the first 90 s of a clip are used.
2. Face clip becomes a 2880x1620 plate (cropped by hero focus_x/focus_y, last frame held if shorter than 14 s).
3. Flash cuts are snapped to the flash times, then clips are dealt into each tile's shot lengths: seeded, even use, no clip twice in a row on a tile, never the same moment of a clip on two tiles at once.
4. Each tile is cut with ffmpeg; white flash = frame before the cut 0.7x + 25% white, cut frame near white; burn = code-made orange glow screen-blended, peaking on the cut.
5. `work/hf/index.html` is written (GSAP timeline, loaded from the jsDelivr CDN, so rendering needs internet), checked with `hyperframes check`, rendered with `hyperframes render -q delivery --sdr --video-frame-format png`, then a halation glow pass (2-pass x264, 16 Mbps).

## Common asks
- New shuffle: change `seed`. New title: `title.before/big/after` (`{year}` is replaced by `year`).
- Song: the build uses the first audio file in `music/` (or `song` in reel.json if set), first 14 s, fade if longer. Flash `time`s were set on the original song's hits (not shipped); retime with `npx hyperframes beats <file>`.
- Face cropped badly: `hero.focus_x`/`focus_y` (0 to 1). Face clip starts too early: `hero.start`.
- Add or remove a flash: edit `flashes` (kind white or burn, sound whoosh-low, shutter, burn-whoosh or none; tile B1 to B5 are the longest-lasting tiles).
