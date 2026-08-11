"""S08 adversarial tests for retries, deadlines, cancellation, and backpressure."""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from paper_rag.config import AppConfig
from paper_rag.db import Database, JobsRepo, ProviderCallsRepo, ensure_bootstrap
from paper_rag.domain.errors import (
    ProviderBusyError,
    ProviderCancelledError,
    ProviderDeadlineExceededError,
    RateLimitError,
)
from paper_rag.providers import (
    GenerationRequest,
    GenerationResult,
    Message,
    ProviderRegistry,
    TransportTimeouts,
    build_provider_clients,
    provider_clients_cache_key,
)
from paper_rag.providers.contained import ContainedProvider
from paper_rag.providers.retry import RetryPolicy

pytestmark = pytest.mark.security_regression

CONFIG = """
providers:
  fake:
    type: openai-compatible
    base_url: http://127.0.0.1:9999/v1
    requires_api_key: false
    execution:
      max_attempts: 3
      overall_timeout_s: 10
      connect_timeout_s: 3
      read_timeout_s: 4
      write_timeout_s: 5
      pool_timeout_s: 2
      max_concurrency_per_task: 1
      concurrency_acquire_timeout_s: 0
models:
  fake/model:
    provider: fake
    retention_class: local-only
tasks:
  ask: {models: [fake/model]}
"""


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class RecordingProvider:
    def __init__(self, *, clock: FakeClock | None = None, advance_s: float = 0) -> None:
        self.clock = clock
        self.advance_s = advance_s
        self.requests: list[GenerationRequest] = []

    def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
        self.requests.append(request)
        if self.clock is not None:
            self.clock.now += self.advance_s
        raise RateLimitError("retryable and sanitized")


def _request() -> GenerationRequest:
    return GenerationRequest(
        task="ask",
        system="system",
        messages=[Message(role="user", content="question")],
    )


def _registry(
    tmp_path: Path,
    provider: object,
    *,
    retry: RetryPolicy | None = None,
) -> ProviderRegistry:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(CONFIG)
    config = AppConfig.load(config_path, env={})
    database = Database(tmp_path / "db.sqlite3")
    database.migrate()
    ids = ensure_bootstrap(database.connect(), config)
    return ProviderRegistry(
        config,
        JobsRepo(database.connect()),
        ProviderCallsRepo(database.connect()),
        {"fake": provider},  # type: ignore[dict-item]
        project_id=ids["project_id"],
        retry=retry,
    )


def test_each_attempt_timeout_is_clamped_to_remaining_deadline(tmp_path: Path) -> None:
    clock = FakeClock()
    provider = RecordingProvider(clock=clock, advance_s=1)
    retry = RetryPolicy(
        max_attempts=3,
        base_delay_s=2,
        jitter=0,
        clock=clock.monotonic,
        sleep=clock.sleep,
    )
    registry = _registry(tmp_path, provider, retry=retry)

    with pytest.raises(RateLimitError):
        registry.generate("fake/model", _request())

    assert len(provider.requests) == 3
    assert [request.timeout_s for request in provider.requests] == [10, 7, 2]
    for request in provider.requests:
        assert request.transport_timeouts is not None
        remaining = request.timeout_s
        assert remaining is not None
        assert max(request.transport_timeouts.model_dump().values()) <= remaining


def test_stalled_attempt_exhausts_deadline_without_backoff_or_retry(tmp_path: Path) -> None:
    clock = FakeClock()
    provider = RecordingProvider(clock=clock, advance_s=10)
    retry = RetryPolicy(
        max_attempts=3,
        base_delay_s=1,
        jitter=0,
        clock=clock.monotonic,
        sleep=clock.sleep,
    )
    registry = _registry(tmp_path, provider, retry=retry)

    with pytest.raises(ProviderDeadlineExceededError, match="deadline"):
        registry.generate("fake/model", _request())

    assert len(provider.requests) == 1
    assert clock.sleeps == []
    assert clock.now == 110


