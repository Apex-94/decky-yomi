// Negative regression tests for scripts/check-invariants.mjs.
const assert = require("node:assert/strict");
const { pathToFileURL } = require("node:url");
const path = require("node:path");

async function main() {
  const mod = await import(pathToFileURL(path.resolve(__dirname, "../scripts/check-invariants.mjs")).href);

  // 1. Recursive secret key detection
  assert.deepEqual(mod.findForbiddenConfigKeys({ ocr_mode: "auto", nested: { enabled: true } }), []);
  assert.deepEqual(mod.findForbiddenConfigKeys({ ai_slm_api_key: "x" }), ["ai_slm_api_key"]);
  assert.deepEqual(mod.findForbiddenConfigKeys({ nested: { api_key: "x" } }), ["nested.api_key"]);
  assert.deepEqual(
    mod.findForbiddenConfigKeys({ providers: [{ name: "a" }, { auth_token: "secret" }] }),
    ["providers[1].auth_token"]
  );

  // 2. RPC signature parity (required arg drift, excess arg, uncategorized method)
  const pyValid = mod.parsePythonPluginMethods(`
class Plugin:
    async def get_settings(self) -> dict:
        return {}
    async def analyze_text(self, raw_text: str, correct_ocr: bool = True) -> dict:
        return {}
    async def helper_only(self) -> None:
        return None
`);
  const tsValid = mod.parseTypeScriptRpcSignatures(`
export interface BackendRPC {
  get_settings: { args: []; returns: Settings };
  analyze_text: { args: [rawText: string, correctOcr?: boolean]; returns: AnalysisResponse };
}
`);
  mod.verifyRpcContract(pyValid, tsValid, { helper_only: "test backend-only" });

  // Adding a required argument in Python must fail verification
  const pyRequiredArg = mod.parsePythonPluginMethods(`
class Plugin:
    async def get_settings(self, required_arg: str) -> dict:
        return {}
`);
  assert.throws(
    () => mod.verifyRpcContract(pyRequiredArg, { get_settings: tsValid.get_settings }, {}),
    /TS allows 0 arg\(s\), but Python requires at least 1/
  );

  // Passing more args from TS than Python accepts must fail verification
  const tsTooMany = mod.parseTypeScriptRpcSignatures(`
export interface BackendRPC {
  get_settings: { args: [extra: string]; returns: Settings };
}
`);
  assert.throws(
    () => mod.verifyRpcContract({ get_settings: pyValid.get_settings }, tsTooMany, {}),
    /TS allows up to 1 arg\(s\), but Python accepts at most 0/
  );

  // Unclassified public Plugin method must fail verification
  assert.throws(
    () => mod.verifyRpcContract(pyValid, tsValid, {}),
    /helper_only.*neither declared in BackendRPC nor listed in BACKEND_ONLY_RPC_METHODS/
  );

  // Modal button type invariant (brace-aware across arrow functions)
  assert.deepEqual(
    mod.findButtonsMissingType('<button type="button" onClick={() => run()}>OK</button>'),
    []
  );
  assert.deepEqual(
    mod.findButtonsMissingType('<button onClick={() => run()}>Save</button>'),
    [1]
  );
  assert.deepEqual(
    mod.findButtonsMissingType('<button ref={(el) => { arr[0] = el; }} type="button">Word</button>'),
    []
  );

  console.log("Invariant negative regression tests passed.");
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
