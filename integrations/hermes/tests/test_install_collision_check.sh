#!/usr/bin/env bash
# Issue #133: install.sh's skill collision check finds shadowing skills at any
# depth under $HERMES_HOME/skills (frontmatter name:, else directory basename),
# warns once per path, and never modifies user files.
#
# install.sh calls main unconditionally, so it cannot be sourced: every case
# runs the full installer and asserts on its collision section.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
INSTALL="${ROOT}/integrations/hermes/scripts/install.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fail=0
ok()  { echo "PASS: $*"; }
bad() { echo "FAIL: $*"; fail=1; }
# The caller's environment must not redirect or opt in to any installer write.
unset CT_INSTALL_EDIT HERMES_CONFIG CURATED_BRAIN_DIR CURATED_BRAIN_DB CURATED_BRAIN_CONFIG

# skill <dir> [frontmatter name]; without a name the SKILL.md has no frontmatter.
skill() {
  mkdir -p "$1"
  if [ "$#" -gt 1 ]; then
    printf -- '---\nname: %s\ndescription: fixture\n---\nbody\n' "$2" > "$1/SKILL.md"
  else
    printf '# local notes\nbody\n' > "$1/SKILL.md"
  fi
}

# run <label>: run the installer against $TMP/<label>; leaves the collision
# section in $TMP/<label>.col. A missing section fails, so that the "nothing
# reported" assertions cannot pass vacuously.
run() {
  HOME="$TMP" HERMES_HOME="$TMP/$1" bash "$INSTALL" > "$TMP/$1.txt" 2>&1 \
    || bad "$1: installer exited non-zero"
  sed -n '/^== Skill collision check ==$/,/^== Done ==$/p' "$TMP/$1.txt" > "$TMP/$1.col"
  [ -s "$TMP/$1.col" ] || bad "$1: no collision section in installer output"
}

# once <label> <skill dir> <description>: exactly one line of the collision
# section names the dir (or its SKILL.md). Longer sibling or child paths do
# not count.
once() {
  local n
  n="$(grep -cE -- "$2(/SKILL\.md)?([^A-Za-z0-9_./-]|\$)" "$TMP/$1.col")"
  [ "$n" -eq 1 ] && ok "$3" || bad "$3 (expected 1 warning line, got $n: $2)"
}

# 1. Nested category skills declaring a shipped name.
S="$TMP/nested/skills"
skill "$S/curated-thoughts/my-category/curated-thoughts-areas" curated-thoughts-areas
# Basename differs, quoted value: only reading the frontmatter finds this one.
skill "$S/devops/renamed-skill" '"curated-thoughts-ops"'
run nested
once nested "$S/curated-thoughts/my-category/curated-thoughts-areas" \
  "1: nested skill with shipped name warns once with its path"
once nested "$S/devops/renamed-skill" \
  "1b: nested skill with differing basename and quoted shipped name warns once"

# 2. Top-level colliding dir with a SKILL.md: one warning, not one per pass.
S="$TMP/top/skills"
skill "$S/curated-thoughts-areas" curated-thoughts-areas
run top
once top "$S/curated-thoughts-areas" "2: top-level colliding dir warns exactly once"

# 3. No name: line, so the directory basename is the name.
S="$TMP/noname/skills"
skill "$S/curated-thoughts-ops"
skill "$S/devops/curated-thoughts-usage"
run noname
once noname "$S/curated-thoughts-ops" "3: top-level dir without name: warns once"
once noname "$S/devops/curated-thoughts-usage" \
  "3b: nested dir without name: falls back to basename and warns once"

# 4. Distinct names are not collisions.
S="$TMP/benign/skills"
skill "$S/my-notes" my-notes
skill "$S/devops/my-other-notes"
run benign
if grep -qE 'COLLISION|my-notes|my-other-notes' "$TMP/benign.col"; then
  bad "4: benign skills reported as collisions"
else
  ok "4: benign skills emit no collision"
fi

# 5. A prior install does not collide with itself. The installer writes only
# under $HERMES_HOME/plugins/curated-thoughts (its skills/ included).
DEST="$TMP/twice/plugins/curated-thoughts"
run twice
[ -f "$DEST/skills/curated-thoughts-areas/SKILL.md" ] \
  && ok "5: first run installed shipped skills under DEST_DIR" \
  || bad "5: shipped skills not found under DEST_DIR"
run twice
grep -qF -- "destination exists: $DEST" "$TMP/twice.txt" \
  && ok "5: second run is an upgrade" || bad "5: second run is not an upgrade"
if grep -qE "COLLISION|$DEST" "$TMP/twice.col"; then
  bad "5: second run flags the installer's own files"
