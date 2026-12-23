"""Owned loopback HTTP transport for explicitly declared compatibility routes."""

from __future__ import annotations

import contextlib
import http.server
import socket
import threading

from .compatibility_handler import CompatibilityHandler
from .compatibility_ports import CompatibilityCapabilities


class _OwnedHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, handler: type[CompatibilityHandler]) -> None:
        self.active: set[socket.socket] = set()
        self.condition = threading.Condition()
        self.stopping = False
        super().__init__(("127.0.0.1", 0), handler)

    def process_request(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]
    ) -> None:
        if not isinstance(request, socket.socket):
            raise TypeError("HTTP transport requires a TCP socket")
        with self.condition:
            if self.stopping:
                self.shutdown_request(request)
                return
            self.active.add(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            with self.condition:
                self.active.discard(request)
                self.condition.notify_all()
            raise

    def process_request_thread(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]
    ) -> None:
        if not isinstance(request, socket.socket):
            raise TypeError("HTTP transport requires a TCP socket")
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.condition:
                self.active.discard(request)
                self.condition.notify_all()

    def stop_requests(self) -> None:
        with self.condition:
            self.stopping = True
            sockets = tuple(self.active)
        for request in sockets:
            # Interrupt a client that stopped midway through an upload. Domain
            # callbacks are fenced by Runtime before this transport is closed.
            with contextlib.suppress(OSError):
                request.shutdown(socket.SHUT_RDWR)

    def wait_requests(self) -> None:
        with self.condition:
            self.condition.wait_for(lambda: not self.active)


class CompatibilityServer:
    def __init__(self, services: CompatibilityCapabilities) -> None:
        self.services = services
        self.server: _OwnedHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._closed = False

    @property
    def address(self) -> tuple[str, int]:
        with self._lock:
            if self.server is None:
                raise RuntimeError("compatibility server is not running")
            host, port = self.server.server_address[:2]
            return str(host), int(port)

    @property
    def url(self) -> str:
        host, port = self.address
        return f"http://{host}:{port}"

    def ready(self) -> bool:
        with self._lock:
            return not self._closed and self.server is not None and self.thread is not None and self.thread.is_alive()

    def start(self) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("compatibility server is closed")
            if self.server is not None:
                return

            # In-flight operations and login buckets belong to this Runtime;
            # independent applications must not throttle/dedupe one another.
            class BoundHandler(CompatibilityHandler):
                pass

            BoundHandler.services = self.services
            BoundHandler.operation_lock = threading.Lock()
            BoundHandler.operation_inflight = set()
            BoundHandler.login_lock = threading.Lock()
            BoundHandler.login_failures = {}
            server = _OwnedHTTPServer(BoundHandler)
            thread = threading.Thread(target=server.serve_forever, name="compatibility-http", daemon=True)
            try:
                thread.start()
            except BaseException:
                server.server_close()
                raise
            self.server, self.thread = server, thread

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            server, thread = self.server, self.thread
            if server is None:
                return
            server.stop_requests()
            try:
                server.shutdown()
            finally:
                server.server_close()
                server.wait_requests()
                if thread is not None:
                    thread.join()
                self.server = None
