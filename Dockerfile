# ============================================================================
# Cukmai Rendering — RunPod GPU pod image
# Base: runpod/pytorch:2.4.0-py3.11-cuda12.4.1-devel-ubuntu22.04
#   (PyTorch 2.4.1, CUDA 12.4.1, Python 3.11, Ubuntu 22.04 — tag terverifikasi
#   sebagai template resmi RunPod, 2026-12-12)
#
# Isi image:
#   - cukmai_engine.py (versi ter-patch, 1 baris: pencarian model UVR juga di
#     CUKMAI_MODEL_DIR / /app/models / models/ di sebelah file)
#   - render_server.py (layanan HTTP kecil, port 8000)
#   - ffmpeg statis (BtbN) dengan filter libass + encoder h264_nvenc
#     (DIVERIFIKASI saat build: build GAGAL kalau salah satunya tidak ada)
#     Alasan ganti dari johnvansickle (2026-12-12): build johnvansickle 7.0.2
#     TIDAK punya encoder nvenc sama sekali, jadi gate nvenc selalu gagal.
#   - faster-whisper, onnxruntime-gpu, opencv-python-headless, Pillow, numpy
#   - Model UVR-MDX-NET-Voc_FT.onnx (66.762.490 byte, SHA256 terverifikasi)
#   - Font Poppins (Bold/SemiBold/Medium) + DejaVu fallback
#
# Whisper large-v3 (~3 GB) TIDAK di-bake secara default (BAKE_WHISPER=0):
#   - Menambah ~3 GB ke image -> push/pull lebih lama & mahal.
#   - faster-whisper mengunduh sekali saat pertama dipakai dan menyimpannya
#     di HF_HOME; dengan network volume RunPod, unduhan itu bertahan antar
#     pod (set HF_HOME ke volume). Render pertama dengan karaoke akan
#     menunggu unduhan ~3 GB (beberapa menit di jaringan RunPod).
#   - Kalau mau bake: docker build --build-arg BAKE_WHISPER=1 .
#
# Model UVR: sumber kebenaran adalah salinan di dataset Kaggle
# studio-audio-models. Build memakai URL publik resmi sebagai default, tapi
# kalau Magrib sudah punya salinan lokal, taruh file-nya di models/
# sebelum build — build akan memakai salinan lokal itu (SHA256 tetap dicek).
# ============================================================================
FROM runpod/pytorch:2.4.0-py3.11-cuda12.4.1-devel-ubuntu22.04

ARG UVR_MODEL_URL=https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/UVR-MDX-NET-Voc_FT.onnx
ARG UVR_MODEL_SHA256=534b2070fcc7df514b13ef660dc8cbb328679c2374d04354a5c42bb14ecce111
ARG UVR_MODEL_BYTES=66762490
ARG BAKE_WHISPER=0

ENV DEBIAN_FRONTEND=noninteractive \
    CUKMAI_MODEL_DIR=/app/models \
    HF_HOME=/app/.cache/huggingface \
    PYTHONUNBUFFERED=1

WORKDIR /app

