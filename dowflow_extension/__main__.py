"""Run DowFlow Extension on loopback."""

from __future__ import annotations

import threading

import uvicorn

from parent_watchdog import contain_process_tree

from .settings import load_settings


def _start_enabled_engines(application) -> None:
    """Start the services of the engines the user enabled.

    The services belong to this process: they stay up while the addon runs and
    are stopped with it. Starting them from the server (and not from a short
    lived terminal) is what makes an enabled WAStream/LooStream usable after a
    DowFlow restart; a failure is logged and never blocks the addon.
    """
    try:
        from .engines.autostart import enabled_engine_names
        from .service_manager import ServiceManager

        names = enabled_engine_names(
            application.state.engines,
            application.state.extension_config,
        )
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
    # The engines started below belong to this addon process.
    contain_process_tree()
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
