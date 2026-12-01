"""FastAPI addon for DowFlow Extension."""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import mimetypes
from dataclasses import replace
from pathlib import Path
from string import Template
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)

from . import ADDON_ID, ADDON_NAME, __version__
from .install import addon_state, install as install_addon
from .catalog import (
    catalog_metas,
    format_size,
    load_items,
    meta_payload,
    path_is_allowed,
    series_groups,
    stream_item,
)
from .core import UnifiedSearch
from .core.cache import TTLCache
from .core.reliability import ReliabilityStore
from .delivery import (
    DeliveryConfig,
    DeliveryError,
    EngineConfig,
    DeliveryForbidden,
    DeliveryLimitError,
    DeliveryManager,
    DeliveryUnavailable,
    DeliveryUpstreamError,
    EnginesConfig,
    ExtensionConfig,
    IntegrationsConfig,
    PreferencesConfig,
    TargetTokenError,
    load_extension_config,
    save_extension_config,
)
from .engines import build_registry
from .engines.setup import (
    DEBRID_SERVICES,
    LOO_PROXY_MODES,
    build_loostream_config,
    build_loostream_url,
    create_wastream_user,
    decode_loostream_url,
    ensure_wastream_env,
    loostream_url_issues,
    parse_wastream_url,
    wastream_env_status,
)
from .security import TokenError, make_token, parse_token
from .service_manager import ServiceManager
from .settings import Settings, load_settings

LOGGER = logging.getLogger("dowflow_extension")
ICON_PATH = Path(__file__).resolve().parent / "static" / "icon.png"

PAGE = Template(
    """<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" type="image/png" href="/icon.png">
<title>DowFlow Extension</title>
<style>
:root { color-scheme: dark; --bg:#0c1017; --card:#151c27; --line:#263244;
        --text:#e8eef7; --muted:#91a1b8; --accent:#59b7ff; --ok:#4ade80; --bad:#fb7185; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--text);
       font:15px/1.5 system-ui, "Segoe UI", sans-serif; }
main { max-width:1050px; margin:0 auto; padding:34px 22px 60px; }
h1 { font-size:28px; margin:0 0 6px; letter-spacing:-.02em; }
.brand-icon { width:44px; height:44px; border-radius:10px; vertical-align:middle;
              margin-right:11px; border:1px solid var(--line); }
h2 { font-size:17px; margin:28px 0 10px; }
p { color:var(--muted); margin:6px 0; }
a { color:var(--accent); text-decoration:none; }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr));
        gap:12px; margin-top:18px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:12px;
        padding:15px 16px; }
.label { color:var(--muted); font-size:12px; text-transform:uppercase;
         letter-spacing:.08em; }
.value { font-size:20px; margin-top:4px; }
.dot { display:inline-block; width:9px; height:9px; border-radius:50%;
       margin-right:7px; vertical-align:1px; }
.ok { background:var(--ok); } .bad { background:var(--bad); }
code, .mono { font-family:ui-monospace, Consolas, monospace; font-size:13px; }
code { background:#0a0f16; border:1px solid var(--line); border-radius:6px;
       padding:2px 6px; color:#c9e6ff; overflow-wrap:anywhere; }
table { width:100%; border-collapse:collapse; margin-top:10px; font-size:13px; }
th, td { text-align:left; padding:9px 10px; border-bottom:1px solid var(--line);
         vertical-align:top; }
th { color:var(--muted); font-weight:500; font-size:12px; text-transform:uppercase;
     letter-spacing:.06em; }
td.name { max-width:360px; overflow-wrap:anywhere; }
.note { border-left:3px solid var(--accent); padding:10px 14px; margin-top:18px;
        background:#101a27; color:#c9d7e8; }
.footer { margin-top:34px; color:var(--muted); font-size:12px; }
</style>
</head>
<body><main>
<h1><img class="brand-icon" src="/icon.png" alt="">DowFlow Extension</h1>
<p>Addon Stremio local · catalogue des téléchargements · moteurs Comet / WAStream / LooStream · Delivery Engine</p>

<div class="grid">
  <div class="card"><div class="label">Comet</div>
    <div class="value"><span class="dot $comet_class"></span>$comet_state</div>
    <p class="mono">$comet_url</p></div>
  <div class="card"><div class="label">Moteurs unifiés</div>
    <div class="value">$engines_online / $engines_enabled</div>
    <p>$engines_state</p></div>
  <div class="card"><div class="label">Fichiers locaux</div>
    <div class="value">$local_count</div>
    <p>$local_size</p></div>
  <div class="card"><div class="label">Films / Séries</div>
    <div class="value">$movie_count / $series_count</div>
    <p>catalogue local</p></div>
  <div class="card"><div class="label">Delivery Engine</div>
    <div class="value">$delivery_state</div>
    <p>$delivery_modes</p></div>
  <div class="card"><div class="label">Profil de recherche</div>
    <div class="value">$profile_label</div>
    <p>$profile_detail</p></div>
  <div class="card"><div class="label">Services locaux</div>
    <div class="value">$services_online / $services_total</div>
    <p>$services_detail</p></div>
  <div class="card"><div class="label">Fiabilité persistante</div>
    <div class="value">$reliability_engines</div>
    <p>$reliability_detail</p></div>
</div>

<div class="note">
  <strong>Delivery Engine.</strong> $delivery_detail<br>
  <a href="$config_url">Configurer les moteurs, sources, proxy, performances, intégrations et diagnostics</a>
</div>

<h2>Installation dans Stremio</h2>
<p>Colle cette URL dans Stremio → Addons → Install from URL :</p>
<p><code>$manifest_url</code></p>
<p><a href="$manifest_url">Ouvrir le manifest</a> ·
   <a href="$movies_url">Catalogue films</a> ·
   <a href="$series_url">Catalogue séries</a> ·
   <a href="$config_url">Configuration locale</a></p>

<div class="note">
Comet reste le moteur torrent local sur <span class="mono">$comet_url</span>.
L'addon relaie ses flux et ajoute le catalogue local. Aucun flux Comet n'est
inventé : si Comet est arrêté, seul le catalogue local reste disponible.
</div>

<h2>Fichiers locaux</h2>
<table>
<thead><tr><th>Type</th><th>Nom</th><th>Fichier</th><th>Taille</th><th>ID</th></tr></thead>
<tbody>$rows</tbody>
</table>

<p class="footer">DowFlow Extension $version · données lues dans $db_path</p>
</main></body></html>"""
)

