# Résolution des blocages — rapport

> Date : 2 décembre 2026.
> Base de départ : `0ceb291` (`docs(lock): reflect the current integration state`).
> Périmètre : licence Liner, TorBox, MediaFusion, qualité des tests et SQLite.
> DowFlow est distribué sous **AGPL-3.0-only**. Ce document est une analyse
> technique, pas un avis juridique.

## 0. Niveaux de preuve

Chaque affirmation est rattachée à l'un de ces niveaux :

| Niveau | Sens |
|---|---|
| **Unitaire** | Test exécuté sur le code local, sans réseau ni service externe. |
| **Contrat simulé** | Test de la forme des requêtes/réponses avec `httpx.MockTransport` ; ne prouve pas qu'un vrai fournisseur les accepte. |
| **HTTP réel local** | Requête réellement envoyée à un processus local (Flask, addon, sidecar). |
| **Service réel** | Requête réellement envoyée à un service tiers avec de vraies credentials. |
| **Interactif** | Application réellement lancée et manipulée. |

Aucun test simulé n'est présenté comme une validation d'un service réel.

## 1. Synthèse

| Axe | État | Preuve | Reste bloqué |
|---|---|---|---|
| Licence Liner | **Décision prise : distribution publique suspendue** | Inventaire, clauses, registre d'autorisations, chemins de packaging | Aucune autorisation écrite ; alternative non implémentée |
| TorBox | **Format corrigé et verrouillé par tests** | 5 tests de contrat + 2 tests de format ; 43 tests ciblés passés | Aucun compte de test ; runtime non validé |
| Real-Debrid / AllDebrid | **Non affectés** | Tests de format urlencoded ; flux simulés passés | Aucun test API réel |
| MediaFusion | **Procédure finalisée, runtime non validé** | Registre Docker Hub, Dockerfile, Cargo, migrations, compose upstream | WSL2/Docker absents ; aucune réponse réelle sur 8010 |
| Vitest EPERM | **Diagnostiqué et traité sans supprimer le test** | `fsutil`, absence de Developer Mode, skip explicite | Assertion non exécutée sur cette machine |
| WinError 5 Python | **Non reproduit ; mitigation ajoutée** | 0/60 isolé, 0/20 fichier ; 2 tests de retry | Cause racine non prouvée |
| SQLite | **Risques revus, trois correctifs** | WAL, transaction de vérification, course `ALTER TABLE` | Pas de stress multi-processus |
| Suites complètes | **Vertes** | Python 279 passés ; Vitest 1 063 passés + 1 skip ; build OK | — |

## 2. Licence Liner

### 2.1 Inventaire exact

Le dossier `desktop/liner` n'est pas un petit composant : c'est l'application
musicale complète, rebaptisée DowFlow Music.

| Mesure | Valeur |
|---|---|
| Fichiers suivis | **910** |
| Fichiers TypeScript/TSX | **844** |
| Lignes TypeScript/TSX | **44 964** |
| Fichiers qui mentionnent DowFlow | **42** |
| Version du paquet | `@liner/client` 0.2.12 |
| Auteur déclaré | `hkamori <dev@tryliner.fun>` |
| Electron | `^44.9.3` |
| React / Vite | React 19.3.1 / Vite 8.3.5 |
| Tests | 173 fichiers, 1 064 tests |
| Licence | Liner Source-Available & Non-Commercial Contribution License **1.1 (2026)** |

Composants effectivement utilisés par DowFlow :

| Composant | Fichiers représentatifs | Rôle |
|---|---|---|
| Shell Electron | `electron/main.ts`, `preload.ts`, `window-state.ts`, `deeplink.ts`, `updater` | Fenêtre, deep links, mises à jour, cycle de vie |
| Pont backend DowFlow | `electron/dowflow-backend.ts`, `bundle-manager.ts`, `channel.ts` | Démarrage/arrêt du backend Python, IPC |
| Renderer React | `src/features/**`, `src/shared/**` | Bibliothèque, recherche, réglages, files d'attente |
| Moteur audio | `src/features/player/engine/**`, `playerRuntime.ts` | Lecture YouTube/innertube, résolution de flux, pitch |
| Bibliothèque locale | `electron/local-tracks/**` | Import, métadonnées, couvertures, IPC |
| Paroles et overlays | `src/features/lyrics/**`, `electron/overlay.ts` | Paroles synchronisées, overlay |
| Intégrations | `electron/discord.ts`, `touchbar.ts`, `native/snap-preview/**` | Discord RPC, Touch Bar, aperçu natif |
| Internationalisation | `src/languages/**` | 11 locales |
| Adaptations DowFlow | `AuthLock.tsx`, `package.json`, `index.html`, locales | Suppression du mur de connexion, marque DowFlow |

