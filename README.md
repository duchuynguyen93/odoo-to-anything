# odoo-to-anything

A skill for AI coding agents: port the business logic of an Odoo module (Point of Sale, Sales, Stock,
your own addons) to React, React Native, Flutter, Go or any other language **without changing the
business rules**.

[Tiếng Việt](README.vi.md)

An agent that reads Odoo's Python and rewrites it gets most of it right, and loses a cent here and
a rule there. This skill does not let the agent judge its own work:

- **Ledger.** A scanner lists every place in the modules that can hold a rule: computed fields, constraints,
  onchanges, `raise`, access rules, view and template conditions, JavaScript and its patches. Each row
  has to be ported, left to the server, or dropped by you, in your words.
- **Recording.** The *real* Odoo runs on hundreds of inputs in a throwaway database, and its answers are saved.
- **Gate.** The port, in whatever language, gets the same inputs and has to give the same answers, including
  on cases kept back from the agent's working loop. One cent off, a `false` turned into `null` or a missing
  error fails.

Inspired by the record, port, compare, gate loop of [rust-anything](https://github.com/erkamyaman/rust-anything).

## Install

```sh
git clone https://github.com/duchuynguyen93/odoo-to-anything.git
mkdir -p ~/.claude/skills
ln -s "$PWD/odoo-to-anything/skills/odoo-to-anything" ~/.claude/skills/odoo-to-anything
```

For another agent, put `skills/odoo-to-anything` where it looks for skills, or tell it to read
`skills/odoo-to-anything/SKILL.md`. Everything is Markdown plus scripts without dependencies.

Then ask, for example:

> Port the Odoo 20 POS to a React Native app. Keep Odoo as the backend. The source is in ~/odoo.

## You need

- the source of the Odoo version you port from, and a Python environment that runs it;
- PostgreSQL with a database you can throw away (a copy of yours, or a new one). Never production;
- Python 3.10 or later for the command line, Node 22.15 or later to record Odoo's JavaScript.

## Status

| | Tried on |
|---|---|
| Scanner | point_of_sale from Odoo 18.0 and 20.0 |
| Recorder, pure Python functions | Odoo 18.0 and 20.0 |
| Recorder, Python with database | Odoo 20.0 |
| Recorder, JavaScript | Odoo 20.0 |
| Other versions from 16 | written for them, not tried yet: reports welcome |

A first trial: an agent that had only this skill ported POS rounding and the "is this order fully paid" rule from
20.0 to TypeScript. 2,407 recorded cases matched, and three wrong versions planted on purpose were
refused. Its second read of the code still found a rounding error above 2^50 that the cases had not covered, which
is why the skill asks for a review after the gate. The instructions were
corrected after that trial, from what the agent stumbled over. No complete module has been ported with it yet.

## Limits

- It proves the cases that were recorded, nothing more. Printers, payment terminals, concurrency and
  performance need people and hardware.
- Code that only runs inside a mounted POS screen has to be recorded through a browser, by hand.
- The scanner reads source code. Studio fields and settings live in the database, and the skill tells the
  agent to ask for them.
- The hashes catch a recording that was changed by accident or for convenience. They do not stop someone determined to
  forge one: read the diff of `port/units` in review.
- Recordings hold absolute paths of the Odoo source. On another machine, record again.

## Licences

This repository is MIT and contains no Odoo code. **Your port is another matter**: code derived from
Odoo's source normally falls under the licence of the module it came from. Odoo Community is LGPL-3, many OCA
modules are AGPL-3, and Odoo Enterprise and OPL-1 modules are proprietary. The skill makes the agent check and tell you; it is
not legal advice.

Not affiliated with or endorsed by Odoo S.A. Odoo is a trademark of Odoo S.A.

## Development

```sh
python3 -m unittest discover -s skills/odoo-to-anything/scripts/tests
node --test skills/odoo-to-anything/scripts/tests/test_record_js.mjs
python3 skills/odoo-to-anything/scripts/odoo_to_anything.py selftest   # plants wrong ports, each must be refused
```
