"""Minimal Debrid providers used by the native Source Manager.

The endpoint/response handling follows DMM's Real-Debrid, AllDebrid and TorBox
services (AGPL-3.0-only, commit ``8175e547adbc79b1915bbc26120213640ac78346``).
Only the operations DowFlow needs are kept: add a magnet, wait for its file
list, unlock a playable link.  Tokens stay on the server and are never returned
by the API.  See ``NOTICE`` in this package.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

import httpx

from .torrents import is_video_path, to_magnet_uri

DEFAULT_TIMEOUT = 30.0
MAX_FILES = 100
MAX_ERROR_BODY = 300

# Job states shared with the Source Manager's bounded state machine.
STATE_ADDING = "adding"
STATE_MAGNET_CONVERSION = "magnet_conversion"
STATE_WAITING_FILES_SELECTION = "waiting_files_selection"
STATE_SELECTING = "selecting"
STATE_DOWNLOADING = "downloading"
STATE_DOWNLOADED = "downloaded"
STATE_RESOLVING_LINKS = "resolving_links"
STATE_READY = "ready"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"

JOB_STATES = (
    STATE_ADDING,
    STATE_MAGNET_CONVERSION,
    STATE_WAITING_FILES_SELECTION,
    STATE_SELECTING,
    STATE_DOWNLOADING,
    STATE_DOWNLOADED,
    STATE_RESOLVING_LINKS,
    STATE_READY,
    STATE_FAILED,
    STATE_CANCELLED,
)
TERMINAL_STATES = frozenset({STATE_READY, STATE_FAILED, STATE_CANCELLED})


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class DebridError(RuntimeError):
    """A provider refused or could not answer a request."""

    def __init__(
        self,
        message: str,
        *,
        kind: str = "provider",
        status_code: int = 0,
        retry_after: int = 0,
    ):
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code
        self.retry_after = retry_after


class DebridPending(DebridError):
    """The provider accepted the magnet but its files are not ready yet."""

    def __init__(
        self,
        message: str = "contenu encore en préparation",
        retry_after: int = 5,
        *,
        state: str = "",
        job_id: str = "",
    ):
        super().__init__(message, kind="pending", retry_after=retry_after)
        self.state = state
        self.job_id = job_id


@dataclass(frozen=True)
class ResolvedFile:
    """One unlocked file.

    ``index`` is the position in the provider's own file/selection list, never
    a Stremio ``fileIdx``.  ``provider_file_id`` is the provider's identifier;
    the mapping to the BEP-3 index is computed separately and stored.
    """

    index: int
    path: str
    size_bytes: int
    url: str
    provider_file_id: str = ""

    def public(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "provider_file_id": self.provider_file_id,
            "path": self.path,
            "size_bytes": self.size_bytes,
            "url": self.url,
        }


@dataclass(frozen=True)
class ProviderFile:
    """One file as the provider describes it."""

    provider_file_id: str
    path: str
    size_bytes: int
    is_video: bool
    selected: bool = True
    # Provider-hosted link (Real-Debrid/AllDebrid) that must be unrestricted.
    link: str = ""


@dataclass(frozen=True)
class ProviderSnapshot:
    """A provider's current view of one torrent, in job-state vocabulary."""

    state: str
    provider_id: str = ""
    files: tuple[ProviderFile, ...] = field(default_factory=tuple)
    message: str = ""
    retry_after: int = 0
    error_kind: str = ""


@dataclass(frozen=True)
class DebridResolution:
    provider: str
    provider_id: str = ""
    files: tuple[ResolvedFile, ...] = field(default_factory=tuple)

    def public(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "provider_id": self.provider_id,
            "files": [item.public() for item in self.files],
        }


