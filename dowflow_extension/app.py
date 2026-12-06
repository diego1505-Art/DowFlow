"""FastAPI addon for DowFlow Extension."""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import mimetypes
import os
import re
from dataclasses import replace
from pathlib import Path
from string import Template
from urllib.parse import unquote, urlencode, urlsplit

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
from .catalog import (
    catalog_metas,
    format_size,
    load_items,
    meta_payload,
    path_is_allowed,
    stream_item,
)
from .core import UnifiedSearch
from .core.cache import TTLCache
from .core.reliability import ReliabilityStore
from .delivery import (
    DEBRID_PROVIDERS,
    SOURCE_DEBRID_PROVIDERS,
    DebridConfig,
    DeliveryConfig,
    DeliveryError,
    DeliveryForbidden,
    DeliveryLimitError,
    DeliveryManager,
    DeliveryUnavailable,
    DeliveryUpstreamError,
    EnginesConfig,
    ExtensionConfig,
    IntegrationsConfig,
    PreferencesConfig,
    SourcesConfig,
    TargetTokenError,
    TorznabIndexerConfig,
    apply_central_debrid,
    load_extension_config,
    save_extension_config,
    wastream_debrid_service,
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
from .external_players import (
    ExternalPlayerError,
    available_players,
    launch_external_player,
)
from .install import addon_state
from .install import install as install_addon
from .security import TokenError, make_token, parse_token
from .service_manager import ServiceManager, docker_available
from .settings import Settings, load_settings
from .sources import (
    DebridError,
    DebridPending,
    HashlistError,
    HashlistIdentifyError,
    SourceManager,
    SourceNotFound,
    SourceValidationError,
)
from .sources.page import SOURCES_PAGE
from .sources.streaming import StreamingEngineCache, invalidate_stream_engine
from .worker.broker import redact

LOGGER = logging.getLogger("dowflow_extension")
ICON_PATH = Path(__file__).resolve().parent / "static" / "icon.png"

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
details > summary { cursor:pointer; list-style:none; }
details > summary::-webkit-details-marker { display:none; }
details > summary::before { content:"▸"; color:var(--accent); font-size:12px;
                            display:inline-block; margin-right:7px; }
details[open] > summary::before { content:"▾"; }
details.card > summary { display:flex; gap:9px; align-items:center;
                         font-weight:600; font-size:16px; }
details.card > summary::before { margin-right:0; }
details.card[open] > summary { margin-bottom:6px; }
details.more { border-top:1px solid var(--line); margin-top:12px; padding-top:8px; }
details.more > summary { color:var(--accent); font-size:13px; }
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
details.engine-config { margin-top:10px; border-top:1px solid var(--line); padding-top:10px; }
details.engine-config summary { display:flex; flex-wrap:wrap; align-items:center; gap:9px;
                                cursor:pointer; color:var(--text); font-size:14px; }
.engine-title { font-weight:600; }
.engine-stat { color:var(--muted); font-size:12px; }
details.engine-config .state { font-size:12px; }
.engine-toolbar { display:flex; flex-wrap:wrap; align-items:center; gap:12px; margin-top:12px; }
.engine-toolbar .check { margin:0; }
.engine-toolbar .btn { margin-top:0; padding:6px 10px; font-size:12px; }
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
  <button type="button" class="btn" id="close-config">Fermer</button>
</div>
$load_error_html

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

<details class="card" id="engines-card" open>
  <summary>Engines</summary>
  <p class="muted">Chaque moteur reste indépendant : état réel, latence, résultats et redémarrage.</p>
  <details class="engine-config" id="engine-row-comet" data-engine="comet">
    <summary>$comet_summary</summary>
    <div class="engine-toolbar">$comet_actions</div>
    $comet_error_html
    <div class="row">
      <div><label for="comet_url">URL Comet</label><input type="text" id="comet_url" value="$comet_engine_url" placeholder="http://127.0.0.1:8000"></div>
      <div><label for="comet_priority">Priorité</label><input type="number" id="comet_priority" min="0" max="1000" value="$comet_priority"></div>
      <div><label for="comet_timeout">Timeout (s)</label><input type="number" id="comet_timeout" min="1" max="120" value="$comet_timeout"></div>
    </div>
    <p class="small">Comet n'est jamais modifié par DowFlow ; DowFlow relaie uniquement ses flux.</p>
  </details>

  <details class="engine-config" id="engine-row-wastream" data-engine="wastream">
    <summary>$wastream_summary</summary>
    <div class="engine-toolbar">$wastream_actions</div>
    $wastream_error_html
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

  <details class="engine-config" id="engine-row-loostream" data-engine="loostream">
    <summary>$loostream_summary</summary>
    <div class="engine-toolbar">$loostream_actions</div>
    $loostream_error_html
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

  <details class="engine-config" id="engine-row-keyless" data-engine="keyless">
    <summary>$keyless_summary</summary>
    <div class="engine-toolbar">$keyless_actions</div>
    $keyless_error_html
    <div class="row">
      <div><label for="keyless_url">URL Keyless local</label><input type="text" id="keyless_url" value="$keyless_url" placeholder="http://127.0.0.1:7010"></div>
      <div><label for="keyless_priority">Priorité</label><input type="number" id="keyless_priority" min="0" max="1000" value="$keyless_priority"></div>
      <div><label for="keyless_timeout">Timeout (s)</label><input type="number" id="keyless_timeout" min="1" max="120" value="$keyless_timeout"></div>
    </div>
    <p class="small">Keyless local agrège un index public sans clé, puis les briques locales si elles tournent (Prowlarr, torrents-api, Bitmagnet). Démarrage : <code>python -m keyless_core</code> · diagnostic : <code>/health</code>.</p>
  </details>

  <details class="engine-config" id="engine-row-mediafusion" data-engine="mediafusion">
    <summary>$mediafusion_summary</summary>
    <div class="engine-toolbar">$mediafusion_actions</div>
    $mediafusion_error_html
    <div class="row">
      <div><label for="mediafusion_url">URL MediaFusion</label><input type="text" id="mediafusion_url" value="$mediafusion_url" placeholder="http://127.0.0.1:8010"></div>
      <div><label for="mediafusion_priority">Priorité</label><input type="number" id="mediafusion_priority" min="0" max="1000" value="$mediafusion_priority"></div>
      <div><label for="mediafusion_timeout">Timeout (s)</label><input type="number" id="mediafusion_timeout" min="1" max="120" value="$mediafusion_timeout"></div>
    </div>
    <p class="small">MediaFusion est un addon Rust indépendant (API + worker, PostgreSQL + Redis). Le sidecar local écoute sur <code>8010</code> et nécessite Docker Desktop ; DowFlow peut le démarrer via Docker Compose. Une instance distante fonctionne sans Docker : colle son URL de manifeste ; le préfixe secret est conservé et aucun compte MediaFusion n'est stocké.</p>
    $mediafusion_docker_html
  </details>

  <details class="engine-config"><summary>Source Manager DMM — magnets, collections, débridage</summary>
    <div class="row">
      <div><label for="sources_provider">Débrideur par défaut</label><select id="sources_provider" style="width:100%;background:#0a0f16;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:9px 10px">$sources_provider_options</select></div>
      <div><label for="sources_timeout">Timeout Debrid (s)</label><input type="number" id="sources_timeout" min="5" max="120" value="$sources_timeout"></div>
    </div>
    <div class="row">
      <div><label for="sources_realdebrid_token">Clé Real-Debrid</label><input type="password" id="sources_realdebrid_token" value="" autocomplete="new-password" placeholder="$sources_realdebrid_state"></div>
      <div><label for="sources_alldebrid_token">Clé AllDebrid</label><input type="password" id="sources_alldebrid_token" value="" autocomplete="new-password" placeholder="$sources_alldebrid_state"></div>
      <div><label for="sources_torbox_token">Clé TorBox</label><input type="password" id="sources_torbox_token" value="" autocomplete="new-password" placeholder="$sources_torbox_state"></div>
    </div>
    <div class="check"><input type="checkbox" id="sources_enabled" $sources_enabled_checked><label for="sources_enabled">Activer le Source Manager local</label></div>
    <p class="small">Stockage SQLite séparé (<code>dowflow-sources.db</code>) : magnets, déduplication par infohash, fichiers, liens débridés et collections. Aucun compte DMM ni MySQL n'est requis. <a href="/sources">Ouvrir le Source Manager</a></p>
  </details>

  <p class="small">Un moteur en ligne mais sans flux reste affiché comme non validé : WAStream exige un débrideur et une source. LooStream fonctionne avec le pseudo seul (sources par titre) ; la clé TMDB débloque les sources par identifiant. Keyless local ne demande aucune clé.</p>
</details>

<details class="card" id="debrid-card" open>
  <summary>Débrideur centralisé</summary>
  <p class="muted">Une seule clé pour tout DowFlow : elle alimente le Source Manager et WAStream quand leur propre champ est vide. Comet et MediaFusion gardent leur configuration interne ; DowFlow ne réécrit jamais leurs réglages. Après un changement de clé, relancez la configuration WAStream pour mettre à jour le compte distant.</p>
  <div class="check"><input type="checkbox" id="debrid_enabled" $debrid_checked> <label for="debrid_enabled">Activer le débrideur centralisé</label></div>
  <div class="row">
    <div><label for="debrid_provider">Débrideur</label>
      <select id="debrid_provider" style="width:100%;background:#0a0f16;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:9px 10px">$debrid_provider_options</select></div>
    <div><label for="debrid_api_key">Clé API</label><input type="password" id="debrid_api_key" value="" autocomplete="new-password" placeholder="$debrid_state"></div>
  </div>
  <p class="small">$debrid_scope</p>
</details>

<details class="card" id="indexers-card" open>
  <summary>Indexeurs Torznab — Prowlarr et Jackett (facultatif)</summary>
  <p class="muted">Chaque indexeur est indépendant : URL et clé API restent locales, les erreurs et timeouts sont isolés. Aucun Prowlarr ou Jackett n'est démarré par DowFlow.</p>
  <div class="table-wrap">
    <table class="engine-table">
      <thead><tr><th>Nom</th><th>Type</th><th>Activation</th><th>Dernier état</th><th>Dernier diagnostic</th><th>Actions</th></tr></thead>
      <tbody id="indexer-tbody"><tr><td colspan="6" class="small">Chargement…</td></tr></tbody>
    </table>
  </div>
  <h2 id="indexer-form-title">Ajouter un indexeur</h2>
  <input type="hidden" id="indexer_id" value="">
  <div class="row">
    <div><label for="indexer_name">Nom</label><input type="text" id="indexer_name" value="" placeholder="Prowlarr"></div>
    <div><label for="indexer_provider">Type</label>
      <select id="indexer_provider" style="width:100%;background:#0a0f16;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:9px 10px">
        <option value="prowlarr">Prowlarr</option><option value="jackett">Jackett</option><option value="torznab">Torznab générique</option>
      </select></div>
    <div><label for="indexer_timeout">Timeout (s)</label><input type="number" id="indexer_timeout" min="1" max="120" value="10"></div>
  </div>
  <label for="indexer_url">URL Torznab complète (Prowlarr : /1/api · Jackett : /api/v2.0/indexers/all/results/torznab/api)</label>
  <input type="text" id="indexer_url" value="" placeholder="http://127.0.0.1:9696/1/api">
  <label for="indexer_api_key">Clé API</label>
  <input type="password" id="indexer_api_key" value="" autocomplete="new-password" placeholder="laisser vide pour conserver">
  <div class="row">
    <div><label for="indexer_categories">Catégories Torznab (séparées par des virgules)</label><input type="text" id="indexer_categories" value="2000, 5000"></div>
    <div class="check" style="margin-top:34px"><input type="checkbox" id="indexer_enabled" checked><label for="indexer_enabled">Indexeur activé</label></div>
  </div>
  <button type="button" class="btn primary" id="indexer-save">Enregistrer l'indexeur</button>
  <button type="button" class="btn" id="indexer-reset">Nouveau</button>
  <p class="small" id="indexer-state"></p>
</details>

<details class="card" open>
  <summary>Recherche et qualité</summary>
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
  const debrid = {
    enabled: checked('debrid_enabled'),
    provider: val('debrid_provider')
  };
  if (val('debrid_api_key')) { debrid.api_key = val('debrid_api_key'); }
  if (checked('clear_secrets')) { debrid.api_key = ''; }
  const engines = {
    comet: {enabled: checked('comet_enabled'), url: val('comet_url'), priority: Number(val('comet_priority')), timeout: Number(val('comet_timeout'))},
    wastream: {enabled: checked('wastream_enabled'), url: val('wastream_url'), priority: Number(val('wastream_priority')), timeout: Number(val('wastream_timeout'))},
    loostream: {enabled: checked('loostream_enabled'), url: val('loostream_url'), priority: Number(val('loostream_priority')), timeout: Number(val('loostream_timeout'))},
    keyless: {enabled: checked('keyless_enabled'), url: val('keyless_url'), priority: Number(val('keyless_priority')), timeout: Number(val('keyless_timeout'))},
    mediafusion: {enabled: checked('mediafusion_enabled'), url: val('mediafusion_url'), priority: Number(val('mediafusion_priority')), timeout: Number(val('mediafusion_timeout'))}
  };
  const sources = {
    enabled: checked('sources_enabled'),
    provider: val('sources_provider'),
    timeout: Number(val('sources_timeout'))
  };
  if (val('sources_realdebrid_token')) sources.realdebrid_token = val('sources_realdebrid_token');
  if (val('sources_alldebrid_token')) sources.alldebrid_token = val('sources_alldebrid_token');
  if (val('sources_torbox_token')) sources.torbox_token = val('sources_torbox_token');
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
    min_resolution: val('min_resolution'),
    excluded_qualities: val('excluded_qualities').split(',').map(function (item) { return item.trim(); }).filter(Boolean),
    max_size_gb: Number(val('max_size_gb')),
    cache_stable_only: checked('cache_stable_only'),
    cache_url_ttl: Number(val('cache_url_ttl'))
  };
  if (checked('clear_secrets')) {
    delivery.mediaflow_api_password = '';
    integrations.tmdb_api_key = '';
    integrations.aiostreams_api_key = '';
    integrations.trakt_client_id = '';
    sources.realdebrid_token = '';
    sources.alldebrid_token = '';
    sources.torbox_token = '';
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
      body: JSON.stringify({delivery: delivery, integrations: integrations, debrid: debrid, engines: engines, sources: sources, preferences: preferences})
    });
    const data = await response.json();
    if (!response.ok) {
      state.textContent = data.detail || 'Erreur de configuration';
      state.className = 'bad';
      return;
    }
    state.textContent = 'Configuration enregistrée.' + (data.backup ? ' Sauvegarde : ' + data.backup : '');
    state.className = 'ok';
    if ($('debrid_api_key')) { $('debrid_api_key').value = ''; }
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

