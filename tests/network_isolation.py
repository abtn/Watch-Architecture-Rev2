"""Loopback-only network guard for explicitly opted-in verification tests."""

import ipaddress
import socket


def _is_loopback_host(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="strict")
    if not isinstance(host, str):
        return False
    if host.rstrip(".").casefold() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if address.is_loopback:
        return True
    mapped = getattr(address, "ipv4_mapped", None)
    return mapped is not None and mapped.is_loopback


def _assert_loopback_host(host: object) -> None:
    if not _is_loopback_host(host):
        raise OSError(f"CG-01 network isolation rejected non-loopback host: {host!r}")


def install_loopback_only_network_guard(monkeypatch) -> None:
    """Allow loopback sockets only; deny external DNS and socket destinations."""
    original_getaddrinfo = socket.getaddrinfo
    original_gethostbyname = socket.gethostbyname
    original_gethostbyname_ex = socket.gethostbyname_ex
    original_gethostbyaddr = socket.gethostbyaddr
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_sendto = socket.socket.sendto

    def guarded_getaddrinfo(host, port, *args, **kwargs):
        _assert_loopback_host(host)
        return original_getaddrinfo(host, port, *args, **kwargs)

    def guarded_gethostbyname(host):
        _assert_loopback_host(host)
        return original_gethostbyname(host)

    def guarded_gethostbyname_ex(host):
        _assert_loopback_host(host)
        return original_gethostbyname_ex(host)

    def guarded_gethostbyaddr(host):
        _assert_loopback_host(host)
        return original_gethostbyaddr(host)

    def assert_socket_destination(sock, address):
        if sock.family == getattr(socket, "AF_UNIX", None):
            return
        if not isinstance(address, tuple) or not address:
            raise OSError(
                "CG-01 network isolation rejected an unknown socket destination"
            )
        _assert_loopback_host(address[0])

    def guarded_connect(sock, address):
        assert_socket_destination(sock, address)
        return original_connect(sock, address)

    def guarded_connect_ex(sock, address):
        assert_socket_destination(sock, address)
        return original_connect_ex(sock, address)

    def guarded_sendto(sock, data, *args):
        if args:
            assert_socket_destination(sock, args[-1])
        return original_sendto(sock, data, *args)

    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    monkeypatch.setattr(socket, "gethostbyname", guarded_gethostbyname)
    monkeypatch.setattr(socket, "gethostbyname_ex", guarded_gethostbyname_ex)
    monkeypatch.setattr(socket, "gethostbyaddr", guarded_gethostbyaddr)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", guarded_sendto)
