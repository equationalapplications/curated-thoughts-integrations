#!/usr/bin/env bash
# install.sh — idempotent installer for the Curated Thoughts Hermes plugin.
#
# Part of curated-thoughts-integrations (MIT). POSIX bash, stdlib only,
# no sudo: it never overwrites an existing config entry, never
# moves/renames/deletes files outside the plugin dir, and only writes inside
# ~/.hermes/plugins/curated-thoughts/ (plus an opt-in config append). That
# directory is plugin-owned: it mirrors the shipped files, and anything else
# in it is removed.
#
# Environment:
#   CT_INSTALL_EDIT=1     opt-in: create ~/.hermes/config.yaml (if absent) or
#                         append an mcp_servers block (only when the file has
#                         no mcp_servers section). Default: print, don't write.
#   HERMES_CT_SIDECAR     override the sidecar command shown in the printed
#                         MCP block (default: curated-thoughts-mcp).
#   HERMES_CONFIG         override config path (default: $HERMES_HOME/config.yaml).
#   CURATED_BRAIN_DIR / CURATED_BRAIN_DB / CURATED_BRAIN_CONFIG
#                         read (never written) to find the brain config, whose
#                         embed_profile decides which env names the printed
#                         block forwards to the sidecar (env: section).
#   HERMES_HOME           override the Hermes home root (default: ~/.hermes).
#                         Profile-scoped installs use this, e.g.
#                         HERMES_HOME=~/.hermes/profiles/ct-test bash install.sh.
#
# Docs: docs/spec-hermes-plugin-v0.md §6 and install.md.

set -euo pipefail

# CDPATH makes a plain `cd dir` PRINT the directory, which would corrupt
# command substitutions that resolve paths via cd+pwd (T3 delta r4 nit).
unset CDPATH

PLUGIN_NAME="curated-thoughts"
SIDECAR_CMD="${HERMES_CT_SIDECAR:-curated-thoughts-mcp}"
# Honor a pre-set HERMES_HOME (profile-scoped installs) and fall back to
# the default only when it is unset or empty — an unconditional reset here
# once made `HERMES_HOME=... bash install.sh` overwrite the LIVE default
# profile's plugin instead (2026-10-09).
HERMES_HOME="${HERMES_HOME:-${HOME}/.hermes}"
CONFIG_FILE="${HERMES_CONFIG:-${HERMES_HOME}/config.yaml}"

SCRIPT_SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST_DIR="${HERMES_HOME}/plugins/${PLUGIN_NAME}"
# Set to 1 when the destination already exists (an upgrade-shaped install).
UPGRADE=0

say() { printf '%s\n' "$*"; }
warn() { printf 'WARN: %s\n' "$*" >&2; }

# Hermes passes a stdio MCP server only PATH, HOME, USER, LANG, LC_ALL, TERM,
# SHELL, TMPDIR and XDG_* (plus the entry's own env: mapping), so whatever
# else the sidecar needs must be forwarded by name. ct_env.py reads the brain
# config read-only and prints one need per line: "ref<TAB>NAME" (forwarded as
# a "${NAME}" reference; the value is never written) or
# "path<TAB>NAME<TAB>/abs/path" (a brain location; not a secret, and the
# sidecar does not expand ~). Exit 3 means the brain config was unreadable.
SIDECAR_ENV_NEEDS=""
SIDECAR_ENV_STATUS=0
compute_sidecar_env() {
  local py
  py="$(command -v python3 || true)"
  if [ -z "$py" ]; then
    SIDECAR_ENV_STATUS=127
    return 0
  fi
  SIDECAR_ENV_NEEDS="$("$py" -I "${SCRIPT_SRC}/scripts/ct_env.py" sidecar-env 2>/dev/null)" \
    || SIDECAR_ENV_STATUS=$?
  return 0
}

yaml_quote() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  printf '"%s"' "$s"
}