class DebridProvider:
    name = ""
    base_url = ""
    auth_header = "Authorization"
    # A stepwise provider exposes add/snapshot/select/unlock so the Source
    # Manager can persist and resume every phase.  A one-shot provider keeps
    # its historical ``resolve`` and is executed in a single bounded step.
    stepwise = False

    def __init__(
        self,
        token: str,
        *,
        client: httpx.Client | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        self.token = (token or "").strip()
        if not self.token:
            raise DebridError(f"clé {self.name} absente", kind="auth")
        self._owns_client = client is None
        self.client = client or httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": "DowFlow/0.1"},
        )

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def _redact(self, value: Any) -> str:
        """Keep a provider token out of error bodies and API details."""
        text = str(value or "")
        if self.token:
            text = text.replace(self.token, "[redacted]")
        return text

    def _request(
        self,
        method: str,
        url: str,
        *,
        data: Any = None,
        files: Any = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        expected: tuple[int, ...] = (200, 201, 204),
    ) -> httpx.Response:
        merged = {self.auth_header: f"Bearer {self.token}"}
        if headers:
            merged.update(headers)
        try:
            response = self.client.request(
                method,
                url,
                data=data,
                files=files,
                params=params,
                headers=merged,
            )
        except httpx.TimeoutException as exc:
            raise DebridError(
                f"{self.name} : délai dépassé", kind="network"
            ) from exc
        except httpx.HTTPError as exc:
            raise DebridError(f"{self.name} : réseau indisponible", kind="network") from exc

        if response.status_code in {401, 403}:
            raise DebridError(
                f"{self.name} : clé refusée",
                kind="auth",
                status_code=response.status_code,
            )
        if response.status_code == 429:
            retry = response.headers.get("Retry-After", "")
            try:
                retry_after = max(1, min(120, int(float(retry))))
            except (TypeError, ValueError):
                retry_after = 30
            raise DebridError(
                f"{self.name} : limite de débit atteinte",
                kind="rate_limit",
                status_code=429,
                retry_after=retry_after,
            )
        if response.status_code not in expected:
            body = self._redact(response.text[:MAX_ERROR_BODY]).replace("\n", " ").strip()
            raise DebridError(
                f"{self.name} : HTTP {response.status_code}"
                + (f" ({body})" if body else ""),
                status_code=response.status_code,
            )
        return response

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise DebridError("réponse Debrid non JSON") from exc
        if not isinstance(payload, dict):
            raise DebridError("réponse Debrid invalide")
        return payload

    @staticmethod
    def _video(
        index: int,
        path: str,
        size: Any,
        url: str,
        provider_file_id: str = "",
    ) -> ResolvedFile | None:
        if not is_video_path(path):
            return None
        try:
            size_bytes = max(0, int(size or 0))
        except (TypeError, ValueError):
            size_bytes = 0
        return ResolvedFile(
            index=index,
            path=path[:2000],
            size_bytes=size_bytes,
            url=url,
            provider_file_id=provider_file_id,
        )

    def resolve(self, magnet: str, *, max_files: int = MAX_FILES) -> DebridResolution:
        raise NotImplementedError

    def account(self) -> dict[str, Any]:
        """Read-only account check; never adds, selects or unlocks a torrent."""
        raise DebridError(
            f"{self.name} : validation de compte non prise en charge",
            kind="config",
        )

    # ── stepwise contract (Real-Debrid) ────────────────────────────────
    def add_magnet(self, magnet: str) -> str:
        raise NotImplementedError(f"{self.name} ne gère pas l'ajout étape par étape")

    def snapshot(self, provider_id: str) -> ProviderSnapshot:
        raise NotImplementedError(f"{self.name} ne gère pas le suivi étape par étape")

    def select_files(self, provider_id: str) -> None:
        raise NotImplementedError(f"{self.name} ne gère pas la sélection")

    def unlock(
        self, snapshot: ProviderSnapshot, *, max_files: int = MAX_FILES
    ) -> tuple[ResolvedFile, ...]:
        raise NotImplementedError(f"{self.name} ne gère pas le déblocage étape par étape")


