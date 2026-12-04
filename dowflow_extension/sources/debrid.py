"""Bounded Debrid resolution jobs owned by the Source Manager.

The Source Manager already owns sources and their resolution; this module adds
a small state machine on top of the provider clients instead of a second
library or a background service.  One job exists per ``(source, provider)``:

    adding -> magnet_conversion -> waiting_files_selection -> selecting
           -> downloading -> downloaded -> resolving_links -> ready

``failed`` and ``cancelled`` are terminal.  Every provider operation is
persisted before the next one, so a restart resumes the existing provider
torrent instead of adding the magnet again.  A request performs a bounded
number of steps and then answers ``409`` with ``Retry-After`` while the content
is still being prepared; a temporary provider state never becomes a 502.
"""

from __future__ import annotations

import calendar
import time
import uuid
from typing import TYPE_CHECKING, Any

from .mapping import CONFIRMED_MATCHES, map_provider_files
from .providers import (
    STATE_ADDING,
    STATE_CANCELLED,
    STATE_DOWNLOADED,
    STATE_DOWNLOADING,
    STATE_FAILED,
    STATE_MAGNET_CONVERSION,
    STATE_READY,
    STATE_RESOLVING_LINKS,
    STATE_SELECTING,
    STATE_WAITING_FILES_SELECTION,
    TERMINAL_STATES,
    DebridError,
    DebridPending,
    ProviderFile,
    ProviderSnapshot,
    ResolvedFile,
    build_provider,
)
from .store import SourceNotFound, SourceValidationError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .manager import SourceManager

MAX_ATTEMPTS = 40
MAX_STEPS_PER_CALL = 8
MAX_JOB_AGE = 86400.0
BACKOFF_START = 3
BACKOFF_MAX = 60


