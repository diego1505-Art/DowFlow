# Roadmap d'implémentation — DowFlow Beta

## 1. État de départ

| Élément | État au 2 décembre 2026 |
|---|---|
| DowFlow de référence | `f6af287`, puis 269 tests passés après MediaFusion, Source Manager et validation |
| Audit des trois dépôts | Réalisé |
| MediaFusion | `cargo check` API + worker : **succès** (10 min 37 s) |
| Enhanced | TypeScript : **succès, 0 erreur** |
| DMM | `npm ci` : échec natif `node-datachannel` ; `npm ci --ignore-scripts` : 876 paquets ; tests Vitest non concluants |
| Runtime MediaFusion | Préparé (Compose, port 8010), non démarré (Docker/PostgreSQL/Redis absents) |
| Runtime DMM | Non testé (MySQL absent) |
| Runtime Enhanced | Non testé (libmpv natif, Stremio Web) |
| Intégration DowFlow | **MediaFusion** : moteur + sidecar ; **Electron** : shell Liner + réglage always-on-top ; **DMM** : Source Manager natif (providers simulés) |

Le Milestone 1 est un audit. Il ne produit pas de code de fusion.

## 2. Vue d'ensemble

| Milestone | Contenu | Durée indicative | Dépend de |
|---|---|---:|---|
| M0 | Sauvegarde, gel, décision de licence | 1–2 j | — |
| M1 | Audit et compilation | 3–5 j | M0 |
| M2 | Shell Electron et services | 2–3 sem. | M1 |
| M3 | MediaFusion sidecar | 2–3 sem. | M2 |
| M4 | Sources Debrid | 3–4 sem. | M0 (licence), M1 |
| M5 | Plugins, thèmes, RPC | 2–3 sem. | M2 |
| M6 | Performance, packaging, mises à jour | 2–3 sem. | M3–M5 |
| M7 | Validation et distribution | 1–2 sem. | M6 |

Les durées sont des ordres de grandeur pour une personne, pas un engagement.

## 3. M0 — Sécuriser et décider

### Tâches

- Créer un tag ou une branche de référence.
- Sauvegarder `%LOCALAPPDATA%\DowFlow\data`.
- Sauvegarder `dowflow.db`, `dowflow-reliability.db`, `film-library.json`, `config.json`.
- Vérifier les checksums.
- Décision prise : DowFlow passe en AGPL-3.0-only et réutilise DMM sous AGPL.
- Identifier un juriste pour la revue de distribution.

### Critères de sortie

- [ ] Sauvegarde restaurable testée.
- [x] Décision de licence écrite (AGPL-3.0-only).
- [x] Décision prise avant toute copie DMM.

## 4. M1 — Audit

### Tâches

- Cloner les trois dépôts aux SHA exacts.
- Documenter les licences, dépendances et composants.
- Compiler ce qui est compilable sans services.
- Identifier les frontières et les risques.
- Produire `docs/merge/` et `docs/THIRD_PARTY_LOCK.md`.

### Critères de sortie

- [x] Les 10 documents sont présents.
- [x] Les SHA et licences sont exacts.
- [x] MediaFusion compile.
- [x] Enhanced compile en TypeScript.
- [ ] Le statut DMM est reporté sans ambiguïté.
- [ ] Les tests runtime non exécutés sont listés.

## 5. M2 — Shell Electron et services

### Tâches

- Consolider `desktop/liner` en shell principal.
- Fenêtre principale sur l'UI locale.
- Preload minimal et allowlist IPC.
- Démarrage/arrêt du backend Python.
- Menu, raccourcis, deep links, état de fenêtre.
- Un seul ServiceManager.
- Profils de démarrage.

### Tests

- Ouverture/fermeture de la fenêtre.
- Backend prêt avant chargement de l'UI.
- Arrêt sans processus orphelin.
- Un moteur arrêté ne bloque pas l'UI.
- Navigation externe contrôlée.
- Test d'un renderer compromis : aucun accès Node.

### Critères de sortie

