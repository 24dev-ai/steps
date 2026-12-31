"""What the steps on GitHub's own machine share (`rent/`, `end/`, `ready/`).

One request with a deadline that follows no redirect, GitHub's proof of which
job asks, and a log that shows no secret. Each step's script puts this directory
on its path by itself, as it runs by `python3 -I`.

This is the standard library alone, for Python 3.10 and on.
"""

import http.client
import io
import json
import os
import signal
import socket
import ssl
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from typing import TYPE_CHECKING, cast
from urllib.parse import SplitResult, urlsplit

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer

# The most seconds until a request's whole answer is here, however it comes and
# connecting included.
GITHUB_S = 30
# The most bytes read of an answer.
MOST = 1 << 20
# Every secret the step has held so far, which no line it says may show.
SECRETS: set[str] = set()


class StepError(Exception):
    """The step fails, said with why."""


class NoAnswerError(Exception):
    """A request got no answer, said with what kind of error that was."""


@dataclass(frozen=True)
class Answer:
    """An answer's status and headers, and its body as JSON, None where it is none.

    A header is found by its name in small letters.
    """

    status: int
    headers: Mapping[str, str]
    said: object

    @property
    def body(self) -> Mapping[str, object]:
        """The body's fields, none where it is no JSON object."""
        return fields(self.said)


def write(line: str) -> None:
    """Write *line* to the log at once, as a step that is killed flushes nothing."""
    # JSON can spell half a character, which no encoding takes.
    sys.stdout.buffer.write(f"{line}\n".encode(errors="replace"))
    sys.stdout.buffer.flush()


def escaped(text: str) -> str:
    """Return *text* as GitHub's runner reads it in one line, whatever it holds."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def cleared(text: str) -> str:
    """Return *text* with every secret taken out."""
    # The longest first, as one can hold another.
    for secret in sorted(SECRETS, key=len, reverse=True):
        text = text.replace(secret, "***")
    return text


def keep(*secrets: str) -> None:
    """Have no line show *secrets* from here on."""
    SECRETS.update(filter(None, secrets))


def mask(secret: str) -> None:
    """Keep *secret*, and have GitHub's runner hide it from the whole job's log."""
    keep(secret)
    write(f"::add-mask::{escaped(secret)}")


def say(line: str) -> None:
    write(cleared(line))


def tell(command: str, text: str) -> None:
    """Give GitHub's runner *text* by *command*."""
    write(f"::{command}::{escaped(cleared(text))}")


def left(ends: float) -> float:
    """Return the seconds until *ends*, a time of `time.monotonic`, or raise."""
    left_s = ends - time.monotonic()
    if left_s <= 0:
        raise TimeoutError
    return left_s


class Timed(io.RawIOBase):
    """*sock*, on which all that ends past *ends* is a `TimeoutError`.

    It has what `http.client` asks of a socket. A socket's own limit is for each
    read or write alone, and a trickle would never meet it.
    """

    def __init__(self, sock: socket.socket, ends: float) -> None:
        """Take *sock* over, to close it too; *ends* is of `time.monotonic`."""
        self._sock = sock
        self._ends = ends

    def readable(self) -> bool:
        """Say that it can be read, as a buffer over it asks."""
        return True

    def readinto(self, into: "WriteableBuffer") -> int:
        """Wait for a next byte only as long as is left."""
        self._sock.settimeout(left(self._ends))
        return self._sock.recv_into(into)

    def sendall(self, sent: bytes) -> None:
        """Send all of *sent* in what is left."""
        # A socket's limit is for the whole of a `sendall`.
        self._sock.settimeout(left(self._ends))
        self._sock.sendall(sent)

    def makefile(self, _mode: str) -> io.BufferedReader:
        """Return the file that `http.client` reads an answer from."""
        return io.BufferedReader(self)

    def close(self) -> None:
        """Close the socket too."""
        super().close()
        self._sock.close()


def addresses(host: str, port: int, ends: float) -> list[str]:
    """Look *host* up, on a thread, as the lookup takes no limit of its own."""
    found: SimpleQueue[list[str] | Exception] = SimpleQueue()

    def look() -> None:
        try:
            listed = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except Exception as lost:  # noqa: BLE001 — raised again where it is waited for
            found.put(lost)
        else:
            found.put([str(to[0]) for *_, to in listed])

    # The thread inherits the mask, and a signal must cut in on the wait below.
    held = signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())
    try:
        threading.Thread(target=look, daemon=True).start()
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)
    try:
        got = found.get(timeout=left(ends))
    except Empty:
        raise TimeoutError from None
    if isinstance(got, Exception):
        raise got
    return got


