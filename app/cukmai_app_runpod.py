# cukmai_app.py — Cukmai Rendering Studio (laptop)
# Preview live di browser + kirim proyek ke Kaggle (dataset + notebook) lewat API token, lalu unduh hasil.
# Jalankan lewat start_cukmai.bat. Token Kaggle dibaca dari %USERPROFILE%\.kaggle\kaggle.json (tidak pernah dikirim ke mana pun selain Kaggle).
#
# ADAPTASI RunPod (2026-12-12, file ini: app/cukmai_app_runpod.py):
#   Transport RunPod DITAMBAHKAN di samping Kaggle — Kaggle tetap jalan sebagai
#   fallback, dan TIDAK ADA yang diubah di UI / logika template / config.
#   Nilai template & config TETAP diedit manual oleh Magrib lewat UI web.
#   Salinan ini jalan di VM (port 8770) — index.html asli sudah ada di folder
#   ini (diterima 2026-12-12) dan tombol RunPod ditambahkan ke UI 2026-12-12
#   dengan izin Magrib (endpoint /api/runpod/send + /api/runpod/status).
import subprocess, sys, os, json, re, shutil, threading, time, mimetypes, traceback, glob
import urllib.request, urllib.error, zipfile
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import unquote, urlparse

PORT = 8770
ROOT = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.join(ROOT, "proyek")
ENGINE = os.path.join(ROOT, "cukmai_engine.py")
WORKDIR = os.path.join(ROOT, "_kirim")
KERNEL_SLUG = "cukmai-rendering"
KERNEL_TITLE = "Cukmai Rendering"

# ---------------------------------------------------------------- RunPod
# Transport RunPod (tambahan; Kaggle di atas tidak disentuh). Pod dikelola
# launcher di ~/workspace/cukmai-render/scripts/ (deploy_pod.sh / stop_pod.sh);
# aplikasi ini hanya bicara ke service HTTP pod lewat URL di runpod_config.json.
# Kunci API RunPod TIDAK ada di aplikasi ini dan TIDAK PERNAH dibaca di sini.
RUNPOD_CONFIG = os.path.join(ROOT, "runpod_config.json")
RUNPOD_STATE = {"last_job_id": None, "last_pod_url": None}

def runpod_config():
    if os.path.isfile(RUNPOD_CONFIG):
        try:
            return json.load(open(RUNPOD_CONFIG, encoding="utf-8"))
        except Exception:
            return {}
    return {}

def runpod_url():
    return (runpod_config().get("pod_url") or "").rstrip("/")

def _http_json(method, url, data=None, headers=None, timeout=60):
    # Proxy RunPod (Cloudflare) memblokir User-Agent default Python-urllib
    # (HTTP 403 error code 1010) — pakai UA browser standar.
    h = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, method=method, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except urllib.error.URLError as e:
        raise RuntimeError(f"pod tidak terjangkau: {e}")

