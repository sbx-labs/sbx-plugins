#!/usr/bin/env python3
"""Behaviour tests for the aws-sigv4 signer plugin.

Three layers, and each answers a different question.

**Do the signing primitives agree with AWS?** They are run against cases of AWS's own Signature
Version 4 test suite, embedded here as literals. A signature has no partially correct form: either
the canonical request is byte-identical to what AWS computed or the request is rejected, so these
pin the parts an implementation gets wrong -- path normalization, encoding, query ordering,
whitespace folding in a header value.

Two cases of that suite are left out on purpose, and it is worth saying why rather than quietly
picking around them: `post-x-www-form-urlencoded` and `post-x-www-form-urlencoded-parameters` are
inconsistent with themselves. Their recorded string-to-sign does not contain the hash of their own
recorded canonical request, so no implementation can satisfy both files. `get-header-value-multiline`
is left out too: it uses obsolete line folding, which no signer here can be shown, since sbx parses
a request head before this plugin is asked about it.

**Does the plugin sign a request the way it says it does?** `Signer.sign` is called at a fixed
timestamp -- it takes the time as an argument, so nothing in the shipped code exists for testing --
and its Authorization header is compared to a literal.

**Does it speak the protocol?** The executable is run as a subprocess and spoken to exactly as sbx
speaks to it: a handshake, then one question per request. This is where the refusals are: an
absent access key id, a hostname whose scope cannot be read, a request whose body has no digest.

The plugin is invoked directly rather than through a reproduction of sbx's sandbox. A hand-written
cage would be a second copy of what sbx builds, and a copy that drifts stops testing what ships
without ever failing.

The AWS test vectors are from the AWS Signature Version 4 test suite, Apache License 2.0.
"""

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import time

sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.join(HERE, os.pardir, "sign")

SECRET = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
AKID = "AKIDEXAMPLE"
EPOCH = "19700101T000000Z"
EMPTY = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
TOKEN = "FQoGZXIvYXdzEExampleSessionToken"
# The SHA-256 of `hello world`, standing for a digest sbx computed over a body it held.
HELD = "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9"

failures = []
checks = [0]


def check(what, got, want):
    checks[0] += 1
    if got != want:
        failures.append("%s\n     got: %r\n    want: %r" % (what, got, want))


# --------------------------------------------------------------- AWS's own vectors

