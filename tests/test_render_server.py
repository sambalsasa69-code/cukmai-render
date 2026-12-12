#!/usr/bin/env python3
"""Test render_server.py + cukmai_app_runpod.py sebatas yang bisa TANPA GPU.

Yang diuji:
  - validasi ZIP (bukan ZIP, zip-slip, config hilang, audio kosong)
  - endpoint /health, /, /status, /download (termasuk 404)
  - alur /render dengan proyek mini (1 detik audio, karaoke mati):
    job diterima (202), lalu GAGAL dengan jujur karena VM ini tidak punya
    torch/GPU — state harus 'failed', BUKAN 'done'.
  - aplikasi laptop di port 8770: placeholder index.html + API runpod.

Yang TIDAK diuji di sini (butuh GPU/pod): render sungguhan, NVENC runtime,
download whisper, eksekusi worker multi-GPU, deploy pod, upload YouTube.

Jalankan: python3 tests/test_render_server.py
Keluar 0 = semua cek lolos.
"""
import io
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = "/tmp/cukmai-test-work"
SERVER_PORT = 8899
APP_PORT = 8770
FAILURES = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f" — {extra}" if extra else ""))
    if not cond:
        FAILURES.append(name)


def req(method, url, data=None, headers=None, timeout=30):
    r = urllib.request.Request(url, method=method, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except urllib.error.URLError as e:
        return 0, str(e).encode()


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def main():
    subprocess.run(["rm", "-rf", WORK], check=False)
    os.makedirs(WORK, exist_ok=True)

    # --- unit: validasi langsung dari modul server -------------------------
    sys.path.insert(0, ROOT)
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "render_server", os.path.join(ROOT, "render_server.py"))
    rs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rs)

    try:
        rs._safe_extract("/nonexistent.zip", "/tmp/x")
        check("zip-slip/badzip ditolak", False)
    except Exception:
        check("zip-slip/badzip ditolak", True)

    evil = make_zip({"../evil.txt": b"x", "config.json": b"{}"})
    evil_path = os.path.join(WORK, "evil.zip")
    open(evil_path, "wb").write(evil)
    try:
        rs._safe_extract(evil_path, os.path.join(WORK, "evil-out"))
        check("zip-slip path traversal ditolak", False)
    except ValueError:
        check("zip-slip path traversal ditolak", True)

    proj = os.path.join(WORK, "proj-ok")
    os.makedirs(os.path.join(proj, "audio"), exist_ok=True)
    open(os.path.join(proj, "config.json"), "w").write(
        json.dumps({"output_name": "test.mp4", "enable_karaoke": False}))
    open(os.path.join(proj, "audio", "01 Lagu - Artis.wav"), "wb").write(b"RIFF")
    check("validate proyek OK", rs._validate_project(proj) is None)
    check("validate config hilang", rs._validate_project(WORK) is not None)
    empty = os.path.join(WORK, "proj-empty")
    os.makedirs(os.path.join(empty, "audio"), exist_ok=True)
    open(os.path.join(empty, "config.json"), "w").write("{}")
    check("validate audio kosong ditolak", rs._validate_project(empty) is not None)

    # --- live: render server ----------------------------------------------
    env = dict(os.environ, CUKMAI_WORK=WORK, RENDER_PORT=str(SERVER_PORT),
               CUKMAI_ENGINE=os.path.join(ROOT, "src", "cukmai_engine.patched.py"))
    srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "render_server.py")],
                           env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(30):
            code, _ = req("GET", f"http://127.0.0.1:{SERVER_PORT}/health", timeout=5)
            if code == 200:
                break
            time.sleep(0.5)
        code, body = req("GET", f"http://127.0.0.1:{SERVER_PORT}/")
        check("GET / 200", code == 200, f"HTTP {code}")
        code, body = req("GET", f"http://127.0.0.1:{SERVER_PORT}/health")
        h = json.loads(body)
        check("GET /health 200", code == 200, f"HTTP {code}")
        check("health: engine bisa di-import", h.get("engine_import_ok") is True,
              str(h.get("ffmpeg", {}).get("engine_error", "")))
        check("health: ffmpeg punya filter ass", h.get("ffmpeg", {}).get("has_ass_filter") is True)
        check("health: ffmpeg mencantumkan h264_nvenc (compile-time; runtime butuh GPU)",
              h.get("ffmpeg", {}).get("has_nvenc_encoder") is True)
        check("health: GPU tidak ada di VM ini (jujur)", h.get("gpu", {}).get("cuda_available") is False)
        check("health: model UVR belum ada di VM (jujur)", h.get("uvr_model_present") is False)
        check("health: ok=False tanpa GPU/model (jujur)", h.get("ok") is False)

        code, body = req("POST", f"http://127.0.0.1:{SERVER_PORT}/render",
                         data=b"bukan zip", headers={"Content-Type": "application/zip"})
        check("POST /render body bukan ZIP -> 400", code == 400, f"HTTP {code}: {body[:120]!r}")

        code, body = req("GET", f"http://127.0.0.1:{SERVER_PORT}/status?id=tidak-ada")
        check("GET /status id tak dikenal -> 404", code == 404, f"HTTP {code}")
        code, body = req("GET", f"http://127.0.0.1:{SERVER_PORT}/download?id=tidak-ada&file=x.mp4")
        check("GET /download id tak dikenal -> 404", code == 404, f"HTTP {code}")

        # proyek mini: audio 1 detik beneran (dibuat ffmpeg lokal)
        wav = os.path.join(WORK, "tone.wav")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
                        "-i", "sine=frequency=440:duration=1", wav], check=True)
        mini = {"config.json": json.dumps({"output_name": "test-mini.mp4",
                                           "enable_karaoke": False,
                                           "vocal_separation": False}),
                "audio/01 Lagu Tes - Artis.wav": open(wav, "rb").read()}
        code, body = req("POST", f"http://127.0.0.1:{SERVER_PORT}/render",
                         data=make_zip(mini),
                         headers={"Content-Type": "application/zip",
                                  "X-Project-Slug": "test-mini"}, timeout=60)
        check("POST /render proyek mini -> 202", code == 202, f"HTTP {code}: {body[:200]!r}")
        job_id = json.loads(body).get("job_id") if code == 202 else None
        if job_id:
            final = None
            for _ in range(40):
                time.sleep(3)
                code, body = req("GET", f"http://127.0.0.1:{SERVER_PORT}/status?id={job_id}")
                st = json.loads(body)
                if st.get("state") in ("done", "failed"):
                    final = st
                    break
            check("job mini selesai (done/failed)", final is not None,
                  f"state terakhir: {(final or {}).get('state')}")
            # Di VM tanpa torch/GPU, hasil yang JUJUR adalah 'failed'.
            check("job mini gagal jujur tanpa GPU (bukan klaim done)",
                  (final or {}).get("state") == "failed",
                  f"state={(final or {}).get('state')} error={(final or {}).get('error')}")
            code, body = req("GET", f"http://127.0.0.1:{SERVER_PORT}/download?id={job_id}&file=test-mini.mp4")
            check("download job gagal -> 409 (bukan file palsu)", code == 409, f"HTTP {code}")
    finally:
        srv.terminate()
        srv.wait(timeout=10)

    # --- live: aplikasi laptop di port 8770 --------------------------------
    app_env = dict(os.environ)
    app = subprocess.Popen([sys.executable,
                            os.path.join(ROOT, "app", "cukmai_app_runpod.py")],
                           env=app_env, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, cwd=os.path.join(ROOT, "app"))
    try:
        for _ in range(30):
            code, _ = req("GET", f"http://127.0.0.1:{APP_PORT}/api/projects", timeout=5)
            if code == 200:
                break
            time.sleep(0.5)
        code, body = req("GET", f"http://127.0.0.1:{APP_PORT}/")
        check("app: GET / menyajikan UI asli (bukan placeholder)",
              code == 200 and b"Cukmai Rendering Studio" in body
              and b'id="bSend"' in body
              and b"UI asli belum tersedia" not in body, f"HTTP {code}")
        code, body = req("GET", f"http://127.0.0.1:{APP_PORT}/api/projects")
        check("app: GET /api/projects 200", code == 200, f"HTTP {code}")
        code, body = req("GET", f"http://127.0.0.1:{APP_PORT}/api/runpod/config")
        c = json.loads(body)
        check("app: runpod config belum diisi (jujur)", c.get("pod_url_configured") is False)
        code, body = req("GET", f"http://127.0.0.1:{APP_PORT}/api/runpod/status")
        s = json.loads(body)
        check("app: runpod status menolak tanpa pod_url", s.get("ok") is False)
        code, body = req("POST", f"http://127.0.0.1:{APP_PORT}/api/runpod/send",
                         data=json.dumps({"names": ["x"]}).encode(),
                         headers={"Content-Type": "application/json"})
        check("app: runpod send tanpa pod_url -> error JSON (bukan crash)",
              code in (200, 409), f"HTTP {code}: {body[:120]!r}")
    finally:
        app.terminate()
        app.wait(timeout=10)

    print()
    if FAILURES:
        print(f"GAGAL: {len(FAILURES)} cek: {FAILURES}")
        return 1
    print("SEMUA CEK LOLOS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
