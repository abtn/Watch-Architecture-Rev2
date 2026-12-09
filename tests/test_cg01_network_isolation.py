"""Tests for the opt-in CG-01 loopback-only network boundary."""

import socket

import pytest
from network_isolation import install_loopback_only_network_guard


def test_network_guard_rejects_external_name_resolution(monkeypatch) -> None:
    install_loopback_only_network_guard(monkeypatch)

    with pytest.raises(OSError, match="non-loopback host"):
        socket.getaddrinfo("example.com", 443)


def test_network_guard_rejects_external_tcp_connections(monkeypatch) -> None:
    install_loopback_only_network_guard(monkeypatch)
    connection = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(OSError, match="non-loopback host"):
            connection.connect(("203.0.113.10", 443))
    finally:
        connection.close()


def test_network_guard_rejects_external_udp_destinations(monkeypatch) -> None:
    install_loopback_only_network_guard(monkeypatch)
    connection = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(OSError, match="non-loopback host"):
            connection.sendto(b"blocked", ("203.0.113.10", 53))
    finally:
        connection.close()


def test_network_guard_allows_loopback_database_connection(monkeypatch) -> None:
    install_loopback_only_network_guard(monkeypatch)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        client.connect(listener.getsockname())
        accepted, _ = listener.accept()
        accepted.close()
    finally:
        client.close()
        listener.close()


def test_network_guard_allows_loopback_without_af_unix_constant(
    monkeypatch,
) -> None:
    monkeypatch.delattr(socket, "AF_UNIX", raising=False)
    install_loopback_only_network_guard(monkeypatch)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        client.connect(listener.getsockname())
        accepted, _ = listener.accept()
        accepted.close()
    finally:
        client.close()
        listener.close()

