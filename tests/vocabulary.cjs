// Exercise the same sense selection and RPC payload used by both React views.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const ts = require("typescript");

const source = fs.readFileSync(require.resolve("../src/utils/vocabulary.ts"), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
});
let payload;
let saved = false;
async function call(route, ...args) {
  assert.equal(route, "save_word");
  payload = args;
  return { saved, error: saved ? undefined : "Database unavailable" };
}
const api = {};
vm.runInNewContext(outputText, {
  exports: api,
  require: name => {
    assert.equal(name, "./diagnostics");
    return { call };
  },
});

async function main() {
  const { result, surface, headword, reading, senseIndex = 0 } = JSON.parse(fs.readFileSync(0, "utf8"));
  const word = result.words.find(w => w.word.surface === surface);
  const matching = api.senseChoices(word).filter(c => c.entry.headword === headword && c.entry.reading === reading);
  const choice = matching[senseIndex];
  assert.ok(choice, "Requested dictionary sense must be selectable");
  const expectedMeaning = choice.sense.glosses.join(", ");
  const expectedPos = choice.sense.pos?.length ? choice.sense.pos.join(", ") : choice.word.pos;
  await assert.rejects(api.saveSenseChoice(choice, result.raw_text), /Database unavailable/);
  saved = true;
  await api.saveSenseChoice(choice, result.raw_text);
  assert.equal(payload[0], headword);
  assert.equal(payload[1], reading);
  assert.equal(payload[2], expectedMeaning);
  assert.equal(payload[3], expectedPos);
  assert.equal(payload[4], result.raw_text);
  process.stdout.write(JSON.stringify(payload));
}
main().catch(error => { console.error(error); process.exitCode = 1; });
