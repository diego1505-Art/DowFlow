"""Engine-specific declarations.

No scraper, proxy or debrid implementation is copied here.  These classes only
identify the independent service and reuse the common Stremio protocol adapter.
"""

from __future__ import annotations

from .setup import loostream_url_issues, parse_wastream_url
from .stremio import StremioEngine


class CometEngine(StremioEngine):
    engine_id = "comet"
    label = "Comet"


class WAStreamEngine(StremioEngine):
    engine_id = "wastream"
    label = "WAStream"

    @property
    def configured(self) -> bool:
        parsed = parse_wastream_url(self.base_url)
        return bool(
            parsed["prefixed"]
            and self.config.debrid_api_key
            and self.config.source_url
            and self.config.tmdb_api_key
        )

    @property
    def configuration_hint(self) -> str:
        parsed = parse_wastream_url(self.base_url)
        missing = []
        if not parsed["prefixed"]:
            missing.append("URL d'addon WAStream")
        if not self.config.debrid_api_key:
            missing.append("clé débrideur")
        if not self.config.source_url:
            missing.append("source")
        if not self.config.tmdb_api_key:
            missing.append("jeton TMDB")
        return ", ".join(missing)


class LooStreamEngine(StremioEngine):
    engine_id = "loostream"
    label = "LooStream"

    @property
    def configured(self) -> bool:
        return not loostream_url_issues(self.base_url)

    @property
    def configuration_hint(self) -> str:
        issues = loostream_url_issues(self.base_url)
        return "; ".join(issues) if issues else ""


class KeylessEngine(StremioEngine):
    """DowFlow's own local aggregator: no key, no third-party host.

    It speaks the same Stremio protocol as the other engines, so the unified
    search treats it like any other source; only the URL differs.
    """

    engine_id = "keyless"
    label = "Keyless local"


class MediaFusionEngine(StremioEngine):
    """MediaFusion's Rust API and worker, exposed as an independent addon.

    A user-specific MediaFusion manifest may contain an encrypted ``/secret``
    prefix; keeping the full URL is therefore required.  The engine never
    runs MediaFusion in-process and never sends it a DowFlow account.
    """

    engine_id = "mediafusion"
    label = "MediaFusion"


ENGINE_CLASSES = {
    "comet": CometEngine,
    "wastream": WAStreamEngine,
    "loostream": LooStreamEngine,
    "keyless": KeylessEngine,
    "mediafusion": MediaFusionEngine,
}
