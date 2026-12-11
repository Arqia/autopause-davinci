# Desain AutoPause Spotify untuk DaVinci Resolve

Dokumen keputusan dan arsitektur. Ringkasan pemakaian ada di
[`README.md`](README.md); dokumen ini mencatat *mengapa* bentuknya seperti
itu, supaya perubahan berikutnya tidak mengulang riset yang sama.

## Masalah

Saat editing di DaVinci Resolve, musik Spotify yang sedang diputar harus
berhenti setiap timeline di-play, dan kembali setelah playback berhenti —
tanpa intervensi manual, dan tanpa pernah menyalakan musik yang memang
sedang tidak diputar.

## Batasan keras dari platform (temuan riset)

1. **API scripting Resolve tidak punya status playback.** Di
   `DaVinciResolveScript.pyi` (Resolve 21.x) tidak ada
   `Play/Pause/IsPlaying/GetPlayState`; satu-satunya sinyal adalah
   `Timeline.GetCurrentTimecode()`.
2. **Sejak 21.1, scripting tingkat lanjut adalah fitur Studio** —
   release notes resmi Blackmagic: *"Advanced scripting now requires
   DaVinci Resolve Studio"*; kemampuan scripting Python dipindah ke Studio.
   Konsekuensinya:
   - *External scripting* (`Preferences > System > General > External
     scripting using: None/Local/Network`) hanya ada di Studio;
   - script `.py` dari menu Workspace hanya terdaftar di Studio;
   - macro Fusion `.setting` tidak punya akses ke status playback timeline
     sama sekali (konteksnya comp/tool).
3. Mesin target menjalankan **DaVinci Resolve Free 21.2.1.7**, jadi jalur
   API tidak bisa dipakai. Jalur Studio dipertahankan di repo untuk bila
   nanti di-upgrade.

## Dua jalur deteksi

| | Free (`daemon_free.py`) — dipakai | Studio (`daemon_studio.py`) |
|---|---|---|
| Sinyal | Peak meter audio per-proses WASAPI untuk `Resolve.exe` | Perubahan `GetCurrentTimecode()` via `scriptapp("Resolve")` |
| Definisi “playing” | Audio Resolve ≥ threshold pada 2 sampel berurutan | Playhead bergerak kontinu pada kecepatan playback wajar |
| Resume | Saat sunyi terdeteksi (2 sampel), tanpa jeda tambahan | Saat playhead berhenti terdeteksi, tanpa jeda tambahan |
| Kelemahan | Playback bisu tidak terpicu; scrubbing keyboard ikut terpicu (drag mouse disupresi, lihat bawah); jeda sunyi di timeline terlihat seperti stop | Scrubbing pelan secepat playback bisa terbaca sebagai play |

Keduanya berbagi: kontrol Spotify, logika resume kondisional, tray icon,
pid/stop file, dan konvensi penghentian bersih.

## Keputusan perilaku (hasil sesi desain)

- **Resume kondisional:** Spotify hanya di-play lagi bila daemon yang
  mem-pause-nya. Status dibaca dulu (`now-playing`) sebelum bertindak —
  tidak pernah menyentuh Spotify yang sudah pause dari awal atau yang
  dimainkan manual pengguna di tengah jalan.
- **Manual override dihormati:** daemon hanya bereaksi pada transisi
  mulai/berhenti; tidak memaksa Spotify tetap pause selama playback.
- **Tanpa jeda resume (`RESUME_DELAY = 0`):** setelah deteksi berhenti,
  resume langsung dipanggil. Latensi total ±0,5–0,8 detik berasal dari
  konfirmasi detektor dan panggilan CLI, bukan jeda buatan. Trade-off yang
  diterima: jeda sunyi singkat di dalam timeline ikut me-resume Spotify.
  Mengembalikan jeda = ubah satu konstanta (`2.0`) di kedua daemon.
- **Tidak pernah me-launch Spotify.** Bila tidak berjalan/status tidak
  diketahui, daemon diam dan mencatat ke log.