class RealDebridProvider(DebridProvider):
    name = "realdebrid"
    base_url = "https://api.real-debrid.com/rest/1.0"
    stepwise = True

    FAILED_STATUSES = frozenset({"magnet_error", "error", "virus", "dead"})

    def add_magnet(self, magnet: str) -> str:
        added = self._json(
            self._request(
                "POST",
                f"{self.base_url}/torrents/addMagnet",
                data={"magnet": to_magnet_uri(magnet)},
                expected=(201,),
            )
        )
        torrent_id = str(added.get("id") or "").strip()
        if not torrent_id:
            raise DebridError("Real-Debrid n'a pas renvoyé d'identifiant")
        return torrent_id

    def account(self) -> dict[str, Any]:
        """Check the configured token through Real-Debrid's read-only /user.

        The response deliberately keeps only non-secret account fields: the
        API token, e-mail address and avatar never reach the API answer.
        """
        payload = self._json(
            self._request("GET", f"{self.base_url}/user")
        )
        premium_seconds = _safe_int(payload.get("premium"))
        return {
            "provider": self.name,
            "username": str(payload.get("username") or "")[:200],
            "account_type": str(payload.get("type") or "")[:40],
            "premium": premium_seconds > 0,
            "premium_seconds": premium_seconds,
            "expiration": str(payload.get("expiration") or "")[:40],
        }

    def snapshot(self, provider_id: str) -> ProviderSnapshot:
        """Read the torrent state without ever selecting files implicitly.

        Real-Debrid answers ``404 parameter_missing`` while a magnet is still
        being converted.  That is a temporary state: it is reported as
        ``magnet_conversion`` so the bounded state machine can retry instead of
        turning it into a provider failure.
        """
        try:
            info = self._json(
                self._request(
                    "GET", f"{self.base_url}/torrents/info/{provider_id}"
                )
            )
        except DebridError as exc:
            if exc.status_code == 404:
                return ProviderSnapshot(
                    STATE_MAGNET_CONVERSION,
                    provider_id,
                    (),
                    "magnet en conversion",
                    5,
                )
            raise

        status = str(info.get("status") or "").strip()
        raw_files = info.get("files")
        files: list[ProviderFile] = []
        if isinstance(raw_files, list):
            for item in raw_files:
                if not isinstance(item, dict):
                    continue
                path = str(item.get("path") or item.get("name") or "")
                files.append(
                    ProviderFile(
                        provider_file_id=str(item.get("id") or ""),
                        path=path,
                        size_bytes=_safe_int(item.get("bytes") or item.get("size")),
                        is_video=is_video_path(path),
                        selected=item.get("selected") == 1,
                    )
                )
        selected = [file for file in files if file.selected]
        raw_links = info.get("links")
        # A string here is an API/proxy failure, never a playable link list.
        raw_links = raw_links if isinstance(raw_links, list) else []
        links = [
            link
            for link in raw_links
            if isinstance(link, str) and link.startswith(("http://", "https://"))
        ]
        # Real-Debrid's ``links`` follow the order of the selected files.  The
        # link is kept on the provider file it belongs to, so the selection
        # order can never be confused with a BEP-3 index.
        if links and selected:
            selected = [
                replace(file, link=links[position])
                if position < len(links)
                else file
                for position, file in enumerate(selected)
            ]

        if status in self.FAILED_STATUSES:
            return ProviderSnapshot(
                STATE_FAILED, provider_id, tuple(selected), status, 0, "provider"
            )
        if status == "waiting_files_selection":
            return ProviderSnapshot(
                STATE_WAITING_FILES_SELECTION, provider_id, tuple(selected), status
            )
        if not selected and files and status == "downloaded":
            # A downloaded torrent without a selected file still needs an
            # explicit selection; never assume Real-Debrid selected it.
            return ProviderSnapshot(
                STATE_WAITING_FILES_SELECTION,
                provider_id,
                tuple(files),
                "waiting_files_selection",
            )
        if status == "downloaded":
            if len(links) < len(selected):
                return ProviderSnapshot(
                    STATE_DOWNLOADING,
                    provider_id,
                    tuple(selected),
                    "liens en préparation",
                    3,
                )
            return ProviderSnapshot(
                STATE_DOWNLOADED, provider_id, tuple(selected), status
            )
        if status in {"magnet_conversion", "queued", ""}:
            return ProviderSnapshot(
                STATE_MAGNET_CONVERSION,
                provider_id,
                tuple(selected),
                status or "en préparation",
                5,
            )
        # downloading, uploading, compressing and any unknown intermediate
        # state stay temporary: they must never become a 502.
        return ProviderSnapshot(
            STATE_DOWNLOADING,
            provider_id,
            tuple(selected),
            status or "en préparation",
            5,
        )

    def select_files(self, provider_id: str) -> None:
        """Select every file, once the provider is ready to accept it."""
        try:
            self._request(
                "POST",
                f"{self.base_url}/torrents/selectFiles/{provider_id}",
                data={"files": "all"},
                # 202 means the files were already selected, which is normal
                # when a job is resumed after a restart.
                expected=(200, 201, 202, 204),
            )
        except DebridError as exc:
            if exc.status_code == 404:
                raise DebridPending(
                    "Real-Debrid : sélection pas encore possible",
                    retry_after=3,
                    state=STATE_WAITING_FILES_SELECTION,
                ) from exc
            raise

    def unlock(
        self, snapshot: ProviderSnapshot, *, max_files: int = MAX_FILES
    ) -> tuple[ResolvedFile, ...]:
        resolved: list[ResolvedFile] = []
        videos = [
            file
            for file in snapshot.files
            if file.selected and file.is_video and file.link
        ]
        for position, item in enumerate(videos[: max(1, min(max_files, MAX_FILES))]):
            unrestricted = self._json(
                self._request(
                    "POST",
                    f"{self.base_url}/unrestrict/link",
                    data={"link": item.link},
                )
            )
            download = str(unrestricted.get("download") or "")
            if not download:
                continue
            path = str(unrestricted.get("filename") or item.path or f"file-{position}")
            file = self._video(
                position,
                path,
                unrestricted.get("filesize") or item.size_bytes,
                download,
                provider_file_id=item.provider_file_id,
            )
            if file:
                resolved.append(file)
        return tuple(resolved)

    def resolve(self, magnet: str, *, max_files: int = MAX_FILES) -> DebridResolution:
        """One-shot compatibility path built on the stepwise operations."""
        provider_id = self.add_magnet(magnet)
        snapshot = self.snapshot(provider_id)
        if snapshot.state == STATE_WAITING_FILES_SELECTION:
            self.select_files(provider_id)
            snapshot = self.snapshot(provider_id)
        if snapshot.state != STATE_DOWNLOADED:
            if snapshot.state == STATE_FAILED:
                raise DebridError(f"Real-Debrid : {snapshot.message or 'échec'}")
            raise DebridPending(
                f"Real-Debrid : {snapshot.message or snapshot.state or 'en attente'}",
                retry_after=snapshot.retry_after or 5,
                state=snapshot.state,
            )
        resolved = self.unlock(snapshot, max_files=max_files)
        if not resolved:
            raise DebridPending("Real-Debrid : aucun fichier vidéo débloqué", retry_after=3)
        return DebridResolution(self.name, provider_id, resolved)


