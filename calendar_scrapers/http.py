"""Small, bounded reads of public calendars."""

import ipaddress
import json
import socket
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPConnection, HTTPSConnection
from threading import Lock
from time import monotonic, sleep, time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

from .model import web_link


@dataclass
class HostRequests:
    lock: Lock = field(default_factory=Lock)
    next_at: float = 0.0
    retry_until: float = 0.0


_hosts = {}
_hosts_lock = Lock()
REQUEST_SPACING = 1
DEFAULT_BACKOFF = 15 * 60
REDIRECTS = {301, 302, 303, 307, 308}


class PublisherBackoff(URLError):
    pass


class ManualRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def public_url(url):
    """Constrain calendar requests to public HTTP(S) origins."""
    if not isinstance(url, str) or len(url) > 2048 or any(ord(char) < 33 or char == "\\" for char in url):
        raise ValueError("Expected a public publisher URL")
    parts = urlsplit(url)
    if (not web_link(url) or parts.password or parts.port not in (None, {"http": 80, "https": 443}[parts.scheme])
            or "." not in parts.hostname or parts.hostname.rstrip(".").endswith((".localhost", ".local", ".internal"))):
        raise ValueError("Expected a public publisher URL")
    return url


def connect_public(address, timeout, source_address):
    host, port = address
    addresses = {entry[4][0] for entry in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    resolved = [ipaddress.ip_address(ip) for ip in addresses]
    if not resolved or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in resolved):
        raise ValueError("Publisher hostname does not resolve exclusively to public addresses")
    last_error = None
    for ip in sorted(addresses, key=lambda value: (":" in value, value)):
        try:
            return socket.create_connection((ip, port), timeout, source_address)
        except OSError as exc:
            last_error = exc
    raise last_error


def public_connection(kind, *args, **kwargs):
    connection = kind(*args, **kwargs)
    connection._create_connection = connect_public
    return connection


class PublicHTTP(HTTPHandler):
    def http_open(self, request):
        return self.do_open(lambda *args, **kwargs: public_connection(HTTPConnection, *args, **kwargs), request)


class PublicHTTPS(HTTPSHandler):
    def https_open(self, request):
        return self.do_open(lambda *args, **kwargs: public_connection(HTTPSConnection, *args, **kwargs), request,
                            context=self._context)


def public_opener(*handlers):
    return build_opener(ProxyHandler({}), PublicHTTP(), PublicHTTPS(), ManualRedirects(), *handlers)


_public_opener = public_opener()


def host_requests(hostname):
    with _hosts_lock:
        if hostname not in _hosts:
            _hosts[hostname] = HostRequests()
        return _hosts[hostname]


def is_rate_limit(error):
    return error.code == 429 or (error.code == 503 and bool((error.headers or {}).get("Retry-After")))


def retry_delay(value):
    if value:
        try:
            return max(REQUEST_SPACING, int(value))
        except ValueError:
            try:
                until = parsedate_to_datetime(value)
                until = until if until.tzinfo else until.replace(tzinfo=UTC)
                return max(REQUEST_SPACING, (until - datetime.now(UTC)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    return DEFAULT_BACKOFF


def get(url, timeout=15, limit=8 * 1024 * 1024, *, opener=None):
    for _ in range(6):
        body, redirect = read_page(url, timeout, limit, opener=opener)
        if not redirect:
            return body
        url = redirect
    raise URLError("Calendar redirected too many times")


@contextmanager
def host_turn(host):
    with host.lock:
        if time() < host.retry_until:
            raise PublisherBackoff("Host is in a Retry-After backoff")
        if (delay := host.next_at - monotonic()) > 0:
            sleep(delay)
        yield


def read_page(url, timeout, limit, *, opener=None, data=None, capture=None, ajax=False):
    hostname = urlsplit(public_url(url)).hostname.lower().removeprefix("www.")
    host = host_requests(hostname)
    request = Request(url, data=data, headers={"User-Agent": "CalendarScrapers/0.1"})
    if ajax:
        request.add_header("X-Requested-With", "XMLHttpRequest")
    with host_turn(host):
        try:
            with (opener or _public_opener).open(request, timeout=timeout) as response:
                body = response.read(limit + 1)
                if capture:
                    capture(url, response.status, response.headers, body[:limit])
        except HTTPError as exc:
            headers = exc.headers or {}
            try:
                if capture:
                    capture(url, exc.code, headers, exc.read(limit) if exc.fp is not None else b"")
                if exc.code in REDIRECTS and (target := headers.get("Location")):
                    return None, urljoin(url, target)
                if is_rate_limit(exc):
                    host.retry_until = time() + retry_delay(headers.get("Retry-After"))
            finally:
                exc.close()
            raise
        finally:
            host.next_at = monotonic() + REQUEST_SPACING
    if len(body) > limit:
        raise ValueError("Calendar response exceeded its size limit")
    head = body[:1024]
    if b'http-equiv="refresh"' in head and b"/.well-known/sgcaptcha/" in head:
        raise URLError("Publisher returned a CAPTCHA instead of the calendar")
    return body, ""


def public_document(url, capture, *, timeout=9, limit=2 * 1024 * 1024, reader=None):
    for _ in range(6):
        _, redirect = (reader or read_page)(public_url(url), timeout, limit, opener=_public_opener, capture=capture)
        if not redirect:
            return
        url = redirect
    raise URLError("Publisher redirected too many times")


def get_json(url, timeout=15):
    return json.loads(get(url, timeout))
