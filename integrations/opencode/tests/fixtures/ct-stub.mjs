#!/usr/bin/env node
// ct-stub.mjs — TEST-ONLY stand-in for the Curated Thoughts `ct` CLI. Never
// shipped. Used by the unit hook tests, the real-binary host contract and the
// live e2e so no embedding backend or brain is needed (leg spec LD11/LD12).
// Install it as an executable named `ct` on PATH.
//
// Behaviour (env-configured; the plugin passes its env to every spawn):
//   ct --help                       → identity line ("Curated Thoughts"), exit 0
//   ct recall <q> --json --k N      → {"wiki": $CT_STUB_RECALL}            (default [])
//   ct wisdom match --help          → exit $CT_STUB_MATCH_HELP_EXIT          (default 0)
//   ct wisdom match --json --max N [--exclude=<id>…] -- <query>
//        → {"entries": $CT_STUB_MATCH minus excluded ids (unless
//           CT_STUB_IGNORE_EXCLUDE=1), first N, "corrections": []}
//   CT_STUB_MATCH_ACTIVITY, when set, answers the autonomous-work calls
//        (`--max 1`) instead of CT_STUB_MATCH (same exclude rule).
//   CT_STUB_MATCH_TIMEOUT=1 makes `wisdom match` hang (timeout path).
//   ct wisdom brief --help          → exit $CT_STUB_BRIEF_HELP_EXIT          (default 2: not capable)
//   ct wisdom brief --json          → {"schema":1,"scope":$CT_STUB_BRIEF_SCOPE (default "repo"),
//                                      "statements":$CT_STUB_BRIEF,"index":{"text":$CT_STUB_BRIEF_INDEX}}
// Every invocation appends one JSON line {argv, cwd} to $CT_STUB_LOG when set.
import { appendFileSync } from 'node:fs';

const argv = process.argv.slice(2);
if (process.env.CT_STUB_LOG) {
  try {
    appendFileSync(process.env.CT_STUB_LOG, `${JSON.stringify({ argv, cwd: process.cwd() })}\n`);
  } catch {
    /* logging is best-effort */
  }
}

const json = (name, fallback) => {
  try {
    return process.env[name] ? JSON.parse(process.env[name]) : fallback;
  } catch {
    return fallback;
  }
};

if (argv[0] === '--help') {
  process.stdout.write('ct — Curated Thoughts CLI (test stub)\n');
  process.exit(0);
}

if (argv[0] === 'recall') {
  process.stdout.write(JSON.stringify({ wiki: json('CT_STUB_RECALL', []) }));
  process.exit(0);
}

if (argv[0] === 'wisdom' && argv[1] === 'brief') {
  if (argv.includes('--help')) {
    process.stdout.write('usage: ct wisdom brief [--json]\n');
    process.exit(Number(process.env.CT_STUB_BRIEF_HELP_EXIT ?? '2'));
  }
  process.stdout.write(
    JSON.stringify({
      schema: 1,
      scope: process.env.CT_STUB_BRIEF_SCOPE ?? 'repo',
      statements: json('CT_STUB_BRIEF', []),
      index: { text: process.env.CT_STUB_BRIEF_INDEX ?? '' },
    }),
  );
  process.exit(0);
} else if (argv[0] === 'wisdom' && argv[1] === 'match') {
  if (argv.includes('--help')) {
    if (process.env.CT_STUB_MATCH_TARGETS === '1') {
      process.stdout.write(
        [
          'Usage: ct wisdom match [OPTIONS] -- <QUERY>',
          '      --path <PATH>        match facts relevant to a file path',
          '      --command <CMD>      match facts relevant to a shell command',
          '      --pattern <PATTERN>  match facts relevant to a search pattern',
          '      --max <N>            max entries',
          '      --exclude <ID>       exclude an id',
          '      --json               emit JSON',
          '',
        ].join('\n'),
      );
      process.exit(Number(process.env.CT_STUB_MATCH_HELP_EXIT ?? '0'));
    }
    process.stdout.write('usage: ct wisdom match [--json] [--max N] [--exclude=ID] -- QUERY\n');
    process.exit(Number(process.env.CT_STUB_MATCH_HELP_EXIT ?? '0'));
  }
  if (process.env.CT_STUB_MATCH_TIMEOUT === '1') {
    setTimeout(() => process.exit(0), 60_000);
  } else {
    const maxAt = argv.indexOf('--max');
    const max = maxAt >= 0 ? Number(argv[maxAt + 1]) : 2;
    const exclude = new Set(argv.filter((a) => a.startsWith('--exclude=')).map((a) => a.slice('--exclude='.length)));
    // With CT_STUB_MATCH_TARGETS=1 the query is the flag target's value when
    // a `--<kind>=` flag is present, else the value after `--`.
    const flagTarget = argv.find((a) => /^--(path|command|pattern)=/.test(a));
    const query = flagTarget !== undefined ? flagTarget.slice(flagTarget.indexOf('=') + 1) : (argv[argv.indexOf('--') + 1] ?? '');
    let entries = max === 1 && process.env.CT_STUB_MATCH_ACTIVITY ? json('CT_STUB_MATCH_ACTIVITY', []) : json('CT_STUB_MATCH', []);
    if (process.env.CT_STUB_IGNORE_EXCLUDE !== '1') entries = entries.filter((e) => !exclude.has(e.id));
    process.stdout.write(JSON.stringify({ entries: entries.slice(0, max), corrections: [], query }));
    process.exit(0);
  }
} else {
  process.stderr.write(`ct-stub: unsupported argv ${JSON.stringify(argv)}\n`);
  process.exit(2);
}