# --- sistem: font fallback + alat unduh --------------------------------------
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
        fonts-dejavu-core curl ca-certificates xz-utils \
    && rm -rf /var/lib/apt/lists/*

# --- ffmpeg statis (libass + nvenc) ------------------------------------------
# BtbN FFmpeg-Builds, varian linux64-gpl statis (master latest) — diverifikasi
# 2026-12-12 di VM: filter "ass" ADA, encoder "h264_nvenc" ADA (keduanya lolos).
# johnvansickle 7.0.2 TIDAK punya nvenc, jadi build gagal di gate (run
# 48961591580). Tarball BtbN menaruh binary di bin/, bukan di root.
# PENTING: gate di bawah TIDAK boleh pakai `head -1` / `grep -q` — Dockerfile
# jalan dengan `bash -o pipefail`, dan pipa yang ditutup lebih awal membuat
# ffmpeg mati SIGPIPE (exit 141). Buktinya 2026-12-12: `ffmpeg -filters |
# grep -q " ass "` gagal 20/20 di VM; tanpa `-q` (grep baca semua input)
# rantai yang sama lolos 20/20, dan gate tetap gagal (exit 1) kalau polanya
# memang tidak ada. Jadi: `grep` tanpa `-q`, output dibuang ke /dev/null.
RUN curl -fsSL -o /tmp/ffmpeg.tar.xz \
        https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz \
    && mkdir -p /tmp/ffmpeg-static \
    && tar -xJf /tmp/ffmpeg.tar.xz -C /tmp/ffmpeg-static --strip-components=1 \
    && cp /tmp/ffmpeg-static/bin/ffmpeg /tmp/ffmpeg-static/bin/ffprobe /usr/local/bin/ \
    && rm -rf /tmp/ffmpeg.tar.xz /tmp/ffmpeg-static \
    && ffmpeg -hide_banner -version > /dev/null \
    && ffmpeg -hide_banner -filters 2>/dev/null | grep " ass " > /dev/null \
    && ffmpeg -hide_banner -encoders 2>/dev/null | grep "h264_nvenc" > /dev/null \
    && echo "OK: ffmpeg punya filter ass + encoder h264_nvenc"

# --- dependensi Python engine -------------------------------------------------
# torch + numpy sudah ada di base image runpod/pytorch.
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir \
        "faster-whisper>=1.0" \
        "onnxruntime-gpu>=1.19" \
        "opencv-python-headless>=4.8" \
        "Pillow>=10" \
        "numpy>=1.24"

# --- model UVR (lokal dulu, kalau tidak ada unduh dari URL resmi) ------------
RUN mkdir -p /app/models
COPY models/ /tmp/uvr-local/
RUN if [ -f /tmp/uvr-local/UVR-MDX-NET-Voc_FT.onnx ]; then \
        echo "Model UVR: memakai salinan lokal dari models/"; \
        cp /tmp/uvr-local/UVR-MDX-NET-Voc_FT.onnx /app/models/; \
    else \
        echo "Model UVR: mengunduh dari URL resmi TRvlvr/model_repo"; \
        curl -fsSL -o /app/models/UVR-MDX-NET-Voc_FT.onnx "$UVR_MODEL_URL"; \
    fi \
    && rm -rf /tmp/uvr-local \
    && test "$(stat -c%s /app/models/UVR-MDX-NET-Voc_FT.onnx)" = "$UVR_MODEL_BYTES" \
    && echo "$UVR_MODEL_SHA256  /app/models/UVR-MDX-NET-Voc_FT.onnx" | sha256sum -c - \
    && echo "OK: model UVR terverifikasi (ukuran + SHA256)"

# --- font Poppins (dipakai semua template; fallback DejaVu sudah via apt) ----
RUN mkdir -p /app/assets/fonts \
    && curl -fsSL -o /app/assets/fonts/Poppins-Bold.ttf \
        https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-Bold.ttf \
    && curl -fsSL -o /app/assets/fonts/Poppins-SemiBold.ttf \
        https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-SemiBold.ttf \
    && curl -fsSL -o /app/assets/fonts/Poppins-Medium.ttf \
        https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-Medium.ttf \
    && ls -l /app/assets/fonts/

# --- kode aplikasi -------------------------------------------------------------
COPY src/cukmai_engine.patched.py /app/cukmai_engine.py
COPY render_server.py /app/render_server.py

# --- Web UI di dalam pod -------------------------------------------------------
# Salinan UI (cukmai_app_runpod.py + index.html) jalan di port 8770 supaya
# Magrib bisa membuka + mengontrolnya lewat link publik proxy RunPod
# (https://<podid>-8770.proxy.runpod.net). UI ini mengirim render ke
# render service di container yang sama (pod_url ditulis start.sh).
# cukmai_engine.py ikut disalin ke /app/ui/ karena staging RunPod UI
# (_stage_project_runpod) menyalin file engine itu ke dalam ZIP proyek.
COPY app/cukmai_app_runpod.py app/index.html /app/ui/
COPY src/cukmai_engine.patched.py /app/ui/cukmai_engine.py
COPY start.sh /app/start.sh
RUN chmod +x /app/start.sh \
    && bash -n /app/start.sh \
    && python3 -m py_compile /app/ui/cukmai_app_runpod.py \
    && echo "OK: start.sh + UI app lolos sintaks"

# --- Whisper large-v3: opsional bake ------------------------------------------
RUN if [ "$BAKE_WHISPER" = "1" ]; then \
        python3 -c "from faster_whisper import WhisperModel; WhisperModel('large-v3', device='cpu', compute_type='int8'); print('OK: whisper large-v3 ter-bake')"; \
    else \
        echo "Whisper large-v3 TIDAK di-bake (diunduh sekali saat render karaoke pertama)"; \
    fi

# --- verifikasi akhir image ----------------------------------------------------
RUN python3 -c "import numpy, PIL, cv2, faster_whisper, onnxruntime, torch; print('OK: numpy/PIL/cv2/faster-whisper/onnxruntime/torch bisa di-import'); print('torch', torch.__version__, '| CUDA tersedia di build:', torch.cuda.is_available())" \
    && python3 -m py_compile /app/cukmai_engine.py /app/render_server.py \
    && echo "OK: sintaks engine + server lolos"

VOLUME ["/app/work"]
EXPOSE 8000 8770
CMD ["/app/start.sh"]