def test_cancellation_after_current_send_stops_retry_and_backoff(tmp_path: Path) -> None:
    cancelled = threading.Event()

    class CancellingProvider(RecordingProvider):
        def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
            self.requests.append(request)
            cancelled.set()
            raise RateLimitError("retryable")

    provider = CancellingProvider()
    retry = RetryPolicy(max_attempts=3, base_delay_s=1, jitter=0)
    registry = _registry(tmp_path, provider, retry=retry)

    with pytest.raises(ProviderCancelledError, match="cancelled"):
        registry.generate("fake/model", _request(), cancel_event=cancelled)

    assert len(provider.requests) == 1


@pytest.mark.concurrency
def test_transport_backpressure_is_per_task_and_fail_fast() -> None:
    entered = threading.Event()
    release = threading.Event()

    class BlockingProvider:
        def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
            entered.set()
            assert release.wait(timeout=2)
            return GenerationResult(
                text="ok",
                model_id=model_id,
                requested_model_id=model_id,
                provider="fake",
                input_tokens=1,
                output_tokens=1,
                stop_reason="stop",
                latency_ms=1,
                record_id=0,
            )

    bounded = ContainedProvider(
        BlockingProvider(),
        provider_name="fake",
        is_local=True,
        remote_sends_allowed=False,
        max_concurrency_per_task=1,
        concurrency_acquire_timeout_s=0,
    )
    first = threading.Thread(target=bounded.generate, args=("model", _request()))
    first.start()
    assert entered.wait(timeout=1)
    try:
        with pytest.raises(ProviderBusyError, match="saturated"):
            bounded.generate("model", _request())
    finally:
        release.set()
        first.join(timeout=2)
    assert not first.is_alive()


@pytest.mark.concurrency
def test_saturated_admission_never_waits_past_request_deadline() -> None:
    entered = threading.Event()
    release = threading.Event()
    calls = 0

    class BlockingProvider:
        def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
            nonlocal calls
            calls += 1
            entered.set()
            assert release.wait(timeout=2)
            return GenerationResult(
                text="ok",
                model_id=model_id,
                requested_model_id=model_id,
                provider="fake",
                input_tokens=1,
                output_tokens=1,
                stop_reason="stop",
                latency_ms=1,
                record_id=0,
            )

    bounded = ContainedProvider(
        BlockingProvider(),
        provider_name="fake",
        is_local=True,
        remote_sends_allowed=False,
        max_concurrency_per_task=1,
        concurrency_acquire_timeout_s=1,
    )
    first = threading.Thread(target=bounded.generate, args=("model", _request()))
    first.start()
    assert entered.wait(timeout=1)
    timer = threading.Timer(0.4, release.set)
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(ProviderDeadlineExceededError):
            bounded.generate(
                "model",
                _request().model_copy(
                    update={
                        "timeout_s": 0.05,
                        "transport_timeouts": TransportTimeouts(
                            connect=0.05,
                            read=0.05,
                            write=0.05,
                            pool=0.05,
                        ),
                    }
                ),
            )
        assert time.monotonic() - started < 0.25
        assert calls == 1
    finally:
        release.set()
        timer.cancel()
        first.join(timeout=2)


@pytest.mark.concurrency
def test_admission_wait_is_deducted_before_transport_send() -> None:
    observed: list[GenerationRequest] = []

    class SuccessfulProvider:
        def generate(self, model_id: str, request: GenerationRequest) -> GenerationResult:
            observed.append(request)
            return GenerationResult(
                text="ok",
                model_id=model_id,
                requested_model_id=model_id,
                provider="fake",
                input_tokens=1,
                output_tokens=1,
                stop_reason="stop",
                latency_ms=1,
                record_id=0,
            )

    ticks = [100.0, 102.0]

    def clock() -> float:
        return ticks.pop(0) if ticks else 102.0

    bounded = ContainedProvider(
        SuccessfulProvider(),
        provider_name="fake",
        is_local=True,
        remote_sends_allowed=False,
        clock=clock,
    )
    bounded.generate(
        "model",
        _request().model_copy(
            update={
                "timeout_s": 10.0,
                "transport_timeouts": TransportTimeouts(
                    connect=3,
                    read=9,
                    write=5,
                    pool=2,
                ),
            }
        ),
    )
    assert observed[0].timeout_s == 8
    assert observed[0].transport_timeouts is not None
    assert observed[0].transport_timeouts.read == 8


