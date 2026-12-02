# Matrice de réutilisation du code

> Statut : audit terminé, **MediaFusion, Electron et Source Manager DMM
> intégrés ou commencés**. Les colonnes « Phase » indiquent l'ordre recommandé.

## Légende

| Mode | Signification |
|---|---|
| **Natif** | Binaire ou service repris tel quel, avec sa licence |
| **Adapter** | Interface ou couche fine écrite pour DowFlow |
| **Porter** | Réécriture ciblée dans la stack DowFlow |
| **Référence** | Comportement étudié, code non copié |
| **Rejeter** | Ne pas réutiliser |

## 1. MediaFusion

| Composant | Chemin source | Licence | Mode | Destination DowFlow | Phase | Statut |
|---|---|---|---|---|---|---|
| API Rust | `backend/src/main.rs`, `routes/` | MIT | **Natif** | `services/mediafusion/` | 3 | **Image 6.2.0 intégrée** |
| Worker Rust | `backend/src/bin/worker.rs`, `jobs/` | MIT | **Natif** | `services/mediafusion/` | 3 | **Image 6.2.0 intégrée** |
| Scrapers | `backend/src/scrapers/` | MIT | **Natif via API** | Aucun portage | 3 | **Via sidecar** |
| Parseurs / filtres / tri | `backend/src/parser/` | MIT | **Natif via API** | Aucun portage | 3 | **Via sidecar** |
| Providers torrent/usenet | `backend/src/providers/` | MIT | **Natif via API** | Aucun portage | 3 | **Via sidecar** |
| Schéma PostgreSQL | `backend/migrations/` | MIT | **Natif** | Base dédiée | 3 | **Compose préparé** |
| Cache Redis | `backend/src/cache/` | MIT | **Natif** | Redis dédié | 3 | **Compose préparé** |
| Manifest / catalog / meta / stream | `backend/src/routes/` | MIT | **Adapter** | `dowflow_extension/engines/adapters.py` | 3 | **Écrit et testé** |
| Frontend React | `clients/frontend/` | MIT | **Rejeter au lot 1** | Interface autonome | 6 | Audité |
| Routes admin | `backend/src/routes/admin*.rs` | MIT | **Rejeter de l'exposition réseau** | Loopback only | 3 | Audité |

### Contrat d'adaptateur

```python
class SearchEngine:
    async def search(self, media, profile): ...
    async def health(self): ...
    async def configure(self, config): ...
```

L'adaptateur MediaFusion doit produire des flux compatibles avec le modèle DowFlow existant, sans coupier les credentials ni le cache.

## 2. Debrid Media Manager

| Composant | Chemin source | Licence | Mode | Destination DowFlow | Phase | Statut |
|---|---|---|---|---|---|---|
| Client Real-Debrid | `src/services/realDebrid.ts` | AGPL | **Réutiliser / adapter** | `dowflow_extension/sources/providers.py` | 4 | Intégré, test simulé |
| Client AllDebrid | `src/services/allDebrid.ts` | AGPL | **Réutiliser / adapter** | `dowflow_extension/sources/providers.py` | 4 | Intégré, test simulé |
| Client TorBox | `src/services/torbox.ts` | AGPL | **Réutiliser / adapter** | `dowflow_extension/sources/providers.py` | 4 | Intégré, test simulé |
| Client Premiumize | `src/services/premiumize.ts` | AGPL | **Réutiliser / adapter** | Non intégré | 4 | Audité |
| Modèle `Available` | `prisma/schema.prisma` | AGPL | **Réutiliser / adapter** | `dowflow_extension/sources/store.py` | 4 | Adapté (schéma simplifié) |
| Modèle `AvailableFile` | `prisma/schema.prisma` | AGPL | **Réutiliser / adapter** | `source_files` SQLite | 4 | Adapté (schéma simplifié) |
| Règle anti-doublon | `@@unique([imdbId, userId, hash])` | AGPL | **Réutiliser / adapter** | `sources.infohash UNIQUE` | 4 | Intégré et testé |
| Import `.torrent` | `src/utils/extractHashes.ts` / upload DMM | AGPL | **Adapter** | `sources/torrents.py` (`parse_torrent_bytes`) | 4 | **Infohash v1 exact, testé ; pas d'upload binaire au provider** |
| Recherche de fichiers | repository DMM | AGPL | **Adapter** | `sources/store.py` | 4 | **Chemins de fichiers inclus dans la recherche** |
| Logique `addMagnet` | `src/services/realDebrid.ts` | AGPL | **Réutiliser / adapter** | `manager.py` + `torrents.py` | 4 | Intégré, test simulé |
| Repository Prisma | `src/services/repository.ts` | AGPL | **Adapter ciblé** | Requêtes SQLite DowFlow | 4 | Intégré |
| Addons Cast | `src/pages/api/stremio*/` | AGPL | **Réutiliser / adapter** | Non intégré | 5 | Audité |
| UI Next.js | `src/pages/`, `src/components/` | AGPL | **Rejeter** | UI DowFlow `/sources` | — | Audité |
| Tests Vitest | `src/**/*.test.ts` | AGPL | **Référence de cas limites** | `test/test_source_manager.py` | 4 | Référence utilisée |

État au 2 décembre 2026 : le Source Manager natif est dans
`dowflow_extension/sources/` ; il ne copie ni l'UI Next.js ni le schéma MySQL.
La notice `sources/NOTICE` conserve la provenance AGPL. Les appels réels aux
providers restent à effectuer.

