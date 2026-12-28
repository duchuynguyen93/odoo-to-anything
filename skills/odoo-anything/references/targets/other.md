# Any other target

The method does not depend on the language: pure core, one runner that speaks JSON lines, `diff`, `gate`.
Only this list changes. If you do several ports to one language, write its own file beside this one.

## Before the first unit

Write a runner that answers `NotPorted` to everything and check that `diff` reports exactly that. Then port
`floatRound` as the first unit, since everything else rests on it.

Answer these for the target, in `port/GLOSSARY.md`:

1. Is there a 64-bit IEEE float, and does its JSON writer print the shortest text that reads back to the same
   value? Test with `0.1 + 0.2` and `2.675`.
2. How do integer division, remainder and the default `round` treat negative numbers and halves?
3. How is "absent", "null", "false" and "zero" kept apart when reading and writing JSON?
4. Is the default sort stable? Is map order insertion order?
5. How is a naive UTC datetime represented without a zone being added?
6. How do errors carry a type and a message to the runner?

## Notes by language

| Target | Watch for |
|---|---|
| Dart, Flutter | `double.round()` goes away from zero, `~/` truncates, `%` is never negative. On the web, `int` and `double` are the same type. `sort` is not stable: add the id as the last key. `jsonEncode(3.0)` writes `3.0`, which compares equal |
| Kotlin, Java | `Math.round(-2.5)` is `-2`; `/` and `%` truncate; `HashMap` has no order, use `LinkedHashMap`. `BigDecimal(double)` exposes the binary value; stay with `Double` in the core |
| Swift | `.rounded()` goes away from zero; `Dictionary` has no order; `sort` is not promised to be stable; integer overflow traps |
| Go | map iteration is random on purpose; `encoding/json` turns an absent number into `0` unless you use pointers; `math.Round` goes away from zero; the compiler may fuse multiply and add on arm64: wrap products in `float64(a*b)` |
| C#, .NET | `Math.Round` is half to even by default; `decimal` gives other cents than Odoo's floats: use `double` in the core; `OrderBy` is stable, `List.Sort` is not; set the invariant culture for parsing and writing |
| Rust | `f64::round` goes away from zero; `HashMap` order is random, use `indexmap` or `BTreeMap`; `%` keeps the sign, `rem_euclid` does not. For a Rust port of pure Python functions the `rust-anything` tool goes deeper |
| PHP | `round()` pre-rounds in some versions and rounds half away from zero; `==` compares loosely, use `===`; arrays keep insertion order but integer-like string keys become integers |
| Python (outside Odoo) | import nothing from `odoo`; the built-in `round` is not `float_round` |
| SQL | `numeric` and `double precision` round differently; never round in SQL what Odoo rounds in Python |

## Where the core cannot be shared

When web, mobile and server are in different languages, each has its own port of the same units.
Keep one `port/units` folder and one ledger, with a runner per target (`port.json` names the current one;
keep one project folder per target if both must pass `done`). The recording is what holds them together.
