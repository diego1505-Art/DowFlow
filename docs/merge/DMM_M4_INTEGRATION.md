# M4 — Source Manager face à DMM

> État au 2 décembre 2026. DMM audité :
> `debridmediamanager/debrid-media-manager`, commit
> `8175e547adbc79b1915bbc26120213640ac78346`, version 4.0.1,
> **AGPL-3.0-only**. DowFlow est AGPL-3.0-only ; la notice
> `dowflow_extension/sources/NOTICE` est conservée.

## 1. Périmètre réel

Le Source Manager n'est pas une copie de DMM. Il reprend les concepts
`Media / Release / Source`, la déduplication et trois clients Debrid dans un
module Python léger. Cette phase ajoute deux fonctions qui manquaient :

- import d'un fichier `.torrent` avec calcul du **vrai infohash v1** sur les
  octets bencodés du dictionnaire `info` ;
- recherche dans les chemins des fichiers d'un torrent, pas seulement dans le
  nom de la source et l'infohash.

## 2. Ce qui est maintenant intégré

| Fonction | DMM | DowFlow M4 |
|---|---|---|
| Magnets et hashes SHA-1 | oui | oui, dédupliqués par infohash |
| Fichier `.torrent` | oui | **import v1, infohash exact, déduplication** |
| Nom et trackers du torrent | oui | oui, conservés dans le magnet |
| Recherche | UI DMM | nom, infohash et **chemins de fichiers** |
| Collections | bibliothèque DMM | SQLite local, création/ajout/retrait/suppression |
| Déduplication | `(imdbId, userId, hash)` | `infohash` unique et fichiers `(source, index)` |
| Fichiers | `AvailableFile` | `source_files`, vidéo/non-vidéo, tailles |
| Liens débridés | oui | `debrid_links`, URL temporaires, pas de token |
| Real-Debrid | oui | oui, add → select → info → unrestrict |
| AllDebrid | oui | oui, upload → status → flatten → unlock |
| TorBox | oui | oui, multipart → mylist → requestdl |
| Lecteur externe | oui dans l'interface DMM | VLC/MPV ajouté en M2 |

## 3. Ce qui reste absent de DMM

| Fonction DMM | Statut DowFlow |
|---|---|
| Premiumize | **absent** |
| Debrid-Link, Offcloud, Easynews, Put.io | **absents** |
| OAuth/PIN, refresh de token, comptes multi-utilisateurs | absents |
| Suppression/redémarrage de torrent côté provider | absent |
| Web downloads, Usenet, liens sauvegardés | absents |
| Rate limiters complets et budgets par endpoint | partiels : 401/403/429, `Retry-After` |
| Upload binaire `.torrent` au provider | **non** : le fichier est converti en magnet ; le provider reçoit un magnet |
| Addons Cast par provider | absents |
| Bibliothèque DMM, synchronisation, UI Next.js/Prisma/MySQL | absents par choix |
| Déduplication multi-utilisateur `(imdbId, userId, hash)` | adaptée en infohash local unique |

Le Source Manager reste donc une **intégration ciblée**, pas un remplacement
fonctionnel de DMM.

## 4. Sécurité

- Les fichiers `.torrent` sont limités à 5 Mo et parsés en mémoire, sans
  écriture sur disque.
- Le parseur bencode refuse les entiers/chaînes malformés, les clés non
  textuelles, les torrents tronqués et les `info` absents.
- L'infohash est calculé sur les octets exacts du `info` d'origine.
- Aucun token Debrid n'est renvoyé par l'API ou écrit dans la base des sources.
- Les routes d'import/resolve restent soumises au contrôle d'origine loopback.
- Aucun appel réel à un provider n'a été effectué : aucun compte Debrid n'est
  disponible sur cette machine.

## 5. Vérifications exécutées

| Vérification | Résultat |
|---|---|
| `pytest -q test/test_dmm_m4.py` | **5 passés** (parseur, erreurs, dédup, recherche, API upload) |
| `pytest -q test/test_dmm_m4.py test/test_source_manager.py` | **15 passés**, 5 subtests |
| Import `.torrent` via HTTP local | 200 au premier envoi, `created: false` au second |
| Page `/sources` | contient le champ fichier `.torrent` |
| Recherche par chemin de fichier | passée |
| Providers Debrid réels | **non exécutés** |
| UI Source Manager dans un navigateur | **non inspectée visuellement** |

## 6. Suite M4

1. Implémenter Premiumize et les autres fournisseurs avec contrats HTTP et
   tests simulés, sans les déclarer validés avant un compte réel.
2. Ajouter la suppression/redémarrage de torrent et l'upload binaire si un
   provider le permet.
3. Étendre les collections (renommage, description, déplacement).
4. Décider de la synchronisation DMM/Cast ; elle exige un identifiant
   multi-utilisateur et une base MySQL ou une adaptation explicite.
