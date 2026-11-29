"""Grok Bot webhook backend and the loopback ``/reply`` endpoint."""

from __future__ import annotations

import http.client
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from piotr_voice_agent_bridge.backend import (
    BackendError,
    BackendRefused,
    FailureCallback,
    FailureKind,
    ReplyCallback,
)
from piotr_voice_agent_bridge.config import Secret
from piotr_voice_agent_bridge.utterance import HistoryTurn, Utterance

logger = logging.getLogger(__name__)

REPLY_HOST = "127.0.0.1"
REPLY_PORT = 8752
WEBHOOK_TIMEOUT_S = 5.0
PENDING_LIMIT = 32
PENDING_TTL_S = 120.0
REPLY_IO_TIMEOUT_S = 5.0
REPLY_HANDLER_LIMIT = 32
_MAX_REPLY_BODY = 65536


def utterance_payload(utterance: Utterance) -> dict[str, Any]:
    """JSON object posted to the webhook (design.md §2 / §7 text fields)."""
    return {
        "utterance_id": utterance.utterance_id,
        "satellite": utterance.satellite,
        "area": utterance.area,
        "text": utterance.text,
        "speaker": utterance.speaker,
        "follow_up": utterance.follow_up,
        "history": [{"role": turn.role, "text": turn.text} for turn in utterance.history],
    }


def payload_to_utterance(payload: object) -> Utterance:
    """Rebuild an utterance from a webhook JSON object. Raises ValueError."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    history_raw = payload.get("history")
    if not isinstance(history_raw, list):
        raise ValueError("history must be a list")
    history: list[HistoryTurn] = []
    for item in history_raw:
        if not isinstance(item, dict):
            raise ValueError("history turn must be an object")
        role = item.get("role")
        text = item.get("text")
        if not isinstance(role, str) or not isinstance(text, str):
            raise ValueError("history turn is missing role or text")
        history.append(HistoryTurn(role=role, text=text))  # type: ignore[arg-type]
    utterance_id = payload.get("utterance_id")
    satellite = payload.get("satellite")
    area = payload.get("area")
    text = payload.get("text")
    speaker = payload.get("speaker")
    follow_up = payload.get("follow_up")
    if not isinstance(utterance_id, str) or not isinstance(satellite, str):
        raise ValueError("utterance is missing required string fields")
    if not isinstance(area, str) or not isinstance(text, str):
        raise ValueError("utterance is missing required string fields")
    if speaker is not None and not isinstance(speaker, str):
        raise ValueError("speaker must be a string or null")
    if not isinstance(follow_up, bool):
        raise ValueError("follow_up must be a boolean")
    return Utterance(
        utterance_id=utterance_id,
        satellite=satellite,
        area=area,
        text=text,
        speaker=speaker,
        follow_up=follow_up,
        history=tuple(history),
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse to follow redirects so the Bearer key never leaves the target."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> urllib.request.Request | None:
        del req, fp, code, msg, headers, newurl
        return None


def post_webhook(
    url: str,
    payload: dict[str, Any],
    api_key: Secret,
    deadline: float,
) -> int:
    """POST ``payload`` and return the HTTP status.

    ``deadline`` is an absolute ``time.monotonic()`` instant measured from
    ``submit``. Does not follow redirects and does not honour proxy
    environment variables. Raises ``TimeoutError`` on a deadline, and
    ``OSError`` when the host cannot be reached. Never includes the key in
    raised messages. Only the status is used; the body is not read.
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("webhook POST timed out")
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key.get_secret_value()}",
            "Content-Type": "application/json",
        },
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect(),
    )
    try:
        with opener.open(request, timeout=remaining) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except TimeoutError:
        raise
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, TimeoutError) or (
            isinstance(reason, OSError) and reason.args and "timed out" in str(reason).lower()
        ):
            raise TimeoutError("webhook POST timed out") from None
        raise OSError("webhook is unreachable") from None
    except OSError as exc:
        if "timed out" in str(exc).lower():
            raise TimeoutError("webhook POST timed out") from None
        raise OSError("webhook is unreachable") from None
    except (http.client.HTTPException, UnicodeEncodeError):
        # Malformed responses (BadStatusLine, LineTooLong, IncompleteRead, …)
        # and header-encoding failures. Fixed message only: never include
        # exception text, which may contain the Bearer key.
        raise OSError("webhook is unreachable") from None