Chemins de distribution :

| Chemin | Rôle |
|---|---|
| `build_export.py` → `EDITIONS["music"]` (`"liner": True`, `"app_exe": "dowflow-music.exe"`) | Construit l'édition Music |
| `build_export.py` → `build_liner_app()` | `electron-builder` produit `dowflow-music.exe` et un installateur NSIS |
| `build/installer.iss` → `LinerDir` → `{app}\submenus\music` | L'installateur DowFlow copie l'application Liner |
| `app.py` → `/api/music/open` → `launcher.launch_music()` | Le menu DowFlow ouvre DowFlow Music sans se fermer |
| `start.bat music` → `launcher.py --music` → `launch_music()` | Lancement local et reconstruction |
| `desktop/liner/package.json` | `productName: DowFlow Music`, `appId: com.dowflow.music`, protocole `liner`, publication GitHub `diego1505-Art/DowFlow` |

### 2.2 Conditions exactes de la licence

Le texte `desktop/liner/LICENSE` est la version 1.1, identique à celle publiée
par `tryliner/desktop`. Les clauses qui décident du cas DowFlow :

| Clause | Contenu | Conséquence pour DowFlow |
|---|---|---|
| 2(b) | Compilation et exécution **personnelles, privées, non commerciales** uniquement | Le développement local est couvert ; la distribution ne l'est pas |
| 3 | Forks autorisés **uniquement** pour contribuer à l'upstream | Un fork produit par DowFlow n'entre pas dans cette exception |
| 4(a) | Interdiction d'exploitation commerciale, de service payant, de publicité | Une distribution monétisée est interdite |
| 4(b) | Interdiction de distribuer publiquement, publier des binaires, packager des forks ou versions dérivées | **L'installateur DowFlow Music viole cette clause** |
| 4(c) | Interdiction d'extraire les algorithmes, la cryptographie, les paroles, les shaders ou les designs d'interface | Une réutilisation directe dans un autre shell est interdite |
| 4(d) | Aucun droit sur les marques, logos et l'identité visuelle « Liner » | Le rebranding `DowFlow Music` / `dowflow-music.exe` n'est pas couvert |
| 4(e) | Toute version modifiée doit fonctionner **uniquement** avec les services officiels Liner ; interdiction de retirer, contourner ou remplacer l'authentification et les services | `AuthLock.tsx` supprime le mur de connexion et `dowflow-backend.ts` branche l'application sur le backend DowFlow : **violation directe** |

Deux constats aggravent le dossier :

1. l'application distribuée conserve `DEFAULT_PRIMARY_API = "https://api.tryliner.fun"`
   et contacte donc encore les services Liner, tout en fonctionnant sans la
   connexion officielle ;
2. le paquet est présenté comme « DowFlow Music Player based on Liner » et
   utilise le protocole `liner`, ce qui rend la dérivation et le rebranding
   explicites.

### 2.3 Autorisation écrite

| Vérification | Résultat |
|---|---|
| `docs/THIRD_PARTY_PERMISSIONS.md` | Contient DMM, MediaFusion et Stremio Enhanced ; **aucune section Liner** |
| Fichier d'autorisation Liner dans le dépôt | **Aucun** |
| Licence publique autorisant la redistribution | **Aucune** : la licence 1.1 l'interdit explicitement sans accord écrit |
| Contact identifié | `dev@tryliner.fun` (auteur du paquet), `feralbureau` (fondateur), GitHub `tryliner/desktop`, Discord Liner |
| Preuve de titularité / périmètre | Non fournie |

**Conclusion : aucune autorisation écrite ne permet aujourd'hui la redistribution
de `desktop/liner` dans DowFlow.** Une autorisation devrait couvrir au minimum :

- la redistribution de versions **modifiées** et de binaires, pas seulement du
  code source ;
- l'utilisation d'un backend autre que les services officiels Liner (clause 4(e)) ;
- le rebranding et l'usage du nom « Liner » (clause 4(d)), ou l'obligation de
  conserver la marque et l'attribution ;
- tous les contributeurs et composants tiers intégrés dans Liner ;
- la durée, le territoire et les éventuelles redevances.

