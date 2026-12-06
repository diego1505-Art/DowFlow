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
.filters { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
.filters label { margin:0; }
.filters input[type=search] { flex:1 1 200px; max-width:280px; font-family:system-ui,"Segoe UI",sans-serif; }
.filters select { width:auto; min-width:140px; }
.filter-group { display:flex; align-items:center; gap:6px; }
.table-scroll { max-width:100%; overflow-x:auto; }
.detail { border:1px solid var(--line); border-radius:10px; padding:14px 16px;
          margin-top:14px; background:#101722; }
.detail h3 { margin:0; font-size:18px; }
.detail h4 { margin:16px 0 4px; font-size:14px; }
.detail-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr));
               gap:8px 18px; margin-top:12px; }
.detail-grid dt { color:var(--muted); font-size:12px; }
.detail-grid dd { margin:2px 0 0; overflow-wrap:anywhere; }
.badge { display:inline-block; border:1px solid var(--line); border-radius:999px;
         padding:1px 7px; margin-left:6px; color:var(--muted); font-size:11px; }
.badge.selected { color:var(--ok); border-color:#1e5c34; background:#0f2418; }
.collection-tags { display:flex; flex-wrap:wrap; gap:6px; margin-top:6px; }
.collection-tag { display:flex; align-items:center; gap:6px; border:1px solid var(--line);
                  border-radius:999px; padding:3px 7px 3px 10px; font-size:12px; }
.collection-tag button { padding:2px 6px; font-size:11px; }
@media (max-width:760px) {
  .source-table thead { display:none; }
  .source-table, .source-table tbody, .source-table tr, .source-table td { display:block; width:100%; }
  .source-table tr { padding:10px 0; border-bottom:1px solid var(--line); }
  .source-table td { border:0; padding:2px 0; }
  .source-table td[data-label]::before { content:attr(data-label) " · "; color:var(--muted); font-size:12px; }
  .source-table td:first-child { padding-bottom:6px; }
  .source-table .actions { margin-top:6px; flex-wrap:wrap; }
}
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
    <h2>Hash lists DMM</h2>
    <p class="small">Colle une URL <code>debridmediamanager.com/hashlist#…</code>, son fragment lz-string, le JSON de la liste ou le HTML d'une page publiée. Le contenu reste dans <code>dowflow-sources.db</code> : aucun serveur DMM n'est requis pour rechercher un hash.</p>
    <textarea id="hashlist-text" placeholder="https://debridmediamanager.com/hashlist#…&#10;ou {&quot;title&quot;:&quot;…&quot;,&quot;torrents&quot;:[…]}"></textarea>
    <div class="row">
      <div>
        <label for="hashlist-key">Clé API DMM (optionnelle, pour hash → IMDb)</label>
        <input type="password" id="hashlist-key" value="" autocomplete="new-password" placeholder="laisser vide pour conserver">
      </div>
      <div style="align-self:end">
        <label style="display:flex;gap:8px;align-items:center;margin:0 0 9px"><input type="checkbox" id="hashlist-enabled" checked style="width:auto"> Activer la source DMM Hashlist</label>
        <label style="display:flex;gap:8px;align-items:center;margin:0 0 9px"><input type="checkbox" id="hashlist-identify" style="width:auto"> Identifier IMDb après import</label>
      </div>
    </div>
    <div class="actions">
      <button id="hashlist-import" type="button">Importer la hash list</button>
      <button id="hashlist-identify-button" class="secondary" type="button">Identifier les hashes</button>
    </div>
    <div class="row">
      <div>
        <label for="hashlist-lists">Listes importées</label>
        <select id="hashlist-lists"><option value="">—</option></select>
      </div>
      <div style="align-self:end">
        <button id="hashlist-delete" class="danger" type="button">Supprimer cette liste</button>
      </div>
    </div>
    <div id="hashlist-message" class="message"></div>
  </div>

  <div class="card">
    <div class="topbar">
      <h2 style="margin:0">Sources</h2>
      <div class="spacer"></div>
      <div class="filters">
        <input id="source-search" type="search" placeholder="Nom, hash ou fichier" aria-label="Rechercher une source" autocomplete="off">
        <div class="filter-group">
          <label for="source-filter">Collection</label>
          <select id="source-filter">
            <option value="">Toutes</option>
          </select>
        </div>
        <div class="filter-group">
          <label for="collection-target">Ajouter à</label>
          <select id="collection-target">
            <option value="">Aucune collection</option>
          </select>
        </div>
        <button id="refresh-button" class="secondary" type="button">Rafraîchir</button>
      </div>
    </div>
    <div id="sources-message" class="message"></div>
    <div class="table-scroll">
      <table class="source-table">
        <thead><tr><th>Nom</th><th>Infohash</th><th>Fichiers</th><th>Liens</th><th>Actions</th></tr></thead>
        <tbody id="sources-body"><tr><td colspan="5" class="small">Chargement…</td></tr></tbody>
      </table>
    </div>
    <div id="files-output" class="detail" hidden></div>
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
    <div class="table-scroll">
      <table>
        <thead><tr><th>Collection</th><th>Sources</th><th>Actions</th></tr></thead>
        <tbody id="collections-body"><tr><td colspan="3" class="small">Chargement…</td></tr></tbody>
      </table>
    </div>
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
    var detail = data.detail || ('HTTP ' + response.status);
    var jobState = '';
    var jobId = '';
    if (detail && typeof detail === 'object') {
      jobState = detail.state || '';
      jobId = detail.job_id || '';
      detail = detail.message || detail.code || JSON.stringify(detail);
    }
    var failure = new Error(detail);
    failure.status = response.status;
    failure.retryAfter = Number(response.headers.get('Retry-After')) || 0;
    failure.jobState = jobState;
    failure.jobId = jobId;
    throw failure;
  }
  return data;
}
var state = { status: null, sources: [], collections: [], players: {}, hashlists: [],
              detailId: null, query: '', refreshSeq: 0 };

