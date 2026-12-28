# Odoo and Python semantics that break ports

Each entry says what the original does and what to write instead. Snippets are TypeScript; the
rule is the same in every language. Read all of it once, then come back by section.

## Contents
- [Money and rounding](#money-and-rounding)
- [Taxes](#taxes)
- [Empty values](#empty-values)
- [Dates and times](#dates-and-times)
- [Records and the ORM](#records-and-the-orm)
- [Python against other languages](#python-against-other-languages)
- [Errors and texts](#errors-and-texts)

## Money and rounding

**Odoo's amounts are binary floats with a corrected rounding.** `float_round` divides by the step,
adds an epsilon scaled to the value (`2 ** (log2(|x|) - 50)`), rounds half away from zero, and
multiplies back. So `float_round(2.675, 2)` is `2.68`, where `toFixed(2)` gives `2.67` and
Python's `round` rounds half to even. Port this function first, exactly, and use it for everything.

- Do not swap in a decimal library "to be more exact". Unrounded intermediate values are floats
  in Odoo, and a decimal port gives other cents on long tax chains. If the target has to store
  decimals, compute as Odoo does (IEEE double) and convert the rounded result.
- Keep the operation order. `price * (1 - discount / 100) * qty` and
  `price * qty * (1 - discount / 100)` differ in the last bit, and an epsilon tie can turn that
  into a cent.
- Steps below 1 are inverted before use (`0.01` becomes `100`) through a lookup table in
  `float_invert`; computing `1 / 0.01` yourself can differ. Read it in your version.
- Rounding methods: `HALF-UP` (default), `HALF-DOWN`, `HALF-EVEN`, `UP`, `DOWN`. In Odoo they are
  symmetric around zero: `UP` is away from zero, not towards plus infinity. The versions differ in which
  methods the JavaScript side offers.
- `Math.round(-2.5)` is `-2` in JavaScript; Odoo gives `-3`. Rounding the absolute value and
  restoring the sign is safe.
- **Compare as Odoo compares.** `float_compare(a, b)` rounds both and then compares;
  `float_is_zero(a - b)` rounds the difference. At two digits, 0.006 and 0.002 are different for the
  first and equal for the second. Port whichever the original calls.
- The step comes from data: `currency.rounding` for amounts (VND, JPY 1; most 0.01; KWD 0.001),
  the `decimal.precision` records for unit prices, quantities and discounts ("Product Price", "Product
  Unit"; earlier versions "Product Unit of Measure"), `uom.rounding`, and the cash rounding method.
  A hard-coded 2 is wrong for the first Vietnamese or Japanese shop.
- **Storage rounds, and not always.** A Monetary field is rounded to its currency when written, but in 20.0 a value given to
  `create` can be stored as it is when the currency itself is a related field (`pos.order.amount_total`: 10.123456 after `create`, 10.12 after `write`). Compare what was
  stored, not only what was computed.
- `float_repr` and Python's `'%.2f'` format the binary value with ties to even; `toFixed` treats exact ties
  differently (`0.125` gives `0.12` and `0.13`). Format only values that are already rounded.
- `currency._convert` uses the rate at a *date* for a *company*, multiplies, then rounds unless
  `round=False`. Converting there and back does not return the start value.

## Taxes

The tax engine is the most ported wrong part. Do not write one from accounting knowledge; port or
reuse Odoo's.

- Company setting `tax_calculation_rounding_method`: `round_per_line` or `round_globally`. With
  global rounding, the lines hold unrounded values and the leftover cents are *distributed* over them.
- Tax attributes that change the result: `amount_type` (percent, division, fixed, group, python
  code), `price_include` (own value or the company default in recent versions), `include_base_amount`
  and `is_base_affected` (taxes on taxes), `sequence`, and for groups the children's order.
- Fiscal positions replace taxes, and a price that included the old tax is adjusted for the new one.
- Refunds go through the same engine with negative quantity. Computing the positive document and
  flipping the sign gives other cents when roundings are distributed.
- From about 17.x the engine exists twice, `account_tax.py` and `account_tax.js`, kept in step by
  Odoo. For a JavaScript or TypeScript target, consider adapting the JavaScript file under its
  licence (LGPL-3) instead of rewriting it: several thousand lines already proven. Still record and diff.

## Empty values

- An unset field reads as `False` whatever its type, except numbers (`0`, `0.0`), booleans, and
  relations (an empty recordset, which over RPC is `false`, and `[]` for x2many).
- A number field cannot tell "unset" from zero. A port that uses `null` there invents a state.
- `''` is stored and falsy; writing `''` and `False` can differ in SQL and in `search`.
- Python truthiness: `0`, `0.0`, `''`, `[]`, `{}`, `None`, `False` and an empty recordset are all
  false. In JavaScript `[]` and `{}` are true. `if (lines)` is a bug; `if (lines.length)` is the port.
- `a or b` in Python is `||`, not `??`: `qty or 1` replaces a zero quantity.
- `x and y or z` returns `z` when `y` is falsy: `margin / amount or 0`.
- Many2one over RPC: `[id, "Name"]` from `read`, a bare `id` with `load=False` (POS data), an
  object from `web_read`. Normalise once, at the edge.

## Dates and times

- `Datetime` values are naive UTC, sent as `"2026-01-15 10:00:00"` with no zone. `new Date(...)`
  reads such a string as local time. Append `Z` after turning the space into `T`, at the edge only.
- `Date` has no zone. Never pass it through a timestamp: it moves by a day west of Greenwich.
- `fields.Date.context_today(self)` is today in the *user's* timezone, `fields.Date.today()` the
  server's (UTC). Pricelist periods, session days and sequences depend on which one is called.
- Datetimes lose their microseconds. Ordering two events within a second needs the id as well.
- Pass "now" and the timezone into the port as arguments. Reading the clock inside a rule makes it
  untestable against a frozen recording.

## Records and the ORM

- **Recordsets are ordered sets.** `|` keeps first appearance and drops duplicates; `mapped` on a
  relation removes duplicates, `mapped` on a plain field does not. So `sum(lines.mapped('qty'))` keeps
  equal quantities, and `len(lines.mapped('order_id'))` counts orders.
- `record[:1]` is the first or empty, and the field of an empty record is falsy: a chain such as
  `order.partner_id.country_id.code` never fails. Use `?.`, with the falsy result Odoo would give.
- `sorted` is stable; its default key is the model's `_order`. `filtered('field')` tests truthiness.
- `search` hides archived records (`active = False`) unless told otherwise, and applies access
  rules and company. Reading through a relation shows archived ones for many2one.
- **When things happen**: stored computes are delayed until read or flush. Within one method,
  the original may read a value that is already recomputed. A port with plain functions must call the
  calculation where the original would read it.
- `write` on several records runs once for all; a constraint that fails undoes everything in the
  transaction. A front end that saved half of it locally must undo it too.
- x2many commands in payloads: `[0, 0, vals]` create, `[1, id, vals]` update, `[2, id]` delete,
  `[3, id]` unlink, `[4, id]` link, `[5]` clear, `[6, 0, ids]` replace.
- `default_get`, then onchange (form only), then `create`: an RPC client that skips the form skips
  the middle step. Send the values the onchange would have set, or call `onchange`.
- Domains: a prefix notation with implicit `&`; `=?`, `child_of`, `ilike` without wildcards means
  contains; `('field', '=', False)` also matches NULL. If the port filters locally (an offline
  catalogue), port exactly the operators in use and refuse the rest.

## Python against other languages

| Python | Trap | Write |
|---|---|---|
| `-7 // 2` = -4, `-7 % 3` = 2 | JS, Go, Java, Rust truncate | `Math.floor(a / b)`, `((a % b) + b) % b` |
| `round(2.5)` = 2 | half to even | see above; find out which `round` the module imports |
| `int('12 ')`, `float('1e3')`, `int(-1.9)` = -1 | parsers accept different texts | validate first |
| `sorted(x, key=...)` | stable, compares tuples item by item | several comparators in order |
| `math.copysign(a, b)` | the sign of `a` is ignored, only its size counts | `Math.abs(a) * (b < 0 \|\| Object.is(b, -0) ? -1 : 1)` |
| `max(x, key=...)` | first maximum wins | keep `>` and not `>=` |
| dict and set | dict keeps insertion order; set order is not a contract. JS objects put integer-like keys first | `Map` |
| `str(1.0)` = `'1.0'` | JS prints `1` | format on purpose |
| `len('é')`, slicing | code points; JS counts UTF-16 units | `Array.from(s)` |
| big integers | unlimited; JS exact only to 2**53 | long barcodes stay strings |
| barcodes with leading zeros | numbers lose them | strings |

## Errors and texts

- `UserError`, `ValidationError` and `AccessError` are different answers to the caller (show, highlight, refuse).
  Keep the kind. Give each ported error a stable code of your own as well, for translation.
- Texts go through `_()` and depend on the user's language. Record in `en_US`, compare the text
  there, and translate in the target's own system. Odoo's `.po` files hold the existing translations
  and carry the module's licence.
- Formatting an amount (`formatLang`, `formatCurrency`) is a rule of its own: symbol position, digits
  of the currency, separators of the *language* record, not of the browser's locale.
- Selection fields store a key; labels are translations. Compare keys.
