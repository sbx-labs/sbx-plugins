# `anthropic://` — hold a Claude.ai OAuth session host-side

A resolver plugin for [sbx](https://github.com/gigi206/ops-cli). It keeps a Claude.ai refresh
token **on the host** and hands sbx a fresh access token, minting a new one only when the current
one has actually expired. The plaintext never enters the agent's sandbox: sbx injects it on the
wire, in the egress proxy.

The point is not convenience. An agent that signs in for itself ends up storing a refresh token in
its own home, where anything running in the cage can read it — and a refresh token is worth far
more than an access token, since it buys new ones for as long as the session lives. With this
plugin the application holds a placeholder, and what it holds is worth nothing to whoever steals
it.

An OAuth session is presented on `Authorization: Bearer`. The `x-api-key` header carries an API
key instead, and refuses an access token, so this plugin and an API key are not interchangeable:
they are injected under different headers.

## The one rule: only this plugin may refresh

**Exactly one thing may refresh a given account.** An endpoint that returns a new refresh token
refuses the one it replaced, so if the application still holds a working refresh token, both will
eventually exchange and the session dies. Recovery is an interactive re-login.

Neutralise the application's copy **before** its first run under this plugin. Replacing it with a
placeholder is enough; what matters is that it is not a token the endpoint will accept.

## Requirements

- `curl` and `jq` **on your `PATH`**. Wherever they come from — a distro package,
  Homebrew, a nix profile, `~/.local/bin` — sbx finds them the same way and binds those binaries
  alone into the resolver's sandbox.
- An sbx new enough to grant a resolver writable state (`state = true` in the manifest). Without
  it the plugin refuses to run rather than silently losing a rotated token.

## Install

```sh
sbx plugins store install <store> anthropic-oauth
sbx plugins info anthropic-oauth   # check the scheme, the grant, and that curl/jq resolve
```

## Seed the session

Obtaining the *first* refresh token is an interactive browser flow, and a resolver runs with no
stdin and no terminal — so seeding is a deliberate manual step, done once.

Sign in with the application as usual (`/login`), then move its refresh token here. `sbx path`
names every app's isolated home by absolute path, which is where the session was written:

```sh
STATE=~/.local/share/sbx/plugin-state/anthropic-oauth   # `sbx plugins info anthropic-oauth` names it
AUTH=$(sbx path | grep -E "/apps/claude-code$" | awk '{print $2}')/home/.claude/.credentials.json

mkdir -p "$STATE" && chmod 700 "$STATE"
jq '{refresh_token: .claudeAiOauth.refreshToken,
     scope:         (.claudeAiOauth.scopes | join(" "))}' "$AUTH" > "$STATE/default.json"
chmod 600 "$STATE/default.json"
```

The scopes are carried across because the exchange asks for them again; a session issued for
fewer than the default set would otherwise be asked to widen, and refused.

## Dispossess the application

Two things matter here, and the second is easy to miss.

```sh
FAR=$(( ($(date +%s) + 365*24*3600) * 1000 ))    # these two fields are milliseconds
jq --argjson far "$FAR" \
   '.claudeAiOauth.accessToken           = "sbx-placeholder-not-a-real-credential"
  | .claudeAiOauth.refreshToken          = "sbx-placeholder-not-a-real-credential"
  | .claudeAiOauth.expiresAt             = $far
  | .claudeAiOauth.refreshTokenExpiresAt = $far' "$AUTH" > "$AUTH.new"
mv "$AUTH.new" "$AUTH"
```

**Push both expiry fields into the future.** Claude Code checks the recorded expiry before it
sends anything, and **erases its whole auth state** when a refresh fails. Leave the expiry where
it was and the next launch tries to refresh the placeholder, fails, wipes itself, and presents a
login prompt. With the expiry in the future it sends the placeholder it holds, which is exactly
what sbx replaces on the wire.

## Use

```toml
[network]
mode  = "deny"
allow = ["{*} https://api.anthropic.com"]

[secret."api.anthropic.com"]
header = "Authorization"
type   = "bearer"
from   = ["anthropic://default"]
```

The application sends its placeholder, sbx strips that header and puts the real token in its
place, and the request reaches the API authenticated. Nothing reusable ever exists inside the
cage.

## Refs

```
anthropic://<account>
anthropic://default
```

The account names a session, so several can coexist: each is a separate `<account>.json` in the
plugin's state directory. It becomes a filename, so it is restricted to letters, digits, `.`, `_`
and `-`, and may not start with `.`.

## The sandbox grant

sbx runs this resolver host-side in its own bubblewrap cage, with only what the manifest
declares:

| Grant | Why |
|---|---|
| `programs = ["curl", "jq"]` | the token call, and the state document |
| `network = true` | the token endpoint is remote |
| `state = true` | a rotated refresh token must outlive the run |

Two invocations are serialised with a lock **directory** rather than `flock(1)`: `mkdir` is atomic
everywhere and needs no binary, where every named program is one whose runtime libraries must also
exist inside the cage. A race would replay one token, which is the mistake that costs a re-login.

The request body is built by `jq` and travels on `curl`'s standard input, so the refresh token is
escaped rather than interpolated and never appears in a command line.

## Other Anthropic clients

The defaults are the Claude Code CLI's public client, endpoint and scopes, which is what a
`.credentials.json` from that CLI was issued for. A session obtained by some other Anthropic
client carries its own, so the state document may override each of `client_id`, `scope` and
`token_url`.

## What it does not do

- **It cannot sign you in.** The browser flow needs a browser and a terminal; this runs with
  neither. Seeding is manual, once per account.
- **It does not touch the application's files.** Neutralising the app's copy is your step, above,
  and the plugin cannot verify you did it — it only reports the endpoint's refusal if you did not.
- **It does not remove the token from the machine**, only from the cage. The refresh token lives
  in sbx's plugin state, owner-only, outside every sandbox.
- **It does not warn you before the refresh token itself expires.** The application records a
  `refreshTokenExpiresAt` and this plugin does not carry it across, so a session reaches the end
  of its life as a plain refusal on some later launch rather than a notice beforehand. Seeding
  again after an interactive re-login is the whole of the fix.
- **It does not work around a rate-limited endpoint.** The token endpoint answers `429` to
  well-formed refresh attempts it is throttling, and a malformed one still answers `400`, so a
  `429` says nothing about whether the session is good. Waiting is the only remedy; the plugin
  keeps the state untouched so that waiting costs nothing.
- **It does not cover an API key.** `ANTHROPIC_API_KEY` is a different credential on a different
  header; inject it with `env://` or a vault resolver, not this.