function renderStatus(data) {
  state.status = data;
  var pill = document.getElementById('status-pill');
  pill.textContent = data.enabled ? 'actif' : 'désactivé';
  pill.className = 'pill ' + (data.enabled ? 'ok' : 'bad');
  document.getElementById('status-text').textContent =
    'Débrideur : ' + data.provider +
    ' · configurés : ' + ((data.configured_providers || []).join(', ') || 'aucun') +
    ' · ' + (data.stats ? data.stats.sources + ' source(s), ' + data.stats.collections + ' collection(s)' : '');
  if (data.stats && data.stats.hashlist_items) {
    document.getElementById('status-text').textContent +=
      ' · ' + data.stats.hashlist_items + ' hash list (' + data.stats.hashlist_mapped + ' IMDb)';
  }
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
    var mapped = (file.index === null || file.index === undefined)
      ? (file.mapping === 'ambiguous' ? ' · ambigu (sélection requise)' : ' · non associé')
      : ' · index BEP-3 ' + file.index;
    path.textContent = (file.path || ('Fichier ' + (i + 1))) + mapped +
      (file.provider ? ' · ' + file.provider : '');
    var url = document.createElement('div');
    url.className = 'link-url';
    url.textContent = file.redacted ? 'URL masquée (jeton provider)' : file.url;
    info.appendChild(path);
    info.appendChild(url);
    var actions = document.createElement('div');
    actions.className = 'link-actions';
    ['vlc', 'mpv'].forEach(function (player) {
      var availability = state.players[player] || {};
      if (!availability.available || file.redacted) return;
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

function renderSources(sources) {
  state.sources = sources;
  var body = document.getElementById('sources-body');
  if (!sources.length) {
    var filtered = state.query || document.getElementById('source-filter').value;
    var message = filtered
      ? 'Aucune source ne correspond à cette recherche ou à ce filtre.'
      : 'Aucune source. Importe un magnet ou un fichier .torrent pour commencer.';
    body.innerHTML = '<tr><td colspan="5" class="small"><div>' + esc(message) + '</div>' +
      (filtered ? '<button type="button" class="secondary" data-action="clear-filters">Afficher toutes les sources</button>' : '') +
      '</td></tr>';
    return;
  }
  var html = '';
  for (var i = 0; i < sources.length; i += 1) {
    var item = sources[i];
    var meta = [];
    var size = formatBytes(item.size_bytes);
    if (size) meta.push(size);
    if (item.provider) meta.push(item.provider);
    var kind = item.metadata && item.metadata.metadata_source;
    if (kind) meta.push(kind === 'bep9' ? 'BEP-9' : kind);
    html += '<tr>' +
      '<td><strong>' + esc(item.display_name) + '</strong><div class="small">' + esc(item.magnet_uri.slice(0, 110)) + '…</div>' +
        (meta.length ? '<div class="small">' + esc(meta.join(' · ')) + '</div>' : '') + '</td>' +
      '<td data-label="Infohash"><code title="' + esc(item.infohash) + '">' + esc(item.infohash.slice(0, 12)) + '…</code></td>' +
      '<td data-label="Fichiers">' + item.file_count + ' <span class="small">(' + item.video_count + ' vidéo)</span></td>' +
      '<td data-label="Liens">' + item.link_count + '</td>' +
      '<td><div class="actions">' +
        '<button type="button" class="secondary" data-action="details" data-id="' + item.id + '">Détails</button>' +
        '<button type="button" class="secondary" data-action="metadata" data-id="' + item.id + '" title="Récupérer les fichiers via BEP-9">BEP-9</button>' +
        '<button type="button" class="secondary" data-action="add" data-id="' + item.id + '" title="Ajouter à la collection cible">Collection</button>' +
        '<button type="button" data-action="resolve" data-id="' + item.id + '">Débrider</button>' +
        '<button type="button" class="danger" data-action="delete" data-id="' + item.id + '">Supprimer</button>' +
      '</div></td>' +
    '</tr>';
  }
  body.innerHTML = html;
}

function formatBytes(value) {
  var size = Number(value) || 0;
  if (size <= 0) return '';
  var units = ['o', 'Ko', 'Mo', 'Go', 'To'];
  var index = 0;
  while (size >= 1024 && index < units.length - 1) { size /= 1024; index += 1; }
  return size.toFixed(index ? 1 : 0) + ' ' + units[index];
}

function formatDate(value) {
  if (!value) return '';
  var date = new Date(value);
  return isNaN(date.getTime()) ? String(value) : date.toLocaleString('fr-FR');
}

function renderDetail(source) {
  var box = document.getElementById('files-output');
  box.textContent = '';
  if (!source) {
    box.hidden = true;
    state.detailId = null;
    document.getElementById('links-output').textContent = '';
    return;
  }
  state.detailId = source.id;
  box.hidden = false;
  var metadata = source.metadata || {};

  var head = document.createElement('div');
  head.className = 'topbar';
  var title = document.createElement('h3');
  title.textContent = source.display_name || source.infohash;
  var close = document.createElement('button');
  close.type = 'button';
  close.className = 'secondary';
  close.textContent = 'Fermer';
  close.addEventListener('click', function () { renderDetail(null); });
  head.appendChild(title);
  head.appendChild(document.createElement('div')).className = 'spacer';
  head.appendChild(close);
  box.appendChild(head);

  var grid = document.createElement('dl');
  grid.className = 'detail-grid';
  function field(label, value, code) {
    var dt = document.createElement('dt');
    dt.textContent = label;
    var dd = document.createElement('dd');
    if (code) {
      var node = document.createElement('code');
      node.textContent = value || '—';
      dd.appendChild(node);
    } else {
      dd.textContent = value || '—';
    }
    grid.appendChild(dt);
    grid.appendChild(dd);
  }
  field('Infohash', source.infohash, true);
  field('Magnet', source.magnet_uri, true);
  field('Taille', formatBytes(source.size_bytes) || 'inconnue');
  field('Débrideur', source.provider || 'défaut');
  if (source.debrid_job) {
    field('Job Debrid', source.debrid_job.state +
      (source.debrid_job.message ? ' · ' + source.debrid_job.message : ''));
  }
  field('Métadonnées', [metadata.metadata_source, formatDate(metadata.metadata_at)].filter(Boolean).join(' · ') || 'aucune');
  if (Array.isArray(metadata.trackers) && metadata.trackers.length) {
    field('Trackers', metadata.trackers.join(' · '));
  }
  field('Ajoutée', formatDate(source.created_at));
  field('Dernière activité', formatDate(source.last_seen_at));
  box.appendChild(grid);

  var collectionTitle = document.createElement('h4');
  collectionTitle.textContent = 'Collections';
  box.appendChild(collectionTitle);
  var collections = source.collections || [];
  if (!collections.length) {
    var none = document.createElement('div');
    none.className = 'small';
    none.textContent = 'Aucune collection.';
    box.appendChild(none);
  } else {
    var tags = document.createElement('div');
    tags.className = 'collection-tags';
    collections.forEach(function (collection) {
      var tag = document.createElement('span');
      tag.className = 'collection-tag';
      tag.appendChild(document.createTextNode(collection.name));
      var remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'danger';
      remove.textContent = 'Retirer';
      remove.title = 'Retirer de ' + collection.name;
      remove.setAttribute('data-remove-collection', collection.id);
      remove.setAttribute('data-collection-name', collection.name);
      tag.appendChild(remove);
      tags.appendChild(tag);
    });
    box.appendChild(tags);
  }

  var files = source.files || [];
  var selected = source.selected || {};
  var fileTitle = document.createElement('h4');
  fileTitle.textContent = 'Fichiers (' + files.length + ')';
  box.appendChild(fileTitle);
  if (!files.length) {
    var empty = document.createElement('div');
    empty.className = 'small';
    empty.textContent = 'Aucune liste locale. Le bouton BEP-9 peut interroger un pair distant.';
    box.appendChild(empty);
  }
  files.forEach(function (file) {
    var row = document.createElement('div');
    row.className = 'link-row';
    var info = document.createElement('div');
    var path = document.createElement('div');
    path.className = 'link-path';
    path.textContent = '#' + file.index + ' · ' + (file.path || 'fichier');
    var meta = document.createElement('div');
    meta.className = 'small';
    var bits = [];
    if (file.size_bytes) bits.push(formatBytes(file.size_bytes));
    bits.push(file.is_video ? 'vidéo' : 'non vidéo');
    meta.textContent = bits.join(' · ');
    info.appendChild(path);
    info.appendChild(meta);
    row.appendChild(info);
    if (String(file.index) === String(selected.index)) {
      var badge = document.createElement('span');
      badge.className = 'badge selected';
      badge.textContent = 'sélectionné';
      row.appendChild(badge);
    } else if (file.is_video) {
      var choose = document.createElement('button');
      choose.type = 'button';
      choose.className = 'secondary';
      choose.textContent = 'Sélectionner';
      choose.title = 'Utiliser index ' + file.index + ' comme fileIdx';
      choose.setAttribute('data-select-file', file.index);
      row.appendChild(choose);
    }
    box.appendChild(row);
  });
  var providerFiles = source.provider_files || [];
  if (providerFiles.length) {
    var providerTitle = document.createElement('h4');
    providerTitle.textContent = 'Fichiers provider (' + providerFiles.length + ') · associer explicitement';
    box.appendChild(providerTitle);
    var videos = files.filter(function (file) { return file.is_video; });
    providerFiles.forEach(function (file) {
      var row = document.createElement('div');
      row.className = 'link-row';
      var info = document.createElement('div');
      var path = document.createElement('div');
      path.className = 'link-path';
      path.textContent = (file.path || file.provider_file_id) + ' · ' + file.provider +
        (file.file_index === null || file.file_index === undefined
          ? ' · ' + (file.mapping || 'non associé')
          : ' · index BEP-3 ' + file.file_index);
      info.appendChild(path);
      if (file.reason) {
        var reason = document.createElement('div');
        reason.className = 'small';
        reason.textContent = file.reason;
        info.appendChild(reason);
      }
      row.appendChild(info);
      if ((file.file_index === null || file.file_index === undefined) &&
          file.url && videos.length) {
        var chooser = document.createElement('select');
        videos.forEach(function (video) {
          var option = document.createElement('option');
          option.value = String(video.index);
          option.textContent = '#' + video.index + ' · ' + (video.path || 'vidéo');
          chooser.appendChild(option);
        });
        var assign = document.createElement('button');
        assign.type = 'button';
        assign.className = 'secondary';
        assign.textContent = 'Associer';
        assign.title = 'Utiliser cet index BEP-3 pour ce fichier provider';
        assign.addEventListener('click', async function () {
          assign.disabled = true;
          try {
            await api('/api/sources/' + source.id + '/debrid/map', {
              method: 'POST',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({
                provider: file.provider,
                provider_file_id: file.provider_file_id,
                file_index: Number(chooser.value)
              })
            });
            await loadDetail(source.id, true);
            text('sources-message', 'Fichier provider associé à l’index BEP-3 ' + chooser.value + '.');
          } catch (error) {
            text('sources-message', error.message, 'bad');
            assign.disabled = false;
          }
        });
        row.appendChild(chooser);
        row.appendChild(assign);
      }
      box.appendChild(row);
    });
  }
  renderLinks(source.links || []);
}

async function loadDetail(sourceId, quiet) {
  var source = await api('/api/sources/' + sourceId);
  renderDetail(source);
  if (!quiet) text('sources-message', 'Détails chargés.');
  return source;
}

function renderCollectionTargets(collections) {
  var select = document.getElementById('collection-target');
  var previous = select.value;
  var html = '<option value="">Aucune collection</option>';
  for (var i = 0; i < collections.length; i += 1) {
    html += '<option value="' + collections[i].id + '">' + esc(collections[i].name) + '</option>';
  }
  select.innerHTML = html;
  var exists = collections.some(function (item) { return String(item.id) === String(previous); });
  select.value = exists ? previous : (collections.length ? String(collections[0].id) : '');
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
  renderCollectionTargets(collections);
}

function renderHashlists(lists) {
  state.hashlists = lists;
  var select = document.getElementById('hashlist-lists');
  var selected = select.value;
  var html = '<option value="">—</option>';
  for (var i = 0; i < lists.length; i += 1) {
    var item = lists[i];
    html += '<option value="' + esc(item.list_key) + '">' +
      esc(item.title || item.source_url || item.list_key) + ' (' + item.count + ')</option>';
  }
  select.innerHTML = html;
  select.value = selected;
}

function setSourceControlsEnabled(enabled) {
  [
    'import-text', 'import-file', 'import-file-button', 'import-button',
    'hashlist-text', 'hashlist-key', 'hashlist-enabled', 'hashlist-identify',
    'hashlist-import', 'hashlist-identify-button', 'hashlist-lists', 'hashlist-delete',
    'source-search', 'source-filter', 'collection-target', 'collection-name',
    'collection-description', 'collection-button'
  ].forEach(function (id) {
    var node = document.getElementById(id);
    if (node) node.disabled = !enabled;
  });
}

async function refresh() {
  var sequence = ++state.refreshSeq;
  try {
    var status = await api('/api/sources/status');
    if (sequence !== state.refreshSeq) return;
    renderStatus(status);
    if (!status.enabled) {
      setSourceControlsEnabled(false);
      state.players = {};
      renderDetail(null);
      renderCollections([]);
      renderHashlists([]);
      text('sources-message', 'Ajoute un débrideur centralisé dans la configuration pour activer le Source Manager.', 'bad');
      document.getElementById('sources-body').innerHTML = '<tr><td colspan="5" class="small">Source Manager désactivé.</td></tr>';
      document.getElementById('collections-body').innerHTML = '<tr><td colspan="3" class="small">Source Manager désactivé.</td></tr>';
      return;
    }
    setSourceControlsEnabled(true);
    var filter = document.getElementById('source-filter').value;
    var params = new URLSearchParams();
    state.query = document.getElementById('source-search').value.trim();
    if (state.query) params.set('q', state.query);
    if (filter) params.set('collection_id', filter);
    var query = params.toString() ? '?' + params.toString() : '';
    var results = await Promise.all([
      api('/api/sources' + query),
      api('/api/collections'),
      api('/api/player/status'),
      api('/api/sources/hashlist/lists')
    ]);
    if (sequence !== state.refreshSeq) return;
    state.players = results[2].players || {};
    renderCollections(results[1].collections || []);
    renderSources(results[0].sources || []);
    var visible = (results[0].sources || []).some(function (item) {
      return String(item.id) === String(state.detailId);
    });
    if (!visible) renderDetail(null);
    renderHashlists(results[3].lists || []);
    text('sources-message', '');
  } catch (error) {
    if (sequence === state.refreshSeq) text('sources-message', error.message, 'bad');
  }
}

var searchTimer = null;
document.getElementById('refresh-button').addEventListener('click', refresh);
document.getElementById('source-filter').addEventListener('change', refresh);
document.getElementById('source-search').addEventListener('input', function () {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(refresh, 250);
});
document.getElementById('source-search').addEventListener('keydown', function (event) {
  if (event.key !== 'Enter') return;
  clearTimeout(searchTimer);
  refresh();
});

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

async function saveHashlistConfig() {
  var key = document.getElementById('hashlist-key').value.trim();
  var enabled = document.getElementById('hashlist-enabled').checked;
  var sources = {enabled: true};
  if (key) sources.dmm_api_key = key;
  await api('/api/config', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      sources: sources,
      engines: {local_sources: {dmm_hashlist_enabled: enabled}}
    })
  });
  document.getElementById('hashlist-key').value = '';
}

