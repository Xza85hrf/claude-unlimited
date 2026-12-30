"""The one module allowed to open a real socket to Anthropic (or a gateway).

Kept separate from proxy.py's pure request-building so that tests never need
a real network connection: proxy.py is tested against fixtures, and this
module is exercised against a local fake HTTPS server, never api.anthropic.com.
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import threading
from dataclasses import dataclass
from typing import Iterator, Optional
from urllib.parse import urlsplit

from .proxy import UpstreamRequest


@dataclass
class UpstreamResponse:
    status: int
    headers: dict[str, str]
    body_chunks: Iterator[bytes]
    connection: http.client.HTTPConnection  # caller must close() after draining body_chunks


DEFAULT_TIMEOUT_SECONDS = 120
# A message that did not ask for a stream gets no byte until the whole answer
# is written. Given up on earlier, it is sent again while the first run is
# still being worked on and paid for. Anthropic's SDK waits this long too.
WHOLE_ANSWER_TIMEOUT_SECONDS = 600
# Searched for, not parsed: a body can be megabytes. Quotes inside a message
# are escaped and do not match; a tool call with such an argument does, and
# that request keeps the shorter limit.
_ASKS_FOR_STREAM = re.compile(rb'"stream"\s*:\s*true')
CHUNK_SIZE = 65536


# How long ONE resolved address may take to accept the connection before the
# next is tried. The request timeout is for waiting on the model; spent on a
# dead address it stalls every request. A `.local` name resolves to an IPv6
# link-local address first, and a server listening on IPv4 only leaves that
# attempt hanging for the whole timeout before IPv4 is even tried: a 20 s
# connection test, a 120 s wait on every proxied request.
CONNECT_TIMEOUT_SECONDS = 4.0


def _connect(address, timeout, source_address=None, *args):
    """socket.create_connection, with each address capped at
    CONNECT_TIMEOUT_SECONDS; the socket then gets the full `timeout` for
    the request itself."""
    host, port = address
    per_address = min(timeout, CONNECT_TIMEOUT_SECONDS) if timeout else CONNECT_TIMEOUT_SECONDS
    errors = []
    # IPv6 link-local (fe80::) last: it is what a `.local` name resolves to
    # first, and the address a model server is least likely to listen on.
    candidates = sorted(socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM),
                        key=lambda info: info[0] == socket.AF_INET6
                        and str(info[4][0]).lower().startswith("fe80"))
    for family, kind, proto, _name, sockaddr in candidates:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(per_address)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            sock.settimeout(timeout)
            return sock
        except OSError as exc:
            errors.append(exc)
            sock.close()
    raise errors[0] if errors else OSError(f"could not resolve {host}")


def open_connection(scheme: str, host: str, port, timeout: float) -> http.client.HTTPConnection:
    """An HTTP(S) connection whose connect step moves on from a dead
    address quickly (see CONNECT_TIMEOUT_SECONDS)."""
    if scheme == "http":
        conn = http.client.HTTPConnection(host, port or 80, timeout=timeout)
    else:
        conn = http.client.HTTPSConnection(host, port or 443, timeout=timeout)
    conn._create_connection = _connect
    return conn


# Whether a Messages stream has begun, and whether it says itself that it is
# whole. Read off the bytes, not parsed: inside a text the quotes are escaped,
# so an answer that quotes one of these does not match.
_STREAM_BEGUN = re.compile(rb'"type"\s*:\s*"message_start"')
_STREAM_ENDED = re.compile(rb'"type"\s*:\s*"(?:message_stop|error)"|"stop_reason"\s*:\s*"\w')


def _whole_events(data: bytes) -> int:
    """Length of the part of `data` that ends with the blank line after an event."""
    lf, crlf = data.rfind(b"\n\n"), data.rfind(b"\r\n\r\n")
    return max(lf + 2 if lf >= 0 else 0, crlf + 4 if crlf >= 0 else 0)


def _relay_events(chunks: Iterator[bytes]) -> Iterator[bytes]:
    """An event stream, with an `error` event at its end when it breaks off.

    The client has its 200 already, so a bare close tells it nothing. The
    bytes of a stream that is whole are not changed. They are passed on up to
    the last whole event, which holds nothing back a client could use, so that
    the error never lands inside half an event."""
    held = b""
    begun = ended = False
    broke = None
    try:
        for chunk in chunks:
            held += chunk
            cut = _whole_events(held)
            if cut:
                begun = begun or bool(_STREAM_BEGUN.search(held, 0, cut))
                ended = ended or bool(_STREAM_ENDED.search(held, 0, cut))
                yield held[:cut]
                held = held[cut:]
    except (OSError, http.client.HTTPException) as exc:
        broke = type(exc).__name__
    if ended or (broke is None and not begun):
        if held:
            yield held
        return
    message = ("[claude-unlimited] The provider's stream ended before the answer was complete"
               + (f" ({broke})." if broke else "."))
    yield b"event: error\ndata: " + json.dumps(
        {"type": "error", "error": {"type": "api_error", "message": message}}).encode() + b"\n\n"


def send(req: UpstreamRequest, timeout: Optional[float] = None) -> UpstreamResponse:
    """`timeout` is how long the provider may stay silent; without one it is
    the Profile's own limit, or depends on whether the request asked for a
    stream. That limit never shortens the wait for an answer that comes whole."""
    parts = urlsplit(req.url)
    is_turn = req.method == "POST" and parts.path.rstrip("/").endswith("/v1/messages")
    if timeout is None:
        whole_answer = is_turn and not _ASKS_FOR_STREAM.search(req.body or b"")
        timeout = req.max_silence or DEFAULT_TIMEOUT_SECONDS
        if whole_answer:
            timeout = max(timeout, WHOLE_ANSWER_TIMEOUT_SECONDS)
    plaintext = parts.scheme == "http" and getattr(req, "allow_http", False)
    if parts.scheme != "https" and not plaintext:
        raise ValueError(
            f"Refusing to send an upstream request over {parts.scheme!r} to {parts.hostname} — "
            "plain http is allowed only for an API profile's own Base URL (see net_scope, the "
            "same rule profiles.py validates a base_url with)."
        )

    # Plain http only for an API profile the user pointed at it (a local
    # model server, usually). Their key, their choice.
    conn = open_connection("http" if plaintext else "https", parts.hostname, parts.port, timeout)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"

    conn.request(req.method, path, body=req.body, headers=req.headers)
    resp = conn.getresponse()
    headers = dict(resp.getheaders())
    announced = getattr(resp, "length", None)   # None without a Content-Length

    def _chunks() -> Iterator[bytes]:
        received = 0
        while True:
            # read1, not read: on a chunked SSE stream read(n) waits for n
            # bytes or EOF, batching events the client should see now.
            chunk = resp.read1(CHUNK_SIZE)
            if not chunk:
                break
            received += len(chunk)
            yield chunk
        if announced is not None and received < announced:
            # read1, unlike read, ends quietly on a connection closed early.
            raise http.client.IncompleteRead(b"", announced - received)

    content_type = next((v.lower() for k, v in headers.items() if k.lower() == "content-type"), "")
    # Only the stream of a turn says itself when it is whole.
    return UpstreamResponse(
        status=resp.status,
        headers=headers,
        body_chunks=_relay_events(_chunks()) if is_turn and "text/event-stream" in content_type else _chunks(),
        connection=conn,
    )


HEALTH_TIMEOUT_SECONDS = 5.0


def check_health(url: str, timeout: float = HEALTH_TIMEOUT_SECONDS) -> tuple[bool, str]:
    """GET an api Profile's health_url, with no credential and no redirect
    followed. (True, "HTTP 200") for any 2xx, else (False, what went wrong),
    which never holds anything the server sent but its status code. The body
    is not read. Never raises.

    A socket timeout bounds one step (an address tried, a line of the
    answer), not their sum, so the read runs on its own thread and is given
    up after `timeout`, whatever step it has reached."""
    outcome: list = []
    opened: list = []
    given_up = threading.Event()

    def read() -> None:
        try:
            parts = urlsplit(url)
            conn = open_connection(parts.scheme, parts.hostname, parts.port, timeout)
            opened.append(conn)
            try:
                conn.connect()
                if given_up.is_set():
                    return
                conn.request("GET", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
                status = conn.getresponse().status
            finally:
                conn.close()
            outcome.append((200 <= status < 300, f"HTTP {status}"))
        except OSError as exc:
            outcome.append((False, str(exc) or type(exc).__name__))
        except Exception as exc:  # noqa: BLE001 - its text can quote the answer
            outcome.append((False, type(exc).__name__))

    reader = threading.Thread(target=read, daemon=True, name="health-check")
    reader.start()
    reader.join(timeout)
    if outcome:
        return outcome[0]
    given_up.set()
    sock = opened[0].sock if opened else None
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)  # ends a read that is still being fed
        except OSError:
            pass
    return False, f"no answer within {timeout:g} s"