function $(id) { return document.getElementById(id); }
function field(id) { return $(id); }

function snapshotFields() {
  const values = {};
  const nodes = document.querySelectorAll('#config-form input, #config-form select, #config-form textarea');
  for (let i = 0; i < nodes.length; i += 1) {
    const node = nodes[i];
    if (!node.id || node.id.indexOf('test-') === 0 || node.id.indexOf('indexer_') === 0) { continue; }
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

// ---------------------------------------------------------------------------
// Fermeture : fenêtre native DowFlow ou onglet du navigateur.
// ---------------------------------------------------------------------------
function nativeCloseApi() {
  const api = window.pywebview && window.pywebview.api;
  return api && typeof api.close_window === 'function' ? api : null;
}

// En mode central, Stremio Web est servi sous /stremio sur le serveur local.
const STREMIO_ADDONS_URL = $stremio_addons_url;

function stremioAddonsUrl() {
  try {
    const source = new URL(document.referrer);
    if (source.port === '8080') { return source.origin + '/#/addons'; }
  } catch (error) { /* pas de référent exploitable */ }
  return STREMIO_ADDONS_URL;
}

function openAddons() {
  window.location.assign(stremioAddonsUrl());
}

function tryClose() {
  if (!warnUnsaved()) { return; }
  // Fenêtre native DowFlow : la page des addons remplace la configuration.
  if (nativeCloseApi()) { openAddons(); return; }
  // Onglet ouvert par Stremio (window.open) : le fermer ramène à sa page des
  // addons ; s'il refuse, la page des addons est ouverte dans cet onglet.
  try { window.close(); } catch (error) { /* le repli ci-dessous prend le relais */ }
  window.setTimeout(openAddons, 350);
}

const closeButton = $('close-config');
if (closeButton) {
  closeButton.addEventListener('click', tryClose);
}
window.addEventListener('beforeunload', function (event) {
  if (!isDirty()) { return undefined; }
  event.preventDefault();
  event.returnValue = '';
  return '';
});

// ---------------------------------------------------------------------------
// Engines : état réel et redémarrage.
// ---------------------------------------------------------------------------
function setState(engine, online, message, unconfigured) {
  const wrap = $('state-' + engine);
  const text = $('state-text-' + engine);
  if (wrap) {
    wrap.className = 'state ' + (online ? 'online' : (unconfigured ? 'unconfigured' : 'offline'));
  }
  if (text) { text.textContent = message; }
}

function updateEngineRow(data) {
  const engine = data.id;
  if (!engine || !$('state-' + engine)) { return; }
  const online = !!data.online;
  const message = data.message || (online ? 'en ligne' : 'hors ligne');
  setState(engine, online, message, data.error_kind === 'unconfigured');
  // Le rafraîchissement périodique envoie last_latency_ms/last_count : on
  // garde la valeur affichée quand la mise à jour n'en apporte pas.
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
    const unconfigured = data.error_kind === 'unconfigured';
    $('error-' + engine).textContent = error || '—';
    $('error-' + engine).className = error ? (unconfigured ? 'small' : 'small bad') : 'small';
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
      const available = service.available !== false;
      button.textContent = running ? 'Redémarrer' : 'Démarrer';
      button.disabled = (running && !service.owned) || (!running && !available);
      button.title = !running
        ? (available ? 'Démarrer via le Service Manager' : "Docker Desktop n'est pas installé")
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

document.querySelectorAll('[data-restart]').forEach(function (button) {
  button.addEventListener('click', function () { restartEngine(button.getAttribute('data-restart')); });
});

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

// ---------------------------------------------------------------------------
// Indexeurs Torznab : liste, ajout, modification, activation, test, suppression.
// La clé API n'est jamais réaffichée ni stockée dans le DOM.
// ---------------------------------------------------------------------------
function indexerState(text, kind) {
  const node = $('indexer-state');
  if (!node) { return; }
  node.textContent = text || '';
  node.className = 'small' + (kind ? ' ' + kind : '');
}

function indexerAction(label, handler) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'btn';
  button.textContent = label;
  button.addEventListener('click', handler);
  return button;
}

function statusText(indexer) {
  const status = indexer.last_status || {};
  if (!status.kind) { return 'jamais testé'; }
  const kind = String(status.kind);
  const message = status.message ? ' · ' + status.message : '';
  return kind + message;
}

function renderIndexers(items) {
  const tbody = $('indexer-tbody');
  if (!tbody) { return; }
  tbody.textContent = '';
  if (!items.length) {
    const row = document.createElement('tr');
    const cell = document.createElement('td');
    cell.colSpan = 6;
    cell.className = 'small';
    cell.textContent = 'Aucun indexeur configuré. Prowlarr et Jackett restent facultatifs.';
    row.appendChild(cell);
    tbody.appendChild(row);
    return;
  }
  items.forEach(function (indexer) {
    const row = document.createElement('tr');
    const nameCell = document.createElement('td');
    const name = document.createElement('div');
    name.className = 'engine-name';
    name.textContent = indexer.name || indexer.id;
    const url = document.createElement('span');
    url.className = 'engine-url';
    url.textContent = indexer.url || 'URL absente';
    nameCell.appendChild(name);
    nameCell.appendChild(url);
    row.appendChild(nameCell);

    const typeCell = document.createElement('td');
    typeCell.textContent = indexer.provider || 'torznab';
    row.appendChild(typeCell);

    const enabledCell = document.createElement('td');
    enabledCell.textContent = indexer.enabled ? 'activé' : 'désactivé';
    enabledCell.className = indexer.enabled ? 'ok' : 'small';
    row.appendChild(enabledCell);

    const stateCell = document.createElement('td');
    const state = indexer.last_status || {};
    stateCell.textContent = state.kind || 'inconnu';
    stateCell.className = 'state ' + (state.kind === 'ok' || state.kind === 'empty' ? 'online' : (state.kind ? 'offline' : 'idle'));
    row.appendChild(stateCell);

    const diagnosticCell = document.createElement('td');
    diagnosticCell.className = 'small' + (state.kind && state.kind !== 'ok' && state.kind !== 'empty' ? ' bad' : '');
    diagnosticCell.textContent = indexer.last_diagnostic || statusText(indexer);
    row.appendChild(diagnosticCell);

    const actions = document.createElement('td');
    actions.className = 'engine-actions';
    actions.appendChild(indexerAction('Modifier', function () { editIndexer(indexer); }));
    actions.appendChild(indexerAction('Tester', function () { testIndexer(indexer); }));
    actions.appendChild(indexerAction(indexer.enabled ? 'Désactiver' : 'Activer', function () {
      toggleIndexer(indexer, !indexer.enabled);
    }));
    actions.appendChild(indexerAction('Supprimer', function () { deleteIndexer(indexer); }));
    row.appendChild(actions);
    tbody.appendChild(row);
  });
}

var currentIndexers = [];

async function loadIndexers() {
  try {
    const response = await fetch('/api/indexers', {cache: 'no-store'});
    if (!response.ok) { return; }
    const data = await response.json();
    currentIndexers = data.indexers || [];
    renderIndexers(currentIndexers);
  } catch (error) { /* serveur local en cours de redémarrage */ }
}

function resetIndexerForm() {
  $('indexer_id').value = '';
  $('indexer_name').value = '';
  $('indexer_provider').value = 'prowlarr';
  $('indexer_url').value = '';
  $('indexer_api_key').value = '';
  $('indexer_api_key').placeholder = 'clé API locale';
  $('indexer_categories').value = '2000, 5000';
  $('indexer_timeout').value = '10';
  $('indexer_enabled').checked = true;
  $('indexer-form-title').textContent = 'Ajouter un indexeur';
  indexerState('', '');
}

function editIndexer(indexer) {
  $('indexer_id').value = indexer.id || '';
  $('indexer_name').value = indexer.name || '';
  $('indexer_provider').value = indexer.provider || 'torznab';
  $('indexer_url').value = indexer.url || '';
  $('indexer_api_key').value = '';
  $('indexer_api_key').placeholder = indexer.api_key_configured ? 'clé enregistrée — laisser vide pour conserver' : 'clé API locale';
  $('indexer_categories').value = (indexer.categories || []).join(', ');
  $('indexer_timeout').value = String(indexer.timeout || 10);
  $('indexer_enabled').checked = !!indexer.enabled;
  $('indexer-form-title').textContent = 'Modifier ' + (indexer.name || indexer.id);
  indexerState('', '');
  $('indexer_name').focus();
}

async function saveIndexer() {
  const id = $('indexer_id').value.trim();
  const body = {
    name: $('indexer_name').value.trim(),
    provider: $('indexer_provider').value,
    url: $('indexer_url').value.trim(),
    enabled: $('indexer_enabled').checked,
    categories: $('indexer_categories').value.split(',').map(function (item) { return item.trim(); }).filter(Boolean),
    timeout: Number($('indexer_timeout').value)
  };
  const key = $('indexer_api_key').value.trim();
  if (key) { body.api_key = key; }
  if (!body.name || !body.url) {
    indexerState('Nom et URL Torznab requis.', 'bad');
    return;
  }
  indexerState('Enregistrement…', '');
  try {
    const response = await fetch('/api/indexers' + (id ? '/' + encodeURIComponent(id) : ''), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)
    });
    const data = await response.json();
    if (!response.ok) {
      indexerState(data.detail || 'enregistrement refusé', 'bad');
      return;
    }
    indexerState('Indexeur enregistré.' + (data.backup ? ' Sauvegarde : ' + data.backup : ''), 'ok');
    resetIndexerForm();
    await loadIndexers();
    await refreshEngines();
  } catch (error) {
    indexerState('Erreur réseau : ' + error, 'bad');
  }
}