Sans ces éléments, une réponse vague du type « vous pouvez utiliser Liner »
ne suffit pas.

### 2.4 Décision

**La distribution publique de l'édition Music est suspendue tant qu'une
autorisation écrite n'est pas obtenue.** Cela concerne :

- l'installateur `DowFlow-Music-Setup.exe` ;
- l'installateur `DowFlow-Setup.exe` de portée `all`, qui embarque aussi
  `submenus\music` ;
- toute release GitHub ou page de téléchargement qui contient ces binaires.

**`desktop/liner` n'est pas supprimé.** La suppression immédiate casserait :

- `build_export.py` (édition `music` et édition `all`) ;
- `build/installer.iss` (`LinerDir`) ;
- `app.py` (`/api/music/open`) ;
- `start.bat music`, `launcher.py --music` et `launch_music()` ;
- `test_electron_shell.py`, `test_liner_launcher.py`, `test_liner_update.py`,
  `test_music_packaging.py`.

Le code reste utilisable localement pour le développement personnel, ce que la
clause 2(b) autorise. Deux précautions s'ajoutent :

1. **Dépôt public** : la licence autorise l'inspection (2(a)) mais interdit la
   distribution publique de versions dérivées (4(b)). Le statut d'un dépôt
   public contenant le code n'est pas clair ; par prudence, passer le dépôt en
   privé ou déplacer `desktop/liner` dans un dépôt privé tant que l'accord
   n'est pas signé.
2. **Demande écrite** : envoyer une demande précise (annexe A) à
   `dev@tryliner.fun` et/ou via GitHub/Discord, et archiver la réponse dans
   `docs/THIRD_PARTY_PERMISSIONS.md`.

### 2.5 Alternative Electron compatible

L'objectif est un shell **écrit pour DowFlow**, sans copier le code, les
algorithmes ni les designs distinctifs de Liner (clause 4(c)).

| Option | Licence | Base | Effort estimé | Ce qui est perdu |
|---|---|---|---|---|
| **A. Shell DowFlow clean-room** | AGPL-3.0-only | Electron + renderer minimal, UI Flask existante, `<audio>`/`<video>`, backend Python | 2–4 semaines pour un MVP local ; 6–10 semaines pour la parité | Paroles synchronisées Liner, compte/cloud Liner, pitch, overlay, Discord RPC, 11 locales |
| B. Fork `th-ch/youtube-music` | MIT | Client Electron YouTube Music, plugins, Discord RPC | 3–6 semaines d'intégration | Bibliothèque locale et backend DowFlow à réécrire ; dépend de YouTube Music |
| C. Fork `Nuclear` | GPL-3.0 | Client Electron de streaming musical | 4–8 semaines | Sources et UI à adapter ; audit GPL/AGPL supplémentaire |
| D. Autorisation Liner | Licence 1.1 + avenant | Liner existant | 0 technique, délai juridique inconnu | Dépend de l'accord et de son périmètre |

**Recommandation : A**, avec une demande d'autorisation en parallèle. A est le
seul chemin qui ne dépend d'aucune tierce partie et qui reste entièrement
compatible AGPL. B est le repli le plus rapide si DowFlow accepte de perdre la
bibliothèque locale Liner et de dépendre de YouTube Music. C n'est retenu que si
les sources de streaming de Nuclear correspondent au besoin.

**Coût de remplacement immédiat** : sans nouveau shell, l'édition Music et
l'installateur `all` ne peuvent plus être produits. Le reste de DowFlow
(vidéo, films, anime, Source Manager, MediaFusion) n'est pas affecté. La
suppression du dossier n'apporte aucun bénéfice tant que la distribution est
suspendue ; elle détruirait la base de comparaison et les tests.

## 3. TorBox

### 3.1 Contrat officiel vérifié

Documentation consultée : `https://api-docs.torbox.app/operations/create_torrent`,
`/operations/request_torrent_download_link`, `/docs/torrents` et
`/docs/authentication`.

