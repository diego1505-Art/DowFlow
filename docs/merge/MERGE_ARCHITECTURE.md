# Architecture de fusion DowFlow Beta

## 1. Objectif

Fusionner les fonctions réelles de MediaFusion, DMM et Enhanced dans DowFlow, sans créer un assemblage impossible à maintenir. La priorité est :

1. préserver les données et les fonctions DowFlow déjà validées ;
2. réutiliser les composants lorsqu'ils sont meilleurs ;
3. garder des frontières techniques explicites ;
4. permettre un fonctionnement dégradé si un moteur est absent ;
5. ne pas exposer les secrets ni les processus au renderer.

## 2. Décisions d'architecture

| ID | Décision | Raison |
|---|---|---|
| ADR-01 | MediaFusion est un **sidecar natif**, pas un portage Python | Rust + PostgreSQL + Redis déjà intégrés |
| ADR-02 | Le shell desktop est **Liner consolidé**, pas Enhanced | Sécurité, tests, base existante |
| ADR-03 | Un seul **ServiceManager**, en Python | Éviter deux superviseurs concurrents |
| ADR-04 | Un seul **Streaming Server**, sur 11470 | Éviter les doublons de processus |
| ADR-05 | DMM est **compatible** ; DowFlow est AGPL-3.0-only | AGPL compatible |
| ADR-06 | Les stores restent séparés | SQLite, PostgreSQL, MySQL ont des rôles différents |
| ADR-07 | Le renderer ne reçoit **aucun secret** | Sécurité Electron |
| ADR-08 | Les plugins sont **hors du renderer privilégié** | Isolation |

## 3. Vue cible

```text
DowFlow Desktop — Electron
  Main process
    ├── fenêtre principale
    ├── menus / raccourcis / deep links
    ├── cycle de vie du backend
    ├── mises à jour
    ├── Discord RPC
    └── hôte de plugins isolé
  Preload minimal
  Renderer local
        │
        │ HTTP loopback + IPC allowlist
        ▼
DowFlow Core — Python
  Flask 5001
  Addon FastAPI 8090
  ServiceManager
  UnifiedSearch / SmartRanking
  Delivery
  Sources
        │
        ├── MediaFusion API 8010 + worker
        │     ├── PostgreSQL
        │     └── Redis
        ├── Streaming Server 11470
        ├── Comet 8000
        ├── WAStream 7000
        ├── LooStream 7002
        └── Keyless 7010
```

## 4. Arborescence cible

```text
DowFlow/
├── desktop/
│   ├── liner/                    # base existante, mode musique conservé
│   ├── electron/
│   │   ├── main.ts
│   │   ├── preload.ts
│   │   ├── ipc/
│   │   ├── services/
│   │   ├── plugins/
│   │   ├── themes/
│   │   └── updater/
│   └── renderer/
│       ├── app/
│       ├── pages/
│       ├── components/
│       └── themes/
├── dowflow_extension/
│   ├── app.py
│   ├── core/
│   ├── engines/
│   │   ├── mediafusion/
│   │   │   ├── adapter.py
│   │   │   ├── client.py
│   │   │   ├── models.py
│   │   │   ├── normalizer.py
│   │   │   ├── health.py
│   │   │   └── config.py
│   │   └── ...
│   ├── sources/
│   │   ├── models.py
│   │   ├── manager.py
│   │   ├── identity.py
│   │   ├── matching.py
│   │   ├── deduplication.py
│   │   ├── collections.py
│   │   ├── imports.py
│   │   ├── providers/
│   │   └── ...
│   ├── delivery/
│   ├── plugins/
│   └── service_manager.py
├── services/
│   ├── mediafusion/
│   └── streaming-server/
├── data/
│   ├── databases/
│   ├── libraries/
│   ├── plugins/
│   ├── themes/
│   └── config/
├── third_party/
│   ├── notices/
│   └── licenses/
└── docs/
    ├── merge/
    └── THIRD_PARTY_LOCK.md
```

`desktop/liner` reste la base de travail tant que la migration n'est pas validée. `desktop/electron` est la cible, pas un dossier à remplir immédiatement.

## 5. Contrats

### 5.1 Moteur de recherche

DowFlow possède déjà `StremioEngine` et `ENGINE_CLASSES`. MediaFusion doit être ajouté comme un moteur Stremio de plus :

```python
class MediaFusionEngine(StremioEngine):
    engine_id = "mediafusion"
    label = "MediaFusion"

    @property
    def configured(self) -> bool:
        return bool(self.base_url)
```

Le contrat existant est conservé :

```python
async def search(media_type: str, item_id: str) -> list[dict]
async def health(force: bool = False) -> dict
def supports(media_type: str) -> bool
```

Avantages :

- pas de nouveau protocole ;
- bénéficie du cache, du ranking et de la fiabilité DowFlow ;
- peut être désactivé sans casser les autres moteurs ;
- pas de portage des scrapers.

### 5.2 Sources Debrid

Nouveau contrat, indépendant des moteurs :

```python
class SourceProvider(Protocol):
    provider_id: str

    async def verify(self) -> AccountStatus: ...
    async def add(self, release: Release) -> Source: ...
    async def remove(self, source: Source) -> None: ...
    async def list(self) -> list[Source]: ...
    async def resolve(self, source: Source) -> PlaybackLink: ...
```

