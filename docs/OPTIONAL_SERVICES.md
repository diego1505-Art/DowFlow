# DowFlow Extension — Plan des services externes facultatifs

**Principe :** DowFlow Extension est local-first. Aucun service tiers n'est
requis pour démarrer, ouvrir la configuration ou utiliser le catalogue local.

---

## 1. Règles générales

- Une intégration absente, désactivée ou en panne ne doit jamais empêcher le
  Core, l'addon ou la page `/dowflow` de démarrer.
- Aucun appel réseau n'est effectué pour une intégration désactivée.
- Une intégration est activée explicitement par l'utilisateur.
- Chaque intégration expose : activation, configuration, test de connexion,
  état, documentation et suppression de configuration.
- Les secrets restent dans `data/dowflow-extension.json` (ignoré par Git) et ne
  sont jamais renvoyés par l'API de configuration.
- Aucune télémétrie.
- Le mode offline conserve l'interface, le catalogue local, les caches, les
  historiques et les diagnostics locaux.

---

## 2. Intégrations prévues

### TMDB — métadonnées facultatives

- Désactivé par défaut.
- Clé API personnelle facultative.
- Fournisseur de métadonnées alternatif possible.
- Mode local sans TMDB : les titres viennent de `downloads` et du nom de
  fichier ; les champs inconnus restent absents.
- Aucun appel TMDB automatique.

### AIOStreams — connecteur facultatif

- Désactivé par défaut.
- URL de serveur AIOStreams configurable.
- Test de connexion et état.
- L'agrégation, la déduplication et le classement restent natifs dans DowFlow.
- AIOStreams n'est jamais une dépendance de démarrage.
- Aucun contournement de restriction d'IP n'est repris.

### Trakt

- Désactivé par défaut.
- Client ID personnel facultatif.
- Aucun blocage du catalogue local si absent.

### MediaFlow

- Désactivé par défaut.
- URL et mot de passe facultatifs.
- Test de disponibilité.
- Peut être supprimé sans casser Direct, HTTP ou HLS.
- Aucune instance externe imposée.

### Débrid / indexeurs / sous-titres

- Fournisseurs configurables individuellement.
- Aucune source de contenu livrée par défaut.
- Les clés restent locales.
- Un fournisseur en panne ne bloque pas les autres.

---

## 3. Mode LOCAL FIRST

Dans ce mode :

- aucun compte distant obligatoire ;
- aucun backend distant obligatoire ;
- aucun serveur AIOStreams obligatoire ;
- aucun TMDB obligatoire ;
- aucun MediaFlow externe obligatoire ;
- aucune télémétrie ;
- aucune requête réseau non documentée.

Le catalogue local, la page de configuration et les diagnostics restent
utilisables.

---

## 4. Mode OFFLINE

Disponible :

- ouverture de `/dowflow` ;
- gestion des moteurs et des intégrations ;
- consultation des configurations ;
- consultation du catalogue local ;
- consultation des métadonnées en cache ;
- statistiques et diagnostics locaux ;
- lecture des fichiers locaux via le serveur Range.

Indisponible, avec message explicite :

- recherche Comet ;
- recherche WAStream ;
- recherche LooStream ;
- TMDB ;
- AIOStreams ;
- Trakt ;
- MediaFlow externe ;
- sous-titres distants.

---

## 5. Tests obligatoires

| Scénario | Attendu |
|---|---|
| A. Sans TMDB, AIOStreams, Trakt, MediaFlow | Démarrage, page, catalogue local |
| B. TMDB seul | Démarrage, TMDB testé, catalogue local |
| C. MediaFlow local seul | Démarrage, MediaFlow testé, autres modes intacts |
| D. Plusieurs intégrations | Démarrage, états indépendants |
| E. Sans Internet | Page, catalogue local, diagnostics ; services distants marqués indisponibles |

---

## 6. Critère de validation

Une intégration facultative ne doit jamais provoquer l'échec du démarrage du
Core, de l'interface ou de l'addon. Aucune intégration externe ne doit être
imposée silencieusement. L'utilisateur doit toujours savoir quelles fonctions
nécessitent Internet.

---

## 7. État actuel

- Comet, WAStream et LooStream sont des moteurs indépendants, configurés dans
  `/dowflow/config` et interrogés en parallèle par Unified Search. Comet est
  activé par défaut ; WAStream et LooStream sont désactivés par défaut.
- Un moteur absent ou en erreur laisse les autres moteurs et le catalogue local
  fonctionnels ; `/health` expose les états et `/unified/status` les capacités.
- Aucun appel TMDB, AIOStreams, Trakt ou MediaFlow n'est effectué au démarrage.
- Le Delivery Engine expose MediaFlow comme adaptateur facultatif ; il est
  désactivé par défaut et non validé contre une instance réelle.
- La page `/dowflow/config` et l'API `/api/config` sont livrées pour les
  moteurs, les sources, le proxy, les préférences de classement, le cache, les
  les intégrations et les diagnostics ; les performances sont automatiques.
- Les tests locaux couvrent l'absence d'intégrations, un moteur cassé et un
  timeout. WAStream et LooStream ont été lancés réellement, mais la lecture de
  contenu reste à valider avec leurs sources, clés TMDB, débrid et pseudo.
- Le scénario E (réseau réellement coupé) reste à valider sur la machine cible.
