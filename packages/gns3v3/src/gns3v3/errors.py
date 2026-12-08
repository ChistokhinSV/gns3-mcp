"""Exceptions raised by gns3v3

HTTP error statuses from GNS3 become GNS3APIError (or a subclass by status). These are also
httpx.HTTPStatusError, so code that catches httpx errors and reads `e.response` keeps working.

Network problems are not wrapped: they stay httpx.TransportError subclasses (ConnectError,
ReadTimeout, ...). Timeouts carry a readable message instead of httpx's empty one.
"""

from __future__ import annotations

import json
from typing import Any

import httpx


class GNS3Error(Exception):
    """Base class of the errors gns3v3 raises itself"""


class GNS3APIError(GNS3Error, httpx.HTTPStatusError):
    """GNS3 answered with an HTTP error status

    Attributes:
        detail: GNS3's own error message (from the JSON body), or the start of the body
        status_code, method, path: of the failed request
    """

    def __init__(
        self, message: str, *, request: httpx.Request, response: httpx.Response, detail: str
    ) -> None:
        httpx.HTTPStatusError.__init__(self, message, request=request, response=response)
        self.detail = detail

    @property
    def status_code(self) -> int:
        return self.response.status_code

    @property
    def method(self) -> str:
        return self.request.method

    @property
    def path(self) -> str:
        return self.request.url.path


class GNS3AuthError(GNS3APIError):
    """401: wrong credentials, or the token is no longer accepted"""


class GNS3PermissionError(GNS3APIError):
    """403: the user lacks the privilege for this endpoint"""


class GNS3NotFoundError(GNS3APIError):
    """404: project, node, link, template or file does not exist"""


class GNS3ConflictError(GNS3APIError):
    """409: the object is in a state that forbids the change (e.g. node must be stopped)"""


class GNS3UnsupportedError(GNS3Error):
    """The GNS3 server is too old for the requested feature"""

    def __init__(self, feature: str, server_version: str, required: str) -> None:
        super().__init__(
            f"'{feature}' needs GNS3 {required} or newer; the server runs {server_version}"
        )
        self.feature = feature
        self.server_version = server_version
        self.required = required


_BY_STATUS: dict[int, type[GNS3APIError]] = {
    401: GNS3AuthError,
    403: GNS3PermissionError,
    404: GNS3NotFoundError,
    409: GNS3ConflictError,
}


def error_detail(response: httpx.Response) -> str:
    """GNS3's error message from a response body

    GNS3 answers {"message": "..."}; FastAPI validation errors (422) answer
    {"detail": [{"loc": [...], "msg": "..."}]}. Anything else: the start of the body.
    """
    try:
        data: Any = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return response.text[:300].strip()
    if isinstance(data, dict):
        if data.get("message"):
            return str(data["message"])
        detail = data.get("detail")
        if isinstance(detail, list):
            parts = []
            for item in detail:
                if isinstance(item, dict):
                    where = ".".join(str(p) for p in item.get("loc", []) if p != "body")
                    parts.append(f"{where}: {item.get('msg')}" if where else str(item.get("msg")))
                else:
                    parts.append(str(item))
            return "; ".join(parts)
        if detail:
            return str(detail)
    return str(data)[:300]


def api_error(response: httpx.Response) -> GNS3APIError:
    """Build the exception for an HTTP error response (status >= 400)"""
    request = response.request
    detail = error_detail(response)
    message = (
        f"{response.status_code} {response.reason_phrase} for {request.method} {request.url.path}"
    )
    if detail:
        message = f"{message}: {detail}"
    cls = _BY_STATUS.get(response.status_code, GNS3APIError)
    return cls(message, request=request, response=response, detail=detail)
