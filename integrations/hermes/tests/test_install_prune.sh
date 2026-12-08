#!/usr/bin/env bash
# Issue #134: install.sh mirrors the shipped set into the plugin dir (prunes
# everything else) and records it in files.manifest.
#
# install.sh derives its source from its own location, so every case copies the
# real installer into a small synthetic source tree and runs it from there.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
HERMES_SRC="${ROOT}/integrations/hermes"
BASH_BIN="$(command -v bash)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fail=0
ok()  { echo "PASS: $*"; }
bad() { echo "FAIL: $*"; fail=1; }
check() { local d="$1"; shift; if "$@"; then ok "$d"; else bad "$d"; fi; }
absent() { [ ! -e "$1" ] && [ ! -L "$1" ]; }
# The caller's environment must not redirect any installer write or git call.
unset CT_INSTALL_EDIT HERMES_CONFIG CURATED_BRAIN_DIR CURATED_BRAIN_DB CURATED_BRAIN_CONFIG
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE

SHIPPED='__init__.py
plugin.yaml
scripts/ct_env.py
scripts/install.sh
skills/x/SKILL.md
skills/x/references/with space.md'

make_src() {
  mkdir -p "$1/scripts" "$1/skills/x/references"
  cp "$HERMES_SRC/scripts/install.sh" "$HERMES_SRC/scripts/ct_env.py" "$1/scripts/"
  printf 'name: curated-thoughts\nversion: "9.8.7"\n' > "$1/plugin.yaml"
  printf 'x = 1\n' > "$1/__init__.py"
  printf -- '---\nname: x\n---\n' > "$1/skills/x/SKILL.md"
  printf 'ref\n' > "$1/skills/x/references/with space.md"
}

g() { git -c user.name=t -c user.email=t@example.invalid -c commit.gpgsign=false "$@"; }
commit_all() { g -C "$1" init -q && g -C "$1" add -A && g -C "$1" commit -qm fixture >/dev/null 2>&1; }

add_junk() {
  mkdir -p "$1/.ruff_cache" "$1/__pycache__" "$1/scripts/.pytest_cache"
  printf 'j\n' > "$1/.ruff_cache/c"
  printf 'j\n' > "$1/__pycache__/m.cpython.pyc"
  printf 'j\n' > "$1/scripts/stray.pyc"
  printf 'j\n' > "$1/scripts/.pytest_cache/v"
}

# run <label> <source>: install into $TMP/<label>; sets H, DEST, OUT.
run() {
  H="$TMP/$1"; DEST="$H/plugins/curated-thoughts"; OUT="$TMP/$1.txt"
  HOME="$TMP" HERMES_HOME="$H" "$BASH_BIN" "$2/scripts/install.sh" > "$OUT" 2>&1 \
    || bad "$1: installer exited non-zero"
}

tree() { (cd "$1" && find . \( -type f -o -type l \) | sed 's|^\./||' | LC_ALL=C sort); }
# The installed tree is exactly the shipped files plus files.manifest.
exact_tree() {
  [ "$(tree "$DEST" | grep -vxF files.manifest)" = "$SHIPPED" ] && [ -f "$DEST/files.manifest" ]
}
body() { sed 1d "$DEST/files.manifest"; }

# 1. Drifted-destination upgrade.
make_src "$TMP/s1"
D="$TMP/drift/plugins/curated-thoughts"
mkdir -p "$D/skills/x/references" "$D/skills/gone/references" "$D/scripts"
for f in skills/x/references/old.md skills/gone/references/old.md \
  scripts/ct_wisdom_dev.py ct_wisdom.py.bak-20261018 scripts/removed_check.py; do
  printf 'stale\n' > "$D/$f"
done
run drift "$TMP/s1"
check "1: drifted upgrade leaves exactly the shipped files" exact_tree
check "1: emptied parent directories are removed" absent "$DEST/skills/gone"

