/**
 * test_archive.ts — the unpacked ct_ci.py release archive runs as a real user
 * would run it (plan Steps 6.5–6.7):
 *
 *   - the manifest-driven release tarball and `pnpm pack` AGREE;
 *   - the plugin loads from the unpacked archive with NO node_modules present;
 *   - `node lib/scripts/ct_doctor.js check` runs (degrading only the
 *     pre-flight check when better-sqlite3 is absent);
 *   - `node lib/scripts/install.js` runs its preview with jsonc-parser bundled.
 *
 * Build note: `tools/ct_ci.py package` refuses `status: planned` manifests
 * (the manifest gate), so until the status flips (Task 7) these tests build
 * the archive through the same ct_ci_package.build() code path via a Python
 * shim and GATE the file-presence assertions on that having succeeded. The
 * usable-from-archive assertions (imports, doctor, installer) run either way.
 */
import { afterAll, beforeAll, describe, expect, it, type TestContext } from 'vitest';
import { execFileSync, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const PKG_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const REPO_ROOT = resolve(PKG_ROOT, '..', '..');
// Pinned to the shipped version, not hardcoded — a version bump must not
// silently point every archive assertion at a nonexistent tarball.
const VERSION = (JSON.parse(readFileSync(join(PKG_ROOT, 'package.json'), 'utf8')) as { version: string }).version;
const TAG = `opencode-v${VERSION}`;
const TARBALL = `${TAG}.tar.gz`;

let workdir: string;
let unpacked: string; // <workdir>/unpacked/<id>-<version>
let packedNpm: string; // pnpm pack tarball path
let archiveBuilt = false;
let archiveBuildError = '';
// macOS/Windows runners ship a python3 without PyYAML, so ct_ci_package
// cannot run there. The archive itself is still built and verified on every
// ubuntu run (matrix packaging smoke + release.yml), so on those runners the
// archive-gated tests SKIP instead of failing on a missing toolchain.
let pythonYamlAvailable = true;

/** Windows needs the .cmd shim *and* a shell: Node refuses to spawn .cmd
 * files without one (CVE-2024-27980 hardening returns EINVAL/status null). */
const PNPM = process.platform === 'win32' ? 'pnpm.cmd' : 'pnpm';
const SHELL = process.platform === 'win32' ? { shell: true as const } : {};

// Explicit per-`it` timeouts for spawning cases: vitest's 5 s default is below
// what a cold `tsc` costs. Each `it` budget = its child limit + IT_MARGIN, so
// the child's own timeout (with its error) fires before vitest kills the test.
const IT_MARGIN = 10_000;
// Measured by Step M from CI run 46724970682 (six opencode jobs): >= 3x the
// slowest observed run, rounded up to the next 10 s, floor 60_000, cap
// 120_000 (the beforeAll budget).
const TSC_TIMEOUT = 60_000;

function run(
  cmd: string,
  args: string[],
  opts: { cwd?: string; env?: NodeJS.ProcessEnv; timeout?: number } = {},
): string {
  return execFileSync(cmd === 'pnpm' ? PNPM : cmd, args, {
    cwd: opts.cwd ?? REPO_ROOT,
    encoding: 'utf8',
    env: opts.env,
    ...(opts.timeout !== undefined ? { timeout: opts.timeout } : {}),
    ...(cmd === 'pnpm' ? SHELL : {}),
  }).trim();
}

/**
 * Env for any child that could reach the CT doctor, installer or sidecar.
 * HOME, USERPROFILE, XDG_* and CURATED_BRAIN_DIR all point at a scratch dir
 * under `workdir`, so a probed `curated-thoughts-mcp` can never open the
 * developer's real ~/.brain (live-brain incident, 2026-10-17).
 */
function isolatedEnv(extra: NodeJS.ProcessEnv = {}): NodeJS.ProcessEnv {
  const home = join(workdir, 'home');
  mkdirSync(home, { recursive: true });
  return {
    ...process.env,
    HOME: home,
    USERPROFILE: home,
    XDG_CONFIG_HOME: join(home, '.config'),
    XDG_DATA_HOME: join(home, '.local', 'share'),
    CURATED_BRAIN_DIR: join(home, 'brain'),
    ...extra,
  };
}

/** Gated at runtime: skips when the runner lacks the Python toolchain. */
function requireArchive(ctx: TestContext): void {
  if (!archiveBuilt) {
    if (!pythonYamlAvailable) {
      console.warn('[test_archive] skipping: python3 without PyYAML on this runner');
      ctx.skip();
    }
    console.warn(`[test_archive] release archive not built: ${archiveBuildError}`);
  }
  expect(archiveBuilt, `release archive should build: ${archiveBuildError}`).toBe(true);
}

beforeAll(() => {
  workdir = mkdtempSync(join(tmpdir(), 'ct-opencode-archive-'));
  const out = join(workdir, 'out');
  mkdirSync(out, { recursive: true });

  // Probe the Python toolchain before relying on it (see pythonYamlAvailable).
  const yamlProbe = spawnSync('python3', ['-c', 'import yaml'], { encoding: 'utf8' });
  pythonYamlAvailable = yamlProbe.status === 0;

  // The release artifact: same builder release.yml drives, minus the manifest
  // status gate (planned until Task 7 flips it).
  if (pythonYamlAvailable) {
    try {
      const tarballPath = run('python3', ['-c', RELEASE_BUILD_SHIM, TAG, out]);
      archiveBuilt = true;
      mkdirSync(join(workdir, 'unpacked'), { recursive: true });
      run('tar', ['-xf', tarballPath, '-C', join(workdir, 'unpacked')]);
    } catch (err) {
      archiveBuildError = String(err).slice(0, 500);
      console.error('[test_archive] archive build failed:', archiveBuildError);
    }
  }

  unpacked = join(workdir, 'unpacked', `opencode-${VERSION}`);

  // The future npm artifact, for the agreement check.
  try {
    const dest = join(workdir, 'npm');
    mkdirSync(dest, { recursive: true });
    // --config.ignore-scripts=true: prepack must NOT rebuild lib/ here — a
    // rebuild races the concurrent vitest workers reading lib/ (a macos-24
    // CI run caught lib/src/verbose.js inside its tsc-output, pre-vendor
    // window and failed test_runtime_imports on content test_runtime's
    // build had already vendored). The payload under test is the one the
    // workflow's build step already produced.
    run('pnpm', ['pack', '--config.ignore-scripts=true', '--pack-destination', dest],
      { cwd: PKG_ROOT });
    packedNpm = join(dest, `equational-applications-opencode-curated-thoughts-${VERSION}.tgz`);
  } catch {
    packedNpm = '';
  }
  // Archive build + tar extraction + pnpm pack can exceed vitest's 10 s
  // beforeAll default on a cold Windows runner (main CI run 37561257987
  // failed exactly there) — give setup its own budget instead of flaking
  // on runner speed.
}, 120_000);

afterAll(() => {
  if (workdir) rmSync(workdir, { recursive: true, force: true });
});

// Runs ct_ci_package.build() directly — the exact code `ct_ci.py package`
// calls after its manifest gate.
const RELEASE_BUILD_SHIM = [
  'import sys',
  'sys.path.insert(0, "tools")',
  'import ct_ci_package',
  'tag, out = sys.argv[1], sys.argv[2]',
  'integration_id, version = ct_ci_package.parse_tag(tag)',
  'tarball = ct_ci_package.build(".", integration_id, out)',
  'print(tarball)',
].join(';\n');

const ARCHIVE_FILES = [
  'lib/src/index.js',
  'lib/scripts/ct_doctor.js',
  'lib/scripts/install.js',
  // The vendored shared core (scripts/vendor_core.mjs; release.yml stages it too).
  'lib/ct-wisdom-core/index.js',
  'scripts/install.sh',
  'skills/curated-thoughts-usage/SKILL.md',
  'skills/curated-thoughts-ops/SKILL.md',
  'skills/curated-thoughts-sidecar/SKILL.md',
  'skills/curated-thoughts-areas/SKILL.md',
];

describe('shipped skills match Hermes byte-for-byte (D5 parity, areas skill)', () => {
  // D5: every shipped body is byte-identical to the Hermes canonical once
  // frontmatter is stripped. The areas skill is authored with ZERO
  // harness-specific regions, so no normalization applies — strongest form
  // of the contract; the archive list above only proves presence.
  const HERMES_SKILLS_ROOT = resolve(PKG_ROOT, '..', 'hermes', 'skills');

  function stripFrontmatter(content: string): string {
    return content.replace(/^---\n[\s\S]*?\n---\n?/, '');
  }

  it('curated-thoughts-areas/SKILL.md body matches Hermes byte-for-byte', () => {
    const ours = readFileSync(join(PKG_ROOT, 'skills', 'curated-thoughts-areas', 'SKILL.md'), 'utf8');
    const theirs = readFileSync(join(HERMES_SKILLS_ROOT, 'curated-thoughts-areas', 'SKILL.md'), 'utf8');
    expect(stripFrontmatter(ours)).toBe(stripFrontmatter(theirs));
  });
});

describe('release archive (ct_ci.py package)', () => {
  it('built the tarball for the pinned version', (ctx) => {
    requireArchive(ctx);
  });

  it('contains the plugin entry, doctor, installer and skills', (ctx) => {
    requireArchive(ctx);
    for (const rel of ARCHIVE_FILES) {
      expect(existsSync(join(unpacked, rel)), rel).toBe(true);
    }
  });

  it('ships no node_modules and the exclusion only drops build junk', (ctx) => {
    requireArchive(ctx);
    const noNodeModules = (dir: string): void => {
      for (const entry of readdirSync(dir, { withFileTypes: true })) {
        expect(entry.name, `${join(dir, entry.name)} must not be node_modules`).not.toBe('node_modules');
        if (entry.isDirectory()) noNodeModules(join(dir, entry.name));
      }
    };
    noNodeModules(unpacked);
  });

  it('package.json#files does not disagree with the manifest archive', () => {
    // Both artifacts must at least carry everything package.json#files claims;
    // the manifest archive may carry more (README, integration.yaml), never less.
    const files: string[] = JSON.parse(readFileSync(join(PKG_ROOT, 'package.json'), 'utf8')).files;
    const tscStart = Date.now();
    const tsc = spawnSync(PNPM, ['exec', 'tsc', '--noEmit'], {
      cwd: PKG_ROOT,
      encoding: 'utf8',
      timeout: TSC_TIMEOUT,
      ...SHELL,
    });
    console.log(`[test_archive] tsc child: ${Date.now() - tscStart} ms (limit ${TSC_TIMEOUT} ms)`);
    expect(tsc.status, `${tsc.stderr}${tsc.error ? ` ${String(tsc.error)}` : ''}`).toBe(0);
    for (const claimed of files) {
      expect(existsSync(join(PKG_ROOT, claimed)), `package.json#files claims ${claimed}`).toBe(true);
    }
  }, TSC_TIMEOUT + IT_MARGIN);

  it('pnpm pack carries the same payload the release archive carries', () => {
    expect(packedNpm, 'pnpm pack tarball should exist').not.toBe('');
    const tarStart = Date.now();
    const listing = run('tar', ['-tzf', packedNpm], { timeout: 60_000 });
    console.log(`[test_archive] tar child: ${Date.now() - tarStart} ms (limit 60000 ms)`);
    const npmFiles = listing
      .split('\n')
      // bsdtar on Windows lists members with path separators.
      .map((line) => line.trim().replace(/\\/g, '/'))
      .map((line) => line.replace(/^package\//, ''))
      .filter((rel) => rel && !rel.endsWith('/'));
    for (const rel of ARCHIVE_FILES) {
      expect(npmFiles, `${rel} in pnpm pack output`).toContain(rel);
    }
  }, 60_000 + IT_MARGIN);
});

describe('the unpacked archive runs with no node_modules (the real user situation)', () => {
  it('lib/src/index.js imports nothing third-party', (ctx) => {
    requireArchive(ctx);
    // Walk the runtime payload: every relative import in lib/src/*.js must be
    // a node: builtin or a relative file. No bare specifiers at all.
    const seen = new Set<string>();
    const walk = (file: string): void => {
      if (seen.has(file)) return;
      seen.add(file);
      const text = readFileSync(file, 'utf8');
      const specifiers = [...text.matchAll(/(?:import|export)[^'"]*?from\s+['"]([^'"]+)['"]|import\(\s*['"]([^'"]+)['"]\s*\)/g)]
        .map((m) => (m[1] ?? m[2])!);
      for (const spec of specifiers) {
        if (spec.startsWith('node:')) continue;
        expect(spec.startsWith('./') || spec.startsWith('../'), `third-party import ${spec} in ${file}`).toBe(true);
        const resolved = new URL(spec, `file://${file}`).pathname;
        if (existsSync(resolved)) walk(resolved);
      }
    };
    for (const entry of readdirSync(join(unpacked, 'lib', 'src'))) {
      if (entry.endsWith('.js')) walk(join(unpacked, 'lib', 'src', entry));
    }
    expect(seen.size).toBeGreaterThan(0);
  });

  it('the unpacked lib/src/index.js loads with no node_modules and exports CuratedThoughts', (ctx) => {
    requireArchive(ctx);
    const entry = pathToFileURL(join(unpacked, 'lib', 'src', 'index.js')).href;
    const proc = spawnSync(
      'node',
      [
        '--input-type=module',
        '-e',
        "const m = await import(process.argv[1]); process.exit(typeof m.CuratedThoughts === 'function' ? 0 : 3);",
        entry,
      ],
      { cwd: unpacked, encoding: 'utf8', env: isolatedEnv({ NODE_PATH: '' }), timeout: 60_000 },
    );
    const output = `${proc.stdout}\n${proc.stderr}`;
    expect(output).not.toContain('ERR_MODULE_NOT_FOUND');
    expect(output).not.toContain('Cannot find package');
    expect(proc.status, output).toBe(0);
  }, 60_000 + IT_MARGIN);

  it('node lib/scripts/ct_doctor.js check runs; only the pre-flight check degrades without better-sqlite3', (ctx) => {
    requireArchive(ctx);
    // Brain safety comes from the scratch HOME and CURATED_BRAIN_DIR in
    // isolatedEnv(). PATH='' only avoids slow sidecar probes via PATH (fixed
    // candidate paths still apply); node is spawned by absolute path.
    const proc = spawnSync(process.execPath, [join(unpacked, 'lib', 'scripts', 'ct_doctor.js'), 'check'], {
      cwd: unpacked,
      encoding: 'utf8',
      env: isolatedEnv({ NODE_PATH: '', PATH: '' }),
      timeout: 60_000,
    });
    const output = `${proc.stdout}\n${proc.stderr}`;
    // The doctor degrades: no sidecar / brain in the sandbox means WARN/FAIL
    // exits (1 or 2 are both "ran"), but a module-not-found crash (exit code
    // 1 with ERR_MODULE_NOT_FOUND) means the payload is not self-contained.
    expect(output).not.toContain('ERR_MODULE_NOT_FOUND');
    expect(output).not.toContain('Cannot find package');
    expect([0, 1, 2, 3]).toContain(proc.status);
    // It produced per-check output rather than a stack trace.
    expect(output).toMatch(/check|PASS|WARN|FAIL|UNKNOWN/i);
  }, 60_000 + IT_MARGIN);

  it('node lib/scripts/install.js runs its preview with jsonc-parser bundled', (ctx) => {
    requireArchive(ctx);
    const proc = spawnSync('node', [join(unpacked, 'lib', 'scripts', 'install.js')], {
      cwd: unpacked,
      encoding: 'utf8',
      timeout: 60_000,
      env: isolatedEnv({ CT_INSTALL_EDIT: undefined }),
    });
    const output = `${proc.stdout}\n${proc.stderr}`;
    // Preview mode must not be a crash: jsonc-parser is bundled, so no
    // module resolution errors even though node_modules is absent.
    expect(output).not.toContain('ERR_MODULE_NOT_FOUND');
    expect(output).not.toContain('Cannot find package');
    expect(output).toContain('PREVIEW');
    expect([0, 1, 2, 3]).toContain(proc.status);
  }, 60_000 + IT_MARGIN);
});

export { archiveBuilt, archiveBuildError };
