# DowFlow Final Integration & Quality — rapport

**Date :** 30 novembre 2026  
**Périmètre :** profils de recherche, fiabilité SQLite persistante, supervision
des processus, préparation de l'installation Windows, validation Stremio,
interface et mesures finales.  
**Principe :** les moteurs Comet, WAStream et LooStream restent indépendants.
Aucun de leurs scrapers/proxys n'a été réécrit. Aucun Docker.

## 1. Ce qui est livré

| Brique | Emplacement | État |
|---|---|---|
| Profils RAPIDE / ÉQUILIBRÉ / COMPLET | `dowflow_extension/core/unified.py`, `delivery/config.py`, UI `/configure` | livré, testé |
| Fiabilité SQLite persistante | `dowflow_extension/core/reliability.py` | livré, observations live |
| Supervision avec preuve d'identité | `dowflow_extension/service_manager.py`, `film_service.py` | livré, refus externe testé |
| Diagnostic d'installation | `dowflow_extension/installer.py doctor` | livré, exécuté |
| Bootstrap Windows propre | `tools/clean_install_windows.ps1` | préparé, syntaxe vérifiée |
| UI finale | `/dowflow`, `/configure` | intégrée sans refonte du design |
| Tests | `test/test_final_integration.py`, suite complète | 196 passed |

## 2. Profils de recherche

Le profil est enregistré dans `preferences.search_profile` et sélectionnable
dans **Configuration → Classement et préférences → Profil de recherche**.

| Profil | Grâce avant annulation | Délai global | Comportement |
|---|---:|---:|---|
| RAPIDE (`fast`) | 0,75 s | configuré | premier résultat rapide, annulation contrôlée des moteurs encore lents |
| ÉQUILIBRÉ (`balanced`) | automatique, 0,75 à 3 s selon les observations | configuré, 30 s par défaut | attente raisonnable des résultats partiels |
| COMPLET (`complete`) | 0 | au moins le timeout moteur max + 2 s | attend tous les moteurs activés jusqu'à leur timeout |

Tests dédiés :

- `test_profiles_resolve_to_effective_windows`
- `test_complete_profile_waits_for_all_active_engines`
- `test_fast_profile_cancels_slow_engine_after_short_grace`

Le profil effectif est exposé à plat par `/unified/status` (`profile`,
`profile_settings`). Le profil par défaut actuel est **Équilibré**.

## 3. Fiabilité persistante

Base séparée : `dowflow-reliability.db`, à côté de `settings.db_path` et ignorée
par Git.

Tables : `engine_stats`, `stream_stats`, `delivery_stats`, `events`. Le store
conserve succès, échecs, latence cumulée, dernière erreur, dernier passage et
historique borné (5 000 événements / 5 000 entrées de flux).

État lu après les tests :

```text
Comet : 13 succès, 0 échec, latence moyenne 230,6 ms, erreur 0,0 %
132 entrées de flux observées
Delivery : hls 7/0, http 7/1, segment 5/0
Base : 160 Ko
```

Ces chiffres ont survécu au redémarrage de l'extension. Ils représentent des
**observations de disponibilité et de livraison**, pas des preuves de lecture
vidéo.

## 4. Service Manager

Le manager vérifie, avant tout arrêt, l'identité enregistrée : ligne de commande,
image, date de création et répertoire de travail. Un PID sans preuve est refusé.
`film_service` applique la même exigence pour ses propres états ; ses services
sont exposés en **lecture seule** au manager (`stoppable_by_manager: false`).

Supervision observée :

```text
DowFlow Extension : pid 26048, possédé, identité vérifiée, RSS ~78 Mo
Comet             : externe, non arrêté
film_service      : streaming-server, comet, stremio-web vivants ;
                    dowflow-extension ancien pid mort, non supprimé
```

Test de sécurité réel : la commande d'arrêt de Comet a été **refusée** car le
processus est externe ; Comet est resté joignable en HTTP 200. Le redémarrage de
l'extension, lui, a été exécuté par le manager avec identité vérifiée.

## 5. Installation Windows

Le diagnostic réel sur cette machine passe :