# 2. Clone install: untracked and gitignored junk never lands.
make_src "$TMP/s2"
printf 'scratch.txt\n.ruff_cache/\n__pycache__/\n*.pyc\n' > "$TMP/s2/.gitignore"
commit_all "$TMP/s2"
add_junk "$TMP/s2"
printf 'j\n' > "$TMP/s2/scratch.txt"
run clone "$TMP/s2"
want="$(printf '.gitignore\n%s\n' "$SHIPPED" | LC_ALL=C sort)"
check "2: clone install lands tracked files only" \
  test "$(tree "$DEST" | grep -vxF files.manifest)" = "$want"

# 3. Tarball-style source.
make_src "$TMP/s3"
run tarball "$TMP/s3"
check "3: plain source lands everything" exact_tree

# 4. Tarball nested in an unrelated repository.
mkdir -p "$TMP/outer"
printf 'o\n' > "$TMP/outer/readme"
commit_all "$TMP/outer"
make_src "$TMP/outer/unpacked"
run nested "$TMP/outer/unpacked"
check "4: source inside an unrelated repo lands everything" exact_tree

# 5. Tracked but locally modified.
make_src "$TMP/s5"
commit_all "$TMP/s5"
printf 'x = 2  # local edit\n' > "$TMP/s5/__init__.py"
run modified "$TMP/s5"
check "5: working-tree bytes are installed" cmp -s "$TMP/s5/__init__.py" "$DEST/__init__.py"
check "5: modified file is listed" grep -qxF __init__.py "$DEST/files.manifest"

# 6. Manifest shape.
make_src "$TMP/s6"
add_junk "$TMP/s6"
run shape "$TMP/s6"
check "6: header carries the plugin.yaml version" \
  test "$(head -n 1 "$DEST/files.manifest" 2>/dev/null)" = "# cti-shipped-manifest 9.8.7"
check "6: body is the sorted shipped set, caches excluded" test "$(body 2>/dev/null)" = "$SHIPPED"
check "6: body matches the installed tree" exact_tree
if [ -f "$DEST/files.manifest" ] && ! grep -q $'\r' "$DEST/files.manifest"; then
  ok "6: LF endings"
else
  bad "6: LF endings"
fi
make_src "$TMP/s6b"
printf 'name: curated-thoughts\n' > "$TMP/s6b/plugin.yaml"
run noversion "$TMP/s6b"
check "6b: unparsable version gives a header without one" \
  test "$(head -n 1 "$DEST/files.manifest" 2>/dev/null)" = "# cti-shipped-manifest"

# 7. Tracked file deleted from the working tree without `git rm`.
make_src "$TMP/s7"
commit_all "$TMP/s7"
rm "$TMP/s7/__init__.py"
run deleted "$TMP/s7"
check "7: deleted file absent from DEST" absent "$DEST/__init__.py"
if [ -f "$DEST/files.manifest" ] && ! grep -qxF __init__.py "$DEST/files.manifest"; then
  ok "7: deleted file absent from files.manifest"
else
  bad "7: deleted file absent from files.manifest"
fi

# 8. Symlinks at shipped names.
make_src "$TMP/s8"
D="$TMP/links/plugins/curated-thoughts"
mkdir -p "$D" "$TMP/out8/dir"
printf 'mine\n' > "$TMP/out8/dir/keep"
printf 'mine\n' > "$TMP/out8/file"
ln -s "$TMP/out8/dir" "$D/skills"
ln -s "$TMP/out8/file" "$D/plugin.yaml"
# T4 Fable r1 MINOR 4: sha256sum is GNU; BSD/macOS userland ships shasum.
# A fallback keeps the suite runnable on macOS so the prune and overlap
# cases are not silently Linux-only.
sha_cmd() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$@"
  else
    shasum -a 256 "$@"
  fi
}
snap() { (cd "$1" && find . -type f -print0 | LC_ALL=C sort -z | while IFS= read -r -d '' f; do sha_cmd "$f"; done); }
before="$(snap "$TMP/out8")"
run links "$TMP/s8"
check "8: outside targets unchanged" test "$(snap "$TMP/out8")" = "$before"
if [ ! -L "$DEST/skills" ] && [ ! -L "$DEST/plugin.yaml" ] && exact_tree; then
  ok "8: links replaced by real shipped entries"
