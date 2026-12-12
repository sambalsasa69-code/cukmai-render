# Kontrak helper connector `custom.runpod`

Dokumen ini mencatat interface NYATA helper connector Secure Vault
`custom.runpod` (kunci API RunPod Magrib, connected 2026-12-12), yang
dipakai launcher Cukmai Render Pod (`scripts/runpod_api.py`) untuk SEMUA
request ber-auth ke RunPod. Launcher TIDAK PERNAH menerima, mencetak,
atau menyimpan nilai kunci.

## Helper yang dipakai

```
~/workspace/custom-connectors/custom.runpod/bin/runpod.py
```

Jalur ini sudah di-hardcode di `scripts/runpod_api.py` (`HELPER`). Helper
memakai surrogate dari `dynamic_credentials.py`; Muse menukar surrogate
dengan credential asli hanya pada request yang disetujui ke host terdaftar
(`api.runpod.io`, REST API v2). Helper TIDAK BOLEH mencetak nilai credential ke
stdout, stderr, atau log mana pun.

## Interface helper (sudah ada — jangan diubah sepihak)

```
python3 <helper> list-pods
python3 <helper> get-pod <pod-id>
python3 <helper> create-pod <body.json>
python3 <helper> stop-pod <pod-id>
python3 <helper> start-pod <pod-id>
python3 <helper> restart-pod <pod-id>
python3 <helper> terminate-pod <pod-id>
python3 <helper> get-balance
```

Helper juga punya `pod-action <id> <start|stop|restart|terminate>` dan
`update-pod <id> <body.json>` — launcher tidak memakainya.

- `create-pod` membaca request body dari **file JSON** (bukan argumen).
  Body minimal REST API v2: `{"name", "image", "gpu": {"id", "count"},
  "disk", "ports", "env"}` (opsional: `"mounts": {"persistent":
  {"size", "path"}}`). Field v1 (`imageName`, `gpuTypeIds`,
  `containerDiskInGb`, `volumeInGb`, `volumeMountPath`) ditolak API v2
  dengan 422 — jangan dipakai.
- Sukses: helper mencetak JSON respons API apa adanya ke **stdout**,
  exit 0.
- Gagal: helper mencetak `error: ...` ke **stderr**, exit 1 (atau 2
  untuk input salah / perintah tidak dikenal). Launcher mengubahnya
  menjadi `RuntimeError` dengan detail yang dibatasi 1000 karakter.
- `list-pods` adalah bacaan tanpa efek samping — dipakai sebagai bukti
  credential bekerja sebelum deploy pertama (lihat Checklist di README).
  `get-balance` butuh scope billing:read yang tidak dimiliki kunci ini
  (terbukti 2026-12-12: 403 billing:read) — cek saldo di konsol RunPod.
  (Perintah `get-user` TIDAK ADA di helper v2 yang nyata; jangan dipakai.)

## Operasi yang dipakai launcher

| Operasi launcher | Perintah helper |
|---|---|
| Buat pod | `create-pod <body.json>` |
| Status pod | `get-pod <pod-id>` |
| Matikan pod | `terminate-pod <pod-id>` |
| Bukti credential (checklist) | `list-pods` |
| (cadangan) daftar pod | `list-pods` |

`create-pod` launcher menulis body ke file temp di `/tmp` (tidak berisi
secret — hanya nama, image, GPU, env `HF_HOME`) dan menghapusnya lagi
setelah dipakai.

## Perilaku launcher kalau helper belum ada

`scripts/runpod_api.py` memeriksa keberadaan file helper sebelum request
apa pun. Kalau belum ada, launcher gagal cepat (exit 2) dengan pesan:

> ERROR: credential RunPod belum tersedia. Kunci API RunPod tersimpan di
> Secure Vault sebagai connector `custom.runpod` — JANGAN tulis kunci ke
> file env, file config, chat, atau log. Yang belum ada: helper connector
> ~/workspace/custom-connectors/custom.runpod/bin/runpod.py ...

Tidak ada request jaringan, tidak ada `.pod_state.json` yang ditulis,
tidak ada kunci yang diminta dengan cara lain.

## Yang TIDAK BOLEH dilakukan

- Jangan menambahkan cara lain memasukkan kunci (env `RUNPOD_API_KEY`,
  file `~/.config/cukmai-render/runpod_api_key`, atau argumen). Cara-cara
  itu sudah dihapus dari launcher dan dokumen (2026-12-12) — kuncinya
  hanya ada di Secure Vault.
- Jangan mengubah interface helper tanpa mengubah `scripts/runpod_api.py`
  dan dokumen ini bersamaan, karena launcher bergantung pada perintah
  di atas persis seperti tertulis.