def _epoch(value: str) -> float:
    """Parse the ISO timestamps stored by ``SourceStore``."""
    try:
        return float(calendar.timegm(time.strptime(value, "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError):
        return 0.0


def redact_provider_url(url: str, token: str) -> tuple[str, bool]:
    """Remove a provider token embedded in a download URL.

    TorBox returns a URL carrying its API key as a query parameter.  Such a URL
    must never reach an API response, a log or a Stremio stream; it is reported
    as redacted and is not usable for playback until a local proxy exists.
    """
    text = str(url or "")
    secret = str(token or "")
    if secret and secret in text:
        return text.replace(secret, "[redacted]"), True
    return text, False


class DebridJobRunner:
    def __init__(self, manager: "SourceManager") -> None:
        self.manager = manager

    @property
    def store(self):
        return self.manager.store

    @property
    def config(self):
        return self.manager.config

    def token(self, provider: str) -> str:
        return str(
            getattr(self.config, f"{(provider or '').strip().lower()}_token", "") or ""
        )

    def current(self, source_id: int, provider: str = "") -> dict[str, Any] | None:
        if provider:
            return self.store.find_job(source_id, provider)
        jobs = self.store.list_jobs(source_id)
        return jobs[0] if jobs else None

    # ── public API ─────────────────────────────────────────────────────
    def resolve(self, source_id: int, provider: str) -> dict[str, Any]:
        provider_name = (provider or "").strip().lower()
        job = self._get_or_create(source_id, provider_name)
        if job["state"] == STATE_READY:
            return self._result(job)

        steps = 0
        while steps < MAX_STEPS_PER_CALL:
            steps += 1
            job = self.advance(job["id"])
            if job["state"] == STATE_READY:
                return self._result(job)
            if job["state"] in {STATE_FAILED, STATE_CANCELLED}:
                raise DebridError(
                    job["message"] or "débridage échoué",
                    kind=job["error_kind"] or "provider",
                    retry_after=job["retry_after"],
                )
            if job["retry_after"] > 0:
                if job["error_kind"] == "rate_limit":
                    raise DebridError(
                        job["message"] or "limite de débit atteinte",
                        kind="rate_limit",
                        retry_after=job["retry_after"],
                    )
                break

        raise DebridPending(
            job["message"] or "débridage en cours",
            retry_after=job["retry_after"] or 5,
            state=job["state"],
            job_id=job["id"],
        )

    def advance(self, job_id: str) -> dict[str, Any]:
        """Run at most one persisted provider step."""
        job = self.store.get_job(job_id)
        if job is None:
            # The source (and its cascaded job) was deleted mid-flight.
            return {
                "id": job_id,
                "source_id": 0,
                "provider": "",
                "provider_id": "",
                "state": STATE_CANCELLED,
                "attempts": 0,
                "wait_until": 0.0,
                "retry_after": 0,
                "message": "source supprimée",
                "error_kind": "cancelled",
                "created_at": "",
                "updated_at": "",
            }
        if job["state"] in TERMINAL_STATES:
            return job
        # Only one request may advance a job.  A second request sees the lease
        # and returns the persisted state without calling the provider.
        claimed = self.store.claim_job(job["id"])
        if claimed is None:
            current = self.store.get_job(job["id"])
            if current is None:
                return {
                    **job,
                    "state": STATE_CANCELLED,
                    "message": "source supprimée",
                    "error_kind": "cancelled",
                    "wait_until": 0.0,
                    "retry_after": 0,
                }
            # Another request holds the lease, or the job is not due yet.
            return current
        job = claimed
        try:
            record = self.store.require_source(job["source_id"])
        except SourceNotFound:
            self.store.delete_job(job["id"])
            return {
                **job,
                "state": STATE_CANCELLED,
                "message": "source supprimée",
                "error_kind": "cancelled",
                "wait_until": 0.0,
                "retry_after": 0,
            }

        if not self.token(job["provider"]):
            return self._fail(job, f"clé {job['provider']} absente", "config")
        if job["attempts"] >= MAX_ATTEMPTS or self._too_old(job):
            return self._fail(job, "délai de débridage dépassé", "timeout")

        client = build_provider(
            job["provider"],
            self.token(job["provider"]),
            timeout=float(self.config.timeout),
        )
        try:
            return self._step(client, job, record)
        except DebridPending as exc:
            return self._retry(
                job,
                str(exc),
                exc.retry_after or 5,
                exc.state or job["state"],
                kind="pending",
            )
        except DebridError as exc:
            return self._handle_error(job, exc)
        except BaseException:
            # Release the lease so a programming error cannot block the job
            # for its whole lease; the error itself stays visible.
            self.store.save_job({**job, "wait_until": 0})
            raise
        finally:
            client.close()

    def cancel(self, source_id: int, provider: str = "") -> dict[str, Any] | None:
        job = self.current(source_id, provider)
        if job is None or job["state"] in TERMINAL_STATES:
            return job
        return self.store.save_job(
            {
                **job,
                "state": STATE_CANCELLED,
                "message": "job annulé",
                "error_kind": "cancelled",
                "wait_until": 0,
            }
        )

    def public_job(self, job: dict[str, Any] | None) -> dict[str, Any] | None:
        if job is None:
            return None
        return {
            key: job.get(key)
            for key in (
                "id",
                "source_id",
                "provider",
                "state",
                "attempts",
                "retry_after",
                "message",
                "error_kind",
                "created_at",
                "updated_at",
            )
        }

    # ── state machine ──────────────────────────────────────────────────
    def _step(self, client, job: dict[str, Any], record) -> dict[str, Any]:
        state = job["state"]
        provider_name = job["provider"]

        if not getattr(client, "stepwise", False):
            # AllDebrid and TorBox are not integrated in B2.1a: they keep their
            # historical single-call flow instead of the provider-id machine.
            return self._one_shot(client, job, record)

        if state == STATE_ADDING:
            if job["provider_id"]:
                # Resumed after a restart between add and the first poll.
                return self._save(
                    job,
                    state=STATE_MAGNET_CONVERSION,
                    retry_after=0,
                    message="magnet déjà ajouté",
                )
            provider_id = client.add_magnet(record.magnet_uri)
            return self._save(
                job,
                state=STATE_MAGNET_CONVERSION,
                provider_id=provider_id,
                retry_after=0,
                message="magnet ajouté",
            )

        if not job["provider_id"]:
            return self._fail(job, "identifiant provider absent", "provider")

        snapshot = client.snapshot(job["provider_id"])
        if snapshot.state == STATE_FAILED:
            return self._fail(
                job,
                f"{provider_name} : {snapshot.message or 'échec'}",
                snapshot.error_kind or "provider",
            )
        if snapshot.state == STATE_WAITING_FILES_SELECTION:
            client.select_files(job["provider_id"])
            return self._save(
                job,
                state=STATE_SELECTING,
                retry_after=max(1, snapshot.retry_after or 1),
                message="sélection des fichiers",
            )
        if snapshot.state == STATE_MAGNET_CONVERSION:
            return self._save(
                job,
                state=STATE_MAGNET_CONVERSION,
                retry_after=snapshot.retry_after or 5,
                message=snapshot.message or "magnet en conversion",
            )
        if snapshot.state == STATE_DOWNLOADED:
            if state == STATE_RESOLVING_LINKS:
                unlocked = client.unlock(snapshot)
                return self._finish(job, record, snapshot, unlocked)
            if state == STATE_DOWNLOADED:
                # Persist the phase before the unlock calls: a crash here
                # resumes by polling once more, never by re-adding the magnet.
                return self._save(
                    job,
                    state=STATE_RESOLVING_LINKS,
                    retry_after=0,
                    message="déblocage des liens",
                )
            return self._save(
                job,
                state=STATE_DOWNLOADED,
                retry_after=0,
                message="fichiers prêts",
            )
        # downloading and every documented intermediate state stay temporary.
        return self._save(
            job,
            state=STATE_DOWNLOADING,
            retry_after=snapshot.retry_after or 5,
            message=snapshot.message or "téléchargement",
        )

    def _one_shot(self, client, job: dict[str, Any], record) -> dict[str, Any]:
        """AllDebrid and TorBox keep their historical single-call flow."""
        resolution = client.resolve(record.magnet_uri)
        files = tuple(
            ProviderFile(
                provider_file_id=file.provider_file_id or f"pos:{file.index}",
                path=file.path,
                size_bytes=file.size_bytes,
                is_video=True,
            )
            for file in resolution.files
        )
        snapshot = ProviderSnapshot(
            STATE_DOWNLOADED, resolution.provider_id, files
        )
        return self._finish(job, record, snapshot, resolution.files)

    def _finish(
        self,
        job: dict[str, Any],
        record,
        snapshot: ProviderSnapshot,
        unlocked: tuple[ResolvedFile, ...] | list[ResolvedFile],
    ) -> dict[str, Any]:
        """Map provider files to BEP-3 indexes and persist only that mapping."""
        by_id = {
            file.provider_file_id: file
            for file in unlocked
            if file.provider_file_id
        }
        by_position = {file.index: file for file in unlocked}
        provider_files: list[dict[str, Any]] = []
        for position, file in enumerate(snapshot.files):
            if not file.selected:
                continue
            unlocked_file = by_id.get(file.provider_file_id) or by_position.get(position)
            provider_files.append(
                {
                    "provider_file_id": file.provider_file_id or f"pos:{position}",
                    "path": file.path,
                    "size_bytes": file.size_bytes,
                    "url": unlocked_file.url if unlocked_file else "",
                    "expires_at": 0.0,
                }
            )
        known = {entry["provider_file_id"] for entry in provider_files}
        for position, file in enumerate(unlocked):
            provider_file_id = file.provider_file_id or f"pos:{position}"
            if provider_file_id in known:
                continue
            provider_files.append(
                {
                    "provider_file_id": provider_file_id,
                    "path": file.path,
                    "size_bytes": file.size_bytes,
                    "url": file.url,
                    "expires_at": 0.0,
                }
            )

        bep3_files = self.store.get_files(record.id)
        mappings = map_provider_files(bep3_files, provider_files)
        entries: list[dict[str, Any]] = []
        for mapping, file in zip(mappings, provider_files):
            entries.append(
                {
                    "provider_file_id": mapping.provider_file_id,
                    "path": mapping.path,
                    "size_bytes": mapping.size_bytes,
                    "bep3_index": mapping.bep3_index,
                    "mapping": mapping.kind,
                    "reason": mapping.reason,
                    "url": file["url"],
                    "expires_at": file["expires_at"],
                }
            )

        # An explicit user mapping wins over a computed duplicate.
        explicit_indexes = {
            entry["bep3_index"]
            for entry in entries
            if entry["mapping"] == "explicit" and entry["bep3_index"] is not None
        }
        for entry in entries:
            if (
                entry["mapping"] != "explicit"
                and entry["bep3_index"] in explicit_indexes
            ):
                entry["bep3_index"] = None
                entry["mapping"] = "ambiguous"
                entry["reason"] = "index déjà associé explicitement"

        self.store.save_provider_files(
            record.id, job["provider"], entries, replace=True
        )
        confirmed = [
            entry
            for entry in entries
            if entry["bep3_index"] is not None
            and entry["url"]
            and entry["mapping"] in CONFIRMED_MATCHES
        ]
        if confirmed:
            self.store.save_links(
                record.id,
                job["provider"],
                [
                    {
                        "index": entry["bep3_index"],
                        "provider_file_id": entry["provider_file_id"],
                        "path": entry["path"],
                        "size_bytes": entry["size_bytes"],
                        "url": entry["url"],
                        "expires_at": entry["expires_at"],
                    }
                    for entry in confirmed
                ],
            )

        if not any(entry["url"] for entry in entries):
            return self._fail(job, "aucun lien vidéo débloqué", "provider")
        if not confirmed:
            # A link that cannot be tied to an authoritative BEP-3 index must
            # not be served: the user has to choose the file explicitly.
            return self._fail(
                job,
                "liens obtenus mais aucun fichier BEP-3 associé ; "
                "une sélection explicite est requise",
                "mapping",
            )
        return self._save(
            job,
            state=STATE_READY,
            retry_after=0,
            message=f"{len(confirmed)} lien(s) associé(s)",
            error_kind="",
        )

    # ── persistence helpers ───────────────────────────────────────────
    def _get_or_create(self, source_id: int, provider: str) -> dict[str, Any]:
        self.manager.require_enabled()
        self.store.require_source(source_id)
        if not self.token(provider):
            raise SourceValidationError(
                f"aucune clé {provider} configurée pour le débridage"
            )
        existing = self.store.find_job(source_id, provider)
        if existing is not None and existing["state"] not in TERMINAL_STATES:
            # Resume the persisted provider torrent: never add it a second time.
            return existing
        if (
            existing is not None
            and existing["state"] == STATE_READY
            and self._has_usable_link(source_id, provider)
        ):
            return existing
        job_id = existing["id"] if existing is not None else uuid.uuid4().hex
        return self.store.save_job(
            {
                "id": job_id,
                "source_id": int(source_id),
                "provider": provider,
                "provider_id": "",
                "state": STATE_ADDING,
                "attempts": 0,
                "wait_until": 0,
                "message": "ajout du magnet",
                "error_kind": "",
            }
        )

    def _has_usable_link(self, source_id: int, provider: str) -> bool:
        for file in self.store.get_provider_files(source_id, provider):
            if file["confirmed"] and file["url"]:
                expiry = file.get("expires_at") or ""
                if not expiry or _epoch(expiry) > time.time():
                    return True
        return False

    # Phases that must move quickly.  Repeating the same one is a stall and is
    # bounded by MAX_ATTEMPTS; a download is not, only by MAX_JOB_AGE.
    STALL_PRONE = frozenset(
        {STATE_MAGNET_CONVERSION, STATE_WAITING_FILES_SELECTION, STATE_SELECTING}
    )

    def _save(self, job: dict[str, Any], **changes: Any) -> dict[str, Any]:
        retry_after = changes.pop("retry_after", 0)
        new_state = str(changes.get("state", job["state"]))
        attempts = 0
        if new_state == job["state"] and new_state in self.STALL_PRONE:
            attempts = int(job.get("attempts") or 0) + 1
        payload = {
            **job,
            **changes,
            "attempts": attempts,
            "wait_until": (
                time.time() + float(retry_after) if retry_after else 0.0
            ),
        }
        return self.store.save_job(payload)

    def _retry(
        self,
        job: dict[str, Any],
        message: str,
        retry_after: int,
        state: str,
        *,
        kind: str,
    ) -> dict[str, Any]:
        attempts = int(job.get("attempts") or 0) + 1
        if attempts >= MAX_ATTEMPTS:
            return self._fail(job, f"{message} (tentatives épuisées)", kind)
        delay = max(1, min(BACKOFF_MAX, int(retry_after or BACKOFF_START)))
        return self.store.save_job(
            {
                **job,
                "state": state,
                "attempts": attempts,
                "wait_until": time.time() + delay,
                "message": message[:500],
                "error_kind": kind,
            }
        )

    def _handle_error(self, job: dict[str, Any], exc: DebridError) -> dict[str, Any]:
        kind = str(getattr(exc, "kind", "") or "provider")
        if kind in {"auth", "config"}:
            return self._fail(job, str(exc), kind)
        if kind == "rate_limit":
            # Respect Retry-After exactly; the state is unchanged.
            attempts = int(job.get("attempts") or 0) + 1
            return self.store.save_job(
                {
                    **job,
                    "attempts": attempts,
                    "wait_until": time.time() + max(1, int(exc.retry_after or 30)),
                    "message": str(exc)[:500],
                    "error_kind": "rate_limit",
                }
            )
        if kind == "network":
            attempts = int(job.get("attempts") or 0) + 1
            if attempts >= MAX_ATTEMPTS:
                return self._fail(job, f"{exc} (tentatives épuisées)", "network")
            delay = min(
                BACKOFF_MAX, BACKOFF_START * (2 ** min(attempts, 4))
            )
            return self.store.save_job(
                {
                    **job,
                    "attempts": attempts,
                    "wait_until": time.time() + delay,
                    "message": str(exc)[:500],
                    "error_kind": "network",
                }
            )
        if kind in {"pending", "timeout"}:
            return self._retry(
                job,
                str(exc),
                int(getattr(exc, "retry_after", 0) or 5),
                job["state"],
                kind=kind,
            )
        return self._fail(job, str(exc), kind or "provider")

    def _fail(self, job: dict[str, Any], message: str, kind: str) -> dict[str, Any]:
        return self.store.save_job(
            {
                **job,
                "state": STATE_FAILED,
                "attempts": int(job.get("attempts") or 0) + 1,
                "wait_until": 0,
                "message": message[:500],
                "error_kind": kind[:40],
            }
        )

    @staticmethod
    def _too_old(job: dict[str, Any]) -> bool:
        created = _epoch(str(job.get("created_at") or ""))
        return bool(created) and (time.time() - created) > MAX_JOB_AGE

    def _result(self, job: dict[str, Any]) -> dict[str, Any]:
        record = self.store.require_source(job["source_id"])
        provider_files = self.manager.provider_files(record.id, job["provider"])
        token = self.token(job["provider"])
        links: list[dict[str, Any]] = []
        for link in self.store.get_links(record.id, job["provider"]):
            url, redacted = redact_provider_url(link["url"], token)
            links.append({**link, "url": url, "redacted": redacted})
        mapped = [item for item in provider_files if item["file_index"] is not None]
        return {
            "source_id": record.id,
            "infohash": record.infohash,
            "provider": job["provider"],
            "provider_id": job["provider_id"],
            "state": job["state"],
            "job_id": job["id"],
            "files": self.store.get_files(record.id),
            "provider_files": provider_files,
            "links": links,
            "mapping": {
                "mapped": mapped,
                "ambiguous": [
                    item for item in provider_files if item["mapping"] == "ambiguous"
                ],
                "unmatched": [
                    item for item in provider_files if item["mapping"] == "unmatched"
                ],
            },
        }


__all__ = [
    "DebridJobRunner",
    "MAX_ATTEMPTS",
    "redact_provider_url",
]
