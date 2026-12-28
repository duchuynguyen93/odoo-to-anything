// Loads Odoo's front-end modules (static/src) in plain Node, the way Odoo's bundler resolves them.
// Needs Node 22.15+ (module.registerHooks).
import fs from "node:fs";
import nodeModule from "node:module";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath, pathToFileURL } from "node:url";

const STUB_SCHEME = "oa-stub:";
const OWL = "@odoo/owl";

/** An error that means the recording is impossible, not that Odoo rejected an input. */
export function fatal(message) {
    const error = new Error(message);
    error.oaFatal = true;
    return error;
}

/**
 * Register the hooks. `stubs` of the returned object is read at each import, so fill it
 * after loading the scenario and before the scenario imports from the addons.
 */
export function installOdooLoader(addonsDirs) {
    if (!nodeModule.registerHooks) {
        throw fatal(`Node 22.15 or later is required, this is ${process.version}`);
    }
    const addons = addonsDirs.map((dir) => fs.realpathSync(path.resolve(dir)));
    const state = { stubs: {}, violation: null };
    globalThis.__oaOwlViolation = (name) => {
        state.violation = fatal(
            `@odoo/owl stub: "${name}" needs a real Owl runtime. Record this rule in the browser, ` +
                `or provide STUBS["@odoo/owl"] in the scenario.`
        );
        return state.violation;
    };

    const owlSource = buildOwlStub(addons);
    nodeModule.registerHooks({
        resolve(specifier, context, nextResolve) {
            if (Object.hasOwn(state.stubs, specifier)) {
                return found(STUB_SCHEME + specifier);
            }
            if (specifier === OWL) {
                return found(STUB_SCHEME + OWL);
            }
            const parent = context.parentURL?.startsWith("file:")
                ? fileURLToPath(context.parentURL)
                : null;
            let file = null;
            const alias = /^@([\w-]+)\/(.+)$/.exec(specifier);
            const addon = alias && addons.find((dir) => isDir(path.join(dir, alias[1], "static", "src")));
            if (addon) {
                file = jsFile(path.join(addon, alias[1], "static", "src", alias[2]));
            } else if (specifier.startsWith(".") && parent && insideAddons(addons, parent)) {
                file = jsFile(path.resolve(path.dirname(parent), specifier));
            }
            if (file) {
                const canonical = canonicalName(addons, file);
                if (canonical && Object.hasOwn(state.stubs, canonical)) {
                    return found(STUB_SCHEME + canonical);
                }
                return found(pathToFileURL(file).href);
            }
            try {
                return nextResolve(specifier, context);
            } catch {
                throw fatal(
                    `cannot resolve "${specifier}"${parent ? ` imported by ${parent}` : ""}. ` +
                        `Check --addons, or stub it: export const STUBS = { ${JSON.stringify(specifier)}: "export const ..." }; ` +
                        `(STUBS apply to imports made inside fixtures(), not to the scenario's static imports)`
                );
            }
        },
        load(url, context, nextLoad) {
            if (url.startsWith(STUB_SCHEME)) {
                const name = url.slice(STUB_SCHEME.length);
                const source = Object.hasOwn(state.stubs, name) ? state.stubs[name] : owlSource;
                return { format: "module", source, shortCircuit: true };
            }
            if (url.startsWith("file:") && url.endsWith(".js")) {
                const file = fileURLToPath(url);
                if (insideAddons(addons, file)) {
                    return { format: "module", source: fs.readFileSync(file, "utf8"), shortCircuit: true };
                }
            }
            return nextLoad(url, context);
        },
    });
    loadLuxon(addons);
    return state;
}

function found(url) {
    return { url, shortCircuit: true };
}

function isDir(file) {
    return fs.statSync(file, { throwIfNoEntry: false })?.isDirectory() ?? false;
}

function jsFile(base) {
    for (const candidate of [base, `${base}.js`, path.join(base, "index.js")]) {
        if (fs.statSync(candidate, { throwIfNoEntry: false })?.isFile()) {
            return fs.realpathSync(candidate);
        }
    }
    return null;
}

function insideAddons(addons, file) {
    return addons.some((dir) => file.startsWith(dir + path.sep));
}

function canonicalName(addons, file) {
    for (const dir of addons) {
        const parts = path.relative(dir, file).split(path.sep);
        if (parts[0] !== ".." && parts[1] === "static" && parts[2] === "src") {
            return `@${parts[0]}/${parts.slice(3).join("/").replace(/\.js$/, "")}`;
        }
    }
    return null;
}

function libFile(addons, relative) {
    return addons.map((dir) => path.join(dir, "web", "static", "lib", relative)).find((f) => fs.existsSync(f));
}

function loadLuxon(addons) {
    const file = libFile(addons, path.join("luxon", "luxon.js"));
    if (file) {
        // The bundled file is a script declaring `var luxon`.
        globalThis.luxon = vm.runInThisContext(`${fs.readFileSync(file, "utf8")}\n;luxon`, { filename: file });
    }
}

// Only identity-like helpers work. Everything else loads (so that `class X extends Component`
// at module level is fine) and throws when called.
function buildOwlStub(addons) {
    const names = new Set(
        ("App Component ErrorBoundary EventBus OwlError Plugin Portal Registry Resource STATUS Scope Suspense " +
            "TemplateSet __info__ blockDom batched loadFile mount status useState useRef useEnv " +
            "useSubEnv useChildSubEnv useComponent useEffect useExternalListener onWillStart onMounted " +
            "onWillUpdateProps onWillPatch onPatched onWillUnmount onWillDestroy onWillRender onRendered " +
            "onError whenReady validate validateType props useLayoutEffect").split(" ")
    );
    const file = libFile(addons, path.join("owl", "owl.js"));
    if (file) {
        const source = fs.readFileSync(file, "utf8");
        const block = /__export\(index_exports, \{([\s\S]*?)\}\);/.exec(source);
        for (const match of block?.[1].matchAll(/^\s*(\w+):/gm) ?? []) {
            names.add(match[1]);
        }
        for (const match of source.matchAll(/^\s*exports\.(\w+) =/gm)) {
            names.add(match[1]);
        }
    }
    const real = {
        markup: `export function markup(value, ...rest) {
            return new String(value && value.raw ? String.raw(value, ...rest) : value);
        }`,
        xml: `export function xml(strings, ...rest) { return String.raw(strings, ...rest); }`,
        reactive: `export function reactive(target) { return target; }`,
        proxy: `export function proxy(target) { return target; }`,
        markRaw: `export function markRaw(target) { return target; }`,
        toRaw: `export function toRaw(target) { return target; }`,
        EventBus: `export class EventBus extends EventTarget {
            trigger(name, payload) { this.dispatchEvent(new CustomEvent(name, { detail: payload })); }
        }`,
        Component: `export class Component { constructor() { fail("Component"); } }`,
        // Prop type declarations (Owl 3) run at module level and compute nothing.
        t: `export const t = declaration;`,
        types: `export const types = declaration;`,
    };
    const lines = [
        `function fail(name) { throw globalThis.__oaOwlViolation(name); }`,
        `const declaration = new Proxy(function () {}, { get: (o, key) => (key === Symbol.toPrimitive ? () => "type" : declaration), apply: () => declaration });`,
        ...Object.values(real),
    ];
    for (const name of names) {
        if (!Object.hasOwn(real, name)) {
            lines.push(`export function ${name}() { fail(${JSON.stringify(name)}); }`);
        }
    }
    return lines.join("\n");
}