CONFIG_PAGE = Template(
    """<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" type="image/png" href="/icon.png">
<title>Configuration · DowFlow Extension</title>
<style>
:root { color-scheme: dark; --bg:#0c1017; --card:#151c27; --line:#263244;
        --text:#e8eef7; --muted:#91a1b8; --accent:#59b7ff; --ok:#4ade80; --bad:#fb7185; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--text);
       font:15px/1.5 system-ui, "Segoe UI", sans-serif; }
main { max-width:980px; margin:0 auto; padding:34px 22px 60px; }
h1 { font-size:28px; margin:0 0 6px; letter-spacing:-.02em; }
.brand-icon { width:44px; height:44px; border-radius:10px; vertical-align:middle;
              margin-right:11px; border:1px solid var(--line); }
h2 { font-size:17px; margin:28px 0 10px; }
p { color:var(--muted); margin:6px 0; }
a { color:var(--accent); text-decoration:none; }
.card { background:var(--card); border:1px solid var(--line); border-radius:12px;
        padding:16px 18px; margin-top:12px; }
details.card { padding:14px 18px; }
details.card > summary { cursor:pointer; list-style:none; display:flex; gap:9px;
                         align-items:center; font-weight:600; font-size:16px; }
details.card > summary::-webkit-details-marker { display:none; }
details.card > summary::before { content:"▸"; color:var(--accent); font-size:12px; }
details.card[open] > summary::before { content:"▾"; }
details.card[open] > summary { margin-bottom:6px; }
details.more { border-top:1px solid var(--line); margin-top:12px; padding-top:8px; }
details.more > summary { cursor:pointer; color:var(--accent); font-size:13px; }
.savebar { display:flex; gap:12px; align-items:center; margin-top:18px;
           padding-top:14px; border-top:1px solid var(--line); }
.savebar button { margin-top:0; }
label { display:block; color:var(--muted); font-size:13px; margin:12px 0 5px; }
input[type=text], input[type=password], input[type=number], textarea {
  width:100%; background:#0a0f16; color:var(--text); border:1px solid var(--line);
  border-radius:8px; padding:9px 10px; font:14px ui-monospace, Consolas, monospace; }
textarea { min-height:92px; resize:vertical; }
.row { display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:12px; }
.check { display:flex; align-items:center; gap:8px; color:var(--text);
         font-size:14px; margin:10px 0; }
.check input { width:auto; }
button { background:var(--accent); color:#06111d; border:0; border-radius:8px;
         padding:11px 18px; font-weight:600; cursor:pointer; margin-top:16px; }
button:hover { filter:brightness(1.08); }
.topbar { display:flex; flex-wrap:wrap; gap:9px; align-items:center; margin:16px 0 6px; }
.btn { display:inline-flex; align-items:center; gap:6px; background:#1b2534; color:var(--text);
       border:1px solid var(--line); border-radius:8px; padding:9px 13px;
       font:600 13px system-ui, "Segoe UI", sans-serif; cursor:pointer;
       text-decoration:none; margin-top:0; }
.btn:hover { border-color:var(--accent); filter:none; }
.btn.primary { background:var(--accent); color:#06111d; border-color:transparent; }
.btn[disabled] { opacity:.45; cursor:not-allowed; }
.pill { font-size:12px; color:var(--muted); border:1px solid var(--line);
        border-radius:999px; padding:4px 10px; }
.pill.dirty { color:#ffd88a; border-color:#7a5c1e; background:#2a2110; }
.pill.saved { color:var(--ok); border-color:#1e5c34; background:#0f2418; }
.pill.bad { color:var(--bad); border-color:#5c1e2a; background:#241014; }
.engine-table { table-layout:fixed; min-width:600px; }
.table-wrap { overflow-x:auto; }
.engine-table thead th { white-space:nowrap; }
.engine-table th, .engine-table td { overflow-wrap:anywhere; vertical-align:middle; }
.engine-name { font-weight:600; }
.engine-url { display:block; color:var(--muted); font-size:11px; font-weight:400;
              line-height:1.35; overflow-wrap:anywhere; }
.state { display:inline-flex; align-items:center; gap:6px; }
.state .dot { width:8px; height:8px; border-radius:50%; display:inline-block; }
.state.online .dot { background:var(--ok); }
.state.unconfigured .dot { background:#f0b429; }
.state.unconfigured { color:#f0b429; }
.state.offline .dot { background:var(--bad); }
.state.idle .dot { background:#6b7a90; }
.small { font-size:12px; color:var(--muted); }
.engine-actions { display:flex; gap:6px; flex-wrap:wrap; }
.engine-actions .btn { padding:6px 10px; font-size:12px; }
details.engine-config { margin-top:10px; }
details.engine-config summary { cursor:pointer; color:var(--accent); font-size:13px; }
.progress { height:4px; background:#0a0f16; border:1px solid var(--line); border-radius:4px;
            margin-top:10px; overflow:hidden; }
.progress span { display:block; height:100%; width:0; background:var(--accent);
                 transition:width .18s ease; }
.muted { color:var(--muted); }
.note { border-left:3px solid var(--accent); padding:10px 14px; margin-top:18px;
        background:#101a27; color:#c9d7e8; }
.ok { color:var(--ok); } .bad { color:var(--bad); }
.footer { margin-top:34px; color:var(--muted); font-size:12px; }
code { background:#0a0f16; border:1px solid var(--line); border-radius:6px;
       padding:2px 6px; color:#c9e6ff; overflow-wrap:anywhere; }
table { width:100%; border-collapse:collapse; margin-top:8px; font-size:13px; }
th, td { text-align:left; padding:8px 9px; border-bottom:1px solid var(--line); }
th { color:var(--muted); font-weight:500; font-size:12px; }
</style>
</head>
<body><main>
<div class="topbar" style="margin:0">
  <h1><img class="brand-icon" src="/icon.png" alt="">$addon_name</h1>
  <span class="pill" id="dirty-pill">aucune modification</span>
</div>
<p class="small">v$version · configuration locale, aucune clé requise</p>
<div class="topbar">
  <a class="btn primary" href="/dowflow">Tableau de bord</a>
  <button type="button" class="btn" id="back-stremio">← Stremio</button>
  <button type="button" class="btn" id="close-config">Fermer</button>
</div>
<p class="small" id="nav-help"></p>
$load_error_html

<div class="card" id="addon-card">
  <h2>Addon local</h2>
  <p class="muted">Un addon Stremio unique, tous les moteurs réunis.</p>
  <div class="topbar" style="margin:8px 0 0">
    <button type="button" class="btn primary" id="install-addon">Installer / réparer dans Stremio</button>
    <a class="btn" id="open-stremio" href="$stremio_install_url">Ouvrir dans Stremio</a>
    <a class="btn" href="$manifest_url" target="_blank" rel="noreferrer">Vérifier le manifest</a>
    <span class="pill" id="addon-state">vérification…</span>
  </div>
  <p class="small" id="addon-hint"><code>$manifest_url</code></p>
</div>

<form id="config-form">
<details class="card">
  <summary>Delivery Engine</summary>
  <p class="muted">Direct ne relaie pas les octets · HTTP et HLS passent par DowFlow.</p>
  <div class="check"><input type="checkbox" id="direct_enabled" $direct_checked> <label for="direct_enabled">Activer Direct</label></div>
  <div class="check"><input type="checkbox" id="http_enabled" $http_checked> <label for="http_enabled">Activer le proxy HTTP</label></div>
  <div class="check"><input type="checkbox" id="hls_enabled" $hls_checked> <label for="hls_enabled">Activer le proxy HLS</label></div>
  <div class="check"><input type="checkbox" id="mediaflow_enabled" $mediaflow_checked> <label for="mediaflow_enabled">Activer l'adaptateur MediaFlow (facultatif)</label></div>

  <label for="allowed_domains">Domaines autorisés pour le proxy (un par ligne)</label>
  <textarea id="allowed_domains" placeholder="exemple.com&#10;cdn.exemple.net">$allowed_domains</textarea>
  <p class="muted">Un domaine autorise aussi ses sous-domaines. Aucun domaine n'est ouvert par défaut.</p>

  <div class="row">
    <div><label for="allowed_ports">Ports autorisés</label><input type="text" id="allowed_ports" value="$allowed_ports"></div>
    <div><label for="max_connections">Connexions simultanées</label><input type="number" id="max_connections" min="1" max="64" value="$max_connections"></div>
    <div><label for="connect_timeout">Timeout connexion (s)</label><input type="number" id="connect_timeout" min="1" max="120" step="1" value="$connect_timeout"></div>
    <div><label for="read_timeout">Timeout lecture (s)</label><input type="number" id="read_timeout" min="1" max="600" step="1" value="$read_timeout"></div>
    <div><label for="max_redirects">Redirections max</label><input type="number" id="max_redirects" min="0" max="10" value="$max_redirects"></div>
    <div><label for="max_playlist_bytes">Taille max playlist</label><input type="number" id="max_playlist_bytes" min="4096" value="$max_playlist_bytes"></div>
    <div><label for="max_stream_bytes">Taille max flux (0 = illimité)</label><input type="number" id="max_stream_bytes" min="0" value="$max_stream_bytes"></div>
  </div>

  <label for="mediaflow_url">URL MediaFlow (facultatif)</label>
  <input type="text" id="mediaflow_url" value="$mediaflow_url" placeholder="http://127.0.0.1:8888">
  <p class="muted">État : $mediaflow_state · $mediaflow_configured</p>
  <label for="mediaflow_api_password">Mot de passe MediaFlow</label>
  <input type="password" id="mediaflow_api_password" value="" autocomplete="new-password" placeholder="laisser vide pour conserver">
</details>

<div class="card" id="engines-card">
  <h2>Engines</h2>
  <p>Chaque moteur reste indépendant. « Tester » exécute une vraie requête <code>/stream</code> : la latence et le nombre de résultats affichés sont ceux du moteur, aucun flux n'est inventé.</p>
  <div class="row">
    <div><label for="test-media-type">Type de test</label>
      <select id="test-media-type" style="width:100%;background:#0a0f16;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:9px 10px">
        <option value="movie">Film</option>
        <option value="series">Série</option>
      </select></div>
    <div><label for="test-media-id">Identifiant de test</label><input type="text" id="test-media-id" value="tt0012349" placeholder="tt0012349 ou tt0944947:1:1"></div>
  </div>
  <p><button type="button" class="btn primary" id="test-all">Tester tous les moteurs</button>
     <span class="small" id="test-all-state"></span></p>
  <div class="progress"><span id="test-progress"></span></div>
  <div class="table-wrap">
  <table class="engine-table">
    <colgroup>
      <col style="width:18%"><col style="width:11%"><col style="width:12%">
      <col style="width:9%"><col style="width:10%"><col style="width:25%"><col style="width:15%">
    </colgroup>
    <thead><tr><th>Nom</th><th>Activation</th><th>État réel</th><th>Temps</th><th>Résultats</th><th>Dernière erreur</th><th>Actions</th></tr></thead>
    <tbody id="engine-tbody">$engine_rows</tbody>
  </table>
  </div>

  <details class="engine-config"><summary>Configuration Comet</summary>
    <div class="row">
      <div><label for="comet_url">URL Comet</label><input type="text" id="comet_url" value="$comet_engine_url" placeholder="http://127.0.0.1:8000"></div>
      <div><label for="comet_priority">Priorité</label><input type="number" id="comet_priority" min="0" max="1000" value="$comet_priority"></div>
      <div><label for="comet_timeout">Timeout (s)</label><input type="number" id="comet_timeout" min="1" max="120" value="$comet_timeout"></div>
    </div>
    <p class="small">Comet n'est jamais modifié par DowFlow ; DowFlow relaie uniquement ses flux.</p>
  </details>

  <details class="engine-config"><summary>Configuration WAStream — débrideur et source</summary>
    <div class="row">
      <div><label for="wastream_url">URL WAStream</label><input type="text" id="wastream_url" value="$wastream_url" placeholder="http://127.0.0.1:7000/&lt;uuid&gt;/&lt;mot-de-passe-chiffré&gt;"></div>
      <div><label for="wastream_priority">Priorité</label><input type="number" id="wastream_priority" min="0" max="1000" value="$wastream_priority"></div>
      <div><label for="wastream_timeout">Timeout (s)</label><input type="number" id="wastream_timeout" min="1" max="120" value="$wastream_timeout"></div>
    </div>
    <div class="row">
      <div><label for="wastream_source_url">Domaine source (Wawacity)</label><input type="text" id="wastream_source_url" value="$wastream_source_url" placeholder="https://exemple.tld"></div>
      <div><label for="wastream_debrid_service">Débrideur</label><select id="wastream_debrid_service" style="width:100%;background:#0a0f16;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:9px 10px">$debrid_options</select></div>
      <div><label for="wastream_debrid_key">Clé API débrideur</label><input type="password" id="wastream_debrid_key" value="" autocomplete="new-password" placeholder="$wastream_debrid_state"></div>
      <div><label for="wastream_password">Mot de passe utilisateur WAStream</label><input type="password" id="wastream_password" value="" autocomplete="new-password" placeholder="8 caractères minimum"></div>
      <div><label for="wastream_tmdb_token">Jeton TMDB (requis par WAStream)</label><input type="password" id="wastream_tmdb_token" value="" autocomplete="new-password" placeholder="$wastream_tmdb_state"></div>
    </div>
    <button type="button" class="btn" id="apply-wastream">Configurer WAStream</button>
    <p class="small" id="wastream-setup-state">$wastream_setup_state</p>
  </details>

  <details class="engine-config"><summary>Configuration LooStream — pseudo, TMDB et proxy</summary>
    <div class="row">
      <div><label for="loostream_url">URL LooStream</label><input type="text" id="loostream_url" value="$loostream_url" placeholder="http://127.0.0.1:7002/&lt;configuration&gt;"></div>
      <div><label for="loostream_priority">Priorité</label><input type="number" id="loostream_priority" min="0" max="1000" value="$loostream_priority"></div>
      <div><label for="loostream_timeout">Timeout (s)</label><input type="number" id="loostream_timeout" min="1" max="120" value="$loostream_timeout"></div>
    </div>
    <div class="row">
      <div><label for="loostream_pseudo">Pseudo (obligatoire)</label><input type="text" id="loostream_pseudo" value="$loostream_pseudo" placeholder="DowFlow"></div>
      <div><label for="loostream_tmdb_key">Clé API TMDB (optionnelle)</label><input type="password" id="loostream_tmdb_key" value="" autocomplete="new-password" placeholder="$loostream_tmdb_state"></div>
      <div><label for="loostream_proxy">Mode de livraison</label><select id="loostream_proxy" style="width:100%;background:#0a0f16;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:9px 10px">$proxy_options</select></div>
    </div>
    <button type="button" class="btn" id="apply-loostream">Configurer LooStream</button>
    <p class="small" id="loostream-setup-state">$loostream_setup_state</p>
  </details>

  <details class="engine-config"><summary>Configuration Keyless local — briques et latence</summary>
    <div class="row">
      <div><label for="keyless_url">URL Keyless local</label><input type="text" id="keyless_url" value="$keyless_url" placeholder="http://127.0.0.1:7010"></div>
      <div><label for="keyless_priority">Priorité</label><input type="number" id="keyless_priority" min="0" max="1000" value="$keyless_priority"></div>
      <div><label for="keyless_timeout">Timeout (s)</label><input type="number" id="keyless_timeout" min="1" max="120" value="$keyless_timeout"></div>
    </div>
    <p class="small">Keyless local agrège un index public sans clé, puis les briques locales si elles tournent (Prowlarr, torrents-api, Bitmagnet). Démarrage : <code>python -m keyless_core</code> · diagnostic : <code>/health</code>.</p>
  </details>

  <p class="small">Un moteur en ligne mais sans flux reste affiché comme non validé : WAStream exige un débrideur et une source. LooStream fonctionne avec le pseudo seul (sources par titre) ; la clé TMDB débloque les sources par identifiant. Keyless local ne demande aucune clé.</p>
</div>

<div class="card">
  <h2>Recherche et qualité</h2>
  <p class="muted">Le classement est natif : résolution, HDR, codec, langues, taille, fiabilité et latence.</p>
  <div class="row">
    <div><label for="search_profile">Profil de recherche</label>
      <select id="search_profile" style="width:100%;background:#0a0f16;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:9px 10px">
        <option value="fast" $profile_fast>Rapide · grâce courte, annulation des lents</option>
        <option value="balanced" $profile_balanced>Équilibré · partiels raisonnables</option>
        <option value="complete" $profile_complete>Complet · attend tous les moteurs</option>
      </select></div>
    <div><label for="preferred_quality">Qualité préférée</label>
      <select id="preferred_quality" style="width:100%;background:#0a0f16;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:9px 10px">
        <option value="auto" $quality_auto>Auto (meilleure disponible)</option>
        <option value="2160p" $quality_2160>2160p / 4K</option>
        <option value="1080p" $quality_1080>1080p</option>
        <option value="720p" $quality_720>720p</option>
        <option value="480p" $quality_480>480p</option>
      </select></div>
    <div><label for="max_results">Résultats maximum</label><input type="number" id="max_results" min="1" max="200" value="$max_results"></div>
    <div><label for="overall_timeout">Timeout global (s)</label><input type="number" id="overall_timeout" min="5" max="120" value="$overall_timeout"></div>
  </div>
  <details class="more">
  <summary>Filtres, langues et cache</summary>
  <div class="row">
    <div><label for="min_resolution">Résolution minimale</label>
      <select id="min_resolution" style="width:100%;background:#0a0f16;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:9px 10px">
        <option value="auto" $min_auto>Aucune contrainte</option>
        <option value="2160p" $min_2160>2160p</option>
        <option value="1440p" $min_1440>1440p</option>
        <option value="1080p" $min_1080>1080p</option>
        <option value="720p" $min_720>720p</option>
        <option value="480p" $min_480>480p</option>
      </select></div>
    <div><label for="excluded_qualities">Résolutions exclues</label><input type="text" id="excluded_qualities" value="$excluded_qualities" placeholder="360p, 480p"></div>
    <div><label for="max_size_gb">Taille maximale (Go, 0 = illimité)</label><input type="number" id="max_size_gb" min="0" max="2000" step="0.5" value="$max_size_gb"></div>
  </div>
  <div class="row">
    <div><label for="preferred_audio_languages">Langues audio préférées (codes, séparés par des virgules)</label><input type="text" id="preferred_audio_languages" value="$preferred_audio_languages" placeholder="fr, en"></div>
    <div><label for="preferred_subtitles">Sous-titres préférés (codes)</label><input type="text" id="preferred_subtitles" value="$preferred_subtitles" placeholder="fr"></div>
  </div>
  <div class="check"><input type="checkbox" id="prefer_hdr" $prefer_hdr_checked> <label for="prefer_hdr">Privilégier HDR</label></div>
  <div class="check"><input type="checkbox" id="prefer_dolby_vision" $prefer_dv_checked> <label for="prefer_dolby_vision">Privilégier Dolby Vision</label></div>
  <div class="check"><input type="checkbox" id="prefer_hevc" $prefer_hevc_checked> <label for="prefer_hevc">Privilégier HEVC / x265</label></div>
  <div class="check"><input type="checkbox" id="cache_enabled" $cache_enabled_checked> <label for="cache_enabled">Activer le cache des résultats</label></div>
  <div class="check"><input type="checkbox" id="cache_stable_only" $cache_stable_checked> <label for="cache_stable_only">Ne mettre en cache que les identifiants stables (recommandé)</label></div>
  <div class="row">
    <div><label for="cache_ttl">TTL du cache (s)</label><input type="number" id="cache_ttl" min="5" max="3600" value="$cache_ttl"></div>
    <div><label for="cache_max_entries">Entrées maximum</label><input type="number" id="cache_max_entries" min="1" max="256" value="$cache_max_entries"></div>
    <div><label for="cache_url_ttl">TTL des URLs temporaires (s)</label><input type="number" id="cache_url_ttl" min="5" max="300" value="$cache_url_ttl"></div>
  </div>
  <p class="muted">Avec l'option recommandée, un résultat contenant seulement une URL temporaire n'est jamais réutilisé.</p>
  </details>
</div>

<details class="card">
  <summary>Performances</summary>
  <div class="row">
    <div><label for="max_concurrent_searches">Recherches simultanées</label><input type="number" id="max_concurrent_searches" min="1" max="12" value="$max_concurrent_searches"></div>
    <div><label for="engine_retries">Tentatives par moteur</label><input type="number" id="engine_retries" min="0" max="2" value="$engine_retries"></div>
    <div><label for="first_result_grace">Attente après le premier résultat (s)</label><input type="number" id="first_result_grace" min="0.5" max="15" step="0.5" value="$first_result_grace"></div>
    <div><label for="availability_history_size">Taille de l'historique de disponibilité</label><input type="number" id="availability_history_size" min="8" max="512" value="$availability_history_size"></div>
  </div>
  <div class="check"><input type="checkbox" id="adaptive_timeouts" $adaptive_timeouts_checked> <label for="adaptive_timeouts">Timeouts adaptatifs (bornés par le timeout moteur)</label></div>
  <div class="check"><input type="checkbox" id="monitoring_enabled" $monitoring_checked> <label for="monitoring_enabled">Surveillance CPU/RAM et diagnostics</label></div>
</details>

<details class="card">
  <summary>Intégrations (facultatif)</summary>
  <p class="muted">Désactivées par défaut : aucun appel réseau.</p>
  <div class="check"><input type="checkbox" id="tmdb_enabled" $tmdb_checked> <label for="tmdb_enabled">TMDB ($tmdb_configured)</label></div>
  <label for="tmdb_api_key">Clé API TMDB</label>
  <input type="password" id="tmdb_api_key" value="" autocomplete="new-password" placeholder="laisser vide pour conserver">

  <div class="check"><input type="checkbox" id="aiostreams_enabled" $aiostreams_checked> <label for="aiostreams_enabled">AIOStreams ($aiostreams_configured)</label></div>
  <label for="aiostreams_url">URL AIOStreams</label>
  <input type="text" id="aiostreams_url" value="$aiostreams_url" placeholder="http://127.0.0.1:3000">
  <label for="aiostreams_api_key">Clé API AIOStreams</label>
  <input type="password" id="aiostreams_api_key" value="" autocomplete="new-password" placeholder="laisser vide pour conserver">

  <div class="check"><input type="checkbox" id="trakt_enabled" $trakt_checked> <label for="trakt_enabled">Trakt ($trakt_configured)</label></div>
  <label for="trakt_client_id">Client ID Trakt</label>
  <input type="password" id="trakt_client_id" value="" autocomplete="new-password" placeholder="laisser vide pour conserver">

  <div class="check"><input type="checkbox" id="clear_secrets"> <label for="clear_secrets">Effacer les secrets enregistrés</label></div>
</details>

<details class="card">
  <summary>Diagnostics</summary>
  <table>
    <tr><th>Comet</th><td>$diag_comet</td></tr>
    <tr><th>Moteurs</th><td>$diag_engines</td></tr>
    <tr><th>Delivery</th><td>$diag_delivery</td></tr>
    <tr><th>MediaFlow</th><td>$diag_mediaflow</td></tr>
    <tr><th>Catalogue local</th><td>$diag_catalog</td></tr>
    <tr><th>Services locaux</th><td>$diag_services</td></tr>
    <tr><th>Cache / disponibilité</th><td>$diag_cache</td></tr>
    <tr><th>Fiabilité persistante</th><td>$diag_reliability</td></tr>
    <tr><th>Dernière recherche</th><td>$diag_last_search</td></tr>
    <tr><th>Version</th><td>$diag_version</td></tr>
    <tr><th>Fichier de configuration</th><td><code>$diag_config_path</code></td></tr>
  </table>
  <p class="small"><a href="/health">/health</a> · <a href="/delivery/status">/delivery/status</a> · <a href="/unified/status">/unified/status</a> · <a href="/system/status">/system/status</a> · <a href="/reliability/status">/reliability/status</a></p>
</details>

<div class="savebar">
  <button type="button" id="save-button">Enregistrer</button>
  <span id="save-state" class="small"></span>
</div>
</form>
<p class="footer">$addon_name $version · secrets locaux, jamais réaffichés · sauvegarde horodatée à chaque enregistrement</p>
</main>
<script>
function checked(id) { return document.getElementById(id).checked; }
function val(id) { return document.getElementById(id).value; }
document.getElementById('save-button').addEventListener('click', async function () {
  const delivery = {
    direct_enabled: checked('direct_enabled'),
    http_enabled: checked('http_enabled'),
    hls_enabled: checked('hls_enabled'),
    mediaflow_enabled: checked('mediaflow_enabled'),
    allowed_domains: val('allowed_domains'),
    allowed_ports: val('allowed_ports'),
    max_connections: Number(val('max_connections')),
    connect_timeout: Number(val('connect_timeout')),
    read_timeout: Number(val('read_timeout')),
    max_redirects: Number(val('max_redirects')),
    max_playlist_bytes: Number(val('max_playlist_bytes')),
    max_stream_bytes: Number(val('max_stream_bytes')),
    mediaflow_url: val('mediaflow_url')
  };
  const integrations = {
    tmdb_enabled: checked('tmdb_enabled'),
    aiostreams_enabled: checked('aiostreams_enabled'),
    aiostreams_url: val('aiostreams_url'),
    trakt_enabled: checked('trakt_enabled')
  };
  const engines = {
    comet: {enabled: checked('comet_enabled'), url: val('comet_url'), priority: Number(val('comet_priority')), timeout: Number(val('comet_timeout'))},
    wastream: {enabled: checked('wastream_enabled'), url: val('wastream_url'), priority: Number(val('wastream_priority')), timeout: Number(val('wastream_timeout'))},
    loostream: {enabled: checked('loostream_enabled'), url: val('loostream_url'), priority: Number(val('loostream_priority')), timeout: Number(val('loostream_timeout'))},
    keyless: {enabled: checked('keyless_enabled'), url: val('keyless_url'), priority: Number(val('keyless_priority')), timeout: Number(val('keyless_timeout'))}
  };
  const preferences = {
    search_profile: val('search_profile'),
    preferred_quality: val('preferred_quality'),
    preferred_audio_languages: val('preferred_audio_languages').split(',').map(function (item) { return item.trim(); }).filter(Boolean),
    preferred_subtitles: val('preferred_subtitles').split(',').map(function (item) { return item.trim(); }).filter(Boolean),
    prefer_hdr: checked('prefer_hdr'),
    prefer_dolby_vision: checked('prefer_dolby_vision'),
    prefer_hevc: checked('prefer_hevc'),
    max_results: Number(val('max_results')),
    cache_enabled: checked('cache_enabled'),
    cache_ttl: Number(val('cache_ttl')),
    cache_max_entries: Number(val('cache_max_entries')),
    overall_timeout: Number(val('overall_timeout')),
    first_result_grace: Number(val('first_result_grace')),
    min_resolution: val('min_resolution'),
    excluded_qualities: val('excluded_qualities').split(',').map(function (item) { return item.trim(); }).filter(Boolean),
    max_size_gb: Number(val('max_size_gb')),
    adaptive_timeouts: checked('adaptive_timeouts'),
    max_concurrent_searches: Number(val('max_concurrent_searches')),
    engine_retries: Number(val('engine_retries')),
    availability_history_size: Number(val('availability_history_size')),
    cache_stable_only: checked('cache_stable_only'),
    cache_url_ttl: Number(val('cache_url_ttl')),
    monitoring_enabled: checked('monitoring_enabled')
  };
  if (checked('clear_secrets')) {
    delivery.mediaflow_api_password = '';
    integrations.tmdb_api_key = '';
    integrations.aiostreams_api_key = '';
    integrations.trakt_client_id = '';
  } else {
    if (val('mediaflow_api_password')) { delivery.mediaflow_api_password = val('mediaflow_api_password'); }
    if (val('tmdb_api_key')) { integrations.tmdb_api_key = val('tmdb_api_key'); }
    if (val('aiostreams_api_key')) { integrations.aiostreams_api_key = val('aiostreams_api_key'); }
    if (val('trakt_client_id')) { integrations.trakt_client_id = val('trakt_client_id'); }
  }
  const state = document.getElementById('save-state');
  state.textContent = 'Enregistrement...';
  try {
    const response = await fetch('/api/config', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({delivery: delivery, integrations: integrations, engines: engines, preferences: preferences})
    });
    const data = await response.json();
    if (!response.ok) {
      state.textContent = data.detail || 'Erreur de configuration';
      state.className = 'bad';
      return;
    }
    state.textContent = 'Configuration enregistrée.' + (data.backup ? ' Sauvegarde : ' + data.backup : '');
    state.className = 'ok';
    if (typeof markSaved === 'function') { markSaved(); }
  } catch (error) {
    state.textContent = 'Erreur réseau : ' + error;
    state.className = 'bad';
  }
});
</script>
<script>
// ---------------------------------------------------------------------------
// Navigation, brouillon local et tableau Engines.
// Aucune sauvegarde n'est déclenchée par une simple modification de champ.
// ---------------------------------------------------------------------------
const CONFIG_REVISION = '$config_revision';
const DRAFT_KEY = 'dowflow-config-draft-v2';
const TEST_DEFAULT = 'tt0012349';

function $(id) { return document.getElementById(id); }
function field(id) { return $(id); }

function snapshotFields() {
  const values = {};
  const nodes = document.querySelectorAll('#config-form input, #config-form select, #config-form textarea');
  for (let i = 0; i < nodes.length; i += 1) {
    const node = nodes[i];
    if (!node.id || node.id.indexOf('test-') === 0) { continue; }
    if (node.type === 'password') { values[node.id] = node.value ? '***' : ''; continue; }
    if (node.type === 'checkbox') { values[node.id] = node.checked; continue; }
    values[node.id] = node.value;
  }
  return values;
}

let baseline = null;

function isDirty() {
  return baseline !== null && JSON.stringify(snapshotFields()) !== JSON.stringify(baseline);
}

function saveDraft() {
  try {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify({revision: CONFIG_REVISION, fields: snapshotFields()}));
  } catch (error) { /* stockage indisponible : le brouillon est simplement ignoré */ }
}

function clearDraft() {
  try { sessionStorage.removeItem(DRAFT_KEY); } catch (error) { /* ignoré */ }
}

function flash(text, kind) {
  const pill = $('dirty-pill');
  if (!pill) { return; }
  pill.textContent = text;
  pill.className = 'pill' + (kind ? ' ' + kind : '');
}

function updateDirty() {
  const dirty = isDirty();
  const save = $('save-button');
  if (save) { save.disabled = !dirty; save.title = dirty ? '' : 'Aucune modification à enregistrer'; }
  flash(dirty ? 'modifications non enregistrées' : 'aucune modification', dirty ? 'dirty' : '');
  if (dirty) { saveDraft(); } else { clearDraft(); }
}

function markSaved() {
  baseline = snapshotFields();
  clearDraft();
  updateDirty();
}

function restoreDraft() {
  let draft = null;
  try { draft = JSON.parse(sessionStorage.getItem(DRAFT_KEY) || 'null'); } catch (error) { draft = null; }
  if (!draft || draft.revision !== CONFIG_REVISION || !draft.fields) {
    clearDraft();
    return false;
  }
  let restored = false;
  Object.keys(draft.fields).forEach(function (id) {
    const node = field(id);
    if (!node) { return; }
    if (node.type === 'password') {
      if (draft.fields[id] === '***' && !node.value) { return; }
      return;
    }
    if (node.type === 'checkbox') { node.checked = !!draft.fields[id]; }
    else if (node.value !== draft.fields[id]) { node.value = draft.fields[id]; }
    restored = true;
  });
  return restored;
}

function warnUnsaved() {
  if (!isDirty()) { return true; }
  return window.confirm('Des modifications ne sont pas enregistrées. Quitter la configuration quand même ?');
}

function tryClose() {
  window.close();
  window.setTimeout(function () {
    const help = $('nav-help');
    if (!help) { return; }
    help.innerHTML = 'Fermeture refusée par le navigateur : fermez cet onglet.';
    help.className = 'small bad';
  }, 400);
}

// ---------------------------------------------------------------------------
// Addon : état réel dans le profil Stremio + installation en un clic.
// ---------------------------------------------------------------------------
async function refreshAddonState() {
  const pill = $('addon-state');
  const hint = $('addon-hint');
  if (!pill) { return; }
  try {
    const response = await fetch('/api/addon', {cache: 'no-store'});
    const data = await response.json();
    pill.className = 'pill ' + (data.installed && data.url_matches ? 'saved' : 'dirty');
    pill.textContent = !data.installed
      ? 'absent de Stremio'
      : (data.url_matches ? 'installé · actif' : 'installé · URL différente');
    if (hint) {
      hint.textContent = data.installed
        ? 'Profil : ' + data.profile + ' · source : ' + (data.url || 'inconnue')
        : 'Profil introuvable ou addon non installé : utilise le bouton ci-dessus.';
    }
  } catch (error) {
    pill.className = 'pill bad';
    pill.textContent = 'état indisponible';
  }
}

const installButton = $('install-addon');
if (installButton) {
  installButton.addEventListener('click', async function () {
    const pill = $('addon-state');
    installButton.disabled = true;
    if (pill) { pill.className = 'pill'; pill.textContent = 'installation…'; }
    try {
      const response = await fetch('/api/addon/install', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
      const data = await response.json();
      if (!response.ok) {
        if (pill) { pill.className = 'pill bad'; pill.textContent = data.detail || 'échec'; }
      } else if (pill) {
        pill.className = 'pill saved';
        pill.textContent = 'installé · relance Stremio (Ctrl+R)';
      }
    } catch (error) {
      if (pill) { pill.className = 'pill bad'; pill.textContent = 'erreur réseau'; }
    }
    installButton.disabled = false;
    refreshAddonState();
  });
}
refreshAddonState();

function stremioReferrer() {
  const referrer = document.referrer || '';
  try {
    const source = new URL(referrer);
    const host = source.hostname || '';
    if (/(^|\\.)stremio\\.com$/i.test(host) || /(^|\\.)strem\\.io$/i.test(host) || source.port === '8080') {
      return source;
    }
  } catch (error) { /* pas de référent exploitable */ }
  return null;
}

function stremioWebUrl() {
  const source = stremioReferrer();
  if (source) { return source.origin + '/'; }
  return location.protocol + '//' + location.hostname + ':8080';
}

function isEmbeddedClient() {
  return !!(window.chrome && window.chrome.webview) ||
    /Electron|QtWebEngine|Stremio/i.test(navigator.userAgent);
}

const backButton = $('back-stremio');
if (backButton) {
  backButton.addEventListener('click', function () {
    if (!warnUnsaved()) { return; }
    if (history.length > 1) {
      // Page ouverte depuis Stremio (onglet du navigateur ou fenêtre DowFlow) :
      // l'historique ramène à la page précédente, sans passer par le web.
      history.back();
      return;
    }
    if (isEmbeddedClient()) {
      // Client embarqué sans historique : on garde la page DowFlow ouverte au
      // lieu de charger Stremio Web ou de fermer la fenêtre.
      return;
    }
    // Navigateur : Stremio Web est rouvert dans le même onglet.
    window.location.assign(stremioWebUrl());
  });
}
const closeButton = $('close-config');
if (closeButton) {
  closeButton.addEventListener('click', function () {
    if (!warnUnsaved()) { return; }
    tryClose();
  });
}
window.addEventListener('beforeunload', function (event) {
  if (!isDirty()) { return undefined; }
  event.preventDefault();
  event.returnValue = '';
  return '';
});

// ---------------------------------------------------------------------------
// Engines : état réel, test, redémarrage.
// ---------------------------------------------------------------------------
function setState(engine, online, message) {
  const wrap = $('state-' + engine);
  const text = $('state-text-' + engine);
  if (wrap) { wrap.className = 'state ' + (online ? 'online' : 'offline'); }
  if (text) { text.textContent = message; }
}

function updateEngineRow(data) {
  const engine = data.id;
  if (!engine || !$('state-' + engine)) { return; }
  const online = !!data.online;
  const message = data.message || (online ? 'en ligne' : 'hors ligne');
  setState(engine, online, message);
  // Un test en direct envoie latency_ms/count, le rafraîchissement périodique
  // envoie last_latency_ms/last_count : on garde la valeur affichée quand la
  // mise à jour n'en apporte pas, au lieu de remettre « — ».
  if ($('latency-' + engine)) {
    const latency = data.latency_ms != null ? data.latency_ms : data.last_latency_ms;
    if (latency != null) { $('latency-' + engine).textContent = latency + ' ms'; }
  }
  if ($('count-' + engine)) {
    const count = data.count != null ? data.count : data.last_count;
    if (count != null) { $('count-' + engine).textContent = String(count); }
  }
  if ($('error-' + engine)) {
    const error = data.error || data.last_error || data.configuration_hint || '';
    $('error-' + engine).textContent = error || '—';
    $('error-' + engine).className = error ? 'small bad' : 'small';
  }
}

async function refreshEngines() {
  try {
    const response = await fetch('/api/engines', {cache: 'no-store'});
    if (!response.ok) { return; }
    const data = await response.json();
    (data.engines || []).forEach(updateEngineRow);
    document.querySelectorAll('[data-restart]').forEach(function (button) {
      const name = button.getAttribute('data-restart');
      const service = (data.services || {})[name] || {};
      const running = !!service.running;
      button.textContent = running ? 'Redémarrer' : 'Démarrer';
      button.disabled = running && !service.owned;
      button.title = !running
        ? 'Démarrer via le Service Manager'
        : (service.owned ? 'Redémarrer via le Service Manager' : 'Processus non possédé par DowFlow : arrêt refusé');
    });
  } catch (error) { /* le serveur local est peut-être en cours de redémarrage */ }
}

async function restartEngine(name) {
  const state = $('error-' + name);
  if (state) { state.textContent = 'redémarrage…'; state.className = 'small'; }
  try {
    const response = await fetch('/api/services/restart', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: name})
    });
    const data = await response.json();
    if (!response.ok) {
      if (state) { state.textContent = data.detail || 'redémarrage refusé'; state.className = 'small bad'; }
      return;
    }
    if (state) { state.textContent = data.message || 'redémarré'; state.className = 'small ok'; }
    await refreshEngines();
  } catch (error) {
    if (state) { state.textContent = 'erreur réseau : ' + error; state.className = 'small bad'; }
  }
}

function testEngines(only) {
  const mediaType = $('test-media-type') ? $('test-media-type').value : 'movie';
  const itemId = ($('test-media-id') && $('test-media-id').value.trim()) || TEST_DEFAULT;
  const params = new URLSearchParams({media_type: mediaType, item_id: itemId});
  if (only) { params.set('engines', only); }
  const buttons = document.querySelectorAll('[data-test]');
  const total = only ? 1 : Math.max(1, buttons.length);
  let done = 0;
  const state = $('test-all-state');
  const bar = $('test-progress');
  if (state) { state.textContent = 'test en cours sur ' + itemId + '…'; state.className = 'small'; }
  if (bar) { bar.style.width = '5%'; }
  if (typeof EventSource === 'undefined') {
    if (state) { state.textContent = 'flux de test non supporté par ce navigateur'; }
    return;
  }
  const source = new EventSource('/api/engines/test/stream?' + params.toString());
  source.onmessage = function (event) {
    let data = null;
    try { data = JSON.parse(event.data); } catch (error) { return; }
    if (data.event === 'engine') {
      done += 1;
      updateEngineRow({
        id: data.id,
        online: data.ok,
        message: data.ok
          ? (data.count > 0 ? data.count + ' flux' : 'aucun flux')
          : (data.error_kind === 'unconfigured' ? 'non configuré' : (data.error || 'échec')),
        latency_ms: data.latency_ms,
        count: data.count,
        error: data.ok ? (data.count > 0 ? '' : 'aucun flux retourné') : (data.error || 'échec')
      });
      if (bar) { bar.style.width = Math.min(95, 5 + Math.round((done / total) * 90)) + '%'; }
    } else if (data.event === 'done') {
      source.close();
      if (bar) { bar.style.width = '100%'; }
      if (state) {
        state.textContent = 'terminé : ' + data.results.map(function (item) {
          const result = item.ok
            ? item.count + ' flux / ' + item.latency_ms + ' ms'
            : (item.error_kind === 'unconfigured' ? 'non configuré' : 'échec');
          return item.label + ' ' + result;
        }).join(' · ');
        state.className = 'small';
      }
    }
  };
  source.onerror = function () {
    source.close();
    if (state) { state.textContent = 'flux de test interrompu'; state.className = 'small bad'; }
  };
}

document.querySelectorAll('[data-test]').forEach(function (button) {
  button.addEventListener('click', function () { testEngines(button.getAttribute('data-test')); });
});
document.querySelectorAll('[data-restart]').forEach(function (button) {
  button.addEventListener('click', function () { restartEngine(button.getAttribute('data-restart')); });
});
if ($('test-all')) { $('test-all').addEventListener('click', function () { testEngines(null); }); }

async function applyEngine(engine) {
  const state = $(engine + '-setup-state');
  const body = {engine: engine};
  if (engine === 'wastream') {
    body.source_url = $('wastream_source_url') ? $('wastream_source_url').value.trim() : '';
    body.debrid_service = $('wastream_debrid_service') ? $('wastream_debrid_service').value : '';
    body.debrid_api_key = $('wastream_debrid_key') ? $('wastream_debrid_key').value.trim() : '';
    body.tmdb_api_token = $('wastream_tmdb_token') ? $('wastream_tmdb_token').value.trim() : '';
    body.password = $('wastream_password') ? $('wastream_password').value : '';
  } else {
    body.pseudo = $('loostream_pseudo') ? $('loostream_pseudo').value.trim() : '';
    body.tmdb_api_key = $('loostream_tmdb_key') ? $('loostream_tmdb_key').value.trim() : '';
    body.proxy_mode = $('loostream_proxy') ? $('loostream_proxy').value : 'direct';
  }
  if (state) { state.textContent = 'application en cours…'; state.className = 'small'; }
  try {
    const response = await fetch('/api/engines/setup', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)
    });
    const data = await response.json();
    if (!response.ok) {
      if (state) { state.textContent = data.detail || 'échec de configuration'; state.className = 'small bad'; }
      return;
    }
    if (state) {
      state.textContent = data.message + (data.issues && data.issues.length ? ' · ' + data.issues.join(' · ') : '');
      state.className = 'small ' + (data.ok ? 'ok' : 'bad');
    }
    if (data.url && $(engine + '_url')) { $(engine + '_url').value = data.url; }
    if (engine === 'wastream' && $('wastream_debrid_key')) { $('wastream_debrid_key').value = ''; }
    if (engine === 'wastream' && $('wastream_tmdb_token')) { $('wastream_tmdb_token').value = ''; }
    if (engine === 'loostream' && $('loostream_tmdb_key')) { $('loostream_tmdb_key').value = ''; }
    updateDirty();
    await refreshEngines();
  } catch (error) {
    if (state) { state.textContent = 'erreur réseau : ' + error; state.className = 'small bad'; }
  }
}

if ($('apply-wastream')) { $('apply-wastream').addEventListener('click', function () { applyEngine('wastream'); }); }
if ($('apply-loostream')) { $('apply-loostream').addEventListener('click', function () { applyEngine('loostream'); }); }

// Le formulaire n'autosauvegarde rien : un clic sans modification est ignoré.
const originalSave = $('save-button');
if (originalSave) {
  originalSave.addEventListener('click', function (event) {
    if (!isDirty()) {
      event.preventDefault();
      event.stopImmediatePropagation();
      flash('aucune modification à enregistrer', '');
    }
  }, true);
}

const form = $('config-form');
if (form) {
  form.addEventListener('input', updateDirty);
  form.addEventListener('change', updateDirty);
}

baseline = snapshotFields();
restoreDraft();
updateDirty();
refreshEngines();
window.setInterval(refreshEngines, 15000);
</script>
</body></html>"""
)


