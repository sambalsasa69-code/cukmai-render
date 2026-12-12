# === CELL 1 — Install, library CUDA 12 (untuk whisper), cek hardware, salin mesin render ===
import subprocess, sys, os, glob, ctypes, shutil, torch
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "faster-whisper", "onnxruntime-gpu", "nvidia-cublas-cu12", "nvidia-cudnn-cu12==9.*"], check=False)
A = sorted(set(sum([glob.glob(p + "/nvidia/" + d + "/lib/lib*.so.*") for p in sys.path if p for d in ("cublas", "cudnn")], [])))
O = ["libcublasLt.", "libcublas.", "libcudnn_graph", "libcudnn_engines_precompiled", "libcudnn_heuristic", "libcudnn_ops", "libcudnn_cnn", "libcudnn_adv", "libcudnn."]
for f in [f for o in O for f in A if os.path.basename(f).startswith(o)]:
    ctypes.CDLL(f, mode=ctypes.RTLD_GLOBAL)
def sh(c): return subprocess.run(c, shell=True, capture_output=True, text=True).stdout.strip()
print(sh("nvidia-smi --query-gpu=name,memory.total --format=csv,noheader"))
print("GPU terdeteksi torch:", torch.cuda.device_count(), "| CPU:", os.cpu_count())
r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=s=256x256:d=0.2",
                    "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True)
print("NVENC:", "SIAP" if r.returncode == 0 else "TIDAK ADA (otomatis pakai libx264, lebih lambat)")
# mesin render: cukmai_engine.py dari dataset (Add Input) disalin ke /kaggle/working
eng = sorted(glob.glob("/kaggle/input/**/cukmai_engine.py", recursive=True))
if eng: shutil.copy(eng[0], "/kaggle/working/cukmai_engine.py"); print("Mesin render:", eng[0])
else: print("PERINGATAN: cukmai_engine.py belum ada di input. Tambahkan dataset yang berisi file itu.")
