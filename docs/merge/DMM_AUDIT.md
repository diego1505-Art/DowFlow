# Audit Debrid Media Manager (DMM)

## 1. Identité

| Champ | Valeur |
|---|---|
| Dépôt | `https://github.com/debridmediamanager/debrid-media-manager.git` |
| Commit | `8175e547adbc79b1915bbc26120213640ac78346` |
| Date | 2026-12-02 |
| Version | 4.0.1 |
| Licence | **AGPL-3.0-only** |
| Fichiers suivis | 2 834 |
| Fichiers de test | 964 |
| Dépendances | 30 de production, 45 de développement |
| Stack | Next.js 15.5.28, React 19.1.1, Prisma 6.5, MySQL 8, TypeScript |
| Port documenté | 3000 |

## 2. Architecture réelle

DMM est une application Next.js monolithique, avec :

- pages et API routes dans `src/pages/` ;
- services fournisseurs dans `src/services/` ;
- client Prisma et schéma dans `prisma/` ;
- addons Stremio « Cast » par fournisseur ;
- workers et utilitaires de scraping, de fichiers et de bibliothèque ;
- une très large couche de tests unitaires Vitest.

Le schéma Prisma utilise MySQL avec `relationMode = "prisma"` : les relations sont gérées par Prisma, pas par des clés étrangères SQL. C'est un détail important pour toute migration : le schéma ne se transpose pas directement dans SQLite avec les mêmes garanties.

## 3. Modèle de données

Le schéma contient plus de 100 modèles. Les plus importants pour DowFlow sont :

| Modèle | Rôle | Champs clés |
|---|---|---|
| `Available` | Torrent disponible et son état | `hash`, `imdbId`, `filename`, `bytes`, `host`, `progress`, `status`, `season`, `episode` |
| `AvailableFile` | Fichier d'un torrent | `link`, `file_id`, `hash`, `path`, `bytes`, `season`, `episode` |
| `Cast` | Élément « casté » pour Real-Debrid | `imdbId`, `userId`, `hash`, `url`, `size`, `link` |
| `CastProfile` | Profil et limites d'un utilisateur | `userId`, tokens, tailles max, limite de flux |
| `TorBoxCast`, `AllDebridCast`, `PremiumizeCast`, etc. | Variantes par fournisseur | structures proches, credentials différents |
| `Search` | Cache de recherche | `key`, `value` JSON |
| `User` | Comptes et abonnements | identifiants Patreon/GitHub/Discord |

La contrainte `@@unique([imdbId, userId, hash])` sur `Cast` montre la logique d'identité : un même contenu peut avoir plusieurs sources, mais une source ne doit pas être dupliquée pour un utilisateur et un IMDb id donnés.

### Conséquence pour DowFlow

Il faut distinguer trois objets, aujourd'hui mélangés dans les modèles DMM :

- **Media** : l'œuvre recherchée (film, série, épisode) ;
- **Release** : une version (2160p HDR, VF, release group) ;
- **Source** : l'élément réellement accessible (infohash, torrent, fichier Debrid).

Cette séparation est nécessaire pour éviter qu'un torrent ajouté à DMM devienne automatiquement un élément de la bibliothèque Stremio.

## 4. Fournisseurs et addons

DMM fournit des services et des addons Cast pour :

- Real-Debrid ;
- AllDebrid ;
- TorBox ;
- Premiumize ;
- Offcloud ;
- Debrid-Link ;
- Easynews (usenet) ;
- Put.io, selon les modules présents.

Les routes d'addon vérifiées sont de la forme :

- `/api/stremio/{userid}/manifest.json`
- `/api/stremio/{userid}/stream/{mediaType}/{imdbid}.json`
- `/api/stremio-ad/...`, `-dl`, `-en`, `-oc`, `-pm`, `-tb`.

Chaque addon expose des catalogues « casted » et des flux. Les URLs de lecture passent par `/api/stremio/{userid}/play/...`.

### Complexité réelle

Les fichiers fournisseurs sont loin d'être de simples clients HTTP :

| Fichier | Lignes |
|---|---:|
| `src/services/repository.ts` | 2 268 |
| `src/utils/addMagnet.ts` | 1 751 |
| `src/services/realDebrid.ts` | 1 141 |
| `src/services/torbox.ts` | 992 |
| `src/services/allDebrid.ts` | 947 |
| `src/services/premiumize.ts` | 562 |