| Endpoint | Format | Champs | Réponse |
|---|---|---|---|
| `POST /v1/api/torrents/createtorrent` | `multipart/form-data` | `magnet` **ou** `file` ; optionnels `seed`, `allow_zip`, `name`, `as_queued`, `add_only_if_cached` | `{"success": true, "error": null, "detail": "Torrent Added Successfully", "data": {"hash", "torrent_id", "auth_id"}}` |
| `GET /v1/api/torrents/mylist` | query | `id`, `bypass_cache` | `data` objet ou liste, avec `download_state` et `files[]` |
| `GET /v1/api/torrents/requestdl` | query | `token` (requis), `torrent_id` (requis), `file_id` (optionnel), `zip_link`, `user_ip` | `data` = URL CDN |
| Erreurs | JSON | `success: false`, `error` chaîne ou liste, `detail` | 400 / 401 / 403 / 404 / 409 / 429 / 500 / 503 |

Le code DowFlow envoie bien :

- `files={"magnet": (None, to_magnet_uri(magnet))}` pour `createtorrent`, donc
  un vrai corps multipart avec une partie nommée `magnet` et **sans** nom de
  fichier ;
- `Authorization: Bearer <token>` sur les endpoints API ;
- `id` et `bypass_cache=true` sur `mylist` ;
- `token`, `torrent_id` et `file_id` en query sur `requestdl` ;
- le token n'est jamais placé dans le corps multipart ni dans les erreurs
  (redaction).

### 3.2 Tests ajoutés

`test/test_source_manager_torbox.py` couvre maintenant :

1. corps `multipart/form-data` avec boundary ;
2. partie `name="magnet"` contenant `urn:btih:` ;
3. en-tête `Authorization: Bearer` ;
4. absence du token dans le corps ;
5. paramètres `id` / `bypass_cache` de `mylist` ;
6. paramètres `token` / `torrent_id` / `file_id` de `requestdl` ;
7. enveloppe d'erreur avec `error` chaîne (mappée en `auth` quand le message
   parle de token) ;
8. enveloppe d'erreur avec `error` liste (mappée en `provider`) ;
9. liste de fichiers vide = `DebridPending`, pas un échec ;
10. forme « cached » documentée (`hash`, `torrent_id`, `auth_id`).

`test/test_source_manager_provider_formats.py` verrouille les deux autres
fournisseurs :

- Real-Debrid : `application/x-www-form-urlencoded`, champ `magnet` ;
- AllDebrid : `application/x-www-form-urlencoded`, champ `magnets[]`.

Résultat ciblé : **43 passed, 1 warning, 5 subtests passed** sur les six fichiers
Source Manager + download manager.

### 3.3 Runtime

| Vérification | Résultat |
|---|---|
| `TORBOX_API_KEY`, `TORBOX_TOKEN`, `REALDEBRID_TOKEN`, `ALLDEBRID_TOKEN` | **absents** de l'environnement |
| `portable_data/config.json` | pas de section `sources` |
| Appel réel à `api.torbox.app` | **aucun** |
| Appel réel à Real-Debrid / AllDebrid | **aucun** |

**Le runtime TorBox, Real-Debrid et AllDebrid reste non validé.** Les tests
prouvent uniquement que DowFlow construit les requêtes attendues. Pour valider
réellement TorBox, il faut un compte de test et un magnet de test :

```python
import os
from dowflow_extension.sources.providers import TorBoxProvider

provider = TorBoxProvider(os.environ["TORBOX_API_KEY"])
print(provider.resolve(os.environ["TORBOX_TEST_MAGNET"]).public())
```

Cet appel **crée un torrent sur le compte** et consomme un slot. Il doit être
lancé explicitement avec un compte de test, pas avec le compte principal de
l'utilisateur. Aucun résultat réel ne peut être déclaré avant cette exécution.

## 4. MediaFusion

### 4.1 Faits vérifiés sans runtime

| Élément | Preuve |
|---|---|
| Image `mhdzumair/mediafusion:6.2.0` | existe sur Docker Hub ; index OCI multi-arch |
| `linux/amd64` | `sha256:b3a411f70c9237fc683a4655eb75f6cb6c05787dc0433bf4c0ed28d9bb214b01` |
| `linux/arm64` | `sha256:ad5420e974343b4e6e4e975a4123f88fedf284552128cc061a79b328a0656fda` |
| Config de l'image | `Cmd: ["/usr/local/bin/mediafusion-api"]`, `WorkingDir: /mediafusion`, `ExposedPorts: 8000/tcp` |
| Binaire worker | le Dockerfile upstream copie `mediafusion-api` **et** `mediafusion-worker` dans `/usr/local/bin/` ; `backend/Cargo.toml` déclare `[[bin]] name = "mediafusion-worker"` |
| Commande worker upstream | `command: ["/usr/local/bin/mediafusion-worker"]` dans le compose complet |
| Variables | `HOST_URL`, `POSTER_HOST_URL`, `CONTACT_EMAIL`, `SECRET_KEY`, `POSTGRES_URI`, `REDIS_URL`, `STREAM_RS_PORT` |
| Migrations | `backend/src/migrate.rs` : `preflight()` puis `run()` ; l'API et le worker les appellent au démarrage |
| `MEDIAFUSION_AUTO_MIGRATE` | permet de désactiver les migrations automatiques de l'API ; non utilisé ici |
| TRAWL | `TRAWL_URL` optionnel ; sans lui, les indexeurs protégés par Cloudflare ne sont pas résolus par le pool de navigateurs |
| Compose DowFlow | API + worker + PostgreSQL 18 + Redis 7 ; API sur `127.0.0.1:8010` |

