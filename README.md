# HebSub Player

A Windows video player that plays a movie or episode with Hebrew subtitles automatically:
it finds a subtitle, syncs it to the audio and translates it to Hebrew while you watch.

**Status: all six milestones built.** Opening a file plays it at once while the core service identifies
it (name parsing, OpenSubtitles moviehash, TMDB cast), finds a subtitle, syncs it to the audio and
translates it to Hebrew with Gemini. The part being watched is translated first: English is shown
until the Hebrew for that section is ready, then swapped in without interrupting playback, and a
seek moves the work to the new position. Results are cached per file, so a second play is instant
and an interrupted translation resumes where it stopped.

Subtitle search order, first hit wins:

1. a cached Hebrew result for this file
2. existing Hebrew: embedded track, sidecar `.srt`, OpenSubtitles
3. English: cached, embedded track, sidecar `.srt`, OpenSubtitles (by file hash, then by title)
4. last resort: transcription with faster-whisper

Everything except embedded tracks and transcriptions is then aligned to the audio with ffsubsync,
falling back to alass.

Translation sends the lines in batches of 40, each with its slice of the audio, the preceding
lines for context, and the title, genre and cast list (character names with genders) so the
Hebrew uses the right grammatical gender. Every answer is validated (same line count and ids;
timings never come from the model) and retried or split on mismatch. Without a readable video
(metadata-only mode) the same translator works from text and cast list alone.

## Two job modes

| Mode | The client sends | What the service can do |
|---|---|---|
| Full | the path of a file the service can read | everything, including audio sync and audio-aware translation |
| Metadata-only | file name, size, duration and OpenSubtitles moviehash | match by hash, then by name; translate from text and cast list; no audio sync |

Metadata-only mode is for a client that plays a file the service cannot see, such as a TV playing
from a USB drive. Every job reports `match_type` (how the subtitle was found), `audio_synced`, and
`timing_may_be_off`: true when the subtitle was neither synced to the audio nor matched to this
exact file by hash, so the client should warn and offer a manual subtitle delay. A result produced
in full mode is reused by a later metadata-only request for the same file hash.

## Network access (for a TV)

Off by default. When turned on in Settings > TV and network, the service also listens on the home
network (port 8765 unless changed) the next time the player starts. A device must first send the
six-digit pairing code shown in Settings to `POST /pair`; it receives its own access token, which
works until the device is removed in Settings or network access is turned off. Five wrong codes
replace the code and pause pairing for a minute. Paired devices can start jobs and play videos
only from the library folders chosen in Settings, and can never read or change settings (the API
keys). Traffic is plain HTTP, so use this on a trusted home network only.

The LG TV app is in `webos/` (plain HTML and JavaScript, no build step). It pairs with the PC and
shows two sources, with the subtitles drawn by the app:

