# Changelog — Curated Thoughts for Docker Agent

All notable changes to this integration. Versions follow SemVer; tags are
`docker-agent-v<version>`.

## 0.5.0 — 2026-12-06

### Added

- Doctor check `config-credentials`: warns when the hooks drop-in (not the
  agent files, which are never read) holds a literal credential. Reporting
  is redacted: it never shows any part of a value (issue #132).

## 0.4.2 — 2026-12-06

- Carrier-only bump: the shared `ct_doctor.py` gained the Hermes
  upgrade-liveness check in harness-specific regions; this port's copy
  carries the empty regions (no behavior change here).

## 0.4.1 — 2026-12-05

- Fixed: `atomic_write` gives every attempt a unique temp name (pid + thread id + counter) instead of a per-PID name — concurrent writers in one process no longer collide on the temp path (the FileNotFoundError that surfaced as the #106 seed-252 Windows window) (#128, #129).
- Fixed: `atomic_write` closes the temp handle before `os.replace` and retries a Windows `PermissionError` (sharing/DELETE_PENDING, e.g. Defender or the indexer holding the just-written temp) up to 5 tries with exponential backoff (20/40/80/160 ms); every other `OSError` raises at once and the temp is removed on final failure (#128).
- Fixed: store lifecycle across the hook — reads of a mutated session's store happen inside the lock (previously unlocked pre-reads), absent/unreadable/invalid stores are distinguished (an unreadable store raises `StoreUnreadable` and is never overwritten; a mid-session invalid store latches OFF with `off_reason=invalid_store`), and write failures are classified skips (`store io failed`, `store_failed`/`store_busy`) instead of silent swallows (#128, #129).

## 0.4.0 — 2026-12-01

- Changed: a flag-form `exit` no longer loops drop-and-re-probe. After one, the hook spawns a single `ct wisdom match --help` check probe: no capable `ct` stores `capable: false`; a capable `ct` without the flags stores `targets: false`; a capable `ct` with the flags records a `targets_failed_at` mark that reads as "no flags" for `TARGETS_FAIL_TTL` = 3600 s, then re-probes (#108).
- Note: a downgrade that lands after the mark keeps the positional form until the mark expires: each positional call to that build exits and charges the breaker, which can reopen every 300 s (about 36 charges in the 3600 s hour). This residual cost is accepted (Q4 of the #108 spec) (#108).
- Removed: `ct_wisdom_live.forget_targets`; `settle_flag_exit(path, None)` replaces it (#108).
- Fixed: path targets are sent untrimmed — the `--path=` value is the computed target, so a leading space on the first folder under the root is no longer stripped. The trim of the raw tool argument remains (Q3 of the #108 spec) (#108).

## 0.3.0 — 2026-11-30

- Changed: `ct_wisdom_live.match_wisdom` reports the match form it actually sent as a third tuple element (`result, class, sent_flag_form`): `True` when the target flags (`--path=`/`--command=`/`--pattern=`) ran, `False` when the positional form ran; a positional-form exit says nothing about the flags (#104).
- Changed: the activity delivery layer consumes the reported sent form instead of a pre-call recompute — a `--path=` match only ran the flags when the root passed the spawn-time safety check, and the report (not a stale memo) drives the target answer's drop-and-re-probe reaction, closing the window between the pre-call check and the spawn (#104).
- Fixed: an activity key is released when `find_ct` fails before delivery (Claude Code parity for the `find_ct` failure path — the implemented scope, owner-confirmed 2026-12-01 (#111); budget, activity_targets, and match failures still keep the key spent), so the fact stays deliverable later in the session (#105).

## 0.2.1 — 2026-11-30

- Fixed: an external embed profile whose `base_url` contains `?` or `#` now WARNs "not usable as written" instead of PASSing — CT appends `/v1/embeddings` to the raw `base_url`, so the appended path would land inside the query or fragment and CT would call the wrong endpoint (#94).
- Changed: the embedding-backend check reads the brain's `embed_profile` first. An external profile CT can load and call (a non-empty `model`; `base_url` absent or an absolute http(s) URL; an inline `api_key` that is the key itself, not a `${VAR}` reference) PASSes naming its model and host, never the key or any `base_url` credential. An external profile CT cannot use WARNs saying so, in fixed text that echoes no profile value (#94).
- Changed: the no-backend WARN hint no longer promises a fastembed fallback (CT's default local profile embeds through Ollama); it points to an external profile with its key in `EMBED_API_KEY`, or to Ollama, and names the brain's config path (#94).
- Changed: `check_embedding(brain_paths=None, env=None)` takes the caller's brain paths as its first parameter (pass `env=` by keyword); `run_checks` hands it the paths it resolved (#94).

## 0.2.0 — 2026-11-29

- Changed: autonomous-work activity calls now use CT's activity mode target flags (`--path=`/`--command=`/`--pattern=`, curated-thoughts#282): path targets are scoped with `--path=` in the project root, command and search targets run from home, on a `ct` whose probe advertises the flags.
- Changed: the hook targets carry the activity root from the same resolve that built the path; a `targets` field joins `capable` and `brief` in `ct.json` with the same sig-bound merge rules, and an exit-class failure of a target-flag call drops it (e.g. after a downgrade at the same path) so the next call re-probes.
- Added: a scoping end-to-end test covers the target-flag argv and the positional fallback.

## 0.1.4 — 2026-11-28

- Changed: Session start now comes from `ct wisdom brief`, falling back to `ct recall` on an older CT or an unconfigured brain.
- Changed: the session-start block is now labelled with provenance, and kind labels are added to session-start, live and activity blocks. Provenance outside CT's vocabulary renders `unlabeled`.
- Security: the sanitizer now strips the `ct-fact:` token and the Hermes frame marker to a joint fixpoint, so a fact can no longer splice a forged ledger id.
- Fixed: a session store read that fails for a moment (on Windows, a concurrent replace or a file scanner) is retried briefly instead of being read as "no session", which let a `curated_recall_context` result reach the model with facts it already had.
- Fixed: a brief capability learned while `ct` was replaced in place is no longer cached under the new binary's signature.
- Internal: shared `ct_wisdom.py` re-synced with Hermes 0.7.3 (memo fix on a path Docker Agent does not use). No behavior change from it here.
- Fixed: when the brief probe answers but `ct wisdom brief` fails to start, `ct.json` is no longer written back, so the next call rediscovers `ct` instead of reusing the binary that failed.
- Fixed: on a session's first prompt, a brief statement the session-start block leaves out (the block stops at the first statement that does not fit) is no longer counted as delivered, so the live match can still deliver it.

## 0.1.3 — 2026-10-17

- Internal: the shared `ct_wisdom_activity.py` no longer carries the Hermes-only
  delivery code (about 540 fewer shipped lines). No behavior change.

## 0.1.2 — 2026-10-17

- Shared `ct_wisdom_activity.py` re-synced with Hermes 0.7.1 (its Hermes-only
  ran check changed). No behavior change for Docker Agent.

## 0.1.1 — 2026-10-17

- Shared-builder update (the byte-identical copy of Hermes's
  `ct_wisdom_activity.py`, hermes 0.7.0). This integration uses only its
  activity builder and block renderer, so the one behavior change here is:
  `python -mpytest` and `python -umpytest` (the module attached to `-m`) now
  send `python pytest`, as `python -m pytest` always did; before, they sent
  `python` alone. The rest is internal: project packages are `stat`ed before
  any directory listing, and the homes inside a project are computed once
  per project root. The `discover_ct` docstring in the shared `ct_wisdom.py`
  no longer claims that a discovery miss is memoized (it never was; no
  behavior change). The Hermes-only hook changes (the query starts after
  Hermes's approval decision, the step is claimed in
  `transform_tool_result`, a broader refusal check, the cold-start budget
  rule, remembering an unusable `ct`, one first-time probe at a time) do
  not run here.

## 0.1.0 — 2026-10-16

First release, for Docker Agent v1.150.0 (`docker agent run`). Spec:
`docs/superpowers/specs/2026-10-16-docker-agent-integration-design.md`.

- **Installer** (`scripts/install.sh`): writes one hooks.d drop-in,
  `~/.config/cagent/hooks.d/50-curated-thoughts.yaml` (honours
  `DOCKER_AGENT_CONFIG_DIR` / `CAGENT_CONFIG_DIR`), with absolute paths,
  `on_error: ignore` and `|| exit 0` on every hook. It never edits agent
  files; it prints the MCP toolset snippet, with an `env:` block that names
  (never copies) the keys the brain's embedder needs. `--uninstall` removes
  the drop-in, `--print-only` writes nothing.
- **Intuitive Wisdom, all three steps:**
  - session start: the bootstrap block, inserted by `before_llm_call` at a
    fixed position with identical bytes on every model call, from the first
    call of every session, helpers included;
  - each user message: matched at `user_prompt_submit`, delivered in the
    turn's first eligible tool result (a turn without a tool call gets
    none). Opt-in `CT_WISDOM_DA_LIVE=prompt` delivers with the message, for
    Anthropic models with `cache_preserving_updates`;
  - autonomous work: one fact per model step on a new file, command or
    search, in that tool's result (the Hermes rules, privacy amendment
    included).
- At most once: a per-session store, a first-call scan of unseen sessions
  (branches, pre-install resumes), a file lock for parallel tool calls,
  write-before-emit, marker-first blocks. Agent CT recalls get "already in
  context" stubs.
- Silent no-op in sandbox, cloud, ACP/editor and API-server modes.
- Verbose mode (`CT_WISDOM_VERBOSE=1`): a warning line per decision and a
  JSONL log in Docker Agent's data dir.
- Doctor check 7 inspects the drop-in.
