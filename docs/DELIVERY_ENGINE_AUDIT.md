# DowFlow Extension — Audit du Delivery Engine

**Date :** 30 novembre 2026
**Statut :** audit terminé avant migration. Aucun code de Comet, de LooStream ou du fork Stremio n'a été modifié pour cet audit.

> **Mise à jour du 30 novembre 2026 :** WAStream et LooStream ont depuis été
> clonés et lancés localement ; leurs adaptateurs et Unified Search sont
> documentés dans `docs/ENGINE_INTEGRATION_AUDIT.md`. Les sections ci-dessous
> décrivent l'état de l'audit initial et restent valables pour l'architecture du
> proxy.
**Sauvegarde :** `backups/dowflow-extension-20261130-210831/` (code, tests, docs, `dowflow.db`, `film-library.json`, données locales).

---

## 1. Périmètre

Cet audit couvre :

- le proxy déjà présent dans **Comet local** ;
- le proxy **LooStream** (code upstream, non installé localement) ;
- **WAStream** (non installé localement) ;
- le serveur de fichiers **Range** déjà livré pour le catalogue local ;
- le **Streaming Server** Stremio utilisé pour les torrents ;
- les décisions de préservation avant d'ajouter le Delivery Engine.

Il ne couvre pas encore l'exécution réelle de WAStream ou LooStream : ces
moteurs ne sont pas présents dans le workspace. Aucun résultat de proxy ne sera
déclaré validé contre eux sans une instance réelle.

---

## 2. Inventaire local

| Composant | Présent | Version / état | Rôle actuel |
|---|---|---|---|
| Comet | Oui, `films/comet` | v2.59.0, commit `a3b75ec` | Moteur torrent/debrid, port 8000 |
| Stremio Web (fork) | Oui, `films/stremio-web` | build local | Client, port 8080 |
| Streaming Server | Oui, `films/stremio-service` | port 11470 | Torrent → HLS |
| DowFlow Extension | Oui, `dowflow_extension` | 0.1.0 | Addon local, port 8090 |
| WAStream | Non | dépôt GitLab | Moteur DDL optionnel, port 7000 |
| LooStream | Non | dépôt GitHub | Moteur streaming optionnel, port 7002 |
| MediaFlow Proxy | Non | service externe optionnel | Adaptateur facultatif |
| TMDB / AIOStreams / Trakt | Non requis | services externes | Aucun appel au démarrage |

---

## 3. Comet — audit du proxy existant

### 3.1 Ce qui existe

Le proxy Comet est interne au processus Comet et s'appuie sur le paquet
`mediaflow_proxy` (version 2.4.1 dans son environnement). Il est activé par
`PROXY_DEBRID_STREAM` ; dans le `.env` local actuel, il vaut **False**.

Fichiers et fonctions clés :

- `comet/api/endpoints/playback.py`
  - génère ou récupère le lien de débrid ;
  - si `PROXY_DEBRID_STREAM` est vrai et que le mot de passe de configuration
    correspond, appelle `custom_handle_stream_request` ;
  - sinon renvoie une redirection 302 vers le lien débrid.
- `comet/services/streaming/manager.py`
  - `admit_active_connection` : admission par IP et limite
    `PROXY_DEBRID_STREAM_MAX_CONNECTIONS` ;
  - `add_active_connection` / `on_stream_end` : table
    `active_connections`, compteur, nettoyage ;
  - `custom_handle_stream_request` : délègue au handler `mediaflow_proxy`,
    puis attache une `BackgroundTask` de nettoyage ;
  - réponse `PROXY_LIMIT_REACHED` si la limite est atteinte.
- `comet/services/streaming/wrapper.py`
  - `configure_stream_proxy` applique le proxy global éventuel ;
  - `monitored_handle_stream_request` enveloppe le corps de réponse et met à
    jour la bande passante par connexion ;
  - `EnhancedStreamingResponse` conserve le streaming, les en-têtes et le
    `background`.
- `comet/services/bandwidth.py`
  - `BandwidthMonitor` : connexions actives, octets, vitesse, pics,
    synchronisation SQLite, nettoyage des connexions inactives
    (`PROXY_DEBRID_STREAM_INACTIVITY_THRESHOLD`, 300 s par défaut).