def _clean_json_id(value: str) -> str:
    return value[:-5] if value.endswith(".json") else value


def _manifest(settings: Settings) -> dict:
    return {
        "id": ADDON_ID,
        "version": __version__,
        "name": ADDON_NAME,
        "description": "Catalogue local DowFlow, moteurs Comet/WAStream/LooStream/Keyless local et Delivery Engine HTTP/HLS local.",
        "logo": f"{settings.base_url}/icon.png",
        "types": ["movie", "series"],
        "resources": [
            {"name": "catalog", "types": ["movie", "series"]},
            {
                "name": "meta",
                "types": ["movie", "series"],
                "idPrefixes": ["dowflow:local:"],
            },
            {
                "name": "stream",
                "types": ["movie", "series"],
                "idPrefixes": ["tt", "kitsu", "dowflow:local:"],
            },
        ],
        "catalogs": [
            {
                "type": "movie",
                "id": "dowflow-local-movies",
                "name": "Téléchargements DowFlow",
                "extra": [{"name": "search", "isRequired": False}],
            },
            {
                "type": "series",
                "id": "dowflow-local-series",
                "name": "Téléchargements DowFlow",
                "extra": [{"name": "search", "isRequired": False}],
            },
        ],
        "idPrefixes": ["tt", "kitsu", "dowflow:local:"],
        "behaviorHints": {
            "adult": False,
            "p2p": False,
            "configurable": True,
            "configurationRequired": False,
        },
    }