else
  bad "8: links replaced by real shipped entries"
fi
# 8b. DEST_DIR itself a symlink: the target directory is never pruned.
mkdir -p "$TMP/linkdest/plugins" "$TMP/out8b"
printf 'mine\n' > "$TMP/out8b/keep"
ln -s "$TMP/out8b" "$TMP/linkdest/plugins/curated-thoughts"
before="$(snap "$TMP/out8b")"
run linkdest "$TMP/s8"
check "8b: symlinked destination's target unchanged" test "$(snap "$TMP/out8b")" = "$before"
if [ ! -L "$DEST" ] && exact_tree; then
  ok "8b: destination is a real directory"
else
  bad "8b: destination is a real directory"
fi

# 9. Nothing outside DEST_DIR changes.
make_src "$TMP/s9"
H9="$TMP/outside"
mkdir -p "$H9/skills/mine" "$H9/plugins/other" "$H9/plugins/curated-thoughts"
for f in config.yaml skills/mine/SKILL.md plugins/other/plugin.yaml; do
  printf 'keep %s\n' "$f" > "$H9/$f"
done
printf 'stale\n' > "$H9/plugins/curated-thoughts/stale"
ln -s "$H9/skills" "$H9/plugins/curated-thoughts/alias"
outside() {
  (cd "$H9" && find . -path ./plugins/curated-thoughts -prune -o -type f -print0 |
    LC_ALL=C sort -z | while IFS= read -r -d '' f; do sha_cmd "$f"; done)
}
before="$(outside)"
run outside "$TMP/s9"
check "9: files outside DEST_DIR are byte-identical" test "$(outside)" = "$before"
check "9: stale entries inside DEST_DIR are gone" exact_tree

# 10. No git on PATH: walk fallback.
make_src "$TMP/s10"
commit_all "$TMP/s10"
add_junk "$TMP/s10"
mkdir -p "$TMP/nogit"
for t in awk cat chmod cp dirname find grep mkdir mktemp mv python3 readlink rm rmdir sed sort tr; do
  ln -s "$(command -v "$t")" "$TMP/nogit/$t"
done
oldpath="$PATH"
PATH="$TMP/nogit"
command -v git >/dev/null 2>&1 && bad "10: git still reachable; scenario not exercised"
run nogit "$TMP/s10"
PATH="$oldpath"
# .git is not a shipped path on either leg.
check "10: walk fallback installs the shipped files only" exact_tree
check "10: fallback is announced" grep -qF 'walking the source tree' "$OUT"

# 11. git passes the gate but lists nothing, or fails to list.
make_src "$TMP/s11"
for mode in empty broken; do
  mkdir -p "$TMP/git-$mode" "$TMP/$mode/plugins/curated-thoughts"
  rc=0
  [ "$mode" = broken ] && rc=128
  printf '#!%s\ncase "$*" in *--error-unmatch*) exit 0 ;; esac\nexit %s\n' \
    "$BASH_BIN" "$rc" > "$TMP/git-$mode/git"
  chmod +x "$TMP/git-$mode/git"
  printf 'stale\n' > "$TMP/$mode/plugins/curated-thoughts/stale"
  PATH="$TMP/git-$mode:$oldpath"
  run "$mode" "$TMP/s11"
  PATH="$oldpath"
  if [ "$mode" = empty ]; then
    # T4 Fable r1 MINOR 2: an empty git listing no longer skips the prune —
    # the installer falls back to the walk so a partial/empty set can never
    # be recorded as a manifest.
    check "11: empty git listing falls back to the walk" grep -qF 'did not include plugin.yaml' "$OUT"
    check "11: walk fallback prunes the stale file" exact_tree
  else
    check "11b: failing git ls-files falls back to the walk" exact_tree
  fi
