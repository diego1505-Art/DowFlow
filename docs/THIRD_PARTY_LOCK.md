# Third-Party Lock — DowFlow Beta

> Fichier de verrouillage des composants tiers utilisés ou étudiés pour DowFlow Beta.  
> Dernière mise à jour : 3 décembre 2026.
> DowFlow utilise des composants tiers selon trois modes distincts : code adapté
> (DMM), sidecar d'image upstream (MediaFusion) et shell existant (Liner).
> Aucun de ces modes ne rend le composant tiers relicenciable sous AGPL par
> simple inclusion ; voir le risque Liner ci-dessous.

## 1. Référence DowFlow

| Champ | Valeur |
|---|---|
| Dépôt | `https://github.com/diego1505-Art/DowFlow.git` |
| Commit de référence | `f6af287d4f85fe6ee501502c6c54238f774aebae` |
| Date | 2026-12-02 |
| Licence | AGPL-3.0-only |
| État | Audit et intégration partielle : sidecar MediaFusion, Source Manager DMM, always-on-top Electron ; voir `docs/merge/INTEGRATION_VALIDATION_REPORT.md` |

## 2. Composants verrouillés

### 2.1 MediaFusion

| Champ | Valeur |
|---|---|
| URL | `https://github.com/mhdzumair/MediaFusion.git` |
| Commit | `f01aba8bfbfe0c31ead9463e05f0a361ddc651fc` |
| Date | 2026-10-24 |
| Version | 6.2.0 |
| Licence | MIT |
| Copyright | 2023 TamilBlaster Stremio Add-on |
| Fichiers suivis | 1 518 |
| Backend | Rust, Axum, SQLx, PostgreSQL, Redis |
| Frontend | React |
| Lockfile Rust | `backend/Cargo.lock` (681 paquets) |
| Lockfile frontend | `clients/frontend/pnpm-lock.yaml` |
| Migrations | 45 paires dans `backend/migrations/` |
| Port DowFlow | **8010** (conteneur 8000) |
| Composants utilisés | API, worker, PostgreSQL, Redis via image 6.2.0 |
| Modifications DowFlow | `services/mediafusion/`, adaptateur `MediaFusionEngine`, port 8010 |
| Tests réalisés | `cargo check` API + worker : succès ; contrat Stremio : test passé |
| Tests non réalisés | Runtime Docker, migrations, scraping, flux réel (Docker absent) |

**Obligations :** conserver le texte MIT et le copyright dans les notices de distribution. Documenter toute modification des fichiers source. Le texte complet est dans `third_party/licenses/MediaFusion-MIT.txt`.

### 2.2 Debrid Media Manager

| Champ | Valeur |
|---|---|
| URL | `https://github.com/debridmediamanager/debrid-media-manager.git` |
| Commit | `8175e547adbc79b1915bbc26120213640ac78346` |
| Date | 2026-12-02 |
| Version | 4.0.1 |
| Licence | **AGPL-3.0-only** |
| Fichiers suivis | 2 834 |
| Stack | Next.js 15.5.28, React 19.1.1, Prisma 6.5, MySQL 8 |
| Lockfile | `package-lock.json` |
| Modèles Prisma | 100+ |
| Fichiers de test | 964 |
| Port documenté | 3000 |
| Composants utilisés | Parsing magnets, providers Real-Debrid/AllDebrid/TorBox, déduplication, collections |
| Modifications DowFlow | `dowflow_extension/sources/`, API `/api/sources`, page `/sources` ; notice `sources/NOTICE` |
| Tests réalisés | 11 tests Source Manager, providers simulés, API et persistance ; suite complète 269 passés, 11 subtests |
| Tests non réalisés | Appels réels aux comptes Debrid, MySQL DMM, addons Cast, runtime Next.js |

**Obligations :** DowFlow est AGPL-3.0-only depuis le 2 décembre 2026. La copie ou l'adaptation de DMM est compatible ; conserver les notices, fournir le source et respecter la clause réseau. Le code adapté est documenté dans `docs/merge/DMM_SOURCE_MANAGER.md` et `dowflow_extension/sources/NOTICE`. Voir aussi `docs/merge/LICENSE_COMPATIBILITY.md`.

