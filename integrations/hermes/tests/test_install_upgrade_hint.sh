#!/usr/bin/env bash
# Spec Task 4: install.sh prints the upgrade-completion hint ONLY on
# upgrade-shaped installs (destination already exists); fresh output unchanged.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
INSTALL="${ROOT}/integrations/hermes/scripts/install.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fail=0
ok()  { echo "PASS: $*"; }
bad() { echo "FAIL: $*"; fail=1; }
ENABLE='hermes plugins disable curated-thoughts && hermes plugins enable curated-thoughts'

# Upgrade: pre-existing plugin dir.
mkdir -p "$TMP/up/plugins/curated-thoughts"
printf 'name: curated-thoughts\nversion: 0.0.1\n' > "$TMP/up/plugins/curated-thoughts/plugin.yaml"
HOME="$TMP" HERMES_HOME="$TMP/up" bash "$INSTALL" > "$TMP/up.txt" 2>&1
for pat in "$ENABLE" 'hermes gateway restart' 'ct_doctor.py check' 'registry-liveness check must PASS'; do
  grep -qF -- "$pat" "$TMP/up.txt" && ok "upgrade has: $pat" || bad "upgrade missing: $pat"
done

grep -qF -- "$TMP/up/plugins/curated-thoughts/scripts/ct_doctor.py check" "$TMP/up.txt" \
  && ok "upgrade doctor line uses DEST_DIR" || bad "upgrade doctor line not DEST_DIR-derived"

# Fresh: no pre-existing plugin dir.
HOME="$TMP" HERMES_HOME="$TMP/fresh" bash "$INSTALL" > "$TMP/fresh.txt" 2>&1
grep -qF -- "$ENABLE" "$TMP/fresh.txt" && bad "fresh has upgrade hint" || ok "fresh lacks upgrade hint"
grep -qF -- 'hermes gateway restart' "$TMP/fresh.txt" && bad "fresh has restart hint" || ok "fresh lacks restart hint"
grep -qF -- 'ct_doctor.py check' "$TMP/fresh.txt" && ok "fresh has doctor line" || bad "fresh missing doctor line"

exit "$fail"