done

# 11c: a source without plugin.yaml is refused before anything is touched
# (T4 Fable delta r1 MINOR 1/2; delta r3 MINOR 5 rewords the reachability
# claim: the write_manifest guard cited earlier is reachable only if the
# source walk itself fails (a find error, or the source mutating mid-run) —
# the regular-file refusal covers every real shape. Defence in depth,
# covered by code inspection + the T4 delta review, not a bash case).
s11c="$TMP/checkout-11c"; make_src "$s11c"
rm -f "$s11c/plugin.yaml"
H="$TMP/home-11c"; mkdir -p "$H/plugins/curated-thoughts"
printf 'stale\n' > "$H/plugins/curated-thoughts/stale"
OUT="$TMP/11c.txt"
HOME="$TMP" HERMES_HOME="$H" "$BASH_BIN" "$s11c/scripts/install.sh" > "$OUT" 2>&1
rc=$?
check "11c: source without plugin.yaml is refused" test "$rc" -ne 0
check "11c: refusal is explained" grep -qF "refusing to install" "$OUT"
check "11c: destination contents untouched" test -f "$H/plugins/curated-thoughts/stale"
check "11c: no manifest written on refusal" test ! -f "$H/plugins/curated-thoughts/files.manifest"

# 11d: a source whose plugin.yaml is NOT a regular file (symlink) is refused
# too — find -type f in the walk silently drops links, so the shipped set
# and the manifest would both lose plugin.yaml (T4 delta r2 MINOR 4/5).
s11d="$TMP/checkout-11d"; make_src "$s11d"
mv "$s11d/plugin.yaml" "$s11d/real.yaml"
ln -s real.yaml "$s11d/plugin.yaml"
H="$TMP/home-11d"; mkdir -p "$H/plugins/curated-thoughts"
printf 'stale\n' > "$H/plugins/curated-thoughts/stale"
OUT="$TMP/11d.txt"
HOME="$TMP" HERMES_HOME="$H" "$BASH_BIN" "$s11d/scripts/install.sh" > "$OUT" 2>&1
rc=$?
check "11d: symlinked plugin.yaml source is refused" test "$rc" -ne 0
check "11d: refusal is explained" grep -qF "refusing to install" "$OUT"
check "11d: destination contents untouched" test -f "$H/plugins/curated-thoughts/stale"
check "11d: source untouched" test -L "$s11d/plugin.yaml"

# 12: overlap guard (T1.5 review r1 MINOR 1): the installer refuses when the
# source and destination resolve into each other, before touching anything.
s12="$TMP/checkout-12"; make_src "$s12"
H="$TMP/home-12"; mkdir -p "$H/plugins"
DEST="$H/plugins/curated-thoughts"
ln -s "$s12" "$DEST"
OUT="$TMP/12.txt"
HOME="$TMP" HERMES_HOME="$H" "$BASH_BIN" "$s12/scripts/install.sh" > "$OUT" 2>&1
rc=$?
check "12: refuses when the destination resolves into the source" test "$rc" -ne 0
check "12: refusal is explained" grep -qF "refusing to install" "$OUT"
check "12: destination stayed a symlink (nothing replaced)" test -L "$DEST"
check "12: source untouched" test -f "$s12/plugin.yaml"

# 12b: source living INSIDE the destination is refused the same way.
H="$TMP/home-12b"; DEST="$H/plugins/curated-thoughts"
mkdir -p "$DEST"
printf 'stale\n' > "$DEST/stale"
s12b="$DEST/checkout"; make_src "$s12b"
OUT="$TMP/12b.txt"
HOME="$TMP" HERMES_HOME="$H" "$BASH_BIN" "$s12b/scripts/install.sh" > "$OUT" 2>&1
rc=$?
check "12b: refuses when the source is inside the destination" test "$rc" -ne 0
check "12b: refusal is explained" grep -qF "refusing to install" "$OUT"
check "12b: destination contents untouched" test -f "$DEST/stale"
check "12b: source untouched" test -f "$s12b/plugin.yaml"