document.getElementById('hashlist-import').addEventListener('click', async function () {
  var textarea = document.getElementById('hashlist-text');
  if (!textarea.value.trim()) { text('hashlist-message', 'Colle une hash list DMM.', 'bad'); return; }
  text('hashlist-message', 'Import de la hash list…');
  try {
    await saveHashlistConfig();
    var result = await api('/api/sources/hashlist', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        text: textarea.value,
        identify: document.getElementById('hashlist-identify').checked
      })
    });
    var message = result.parsed + ' torrent(s), ' + result.imported + ' nouveau(x), ' +
      result.duplicates + ' doublon(s), ' + result.invalid + ' invalide(s).';
    if (result.removed) message += ' ' + result.removed + ' obsolète(s) retiré(s).';
    if (result.identify) {
      message += result.identify.ok
        ? ' ' + result.identify.identified + ' IMDb identifié(s).'
        : ' IMDb : ' + (result.identify.message || result.identify.kind);
    }
    text('hashlist-message', message, result.identify && result.identify.ok === false ? 'bad' : '');
    textarea.value = '';
    await refresh();
  } catch (error) {
    text('hashlist-message', error.message, 'bad');
  }
});

document.getElementById('hashlist-delete').addEventListener('click', async function () {
  var select = document.getElementById('hashlist-lists');
  var key = select.value;
  if (!key) { text('hashlist-message', 'Choisis une liste importée.', 'bad'); return; }
  if (!confirm('Supprimer cette liste et retirer ses hashes de la recherche ?')) return;
  text('hashlist-message', 'Suppression de la liste…');
  try {
    var result = await api('/api/sources/hashlist', {
      method: 'DELETE',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({list_key: key})
    });
    text('hashlist-message', result.deleted + ' hash(s) retiré(s).');
    await refresh();
  } catch (error) {
    text('hashlist-message', error.message, 'bad');
  }
});