async function testIndexer(indexer) {
  indexerState('Test de ' + (indexer.name || indexer.id) + '…', '');
  try {
    const response = await fetch('/api/indexers/' + encodeURIComponent(indexer.id) + '/test', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({media_type: 'movie', item_id: 'tt0012349'})
    });
    const data = await response.json();
    if (!response.ok) {
      indexerState(data.detail || 'test refusé', 'bad');
      return;
    }
    const result = data.result || {};
    indexerState(
      (result.label || indexer.name) + ' : ' + (result.kind || 'inconnu') +
      ' · ' + (result.count || 0) + ' flux · ' + (result.latency_ms || 0) + ' ms' +
      (result.message ? ' · ' + result.message : ''),
      result.ok ? 'ok' : 'bad'
    );
    await loadIndexers();
  } catch (error) {
    indexerState('Erreur réseau : ' + error, 'bad');
  }
}

async function toggleIndexer(indexer, enabled) {
  try {
    const response = await fetch('/api/indexers/' + encodeURIComponent(indexer.id) + '/enabled', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({enabled: enabled})
    });
    const data = await response.json();
    if (!response.ok) {
      indexerState(data.detail || 'activation refusée', 'bad');
      return;
    }
    indexerState((indexer.name || indexer.id) + (enabled ? ' activé.' : ' désactivé.'), 'ok');
    await loadIndexers();
    await refreshEngines();
  } catch (error) {
    indexerState('Erreur réseau : ' + error, 'bad');
  }
}