# 12c: DEST_DIR symlinked to an UNRELATED target while the logical path
# (HERMES_HOME inside the checkout) sits inside the source. The resolved
# target passes the overlap guard, but the logical path the real directory
# will occupy must be refused BEFORE the link is replaced (T4 Fable r1
# MINOR 1) — otherwise the copy copies the source into itself and aborts
# half-way, with the link already destroyed.
s12c="$TMP/checkout-12c"; make_src "$s12c"
H="$s12c/.hermes"; mkdir -p "$H/plugins" "$TMP/unrelated-12c"
printf 'mine\n' > "$TMP/unrelated-12c/keep"
DEST="$H/plugins/curated-thoughts"
ln -s "$TMP/unrelated-12c" "$DEST"
before="$(snap "$TMP/unrelated-12c")"
OUT="$TMP/12c.txt"
HOME="$TMP" HERMES_HOME="$H" "$BASH_BIN" "$s12c/scripts/install.sh" > "$OUT" 2>&1
rc=$?
check "12c: refuses when the logical destination is inside the source" test "$rc" -ne 0
check "12c: refusal is explained" grep -qF "refusing to install" "$OUT"
check "12c: destination stayed a symlink (nothing replaced)" test -L "$DEST"
check "12c: unrelated target untouched" test "$(snap "$TMP/unrelated-12c")" = "$before"
check "12c: source untouched" test -f "$s12c/plugin.yaml"

# 13: first-install overlap guard, delta r1 m1/m2: a fresh HERMES_HOME
# inside the source is refused (plugins/ does not exist yet — the walk-up
# ancestor resolution must still catch it); a source elsewhere under
# plugins/ is VALID and installs fine (parent+basename matching, not parent/*).
s13="$TMP/checkout-13"; make_src "$s13"
H13="$s13/.hermes"
OUT="$TMP/13.txt"
HOME="$TMP" HERMES_HOME="$H13" "$BASH_BIN" "$s13/scripts/install.sh" > "$OUT" 2>&1
rc=$?
check "13: fresh HERMES_HOME inside the source is refused" test "$rc" -ne 0
check "13: refusal is explained" grep -qF "refusing to install" "$OUT"
check "13: source untouched (no plugins/ created)" absent "$H13/plugins"

# 13b: delta r1 m1 regression guard — the source sits under $H/plugins/ but
# OUTSIDE curated-thoughts/, and plugins/ EXISTS. The old parent/* match
# wrongly refused exactly this layout; the full-path match accepts it.
H="$TMP/home-13b"
mkdir -p "$H/plugins"
s13b="$H/plugins/cti-src/integrations/hermes"; make_src "$s13b"
OUT="$TMP/13b.txt"
HOME="$TMP" HERMES_HOME="$H" "$BASH_BIN" "$s13b/scripts/install.sh" > "$OUT" 2>&1
rc=$?
check "13b: a source under plugins/ but outside the plugin dir installs" test "$rc" -eq 0
check "13b: manifest written to the real destination" test -f "$H/plugins/curated-thoughts/files.manifest"
check "13b: the sibling source tree is untouched" test -f "$s13b/plugin.yaml"

# 13c: delta r2 m3 — '..' inside a MISSING segment would dodge the prefix
# match; the installer refuses instead of bypassing the guard.
s13c="$TMP/checkout-13c"; make_src "$s13c"
H13="$s13c/deeper/missing/../.hermes"
OUT="$TMP/13c.txt"
HOME="$TMP" HERMES_HOME="$H13" "$BASH_BIN" "$s13c/scripts/install.sh" > "$OUT" 2>&1
rc=$?
check "13c: '..' inside a missing segment is refused" test "$rc" -ne 0
check "13c: refusal is explained" grep -qF "refusing to install" "$OUT"
check "13c: source untouched" test -f "$s13c/plugin.yaml"

exit "$fail"
