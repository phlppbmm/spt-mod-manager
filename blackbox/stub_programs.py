"""The programs a launch scenario runs in place of the SPT server, umu and the game.

Each one is started through a small script :mod:`blackbox.launch_stubs` writes,
notes how it was started in the folder of the scenario, and then behaves as
``behaviour.json`` in that folder says. Nothing outside the standard library and
this suite is imported, so a stub starts in milliseconds and needs no installed package.
"""

import json
import os
import shutil
import signal
import ssl
import subprocess
import sys
import threading
import time
import zlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from blackbox.client_files import ORIGINALS

CERTIFICATE = "certificate.pem"
BEHAVIOUR = "behaviour.json"
SERVER_GATE = "server-may-answer"
SERVER_CLOSING = "server-is-closing"
SERVER_CLOSE_GATE = "server-may-close"
GAME_GATE = "game-may-finish-its-files"
# No stub outlives the test run it belongs to: it looks for that process this
# often, and ends in any case after the time no scenario takes.
_RUNNER_POLL_SECONDS = 0.5
_LIFETIME_SECONDS = 600
_POLL_SECONDS = 0.01


def bundles_folder(directory: Path) -> Path:
    """Return the folder with the mod files the server offers to other players."""
    return directory / "bundles"


def note_path(directory: Path, pid: int) -> Path:
    """Return the file the stub ``pid`` describes its start in."""
    return directory / f"started-{pid}.json"


def answering_path(directory: Path, pid: int) -> Path:
    """Return the file the server stub ``pid`` creates once it accepts connections."""
    return directory / f"answering-{pid}"


def seen_path(directory: Path, pid: int) -> Path:
    """Return the file the game stub ``pid`` notes the patchable game files in."""
    return directory / f"seen-{pid}.json"


def logins_path(directory: Path) -> Path:
    """Return the file naming every account that signed in, one per line."""
    return directory / "logins.txt"


def run_server(directory: Path) -> None:
    """Play the SPT server of the installation in the current folder.

    It reads its address from its own ``http.json`` and its accounts from the
    profiles, as the real one does.
    """
    behaviour = _start(directory, "server")
    if behaviour["server"] == "exits":
        raise SystemExit(3)
    while behaviour["server"] == "waits" and not (directory / SERVER_GATE).exists():
        time.sleep(_POLL_SECONDS)
    config = json.loads(Path("SPT_Data/configs/http.json").read_text(encoding="utf-8"))
    refuses = behaviour["server"] == "refuses-logins"
    server = _Server((config["ip"], config["port"]), directory, {} if refuses else _accounts())
    server.greets = behaviour["server"] != "is-no-spt"
    if behaviour["server"] == "closes-slowly":
        closing = threading.Thread(target=_close_slowly, args=(directory,))

        def close(_signal: int, _frame: object) -> None:
            closing.start()

        signal.signal(signal.SIGTERM, close)
    answering_path(directory, os.getpid()).touch()
    server.serve_forever()


def _close_slowly(directory: Path) -> None:
    """End the server once the scenario allows it; it answers until then."""
    (directory / SERVER_CLOSING).touch()
    while not (directory / SERVER_CLOSE_GATE).exists():
        time.sleep(_POLL_SECONDS)
    os._exit(0)


def run_umu(directory: Path) -> None:
    """Play umu: start the game and live as long as it does."""
    behaviour = _start(directory, "umu")
    if behaviour["client"] == "exits":
        print("umu: the prefix is broken", file=sys.stderr)
        raise SystemExit(1)
    with subprocess.Popen([directory / "EscapeFromTarkov.exe", *sys.argv[2:]]) as game:
        raise SystemExit(game.wait())


def run_game(directory: Path) -> None:
    """Play the game: run until a signal ends it.

    One that ``prepares-files`` generates what BepInEx makes at the first
    start of SPT 5.0, and finishes that once the scenario allows it.
    """
    seen = {name: Path(name).read_text(encoding="utf-8") for name in ORIGINALS if Path(name).exists()}
    seen_path(directory, os.getpid()).write_text(json.dumps(seen), encoding="utf-8")
    behaviour = _start(directory, "game")
    if behaviour["client"] == "prepares-files":
        generated = Path("BepInEx/interop")
        generated.mkdir(exist_ok=True)
        (generated / "Assembly-CSharp.dll").write_bytes(b"generated")
        while not (directory / GAME_GATE).exists():
            time.sleep(_POLL_SECONDS)
        (generated / "assembly-hash.txt").write_text("hash", encoding="utf-8")
    signal.pause()


def run_git(directory: Path) -> None:
    """Note the environment sptmod gives git, then become the real one."""
    _start(directory, "git")
    own = Path(sys.argv[0]).parent
    others = [folder for folder in os.environ["PATH"].split(os.pathsep) if Path(folder) != own]
    program = shutil.which("git", path=os.pathsep.join(others))
    if program is None:
        raise SystemExit("there is no real git")
    os.execv(program, ["git", *sys.argv[1:]])


