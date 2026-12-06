"""Native Source Manager: imports, deduplicates, resolves and collects sources."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any

import httpx

from ..delivery.config import SOURCE_DEBRID_PROVIDERS, SourcesConfig
from .debrid import DebridJobRunner, redact_provider_url
from .hashlists import Hashlist, parse_hashlist
from .providers import DebridError, DebridPending, build_provider
from .store import SourceError, SourceNotFound, SourceStore, SourceValidationError
from .torrents import (
    extract_torrent_inputs,
    is_valid_hash,
    is_video_path,
    parse_torrent_metadata,
    select_torrent_file,
    to_magnet_uri,
)


class HashlistIdentifyError(SourceError):
    """DMM's optional hash-to-IMDb lookup failed."""

    def __init__(
        self,
        message: str,
        *,
        kind: str = "upstream",
        status: int | None = None,
    ):
        super().__init__(message)
        self.kind = kind
        self.status = status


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
        self.debrid = DebridJobRunner(self)
        self._hashlist_cache: dict[str, tuple[float, Hashlist]] = {}

    HASHLIST_CACHE_TTL = 300.0
    HASHLIST_CACHE_MAX = 2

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
                "Source Manager désactivé ; ajoute un débrideur centralisé dans la configuration DowFlow"
            )

    def provider_names(self) -> list[str]:
        return list(SOURCE_DEBRID_PROVIDERS)

    def provider_token(self, provider: str) -> str:
        """The one lookup rule for every provider token in the configuration."""
        name = (provider or "").strip().lower()
        return str(getattr(self.config, f"{name}_token", "") or "")

    def configured_providers(self) -> list[str]:
        return [name for name in self.provider_names() if self.provider_token(name)]

    @property
    def dmm_configured(self) -> bool:
        return bool(self.config.dmm_api_key)

    def status(self) -> dict[str, Any]:
        configured = self.configured_providers()
        return {
            "enabled": self.enabled,
            "provider": self.config.provider,
            "providers": self.provider_names(),
            "configured_providers": configured,
            "dmm_configured": self.dmm_configured,
            "jobs": len(self.store.list_jobs()) if self._store is not None or self.enabled else 0,
            "database": str(self.db_path),
            "stats": self.store.stats() if self._store is not None or self.enabled else {
                "sources": 0,
                "files": 0,
                "collections": 0,
                "links": 0,
                "hashlist_items": 0,
                "hashlist_mapped": 0,
            },
        }

    def validate_provider(self, provider: str = "") -> dict[str, Any]:
        """Validate one configured provider without touching torrents or files.

        Only the provider's read-only account endpoint is called.  The store is
        never opened, so a failed token check cannot create or migrate a
        database.
        """
        self.require_enabled()
        name = (provider or self.config.provider or "").strip().lower()
        if name not in SOURCE_DEBRID_PROVIDERS:
            raise SourceValidationError(f"provider Debrid inconnu ({name})")
        token = self.provider_token(name)
        if not token:
            raise SourceValidationError(f"aucune clé {name} configurée")
        client = build_provider(name, token, timeout=float(self.config.timeout))
        try:
            account = client.account()
        finally:
            client.close()
        return {"ok": True, **account}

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
        parsed = parse_torrent_metadata(data)
        provider_name = (provider or self.config.provider or "").strip().lower()
        record, created = self.store.add_source(
            parsed.infohash,
            parsed.magnet_uri,
            display_name=parsed.name,
            provider=provider_name,
            metadata={
                "trackers": list(parsed.trackers),
                "input_kind": "torrent",
                "metadata_source": "torrent",
            },
        )
        record = self.store.apply_metadata(
            record.id,
            name=parsed.name,
            total_size=parsed.total_size,
            files=[file.public() for file in parsed.files],
            metadata={
                "input_kind": "torrent",
                "metadata_source": "torrent",
                "trackers": list(parsed.trackers),
            },
        )
        return {
            **record.public(),
            "files": self.store.get_files(record.id),
            "created": created,
        }

    def apply_metadata(
        self,
        source_id: int,
        payload: dict[str, Any],
        *,
        season: int | None = None,
        episode: int | None = None,
        filename: str = "",
        file_index: int | None = None,
    ) -> dict[str, Any]:
        """Validate a complete worker metadata answer before persisting it.

        The worker response is a hint, never authority: the infohash must match
        the stored source, every physical file is validated locally, and the
        file table is replaced only after a complete answer.
        """
        self.require_enabled()
        record = self.store.require_source(source_id)
        if not isinstance(payload, dict) or payload.get("ok") is False:
            error = payload.get("error") if isinstance(payload, dict) else None
            message = (
                str(error.get("message") or error.get("code") or "métadonnées indisponibles")
                if isinstance(error, dict)
                else "métadonnées indisponibles"
            )
            raise SourceValidationError(message)
        metadata = payload.get("metadata")
        if not isinstance(metadata, dict):
            metadata = payload
        info_hash = str(metadata.get("info_hash") or "").strip().lower()
        if info_hash and info_hash != record.infohash:
            raise SourceValidationError("le hash retourné ne correspond pas à la source")
        raw_files = metadata.get("files")
        if not isinstance(raw_files, list) or not raw_files:
            raise SourceValidationError("aucune liste de fichiers dans les métadonnées")
        if len(raw_files) > 5_000:
            raise SourceValidationError("trop de fichiers dans les métadonnées")
        files: list[dict[str, Any]] = []
        seen_indexes: set[int] = set()
        for item in raw_files:
            if not isinstance(item, dict):
                continue
            try:
                index = int(item.get("file_index", item.get("index", -1)))
                size = int(item.get("size_bytes", item.get("size", 0)))
            except (TypeError, ValueError):
                continue
            path = str(item.get("path") or "").strip()[:2_000]
            if index < 0 or index in seen_indexes or not path:
                continue
            seen_indexes.add(index)
            video = item.get("is_video")
            files.append(
                {
                    "index": index,
                    "path": path,
                    "size_bytes": max(0, size),
                    "is_video": (
                        video if isinstance(video, bool) else is_video_path(path)
                    ),
                }
            )
        if not files:
            raise SourceValidationError("aucun fichier valide dans les métadonnées")
        selected = select_torrent_file(
            files,
            season=season,
            episode=episode,
            filename=filename,
            file_index=file_index,
        )
        if selected is None:
            raise SourceValidationError("aucun fichier vidéo sélectionnable")
        total = metadata.get("total_size")
        try:
            total = max(0, int(total))
        except (TypeError, ValueError):
            total = sum(file["size_bytes"] for file in files)
        name = str(metadata.get("name") or "").strip()
        enrichment: dict[str, Any] = {
            "input_kind": "bep9",
            "metadata_source": "bep9",
        }
        trackers = metadata.get("trackers")
        if isinstance(trackers, list) and trackers:
            enrichment["trackers"] = trackers
        stored = self.store.apply_metadata(
            source_id,
            name=name,
            total_size=total or sum(file["size_bytes"] for file in files),
            files=files,
            metadata=enrichment,
        )
        return {
            **stored.public(),
            "files": self.store.get_files(source_id),
            "selected": selected,
        }

    def _parse_hashlist_cached(self, text: str) -> Hashlist:
        """Parse a large list at most once per TTL for interactive retries."""
        digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
        now = time.monotonic()
        cached = self._hashlist_cache.get(digest)
        if cached is not None and cached[0] > now:
            return cached[1]
        parsed = parse_hashlist(text)
        if len(self._hashlist_cache) >= self.HASHLIST_CACHE_MAX:
            # The oldest entry is the least useful; insertion order is enough.
            self._hashlist_cache.pop(next(iter(self._hashlist_cache)), None)
        self._hashlist_cache[digest] = (now + self.HASHLIST_CACHE_TTL, parsed)
        return parsed

    def clear_hashlist_cache(self) -> None:
        self._hashlist_cache.clear()

    def import_hashlist(
        self,
        text: str,
        *,
        source_url: str = "",
        identify: bool = False,
        client: httpx.Client | None = None,
    ) -> dict[str, Any]:
        """Import a DMM hash list into the additive SQLite store.

        The list is parsed locally and never sent anywhere.  ``identify`` is an
        explicit opt-in for DMM's optional API key lookup; a failure there is
        reported separately and never loses the imported hashes.
        """
        self.require_enabled()
        parsed = self._parse_hashlist_cached(text)
        # A pasted DMM URL is also the stable identity of the list.  Keep the
        # fragment out of the database: the store normalizes it to the URL
        # path, while the fragment may contain the full 12 MiB payload.
        effective_url = source_url.strip() if isinstance(source_url, str) else ""
        if not effective_url:
            candidate = text.strip()
            if candidate.startswith(("http://", "https://")):
                effective_url = candidate
        list_key = self.store.hashlist_key(parsed.title, effective_url)
        result = self.store.import_hashlist_items(
            (
                {
                    "hash": torrent.hash,
                    "filename": torrent.filename,
                    "bytes": torrent.bytes,
                }
                for torrent in parsed.torrents
            ),
            list_title=parsed.title,
            source_url=effective_url,
            list_key=list_key,
        )
        answer: dict[str, Any] = {
            "source": "dmm_hashlist",
            "title": parsed.title,
            "parsed": len(parsed.torrents),
            "list_key": list_key,
            **result,
        }
        if identify and parsed.torrents:
            try:
                answer["identify"] = self.identify_hashlist(client=client)
            except HashlistIdentifyError as exc:
                answer["identify"] = {
                    "ok": False,
                    "kind": exc.kind,
                    "status": exc.status,
                    "message": str(exc),
                }
        return answer

    def identify_hashlist(
        self,
        hashes: list[str] | None = None,
        *,
        limit: int = 500,
        client: httpx.Client | None = None,
    ) -> dict[str, Any]:
        """Resolve imported hashes to IMDb ids through DMM's sponsor API.

        DMM exposes this as ``POST /api/torrents/identify`` behind an active
        sponsor key.  It is optional: without a key the local hash search still
        works, and only media-id lookup for those hashes stays unavailable.
        """
        self.require_enabled()
        if not self.dmm_configured:
            raise HashlistIdentifyError(
                "clé API DMM absente ; le lookup IMDb reste optionnel",
                kind="missing_config",
            )
        normalized: list[str] = []
        if hashes is None:
            normalized = self.store.unmapped_dmm_hashlist(limit=limit)
        else:
            seen: set[str] = set()
            for value in hashes:
                candidate = str(value or "").strip().lower()
                if (
                    len(candidate) == 40
                    and all(character in "0123456789abcdef" for character in candidate)
                    and candidate not in seen
                ):
                    seen.add(candidate)
                    normalized.append(candidate)
            normalized = normalized[:500]
        if not normalized:
            return {
                "ok": True,
                "requested": 0,
                "identified": 0,
                "unknown": 0,
                "message": "aucun hash non identifié",
            }

        owns_client = client is None
        http = client or httpx.Client(
            timeout=httpx.Timeout(float(self.config.dmm_timeout)),
            follow_redirects=False,
            trust_env=False,
        )
        identified = 0
        try:
            for offset in range(0, len(normalized), 500):
                chunk = normalized[offset : offset + 500]
                try:
                    response = http.post(
                        f"{self.config.dmm_api_url.rstrip('/')}/api/torrents/identify",
                        json={"hashes": chunk},
                        headers={
                            "x-api-key": self.config.dmm_api_key,
                            "Accept": "application/json",
                        },
                    )
                except httpx.TimeoutException as exc:
                    raise HashlistIdentifyError(
                        "DMM identify : délai dépassé", kind="timeout"
                    ) from exc
                except httpx.HTTPError as exc:
                    raise HashlistIdentifyError(
                        "DMM identify : erreur réseau", kind="network_error"
                    ) from exc
                if response.status_code in {401, 403}:
                    raise HashlistIdentifyError(
                        "DMM identify : clé API refusée",
                        kind="auth",
                        status=response.status_code,
                    )
                if response.status_code == 429:
                    raise HashlistIdentifyError(
                        "DMM identify : limite de débit atteinte",
                        kind="rate_limit",
                        status=429,
                    )
                if response.status_code >= 400:
                    raise HashlistIdentifyError(
                        f"DMM identify : HTTP {response.status_code}",
                        kind="http_error",
                        status=response.status_code,
                    )
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise HashlistIdentifyError(
                        "DMM identify : réponse JSON invalide",
                        kind="invalid_response",
                    ) from exc
                identities = payload.get("identities") if isinstance(payload, dict) else None
                if not isinstance(identities, dict):
                    raise HashlistIdentifyError(
                        "DMM identify : réponse sans identities",
                        kind="invalid_response",
                    )
                for raw_hash, identity in identities.items():
                    if not isinstance(raw_hash, str) or not isinstance(identity, dict):
                        continue
                    imdb_id = str(identity.get("imdbId") or "").strip()
                    if not imdb_id.startswith("tt") or not imdb_id[2:].isdigit():
                        continue
                    year = identity.get("year")
                    try:
                        year = int(year) if year is not None else None
                    except (TypeError, ValueError):
                        year = None
                    if self.store.set_dmm_identity(
                        raw_hash,
                        imdb_id,
                        title=str(identity.get("title") or ""),
                        year=year,
                    ):
                        identified += 1
        finally:
            if owns_client:
                http.close()
        return {
            "ok": True,
            "requested": len(normalized),
            "identified": identified,
            "unknown": max(0, len(normalized) - identified),
        }

    def search_hashlist(
        self,
        *,
        info_hash: str = "",
        imdb_id: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        self.require_enabled()
        return self.store.list_dmm_hashlist(
            info_hash=info_hash, imdb_id=imdb_id, limit=limit
        )

    def list_hashlists(self) -> list[dict[str, Any]]:
        self.require_enabled()
        return self.store.list_hashlists()

    def delete_hashlist(
        self,
        *,
        list_key: str = "",
        title: str = "",
        source_url: str = "",
    ) -> dict[str, Any]:
        """Delete an imported list and make its orphaned hashes unsearchable."""
        self.require_enabled()
        key = str(list_key or "").strip()
        if not key:
            key = self.store.hashlist_key(title, source_url)
        if not key:
            raise SourceValidationError("list_key, titre ou URL de liste requis")
        removed = self.store.delete_hashlist(list_key=key, list_title=title)
        return {"deleted": removed, "list_key": key}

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
        files = self.store.get_files(source_id)
        requested = record.metadata.get("selected_file_index")
        try:
            requested_index = int(requested) if requested is not None else None
        except (TypeError, ValueError):
            requested_index = None
        if requested_index is not None:
            selected = select_torrent_file(files, file_index=requested_index)
            # An explicit choice is a promise to the player: never replace a
            # disappeared file with another episode just because it is larger.
            if selected is None or selected.get("reason") != "requested":
                selected = None
        else:
            selected = select_torrent_file(files)
        return {
            **record.public(),
            "files": files,
            "links": self.links(source_id),
            "provider_files": self.provider_files(source_id),
            "debrid_job": self.debrid.public_job(self.debrid.current(source_id)),
            "collections": self.store.collections_for_source(source_id),
            # Keep one source of truth for the Streaming Server file index;
            # the UI can show the same choice without duplicating the rules.
            "selected": selected,
        }

    def select_file(self, source_id: int, file_index: int) -> dict[str, Any]:
        """Persist an explicit file selection and return the refreshed source."""
        self.require_enabled()
        self.store.set_selected_file(source_id, file_index)
        return self.get_source(source_id)

    def selection_for_hash(
        self,
        infohash: str,
        *,
        season: int | None = None,
        episode: int | None = None,
        filename: str = "",
    ) -> dict[str, Any] | None:
        """Resolve the BEP-3 file the stream for ``infohash`` must use.

        This is the read-only bridge the engine calls while it builds streams.
        It never writes: an explicit choice stays exactly as the user made it,
        an unknown hash is simply absent, and a choice whose file disappeared
        is reported as ``invalid`` instead of being replaced by another file.
        """
        if not self.enabled:
            return None
        normalized = (infohash or "").strip().lower()
        if not is_valid_hash(normalized):
            return None
        record = self.store.find_source_by_hash(normalized)
        if record is None:
            return None
        files = self.store.get_files(record.id)
        requested = record.metadata.get("selected_file_index")
        try:
            requested_index = int(requested) if requested is not None else None
        except (TypeError, ValueError):
            requested_index = None
        explicit = requested_index is not None
        if explicit:
            selected = select_torrent_file(files, file_index=requested_index)
            # ``None`` is deliberate: the player must not be handed a
            # different file when the chosen one vanished.
            valid = selected is not None and selected.get("reason") == "requested"
        else:
            selected = select_torrent_file(
                files, season=season, episode=episode, filename=filename
            )
            valid = selected is not None
        file_index = selected["index"] if valid and selected is not None else None
        return {
            "info_hash": normalized,
            "source_id": record.id,
            "display_name": record.display_name or normalized,
            "size_bytes": record.size_bytes,
            "files": files,
            "metadata_source": str(record.metadata.get("metadata_source") or ""),
            "file_index": file_index,
            "origin": (
                ("explicit" if explicit else "automatic")
                if file_index is not None
                else None
            ),
            "explicit": explicit,
            "invalid": explicit and not valid,
            "selected": selected if valid else None,
            # A Debrid link is only offered for this exact BEP-3 index; the
            # engine keeps the torrent stream when it is absent or expired.
            "debrid": (
                self._debrid_for(record, file_index)
                if file_index is not None
                else None
            ),
        }

    def _debrid_for(self, record, file_index: int) -> dict[str, Any] | None:
        """Resolve one confirmed, unexpired provider link for a BEP-3 index."""
        preferred = (record.provider or self.config.provider or "").strip().lower()
        link = self.store.best_debrid_link(
            record.id, int(file_index), preferred=preferred
        )
        if link is None:
            return None
        token = self.provider_token(link["provider"])
        url, redacted = redact_provider_url(link["url"], token)
        if redacted or not url.startswith(("http://", "https://")):
            # A URL carrying the provider token is never exposed or served.
            return {
                "valid": False,
                "provider": link["provider"],
                "file_index": int(file_index),
                "reason": "lien contenant un jeton provider",
            }
        return {
            "valid": True,
            "provider": link["provider"],
            "file_index": int(file_index),
            "url": url,
            "path": link.get("path") or "",
            "size_bytes": int(link.get("size_bytes") or 0),
            "expires_at": link.get("expires_at") or "",
        }

    def hash_references(self, infohash: str) -> dict[str, int]:
        """Rows that still make ``infohash`` playable inside DowFlow."""
        self.require_enabled()
        return self.store.hash_references(infohash)

    def delete_source(self, source_id: int) -> bool:
        self.require_enabled()
        # The job row is cascaded with the source; cancelling first keeps any
        # in-flight state machine from reporting a provider success for it.
        self.debrid.cancel(source_id)
        return self.store.delete_source(source_id)

    def resolve(self, source_id: int, *, provider: str = "") -> dict[str, Any]:
        """Advance the bounded Debrid job for one source.

        ``source_files`` is never written here: the BEP-3 list stays the only
        authority for ``fileIdx``.  Provider files and links are stored apart
        with their explicit mapping.
        """
        self.require_enabled()
        provider_name = (
            provider or self.config.provider or "realdebrid"
        ).strip().lower()
        return self.debrid.resolve(source_id, provider_name)

    def map_provider_file(
        self,
        source_id: int,
        *,
        provider: str,
        provider_file_id: str,
        file_index: int,
    ) -> dict[str, Any]:
        """Bind an ambiguous/unmatched provider file to a BEP-3 index."""
        self.require_enabled()
        provider_name = (provider or self.config.provider or "").strip().lower()
        if not provider_name:
            raise SourceValidationError("provider requis")
        files = self.store.get_provider_files(source_id, provider_name)
        target = next(
            (
                item
                for item in files
                if item["provider_file_id"] == str(provider_file_id)
            ),
            None,
        )
        if target is None:
            raise SourceValidationError("fichier provider introuvable")
        if not target["url"]:
            raise SourceValidationError(
                "ce fichier provider n'a pas de lien débloqué"
            )
        entry = self.store.set_provider_file_mapping(
            source_id,
            provider_name,
            str(provider_file_id),
            int(file_index),
            url=target["url"],
        )
        return {
            "source_id": source_id,
            "provider": provider_name,
            "file": entry,
        }

    def links(self, source_id: int, *, provider: str = "") -> list[dict[str, Any]]:
        self.require_enabled()
        result: list[dict[str, Any]] = []
        for link in self.store.get_links(source_id, provider):
            token = self.provider_token(link["provider"])
            url, redacted = redact_provider_url(link["url"], token)
            result.append({**link, "url": url, "redacted": redacted})
        return result

    def provider_files(
        self, source_id: int, provider: str = ""
    ) -> list[dict[str, Any]]:
        """Provider file inventory with token-bearing URLs redacted."""
        self.require_enabled()
        result: list[dict[str, Any]] = []
        for item in self.store.get_provider_files(source_id, provider):
            token = self.provider_token(item["provider"])
            url, redacted = redact_provider_url(item["url"], token)
            result.append({**item, "url": url, "redacted": redacted})
        return result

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
    "HashlistIdentifyError",
    "SourceError",
    "SourceManager",
    "SourceNotFound",
    "SourceValidationError",
]
