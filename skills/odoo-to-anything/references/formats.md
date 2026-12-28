# Files, formats and commands

Read this before writing a scenario or a runner, or when a command's answer surprises you.

`$SKILL` below is the folder that holds SKILL.md. The CLI needs only Python 3.10+ (standard
library). The recorder for Python code runs under **Odoo's own** Python; the recorder for Odoo's
JavaScript needs Node 22.15 or later.

## Layout inside the target project

```
port/
  port.json              settings (below)
  ledger.json            every rule carrier found in the Odoo source, with its fate
  MAP.md DECISIONS.md GLOSSARY.md RULES.md
  units/<unit>/
    scenario.py | scenario.mjs    how to exercise the original (you write it)
    cases.jsonl                   recorded behaviour (never edit)
    heldout.jsonl                 recorded behaviour kept back for gate (never edit)
    recorded-from.json            what was recorded, from which source, with hashes (never edit)
    last-diff.json last-gate.json written by the CLI
```

### port.json

```json
{
  "schema": "odoo-to-anything/port@1",
  "odoo_version": "20.0",
  "addons_paths": ["/abs/odoo/addons", "/abs/odoo/odoo/addons", "/abs/custom"],
  "modules": ["point_of_sale", "pos_restaurant"],
  "core_sources": ["odoo/tools/float_utils.py", "odoo/addons/base/models/res_currency.py"],
  "runner": ["npx", "tsx", "port/runner.ts"],
  "runner_cwd": "."
}
```

`modules` is the exact set whose combined behaviour is being ported: the module plus every
installed module that extends it. `core_sources` (optional) names single Python or JavaScript files outside those
modules whose functions are ported too, relative to the Odoo root or absolute: rounding lives in `odoo/tools`, currency
in `base`, and scanning a whole module such as `account` for one helper would bury the ledger. Their rows have
the module `core`. `runner_cwd` is relative to the folder that contains `port/`.

## Case line (`cases.jsonl`, `heldout.jsonl`)

One JSON object per line, UTF-8:

```json
{"id":"order_totals-000001","unit":"order_totals","input":{"lines":[]},"output":{"total":15.7}}
{"id":"order_totals-000002","unit":"order_totals","input":{"lines":[]},"error":{"type":"UserError","message":"..."}}
```

Exactly one of `output` or `error`. Values are plain JSON. The recorder refuses what JSON cannot
hold: return ids or chosen fields instead of a recordset. It writes datetimes as Odoo's server
format in UTC (`2026-12-28 09:30:00`), dates as `2026-12-28`, and non-finite floats as
`{"$float":"nan"}` (`"inf"`, `"-inf"`).

## Runner protocol (you write one runner per target, in the target language)

- stdin: one line per case: `{"id","unit","input"}`. The expected result is never sent.
- stdout: one line per case, any order: `{"id","output"}` or `{"id","error":{"type","message"}}`.
- Logs go to stderr. Anything on stdout that is not such a line is a failure, and so is a missing
  or repeated id, or a non-zero exit code.
- An unknown unit answers `{"id","error":{"type":"NotPorted","message":"<unit>"}}`.
- The runner only translates: it calls the same functions the app calls. Logic in the runner
  proves nothing about the app.

## Comparison

Exact by default. Object key order is ignored; array order counts. `false`, `null`, `0`, `""` and
a missing key are all different from each other. Numbers compare by value, so `3` equals `3.0` and
`-0` equals `0` (most targets cannot tell these apart in JSON). Errors compare `type` and `message`.

A scenario can loosen this, and the loosening is stored in the recording and repeated in every
verdict: `FLOAT_TOLERANCE = 1e-9` (absolute below 1, relative above) and `ERROR_COMPARE = "type"`.
Both are the user's decision. An amount that Odoo already rounded never needs a tolerance.

## scenario.py: original code in Python