VECTORS = [
    (
        'get-vanilla',
        'GET / HTTP/1.1\nHost:example.amazonaws.com\nX-Amz-Date:20150830T123600Z',
        'GET\n/\n\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\n\nhost;x-amz-date\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, SignedHeaders=host;x-amz-date, Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31',
    ),
    (
        'get-unreserved',
        'GET /-._~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz HTTP/1.1\nHost:example.amazonaws.com\nX-Amz-Date:20150830T123600Z',
        'GET\n/-._~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz\n\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\n\nhost;x-amz-date\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, SignedHeaders=host;x-amz-date, Signature=07ef7494c76fa4850883e2b006601f940f8a34d404d0cfa977f52a65bbf5f24f',
    ),
    (
        'get-vanilla-query-order-key-case',
        'GET /?Param2=value2&Param1=value1 HTTP/1.1\nHost:example.amazonaws.com\nX-Amz-Date:20150830T123600Z',
        'GET\n/\nParam1=value1&Param2=value2\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\n\nhost;x-amz-date\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, SignedHeaders=host;x-amz-date, Signature=b97d918cfa904a5beff61c982a1b6f458b799221646efd99d3219ec94cdf2500',
    ),
    (
        'get-vanilla-utf8-query',
        'GET /?ሴ=bar HTTP/1.1\nHost:example.amazonaws.com\nX-Amz-Date:20150830T123600Z',
        'GET\n/\n%E1%88%B4=bar\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\n\nhost;x-amz-date\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, SignedHeaders=host;x-amz-date, Signature=2cdec8eed098649ff3a119c94853b13c643bcf08f8b0a1d91e12c9027818dd04',
    ),
    (
        'get-header-value-trim',
        'GET / HTTP/1.1\nHost:example.amazonaws.com\nMy-Header1: value1\nMy-Header2: "a   b   c"\nX-Amz-Date:20150830T123600Z',
        'GET\n/\n\nhost:example.amazonaws.com\nmy-header1:value1\nmy-header2:"a b c"\nx-amz-date:20150830T123600Z\n\nhost;my-header1;my-header2;x-amz-date\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, SignedHeaders=host;my-header1;my-header2;x-amz-date, Signature=acc3ed3afb60bb290fc8d2dd0098b9911fcaa05412b367055dee359757a9c736',
    ),
    (
        'get-space',
        'GET /example space/ HTTP/1.1\nHost:example.amazonaws.com\nX-Amz-Date:20150830T123600Z',
        'GET\n/example%20space/\n\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\n\nhost;x-amz-date\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, SignedHeaders=host;x-amz-date, Signature=652487583200325589f1fba4c7e578f72c47cb61beeca81406b39ddec1366741',
    ),
    (
        'get-slashes',
        'GET //example// HTTP/1.1\nHost:example.amazonaws.com\nX-Amz-Date:20150830T123600Z',
        'GET\n/example/\n\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\n\nhost;x-amz-date\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, SignedHeaders=host;x-amz-date, Signature=9a624bd73a37c9a373b5312afbebe7a714a789de108f0bdfe846570885f57e84',
    ),
    (
        'get-relative-relative',
        'GET /example1/example2/../.. HTTP/1.1\nHost:example.amazonaws.com\nX-Amz-Date:20150830T123600Z',
        'GET\n/\n\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\n\nhost;x-amz-date\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, SignedHeaders=host;x-amz-date, Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31',
    ),
    (
        'post-sts-header-before',
        'POST / HTTP/1.1\nHost:example.amazonaws.com\nX-Amz-Date:20150830T123600Z\nX-Amz-Security-Token:AQoDYXdzEPT//////////wEXAMPLEtc764bNrC9SAPBSM22wDOk4x4HIZ8j4FZTwdQWLWsKWHGBuFqwAeMicRXmxfpSPfIeoIYRqTflfKD8YUuwthAx7mSEI/qkPpKPi/kMcGdQrmGdeehM4IC1NtBmUpp2wUE8phUZampKsburEDy0KPkyQDYwT7WZ0wq5VSXDvp75YU9HFvlRd8Tx6q6fE8YQcHNVXAkiY9q6d+xo0rKwT38xVqr7ZD0u0iPPkUL64lIZbqBAz+scqKmlzm8FDrypNC9Yjc8fPOLn9FX9KSYvKTr4rvx3iSIlTJabIQwj2ICCR/oLxBA==',
        'POST\n/\n\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\nx-amz-security-token:AQoDYXdzEPT//////////wEXAMPLEtc764bNrC9SAPBSM22wDOk4x4HIZ8j4FZTwdQWLWsKWHGBuFqwAeMicRXmxfpSPfIeoIYRqTflfKD8YUuwthAx7mSEI/qkPpKPi/kMcGdQrmGdeehM4IC1NtBmUpp2wUE8phUZampKsburEDy0KPkyQDYwT7WZ0wq5VSXDvp75YU9HFvlRd8Tx6q6fE8YQcHNVXAkiY9q6d+xo0rKwT38xVqr7ZD0u0iPPkUL64lIZbqBAz+scqKmlzm8FDrypNC9Yjc8fPOLn9FX9KSYvKTr4rvx3iSIlTJabIQwj2ICCR/oLxBA==\n\nhost;x-amz-date;x-amz-security-token\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, SignedHeaders=host;x-amz-date;x-amz-security-token, Signature=85d96828115b5dc0cfc3bd16ad9e210dd772bbebba041836c64533a82be05ead',
    ),
    (
        'post-vanilla-query',
        'POST /?Param1=value1 HTTP/1.1\nHost:example.amazonaws.com\nX-Amz-Date:20150830T123600Z',
        'POST\n/\nParam1=value1\nhost:example.amazonaws.com\nx-amz-date:20150830T123600Z\n\nhost;x-amz-date\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
        'AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, SignedHeaders=host;x-amz-date, Signature=28038455d6de14eafc1f9222cf5aa6f1a96197d7deb8263271d420d138af7f11',
    ),
]


