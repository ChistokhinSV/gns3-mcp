"""Blocking client for synchronous code (Ansible modules, scripts)

GNS3Client runs AsyncGNS3Client on its own event loop. It has every public async method of
AsyncGNS3Client as a plain method with the same arguments, except `stream()`.

    with GNS3Client("192.0.2.10", 80, "admin", "secret") as gns3:
        for project in gns3.get_projects():
            print(project["name"])

Do not use it inside running async code (it raises RuntimeError there): use AsyncGNS3Client.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any, TypeVar

from .client import AsyncGNS3Client

T = TypeVar("T")

# Async-only members: stream() yields inside an async context; close() is defined below
_NOT_WRAPPED = {"stream", "close"}


class GNS3Client:
    """Synchronous GNS3 v3 client; takes the same arguments as AsyncGNS3Client"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # One loop for the client's lifetime: httpx connection pools belong to the loop
        # that opened them, so asyncio.run() per call would break pooled connections
        self._loop = asyncio.new_event_loop()
        self.aio = AsyncGNS3Client(*args, **kwargs)

    def _run(self, coro: Coroutine[Any, Any, T]) -> T:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return self._loop.run_until_complete(coro)
        coro.close()
        raise RuntimeError("GNS3Client blocks; inside async code use AsyncGNS3Client")

    @property
    def base_url(self) -> str:
        return self.aio.base_url

    @property
    def token(self) -> str | None:
        return self.aio.token

    def close(self) -> None:
        """Close the HTTP connections and the event loop"""
        if not self._loop.is_closed():
            self._run(self.aio.close())
            self._loop.close()

    def __enter__(self) -> GNS3Client:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    if TYPE_CHECKING:  # the wrapped methods are added below, at import time

        def __getattr__(self, name: str) -> Any: ...


def _blocking(name: str, method: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(method)
    def call(self: GNS3Client, *args: Any, **kwargs: Any) -> Any:
        return self._run(getattr(self.aio, name)(*args, **kwargs))

    return call


for _name, _method in inspect.getmembers(AsyncGNS3Client, inspect.iscoroutinefunction):
    if not _name.startswith("_") and _name not in _NOT_WRAPPED:
        setattr(GNS3Client, _name, _blocking(_name, _method))
