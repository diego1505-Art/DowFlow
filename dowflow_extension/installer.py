"""Reproducible local installation and verification.

No Docker, no Windows service registration, no engine source rewrites.  Each
engine keeps its own environment.  Run from the repository root:

    python -m dowflow_extension.installer install
    python -m dowflow_extension.installer verify
    python -m dowflow_extension.installer update [--pull]
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
WA_DIR = ROOT / "films" / "wastream"
LOO_DIR = ROOT / "films" / "loostream"
COMET_DIR = ROOT / "films" / "comet"
LOCK_PATH = ROOT / "engines.lock.json"
WA_REPO = "https://gitlab.com/10ho/wastream.git"
LOO_REPO = "https://github.com/Loo-Stick/LooStream.git"


def _platform_command(command: list[str]) -> list[str]:
    argv = [str(item) for item in command]
    if os.name == "nt" and argv and Path(argv[0]).suffix.lower() in {".cmd", ".bat"}:
        return ["cmd.exe", "/d", "/c", *argv]
    return argv


def _run(command: list[str], cwd: Path | None = None, *, check: bool = True) -> subprocess.CompletedProcess:
    print("+ " + " ".join(str(item) for item in command), flush=True)
    result = subprocess.run(
        _platform_command(command),
        cwd=str(cwd or ROOT),
        text=True,
        capture_output=False,
        check=False,
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"commande échouée ({result.returncode}): {' '.join(command)}")
    return result


def _capture(command: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run(
        _platform_command(command),
        cwd=str(cwd or ROOT),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "commande échouée").strip())
    return (result.stdout or "").strip()


def _which(name: str) -> str:
    """Find a Windows shim even when PATHEXT is incomplete."""
    found = shutil.which(name)
    if found:
        return found
    if os.name != "nt":
        return ""
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        for suffix in (".exe", ".cmd", ".bat", ""):
            candidate = Path(directory) / f"{name}{suffix}"
            if candidate.is_file():
                return str(candidate)
    return ""


def _venv_python(directory: Path) -> Path:
    candidates = (
        directory / ".venv" / "Scripts" / "python.exe",
        directory / ".venv" / "bin" / "python",
    )
    return next((candidate for candidate in candidates if candidate.is_file()), candidates[0])


def _ensure_clone(directory: Path, repo: str, commit: str) -> None:
    if directory.is_dir():
        return
    if not _which("git"):
        raise RuntimeError(f"Git est requis pour cloner {repo}")
    _run(["git", "clone", repo, str(directory)])
    _run(["git", "-C", str(directory), "checkout", "--detach", commit])


def _ensure_wa_env() -> None:
    WA_DIR.mkdir(parents=True, exist_ok=True)
    env_path = WA_DIR / ".env"
    existing = env_path.read_text(encoding="utf-8", errors="replace") if env_path.is_file() else ""
    lines: list[str] = []
    if "SECRET_KEY=" not in existing:
        lines.append(f"SECRET_KEY={secrets.token_hex(32)}")
    if "DATABASE_TYPE=" not in existing:
        lines.append("DATABASE_TYPE=sqlite")
    if "DATABASE_PATH=" not in existing:
        lines.append("DATABASE_PATH=data/wastream.db")
    if "PORT=" not in existing:
        lines.append("PORT=7000")
    if lines:
        env_path.write_text((existing.rstrip() + "\n" if existing else "") + "\n".join(lines) + "\n", encoding="utf-8")
        try:
            os.chmod(env_path, 0o600)
        except OSError:
            pass


def install_python() -> None:
    _run([sys.executable, "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")])
    performance = ROOT / "requirements-performance.txt"
    if performance.is_file():
        _run([sys.executable, "-m", "pip", "install", "-r", str(performance)])


def install_comet() -> str:
    if not (COMET_DIR / "comet" / "main.py").is_file():
        raise RuntimeError("Comet absent: placez le dépôt existant dans films/comet (non cloné ni modifié)")
    if not _venv_python(COMET_DIR).is_file():
        raise RuntimeError("Comet n'a pas d'environnement .venv")
    return "Comet existant vérifié (non modifié)"


def install_wastream() -> str:
    _ensure_clone(WA_DIR, WA_REPO, "356faff")
    _ensure_wa_env()
    python = _venv_python(WA_DIR)
    if not python.is_file():
        _run([sys.executable, "-m", "venv", str(WA_DIR / ".venv")])
    _run([python, "-m", "pip", "install", "--upgrade", "pip"])
    _run([python, "-m", "pip", "install", "-e", str(WA_DIR)])
    # WAStream imports selectolax.parser (modest); selectolax 1.x removed it.
    _run([python, "-m", "pip", "install", "selectolax<1.0"])
    return "WAStream installé dans son environnement isolé"


def _prebuild_installer() -> Path:
    return LOO_DIR / "node_modules" / ".bin" / ("prebuild-install.cmd" if os.name == "nt" else "prebuild-install")


LOO_KEYLESS_MARKER = "repli Cinemeta (mode keyless)"


def _patch_loostream_keyless(directory: Path = LOO_DIR) -> None:
    """Allow LooStream to serve its title-keyed sources without a TMDB key.

    LooStream aborts before its source fan-out when no TMDB key is present.  The
    fallback uses Cinemeta for IMDB metadata: title-keyed sources keep working and
    TMDB-keyed sources simply return empty until a key is supplied.  Kept as an
    installer patch because ``films/`` is an isolated upstream checkout.
    """
    source = directory / "src" / "index.ts"
    if not source.is_file():
        return
    text = source.read_text(encoding="utf-8")
    if LOO_KEYLESS_MARKER in text:
        return
    old_lines = [
        "  if (!tmdbKey) {",
        "    console.error('[TMDB] No API key configured!');",
        "    return null;",
        "  }",
    ]
    new_lines = [
        "  if (!tmdbKey) {",
        "    // Mode keyless : Cinemeta fournit les métadonnées IMDB (titre, année, anime).",
        "    // Les sources keyées par titre (Coflix, Kordoz, ZT, NetMirror, anime…) restent",
        "    // actives ; les sources qui exigent un tmdbId renvoient simplement vide. Une clé",
        "    // TMDB débloque tout le fan-out (StreamFlix, FrenchStream, Videasy…).",
        "    if (!id.startsWith('tt')) return null;",
        "    console.log('[TMDB] Aucune clé -> repli Cinemeta (mode keyless)');",
        "    return cached(",
        "      `cinemeta:info:${type}:${id}`,",
        "      TMDB_TTL_MS,",
        "      () => cinemetaInfo(type, id),",
        "      { scope: 'tmdb', shouldCache: r => r !== null },",
        "    );",
        "  }",
    ]
    for newline in ("\r\n", "\n"):
        old = newline.join(old_lines)
        if old in text:
            source.write_text(
                text.replace(old, newline.join(new_lines), 1),
                encoding="utf-8",
                newline="",
            )
            return
    raise RuntimeError("LooStream : bloc TMDB introuvable, patch keyless impossible")


def install_loostream() -> str:
    _ensure_clone(LOO_DIR, LOO_REPO, "a8732ea")
    _patch_loostream_keyless()
    if not _which("node"):
        raise RuntimeError("Node.js 20+ est requis pour LooStream")
    node_version = _capture([_which("node"), "--version"])
    try:
        major = int(node_version.lstrip("v").split(".")[0])
    except ValueError as exc:
        raise RuntimeError(f"version Node illisible: {node_version}") from exc
    if major < 20:
        raise RuntimeError(f"Node.js 20+ requis pour LooStream (détecté {node_version})")
    npm = _which("npm")
    if not npm:
        raise RuntimeError("npm est requis pour LooStream")
    lock = LOO_DIR / "package-lock.json"
    command = ["npm", "ci" if lock.is_file() else "install", "--ignore-scripts", "--no-audit", "--no-fund"]
    _run([str(npm), *command[1:]], cwd=LOO_DIR)
    if not _prebuild_installer().is_file():
        _run([str(npm), "install", "--no-save", "--ignore-scripts", "prebuild-install"], cwd=LOO_DIR)
    native = LOO_DIR / "node_modules" / "better-sqlite3" / "build" / "Release" / "better_sqlite3.node"
    if not native.is_file():
        _run([str(_prebuild_installer())], cwd=LOO_DIR / "node_modules" / "better-sqlite3")
    _run(["node", "node_modules/typescript/bin/tsc"], cwd=LOO_DIR)
    _run(
        [
            "node",
            "-e",
            "['configure.html','admin.html','login.html'].forEach(f=>require('fs').copyFileSync('src/'+f,'dist/'+f))",
        ],
        cwd=LOO_DIR,
    )
    return "LooStream compilé avec son binaire natif"


def verify() -> dict[str, Any]:
    checks: dict[str, Any] = {}
    checks["python"] = sys.version.split()[0]
    checks["comet"] = (COMET_DIR / "comet" / "main.py").is_file()
    wa_python = _venv_python(WA_DIR)
    checks["wastream_venv"] = wa_python.is_file()
    if wa_python.is_file():
        try:
            output = _capture(
                [
                    str(wa_python),
                    "-c",
                    "import wastream, selectolax; print(wastream.__file__); print(selectolax.__version__)",
                ],
                cwd=WA_DIR,
            )
            checks["wastream_import"] = output.splitlines()[0] if output else ""
            checks["selectolax"] = output.splitlines()[-1] if output else ""
        except RuntimeError as exc:
            checks["wastream_import_error"] = str(exc)
    checks["node"] = _which("node") or ""
    checks["loostream_build"] = (LOO_DIR / "dist" / "index.js").is_file()
    checks["loostream_native"] = (
        LOO_DIR / "node_modules" / "better-sqlite3" / "build" / "Release" / "better_sqlite3.node"
    ).is_file()
    checks["lock"] = LOCK_PATH.is_file()
    if LOCK_PATH.is_file():
        try:
            checks["lock_data"] = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
        except ValueError:
            checks["lock_error"] = "JSON invalide"
    expected = {
        "wastream": "356faff",
        "loostream": "a8732ea",
    }
    for name, directory in (("wastream", WA_DIR), ("loostream", LOO_DIR)):
        try:
            revision = _capture(["git", "-C", str(directory), "rev-parse", "--short", "HEAD"])
            checks[f"{name}_commit"] = revision
            checks[f"{name}_commit_ok"] = revision == expected[name]
        except RuntimeError as exc:
            checks[f"{name}_commit_error"] = str(exc)
    checks["ok"] = all(
        bool(checks.get(key))
        for key in ("comet", "wastream_venv", "loostream_build", "loostream_native")
    ) and "wastream_import_error" not in checks
    return checks


def _tool_version(name: str, *args: str) -> str:
    path = _which(name)
    if not path:
        return ""
    try:
        return _capture([path, *args]).splitlines()[0]
    except (RuntimeError, IndexError, OSError):
        return ""


def doctor() -> dict[str, Any]:
    """Read-only preflight for a clean Windows machine.

    It never installs or changes anything.  Missing tools are returned in
    ``missing`` so a bootstrap script can fail loudly instead of guessing.
    """
    python_version = sys.version.split()[0]
    node_version = _tool_version("node", "--version")
    checks: dict[str, Any] = {
        "python": python_version,
        "python_ok": sys.version_info >= (3, 11),
        "node": node_version,
        "npm": _tool_version("npm", "--version"),
        "uv": _tool_version("uv", "--version"),
        "pnpm": _tool_version("pnpm", "--version"),
        "corepack": _tool_version("corepack", "--version"),
        "git": _tool_version("git", "--version"),
        "ffmpeg": _tool_version("ffmpeg", "-version"),
        "comet": (COMET_DIR / "comet" / "main.py").is_file(),
        "comet_venv": _venv_python(COMET_DIR).is_file(),
        "wastream": WA_DIR.is_dir(),
        "loostream": (LOO_DIR / "dist" / "index.js").is_file(),
        "extension": (ROOT / "dowflow_extension" / "app.py").is_file(),
        "lock": LOCK_PATH.is_file(),
    }
    node_major = 0
    if node_version.startswith("v"):
        try:
            node_major = int(node_version[1:].split(".", 1)[0])
        except ValueError:
            node_major = 0
    checks["node_ok"] = node_major >= 20
    required = {
        "python_ok": "Python 3.11+",
        "node_ok": "Node.js 20+",
        "git": "Git",
        "comet": "Comet existant dans films/comet",
        "comet_venv": "environnement .venv de Comet",
        "extension": "DowFlow Extension",
    }
    checks["missing"] = [label for key, label in required.items() if not checks.get(key)]
    checks["optional_missing"] = [
        label for key, label in (("uv", "uv"), ("pnpm", "pnpm")) if not checks.get(key)
    ]
    checks["ok"] = not checks["missing"]
    return checks


def install() -> dict[str, Any]:
    result: dict[str, Any] = {"steps": []}
    install_python()
    result["steps"].append("Dépendances Python de DowFlow installées")
    result["steps"].append(install_comet())
    result["steps"].append(install_wastream())
    result["steps"].append(install_loostream())
    result["verify"] = verify()
    return result


def update(pull: bool = False) -> dict[str, Any]:
    if pull:
        for directory in (WA_DIR, LOO_DIR):
            if directory.is_dir():
                _run(["git", "-C", str(directory), "pull", "--ff-only"])
    return install()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DowFlow engines installer (sans Docker)")
    parser.add_argument("command", choices=["install", "verify", "doctor", "update", "python"])
    parser.add_argument("--pull", action="store_true", help="git pull --ff-only avant update")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            result = doctor()
        elif args.command == "verify":
            result = verify()
        elif args.command == "python":
            install_python()
            result = {"ok": True}
        elif args.command == "update":
            result = update(args.pull)
        else:
            result = install()
    except Exception as exc:
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2) if not args.json else json.dumps(result, ensure_ascii=False))
    if args.command == "verify":
        return 0 if result.get("ok") else 1
    return 0 if result.get("ok", True) and not result.get("error") else 1


if __name__ == "__main__":
    raise SystemExit(main())