```python
UNIT = "order_totals"
SOURCES = ["addons/point_of_sale/models/pos_order.py"]   # files whose change makes the recording stale;
                                                         # relative to the Odoo root, or absolute
NEEDS_DB = True          # False: pure functions, no env
USER = "cashier"         # login to run as; None means superuser, which skips access rules
LANG, TZ = "en_US", "UTC"
NOW = "2026-01-15 10:00:00"      # frozen clock, or None
FLOAT_TOLERANCE = 0
ERROR_COMPARE = "type+message"   # or "type"

def fixtures(env):
    """Runs once, as superuser, before all cases. Returns anything; run() receives it."""

def inputs(rng):
    """Yields plain-JSON inputs. rng is a seeded random.Random: hand-picked cases first, then generated."""

def prepare(env, fx, data):
    """Optional: builds the records for one case. An exception here is a broken scenario, not
    behaviour, and stops the recording. What it returns is passed to run() as a fourth argument.
    Both get the same `data` object, and the ORM cache carries over from prepare to run."""

def run(env, fx, data):            # run(env, fx, data, ready) when prepare exists
    """Calls the original and returns plain JSON. With NEEDS_DB = False, env is None."""
```

Only `UNIT`, `SOURCES`, `inputs` and `run` are required.

Record with the database (a throwaway copy, never production):

```sh
OA_SCENARIO=port/units/order_totals/scenario.py OA_THROWAWAY_DB=pos_port \
  <odoo-python> odoo-bin shell -c odoo.conf -d pos_port --no-http < $SKILL/scripts/record_odoo.py
```

Record pure functions:

```sh
<odoo-python> $SKILL/scripts/record_odoo.py --scenario port/units/rounding/scenario.py --odoo-root /abs/odoo
```

`OA_SEED` / `--seed` (default 1) seeds `rng`. The recorder:

- refuses to start unless `OA_THROWAWAY_DB` equals the connected database;
- runs each case in a savepoint, flushes (constraints and stored computes fire there), then rolls
  back; `commit` is blocked and outgoing HTTP through `requests` and SMTP mail are refused;
- runs every case twice and stops on a unit whose answers differ, listing them: make the scenario
  deterministic (freeze `NOW`, sort, drop generated ids) instead of loosening the comparison;
- keeps about one case in five back in `heldout.jsonl`, chosen by a hash of the seed and the input, so that
  another seed holds back other cases, once a unit has 20 or more;
- prints cases, errors by type, distinct outputs, and a warning when over a third of cases throw,
  when none throws, when it ran as superuser, or when cases threw something that is not an answer to a
  user (`ValueError`, `KeyError`, ...), which mostly means a broken setup;
- names an exception by its class name (`UserError`, `ValidationError`, `AccessError`, ...).

Sequences are not transactional, so numbers drawn by `nextval` keep growing: never output them.

## scenario.mjs: original code in Odoo's JavaScript

Much of POS lives only in the browser code. A module that does not touch the DOM or a mounted
component can be recorded in Node:

```js
export const UNIT = "combo_suggestion";
export const SOURCES = ["addons/point_of_sale/static/src/app/models/utils/combo_suggestion.js"];
export const FLOAT_TOLERANCE = 0;
export const ERROR_COMPARE = "type+message";
export const STUBS = { "@web/core/l10n/translation": "export const _t = (s) => s;" };  // optional
export async function fixtures() { return await import("@account/helpers/account_tax"); }
export function* inputs(rng) { /* rng() is a seeded float in [0, 1) */ }
export function run(fx, data) { /* plain JSON */ }
```

```sh
node $SKILL/scripts/record_js.mjs --scenario port/units/combo_suggestion/scenario.mjs \
  --addons /abs/odoo/addons --addons /abs/odoo/odoo/addons --odoo-root /abs/odoo
```

`@module/path` resolves to `<addons>/module/static/src/path.js`, the way Odoo's own bundler does.
A stub replaces the module's source. Stub only the edges (translation, services), never a
module that computes something you compare. State that needs a running POS is recorded in the
browser instead: see [recording.md](recording.md).

## recorded-from.json

```json
{
  "schema": "odoo-to-anything/recording@1", "unit": "order_totals", "recorder": "python",
  "odoo_version": "20.0", "modules": {"point_of_sale": "20.0.1.0.2"},
  "user": "cashier", "seed": 1,
  "float_tolerance": 0, "error_compare": "type+message",
  "counts": {"cases": 80, "heldout": 20, "errors": 12, "distinct_outputs": 71},
  "sha256": {"cases.jsonl": "...", "heldout.jsonl": "...", "scenario": "..."},
  "sources": {"/abs/odoo/addons/point_of_sale/models/pos_order.py": "<sha256>"},
  "warnings": ["ran as superuser"]
}
```