- `comet/core/models.py`
  - `PROXY_DEBRID_STREAM`, `PROXY_DEBRID_STREAM_PASSWORD`,
    `PROXY_DEBRID_STREAM_MAX_CONNECTIONS`,
    `PROXY_DEBRID_STREAM_DEBRID_DEFAULT_SERVICE`,
    `PROXY_DEBRID_STREAM_DEBRID_DEFAULT_APIKEY`,
    `PROXY_DEBRID_STREAM_INACTIVITY_THRESHOLD`.
- `comet/api/app.py`
  - au démarrage, si le proxy est activé : `configure_stream_proxy()` et
    initialisation de `bandwidth_monitor`.
- `comet/api/endpoints/stream.py`
  - avertit si le mot de passe du proxy configuré côté client ne correspond
    pas ; les flux ne sont alors pas proxifiés.

### 3.2 Ce qui est préservé

- Le proxy Comet reste **dans Comet**, avec son processus et son port 8000.
- Aucune ligne de Comet n'est copiée dans DowFlow.
- DowFlow ne force pas `PROXY_DEBRID_STREAM`.
- Le Delivery Engine de DowFlow est un composant distinct : il ne remplace pas
  le proxy interne de Comet et ne redirige pas les torrents Comet.
- Les réglages Comet existants (mot de passe, limites, inactivité, débrid par
  défaut) restent dans son `.env`.

### 3.3 Ce qui n'est pas repris

- Le couplage direct à `mediaflow_proxy` dans le processus Comet.
- Le mode « bypass » d'une restriction de fournisseur : hors périmètre.
- Le proxy Comet comme unique implémentation du Delivery Engine DowFlow.

### 3.4 Risques identifiés

- SQLite + plusieurs connexions proxy : Comet gère déjà ses locks, mais le
  débit et la concurrence doivent rester bornés.
- `mediaflow_proxy` est une dépendance lourde et interne à Comet ; DowFlow ne
  doit pas en dépendre pour démarrer.
- Le proxy Comet est actuellement désactivé ; le comportement actuel des flux
  Comet est donc une redirection débrid, pas un proxy local. Il ne faut pas
  changer cela sans demande explicite.

---

## 4. LooStream — audit du proxy upstream

LooStream n'est pas installé localement. L'audit porte sur son fichier
`src/proxy.ts` du dépôt public `Loo-stick/loostream` (MIT), consulté le
30/11/2026.

### 4.1 Fonctions observées

- Routes :
  - `/proxy/manifest` : récupère un manifeste HLS, le réécrit ;
  - `/proxy/segment` : relaie un segment, avec transformation possible des
    segments déguisés en image ;
  - `/proxy/stream` : relais direct, avec `Range` et en-têtes de réponse ;
  - `/proxy/fixaudio` : corrige les pistes audio d'un master HLS ;
  - `/domains` : diagnostic/admin de la whitelist.
- Réécriture HLS :
  - résolution des URLs relatives avec `new URL(ref, originalUrl)` ;
  - réécriture des lignes de variantes et des attributs `URI="..."` ;
  - distinction manifeste `.m3u8` / segment ;
  - propagation des en-têtes via des paramètres `h_*` ;
  - conservation de la clé d'accès dans les URLs réécrites ;
  - promotion d'une piste audio par défaut, priorité au français ;
  - limitation optionnelle des pistes audio.
- Sécurité :
  - liste de domaines par défaut ;
  - `isAllowedUrl` : protocole HTTP(S), blocage d'IP privées par expressions
    régulières, puis whitelist ;
  - `AUTO_WHITELIST` réservé au serveur, jamais au client, pour éviter
    d'ouvrir un proxy public ;
  - en-têtes `h_*` pour Referer/Origin/User-Agent.
- Livraison :
  - `Direct` quand le client peut lire le CDN ;
  - `Local Proxy` pour les cas CORS/en-têtes ;
  - `MediaFlow` pour les flux qui exigent un proxy spécialisé.

### 4.2 Limites à ne pas reproduire telles quelles

- Le test d'IP privée par regex ne résout pas les noms de domaine : un nom
  public peut résoudre vers une IP privée (DNS rebinding).
- `hostname.includes(domain)` peut accepter un domaine trompeur
  (`evilakamaized.net` contient `akamaized.net`).
- Le proxy HLS doit vérifier chaque redirection, pas seulement l'URL initiale.
- Les en-têtes `h_*` sont pratiques mais doivent être limités à une liste
  sûre ; ne jamais transmettre `Cookie`, `Authorization` ou `Host` arbitraires.
