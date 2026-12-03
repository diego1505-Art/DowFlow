# Stremio fork used by the Movies / Series page

The Movies / Series page is not a stock Stremio build: DowFlow changes the web
client (single origin on `127.0.0.1:8765`, own addon, shared library, reduced
interface). Those changes must be reviewable and reproducible, but the generated
tree (46 MB `build/`, `node_modules/`, `.git` of a 380 MB checkout) has no place
in the DowFlow history. This directory is the versioned definition of the fork.

## What is versioned here

| File | Purpose |
| --- | --- |
| `UPSTREAM.json` | Upstream repository, pinned commit, exact patch checksum, build command |
| `patches/0001-dowflow-web-fork.patch` | Every DowFlow change on top of the pinned commit |
| `LICENSE.md` | Upstream GPL-2.0 license, reproduced verbatim |
| `NOTICE` | Provenance, authorship of the modifications, absence of warranty |

`films/stremio-web` stays ignored by Git: it is a working checkout produced from
these files, never the source of truth. The patch is generated from that
checkout (see below).

## Why a pinned commit + patch, and not a submodule

| Solution | Advantages | Constraints |
| --- | --- | --- |
| **Pinned commit + patch (chosen)** | Reviewable as a normal diff; no extra remote to create or authorize; no 46 MB build or 380 MB checkout in the history; the license and the notice travel with the fork; the build script pins and verifies everything | The patch must be regenerated when the fork changes; upstream updates can conflict; a `git apply` step is required before building |
| Git submodule | Native Git pinning of a commit; `git submodule update` is familiar | Requires a **published** repository for the fork. Today the fork only exists as uncommitted changes in `films/stremio-web`, so there is nothing to point a submodule at. A submodule also leaves the 116 modified files unversioned until they are pushed, and publishing needs an explicit push authorization |
| Separate repository referenced by SHA | Same pinning, usable outside DowFlow | Same publication requirement as the submodule, plus a second project to maintain; nothing is gained over the patch for a single consumer |
| Committing the sources directly | One clone is enough | 380 MB checkout and generated files in the history, duplicated upstream history, and a license/notice burden for every upstream update |

A submodule becomes the better option the day the fork is published as its own
repository. Moving to it then only requires replacing `patches/` with the
submodule URL and the same pinned commit; the build script already knows how to
produce the tree.

## Rebuild

```bat
python scripts\build_stremio_fork.py --check
python scripts\build_stremio_fork.py
```

`--check` verifies the patch checksum and that it applies cleanly; the default
runs `pnpm install --frozen-lockfile` then `pnpm build` and leaves the bundle in
`films/stremio-web/build`. The DowFlow server serves that directory at
`/stremio/`, and `build/dowflow.spec` embeds it at `stremio/build` for the
packaged application.

Requirements: Git, Node.js >= 22 and pnpm 11 (through `pnpm` or `corepack`).
Nothing else is downloaded besides the pinned upstream checkout and the
dependencies recorded in `pnpm-lock.yaml`.

On another machine:

```bat
git clone https://github.com/diego1505-Art/DowFlow.git
cd DowFlow
python scripts\build_stremio_fork.py
```

The script clones `https://github.com/Stremio/stremio-web.git`, checks out
`a7e8823`, applies `patches/0001-dowflow-web-fork.patch`, and builds. The result
is byte-for-byte the same source tree as the one used here; the bundle differs
only by the timestamps and hashes webpack writes into its file names.

## Regenerating the patch after a change in `films/stremio-web`

From the checkout, with the changes unstaged:

```bat
cd films\stremio-web
git ls-files --others --exclude-standard -z | xargs -0 git add -N --
git diff --binary --no-color > ..\..\stremio\patches\0001-dowflow-web-fork.patch
git reset
```

Then update `patch_sha256` in `UPSTREAM.json` with
`python -c "import hashlib,pathlib;print(hashlib.sha256(pathlib.Path('stremio/patches/0001-dowflow-web-fork.patch').read_bytes()).hexdigest())"`.
`--check` refuses a patch whose checksum does not match, so a stale definition
cannot be built silently.

## License

The fork is GPL-2.0, like upstream. `LICENSE.md` is the upstream text; `NOTICE`
states the modifications and their author. DowFlow does not relicense the
Stremio code.
