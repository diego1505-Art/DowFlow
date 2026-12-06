# DowFlow Ultimate Performance & Stability — rapport

**Date :** 30 novembre 2026  
**Périmètre :** installation Windows, service manager, performance de la recherche,
Smart Ranking 2.0, cache, Delivery Engine et configuration locale.  
**Principe respecté :** Comet, WAStream et LooStream restent des moteurs séparés ;
aucun de leurs scrapers/proxys n'a été réécrit ou copié. Aucun Docker.

## 1. Livré

| Brique | Fichier / commande | État |
|---|---|---|
| Bouton Configure Stremio | `behaviorHints.configurable: true` + `GET /configure` | livré, page locale directe |
| Installation reproductible | `dowflow_extension/installer.py` | livré ; `verify` réellement exécuté |
| Verrouillage | `engines.lock.json` | commits WAStream `356faff`, LooStream `a8732ea`, versions et licences |
| Service manager | `dowflow_extension/service_manager.py`, commandes start/stop/status | livré ; démarrage/arrêt réel LooStream testé |
| Caches séparés | `core/cache.py`, `core/availability.py` | résultats, métadonnées, disponibilité ; préférences persistées |
| Performance | `core/unified.py`, `engines/stremio.py` | timeouts adaptatifs, concurrence bornée, grace après premier résultat, annulation |
| Smart Ranking 2.0 | `core/ranking.py` | priorité moteur retirée du score ; résolution, HDR/DV, codec, audio, sous-titres, taille, fiabilité, latence |
| Delivery validation | `test/test_delivery_engine.py` | Range, reprise, concurrence, jetons expirés, HLS, segments, clés |
| Configuration Ultimate | `/dowflow/config` | moteurs, sources via URLs, qualités, langues, audio, sous-titres, proxy, cache ; performances et monitoring automatiques |

## 2. Installation Windows

- `python -m dowflow_extension.installer install`.
- Environnements isolés : `films/wastream/.venv` et `films/loostream/node_modules`.
- WAStream : clone verrouillé MIT, `pip install -e .`, `selectolax<1.0` (compatibilité
  constatée : 0.4.13).
- LooStream : Node ≥ 20, `npm ci --ignore-scripts`, binaire natif
  `better-sqlite3` via `prebuild-install`, compilation TypeScript directe.
- Comet : dépôt local existant vérifié, **non cloné, non copié, non modifié**.
- Aucun Docker, aucun service Windows enregistré.

Vérification réelle :

```text
python -m dowflow_extension.installer verify
python 3.14.3
comet true
wastream_venv true
wastream_import ...\wastream\__init__.py
selectolax 0.4.13
loostream_build true
loostream_native true
wastream_commit_ok true
loostream_commit_ok true
ok true
```

`install` complet n'a pas été relancé sur cette machine parce que les trois
environnements étaient déjà installés ; `verify` couvre leur présence et leurs
imports. Un premier lancement sur une machine vierge doit encore être essayé.

## 3. Service manager

Commandes :

```text
python -m dowflow_extension.service_manager start
python -m dowflow_extension.service_manager stop
python -m dowflow_extension.service_manager status
```

Le manager :

- démarre dans l'ordre Comet → WAStream → LooStream → DowFlow Extension ;
- attend le health check de chaque port ;
- tient un verrou de fichier contre les doubles instances ;
- ne conserve que les PID qu'il a lancés et refuse de tuer un processus externe ;
- expose CPU/RAM (`psutil`, sinon mémoire `tasklist`), logs dans `logs/engines/`,
  détection des PID morts et état des ports ;
- propose `recover` (une passe) et `watch --interval` (redémarrage contrôlé des
  seuls services possédés et non sains).

Test réel Effectué :

```text
start loostream  → started ["loostream"], health 200, PID possédé 9244
status           → running true, owned true, RSS 73.9 Mo, CPU 0.0 %
stop loostream   → stopped ["loostream"], port 7002 fermé
```

L'extension a ensuite été redémarrée par le manager : PID possédé 15160,
RSS agrégé de l'arbre 88.3 Mo, health 200. Comet et l'extension déjà lancés par
`film_service` sont correctement marqués **external** et ne sont pas arrêtés par
le manager.

## 4. Mesures de performance

Outil : `tools/benchmark_ultimate.py`. Il utilise trois faux moteurs locaux
déterministes (30 ms, 80 ms et 800 ms), sans réseau. Le même scénario est exécuté
sur la sauvegarde d'avant-phase et sur le code courant.

**Sauvegarde avant :** `backups/dowflow-ultimate-performance-20261130-215723/`.

| Mesure | Avant | Après |
|---|---:|---:|
| Latence totale p50 | 808.9 ms | 247.2 ms |
| Latence totale p95 | 814.3 ms | 260.4 ms |
| Premier résultat interne p50 | non mesuré | 40.0 ms |
| Flux retournés p50 | 4 | 3 |

