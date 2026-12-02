# Migration et consolidation Electron

## 1. Correction du point de départ

Le plan initial supposait une application **DowFlow Flask + PyWebView**. L'audit montre une situation différente :

- le cœur DowFlow est bien un serveur **Flask** sur `127.0.0.1:5001` ;
- `pywebview` figure dans `requirements.txt`, mais aucun usage applicatif n'a été trouvé dans le code Python (hors paquets installés) ;
- DowFlow possède déjà un client **Electron** dans `desktop/liner` :
  - Electron `^44.9.3` ;
  - React 19, Vite 8 ;
  - 910 fichiers suivis, 173 tests ;
  - `nodeIntegration: false` ;
  - `contextIsolation: true` ;
  - `webSecurity: true` ;
  - preload `contextBridge` ;
  - garde IPC `isTrustedSender` / `confineToApp` ;
  - `electron-updater`, deep links, état de fenêtre, gestion de l'arrêt ;
  - lancement du backend Python via `--server` et arrêt à la fermeture.

La migration n'est donc pas « PyWebView → Electron ». C'est la **consolidation de Liner en shell desktop DowFlow**, avec ajout des fonctions utiles d'Enhanced.

## 2. Principe directeur

Un seul propriétaire par responsabilité :

| Responsabilité | Propriétaire |
|---|---|
| Fenêtre, menus, raccourcis, deep links | Electron |
| Démarrage/arrêt du backend Python | Electron (un seul processus) |
| Démarrage/arrêt des moteurs et sidecars | `dowflow_extension/service_manager.py` |
| Streaming Server | ServiceManager DowFlow |
| Recherche unifiée, ranking, delivery | Backend Python |
| Plugins et thèmes | Hôte isolé Electron, via API contrôlée |
| Données utilisateur | Backend, jamais le renderer |

Electron ne doit pas devenir un second gestionnaire de services. Il lance le backend ; le backend gère les sidecars et expose leur état.

## 3. Architecture cible

```text
┌─────────────────────────────────────────────────────────────┐
│ DowFlow Desktop (Electron)                                  │
│                                                             │
│  Main process                                               │
│   ├── fenêtre principale                                    │
│   ├── menus / raccourcis / deep links                       │
│   ├── cycle de vie du backend Python                        │
│   ├── mises à jour                                          │
│   ├── Discord RPC                                           │
│   └── hôte de plugins isolé                                 │
│                                                             │
│  Preload minimal (contextBridge, allowlist)                 │
│                                                             │
│  Renderer local (React/Vite ou UI Flask encapsulée)         │
└──────────────────────────┬──────────────────────────────────┘
                           │ HTTP loopback + IPC contrôlé
┌──────────────────────────▼──────────────────────────────────┐
│ DowFlow Core (Python)                                       │
│  Flask 5001 · addon FastAPI 8090 · ServiceManager            │
│  Unified Search · Smart Ranking · Delivery · Sources         │
└──────────────────────────┬──────────────────────────────────┘
                           │
        ┌──────────────────┼──────────────────┐
        ▼                  ▼                  ▼
  MediaFusion 8010    Streaming 11470    Comet/WAStream/...
  PostgreSQL/Redis    (service unique)   LooStream/Keyless
```

## 4. Étapes de migration

### E0 — Gel et sauvegarde

- Tag de référence et sauvegarde du dossier de données.
- Inventaire des processus et ports réellement utilisés.
- Conservation de `start.bat` et du lanceur Flask comme retour arrière.
- Aucune suppression de `desktop/liner` tant que le nouveau shell n'est pas validé.

### E1 — Shell principal

Objectif : une fenêtre DowFlow Desktop qui affiche l'interface existante sans régression.