async function deleteIndexer(indexer) {
  if (!window.confirm("Supprimer l'indexeur « " + (indexer.name || indexer.id) + " » ?")) { return; }
  try {
    const response = await fetch('/api/indexers/' + encodeURIComponent(indexer.id), {method: 'DELETE'});
    const data = await response.json();
    if (!response.ok) {
      indexerState(data.detail || 'suppression refusée', 'bad');
      return;
    }
    indexerState('Indexeur supprimé.', 'ok');
    resetIndexerForm();
    await loadIndexers();
    await refreshEngines();
  } catch (error) {
    indexerState('Erreur réseau : ' + error, 'bad');
  }
}

if ($('indexer-save')) { $('indexer-save').addEventListener('click', saveIndexer); }
if ($('indexer-reset')) { $('indexer-reset').addEventListener('click', resetIndexerForm); }
loadIndexers();
window.setInterval(loadIndexers, 15000);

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


def _catalog_extras(value: str) -> dict[str, str]:
    """Parse Stremio's ``/catalog/<type>/<id>/<extra>.json`` segment.

    Stremio appends every extra property to the path, for example
    ``search=big%20buck%20bunny&skip=0.json``.  Without this route the request
    fell through to a 404 and the addon's search row stayed empty.
    """
    extras: dict[str, str] = {}
    for part in _clean_json_id(value).split("&"):
        name, _, raw = part.partition("=")
        name = unquote(name).strip()
        if name:
            extras[name] = unquote(raw)
    return extras


def _stremio_addons_url(settings: Settings) -> str:
    """Where the addon's Close button sends the user back.

    Central mode serves Stremio Web at /stremio on the same origin, so no
    interface link exposes 8080.  The standalone addon keeps its historical
    Stremio page as an explicit rollback.

    The Stremio fork installs (or migrates) the local addon from the
    ``dowflowApi`` parameter.  Without it the fork falls back to the
    standalone 8090 port, which central mode never starts, so the addon never
    appears in that Stremio profile.
    """
    public = os.environ.get("DOWFLOW_STREMIO_PUBLIC_URL", "").strip().rstrip("/")
    if not public and settings.base_path:
        public = f"{settings.origin}/stremio"
    if not public:
        return "http://127.0.0.1:8080/#/addons"
    parameters = {"dowflowApi": settings.origin}
    if settings.base_path or public.startswith(settings.origin):
        parameters["streamingServerUrl"] = f"{settings.origin}/streaming-server"
    base, _separator, existing = public.partition("?")
    query = urlencode(parameters)
    if existing:
        query = f"{existing}&{query}"
    return f"{base.rstrip('/')}/?{query}#/addons"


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


def _is_local_mediafusion_url(value: str) -> bool:
    """True only for the documented local sidecar (127.0.0.1:8010)."""
    try:
        parts = urlsplit(str(value or "").strip())
    except ValueError:
        return False
    host = (parts.hostname or "").casefold()
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return host in {"127.0.0.1", "localhost", "::1"} and port == 8010


def _engine_panels(
    engine_statuses: dict,
    services: dict,
    public_engines: dict,
) -> dict[str, dict[str, str]]:
    """Render the live state and controls of every engine section."""
    labels = (
        ("comet", "Configuration Comet"),
        ("wastream", "Configuration WAStream — débrideur et source"),
        ("loostream", "Configuration LooStream — pseudo, TMDB et proxy"),
        ("keyless", "Configuration Keyless local — briques et latence"),
        ("mediafusion", "Configuration MediaFusion — API + worker"),
    )
    panels: dict[str, dict[str, str]] = {}
    for name, label in labels:
        state = engine_statuses.get(name) or {}
        public = public_engines.get(name) or {}
        enabled = bool(state.get("enabled", public.get("enabled")))
        online = bool(state.get("online"))
        service = services.get(name) or {}
        running = bool(service.get("running"))
        owned = bool(service.get("owned"))
        mediafusion_url = ""
        if name == "mediafusion":
            mediafusion_url = str(
                (public_engines.get("mediafusion") or {}).get("url")
                or state.get("url")
                or ""
            )
        local_sidecar = name == "mediafusion" and _is_local_mediafusion_url(
            mediafusion_url
        )
        # A remote MediaFusion is not the local Compose sidecar: its Start
        # button would start an unrelated stack, so it is not rendered.
        show_restart = not (name == "mediafusion" and not local_sidecar)
        available = bool(service.get("available", True)) or not local_sidecar
        latency = state.get("last_latency_ms")
        count = state.get("last_count")
        message = str(state.get("message") or ("en ligne" if online else "hors ligne"))
        unconfigured = state.get("error_kind") == "unconfigured"
        error = str(state.get("last_error") or "")
        if not error and not online and state.get("error_kind"):
            error = str(state.get("configuration_hint") or message)
        cls = "online" if online else ("unconfigured" if unconfigured else "offline")
        latency_text = f"{latency} ms" if latency is not None else "—"
        count_text = str(count) if count is not None else "—"
        summary = (
            f"<span class='engine-title'>{html.escape(label)}</span>"
            f"<span class='state {cls}' id='state-{name}'>"
            f"<span class='dot'></span><span id='state-text-{name}'>"
            f"{html.escape(message)}</span></span>"
            f"<span class='engine-stat'>latence "
            f"<span class='mono' id='latency-{name}'>{latency_text}</span></span>"
            f"<span class='engine-stat'>résultats "
            f"<span class='mono' id='count-{name}'>{count_text}</span> flux</span>"
        )
        restart_label = "Redémarrer" if running else "Démarrer"
        disabled = (running and not owned) or (not running and not available)
        if running and not owned:
            title = "Processus non possédé par DowFlow : arrêt refusé"
        elif not available:
            title = "Docker Desktop n'est pas installé"
        else:
            title = "Démarrer via le Service Manager"
        restart = ""
        if show_restart:
            restart = (
                f"<button type='button' class='btn' data-restart='{name}'"
                f"{' disabled' if disabled else ''} title='{html.escape(title)}'>"
                f"{restart_label}</button>"
            )
        actions = (
            f"<label class='check engine-enable'>"
            f"<input type='checkbox' id='{name}_enabled'"
            f"{' checked' if enabled else ''}> Activé</label>"
            f"{restart}"
        )
        error_class = "small" if unconfigured else ("small bad" if error else "small")
        panels[name] = {
            "summary": summary,
            "actions": actions,
            "error_html": (
                f"<p class='{error_class}' id='error-{name}'>"
                f"{html.escape(error) or '—'}</p>"
            ),
        }
    return panels


def _secret_state(configured: bool, inherited: bool) -> str:
    if configured:
        return "clé enregistrée"
    return "fournie par le débrideur centralisé" if inherited else "clé non configurée"


def _debrid_scope(provider: str, enabled: bool) -> str:
    if not enabled:
        return "Désactivé : chaque moteur garde sa clé."
    if provider == "realdebrid":
        return "Real-Debrid : utilisé par le Source Manager ; WAStream n'a pas de client Real-Debrid."
    if provider in SOURCE_DEBRID_PROVIDERS and wastream_debrid_service(provider):
        return "Utilisé par le Source Manager et WAStream quand leur clé est vide."
    return "Utilisé par WAStream uniquement : le Source Manager ne gère pas ce débrideur."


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
    """Swap the live configuration and rebuild the engine registry.

    The saved configuration keeps one debrid key; the registry and the Source
    Manager receive the derived view that fills their empty credentials.
    """
    app = request.app
    runtime = apply_central_debrid(config)
    app.state.extension_config = config
    app.state.engines = build_registry(
        runtime.engines,
        comet_fallback_url=app.state.settings.comet_url,
        comet_fallback_timeout=app.state.settings.comet_timeout,
        sources_db_path=str(app.state.settings.resolved_sources_db_path),
    )
    # A rebuilt registry must keep the Source Manager bridge: without it a
    # configuration save would silently revert streams to fileIdx 0.
    local_engine = app.state.engines.get("local_sources")
    if local_engine is not None and hasattr(local_engine, "set_selection_resolver"):
        local_engine.set_selection_resolver(app.state.sources.selection_for_hash)
    app.state.unified.update(app.state.engines, config.preferences)
    app.state.delivery.update_config(config.delivery)
    app.state.sources.update_config(runtime.sources)


def _allowed_origins(settings: Settings) -> set[str]:
    return {
        settings.origin.rstrip("/"),
        f"http://127.0.0.1:{settings.port}",
        f"http://localhost:{settings.port}",
    }


