#!/usr/bin/env python3
"""fake_ct.py — a stdlib stand-in for the `ct` CLI, for the host contract.

Answers the identity probe (`--help` names Curated Thoughts), the capability
probe (`wisdom match --help`), `recall … --json` and `wisdom match --json …`
from the JSON file named by $FAKE_CT_FACTS:

  {"recall": [{"id", "title", "text"}], "match": {"<query>": [{"id", ...}]},
   "brief": {"scope": "repo", "statements": [{"id", "title", "text", ...}], "index": "text"}}

`wisdom brief` exists only when the file has a "brief" key (--help exits 2
otherwise, as an older `ct` does).

Every invocation's argv is appended to $FAKE_CT_LOG (JSON Lines). Test
infrastructure only; never shipped behavior.
"""

import json
import os
import sys


def _targets_knob():
    return os.environ.get("FAKE_CT_TARGETS") == "1"


def main(argv):
    log = os.environ.get("FAKE_CT_LOG")
    if log:
        # Under FAKE_CT_TARGETS=1 the log records where the call ran too
        # ({"argv", "cwd"}); the legacy list form stays for the knob-off
        # host contract parses.
        entry = {"argv": argv, "cwd": os.getcwd()} if _targets_knob() else argv
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
    if argv[:1] == ["--help"]:
        print("Curated Thoughts command line (fake)")
        return 0
    if argv[:3] == ["wisdom", "match", "--help"]:
        print("usage: ct wisdom match")
        if _targets_knob():
            print("")
            print("Target flags:")
            print("  --path <PATH>      Match wisdom relevant to a file path")
            print("  --command <CMD>    Match wisdom relevant to a command")
            print("  --pattern <PAT>    Match wisdom relevant to a search pattern")
        return 0
    with open(os.environ["FAKE_CT_FACTS"], encoding="utf-8") as handle:
        facts = json.load(handle)
    if argv[:2] == ["wisdom", "brief"]:
        brief = facts.get("brief")
        if brief is None:
            return 2
        if argv[2:3] == ["--help"]:
            print("usage: ct wisdom brief")
            return 0
        print(json.dumps({"schema": 1, "scope": brief.get("scope", "repo"),
                          "statements": brief.get("statements", []),
                          "index": {"text": brief.get("index", "")}}))
        return 0
    if argv[:1] == ["recall"]:
        print(json.dumps({"wiki": facts.get("recall", [])}))
        return 0
    if argv[:2] == ["wisdom", "match"]:
        if "--" in argv:
            # The verbatim positional form: everything after `--` is the
            # query — never parse target flags out of the tail (a query
            # ending in `-- --pattern=TODO` is a positional, not a target).
            query = argv[argv.index("--") + 1]
        else:
            query = ""
            if _targets_knob():
                # The flags form: the target is the last argv element, in
                # the `=` form, with no `--`.
                for arg in argv:
                    for flag in ("--path=", "--command=", "--pattern="):
                        if arg.startswith(flag):
                            query = arg.split("=", 1)[1]
        exclude = {a.split("=", 1)[1] for a in argv if a.startswith("--exclude=")}
        entries = [dict(f, provenance=f.get("provenance", "user_stated"), score=0.8)
                   for f in facts.get("match", {}).get(query, []) if f["id"] not in exclude]
        print(json.dumps({"entries": entries, "corrections": [], "gate": "semantic-v1:fake"}))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
