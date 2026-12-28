# Where Odoo keeps its business rules

A rule in Odoo is rarely one function. Before porting a behaviour, go through this list for each
model involved. The ledger has a row for everything a static scan can see; the last section lists
what it cannot.

## Contents
- [On the model](#on-the-model)
- [Around the model](#around-the-model)
- [In the browser](#in-the-browser)
- [How overrides combine](#how-overrides-combine)
- [What a scan cannot see](#what-a-scan-cannot-see)

## On the model

| Place | What to look for |
|---|---|
| `compute=` + `@api.depends` | A formula, and *when* it reruns. `store=True` means the value can be older than its inputs if a dependency is missing: that staleness is behaviour. With `readonly=False` the compute is only a default the user may overwrite |
| `related=` | A copied value; writable ones write through to the other record |
| `default=` | Applied on create only when the key is absent. An explicit `False` is not absent |
| `@api.onchange` | Runs only in a form view, never on `create`/`write` from code or RPC. A new front end must decide on each one: it is UI behaviour that often carries a real rule (price from pricelist, tax mapping) |
| `@api.constrains` | Runs after create/write, only when one of the named fields is in the values |
| `models.Constraint`, `_sql_constraints` | Enforced by PostgreSQL at flush, with a different error path. Unique constraints are also what makes a retried sync safe |
| `required`, `ondelete=`, `domain=`, `check_company=` | `domain` limits the picker, it does not validate on the server. `ondelete='cascade'` deletes silently |
| `create`, `write`, `unlink`, `copy` overrides | Values rewritten before `super()`, records created after it. Most hidden rules sit here |
| `@api.ondelete` | "Cannot delete unless draft" |
| `raise UserError / ValidationError / AccessError` | Each is a rule with a condition. Port the condition and the kind of error |
| `_order` | Decides which record is first, so any `[:1]`, `limit=1`, reward or tax order depends on it. Ties fall back to the database's order |
| `sudo()` | The rule deliberately skips access rights. The opposite, no `sudo`, means it fails for a cashier |
| `with_company`, `company_dependent` | The same field has a value per company (accounts, cost price) |
| context keys | `self.env.context.get('...')` switches behaviour from far away: grep the key |
| `_check_company_auto`, `ensure_one` | Fail on records of another company, or on zero or several records |

## Around the model

- **Access**: until Odoo 19, `ir.model.access.csv` (rights by group) and `ir.rule` (row filters:
  global rules are ANDed, rules of the user's groups are ORed). In Odoo 20, both are
  `security/ir.access.csv`, with `operation` (letters of `crud`) and `domain`. If the target drops
  the Odoo backend, it needs all of them; if it keeps it, the port still needs the *effect* (hide
  what will be refused).
- **Views**: `invisible`, `readonly`, `required`, `domain`, `groups` on fields and buttons
  (`attrs`/`states` before Odoo 17). A field that is `readonly` only in a view is writable over RPC,
  so the view is the only place where that rule exists.
- **Data files**: sequences (prefix, padding, gapless or not, per-company, date ranges), crons,
  mail templates, system parameters (`get_param`, `get_bool`), automated and server actions,
  default records that code looks up with `env.ref`.
- **Settings** (`res.config.settings`): `implied_group` turns on a feature through a group,
  `module_xxx` installs a module, `config_parameter` stores a value. "Is it on?" is a database fact.
- **Controllers**: `auth=`, `csrf=`, and checks that exist only there.
- **Wizards and reports**: closing, refunding and invoicing are often wizards. Reports hold
  totals of their own that differ from the document's.
- **Hooks**: `post_init_hook` and similar fill data that later code expects.

## In the browser

Since Odoo 14 to 15 most of POS, and parts of other apps, are computed by JavaScript under
`static/src`, and what is computed there is often not checked again by the server.

- Classes with getters (`get totalDue()`) are computed values: they are formulas as much as a
  `compute`.
- `patch(PosOrder.prototype, {...})` is the JavaScript form of `_inherit`; it applies as soon as the
  module's assets are loaded. `super.method()` inside it chains to the earlier version.
- XML templates (OWL) carry `t-if` and `t-att-disabled` conditions that are rules ("Pay is disabled when
  ..."). The ledger has them as `template` rows; a condition passed to a component under another prop
  name (`isVisible`, `canEdit`) or hidden in `t-att-class` is yours to notice.
- `account/static/src/helpers/account_tax.js` is the twin of `account_tax.py`. Where twins exist,
  record both: where they agree there is one rule to port, and where they differ you must know which
  one the user sees and which one is stored.

## How overrides combine

1. A model's final class is built from every installed module that has `_inherit = '<model>'`.
   `super()` walks from the most recently loaded module to the first. Load order follows
   dependencies, then module name: modules that do not depend on each other still have a fixed order.
2. The method you read in the base module may never run: an override without `super()` replaces it.
3. Mixins (`mail.thread`, `pos.load.mixin`) and `_inherits` (product.product → product.template)
   add fields and methods from elsewhere.
4. Ask the running registry instead of reasoning about it. In an Odoo shell on the throwaway database:

```python
M = type(env['pos.order'])
for c in M.__mro__:
    if '_compute_prices' in vars(c): print(c.__module__)          # chain, first runs first
f = env['pos.order']._fields['amount_total']; print(f.compute, f.store, f.readonly)
```

5. In the browser, search all installed modules for `patch(<Class>`; order is that of the assets
   bundle, which follows module dependencies.

## What a scan cannot see

Read or ask for these; add what you find to MAP.md:

- **Studio customisations**: fields `x_studio_*`, automations and views stored only in the
  database. `SELECT model, name FROM ir_model_fields WHERE state = 'manual'` and
  `SELECT name, state, code FROM ir_act_server WHERE state = 'code'`.
- Settings switched on in the user's database, parameters edited by hand, access rules changed there.
- Data files loaded from code (`convert_file`, chart of accounts templates, POS scenarios) and not listed under
  `data` in the manifest. The inventory's summary counts what it left out.
- Methods called by built names (`getattr(self, '_process_%s' % kind)`), so a payment provider can
  plug in without any visible call.
- Rules in PostgreSQL (views behind reports, triggers) and in services outside Odoo (terminals,
  e-invoicing, tax authorities).
- Habits of the staff that use the system. Ask: "what do your cashiers do that is not in the manual?"