Règles :

- un provider ne connaît ni Stremio ni l'UI ;
- les credentials sont fournis par un `CredentialStore`, jamais par le renderer ;
- les erreurs fournisseur sont normalisées ;
- les rate limits sont par compte, pas globaux ;
- les opérations sont idempotentes par infohash.

### 5.3 Delivery

Le Delivery Engine existant reste l'unique point de sortie :

- tokens signés ;
- allowlist de destinations ;
- proxy HTTP/HLS ;
- limites de taille et de débit ;
- aucune URL brute acceptée du client.

Les sources Debrid produisent un `PlaybackLink`, puis le Delivery Engine décide du mode.

### 5.4 Plugins

```ts
interface PluginManifest {
  id: string;
  name: string;
  version: string;
  entry: string;
  permissions: PluginPermission[];
  signature?: string;
}
```

Permissions initiales :

- `ui.notify` ;
- `library.read` ;
- `player.control` ;
- `downloads.enqueue`.

Aucune permission `fs`, `process`, `shell` ou `network.any` au premier lot.

## 6. Processus et ports

| Processus | Port | Propriétaire | Démarrage |
|---|---:|---|---|
| Electron main | — | Desktop | Toujours |
| DowFlow Flask | 5001 | Python | Toujours |
| DowFlow addon | 8090 | Python | Toujours |
| Streaming Server | 11470 | Python | Profil streaming |
| Comet | 8000 | Python | Profil streaming |
| MediaFusion API | **8010** | Python ServiceManager | Profil complet |
| MediaFusion worker | — | Python ServiceManager | Profil complet |
| WAStream | 7000 | Python | Optionnel |
| LooStream | 7002 | Node | Optionnel |
| Keyless | 7010 | Python | Optionnel |
| DMM | 3000 | Sidecar séparé | Optionnel |

### Règle de possession

- Electron ne lance qu'un processus : le backend Python.
- Le backend lance et arrête les sidecars.
- Un sidecar ne lance jamais un autre sidecar.
- Aucun service ne tue un processus qu'il n'a pas créé.

## 7. Propriété des données

| Donnée | Propriétaire | Accès |
|---|---|---|
| Téléchargements, stratégies | DowFlow SQLite | Backend uniquement |
| Fiabilité | DowFlow SQLite | Backend uniquement |
| Bibliothèque Stremio | `film-library.json` | Backend + API |
| Sources Debrid | DowFlow (à créer) | Backend uniquement |
| Index MediaFusion | PostgreSQL | MediaFusion uniquement |
| Cache MediaFusion | Redis | MediaFusion uniquement |
| DMM | MySQL | DMM uniquement |
| Secrets | CredentialStore | Backend, jamais renderer |

## 8. Sécurité

### Electron

- `nodeIntegration:false`
- `contextIsolation:true`
- `sandbox:true` pour la fenêtre principale
- `webSecurity:true`
- preload minimal
- validation de l'émetteur IPC
- navigation confinée à l'origine locale
- ouverture externe contrôlée

### Backend

- écoute loopback uniquement ;
- CORS restrictif ;
- tokens signés pour le delivery ;
- credentials chiffrés ;
- logs sans secrets ;
- validation des entrées ;
- limites de taille et de concurrence.

### Plugins

- processus séparé ;
- permissions déclaratives ;
- pas d'accès Node ;
- pas de réseau arbitraire ;
- signature/hash ;
- désactivation et kill switch.

## 9. Modes dégradés

| Panne | Comportement attendu |
|---|---|
| MediaFusion arrêté | Les autres moteurs répondent ; statut `degraded` |
| Redis arrêté | MediaFusion peut échouer ; DowFlow continue |
| DMM désactivé | Recherche et lecture fonctionnent |
| Streaming Server arrêté | Lecture directe/proxy si possible, sinon erreur claire |
| Plugin crash | Fenêtre principale intacte |
| Internet coupé | Bibliothèque locale, downloads et configuration restent accessibles |
| Base SQLite verrouillée | Erreur explicite, pas de corruption |

## 10. Séquence de migration

1. Sauvegarde et gel.
2. Shell Electron principal.
3. MediaFusion sidecar + adaptateur.
4. Sources Debrid et décision de licence.
5. Plugins et thèmes.
6. Packaging et performance.
7. Validation utilisateur et distribution.

Aucun lot ne doit commencer si le précédent n'a pas ses critères d'acceptation.

## 11. Ce qui ne change pas au premier lot

- `dowflow_extension/core/` ;
- `dowflow_extension/delivery/` ;
- `dowflow.db` et `dowflow-reliability.db` ;
- `film-library.json` ;
- le lanceur Flask ;
- les ports des moteurs existants.

## 12. Critères d'acceptation de l'architecture

- [ ] MediaFusion est un moteur optionnel, sans impact sur les autres.
- [ ] Le shell Electron n'accorde aucun accès Node au renderer.
- [ ] Un seul Streaming Server peut tourner.
- [ ] Les données utilisateur sont dans un dossier stable.
- [ ] DMM est utilisé conformément à l'AGPL-3.0-only.
- [ ] Un plugin ne peut pas lire les secrets.
- [ ] Un service arrêté ne bloque pas les autres.
- [ ] Le retour arrière est documenté et testé.
