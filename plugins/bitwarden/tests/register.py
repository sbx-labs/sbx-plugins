#!/usr/bin/env python3
"""Create an account on a Bitwarden-compatible server, for the test suite beside this file.

The `bw` CLI cannot create an account: registration is client-side cryptography, and the server
never sees the master password. So a suite that wants a real vault to read has to derive the same
material a Bitwarden client derives — a master key from the password, a random symmetric key
protected with it, and an RSA key pair the server stores for sharing. That is what this does, and
nothing more: it makes the account the suite then drives with the real CLI.

Everything here is throwaway. The keys protect a vault that exists for the length of one test run,
in a container whose storage is a tmpfs, so they are passed to `openssl` on its command line where
a real key never should be.

    register.py <base-url> <email> <password> <ca-file>

Needs python3 and openssl, both of which the suite checks for before calling this.
"""

import base64
import hashlib
import hmac
import json
import ssl
import subprocess
import sys
import urllib.error
import urllib.request

# The KDF the current Bitwarden clients default to (PBKDF2-SHA256). The server is told which one
# was used, so this only has to agree with itself and with what `bw login` will re-derive.
ITERATIONS = 600000


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def hkdf_expand(prk: bytes, info: bytes, length: int = 32) -> bytes:
    """HKDF-Expand (RFC 5869), which is how a Bitwarden client stretches the master key."""
    okm, block, counter = b"", b"", 1
    while len(okm) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        okm += block
        counter += 1
    return okm[:length]


def openssl(args: list[str], stdin: bytes = b"") -> bytes:
    done = subprocess.run(
        ["openssl", *args], input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    if done.returncode != 0:
        raise SystemExit(f"openssl {' '.join(args)} failed: {done.stderr.decode()[:200]}")
    return done.stdout


def enc_string(key: bytes, data: bytes) -> str:
    """An EncString of type 2: AES-256-CBC then HMAC-SHA256, written `2.iv|ct|mac`.

    The key is 64 bytes: the first half encrypts, the second authenticates.
    """
    enc_key, mac_key = key[:32], key[32:64]
    iv = openssl(["rand", "16"])
    ct = openssl(
        ["enc", "-aes-256-cbc", "-K", enc_key.hex(), "-iv", iv.hex()],
        stdin=data,
    )
    mac = openssl(
        ["dgst", "-sha256", "-mac", "HMAC", "-macopt", f"hexkey:{mac_key.hex()}", "-binary"],
        stdin=iv + ct,
    )
    return f"2.{b64(iv)}|{b64(ct)}|{b64(mac)}"


def rsa_pair() -> tuple[str, bytes]:
    """A 2048-bit RSA pair: the public half as DER, the private half as PKCS#8 DER.

    The account is unusable without one — `bw login` reads the private key while it opens the
    vault, and fails on an account registered without it.
    """
    private_pem = openssl(["genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"])
    private_der = openssl(["pkcs8", "-topk8", "-nocrypt", "-outform", "DER"], stdin=private_pem)
    public_der = openssl(["pkey", "-pubout", "-outform", "DER"], stdin=private_pem)
    return b64(public_der), private_der


def main() -> int:
    base, email, password, ca_file = sys.argv[1:5]

    # The master key is derived from the password with the e-mail as the salt, exactly as a client
    # does; the hash sent to the server is one more PBKDF2 round over it, so the server can check
    # the password without ever being able to derive the key that decrypts the vault.
    master_key = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), email.lower().strip().encode(), ITERATIONS, 32
    )
    master_password_hash = b64(
        hashlib.pbkdf2_hmac("sha256", master_key, password.encode(), 1, 32)
    )
    stretched = hkdf_expand(master_key, b"enc") + hkdf_expand(master_key, b"mac")

    user_key = openssl(["rand", "64"])
    public_key, private_der = rsa_pair()

    payload = {
        "email": email,
        "name": "sbx plugin tests",
        "masterPasswordHash": master_password_hash,
        "masterPasswordHint": None,
        "key": enc_string(stretched, user_key),
        "keys": {
            "publicKey": public_key,
            "encryptedPrivateKey": enc_string(user_key, private_der),
        },
        "kdf": 0,
        "kdfIterations": ITERATIONS,
    }

    request = urllib.request.Request(
        base + "/identity/accounts/register",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    context = ssl.create_default_context(cafile=ca_file)
    try:
        with urllib.request.urlopen(request, context=context) as response:
            return 0 if response.status in (200, 204) else 1
    except urllib.error.HTTPError as e:
        print(f"register: {e.code} {e.read().decode()[:300]}", file=sys.stderr)
        return 1
    except urllib.error.URLError as e:
        print(f"register: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