Lecture : le moteur lent de 800 ms est désormais annulé après la fenêtre de
grâce de 200 ms du benchmark, au lieu de bloquer la réponse. Le gain de latence
se fait donc **au prix d'un résultat partiel en moins** (4 → 3). C'est un
compromis explicite, mesuré, et non une affirmation de gain sans coût. En
production, la grâce après le premier résultat est calculée automatiquement à
partir des recherches observées (0,75 à 3 s, plafonnée par le profil), et
n'est plus un réglage utilisateur.

Mesures live Comet (pas une lecture vidéo) :

```text
GET /stream/movie/tt1254207.json → 200, 16 flux, 198–222 ms
first_result_ms = 189–211 ms, partial = false
```

Le benchmark est synthétique : il ne remplace pas une mesure de lecture réelle
ou de réseau. Aucune lecture vidéo n'a été validée par ces chiffres.

## 5. Smart Ranking 2.0 et cache

- La priorité du moteur n'ajoute plus de points ; elle reste un diagnostic.
- Le score utilise résolution, qualité préférée, HDR, Dolby Vision, codec, audio,
  sous-titres, taille, indicateur cache/direct, **fiabilité observée** et latence.
- `AvailabilityTracker` conserve un historique borné (succès/échecs par moteur et
  par flux) ; le score de fiabilité est une observation, pas une preuve de lecture.
- Filtres explicites : résolution minimale, qualités exclues, taille maximale.
  Une résolution inconnue n'est pas supprimée par le filtre.
- `ResultCache` refuse par défaut les résultats qui ne contiennent que des URLs
  temporaires. Si l'utilisateur désactive cette protection, ces résultats
  expirent après un TTL court (`cache_url_ttl`).
- Métadonnées Stremio (`/meta`) : cache TTL séparé de 300 s.
- Préférences : fichier de configuration sauvegardé, pas un cache TTL.
- Disponibilité : historique mémoire, remis à zéro au redémarrage.

## 6. Delivery Engine — validations réellement exécutées

| Scénario | Résultat |
|---|---|
| HTTP GET complet | 200, contenu identique |
| `HEAD` | 200, `Content-Length` correct |
| Range `bytes=0-9` | 206, `Content-Range` correct |
| Reprise `bytes=500-599` | 206, contenu et `Content-Range` corrects |
| Redirection autorisée | suivie et revalidée |
| Redirection privée | 403 |
| SSRF / IP privée / schéma interdit | 403 |
| Master HLS | réécrit, URLs amont absentes |
| Variante, segment, clé, init | servis par le proxy |
| Playlist non HLS | 502 |
| Jeton expiré | 403 (`jeton expiré`) |
| Deux transferts simultanés | 2 × 200, contenu complet |
| Limiteur de connexions | acquisition/refus/libération testés |
| Lecture dans Stremio officiel | **non testée** |

Ces tests utilisent un vrai serveur HTTP loopback, mais pas le lecteur Stremio
officiel. Aucune lecture vidéo réelle n'est déclarée validée.

## 7. Tests

```bash
./.venv/Scripts/python.exe -m pytest -q \
  test/test_engine_integration.py \
  test/test_dowflow_extension.py \
  test/test_delivery_engine.py \
  test/test_film_service.py \
  test/test_ultimate_stability.py
```

Résultat final : **54 passed, 1 warning** (Starlette/httpx, sans échec).
Compilation : `python -m compileall -q dowflow_extension test tools` → OK.

## 8. Limites restantes

- Lecture réelle WAStream/LooStream : impossible sans sources, débrid, TMDB et
  pseudo configurés ; aucun flux vidéo de ces moteurs n'a été validé.
- Lecture dans Stremio officiel : non testée. Le manifeste et `/configure` ont
  été vérifiés en HTTP local, pas dans l'application Stremio.
- `install` complet sur machine vierge : non exécuté ; `verify` seulement.
- Comet doit être présent dans `films/comet` ; l'installeur ne le clone pas.
- MediaFlow réel : non disponible ; adaptateur facultatif non validé en lecture.
- Coupure Internet physique : non testée.
- L'historique de disponibilité est en mémoire et disparaît au redémarrage.
- Le service manager ne possède pas les processus lancés par `film_service` ; il
  les marque `external` et ne les arrête pas.
- CPU/RAM dépend de `psutil` ; sans lui, la mémoire vient de `tasklist` et le CPU
  reste indisponible.
- La grace après premier résultat peut volontairement écarter un moteur lent.

## 9. Sauvegarde

- Avant cette phase :
  `backups/dowflow-ultimate-performance-20261130-215723/` (109 fichiers).
- Aucun commit créé.
