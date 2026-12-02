# Audit des dépôts — DowFlow Beta

> Date de l'audit : 2 décembre 2026  
> Périmètre : MediaFusion, Debrid Media Manager (DMM), Stremio Enhanced, comparés à DowFlow `f6af287`.  
> Aucun code applicatif de DowFlow n'a été modifié. La licence et le README ont été mis à jour le 2 décembre 2026 ; les ajouts d'audit restent dans `docs/merge/` et `docs/THIRD_PARTY_LOCK.md`.

## 1. Synthèse exécutive

Les trois dépôts ne jouent pas le même rôle et ne présentent pas le même risque :

| Dépôt | Rôle réel | Technologie | Licence | Verdict d'intégration |
|---|---|---|---|---|
| **MediaFusion** | Moteur d'agrégation, d'indexation et addon Stremio complet | Rust/Axum + PostgreSQL + Redis + React | MIT | **Réutilisable en sidecar natif**, sans portage Python |
| **Debrid Media Manager** | Gestionnaire de sources Debrid, bibliothèque et addons « Cast » | Next.js 15 + TypeScript + Prisma + MySQL | **AGPL-3.0-only** | **Compatible depuis le passage de DowFlow en AGPL-3.0-only** ; réutilisation avec notices |
| **Stremio Enhanced** | Shell Electron destiné à Stremio Web, plugins et thèmes | Electron 45 + TypeScript | MIT | **Concepts réutilisables, code de plugins à rejeter** pour des raisons de sécurité |

DowFlow possède déjà un shell Electron (`desktop/liner`) plus sûr que celui d'Enhanced. La migration desktop n'est donc pas un passage « PyWebView → Electron », mais la **consolidation du client Electron existant** avec les fonctions desktop utiles d'Enhanced.

Trois écarts au plan initial ont été confirmés :

1. **MediaFusion écoute sur le port 8000 par défaut**, pas 8001. Ce port est déjà utilisé par Comet dans DowFlow : le sidecar devra être configuré sur un port libre, par exemple **8010**.
2. **DowFlow a déjà Electron** (`desktop/liner`, Electron 44, React 19, Vite 8) avec `nodeIntegration: false`, `contextIsolation: true`, `webSecurity: true`, un preload `contextBridge` et un garde IPC. Ce socle est préférable à celui d'Enhanced.
3. **Enhanced n'est pas un modèle de sécurité** : il charge `https://web.stremio.com/` avec `nodeIntegration: true` et `webSecurity: false`, puis injecte les plugins dans ce contexte distant. Ce modèle ne doit pas être repris.

## 2. Méthode et limites

- Clones superficiels (`--depth 1 --single-branch`) dans `C:\Users\diego\Desktop\DowFlow-Research`.
- Audit statique : manifestes, arborescences, routes, modèles, migrations, licences, documentation.
- Aucun service PostgreSQL, Redis, MySQL ou Docker n'est installé sur la machine. Les tests d'intégration réels de MediaFusion et DMM n'ont donc pas pu être exécutés.
- Les compilations lancées ne prouvent pas le fonctionnement runtime ; elles vérifient seulement que le code et ses dépendances se compilent dans l'environnement présent.
- Aucun compte Debrid réel n'a été utilisé. Les tests « live » de DMM sont explicitement exclus par sa configuration Vitest.

## 3. Environnement de vérification

