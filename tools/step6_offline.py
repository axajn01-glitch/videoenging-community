"""Observe Windows network isolation before and throughout a local acceptance run.

Use --receipt FILE -- COMMAND [ARG ...], or omit the command for a preflight.
host-disconnected checks IPv4/IPv6 routes, public probes and a real loopback socket.
appcontainer records a restricted process boundary for a socket-free worker.
No adapter, route, proxy or firewall setting is changed by this tool.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import socket
import subprocess


class Adapter(ctypes.Structure):
    """Prefix of Windows IP_ADAPTER_ADDRESSES_LH through OperStatus."""

    _fields_ = [
        ("length", wintypes.ULONG), ("index", wintypes.DWORD),
        ("next", ctypes.c_void_p), ("name", ctypes.c_char_p),
        ("unicast", ctypes.c_void_p), ("anycast", ctypes.c_void_p),
        ("multicast", ctypes.c_void_p), ("dns", ctypes.c_void_p),
        ("suffix", wintypes.LPWSTR), ("description", wintypes.LPWSTR),
        ("friendly_name", wintypes.LPWSTR), ("address", ctypes.c_ubyte * 8),
        ("address_length", wintypes.ULONG), ("flags", wintypes.ULONG),
        ("mtu", wintypes.ULONG), ("interface_type", wintypes.ULONG),
        ("oper_status", ctypes.c_int), ("ipv6_index", wintypes.ULONG),
    ]


def active_interfaces():
    get_adapters = ctypes.WinDLL("iphlpapi").GetAdaptersAddresses
    size = wintypes.ULONG(16384)
    while True:
        buf = ctypes.create_string_buffer(size.value)
        status = get_adapters(socket.AF_UNSPEC, 0, None, buf, ctypes.byref(size))
        if status == 232:  # ERROR_NO_DATA
            return []
        if status == 0:
            break
        if status != 111:  # ERROR_BUFFER_OVERFLOW
            raise ctypes.WinError(status)
    pointer = ctypes.addressof(buf)
    active = []
    while pointer:
        item = Adapter.from_address(pointer)
        if item.oper_status == 1 and item.interface_type != 24:  # Up, non-loopback
            active.append({"name": item.friendly_name, "type": item.interface_type,
                           "ipv4_index": item.index, "ipv6_index": item.ipv6_index})
        pointer = item.next
    return active


class SockaddrInet(ctypes.Union):
    _fields_ = [("raw", ctypes.c_ubyte * 28), ("family", ctypes.c_uint16),
                ("alignment", ctypes.c_uint32)]


class NetworkPrefix(ctypes.Structure):
    _fields_ = [("address", SockaddrInet), ("length", ctypes.c_uint8)]


class ForwardRow(ctypes.Structure):
    """Windows MIB_IPFORWARD_ROW2."""

    _fields_ = [("luid", ctypes.c_uint64), ("index", wintypes.ULONG),
                ("prefix", NetworkPrefix), ("next_hop", SockaddrInet),
                ("site_length", ctypes.c_ubyte), ("valid_lifetime", wintypes.ULONG),
                ("preferred_lifetime", wintypes.ULONG), ("metric", wintypes.ULONG),
                ("protocol", ctypes.c_int), ("flags", ctypes.c_ubyte * 4),
                ("age", wintypes.ULONG), ("origin", ctypes.c_int)]


class ForwardTable(ctypes.Structure):
    _fields_ = [("count", wintypes.ULONG), ("first", ForwardRow)]


LOCAL_RANGES = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/4", "240.0.0.0/4",
    "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8",
)]


def public_routes(interfaces):
    """Include default, split-default and specific public prefixes, including VPNs."""
    iphelper = ctypes.WinDLL("iphlpapi")
    table = ctypes.c_void_p()
    status = iphelper.GetIpForwardTable2(socket.AF_UNSPEC, ctypes.byref(table))
    if status:
        raise ctypes.WinError(status)
    try:
        indices = {4: {item["ipv4_index"] for item in interfaces},
                   6: {item["ipv6_index"] for item in interfaces}}
        count = wintypes.ULONG.from_address(table.value).value
        rows = (ForwardRow * count).from_address(table.value + ForwardTable.first.offset)
        result = []
        for row in rows:
            address = row.prefix.address
            if address.family == socket.AF_INET:
                raw = bytes(address.raw[4:8])
            elif address.family == socket.AF_INET6:
                raw = bytes(address.raw[8:24])
            else:
                raise ValueError(f"Unknown route address family {address.family}")
            prefix = ipaddress.ip_network((raw, row.prefix.length), strict=False)
            if (row.valid_lifetime and row.index in indices[prefix.version]
                    and not any(prefix.version == n.version and prefix.subnet_of(n) for n in LOCAL_RANGES)):
                route = {"family": prefix.version, "prefix_length": prefix.prefixlen,
                         "if_index": row.index, "metric": row.metric}
                if prefix.prefixlen <= 1:
                    route["prefix"] = str(prefix)
                result.append(route)
        return sorted(result, key=lambda r: (r["prefix_length"], r["family"]))
    finally:
        iphelper.FreeMibTable(table)


def appcontainer_identity(process_handle=None):
    class SidAndAttributes(ctypes.Structure):
        _fields_ = [("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD)]

    class TokenGroups(ctypes.Structure):
        _fields_ = [("count", wintypes.DWORD), ("first", SidAndAttributes)]

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    token = wintypes.HANDLE()
    process = wintypes.HANDLE(kernel.GetCurrentProcess() if process_handle is None else process_handle)
    if not adv.OpenProcessToken(process, 8, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        flag, size = wintypes.DWORD(), wintypes.DWORD()
        if not adv.GetTokenInformation(token, 29, ctypes.byref(flag), 4, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not flag.value:
            return {"is_appcontainer": False}
        adv.GetTokenInformation(token, 30, None, 0, ctypes.byref(size))
        if ctypes.get_last_error() != 122:  # ERROR_INSUFFICIENT_BUFFER
            raise ctypes.WinError(ctypes.get_last_error())
        buf = ctypes.create_string_buffer(size.value)
        if not adv.GetTokenInformation(token, 30, buf, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        count = wintypes.DWORD.from_buffer(buf).value
        capabilities = ((SidAndAttributes * count).from_buffer(buf, TokenGroups.first.offset) if count else [])
        sids = []
        for capability in capabilities:
            result = wintypes.LPWSTR()
            if not adv.ConvertSidToStringSidW(ctypes.c_void_p(capability.sid), ctypes.byref(result)):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                sids.append(result.value)
            finally:
                kernel.LocalFree(ctypes.cast(result, ctypes.c_void_p))
        network = {"S-1-15-3-1", "S-1-15-3-2", "S-1-15-3-3"}
        return {"is_appcontainer": True, "capability_count": len(sids),
                "internet_or_lan_capabilities": sorted(network.intersection(sids))}
    finally:
        kernel.CloseHandle(token)


def connect(address, port):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(1)
            return sock.connect_ex((address, port))
    except OSError as exc:
        return exc.winerror or exc.errno


def loopback():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        return connect(*server.getsockname())


def sample(mode):
    interfaces = active_interfaces()
    token = appcontainer_identity()
    local = loopback()
    if mode == "loopback":
        return {"pass": local == 0, "loopback_connect_code": local, "token": token}
    targets = ["1.1.1.1", "8.8.8.8", "2606:4700:4700::1111"]
    with ThreadPoolExecutor(max_workers=len(targets)) as executor:
        external = dict(zip(targets, executor.map(lambda host: connect(host, 443), targets)))
    if mode == "host-disconnected":
        routes = public_routes(interfaces)
        passed = (not routes and local == 0
                  and all(code in {10013, 10047, 10049, 10050, 10051, 10060, 10065} for code in external.values()))
    else:
        # IPv6 can lack a route even when the operating system denies IPv4.
        passed = (token.get("is_appcontainer") and not token["internet_or_lan_capabilities"]
                  and all(external[host] == 10013 for host in targets[:2])
                  and external[targets[2]] in {10013, 10047, 10049, 10050, 10051, 10065})
    result = {"pass": bool(passed), "loopback_connect_code": local,
              "external_tcp_443_codes": external, "up_non_loopback_interfaces": interfaces, "token": token}
    if mode == "host-disconnected":
        result["public_route_count"] = len(routes)
        result["public_route_examples"] = routes[:8]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["host-disconnected", "appcontainer", "loopback"], default="host-disconnected")
    parser.add_argument("--receipt", required=True, type=Path, help="New JSONL receipt; existing files are preserved")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Windows is required for adapter and token evidence.")
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    args.receipt.parent.mkdir(exist_ok=True, parents=True)
    with args.receipt.open("x", encoding="utf-8") as log:
        def record(event, **details):
            log.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "event": event,
                                  **details}, ensure_ascii=False) + "\n")
            log.flush()

        def measure(event):
            result = sample(args.mode)
            record(event, **result)
            return result["pass"]

        record("start", mode=args.mode, pid=os.getpid(), command=command, sample_interval_seconds=5)
        if not measure("preflight"):
            record("end", result="precondition_failed", command_started=False)
            return 2
        if not command:
            record("end", result="preflight_only", command_started=False)
            return 0
        proc = subprocess.Popen(command)
        identity = appcontainer_identity(int(proc._handle))
        record("child_started", child_pid=proc.pid, token=identity)
        valid = (args.mode != "appcontainer" or
                 (identity.get("is_appcontainer") and not identity["internet_or_lan_capabilities"]))
        while proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                valid = measure("sample") and valid
        valid = measure("postflight") and valid
        record("end", result="observations_passed" if valid else "isolation_failed",
               command_exit_code=proc.returncode, command_started=True)
        return proc.returncode if valid else 2


if __name__ == "__main__":
    raise SystemExit(main())
