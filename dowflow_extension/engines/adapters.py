"""Engine-specific declarations.

No scraper, proxy or debrid implementation is copied here.  These classes only
identify the independent service and reuse the common Stremio protocol adapter.
"""

from __future__ import annotations

from .stremio import StremioEngine


class CometEngine(StremioEngine):
    engine_id = "comet"
    label = "Comet"


class WAStreamEngine(StremioEngine):
    engine_id = "wastream"
    label = "WAStream"


class LooStreamEngine(StremioEngine):
    engine_id = "loostream"
    label = "LooStream"


ENGINE_CLASSES = {
    "comet": CometEngine,
    "wastream": WAStreamEngine,
    "loostream": LooStreamEngine,
}
