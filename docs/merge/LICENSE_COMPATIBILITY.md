# Compatibilité des licences — décision AGPL-3.0

> Décision prise le 2 décembre 2026 : **DowFlow passe sous AGPL-3.0-only**.  
> Ce document est une analyse technique, pas un avis juridique.

## 1. Décision

DowFlow est désormais distribué sous **GNU Affero General Public License v3.0 only**.

Ce choix a été fait pour rendre DowFlow compatible avec l'intégration du code de **Debrid Media Manager**, qui est publié sous **AGPL-3.0-only**. Il évite de maintenir deux régimes de licence incompatibles dans le même produit.

### Conséquences directes

- Les fichiers de DowFlow sont couverts par l'AGPL-3.0.
- Les versions modifiées distribuées doivent fournir le code source correspondant.
- La clause réseau de l'AGPL s'applique : si une version modifiée est utilisée via un réseau, les utilisateurs doivent pouvoir obtenir le source.
- Les notices de copyright et les licences des composants tiers doivent être conservées.
- Les marques et logos ne sont pas automatiquement concédés par la licence.

## 2. Tableau des licences

| Composant | Licence | Compatible avec DowFlow AGPL-3.0 ? | Obligations principales |
|---|---|---|---|
| DowFlow | **AGPL-3.0-only** | — | Source, notices, clause réseau |
| MediaFusion | MIT | **Oui** | Copyright + texte MIT |
| Stremio Enhanced | MIT | **Oui** | Copyright + texte MIT |
| DMM | **AGPL-3.0-only** | **Oui** | Source, notices, clause réseau |
| Electron runtime | MIT | Oui | Notice |
| Liner (shell `desktop/liner`) | **Source-Available Liner License 1.1** | **Non : redistribution et usage commercial interdits sans autorisation** | Autorisation écrite ou remplacement du shell |
| React | MIT | Oui | Notice |
| Rust crates | principalement MIT/Apache-2.0 | À vérifier par crate | Notices |
| Comet | GPL-3.0 (projet séparé) | Oui si combiné conformément à la GPL/AGPL | Source, notices |
| Dépendances non libres | À auditer | **Non par défaut** | Ne pas distribuer |

## 3. Ce que permet l'AGPL

L'AGPL permet :

- l'utilisation personnelle et commerciale ;
- la modification et la redistribution ;
- l'intégration de code MIT, Apache-2.0 et AGPL compatible ;
- la vente de services ou de distributions, à condition de respecter les obligations de source.

Elle impose :

- de fournir le code source correspondant aux utilisateurs ;
- de conserver les notices et les licences ;
- d'indiquer les modifications ;
- de ne pas ajouter de restrictions supplémentaires ;
- de traiter la clause réseau comme une distribution.

## 4. Intégration de DMM

La copie et l'adaptation de code DMM dans DowFlow sont maintenant autorisées par la licence AGPL, sans changement de licence supplémentaire.

### Règles à respecter

1. Conserver le fichier `LICENSE` AGPL de DowFlow.
2. Conserver les notices de copyright de DMM et des autres composants.
3. Documenter les fichiers DMM repris et les modifications.
4. Ne pas supprimer les mentions de licence dans les fichiers source.
5. Vérifier que les dépendances DMM sont compatibles avec l'AGPL.
6. Ne pas distribuer de composant propriétaire ou non libre dans le même paquet sans autorisation.

### Ce que l'AGPL ne couvre pas

- Les API et services externes (Real-Debrid, AllDebrid, etc.) ont leurs propres conditions.
- Les marques, logos et contenus ne sont pas concédés.
- Les contributions de tiers à DMM restent soumises à leurs droits ; la licence AGPL du dépôt est le cadre, mais un audit des contributions peut être nécessaire.

## 5. Relicenciement de DowFlow

Le passage d'Apache-2.0 à AGPL-3.0 est possible si le titulaire des droits sur DowFlow l'autorise. L'historique Git contient plusieurs identités :

- `diego(i play bloxd io)` ;
- `Diego1505-Art` ;
- `le_Debroussailleur` ;
- `ffdd76876-cmd` ;
- `diegofr1505s2-sudo`.

Si ces identités correspondent toutes à Diego, le relicenciement est cohérent. Si `ffdd76876-cmd` ou une autre identité est un contributeur distinct, son accord écrit est nécessaire pour relicencier ses contributions.

## 6. Scénarios de distribution

| Scénario | Licence du combiné | Source à fournir | Risque |
|---|---|---|---|
| DowFlow seul | AGPL-3.0-only | Oui | Faible |
| DowFlow + MediaFusion | AGPL-3.0-only | Oui | Faible |
| DowFlow + Enhanced | AGPL-3.0-only | Oui | Faible |
| DowFlow + DMM copié/adapté | AGPL-3.0-only | Oui | Faible si notices |
| DowFlow + DMM sidecar | AGPL-3.0-only | Oui | Faible |
| DowFlow + Liner `desktop/liner` | Incompatible sans autorisation | — | **Élevé : redistribution interdite par la licence Liner** |
| DowFlow + composant non libre | Incompatible | — | Élevé |

## 7. Checklist avant distribution

- [x] `LICENSE` contient l'AGPL-3.0 complète.
- [x] Le README indique AGPL-3.0-only.
- [x] Le texte MIT de MediaFusion est présent (`third_party/licenses/MediaFusion-MIT.txt`).
- [x] La notice MIT d'Enhanced est présente dans `third_party/licenses/Stremio-Enhanced-MIT.txt` ; les thèmes et le lanceur M2 sont des réimplémentations DowFlow, sans fichier Enhanced copié.
- [x] La notice DMM est présente avec le commit source.
- [x] Les modifications de fichiers tiers sont documentées.
- [ ] La licence Liner est clarifiée par autorisation écrite ou le shell est remplacé. **Décision du 2 décembre 2026 : distribution publique de l'édition Music suspendue, aucune autorisation écrite au registre ; voir `docs/merge/BLOCKERS_RESOLUTION_REPORT.md` §2.**
- [ ] Les dépendances non compatibles ont été retirées.
- [ ] Le code source correspondant est disponible.
- [ ] Les scripts d'installation sont fournis.
- [ ] Le SBOM est généré.
- [ ] Un juriste a relu la distribution.

## 8. Fichiers à mettre à jour

- `LICENSE` ;
- `README.md` ;
- `docs/THIRD_PARTY_LOCK.md` ;
- `docs/merge/LICENSE_COMPATIBILITY.md` ;
- les pages de téléchargement et le site, lors de la publication ;
- les en-têtes de fichiers si le projet en utilise.

## 9. Conclusion

Le passage à l'AGPL-3.0 supprime le conflit avec DMM. Il ne supprime **pas** le conflit avec la licence Liner : `desktop/liner/LICENSE` est une licence source-available non commerciale qui interdit la redistribution publique sans autorisation. DowFlow doit donc obtenir cette autorisation ou remplacer le shell avant toute distribution. Il conserve aussi les obligations de source et de notices des composants MIT, Apache-2.0 et AGPL.

Depuis le 2 décembre 2026, la distribution publique de l'édition Music est
suspendue tant qu'aucune autorisation écrite n'est au registre. Le code Liner
reste dans le dépôt pour le développement local mais ne doit plus être packagé
dans un installateur publié. Voir `docs/merge/BLOCKERS_RESOLUTION_REPORT.md` §2
pour l'inventaire, les clauses et les alternatives.