### 4.2 Procédure finalisée

`docs/merge/DOCKER_WINDOWS.md` contient désormais :

- le constat machine (WSL absent, Docker absent, port 8010 refusé) ;
- les faits vérifiés dans le registre et le dépôt upstream ;
- les commandes d'installation WSL2 + Docker Desktop avec élévation ;
- le démarrage, l'attente des migrations et la lecture des logs ;
- la limite TRAWL explicitement documentée ;
- le `start_period` du healthcheck porté à 300 s avec 20 tentatives pour un
  premier démarrage lent (changement non testé en runtime) ;
- la procédure de probe.

`services/mediafusion/.env.example` existe et couvre `MEDIAFUSION_SECRET_KEY`,
`MEDIAFUSION_HOST_URL`, `MEDIAFUSION_POSTER_HOST_URL` et
`MEDIAFUSION_CONTACT_EMAIL`.

### 4.3 Test réel préparé

`scripts/check_mediafusion.py` a été étendu. Il vérifie maintenant :

1. `/health` (statut HTTP et corps) ;
2. `/<profil>/manifest.json` (id, nom, version, types, ressources) ;
3. une recherche catalogue :
   `catalog/movie/mediafusion_search_movies.json?search=...`, ou le catalogue
   de recherche annoncé par le manifeste ;
4. `/stream/movie/tt0012349.json` : nombre de flux et nombre de flux contenant
   `url`, `externalUrl` ou `infoHash` ;
5. les temps de chaque étape.

Il retourne `ok: true` seulement si les quatre étapes répondent avec la forme
attendue. Il ne prouve pas qu'un lecteur peut ouvrir les URLs.

Exécution réelle du 2 décembre 2026 :

```json
{
  "base": "http://127.0.0.1:8010",
  "health": null,
  "manifest": null,
  "search": null,
  "stream": null,
  "ok": false,
  "error": "URLError: <urlopen error [WinError 10061] ... refused>"
}
```

Ce résultat prouve que le sidecar n'est pas démarré. **MediaFusion n'est pas
opérationnel et ne doit pas être déclaré comme tel.**

### 4.4 Blocage restant

| Élément | Statut |
|---|---|
| WSL2 | non installé ; installation = élévation + redémarrage |
| Docker Desktop | non installé |
| `docker compose up -d` | non exécuté |
| migrations PostgreSQL réelles | non vérifiées |
| Redis réel | non vérifié |
| worker réel | non vérifié |
| manifeste / recherche / flux réels | non vérifiés |

## 5. Qualité

### 5.1 Échec Vitest EPERM

**Diagnostic.** Le test
`desktop/liner/electron/local-tracks/library.test.ts` crée un lien symbolique
de fichier avec `fs.symlink`. Sous Windows, un processus non élevé ne peut le
faire que si le mode développeur est activé ou si le jeton possède
`SeCreateSymbolicLinkPrivilege`.

Constats :

| Vérification | Résultat |
|---|---|
| `fsutil behavior query SymlinkEvaluation` | évaluation locale → locale **activée** |
| Clé `HKLM\...\AppModelUnlock\AllowDevelopmentWithoutDevLicense` | **absente** : mode développeur désactivé |
| Exécution du test | `EPERM` systématique (25 exécutions sur 25) |
| Droits du processus | pas d'élévation administrateur |

**Traitement.** Le test n'est **pas supprimé**. Il attrape uniquement
`EPERM`/`EACCES` sur Windows et appelle `context.skip()` avec la raison
« file symlinks need Windows Developer Mode or SeCreateSymbolicLinkPrivilege ».
Toute autre erreur est relancée. Le test s'exécute normalement sur Linux, en CI,
ou sur un poste où le mode développeur est activé.