- [x] `nodeIntegration:false`, `contextIsolation:true`, `webSecurity:true` (vérifié par test source et build Liner).
- [ ] Aucun processus orphelin après 20 fermetures.
- [ ] Le mode musique Liner fonctionne toujours.
- [ ] Retour arrière vers `start.bat` documenté.

## 6. M3 — MediaFusion

> Implémenté le 2 décembre 2026 : moteur `MediaFusionEngine`, configuration
> `engines.mediafusion`, Compose PostgreSQL/Redis, sonde réelle et test de
> contrat. Le runtime n'a pas été lancé car Docker est absent.

### Tâches

- Ajouter `MediaFusionEngine(StremioEngine)`.
- Ajouter la configuration `engines.mediafusion`.
- Configurer le port 8010.
- Ajouter `ServiceSpec` API + worker.
- Sonde `/health` et manifest.
- Normaliser les flux.
- Health check et mode dégradé.
- Documenter PostgreSQL/Redis.

### Tests

- Manifest accessible.
- Catalogue film et série.
- Flux film.
- Flux série/épisode.
- Moteur arrêté → autres moteurs OK.
- Worker arrêté → état `degraded`.
- Timeout → pas de blocage global.
- Aucun secret dans les logs.

### Critères de sortie

- [x] MediaFusion apparaît dans `/api/engines`.
- [ ] Un flux réel est retourné et normalisé.
- [x] Le mode sans MediaFusion reste intact.
- [ ] Les migrations PostgreSQL sont reproductibles.

## 7. M4 — Sources Debrid

> Implémenté le 2 décembre 2026 : `dowflow_extension/sources/` (SQLite additif,
> parsing magnets, Real-Debrid/AllDebrid/TorBox, collections, API et page
> `/sources`). Les providers sont testés sur réponses simulées ; aucun compte
> réel n'a été appelé. Voir `docs/merge/DMM_SOURCE_MANAGER.md`.

### Prérequis

Décision M0 prise : DowFlow est AGPL-3.0-only. Le code DMM peut être réutilisé et adapté, avec notices, source et documentation des modifications.

### Tâches

- Modèles Media / Release / Source.
- `CredentialStore`.
- Provider Real-Debrid en premier.
- Providers suivants selon priorité : AllDebrid, TorBox, Premiumize.
- Ajout magnet, infohash, `.torrent`.
- Suppression, doublons, fichiers.
- Collections.
- Synchronisation.
- Import/export.

### Tests

- Ajout idempotent.
- Doublon détecté.
- Suppression sans casser la bibliothèque.
- Compte invalide → erreur claire.
- Rate limit → reprise.
- Deux comptes → isolation.
- Aucun secret dans les logs ou l'UI.
- La bibliothèque Stremio reste indépendante.

### Critères de sortie

- [ ] Un compte réel peut être connecté et testé.
- [x] Un magnet est ajouté, listé, résolu (provider simulé) et supprimé.
- [x] Aucun doublon pour un même hash.
- [x] Les données survivent à un redémarrage de l'application.
- [x] La licence et les notices sont conformes (AGPL-3.0-only).

## 8. M5 — Plugins, thèmes, RPC

### Tâches

- Manifeste de plugin et permissions.
- Hôte isolé.
- Marketplace signé.
- Thèmes CSS sanitisés.
- Discord RPC.
- Lecteurs externes.
- Réglages.

### Tests

- Plugin valide se charge.
- Plugin sans permission ne lit pas un fichier.
- Plugin qui crash ne ferme pas l'app.
- Thème invalide ne casse pas l'UI.
- RPC se connecte et se déconnecte.
- Aucun `eval` dans le renderer principal.

### Critères de sortie

- [ ] Un plugin de démonstration fonctionne avec permissions minimales.
- [ ] Un plugin malveillant est bloqué.
- [ ] Les thèmes sont réversibles.
- [ ] Le RPC ne fuit aucune donnée sensible.

## 9. M6 — Performance et packaging

### Tâches

- Profils de mémoire.
- Démarrage à la demande.
- Temps de démarrage mesuré.
- Packaging Electron + PyInstaller + binaires Rust.
- Installateur Inno Setup.
- Mise à jour différentielle.
- Conservation des données.
- SBOM et notices.