| Élément | Valeur |
|---|---|
| OS | Windows, Git Bash |
| Node.js | `v24.14.1` |
| npm | `11.21.3` |
| Rust / Cargo | `1.99.1` |
| Git | `2.56.0` |
| Espace disque initial | ~38 Go libres (≈33 Go en fin d'audit) |
| PostgreSQL / Redis / MySQL / Docker | absents |

## 4. Identité exacte des dépôts

| Dépôt | URL | Commit | Date | Version | Licence | Fichiers suivis |
|---|---|---|---|---|---|---|
| MediaFusion | `https://github.com/mhdzumair/MediaFusion.git` | `f01aba8bfbfe0c31ead9463e05f0a361ddc651fc` | 2026-10-24 | 6.2.0 | MIT | 1 518 |
| Debrid Media Manager | `https://github.com/debridmediamanager/debrid-media-manager.git` | `8175e547adbc79b1915bbc26120213640ac78346` | 2026-12-02 | 4.0.1 | AGPL-3.0-only | 2 834 |
| Stremio Enhanced | `https://github.com/REVENGE977/stremio-enhanced.git` | `b15f3eb77961129996de8041ab1e0378a849d931` | 2026-11-25 | 1.2.1 | MIT | 117 |
| DowFlow (référence) | `https://github.com/diego1505-Art/DowFlow.git` | `f6af287d4f85fe6ee501502c6c54238f774aebae` | 2026-12-02 | — | AGPL-3.0-only | — |

Les licences ont été vérifiées dans les fichiers du dépôt, pas seulement dans les badges README :

- MediaFusion : `LICENSE`, « MIT License », copyright 2023 TamilBlaster Stremio Add-on.
- DMM : `LICENSE`, GNU Affero General Public License v3.
- Enhanced : `LICENSE.md`, MIT ; `package.json` déclare `"license": "MIT"`.

## 5. État des compilations et tests

| Projet | Commande | Résultat | Portée réelle |
|---|---|---|---|
| Enhanced | `npm ci` | **Échec** : dépendance git `electron-libmpv` → `node-gyp rebuild`, `node-gyp` absent du `PATH` | Installation native |
| Enhanced | `npm install --ignore-scripts` puis `node node_modules/typescript/bin/tsc` | **Succès, 0 erreur** | Compilation TypeScript uniquement |
| Enhanced | `npm run dist` | **Échec d'environnement** : `tsc` non résolu dans le script npm, alors que le binaire local existe | Le même `tsc` direct passe |
| Enhanced | Runtime Electron | **Non exécuté** | Pas de validation fenêtre, plugins, thèmes, Rich Presence |
| MediaFusion | `SQLX_OFFLINE=true cargo check --bin mediafusion-api --bin mediafusion-worker` | **Succès**, 0 warning, 10 min 37 s | Compilation Rust hors base |
| MediaFusion | Tests `backend/tests`, API, worker | **Non exécutés** | PostgreSQL + Redis requis |
| DMM | `npm ci` | **Échec** : `node-datachannel` → `prebuild-install`/`npm` absents du `PATH` | Installation native |
| DMM | `npm ci --ignore-scripts` | **Succès** : 876 paquets installés | Contournement de l'installation native |
| DMM | `vitest run` (hors intégration/live) | **Non concluant** : installation `--ignore-scripts`, échecs massifs, cause non isolée | Tests unitaires |
| DMM | Tests d'intégration, comptes Debrid | **Non exécutés** | MySQL + comptes réels requis |
| DowFlow | `python -m pytest -q` | **240 passés, 1 échec** (`test_broken_engine_does_not_block_other_engines`) | Base de régression ; échec à diagnostiquer |

> L'échec DowFlow est reproductible : la réponse contient 0 flux au lieu de 2, le journal ne montre aucune requête Comet et une requête Keyless sur 7010. Les documents n'ont modifié aucun code ; l'échec doit être traité comme un point de base ouvert avant de déclarer la suite verte.

## 6. Constats structurants

### 6.1 MediaFusion est un addon Stremio complet, pas une bibliothèque à importer

MediaFusion expose déjà le contrat Stremio (`manifest.json`, `catalog`, `meta`, `stream`) et possède son propre stockage PostgreSQL, ses migrations, son cache Redis et son worker. La bonne frontière est un **sidecar** lancé et supervisé par DowFlow, interrogé via son API HTTP, puis normalisé par un adaptateur DowFlow.

Conséquence : il ne faut pas recopier ses tables dans `dowflow.db`, ni réécrire ses scrapers en Python. La valeur est dans le binaire Rust et son schéma, pas dans une transposition partielle.

### 6.2 DMM est un produit monolithique et sous AGPL

DMM n'est pas un simple fichier de connexion Debrid : c'est une application Next.js de 2 834 fichiers, avec 964 fichiers de test, un schéma Prisma MySQL de plus de 100 modèles, des addons Cast par fournisseur et une forte dépendance à son infrastructure et à ses services sponsor. DowFlow étant désormais AGPL-3.0-only, la copie est compatible ; il faut néanmoins cibler les modules utiles et documenter les fichiers repris.

### 6.3 Enhanced apporte surtout une expérience desktop, pas une architecture sûre

Enhanced sait gérer des fenêtres, des thèmes, des plugins, Discord RPC et un serveur de streaming. Mais son modèle de plugins repose sur l'injection de scripts dans une page distante avec accès Node. La partie réutilisable est l'**expérience fonctionnelle** (marketplace, thèmes, réglages, RPC), pas le mécanisme d'exécution.

### 6.4 DowFlow a déjà une base Electron exploitable

`desktop/liner` contient 910 fichiers suivis, 173 tests, un preload `contextBridge`, un garde IPC (`isTrustedSender`, `confineToApp`), la gestion d'état de fenêtre, les mises à jour `electron-updater`, les deep links et le lancement/arrêt du backend Python. C'est le socle à consolider.

## 7. Écarts avec le plan initial

| Plan initial | Réalité vérifiée | Décision |
|---|---|---|
| MediaFusion sur 8001 | 8000 par défaut (`STREAM_RS_PORT`) | Configurer 8010 pour éviter le conflit avec Comet |
| Migration PyWebView → Electron | Electron déjà présent dans `desktop/liner` | Consolider Liner, ne pas repartir de zéro |
| Enhanced comme socle desktop | Enhanced est un shell pour Stremio Web, non sécurisé | Reprendre des fonctions, pas le socle |
| DMM « fusion maximale » | AGPL + monolithe Next/MySQL | DowFlow passé AGPL-3.0-only ; réutilisation ciblée possible |
| Clones complets | Clones superficiels aux SHA exacts | Suffisant pour l'audit, insuffisant pour un diff historique complet |

## 8. Risques ouverts

| Risque | Niveau | Traitement |
|---|---|---|
| AGPL de DMM | Élevé | Décision prise : DowFlow AGPL-3.0-only ; obligations de source |
| Plugins Enhanced | **Critique** | Réécriture avec manifeste, permissions, isolation |
| Port 8000 déjà pris | Élevé | Port dédié 8010, configuration explicite |
| PostgreSQL + Redis + MySQL | Élevé | Profils de démarrage, sidecars optionnels |
| Double serveur de streaming | Élevé | Un seul propriétaire : `ServiceManager` DowFlow |
| Secrets Debrid | Élevé | Stockage chiffré, jamais dans les logs ou le renderer |
| Données utilisateur | Critique | Sauvegarde et migration réversible, aucune réinitialisation |

## 9. Porte de sortie du Milestone 1

Le Milestone 1 est considéré comme terminé lorsque :

- [x] les trois dépôts sont clonés aux SHA exacts ;
- [x] les licences et technologies sont documentées ;
- [x] les composants réutilisables et rejetés sont identifiés ;
- [x] l'architecture cible et le plan de migration sont écrits ;
- [x] le risque AGPL est explicité ;
- [x] la décision de licence est prise (DowFlow AGPL-3.0-only) ;
- [ ] les compilations réalisables sont terminées et leurs résultats reportés ;
- [ ] le journal final des tests est annexé sans confondre compilation et validation runtime.

Les points non cochés ne bloquent pas la rédaction de l'architecture, mais **interdisent de déclarer la fusion « validée »**.
