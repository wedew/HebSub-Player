# Plan for the LG TV (webOS) client

Status: plan only. Nothing here is built. Researched on 2026-12-05.

How to read the evidence in this document:

- **LG docs** means a page on webostv.developer.lge.com or a statement by LG staff on its forum.
- **Community** means a single report by another developer. Treat it as a lead, not a fact.
- **Not verified** means nobody has confirmed it; it needs a test on a real TV.

Nothing in this plan has been tested on a TV by this project. The test list at the end comes
first in the work order for that reason.

## Summary

1. **Playing from the PC over the home network is the main path.** It needs nothing from webOS
   that LG does not document, and the service already has what it needs: pairing, video streaming
   with range requests, WebVTT subtitles, job progress events. This is full mode, so the TV gets
   audio-synced, audio-aware Hebrew subtitles.
2. **Playing from a USB drive is much more limited than the original idea assumed.** A normal
   (non-rooted) webOS app cannot list the files on a USB drive and cannot read their bytes, so
   the TV cannot compute the OpenSubtitles hash and cannot even show a file picker. It can only
   *play* a file whose full path it already knows.
3. **The proposed way around that: prepare the drive on the PC.** Before the drive goes to the
   TV, the PC scans it, computes the hashes and gets the Hebrew subtitles. The TV app then gets
   the file list from the PC over the network and plays the files from the drive. This still
   depends on one community-reported behaviour (playing a `file://` path), so it must be tested
   before any work is spent on it.

## The two playback sources

### A. Network streaming from the PC (full mode)

The video file is on the PC, inside a library folder chosen in Settings.

1. Pair once: the user types the PC's address and the six-digit code. The app calls `POST /pair`
   and stores the returned token.
2. `GET /library` gives the file list.
3. `POST /jobs {"path": ...}` starts a full-mode job. `GET /jobs/{id}/events` (server-sent
   events) or polling `GET /jobs/{id}` gives progress.
4. `<video src="http://PC:8765/jobs/{id}/video?token=...">` plays the file. The token goes in the
   URL because a `<video>` element cannot send an `Authorization` header.
5. `GET /jobs/{id}/subtitles.vtt` gives the best subtitle available right now. The
   `X-Subtitle-Language` header says whether it is Hebrew or still English. The app fetches it
   again when a job event reports more translated lines.
6. `POST /jobs/{id}/playhead` every few seconds and after a seek, so the part being watched is
   translated first.

All of these endpoints exist today.

### B. USB drive (metadata-only mode)

What a non-rooted app can do with a USB drive:

| Step | Result | Source |
|---|---|---|
| Detect that a drive is plugged in | Worked on webOS 25, through a service that is not in LG's public API list. Returned the mount path `/tmp/usb/sda/sda1`. | Community |
| List the files on the drive | **Denied**, both from the app and from its JS service. | Community, and consistent with LG's policy |
| Play a file with `<video src="file:///tmp/usb/...">` | Worked on webOS 25. | Community |
| Read bytes from a file (`fetch`, XHR) | **Failed.** | Community |

LG's own position, repeated in 2023, 2025 and on 2026-12-01: "For security reasons, apps cannot
access USB", with no plans to change it.

- <https://forum.webostv.developer.lge.com/t/service-to-see-usb-storage/2820>
- <https://forum.webostv.developer.lge.com/t/webos-internal-storage-and-usb/27902>
- Community test on webOS 25:
  <https://forum.webostv.developer.lge.com/t/read-write-access-to-usb-storage-from-a-third-party-app-on-webos-tv-25/28607>
- LG's public service list: <https://webostv.developer.lge.com/develop/references/luna-service-introduction>
- JS services (LG promises "file system access" but gives no paths or limits):
  <https://webostv.developer.lge.com/develop/guides/js-service-basics>
- Mount paths (`/tmp/usb/sdX/sdXN`, do not hard-code): <https://webosbrew.org/develop/guides/filesystem/>

Consequences:

- **The moviehash cannot be computed on the TV.** It needs the first and last 64 KB of the file,
  and byte reads fail. This is one report on webOS 25 plus LG's policy; webOS 6 to 24 are not
  verified.