async def _read_json(request: Request, *, max_bytes: int | None = None) -> dict:
    if max_bytes is None:
        try:
            payload = await request.json()
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail="JSON invalide") from exc
    else:
        # Reject an oversized import before Starlette buffers a potentially
        # huge body.  Content-Length is only a hint; chunked bodies take the
        # streaming path and are capped as they arrive.
        length = request.headers.get("content-length", "").strip()
        if length:
            try:
                declared = int(length)
            except ValueError:
                raise HTTPException(status_code=400, detail="Content-Length invalide")
            if declared > max_bytes:
                raise HTTPException(status_code=413, detail="requête trop volumineuse")
        body = bytearray()
        try:
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise HTTPException(status_code=413, detail="requête trop volumineuse")
            payload = json.loads(bytes(body))
        except HTTPException:
            raise
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail="JSON invalide") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="objet JSON attendu")
    return payload


def _require_own_origin(request: Request, settings: Settings) -> None:
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in _allowed_origins(settings):
        raise HTTPException(status_code=403, detail="origine non autorisée")


def _raise_source_error(exc: Exception) -> None:
    if isinstance(exc, SourceNotFound):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, DebridPending):
        detail: object = str(exc)
        state = str(getattr(exc, "state", "") or "")
        job_id = str(getattr(exc, "job_id", "") or "")
        if state or job_id:
            # The client can show the exact phase without guessing, and a
            # retry always resumes the persisted job instead of re-adding it.
            detail = {"message": str(exc)}
            if state:
                detail["state"] = state  # type: ignore[index]
            if job_id:
                detail["job_id"] = job_id  # type: ignore[index]
        raise HTTPException(
            status_code=409,
            detail=detail,
            headers={"Retry-After": str(max(1, exc.retry_after))},
        ) from exc
    if isinstance(exc, DebridError):
        if exc.kind == "auth":
            status = 403
        elif exc.kind == "rate_limit":
            status = 429
        elif exc.kind == "network":
            status = 503
        elif exc.kind == "mapping":
            # Links exist but need an explicit BEP-3 association: a client
            # action, not an upstream failure.
            status = 422
        elif exc.kind == "cancelled":
            status = 409
        else:
            status = 502
        headers = {"Retry-After": str(max(1, exc.retry_after))} if exc.retry_after else None
        raise HTTPException(status_code=status, detail=str(exc), headers=headers) from exc
    if isinstance(exc, SourceValidationError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, HashlistIdentifyError):
        if exc.kind in {"missing_config", "invalid_response"}:
            status = 400
        elif exc.kind == "auth":
            status = 403
        elif exc.kind == "rate_limit":
            status = 429
        elif exc.kind in {"network_error", "timeout"}:
            status = 503
        else:
            status = 502
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    raise exc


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


def _indexer_slug(name: str, existing: set[str]) -> str:
    token = re.sub(r"[^a-z0-9_-]+", "-", (name or "").strip().lower()).strip("-_")[:40]
    candidate = token or "indexer"
    if candidate not in existing:
        return candidate
    suffix = 2
    while f"{candidate}-{suffix}" in existing:
        suffix += 1
    return f"{candidate}-{suffix}"


def _indexer_from_payload(
    payload: dict,
    *,
    fallback: TorznabIndexerConfig | None = None,
    indexer_id: str = "",
) -> TorznabIndexerConfig:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="objet JSON attendu")
    raw_name = payload.get("name")
    name = (
        str(raw_name).strip()[:80]
        if raw_name is not None
        else (fallback.name if fallback else "Torznab")
    ) or "Torznab"
    raw_url = payload.get("url")
    url = (
        str(raw_url).strip()
        if raw_url is not None
        else (fallback.url if fallback else "")
    )
    if not url:
        raise HTTPException(status_code=400, detail="URL Torznab requise")
    api_key = payload.get("api_key")
    if api_key is None:
        api_key = fallback.api_key if fallback else ""
    elif not str(api_key).strip() and fallback is not None:
        api_key = fallback.api_key
    enabled = payload.get("enabled")
    if enabled is None:
        enabled = fallback.enabled if fallback is not None else True
    categories = payload.get("categories")
    if categories is None and fallback is not None:
        categories = list(fallback.categories)
    timeout = payload.get("timeout")
    if timeout is None and fallback is not None:
        timeout = fallback.timeout
    provider = payload.get("provider")
    if provider is None and fallback is not None:
        provider = fallback.provider
    config = TorznabIndexerConfig.from_mapping(
        {
            "id": indexer_id or payload.get("id") or "",
            "name": name,
            "provider": provider or "torznab",
            "url": url,
            "api_key": api_key,
            "enabled": enabled,
            "categories": categories if categories is not None else (2000, 5000),
            "timeout": timeout if timeout is not None else 10.0,
        },
        fallback=fallback,
    )
    if not config.url:
        raise HTTPException(
            status_code=400, detail="URL Torznab invalide (http(s) attendu)"
        )
    return config


def _indexer_public_state(request: Request, indexer: TorznabIndexerConfig) -> dict:
    data = indexer.public_dict()
    engine = request.app.state.engines.get("local_sources")
    status = {}
    if engine is not None:
        status = dict(
            (getattr(engine, "source_statuses", {}) or {}).get(
                f"torznab:{indexer.id}", {}
            )
            or {}
        )
    data["last_status"] = status or None
    data["last_diagnostic"] = str(status.get("message") or "") if status else ""
    data["last_checked_at"] = (
        int(engine.last_at) if engine is not None and getattr(engine, "last_at", 0) else None
    )
    return data


