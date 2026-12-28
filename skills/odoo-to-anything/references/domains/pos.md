# Point of Sale: where the rules are and the order to port them

Read from Odoo 20.0 Community. Names move between versions (much of the JavaScript moved in 17, 18 and
19), so use this as a map and confirm each entry in the pinned source and in the ledger.

## Contents
- [Shape](#shape)
- [Port order](#port-order)
- [Behaviour that surprises](#behaviour-that-surprises)
- [Talking to the server](#talking-to-the-server)
- [Extenders](#extenders)
- [Inputs worth recording](#inputs-worth-recording)

## Shape

- The browser computes the sale; the server recomputes parts of it when the order arrives.
  JavaScript is the original for what the cashier sees, Python for what is stored and booked.
- `static/src/app/models/`: records with getters (`pos_order.js`, `pos_order_line.js`,
  `pos_payment.js`), with prices in `models/accounting/`. `services/pos_store.js`: the flows.
  `utils/order_payment_validation.js`: whether an order may be validated. `plugins/pos_data_plugin.js`:
  loading, IndexedDB, queue.
- `models/pos_order.py`: `sync_from_ui` → `_process_order` → `_process_saved_order` →
  `action_pos_order_paid`. `models/pos_session.py`: opening, cash movements, closing entries.
- `account/static/src/helpers/account_tax.js` and `account/models/account_tax.py`: the tax engine, twice.
- `product/models/product_pricelist_item.py` and `models/accounting/product_template_accounting.js`: prices.

## Port order

| # | Unit | Originals | Recorder |
|---|---|---|---|
| 1 | rounding: `round`, compare, zero, cash rounding | `float_utils.py`, `web/core/utils/numbers.js`, POS `utils/numbers.js` | pure Python (add the files as `core_sources`), JS |
| 2 | taxes of one line, then of a document | `account_tax.js`, `account_tax.py` | JS and database |
| 3 | unit price: pricelist rules, variants' extra price, fiscal position | `product_pricelist_item.py`, `product_template_accounting.js` | database |
| 4 | order totals, discount, refund signs | `_compute_prices`, `pos_order_accounting.js` | database, browser |
| 5 | payments: due, change, cash rounding, validation | `remainingDue`, `change`, `appliedRounding`, `order_payment_validation.js`, `action_pos_order_paid` | browser, database |
| 6 | line rules: merging, quantity, price edit rights, units, lots | `pos_order_line.js`, `order_summary.js` | browser |
| 7 | combos and configurable products | `product_combo*.py`, `combo_suggestion.js`, `getFreeAndExtraChildLines` | JS, browser |
| 8 | refunds: what is left, one order at a time | `refunded_qty`, `_onchange_qty`, `sync_from_ui`, `ticket_screen.js` | database |
| 9 | sync payload, retry, order changed elsewhere | `sync_from_ui`, `_update_lines`, `serialization.js` | database |
| 10 | session: opening, cash in and out, closing and differences | `pos_session.py`, `closing_popup.js` | database |
| 11 | invoice, receipt content, order numbers | `_prepare_invoice_vals`, `generate_printer_data.js` | database, browser |
| 12 | each installed extender: loyalty, restaurant, employees, ... | its own `patch` and `_inherit` | per unit |

With Odoo kept as the backend, 1 to 9 make a usable first release; closing can call `close_session_from_ui`
and leave all accounting in Odoo.

## Behaviour that surprises

Seen in 20.0. Port them as they are; mention them to the user.

- **Refunds store positive amounts.** Line quantities are negative, `price_subtotal` and
  `price_subtotal_incl` are positive (`abs`), and the order's `amount_total` and `amount_tax` are
  multiplied by a refund factor. `is_refund_or_negative()` also covers an ordinary order below zero.
- `amount_difference` is `amount_paid` minus the total *before* the refund factor: recorded for an order of -22.00 refunded in
  full, created with the negative total a client sends, it is -44.00. Do not read it as "still due".
- **Two rounding settings, two meanings.** `cash_rounding` with `only_round_cash_method` rounds only
  what is settled in cash; without it the whole order is rounded, card or not. The getters
  `hasCashRounding` and `hasGlobalRounding` are exactly these two cases.
- **Asymmetric rounding.** Remaining due and change use `asymmetricRound`: for a negative amount the method is
  mirrored (`UP` becomes `DOWN`, `HALF-UP` becomes `HALF-DOWN`). The server uses the symmetric one.
- **"Paid" has a tolerance.** With cash rounding, `action_pos_order_paid` accepts a difference up to half the rounding step
  (itself rounded to the currency, so half of 0.01 is a full cent) for `HALF-UP`, and up to a whole step for the other methods. Without cash rounding it must be zero at
  the currency's precision. With "round only cash", an order paid by card alone and short by no more than that is accepted too.
- **Two answers to "what is due" on the server**: `_get_rounded_amount` rounds only the cash part of a mixed payment,
  `action_pos_order_paid` the whole total.
- **`change` is not `paid - total`**: it passes through applied rounding and is then rounded again to cash steps.
- **Change is a payment.** The server adds a negative cash payment flagged `is_change`, and fails when the session has
  no cash method. Totals that sum payments must know whether change is in or out.
- **Paying no money can be right**: an order of zero may be validated without a payment line, and an invoice needs
  at least one line.
- An amount paid above 1000 times the total asks for confirmation.
- **Choosing a customer changes the sale**: pricelist and fiscal position, so prices and taxes, and a company
  turns "invoice" on.
- `pay_later` requires a customer; an invoice requires one too.
- **Refund only from one order at a time**, and never more than what is left. The remaining quantity
  counts refunds in draft and leaves out cancelled ones.
- Decreasing a quantity on the server marks the line as edited and logs it; at closing, edited orders are listed.
- Closing is refused while draft orders exist; paid orders go to `done`.
- A tip is a line with the tip product; it is excluded from some counts and discounts.
- **Tax totals with rounding per document** push leftover cents onto lines, so removing one line can move a cent in another.

## Talking to the server

Contract in 20.0, for a new front end that keeps Odoo:

- `pos.session.load_data(local_data)` returns, per model, `records`, `fields` and `relations`, and
  `to_remove` for what the client must forget. Records use bare ids for many2one.
  Each model decides its filter and fields in `_load_pos_data_domain` and `_load_pos_data_fields`, which
  extenders override: do not keep a list of your own.
- `pos.order.sync_from_ui(orders)`: `lines` and `payment_ids` as x2many commands, relations between new records by
  `relations_uuid_mapping`. An order is found again by `uuid`:
  - unknown: created; known and `draft`: updated;
  - known and already paid: kept, only payments and customer may change, if not printed or invoiced.
- An order sent to a **closed session** moves to the open session of the same shop; with none open it fails. The device must keep it.
- If lines were changed on another device while this one was paying, the server keeps the payments and
  leaves the order in `draft`: the client must read back the state it got, not assume `paid`.
- The server recomputes `amount_paid` and the totals; compare them with yours.
- On a lost connection the original keeps the order as paid and queued; on an error *answered* by the
  server it goes back to `draft`.

## Extenders

`odoo_to_anything.py extenders point_of_sale` lists them for your source. Those that change
sales rules most: `pos_loyalty` (rewards as lines, points, gift cards), `pos_restaurant`
(tables, courses, splitting, tips after payment), `pos_hr` (cashier rights: price, discount, refund),
`pos_discount`, `pos_sale` (down payments, settling quotations), `pos_stock` (deliveries, lots, cost), `pos_self_order`,
`pos_online_payment`, and the country modules `l10n_*_pos` (fiscal signatures, compulsory receipt content).
Country modules can be a legal duty: never drop one without the user's explicit words.

Many are `auto_install`: `pos_loyalty`, `pos_hr`, `pos_stock` and `pos_sale` appear by themselves when both of their
parents are installed.

## Inputs worth recording

- Prices that end in halves after tax: 1.005, 2.675, 0.125 with 3 decimals of price; quantities 0.333, 1.5, -1.
- Taxes: excluded, included, two stacked, included plus excluded on one line, fixed amount, group, none;
  each with rounding per line and per document.
- Discounts 0, 5, 33.33, 100. Lines of zero quantity. Three equal lines, where leftover cents show.
- Currencies with steps 1 (VND), 0.01 and 0.001; cash rounding 0.05 and 1000 with every method; totals on
  the tie (x.x25, x.x75).
- Payments: exact, short by one cent, over, two methods, card plus cash with rounding, negative.
- Refunds: full, partial, twice, too much, from two orders, of a discounted line, of a combo.
- Customers with another pricelist, a fiscal position that turns an included tax into an excluded one, a parent company.
- Pricelists: by quantity (just below and on the minimum), by date (first and last second), based on another list, by category.
- Sync: the same order twice, twice at once, after closing, with an update to a paid order.
