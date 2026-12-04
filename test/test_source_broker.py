"""SourceBroker: process lifecycle, timeouts, crashes and safety limits.

Every scenario owns its broker inside a single asyncio loop: on Windows a
subprocess transport belongs to the loop that created it.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from dowflow_extension.worker.broker import (
    SourceBroker,
    SourceBrokerError,
    find_worker_binary,
    redact,
)

WORKER = Path(__file__).resolve().parent / "fixtures" / "fake_mediafusion_worker.py"


def command() -> list[str]:
    return [sys.executable, str(WORKER)]


def test_lazy_start_reuses_one_process() -> None:
    async def scenario():
        broker = SourceBroker(command=command())
        try:
            before = broker.status()
            await broker.ping()
            first = broker.status()
            await broker.ping()
            return before, first, broker.status()
        finally:
            await broker.aclose()

    before, first, second = asyncio.run(scenario())
    assert before["state"] == "stopped"
    assert before["pid"] is None
    assert before["available"] is True
    assert first["state"] == "running"
    assert first["pid"] == second["pid"]
    assert first["restarts"] == 0


def test_noise_on_stdout_is_ignored() -> None:
    async def scenario():
        broker = SourceBroker(command=command())
        try:
            return await broker.request({"op": "search", "source": "noise"})
        finally:
            await broker.aclose()

    answer = asyncio.run(scenario())
    assert answer["ok"] is True
    assert answer["streams"][0]["info_hash"] == "a" * 40


def test_timeout_kills_the_process() -> None:
    async def scenario():
        broker = SourceBroker(command=command())
        try:
            try:
                await broker.request({"op": "search", "source": "slow"}, timeout=0.3)
            except SourceBrokerError as exc:
                return exc, broker.status()
            raise AssertionError("le timeout aurait dû lever")
        finally:
            await broker.aclose()

    error, status = asyncio.run(scenario())
    assert error.kind == "timeout"
    assert status["state"] == "stopped"


def test_crash_is_detected_and_restart_works() -> None:
    async def scenario():
        broker = SourceBroker(command=command(), restart_backoff=0)
        try:
            try:
                await broker.request({"op": "search", "source": "crash"}, timeout=5)
            except SourceBrokerError as exc:
                crash = exc
            else:
                raise AssertionError("le crash aurait dû lever")
            await broker.ping()
            return crash, broker.status()
        finally:
            await broker.aclose()

    crash, status = asyncio.run(scenario())
    assert crash.kind == "crash"
    assert status["state"] == "running"
    assert status["restarts"] == 1


def test_metadata_works_after_a_worker_crash() -> None:
    async def scenario():
        broker = SourceBroker(command=command(), restart_backoff=0)
        try:
            try:
                await broker.request({"op": "search", "source": "crash"}, timeout=5)
            except SourceBrokerError:
                pass
            else:
                raise AssertionError("le crash aurait dû lever")
            answer = await broker.request({"op": "metadata", "info_hash": "a" * 40})
            return answer, broker.status()
        finally:
            await broker.aclose()

    answer, status = asyncio.run(scenario())
    assert answer["ok"] is True
    assert answer["metadata"]["files"][0]["index"] == 0
    assert status["state"] == "running"
    assert status["restarts"] == 1


def test_restart_budget_stops_the_loop() -> None:
    async def scenario():
        broker = SourceBroker(command=command(), restart_backoff=0, max_restarts=2)
        kinds = []
        try:
            for _ in range(4):
                try:
                    await broker.request({"op": "search", "source": "crash"}, timeout=5)
                except SourceBrokerError as exc:
                    kinds.append(exc.kind)
            return kinds
        finally:
            await broker.aclose()

    kinds = asyncio.run(scenario())
    assert kinds[:3] == ["crash", "crash", "crash"]
    assert kinds[3] == "unavailable"


def test_concurrent_requests_share_one_process() -> None:
    async def scenario():
        broker = SourceBroker(command=command())
        try:
            answers = await asyncio.gather(
                broker.ping(), broker.ping(), broker.ping()
            )
            return answers, broker.status()
        finally:
            await broker.aclose()

    answers, status = asyncio.run(scenario())
    assert all(answer["ok"] is True for answer in answers)
    assert status["state"] == "running"
    assert status["restarts"] == 0


def test_worker_error_is_reported_without_crash() -> None:
    async def scenario():
        broker = SourceBroker(command=command())
        try:
            try:
                await broker.request({"op": "search", "source": "worker_error"})
            except SourceBrokerError as exc:
                return exc, broker.status()
            raise AssertionError("l'erreur worker aurait dû lever")
        finally:
            await broker.aclose()

    error, status = asyncio.run(scenario())
    assert error.kind == "worker_error"
    assert error.code == "refused"
    assert error.status == 500
    assert status["state"] == "running"


def test_mismatched_id_invalidates_the_process() -> None:
    async def scenario():
        broker = SourceBroker(command=command())
        try:
            try:
                await broker.request({"op": "search", "source": "mismatch"})
            except SourceBrokerError as exc:
                return exc, broker.status()
            raise AssertionError("un id incohérent aurait dû lever")
        finally:
            await broker.aclose()

    error, status = asyncio.run(scenario())
    assert error.kind == "invalid_response"
    assert status["state"] == "stopped"


def test_large_single_line_response_is_read() -> None:
    """Real Torrentio answers exceed asyncio's default 64 KiB line limit."""

    async def scenario():
        broker = SourceBroker(command=command())
        try:
            answer = await broker.request({"op": "search", "source": "huge"})
            await broker.ping()
            return answer, broker.status()
        finally:
            await broker.aclose()

    answer, status = asyncio.run(scenario())
    assert answer["ok"] is True
    assert len(answer["streams"][0]["name"]) == 200_000
    assert status["state"] == "running"
    assert status["restarts"] == 0


