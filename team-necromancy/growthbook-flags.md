# GrowthBook flag registry

What Claude Code's server-side feature flags do, annotated from the binary.
Companion to `upstream.md`. Scope is Claude-Code-wide, not this tool's, but it
lives here because it was started while tracing cross-session messaging and
`upstream.md` cross-references it.

## Why this exists

Claude Code 2.1.323 fetches its server-side feature flags only while GrowthBook
is enabled, and that needs the telemetry level `default`: `DISABLE_TELEMETRY` or
`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` with any non-empty value (`0`
included), or a true `DO_NOT_TRACK`, disables it. While it is disabled, a flag
reads the disk cache `cachedGrowthBookFeatures` in `~/.claude.json` only when
`CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF` is true in the environment Claude
Code was launched with and the provider is `firstParty`; otherwise every flag
reads its default, and every feature behind a default-false flag is off. The
other conditions are in [How a flag read
resolves](#how-a-flag-read-resolves-21323).

The disk cache does not reach every flag. 81 names are never read from disk, and
some features accept only a value from a payload that the running process
fetched itself: native `/restart` is one of them ([Native
restart](#native-restart-tengu_fancy_wand-21323)). This registry records the
flag reads and the conditions their callers add.

A process with GrowthBook enabled replaces `cachedGrowthBookFeatures` with each
payload it processes, so a hand edit of the cache lasts only until the next such
fetch.

Of the three telemetry-off settings, only
`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` also disables `/feedback` ("has been
disabled via the CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC environment
variable").

In 2.1.323 the flag readers have source names in the export list of the
GrowthBook module, and this registry uses those names. The ordinary read is
`getFeatureValue_CACHED_MAY_BE_STALE(name, default)`: first argument the flag
name, second the value returned when the flag cannot be read.
`getFeatureValue_SESSION_PINNED` keeps the first value it returns for the rest
of the session, `getDynamicConfig_BLOCKS_ON_INIT` and
`checkGate_CACHED_OR_BLOCKING` wait for the first fetch, and
`getFeatureValueWithSource_CACHED_MAY_BE_STALE` also returns where the value
came from. To see what a flag does, find its read site and follow the value,
never the name. The names are deliberately opaque (`tengu_thrifty_sonic`,
`tengu_hover_rest`), so the name does not tell what the flag does. Record only
what a read site proves.

## Two ways to turn one on

Some flags also read a `CLAUDE_CODE_*` environment variable and honour it over
the cache. Where one exists, the env var in the `env` block of
`~/.claude/settings.json` is the better switch: it is visible in a short file
rather than buried in the large `~/.claude.json`, it survives any future cache
refresh, and it does not need a hand edit of the cache. Prefer it. Fall back to
a cache edit only for a flag without an env override.

In 2.1.226 the env override reads as
`nt("flag",default) || Boolean(te.CLAUDE_CODE_X)`, so setting the env var to `1`
forces the feature on regardless of the cached value. In 2.1.296 two of them
read the other way: when `CLAUDE_CODE_HARBOR_KITE` or
`CLAUDE_CODE_LOOP_KEEPALIVE` is set, its value decides and the flag is not
read, so `0` turns the feature off; when it is unset, the flag decides. Most
flags do not have an env override and are read from the cache only. The pairs
the binary actually reads, from 2.1.226 unless a row says otherwise:

| env var (settings.json `env`) | flag it overrides |
|---|---|
| `CLAUDE_CODE_HARBOR_KITE` | `tengu_harbor_kite` (cross-session messaging; in 2.1.296 the variable decides when set, and the flag defaults to true) |
| `CLAUDE_CODE_LOOP_KEEPALIVE` | `tengu_kairos_loop_keepalive` (2.1.296, `/loop` keepalive wakeups; the variable decides when set, and the flag defaults to true) |
| `CLAUDE_CODE_FLEETVIEW_SIMPLE` | `tengu_fleetview_simple` |
| `CLAUDE_CODE_NEW_INIT` | `tengu_slate_harbor_experiment` |
| `CLAUDE_CODE_LANTERN_PRISM` | `tengu_lantern_prism` (in 2.1.296, `/skill-doctor`, `/plugin stats` and the plugin Usage menu) |
| `CLAUDE_CODE_ENABLE_MENU_KIND_LANES` | `tengu_mint_lanes` |
| `CLAUDE_CODE_PLUGIN_BINARY_ASSETS` | `tengu_plugin_binary_assets` |
| `CLAUDE_CODE_WALNUT_SPIRE` | `tengu_walnut_spire` |
| `CLAUDE_CODE_ARTIFACT_DIRECT_UPLOAD` | `tengu_cobalt_plinth_direct` |
| `CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK` | `tengu_disable_streaming_to_non_streaming_fallback` |
| `CLAUDE_CODE_ENABLE_TODO_TOOLS` | `tengu_rosy_wren` (task tools; both new in 2.1.234). 2.1.323 does not contain `tengu_rosy_wren`; its task-tool check reads the variable and model conditions (not traced further) |
| `CLAUDE_CODE_DISABLE_DANGEROUS_RM_TIMEOUT` | `tengu_splendid_horizon` (2.1.296, only the `enabled` field: a true value turns the auto-deny timer off; an env variable cannot set the timer's length) |

These are only the `flag-OR-env` overrides. Env vars that control behaviour on
their own without a matching flag (`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`,
`CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF`, `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS`,
`CLAUDE_CODE_FORCE_SESSION_PERSISTENCE`, `DISABLE_GROWTHBOOK`, and many more)
are a separate set and not listed here.

`CLAUDE_CODE_SEND_FEEDBACK` looks like one of these overrides but is not: in
2.1.296, `false` turns `SendFeedback` off, while `true` and unset both return
`k("tengu_juniper_relay", false)`, so it cannot turn the tool on.

## How to edit the cache

A cache edit has effect only in processes that read the disk cache, which with
telemetry off means processes launched with
`CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF` in their environment.

Replace the one occurrence as text instead of rewriting the whole JSON, so the
rest of that file stays unchanged:

1. back up `~/.claude.json` to `/tmp` first, 0600
2. confirm the exact `"flag": value` string occurs exactly once
3. replace, re-parse the result as JSON, check the byte count changed by only
   the expected delta
4. write to a temp file, `os.replace` into place

## How a flag read resolves (2.1.323)

`getFeatureValue_CACHED_MAY_BE_STALE(name, default)` returns the `value` of the
client's `getFeatureValueWithSource(name, default)`, which checks in this order:

1. Overrides (source `override`). The public build stubs both override sources:
   `getEnvironmentOverrides(){return null}` and `readConfigOverrides(){return}`,
   so this step never applies. `CLAUDE_INTERNAL_FC_OVERRIDES` is handed to the
   client as the dependency `readEnvironmentOverrides`, which nothing calls, so
   the variable does not have an effect on flag reads.
2. If GrowthBook is disabled and the disk cache is not readable while disabled,
   the default (source `disabled`).
3. The value in the payload this process holds, the map
   `remoteEvalFeatureValues` (source `payload`). A served `null` counts as
   served but returns the default.
4. If the process holds a payload at all (`holdsAnswer()`), the default (source
   `fallback`): a name missing from the latest payload reads its default, not
   its disk value.
5. For the 81 names listed below, the default (source `fallback`).
6. The saved flags (source `disk`): `cachedGrowthBookFeatures`, or
   `cachedFeatureFlags` when that key is missing, from the global config.
7. Otherwise the default (source `fallback`).

The saved flags in step 6 come from `readSavedFlags()`, which returns
`this.ownSavedFlags?.flags??this.deps.readGlobalConfig()`. The global config is
`~/.claude.json` (or `.claude.json` in `CLAUDE_CONFIG_DIR`); in a remote
session's `claude mcp serve --transport http` tool server and in a BYOC review
session the client reads an empty object instead. `ownSavedFlags` is the
process's own last payload: when `refreshAfterAuthChange` rebuilds the client
after a new bearer for the same account and organization, it keeps the previous
payload there, so reads during the rebuild return the old values with source
`disk`. The client drops `ownSavedFlags` when the next payload is processed, and
when the first initialization after the rebuild ends with a client built without
auth or for another account or organization.

The client also has a mode that takes only some flags from the server
(`clientTakesOnlyFlags`, the set holding `tengu_plugin_hooks_modules`), in which
a payload counts as a partial answer (`holdsPartialAnswer()`) and does not make
`hasFreshGrowthBookFeatures()` true. The dependency that turns it on requires a
check that always returns false in the public build, so in 2.1.323 the mode is
never on.

The other readers differ from this order:

- `getFeatureValue_SESSION_PINNED` stores the first value it returns in the
  session's `pinnedFeatureValues` map and returns that value for the rest of the
  session. 108 flags are read this way, among them `tengu_cedar_lantern`,
  `tengu_auto_mode_config`, `tengu_thinking_block_resumption`,
  `tengu_snappy_pelican` and `tengu_violin_wood`. A change to such a flag takes
  effect in a new session.
- `getDynamicConfig_BLOCKS_ON_INIT` and `getFeatureValue_DEPRECATED` return the
  default when GrowthBook is disabled, otherwise wait for the first
  initialization and return the payload value. They never read the disk cache.
- `checkGate_CACHED_OR_BLOCKING` returns false when GrowthBook is disabled, even
  when the disk cache is readable. Otherwise a payload `true` returns true, and
  so does a disk `true` (except for the 81 names) even while the process holds a
  payload that says `false`; anything else waits for the first initialization
  and returns the payload value. In 2.1.323 this check is read at 19 sites for
  12 flags, all about remote and cloud sessions, Remote Control, ultrareview and
  ultraplan, and channels: `tengu_ccr_bridge` (4 sites),
  `tengu_sessions_elevated_auth_enforcement` (3, trusted-device enrollment),
  `tengu_ccr_bundle_seed_enabled` (3), `tengu_violin_wood`, `tengu_violin_strad`,
  `tengu_violin_amati`, `tengu_violin_fret`, `tengu_violin_chinrest` (beside the
  text "Hooks from this machine are not used in cloud sessions yet"),
  `tengu_on_branch_default_guard_observe`, `tengu_woven_harbor` (the session API
  version of ultrareview and ultraplan sessions), `tengu_harbor` (read in the
  startup dialogs before a channels check) and `tengu_drifting_twilight`, whose
  only read sits behind a condition that is always false and does not run. A
  `false` meant to turn one of these off takes effect only once the disk cache
  holds it too, after a process that received it has written its payload.
- `checkGate_OWN_OFF_FIRST` returns false when the flag's own read is not `true`
  and comes from the payload, or is a fallback while the process holds a
  payload; otherwise it applies `checkGate_CACHED_OR_BLOCKING`. A payload
  `false` therefore turns such a gate off. 2.1.323 reads `tengu_violin_maple` (2
  sites) and `tengu_violin_willow` this way.
- `isServedFeatureSource(source)` is true for `payload`, `override` and
  `disabled`, true for `fallback` only while the process holds a payload, and
  false for `disk`. Callers use it so that a disk value does not decide: a kill
  switch read as `value === false && isServedFeatureSource(source)` turns its
  feature off only with a fetched `false` or with GrowthBook disabled.
  `isGateOffInOwnEvaluation(name)` is true when the value is not `true` and its
  source passes `isServedFeatureSource`.

GrowthBook is enabled (`isGrowthBookEnabled`) only when all of these hold:

- `CLAUDE_CODE_DISABLE_FEATURE_FLAGS` and `DISABLE_GROWTHBOOK` are not true;
- the telemetry level is `default`. It is computed from `process.env` on each
  call: a non-empty `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` gives
  `"essential-traffic"`, a non-empty `DISABLE_TELEMETRY` gives `"no-telemetry"`,
  a true `DO_NOT_TRACK` gives `"no-telemetry"`. Any non-empty string counts for
  the first two, `0` and `false` included;
- the provider is `firstParty`, or `CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST` is
  true. A Cloud gateway sign-in makes the provider `gateway`;
- the host's gateway credential slot (`gatewayAuth()`) is empty. Only a Cloud
  gateway sign-in fills it: `CLAUDE_CODE_USE_GATEWAY` with `ANTHROPIC_BASE_URL`
  and a token ("CLAUDE_CODE_USE_GATEWAY is set but ..."), a saved
  `enterpriseGateway` sign-in, or a gateway `/login`;
- `CLAUDE_CODE_CUSTOM_OAUTH_URL` is unset or empty.

`ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` are not among these conditions,
so a session routed through a local proxy is enabled once the telemetry level is
`default`; what it fetches is in [Authentication](#authentication-21323).

The disk cache is readable while GrowthBook is disabled
(`isDiskCacheReadableWhileDisabled`) only when
`CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF` is true,
`CLAUDE_CODE_DISABLE_FEATURE_FLAGS` and `DISABLE_GROWTHBOOK` are not true, the
telemetry level is not `default`, and the provider is `firstParty`.

The 81 names that are never read from disk. A process that does not hold a
payload reads their defaults, and the client leaves them out when it writes the
cache:

`tengu_steady_bittern`, `tengu_twinkly_clover`, `tengu_shiny_hamming`,
`tengu_vivid_alpaca`, `tengu_wondrous_tulip`, `tengu_brisk_kiwi`,
`tengu_candid_juniper`, `tengu_hollow_curlew`, `tengu_gentle_wagtail`,
`tengu_soft_pascal`, `tengu_cozy_hamming`, `tengu_mossy_kepler`,
`tengu_sorted_metcalfe`, `tengu_piped_popcorn`, `tengu_cozy_axolotl`,
`tengu_idempotent_music`, `tengu_iterative_lightning`, `tengu_modular_marble`,
`tengu_warm_elephant`, `tengu_peaceful_lemur`, `tengu_steady_wilkes`,
`tengu_level_harbor`, `tengu_steadfast_wren`, `tengu_cheeky_toucan`,
`tengu_valiant_lantern`, `tengu_level_plover`, `tengu_splendid_lynx`,
`tengu_proud_book`, `tengu_steady_juniper`, `tengu_hushed_heron`,
`tengu_limber_finch`, `tengu_keen_sparrow`, `tengu_tender_mitten`,
`tengu_snug_quill`, `tengu_mellow_rainbow`, `tengu_fizzy_galaxy`,
`tengu_zesty_noodle`, `tengu_humble_bumblebee`, `tengu_mellow_heron`,
`tengu_staged_frost`, `tengu_crinkled_scarecrow`, `tengu_honest_magpie`,
`tengu_peppy_pixel`, `tengu_deep_sphinx`, `tengu_misty_fiddle`,
`tengu_sleepy_haybale`, `tengu_hidden_spindle`, `tengu_wondrous_haven`,
`tengu_mighty_flask`, `tengu_goofy_hare`, `tengu_squishy_ullman`,
`tengu_steady_scroll`, `tengu_wise_brook`, `tengu_plumb_marten`,
`tengu_fallow_lantern`, `tengu_moonlit_wreath`, `tengu_fizzy_wren`,
`tengu_mellow_hollerith`, `tengu_quill_meadow`, `tengu_starry_wall`,
`tengu_groovy_ember`, `tengu_composed_plum`, `tengu_witty_kay`,
`tengu_snappy_seal`, `tengu_jaunty_salamander`, `tengu_kind_dewdrop`,
`tengu_thistle_orrery`, `tengu_lexical_dragonfly`, `tengu_proud_pearl`,
`tengu_patient_walnut`, `tengu_steady_quail`, `tengu_snug_wall`,
`tengu_deep_twilight`, `tengu_foamy_pelican`, `tengu_curried_trinket`,
`tengu_mossy_squid`, `tengu_toasty_beacon`, `tengu_plaid_kettle`,
`tengu_mellow_kestrel`, `tengu_peaceful_origami`, `tengu_parallel_sunrise`.

The flags edited by hand in Juraj's cache that 2.1.323 still reads
(`tengu_tidy_frost`, `tengu_compact_cache_prefix`,
`tengu_saffron_credits_only_tiers`, `tengu_saffron_lattice`) are not in the set;
`tengu_maple_ferry` and `tengu_wobbly_petal` do not occur in 2.1.323.

### Since 2.1.293 the disk-cache variable must be in the launch environment

`filterSettingsEnv` drops every settings-file env key in a fixed set of names
that settings files may not set. 2.1.293 added
`CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF` to that set; the set in 2.1.292
does not contain it. `DISABLE_TELEMETRY` is not in the set. So when both come
only from `~/.claude/settings.json`, GrowthBook is disabled, the disk cache is
not read, and every flag reads its default (source `disabled`). The tools in
[Tools behind default-false flags](#tools-behind-default-false-flags-21296)
then disappear.

Measured on 2026-10-10 by starting each installed version in print mode and
reading the `tools` array of the stream-json `init` event. The table says
whether `Monitor` and `PushNotification` were in that array; in every run they
were present or absent together.

| version | both variables only in settings.json | both also in the launch environment |
|---|---|---|
| 2.1.292 | present | not run |
| 2.1.293 | absent | not run |
| 2.1.294 | absent | not run |
| 2.1.295 | absent | not run |
| 2.1.296 | absent | present |

Each run used a separate `CLAUDE_CONFIG_DIR`. Its `.claude.json` cache held
`tengu_amber_sentinel` and `tengu_kairos_push_notifications` as `true`, and its
`settings.json` set `DISABLE_TELEMETRY=1` and
`CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF=1`. The launch environment did
not have either variable, except in the last column, where it had both. Every
run also had `ANTHROPIC_BASE_URL=http://127.0.0.1:9` (a closed port, so requests
did not leave the machine; the base URL does not take part in the checks above),
`--settings '{"disableAllHooks":true}'`, `--strict-mcp-config` and
`--no-session-persistence`, and was killed after the `init` event. Print mode
runs as entrypoint `sdk-cli`, which `SendFeedback` and `EndConversation` exclude
in their `isEnabled` checks, so those two cannot be seen this way. `Monitor` and
`PushNotification` do not have an entrypoint condition, so their presence shows
whether the process reads the disk cache.

To keep disk reads, set `CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF=1` in the
environment of whatever starts `claude` (the shell or the launcher). Setting it
in a settings file still works in 2.1.292 and earlier.

In 2.1.323 a settings file cannot set a name for which the host rule holds: the
names in a fixed list of 63 (among them `CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST`,
`ANTHROPIC_UNIX_SOCKET`, the credential file-descriptor variables and the
background-session variables), the names in a second list of 138 that includes
`CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF`,
`CLAUDE_CODE_FLAG_FETCH_WAIT_MS`, `CLAUDE_CODE_FEATURE_FLAGS_KICK_FROM_INIT` and
`CLAUDE_CODE_GROWTHBOOK_KICK_FROM_INIT`, a list of 70 host-session names, names
that start with `CLAUDE_CODE_DISABLE_DIR_`, and a few names whose value decides
(for example `DISABLE_COMPACT` with a value that is not true). The settings
loader drops such an entry and writes the warning "in settings is ignored: no
settings file can give it this value, only the environment Claude Code is
started with or Claude Code itself." to the debug log, and the `$.env.set`
handler of a hooks module refuses it with "is unchanged: only the environment
Claude Code starts with, or Claude Code itself, may give it this value (host
rule)". So a plugin such as cc-env-overrides cannot supply the disk-cache
variable to a process that started without it. `DISABLE_TELEMETRY`,
`DO_NOT_TRACK`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`,
`DISABLE_GROWTHBOOK`, `CLAUDE_CODE_DISABLE_FEATURE_FLAGS` and
`CLAUDE_INTERNAL_FC_OVERRIDES` are not in these lists, so a settings `env` entry
can set them. A change made in a running process (an edit of a settings file or
a `$.env.set`) does not start a GrowthBook client that was built while
GrowthBook was disabled: that client keeps its empty result and does not fetch
until it is rebuilt, by a restart or by `refreshGrowthBookAfterAuthChange` or
`resetGrowthBook`. A process gets the disk-cache variable only from its launch
environment:

- A teammate that Claude Code spawns in tmux inherits it from its lead, because
  `createExternalSwarmSession()` starts the swarm server with the lead's
  `process.env`.
- `agent-resume` starts a new swarm server with its own environment and copies
  only the credential variables from the lead. On 2026-10-26 it ran under
  `env -i` with `systemctl --user show-environment` and a `#!/bin/zsh` wrapper.
  The only place that sets the variable on Juraj's machine is `~/.zshrc`, which
  that non-interactive shell does not read, so the five teammates it relaunched
  used the defaults for every flag.
- `/restart` gives the new process the values the variables had before a plugin
  wrote them (cc-env-overrides `docs/cc-env.md`, "Read timing"), so a process
  that started without the variable keeps lacking it, unless a launcher adds it.
- A launcher named in the `processWrapper` setting, or in
  `CLAUDE_CODE_PROCESS_WRAPPER` in a settings `env` block, runs in front of every
  process Claude Code starts from its own binary: tmux teammates, `/restart`,
  background sessions and update relaunches
  (https://code.claude.com/docs/en/corporate-launcher). What it adds before its
  `exec` is in the new process's launch environment, so it can supply the
  variable. User settings may set it; a session started by hand and a tool
  that runs `claude` itself, such as `agent-resume`, do not go through it.

## Feature fetching and local responses (2.1.323)

### Endpoint and request

The host is fixed: the host function ignores its argument and returns the
literal `"https://api.anthropic.com/"`, and the GrowthBook SDK strips the
trailing slash. `CLAUDE_CODE_GB_BASE_URL` occurs only in the environment
registry and in two lists of URL variables, and `ANTHROPIC_BASE_URL` does not
change the GrowthBook host, so the only ways to answer locally are an
`HTTPS_PROXY` that intercepts TLS or a redirect of the name `api.anthropic.com`.

The client key is `sdk-zAZezfDKGoZuXXKe`. The normal request is `POST
https://api.anthropic.com/api/eval/sdk-zAZezfDKGoZuXXKe` with
`redirect:"error"`. While `tengu_gb_eval_authed_enable` reads true (from the
payload or the disk cache), the client first posts the same body to
`/api/eval-authed/sdk-zAZezfDKGoZuXXKe` with auth headers resolved for that
request, and falls back to `/api/eval` when that request fails ("GrowthBook
eval-authed returned non-ok; falling back to /api/eval", "GrowthBook eval-authed
fetch threw; falling back to /api/eval").

The request headers are `Content-Type: application/json`, `User-Agent:
claude-code/2.1.323` and the auth headers resolved when the client was built
(see [Authentication](#authentication-21323)). The body is
`{"attributes":{...},"forcedVariations":{},"forcedFeatures":[],"url":""}`. The
attributes are built once per client by `getUserAttributes()`; only keys with a
value are sent:

- `id` and `deviceID` (the device ID), `sessionId`, `platform`, `userType`
  (`"external"`), `appVersion` (`"2.1.323"`);
- `apiBaseUrlHost`: the host of `ANTHROPIC_BASE_URL` when it is set and is not
  `api.anthropic.com`, so a proxied session sends `127.0.0.1:8317`;
- `organizationUUID` and `accountUUID` (from the login, or from
  `CLAUDE_CODE_ORGANIZATION_UUID` and `CLAUDE_CODE_ACCOUNT_UUID` when the OAuth
  token comes from the environment); `subscriptionType`, `rateLimitTier`,
  `firstTokenTime`; `organizationRole` and `subscriptionCreatedAt` from
  `oauthAccount` when its IDs match;
- `entrypoint`, `sessionOrigin`, `sessionCreatedAt`, `ccrDerivedSurface`,
  `ccrSessionSurface`, `dispatchEntrypoint`, `atisPin`, `hasUsedRemoteSession`,
  `hasRemoteEnvironment`, `slackTagConnected`, `githubActionsMetadata` (under
  GitHub Actions);
- `sdkCachePartition`: `"no-credential"` when the client has no auth, and
  `served-to-bearer:<uuid>` in the separate one-off client of
  `fetchFeatureValueServedToBearer`.

`email` and `releaseChannel` are never set in this build.

The SDK keeps an in-memory cache of responses keyed by the attributes `id`,
`organizationUUID`, `slackTagConnected`, `atisPin`, `ccrDerivedSurface`,
`ccrSessionSurface`, `dispatchEntrypoint` and `sdkCachePartition`. It opens a
`GET /sub/<client key>` event stream only when a response has the header
`x-sse-support: enabled` and the runtime defines `globalThis.EventSource`. Bun
1.3.13 does not define it, and the only `EventSource` class in the 2.1.323
executable (Bun 1.4.4) is the stub in Bun's `undici` module, so the stream is
most likely never opened; a local responder should not send that header.

### Transport

The SDK's fetch is `globalThis.fetch`, which Claude Code wraps before it builds
the client: every request gets an abort signal that fires after 30000 ms and the
options of Claude Code's own request builder, computed for each request from
`process.env`:

- The proxy is the first non-empty one of `https_proxy`, `HTTPS_PROXY`,
  `http_proxy` and `HTTP_PROXY`; it must parse as a URL with a host. It is
  skipped when `no_proxy` or `NO_PROXY` is `*` or names the host, a suffix
  starting with `.`, or `host:port`. `ALL_PROXY` is not used here. A
  `Proxy-Authorization` header comes from a configured proxy auth helper.
- TLS uses Claude Code's CA list for its own hosts (`anthropic.com`,
  `claude.ai`, `claude.com` and their subdomains): bundled and system roots as
  `CLAUDE_CODE_CERT_STORE` selects, plus the certificates in
  `NODE_EXTRA_CA_CERTS`, and a client certificate from
  `CLAUDE_CODE_CLIENT_CERT`, `CLAUDE_CODE_CLIENT_KEY` and
  `CLAUDE_CODE_CLIENT_KEY_PASSPHRASE`. Certificates on the CLI's deny list are
  ignored, and so is a certificate that names itself as issuer when its own key
  does not verify its signature (unless
  `CLAUDE_CODE_DISABLE_SELF_NAMED_CERT_DROP=1`); a self-signed local root CA
  passes both. The list is built at first use and rebuilt when applying the
  settings environment changes `NODE_EXTRA_CA_CERTS`, `CLAUDE_CODE_CERT_STORE`
  or `NODE_OPTIONS`, or when the file's content changes.

Settings files may set `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY` and
`NODE_EXTRA_CA_CERTS`. Entries in user, global and policy settings are written
into `process.env` at the start of `init()`, before the proxy agents are
configured and before the first GrowthBook request; project and local entries
follow after the trust step. The settings filters drop these names only in
host-managed, Cowork, untrusted-folder, host-spawned and stored-login-pinned
sessions. An edit of the settings `env` in a running, trusted session applies
the new values and rebuilds the proxy agents; a removed key keeps its old value
in `process.env`.

There is no retry within a request. The SDK treats a status other than 2xx as an
error ("HTTP error: ") and reads the body as JSON.

### Authentication (2.1.323)

`getFeatureFlagAuthHeaders` resolves the headers in this order: the WIF token of
an active Anthropic profile when no API key is set; an error for a provider
other than `firstParty`; the claude.ai OAuth token, as `Authorization: Bearer
<token>` and `anthropic-beta: oauth-2025-04-20`, when the OAuth login may be
used for Anthropic auth; an error for a Cloud gateway; an API key as
`x-api-key`; and last `Authorization: Bearer <ANTHROPIC_AUTH_TOKEN>` without the
beta header, only when `ANTHROPIC_BASE_URL` is unset or has the host
`api.anthropic.com` and `ANTHROPIC_UNIX_SOCKET` is unset. Otherwise it returns
the error "No API key available". The OAuth login may not be used while
`ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_API_KEY` or `apiKeyHelper` is in use (outside
host-managed sessions). An `x-api-key` is removed again unless the API host is
first party or the key has the format of an Anthropic key.

So the GrowthBook requests of these sessions have these auth headers:

| session | auth headers |
|---|---|
| stored claude.ai login | `Authorization: Bearer <access token>`, `anthropic-beta: oauth-2025-04-20` |
| `CLAUDE_CODE_OAUTH_TOKEN`, no `ANTHROPIC_AUTH_TOKEN` | the same with that token |
| cc-token proxy: `ANTHROPIC_BASE_URL=http://127.0.0.1:8317`, `ANTHROPIC_AUTH_TOKEN` | none ("No API key available") |
| `ANTHROPIC_AUTH_TOKEN` with `ANTHROPIC_BASE_URL` unset | `Authorization: Bearer <ANTHROPIC_AUTH_TOKEN>` |
| `ANTHROPIC_API_KEY` (approved in an interactive session, or any print run), `ANTHROPIC_BASE_URL` unset | `x-api-key: <ANTHROPIC_API_KEY>` |
| the same with `ANTHROPIC_BASE_URL=http://127.0.0.1:8317` | `x-api-key` only when the key starts with `sk-ant-` or is `sk-` followed by 86 letters, digits, `_` or `-`; otherwise none, but without an error |

Before it resolves the headers for a new client, the client runs the OAuth
refresh check for at most 5000 ms ("GrowthBook pre-init OAuth refresh" is the
timeout's label; a timeout logs "GrowthBook: pre-init OAuth refresh failed
(timeout)"). The check refreshes a stored login whose access token has expired;
a token from the environment has no refresh token and is left alone. Without
workspace trust the client uses `{headers:{},error:"trust not established"}` and
skips this step; a non-interactive run counts as trusted.

An API key that the header resolver removes leaves the headers empty without an
error, so the client counts as built with auth: it sends the first request at
startup, without a credential, and does not add the `no-credential` partition.
An `ANTHROPIC_API_KEY` that an interactive session has not approved is not used
at all, and the resolver goes on to the `ANTHROPIC_AUTH_TOKEN` step.

A client built without auth (any error above) adds
`sdkCachePartition:"no-credential"` to its attributes, skips the initial fetch
and starts the periodic loop. Each later refresh of such a client first resolves
the headers again and rebuilds the client when they now include an
`Authorization` header; otherwise it fetches without auth.

### Response handling

Claude Code reads only the `features` object of the response; the SDK also
stores `savedGroups` and `experiments`. For each entry of `features`:

- an entry that is not an object is skipped ("processRemoteEvalPayload: skipped
  non-object features");
- the value is `value` when that key is present, otherwise `defaultValue`; an
  entry where it is undefined is skipped ("processRemoteEvalPayload: skipped
  value-less entries"); a `null` value is kept and reads as the default;
- `source: "experiment"` with a string `experiment.key` and a numeric
  `experimentResult.variationId` records the experiment for exposure logging;
- a `source` other than `"defaultValue"` and `"unknownFeature"` marks the name
  as served with a non-default value.

A response without usable entries leaves the current payload in place. A
response with at least one replaces the whole map, so every name the latest
payload lacks reads its default from then on (it does not fall back to the disk
cache). A local responder should therefore send the complete set of flags it
wants in force, each as `"name": {"value": <value>}` or `"name":
{"defaultValue": <value>}`.

### Initialization, timing and refresh (2.1.323)

`initializeGrowthBook()` builds the client and sends the first request once per
client. In an interactive session the launch code arms the fetch hold described
below and runs the minimum-version check, which reads `tengu_version_config`
with `getDynamicConfig_BLOCKS_ON_INIT` once the hold is over; that first
initialization sends the first request (0.13 to 0.27 s after launch in the live
check). The trust step of the startup screens then calls `resetGrowthBook()` and
`initializeGrowthBook()` again. The new client takes the response from the SDK's
in-memory cache when the first response has arrived, shares the first request
while it is still in flight, and sends a new request when the first one failed.
When onboarding has not been completed, startup waits up to 2000 ms for it ("GB
post-onboarding init"). With an empty disk cache and telemetry on, startup also
waits up to 1500 ms at the step logged as `gb-before-tools`. Print and SDK runs
wait up to 1500 ms when the cache is empty, and remote non-interactive runs
(`CLAUDE_CODE_REMOTE`) wait up to `CLAUDE_CODE_FLAG_FETCH_WAIT_MS` (default 3000
ms); the wait is logged as `startup_flag_fetch_wait`. When the project's
`.claude/settings.json` or `.claude/settings.local.json` has `env` entries that
apply only after trust, the first fetch is held until the trust step applies
them.

The first request runs under the SDK's 5000 ms init timeout. A response that
arrives later is cached by the SDK but not processed, and the process holds no
payload until its next refresh, so a local responder has to answer within those
5 seconds.

After each initialization the client starts its refresh loop. Before each wait
it reads `getRefreshConfig()`:

- `tengu_gb_refresh_interval_minutes` `null` or absent: exactly 360 minutes;
- a positive number, or a string that `Number()` turns into one: clamped to 5
  through 360 minutes, multiplied by a random factor from 0.9 to 1.1 and capped
  at 360, so `5` gives 4.5 to 5.5 minutes;
- any other value: 324 to 360 minutes.

The flag is read through the ordinary reader, so a disk value counts while the
process holds no payload. A changed value applies from the next wait; the
running wait is not shortened, but every client rebuild starts a new loop that
reads the current value at once. While the flag is set, a refresh that did not
complete a successful fetch is retried once after a random 0 to 5 seconds. An
exception in the loop waits 60 seconds.
`CLAUDE_CODE_FEATURE_FLAGS_REFRESH_INTERVAL_MS` is declared in the environment
registry as an integer and is never read, so it does not change the interval.

`hastenFirstFeatureFlagPayload()` shortens the waits before the first payload of
a client with auth to 60 seconds, doubling each time, with 10% jitter. Its only
caller is the remote tool bridge.

Paths that make a running process fetch before its next periodic refresh:

- `refreshGrowthBookAfterAuthChange()` resets the client, keeps the old payload
  as `ownSavedFlags` when the account and organization stay the same, and
  initializes again, which fetches at once. Its callers: `/login` and an account
  switch, the adoption of a login made in another terminal (only while the
  session shows a login notice), Cloud gateway and desktop-launcher sign-ins, a
  change of the `slackTagConnected` attribute, and the Remote Control
  eligibility check when the process holds no payload. The refresh loop itself
  calls it when the auth headers fail, when the bearer changed, or when a client
  built without auth now gets an `Authorization` header; those checks run only
  at a periodic refresh.
- `resetGrowthBook()` followed by `initializeGrowthBook()`: at the trust step,
  after the trust prompts of the agents view and of the Remote Control bridge,
  and when a prepared spare process takes over a session.
- `refreshGrowthBookFeatures()`: the organization-config check at sign-in,
  remote and Cowork session features, the artifact comment acknowledgement, and
  the bridge's minimum-version check.
- After the bootstrap request, the client refetches when the `atisPin` attribute
  changed and `tengu_serene_teacup` (default true) holds.

A change to `~/.claude/.credentials.json` (such as cc-token's token switch)
reloads the OAuth token cache and emits a credentials-changed event, but its
listeners do not refresh GrowthBook unless the session shows a login notice; the
client keeps its old bearer until the next periodic refresh. A hooks module's
`$.env.set` writes `process.env` and reconfigures the proxy agents; it does not
refresh GrowthBook either. So the shortest delay between a served change and its
effect in a running process is the refresh interval, at least 4.5 minutes with a
served `tengu_gb_refresh_interval_minutes` of `5`.

A processed payload emits the refresh event (`onGrowthBookRefresh`). The
interactive session rebuilds its command list on it, and other listeners recheck
their flags (sandbox write rules, the plugin hooks modules switch, brief mode
and others).

### Cache writes

After processing a payload the client writes to the global config, through
`syncRemoteEvalToDisk`:

- `cachedFeatureFlags`: an object of plain values, `{"name": value}`, for every
  entry in the processed payload (a `null` value included) except the 81 names
  that are never read from disk. Entries skipped while processing (non-objects,
  entries without a value) are not written, and neither are the entries' other
  fields (`source`, `rules`, experiment details);
- `cachedExperimentData` (`{"name": {"experimentId", "variationId", "value"}}`
  for experiment entries, again without the 81 names) and
  `cachedExperimentFeatures` (their sorted names);
- `cachedFeatureFlagsAt`, and also `cachedGrowthBookFeatures` (the same object
  as `cachedFeatureFlags`) and `cachedGrowthBookFeaturesAt` when the file
  already has one of those two keys or has no `cachedFeatureFlagsAt`.

Each key is replaced as a whole, so a hand edit of `cachedGrowthBookFeatures` is
lost. The keys are global: the write is not partitioned by account or
credential. The attribute `sdkCachePartition` (`"no-credential"`,
`served-to-bearer:<uuid>`) only goes into the request and the SDK's in-memory
cache key, and `ownSavedFlags` stays in memory. A client built without auth
writes its unauthenticated payload over the account's values, unless an earlier
client in the same process had auth; the one-off client of
`fetchFeatureValueServedToBearer` does not write (`saveGlobalConfig:()=>{}`).

The write is skipped when the client was built before trust, when it lost its
auth during the session, while the Slack tag is connected, in a diskless launch
and in a remote session's `claude mcp serve --transport http` tool server. In
non-interactive runs and remote sessions it is also skipped when the values did
not change; an interactive session rewrites the file after every processed
refresh.

So the disk cache is how served values reach the start of the next process.
Every read made before the first payload is processed takes the disk value: the
first fetch starts during startup, from the minimum-version check, and its
payload arrives a fraction of a second later, while some startup decisions are
made earlier or are kept. The interactive session builds its built-in tool list
with a function that remembers its last result and recomputes it only when one
of its inputs changes (the permission context, the agent definitions, brief
mode, the main-loop model and a few others); a refresh event does not change
those inputs. A tool's `isEnabled` check, such as `PushNotification`'s ordinary
read of `tengu_kairos_push_notifications`, therefore keeps the value it read
when the list was built until one of those inputs changes or the process
restarts. Reads through `getFeatureValue_SESSION_PINNED` made before the first
payload keep the disk value for the whole session. Which other flags are first
read before the first payload depends on the order of startup work and cannot be
listed from the code alone.

A running process rereads `~/.claude.json` when another process writes it: the
config cache watches the file (polling every 1000 ms, or file events with a 200
ms settle time and a 60 s safety poll) and installs the newer content. Flag
reads use it only while the process holds no payload.

### What else the telemetry level controls (2.1.323)

GrowthBook fetches only at the telemetry level `default`, and that level also
turns on Claude Code's own telemetry. A first-party session without
`DISABLE_TELEMETRY`, `DO_NOT_TRACK` and
`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` sends or runs the following;
`ANTHROPIC_BASE_URL` does not change any of these hosts, and the provider of a
proxied session stays `firstParty`:

- First-party events to `https://api.anthropic.com/api/event_logging/v2/batch`,
  with `x-service-name: claude-code`. `tengu_1p_event_batch_config` sets the
  batch size and delay and can change `baseUrl` and `path`. The OAuth credential
  is attached only for that host and only from a claude.ai login, so a proxied
  session sends none ("credential withheld: this telemetry endpoint is not the
  host it belongs to"). Failed batches are kept in
  `~/.claude/telemetry/1p_failed_events.<session>.<run>.json` and retried when
  the session starts again.
- A second sender of event rows for built-in plugins, to the same endpoint; it
  needs a first-party credential ("this session has no first-party credential to
  authorize"), so proxied sessions do not send.
- Datadog logs to `https://http-intake.logs.us5.datadoghq.com/api/v2/logs`, for
  an allowlist of event names, while `tengu_log_datadog_events` is true. The
  token is built into the binary. Proxied sessions send too.
- Datadog error reports to
  `https://browser-intake-us5-datadoghq.com/api/v2/logs` while
  `tengu_orford_ness` is true, unless `DISABLE_ERROR_REPORTING` is set, the base
  URL is not first party, or the auth source is `ANTHROPIC_AUTH_TOKEN`
  (`blocked_auth_token_env`) or `apiKeyHelper`. A report includes up to 50
  boolean flag values whose payload `source` was not `defaultValue` or
  `unknownFeature`.
- A metrics reader for `/api/claude_code/metrics`, which first asks
  `/api/claude_code/organizations/metrics_enabled`. It is built only for
  sessions that are not claude.ai OAuth (or for team and enterprise plans), and
  a proxied session sends nothing because no credential passes ("Auth error: no
  credential usable for the metrics opt-out check").
- Startup analytics that run `gh auth token`, `rg --files` and `git log`, the
  GitHub repository visibility probe of auto mode, a voice `/api/hello` probe
  after a transcription failure, and feedback surveys.

`tengu_frond_boric` is an object read with the ordinary reader, default `{}`.
`firstParty: true` stops first-party events and exposure records, and `datadog:
true` stops Datadog logs; neither stops the built-in plugins' event rows,
Datadog error reports or the metrics reader. A `sample_rate` of 0 for an event
name in `tengu_event_sampling_config` drops that event from both event sinks.
These flags are not among the 81 names, so their disk values apply until a
process holds a payload; after that, a payload that lacks them makes them read
their defaults, so a value kept on disk no longer stops anything.

The event logger, Datadog and the metrics reader are set up once at startup,
after the settings environment has been applied, so a level change needs a new
process. Settings `env` values are applied with `Object.assign(process.env,
...)`: removing `DISABLE_TELEMETRY` from `~/.claude/settings.json` does not
unset it in a running process.

Exposure records exist only for flags whose payload entry has `source:
"experiment"`: the client logs `growthbook_experiment` events with the
experiment and variation IDs, user attributes and the flag name, once per flag
and client, and drops them while the first-party sink is off or
`tengu_frond_boric.firstParty` is true. They do not include the flag's value or
source, and ordinary flag reads are not recorded.

### Proxied sessions: base URL set or unset (2.1.323)

A cc-token proxy session sets `ANTHROPIC_BASE_URL` to the proxy
(`http://127.0.0.1:8317`) and `ANTHROPIC_AUTH_TOKEN` to the proxy's client
token. If `ANTHROPIC_BASE_URL` is left unset instead and an intercepting
`HTTPS_PROXY` hands the requests to CLIProxyAPI, the provider is `firstParty` in
both cases and the claude.ai OAuth login is unused in both (the
`ANTHROPIC_AUTH_TOKEN` rule above), but every check that asks for a first-party
base URL (`ANTHROPIC_BASE_URL` unset or `api.anthropic.com`, or
`_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL`) changes its answer. From code
reading, the changes that involve flags or GrowthBook:

- GrowthBook sends `Authorization: Bearer <ANTHROPIC_AUTH_TOKEN>` and fetches at
  startup, where the proxy session fetches without auth hours later; the
  `apiBaseUrlHost` attribute disappears.
- Message threads: the request builder adds `thread:{type:create}` and the beta
  `message-threads-2026-08-12` when `CLAUDE_CODE_TETHER_LIVE` is true, or, with
  that variable unset, when the base URL is first party and
  `tengu_curious_tower` (default false) is true. Organizations with zero data
  retention are excluded while `tengu_twinkly_sunrise` holds, and a 400 that
  names the beta turns it off for the session ("[tether] server rejected the
  message-threads beta header"). `CLAUDE_CODE_TETHER_LIVE=0` turns it off.
- Side queries that use the small fast model, such as session titles
  (`generate_session_title`), use the session's main-loop model when the base
  URL is not first party, and the `haiku` alias (`claude-haiku-5-5`) when it is.
  `ANTHROPIC_SMALL_FAST_MODEL` or `ANTHROPIC_DEFAULT_HAIKU_MODEL` decides in
  both cases.
- Gateway model discovery (`GET <base URL>/v1/models?limit=1000`, keeping ids
  that match `claude` or `anthropic`, cached in `gateway-models.json`) runs only
  with `CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY`, provider `firstParty` and a
  base URL that is set and not first party. With the base URL unset it logs
  "[gatewayDiscovery] skipped: ANTHROPIC_BASE_URL is unset".
- The request headers for a first-party base URL (`x-client-request-id`,
  `x-claude-code-sandy-plover` and the hint headers that
  `CLAUDE_CODE_GATEWAY_HINT_HEADERS` controls; without that variable a
  first-party base URL or `tengu_splendid_sutton` turns them on) and the betas
  such as `cache-diagnosis-2026-04-07` are sent only with the base URL unset.
- Thinking written by another model is kept or removed only with a first-party
  base URL; then `CLAUDE_CODE_RUSTLING_PIXEL` or `tengu_rustling_pixel` decides.
  With the proxy base URL it is always removed.
- The cache renewal of `tengu_sequential_cloud` stays off in both cases.

### Live checks (2.1.323, 2026-11-13)

Checked live with the native 2.1.323 executable and a local TLS-intercepting
proxy that answered the GrowthBook requests
(`~/gb-intercept-20261113/tools/gbproxy.py`; logs in
`~/gb-intercept-20261113/logs`). These results agree with the code reading
above:

- Transport: the GrowthBook request goes through `HTTPS_PROXY` and trusts
  `NODE_EXTRA_CA_CERTS`, whether both come from the launch environment or only
  from the `env` block of `settings.json`. The debug log shows "CA certs:
  Appended extra certificates from NODE_EXTRA_CA_CERTS", and the CA lists are
  rebuilt after the settings environment is applied. Under strace every TCP
  connection went to the proxy, without DNS lookups, and nothing tried a direct
  connection when the proxy port was closed.
- Timing: in a direct session the first request left 0.13 to 0.27 s after
  launch, and the cache write followed about 0.57 s after launch. After
  `/restart` the relaunched process sent its first request 0.65 s after the
  command.
- Request: only `POST /api/eval/sdk-zAZezfDKGoZuXXKe` (the authenticated
  endpoint is not tried while `tengu_gb_eval_authed_enable` is absent), with the
  OAuth bearer, `anthropic-beta: oauth-2025-04-20` and `User-Agent:
  claude-code/2.1.323`. The body had `attributes` (14 keys, no email address),
  `forcedFeatures: []`, `forcedVariations: {}` and `url: ""`.
- Response from the server for Juraj's account: about 260 KB, with `features` as
  its only top-level key and 1,352 entries, each with `value`, `on`, `off`,
  `source`, `experiment`, `experimentResult` and `ruleId`. Sources: 952
  `defaultValue`, 384 `force`, 16 `experiment`. Served values changed between
  fetches (`tengu_quiet_badger` flipped and flipped back within a minute).
- Disk: `cachedGrowthBookFeatures` and `cachedFeatureFlags` held 1,292 entries
  each; the 60 served names left out all belong to the 81 names that are never
  read from disk. The disk reader prefers `cachedGrowthBookFeatures`.
- Startup: the tool list came from the disk cache. A served change of
  `tengu_kairos_push_notifications` reached `PushNotification` only after
  `/restart`, while commands changed in the running session (`/restart`, `/vim`,
  and `/output-style` through `tengu_maple_sundial`).
- Refresh: a served `tengu_gb_refresh_interval_minutes` of `null`, which is what
  the server serves, put the client back on 360 minutes. A changed set of served
  values applied in the running session without a restart.
- Failures: after a 503 a second request followed 0.5 s later, and after a
  connection reset 89 ms later; a request that was never answered was given up
  after 30 s, without a second request. Each session then had no payload until
  its periodic refresh. In the 503 run the second request came right after the
  debug line "[STARTUP] Running showSetupScreens()", so it is the trust step's
  `resetGrowthBook()` and `initializeGrowthBook()`, not a retry. The SDK shares
  a request that is still in flight with a new client for the same attributes,
  which is why the unanswered request was not repeated. The 30 s are the abort
  signal of Claude Code's fetch wrapper.
- cc-token proxy session (`ANTHROPIC_BASE_URL` at the proxy,
  `ANTHROPIC_AUTH_TOKEN`): no request at startup. The first request was the
  first periodic refresh, without credentials, with `sdkCachePartition:
  "no-credential"` and `apiBaseUrlHost` in the attributes. The server's answer
  to it differed from the authenticated one in 119 values, `tengu_fancy_wand`
  false among them, and the session wrote it to the disk cache.
- `ANTHROPIC_API_KEY` in place of `ANTHROPIC_AUTH_TOKEN` with the proxy base
  URL: a request at startup, without credential headers. An interactive session
  asks once in a "Detected a custom API key" dialog (default No); the answer is
  stored in `customApiKeyResponses` and kept across `/restart`. CLIProxyAPI
  accepts `x-api-key`.
- `ANTHROPIC_BASE_URL` unset with `ANTHROPIC_AUTH_TOKEN` (requests reach
  CLIProxyAPI through the intercepting proxy): Claude Code sent
  `thread:{type:create}` with the `message-threads-2026-08-12` beta once per
  process, six headers it sends only to a first-party base URL, a `diagnostics`
  body field, the `SendFeedback` tool, and title requests to `claude-haiku-5-5`.
- With telemetry on, one run ran `gh auth token` 34 times and `gh issue list` 13
  times.
- The `/restart` relaunch keeps the PID and runs with `--resume <id>
  --permission-mode auto`; `--debug-file` moves into
  `CLAUDE_CODE_RELAUNCH_RESUME_HINT_FLAGS`.

### What the server served on 2026-10-31 (2.1.314)

A Claude Code 2.1.314 run with its own `CLAUDE_CONFIG_DIR` fetched the payload for
Juraj's max account and wrote it 4 s after it started. It had his access token
without the refresh token, his `userID`, `oauthAccount` and
`claudeCodeFirstTokenDate` copied into its `.claude.json`, telemetry on,
`ANTHROPIC_BASE_URL` unset, and it was not sent a prompt. So the attributes had
`apiBaseUrlHost` unset; a session through CLIProxyAPI sends its host, on which the
server could target differently.

Against his cache from the 2026-10-08 fetch: 1,015 flags served against 857
cached, 771 the same, 74 with other values, 170 only served and 12 only cached.
87 of the 256 differing names do not occur in the 2.1.314 bundle. His cache still
holds the 2026-10-08 fetch with his own edits; a served value goes into it only
flag by flag, after its effect is known. On 2026-11-01 it took two:
`tengu_wobbly_petal` and `tengu_compact_cache_prefix`. The rows below give the served value of
each flag that was traced.

## Traced flags

| flag | default | what it does |
|---|---|---|
| `tengu_harbor_kite` | false | Controls cross-session messaging. `YE()` returns `nt("tengu_harbor_kite",false) or CLAUDE_CODE_HARBOR_KITE`, and every messaging entry point checks `YE()`: the `ListAgents` and `SendMessage` tools' `isEnabled`, the uds/bridge send paths, and the socket startup at boot. This one flag turns the whole feature on; `CLAUDE_CODE_HARBOR_KITE=1` forces it on. In 2.1.296 the check is `xi()`: `Qh().messagingBeyondOwnAgentsDisabled` turns messaging off first, then a set `CLAUDE_CODE_HARBOR_KITE` decides on its own, then on Windows `tengu_harbor_kite_win` (default true) must hold, and last `k("tengu_harbor_kite", true)` decides, so the default is true. |
| `tengu_rosy_wren` | false | 2.1.323 does not contain this name. Turns on `TaskCreate`/`TaskGet`/`TaskList`/`TaskUpdate`, which are otherwise absent on Opus 4.8+, Sonnet 5+, Fable 5+ and Mythos 5+. `CLAUDE_CODE_ENABLE_TODO_TOOLS=1` forces it on. Details below. |
| `tengu_fancy_wand` | false | Controls native `/restart` and its `/update` alias. In 2.1.323 only a `true` in a payload that the running process fetched itself enables the command; a disk-cache value, an environment variable and `CLAUDE_INTERNAL_FC_OVERRIDES` do not. Teammates and background sessions are excluded. Details below. |
| `tengu_tingly_flute` | `""` | 2.1.330: the name of a response header whose value sends a thread `continue` to the server region that holds the thread. The value must match `^anthropic-routing-[a-z0-9-]{1,48}$`; any other value turns the feature off. The client reads it with `b("tengu_tingly_flute","")` in the `stamp()` method of the class whose fields start `onLatestContinue="no_continue"`, once per request. When a response carries a header of that name with a printable value of 1 to 256 characters, `noteReplyBegan()` stores the value under the reply's message ID, and the next request that sends `thread:{type:"continue",previous_message_id}` for that reply sends the header back with the stored value. The client sends the header only with a value it received, so a name the server does not use has no effect. A hint is dropped after two failed requests that used it; a 4xx that looks like a refusal of the header makes the client resend without it, and two such refusals in a row stop the header for 30 minutes (log lines start `[routing hint]`). The registry's list of names never read from disk (2.1.323) does not include it. On 2026-11-22 the payload cached in `~/.claude.json` did not contain the flag, and two threaded Haiku responses (setup token, HTTP 200, `ANTHROPIC_LOG=debug`) contained no header whose name starts with `anthropic-routing-`, so there was no name to set. |
| `tengu_fancy_wand_copy` | `{}` | Replaces the update notice's restart text when `offer` is a non-empty string. It does not enable `/restart`. 2.1.323: read with the ordinary reader, so a disk value works, but the notice offers restarting only while the restart conditions hold and the fetched `tengu_fancy_wand` is true. |
| `tengu_gb_eval_authed_enable` | false | Tries `/api/eval-authed/<clientKey>` before the ordinary `/api/eval/<clientKey>` endpoint. A failed authenticated request falls back to the ordinary endpoint. 2.1.323: read at each request from the payload or the disk cache; the authenticated request resolves its auth headers again, after the OAuth refresh check, when the workspace is trusted. |
| `tengu_gb_refresh_interval_minutes` | `null`, meaning exactly 360 minutes | 2.1.323: the wait of the periodic feature refresh. A positive number, or a string that `Number()` turns into one, is clamped to 5 through 360 minutes, multiplied by a random factor from 0.9 to 1.1 and capped at 360, so `5` gives 4.5 to 5.5 minutes; any other value gives 324 to 360. Read before each wait, from the payload or, while the process holds none, from the disk cache. While it is set, a refresh that did not complete a fetch is retried once after 0 to 5 seconds. `CLAUDE_CODE_FEATURE_FLAGS_REFRESH_INTERVAL_MS` is not read. |
| `tengu-off-switch` | `{"activated":false}` | 2.1.323: read with `getDynamicConfig_BLOCKS_ON_INIT`, so only a fetched value counts and the read waits for the first fetch. When `activated` is true, a request to an Opus, Fable or Mythos model in a session that does not use the claude.ai OAuth login (an API key, or `ANTHROPIC_AUTH_TOKEN`) fails with "Opus is experiencing high load, please use /model to switch to Sonnet" (or the Fable text) and logs `tengu_off_switch_query`. Juraj's cache held `{"activated": false}` on 2026-11-13. |
| `tengu_log_datadog_events` | false | 2.1.323: while true, an allowlist of events is also sent to `https://http-intake.logs.us5.datadoghq.com/api/v2/logs`, unless `tengu_frond_boric.datadog` is true. Applies only at the telemetry level `default` and with provider `firstParty`, so proxied sessions send too. Juraj's cache held `true` on 2026-11-13. |
| `tengu_orford_ness` | false | 2.1.323: while true, errors are reported to `https://browser-intake-us5-datadoghq.com/api/v2/logs`, unless `DISABLE_ERROR_REPORTING` is set, the telemetry level is not `default`, the base URL is not first party, the auth source is `ANTHROPIC_AUTH_TOKEN` or `apiKeyHelper`, or the policy `allow_error_reporting` refuses. Juraj's cache held `true` on 2026-11-13. |
| `tengu_frond_boric` | `{}` | 2.1.323: read with the ordinary reader, so a disk value counts until the process holds a payload. `firstParty: true` stops first-party events and GrowthBook exposure records; `datadog: true` stops Datadog logs. Neither stops the built-in plugins' event rows, Datadog error reports or the metrics reader. See [What else the telemetry level controls](#what-else-the-telemetry-level-controls-21323). Juraj's cache held `{}` on 2026-11-13. |
| `tengu_fleetview_peers` | false | Adds other live sessions as rows in the agent-view UI (read behind `YE() && nt("tengu_fleetview_peers",false)`). Cosmetic to the fleet view; messaging works without it. Turn on only if the peer list in agent-view is wanted. |
| `tengu_harbor_kite_mode_emit` | false | Telemetry only: emits the session's messaging mode as an event (`Hoi()`). |
| `tengu_harbor_kite_limits` | `{}`, meaning built-in defaults | Rate-limit config for peer messaging (bucketCapacity, refillPerSecond, dedupWindowMs, maxSelfHops, maxChainLength, maxTrackedSenders, maxQueuedPeerMessages). The validator falls back to built-in defaults per field, so an absent or empty entry gives the defaults. Set it only to tighten a specific limit. |
| `tengu_splendid_horizon` | `{}`, meaning built-in defaults | The auto-deny timer on the permission prompt for a dangerous `rm` or `rmdir` in bypass and auto mode. `timeoutMs` (default 120000) is its length, and a disk-cache value for it takes effect. Details below. |
| `tengu_chair_sermon` | false | Broadens how attachment reminders are moved into tool results. It is not the switch for message-level system entries, and on the non-promoted fallback path ordinary text steering can already join a string-valued tool result while this flag is false. Leave it off unless its mixed-content relocation is specifically wanted; details below. |
| `tengu_moth_copse` | false | 2.1.296: `R7()` returns true when this flag is true or when `CLAUDE_MEMORY_STORES` is non-empty, even if that variable fails validation. While `R7()` is true, `Vie()` drops the auto-memory `MEMORY.md` from the context, the memory prompt no longer tells the model to add a pointer to `MEMORY.md`, and `JXr()` runs a per-turn side request that lists the memory files' frontmatter descriptions and attaches up to 5 selected files (first 4 KB each) as `relevant_memories`. Verified 2026-10-14 by capturing requests with `CLAUDE_MEMORY_STORES` set; on Juraj's Max account the selector request answered 429 `rate_limit_error` in 4 of 4 runs while the main request succeeded. |
| `tengu_mill_orange` | false | 2.1.296: adjusts the relevance recall that `R7()` turns on and does not turn local recall on by itself. Read in `JXr()` (account recall starts only while it is false), `QXr()` (when true, the main loop waits up to 2 s for the selector result), the single-token CJK query check, and `VDn()` (placement of `relevant_memories` attachments). |
| `tengu_haze_glass` | false | 2.1.296: required by `li()` and `zr()`. Both return false when `CLAUDE_MEMORY_STORES` is set, and `li()` also when `CLAUDE_CODE_DISABLE_ORG_MEMORY` is set, so they decide whether org memory is on; they do not affect the stores named in that variable. The callers of `zr()` were not followed. |
| `tengu_memory_store_resync_interval_minutes` | 60 | 2.1.296: periodic resync interval of memory-store sync, at least 1 minute. A non-positive value or `CLAUDE_CODE_DISABLE_MEMORY_PERIODIC_RESYNC` turns the periodic resync off. |
| `tengu_linked_cake` | true | 2.1.296: in `fw()`, while true, `autoMemoryDirectory` is read only from enabled setting sources, in the order policy, `--settings`, local and project (only when `lO()` holds), user. |
| `tengu_paper_halyard` | false | 2.1.296: when true, `YZn()` and `$3r()` leave Project and Local CLAUDE.md files out of the context. Read site only, not tested. |
| `tengu_plugin_hooks_modules` | true | 2.1.304: decides whether the hooks modules of plugins the person adds load: marketplace plugins, `--plugin-dir` and `CLAUDE_CODE_PLUGIN_DIRS` folders, and `~/.claude/skills/<name>` folders that hold `.claude-plugin/plugin.json`. Built-in plugins' modules load either way. The loader (`chunk-v7aynt7y.js`) tests `D_()`, which is `!Z() && !Sl() && gxr()`. `gxr()` reads `k("tengu_plugin_hooks_modules", true)` and returns true in place of a served false while `sL()` or `w()` holds (neither traced). `Sl()` is true inside a tool server's daemon; `Z()` returns `Lg()`, not traced. When the value changes in a running session the loader loads or unloads those modules and logs `installed plugins' hooks modules load` (or `unload`) `: the rollout flag (tengu_plugin_hooks_modules) reads on` (or `off`) `in a running session`. Juraj's cache held true on 2026-10-20; that day a `--plugin-dir` plugin's module loaded as `tier user` and its `prompt.compose` hook ran in a `claude -p` request. |
| `tengu_sunny_locket` | `null` (historical) | 2.1.332 does not contain this name. The current one-hour idle-compaction timer uses direct settings. **Arming.** It cancels its previous timeout and requires an attended session, a main-request journal TTL of 3600000, and a cache-statistics record with `lastRequest.ttl="1h"`, `lastActivityAt` and `expiresAt`. Attended sessions exclude `bg`, `daemon`, `daemon-worker` and configured teammates, then require an interactive host or a recognized non-child attended entrypoint. It schedules at `lastActivityAt + 0.9 * (expiresAt - lastActivityAt)`, or immediately if that time has passed: about 54 minutes after the latest cache activity for a one-hour record. Arming does not check the idle-compaction setting or token minimum. **Firing.** `autoCompactEnabled` and `idleCompaction` must be enabled; both default to true, and `DISABLE_COMPACT` or `DISABLE_AUTO_COMPACT` blocks the auto-compaction gate. The saved conversation prefix must still be available, the main journal must still be one-hour, the cache must still be warm, and the timer may be at most 60000 ms late. No main request may be newer than the saved turn used to arm it. The context minimum is `CLAUDE_CODE_IDLE_COMPACT_MIN_TOKENS`, default 200000 and floored at 100000. If `autoCompactWindow` has `raisedTo`, the context must also have at least 100000 tokens beyond its `loadTokens`. Usage-limit status must be `allowed`, or `allowed_warning` with no `surpassedThreshold` and known utilization below 0.7. A compaction host or summary callback must be available and the host must permit the work. The saved-context summary path additionally needs `precomputeCompactionEnabled`, default true, and support for swapping the summary into the conversation; the remote swap-support gate is `tengu_reactive_compact_remote`. The timer then compacts directly or prepares a summary for later use and records `tengu_idle_compact_fired` / `tengu_idle_compact_settled`. See `tengu_sequential_cloud` for the `not_one_hour` interaction with native keepalive and the separate `SleepCompactor` path. With `idleCompaction` on, this timer's roughly 54-minute firing time precedes the cc-env-overrides keepalive's 59-minute wakeup; see `~/src/cc-env-overrides/docs/cc-cache.md`, the idle-compaction passage near "about 54 minutes". Earlier cached payloads held `{"mode":"off"}` on 2026-10-20 and `{"mode":"compact"}` on 2026-10-31; this flag name is absent from the current reader. Search for `idleCompaction`, `precomputeCompactionEnabled`, `CLAUDE_CODE_IDLE_COMPACT_MIN_TOKENS`, `tengu_idle_compact_fired`, `precompute_compaction_off`, `prefix_changed` and `newer_request`. |
| `tengu_delegated_quail` | `{"mode":"off"}` | 2.1.332: selects the modes of the served and published model catalogs. The reader that returns a value with its source takes the catalog's `served` or `published` string when present, otherwise `mode`. `shadow` and `primary` keep those modes; `primary_fetch` and `primary_keep_picker` mean `primary` for published and `off` for served; other values mean `off`. The served-catalog reader returns `off` before reading the mode in bare sessions, with nonessential traffic disabled, with `ANTHROPIC_UNIX_SOCKET`, when the checks for a first-party provider and base URL fail, without an eligible OAuth account or token scope, when `CLAUDE_CODE_MODEL_CATALOG` explicitly disables the catalog, or when `allow_model_catalog` denies it. For the ordinary `cc` surface, its fetch uses `/api/organizations/<orgUUID>/model_selector/cc` for an account scope or `/api/model_selector/cc` for a token scope. The 2026-11-28 `anthropic-standin/tests/live_unix_socket.py` fixture supplied `{"served":"primary","published":"primary"}`. Both interactive runs left `ANTHROPIC_BASE_URL` unset; the TCP control reached the default `api.anthropic.com` through local TLS CONNECT and fetched one catalog, while the Unix run fetched none. On 2026-11-28, `cachedGrowthBookFeatures` in `~/.claude.json`, dated 2026-10-08 by `cachedGrowthBookFeaturesAt`, held `{"mode":"off"}`. Search for the flag name, `allow_model_catalog`, `[servedCatalog]` and `/model_selector/`. |
| `tengu_lovely_orbit` | true | 2.1.332: controls the extra catalog refresh and disk cache used for model program badges in interactive CLI sessions. The catalog surface must be `cc`, the normalized entrypoint must be the CLI category, and the credential scope must be OAuth. After the shared catalog eligibility check passes, the reader rejects a `tengu_delegated_quail` result whose source is `disabled`, whose served mode is `force_off`, or whose source is `override` and normalized served mode is `off`; it then reads this flag with fallback `true` and accepts any value other than `false`. The refresh loads cached badge rows and, when needed, fetches the `cc` catalog itself if the normal served-catalog call did not fetch. It keeps model IDs, sections, disabled status and `program_badge` in `programBadgeRows`. The standard live Welcome header reads the row for the displayed main or viewed-agent model. The row must be enabled and outside the `deprecated` section, with a nonempty message after whitespace normalization; the checks for a first-party provider, base URL and OAuth inference auth must pass, the workspace and session must not be remote, and a stored account scope must still match the account and organization when no explicit `CLAUDE_CODE_ACCOUNT_UUID` is set. The header displays the message next to the model, next to the plan, or on its own line as width permits; variant `warning` adds warning color and an icon. When the separate badge state is absent, the header may use the active served catalog. The 2026-11-28 native fixture supplied `true` with an empty catalog. The saved cache observed that day, dated 2026-10-08 by `cachedGrowthBookFeaturesAt`, contained no value for this flag. Search for the flag name, `programBadgeRows`, `program_badge`, `model_catalog_badge_fetch` and `site:welcome`. |
| `tengu_sequential_cloud` | false | 2.1.332: configures Claude Code's renewal of the main conversation's cache. The ordinary flag reader rejects nonobjects and objects that fail the schema: `enabled` must be `true`; `touchIntervalSeconds` is 10 to 120, default 30; `activityWindowMinutes` is 1 to 1440, default 60; `inFlightWindowMinutes` is optional, 1 to 1440. While a turn or subagent runs, the larger of the activity and in-flight windows applies; compacting does not select the larger window. `resumeTouches` defaults to false, also on an invalid value, and resumed records stop with `resume_touches_off` unless it is enabled. **Eligibility.** The request must have the TTL decision `{ttl:"1h",reason:"subscriber"}`. Renewal requires an interactive session, provider `firstParty`, `ANTHROPIC_BASE_URL` unset or with host `api.anthropic.com`, OAuth inference auth, permitted experimental betas and `allow_cache_keepalive`, no request refusal, no `CCR_SESSION_PROFILE` or `ANTHROPIC_UNIX_SOCKET`, and nonessential traffic not disabled. The first request of a new chain also excludes `usage_based` billing and active usage overage. A `cc-token` proxy session using `ANTHROPIC_AUTH_TOKEN` does not use the required OAuth auth and never renews, with or without `ANTHROPIC_BASE_URL`. **Header and journal.** An eligible main request sends `cache-keepalive-2026-09-03` while its `cache_control` entries still ask for one hour. Sending the beta changes the main-request journal lifetime to 300000 ms through `adjustLastMainThreadCacheTtlMs`. For the current chain, a response with `anthropic-cache-keepalive: active` keeps that lifetime and starts the sender. A response without `active` restores 3600000 ms, stops the sender and logs `[cache-keepalive] response not active` with the request ID. **Touches and expiry.** The sender posts `/v1/messages/cache_touch` with the accepted request's `request_id` every `touchIntervalSeconds` while the latest activity (`main_request`, `user_input`, `work_start`, `work_end`, `awaiting_user_start`, `awaiting_user_end`) is within the window. A successful touch advances the record's renewal time and resets its missing-touch counter. For a request made in this process, if its chain is current, the keepalive beta is still sent and the account is not in overage, it also records the five-minute renewal through `recordLastMainThreadCacheRenewal` and updates the cache-statistics journal. A record whose renewal is 290000 ms old stops with `entry_lapsed` inside the activity window or `record_expired` outside it: the sender reserves its ten-second timeout before the five-minute lifetime ends. An open response stream is exempt from this lapse check; completion or cutting of the stream updates the renewal time. **Failure limits.** HTTP 404 with a request ID is classified as `touch_not_found`, without one as `touch_route_not_found`. Either increments the record's missing-touch counter, and the third failure since the last success stops that record; `touch_not_found` is ignored while its response stream is open. A stopped genuine missing record clears the generic failed-request counter and counts toward a separate missing-record total only if its stream completed. Three such records make the next new chain omit the beta (`off for this chain: no records`) and reset that total. Other final errors count once per stopped request; three trigger a 3600000-ms refusal interval. Success resets the counters. A rate-limit response applies backoff without replacing the last result with a counted failure. An armed touch's HTTP 400 or ordinary 403 refuses renewal without an expiry and logs `off for this login`; a revoked-token 403 (`OAuth token has been revoked`) is instead `touch_unauthorized`. An account-epoch change resets the refusal, and a timed refusal also ends at its deadline. **Chain rule.** Once a main request goes out without the beta, later requests in that chain cannot add it, even if the flag turns on. A new chain clears that rejection and checks eligibility again. In a chain that has the beta, turning the flag off removes it from the next main request, logs `off for this chain: flag off`, and prevents re-enabling it within that chain. The sender also rereads the flag at each tick and stops with `flag_off`. **Idle compaction.** The one-hour idle-compaction timer requires a 3600000-ms main-request journal both when arming and when firing; it also requires the latest cache-statistics entry to have a one-hour TTL. Keepalive's 300000-ms journal makes both checks return `not_one_hour`. Stopping touches alone does not restore 3600000 ms. In 2.1.332, `idleCompaction` and `precomputeCompactionEnabled` read boolean settings with true defaults; neither `tengu_sunny_locket` nor the historical `tengu_bubbly_canyon` keepalive scheduler is read, and the old `name:"keepalive"` scheduler configuration is absent. A separate `SleepCompactor`, enabled by `CLAUDE_CODE_SLEEP_COMPACT` in a remote, noninteractive host, has its own cache-warmth, idle and usage-limit checks without the one-hour journal requirement. Its host condition does not overlap native renewal's interactive-session condition. **Cache writes.** `~/src/cc-env-overrides/docs/cc-cache.md`, section "Claude Code's TTL and its own renewal", records from October 2026 transcripts that accepted renewal writes five-minute entries, a one-hour request does not read five-minute entries, and a five-minute request reads both kinds. Returning to one-hour caching rewrites entries that were kept only as five-minute entries. **Server observation, 2026-11-13.** The server served `false` for Juraj's login (source `defaultValue`), and his cache held `false`. With `{"enabled":true,"touchIntervalSeconds":30,"activityWindowMinutes":60}` in a local flag answer, direct stored-login sessions on Haiku 5.5 and Fable 5.1 sent the beta with three one-hour `cache_control` entries. The responses lacked `active` and reported one-hour writes, and the client sent no touch, including with `DISABLE_TELEMETRY=1` and the value in the disk cache. Those runs did not activate renewal for this login: the flag alone cannot start it without the server's active response. The 10,573 main responses in his 2026-11-08 to 2026-11-13 transcripts that asked for one hour (`promptCacheRequested`, recorded since 2.1.319) wrote no five-minute cache. **Local fixture, 2026-11-28.** `anthropic-standin/tests/live_unix_socket.py` supplies `{"enabled":true,"touchIntervalSeconds":10,"activityWindowMinutes":60}` and answers with the active header. With `ANTHROPIC_BASE_URL` unset, the default-host TCP control sent two touches during 25 seconds after its identified main turn; the matched Unix run sent none and omitted the keepalive beta. The saved cache observed that day, dated 2026-10-08 by `cachedGrowthBookFeaturesAt`, still held `false`. Search for the flag name, `anthropic-cache-keepalive`, `/v1/messages/cache_touch`, `adjustLastMainThreadCacheTtlMs`, `recordLastMainThreadCacheRenewal`, `entry_lapsed`, `record_expired`, `touch_not_found`, `touch_route_not_found`, `not_one_hour` and `CLAUDE_CODE_SLEEP_COMPACT`. |
| `tengu_prompt_cache_1h_config` | `{"allowlist": ["repl_main_thread*", "sdk", "auto_mode", "memdir_relevance"]}` | 2.1.332: supplies the allowlist of query sources for the one-hour subscriber TTL. **Precedence.** The decision maps `resume_cache_warm` and `comparison_fork` to `sdk`, then checks `FORCE_PROMPT_CACHING_5M`; the selected `CLAUDE_CODE_PROMPT_CACHE_TTL` or `CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL`; the corresponding `promptCacheTtl` or `subagentPromptCacheTtl` setting; an agent's frontmatter TTL, skipping a one-hour value under the applicable overage rule; and finally `ENABLE_PROMPT_CACHING_1H`, or `ENABLE_PROMPT_CACHING_1H_BEDROCK` for Bedrock. The fixed four-entry fallback list above decides whether the main or subagent override applies; changing the served allowlist does not change that classification. **Selection and lifetime.** With no explicit result, ordinary OAuth inference auth and no applicable usage overage are required; otherwise the result is `{ttl:"5m",reason:"default"}`. The reader's `ignoreOverage` option can bypass its overage calculation. Only an eligible decision that reaches the allowlist branch reads this flag. An absent `allowlist` field becomes `[]`; an absent flag uses the four-entry fallback. Matching rejects an undefined query source and otherwise uses exact equality, with only a final `*` matching a prefix. A match gets `{ttl:"1h",reason:"subscriber"}`, otherwise `{ttl:"5m",reason:"default"}`. The first eligible decision stores the list in the host's `requestLatches.promptCache1hAllowlist`, and later decisions reuse it. A fresh host starts without a stored list. The class has a reset method, but its runtime reset trigger remains undetermined. **Observed values.** On 2026-11-28, `cachedGrowthBookFeatures` in `~/.claude.json`, dated 2026-10-08 by `cachedGrowthBookFeaturesAt`, held `["repl_main_thread*","sdk","auto_mode","rolling_compact","memdir_relevance","agent_classifier","prompt_suggestion","away_summary","extract_memories"]`. The 2026-11-28 `anthropic-standin/tests/live_unix_socket.py` fixture supplied `{"allowlist":["repl_main_thread*"]}` without a TTL override; both matched interactive main requests asked for one-hour cache. Search for the flag name, `requestLatches`, `promptCache1hAllowlist`, `replacePromptCache1hAllowlist`, `repl_main_thread`, `FORCE_PROMPT_CACHING_5M`, `CLAUDE_CODE_PROMPT_CACHE_TTL` and `CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL`. |
| `tengu_composed_plum` | `null`, meaning `{"mode":"full","refreshSeconds":[30],"maxInputTokens":2000,"writer":{}}` | 2.1.310: the configuration of agent summaries (the "Describe your most recent action" requests) for agents whose timer starts while the session's main-loop model is neither Fable nor Opus, which includes GPT models through a proxy. `Qn()` picks the flag by that family once per agent, when its timer starts (`tu()`, `Bd()`: fable `tengu_starry_wall`, opus `tengu_groovy_ember`, any other `tengu_composed_plum`), and rereads its value at every tick. The schema `Ud`: `mode` `full` or `short` (default `full`); `refreshSeconds`, 1 to 16 integers clamped to 30 to 240, where the wait before an agent's k-th summary is entry min(k, last) (default `[30]`); `maxInputTokens`, clamped to 1000 to 8000 (default 2000), read only in short mode; `writer`, optional `fable` and `opus` strings of 1 to 100 characters, which take effect only in short mode and only when they equal the configured small fast model (`yb()` with `v0e()`). `be()` uses short mode only when the agent's model family is Opus or Fable and the model does not need a usage-credits consent dialog (`vje()`), so for a GPT agent only `refreshSeconds` has an effect. Full mode (`ou()`, querySource `agent_summary`) forks the agent's records as filtered by `Pfo()` and appends the Describe prompt; short mode (`nu()`) sends notes on the agent's last steps without prompt caching. The timer `fi()` wakes every 30 s (`te()`) and sends once the wait has passed since the agent's previous summary request finished and `${messages.length}:${last.uuid}` of `Pfo(messages)` has changed; each content block of a streaming response is its own record, so thinking-only records change that key although the request builder drops them, and the same context goes out again. `ste()` starts the timer when `enableSummarization` is true: always for forks, forked skills, `/fork <directive>` and `/subtask`; for background Agent-tool launches in an interactive session in coordinator mode or while the fork feature `Gdn()` is on, except in-process teammates; for resumed agents when `OSe()`, coordinator mode, a fork or the fork feature holds. `CLAUDE_CODE_AGENT_PROGRESS_SUMMARIES` sets `OSe()` in non-interactive and SDK runs, which turns the timer on and makes `fi()` ignore the flag. `Gdn()` is off in coordinator mode, with `CLAUDE_CODE_FORK_SUBAGENT=false` (also `0`, `no`, `off`) and under `forkSubagentDisabled`, a host capability that only `claude mcp serve` sets; turning it off removes the Agent tool's fork type, while `/fork`, `/subtask` and resumed forks keep the timer. `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS` makes launches foreground, where the timer needs `OSe()`. Whatever the flag holds, the timer keeps running. In 2.1.314 this flag and `tengu_groovy_ember` and `tengu_starry_wall` are in the set of names the client never reads from the disk cache (`if(Dr.has(e))return{value:n,source:"fallback"}` in `getFeatureValueWithSource`; 2.1.310 still read them from disk), so a value in `cachedGrowthBookFeatures` does not take effect; only a fetched payload does, and the payload served to Juraj's max account on 2026-10-31 did not include any of the three. In 2.1.310 a process read a cached value when it read the disk cache at all; see [Since 2.1.293 the disk-cache variable must be in the launch environment](#since-21293-the-disk-cache-variable-must-be-in-the-launch-environment). Juraj's cache did not hold a value on 2026-10-26, when 1,129 full-mode summaries of GPT agents read 556.7M cached tokens through CLIProxyAPI (`/tmp/cachebust-20261026/report.md`, section 4). 2.1.316 does not read this flag: its name occurs only in the never-from-disk set, and `tengu_groovy_ember` is the one agent-summary flag left. |
| `tengu_groovy_ember` | `null`; in 2.1.316 that means `{"mode":"full"}` | 2.1.310: the agent-summary configuration of `tengu_composed_plum`, for agents whose timer starts while the session's main-loop model is Opus. 2.1.316: the one agent-summary flag left, read for every agent's timer whatever the model family, except under an SDK host that turned agent progress summaries on (`mke()`, the launch option `sdkAgentProgressSummariesEnabled`), where full mode applies. The schema keeps only `mode`, `full` or `short` (default `full`); `refreshSeconds`, `maxInputTokens` and `writer` are gone. The timer `Di()` rereads the flag at each tick and schedules the next tick `waitsMs[0]` after the current one ends, default 30 s (`hu=30000`); its only caller passes no `waitsMs`, so no setting changes the 30 s. Short mode needs a writer model from `bss()`, which returns none when `ANTHROPIC_SMALL_FAST_MODEL` or `ANTHROPIC_DEFAULT_HAIKU_MODEL` is set or the provider is not `firstParty` (its other terms were not traced). The writer gets notes on the agent's last 60 messages in a request without prompt caching, at low effort (`Ru()`), and after a failed short-mode call the timer stays in full mode. The notes' size is fixed in the code, not by the flag: `wi()` gets `maxTokens` = `Mu` (2000) minus `vu` (500) minus the size of the label lines, and `Ru()` caps the reply at `wu` (2108) output tokens. The timer's `Re()` takes the writer from `bss()` alone, and returns none under an SDK host that turned summaries on. Full mode's `xu()` sends the agent's records through `wP()` with `cacheSafeParams` and `skipCacheWrite:!0`. This moves the message cache marker back from the Describe message; it does not disable cache creation at the earlier marker. The latest user message can therefore be uncached input even when the agent's own request already cached it. Claude reports uncached input, cache reads and cache creation separately, whereas Codex includes cache reads in its total input count. See [Agent-summary token usage](#agent-summary-token-usage-21316). When the timer starts in 2.1.316 (the `enableSummarization` argument of `yoe()`): `mke()` reads the SDK launch option `sdkAgentProgressSummariesEnabled`. In startup function `Ln({interactivity:n})`, `S` is true when `n.kind` is `non-interactive` or `Zut(process.argv.slice(2))` is true. `Zut()` detects `-p`/`--print`, `--init-only`, an argument starting with `--sdk-url`, or stdout not being a TTY; its argument scanner stops at `--` and skips option values. When `S` and the parsed boolean `CLAUDE_CODE_AGENT_PROGRESS_SUMMARIES` are both true, `PLn(true)` sets that SDK option. This depends on non-interactive startup detection, not the client-type name: a print run or a run with redirected stdout can enable it without an SDK entrypoint, while an interactive TTY run does not enable it merely by setting the variable or an SDK entrypoint. This startup check only sets the option to true; setting the variable to false does not turn off the separate fork and background-agent summary conditions below. `_e()` is true when the session is not interactive; `tfe()` is the fork feature, which `ran()` turns off in coordinator mode, under `forkSubagentDisabled`, with `CLAUDE_CODE_FORK_SUBAGENT=false`, and in a non-interactive run when `tengu_federated_ullman` is true and the variable is not true. A background Agent-tool launch (`Xo()`, invocationKind `spawn`) passes `mke()||(coordinator mode||rn)&&!_e()`, where `rn` is the fork feature without a teammate context (in an interactive session `NSt()` is then true, since `CI()` needs a non-interactive run); a foreground launch passes `mke()` alone, so it gets summaries only under the SDK option; a resumed agent (`Wr()`, invocationKind `resume`) passes `mke()||(coordinator mode||the agent is a fork||tfe())&&!_e()`; forked skills (`Fzn()`) and `/fork` and `/subtask` (`Sin()`) pass true; the digest observer passes false. So in an interactive session with the fork feature on, which is its default, every background agent, resumed agent, fork and subtask runs the timer. Hooks do not see summary requests, since they are not tool calls. Juraj's CLIProxyAPI answers 2.1.305 to 2.1.316 full-mode summaries locally since 2026-11-01 with its claude-agent-summary plugin (`examples/plugin/claude-agent-summary` in ~/src/cliproxyapi). 2.1.310's limit of short mode to Opus and Fable agents is gone. Full mode (`xu()`) forks the agent's records as filtered by `Bxo()`, the same filter as 2.1.310's `Pfo()`, and appends the Describe prompt; its text is the same in 2.1.310, 2.1.314 and 2.1.316. The flag is in the never-from-disk set since 2.1.314, and the 2026-10-31 payload did not include it, so 2.1.316 defaults to full mode. An enabled timer schedules a tick 30 s after the previous one ends; unchanged activity and in-flight request holds can skip or defer a summary request. |
| `tengu_starry_wall` | `null` | 2.1.310: the agent-summary configuration of `tengu_composed_plum`, for agents whose timer starts while the session's main-loop model is Fable. 2.1.316 does not read it; see `tengu_groovy_ember`. |
| `tengu_wobbly_petal` | `null`, meaning `{"sessionModelFamilies":[],"sdkHosts":false,"coldAfterSeconds":270}` | 2.1.314: whether the agent-summary timer holds a full-mode summary while the agent's own request is still awaiting its response and the agent has not had a response yet or its last one is at least `coldAfterSeconds` old (0 to 3600). The hold rechecks every 2 s for at most 5 minutes. `sessionModelFamilies` (up to 16 names) lists the session model families it applies to (`other` covers GPT models through a proxy); `sdkHosts` applies it when an SDK host runs the session. Read from the disk cache. Served to Juraj's max account on 2026-10-31 as `{"sdkHosts":false,"sessionModelFamilies":["sonnet","opus","haiku","fable","other"]}`, which his cache holds since 2026-11-01. 2.1.316 reads it the same way, with the same schema. |
| `tengu_tidy_frost` | false | 2.1.304, unchanged from 2.1.296: read last in `zbe()`, only when the caller passes the main thread's model and the main thread's latest request asked for 5-minute cache and is still live for that model (`N4o()`). A request that would otherwise get the 1-hour subscriber default then gets 5 minutes, reason `live_5m_cache`. The callers that pass the model were not followed. Absent from Juraj's cache on 2026-10-20, so it reads false. 2.1.316, unchanged: the TTL decision (the function that returns `{ttl:"1h",reason:"subscriber"}`) reads `v("tengu_tidy_frost",!1)` last, after the fixed TTLs, the subscriber and overage check and the `tengu_prompt_cache_1h_config` allowlist. The live check is the request journal's `isLastMainThreadAskLive(300000, model)`, true when the journal's latest main-thread ask was for 300000 ms, with the same model, belongs to the latest main request, and was made less than 300000 ms ago. So once that 5-minute request is 5 minutes old, or the model changes, the next request gets the 1-hour default again. The main request builder passes the main-thread model only under one of its conditions, which was not traced; callers that pass no model, such as the `repl_main_thread` 1-hour checks, never get `live_5m_cache`. Verified 2026-11-02 in the extracted 2.1.316 bundle. The name occurs once in 2.1.316, at this read site, so it is not in the never-from-disk set and a cache value takes effect. Absent from Juraj's cache until 2026-11-02 04:11, when it was set to `true` there by hand at his request. |
| `tengu_saffron_lattice` | `{}` | 2.1.305: the Fable billing config, without an env override. `rg()` in `chunk-4msg6xg9.js` parses it with the schema `Zh`: `enabled`, `planLimitsEndDate` (a string), `overageConsentRequired` and `perModel` (model id to `{"enabled": true\|false}`; two spellings of one model with different values count as billed). `fGe(model)` returns the `enabled` of a `perModel` entry for the model when there is one, false when `enabled` is false, and otherwise `overageConsentRequired === true \|\| planLimitsEndDate !== undefined`, so any end date counts, past or future; session 37ecf7d2 read 2.1.220 as applying the rules only once the date had passed. Where `fGe()` is true the usage-credits consent dialog opens before a Fable request; see [Usage-credits consent dialog](#usage-credits-consent-dialog-21305). History: in August 2026 (2.1.220) the cached value `{"enabled": true, "planLimitsEndDate": "2026-07-20T07:00:00Z"}` became readable once `CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF` was set for `tengu_kairos_loop_dynamic`. It opened the consent dialog and replaced Fable with the first non-Fable model in the list, a forced Sonnet, and consenting could not help because `cachedExtraUsageDisabledReason` was `org_level_disabled`. The cached entry was edited by hand to `"enabled": false` (sessions 62f20830 and 37ecf7d2). Since a refetch on 2026-10-01 the server itself sends `{"enabled": false}`, which Juraj's cache still held on 2026-10-21; so in October 2026 this flag is not what opens the dialog. |
| `tengu_saffron_credits_only_tiers` | `["enterprise"]` | 2.1.305: `HUt()` is true for a subscription tier in this list, and for `enterprise` unless `upn()` (not traced). The consent check then reports `admin_billed` and none of the usage-credits dialogs opens. The tier is `gr()`: null unless `Qa()` holds, else the credential's `subscriptionType`, else `Fw()`, which is null while `CLAUDE_CODE_OAUTH_TOKEN` is set (`vN()` is false). Whether the credential of such a token carries a `subscriptionType` was not traced; with a null tier the list has no effect. Juraj's cache held `["enterprise"]` until 2026-10-21, when it was edited by hand to `["enterprise", "max", "pro", "team"]` to stop the dialogs. The 2026-10-31 payload served `["enterprise"]`; the cache keeps Juraj's edit. |
| `tengu_calm_seal` | `null` | 2.1.305: the families besides Fable that `Y4()` treats as usage-credits models, so the consent check covers them too. Juraj's cache held `["Mythos"]` on 2026-10-21. |
| `tengu-model-error-overrides` | `{}` | 2.1.305, read with `JR()`, not `k()`: a non-empty `block` string for a model makes `Y5n()` true, and the consent dialog does not open for that model. What the request does then was not traced. |
| `tengu_ember_latch` | false | 2.1.305: one term of `k5t()`, which decides whether the consent dialog offers to buy usage credits in Claude Code ("Yes, buy usage credits") instead of sending the person to claude.ai or to an admin. |
| `tengu_saffron_ladder` | false | 2.1.305: `J2s()` is `Wle() && flag` (`Wle()` not traced); with it the Fable consent dialog offers "Upgrade to Max". |
| `tengu_pewter_brook` | false | 2.1.314: one of the inputs that decide whether the terminal uses the fullscreen renderer. The `tui` setting (`fullscreen` or `default`) decides first, then two other checks, then this flag, read once per process with `_n()`. Juraj's cache holds true from the 2026-10-08 fetch; the 2026-10-31 payload served false. |
| `tengu_cedar_lantern` | true | 2.1.314: adds the system-prompt section that begins "When you have enough information to act, act. Do not re-derive facts already established in the conversation". `CLAUDE_CODE_ACT_DONT_REDERIVE` overrides it. Read with `Cn()`, which keeps the first value for the life of the process, so a cache change applies from the next start. Juraj's cache held false from the 2026-10-08 fetch; served true on 2026-10-31. In 2.1.316 `_ur()` reads the variable as a tri-state boolean (`L.triBool()`); when it is unset, the flag decides with a code default of true. Juraj set the variable to 1 in `~/.claude/settings.json` env on 2026-11-03. |
| `tengu_read_dedup_killswitch` | false | 2.1.314: when true, the Read tool returns a file's content again when an unchanged file is read a second time, in place of its short reply that the file is unchanged. Served true on 2026-10-31. |
| `tengu_compact_cache_prefix` | true | 2.1.310 and 2.1.314: when true, compaction first sends its summary request as a fork of the conversation, with the conversation's system prompt, tools and messages, so it can read their cache. When false, or when that attempt fails, it sends a standalone request with the system prompt "You are a helpful AI assistant tasked with summarizing conversations." and a reduced tool set. Juraj's cache held false from the 2026-08 and 2026-10-08 fetches, yet on 2026-10-26 a 2.1.310 compaction (CLIProxyAPI log `120939-5f809b7a`) in a session that read the disk cache took the fork path; why was not determined. Served true on 2026-10-31; his cache holds true since 2026-11-01. |
| `tengu_maple_pier` | true | 2.1.314: shows, once (`hasSeenAutoDefaultNudge`), a nudge suggesting auto mode as the default permission mode when user settings set another default mode. Juraj's cache held false; served true on 2026-10-31. |
| `tengu_maple_ferry` | 0 | 2.1.316: the time after which a Bash or PowerShell call of an asynchronous subagent is moved to the background. `CWr()` returns the flag for an async subagent that is not the main session (0 for inner calls, hook callers, unnamed plugin calls and two other conditions not traced). `jnr()` then caps the call's timeout at the larger of that value and 2000 ms, and a command still running at the cap is moved to the background with the result "Command was moved to the background (ID: ...) after running for Ns", so the subagent gets its turn back. With 0, a subagent's foreground call runs to its own timeout. The main session's cap comes from `CLAUDE_CODE_AUTO_BACKGROUND_TIMEOUT_MS` instead. Served 180000 on 2026-10-31. It was missing from Juraj's cache on 2026-11-03, so subagents waited in the foreground and waits longer than 5 minutes cost them their prompt cache; set back to 180000 in the cache the same day at his request. A running 2.1.316 process used the new value without a restart: a subagent's 200 s foreground `sleep` moved to the background at 180 s. The flag has no env override, so the cache is the only switch, and a fetch by a process with GrowthBook enabled can remove it again. (2.1.314 names the function `N1r()`.) 2.1.319, 2.1.322 and 2.1.323 do not contain the flag's name. There the time is the constant 180000 in the code, under the same conditions, and 0 when the response that the caller passes wrote 1-hour cache, or wrote no cache and asked for 1 hour (`promptCacheRequested`), or prompt caching is off; which response the caller passes was not traced. So only 2.1.314 and 2.1.316 read the value in the cache. The server still served 180000 on 2026-11-13. |
| `tengu_rustling_pixel` | `"all"` | 2.1.316: decides which thinking blocks written by another model a request keeps. `Pcn()` computes the mode with `Khr()` at the first request of a conversation, stores it in session state (`Ws().foreignThinkingKeep`) and keeps it until a conversation reset (`clear`, `resume`, `spare_claim` or `remote_attach`, through `E8s()`); a base URL changed at runtime does not recompute it. `Khr()` returns `none` unless `us()` holds (provider `firstParty` and `Oi()`, which is true when `_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL` is true, when a clientDataUrl document applied `assume_first_party_base_url`, or when `ANTHROPIC_BASE_URL` is unset or has the host api.anthropic.com) and, while `GK()` is false, `ute()` holds. A session whose base URL is a local proxy therefore gets `none` without reading the variable, the client data or the flag. Otherwise `CLAUDE_CODE_RUSTLING_PIXEL` decides when set (`all`, `upgrade` or `none`; any other value logs a warning and means `upgrade`), then `tengu_rustling_pixel` in the cached client data (`Id()`), then the flag. The request builder `Qyn()` passes the mode to `E_n()`, which removes `redacted_thinking` blocks and thinking blocks with a non-empty signature from every assistant message whose `message.model` differs from the request model, is not `<synthetic>`, has a different identity and is not a model the server used to answer requests for the request model. `all` exempts every message that has a model, `upgrade` exempts a message only when both are Claude models and the request model's family ranks the same or higher with an equal or newer version (`yxi()`), and `none` exempts none, so a GPT request model loses all Claude thinking under `upgrade` as under `none`. Thinking blocks without a signature are never removed by this step. An assistant message that held only signed thinking is left empty, and the normalizer sends it as `(no content)`. When a request that kept foreign signatures gets a 400 about a thinking signature, `Hte()` logs `api_keep_thinking_on_model_change` or `api_keep_thinking_on_upgrade` and sets the mode to `none` for the rest of the conversation. The variable is not in the settings-env denylist. Juraj's cache held `"upgrade"` on 2026-11-03, and the cached client data did not have the key. |
| `tengu_wise_comet` | false | 2.1.316: whether compaction that keeps a tail of messages strips the thinking in that tail. When the kept messages hold thinking blocks, `v8e()` asks `Eri()`: `CLAUDE_CODE_WISE_COMET` decides when set (`1`, `true`, `yes`, `on` strip; `0`, `false`, `no`, `off` keep); otherwise it strips only when the model's thinking type is `adaptive` and the flag is true. A strip appends a `thinking_stripped` attachment with scope `all`; from then on every request removes the thinking blocks of all messages before that attachment and puts the text `[Thinking removed]` in a message that would be left empty. A rewind or a later compaction that removes the attachment appends a new one for the messages it keeps. The log line is `compact: kept tail holds N thinking block(s); strip=on|off (decided by env|thinking_type|flag; ...)`. The variable is not in the settings-env denylist. Juraj's cache held false on 2026-11-03. |
| `tengu_polished_dewdrop` | `""` | 2.1.316: the `block_binding.prefix_mismatch_behavior` value that Claude Code puts in the `thinking` parameter when it sends the thinking-binding-controls beta. `gcn()` returns nothing unless `us()` holds (see `tengu_rustling_pixel`); then `CLAUDE_CODE_POLISHED_DEWDROP`, then the cached client data, then the flag. `drop` sends `drop_block`, `block` sends `error`, and any other value sends no `block_binding`. Blocks the server reports as dropped are recorded as `thinking_drop` attachments (`Fcn()`, telemetry `tengu_thinking_drop`). Juraj's cache held `"off"` on 2026-11-03, so no `block_binding` is sent. |
| `tengu_thinking_block_resumption` | false | 2.1.316: `S8s()` lets Claude Code resume a response that ended inside a thinking block only when this flag is true, `dQe()` holds for the model, the response is marked resumable, and the context has room for 2048 more tokens. Only this check was read; what the resumed request sends was not traced. Juraj's cache held false on 2026-11-03. |
| `tengu_hover_rest` | false | 2.1.323: decides whether the process keeps its transcripts, teammate mailboxes, plugin loads and agent metadata in a storage backend that is handed to it, instead of its own files. Read as `CLAUDE_CODE_HOVER_REST` when that is set, else the flag, and pinned at the first read for the whole process: a later read with another value logs "tengu_hover_rest read <value> at a second pin in this process; keeping the first decision", and a value that is not a boolean counts as off. While it is on, a store that is handed in takes the agent metadata that `persistAgentMetadata` writes and `readAgentMetadataAtPath` reads, in place of `agent-*.meta.json`, and `readTranscriptForLoad` reads a transcript that has a storage key and no file only through the store; without a store, each of these keeps the files. The backend factory that start-up calls by default returns no backend in this build; whether a caller passes another factory is not traced. The daemon starts its background sessions with `CLAUDE_CODE_HOVER_REST=1` while the flag is on. super-subagent and reingest-transcript read the files only, so they would not see an agent or a transcript kept in such a store. |

Reading a flag from a mod (2.1.323): the engine's interface builder has a
`flag.value(name, fallback)` operation, but the table of core nouns leaves
`flag` out (its check always returns false in the public build), the plugin API
types (`index.d.ts`, "Written by Claude Code 2.1.323.") do not declare `$.flag`,
and the host refuses the call with "reads a feature flag, which this build has
no table of". If it ran, it would return only the value, not its source.
`setGrowthBookConfigOverride` does nothing, and no plugin event reports a
GrowthBook refresh. A plugin can read `cachedGrowthBookFeatures` from
`~/.claude.json`, as cc-env-overrides does (`remoteFeatures()` in its
`overrides.js`); that file holds the last saved payload, not a session's values
or the values kept by `getFeatureValue_SESSION_PINNED`.
`$.env.set("DISABLE_GROWTHBOOK", "1")` would make every later read in the
process return its default (read from the code, not tested), but no call sets a
chosen value. A user plugin's hooks module runs in a worker thread unless
`CLAUDE_CODE_HOOKS_SAME_THREAD` is true, which only the child of `claude plugin
test --file` sets; in both modes it runs in a vm context without `process`, and
`$.env.get` and `$.env.set` read and write the main process's live environment.
Values that a plugin other than a built-in one writes with `$.env.set` reach
Claude Code's own requests, the Bash tool and the hooks and MCP servers that do
not come from the organization, but not tmux teammates, `/restart`, other
relaunches, or the organization's hooks and MCP servers.

## Agent-summary token usage (2.1.316)

Full-mode `xu()` inherits `baseParams` through `cacheSafeParams`. It does not
lower the agent's effort or turn thinking off. Short-mode `Ru()` explicitly
sets low effort and disables prompt caching; that does not describe the
full-mode default.

`kun()` implements `skipCacheWrite` by stepping back one eligible message when
placing the message cache marker. When Describe text joins the latest user
message, the marker can end at the preceding assistant tool call. The latest
tool result and the Describe text are then uncached input. A cache entry that
the agent's own request wrote through that tool result does not make the
summary read it from cache: its marker ends earlier. When a completed assistant
reply precedes Describe, the marker can cover that reply and create a cache
entry for it. The option prevents marking the Describe text, not all cache
creation.

[Direct Claude measurements](research/agent-summary-usage/README.md) reproduce
these arrangements with synthetic input on Fable 5.1, Opus 5.5 and Sonnet 5.5.
They separate uncached input, cache reads, cache creation, output and thinking,
and record the cache misses observed when effort changed. They measure API
consumption, not the native timer's frequency or a historical subscription
quota percentage. Full-mode calls also set `skipTranscript:!0`, so summing
ordinary agent transcript turns does not account for their usage.

## Usage-credits consent dialog (2.1.305)

The dialog titled "You've reached your Fable limit", or "Fable 5.1 now uses usage credits", with the
choices "Continue with Fable 5.1" and "Not now", is the prompt `fable_overage_consent_prompt`. The engine
(`chunk-ntt9607d.js`) opens it before a request to Fable when `HUe(model)` holds: `Jke(model)`, no
`tengu-model-error-overrides` block for the model, and a session that can show the dialog. `Jke()` is
true when `Pcn(model)` in `chunk-4msg6xg9.js` returns `needs_consent` or `needs_credits`:

1. `Y4(model)` gives the family: Fable, or a family in `tengu_calm_seal`; any other model is
   `included_in_plan`.
2. `LW()` gives `pay_per_request`; it is true outside the first-party provider, when `wt()` is false,
   and for two other terms not traced.
3. `HUt()` (`tengu_saffron_credits_only_tiers`) gives `admin_billed`.
4. `ONr(model)` must be true, otherwise `included_in_plan`. It is `fGe(model)`
   (`tengu_saffron_lattice`) or `F5o()`, the latch `host.accountCreditLatches.usageCreditsRequired`.
5. No consent for the current organization (or account) in the config key `fableOverageConsentV2`
   (`{"<organization uuid>": true}`, or `"acct:<account uuid>"` without an organization; other families
   in `usageCreditsOnlyModelConsent.<family>`), nor for this session, gives `needs_consent`. The current
   organization is the one `oauthAccount` in the global config names, the stored /login account
   (`pn()`), and only while `Qa()` holds: no API key, `apiKeyHelper` or `ANTHROPIC_AUTH_TOKEN` in use,
   among other terms (`Gn()`, `ac()`, `e1()`, `av()` and `Rhe()` were not traced).
   `CLAUDE_CODE_OAUTH_TOKEN` is not one of those terms, so a cc-token override is checked against the
   stored login's organization, not the token's. With `ANTHROPIC_AUTH_TOKEN` set, as by the cc-token
   proxy, `Qa()` is false unless `av()` or `Rhe()` hold, and then only a consent given in the running
   process counts, which a write to the config file cannot supply.
6. `KMe()` false, read from the config key `cachedExtraUsageDisabledReason`, gives `needs_credits`;
   `out_of_credits` there gives `out_of_credits`, which does not open the dialog.

The latch is not a flag. Two places set it to true, and nothing in 2.1.305 sets it back except
`reset()` of its class, for which no caller was found; it lasts for the life of the process:

- the rate-limit tracker (`chunk-p2eb1prj.js`), when a response's headers report overage in use for a
  usage-credits model and the current organization has not consented, with further terms;
- the 429 handler (`chunk-pc3bqzpw.js`), for an error with code `credits_required` and without a
  rate-limit type.

The title is "You've reached your Fable limit" when `fGe()` is false, that is when the latch opened
the dialog, and "Fable 5.1 now uses usage credits" when the flag did.

Without `oauthAccount` in the global config there is no organization (`Aa()` is null), so step 5 reads
only the consent given in the running process and never `fableOverageConsentV2`. Juraj's
`~/.claude.json` had no `oauthAccount` on 2026-10-21, so each new process asked again, whatever token
it used.

A token switch inside a running session does not clear the latch. So after one account hit its weekly
Fable limit, the latch stays set after a switch to another account's token, and the dialog opens before
every Fable request whenever step 5 or step 6 fails: under the cc-token proxy because of step 5, and
otherwise because of step 6 when the cached reason does not count as enabled, although the new account
has Fable usage left. Starting a new Claude Code process clears the latch.

## Native restart: `tengu_fancy_wand` (2.1.323)

The flag controls native `/restart` and its `/update` alias. Both names refer to
one command object (`name:"restart",aliases:["update"]`), whose `isEnabled` is
one function and whose `isHidden` is that function negated. The function returns
true only when both of these hold:

1. The session conditions: standard input and standard output are terminals; the
   platform is Linux or macOS; the process is a standalone Bun executable whose
   `process.execPath` lies under the native installation's `claude/versions`
   directory; the session is not a teammate (the host's `teammateAgentId()` is
   undefined), not a background (`bg`) session, not a remote workspace and not
   connected to a remote session; slash commands are not disabled.
2. The flag condition: an override for `tengu_fancy_wand` (never present in the
   public build, see step 1 of [How a flag read
   resolves](#how-a-flag-read-resolves-21323)), or `isGrowthBookEnabled()` and
   `hasFreshGrowthBookFeatures()` both true and `getAllGrowthBookFeatures()`
   returning `true` for `tengu_fancy_wand`.

`hasFreshGrowthBookFeatures()` is
`this.remoteEvalFeatureValues.size>0&&this.clientTakesOnlyFlags===void 0`: the
process holds a payload that it fetched itself. While it does,
`getAllGrowthBookFeatures()` returns that payload's values, so only a fetched
boolean `true` enables the command. A disk-cache value never does, and neither
does a hand edit of `cachedGrowthBookFeatures`, an environment variable or
`CLAUDE_INTERNAL_FC_OVERRIDES`. With telemetry disabled the command is
unavailable.

The interactive session rebuilds its command list on every refresh event
(`onGrowthBookRefresh` with its `refilterCommands`), so `/restart` appears in a
running session as soon as a payload with the flag `true` is processed, and
disappears while the client is rebuilt after an auth change, because the rebuild
empties the payload map until the next payload arrives.

The update notice uses the same conditions plus `tengu_max_version_config`: it
offers the text of `tengu_fancy_wand_copy.offer` (a non-empty string) or
"/restart to apply" only when the process runs from the native installation, is
not a bridge session, another version is installed, the restart conditions hold,
the payload value is `true` and the installed version is not above the
configured maximum; otherwise it shows "Restart to update".
`tengu_fancy_wand_copy` is an ordinary read, so a disk value works for the text,
but it does not enable the command.

The command's implementation does not check the flag again when it runs. It
refuses on its own when the session is not saved to disk, over Remote Control
("/restart isn't available over Remote Control."), in a background session, when
the transcript path no longer matches the session, while background work runs,
and when the session has restrictions that a restart cannot keep; each refusal
is logged as `tengu_update_refused` with a reason.

The ways a running process gets a payload, and when, are in [Initialization,
timing and refresh](#initialization-timing-and-refresh-21323). In a session
whose GrowthBook client has no auth (the cc-token proxy session with
`ANTHROPIC_BASE_URL` pointing at the proxy), the client skips the first fetch,
so `/restart` becomes available only after the first periodic refresh, 360
minutes after start unless the disk cache holds
`tengu_gb_refresh_interval_minutes`. In the live check the server's answer to
that unauthenticated request had `tengu_fancy_wand` false, so with the real
server the command does not appear in such a session at all.

## Tools behind default-false flags (2.1.296)

Each of these tools is absent whenever its flag reads the default.

| tool | flag | other conditions |
|---|---|---|
| `SendFeedback` | `tengu_juniper_relay` | listed below |
| `EndConversation` | `tengu_umber_kestrel` | entrypoint and model, listed below |
| `Monitor` | `tengu_amber_sentinel` (2.1.296). 2.1.323 does not contain the name; its `isEnabled` holds on Linux and macOS without a flag | on Windows, Git Bash or PowerShell must be available |
| `PushNotification` | `tengu_kairos_push_notifications` | none |

`SendFeedback` (`isEnabled` is `zG()`) needs all of these:

- the `feedbackDrafts` setting is not `off` (unset means `notify`);
- `DISABLE_FEEDBACK_COMMAND` and `DISABLE_BUG_COMMAND` are not true, and
  `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` is unset;
- the policy `allow_product_feedback` allows it. The policy applies only to
  credentials that `K5()` treats as policy-eligible. OAuth credentials with a
  subscription type set to a value other than `team` or `enterprise` are not
  eligible, so the policy never blocks them. An API key, or OAuth credentials
  without a subscription type, are eligible, and for them
  `allow_product_feedback` is denied whenever the session has not fetched a
  policy and has not read one from `~/.claude/policy-limits.json`
  (`onCacheMiss: "deny"`; it is also denied under HIPAA and ZDR). With
  `CLAUDE_CODE_OAUTH_TOKEN`, the subscription type comes from
  `CLAUDE_CODE_SUBSCRIPTION_TYPE`;
- the entrypoint is not a remote, Slack or Teams one, and not `sdk-ts`,
  `sdk-py` or `sdk-cli`, so `claude -p` never has the tool;
- the provider is `firstParty`;
- `CLAUDE_CODE_SEND_FEEDBACK` is not `false`;
- `tengu_juniper_relay` is true.

`EndConversation` needs all of these:

- the main-loop model is Opus 4.8+, Sonnet 5+, Fable 5+ or Mythos 5+;
- `tengu_umber_kestrel` is `true` or an object. An object's `scope` sets a
  regex over entrypoint names; otherwise the regex is `^cli$`;
- the entrypoint matches that regex. With the value `true`, only interactive
  `cli` sessions qualify.

When the tool is offered and tool search is on, the system prompt also gets a
one-line hint section, `endconv_deferred_hint`, added only while the session's
tool list contains `EndConversation`.

The flag is the only way to turn the tool off. Permission settings cannot,
because `Lre()` is true only for `EndConversation`, and every place that
consults it exempts the tool:

- the deny and allow rule lookups (`Go()`, `y4e()`, `lc()`) do not return a rule
  for it, so a `permissions.deny` entry does not remove it. `--disallowedTools`
  adds deny rules to the same lookups, so by the code it does not either
  (not tested);
- the `--tools` launch list never withholds it (`dAt()`);
- calling it never asks for permission.

Checked live on 2.1.296 in an interactive session in tmux, with requests sent
to a local listener and tool search on. A `settings.json` deny list naming
`EndConversation`, `Monitor`, `NotebookEdit` and `Write` removed `Write` from
the loaded tools and `Monitor` and `NotebookEdit` from the deferred list, while
`EndConversation` and its hint section stayed. With `tengu_umber_kestrel`
false in the disk cache, both were gone. A running session also drops the
tool, without a restart, once it rereads the cache.

## Mid-turn attachments: `tengu_chair_sermon`

Traced in both 2.1.220 and 2.1.226. The implementation is unchanged apart
from minified symbol names.

Once absorbed into a running turn, a queued mid-turn command is recorded in the
transcript as an `attachment` of type `queued_command`. Its usual transcript
order after a tool call is:

```text
assistant tool_use
user tool_result
attachment queued_command
```

### When a queued command is absorbed into the running turn

The query does not inspect the queue continuously. It takes one snapshot only
after the model has emitted at least one `tool_use`, every tool result has
finished, and `PostToolBatch` hooks have run. Abort, deferred-tool, hook-stop,
requested-end-turn, dynamic-loop-end, max-turn, and suspended-fold paths all
return or skip the snapshot first.

The snapshot asks for commands through priority `next`, which includes `now`
and `next` but excludes `later`. On the main thread the eligibility filter keeps
entries addressed to the main agent; in a subagent it only keeps targeted task
notifications. Slash-like inputs are excluded unless slash processing was
explicitly skipped. The attachment generator then emits `queued_command` only
for modes `prompt` and `task-notification`; any other selected mode is ignored by
that generator and excluded from the command-removal batch.

Selected entries with UUIDs are marked fold-in-flight while their
`queued_command` attachments are generated. The attachments are appended after
the tool results, and the model is called recursively with the combined history.
Commands that arrive after the snapshot wait for a later opportunity or for the
outer queue drain.

A response without a `tool_use` never reaches this code. Claude Code runs Stop
hooks and completes the turn before checking the queue. A message typed while
final prose is streaming, after the last tool-boundary snapshot, or while Stop
hooks run cannot change that response; it becomes a new top-level user turn.
This is the timing-dependent reason some messages act as immediate steering and
others appear one turn later.

Removal happens after each attachment has already been yielded to the transcript:

- If selected commands do not produce a `queued_command` attachment, they remain
  queued.
- A partial emission logs an error but removes the whole selected batch.
- If the outer abort signal is observed after the yield and before removal, the
  commands remain queued. The attachment may already be in the aborted
  transcript, so the same text can appear again when the command later runs.
- An abort after the removal check does not restore the command.
- `cancel_async_message` cannot remove a UUID while it is fold-in-flight; it
  reports `cancelled:false`. An interrupt with `cancel_queued:true` is the
  separate operation that also cancels fold-in-flight UUIDs.

The attachment converter produces one or more user messages. The normalizer
then decides whether their content stays as user content, is placed inside the
preceding tool result, or is promoted to a message-level system entry. The
chair-sermon flag controls only part of the user/tool-result path.

With `tengu_chair_sermon=false` (the default):

- If the preceding user content ends in a `tool_result`, that result's content
  is a string, and every new attachment block is text, the text is appended to
  the `tool_result.content` string, separated by blank lines.
- Otherwise the attachment blocks remain separate blocks in the same user
  message, or separate user messages when a user carrier does not precede them.

So false does **not** mean "never fold steering into a tool result". On this
non-promoted path, plain-text steering next to an ordinary string-valued tool
result is already folded.

With `tengu_chair_sermon=true`:

- Attachment text not already wrapped as a `<system-reminder>` is wrapped first.
- When the preceding user carrier ends in a `tool_result`, non-`tool_result`
  attachment blocks are offered to that result even when its existing content
  is an array or mixed content. Attachment `tool_result` blocks remain after it.
- A final pass first merges adjacent user messages, then moves any remaining
  top-level `<system-reminder>` text blocks into the last `tool_result` in that
  user message.

The broader merge has deliberate exclusions and lossy cases:

- A tool result containing a `tool_reference` block refuses the relocation.
- For an error tool result, non-text attachment blocks are discarded before
  merging; if the remaining blocks do not contain any text, the original error
  result is retained.
- Text blocks are trimmed and adjacent text is coalesced. Mixed media can
  therefore have different placement from the false path.

### Why this flag often does not affect current steering

Before the chair-sermon branch, the normalizer checks whether the selected
model supports Anthropic's mid-conversation system messages. If support is on
and the attachment conversion is text-only, the attachment is consumed by an
earlier branch and accumulated as `api_system`; execution never reaches the
chair-sermon code for that attachment.

For the normal post-tool case, the outbound order is then:

```text
assistant tool_use
user tool_result
system steering reminder
```

The stable Claude Code harness remains in the request's top-level `system`
field. The later reminder is a separate message-level `role: "system"`; Claude
Code does not splice it into the top-level system prompt.

This promotion is not controlled by GrowthBook. The capability check, called
`Ser` in 2.1.220 and `wDr` in 2.1.226, runs in this order:

1. HIPAA mode disables it.
2. `CLAUDE_CODE_FORCE_MID_CONVERSATION_SYSTEM=1` forces it on otherwise.
3. Per-model metadata feature `mid_conversation_system`, when present, wins.
4. Explicit older Claude model families are denied.
5. Model capability `mid_conv_system`, Mythos 5, or one of the eligible provider
   routes (`firstParty`, Anthropic AWS/Google Cloud, Foundry, or Mantle) enables
   it.

When enabled, Claude Code sends the beta
`mid-conversation-system-2026-04-07`. Sonnet 5 is a special case that retains a
`<system-reminder>` wrapper inside the message-level system content; other
eligible models receive the unwrapped text. Only text-only attachments qualify
for promotion.

If the endpoint rejects the system role or beta, the `midConvFallback` path
normalizes the request again with promotion disabled, returning the reminder to
the user/tool-result representation described above.

### Direct CLIProxyAPI behaviour

CLIProxyAPI 7.2.116 already handles Claude's two kinds of system content
separately on its direct Claude-to-Codex route:

- top-level `system` text becomes a Responses `role: "developer"` message;
- a message-level `role: "system"` reminder becomes a `role: "user"` message at
  the same history position, wrapped in `<system-reminder>`.

For the promoted text-only case, the resulting order is therefore:

```text
assistant function_call
function_call_output
user steering reminder
```

This matches native Codex's output-then-user ordering, although native Codex
uses plain user text rather than Claude's reminder wrapper and explanatory
scaffold.

When mid-conversation-system promotion is unavailable, the fallback
user/tool-result rules matter. With the flag false, all-text input following a
string-valued tool result is already appended to `function_call_output`. With
the flag true, the broader merge and final sweep place more mixed-content
reminders there. The two forms do not produce a separate steering item once the
text has entered the tool result.

CLIProxyAPI's message-level-system helper always adds an outer reminder wrapper.
Sonnet 5's special already-wrapped system content would therefore acquire nested
`<system-reminder>` tags on this route; the helper does not currently detect a
complete existing wrapper.

Controlled Codex checks followed the correction in every tested direct form:
plain user text, the explanatory scaffold, a full reminder wrapper, a
message-level system reminder, and reminder text appended to tool output. This
is not evidence that the representations are equivalent. When promotion is
available, the chair-sermon flag is bypassed and both flag values take the same
path closest to native user-message ordering; leaving it false avoids the
broader tool-output merge only on fallback and mixed-content paths.

## Generated `Tool loaded.` text and cached history

Verified against native Claude Code 2.1.309 and 2.1.316. This decision is not
controlled by GrowthBook. It is separate from the chair-sermon attachment merge.

The 2.1.309 request normalizer adds a `Tool loaded.` text block after a group
containing a `tool_reference` result. The text need not exist in the saved user
conversation: it is generated while preparing the API request.

In 2.1.316, the normalizer computes removal as mid-conversation-system support
AND the absence of the model capability `tool_loaded_text`. On that path it
removes matching text, including text already present in its normalization
input. Otherwise it preserves or adds the block. Thus a client upgrade can
change an early item of an already-sent conversation even with unchanged
retained messages, model, effort and system/tools shape hash.

The relevant 2.1.316 sources are the main normalizer `AT` in module 535
(`L = w && !Wss(r)` and the `oxs` removal branch), model helpers `rne`, `d$` and
`Wss` in module 170, and capability lookup `yS`/`Dfs` in module 48. `Wss` reads
`tool_loaded_text`; the model-catalog lookup and explicit capability override
are used, not a GrowthBook read. `d$` uses HIPAA policy, the force environment
variable, model metadata and `mid_conv_system`, with a true fallback for models
that pass its exclusions. These names are scoped to these releases/modules.

`CLAUDE_CODE_MODEL_CAPABILITIES` supports the explicit model-scoped override
`gpt-6.1-sol=tool_loaded_text`. Its semicolon-separated model rules can coexist
with an unrelated global negative such as `-quizzical_shore`. The extracted
native branch and parser tests confirm that this retains the old generated
text without changing that negative override or other models.

Do not treat that override as an automatic global repair. Enabling it also adds
text to histories already sent without it; changing the mode can cause another
early prefix rewrite. It is a current-request normalization choice, not a
per-message record of how older requests were serialized. Do not change
GrowthBook values to address this specific decision.

CLIProxyAPI commit `4956f2748499f91e79dc3a47a57a8be7caf2609c` preserves the concrete
200-hour resumption investigation and ten extracted-native regression cases at
`docs/investigations/2026-11-01-e51176b4-cache-resumption.md` and
`scripts/check-native-tool-loaded-history.py`. It proves that removal of one
such text block changed source message 5 and deleted upstream item 16. Other
local changes in that pair prevent isolating the cache cost of this deletion
or using the miss to establish a retention limit.

## Task tools: `tengu_rosy_wren`

2.1.323 does not contain `tengu_rosy_wren`; this section describes the releases named in it.

Traced in 2.1.234. Both the flag and its env override are new in that build:
the two strings do not occur in 2.1.232. The flag reader is
`tt("name", default)` in 2.1.234, the same function this file calls `nt` at
2.1.226 under a different minified name.

The flag decides whether `TaskCreate`, `TaskGet`, `TaskList` and `TaskUpdate`
exist at all on Opus 4.8+, Sonnet 5+, Fable 5+ and Mythos 5+. When a payload
and the disk cache both lack the flag, it reads its `false` default, and the
four tools are missing on those models. The env override turns them on
without the flag.

The read site, deminified:

```js
function gW(){ if (V.CLAUDE_CODE_ENABLE_TASKS === false) return false; return true }

function aJ(){
  if (PI() || Hbs()) return true;                     // bg session, or CLI opt-in
  let m = vxr();                                       // canonical main-loop model id
  if (m === undefined || !LLr(m, xuv)) return true;    // below threshold: always on
  if (V.CLAUDE_CODE_ENABLE_TODO_TOOLS === true) return true;
  return tt("tengu_rosy_wren", false) === true;
}

function yte(){ return gW() && aJ() }

xuv = [["opus",[4,8]], ["sonnet",[5]], ["fable",[5]], ["mythos",[5]]];
Voi = [TodoWrite, TaskCreate, TaskGet, TaskUpdate, TaskList];
```

`LLr` parses `claude-<family>-<version>` and returns true when the version is at
or above that family's entry in `xuv`. So the flag is only ever consulted on
Opus 4.8+, Sonnet 5+, Fable 5+ and Mythos 5+. A family absent from `xuv`, such
as Haiku, makes `LLr` false, `aJ` returns true two lines earlier, and the tools
are present by default.

Four things satisfy `aJ()`, only three of them local:

1. `CLAUDE_CODE_ENABLE_TODO_TOOLS` set to `1`/`true`/`yes`/`on` (parsed by `$n`).
2. Naming any of the five tools in `--allowedTools` or `--tools`. Startup runs
   `Tbs(Voi.some(p))` where `p` tests the CLI tool rules, so mentioning one
   enables all four.
3. A background session or job takeover: `PI()` is `As() || r5() !== null`.
4. The flag.

### Two flags, two jobs

`CLAUDE_CODE_ENABLE_TODO_TOOLS` decides whether a checklist tool exists.
`CLAUDE_CODE_ENABLE_TASKS` decides which one, and the two `isEnabled` bodies are
complements on it: the task tools are `gW() && aJ()`, TodoWrite is
`!gW() && aJ()`. You never get both, and `ENABLE_TASKS=false` on its own does
not give either, because `aJ()` is still unsatisfied. Verified by diffing the
`tools` array in the stream-json init event:

| env | tools present |
|---|---|
| both unset | none |
| `ENABLE_TODO_TOOLS=1` | TaskCreate, TaskGet, TaskList, TaskUpdate |
| `ENABLE_TASKS=false` | none |
| `ENABLE_TASKS=false` + `ENABLE_TODO_TOOLS=1` | TodoWrite |
| `ENABLE_TASKS=true` | none |

`CLAUDE_CODE_ENABLE_TASKS` is an off-switch only. `Ve.triBool()` parses `true`,
`false` and `undefined`, but `gW` tests `=== false` alone, so `true` and unset
take the identical branch. An unset `CLAUDE_CODE_ENABLE_TASKS` means "tasks on";
the on-switch is `ENABLE_TODO_TOOLS`, despite the name.

### Why this matters to this tool

The task tools are a persisted store, not TodoWrite's in-memory list. Each task
is a file at `~/.claude/tasks/<listId>/<taskId>.json` carrying `status`,
`owner`, `blocks`, `blockedBy` and `metadata`; creation fires `TaskCreated`
hooks, and a hook exiting 2 deletes the just-written task and throws. The list
id is `CLAUDE_CODE_TASK_LIST_ID`, else the team name, else the session id, so a
team shares one list and `owner` is how work is assigned across it. TodoWrite
does not have ids, dependencies, owners or hooks, replaces the whole list on
each call, and stores `[]` once every item is completed.

## Dangerous-rm prompt timer: `tengu_splendid_horizon`

Traced in 2.1.296 and checked live, and checked again in 2.1.310. Function
names are minified and change between versions, so each one is given with its
version.

The Bash permission check flags an `rm` or `rmdir` with a target that can remove
far more than intended: a shell variable that leaves `/`, `/*` or a top-level
path when it is empty, the output of a command substitution, a relative glob
after `cd`, or a system, home or workspace directory. The decision reason it
returns has `circuitBreaker: "dangerousRemoval"`, and that entry in the table of
circuit breakers has `bypassImmune: true`. So the call asks for permission even
in bypass mode, and an allow rule cannot approve it.

In bypass mode and in auto mode, the prompt gets an auto-deny timer, configured
by this flag, but only when the session can show the dialog itself (`Mpn()` in
2.1.296, `dwn()` in 2.1.310): the context can request a dialog, an SDK dialog
host is not active, prompts are not suppressed (`shouldAvoidPermissionPrompts`),
and `TZt()` (2.1.296) or `nbn()` (2.1.310) is false. In 2.1.310, `nbn()` is true
for an in-process teammate (agent type `teammate`, which only the in-process
runner sets), for a background (async) agent and for remote execution. A tmux
teammate's own prompt is not excluded. Bypass mode calls the timer code
(`zbn()` in 2.1.310) only when the session can show the dialog, and otherwise
leaves an ordinary prompt; auto mode calls it in every case, and it denies the
call at once when the session cannot show the dialog. `q9()` (2.1.296) or
`C7()` (2.1.310) reads the flag with its source and checks each field
separately:

| field | default | where it is read from | effect |
|---|---|---|---|
| `enabled` | true | a fetched payload only; a cache value is ignored. A true `CLAUDE_CODE_DISABLE_DANGEROUS_RM_TIMEOUT` makes it false | false removes the timer. In bypass mode the prompt then waits for an answer, and a tmux teammate sends it to the leader. In auto mode the auto-mode classifier decides the call, because `dangerousRemoval` has `classifierRouted: true` in the table of circuit breakers (2.1.310) |
| `showDialog` | true | any source | false denies the call at once, without a prompt |
| `timeoutMs` | 120000 | any source; a value outside 5000 to 3600000 is replaced by the default | how long the prompt stays open before the call is denied |
| `maxDialogTimeouts` | 3 | any source; an integer from 0 to 100 | after this many prompts in one process have timed out, later flagged removals are denied without a prompt; 0 means unlimited |
| `denyOnHostCard` | true | any source; present in 2.1.309 and 2.1.310, not in 2.1.305 (2.1.306 to 2.1.308 not checked) | read only in bypass mode, while an SDK dialog host is active (`sdkDialogHostActive`, for example an IDE or the desktop app showing the dialog). True makes Claude Code run the PermissionRequest hooks and then deny the call unless a hook decided, so the host gets no dialog: `zbn()` returns a denial because the session cannot show the dialog itself, and `VRe()` returns it as the `refusal` (2.1.310). False leaves the host an ordinary prompt without a timer |

The other fields apply only while `enabled` is true. The count for
`maxDialogTimeouts` goes back to zero whenever someone answers one of these
prompts or cancels its timer.

While the timer runs, the prompt shows a countdown: "Claude Code will
automatically deny this request in 0:14, to avoid blocking progress on an
unattended session". When it reaches zero, the model receives a tool result
saying that a built-in safety check denied the command, not the user, that the
command did not run, and that it must not work around the check. The result
ends with the check's own text, which usually suggests a rewrite such as
`"${VAR:?}"` or a literal path.

Any keyboard or mouse input except wheel scrolling cancels the timer, and so
does opening the transcript view while the prompt is open: both emit
`autoDenyPresence`. The prompt then stays open until someone answers it. The
timer therefore denies the request only if the terminal stays untouched for the
whole countdown.

Without the timer, what happens depends on the caller. Headless `claude -p`
denies the call at once, and the tool result is the check's own text with its
rewrite hint, without the preamble above. A background subagent of an
interactive session is not denied at all: in bypass mode, `_pn()` (2.1.296)
passes the ask on unchanged when `shouldAvoidPermissionPrompts` is false, as it is for
such an agent. The parent session shows the prompt, marked with the agent's
type ("from the general-purpose agent"), without a countdown, and the prompt
stays open until someone answers it.

A tmux teammate is a separate Claude Code process. In live tests on 2.1.310 in
bypass mode, a flagged prompt in a tmux teammate stayed in the teammate's
process, and the rm-check PermissionRequest hook ran there. In default mode the
teammate wrote the prompt into the leader's mailbox instead, and the leader
showed it without the check's reason and without a countdown. The relay to the
leader (`gMe()` in 2.1.310) is skipped for an ask that has an auto-deny
window.

In 2.1.331, bypass mode also enters the timer code when the settings key
`permissions.denyInsteadOfPrompting` is true. For a session that cannot show
the dialog, such as a background subagent, the call is then denied at once with
the check's text. That setting denies every other prompt as well, in every
session.

In auto mode (live on 2.1.310), a background subagent's flagged command got the
denial text above at once, without a prompt in the parent. In a main session
the prompt showed the countdown, and a tmux teammate kept the prompt in its own
process, where the rm-check PermissionRequest hook ran.

To shorten the timer, add the flag to the disk cache as
`"tengu_splendid_horizon": {"timeoutMs": 15000}`. The other fields can be left
out, because each one that is missing gets its default. The entry only takes
effect in processes that read the disk cache (see
[How a flag read resolves](#how-a-flag-read-resolves-21323)), and like any
cache edit it is lost when a process with GrowthBook enabled fetches a payload.

Checked live on 2026-10-10 with 2.1.296 in bypass mode. Each session had its
own `CLAUDE_CONFIG_DIR`, telemetry off with the disk cache readable, and a local
listener that answered with a Bash call to `rm -f $CC_RM_A/$CC_RM_B`, both
variables unset. Interactive sessions ran in tmux. For the subagent row the
listener first answered with an Agent call, and the general-purpose agent it
started made the Bash call:

| session | cache entry | input while the prompt was open | tool result |
|---|---|---|---|
| interactive | `{"timeoutMs": 15000}` | none | denied 15.1 s after the Bash call |
| interactive | none | none | denied 120.1 s after the Bash call |
| interactive | `{"timeoutMs": 15000}` | one Down arrow, 2.5 s after the Bash call | still pending after 142 s; the countdown line disappeared at the keypress and the prompt stayed open |
| `claude -p` | none | the prompt was not shown | denied 0.03 s after the Bash call, with the check's text alone |
| background subagent of an interactive session | none | none | still pending after 167 s; the prompt in the parent did not have a countdown |

In the same setup, `rm -f "$CC_RM_UNSET"/name` ran without a prompt, so a test
needs a target such as `$A/$B`. Auto mode was not tested on 2.1.296.

## Messaging/teams cluster

Recorded here because they share the naming and matter to this tool. Values are
those GrowthBook served on 2026-08-07; they can differ by account and change
over time.

| flag | served value | what it is |
|---|---|---|
| `tengu_amber_flint` | true | Teams killswitch. Read `nt(...,true)`. With teams opted in via `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS` or `--agent-teams`, this being true is what lets `isAgentSwarmsEnabled` return true. Turning it false would disable agent teams even when opted in. |
| `tengu_harbor` | true | Not yet traced to a behaviour. |
| `tengu_harbor_permissions` | true | Not yet traced. |
| `tengu_harbor_prism` | true | Not yet traced. |
| `tengu_cobalt_harbor_notice` | true | Not yet traced. |
| `tengu_cobalt_harbor` | false | Read `nt("tengu_cobalt_harbor",false)`; a remote-control-at-startup source. Not traced further. |
| `tengu_harbor_ledger` | list of official plugins (discord, telegram, fakechat, imessage) | A plugin allowlist, not a boolean. |
| `tengu_flint_harbor` | true | Drives the onboarding-guide generator (`tengu_flint_harbor_prompt` carries its full prompt). Unrelated to messaging despite the name. |

The remaining `*_harbor` / `*_kite` flags (`tengu_slate_harbor_experiment`,
`tengu_quiet_harbor`, `tengu_woven_harbor`, `tengu_silent_harbor`,
`tengu_zinc_harbor`, `tengu_velvet_harbor`, `tengu_fennel_kite`,
`tengu_gypsum_kite`, `tengu_quill_harbor`, `tengu_harbor_willow`) have not been
traced. Add a row when a read site is read, not before.

## New flags in 2.1.226, not traced

These are the flags that appear as `nt(...)` reads in 2.1.226 and not in
2.1.220, minus the cluster above. Each is a real flag with a default, but the
behaviour behind it has not been followed to a read site yet. Listed so the
next pass has a worklist; do not annotate one until its value is followed.

`tengu_amber_quill_moth`, `tengu_basalt_loom`, `tengu_bridge_auth_revive`,
`tengu_bridge_selfheal_heartbeats`, `tengu_ccr_stream_event_flush_ms`,
`tengu_ccr_subagent_skip_on_delta`, `tengu_composed_quail` (default true),
`tengu_gb_refresh_interval_minutes`, `tengu_hazel_quire`,
`tengu_luminous_seal`, `tengu_marbled_teal`, `tengu_mcp_discovery_cache`,
`tengu_mcp_issuer_strict_echo`, `tengu_mcp_protocol_negotiation_claudeai`,
`tengu_mcp_protocol_negotiation_http`, `tengu_mcp_protocol_negotiation_stdio`,
`tengu_quartz_thimble`, `tengu_remote_auto_mode_include_destructive_mcp`,
`tengu_sorrel_trellis`, `tengu_teal_corbel`, `tengu_thrifty_sonic`,
`tengu_umber_lattice`, `tengu_violin_wood` (async bool).

62 further new names in 2.1.226 are event names passed to the telemetry
emitter, not flags read for a value, so they are not listed.
