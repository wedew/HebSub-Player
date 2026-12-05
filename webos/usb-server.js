/* HebSub Player: file server for USB drives attached to the TV.
 *
 * Started as root by the TV app through the Homebrew Channel. It lets the app list the
 * videos on the drives and play them, and lets HebSub Player on the PC read them over the
 * home network to make synced subtitles.
 *
 * Usage: node usb-server.js <port> <key>
 * Every request must carry ?k=<key>. Only videos and .srt files on USB drives are served.
 * The one thing that can be written is a new .srt file next to a video (PUT /subtitle);
 * an existing file is never replaced. Plain ES5: the Node.js on old webOS versions is old.
 */
'use strict';

var fs = require('fs');
var http = require('http');
var path = require('path');
var url = require('url');

var VERSION = 3;
var PORT = parseInt(process.argv[2], 10) || 8766;
var KEY = process.argv[3] || '';
var PID_FILE = '/tmp/hebsub-usb.pid';
var MAX_DEPTH = 6;
var MAX_FILES = 3000;
var MAX_FOLDERS = 20000;
var MAX_SCAN_MS = 25000;
var MAX_SUBTITLE_BYTES = 5 * 1024 * 1024;

var VIDEO_TYPES = {
  '.mkv': 'video/x-matroska', '.mp4': 'video/mp4', '.m4v': 'video/mp4', '.avi': 'video/x-msvideo',
  '.mov': 'video/quicktime', '.wmv': 'video/x-ms-wmv', '.ts': 'video/mp2t', '.m2ts': 'video/mp2t',
  '.webm': 'video/webm', '.mpg': 'video/mpeg', '.mpeg': 'video/mpeg', '.flv': 'video/x-flv'
};

function extension(name) { return path.extname(name).toLowerCase(); }

// Where USB drives are mounted: /tmp/usb/sda/sda1 and the like. webOS mounts the same drive
// again inside each app's jail; those copies are skipped.
function driveRoots() {
  var roots = [];
  try {
    fs.readFileSync('/proc/mounts', 'utf8').split('\n').forEach(function (line) {
      var parts = line.split(' ');
      var dir = (parts[1] || '').replace(/\040/g, ' ');
      if (/^\/dev\/sd[a-z]/.test(parts[0]) && dir.indexOf('/tmp/usb/') === 0 && roots.indexOf(dir) < 0) roots.push(dir);
    });
  } catch (e) { /* no mount table */ }
  return roots;
}

function skipped(name) {
  return name.charAt(0) === '.' || name.charAt(0) === '$' || name === 'System Volume Information' ||
         name === 'node_modules';
}

// Walks the drives without blocking the server, one folder at a time. A drive that also holds
// backups can have a huge number of folders, so the walk has limits; `partial` reports a cut.
function scan(callback) {
  var roots = driveRoots();
  var queue = roots.map(function (root) { return { root: root, dir: root, depth: 0 }; });
  var found = [], folders = 0, started = Date.now(), partial = false;

  function finish() {
    found.sort(function (a, b) { return a.path.toLowerCase() < b.path.toLowerCase() ? -1 : 1; });
    callback({ drives: roots, files: found, partial: partial });
  }

  function next() {
    var item = queue.shift();
    if (!item) return finish();
    if (found.length >= MAX_FILES || ++folders > MAX_FOLDERS || Date.now() - started > MAX_SCAN_MS) {
      partial = true;
      return finish();
    }
    fs.readdir(item.dir, { withFileTypes: true }, function (error, entries) {
      if (error || !entries) return next();
      var names = [], isDir = {};
      entries.forEach(function (entry) {
        var name = typeof entry === 'string' ? entry : entry.name;
        names.push(name);
        if (typeof entry !== 'string' && entry.isDirectory()) isDir[name] = true;
      });
      var typed = entries.length && typeof entries[0] !== 'string';
      var subtitles = names.filter(function (n) { return extension(n) === '.srt'; });
      var videos = [];
      names.forEach(function (name) {
        if (skipped(name)) return;
        if (VIDEO_TYPES[extension(name)]) videos.push(name);
        else if (item.depth < MAX_DEPTH && (isDir[name] || (!typed && !path.extname(name)))) {
          queue.push({ root: item.root, dir: item.dir + '/' + name, depth: item.depth + 1 });
        }
      });
      (function stat() {
        var name = videos.shift();
        if (!name) return next();
        fs.stat(item.dir + '/' + name, function (failed, info) {
          if (!failed && info.isFile()) {
            var stem = name.slice(0, name.length - extension(name).length).toLowerCase();
            found.push({
              path: item.dir + '/' + name, name: name, folder: item.root, size: info.size,
              subs: subtitles.filter(function (sub) { return sub.toLowerCase().indexOf(stem) === 0; })
            });
          }
          stat();
        });
      })();
    });
  }
  next();
}

// One walk at a time; requests that arrive meanwhile share its result.
var waiting = null;
function listVideos(callback) {
  if (waiting) { waiting.push(callback); return; }
  waiting = [callback];
  scan(function (result) {
    var callbacks = waiting;
    waiting = null;
    callbacks.forEach(function (each) { each(result); });
  });
}