def _local_stream(request: Request, item) -> dict:
    settings: Settings = request.app.state.settings
    token = make_token(item.download_id, settings.secret, settings.token_ttl)
    hints = {
        "notWebReady": False,
        "bingeGroup": "dowflow-local",
        "filename": item.filename,
    }
    if item.size:
        hints["videoSize"] = item.size
    return {
        "name": "DowFlow · Local",
        "title": f"{item.filename}\n{format_size(item.size)}",
        "url": f"{settings.base_url}/local/{token}",
        "behaviorHints": hints,
    }


def _checked(value: object) -> str:
    return "checked" if value else ""


def _selected(value: object, expected: str) -> str:
    return "selected" if str(value) == expected else ""


def _config_revision(configuration: ExtensionConfig) -> str:
    """Short fingerprint used to discard a stale local draft."""
    payload = json.dumps(configuration.public_dict(), sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _engine_rows(
    configuration: ExtensionConfig,
    engine_statuses: dict,
    services: dict,
    public_engines: dict,
) -> str:
    """Render one row per engine with its real measured state."""
    labels = (
        ("comet", "Comet"),
        ("wastream", "WAStream"),
        ("loostream", "LooStream"),
        ("keyless", "Keyless local"),
    )
    rows: list[str] = []
    for name, label in labels:
        state = engine_statuses.get(name) or {}
        public = public_engines.get(name) or {}
        enabled = bool(state.get("enabled", public.get("enabled")))
        online = bool(state.get("online"))
        service = services.get(name) or {}
        running = bool(service.get("running"))
        owned = bool(service.get("owned"))
        latency = state.get("last_latency_ms")
        count = state.get("last_count")
        message = str(state.get("message") or ("en ligne" if online else "hors ligne"))
        unconfigured = state.get("error_kind") == "unconfigured"
        error = str(state.get("last_error") or "")
        if not error and not online and state.get("error_kind"):
            error = str(state.get("configuration_hint") or message)
        url = str(state.get("url") or public.get("url") or "")
        # A LooStream URL is a long base64 blob: show it short, keep it whole in
        # the tooltip, so every row keeps the same height.
        shown_url = url if len(url) <= 72 else url[:68] + "…"
        restart = '<button type="button" class="btn" data-restart="{0}">{1}</button>'.format(
            name, "Redémarrer" if running else "Démarrer"
        )
        if running and not owned:
            restart = (
                '<button type="button" class="btn" data-restart="{0}" disabled '
                'title="Processus non possédé par DowFlow : arrêt refusé">Redémarrer</button>'
            ).format(name)
        rows.append(
            "<tr id='engine-row-{name}' data-engine='{name}'>"
            "<td class='engine-name'>{label}"
            "<span class='engine-url mono' title='{url}'>{shown_url}</span></td>"
            "<td><input type='checkbox' id='{name}_enabled' {checked}></td>"
            "<td><span class='state {cls}' id='state-{name}'>"
            "<span class='dot'></span><span id='state-text-{name}'>{message}</span></span></td>"
            "<td class='mono' id='latency-{name}'>{latency}</td>"
            "<td class='mono' id='count-{name}'>{count}</td>"
            "<td class='small{error_cls}' id='error-{name}'>{error}</td>"
            "<td><div class='engine-actions'>"
            "<button type='button' class='btn' data-test='{name}'>Tester</button>{restart}"
            "</div></td></tr>".format(
                name=name,
                label=label,
                url=html.escape(url),
                shown_url=html.escape(shown_url),
                checked=_checked(enabled),
                cls="online" if online else ("unconfigured" if unconfigured else "offline"),
                message=html.escape(message),
                latency=f"{latency} ms" if latency is not None else "—",
                count=count if count is not None else "—",
                error=html.escape(error) or "—",
                error_cls="" if unconfigured else (" bad" if error else ""),
                restart=restart,
            )
        )
    return "\n".join(rows)


def _option_rows(values: tuple[str, ...], current: str) -> str:
    return "".join(
        f'<option value="{html.escape(value)}" {_selected(current, value)}>'
        f"{html.escape(value)}</option>"
        for value in values
    )


def _origin(url: str, default: str) -> str:
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return default
    if parts.scheme in {"http", "https"} and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return default


def _wastream_hint(engine: dict) -> str:
    parts = [
        "débrideur configuré" if engine.get("debrid_configured") else "clé débrideur absente",
        "jeton TMDB présent" if engine.get("tmdb_configured") else "jeton TMDB absent",
        "URL utilisateur présente"
        if parse_wastream_url(str(engine.get("url") or ""))["prefixed"]
        else "URL sans préfixe utilisateur",
        "source déclarée" if engine.get("source_url") else "domaine source non déclaré",
    ]
    return " · ".join(parts)


def _loostream_hint(configuration: ExtensionConfig) -> str:
    issues = loostream_url_issues(configuration.engines.loostream.url)
    return " · ".join(issues) if issues else "configuration complète · pseudo présent (clé TMDB optionnelle)"


def _apply_extension_config(request: Request, config: ExtensionConfig) -> None:
    """Swap the live configuration and rebuild the engine registry."""
    app = request.app
    app.state.extension_config = config
    app.state.engines = build_registry(
        config.engines,
        comet_fallback_url=app.state.settings.comet_url,
        comet_fallback_timeout=app.state.settings.comet_timeout,
    )
    app.state.unified.update(app.state.engines, config.preferences)
    app.state.delivery.update_config(config.delivery)


def _allowed_origins(settings: Settings) -> set[str]:
    return {
        settings.base_url.rstrip("/"),
        f"http://127.0.0.1:{settings.port}",
        f"http://localhost:{settings.port}",
    }


async def _read_json(request: Request) -> dict:
    try:
        payload = await request.json()
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="JSON invalide") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="objet JSON attendu")
    return payload


