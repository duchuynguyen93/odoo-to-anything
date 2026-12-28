# Recording what Odoo really does

A recording is as good as its inputs and as honest as its setup. Formats and commands are in
[formats.md](formats.md); this file is about getting a scenario right.

## Contents
- [Throwaway database](#throwaway-database)
- [Four ways to reach the original](#four-ways-to-reach-the-original)
- [Reproduce the real caller](#reproduce-the-real-caller)
- [Fixtures](#fixtures)
- [Choosing inputs](#choosing-inputs)
- [Browser code that needs a running POS](#browser-code-that-needs-a-running-pos)
- [When the recorder complains](#when-the-recorder-complains)

## Throwaway database

Never record against production. Use, in order of preference:

1. A **copy of the user's database**, restored under a new name on a local PostgreSQL. It carries their settings,
   Studio fields and access rules. It also carries personal data: keep it local, do not put names, phones
   or emails into inputs, and delete it at the end. Neutralise it so that crons, mail and payment
   providers are off (`odoo-bin neutralize -d <db>`, or restore with `--neutralize`; Odoo 16 and later).
2. A **new database** with exactly the installed modules: `odoo-bin -c <conf> -d pos_port -i <modules>
   --stop-after-init --no-http`. Good for standard behaviour, blind to local customisations: say so.

Ask before creating databases on a server that is not the user's own machine. The recorder rolls
everything back and refuses a database you did not name in `OA_THROWAWAY_DB`, but sequences move,
files may reach the filestore, and a raw SQL `COMMIT` would get through.

## Four ways to reach the original

| The rule is in | Use |
|---|---|
| A Python function without records (`float_round`) | `scenario.py`, `NEEDS_DB = False` |
| A model method, constraint, compute, access rule | `scenario.py` with the database |
| JavaScript with plain arguments (`account_tax.js`, `combo_suggestion.js`) | `scenario.mjs` |
| JavaScript bound to a running POS | the browser, below |

## Reproduce the real caller

Calling the right method in a state it never sees records something true and useless. Find who calls it
and set up what is already true at that moment.

Example from 20.0: `pos.order._compute_prices` decides whether an order is a refund from `amount_total`, which it
then writes. Called on a negative order created with `amount_total = 0`, it answers with
`amount_difference = 22.0` the first time and `-22.0` the second. In real use the browser has already sent a negative
`amount_total`. So the scenario must create the order with the amounts a client sends, or better, go through
`sync_from_ui`, the entry point the client uses.

- Prefer the highest entry point that is still deterministic, and lower ones only for detail.
- Call it twice in one test if the real flow does (a retried sync), and record both answers.
- Compute methods: change the input field and read the output field, instead of calling `_compute_x`.
- Onchange: use `odoo.tests.Form` to get what the form gives, or call the onchange as the original client does.

## Fixtures

- `fixtures()` runs as superuser. **Return ids, not records**: a record remembers its superuser environment, and
  a rule checked through it passes for everyone. Browse again in `run()`.
- Build a case's records in `prepare()`, and keep `run()` to the call being recorded. An invalid fixture then stops the recording;
  inside `run()` it would be saved as if refusing were the rule.
- `new()` and direct SQL skip selection and required checks, so they can reach states no user can. Use `create`.
- Set `USER` to a normal user of the right group. Superuser hides every access rule. Write
  `.sudo()` only for changing settings between cases.
- `NOW` freezes Python's clock and the cursor's, not `now()` inside SQL.
- Give names, references and sequence numbers yourself; a value from a sequence changes on every run.
- Put fixtures shared by several scenarios in a helper file next to one of them, or in a folder on
  `sys.path`. Files under `port/units` count as sources: changing one makes the recording stale.
- Return named values, not ids: map each id back to the name used in the input
  (`{10: "excl10"}`), since ids differ in every database.

POS on 20.0, working (a new database has a chart of accounts, but no cash journal, payment method or shop):

```python
from odoo import Command

def fixtures(env):
    journal = env["account.journal"].create({"name": "OA Cash", "code": "OACSH", "type": "cash"})
    cash = env["pos.payment.method"].create({"name": "OA Cash", "type": "cash", "journal_id": journal.id})
    cashier = env["res.users"].create({"name": "OA Cashier", "login": "oa_cashier", "group_ids": [
        Command.set([env.ref("base.group_user").id, env.ref("point_of_sale.group_pos_user").id])]})
    config = env["pos.config"].create({"name": "OA", "payment_method_ids": [Command.set([cash.id])]})
    session = env["pos.session"].create({"config_id": config.id, "user_id": cashier.id})
    session.set_opening_control(0, "")
    product = env["product.product"].create({"name": "OA Product", "available_in_pos": True,
                                             "taxes_id": [Command.clear()]})
    return {"session": session.id, "cash": cash.id, "product": product.id}
```

`_compute_prices` sets the order's amounts, not `price_subtotal` on its lines: those come from the client, or
from `order.lines._onchange_amount_line_all()`. Field names move between versions (`groups_id` became
`group_ids`, `pos.payment.method.type` was once computed from the journal): when a fixture fails, read the model
instead of guessing. The setup classes in the module's own `tests/common.py` show a working setup for that version.

## Choosing inputs

Write the hand-picked cases first, then generate. For each `if` in the original, at least one case on each side,
and for each comparison one case exactly on the limit. Then:

- one case per `raise` in the ledger for this unit, and one just short of raising;
- ties and leftovers for amounts (domains/pos.md has a list);
- zero, one and many records; duplicates; records in an order other than by id;
- refund, discount, other currency, other company, archived record;
- combinations from the generator: draw every field from a short list of interesting values, plus some
  random ones. Wide random ranges mostly miss the limits.

Real documents are the best inputs: take a few hundred orders from the user's copy, reduced to numbers
and settings. Look at the recorded answers before porting: read ten cases by hand and check that they mean what
you think. If the user knows the business, show them three odd ones.

After `gate` fails on held-out cases, fix the rule, then record again with another `OA_SEED`: the old held-out
cases have been seen.

## Browser code that needs a running POS

`remainingDue`, line merging and much else need the POS store. Try first whether the getter can be called
in `scenario.mjs` on a plain object holding just the fields it reads
(`Object.getOwnPropertyDescriptor(PosOrderAccounting.prototype, "change").get.call(fake)`). The fake must contain
data, never results of rules.

Otherwise drive the real one with a browser tool:

1. Start Odoo on the throwaway database and a free port, log in as the cashier, open the POS, and load a
   debug session (`?debug=assets`).
2. Get the store: `odoo.__WOWL_DEBUG__.root.env.services.pos` in recent versions, `posmodel` in many.
   Confirm it in the pinned source.
3. For each input, build an order through the store's own functions, read the getters, return plain JSON, delete the order.
4. Save input and answer pairs exactly as returned.

The recorder does not write these files, so nothing vouches for them the way `recorded-from.json` does for the
others. Keep the driver script in the unit's folder, run it twice and compare, and tell the user that this unit was
recorded by hand. `gate` needs a `recorded-from.json`; until a recorder makes it, report such a unit as
"checked with `diff`-style comparison only", not as gated. Odoo's own unit tests
(`static/tests/unit`) are another way in: they build a store with test data in memory.

## When the recorder complains

| Message | Meaning |
|---|---|
| not deterministic | A clock, sequence, id, random value or unsorted search reaches the output. Cases run twice, the second time in reverse order, so a leak between cases shows here too |
| over a third of cases throw | The setup is probably wrong. Read the most frequent error. If refusing is the rule (payment checks), it is fine |
| no case throws | Right for pure arithmetic; wrong when the ledger has `raise` rows here |
| something called cr.commit() | The method commits by itself (crons, some providers). Record a method below it |
| outgoing HTTP | The method calls a service. Record the preparation of the request and the handling of the answer separately |
| ran as superuser | Access rules were not in force |
| `UniqueViolation`, `NotNullViolation` | A database constraint, named by PostgreSQL. The port reports its own error: map the type in the runner, or ask the user for `ERROR_COMPARE = "type"` |
| cannot resolve "..." | The JavaScript imports something outside `static/src`. Stub it if it is an edge. `@web/core/l10n/translation` nearly always needs `export const _t = (s) => s;` |