else
  ok "5: second run does not self-collide"
fi

# 6. Never modify: every file under HERMES_HOME is byte-identical across a run
# that has collisions to report. Install first so that the plugin files already
# exist when the "before" manifest is taken.
H="$TMP/keep"
run keep
skill "$H/skills/curated-thoughts" curated-thoughts
skill "$H/skills/curated-thoughts-areas" curated-thoughts-areas
skill "$H/skills/devops/renamed-skill" curated-thoughts-ops
skill "$H/skills/devops/curated-thoughts-usage"
skill "$H/skills/my-notes" my-notes
printf 'MANIFESTMARKER\n' > "$H/skills/curated-thoughts-areas/extra.txt"
manifest() { find "$H" -type f -exec sha256sum {} + | LC_ALL=C sort -k 2; }
manifest > "$TMP/before.sha"
run keep
manifest > "$TMP/after.sha"
[ -s "$TMP/before.sha" ] && cmp -s "$TMP/before.sha" "$TMP/after.sha" \
  && ok "6: HERMES_HOME byte-identical before and after the check" \
  || bad "6: files under HERMES_HOME changed"

# 7. A symlinked alias of the destination under skills/ does not read as a
# self-collision: exclusion compares resolved paths (CodeRabbit review r2).
H="$TMP/alias"
run alias
# Scenario 7 (CodeRabbit review r3): the alias parent must exist and the
# link creation must succeed, or this scenario silently tests nothing.
mkdir -p "$H/skills"
ln -s "$H/plugins/curated-thoughts/skills" "$H/skills/plugin-link" \
  || bad "7: alias symlink creation failed; scenario not exercised"
run alias
if grep -qE 'COLLISION|plugin-link' "$TMP/alias.col"; then
  bad "7: symlinked destination alias flagged as a collision"
else
  ok "7: symlinked destination alias does not self-collide"
fi

# 8. The warning names the declared frontmatter name when it differs from
# the directory basename, plus a rename hint (CodeRabbit review r2).
S="$TMP/declared/skills"
skill "$S/devops/renamed-skill" curated-thoughts-ops
run declared
once declared "$S/devops/renamed-skill" \
  "8: declared-name collision warns once"
grep -qF -- "(declared frontmatter name: curated-thoughts-ops)" "$TMP/declared.col" \
  && ok "8b: warning names the declared frontmatter name" \
  || bad "8b: declared frontmatter name missing from the warning"
grep -qi "rename" "$TMP/declared.col" \
  && ok "8c: warning suggests renaming the frontmatter name" \
  || bad "8c: rename hint missing from the warning"

# 9. A trailing YAML comment on the frontmatter name is not part of the
# name (T4 3-3 review cycle 1, MINOR 5): `name: x # mine` still collides
# with the shipped `x`, and the basename fallback is not needed.
S="$TMP/comment/skills"
skill "$S/devops/renamed-skill2" 'curated-thoughts-ops # mine'
run comment
once comment "$S/devops/renamed-skill2" \
  "9: frontmatter name with trailing comment still collides"

# 10. Single-quoted frontmatter names still strip (T4 3-3 cycle 2, MAJOR 1:
# a broken gsub concat ate the awk q variable and left quotes in the name).
S="$TMP/singlequote/skills"
skill "$S/devops/single-quoted" "'curated-thoughts-ops'"
run singlequote
once singlequote "$S/devops/single-quoted" \
  "10: single-quoted frontmatter name still collides"

# 10c. Quoted name in a CRLF SKILL.md: the whole trailing run (quote + CR)
# must strip (T4 3-3 cycle 3, MAJOR 1: a dropped `+` in the trim class
# left one residue char and silently missed the collision).
S="$TMP/crlf/skills"
mkdir -p "$S/devops/crlf-quoted"
printf -- '---\r\nname: "curated-thoughts-ops"\r\ndescription: d\r\n---\r\nbody\r\n' > "$S/devops/crlf-quoted/SKILL.md"
run crlf
once crlf "$S/devops/crlf-quoted" \
  "10c: quoted name in a CRLF SKILL.md still collides"

# 10b. A name merely ending in the letter q is not truncated into a shipped
# name (regression guard for the same broken concat: the class ate a
# trailing `q`, so `curated-thoughts-opsq` falsely collided).
S="$TMP/qtail/skills"
skill "$S/devops/qtail-holder" 'curated-thoughts-opsq'
run qtail
if grep -qF -- "qtail-holder" "$TMP/qtail.col"; then
  bad "10b: benign name 'curated-thoughts-opsq' falsely collided"
else
  ok "10b: name ending in q does not collide with the shipped name"
fi

exit "$fail"
