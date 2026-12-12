# render_server.py — layanan HTTP kecil di dalam pod RunPod Cukmai Rendering.
#
# Endpoint (stdlib http.server saja, tanpa dependensi tambahan):
#   GET  /                  halaman status sederhana
#   GET  /health            JSON: engine, ffmpeg (ass + nvenc), GPU, model, disk
#   POST /render            body = file ZIP proyek (max 10 GB), header
#                           X-Project-Slug opsional. ZIP berisi folder proyek
#                           seperti _kirim/<slug>/ di aplikasi laptop:
#                           audio/, images/, lyrics/, cta/, logo.*, config.json
#                           (+ salinan cukmai_engine.py diabaikan, engine pod
#                           yang dipakai). Balasan: {"job_id": ...} atau 409
#                           kalau ada render lain yang sedang jalan.
#   GET  /status?id=<id>    JSON state job: queued/preparing/rendering/
#                           done/failed + log tail + file output
#   GET  /download?id=<id>&file=<nama>   unduh mp4 / chapters (.txt) hasil
#
# Satu render dalam satu waktu; job kedua ditolak 409 (bukan antre diam-diam).
# Render memakai engine lewat import render_batch dengan input_dir /
# output_dir / temp_dir diisi eksplisit — engine tidak diubah selain patch
# pencarian model UVR (lihat cukmai_engine.patched.py).
# Resume: chunk_XXX.mp4 + penanda .done di temp_dir dipertahankan per job;
# render ulang job yang sama melewati lagu yang sudah jadi (logika engine).
# Error dilaporkan jujur: state "failed" + pesan error, tidak pernah klaim
# "done" kalau file mp4 tidak ada.
#
# Port: env RENDER_PORT (default 8000). Kerja: env CUKMAI_WORK (/app/work).
# Engine: env CUKMAI_ENGINE (/app/cukmai_engine.py).
import contextlib
import glob
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("RENDER_PORT", "8000"))
WORK_ROOT = os.environ.get("CUKMAI_WORK", "/app/work")
ENGINE_PATH = os.environ.get("CUKMAI_ENGINE", "/app/cukmai_engine.py")
MAX_ZIP_BYTES = 10 * 1024 * 1024 * 1024  # 10 GB
AUDIO_EXT = (".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".opus")

JOBS = {}          # job_id -> dict (juga ditulis ke jobs/<id>.json)
JOBS_LOCK = threading.Lock()
CURRENT_LOCK = threading.Lock()
CURRENT_JOB = {"id": None}   # id job yang sedang render (satu render dlm satu waktu)


def log_line(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _jobs_dir():
    d = os.path.join(WORK_ROOT, "jobs")
    os.makedirs(d, exist_ok=True)
    return d


def _save_job(job):
    with JOBS_LOCK:
        JOBS[job["id"]] = job
    with open(os.path.join(_jobs_dir(), job["id"] + ".json"), "w", encoding="utf-8") as f:
        json.dump(job, f, ensure_ascii=False, indent=1)


def _load_job(job_id):
    with JOBS_LOCK:
        if job_id in JOBS:
            return JOBS[job_id]
    p = os.path.join(_jobs_dir(), job_id + ".json")
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            job = json.load(f)
        with JOBS_LOCK:
            JOBS[job_id] = job
        return job
    return None


def _log_tail(job, n=60):
    p = os.path.join(WORK_ROOT, "jobs", job["id"] + ".log")
    if not os.path.isfile(p):
        return []
    with open(p, encoding="utf-8", errors="ignore") as f:
        lines = f.read().splitlines()
    return lines[-n:]


def _safe_extract(zip_path, dest):
    """Ekstrak ZIP dengan perlindungan zip-slip; kembalikan daftar file."""
    out = []
    with zipfile.ZipFile(zip_path) as zf:
        for m in zf.infolist():
            target = os.path.normpath(os.path.join(dest, m.filename))
            if not target.startswith(os.path.normpath(dest) + os.sep):
                raise ValueError(f"entri ZIP tidak aman (keluar folder): {m.filename!r}")
            if m.is_dir():
                os.makedirs(target, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(m) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                out.append(target)
    return out


def _find_project_root(extract_dir):
    """Cari folder yang berisi config.json + audio/ (boleh di root zip atau
    satu level di bawah, seperti _kirim/<slug>/)."""
    cands = [extract_dir] + sorted(
        d for d in (os.path.join(extract_dir, x) for x in os.listdir(extract_dir))
        if os.path.isdir(d))
    for d in cands:
        if (os.path.isfile(os.path.join(d, "config.json"))
                and os.path.isdir(os.path.join(d, "audio"))):
            return d
    return None


def _validate_project(root):
    if not os.path.isfile(os.path.join(root, "config.json")):
        return "config.json tidak ditemukan di dalam ZIP"
    audios = [f for f in os.listdir(os.path.join(root, "audio"))
              if f.lower().endswith(AUDIO_EXT)]
    if not audios:
        return "folder audio/ kosong (tidak ada file audio)"
    try:
        cfg = json.load(open(os.path.join(root, "config.json"), encoding="utf-8"))
    except Exception as e:
        return f"config.json tidak bisa dibaca: {e}"
    if not isinstance(cfg, dict):
        return "config.json bukan objek JSON"
    return None


def _load_engine():
    spec = importlib.util.spec_from_file_location("cukmai_engine", ENGINE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_job(job):
    """Jalan di thread latar; semua error ditangkap dan dicatat jujur."""
    job_dir = os.path.join(WORK_ROOT, "jobs", job["id"])
    input_dir = os.path.join(job_dir, "input")
    output_dir = os.path.join(job_dir, "output")
    temp_dir = os.path.join(job_dir, "temp")
    assets_dir = os.path.join(job_dir, "assets")
    log_path = os.path.join(WORK_ROOT, "jobs", job["id"] + ".log")
    try:
        job["state"] = "preparing"
        job["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _save_job(job)
        cfg = dict(job["config"])
        cfg["input_dir"] = input_dir
        cfg["output_dir"] = output_dir
        cfg["temp_dir"] = temp_dir
        cfg["assets_dir"] = assets_dir
        engine = _load_engine()
        with open(log_path, "a", encoding="utf-8") as lf:
            with contextlib.redirect_stdout(lf), contextlib.redirect_stderr(lf):
                job["state"] = "rendering"
                job["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                _save_job(job)
                result = engine.render_batch([cfg], {})
        out_name = cfg.get("output_name") or "final_cukmai.mp4"
        mp4 = os.path.join(output_dir, out_name)
        if not os.path.isfile(mp4):
            # Engine menamai output sendiri kalau output_name tidak diisi
            # (default engine: cukmai_01.mp4) — pakai mp4 yang benar-benar ada.
            found = sorted(glob.glob(os.path.join(output_dir, "*.mp4")),
                           key=os.path.getsize, reverse=True)
            if found:
                mp4 = found[0]
                out_name = os.path.basename(mp4)
        base = os.path.splitext(out_name)[0]
        chapters = os.path.join(output_dir, base + "_chapters.txt")
        if result and result[0] and os.path.isfile(mp4):
            job["state"] = "done"
            job["output"] = {
                "mp4": os.path.basename(mp4),
                "mp4_bytes": os.path.getsize(mp4),
                "chapters": os.path.basename(chapters) if os.path.isfile(chapters) else None,
            }
        else:
            job["state"] = "failed"
            job["error"] = ("render_batch selesai tanpa file output "
                            f"(mp4 tidak ditemukan: {mp4})")
    except Exception as e:
        job["state"] = "failed"
        job["error"] = f"{type(e).__name__}: {e}"
        try:
            with open(log_path, "a", encoding="utf-8") as lf:
                lf.write(f"\n[ERROR] {job['error']}\n")
        except OSError:
            pass
    job["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _save_job(job)
    log_line(f"job {job['id']}: {job['state']}")
    with CURRENT_LOCK:
        if CURRENT_JOB["id"] == job["id"]:
            CURRENT_JOB["id"] = None


def _ffmpeg_info():
    ff = shutil.which("ffmpeg")
    info = {"path": ff, "version": None, "has_ass_filter": False,
            "has_nvenc_encoder": False}
    if not ff:
        return info
    try:
        r = subprocess.run([ff, "-hide_banner", "-version"],
                           capture_output=True, text=True, timeout=10)
        info["version"] = (r.stdout.splitlines() or [""])[0]
        r = subprocess.run([ff, "-hide_banner", "-filters"],
                           capture_output=True, text=True, timeout=15)
        info["has_ass_filter"] = " ass " in r.stdout
        r = subprocess.run([ff, "-hide_banner", "-encoders"],
                           capture_output=True, text=True, timeout=15)
        info["has_nvenc_encoder"] = "h264_nvenc" in r.stdout
    except Exception as e:
        info["error"] = str(e)
    return info


def _gpu_info():
    info = {"torch_available": False, "cuda_available": False, "device_count": 0}
    try:
        import torch
        info["torch_available"] = True
        info["torch_version"] = torch.__version__
        info["cuda_available"] = torch.cuda.is_available()
        info["device_count"] = torch.cuda.device_count() if torch.cuda.is_available() else 0
        if torch.cuda.is_available():
            info["devices"] = [torch.cuda.get_device_name(i)
                               for i in range(torch.cuda.device_count())]
    except Exception as e:
        info["error"] = f"{type(e).__name__}: {e}"
    return info


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _send_file(self, path, filename):
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and rng.startswith("bytes="):
            a, b = rng[6:].split("-", 1)
            start = int(a) if a else 0
            end = int(b) if b else size - 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", "video/mp4" if filename.endswith(".mp4")
                         else "text/plain; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except OSError:
                    break
                left -= len(chunk)

    def do_GET(self):
        u = urlparse(self.path)
        path, q = u.path, parse_qs(u.query)
        try:
            if path == "/":
                body = ("<html><body><h1>Cukmai Rendering — pod siap</h1>"
                        "<p>GET /health &middot; POST /render (ZIP proyek) &middot; "
                        "GET /status?id=... &middot; GET /download?id=...&amp;file=...</p>"
                        "</body></html>").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/health":
                ff = _ffmpeg_info()
                gpu = _gpu_info()
                model = os.path.join(os.environ.get("CUKMAI_MODEL_DIR", "/app/models"),
                                     "UVR-MDX-NET-Voc_FT.onnx")
                try:
                    engine = _load_engine()
                    engine_ok = hasattr(engine, "render_batch")
                except Exception as e:
                    engine_ok = False
                    ff["engine_error"] = f"{type(e).__name__}: {e}"
                total, used, free = shutil.disk_usage(WORK_ROOT)
                return self._json({
                    "ok": bool(engine_ok and ff["path"] and ff["has_ass_filter"]
                               and ff["has_nvenc_encoder"] and gpu.get("cuda_available")),
                    "engine_import_ok": engine_ok,
                    "ffmpeg": ff,
                    "gpu": gpu,
                    "uvr_model_present": os.path.isfile(model),
                    "disk_free_gb": round(free / 1e9, 2),
                    "jobs_dir": os.path.isdir(_jobs_dir()),
                })
            if path == "/status":
                job = _load_job((q.get("id") or [""])[0])
                if not job:
                    return self._json({"error": "job tidak ditemukan"}, 404)
                out = dict(job)
                out["log_tail"] = _log_tail(job)
                return self._json(out)
            if path == "/download":
                job = _load_job((q.get("id") or [""])[0])
                if not job:
                    return self._json({"error": "job tidak ditemukan"}, 404)
                if job.get("state") != "done":
                    return self._json({"error": f"job belum selesai (state: {job.get('state')})"}, 409)
                fname = (q.get("file") or [""])[0]
                if fname not in ((job.get("output") or {}).get("mp4"),
                                 (job.get("output") or {}).get("chapters")):
                    return self._json({"error": "nama file tidak dikenal"}, 400)
                fpath = os.path.join(WORK_ROOT, "jobs", job["id"], "output", fname)
                if not os.path.isfile(fpath):
                    return self._json({"error": "file output tidak ada di disk"}, 404)
                return self._send_file(fpath, fname)
            return self._json({"error": "not found"}, 404)
        except Exception as e:
            return self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path != "/render":
            return self._json({"error": "not found"}, 404)
        try:
            with CURRENT_LOCK:
                if CURRENT_JOB["id"] is not None:
                    return self._json({"error": "ada render lain yang sedang jalan",
                                       "running_job": CURRENT_JOB["id"]}, 409)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n <= 0:
                    return self._json({"error": "body kosong, kirim file ZIP proyek"}, 400)
                if n > MAX_ZIP_BYTES:
                    return self._json({"error": "ZIP terlalu besar (maks 10 GB)"}, 413)
                slug = (self.headers.get("X-Project-Slug") or "").strip()
                job_id = f"{slug or 'proyek'}-{time.strftime('%Y%m%d-%H%M%S')}"
                job_dir = os.path.join(WORK_ROOT, "jobs", job_id)
                os.makedirs(job_dir, exist_ok=True)
                zip_path = os.path.join(job_dir, "project.zip")
                left = n
                with open(zip_path, "wb") as f:
                    while left > 0:
                        chunk = self.rfile.read(min(1 << 20, left))
                        if not chunk:
                            break
                        f.write(chunk)
                        left -= len(chunk)
                if left > 0:
                    return self._json({"error": "upload ZIP terputus"}, 400)
                extract_dir = os.path.join(job_dir, "extract")
                os.makedirs(extract_dir, exist_ok=True)
                try:
                    _safe_extract(zip_path, extract_dir)
                except (zipfile.BadZipFile, ValueError) as e:
                    return self._json({"error": f"ZIP tidak valid: {e}"}, 400)
                root = _find_project_root(extract_dir)
                if not root:
                    return self._json({"error": "ZIP harus berisi config.json + folder audio/ (di root atau satu level di bawah)"}, 400)
                err = _validate_project(root)
                if err:
                    return self._json({"error": err}, 400)
                cfg = json.load(open(os.path.join(root, "config.json"), encoding="utf-8"))
                input_dir = os.path.join(job_dir, "input")
                shutil.copytree(root, input_dir, dirs_exist_ok=True)
                job = {"id": job_id, "slug": slug or cfg.get("output_name", "proyek"),
                       "state": "queued", "config": cfg,
                       "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                       "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                       "output": None, "error": None}
                with CURRENT_LOCK:
                    if CURRENT_JOB["id"] is not None:
                        shutil.rmtree(job_dir, ignore_errors=True)
                        return self._json({"error": "ada render lain yang sedang jalan",
                                           "running_job": CURRENT_JOB["id"]}, 409)
                    CURRENT_JOB["id"] = job_id
                _save_job(job)
                open(os.path.join(WORK_ROOT, "jobs", job_id + ".log"), "w").write("")
                threading.Thread(target=_run_job, args=(job,), daemon=True).start()
                return self._json({"job_id": job_id, "state": "queued"}, 202)
            finally:
                pass
        except Exception as e:
            return self._json({"error": f"{type(e).__name__}: {e}"}, 500)


if __name__ == "__main__":
    os.makedirs(WORK_ROOT, exist_ok=True)
    _jobs_dir()
    log_line(f"Cukmai render server: http://0.0.0.0:{PORT} (work: {WORK_ROOT}, engine: {ENGINE_PATH})")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
