---
name: odoo-to-anything
description: Port or migrate the business logic of an Odoo module (POS, sale, stock, purchase, account, MRP, HR, loyalty, custom addons, any version) to another language or framework - React, React Native, Next.js, TypeScript, Flutter/Dart, Kotlin, Swift, Go, Rust, .NET, Node - without changing its business rules. Records what the real Odoo does, lists every rule the module carries, and refuses a port that differs. Use it whenever someone wants to convert, rewrite, clone, rebuild, extract or "take the logic out of" an Odoo module or screen, build an app that must behave like Odoo, replace the Odoo POS or backend UI with a custom front end, or check that such a rewrite still computes the same prices, taxes, stock or accounting. Also in Vietnamese - "chuyển đổi module Odoo", "viết lại POS Odoo bằng React", "port nghiệp vụ Odoo". Not for writing or fixing ordinary Odoo modules, or upgrading between Odoo versions.
---

# Port Odoo business logic to anything

The real Odoo gives you the truth; you write the port. Two things go wrong in such a port, and
each has its own tool here:

- **A rule is computed differently** (a cent, a sign, a date). The *recording* catches it: the
  original runs on many inputs, its answers are saved, and `diff` holds the port to them.
- **A rule is missing.** No comparison can catch what nobody ported. The *ledger* catches it: a
  scan of the source lists every place a rule can sit, and each row needs a decision.

Reading the Python and rewriting it from understanding is how both happen, so understanding is
never the proof. A unit is done when `gate` passes, the port when `done` passes, not before.

## Files to read, and when

| File | Read it |
|---|---|
| [references/where-logic-hides.md](references/where-logic-hides.md) | before step 1: the places in Odoo that carry rules, and how overrides combine |
| [references/formats.md](references/formats.md) | before the first scenario or runner: file formats, runner protocol, all commands |
| [references/recording.md](references/recording.md) | before each scenario: throwaway database, fixtures, choosing inputs, browser code |
| [references/semantics.md](references/semantics.md) | before writing port code: rounding, false/null, dates, ORM behaviour and their equivalents |
| [references/architecture.md](references/architecture.md) | at step 2: keep the Odoo backend or not, the sync contract, offline |
| [references/targets/](references/targets/) | the file for the target: `react.md`, `react-native.md`, `other.md` |
| [references/domains/pos.md](references/domains/pos.md) | when porting Point of Sale: map of its rules and port order |

`$SKILL` is this folder. Below, `oa` stands for `python3 "$SKILL/scripts/odoo_to_anything.py"`, run from the
folder that holds `port/`. If something looks off with the tools themselves, `oa selftest` checks that they
still refuse planted wrong ports.

## 1. Pin the source and scan it

The behaviour being ported is that of one Odoo version with one set of modules, because installed
modules override each other. "The POS module" alone does not say what a cash payment does.

1. Find the version, the addons paths and the **installed** modules. Best from the live database
   (`SELECT name, latest_version FROM ir_module_module WHERE state = 'installed'`), read-only.
   Many `pos_*` modules install themselves (`auto_install`), so a list made from memory is short.
2. `oa extenders <module> --addons ... --version ... --installed <list>` marks the installed modules that extend it.
   `oa init` with the module and all of those. Rules in Odoo's own library (rounding in
   `odoo/tools/float_utils.py`, currency in `base`) go in as single files with
   `oa modules --add-core <file>`; do not add a whole module for one helper.
3. `oa inventory` writes `port/ledger.json`. Read its summary: files it could not scan are yours to
   read by hand. A big module gives thousands of rows (POS about 5,000), so work by area:
   `oa ledger --by file` shows where they are, and whole files usually share one fate (payment terminals,
   backend settings, reports). Settle those areas with the user in step 2, the rest unit by unit.
4. Check the licence of each module (`license` in its manifest) and tell the user what you found. A
   port made from the source is normally a derived work: Odoo Community is LGPL-3, many OCA modules
   are AGPL-3 (reaches users over a network), and Odoo Enterprise and OPL-1 modules are proprietary. For
   Enterprise or OPL-1 code, ask the user to confirm that they have the right before porting it.
   This is a fact to raise, not legal advice.

## 2. Settle the decisions with the user, then stop

Facts are yours to find; decisions are theirs. Ask in one round, each with your recommendation:

- **Who enforces the rules afterwards?** Odoo stays as the backend and the port is a new front
  end (recommended when they already run Odoo: accounting, stock and closing stay where they are),
  or the port stands alone. This decides how much of the ledger must be ported at all: see
  architecture.md.
- **Scope**: which flows are in the first release. Offer a list from the ledger, not a blank page.
- **Dropped on purpose**: payment terminals, printers, country modules, loyalty and so on. Each
  needs their explicit yes, and `mark --status dropped --approved "<their words>"` keeps it.
- **Target**: framework, language, platforms, offline or not, currencies, languages.
- **Equivalence**: exact amounts (recommended, and achievable), error texts the same or only the
  same kind of error, and which visible behaviour may differ (layout yes, rules no).

Write the answers to `port/DECISIONS.md` (context, decision, consequences; numbered, never
renumbered), domain words to `port/GLOSSARY.md` (`pos.order.line.qty` → `OrderLine.qty`, the
meaning, the sign convention), and the ordered list of units with their state to `port/MAP.md`,
which is where the next session starts. **Wait for approval of the unit list and the first unit.**