### 2.1.1 MediaFusion métadonnées — A5

| Champ | Valeur |
|---|---|
| Source | `mhdzumair/MediaFusion` |
| Commit | `f01aba8bfbfe0c31ead9463e05f0a361ddc651fc` |
| Licence | MIT (copyright 2023 TamilBlaster Stremio Add-on) |
| Fichiers étudiés | `backend/src/demagnetize.rs`, `backend/src/scrapers/torrent_metadata.rs`, `backend/src/providers/file_selection.rs` |
| Code copié | **Aucun fichier upstream copié** ; `src/metadata.rs` est une adaptation réduite et indépendante |
| Implémentation DowFlow | `tools/mediafusion_worker/src/metadata.rs`, op `metadata` de `src/protocol.rs` ; parsing `.torrent` dans `dowflow_extension/sources/torrents.py` |
| Dépendances ajoutées | `mainline` 7 (MIT), `futures` 0.3 (MIT/Apache-2.0), `sha1` 0.11 (MIT/Apache-2.0) |
| Tests | 49 unitaires Rust + 8 protocole ; 7 tests A5 Python ; suite complète 452 passés, 1 ignoré, 11 subtests |
| Tests non réalisés | DHT publique réelle, torrent public réel, lecture via Streaming Server |

**Obligations :** conserver `LICENSE-MediaFusion.txt`, `NOTICE` et `SOURCE.md`
avec toute redistribution du worker ou de son code source. La mention MIT doit
rester attachée à `src/metadata.rs`. Aucun composant MediaFusion PostgreSQL,
Redis, Axum, proxy ou `lava_torrent` n'est intégré. Le code DowFlow reste
AGPL-3.0-only ; voir `docs/A5-TORRENT-METADATA.md`.

### 2.2.1 DMM Hashlist — A4

| Champ | Valeur |
|---|---|
| Source auditée | `debridmediamanager/debrid-media-manager` |
| Commit | `8175e547adbc79b1915bbc26120213640ac78346` (v4.0.1) |
| Licence source | **AGPL-3.0-only** |
| Fichiers étudiés | `src/services/hashlists.ts`, `src/pages/api/hashlists.ts`, `src/pages/api/hashlists/names.ts`, `src/pages/api/torrents/identify.ts`, `src/services/database/hashSearch.ts`, `src/services/database/hashImdb.ts`, `src/utils/hashlistSource.ts`, `src/pages/hashlist.tsx` |
| Code DMM copié | **Aucun** |
| Implémentation DowFlow | `sources/lzstring.py` (décodeur indépendant) et `sources/hashlists.py` (parseur indépendant) ; format et modèle de données seulement |
| Dépendance ajoutée | `rusqlite` 0.32 (MIT) + SQLite (domaine public), côté worker Rust |
| Tests | 18 tests A4 ; suite Python 423 passés, 1 ignoré ; Rust 42 + 6 passés |

**Obligations :** DowFlow reste AGPL-3.0-only ; la notice DMM existante et le
texte AGPL couvrent la compatibilité de licence. Aucun fichier DMM n'étant
copié, aucune notice de copyright supplémentaire n'est ajoutée pour A4. Le
format et les noms de champs sont conservés pour l'interopérabilité ; toute
évolution future qui copierait du code DMM devra repasser par cet audit.

### 2.3 Stremio Enhanced

| Champ | Valeur |
|---|---|
| URL | `https://github.com/REVENGE977/stremio-enhanced.git` |
| Commit | `b15f3eb77961129996de8041ab1e0378a849d931` |
| Date | 2026-11-25 |
| Version | 1.2.1 |
| Licence | MIT (`LICENSE.md`) |
| Fichiers suivis | 117 |
| Stack | Electron 45, TypeScript, electron-builder 26.4 |
| Lockfile | `package-lock.json` |
| Tests | Aucun test trouvé |
| Composants prévus | Concepts UI, thèmes, RPC, lecteurs externes |
| Modifications DowFlow | `film_ui.py`, `film_web_server.py`, `static/film-themes/`, `dowflow_extension/external_players.py` ; réimplémentation, aucun fichier Enhanced copié |
| Tests réalisés | `tsc` : succès ; `test/test_enhanced_m2.py` : 8 passés ; injection réelle du thème dans `film_web_server` |
| Tests non réalisés | Runtime Electron complet, plugins, thèmes visuels, lancement réel VLC/MPV (aucun lecteur installé) |

