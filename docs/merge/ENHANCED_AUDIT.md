# Audit Stremio Enhanced

## 1. Identité

| Champ | Valeur |
|---|---|
| Dépôt | `https://github.com/REVENGE977/stremio-enhanced.git` |
| Commit | `b15f3eb77961129996de8041ab1e0378a849d931` |
| Date | 2026-11-25 |
| Version | 1.2.1 |
| Licence | MIT (`LICENSE.md`, `package.json`) |
| Fichiers suivis | 117 |
| Code TypeScript | 70 fichiers, 9 504 lignes |
| Tests | **aucun test trouvé** |
| Electron | `^45.0.0` |
| electron-builder | `^26.4.0` |

## 2. Architecture

Enhanced est un shell Electron qui charge **Stremio Web distant** (`https://web.stremio.com/`) et injecte des fonctions supplémentaires dans la page :

- gestion de fenêtre et de transparence ;
- menus et raccourcis ;
- thèmes CSS ;
- plugins JavaScript ;
- Discord Rich Presence ;
- gestion d'un serveur de streaming Stremio ;
- lecteurs externes VLC/MPV ;
- mises à jour.

### Composants principaux

| Domaine | Emplacement |
|---|---|
| Processus principal | `src/main.ts` |
| Preload | `src/preload/index.ts`, `src/preload/setup/`, `src/preload/api/`, `src/preload/ui/` |
| Cycle de vie / propriétés | `src/core/Properties.ts`, `src/core/Updater.ts` |
| Plugins / thèmes | `src/core/ModManager.ts`, `src/preload/ui/mod/` |
| Streaming Server | `src/utils/StreamingServer.ts` |
| Discord RPC | `src/core/DiscordPresence.ts` |
| Constantes / IPC | `src/constants/index.ts` |

## 3. Sécurité : le point critique

La fenêtre principale est créée avec :

```ts
webPreferences: {
  preload: join(__dirname, "//preload/index.js"),
  webSecurity: false,
  nodeIntegration: true,
  contextIsolation: true,
}
```

Et la page chargée est distante :

```ts
mainWindow.loadURL(URLS.STREMIO_WEB); // https://web.stremio.com/
```

Les plugins sont chargés en lisant un fichier local puis en injectant son contenu dans un `<script>` de la page :

```ts
const script = document.createElement("script");
script.innerHTML = scopedScript; // contenu du plugin
document.body.appendChild(script);
```

Le preload expose par ailleurs un helper `_eval` qui exécute du JavaScript arbitraire dans le contexte de la page.

### Conséquences

- Un plugin est du code arbitraire exécuté dans une page distante, avec un pont vers Node.
- Une compromission de `web.stremio.com` ou d'un plugin peut atteindre les fichiers, les processus et les secrets de l'utilisateur.
- `contextIsolation: true` ne protège pas si le preload expose suffisamment de capacités et si `nodeIntegration` est actif.
- `webSecurity: false` désactive des protections navigateur essentielles.
- Le chargement de plugins depuis un registre distant n'est pas vérifié par signature ou hash dans le code audité.

**Ce modèle ne doit pas être transposé dans DowFlow.**

## 4. Plugins et thèmes

### Plugins

- Fichiers `.plugin.js` dans `%APPDATA%\stremio-enhanced\plugins`.
- Métadonnées extraites du fichier (nom, version, `updateUrl`).
- Marketplace alimenté par un registre GitHub.
- Activation/désactivation via `localStorage`.
- API exposée : logger, settings, alertes, téléchargements, chemins, etc.

### Thèmes

- Fichiers `.theme.css` dans `%APPDATA%\stremio-enhanced\themes`.
- Injection d'un `<link>` ou d'un `<style>` dans la page.
- Sélection via `localStorage`.

### Ce qui est réutilisable

- L'**expérience utilisateur** : navigation des thèmes, installation depuis un catalogue, réglages par plugin.
- Le format de manifeste de plugin (nom, version, description, permissions) comme point de départ.
- Le chargeur de thèmes CSS, à condition de sanitiser et de ne pas l'injecter dans une page distante privilégiée.