document.getElementById('hashlist-identify-button').addEventListener('click', async function () {
  text('hashlist-message', 'Identification IMDb…');
  try {
    await saveHashlistConfig();
    var result = await api('/api/sources/hashlist/identify', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({})
    });
    text('hashlist-message', result.identified + ' hash(s) identifié(s) sur ' + result.requested + '.', '');
    await refresh();
  } catch (error) {
    text('hashlist-message', error.message, 'bad');
  }
});

document.getElementById('sources-body').addEventListener('click', async function (event) {
  var button = event.target.closest('button[data-action]');
  if (!button) return;
  var id = button.getAttribute('data-id');
  var action = button.getAttribute('data-action');
  try {
    if (action === 'clear-filters') {
      document.getElementById('source-search').value = '';
      document.getElementById('source-filter').value = '';
      await refresh();
      return;
    }
    if (action === 'details') {
      button.disabled = true;
      await loadDetail(id);
      button.disabled = false;
      return;
    }
    if (action === 'delete') {
      if (!confirm('Supprimer cette source, ses liens locaux et ses entrées de hash list ?')) return;
      await api('/api/sources/' + id, {method: 'DELETE'});
      if (String(state.detailId) === String(id)) renderDetail(null);
      await refresh();
      text('sources-message', 'Source supprimée.');
      return;
    }
    if (action === 'add') {
      var target = document.getElementById('collection-target');
      var collection = target.value;
      if (!collection) { text('sources-message', 'Crée d’abord une collection, puis choisis-la dans « Ajouter à ».', 'bad'); return; }
      await api('/api/collections/' + collection + '/sources', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({source_id: Number(id)})
      });
      await refresh();
      if (String(state.detailId) === String(id)) await loadDetail(id, true);
      var name = target.options[target.selectedIndex].textContent;
      text('sources-message', 'Ajoutée à « ' + name + ' ».');
      return;
    }
    if (action === 'resolve') {
      button.disabled = true;
      text('sources-message', 'Débridage en cours…');
      var attempt = 0;
      while (attempt < 30) {
        attempt += 1;
        try {
          var result = await api('/api/sources/' + id + '/resolve', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({})
          });
          await refresh();
          if (String(state.detailId) === String(id)) await loadDetail(id, true);
          var mapped = (result.links || []).filter(function (link) {
            return link.index !== null && link.index !== undefined;
          }).length;
          text('sources-message', (result.files || []).length + ' fichier(s) BEP-3 · ' +
            mapped + ' lien(s) associé(s).');
          button.disabled = false;
          return;
        } catch (error) {
          // A temporary provider state is a 409: keep the same persisted job
          // and poll it instead of adding the magnet again.
          if (error.status !== 409 || attempt >= 30) throw error;
          text('sources-message', 'Débridage : ' +
            (error.jobState || 'en préparation') + '… (' + attempt + '/30)');
          await new Promise(function (resolve) {
            setTimeout(resolve, Math.min(10000, (error.retryAfter || 3) * 1000));
          });
        }
      }
      button.disabled = false;
      return;
    }
    if (action === 'metadata') {
      button.disabled = true;
      text('sources-message', 'Récupération des métadonnées BEP-9…');
      var metadata = await api('/api/sources/' + id + '/metadata', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({})
      });
      await refresh();
      await loadDetail(id, true);
      text('sources-message', (metadata.files || []).length + ' fichier(s) métadonnée(s).');
      button.disabled = false;
    }
  } catch (error) {
    button.disabled = false;
    text('sources-message', error.message, 'bad');
  }
});