env_block() {
  local kind name value
  if [ -n "$SIDECAR_ENV_NEEDS" ]; then
    say "    # Hermes does not pass its environment to MCP servers: forward what"
    say "    # the sidecar needs. \${NAME} is resolved by Hermes from its own"
    say "    # environment or ~/.hermes/.env; only the name is stored here."
    say "    env:"
    while IFS=$'\t' read -r kind name value; do
      [ -n "$name" ] || continue
      if [ "$kind" = "path" ]; then
        say "      ${name}: $(yaml_quote "$value")"
      else
        say "      ${name}: \"\${${name}}\""
      fi
    done <<<"$SIDECAR_ENV_NEEDS"
  fi
  if [ -z "$SIDECAR_ENV_NEEDS" ] || [ "$SIDECAR_ENV_STATUS" -ne 0 ]; then
    say "    # External embedder (brain embed_profile.type \"external\")? Hermes"
    say "    # does not pass its environment to MCP servers, so forward the key"
    say "    # by name (OPENROUTER_API_KEY for OpenRouter, else OPENAI_API_KEY;"
    say "    # EMBED_API_KEY overrides both). Only reference a variable that is"
    say "    # set: Hermes passes an unset \${NAME} through as literal text."
    say "    # env:"
    say "    #   OPENROUTER_API_KEY: \"\${OPENROUTER_API_KEY}\""
  fi
}

mcp_block() {
  cat <<EOF
mcp_servers:
  ${PLUGIN_NAME}:
    command: ${SIDECAR_CMD}
    args: ["--mcp"]
EOF
  env_block
}

# True if a top-level "mcp_servers:" key exists in the config.
has_mcp_servers_section() {
  [ -f "$CONFIG_FILE" ] && grep -qE '^mcp_servers:' "$CONFIG_FILE"
}