### Décision de licence

DowFlow est AGPL-3.0-only depuis le 2 décembre 2026. La réutilisation du code DMM est autorisée, avec conservation des notices, du source et des modifications. Voir `LICENSE_COMPATIBILITY.md`.

## 3. Stremio Enhanced

| Composant | Chemin source | Licence | Mode | Destination DowFlow | Phase | Statut |
|---|---|---|---|---|---|---|
| Cycle de vie Electron | `src/main.ts` | MIT | **Référence** | `desktop/liner` existant | 2 | Existant conservé |
| Gestion de fenêtres | `src/main.ts` | MIT | **Référence** | `desktop/liner/electron` | 2 | Étendu : always-on-top |
| Preload / IPC | `src/preload/` | MIT | **Rejeter le modèle large** | Preload Liner + allowlist | 2 | Allowlist conservée, canal ajouté |
| Plugins | `src/preload/ui/mod/modController.ts` | MIT | **Rejeter l'exécution** | `desktop/electron/plugins` isolé | 5 | Audité |
| Marketplace | `src/core/ModManager.ts` | MIT | **Adapter le concept** | Registre signé | 5 | Non intégré (pas de signature) |
| Thèmes CSS | `src/preload/api/applyTheme.ts` | MIT | **Adapter avec sanitisation** | `film_ui.py` + `static/film-themes/` | 2 | **4 thèmes intégrés, injection locale testée** |
| Discord RPC | `src/core/DiscordPresence.ts` | MIT | **Adapter** | Processus principal Liner | 2 | **Déjà présent pour DowFlow Music ; pas encore relié à la vidéo** |
| Streaming Server | `src/utils/StreamingServer.ts` | MIT | **Rejeter le doublon** | ServiceManager DowFlow | — | Audité |
| Lecteurs externes | `src/controllers/externalPlayerController.ts` | MIT | **Adapter** | `dowflow_extension/external_players.py` | 2 | **VLC/MPV intégrés sans shell ; lancement réel non testé** |
| Updater | `src/core/Updater.ts` | MIT | **Référence** | `electron-updater` Liner | 2 | Audité |
| `_eval` | `src/utils/Helpers.ts` | MIT | **Rejeter** | Aucun équivalent | — | Audité |

État au 2 décembre 2026 : le shell Liner est conservé et le réglage « toujours
au premier plan » reste le socle desktop. M2 ajoute quatre thèmes Stremio
intégrés (injection CSS locale et sélecteur dans `/film`) et le lancement
VLC/MPV depuis les liens débridés, sans shell ni chemin d'exécutable fourni par
le navigateur. Aucun code Enhanced n'est copié ; les plugins, le marketplace
non signé et `_eval` restent rejetés.

## 4. DowFlow existant

| Composant | Chemin | Rôle | Décision |
|---|---|---|---|
| Unified Search | `dowflow_extension/core/unified.py` | Recherche parallèle, timeouts, cache | **Conserver**, étendre |
| Smart Ranking | `dowflow_extension/core/ranking.py` | Résolution, HDR, langues, taille, fiabilité | **Conserver**, comparer à MediaFusion |
| Reliability | `dowflow_extension/core/reliability.py` | Statistiques persistantes | **Conserver** |
| Delivery Engine | `dowflow_extension/delivery/` | Direct, HTTP, HLS, tokens signés | **Conserver** |
| Engine Registry | `dowflow_extension/engines/registry.py` | Registre des moteurs | **Étendre** |
| ServiceManager | `dowflow_extension/service_manager.py` | Ports, santé, processus | **Étendre** |
| SQLite | `dowflow.db` | Téléchargements, stratégies, méta | **Conserver**, migrations additives |
| Fiabilité SQLite | `dowflow-reliability.db` | Statistiques | **Conserver** |
| Bibliothèque | `film-library.json` | Bibliothèque Stremio | **Conserver** |
| Electron Liner | `desktop/liner/` | Shell desktop sécurisé | **Consolider** |
| UI Flask | `app.py`, `templates/`, `static/` | Interface actuelle | **Conserver au lot 1** |

## 5. Composants à ne pas fusionner

| Composant | Raison |
|---|---|
| Modèle de plugins Enhanced | Exécution arbitraire dans une page distante privilégiée |
| Double Streaming Server | Conflit de processus et de ports |
| Schéma Prisma complet DMM | 100+ modèles, MySQL, dépendances produit |
| Routes admin MediaFusion exposées | Surface d'attaque inutile en local |
| UI Next.js DMM | Stack et couplage |
| Ancien serveur Python MediaFusion | Remplacé par Rust, ne plus réintroduire |

## 6. Ordre de fusion recommandé

1. **MediaFusion** : sidecar + adaptateur, sans toucher au cœur.
2. **Electron** : consolidation Liner, fenêtre principale et services.
3. **Sources** : modèles et providers, décision AGPL prise.
4. **Plugins/thèmes** : hôte isolé, Marketplace, RPC.
5. **UI** : migration progressive des écrans, sans big-bang.

## 7. Règle de traçabilité

Chaque composant repris doit avoir une entrée dans `docs/THIRD_PARTY_LOCK.md` avec :

- URL et SHA ;
- licence ;
- version ;
- fichiers modifiés ;
- dépendances ajoutées ;
- origine du composant ;
- test de non-régression associé.

Un composant sans entrée de verrouillage ne doit pas être distribué.