// The real path of a requested file, or null when it is not a video or subtitle on a USB drive.
function allowed(requested) {
  var real;
  try { real = fs.realpathSync(String(requested || '')); } catch (e) { return null; }
  var ext = extension(real);
  if (!VIDEO_TYPES[ext] && ext !== '.srt') return null;
  var inside = driveRoots().some(function (root) { return real.indexOf(root + '/') === 0; });
  return inside ? real : null;
}

function send(res, status, body, headers) {
  headers = headers || {};
  headers['Access-Control-Allow-Origin'] = '*';
  headers['Cache-Control'] = 'no-store';
  if (typeof body !== 'string') { body = JSON.stringify(body); headers['Content-Type'] = 'application/json; charset=utf-8'; }
  headers['Content-Length'] = Buffer.byteLength(body);
  res.writeHead(status, headers);
  res.end(body);
}

function sendFile(req, res, file) {
  var stat;
  try { stat = fs.statSync(file); } catch (e) { return send(res, 404, { error: 'File not found' }); }
  var size = stat.size, start = 0, end = size - 1, status = 200;
  var range = /^bytes=(\d*)-(\d*)$/.exec(req.headers.range || '');
  if (range && (range[1] || range[2])) {
    if (range[1]) {
      start = parseInt(range[1], 10);
      if (range[2]) end = Math.min(parseInt(range[2], 10), size - 1);
    } else {
      start = Math.max(0, size - parseInt(range[2], 10));
    }
    if (start > end || start >= size) {
      res.writeHead(416, { 'Content-Range': 'bytes */' + size, 'Access-Control-Allow-Origin': '*' });
      return res.end();
    }
    status = 206;
  }
  var headers = {
    'Content-Type': VIDEO_TYPES[extension(file)] || 'application/x-subrip',
    'Content-Length': end - start + 1,
    'Accept-Ranges': 'bytes',
    'Access-Control-Allow-Origin': '*'
  };
  if (status === 206) headers['Content-Range'] = 'bytes ' + start + '-' + end + '/' + size;
  res.writeHead(status, headers);
  if (req.method === 'HEAD' || size === 0) return res.end();
  var stream = fs.createReadStream(file, { start: start, end: end });
  stream.on('error', function () { res.destroy(); });
  res.on('close', function () { stream.destroy(); });
  stream.pipe(res);
}

// Saves the request body as a subtitle next to a video: "Movie.srt", the name every player
// picks up by itself, or "Movie.he.srt" when that name is taken. Never replaces a file.
function saveSubtitle(req, res, video) {
  if (!video || !VIDEO_TYPES[extension(video)]) return send(res, 403, { error: 'Not a video on a USB drive' });
  var stem = video.slice(0, video.length - extension(video).length);
  var target = [stem + '.srt', stem + '.he.srt'].filter(function (name) { return !fs.existsSync(name); })[0];
  if (!target) return send(res, 409, { error: 'A subtitle file is already there' });
  var chunks = [], size = 0, refused = false;
  req.on('data', function (chunk) {
    size += chunk.length;
    if (size > MAX_SUBTITLE_BYTES) refused = true; else chunks.push(chunk);
  });
  req.on('end', function () {
    if (refused || !size) return send(res, 413, { error: 'The subtitle is empty or too large' });
    var temporary = target + '.tmp';
    try {
      fs.writeFileSync(temporary, Buffer.concat(chunks));
      fs.renameSync(temporary, target);
    } catch (error) {
      try { fs.unlinkSync(temporary); } catch (e) { /* was not created */ }
      return send(res, 500, { error: 'Could not write to the drive: ' + error.message });
    }
    send(res, 201, { saved: target });
  });
}

var server = http.createServer(function (req, res) {
  var parsed = url.parse(req.url, true);
  if (!KEY || parsed.query.k !== KEY) return send(res, 401, { error: 'Wrong key' });
  if (req.method === 'PUT' && parsed.pathname === '/subtitle') return saveSubtitle(req, res, allowed(parsed.query.path));
  if (req.method !== 'GET' && req.method !== 'HEAD') return send(res, 405, { error: 'Method not allowed' });
  if (parsed.pathname === '/ping') return send(res, 200, { service: 'hebsub-usb', version: VERSION });
  if (parsed.pathname === '/list') return listVideos(function (result) { send(res, 200, result); });
  if (parsed.pathname === '/file') {
    var file = allowed(parsed.query.path);
    if (!file) return send(res, 403, { error: 'Not a video or subtitle on a USB drive' });
    return sendFile(req, res, file);
  }
  send(res, 404, { error: 'Not found' });
});

// The copy this one replaces may still be closing, so a busy port is tried again for a while.
var attempts = 0;
function listen() { server.listen(PORT, '0.0.0.0'); }
server.on('error', function (error) {
  if (error.code === 'EADDRINUSE' && ++attempts < 6) { setTimeout(listen, 1000); return; }
  console.error('hebsub-usb: ' + error.message);
  process.exit(1);
});
server.on('listening', function () {
  try { fs.writeFileSync(PID_FILE, String(process.pid)); } catch (e) { /* not fatal */ }
  console.log('hebsub-usb: serving USB drives on port ' + PORT);
});
listen();