class _ReplyHandler(BaseHTTPRequestHandler):
    server: ReplyServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: object) -> None:
        del format, args

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/reply":
            self._send(404)
            return
        length_header = self.headers.get("Content-Length", "0")
        try:
            length = int(length_header)
        except ValueError:
            self._send(400)
            return
        if length < 0 or length > _MAX_REPLY_BODY:
            self._send(413)
            return
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send(400)
            return
        if not isinstance(payload, dict):
            self._send(400)
            return
        utterance_id = payload.get("utterance_id")
        text = payload.get("text")
        if not isinstance(utterance_id, str) or not utterance_id:
            self._send(400)
            return
        if not isinstance(text, str) or not text:
            self._send(400)
            return
        accepted = self.server.on_reply_post(utterance_id, text)
        self._send(200 if accepted else 503)

    def do_GET(self) -> None:  # noqa: N802
        self._send(405)

    def _send(self, status: int) -> None:
        body = b"{}"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if status != 405:
            self.wfile.write(body)


class ReplyServer(ThreadingHTTPServer):
    """Loopback-only HTTP server for ``POST /reply``."""

    def __init__(
        self,
        on_reply_post: Callable[[str, str], bool],
        *,
        host: str = REPLY_HOST,
        port: int = REPLY_PORT,
    ) -> None:
        if host != REPLY_HOST:
            raise ValueError("reply endpoint must bind 127.0.0.1")
        self.on_reply_post = on_reply_post
        self._handlers = threading.BoundedSemaphore(REPLY_HANDLER_LIMIT)
        self._handler_lock = threading.Lock()
        self._handler_threads: list[threading.Thread] = []
        super().__init__((host, port), _ReplyHandler)
        self.timeout = 0.5

    def get_request(self) -> tuple[Any, Any]:
        sock, addr = super().get_request()
        sock.settimeout(REPLY_IO_TIMEOUT_S)
        return sock, addr

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._handlers.acquire(timeout=REPLY_IO_TIMEOUT_S):
            self.shutdown_request(request)
            return
        thread = threading.Thread(
            target=self.process_request_thread,
            args=(request, client_address),
            daemon=True,
            name="grok-reply-handler",
        )
        with self._handler_lock:
            self._handler_threads = [item for item in self._handler_threads if item.is_alive()]
            self._handler_threads.append(thread)
        thread.start()

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._handlers.release()

    @property
    def bind_address(self) -> tuple[str, int]:
        host, port = self.server_address[:2]
        return str(host), int(port)

    def start(self) -> None:
        thread = threading.Thread(target=self.serve_forever, name="grok-reply", daemon=True)
        self._thread = thread
        thread.start()

    def stop(self) -> None:
        self.shutdown()
        self.server_close()
        thread = getattr(self, "_thread", None)
        if thread is not None:
            thread.join(timeout=1.0)
        with self._handler_lock:
            handlers = list(self._handler_threads)
            self._handler_threads = []
        for handler in handlers:
            handler.join(timeout=REPLY_IO_TIMEOUT_S + 1.0)


