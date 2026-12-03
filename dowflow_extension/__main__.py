"""Run DowFlow Extension on loopback."""

from __future__ import annotations

import threading

import uvicorn

from .settings import load_settings


def _start_enabled_engines(application) -> None:
    """Start the services of the engines the user enabled.

    The services belong to this process: they stay up while the addon runs and
    are stopped with it. Starting them from the server (and not from a short
    lived terminal) is what makes an enabled WAStream/LooStream usable after a
    DowFlow restart; a failure is logged and never blocks the addon.
    """
    try:
        from .service_manager import ServiceManager

        configuration = application.state.extension_config
        registry = application.state.engines
        names = [
            name
            # Comet is the main engine: without it the addon looks empty in
            # Stremio, so it starts with the others.
            for name in ("comet", "wastream", "loostream", "keyless")
            if bool(getattr(configuration.engines, name).enabled)
            and bool(getattr(registry.get(name), "configured", False))
        ]
        if not names:
            return
        result = ServiceManager().start(names)
        started = ", ".join(result.get("started") or []) or "aucun"
        print(f"[engines] démarrage automatique : {started}", flush=True)
        errors = result.get("errors") or []
        if errors:
            print(f"[engines] démarrage incomplet : {'; '.join(errors)}", flush=True)
    except Exception as error:  # never break the addon because an engine failed
        print(f"[engines] démarrage automatique impossible : {error}", flush=True)


def main() -> None:
    settings = load_settings()
    from .app import app as application

    # Move a profile written for the old standalone port to the URL this
    # instance really serves, before Stremio asks it for addons.
    try:
        from .install import migrate

        if migrate(settings.profile_path, settings.manifest_url, application.state.manifest):
            print(f"[addon] profil Stremio migré vers {settings.manifest_url}", flush=True)
    except Exception as error:  # never stop the addon because of the profile
        print(f"[addon] migration du profil impossible : {error}", flush=True)

    threading.Thread(
        target=_start_enabled_engines,
        args=(application,),
        name="dowflow-engine-autostart",
        daemon=True,
    ).start()
    uvicorn.run(
        application,
        host=settings.host,
        port=settings.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