- **Scrubbing drag mouse tidak mem-pause (jalur Free):** gestur
  tekan-tahan + drag horizontal di jendela Resolve disampling dari thread
  monitor (`GetForegroundWindow`/`GetAsyncKeyState`/`GetCursorPos` tiap
  poll) dan menekan event audio selama gestur + linger 0,6 detik.
  Pendekatan hook `WH_MOUSE_LL` dicoba pertama kali dan **dibuang** —
  callback Python untuk setiap gerakan mouse membuat pointer pengguna
  terasa delay; polling tidak menyentuh jalur input sama sekali.
  Scrubbing keyboard (panah/shuttle) tidak disupresi.
- **Scope:** hanya Spotify desktop; semua halaman Resolve (jalur Studio);
  render/export tidak memicu.
- **Lifecycle:** daemon Free dijalankan manual dari `run_autopause.bat`
  (tray = kontrol). Daemon menunggu `Resolve.exe`, dan keluar sendiri —
  setelah resume bila perlu — saat Resolve ditutup setelah sempat
  terdeteksi. Jalur Studio dikendalikan toggle `Workspace > Scripts`.

## Kontrol Spotify

Utama: `spotify_cli.exe` bawaan instalasi Spotify (`pause`/`resume`
absolut, `now-playing --format json` →
`currently_playing.is_playing`). Fallback per-aksi bila CLI gagal: sesi
media Windows (SMTC) via PowerShell yang ditujukan ke sesi `Spotify.exe`.
Media-key sengaja tidak dipakai karena sifatnya toggle buta tanpa status.

## Arsitektur

```text
Free:   run_autopause.bat
          └─ daemon_free.py ── audio_meter.py (WASAPI, ctypes)
                │                └─ peak sesi Resolve.exe
                ├─ scrub_detector.py (polling gestur drag = supresi)
                └─ spotify_control.py ── spotify_cli.exe / SMTC PowerShell
                └─ TrayIcon (dibagi dengan jalur Studio) + log + pid/stop

Studio: Workspace Script (toggle)
          └─ spawn daemon_studio.py ── scriptapp("Resolve") polling timecode
                └─ (cabang Spotify & tray sama seperti di atas)
```

File runtime di folder project: `autopause.log`, `autopause.pid`,
`autopause.stop` (sinyal stop eksternal). Hanya satu daemon yang boleh
jalan; keduanya berbagi pid file yang sama (guard single-instance).

## Konstanta penting

| Konstanta | Nilai | Lokasi |
|---|---|---|
| `RESUME_DELAY` | `0.0` dtk | `daemon_free.py`, `daemon_studio.py` |
| `ACTIVE_PEAK_THRESHOLD` | `0.01` (peak WASAPI) | `daemon_free.py` |
| `POLL_INTERVAL` | `0.15` dtk | kedua daemon |
| `CONTIRM_*` | 2 sampel | detektor di kedua daemon |

## Keamanan

- Jalur Studio: External scripting cukup `Local` (jangan `Network`).
- Daemon Free tidak membuka port apa pun; ia hanya membaca meter sesi
  audio OS dan menjalankan `spotify_cli.exe` lokal.

## Verifikasi yang sudah dilakukan

- Riset API: stub `DaVinciResolveScript.pyi` dicari untuk semua metode
  playback (tidak ada); dokumentasi 21.2.1 dan release notes 21.1 via web.
- WASAPI meter: enumerasi sesi terbukti di mesin target; kontrol positif
  (proses yang merender tone) terbaca peak 0,366.
- Unit test: 19 test (detektor timecode, detektor audio, parser
  timecode/JSON, bentuk snapshot meter) — `python -m unittest discover -s tests`.
- Integrasi: spawn daemon → deteksi sesi Resolve → stop → exit 0, file
  pid/stop bersih; launcher `.bat` (pythonw + tray) teruji.
- Live 2026-12-11: dua siklus play/stop timeline bersuara di Resolve —
  Spotify pause otomatis saat audio mulai, resume saat berhenti.

## Bila nanti upgrade ke Studio

1. `Preferences > System > General > External scripting = Local`, restart.
2. `python install.py` (mendeteksi edisi dari registry) menginstall toggle
   Workspace Script dan memeriksa koneksi `scriptapp("Resolve")`.
3. Klik toggle; deteksi berpindah otomatis ke jalur timecode yang presisi.
