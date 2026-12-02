# M2 — Intégration Stremio Enhanced

> État au 2 décembre 2026. Dépôt audité :
> `https://github.com/REVENGE977/stremio-enhanced`, commit
> `b15f3eb77961129996de8041ab1e0378a849d931`, version 1.2.1, licence MIT.
> Aucun plugin, `_eval`, marketplace ou page distante privilégiée n'a été repris.

## 1. Ce qui existait déjà dans DowFlow

Le shell `desktop/liner` est conservé ; il possède déjà une grande partie des
fonctions de bureau d'Enhanced, avec de meilleurs réglages de sécurité :

| Fonction | Enhanced | DowFlow avant M2 |
|---|---|---|
| Fenêtre Electron sans cadre, état de fenêtre | oui | oui (Liner) |
| Toujours au premier plan | réglage | **déjà intégré** |
| Discord Rich Presence | oui | oui pour DowFlow Music |
| Thèmes | fichiers CSS externes | thèmes de l'interface musique |
| Lecteurs externes | VLC/MPV + suivi de position | absent |
| Mises à jour | `electron-updater` | `electron-updater` Liner |
| Plugins | exécution JS arbitraire dans une page distante | rejeté |
| Streaming Server | second gestionnaire | un seul propriétaire DowFlow |

## 2. Fonctionnalités M2 réellement intégrées

### 2.1 Thèmes Stremio locaux

- `film_ui.py` définit quatre thèmes **intégrés** : `default`, `amoled`,
  `midnight`, `glass`.
- Les feuilles sont dans `static/film-themes/` et ne contiennent ni `@import`,
  ni `url()` distant, ni script.
- `film_web_server.py` injecte une seule balise locale
  `<link id="dowflow-theme" href="/dowflow-theme.css">` dans `index.html`
  avant de servir le bundle Stremio. Le CSS est servi par le même serveur
  loopback sur `127.0.0.1:8080`.
- Le choix est stocké dans `film-ui.json` (donnée utilisateur, ignorée par
  Git), via `GET/POST /api/film-ui` sur Flask. Les mutations refusent une
  origine non loopback.
- La page `/film` expose un bouton **Appearance**, un sélecteur et applique le
  thème après rechargement du cadre Stremio.

Limite : le thème n'est injecté que lorsque DowFlow sert le **bundle
précompilé** avec `film_web_server.py`. Le fallback webpack dev server ne
reçoit pas l'injection. Aucun CSS fourni par l'utilisateur n'est accepté.

### 2.2 Lecteurs externes VLC/MPV

- `dowflow_extension/external_players.py` détecte VLC et MPV aux emplacements
  Windows/macOS/Linux connus, avec surcharge explicite
  `DOWFLOW_VLC_PATH` / `DOWFLOW_MPV_PATH`.
- `/api/player/status` indique les lecteurs détectés.
- `/api/player/launch` accepte uniquement `vlc` ou `mpv` et une URL HTTP(S)
  validée. Aucun chemin d'exécutable, argument shell ou sous-titre arbitraire
  n'est accepté depuis le navigateur.
- Le Source Manager affiche un bouton VLC/MPV pour chaque lien vidéo débridé
  quand le lecteur est disponible.
- Le lancement utilise `subprocess.Popen([exe, url])`, sans shell.

Non repris : le suivi de position par socket MPV / HTTP VLC d'Enhanced, la
reprise de lecture et les sous-titres externes automatiques.

### 2.3 Déjà présent, conservé

- Toujours au premier plan via IPC gardé.
- Discord RPC du shell musical.
- État de fenêtre, mises à jour, deep links, arrêt propre.

## 3. Fonctionnalités Enhanced non intégrées

| Fonction | Raison |
|---|---|
| Plugins `.plugin.js` | exécution arbitraire dans une page distante privilégiée |
| Marketplace de plugins | pas de signature/permissions vérifiées |
| `_eval` | accès JavaScript arbitraire |
| Thèmes CSS utilisateur | surface d'injection et dépendances distantes |
| Fenêtre Stremio native transparente | DowFlow n'a pas encore de fenêtre Stremio Electron dédiée ; le shell Liner est une application musicale |
| Suivi de position VLC/MPV | nécessite une IPC lecteur et une reprise de lecture |
| Téléchargement/GPU/service controllers Enhanced | doublons des fonctions DowFlow ou hors périmètre |
| Second Streaming Server | conflit de processus et de ports |

## 4. Licence et provenance

- Enhanced est MIT ; le texte et le copyright sont conservés dans
  `third_party/licenses/Stremio-Enhanced-MIT.txt`.
- Aucun fichier Enhanced n'a été copié : les thèmes et le lanceur sont des
  réimplémentations DowFlow à partir des concepts audités.
- DowFlow reste AGPL-3.0-only ; les obligations de source et de notices
  s'appliquent.

## 5. Vérifications exécutées

| Vérification | Résultat |
|---|---|
| `pytest -q test/test_enhanced_m2.py` | **8 passés** |
| Écriture/lecture/validation du thème | passées |
| Injection réelle dans un serveur `film_web_server` lancé sur un port loopback temporaire | passée : lien présent, CSS servi |
| `GET/POST /api/film-ui` Flask avec origine étrangère | 403 ; thème valide écrit dans un dossier temporaire |
| Validation d'URL lecteur | HTTP(S) seulement ; FTP, `javascript:`, credentials et caractères de contrôle refusés |
| Lancement Popen | testé avec un faux exécutable et `Popen` simulé ; **aucun vrai VLC/MPV lancé** |
| VLC/MPV installés sur cette machine | **non détectés** |
| Thème visuel dans Stremio | **non inspecté dans un navigateur** ; seul le HTML/CSS servi a été vérifié |

## 6. Reste à faire pour M2

- Installer VLC ou MPV pour un test réel de lancement.
- Vérifier visuellement les quatre thèmes dans Stremio Web et corriger les
  sélecteurs propres à certaines pages.
- Décider si le fallback webpack doit aussi recevoir un thème (nécessiterait
  une injection dans le dev server ou un proxy local).
- Ne pas ajouter de plugins tant qu'un hôte isolé, signé et à permissions
  explicites n'existe pas.