- Les transformations de segments (PNG déguisé en TS) sont spécifiques à
  certains hébergeurs ; elles ne doivent pas être activées par défaut.

### 4.3 Ce qui est repris dans DowFlow

- Réécriture des playlists HLS et résolution des URLs relatives.
- Proxy de segments et de flux avec `Range`.
- Whitelist de domaines et refus des IP privées.
- En-têtes de requête explicitement autorisés.
- Séparation Direct / Proxy local / MediaFlow.
- Aucun code LooStream copié : réimplémentation indépendante.

---

## 5. WAStream

WAStream n'est pas installé localement. Son README décrit un agrégateur DDL
Python (port 7000) qui résout des liens via des services de débrid. Aucun proxy
HLS local n'est documenté dans le README ; la livraison dépend des URLs du
service de débrid.

Décision : WAStream restera un moteur optionnel indépendant, avec un adaptateur
HTTP. Aucun résultat ne sera déclaré intégré tant qu'une instance réelle n'aura
pas été lancée et testée. Le Delivery Engine pourra proxifier les URLs HTTP/HLS
que WAStream renvoie, sans modifier WAStream.

---

## 6. Serveur Range actuel du catalogue local

Le serveur `/local/{token}` livré au jalon précédent :

- lit uniquement les fichiers de `downloads` ;
- vérifie que le fichier existe et n'est pas un lien symbolique ;
- vérifie éventuellement `DOWFLOW_LOCAL_ROOTS` ;
- utilise `FileResponse` (HEAD, Range/206, Content-Length) ;
- signe un jeton court et ne met jamais de chemin dans l'URL.

Il reste **spécialisé pour les fichiers locaux**. Il ne doit pas être présenté
comme le Delivery Engine final et ne sera pas supprimé : le Delivery Engine
gère les URLs HTTP/HLS externes, le serveur local garde son rôle.

---

## 7. Streaming Server Stremio

Les torrents (`infoHash`) sont lus par le Streaming Server sur le port 11470,
qui produit du HLS. Le Delivery Engine DowFlow ne remplace pas ce moteur P2P et
ne doit pas tenter de proxifier un `infoHash` comme une URL HTTP.

Règle : un résultat torrent reste un résultat torrent ; un résultat HTTP/HLS
peut être Direct, proxy HTTP ou proxy HLS.

---

## 8. Matrice de préservation

| Fonction | Source | Décision |
|---|---|---|
| Proxy débrid Comet | Comet | Conserver dans Comet, ne pas modifier |
| Limite de connexions Comet | Comet | Conserver |
| Bandeau de bande passante Comet | Comet | Conserver |
| Nettoyage des connexions inactives | Comet | Conserver |
| Proxy HLS LooStream | LooStream | Réimplémenter dans DowFlow, concepts seulement |
| Whitelist LooStream | LooStream | Reprendre, avec validation DNS stricte |
| SSRF LooStream | LooStream | Renforcer (résolution DNS + redirections) |
| En-têtes `h_*` | LooStream | Reprendre avec liste blanche |
| Direct LooStream | LooStream | Conserver comme mode du manager |
| MediaFlow LooStream | LooStream | Adaptateur facultatif, non obligatoire |
| Proxy Range local | DowFlow | Conserver, distinct du Delivery Engine |
| Streaming Server torrents | Stremio | Conserver, ne pas remplacer |
| AIOStreams proxy bypass | AIOStreams | Écarter |
| WAStream DDL | WAStream | Adaptateur ultérieur, non validé |

---

## 9. Architecture cible du Delivery Engine

```text
core/delivery/
├── manager.py          # choix du mode et construction des URLs
├── direct.py           # passe-plat contrôlé
├── http_proxy.py       # streaming HTTP/HTTPS, Range, redirections
├── hls_proxy.py        # playlists, variantes, segments, clés
├── mediaflow_adapter.py# service facultatif, santé + URLs
├── security.py         # jetons, whitelist, SSRF, ports
├── limits.py           # connexions, octets, timeouts, métriques
└── models.py           # contrats de livraison
```

### 9.1 Sélection

1. Direct si le mode est autorisé et que l'URL est lisible par le client.
2. Proxy HTTP si le client ne peut pas lire l'URL ou si le mode est forcé.
3. Proxy HLS si l'URL est un manifeste HLS.
4. MediaFlow si activé, configuré et disponible.
5. Sinon, erreur explicite : aucun mode sûr.

