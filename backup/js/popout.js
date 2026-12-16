'use strict';
var d = document, cv = d.getElementById('cv'), cx = cv.getContext('2d');
var accent = '#0000ee', levels = new Array(48).fill(0), gotState = false, lastTitle = '', artDisc = '';
function size() { var r = window.devicePixelRatio || 1; cv.width = innerWidth * r; cv.height = 70 * r; cx.setTransform(r, 0, 0, r, 0, 0); }
size(); addEventListener('resize', size);
function draw() {
  cx.clearRect(0, 0, innerWidth, 70);
  var bw = innerWidth / 48, g = cx.createLinearGradient(0, 70, 0, 0);
  g.addColorStop(0, accent); g.addColorStop(1, accent + '00'); cx.fillStyle = g;
  for (var i = 0; i < 48; i++) {
    var h = Math.max(2, (levels[i] || 0) * 62);
    cx.beginPath(); cx.roundRect(i * bw + bw * .22, 70 - h, bw * .56, h, 3); cx.fill();
  }
}
function send(action, value) {
  try { if (window.opener && !window.opener.closed) window.opener.postMessage({ __m: 'cmd', action: action, value: value }, '*'); } catch (e) {}
}
function ask() { send('need'); }
d.getElementById('prev').onclick = function () { send('prev'); };
d.getElementById('next').onclick = function () { send('next'); };
d.getElementById('play').onclick = function () { send('toggle'); };
d.getElementById('bar').onclick = function (e) { var r = this.getBoundingClientRect(); send('seek', Math.min(1, Math.max(0, (e.clientX - r.left) / r.width))); };
addEventListener('message', function (e) {
  var m = e.data; if (!m || m.__m !== 'state') return;
  gotState = true;
  d.getElementById('t').textContent = m.title || 'Nothing playing';
  d.getElementById('a').textContent = m.artist || 'Musify';
  d.getElementById('tm').textContent = m.time || '0:00 / 0:00';
  d.getElementById('f').style.width = ((m.progress || 0) * 100) + '%';
  d.getElementById('pi').textContent = m.playing ? 'pause' : 'play_arrow';
  var art = d.getElementById('art');
  if (m.cover) { art.innerHTML = '<img src="' + m.cover + '" alt="">'; artDisc = ''; }
  else if (m.disc && m.disc !== artDisc) { art.innerHTML = m.disc; artDisc = m.disc; }
  art.classList.toggle('spin', !!m.playing);
  if (m.accent) { accent = m.accent; document.documentElement.style.setProperty('--accent', accent); }
  if (m.freq && m.freq.length) { levels = m.freq; draw(); }
  else if (!m.playing) { levels = levels.map(function () { return 0; }); draw(); }
  document.title = (m.title || 'Musify') + ' · Musify';
});
addEventListener('beforeunload', function () { send('closed'); });
setInterval(ask, 800);
ask();
setTimeout(function () {
  if (!gotState) {
    d.getElementById('t').textContent = window.opener ? 'Waiting for playback…' : 'Open this from Musify';
    d.getElementById('a').textContent = window.opener ? 'Start a song in the main window' : 'Use the pop-out button in the player';
  }
}, 2500);
draw();
