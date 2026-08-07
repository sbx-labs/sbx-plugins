"""The KeePassXC browser-integration protocol, the part `associate` and `resolve` share.

The channel is a unix socket KeePassXC listens on when its browser integration is enabled. It
carries raw JSON — no length prefix — and every message after the initial key exchange is a NaCl
box (Curve25519-XSalsa20-Poly1305) between an ephemeral client key and the host's ephemeral key.
A reply is sealed under the request's nonce **incremented by one**, little-endian.

What matters here, and why this channel is used at all: KeePassXC answers from the database it
holds **unlocked in memory**. Nothing on disk unlocks anything. Lock the database and every
request fails with `errorCode` 1 — the whole point.

Error text from KeePassXC is localized (it comes back in the user's language), so nothing here
ever matches on it. Decisions are made on `errorCode` alone.
"""

import base64
import json
import os
import socket

from nacl.public import Box, PrivateKey, PublicKey
from nacl.utils import random as nacl_random

NONCE_BYTES = 24
SOCKET_NAME = "org.keepassxc.KeePassXC.BrowserServer"

# Long enough for a person to read a prompt and decide. With "ask before accessing credentials"
# enabled, KeePassXC does not answer a request until the user clicks, so this bounds a human, not
# a machine. It still bounds it: unattended, the launch fails closed rather than hanging forever
# (sbx waits on the plugin without a deadline of its own). `SBX_KEEPASS_TIMEOUT` overrides it.
def _timeout():
    raw = os.environ.get("SBX_KEEPASS_TIMEOUT")
    if raw:
        try:
            value = float(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return 90.0


TIMEOUT_SECONDS = _timeout()

# KeePassXC's own error numbers. Only those acted upon are named, and only after being seen on the
# wire — the numbering is not part of any published contract, so an unnamed code is reported by
# number rather than guessed at.
ERROR_DATABASE_NOT_OPENED = 1  # observed: any request while the database is locked
ERROR_ACTION_DENIED = 6  # the user declined the prompt
ERROR_ASSOCIATION_FAILED = 8  # observed: an id/key KeePassXC does not know
ERROR_NO_LOGINS_FOUND = 15  # no entry matches the URL


class ProtocolError(Exception):
    """A failure that must abort: the channel, the association, or the database state."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def socket_paths(runtime_dir=None):
    """Where KeePassXC may be listening, most specific first.

    The plain name in $XDG_RUNTIME_DIR is a symlink to the sandboxed location on distributions
    that confine KeePassXC; both are tried so neither packaging needs a special case.

    SBX_KEEPASS_SOCKET names the socket outright and wins over both. A packaging this list does
    not anticipate puts the socket somewhere only the user knows, and the manifest cannot be
    edited to reach it: doing so changes the plugin's digest, so it would read as MODIFIED and be
    undone by the next reinstall. The variable is declared in `allow_env_paths`, so setting it
    both tells this code where to look and binds that path into the sandbox.
    """
    override = os.environ.get("SBX_KEEPASS_SOCKET")
    if override:
        return [override]
    runtime = runtime_dir or os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return []
    return [
        os.path.join(runtime, "app", "org.keepassxc.KeePassXC", SOCKET_NAME),
        os.path.join(runtime, SOCKET_NAME),
    ]


def b64(raw):
    return base64.b64encode(raw).decode("ascii")


def unb64(text):
    return base64.b64decode(text)


def increment_nonce(nonce):
    """The nonce a reply is sealed under: the request's, plus one, little-endian.

    This mirrors TweetNaCl's `increment`, which the browser extension and KeePassXC both use.
    """
    out = bytearray(nonce)
    carry = 1
    for i, byte in enumerate(out):
        total = byte + carry
        out[i] = total & 0xFF
        carry = total >> 8
        if not carry:
            break
    return bytes(out)


class Client:
    """One connection to KeePassXC: key exchange, then sealed request/reply."""

    def __init__(self, runtime_dir=None):
        self._sock = None
        self._box = None
        self._secret_key = PrivateKey.generate()
        self._client_id = b64(nacl_random(NONCE_BYTES))
        self._runtime_dir = runtime_dir

    @property
    def public_key(self):
        return b64(bytes(self._secret_key.public_key))

    def connect(self):
        candidates = socket_paths(self._runtime_dir)
        if not candidates:
            raise ProtocolError(
                "XDG_RUNTIME_DIR is not set, so the KeePassXC socket cannot be located — "
                "set SBX_KEEPASS_SOCKET to its path"
            )
        last = None
        for path in candidates:
            if not os.path.exists(path):
                continue
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(TIMEOUT_SECONDS)
            try:
                sock.connect(path)
            except OSError as exc:
                last = exc
                sock.close()
                continue
            self._sock = sock
            return path
        raise ProtocolError(
            "cannot reach KeePassXC on %s%s — is it running with browser integration enabled?"
            % (" or ".join(candidates), ": %s" % last if last else "")
        )

    def _send(self, payload):
        self._sock.sendall(json.dumps(payload).encode("utf-8"))
        chunks = []
        while True:
            chunk = self._sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            try:
                return json.loads(b"".join(chunks).decode("utf-8"))
            except ValueError:
                # A reply larger than one read: keep going until it parses.
                continue
        raise ProtocolError("KeePassXC closed the connection without replying")

    def handshake(self):
        """Exchange public keys — the one message that travels in the clear."""
        reply = self._send(
            {
                "action": "change-public-keys",
                "publicKey": self.public_key,
                "nonce": b64(nacl_random(NONCE_BYTES)),
                "clientID": self._client_id,
            }
        )
        _raise_for_error(reply)
        host_key = reply.get("publicKey")
        if not host_key:
            raise ProtocolError("KeePassXC did not return its public key")
        self._box = Box(self._secret_key, PublicKey(unb64(host_key)))
        return reply.get("version")

    def request(self, action, payload):
        """Send one sealed request and return its decrypted reply."""
        if self._box is None:
            raise ProtocolError("the key exchange has not run")
        nonce = nacl_random(NONCE_BYTES)
        body = dict(payload)
        body["action"] = action
        sealed = self._box.encrypt(json.dumps(body).encode("utf-8"), nonce)
        reply = self._send(
            {
                "action": action,
                "message": b64(sealed.ciphertext),
                "nonce": b64(nonce),
                "clientID": self._client_id,
            }
        )
        # An error comes back unencrypted, so it is read before any decryption is attempted.
        _raise_for_error(reply)
        if "message" not in reply:
            raise ProtocolError("KeePassXC replied without a payload to `%s`" % action)
        opened = self._box.decrypt(unb64(reply["message"]), increment_nonce(nonce))
        return json.loads(opened.decode("utf-8"))

    def close(self):
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None


def _raise_for_error(reply):
    if "errorCode" not in reply:
        return
    try:
        code = int(reply["errorCode"])
    except (TypeError, ValueError):
        code = None
    if code == ERROR_DATABASE_NOT_OPENED:
        raise ProtocolError(
            "the KeePassXC database is locked — unlock it in KeePassXC and try again", code
        )
    if code == ERROR_ASSOCIATION_FAILED:
        raise ProtocolError(
            "KeePassXC does not recognise this client — run the plugin's `associate` once", code
        )
    if code == ERROR_ACTION_DENIED:
        raise ProtocolError("the request was declined in KeePassXC", code)
    if code == ERROR_NO_LOGINS_FOUND:
        # Not a failure of the channel: the caller turns it into a clean absent.
        raise ProtocolError("KeePassXC found no matching entry", code)
    # Anything else is reported by number, never by KeePassXC's own text, which is localized.
    raise ProtocolError("KeePassXC refused the request (error %s)" % reply["errorCode"], code)