def test_retry_policy_never_logs_provider_message(caplog: pytest.LogCaptureFixture) -> None:
    retry = RetryPolicy(max_attempts=2, base_delay_s=0, jitter=0)

    def fail() -> None:
        raise RateLimitError("PROMPT-SECRET")

    with caplog.at_level("WARNING"), pytest.raises(RateLimitError):
        retry.call(fail)
    assert "PROMPT-SECRET" not in caplog.text


def test_transport_cache_key_ignores_task_policy_but_tracks_execution_config(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG)
    config = AppConfig.load(path, env={})
    changed_task = config.model_copy(
        update={
            "tasks": {
                **config.tasks,
                "ask": config.tasks["ask"].model_copy(update={"max_cost_per_request_usd": 0.25}),
            }
        }
    )
    changed_execution = config.model_copy(
        update={
            "providers": {
                "fake": config.providers["fake"].model_copy(
                    update={
                        "execution": config.providers["fake"].execution.model_copy(
                            update={"max_concurrency_per_task": 2}
                        )
                    }
                )
            }
        }
    )
    assert provider_clients_cache_key(changed_task) == provider_clients_cache_key(config)
    assert provider_clients_cache_key(changed_execution) != provider_clients_cache_key(config)


def test_local_429_server_sees_only_application_attempts(tmp_path: Path) -> None:
    class Always429(BaseHTTPRequestHandler):
        count = 0

        def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
            type(self).count += 1
            body = b'{"error":{"message":"limited","type":"rate_limit_error"}}'
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Always429)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(CONFIG.replace("127.0.0.1:9999", f"127.0.0.1:{server.server_port}"))
        config = AppConfig.load(config_path, env={})
        database = Database(tmp_path / "http.sqlite3")
        database.migrate()
        ids = ensure_bootstrap(database.connect(), config)
        registry = ProviderRegistry(
            config,
            JobsRepo(database.connect()),
            ProviderCallsRepo(database.connect()),
            build_provider_clients(config, {}),
            project_id=ids["project_id"],
            retry=RetryPolicy(max_attempts=3, base_delay_s=0, jitter=0),
        )
        with pytest.raises(RateLimitError):
            registry.generate("fake/model", _request())
        assert Always429.count == 3
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_stalled_local_server_has_a_broad_external_bound(tmp_path: Path) -> None:
    response_body = (
        b'{"id":"slow","model":"upstream-model","choices":[{"message":'
        b'{"content":"ok","tool_calls":[]},"finish_reason":"stop"}],'
        b'"usage":{"prompt_tokens":1,"completion_tokens":1}}'
    )

    class SlowDrip(BaseHTTPRequestHandler):
        calls = 0

        def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
            type(self).calls += 1
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            if type(self).calls > 1:
                self.wfile.write(response_body)
                return
            for byte in response_body:
                try:
                    self.wfile.write(bytes([byte]))
                    self.wfile.flush()
                    time.sleep(0.01)
                except (BrokenPipeError, ConnectionResetError):
                    return

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowDrip)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        config_text = CONFIG.replace("127.0.0.1:9999", f"127.0.0.1:{server.server_port}")
        config_text = config_text.replace("overall_timeout_s: 10", "overall_timeout_s: 0.15")
        config_text = config_text.replace("read_timeout_s: 4", "read_timeout_s: 0.05")
        config_path = tmp_path / "config.yaml"
        config_path.write_text(config_text)
        config = AppConfig.load(config_path, env={})
        database = Database(tmp_path / "stall.sqlite3")
        database.migrate()
        ids = ensure_bootstrap(database.connect(), config)
        registry = ProviderRegistry(
            config,
            JobsRepo(database.connect()),
            ProviderCallsRepo(database.connect()),
            build_provider_clients(config, {}),
            project_id=ids["project_id"],
            retry=RetryPolicy(max_attempts=3, base_delay_s=0, jitter=0),
        )
        started = time.monotonic()
        with pytest.raises(ProviderDeadlineExceededError):
            registry.generate("fake/model", _request())
        assert time.monotonic() - started < 1.0
        # Closing the timed-out attempt's stream must not close the reusable pool.
        recovered = registry.generate(
            "fake/model",
            _request().model_copy(
                update={"messages": [Message(role="user", content="second request")]}
            ),
        )
        assert recovered.text == "ok"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