def test_missing_binary_is_unavailable(tmp_path) -> None:
    async def scenario():
        broker = SourceBroker(binary=tmp_path / "absent.exe")
        try:
            try:
                await broker.request({"op": "ping"})
            except SourceBrokerError as exc:
                return exc
            raise AssertionError("un binaire absent aurait dû lever")
        finally:
            await broker.aclose()

    error = asyncio.run(scenario())
    assert error.kind == "unavailable"
    assert "introuvable" in str(error)


def test_stderr_is_kept_redacted() -> None:
    async def scenario():
        broker = SourceBroker(command=command())
        try:
            await broker.request({"op": "search", "source": "stderr"})
            await asyncio.sleep(0.2)
            return broker.status()
        finally:
            await broker.aclose()

    status = asyncio.run(scenario())
    tail = "\n".join(status["stderr_tail"])
    assert "SECRET123" not in tail
    assert "apikey=***" in tail
    assert "token=***" in tail


def test_idle_watcher_stops_the_worker() -> None:
    async def scenario():
        broker = SourceBroker(command=command(), idle_timeout=0.5)
        try:
            await broker.ping()
            assert broker.status()["state"] == "running"
            await asyncio.sleep(2.2)
            return broker.status()
        finally:
            await broker.aclose()

    status = asyncio.run(scenario())
    assert status["state"] == "stopped"
    assert status["pid"] is None


def test_close_is_idempotent_and_leaves_no_process() -> None:
    async def scenario():
        broker = SourceBroker(command=command())
        await broker.ping()
        await broker.aclose()
        await broker.aclose()
        return broker.status()

    status = asyncio.run(scenario())
    assert status["state"] == "closed"
    assert status["pid"] is None


def test_redact_hides_query_and_json_secrets() -> None:
    text = redact('http://host/api?apikey=TOPSECRET&t=1 token=abc {"api_key":"JSONSECRET"}')
    assert "TOPSECRET" not in text
    assert "abc" not in text
    assert "apikey=***" in text
    assert "token=***" in text
    assert "JSONSECRET" not in text
    assert '"api_key":"***"' in text


def test_find_worker_binary_prefers_explicit_env(monkeypatch, tmp_path) -> None:
    binary = tmp_path / "custom-worker.exe"
    binary.write_bytes(b"stub")
    monkeypatch.setenv("DOWFLOW_MEDIAFUSION_WORKER", str(binary))
    assert find_worker_binary(tmp_path) == binary


def test_find_worker_binary_reports_missing_explicit_path(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DOWFLOW_MEDIAFUSION_WORKER", str(tmp_path / "absent.exe"))
    assert find_worker_binary(tmp_path) is None
