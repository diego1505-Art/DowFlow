# Tests réels des moteurs — 1er décembre 2026

Toutes les valeurs ci-dessous viennent de vraies requêtes `/stream` exécutées
sur la machine, via `tools/probe_engines.py` (qui lit `data/dowflow-extension.json`)
et via `GET /stream/...` de DowFlow Extension. Aucun flux n'est simulé.

Services actifs pendant les tests : Comet `127.0.0.1:8000`, LooStream
`127.0.0.1:7002`, Keyless local `127.0.0.1:7010` (provider `apibay`, sans clé et
sans Docker). WAStream `127.0.0.1:7000` n'est pas démarré et n'a ni débrideur,
ni source, ni jeton TMDB : il répond « non configuré ».

## Par moteur (requête directe)

| Film | Moteur | Flux | Jouables | Latence | État |
| --- | --- | --- | --- | --- | --- |
| tt1375666 (Inception) | Comet | 398 | 398 | 113 ms | OK |
| tt1375666 | WAStream | 0 | 0 | 2047 ms | non configuré / service arrêté |
| tt1375666 | LooStream | 7 | 7 | 29 ms | OK |
| tt1375666 | Keyless local | 95 | 95 | 2 ms | OK |
| tt0111161 (Shawshank) | Comet | 411 | 411 | 129 ms | OK |
| tt0111161 | WAStream | 0 | 0 | 2033 ms | non configuré |
| tt0111161 | LooStream | 7 | 7 | 17 ms | OK |
| tt0111161 | Keyless local | 100 | 100 | 3 ms | OK |
| tt0133093 (Matrix) | Comet | 379 | 379 | 48 ms | OK |
| tt0133093 | LooStream | 8 | 8 | 15 ms | OK |
| tt0133093 | Keyless local | 98 | 98 | 16 ms | OK |
| tt0120737 (LOTR 1) | Comet | 291 | 291 | 44 ms | OK |
| tt0120737 | LooStream | 7 | 7 | 46 ms | OK |
| tt0120737 | Keyless local | 62 | 62 | 2 ms | OK |
| tt6751668 (Parasite) | Comet | 259 | 259 | 40 ms | OK |
| tt6751668 | LooStream | 8 | 8 | 17 ms | OK |
| tt6751668 | Keyless local | 81 | 81 | 2 ms | OK |
| tt0068646 (Le Parrain) | Comet | 342 | 342 | 64 ms | OK |
| tt0068646 | LooStream | 7 | 7 | 39 ms | OK |
| tt0068646 | Keyless local | 94 | 94 | 5 ms | OK |
| tt0903747:1:2 (Breaking Bad) | Comet | 38 | 38 | 12 ms | OK |
| tt0903747:1:2 | LooStream | 2 | 2 | 3 ms | OK |
| tt0903747:1:2 | Keyless local | 4 | 4 | 12 ms | OK |
| tt0944947:1:1 (Game of Thrones) | Comet | 83 | 83 | 29 ms | OK |
| tt0944947:1:1 | LooStream | 2 | 2 | 6 ms | OK |
| tt0944947:1:1 | Keyless local | 48 | 48 | 2 ms | OK |

Latence « 2 ms » = réponse servie par le cache TTL 10 min de Keyless local ; à
froid, une requête `apibay` prend 0,5 à 1,3 s (le handshake TLS du tout premier
appel est absorbé par le warm-up au démarrage).

## Agrégat DowFlow (les 4 moteurs fusionnés)

| Requête | Flux rendus | Répartition | Durée |
| --- | --- | --- | --- |
| film tt1375666 | 120 (plafond) | keyless 43 · comet 76 · loostream 1 | 1,78 s |
| film tt0120737 | 120 (plafond) | comet 107 · keyless 10 · loostream 3 | 1,22 s |
| film tt6751668 | 120 (plafond) | keyless 47 · comet 72 · loostream 1 | 1,20 s |
| série tt0944947:1:1 | 104 | comet 56 · keyless 48 | 2,10 s |

## Ce que les tests ont révélé et corrigé

| Problème trouvé | Correction |
| --- | --- |
| Ligne Keyless absente du tableau de la page Engines | 4ᵉ ligne + bloc « Configuration Keyless local » (URL, priorité, timeout) + sauvegarde `keyless` dans `/api/config`. |
| Tableau cassé : l'URL base64 de LooStream étirait la colonne Nom et le message « non configuré (URL d'addon…) » faisait des lignes de 300 px | `table-layout:fixed` + colonnes en pourcentage + URL tronquée (complète en infobulle) + message d'état court, le détail « manque : … » passe dans « Dernière erreur ». |
| Colonnes Temps/Résultats remises à « — » par le rafraîchissement de 15 s | `note_success` invalide le cache `/health`, et le JS ne remplace plus une valeur par du vide. |
| Séries Keyless à 0 flux (`tt0903747:1:1` envoyé tel quel au résolveur et à l'indexeur) | `split_item_id` : la partie IMDb sert au résolveur, saison/épisode viennent de l'id Stremio. |
| Bruit TPB (« Your Friends and Neighbors » pour *Friends*, « The Bad Guys Breaking In » pour *Breaking Bad*) | Filtre d'appartenance du titre, mots dans l'ordre, jeton `SxxEyy` obligatoire pour les épisodes. |
| Premier appel Keyless à ~2 s (handshake TLS) | Warm-up en thread au démarrage : 2 051 ms → 45-100 ms. |
| `torrents_api` en défaut sans Docker : une erreur de connexion à chaque recherche | Brique vide par défaut, à activer via `KEYLESS_TORRENTS_API_URL` quand la stack `tools/local_stack` tourne. |
| Agent `Python-urllib` refusé (403) par l'index public | User-Agent navigateur dans le transport des providers. |