- Extraire le socle de `desktop/liner` vers `desktop/electron` (ou renommer le dossier avec un mode « music » conservé).
- Le processus principal démarre le backend avec `--server` et attend `/api/status` (`service === "DowFlow"`, `ready === true`).
- La fenêtre charge l'UI locale sur `127.0.0.1:5001`, avec `nodeIntegration:false`, `contextIsolation:true`, `webSecurity:true`.
- Le preload n'expose que les actions réellement nécessaires.
- Conserver le mode musique Liner comme fenêtre ou route distincte pour ne pas casser l'existant.

### E2 — Intégration native

- Menu natif, raccourcis, tray, deep links.
- État de fenêtre, plein écran, multi-écrans.
- Mise à jour avec `electron-updater`.
- Ouverture des liens externes dans le navigateur, jamais dans la fenêtre privilégiée.
- Nettoyage garanti des processus enfant à la fermeture.

### E3 — Plugins et thèmes

- Hôte de plugins séparé (utility process ou fenêtre dédiée) avec `sandbox:true`.
- Manifeste obligatoire : `id`, `name`, `version`, `permissions`, `entry`, `signature`.
- Permissions explicites : `ui.notify`, `library.read`, `player.control`, etc.
- Aucun accès direct à `fs`, `child_process`, `shell` ou aux secrets.
- Thèmes CSS sanitisés, sans `@import` distant ni `url()` non autorisé.
- Marketplace avec hash/signature et liste blanche.

### E4 — Packaging

- `electron-builder` pour le client.
- `PyInstaller` pour le backend Python.
- Binaires Rust MediaFusion compilés et signés séparément.
- `Inno Setup` pour l'installateur Windows unifié.
- Données utilisateur dans `%LOCALAPPDATA%\DowFlow\data`, jamais dans `app.asar` ni dans le dossier d'installation.
- Signature de code et vérification des mises à jour.

## 5. Sécurité Electron

### Réglages obligatoires pour la fenêtre principale

```ts
webPreferences: {
  preload: path.join(__dirname, "preload.cjs"),
  nodeIntegration: false,
  contextIsolation: true,
  sandbox: true,
  webSecurity: true,
}
```

Le shell Liner actuel utilise `sandbox:false` pour ses fonctions natives (libmpv, YouTube). La fenêtre DowFlow principale doit être plus stricte ; les fonctions qui exigent des privilèges restent dans le processus principal ou un processus dédié.

### Règles IPC

- Valider l'émetteur (`event.senderFrame.url`) avant tout traitement.
- Allowlist de canaux, pas de canal générique `execute`.
- Valider les types et les chemins.
- Interdire les URLs arbitraires dans `shell.openExternal`.
- Ne jamais transmettre un token, un cookie ou un secret au renderer.
- Bloquer la navigation hors origine locale et les nouvelles fenêtres.

### Renderer

- Contenu local uniquement ; pas de `web.stremio.com` privilégié.
- CSP stricte.
- Pas de `eval`, `innerHTML` de contenu non fiable, ni de scripts distants.
- Isolation des plugins dans un contexte sans accès Node.

### État du shell Liner (2 décembre 2026)

Le shell existant `desktop/liner` est conservé comme base, sans migration
big-bang. Le premier apport desktop est le réglage **« Toujours au premier
plan »** :

