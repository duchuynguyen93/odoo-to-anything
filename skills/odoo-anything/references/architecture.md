# Who owns the rules after the port

Read this at step 2. It settles how much has to be ported and where the proof is needed.

## Three shapes

| | A. New front end, Odoo backend | B. Own backend, syncs with Odoo | C. Stands alone |
|---|---|---|---|
| Port | what the client computes or decides | that, plus the server rules of the ported flows | everything in the ledger that is in scope |
| Stays in Odoo | constraints, accounting, stock, closing, sequences, access | accounting and whatever is not in scope | nothing |
| Main risk | client and server disagree; payload misread | two sources of truth | rules nobody knew existed |
| Size | weeks | months | a new product |

Recommend A when the business already runs Odoo. Even there a rule must be ported when the user sees its result
before the server answers: prices, taxes, totals, change, refund limits, everything offline.

In C, accounting and stock valuation are the expensive part. Ask whether the user needs journal
entries at all or an export of daily totals for another system; that decision can remove half of
the ledger, with their approval on each dropped area.

## Core package

```
core/          pure functions and types: money, tax, order, payment, rules (canRefund, canEditPrice)
odoo-client/   RPC, reading Odoo's shapes into core types, writing core types into Odoo payloads
app-web/ app-mobile/    screens, state, storage, printing
port/          ledger, units, runner (calls core and odoo-client's mappers)
```

- `core` imports nothing but its own files: no UI, fetch, storage, clock, random or locale. Time,
  user, configuration and ids come in as arguments. A lint rule on imports keeps it so.
- Return values, not changed arguments. If the original mutates a record, return the new state.
- Rules that depend on the configuration take the *configuration record* as an argument, so that a
  shop's settings stay data.

## Talking to Odoo

- Call the model methods Odoo's own client calls, so that every installed module's override runs.
  Do not rebuild their effect with several `create` calls.
- Protocols: `/web/dataset/call_kw` with a session, XML-RPC and JSON-RPC (`/jsonrpc`), and from
  Odoo 19 the JSON-2 API (`/json/2/<model>/<method>`, with an API key). Which of them exist
  depends on the version, and the older ones are being retired: check the documentation of the pinned version. A
  method whose name starts with `_` cannot be called remotely.
- Never put a shared administrator key in an app. The device signs in as a user, or talks to a small
  server of your own that holds the key. Access rules only mean something for the real user.
- The payload is an interface with no published contract: it changes between versions. Isolate it in
  `odoo-client` and make it a unit: input a core order, output what Odoo stored after its real entry point.
- Do not trust the client in the other direction either: compare the totals the server stored with
  yours after each sync, and show or log a difference instead of hiding it.

## Offline and sync

- **Client-generated UUID per record**, made once, before the first attempt, and kept across retries.
  Odoo's POS relies on unique `uuid` columns: a repeated sync finds the order instead of making a second one.
- Store the finished order durably *before* telling the user it is done, then send it. The original
  writes at once on a lost connection, precisely because a reload would lose a paid order.
- Queue in order, one at a time per device; retry on connection errors only. A rule refused by the
  server (`UserError`) is not solved by retrying: put it in front of a person.
- "No answer" is not "not saved". Send again with the same UUID, or read by UUID.
- Reference data (products, taxes, prices) has a version: note `write_date`, handle removed and
  archived records, and decide what happens to an open order when a price changes.
- Card payments: an approved payment must never be lost with the order. Save the terminal's answer first.

## Two originals

When Odoo computes something in the browser and again on the server, port what the *user sees* from
the JavaScript, and add a unit that sends the result to the server's method. If the originals
disagree on some input, that is a finding to show the user, with the input: not something to average.
