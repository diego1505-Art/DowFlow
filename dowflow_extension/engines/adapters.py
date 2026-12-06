"""Engine-specific declarations.

No scraper, proxy or debrid implementation is copied here.  These classes only
identify the independent service and reuse the common Stremio protocol adapter.
"""

from __future__ import annotations

import shutil
from urllib.parse import urlsplit

from ..delivery.config import EngineConfig
from .setup import (
    loostream_base_url,
    loostream_url_issues,
    parse_wastream_url,
    update_loostream_url,
)
from .stremio import StremioEngine


class CometEngine(StremioEngine):
    engine_id = "comet"
    label = "Comet"


class WAStreamEngine(StremioEngine):
    engine_id = "wastream"
    label = "WAStream"

    @property
    def public_url(self) -> str:
        # The per-user prefix contains the encrypted debrid account.
        return parse_wastream_url(self.base_url).get("base") or self.base_url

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

    def __init__(self, config: EngineConfig):
        super().__init__(config)
        # The central TMDB key arrives in ``config.tmdb_api_key``, but the
        # engine only reads its encoded URL.  Rebuild that URL once so the key
        # actually reaches LooStream instead of staying an unused field.
        if config.tmdb_api_key:
            self.base_url = update_loostream_url(config.url, config.tmdb_api_key)

    @property
    def public_url(self) -> str:
        return loostream_base_url(self.base_url)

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

    @property
    def public_url(self) -> str:
        # A MediaFusion manifest URL can embed a per-user secret prefix.
        try:
            parts = urlsplit(self.base_url)
        except ValueError:
            return ""
        if parts.scheme and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}"
        return ""

    @property
    def _local_without_docker(self) -> bool:
        """True for the default local sidecar when Docker is absent.

        MediaFusion is documented as a Docker sidecar on ``127.0.0.1:8010``.
        Another local port is treated as an already-running external addon,
        and a remote URL never needs Docker.  No probe runs here: the adapter
        only decides whether the engine can be queried.
        """
        if not self.config.enabled:
            return False
        parts = urlsplit(self.base_url)
        host = (parts.hostname or "").casefold()
        port = parts.port or (443 if parts.scheme == "https" else 80)
        return (
            host in {"127.0.0.1", "localhost", "::1"}
            and port == 8010
            and shutil.which("docker") is None
        )

    @property
    def configured(self) -> bool:
        # Without Docker the local sidecar cannot start: keep it out of every
        # search instead of paying its timeout on each request.
        if self._local_without_docker:
            return False
        return super().configured

    @property
    def configuration_hint(self) -> str:
        if self._local_without_docker:
            return (
                "Docker Desktop n'est pas installé : MediaFusion local est ignoré "
                "jusqu'à son installation"
            )
        return super().configuration_hint

    async def health(self, *, force: bool = False) -> dict:
        state = await super().health(force=force)
        if self._local_without_docker:
            state["message"] = "Docker non installé"
        return state


ENGINE_CLASSES = {
    "comet": CometEngine,
    "wastream": WAStreamEngine,
    "loostream": LooStreamEngine,
    "keyless": KeylessEngine,
    "mediafusion": MediaFusionEngine,
}