def _require_own_origin(request: Request, settings: Settings) -> None:
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in _allowed_origins(settings):
        raise HTTPException(status_code=403, detail="origine non autorisée")


def _raise_proxy_error(exc: Exception) -> None:
    if isinstance(exc, TargetTokenError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, DeliveryForbidden):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, DeliveryLimitError):
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": "1"},
        ) from exc
    if isinstance(exc, DeliveryUnavailable):
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if isinstance(exc, DeliveryUpstreamError):
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if isinstance(exc, DeliveryError):
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    raise exc


def create_app(
    settings: Settings | None = None,
    config_path=None,
) -> FastAPI:
    settings = settings or load_settings()
    configuration = load_extension_config(config_path or settings.config_path)
    app = FastAPI(
        title=ADDON_NAME,
        version=__version__,
        docs_url=None,
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.config_path = config_path or settings.config_path
    app.state.service_manager = ServiceManager(Path(__file__).resolve().parent.parent)
    app.state.extension_config = configuration
    app.state.engines = build_registry(
        configuration.engines,
        comet_fallback_url=settings.comet_url,
        comet_fallback_timeout=settings.comet_timeout,
    )
    app.state.reliability = ReliabilityStore(
        settings.db_path.parent / "dowflow-reliability.db"
    )
    app.state.unified = UnifiedSearch(
        app.state.engines,
        configuration.preferences,
        reliability=app.state.reliability,
    )
    app.state.metadata_cache = TTLCache(
        "metadata",
        max_entries=128,
        ttl=300,
    )
    app.state.delivery = DeliveryManager(
        settings.secret,
        settings.token_ttl,
        settings.base_url,
        configuration.delivery,
        reliability=app.state.reliability,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["GET", "HEAD", "OPTIONS"],
        allow_headers=["*"],
        # Stremio Web (https://web.stremio.com) reaches the local addon over
        # HTTP; Chromium sends a Private Network Access preflight.
        allow_private_network=True,
        expose_headers=["Content-Range", "Accept-Ranges", "Content-Length"],
    )

    @app.get("/manifest.json")
    async def manifest() -> JSONResponse:
        return JSONResponse(
            _manifest(settings),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/catalog/{media_type}/{catalog_id}")
    async def catalog(media_type: str, catalog_id: str, request: Request):
        catalog_id = _clean_json_id(catalog_id)
        expected = {
            "movie": "dowflow-local-movies",
            "series": "dowflow-local-series",
        }
        if media_type not in expected or catalog_id != expected[media_type]:
            raise HTTPException(status_code=404, detail="catalog not found")
        items = load_items(settings.db_path)
        metas = catalog_metas(
            items,
            media_type,
            search=request.query_params.get("search"),
        )
        return JSONResponse(
            {"metas": metas},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/meta/{media_type}/{item_id}")
    async def meta(media_type: str, item_id: str):
        item_id = _clean_json_id(item_id)
        cache_key = f"{media_type}:{item_id}"
        cached = app.state.metadata_cache.get(cache_key)
        if cached is not None:
            return JSONResponse(cached, headers={"Cache-Control": "no-store"})
        payload = meta_payload(load_items(settings.db_path), media_type, item_id)
        if payload is None:
            raise HTTPException(status_code=404, detail="meta not found")
        app.state.metadata_cache.set(cache_key, payload)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.get("/stream/{media_type}/{item_id}")
    async def stream(media_type: str, item_id: str, request: Request):
        item_id = _clean_json_id(item_id)
        if media_type not in {"movie", "series"}:
            return JSONResponse({"streams": []}, headers={"Cache-Control": "no-store"})

        if item_id.startswith("dowflow:local:"):
            item = stream_item(load_items(settings.db_path), media_type, item_id)
            streams = [_local_stream(request, item)] if item is not None else []
            return JSONResponse(
                {"streams": streams},
                headers={"Cache-Control": "no-store"},
            )

        try:
            result = await request.app.state.unified.search(media_type, item_id)
            streams = result["streams"]
        except Exception as exc:
            LOGGER.warning("Unified search failed for %s/%s: %s", media_type, item_id, exc)
            streams = []
        return JSONResponse(
            {"streams": streams},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/local/{token}")
    async def local_file(token: str):
        try:
            download_id = parse_token(token, settings.secret)
        except TokenError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        item = next(
            (candidate for candidate in load_items(settings.db_path) if candidate.download_id == download_id),
            None,
        )
        if item is None or item.path.is_symlink() or not item.path.is_file():
            raise HTTPException(status_code=404, detail="file not found")
        if not path_is_allowed(item.path, settings.local_roots):
            raise HTTPException(status_code=403, detail="file outside allowed roots")

        media_type = mimetypes.guess_type(item.filename)[0] or "application/octet-stream"
        return FileResponse(
            item.path,
            media_type=media_type,
            headers={
                "Content-Disposition": "inline",
                "Cache-Control": "private, max-age=0",
            },
        )

    @app.head("/local/{token}")
    async def local_file_head(token: str):
        try:
            download_id = parse_token(token, settings.secret)
        except TokenError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        item = next(
            (candidate for candidate in load_items(settings.db_path) if candidate.download_id == download_id),
            None,
        )
        if item is None or item.path.is_symlink() or not item.path.is_file():
            raise HTTPException(status_code=404, detail="file not found")
        if not path_is_allowed(item.path, settings.local_roots):
            raise HTTPException(status_code=403, detail="file outside allowed roots")

        media_type = mimetypes.guess_type(item.filename)[0] or "application/octet-stream"
        return Response(
            status_code=200,
            headers={
                "Content-Type": media_type,
                "Content-Length": str(item.path.stat().st_size),
                "Accept-Ranges": "bytes",
                "Content-Disposition": "inline",
            },
        )

    @app.get("/proxy/http/{token}")
    @app.head("/proxy/http/{token}")
    async def proxy_http(token: str, request: Request):
        try:
            return await request.app.state.delivery.open_http(
                token, request.headers, "http", request.method
            )
        except Exception as exc:
            _raise_proxy_error(exc)

    @app.get("/proxy/segment/{token}")
    @app.head("/proxy/segment/{token}")
    @app.get("/proxy/segment/{token}/{filename}")
    @app.head("/proxy/segment/{token}/{filename}")
    async def proxy_segment(
        token: str,
        request: Request,
        filename: str | None = None,
    ):
        # filename only preserves the upstream extension for players; the
        # signed token remains the sole source of the destination.
        try:
            return await request.app.state.delivery.open_http(
                token, request.headers, "segment", request.method
            )
        except Exception as exc:
            _raise_proxy_error(exc)

    @app.get("/proxy/hls/{token}")
    @app.get("/proxy/hls/{token}/{filename}")
    async def proxy_hls(
        token: str,
        request: Request,
        filename: str | None = None,
    ):
        try:
            return await request.app.state.delivery.open_hls(token, request.headers)
        except Exception as exc:
            _raise_proxy_error(exc)

    @app.get("/delivery/status")
    async def delivery_status(request: Request):
        return JSONResponse(
            await request.app.state.delivery.status(),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/health")
    async def health(request: Request) -> dict:
        items = load_items(settings.db_path)
        engines = await request.app.state.engines.status_all()
        comet = engines.get("comet", {})
        delivery = await request.app.state.delivery.status(check_mediaflow=False)
        configuration: ExtensionConfig = request.app.state.extension_config
        online = any(
            status.get("online") for status in engines.values() if status.get("enabled")
        )
        return {
            "status": "ok" if online else "degraded",
            "version": __version__,
            "catalog": {
                "items": len(items),
                "bytes": sum(item.size or 0 for item in items),
            },
            "comet": comet,
            "engines": engines,
            "unified": {
                "cache": request.app.state.unified.cache_status(),
                "preferences": configuration.preferences.public_dict(),
            },
            "delivery": delivery,
            "integrations": configuration.integrations.public_dict(),
            "config_error": configuration.load_error,
        }

    @app.get("/unified/status")
    async def unified_status(request: Request):
        result = await request.app.state.unified.status()
        resolved = request.app.state.unified.resolved_profile()
        result["profile"] = resolved.get("profile")
        result["profile_settings"] = resolved
        result["engine_ids"] = [engine.engine_id for engine in request.app.state.engines]
        result["metadata_cache"] = request.app.state.metadata_cache.status()
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/reliability/status")
    async def reliability_status(request: Request):
        return JSONResponse(
            request.app.state.reliability.status(),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/system/status")
    async def system_status(request: Request):
        try:
            result = await asyncio.to_thread(request.app.state.service_manager.status)
        except Exception as exc:
            return JSONResponse(
                {"error": str(exc), "services": {}},
                status_code=200,
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/api/config")
    async def get_config(request: Request):
        configuration: ExtensionConfig = request.app.state.extension_config
        return JSONResponse(
            {
                **configuration.public_dict(),
                "config_path": str(request.app.state.config_path),
                "load_error": configuration.load_error,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/config")
    async def set_config(request: Request):
        origin = request.headers.get("origin")
        if origin and origin.rstrip("/") not in _allowed_origins(settings):
            raise HTTPException(status_code=403, detail="origine non autorisée")
        try:
            payload = await request.json()
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail="JSON invalide") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="objet JSON attendu")

        delivery_payload = payload.get("delivery", {})
        integrations_payload = payload.get("integrations", {})
        engines_payload = payload.get("engines", {})
        preferences_payload = payload.get("preferences", {})
        if not all(
            isinstance(section, dict)
            for section in (
                delivery_payload,
                integrations_payload,
                engines_payload,
                preferences_payload,
            )
        ):
            raise HTTPException(
                status_code=400,
                detail="sections delivery/integrations/engines/preferences invalides",
            )

        current: ExtensionConfig = request.app.state.extension_config
        try:
            new_config = ExtensionConfig(
                delivery=DeliveryConfig.from_mapping(
                    delivery_payload, fallback=current.delivery
                ),
                integrations=IntegrationsConfig.from_mapping(
                    integrations_payload, fallback=current.integrations
                ),
                engines=EnginesConfig.from_mapping(
                    engines_payload, fallback=current.engines
                ),
                preferences=PreferencesConfig.from_mapping(
                    preferences_payload, fallback=current.preferences
                ),
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            backup = save_extension_config(new_config, request.app.state.config_path)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"écriture impossible : {exc}") from exc

        previous = request.app.state.engines
        _apply_extension_config(request, new_config)
        await previous.aclose()
        return JSONResponse(
            {
                **new_config.public_dict(),
                "backup": str(backup) if backup else None,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/engines")
    async def api_engines(request: Request):
        registry = request.app.state.engines
        statuses = await registry.status_all()
        configuration: ExtensionConfig = request.app.state.extension_config
        services: dict = {}
        try:
            snapshot = await asyncio.wait_for(
                asyncio.to_thread(request.app.state.service_manager.status), timeout=1.5
            )
            services = snapshot.get("services") or {}
        except Exception:
            services = {}
        items = []
        for engine in registry:
            state = dict(statuses.get(engine.engine_id) or {})
            state.setdefault("url", engine.base_url)
            items.append(state)
        return JSONResponse(
            {
                "engines": items,
                "services": services,
                "loostream_issues": loostream_url_issues(configuration.engines.loostream.url),
                "wastream_env": wastream_env_status(),
                "profile": request.app.state.unified.resolved_profile(),
            },
            headers={"Cache-Control": "no-store"},
        )

    async def _tests(
        request: Request, media_type: str, item_id: str, names: list[str]
    ) -> list[dict]:
        selected = [
            engine
            for engine in request.app.state.engines
            if not names or engine.engine_id in names
        ]
        results = await asyncio.gather(
            *(engine.probe(media_type, item_id) for engine in selected),
            return_exceptions=True,
        )
        clean: list[dict] = []
        for engine, result in zip(selected, results):
            if isinstance(result, dict):
                clean.append(result)
            else:
                clean.append(
                    {
                        "id": engine.engine_id,
                        "label": engine.label,
                        "ok": False,
                        "count": 0,
                        "latency_ms": 0,
                        "error": str(result),
                        "error_kind": "unexpected",
                    }
                )
        return clean

    @app.post("/api/engines/test")
    async def api_engines_test(request: Request):
        _require_own_origin(request, settings)
        payload = await _read_json(request)
        media_type = str(payload.get("media_type") or "movie")
        item_id = str(payload.get("item_id") or "tt0012349")
        names = [str(name) for name in (payload.get("engines") or []) if name]
        results = await _tests(request, media_type, item_id, names)
        return JSONResponse(
            {"results": results, "media_type": media_type, "item_id": item_id},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/engines/test/stream")
    async def api_engines_test_stream(request: Request):
        """Progressive test: each engine is reported as soon as it answers."""
        media_type = request.query_params.get("media_type", "movie")
        item_id = request.query_params.get("item_id", "tt0012349")
        names = [
            name
            for name in (request.query_params.get("engines") or "").split(",")
            if name.strip()
        ]

        async def events():
            selected = [
                engine
                for engine in request.app.state.engines
                if not names or engine.engine_id in names
            ]
            tasks = [
                asyncio.create_task(engine.probe(media_type, item_id))
                for engine in selected
            ]
            results: list[dict] = []
            for completed in asyncio.as_completed(tasks):
                result = await completed
                results.append(result)
                yield "data: " + json.dumps(
                    {"event": "engine", **result}, ensure_ascii=False
                ) + "\n\n"
            yield "data: " + json.dumps(
                {"event": "done", "results": results}, ensure_ascii=False
            ) + "\n\n"

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    @app.post("/api/engines/setup")
    async def api_engine_setup(request: Request):
        _require_own_origin(request, settings)
        payload = await _read_json(request)
        name = str(payload.get("engine") or "").strip().lower()
        current: ExtensionConfig = request.app.state.extension_config
        issues: list[str] = []
        message = ""

        if name == "loostream":
            engine = current.engines.loostream
            pseudo = str(payload.get("pseudo") or engine.pseudo or "DowFlow").strip()
            tmdb_key = (
                str(payload.get("tmdb_api_key") or "").strip()
                or engine.tmdb_api_key
                or current.integrations.tmdb_api_key
            )
            proxy = str(payload.get("proxy_mode") or engine.proxy_mode)
            quality = {
                "auto": "1080p",
                "2160p": "4K",
                "1440p": "1080p",
                "1080p": "1080p",
                "720p": "720p",
                "480p": "480p",
            }.get(current.preferences.preferred_quality, "1080p")
            loo_config = build_loostream_config(
                pseudo=pseudo,
                tmdb_api_key=tmdb_key,
                proxy_mode=proxy,
                quality=quality,
                mediaflow_url=current.delivery.mediaflow_url,
                mediaflow_password=current.delivery.mediaflow_api_password,
            )
            url = build_loostream_url(
                _origin(engine.url, "http://127.0.0.1:7002"), loo_config
            )
            issues = loostream_url_issues(url)
            new_engine = replace(
                engine,
                enabled=True if not issues else engine.enabled,
                url=url,
                pseudo=pseudo,
                tmdb_api_key=tmdb_key,
                proxy_mode=proxy,
            )
            message = (
                "LooStream configuré : pseudo présent (clé TMDB optionnelle)"
                if not issues
                else "LooStream enregistré, mais il reste des paramètres manquants"
            )
            new_config = replace(
                current, engines=replace(current.engines, loostream=new_engine)
            )
            save_extension_config(new_config, request.app.state.config_path)
            previous = request.app.state.engines
            _apply_extension_config(request, new_config)
            await previous.aclose()
            return JSONResponse(
                {
                    "ok": not issues,
                    "url": url,
                    "issues": issues,
                    "message": message,
                    "decoded": decode_loostream_url(url),
                },
                headers={"Cache-Control": "no-store"},
            )

        if name == "wastream":
            engine = current.engines.wastream
            source_url = str(payload.get("source_url") or engine.source_url or "").strip()
            debrid_service = str(
                payload.get("debrid_service") or engine.debrid_service or "alldebrid"
            )
            debrid_key = (
                str(payload.get("debrid_api_key") or "").strip() or engine.debrid_api_key
            )
            password = str(payload.get("password") or "")
            tmdb_token = (
                str(payload.get("tmdb_api_token") or "").strip()
                or engine.tmdb_api_key
                or current.integrations.tmdb_api_key
            )
            env = await asyncio.to_thread(ensure_wastream_env, source_url=source_url)
            base = parse_wastream_url(engine.url).get("base") or "http://127.0.0.1:7000"
            url = engine.url
            if debrid_key:
                if len(password) < 8:
                    raise HTTPException(
                        status_code=400,
                        detail="Mot de passe utilisateur WAStream requis (8 caractères minimum) pour créer le compte.",
                    )
                result = await asyncio.to_thread(
                    create_wastream_user,
                    base,
                    password=password,
                    debrid_service=debrid_service,
                    debrid_api_key=debrid_key,
                    source_url=source_url,
                    tmdb_api_token=tmdb_token,
                )
                if result.get("ok"):
                    url = str(result.get("url") or url)
                else:
                    issues.append(str(result.get("error") or "échec WAStream"))
            if not debrid_key:
                issues.append(
                    "clé API débrideur absente : WAStream ne peut résoudre aucun lien"
                )
            if not tmdb_token:
                issues.append(
                    "jeton TMDB absent : WAStream échoue sur la résolution de métadonnées (No TMDB token)"
                )
            if not source_url and not env.get("sources"):
                issues.append("aucune source déclarée : WAStream ne trouvera aucun contenu")
            if not parse_wastream_url(url).get("prefixed"):
                issues.append(
                    "URL sans préfixe utilisateur : WAStream répond 404 sur /manifest.json"
                )
            new_engine = replace(
                engine,
                enabled=True if not issues else engine.enabled,
                url=url,
                source_url=source_url,
                debrid_service=debrid_service,
                debrid_api_key=debrid_key,
                tmdb_api_key=tmdb_token,
            )
            new_config = replace(
                current, engines=replace(current.engines, wastream=new_engine)
            )
            save_extension_config(new_config, request.app.state.config_path)
            previous = request.app.state.engines
            _apply_extension_config(request, new_config)
            await previous.aclose()
            return JSONResponse(
                {
                    "ok": not issues,
                    "url": url,
                    "issues": issues,
                    "message": (
                        "WAStream configuré : utilisateur et débrideur enregistrés"
                        if not issues
                        else "WAStream enregistré, mais il reste des paramètres manquants"
                    ),
                },
                headers={"Cache-Control": "no-store"},
            )

        raise HTTPException(status_code=400, detail="moteur inconnu")

    @app.get("/api/addon")
    def api_addon_status(request: Request):
        """Is our addon present in the Stremio profile, and where does it point?"""
        current: Settings = request.app.state.settings
        state = addon_state(current.profile_path, current.manifest_url)
        return JSONResponse(
            {**state, "name": ADDON_NAME, "manifest_url": current.manifest_url},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/addon/install")
    def api_addon_install(request: Request):
        """Write (or repair) the addon descriptor in the local Stremio profile."""
        _require_own_origin(request, settings)
        current: Settings = request.app.state.settings
        try:
            _removed_comet, installed = install_addon(
                current.profile_path, current.manifest_url, keep_comet=True
            )
        except Exception as exc:  # profile missing, manifest unreachable…
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        state = addon_state(current.profile_path, current.manifest_url)
        return JSONResponse(
            {
                "ok": True,
                "installed": installed,
                **state,
                "name": ADDON_NAME,
                "manifest_url": current.manifest_url,
                "message": "Addon installé : relance Stremio (Ctrl+R) pour le voir.",
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/services/restart")
    async def api_service_restart(request: Request):
        _require_own_origin(request, settings)
        payload = await _read_json(request)
        name = str(payload.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="nom de service requis")
        manager: ServiceManager = request.app.state.service_manager
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(manager.restart, [name]), timeout=90
            )
        except asyncio.TimeoutError as exc:
            raise HTTPException(
                status_code=504, detail="redémarrage trop long, état inchangé"
            ) from exc
        except Exception as exc:  # pragma: no cover - defensive
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if name in result.get("stopped", []):
            message = f"{name} redémarré par le Service Manager"
        elif name in result.get("started", []):
            message = f"{name} démarré par le Service Manager"
        else:
            message = (
                f"{name} n'a pas été arrêté : processus externe ou non possédé par DowFlow"
            )
        return JSONResponse(
            {
                "message": message,
                "stopped": result.get("stopped", []),
                "started": result.get("started", []),
                "errors": result.get("errors", []),
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/dowflow", response_class=HTMLResponse)
    async def dowflow(request: Request) -> HTMLResponse:
        items = load_items(settings.db_path)
        groups = series_groups(items)
        movies = [item for item in items if item.kind == "movie"]
        engine_statuses = await request.app.state.engines.status_all()
        comet = engine_statuses.get("comet", {})
        online = bool(comet.get("online"))
        enabled_engines = [
            state for state in engine_statuses.values() if state.get("enabled")
        ]
        online_engines = [
            state for state in enabled_engines if state.get("online")
        ]
        engines_state = ", ".join(
            str(state.get("label") or state.get("id"))
            for state in online_engines
        ) or "aucun moteur en ligne"
        delivery = await request.app.state.delivery.status()
        configuration: ExtensionConfig = request.app.state.extension_config
        profile = configuration.preferences.search_profile
        profile = str(request.app.state.unified.resolved_profile().get("profile", profile))
        profile_labels = {
            "fast": "Rapide",
            "balanced": "Équilibré",
            "complete": "Complet",
        }
        resolved = request.app.state.unified.resolved_profile()
        service_status: dict = {}
        if configuration.preferences.monitoring_enabled:
            try:
                service_status = await asyncio.to_thread(
                    request.app.state.service_manager.status
                )
            except Exception as exc:
                service_status = {"error": str(exc)}
        service_map = service_status.get("services") or {}
        services_online = sum(1 for item in service_map.values() if item.get("running"))
        services_owned = sum(1 for item in service_map.values() if item.get("owned"))
        film_services = (service_status.get("film_service") or {}).get("services") or []
        film_alive = sum(1 for item in film_services if item.get("alive"))
        services_detail = (
            f"{services_owned} géré(s) par DowFlow · {len(service_map)} suivis"
            if service_map
            else "surveillance désactivée"
        )
        if film_services:
            services_detail += (
                f" · film_service : {film_alive}/{len(film_services)} actif(s), lecture seule"
            )
        reliability = request.app.state.reliability.status()
        reliability_engines = f"{len(reliability.get('engines', []))} moteur(s)"
        reliability_detail = (
            f"{reliability.get('stream_entries', 0)} flux observés · "
            f"{sum(int(item.get('successes', 0)) for item in reliability.get('engines', []))} succès moteur"
        )
        modes = [
            name
            for name, enabled in delivery["enabled_modes"].items()
            if enabled
        ]
        mediaflow = delivery["mediaflow"]
        rows = []
        for item in items:
            kind = "Série" if item.kind == "series" else "Film"
            item_id = (
                f"dowflow:local:episode:{item.download_id}"
                if item.kind == "series"
                else f"dowflow:local:{item.download_id}"
            )
            rows.append(
                "<tr>"
                f"<td>{kind}</td>"
                f"<td class='name'>{html.escape(item.title)}</td>"
                f"<td class='mono'>{html.escape(item.filename)}</td>"
                f"<td>{html.escape(format_size(item.size))}</td>"
                f"<td class='mono'>{html.escape(item_id)}</td>"
                "</tr>"
            )
        if not rows:
            rows.append("<tr><td colspan='5'>Aucun fichier téléchargé pour l'instant.</td></tr>")

        page = PAGE.safe_substitute(
            version=html.escape(__version__),
            manifest_url=html.escape(settings.manifest_url),
            movies_url=html.escape(f"{settings.base_url}/catalog/movie/dowflow-local-movies.json"),
            series_url=html.escape(f"{settings.base_url}/catalog/series/dowflow-local-series.json"),
            config_url="/dowflow/config",
            comet_url=html.escape(settings.comet_url),
            comet_class="ok" if online else "bad",
            comet_state="en ligne" if online else "hors ligne",
            engines_online=len(online_engines),
            engines_enabled=len(enabled_engines),
            engines_state=html.escape(engines_state),
            local_count=len(items),
            local_size=html.escape(format_size(sum(item.size or 0 for item in items))),
            movie_count=len(movies),
            series_count=len(groups),
            delivery_state=(
                f"{delivery['connections']['active']}/{delivery['connections']['limit']} connexions"
            ),
            delivery_modes=html.escape(", ".join(modes) or "aucun mode actif"),
            delivery_detail=html.escape(
                f"MediaFlow : {mediaflow.get('message', 'non configuré')} · "
                f"domaines autorisés : {len(delivery['allowed_domains'])}"
            ),
            profile_label=html.escape(profile_labels.get(profile, profile)),
            profile_detail=html.escape(
                f"grâce {float(resolved.get('first_result_grace', 0)):g}s · "
                f"délai global {float(resolved.get('overall_timeout', 0)):g}s"
            ),
            services_online=services_online,
            services_total=len(service_map),
            services_detail=html.escape(services_detail),
            reliability_engines=html.escape(reliability_engines),
            reliability_detail=html.escape(reliability_detail),
            db_path=html.escape(str(settings.db_path)),
            rows="\n".join(rows),
        )
        return HTMLResponse(page)

    @app.get("/dowflow/config", response_class=HTMLResponse)
    async def dowflow_config(request: Request) -> HTMLResponse:
        configuration: ExtensionConfig = request.app.state.extension_config
        public = configuration.public_dict()
        delivery = public["delivery"]
        integrations = public["integrations"]
        engines = public["engines"]
        preferences = public["preferences"]
        async def _service_snapshot() -> dict:
            if not preferences["monitoring_enabled"]:
                return {}
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(request.app.state.service_manager.status),
                    timeout=1.5,
                )
            except Exception as exc:
                return {"error": str(exc)}

        # Every panel is independent: fetch them concurrently instead of paying
        # the sum of their latencies on each page load.
        delivery_result, engines_result, service_status = await asyncio.gather(
            request.app.state.delivery.status(),
            request.app.state.engines.status_all(),
            _service_snapshot(),
            return_exceptions=True,
        )
        if isinstance(delivery_result, dict):
            status = delivery_result
        else:
            status = {
                "mediaflow": {"message": "indisponible"},
                "enabled_modes": {},
                "connections": {"active": 0, "limit": 0},
                "allowed_domains": [],
            }
        if not isinstance(service_status, dict):
            service_status = {"error": str(service_status)}
        engine_statuses = engines_result if isinstance(engines_result, dict) else {}
        mediaflow = status.get("mediaflow", {"message": "indisponible"})
        comet = engine_statuses.get("comet", {})
        cache_status = request.app.state.unified.cache_status()
        last_search = request.app.state.unified.last_search()
        active_engines = [
            f"{state.get('label', engine_id)} : "
            f"{'en ligne' if state.get('online') else 'hors ligne'}"
            for engine_id, state in engine_statuses.items()
            if state.get("enabled")
        ]
        diag_engines = ", ".join(active_engines) or "aucun moteur actif"
        service_rows = []
        for name, state in (service_status.get("services") or {}).items():
            state = state if isinstance(state, dict) else {}
            if state.get("running"):
                mode = "géré" if state.get("owned") else "externe"
            else:
                mode = "hors ligne"
            rss = state.get("metrics", {}).get("rss_mb")
            suffix = f" · {rss} Mo" if rss is not None else ""
            service_rows.append(f"{state.get('label', name)} : {mode}{suffix}")
        film_services = (service_status.get("film_service") or {}).get("services") or []
        if film_services:
            alive = sum(1 for item in film_services if item.get("alive"))
            verified = sum(1 for item in film_services if item.get("identity_verified"))
            service_rows.append(
                f"film_service (lecture seule) : {alive}/{len(film_services)} actif(s), "
                f"{verified} identité(s) vérifiée(s)"
            )
        diag_services = " · ".join(service_rows) or "surveillance désactivée ou indisponible"
        cache_result = cache_status.get("result", {})
        cache_availability = cache_status.get("availability", {})
        diag_cache = (
            f"{cache_result.get('entries', 0)} résultat(s) · "
            f"{cache_result.get('url_bypasses', 0)} URL temporaire(s) non mise(s) en cache · "
            f"{cache_availability.get('entries', 0)} observation(s) de session"
        )
        persistent = request.app.state.reliability.status()
        diag_reliability = (
            f"{len(persistent.get('engines', []))} moteur(s) · "
            f"{persistent.get('stream_entries', 0)} flux observés · "
            f"{len(persistent.get('deliveries', []))} type(s) de livraison"
        )
        diag_last_search = (
            f"{last_search.get('counts', {}).get('returned', 0)} flux · "
            f"premier {last_search.get('first_result_ms')} ms · "
            f"total {last_search.get('elapsed_ms')} ms · "
            f"{'partiel' if last_search.get('partial') else 'complet'}"
            if last_search
            else "aucune recherche depuis le démarrage"
        )
        preferred_quality = preferences["preferred_quality"]
        items = load_items(settings.db_path)
        active_modes = [
            name for name, enabled in status["enabled_modes"].items() if enabled
        ]
        load_error_html = ""
        if configuration.load_error:
            load_error_html = (
                "<div class='note bad'>Configuration non chargée : "
                f"{html.escape(configuration.load_error)}</div>"
            )
        page = CONFIG_PAGE.safe_substitute(
            version=html.escape(__version__),
            addon_name=html.escape(ADDON_NAME),
            manifest_url=html.escape(settings.manifest_url),
            stremio_install_url=html.escape(
                settings.manifest_url.replace("https://", "stremio://").replace(
                    "http://", "stremio://"
                )
            ),
            load_error_html=load_error_html,
            direct_checked=_checked(delivery["direct_enabled"]),
            http_checked=_checked(delivery["http_enabled"]),
            hls_checked=_checked(delivery["hls_enabled"]),
            mediaflow_checked=_checked(delivery["mediaflow_enabled"]),
            allowed_domains=html.escape("\n".join(delivery["allowed_domains"])),
            allowed_ports=html.escape(", ".join(str(port) for port in delivery["allowed_ports"])),
            max_connections=delivery["max_connections"],
            connect_timeout=delivery["connect_timeout"],
            read_timeout=delivery["read_timeout"],
            max_redirects=delivery["max_redirects"],
            max_playlist_bytes=delivery["max_playlist_bytes"],
            max_stream_bytes=delivery["max_stream_bytes"],
            mediaflow_url=html.escape(delivery["mediaflow_url"]),
            mediaflow_configured=(
                "mot de passe enregistré"
                if delivery["mediaflow_configured"]
                else "mot de passe non configuré"
            ),
            mediaflow_state=html.escape(str(mediaflow.get("message", "état inconnu"))),
            comet_enabled_checked=_checked(engines["comet"]["enabled"]),
            comet_engine_url=html.escape(
                str(engine_statuses.get("comet", {}).get("url") or engines["comet"]["url"])
            ),
            comet_priority=engines["comet"]["priority"],
            comet_timeout=engines["comet"]["timeout"],
            wastream_enabled_checked=_checked(engines["wastream"]["enabled"]),
            wastream_url=html.escape(engines["wastream"]["url"]),
            wastream_priority=engines["wastream"]["priority"],
            wastream_timeout=engines["wastream"]["timeout"],
            loostream_enabled_checked=_checked(engines["loostream"]["enabled"]),
            loostream_url=html.escape(engines["loostream"]["url"]),
            loostream_priority=engines["loostream"]["priority"],
            loostream_timeout=engines["loostream"]["timeout"],
            keyless_url=html.escape(engines["keyless"]["url"]),
            keyless_priority=engines["keyless"]["priority"],
            keyless_timeout=engines["keyless"]["timeout"],
            engine_rows=_engine_rows(
                configuration,
                engine_statuses,
                service_status.get("services") or {},
                engines,
            ),
            config_revision=_config_revision(configuration),
            wastream_source_url=html.escape(str(engines["wastream"].get("source_url") or "")),
            wastream_debrid_state=(
                "clé enregistrée"
                if engines["wastream"].get("debrid_configured")
                else "clé non configurée"
            ),
            debrid_options=_option_rows(
                DEBRID_SERVICES, str(engines["wastream"].get("debrid_service") or "alldebrid")
            ),
            wastream_setup_state=html.escape(_wastream_hint(engines["wastream"])),
            wastream_tmdb_state=(
                "jeton TMDB enregistré"
                if engines["wastream"].get("tmdb_configured")
                else "jeton TMDB non configuré"
            ),
            loostream_pseudo=html.escape(str(engines["loostream"].get("pseudo") or "")),
            loostream_tmdb_state=(
                "clé TMDB enregistrée"
                if engines["loostream"].get("tmdb_configured")
                else "clé TMDB non configurée (optionnelle)"
            ),
            proxy_options=_option_rows(
                LOO_PROXY_MODES, str(engines["loostream"].get("proxy_mode") or "direct")
            ),
            loostream_setup_state=html.escape(_loostream_hint(configuration)),
            profile_fast=_selected(preferences["search_profile"], "fast"),
            profile_balanced=_selected(preferences["search_profile"], "balanced"),
            profile_complete=_selected(preferences["search_profile"], "complete"),
            quality_auto=_selected(preferred_quality, "auto"),
            quality_2160=_selected(preferred_quality, "2160p"),
            quality_1080=_selected(preferred_quality, "1080p"),
            quality_720=_selected(preferred_quality, "720p"),
            quality_480=_selected(preferred_quality, "480p"),
            preferred_audio_languages=html.escape(
                ", ".join(preferences["preferred_audio_languages"])
            ),
            preferred_subtitles=html.escape(
                ", ".join(preferences["preferred_subtitles"])
            ),
            prefer_hdr_checked=_checked(preferences["prefer_hdr"]),
            prefer_dv_checked=_checked(preferences["prefer_dolby_vision"]),
            prefer_hevc_checked=_checked(preferences["prefer_hevc"]),
            max_results=preferences["max_results"],
            overall_timeout=preferences["overall_timeout"],
            first_result_grace=preferences["first_result_grace"],
            min_auto=_selected(preferences["min_resolution"], "auto"),
            min_2160=_selected(preferences["min_resolution"], "2160p"),
            min_1440=_selected(preferences["min_resolution"], "1440p"),
            min_1080=_selected(preferences["min_resolution"], "1080p"),
            min_720=_selected(preferences["min_resolution"], "720p"),
            min_480=_selected(preferences["min_resolution"], "480p"),
            excluded_qualities=html.escape(", ".join(preferences["excluded_qualities"])),
            max_size_gb=preferences["max_size_gb"],
            adaptive_timeouts_checked=_checked(preferences["adaptive_timeouts"]),
            max_concurrent_searches=preferences["max_concurrent_searches"],
            engine_retries=preferences["engine_retries"],
            availability_history_size=preferences["availability_history_size"],
            cache_enabled_checked=_checked(preferences["cache_enabled"]),
            cache_stable_checked=_checked(preferences["cache_stable_only"]),
            cache_ttl=preferences["cache_ttl"],
            cache_max_entries=preferences["cache_max_entries"],
            cache_url_ttl=preferences["cache_url_ttl"],
            monitoring_checked=_checked(preferences["monitoring_enabled"]),
            tmdb_checked=_checked(integrations["tmdb_enabled"]),
            tmdb_configured=(
                "clé enregistrée" if integrations["tmdb_configured"] else "non configuré"
            ),
            aiostreams_checked=_checked(integrations["aiostreams_enabled"]),
            aiostreams_url=html.escape(integrations["aiostreams_url"]),
            aiostreams_configured=(
                "configuré" if integrations["aiostreams_configured"] else "non configuré"
            ),
            trakt_checked=_checked(integrations["trakt_enabled"]),
            trakt_configured=(
                "client ID enregistré" if integrations["trakt_configured"] else "non configuré"
            ),
            diag_comet=(
                "en ligne" if comet.get("online") else "hors ligne"
            ),
            diag_engines=html.escape(diag_engines),
            diag_delivery=html.escape(", ".join(active_modes) or "aucun mode actif"),
            diag_mediaflow=html.escape(str(mediaflow.get("message", "état inconnu"))),
            diag_catalog=html.escape(f"{len(items)} fichier(s) local(aux)"),
            diag_services=html.escape(diag_services),
            diag_cache=html.escape(diag_cache),
            diag_reliability=html.escape(diag_reliability),
            diag_last_search=html.escape(diag_last_search),
            diag_version=html.escape(__version__),
            diag_config_path=html.escape(str(request.app.state.config_path)),
        )
        return HTMLResponse(page)

    @app.get("/configure", response_class=HTMLResponse)
    async def configure(request: Request) -> HTMLResponse:
        # Stremio's gear button opens this exact path. Serve the local page
        # directly (no redirect) so the browser URL stays on the addon origin.
        return await dowflow_config(request)

    @app.get("/")
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/dowflow")

    @app.get("/icon.png")
    @app.get("/favicon.ico")
    async def icon() -> FileResponse:
        if not ICON_PATH.is_file():
            raise HTTPException(status_code=404, detail="icon not found")
        return FileResponse(
            ICON_PATH,
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    return app


app = create_app()
