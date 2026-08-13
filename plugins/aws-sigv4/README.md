# `aws-sigv4` — sign every request to AWS, from a key the sandbox never holds

A **signer** plugin for [sbx](https://github.com/gigi206/ops-cli). Every other plugin in this
store is a resolver: it answers *where a value comes from*, and sbx puts that value on the wire.
This one answers a question a resolved value cannot — *what does authenticating THIS request look
like?* — and AWS Signature Version 4 is the reason the question exists. A SigV4 signature is an
HMAC over the request's own method, path, query and headers, so no value formed before the
request existed can stand in for it.

What that buys, concretely: an agent working against AWS holds **nothing reusable**. There is no
access key in its environment, none in a `~/.aws/credentials` it can read, and nothing it could
copy out and replay elsewhere. Each request leaves the sandbox unsigned and arrives at AWS signed,
and the signature it carries is good for that one request.

## What runs where

sbx resolves the secret access key **on the host** and hands it to this plugin, which runs in a
sandbox of its own with no network at all. The plugin returns four headers at most; sbx puts them
on the request as it goes out. The sandbox your agent runs in sees none of it.

The headers sbx places are **strip-and-replaced**, meaning any copy the sandbox put there is
removed first. That is what lets an `aws` CLI or a boto3 run in the sandbox with placeholder
credentials: whatever it signs with is discarded, and this plugin's signature is the only one that
reaches AWS.

## Requirements

- `python3` **on your `PATH`**. That is the whole of it: SigV4 is HMAC-SHA256 and SHA-256, both in
  the standard library, so there is no third-party package here and nothing to audit but
  `plugin.toml` and `sign`.
- An AWS access key pair. The **secret** half is what sbx resolves through the `[[secret]]`
  declaration; the **access key id** is read from `AWS_ACCESS_KEY_ID` (it is an identifier, and it
  travels in clear inside every signature's credential scope).

## Install

```sh
sbx plugins store install sbx-plugins aws-sigv4
sbx plugins info aws-sigv4            # check the headers it may set and the sandbox grant
```

## Configure

A signer is named by the credential it forms, with `sign`:

```toml
[network]
mode  = "deny"
allow = ["mon-seau.s3.eu-west-3.amazonaws.com"]

[secret."mon-seau.s3.eu-west-3.amazonaws.com"]
from = "pass://aws/prod#secret_access_key"
sign = "aws-sigv4"
```

`from` may be any resolver in this store, or an `env://` for a key already in your shell. The
destination is one concrete host: sbx refuses a wildcard or a regex there, so a signer is only
ever shown the requests of the host its own declaration names.

Then set the identity in the environment sbx itself runs in:

```sh
export AWS_ACCESS_KEY_ID=AKIA...
sbx run -- aws s3 ls s3://mon-seau/
```

| Variable | What it does |
| --- | --- |
| `AWS_ACCESS_KEY_ID` | **Required.** The identity the signature is made under. |
| `AWS_SESSION_TOKEN` | A temporary credential's session token (STS, SSO, an instance role). Sent as `X-Amz-Security-Token` and covered by the signature. |
| `AWS_REGION`, `AWS_DEFAULT_REGION` | Override the region read from the hostname. |
| `SBX_SIGV4_REGION`, `SBX_SIGV4_SERVICE` | Override both, and the way to sign for an endpoint that is not AWS. |

Each can also be set in a `[plugin.aws-sigv4]` table in your global or a trusted project config,
which wins over the environment.

A session token is used for as long as the session lives and is not refreshed: sbx does not
restart a signer, because a signed credential has no token to renew. When a temporary credential
expires, AWS starts refusing, and the fix is a new launch.

## The service and the region

Both are read from the hostname, which is where AWS puts them:

| Endpoint | Signed as |
| --- | --- |
| `dynamodb.us-east-1.amazonaws.com` | `dynamodb` / `us-east-1` |
| `mon-seau.s3.eu-west-3.amazonaws.com` | `s3` / `eu-west-3` |
| `iam.amazonaws.com` | `iam` / `us-east-1` (a global endpoint names no region) |
| `s3-eu-west-1.amazonaws.com` | `s3` / `eu-west-1` (the legacy form) |
| `dynamodb.cn-north-1.amazonaws.com.cn` | `dynamodb` / `cn-north-1` |

Dual-stack and FIPS endpoints are read the same way, and a virtual-hosted bucket in front falls
away on its own, including one whose name contains dots. A hostname this cannot be read from is
refused **at the handshake**, before a single request has been asked about, and the refusal names
the two variables that settle it.

## Endpoints that are not AWS

MinIO, Cloudflare R2, Backblaze B2, Wasabi and the rest speak SigV4 but say nothing in their
hostnames about a service or a region. Name both, and this plugin signs for them:

```toml
[plugin.aws-sigv4]
env = { SBX_SIGV4_SERVICE = "s3", SBX_SIGV4_REGION = "auto" }
```

`auto` is what Cloudflare R2 expects; MinIO and most others accept any region their server was
configured with. A non-default port is part of the authority that gets signed, so an endpoint on
`:9000` works without further arrangement.

## The payload digest

A SigV4 signature covers a digest of the request body. A signer is shown a request's **head** and
never its body, which would leave a request with a body unsignable. The manifest's
`body_digest = "sha256"` is what closes that: sbx holds the body before it puts the question, and
states the SHA-256 of it in the question itself. The bytes stay on sbx's side; what crosses is a
fact about them.

So there are five ways to a digest, in this order and no sixth:

1. **The client chose a literal AWS token.** An `x-amz-content-sha256` that is not a hex digest
   (`UNSIGNED-PAYLOAD`, a streaming variant) is a choice about what the signature covers rather
   than a claim about the bytes, and it is honoured verbatim. Holding the body says nothing about
   it: an S3 streaming upload frames its own chunks, and a digest of those bytes is not what AWS
   verifies.
2. **sbx held the body.** The digest of exactly the bytes the upstream will receive. It supersedes
   a hex digest the client claimed, because a client whose claim was wrong would otherwise be
   signed into a signature mismatch AWS reports and this plugin could have prevented.
3. **The client computed one.** Every AWS SDK and every S3 client puts it on the request as
   `x-amz-content-sha256`. This is the path on HTTP/2, where sbx does not hold bodies.
4. **There is no body.** A `Content-Length: 0`, or a `GET`, `HEAD`, `DELETE`, `OPTIONS` or `TRACE`
   that declares no framing for one, is signed over the digest of the empty string.
5. **The service is S3**, which accepts the literal `UNSIGNED-PAYLOAD` in place of a digest.

What is left is **refused**, and the request is not sent. In practice that is one shape: a body to
a non-S3 service on **HTTP/2**, from a client that computed no digest of its own, because an
HTTP/2 request half may legitimately never end and sbx therefore states it as unheld. The refusal
reaches the caller as a `403` naming this plugin and repeating the reason sbx gave, and lands in
`sbx logs --feed signer` as a `refuse` line. It is not sent unsigned, because an unsigned request
would come back from AWS as an authentication error whose cause has nothing to do with the
credential.

A body larger than the buffer sbx holds is refused too, by sbx rather than by this plugin. A
`Content-Length` above the ceiling is read off the head and answered `413` with the reason
`signer-body-too-large`, before the client is invited to send it; a `chunked` one declares no
length and is discovered while being read, so it is answered `400 bad-request:chunked`.

## What it signs

`host` as it goes on the wire, `x-amz-date`, `x-amz-content-sha256`, `content-type` when the
request carries one, and `x-amz-security-token` when there is a session token. Not
`content-length`: sbx re-frames a chunked request with a synthesized one *after* this plugin has
answered, so signing the value seen here would sign a value the upstream never receives.

## The sandbox grant

`programs = ["python3"]`, six environment variables, and **no network, no state directory, no
host socket** — a signer may not declare any of the three, and would be refused for asking. This
process computes a signature and speaks to nobody.

It is handed the secret access key itself rather than a marker standing in for one, because an
HMAC is a function of the key: there is nothing to substitute. That is the labelled step down a
`reads_secret = true` manifest is for, and it is declared in the manifest that was reviewed rather
than in the config of the machine that runs it.

## What it does not do

- **Presigned URLs.** Those put the signature in the query string of a URL that is then used
  elsewhere, which is a reusable credential — the opposite of what a signer is for.
- **SigV4a** (`AWS4-ECDSA-P256-SHA256`), the multi-region variant.
- **Streaming signatures** (`STREAMING-AWS4-HMAC-SHA256-PAYLOAD`), where each chunk carries its
  own signature. A client that puts the token there has it honoured verbatim, but the chunk
  signatures are the client's to compute and it does not hold the key.
- **Anything about your AWS config.** `~/.aws/config`, profiles, SSO caches and role chaining are
  outside its sandbox and are never read. The identity is the key you named and nothing else.

## Tests

`tests/run` exercises the signer directly. It needs python3 and nothing else — no network, no AWS
account, and no credential of yours: every key it uses is AWS's own published example key.

```sh
"$(sbx plugins info aws-sigv4 | sed -n 's/^  exec: *//p' | xargs dirname)/tests/run"
```

They run in three layers. The signing primitives are checked against cases of **AWS's own
Signature Version 4 test suite**, embedded as literals, because a signature has no partially
correct form: either the canonical request is byte-identical to what AWS computed or the request
is rejected. The plugin's own signing is checked at a fixed timestamp against literal
Authorization headers, including which of the five ways to a payload digest wins over which. And
the executable is spoken to exactly as sbx speaks to it, which is where the refusals are checked:
an absent access key id, a hostname whose scope cannot be read, a body with no digest, and a body
sbx stated in a shape that says nothing.

Two cases of AWS's suite are deliberately left out, and `tests/suite.py` says so where it happens:
`post-x-www-form-urlencoded` and `post-x-www-form-urlencoded-parameters` are inconsistent with
themselves — their recorded string-to-sign does not contain the hash of their own recorded
canonical request, so no implementation can satisfy both files.
