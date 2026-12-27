"""A recording HTTP server on 127.0.0.1 whose answers can be made to misbehave."""

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Self
from urllib.parse import parse_qsl, urlsplit

from blackbox.errors import HarnessError

_WHOLE_BODY = 1 << 20
_HOLD_LIMIT_SECONDS = 300.0


@dataclass(frozen=True)
class Request:
    """One request the server received."""

    path: str
    query: Mapping[str, str]
    headers: Mapping[str, str]
    method: str = "GET"


@dataclass(frozen=True)
class Reply:
    """What a route answers. ``ranged`` bodies support ``Range: bytes=N-``."""

    status: int = 200
    body: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict[str, str])
    ranged: bool = False


@dataclass
class Fault:
    """A way one path misbehaves.

    Attributes:
        status: Answer with this error status and an empty body instead.
        hold_after: Send this many bytes of the body, then keep the response
            open until :meth:`release`.
        cut_after: Send this many bytes of the body, then close the connection
            although more was announced.
        short_body: Serve only this many bytes as if they were the whole file.
        other_body: Serve these bytes instead, as a mix-up on the server would.
        chunk_size: Send the body in pieces of this size.
        chunk_delay: Seconds to wait between two pieces.
        times: How many requests misbehave; None for all of them.
    """

    status: int | None = None
    hold_after: int | None = None
    cut_after: int | None = None
    short_body: int | None = None
    other_body: bytes | None = None
    chunk_size: int = _WHOLE_BODY
    chunk_delay: float = 0.0
    times: int | None = None
    _reached: threading.Event = field(default_factory=threading.Event, init=False)
    _released: threading.Event = field(default_factory=threading.Event, init=False)

    def wait_until_held(self, timeout: float = 60.0) -> None:
        """Block until a client waits at ``hold_after``.

        Raises:
            HarnessError: no request got there in time.
        """
        if not self._reached.wait(timeout):
            raise HarnessError(f"no request was held within {timeout} s")

    def release(self) -> None:
        """Let a held response, and every later one, continue."""
        self._released.set()

    def hold(self) -> None:
        """Announce that a response is held and block it until :meth:`release`."""
        self._reached.set()
        self._released.wait(_HOLD_LIMIT_SECONDS)


type Route = Callable[[Request], Reply | None]


class RecordingServer:
    """Serves ``route`` on an ephemeral port of 127.0.0.1.

    A request ``route`` answers with None is unknown: it is answered with a
    404 and recorded, and :meth:`verify` fails on it.

    Attributes:
        requests: Every request received, in order.
        unexpected: A description of every request no route knows.
        failures: A description of every error inside the server itself.
    """

    def __init__(self, route: Route) -> None:
        """Bind the port; requests are answered once :meth:`start` was called."""
        self.requests: list[Request] = []
        self.unexpected: list[str] = []
        self.failures: list[str] = []
        self._route = route
        self._faults: dict[str, Fault] = {}
        self._lock = threading.Lock()
        self._server = _Server(self)
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True)

    @property
    def origin(self) -> str:
        """The scheme, host and port of the server."""
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> None:
        """Start answering requests in the background."""
        self._thread.start()

    def close(self) -> None:
        """Release every held response and stop."""
        for fault in self._faults.values():
            fault.release()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    def __enter__(self) -> Self:
        """Start the server for the block."""
        self.start()
        return self

    def __exit__(self, *_exc_info: object) -> None:
        """Stop the server."""
        self.close()

    def inject(self, path: str, fault: Fault) -> Fault:
        """Let requests for ``path`` misbehave as ``fault`` says, and return it."""
        with self._lock:
            self._faults[path] = fault
        return fault

    def heal(self, path: str) -> None:
        """Let ``path`` behave again."""
        with self._lock:
            fault = self._faults.pop(path, None)
        if fault is not None:
            fault.release()

    def paths(self) -> list[str]:
        """Return the paths requested so far, in order."""
        return [request.path for request in self.requests]

    def verify(self) -> None:
        """Make sure that only known requests arrived and that the server worked.

        Raises:
            HarnessError: one of them is not so; not an assertion, so that the
                marker of a known bug cannot hide it.
        """
        if self.unexpected:
            raise HarnessError(f"requests the fake services do not know: {self.unexpected}")
        if self.failures:
            raise HarnessError(f"the fake services failed: {self.failures}")

    def answer(self, request: Request) -> tuple[Reply, Fault]:
        """Record ``request`` and return its reply and how to deliver it."""
        self.requests.append(request)
        reply = self._route(request)
        if reply is None:
            self.unexpected.append(f"{request.method} {request.path} {dict(request.query)}")
            return Reply(404), Fault()
        fault = self._due_fault(request.path)
        if fault.status is not None:
            return Reply(fault.status), fault
        if fault.short_body is not None:
            reply = Reply(reply.status, reply.body[: fault.short_body], reply.headers)
        if fault.other_body is not None:
            reply = Reply(reply.status, fault.other_body, reply.headers)
        return _ranged(request, reply), fault

    def _due_fault(self, path: str) -> Fault:
        with self._lock:
            fault = self._faults.get(path)
            if fault is None or fault.times == 0:
                return Fault()
            if fault.times is not None:
                fault.times -= 1
            return fault