`modules` is every installed module for a database recording, `{}` otherwise.

## Commands

```sh
oa() { python3 "$SKILL/scripts/odoo_to_anything.py" "$@"; }   # run from the folder that contains port/
oa init --version 20.0 --addons <path>... --modules a,b [--runner "npx tsx port/runner.ts"]
oa modules [--add a,b] [--remove c] [--add-core FILE] [--remove-core FILE]   # show or change what is ported
oa extenders <module> [--installed a,b,c | --installed FILE]   # who extends it, and how; works before init
                                        # with --addons and --version; marks the installed ones
oa inventory                           # scan `modules`, write or refresh port/ledger.json
oa ledger [--kind K] [--status S] [--match GLOB] [--limit N] [--json] [--by file|model|kind|module]
oa mark --match GLOB [--kind K] --status STATUS [--unit U] [--reason TEXT] [--approved TEXT] [--write]
oa diff <unit> [--group ID] [--show N] [--json]
oa gate <unit>
oa done                                # the whole port: every row settled, every unit gated
oa selftest                            # proves diff and gate refuse planted wrong ports
```

Exit codes: 0 pass, 1 the check failed, 2 wrong usage or missing files.

### Ledger rows

```json
{"id": "point_of_sale:method:pos.order._compute_prices", "kind": "method", "module": "point_of_sale",
 "model": "pos.order", "name": "_compute_prices", "file": "point_of_sale/models/pos_order.py",
 "line": 519, "detail": "...", "hash": "<sha256 of the source segment>",
 "status": "open", "unit": null, "reason": null, "approved": null}
```

Kinds: `field` (only fields that carry a rule: compute, inverse, search, related, default,
required, domain, ondelete, company_dependent, tracking or a selection), `method`, `constraint`
(`@api.constrains`, `_sql_constraints`, `models.Constraint`, `models.UniqueIndex`), `onchange`,
`ondelete`, `crud` (create, write, unlink, copy, default_get and their variants), `raise` (each user-facing
exception raised, keyed by its method and ordinal), `route`, `access` (a row of `ir.model.access.csv`, or of
`ir.access.csv` from Odoo 20, where `operation` and `domain` replace both the old CSV and
`ir.rule`), `rule` (`ir.rule`, `ir.access` XML records), `cron`, `sequence`,
`parameter`, `automation`, `data` (other data records), `view` (an `invisible`, `readonly`,
`required`, `domain`, `context`, `groups` expression, `attrs`/`states` before 17), `template` (a condition in an OWL or QWeb template: `t-if`, `t-elif`,
`t-att-disabled` and the like), `js` (class
method or exported function) and `js_patch` (`patch(...)` of another module's object).

Statuses:

| Status | Meaning | Needs |
|---|---|---|
| `open` | not decided | |
| `ported` | reproduced in the target | `--unit`, an existing recorded unit that exercises it |
| `server` | still enforced by the Odoo backend the target calls | `--reason` |
| `platform` | Odoo plumbing with no rule in it (widget wiring, logging) | `--reason` |
| `dropped` | the user gave it up | `--reason` and `--approved` with the user's words |

`inventory` keeps statuses when it runs again. A row whose source changed goes back to `open` with
its old status in `was`; a row that vanished from the source is reported and removed.
`mark` prints what it would change and writes only with `--write`.

### What gate checks

1. The recording is intact: file hashes match `recorded-from.json`.
2. The recording is current: each file in `sources` still has its recorded hash.
3. Every case and every held-out case matches.
4. The unit has at least 20 cases and either 5 distinct outcomes, or (a yes/no rule) at least 2, each reached by 5
   cases or more. An error counts as an outcome by its type. A smaller input space needs
   `SMALL_DOMAIN = "<why>"` in the scenario.
5. Some ledger row is `ported` to this unit, and if any of those rows is a `raise`,
   `constraint` or `ondelete`, the recording holds at least one error.
6. The verdict's first line repeats every loosening (`FLOAT_TOLERANCE`, `ERROR_COMPARE`,
   `SMALL_DOMAIN`, recorder warnings).

`done` checks that every unit's last gate passed on the current port, recording and source, and
that no row is `open`. It fails, with the list, otherwise. "Current port" means the runner is run again.