# True if "curated-thoughts:" appears inside the mcp_servers mapping.
# Scope-aware: the key must be indented and within the mcp_servers section
# (section ends at the next non-indented, non-comment top-level key).
has_curated_thoughts_entry() {
  [ -f "$CONFIG_FILE" ] || return 1
  awk '
    /^[[:space:]]*#/ { next }
    /^mcp_servers:/  { insec = 1; next }
    /^[^[:space:]#-]/ { insec = 0 }
    insec && /^[[:space:]]+curated-thoughts:/ { found = 1 }
    END { if (found) exit 0; exit 1 }
  ' "$CONFIG_FILE"
}

# True if the config looks unsafe for a blind append (multi-document YAML,
# tabs, or block anchors/scalars that an appended top-level key could break).
config_is_appendable() {
  [ -f "$CONFIG_FILE" ] || return 0
  if grep -qE '^(---|\.\.\.)' "$CONFIG_FILE"; then
    return 1
  fi
  if grep -qP '\t' "$CONFIG_FILE" 2>/dev/null; then
    return 1
  fi
  return 0
}

# The shipped set is a newline-delimited list of source-relative paths, held in
# SHIPPED with a leading and trailing newline. Set choice: bash-native `case`
# membership (no associative arrays, mapfile, comm -z or python), so it runs on
# bash 3.2 with GNU or BSD userland. A name containing a newline cannot be
# listed, so it is never treated as shipped.
SHIPPED=$'\n'

add_shipped() {
  case "$1" in
    *$'\n'* | files.manifest) return 0 ;;
  esac
  # The closed cache list of tools/ct_ci_package.py, plus .git.
  case "/$1" in
    */__pycache__/* | */.ruff_cache/* | */.pytest_cache/* | */.mypy_cache/*) return 0 ;;
    *.pyc | *.pyo | */.git | */.git/*) return 0 ;;
  esac
  SHIPPED+="$1"$'\n'
}

# git leg: only when the enclosing repo actually TRACKS this plugin (any outer
# repo would otherwise yield an empty list). Returns 1 to request the walk.
shipped_from_git() {
  local list p
  git -C "$SCRIPT_SRC" ls-files --error-unmatch plugin.yaml >/dev/null 2>&1 || return 1
  list="$(mktemp)" || return 1
  if ! git -C "$SCRIPT_SRC" ls-files -z >"$list" 2>/dev/null; then
    rm -f "$list"
    return 1
  fi
  while IFS= read -r -d '' p; do
    # The index also lists files deleted from the working tree.
    if [ -f "${SCRIPT_SRC}/${p}" ]; then
      add_shipped "$p"
    fi
  done <"$list"
  rm -f "$list"
}

shipped_from_walk() {
  local p
  while IFS= read -r -d '' p; do
    add_shipped "${p#"${SCRIPT_SRC}/"}"
  done < <(find "$SCRIPT_SRC" -type f -print0)
}

# Remove everything under DEST_DIR that is not shipped. find does not follow
# symlinks, and files.manifest is left for write_manifest to replace.
prune_unshipped() {
  local p rel
  case "$SHIPPED" in
    *$'\n'plugin.yaml$'\n'*) ;;
    *)
      warn "could not determine the shipped files; prune skipped"
      return 0
      ;;
  esac
  while IFS= read -r -d '' p; do
    rel="${p#"${DEST_DIR}/"}"
    [ "$rel" = "files.manifest" ] && continue
    case "$SHIPPED" in
      *$'\n'"$rel"$'\n'*) continue ;;
    esac
    say "removing (not shipped): ${rel}"
    rm -f "$p"
  done < <(find "$DEST_DIR" \( -type f -o -type l \) -print0)
  find "$DEST_DIR" -mindepth 1 -depth -type d -exec rmdir {} \; 2>/dev/null || true
}

# Record the shipped files that are on disk (read by ct_doctor install-drift).
write_manifest() {
  case "$SHIPPED" in
    *$'\n'plugin.yaml$'\n'*) ;;
    *)
      # T4 Fable delta r1 MINOR 1 (belt for the prune-skip guard): a set the
      # installer cannot vouch for must never be recorded as a manifest —
      # the doctor would flag every installed file as "extra" and the
      # re-install hint would reproduce the same state. On an upgrade an
      # existing manifest is deliberately left as-is (delta r2 MINOR 4).
      warn "shipped set unverified (no plugin.yaml) — no manifest written (an existing manifest is left unchanged)"
      return 0 ;;
  esac
  local version tmp rel
  version="$(awk -F': *' '/^version:/{print $2; exit}' "${DEST_DIR}/plugin.yaml" 2>/dev/null |
    sed 's/[#].*$//' | tr -d "\"' \r")" || version=""
  tmp="$(mktemp "${DEST_DIR}/.files.manifest.XXXXXX")"
  {
    printf '# cti-shipped-manifest%s\n' "${version:+ $version}"
    printf '%s' "$SHIPPED" | LC_ALL=C sort | while IFS= read -r rel; do
      if [ -n "$rel" ] && [ -f "${DEST_DIR}/${rel}" ]; then
        printf '%s\n' "$rel"
      fi
    done
  } >"$tmp"
  chmod 644 "$tmp"
  mv -f "$tmp" "${DEST_DIR}/files.manifest"
}

# Logical-path overlap check: walk up to the nearest EXISTING ancestor (a
# fresh HERMES_HOME has no plugins/ yet) and re-append the missing segments
# (T3 delta r1 MINOR 2), compare against the FULL destination path (parent +
# basename — a source elsewhere under plugins/ is valid, T3 delta r1 MINOR 1),
# refuse on literal '.'/'..' segments that were never normalised (they would
# dodge the prefix match, T3 delta r2 MINOR 3), and refuse when either side
# contains the other. Takes the resolved source path as $1. Used when
# DEST_DIR does not exist yet AND — T4 Fable r1 MINOR 1 — when DEST_DIR is a
# symlink about to be replaced: the resolved-target check sees the link's
# TARGET, not the logical path the new directory will occupy, so the logical
# path needs its own containment check before the link is destroyed.
dest_virtual_overlap_check() {
  local __src_real="$1" __dest_parent_real="" __rest="" __probe __p __next __scan __seg __dest_virtual
  __probe="$(dirname "$DEST_DIR")"
  # Stop when dirname stops changing (relative paths converge to '.') so
  # the walk can never spin (T3 delta r2 item 4); the failure branch at the
  # end refuses rather than silently skipping the guard.
  while :; do
    if __p="$(cd "$__probe" 2>/dev/null && pwd -P)"; then
      __dest_parent_real="$__p"
      break
    fi
    # ${var##*/} instead of basename: the no-git PATH (case 10) does not
    # carry basename, and set -e would abort the installer on it.
    __rest="/${__probe##*/}$__rest"
    __next="$(dirname "$__probe")"
    [ "$__next" = "$__probe" ] && break
    __probe="$__next"
  done
  if [ -z "$__dest_parent_real" ]; then
    warn "cannot resolve any existing ancestor of ${DEST_DIR} — cannot verify source/destination overlap; refusing to install"
    return 1
  fi
  if [ -n "$__rest" ]; then
    # Missing segments keep literal '.'/'..' that were never normalised —
    # __dest_virtual would then fail to prefix-match the real path and the
    # guard would be bypassed (T3 delta r2 MINOR 3). Refuse instead.
    __scan="${__rest#/}"
    while [ -n "$__scan" ]; do
      case "$__scan" in
        */*) __seg="${__scan%%/*}"; __scan="${__scan#*/}" ;;
        *) __seg="$__scan"; __scan="" ;;
      esac
      case "$__seg" in
        "."|"..")
          warn "destination contains '$__seg' inside a non-existent path segment (${DEST_DIR}) — refusing to install"
          return 1 ;;
      esac
    done
  fi
  # __dest_parent_real is guaranteed non-empty here (the walk refuses when
  # nothing resolves), so the containment checks run unconditionally.
  __dest_virtual="$__dest_parent_real$__rest/${DEST_DIR##*/}"
  case "$__src_real/" in
    "$__dest_virtual"/*)
      warn "source (${__src_real}) is inside the destination (${__dest_virtual}) — refusing to install"
      return 1 ;;
  esac
  case "$__dest_virtual/" in
    "$__src_real"/*)
      warn "destination (${__dest_virtual}) is inside the source (${__src_real}) — refusing to install"
      return 1 ;;
  esac
  return 0
}

install_plugin_files() {
  say "== Plugin files =="
  if [ ! -d "$SCRIPT_SRC" ]; then
    warn "source directory not found: ${SCRIPT_SRC}"
    return 1
  fi
  # T4 Fable delta r1 MINOR 1 (placed BELOW the directory check per delta r2
  # MINOR 5, so "source directory not found" still wins): a source whose
  # plugin.yaml is missing — or not a regular file, e.g. a symlink (delta r2
  # MINOR 4; find -type f in the walk would silently drop it, breaking both
  # the shipped set and the manifest) — is not a valid plugin source.
  # Installing it would leave a broken plugin (no plugin.yaml on a fresh
  # install, a stale one on upgrade) and no honest manifest. Refuse before
  # touching anything.
  if [ ! -f "$SCRIPT_SRC/plugin.yaml" ] || [ -L "$SCRIPT_SRC/plugin.yaml" ]; then
    warn "source has no regular plugin.yaml (missing or not a regular file): ${SCRIPT_SRC} — refusing to install"
    return 1
  fi
  # Overlap guard: resolve both paths and refuse to run when either contains
  # the other — e.g. the plugin dir is a symlink into the source checkout, or
  # a checkout lives inside the destination. Copying/pruning in that shape
  # would delete the source or install nothing (T1.5 review r1, MINOR 1).
  # T4 delta r2 nit: these stay local to the function like the helper's own
  # variables.
  local __src_real __dest_real
  __src_real="$(cd "$SCRIPT_SRC" && pwd -P)" || {
    warn "cannot resolve source directory: ${SCRIPT_SRC}"
    return 1
  }
  if [ -d "$DEST_DIR" ]; then
    __dest_real="$(cd "$DEST_DIR" && pwd -P)" || __dest_real=""
    if [ -z "$__dest_real" ]; then
      warn "destination exists but cannot be resolved: ${DEST_DIR}"
      return 1
    fi
    case "$__src_real/" in
      "$__dest_real"/*)
        warn "source (${__src_real}) is inside the destination (${__dest_real}) — refusing to install"
        return 1 ;;
    esac
    case "$__dest_real/" in
      "$__src_real"/*)
        warn "destination (${__dest_real}) is inside the source (${__src_real}) — refusing to install"
        return 1 ;;
    esac
    # T4 Fable r1 MINOR 1: a symlinked DEST_DIR resolved to its TARGET above,
    # but it is replaced by a real directory at the LOGICAL path below, and
    # that path can sit inside the source even when the target does not (the
    # copy would then copy the source into itself and abort under set -e —
    # after the link was already destroyed). Check the logical path too,
    # BEFORE the link is removed.
    if [ -L "$DEST_DIR" ]; then
      dest_virtual_overlap_check "$__src_real" || return 1
    fi
  else
    # First install: DEST_DIR does not exist yet — guard via its parent so a
    # checkout-inside-source layout (e.g. HERMES_HOME=./.hermes) is refused
    # before mkdir/copy, not half-way through them (T3 review r1 MINOR 2).
    dest_virtual_overlap_check "$__src_real" || return 1
  fi
  # A symlinked destination would aim the prune at someone else's directory.
  if [ -L "$DEST_DIR" ]; then
    warn "replacing symlinked directory with a real one: ${DEST_DIR}"
    warn "(the symlink target and its contents are left untouched)"
    rm -f "$DEST_DIR"
  fi
  if [ -d "$DEST_DIR" ]; then
    UPGRADE=1
    say "destination exists: ${DEST_DIR}"
    say "refreshing plugin files (files that are not shipped are removed)"
  else
    say "creating: ${DEST_DIR}"
    mkdir -p "$DEST_DIR"
  fi
  # A symlinked hooks/ would let both the merge-copy and the prune below
  # reach outside DEST_DIR. Unlink it first (removes the link only, never
  # the target's contents) so the real plugin-owned directory lands here.
  if [ -L "${DEST_DIR}/hooks" ]; then
    warn "replacing symlinked directory with a real one: ${DEST_DIR}/hooks"
    warn "(the symlink target and its contents are left untouched)"
    rm -f "${DEST_DIR}/hooks"
  fi
  # cp -R follows a destination symlink whose name matches a shipped entry
  # and writes through it, and the prune afterwards would only report what
  # the copy already overwrote — so every link is unlinked here, BEFORE the
  # copy, and each unlink is announced (T1.5 review r1, MINOR 2).
  find "$DEST_DIR" -type l -print0 | while IFS= read -r -d '' __l; do
    say "removing symlink (replaced by the shipped entry): ${__l#"$DEST_DIR"/}"
    rm -f "$__l"
  done
  # Merge-copy: overwrites plugin-owned files; the mirror prune follows.
  cp -R "${SCRIPT_SRC}/." "${DEST_DIR}/"
  # Prune build junk and dev caches that may exist in a source checkout
  # (plugin-owned dir, so pruning here never touches user files). Dev caches
  # are removed silently: the cache filter already excludes them from the
  # shipped set, so announcing each as "not shipped" is pure noise
  # (T3 review r1 nit).
  find "${DEST_DIR}" \( -name '__pycache__' -o -name '.git' \
    -o -name '.ruff_cache' -o -name '.pytest_cache' -o -name '.mypy_cache' \) -type d \
    -prune -exec rm -rf {} + 2>/dev/null
  # Prune Claude Code-era manifests left by pre-0.2 installs. Hermes never
  # read them (the native shape is plugin.yaml + register(ctx)), and a stale
  # copy at the destination masks the real manifest. The dir is
  # plugin-owned, so pruning here never touches user files.
  rm -f "${DEST_DIR}/plugin.json"
  # hooks/ is guaranteed a real directory here (any symlink was unlinked
  # above), so this prune cannot escape DEST_DIR.
  if [ -d "${DEST_DIR}/hooks" ] && [ ! -L "${DEST_DIR}/hooks" ]; then
    rm -f "${DEST_DIR}/hooks/hooks.json"
    rmdir "${DEST_DIR}/hooks" 2>/dev/null || true
  fi
  say "copied plugin contents from: ${SCRIPT_SRC}"
  SHIPPED=$'\n'
  if shipped_from_git; then
    case "$SHIPPED" in
      *$'\n'plugin.yaml$'\n'*) ;;
      *)
        # T4 Fable r1 MINOR 2, reworded per T3 resume MINOR 2 (defence in
        # depth): the regular-file refusal above already covers a deleted
        # working-tree plugin.yaml, and the git leg only adds files that
        # pass -f — so this branch is reachable only through a BROKEN or
        # FAKED git listing (test 11 "empty" stubs exactly that). Recording
        # a partial/empty set as a manifest would make the doctor flag
        # every installed file as "extra", and re-running the installer
        # would reproduce the same state. Fall back to the walk, same as a
        # failing git leg.
        say "note: git file list did not include plugin.yaml; walking the source tree"
        SHIPPED=$'\n'
        shipped_from_walk
        ;;
    esac
  else
    say "note: no git file list for this source; walking the source tree"
    SHIPPED=$'\n'
    shipped_from_walk
  fi
  prune_unshipped
  write_manifest
}

check_mcp_registration() {
  say ""
  say "== MCP registration (${CONFIG_FILE}) =="
  if has_mcp_servers_section; then
    if has_curated_thoughts_entry; then
      say "OK: mcp_servers.${PLUGIN_NAME} already present — nothing changed."
      if [ -n "$SIDECAR_ENV_NEEDS" ]; then
        say "This brain needs these forwarded to the sidecar (names only):"
        env_block
        say "Make sure the existing entry carries them; ct_doctor.py check"
        say "reports any that are missing (check: sidecar-env)."
      fi
      return 0
    fi
    say "An 'mcp_servers:' section exists but has no '${PLUGIN_NAME}' key."
    say "Insert the following block INSIDE that section (indent one level):"
    say ""
    mcp_block | sed 's/^/    /'
    say ""
    say "Automatic insertion was skipped to avoid reformatting your config."
    return 0
  fi
  say "No 'mcp_servers:' section found. Add the following to ${CONFIG_FILE}:"
  say ""
  mcp_block
  say ""
  if [ "${CT_INSTALL_EDIT:-0}" = "1" ]; then
    if config_is_appendable; then
      if [ ! -f "$CONFIG_FILE" ]; then
        mkdir -p "$(dirname "$CONFIG_FILE")"
        mcp_block >"$CONFIG_FILE"
        say "CT_INSTALL_EDIT=1: created ${CONFIG_FILE} with the block above."
      else
        say "CT_INSTALL_EDIT=1: appending block to ${CONFIG_FILE}"
        {
          printf '\n'
          mcp_block
        } >>"$CONFIG_FILE"
        say "appended."
      fi
    else
      warn "${CONFIG_FILE} has a non-simple structure (multi-document YAML or tabs);"
      warn "please add the block above manually. Nothing was written."
    fi
  else
    say "Re-run with CT_INSTALL_EDIT=1 to append this block automatically"
    say "(only when the file has no mcp_servers section; your file is never"
    say "overwritten or reformatted)."
  fi
  return 0
}

# True if the plugin is listed under plugins.enabled specifically.
# Scope-aware: a bare list-item scan would also match an entry under
# plugins.disabled and report a disabled plugin as enabled.
has_plugin_enabled() {
  [ -f "$CONFIG_FILE" ] || return 1
  awk -v name="$PLUGIN_NAME" '
    /^[[:space:]]*#/ { next }
    /^plugins:/      { inplugins = 1; inenabled = 0; next }
    /^[^[:space:]#-]/ { inplugins = 0; inenabled = 0 }
    inplugins && /^[[:space:]]+enabled:[[:space:]]*$/ { inenabled = 1; next }
    # any other key at the same level (disabled:, hook_callback_timeout:, ...)
    # closes the enabled list
    inplugins && /^[[:space:]]+[A-Za-z_][A-Za-z0-9_-]*:/ { inenabled = 0; next }
    inenabled && $0 ~ ("^[[:space:]]+-[[:space:]]+" name "[[:space:]]*$") { found = 1 }
    END { if (found) exit 0; exit 1 }
  ' "$CONFIG_FILE"
}

check_plugin_enablement() {
  say ""
  say "== Plugin enablement =="
  if ! grep -qE '^plugins:' "$CONFIG_FILE" 2>/dev/null; then
    say "No 'plugins:' section found. Add to ${CONFIG_FILE}:"
    say ""
    say "plugins:"
    say "  enabled:"
    say "    - ${PLUGIN_NAME}"
    say ""
    say "Without this the MCP tools still work, but the plugin's skills and"
    say "session-start hook stay dormant."
    return 0
  fi
  if has_plugin_enabled; then
    say "OK: '${PLUGIN_NAME}' is listed under plugins.enabled — nothing changed."
  else
    say "A 'plugins:' section exists but does not list '${PLUGIN_NAME}'."
    say "Add it under plugins.enabled:"
    say ""
    say "    - ${PLUGIN_NAME}"
    say ""
    say "Automatic insertion was skipped to avoid reformatting your config."
  fi
}

# Print the frontmatter name: of a SKILL.md, or nothing. Frontmatter counts
# only when line 1 is exactly "---", and ends at the next "---".
skill_frontmatter_name() {
  awk -v q="'" '
    NR == 1 { sub(/\r$/, ""); if ($0 != "---") exit; next }
    { line = $0; sub(/\r$/, "", line); if (line == "---") exit }
    /^name:/ {
      sub(/^name:/, "")
      # A trailing YAML comment is not part of the name (T4 3-3 review
      # cycle 1, MINOR 5): `name: x # mine` must match `x`, and a name
      # that becomes empty after the strip still falls back below.
      sub(/[[:space:]]+#.*$/, "")
      gsub("^[[:space:]\"" q "]+|[[:space:]\"" q "]+$", "")
      print
      exit
    }
  ' "$1" 2>/dev/null || true
}

check_skill_collisions() {
  say ""
  say "== Skill collision check =="
  local found=0 path file name
  local shipped="$PLUGIN_NAME" reported=$'\n'
  # Pass 2 resolves real paths for the DEST_DIR exclusion; keep them
  # function-local like the rest (T4 3-3 review cycle 1, MINOR 5).
  local dest_real path_real
  # Pass 1: top-level paths named after the plugin.
  for path in "${HERMES_HOME}/skills/${PLUGIN_NAME}" "${HERMES_HOME}/skills/${PLUGIN_NAME}"-*; do
    if [ -e "$path" ]; then
      found=1
      reported+="${path}"$'\n'
      say "COLLISION (pre-existing, untouched): ${path}"
    fi
  done
  # Pass 2: skills at any depth whose name matches a shipped one.
  for file in "${SCRIPT_SRC}"/skills/*/SKILL.md; do
    name="$(skill_frontmatter_name "$file")"
    if [ -n "$name" ]; then
      shipped+=$'\n'"$name"
    fi
  done
  if [ -d "${HERMES_HOME}/skills" ]; then
    dest_real="$(readlink -f -- "${DEST_DIR}" 2>/dev/null || printf '%s' "${DEST_DIR}")"
    while IFS= read -r -d '' file; do
      path="${file%/SKILL.md}"
      # Exclude the destination by resolved path: a symlinked alias of
      # DEST_DIR under skills/ must not read as a self-collision
      # (CodeRabbit review r2). The original path is kept for reporting.
      path_real="$(readlink -f -- "$path" 2>/dev/null || printf '%s' "$path")"
      case "$path_real" in
        "$dest_real" | "$dest_real"/*) continue ;;
      esac
      case "$reported" in
        *$'\n'"$path"$'\n'*) continue ;;
      esac
      name="$(skill_frontmatter_name "$file")"
      name="${name:-${path##*/}}"
      if grep -qxF -- "$name" <<<"$shipped"; then
        found=1
        reported+="${path}"$'\n'
        say "COLLISION (pre-existing, untouched): ${path}"
        if [ "$name" != "${path##*/}" ]; then
          say "  (declared frontmatter name: ${name})"
        fi
      fi
    done < <(find -L "${HERMES_HOME}/skills" -name SKILL.md -type f -print0 2>/dev/null)
  fi
  if [ "$found" -eq 0 ]; then
    say "no pre-existing skills under ${HERMES_HOME}/skills collide — nothing to warn about."
  else
    warn "the plugin ships its own copies of these skills."
    warn "Remove the loose copies manually (or rename the local skill's"
    warn "frontmatter 'name:' — renaming only the directory does not resolve"
    warn "a declared-name collision). If you keep them, this installer will"
    warn "never move, rename, or delete user files."
  fi
}

main() {
  say "curated-thoughts plugin installer (idempotent, no sudo)"
  say ""
  install_plugin_files
  compute_sidecar_env
  check_mcp_registration
  check_plugin_enablement
  check_skill_collisions
  say ""
  say "== Done =="
  say "Next step — verify the install:"
  say "  python3 ~/.hermes/plugins/${PLUGIN_NAME}/scripts/ct_doctor.py check"
  if [ "$UPGRADE" -eq 1 ]; then
    say ""
    say "UPGRADE: copied files do not go live until the running Hermes"
    say "reloads them. Finish the upgrade:"
    say "  hermes plugins disable ${PLUGIN_NAME} && hermes plugins enable ${PLUGIN_NAME}"
    say "(the enable step reloads the running gateway), or restart the gateway:"
    say "  hermes gateway restart"
    say "Then verify - the registry-liveness check must PASS:"
    say "  python3 ${DEST_DIR}/scripts/ct_doctor.py check"
  fi
  say ""
  say "Importing a brain from another machine? Point CURATED_BRAIN_DIR at it"
  say "and re-run the doctor — the import pre-flight check reports whether the"
  say "graph's provenance survived the trip before an agent relies on it."
}

main "$@"
