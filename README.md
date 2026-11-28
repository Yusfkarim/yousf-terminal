# Server Agent

The complete source for the Yusf server-agent launcher and the deployed web/desktop services.

## Components

- Five isolated OpenCode server slots with an authenticated launcher.
- Antigravity and Kilo Desktop accessible through authenticated noVNC and password-protected VNC over Tailscale. Kilo CLI is also installed.
- Codex Web (server 8): official Codex CLI, account pool, usage/reset display, searchable session history with local titles and confirmed deletion, native skill discovery and skill management. Workspace-write mode allows the agent to write its shared and account-specific skill directories; read-only mode does not.
- DeepSeek Harness (server 19, `/tool-deepseek/`): DeepSeek's own `dsh web` agent runtime on
  loopback port 3080, proxied behind the launcher login, plus a sign-in bridge for the
  account login that dsh cannot complete from a remote host. See below.
- `extras/codex-web/` contains the full standalone Codex Web repository (including its optional bridge, gateway, scripts, and tests). These optional components are not automatically run by the deployed launcher.

## Configuration and deployment

The Dockerfile builds the current application image. The launcher requires `TERM_PASS`; `TERM_USER` defaults to `yusf`. Never commit these values. Persistent application state lives under `/data`; a separately requested sensitive private backup exists in this repository. Tailscale requires its own login.

**Caution:** `fly.toml` currently targets the existing `yusf` Fly application and its `data` volume. The current persistent volume was extended to 8 GB; `initial_size` is 8 GB for newly provisioned volumes (it does not resize existing ones). Review the application name, region and volume configuration before deploying; a deployment to that name changes the existing live service. Use Fly secrets for passwords rather than placing them in files.

```sh
fly secrets set TERM_USER=<username> TERM_PASS=<password>
fly deploy --remote-only
```

Downloads in the Dockerfile include checksum-pinned packages; if an upstream `latest` URL changes, verify the official release before updating its checksum. Desktop remote sessions need resources and VNC must remain protected by Tailscale and a password. Codex usage requires a supported, signed-in account; third-party skill dependencies and quotas are not provided by this project.

## Tests

```sh
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s extras/codex-web/tests -v
```

The tests use synthetic session data and require no credentials. Real Codex requests and GUI sessions need separate integration tests.

## Security

The separately requested `private-backup/` contains unencrypted credentials and private data. Keep this repository private and protect access to it; production credentials also belong in environment secrets or persistent data. The skill catalog retains the individual upstream licenses; see `codex_web_repo/official_skills/`.

Session titles are stored locally in `CODEX_HOME/web-session-titles.json`. Deleting a history entry removes the local rollout after confirmation, but does not claim to erase copies or metadata outside this web interface.

## DeepSeek Harness (server 19)

`deepseek_harness.py` starts `dsh web` on demand (`/data/node24` + the package under
`/data/dsh-npm`, state in `/data/deepseek-harness`) and reverse-proxies `/tool-deepseek/*`
to it after the normal login check, including the WebSocket upgrade for the stream carrier
`/tool-deepseek/api/remote.mux`.

The UI talks to dsh over one RPC channel: `POST /api/<service>/<method>` with a
`{"type":"client-request",rpcId,method,payload:{args:{…}}}` envelope, where `method` must
equal `<service>/<method>`. Anything that is not POST, or not a registered handler route,
falls through to the static resource seat and answers 405 — so a 405 means the path is
wrong, not that the proxy broke.

The account sign-in is a PKCE flow whose `redirect_uri` is `<callbackOrigin>/oauth/callback`,
and the authorization code arrives *only* as that one browser redirect -- `run()` awaits it and
has no polling fallback. Upstream `loginOrigin()` in `dsh-deepseek-account` accepts nothing but
`http://127.0.0.1:<port>/`, so on a remote host the browser UI (which sends `location.origin`)
was rejected with `account: protocol`, and even a hand-made loopback attempt sent the code to
the *visitor's* machine, where nothing listens. Two changes make it work here:

- **Public callback origin.** `ensure_origin_patch()` inserts a small allow-list branch at the
  top of `loginOrigin()` in the vendored `dsh-deepseek-account/lib/index.js` on the volume, so
  it also accepts the HTTPS origin named by `DSH_PUBLIC_ORIGIN` (default `https://yusf.fly.dev`).
  It is idempotent, writes an `index.js.pre-yusf` backup, and leaves the loopback rule untouched;
  `start()` applies it and exports `DSH_PUBLIC_ORIGIN` before spawning dsh. The proxy rewrites
  `callbackOrigin` in `POST /api/account/startSignIn` to that public origin, so the in-UI
  Sign in button works too.
