/* HebSub Player for LG webOS.
 *
 * Plays videos from the PC's library over the home network and shows the Hebrew
 * subtitles the PC produces. All the work happens in the HebSub Player service on the
 * PC; this app only talks to its HTTP API.
 *
 * Videos on a USB drive attached to the TV are played from the drive. For those the app
 * starts a small file server on the TV (usb-server.js, as root through the Homebrew
 * Channel), and the PC reads the video from it to make the subtitles.
 *
 * Written in plain ES5 with XMLHttpRequest and no build step, so it also runs on the
 * old browser engines of early webOS versions.
 */
(function () {
  'use strict';

  var DEFAULT_PORT = 8765;
  var KEY = { LEFT: 37, UP: 38, RIGHT: 39, DOWN: 40, OK: 13, BACK: 461, ESC: 27,
              PLAY: 415, PAUSE: 19, STOP: 413, REWIND: 412, FORWARD: 417 };

  function $(id) { return document.getElementById(id); }

  // ---- storage ---------------------------------------------------------------
  function load(key, fallback) {
    try {
      var raw = localStorage.getItem('hebsub.' + key);
      return raw === null ? fallback : JSON.parse(raw);
    } catch (e) { return fallback; }
  }
  function save(key, value) {
    try { localStorage.setItem('hebsub.' + key, JSON.stringify(value)); } catch (e) { /* storage full */ }
  }

  var base = load('base', '');    // "http://192.168.1.20:8765"
  var token = load('token', '');
  var files = load('files', {});  // per video path: {t: resume position, d: subtitle delay}

  // ---- HTTP ------------------------------------------------------------------
  // callback(error message or null, parsed body, HTTP status)
  function api(method, path, body, callback, asText) {
    var xhr = new XMLHttpRequest();
    var url = base + path;
    if (token) url += (path.indexOf('?') < 0 ? '?' : '&') + 'token=' + encodeURIComponent(token);
    xhr.open(method, url, true);
    xhr.timeout = 15000;
    if (body !== null && body !== undefined) xhr.setRequestHeader('Content-Type', 'application/json');
    xhr.onload = function () {
      if (xhr.status >= 200 && xhr.status < 300) {
        var data = xhr.responseText;
        if (!asText) { try { data = data ? JSON.parse(data) : null; } catch (e) { data = null; } }
        callback(null, data, xhr.status);
        return;
      }
      var message = 'The PC answered with error ' + xhr.status;
      try {
        var detail = JSON.parse(xhr.responseText).detail;
        if (typeof detail === 'string') message = detail;
      } catch (e) { /* not JSON */ }
      callback(message, null, xhr.status);
    };
    xhr.onerror = xhr.ontimeout = function () {
      callback('Cannot reach the PC. Check that HebSub Player is running there and network access is on.', null, 0);
    };
    xhr.send(body !== null && body !== undefined ? JSON.stringify(body) : null);
  }

  // ---- USB drives on this TV ----------------------------------------------------
  var USB_PORT = 8766, USB_VERSION = 3;
  var usbBase = 'http://127.0.0.1:' + USB_PORT;
  var usbKey = load('usbKey', '');
  if (!usbKey) {
    for (var n = 0; n < 4; n++) usbKey += Math.random().toString(36).slice(2, 10);
    save('usbKey', usbKey);
  }

  // The PC reads the same address; it replaces 127.0.0.1 with this TV's address.
  function usbFileUrl(path, action) {
    return usbBase + '/' + (action || 'file') + '?k=' + usbKey + '&path=' + encodeURIComponent(path);
  }

  function usbGet(path, timeout, callback) {
    var xhr = new XMLHttpRequest();
    xhr.open('GET', usbBase + path + '?k=' + usbKey, true);
    xhr.timeout = timeout;
    xhr.onload = function () {
      var data = null;
      try { data = JSON.parse(xhr.responseText); } catch (e) { /* not JSON */ }
      if (xhr.status === 200 && data) callback(null, data);
      else callback((data && data.error) || 'error ' + xhr.status);
    };
    xhr.onerror = xhr.ontimeout = function () { callback('no answer'); };
    xhr.send();
  }

  function luna(uri, params, callback) {
    var Bridge = window.WebOSServiceBridge || window.PalmServiceBridge;
    if (!Bridge) { callback('this is not a webOS TV'); return; }
    var bridge = new Bridge();
    bridge.onservicecallback = function (raw) {
      var answer = {};
      try { answer = JSON.parse(raw); } catch (e) { /* keep empty */ }
      if (answer.returnValue === false) callback(answer.errorText || answer.stderrString || 'the call failed');
      else callback(null, answer);
    };
    bridge.call(uri, JSON.stringify(params));
  }

  function startUsbServer(callback) {
    var folder = decodeURIComponent(location.pathname).replace(/\/[^\/]*$/, '');
    // Stops whichever copy is running (an older version, or one started with another key).
    // It is found by its command line; a file holding its process id could be out of date.
    var command = 'for f in /proc/[0-9]*/cmdline; do ' +
      "if tr '\\0' ' ' < $f 2>/dev/null | grep -q '^node .*usb-server.js " + USB_PORT + " '; " +
      'then p=${f#/proc/}; kill ${p%/cmdline}; fi; done; sleep 1; ' +
      "nohup node '" + folder + "/usb-server.js' " + USB_PORT + ' ' + usbKey + ' > /tmp/hebsub-usb.log 2>&1 &';
    luna('luna://org.webosbrew.hbchannel.service/exec', { command: command }, function (error) {
      if (error) { callback('could not start the file server through the Homebrew Channel (' + error + ')'); return; }
      var tries = 0;
      (function wait() {
        usbGet('/ping', 2000, function (failed) {
          if (!failed) callback(null);
          else if (++tries >= 8) callback('the file server did not start');
          else setTimeout(wait, 700);
        });
      })();
    });
  }

  function ensureUsbServer(callback) {
    usbGet('/ping', 3000, function (error, info) {
      if (!error && info.version === USB_VERSION) callback(null);
      else startUsbServer(callback);
    });
  }

  // ---- screens and focus -----------------------------------------------------
  var current = '';

  function show(name) {
    var screens = document.querySelectorAll('.screen');
    for (var i = 0; i < screens.length; i++) {
      screens[i].className = 'screen' + (screens[i].id === name ? ' on' : '');
    }
    current = name;
  }

  function focusables() {
    return Array.prototype.slice.call($(current).querySelectorAll('.f'));
  }

  function focusOn(element) {
    if (!element) return;
    element.focus();
    var list = $('list');
    if (element.parentNode === list) {  // keep the focused row inside the visible part of the list
      var top = element.offsetTop, bottom = top + element.offsetHeight;
      if (top < list.scrollTop) list.scrollTop = top;
      else if (bottom > list.scrollTop + list.clientHeight) list.scrollTop = bottom - list.clientHeight;
    }
  }

  function moveFocus(step) {
    var all = focusables();
    if (!all.length) return;
    var index = all.indexOf(document.activeElement);
    var next = index < 0 ? 0 : Math.max(0, Math.min(all.length - 1, index + step));
    focusOn(all[next]);
  }

  // ---- connect ---------------------------------------------------------------
  function normalizeHost(text) {
    var host = text.replace(/\s+/g, '').replace(/^https?:\/\//i, '').replace(/\/.*$/, '');
    if (!host) return '';
    if (!/:\d+$/.test(host)) host += ':' + DEFAULT_PORT;
    return 'http://' + host;
  }

  function showConnect(message) {
    show('connect');
    $('connectMsg').textContent = message || '';
    $('host').value = base.replace(/^http:\/\//, '');
    $('code').value = '';
    focusOn(base ? $('code') : $('host'));
  }

  function connect() {
    var address = normalizeHost($('host').value);
    var code = $('code').value.replace(/\D/g, '');
    if (!address) { $('connectMsg').textContent = 'Enter the PC address.'; focusOn($('host')); return; }
    if (code.length !== 6) { $('connectMsg').textContent = 'Enter the 6-digit pairing code.'; focusOn($('code')); return; }
    $('connectMsg').textContent = 'Connecting...';
    base = address;
    token = '';
    api('POST', '/pair', { code: code, device_name: 'LG TV' }, function (error, data) {
      if (error || !data || !data.token) { $('connectMsg').textContent = error || 'Pairing failed.'; return; }
      token = data.token;
      save('base', base);
      save('token', token);
      showLibrary(true);
    });
  }

  function forget() {
    token = '';
    save('token', '');
    showConnect('');
  }

  // ---- library ---------------------------------------------------------------
  var lastPath = '';

  var libraryLoad = 0;
  var here = null;        // the folder on screen: {name, parent, folders: {}, files: [], count}
  var libraryNotes = [];

  function folderNode(name, parent) {
    return { name: name, parent: parent, folders: {}, files: [], count: 0 };
  }

  // One tree for everything: "USB drive" holds the drives attached to this TV, "PC" the PC's library.
  function buildTree(usb, pc) {
    var root = folderNode('', null);
    function add(top, items) {
      var drives = {};
      items.forEach(function (item) { drives[item.folder] = true; });
      var several = Object.keys(drives).length > 1;
      items.forEach(function (item) {
        var inside = item.path.slice(item.folder.length, item.path.length - item.name.length);
        var parts = [top];
        if (several) parts.push(item.folder.replace(/[\\\/]+$/, '').split(/[\\\/]/).pop() || item.folder);
        parts = parts.concat(inside.split(/[\\\/]+/).filter(function (part) { return part; }));
        var node = root;
        parts.forEach(function (part) {
          if (!node.folders[part]) node.folders[part] = folderNode(part, node);
          node = node.folders[part];
          node.count++;
        });
        node.files.push(item);
      });
    }
    add('USB drive', usb);
    add('PC', pc);
    return root;
  }

  function onlyFolder(node) {
    var names = Object.keys(node.folders);
    return !node.files.length && names.length === 1 ? node.folders[names[0]] : null;
  }

  // How many words the PC can still translate today with its Gemini key. The PC writes the
  // sentence. An older HebSub Player on the PC does not know the question: nothing is shown.
  function showUsage() {
    api('GET', '/usage', null, function (error, usage) {
      $('usage').textContent = !error && usage && usage.text ? usage.text : '';
    });
  }

  // Loads the list when asked to (or the first time); otherwise shows what is already loaded.
  function showLibrary(reload) {
    show('library');
    showUsage();
    if (here && reload !== true) { renderFolder(); return; }
    $('list').innerHTML = '';
    $('libraryMsg').textContent = 'Loading... (a large USB drive can take half a minute)';
    focusOn($('refreshBtn'));
    var mine = ++libraryLoad, waiting = 2, usb = [], pc = [], notes = [];
    function done() {
      if (--waiting || mine !== libraryLoad) return;
      libraryNotes = notes;
      here = buildTree(usb, pc);
      // Skip levels that offer no choice, such as "USB drive" when the PC library is empty.
      for (var only = onlyFolder(here); only; only = onlyFolder(here)) { here = only; }
      here.parent = null;
      if (current === 'library') renderFolder();
    }
    ensureUsbServer(function (error) {
      if (error) { notes.push('USB drives cannot be read: ' + error + '.'); done(); return; }
      usbGet('/list', 60000, function (failed, data) {
        if (failed) notes.push('USB drives cannot be read: ' + failed + '.');
        else usb = data.files.map(function (file) { file.usb = true; return file; });
        if (!failed && data.partial) notes.push('The USB drive holds too many folders to scan them all; some videos may be missing.');
        done();
      });
    });
    api('GET', '/library', null, function (error, items, status) {
      if (mine !== libraryLoad) return;
      if (status === 401) { forget(); $('connectMsg').textContent = 'This TV is no longer paired. Enter the pairing code again.'; return; }
      if (error) notes.push(error); else pc = items || [];
      done();
    });
  }

  function sizeText(bytes) {
    return bytes >= 1073741824 ? (bytes / 1073741824).toFixed(1) + ' GB' : Math.max(1, Math.round(bytes / 1048576)) + ' MB';
  }

  function addRow(list, title, detail, isFolder, action) {
    var row = document.createElement('button');
    row.className = 'item f' + (isFolder ? ' folder' : '');
    var name = document.createElement('span');
    name.className = 'name';
    name.textContent = title;
    var where = document.createElement('span');
    where.className = 'where';
    where.textContent = detail;
    row.appendChild(name);
    row.appendChild(where);
    row.onclick = action;
    list.appendChild(row);
    return row;
  }

  // Shows the folder `here`; `cameFrom` is the subfolder just left, which gets the focus.
  function renderFolder(cameFrom) {
    var list = $('list');
    list.innerHTML = '';
    list.scrollTop = 0;
    var trail = [];
    for (var node = here; node && node.name; node = node.parent) trail.unshift(node.name);
    var notes = libraryNotes.slice();
    if (!here.count && !here.files.length && !Object.keys(here.folders).length && !notes.length) {
      notes.push('No videos. Plug a USB drive into the TV, or add library folders on the PC in ' +
                 'HebSub Player > Settings, then press Refresh.');
    }
    $('libraryMsg').textContent = [trail.join('  /  ')].concat(notes).filter(function (t) { return t; }).join('   -   ');
    var toFocus = null;
    Object.keys(here.folders).sort(function (a, b) { return a.toLowerCase() < b.toLowerCase() ? -1 : 1; })
      .forEach(function (name) {
        var folder = here.folders[name];
        var row = addRow(list, name, folder.count + (folder.count === 1 ? ' video' : ' videos'), true, function () {
          here = folder;
          renderFolder();
        });
        if (name === cameFrom) toFocus = row;
      });
    here.files.forEach(function (item) {
      var row = addRow(list, item.name, sizeText(item.size), false, function () { openVideo(item); });
      if (item.path === lastPath) toFocus = row;
    });
    focusOn(toFocus || list.firstChild || $('refreshBtn'));
  }

  function folderUp() {
    var left = here.name;
    here = here.parent;
    renderFolder(left);
  }

  // ---- subtitles -------------------------------------------------------------
  function parseTime(text) {
    var parts = text.split(':');
    var seconds = 0;
    for (var i = 0; i < parts.length; i++) seconds = seconds * 60 + parseFloat(parts[i].replace(',', '.'));
    return seconds;
  }

  function parseVtt(text) {
    var cues = [];
    var blocks = text.replace(/\r/g, '').split(/\n{2,}/);
    for (var i = 0; i < blocks.length; i++) {
      var lines = blocks[i].split('\n');
      for (var j = 0; j < lines.length; j++) {
        var match = /^\s*([\d:.,]+)\s+-->\s+([\d:.,]+)/.exec(lines[j]);
        if (!match) continue;
        var body = lines.slice(j + 1).join('\n')
          .replace(/<[^>]*>/g, '').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&')
          .replace(/\s+$/, '');
        if (body) cues.push({ start: parseTime(match[1]), end: parseTime(match[2]), text: body });
        break;
      }
    }
    return cues;
  }

  // ---- player ----------------------------------------------------------------
  var video = $('video');
  var play = null;  // state of the video being played
  var osdTimer = 0, statusTimer = 0, toastTimer = 0, seekTimer = 0;

  function clock(seconds) {
    if (!isFinite(seconds) || seconds < 0) seconds = 0;
    var s = Math.floor(seconds), h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), r = s % 60;
    return (h ? h + ':' + (m < 10 ? '0' : '') : '') + m + ':' + (r < 10 ? '0' : '') + r;
  }

  function fileState(path) {
    if (!files[path]) files[path] = { t: 0, d: 0 };
    return files[path];
  }

  function banner(id, text, seconds) {
    var box = $(id);
    box.textContent = text;
    box.style.display = text ? 'block' : 'none';
    if (id === 'status') { clearTimeout(statusTimer); if (seconds) statusTimer = setTimeout(function () { banner(id, ''); }, seconds * 1000); }
    else { clearTimeout(toastTimer); if (seconds) toastTimer = setTimeout(function () { banner(id, ''); }, seconds * 1000); }
  }

  function openVideo(item) {
    lastPath = item.path;
    show('player');
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    play = { item: item, job: null, finished: false, cues: [], lang: '', version: -1, loading: false,
             shown: '', seekTo: null, state: fileState(item.path), timers: [],
             // mode: 0 the TV plays the file itself, 1 the PC converts the sound, 2 the picture too.
             // offset: where in the video the converted stream starts. played: how far this
             // stream got. wantStream: a conversion is waiting for the PC to answer about the job.
             mode: 0, offset: 0, played: 0, retries: 0, streamLoad: 0, wantStream: false,
             jobFailed: false, failed: false };
    $('subs').textContent = '';
    $('osdTitle').textContent = item.name;
    banner('toast', '');
    banner('status', 'Opening...');
    var mine = play;
    mine.timers.push(setInterval(poll, 1000));
    mine.timers.push(setInterval(drawSubtitle, 100));
    mine.timers.push(setInterval(heartbeat, 5000));
    var request = { path: item.path };
    if (item.usb) {
      // The TV plays the file from its own drive; the PC reads the same file over the network.
      var folder = item.path.slice(0, item.path.length - item.name.length);
      request = {
        url: usbFileUrl(item.path), filename: item.name,
        save_url: usbFileUrl(item.path, 'subtitle'),  // where the PC sends the finished Hebrew subtitle
        sidecars: (item.subs || []).map(function (name) { return { name: name, url: usbFileUrl(folder + name) }; })
      };
      startVideo(request.url);
      banner('status', 'Asking the PC for subtitles...');
    }
    api('POST', '/jobs', request, function (error, job) {
      if (play !== mine) return;
      if (error || !job) {
        mine.jobFailed = true;
        if (mine.wantStream) giveUp('');
        else banner('status', (item.usb ? 'No subtitles: ' : '') + (error || 'Could not open the video.'), item.usb ? 12 : 0);
        return;
      }
      mine.job = job;
      if (!item.usb) startVideo(base + '/jobs/' + job.id + '/video?token=' + encodeURIComponent(token));
      onJob(job);
      if (mine.wantStream) convertFrom(mine.wantStream.at, mine.wantStream.mode);
    });
  }

  function startVideo(address) {
    video.src = address;
    video.play();
    showOsd();
  }

  // Where the viewer is in the video. A converted stream counts from its own start.
  function position() {
    return play ? play.offset + video.currentTime : 0;
  }

  function totalTime() {
    if (play && play.mode) return (play.job && play.job.media && play.job.media.duration) || 0;
    return video.duration || 0;
  }

  var CODEC_NAMES = { hevc: 'H.265', h264: 'H.264', av1: 'AV1', vp9: 'VP9', mpeg4: 'MPEG-4', mpeg2video: 'MPEG-2',
                      vc1: 'VC-1', eac3: 'E-AC3', ac3: 'AC3', dts: 'DTS', truehd: 'TrueHD', aac: 'AAC',
                      opus: 'Opus', flac: 'FLAC', mp3: 'MP3', vorbis: 'Vorbis' };

  // "H.265 video, DTS audio", from what the PC read in the file; empty when it is not known.
  function formatText() {
    var streams = (play && play.job && play.job.media && play.job.media.streams) || [];
    var parts = [];
    ['video', 'audio'].forEach(function (kind) {
      for (var i = 0; i < streams.length; i++) {
        if (streams[i].type === kind && streams[i].codec) {
          parts.push((CODEC_NAMES[streams[i].codec] || streams[i].codec.toUpperCase()) + ' ' + kind);
          break;
        }
      }
    });
    return parts.join(', ');
  }

  function giveUp(reason) {
    var p = play, format = formatText();
    p.failed = true;
    p.wantStream = false;
    banner('status', 'The TV cannot play this video' + (format ? ' (' + format + ')' : '') +
      (reason ? '. ' + reason : p.mode ? ', also not after the PC converted it.' :
       ', and the PC is not available to convert it.'));
  }

  // Plays the video from `at` seconds as a stream the PC converts for this TV.
  // mode 1: the sound is converted; mode 2: the picture too.
  function convertFrom(at, mode) {
    var p = play;
    if (!p) return;
    if (!p.job) {  // a USB video starts playing before the PC has answered
      if (p.jobFailed) giveUp(''); else p.wantStream = { at: at, mode: mode };
      return;
    }
    p.wantStream = false;
    p.mode = mode;
    p.offset = at;
    p.seekTo = at;  // shown as the position until the new stream plays
    p.played = 0;
    var mine = ++p.streamLoad;
    video.removeAttribute('src');
    video.load();
    var query = '&video=' + (mode === 2 ? 'convert' : 'copy');
    api('GET', '/jobs/' + p.job.id + '/stream/start?at=' + at.toFixed(3) + query, null, function (error, plan) {
      if (play !== p || p.streamLoad !== mine) return;
      if (error || !plan) { giveUp(error || ''); return; }
      if (plan.video === 'convert') p.mode = 2;  // the PC knows this TV will not take the picture as it is
      p.offset = plan.start;
      startVideo(base + '/jobs/' + p.job.id + '/stream?start=' + plan.start + '&video=' + plan.video +
                 '&n=' + mine + '&token=' + encodeURIComponent(token));
    });
  }

  // The TV refused the file or the stream broke. Try the next way to play it.
  function playbackFailed(code) {
    var p = play;
    if (p.failed) return;
    var at = p.seekTo !== null ? p.seekTo : position();
    if (p.mode === 0) {
      if (code !== 3 && code !== 4) {  // not about the format: the drive or the network
        banner('status', 'The video stopped loading (error ' + code + ').');
        return;
      }
      if (at < 1 && p.state.t > 30) at = p.state.t;  // it never started: go to where the viewer left off
      banner('toast', 'The TV cannot play this file as it is. The PC is converting it...', 8);
      convertFrom(at, 1);
    } else if (p.played > 2) {
      // It was playing, so the format is fine and the connection broke: carry on from here.
      if (p.played > 30) p.retries = 0;
      if (++p.retries > 3) giveUp('The connection to the PC keeps breaking.');
      else convertFrom(at, p.mode);
    } else if (p.mode === 1) {
      convertFrom(at, 2);
    } else {
      giveUp('');
    }
  }

  function closeVideo(watchedToTheEnd) {
    if (!play) return;
    var old = play;
    var at = position(), total = totalTime();
    play = null;
    old.timers.forEach(clearInterval);
    clearTimeout(seekTimer);
    if (watchedToTheEnd) {
      old.state.t = 0;
      save('files', files);
    } else if (at > 0 && !old.failed) {
      old.state.t = total && at > total - 120 ? 0 : at;
      save('files', files);
    }
    video.pause();
    video.removeAttribute('src');
    video.load();
    if (old.job && !old.finished) api('POST', '/jobs/' + old.job.id + '/cancel', null, function () {});
    $('player').className = 'screen';
    showLibrary();
  }

  function poll() {
    var mine = play;
    if (!mine || !mine.job || mine.finished) return;
    api('GET', '/jobs/' + mine.job.id, null, function (error, job) {
      if (play !== mine || error || !job) return;
      onJob(job);
    });
  }

  var STAGE_TEXT = { queued: 'Starting', identifying: 'Identifying', searching: 'Searching subtitles',
                     syncing: 'Syncing', translating: 'Translating', saving: 'Saving the subtitle' };

  function onJob(job) {
    var p = play;
    p.job = job;
    if (job.subtitles_ready && !p.loading && (job.subtitle_version !== p.version || job.subtitle_lang !== p.lang)) {
      p.loading = true;
      api('GET', '/jobs/' + job.id + '/subtitles.vtt', null, function (error, text) {
        p.loading = false;
        if (play !== p || error) return;
        p.cues = parseVtt(text || '');
        p.version = job.subtitle_version;
        p.lang = job.subtitle_lang || '';
        $('subs').setAttribute('dir', p.lang === 'he' ? 'rtl' : 'ltr');
      }, true);
    }
    if (p.failed) {  // the message that the video cannot be played stays on screen
      p.finished = job.status === 'error' || job.status === 'cancelled' || job.status === 'done';
      return;
    }
    if (job.status === 'error') {
      p.finished = true;
      banner('status', 'Subtitles failed: ' + (job.error || job.message || 'unknown error'), 12);
    } else if (job.status === 'cancelled') {
      p.finished = true;
      banner('status', '');
    } else if (job.status === 'done') {
      p.finished = true;
      if (job.timing_may_be_off) banner('status', 'Subtitle timing may be off. Use ▲ ▼ to adjust it.', 10);
      else if (job.warning) banner('status', job.warning, 8);
      else if (job.saved_subtitle) banner('status', 'Hebrew subtitles ready, saved next to the video', 6);
      else banner('status', job.subtitle_lang === 'he' ? 'Hebrew subtitles ready' : 'Done', 3);
      if (job.saved_subtitle && p.item.usb) {  // so the next time it is opened the PC is told about the file
        var savedName = job.saved_subtitle.split('/').pop();
        if (!p.item.subs) p.item.subs = [];
        if (p.item.subs.indexOf(savedName) < 0) p.item.subs.push(savedName);
      }
    } else {
      // The same wording as the Windows player: the step, and how far it is when that is known.
      var text = job.message || STAGE_TEXT[job.stage] || job.stage;
      if (typeof job.progress === 'number') text += ' ' + Math.round(job.progress * 100) + '%';
      if (job.title) text = job.title + ':  ' + text;
      if (job.subtitles_ready && job.subtitle_lang === 'en') text += '  (English for now)';
      banner('status', text);
    }
  }

  function drawSubtitle() {
    var p = play;
    if (!p) return;
    if (video.currentTime > p.played) p.played = video.currentTime;
    var now = position() - p.state.d, text = '';
    for (var i = 0; i < p.cues.length; i++) {
      var cue = p.cues[i];
      if (cue.start > now) break;
      if (now < cue.end) text += (text ? '\n' : '') + cue.text;
    }
    if (text !== p.shown) { p.shown = text; $('subs').textContent = text; }
    if ($('player').className.indexOf('osd-on') >= 0) drawOsd();
  }

  // Tells the PC where the viewer is, so that part is translated first; also saves the resume position.
  function heartbeat() {
    var p = play;
    if (!p || video.paused || p.failed) return;
    if (video.currentTime > 0) { p.state.t = position(); save('files', files); }
    if (p.job && !p.finished) api('POST', '/jobs/' + p.job.id + '/playhead', { position: position() }, function () {});
  }

  function drawOsd() {
    var at = play && play.seekTo !== null ? play.seekTo : position();
    var duration = totalTime();
    $('osdFill').style.width = (duration ? Math.min(100, at / duration * 100) : 0) + '%';
    $('osdTime').textContent = clock(at) + ' / ' + clock(duration);
    $('osdState').textContent = (video.paused ? 'Paused' : 'Playing') + (play && play.mode ? '  (converted by the PC)' : '');
  }

  function showOsd() {
    $('player').className = 'screen on osd-on';
    drawOsd();
    clearTimeout(osdTimer);
    osdTimer = setTimeout(function () {
      if (current === 'player' && !video.paused) $('player').className = 'screen on';
    }, 4000);
  }

  function togglePlay(want) {
    if (want === undefined) want = video.paused;
    if (want) video.play(); else video.pause();
    showOsd();
  }

  // Several quick presses add up to one seek.
  function seekBy(seconds) {
    var p = play;
    var total = totalTime();
    if (!p || !total || p.failed) return;
    var from = p.seekTo !== null ? p.seekTo : position();
    var target = p.seekTo = Math.max(0, Math.min(total - 2, from + seconds));
    showOsd();
    clearTimeout(seekTimer);
    seekTimer = setTimeout(function () {
      if (play !== p) return;
      if (p.mode) {
        convertFrom(target, p.mode);  // a converted stream cannot jump; a new one starts there
      } else {
        video.currentTime = target;
        p.seekTo = null;
      }
      if (p.job && !p.finished) api('POST', '/jobs/' + p.job.id + '/playhead', { position: target }, function () {});
    }, 400);
  }

  function nudgeDelay(step) {
    var p = play;
    if (!p) return;
    p.state.d = Math.round((p.state.d + step) * 10) / 10;
    save('files', files);
    banner('toast', 'Subtitle delay: ' + (p.state.d > 0 ? '+' : '') + p.state.d.toFixed(1) + ' s', 3);
  }

  video.addEventListener('loadedmetadata', function () {
    if (!play) return;
    if (play.mode) {  // a converted stream already starts at the right place
      play.seekTo = null;
    } else if (play.state.t > 30 && play.state.t < video.duration - 60) {
      video.currentTime = play.state.t;
      banner('toast', 'Resumed from ' + clock(play.state.t), 4);
    }
  });
  video.addEventListener('ended', function () {
    if (!play) return;
    var total = totalTime();
    if (play.mode && total && position() < total - 30) {  // the stream was cut short
      playbackFailed(2);
      return;
    }
    closeVideo(true);
  });
  video.addEventListener('error', function () {
    if (!play || !video.getAttribute('src')) return;
    playbackFailed(video.error ? video.error.code : 0);
  });
  video.addEventListener('pause', function () { if (play) showOsd(); });
  video.addEventListener('click', function () { if (play) togglePlay(); });

  // ---- remote control --------------------------------------------------------
  function playerKey(code) {
    switch (code) {
      case KEY.OK: togglePlay(); break;
      case KEY.PLAY: togglePlay(true); break;
      case KEY.PAUSE: togglePlay(false); break;
      case KEY.LEFT: seekBy(-10); break;
      case KEY.RIGHT: seekBy(10); break;
      case KEY.REWIND: seekBy(-60); break;
      case KEY.FORWARD: seekBy(60); break;
      case KEY.UP: nudgeDelay(0.1); break;
      case KEY.DOWN: nudgeDelay(-0.1); break;
      case KEY.BACK: case KEY.ESC: case KEY.STOP: closeVideo(false); break;
      default: return false;
    }
    return true;
  }

  function menuKey(code, target) {
    var typing = target && target.tagName === 'INPUT';
    switch (code) {
      case KEY.UP: moveFocus(-1); return true;
      case KEY.DOWN: moveFocus(1); return true;
      case KEY.LEFT: if (typing) return false; moveFocus(-1); return true;
      case KEY.RIGHT: if (typing) return false; moveFocus(1); return true;
      case KEY.OK:
        if (typing) { if (target.id === 'code') connect(); else moveFocus(1); return true; }
        return false;  // a focused button gets its normal click
      case KEY.BACK: case KEY.ESC:
        if (current === 'connect' && token) showLibrary();
        else if (current === 'library' && here && here.parent) folderUp();
        else window.close();
        return true;
      default: return false;
    }
  }

  document.addEventListener('keydown', function (event) {
    var handled = current === 'player' ? playerKey(event.keyCode) : menuKey(event.keyCode, event.target);
    if (handled) event.preventDefault();
  });

  $('connectBtn').onclick = connect;
  $('refreshBtn').onclick = function () { showLibrary(true); };
  $('forgetBtn').onclick = forget;

  if (base && token) showLibrary(true); else showConnect('');
})();
