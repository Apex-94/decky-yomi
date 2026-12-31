// Mechanical checks for repository invariants and the TS <-> Python RPC contract.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const FORBIDDEN_CONFIG_KEY_RE = /(api_?key|secret|token|password)/i;

// Public async methods on Plugin (main.py) intentionally not exposed to src/ yet
// (used by backend workers, CLI/simulator tooling, or legacy helpers).
export const BACKEND_ONLY_RPC_METHODS = {
  capture_screen: 'called by backend capture pipeline / tests',
  get_cached_game_roi: 'used by ROI cache tests / diagnostics',
  get_install_progress: 'polled internally / legacy status endpoint',
  get_latest_result: 'used by backend / simulator inspection',
  lookup_custom_dict: 'used by worker / dictionary pipeline',
  lookup_word: 'used by worker / backend analysis pipeline',
  reset_game_roi: 'used by ROI cache tests / diagnostics',
  run_ocr: 'called by isolated OCR worker / benchmark scripts',
  segment_text: 'used by worker / backend analysis pipeline',
  start_trackpad_selection: 'reserved backend helper',
};

export function findForbiddenConfigKeys(value, prefix = '') {
  const bad = [];
  if (Array.isArray(value)) {
    value.forEach((item, idx) => {
      bad.push(...findForbiddenConfigKeys(item, `${prefix}[${idx}]`));
    });
  } else if (value && typeof value === 'object') {
    for (const [key, nested] of Object.entries(value)) {
      const fullKey = prefix ? `${prefix}.${key}` : key;
      if (FORBIDDEN_CONFIG_KEY_RE.test(key)) bad.push(fullKey);
      bad.push(...findForbiddenConfigKeys(nested, fullKey));
    }
  }
  return bad;
}

export function parsePythonPluginMethods(pySource) {
  const pyOut = execFileSync(
    'python3',
    [
      '-c',
      [
        'import ast, json, sys',
        'tree = ast.parse(sys.stdin.read())',
        'methods = {}',
        'for node in tree.body:',
        '    if isinstance(node, ast.ClassDef) and node.name == "Plugin":',
        '        for item in node.body:',
        '            if isinstance(item, ast.AsyncFunctionDef) and not item.name.startswith("_"):',
        '                args = [a.arg for a in item.args.args if a.arg != "self"]',
        '                n_def = len(item.args.defaults)',
        '                methods[item.name] = {"minArgs": len(args) - n_def, "maxArgs": len(args), "args": args}',
        'print(json.dumps(methods, sort_keys=True))',
      ].join('\n'),
    ],
    { input: pySource, encoding: 'utf8' }
  );
  return JSON.parse(pyOut);
}