- **Public callback route.** `app.py` routes `GET|POST /oauth/callback` (behind the same login
  gate) to `deepseek_harness.public_callback()`, which forwards the query to dsh, waits for the
  exchange, and redirects the browser back to `/tool-deepseek/` when the account is signed in,
  or to the bridge with `?err=<reason>` when it is not.

`/tool-deepseek/__signin` is a small Kurdish (RTL) bridge: it starts the attempt, shows the
`platform.deepseek.com/dsh/authorize` URL, and polls `account/getState` for the attempt phase.
It also keeps a manual paste box as a fallback, which replays a callback URL into dsh internally
(`deliver_callback`) -- useful only if the code is still unused, since the platform rejects a
replayed or aged code with `bizCode 1`, which dsh reports as `errorCode: protocol`. A floating
pill injected into the harness page links to the bridge.

The proxy also caches the `dsh-auth` session cookie per authority instead of minting one per
request, and a 401 now re-mints the cookie instead of restarting dsh — restarting invalidated
every cookie and killed any in-flight sign-in attempt, so each 401 produced the next one.

`python3 tests/test_deepseek_signin.py` covers the rewrite, the pasted-URL parser and the
bridge page offline (no dsh, no network).

Note that `DEEPSEEK_API_KEY` (stored in `.dsh/.credentials.yaml`) is independent of the
account login: the model catalog and sessions work with the key alone. The account login only
adds balance, quota and notification features.

## Devin Desktop (server 9)

Server 9 runs the official Devin Desktop Linux editor, pinned at 3.13.4 with a SHA-256-verified package. It starts on demand behind authenticated noVNC, with stop/status controls and password-protected native VNC on port 5903. The separate profile is stored in `/data/devin-desktop`; browser cache is ephemeral. Sign-in and agent access depend on the user's Devin/Windsurf account and plan. HTTP login links use Chromium, and devin:// and windsurf:// links target the desktop application. Chromium/Electron run with `--no-sandbox`, reducing security. The former Claude Desktop local profile was removed from the live machine; historical private backups can still contain it.

The image omits the redundant baseline npm executables to stay below Fly's 8 GiB uncompressed image limit; native x64 executables are verified at build and on the running machine. This may affect migration to CPUs lacking required instruction sets.

OpenCode slot npm download caches are isolated under `/tmp/opencode-npm-cache/ocN` (ephemeral across machine restarts). Workspace files, installed dependencies, credentials and account configuration remain in the persistent per-slot homes. Downloads may be fetched again after a restart.

## FreeLLMAPI integration for OpenCode

FreeLLMAPI is pinned at upstream commit `ca0a2741bad71fe6ca8b4f0e09ae6b918937d2fe`. Each OpenCode slot has its own loopback gateway, persistent encrypted SQLite data and encryption key under `/data/freellmapi/ocN`, dedicated OS user, and dashboard `/freeN/`. Initial dashboard setup creates a separate email/password; provider keys are added via Keys. They are not imported from existing OpenCode accounts. Each gateway starts on demand and the `server-freellmapi` provider is added in memory on slot start without changing existing config, default model or auth files. Available named chat models and their capability metadata are fetched from that slot’s live `/v1/models?available=true`. Only individually named models from a conservative coding-family heuristic that also advertise tool calling are listed. Router aliases, tiny models, and models without advertised tool support are excluded; neither classification nor availability guarantees successful coding or quota. Auto is no longer included, so old sessions selecting it must switch models. The list refreshes on each OpenCode slot start, not continuously: after adding a key or enabling a model, stop and reopen that slot to refresh without silently interrupting an active session. The upstream catalog may change and its `available` flag does not guarantee inference success or remaining quota. If its unified API key is regenerated, restart that OpenCode slot. Provider request contents are sent to the selected upstream. Free-provider availability, limits and privacy terms vary. Back up each DB and its matching encryption key together; losing the key makes stored credentials unreadable. The existing historical private backup predates this integration. Dashboard routes require the main login, the gateway binds loopback, and state-changing cross-origin browser requests are rejected; the loopback port is still accessible to local processes, so these are not security boundaries against other local processes.
