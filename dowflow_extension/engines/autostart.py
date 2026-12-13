"""Choose the engine services to start, from one place.

The standalone addon and the central server both start services from the same
configuration.  Keeping the rule here stops one launch path from starting a
different set than the other.  MediaFusion is never started automatically: it
owns a Docker stack that must be started by the user.
"""

from __future__ import annotations

from typing import Any

# Comet goes first: the addon is empty without it.  The order is the order the
# services are started, and the order the status page shows.
STANDALONE_ORDER = ("comet", "wastream", "loostream", "keyless")
# Central mode starts Comet with the film stack, so it only selects the
# optional engines.  MediaFusion is absent on purpose.
CENTRAL_ORDER = ("wastream", "loostream", "keyless")


def enabled_engine_names(
    registry: Any,
    configuration: Any,
    *,
    include_comet: bool = True,
) -> list[str]:
    """Return the enabled and configured engines to start, in start order.

    ``registry`` is the addon's engine registry (it tells whether an engine is
    configured), and ``configuration`` is the extension configuration (it tells
    whether the user enabled it).  An engine that answers false for either
    question is skipped.
    """
    order = STANDALONE_ORDER if include_comet else CENTRAL_ORDER
    names: list[str] = []
    for name in order:
        settings = getattr(configuration.engines, name, None)
        if settings is None or not bool(getattr(settings, "enabled", False)):
            continue
        try:
            engine = registry.get(name)
        except Exception:
            continue
        if engine is not None and bool(getattr(engine, "configured", False)):
            names.append(name)
    return names