**Obligations :** conserver le texte MIT et le copyright (`third_party/licenses/Stremio-Enhanced-MIT.txt`). Ne pas reprendre le modèle d'exécution des plugins sans réécriture de sécurité.

### 2.4 Liner — risque de distribution

Le dossier `desktop/liner/` contient sa propre licence à
`desktop/liner/LICENSE` : **Liner Source-Available & Non-Commercial
Contribution License 1.1**. Elle autorise l'usage personnel et l'évaluation,
mais interdit notamment la redistribution publique, les forks publics et
l'exploitation commerciale sans autorisation écrite. Elle impose aussi que
les versions modifiées fonctionnent avec les services officiels Liner.

Cette licence n'est **pas** l'AGPL-3.0-only et n'est pas compatible avec la
distribution de DowFlow tel quel sous AGPL. La présence du code Liner dans le
dépôt et le build local ne vaut pas autorisation de le redistribuer. Une
autorisation écrite du titulaire des droits, un accord de licence distinct ou
le remplacement du shell sont nécessaires avant toute publication. Ce point
n'est pas résolu par la licence AGPL de DowFlow.

**Décision du 2 décembre 2026 :** aucune autorisation écrite n'est présente au
registre `docs/THIRD_PARTY_PERMISSIONS.md`. La distribution publique de
l'édition Music (installateur `DowFlow-Music-Setup.exe` et portée `all` qui
l'embarque) est **suspendue**. `desktop/liner` n'est pas supprimé : il reste
utilisé localement pour le développement personnel, ce que la clause 2(b)
autorise. Une demande écrite doit être envoyée à `dev@tryliner.fun` ; à défaut,
le shell sera remplacé par une implémentation compatible. Détail, coût et
alternatives : `docs/merge/BLOCKERS_RESOLUTION_REPORT.md` §2.

## 3. Composants DowFlow concernés

| Composant | Fichier | Licence | Rôle |
|---|---|---|---|
| Unified Search | `dowflow_extension/core/unified.py` | AGPL-3.0-only | Recherche parallèle |
| Smart Ranking | `dowflow_extension/core/ranking.py` | AGPL-3.0-only | Classement |
| Reliability | `dowflow_extension/core/reliability.py` | AGPL-3.0-only | Statistiques |
| Delivery | `dowflow_extension/delivery/` | AGPL-3.0-only | Lecture et proxy |
| Engine Registry | `dowflow_extension/engines/registry.py` | AGPL-3.0-only | Moteurs |
| ServiceManager | `dowflow_extension/service_manager.py` | AGPL-3.0-only | Processus |
| Electron Liner | `desktop/liner/` | **Liner Source-Available License 1.1** (non-commercial, no public redistribution) | Shell desktop — **non compatible avec une distribution AGPL sans autorisation écrite** |
| UI Flask | `app.py`, `templates/` | AGPL-3.0-only | Interface |

## 4. Dépendances et lockfiles

| Écosystème | Fichier | Statut |
|---|---|---|
| Rust MediaFusion | `backend/Cargo.lock` | Présent, 681 paquets |
| Frontend MediaFusion | `clients/frontend/pnpm-lock.yaml` | Présent |
| DMM | `package-lock.json` | Présent |
| Worker Rust DowFlow | `tools/mediafusion_worker/Cargo.lock` | Présent ; `rusqlite` 0.32 (MIT) ajouté en A4 |
| Worker Rust DowFlow | `tools/mediafusion_worker/Cargo.lock` | `mainline` 7 (MIT), `futures` 0.3 (MIT/Apache-2.0), `sha1` 0.11 (MIT/Apache-2.0) ajoutés en A5 |
| Enhanced | `package-lock.json` | Présent |
| DowFlow Python | `requirements.txt` | **Non verrouillé** (plages de versions) |
| DowFlow Electron | `desktop/liner/pnpm-lock.yaml` | À vérifier lors de la consolidation |

