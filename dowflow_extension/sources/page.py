"""Minimal local UI for the native Source Manager.

The page is served by the same loopback FastAPI addon as the rest of DowFlow.
All writes go through the `/api/sources` and `/api/collections` endpoints, so the
UI never receives a Debrid token.
"""

from __future__ import annotations

SOURCES_PAGE = """<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" type="image/png" href="/icon.png">
<title>Source Manager · DowFlow</title>
<style>
:root { color-scheme:dark; --bg:#0c1017; --card:#151c27; --line:#263244;
        --text:#e8eef7; --muted:#91a1b8; --accent:#59b7ff; --ok:#4ade80; --bad:#fb7185; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--text);
       font:15px/1.5 system-ui,"Segoe UI",sans-serif; }
main { max-width:1120px; margin:0 auto; padding:32px 22px 70px; }
h1 { font-size:28px; margin:0 0 4px; letter-spacing:-.02em; }
h2 { font-size:17px; margin:0 0 12px; }
a { color:var(--accent); text-decoration:none; }
p { color:var(--muted); margin:6px 0; }
.card { background:var(--card); border:1px solid var(--line); border-radius:12px;
        padding:16px 18px; margin-top:14px; }
.row { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:12px; }
label { display:block; color:var(--muted); font-size:13px; margin:10px 0 5px; }
input,textarea,select { width:100%; background:#0a0f16; color:var(--text);
  border:1px solid var(--line); border-radius:8px; padding:9px 10px;
  font:14px ui-monospace,Consolas,monospace; }
textarea { min-height:110px; resize:vertical; }
button { background:var(--accent); color:#06111d; border:0; border-radius:8px;
         padding:9px 14px; font-weight:600; cursor:pointer; }
button.secondary { background:#1b2534; color:var(--text); border:1px solid var(--line); }
button.danger { background:#3a1620; color:var(--bad); border:1px solid #5c1e2a; }
button:disabled { opacity:.45; cursor:not-allowed; }
table { width:100%; border-collapse:collapse; margin-top:12px; font-size:13px; }
th,td { text-align:left; vertical-align:top; padding:9px 8px;
        border-bottom:1px solid var(--line); }
th { color:var(--muted); font-weight:600; }
code { color:#b7d7ff; }
.pill { display:inline-block; border:1px solid var(--line); border-radius:999px;
        padding:2px 9px; color:var(--muted); font-size:12px; }
.pill.ok { color:var(--ok); border-color:#1e5c34; background:#0f2418; }
.pill.bad { color:var(--bad); border-color:#5c1e2a; background:#241014; }
.message { margin-top:10px; min-height:20px; color:var(--muted); }
.message.bad { color:var(--bad); }
.links { margin-top:10px; word-break:break-all;
         font:12px/1.6 ui-monospace,Consolas,monospace; color:#b7d7ff; }
.link-row { border-top:1px solid var(--line); padding:10px 0; display:grid;
            grid-template-columns:minmax(0,1fr) auto; gap:10px; align-items:start; }
.link-path { color:var(--text); font-family:system-ui,"Segoe UI",sans-serif;
             font-size:13px; overflow-wrap:anywhere; }
.link-url { color:#8fb8e8; margin-top:3px; overflow-wrap:anywhere; }
.link-actions { display:flex; flex-wrap:wrap; gap:5px; justify-content:flex-end; }
.link-actions button { padding:5px 9px; font-size:12px; }
.actions { display:flex; flex-wrap:wrap; gap:6px; }
.small { font-size:12px; color:var(--muted); }
.topbar { display:flex; flex-wrap:wrap; align-items:center; gap:10px; margin:12px 0; }
.spacer { flex:1; }
</style>
</head>
<body>
<main>
  <div class="topbar">
    <div>
      <h1>Source Manager</h1>
      <p>Magnets et hashes locaux, dédupliqués par infohash. Les clés Debrid restent dans la configuration DowFlow.</p>
    </div>
    <div class="spacer"></div>
    <a class="pill" href="/dowflow/config">Configuration</a>
    <a class="pill" href="/">Accueil</a>
  </div>

  <div class="card">
    <div class="topbar">
      <h2 style="margin:0">État</h2>
      <span id="status-pill" class="pill">chargement…</span>
    </div>
    <p id="status-text" class="small"></p>
  </div>

  <div class="card">
    <h2>Importer des sources</h2>
    <p class="small">Colle des magnets ou des hashes SHA-1, un par ligne (ou séparés par des espaces). Les doublons sont fusionnés, pas dupliqués.</p>
    <textarea id="import-text" placeholder="magnet:?xt=urn:btih:…&#10;0123456789abcdef0123456789abcdef01234567"></textarea>
    <div class="row">
      <div>
        <label for="import-file">Fichier .torrent</label>
        <input type="file" id="import-file" accept=".torrent,application/x-bittorrent">
      </div>
      <div style="align-self:end">
        <button id="import-file-button" class="secondary" type="button">Importer le fichier</button>
      </div>
    </div>
    <div class="row">
      <div>
        <label for="import-provider">Débrideur associé (optionnel)</label>
        <select id="import-provider">
          <option value="">Défaut de la configuration</option>
          <option value="realdebrid">Real-Debrid</option>
          <option value="alldebrid">AllDebrid</option>
          <option value="torbox">TorBox</option>
        </select>
      </div>
      <div style="align-self:end">
        <button id="import-button" type="button">Importer</button>
      </div>
    </div>
    <div id="import-message" class="message"></div>
  </div>

  <div class="card">
    <div class="topbar">
      <h2 style="margin:0">Sources</h2>
      <div class="spacer"></div>
      <label for="source-filter" style="margin:0">Collection</label>
      <select id="source-filter" style="width:auto;min-width:160px">
        <option value="">Toutes</option>
      </select>
      <button id="refresh-button" class="secondary" type="button">Rafraîchir</button>
    </div>
    <div id="sources-message" class="message"></div>
    <table>
      <thead><tr><th>Nom</th><th>Infohash</th><th>Fichiers</th><th>Liens</th><th>Actions</th></tr></thead>
      <tbody id="sources-body"><tr><td colspan="5" class="small">Chargement…</td></tr></tbody>
    </table>
    <div id="links-output" class="links"></div>
  </div>

  <div class="card">
    <h2>Collections</h2>
    <div class="row">
      <div><label for="collection-name">Nom</label><input id="collection-name" placeholder="À regarder"></div>
      <div><label for="collection-description">Description</label><input id="collection-description" placeholder="Optionnelle"></div>
      <div style="align-self:end"><button id="collection-button" type="button">Créer</button></div>
    </div>
    <div id="collections-message" class="message"></div>
    <table>
      <thead><tr><th>Collection</th><th>Sources</th><th>Actions</th></tr></thead>
      <tbody id="collections-body"><tr><td colspan="3" class="small">Chargement…</td></tr></tbody>
    </table>
  </div>

  <p class="footer small">DowFlow $version · stockage local uniquement · les URL débridées sont temporaires.</p>
</main>
<script>
function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, function (char) {
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char];
  });
}
function text(id, value, kind) {
  var node = document.getElementById(id);
  if (!node) return;
  node.textContent = value || '';
  node.className = 'message' + (kind ? ' ' + kind : '');
}
async function api(path, options) {
  var response = await fetch(path, options || {});
  var data = {};
  try { data = await response.json(); } catch (error) { data = {}; }
  if (!response.ok) {
    throw new Error(data.detail || ('HTTP ' + response.status));
  }
  return data;
}
var state = { status: null, sources: [], collections: [], players: {} };

function renderStatus(data) {
  state.status = data;
  var pill = document.getElementById('status-pill');
  pill.textContent = data.enabled ? 'actif' : 'désactivé';
  pill.className = 'pill ' + (data.enabled ? 'ok' : 'bad');
  document.getElementById('status-text').textContent =
    'Débrideur : ' + data.provider +
    ' · configurés : ' + ((data.configured_providers || []).join(', ') || 'aucun') +
    ' · ' + (data.stats ? data.stats.sources + ' source(s), ' + data.stats.collections + ' collection(s)' : '');
}

function renderLinks(files) {
  var box = document.getElementById('links-output');
  box.textContent = '';
  if (!files || !files.length) {
    box.textContent = 'Aucun lien vidéo débridé pour cette source.';
    return;
  }
  for (var i = 0; i < files.length; i += 1) {
    let file = files[i] || {};
    if (!file.url) continue;
    var row = document.createElement('div');
    row.className = 'link-row';
    var info = document.createElement('div');
    var path = document.createElement('div');
    path.className = 'link-path';
    path.textContent = file.path || ('Fichier ' + (i + 1));
    var url = document.createElement('div');
    url.className = 'link-url';
    url.textContent = file.url;
    info.appendChild(path);
    info.appendChild(url);
    var actions = document.createElement('div');
    actions.className = 'link-actions';
    ['vlc', 'mpv'].forEach(function (player) {
      var availability = state.players[player] || {};
      if (!availability.available) return;
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'secondary';
      button.textContent = player.toUpperCase();
      button.title = 'Ouvrir ce lien dans ' + player.toUpperCase();
      button.addEventListener('click', function () {
        openExternal(player, file.url);
      });
      actions.appendChild(button);
    });
    row.appendChild(info);
    row.appendChild(actions);
    box.appendChild(row);
  }
  if (!box.childNodes.length) {
    box.textContent = 'Installe VLC ou MPV pour ouvrir les liens débridés dans un lecteur externe.';
  }
}

async function openExternal(player, url) {
  text('sources-message', 'Ouverture dans ' + player.toUpperCase() + '…');
  try {
    await api('/api/player/launch', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({player: player, url: url})
    });
    text('sources-message', 'Lien ouvert dans ' + player.toUpperCase() + '.');
  } catch (error) {
    text('sources-message', error.message, 'bad');
  }
}

function collectionOptions(selected) {
  var html = '<option value="">—</option>';
  for (var i = 0; i < state.collections.length; i += 1) {
    var item = state.collections[i];
    html += '<option value="' + item.id + '"' + (String(selected) === String(item.id) ? ' selected' : '') + '>' +
      esc(item.name) + '</option>';
  }
  return html;
}

function renderSources(sources) {
  state.sources = sources;
  var body = document.getElementById('sources-body');
  if (!sources.length) {
    body.innerHTML = '<tr><td colspan="5" class="small">Aucune source. Importe un magnet pour commencer.</td></tr>';
    return;
  }
  var html = '';
  for (var i = 0; i < sources.length; i += 1) {
    var item = sources[i];
    html += '<tr>' +
      '<td><strong>' + esc(item.display_name) + '</strong><div class="small">' + esc(item.magnet_uri.slice(0, 110)) + '…</div></td>' +
      '<td><code>' + esc(item.infohash.slice(0, 12)) + '…</code></td>' +
      '<td>' + item.file_count + ' <span class="small">(' + item.video_count + ' vidéo)</span></td>' +
      '<td>' + item.link_count + '</td>' +
      '<td><div class="actions">' +
        '<button type="button" data-action="resolve" data-id="' + item.id + '">Débrider</button>' +
        '<button type="button" class="secondary" data-action="add" data-id="' + item.id + '">Collection</button>' +
        '<button type="button" class="danger" data-action="delete" data-id="' + item.id + '">Supprimer</button>' +
      '</div></td>' +
    '</tr>';
  }
  body.innerHTML = html;
}

function renderCollections(collections) {
  state.collections = collections;
  var body = document.getElementById('collections-body');
  var filter = document.getElementById('source-filter');
  var selected = filter.value;
  var filterHtml = '<option value="">Toutes</option>';
  if (!collections.length) {
    body.innerHTML = '<tr><td colspan="3" class="small">Aucune collection.</td></tr>';
  } else {
    var html = '';
    for (var i = 0; i < collections.length; i += 1) {
      var item = collections[i];
      filterHtml += '<option value="' + item.id + '">' + esc(item.name) + '</option>';
      html += '<tr><td><strong>' + esc(item.name) + '</strong><div class="small">' + esc(item.description) + '</div></td>' +
        '<td>' + item.source_count + '</td>' +
        '<td><div class="actions">' +
          '<button type="button" class="danger" data-collection-action="delete" data-id="' + item.id + '">Supprimer</button>' +
        '</div></td></tr>';
    }
    body.innerHTML = html;
  }
  filter.innerHTML = filterHtml;
  filter.value = selected;
}

async function refresh() {
  try {
    var status = await api('/api/sources/status');
    renderStatus(status);
    if (!status.enabled) {
      text('sources-message', 'Active le Source Manager dans la configuration pour importer des sources.', 'bad');
      document.getElementById('sources-body').innerHTML = '<tr><td colspan="5" class="small">Source Manager désactivé.</td></tr>';
      document.getElementById('collections-body').innerHTML = '<tr><td colspan="3" class="small">Source Manager désactivé.</td></tr>';
      return;
    }
    var filter = document.getElementById('source-filter').value;
    var query = filter ? '?collection_id=' + encodeURIComponent(filter) : '';
    var results = await Promise.all([
      api('/api/sources' + query),
      api('/api/collections'),
      api('/api/player/status')
    ]);
    state.players = results[2].players || {};
    renderCollections(results[1].collections || []);
    renderSources(results[0].sources || []);
    text('sources-message', '');
  } catch (error) {
    text('sources-message', error.message, 'bad');
  }
}

document.getElementById('refresh-button').addEventListener('click', refresh);
document.getElementById('source-filter').addEventListener('change', refresh);

document.getElementById('import-file-button').addEventListener('click', async function () {
  var input = document.getElementById('import-file');
  var file = input.files && input.files[0];
  if (!file) { text('import-message', 'Choisis un fichier .torrent.', 'bad'); return; }
  text('import-message', 'Lecture du torrent…');
  try {
    var buffer = await file.arrayBuffer();
    var response = await fetch('/api/sources/torrent', {
      method: 'POST',
      headers: {'Content-Type': 'application/x-bittorrent'},
      body: buffer
    });
    var data = {};
    try { data = await response.json(); } catch (error) { data = {}; }
    if (!response.ok) throw new Error(data.detail || ('HTTP ' + response.status));
    text('import-message', data.created ? 'Torrent importé.' : 'Torrent déjà présent (dédupliqué).', '');
    input.value = '';
    await refresh();
  } catch (error) {
    text('import-message', error.message, 'bad');
  }
});

document.getElementById('import-button').addEventListener('click', async function () {
  var textarea = document.getElementById('import-text');
  var provider = document.getElementById('import-provider').value;
  if (!textarea.value.trim()) { text('import-message', 'Colle au moins un magnet ou hash.', 'bad'); return; }
  text('import-message', 'Import…');
  try {
    var result = await api('/api/sources', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text: textarea.value, provider: provider})
    });
    text('import-message', result.parsed + ' entrée(s), ' + result.duplicates + ' doublon(s).', '');
    textarea.value = '';
    await refresh();
  } catch (error) {
    text('import-message', error.message, 'bad');
  }
});

document.getElementById('sources-body').addEventListener('click', async function (event) {
  var button = event.target.closest('button[data-action]');
  if (!button) return;
  var id = button.getAttribute('data-id');
  var action = button.getAttribute('data-action');
  try {
    if (action === 'delete') {
      if (!confirm('Supprimer cette source et ses liens locaux ?')) return;
      await api('/api/sources/' + id, {method: 'DELETE'});
      text('sources-message', 'Source supprimée.');
      await refresh();
      return;
    }
    if (action === 'add') {
      var collection = document.getElementById('source-filter').value;
      if (!collection) { text('sources-message', 'Choisis une collection dans le filtre.', 'bad'); return; }
      await api('/api/collections/' + collection + '/sources', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({source_id: Number(id)})
      });
      text('sources-message', 'Ajoutée à la collection.');
      await refresh();
      return;
    }
    if (action === 'resolve') {
      button.disabled = true;
      text('sources-message', 'Débridage en cours…');
      var result = await api('/api/sources/' + id + '/resolve', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({})
      });
      renderLinks(result.files || []);
      text('sources-message', (result.files || []).length + ' lien(s) vidéo débloqué(s).');
      button.disabled = false;
      await refresh();
    }
  } catch (error) {
    button.disabled = false;
    text('sources-message', error.message, 'bad');
  }
});

document.getElementById('collection-button').addEventListener('click', async function () {
  var name = document.getElementById('collection-name').value;
  var description = document.getElementById('collection-description').value;
  text('collections-message', 'Création…');
  try {
    var result = await api('/api/collections', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: name, description: description})
    });
    text('collections-message', result.created ? 'Collection créée.' : 'Collection déjà existante.');
    document.getElementById('collection-name').value = '';
    document.getElementById('collection-description').value = '';
    await refresh();
  } catch (error) {
    text('collections-message', error.message, 'bad');
  }
});

document.getElementById('collections-body').addEventListener('click', async function (event) {
  var button = event.target.closest('button[data-collection-action]');
  if (!button) return;
  if (button.getAttribute('data-collection-action') !== 'delete') return;
  if (!confirm('Supprimer cette collection ? Les sources restent dans la bibliothèque.')) return;
  try {
    await api('/api/collections/' + button.getAttribute('data-id'), {method: 'DELETE'});
    text('collections-message', 'Collection supprimée.');
    await refresh();
  } catch (error) {
    text('collections-message', error.message, 'bad');
  }
});

refresh();
</script>
</body>
</html>
"""