def create_app(
    settings: Settings | None = None,
    config_path=None,
) -> FastAPI:
    settings = settings or load_settings()
    configuration = load_extension_config(config_path or settings.config_path)
    runtime_configuration = apply_central_debrid(configuration)
    app = FastAPI(
        title=ADDON_NAME,
        version=__version__,
        docs_url=None,
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.config_path = config_path or settings.config_path
    app.state.service_manager = ServiceManager(
        Path(__file__).resolve().parent.parent,
        central_mode=bool(settings.base_path),
    )
    app.state.extension_config = configuration
    app.state.engines = build_registry(
        runtime_configuration.engines,
        comet_fallback_url=settings.comet_url,
        comet_fallback_timeout=settings.comet_timeout,
        sources_db_path=str(settings.resolved_sources_db_path),
    )
    app.state.reliability = ReliabilityStore(
        settings.db_path.parent / "dowflow-reliability.db"
    )
    app.state.unified = UnifiedSearch(
        app.state.engines,
        configuration.preferences,
        reliability=app.state.reliability,
    )

    async def _close_engines() -> None:
        # The Rust worker has no listener: it must be shut down explicitly so
        # that no child process survives DowFlow.
        await app.state.engines.aclose()

    app.router.add_event_handler("shutdown", _close_engines)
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
    app.state.sources = SourceManager(
        settings.resolved_sources_db_path,
        runtime_configuration.sources,
    )
    # The engine builds every stream's fileIdx: give it the Source Manager's
    # persisted choice instead of letting each consumer guess.  The resolver
    # is read-only and evaluated again on every search.
    local_engine = app.state.engines.get("local_sources")
    if local_engine is not None and hasattr(local_engine, "set_selection_resolver"):
        local_engine.set_selection_resolver(app.state.sources.selection_for_hash)
    app.state.streaming_cache = StreamingEngineCache()

    app.router.add_event_handler("shutdown", app.state.streaming_cache.close)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["GET", "HEAD", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        # Stremio Web (https://web.stremio.com) reaches the local addon over
        # HTTP; Chromium sends a Private Network Access preflight.
        allow_private_network=True,
        expose_headers=["Content-Range", "Accept-Ranges", "Content-Length"],
    )

    @app.middleware("http")
    async def utf8_json(request: Request, call_next):
        """Always declare the charset of a JSON body.

        The in-process ASGI mount used to answer ``application/json`` without a
        charset while the standalone Flask server declared UTF-8; a client that
        falls back to Latin-1 then showed ``TÃ©lÃ©chargements``.  The body was
        already UTF-8: only the header was missing.
        """
        response = await call_next(request)
        content_type = response.headers.get("content-type", "")
        if content_type.startswith("application/json") and "charset=" not in content_type.lower():
            response.headers["content-type"] = f"{content_type}; charset=utf-8"
        return response

    app.state.manifest = _manifest(settings)

    @app.get("/manifest.json")
    async def manifest() -> JSONResponse:
        return JSONResponse(
            app.state.manifest,
            headers={"Cache-Control": "no-store"},
        )

    def catalog_payload(media_type: str, catalog_id: str, search: str | None) -> JSONResponse:
        catalog_id = _clean_json_id(catalog_id)
        expected = {
            "movie": "dowflow-local-movies",
            "series": "dowflow-local-series",
        }
        if media_type not in expected or catalog_id != expected[media_type]:
            raise HTTPException(status_code=404, detail="catalog not found")
        items = load_items(settings.db_path)
        metas = catalog_metas(items, media_type, search=search)
        return JSONResponse(
            {"metas": metas},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/catalog/{media_type}/{catalog_id}")
    async def catalog(media_type: str, catalog_id: str, request: Request):
        return catalog_payload(media_type, catalog_id, request.query_params.get("search"))

    @app.get("/catalog/{media_type}/{catalog_id}/{extra}")
    async def catalog_with_extra(
        media_type: str, catalog_id: str, extra: str, request: Request
    ):
        extras = _catalog_extras(extra)
        return catalog_payload(
            media_type,
            catalog_id,
            extras.get("search") or request.query_params.get("search"),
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
        debrid_payload = payload.get("debrid", {})
        engines_payload = payload.get("engines", {})
        sources_payload = payload.get("sources", {})
        preferences_payload = payload.get("preferences", {})
        if not all(
            isinstance(section, dict)
            for section in (
                delivery_payload,
                integrations_payload,
                debrid_payload,
                engines_payload,
                sources_payload,
                preferences_payload,
            )
        ):
            raise HTTPException(
                status_code=400,
                detail="sections delivery/integrations/debrid/engines/sources/preferences invalides",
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
                debrid=DebridConfig.from_mapping(
                    debrid_payload, fallback=current.debrid
                ),
                engines=EnginesConfig.from_mapping(
                    engines_payload, fallback=current.engines
                ),
                sources=SourcesConfig.from_mapping(
                    sources_payload, fallback=current.sources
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

    @app.get("/api/sources/status")
    async def api_sources_status(request: Request):
        manager: SourceManager = request.app.state.sources
        return JSONResponse(
            manager.status(),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/sources")
    async def api_sources(request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        try:
            sources = await asyncio.to_thread(
                manager.list_sources,
                query=request.query_params.get("q", ""),
                collection_id=(
                    int(request.query_params["collection_id"])
                    if request.query_params.get("collection_id")
                    else None
                ),
                limit=int(request.query_params.get("limit", "200")),
            )
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(
            {"sources": sources, "stats": manager.store.stats()},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/sources")
    async def api_sources_add(request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        payload = await _read_json(request)
        text = payload.get("text", payload.get("hashes", payload.get("magnet", "")))
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(status_code=400, detail="texte de sources requis")
        if len(text) > 200_000:
            raise HTTPException(status_code=400, detail="import trop volumineux")
        provider = payload.get("provider", "")
        try:
            result = await asyncio.to_thread(
                manager.add_text,
                text,
                provider=provider if isinstance(provider, str) else "",
            )
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/sources/torrent")
    async def api_source_torrent(request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        body = await request.body()
        if not body:
            raise HTTPException(status_code=400, detail="fichier torrent vide")
        if len(body) > 5 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="fichier torrent trop volumineux")
        try:
            result = await asyncio.to_thread(manager.add_torrent, body)
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/sources/{source_id}/metadata")
    async def api_source_metadata(source_id: int, request: Request):
        """Resolve one stored infohash through the existing Rust worker.

        Metadata resolution is independent from the scrapers: it uses only the
        BEP-9 path, and it persists nothing until the complete answer has been
        validated by the Source Manager.
        """
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        engine = request.app.state.engines.get("local_sources")
        if engine is None or not bool(getattr(engine.config, "enabled", False)):
            raise HTTPException(
                status_code=503, detail="worker MediaFusion désactivé ou absent"
            )
        payload = await _read_json(request, max_bytes=64 * 1024)
        values: dict[str, int] = {}
        for key in ("season", "episode", "file_index"):
            raw = payload.get(key)
            if raw in (None, ""):
                continue
            try:
                parsed = int(raw)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=f"{key} invalide") from exc
            if parsed < 0:
                raise HTTPException(status_code=400, detail=f"{key} invalide")
            values[key] = parsed
        filename = payload.get("filename", "")
        if not isinstance(filename, str):
            raise HTTPException(status_code=400, detail="filename invalide")
        try:
            source = await asyncio.to_thread(manager.get_source, source_id)
            answer = await engine.resolve_metadata(
                str(source.get("infohash") or ""),
                season=values.get("season"),
                episode=values.get("episode"),
                filename=filename,
                file_index=values.get("file_index"),
            )
            if not answer.get("ok"):
                error = answer.get("error")
                error = error if isinstance(error, dict) else {}
                raise HTTPException(
                    status_code=502,
                    detail={
                        "code": str(error.get("code") or "metadata_error"),
                        "message": redact(
                            str(error.get("message") or "métadonnées indisponibles")
                        ),
                    },
                )
            result = await asyncio.to_thread(
                manager.apply_metadata,
                source_id,
                answer,
                season=values.get("season"),
                episode=values.get("episode"),
                filename=filename,
                file_index=values.get("file_index"),
            )
        except HTTPException:
            raise
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        # Refreshed files can move or remove the selected index: rebuild the
        # stream list instead of serving the old one.
        request.app.state.unified.clear_cache()
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/sources/{source_id}/select")
    async def api_source_select(source_id: int, request: Request):
        """Persist the BEP-3 file index the player must use as fileIdx."""
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        payload = await _read_json(request, max_bytes=64 * 1024)
        raw = payload.get("file_index", payload.get("fileIdx"))
        try:
            file_index = int(raw)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="file_index invalide") from exc
        if file_index < 0:
            raise HTTPException(status_code=400, detail="file_index invalide")
        try:
            result = await asyncio.to_thread(
                manager.select_file, source_id, file_index
            )
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        # A cached stream list still carries the previous fileIdx; the next
        # search must rebuild it from the new selection.
        request.app.state.unified.clear_cache()
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/sources/hashlist")
    async def api_source_hashlist(request: Request):
        """Import a DMM hash list (JSON, lz-string fragment, URL or page)."""
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        # 12 MiB of list text plus JSON escaping/object overhead; parsing and
        # decompression have their own smaller limits in hashlists.py.
        payload = await _read_json(request, max_bytes=16 * 1024 * 1024)
        text = payload.get("text") or payload.get("url") or payload.get("data") or ""
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(status_code=400, detail="hash list requise")
        if len(text) > 12 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="hash list trop volumineuse")
        source_url = payload.get("source_url", "")
        identify = payload.get("identify") is True
        try:
            result = await asyncio.to_thread(
                manager.import_hashlist,
                text,
                source_url=source_url if isinstance(source_url, str) else "",
                identify=identify,
            )
        except (HashlistError, ValueError, SourceValidationError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/api/sources/hashlist/lists")
    async def api_source_hashlist_lists(request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        try:
            lists = await asyncio.to_thread(manager.list_hashlists)
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(
            {"lists": lists, "count": len(lists)},
            headers={"Cache-Control": "no-store"},
        )

    @app.delete("/api/sources/hashlist")
    async def api_source_hashlist_delete(request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        payload = await _read_json(request, max_bytes=64 * 1024)
        try:
            result = await asyncio.to_thread(
                manager.delete_hashlist,
                list_key=str(payload.get("list_key") or ""),
                title=str(payload.get("title") or ""),
                source_url=str(payload.get("source_url") or ""),
            )
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/sources/hashlist/identify")
    async def api_source_hashlist_identify(request: Request):
        """Optional DMM hash -> IMDb enrichment for imported lists."""
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        payload = await _read_json(request, max_bytes=1 * 1024 * 1024)
        hashes = payload.get("hashes")
        if hashes is not None and not isinstance(hashes, list):
            raise HTTPException(status_code=400, detail="hashes doit être une liste")
        try:
            result = await asyncio.to_thread(
                manager.identify_hashlist,
                hashes,
            )
        except (ValueError, SourceValidationError, HashlistIdentifyError) as exc:
            _raise_source_error(exc)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/api/sources/hashlist/search")
    async def api_source_hashlist_search(request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        try:
            limit = max(1, min(int(request.query_params.get("limit", "200")), 1000))
        except ValueError:
            limit = 200
        try:
            result = await asyncio.to_thread(
                manager.search_hashlist,
                info_hash=request.query_params.get("hash", ""),
                imdb_id=request.query_params.get("imdb_id", ""),
                limit=limit,
            )
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(
            {"results": result, "count": len(result)},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/sources/{source_id}")
    async def api_source_detail(source_id: int, request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        try:
            source = await asyncio.to_thread(manager.get_source, source_id)
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(source, headers={"Cache-Control": "no-store"})

    @app.delete("/api/sources/{source_id}")
    async def api_source_delete(source_id: int, request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        try:
            source = await asyncio.to_thread(manager.get_source, source_id)
            deleted = await asyncio.to_thread(manager.delete_source, source_id)
        except SourceNotFound:
            raise HTTPException(status_code=404, detail="source introuvable")
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        if not deleted:
            raise HTTPException(status_code=404, detail="source introuvable")
        # The SQLite row is gone; destroy the Streaming Server engine and its
        # cache only when nothing else in DowFlow still references the hash.
        invalidation = await asyncio.to_thread(
            invalidate_stream_engine,
            manager,
            request.app.state.streaming_cache,
            str(source.get("infohash") or ""),
        )
        request.app.state.unified.clear_cache()
        return JSONResponse(
            {"deleted": True, "stream_cache": invalidation},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/sources/{source_id}/links")
    async def api_source_links(source_id: int, request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        try:
            links = await asyncio.to_thread(
                manager.links,
                source_id,
                provider=request.query_params.get("provider", ""),
            )
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(
            {"links": links},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/sources/{source_id}/debrid")
    async def api_source_debrid(source_id: int, request: Request):
        """Provider files, explicit mapping and the persisted job state."""
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        try:
            source = await asyncio.to_thread(manager.get_source, source_id)
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(
            {
                "source_id": source_id,
                "infohash": source.get("infohash"),
                "provider": source.get("provider") or manager.config.provider,
                "job": source.get("debrid_job"),
                "provider_files": source.get("provider_files") or [],
                "links": source.get("links") or [],
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/sources/{source_id}/debrid/map")
    async def api_source_debrid_map(source_id: int, request: Request):
        """Bind an ambiguous provider file to an explicit BEP-3 index."""
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        payload = await _read_json(request, max_bytes=64 * 1024)
        provider = payload.get("provider", "")
        provider_file_id = payload.get("provider_file_id", "")
        if not isinstance(provider, str) or not isinstance(provider_file_id, str):
            raise HTTPException(status_code=400, detail="provider invalide")
        if not provider_file_id.strip():
            raise HTTPException(status_code=400, detail="provider_file_id requis")
        try:
            file_index = int(payload.get("file_index", payload.get("fileIdx")))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="file_index invalide") from exc
        try:
            result = await asyncio.to_thread(
                manager.map_provider_file,
                source_id,
                provider=provider,
                provider_file_id=provider_file_id,
                file_index=file_index,
            )
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        # A newly mapped link changes the streams of this hash.
        request.app.state.unified.clear_cache()
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/sources/{source_id}/resolve")
    async def api_source_resolve(source_id: int, request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            payload = {}
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="objet JSON attendu")
        provider = payload.get("provider", "")
        try:
            result = await asyncio.to_thread(
                manager.resolve,
                source_id,
                provider=provider if isinstance(provider, str) else "",
            )
        except (DebridError, ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        # A resolved link changes the stream this hash must produce; a cached
        # torrent-only answer must not survive the next Stremio request.
        request.app.state.unified.clear_cache()
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/api/player/status")
    async def api_player_status(request: Request):
        _require_own_origin(request, settings)
        return JSONResponse(
            {"success": True, "players": available_players()},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/player/launch")
    async def api_player_launch(request: Request):
        _require_own_origin(request, settings)
        payload = await _read_json(request)
        try:
            result = await asyncio.to_thread(
                launch_external_player,
                payload.get("player", ""),
                payload.get("url", ""),
            )
        except ExternalPlayerError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/api/collections")
    async def api_collections(request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        try:
            collections = await asyncio.to_thread(manager.collections)
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(
            {"collections": collections},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/collections")
    async def api_collection_create(request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        payload = await _read_json(request)
        name = payload.get("name", "")
        description = payload.get("description", "")
        if not isinstance(name, str):
            raise HTTPException(status_code=400, detail="nom de collection invalide")
        try:
            collection, created = await asyncio.to_thread(
                manager.create_collection,
                name,
                description if isinstance(description, str) else "",
            )
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(
            {"collection": collection, "created": created},
            headers={"Cache-Control": "no-store"},
        )

    @app.delete("/api/collections/{collection_id}")
    async def api_collection_delete(collection_id: int, request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        try:
            deleted = await asyncio.to_thread(manager.delete_collection, collection_id)
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        if not deleted:
            raise HTTPException(status_code=404, detail="collection introuvable")
        return JSONResponse({"deleted": True}, headers={"Cache-Control": "no-store"})

    @app.post("/api/collections/{collection_id}/sources")
    async def api_collection_add(collection_id: int, request: Request):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        payload = await _read_json(request)
        try:
            source_id = int(payload.get("source_id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="source_id requis") from exc
        try:
            added = await asyncio.to_thread(
                manager.add_to_collection, collection_id, source_id
            )
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        return JSONResponse(
            {"collection_id": collection_id, "source_id": source_id, "added": added},
            headers={"Cache-Control": "no-store"},
        )

    @app.delete("/api/collections/{collection_id}/sources/{source_id}")
    async def api_collection_remove(
        collection_id: int, source_id: int, request: Request
    ):
        _require_own_origin(request, settings)
        manager: SourceManager = request.app.state.sources
        try:
            removed = await asyncio.to_thread(
                manager.remove_from_collection, collection_id, source_id
            )
        except (ValueError, SourceValidationError) as exc:
            _raise_source_error(exc)
        if not removed:
            raise HTTPException(status_code=404, detail="association introuvable")
        return JSONResponse(
            {"removed": True}, headers={"Cache-Control": "no-store"}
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

    async def _save_indexers(
        request: Request, indexers: list[TorznabIndexerConfig]
    ) -> Path | None:
        current: ExtensionConfig = request.app.state.extension_config
        local = current.engines.local_sources
        updated = replace(
            local,
            # Configuring an indexer is an explicit request to search it; the
            # worker stays opt-in and no process is started until a search/test.
            enabled=True if any(indexer.enabled for indexer in indexers) else local.enabled,
            torznab_indexers=tuple(indexers),
            torznab_enabled=any(indexer.enabled for indexer in indexers),
            # The canonical list replaces the legacy single-indexer fields so a
            # deleted indexer cannot reappear from stale compatibility fields.
            torznab_url="",
            torznab_name="Torznab",
        )
        new_config = replace(
            current, engines=replace(current.engines, local_sources=updated)
        )
        try:
            backup = save_extension_config(new_config, request.app.state.config_path)
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail=f"écriture impossible : {exc}"
            ) from exc
        previous = request.app.state.engines
        _apply_extension_config(request, new_config)
        await previous.aclose()
        return backup

    @app.get("/api/indexers")
    async def api_indexers(request: Request) -> JSONResponse:
        local = request.app.state.extension_config.engines.local_sources
        engine = request.app.state.engines.get("local_sources")
        worker_status = None
        if engine is not None:
            raw_status = engine.worker().status()
            worker_status = {
                **raw_status,
                "last_error": redact(str(raw_status.get("last_error") or "")),
                "stderr_tail": [
                    redact(line) for line in raw_status.get("stderr_tail", [])
                ],
            }
        return JSONResponse(
            {
                "indexers": [
                    _indexer_public_state(request, indexer)
                    for indexer in local.effective_torznab_indexers
                ],
                "local_sources_enabled": local.enabled,
                "worker": worker_status,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/indexers/{indexer_id}")
    async def api_indexer_detail(indexer_id: str, request: Request) -> JSONResponse:
        local = request.app.state.extension_config.engines.local_sources
        indexer = next(
            (
                item
                for item in local.effective_torznab_indexers
                if item.id == indexer_id
            ),
            None,
        )
        if indexer is None:
            raise HTTPException(status_code=404, detail="indexeur introuvable")
        return JSONResponse(
            _indexer_public_state(request, indexer),
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/indexers")
    async def api_indexer_create(request: Request) -> JSONResponse:
        _require_own_origin(request, settings)
        payload = await _read_json(request)
        local = request.app.state.extension_config.engines.local_sources
        existing = list(local.effective_torznab_indexers)
        requested_id = bool(str(payload.get("id") or "").strip())
        indexer = _indexer_from_payload(payload)
        if indexer.id in {item.id for item in existing}:
            raise HTTPException(
                status_code=409,
                detail="un indexeur portant cet identifiant existe déjà",
            )
        if not requested_id:
            indexer = replace(
                indexer,
                id=_indexer_slug(indexer.name, {item.id for item in existing}),
            )
        existing.append(indexer)
        backup = await _save_indexers(request, existing)
        return JSONResponse(
            {
                "indexer": _indexer_public_state(request, indexer),
                "backup": str(backup) if backup else None,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/indexers/{indexer_id}")
    async def api_indexer_update(indexer_id: str, request: Request) -> JSONResponse:
        _require_own_origin(request, settings)
        payload = await _read_json(request)
        local = request.app.state.extension_config.engines.local_sources
        existing = list(local.effective_torznab_indexers)
        current = next((item for item in existing if item.id == indexer_id), None)
        if current is None:
            raise HTTPException(status_code=404, detail="indexeur introuvable")
        updated = _indexer_from_payload(
            payload, fallback=current, indexer_id=current.id
        )
        existing = [updated if item.id == current.id else item for item in existing]
        backup = await _save_indexers(request, existing)
        return JSONResponse(
            {
                "indexer": _indexer_public_state(request, updated),
                "backup": str(backup) if backup else None,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/indexers/{indexer_id}/enabled")
    async def api_indexer_enabled(indexer_id: str, request: Request) -> JSONResponse:
        _require_own_origin(request, settings)
        payload = await _read_json(request)
        enabled = payload.get("enabled")
        if not isinstance(enabled, bool):
            raise HTTPException(status_code=400, detail="enabled doit être un booléen")
        local = request.app.state.extension_config.engines.local_sources
        existing = list(local.effective_torznab_indexers)
        current = next((item for item in existing if item.id == indexer_id), None)
        if current is None:
            raise HTTPException(status_code=404, detail="indexeur introuvable")
        updated = replace(current, enabled=enabled)
        existing = [updated if item.id == current.id else item for item in existing]
        backup = await _save_indexers(request, existing)
        return JSONResponse(
            {
                "indexer": _indexer_public_state(request, updated),
                "backup": str(backup) if backup else None,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.delete("/api/indexers/{indexer_id}")
    async def api_indexer_delete(indexer_id: str, request: Request) -> JSONResponse:
        _require_own_origin(request, settings)
        local = request.app.state.extension_config.engines.local_sources
        existing = list(local.effective_torznab_indexers)
        remaining = [item for item in existing if item.id != indexer_id]
        if len(remaining) == len(existing):
            raise HTTPException(status_code=404, detail="indexeur introuvable")
        backup = await _save_indexers(request, remaining)
        return JSONResponse(
            {"deleted": True, "backup": str(backup) if backup else None},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/indexers/{indexer_id}/test")
    async def api_indexer_test(indexer_id: str, request: Request) -> JSONResponse:
        _require_own_origin(request, settings)
        payload = {}
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        local = request.app.state.extension_config.engines.local_sources
        indexer = next(
            (item for item in local.effective_torznab_indexers if item.id == indexer_id),
            None,
        )
        if indexer is None:
            raise HTTPException(status_code=404, detail="indexeur introuvable")
        engine = request.app.state.engines.get("local_sources")
        if engine is None or not hasattr(engine, "probe_indexer"):
            raise HTTPException(status_code=503, detail="moteur local indisponible")
        result = await engine.probe_indexer(
            indexer,
            str(payload.get("media_type") or "movie"),
            str(payload.get("item_id") or "tt0012349"),
        )
        return JSONResponse(
            {"result": result}, headers={"Cache-Control": "no-store"}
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
            requested_service = str(payload.get("debrid_service") or "").strip()
            requested_key = str(payload.get("debrid_api_key") or "").strip()
            central = current.debrid
            central_service = wastream_debrid_service(central.provider)
            use_central = (
                not requested_key
                and not engine.debrid_api_key
                and central.enabled
                and bool(central.api_key)
                and bool(central_service)
            )
            debrid_service = requested_service or (
                central_service
                if use_central
                else engine.debrid_service or "alldebrid"
            )
            debrid_key = (
                requested_key
                or engine.debrid_api_key
                or (central.api_key if use_central else "")
            )
            # A key supplied by the central account is used to create the
            # WAStream user but never copied into the engine: the saved file
            # keeps one copy, and changing the central key keeps working.
            stored_debrid_key = requested_key or engine.debrid_api_key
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
                debrid_api_key=stored_debrid_key,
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

    @app.get("/dowflow/config", response_class=HTMLResponse)
    async def dowflow_config(request: Request) -> HTMLResponse:
        configuration: ExtensionConfig = request.app.state.extension_config
        public = configuration.public_dict()
        delivery = public["delivery"]
        integrations = public["integrations"]
        debrid = public["debrid"]
        engines = public["engines"]
        sources = public["sources"]
        # A central key fills the WAStream/Source Manager fields in memory only:
        # the page must show the values the engines actually use.
        runtime_configuration = apply_central_debrid(configuration)
        runtime_engines = runtime_configuration.engines.public_dict()
        runtime_sources = runtime_configuration.sources.public_dict()
        preferences = public["preferences"]
        async def _service_snapshot() -> dict:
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
        preferred_quality = preferences["preferred_quality"]
        load_error_html = ""
        if configuration.load_error:
            load_error_html = (
                "<div class='note bad'>Configuration non chargée : "
                f"{html.escape(configuration.load_error)}</div>"
            )
        engine_panel_values = {
            f"{name}_{part}": value
            for name, parts in _engine_panels(
                engine_statuses,
                service_status.get("services") or {},
                engines,
            ).items()
            for part, value in parts.items()
        }
        mediafusion_url = str(engines["mediafusion"].get("url") or "")
        mediafusion_docker_html = (
            ""
            if docker_available() or not _is_local_mediafusion_url(mediafusion_url)
            else (
                "<p class='small bad'>Docker Desktop n'est pas installé sur ce PC : "
                "MediaFusion local ne peut pas démarrer. Installe Docker Desktop "
                "puis relance DowFlow, ou laisse MediaFusion désactivé.</p>"
            )
        )
        page = CONFIG_PAGE.safe_substitute(
            version=html.escape(__version__),
            addon_name=html.escape(ADDON_NAME),
            stremio_addons_url=json.dumps(_stremio_addons_url(settings)),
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
            mediafusion_url=html.escape(engines["mediafusion"]["url"]),
            mediafusion_priority=engines["mediafusion"]["priority"],
            mediafusion_timeout=engines["mediafusion"]["timeout"],
            debrid_checked=_checked(debrid["enabled"]),
            debrid_provider_options=_option_rows(
                DEBRID_PROVIDERS, str(debrid.get("provider") or "realdebrid")
            ),
            debrid_state=(
                "clé enregistrée" if debrid.get("configured") else "clé non configurée"
            ),
            debrid_scope=html.escape(
                _debrid_scope(str(debrid["provider"]), bool(debrid["enabled"]))
            ),
            sources_enabled_checked=_checked(sources["enabled"]),
            sources_provider_options=_option_rows(
                SOURCE_DEBRID_PROVIDERS,
                str(runtime_sources.get("provider") or "realdebrid"),
            ),
            sources_timeout=sources["timeout"],
            sources_realdebrid_state=_secret_state(
                sources.get("realdebrid_configured"),
                runtime_sources.get("realdebrid_configured"),
            ),
            sources_alldebrid_state=_secret_state(
                sources.get("alldebrid_configured"),
                runtime_sources.get("alldebrid_configured"),
            ),
            sources_torbox_state=_secret_state(
                sources.get("torbox_configured"),
                runtime_sources.get("torbox_configured"),
            ),
            config_revision=_config_revision(configuration),
            wastream_source_url=html.escape(str(engines["wastream"].get("source_url") or "")),
            wastream_debrid_state=_secret_state(
                engines["wastream"].get("debrid_configured"),
                runtime_engines["wastream"].get("debrid_configured"),
            ),
            debrid_options=_option_rows(
                DEBRID_SERVICES,
                str(runtime_engines["wastream"].get("debrid_service") or "alldebrid"),
            ),
            wastream_setup_state=html.escape(_wastream_hint(runtime_engines["wastream"])),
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
            min_auto=_selected(preferences["min_resolution"], "auto"),
            min_2160=_selected(preferences["min_resolution"], "2160p"),
            min_1440=_selected(preferences["min_resolution"], "1440p"),
            min_1080=_selected(preferences["min_resolution"], "1080p"),
            min_720=_selected(preferences["min_resolution"], "720p"),
            min_480=_selected(preferences["min_resolution"], "480p"),
            excluded_qualities=html.escape(", ".join(preferences["excluded_qualities"])),
            max_size_gb=preferences["max_size_gb"],
            cache_enabled_checked=_checked(preferences["cache_enabled"]),
            cache_stable_checked=_checked(preferences["cache_stable_only"]),
            cache_ttl=preferences["cache_ttl"],
            cache_max_entries=preferences["cache_max_entries"],
            cache_url_ttl=preferences["cache_url_ttl"],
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
            mediafusion_docker_html=mediafusion_docker_html,
            **engine_panel_values,
        )
        return HTMLResponse(page)

    @app.get("/sources", response_class=HTMLResponse)
    async def sources_page() -> HTMLResponse:
        return HTMLResponse(
            SOURCES_PAGE.replace("$version", html.escape(__version__)),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/configure", response_class=HTMLResponse)
    async def configure(request: Request) -> HTMLResponse:
        # Stremio's gear button opens this exact path. Serve the local page
        # directly (no redirect) so the browser URL stays on the addon origin.
        return await dowflow_config(request)

    @app.get("/")
    async def root() -> RedirectResponse:
        return RedirectResponse(url="/configure")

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