def _ranged(request: Request, reply: Reply) -> Reply:
    """Cut ``reply`` down to the part a ``Range: bytes=N-`` header asks for."""
    wanted = request.headers.get("range", "")
    if not reply.ranged or not wanted:
        return reply
    start_text = wanted.removeprefix("bytes=").removesuffix("-")
    size = len(reply.body)
    if not start_text.isdigit() or int(start_text) >= size:
        return Reply(416, headers={"Content-Range": f"bytes */{size}"})
    start = int(start_text)
    part = {"Content-Range": f"bytes {start}-{size - 1}/{size}"}
    return Reply(206, reply.body[start:], {**reply.headers, **part})


class _Server(ThreadingHTTPServer):
    """The socket server, knowing the recorder its handlers report to."""

    daemon_threads = True
    block_on_close = False

    def __init__(self, recorder: RecordingServer) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.recorder = recorder

    def handle_error(self, request: object, client_address: object) -> None:
        """Ignore connections a killed client left behind."""


class _Handler(SimpleHTTPRequestHandler):
    """Delivers the replies of the recorder; never serves a file from disk."""

    protocol_version = "HTTP/1.1"

    @property
    def _recorder(self) -> RecordingServer:
        if not isinstance(self.server, _Server):
            raise HarnessError("the handler runs outside its server")
        return self.server.recorder

    def do_GET(self) -> None:
        """Answer one GET request."""
        self._respond()

    def do_HEAD(self) -> None:
        """Answer one HEAD request, which the route has to know as such."""
        self._respond()

    def _respond(self) -> None:
        address = urlsplit(self.path)
        headers = {name.lower(): value for name, value in self.headers.items()}
        request = Request(address.path, dict(parse_qsl(address.query, keep_blank_values=True)), headers, self.command)
        try:
            reply, fault = self._recorder.answer(request)
        except Exception as error:
            self._recorder.failures.append(f"{self.command} {self.path}: {error!r}")
            raise
        self._deliver(reply, fault)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Record a request the server cannot even route, such as a POST."""
        self._recorder.unexpected.append(f"{self.requestline!r} refused with {code}")
        self.send_response(code)
        self.send_header("Connection", "close")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """Keep the test output free of access logs."""

    def _deliver(self, reply: Reply, fault: Fault) -> None:
        self.send_response(reply.status)
        for name, value in reply.headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(reply.body)))
        size = len(reply.body)
        limit = size if fault.cut_after is None else min(size, fault.cut_after)
        if limit < size:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command == "HEAD":
            return
        pause = limit if fault.hold_after is None else min(limit, fault.hold_after)
        self._send(reply.body, 0, pause, fault)
        if fault.hold_after is not None:
            fault.hold()
            self._send(reply.body, pause, limit, fault)

    def _send(self, body: bytes, start: int, stop: int, fault: Fault) -> None:
        """Send ``body[start:stop]`` in the pieces ``fault`` asks for."""
        for offset in range(start, stop, fault.chunk_size):
            if offset and fault.chunk_delay:
                time.sleep(fault.chunk_delay)
            self.wfile.write(body[offset : min(offset + fault.chunk_size, stop)])
            self.wfile.flush()