A unit is a rule a person can name and a scenario can exercise: "order totals", "refund limits",
"change with cash rounding". Leaves first: rounding, then taxes, then line totals, then order
totals, then payment. A whole model is too big; a single helper called only by one unit is too small.

If the user is away and told you to go on, take the recommendations, mark them `assumed` in
DECISIONS.md, drop nothing, and list them first in your report.

## 3. Port one unit

Repeat for each unit, in this order. The recording comes before the port so that the code cannot
shape what is considered correct.

1. **Resolve the effective behaviour.** `oa ledger --match '*<method>*'` shows every module that
   touches it. Read them in load order, including the JavaScript: POS computes most things in the
   browser and again on the server, and the two are separate originals.
2. **Write the scenario** (`port/units/<unit>/scenario.py` or `.mjs`) that calls the original, and
   record it against a throwaway database. Read the recorder's summary: a unit where most cases
   throw, where errors are Python's rather than Odoo's, where no case throws though the ledger has `raise` rows, or where outputs hardly vary, is not
   exercising the rule. Fix the scenario before porting.
3. **Write the port** as plain functions in a core package with no UI, network, storage or clock
   in it. This is what makes one port serve React and React Native, and what lets the runner call the
   very code the app calls. Follow semantics.md for every number, date and empty value.
4. **Hook the unit into the runner** (one runner per project; it only translates JSON).
5. `oa diff <unit>` until every case matches. Fix the largest group first. The first differing
   path and the likely cause are named; compare with the original's code at that point rather than
   adjusting until it is green.
6. **Settle its ledger rows** with `mark`: `ported --unit`, `server`, `platform` or `dropped`.
   Read each row before marking it; a glob over fifty rows you have not read removes the only
   protection against a missing rule.
7. `oa gate <unit>`, then a **fresh pair of eyes**: another agent, given the original source, the
   port, the scenario and the gate output but not your reasoning, answers "what does the original do
   that no case checks?". Each answer becomes a new input in the scenario or a fix.
8. Report and stop at the checkpoints agreed in step 2.

When three changes in a row gain no matching case, stop guessing: show the user the remaining
differences, or reread the override chain. Usually an installed module nobody listed is involved.

### What keeps the proof honest

- **Port the behaviour, oddities included.** Odoo has some (refund lines store positive amounts;
  the front end and the back end round cash separately). If one looks like a bug, port it, note it
  in MAP.md, and raise it. Fixing while porting makes a regression look like an improvement.
- **The recording is only ever produced by the recorder.** Never edit `cases.jsonl`, invent an
  expected value, or copy one from an Odoo test: some of those tests are skipped and assert old
  behaviour. Tests are a good source of *inputs*.
- **Do not open `heldout.jsonl`.** It is the only check on cases you did not work from, and `gate` tells you how
  many fail and where. Once someone has read it, or it has failed, record again with another seed.
- **Loosening is the user's call**: a float tolerance, comparing only error types, a small domain,
  dropping a rule. When a verdict carries one, repeat it in your report.
- Corrections from the user go into `port/RULES.md` at once, one sentence each. Read that file
  before every unit.

## 4. Build the app around the core

Only after the units a screen needs have passed. The UI calls the core and shows what it returns:
no price, tax, total, discount or permission is computed in a component. Then follow the target
file for state, offline storage, sync and native parts.

Rules also live in Odoo's views (`invisible`, `readonly`, `required`, domains, groups). They are in the ledger as
`view` rows: turn them into named functions in the core (`canEditPrice(order, user)`), not into
conditions scattered over JSX.

Check whole flows against the real Odoo, not only units: sell, pay, sync, refund, close the
session, then compare what both sides stored. With Odoo as the backend, send the port's payload to
the throwaway database through the real entry point and record what it stored; that is a unit too,
and the one that catches wrong field names, signs and commands.

## 5. Finish

`oa done` runs every gate again and fails while any ledger row is open. Then report, in the
user's language:

- units ported, cases matched (held-out included), loosenings in force;
- what stays on the server, what was dropped and in whose words;
- oddities found in the original and kept;
- what was never checked: hardware, terminals, concurrency, performance, screens nobody opened.

If `done` does not pass, say so and list what is open. A partial port with an honest list is
useful; one reported as complete is how a shop ends up a cent off on every receipt.

## Several Odoo versions

A recording is the truth about **one** version with one set of modules. Versions differ in rules, not
only in names. Example, `pos.order._get_rounded_amount` with "round only cash" at 0.05: for an order of 10.03 with 5.01
paid by card and the rest in cash, 18.0 rounds the whole amount (10.05), 20.0 only the part left for cash (10.01).
Even inside 20.0, `action_pos_order_paid` still rounds the whole and accepts 10.01 through its tolerance. Never answer for a version from another version's source or from memory.

- **Upgrade** (19 to 20): keep the old recording for comparison, point `port.json` at the new source, run
  `inventory` (changed rows reopen, new ones appear), record the units whose sources changed with the *same
  scenario*, then `diff`. The mismatches are what the upgrade changed; show them to the user before
  changing the port.
- **Supporting both at once**: one project folder with its own `port/` per version, one shared core. Where a
  recording proves a difference, the core takes the rule as an argument
  (`cashRounding: "whole" | "cashPart"`) chosen from the server's version, and both runners must pass.
  Do not scatter version checks through the code, and do not add one without a recorded difference.
- `references/domains/*.md` name the version they were read from. Confirm them in yours.
