# AutoPause Spotify untuk DaVinci Resolve

Mem-pause Spotify saat playback timeline dimulai di DaVinci Resolve, dan
me-resume-nya begitu playback/audio berhenti terdeteksi (tanpa jeda tambahan;
konstanta `RESUME_DELAY` di kedua daemon) — hanya jika pause-nya
tadi dilakukan oleh tool ini sendiri.

**Edisi terpasang di mesin ini: DaVinci Resolve Free 21.2** → yang dipakai
adalah **jalur audio** (`daemon_free.py`). Jalur timecode (`daemon_studio.py`)
disiapkan untuk bila nanti memakai Studio. `install.py` mendeteksi edisi dari
registry dan menjalankan kombinasi yang benar.

> Kenapa dua jalur? Sejak 21.1, *"Advanced scripting now requires DaVinci
> Resolve Studio"* (release notes resmi Blackmagic): Python di dalam Resolve
> dan external scripting (`Preferences > System > General > External scripting
> = Local`, hanya di Studio) tidak tersedia di Free. Di Free, tidak ada API
> playback sama sekali, jadi deteksinya lewat audio proses Resolve.exe.
> Di Studio, deteksi timecode jauh lebih presisi (bisu tetap terpicu,
> scrubbing diabaikan).

- **Platform:** Windows saja · **Spotify:** desktop per-user (`spotify_cli.exe`)
- **Tidak perlu install package Python apa pun** — stdlib + `pywin32` (tray,
  sudah terpasang) dan `spotify_cli.exe` bawaan Spotify.

## Mulai cepat

```
git clone https://github.com/Arqia/autopause-davinci.git
cd autopause-davinci
python install.py
```

Lalu ikuti cara pakai di bawah sesuai edisi Resolve-mu (`install.py`
memberitahukan jalur mana yang berlaku).

## Cara pakai — Free edition (mesin ini)

1. Double-click **`run_autopause.bat`** — daemon audio jalan tanpa console,
   tray icon muncul (status di klik kanan, **Stop AutoPause** untuk berhenti).
2. Buka Resolve seperti biasa. Daemon menunggu sesi audio `Resolve.exe`
   muncul, lalu:
   - Audio dari Resolve terdengar → Spotify di-pause (hanya bila sedang
     playing; status dicatat sebagai “kita yang pause”).
   - Audio berhenti → Spotify langsung di-resume (tidak ditimpa bila kamu
     play manual di tengah jalan).
   - Resolve ditutup setelah sempat terdeteksi → resume bila perlu, daemon exit.
3. Log: `autopause.log` di folder ini.

### Batasan jalur audio (diterima secara sadar)

- Playback **tanpa suara** (bagian timeline bisu, track di-mute, preview
  video saja) tidak memicu pause.
- **Scrubbing dengan drag mouse tidak mem-pause Spotify** (deteksi gestur
  drag di Resolve, lihat `scrub_detector.py`). Scrubbing via keyboard
  (tombol panah/shuttle) tetap menghasilkan audio dan ikut terpicu.
- Jeda sunyi di dalam timeline (antar-dialog, adegan sunyi) me-resume Spotify
  di tengah playback karena sekarang tanpa jeda tambahan; suara berikutnya
  langsung pause lagi. Bila ini mengganggu, naikkan `RESUME_DELAY` di
  `daemon_free.py` (mis. 2.0).

## Cara pakai — Studio edition

1. Sekali seumur hidup: `Preferences > System > General > External scripting
   = Local`, restart Resolve.
2. `python install.py` menyalin `workspace_script\AutoPauseSpotify.py` ke
   `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\`.
3. `Workspace > Scripts > Utility > AutoPauseSpotify` = toggle. Klik lagi
   untuk stop; daemon juga exit saat Resolve ditutup.

## Perilaku yang sama di kedua jalur

| Kejadian | Aksi |
|---|---|
| Playback/audio mulai | Pause Spotify hanya bila sedang playing |
| Berhenti terdeteksi | Resume langsung, hanya bila kita yang pause |
| Spotify tidak terbuka / sudah pause | Tidak disentuh, tidak dibuka |
| Kamu play Spotify manual di tengah playback | Dihormati (tidak di-pause ulang sampai transisi berikutnya) |
| Stop manual / Resolve ditutup | Resume dulu bila perlu, lalu exit |

Kontrol Spotify: `spotify_cli.exe pause|resume|now-playing --format json`
(absolute, khusus Spotify) dengan fallback SMTC PowerShell bila CLI gagal —
status selalu dibaca dulu supaya resume benar-benar kondisional.

## File

| File | Fungsi |
|---|---|
| `run_autopause.bat` | Launcher Free (pythonw, tanpa console) |
| `daemon_free.py` | Daemon audio: WASAPI metering → pause/resume, tray, log |
| `audio_meter.py` | Enumerasi sesi audio Windows per-proses via ctypes COM (stdlib) |
| `scrub_detector.py` | Deteksi gestur scrubbing drag-mouse di Resolve via polling (supresi pause) |
| `daemon_studio.py` | Daemon Studio: polling timecode via scripting API (+ tray bersama) |
| `workspace_script\AutoPauseSpotify.py` | Toggle Workspace Scripts (Studio saja) |
| `spotify_control.py` | Kontrol Spotify (CLI + fallback SMTC) |
| `install.py` | Deteksi edisi + cek prasyarat + install jalur yang benar |
| [`DESIGN.md`](DESIGN.md) | Keputusan desain, arsitektur, keterbatasan, bukti verifikasi |
| `tests\` | Unit test detektor (timecode & audio) dan parsing Spotify |

Runtime files: `autopause.log`, `autopause.pid`, `autopause.stop` — aman
dihapus saat daemon mati. Hanya satu daemon (Free **atau** Studio) yang
boleh jalan dalam satu waktu; keduanya berbagi pid file yang sama.

## Troubleshooting

- **Free: Spotify tidak pause saat play** → pastikan timeline memang ada
  suaranya (unmute track, audio scrubbing bukan syarat — play normal saja),
  lalu cek `autopause.log` untuk baris `Resolve audio started`.
- **Free: tray tidak muncul** → jalankan `python daemon_free.py` di terminal
  untuk melihat error-nya; pastikan `pywin32` terpasang.
- **Studio: “Could not connect to Resolve”** → External scripting belum
  `Local`, atau Resolve belum ter-load penuh.
- **Studio: script tidak muncul di Workspace > Scripts** → pastikan edisi
  Studio dan file ada di folder `Utility` (jalankan `install.py`).

## Uninstall

Stop daemon (tray / toggle), lalu hapus folder project ini. Untuk Studio:
hapus juga `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility\AutoPauseSpotify.py`.

## Test

```
python -m unittest discover -s tests -v
```