def _end_with(runner: Path) -> None:
    """End this stub once the process of the test run is gone, however that was stopped."""
    while runner.exists():
        time.sleep(_RUNNER_POLL_SECONDS)
    os._exit(1)


def _start(directory: Path, role: str) -> dict[str, str]:
    """Note how this stub was started and return how it has to behave.

    Unless the scenario wants the stub to be found, it gives up the process
    name that makes it look like SPT, so that an sptmod of the player or of
    another test run on the same machine does not take it for a running game.
    """
    signal.alarm(_LIFETIME_SECONDS)
    behaviour: dict[str, str] = json.loads((directory / BEHAVIOUR).read_text(encoding="utf-8"))
    threading.Thread(target=_end_with, args=(Path("/proc", behaviour["runner"]),), daemon=True).start()
    if behaviour["names"] == "hidden":
        Path("/proc/self/comm").write_text(f"stub-{role}", encoding="utf-8")
    note = {"role": role, "arguments": sys.argv, "folder": os.getcwd(), "environment": dict(os.environ)}
    target = note_path(directory, os.getpid())
    unfinished = target.with_suffix(".part")
    unfinished.write_text(json.dumps(note), encoding="utf-8")
    unfinished.rename(target)
    return behaviour


def _accounts() -> dict[str, dict[str, object]]:
    """Return the launcher's view of every profile, keyed by account name."""
    found: dict[str, dict[str, object]] = {}
    for file in sorted(Path("user/profiles").glob("*.json")):
        profile = json.loads(file.read_text(encoding="utf-8"))
        character = profile["characters"]["pmc"]["Info"]
        found[profile["info"]["username"]] = {
            "profileId": file.stem,
            "username": profile["info"]["username"],
            "nickname": character["Nickname"],
            "currlvl": character["Level"],
            "side": character["Side"],
            "hasPassword": False,
        }
    return found


def _offered(directory: Path) -> list[dict[str, object]]:
    """Return the list the server of SPT 5 describes its mod files with."""
    folder = bundles_folder(directory)
    return [
        {
            "FileName": file.relative_to(folder).as_posix(),
            "ModPath": "./user/mods/Host",
            "Crc": zlib.crc32(file.read_bytes()),
            "Size": file.stat().st_size,
            "ModifiedUtcTicks": 0,
            "Dependencies": [],
        }
        for file in sorted(folder.rglob("*"))
        if file.is_file()
    ]


class _Server(ThreadingHTTPServer):
    """The launcher API over HTTPS with the scenario's self-signed certificate."""

    daemon_threads = True
    # The scenario keeps the port reserved with a socket of its own.
    allow_reuse_port = True

    def __init__(self, address: tuple[str, int], directory: Path, accounts: dict[str, dict[str, object]]) -> None:
        super().__init__(address, _LauncherApi)
        self.directory = directory
        self.accounts = accounts
        self.greets = True
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(directory / CERTIFICATE)
        self.socket = context.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)

    def handle_error(self, request: object, client_address: object) -> None:
        """Ignore clients that hang up."""


class _LauncherApi(SimpleHTTPRequestHandler):
    """Answers the greeting, the profile list and the sign-in; never serves a file."""

    def do_GET(self) -> None:
        """Answer one request of a launcher."""
        if not isinstance(self.server, _Server):
            raise TypeError("the handler runs outside its server")
        page = f"{self.command} {self.path}"
        if page == "GET /launcher/v2/ping" and self.server.greets:
            self._answer("Pong!")
        elif page == "GET /launcher/v2/profiles":
            self._answer(list(self.server.accounts.values()))
        elif page == "GET /singleplayer/bundles":
            self._send(json.dumps(_offered(self.server.directory)).encode())
        elif page.startswith("GET /files/bundle/"):
            name = unquote(self.path.removeprefix("/files/bundle/"))
            self._send((bundles_folder(self.server.directory) / name).read_bytes())
        elif page == "PUT /launcher/v2/login":
            self._sign_in(self.server)
        else:
            self.send_error(404)

    do_PUT = do_GET

    def _sign_in(self, server: _Server) -> None:
        """Note the account and accept it when there is a profile for it."""
        body = self.rfile.read(int(self.headers["Content-Length"]))
        username = json.loads(zlib.decompress(body))["username"]
        with logins_path(server.directory).open("a", encoding="utf-8") as log:
            log.write(f"{username}\n")
        self._answer(username in server.accounts)

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """Write no access log."""

    def _answer(self, response: object) -> None:
        """Send ``response``, deflated unless the client asked for plain JSON."""
        body = json.dumps({"Response": response}).encode()
        if self.headers.get("responsecompressed") != "0":
            body = zlib.compress(body)
        self._send(body)

    def _send(self, body: bytes) -> None:
        """Send ``body`` as it is."""
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
