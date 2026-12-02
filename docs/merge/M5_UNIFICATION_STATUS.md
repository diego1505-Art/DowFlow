# M5 — État de la fusion générale

> Aucun code M5 n’a été ajouté dans cette étape. Ce document fixe l’état réel
> pour éviter de présenter le Source Manager, MediaFusion ou Stremio Enhanced
> comme une fusion complète.

## 1. Déjà unifié

| Domaine | État réel |
|---|---|
| Recherche de flux | `UnifiedSearch` interroge plusieurs moteurs Stremio en parallèle |
| Classement | `core/ranking.py` : résolution, HDR, langues, taille, fiabilité |
| Sources | `dowflow_extension/sources/` : magnets, `.torrent`, fichiers, liens, collections |
| Lecteur | Stremio Web local + Streaming Server ; VLC/MPV depuis les liens débridés |
| Bibliothèque | copie partagée `film-library.json`, lue/écrite par DowFlow |
| Thèmes | quatre thèmes Stremio intégrés, sélection locale |
| Métadonnées | catalogue local DowFlow + moteurs Stremio |

## 2. Non unifié ou non validé

- MediaFusion n’a jamais répondu : aucun flux, catalogue ou métadonnée
  MediaFusion n’a été fusionné en runtime.
- Les providers Debrid n’ont aucun compte réel sur cette machine : les liens
  Source Manager ne sont donc pas certifiés lisibles.
- L’historique et la progression restent ceux de Stremio Web ; aucune lecture
  réelle n’a été instrumentée par DowFlow.
- Les sous-titres ne sont pas encore exposés dans le Source Manager ni dans le
  lecteur externe.
- Aucun modèle unique `Media / Release / Source` n’est encore branché sur le
  classement et la bibliothèque : le Source Manager garde son schéma SQLite
  séparé.
- Aucun test d’interaction réel M2 + M3 + M4 n’a pu être exécuté, puisque M3
  est bloqué.

## 3. Condition de reprise

M5 ne doit commencer qu’après :

1. le runtime MediaFusion réel (M3) ;
2. au moins un provider Debrid réel ou une décision explicite de valider
   uniquement les contrats simulés (M4) ;
3. une lecture réelle avec reprise et sous-titres, pour éviter de fusionner des
   états non observés.

La suite devra être additive : conserver `film-library.json`, `dowflow.db`,
`dowflow-reliability.db` et `dowflow-sources.db`, sans migration destructive.
