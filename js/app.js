'use strict';
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = t => { if (!isFinite(t) || t < 0) return '0:00'; t = Math.floor(t); return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`; };
const fmtViews = v => { if (!v) return ''; if (v >= 1e9) return (v / 1e9).toFixed(1) + 'B views'; if (v >= 1e6) return (v / 1e6).toFixed(1) + 'M views'; if (v >= 1e3) return (v / 1e3).toFixed(1) + 'K views'; return v + ' views'; };
const hashStr = s => { let h = 0; for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0; return Math.abs(h); };
const hueFor = s => hashStr(s) % 360;
function discSVG(hue, cls) {
  return `<svg class="${cls || ''}" viewBox="0 0 100 100" aria-hidden="true">
    <circle cx="50" cy="50" r="46" fill="hsl(${hue} 52% 40%)"/>
    <circle cx="50" cy="50" r="39" fill="none" stroke="rgba(255,255,255,.10)" stroke-width="2"/>
    <circle cx="50" cy="50" r="33" fill="none" stroke="rgba(255,255,255,.07)" stroke-width="2"/>
    <circle cx="50" cy="50" r="17" fill="hsl(${hue} 62% 56%)"/>
    <circle cx="50" cy="50" r="4" fill="var(--bg)"/>
  </svg>`;
}

/* ---------- toast: Uiverse.io alert cards ----------
   From Uiverse.io by Cybercom682 - https://uiverse.io/Cybercom682/empty-wolverine-58
   MIT License, Copyright (c) Cybercom682 */
const UV_ICON = '<svg stroke="currentColor" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M13 16h-1v-4h1m0-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"></path></svg>';
function showToast(msg, type = 'ok') {
  const box = $('#toast-container');
  const kind = { error: 'uv-error', warn: 'uv-warning', warning: 'uv-warning', info: 'uv-info', ok: 'uv-success' }[type] || 'uv-success';
  const notices = box.querySelectorAll('.uv-toast:not(.up-toast)');
  if (notices.length >= 3) notices[0].remove();
  const t = document.createElement('div');
  t.className = `uv-alert uv-toast ${kind}`;
  t.setAttribute('role', type === 'error' || type === 'warn' ? 'alert' : 'status');
  if (type !== 'error' && type !== 'warn') t.setAttribute('aria-live', 'polite');
  t.innerHTML = UV_ICON + '<p></p>';
  t.querySelector('p').textContent = msg;
  box.appendChild(t);
  setTimeout(() => { t.classList.add('leaving'); setTimeout(() => t.remove(), 320); }, 3800);
}

/* ---------- storage / theme ---------- */
const store = {
  get(k, d) { try { const v = localStorage.getItem('musify:' + k); return v == null ? d : JSON.parse(v); } catch (_) { return d; } },
  set(k, v) { try { localStorage.setItem('musify:' + k, JSON.stringify(v)); return true; } catch (_) { return false; } }
};
const ACCENTS = ['#0000ee'];
function setTheme(_pref, persist = true) {
  // `persist` is false when we are only applying a stored/server preference: writing it back
  // would pin the default for a first-time visitor and hide a choice made on another device.
  if (persist) store.set('theme', 'dark');
  document.documentElement.dataset.theme = 'midnight';
  $$('.theme-card').forEach(c => c.classList.toggle('on', c.dataset.theme === 'dark'));
}
function setAccent() {
  const hex = '#0000ee';
  store.set('accent', hex);
  const root = document.documentElement.style;
  root.setProperty('--accent', hex);
  root.setProperty('--accent-2', hex);
  root.setProperty('--on-accent', '#FFFFFF');
  $$('.swatch').forEach(s => s.classList.toggle('on', s.dataset.c.toLowerCase() === hex.toLowerCase()));
  vizAccent = hex;
}
function applyBg() {
  const url = store.get('bg', '');
  const layer = $('#bgLayer');
  layer.style.backgroundImage = url ? `url("${url}")` : '';
  layer.style.opacity = url ? '1' : '0';
}

/* ---------- api ---------- */
async function api(url, opt) {
  const r = await fetch(url, opt);
  if (r.status === 202) { const e = new Error('scanning'); e.scanning = true; throw e; }
  let d = {};
  try { d = await r.json(); } catch (_) {}
  // A ban takes effect everywhere at once: stop the music and raise the terminated screen.
  if (d && (d.terminated || d.account_status === 'banned')) { try { showTerminated(d.error || ''); } catch (_) {} }
  if (!r.ok) {
    const err = new Error(d.error || ('Request failed (' + r.status + ')'));
    // Saving songs requires an account; retain the prompt for server-side enforcement.
    if (d.login_required) { err.loginRequired = true; try { showAuth(); } catch (_) {} }
    throw err;
  }
  return d;
}
const apiPost = (u, b) => api(u, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b || {}) });
const apiDel = (u, b) => api(u, { method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b || {}) });
const apiPatch = (u, b) => api(u, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b || {}) });

/* ---------- state ---------- */
const state = {
  tracks: [], filtered: [], queue: [], current: -1, shuffle: false, repeat: 'off',
  playlists: [], playlist: null, playlistError: '', view: 'library', search: '', online: [], lyrics: [], spotify: [], searching: false,
  loading: true, playToken: 0, recs: [], recArtists: [], recSearches: [], recError: '', history: [],
  recBusy: false, searchSeq: 0, spotifyMsg: '',
  liked: new Set(), likedOrder: [], recent: []
};
const sess = { me: null, started: false, authMode: 'in' };
const audio = new Audio(); audio.preload = 'metadata';

const el = {};
['sidebar','backdrop','brandIcon','menuBtn','homeBtn','spotifyBtn','newPlBtn','plList','userChip','userAvatar','userName','userMenu',
 'menuMobile','menuSettings','menuHelp','menuLogout', 'main','topTitle','search','searchClearBtn','searchNav','libraryResultCount','exploreResultCount','lyricsResultCount','settingsBtn','playlistHero','heroArt','heroTitle','heroMeta',
 'playAllBtn','playlistActions','plRename','plDelete','plDeleteModal','plDeleteMessage','plDeleteError','plDeleteCancel','plDeleteConfirm','tracks','onlineWrap','nowArt','nowTitle','nowArtist','shuffleBtn','prevBtn','playBtn','nextBtn',
 'repeatBtn','curTime','durTime','seek','seekFill','durTime','vizBtn','popoutBtn','shortcutsBtn','volBtn','vol','volFill','viz',
 'spotifyModal','spotifyUrl','spotifyGo','spotifyCancel','spotifyClose','plModal','plTitle','plName','plCreate','plCancel',
 'addPlModal','addPlSong','addPlList','addPlClose','detailModal','detailArt','detailTitle','detailArtist','detailFacts','detailAdd','detailPlay','detailClose',
 'settingsModal','settingsClose','accentSwatches','langSel','voiceSel','setVizBtn','setAvatar','setDisplay','setUsername','avatarPickBtn','avatarRemoveBtn',
 'avatarFile','displayInput','usernameInput','profileError','profileSave','passwordSetup','passwordSetupUsername','passwordSetupValue','passwordSetupError','passwordSetupSave','helpBtn','popoutOpenBtn',
 'discordId','discordSave','discordStatus',
 'helpModal','helpClose','helpOk',
 'authScreen','authLogo','authTitle','authSub','authTabs','authForm','authUsername','authPassword','authSubmit','authError','authCloseBtn',
 'likedBtn','likeBtn','sleepSel',
 'signInBtn',
].forEach(id => el[id] = $('#' + id));

function setPlayerAvailability(available) {
  const player = $('.player');
  document.body.classList.toggle('has-track', available);
  if (player) {
    player.setAttribute('aria-hidden', String(!available));
    player.inert = !available;
  }
}
['searchHistory','recPanel','recGrid','recSub','recEmpty','recRefresh','upNextPanel','upNextGrid','upNextSub',
 'popoutCard','pcClose','pcPlay','pcPrev','pcNext','pcFill','pcTime',
 'pcTitle','pcArtist','pcArt','pcGrab','recentPanel','recentGrid','recentSub',
 'npPanel','npArt','npTitle','npArtist','npBody','npSource','npClose','npAbout','npBtn','lyricsWrap'].forEach(id => el[id] = $('#' + id));

el.brandIcon.innerHTML = '<img src="/appimages/icon.png?v=11" alt="">';
el.authLogo.innerHTML = '<img src="/appimages/icon.png?v=11" alt="">';
el.homeBtn.innerHTML = '<span class="side-ico">home</span>Home';
el.likedBtn.innerHTML = '<span class="side-ico">favorite</span>Liked Songs';
el.spotifyBtn.innerHTML = '<span class="side-ico">music_note</span>Import Spotify';
el.newPlBtn.innerHTML = '<span class="side-ico" style="font-size:22px">add</span>';

/* ---------- skeletons ---------- */
function skeletonTracks(n = 8) {
  return Array.from({ length: n }).map(() => `<div class="sk-row"><div class="sk sk-art"></div><div><div class="sk sk-line"></div><div class="sk sk-line tiny" style="margin-top:8px"></div></div><div class="sk sk-line short"></div><div class="sk sk-line short"></div></div>`).join('');
}
function showLibrarySkeleton() {
  el.tracks.innerHTML = skeletonTracks(9);
  el.tracks.setAttribute('aria-busy', 'true');
  el.topTitle.textContent = 'Your Library';
}

/* ---------- library ---------- */
const normalize = t => {
  const name = t.name || (t.path ? t.path.split('/').pop() : '');
  const title = t.title || name.replace(/\.[^.]+$/, '');
  return {
    name, path: t.path || '', title, artist: t.artist || '', album: t.album || '',
    dur: typeof t.duration === 'number' && t.duration > 0 ? t.duration : null,
    url: t.audio || ('/api/audio?path=' + encodeURIComponent(t.path || '')),
    cover: t.cover || null,
    searchText: `${title} ${t.artist || ''} ${name}`.toLowerCase()
  };
};

async function loadLibrary() {
  state.loading = true;
  showLibrarySkeleton();
  for (let attempt = 0; attempt < 20; attempt++) {
    try {
      const data = await api('/api/browse');
      state.tracks = (data.tracks || []).map(normalize);
      state.loading = false;
      renderLibrary();
      return;
    } catch (e) {
      if (e.scanning) { await new Promise(r => setTimeout(r, 1200)); continue; }
      state.loading = false;
      el.tracks.setAttribute('aria-busy', 'false');
      el.tracks.innerHTML = `<section class="empty-state" role="alert">
        <span class="empty-state-icon side-ico">error_outline</span>
        <div><h2>Could not load your library</h2><p>${esc(e.message)}</p>
        <button class="btn btn-primary empty-state-action" type="button">Try again</button></div>
      </section>`;
      el.tracks.querySelector('.empty-state-action').addEventListener('click', loadLibrary);
      return;
    }
  }
  state.loading = false;
  el.tracks.setAttribute('aria-busy', 'false');
  el.tracks.innerHTML = `<section class="empty-state" aria-live="polite">
    <span class="empty-state-icon side-ico">hourglass_top</span>
    <div><h2>Library is still getting ready</h2><p>Your music scan is taking longer than usual. Try searching again in a moment.</p></div>
  </section>`;
}

function renderLibrary() {
  el.playlistHero.style.display = 'none';
  el.topTitle.textContent = state.playlist ? state.playlist.name
    : state.view === 'liked' ? 'Liked Songs' : 'Your Library';
  el.tracks.classList.toggle('playlist-view', !!state.playlist);
  renderTracks();
  renderUpNext();
}

function currentList() {
  if (state.sharedView) return state.sharedTracks || [];
  if (state.playlist) return state.playlistTracks || [];
  if (state.view === 'liked') return likedTracks();
  return state.tracks;
}

function likedTracks() {
  const byPath = new Map(state.tracks.map(t => [t.path, t]));
  return state.likedOrder.map(p => byPath.get(p)).filter(Boolean);
}

function setNav(id) {
  const previous = $$('.side-item').find(b => b.classList.contains('active'))?.id || null;
  $$('.side-item').forEach(b => b.classList.toggle('active', !!id && b.id === id));
  if (previous !== (id || null)) {
    el.main.classList.remove('view-slide-in');
    void el.main.offsetWidth;
    el.main.classList.add('view-slide-in');
  }
}

/* typo tolerance: accept a word when it is within a small edit distance of a real word */
function editDistance(a, b) {
  if (a === b) return 0;
  if (!a.length) return b.length;
  if (!b.length) return a.length;
  let prev = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) {
      cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    }
    prev = cur;
  }
  return prev[b.length];
}
function fuzzyContains(hay, q) {
  if (!q) return true;
  if (hay.includes(q)) return true;
  const words = hay.split(/[^a-z0-9]+/).filter(Boolean);
  return q.split(/\s+/).filter(Boolean).every(w => {
    if (w.length < 3) return hay.includes(w);
    const limit = w.length >= 7 ? 2 : 1;
    return words.some(h => h === w || (w.length >= 4 && h.length >= 4 && editDistance(w, h) <= limit));
  });
}

function renderTracks() {
  const list = currentList();
  const q = state.search.trim().toLowerCase();
  state.filtered = q ? list.filter(t => fuzzyContains(t.searchText, q)) : list;
  el.tracks.innerHTML = '';
  el.tracks.setAttribute('aria-busy', String(state.loading));
  if (state.loading) { el.tracks.innerHTML = skeletonTracks(9); return; }
  if (!list.length) {
    if (state.view === 'liked') {
      return renderTrackEmpty('favorite_border', 'No favorites yet', 'Save songs you love and they will be collected here.', 'Explore music');
    }
    return renderTrackEmpty('library_music', 'Your library starts with one song', 'Search for a track or artist. Musify will find it and add it to your library.', 'Search music');
  }
  if (!state.filtered.length) {
    el.tracks.innerHTML = `<section class="empty-state" aria-live="polite">
      <span class="empty-state-icon side-ico">search_off</span><div><h2>No matches in your library</h2>
      <p>Online and lyric results are searched below.</p></div></section>`;
    return;
  }
  const frag = document.createDocumentFragment();
  state.filtered.forEach((t, n) => frag.appendChild(trackRow(t, n)));
  el.tracks.appendChild(frag);
  highlight();
}

function renderTrackEmpty(icon, title, message, actionLabel) {
  el.tracks.innerHTML = `<section class="empty-state" aria-live="polite">
    <span class="empty-state-icon side-ico">${icon}</span>
    <div><h2>${title}</h2><p>${message}</p>
      <button class="btn btn-primary empty-state-action" type="button">${actionLabel}</button>
    </div>
  </section>`;
  el.tracks.querySelector('.empty-state-action').addEventListener('click', () => {
    if (state.view === 'liked') goHome();
    el.search.focus();
  });
}

let dragTrack = null;
function trackRow(t, n) {
  const row = document.createElement('div');
  row.className = 'track'; row.dataset.url = t.url; row.dataset.path = t.path || '';
  row.style.animationDelay = `${Math.min(n, 12) * 24}ms`;
  const on = state.liked && state.liked.has(t.path);
  const acts = [`<button class="t-act${on ? ' on' : ''}" data-a="like" title="${on ? 'Remove from' : 'Save to'} Liked Songs" aria-label="${on ? 'Remove from' : 'Save to'} Liked Songs"><span class="side-ico">${on ? 'favorite' : 'favorite_border'}</span></button>`,
                `<button class="t-act" data-a="next" title="Play next" aria-label="Play next"><span class="side-ico">queue_play_next</span></button>`,
                `<button class="t-act" data-a="queue" title="Add to queue" aria-label="Add to queue"><span class="side-ico">add_to_queue</span></button>`,
                `<button class="t-act" data-a="lyrics" title="Lyrics" aria-label="Lyrics"><span class="side-ico">lyrics</span></button>`,
                `<button class="t-act" data-a="info" title="Song details" aria-label="Song details"><span class="side-ico">info</span></button>`,
                `<button class="t-act" data-a="add" title="Add to playlist" aria-label="Add to playlist"><span class="side-ico">playlist_add</span></button>`];
  if (state.playlist) acts.push(`<button class="t-act" data-a="move" title="Move to playlist" aria-label="Move to playlist"><span class="side-ico">drive_file_move</span></button>`);
  row.innerHTML = `<div class="t-index"><span class="side-ico t-grip" title="Drag to reorder">drag_indicator</span><span class="t-num">${n + 1}</span><span class="side-ico t-play">play_arrow</span></div>
    <div class="t-main"><div class="t-art">${t.cover ? `<img src="${esc(t.cover)}" alt="" loading="lazy" onerror="this.remove()">` : discSVG(hueFor(t.name))}</div>
    <div class="t-text"><div class="t-title"></div><div class="t-artist"></div></div></div>
    <div class="t-dur">${t.dur ? fmt(t.dur) : '–:––'}</div>
    <div class="t-acts">${acts.join('')}</div>
    <details class="track-more">
      <summary aria-label="More song actions" title="More song actions"><span class="side-ico" aria-hidden="true">more_horiz</span></summary>
      <div class="track-more-menu">${acts.join('')}</div>
    </details>`;
  row.querySelector('.t-title').textContent = t.title;
  row.querySelector('.t-artist').textContent = t.artist || 'Unknown artist';
  row.querySelectorAll('.t-act').forEach(b => b.addEventListener('click', e => {
    e.stopPropagation();
    const menu = b.closest('.track-more');
    if (menu) menu.open = false;
    const a = b.dataset.a;
    if (a === 'info') showDetail(t);
    else if (a === 'lyrics') openLyrics(t);
    else if (a === 'like') toggleLike(t);
    else if (a === 'next') queueAdd(t, true);
    else if (a === 'queue') queueAdd(t, false);
    else if (a === 'add') openAddTo(t, false);
    else if (a === 'move') openAddTo(t, true);
  }));
  row.querySelector('.track-more summary').addEventListener('click', e => {
    e.stopPropagation();
    if (!row.querySelector('.track-more').open) {
      $$('.track-more[open]').forEach(menu => { menu.open = false; });
    }
  });
  row.addEventListener('click', () => {
    const list = currentList();
    state.queue = list.slice();
    const idx = list.indexOf(t);
    queuePlay(idx >= 0 ? idx : 0);
  });
  if (state.playlist) {
    row.draggable = true;
    row.addEventListener('dragstart', e => {
      dragTrack = t; row.classList.add('dragging');
      try { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', t.path || ''); } catch (_) {}
    });
    row.addEventListener('dragend', () => {
      row.classList.remove('dragging'); dragTrack = null;
      $$('.track.drag-over').forEach(x => x.classList.remove('drag-over'));
    });
    row.addEventListener('dragover', e => {
      if (!dragTrack || dragTrack === t) return;
      e.preventDefault(); row.classList.add('drag-over');
    });
    row.addEventListener('dragleave', () => row.classList.remove('drag-over'));
    row.addEventListener('drop', async e => {
      e.preventDefault(); row.classList.remove('drag-over');
      if (dragTrack && dragTrack !== t) await reorderPlaylistTracks(dragTrack, t);
    });
  }
  return row;
}

function highlight() {
  const cur = state.queue[state.current];
  $$('.track').forEach(row => row.classList.toggle('playing', !!cur && row.dataset.url === cur.url));
  renderUpNext(); paintLike();
}

/* ---------- card shelves: made for you + up next ---------- */
function cardArt(t) {
  return t.cover ? `<img src="${esc(t.cover)}" alt="" loading="lazy" onerror="this.remove()">` : discSVG(hueFor(t.name || t.title || 'musify'));
}
function makeCard({ art, title, sub, tag, onOpen, onPlay }) {
  const card = document.createElement('div');
  card.className = 'music-card';
  card.innerHTML = `<div class="card-art">${art || '<span class="side-ico">music_note</span>'}<button class="card-play" title="Play"><span class="side-ico">play_arrow</span></button></div>
    <div><div class="card-tag">${esc(tag || '')}</div><div class="card-title"></div><div class="card-sub"></div></div>`;
  card.querySelector('.card-title').textContent = title || '';
  card.querySelector('.card-sub').textContent = sub || '';
  card.querySelector('.card-play').addEventListener('click', e => { e.stopPropagation(); onPlay && onPlay(); });
  card.addEventListener('click', () => (onOpen || onPlay || (() => {}))());
  return card;
}

function renderUpNext() {
  if (!el.upNextPanel) return;
  const playing = state.current >= 0 && state.queue.length;
  const items = playing ? state.queue.slice(state.current + 1, state.current + 11) : [];
  if (!playing || (!items.length && state.repeat !== 'all')) { el.upNextPanel.style.display = 'none'; return; }
  el.upNextPanel.style.display = 'block';
  el.upNextSub.textContent = `${items.length} song${items.length === 1 ? '' : 's'} after this`;
  el.upNextGrid.innerHTML = '';
  (items.length ? items : state.queue.slice(0, 6)).forEach(t => {
    el.upNextGrid.appendChild(makeCard({
      art: cardArt(t), title: t.title, sub: t.artist || 'Unknown artist', tag: 'Up next',
      onPlay: () => { const i = state.queue.indexOf(t); if (i >= 0) playIndex(i); }
    }));
  });
}

function parseRec(rec) {
  const s = String(rec || '');
  const i = s.indexOf(' - ');
  return i > 0 ? { artist: s.slice(0, i).trim(), title: s.slice(i + 3).trim() } : { artist: '', title: s.trim() };
}
const recKey = s => String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
function localForRec(p) {
  const title = recKey(p.title), artist = recKey(p.artist);
  if (!title) return null;
  return state.tracks.find(t => {
    const tt = recKey(t.title), ta = recKey(t.artist);
    return tt === title || (tt.includes(title) && (!artist || ta.includes(artist)));
  }) || null;
}

function renderRecs() {
  if (!el.recGrid) return;
  el.recGrid.innerHTML = '';
  el.recEmpty.style.display = 'none';
  const recs = state.recs || [];
  if (recs.length) {
    el.recSub.textContent = 'Built from your plays, searches and favourite artists — new picks download on their own.';
    recs.forEach(rec => {
      const p = parseRec(rec);
      const local = localForRec(p);
      el.recGrid.appendChild(makeCard({
        art: local ? cardArt(local) : discSVG(hueFor(p.title || rec)),
        title: p.title || rec, sub: p.artist || 'Recommended', tag: local ? 'In your library' : 'For you',
        onPlay: local ? () => {
          state.queue = state.tracks.slice();
          const i = state.queue.indexOf(local);
          playIndex(i >= 0 ? i : 0);
        } : () => playRecommendation(rec)
      }));
    });
    return;
  }
  const artists = state.recArtists || [];
  if (artists.length) {
    el.recSub.textContent = 'Your favourite artists — tap one to find their songs.';
    artists.forEach(a => el.recGrid.appendChild(makeCard({
      art: `<span class="side-ico">artist</span>`, title: a, sub: 'Favourite artist', tag: 'Artist',
      onOpen: () => { if (state.playlist) goHome(); el.search.value = a; runSearch(true); }
    })));
    return;
  }
  el.recSub.textContent = 'Play a song, search for something, or add 3 favourite artists to personalise this shelf.';
  const ghost = document.createElement('button');
  ghost.className = 'ghost-card';
  if (state.recError) {
    ghost.innerHTML = '<span class="side-ico">error_outline</span><span>Could not load recommendations<br><small>Tap to try again</small></span>';
    ghost.setAttribute('aria-label', 'Recommendations failed to load. Retry');
    ghost.addEventListener('click', loadRecs);
  } else {
    ghost.innerHTML = '<span class="side-ico">auto_awesome</span>Play or search a few songs and recommendations appear here';
    ghost.addEventListener('click', () => { el.search.focus(); });
  }
  el.recGrid.appendChild(ghost);
}

async function loadRecs() {
  try {
    const d = await api('/api/recommendations');
    state.recs = d.recommendations || [];
    state.recArtists = d.artists || [];
    state.recSearches = d.searches || [];
    state.recError = '';
  } catch (e) { state.recs = []; state.recArtists = []; state.recError = e.message; }
  renderRecs();
}

async function playRecommendation(rec) {
  if (state.recBusy) return;
  state.recBusy = true; showToast(`Finding “${rec}”…`);
  try {
    const d = await apiPost('/api/online/play', { query: rec, q: rec });
    const t = normalize(d.track);
    if (!state.tracks.some(x => x.path === t.path)) state.tracks.push(t);
    state.queue = currentList().slice();
    const i = state.queue.findIndex(x => x.path === t.path);
    playIndex(i >= 0 ? i : 0);
    showToast(`Playing “${t.title}”`);
    loadRecs();
  } catch (e) { showToast('Could not get that song: ' + e.message, 'error'); }
  finally { state.recBusy = false; }
}

/* ---------- liked songs, queue, recent, shortcuts, sleep timer ---------- */
function paintLike() {
  if (!el.likeBtn) return;
  const t = state.queue[state.current];
  const on = !!(t && state.liked.has(t.path));
  el.likeBtn.classList.toggle('on', on);
  el.likeBtn.innerHTML = `<span class="side-ico">${on ? 'favorite' : 'favorite_border'}</span>`;
  el.likeBtn.title = on ? 'Remove from Liked Songs' : 'Save to Liked Songs';
}

async function toggleLike(t) {
  if (!t || !t.path) return;
  if (isGuestAccount()) {
    showToast('Sign in to save songs to Liked Songs', 'info');
    showAuth();
    return;
  }
  const on = state.liked.has(t.path);
  if (on) { state.liked.delete(t.path); state.likedOrder = state.likedOrder.filter(p => p !== t.path); }
  else { state.liked.add(t.path); state.likedOrder.unshift(t.path); }
  paintLike();
  renderTracks();
  showToast(on ? `Removed “${t.title}” from Liked Songs` : `Added “${t.title}” to Liked Songs`);
  try { await apiPost('/api/likes', { path: t.path, liked: !on }); } catch (e) { showToast(e.message, 'error'); }
}

async function loadLikes() {
  try {
    const d = await api('/api/likes');
    state.likedOrder = d.paths || [];
    state.liked = new Set(state.likedOrder);
  } catch (_) { state.liked = new Set(); state.likedOrder = []; }
  paintLike();
  if (state.view === 'liked') renderTracks();
}

function goLiked() {
  state.view = 'liked'; state.playlist = null; state.playlistTracks = [];
  el.playlistHero.style.display = 'none';
  el.onlineWrap.style.display = 'none';
  el.lyricsWrap.style.display = 'none';
  el.search.value = ''; state.search = '';
  el.tracks.classList.remove('playlist-view');
  el.topTitle.textContent = 'Liked Songs';
  setNav('likedBtn'); toggleSidebar(false);
  renderPlaylists(); renderTracks(); renderHistory(); renderUpNext();
}

function queueAdd(t, asNext) {
  if (!t) return;
  if (!state.queue.length) { state.queue = [t]; state.current = -1; }
  else if (asNext) state.queue.splice(state.current + 1, 0, t);
  else state.queue.push(t);
  showToast(asNext ? `“${t.title}” plays next` : `“${t.title}” added to queue`);
  renderUpNext();
}

async function loadRecent() {
  try {
    const d = await api('/api/recent');
    state.recent = (d.tracks || []).map(t => normalize({
      path: t.path, title: t.title, artist: t.artist,
      cover: t.path ? '/api/cover?path=' + encodeURIComponent(t.path) : null
    }));
  } catch (_) { state.recent = []; }
  renderRecent();
}

function renderRecent() {
  if (!el.recentPanel) return;
  const items = state.recent.slice(0, 12);
  if (!items.length) { el.recentPanel.style.display = 'none'; return; }
  el.recentPanel.style.display = 'block';
  el.recentSub.textContent = 'Pick up where you left off';
  el.recentGrid.innerHTML = '';
  items.forEach(t => {
    const card = makeCard({
      art: cardArt(t), title: t.title, sub: t.artist || 'Unknown artist', tag: 'Recently played',
      onPlay: () => { state.queue = items.slice(); const i = state.queue.indexOf(t); playIndex(i >= 0 ? i : 0); }
    });
    card.style.position = 'relative';
    const del = document.createElement('button');
    del.type = 'button'; del.className = 'hist-x'; del.title = 'Remove from history';
    del.setAttribute('aria-label', `Remove ${t.title} from recent history`);
    del.innerHTML = '<span class="side-ico">close</span>';
    del.addEventListener('click', async e => {
      e.stopPropagation();
      state.recent = state.recent.filter(x => x.path !== t.path);
      renderRecent();
      try { await apiPost('/api/recent/delete', { path: t.path }); } catch (_) {}
    });
    card.appendChild(del);
    el.recentGrid.appendChild(card);
  });
}

/* keyboard shortcuts, Spotify-style */
document.addEventListener('keydown', e => {
  const t = e.target, tag = (t && t.tagName || '').toLowerCase();
  if (tag === 'input' || tag === 'textarea' || tag === 'select' || (t && t.isContentEditable) || e.isComposing) return;
  if (t && t.getAttribute && t.getAttribute('role') === 'slider') return;
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  switch (e.key) {
    case ' ':
      if (tag === 'button' || tag === 'a') return;
      e.preventDefault(); el.playBtn.click(); break;
    case 'k': case 'K': e.preventDefault(); el.playBtn.click(); break;
    case '/': e.preventDefault(); el.search.focus(); break;
    case 'ArrowRight':
      e.preventDefault();
      if (e.shiftKey) next(false);
      else if (isFinite(audio.duration)) audio.currentTime = Math.min(audio.duration, audio.currentTime + 5);
      break;
    case 'ArrowLeft':
      e.preventDefault();
      if (e.shiftKey) prev();
      else audio.currentTime = Math.max(0, audio.currentTime - 5);
      break;
    case 'ArrowUp':
      e.preventDefault(); audio.muted = false; audio.volume = Math.min(1, audio.volume + 0.05);
      el.volFill.style.width = audio.volume * 100 + '%'; el.vol.setAttribute('aria-valuenow', String(Math.round(audio.volume * 100)));
      el.volBtn.innerHTML = '<span class="side-ico">volume_up</span>'; break;
    case 'ArrowDown':
      e.preventDefault(); audio.volume = Math.max(0, audio.volume - 0.05);
      el.volFill.style.width = audio.volume * 100 + '%'; el.vol.setAttribute('aria-valuenow', String(Math.round(audio.volume * 100)));
      el.volBtn.innerHTML = `<span class="side-ico">${audio.muted || audio.volume === 0 ? 'volume_off' : 'volume_up'}</span>`; break;
    case '?': e.preventDefault(); open(el.helpModal); break;
    case 'l': case 'L': toggleLike(state.queue[state.current]); break;
    case 'm': case 'M': el.volBtn.click(); break;
    case 's': case 'S': el.shuffleBtn.click(); break;
    case 'r': case 'R': el.repeatBtn.click(); break;
  }
});

/* sleep timer */
let sleepOnEnd = false, sleepDeadline = 0, sleepCheck = 0, recentTimer = 0;
function sleepTick() {
  if (!sleepOnEnd) return false;
  sleepOnEnd = false;
  audio.pause();
  showToast('Sleep timer — playback stopped', 'info');
  return true;
}
if (el.sleepSel) el.sleepSel.addEventListener('change', () => {
  clearInterval(sleepCheck); sleepCheck = 0; sleepOnEnd = false; sleepDeadline = 0;
  const v = el.sleepSel.value;
  if (v === 'track') { sleepOnEnd = true; showToast('Musify will stop after this song'); return; }
  const mins = parseInt(v, 10) || 0;
  if (!mins) { showToast('Sleep timer off', 'info'); return; }
  sleepDeadline = Date.now() + mins * 60000;
  showToast(`Sleep timer set for ${mins} min`);
  sleepCheck = setInterval(() => {
    if (Date.now() < sleepDeadline) return;
    clearInterval(sleepCheck); sleepCheck = 0;
    audio.pause();
    showToast('Sleep timer — playback paused', 'info');
  }, 10000);
});

/* ---------- playback (with switch delay) ---------- */
let playTimer = 0;
function queuePlay(i) {
  // Debounce rapid switching so the server and audio element are not spammed.
  clearTimeout(playTimer);
  const token = ++state.playToken;
  playTimer = setTimeout(() => { if (token === state.playToken) playIndex(i); }, 180);
}

function playIndex(i, autoplay = true) {
  if (i < 0 || i >= state.queue.length) return;
  const t = state.queue[i];
  if (!t.url) { showToast('This track has no playable source', 'error'); return; }
  state.current = i;
  let abs = t.url; try { abs = new URL(t.url, location.href).href; } catch (_) {}
  if (audio.src !== abs) audio.src = t.url;
  if (autoplay) audio.play().catch(() => showToast('Press play to start', 'error'));
  currentPlayId = null; reportedSeconds = 0;
  apiPost('/api/play', { title: t.title, artist: t.artist, path: t.path, duration: t.dur })
    .then(d => { if (state.queue[state.current] === t) currentPlayId = d.play_id || null; })
    .catch(() => {});
  updateNow(t); highlight(); syncMedia(t);
  clearTimeout(recentTimer); recentTimer = setTimeout(loadRecent, 4000);
  if (vizOn) ensureGraph();
}

function updateNow(t) {
  setPlayerAvailability(true);
  el.nowTitle.textContent = t.title;
  el.nowArtist.textContent = t.artist || 'Unknown artist';
  el.nowArt.innerHTML = t.cover ? `<img src="${esc(t.cover)}" alt="">` : discSVG(hueFor(t.name));
  document.title = `${t.title} · Musify`;
  if (npIsOpen()) npSong(t);
}

function syncMedia(t) {
  if (!('mediaSession' in navigator)) return;
  try {
    navigator.mediaSession.metadata = new MediaMetadata({
      title: t.title, artist: t.artist || 'Unknown artist', album: t.album || 'Musify',
      artwork: t.cover ? [{ src: t.cover, sizes: '512x512', type: 'image/jpeg' }] : []
    });
  } catch (_) {}
}

function next(auto = false) {
  if (!state.queue.length) return;
  if (state.shuffle && state.queue.length > 1) { let n; do { n = Math.floor(Math.random() * state.queue.length); } while (n === state.current); playIndex(n); return; }
  if (state.current >= state.queue.length - 1) { if (auto && state.repeat !== 'all') { audio.pause(); return; } playIndex(0); }
  else playIndex(state.current + 1);
}
function prev() { if (!state.queue.length) return; if (audio.currentTime > 3 || state.current <= 0) { audio.currentTime = 0; return; } playIndex(state.current - 1); }

function setPlayIcon() {
  el.playBtn.innerHTML = `<span class="side-ico">${audio.paused ? 'play_arrow' : 'pause'}</span>`;
  if ('mediaSession' in navigator) { try { navigator.mediaSession.playbackState = audio.paused ? 'paused' : 'playing'; } catch (_) {} }
  syncMini();
}
audio.addEventListener('play', () => { setPlayIcon(); if (vizOn || popout) ensureGraph(); });
audio.addEventListener('pause', () => { setPlayIcon(); reportListening(true); });
audio.addEventListener('loadedmetadata', () => { el.durTime.textContent = fmt(audio.duration); });
audio.addEventListener('timeupdate', () => {
  if (!seeking) {
    const d = audio.duration || 0; setSeek(d ? audio.currentTime / d : 0);
    el.curTime.textContent = fmt(audio.currentTime);
  }
  syncPopout();
  npSync();
  reportListening(false);
});
audio.addEventListener('ended', () => { reportListening(true); if (sleepTick()) return; if (state.repeat === 'one') { audio.currentTime = 0; audio.play().catch(() => {}); return; } next(true); });
audio.addEventListener('error', () => { const t = state.queue[state.current]; if (t && audio.src) showToast(`Could not play "${t.title}"`, 'error'); });

/* Listening time: the server keeps it in plays.seconds, so report how far into the song the
   listener actually got (every ~15s, and once more when they pause, skip or leave). */
let currentPlayId = null, reportedSeconds = 0;
function reportListening(force) {
  if (!currentPlayId) return;
  const secs = Math.floor(audio.currentTime || 0);
  if (secs <= reportedSeconds) return;
  if (!force && secs - reportedSeconds < 15) return;
  reportedSeconds = secs;
  const body = JSON.stringify({ play_id: currentPlayId, seconds: secs });
  try { fetch('/api/listen', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body, keepalive: true }).catch(() => {}); }
  catch (_) {}
}
document.addEventListener('visibilitychange', () => { if (document.hidden) reportListening(true); });
window.addEventListener('pagehide', () => reportListening(true));

let seeking = false, pendingSeek = null;
function setSeek(p) {
  const pct = Math.max(0, Math.min(1, p)) * 100;
  el.seekFill.style.width = pct + '%';
  el.seek.setAttribute('aria-valuenow', String(Math.round(pct)));
}
function attachSlider(node, scrub, commit) {
  let active = false;
  const pos = e => { const r = node.getBoundingClientRect(); return Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)); };
  node.addEventListener('pointerdown', e => { active = true; try { node.setPointerCapture(e.pointerId); } catch (_) {} scrub(pos(e)); e.preventDefault(); });
  node.addEventListener('pointermove', e => { if (active) scrub(pos(e)); });
  const end = () => { if (!active) return; active = false; commit && commit(); };
  node.addEventListener('pointerup', end); node.addEventListener('pointercancel', end);
}
attachSlider(el.seek, p => { seeking = true; pendingSeek = p; setSeek(p); const d = audio.duration || 0; if (d) el.curTime.textContent = fmt(p * d); },
  () => { if (pendingSeek != null && isFinite(audio.duration)) audio.currentTime = pendingSeek * audio.duration; pendingSeek = null; seeking = false; });
el.seek.addEventListener('keydown', e => {
  if (!isFinite(audio.duration)) return;
  if (e.shiftKey && e.key === 'ArrowLeft') { e.preventDefault(); prev(); return; }
  if (e.shiftKey && e.key === 'ArrowRight') { e.preventDefault(); next(false); return; }
  const step = e.shiftKey ? 30 : 5;
  if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') audio.currentTime = Math.max(0, audio.currentTime - step);
  else if (e.key === 'ArrowRight' || e.key === 'ArrowUp') audio.currentTime = Math.min(audio.duration, audio.currentTime + step);
  else if (e.key === 'Home') audio.currentTime = 0;
  else if (e.key === 'End') audio.currentTime = audio.duration;
  else return;
  e.preventDefault();
});
attachSlider(el.vol, p => {
  audio.volume = p;
  if (audio.muted && p > 0) audio.muted = false;   // dragging the slider is an explicit "make sound"
  el.volFill.style.width = p * 100 + '%';
  el.vol.setAttribute('aria-valuenow', String(Math.round(p * 100)));
  el.volBtn.innerHTML = `<span class="side-ico">${p === 0 || audio.muted ? 'volume_off' : 'volume_up'}</span>`;
});
el.vol.addEventListener('keydown', e => {
  const step = e.shiftKey ? 0.1 : 0.05;
  if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') audio.volume = Math.max(0, audio.volume - step);
  else if (e.key === 'ArrowRight' || e.key === 'ArrowUp') { audio.muted = false; audio.volume = Math.min(1, audio.volume + step); }
  else if (e.key === 'Home') audio.volume = 0;
  else if (e.key === 'End') { audio.muted = false; audio.volume = 1; }
  else return;
  e.preventDefault();
  el.volFill.style.width = (audio.muted ? 0 : audio.volume * 100) + '%';
  el.vol.setAttribute('aria-valuenow', String(Math.round(audio.volume * 100)));
  el.volBtn.innerHTML = `<span class="side-ico">${audio.muted || audio.volume === 0 ? 'volume_off' : 'volume_up'}</span>`;
});

el.playBtn.addEventListener('click', () => {
  if (!state.queue.length) { if (currentList().length) { state.queue = currentList().slice(); playIndex(0); } return; }
  if (audio.paused) audio.play().catch(() => {}); else audio.pause();
});
el.nextBtn.addEventListener('click', () => next(false));
el.prevBtn.addEventListener('click', prev);
el.shuffleBtn.addEventListener('click', () => { state.shuffle = !state.shuffle; el.shuffleBtn.classList.toggle('on', state.shuffle); });
el.repeatBtn.addEventListener('click', () => { state.repeat = state.repeat === 'off' ? 'all' : state.repeat === 'all' ? 'one' : 'off'; el.repeatBtn.classList.toggle('on', state.repeat !== 'off'); });
el.volBtn.addEventListener('click', () => {
  audio.muted = !audio.muted;
  el.volBtn.innerHTML = `<span class="side-ico">${audio.muted ? 'volume_off' : 'volume_up'}</span>`;
  el.volFill.style.width = (audio.muted ? 0 : audio.volume * 100) + '%';
  el.vol.setAttribute('aria-valuenow', String(Math.round((audio.muted ? 0 : audio.volume) * 100)));
});

/* ---------- visualiser ---------- */
let vizOn = !!store.get('viz', false);
let actx = null, analyser = null, sourceNode = null, vizRAF = 0, freqData = null, vizAccent = '#0000ee';
const vctx = el.viz.getContext('2d');
function vizSupported() {
  if (!window.AudioContext && !window.webkitAudioContext) return 'Web Audio is not supported by this browser.';
  return null;
}
function sameOrigin() { try { return new URL(audio.src, location.href).origin === location.origin; } catch (_) { return false; } }
function ensureGraph() {
  if (vizSupported()) return false;
  if (!sameOrigin()) return false;
  try {
    if (!actx) {
      actx = new (window.AudioContext || window.webkitAudioContext)();
      sourceNode = actx.createMediaElementSource(audio);
      analyser = actx.createAnalyser(); analyser.fftSize = 256; analyser.smoothingTimeConstant = .82;
      sourceNode.connect(analyser); analyser.connect(actx.destination);
      freqData = new Uint8Array(analyser.frequencyBinCount);
    }
    if (actx.state === 'suspended') actx.resume().catch(() => {});
    return true;
  } catch (_) { return false; }
}
function sizeViz() {
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  el.viz.width = Math.floor(innerWidth * dpr); el.viz.height = Math.floor(110 * dpr);
  vctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}
function vizLoop() {
  vizRAF = 0; if (!vizOn) return;
  if (!document.hidden) drawViz();
  if (vizOn) vizRAF = requestAnimationFrame(vizLoop);
}
function drawViz() {
  const W = innerWidth, H = 110; vctx.clearRect(0, 0, W, H);
  if (!analyser || audio.paused) return;
  analyser.getByteFrequencyData(freqData);
  const bars = 72, step = Math.floor(freqData.length * .72 / bars), bw = W / bars;
  const grad = vctx.createLinearGradient(0, H, 0, H - 90);
  grad.addColorStop(0, vizAccent); grad.addColorStop(1, vizAccent + '00'); vctx.fillStyle = grad;
  for (let i = 0; i < bars; i++) {
    let v = 0; for (let j = 0; j < step; j++) v = Math.max(v, freqData[i * step + j] || 0);
    const h = Math.max(2, (v / 255) * (H - 14));
    vctx.beginPath(); vctx.roundRect(i * bw + bw * .22, H - h, bw * .56, h, 3); vctx.fill();
  }
}
function setViz(on) {
  vizOn = !!on; store.set('viz', vizOn);
  el.vizBtn.classList.toggle('on', vizOn); el.viz.classList.toggle('on', vizOn);
  vizAccent = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() || '#0000ee';
  if (vizOn) { sizeViz(); if (ensureGraph() && !vizRAF) vizRAF = requestAnimationFrame(vizLoop); }
  else if (vizRAF) { cancelAnimationFrame(vizRAF); vizRAF = 0; vctx.clearRect(0, 0, el.viz.width, el.viz.height); }
}
window.addEventListener('resize', () => { if (vizOn) sizeViz(); });

/* ---------- popout with visualiser ---------- */
let popout = null, popoutTimer = 0, lastSync = 0, popoutFallback = false, popoutReady = false, miniKey = '';

function syncMini() {
  if (!popoutFallback || !el.popoutCard) return;
  const t = state.queue[state.current], d = audio.duration || 0;
  const key = t ? (t.path || t.title) : '';
  if (key !== miniKey) {
    miniKey = key;
    el.pcTitle.textContent = t ? t.title : 'Nothing playing';
    el.pcArtist.textContent = t ? (t.artist || 'Unknown artist') : 'Pick a song to start';
    el.pcArt.innerHTML = t ? (t.cover ? `<img src="${esc(t.cover)}" alt="">` : discSVG(hueFor(t.name))) : discSVG(145);
  }
  el.pcFill.style.width = (d ? Math.min(100, audio.currentTime / d * 100) : 0) + '%';
  el.pcTime.textContent = `${fmt(audio.currentTime)} / ${fmt(d)}`;
  el.pcPlay.innerHTML = `<span class="side-ico">${audio.paused ? 'play_arrow' : 'pause'}</span>`;
}
function openMini() {
  popoutFallback = true;
  miniKey = ''; syncMini();
  el.popoutCard.classList.add('show');
  el.popoutBtn.classList.add('on');
  showToast('Pop-ups are blocked — floating player opened', 'error');
}
function closeMini() {
  popoutFallback = false;
  el.popoutCard.classList.remove('show');
  if (!popout || popout.closed) el.popoutBtn.classList.remove('on');
}
el.pcClose.addEventListener('click', closeMini);
el.pcPlay.addEventListener('click', () => { if (audio.paused) audio.play().catch(() => {}); else audio.pause(); });
el.pcPrev.addEventListener('click', prev);
el.pcNext.addEventListener('click', () => next(false));
(() => {
  let sx = 0, sy = 0, ox = 0, oy = 0, dragging = false;
  el.pcGrab.addEventListener('pointerdown', e => {
    if (e.target.closest('button')) return;
    const r = el.popoutCard.getBoundingClientRect();
    sx = e.clientX; sy = e.clientY; ox = r.left; oy = r.top; dragging = true;
    el.popoutCard.style.left = r.left + 'px'; el.popoutCard.style.top = r.top + 'px';
    el.popoutCard.style.right = 'auto'; el.popoutCard.style.bottom = 'auto';
    try { el.pcGrab.setPointerCapture(e.pointerId); } catch (_) {}
    el.pcGrab.style.cursor = 'grabbing'; e.preventDefault();
  });
  el.pcGrab.addEventListener('pointermove', e => {
    if (!dragging) return;
    const w = el.popoutCard.offsetWidth, h = el.popoutCard.offsetHeight;
    const x = Math.max(6, Math.min(innerWidth - w - 6, ox + e.clientX - sx));
    const y = Math.max(6, Math.min(innerHeight - h - 6, oy + e.clientY - sy));
    el.popoutCard.style.left = x + 'px'; el.popoutCard.style.top = y + 'px';
  });
  const stop = () => { dragging = false; el.pcGrab.style.cursor = 'grab'; };
  el.pcGrab.addEventListener('pointerup', stop);
  el.pcGrab.addEventListener('pointercancel', stop);
})();
function openPopout() {
  if (popoutFallback) { el.popoutCard.classList.add('show'); syncMini(); return; }
  if (popout && !popout.closed) { popout.focus(); return; }
  const url = new URL('/popout', location.href).href;
  popout = window.open(url, 'musify-popout', 'width=460,height=250,popup=yes,resizable=no,menubar=no,toolbar=no,location=no,status=no');
  if (!popout) { openMini(); if (ensureGraph()) sizeViz(); return; }
  popoutReady = false;
  if (ensureGraph()) { sizeViz(); }
  [80, 250, 600, 1200, 2200].forEach(ms => setTimeout(() => syncPopout(true), ms));
  // A blocked popup can return a window that never loads. Fall back instead of a dead window.
  setTimeout(() => { if (!popout || popout.closed) { if (!popoutFallback) openMini(); } }, 1200);
  setTimeout(() => {
    if (popout && !popout.closed && !popoutReady) {
      try { popout.close(); } catch (_) {}
      popout = null;
      openMini();
    }
  }, 2000);
  clearInterval(popoutTimer);
  popoutTimer = setInterval(() => { if (!popout || popout.closed) { popout = null; popoutReady = false; clearInterval(popoutTimer); el.popoutBtn.classList.remove('on'); } }, 1000);
  el.popoutBtn.classList.add('on');
  showToast('Pop-out player opened');
}
function sampleFreq() {
  if (!analyser || audio.paused) return null;
  analyser.getByteFrequencyData(freqData);
  const out = []; const bars = 48; const step = Math.floor(freqData.length * .72 / bars);
  for (let i = 0; i < bars; i++) { let v = 0; for (let j = 0; j < step; j++) v = Math.max(v, freqData[i * step + j] || 0); out.push(v / 255); }
  return out;
}
function syncPopout(force) {
  if (popoutFallback) { syncMini(); return; }
  if (!popout || popout.closed) return;
  const now = Date.now(); if (!force && now - lastSync < 120) return; lastSync = now;
  const t = state.queue[state.current], d = audio.duration || 0;
  try {
    popout.postMessage({
      __m: 'state', title: t ? t.title : 'Nothing playing', artist: t ? (t.artist || '') : '',
      playing: !audio.paused && !audio.ended, cover: (t && t.cover) || '', disc: t ? discSVG(hueFor(t.name)) : discSVG(145),
      progress: d ? Math.min(1, audio.currentTime / d) : 0, time: `${fmt(audio.currentTime)} / ${fmt(audio.duration)}`,
      accent: getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() || '#0000ee',
      freq: sampleFreq()
    }, '*');
  } catch (_) {}
}
window.addEventListener('message', e => {
  const m = e.data; if (!m) return;
  if (m.__m === 'hello' || m.__m === 'need') { popoutReady = true; syncPopout(true); return; }
  if (m.__m !== 'cmd') return;
  if (m.action === 'hello' || m.action === 'need') { popoutReady = true; syncPopout(true); return; }
  if (m.action === 'toggle') { if (audio.paused) audio.play().catch(() => {}); else audio.pause(); }
  else if (m.action === 'next') next(false);
  else if (m.action === 'prev') prev();
  else if (m.action === 'seek' && isFinite(audio.duration)) audio.currentTime = Math.min(1, Math.max(0, +m.value || 0)) * audio.duration;
  else if (m.action === 'closed') { popout = null; popoutReady = false; clearInterval(popoutTimer); el.popoutBtn.classList.remove('on'); }
});
window.addEventListener('beforeunload', () => { if (popout && !popout.closed) try { popout.close(); } catch (_) {} });
el.popoutBtn.addEventListener('click', openPopout);

/* ---------- search: local then online ---------- */
let searchTimer = 0, historyTimer = 0;
function updateSearchNavigation() {
  const query = el.search.value.trim();
  const specialSearch = query.startsWith('@');
  el.searchClearBtn.hidden = !el.search.value;
  el.main.classList.toggle('search-active', !!query);
  el.main.classList.toggle('search-special', !!query && specialSearch);
  el.searchNav.classList.toggle('show', !!query && !specialSearch);
  el.libraryResultCount.textContent = String(state.filtered.length);
  el.exploreResultCount.textContent = String((state.online || []).length);
  el.lyricsResultCount.textContent = String((state.lyrics || []).length);
  $('.library-results-count').textContent = `${state.filtered.length} track${state.filtered.length === 1 ? '' : 's'}`;
}

el.search.addEventListener('input', () => {
  updateSearchNavigation();
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => runSearch(false), 450);
  // A settled query (not every keystroke) becomes search history and feeds this user's taste model.
  clearTimeout(historyTimer);
  historyTimer = setTimeout(() => {
    const q = el.search.value.trim();
    if (q.length >= 2) { addHistory(q); apiPost('/api/event', { kind: 'search', data: { q, settled: true } }).catch(() => {}); }
  }, 1600);
});
el.search.addEventListener('focus', renderHistory);
el.search.addEventListener('keydown', e => {
  if (e.key === 'Enter') { clearTimeout(searchTimer); clearTimeout(historyTimer); runSearch(true); }
  if (e.key === 'Escape') { el.search.value = ''; runSearch(false); el.search.blur(); }
});

el.searchClearBtn.addEventListener('click', () => {
  el.search.value = '';
  runSearch(false);
  el.search.focus();
});

$$('.search-nav-item').forEach(button => button.addEventListener('click', () => {
  $$('.search-nav-item').forEach(item => item.classList.toggle('active', item === button));
  const target = button.dataset.searchTarget === 'library' ? $('#libraryResultsHeading')
    : button.dataset.searchTarget === 'lyrics' ? el.lyricsWrap : el.onlineWrap;
  target.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' });
}));

async function runSearch(record) {
  state.search = el.search.value.trim();
  state.online = [];
  state.lyrics = [];
  state.searching = false;
  const seq = ++state.searchSeq;
  // Search is global: typing while inside a playlist returns to the library first.
  if (state.playlist && state.search) {
    const q = state.search;
    goHome();
    el.search.value = q; state.search = q;
  }
  el.onlineWrap.style.display = 'none'; el.lyricsWrap.style.display = 'none';
  el.onlineWrap.setAttribute('aria-busy', 'false'); el.lyricsWrap.setAttribute('aria-busy', 'false');
  state.spotify = []; state.spotifyMsg = '';
  el.tracks.classList.toggle('playlist-view', !!state.playlist);
  renderTracks();
  updateSearchNavigation();
  if (!state.search || state.playlist) { renderHistory(); return; }
  if (state.search.startsWith('@')) {
    await searchListenersInline(state.search.slice(1), seq);
    return;
  }
  // One query searches local tracks, online tracks, and lyric snippets together.
  await Promise.all([searchOnline(state.search, !!record, seq), searchLyrics(state.search, seq)]);
}

async function searchOnline(q, record, seq) {
  state.searching = true;
  el.onlineWrap.style.display = 'block';
  el.onlineWrap.setAttribute('aria-busy', 'true');
  const libNote = state.filtered.length ? `${state.filtered.length} in your library · ` : '';
  el.onlineWrap.innerHTML = `<div class="online-note"><span class="side-ico">search</span>${libNote}Searching everywhere…</div>${skeletonTracks(4)}`;
  try {
    const d = await api('/api/online/search?q=' + encodeURIComponent(q) + '&record=' + (record ? '1' : '0'));
    if (seq !== state.searchSeq) return;
    state.online = d.results || [];
    state.spotify = [];
    state.spotifyMsg = '';
    state.searchMeta = { ai: !!d.ai, keywords: d.keywords || [], corrected: d.corrected || '' };
    renderOnline();
    if (record && q.trim()) addHistory(q.trim());
  } catch (e) {
    if (seq !== state.searchSeq) return;
    el.onlineWrap.innerHTML = `<div class="online-note"><span class="side-ico">error</span>${esc(e.message)}</div>`;
    el.onlineWrap.setAttribute('aria-busy', 'false');
  } finally { if (seq === state.searchSeq) state.searching = false; }
}

async function searchListenersInline(q, seq) {
  el.onlineWrap.style.display = 'block';
  el.onlineWrap.setAttribute('aria-busy', 'true');
  el.onlineWrap.innerHTML = `<div class="online-note"><span class="side-ico">group</span>Searching listeners…</div>${skeletonTracks(3)}`;
  try {
    const d = await api('/api/people?q=' + encodeURIComponent(q || ''));
    if (seq !== state.searchSeq) return;
    const people = d.people || [];
    if (!people.length) {
      el.onlineWrap.innerHTML = `<div class="online-note"><span class="side-ico">group</span>No listener found for “${esc(q)}”. Usernames are set in Settings → Profile.</div>`;
      el.onlineWrap.setAttribute('aria-busy', 'false');
      return;
    }
    el.onlineWrap.innerHTML = `<div class="online-head"><span class="side-ico">group</span>Listeners</div>`;
    people.forEach(p => {
      const row = document.createElement('div'); row.className = 'res-item';
      row.innerHTML = `<div class="res-thumb" style="display:grid;place-items:center;background:var(--surface-2);font-weight:900;font-size:20px">${esc((p.name || p.username || '?')[0].toUpperCase())}</div>
        <div class="res-info"><div class="res-title"></div><div class="res-artist"></div></div>
        <button class="res-play" title="View public playlists"><span class="side-ico">chevron_right</span></button>`;
      row.querySelector('.res-title').textContent = p.name || p.username;
      row.querySelector('.res-artist').textContent = '@' + p.username + ' · ' + (p.playlists || 0) + ' public playlist' + (p.playlists === 1 ? '' : 's');
      const go = () => { showPeople(); setTimeout(() => openPerson(p.username), 60); };
      row.addEventListener('click', go);
      row.querySelector('.res-play').addEventListener('click', e => { e.stopPropagation(); go(); });
      el.onlineWrap.appendChild(row);
    });
    el.onlineWrap.setAttribute('aria-busy', 'false');
  } catch (e) {
    if (seq !== state.searchSeq) return;
    el.onlineWrap.innerHTML = `<div class="online-note"><span class="side-ico">error</span>${esc(e.message)}</div>`;
    el.onlineWrap.setAttribute('aria-busy', 'false');
  }
}

async function searchLyrics(q, seq) {
  el.lyricsWrap.style.display = 'block';
  if (q.trim().length < 3) {
    el.lyricsWrap.setAttribute('aria-busy', 'false');
    el.lyricsWrap.innerHTML = '<div class="online-note"><span class="side-ico">lyrics</span>Type at least 3 characters to search lyric matches.</div>';
    return;
  }
  el.lyricsWrap.setAttribute('aria-busy', 'true');
  el.lyricsWrap.innerHTML = `<div class="online-note"><span class="side-ico">lyrics</span>Searching lyric matches…</div>${skeletonTracks(3)}`;
  try {
    const d = await api('/api/lyrics/search?q=' + encodeURIComponent(q));
    if (seq !== state.searchSeq) return;
    const rows = d.results || [];
    state.lyrics = rows;
    updateSearchNavigation();
    if (!rows.length) {
      el.lyricsWrap.innerHTML = `<div class="online-note"><span class="side-ico">search_off</span>No lyric matches yet. Try a line from the song.</div>`;
      el.lyricsWrap.setAttribute('aria-busy', 'false');
      return;
    }
    el.lyricsWrap.innerHTML = `<div class="online-head"><span class="side-ico">lyrics</span>Lyric matches · ${rows.length}</div>`;
    rows.forEach(item => {
      const row = document.createElement('div'); row.className = 'res-item';
      const inLib = item.in_library && item.path;
      row.innerHTML = `<div class="res-thumb" style="display:grid;place-items:center;background:var(--surface-2)"><span class="side-ico" style="font-size:22px;color:var(--accent)">lyrics</span></div>
        <div class="res-info"><div class="res-title"></div><div class="res-artist"></div><div class="set-sub" style="margin:2px 0 0;font-style:italic"></div></div>
        <button class="res-play ${inLib ? 'done' : ''}" title="${inLib ? 'In your library' : 'Download and play'}"><span class="side-ico">${inLib ? 'check' : 'play_arrow'}</span></button>`;
      row.querySelector('.res-title').textContent = item.title + ' — ' + (item.artist || 'Unknown');
      const source = item.source === 'library' ? 'Library lyrics' : 'Online lyrics';
      row.querySelector('.res-artist').textContent = [source, item.album || '', item.in_library ? 'in your library' : ''].filter(Boolean).join(' · ');
      row.querySelector('.set-sub').textContent = item.snippet || '';
      const btn = row.querySelector('.res-play');
      btn.addEventListener('click', e => {
        e.stopPropagation();
        if (inLib) {
          playLocalPath(item.path);
          return;
        }
        downloadAndPlay({ url: '', title: item.title, uploader: item.artist, downloaded: !!inLib, downloaded_path: item.path }, btn);
      });
      el.lyricsWrap.appendChild(row);
    });
    el.lyricsWrap.setAttribute('aria-busy', 'false');
  } catch (e) {
    if (seq !== state.searchSeq) return;
    el.lyricsWrap.innerHTML = `<div class="online-note"><span class="side-ico">error</span>${esc(e.message)}</div>`;
    el.lyricsWrap.setAttribute('aria-busy', 'false');
  }
}

/* ---------- search history ---------- */
function addHistory(q) {
  q = String(q || '').trim();
  if (!q) return;
  state.history = [q, ...state.history.filter(x => x.toLowerCase() !== q.toLowerCase())].slice(0, 12);
  renderHistory();
}
function renderHistory() {
  if (!el.searchHistory) return;
  const items = state.playlist ? [] : state.history.slice(0, 8);
  el.searchHistory.innerHTML = '';
  el.searchHistory.classList.toggle('show', !!items.length);
  if (!items.length) return;
  const label = document.createElement('span'); label.className = 'sh-label'; label.textContent = 'Recent';
  el.searchHistory.appendChild(label);
  items.forEach(q => {
    const chip = document.createElement('span');
    chip.className = 'sh-chip'; chip.title = q;
    const txt = document.createElement('button');
    txt.type = 'button'; txt.className = 'sh-txt';
    txt.innerHTML = '<span class="side-ico">history</span>';
    const label = document.createElement('span'); label.textContent = q; txt.appendChild(label);
    txt.addEventListener('click', () => { if (state.playlist) goHome(); el.search.value = q; runSearch(true); });
    const del = document.createElement('button');
    del.type = 'button'; del.className = 'sh-x'; del.title = 'Remove from history';
    del.setAttribute('aria-label', `Remove recent search: ${q}`);
    del.innerHTML = '<span class="side-ico">close</span>';
    del.addEventListener('click', async e => {
      e.stopPropagation();
      state.history = state.history.filter(x => x !== q); renderHistory();
      try { await apiDel('/api/search/history?q=' + encodeURIComponent(q)); } catch (_) {}
    });
    chip.appendChild(txt); chip.appendChild(del);
    el.searchHistory.appendChild(chip);
  });
  const clear = document.createElement('button');
  clear.className = 'sh-clear'; clear.textContent = 'Clear';
  clear.addEventListener('click', async () => {
    state.history = []; renderHistory();
    try { await apiDel('/api/search/history'); } catch (_) {}
    showToast('Search history cleared');
  });
  el.searchHistory.appendChild(clear);
}
async function loadHistory() {
  try { state.history = (await api('/api/search/history')).history || []; } catch (_) { state.history = []; }
  renderHistory();
}

function playLocalPath(path) {
  let t = state.tracks.find(x => x.path === path);
  if (!t) { showToast('Already downloaded — refreshing your library…'); loadLibrary(); return; }
  state.queue = currentList().slice();
  let i = state.queue.indexOf(t);
  if (i < 0) { state.queue = state.tracks.slice(); i = state.queue.indexOf(t); }
  playIndex(Math.max(0, i));
}

function renderOnline() {
  const meta = state.searchMeta || {};
  el.onlineWrap.innerHTML = '';
  el.exploreResultCount.textContent = String(state.online.length);
  if (!state.online.length) {
    el.onlineWrap.innerHTML = `<div class="online-note"><span class="side-ico">search_off</span>No songs found — try “artist - title” or a different spelling.</div>`;
    el.onlineWrap.setAttribute('aria-busy', 'false');
    return;
  }
  if (meta.corrected) {
    const note = document.createElement('div'); note.className = 'online-note';
    note.innerHTML = `<span class="side-ico">spellcheck</span>Showing results for “${esc(meta.corrected)}”.`;
    el.onlineWrap.appendChild(note);
  }
  const head = document.createElement('div'); head.className = 'online-head';
  head.innerHTML = `<span class="side-ico">travel_explore</span>Online matches`;
  el.onlineWrap.appendChild(head);
  state.online.forEach(item => {
    const row = document.createElement('div'); row.className = 'res-item';
    const dl = !!item.downloaded;
    const artist = item.artist || item.uploader || '';
    const metaLine = [artist, item.album || '', fmtViews(item.views), item.duration ? fmt(item.duration) : ''].filter(Boolean).join(' · ');
    const badge = item.official ? '<span class="badge official">Official</span>' : '';
    const dlBadge = dl ? '<span class="badge dl">Downloaded</span>' : '';
    row.innerHTML = `<img class="res-thumb" src="${esc(item.thumbnail || '')}" alt="" onerror="this.style.visibility='hidden'">
      <div class="res-info"><div class="res-title">${esc(item.title)}${badge}${dlBadge}</div><div class="res-artist">${esc(metaLine)}</div></div>
      <button class="res-play ${dl ? 'done' : ''}" title="${dl ? 'Already downloaded — play' : 'Download and play'}"><span class="side-ico">${dl ? 'check' : 'play_arrow'}</span></button>`;
    const btn = row.querySelector('.res-play');
    btn.addEventListener('click', e => {
      e.stopPropagation();
      if (dl) playLocalPath(item.downloaded_path); else downloadAndPlay(item, btn);
    });
    el.onlineWrap.appendChild(row);
  });
  el.onlineWrap.setAttribute('aria-busy', 'false');
}

async function downloadAndPlay(item, btn) {
  if (item.downloaded) { playLocalPath(item.downloaded_path); return; }
  btn.classList.add('busy'); btn.innerHTML = '<span class="side-ico">progress_activity</span>';
  try {
    const payload = item.url
      ? { url: item.url, q: state.search, title: item.title }
      : { query: item.query || `${item.artist || item.uploader || ''} ${item.title || ''}`.trim(), q: state.search, title: item.title };
    const d = await apiPost('/api/online/play', payload);
    const t = normalize(d.track);
    if (!state.tracks.some(x => x.path === t.path)) state.tracks.push(t);
    state.queue = currentList().slice();
    const idx = state.queue.findIndex(x => x.path === t.path);
    playIndex(idx >= 0 ? idx : 0);
    el.search.value = ''; state.search = ''; el.onlineWrap.style.display = 'none'; el.lyricsWrap.style.display = 'none';
    renderTracks();
    showToast(d.already ? `“${t.title}” is already in your library` : `Downloaded “${t.title}”`);
    loadRecs();
  } catch (e) {
    btn.classList.remove('busy'); btn.innerHTML = '<span class="side-ico">play_arrow</span>';
    showToast('Could not download: ' + e.message, 'error');
  }
}

/* ---------- detailed song view ---------- */
let detailTrack = null;
function showDetail(t) {
  detailTrack = t;
  el.detailArt.innerHTML = t.cover ? `<img src="${esc(t.cover)}" alt="">` : discSVG(hueFor(t.name));
  el.detailTitle.textContent = t.title;
  el.detailArtist.textContent = t.artist || 'Unknown artist';
  el.detailFacts.innerHTML = `
    <div class="set-row"><span class="lbl">Song</span><span>${esc(t.title)}</span></div>
    <div class="set-row"><span class="lbl">Artist</span><span>${esc(t.artist || 'Unknown artist')}</span></div>
    <div class="set-row"><span class="lbl">Album</span><span>${esc(t.album || '—')}</span></div>
    <div class="set-row"><span class="lbl">Duration</span><span>${t.dur ? fmt(t.dur) : '—'}</span></div>`;
  open(el.detailModal);
}
el.recRefresh.addEventListener('click', async () => { showToast('Refreshing your shelf…'); await api('/api/recommendations?force=1').then(d => { state.recs = d.recommendations || []; state.recArtists = d.artists || []; renderRecs(); }).catch(() => loadRecs()); });
el.detailClose.addEventListener('click', () => close(el.detailModal));
el.detailAdd.addEventListener('click', () => { close(el.detailModal); if (detailTrack) openAddTo(detailTrack, false); });
el.detailPlay.addEventListener('click', () => {
  if (!detailTrack) return;
  state.queue = currentList().slice();
  const i = state.queue.findIndex(x => x.path === detailTrack.path);
  playIndex(i >= 0 ? i : 0); close(el.detailModal);
});

/* ---------- modals ---------- */
const open = m => m.classList.add('open');
const close = m => m.classList.remove('open');
const modalList = [el.spotifyModal, el.plModal, el.plDeleteModal, el.addPlModal, el.detailModal, el.settingsModal, el.helpModal];
modalList.forEach(m => {
  m.addEventListener('click', e => { if (e.target === m) close(m); });
});
el.playlistActions.addEventListener('click', e => {
  if (e.target.closest('button')) el.playlistActions.open = false;
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    const deletingPlaylist = el.plDeleteModal.classList.contains('open');
    modalList.forEach(close);
    if (el.playlistActions) el.playlistActions.open = false;
    $$('.track-more[open]').forEach(menu => {
      menu.open = false;
      menu.querySelector('summary').focus();
    });
    if (deletingPlaylist) pendingPlaylistDelete = null;
  }
});
document.addEventListener('click', e => {
  if (!e.target.closest('.track-more')) $$('.track-more[open]').forEach(menu => { menu.open = false; });
});

/* ---------- sidebar / menu ---------- */
function toggleSidebar(openState) {
  el.sidebar.classList.toggle('open', !!openState);
  el.backdrop.classList.toggle('show', !!openState);
}
el.menuBtn.addEventListener('click', () => toggleSidebar(true));
el.backdrop.addEventListener('click', () => toggleSidebar(false));
el.userChip.addEventListener('click', e => { e.stopPropagation(); el.userMenu.classList.toggle('open'); });
document.addEventListener('click', e => {
  // Clicks on any part of the chip (avatar, name, icon) must not close the menu they just opened.
  if (el.userMenu.contains(e.target) || el.userChip.contains(e.target)) return;
  if (el.signInBtn && el.signInBtn.contains(e.target)) return;
  el.userMenu.classList.remove('open');
});
if (el.signInBtn) el.signInBtn.addEventListener('click', () => showAuth());
el.menuMobile.addEventListener('click', () => { el.userMenu.classList.remove('open'); if (typeof installApp === 'function') installApp(); else showToast('Open Musify in your phone browser, then Add to Home Screen.', 'info'); });
el.menuSettings.addEventListener('click', () => { el.userMenu.classList.remove('open'); openSettings(); });
el.menuHelp.addEventListener('click', () => { el.userMenu.classList.remove('open'); open(el.helpModal); });
el.menuLogout.addEventListener('click', () => { el.userMenu.classList.remove('open'); signOut(); });
el.helpBtn.addEventListener('click', () => open(el.helpModal));
el.shortcutsBtn.addEventListener('click', () => open(el.helpModal));
el.helpClose.addEventListener('click', () => close(el.helpModal));
el.helpOk.addEventListener('click', () => close(el.helpModal));

/* ---------- settings ---------- */
function openSettings() {
  if (sess.me) renderAccount();
  syncPersonal();
  loadDiscordStatus();
  open(el.settingsModal);
}

async function loadDiscordStatus() {
  try {
    const d = await api('/api/me/discord');
    el.discordId.value = d.client_id || '';
    renderDiscordStatus(d.status, d.client_id);
  } catch (e) {
    el.discordStatus.textContent = 'Could not read Discord status.';
  }
}
function renderDiscordStatus(st, clientId) {
  if (!st || !st.enabled) {
    el.discordStatus.textContent = clientId ? 'Presence starting…' : 'Off — add your application ID to enable.';
    return;
  }
  el.discordStatus.textContent = st.connected
    ? 'Connected' + (st.title ? ` · showing “${st.title}”` : ' · waiting for playback')
    : (st.error || 'Trying to connect…');
}
el.discordSave.addEventListener('click', async () => {
  const cid = el.discordId.value.trim();
  try {
    const d = await apiPost('/api/me/discord', { client_id: cid });
    el.discordId.value = d.client_id || '';
    renderDiscordStatus(d.status, d.client_id);
    showToast(cid ? 'Discord Rich Presence enabled; connecting…' : 'Discord Rich Presence turned off.', cid ? 'ok' : 'info');
  } catch (e) {
    showToast(e.message || 'Could not save the Discord application ID.', 'error');
  }
});
el.settingsBtn.addEventListener('click', openSettings);
el.settingsClose.addEventListener('click', () => close(el.settingsModal));
$$('.set-tab').forEach(b => b.addEventListener('click', () => {
  $$('.set-tab').forEach(x => x.classList.toggle('on', x === b));
  $$('.set-pane').forEach(p => p.classList.toggle('on', p.dataset.pane === b.dataset.tab));
}));

ACCENTS.forEach(c => {
  const b = document.createElement('button'); b.className = 'swatch'; b.dataset.c = c;
  b.style.background = c; b.title = c;
  b.addEventListener('click', () => { setAccent(c); savePersonal({ accent: c }); });
  el.accentSwatches.appendChild(b);
});
$$('.theme-card').forEach(b => b.addEventListener('click', () => { setTheme(b.dataset.theme); savePersonal({ theme: b.dataset.theme }); }));
el.langSel.addEventListener('change', () => savePersonal({ language: el.langSel.value }));
el.voiceSel.addEventListener('change', () => savePersonal({ voice: el.voiceSel.value }));
el.setVizBtn.addEventListener('click', () => setViz(!vizOn));

function syncPersonal() {
  const p = isGuestAccount()
    ? store.get('guest-settings', {})
    : ((sess.me && sess.me.settings) || {});
  setTheme(store.get('theme', p.theme || 'dark'), false);
  setAccent();
  el.langSel.value = p.language || 'system';
  el.voiceSel.value = p.voice || 'Mira';
}
async function savePersonal(patch) {
  if (isGuestAccount()) {
    const settings = { ...store.get('guest-settings', {}), ...patch };
    store.set('guest-settings', settings);
    if (sess.me) sess.me = { ...sess.me, settings };
    return;
  }
  try {
    await apiPost('/api/me/settings', patch);
    sess.me = { ...sess.me, settings: { ...(sess.me.settings || {}), ...patch } };
  } catch (err) {
    showToast(err.message || 'Could not save settings', 'error');
  }
}

function renderAccount() {
  const u = sess.me; if (!u) return;
  el.setAvatar.innerHTML = u.picture ? `<img src="${esc(u.picture)}" alt="">` : esc((u.name || u.username || '?')[0].toUpperCase());
  el.setDisplay.textContent = u.name || 'Your profile';
  el.setUsername.textContent = u.username ? '@' + u.username : (u.email || (u.provider === 'guest' ? 'Guest session' : ''));
  el.displayInput.value = u.name || '';
  el.usernameInput.value = u.username || '';
  el.profileError.textContent = '';
  el.passwordSetup.hidden = u.provider === 'password' || u.provider === 'guest';
  el.passwordSetupUsername.value = u.username || '';
  el.passwordSetupValue.value = '';
  el.passwordSetupError.textContent = '';
}
el.profileSave.addEventListener('click', async () => {
  try {
    const body = { name: el.displayInput.value.trim() };
    if (el.usernameInput.value.trim()) body.username = el.usernameInput.value.trim().toLowerCase();
    const d = await apiPost('/api/me/profile', body);
    sess.me = d.user; updateUserChip(); renderAccount(); showToast('Profile saved');
  } catch (e) { el.profileError.textContent = e.message; }
});
el.avatarPickBtn.addEventListener('click', () => el.avatarFile.click());
el.avatarFile.addEventListener('change', async () => {
  const f = el.avatarFile.files && el.avatarFile.files[0]; el.avatarFile.value = '';
  if (!f) return;
  const fd = new FormData(); fd.append('file', f);
  try {
    const r = await fetch('/api/me/avatar', { method: 'POST', body: fd });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || 'Upload failed');
    sess.me = d.user; updateUserChip(); renderAccount(); showToast('Picture updated');
  } catch (e) { showToast(e.message, 'error'); }
});
el.avatarRemoveBtn.addEventListener('click', async () => {
  try { const d = await apiDel('/api/me/avatar'); sess.me = d.user; updateUserChip(); renderAccount(); showToast('Picture removed'); }
  catch (e) { showToast(e.message, 'error'); }
});
el.passwordSetupSave.addEventListener('click', async () => {
  el.passwordSetupError.textContent = '';
  try {
    const d = await apiPost('/api/auth/set-password', {
      username: el.passwordSetupUsername.value.trim().toLowerCase(),
      password: el.passwordSetupValue.value
    });
    sess.me = d.user;
    updateUserChip(); renderAccount();
    showToast('Password sign-in is ready');
  } catch (e) {
    el.passwordSetupError.textContent = e.message;
  }
});

/* ---------- playlists ---------- */
async function loadPlaylists() {
  try {
    state.playlists = (await api('/api/playlists')).playlists || [];
    state.playlistError = '';
  } catch (e) {
    state.playlists = [];
    state.playlistError = e.message;
  }
  renderPlaylists();
}
let dragPlId = null;
function renderPlaylists(error = state.playlistError) {
  el.plList.innerHTML = '';
  if (!state.playlists.length) {
    if (error) {
      const stateEl = document.createElement('div');
      stateEl.className = 'side-empty'; stateEl.setAttribute('role', 'status');
      const icon = document.createElement('span'); icon.className = 'side-ico'; icon.textContent = 'error_outline';
      const title = document.createElement('strong'); title.textContent = 'Playlists unavailable';
      const message = document.createElement('span'); message.textContent = error;
      const retry = document.createElement('button'); retry.className = 'pl-empty-action'; retry.type = 'button'; retry.textContent = 'Retry';
      retry.addEventListener('click', loadPlaylists);
      stateEl.append(icon, title, message, retry); el.plList.appendChild(stateEl);
      return;
    }
    el.plList.innerHTML = `<div class="side-empty">
      <span class="side-ico" aria-hidden="true">queue_music</span>
      <strong>No playlists yet</strong>
      <span>Make a collection for your next mood.</span>
      <button class="pl-empty-action" type="button"><span class="side-ico">add</span>Create playlist</button>
    </div>`;
    el.plList.querySelector('.pl-empty-action').addEventListener('click', () => openNewPlaylist());
    return;
  }
  state.playlists.forEach(p => {
    const row = document.createElement('div');
    row.className = 'pl-row' + (state.playlist && state.playlist.id === p.id ? ' active' : '');
    row.draggable = true;
    row.innerHTML = `<span class="pl-grip" title="Drag to reorder"><span class="side-ico">drag_indicator</span></span>
      <button class="pl-btn"><span class="side-ico" data-icon></span><span class="nm"></span></button>`;
    row.querySelector('.nm').textContent = p.name;
    row.querySelector('[data-icon]').textContent = p.icon || 'queue_music';
    row.querySelector('.pl-btn').addEventListener('click', () => {
      if (row.dataset.dragged === '1') { row.dataset.dragged = '0'; return; }
      openPlaylist(p);
    });
    row.addEventListener('dragstart', e => {
      dragPlId = p.id; row.dataset.dragged = '1'; row.classList.add('dragging');
      try { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', p.id); } catch (_) {}
    });
    row.addEventListener('dragend', () => {
      row.classList.remove('dragging'); dragPlId = null;
      setTimeout(() => { row.dataset.dragged = '0'; }, 50);
      $$('.pl-row.drag-over').forEach(x => x.classList.remove('drag-over'));
    });
    row.addEventListener('dragover', e => {
      if (!dragPlId || dragPlId === p.id) return;
      e.preventDefault(); row.classList.add('drag-over');
    });
    row.addEventListener('dragleave', () => row.classList.remove('drag-over'));
    row.addEventListener('drop', async e => {
      e.preventDefault(); row.classList.remove('drag-over');
      if (!dragPlId || dragPlId === p.id) return;
      const ids = state.playlists.map(x => x.id);
      const from = ids.indexOf(dragPlId), to = ids.indexOf(p.id);
      if (from < 0 || to < 0) return;
      ids.splice(to, 0, ids.splice(from, 1)[0]);
      try { await apiPost(`/api/playlists/${dragPlId}/move`, { order: ids }); await loadPlaylists(); }
      catch (err) { showToast(err.message, 'error'); await loadPlaylists(); }
    });
    el.plList.appendChild(row);
  });
}

async function openPlaylist(p) {
  state.playlist = p; state.view = 'library'; state.sharedView = false; setNav(''); toggleSidebar(false);
  if (typeof hidePeople === 'function') hidePeople();
  if (typeof setLibraryChrome === 'function') setLibraryChrome(true);
  el.topTitle.textContent = p.name;
  el.playlistHero.style.display = 'block';
    el.heroTitle.textContent = p.name;
  el.heroArt.innerHTML = `<span class="side-ico" style="font-size:64px;color:var(--accent)">${p.icon || 'queue_music'}</span>`;
  if (el.playlistActions) el.playlistActions.open = false;
  el.tracks.innerHTML = skeletonTracks(6);
  el.onlineWrap.style.display = 'none';
  el.lyricsWrap.style.display = 'none';
  el.search.value = ''; state.search = '';
  renderHistory();
  try {
    const d = await api('/api/browse?path=__playlist__/' + p.id);
    state.playlistTracks = (d.tracks || []).map(normalize);
    if (d.icon) { p.icon = d.icon; state.playlist.icon = d.icon; }
    el.heroMeta.textContent = `${state.playlistTracks.length} song${state.playlistTracks.length === 1 ? '' : 's'} · drag songs to reorder`;

    p.public = d.public !== false; p.share_id = d.share_id || null; p.cover = d.cover || p.cover || null;
    const cover = d.cover;
    if (cover) el.heroArt.innerHTML = `<img src="${esc(cover)}" alt="">`;
    el.tracks.classList.add('playlist-view');
    renderPlaylists();
    renderTracks();
    if (typeof updatePlaylistChrome === 'function') updatePlaylistChrome();
  } catch (e) { el.tracks.innerHTML = `<div class="empty"><b>Could not open playlist</b>${esc(e.message)}</div>`; }
}

function goHome() {
  state.playlist = null; state.playlistTracks = []; state.view = 'library';
  state.sharedView = false; state.sharedTracks = [];
  if (typeof hidePeople === 'function') hidePeople();
  if (typeof setLibraryChrome === 'function') setLibraryChrome(true);
  if (typeof updatePlaylistChrome === 'function') updatePlaylistChrome();
  el.playlistHero.style.display = 'none';
  setNav('homeBtn');
  el.topTitle.textContent = 'Your Library';
  el.search.value = ''; state.search = ''; el.onlineWrap.style.display = 'none'; el.lyricsWrap.style.display = 'none';
  el.tracks.classList.remove('playlist-view');
  renderPlaylists();
  renderTracks();
  renderHistory();
  renderUpNext();
}
el.homeBtn.addEventListener('click', () => { goHome(); toggleSidebar(false); });
el.likedBtn.addEventListener('click', goLiked);

let afterCreate = null, editingPl = null;
function openNewPlaylist(cb) {
  afterCreate = cb || null; editingPl = null;
  el.plTitle.textContent = 'New playlist'; el.plName.value = '';
  toggleSidebar(false); open(el.plModal); setTimeout(() => el.plName.focus(), 60);
}
async function savePlaylist() {
  const name = el.plName.value.trim(); if (!name) { el.plName.focus(); return; }
  try {
    if (editingPl) { await apiPatch('/api/playlists/' + editingPl.id, { name }); await loadPlaylists(); if (state.playlist && state.playlist.id === editingPl.id) { state.playlist.name = name; el.heroTitle.textContent = name; } showToast('Playlist renamed'); }
    else {
      const d = await apiPost('/api/playlists', { name }); await loadPlaylists(); showToast(`Playlist “${name}” created`);
      if (afterCreate) await afterCreate(d.playlist);
    }
    close(el.plModal);
  } catch (e) { showToast(e.message, 'error'); }
}
el.newPlBtn.addEventListener('click', () => openNewPlaylist());
el.plCreate.addEventListener('click', savePlaylist);
el.plCancel.addEventListener('click', () => close(el.plModal));
el.plName.addEventListener('keydown', e => { if (e.key === 'Enter') savePlaylist(); });
el.plRename.addEventListener('click', () => {
  if (!state.playlist) return;
  editingPl = state.playlist; el.plTitle.textContent = 'Rename playlist'; el.plName.value = state.playlist.name; open(el.plModal);
});
let pendingPlaylistDelete = null;
el.plDelete.addEventListener('click', () => {
  if (!state.playlist) return;
  pendingPlaylistDelete = { id: state.playlist.id, name: state.playlist.name };
  el.plDeleteMessage.textContent = `Delete “${pendingPlaylistDelete.name}”? The songs will stay in your library.`;
  el.plDeleteError.hidden = true;
  el.plDeleteError.textContent = '';
  open(el.plDeleteModal);
  setTimeout(() => el.plDeleteCancel.focus(), 0);
});
el.plDeleteCancel.addEventListener('click', () => {
  close(el.plDeleteModal);
  pendingPlaylistDelete = null;
});
el.plDeleteModal.addEventListener('click', e => {
  if (e.target === el.plDeleteModal) pendingPlaylistDelete = null;
});
el.plDeleteConfirm.addEventListener('click', async () => {
  if (!pendingPlaylistDelete) return;
  const target = pendingPlaylistDelete;
  el.plDeleteConfirm.disabled = true;
  el.plDeleteError.hidden = true;
  try {
    await apiDel('/api/playlists/' + target.id);
    pendingPlaylistDelete = null;
    close(el.plDeleteModal);
    showToast('Playlist deleted');
    await loadPlaylists();
    if (state.playlist && state.playlist.id === target.id) goHome();
  } catch (e) {
    el.plDeleteError.textContent = e.message;
    el.plDeleteError.hidden = false;
  } finally {
    el.plDeleteConfirm.disabled = false;
  }
});
el.playAllBtn.addEventListener('click', () => { const l = currentList(); if (l.length) { state.queue = l.slice(); playIndex(0); } });

let addRequested = null, addMoveMode = false;
function openAddTo(t, moveMode) {
  addRequested = t; addMoveMode = !!moveMode;
  el.addPlSong.textContent = (addMoveMode ? 'Move: ' : '') + `${t.title}${t.artist ? ' — ' + t.artist : ''}`;
  el.addPlList.innerHTML = '';
  const row = (icon, title, sub, fn) => {
    const d = document.createElement('div'); d.className = 'res-item';
    d.innerHTML = `<div class="t-art"><span class="side-ico">${icon}</span></div><div class="res-info"><div class="res-title"></div><div class="res-artist"></div></div>`;
    d.querySelector('.res-title').textContent = title; d.querySelector('.res-artist').textContent = sub;
    d.addEventListener('click', fn); el.addPlList.appendChild(d);
  };
  row('add', 'New playlist…', 'Create one and ' + (addMoveMode ? 'move this song into it' : 'add this song'), () => {
    close(el.addPlModal);
    openNewPlaylist(pl => addMoveMode ? moveToPl(pl.id, pl.name) : addToPl(pl.id, pl.name));
  });
  state.playlists.forEach(p => {
    if (state.playlist && state.playlist.id === p.id) return;
    row('queue_music', p.name, `${p.count} song${p.count === 1 ? '' : 's'}`, () => addMoveMode ? moveToPl(p.id, p.name) : addToPl(p.id, p.name));
  });
  open(el.addPlModal);
}
async function addToPl(id, name) {
  if (!addRequested) return;
  try {
    const d = await apiPost(`/api/playlists/${id}/tracks`, { path: addRequested.path });
    close(el.addPlModal); showToast(d.added ? `Added to “${name}”` : `Already in “${name}”`); loadPlaylists();
  } catch (e) { showToast(e.message, 'error'); }
}
async function moveToPl(id, name) {
  const src = state.playlist && state.playlist.id;
  if (!src || !addRequested) return;
  try {
    await apiPost(`/api/playlists/${src}/tracks/move`, { path: addRequested.path, playlist: id });
    close(el.addPlModal); showToast(`Moved to “${name}”`);
    await loadPlaylists(); await openPlaylist(state.playlist);
  } catch (e) { showToast(e.message, 'error'); }
}
el.addPlClose.addEventListener('click', () => close(el.addPlModal));

async function reorderPlaylistTracks(fromTrack, toTrack) {
  if (!state.playlist || !state.playlistTracks) return;
  const list = state.playlistTracks.slice();
  const from = list.findIndex(x => x.path === fromTrack.path);
  const to = list.findIndex(x => x.path === toTrack.path);
  if (from < 0 || to < 0 || from === to) return;
  list.splice(to, 0, list.splice(from, 1)[0]);
  state.playlistTracks = list;
  renderTracks();
  try {
    await apiPost(`/api/playlists/${state.playlist.id}/tracks/move`, { path: fromTrack.path, order: list.map(x => x.path) });
  } catch (e) { showToast(e.message, 'error'); await openPlaylist(state.playlist); }
}

/* ---------- spotify import ---------- */
el.spotifyBtn.addEventListener('click', () => { toggleSidebar(false); el.spotifyUrl.value = ''; open(el.spotifyModal); el.spotifyUrl.focus(); });
el.spotifyClose.addEventListener('click', () => close(el.spotifyModal));
el.spotifyCancel.addEventListener('click', () => close(el.spotifyModal));
el.spotifyGo.addEventListener('click', doSpotify);
el.spotifyUrl.addEventListener('keydown', e => { if (e.key === 'Enter') doSpotify(); });
async function doSpotify() {
  const url = el.spotifyUrl.value.trim(); if (!url) { el.spotifyUrl.focus(); return; }
  close(el.spotifyModal); showToast('Spotify playlist is importing…');
  try {
    const d = await apiPost('/api/spotify/download', { url });
    let misses = 0, elapsed = 0;
    const poll = setInterval(async () => {
      elapsed += 3;
      try {
        const s = await api('/api/spotify/status?job_id=' + encodeURIComponent(d.job_id));
        misses = 0;
        if (s.status === 'done') {
          clearInterval(poll); showToast(s.message || 'Import complete');
          await loadPlaylists(); await loadLibrary();
          const made = state.playlists.find(p => p.id === s.playlist_id) || state.playlists.find(p => p.name === s.playlist);
          if (made) await openPlaylist(made);
        }
        else if (s.status === 'error') { clearInterval(poll); showToast('Import failed: ' + (s.message || ''), 'error'); }
      } catch (_) {
        // A dropped status call (reload, short hiccup) should not abandon the import.
        if (++misses >= 10 || elapsed > 3600) { clearInterval(poll); showToast('Lost track of the import — reopen Playlists to see what arrived.', 'error'); }
      }
    }, 3000);
  } catch (e) { showToast('Error: ' + e.message, 'error'); }
}

/* ---------- auth ---------- */
function showAuth() {
  el.authError.textContent = '';
  el.authScreen.classList.add('show');
  setTimeout(() => el.authUsername.focus(), 80);
}
function isGuestAccount() { return !sess.me || sess.me.provider === 'guest'; }
function hideAuth() { el.authScreen.classList.remove('show'); }
function setAuthMode(m) {
  sess.authMode = m;
  $$('#authTabs button').forEach(b => {
    const active = b.dataset.mode === m;
    b.classList.toggle('on', active);
    b.setAttribute('aria-selected', String(active));
  });
  const registering = m === 'up';
  el.authTitle.textContent = registering ? 'Create your account' : 'Welcome back';
  el.authSub.textContent = registering
    ? 'Create a username and password (8–128 characters) to save songs and sync your library.'
    : 'Sign in to save songs and sync your library.';
  el.authSubmit.textContent = registering ? 'Create account' : 'Sign in';
  el.authPassword.autocomplete = registering ? 'new-password' : 'current-password';
  el.authError.textContent = '';
}
$$('#authTabs button').forEach(b => b.addEventListener('click', () => setAuthMode(b.dataset.mode)));
el.authCloseBtn.addEventListener('click', hideAuth);
el.authForm.addEventListener('submit', async e => {
  e.preventDefault();
  const username = el.authUsername.value.trim().toLowerCase();
  const password = el.authPassword.value;
  const registering = sess.authMode === 'up';
  if (registering && (password.length < 8 || password.length > 128)) {
    el.authError.textContent = 'Choose a password between 8 and 128 characters.';
    return;
  }
  el.authSubmit.disabled = true;
  el.authError.textContent = '';
  try {
    const endpoint = registering ? '/api/auth/register' : '/api/auth/login';
    const d = await apiPost(endpoint, { username, password });
    sess.me = d.user;
    el.authPassword.value = '';
    hideAuth();
    await afterAuthStart();
    showToast(registering ? 'Account created' : 'Signed in');
  } catch (err) {
    el.authError.textContent = err.message;
  } finally {
    el.authSubmit.disabled = false;
  }
});
async function afterAuthStart() {
  updateUserChip();
  syncPersonal();
  await startApp();
  await Promise.all([loadHistory(), loadRecs(), loadLikes(), loadRecent()]);
}
function updateUserChip() {
  const u = sess.me;
  const show = !!(u && u.provider !== 'guest');
  el.userChip.style.display = show ? 'flex' : 'none';
  // Guests get a Sign in button in the top bar instead of a profile chip.
  if (el.signInBtn) el.signInBtn.style.display = show ? 'none' : 'flex';
  if (!show) { el.userMenu.classList.remove('open'); return; }
  el.userName.textContent = u.name || u.username || u.email || 'You';
  el.userAvatar.innerHTML = u.picture ? `<img src="${esc(u.picture)}" alt="">` : esc((u.name || u.username || '?')[0].toUpperCase());
}
async function signOut() {
  try {
    await apiPost('/api/auth/logout');
    sess.me = (await api('/api/me')).user;
    audio.pause(); state.queue = []; state.current = -1; sess.started = false;
    setPlayerAvailability(false);
    state.view = 'library'; state.playlist = null; state.playlistTracks = []; state.sharedView = false;
    state.liked.clear(); state.likedOrder = [];
    updateUserChip(); close(el.settingsModal);
    goHome();
    await startApp();
    await Promise.all([loadHistory(), loadRecs(), loadLikes(), loadRecent()]);
  } catch (err) {
    showToast(err.message || 'Could not sign out', 'error');
  }
}

/* ---------- live account status: a ban locks the player out immediately ---------- */
let terminated = false, statusTimer = 0;

function showTerminated(message) {
  if (terminated) return;
  terminated = true;
  // Keep the 15s poll alive: an administrator lifting the ban reloads the player on its own.
  // Stop the audio before anything else so a banned account goes quiet at once.
  try { audio.pause(); } catch (_) {}
  audio.removeAttribute('src');
  try { audio.load(); } catch (_) {}
  state.queue = []; state.current = -1; state.playToken++;
  setPlayerAvailability(false);
  [...document.querySelectorAll('.modal-backdrop.open')].forEach(m => m.classList.remove('open'));
  if (el.settingsModal) el.settingsModal.classList.remove('open');
  if (el.authScreen) el.authScreen.classList.remove('show');
  const text = document.querySelector('#termText');
  if (text && message) text.textContent = message;
  const screen = document.querySelector('#terminatedScreen');
  if (screen) screen.classList.add('show');
  document.title = 'Account terminated · Musify';
}

async function checkAccountStatus() {
  if (document.hidden) return;
  try {
    const r = await fetch('/api/me/status', { cache: 'no-store' });
    if (!r.ok) return;
    const d = await r.json();
    if (d && (d.terminated || d.status === 'banned')) showTerminated(d.message || '');
    else if (terminated) location.reload();   // ban lifted while the lockout screen was up
  } catch (_) {}
}

function startStatusWatch() {
  checkAccountStatus();
  if (!statusTimer) statusTimer = setInterval(checkAccountStatus, 15000);
  // Background tabs are skipped by the poll, so re-check the moment the player is looked at again.
  document.addEventListener('visibilitychange', () => { if (!document.hidden) checkAccountStatus(); });
}

/* The player bar is fixed over the bottom of the app; tell the sidebar how tall it is. */
function syncPlayerHeight() {
  const p = document.querySelector('.player');
  if (p) document.documentElement.style.setProperty('--player-h', p.offsetHeight + 'px');
}
syncPlayerHeight();
window.addEventListener('resize', syncPlayerHeight);
window.addEventListener('load', syncPlayerHeight);

/* ---------- boot ---------- */
async function startApp() {
  await loadPlaylists();
  if (sess.started) { renderLibrary(); return; }
  sess.started = true;
  await loadLibrary();
}

(async () => {
  setTheme(store.get('theme', 'dark'), false);
  setAccent();
  applyBg();
  el.vizBtn.classList.toggle('on', vizOn); el.viz.classList.toggle('on', vizOn);
  if (vizOn) setViz(true);

  try { sess.me = (await api('/api/me')).user; } catch (_) { sess.me = null; }
  startStatusWatch();

  updateUserChip();
  syncPersonal();
  await startApp();
  await Promise.all([loadHistory(), loadRecs(), loadLikes(), loadRecent()]);
})();

'use strict';
/* ---------- Musify 2.0: uploads, covers, sharing, listeners, lyrics, sync ---------- */
const q1 = (s, r = document) => r.querySelector(s);
const qa = (s, r = document) => [...r.querySelectorAll(s)];
let dragFilesDepth = 0;

/* ---- progressive toast (upload percentage) ---- */
function uploadProgressToast(label) {
  const box = q1('#toast-container');
  const t = document.createElement('div');
  t.className = 'uv-alert uv-toast uv-success up-toast';
  t.setAttribute('role', 'status');
  t.innerHTML = UV_ICON + '<div class="up-body"><p></p><div class="up-bar"><i></i></div><div class="up-pct">0%</div></div>';
  t.querySelector('p').textContent = label;
  box.appendChild(t);
  const bar = t.querySelector('.up-bar > i');
  const pct = t.querySelector('.up-pct');
  let gone = false;
  const drop = () => { if (gone) return; gone = true; t.classList.add('leaving'); setTimeout(() => t.remove(), 320); };
  return {
    set(p, text) {
      const v = Math.max(0, Math.min(100, Math.round(p)));
      bar.style.width = v + '%';
      pct.textContent = text || (v + '%');
    },
    label(text) { t.querySelector('p').textContent = text; },
    finish(text) { bar.style.width = '100%'; pct.textContent = '100%'; t.querySelector('p').textContent = text; setTimeout(drop, 2600); },
    fail(text) { t.classList.remove('uv-success'); t.classList.add('uv-error'); t.querySelector('p').textContent = text; pct.textContent = 'Failed'; setTimeout(drop, 4200); }
  };
}

/* ---- drag & drop anywhere ---- */
function isFileDrag(e) { return !!(e.dataTransfer && [...e.dataTransfer.types].includes('Files')); }
window.addEventListener('dragenter', e => {
  if (!isFileDrag(e)) return;
  dragFilesDepth++;
  q1('#dropOverlay').classList.add('show');
});
window.addEventListener('dragover', e => { if (isFileDrag(e)) { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; } });
window.addEventListener('dragleave', e => {
  if (!isFileDrag(e)) return;
  dragFilesDepth = Math.max(0, dragFilesDepth - 1);
  if (!dragFilesDepth) q1('#dropOverlay').classList.remove('show');
});
window.addEventListener('drop', e => {
  if (!isFileDrag(e)) return;
  e.preventDefault(); dragFilesDepth = 0; q1('#dropOverlay').classList.remove('show');
  const files = [...e.dataTransfer.files];
  if (!files.length) return;
  const images = files.filter(f => /^image\//.test(f.type));
  const audio = files.filter(f => /^audio\//.test(f.type) || /\.(mp3|m4a|m4b|aac|wav|ogg|oga|opus|flac|weba|aiff?|wma|alac)$/i.test(f.name));
  if (audio.length) return uploadFiles(audio);
  if (images.length && state.playlist && !state.sharedView) return uploadPlaylistCover(images[0]);
  showToast('Drop audio files to add them — or an image onto a playlist for its cover.', 'warn');
});

/* ---- uploading songs ---- */
let uploadBusy = false;
function uploadFiles(files) {
  if (uploadBusy) { showToast('An upload is already running', 'warn'); return; }
  if (!files || !files.length) return;
  uploadBusy = true;
  const label = files.length === 1 ? 'Uploading “' + files[0].name + '”' : 'Uploading ' + files.length + ' songs';
  const toast = uploadProgressToast(label);
  const fd = new FormData();
  files.forEach(f => fd.append('files', f, f.name));
  if (state.playlist && !state.sharedView) fd.append('playlist', state.playlist.id);
  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/upload');
  xhr.upload.onprogress = e => {
    if (!e.lengthComputable) return;
    const p = e.loaded / e.total * 100;
    toast.set(p * 0.92, Math.round(p) + '% · sending');
  };
  xhr.upload.onload = () => { toast.label('Processing songs…'); toast.set(95, 'Adding to library…'); };
  xhr.onload = async () => {
    uploadBusy = false;
    let d = {}; try { d = JSON.parse(xhr.responseText); } catch (_) {}
    if (xhr.status < 200 || xhr.status >= 300) { toast.fail(d.error || 'Upload failed'); return; }
    const n = d.count || 0;
    toast.finish(n ? 'Added ' + n + ' song' + (n === 1 ? '' : 's') + ' to your library' : 'No songs were added');
    (d.failed || []).slice(0, 2).forEach(f => showToast(f.name + ': ' + f.error, 'error'));
    await loadLibrary();
    loadPlaylists();
    if (state.playlist && !state.sharedView) await openPlaylist(state.playlist);
  };
  xhr.onerror = () => { uploadBusy = false; toast.fail('Upload failed — is the server running?'); };
  xhr.send(fd);
}
q1('#songPick').addEventListener('change', e => { uploadFiles([...e.target.files]); e.target.value = ''; });

/* ---- playlist cover ---- */
function openPlaylistCoverPicker() {
  if (!state.playlist) return;
  q1('#plCoverFile').value = '';
  q1('#plCoverFile').click();
}
q1('#plCoverFile').addEventListener('change', e => {
  const f = e.target.files && e.target.files[0];
  if (f) uploadPlaylistCover(f);
});
async function uploadPlaylistCover(file) {
  if (!state.playlist || state.sharedView) return;
  if (!/^image\//.test(file.type)) { showToast('Pick a JPG, PNG, WEBP or GIF image', 'error'); return; }
  const toast = uploadProgressToast('Uploading playlist cover…');
  toast.set(35, 'Uploading…');
  const fd = new FormData(); fd.append('file', file, file.name);
  try {
    const r = await fetch('/api/playlists/' + state.playlist.id + '/cover', { method: 'POST', body: fd });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || 'Upload failed');
    state.playlist.cover = d.cover;
    el.heroArt.innerHTML = '<img src="' + esc(d.cover) + '" alt="">';
    updatePlaylistChrome();
    loadPlaylists();
    toast.finish('Playlist cover updated');
  } catch (e) { toast.fail(e.message); }
}
q1('#plCoverBtn').addEventListener('click', openPlaylistCoverPicker);

/* ---- privacy + share ---- */
function updatePlaylistChrome() {
  const shared = !!state.sharedView;
  const canManage = !!state.playlist && !shared;
  if (el.playlistActions) {
    el.playlistActions.style.display = canManage ? '' : 'none';
    if (!canManage) el.playlistActions.open = false;
  }
  ['plCoverBtn', 'plShareBtn', 'plPrivacyBtn', 'plRename', 'plDelete'].forEach(id => {
    const b = document.getElementById(id);
    if (b) b.style.display = canManage ? '' : 'none';
  });
  if (el.playAllBtn) el.playAllBtn.style.display = '';
  const pill = q1('#playlistHero .priv-pill');
  if (state.playlist && !shared) {
    let p = pill;
    if (!p) { p = document.createElement('span'); p.className = 'priv-pill'; el.heroTitle.insertAdjacentElement('afterend', p); }
    const pub = state.playlist.public !== false;
    p.className = 'priv-pill' + (pub ? ' pub' : '');
    p.textContent = pub ? (state.playlist.share_id ? 'Public · link active' : 'Public') : 'Private';
    const btn = q1('#plPrivacyBtn');
    if (btn) btn.innerHTML = '<span class="side-ico" style="font-size:18px">' + (pub ? 'lock' : 'public') + '</span>' + (pub ? 'Make private' : 'Make public');
    if (!el.heroArt.querySelector('.art-change')) {
      const b = document.createElement('button');
      b.className = 'art-change'; b.title = 'Upload a playlist cover';
      b.innerHTML = '<span class="side-ico" style="font-size:18px">photo_camera</span>';
      b.addEventListener('click', e => { e.stopPropagation(); openPlaylistCoverPicker(); });
      el.heroArt.appendChild(b);
    }
  } else if (pill) pill.remove();
}

async function togglePrivacy(want) {
  if (!state.playlist) return null;
  const target = typeof want === 'boolean' ? want : !(state.playlist.public !== false);
  const d = await apiPatch('/api/playlists/' + state.playlist.id, { public: target });
  state.playlist.public = !!d.public;
  if (!d.public) state.playlist.share_id = null;
  updatePlaylistChrome();
  loadPlaylists();
  showToast(d.public ? 'Playlist is public — anyone with the link can listen' : 'Playlist is private — the link no longer works');
  return d;
}
q1('#plPrivacyBtn').addEventListener('click', async () => {
  if (!state.playlist) return;
  try { await togglePrivacy(); } catch (e) { showToast(e.message, 'error'); }
});

async function sharePlaylist() {
  if (!state.playlist) return;
  try {
    const d = await apiPost('/api/playlists/' + state.playlist.id + '/share');
    state.playlist.public = true; state.playlist.share_id = d.share_id;
    updatePlaylistChrome(); loadPlaylists();
    const url = location.origin + '/p/' + d.share_id;
    q1('#shareUrl').value = url;
    q1('#shareNote').textContent = 'Link active. Switch to private any time — the link stops working immediately.';
    q1('#sharePrivate').textContent = 'Make private';
    open(q1('#shareModal'));
  } catch (e) { showToast(e.message, 'error'); }
}
q1('#plShareBtn').addEventListener('click', sharePlaylist);
q1('#shareCopy').addEventListener('click', async () => {
  const v = q1('#shareUrl').value;
  try { await navigator.clipboard.writeText(v); showToast('Link copied to clipboard'); }
  catch (_) { q1('#shareUrl').select(); document.execCommand('copy'); showToast('Link copied'); }
});
q1('#shareOpen').addEventListener('click', () => { const v = q1('#shareUrl').value; if (v) window.open(v, '_blank', 'noopener'); });
q1('#sharePrivate').addEventListener('click', async () => {
  try { await togglePrivacy(false); close(q1('#shareModal')); } catch (e) { showToast(e.message, 'error'); }
});
q1('#shareDone').addEventListener('click', () => close(q1('#shareModal')));
q1('#shareClose').addEventListener('click', () => close(q1('#shareModal')));

/* ---- listeners ---- */
function setLibraryChrome(on) {
  const head = q1('.list-head');
  if (head) head.style.display = on ? '' : 'none';
  el.tracks.style.display = on ? '' : 'none';
  if (on) {
    if (state.recent && state.recent.length && el.recentPanel) el.recentPanel.style.display = '';
    if (state.recs && state.recs.length && el.recPanel) el.recPanel.style.display = '';
    if (el.upNextPanel && state.queue.length) el.upNextPanel.style.display = '';
  } else {
    ['recPanel', 'recentPanel', 'upNextPanel'].forEach(id => { const n = document.getElementById(id); if (n) n.style.display = 'none'; });
  }
}
function hidePeople() {
  const w = q1('#peopleWrap');
  if (w) w.style.display = 'none';
}

async function showPeople() {
  state.sharedView = false; state.view = 'people';
  state.playlist = null; state.playlistTracks = [];
  setNav(null); toggleSidebar(false);
  el.playlistHero.style.display = 'none';
  el.onlineWrap.style.display = 'none';
  el.lyricsWrap.style.display = 'none';
  q1('#peopleWrap').style.display = 'block';
  q1('#peopleResults').style.display = '';
  q1('#personPane').style.display = 'none';
  el.topTitle.textContent = 'Listeners';
  setLibraryChrome(false);
  updatePlaylistChrome();
  const input = q1('#peopleSearch');
  searchPeople(input.value.trim());
  setTimeout(() => input.focus(), 80);
}
let peopleTimer = null;
q1('#peopleSearch').addEventListener('input', e => {
  clearTimeout(peopleTimer);
  const v = e.target.value;
  peopleTimer = setTimeout(() => searchPeople(v.trim()), 220);
});
function personAvatar(p, size) {
  if (p.picture) return '<img src="' + esc(p.picture) + '" alt="" onerror="this.remove()">';
  return '<span style="font-size:' + Math.round(size / 2.2) + 'px;color:#fff">' + esc((p.name || p.username || '?')[0].toUpperCase()) + '</span>';
}
async function searchPeople(q) {
  const box = q1('#peopleResults');
  box.innerHTML = '<div class="empty-people">Searching listeners…</div>';
  try {
    const d = await api('/api/people?q=' + encodeURIComponent(q || ''));
    const people = d.people || [];
    q1('#peopleSub').textContent = people.length ? people.length + ' listener' + (people.length === 1 ? '' : 's') : '';
    if (!people.length) {
      box.innerHTML = q
        ? '<div class="empty-people"><b>No listener called “' + esc(q) + '”</b><br>Usernames are set in Settings → Profile.</div>'
        : '<div class="empty-people"><b>No public listeners yet.</b><br>Set a username in Settings → Profile and share a playlist to show up here.</div>';
      return;
    }
    box.innerHTML = '';
    people.forEach(p => {
      const card = document.createElement('button');
      card.className = 'person-card'; card.type = 'button';
      card.innerHTML = '<div class="avatar">' + personAvatar(p, 52) + '</div><div class="person-meta"><div class="person-name"></div><div class="person-sub"></div></div>';
      card.querySelector('.person-name').textContent = p.name || p.username;
      card.querySelector('.person-sub').textContent = '@' + p.username + ' · ' + (p.playlists || 0) + ' public playlist' + (p.playlists === 1 ? '' : 's');
      card.addEventListener('click', () => openPerson(p.username));
      box.appendChild(card);
    });
  } catch (e) {
    box.innerHTML = '<div class="empty-people">' + esc(e.message) + '</div>';
  }
}

async function openPerson(username) {
  const box = q1('#peopleResults');
  const pane = q1('#personPane');
  box.style.display = 'none';
  pane.style.display = 'block';
  pane.innerHTML = '<div class="empty-people">Loading profile…</div>';
  try {
    const d = await api('/api/people/' + encodeURIComponent(username));
    const p = d.person || {};
    pane.innerHTML = '';
    const head = document.createElement('div');
    head.className = 'profile-block';
    head.innerHTML = '<div class="avatar" style="width:76px;height:76px">' + personAvatar(p, 76) + '</div>' +
      '<div style="min-width:0"><div class="now-title" style="font-size:22px"></div><div class="t-artist"></div></div>' +
      '<button class="btn btn-ghost" id="personBack" style="margin-left:auto"><span class="side-ico">arrow_back</span>Back</button>';
    head.querySelector('.now-title').textContent = p.name || p.username;
    head.querySelector('.t-artist').textContent = '@' + p.username + ' · ' + (d.playlists || []).length + ' public playlist' + ((d.playlists || []).length === 1 ? '' : 's');
    pane.appendChild(head);
    const grid = document.createElement('div');
    grid.className = 'people-grid';
    grid.style.marginTop = '18px';
    if (!(d.playlists || []).length) {
      grid.innerHTML = '<div class="empty-people">No public playlists yet.</div>';
    }
    (d.playlists || []).forEach(pl => {
      const c = document.createElement('button');
      c.type = 'button'; c.className = 'pl-card';
      c.innerHTML = '<div class="pc-art">' + (pl.cover ? '<img src="' + esc(pl.cover) + '" alt="" onerror="this.remove()">' : '<span class="side-ico">' + esc(pl.icon || 'queue_music') + '</span>') + '</div>' +
        '<div class="t"></div><div class="s"></div>';
      c.querySelector('.t').textContent = pl.name;
      c.querySelector('.s').textContent = pl.count + ' song' + (pl.count === 1 ? '' : 's');
      c.addEventListener('click', () => openShared(pl.share_id));
      grid.appendChild(c);
    });
    pane.appendChild(grid);
    q1('#personBack').addEventListener('click', () => { pane.style.display = 'none'; box.style.display = ''; });
  } catch (e) {
    pane.innerHTML = '<div class="empty-people">' + esc(e.message) + ' <button class="btn btn-ghost" id="personBack">Back</button></div>';
    const b = q1('#personBack'); if (b) b.addEventListener('click', () => { pane.style.display = 'none'; box.style.display = ''; });
  }
}

async function openShared(sid) {
  const d = await api('/api/share/' + encodeURIComponent(sid));
  hideAuth(); hidePeople();
  state.sharedView = true; state.view = 'shared';
  state.playlist = null; state.playlistTracks = [];
  state.sharedTracks = (d.tracks || []).map(normalize);
  setLibraryChrome(true);
  el.playlistHero.style.display = 'block';
  el.heroTitle.textContent = d.playlist.name;
  el.heroArt.innerHTML = d.playlist.cover
    ? '<img src="' + esc(d.playlist.cover) + '" alt="">'
    : '<span class="side-ico" style="font-size:64px;color:var(--accent)">' + esc(d.playlist.icon || 'queue_music') + '</span>';
  el.heroMeta.textContent = d.count + ' song' + (d.count === 1 ? '' : 's') + ' · shared by ' + ((d.owner && (d.owner.name || d.owner.username)) || 'a listener');
  el.onlineWrap.style.display = 'none';
  el.lyricsWrap.style.display = 'none';
  el.topTitle.textContent = d.playlist.name;
  el.tracks.classList.add('playlist-view');
  updatePlaylistChrome();
  renderTracks();
  document.title = d.playlist.name + ' · Musify';
  try { history.replaceState({}, '', '/p/' + sid); } catch (_) {}
}

/* ---- lyrics ---- */
let lyricsTrackRef = null;
async function openLyrics(t) {
  const track = t || state.queue[state.current] || null;
  if (!track || !track.path) { showToast('Play a song first — then tap Lyrics', 'warn'); return; }
  lyricsTrackRef = track;
  q1('#lyricsTitle').textContent = track.title || track.name || 'Lyrics';
  q1('#lyricsArtist').textContent = track.artist || 'Unknown artist';
  q1('#lyricsArt').innerHTML = track.cover ? '<img src="' + esc(track.cover) + '" alt="">' : discSVG(hueFor(track.name || track.title || 'x'));
  q1('#lyricsSource').textContent = '';
  const body = q1('#lyricsBody');
  body.innerHTML = '<div class="lyr-load">Looking up lyrics for “' + esc(track.title) + '”…</div>';
  open(q1('#lyricsModal'));
  try {
    const d = await api('/api/lyrics?path=' + encodeURIComponent(track.path));
    if (lyricsTrackRef !== track) return;
    if (!d.found) {
      body.innerHTML = '<div class="lyr-miss"><b>No lyrics found</b><br>Musify looked up “' + esc(track.title) + '”' +
        (track.artist ? ' by ' + esc(track.artist) : '') + ' and could not find a match.<br><br>Tip: drop a matching <b>.lrc</b> file next to the song and it shows up here.';
      q1('#lyricsSource').textContent = 'Not available';
      return;
    }
    const clean = String(d.lyrics || '').replace(/\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]/g, '').replace(/\n{3,}/g, '\n\n').trim();
    body.textContent = clean || 'Empty lyrics file.';
    q1('#lyricsSource').textContent = d.source === 'file' ? 'From the .lrc file next to the song' : 'Found on lrclib.net';
  } catch (e) {
    if (lyricsTrackRef === track) body.innerHTML = '<div class="lyr-miss">' + esc(e.message) + '</div>';
  }
}
q1('#lyricsBtn').addEventListener('click', () => openLyrics());
q1('#lyricsClose').addEventListener('click', () => close(q1('#lyricsModal')));

/* ---- now playing view: synced lyrics + artist card ---- */
const npCache = new Map();
let npTrackRef = null, npLp = { lines: [], idx: -1, synced: false };

function npIsOpen() {
  const app = document.querySelector('.app');
  return !!(app && app.classList.contains('np-open'));
}

/* LRC / lrclib synced text -> [{ t: seconds | null, text }] */
function parseLrc(text) {
  const rx = /\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]/g;
  const out = [];
  String(text || '').split(/\r?\n/).forEach(raw => {
    const stamps = Array.from(raw.matchAll(rx));
    const body = raw.replace(rx, '').trim();
    if (!stamps.length) { if (body) out.push({ t: null, text: body }); return; }
    stamps.forEach(m => out.push({
      t: Number(m[1]) * 60 + Number(m[2]) + (m[3] ? Number('0.' + m[3]) : 0),
      text: body || '♪'
    }));
  });
  return out;
}

function renderNpLyrics(d) {
  const body = el.npBody;
  if (!body) return;
  body.innerHTML = '';
  npLp = { lines: [], idx: -1, synced: false };
  if (el.npSource) el.npSource.textContent = d && d.found ? (d.source === 'file' ? 'from the .lrc file' : 'lrclib.net') : '';
  if (!d || !d.found) {
    const m = document.createElement('div');
    m.className = 'np-msg';
    m.textContent = 'No lyrics found for this song. Drop a matching .lrc file next to it and they show up here.';
    body.appendChild(m);
    return;
  }
  const lines = parseLrc(d.lyrics);
  if (!lines.some(l => l.t !== null && isFinite(l.t))) {          // plain text lyrics: no sync
    const p = document.createElement('div');
    p.className = 'np-line on';
    p.style.whiteSpace = 'pre-wrap';
    p.textContent = lines.map(l => l.text).join('\n') || 'Empty lyrics file.';
    body.appendChild(p);
    return;
  }
  npLp.lines = lines.map(l => (l.t === null ? -1 : l.t));
  npLp.synced = true;
  lines.forEach(l => {
    const row = document.createElement('div');
    row.className = 'np-line';
    row.textContent = l.text;
    if (l.t !== null) row.addEventListener('click', () => {
      audio.currentTime = l.t;
      if (audio.paused) audio.play().catch(() => {});
    });
    body.appendChild(row);
  });
  npSync(true);
}

/* follow playback: highlight the line that is playing and keep it centred */
function npSync(force) {
  if (!el.npBody || !npLp.synced) return;
  const cur = audio.currentTime || 0;
  let i = -1;
  for (let k = 0; k < npLp.lines.length; k++) { if (npLp.lines[k] <= cur + 0.2) i = k; else break; }
  if (i === npLp.idx && !force) return;
  npLp.idx = i;
  const rows = el.npBody.children;
  for (let k = 0; k < rows.length; k++) rows[k].classList.toggle('on', k === i);
  if (i >= 0 && rows[i]) {
    const box = el.npBody, row = rows[i];
    box.scrollTo({ top: Math.max(0, row.offsetTop - box.clientHeight / 2 + row.offsetHeight / 2), behavior: 'smooth' });
  }
}

function npAbout(t) {
  const box = el.npAbout;
  if (!box) return;
  box.innerHTML = '';
  const artist = (t.artist || '').trim();
  const mine = artist ? state.tracks.filter(x => String(x.artist || '').trim().toLowerCase() === artist.toLowerCase()) : [];
  const label = document.createElement('div');
  label.className = 'np-card-label';
  label.textContent = 'About the artist';
  box.appendChild(label);
  const pic = document.createElement('div');
  pic.className = 'np-about-img';
  pic.innerHTML = t.cover ? '<img src="' + esc(t.cover) + '" alt="" onerror="this.remove()">' : discSVG(hueFor(artist || t.name || 'x'));
  box.appendChild(pic);
  const nm = document.createElement('div');
  nm.className = 'np-about-name';
  nm.textContent = artist || 'Unknown artist';
  box.appendChild(nm);
  const sub = document.createElement('div');
  sub.className = 'np-about-sub';
  sub.textContent = mine.length
    ? mine.length + ' song' + (mine.length === 1 ? '' : 's') + ' in your library' + (t.album ? ' · ' + t.album : '')
    : (t.album || 'Playing from a recommendation');
  box.appendChild(sub);
  if (mine.length) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'np-about-play';
    const ic = document.createElement('span');
    ic.className = 'side-ico';
    ic.textContent = 'play_arrow';
    b.appendChild(ic);
    b.appendChild(document.createTextNode('Play artist'));
    b.addEventListener('click', () => { state.queue = mine.slice(); playIndex(0); });
    box.appendChild(b);
  } else {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'np-about-play';
    const ic = document.createElement('span');
    ic.className = 'side-ico';
    ic.textContent = 'search';
    b.appendChild(ic);
    b.appendChild(document.createTextNode('Find more songs'));
    b.addEventListener('click', () => { if (artist) { el.search.value = artist; runSearch(true); } });
    box.appendChild(b);
  }
}

async function npSong(t) {
  if (!el.npPanel || !t) return;
  npTrackRef = t;
  el.npTitle.textContent = t.title || 'Unknown';
  el.npArtist.textContent = t.artist || 'Unknown artist';
  el.npArt.innerHTML = t.cover ? '<img src="' + esc(t.cover) + '" alt="">' : discSVG(hueFor(t.name || t.title || 'x'));
  npAbout(t);
  const cached = npCache.get(t.path);
  if (cached) { renderNpLyrics(cached); return; }
  npLp = { lines: [], idx: -1, synced: false };
  el.npBody.innerHTML = '<div class="np-msg">Looking up lyrics…</div>';
  if (el.npSource) el.npSource.textContent = '';
  try {
    const d = await api('/api/lyrics?path=' + encodeURIComponent(t.path));
    if (npTrackRef !== t) return;
    npCache.set(t.path, d);
    renderNpLyrics(d);
  } catch (e) {
    if (npTrackRef === t) el.npBody.innerHTML = '<div class="np-msg">' + esc(e.message) + '</div>';
  }
}

function npIdle() {
  npTrackRef = null;
  npLp = { lines: [], idx: -1, synced: false };
  if (el.npTitle) el.npTitle.textContent = 'Nothing playing';
  if (el.npArtist) el.npArtist.textContent = 'Pick a song to see its lyrics';
  if (el.npArt) el.npArt.innerHTML = discSVG(145);
  if (el.npSource) el.npSource.textContent = '';
  if (el.npBody) el.npBody.innerHTML = '<div class="np-msg">Play a song and its lyrics appear here, in sync with the music.</div>';
  const box = el.npAbout;
  if (!box) return;
  box.innerHTML = '';
  const label = document.createElement('div');
  label.className = 'np-card-label';
  label.textContent = 'About the artist';
  box.appendChild(label);
  const msg = document.createElement('div');
  msg.className = 'np-msg';
  msg.style.color = 'var(--text-2)';
  msg.textContent = 'The artist behind the song you are playing shows up here.';
  box.appendChild(msg);
}

function npShow(on) {
  const app = document.querySelector('.app');
  if (!app) return;
  const want = on == null ? !app.classList.contains('np-open') : !!on;
  app.classList.toggle('np-open', want);
  if (el.npBtn) el.npBtn.classList.toggle('on', want);
  if (!want) return;
  const t = state.queue[state.current];
  if (t) npSong(t); else npIdle();
  npSync(true);
}

if (el.npBtn) el.npBtn.addEventListener('click', () => npShow());
if (el.npClose) el.npClose.addEventListener('click', () => npShow(false));
q1('#detailLyrics').addEventListener('click', () => { if (detailTrack) openLyrics(detailTrack); });
q1('#detailCover').addEventListener('click', async () => {
  if (!detailTrack) return;
  showToast('Looking for cover art…', 'info');
  try {
    const d = await apiPost('/api/art/fetch', { path: detailTrack.path });
    showToast(d.message || (d.found ? 'Cover art added' : 'No artwork found'), d.found ? 'ok' : 'warn');
    if (d.found) { close(q1('#detailModal')); await loadLibrary(); }
  } catch (e) { showToast(e.message, 'error'); }
});

/* ---- sync between devices ---- */
q1('#syncNow').addEventListener('click', async () => {
  try {
    const d = await api('/api/sync/status');
    await loadPlaylists(); loadLikes(); loadRecent(); loadLibrary();
    showToast('Synced — ' + d.playlists + ' playlist(s), ' + d.likes + ' like(s), ' + d.songs + ' song(s)');
  } catch (e) { showToast(e.message, 'error'); }
});
q1('#syncExport').addEventListener('click', async () => {
  try {
    const d = await api('/api/sync/export');
    const blob = new Blob([JSON.stringify(d.bundle, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'musify-backup-' + new Date().toISOString().slice(0, 10) + '.json';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 3000);
    showToast('Backup downloaded — import it on your other device');
  } catch (e) { showToast(e.message, 'error'); }
});
q1('#syncImport').addEventListener('click', () => q1('#syncFile').click());
q1('#syncFile').addEventListener('change', async e => {
  const f = e.target.files && e.target.files[0];
  e.target.value = '';
  if (!f) return;
  const toast = uploadProgressToast('Reading backup…');
  toast.set(40, 'Reading…');
  try {
    const bundle = JSON.parse(await f.text());
    toast.set(70, 'Syncing…');
    const d = await apiPost('/api/sync/import', { bundle });
    toast.finish(d.message || 'Sync complete');
    await loadPlaylists(); loadLikes(); loadLibrary();
  } catch (err) { toast.fail('Could not import: ' + err.message); }
});

/* ---- install / PWA ---- */
let installEvt = null;
window.addEventListener('beforeinstallprompt', e => { e.preventDefault(); installEvt = e; });
function installApp() {
  if (installEvt) { installEvt.prompt(); installEvt = null; return; }
  if (window.matchMedia && matchMedia('(display-mode: standalone)').matches) { showToast('Musify is already installed on this device'); return; }
  showToast('iPhone: Share → Add to Home Screen. Android/Chrome: ⋮ → Install app. Sign in and your library follows.', 'info');
}
if ('serviceWorker' in navigator && location.protocol !== 'file:') {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}

/* ---- deep link: /p/<share id> ---- */
let deepTries = 0;
(async function deepLink() {
  const m = location.pathname.match(/^\/p\/([A-Za-z0-9]+)/);
  if (!m) return;
  const go = async () => {
    try {
      if ((!sess.started || state.loading) && deepTries++ < 60) return setTimeout(go, 250);
      await openShared(m[1]);
    } catch (e) { showToast(e.message, 'error'); }
  };
  go();
})();

/* new modals close on backdrop click or Escape */
['#lyricsModal', '#shareModal'].forEach(sel => {
  const m = q1(sel);
  m.addEventListener('click', e => { if (e.target === m) close(m); });
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') { close(q1('#lyricsModal')); close(q1('#shareModal')); }
});