- **The PC's library**, streamed from the PC.
- **A USB drive attached to the TV** (rooted TVs only). The TV plays the file from the drive. The
  app starts `webos/usb-server.js` on the TV as root, through the Homebrew Channel; it serves the
  drive's videos and `.srt` files read-only, on port 8766, to callers that know a random key. The
  app then sends `POST /jobs {"url": ..., "filename": ..., "sidecars": [...]}` and the PC reads the
  video over the network, so this is full mode with audio sync. The service always fetches from the
  address the request came from, whatever host the URL names. For syncing, the PC first fetches the
  audio track once (about 8 MB/s over a TV's network port) and reports the progress in percent.
  The finished Hebrew subtitle is sent back (`save_url`) and the TV saves it next to the video, as
  `Movie.srt` or `Movie.he.srt`; an existing file is never replaced.

To package the app and install it on a rooted TV over SSH, run
`powershell -ExecutionPolicy Bypass -File scripts\install_webos.ps1 -TvIp <TV address>`; with
`-BuildOnly` it only writes `build\webos\app.ipk`. Background research is in
[docs/webos-plan.md](docs/webos-plan.md).

When the TV refuses a file (an audio or video format it cannot decode, such as DTS), the app
switches to a stream the PC converts while sending it: `GET /jobs/{id}/stream?start=<seconds>`,
an MPEG transport stream with the picture copied and the sound as stereo AAC. If the TV refuses
that too, the app asks again with `video=convert` and the PC also converts the picture to H.264
(1080p at most), on the graphics card when it can. For a USB video the PC reads the file from the
TV and sends the converted stream back, so the video crosses the network twice. A converted stream
cannot be seeked, so every jump starts a new stream (`GET /jobs/{id}/stream/start?at=<seconds>`
says where it will really begin). This path has automated tests on the PC side but has not yet
been confirmed on a TV.

## Layout

| Folder | What it is |
|---|---|
| `core/` | `hebsub-core`: headless FastAPI service that owns the pipeline and the cache. No UI code. |
| `windows-player/` | `hebsub-player`: PySide6 + mpv app. Starts the core service and talks to it over HTTP only. |
| `scripts/` | `fetch_binaries.ps1` downloads libmpv (with the Vulkan loader it needs), FFmpeg and alass into `vendor/` (git-ignored). `build_installer.ps1` builds the Windows package. |
| `packaging/` | PyInstaller spec, Inno Setup script, and the licence-notice generator. |
| `docs/` | Design documents. |

## Setup (development)

Requires Windows and Python 3.12 or newer.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".\core[dev,whisper]" -e ".\windows-player[dev]"
powershell -ExecutionPolicy Bypass -File scripts\fetch_binaries.ps1
```

## Run

```powershell
.\.venv\Scripts\python.exe -m hebsub_player                 # then open or drop a video
.\.venv\Scripts\python.exe -m hebsub_player "D:\Movies\film.mkv"
.\.venv\Scripts\python.exe -m pytest                        # tests
```

The core service can also run on its own: `python -m hebsub_core --port 8765`, with interactive
API docs at `http://127.0.0.1:8765/docs`.

## Build the Windows installer

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1
```

This creates `build\dist\HebSubPlayer\`, a folder that runs on a PC without Python:

| In the folder | What it is |
|---|---|
| `HebSubPlayer.exe` | the player |
| `hebsub-core.exe` | the subtitle service; the player starts it and talks to it over HTTP |
| `libmpv-2.dll`, `vendor\` | mpv, FFmpeg and alass |
| `licenses\` | every bundled component with its licence text and source address |

If [Inno Setup 6](https://jrsoftware.org/isinfo.php) is installed, the script also compiles
`build\installer\HebSubPlayer-Setup-<version>.exe`. The installer needs no administrator rights,
installs for the current user, and can add HebSub Player to the "Open with" list of video files
without making it the default player. Uninstalling keeps the settings and the cache.

## Keys

| Key | Action |
|---|---|
| Space, right-click | Play / pause |
| Left / Right | Seek 5 s (with Shift: 60 s) |
| Up / Down, mouse wheel | Volume |
| M | Mute |
| F, F11, double-click | Full screen (Esc leaves) |
| Z / X | Subtitles 0.1 s earlier / later (Shift+Z resets) |
| S | Subtitle size: small / medium / large |
| V | Picture: fit / fill screen (crop edges) / stretch |
| Ctrl+E | Export the Hebrew subtitle as an .srt file |
| Ctrl+O | Open a file |
| Ctrl+, | Settings (API keys, library folders, network access) |

## Settings and data

API keys and settings are stored in `%APPDATA%\HebSubPlayer\settings.json`, the cache in
`%LOCALAPPDATA%\HebSubPlayer\cache`. Neither is inside the repository.

When a Hebrew subtitle is complete, it is also saved next to the video as `Movie.srt` (same name
as the video), so other players and TVs find it and HebSub Player reuses it even after its cache
is cleared. An existing subtitle file is never overwritten: if `Movie.srt` is taken by another
language, `Movie.he.srt` is used. A half-finished translation is not saved. This can be turned
off in Settings.

## Licences

HebSub Player is licensed under GPL-3.0-or-later ([LICENSE](LICENSE)). It loads libmpv (GPL
build) and runs FFmpeg (LGPL build) and alass (GPL-3.0) as separate programs; see
`vendor/*/SOURCE.txt` after fetching the binaries. Among the Python packages, auditok (used by
ffsubsync) is GPL-3.0 and guessit is LGPL-3.0; the rest are MIT, BSD, Apache-2.0, MPL-2.0 or
PSF, all of which may be combined with GPL-3.0. A build lists every package in
`licenses\THIRD-PARTY-NOTICES.txt`.

If you give the package to other people, the GPL requires that they can also get the source
code: of HebSub Player itself, and of the GPL and LGPL parts (mpv, FFmpeg, alass, Qt). The
notices file points to where each was downloaded from; keep those sources available, or host
copies, for as long as you distribute the package.

This product uses the TMDB API but is not endorsed or certified by TMDB. Subtitles are provided
by OpenSubtitles.com.