### Ce qui doit être rejeté

- L'exécution de plugins par `innerHTML` / `eval`.
- L'accès Node direct depuis le renderer.
- Le chargement de la page Stremio distante avec des privilèges.
- Le téléchargement de modules sans signature, hash ni liste blanche.

## 5. Streaming Server

Enhanced télécharge `server.js` et ffmpeg, puis lance un processus enfant. Il gère aussi le téléchargement de ffprobe sur macOS.

DowFlow possède déjà :

- un `ServiceManager` Python ;
- un Streaming Server sur `11470` ;
- un proxy HLS et un delivery engine.

**Décision : un seul propriétaire du Streaming Server.** Enhanced ne doit pas être repris comme gestionnaire de streaming. Ses fonctions utiles (lecteurs externes, préférences, détection de ffmpeg) peuvent être adaptées dans le gestionnaire DowFlow.

## 6. Discord Rich Presence

Enhanced utilise `@xhayper/discord-rpc` et expose :

- démarrage/arrêt ;
- reconnexion ;
- activité « en lecture » avec titre, état, timestamps et image.

C'est une fonctionnalité peu risquée et réutilisable. Elle doit être déplacée dans le processus principal Electron, avec un client ID DowFlow et aucune donnée sensible dans l'activité.

## 7. Fenêtres, menus et mises à jour

Enhanced gère :

- taille et position de fenêtre ;
- transparence ;
- plein écran ;
- raccourcis ;
- `electron-updater` ;
- ouverture des liens externes dans le navigateur.

DowFlow `desktop/liner` possède déjà ces briques, avec de meilleurs réglages de sécurité et 173 tests. **Liner est la base recommandée**, pas Enhanced.

## 8. Compilation

### Résultat réel

- `npm ci` échoue sur la dépendance git `electron-libmpv` : son script `node-gyp rebuild` ne trouve pas `node-gyp` dans le `PATH`.
- `npm install --ignore-scripts` permet d'installer les dépendances JavaScript.
- `node node_modules/typescript/bin/tsc` : **succès, 0 erreur**.
- `node copyComponents.js` : **succès**.
- `npm run dist` échoue car le script npm ne résout pas `tsc` dans cet environnement, alors que le binaire local fonctionne.
- Le runtime Electron n'a pas été lancé : la bibliothèque native libmpv n'est pas construite et l'application dépend de Stremio Web.

### Interprétation

Le code TypeScript est cohérent. Cela ne valide ni les plugins, ni les thèmes, ni le streaming, ni le comportement réel de l'application.

## 9. Matrice de décision

| Composant | Décision | Destination |
|---|---|---|
| Cycle de vie Electron | **Comparer, ne pas copier** | `desktop/liner` |
| Gestion de fenêtres | **Réutiliser Liner** | `desktop/liner/electron` |
| Preload / IPC | **Réutiliser le modèle Liner** | `desktop/liner/electron/preload.ts` |
| Plugins | **Réécrire** | `desktop/electron/plugins` avec manifeste + permissions |
| Thèmes | **Adapter** | `desktop/renderer/themes` + sanitisation CSS |
| Marketplace | **Réutiliser le concept** | registre signé / liste blanche |
| Discord RPC | **Adapter** | processus principal |
| Streaming Server | **Rejeter le doublon** | `dowflow_extension/service_manager.py` |
| Lecteurs externes | **Adapter** | service desktop |
| Updater | **Réutiliser Liner** | `electron-updater` existant |

## 10. Verdict

Enhanced est une bonne **référence fonctionnelle** pour l'expérience desktop, mais un mauvais **modèle de sécurité**. Sa licence MIT permet de reprendre des idées et du code ciblé, à condition de conserver la notice. Le shell Electron de DowFlow est déjà plus avancé et plus sûr ; la fusion doit donc se faire **de Liner vers DowFlow Desktop**, en y ajoutant les fonctions d'Enhanced sélectionnées, et non l'inverse.
