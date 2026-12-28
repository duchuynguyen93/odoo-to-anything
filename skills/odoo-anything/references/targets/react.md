# Target: React (web), Next.js, plain TypeScript

Check the versions in the project and read current documentation before using a library's API.
This file covers what is specific to a port from Odoo.

## Core

- TypeScript with `strict` and `noUncheckedIndexedAccess`. Empty relations then have to be handled
  where Odoo handled them silently.
- Money stays `number`, computed by the ported `floatRound`. No `toFixed` for calculation: it rounds
  the binary value (`(1.005).toFixed(2)` is `"1.00"`), and it returns a string.
- Give amounts, quantities and ids their own types (branded types) if the team likes them; do not wrap
  numbers in classes that change arithmetic.
- `Map` for anything keyed by id. A plain object reorders integer-like keys.
- Sorting: `Array.prototype.sort` changes the array and compares as text by default. Use
  `[...a].sort((x, y) => x.sequence - y.sequence || x.id - y.id)` with Odoo's `_order`.
- The original's JavaScript is a tempting shortcut. Copying it is an adaptation under the module's
  licence (LGPL-3 for Community): fine if the user accepts the terms; keep the notice and list the files.

## Runner

```ts
import { createInterface } from "node:readline";
import { units } from "./units";      // { order_totals: (input) => core call, mapped to the case's shape }

for await (const line of createInterface({ input: process.stdin })) {
  if (!line.trim()) continue;
  const { id, unit, input } = JSON.parse(line);
  let answer;
  try {
    const f = units[unit];
    answer = f ? { id, output: f(input) } : { id, error: { type: "NotPorted", message: unit } };
  } catch (e: any) {
    answer = { id, error: { type: e.odooType ?? e.name, message: e.message } };
  }
  process.stdout.write(JSON.stringify(answer) + "\n");
}
```

`JSON.stringify` drops keys holding `undefined` and turns `NaN` into `null`; either shows up as a
mismatch, which is what you want. Run it with `tsx` or the project's own runner. Send `console.log` in the core to stderr.

## State and screens

- Derive, do not store: totals, change and permissions are computed from the order while rendering or in a
  selector (`useMemo` if a profile shows the need). Odoo's stored computed fields become selectors. A total kept in
  `useState` is a total that can be stale.
- Exception: what the original deliberately freezes (unit price at the time of adding, taxes of a
  paid order). `store=True` with `readonly=False`, or a value copied in `create`, tells you which.
- An `onchange` becomes part of the action (`setPartner` returns the order with its new pricelist and
  prices), never a `useEffect` that patches the order afterwards: that renders a wrong total first and can loop.
- Actions are core functions `order → order`, wrapped by whatever store the project uses.
- Inputs for amounts and quantities: keep the typed text in the component, parse with the locale's decimal
  separator, round to the field's precision on commit, as Odoo does on blur.
- Server rendering (Next.js): compute with an explicit user timezone and language; the server's differ from the
  browser's and produce hydration mismatches or a wrong day.

## Offline

IndexedDB for orders and the queue (localStorage is small, synchronous and text only), a service
worker for the app's files, one tab at a time as the sender (Web Locks). Browsers may evict
storage: call `navigator.storage.persist()`, and show the number of unsent orders all the time.