def connect(at: SplitResult, tls: ssl.SSLContext | None, ends: float) -> socket.socket:
    """Connect to the first address of *at* that takes it, over *tls* if given."""
    host = at.hostname or ""
    port = at.port or (443 if tls else 80)
    found = addresses(host, port, ends)
    lost = OSError()
    for turn, ip in enumerate(found):
        try:
            # A dead address leaves the next ones their share of what is left.
            share = left(ends) / (len(found) - turn)
            sock = socket.create_connection((ip, port), share)
        except OSError as failed:
            lost = failed
            continue
        try:
            # As `http.client` does: a body must not wait on its headers' ACK.
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(left(ends))
            return tls.wrap_socket(sock, server_hostname=host) if tls else sock
        except BaseException:
            sock.close()
            raise
    raise lost


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def call(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: Mapping[str, object] | bytes | None = None,
    wait_s: float = GITHUB_S,
) -> Answer:
    """Send one request, and follow no redirect: it would carry a secret along.

    A *body* of bytes is JSON already, and goes as it is.
    """
    ends = time.monotonic() + wait_s
    at = urlsplit(url)
    host = at.hostname or ""
    if at.scheme == "http":
        tls, link = None, http.client.HTTPConnection(host, at.port)
    else:
        tls = ssl.create_default_context()
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        link = http.client.HTTPSConnection(host, at.port, context=tls)
    head = {"User-Agent": "24dev-step", "Accept": "application/json", **(headers or {})}
    if body is not None:
        head["Content-Type"] = "application/json"
    sent = json.dumps(body).encode() if isinstance(body, Mapping) else body
    target = (at.path or "/") + (f"?{at.query}" if at.query else "")
    try:
        link.sock = cast("socket.socket", Timed(connect(at, tls, ends), ends))
        link.request(method, target, sent, head)
        got = http.client.HTTPResponse(link.sock, method=method)
        got.begin()
        text = got.read(MOST)
        # `read` says nothing of an answer cut short, or that came late at once.
        if got.length:
            raise http.client.IncompleteRead(text, got.length)
        left(ends)
    except (OSError, http.client.HTTPException) as lost:
        raise NoAnswerError(type(lost).__name__) from None
    finally:
        link.close()
    try:
        said: object = json.loads(text)
    except (ValueError, RecursionError):
        said = None
    named = {name.lower(): value for name, value in got.getheaders()}
    return Answer(got.status, named, said)


def fields(said: object) -> Mapping[str, object]:
    return cast("dict[str, object]", said) if isinstance(said, dict) else {}


def provable() -> None:
    """Raise unless GitHub gives this job a proof; keep the token that asks for it."""
    # GitHub masks it itself.
    keep(os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", ""))
    if not os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"):
        msg = "GitHub gives this job no proof: it needs `id-token: write`."
        raise StepError(msg)


def prove(audience: str) -> str:
    """Get GitHub's proof for *audience* of which job this is, good for five minutes."""
    url = f"{os.environ['ACTIONS_ID_TOKEN_REQUEST_URL']}&audience={audience}"
    token = os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
    try:
        answer = call("GET", url, headers=bearer(token))
    except NoAnswerError as lost:
        msg = f"GitHub gave no answer when asked for its proof ({lost})."
        raise StepError(msg) from None
    proof = answer.body.get("value")
    if answer.status != http.client.OK or not isinstance(proof, str):
        msg = f"GitHub gave no proof of this job: it answered {answer.status}."
        raise StepError(msg)
    mask(proof)
    return proof


def given(name: str) -> str:
    """Return the input *name*, less the blanks a pasted secret can end on."""
    value = os.environ[name.upper().replace("-", "_")].strip()
    if not value:
        msg = f"The input `{name}` is empty."
        raise StepError(msg)
    return value


def address(name: str) -> str:
    """Return the input *name*, the address of one of 24dev's services."""
    value = given(name)
    at = urlsplit(value)
    # Plain http is for a stand-in on this machine, which no network is before.
    if at.scheme != "https" and at.hostname != "127.0.0.1":
        msg = f"The input `{name}` is no https:// address."
        raise StepError(msg)
    if at.path not in ("", "/") or at.query or at.fragment:
        msg = f"The input `{name}` has more than a host: leave out what follows it."
        raise StepError(msg)
    return value.rstrip("/")


def run(step: Callable[[], None], *, green: bool = False) -> int:
    """Run *step*, and return its exit code, a failure said without a traceback.

    A *green* step's code is 0 whatever became of it, and its failure a warning.
    """
    try:
        step()
    except StepError as failed:
        why = str(failed)
    except Exception as broke:  # noqa: BLE001 — Python would print it, and one can quote a token
        why = f"The step broke: {type(broke).__name__}."
    else:
        return 0
    tell("warning" if green else "error", why)
    return 0 if green else 1
