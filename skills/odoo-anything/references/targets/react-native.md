# Target: React Native (and Expo)

Read [react.md](react.md) first: core, runner, state and onchange advice are the same. The core package is
shared unchanged; if it needs a change for mobile, something in it was not pure.

## What differs

- **The engine.** The runner uses Node (V8), the app Hermes. Arithmetic is IEEE double in both, but
  `Math.log2`, `Math.pow` and `Math.exp` may differ in the last bit, and `Intl`, regular expressions
  and date parsing differ more. `floatRound` uses `log2` and a power, so run the recorded cases once inside the app as
  well: bundle `cases.jsonl` in a development-only screen or test that runs on the device or simulator, in a
  release build with Hermes. This is the check that a Node-only gate leaves open; say in the report whether it was done.
- **Dates**: do not hand Odoo's `"2026-01-15 10:00:00"` to `new Date()`. Convert it yourself in `odoo-client`.
- **Formatting**: test currency formatting on both platforms, or format with your own function
  from the `res.currency` and `res.lang` data.
- **Polyfills**: UUIDs need a secure random source from a native module.

## Storage and sync

- SQLite for orders, queue and catalogue. Key-value storage suits settings, not orders: two related
  changes need one transaction.
- Write order and queue entry in one transaction, before the success screen appears.
- The system kills background apps. Assume every step can be the last one: after a restart, read the
  queue, resend with the same UUIDs, and ask the terminal about a payment that was in flight.
- Background sending is a bonus whose timing the system decides. Sync on start, on return
  to the foreground and when the connection comes back.
- Tokens go to the keychain or keystore, never into the bundle or plain storage.

## Screens

- Large catalogues: virtualised lists with stable keys, search in SQLite. Pre-filter with the exact domain
  Odoo used (available in POS, active, company).
- Do not copy Odoo's web screens. The rules are fixed; the layout follows iOS and Android customs and the
  target's design system.
- Numeric input: the decimal pad shows the *device's* separator. Accept both, and test "1.234" for
  a language where the dot separates thousands.
- Barcode scanners often act as a keyboard: characters arrive fast and end with Enter. Port Odoo's nomenclature
  rules (weight and price codes, GS1) as a unit; they are rules, not input handling.

## Hardware

Printers, drawers, scales and terminals are not covered by recordings. Port their *decisions* as
units (when does the drawer open, what goes on a receipt, which amount is sent) and list the devices
themselves as unchecked until someone tries them on real hardware.
