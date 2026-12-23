"""Keep field diagnostics without echoing credentials or other submitted values."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


def install_request_validation(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # A missing field can put the entire submitted object in "input".
        # A validator's exception in "ctx" may also carry the offending value.
        fields = [
            {key: error[key] for key in ("type", "loc", "msg") if key in error}
            for error in exc.errors()
        ]
        return await request_validation_exception_handler(request, RequestValidationError(fields))
