"""Every test runs with networking disabled.

The block is installed at import time, before test collection imports clipmind,
so a module that grabs `socket.socket` at import still gets the blocked one.
"""

import _socket
import socket

import pytest

REAL = {name: getattr(socket, name) for name in ("socket", "create_connection", "getaddrinfo")}
REAL_PRIVATE = {"socket": _socket.socket, "getaddrinfo": _socket.getaddrinfo}


class NetworkBlocked(RuntimeError):
    pass


def _blocked(*_args, **_kwargs):
    raise NetworkBlocked("clipmind tests run with networking disabled")


class _BlockedSocket:
    def __init__(self, *_args, **_kwargs):
        _blocked()


for _mod in (socket, _socket):
    _mod.socket = _BlockedSocket
socket.create_connection = _blocked
socket.getaddrinfo = _blocked
_socket.getaddrinfo = _blocked
socket.socketpair = _blocked


@pytest.fixture
def loopback(monkeypatch):
    """Real sockets for tests that ask for them, but only to 127.0.0.1: the rest of the suite stays blocked."""

    def local(host):
        if host not in ("127.0.0.1", "localhost"):
            raise NetworkBlocked(f"loopback tests may only reach 127.0.0.1, not {host}")

    def getaddrinfo(host, *args, **kwargs):
        local(host)
        return REAL_PRIVATE["getaddrinfo"](host, *args, **kwargs)

    def create_connection(address, *args, **kwargs):
        local(address[0])
        return REAL["create_connection"](address, *args, **kwargs)

    monkeypatch.setattr(socket, "socket", REAL["socket"])
    monkeypatch.setattr(_socket, "socket", REAL_PRIVATE["socket"])
    monkeypatch.setattr(_socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "getaddrinfo", REAL["getaddrinfo"])
    monkeypatch.setattr(socket, "create_connection", create_connection)