- canal `window:get-always-on-top` / `window:set-always-on-top` enregistré
  avec `handleTrusted` (validation de l'émetteur) ;
- méthodes typées `getAlwaysOnTop` / `setAlwaysOnTop` dans le preload, sans
  accès Node générique ;
- interrupteur dans l'onglet Apparence, avec retour à l'état précédent si
  l'appel IPC échoue ;
- traductions EN/FR.

Les réglages de sécurité existants sont inchangés : `nodeIntegration: false`,
`contextIsolation: true`, `webSecurity: true`. Le shell conserve `sandbox:
false` pour ses intégrations natives existantes ; ce point reste à traiter dans
la migration E1, il n'est pas présenté comme résolu.

Aucun plugin Enhanced, aucun `eval` et aucune page distante privilégiée ne sont
repris. Le test Python `test_electron_shell.py` vérifie les drapeaux de sécurité
et l'exposition du nouveau canal ; la suite Liner vérifie le garde IPC.

Validation exécutée le 2 décembre 2026 :

- `tsc -b` : succès ;
- `vite build` (renderer, main, preload) : succès ;
- Vitest : **1 063 tests passés, 1 ignoré / 1 064**. Le test
  `electron/local-tracks/library.test.ts` qui crée un lien symbolique est
  maintenant ignoré explicitement sous Windows quand le système refuse
  (`EPERM`) ; il n'est pas supprimé et s'exécute sur Linux/CI ou avec le mode
  développeur. Diagnostic : `docs/merge/BLOCKERS_RESOLUTION_REPORT.md` §5.1 ;
- lancement interactif d'Electron : **effectué** le 2 décembre 2026 avec
  `electron.exe . --remote-debugging-port=9223`. La fenêtre « DowFlow Music »
  s'est ouverte ; `window.linerElectron.getAlwaysOnTop()` et
  `setAlwaysOnTop()` ont répondu, et l'interrupteur de l'onglet Apparence a
  bien changé la valeur. Une seule alerte console CSP préexistante, aucune
  erreur renderer. Détail et limites dans le rapport de validation.

### Comparaison avec Enhanced

| Mesure | Enhanced | Cible DowFlow |
|---|---|---|
| `nodeIntegration` | `true` | `false` |
| `webSecurity` | `false` | `true` |
| Page chargée | distante | locale |
| Plugins | injection `<script>` + eval | hôte isolé + permissions |
| `sandbox` | non déclaré | `true` pour la fenêtre principale |
| IPC | préload large | allowlist + validation d'émetteur |

## 6. Gestion des services

Le `ServiceManager` Python reste l'autorité. Chaque service doit avoir :

- un identifiant ;
- un chemin d'exécutable ;
- des arguments et un environnement ;
- un port ;
- une sonde de santé ;
- une politique de redémarrage ;
- un délai maximal de démarrage ;
- une procédure d'arrêt propre.

### Profils

| Profil | Services |
|---|---|
| Léger | DowFlow Core, Streaming Server |
| Streaming | Core, Streaming, moteurs activés |
| Complet | Core, Streaming, MediaFusion, Source Manager |
| Maintenance | Bases, migrations, diagnostics |

Avec 16 Go de RAM, aucun profil ne doit lancer PostgreSQL, Redis, MySQL, MediaFusion et Electron par défaut. Le démarrage à la demande est la règle.

### Ports

| Service | Port cible |
|---|---|
| DowFlow Core | 5001 |
| Stremio Web | 8080 |
| Streaming Server | 11470 |
| Addon DowFlow | 8090 |
| Comet | 8000 |
| MediaFusion | **8010** (8000 est pris) |
| WAStream | 7000 |
| LooStream | 7002 |
| Keyless | 7010 |
| DMM (optionnel) | 3000 |

## 7. Critères d'acceptation

- [ ] La fenêtre s'ouvre même si un moteur optionnel est arrêté.
- [ ] Le backend démarre et s'arrête avec l'application, sans processus orphelin.
- [ ] Aucun accès Node depuis le renderer principal.
- [ ] Un plugin ne peut pas lire un fichier hors de son bac à sable.
- [ ] Un plugin qui plante ne ferme pas la fenêtre principale.
- [ ] Les liens externes s'ouvrent dans le navigateur.
- [ ] Les données utilisateur survivent à une désinstallation/réinstallation.
- [ ] Le mode musique existant reste fonctionnel.
- [ ] La mise à jour conserve `%LOCALAPPDATA%\DowFlow\data`.

## 8. Retour arrière

Le lanceur Flask et `start.bat` restent disponibles pendant toute la phase E1–E3. Si le shell Electron échoue :

1. fermer Electron ;
2. vérifier qu'aucun backend orphelin ne tourne ;
3. relancer `start.bat` ;
4. restaurer la sauvegarde de données si une migration a été tentée.

Aucune donnée ne doit être migrée avant que E1 et E2 soient validés.