Le mode Direct ne doit pas être choisi pour un `infoHash` torrent.

### 9.2 Sécurité

- Aucun proxy ouvert.
- Allowlist de domaines exacte ou sous-domaines, pas `includes`.
- Résolution DNS avant connexion ; refus des IP privées, loopback,
  link-local, réservées et multicast.
- Refus des identifiants dans l'URL.
- Ports 80/443 par défaut ; ports supplémentaires configurables.
- Chaque redirection est revalidée.
- En-têtes entrants limités à `Range`, `If-Range`, `If-None-Match`,
  `If-Modified-Since`, `Accept`, `Accept-Language` ; en-têtes sortants filtrés.
- Jetons signés et expirants ; l'URL cible n'est jamais acceptée directement
  depuis le client.
- Limite de connexions, de taille de playlist et de durée.
- Pas de `Cookie`, `Authorization` ou `Host` arbitraire.

### 9.3 Limites et mémoire

- Streaming par chunks avec backpressure (`StreamingResponse`).
- Aucune lecture intégrale d'une vidéo en mémoire.
- Les playlists sont bornées (`max_playlist_bytes`).
- Compteur de connexions actives et métriques par mode.
- Annulation et fermeture de la réponse amont.

### 9.4 MediaFlow facultatif

Endpoints MediaFlow documentés :

- `/proxy/stream` pour HTTP ;
- `/proxy/hls/manifest.m3u8` pour HLS ;
- paramètre `d` pour l'URL cible, `api_password`, en-têtes `h_*`.

L'adaptateur ne sera activé que si l'utilisateur fournit une URL et un mot de
passe. Sans instance réelle, il est **non validé** et ne doit jamais être
présenté comme opérationnel.

---

## 10. Tests d'acceptation du Delivery Engine

- Proxy HTTP avec `Range` → 206, `Content-Range`, octets exacts.
- Proxy HTTP sans `Range` → 200, flux complet.
- Redirection autorisée → suivie et revalidée.
- Redirection vers une IP privée → refusée, aucune requête vers la cible.
- URL `10.x`, `127.x`, `169.254.x`, `file://`, identifiants dans l'URL →
  refusés.
- Playlist HLS master → variantes et `URI="..."` réécrits vers DowFlow.
- Playlist média → segments réécrits, puis segment récupéré via le proxy.
- Clé AES dans `#EXT-X-KEY` → réécrite et relayée.
- Playlist non HLS → 502 explicite.
- Connexions simultanées au-delà de la limite → 429.
- Pas de TMDB, AIOStreams, Trakt ni MediaFlow → démarrage et catalogue local
  fonctionnels.
- Pas d'Internet → page et catalogue local fonctionnels ; état dégradé
  explicite pour les services distants.

### 10.1 Validation réellement exécutée le 30/11/2026

- `pytest -q test/test_dowflow_extension.py test/test_delivery_engine.py test/test_film_service.py`
  → **35 passed** (1 avertissement de dépréciation Starlette/httpx).
- Serveur HTTP local réel dans `test/test_delivery_engine.py` :
  Range/206, flux complet, HEAD, redirection autorisée, redirection privée
  refusée, IP privée allowlistée refusée, `file://` refusé, identifiants dans
  l'URL refusés, master HLS, playlist média, segment, clé AES et init.
- Instance locale rechargée sur `127.0.0.1:8090` : `/health`, `/delivery/status`,
  `/api/config`, `/dowflow`, `/dowflow/config` et `/manifest.json` répondent
  200 ; un jeton absent est refusé avec 403 ; les 4 services `film_service`
  sont prêts.
- Non testé : WAStream réel, LooStream réel, MediaFlow réel, Internet coupé
  physiquement, lecture dans Stremio d'un flux HLS externe.

---

## 11. Ce qui n'est pas encore fait

- validation contre une instance réelle de WAStream ;
- validation contre une instance réelle de LooStream ;
- validation contre une instance réelle de MediaFlow ;
- proxy DASH/MPD ;
- transformations de segments spécifiques à certains hébergeurs ;
- préférences qualité/langues/cache dans la page de configuration ;
- monitoring persistant et profils de qualité.

Ces points restent des phases suivantes. Aucun ne doit être annoncé comme
terminé avant un test réel.