Ils contiennent de la gestion de rate limit, des reprises, des erreurs fournisseur, des règles de nommage, des blocages, de l'observabilité et des comportements spécifiques à chaque API. Une copie partielle serait plus dangereuse qu'une réutilisation encadrée.

## 5. Licence AGPL : décision et conséquences

DMM est distribué sous **AGPL-3.0-only**. DowFlow est passé sous **AGPL-3.0-only** le 2 décembre 2026. La copie, l'adaptation et la fusion de code DMM dans DowFlow sont donc compatibles avec la licence du projet.

### Obligations

- fournir le code source de DowFlow aux utilisateurs, y compris via réseau ;
- conserver les notices DMM et des autres composants ;
- documenter les fichiers repris et les modifications ;
- ne pas ajouter de restrictions supplémentaires ;
- vérifier les dépendances tierces de DMM.

### Limites

- L'AGPL ne couvre pas les API et services externes (Real-Debrid, AllDebrid, etc.).
- Les marques, logos et contenus ne sont pas concédés.
- Les contributions de tiers à DMM restent soumises à leurs droits ; la licence AGPL du dépôt est le cadre, mais la provenance doit être documentée.
- Le relicenciement de DowFlow suppose l'accord de tous ses contributeurs. L'historique contient plusieurs identités ; si `ffdd76876-cmd` n'est pas Diego, son accord est requis.

### Recommandation

1. Conserver `LICENSE` en AGPL-3.0-only.
2. Réutiliser DMM par modules ciblés, pas par copie intégrale du monolithe.
3. Documenter chaque fichier repris dans `docs/THIRD_PARTY_LOCK.md`.
4. Faire relire la distribution par un juriste.

Ce document n'est pas un avis juridique.

## 6. Tests et vérifications

### Ce qui peut être testé sans MySQL

- installation npm ;
- tests unitaires Vitest ;
- typecheck TypeScript ;
- lint.

### Résultat d'installation

`npm ci` échoue sur `node-datachannel` : son script `prebuild-install` puis `npm` ne sont pas résolus dans le `PATH` de l'environnement Windows. Le contournement `npm ci --ignore-scripts` installe 876 paquets et permet de lancer Vitest, mais ne construit pas les modules natifs ni les scripts de préparation. L'exécution partielle a produit des échecs massifs ; elle n'est pas concluante et ne doit pas être présentée comme une validation des tests DMM.

### Ce qui exige MySQL et des comptes

- `prisma db push` ;
- ajout de magnet, d'infohash et de fichier `.torrent` ;
- import de la bibliothèque d'un compte ;
- détection de doublons ;
- résolution et lecture réelles ;
- addons Cast avec un `userid` valide ;
- tests `*.live.test.ts` (exclus par défaut).

### Limite importante

DMM dépend de services et de réglages propres à son instance (proxies, secrets, sponsor, origine). Le mode auto-hébergé ne reproduit pas tout le comportement de `debridmediamanager.com`. Il faut donc distinguer les fonctions réellement disponibles dans une installation personnelle de celles qui nécessitent l'infrastructure de l'éditeur.

## 7. Ce qu'il faut réutiliser

| Élément | Décision | Raison |
|---|---|---|
| Adaptateurs fournisseurs | **Réutiliser / adapter** | AGPL compatible ; complexité à maîtriser |
| Modèles `Available` / `AvailableFile` | **S'inspirer du découpage** | Utile pour la bibliothèque Debrid |
| Règle d'unicité `(imdbId, userId, hash)` | **Reprendre le principe** | Évite les doublons |
| Addons Cast | **Réutiliser / adapter** | AGPL compatible ; dépend de MySQL |
| UI Next.js | **Ne pas réutiliser** | Stack différente et couplage |
| Schéma Prisma complet | **Ne pas migrer tel quel** | 100+ modèles, MySQL, dettes produit |
| Tests Vitest | **Source d'inspiration pour les cas limites** | 964 fichiers, très riche |

## 8. Verdict

DMM est **trop gros pour être « fusionné » par copie de fichiers**. La valeur immédiate pour DowFlow est :

1. le modèle conceptuel Media / Release / Source ;
2. les règles de déduplication et de synchronisation ;
3. les protocoles fournisseurs ;
4. les cas limites documentés par ses tests.

La décision de passer DowFlow en AGPL-3.0-only lève le blocage : le code DMM peut être réutilisé, à condition de conserver les notices, de fournir le source et de documenter les modifications.
