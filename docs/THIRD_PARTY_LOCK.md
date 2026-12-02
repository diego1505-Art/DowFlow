# Third-Party Lock — DowFlow Beta

> Fichier de verrouillage des composants tiers utilisés ou étudiés pour DowFlow Beta.  
> Dernière mise à jour : 2 décembre 2026.  
> Aucun composant tiers n'a été copié dans DowFlow à ce stade.

## 1. Référence DowFlow

| Champ | Valeur |
|---|---|
| Dépôt | `https://github.com/diego1505-Art/DowFlow.git` |
| Commit de référence | `f6af287d4f85fe6ee501502c6c54238f774aebae` |
| Date | 2026-12-02 |
| Licence | AGPL-3.0-only |
| État | Audit uniquement, aucun code de fusion |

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

**Obligations :** conserver le texte MIT et le copyright dans les notices de distribution. Documenter toute modification des fichiers source.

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
| Tests réalisés | 10 tests Source Manager, providers simulés, API et persistance ; suite complète 255 passés |
| Tests non réalisés | Appels réels aux comptes Debrid, MySQL DMM, addons Cast, runtime Next.js |

**Obligations :** DowFlow est AGPL-3.0-only depuis le 2 décembre 2026. La copie ou l'adaptation de DMM est compatible ; conserver les notices, fournir le source et respecter la clause réseau. Le code adapté est documenté dans `docs/merge/DMM_SOURCE_MANAGER.md` et `dowflow_extension/sources/NOTICE`. Voir aussi `docs/merge/LICENSE_COMPATIBILITY.md`.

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
| Modifications DowFlow | Aucune |
| Tests réalisés | `tsc` : succès, 0 erreur |
| Tests non réalisés | Runtime Electron, plugins, thèmes, streaming |

**Obligations :** conserver le texte MIT et le copyright. Ne pas reprendre le modèle d'exécution des plugins sans réécriture de sécurité.

## 3. Composants DowFlow concernés

| Composant | Fichier | Licence | Rôle |
|---|---|---|---|
| Unified Search | `dowflow_extension/core/unified.py` | AGPL-3.0-only | Recherche parallèle |
| Smart Ranking | `dowflow_extension/core/ranking.py` | AGPL-3.0-only | Classement |
| Reliability | `dowflow_extension/core/reliability.py` | AGPL-3.0-only | Statistiques |
| Delivery | `dowflow_extension/delivery/` | AGPL-3.0-only | Lecture et proxy |
| Engine Registry | `dowflow_extension/engines/registry.py` | AGPL-3.0-only | Moteurs |
| ServiceManager | `dowflow_extension/service_manager.py` | AGPL-3.0-only | Processus |
| Electron Liner | `desktop/liner/` | AGPL-3.0-only | Shell desktop |
| UI Flask | `app.py`, `templates/` | AGPL-3.0-only | Interface |

## 4. Dépendances et lockfiles

| Écosystème | Fichier | Statut |
|---|---|---|
| Rust MediaFusion | `backend/Cargo.lock` | Présent, 681 paquets |
| Frontend MediaFusion | `clients/frontend/pnpm-lock.yaml` | Présent |
| DMM | `package-lock.json` | Présent |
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
| 2026-12-02 | — | — | Aucune copie de code tiers | Audit |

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

- [ ] Texte MIT de MediaFusion.
- [ ] Texte MIT de Stremio Enhanced.
- [ ] Texte AGPL-3.0 de DowFlow.
- [ ] Texte AGPL-3.0 si DMM est distribué.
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
