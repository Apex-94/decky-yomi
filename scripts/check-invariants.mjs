// Mechanical checks for repository invariants and the TS <-> Python RPC contract.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const failures = [];

function check(name, fn) {
  try {
    fn();
    console.log(`PASS: ${name}`);
  } catch (err) {
    failures.push(`${name}: ${err.message}`);
    console.error(`FAIL: ${name}\n  ${err.message}`);
  }
}

function readJson(relPath) {
  return JSON.parse(readFileSync(path.join(root, relPath), 'utf8'));
}

function walk(dir, results = []) {
  if (!existsSync(dir)) return results;
  for (const entry of readdirSync(dir)) {
    const full = path.join(dir, entry);
    const st = statSync(full);
    if (st.isDirectory()) walk(full, results);
    else results.push(full);
  }
  return results;
}

check('defaults/config.json contains no secret fields', () => {
  const config = readJson('defaults/config.json');
  const badKeys = Object.keys(config).filter(k =>
    /(api_?key|secret|token|password)/i.test(k)
  );
  assert.deepEqual(badKeys, [], `Forbidden key(s) in defaults/config.json: ${badKeys.join(', ')}`);
});

check('package.json and plugin.json versions match and repository is intact', () => {
  const pkg = readJson('package.json');
  const plugin = readJson('plugin.json');
  assert.equal(pkg.version, plugin.version, `Version mismatch: package.json=${pkg.version}, plugin.json=${plugin.version}`);
  assert.ok(pkg.repository, 'package.json must keep its repository field for DeckyHub');
});

check('no forbidden paths or leaked credentials in git-tracked files', () => {
  const tracked = execFileSync('git', ['ls-files'], { cwd: root, encoding: 'utf8' })
    .split('\n')
    .filter(Boolean);

  const forbidden = tracked.filter(f =>
    /(^|\/)(secrets\.json|\.test_data(\/|$)|__pycache__(\/|$))/.test(f)
  );
  assert.deepEqual(forbidden, [], `Forbidden tracked file(s): ${forbidden.join(', ')}`);

  const secretPatterns = [
    ['Groq key', /\bgsk_[0-9A-Za-z]{20,}\b/],
    ['GitHub token', /\bghp_[0-9A-Za-z]{20,}\b/],
    ['GitHub PAT', /\bgithub_pat_[0-9A-Za-z_]{20,}\b/],
    ['Google API key', /\bAIza[0-9A-Za-z_-]{20,}\b/],
    ['OpenRouter key', /\bsk-or-[0-9A-Za-z_-]{20,}\b/],
  ];

  const hits = [];
  for (const rel of tracked) {
    if (/\.(png|jpe?g|gif|ico|webp|woff2?|ttf|onnx|bin|exe|dll|zip|pyc)$/i.test(rel)) continue;
    const full = path.join(root, rel);
    if (!existsSync(full)) continue;
    const text = readFileSync(full, 'utf8');
    for (const [label, regex] of secretPatterns) {
      if (regex.test(text)) hits.push(`${rel} (${label})`);
    }
  }
  assert.deepEqual(hits, [], `Potential leaked credential(s): ${hits.join(', ')}`);
});

check('TypeScript RPC routes match public Plugin async methods in main.py', () => {
  const pyOut = execFileSync(
    'python3',
    [
      '-c',
      [
        'import ast, json, pathlib',
        'tree = ast.parse(pathlib.Path("main.py").read_text())',
        'methods = []',
        'for node in tree.body:',
        '    if isinstance(node, ast.ClassDef) and node.name == "Plugin":',
        '        for item in node.body:',
        '            if isinstance(item, ast.AsyncFunctionDef) and not item.name.startswith("_"):',
        '                methods.append(item.name)',
        'print(json.dumps(sorted(methods)))',
      ].join('\n'),
    ],
    { cwd: root, encoding: 'utf8' }
  );
  const pluginMethods = new Set(JSON.parse(pyOut));
  assert.ok(pluginMethods.size > 0, 'Failed to parse public Plugin async methods from main.py');

  const rpcPath = path.join(root, 'src/utils/rpc.ts');
  assert.ok(existsSync(rpcPath), 'src/utils/rpc.ts must exist');
  const rpcSource = readFileSync(rpcPath, 'utf8');
  const rpcRoutes = [...rpcSource.matchAll(/^\s{2}([a-z][a-z0-9_]*)\s*:\s*\{/gm)].map(m => m[1]);
  assert.ok(rpcRoutes.length > 0, 'No RPC routes found in src/utils/rpc.ts');

  const missingFromPython = rpcRoutes.filter(r => !pluginMethods.has(r));
  assert.deepEqual(
    missingFromPython,
    [],
    `Route(s) in src/utils/rpc.ts missing from Plugin in main.py: ${missingFromPython.join(', ')}`
  );

  const rpcSet = new Set(rpcRoutes);
  const undeclared = [];
  for (const file of walk(path.join(root, 'src'))) {
    if (!/\.(ts|tsx)$/.test(file)) continue;
    const text = readFileSync(file, 'utf8');
    const rel = path.relative(root, file);
    for (const m of text.matchAll(/\b(?:deckyCall|call)(?:<[\s\S]*?>)?\(\s*["']([a-z][a-z0-9_]*)["']/g)) {
      if (!rpcSet.has(m[1])) undeclared.push(`${rel}: ${m[1]}`);
    }
  }
  assert.deepEqual(
    undeclared,
    [],
    `RPC call(s) not declared in src/utils/rpc.ts: ${undeclared.join(', ')}`
  );
});

check('no markdown planning docs inside src/', () => {
  const mdFiles = walk(path.join(root, 'src'))
    .filter(f => f.toLowerCase().endsWith('.md'))
    .map(f => path.relative(root, f));
  assert.deepEqual(mdFiles, [], `Move markdown docs out of src/: ${mdFiles.join(', ')}`);
});

if (failures.length) {
  console.error(`\n${failures.length} invariant check(s) failed.`);
  process.exit(1);
}
console.log('\nAll invariant checks passed.');
