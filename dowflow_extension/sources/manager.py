"""Native Source Manager: imports, deduplicates, resolves and collects sources."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..delivery.config import SourcesConfig
from .providers import DebridError, DebridPending, build_provider
from .store import SourceError, SourceNotFound, SourceStore, SourceValidationError
from .torrents import extract_torrent_inputs, parse_torrent_bytes, to_magnet_uri


class SourceManager:
    """A small, optional DMM-compatible source store.

    Network access happens only in :meth:`resolve`, and only after the user has
    configured a provider token.  The SQLite store is untouched until the first
    source operation.
    """

    def __init__(
        self,
        db_path: Path | str,
        config: SourcesConfig | None = None,
        *,
        store: SourceStore | None = None,
    ):
        self.db_path = Path(db_path)
        self.config = config or SourcesConfig()
        self._store = store

    @property
    def store(self) -> SourceStore:
        if self._store is None:
            self._store = SourceStore(self.db_path)
        return self._store

    def update_config(self, config: SourcesConfig) -> None:
        self.config = config

    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled)

    def require_enabled(self) -> None:
        if not self.enabled:
            raise SourceValidationError(
                "Source Manager désactivé ; activez-le dans la configuration DowFlow"
            )

    def provider_names(self) -> list[str]:
        return ["realdebrid", "alldebrid", "torbox"]

    def configured_providers(self) -> list[str]:
        return [
            name
            for name in self.provider_names()
            if bool(getattr(self.config, f"{name}_token", ""))
        ]

    def has_token(self, provider: str) -> bool:
        return bool(getattr(self.config, f"{(provider or '').lower()}_token", ""))

    def status(self) -> dict[str, Any]:
        configured = self.configured_providers()
        return {
            "enabled": self.enabled,
            "provider": self.config.provider,
            "providers": self.provider_names(),
            "configured_providers": configured,
            "database": str(self.db_path),
            "stats": self.store.stats() if self._store is not None or self.enabled else {
                "sources": 0,
                "files": 0,
                "collections": 0,
                "links": 0,
            },
        }

    def add_text(self, text: str, *, provider: str = "") -> dict[str, Any]:
        self.require_enabled()
        parsed = extract_torrent_inputs(text)
        if not parsed:
            raise SourceValidationError("aucun magnet ou hash SHA-1 détecté")
        if len(parsed) > 200:
            raise SourceValidationError("200 sources maximum par import")
        added: list[dict[str, Any]] = []
        duplicates = 0
        provider_name = (provider or self.config.provider or "").strip().lower()
        for item in parsed:
            magnet = to_magnet_uri(item.source)
            record, created = self.store.add_source(
                item.hash,
                magnet,
                display_name=item.display_name,
                provider=provider_name,
                metadata={
                    "trackers": list(item.trackers),
                    "input_kind": item.kind,
                },
            )
            if not created:
                duplicates += 1
            added.append({**record.public(), "created": created})
        return {
            "added": added,
            "parsed": len(parsed),
            "duplicates": duplicates,
        }

    def add_torrent(self, data: bytes, *, provider: str = "") -> dict[str, Any]:
        """Import a .torrent file, deduplicating it by its v1 infohash."""
        self.require_enabled()
        item = parse_torrent_bytes(data)
        provider_name = (provider or self.config.provider or "").strip().lower()
        record, created = self.store.add_source(
            item.hash,
            to_magnet_uri(item.source),
            display_name=item.display_name,
            provider=provider_name,
            metadata={
                "trackers": list(item.trackers),
                "input_kind": "torrent",
            },
        )
        return {**record.public(), "created": created}

    def list_sources(
        self, *, query: str = "", collection_id: int | None = None, limit: int = 200
    ) -> list[dict[str, Any]]:
        self.require_enabled()
        return self.store.list_sources(
            query=query, collection_id=collection_id, limit=limit
        )

    def get_source(self, source_id: int) -> dict[str, Any]:
        self.require_enabled()
        record = self.store.require_source(source_id)
        return {
            **record.public(),
            "files": self.store.get_files(source_id),
            "links": self.store.get_links(source_id),
        }

    def delete_source(self, source_id: int) -> bool:
        self.require_enabled()
        return self.store.delete_source(source_id)

    def resolve(self, source_id: int, *, provider: str = "") -> dict[str, Any]:
        """Add the magnet to a Debrid account and unlock its video links."""
        self.require_enabled()
        record = self.store.require_source(source_id)
        provider_name = (
            provider or self.config.provider or "realdebrid"
        ).strip().lower()
        token = str(getattr(self.config, f"{provider_name}_token", "") or "")
        if not token:
            raise SourceValidationError(
                f"aucune clé {provider_name} configurée pour le débridage"
            )
        client = build_provider(
            provider_name,
            token,
            timeout=float(self.config.timeout),
        )
        try:
            resolution = client.resolve(record.magnet_uri)
        finally:
            client.close()
        self.store.replace_files(
            source_id,
            [
                {
                    "index": item.index,
                    "path": item.path,
                    "size_bytes": item.size_bytes,
                    "is_video": True,
                }
                for item in resolution.files
            ],
        )
        self.store.save_links(
            source_id,
            provider_name,
            [item.public() for item in resolution.files],
        )
        return {
            "source_id": source_id,
            "infohash": record.infohash,
            **resolution.public(),
            "files": self.store.get_files(source_id),
        }

    def links(self, source_id: int, *, provider: str = "") -> list[dict[str, Any]]:
        self.require_enabled()
        return self.store.get_links(source_id, provider)

    def collections(self) -> list[dict[str, Any]]:
        self.require_enabled()
        return self.store.list_collections()

    def create_collection(
        self, name: str, description: str = ""
    ) -> tuple[dict[str, Any], bool]:
        self.require_enabled()
        return self.store.create_collection(name, description)

    def add_to_collection(self, collection_id: int, source_id: int) -> bool:
        self.require_enabled()
        return self.store.add_to_collection(collection_id, source_id)

    def remove_from_collection(self, collection_id: int, source_id: int) -> bool:
        self.require_enabled()
        return self.store.remove_from_collection(collection_id, source_id)

    def delete_collection(self, collection_id: int) -> bool:
        self.require_enabled()
        return self.store.delete_collection(collection_id)


__all__ = [
    "DebridError",
    "DebridPending",
    "SourceError",
    "SourceManager",
    "SourceNotFound",
    "SourceValidationError",
]
