# cukmai_engine.py — Cukmai Rendering: video kompilasi musik (Kaggle, GPU)
# Layout: bg blur, cover + vinyl, Now Playing + timeline + hati, tracklist 2 kolom, spektrum beat, logo, running text, sambutan channel, CTA greenscreen.
# Efek visual dihitung di GPU (PyTorch), encode NVENC (fallback libx264), lirik karaoke via libass.
import os, re, sys, json, math, glob, time, shutil, difflib, subprocess, threading, queue, unicodedata
import numpy as np

W, H = 1920, 1080
WORK = "/kaggle/working" if os.path.isdir("/kaggle/working") else os.path.abspath("work")

DEFAULTS = {
    "input_dir": "auto",              # auto = cari folder yang berisi audio/ di /kaggle/input
    "output_dir": f"{WORK}/output",
    "temp_dir": f"{WORK}/temp",
    "assets_dir": f"{WORK}/assets",
    "fps": 30,
    "video_codec": "auto",            # auto = h264_nvenc kalau ada, kalau tidak libx264
    "cq_quality": 20,
    "video_bitrate": "8M",            # rekomendasi YouTube 1080p30 = 8 Mbps (None = mode kualitas CQ, file besar)
    "video_maxrate": "12M",
    "audio_bitrate": "384k",          # rekomendasi YouTube: AAC stereo 384 kbps, 48 kHz
    "audio_rate": 48000,
    "crossfade_sec": 4.0,             # crossfade audio antar lagu
    "fade_out_end_sec": 3.0,
    "normalize_lufs": -14,            # standar YouTube -14 LUFS (None = biarkan apa adanya); puncak dijaga <= -1 dBTP
    # background
    "transition_duration": 2.0,
    "enable_ken_burns": True,
    "ken_burns_zoom": (1.04, 1.14),
    "enable_beat_pulse": True,
    "bass_zoom": 0.025,               # zoom tambahan saat dentuman bass (2.5%)
    "bass_flash": 0.10,               # kecerahan tambahan saat dentuman bass
    "bass_shake": 0.0,                # getaran (piksel), 0 = mati
    "vignette": 0.45,
    # overlay (nama dari pustaka aset atau file di overlays/)
    "particle_overlays": [("dust", 0.55)],
    "light_leak": ("light_leak", 0.22),   # None untuk mematikan
    # spektrum
    "spectrum_style": "bars",         # bars, bars_center, bars_mirror, wave, dots, circular, none
    "spectrum_color": "#00E5FF",
    "spectrum_color2": "#7C4DFF",     # warna gradasi ujung (None = satu warna)
    "spectrum_bands": 64,
    "spectrum_freq": (50, 6000),
    "spectrum_height": 170,
    "spectrum_opacity": 0.85,
    # UI
    "accent_color": "#FFD54F",
    "pill_style": "slide_in_out",     # slide_in_out | persistent
    "pill_duration_sec": 7,
    "enable_progress_bar": True,
    "enable_playlist": True,          # daftar lagu dengan pill yang bergeser ke lagu aktif
    "playlist_visible": 5,
    # lirik
    "enable_karaoke": True,
    "lyrics_mode": "auto",            # auto: .lrc > .txt (disinkronkan whisper) > transkripsi whisper
    "auto_transcribe_whisper": True,  # kalau tidak ada .lrc/.txt
    "whisper_model": "large-v3",
    "karaoke_language": None,
    "vocal_separation": True,         # pisah vokal (UVR MDX) sebelum whisper
    "karaoke_font_size": 64,
    # performa
    "gpus": "auto",
}

# ---------------------------------------------------------------- util
def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)

def cfg_full(cfg):
    c = dict(DEFAULTS); c.update(cfg or {})
    if c["input_dir"] == "auto":
        hits = sorted(glob.glob("/kaggle/input/**/audio", recursive=True), key=len)
        c["input_dir"] = os.path.dirname(hits[0]) if hits else "/kaggle/input"
    return c

def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"Perintah gagal: {' '.join(map(str, cmd))[:300]}\n{r.stderr[-1500:]}")
    return r.stdout

def hex_rgb(h):
    h = h.lstrip("#"); return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))

def clean_title(stem):
    s = re.sub(r"^\s*\d+\s*[-_.\s]+", "", stem)
    s = s.replace("_", " ").strip()
    return re.sub(r"\s+", " ", s) or stem

def fmt_ts(sec, hours=False):
    sec = int(sec); h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if hours else f"{m:02d}:{s:02d}"

def ffmpeg_bin():
    for p in (f"{WORK}/bin/ffmpeg", "ffmpeg"):
        if shutil.which(p) or os.path.exists(p):
            return p
    return "ffmpeg"

def nvenc_available(ff=None):
    ff = ff or ffmpeg_bin()
    r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=256x256:d=0.2",
                        "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True)
    return r.returncode == 0

def nat_key(p):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", os.path.basename(p))]

# ---------------------------------------------------------------- scan
AUDIO_EXT = (".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".opus")
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
BGV_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v")      # background video (loop)

def is_video(p):
    return bool(p) and p.lower().endswith(BGV_EXT)

def find_dir(root, name):
    for d in [os.path.join(root, name)] + glob.glob(os.path.join(root, "**", name), recursive=True):
        if os.path.isdir(d):
            return d
    return None

def probe_duration(path):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path])
    return float(out.strip())

def scan(cfg):
    c = cfg_full(cfg); root = c["input_dir"]
    ad, idr, ld = find_dir(root, "audio"), find_dir(root, "images"), find_dir(root, "lyrics")
    if not ad:
        raise FileNotFoundError(f"Folder audio/ tidak ditemukan di {root}")
    audios = sorted([p for p in glob.glob(os.path.join(ad, "*")) if p.lower().endswith(AUDIO_EXT)], key=nat_key)
    images = sorted([p for p in glob.glob(os.path.join(idr or "", "*")) if p.lower().endswith(IMG_EXT + BGV_EXT)], key=nat_key)
    lyr = {}
    for p in glob.glob(os.path.join(ld or "", "*")):
        stem, ext = os.path.splitext(os.path.basename(p))
        if ext.lower() in (".lrc", ".txt"):
            lyr.setdefault(stem.lower(), {})[ext.lower()] = p
    songs = []
    for i, a in enumerate(audios):
        stem = os.path.splitext(os.path.basename(a))[0]
        num = re.match(r"^\s*(\d+)", stem)
        img = None
        if num:  # cocokkan berdasarkan nomor depan (01_bg.jpg <-> 01_Judul.mp3)
            for p in images:
                m = re.match(r"^\s*(\d+)", os.path.basename(p))
                if m and int(m.group(1)) == int(num.group(1)):
                    img = p; break
        if img is None and images:
            img = images[i % len(images)]
        l = lyr.get(stem.lower(), {})
        songs.append({"idx": i, "path": a, "stem": stem, "title": clean_title(stem), "image": img,
                      "lrc": l.get(".lrc"), "txt": l.get(".txt"), "duration": probe_duration(a)})
    if not songs:
        raise FileNotFoundError("Tidak ada file audio di folder audio/")
    return songs

def print_summary(songs, cfg):
    c = cfg_full(cfg); xf = c["crossfade_sec"]
    total = sum(s["duration"] for s in songs) - xf * (len(songs) - 1)
    print(f"{len(songs)} lagu | total ±{fmt_ts(total, total >= 3600)}")
    for s in songs:
        ly = "LRC" if s["lrc"] else ("TXT" if s["txt"] else "-")
        print(f"  {s['idx']+1:02d}. {s['title'][:44]:44s} {fmt_ts(s['duration'])}  gambar:{os.path.basename(s['image'] or '-')[:22]:22s} lirik:{ly}")
    if any(s["image"] is None for s in songs):
        print("PERINGATAN: folder images/ kosong, background akan hitam.")

# ---------------------------------------------------------------- fonts
FONT_URLS = {
    "Poppins-Bold.ttf": "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-Bold.ttf",
    "Poppins-SemiBold.ttf": "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-SemiBold.ttf",
    "Poppins-Medium.ttf": "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-Medium.ttf",
}

def ensure_fonts(cfg):
    c = cfg_full(cfg); fd = os.path.join(c["assets_dir"], "fonts"); os.makedirs(fd, exist_ok=True)
    user = find_dir(c["input_dir"], "fonts")
    if user:
        for p in glob.glob(os.path.join(user, "*")):
            if p.lower().endswith((".ttf", ".otf")):
                shutil.copy(p, fd)
    import urllib.request
    for name, url in FONT_URLS.items():
        dst = os.path.join(fd, name)
        if not os.path.exists(dst):
            try:
                urllib.request.urlretrieve(url, dst)
            except Exception as e:
                log("Gagal unduh font", name, e)
    return fd

def font_path(fd, pref):
    for n in pref:
        p = os.path.join(fd, n)
        if os.path.exists(p):
            return p
    users = [p for p in glob.glob(os.path.join(fd, "*")) if p.lower().endswith((".ttf", ".otf")) and "Poppins" not in p]
    if users:
        return users[0]
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",):
        if os.path.exists(p):
            return p
    return None

# ---------------------------------------------------------------- pustaka overlay (prosedural, loop mulus)
OV_W, OV_H, OV_SEC = 960, 540, 8

def _blur(img, k):
    import cv2
    k = int(k) | 1
    return cv2.GaussianBlur(img, (k, k), 0)