**Résultat.** Suite complète : **1 063 passés, 1 ignoré (1 064)**, 173 fichiers,
code de sortie 0. Le test ignoré est bien celui du lien symbolique.

**Limite.** L'assertion de sécurité n'a pas été exécutée sur cette machine ;
le skip est explicite, pas un succès déguisé.

### 5.2 WinError 5 intermittent

**Reproduction.** Le test
`test_download_manager.py::MusicIndexTests::test_recording_the_same_url_updates_instead_of_duplicating`
a été relancé :

- 60 exécutions isolées : **0 échec** ;
- 20 exécutions du fichier complet : **0 échec**.

La panne n'a pas été reproduite. Le rapport de validation précédent l'avait
observée une fois dans une suite complète, avec `PermissionError: [WinError 5]`.

**Analyse du code.** Deux problèmes réels ont été trouvés indépendamment de la
reproduction :

1. `_read_index()` attrapait **tous** les `OSError` et retournait `[]`. Une
   lecture bloquée temporairement par un antivirus ou l'indexeur Windows
   ressemblait donc à un index absent ; l'écriture suivante pouvait remplacer
   tout l'historique par une seule entrée.
2. `_write_index()` faisait `temporary.replace(path)` sans retry. Un partage
   de fichier transitoire pouvait lever `WinError 5`.

**Correctif.** Lecture et remplacement atomique retentent 4 fois avec un délai
court (50–200 ms). Après la dernière tentative, une lecture `PermissionError`
est relancée au lieu d'être convertie en index vide. Deux tests simulent deux
échecs consécutifs puis un succès, pour la lecture et pour le remplacement.

**Limite.** La cause racine n'est pas prouvée : le correctif traite une
hypothèse très plausible (verrou transitoire Windows), pas un `WinError 5`
réellement reproduit. Les tests de retry sont des tests unitaires avec
`mock`, pas des tests système.

### 5.3 Concurrence et écritures SQLite

| Fichier | Connexions | Journal / timeout | Verrou | Risque constaté | Traitement |
|---|---|---|---|---|---|
| `database.py` (`dowflow.db`) | une par opération | WAL, `timeout=15` | `threading.Lock` global | deux processus pouvaient courir sur `ALTER TABLE` | erreur `duplicate column name` tolérée |
| `dowflow_extension/sources/store.py` | une par opération | WAL ajouté, `timeout=10`, `busy_timeout=10000` | transactions `BEGIN IMMEDIATE` pour les ajouts | `replace_files` / `save_links` vérifiaient l'existence sur une autre connexion | vérification déplacée dans la transaction d'écriture |
| `dowflow_extension/core/reliability.py` | une par opération | WAL, `timeout=2`, `busy_timeout=2000` | `RLock` par instance | contention multi-processus > 2 s | documenté, pas modifié |
| `dowflow_extension/catalog.py` | lecture seule | `timeout=5` | aucun | lecture pendant une écriture | WAL permet un snapshot cohérent |

Le test `test_source_manager_concurrency.py` lance **4 écrivains et 4 lecteurs**
en parallèle (80 sources) : aucun `database is locked`, aucune source perdue.
Il vérifie aussi qu'une source supprimée avant `replace_files` / `save_links`
lève `SourceNotFound`, pas une erreur de clé étrangère.

**Limites.** SQLite reste mono-écrivain ; le test est mono-processus. Un stress
multi-processus et un test de bascule après coupure ne sont pas réalisés. Les
fichiers `-wal` et `-shm` doivent être sauvegardés avec la base.

### 5.4 Suites complètes

| Commande | Résultat |
|---|---|
| `.venv/Scripts/python.exe -m pytest -q` | **279 passed, 1 warning, 11 subtests passed** (47,41 s) |
| `tsc -b` | **0 erreur** |
| `vite build` | **succès** (renderer, main, preload) |
| `vitest run` | **1 063 passed, 1 skipped (1 064)**, 173 fichiers (114,91 s), code 0 |

L'unique warning Python est la dépréciation `httpx` de `starlette.testclient`
(`StarletteDeprecationWarning`), déjà présente avant ces changements.

### 5.5 Données utilisateur

Aucune donnée utilisateur n'a été modifiée. Les empreintes relevées avant les
suites et après les correctifs sont identiques :