def load_plugin():
    spec = importlib.util.spec_from_loader(
        "aws_sigv4",
        importlib.machinery.SourceFileLoader("aws_sigv4", PLUGIN),
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_vector(sign, raw_request, want_creq, want_authz):
    """Rebuild one vector's canonical request from the plugin's own primitives."""
    head = raw_request.split("\n\n")[0]
    lines = head.split("\n")
    line = lines[0][: lines[0].rindex(" HTTP/")]
    method, _, target = line.partition(" ")
    headers = []
    for raw in lines[1:]:
        name, _, value = raw.partition(":")
        headers.append((name, value))
    stamp = dict((n.lower(), v.strip()) for n, v in headers)["x-amz-date"]
    path, _, query = target.partition("?")

    block, names = sign.canonical_headers(headers)
    creq = "\n".join([
        method,
        sign.canonical_uri(path, "service"),
        sign.canonical_query(query),
        block,
        names,
        EMPTY,
    ])
    scope = "%s/us-east-1/service/aws4_request" % stamp[:8]
    to_sign = "\n".join([
        "AWS4-HMAC-SHA256",
        stamp,
        scope,
        sign.hashlib.sha256(creq.encode("utf-8")).hexdigest(),
    ])
    key = sign.signing_key(SECRET, stamp[:8], "us-east-1", "service")
    signature = sign.hmac.new(key, to_sign.encode("utf-8"), sign.hashlib.sha256).hexdigest()
    authz = "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s" % (
        AKID, scope, names, signature)
    return creq, authz


def test_vectors(sign):
    for name, raw, want_creq, want_authz in VECTORS:
        creq, authz = run_vector(sign, raw, want_creq, want_authz)
        check("vector %s: canonical request" % name, creq, want_creq)
        check("vector %s: authorization" % name, authz, want_authz)


# ------------------------------------------------------- reading the scope off a host

SCOPES = [
    ("s3.eu-west-3.amazonaws.com", ("s3", "eu-west-3")),
    ("seau.s3.eu-west-3.amazonaws.com", ("s3", "eu-west-3")),
    ("mon.seau.avec.points.s3.eu-west-3.amazonaws.com", ("s3", "eu-west-3")),
    ("s3.amazonaws.com", ("s3", "us-east-1")),
    ("iam.amazonaws.com", ("iam", "us-east-1")),
    ("dynamodb.us-east-1.amazonaws.com", ("dynamodb", "us-east-1")),
    ("s3-eu-west-1.amazonaws.com", ("s3", "eu-west-1")),
    ("s3.dualstack.ap-southeast-2.amazonaws.com", ("s3", "ap-southeast-2")),
    ("s3-fips.us-gov-west-1.amazonaws.com", ("s3", "us-gov-west-1")),
    ("dynamodb.cn-north-1.amazonaws.com.cn", ("dynamodb", "cn-north-1")),
    ("lambda.eu-central-1.api.aws", ("lambda", "eu-central-1")),
    ("abc123.execute-api.eu-west-1.amazonaws.com", ("execute-api", "eu-west-1")),
    # Not an AWS endpoint: read as nothing, which is what makes the override the only way in.
    ("compte.r2.cloudflarestorage.com", (None, None)),
    ("minio.example.com", (None, None)),
    ("s3.example.org", (None, None)),
]


def test_scopes(sign):
    for host, want in SCOPES:
        check("scope of %s" % host, sign.derive_scope(host), want)


# ------------------------------------------------------------- the plugin's own signing

def test_signing(sign):
    signer = sign.Signer(SECRET, AKID, "", "s3", "eu-west-3")
    epoch = time.gmtime(0)
    bucket = "seau.s3.eu-west-3.amazonaws.com"

    out, label = signer.sign("GET", bucket, 443, "/dossier/objet.txt", {}, epoch)
    check(
        "a bodyless GET is signed over the empty payload",
        out["Authorization"],
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/19700101/eu-west-3/s3/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date, "
        "Signature=4f014a7e9c4c3b28ddbcc807132b5395504eb3b1c6c209326f5699e12915de23",
    )
    check("the date it signed for is the date it sets", out["X-Amz-Date"], EPOCH)
    check("the digest it signed is the digest it sets", out["X-Amz-Content-Sha256"], EMPTY)
    check("no session token, no token header", "X-Amz-Security-Token" in out, False)
    check("the label names the scope and the identity's tail", label,
          "s3/eu-west-3 as ...MPLE, empty payload")

    with_token = sign.Signer(SECRET, AKID, TOKEN, "s3", "eu-west-3")
    out, _ = with_token.sign("GET", bucket, 443, "/dossier/objet.txt", {}, epoch)
    check(
        "a session token is signed as well as sent",
        out["Authorization"],
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/19700101/eu-west-3/s3/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date;x-amz-security-token, "
        "Signature=5f9d2749e085a535163c300efa41e3bb635617e04174e5c09e5795b1cb486bf4",
    )
    check("the token reaches the request", out["X-Amz-Security-Token"], TOKEN)

    out, label = signer.sign(
        "PUT", bucket, 443, "/dossier/objet.txt",
        {"content-length": "11", "content-type": "text/plain"}, epoch)
    check(
        "a body S3 will accept unsigned is signed as unsigned",
        out["Authorization"],
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/19700101/eu-west-3/s3/aws4_request, "
        "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date, "
        "Signature=ae17932548d6de6f635cc43e61cc889b09a37d964159b07c68d478875d6ff3bc",
    )
    check("and the header says so", out["X-Amz-Content-Sha256"], "UNSIGNED-PAYLOAD")
    check("the label says which payload it signed", label,
          "s3/eu-west-3 as ...MPLE, unsigned payload")

    dynamo = sign.Signer(SECRET, AKID, "", "dynamodb", "us-east-1")
    out, label = dynamo.sign(
        "POST", "dynamodb.us-east-1.amazonaws.com", 443, "/",
        {
            "content-length": "42",
            "content-type": "application/x-amz-json-1.0",
            "x-amz-content-sha256": "a" * 64,
        },
        epoch,
    )
    check(
        "a digest the client computed is the one signed",
        out["Authorization"],
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/19700101/us-east-1/dynamodb/aws4_request, "
        "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date, "
        "Signature=386db8495725ce452f0d82bc8fed8e0d8f5b5a78330f2decacc87f01412cbcb7",
    )
    check("and it is put back on the request unchanged", out["X-Amz-Content-Sha256"], "a" * 64)
    check("the label says where the digest came from", label,
          "dynamodb/us-east-1 as ...MPLE, client digest")

    # The same target, signed for S3 and for another service: S3 signs the path as it goes on the
    # wire, every other service signs it encoded once more.
    target = "/pr%C3%A9fixe/a%20b"
    global_s3 = sign.Signer(SECRET, AKID, "", "s3", "us-east-1")
    out, _ = global_s3.sign(
        "GET", "seau.s3.amazonaws.com", 443, target + "?marker=x&list-type=2", {}, epoch)
    check(
        "S3 signs the path on the wire, and sorts the query",
        out["Authorization"],
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/19700101/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date, "
        "Signature=9e42931be4bb805487d94b881f077519e4edbfdc4d54ebec568d4b298d589da1",
    )
    api = sign.Signer(SECRET, AKID, "", "execute-api", "eu-west-1")
    out, _ = api.sign("GET", "abc.execute-api.eu-west-1.amazonaws.com", 443, target, {}, epoch)
    check(
        "every other service signs it encoded once more",
        out["Authorization"],
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/19700101/eu-west-1/execute-api/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date, "
        "Signature=64c1176ea822f42074b8774dae7822c8c2c8f1da3c2de14f24474f56c61b49db",
    )
    check(
        "which is what the canonical path looks like",
        sign.canonical_uri(target, "execute-api"),
        "/pr%25C3%25A9fixe/a%2520b",
    )
    check("where S3's is the target itself", sign.canonical_uri(target, "s3"), target)

    # A port outside the defaults belongs in the authority, and an S3-compatible endpoint is
    # reached exactly that way.
    compatible = sign.Signer(SECRET, AKID, "", "s3", "auto")
    out, _ = compatible.sign("GET", "minio.example.com", 9000, "/", {}, epoch)
    check(
        "a non-default port is part of the authority that gets signed",
        out["Authorization"],
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/19700101/auto/s3/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date, "
        "Signature=4ecfc5381df6d62b873340bc8c4567e9a1a62178498af728243a2e6c3373b077",
    )

    # The Host on the request wins over anything rebuilt from the destination, because it is what
    # the upstream receives.
    out, _ = signer.sign(
        "GET", "seau.s3.eu-west-3.amazonaws.com", 443, "/k",
        {"host": "autre.s3.eu-west-3.amazonaws.com"}, epoch)
    rebuilt, _ = signer.sign("GET", "autre.s3.eu-west-3.amazonaws.com", 443, "/k", {}, epoch)
    check("the Host header on the request is the one signed",
          out["Authorization"], rebuilt["Authorization"])

    # A request whose body has no digest is refused rather than signed over the wrong payload.
    for method, headers in [
        ("POST", {"content-length": "42"}),
        ("PUT", {"transfer-encoding": "chunked"}),
        ("POST", {}),
    ]:
        try:
            dynamo.sign(method, "dynamodb.us-east-1.amazonaws.com", 443, "/", headers, epoch)
            check("a body with no digest refuses (%s %r)" % (method, headers), "signed", "refused")
        except sign.Unsignable as refusal:
            check(
                "a body with no digest refuses (%s %r)" % (method, headers),
                "carries a body" in str(refusal),
                True,
            )

    # A digest is one token. Anything else is refused here rather than at AWS, where it would come
    # back as an authentication failure that says nothing about the header being malformed.
    try:
        dynamo.sign(
            "POST", "dynamodb.us-east-1.amazonaws.com", 443, "/",
            {"x-amz-content-sha256": "not a digest"}, epoch)
        check("a digest carrying whitespace refuses", "signed", "refused")
    except sign.Unsignable as refusal:
        check("a digest carrying whitespace refuses", "not a payload digest" in str(refusal), True)

    # And the cases that are provably bodyless are not refused.
    for method, headers in [
        ("GET", {}),
        ("HEAD", {}),
        ("DELETE", {}),
        ("POST", {"content-length": "0"}),
    ]:
        out, label = dynamo.sign(
            method, "dynamodb.us-east-1.amazonaws.com", 443, "/", headers, epoch)
        check("%s %r is signed over the empty payload" % (method, headers),
              out["X-Amz-Content-Sha256"], EMPTY)

    # ------------------------------------------------- a body sbx held and digested
    #
    # The case the refusals above exist for. sbx states the SHA-256 of the bytes it will forward,
    # and that is the one fact a signer could not derive from a request's head.
    dynamo_host = "dynamodb.us-east-1.amazonaws.com"
    held = {"held": True, "bytes": 11, "sha256": HELD}

    held_out, held_label = dynamo.sign(
        "POST", dynamo_host, 443, "/", {"content-length": "11"}, epoch, held)
    claimed_out, _ = dynamo.sign(
        "POST", dynamo_host, 443, "/",
        {"content-length": "11", "x-amz-content-sha256": HELD}, epoch)
    # An equivalence rather than a fresh literal: the client-digest path above is already checked
    # against a signature written down, so signing identically to it proves the held digest reaches
    # the canonical request by the same route, without a second expectation to keep in step.
    check("a digest sbx held signs exactly as one the client claimed",
          held_out["Authorization"], claimed_out["Authorization"])
    check("the digest sbx held is the one put on the request",
          held_out["X-Amz-Content-Sha256"], HELD)
    check("and the label says where it came from", held_label,
          "dynamodb/us-east-1 as ...MPLE, sbx digest")

    # sbx digested the bytes; the client only asserted something about them. A client whose
    # assertion was wrong would otherwise be signed into a signature mismatch at AWS.
    out, label = dynamo.sign(
        "POST", dynamo_host, 443, "/", {"x-amz-content-sha256": "a" * 64}, epoch, held)
    check("a digest of the bytes supersedes a claim about them",
          out["X-Amz-Content-Sha256"], HELD)
    check("and the label says which won", label, "dynamodb/us-east-1 as ...MPLE, sbx digest")

    # A literal AWS token is not a claim about the bytes, it chooses what the signature covers.
    # Nothing here may overrule that, held body or not.
    out, label = signer.sign(
        "PUT", bucket, 443, "/dossier/objet.txt",
        {"content-length": "11", "x-amz-content-sha256": "UNSIGNED-PAYLOAD"}, epoch, held)
    check("a literal token the client chose is honoured over a digest sbx holds",
          out["X-Amz-Content-Sha256"], "UNSIGNED-PAYLOAD")
    check("and the label names it as the client's", label,
          "s3/eu-west-3 as ...MPLE, client token")

    # S3 accepts an unsigned payload, but a real digest is strictly better and now available.
    out, label = signer.sign(
        "PUT", bucket, 443, "/dossier/objet.txt", {"content-length": "11"}, epoch, held)
    check("S3 signs the real digest where sbx holds the body",
          out["X-Amz-Content-Sha256"], HELD)
    check("and says so", label, "s3/eu-west-3 as ...MPLE, sbx digest")

    # Where sbx says it could not hold the body, the refusal repeats the reason it gave rather
    # than restating the general rule: the caller learns what about this request was the problem.
    try:
        dynamo.sign("POST", dynamo_host, 443, "/", {"content-length": "42"}, epoch,
                    {"held": False, "why": "it arrives as HTTP/2 DATA frames"})
        check("an unheld body still refuses", "signed", "refused")
    except sign.Unsignable as refusal:
        check("an unheld body refuses and repeats why",
              "it arrives as HTTP/2 DATA frames" in str(refusal), True)

    # A body stated as held but with nothing to sign over is a malformed statement, not a licence
    # to sign the empty payload over a request that carries bytes.
    for stated in [{"held": True, "bytes": 42}, {"held": True, "sha256": "not a digest"}]:
        try:
            dynamo.sign("POST", dynamo_host, 443, "/", {"content-length": "42"}, epoch, stated)
            check("a held body with no digest refuses (%r)" % stated, "signed", "refused")
        except sign.Unsignable as refusal:
            check("a held body with no digest refuses (%r)" % stated,
                  "stated no sha256" in str(refusal), True)


# ------------------------------------------------------------------------ the protocol

def converse(env, hello, asks):
    """Run the plugin as sbx runs it and collect its answers."""
    child = subprocess.Popen(
        [sys.executable, PLUGIN],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        text=True,
    )
    lines = [json.dumps(hello)] + [json.dumps(ask) for ask in asks]
    out, _ = child.communicate("\n".join(lines) + "\n", timeout=30)
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def hello_for(host, kind="plaintext", value=SECRET, version=1):
    return {
        "v": version,
        "signer": "aws-sigv4",
        "host": host,
        "sets": ["Authorization", "X-Amz-Date", "X-Amz-Content-Sha256", "X-Amz-Security-Token"],
        "sees": ["Host", "Content-Type", "Content-Length", "Transfer-Encoding",
                 "X-Amz-Content-Sha256"],
        "credential": {"kind": kind, "value": value},
    }


def test_protocol():
    base = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/tmp"}
    with_key = dict(base, AWS_ACCESS_KEY_ID=AKID)
    host = "seau.s3.eu-west-3.amazonaws.com"

    answers = converse(with_key, hello_for(host), [])
    check("the handshake is accepted", answers, [{"ok": True}])

    answers = converse(base, hello_for(host), [])
    check("no access key id, no signer", answers[0]["ok"], False)
    check("and the refusal names the variable",
          "AWS_ACCESS_KEY_ID" in answers[0]["error"], True)

    answers = converse(with_key, hello_for("minio.example.com"), [])
    check("a host whose scope cannot be read refuses", answers[0]["ok"], False)
    check("and the refusal names the way in",
          "SBX_SIGV4_SERVICE" in answers[0]["error"], True)

    answers = converse(
        dict(with_key, SBX_SIGV4_SERVICE="s3", SBX_SIGV4_REGION="auto"),
        hello_for("minio.example.com"),
        [{"seq": 1, "method": "GET", "host": "minio.example.com", "port": 9000,
          "target": "/", "headers": {}}],
    )
    check("the overrides are that way in", answers[0], {"ok": True})
    check("and they scope the signature",
          "/19700101/auto/s3/aws4_request" in answers[1]["headers"]["Authorization"]
          or "/auto/s3/aws4_request" in answers[1]["headers"]["Authorization"], True)

    answers = converse(with_key, hello_for(host, kind="marker", value="sbx-marker"), [])
    check("a marker cannot key an HMAC, so it refuses", answers[0]["ok"], False)

    answers = converse(with_key, hello_for(host, version=99), [])
    check("a protocol it does not speak refuses", answers[0]["ok"], False)

    answers = converse(with_key, hello_for(host, value=""), [])
    check("an empty credential refuses", answers[0]["ok"], False)

    asks = [
        {"seq": 7, "method": "GET", "host": host, "port": 443, "target": "/k", "headers": {}},
        {"seq": 8, "method": "GET", "host": host, "port": 443, "target": "/autre",
         "headers": {"Host": host}},
    ]
    answers = converse(with_key, hello_for(host), asks)
    check("each answer repeats the sequence it answers", [a["seq"] for a in answers[1:]], [7, 8])
    check("it sets exactly the headers its manifest declares",
          sorted(answers[1]["headers"]),
          ["Authorization", "X-Amz-Content-Sha256", "X-Amz-Date"])
    check("two targets do not share one signature",
          answers[1]["headers"]["Authorization"] != answers[2]["headers"]["Authorization"], True)
    check("the label reaches sbx", "s3/eu-west-3" in answers[1]["label"], True)
    check("and it never carries the key",
          SECRET in json.dumps(answers), False)

    dynamo_host = "dynamodb.us-east-1.amazonaws.com"
    answers = converse(
        with_key,
        hello_for(dynamo_host),
        [{"seq": 1, "method": "POST", "host": dynamo_host, "port": 443, "target": "/",
          "headers": {"Content-Length": "42"}}],
    )
    check("a body with no digest refuses over the wire", "error" in answers[1], True)
    check("and the refusal says what to do about it",
          "x-amz-content-sha256" in answers[1]["error"], True)

    # The same request, with the body sbx now holds stated in the question: it signs.
    answers = converse(
        with_key,
        hello_for(dynamo_host),
        [{"seq": 1, "method": "POST", "host": dynamo_host, "port": 443, "target": "/",
          "headers": {"Content-Length": "11"},
          "body": {"held": True, "bytes": 11, "sha256": HELD}}],
    )
    check("a body sbx held signs over the wire", "error" in answers[1], False)
    check("and the digest reaches the request",
          answers[1]["headers"]["X-Amz-Content-Sha256"], HELD)
    check("and the label says where it came from",
          answers[1]["label"].endswith(", sbx digest"), True)

    # A `body` that is not an object says nothing, and is refused rather than read past.
    answers = converse(
        with_key,
        hello_for(dynamo_host),
        [{"seq": 1, "method": "POST", "host": dynamo_host, "port": 443, "target": "/",
          "headers": {"Content-Length": "11"}, "body": "held"}],
    )
    check("a body stated as something other than an object refuses",
          "not an object" in answers[1].get("error", ""), True)

    answers = converse(with_key, hello_for(host), [{"not": "a question"}])
    check("a question it cannot read is refused, not crashed on", "error" in answers[1], True)


def main():
    if not os.path.exists(PLUGIN):
        sys.stderr.write("no plugin at %s\n" % PLUGIN)
        return 77
    sign = load_plugin()
    test_vectors(sign)
    test_scopes(sign)
    test_signing(sign)
    test_protocol()
    if failures:
        for failure in failures:
            sys.stderr.write("FAIL %s\n" % failure)
        sys.stderr.write("\n%d of %d checks failed\n" % (len(failures), checks[0]))
        return 1
    sys.stdout.write("%d checks passed\n" % checks[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