def _gen_frames(name, n, rng):
    import cv2
    L = n
    out = np.zeros((n, OV_H, OV_W, 3), np.uint8)
    w, h = OV_W, OV_H
    if name in ("dust", "snow", "fireflies", "stars", "rain", "embers", "bokeh"):
        cnt = {"dust": 160, "snow": 220, "fireflies": 45, "stars": 140, "rain": 260, "embers": 90, "bokeh": 34}[name]
        x0, y0 = rng.random(cnt) * w, rng.random(cnt) * h
        if name == "rain":
            vx, vy = np.full(cnt, 0.6), rng.integers(4, 8, cnt).astype(float)       # lintasan layar per loop
        elif name == "snow":
            vx, vy = rng.integers(-1, 2, cnt).astype(float), rng.integers(1, 3, cnt).astype(float)
        elif name == "embers":
            vx, vy = rng.integers(-1, 2, cnt) * 0.0, -rng.integers(1, 3, cnt).astype(float)
        elif name == "stars":
            vx, vy = np.zeros(cnt), np.zeros(cnt)
        else:
            vx, vy = rng.integers(-1, 2, cnt).astype(float), rng.integers(-1, 1, cnt).astype(float)
        sway_a = rng.random(cnt) * {"dust": 18, "snow": 22, "fireflies": 40, "embers": 26}.get(name, 0)
        sway_f = rng.integers(1, 4, cnt); ph = rng.random(cnt) * 6.283
        size = {"dust": (1, 3), "snow": (1, 4), "fireflies": (2, 4), "stars": (1.2, 2.6), "rain": (1, 2), "embers": (1, 3), "bokeh": (14, 46)}[name]
        rad = rng.uniform(size[0], size[1], cnt)
        tw_f = rng.integers(1, 4, cnt)
        if name == "embers":
            col = np.stack([rng.uniform(40, 90, cnt), rng.uniform(120, 190, cnt), np.full(cnt, 255.)], 1)
        elif name == "fireflies":
            col = np.stack([np.full(cnt, 120.), np.full(cnt, 255.), np.full(cnt, 220.)], 1)
        elif name == "bokeh":
            pal = np.array([[255, 200, 120], [200, 160, 255], [140, 220, 255], [180, 255, 255]], float)
            col = pal[rng.integers(0, 4, cnt)]
        else:
            col = np.full((cnt, 3), 255.)
        bright = rng.uniform(0.35, 1.0, cnt)
        for f in range(n):
            t = f / L
            fr = np.zeros((h, w, 3), np.float32)
            xs = (x0 + vx * w * t + sway_a * np.sin(6.283 * sway_f * t + ph)) % w
            ys = (y0 + vy * h * t) % h
            tw = 0.55 + 0.45 * np.sin(6.283 * tw_f * t + ph)
            if name == "embers":
                tw = tw * np.clip(1 - ((ys / h) - 1) ** 2 * 0, 0, 1)
            for i in range(cnt):
                b = bright[i] * (tw[i] if name in ("stars", "fireflies", "embers", "bokeh", "dust") else 1)
                c = tuple(float(v * b) for v in col[i])
                if name == "rain":
                    cv2.line(fr, (int(xs[i]), int(ys[i])), (int(xs[i] + 4), int(ys[i] + 26)), c, 1, cv2.LINE_AA)
                elif name == "bokeh":
                    cv2.circle(fr, (int(xs[i]), int(ys[i])), int(rad[i]), tuple(v * 0.35 for v in c), -1, cv2.LINE_AA)
                    cv2.circle(fr, (int(xs[i]), int(ys[i])), int(rad[i]), tuple(v * 0.5 for v in c), 2, cv2.LINE_AA)
                else:
                    cv2.circle(fr, (int(xs[i]), int(ys[i])), max(1, int(round(rad[i]))), c, -1, cv2.LINE_AA)
            if name in ("fireflies", "embers", "dust", "stars"):
                fr = fr + _blur(fr, 9) * 1.6
            if name == "bokeh":
                fr = _blur(fr, 7)
            out[f] = np.clip(fr, 0, 255).astype(np.uint8)
        return out
    if name == "light_leak":
        k = 5; cx, cy = rng.random(k) * w, rng.random(k) * h
        ax, ay = rng.uniform(120, 300, k), rng.uniform(80, 200, k)
        fx = rng.integers(1, 3, k); ph = rng.random(k) * 6.283
        pal = np.array([[60, 120, 255], [40, 170, 255], [120, 80, 255], [80, 200, 255], [150, 120, 255]], float)
        for f in range(n):
            t = f / L; fr = np.zeros((h // 4, w // 4, 3), np.float32)
            for i in range(k):
                x = (cx[i] + ax[i] * np.cos(6.283 * fx[i] * t + ph[i])) / 4
                y = (cy[i] + ay[i] * np.sin(6.283 * t + ph[i])) / 4
                inten = 0.6 + 0.4 * np.sin(6.283 * t * fx[i] + ph[i] * 2)
                cv2.circle(fr, (int(x), int(y)), int(30 + 14 * inten), tuple(pal[i] * inten * 0.85), -1)
            fr = _blur(fr, 61)
            out[f] = np.clip(cv2.resize(fr, (w, h), interpolation=cv2.INTER_CUBIC), 0, 255).astype(np.uint8)
        return out
    if name == "coffee_steam":
        # asap tipis naik dari bawah tengah, bergoyang; loop mulus
        P = 90; ph = rng.random(P); xo = rng.normal(0, 26, P) + rng.choice([-30, 30], P); amp = rng.uniform(20, 60, P)
        fq = rng.integers(1, 3, P); wph = rng.random(P) * 6.283; base_x = w * 0.5; base_y = h * 0.98
        for f in range(n):
            t = f / L; fr = np.zeros((h // 2, w // 2), np.float32)
            for i in range(P):
                a = (t * 2 + ph[i]) % 1.0           # umur 0..1 (2 siklus per loop)
                y = base_y - a * h * 0.85
                x = base_x + xo[i] + amp[i] * a * np.sin(6.283 * (fq[i] * t + a * 1.3) + wph[i])
                r = 6 + a * 46
                al = np.sin(np.pi * a) ** 1.5 * 0.5
                cv2.circle(fr, (int(x / 2), int(y / 2)), int(r / 2), al * 255, -1)
            fr = _blur(fr, 41)
            g = cv2.resize(fr, (w, h), interpolation=cv2.INTER_CUBIC)
            out[f] = np.clip(np.stack([g * 0.92, g * 0.95, g], -1), 0, 255).astype(np.uint8)
        return out
    if name == "candle":
        # tiga nyala lilin bergoyang + cahaya hangat berdenyut di bagian bawah (dihitung di 1/2 resolusi)
        spots = [(0.16, 0.84, 1.0), (0.5, 0.88, 0.85), (0.84, 0.84, 1.0)]
        hh2, ww2 = h // 2, w // 2
        yy, xx = np.mgrid[0:hh2, 0:ww2].astype(np.float32)
        for f in range(n):
            t = f / L; fr = np.zeros((hh2, ww2, 3), np.float32)
            for j, (sx, sy, sc) in enumerate(spots):
                fl = 1 + 0.08 * np.sin(6.283 * (7 * t + j * .3)) + 0.05 * np.sin(6.283 * (13 * t + j * .7)) + 0.04 * np.sin(6.283 * (23 * t + j))
                sway = 3.0 * np.sin(6.283 * (3 * t + j * .21)) + 1.6 * np.sin(6.283 * (5 * t + j * .5))
                cx, cy = sx * ww2, sy * hh2
                d2 = ((xx - cx) ** 2 + (yy - cy + 14) ** 2) / (95 * sc) ** 2
                fr += (np.exp(-d2) * 0.6 * fl)[..., None] * np.array([50, 140, 255], np.float32)
                fh, fw = 44 * sc * fl, 9 * sc
                v = (cy - yy) / fh
                xoff = xx - cx - sway * np.clip(v, 0, 1) ** 2
                width = fw * np.sin(np.pi * np.clip(v * 0.85 + 0.15, 0, 1)) * (1 - 0.6 * np.clip(v, 0, 1))
                m = np.clip(1 - np.abs(xoff) / (width + 1e-3), 0, 1) * ((v > -0.08) & (v < 1)).astype(np.float32)
                m = _blur(m, 3)
                core = m * np.clip(1 - v * 1.3, 0, 1)
                fr += m[..., None] * np.array([40, 165, 255], np.float32) * 1.3 + core[..., None] * np.array([190, 235, 255], np.float32)
            out[f] = np.clip(cv2.resize(fr, (w, h), interpolation=cv2.INTER_LINEAR), 0, 255).astype(np.uint8)
        return out
    if name == "hearts":
        # hati kecil melayang naik + bergoyang, warna pink/merah/putih; loop mulus
        cnt = 34; x0, y0 = rng.random(cnt) * w, rng.random(cnt) * h
        sp = rng.integers(1, 3, cnt).astype(float); sw = rng.uniform(10, 35, cnt); ph = rng.random(cnt) * 6.283
        sz = rng.uniform(6, 16, cnt); pal = np.array([[125, 77, 255], [150, 120, 255], [255, 235, 240], [90, 60, 230]], float)
        col = pal[rng.integers(0, 4, cnt)]; br = rng.uniform(0.45, 1.0, cnt)
        tt = np.linspace(0, 2 * np.pi, 40)
        hx, hy = 16 * np.sin(tt) ** 3, -(13 * np.cos(tt) - 5 * np.cos(2 * tt) - 2 * np.cos(3 * tt) - np.cos(4 * tt))
        for f in range(n):
            t = f / L; fr = np.zeros((h, w, 3), np.float32)
            xs = (x0 + sw * np.sin(6.283 * t * 2 + ph)) % w; ys = (y0 - sp * h * t) % h
            for i in range(cnt):
                s_ = sz[i] / 16 * (1 + 0.12 * np.sin(6.283 * 4 * t + ph[i]))
                pts = np.stack([xs[i] + hx * s_, ys[i] + hy * s_], 1).astype(np.int32)
                cv2.fillPoly(fr, [pts], tuple(float(v * br[i]) for v in col[i]), cv2.LINE_AA)
            fr = fr + _blur(fr, 11) * 0.8
            out[f] = np.clip(fr, 0, 255).astype(np.uint8)
        return out
    raise ValueError(f"Overlay '{name}' tidak dikenal")

OVERLAY_LIBRARY = ["dust", "bokeh", "rain", "snow", "embers", "fireflies", "stars", "light_leak", "coffee_steam", "candle", "hearts"]

def overlay_file(cfg, name):
    """Kembalikan path mp4 overlay: file user di overlays/ atau aset buatan (dibuat sekali, disimpan)."""
    c = cfg_full(cfg)
    ud = find_dir(c["input_dir"], "overlays")
    if ud:
        for p in glob.glob(os.path.join(ud, "*")):
            if os.path.basename(p) == name or os.path.splitext(os.path.basename(p))[0] == name:
                return p
    od = os.path.join(c["assets_dir"], "overlays"); os.makedirs(od, exist_ok=True)
    dst = os.path.join(od, f"{name}.mp4")
    if not os.path.exists(dst):
        log("Membuat aset overlay:", name)
        rng = np.random.default_rng(abs(hash(name)) % 2**32)
        fr = _gen_frames(name, OV_SEC * 30, rng)
        p = subprocess.Popen([ffmpeg_bin(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{OV_W}x{OV_H}",
                              "-r", "30", "-i", "-", "-c:v", "libx264", "-crf", "14", "-preset", "medium", "-pix_fmt", "yuv444p", dst + ".tmp.mp4"],
                             stdin=subprocess.PIPE)
        p.stdin.write(fr.tobytes()); p.stdin.close(); p.wait(); os.replace(dst + ".tmp.mp4", dst)
    return dst

def build_overlay_library(cfg, names=None):
    names = names or OVERLAY_LIBRARY
    paths = {n: overlay_file(cfg, n) for n in names}
    # lembar contoh (contact sheet) untuk memilih
    import cv2
    tiles = []
    for n, p in paths.items():
        fr = load_overlay_frames(p, 1, offset_sec=2)[0]
        fr = cv2.resize(fr, (480, 270))
        cv2.putText(fr, n, (12, 34), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, cv2.LINE_AA)
        tiles.append(fr)
    while len(tiles) % 3:
        tiles.append(np.zeros_like(tiles[0]))
    sheet = np.vstack([np.hstack(tiles[i:i + 3]) for i in range(0, len(tiles), 3)])
    c = cfg_full(cfg); os.makedirs(c["output_dir"], exist_ok=True)
    out = os.path.join(c["output_dir"], "pustaka_overlay.jpg")
    cv2.imwrite(out, cv2.cvtColor(sheet, cv2.COLOR_RGB2BGR))
    return paths, out

def load_overlay_frames(path, max_frames=None, offset_sec=0, size=(OV_W, OV_H)):
    """Decode overlay ke array RGB uint8 (N,h,w,3)."""
    cmd = [ffmpeg_bin(), "-loglevel", "error", "-ss", str(offset_sec), "-i", path, "-vf",
           f"scale={size[0]}:{size[1]}:force_original_aspect_ratio=increase,crop={size[0]}:{size[1]},fps=30",
           "-f", "rawvideo", "-pix_fmt", "rgb24"]
    if max_frames:
        cmd += ["-frames:v", str(max_frames)]
    raw = subprocess.run(cmd + ["-"], capture_output=True).stdout
    n = len(raw) // (size[0] * size[1] * 3)
    return np.frombuffer(raw[:n * size[0] * size[1] * 3], np.uint8).reshape(n, size[1], size[0], 3)

# ---------------------------------------------------------------- audio master + analisis
SR = 44100

def decode_audio(path, sr=SR):
    raw = subprocess.run([ffmpeg_bin(), "-loglevel", "error", "-i", path, "-f", "f32le", "-ac", "2", "-ar", str(sr), "-"],
                         capture_output=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2).copy()

def measure_loudness(path):
    r = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", path, "-af", "loudnorm=print_format=json", "-f", "null", "-"],
                       capture_output=True, text=True)
    js = json.loads(r.stderr[r.stderr.rfind("{"):r.stderr.rfind("}") + 1])
    return float(js["input_i"]), float(js["input_tp"])

def build_master(cfg, songs):
    c = cfg_full(cfg); xf = float(c["crossfade_sec"]); os.makedirs(c["temp_dir"], exist_ok=True)
    clips = []
    for s in songs:
        a = decode_audio(s["path"])
        if c["normalize_lufs"] is not None:
            I, tp = measure_loudness(s["path"])
            g = min(c["normalize_lufs"] - I, 12.0)            # samakan ke target (naik maks +12 dB); puncak ditahan limiter di master
            a *= 10 ** (g / 20)
            log(f"  {s['title'][:30]}: {I:.1f} LUFS -> gain {g:+.1f} dB")
        s["samples"] = len(a); clips.append(a)
    nx = int(xf * SR)
    starts, pos = [], 0
    for a in clips:
        starts.append(pos); pos += len(a) - nx
    total = pos + nx
    master = np.zeros((total, 2), np.float32)
    ramp = np.linspace(0, 1, nx, dtype=np.float32)
    fin, fout = np.sin(ramp * np.pi / 2)[:, None], np.cos(ramp * np.pi / 2)[:, None]   # equal-power
    for i, (a, st) in enumerate(zip(clips, starts)):
        a = a.copy()
        if i > 0 and nx: a[:nx] *= fin
        if i < len(clips) - 1 and nx: a[-nx:] *= fout
        master[st:st + len(a)] += a
    fo = int(c["fade_out_end_sec"] * SR)
    if fo:
        master[-fo:] *= np.linspace(1, 0, fo, dtype=np.float32)[:, None]
    path = os.path.join(c["temp_dir"], "master.wav")
    if c["normalize_lufs"] is not None:
        # limiter puncak -1 dBTP (oversampling 4x) supaya lagu yang dinaikkan tidak clipping
        lim = ["-af", "aresample=176400,alimiter=limit=0.89:level=false:attack=1:release=60:asc=1,aresample=%d" % SR]
    else:
        peak = np.abs(master).max()
        if peak > 0.999: master *= 0.999 / peak
        lim = []
    p = subprocess.Popen([ffmpeg_bin(), "-y", "-loglevel", "error", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-"] + lim +
                         ["-c:a", "pcm_s24le", path], stdin=subprocess.PIPE)
    p.stdin.write(master.tobytes()); p.stdin.close(); p.wait()
    if lim:
        master = decode_audio(path)
        try:
            I, tp = measure_loudness(path); log(f"Master audio: {I:.1f} LUFS, true peak {tp:.1f} dBTP (target {c['normalize_lufs']} LUFS)")
        except Exception:
            pass
    fps = c["fps"]
    for i, s in enumerate(songs):
        s["start"] = starts[i] / SR                         # mulai terdengar (awal crossfade)
        s["boundary"] = 0.0 if i == 0 else (starts[i] + nx / 2) / SR   # titik potong video (tengah crossfade)
        s["frame0"] = int(round(s["boundary"] * fps))
    total_frames = int(math.ceil(total / SR * fps))
    for i, s in enumerate(songs):
        s["frame1"] = songs[i + 1]["frame0"] if i + 1 < len(songs) else total_frames
    return path, master, total / SR

def analyze(cfg, master, total_sec):
    """Spektrum per frame + amplop dentuman bass. Disimpan ke temp/analysis.npz"""
    c = cfg_full(cfg); fps = c["fps"]; hop = SR / fps; nfft = 4096
    mono = master.mean(1)
    nfr = int(math.ceil(total_sec * fps))
    pad = np.pad(mono, (nfft, nfft))
    win = np.hanning(nfft).astype(np.float32)
    freqs = np.fft.rfftfreq(nfft, 1 / SR)
    nb = c["spectrum_bands"]; fmin, fmax = c["spectrum_freq"]
    edges = np.geomspace(fmin, fmax, nb + 1)
    bidx = [np.where((freqs >= edges[i]) & (freqs < max(edges[i + 1], edges[i] + SR / nfft)))[0] for i in range(nb)]
    bidx = [b if len(b) else np.array([np.argmin(np.abs(freqs - edges[i]))]) for i, b in enumerate(bidx)]
    bass_bins = np.where((freqs >= 30) & (freqs <= 150))[0]
    bands = np.zeros((nfr, nb), np.float32); bass = np.zeros(nfr, np.float32); rms = np.zeros(nfr, np.float32)
    B = 512
    for f0 in range(0, nfr, B):
        idx = np.arange(f0, min(nfr, f0 + B))
        centers = (idx * hop).astype(np.int64) + nfft
        fr = np.stack([pad[cc - nfft // 2: cc + nfft // 2] for cc in centers]) * win
        mag = np.abs(np.fft.rfft(fr, axis=1)).astype(np.float32)
        for i, b in enumerate(bidx):
            bands[idx, i] = mag[:, b].mean(1)
        bass[idx] = mag[:, bass_bins].mean(1)
        rms[idx] = np.sqrt((fr ** 2).mean(1))
    db = 20 * np.log10(bands + 1e-6)
    ref = np.percentile(db, 98, axis=0, keepdims=True)
    lvl = np.clip((db - (ref - 45)) / 45, 0, 1) ** 1.6
    # haluskan: serang cepat, turun lambat
    sm = np.zeros_like(lvl); prev = np.zeros(nb, np.float32)
    for i in range(nfr):
        x = lvl[i]; prev = np.where(x > prev, prev + (x - prev) * 0.75, prev * 0.86 + x * 0.14); sm[i] = prev
    # dentuman bass: onset energi bass + ambang adaptif
    lb = np.log(bass + 1e-6)
    on = np.maximum(0, np.diff(lb, prepend=lb[0]))
    k = int(fps * 1.0)
    mov = np.convolve(on, np.ones(k) / k, mode="same"); sd = np.sqrt(np.convolve((on - mov) ** 2, np.ones(k) / k, mode="same"))
    peaks = (on > mov + 1.5 * sd) & (on > 0.15)
    pulse = np.zeros(nfr, np.float32); last = -999; val = 0.0
    lbn = (lb - np.percentile(lb, 5)) / (np.percentile(lb, 99) - np.percentile(lb, 5) + 1e-6)
    for i in range(nfr):
        val *= math.exp(-1 / (0.14 * fps))
        if peaks[i] and i - last > 0.18 * fps:
            val = max(val, float(np.clip(0.5 + 0.5 * lbn[i], 0.3, 1.0))); last = i
        pulse[i] = val
    out = os.path.join(c["temp_dir"], "analysis.npz")
    np.savez_compressed(out, bands=sm.astype(np.float16), pulse=pulse, rms=rms / (rms.max() + 1e-6))
    log(f"Analisis audio: {nfr} frame, {int(peaks.sum())} dentuman bass terdeteksi")
    return out

def chapters_path(c):
    base = os.path.splitext(c.get("output_name") or "final")[0]
    return os.path.join(c["output_dir"], f"{base}_chapters.txt")

def write_chapters(cfg, songs, total_sec):
    c = cfg_full(cfg); os.makedirs(c["output_dir"], exist_ok=True)
    hours = total_sec >= 3600
    lines = [f"{fmt_ts(s['frame0'] / c['fps'], hours)} {s['title']}" for s in songs]
    p = chapters_path(c)
    open(p, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    return p, lines

# ---------------------------------------------------------------- lirik
def norm_word(w):
    w = unicodedata.normalize("NFKD", w.lower())
    return "".join(ch for ch in w if ch.isalnum())

def read_lyric_txt(path):
    lines = []
    for ln in open(path, encoding="utf-8", errors="ignore").read().splitlines():
        ln = ln.strip()
        if not ln or re.fullmatch(r"[\[\(].*[\]\)]", ln):        # [Verse], (Chorus) dilewati
            continue
        ln = re.sub(r"\[[^\]]*\]", "", ln).strip()
        if ln:
            lines.append(ln)
    return lines

def parse_lrc(path):
    tag = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
    wtag = re.compile(r"<(\d+):(\d+(?:\.\d+)?)>")
    items = []
    for ln in open(path, encoding="utf-8", errors="ignore").read().splitlines():
        ts = tag.findall(ln)
        if not ts:
            continue
        text = tag.sub("", ln).strip()
        for m, s in ts:
            items.append((int(m) * 60 + float(s), text))
    items.sort()
    lines = []
    for i, (t, text) in enumerate(items):
        if not wtag.sub("", text).strip():
            continue
        nxt = items[i + 1][0] if i + 1 < len(items) else t + 5
        parts = wtag.split(text)
        words = []
        if len(parts) > 1:      # LRC enhanced: <mm:ss.xx>kata
            cur = t
            seg = [(parts[0], None)] + [(parts[j + 2], int(parts[j]) * 60 + float(parts[j + 1])) for j in range(1, len(parts) - 2, 3)]
            for txt, ts_ in seg:
                if ts_ is not None:
                    cur = ts_
                for w in txt.split():
                    words.append([w, cur, None])
            j = 0
            while j < len(words):   # kata-kata dengan waktu sama dibagi rata sampai tag berikutnya
                k = j
                while k + 1 < len(words) and words[k + 1][1] == words[j][1]:
                    k += 1
                end = words[k + 1][1] if k + 1 < len(words) else min(nxt, words[j][1] + 0.6 * (k - j + 1))
                step = (end - words[j][1]) / (k - j + 1)
                for m in range(j, k + 1):
                    words[m][1] = words[j][1] + step * (m - j); words[m][2] = words[m][1] + step
                j = k + 1
        else:
            ws = text.split(); dur = min(nxt - t, 0.45 * len(ws) + 1.0); n = max(1, len(ws))
            tot = sum(len(w) + 2 for w in ws)
            cur = t
            for w in ws:
                d = dur * (len(w) + 2) / tot; words.append([w, cur, cur + d]); cur += d
        lines.append([(w, a, b) for w, a, b in words])
    return lines

def separate_vocals(cfg, wav_path, out_path):
    """UVR MDX-Net Voc_FT (onnx) — pakai model dari dataset studio-audio-models bila ada."""
    import torch
    c = cfg_full(cfg)
    if os.path.exists(out_path) and os.path.getsize(out_path) > 1000: return out_path
    # PATCH RunPod (2026-12-12): cari model di CUKMAI_MODEL_DIR, /app/models,
    # atau folder models/ di sebelah file ini; fallback terakhir tetap Kaggle.
    # Satu-satunya baris yang diubah dari cukmai_engine.py asli (SHA256 07af69b3...).
    _model_dirs = [os.environ.get("CUKMAI_MODEL_DIR") or "", "/app/models",
                   os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")]
    cands = []
    for _d in _model_dirs:
        if _d:
            cands += sorted(glob.glob(os.path.join(_d, "UVR-MDX-NET-Voc_FT.onnx")))
    if not cands:
        cands = glob.glob("/kaggle/input/**/UVR-MDX-NET-Voc_FT.onnx", recursive=True)
    if not cands:
        return None
    import onnxruntime as ort
    prov = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    try:
        sess = ort.InferenceSession(cands[0], providers=prov)
    except Exception:
        sess = ort.InferenceSession(cands[0], providers=["CPUExecutionProvider"])
    n_fft, hop, dim_f, dim_t, comp = 6144, 1024, 3072, 256, 1.021
    n_bins = n_fft // 2 + 1; chunk = hop * (dim_t - 1); trim = n_fft // 2; gen = chunk - 2 * trim
    mix = decode_audio(wav_path).T
    n = mix.shape[1]; pad = gen - n % gen
    mp = np.concatenate([np.zeros((2, trim), np.float32), mix, np.zeros((2, pad), np.float32), np.zeros((2, trim), np.float32)], 1)
    window = torch.hann_window(n_fft, periodic=True)
    outs = []
    name = sess.get_inputs()[0].name
    for i in range(0, n + pad, gen):
        x = torch.from_numpy(mp[:, i:i + chunk].copy())[None]
        X = torch.stft(x.reshape(-1, chunk), n_fft=n_fft, hop_length=hop, window=window, center=True, return_complex=True)
        X = torch.view_as_real(X).permute(0, 3, 1, 2).reshape(-1, 2, 2, n_bins, dim_t).reshape(-1, 4, n_bins, dim_t)[:, :, :dim_f]
        Y = torch.from_numpy(sess.run(None, {name: X.numpy()})[0])
        Y = torch.cat([Y, torch.zeros(Y.shape[0], 4, n_bins - dim_f, dim_t)], 2)
        Y = Y.reshape(-1, 2, 2, n_bins, dim_t).reshape(-1, 2, n_bins, dim_t).permute(0, 2, 3, 1).contiguous()
        y = torch.istft(torch.view_as_complex(Y), n_fft=n_fft, hop_length=hop, window=window, center=True).reshape(-1, 2, chunk)
        outs.append(y[0, :, trim:-trim].numpy())
    voc = np.concatenate(outs, 1)[:, :n] * comp
    p = subprocess.Popen([ffmpeg_bin(), "-y", "-loglevel", "error", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                          "-ac", "1", "-ar", "16000", out_path], stdin=subprocess.PIPE)
    p.stdin.write(voc.T.astype(np.float32).tobytes()); p.stdin.close(); p.wait()
    return out_path

_WHISPER = None

def whisper_words(cfg, audio_path, prompt=None):
    global _WHISPER
    c = cfg_full(cfg)
    from faster_whisper import WhisperModel
    if _WHISPER is None:
        try:
            _WHISPER = WhisperModel(c["whisper_model"], device="cuda", compute_type="float16")
        except Exception as e:
            log("faster-whisper GPU gagal, pakai CPU int8 (lebih lambat):", e)
            _WHISPER = WhisperModel(c["whisper_model"], device="cpu", compute_type="int8")
    audio_path = np.frombuffer(subprocess.run([ffmpeg_bin(), '-loglevel', 'error', '-i', audio_path, '-f', 'f32le', '-ac', '1', '-ar', '16000', '-'], capture_output=True).stdout, np.float32).copy()
    segs, _ = _WHISPER.transcribe(audio_path, language=c["karaoke_language"], word_timestamps=True, vad_filter=True,
                                  initial_prompt=prompt, condition_on_previous_text=False, beam_size=5)
    words, segments = [], []
    for s in segs:
        ws = [(w.word.strip(), w.start, w.end) for w in (s.words or []) if w.word.strip()]
        words += ws
        if ws:
            segments.append(ws)
    return words, segments

def free_whisper():
    global _WHISPER
    _WHISPER = None
    import gc; gc.collect()
    try:
        import torch; torch.cuda.empty_cache()
    except Exception:
        pass

def align_lyrics(lines_text, words):
    """Pasangkan teks lirik asli ke timestamp kata whisper (difflib + interpolasi)."""
    lw = [(li, w) for li, ln in enumerate(lines_text) for w in ln.split()]
    a = [norm_word(w) for _, w in lw]
    b = [norm_word(w[0]) for w in words]
    t = [None] * len(lw)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
            for k in range(i2 - i1):
                if tag == "equal" or difflib.SequenceMatcher(None, a[i1 + k], b[j1 + k]).ratio() >= 0.5:
                    t[i1 + k] = (words[j1 + k][1], words[j1 + k][2])
    anchored = sum(x is not None for x in t)
    # interpolasi kata yang tidak cocok
    idx = [i for i, x in enumerate(t) if x is not None]
    if not idx:
        return None, 0.0
    for i in range(len(t)):
        if t[i] is not None:
            continue
        prev = max([j for j in idx if j < i], default=None); nxt = min([j for j in idx if j > i], default=None)
        if prev is None:
            st = t[nxt][0] - 0.35 * (nxt - i); t[i] = (st, st + 0.3)
        elif nxt is None:
            st = t[prev][1] + 0.35 * (i - prev - 1); t[i] = (st, st + 0.3)
        else:
            a0, b0 = t[prev][1], t[nxt][0]; n = nxt - prev
            st = a0 + (b0 - a0) * (i - prev - 1 + 0.05) / n; en = a0 + (b0 - a0) * (i - prev) / n
            t[i] = (st, max(en, st + 0.05))
    out = [[] for _ in lines_text]
    last = -1e9
    for (li, w), (s, e) in zip(lw, t):
        s = max(s, last); e = max(e, s + 0.08); last = s
        out[li].append((w, s, e))
    return [ln for ln in out if ln], anchored / max(1, len(lw))

def write_lrc(lines, path):
    def ts(x):
        x = max(0, x); return f"{int(x // 60):02d}:{x % 60:05.2f}"
    with open(path, "w", encoding="utf-8") as f:
        for ln in lines:
            f.write(f"[{ts(ln[0][1])}]" + " ".join(f"<{ts(s)}>{w}" for w, s, e in ln) + "\n")

def prepare_lyrics(cfg, songs):
    c = cfg_full(cfg)
    rev = os.path.join(c["output_dir"], "lirik_review"); os.makedirs(rev, exist_ok=True)
    tmp = c["temp_dir"]
    for s in songs:
        s["lyrics"] = None
        if not c["enable_karaoke"]:
            continue
        try:
            if s["lrc"]:
                s["lyrics"] = parse_lrc(s["lrc"]); log(f"{s['title'][:30]}: lirik dari LRC ({len(s['lyrics'])} baris)")
                continue
            txt = read_lyric_txt(s["txt"]) if s["txt"] else None
            if not txt and not c["auto_transcribe_whisper"]:
                continue
            src = s["path"]
            if c["vocal_separation"]:
                try:
                    v = separate_vocals(cfg, s["path"], os.path.join(tmp, f"voc_{s['idx']:02d}.wav"))
                    if v:
                        src = v
                except Exception as e:
                    log("Pisah vokal gagal, pakai audio campuran:", repr(e)[:200])
            prompt = " ".join(txt)[:400] if txt else None
            words, segs = whisper_words(cfg, src, prompt)
            if txt:
                lines, q = align_lyrics(txt, words)
                if lines is None:
                    log(f"{s['title'][:30]}: whisper tidak menemukan vokal, lirik dilewati"); continue
                log(f"{s['title'][:30]}: lirik TXT disinkronkan ({q*100:.0f}% kata cocok)" + ("  <-- cek manual!" if q < 0.4 else ""))
            else:
                lines = segs; log(f"{s['title'][:30]}: lirik hasil transkripsi whisper ({len(lines)} baris)")
            s["lyrics"] = lines
            write_lrc(lines, os.path.join(rev, s["stem"] + ".lrc"))
        except Exception as e:
            log(f"{s['title'][:30]}: lirik gagal ->", repr(e)[:300])
    free_whisper()

def ass_color(hexc, alpha=0):
    r, g, b = hex_rgb(hexc); return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"

def write_ass(cfg, songs, i, path, t0, t1):
    """Subtitle karaoke untuk satu chunk (waktu relatif terhadap awal chunk)."""
    c = cfg_full(cfg); fs = c["karaoke_font_size"]
    def T(x):
        x = max(0.0, x); return f"{int(x // 3600)}:{int(x % 3600 // 60):02d}:{x % 60:05.2f}"
    hdr = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Kar,Poppins,{fs},{ass_color(c['accent_color'])},&H00FFFFFF,&H00101010,&H90000000,-1,0,0,0,100,100,1,0,1,4,3,2,80,80,0,1
Style: Next,Poppins,{int(fs*0.66)},&H50FFFFFF,&H50FFFFFF,&H70101010,&HA0000000,-1,0,0,0,100,100,0,0,1,3,2,2,80,80,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    for j in (i - 1, i, i + 1):
        if j < 0 or j >= len(songs) or not songs[j].get("lyrics"):
            continue
        off = songs[j]["start"]; L = songs[j]["lyrics"]
        for k, ln in enumerate(L):
            ls, le = ln[0][1] + off, ln[-1][2] + off
            nxt = L[k + 1][0][1] + off if k + 1 < len(L) else le + 2.0
            st = max(ls - 0.5, (L[k - 1][-1][2] + off) if k else ls - 0.5)
            en = min(max(le + 0.6, ls + 1.0), nxt - 0.05) if nxt - 0.05 > le else le + 0.3
            if en < t0 or st > t1:
                continue
            st = max(st, t0)          # event yang terpotong awal chunk: hitung karaoke dari awal chunk
            parts = []; cur = st
            for w, ws, we in ln:
                ws += off; we += off
                if we <= cur:
                    parts.append(f"{{\\k0}}{w} "); continue
                if ws > cur:
                    parts.append(f"{{\\k{int(round((ws - cur) * 100))}}}"); cur = ws
                d = max(1, int(round((max(we, cur + 0.05) - cur) * 100)))
                parts.append(f"{{\\kf{d}}}{w} "); cur += d / 100
            ev.append(f"Dialogue: 1,{T(st - t0)},{T(en - t0)},Kar,,0,0,0,,{{\\an2\\pos({W//2},{c['karaoke_y']})\\fad(180,220)}}" + "".join(parts).strip())
            if k + 1 < len(L) and nxt - le < 3.0:
                nt = " ".join(w for w, _, _ in L[k + 1])
                ev.append(f"Dialogue: 0,{T(st - t0)},{T(en - t0)},Next,,0,0,0,,{{\\an2\\pos({W//2},{c['karaoke_y'] + int(fs * 0.85)})\\fad(180,220)}}{nt}")
    open(path, "w", encoding="utf-8").write(hdr + "\n".join(ev) + "\n")
    return len(ev)

# ---------------------------------------------------------------- sprite UI (PIL, dibuat sekali)
def rounded_mask(w, h, r):
    from PIL import Image, ImageDraw
    m = Image.new("L", (w * 4, h * 4), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w * 4 - 1, h * 4 - 1], radius=r * 4, fill=255)
    return np.asarray(m.resize((w, h), Image.LANCZOS))

def _make_sprites_base(cfg, songs):
    from PIL import Image, ImageDraw, ImageFont
    c = cfg_full(cfg); fd = ensure_fonts(cfg)
    fb = font_path(fd, ["Poppins-Bold.ttf"]); fsb = font_path(fd, ["Poppins-SemiBold.ttf", "Poppins-Bold.ttf"]); fm = font_path(fd, ["Poppins-Medium.ttf", "Poppins-SemiBold.ttf"])
    F = lambda p, s: ImageFont.truetype(p, s) if p else ImageFont.load_default()
    n = len(songs); acc = hex_rgb(c["accent_color"])
    sp = {"pill": [], "pill_mask": []}
    # pill Now Playing: [ikon eq] 01 / 10  •  Judul
    f_num, f_tit, f_lab = F(fb, 30), F(fsb, 34), F(fm, 20)
    for s in songs:
        num = f"{s['idx']+1:02d} / {n:02d}"; tit = s["title"]
        if f_tit.getlength(tit) > 900:
            while f_tit.getlength(tit + "…") > 900: tit = tit[:-1]
            tit += "…"
        wn, wt = f_num.getlength(num), f_tit.getlength(tit)
        pw, ph = int(96 + wn + 34 + wt + 44), 104
        im = Image.new("RGBA", (pw, ph), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
        d.rounded_rectangle([0, 0, pw - 1, ph - 1], radius=ph // 2, outline=(255, 255, 255, 110), width=2)
        d.text((96, 20), "NOW PLAYING", font=f_lab, fill=acc + (255,))
        d.text((96, 44), num, font=f_num, fill=(255, 255, 255, 230))
        d.ellipse([96 + wn + 14, 62, 96 + wn + 20, 68], fill=acc + (255,))
        d.text((96 + wn + 34, 40), tit, font=f_tit, fill=(255, 255, 255, 255))
        sp["pill"].append(np.asarray(im)); sp["pill_mask"].append(rounded_mask(pw, ph, ph // 2))
    # playlist: satu lembar tinggi berisi semua judul (versi redup & terang)
    f_pl, f_pn = F(fsb, 30), F(fb, 26)
    row, lw = 66, 520
    dim = Image.new("RGBA", (lw, row * n), (0, 0, 0, 0)); bri = dim.copy()
    for k, s in enumerate(songs):
        tit = s["title"]
        while f_pl.getlength(tit) > lw - 110: tit = tit[:-2] + "…" if not tit.endswith("…") else tit[:-2] + "…"
        for im, a, ca in ((dim, 150, 120), (bri, 255, 255)):
            d = ImageDraw.Draw(im)
            d.text((28, k * row + 17), f"{k+1:02d}", font=f_pn, fill=(acc if im is bri else (255, 255, 255)) + (ca,))
            d.text((82, k * row + 13), tit, font=f_pl, fill=(255, 255, 255, a))
    sp["pl_dim"], sp["pl_bri"], sp["pl_row"] = np.asarray(dim), np.asarray(bri), row
    sp["pl_pillmask"] = rounded_mask(lw, row - 8, (row - 8) // 2)
    return sp

# ---------------------------------------------------------------- RENDER GPU
class GPURenderer:
    def __init__(self, cfg, songs, an, sprites, device):
        import torch, torch.nn.functional as F
        self.t, self.F = torch, F
        self.c = cfg_full(cfg); self.songs = songs; self.dev = device; self.fps = self.c["fps"]
        self.dt = torch.float16 if device.startswith("cuda") else torch.float32
        self.bands = torch.from_numpy(an["bands"].astype(np.float32)).to(device)
        self.pulse = an["pulse"]; self.rms = an["rms"]
        self.sp = sprites
        yy, xx = torch.meshgrid(torch.linspace(-1, 1, H, device=device), torch.linspace(-1, 1, W, device=device), indexing="ij")
        self.grid0 = torch.stack([xx * (W / H), yy], -1)[None]      # koordinat dalam satuan tinggi
        r2 = (xx ** 2 * 0.9 + yy ** 2 * 1.15)
        self.vig_r2 = r2
        self.imgs = {}
        self.overlays = []
        for name, op in self.c["particle_overlays"] or []:
            self.overlays.append((self._load_ov(name), float(op)))
        ll = self.c["light_leak"]
        self.leak = (self._load_ov(ll[0]), float(ll[1])) if ll else None
        self._spec_setup()
        self.sprite_cache = {}

    # --- aset
    def _load_ov(self, name):
        p = overlay_file(self.c, name)
        fr = load_overlay_frames(p)
        return self.t.from_numpy(fr).to(self.dev)            # (N,h,w,3) uint8 di GPU

    def _ov_frame(self, ov, fi):
        x = ov[fi % ov.shape[0]].permute(2, 0, 1)[None].to(self.dt) / 255
        return self.F.interpolate(x, size=(H, W), mode="bilinear", align_corners=False)

    def image(self, k):
        if k in self.imgs:
            return self.imgs[k]
        from PIL import Image
        p = self.songs[k]["image"]
        if p is None:
            im = np.zeros((H, W, 3), np.uint8)
        else:
            im = Image.open(p).convert("RGB")
            s = max(W * 1.2 / im.width, H * 1.2 / im.height)
            im = np.asarray(im.resize((int(im.width * s + .5), int(im.height * s + .5)), Image.LANCZOS))
        x = self.t.from_numpy(np.ascontiguousarray(im)).to(self.dev).permute(2, 0, 1)[None].to(self.dt) / 255
        rng = np.random.default_rng(1000 + k)
        z0, z1 = self.c["ken_burns_zoom"]
        if rng.random() < 0.5: z0, z1 = z1, z0
        pan = rng.uniform(-1, 1, 4) * 0.6
        self.imgs[k] = (x, z0, z1, pan)
        if len(self.imgs) > 4:
            self.imgs.pop(next(iter(self.imgs)))
        return self.imgs[k]

    def bg(self, k, t, pulse):
        x, z0, z1, pan = self.image(k)
        s = self.songs[k]; T0, T1 = s["frame0"] / self.fps, s["frame1"] / self.fps
        td = self.c["transition_duration"]
        p = np.clip((t - (T0 - td)) / max(1e-3, (T1 + td) - (T0 - td)), 0, 1)
        e = p * p * (3 - 2 * p)
        if self.c["enable_ken_burns"]:
            z = z0 + (z1 - z0) * e
        else:
            z = 1.0
        if self.c["enable_beat_pulse"]:
            z *= 1 + pulse * self.c["bass_zoom"]
        ih, iw = x.shape[2], x.shape[3]
        aspect_img = iw / ih
        # area tampak: tinggi relatif = (H/W normalisasi) — sampling dari gambar 'cover'
        cover = max((W / H) / aspect_img, 1.0)
        sy = 1.0 / (z * cover) if aspect_img >= W / H else 1.0 / z * (W / H) / aspect_img
        sx = sy * (W / H) / aspect_img
        maxpx, maxpy = max(0, 1 - sx), max(0, 1 - sy)
        cx = (pan[0] + (pan[2] - pan[0]) * e) * maxpx
        cy = (pan[1] + (pan[3] - pan[1]) * e) * maxpy
        if self.c["bass_shake"] and pulse > 0.05:
            r = np.random.default_rng(int(t * 1000))
            cx += r.uniform(-1, 1) * self.c["bass_shake"] * pulse / W * 2
            cy += r.uniform(-1, 1) * self.c["bass_shake"] * pulse / H * 2
        g = self.grid0.clone()
        g[..., 0] = g[..., 0] / (W / H) * sx + cx
        g[..., 1] = g[..., 1] * sy + cy
        return self.F.grid_sample(x, g.to(self.dt), mode="bilinear", padding_mode="reflection", align_corners=False)

    # --- spektrum
    def _spec_setup(self):
        t, dev = self.t, self.dev
        st = self.c["spectrum_style"]; nb = self.c["spectrum_bands"]
        c1 = np.array(hex_rgb(self.c["spectrum_color"]), np.float32) / 255
        c2 = np.array(hex_rgb(self.c["spectrum_color2"] or self.c["spectrum_color"]), np.float32) / 255
        self.spec_c1, self.spec_c2 = t.tensor(c1, device=dev)[:, None, None], t.tensor(c2, device=dev)[:, None, None]
        self.SH = int(self.c["spectrum_height"])
        if st in ("bars", "bars_center", "dots", "wave", "bars_mirror"):
            bx = self.c.get("spectrum_box")
            ww = int(bx[2]) if bx else (1280 if st != "wave" else 1600)
            self.spec_box = ((W - ww) // 2, H - 40 - self.SH, ww, self.SH)
            if st == "bars_mirror":
                self.spec_box = ((W - ww) // 2, H - 40 - self.SH * 2, ww, self.SH * 2)
            if bx:
                self.spec_box = tuple(int(v) for v in bx); self.SH = self.spec_box[3]
            x = t.arange(ww, device=dev)
            nbars = nb * 2 if st == "bars_center" else nb
            bw = ww / nbars
            self.col = (x / bw).long().clamp(max=nbars - 1)
            self.colmask = ((x - self.col * bw) < bw * 0.62).to(self.dt)
            if st == "bars_center":   # frekuensi rendah di tengah, cermin kiri-kanan
                half = nb
                self.col = t.where(self.col < half, half - 1 - self.col, self.col - half)
            hh = self.spec_box[3]
            self.yy = t.arange(hh, device=dev).flip(0)[:, None].to(self.dt)   # 0 di bawah
            grad = t.linspace(0, 1, hh, device=dev).flip(0)[None, :, None]
            self.spec_grad = (self.spec_c1 * (1 - grad) + self.spec_c2 * grad).to(self.dt)
        elif st == "circular":
            R = 520
            self.spec_box = ((W - R) // 2, (H - R) // 2 - 40, R, R)
            yy, xx = t.meshgrid(t.arange(R, device=dev) - R / 2, t.arange(R, device=dev) - R / 2, indexing="ij")
            self.rr = t.sqrt(xx ** 2 + yy ** 2)
            ang = (t.atan2(xx, -yy) / (2 * math.pi)) % 1.0      # 0 di atas, searah jarum jam
            a2 = t.where(ang < 0.5, ang * 2, (1 - ang) * 2)      # cermin kiri-kanan
            nbar = nb
            self.ang_idx = (a2 * nbar).long().clamp(max=nbar - 1)
            frac = (a2 * nbar) - self.ang_idx
            self.angmask = (frac < 0.6).to(self.dt)
            self.spec_grad = (self.spec_c1 * (1 - a2[None]) + self.spec_c2 * a2[None]).to(self.dt)

    def spectrum(self, f, fi, pulse):
        st = self.c["spectrum_style"]
        if st == "none":
            return f
        t, F = self.t, self.F
        lv = self.bands[min(fi, self.bands.shape[0] - 1)].to(self.dt)
        op = self.c["spectrum_opacity"]
        x0, y0, bw, bh = self.spec_box
        if st == "circular":
            r0 = 150 * (1 + 0.06 * pulse)
            h = lv[self.ang_idx] * 105 + 3
            m = ((self.rr > r0) & (self.rr < r0 + h)).to(self.dt) * self.angmask
            ring = ((self.rr - (r0 - 8)).abs() < 2.5).to(self.dt) * 0.9
            m = (m + ring).clamp(0, 1)
        else:
            if st == "wave":
                hv = F.interpolate(lv[None, None].float(), size=bw, mode="linear", align_corners=True)[0, 0].to(self.dt)
                hv = F.avg_pool1d(hv[None, None].float(), 31, 1, 15, count_include_pad=False)[0, 0].to(self.dt)
                h = hv * (bh - 6) + 3
                fill = (self.yy < h[None]).to(self.dt) * 0.45
                line = ((self.yy - h[None]).abs() < 3).to(self.dt)
                m = (fill + line).clamp(0, 1)
            elif st == "bars_mirror":
                half = bh / 2
                h = lv[self.col] * (half - 4) + 2
                m = ((self.yy - half).abs() < h[None]).to(self.dt) * self.colmask[None]
            else:
                h = lv[self.col] * (bh - 4) + 3
                m = (self.yy < h[None]).to(self.dt) * self.colmask[None]
                if st == "dots":
                    m = m * ((self.yy % 12) < 8).to(self.dt)
        m = m[None]
        # glow: blur murah lewat downsample-upsample
        g = F.interpolate(F.avg_pool2d(m[None], 8), size=m.shape[1:], mode="bilinear", align_corners=False)[0]
        reg = f[0, :, y0:y0 + bh, x0:x0 + bw]
        col = self.spec_grad
        reg = reg * (1 - m * op) + col * m * op
        reg = 1 - (1 - reg) * (1 - (col * g * (0.55 + 0.6 * pulse)).clamp(0, 1))
        f[0, :, y0:y0 + bh, x0:x0 + bw] = reg
        return f

    # --- sprite helper
    def _spr(self, key, arr):
        if key not in self.sprite_cache:
            a = self.t.from_numpy(np.ascontiguousarray(arr)).to(self.dev).to(self.dt) / 255
            self.sprite_cache[key] = a.permute(2, 0, 1) if a.dim() == 3 else a[None]
        return self.sprite_cache[key]

    def _glass(self, f, x, y, mask, alpha):
        """Efek kaca: blur + gelapkan latar di bawah mask."""
        F = self.F
        h, w = mask.shape[-2:]
        x0, y0 = max(0, x), max(0, y); x1, y1 = min(W, x + w), min(H, y + h)
        if x1 <= x0 or y1 <= y0:
            return f, None
        reg = f[0, :, y0:y1, x0:x1]
        mk = mask[:, y0 - y:y1 - y, x0 - x:x1 - x] * alpha
        bl = F.interpolate(F.avg_pool2d(reg[None], 6, ceil_mode=True), size=reg.shape[1:], mode="bilinear", align_corners=False)[0]
        bl = bl * 0.42 + 0.03
        f[0, :, y0:y1, x0:x1] = reg * (1 - mk) + bl * mk
        return f, (x0, y0, x1, y1)

    def _blit(self, f, x, y, rgba, alpha=1.0):
        h, w = rgba.shape[-2:]
        x0, y0 = max(0, x), max(0, y); x1, y1 = min(W, x + w), min(H, y + h)
        if x1 <= x0 or y1 <= y0:
            return f
        s = rgba[:, y0 - y:y1 - y, x0 - x:x1 - x]
        a = s[3:4] * alpha
        f[0, :, y0:y1, x0:x1] = f[0, :, y0:y1, x0:x1] * (1 - a) + s[:3] * a
        return f

    def pill(self, f, k, u, D, fi):
        c = self.c
        spr = self._spr(("pill", k), self.sp["pill"][k]); mk = self._spr(("pm", k), self.sp["pill_mask"][k])
        w = spr.shape[-1]
        def ease(p): p = min(max(p, 0), 1); return 1 - (1 - p) ** 3
        if c["pill_style"] == "persistent":
            x, a = 56, ease(u / 0.6)
        else:
            dur = c["pill_duration_sec"]
            pin, pout = ease((u - 0.3) / 0.7), ease((u - 0.3 - dur) / 0.6)
            x = int(-w - 20 + (w + 76) * pin - (w + 76) * pout); a = 1.0
            if pin <= 0 or pout >= 1:
                return f
        y = 54
        f, _ = self._glass(f, x, y, mk, a)
        f = self._blit(f, x, y, spr, a)
        # ikon equalizer bergerak (4 batang) di kiri pill
        lv = self.bands[min(fi, self.bands.shape[0] - 1)]
        acc = self.t.tensor(np.array(hex_rgb(c["accent_color"])) / 255, device=self.dev, dtype=self.dt)[:, None, None]
        for j, b in enumerate((2, 10, 22, 40)):
            hh = int(10 + float(lv[min(b, lv.shape[0] - 1)]) * 34)
            bx, by = x + 34 + j * 10, y + 70 - hh
            if 0 <= bx < W - 6 and by >= 0:
                f[0, :, by:y + 70, bx:bx + 6] = f[0, :, by:y + 70, bx:bx + 6] * (1 - a) + acc * a
        return f

    def playlist(self, f, k, t):
        sp = self.sp; row = sp["pl_row"]; n = len(self.songs); vis = min(self.c["playlist_visible"], n)
        dim, bri, pm = self._spr("pld", sp["pl_dim"]), self._spr("plb", sp["pl_bri"]), self._spr("plm", sp["pl_pillmask"])
        lw = dim.shape[-1]
        # posisi aktif teranimasi (pill meluncur ke lagu berikutnya saat pergantian)
        T0 = self.songs[k]["frame0"] / self.fps
        p = min(1.0, max(0.0, (t - T0) / 0.8)); e = 1 - (1 - p) ** 3
        act = (k - 1 + e) if k > 0 else 0.0
        top_idx = min(max(act - (vis - 1) / 2, 0), n - vis)
        x, y = W - lw - 50, H // 2 - vis * row // 2 - 40
        view_h = vis * row
        oy = int(round(top_idx * row))
        d = dim[:, oy:oy + view_h]; b = bri[:, oy:oy + view_h]
        # fade tepi atas/bawah
        fade = self.t.ones(view_h, device=self.dev, dtype=self.dt)
        ramp = self.t.linspace(0, 1, 30, device=self.dev, dtype=self.dt)
        if top_idx > 0.01: fade[:30] = ramp
        if top_idx < n - vis - 0.01: fade[-30:] = ramp.flip(0)
        d = d.clone(); d[3:4] *= fade[None, :, None]
        py = y + int(round((act - top_idx) * row)) + 4
        f, _ = self._glass(f, x, py, pm, 1.0)
        if "plborder" not in self.sprite_cache:
            self._spr("plborder", self._pill_border(pm))
        f = self._blit(f, x, py, self.sprite_cache["plborder"], 0.9)
        f = self._blit(f, x, y, d, 1.0)
        # teks terang hanya di dalam pill
        ph = pm.shape[-2]
        oy2 = py - y
        if 0 <= oy2 < view_h:
            hh = min(ph, view_h - oy2)
            bb = b[:, oy2:oy2 + hh].clone(); bb[3:4] *= pm[:, :hh]
            f = self._blit(f, x, py, bb, 1.0)
        return f

    def _pill_border(self, pm):
        m = pm[0].float().cpu().numpy()
        import cv2
        er = cv2.erode((m * 255).astype(np.uint8), np.ones((5, 5), np.uint8)) / 255
        edge = np.clip(m - er, 0, 1)
        rgba = np.zeros(m.shape + (4,), np.uint8); rgba[..., :3] = 255; rgba[..., 3] = (edge * 140).astype(np.uint8)
        return rgba

    def progress(self, f, u, D):
        p = min(1.0, max(0.0, u / max(D, 1e-3)))
        hb = 6; y = H - hb
        f[0, :, y:, :] = f[0, :, y:, :] * 0.6 + 0.12
        wpx = int(W * p)
        if wpx > 0:
            acc = self.t.tensor(np.array(hex_rgb(self.c["accent_color"])) / 255, device=self.dev, dtype=self.dt)[:, None, None]
            f[0, :, y:, :wpx] = acc
            g0 = max(0, wpx - 14)
            f[0, :, y - 4:y, g0:wpx] = f[0, :, y - 4:y, g0:wpx] * 0.5 + acc * 0.5
        return f

    def frame(self, fi):
        t = fi / self.fps; c = self.c
        k = next(i for i, s in enumerate(self.songs) if s["frame0"] <= fi < s["frame1"]) if fi < self.songs[-1]["frame1"] else len(self.songs) - 1
        pulse = float(self.pulse[min(fi, len(self.pulse) - 1)]) if c["enable_beat_pulse"] else 0.0
        f = self.bg(k, t, pulse)
        td = c["transition_duration"]; B1 = self.songs[k]["frame1"] / self.fps; B0 = self.songs[k]["frame0"] / self.fps
        if k + 1 < len(self.songs) and t > B1 - td / 2:
            a = (t - (B1 - td / 2)) / td; a = a * a * (3 - 2 * a)
            f = f * (1 - a) + self.bg(k + 1, t, pulse) * a
        elif k > 0 and t < B0 + td / 2:
            a = (t - (B0 - td / 2)) / td; a = a * a * (3 - 2 * a)
            f = self.bg(k - 1, t, pulse) * (1 - a) + f * a
        if c["enable_beat_pulse"] and c["bass_flash"]:
            f = f * (1 + pulse * c["bass_flash"])
        if self.leak is not None:
            o = self._ov_frame(self.leak[0], fi) * self.leak[1]
            f = 1 - (1 - f.clamp(0, 1)) * (1 - o)
        for ov, op in self.overlays:
            o = self._ov_frame(ov, fi) * op
            f = 1 - (1 - f.clamp(0, 1)) * (1 - o)
        if c["vignette"]:
            breath = 1 + 0.08 * math.sin(2 * math.pi * t / 7.0) - 0.1 * pulse
            v = (1 - c["vignette"] * breath * self.vig_r2 * 0.55).clamp(0.15, 1)
            f = f * v.to(self.dt)
        f = f.clamp(0, 1)
        s = self.songs[k]; u = t - s["start"]; D = s["duration"]
        f = self.spectrum(f, fi, pulse)
        if c["enable_playlist"] and len(self.songs) > 1:
            f = self.playlist(f, k, t)
        f = self.pill(f, k, u, D, fi)
        if c["enable_progress_bar"]:
            f = self.progress(f, u, D)
        return f.clamp(0, 1)

    def to_yuv420(self, f):
        """RGB (0..1) -> bytes YUV420p BT.709 limited (dikonversi di GPU, hemat CPU & transfer)."""
        x = f[0].float()
        r, g, b = x[0], x[1], x[2]
        y = 0.2126 * r + 0.7152 * g + 0.0722 * b
        cb = (b - y) / 1.8556; cr = (r - y) / 1.5748
        Y = (16 + 219 * y).round().clamp(0, 255).to(self.t.uint8)
        cb = self.F.avg_pool2d(cb[None, None], 2)[0, 0]; cr = self.F.avg_pool2d(cr[None, None], 2)[0, 0]
        U = (128 + 224 * cb).round().clamp(0, 255).to(self.t.uint8); V = (128 + 224 * cr).round().clamp(0, 255).to(self.t.uint8)
        return self.t.cat([Y.flatten(), U.flatten(), V.flatten()])

# ================================================================ CUKMAI LAYOUT
DEFAULTS.update({
    # identitas channel
    "channel_name": "Cukmai Music",
    "channel_tagline": "Kompilasi Lagu Santai",
    "intro_sec": 5.5,                 # sambutan nama channel di awal (0 = mati)
    "title_format": "title - artist", # nama file "Judul - Artis" ; ganti "artist - title" kalau kebalikannya
    # background (efek bass di gambar MATI)
    "bg_blur": 18,                    # radius blur background (0 = tajam)
    "bg_dim": 0.62,                   # kecerahan background (1 = asli)
    "layout_side": "kiri",            # posisi cover/vinyl + Now Playing: "kiri" (tracklist kanan) atau "kanan" (tracklist kiri, logo kiri atas)
    "output_resolution": "1080p",     # "1080p" (FHD) atau "1440p" (2K: layout digambar 1080p lalu di-upscale halus di GPU)
    "bg_video_loop": "auto",          # video background: "auto" (<=30 dtk maju-mundur, lebih panjang loop biasa), "pingpong", "loop"
    "bg_video_blur": 0,               # blur khusus video background (0 = tajam, subjek tetap kelihatan)
    "bg_video_dim": 0.85,             # kecerahan video background
    "bg_video_pingpong_max": 30,      # batas durasi (dtk) untuk mode auto -> pingpong
    "enable_beat_pulse": False, "bass_zoom": 0.0, "bass_flash": 0.0, "bass_shake": 0,
    "particle_overlays": [("bokeh", 0.30), ("dust", 0.45)],
    "light_leak": ("light_leak", 0.16),
    # kiri: cover + vinyl + now playing
    "cover_size": 400,
    "vinyl_rpm": 33,
    "show_vinyl": True,
    # hati
    "enable_hearts": True,
    "heart_color": "#FF4D7D",
    "heart_particles": True,
    # tracklist
    "enable_tracklist": True,
    "tracklist_title": "TRACKLIST",
    # logo kanan atas: "auto" = file logo.png/jpg di dataset (atau folder logo/), None = mati
    "logo_file": "auto",
    "logo_anim": "flip",              # flip (koin berputar tiap beberapa detik) | spin | none
    "logo_size": 150,
    # running text (bawah)
    "running_text": "Terima kasih sudah mendengarkan  •  Jangan lupa like, comment & subscribe",
    "running_text_color": "#FFFFFF",
    "running_text_glow": "#FFD54F",   # None = tanpa glow
    "running_text_font_size": 34,
    "running_text_speed": 120,        # piksel per detik
    # CTA greenscreen: video di folder cta/ dataset (hijau dibuang otomatis)
    "cta": "auto",                    # auto = file pertama di cta/ ; None = mati ; atau nama file
    "cta_at": ("start", "end"),       # "start", "end", atau detik (mis. 600)
    "cta_key_color": "green",         # green | blue
    # spektrum bawah (ikut beat dari audio)
    "spectrum_style": "bars_center",
    "spectrum_bands": 64,
    "spectrum_box": (60, 905, 1800, 110),
    "spectrum_opacity": 0.9,
    # UI lama dimatikan
    "enable_playlist": False, "enable_progress_bar": False,
    # lirik
    "karaoke_font_size": 52,
    "karaoke_y": 862,
})

def _ease(p):
    p = min(max(p, 0.0), 1.0); return 1 - (1 - p) ** 3

def _smooth(p):
    p = min(max(p, 0.0), 1.0); return p * p * (3 - 2 * p)

def split_title(c, title):
    if " - " in title:
        a, b = [x.strip() for x in title.split(" - ", 1)]
        return (b, a) if c.get("title_format") == "artist - title" else (a, b)
    return title, ""

def _fit(font, s, maxw):
    if font.getlength(s) <= maxw: return s
    while s and font.getlength(s + "…") > maxw: s = s[:-1]
    return s.rstrip() + "…"

def _txt(text, font, fill, shadow=150, stroke=0, stroke_fill=None, glow=None, glow_r=6, pad=None):
    """Sprite teks RGBA (numpy) dengan bayangan lembut / glow."""
    from PIL import Image, ImageDraw, ImageFilter
    pad = pad if pad is not None else (glow_r * 3 if glow else 10)
    l, t, r, b = font.getbbox(text, stroke_width=stroke)
    w, h = int(r - min(l, 0)) + pad * 2, int(b - min(t, 0)) + pad * 2
    base = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    def layer(col, blur):
        L = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(L).text((pad - min(l, 0), pad - min(t, 0)), text, font=font, fill=col, stroke_width=stroke, stroke_fill=col)
        return L.filter(ImageFilter.GaussianBlur(blur)) if blur else L
    if shadow:
        sh = layer((0, 0, 0, shadow), 4); base.alpha_composite(sh, (0, 2))
    if glow:
        g = layer(tuple(glow) + (255,), glow_r); base.alpha_composite(g); base.alpha_composite(g)
    ImageDraw.Draw(base).text((pad - min(l, 0), pad - min(t, 0)), text, font=font, fill=fill, stroke_width=stroke, stroke_fill=stroke_fill)
    return base

_STILLS = {}
def open_still(path):
    """PIL RGB dari gambar, atau 1 frame (detik ke-1) kalau file-nya video."""
    from PIL import Image
    if not is_video(path):
        return Image.open(path).convert("RGB")
    if path not in _STILLS:
        raw = subprocess.run([ffmpeg_bin(), "-loglevel", "error", "-ss", "1", "-i", path, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                             capture_output=True).stdout
        if not raw:
            raw = subprocess.run([ffmpeg_bin(), "-loglevel", "error", "-i", path, "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True).stdout
        import io
        _STILLS[path] = Image.open(io.BytesIO(raw)).convert("RGB")
    return _STILLS[path].copy()

def _square_cover(path, size, r):
    from PIL import Image, ImageDraw
    if path:
        im = open_still(path); s = min(im.size)
        im = im.crop(((im.width - s) // 2, (im.height - s) // 2, (im.width - s) // 2 + s, (im.height - s) // 2 + s)).resize((size, size), Image.LANCZOS)
    else:
        im = Image.new("RGB", (size, size), (40, 40, 48))
    rgba = im.convert("RGBA")
    if r:
        rgba.putalpha(Image.fromarray(rounded_mask(size, size, r)))
        ImageDraw.Draw(rgba).rounded_rectangle([1, 1, size - 2, size - 2], radius=r, outline=(255, 255, 255, 90), width=2)
    return rgba

def _vinyl(V, label, accent):
    """Piringan hitam (bagian yang berputar) + kilap statis terpisah."""
    from PIL import Image, ImageDraw, ImageFilter, ImageChops
    S = V * 2
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    d.ellipse([0, 0, S - 1, S - 1], fill=(13, 13, 15, 255))
    for i, r in enumerate(range(int(S * 0.19), S // 2 - 6, 5)):
        d.ellipse([S / 2 - r, S / 2 - r, S / 2 + r, S / 2 + r], outline=(34, 34, 38, 255) if i % 2 else (22, 22, 25, 255), width=2)
    d.ellipse([3, 3, S - 4, S - 4], outline=(70, 70, 78, 255), width=5)
    L = int(S * 0.36)
    if label is not None:
        lab = label.convert("RGB").resize((L, L), Image.LANCZOS)
    else:
        lab = Image.new("RGB", (L, L), accent)
    m = Image.new("L", (L, L), 0); ImageDraw.Draw(m).ellipse([0, 0, L - 1, L - 1], fill=255)
    im.paste(lab, ((S - L) // 2, (S - L) // 2), m)
    # tanda kecil di label supaya putaran kelihatan
    d.ellipse([S / 2 - L * 0.42, S / 2 - 9, S / 2 - L * 0.42 + 18, S / 2 + 9], fill=(255, 255, 255, 170))
    h = int(S * 0.028); d.ellipse([S / 2 - h, S / 2 - h, S / 2 + h, S / 2 + h], fill=(8, 8, 8, 255))
    disc = im.resize((V, V), Image.LANCZOS)
    sh = Image.new("L", (S, S), 0); ds = ImageDraw.Draw(sh)
    ds.pieslice([0, 0, S - 1, S - 1], 205, 240, fill=70); ds.pieslice([0, 0, S - 1, S - 1], 25, 60, fill=40)
    hole = Image.new("L", (S, S), 255); ImageDraw.Draw(hole).ellipse([S / 2 - L / 2, S / 2 - L / 2, S / 2 + L / 2, S / 2 + L / 2], fill=0)
    sh = ImageChops.multiply(sh, hole).filter(ImageFilter.GaussianBlur(S * 0.025))
    sheen = Image.new("RGBA", (S, S), (255, 255, 255, 0)); sheen.putalpha(sh)
    return disc, sheen.resize((V, V), Image.LANCZOS)

def _heart(size, fill=None, outline=None, width=3):
    from PIL import Image, ImageDraw
    S = size * 4; tt = np.linspace(0, 2 * np.pi, 120)
    x = 16 * np.sin(tt) ** 3; y = -(13 * np.cos(tt) - 5 * np.cos(2 * tt) - 2 * np.cos(3 * tt) - np.cos(4 * tt))
    x = (x + 17) / 34 * (S - 1); y = (y + 15.5) / 31 * (S - 1)
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    pts = list(zip(x.tolist(), y.tolist()))
    if fill: d.polygon(pts, fill=fill)
    if outline: d.line(pts + [pts[0]], fill=outline, width=width * 4, joint="curve")
    return im.resize((size, size), Image.LANCZOS)

def find_logo(c):
    if not c.get("logo_file"):
        return None
    root = c["input_dir"]
    if c["logo_file"] != "auto":
        p = c["logo_file"] if os.path.isabs(c["logo_file"]) else os.path.join(root, c["logo_file"])
        return p if os.path.exists(p) else None
    cands = glob.glob(os.path.join(root, "logo.*")) + glob.glob(os.path.join(root, "**", "logo", "*"), recursive=True) + \
        glob.glob(os.path.join(root, "**", "logo.*"), recursive=True)
    cands = [p for p in cands if p.lower().endswith(IMG_EXT)]
    return sorted(cands, key=len)[0] if cands else None

def is_right(c):
    return str(c.get("layout_side", "kiri")).lower() in ("kanan", "right")

def tracklist_geom(n, right=False):
    rows = max(1, math.ceil(n / 2)); rh = 58 if rows <= 8 else max(30, int(470 / rows))
    w = 840; h = 78 + rows * rh + 26; x0 = 1000; y0 = max(222, int(470 - h / 2))
    if right: x0 = W - x0 - w
    return {"rows": rows, "rh": rh, "w": w, "h": h, "x0": x0, "y0": y0, "colw": 410}

def make_ui(cfg, songs):
    from PIL import Image, ImageDraw, ImageFont
    c = cfg_full(cfg); fd = ensure_fonts(cfg); n = len(songs)
    F = lambda names, s: (lambda p: ImageFont.truetype(p, s) if p else ImageFont.load_default())(font_path(fd, names))
    fB = ["Poppins-Bold.ttf"]; fS = ["Poppins-SemiBold.ttf", "Poppins-Bold.ttf"]; fM = ["Poppins-Medium.ttf", "Poppins-SemiBold.ttf"]
    acc = hex_rgb(c["accent_color"]); hc = hex_rgb(c["heart_color"]); A = np.asarray
    ui = {"cover": [], "cover_shadow": None, "vinyl": [], "np": []}
    cs = int(c["cover_size"]); V = int(cs * 0.95)
    from PIL import ImageFilter
    shd = Image.new("L", (cs + 90, cs + 90), 0); ImageDraw.Draw(shd).rounded_rectangle([45, 52, cs + 45, cs + 52], radius=26, fill=190)
    shd = shd.filter(ImageFilter.GaussianBlur(18)); shim = Image.new("RGBA", shd.size, (0, 0, 0, 0)); shim.putalpha(shd)
    ui["cover_shadow"] = A(shim)
    f_lab, f_tit, f_art = F(fS, 24), F(fB, 54), F(fM, 32)
    for s in songs:
        cov = _square_cover(s["image"], cs, 26); ui["cover"].append(A(cov))
        disc, sheen = _vinyl(V, _square_cover(s["image"], 300, 0), acc)
        ui["vinyl"].append(A(disc)); ui["sheen"] = A(sheen)
        tit, art = split_title(c, s["title"])
        im = Image.new("RGBA", (800, 170), (0, 0, 0, 0)); RA = is_right(c)
        X = (lambda w: 800 - w) if RA else (lambda w: 0)          # rata kanan kalau layout di kanan
        lab = _txt("NOW PLAYING", f_lab, acc + (255,)); num = _txt(f"•  {s['idx']+1:02d} / {n:02d}", f_lab, (255, 255, 255, 200))
        lx = X(lab.width - 6 + num.width); im.alpha_composite(lab, (lx, 0)); im.alpha_composite(num, (lx + lab.width - 6, 0))
        tt = _txt(_fit(f_tit, tit, 760), f_tit, (255, 255, 255, 255)); im.alpha_composite(tt, (X(tt.width), 30))
        if art:
            at = _txt(_fit(f_art, art, 760), f_art, (255, 255, 255, 200)); im.alpha_composite(at, (X(at.width), 104))
        ui["np"].append(A(im))
    # hati: isi & garis di beberapa skala (untuk denyut), partikel kecil
    ui["heart_scales"] = [1.0 + 0.05 * i for i in range(8)]
    ui["heart_full"] = [A(_heart(int(40 * k), fill=hc + (255,))) for k in ui["heart_scales"]]
    ui["heart_empty"] = [A(_heart(int(40 * k), outline=(255, 255, 255, 230), width=3)) for k in ui["heart_scales"]]
    ui["heart_small"] = [A(_heart(sz, fill=hc + (235,))) for sz in (16, 20, 24, 30)]
    ui["knob"] = A(_heart(1, fill=(0, 0, 0, 0)))  # placeholder
    kn = Image.new("RGBA", (22, 22), (0, 0, 0, 0)); ImageDraw.Draw(kn).ellipse([1, 1, 20, 20], fill=(255, 255, 255, 255)); ui["knob"] = A(kn)
    # tracklist
    g = tracklist_geom(n, is_right(c)); ui["tl_geom"] = g
    ui["tl_panel"] = rounded_mask(g["w"], g["h"], 28)
    hd = Image.new("RGBA", (g["w"] - 60, 56), (0, 0, 0, 0))
    ht = _txt(c["tracklist_title"], F(fB, 28), acc + (255,), shadow=0, pad=4); hd.alpha_composite(ht, (0, 6))
    cnt = _txt(f"{n} lagu", F(fM, 22), (255, 255, 255, 170), shadow=0, pad=4); hd.alpha_composite(cnt, (hd.width - cnt.width, 10))
    ImageDraw.Draw(hd).line([0, 52, hd.width, 52], fill=(255, 255, 255, 60), width=2)
    ui["tl_head"] = A(hd)
    f_n, f_t = F(fB, 24), F(fS, 25 if g["rh"] >= 50 else max(15, int(g["rh"] * 0.5)))
    ui["tl_dim"], ui["tl_bri"] = [], []
    for k, s in enumerate(songs):
        tit, art = split_title(c, s["title"])
        for lst, a, numc in ((ui["tl_dim"], 175, (255, 255, 255, 150)), (ui["tl_bri"], 255, acc + (255,))):
            im = Image.new("RGBA", (g["colw"] - 10, g["rh"] - 6), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
            yy = (im.height - 30) // 2
            d.text((16, yy), f"{k+1:02d}", font=f_n, fill=numc)
            d.text((60, yy - 1), _fit(f_t, tit, g["colw"] - 120), font=f_t, fill=(255, 255, 255, a))
            lst.append(A(im))
    hl = Image.new("RGBA", (g["colw"] - 10, g["rh"] - 6), (0, 0, 0, 0))
    ImageDraw.Draw(hl).rounded_rectangle([0, 0, hl.width - 1, hl.height - 1], radius=(hl.height - 1) // 2, fill=acc + (60,), outline=acc + (210,), width=2)
    ui["tl_hl"] = A(hl)
    # logo
    lp = find_logo(c); ls = int(c["logo_size"])
    if lp:
        lg = Image.open(lp).convert("RGBA"); lg.thumbnail((ls, ls), Image.LANCZOS)
        canvas = Image.new("RGBA", (ls, ls), (0, 0, 0, 0)); canvas.alpha_composite(lg, ((ls - lg.width) // 2, (ls - lg.height) // 2)); lg = canvas
    else:
        lg = Image.new("RGBA", (ls * 2, ls * 2), (0, 0, 0, 0)); d = ImageDraw.Draw(lg)
        d.ellipse([6, 6, ls * 2 - 7, ls * 2 - 7], fill=(15, 15, 20, 200), outline=acc + (255,), width=10)
        ini = "".join(w[0] for w in c["channel_name"].split()[:2]).upper() or "C"
        fi = F(fB, int(ls * 0.8)); tw = fi.getlength(ini); bb = fi.getbbox(ini)
        d.text(((ls * 2 - tw) / 2, (ls * 2 - (bb[3] + bb[1])) / 2), ini, font=fi, fill=(255, 255, 255, 255))
        lg = lg.resize((ls, ls), Image.LANCZOS)
    ui["logo"] = A(lg); ui["logo_img"] = lg
    # running text
    if c.get("running_text"):
        fr = F(fS, int(c["running_text_font_size"]))
        unit = c["running_text"].strip() + "          "
        gl = hex_rgb(c["running_text_glow"]) if c.get("running_text_glow") else None
        ui["rt"] = A(_txt(unit, fr, hex_rgb(c["running_text_color"]) + (255,), shadow=120, glow=gl, glow_r=7, pad=16))
    # sambutan channel
    gv = 300
    disc, sheen = _vinyl(gv, lg.convert("RGB") if lp else None, acc)
    ui["g_vinyl"], ui["g_sheen"] = A(disc), A(sheen)
    dark = tuple(int(v * 0.45) for v in acc)
    ui["g_name"] = A(_txt(c["channel_name"], F(fB, 104), (255, 255, 255, 255), shadow=160, stroke=5, stroke_fill=dark + (255,), pad=16))
    ui["g_tag"] = A(_txt(c["channel_tagline"], F(fS, 44), (255, 255, 255, 240), shadow=160, pad=10)) if c.get("channel_tagline") else None
    return ui

def make_sprites(cfg, songs):
    sp = _make_sprites_base(cfg, songs)
    sp["ui"] = make_ui(cfg, songs)
    return sp

def load_cta(c):
    """Kembalikan list (path) video CTA greenscreen dari folder cta/ dataset."""
    if not c.get("cta"):
        return None
    d = find_dir(c["input_dir"], "cta")
    files = sorted([p for p in glob.glob(os.path.join(d or "", "*")) if p.lower().endswith((".mp4", ".mov", ".webm", ".mkv"))], key=nat_key)
    if c["cta"] != "auto":
        files = [p for p in files if os.path.basename(p) == c["cta"] or os.path.splitext(os.path.basename(p))[0] == c["cta"]]
    return files[0] if files else None

class CukmaiRenderer(GPURenderer):
    def __init__(self, cfg, songs, an, sprites, device):
        super().__init__(cfg, songs, an, sprites, device)
        self.ui = sprites["ui"]; self.tcache = {}; self.fd = ensure_fonts(cfg)
        self.total_frames = songs[-1]["frame1"]
        self.pulse_raw = an["pulse"]
        self.acc = self.t.tensor(np.array(hex_rgb(self.c["accent_color"])) / 255, device=self.dev, dtype=self.dt)[:, None, None]
        self._setup_cta()

    # --- background video: pendek = maju-mundur (pingpong) di RAM, panjang = di-stream ffmpeg lalu diulang
    def _vid_mode(self, path):
        d = probe_duration(path); m = self.c.get("bg_video_loop", "auto")
        if m not in ("pingpong", "loop"):
            m = "pingpong" if d <= float(self.c.get("bg_video_pingpong_max", 30)) else "loop"
        if m == "pingpong" and d > 60: m = "loop"          # jaga RAM: maju-mundur hanya untuk klip pendek
        return m, d

    def _vid_cmd(self, path, start=0.0, loop=False):
        bl = float(self.c.get("bg_video_blur") or 0)
        vw, vh = (1920, 1080) if bl == 0 and not getattr(self, "_vid_small", False) else (1280, 720)
        vf = f"scale={vw}:{vh}:force_original_aspect_ratio=increase,crop={vw}:{vh},fps={self.fps}"
        if bl: vf += f",gblur=sigma={bl * vw / 2304:.2f}"
        cmd = [ffmpeg_bin(), "-loglevel", "error"] + (["-stream_loop", "-1"] if loop else []) + \
              (["-ss", f"{start:.3f}"] if start > 0 else []) + ["-i", path, "-vf", vf, "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        return cmd, vw, vh

    def _vid_get(self, k):
        if not hasattr(self, "vids"): self.vids = {}
        v = self.vids.get(k)
        if v is None:
            path = self.songs[k]["image"]; mode, dur = self._vid_mode(path)
            v = {"path": path, "mode": mode, "dur": dur, "proc": None, "pos": -1}
            if mode == "pingpong":
                self._vid_small = True                      # klip pendek disimpan 720p supaya hemat RAM
                cmd, vw, vh = self._vid_cmd(path); self._vid_small = False
                raw = subprocess.run(cmd, capture_output=True).stdout; n = len(raw) // (vw * vh * 3)
                v["frames"] = np.frombuffer(raw[:n * vw * vh * 3], np.uint8).reshape(n, vh, vw, 3)
                if n == 0: raise RuntimeError(f"Video background tidak bisa dibaca: {path}")
            self.vids[k] = v
            for old in [j for j in self.vids if abs(j - k) > 1]:     # simpan maksimal lagu sekarang + tetangga
                self._vid_close(self.vids.pop(old))
        return v

    def _vid_close(self, v):
        if v.get("proc"):
            try: v["proc"].kill()
            except Exception: pass
            v["proc"] = None

    def _vid_frame(self, k, t):
        v = self._vid_get(k); s = self.songs[k]
        t0 = s["frame0"] / self.fps - self.c["transition_duration"]
        li = max(0, int(round((t - t0) * self.fps)))
        if v["mode"] == "pingpong":
            n = v["frames"].shape[0]; per = max(1, 2 * n - 2)
            q = li % per; idx = q if q < n else per - q
            fr = v["frames"][idx]
        else:
            # stream ffmpeg dengan -stream_loop: frame terus mengalir & otomatis mengulang; maju berurutan = tanpa seek
            nloop = max(1, int(v["dur"] * self.fps))
            if v["proc"] is None or li < v["pos"] or li > v["pos"] + self.fps * 10:
                self._vid_close(v)
                cmd, vw, vh = self._vid_cmd(v["path"], (li % nloop) / self.fps, loop=True)
                v["proc"] = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=vw * vh * 3 * 4)
                v["wh"] = (vw, vh); v["pos"] = li - 1; v["last"] = None
            vw, vh = v["wh"]; fb = vw * vh * 3
            while v["pos"] < li:
                b = v["proc"].stdout.read(fb)
                if len(b) < fb: break
                v["last"] = np.frombuffer(b, np.uint8).reshape(vh, vw, 3); v["pos"] += 1
            v["pos"] = li
            fr = v["last"] if v["last"] is not None else np.zeros((vh, vw, 3), np.uint8)
        x = self.t.from_numpy(np.ascontiguousarray(fr)).to(self.dev).permute(2, 0, 1)[None].to(self.dt) / 255
        if x.shape[2] != H:
            x = self.F.interpolate(x, size=(H, W), mode="bilinear", align_corners=False)
        return x * float(self.c.get("bg_video_dim", 0.85))

    def bg(self, k, t, pulse):
        if is_video(self.songs[k]["image"]):
            return self._vid_frame(k, t)
        return super().bg(k, t, pulse)

    # --- background: blur + gelap, tanpa efek bass
    def image(self, k):
        if k in self.imgs:
            return self.imgs[k]
        from PIL import Image, ImageFilter, ImageEnhance
        p = self.songs[k]["image"]
        if p is None:
            im = np.zeros((H, W, 3), np.uint8)
        else:
            im = Image.open(p).convert("RGB")
            s = max(W * 1.2 / im.width, H * 1.2 / im.height)
            im = im.resize((int(im.width * s + .5), int(im.height * s + .5)), Image.LANCZOS)
            if self.c["bg_blur"]:
                im = im.filter(ImageFilter.GaussianBlur(self.c["bg_blur"]))
            im = np.asarray(ImageEnhance.Brightness(im).enhance(self.c["bg_dim"]))
        x = self.t.from_numpy(np.ascontiguousarray(im)).to(self.dev).permute(2, 0, 1)[None].to(self.dt) / 255
        rng = np.random.default_rng(1000 + k)
        z0, z1 = self.c["ken_burns_zoom"]
        if rng.random() < 0.5: z0, z1 = z1, z0
        pan = rng.uniform(-1, 1, 4) * 0.6
        self.imgs[k] = (x, z0, z1, pan)
        if len(self.imgs) > 4:
            self.imgs.pop(next(iter(self.imgs)))
        return self.imgs[k]

    # --- helper
    def _rot(self, spr, ang=0.0, sx=1.0):
        """Putar sprite (4,h,w) sebesar ang (radian) dan/atau pipihkan horizontal (flip koin)."""
        F, t = self.F, self.t
        sx = max(abs(sx), 0.03)
        ca, sa = math.cos(ang), math.sin(ang)
        th = t.tensor([[ca / sx, -sa, 0.0], [sa / sx, ca, 0.0]], device=self.dev, dtype=t.float32)[None]
        x = spr[None].float()
        g = F.affine_grid(th, x.shape, align_corners=False)
        return F.grid_sample(x, g, mode="bilinear", padding_mode="zeros", align_corners=False)[0].to(self.dt)

    def _text_spr(self, s, size=26, alpha=230):
        key = (s, size, alpha)
        if key not in self.tcache:
            from PIL import ImageFont
            p = font_path(self.fd, ["Poppins-SemiBold.ttf", "Poppins-Bold.ttf"])
            f = ImageFont.truetype(p, size) if p else ImageFont.load_default()
            self.tcache[key] = self._spr(("txt",) + key, np.asarray(_txt(s, f, (255, 255, 255, alpha), shadow=120, pad=6)))
        return self.tcache[key]

    def _song_alpha(self, k, t):
        """Daftar (indeks lagu, alpha) yang tampil di saat t (crossfade antar lagu)."""
        td = self.c["transition_duration"]; s = self.songs[k]
        B0, B1 = s["frame0"] / self.fps, s["frame1"] / self.fps
        if k + 1 < len(self.songs) and t > B1 - td / 2:
            a = _smooth((t - (B1 - td / 2)) / td); return [(k, 1 - a), (k + 1, a)]
        if k > 0 and t < B0 + td / 2:
            a = _smooth((t - (B0 - td / 2)) / td); return [(k - 1, 1 - a), (k, a)]
        return [(k, 1.0)]

    # --- kiri: cover + vinyl + now playing + timeline + hati
    def left_block(self, f, k, t, ui_a, fi, pulse):
        c, U = self.c, self.ui
        cs = int(c["cover_size"]); RA = is_right(c); cy0 = 108
        cx0 = W - 120 - cs if RA else 120                              # posisi cover (kiri / kanan)
        bx = W - 122 - 640 if RA else 122                               # awal timeline (lebar 640)
        for j, a in self._song_alpha(k, t):
            a *= ui_a
            if a <= 0.01: continue
            s = self.songs[j]; B0 = s["frame0"] / self.fps
            if c["show_vinyl"]:
                vin = self._spr(("vin", j), U["vinyl"][j]); V = vin.shape[-1]
                slide = 0.25 + 0.75 * _ease((t - B0 + 0.3) / 1.4)
                ang = -2 * math.pi * c["vinyl_rpm"] / 60 * t
                vx = int(cx0 + cs / 2 - V / 2 + (-1 if RA else 1) * slide * cs * 0.52); vy = int(cy0 + cs / 2 - V / 2)
                f = self._blit(f, vx, vy, self._rot(vin, ang), a)
                f = self._blit(f, vx, vy, self._spr("sheen", U["sheen"]), a * 0.9)
            f = self._blit(f, cx0 - 45, cy0 - 45, self._spr("cshadow", U["cover_shadow"]), a)
            f = self._blit(f, cx0, cy0, self._spr(("cov", j), U["cover"][j]), a)
            f = self._blit(f, (W - 110 - 800) if RA else cx0 - 10, cy0 + cs + 24, self._spr(("np", j), U["np"][j]), a)
        # timeline lagu aktif
        s = self.songs[k]; D = s["duration"]; u = min(max(t - s["start"], 0.0), D)
        by, bw = cy0 + cs + 200, 640
        if ui_a > 0.01:
            reg = f[0, :, by:by + 6, bx:bx + bw]; f[0, :, by:by + 6, bx:bx + bw] = reg * (1 - 0.35 * ui_a) + 0.35 * ui_a
            wpx = int(bw * u / max(D, 1e-3))
            if wpx > 0:
                f[0, :, by:by + 6, bx:bx + wpx] = f[0, :, by:by + 6, bx:bx + wpx] * (1 - ui_a) + self.acc * ui_a
            f = self._blit(f, bx + wpx - 11, by - 8, self._spr("knob", U["knob"]), ui_a)
            t1 = self._text_spr(fmt_ts(u)); t2 = self._text_spr(fmt_ts(D))
            f = self._blit(f, bx - 6, by + 14, t1, ui_a)
            f = self._blit(f, bx + bw - t2.shape[-1] + 6, by + 14, t2, ui_a)
        # hati: terisi sesuai progres lagu, berdenyut ikut beat
        if c["enable_hearts"] and ui_a > 0.01:
            nfill = min(5, int(u / max(D, 1e-3) * 5 + 1))
            hy = by + 66
            si = min(len(U["heart_scales"]) - 1, int(round(pulse * 7)))
            for i in range(5):
                arr = U["heart_full"][si] if i < nfill else U["heart_empty"][si if i < nfill else 0]
                spr = self._spr(("heart", i < nfill, si if i < nfill else 0), arr)
                hx0 = bx + bw - 5 * 56 + 16 if RA else bx               # hati rata kanan kalau layout di kanan
                hs = spr.shape[-1]; x = hx0 + i * 56 + 20 - hs // 2; y = hy + 20 - hs // 2
                f = self._blit(f, x, y, spr, ui_a)
            if c["heart_particles"]:
                N, L = 9, 3.2
                for i in range(N):
                    ph = i / N * L; age = ((t + ph) % L) / L; cyc = int((t + ph) // L)
                    r = np.random.default_rng(i * 7919 + cyc)
                    sz = int(r.integers(0, 4)); spr = self._spr(("hs", sz), U["heart_small"][sz])
                    px0 = (W - 730) if RA else 400
                    x = int(px0 + r.uniform(0, 330) + 12 * math.sin(6.283 * (age * 1.5 + r.random())))
                    y = int(hy + 30 - age * 85)
                    al = math.sin(math.pi * age) ** 1.2 * 0.85 * ui_a
                    f = self._blit(f, x, y, spr, al)
        return f

    # --- kanan: tracklist 2 kolom
    def tracklist(self, f, k, t, ui_a, fi):
        U = self.ui; g = U["tl_geom"]
        if ui_a <= 0.01: return f
        pm = self._spr("tlpanel", U["tl_panel"])
        f, _ = self._glass(f, g["x0"], g["y0"], pm, 0.85 * ui_a)
        f = self._blit(f, g["x0"] + 30, g["y0"] + 14, self._spr("tlhead", U["tl_head"]), ui_a)
        alphas = dict(self._song_alpha(k, t))
        for j in range(len(self.songs)):
            col, row = divmod(j, g["rows"])
            x = g["x0"] + 20 + col * g["colw"]; y = g["y0"] + 78 + row * g["rh"]
            a = alphas.get(j, 0.0)
            if a > 0.01:
                f = self._blit(f, x, y, self._spr("tlhl", U["tl_hl"]), a * ui_a)
            f = self._blit(f, x, y, self._spr(("tld", j), U["tl_dim"][j]), (1 - a) * ui_a)
            if a > 0.01:
                f = self._blit(f, x, y, self._spr(("tlb", j), U["tl_bri"][j]), a * ui_a)
                lv = self.bands[min(fi, self.bands.shape[0] - 1)]
                hh = g["rh"] - 6
                for q, b in enumerate((3, 12, 26)):
                    bh = int(6 + float(lv[min(b, lv.shape[0] - 1)]) * (hh - 22))
                    ex = x + g["colw"] - 46 + q * 9; ey = y + hh // 2 + 10
                    f[0, :, ey - bh:ey, ex:ex + 5] = f[0, :, ey - bh:ey, ex:ex + 5] * (1 - a * ui_a) + self.acc * a * ui_a
        return f

    # --- logo kanan atas
    def logo(self, f, t, ui_a):
        if ui_a <= 0.01 or self.ui.get("logo") is None: return f
        spr = self._spr("logo", self.ui["logo"]); ls = spr.shape[-1]
        m = self.c["logo_anim"]
        if m == "spin":
            spr = self._rot(spr, ang=2 * math.pi * t / 8.0)
        elif m == "flip":
            ph = t % 6.0
            if ph < 1.2:
                spr = self._rot(spr, sx=math.cos(math.pi * 2 * _smooth(ph / 1.2)))
        return self._blit(f, 60 if is_right(self.c) else W - 60 - ls, 46, spr, ui_a)

    # --- running text bawah
    def running_text(self, f, t, ui_a):
        if ui_a <= 0.01 or "rt" not in self.ui: return f
        spr = self._spr("rt", self.ui["rt"]); h, uw = spr.shape[-2:]
        band = 58; y0 = H - band
        f[0, :, y0:, :] = f[0, :, y0:, :] * (1 - 0.45 * ui_a)
        f[0, :, y0:y0 + 2, :] = f[0, :, y0:y0 + 2, :] * (1 - 0.5 * ui_a) + self.acc * 0.5 * ui_a
        off = (t * self.c["running_text_speed"]) % uw
        x = int(-off)
        while x < W:
            f = self._blit(f, x, y0 + (band - h) // 2 + 2, spr, ui_a); x += uw
        return f

    # --- sambutan nama channel
    def greeting(self, f, t):
        it = self.c["intro_sec"]
        if not it or t > it: return f
        U = self.ui
        out = 1 - _smooth((t - (it - 0.9)) / 0.9)
        f = f * (1 - 0.35 * out)
        vin = self._spr("gvin", U["g_vinyl"]); gv = vin.shape[-1]
        name = self._spr("gname", U["g_name"]); tag = self._spr("gtag", U["g_tag"]) if U["g_tag"] is not None else None
        tw = max(name.shape[-1], tag.shape[-1] if tag is not None else 0)
        total = gv + 40 + tw; x0 = (W - total) // 2; cy = H // 2 - 10
        a_v = _ease(t / 0.8) * out
        f = self._blit(f, x0, cy - gv // 2, self._rot(vin, -2 * math.pi * 0.55 * t), a_v)
        f = self._blit(f, x0, cy - gv // 2, self._spr("gsheen", U["g_sheen"]), a_v * 0.9)
        tx = x0 + gv + 40
        pn = _ease((t - 0.35) / 0.8)
        f = self._blit(f, tx, cy - name.shape[-2] - 4 + int(30 * (1 - pn)), name, pn * out)
        ul = _ease((t - 0.9) / 0.8)
        if ul > 0:
            wl = int(tw * ul); y = cy + 4
            f[0, :, y:y + 5, tx + 14:tx + 14 + wl] = f[0, :, y:y + 5, tx + 14:tx + 14 + wl] * (1 - out) + out
        if tag is not None:
            rv = _smooth((t - 1.4) / 1.3); wv = int(tag.shape[-1] * rv)
            if wv > 0:
                f = self._blit(f, tx, cy + 18, tag[:, :, :wv], out)
        return f

    # --- CTA greenscreen
    def _setup_cta(self):
        self.cta = None
        p = load_cta(self.c)
        if not p: return
        fr = load_overlay_frames(p, size=(960, 540)).astype(np.float32) / 255
        r, g, b = fr[..., 0], fr[..., 1], fr[..., 2]
        if self.c.get("cta_key_color") == "blue":
            key = b - np.maximum(r, g); fr[..., 2] = np.minimum(b, np.maximum(r, g))
        else:
            key = g - np.maximum(r, b); fr[..., 1] = np.minimum(g, np.maximum(r, b))
        al = 1 - np.clip((key - 0.08) / 0.22, 0, 1)
        rgba = np.concatenate([fr, al[..., None]], -1)
        self.cta = self.t.from_numpy((rgba * 255).astype(np.uint8)).to(self.dev)      # (N,540,960,4)
        n = self.cta.shape[0]; dur = n / 30.0; tot = self.total_frames / self.fps
        starts = []
        for a in self.c.get("cta_at") or ():
            if a == "start": starts.append((self.c["intro_sec"] or 0) + 1.0)
            elif a == "end": starts.append(max(0.0, tot - dur - 3.0))
            else: starts.append(float(a))
        self.cta_starts = starts; self.cta_dur = dur
        log(f"CTA: {os.path.basename(p)} ({dur:.1f} dtk) di {', '.join(fmt_ts(s) for s in starts)}")

    def cta_layer(self, f, t):
        if self.cta is None: return f
        for s0 in self.cta_starts:
            if s0 <= t < s0 + self.cta_dur:
                i = min(int((t - s0) * 30), self.cta.shape[0] - 1)
                x = self.cta[i].permute(2, 0, 1)[None].to(self.dt) / 255
                x = self.F.interpolate(x, size=(H, W), mode="bilinear", align_corners=False)[0]
                a = x[3:4]; f[0] = f[0] * (1 - a) + x[:3] * a
        return f

    def frame(self, fi):
        t = fi / self.fps; c = self.c
        k = next(i for i, s in enumerate(self.songs) if s["frame0"] <= fi < s["frame1"]) if fi < self.songs[-1]["frame1"] else len(self.songs) - 1
        pulse = float(self.pulse_raw[min(fi, len(self.pulse_raw) - 1)])
        it = c["intro_sec"] or 0
        ui_a = _smooth((t - (it - 0.6)) / 0.9) if it else 1.0
        f = self.bg(k, t, 0.0)
        for j, a in self._song_alpha(k, t):
            if j != k:
                f = f * (1 - a) + self.bg(j, t, 0.0) * a if j > k else self.bg(j, t, 0.0) * a + f * (1 - a)
        if self.leak is not None:
            o = self._ov_frame(self.leak[0], fi) * self.leak[1]
            f = 1 - (1 - f.clamp(0, 1)) * (1 - o)
        for ov, op in self.overlays:
            o = self._ov_frame(ov, fi) * op
            f = 1 - (1 - f.clamp(0, 1)) * (1 - o)
        if c["vignette"]:
            v = (1 - c["vignette"] * self.vig_r2 * 0.55).clamp(0.15, 1)
            f = f * v.to(self.dt)
        f = f.clamp(0, 1)
        if c["spectrum_style"] != "none" and ui_a > 0.01:
            if ui_a < 0.999:
                g = self.spectrum(f.clone(), fi, pulse); f = f + (g - f) * ui_a
            else:
                f = self.spectrum(f, fi, pulse)
        f = self.left_block(f, k, t, ui_a, fi, pulse)
        if c["enable_tracklist"]:
            f = self.tracklist(f, k, t, ui_a, fi)
        f = self.logo(f, t, ui_a)
        f = self.running_text(f, t, ui_a)
        f = self.greeting(f, t)
        f = self.cta_layer(f, t)
        return f.clamp(0, 1)

def render_frames_png(cfg, times, out_dir=None):
    """Simpan beberapa frame sebagai JPG untuk cek tampilan cepat (tanpa encode video)."""
    import torch
    from PIL import Image
    c = cfg_full(cfg); st, an = _load(cfg); songs = st["songs"]
    out_dir = out_dir or c["output_dir"]; os.makedirs(out_dir, exist_ok=True)
    R = CukmaiRenderer(cfg, songs, an, make_sprites(cfg, songs), "cuda:0" if _cuda() else "cpu")
    paths = []
    with torch.inference_mode():
        for tt in times:
            fi = min(int(tt * c["fps"]), songs[-1]["frame1"] - 1)
            x = (R.frame(fi)[0].float().permute(1, 2, 0).cpu().numpy() * 255).round().astype(np.uint8)
            p = os.path.join(out_dir, f"frame_{tt:07.1f}.jpg"); Image.fromarray(x).save(p, quality=92); paths.append(p)
    return paths

def render_batch(projects, base_cfg, cleanup=True):
    """Render banyak proyek dalam satu sesi (maks ~10).
    GPU dipakai 1 proyek sekaligus (2 GPU membagi lagu-lagunya). Persiapan proyek berikutnya (pisah vokal, whisper,
    analisis) jalan bersamaan di latar selama proyek sekarang dirender, jadi waktu tunggu tumpang tindih.
    projects: list dict override, mis. [{"input_dir": "/kaggle/input/proyek-a", "output_name": "mix_a.mp4"}]"""
    import concurrent.futures as cf
    cfgs = []
    for i, ov in enumerate(projects):
        cfg = dict(base_cfg); cfg.update(ov)
        cfg["output_name"] = cfg.get("output_name") or f"cukmai_{i+1:02d}.mp4"
        cfg["temp_dir"] = os.path.join(WORK, f"temp_{i+1:02d}")
        cfgs.append(cfg)
    def prep(i):
        try:
            log(f"===== Persiapan proyek {i+1}/{len(cfgs)}: {cfgs[i].get('input_dir')}")
            prepare(cfgs[i], build_library=False); return True
        except Exception as e:
            log(f"Persiapan proyek {i+1} gagal: {e}"); return False
    hasil = []; t0 = time.time()
    with cf.ThreadPoolExecutor(1) as ex:
        fut = ex.submit(prep, 0)
        for i, cfg in enumerate(cfgs):
            ok = fut.result()
            if i + 1 < len(cfgs): fut = ex.submit(prep, i + 1)
            if not ok: hasil.append(None); continue
            try:
                log(f"===== Render proyek {i+1}/{len(cfgs)} -> {cfg['output_name']}")
                hasil.append(render_all(cfg, cleanup=cleanup))
            except Exception as e:
                log(f"Render proyek {i+1} gagal: {e}"); hasil.append(None)
    log(f"BATCH SELESAI: {sum(1 for h in hasil if h)}/{len(cfgs)} proyek dalam {(time.time()-t0)/60:.0f} menit")
    return hasil

OUT_RES = {"1080p": (1920, 1080), "1440p": (2560, 1440)}
def out_size(c):
    return OUT_RES.get(str(c.get("output_resolution") or "1080p").lower(), (1920, 1080))

def encoder_args(cfg):
    c = cfg_full(cfg); codec = c["video_codec"]; br = c.get("video_bitrate")
    if br and out_size(c)[1] == 1440 and str(br) in ("7M", "8M"):   # rekomendasi YouTube 1440p30 = 16 Mbps
        br = "16M"; c["video_maxrate"] = "20M"
    if codec == "auto":
        codec = "h264_nvenc" if nvenc_available() else "libx264"
    if br:  # bitrate tetap (default 8M: ~1,7 GB untuk 27 menit)
        mx = c.get("video_maxrate") or br; buf = str(int(float(str(mx).rstrip("Mm")) * 2)) + "M"
        if codec == "h264_nvenc":
            return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-b:v", br, "-maxrate", mx, "-bufsize", buf,
                    "-spatial-aq", "1", "-profile:v", "high", "-g", str(c["fps"] * 2), "-bf", "2"]
        return ["-c:v", "libx264", "-preset", "veryfast", "-b:v", br, "-maxrate", mx, "-bufsize", buf, "-profile:v", "high", "-g", str(c["fps"] * 2)]
    if codec == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", str(c["cq_quality"]), "-b:v", "0",
                "-maxrate", "20M", "-bufsize", "40M", "-profile:v", "high", "-g", str(c["fps"] * 2), "-bf", "2"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(c["cq_quality"]), "-profile:v", "high", "-g", str(c["fps"] * 2)]

def render_range(cfg, songs, an, sprites, f0, f1, out_path, ass_path, fontsdir, device="cuda:0", label=""):
    import torch
    c = cfg_full(cfg)
    R = CukmaiRenderer(cfg, songs, an, sprites, device)
    vf = []
    if ass_path and os.path.exists(ass_path) and "Dialogue:" in open(ass_path, encoding="utf-8").read():
        vf = ["-vf", f"ass={ass_path}:fontsdir={fontsdir}"]
    OW, OH = out_size(c)
    cmd = [ffmpeg_bin(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{OW}x{OH}", "-r", str(c["fps"]),
           "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-i", "-"] + vf + \
          encoder_args(cfg) + ["-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709",
                               "-color_trc", "bt709", "-an", out_path]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    q = queue.Queue(maxsize=8)
    def writer():
        while True:
            b = q.get()
            if b is None: break
            p.stdin.write(b)
    th = threading.Thread(target=writer, daemon=True); th.start()
    t0 = time.time(); n = f1 - f0
    with torch.inference_mode():
        for i, fi in enumerate(range(f0, f1)):
            fr = R.frame(fi)
            if OH != H:
                fr = R.F.interpolate(fr.float(), size=(OH, OW), mode="bicubic", align_corners=False).clamp(0, 1).to(fr.dtype)
            yuv = R.to_yuv420(fr)
            q.put(yuv.cpu().numpy().tobytes())
            if (i + 1) % (c["fps"] * 20) == 0 or i + 1 == n:
                el = time.time() - t0; sp = (i + 1) / el
                log(f"{label} {i+1}/{n} frame | {sp:.1f} fps ({sp/c['fps']:.2f}x realtime) | sisa ±{(n-i-1)/sp/60:.1f} mnt")
    q.put(None); th.join(); p.stdin.close(); err = p.stderr.read().decode(errors="ignore"); p.wait()
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg gagal ({label}): {err[-1500:]}")
    return time.time() - t0

# ---------------------------------------------------------------- orkestrasi
def state_path(cfg):
    return os.path.join(cfg_full(cfg)["temp_dir"], "state.json")

def prepare(cfg, build_library=True):
    c = cfg_full(cfg)
    for d in (c["output_dir"], c["temp_dir"], c["assets_dir"]):
        os.makedirs(d, exist_ok=True)
    songs = scan(cfg); print_summary(songs, cfg)
    log("Membangun audio master (crossfade)...")
    mpath, master, total = build_master(cfg, songs)
    analyze(cfg, master, total); del master
    chp, lines = write_chapters(cfg, songs, total)
    print("\nYouTube chapters:"); print("\n".join(lines))
    ensure_fonts(cfg)
    names = [n for n, _ in (c["particle_overlays"] or [])] + ([c["light_leak"][0]] if c["light_leak"] else [])
    for n in names:
        overlay_file(cfg, n)
    if build_library:
        _, sheet = build_overlay_library(cfg)
        log("Contoh semua overlay:", sheet)
    prepare_lyrics(cfg, songs)
    st = {"songs": songs, "total": total, "master": mpath}
    json.dump(st, open(state_path(cfg), "w"), ensure_ascii=False, indent=1)
    log("Persiapan selesai.")
    return st

def _load(cfg):
    st = json.load(open(state_path(cfg)))
    an = dict(np.load(os.path.join(cfg_full(cfg)["temp_dir"], "analysis.npz")))
    return st, an

def render_preview(cfg, start_sec, dur_sec=15, name="preview.mp4"):
    """Render potongan singkat (dengan audio) untuk cek tampilan & kecepatan."""
    c = cfg_full(cfg); st, an = _load(cfg); songs = st["songs"]
    sprites = make_sprites(cfg, songs); fd = ensure_fonts(cfg)
    f0 = int(start_sec * c["fps"]); f1 = min(int((start_sec + dur_sec) * c["fps"]), songs[-1]["frame1"])
    k = next(i for i, s in enumerate(songs) if s["frame0"] <= f0 < s["frame1"])
    ass = os.path.join(c["temp_dir"], "preview.ass"); write_ass(cfg, songs, k, ass, f0 / c["fps"], f1 / c["fps"])
    vid = os.path.join(c["temp_dir"], "preview_v.mp4")
    el = render_range(cfg, songs, an, sprites, f0, f1, vid, ass, fd, "cuda:0" if _cuda() else "cpu", "preview")
    out = os.path.join(c["output_dir"], name)
    run([ffmpeg_bin(), "-y", "-loglevel", "error", "-i", vid, "-ss", str(f0 / c["fps"]), "-t", str((f1 - f0) / c["fps"]), "-i", st["master"],
         "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", c["audio_bitrate"], "-ar", str(c.get("audio_rate") or 48000), "-movflags", "+faststart", out])
    log(f"Preview: {out} | {(f1-f0)/el:.1f} fps render")
    return out

def _cuda():
    try:
        import torch; return torch.cuda.is_available()
    except Exception:
        return False

def worker_main(cfg_path, gpu, song_ids):
    """Dipanggil sebagai subprocess: render chunk lagu-lagu tertentu di satu GPU."""
    cfg = json.load(open(cfg_path))
    cfg = {k: (tuple(v) if isinstance(v, list) and k in ("ken_burns_zoom", "spectrum_freq", "light_leak", "spectrum_box", "cta_at") else v) for k, v in cfg.items()}
    c = cfg_full(cfg); st, an = _load(cfg); songs = st["songs"]
    sprites = make_sprites(cfg, songs); fd = ensure_fonts(cfg)
    dev = f"cuda:{gpu}" if _cuda() else "cpu"
    for i in song_ids:
        s = songs[i]
        out = os.path.join(c["temp_dir"], f"chunk_{i:03d}.mp4")
        if os.path.exists(out + ".done"):
            log(f"[GPU{gpu}] lagu {i+1} sudah ada, lewati"); continue
        ass = os.path.join(c["temp_dir"], f"sub_{i:03d}.ass")
        write_ass(cfg, songs, i, ass, s["frame0"] / c["fps"], s["frame1"] / c["fps"])
        render_range(cfg, songs, an, sprites, s["frame0"], s["frame1"], out, ass, fd, dev, f"[GPU{gpu}] lagu {i+1:02d}")
        open(out + ".done", "w").write("ok")

def render_all(cfg, cleanup=True):
    c = cfg_full(cfg); st, _ = _load(cfg); songs = st["songs"]
    import torch
    ng = torch.cuda.device_count() if c["gpus"] == "auto" else int(c["gpus"])
    ng = max(1, ng)
    # bagi lagu ke GPU (seimbang berdasarkan jumlah frame)
    loads = [0] * ng; assign = [[] for _ in range(ng)]
    for i in sorted(range(len(songs)), key=lambda i: -(songs[i]["frame1"] - songs[i]["frame0"])):
        g = loads.index(min(loads)); assign[g].append(i); loads[g] += songs[i]["frame1"] - songs[i]["frame0"]
    cfg_path = os.path.join(c["temp_dir"], "config.json"); json.dump(c, open(cfg_path, "w"), default=list)
    me = os.path.abspath(__file__)
    procs = []
    log(f"Render {len(songs)} lagu di {ng} GPU | encoder: {encoder_args(cfg)[1]}")
    t0 = time.time()
    for g in range(ng):
        if not assign[g]: continue
        env = dict(os.environ)
        cmd = [sys.executable, "-u", me, "worker", cfg_path, str(g), ",".join(map(str, sorted(assign[g])))]
        procs.append(subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True))
    def pump(p):
        for line in p.stdout:
            print(line, end="", flush=True)
    ths = [threading.Thread(target=pump, args=(p,), daemon=True) for p in procs]
    [t.start() for t in ths]; [p.wait() for p in procs]; [t.join() for t in ths]
    if any(p.returncode for p in procs):
        raise RuntimeError("Ada worker yang gagal — lihat log di atas. Jalankan ulang cell ini: lagu yang sudah jadi akan dilewati.")
    log(f"Semua chunk selesai dalam {(time.time()-t0)/60:.1f} menit. Menggabungkan...")
    return finalize(cfg, cleanup)

def finalize(cfg, cleanup=True):
    c = cfg_full(cfg); st, _ = _load(cfg); songs = st["songs"]
    lst = os.path.join(c["temp_dir"], "concat.txt")
    with open(lst, "w") as f:
        for i in range(len(songs)):
            f.write(f"file '{os.path.join(c['temp_dir'], f'chunk_{i:03d}.mp4')}'\n")
    out = os.path.join(c["output_dir"], c.get("output_name") or "final_cukmai.mp4")
    run([ffmpeg_bin(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-i", st["master"],
         "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", c["audio_bitrate"], "-ar", str(c.get("audio_rate") or 48000), "-shortest",
         "-movflags", "+faststart", out])
    if cleanup:
        shutil.rmtree(c["temp_dir"], ignore_errors=True)
    sz = os.path.getsize(out) / 1e9
    log(f"SELESAI: {out} ({sz:.2f} GB)")
    if not os.path.exists(chapters_path(c)):
        write_chapters(cfg, songs, songs[-1]["frame1"] / c["fps"])
    print(open(chapters_path(c), encoding="utf-8").read())
    return out

# ================================================================ MULTI-TEMPLATE (8 layout)
TEMPLATES = ["vinyl_classic", "cinema_minimal", "center_vinyl", "glass_card",
             "lofi_cafe", "cassette_retro", "lyric_focus", "split_magazine"]
DEFAULTS.update({"template": "vinyl_classic", "radio_badge": "CHILL RADIO"})

_orig_write_ass = write_ass
def write_ass(cfg, songs, i, path, t0, t1):
    c = dict(cfg or {})
    tpl = c.get("template") or "vinyl_classic"
    if tpl == "lyric_focus":
        if (c.get("karaoke_font_size") or 52) <= 56:
            c["karaoke_font_size"] = 72
        c["karaoke_y"] = 610
    elif tpl == "cinema_minimal":
        c["karaoke_y"] = 760
    elif tpl == "center_vinyl":
        c["karaoke_y"] = 960
    elif tpl == "split_magazine":
        c["karaoke_y"] = 840
    return _orig_write_ass(c, songs, i, path, t0, t1)

def _wrap2(font, s, maxw):
    words = s.split()
    if not words or font.getlength(s) <= maxw:
        return [s]
    l1, i = "", 0
    while i < len(words):
        cand = (l1 + " " + words[i]).strip()
        if font.getlength(cand) <= maxw:
            l1 = cand; i += 1
        else:
            break
    if not l1:
        return [_fit(font, s, maxw)]
    rem = " ".join(words[i:])
    return [l1, _fit(font, rem, maxw)] if rem else [l1]

def _cassette_body(w, h, acc):
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, w - 1, h - 1], radius=28, fill=(24, 26, 33, 245), outline=(255, 255, 255, 85), width=3)
    d.rounded_rectangle([14, 14, w - 15, h - 15], radius=20, outline=(255, 255, 255, 35), width=2)
    for sx, sy in ((28, 28), (w - 28, 28), (28, h - 28), (w - 28, h - 28)):
        d.ellipse([sx - 8, sy - 8, sx + 8, sy + 8], fill=(60, 64, 76, 255), outline=(140, 145, 160, 180), width=2)
    d.rounded_rectangle([130, 160, w - 130, 290], radius=22, fill=(10, 11, 15, 255), outline=acc + (170,), width=3)
    d.rounded_rectangle([265, 188, w - 265, 262], radius=10, fill=(36, 26, 22, 230), outline=(255, 255, 255, 50), width=2)
    pts = [(140, h - 10), (185, h - 92), (w - 185, h - 92), (w - 140, h - 10)]
    d.polygon(pts, fill=(16, 18, 24, 255), outline=(255, 255, 255, 70))
    for hx in (225, w - 225):
        d.ellipse([hx - 14, h - 54, hx + 14, h - 26], fill=(8, 9, 12, 255), outline=(120, 125, 140, 140), width=2)
    return im

def _cassette_spool(sz, acc):
    from PIL import Image, ImageDraw
    S = sz * 2; im = Image.new("RGBA", (S, S), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    c = S // 2
    d.ellipse([4, 4, S - 5, S - 5], fill=(42, 34, 30, 255), outline=acc + (220,), width=5)
    d.ellipse([int(S * 0.2), int(S * 0.2), int(S * 0.8), int(S * 0.8)], fill=(235, 238, 245, 255))
    d.ellipse([int(S * 0.34), int(S * 0.34), int(S * 0.66), int(S * 0.66)], fill=(18, 20, 26, 255))
    for k in range(6):
        a = k * math.pi / 3
        d.line([c + math.cos(a) * S * 0.14, c + math.sin(a) * S * 0.14, c + math.cos(a) * S * 0.24, c + math.sin(a) * S * 0.24], fill=(18, 20, 26, 255), width=8)
    return im.resize((sz, sz), Image.LANCZOS)

def _player_controls(acc):
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (320, 72), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    d.rectangle([42, 22, 48, 50], fill=(255, 255, 255, 210))
    d.polygon([(74, 22), (74, 50), (50, 36)], fill=(255, 255, 255, 210))
    d.ellipse([126, 2, 194, 70], fill=acc + (255,))
    d.rectangle([149, 22, 157, 50], fill=(18, 20, 26, 255))
    d.rectangle([164, 22, 172, 50], fill=(18, 20, 26, 255))
    d.polygon([(246, 22), (246, 50), (270, 36)], fill=(255, 255, 255, 210))
    d.rectangle([272, 22, 278, 50], fill=(255, 255, 255, 210))
    return im

def _make_1col_rows(songs, c, w, rh, F, fB, fS, acc):
    from PIL import Image, ImageDraw
    fn, ft = F(fB, max(18, int(rh * 0.36))), F(fS, max(18, int(rh * 0.38)))
    dim, bri = [], []
    for k, s in enumerate(songs):
        tit, art = split_title(c, s["title"])
        label = f"{tit} — {art}" if art and w > 520 else tit
        for lst, a, nc in ((dim, 175, (255, 255, 255, 145)), (bri, 255, acc + (255,))):
            im = Image.new("RGBA", (w, rh - 6), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
            yy = (im.height - int(rh * 0.42)) // 2
            d.text((18, yy), f"{k+1:02d}", font=fn, fill=nc)
            d.text((64, yy - 1), _fit(ft, label, w - 120), font=ft, fill=(255, 255, 255, a))
            lst.append(np.asarray(im))
    hl = Image.new("RGBA", (w, rh - 6), (0, 0, 0, 0))
    ImageDraw.Draw(hl).rounded_rectangle([0, 0, w - 1, rh - 7], radius=(rh - 7) // 2, fill=acc + (58,), outline=acc + (210,), width=2)
    return dim, bri, np.asarray(hl)

def _add_template_sprites(cfg, songs, ui):
    from PIL import Image, ImageDraw, ImageFont
    c = cfg_full(cfg); tpl = c.get("template") or "vinyl_classic"
    if tpl == "vinyl_classic":
        return
    fd = ensure_fonts(cfg); n = len(songs); acc = hex_rgb(c["accent_color"]); A = np.asarray
    F = lambda names, s: (lambda p: ImageFont.truetype(p, s) if p else ImageFont.load_default())(font_path(fd, names))
    fB = ["Poppins-Bold.ttf"]; fS = ["Poppins-SemiBold.ttf", "Poppins-Bold.ttf"]; fM = ["Poppins-Medium.ttf", "Poppins-SemiBold.ttf"]

    if tpl == "cinema_minimal":
        grad = np.zeros((380, W, 4), np.uint8)
        g = np.linspace(0, 1, 380, dtype=np.float32) ** 1.6
        grad[..., 3] = (g[:, None] * 215).astype(np.uint8)
        ui["cm_grad"] = grad
        ui["cm_cov"] = [A(_square_cover(s["image"], 128, 18)) for s in songs]
        ui["cm_np"], ui["cm_next"] = [], []
        fl, ft, fa = F(fS, 20), F(fB, 42), F(fM, 26)
        for k, s in enumerate(songs):
            tit, art = split_title(c, s["title"])
            im = Image.new("RGBA", (960, 134), (0, 0, 0, 0))
            im.alpha_composite(_txt(f"NOW PLAYING • {k+1:02d} / {n:02d}", fl, acc + (255,), pad=4), (0, 0))
            im.alpha_composite(_txt(_fit(ft, tit, 920), ft, (255, 255, 255, 255), pad=4), (0, 26))
            if art: im.alpha_composite(_txt(_fit(fa, art, 920), fa, (255, 255, 255, 205), pad=4), (0, 82))
            ui["cm_np"].append(A(im))
            if k + 1 < n:
                nt, _ = split_title(c, songs[k + 1]["title"])
                pill = Image.new("RGBA", (540, 54), (0, 0, 0, 0)); d = ImageDraw.Draw(pill)
                d.rounded_rectangle([0, 0, 539, 53], radius=27, fill=(0, 0, 0, 145), outline=(255, 255, 255, 70), width=2)
                d.text((22, 14), "NEXT", font=fl, fill=acc + (255,))
                f22 = F(fS, 22)
                d.text((92, 12), _fit(f22, nt, 425), font=f22, fill=(255, 255, 255, 230))
                ui["cm_next"].append(A(pill))
            else:
                ui["cm_next"].append(None)

    elif tpl == "center_vinyl":
        ui["cv_vinyl"], ui["cv_np"] = [], []
        ft, fa, fl = F(fB, 52), F(fM, 30), F(fS, 22)
        for k, s in enumerate(songs):
            disc, sh = _vinyl(290, _square_cover(s["image"], 260, 0), acc)
            ui["cv_vinyl"].append(A(disc)); ui["cv_sheen"] = A(sh)
            tit, art = split_title(c, s["title"])
            im = Image.new("RGBA", (1300, 155), (0, 0, 0, 0))
            lb = _txt(f"NOW PLAYING • {k+1:02d} / {n:02d}", fl, acc + (255,), pad=4)
            tt = _txt(_fit(ft, tit, 1220), ft, (255, 255, 255, 255), pad=6)
            im.alpha_composite(lb, ((1300 - lb.width) // 2, 0))
            im.alpha_composite(tt, ((1300 - tt.width) // 2, 28))
            if art:
                at = _txt(_fit(fa, art, 1220), fa, (255, 255, 255, 210), pad=4)
                im.alpha_composite(at, ((1300 - at.width) // 2, 102))
            ui["cv_np"].append(A(im))

    elif tpl == "glass_card":
        ui["gc_panel"] = rounded_mask(640, 695, 32)
        ui["gc_tl_panel"] = rounded_mask(990, 695, 32)
        ui["gc_ctrl"] = A(_player_controls(acc))
        ui["gc_cov"] = [A(_square_cover(s["image"], 330, 22)) for s in songs]
        ui["gc_np"] = []
        ft, fa = F(fB, 36), F(fM, 24)
        for s in songs:
            tit, art = split_title(c, s["title"])
            im = Image.new("RGBA", (580, 98), (0, 0, 0, 0))
            tt = _txt(_fit(ft, tit, 550), ft, (255, 255, 255, 255), pad=4)
            im.alpha_composite(tt, ((580 - tt.width) // 2, 0))
            if art:
                at = _txt(_fit(fa, art, 550), fa, (255, 255, 255, 200), pad=4)
                im.alpha_composite(at, ((580 - at.width) // 2, 52))
            ui["gc_np"].append(A(im))
        hd = Image.new("RGBA", (920, 56), (0, 0, 0, 0))
        hd.alpha_composite(_txt(c["tracklist_title"], F(fB, 28), acc + (255,), shadow=0, pad=4), (0, 6))
        cnt = _txt(f"{n} lagu", F(fM, 22), (255, 255, 255, 175), shadow=0, pad=4)
        hd.alpha_composite(cnt, (920 - cnt.width, 10))
        ImageDraw.Draw(hd).line([0, 52, 920, 52], fill=(255, 255, 255, 60), width=2)
        ui["gc_tl_head"] = A(hd)
        ui["gc_tl_dim"], ui["gc_tl_bri"], ui["gc_tl_hl"] = _make_1col_rows(songs, c, 920, 72, F, fB, fS, acc)

    elif tpl == "lofi_cafe":
        btxt = (c.get("radio_badge") or "CHILL RADIO").upper()
        fl = F(fB, 22); bw = int(fl.getlength(btxt)) + 82
        bg = Image.new("RGBA", (bw, 52), (0, 0, 0, 0)); d = ImageDraw.Draw(bg)
        d.rounded_rectangle([0, 0, bw - 1, 51], radius=26, fill=(14, 15, 20, 185), outline=acc + (180,), width=2)
        d.text((50, 12), btxt, font=fl, fill=(255, 255, 255, 245))
        ui["lc_badge"] = A(bg)
        ui["lc_pol"], ui["lc_np"] = [], []
        ft, fa, fsub = F(fB, 40), F(fM, 26), F(fS, 20)
        for k, s in enumerate(songs):
            pol = Image.new("RGBA", (224, 264), (0, 0, 0, 0)); d = ImageDraw.Draw(pol)
            d.rounded_rectangle([0, 0, 223, 263], radius=12, fill=(246, 242, 234, 245))
            pol.paste(_square_cover(s["image"], 200, 6), (12, 12))
            d.text((16, 224), f"TRACK {k+1:02d}/{n:02d}", font=F(fS, 18), fill=(55, 52, 48, 230))
            ui["lc_pol"].append(A(pol))
            tit, art = split_title(c, s["title"])
            im = Image.new("RGBA", (580, 130), (0, 0, 0, 0))
            im.alpha_composite(_txt("NOW PLAYING", fsub, acc + (255,), pad=4), (0, 0))
            im.alpha_composite(_txt(_fit(ft, tit, 560), ft, (255, 255, 255, 255), pad=4), (0, 26))
            if art: im.alpha_composite(_txt(_fit(fa, art, 560), fa, (255, 255, 255, 205), pad=4), (0, 82))
            ui["lc_np"].append(A(im))
        ui["lc_tl_panel"] = rounded_mask(480, 326, 24)
        hd = Image.new("RGBA", (432, 46), (0, 0, 0, 0))
        hd.alpha_composite(_txt(c["tracklist_title"], F(fB, 22), acc + (255,), shadow=0, pad=2), (0, 4))
        ImageDraw.Draw(hd).line([0, 42, 432, 42], fill=(255, 255, 255, 55), width=2)
        ui["lc_tl_head"] = A(hd)
        ui["lc_tl_dim"], ui["lc_tl_bri"], ui["lc_tl_hl"] = _make_1col_rows(songs, c, 440, 50, F, fB, fS, acc)

    elif tpl == "cassette_retro":
        ui["cas_body"] = A(_cassette_body(700, 440, acc))
        ui["cas_spool"] = A(_cassette_spool(108, acc))
        ui["cas_label"] = []
        ft, fa, fs = F(fB, 34), F(fM, 22), F(fB, 18)
        for k, s in enumerate(songs):
            tit, art = split_title(c, s["title"])
            lb = Image.new("RGBA", (604, 114), (0, 0, 0, 0)); d = ImageDraw.Draw(lb)
            d.rounded_rectangle([0, 0, 603, 113], radius=14, fill=(244, 237, 222, 248))
            d.rectangle([0, 0, 603, 30], fill=acc + (255,))
            d.text((18, 4), f"SIDE A • TRACK {k+1:02d} / {n:02d}", font=fs, fill=(20, 22, 28, 255))
            d.text((18, 38), _fit(ft, tit, 568), font=ft, fill=(22, 24, 30, 255))
            if art: d.text((18, 80), _fit(fa, art, 568), font=fa, fill=(80, 82, 92, 255))
            ui["cas_label"].append(A(lb))

    elif tpl == "lyric_focus":
        ui["lf_bar"] = rounded_mask(1800, 116, 24)
        ui["lf_cov"] = [A(_square_cover(s["image"], 84, 14)) for s in songs]
        ui["lf_np"] = []
        ft, fa, fl = F(fB, 34), F(fM, 22), F(fS, 18)
        for k, s in enumerate(songs):
            tit, art = split_title(c, s["title"])
            im = Image.new("RGBA", (920, 96), (0, 0, 0, 0))
            im.alpha_composite(_txt(f"LYRICS • {k+1:02d} / {n:02d}", fl, acc + (255,), pad=2), (0, 0))
            im.alpha_composite(_txt(_fit(ft, tit, 880), ft, (255, 255, 255, 255), pad=2), (0, 22))
            if art: im.alpha_composite(_txt(_fit(fa, art, 880), fa, (255, 255, 255, 200), pad=2), (0, 64))
            ui["lf_np"].append(A(im))

    elif tpl == "split_magazine":
        ui["sm_head"] = A(_txt(c["channel_name"].upper(), F(fB, 24), acc + (255,), shadow=0, pad=4))
        ui["sm_np"] = []
        fl, ft, fa = F(fS, 22), F(fB, 46), F(fM, 26)
        for k, s in enumerate(songs):
            tit, art = split_title(c, s["title"])
            im = Image.new("RGBA", (650, 210), (0, 0, 0, 0))
            im.alpha_composite(_txt(f"TRACK {k+1:02d} / {n:02d}", fl, acc + (255,), shadow=0, pad=2), (0, 0))
            y = 32
            for ln in _wrap2(ft, tit, 630):
                im.alpha_composite(_txt(ln, ft, (255, 255, 255, 255), shadow=0, pad=2), (0, y)); y += 54
            if art:
                im.alpha_composite(_txt(_fit(fa, art, 630), fa, (255, 255, 255, 185), shadow=0, pad=2), (0, y + 6))
            ui["sm_np"].append(A(im))
        ui["sm_tl_dim"], ui["sm_tl_bri"], ui["sm_tl_hl"] = _make_1col_rows(songs, c, 640, 54, F, fB, fS, acc)

_orig_make_sprites = make_sprites
def make_sprites(cfg, songs):
    sp = _orig_make_sprites(cfg, songs)
    _add_template_sprites(cfg, songs, sp["ui"])
    return sp

_OrigCukmaiRenderer = CukmaiRenderer
class MultiTemplateRenderer(_OrigCukmaiRenderer):
    def __init__(self, cfg, songs, an, sprites, device):
        c2 = dict(cfg or {})
        tpl = c2.get("template") or "vinyl_classic"
        boxes = {"cinema_minimal": (72, 960, 1776, 52), "glass_card": (120, 895, 1680, 95),
                 "lofi_cafe": (920, 900, 940, 95), "cassette_retro": (100, 885, 1720, 105),
                 "lyric_focus": (120, 910, 1680, 90), "split_magazine": (810, 920, 1050, 88)}
        if tpl in boxes:
            c2["spectrum_box"] = boxes[tpl]
        if tpl == "center_vinyl" and c2.get("spectrum_style", "bars_center") != "none":
            c2["spectrum_style"] = "circular"
        super().__init__(c2, songs, an, sprites, device)
        self.tpl = tpl
        if tpl == "center_vinyl" and self.c["spectrum_style"] == "circular":
            self.spec_box = ((W - 520) // 2, 110, 520, 520)

    def _draw_timeline(self, f, bx, by, bw, u, D, ui_a, h=6, show_time=True, knob=True):
        if ui_a <= 0.01: return f
        f[0, :, by:by + h, bx:bx + bw] = f[0, :, by:by + h, bx:bx + bw] * (1 - 0.35 * ui_a) + 0.35 * ui_a
        wpx = int(bw * min(max(u / max(D, 1e-3), 0.0), 1.0))
        if wpx > 0:
            f[0, :, by:by + h, bx:bx + wpx] = f[0, :, by:by + h, bx:bx + wpx] * (1 - ui_a) + self.acc * ui_a
        if knob:
            f = self._blit(f, bx + wpx - 11, by - (11 - h // 2), self._spr("knob", self.ui["knob"]), ui_a)
        if show_time:
            t1, t2 = self._text_spr(fmt_ts(u), 24), self._text_spr(fmt_ts(D), 24)
            f = self._blit(f, bx - 4, by + h + 10, t1, ui_a)
            f = self._blit(f, bx + bw - t2.shape[-1] + 4, by + h + 10, t2, ui_a)
        return f

    def _draw_1col(self, f, x0, y0, w, rh, vis, k, t, ui_a, fi, dk, bk, hk):
        U = self.ui; n = len(self.songs)
        start = max(0, min(k - vis // 2, n - vis))
        alphas = dict(self._song_alpha(k, t))
        for idx, j in enumerate(range(start, min(n, start + vis))):
            y = y0 + idx * rh; a = alphas.get(j, 0.0)
            if a > 0.01: f = self._blit(f, x0, y, self._spr(hk, U[hk]), a * ui_a)
            f = self._blit(f, x0, y, self._spr((dk, j), U[dk][j]), (1 - a) * ui_a)
            if a > 0.01:
                f = self._blit(f, x0, y, self._spr((bk, j), U[bk][j]), a * ui_a)
                lv = self.bands[min(fi, self.bands.shape[0] - 1)]; hh = rh - 6
                for q, b in enumerate((3, 12, 26)):
                    bh = int(6 + float(lv[min(b, lv.shape[0] - 1)]) * max(8, hh - 20))
                    ex = x0 + w - 42 + q * 9; ey = y + hh // 2 + 10
                    f[0, :, ey - bh:ey, ex:ex + 5] = f[0, :, ey - bh:ey, ex:ex + 5] * (1 - a * ui_a) + self.acc * a * ui_a
        return f

    def _logo_at(self, f, x, y, size, t, ui_a):
        if ui_a <= 0.01 or self.ui.get("logo") is None: return f
        spr = self._spr("logo", self.ui["logo"])
        if spr.shape[-1] != size:
            spr = self.F.interpolate(spr[None].float(), size=(size, size), mode="bilinear", align_corners=False)[0].to(self.dt)
        m = self.c["logo_anim"]
        if m == "spin": spr = self._rot(spr, ang=2 * math.pi * t / 8.0)
        elif m == "flip":
            ph = t % 6.0
            if ph < 1.2: spr = self._rot(spr, sx=math.cos(math.pi * 2 * _smooth(ph / 1.2)))
        return self._blit(f, x, y, spr, ui_a)

    def _draw_spec(self, f, fi, pulse, ui_a):
        if self.c["spectrum_style"] == "none" or ui_a <= 0.01: return f
        if ui_a < 0.999:
            g = self.spectrum(f.clone(), fi, pulse); return f + (g - f) * ui_a
        return self.spectrum(f, fi, pulse)

    def frame(self, fi):
        if self.tpl == "vinyl_classic":
            return super().frame(fi)
        t = fi / self.fps; c = self.c; U = self.ui
        k = next(i for i, s in enumerate(self.songs) if s["frame0"] <= fi < s["frame1"]) if fi < self.songs[-1]["frame1"] else len(self.songs) - 1
        pulse = float(self.pulse_raw[min(fi, len(self.pulse_raw) - 1)])
        it = c["intro_sec"] or 0
        ui_a = _smooth((t - (it - 0.6)) / 0.9) if it else 1.0
        s = self.songs[k]; D = s["duration"]; u = min(max(t - s["start"], 0.0), D)

        f = self.bg(k, t, 0.0)
        for j, a in self._song_alpha(k, t):
            if j != k:
                f = f * (1 - a) + self.bg(j, t, 0.0) * a if j > k else self.bg(j, t, 0.0) * a + f * (1 - a)
        if self.leak is not None:
            o = self._ov_frame(self.leak[0], fi) * self.leak[1]; f = 1 - (1 - f.clamp(0, 1)) * (1 - o)
        for ov, op in self.overlays:
            o = self._ov_frame(ov, fi) * op; f = 1 - (1 - f.clamp(0, 1)) * (1 - o)
        if c["vignette"]:
            v = (1 - c["vignette"] * self.vig_r2 * 0.55).clamp(0.15, 1); f = f * v.to(self.dt)
        f = f.clamp(0, 1)

        if self.tpl == "cinema_minimal":
            f = self._blit(f, 0, H - 380, self._spr("cm_grad", U["cm_grad"]), ui_a)
            f = self._draw_spec(f, fi, pulse, ui_a)
            for j, a in self._song_alpha(k, t):
                if a * ui_a <= 0.01: continue
                f = self._blit(f, 72, 796, self._spr(("cm_cov", j), U["cm_cov"][j]), a * ui_a)
                f = self._blit(f, 224, 798, self._spr(("cm_np", j), U["cm_np"][j]), a * ui_a)
                if U["cm_next"][j] is not None:
                    f = self._blit(f, W - 72 - 540, 846, self._spr(("cm_nxt", j), U["cm_next"][j]), a * ui_a)
            f = self._draw_timeline(f, 72, 944, 1776, u, D, ui_a, h=4, show_time=False, knob=True)
            f = self.logo(f, t, ui_a)

        elif self.tpl == "center_vinyl":
            f = self._draw_spec(f, fi, pulse, ui_a)
            for j, a in self._song_alpha(k, t):
                if a * ui_a <= 0.01: continue
                vin = self._spr(("cv_v", j), U["cv_vinyl"][j]); V = vin.shape[-1]
                ang = -2 * math.pi * c["vinyl_rpm"] / 60 * t
                f = self._blit(f, W // 2 - V // 2, 370 - V // 2, self._rot(vin, ang), a * ui_a)
                f = self._blit(f, W // 2 - V // 2, 370 - V // 2, self._spr("cv_sh", U["cv_sheen"]), a * ui_a * 0.9)
                f = self._blit(f, (W - 1300) // 2, 650, self._spr(("cv_np", j), U["cv_np"][j]), a * ui_a)
            f = self._draw_timeline(f, (W - 760) // 2, 830, 760, u, D, ui_a)
            f = self.logo(f, t, ui_a)

        elif self.tpl == "glass_card":
            f = self._draw_spec(f, fi, pulse, ui_a)
            f, _ = self._glass(f, 120, 165, self._spr("gc_p", U["gc_panel"]), 0.88 * ui_a)
            for j, a in self._song_alpha(k, t):
                if a * ui_a <= 0.01: continue
                f = self._blit(f, 275, 205, self._spr(("gc_c", j), U["gc_cov"][j]), a * ui_a)
                f = self._blit(f, 150, 558, self._spr(("gc_n", j), U["gc_np"][j]), a * ui_a)
            f = self._draw_timeline(f, 170, 682, 540, u, D, ui_a)
            f = self._blit(f, 280, 756, self._spr("gc_ctrl", U["gc_ctrl"]), ui_a)
            if c["enable_tracklist"]:
                f, _ = self._glass(f, 810, 165, self._spr("gc_tp", U["gc_tl_panel"]), 0.84 * ui_a)
                f = self._blit(f, 845, 184, self._spr("gc_th", U["gc_tl_head"]), ui_a)
                f = self._draw_1col(f, 845, 255, 920, 72, 8, k, t, ui_a, fi, "gc_tl_dim", "gc_tl_bri", "gc_tl_hl")
            f = self._logo_at(f, W - 60 - 110, 34, 110, t, ui_a)

        elif self.tpl == "lofi_cafe":
            f = self._draw_spec(f, fi, pulse, ui_a)
            f = self._blit(f, 64, 52, self._spr("lc_b", U["lc_badge"]), ui_a)
            dot_a = (0.45 + 0.55 * abs(math.sin(t * 2.5))) * ui_a
            f[0, 0, 72:84, 82:94] = f[0, 0, 72:84, 82:94] * (1 - dot_a) + 1.0 * dot_a
            f[0, 1:, 72:84, 82:94] = f[0, 1:, 72:84, 82:94] * (1 - dot_a) + 0.25 * dot_a
            for j, a in self._song_alpha(k, t):
                if a * ui_a <= 0.01: continue
                f = self._blit(f, 64, 710, self._spr(("lc_p", j), U["lc_pol"][j]), a * ui_a)
                f = self._blit(f, 312, 742, self._spr(("lc_n", j), U["lc_np"][j]), a * ui_a)
            f = self._draw_timeline(f, 312, 892, 540, u, D, ui_a)
            if c["enable_tracklist"]:
                f, _ = self._glass(f, W - 64 - 480, 210, self._spr("lc_tp", U["lc_tl_panel"]), 0.82 * ui_a)
                f = self._blit(f, W - 64 - 456, 224, self._spr("lc_th", U["lc_tl_head"]), ui_a)
                f = self._draw_1col(f, W - 64 - 460, 278, 440, 50, 5, k, t, ui_a, fi, "lc_tl_dim", "lc_tl_bri", "lc_tl_hl")
            f = self._logo_at(f, W - 64 - 120, 46, 120, t, ui_a)

        elif self.tpl == "cassette_retro":
            f = self._draw_spec(f, fi, pulse, ui_a)
            cx, cy = 120, 175
            f = self._blit(f, cx, cy, self._spr("cas_b", U["cas_body"]), ui_a)
            sp = self._spr("cas_sp", U["cas_spool"]); sw = sp.shape[-1]
            ang = -2 * math.pi * 0.65 * t
            f = self._blit(f, cx + 210 - sw // 2, cy + 225 - sw // 2, self._rot(sp, ang), ui_a)
            f = self._blit(f, cx + 490 - sw // 2, cy + 225 - sw // 2, self._rot(sp, ang * 1.15), ui_a)
            for j, a in self._song_alpha(k, t):
                if a * ui_a > 0.01:
                    f = self._blit(f, cx + 48, cy + 34, self._spr(("cas_l", j), U["cas_label"][j]), a * ui_a)
            f = self._draw_timeline(f, cx, cy + 475, 700, u, D, ui_a)
            if c["enable_tracklist"]:
                f = self.tracklist(f, k, t, ui_a, fi)
            f = self.logo(f, t, ui_a)

        elif self.tpl == "lyric_focus":
            f = self._draw_spec(f, fi, pulse, ui_a)
            f, _ = self._glass(f, 60, 40, self._spr("lf_b", U["lf_bar"]), 0.86 * ui_a)
            for j, a in self._song_alpha(k, t):
                if a * ui_a <= 0.01: continue
                f = self._blit(f, 80, 56, self._spr(("lf_c", j), U["lf_cov"][j]), a * ui_a)
                f = self._blit(f, 184, 52, self._spr(("lf_n", j), U["lf_np"][j]), a * ui_a)
            f = self._draw_timeline(f, 1130, 88, 560, u, D, ui_a)
            f = self._logo_at(f, 1744, 53, 90, t, ui_a)

        elif self.tpl == "split_magazine":
            f[0, :, :H - 58, :760] = f[0, :, :H - 58, :760] * (1 - 0.90 * ui_a) + 0.055 * ui_a
            f[0, :, :H - 58, 760:763] = f[0, :, :H - 58, 760:763] * (1 - ui_a) + self.acc * ui_a
            f = self._draw_spec(f, fi, pulse, ui_a)
            f = self._logo_at(f, 60, 46, 96, t, ui_a)
            f = self._blit(f, 174, 78, self._spr("sm_hd", U["sm_head"]), ui_a)
            for j, a in self._song_alpha(k, t):
                if a * ui_a > 0.01:
                    f = self._blit(f, 60, 178, self._spr(("sm_np", j), U["sm_np"][j]), a * ui_a)
            f = self._draw_timeline(f, 60, 405, 636, u, D, ui_a)
            if c["enable_tracklist"]:
                f = self._draw_1col(f, 54, 488, 640, 54, 9, k, t, ui_a, fi, "sm_tl_dim", "sm_tl_bri", "sm_tl_hl")

        f = self.running_text(f, t, ui_a)
        f = self.greeting(f, t)
        f = self.cta_layer(f, t)
        return f.clamp(0, 1)

CukmaiRenderer = MultiTemplateRenderer

if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "worker":
    worker_main(sys.argv[2], int(sys.argv[3]), [int(x) for x in sys.argv[4].split(",") if x])
