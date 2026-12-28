#!/usr/bin/env node
// Records what Odoo's own JavaScript does, as language-neutral JSONL (see references/formats.md).
//
//   node record_js.mjs --scenario port/units/x/scenario.mjs --addons /abs/odoo/addons ... --odoo-root /abs/odoo
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";

import { fatal, installOdooLoader } from "./odoo_loader.mjs";

const SCHEMA = "odoo-to-anything/recording@1";
const HELDOUT_MODULUS = 5n;
const HELDOUT_MIN_CASES = 20;

/** Seeded generator returning floats in [0, 1). */
function mulberry32(seed) {
    let state = seed >>> 0;
    return () => {
        state = (state + 0x6d2b79f5) >>> 0;
        let t = state;
        t = Math.imul(t ^ (t >>> 15), t | 1);
        t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
}

/** `value` as plain JSON data with sorted keys, or a fatal error naming the bad path. */
function toJson(value, at, isInput = false, seen = new Set()) {
    if (value === null || typeof value === "boolean" || typeof value === "string") {
        return value;
    }
    if (typeof value === "number") {
        if (Number.isFinite(value)) {
            return value;
        }
        if (isInput) {
            throw fatal(`${at}: inputs must be plain JSON, got ${value}`);
        }
        return { $float: Number.isNaN(value) ? "nan" : value > 0 ? "inf" : "-inf" };
    }
    if (typeof value !== "object") {
        throw fatal(`${at}: JSON cannot hold ${typeof value === "undefined" ? "undefined (use null or leave the key out)" : `a ${typeof value}`}`);
    }
    if (value instanceof String) {
        return String(value);
    }
    if (!isInput) {
        if (value instanceof Date) {
            return value.toISOString().slice(0, 19).replace("T", " ");
        }
        if (globalThis.luxon && value instanceof globalThis.luxon.DateTime) {
            return value.toUTC().toFormat("yyyy-MM-dd HH:mm:ss");
        }
    }
    const proto = Object.getPrototypeOf(value);
    if (!Array.isArray(value) && proto !== Object.prototype && proto !== null) {
        throw fatal(`${at}: JSON cannot hold a ${proto.constructor?.name || "class instance"} (return chosen fields)`);
    }
    if (seen.has(value)) {
        throw fatal(`${at}: circular reference`);
    }
    seen.add(value);
    let result;
    if (Array.isArray(value)) {
        result = Array.from(value, (item, i) => toJson(item, `${at}[${i}]`, isInput, seen));
    } else {
        result = Object.fromEntries(
            Object.keys(value)
                .sort()
                .map((key) => [key, toJson(value[key], `${at}.${key}`, isInput, seen)])
        );
    }
    seen.delete(value);
    return result;
}

const sha256 = (data) => crypto.createHash("sha256").update(data).digest("hex");

// Exceptions that usually mean a broken setup. RangeError or Error may well be the real answer.
const SUSPICIOUS = [TypeError, SyntaxError, EvalError, URIError];

async function runCase(scenario, fixtures, data, loader) {
    let value;
    let failed = null;
    let suspicious = null;
    const parsed = JSON.parse(data);
    const extra = [];
    if (scenario.prepare) {
        try {
            extra.push(await scenario.prepare(fixtures, parsed));
        } catch (error) {
            throw fatal(
                `prepare() failed, so the scenario is broken (this is not behaviour).\n` +
                    `  input ${data.slice(0, 300)}\n  ${error?.stack ?? error}`
            );
        }
    }
    try {
        value = await scenario.run(fixtures, parsed, ...extra);
    } catch (error) {
        // A ReferenceError in Node means a missing browser global, not a business rule.
        if (error?.oaFatal || error?.name === "ReferenceError") {
            throw error;
        }
        failed = {
            type: error?.constructor?.name || error?.name || "Error",
            message: String(error?.message ?? error),
        };
        if (SUSPICIOUS.some((kind) => error instanceof kind)) {
            suspicious = failed.type;
        }
    }
    if (loader.violation) {
        throw loader.violation;
    }
    return { result: failed ? { error: failed } : { output: toJson(value, "output") }, suspicious };
}

function sameAnswer(first, second, errorCompare) {
    if (errorCompare === "type" && first.error && second.error) {
        return first.error.type === second.error.type;
    }
    return JSON.stringify(first) === JSON.stringify(second);
}

function odooVersion(root) {
    const file = path.join(root, "odoo", "release.py");
    const match =
        fs.existsSync(file) &&
        /^version_info\s*=\s*\(\s*['"]?([\w~]+)['"]?\s*,\s*(\d+)/m.exec(fs.readFileSync(file, "utf8"));
    if (!match) {
        throw fatal(`--odoo-root: cannot read the Odoo version from ${file}`);
    }
    return `${match[1]}.${match[2]}`;
}

function hashSources(sources, roots) {
    return Object.fromEntries(
        sources.map((source) => {
            const file = path.isAbsolute(source)
                ? source
                : roots.map((root) => path.resolve(root, source)).find((f) => fs.existsSync(f));
            if (!file || !fs.existsSync(file)) {
                throw fatal(`SOURCES: no such file: ${source}`);
            }
            return [file, sha256(fs.readFileSync(file))];
        })
    );
}

// Files the scenario imports by relative path: changing one makes the recording stale too.
function helperFiles(file, found = new Set()) {
    const text = fs.readFileSync(file, "utf8");
    for (const [, specifier] of text.matchAll(/(?:from|import)\s*\(?\s*["'](\.[^"']+)["']/g)) {
        const helper = path.resolve(path.dirname(file), specifier);
        if (fs.existsSync(helper) && !found.has(helper)) {
            found.add(helper);
            helperFiles(helper, found);
        }
    }
    return [...found];
}

async function record({ scenarioPath, addons, odooRoot, seed }) {
    process.env.TZ = "UTC";
    const loader = installOdooLoader(addons);
    const scenario = await import(pathToFileURL(scenarioPath).href);
    for (const name of ["UNIT", "SOURCES", "inputs", "run"]) {
        if (scenario[name] === undefined) {
            throw fatal(`scenario must export ${name}`);
        }
    }
    const unit = scenario.UNIT;
    const errorCompare = scenario.ERROR_COMPARE ?? "type+message";
    if (!["type", "type+message"].includes(errorCompare)) {
        throw fatal(`ERROR_COMPARE must be "type" or "type+message", got ${errorCompare}`);
    }
    if (scenario.NOW) {
        throw fatal("NOW is not supported in scenario.mjs: pass the date in through the inputs");
    }
    Object.assign(loader.stubs, scenario.STUBS ?? {});
    const version = odooVersion(odooRoot);
    const sources = hashSources([...scenario.SOURCES, ...helperFiles(scenarioPath)], [odooRoot, ...addons]);

    const unique = new Set();
    let index = 0;
    for (const input of scenario.inputs(mulberry32(seed))) {
        unique.add(JSON.stringify(toJson(input, `inputs[${index++}]`, true)));
    }
    const inputs = [...unique];
    if (!inputs.length) {
        throw fatal("inputs() yielded nothing");
    }

    const fixtures = scenario.fixtures ? await scenario.fixtures() : undefined;
    const caseId = (i) => `${unit}-${String(i + 1).padStart(6, "0")}`;
    const results = [];
    const suspicious = {};
    const one = async (i) => {
        try {
            return await runCase(scenario, fixtures, inputs[i], loader);
        } catch (error) {
            error.message = `case ${caseId(i)}, ${error.message}`;
            throw error;
        }
    };
    for (let i = 0; i < inputs.length; i++) {
        const { result, suspicious: kind } = await one(i);
        results.push(result);
        if (kind) {
            suspicious[kind] = (suspicious[kind] ?? 0) + 1;
        }
    }
    // Second pass in reverse order: state leaking from one case to the next shows up.
    const differing = [];
    for (let i = inputs.length - 1; i >= 0; i--) {
        const { result: again } = await one(i);
        if (!sameAnswer(results[i], again, errorCompare)) {
            differing.unshift([i, again]);
        }
    }
    if (differing.length) {
        const lines = [
            `unit ${unit} is not deterministic: ${differing.length} of ${inputs.length} cases answered differently the second time.`,
        ];
        for (const [i, again] of differing.slice(0, 10)) {
            lines.push(
                `  ${caseId(i)} input ${inputs[i].slice(0, 200)}`,
                `    first  ${JSON.stringify(results[i]).slice(0, 300)}`,
                `    second ${JSON.stringify(again).slice(0, 300)}`
            );
        }
        lines.push("Sort, pass dates in as inputs, drop generated ids, and do not mutate the fixtures.");
        throw fatal(lines.join("\n"));
    }

    const split = inputs.length >= HELDOUT_MIN_CASES;
    const files = { "cases.jsonl": [], "heldout.jsonl": [] };
    const errors = {};
    const outputs = new Set();
    for (const [i, data] of inputs.entries()) {
        const line = { id: caseId(i), unit, input: JSON.parse(data), ...results[i] };
        const held = split && BigInt(`0x${sha256(`${seed}\n${data}`)}`) % HELDOUT_MODULUS === 0n;
        files[held ? "heldout.jsonl" : "cases.jsonl"].push(`${JSON.stringify(line)}\n`);
        if (results[i].error) {
            errors[results[i].error.type] = (errors[results[i].error.type] ?? 0) + 1;
        } else {
            outputs.add(JSON.stringify(results[i].output));
        }
    }
    const totalErrors = Object.values(errors).reduce((a, b) => a + b, 0);
    const warnings = [];
    if (totalErrors * 3 > inputs.length) {
        warnings.push(`over a third of cases throw (${totalErrors} of ${inputs.length})`);
    }
    if (!totalErrors) {
        warnings.push("no case throws");
    }
    const kinds = Object.entries(suspicious).sort().map(([type, n]) => `${type} ${n}`).join(", ");
    if (kinds) {
        warnings.push(`cases threw exceptions that are not Odoo's answers to a user (${kinds}): this mostly means a broken setup`);
    }

    const blobs = Object.fromEntries(Object.entries(files).map(([name, lines]) => [name, lines.join("")]));
    const recording = {
        schema: SCHEMA,
        unit,
        recorder: "javascript",
        odoo_version: version,
        modules: {},
        user: null,
        seed,
        float_tolerance: scenario.FLOAT_TOLERANCE ?? 0,
        error_compare: errorCompare,
        counts: {
            cases: files["cases.jsonl"].length,
            heldout: files["heldout.jsonl"].length,
            errors: totalErrors,
            distinct_outputs: outputs.size,
        },
        sha256: {
            ...Object.fromEntries(Object.entries(blobs).map(([name, blob]) => [name, sha256(blob)])),
            scenario: sha256(fs.readFileSync(scenarioPath)),
        },
        sources,
        warnings,
        ...(scenario.SMALL_DOMAIN ? { small_domain: String(scenario.SMALL_DOMAIN) } : {}),
    };
    blobs["recorded-from.json"] = `${JSON.stringify(recording, null, 2)}\n`;

    const folder = path.dirname(scenarioPath);
    const written = [];
    try {
        for (const [name, blob] of Object.entries(blobs)) {
            const target = path.join(folder, name);
            written.push(target);
            fs.writeFileSync(`${target}.tmp`, blob);
        }
        for (const target of written) {
            fs.renameSync(`${target}.tmp`, target); // recorded-from.json goes last
        }
    } finally {
        for (const target of written) {
            fs.rmSync(`${target}.tmp`, { force: true });
        }
    }

    const { counts } = recording;
    const detail = Object.entries(errors).sort().map(([type, n]) => `${type} ${n}`).join(", ");
    console.log(`recorded ${unit}: ${counts.cases} cases + ${counts.heldout} held out (seed ${seed})`);
    console.log(`errors: ${totalErrors}${detail ? ` (${detail})` : ""}`);
    console.log(`distinct outputs: ${counts.distinct_outputs}`);
    for (const warning of warnings) {
        console.log(`warning: ${warning}`);
    }
    console.log(`written to ${folder}`);
}

async function main() {
    const { values } = parseArgs({
        options: {
            scenario: { type: "string" },
            addons: { type: "string", multiple: true },
            "odoo-root": { type: "string" },
            seed: { type: "string" },
        },
    });
    if (!values.scenario || !values.addons || !values["odoo-root"]) {
        console.error("usage: record_js.mjs --scenario FILE --addons DIR [--addons DIR...] --odoo-root DIR [--seed N]");
        process.exit(2);
    }
    const seed = Number(values.seed ?? process.env.OA_SEED ?? 1);
    if (!Number.isInteger(seed)) {
        console.error("record_js: the seed must be an integer");
        process.exit(2);
    }
    await record({
        scenarioPath: path.resolve(values.scenario),
        addons: values.addons,
        odooRoot: path.resolve(values["odoo-root"]),
        seed,
    });
}

main().then(
    () => process.exit(0),
    (error) => {
        console.error(`record_js: nothing written. ${error?.oaFatal ? error.message : error?.stack ?? error}`);
        const missing = error?.name === "SyntaxError" && /module '([^']+)' does not provide an export named '([^']+)'/.exec(error.message);
        if (missing) {
            console.error(
                `"${missing[1]}" has no export "${missing[2]}" here. If it is a stub (your STUBS, or the built-in ` +
                    `@odoo/owl one), add the export to STUBS["${missing[1]}"]; otherwise record this rule in the browser.`
            );
        }
        const browserFile = error?.name === "ReferenceError" && /\/(\w+)\/static\/src\/(.+?)\.js:\d+/.exec(error.stack);
        if (browserFile) {
            console.error(
                `"@${browserFile[1]}/${browserFile[2]}" needs a browser. If it computes nothing you compare, stub it ` +
                    `(or the module that imports it, often "@web/core/l10n/translation") in STUBS; ` +
                    `otherwise record this rule in the browser.`
            );
        }
        process.exit(1);
    }
);
