#!/usr/bin/env bash
# install.sh — idempotent installer for the Curated Thoughts Hermes plugin.
#
# Part of curated-thoughts-integrations (MIT). POSIX bash, stdlib only,
# no sudo, never destructive: it never overwrites an existing config entry,
# never moves/renames/deletes user files, and only writes inside
# ~/.hermes/plugins/curated-thoughts/ (plus an opt-in config append).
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

install_plugin_files() {
  say "== Plugin files =="
  if [ ! -d "$SCRIPT_SRC" ]; then
    warn "source directory not found: ${SCRIPT_SRC}"
    return 1
  fi
  if [ -d "$DEST_DIR" ]; then
    UPGRADE=1
    say "destination exists: ${DEST_DIR}"
    say "refreshing plugin files (existing extra files are left in place)"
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
  # Merge-copy: overwrites plugin-owned files, never removes anything.
  cp -R "${SCRIPT_SRC}/." "${DEST_DIR}/"
  # Prune build junk that may exist in a source checkout (plugin-owned dir,
  # so pruning here never touches user files).
  find "${DEST_DIR}" \( -name '__pycache__' -o -name '.git' \) -type d \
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
      gsub("^[[:space:]\"\" q \"]+|[[:space:]\"\" q \"]+$", "")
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
