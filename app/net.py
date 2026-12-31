"""Names to IPv4: the names stay in the files, but every connection uses the IP (oc_net.py knows the one of the printer)."""
import ipaddress
import re
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit

import oc_net

TTL = 60
_cache = {}
_lock = threading.Lock()
IP = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


def _ask(host):
    try:
        return socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    except OSError:
        pass
    for cmd in (["avahi-resolve-host-name", "-4", host], ["resolvectl", "query", "-4", "--legend=no", host]):
        if not shutil.which(cmd[0]):
            continue
        try:
            out = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True,
                                 timeout=8).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        found = IP.search(out)
        if found:
            return found.group(1)
    return None


def resolve(host):
    """IPv4 of a name, or None. A name that stops answering keeps its last address."""
    try:
        return str(ipaddress.IPv4Address(host))
    except ValueError:
        pass
    ip = oc_net.known(host)
    if ip:
        return ip
    now = time.monotonic()
    with _lock:
        ip, when = _cache.get(host, (None, None))
    if when is not None and now - when < TTL:
        return ip
    ip = _ask(host) or oc_net.saved_ip(host) or ip
    with _lock:
        _cache[host] = (ip, now)
    return ip


def by_ip(url):
    """The same http URL with the IP in place of the name. https is left alone: certificates have names."""
    parts = urlsplit(url)
    if parts.scheme != "http" or not parts.hostname or parts.username:
        return url
    ip = resolve(parts.hostname)
    return parts._replace(netloc=ip + (":%d" % parts.port if parts.port else "")).geturl() if ip else url