- **The name-and-size fallback does not work on the TV either**, because the app cannot list the
  drive to learn names and sizes. `com.webos.mediadb` is an app-owned data store, not an index
  of USB media (<https://webostv.developer.lge.com/develop/references/media-database>).
- So the file's identity has to come from somewhere other than the TV.

#### Proposed design: prepare the drive on the PC

1. The user plugs the drive into the PC and picks "Prepare a drive for the TV" in the Windows
   player.
2. The service scans the drive. For each video it records the path relative to the drive root,
   the name, size, duration and moviehash, and runs the subtitle pipeline. Because the PC can
   read the file at this point, this can be **full mode**, with audio sync. The results go in
   the normal cache, keyed by the hash.
3. The drive goes to the TV. The TV app asks the PC for the list of prepared drives and their
   files, and asks the TV which drives are attached.
4. The user picks a file. The app plays `file:///<mount path>/<relative path>` and fetches the
   WebVTT subtitle from the PC by hash.

The PC must be on while watching, but only for small text requests; the video is read from the
drive. The service would need three small additions: a "prepare drive" scan, an endpoint that
lists prepared drives, and a way to fetch a cached subtitle by hash (a metadata-only job already
does this; a result produced in full mode is reused by a later metadata-only request with the
same hash).

Open risks, all of which need the TV tests below:

- Playing a `file://` path is a single community report on one webOS version.
- Matching a prepared drive to an attached drive needs something both sides can see (volume
  label or serial). Whether the TV reports either is not verified. With one drive attached, the
  app can simply try the path.
- On webOS 4.4 a drive was visible only if it was plugged in before the app started
  (<https://github.com/stremio-origin/webos/issues/99>).

#### Two simpler alternatives

- **Write the subtitle onto the drive.** While preparing, the PC saves `Movie.he.srt` next to
  `Movie.mkv`. The TV's built-in player then shows it with no app at all. This is the most
  robust option. Its costs: the built-in player's Hebrew rendering is not under our control, and
  there is no progressive translation, so the whole file must be translated first. The Windows
  player's "Export Hebrew subtitle" already does this for one file by hand.
- **Type the name.** The user types or picks a title on the TV, and the service matches by name
  only. This is true metadata-only mode, with `match_type: "name"` and `timing_may_be_off: true`.
  It still needs a known path to play the file, so it does not remove the main risk.

The app can also start the TV's own player on a known path (`com.webos.app.mediadiscovery` on
webOS 6 and later; community:
<https://gist.github.com/aabytt/bddbb1bcf031a050d89a89aeee3a6737>), but then it has no control
over subtitles.

## Formats: what the TV plays and what the service must convert

LG's tables per webOS version:
<https://webostv.developer.lge.com/develop/specifications/video-audio-250> (also `-240`, `-230`,
`-220`, `-60`). The pages do not say explicitly that they apply to the HTML5 `<video>` element.
The Jellyfin webOS client plays MKV, HEVC, AC3 and E-AC3 directly, which supports that they do.

| | Supported on webOS 6 to 25 | Notes |
|---|---|---|
| MKV video | H.264, HEVC, VP9, AV1 | |
| MP4 video | H.264, HEVC, AV1 | VP9 is not listed for MP4 |
| HEVC | Main and Main10, up to 4K at 60 fps | |
| H.264 | 4K at 30 fps | 60 fps on "some models" |
| Audio | AC3, E-AC3, AAC | Opus in MKV on webOS 24 and 25 only |
| Audio, never listed | TrueHD | |
| 4K files | Only H.264 or HEVC with AC3, E-AC3 or AAC | From the webOS 25 page |

**DTS is the problem case, and the sources disagree.**

- LG's pages list DTS in MKV on webOS 6 and 22, and DTS and DTS-HD on 23 to 25 "in specific
  models only".
- Jellyfin's code says DTS is not supported on 2020 to 2022 TVs
  (<https://github.com/jellyfin/jellyfin-web/blob/master/src/scripts/browserDeviceProfile.js>).
- Press reports say LG dropped DTS again on 2025 models
  (<https://www.ecoustics.com/news/lg-drops-dts-2025-tvs/>).

What this means for the service:

- **No remuxing of the container is needed** for typical files. MKV plays as is.
- **Audio must be converted when it is DTS or TrueHD.** The service should copy the video stream
  and convert only the audio to E-AC3 or AAC, which is cheap. This endpoint does not exist yet.
  It makes seeking harder, because a converted stream has no fixed byte positions; the usual
  answers are to restart the conversion at the seek time, or to serve HLS segments.
- The app should ask the TV with `canPlayType` whether it plays DTS, and tell the service, so
  conversion happens only when needed.
- **Full video transcoding** would be needed only for rare formats (for example old MPEG-4 ASP
  or 10-bit H.264). Leave it out of the first version and show a clear message instead.
- For source B (USB) the service cannot convert anything, since the TV plays the file directly.
  The prepare step on the PC can warn about files the TV will not play.

## Subtitles on the TV

- LG staff: "only an external subtitle in the form of .vtt (WebVTT) is officially supported",
  through a `<track>` element
  (<https://forum.webostv.developer.lge.com/t/how-to-add-subtitle-in-webos-tv/2552>). The service
  already produces WebVTT with right-to-left handling.
- **Recommendation: do not use `<track>`. Fetch the WebVTT and draw the lines in the app's own
  `<div dir="rtl">` over the video.** Reasons:
  - Jellyfin turns native tracks off on webOS and uses its own renderer
    (<https://github.com/jellyfin/jellyfin-web/blob/master/src/plugins/htmlVideoPlayer/plugin.js>).
  - It gives full control over font, size, position and punctuation in mixed Hebrew and English
    lines, none of which is verified for native tracks on webOS.
  - Swapping English for Hebrew during playback and applying a delay are simple: replace the cue
    list, or add an offset when looking up the current cue.
- One user reports Hebrew is shaped and ordered correctly in a webOS web app
  (<https://github.com/stremio-origin/webos/issues/127>). Community, one report.

### Manual subtitle delay

Needed whenever a job reports `timing_may_be_off: true`, and useful always.

- Left and right arrow keys while a "Subtitle timing" panel is open: 0.1 s per press, 0.5 s when
  held. Show the current value on screen.
- Apply the offset in the app's own renderer; nothing is sent to the service.
- Remember the offset per file (by hash) in the app's local storage.
- When `timing_may_be_off` is true, show a one-line hint when playback starts that says timing
  may be off and which key opens the panel.

## Networking

- **Origin and CORS.** A packaged app runs from `file://`. LG staff say such apps have no CORS
  origin and suggest a hosted web app
  (<https://forum.webostv.developer.lge.com/t/how-are-we-supposted-to-handle-cors-with-a-non-hosted-app/28241>).
  Community apps do call home-network HTTP servers from packaged apps, with `Origin: null`
  (<https://github.com/timothydodd/couchside/pull/77>). The service already answers every
  origin with `Access-Control-Allow-Origin: *` and uses tokens, not cookies, so both cases
  should work. Not verified on a TV.
- **Plain HTTP.** The service speaks HTTP, not HTTPS. Whether a packaged app may load plain HTTP
  video and data is not verified. If it is blocked, the fallback is to do all requests from the
  app's JS service (Node.js), which has no browser restrictions, except for the video itself.
- **Finding the PC.** There is no public discovery API. The Jellyfin app in LG's store uses a JS
  service that sends a UDP broadcast
  (<https://github.com/jellyfin/jellyfin-webos/blob/master/services/service.js>). First version:
  the user types the address shown in Settings on the PC. Later: the service answers a UDP
  broadcast, only while network access is on.
- **Progress events.** Server-sent events and WebSocket are not verified on webOS. Polling
  `GET /jobs/{id}` every second is a safe fallback and is already supported.
- A JS service exits after 5 seconds without activity unless it holds a subscription
  (<https://webostv.developer.lge.com/develop/guides/js-service-faq>).

## The app itself

- A plain web app (HTML, CSS, JavaScript) packaged as an IPK with LG's command-line tools:
  `ares-package`, `ares-install`, `ares-launch`, `ares-inspect`
  (<https://webostv.developer.lge.com/develop/tools/cli-dev-guide>).
- **Browser engine by version:** webOS 6 = Chromium 79, 22 = 87, 23 = 94, 24 = 108, 25 = 120,
  26 = 132
  (<https://webostv.developer.lge.com/develop/specifications/web-api-and-web-engine>). Write for
  Chromium 79 and avoid a build step if possible.
- **Remote keys:** arrows 37 to 40, OK 13, Back 461, Play 415, Pause 19, Stop 413, Rewind 412,
  Fast-forward 417. The Magic Remote has no media keys, so every control must also be reachable
  with arrows, OK and the pointer
  (<https://webostv.developer.lge.com/develop/guides/magic-remote>,
  <https://webostv.developer.lge.com/develop/guides/back-button>).
- **Installing on your own TV:** Developer Mode app. LG's page gives no time limit but says apps
  are removed when the session expires
  (<https://webostv.developer.lge.com/develop/getting-started/developer-mode-app>); the
  community says 1000 hours, which can be reset (<https://www.webosbrew.org/devmode/>).
- **LG's store:** requires a self-checklist, including full control by arrow keys, a visible
  focus on every object and a 1920x1080 layout
  (<https://webostv.developer.lge.com/distribute/app-self-checklist>). Whether USB behaviour
  differs between a store app and a Developer Mode app is not verified.

## Could the core run in the cloud?

Partly.

- **Full mode cannot.** It needs the video file for audio sync, speech recognition and
  audio-aware translation. Uploading whole films is not practical.
- **Metadata-only mode can.** It needs only the name, size, duration and hash, and the code
  already keeps the two modes apart. The same service would run on a small server.

What a cloud service would need that the home service does not:

- HTTPS and real accounts. A six-digit pairing code is not enough on the open internet.
- The API keys would be the operator's, not each user's. That means paying for Gemini, and
  checking the OpenSubtitles and TMDB terms for a shared service: their free keys are for
  personal use, and OpenSubtitles limits downloads per user.
- Limits per user, since every request costs money.
- A decision about storing subtitle text that came from OpenSubtitles on a public server.

It also would not solve the USB problem: the TV still cannot compute the hash, so a cloud
service would match by typed name only, with timing that may be off.

Recommendation: keep the core on the PC. Consider a cloud service only if the client is ever
offered to people who do not run the Windows player.

## Changes the service needs for the TV client

| Change | Needed for | Size |
|---|---|---|
| Convert DTS and TrueHD audio while streaming | Source A, files with that audio | Medium |
| "Prepare a drive" scan, list of prepared drives, subtitle by hash | Source B | Medium |
| Answer a UDP broadcast so the TV finds the PC | Convenience | Small |
| Show the pairing code outside the Settings dialog | Convenience | Small |

Already in place: pairing and per-device tokens, the token in the URL for `<video>`, CORS,
range requests, WebVTT with right-to-left handling, both job modes, `match_type` and
`timing_may_be_off`, the playhead endpoint for progressive translation.

## Test on a real TV before building anything

In this order. The first two decide whether the plan stands.

1. **Network playback:** a packaged test app plays `http://PC:8765/jobs/{id}/video?token=...`
   in `<video>`, with seeking, for an MKV with HEVC and E-AC3.
2. **Data requests:** `fetch` from the packaged app to the service: does it work over plain
   HTTP, and what `Origin` header arrives?
3. **Hebrew rendering:** a `dir="rtl"` div with mixed Hebrew, English, numbers and punctuation.
4. **Server-sent events** from the service.
5. **USB playback:** `<video src="file:///tmp/usb/sda/sda1/<file>">`, with the drive plugged in
   before the TV starts and after the app starts.
6. **USB detection:** the device-list call from the app; does it report a label or serial?
7. **USB reading**, to confirm it fails as reported: `fs.readdir` and `fs.read` from the JS
   service, and XHR with a `Range` header on a `file://` path.
8. **DTS:** `canPlayType` and real playback of an MKV with DTS audio.

Record the TV model, webOS version and firmware with every result.