document.getElementById('files-output').addEventListener('click', async function (event) {
  var choose = event.target.closest('button[data-select-file]');
  if (choose) {
    if (!state.detailId) return;
    choose.disabled = true;
    try {
      await api('/api/sources/' + state.detailId + '/select', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({file_index: Number(choose.getAttribute('data-select-file'))})
      });
      await loadDetail(state.detailId, true);
      text('sources-message', 'Fichier sélectionné : index BEP-3 ' + choose.getAttribute('data-select-file') + '.');
    } catch (error) {
      text('sources-message', error.message, 'bad');
      choose.disabled = false;
    }
    return;
  }
  var button = event.target.closest('button[data-remove-collection]');
  if (!button) return;
  var collectionId = button.getAttribute('data-remove-collection');
  var name = button.getAttribute('data-collection-name') || 'cette collection';
  if (!state.detailId) return;
  if (!confirm('Retirer cette source de « ' + name + ' » ?')) return;
  button.disabled = true;
  try {
    await api('/api/collections/' + collectionId + '/sources/' + state.detailId, {method: 'DELETE'});
    await refresh();
    await loadDetail(state.detailId, true);
    text('sources-message', 'Source retirée de « ' + name + ' ».');
  } catch (error) {
    text('sources-message', error.message, 'bad');
    button.disabled = false;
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
    await refresh();
    if (state.detailId) await loadDetail(state.detailId, true);
    text('collections-message', 'Collection supprimée.');
  } catch (error) {
    text('collections-message', error.message, 'bad');
  }
});

api('/api/config').then(function (data) {
  var local = (data.engines || {}).local_sources || {};
  document.getElementById('hashlist-enabled').checked = !!local.dmm_hashlist_enabled;
  var sources = data.sources || {};
  document.getElementById('hashlist-key').placeholder =
    sources.dmm_configured ? 'clé conservée' : 'optionnelle';
}).catch(function () {});
refresh();
</script>
</body>
</html>
"""