class GrokWebhookBackend:
    """POST utterances to the Grok webhook; receive replies on ``/reply``."""

    def __init__(
        self,
        on_reply: ReplyCallback,
        on_failure: FailureCallback,
        *,
        webhook_url: str,
        api_key: Secret,
        reply_host: str = REPLY_HOST,
        reply_port: int = REPLY_PORT,
        timeout_s: float = WEBHOOK_TIMEOUT_S,
        pending_limit: int = PENDING_LIMIT,
        pending_ttl_s: float = PENDING_TTL_S,
    ) -> None:
        self._on_reply = on_reply
        self._on_failure = on_failure
        self._webhook_url = webhook_url
        self._api_key = api_key
        self._timeout_s = timeout_s
        self.pending_limit = pending_limit
        self._pending_ttl_s = pending_ttl_s
        self._lock = threading.Lock()
        self._closed = False
        self._close_returned = False
        self._in_transit: set[str] = set()
        self._pending: set[str] = set()
        self._completed: set[str] = set()
        self._workers: list[threading.Thread] = []
        # Test-only: optional pause after a 200, before the pending slot is taken.
        self._after_accept: Callable[[], None] | None = None
        self._reply_server = ReplyServer(self._on_reply_post, host=reply_host, port=reply_port)
        self._reply_server.start()
        host, port = self._reply_server.bind_address
        self.reply_url = f"http://{host}:{port}/reply"

    @property
    def reply_address(self) -> tuple[str, int]:
        return self._reply_server.bind_address

    def submit(self, utterance: Utterance) -> None:
        with self._lock:
            if self._closed:
                raise BackendError("backend is closed")
            self._workers = [worker for worker in self._workers if worker.is_alive()]
            occupied = len(self._in_transit) + len(self._pending)
            if (
                utterance.utterance_id in self._in_transit
                or utterance.utterance_id in self._pending
            ):
                raise BackendRefused("duplicate utterance id is already outstanding")
            if occupied >= self.pending_limit:
                raise BackendRefused("grok webhook pending queue is full")
            self._in_transit.add(utterance.utterance_id)
            deadline = time.monotonic() + self._timeout_s
            worker = threading.Thread(
                target=self._post,
                args=(utterance, deadline),
                daemon=True,
                name=f"grok-webhook-{utterance.utterance_id}",
            )
            self._workers.append(worker)
            worker.start()

    def _post(self, utterance: Utterance, deadline: float) -> None:
        failure: FailureKind | None = None
        accepted = False
        handled = False
        try:
            try:
                status = post_webhook(
                    self._webhook_url,
                    utterance_payload(utterance),
                    self._api_key,
                    deadline,
                )
            except TimeoutError:
                failure = "timeout"
            except OSError:
                failure = "unreachable"
            else:
                if status == 200:
                    accepted = True
                else:
                    failure = "refused"
                    logger.info("webhook refused %s with HTTP %s", utterance.utterance_id, status)
            if accepted and self._after_accept is not None:
                self._after_accept()
            if accepted:
                with self._lock:
                    if self._closed or self._close_returned:
                        accepted = False
                        handled = True
                        return
                    if utterance.utterance_id in self._completed:
                        self._completed.discard(utterance.utterance_id)
                        accepted = False
                        handled = True
                        return
                    self._pending.add(utterance.utterance_id)
                    worker = threading.Thread(
                        target=self._expire_pending,
                        args=(utterance.utterance_id,),
                        daemon=True,
                        name=f"grok-pending-ttl-{utterance.utterance_id}",
                    )
                    self._workers.append(worker)
                    worker.start()
        except Exception as exc:
            # Fixed kind only; log the exception type name, never the
            # message (it may contain the Bearer key).
            failure = "unreachable"
            accepted = False
            logger.info(
                "webhook unreachable for %s (%s)",
                utterance.utterance_id,
                type(exc).__name__,
            )
        finally:
            with self._lock:
                self._in_transit.discard(utterance.utterance_id)
                closed = self._closed or self._close_returned
                if not accepted:
                    self._pending.discard(utterance.utterance_id)
            if not handled:
                if not accepted and failure is None:
                    failure = "unreachable"
                if failure is not None and not closed:
                    logger.info("webhook %s for %s", failure, utterance.utterance_id)
                    self._invoke(self._on_failure, utterance.utterance_id, failure)

    def _expire_pending(self, utterance_id: str) -> None:
        """Drop an unanswered slot so a silent Grok run cannot fill the queue."""
        deadline = time.monotonic() + self._pending_ttl_s
        while True:
            remaining = deadline - time.monotonic()
            with self._lock:
                if self._closed or utterance_id not in self._pending:
                    return
                if remaining <= 0:
                    self._pending.discard(utterance_id)
                    return
            time.sleep(min(0.05, remaining))

    def _on_reply_post(self, utterance_id: str, text: str) -> bool:
        """Handle an inbound ``/reply``. Return False if the backend is closed."""
        with self._lock:
            if self._closed or self._close_returned:
                return False
            if utterance_id in self._in_transit:
                self._completed.add(utterance_id)
            self._pending.discard(utterance_id)
        logger.info("webhook reply for %s", utterance_id)
        self._invoke(self._on_reply, utterance_id, text)
        return True

    def _emit_failure_for_test(self, utterance_id: str, kind: FailureKind) -> None:
        """Test hook used by the contract suite after a successful POST."""
        deadline = time.monotonic() + 1.0
        while True:
            with self._lock:
                if self._closed or self._close_returned or utterance_id in self._completed:
                    return
                if utterance_id in self._pending:
                    self._pending.discard(utterance_id)
                    break
            if time.monotonic() >= deadline:
                return
            time.sleep(0.01)
        self._invoke(self._on_failure, utterance_id, kind)

    def _invoke(self, callback: Callable[..., None], *args: object) -> None:
        with self._lock:
            if self._close_returned:
                return
        callback(*args)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            workers, self._workers = self._workers, []
        self._reply_server.stop()
        me = threading.current_thread()
        for worker in workers:
            if worker is not me:
                worker.join(timeout=self._timeout_s + 1.0)
        with self._lock:
            self._close_returned = True
            self._in_transit.clear()
            self._pending.clear()
            self._completed.clear()
