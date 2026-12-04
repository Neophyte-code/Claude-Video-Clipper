"""Step 4 (optional): a simple, clean edit of each cut clip: word-by-word captions (zooms optional)
in the video's brand colours, and 1-2 subtle whooshes. Loudness normalised for phones.

    python run.py edit <project>                         # every clip, python engine
    python run.py edit <project> --clips 2               # one clip
    python run.py edit <project> --engine remotion       # same edit drawn by Remotion (python install.py --remotion)
    options: --zoom  --words 1  --sfx-volume 0  --no-flash  --no-captions  --sfx auto|light|none  --no-upper  --caption-y 1270  --size 96

Writes edited/NN-title.mp4 (+ srt/NN-title.srt for platforms that want one; kept away from
the clips so video players don't auto-load it and show the captions twice).
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from . import brand as brandlib
from . import plan as planlib
from .common import ASSETS, H, ROOT, W, die, ffmpeg, load_json, need, project_dir, save_json
from .sfx import SFX_DIR

FONTS = ASSETS / 'fonts'


# ---------------- shared: audio mix ----------------

def mix_audio(clip_mp4, cues, out_wav, duration):
    """Voice + SFX cues -> loudness-normalised stereo wav (-14 LUFS, -1.5 dBTP)."""
    inputs = ['-i', str(clip_mp4)]
    chains = ['[0:a]aresample=48000,aformat=channel_layouts=stereo,'
              'highpass=f=70,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=120:makeup=2[v]']
    labels = ['[v]']
    for k, c in enumerate(cues, 1):
        inputs += ['-i', str(SFX_DIR / c['file'])]
        delay = int(c['at'] * 1000)
        vol = c['gain_db'] + c.get('norm_db', 0)
        chains.append(f"[{k}:a]atrim=start={c['offset']:.3f}:duration={c['length']:.3f},asetpts=PTS-STARTPTS,"
                      f"aresample=48000,aformat=channel_layouts=stereo,volume={vol:.2f}dB,"
                      f"afade=t=out:st={max(0, c['length'] - c.get('fade', 0.06)):.3f}:d={c.get('fade', 0.06)},"
                      f"adelay={delay}|{delay}[s{k}]")
        labels.append(f'[s{k}]')
    chains.append(''.join(labels) + f'amix=inputs={len(labels)}:normalize=0:duration=first,'
                  f'loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,atrim=0:{duration:.3f}[out]')
    ffmpeg(*inputs, '-filter_complex', ';'.join(chains), '-map', '[out]', '-c:a', 'pcm_s16le', out_wav)


def write_srt(plan, path):
    def ts(t):
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'
    lines = []
    for i, g in enumerate(plan['captions'], 1):
        lines += [str(i), f"{ts(g['start'])} --> {ts(g['end'])}", ' '.join(w['text'] for w in g['words']), '']
    Path(path).write_text('\n'.join(lines), encoding='utf-8')


# ---------------- python engine ----------------

def ass_color(hex_rgb, alpha=0):
    r, g, b = brandlib.hex_to_rgb(hex_rgb)
    return f'&H{alpha:02X}{b:02X}{g:02X}{r:02X}'


def css_to_ass_size(px, font_file):
    """libass sizes text by (ascent + descent), CSS by the em box. Convert so both engines match."""
    import struct
    try:
        data = (FONTS / font_file).read_bytes()
        n = struct.unpack('>H', data[4:6])[0]
        tables = {data[12 + 16 * i:16 + 16 * i]: struct.unpack('>I', data[20 + 16 * i:24 + 16 * i])[0]
                  for i in range(n)}
        upm = struct.unpack('>H', data[tables[b'head'] + 18:tables[b'head'] + 20])[0]
        os2 = tables[b'OS/2']
        asc, desc = struct.unpack('>HH', data[os2 + 74:os2 + 78])   # usWinAscent / usWinDescent
        return round(px * (asc + desc) / upm)
    except Exception:
        return round(px * 1.2)


def write_ass(plan, path):
    st, br = dict(plan['caption_style']), plan['brand']
    st['size'] = css_to_ass_size(st['size'], st['font_file'])
    white, accent, outline = ass_color(br['text']), ass_color(br['accent']), ass_color(br['outline'])
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{st['font']},{st['size']},{white},{white},{outline},&H64000000,0,0,0,0,100,100,1,0,1,{st['outline']},3,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    def t(sec):
        cs = int(round(sec * 100))
        h, cs = divmod(cs, 360000)
        m, cs = divmod(cs, 6000)
        s, cs = divmod(cs, 100)
        return f'{h}:{m:02d}:{s:02d}.{cs:02d}'
    events = []
    fps = plan['fps']
    clean = lambda s: s.replace('{', '(').replace('}', ')')
    for g in plan['captions']:
        g0 = g['start'] - 1 / fps
        pos = f"\\pos({W // 2},{g.get('y', st['y'])})"
        if g.get('tag'):
            # expression tag (*SCREAMS*): smaller italic, accent colour, soft fade + slight tilt
            size = int(st['size'] * 0.75)
            text = (f"{{{pos}\\i1\\fs{size}\\1c{accent}\\frz-4\\fscx80\\fscy80\\fad(120,150)"
                    f"\\t(0,160,0.5,\\fscx100\\fscy100)}}{clean(g['words'][0]['text'])}")
            events.append(f"Dialogue: 1,{t(g0)},{t(g['end'])},Cap,,0,0,0,,{text}")
            continue
        if len(g['words']) == 1:
            # one word at a time: a quick, gentle pop (85% -> 106% -> 100%); white, or accent for
            # emphasis words (highlighting the spoken word would make every word the accent colour)
            w = g['words'][0]
            col = accent if w.get('emph') else white
            anim = (f"{{{pos}\\1c{col}\\fscx85\\fscy85\\fad(40,60)"
                    f"\\t(0,70,0.7,\\fscx106\\fscy106)\\t(70,140,1.4,\\fscx100\\fscy100)}}")
            events.append(f"Dialogue: 0,{t(g0)},{t(g['end'])},Cap,,0,0,0,,{anim}{clean(w['text'])}")
            continue
        # the whole line bounces in at once (70% -> 112% -> 100%), so it stays centred and steady;
        # the word being spoken lights up in the accent colour, emphasis words stay accented
        parts = []
        for i, w in enumerate(g['words']):
            a = max(0, int((w['s'] - 1 / fps - g0) * 1000))
            nxt = g['words'][i + 1]['s'] if i + 1 < len(g['words']) else None
            b = int(((nxt if nxt is not None else g['end'] + 1) - g0) * 1000)
            col = accent if w.get('emph') else white
            tag = f'{{\\1c{col}\\t({a},{a + 1},\\1c{accent})\\t({b},{b + 1},\\1c{col})}}'
            parts.append(tag + clean(w['text']))
        anim = (f"{{{pos}\\fscx70\\fscy70\\fad(60,80)"
                f"\\t(0,110,0.7,\\fscx112\\fscy112)\\t(110,200,1.4,\\fscx100\\fscy100)}}")
        events.append(f"Dialogue: 0,{t(g0)},{t(g['end'])},Cap,,0,0,0,,{anim}" + ' '.join(parts))
    Path(path).write_text(head + '\n'.join(events) + '\n', encoding='utf-8')


FLASH_PEAK = 0.32      # colour over the centre at the hit (faces/captions stay readable)
FLASH_EDGE = 1.55      # edges glow stronger (~50%), so it reads even on bright footage
FLASH_RISE, FLASH_FALL = 0.04, 0.35
_FLASH_MASK = {}


def flash_mask(h, w):
    """Per-pixel strength: 1 in the middle rising to FLASH_EDGE at the frame edges (soft vignette)."""
    if (h, w) not in _FLASH_MASK:
        y, x = np.ogrid[-1:1:h * 1j, -1:1:w * 1j]
        r2 = np.clip((x ** 2 + y ** 2) / 2, 0, 1)
        _FLASH_MASK[(h, w)] = (1 + (FLASH_EDGE - 1) * r2 ** 0.7).astype(np.float32)[..., None]
    return _FLASH_MASK[(h, w)]


def flash_alpha(flashes, t):
    """(alpha, bgr colour) of the soft flash at time t: quick rise into the hit, eased fade out."""
    best = (0.0, None)
    for fl in flashes:
        d = t - fl['at']
        if -FLASH_RISE <= d < 0:
            a = FLASH_PEAK * (1 + d / FLASH_RISE)
        elif 0 <= d < FLASH_FALL:
            a = FLASH_PEAK * (1 - d / FLASH_FALL) ** 2
        else:
            continue
        if a > best[0]:
            r, g, b = brandlib.hex_to_rgb(fl['color'])
            best = (a, (b, g, r))
    return best


def censor_boxes(tracks, t):
    """[x0, y0, x1, y1] output-px boxes to censor at clip time t. Each track is
    {"keys": [[t, x0, y0, x1, y1], ...]}: shown from its first to its last key, moving linearly
    between keys (start a new track at a camera cut so the box jumps instead of sliding)."""
    out = []
    for tr in tracks or []:
        keys = sorted(tr['keys'], key=lambda k: k[0])
        if not keys[0][0] <= t <= keys[-1][0]:
            continue
        b = keys[-1][1:]
        for a, c in zip(keys, keys[1:]):
            if a[0] <= t <= c[0]:
                u = (t - a[0]) / max(c[0] - a[0], 1e-6)
                b = [p + (q - p) * u for p, q in zip(a[1:], c[1:])]
                break
        out.append(b)
    return out


def frost(img, box):
    """Frosted-glass censor: heavy soft blur, a light milky tint and a faint pane edge. Only the
    box is processed, so it costs almost nothing per frame."""
    x0, y0 = max(0, int(box[0])), max(0, int(box[1]))
    x1, y1 = min(W, int(box[2])), min(H, int(box[3]))
    w, h = x1 - x0, y1 - y0
    if w < 8 or h < 8:
        return
    roi = img[y0:y1, x0:x1].astype(np.float32)
    small = cv2.resize(roi, (max(2, w // 12), max(2, h // 12)), interpolation=cv2.INTER_AREA)
    glass = cv2.resize(cv2.GaussianBlur(small, (0, 0), 1.2), (w, h), interpolation=cv2.INTER_CUBIC)
    glass = glass * 0.8 + 255 * 0.2                                   # milky frosted tint
    feather = max(3, min(w, h) // 10)
    m = np.zeros((h, w), np.float32)
    cv2.rectangle(m, (feather, feather), (w - 1 - feather, h - 1 - feather), 1.0, -1)
    m = cv2.GaussianBlur(m, (0, 0), feather / 2)
    m = np.clip(m * 1.6, 0, 1)[..., None]                              # solid middle, soft edge
    edge = np.zeros((h, w), np.float32)
    cv2.rectangle(edge, (feather, feather), (w - 1 - feather, h - 1 - feather), 1.0, 2)
    edge = cv2.GaussianBlur(edge, (0, 0), 1.0)[..., None] * 0.35       # faint glass-pane rim
    out = roi * (1 - m) + glass * m
    out = out * (1 - edge) + 255 * edge
    img[y0:y1, x0:x1] = np.clip(out, 0, 255).astype(np.uint8)


def render_python(clip_mp4, plan, audio_wav, out_mp4, workdir):
    need('ffmpeg')
    ass = workdir / f'{out_mp4.stem}.ass'
    write_ass(plan, ass)
    fonts_rel = os.path.relpath(FONTS, workdir).replace('\\', '/')
    vf = f"ass={ass.name}:fontsdir={fonts_rel}" if plan['captions'] else 'null'
    dec = subprocess.Popen(['ffmpeg', '-v', 'error', '-i', str(clip_mp4), '-f', 'rawvideo', '-pix_fmt', 'bgr24',
                            '-r', str(plan['fps']), '-s', f'{W}x{H}', '-'], stdout=subprocess.PIPE)
    tmp = out_mp4.with_suffix('.part.mp4')
    enc = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{W}x{H}',
                            '-r', str(plan['fps']), '-i', '-', '-i', str(audio_wav), '-vf', vf,
                            '-map', '0:v', '-map', '1:a', '-c:v', 'libx264', '-preset', 'medium', '-crf', '18',
                            '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k', '-shortest',
                            '-movflags', '+faststart', str(tmp.resolve())],
                           stdin=subprocess.PIPE, cwd=workdir)
    cam = plan['cam']
    size = W * H * 3
    prev = None
    f = 0
    while True:
        buf = dec.stdout.read(size)
        if len(buf) < size:
            break
        frame = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
        s, x, y = cam[min(f, len(cam) - 1)]
        if abs(s - 1) > 1e-4:
            M = np.float32([[s, 0, x - x * s], [0, s, y - y * s]])
            out = cv2.warpAffine(frame, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        else:
            out = frame
        # light motion blur only while the camera is moving fast (snap zooms)
        if prev is not None and f > 0:
            vel = abs(s - cam[min(f - 1, len(cam) - 1)][0])
            if 0.012 < vel < 0.08:
                out = cv2.addWeighted(out, 0.7, prev, 0.3, 0)
        prev = out
        boxes = censor_boxes(plan.get('censor'), f / plan['fps'])
        if boxes:
            out = out.copy() if out is frame else out
            for b in boxes:
                frost(out, b)
        a, bgr = flash_alpha(plan.get('flashes', []), f / plan['fps'])
        if a > 0.005:
            m = np.minimum(flash_mask(H, W) * a, 0.6)
            out = (out * (1 - m) + np.array(bgr, np.float32) * m).astype(np.uint8)
        enc.stdin.write(out.tobytes())
        f += 1
    enc.stdin.close()
    dec.wait()
    if enc.wait() != 0:
        die('python engine: ffmpeg encode failed')
    tmp.replace(out_mp4)


# ---------------- remotion engine ----------------

REMOTION = ROOT / 'remotion'


def render_remotion(clip_mp4, plan, audio_wav, out_mp4, workdir):
    npx = shutil.which('npx')
    if not npx:
        die('Node.js is needed for --engine remotion. Install Node, then: python install.py --remotion')
    if not (REMOTION / 'node_modules').exists():
        die('Remotion is not installed yet. Run: python install.py --remotion')
    pub = REMOTION / 'public'
    pub.mkdir(exist_ok=True)
    tag = f'clip-{os.getpid()}-{out_mp4.stem[:20]}.mp4'
    shutil.copy2(clip_mp4, pub / tag)
    font_pub = pub / 'fonts'
    font_pub.mkdir(exist_ok=True)
    ff = plan['caption_style']['font_file']
    if not (font_pub / ff).exists():
        shutil.copy2(FONTS / ff, font_pub / ff)
    props = dict(plan, src=tag)
    props_file = workdir / f'{out_mp4.stem}.props.json'
    save_json(props_file, props)
    silent = workdir / f'{out_mp4.stem}.remotion.mp4'
    cmd = [npx, 'remotion', 'render', 'src/index.ts', 'Clip', str(silent.resolve()),
           f'--props={props_file.resolve()}', '--muted', '--codec=h264', '--crf=18',
           '--concurrency=50%', '--log=error']
    r = subprocess.run(cmd, cwd=REMOTION, shell=(os.name == 'nt'))
    (pub / tag).unlink(missing_ok=True)
    if r.returncode != 0 or not silent.exists():
        die('remotion render failed (see output above)')
    ffmpeg('-i', silent, '-i', audio_wav, '-map', '0:v', '-map', '1:a', '-c:v', 'copy', '-c:a', 'aac',
           '-b:a', '192k', '-shortest', '-movflags', '+faststart', out_mp4)
    silent.unlink(missing_ok=True)


# ---------------- main ----------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('project')
    ap.add_argument('--clips', default=None)
    ap.add_argument('--engine', default='python', choices=['python', 'remotion'])
    # zooms are off by default (user preference: a steady frame); --zoom brings them back
    ap.add_argument('--zoom', dest='zoom', action='store_true', default=False,
                    help='add the punch-in / zoom-out camera moves (off by default)')
    ap.add_argument('--no-zoom', dest='zoom', action='store_false', help=argparse.SUPPRESS)
    ap.add_argument('--no-captions', action='store_true')
    ap.add_argument('--sfx-volume', type=float, default=0.0,
                    help='louder/quieter sound effects in dB, e.g. 3 or -3 (default 0)')
    ap.add_argument('--no-flash', action='store_true', help='no colour flash on meme sound effects')
    ap.add_argument('--words', type=int, default=1,
                    help='words per caption (default 1: one word at a time; 2-3 for short phrases)')
    ap.add_argument('--sfx', default='auto', choices=['auto', 'light', 'none'])
    ap.add_argument('--no-upper', action='store_true', help='sentence case captions instead of UPPERCASE')
    ap.add_argument('--caption-y', type=int, default=None,
                    help='caption centre line in px (0-1920). Default 1270, or on the facecam/gameplay '
                         'seam for streamer-layout shots')
    ap.add_argument('--size', type=int, default=96, help='caption font size in px')
    ap.add_argument('--out', default=None, help='output folder (default <project>/edited)')
    a = ap.parse_args()

    pdir = project_dir(a.project)
    clips_dir = pdir / 'clips'
    metas = sorted(clips_dir.glob('*.json'))
    if not metas:
        die('no cut clips yet. Run: python run.py cut ' + pdir.name)
    want = {int(x) for x in a.clips.split(',')} if a.clips else None
    out_dir = Path(a.out) if a.out else pdir / 'edited'
    out_dir.mkdir(parents=True, exist_ok=True)
    work = pdir / '.work'
    work.mkdir(exist_ok=True)

    from .cut import ensure_video
    brand = brandlib.resolve(pdir, ensure_video(pdir, load_json(pdir / 'project.json')))
    print(f"-> brand colours: accent {brand['accent']} ({brand['source']})")
    opts = {'zoom': a.zoom, 'captions': not a.no_captions, 'sfx': a.sfx,
            'uppercase': not a.no_upper, 'words': max(1, a.words),
            'sfx_volume': a.sfx_volume, 'flash': not a.no_flash, 'caption_y': a.caption_y, 'size': a.size}
    picks = (load_json(pdir / 'clips.json') or {}).get('clips', [])
    done = []
    for mpath in metas:
        meta = load_json(mpath)
        if want and meta['id'] not in want:
            continue
        pick = next((c for c in picks if int(c.get('id', 0)) == meta['id']), {})
        for key in ('sfx', 'fix', 'tags', 'censor'):       # editor's latest choices in clips.json win
            if key in pick:
                meta[key] = pick[key]
        clip_mp4 = clips_dir / meta['file']
        out = out_dir / meta['file']
        t0 = time.time()
        print(f"-> editing clip {meta['id']}: {meta['title']} ({a.engine} engine)")
        plan = planlib.build(meta, brand, opts)
        plan['censor'] = meta.get('censor', [])
        if plan['censor'] and a.engine == 'remotion':
            print('   ! censor boxes are only drawn by the python engine; use --engine python')
        save_json(work / f"{meta['name']}.plan.json", {k: v for k, v in plan.items() if k != 'cam'})
        wav = work / f"{meta['name']}.mix.wav"
        mix_audio(clip_mp4, plan['sfx'], wav, plan['duration'])
        (render_remotion if a.engine == 'remotion' else render_python)(clip_mp4, plan, wav, out, work)
        if plan['captions']:
            # never next to or under the clips: players (VLC, MPC, ...) auto-load a same-name .srt
            # from the clip's folder and its subtitles/ or subs/ subfolders, which shows the
            # captions twice (burned in + subtitle track). Kept at project level for uploads.
            srt_dir = pdir / 'srt'
            srt_dir.mkdir(exist_ok=True)
            write_srt(plan, srt_dir / out.with_suffix('.srt').name)
            for old in (out.with_suffix('.srt'), out_dir / 'subtitles' / out.with_suffix('.srt').name):
                old.unlink(missing_ok=True)
        wav.unlink(missing_ok=True)
        sfx = ', '.join(f"{c.get('name', c['role'])}@{c['at'] + 0:.1f}s" for c in plan['sfx']) or 'none'
        print(f"   ok {out.name}  zooms:{len(plan['transitions'])}  captions:{len(plan['captions'])}  "
              f"sfx: {sfx}  ({time.time() - t0:.0f}s)")
        done.append(out)
    print(f'\nDONE: {len(done)} edited clip(s) in {out_dir}')


if __name__ == '__main__':
    main()
