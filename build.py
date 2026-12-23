#!/usr/bin/env python3
"""Year in Frames: builds the 14 s wall reel from clips/, hero/ and reel.json.

  python3 build.py --check                 look at your clips and say what is missing
  python3 build.py --before "my" --big "2026" --after "in frames"
  python3 build.py --open                  build, then open the finished video
  python3 build.py --sheet ~/Movies/2026   contact sheet of a folder of clips (to pick the face clip)

Needs: Python 3.8+, ffmpeg + ffprobe, Node.js (for npx hyperframes). Nothing else.
"""
import argparse, hashlib, json, math, os, random, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "work"
HF = WORK / "hf"
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".aif", ".aiff", ".ogg"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mts", ".m2ts", ".webm", ".3gp", ".mxf"}
MIN_CLIP = 1.2
MAX_SRC = 90  # only the first 90 s of a long clip are used
TAIL = ("scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
        "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv")
TAGS = ["-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]


def say(*a):
    print(*a, flush=True)


def run(cmd, **kw):
    r = subprocess.run(cmd, **kw)
    if r.returncode != 0:
        sys.exit(f"\nThis step failed:\n  {' '.join(str(c) for c in cmd)[:600]}")
    return r


def need(tool):
    p = shutil.which(tool)
    if not p:
        sys.exit(f"{tool} is not installed (or not on PATH). See PROMPT.txt: Claude can install it for you.")
    return p


def probe(path):
    out = subprocess.run([need("ffprobe"), "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type,width,height,color_transfer,side_data_list:stream_tags=rotate",
                          "-of", "json", str(path)], capture_output=True, text=True)
    if out.returncode != 0:
        return None
    d = json.loads(out.stdout or "{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
    if not v or "duration" not in d.get("format", {}):
        return None
    w, h = v.get("width", 0), v.get("height", 0)
    rot = int(float(v.get("tags", {}).get("rotate", 0) or 0))
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    if abs(rot) % 180 == 90:
        w, h = h, w
    trc = v.get("color_transfer", "")
    hdr = "hlg" if trc == "arib-std-b67" else "pq" if trc == "smpte2084" else ""
    return dict(dur=float(d["format"]["duration"]), w=w, h=h, hdr=hdr,
                audio=any(s.get("codec_type") == "audio" for s in d.get("streams", [])))


def videos(folder):
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT and not p.name.startswith("."))


# ---------- colour: HDR phone clips -> SDR Rec.709, optional LUT ----------
HLG_LIN = "if(lte(val/maxval,0.5),pow(val/maxval,2)/3,(exp((val/maxval-0.55991073)/0.17883277)+0.28466892)/12)*maxval"
PQ_LIN = ("pow(max(pow(val/maxval,1/78.84375)-0.8359375,0)/(18.8515625-18.6875*pow(val/maxval,1/78.84375)),1/0.1593017578125)"
          "*10*maxval")  # nits/1000
M2020_709 = "rr=1.6605:rg=-0.5876:rb=-0.0728:gr=-0.1246:gg=1.1329:gb=-0.0083:br=-0.0182:bg=-0.1006:bb=1.1187"


def to_sdr(gain):
    x = f"(val/maxval*{gain})"
    y = f"if(lt({x},0.6),{x},0.6+0.4*(1-exp(-({x}-0.6)/0.4)))"
    return f"if(lt({y},0.018),4.5*{y},1.099*pow({y},0.45)-0.099)*maxval"


def colour_chain(info, lut):
    """Filters that bring one clip to Rec.709 SDR full-range RGB-free yuv, before scaling."""
    f = []
    if info["hdr"] == "hlg":
        f += ["scale=in_color_matrix=bt2020:in_range=tv:out_range=pc", "format=rgb48le", f"lutrgb=r='{HLG_LIN}':g='{HLG_LIN}':b='{HLG_LIN}'",
              f"colorchannelmixer={M2020_709}", f"lutrgb=r='{to_sdr(2.83)}':g='{to_sdr(2.83)}':b='{to_sdr(2.83)}'"]
    elif info["hdr"] == "pq":
        f += ["scale=in_color_matrix=bt2020:in_range=tv:out_range=pc", "format=rgb48le", f"lutrgb=r='{PQ_LIN}':g='{PQ_LIN}':b='{PQ_LIN}'",
              f"colorchannelmixer={M2020_709}", f"lutrgb=r='{to_sdr(3.69)}':g='{to_sdr(3.69)}':b='{to_sdr(3.69)}'"]
    if lut:
        if not f:
            f += ["scale=in_color_matrix=bt709:out_range=pc", "format=rgb48le"]
        f.append("lut3d=file=look.cube:interp=tetrahedral")
    return f


def fingerprint(path, extra):
    st = path.stat()
    return hashlib.sha1(f"{path.name}|{st.st_size}|{int(st.st_mtime)}|{extra}".encode()).hexdigest()[:10]


def make_proxy(src, info, lut, dst_dir):
    """One clean 30 fps Rec.709 copy of a clip, short side 720 px: every tile is cut from these."""
    tag = fingerprint(src, f"{lut and fingerprint(lut, '')}|v2")
    dst = dst_dir / f"{src.stem[:40]}-{tag}.mp4"
    if dst.exists():
        return dst
    short = "scale=-2:720" if info["w"] >= info["h"] else "scale=720:-2"
    chain = colour_chain(info, lut) + [f"{short}:flags=lanczos", "fps=30", TAIL]
    tmp = dst.with_suffix(".part.mp4")
    run([need("ffmpeg"), "-v", "error", "-y", "-i", str(src), "-t", str(MAX_SRC), "-vf", ",".join(chain), "-an", "-c:v", "libx264",
         "-preset", "fast", "-crf", "16", "-g", "15", *TAGS, "-movflags", "+faststart", str(tmp)], cwd=str(WORK))
    tmp.replace(dst)
    return dst


def make_hero(src, info, cfg, lut, size, dur, dst):
    pw, ph = size
    start = float(cfg["hero"].get("start", 0) or 0)
    fx, fy = float(cfg["hero"].get("focus_x", 0.5)), float(cfg["hero"].get("focus_y", 0.5))
    chain = colour_chain(info, lut) + [
        f"scale={pw}:{ph}:force_original_aspect_ratio=increase:flags=lanczos",
        f"crop={pw}:{ph}:(iw-{pw})*{fx:.3f}:(ih-{ph})*{fy:.3f}", "setsar=1", "fps=30",
        f"tpad=stop_mode=clone:stop_duration={dur}", TAIL]
    run([need("ffmpeg"), "-v", "error", "-y", "-ss", str(start), "-i", str(src), "-vf", ",".join(chain), "-t", str(dur), "-an",
         "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-g", "30", *TAGS, "-movflags", "+faststart", str(dst)], cwd=str(WORK))


# ---------- dealing clips into the v6a rhythm ----------
def snap_flashes(tiles, flashes, fps):
    """Move each flash tile's nearest cut onto the flash frame (keeps the tile's total length)."""
    by_id = {t["id"]: t for t in tiles}
    out = []
    for fl in flashes:
        f = int(round(float(fl["time"]) * fps))
        tid = fl.get("tile")
        if tid not in by_id:
            alive = [t for t in tiles if t["id"].startswith("B") and t["life"] > f / fps + 0.5] or tiles
            tid = min(alive, key=lambda t: min(abs(c - f / fps) for c in cuts(t["segments"])))["id"]
        t = by_id[tid]
        seg = t["segments"]
        cs = cuts(seg)
        i = min(range(len(cs)), key=lambda j: abs(cs[j] - f / fps))
        new = f / fps
        lo = (cs[i - 1] if i else 0.0) + 0.2
        hi = (cs[i + 1] if i + 1 < len(cs) else t["life"]) - 0.2
        if not lo <= new <= hi:
            say(f"  note: flash at {fl['time']} s is too far from any cut on tile {tid}; it lands at {cs[i]:.2f} s instead")
            new = cs[i]
            f = int(round(new * fps))
        delta = new - cs[i]
        seg[i] = round(seg[i] + delta, 4)
        seg[i + 1] = round(seg[i + 1] - delta, 4)
        out.append(dict(fl, tile=tid, frame=f))
    return out


def cuts(seg):
    a, c = 0.0, []
    for d in seg[:-1]:
        a += d
        c.append(round(a, 4))
    return c


def deal(tiles, clips, seed):
    """Give every tile segment a clip and an in point. Even use, seeded, never the same clip twice in a row on a tile,
    and never the same moment of a clip on two tiles at once."""
    rng = random.Random(seed)
    longest = max(c["dur"] for c in clips) - 0.2
    spans = []
    for t in tiles:
        a, new = 0.0, []
        for d in t["segments"]:
            n = max(1, math.ceil(d / longest - 1e-9))
            fr = int(round(d * 30))
            parts = [(fr * (j + 1)) // n - (fr * j) // n for j in range(n)]
            for pf in parts:
                new.append(round(pf / 30, 4))
                spans.append(dict(tile=t["id"], a=round(a, 4), d=round(pf / 30, 4)))
                a += pf / 30
        if len(new) != len(t["segments"]):
            say(f"  note: tile {t['id']} wants a {max(t['segments']):.1f} s shot; your longest clip is {longest:.1f} s, so it is split")
        t["segments"] = new
    uses = {c["name"]: 0 for c in clips}
    offs = {c["name"]: [] for c in clips}
    last = {}
    placed = []
    order = list(clips)
    rng.shuffle(order)

    def clash(name, a, d, off):
        for p in placed:
            if p["clip"] == name and p["a"] < a + d and a < p["a"] + p["d"] and abs((off - a) - (p["off"] - p["a"])) < 0.6:
                return True
        return False

    def busy(name, a, d):
        return any(p["clip"] == name and p["a"] < a + d - 1e-6 and a < p["a"] + p["d"] - 1e-6 for p in placed)

    for s in sorted(spans, key=lambda z: (z["a"], -z["d"])):
        fit = [c for c in order if c["dur"] - 0.2 >= s["d"] and c["name"] != last.get(s["tile"])]
        fit = fit or [c for c in order if c["dur"] - 0.2 >= s["d"]]
        free = [c for c in fit if not busy(c["name"], s["a"], s["d"])]
        pick, off = None, None
        for c in sorted(free or fit, key=lambda c: (uses[c["name"]], order.index(c))):
            lo, hi = 0.1, c["dur"] - 0.1 - s["d"]
            cands = [rng.uniform(lo, hi) for _ in range(12)] if hi > lo else [lo]
            cands = [o for o in cands if not clash(c["name"], s["a"], s["d"], o)]
            if cands:
                prev = offs[c["name"]]
                off = max(cands, key=lambda o: min([abs(o - q) for q in prev] or [99]))
                pick = c
                break
        if pick is None:
            pick = (free or fit)[0]
            off = 0.1
        uses[pick["name"]] += 1
        offs[pick["name"]].append(off)
        last[s["tile"]] = pick["name"]
        placed.append(dict(s, clip=pick["name"], off=round(off, 3)))
    plan = {t["id"]: [p for p in sorted(placed, key=lambda p: p["a"]) if p["tile"] == t["id"]] for t in tiles}
    return plan, uses


# ---------- tiles with flashes baked in ----------
def burn_expr(burn_frames, colour):
    """Golden light-leak flash, measured off the original reel's burn: half strength 4 frames early (leaking in from
    the right), full strength from the cut frame for 4 frames, gone 8 frames after the cut."""
    env = "0"
    for f in burn_frames:
        e = (f"if(lt(N,{f - 6}),0,if(lt(N,{f - 4}),0.8*(N-{f - 6})/2,if(lt(N,{f}),0.8-0.35*(N-{f - 4})/4,"
             f"if(lte(N,{f + 3}),1,pow(clip(1-(N-{f + 3})/5,0,1),1.3)))))")
        env = f"max({env},{e})"
    s = "(0.3+0.7*pow(X/W,3))"
    i = f"(({env})*({s}+(1-{s})*({env})))"
    r, g, b = (c / 255 for c in colour)
    return f"r='255*{r:.3f}*{i}':g='255*{g:.3f}*{i}':b='255*{b:.3f}*{i}'"


def build_tile(t, segs, proxies, flashes, colour, dst):
    ow, oh = t["video_size"]
    ins, fc = [], []
    for i, p in enumerate(segs):
        ins += ["-ss", f"{p['off']:.3f}", "-t", f"{p['d'] + 0.1:.3f}", "-i", str(proxies[p["clip"]])]
        fc.append(f"[{i}:v]setpts=PTS-STARTPTS,fps=30,trim=end_frame={int(round(p['d'] * 30))},setpts=PTS-STARTPTS,"
                  f"scale={ow}:{oh}:force_original_aspect_ratio=increase,crop={ow}:{oh},setsar=1[s{i}]")
    fc.append("".join(f"[s{i}]" for i in range(len(segs))) + f"concat=n={len(segs)}:v=1:a=0[cat]")
    last = "cat"
    if flashes:
        fc.append(f"[{last}]scale=in_color_matrix=bt709:in_range=tv:out_range=pc,format=gbrp[rgb]")
        last = "rgb"
        burns = [f["frame"] for f in flashes if f["kind"] == "burn"]
        if burns:
            fc.append(f"color=c=black:s={ow}x{oh}:r=30:d={t['life']},format=gbrp,geq={burn_expr(burns, colour)}[bl]")
            fc.append(f"[{last}][bl]blend=all_mode=screen[bu]")
            last = "bu"
        wf = [f["frame"] for f in flashes if f["kind"] == "white"]
        chain = "format=rgb24"
        for f in wf:
            chain += (f",lutrgb=r='0.7*val+63.75':g='0.7*val+63.75':b='0.7*val+63.75':enable='eq(n,{f - 1})'"
                      f",lutrgb=r=250:g=250:b=250:enable='eq(n,{f})'")
        fc.append(f"[{last}]{chain},scale=in_range=pc:out_color_matrix=bt709:out_range=tv,format=yuv420p[fx]")
        last = "fx"
    fc.append(f"[{last}]setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv[v]")
    run([need("ffmpeg"), "-v", "error", "-y", *ins, "-filter_complex", ";".join(fc), "-map", "[v]", "-t", str(t["life"]),
         "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-g", "30", *TAGS, "-an", "-movflags", "+faststart", str(dst)])


# ---------- the HyperFrames composition ----------
def pchip(xs, ys, x):
    n = len(xs)
    h = [xs[i + 1] - xs[i] for i in range(n - 1)]
    d = [(ys[i + 1] - ys[i]) / h[i] for i in range(n - 1)]
    m = [0.0] * n
    m[0], m[-1] = d[0], d[-1]
    for i in range(1, n - 1):
        if d[i - 1] * d[i] <= 0:
            m[i] = 0.0
        else:
            w1, w2 = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
            m[i] = (w1 + w2) / (w1 / d[i - 1] + w2 / d[i])
    for i in range(n - 1):
        if xs[i] <= x <= xs[i + 1]:
            t = (x - xs[i]) / h[i]
            h00, h10, h01, h11 = 2 * t ** 3 - 3 * t ** 2 + 1, t ** 3 - 2 * t ** 2 + t, -2 * t ** 3 + 3 * t ** 2, t ** 3 - t ** 2
            return h00 * ys[i] + h10 * h[i] * m[i] + h01 * ys[i + 1] + h11 * h[i] * m[i + 1]
    return ys[-1]


def r3(v):
    return round(v, 3)


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def write_html(cfg, title, tiles, cues, sounds, music=True):
    L = cfg["layout"]
    W, H, FPS, END = L["canvas"]["width"], L["canvas"]["height"], L["canvas"]["fps"], L["canvas"]["duration"]
    hm, wall, ts = L["hero_motion"], L["wall"], L["title_style"]
    PW, PH = hm["plate_size"]
    PX, PY = hm["zoom_towards"]
    CX, CY = wall["centre"]
    keys = hm["zoom_keys"]
    zoom = lambda t: pchip([k[0] for k in keys], [k[1] for k in keys], min(max(t, 0), keys[-1][0]))
    wall_f = lambda t: zoom(t) ** wall["power"]
    js = [f'tl.set("#platewrap", {{x: 0, y: 0, scale: {r3(H / PH)}}}, 0);', 'tl.set("#wall", {scale: 1}, 0);']
    nfr = int(round(END * FPS))
    for f0 in range(0, nfr, 5):
        f1 = min(nfr, f0 + 5)
        t0, t1 = round(f0 / FPS, 4), round(f1 / FPS, 4)
        z, F = zoom(t1), wall_f(t1)
        js.append(f'tl.to("#platewrap", {{x: {r3(PX * (1 - z))}, y: {r3(PY * (1 - z))}, scale: {round(z * H / PH, 5)}, '
                  f'duration: {round(t1 - t0, 4)}, ease: "none"}}, {t0});')
        js.append(f'tl.to("#wall", {{scale: {round(F, 5)}, duration: {round(t1 - t0, 4)}, ease: "none"}}, {t0});')
        for x in tiles:
            if x["k"] and f0 < (x["exit"] or END) * FPS + 6:
                js.append(f'tl.to("#w{x["id"]}", {{x: {r3((x["cx"] - CX) * x["k"] * (F - 1))}, y: {r3((x["cy"] - CY) * x["k"] * (F - 1))}, '
                          f'duration: {round(t1 - t0, 4)}, ease: "none"}}, {t0});')
    divs = []
    for i, x in enumerate(tiles):
        rad = 18 if x["rounded"] else 0
        divs.append(f'<div id="w{x["id"]}" class="tile" style="left:{x["left"]}px;top:{x["top"]}px;width:{x["width"]}px;height:{x["height"]}px;'
                    f'border-radius:{rad}px;z-index:{2 + i}"><video id="v{x["id"]}" class="clip" src="assets/tile-{x["id"]}.mp4" '
                    f'data-start="0" data-duration="{x["life"]}" data-track-index="{2 + i}" muted playsinline></video></div>')
    audio = []
    for i, (name, t) in enumerate(cues):
        s = sounds[name]
        st = max(0.0, round(t - s["peak"], 3))
        sd = probe_audio_dur(ROOT / s["file"]) or 2.0
        audio.append(f'<audio id="sfx{i}" class="clip" src="assets/sfx/{name}{Path(s["file"]).suffix}" data-start="{st}" '
                     f'data-duration="{round(min(2.0, sd, END - st), 3)}" data-track-index="{41 + i}" data-volume="{s["volume"]}"></audio>')
    music_tag = (f'<audio id="music" class="clip" src="assets/music.wav" data-start="0" data-duration="{END}" data-track-index="40" '
                 f'data-volume="{cfg.get("music_volume", 1.0)}"></audio>')
    doc = f'''<!doctype html>
<html>
<head>
<meta charset="utf-8">
<script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
<style>
@font-face {{ font-family: "TitleFont"; src: url("assets/fonts/{Path(ts["font"]).name}"); font-weight: 700; }}
@font-face {{ font-family: "BigWord"; src: url("assets/fonts/{Path(ts["big_font"]).name}"); }}
html, body {{ margin: 0; background: #000; }}
#root {{ position: relative; width: {W}px; height: {H}px; overflow: hidden; background: #000; }}
#platewrap {{ position: absolute; left: 0; top: 0; width: {PW}px; height: {PH}px; transform-origin: 0 0; }}
#platewrap video {{ position: absolute; left: 0; top: 0; width: {PW}px; height: {PH}px; }}
#wall {{ position: absolute; left: 0; top: 0; width: {W}px; height: {H}px; transform-origin: {CX}px {CY}px; z-index: 5; }}
.tile {{ position: absolute; overflow: hidden; }}
.tile video {{ position: absolute; left: 0; top: 0; width: 100%; height: 100%; object-fit: cover; }}
#title {{ position: absolute; left: 0; top: {ts["centre_y_px"]}px; width: {W}px; transform: translateY(-50%); z-index: 40;
         font-family: "TitleFont", sans-serif; font-weight: 700; font-size: {ts["size_px"]}px;
         letter-spacing: {ts["letter_spacing_em"]}em; color: {ts["colour"]}; text-align: center; white-space: nowrap; }}
#title b {{ font-family: "BigWord", sans-serif; font-weight: 400; font-size: {ts["big_size_px"]}px; letter-spacing: 0;
           vertical-align: {ts["big_vertical_align_em"]}em; margin: 0 {ts["big_margin_em"]}em; line-height: 1; }}
</style>
</head>
<body>
<div id="root" data-composition-id="main" data-start="0" data-duration="{END}" data-width="{W}" data-height="{H}">
<div id="platewrap"><video id="plate0" class="clip" src="assets/hero.mp4" data-start="0" data-duration="{END}" data-track-index="1" muted playsinline></video></div>
<div id="wall" data-layout-allow-overflow>
{chr(10).join(divs)}
</div>
<div id="title" class="clip" data-start="0" data-duration="{END}" data-track-index="30">{title_html(title)}</div>
{chr(10).join(audio)}
{music_tag if music else ""}
</div>
<script>
const tl = gsap.timeline({{ paused: true }});
{chr(10).join(js)}
window.__timelines["main"] = tl;
</script>
</body>
</html>
'''
    (HF / "index.html").write_text(doc, encoding="utf-8")


def title_parts(cfg):
    t, y = cfg["title"], str(cfg["year"])
    return [str(t.get(k, "")).replace("{year}", y).strip() for k in ("before", "big", "after")]


def title_html(parts):
    before, big, after = (esc(p) for p in parts)
    return " ".join(x for x in (before, f"<b>{big}</b>" if big else "", after) if x)


def title_width(parts, ts):
    return (len(parts[0]) + len(parts[2])) * ts["size_px"] * 0.5 + len(parts[1]) * ts["big_size_px"] * 0.42


def finish(src, dst, cfg, title):
    """Halation glow (bright areas bleed a warm haze), title kept out of the glow, 2-pass encode."""
    L = cfg["layout"]
    ts, fin = L["title_style"], L["finish"]
    W = L["canvas"]["width"]
    bw = int(max(540, title_width(title, ts)))
    bx = (W - bw) // 2
    by = ts["centre_y_px"] - 54
    kb = int(fin["video_kbps"])
    fc = ("[0:v]scale=in_color_matrix=bt709:in_range=tv:out_range=pc,format=gbrp,split=2[base][hl];"
          f"[hl]colorlevels=rimin=0.8:gimin=0.8:bimin=0.8,drawbox=x={bx}:y={by}:w={bw}:h=110:color=black:t=fill,gblur=sigma=12,"
          "colorchannelmixer=rr=0.62:rg=0.30:rb=0.08:gr=0.22:gg=0.11:gb=0.03:br=0.04:bg=0.02:bb=0.01[glow];"
          f"[base][glow]blend=all_mode=screen:all_opacity={fin['halation_opacity']},scale=out_color_matrix=bt709:out_range=tv,"
          "format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv[v]")
    plog = str(WORK / "x264pass")
    for p in (1, 2):
        tail = ["-f", "mp4", "-an", os.devnull] if p == 1 else ["-map", "0:a?", "-c:a", "copy", "-movflags", "+faststart", str(dst)]
        run([need("ffmpeg"), "-v", "error", "-y", "-i", str(src), "-filter_complex", fc, "-map", "[v]", "-c:v", "libx264",
             "-preset", "slow", "-b:v", f"{kb}k", "-maxrate", f"{kb * 13 // 10}k", "-bufsize", f"{kb * 2}k", "-pass", str(p),
             "-passlogfile", plog, *TAGS, *tail], cwd=str(WORK))


def npx(ver, *args):
    return [need("npx"), "--yes", f"hyperframes@{ver}", *args]


def open_file(p):
    if sys.platform == "darwin":
        subprocess.run(["open", str(p)])
    elif os.name == "nt":
        os.startfile(str(p))
    else:
        subprocess.run(["xdg-open", str(p)])


# ---------- main ----------
def check(cfg, quiet=False):
    problems, notes = [], []
    clips = []
    for p in videos(ROOT / "clips"):
        i = probe(p)
        if not i:
            notes.append(f"skipped {p.name}: not a video ffmpeg can read")
        elif i["dur"] < MIN_CLIP:
            notes.append(f"skipped {p.name}: only {i['dur']:.1f} s long (needs {MIN_CLIP} s or more)")
        else:
            clips.append(dict(name=p.name, path=p, **i))
    others = [p.name for p in (ROOT / "clips").iterdir() if p.is_file() and p.suffix.lower() not in VIDEO_EXT and not p.name.startswith(".")
              and p.suffix.lower() != ".txt"]
    if others:
        notes.append(f"ignored {len(others)} file(s) that are not videos (photos are not used): {', '.join(others[:5])}")
    if len(clips) < 8:
        problems.append(f"clips/ has {len(clips)} usable video(s). Put in 25 to 30 (at least 8 will run, but it will repeat a lot).")
    elif len(clips) < 25:
        notes.append(f"{len(clips)} clips: it will work, but some clips repeat more often. 25 to 30 is the sweet spot.")
    hf = cfg["hero"].get("file") or ""
    heroes = [ROOT / "hero" / hf] if hf else videos(ROOT / "hero")
    hero = None
    if not heroes or not heroes[0].exists():
        problems.append("hero/ is empty. Put ONE clip of your face in it (14 s or longer).")
    else:
        if len(heroes) > 1:
            notes.append(f"hero/ has {len(heroes)} videos; using {heroes[0].name}. Leave only one in there to be sure.")
        hi = probe(heroes[0])
        if not hi:
            problems.append(f"hero/{heroes[0].name} could not be read as a video.")
        else:
            hero = dict(path=heroes[0], **hi)
            left = hi["dur"] - float(cfg["hero"].get("start", 0) or 0)
            if left < 14:
                notes.append(f"face clip has {left:.1f} s from its start point; the last frame will freeze for {14 - left:.1f} s.")
            if hi["h"] > hi["w"]:
                notes.append("face clip is vertical: it gets cropped to a wide 16:9 band. Set hero focus_y in reel.json if your face is cut off.")
    song = find_song(cfg)
    if cfg.get("song") and not (ROOT / cfg["song"]).exists():
        notes.append(f"song in reel.json not found ({cfg['song']}); looking in music/ instead")
    if song:
        sd = probe_audio_dur(song)
        if sd < 14:
            notes.append(f"song is {sd:.1f} s; the end will be silent.")
        notes.append("the flash times in reel.json were set for the original song's hits: retime them to this song's beats if you want flashes on the beat")
    lut = ROOT / cfg.get("lut", "lut/look.cube")
    lut = lut if lut.exists() else None
    if not quiet:
        say(f"clips: {len(clips)} usable" + (f" ({sum(1 for c in clips if c['hdr'])} HDR, converted to normal colour automatically;"
                                              f" {sum(1 for c in clips if c['h'] > c['w'])} vertical)" if clips else ""))
        if clips:
            say(f"  shortest {min(c['dur'] for c in clips):.1f} s, longest {max(c['dur'] for c in clips):.1f} s")
        say(f"face clip: {hero['path'].name if hero else 'MISSING'}")
        say(f"song: {'music/' + song.name if song else 'none (video gets only the flash sounds; add a trending sound when you post)'}")
        say(f"look (LUT): {'lut/' + lut.name + ' will be applied' if lut else 'none (footage stays as shot)'}")
        for n in notes:
            say("  note:", n)
        for p in problems:
            say("  PROBLEM:", p)
        say("ready to build" if not problems else "not ready yet")
    return clips, hero, lut, problems


def find_song(cfg):
    if cfg.get("song") and (ROOT / cfg["song"]).is_file():
        return ROOT / cfg["song"]
    found = sorted(p for p in (ROOT / "music").iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXT and not p.name.startswith("."))
    return found[0] if found else None


DIGITS = {"0": "01110100011001110101110011000101110", "1": "00100011000010000100001000010001110",
          "2": "01110100010000100010001000100011111", "3": "11110000010000101110000010000111110",
          "4": "00010001100101010010111110001000010", "5": "11111100001111000001000011000101110",
          "6": "00110010001000011110100011000101110", "7": "11111000010001000100010000100001000",
          "8": "01110100011000101110100011000101110", "9": "01110100011000101111000010001001100"}


def number_image(n, path, s=4):
    """White number on a black box as a PPM (no ffmpeg drawtext needed, some ffmpeg builds lack it)."""
    txt = str(n)
    w, h = (len(txt) * 6 + 1) * s, 9 * s
    px = bytearray(w * h * 3)
    for k, ch in enumerate(txt):
        for j, bit in enumerate(DIGITS[ch]):
            if bit == "1":
                x0, y0 = (1 + k * 6 + j % 5) * s, (1 + j // 5) * s
                for y in range(y0, y0 + s):
                    px[(y * w + x0) * 3:(y * w + x0 + s) * 3] = b"\xff" * (3 * s)
    path.write_bytes(b"P6 %d %d 255\n" % (w, h) + bytes(px))


def contact_sheet(folder):
    """work/sheet/sheet.jpg (one grid image, numbered left to right, top to bottom) + sheet.html, to help pick the face clip."""
    out = WORK / "sheet"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    rows, n = [], 0
    for p in videos(folder):
        i = probe(p)
        if not i:
            continue
        n += 1
        thumb = out / f"{n:03d}.jpg"
        label = out / f"{n:03d}.ppm"
        number_image(n, label)
        r = subprocess.run([need("ffmpeg"), "-v", "error", "-y", "-ss", f"{i['dur'] * 0.4:.2f}", "-i", str(p), "-i", str(label),
                            "-frames:v", "1", "-filter_complex",
                            "[0:v]scale=320:180:force_original_aspect_ratio=decrease,pad=320:180:(ow-iw)/2:(oh-ih)/2[b];[b][1:v]overlay=6:6",
                            str(thumb)])
        label.unlink()
        if r.returncode != 0 or not thumb.exists():
            n -= 1
            continue
        shape = "vertical" if i["h"] > i["w"] else "square" if i["h"] == i["w"] else "wide"
        rows.append(dict(n=n, name=p.name, dur=i["dur"], shape=shape, hdr=i["hdr"]))
    if not rows:
        sys.exit(f"No readable videos in {folder}")
    cols = min(6, len(rows))
    grid = math.ceil(len(rows) / cols)
    run([need("ffmpeg"), "-v", "error", "-y", "-framerate", "1", "-i", str(out / "%03d.jpg"), "-vf",
         f"tile={cols}x{grid}:padding=6:margin=6", "-frames:v", "1", str(out / "sheet.jpg")])
    cells = "".join(f'<figure><img src="{r["n"]:03d}.jpg"><figcaption><b>{r["n"]}</b> {esc(r["name"])}<br>{r["dur"]:.1f} s, {r["shape"]}'
                    f'{", HDR" if r["hdr"] else ""}</figcaption></figure>' for r in rows)
    (out / "sheet.html").write_text('<!doctype html><meta charset="utf-8"><title>Your clips</title><style>body{font:14px sans-serif;'
                                    'background:#111;color:#eee}figure{display:inline-block;margin:6px;width:320px}img{width:320px}'
                                    f'</style><h2>Your clips ({len(rows)})</h2>{cells}', encoding="utf-8")
    say(f"contact sheet: {(out / 'sheet.jpg').relative_to(ROOT)} (grid, numbered left to right, top to bottom) "
        f"and {(out / 'sheet.html').relative_to(ROOT)}")
    for r in rows:
        tip = "  <- could be the face clip (14 s or longer)" if r["dur"] >= 14 and r["shape"] != "vertical" else ""
        say(f"  {r['n']:>3}  {r['name']}  {r['dur']:.1f} s  {r['shape']}{'  HDR' if r['hdr'] else ''}{tip}")


def main():
    ap = argparse.ArgumentParser(description="Build the Year in Frames reel.")
    ap.add_argument("--check", action="store_true", help="only check clips, face clip and song")
    ap.add_argument("--before", help='small words before the big word, e.g. "my"')
    ap.add_argument("--big", help='the one big hand-written word, e.g. "2026" (or {year})')
    ap.add_argument("--after", help='small words after the big word, e.g. "in frames"')
    ap.add_argument("--year", help="replaces {year} in the title")
    ap.add_argument("--seed", type=int, help="different number = different shuffle")
    ap.add_argument("--open", action="store_true", help="open the video when done")
    ap.add_argument("--no-finish", action="store_true", help="skip the glow pass (faster test)")
    ap.add_argument("--sheet", metavar="FOLDER", help="make a contact sheet of the videos in FOLDER (default clips/) and stop")
    a = ap.parse_args()
    if a.sheet:
        return contact_sheet(Path(a.sheet).expanduser())
    cfg = json.loads((ROOT / "reel.json").read_text(encoding="utf-8"))
    for k in ("year", "seed"):
        if getattr(a, k) is not None:
            cfg[k] = getattr(a, k)
    for k in ("before", "big", "after"):
        if getattr(a, k) is not None:
            cfg["title"][k] = getattr(a, k)
    title = title_parts(cfg)
    say(f"title: {' '.join(p for p in title if p)}  (big word: {title[1] or 'none'})")
    clips, hero, lut, problems = check(cfg)
    if a.check:
        return
    if problems:
        sys.exit("Fix the problems above, then run the build again.")
    need("ffmpeg"), need("npx")
    L = cfg["layout"]
    END = L["canvas"]["duration"]
    tiles = json.loads(json.dumps(L["wall"]["tiles"]))
    (WORK / "proxies").mkdir(parents=True, exist_ok=True)
    if lut:
        shutil.copy2(lut, WORK / "look.cube")
    if HF.exists():
        shutil.rmtree(HF)
    (HF / "assets" / "fonts").mkdir(parents=True)
    (HF / "assets" / "sfx").mkdir()

    say(f"\n1/5 preparing {len(clips)} clips (first run is the slow one)")
    proxies = {}
    for i, c in enumerate(clips, 1):
        proxies[c["name"]] = make_proxy(c["path"], c, lut, WORK / "proxies")
        c["dur"] = float(probe(proxies[c["name"]])["dur"])
        say(f"  {i}/{len(clips)} {c['name']}" + (" (HDR converted)" if c["hdr"] else ""))

    say("2/5 face clip")
    make_hero(hero["path"], hero, cfg, lut, L["hero_motion"]["plate_size"], END, HF / "assets" / "hero.mp4")

    say("3/5 dealing clips into the 25 tiles")
    flashes = snap_flashes(tiles, cfg["flashes"], L["canvas"]["fps"])
    plan, uses = deal(tiles, clips, int(cfg["seed"]))
    say(f"  each clip used {min(uses.values())} to {max(uses.values())} times")
    (WORK / "plan.json").write_text(json.dumps({"title": title, "flashes": flashes, "tiles": plan}, indent=1), encoding="utf-8")
    colour = cfg.get("burn_colour", [240, 176, 10])
    for t in tiles:
        fl = [f for f in flashes if f["tile"] == t["id"]]
        build_tile(t, plan[t["id"]], proxies, fl, colour, HF / "assets" / f"tile-{t['id']}.mp4")
        say(f"  tile {t['id']}: {len(plan[t['id']])} shots" + (f", {len(fl)} flash" if fl else ""))

    say("4/5 sound, title and composition")
    song = find_song(cfg)
    if song:
        run([need("ffmpeg"), "-v", "error", "-y", "-i", str(song), "-vn", "-af",
             f"apad=whole_dur={END},atrim=0:{END},afade=t=out:st={END - 0.25}:d=0.25" if probe_audio_dur(song) > END + 0.05 else f"apad=whole_dur={END},atrim=0:{END}",
             "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(HF / "assets" / "music.wav")])
    sounds = cfg["sounds"]
    cues = []
    for f in flashes:
        if f.get("sound", "none") in sounds:
            cues.append((f["sound"], f["frame"] / L["canvas"]["fps"]))
    for name in {c[0] for c in cues}:
        shutil.copy2(ROOT / sounds[name]["file"], HF / "assets" / "sfx" / (name + Path(sounds[name]["file"]).suffix))
    for k in ("font", "big_font"):
        shutil.copy2(ROOT / L["title_style"][k], HF / "assets" / "fonts" / Path(L["title_style"][k]).name)
    write_html(cfg, title, tiles, sorted(cues, key=lambda c: c[1]), sounds, bool(song))
    ver = cfg.get("hyperframes_version", "0.10.58")
    chk = subprocess.run(npx(ver, "check", str(HF), "--json"), capture_output=True, text=True, cwd=str(WORK))
    (WORK / "check.json").write_text(chk.stdout + "\n" + chk.stderr, encoding="utf-8")
    try:
        rep = json.loads(chk.stdout[chk.stdout.index("{"):chk.stdout.rindex("}") + 1])
        bad = [k for k, v in rep.items() if isinstance(v, dict) and v.get("ok") is False]
        say("  hyperframes check: " + ("all gates ok" if not bad else f"flags in {', '.join(bad)} (details in work/check.json)"))
        if bad == ["contrast"]:
            say("  (contrast = a bright clip sat behind the white title in a sample frame; it still renders)")
    except ValueError:
        say("  hyperframes check did not return a report (see work/check.json); rendering anyway")

    say("5/5 rendering (a few minutes)")
    raw = WORK / "render-nofinish.mp4"
    if raw.exists():
        raw.unlink()
    run(npx(ver, "render", str(HF), "-q", "delivery", "--sdr", "--video-frame-format", "png", "-o", str(raw)), cwd=str(WORK))
    out_dir = ROOT / "output"
    out_dir.mkdir(exist_ok=True)
    n = 1
    while (out_dir / f"year-in-frames-v{n}.mp4").exists():
        n += 1
    out = out_dir / f"year-in-frames-v{n}.mp4"
    if a.no_finish:
        shutil.copy2(raw, out)
    else:
        finish(raw, out, cfg, title)
    say(f"\nDone: {out.relative_to(ROOT)}")
    if a.open:
        open_file(out)


def probe_audio_dur(p):
    return float(subprocess.run([need("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                                capture_output=True, text=True).stdout or 0)


if __name__ == "__main__":
    main()