### Recommandation

- Ajouter un lockfile Python (`uv.lock`, `poetry.lock` ou `pip-tools`) avant la distribution.
- Figer les versions des binaires Rust et des ressources téléchargées.
- Générer un SBOM par release.

## 5. Journal des modifications

| Date | Composant | Fichier | Modification | Auteur |
|---|---|---|---|---|
| 2026-12-02 | DMM | `dowflow_extension/sources/` | Adaptation Python de parsing/providers ; notice AGPL | Audit |
| 2026-12-02 | MediaFusion | `services/mediafusion/` | Sidecar d'image upstream ; texte MIT ajouté | Audit |
| 2026-12-02 | Liner | `desktop/liner/LICENSE` | Licence existante auditée ; redistribution bloquée sans autorisation | Audit |
| 2026-12-03 | DMM Hashlist | `dowflow_extension/sources/lzstring.py`, `hashlists.py`, worker Rust | Implémentation indépendante du format ; aucun code DMM copié ; `rusqlite` MIT ajouté | Audit |
| 2026-12-03 | MediaFusion A5 | `tools/mediafusion_worker/src/metadata.rs`, `protocol.rs`, `dowflow_extension/sources/` | Adaptation BEP-3/BEP-9/BEP-10 indépendante ; fichiers `.torrent`, sélection et persistance ; `mainline`/`futures`/`sha1` ajoutés | Audit |

## 6. Origine des composants prévus

| Composant DowFlow | Origine prévue | Mode |
|---|---|---|
| `engines/mediafusion/` | MediaFusion (contrat Stremio) | Adaptateur |
| `services/mediafusion/` | MediaFusion (binaires) | Natif |
| `sources/` | DMM (comportement et modules) | Réutilisation / adaptation |
| `desktop/electron/plugins/` | Enhanced (concept) | Réécriture sécurisée |
| `desktop/renderer/themes/` | Enhanced (concept) | Adaptation |
| Discord RPC | Enhanced | Adaptation |
| Shell desktop | DowFlow Liner | Existant |

## 7. Notices à inclure dans la distribution

- [x] Texte MIT de MediaFusion (`third_party/licenses/MediaFusion-MIT.txt`).
- [ ] Texte MIT de Stremio Enhanced (aucun code Enhanced copié à ce stade).
- [x] Texte AGPL-3.0 de DowFlow (`LICENSE`).
- [x] Notice DMM et source correspondante (`dowflow_extension/sources/NOTICE`).
- [ ] Licence Liner clarifiée ou autorisation écrite obtenue.
- [ ] Notices des dépendances Rust, npm et Python.
- [ ] Liste des modifications des composants tiers.
- [ ] Source correspondante si AGPL.

## 8. Procédure de mise à jour

1. Choisir un commit SHA, jamais une branche mobile.
2. Mettre à jour ce fichier avant le code.
3. Vérifier la licence du nouveau commit.
4. Compiler et tester le composant isolément.
5. Documenter les modifications.
6. Mettre à jour le SBOM.
7. Rejouer les tests d'intégration DowFlow.

## 9. Commandes de vérification

```bash
# MediaFusion
cd backend
SQLX_OFFLINE=true cargo check --bin mediafusion-api --bin mediafusion-worker

# Enhanced
node node_modules/typescript/bin/tsc

# DMM
npm ci
npm run test:unit
```

Les résultats détaillés et les limites sont dans `docs/merge/REPOSITORY_AUDIT.md` et `docs/merge/IMPLEMENTATION_ROADMAP.md`.

## 10. Contacts et sources

- MediaFusion : `https://github.com/mhdzumair/MediaFusion`
- DMM : `https://github.com/debridmediamanager/debrid-media-manager`
- Stremio Enhanced : `https://github.com/REVENGE977/stremio-enhanced`
- DowFlow : `https://github.com/diego1505-Art/DowFlow`

Les textes de licence complets doivent être conservés dans `third_party/licenses/` lors de la première intégration.