def _stage_project_runpod(name):
    """Staging proyek untuk RunPod — cerminan langkah job_send (Kaggle),
    tapi hasilnya ZIP, bukan dataset. Mengembalikan (slug, zip_path)."""
    p = safe_proj(name); info = project_info(name)
    if not info["songs"]:
        raise RuntimeError(f"Proyek {name}: folder audio/ kosong")
    if not info["config"]:
        jlog(f"Proyek {name}: pengaturan belum disimpan, pakai pengaturan bawaan")
        info["config"] = {"_std": 2}
    slug = "cukmai-" + slugify(name)
    up = os.path.join(WORKDIR, slug)
    shutil.rmtree(up, ignore_errors=True); os.makedirs(up)
    for sub in ("audio", "images", "lyrics", "cta", "overlays", "fonts"):
        if os.path.isdir(os.path.join(p, sub)):
            shutil.copytree(os.path.join(p, sub), os.path.join(up, sub))
    for f in glob.glob(os.path.join(p, "logo.*")):
        shutil.copy(f, up)
    cfg = dict(info["config"]); cfg["output_name"] = slugify(name) + ".mp4"
    if cfg.get("_std") != 2:
        cfg["normalize_lufs"] = -14; cfg["_std"] = 2
        if cfg.get("video_bitrate") in (None, "7M"):
            cfg["video_bitrate"] = "8M"; cfg["video_maxrate"] = "12M"
    json.dump(cfg, open(os.path.join(up, "config.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    shutil.copy(ENGINE, up)
    zip_path = os.path.join(WORKDIR, slug + ".zip")
    base = slug
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(up):
            dirs[:] = [d for d in dirs if d != "_cache"]
            for f in files:
                full = os.path.join(root, f)
                zf.write(full, os.path.join(base, os.path.relpath(full, up)))
    return slug, zip_path, cfg

def runpod_send(names):
    """Kirim proyek ke pod RunPod, pantau sampai selesai, unduh hasil.
    Satu pekerjaan dalam satu waktu (memakai JOB yang sama dengan Kaggle)."""
    JOB.update(busy=True, state="mengirim-runpod", log=[])
    try:
        url = runpod_url()
        if not url:
            raise RuntimeError("pod_url belum diisi di runpod_config.json "
                               "(jalankan deploy_pod.sh dulu, lalu isi URL-nya).")
        if not os.path.exists(ENGINE):
            raise RuntimeError("cukmai_engine.py tidak ada di folder aplikasi")
        code, body = _http_json("GET", url + "/health", timeout=30)
        if code != 200:
            raise RuntimeError(f"pod tidak sehat (HTTP {code}): {body[:200]!r}")
        jlog("Pod OK:", url)
        for name in names:
            slug, zip_path, cfg = _stage_project_runpod(name)
            jlog("Mengirim", name, f"({os.path.getsize(zip_path) / 1e6:.1f} MB) ke pod ...")
            with open(zip_path, "rb") as f:
                data = f.read()
            code, body = _http_json("POST", url + "/render", data=data, timeout=600,
                                    headers={"Content-Type": "application/zip",
                                             "X-Project-Slug": slug})
            if code not in (200, 202):
                raise RuntimeError(f"pod menolak render (HTTP {code}): {body[:300]!r}")
            job_id = json.loads(body)["job_id"]
            RUNPOD_STATE["last_job_id"] = job_id
            RUNPOD_STATE["last_pod_url"] = url
            jlog("Job pod:", job_id, "- menunggu selesai ...")
            while True:
                time.sleep(30)
                code, body = _http_json("GET", url + f"/status?id={job_id}", timeout=30)
                if code != 200:
                    jlog("Status? HTTP", code, body[:150]); continue
                st = json.loads(body)
                jlog("Pod:", st.get("state"), "-", (st.get("log_tail") or [""])[-1][:150])
                if st.get("state") == "done":
                    break
                if st.get("state") == "failed":
                    raise RuntimeError(f"render pod gagal: {st.get('error')}")
            out = st.get("output") or {}
            p = safe_proj(name); dst = os.path.join(p, "hasil")
            os.makedirs(dst, exist_ok=True); s = slugify(name)
            for key in ("mp4", "chapters"):
                fname = out.get(key)
                if not fname:
                    continue
                code, body = _http_json("GET", url + f"/download?id={job_id}&file={fname}", timeout=1800)
                if code != 200:
                    raise RuntimeError(f"unduh {fname} gagal (HTTP {code})")
                with open(os.path.join(dst, fname), "wb") as f:
                    f.write(body)
                jlog("Tersimpan:", os.path.join(dst, fname))
        JOB["state"] = "selesai"
    except Exception as e:
        jlog("GAGAL:", e); traceback.print_exc(); JOB["state"] = "gagal"
    finally:
        JOB["busy"] = False

def runpod_status():
    url = runpod_url()
    if not url:
        return {"ok": False, "error": "pod_url belum diisi di runpod_config.json"}
    try:
        code, body = _http_json("GET", url + "/health", timeout=15)
        if code != 200:
            return {"ok": False, "error": f"HTTP {code}", "pod_url": url}
        h = json.loads(body)
        return {"ok": h.get("ok", False), "pod_url": url, "health": h,
                "last_job_id": RUNPOD_STATE["last_job_id"]}
    except Exception as e:
        return {"ok": False, "error": str(e), "pod_url": url}
AUDIO_EXT = (".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".opus")
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
BGV_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v")   # video background
VID_EXT = (".mp4", ".mov", ".webm", ".mkv")
os.makedirs(PROJ, exist_ok=True)

JOB = {"busy": False, "log": [], "state": "idle"}

def jlog(*a):
    line = time.strftime("[%H:%M:%S] ") + " ".join(str(x) for x in a)
    print(line, flush=True); JOB["log"].append(line); JOB["log"] = JOB["log"][-300:]

def nat_key(p):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", os.path.basename(p))]

def slugify(s):
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s.lower()).strip("-")
    return s[:40] or "proyek"

def safe_proj(name):
    name = os.path.basename(unquote(name))
    p = os.path.join(PROJ, name)
    if not os.path.isdir(p):
        raise FileNotFoundError(name)
    return p

def project_info(name):
    p = safe_proj(name)
    def files(sub, ext):
        return sorted([f for f in glob.glob(os.path.join(p, sub, "*")) if f.lower().endswith(ext)], key=nat_key)
    audios, images, lyr = files("audio", AUDIO_EXT), files("images", IMG_EXT + BGV_EXT), files("lyrics", (".txt", ".lrc"))
    songs = []
    for i, a in enumerate(audios):
        stem = os.path.splitext(os.path.basename(a))[0]
        num = re.match(r"^\s*(\d+)", stem); img = None
        if num:
            for q in images:
                m = re.match(r"^\s*(\d+)", os.path.basename(q))
                if m and int(m.group(1)) == int(num.group(1)): img = q; break
        if img is None and images: img = images[i % len(images)]
        ly = [l for l in lyr if os.path.splitext(os.path.basename(l))[0].lower() == stem.lower()]
        songs.append({"file": os.path.relpath(a, p).replace("\\", "/"), "stem": stem,
                      "image": os.path.relpath(img, p).replace("\\", "/") if img else None, "lyrics": bool(ly)})
    logo = [f for f in glob.glob(os.path.join(p, "logo.*")) if f.lower().endswith(IMG_EXT)]
    cta = files("cta", VID_EXT)
    cfgp = os.path.join(p, "config.json")
    cfg = json.load(open(cfgp, encoding="utf-8")) if os.path.exists(cfgp) else None
    hasil = files("hasil", VID_EXT + (".txt",))
    return {"name": name, "songs": songs, "logo": os.path.basename(logo[0]) if logo else None,
            "cta": [os.path.relpath(c, p).replace("\\", "/") for c in cta], "config": cfg,
            "hasil": [os.path.relpath(h, p).replace("\\", "/") for h in hasil]}


# ---------------------------------------------------------------- upload aset
KIND_EXT = {"audio": AUDIO_EXT, "images": IMG_EXT + BGV_EXT, "cta": VID_EXT, "logo": IMG_EXT, "lyrics": (".txt", ".lrc")}
def _clean_fname(n):
    n = os.path.basename(n.replace("\\", "/")); n = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", n).strip()
    return n or "file"
def _max_num(folder):
    m = 0
    for f in os.listdir(folder) if os.path.isdir(folder) else []:
        r = re.match(r"^\s*(\d+)", f)
        if r: m = max(m, int(r.group(1)))
    return m
def upload_target(proj, kind, fname, num=None):
    p = safe_proj(proj); fname = _clean_fname(fname); ext = os.path.splitext(fname)[1].lower()
    if kind not in KIND_EXT: raise RuntimeError("jenis tidak dikenal")
    if ext not in KIND_EXT[kind]: raise RuntimeError(f"{fname}: format {ext} tidak cocok untuk {kind}")
    if kind == "logo":
        for old in glob.glob(os.path.join(p, "logo.*")): os.remove(old)
        return os.path.join(p, "logo" + ext)
    folder = os.path.join(p, kind); os.makedirs(folder, exist_ok=True)
    stem = os.path.splitext(fname)[0]
    if kind == "lyrics" and num:
        songs = project_info(proj)["songs"]
        if 1 <= int(num) <= len(songs): fname = songs[int(num) - 1]["stem"] + ext
    elif kind in ("audio", "images"):
        if num:
            stem = re.sub(r"^\s*\d+[\s._-]*", "", stem) or kind
            if kind == "images":
                for old in os.listdir(folder):
                    r = re.match(r"^\s*(\d+)", old)
                    if r and int(r.group(1)) == int(num) and old.lower().endswith(IMG_EXT + BGV_EXT): os.remove(os.path.join(folder, old))
            fname = f"{int(num):02d} {stem}{ext}"
        elif not re.match(r"^\s*\d+", stem):
            fname = f"{_max_num(folder) + 1:02d} {stem}{ext}"
    dst = os.path.join(folder, fname); b, e = os.path.splitext(dst); i = 2
    while os.path.exists(dst): dst = f"{b} ({i}){e}"; i += 1
    return dst

def move_song(proj, idx, d):
    """Tukar urutan lagu idx dengan tetangganya (d=-1 naik, +1 turun): nomor audio, gambar & lirik ikut ditukar."""
    p = safe_proj(proj); songs = project_info(proj)["songs"]; j = idx + d
    if not (0 <= idx < len(songs) and 0 <= j < len(songs)): return
    def num_of(stem, k): r = re.match(r"^\s*(\d+)", stem); return int(r.group(1)) if r else k + 1
    a, b = songs[idx], songs[j]; na, nb = num_of(a["stem"], idx), num_of(b["stem"], j)
    if na == nb: nb = na + d
    ren = []
    for sub, exts in (("audio", AUDIO_EXT), ("images", IMG_EXT + BGV_EXT)):
        for f in os.listdir(os.path.join(p, sub)) if os.path.isdir(os.path.join(p, sub)) else []:
            r = re.match(r"^\s*(\d+)(.*)$", f)
            if r and f.lower().endswith(exts) and int(r.group(1)) in (na, nb):
                new = f"{(nb if int(r.group(1)) == na else na):02d}{r.group(2)}"
                ren.append((os.path.join(p, sub, f), os.path.join(p, sub, new)))
    ld = os.path.join(p, "lyrics")
    for f in os.listdir(ld) if os.path.isdir(ld) else []:
        st, ext = os.path.splitext(f)
        for s_, n_new in ((a["stem"], nb), (b["stem"], na)):
            if st.lower() == s_.lower():
                r = re.match(r"^\s*\d+(.*)$", s_); ren.append((os.path.join(ld, f), os.path.join(ld, f"{n_new:02d}{r.group(1) if r else ' ' + s_}{ext}")))
    tmp = [(src, dst, src + ".mv") for src, dst in ren]
    for src, dst, t in tmp: os.replace(src, t)
    for src, dst, t in tmp: os.replace(t, dst)

def delete_asset(proj, rel):
    p = safe_proj(proj); full = os.path.normpath(os.path.join(p, rel))
    top = os.path.relpath(full, p).replace("\\", "/").split("/")[0]
    if not full.startswith(p) or not (top in ("audio", "images", "lyrics", "cta") or top.startswith("logo.")): raise RuntimeError("tidak boleh")
    if os.path.isfile(full): os.remove(full)


# ---------------------------------------------------------------- preview video maju-mundur (dibuat sekali pakai ffmpeg, disimpan di _cache)
def ffmpeg_exe():
    f = shutil.which("ffmpeg")
    if f: return f
    try:
        import imageio_ffmpeg; return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None

PP = {}   # key -> "busy" | "error: ..." | "ok"
def pingpong_job(src, dst, key):
    ff = ffmpeg_exe()
    if not ff: PP[key] = "error: ffmpeg tidak ada"; return
    tmp = dst + ".tmp.mp4"
    vf = "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,fps=30,split[a][b];[b]reverse,trim=start_frame=1,setpts=PTS-STARTPTS[r];[a][r]concat=n=2:v=1:a=0"
    r = subprocess.run([ff, "-y", "-loglevel", "error", "-i", src, "-an", "-filter_complex", vf, "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "20", "-g", "15", "-pix_fmt", "yuv420p", "-movflags", "+faststart", tmp], capture_output=True, text=True)
    if r.returncode == 0 and os.path.exists(tmp):
        os.replace(tmp, dst); PP[key] = "ok"
    else:
        PP[key] = "error: " + (r.stderr or "")[-300:]

def pingpong_preview(proj, rel):
    p = safe_proj(proj); src = os.path.normpath(os.path.join(p, rel))
    if not src.startswith(p) or not os.path.isfile(src): raise FileNotFoundError(rel)
    cdir = os.path.join(p, "_cache"); os.makedirs(cdir, exist_ok=True)
    st = os.stat(src); name = re.sub(r"[^\w.-]", "_", os.path.splitext(os.path.basename(src))[0]) + f"_{int(st.st_mtime)}_{st.st_size}_pp720.mp4"
    dst = os.path.join(cdir, name); key = dst
    if os.path.exists(dst): return {"ready": True, "url": f"_cache/{name}"}
    if PP.get(key) != "busy" and not str(PP.get(key, "")).startswith("error"):
        PP[key] = "busy"; threading.Thread(target=pingpong_job, args=(src, dst, key), daemon=True).start()
    stt = PP.get(key, "busy")
    return {"ready": False, "error": stt[7:] if stt.startswith("error") else None}

# ---------------------------------------------------------------- Kaggle
def kaggle_api():
    try:
        from kaggle.api.kaggle_api_extended import KaggleApi
    except Exception as e:
        raise RuntimeError(f"Paket 'kaggle' belum bisa dipakai ({e}). Klik tombol 'Pasang paket kaggle'.")
    api = KaggleApi()
    try:
        api.authenticate()
    except SystemExit:
        raise RuntimeError("Login Kaggle gagal. Cek token: ~/.kaggle/access_token (token baru) atau ~/.kaggle/kaggle.json (legacy).")
    return api

def kaggle_user(api):
    u = api.get_config_value("username") or os.environ.get("KAGGLE_USERNAME")
    if not u:
        kj = os.path.join(os.path.expanduser("~"), ".kaggle", "kaggle.json")
        if os.path.exists(kj): u = json.load(open(kj)).get("username")
    if not u: raise RuntimeError("Username Kaggle tidak ditemukan di kaggle.json")
    return u

KDIR = os.path.join(os.path.expanduser("~"), ".kaggle")

def token_source():
    if os.environ.get("KAGGLE_API_TOKEN"): return "env KAGGLE_API_TOKEN"
    for f in ("access_token", "access_token.txt"):
        if os.path.exists(os.path.join(KDIR, f)): return f"token baru ({f})"
    if os.path.exists(os.path.join(KDIR, "kaggle.json")) or os.environ.get("KAGGLE_KEY"): return "kaggle.json (legacy)"
    if os.path.exists(os.path.join(KDIR, "credentials.json")): return "login OAuth (kaggle auth login)"
    return None

KAGGLE_ERR = {"msg": ""}
def kaggle_installed():
    # cek benar-benar bisa di-import (bukan cuma ada foldernya), misal error "No module named 'six'"
    r = subprocess.run([sys.executable, "-c", "import six, kaggle.api.kaggle_api_extended"], capture_output=True, text=True)
    KAGGLE_ERR["msg"] = (r.stderr.strip().splitlines() or [""])[-1] if r.returncode else ""
    return r.returncode == 0

TS = {"ok": False}
def token_status():
    if not TS["ok"]:
        if not kaggle_installed(): return "no_package"
        TS["ok"] = True
    return "ok" if token_source() else "no_token"

PIP = {"busy": False, "log": ""}
def pip_install():
    PIP["busy"] = True; PIP["log"] = "Memasang paket kaggle..."
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--upgrade", "kaggle", "six", "requests", "python-dateutil", "tqdm", "urllib3", "protobuf", "bleach", "python-slugify", "imageio-ffmpeg"], capture_output=True, text=True)
        PIP["log"] = ("Berhasil terpasang." if r.returncode == 0 and kaggle_installed() else "Gagal:\n" + (r.stderr or r.stdout)[-1500:])
    except Exception as e:
        PIP["log"] = f"Gagal: {e}"
    PIP["busy"] = False

def login_test():
    api = kaggle_api(); return {"ok": True, "user": kaggle_user(api), "source": token_source()}

NB_CELLS = [
    "# === CELL 1 — Install, library CUDA 12, salin mesin render ===\n" + open(os.path.join(ROOT, "cell1_install.py"), encoding="utf-8").read().split("\n", 1)[1]
    if os.path.exists(os.path.join(ROOT, "cell1_install.py")) else "",
    "# === CELL 2 — Konfigurasi dari aplikasi laptop (config.json tiap proyek) ===\n"
    "import json, glob, os\n"
    "CFGS = []\n"
    "import zipfile, shutil\n"
    "for p in sorted(glob.glob('/kaggle/input/**/config.json', recursive=True)):\n"
    "    d = os.path.dirname(p)\n"
    "    if not (os.path.isdir(os.path.join(d, 'audio')) or glob.glob(os.path.join(d, 'audio*.zip'))): continue  # bukan proyek Cukmai (mis. config.json model lain)\n"
    "    c = json.load(open(p, encoding='utf-8'))\n"
    "    zs = glob.glob(os.path.join(d, '*.zip'))\n"
    "    if zs:  # jaga-jaga: kalau Kaggle tidak membuka zip folder (audio.zip dst), ekstrak ke folder kerja\n"
    "        w = os.path.join('/kaggle/working/_input', os.path.basename(d)); shutil.copytree(d, w, dirs_exist_ok=True)\n"
    "        for z in glob.glob(os.path.join(w, '*.zip')): zipfile.ZipFile(z).extractall(os.path.join(w, os.path.splitext(os.path.basename(z))[0])); os.remove(z)\n"
    "        d = w\n"
    "    c['input_dir'] = d; CFGS.append(c)\n"
    "print(len(CFGS), 'proyek:', [c.get('output_name') for c in CFGS])\n",
    "# === CELL 3 — Render semua proyek (antre berurutan, 2 GPU per proyek) ===\n"
    "import sys; sys.path.insert(0, '/kaggle/working')\n"
    "import cukmai_engine as K\n"
    "hasil = K.render_batch(CFGS, {'output_dir': '/kaggle/working/output'})\n"
    "import shutil; shutil.rmtree('/kaggle/working/_input', ignore_errors=True)  # output yang diunduh cukup video + chapters\n"
    "print(hasil)\n",
]

def build_notebook(path):
    nb = {"cells": [{"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": c} for c in NB_CELLS if c],
          "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                       "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 4}
    json.dump(nb, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

def wait_dataset(api, ds, timeout=3600):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            st = str(api.dataset_status(ds)).lower()
        except Exception as e:
            st = f"? ({e})"
        jlog("Status dataset", ds, ":", st)
        if "ready" in st: return True
        if "error" in st: raise RuntimeError("Dataset gagal diproses Kaggle")
        time.sleep(15)
    raise RuntimeError("Dataset terlalu lama diproses")

def job_send(names, mode="api"):
    JOB.update(busy=True, state="mengirim", log=[])
    try:
        if not os.path.exists(ENGINE): raise RuntimeError("cukmai_engine.py tidak ada di folder aplikasi")
        api = kaggle_api(); user = kaggle_user(api); jlog("Login Kaggle sebagai", user)
        try:   # jangan timpa render yang masih jalan
            if mode != "api": raise Exception("lewati")
            st = str(kernel_status().get("status", "")).lower()
            if any(w in st for w in ("running", "queued")):
                raise RuntimeError("Render sebelumnya masih jalan/antre di Kaggle. Tunggu selesai (Cek status), unduh hasilnya, baru kirim lagi.")
        except RuntimeError: raise
        except Exception: pass   # notebook belum pernah ada
        sources = []
        for name in names:
            p = safe_proj(name); info = project_info(name)
            if not info["songs"]: raise RuntimeError(f"Proyek {name}: folder audio/ kosong")
            if not info["config"]:
                jlog(f"Proyek {name}: pengaturan belum disimpan, pakai pengaturan bawaan")
                info["config"] = {"_std": 2}
            slug = "cukmai-" + slugify(name); ds = f"{user}/{slug}"
            up = os.path.join(WORKDIR, slug); shutil.rmtree(up, ignore_errors=True); os.makedirs(up)
            for sub in ("audio", "images", "lyrics", "cta", "overlays", "fonts"):
                if os.path.isdir(os.path.join(p, sub)): shutil.copytree(os.path.join(p, sub), os.path.join(up, sub))
            for f in glob.glob(os.path.join(p, "logo.*")): shutil.copy(f, up)
            cfg = dict(info["config"]); cfg["output_name"] = slugify(name) + ".mp4"
            if cfg.get("_std") != 2:          # config lama: pakai standar YouTube (-14 LUFS, 8 Mbps)
                cfg["normalize_lufs"] = -14; cfg["_std"] = 2
                if cfg.get("video_bitrate") in (None, "7M"): cfg["video_bitrate"] = "8M"; cfg["video_maxrate"] = "12M"
            json.dump(cfg, open(os.path.join(up, "config.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            shutil.copy(ENGINE, up)
            json.dump({"title": slug, "id": ds, "licenses": [{"name": "CC0-1.0"}]}, open(os.path.join(up, "dataset-metadata.json"), "w"))
            exists = True
            try:
                api.dataset_status(ds)
            except Exception:
                exists = False
            jlog(("Update" if exists else "Membuat") + " dataset", ds, "(upload file, tunggu...)")
            if exists:
                api.dataset_create_version(up, "update dari aplikasi laptop", dir_mode="zip", quiet=True)
            else:
                api.dataset_create_new(up, public=False, dir_mode="zip", quiet=True)
            wait_dataset(api, ds); sources.append(ds)
            if cfg.get("vocal_separation", True) and cfg.get("enable_karaoke", True):
                sources.append(f"{user}/studio-audio-models")
        if mode != "api":     # jalur manual: hanya dataset + file notebook, tanpa antre lewat API
            nbp = os.path.join(ROOT, "cukmai_rendering.ipynb"); build_notebook(nbp)
            jlog("DATASET SIAP:", ", ".join(sorted(set(sources))))
            jlog("Notebook dibuat:", nbp)
            jlog("Langkah: kaggle.com > Create > New Notebook > File > Import Notebook > pilih file di atas > Add Input (dataset di atas) > Accelerator GPU T4 x2 > Run All.")
            JOB["state"] = "dataset siap"; return
        kd = os.path.join(WORKDIR, "_kernel"); shutil.rmtree(kd, ignore_errors=True); os.makedirs(kd)
        build_notebook(os.path.join(kd, "cukmai_rendering.ipynb"))
        json.dump({"id": f"{user}/{KERNEL_SLUG}", "title": KERNEL_TITLE, "code_file": "cukmai_rendering.ipynb", "language": "python",
                   "kernel_type": "notebook", "is_private": True, "enable_gpu": True, "enable_internet": True,
                   "machine_shape": "NvidiaTeslaT4", "dataset_sources": sorted(set(sources))},
                  open(os.path.join(kd, "kernel-metadata.json"), "w"), indent=1)
        jlog("Mengirim notebook + Save & Run (GPU T4 x2)...")
        r = api.kernels_push(kd, acc="NvidiaTeslaT4")
        url = getattr(r, "url", None) or f"https://www.kaggle.com/code/{user}/{KERNEL_SLUG}"
        err = getattr(r, "error", None)
        if err: raise RuntimeError(f"Kaggle menolak: {err}")
        jlog("TERKIRIM. Kaggle sekarang antre GPU lalu render sendiri; laptop boleh dimatikan.", url)
        JOB["state"] = "terkirim"
    except Exception as e:
        jlog("GAGAL:", e); traceback.print_exc(); JOB["state"] = "gagal"
    finally:
        JOB["busy"] = False

def kernel_status():
    api = kaggle_api(); user = kaggle_user(api)
    r = api.kernels_status(f"{user}/{KERNEL_SLUG}")
    st = getattr(r, "status", None) or (r.get("status") if isinstance(r, dict) else str(r))
    msg = getattr(r, "failure_message", None) or (r.get("failureMessage") if isinstance(r, dict) else "")
    return {"status": str(st), "message": msg or "", "url": f"https://www.kaggle.com/code/{user}/{KERNEL_SLUG}"}

def job_download(names):
    JOB.update(busy=True, state="mengunduh", log=[])
    try:
        api = kaggle_api(); user = kaggle_user(api)
        tmp = os.path.join(WORKDIR, "_output"); shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
        jlog("Mengunduh output notebook (bisa lama, file video besar)...")
        api.kernels_output(f"{user}/{KERNEL_SLUG}", tmp, force=True, quiet=False)
        got = [f for f in glob.glob(os.path.join(tmp, "**", "*"), recursive=True) if os.path.isfile(f)]
        for name in names:
            p = safe_proj(name); dst = os.path.join(p, "hasil"); os.makedirs(dst, exist_ok=True); s = slugify(name)
            for f in got:
                b = os.path.basename(f)
                if b == s + ".mp4" or b == s + "_chapters.txt":
                    shutil.copy(f, os.path.join(dst, b)); jlog("Tersimpan:", os.path.join(dst, b))
        JOB["state"] = "selesai"
    except Exception as e:
        jlog("GAGAL:", e); JOB["state"] = "gagal"
    finally:
        JOB["busy"] = False

# ---------------------------------------------------------------- HTTP
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _file(self, path):
        if not os.path.isfile(path): return self._json({"error": "not found"}, 404)
        size = os.path.getsize(path); ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        rng = self.headers.get("Range"); start, end = 0, size - 1
        if rng and rng.startswith("bytes="):
            a, b = rng[6:].split("-", 1); start = int(a) if a else 0; end = int(b) if b else size - 1
            self.send_response(206); self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype); self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1)); self.send_header("Cache-Control", "no-cache"); self.end_headers()
        with open(path, "rb") as f:
            f.seek(start); left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk: break
                try: self.wfile.write(chunk)
                except OSError: break          # termasuk ConnectionAbortedError di Windows saat browser seek
                left -= len(chunk)

    def do_GET(self):
        u = urlparse(self.path); path = unquote(u.path)
        try:
            if path in ("/", "/index.html"):
                idx = os.path.join(ROOT, "index.html")
                if os.path.isfile(idx):
                    return self._file(idx)
                # PLACEHOLDER sementara: index.html (68,7 KB) belum ada di VM.
                # Begitu Magrib mengirimnya, salin ke folder ini dan UI asli
                # langsung tampil — tidak ada kode yang perlu diubah.
                body = ("<html><head><meta charset='utf-8'><title>Cukmai Rendering Studio</title></head>"
                        "<body style='font-family:sans-serif;max-width:640px;margin:40px auto'>"
                        "<h1>Cukmai Rendering Studio</h1>"
                        "<p><b>UI asli belum tersedia:</b> file <code>index.html</code> belum ada di VM. "
                        "Begitu Magrib mengirimnya, salin ke folder aplikasi dan UI lengkap langsung tampil.</p>"
                        "<p>Server &amp; API tetap jalan: <a href='/api/projects'>/api/projects</a> &middot; "
                        "<a href='/api/runpod/status'>/api/runpod/status</a> &middot; "
                        "<a href='/api/job'>/api/job</a></p>"
                        "<p>Template &amp; config tetap diedit manual oleh Magrib lewat UI web ini.</p>"
                        "</body></html>").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/runpod/status":
                return self._json(runpod_status())
            if path == "/api/runpod/config":
                cfg = runpod_config()
                return self._json({"pod_url_configured": bool(cfg.get("pod_url")),
                                   "pod_name": cfg.get("pod_name", "cukmai-render"),
                                   "last_job_id": RUNPOD_STATE["last_job_id"]})
            if path == "/api/runpod/job":
                return self._json(JOB)
            if path == "/api/projects":
                names = sorted([d for d in os.listdir(PROJ) if os.path.isdir(os.path.join(PROJ, d))], key=str.lower)
                return self._json({"projects": names, "token": token_status(), "token_src": token_source(), "pip": PIP, "pkg_err": KAGGLE_ERR["msg"], "engine": os.path.exists(ENGINE)})
            if path.startswith("/api/project/"): return self._json(project_info(path[len("/api/project/"):]))
            if path.startswith("/api/pingpong/"):
                name, rel = path[len("/api/pingpong/"):].split("/", 1); return self._json(pingpong_preview(name, rel))
            if path == "/api/notebook":
                f = os.path.join(ROOT, "cukmai_rendering.ipynb")
                if not os.path.isfile(f): return self._json({"error": "belum dibuat"}, 404)
                b = open(f, "rb").read(); self.send_response(200); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Disposition", 'attachment; filename="cukmai_rendering.ipynb"'); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
            if path == "/api/job": return self._json(JOB)
            if path == "/api/status": return self._json(kernel_status())
            if path.startswith("/media/"):
                name, rel = path[len("/media/"):].split("/", 1)
                p = safe_proj(name); full = os.path.normpath(os.path.join(p, rel))
                if not full.startswith(p): return self._json({"error": "bad path"}, 400)
                return self._file(full)
            return self._json({"error": "not found"}, 404)
        except Exception as e:
            return self._json({"error": str(e)}, 500)

    def do_POST(self):
        u = urlparse(self.path); path = unquote(u.path)
        try:
            if path == "/api/upload":
                from urllib.parse import parse_qs
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                dst = upload_target(q.get("proj", ""), q.get("kind", ""), q.get("name", "file"), q.get("num"))
                n = int(self.headers.get("Content-Length") or 0); tmp = dst + ".part"
                with open(tmp, "wb") as f:
                    while n > 0:
                        chunk = self.rfile.read(min(1 << 20, n))
                        if not chunk: break
                        f.write(chunk); n -= len(chunk)
                if n > 0: os.remove(tmp); return self._json({"error": "upload terputus"}, 400)
                os.replace(tmp, dst)
                return self._json({"ok": True, "saved": os.path.relpath(dst, safe_proj(q["proj"])).replace("\\", "/")})
            if path == "/api/move":
                b = self._body(); move_song(b.get("name", ""), int(b.get("idx", 0)), int(b.get("dir", 1))); return self._json({"ok": True})
            if path == "/api/delete":
                b = self._body(); delete_asset(b.get("name", ""), b.get("rel", "")); return self._json({"ok": True})
            if path.startswith("/api/config/"):
                p = safe_proj(path[len("/api/config/"):]); cfg = self._body()
                json.dump(cfg, open(os.path.join(p, "config.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
                return self._json({"ok": True})
            if path == "/api/new":
                name = re.sub(r'[<>:"/\\|?*]', "", self._body().get("name", "")).strip()
                if not name: return self._json({"error": "nama kosong"}, 400)
                for sub in ("audio", "images", "lyrics", "cta", "hasil"): os.makedirs(os.path.join(PROJ, name, sub), exist_ok=True)
                return self._json({"ok": True, "name": name})
            if path == "/api/open":
                p = safe_proj(self._body().get("name", ""))
                if os.name == "nt": os.startfile(p)
                return self._json({"ok": True})
            if path == "/api/install_kaggle":
                if not PIP["busy"]: threading.Thread(target=pip_install, daemon=True).start()
                return self._json({"ok": True})
            if path == "/api/login_test":
                try: return self._json(login_test())
                except Exception as e: return self._json({"ok": False, "error": str(e)})
            if path == "/api/runpod/send":
                if JOB["busy"]: return self._json({"error": "Masih ada proses berjalan"}, 409)
                body = self._body(); names = body.get("names") or []
                if not names: return self._json({"error": "Pilih minimal 1 proyek"}, 400)
                threading.Thread(target=runpod_send, args=(names,), daemon=True).start()
                return self._json({"ok": True})
            if path in ("/api/send", "/api/download"):
                if JOB["busy"]: return self._json({"error": "Masih ada proses berjalan"}, 409)
                body = self._body(); names = body.get("names") or []
                if not names: return self._json({"error": "Pilih minimal 1 proyek"}, 400)
                if path == "/api/send":
                    threading.Thread(target=job_send, args=(names, body.get("mode", "api")), daemon=True).start()
                else:
                    threading.Thread(target=job_download, args=(names,), daemon=True).start()
                return self._json({"ok": True})
            return self._json({"error": "not found"}, 404)
        except Exception as e:
            return self._json({"error": str(e)}, 500)

def ensure_ffmpeg():
    if ffmpeg_exe(): return
    print("Memasang ffmpeg untuk preview video (sekali saja)...")
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "imageio-ffmpeg"])

if __name__ == "__main__":
    threading.Thread(target=ensure_ffmpeg, daemon=True).start()
    # Auto-install paket kaggle HANYA di laptop (Windows). Di VM ini (Linux)
    # transport Kaggle memang nonaktif (PEP 668: pip menolak install paket
    # kaggle) dan transport RunPod yang dipakai — jangan buang waktu / gagal
    # di pip install setiap kali aplikasi start. Tombol "Pasang paket kaggle"
    # di UI tetap tersedia kalau suatu saat dibutuhkan.
    if os.name == "nt" and not kaggle_installed():
        print("Paket kaggle belum ada, memasang sekarang (butuh internet)...")
        pip_install(); print(PIP["log"])
    # Bind host bisa di-override env: di VM/laptop tetap 127.0.0.1 (lokal saja);
    # di dalam pod RunPod, start.sh set CUKMAI_UI_HOST=0.0.0.0 supaya proxy
    # RunPod bisa meneruskan traffic ke port UI (8770).
    HOST = os.environ.get("CUKMAI_UI_HOST", "127.0.0.1")
    print(f"Cukmai Rendering Studio: http://{HOST}:{PORT}  (tutup jendela ini untuk berhenti)")
    print("Folder proyek:", PROJ)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