```text
python 3.14.3, node 24.14.1, npm 11.21.3, uv 0.13.10,
pnpm 12.21.0, corepack 0.34.6, git 2.56.0, ffmpeg 8.1.1
comet true, comet_venv true, wastream true, loostream true,
extension true, lock true, node_ok true
missing [], optional_missing [], ok true
```

Le bootstrap `tools/clean_install_windows.ps1` :

1. installe via winget les runtimes manquants (Python, Git, Node LTS, uv) ;
2. active pnpm via corepack lorsqu'il est absent ;
3. exige un dépôt Comet existant dans `films/comet` et ne le clone pas ;
4. crée `.venv`, installe `requirements.txt` puis les moteurs via
   `python -m dowflow_extension.installer install` ;
5. termine par `doctor --json`.

Le script a été contrôlé syntaxiquement, et son mode `-VerifyOnly` a été exécuté
avec succès (`ok true`). En revanche, **il n'a pas été exécuté en installation
complète sur une machine Windows vierge**. Cette validation reste à faire
sur VM propre, avec Internet et un Comet existant. `pnpm` n'est pas requis par le
cœur DowFlow ; il reste un prérequis optionnel de l'outillage LooStream.

## 6. Validation Stremio

Client utilisé : **Stremio Web officiel** (`https://web.stremio.com`), non
modifié.

| Test | Résultat |
|---|---|
| Installation de l'addon par URL | confirmée |
| Bouton Configure | ouvert, page locale affichée |
| Recherche film | requête effectuée, catalogue DowFlow accessible |
| Recherche série | page The Body S01E01 atteinte ; l'API addon renvoie les flux |
| Réception des flux locaux | confirmée dans Stremio |
| Lecture vidéo locale | **réelle, confirmée** |
| Proxy HTTP | lecture navigateur réelle via `/proxy/http/{token}`, Range 206 |
| Proxy HLS | playlist réécrite, segments 200, décodage ffprobe/ffmpeg |
| Arrêt / redémarrage | extension arrêtée/relancée par le manager, identité vérifiée |
| Refus d'arrêt d'un processus externe | Comet refusé, toujours 200 |

Dernier état mesuré du lecteur officiel, sur le flux HTTP local DowFlow
(`dowflow:local:3`) :

```text
currentTime = 345,25 s
duration = 2491,093 s
paused = false
readyState = 4
buffered = [0, 445,962]
video = 970 × 406
error = null
```

Le flux local est bien servi par DowFlow (`/local/...`), pas par un média
synthétique. La lecture a continué après plusieurs minutes.

### Séries et torrents

L'API addon renvoie réellement **23 flux Comet** pour
`tt8014982:1:1` (The Body S01E01). En revanche, Stremio Web officiel n'affiche
pas ces torrents : le navigateur n'a pas de serveur de streaming torrent local,
contrairement au build Stremio Web local utilisé comme secours. Aucune lecture
de série n'est donc déclarée validée. Il ne s'agit pas d'un flux DowFlow
synthétique.

### HLS

Le proxy HLS a été testé avec une vraie vidéo locale remuxée en HLS :

- master réécrit, URLs amont absentes ;
- segments `.ts` et init servis en 200 ;
- `ffprobe`/`ffmpeg` décodent `h264 720×406`, AAC, durée ~20 s, `decode=0`.

Le test HLS a utilisé temporairement `allow_loopback=true` et le port 8092, puis
la configuration a été restaurée (`allow_loopback=false`, ports `[80, 443]`,
domaines `[]`). La lecture HLS **dans Stremio officiel** n'a pas été validée.

## 7. Interface

- Tableau de bord : cartes Comet, moteurs unifiés, catalogue, Delivery,
  **profil de recherche**, services locaux et **fiabilité persistante**.
- La carte services détaille désormais `film_service` en lecture seule.
- Configuration : sélecteur des trois profils, qualité, langues, proxy, cache
  et liens JSON. Les performances (concurrence, retries, grâce, historique et
  monitoring) sont automatiques et n'ont plus de carte dédiée.
- Diagnostics : ajout d'une ligne de fiabilité SQLite et de l'état
  `film_service`.