| Fichier | SHA-256 |
|---|---|
| `dowflow.db` | `96c73d033aa972c63052cab5d65c87c369053494c48944fcfaefb42778d20ca7` |
| `film-library.json` | `fd01fa777d48ca2cc73eb0bd7d2ec6c72a2afafe6faebbcd6621ca82e2135966` |
| `data/dowflow-extension.json` | `4d4228e96c2e781ff96e0653f605c127fab11d4a2a52d4ab14e2cfffede05b8a` |
| `dowflow-reliability.db` | `d795fde75b506485e57f6e5b7c0c16ff46f232347c2f693c0e0c32b889a5f78d` |

## 6. Ce qui est corrigé, testé, exécuté et encore bloqué

| Point | Corrigé | Testé | Exécuté réellement | Encore bloqué |
|---|---|---|---|---|
| TorBox multipart | oui (déjà `e2a4905`, verrouillé ici) | 5 tests de contrat | non | compte de test absent |
| Real-Debrid / AllDebrid | non modifiés | 2 tests de format + flux simulés | non | compte de test absent |
| Liner | décision documentée, aucun code supprimé | inventaire et clauses | non (analyse documentaire) | autorisation écrite absente |
| MediaFusion | procédure + probe + healthcheck | probe compilé, non exécuté contre un sidecar | registre Docker Hub, Dockerfile, Cargo | WSL2/Docker absents |
| EPERM Vitest | skip conditionnel explicite | suite complète verte | 25 exécutions du test | assertion non exécutée ici |
| WinError 5 | retry lecture/écriture | 2 tests de retry | 0/60 + 0/20 sans reproduction | cause racine non prouvée |
| SQLite | WAL, transaction, `ALTER` | test 4+4 threads | oui | pas de stress multi-processus |

## 7. Commits

| Commit | Objet |
|---|---|
| `05918e2` | `test(sources): lock the TorBox, Real-Debrid and AllDebrid request formats` |
| `4b2c1b5` | `fix(music): retry transient index locks instead of dropping entries` |
| `667a3af` | `fix(sources): use WAL and check sources inside write transactions` |
| `d70b513` | `fix(database): tolerate a concurrent schema column upgrade` |
| `9953125` | `test(desktop): skip the symlink case only when Windows refuses it` |
| `aea4627` | `test(mediafusion): probe catalog search in the real sidecar check` |
| `5b2ee12` | `fix(mediafusion): allow a slow first migration before the healthcheck fails` |
| ce rapport | documentation et mise à jour de la procédure Docker |

## 8. Limites générales

- Aucun test TorBox, Real-Debrid ou AllDebrid avec un vrai compte.
- Aucun runtime MediaFusion : WSL2 et Docker Desktop ne sont pas installés.
- Aucune analyse juridique : la décision Liner est une lecture technique de la
  licence et du registre d'autorisations.
- Le test de lien symbolique est ignoré sur cette machine, pas exécuté.
- Le `WinError 5` n'a pas été reproduit ; la mitigation est testée par mocks.
- Aucun lancement interactif d'Electron dans cette phase : seuls `tsc`, `vite
  build` et Vitest ont été exécutés.

## Annexe A — modèle de demande d'autorisation Liner

> Objet : autorisation écrite de redistribuer une version modifiée de Liner dans DowFlow
>
> Bonjour,
>
> DowFlow est un projet AGPL-3.0 distribué publiquement. Son édition musicale
> intègre actuellement une version modifiée de Liner (`desktop/liner`), avec un
> backend Python local et un rebranding « DowFlow Music ».
>
> Je souhaite obtenir une autorisation écrite, signée par le titulaire des
> droits, couvrant :
>
> 1. la redistribution de binaires et de versions modifiées de Liner dans les
>    installateurs DowFlow ;
> 2. l'utilisation d'un backend DowFlow local, distinct des services officiels
>    Liner, sans retirer l'attribution ni les mentions de licence ;
> 3. l'usage du nom « Liner » pour décrire la base, ou les conditions de
>    rebranding que vous imposez ;
> 4. le périmètre des contributeurs et composants tiers concernés ;
> 5. la durée, le territoire et toute condition financière.
>
> Si vous préférez une licence commerciale distincte, merci de m'indiquer les
> termes. À défaut d'accord, DowFlow suspendra la distribution de cette édition
> et remplacera le shell par une implémentation compatible.
>
> Cordialement,