### Tests

- Installation propre sur machine sans Python/Node.
- Mise à jour sans perte de données.
- Désinstallation/réinstallation.
- Démarrage à froid < 10 s (objectif à mesurer).
- Mémoire au repos < 500 Mo hors sidecars (objectif à valider).
- Aucun service lourd lancé en profil léger.

### Critères de sortie

- [ ] Installateur signé.
- [ ] Données dans `%LOCALAPPDATA%`.
- [ ] Mise à jour testée.
- [ ] SBOM joint.
- [ ] Notices de licence présentes.

## 10. M7 — Validation

### Tests fonctionnels réels

| Domaine | Test |
|---|---|
| Recherche | Film, série, épisode, anime |
| MediaFusion | Flux réel, catalogue, panne |
| DMM | Compte, ajout, suppression, doublons |
| Lecture | Direct, HTTP, HLS, reprise, sous-titres |
| Bibliothèque | Ajout, suppression, persistance |
| Téléchargements | Démarrage, reprise, annulation |
| Plugins | Chargement, permissions, crash |
| Desktop | Multi-écrans, plein écran, deep links |
| Mise à jour | Version N → N+1 |

### Tests de panne

- MediaFusion indisponible.
- Redis indisponible.
- DMM désactivé.
- Plugin crash.
- Moteur arrêté.
- Internet coupé.
- Base verrouillée.
- Processus orphelin.

### Critères de sortie

- [ ] Aucun test critique en échec.
- [ ] Les échecs connus sont documentés.
- [ ] Les données utilisateur sont intactes.
- [ ] La licence est validée.
- [ ] Le retour arrière est testé.

## 11. Matrice de vérification actuelle

| Vérification | Résultat | Preuve |
|---|---|---|
| DowFlow pytest | **269 passés, 1 warning, 11 subtests** (référence `f6af287` : 240 passés, 1 échec) | `docs/merge/INTEGRATION_VALIDATION_REPORT.md` |
| MediaFusion `cargo check` | **Succès** | `_logs/mediafusion-check.log` |
| Enhanced `tsc` | **Succès, 0 erreur** | `_logs/enhanced-tsc.log` |
| Enhanced `npm ci` | Échec natif `electron-libmpv` | `_logs/enhanced-npm.log` |
| DMM `npm ci` | Échec natif `node-datachannel` | `_logs/dmm-npm.log` |
| DMM tests | Non concluant : installation sans scripts, échecs massifs | `_logs/dmm-vitest.log` |
| Runtime MediaFusion | Non exécuté | PostgreSQL/Redis absents |
| Runtime DMM | Non exécuté | MySQL absent |
| Runtime Enhanced | Non exécuté | libmpv/Stremio Web |

## 12. Risques et mitigation

| Risque | Probabilité | Impact | Mitigation |
|---|---|---|---|
| AGPL | Élevée | Élevé | Décision prise : DowFlow AGPL-3.0-only ; fournir le source |
| Poids mémoire | Élevée | Élevé | Profils, démarrage à la demande |
| Double streaming | Moyenne | Élevé | Un seul propriétaire |
| Plugins malveillants | Moyenne | Critique | Isolation, permissions, signature |
| Migration de données | Moyenne | Critique | Sauvegarde, migration additive, retour arrière |
| Fragilité des scrapers | Élevée | Moyen | Health checks, timeouts |
| Packaging Python/Rust | Moyenne | Élevé | Build reproductible, tests machine propre |
| Dérive des dépendances | Moyenne | Moyen | Lockfiles, SBOM, revue mensuelle |

## 13. Définition de « terminé »

Une fonctionnalité n'est pas « terminée » parce qu'un endpoint répond 200. Elle doit être :

1. **compilée** ;
2. **testée** avec des données réelles ou des fixtures représentatives ;
3. **intégrée** dans l'application ;
4. **validée** par un parcours utilisateur réel ;
5. **documentée** ;
6. **réversible** ou sauvegardée.

Tant que ces six conditions ne sont pas remplies, le statut reste « en cours ».
