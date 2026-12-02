# Migration des bases de données

## 1. Principe

Aucune donnée utilisateur ne doit être détruite, réinitialisée ou déplacée sans sauvegarde vérifiée. La fusion ne signifie pas « tout mettre dans un seul moteur SQL ».

Chaque store garde son propriétaire :

| Donnée | Store cible | Décision |
|---|---|---|
| Téléchargements DowFlow | SQLite `dowflow.db` | **Conserver** |
| Historique / stratégies de site | SQLite `dowflow.db` | **Conserver** |
| Statistiques de fiabilité | SQLite `dowflow-reliability.db` | **Conserver** |
| Bibliothèque Stremio | `film-library.json` | **Conserver** |
| Configuration / secrets | fichiers de configuration protégés | **Conserver** |
| Sources Debrid | nouveau store DowFlow | **À concevoir après tests** |
| Indexation MediaFusion | PostgreSQL dédié | **Conserver** |
| Cache / tâches MediaFusion | Redis dédié | **Conserver** |
| DMM | MySQL/Prisma si sidecar | **Ne pas migrer** |

## 2. Inventaire vérifié

### `dowflow.db`

Tables :

- `downloads` ;
- `site_strategy` ;
- `meta` ;
- `sqlite_sequence`.

Index : domaine, statut, date de début, domaine + taux.

### `dowflow-reliability.db`

Tables :

- `delivery_stats` ;
- `engine_stats` ;
- `events` ;
- `stream_stats` ;
- `sqlite_sequence`.

### `film-library.json`

Structure de premier niveau :

- `library_recent` ;
- `saved_at` ;
- `profile`.

Le fichier est la source de vérité de la bibliothèque Stremio. Il ne doit pas être remplacé par une table Debrid.

### Racine de données

Le code `config.py` privilégie :

```text
%LOCALAPPDATA%\DowFlow\data
```

avec un mode portable et un dossier d'installation partagé. Les données ne doivent jamais être placées dans `app.asar` ou dans le dossier d'installation mis à jour.

## 3. Pourquoi ne pas fusionner les moteurs SQL

- MediaFusion dépend de PostgreSQL pour ses types, index, requêtes et migrations.
- DMM dépend de MySQL et de Prisma, avec `relationMode = "prisma"`.
- DowFlow utilise SQLite pour la simplicité et la portabilité.
- Forcer un seul moteur imposerait des réécritures massives et des pertes de garanties.

La coexistence de plusieurs moteurs est acceptable si :

- chaque service possède sa base ;
- les ports et credentials sont explicites ;
- les sauvegardes sont indépendantes ;
- le mode « léger » peut fonctionner sans PostgreSQL/MySQL.

## 4. Modèle conceptuel pour les sources

Avant de créer des tables, il faut valider les opérations réelles avec au moins deux fournisseurs. Le modèle cible doit distinguer :

- **Media** : œuvre (IMDb id, type, titre, année) ;
- **Release** : version (résolution, codec, langues, taille, release group) ;
- **Source** : élément accessible (infohash, torrent, fichier, lien Debrid) ;
- **Account** : compte fournisseur et credentials ;
- **Collection** : regroupement utilisateur ;
- **History** : événements de synchronisation.

### Proposition de tables (non implémentée)

| Table | Rôle | Clé |
|---|---|---|
| `source_accounts` | Comptes fournisseurs | `id`, `provider`, `label`, `credential_ref` |
| `media` | Œuvres | `id`, `imdb_id`, `type`, `title`, `year` |
| `releases` | Versions | `id`, `media_id`, `resolution`, `codec`, `size`, `languages` |
| `sources` | Sources accessibles | `id`, `release_id`, `provider`, `infohash`, `provider_file_id`, `status` |
| `collections` | Collections | `id`, `name`, `created_at` |
| `collection_items` | Contenu | `collection_id`, `source_id` |
| `sync_state` | Curseurs de synchronisation | `account_id`, `last_sync_at`, `cursor` |
| `source_events` | Journal | `id`, `source_id`, `event`, `created_at` |

Cette liste est volontairement minimale. Elle ne doit pas être créée avant d'avoir testé :

- l'ajout d'un magnet ;
- l'ajout d'un infohash ;
- l'import d'un `.torrent` ;
- la suppression ;
- la détection de doublons ;
- la synchronisation d'un compte ;
- la résolution d'un lien de lecture.

### Contraintes à valider

- unicité `(provider, account_id, infohash)` ;
- unicité `(media_id, release_id, provider, provider_file_id)` ;
- suppression en cascade ou logique ;
- conservation de l'historique après suppression d'un source ;
- absence de duplication entre bibliothèque Stremio et sources Debrid.

## 5. Migration MediaFusion

MediaFusion garde sa base PostgreSQL et ses 45 migrations.

Procédure :

1. Créer une base vide dédiée.
2. Appliquer les migrations avec le mécanisme du projet, pas à la main.
3. Vérifier la table de suivi des migrations.
4. Démarrer l'API et le worker.
5. Vérifier `/health`.
6. Tester un catalogue et un flux.
7. Sauvegarder la base après initialisation.

Ne jamais copier les tables MediaFusion dans `dowflow.db`.

## 6. Migration DMM

Si DMM est conservé :

- garder MySQL et Prisma ;
- ne pas migrer le schéma vers SQLite ;
- ne pas copier les 100+ modèles ;
- traiter la base comme appartenant au sidecar ;
- ne pas partager les credentials avec DowFlow.

Si DMM est réimplémenté :

- créer les tables DowFlow après validation des opérations ;
- migrer les données par export/import explicite, jamais par copie de fichiers MySQL ;
- conserver un journal de correspondance des identifiants.

## 7. Procédure de sauvegarde

Avant toute migration :

```text
1. Arrêter DowFlow et tous les sidecars.
2. Copier %LOCALAPPDATA%\DowFlow\data vers un dossier horodaté.
3. Copier dowflow.db, dowflow-reliability.db et film-library.json.
4. Copier config.json et les fichiers de secrets.
5. Vérifier les tailles et les checksums.
6. Tester l'ouverture des copies en lecture seule.
7. Noter la version et le commit de DowFlow.
```

Aucune migration ne doit s'exécuter si l'étape 6 échoue.

## 8. Migration additive et versionnement

- Ajouter une table `schema_migrations` si elle n'existe pas.
- Chaque migration doit avoir un identifiant, une date et un checksum.
- Les migrations doivent être idempotentes ou protégées par une transaction.
- Ne jamais supprimer une colonne ou une table dans le même lot que l'ajout.
- Prévoir une migration de retour ou une restauration de sauvegarde.

## 9. Vérifications après migration

- [ ] Nombre de téléchargements identique.
- [ ] Nombre de stratégies de site identique.
- [ ] Nombre d'événements de fiabilité identique.
- [ ] `film-library.json` lisible et inchangé.
- [ ] Configuration et secrets toujours accessibles.
- [ ] Aucun doublon dans les sources.
- [ ] Les IDs MediaFusion ne sont pas réutilisés comme IDs DowFlow.
- [ ] Le mode sans sidecar fonctionne toujours.

## 10. Retour arrière

En cas d'échec :

1. arrêter les services ;
2. restaurer le dossier de données sauvegardé ;
3. restaurer les bases SQLite ;
4. restaurer `film-library.json` ;
5. redémarrer sans sidecar ;
6. vérifier les téléchargements et la bibliothèque ;
7. conserver les journaux pour l'analyse.

Le retour arrière doit être testé avant toute migration réelle.