class AllDebridProvider(DebridProvider):
    name = "alldebrid"
    base_url = "https://api.alldebrid.com"

    def _envelope(self, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("status") == "error":
            error = payload.get("error") or {}
            if not isinstance(error, dict):
                error = {}
            message = self._redact(error.get("message") or "erreur AllDebrid")
            code = str(error.get("code") or "")
            kind = "auth" if code.startswith("AUTH") else "provider"
            raise DebridError(f"AllDebrid : {message}", kind=kind)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise DebridError("réponse AllDebrid invalide")
        return data

    def resolve(self, magnet: str, *, max_files: int = MAX_FILES) -> DebridResolution:
        upload = self._envelope(
            self._json(
                self._request(
                    "POST",
                    f"{self.base_url}/v4.1/magnet/upload",
                    data={"magnets[]": to_magnet_uri(magnet)},
                )
            )
        )
        magnets = upload.get("magnets") or []
        if not isinstance(magnets, list) or not magnets:
            raise DebridError("AllDebrid n'a pas renvoyé de magnet")
        first = magnets[0] if isinstance(magnets[0], dict) else {}
        magnet_id = str(first.get("id") or "")
        if not magnet_id:
            raise DebridError("AllDebrid n'a pas renvoyé d'identifiant")

        status_data = self._envelope(
            self._json(
                self._request(
                    "POST",
                    f"{self.base_url}/v4.1/magnet/status",
                    data={"id": magnet_id},
                )
            )
        )
        magnet_status = status_data.get("magnets") or {}
        if isinstance(magnet_status, list):
            magnet_status = magnet_status[0] if magnet_status else {}
        if not isinstance(magnet_status, dict):
            raise DebridError("statut AllDebrid invalide")
        status = str(magnet_status.get("status") or "")
        try:
            status_code = int(magnet_status.get("statusCode") or 0)
        except (TypeError, ValueError) as exc:
            raise DebridError("statut AllDebrid invalide") from exc
        # 4 is Ready and 5 is Upload fail in AllDebrid's documented status
        # table. Do not let 5 fall through to the ready path.
        if status_code >= 5:
            raise DebridError(f"AllDebrid : {status or 'échec du téléchargement'}")
        if status_code != 4 and status.lower() not in {"ready", "completed"}:
            if status_code in {0, 1, 2, 3}:
                raise DebridPending(f"AllDebrid : {status or 'en préparation'}")
            raise DebridError(f"AllDebrid : {status or 'statut inconnu'}")

        files = _flatten_alldebrid_files(magnet_status.get("files") or [])
        videos = [item for item in files if is_video_path(str(item.get("n") or ""))]
        resolved: list[ResolvedFile] = []
        for position, item in enumerate(videos[: max(1, min(max_files, MAX_FILES))]):
            link = str(item.get("l") or "")
            if not link:
                continue
            unlocked = self._envelope(
                self._json(
                    self._request(
                        "POST",
                        f"{self.base_url}/v4.1/link/unlock",
                        data={"link": link},
                    )
                )
            )
            url = str(unlocked.get("link") or "")
            if not url:
                continue
            file = self._video(
                position,
                str(unlocked.get("filename") or item.get("n") or f"file-{position}"),
                unlocked.get("filesize") or item.get("s"),
                url,
                provider_file_id=str(item.get("id") or ""),
            )
            if file:
                resolved.append(file)
        if not resolved:
            raise DebridPending("AllDebrid : aucun fichier vidéo débloqué", retry_after=3)
        return DebridResolution(self.name, magnet_id, tuple(resolved))


def _flatten_alldebrid_files(
    files: list[Any], parent: str = ""
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in files:
        if not isinstance(item, dict):
            continue
        name = str(item.get("n") or "")
        full_path = f"{parent}/{name}" if parent else name
        children = item.get("e")
        if isinstance(children, list) and children:
            result.extend(_flatten_alldebrid_files(children, full_path))
        else:
            result.append({**item, "n": full_path})
    return result


class TorBoxProvider(DebridProvider):
    name = "torbox"
    base_url = "https://api.torbox.app/v1/api"

    def _envelope(self, payload: dict[str, Any]) -> Any:
        if not payload.get("success"):
            error = payload.get("error")
            if isinstance(error, list):
                message = self._redact("; ".join(str(item) for item in error[:3]))
            else:
                message = self._redact(
                    error or payload.get("detail") or "erreur TorBox"
                )
            kind = "auth" if "token" in message.lower() else "provider"
            raise DebridError(f"TorBox : {message[:MAX_ERROR_BODY]}", kind=kind)
        return payload.get("data")

    def resolve(self, magnet: str, *, max_files: int = MAX_FILES) -> DebridResolution:
        created = self._envelope(
            self._json(
                self._request(
                    "POST",
                    f"{self.base_url}/torrents/createtorrent",
                    # TorBox documents multipart/form-data for this endpoint;
                    # a urlencoded body is rejected as a missing magnet.
                    files={"magnet": (None, to_magnet_uri(magnet))},
                )
            )
        )
        if not isinstance(created, dict):
            raise DebridError("TorBox n'a pas renvoyé de torrent")
        torrent_id = created.get("torrent_id") or created.get("queued_id")
        if torrent_id is None:
            raise DebridError("TorBox n'a pas renvoyé d'identifiant")
        info = self._envelope(
            self._json(
                self._request(
                    "GET",
                    f"{self.base_url}/torrents/mylist",
                    params={
                        "id": str(torrent_id),
                        "bypass_cache": "true",
                    },
                )
            )
        )
        if isinstance(info, list):
            info = info[0] if info else {}
        if not isinstance(info, dict):
            raise DebridError("TorBox n'a pas renvoyé de torrent")
        state = str(info.get("download_state") or "")
        files = [item for item in info.get("files") or [] if isinstance(item, dict)]
        if not files:
            raise DebridPending(f"TorBox : {state or 'fichiers indisponibles'}")
        videos = [
            item for item in files if is_video_path(str(item.get("name") or item.get("path") or ""))
        ]
        resolved: list[ResolvedFile] = []
        for position, item in enumerate(videos[: max(1, min(max_files, MAX_FILES))]):
            file_id = item.get("id", position)
            direct = self._envelope(
                self._json(
                    self._request(
                        "GET",
                        f"{self.base_url}/torrents/requestdl",
                        params={
                            "token": self.token,
                            "torrent_id": str(torrent_id),
                            "file_id": str(file_id),
                        },
                    )
                )
            )
            url = direct if isinstance(direct, str) else ""
            if not url:
                continue
            file = self._video(
                int(file_id) if str(file_id).isdigit() else position,
                str(item.get("name") or item.get("path") or f"file-{position}"),
                item.get("size") or item.get("bytes"),
                url,
                provider_file_id=str(file_id),
            )
            if file:
                resolved.append(file)
        if not resolved:
            raise DebridPending(f"TorBox : {state or 'aucun fichier vidéo débloqué'}", retry_after=3)
        return DebridResolution(self.name, str(torrent_id), tuple(resolved))


PROVIDERS = {
    RealDebridProvider.name: RealDebridProvider,
    AllDebridProvider.name: AllDebridProvider,
    TorBoxProvider.name: TorBoxProvider,
}


def build_provider(
    name: str,
    token: str,
    *,
    client: httpx.Client | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> DebridProvider:
    provider_class = PROVIDERS.get((name or "").strip().lower())
    if provider_class is None:
        raise DebridError(
            f"provider Debrid inconnu ({', '.join(PROVIDERS)})", kind="config"
        )
    return provider_class(token, client=client, timeout=timeout)


__all__ = [
    "AllDebridProvider",
    "DebridError",
    "DebridPending",
    "DebridProvider",
    "DebridResolution",
    "JOB_STATES",
    "PROVIDERS",
    "ProviderFile",
    "ProviderSnapshot",
    "RealDebridProvider",
    "ResolvedFile",
    "STATE_ADDING",
    "STATE_CANCELLED",
    "STATE_DOWNLOADED",
    "STATE_DOWNLOADING",
    "STATE_FAILED",
    "STATE_MAGNET_CONVERSION",
    "STATE_READY",
    "STATE_RESOLVING_LINKS",
    "STATE_SELECTING",
    "STATE_WAITING_FILES_SELECTION",
    "TERMINAL_STATES",
    "TorBoxProvider",
    "build_provider",
]
