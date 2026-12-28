// record_js.mjs against a synthetic Odoo tree: no Odoo needed. Run: node --test scripts/tests/test_record_js.mjs
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const RECORDER = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "record_js.mjs");

const HEAD = `
import { OFFSET } from "./helper.mjs";
export const UNIT = "mini";
export const SOURCES = ["addons/mini/static/src/calc.js"];
export async function fixtures() { return await import("@mini/calc"); }
export function* inputs() { for (let i = 0; i < 60; i++) yield i; }
`;
const RUN = `export function run(fx, data) { return fx.double(data) + OFFSET; }\n`;

function tree(t) {
    const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "oa-js-")));
    t.after(() => fs.rmSync(base, { recursive: true, force: true }));
    const write = (file, text) => {
        fs.mkdirSync(path.dirname(path.join(base, file)), { recursive: true });
        fs.writeFileSync(path.join(base, file), text);
    };
    write("odoo_root/odoo/release.py", "version_info = (99, 0, 0, 'final', 0, '')\n");
    write("odoo_root/addons/mini/static/src/factor.js", "export const FACTOR = 2;\n");
    write(
        "odoo_root/addons/mini/static/src/calc.js",
        'import { FACTOR } from "./factor";\nexport const double = (x) => x * FACTOR;\n'
    );
    const unit = path.join(base, "port", "units", "mini");
    write("port/units/mini/helper.mjs", "export const OFFSET = 1;\n");
    const read = (name) => fs.readFileSync(path.join(unit, name), "utf8");
    return {
        unit,
        read,
        lines: (name) => read(name).split("\n").filter(Boolean).map((line) => JSON.parse(line)),
        recorded: () => JSON.parse(read("recorded-from.json")),
        record(scenario, seed = 1) {
            write("port/units/mini/scenario.mjs", scenario);
            const root = path.join(base, "odoo_root");
            return spawnSync(
                process.execPath,
                [RECORDER, "--scenario", path.join(unit, "scenario.mjs"), "--addons", path.join(root, "addons"),
                    "--odoo-root", root, "--seed", String(seed)],
                { encoding: "utf8", timeout: 120_000 }
            );
        },
    };
}

test("records and lists the helper file in sources", (t) => {
    const project = tree(t);
    const done = project.record(HEAD + RUN);
    assert.equal(done.status, 0, done.stderr);
    assert.equal(project.lines("cases.jsonl").length + project.lines("heldout.jsonl").length, 60);
    assert.equal(project.recorded().odoo_version, "99.0");
    assert.deepEqual(Object.keys(project.recorded().sources).map((f) => path.basename(f)).sort(), [
        "calc.js",
        "helper.mjs",
    ]);
});

test("held-out selection depends on the seed", (t) => {
    const project = tree(t);
    const held = [1, 1, 2].map((seed) => {
        assert.equal(project.record(HEAD + RUN, seed).status, 0);
        return project.lines("heldout.jsonl").map((c) => c.input);
    });
    assert.deepEqual(held[0], held[1]);
    assert.notDeepEqual(held[0], held[2]);
});

test("the result of prepare is the last argument of run", (t) => {
    const project = tree(t);
    const done = project.record(
        HEAD +
            "export async function prepare(fx, data) { return data * 10; }\n" +
            "export function run(fx, data, ready) { return ready + OFFSET; }\n"
    );
    assert.equal(done.status, 0, done.stderr);
    for (const c of project.lines("cases.jsonl")) {
        assert.equal(c.output, c.input * 10 + 1);
    }
});

test("a failing prepare writes nothing", (t) => {
    const project = tree(t);
    const done = project.record(HEAD + RUN + 'export function prepare() { throw new Error("no journal"); }\n');
    assert.notEqual(done.status, 0);
    assert.match(done.stderr, /prepare\(\) failed/);
    assert.match(done.stderr, /input 0/);
    assert.match(done.stderr, /no journal/);
    assert.ok(!fs.existsSync(path.join(project.unit, "cases.jsonl")));
});

test("nondeterminism is refused", (t) => {
    const project = tree(t);
    const done = project.record(HEAD + "export function run() { return Math.random(); }\n");
    assert.notEqual(done.status, 0);
    assert.match(done.stderr, /not deterministic/);
    assert.ok(!fs.existsSync(path.join(project.unit, "cases.jsonl")));
});

test("warns about setup exceptions only", (t) => {
    const project = tree(t);
    const done = project.record(
        HEAD +
            "export function run(fx, data) {\n" +
            "  if (data % 10 === 0) return null.x;\n" +
            '  if (data % 10 === 1) throw new RangeError("a real answer");\n' +
            "  return data;\n}\n"
    );
    assert.equal(done.status, 0, done.stderr);
    const warnings = project.recorded().warnings.join(" ");
    assert.match(warnings, /\(TypeError 6\)/);
    assert.doesNotMatch(warnings, /RangeError/);
});