function splitTopLevelTuple(tupleBody) {
  const parts = [];
  let current = '';
  let depth = 0;
  for (const ch of tupleBody) {
    if (ch === '[' || ch === '{' || ch === '(' || ch === '<') depth++;
    else if (ch === ']' || ch === '}' || ch === ')' || ch === '>') depth = Math.max(0, depth - 1);
    else if (ch === ',' && depth === 0) {
      if (current.trim()) parts.push(current.trim());
      current = '';
      continue;
    }
    current += ch;
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

export function parseTypeScriptRpcSignatures(rpcSource) {
  const match = rpcSource.match(/export\s+interface\s+BackendRPC\s*\{([\s\S]*?)\n\}/);
  assert.ok(match, 'Could not find export interface BackendRPC in src/utils/rpc.ts');
  const body = match[1];
  const signatures = {};
  const entryRe = /^\s{2}([a-z][a-z0-9_]*)\s*:\s*\{/gm;
  let m;
  while ((m = entryRe.exec(body)) !== null) {
    const name = m[1];
    let depth = 1;
    let i = m.index + m[0].length;
    while (i < body.length && depth > 0) {
      if (body[i] === '{') depth++;
      else if (body[i] === '}') depth--;
      i++;
    }
    const block = body.slice(m.index + m[0].length, i - 1);
    const argsMatch = block.match(/\bargs\s*:\s*\[([\s\S]*?)\]/);
    assert.ok(argsMatch, `BackendRPC.${name} must declare an args tuple`);
    const parts = splitTopLevelTuple(argsMatch[1]);
    const minArgs = parts.filter(p => !/^[A-Za-z0-9_]+\?\s*:/.test(p)).length;
    signatures[name] = { minArgs, maxArgs: parts.length };
  }
  return signatures;
}

export function verifyRpcContract(pyMethods, tsSignatures, backendOnly = BACKEND_ONLY_RPC_METHODS) {
  const errors = [];
  const tsRoutes = Object.keys(tsSignatures);
  if (tsRoutes.length === 0) errors.push('No RPC routes found in BackendRPC');

  for (const route of tsRoutes) {
    const py = pyMethods[route];
    const ts = tsSignatures[route];
    if (!py) {
      errors.push(`TS route "${route}" is missing from Plugin in main.py`);
      continue;
    }
    if (route in backendOnly) {
      errors.push(`Route "${route}" is in BackendRPC and should be removed from BACKEND_ONLY_RPC_METHODS`);
    }
    if (ts.minArgs < py.minArgs) {
      errors.push(
        `RPC signature mismatch for "${route}": TS allows ${ts.minArgs} arg(s), but Python requires at least ${py.minArgs} (${py.args.join(', ')})`
      );
    }
    if (ts.maxArgs > py.maxArgs) {
      errors.push(
        `RPC signature mismatch for "${route}": TS allows up to ${ts.maxArgs} arg(s), but Python accepts at most ${py.maxArgs} (${py.args.join(', ')})`
      );
    }
  }

  for (const pyName of Object.keys(pyMethods).sort()) {
    if (!(pyName in tsSignatures) && !(pyName in backendOnly)) {
      errors.push(
        `Public Plugin method "${pyName}" is neither declared in BackendRPC nor listed in BACKEND_ONLY_RPC_METHODS`
      );
    }
  }

  for (const name of Object.keys(backendOnly)) {
    if (!(name in pyMethods)) {
      errors.push(`BACKEND_ONLY_RPC_METHODS entry "${name}" no longer exists on Plugin in main.py`);
    }
  }

  if (errors.length) {
    throw new Error(errors.join('\n  '));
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

export function findButtonsMissingType(source) {
  const missing = [];
  let pos = 0;
  while (pos < source.length) {
    const idx = source.indexOf('<button', pos);
    if (idx === -1) break;
    const nextChar = source[idx + 7];
    if (nextChar && /[A-Za-z0-9_$]/.test(nextChar)) {
      pos = idx + 7;
      continue;
    }
    let i = idx + 7;
    let depth = 0;
    let quote = null;
    while (i < source.length) {
      const ch = source[i];
      if (quote) {
        if (ch === '\\') {
          i += 2;
          continue;
        }
        if (ch === quote) quote = null;
      } else if (ch === '"' || ch === "'" || ch === '`') {
        quote = ch;
      } else if (ch === '{') {
        depth++;
      } else if (ch === '}') {
        depth = Math.max(0, depth - 1);
      } else if (ch === '>' && depth === 0) {
        break;
      }
      i++;
    }
    const tag = source.slice(idx, i + 1);
    if (!/\btype\s*=/.test(tag)) {
      missing.push(source.slice(0, idx).split('\n').length);
    }
    pos = i + 1;
  }
  return missing;
}

function runCli() {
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

  check('defaults/config.json contains no secret fields (recursive)', () => {
    const config = readJson('defaults/config.json');
    const badKeys = findForbiddenConfigKeys(config);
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

  check('TypeScript RPC routes and signatures match Plugin in main.py', () => {
    const pySource = readFileSync(path.join(root, 'main.py'), 'utf8');
    const rpcSource = readFileSync(path.join(root, 'src/utils/rpc.ts'), 'utf8');
    const pyMethods = parsePythonPluginMethods(pySource);
    const tsSignatures = parseTypeScriptRpcSignatures(rpcSource);
    assert.ok(Object.keys(pyMethods).length > 0, 'Failed to parse public Plugin async methods from main.py');
    verifyRpcContract(pyMethods, tsSignatures);

    const rpcSet = new Set(Object.keys(tsSignatures));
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

  check('overlay <button> elements inside ModalRoot form declare explicit type', () => {
    const overlayFiles = [
      'src/components/InGameOverlay.tsx',
      'src/components/GrammarDetail.tsx',
      'src/components/KanjiDetail.tsx',
    ];
    const offending = [];
    for (const rel of overlayFiles) {
      const full = path.join(root, rel);
      if (!existsSync(full)) continue;
      const lines = findButtonsMissingType(readFileSync(full, 'utf8'));
      if (lines.length) offending.push(`${rel}: line(s) ${lines.join(', ')}`);
    }
    assert.deepEqual(offending, [], `Missing type="button" on: ${offending.join('; ')}`);
  });

  if (failures.length) {
    console.error(`\n${failures.length} invariant check(s) failed.`);
    process.exit(1);
  }
  console.log('\nAll invariant checks passed.');
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  runCli();
}
