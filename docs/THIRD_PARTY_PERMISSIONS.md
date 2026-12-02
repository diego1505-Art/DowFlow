# Autorisations tierces — registre

> Registre des autorisations reçues pour l'utilisation de code tiers dans DowFlow.  
> DowFlow est sous **AGPL-3.0-only** depuis le 2 décembre 2026.  
> Une autorisation n'est valable que si elle émane du titulaire des droits et couvre explicitement le code concerné.

## 1. Official Addons Group — DMM

### Statut

**Document archivé. La voie AGPL-3.0 ne dépend pas de cette autorisation.**

DMM est publié sous **AGPL-3.0-only**. DowFlow est désormais sous **AGPL-3.0-only**. L'intégration du code DMM est donc possible sous la licence AGPL, sans relicenciement Apache-2.0. L'autorisation de relicenciement sous Apache-2.0 n'est plus nécessaire.

Depuis le 2 décembre 2026, le Source Manager DowFlow adapte sous AGPL les modules de parsing et les flux Debrid de DMM. La provenance est consignée dans `docs/merge/DMM_SOURCE_MANAGER.md` et `dowflow_extension/sources/NOTICE`. Cette adaptation ne dépend pas du document de relicence Apache.

### Document reçu

Document texte reçu le 2 décembre 2026, présenté comme émis par « Official Stremio Addons Group », signé « Zubair », Discord `mediocrates97`.

Extrait :

> We expressly grant the recipient permission to access, inspect, audit, copy, reproduce, use, integrate, modify, adapt, refactor, rewrite, merge, distribute, publish, sublicense, and commercially exploit the authorized DMM codebase.
>
> We expressly authorize the recipient to relicense the entire authorized DMM codebase under the Apache License 2.0.
>
> We confirm that this authorization covers all contributions to the specified DMM repositories for which we possess the necessary copyright ownership or sublicensing authority.

### Analyse

| Point | Constat |
|---|---|
| Identité de l'émetteur | « Zubair », « Official Stremio Addons Group », signature « Stremio.web » |
| Qualité pour agir | Le document affirme détenir les droits, mais ne fournit pas de preuve de titularité |
| Périmètre | « project addon DMM », sans dépôt, commit, fichier ni version précis |
| Contributeurs | Le document affirme couvrir les contributions, mais aucune liste ni cession de droits n'est jointe |
| Exclusions | Une clause prévoit une liste d'exclusions, mais aucune liste n'est attachée |
| Relicence Apache-2.0 | Affirmée, mais non vérifiable en l'état |
| DMM | Le dépôt officiel est `debridmediamanager/debrid-media-manager`, sous AGPL-3.0-only |

### Conséquence

- **Pour l'intégration sous AGPL-3.0** : le document n'est pas nécessaire. DMM peut être utilisé conformément à sa licence AGPL, avec conservation des notices et mise à disposition du source.
- **Pour une relicence Apache-2.0** : le document reste insuffisant tant que la titularité, le périmètre et les contributeurs ne sont pas vérifiés.
- **Pour une distribution commerciale** : faire relire la stratégie par un juriste.

### Décision

- Conserver ce document comme trace, avec le statut « autorisation déclarative non vérifiée ».
- Ne pas l'utiliser comme preuve de relicence Apache-2.0.
- Intégrer DMM sous AGPL-3.0-only.
- Documenter chaque fichier DMM repris dans `docs/THIRD_PARTY_LOCK.md`.
- Si `ffdd76876-cmd` ou une autre identité Git n'est pas Diego, obtenir son accord écrit pour le relicenciement de DowFlow.

## 2. MediaFusion

| Champ | Valeur |
|---|---|
| Licence | MIT |
| Autorisation | Licence publique, aucune autorisation supplémentaire requise |
| Obligation | Conserver copyright et texte MIT |
| Statut | Utilisable |

## 3. Stremio Enhanced

| Champ | Valeur |
|---|---|
| Licence | MIT |
| Autorisation | Licence publique, aucune autorisation supplémentaire requise |
| Obligation | Conserver copyright et texte MIT |
| Statut | Utilisable, avec réécriture du modèle de plugins |

## 4. Règle de gouvernance

- Toute autorisation doit être conservée avec sa source, sa date et son auteur.
- Une capture d'écran ne remplace pas un document signé lorsqu'il s'agit de relicencier du code AGPL.
- Une autorisation d'un groupe communautaire ne couvre que le code dont ce groupe est réellement titulaire.
- En cas de doute, le code reste séparé et sa licence d'origine s'applique.
