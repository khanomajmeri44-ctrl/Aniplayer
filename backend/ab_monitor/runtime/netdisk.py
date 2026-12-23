"""Fixed streaming network capability with caller and runtime ownership checks."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from io import BytesIO
from urllib.request import Request

from ..capabilities.external import ExecutionControl
from ..capabilities.netdisk import NetdiskResponse
from ..persistence.execution import completed_external_operation, external_operation_receipts_enabled
from ..persistence.receipts import (
    MAX_RECEIPT_BODY,
    PIKPAK_FILES_OPERATION,
    is_pikpak_files_mutation,
    pikpak_files_identity,
)


class _CapturedResponse:
    def __init__(self, body: bytes) -> None:
        self._body = BytesIO(body)

    def read(self, size: int = -1) -> bytes:
        return self._body.read(size)

    def __enter__(self) -> NetdiskResponse:
        return self

    def __exit__(self, *args: object) -> object:
        self._body.close()
        return None


_TRANSFER_HEADERS = {name.lower(): name for name in ("Content-Length", "Content-Range", "ETag")}


class _GuardedResponse:
    def __init__(self, response: NetdiskResponse, execution: ExecutionControl) -> None:
        self._response, self._execution = response, execution

    def _check(self) -> None:
        try:
            self._execution.checkpoint()
        except BaseException:
            with suppress(Exception):
                self._response.__exit__(None, None, None)
            raise

    @property
    def headers(self) -> dict[str, str]:
        """Expose only byte-range metadata, never origin cookies or other private headers."""
        self._check()
        headers = getattr(self._response, "headers", None)
        values: dict[str, str] = {}
        if headers is not None:
            for name, value in headers.items():
                canonical = _TRANSFER_HEADERS.get(str(name).lower())
                if canonical:
                    if canonical in values:
                        raise ValueError("网盘续传响应包含重复的校验信息")
                    values[canonical] = str(value)
        return values

    @property
    def status(self) -> int:
        value = getattr(self._response, "status", None)
        if value is None:
            getcode = getattr(self._response, "getcode", None)
            value = getcode() if callable(getcode) else 200
        try:
            return int(value or 200)
        except (TypeError, ValueError):
            return 200

    def read(self, size: int = -1) -> bytes:
        self._check()
        try:
            value = self._response.read(size)
        except BaseException:
            self._check()
            raise
        self._check()
        return value

    def __enter__(self) -> NetdiskResponse:
        self._check()
        self._response.__enter__()
        self._check()
        return self

    def __exit__(self, *args: object) -> object:
        # Response cleanup must remain available after the runtime stops.
        return self._response.__exit__(*args)


class GuardedNetdiskTransport:
    def __init__(self, open_response: Callable[[Request, float], NetdiskResponse], execution: ExecutionControl) -> None:
        self._open, self._execution = open_response, execution

    def open(self, request: Request, timeout: float) -> NetdiskResponse:
        self._execution.checkpoint()
        try:
            response = self._open(request, timeout)
        except BaseException:
            self._execution.checkpoint()
            raise
        # Only receipt-bound maintenance may consume the successful mutation
        # response after ownership stops. No new request is admitted, and this
        # bounded capture never relaxes the caller's execution checkpoint.
        status = getattr(response, "status", None)
        if (external_operation_receipts_enabled() and is_pikpak_files_mutation(request)
                and type(status) is int and 200 <= status < 300):
            response = self._accepted_files_response(request, response)
        guarded = _GuardedResponse(response, self._execution)
        guarded._check()
        return guarded

    def _accepted_files_response(self, request: Request, response: NetdiskResponse) -> NetdiskResponse:
        captured = bytearray()
        try:
            while len(captured) <= MAX_RECEIPT_BODY:
                chunk = response.read(MAX_RECEIPT_BODY + 1 - len(captured))
                if not chunk:
                    break
                captured.extend(chunk)
        except BaseException:
            identity = pikpak_files_identity(request, None)
            try:
                if identity:
                    completed_external_operation("pikpak", PIKPAK_FILES_OPERATION, identity)
            finally:
                self._execution.checkpoint()
            raise
        finally:
            with suppress(Exception):
                response.__exit__(None, None, None)
        identity = pikpak_files_identity(request, bytes(captured))
        try:
            if identity:
                completed_external_operation("pikpak", PIKPAK_FILES_OPERATION, identity)
        finally:
            self._execution.checkpoint()
        return _CapturedResponse(bytes(captured))
