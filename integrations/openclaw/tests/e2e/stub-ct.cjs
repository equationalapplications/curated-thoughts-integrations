#!/usr/bin/env node
// Deterministic stub `ct` for the OpenClaw live capture (AC 9). Logs every argv.
//
// Knob CT_STUB_TARGETS=1 (spec 2026-11-28 activity-targets §8): the
// `wisdom match --help` probe advertises the three target flags, activity
// queries sent in the `--<kind>=` form are answered by their flag value,
// and each ct-calls.jsonl line becomes an object {args, cwd} recording the
// child's working directory. With the knob off, behavior and the log
// format are exactly as before (verdict.py reads the array form).
const fs = require('fs');
const args = process.argv.slice(2);
const targets = process.env.CT_STUB_TARGETS === '1';
const logLine = targets ? JSON.stringify({ args, cwd: process.cwd() }) : JSON.stringify(args);
fs.appendFileSync(require('path').join(__dirname, '..', 'ct-calls.jsonl'), logLine + '\n');
const out = (o) => process.stdout.write(JSON.stringify(o));
if (args.length === 1 && args[0] === '--help') { process.stdout.write('Curated Thoughts (stub)\n'); process.exit(0); }
if (args[0] === 'wisdom' && args[1] === 'brief') {
  if (args.includes('--help')) { process.stdout.write('usage: ct wisdom brief\n'); process.exit(0); }
  out({
    schema: 1, scope: 'org', scope_reason: null, budget: {},
    statements: [{ id: 'boot-procedures', entity_id: 'e1', title: 'Procedures', text: 'Prefer small reversible changes.', source_ref: 'r', confidence: 0.9, source_type: 'user_stated', kind: 'rule', band: 'core' }],
    index: { text: 'Areas: procedures', areas: [], counts: {} }, omitted: {},
  });
  process.exit(0);
}
if (args[0] === 'recall') {
  out({ wiki: [{ id: 'boot-procedures', title: 'Procedures', text: 'Prefer small reversible changes.' }] });
  process.exit(0);
}
if (args[0] === 'wisdom' && args[1] === 'match') {
  if (args.includes('--help')) {
    process.stdout.write(targets
      ? 'usage: ct wisdom match\n  --path <PATH>        match facts relevant to a file path\n  --command <CMD>      match facts relevant to a shell command\n  --pattern <PATTERN>  match facts relevant to a search pattern\n'
      : 'usage: ct wisdom match\n');
    process.exit(0);
  }
  const max = Number(args[args.indexOf('--max') + 1]);
  const ex = new Set(args.filter((a) => a.startsWith('--exclude=')).map((a) => a.slice(10)));
  // The query is a `--<kind>=` flag target's value when one is present,
  // else the argv element after `--` (CT 3.3.0 positional form).
  const flagTarget = args.find((a) => /^--(path|command|pattern)=/.test(a));
  const queryOf = () => (flagTarget !== undefined ? flagTarget.slice(flagTarget.indexOf('=') + 1) : args[args.indexOf('--') + 1]);
  if (max === 1) {
    // Activity queries (autonomous work, run_activity.sh): one fact per bare target.
    const byTarget = {
      'TASK.md': { id: 'w-task', title: 'Task notes', text: 'Task lists in TASK.md are worked top to bottom.' },
      'git status': { id: 'w-git', title: 'Git hygiene', text: 'Check git status before every commit.' },
      '.env.local': { id: 'w-env', title: 'Local secrets', text: '.env.local holds local-only secrets; never commit it.' },
    };
    const fact = byTarget[queryOf()];
    out({ entries: fact && !ex.has(fact.id) ? [fact] : [], corrections: [] });
    process.exit(0);
  }
  const facts = [
    { id: 'w-release', title: 'Release flow', text: 'Releases are tagged by the controller after merge, never in the PR.' },
    { id: 'w-lockfile', title: 'Lockfiles', text: 'Lockfiles are written with pnpm 9.15.9.' },
    { id: 'w-third', title: 'Third fact', text: 'A third fact for turn two.' },
  ];
  out({ entries: facts.filter((f) => !ex.has(f.id)).slice(0, max), corrections: [] });
  process.exit(0);
}
process.exit(1);
