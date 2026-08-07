"""A stand-in for KeePassXC's browser-integration socket, so the resolver's answers can be pinned.

It speaks the protocol `kpxc_protocol.py` implements — raw JSON on a unix socket, a public-key
exchange in the clear, then NaCl boxes sealed under the request's nonce plus one — and is written
against that module rather than against a reading of KeePassXC, so the two cannot disagree about
the wire.

What it is for: producing, on demand and in order, the replies a real KeePassXC gives only in
states a test cannot arrange — a locked database, a forgotten association, a declined prompt, an
error code nobody has named. Whether the plugin talks to the real thing at all is settled
elsewhere, against a running KeePassXC; what is settled here is what the resolver does with each
answer.

Driven by the environment:
  FAKE_SOCKET  the unix socket to listen on
  FAKE_MODE    ok | several | emptypw | nologins | locked | notassociated | denied | unnamed
  FAKE_VALUE   the password the `ok` mode returns
  FAKE_LOGIN   the login on that entry
"""
import json
import os
import socket
import sys
import time

from nacl.public import Box, PrivateKey, PublicKey

# No __pycache__ beside the plugin: the catalogue pins that directory by its digest, so a stray
# compiled module would make an installed plugin read as MODIFIED — a test that reports its own
# subject as tampered with. The resolver sets this for the same reason.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import kpxc_protocol as proto  # noqa: E402

MODE = os.environ.get("FAKE_MODE", "ok")
VALUE = os.environ.get("FAKE_VALUE", "s3cr3t-value")
LOGIN = os.environ.get("FAKE_LOGIN", "alice")
PATH = os.environ["FAKE_SOCKET"]

# KeePassXC's own numbering, named in the client module. Reusing it rather than restating the
# integers keeps the stand-in honest about which state it is imitating.
ERRORS = {
    "locked": proto.ERROR_DATABASE_NOT_OPENED,
    "notassociated": proto.ERROR_ASSOCIATION_FAILED,
    "denied": proto.ERROR_ACTION_DENIED,
    "nologins": proto.ERROR_NO_LOGINS_FOUND,
    "unnamed": 42,
}


def entry(login, password):
    return {"login": login, "name": "an entry", "password": password, "uuid": "u-%s" % login}


def logins_reply():
    if MODE == "several":
        entries = [entry("alice", "first"), entry("bob", "second")]
    elif MODE == "emptypw":
        entries = [entry(LOGIN, "")]
    else:
        entries = [entry(LOGIN, VALUE)]
    return {"count": len(entries), "entries": entries, "success": "true"}


def serve_one(conn):
    box = None
    while True:
        data = conn.recv(65536)
        if not data:
            return
        request = json.loads(data.decode("utf-8"))
        action = request.get("action")

        if action == "change-public-keys":
            # The one message in the clear. A locked database still completes the exchange: the
            # refusal comes on the request that follows, which is what makes "locked" and "not
            # associated" two different answers rather than one failed connection.
            secret = PrivateKey.generate()
            box = Box(secret, PublicKey(proto.unb64(request["publicKey"])))
            conn.sendall(json.dumps({
                "action": action,
                "publicKey": proto.b64(bytes(secret.public_key)),
                "version": "2.7.10-fake",
                "success": "true",
            }).encode("utf-8"))
            continue

        # What KeePassXC does with «ask before accessing credentials» on: it holds the request
        # while a human decides, and sends nothing until they click. Held rather than closed —
        # closing would surface as "closed the connection without replying", a different failure.
        if MODE == "silent":
            time.sleep(30)
            return

        # An error travels UNENCRYPTED, which is why the client reads it before decrypting.
        if MODE in ERRORS and not (MODE == "nologins" and action == "test-associate"):
            conn.sendall(json.dumps({
                "action": action,
                "errorCode": str(ERRORS[MODE]),
                "error": "refused by the stand-in",
            }).encode("utf-8"))
            continue

        nonce = proto.unb64(request["nonce"])
        if action == "test-associate":
            body = {"success": "true", "id": "fake-association"}
        elif action == "get-logins":
            body = logins_reply()
        else:
            body = {"success": "true"}
        sealed = box.encrypt(json.dumps(body).encode("utf-8"), proto.increment_nonce(nonce))
        conn.sendall(json.dumps({
            "action": action,
            "message": proto.b64(sealed.ciphertext),
            "nonce": proto.b64(proto.increment_nonce(nonce)),
        }).encode("utf-8"))


if os.path.exists(PATH):
    os.unlink(PATH)
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(PATH)
server.listen(8)
# Ready only once the socket is bound: the runner waits for this line rather than for a delay.
print("listening", flush=True)
while True:
    connection, _ = server.accept()
    try:
        serve_one(connection)
    except Exception as exc:  # noqa: BLE001 — one bad connection must not end the stand-in
        print("connection failed: %s" % exc, file=sys.stderr, flush=True)
    finally:
        connection.close()