- Design existant conservé (mêmes variables CSS, cartes, tableaux, page
  `/configure`).

Inspection finale effectuée dans le navigateur sur `/dowflow` et `/configure` :
profil « Équilibré », ports `80, 443`, `film_service` visible, fiabilité à
13 succès. Aucune capture d'écran n'a été produite.

## 8. Mesures réelles

Recherches addon réelles, Comet actif, profil Équilibré :

| Requête | Latence HTTP | Flux | Commentaire |
|---|---:|---:|---|
| `tt8014982:1:1` (série) | 249,6 ms | 23 | aucun flux torrent affiché par Stremio Web |
| `tt0012349` (film) | 331,7 ms | 49 | flux Comet réels |

Fiabilité Comet persistée : moyenne 230,6 ms sur 13 succès.

CPU/RAM des processus backend pendant la lecture locale bufférisée :

| Processus | RSS | CPU observé |
|---|---:|---:|
| DowFlow Extension | 72,7 Mo | ~0 % (aucune requête active) |
| Comet | 108,4 Mo | ~0 % |
| Stremio runtime / streaming server | 55,3 Mo | ~0 % |
| Serveur web local | 14,6 Mo | ~0 % |
| **Total backend** | **~251 Mo** | — |

Le CPU à 0 % reflète une lecture déjà bufférisée, pas une pointe de charge. Pour
mesurer la livraison, 20 requêtes Range locales réelles ont été exécutées :

```text
20 × HTTP 206, 10,0 Mo, 0,12 s, 81,5 Mo/s
CPU application pendant la rafale : 89,19 %
RSS application pendant la rafale : 49,9 Mo
```

Cette rafale est une mesure de livraison, **pas** une lecture vidéo. La mémoire
du navigateur n'est pas incluse dans le total backend.

## 9. Tests et vérifications

```text
python -m pytest -q
196 passed, 1 warning, 6 subtests passed  (55,83 s)

python -m compileall -q dowflow_extension film_service.py test  → OK
python -m dowflow_extension.installer doctor --json             → ok true
PowerShell parse tools/clean_install_windows.ps1                → OK
```

`pytest.ini` limite la découverte à `test/` et exclut `backups/`, `films/` et
`.venv/` ; sans cela, la collecte ramassait les copies de sauvegarde et les
tests Comet du dépôt imbriqué, avec des erreurs d'import qui ne concernent pas
DowFlow.

## 10. Limites restantes

- **Lecture réelle de série non validée** : Stremio Web officiel n'affiche pas
  les torrents sans serveur de streaming local.
- **Application native Stremio non testée** : la validation a été faite dans
  Stremio Web officiel non modifié.
- **HLS dans Stremio non validé** : le proxy HLS est décodé par ffmpeg, pas lu
  dans le lecteur Stremio.
- **WAStream et LooStream non lus** : non démarrés / non configurés (sources,
  débrid, TMDB). Aucun flux vidéo de ces moteurs n'a été validé.
- **Installation vierge non exécutée** : bootstrap et doctor seulement ; un
  essai sur VM Windows propre reste nécessaire. Comet doit être fourni.
- **MediaFlow non disponible** : adaptateur désactivé, non validé.
- La fiabilité enregistre des observations, pas des lectures prouvées.
- Le CPU/RAM du navigateur et de l'ensemble de la machine n'est pas mesuré.
- La configuration proxy a été restaurée sans loopback ; un test de proxy vers
  une source loopback exige de réactiver explicitement `allow_loopback`.

## 11. Sauvegarde et installation

Sauvegarde avant cette phase :
`backups/dowflow-final-integration-20261130-221808/` — **73 fichiers**, sans
`films/`, `node_modules`, secrets ni bases runtime.

Démarrage local :

```bat
.venv\Scripts\python.exe -m dowflow_extension.service_manager start
.venv\Scripts\python.exe -m dowflow_extension.service_manager status
```

Puis ouvrir `http://127.0.0.1:8090/dowflow` et installer
`http://127.0.0.1:8090/manifest.json` dans Stremio.

Installation propre préparée :

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools/clean_install_windows.ps1
```

Aucun commit n'a été créé dans cette phase.
