#!/usr/bin/env python3
"""odoo-to-anything: inventory the business rules of Odoo modules and refuse ports that differ.

Formats and behaviour are described in references/formats.md. Standard library only.
Exit codes: 0 pass, 1 the check failed, 2 wrong usage or missing files.
"""

from __future__ import annotations

import argparse
import ast
import csv
import datetime
import fnmatch
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.parsers import expat

PORT_SCHEMA = "odoo-to-anything/port@1"
LEDGER_SCHEMA = "odoo-to-anything/ledger@1"

STATUSES = ("open", "ported", "server", "platform", "dropped")
KINDS = (
    "field", "method", "constraint", "onchange", "ondelete", "crud", "raise", "route", "access",
    "rule", "cron", "sequence", "parameter", "automation", "data", "view", "template", "js", "js_patch",
)
# Rows of these kinds always carry a rule.
NEVER_PLATFORM = ("raise", "constraint", "ondelete", "rule", "access")
NEED_ERROR_CASE = ("raise", "constraint", "ondelete")

CRUD_NAMES = {
    "create", "write", "unlink", "copy", "copy_data", "default_get", "name_create",
    "web_save", "web_save_multi", "_load_records_create", "_load_records_write",
}
RULE_FIELD_KEYWORDS = (
    "compute", "inverse", "search", "related", "default", "required", "domain", "ondelete",
    "company_dependent", "tracking", "selection", "selection_add",
)
USER_ERRORS = {
    "UserError", "ValidationError", "AccessError", "RedirectWarning", "MissingError",
    "AccessDenied", "LockError",
}
MODEL_BASES = {"Model", "TransientModel", "AbstractModel", "BaseModel"}
SKIP_DIRS = {"tests", "upgrades", "migrations", "i18n", "__pycache__", "node_modules", ".git"}
VIEW_ATTRS = (
    "invisible", "column_invisible", "readonly", "required", "domain", "context", "groups",
    "attrs", "states", "filter_domain",
)
# Template attributes that are always a condition, and ones that are when their value is an expression.
TEMPLATE_CONDITIONS = ("t-if", "t-elif", "t-att-disabled", "t-att-readonly", "t-att-required")
TEMPLATE_PROPS = ("disabled", "readonly", "isDisabled")
TEMPLATE_LITERALS = {"", "true", "false", "1", "0", "disabled", "readonly"}
NOISE_MODELS = {
    "ir.actions.act_window": "act_window",
    "ir.actions.act_window.view": "act_window",
    "ir.actions.client": "client action",
    "ir.actions.report": "report action",
    "ir.ui.menu": "menu",
    "ir.asset": "asset",
    "web_tour.tour": "tour",
    "web_tour.tour.step": "tour",
    "report.paperformat": "paper format",
}
RECORD_KINDS = {
    "ir.rule": "rule",
    "ir.access": "rule",
    "ir.model.access": "access",
    "ir.cron": "cron",
    "ir.sequence": "sequence",
    "ir.config_parameter": "parameter",
    "base.automation": "automation",
    "ir.actions.server": "automation",
}

FIX = {
    "usage": "fix: check the command, the folder you run it from and port/port.json, then run the `oa` command again",
    "intact": "fix: restore the recording from version control, or record the unit again with the recorder",
    "stale": "fix: read what changed in the Odoo source, run `oa inventory`, record the unit again and run `oa diff <unit>`",
    "mismatch": "fix: read the rule in the Odoo source, correct the port and run `oa diff <unit>` again",
    "heldout": "fix: correct the port from the rule in the Odoo source, record again with another seed, run `oa gate <unit>`",
    "protocol": "fix: make the runner print exactly one answer line per case to stdout, logs to stderr, and exit 0",
    "runner": "fix: make the runner start and finish, then run the `oa` command again",
    "size": "fix: add inputs to the scenario that reach more branches of the original, then record again",
    "no-rows": "fix: run `oa mark --match <glob> --status ported --unit <unit> --write` for the rows this unit exercises",
    "no-error": "fix: add inputs that make the original raise, record the unit again and run `oa diff <unit>`",
    "open-rows": "fix: settle each open row with `oa mark`, as ported through a unit or with the reason it is not",
    "ledger": "fix: run `oa inventory` and settle the rows it reopens or adds with `oa mark`",
    "no-recording": "fix: record the unit with the recorder, or remove the unit folder if nothing uses it",
    "not-gated": "fix: run `oa gate <unit>` until it passes",
    "mark": "fix: run `oa mark` with a narrower --match or --kind, or give the status what it requires",
}


class UsageError(Exception):
    pass


# ---------------------------------------------------------------------------
# small helpers

def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_text(text):
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path):
    return sha256_bytes(Path(path).read_bytes())


def read_text(path):
    return Path(path).read_text(encoding="utf-8-sig").replace("\r\n", "\n")


def shorten(value, limit=240):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    text = " ".join(text.split()) if isinstance(value, str) else text
    return text if len(text) <= limit else text[:limit - 3] + "..."


def write_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=str(path.parent), prefix=".oa-")
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(text)
    os.replace(temp, path)


def write_json(path, data):
    write_atomic(path, json.dumps(data, indent=1, ensure_ascii=False, sort_keys=False) + "\n")


def read_json(path):
    try:
        return json.loads(read_text(path))
    except FileNotFoundError:
        raise UsageError("missing file: %s" % path)
    except (ValueError, UnicodeDecodeError) as error:
        raise UsageError("not valid JSON: %s: %s" % (path, error))


# ---------------------------------------------------------------------------
# port folder

class Port:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.dir = self.root / "port"
        self.config_path = self.dir / "port.json"
        self.ledger_path = self.dir / "ledger.json"

    def config(self):
        config = read_json(self.config_path)
        for key in ("odoo_version", "addons_paths", "modules"):
            if key not in config:
                raise UsageError("%s has no %r" % (self.config_path, key))
        return config

    def ledger(self):
        return read_json(self.ledger_path)

    def unit_dir(self, unit):
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", unit or ""):
            raise UsageError("bad unit name: %r" % unit)
        return self.dir / "units" / unit


# ---------------------------------------------------------------------------
# modules on disk

def read_manifest(path):
    tree = ast.parse(read_text(path))
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Dict):
            return ast.literal_eval(node.value)
    raise ValueError("no dictionary in manifest")


def discover_modules(addons_paths, problems=None):
    """name -> (directory, manifest). The first addons path wins, as in Odoo."""
    modules = {}
    for addons in addons_paths:
        addons = Path(addons)
        if not addons.is_dir():
            raise UsageError("addons path is not a folder: %s" % addons)
        for child in sorted(addons.iterdir()):
            manifest_path = child / "__manifest__.py"
            if child.name in modules or not manifest_path.is_file():
                continue
            try:
                manifest = read_manifest(manifest_path)
            except (SyntaxError, ValueError, UnicodeDecodeError) as error:
                manifest = {}
                if problems is not None:
                    problems[child.name] = "manifest not readable: %s" % error
            modules[child.name] = (child, manifest)
    return modules


def walk_module(module_dir):
    for base, dirs, files in os.walk(module_dir):
        relative = Path(base).relative_to(module_dir).parts
        dirs[:] = sorted(
            d for d in dirs
            if d not in SKIP_DIRS and not (relative == ("static",) and d in ("lib", "tests"))
        )
        for name in sorted(files):
            yield Path(base) / name, relative + (name,)


# ---------------------------------------------------------------------------
# Python scanner

def dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def literal(node):
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return None


def node_text(node):
    try:
        return ast.unparse(node)
    except (ValueError, RecursionError):
        return "?"


def message_of(node):
    """The message literal of an exception argument, through _(), %, .format, + and f-strings."""
    if node is None:
        return ""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            str(v.value) if isinstance(v, ast.Constant) else "{" + node_text(v.value) + "}"
            for v in node.values
        )
    if isinstance(node, ast.Call):
        name = dotted(node.func)
        if name.split(".")[-1] in ("_", "_lt", "LazyTranslate") and node.args:
            return message_of(node.args[0])
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("format", "join"):
            if node.func.attr == "format":
                return message_of(node.func.value)
            return node_text(node)
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Mod):
            return message_of(node.left)
        if isinstance(node.op, ast.Add):
            return message_of(node.left) + message_of(node.right)
    return node_text(node)


class PyFile:
    def __init__(self, text):
        self.lines = text.split("\n")
        self.tree = ast.parse(text)

    def segment(self, node):
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        return "\n".join(self.lines[start - 1:node.end_lineno])


def error_subclasses(trees):
    """Names of classes that subclass a user-facing exception, transitively."""
    bases = {}
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases.setdefault(node.name, set()).update(dotted(b).split(".")[-1] for b in node.bases)
    known = set(USER_ERRORS)
    while True:
        more = {name for name, parents in bases.items() if parents & known} - known
        if not more:
            return known
        known |= more


def class_attribute(node, name):
    for statement in node.body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    return statement.value
        if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name) \
                and statement.target.id == name and statement.value is not None:
            return statement.value
    return None


def model_of(node, version_major):
    """(model name or None, list of _inherit), derived the way Odoo's MetaModel does."""
    name_node = class_attribute(node, "_name")
    inherit_node = class_attribute(node, "_inherit")
    name = literal(name_node) if name_node is not None else None
    inherit_value = literal(inherit_node) if inherit_node is not None else None
    if inherit_value is None and isinstance(inherit_node, (ast.List, ast.Tuple)):
        inherit_value = [literal(e) or node_text(e) for e in inherit_node.elts]
    was_string = isinstance(inherit_value, str)
    inherit = [inherit_value] if was_string else list(inherit_value or [])
    is_model = (name_node is not None or inherit_node is not None
                or any(dotted(b).split(".")[-1] in MODEL_BASES for b in node.bases))
    if not is_model:
        return None, []
    if not isinstance(name, str) or not name:
        if was_string or (version_major < 19 and len(inherit) == 1):
            name = str(inherit[0])
        elif version_major >= 19:
            name = re.sub(r"(?<=[^_])([A-Z])", r".\1", node.name).lower()
        else:
            name = node.name
    return name, [str(i) for i in inherit]


def make_row(kind, module, model, name, file, line, detail, segment, key=None):
    row_name = key if key is not None else ("%s.%s" % (model, name) if model else name)
    return {
        "id": "%s:%s:%s" % (module, kind, row_name), "kind": kind, "module": module,
        "model": model, "name": name, "file": file, "line": line, "detail": shorten(detail, 600),
        "hash": sha256_text(segment), "status": "open", "unit": None, "reason": None, "approved": None,
    }


def scan_field(statement, pyfile, module, model, file):
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target, value = statement.targets[0], statement.value
    elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
        target, value = statement.target, statement.value
    else:
        return None
    if not (isinstance(target, ast.Name) and isinstance(value, ast.Call)):
        return None
    func = dotted(value.func)
    if not func.startswith("fields."):
        return None
    field_type = func.split(".")[-1]
    keywords = {k.arg: k.value for k in value.keywords if k.arg}
    carries = [k for k in RULE_FIELD_KEYWORDS if k in keywords]
    if field_type == "Selection" and (value.args or "selection" in keywords):
        if "selection" not in carries:
            carries.append("selection")
    if "check_company" in keywords and literal(keywords["check_company"]) is True:
        carries.append("check_company")
    unpacked = any(k.arg is None for k in value.keywords)
    if not carries and not unpacked:
        return None
    parts = [field_type]
    parts += ["arg=%s" % shorten(node_text(a), 120) for a in value.args[:2]]
    parts += ["%s=%s" % (k, shorten(node_text(v), 160)) for k, v in keywords.items()
              if k in RULE_FIELD_KEYWORDS or k in ("comodel_name", "store", "readonly", "groups", "check_company")]
    if unpacked:
        parts.append("**kwargs (read the source)")
    return make_row("field", module, model, target.id, file, statement.lineno, "; ".join(parts),
                    pyfile.segment(statement))


def scan_table_object(statement, pyfile, module, model, file):
    """models.Constraint / UniqueIndex, and the _sql_constraints list."""
    if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
        target, value = statement.targets[0], statement.value
    elif isinstance(statement, ast.AugAssign):
        target, value = statement.target, statement.value
    elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
        target, value = statement.target, statement.value
    else:
        return []
    if not isinstance(target, ast.Name):
        return []
    if target.id == "_check_company_auto":
        if literal(value) is not True:
            return []
        return [make_row("constraint", module, model, target.id, file, statement.lineno,
                         "_check_company_auto = True: every check_company field must match the record's company",
                         pyfile.segment(statement))]
    if target.id == "_sql_constraints":
        rows = []
        if isinstance(value, (ast.List, ast.Tuple)):
            for element in value.elts:
                parts = element.elts if isinstance(element, ast.Tuple) else []
                if parts and isinstance(literal(parts[0]), str):
                    name = literal(parts[0])
                    detail = "_sql_constraints; %s; message=%s" % (
                        message_of(parts[1]) if len(parts) > 1 else "",
                        message_of(parts[2]) if len(parts) > 2 else "")
                else:
                    name = "sql_%s" % sha256_text(node_text(element))[:8]
                    detail = "_sql_constraints; %s" % node_text(element)
                rows.append(make_row("constraint", module, model, name, file, element.lineno, detail,
                                     pyfile.segment(element)))
        else:
            rows.append(make_row("constraint", module, model, "_sql_constraints", file, statement.lineno,
                                 node_text(value), pyfile.segment(statement)))
        return rows
    if isinstance(value, ast.Call) and dotted(value.func).split(".")[-1] in ("Constraint", "UniqueIndex") \
            and dotted(value.func).split(".")[0] in ("models", "Constraint", "UniqueIndex", "orm"):
        detail = "%s; %s" % (dotted(value.func), "; message=".join(message_of(a) for a in value.args[:2]))
        return [make_row("constraint", module, model, target.id, file, statement.lineno, detail,
                         pyfile.segment(statement))]
    return []


def decorator_info(node):
    """(printable decorators, {kind: decorator call or None})"""
    printable, found = [], {}
    for decorator in node.decorator_list:
        call = decorator if isinstance(decorator, ast.Call) else None
        name = dotted(call.func if call else decorator)
        printable.append(node_text(decorator))
        short = name.split(".")[-1]
        if short == "route" and name in ("route", "http.route"):
            found["route"] = call
        elif short in ("constrains", "onchange", "ondelete", "depends"):
            found[short] = call
    return printable, found


def scan_method(node, pyfile, module, model, file, class_name, errors, core_path=None):
    printable, found = decorator_info(node)
    calls_super = any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "super"
        for n in ast.walk(node))
    detail = []
    if printable:
        detail.append("decorators: " + ", ".join("@" + p for p in printable))
    if calls_super:
        detail.append("calls super()")
    if "route" in found:
        kind = "route"
    elif "constrains" in found:
        kind = "constraint"
    elif "onchange" in found:
        kind = "onchange"
    elif "ondelete" in found:
        kind = "ondelete"
    elif model and node.name in CRUD_NAMES:
        kind = "crud"
    else:
        kind = "method"
    segment = pyfile.segment(node)
    if kind == "route":
        key = "%s.%s" % (class_name, node.name)
    elif model:
        key = None
    else:
        qualified = "%s.%s" % (class_name, node.name) if class_name else node.name
        if core_path:
            key = "%s.%s" % (core_path, qualified)
        else:
            key = "%s:%s" % (file.split("/", 1)[1], qualified)
    rows = [make_row(kind, module, model, node.name, file, node.lineno, "; ".join(detail), segment, key)]

    raises = []
    for inner in ast.walk(node):
        if isinstance(inner, ast.Raise) and inner.exc is not None:
            call = inner.exc if isinstance(inner.exc, ast.Call) else None
            name = dotted(call.func if call else inner.exc).split(".")[-1]
            if name in errors:
                raises.append((inner.lineno, inner.col_offset, inner, call, name))
    for ordinal, (_line, _col, statement, call, name) in enumerate(sorted(raises, key=lambda r: r[:2]), 1):
        first = None
        if call:
            first = call.args[0] if call.args else next(
                (k.value for k in call.keywords if k.arg in ("message", "msg")), None)
        owner = key or "%s.%s" % (model, node.name)
        rows.append(make_row(
            "raise", module, model, "%s#%d" % (node.name, ordinal), file, statement.lineno,
            "%s: %s" % (name, message_of(first)), pyfile.segment(statement) + "\n#in\n" + segment,
            "%s#%d" % (owner, ordinal)))
    return rows


def scan_python(pyfile, module, file, version_major, errors, core_path=None):
    """core_path marks a core source: module functions are then keyed `<path>.<function>`."""
    rows = []
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)

    def visit(statements, class_name=None, model=None):
        for statement in statements:
            if isinstance(statement, ast.ClassDef):
                name, inherit = model_of(statement, version_major)
                before = len(rows)
                visit(statement.body, statement.name, name)
                if name and inherit and inherit != [name]:
                    for row in rows[before:]:
                        row["detail"] = shorten(
                            (row["detail"] + "; " if row["detail"] else "") + "inherit: " + ",".join(inherit), 600)
            elif isinstance(statement, functions):
                if any(dotted(d).split(".")[-1] == "overload" for d in statement.decorator_list):
                    continue  # a typing stub; the implementation that follows is the rule
                rows.extend(scan_method(statement, pyfile, module, model, file, class_name, errors, core_path))
            elif model and isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                field = scan_field(statement, pyfile, module, model, file)
                if field:
                    rows.append(field)
                rows.extend(scan_table_object(statement, pyfile, module, model, file))
            elif isinstance(statement, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                visit(statement.body, class_name, model)
                visit(getattr(statement, "orelse", []), class_name, model)
                visit(getattr(statement, "finalbody", []), class_name, model)
                for handler in getattr(statement, "handlers", []):
                    visit(handler.body, class_name, model)

    visit(pyfile.tree.body)
    return rows


# ---------------------------------------------------------------------------
# XML and CSV scanner

def parse_xml(data):
    """An ElementTree root and {element: line}; ElementTree alone drops positions."""
    parser = expat.ParserCreate()
    builder = ET.TreeBuilder()
    lines = {}

    def start(tag, attrs):
        lines[builder.start(tag, attrs)] = parser.CurrentLineNumber

    parser.StartElementHandler = start
    parser.EndElementHandler = builder.end
    parser.CharacterDataHandler = builder.data
    parser.buffer_text = True
    parser.Parse(data, True)
    return builder.close(), lines


def canonical_xml(element):
    attrs = " ".join("%s=%r" % item for item in sorted(element.attrib.items()))
    inner = "".join(canonical_xml(child) + (child.tail or "").strip() for child in element)
    return "<%s %s>%s%s</%s>" % (element.tag, attrs, (element.text or "").strip(), inner, element.tag)


def field_value(field):
    for key in ("ref", "eval", "search"):
        if key in field.attrib:
            return "%s(%s)" % (key, field.attrib[key])
    return (field.text or "").strip()


def scan_view(record, lines, module, file, view_id, model):
    rows = []
    for arch in record.findall("field"):
        if arch.get("name") != "arch":
            continue
        for element in arch.iter():
            if element is arch:
                continue
            found = []
            if element.tag == "attribute" and element.get("name") in VIEW_ATTRS:
                expression = (element.text or "").strip() or " ".join(
                    "%s=%s" % (k, v) for k, v in sorted(element.attrib.items()) if k != "name")
                found.append((element.get("name"), expression, "attribute"))
            else:
                found = [(a, element.get(a), element.tag) for a in VIEW_ATTRS if a in element.attrib]
            if not found:
                continue
            label = element.get("name") or element.get("expr") or element.get("string") or ""
            if element.tag == "attribute":
                label = ""
                for parent in arch.iter():
                    if element in list(parent):
                        label = parent.get("expr") or parent.get("name") or parent.tag
                        break
            label = re.sub(r"\s+", "_", label).replace("[", "(").replace("]", ")")
            for attr, expression, tag in found:
                name = "%s:%s:%s:%s" % (view_id, tag, label, attr)
                rows.append(make_row("view", module, model, name, file, lines.get(element, 1),
                                     "%s=%s" % (attr, expression), "%s=%s" % (attr, expression), name))
    return rows


def is_qweb_view(record):
    for field in record.findall("field"):
        if field.get("name") == "type" and (field.text or "").strip() == "qweb":
            return True
        if field.get("name") == "arch" and any(c.tag == "template" or c.get("t-name") for c in field):
            return True
    return False


def scan_templates(root, lines, module, file, in_static):
    """Conditions in OWL and QWeb templates, wherever in the XML they are."""
    rows, seen = [], {}

    def add(element, owner, attribute, expression, context):
        owner = (owner or file.split("/", 1)[1]).replace("[", "(").replace("]", ")")
        name = "%s.%s#%s" % (owner, attribute, sha256_text(expression)[:8])
        segment = "%s %s %s" % (element.tag, " ".join(
            "%s=%r" % (k, " ".join(v.split())) for k, v in sorted(element.attrib.items())), context)
        row = make_row("template", module, None, name, file, lines.get(element, 1),
                       "tag=%s; %s=%s" % (element.tag, attribute, expression),
                       segment + "\n" + expression, name)
        seen[name] = seen.get(name, 0) + 1
        if seen[name] > 1:
            row["base"] = row["id"]
            row["id"] = "%s~%d" % (row["id"], seen[name])
        rows.append(row)

    def condition(attribute, value, template, view):
        """The normalised expression when this attribute carries a condition, else None."""
        expression = " ".join((value or "").split())
        if attribute in TEMPLATE_CONDITIONS:
            return expression or None
        prop = attribute.split(".")[0]
        if not template or prop not in TEMPLATE_PROPS or (view and prop == "readonly"):
            return None  # readonly in a view arch is a `view` row
        return None if expression.lower() in TEMPLATE_LITERALS else expression

    def walk(element, owner, template, view, parent_expr):
        if element.tag == "record":
            owner = element.get("id")
            view = element.get("model") == "ir.ui.view"
            template = view and is_qweb_view(element)
        elif element.tag == "template" and element.get("id"):
            owner, template = element.get("id"), True
        if element.get("t-name"):
            owner = "%s:%s" % (owner, element.get("t-name")) if view and owner else element.get("t-name")
            template = template or not view
        elif element.get("t-inherit"):
            owner, template = element.get("t-inherit"), True
        if element.tag == "attribute" and element.get("name"):
            value = (element.text or "").strip() or " ".join(
                "%s=%s" % (k, v) for k, v in sorted(element.attrib.items()) if k != "name")
            expression = condition(element.get("name"), value, template, view)
            if expression:
                add(element, owner, element.get("name"), expression, "in %s" % parent_expr)
        else:
            for attribute, value in element.attrib.items():
                expression = condition(attribute, value, template, view)
                if expression:
                    add(element, owner, attribute, expression, "")
        inner = element.get("expr") or parent_expr
        for child in element:
            walk(child, owner, template, view, inner)

    walk(root, None, in_static, False, "")
    return rows


def scan_xml(data, module, file, noise):
    root, lines = parse_xml(data)
    rows = scan_templates(root, lines, module, file, False)
    for element in root.iter():
        if element.tag == "record":
            model = element.get("model", "")
            values = {f.get("name"): f for f in element.findall("field")}
            xml_id = element.get("id")
            segment = canonical_xml(element)
            record_name = xml_id or "noid-%s-%s" % (model, sha256_text(segment)[:8])
            if model == "ir.ui.view":
                noise["view record (arch scanned)"] = noise.get("view record (arch scanned)", 0) + 1
                view_model = field_value(values["model"]) if "model" in values else None
                rows.extend(scan_view(element, lines, module, file, record_name, view_model))
                continue
            if model in NOISE_MODELS:
                noise[NOISE_MODELS[model]] = noise.get(NOISE_MODELS[model], 0) + 1
                continue
            kind = RECORD_KINDS.get(model, "data")
            detail = ["model=%s" % model]
            detail += ["%s=%s" % (k, shorten(field_value(v), 200)) for k, v in values.items() if k != "arch"]
            row_model = field_value(values["model_id"]) if "model_id" in values else None
            rows.append(make_row(kind, module, row_model, record_name, file, lines.get(element, 1),
                                 "; ".join(detail), segment, record_name))
        elif element.tag == "function":
            segment = canonical_xml(element)
            name = "function-%s.%s-%s" % (element.get("model", ""), element.get("name", ""),
                                          sha256_text(segment)[:8])
            kind = "parameter" if element.get("model") == "ir.config_parameter" else "data"
            rows.append(make_row(kind, module, element.get("model"), name, file, lines.get(element, 1),
                                 segment, segment, name))
        elif element.tag == "delete":
            segment = canonical_xml(element)
            name = "delete-%s-%s" % (element.get("model", ""), sha256_text(segment)[:8])
            rows.append(make_row("data", module, element.get("model"), name, file, lines.get(element, 1),
                                 segment, segment, name))
        elif element.tag in ("menuitem", "act_window", "report", "asset"):
            label = {"menuitem": "menu"}.get(element.tag, element.tag)
            noise[label] = noise.get(label, 0) + 1
    return rows


def scan_csv(text, module, file, name):
    reader = csv.DictReader(io.StringIO(text), strict=True)
    rows = []
    header = reader.fieldnames or []
    access = name in ("ir.model.access.csv", "ir.access.csv")
    if "id" not in header:
        if access:
            raise ValueError("access CSV without an id column")
        raise ValueError("CSV without an id column")
    for record in reader:
        line = reader.line_num
        if None in record:
            raise ValueError("line %d has more values than columns" % line)
        segment = json.dumps(record, sort_keys=True, ensure_ascii=False)
        row_id = record.get("id") or "noid-" + sha256_text(segment)[:8]
        if access:
            model = record.get("model_id") or record.get("model_id:id") or record.get("model_id/id")
            group = record.get("group_id/id") or record.get("group_id:id") or record.get("group_id") or ""
            detail = ["group=%s" % (group or "(everyone)")]
            if "operation" in header:
                detail.append("operation=%s" % (record.get("operation") or ""))
                detail.append("domain=%s" % (record.get("domain") or ""))
            detail += ["%s=%s" % (k, record.get(k)) for k in header if k.startswith("perm_")]
            rows.append(make_row("access", module, model, row_id, file, line, "; ".join(detail), segment, row_id))
        else:
            key = "%s:%s" % (name, row_id)
            detail = "; ".join("%s=%s" % (k, v) for k, v in record.items() if k != "id")
            rows.append(make_row("data", module, name[:-4], row_id, file, line, detail, segment, key))
    return rows


# ---------------------------------------------------------------------------
# JavaScript scanner

JS_REGEX_AFTER_WORDS = {
    "return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw",
    "instanceof", "yield", "await",
}


def mask_js(source):
    """Same length as source, with comments and the insides of strings, templates and regexes blanked."""
    out = list(source)
    size = len(source)
    templates = []  # brace depth of each open ${ ... }
    previous = ""

    def blank(start, end):
        for index in range(start, end):
            if out[index] != "\n":
                out[index] = " "

    def template(start):
        index = start
        while index < size:
            char = source[index]
            if char == "\\":
                blank(index, min(index + 2, size))
                index += 2
                continue
            if char == "`":
                return index + 1, False
            if char == "$" and source[index + 1:index + 2] == "{":
                blank(index, index + 1)
                return index + 2, True
            blank(index, index + 1)
            index += 1
        raise ValueError("unterminated template literal")

    i = 0
    while i < size:
        char = source[i]
        pair = source[i:i + 2]
        if pair == "//":
            end = source.find("\n", i)
            end = size if end < 0 else end
            blank(i, end)
            i = end
        elif pair == "/*":
            end = source.find("*/", i + 2)
            if end < 0:
                raise ValueError("unterminated comment")
            blank(i, end + 2)
            i = end + 2
        elif char in "\"'":
            j = i + 1
            while j < size and source[j] != char:
                if source[j] == "\n":
                    raise ValueError("unterminated string at line %d" % (source.count("\n", 0, i) + 1))
                j += 2 if source[j] == "\\" else 1
            if j >= size:
                raise ValueError("unterminated string")
            blank(i + 1, j)
            i = j + 1
            previous = "literal"
        elif char == "`":
            i, interpolation = template(i + 1)
            if interpolation:
                templates.append(0)
                previous = "{"
            else:
                previous = "literal"
        elif char == "{":
            if templates:
                templates[-1] += 1
            previous = char
            i += 1
        elif char == "}":
            if templates and templates[-1] == 0:
                templates.pop()
                i, interpolation = template(i + 1)
                if interpolation:
                    templates.append(0)
                    previous = "{"
                else:
                    previous = "literal"
                continue
            if templates:
                templates[-1] -= 1
            previous = char
            i += 1
        elif char == "/":
            word = previous and (previous[0].isalnum() or previous[0] in "_$")
            division = previous in (")", "]", "literal") or (word and previous not in JS_REGEX_AFTER_WORDS)
            end = -1
            if not division:
                j, in_class = i + 1, False
                while j < size and source[j] != "\n":
                    if source[j] == "\\":
                        j += 2
                        continue
                    if source[j] == "[":
                        in_class = True
                    elif source[j] == "]":
                        in_class = False
                    elif source[j] == "/" and not in_class:
                        end = j
                        break
                    j += 1
            if end > i:
                blank(i + 1, end)
                i = end + 1
                previous = "literal"
            else:
                previous = char
                i += 1
        elif char.isalnum() or char in "_$":
            j = i + 1
            while j < size and (source[j].isalnum() or source[j] in "_$"):
                j += 1
            previous = source[i:j]
            i = j
        else:
            if not char.isspace():
                previous = char
            i += 1
    if templates:
        raise ValueError("unterminated template literal")
    return "".join(out)


def match_brackets(masked):
    closing = {")": "(", "]": "[", "}": "{"}
    stack, pairs = [], {}
    for index, char in enumerate(masked):
        if char in "([{":
            stack.append((char, index))
        elif char in closing:
            if not stack or stack[-1][0] != closing[char]:
                raise ValueError("unbalanced %r at line %d" % (char, masked.count("\n", 0, index) + 1))
            pairs[stack.pop()[1]] = index
    if stack:
        raise ValueError("unclosed %r at line %d" % (stack[-1][0], masked.count("\n", 0, stack[-1][1]) + 1))
    return pairs


IDENT = r"#?[A-Za-z_$][\w$]*"
NAME = r"(?:" + IDENT + r"|\"[^\"\n]*\"|'[^'\n]*'|\[\s*\])"
JS_METHOD = re.compile(
    r"(?<![\w$.#])((?:(?:static|async|get|set)\s+|\*\s*)*)(" + NAME + r")\s*\(\s*\)\s*\{")
JS_ARROW_HEAD = r"(?:async\s+)?(?:function\b\s*\*?\s*[\w$]*\s*\(\s*\)\s*\{|\(\s*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)"
JS_FIELD_FUNCTION = re.compile(
    r"(?<![\w$.#])((?:static\s+)?)(" + NAME + r")\s*(?:=(?![=>])|:)\s*" + JS_ARROW_HEAD)


class JsFile:
    def __init__(self, source):
        self.source = source
        self.masked = mask_js(source)
        self.pairs = match_brackets(self.masked)

    def view(self, start, end):
        """masked[start:end] with everything inside brackets blanked, same length."""
        out, index = [], start
        while index < end:
            char = self.masked[index]
            if char in "([{":
                close = self.pairs[index]
                out.append(char)
                out.append("".join(c if c == "\n" else " " for c in self.masked[index + 1:close]))
                out.append(self.masked[close])
                index = close + 1
            else:
                out.append(char)
                index += 1
        return "".join(out)

    def line(self, index):
        return self.source.count("\n", 0, index) + 1

    def name_at(self, start, end):
        text = self.source[start:end]
        if text[:1] in "\"'":
            return text[1:-1]
        if text[:1] == "[":
            return "(%s)" % text[1:-1].strip().replace("[", "(").replace("]", ")")
        return text

    def arrow_end(self, position, limit, stops):
        """Where an arrow function's body ends; position is right after =>."""
        index = position
        while index < limit and self.masked[index].isspace():
            index += 1
        if index < limit and self.masked[index] == "{":
            return self.pairs[index] + 1
        while index < limit:
            char = self.masked[index]
            if char in stops:
                return index
            index = self.pairs[index] + 1 if char in "([{" else index + 1
        return limit

    def member_end(self, match_end, limit, stops):
        if self.masked[match_end - 1] == "{":
            return self.pairs[match_end - 1] + 1
        return self.arrow_end(match_end, limit, stops)

    def class_members(self, open_index):
        """(name, suffix, start, end) for the methods at depth 1 of a class body."""
        start, close = open_index + 1, self.pairs[open_index]
        view = self.view(start, close)
        found = []
        for pattern in (JS_METHOD, JS_FIELD_FUNCTION):
            for match in pattern.finditer(view):
                name = self.name_at(start + match.start(2), start + match.end(2))
                if name == "function" or re.search(r"\bfunction\s*\*?\s*$", view[:match.start()]):
                    continue
                modifiers = match.group(1).split()
                suffix = "".join(":" + m for m in ("static", "get", "set") if m in modifiers)
                end = self.member_end(start + match.end(), close, ";")
                found.append((name, suffix, start + match.start(), end))
        return sorted(found, key=lambda m: m[2])

    def object_members(self, open_index):
        """(name, suffix, start, end, is_function) for every member of an object literal."""
        start, close = open_index + 1, self.pairs[open_index]
        view = self.view(start, close)
        members, offset = [], 0
        for part in view.split(","):
            begin, offset = offset, offset + len(part) + 1
            stripped = part.strip()
            if not stripped:
                continue
            lead = len(part) - len(part.lstrip())
            first, last = start + begin + lead, start + begin + len(part.rstrip())
            if stripped.startswith("..."):
                name = "..." + " ".join(self.source[first + 3:last].split())[:60]
                members.append((name.replace("[", "(").replace("]", ")"), "", first, last, False))
                continue
            match = JS_METHOD.match(stripped)
            if match:
                name = self.name_at(first + match.start(2), first + match.end(2))
                modifiers = match.group(1).split()
                suffix = "".join(":" + m for m in ("static", "get", "set") if m in modifiers)
                members.append((name, suffix, first, last, True))
                continue
            key = re.match(NAME, stripped)
            if not key:
                continue
            name = self.name_at(first, first + key.end())
            function = bool(JS_FIELD_FUNCTION.match(stripped))
            members.append((name, "", first, last, function))
        return members


def scan_js(source, module, file, core_path=None):
    js = JsFile(source)
    masked = js.masked
    relative = core_path or file.split("/", 1)[1]
    rows = []

    def add(kind, owner, name, start, end, detail, model=None):
        segment = source[start:end]
        if re.search(r"(?<![\w$.])super\s*[.(]", masked[start:end]):
            detail = (detail + "; " if detail else "") + "calls super"
        label = "%s.%s" % (owner, name) if owner else name
        rows.append(make_row(kind, module, model, label, file, js.line(start), detail, segment,
                             "%s:%s" % (relative, label)))

    top = js.view(0, len(masked))
    top_objects = {}
    for match in re.finditer(r"(?<![\w$.])(export\s+)?(?:const|let|var)\s+(" + IDENT + r")\s*=\s*", top):
        name, position = match.group(2), match.end()
        exported = "" if match.group(1) else "not exported"
        if masked[position:position + 1] == "{":
            top_objects[name] = (position, exported, match.start())
            continue
        head = re.compile(JS_ARROW_HEAD).match(top, position)
        if head:
            add("js", "", name, match.start(), js.member_end(head.end(), len(masked), ";"), exported)

    for match in re.finditer(
            r"(?<![\w$.])(export\s+(?:default\s+)?)?(?:async\s+)?function\b\s*\*?\s*([\w$]*)\s*\(\s*\)\s*\{", top):
        preceding = top[:match.start()].rstrip()
        if preceding.endswith(("=", ":", "(", ",")):
            continue
        add("js", "", match.group(2) or "default", match.start(), js.pairs[match.end() - 1] + 1,
            "" if match.group(1) else "not exported")

    default = re.search(r"(?<![\w$.])export\s+default\s*\{", top)
    if default:
        top_objects["default"] = (default.end() - 1, "", default.start())

    for match in re.finditer(r"(?<![\w$.])class(?![\w$])(?:\s+(?!extends\b)(" + IDENT + r"))?", masked):
        if masked[match.end():].lstrip()[:1] in (":", "=", "(", ",", "}"):
            continue  # a property or argument called "class"
        index = match.end()
        while index < len(masked) and masked[index] != "{":
            if masked[index] in ";)]}":
                index = len(masked)
                break
            index = js.pairs[index] + 1 if masked[index] in "([" else index + 1
        if index >= len(masked):
            continue
        name = match.group(1)
        if not name:
            assigned = re.search(r"(" + IDENT + r")\s*[=:]\s*$", masked[max(0, match.start() - 120):match.start()])
            name = assigned.group(1) if assigned else "anonymous"
        for member, suffix, start, end in js.class_members(index):
            add("js", name, member + suffix, start, end, "")

    patched_objects = set()
    for match in re.finditer(r"(?<![\w$.])patch\s*\(", masked):
        if re.search(r"\bfunction\s*$", masked[max(0, match.start() - 20):match.start()]):
            continue
        open_paren = match.end() - 1
        close = js.pairs[open_paren]
        view = js.view(open_paren + 1, close)
        arguments, offset = [], open_paren + 1
        for part in view.split(","):
            if part.strip():
                first = offset + len(part) - len(part.lstrip())
                arguments.append((first, offset + len(part.rstrip())))
            offset += len(part) + 1
        if len(arguments) < 2:
            continue
        target = "".join(source[arguments[0][0]:arguments[0][1]].split()).replace("[", "(").replace("]", ")")
        body = None
        for first, last in arguments[1:]:
            if masked[first] == "{":
                body = first
                break
            reference = source[first:last]
            if reference in top_objects:
                body = top_objects[reference][0]
                patched_objects.add(reference)
                break
        model = target[:-len(".prototype")] if target.endswith(".prototype") else target
        if body is None:
            add("js_patch", "", target, match.start(), close + 1, "patch whose members are not a literal", model)
            continue
        for member, suffix, start, end, _function in js.object_members(body):
            add("js_patch", target, member + suffix, start, end, "patches %s" % target, model)

    for name, (position, exported, _start) in top_objects.items():
        if name in patched_objects:
            continue
        for member, suffix, start, end, function in js.object_members(position):
            if function:
                add("js", name, member + suffix, start, end, exported)
    return rows


# ---------------------------------------------------------------------------
# inventory

def odoo_major(version):
    match = re.match(r"\D*(\d+)", str(version))
    if not match:
        raise UsageError("cannot read the Odoo version: %r" % version)
    return int(match.group(1))


def unscanned_row(module, file, reason, path):
    kind = "js" if file.endswith(".js") else "method" if file.endswith(".py") else "data"
    row = make_row(kind, module, None, "unscanned", file, 1,
                   "NOT SCANNED, read the whole file: %s" % reason, "", "unscanned:%s" % file)
    row["hash"] = sha256_file(path)
    return row


def dependency_closure(modules, names):
    seen, queue = set(), list(names)
    while queue:
        name = queue.pop()
        if name in seen or name not in modules:
            continue
        seen.add(name)
        queue.extend(modules[name][1].get("depends", []))
    return seen


def odoo_roots(addons_paths):
    """Every folder at or above an addons path that holds odoo/release.py."""
    roots = []
    for addons in addons_paths:
        addons = Path(addons).resolve()
        for folder in (addons,) + tuple(addons.parents):
            if folder not in roots and (folder / "odoo" / "release.py").is_file():
                roots.append(folder)
    return roots


def resolve_core_source(value, addons_paths):
    """(file on disk, path used in row ids) for one entry of core_sources."""
    roots = odoo_roots(addons_paths)
    given = Path(value)
    candidates = [given] if given.is_absolute() else [root / given for root in roots]
    path = next((c.resolve() for c in candidates if c.is_file()), None)
    if path is None:
        raise UsageError("core source not found: %s (relative paths start at the Odoo root, %s)"
                         % (value, ", ".join(map(str, roots)) or "none found above the addons paths"))
    if path.suffix.lower() not in (".py", ".js", ".ts"):
        raise UsageError("core source is not a Python or JavaScript file: %s" % value)
    for root in roots:
        if root in path.parents:
            return path, path.relative_to(root).as_posix()
    return path, path.as_posix()


def known_errors(modules, names, extra_files=()):
    """User-facing exception names, including subclasses declared in the modules and their dependencies."""
    pattern = re.compile(r"^\s*class\s+\w+\(.*(?:Error|Warning|Denied)", re.M)
    trees = []
    for name in sorted(dependency_closure(modules, names)):
        for path, parts in walk_module(modules[name][0]):
            if path.suffix != ".py":
                continue
            try:
                text = read_text(path)
                if pattern.search(text):
                    trees.append(ast.parse(text))
            except (SyntaxError, ValueError, UnicodeDecodeError):
                pass  # reported as unscanned if the module is scanned
    for path in extra_files:
        try:
            trees.append(ast.parse(read_text(path)))
        except (SyntaxError, ValueError, UnicodeDecodeError):
            pass  # reported as unscanned by scan_modules
    return error_subclasses(trees)


def make_ids_unique(rows):
    groups = {}
    for row in rows:
        groups.setdefault(row["id"], []).append(row)
    for identifier, group in groups.items():
        if len(group) > 1:
            for row in group:
                row.setdefault("base", identifier)
                where = row["file"] if row["module"] == "core" else row["file"].split("/", 1)[1]
                row["id"] = "%s@%s" % (identifier, where)
    groups = {}
    for row in rows:
        groups.setdefault(row["id"], []).append(row)
    for identifier, group in groups.items():
        if len(group) > 1:
            for ordinal, row in enumerate(sorted(group, key=lambda r: (r["file"], r["line"])), 1):
                if ordinal > 1:
                    row.setdefault("base", identifier)
                    row["id"] = "%s~%d" % (identifier, ordinal)
    if len({row["id"] for row in rows}) != len(rows):
        raise AssertionError("ledger ids are not unique")


def scan_modules(config):
    """(rows, unscanned, noise) for the modules in port.json."""
    version = odoo_major(config["odoo_version"])
    modules = discover_modules(config["addons_paths"])
    missing = [m for m in config["modules"] if m not in modules]
    if missing:
        raise UsageError("modules not found in addons_paths: %s" % ", ".join(missing))
    core = {}
    for value in config.get("core_sources") or []:
        path, label = resolve_core_source(value, config["addons_paths"])
        core[label] = path
    errors = known_errors(modules, config["modules"], [p for p in core.values() if p.suffix == ".py"])
    rows, unscanned, noise = [], [], {}

    def count(label):
        noise[label] = noise.get(label, 0) + 1

    for module in config["modules"]:
        module_dir, manifest = modules[module]
        installed = {os.path.normpath(f).replace(os.sep, "/")
                     for key in ("data", "init_xml", "update_xml") for f in manifest.get(key, [])}
        if not manifest:
            raise UsageError("manifest of %s is empty or not readable" % module)
        for path, parts in walk_module(module_dir):
            relative = "/".join(parts)
            file = "%s/%s" % (module, relative)
            suffix = path.suffix.lower()
            in_static = parts[0] == "static"
            try:
                if suffix == ".py" and not in_static and relative != "__manifest__.py":
                    rows.extend(scan_python(PyFile(read_text(path)), module, file, version, errors))
                elif suffix in (".js", ".ts") and parts[:2] == ("static", "src"):
                    rows.extend(scan_js(read_text(path), module, file))
                elif suffix == ".xml" and parts[:2] == ("static", "src"):
                    tree, lines = parse_xml(path.read_bytes())
                    rows.extend(scan_templates(tree, lines, module, file, True))
                elif suffix in (".xml", ".csv") and not in_static:
                    found = (scan_xml(path.read_bytes(), module, file, noise) if suffix == ".xml"
                             else scan_csv(read_text(path), module, file, path.name))
                    if relative not in installed:
                        # Demo or never installed by the manifest: its plain records are not rules.
                        for row in found:
                            if row["kind"] == "data":
                                count("data record in a demo or unlisted file")
                        found = [row for row in found if row["kind"] != "data"]
                    rows.extend(found)
            except (SyntaxError, ValueError, UnicodeDecodeError, csv.Error, expat.ExpatError,
                    ET.ParseError, RecursionError, KeyError, OSError) as error:
                reason = "%s: %s" % (type(error).__name__, error)
                unscanned.append({"file": file, "reason": reason})
                rows.append(unscanned_row(module, file, reason, path))
    for label, path in core.items():
        try:
            if path.suffix == ".py":
                rows.extend(scan_python(PyFile(read_text(path)), "core", label, version, errors, label))
            else:
                rows.extend(scan_js(read_text(path), "core", label, label))
        except (SyntaxError, ValueError, UnicodeDecodeError, RecursionError, KeyError, OSError) as error:
            reason = "%s: %s" % (type(error).__name__, error)
            unscanned.append({"file": label, "reason": reason})
            rows.append(unscanned_row("core", label, reason, path))
    make_ids_unique(rows)
    rows.sort(key=lambda r: r["id"])
    return rows, unscanned, noise


def merge_rows(old_rows, new_rows):
    """Carry statuses over. Returns (added, changed, removed, renamed) ids."""
    old = {row["id"]: row for row in old_rows}
    matched = {}

    def base(row):
        return row.get("base", row["id"])

    def keep(row, previous):
        for key in ("status", "unit", "reason", "approved", "was"):
            if key in previous:
                row[key] = previous[key]

    # Same id, same source.
    for row in new_rows:
        previous = old.get(row["id"])
        if previous is not None and previous["hash"] == row["hash"]:
            matched[row["id"]] = old.pop(row["id"])
            keep(row, previous)
    # Same source under an id whose disambiguating suffix changed.
    left = {}
    for previous in old.values():
        left.setdefault((base(previous), previous["hash"]), []).append(previous)
    renamed = []
    for row in new_rows:
        candidates = left.get((base(row), row["hash"]))
        if row["id"] in matched or not candidates:
            continue
        previous = next((c for c in candidates if c["file"] == row["file"]), candidates[0])
        candidates.remove(previous)
        matched[row["id"]] = old.pop(previous["id"])
        keep(row, previous)
        renamed.append(row["id"])
    added, changed = [], []
    for row in new_rows:
        if row["id"] in matched:
            continue
        previous = old.pop(row["id"], None)
        if previous is None:
            added.append(row["id"])
            continue
        was = previous["status"] if previous["status"] != "open" else previous.get("was")
        if was:
            row["was"] = was
        changed.append(row["id"])
    return added, changed, sorted(old), renamed


# ---------------------------------------------------------------------------
# extenders

def module_touches(module_dir, version):
    """What one module extends: models by _inherit, JS patches and view inheritance by module."""
    touches = {"inherit": [], "own": set(), "patches": [], "views": []}
    for path, parts in walk_module(module_dir):
        suffix = path.suffix.lower()
        try:
            if suffix == ".py" and parts[0] != "static" and parts[-1] != "__manifest__.py":
                for node in ast.walk(ast.parse(read_text(path))):
                    if isinstance(node, ast.ClassDef):
                        name, inherit = model_of(node, version)
                        if name:
                            touches["own"].add(name)
                            touches["inherit"].extend(inherit)
            elif suffix in (".js", ".ts") and parts[:2] == ("static", "src"):
                source = read_text(path)
                if "patch(" not in source:
                    continue
                imports = {}
                for match in re.finditer(r"^import\s+([^;'\"]+?)\s+from\s+[\"']@([\w]+)/", source, re.M):
                    for name in re.findall(r"[A-Za-z_$][\w$]*", re.sub(r"[\w$]+\s+as\s+", "", match.group(1))):
                        imports[name] = match.group(2)
                for match in re.finditer(r"(?<![\w$.])patch\(\s*([A-Za-z_$][\w$]*)", mask_js(source)):
                    if match.group(1) in imports:
                        touches["patches"].append(imports[match.group(1)])
            elif suffix == ".xml":
                root, _lines = parse_xml(path.read_bytes())
                for element in root.iter():
                    reference = element.get("t-inherit")
                    if element.tag == "field" and element.get("name") == "inherit_id":
                        reference = element.get("ref")
                    elif element.tag == "template":
                        reference = element.get("inherit_id") or reference
                    if reference and "." in reference:
                        touches["views"].append(reference.split(".", 1)[0])
        except (SyntaxError, ValueError, UnicodeDecodeError, expat.ExpatError, ET.ParseError, RecursionError):
            touches.setdefault("unreadable", []).append("/".join(parts))
    return touches


def bundle_additions(manifest, target):
    """Entries a manifest puts into the asset bundles that `target` defines, test files left out."""
    count = 0
    assets = manifest.get("assets")
    for bundle, entries in (assets.items() if isinstance(assets, dict) else []):
        if not bundle.startswith(target + ".") or "test" in bundle:
            continue
        for entry in entries:
            path = entry[-1] if isinstance(entry, (list, tuple)) and entry else entry
            if "/tests/" not in str(path):
                count += 1
    return count


def find_extenders(modules, target, version, cache):
    def touches(name):
        if name not in cache:
            cache[name] = module_touches(modules[name][0], version)
        return cache[name]

    if target not in modules:
        raise UsageError("module not found in addons_paths: %s" % target)
    dependents = {target}
    while True:
        more = {name for name, (_dir, manifest) in modules.items()
                if name not in dependents and dependents & set(manifest.get("depends", []))}
        if not more:
            break
        dependents |= more
    target_models = touches(target)["own"]
    result = []
    for name in sorted(dependents - {target}):
        found = touches(name)
        models = sorted(set(found["inherit"]) & target_models)
        entry = {
            "module": name,
            "auto_install": bool(modules[name][1].get("auto_install")),
            "inherits": sum(1 for m in found["inherit"] if m in target_models),
            "patches": found["patches"].count(target),
            "views": found["views"].count(target),
            "assets": bundle_additions(modules[name][1], target),
            "models": models,
            "unreadable": found.get("unreadable", []),
        }
        if any(entry[k] for k in ("inherits", "patches", "views", "assets", "unreadable")):
            result.append(entry)
    return result


# ---------------------------------------------------------------------------
# comparison

MISSING = object()


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def numbers_equal(expected, actual, tolerance):
    if expected == actual:
        return True
    if not tolerance:
        return False
    try:
        return abs(expected - actual) <= tolerance * max(1, abs(expected))
    except OverflowError:
        return False


def decimals(number):
    try:
        exponent = Decimal(repr(number)).normalize().as_tuple().exponent
    except (InvalidOperation, ValueError):
        return 0
    return max(0, -exponent) if isinstance(exponent, int) else 0


def canonical(value):
    """One string per distinct JSON value: 3 and 3.0 are the same, false and 0 are not."""
    if isinstance(value, dict):
        return "{%s}" % ",".join("%s:%s" % (json.dumps(k), canonical(value[k])) for k in sorted(value))
    if isinstance(value, list):
        return "[%s]" % ",".join(canonical(v) for v in value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return json.dumps(value)


def compare_values(expected, actual, tolerance, path="$"):
    """None when equal, else (path, likely cause, expected, actual) for the first difference."""
    def differ(cause):
        return (path, cause, expected, actual)

    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in list(expected) + [k for k in actual if k not in expected]:
            left, right = expected.get(key, MISSING), actual.get(key, MISSING)
            sub = "%s.%s" % (path, key)
            if left is MISSING:
                return (sub, "null vs missing" if right is None else "extra key", "(missing)", right)
            if right is MISSING:
                return (sub, "null vs missing" if left is None else "missing key", left, "(missing)")
            found = compare_values(left, right, tolerance, sub)
            if found:
                return found
        return None
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return differ("array length")
        for left, right in zip(expected, actual):
            found = compare_values(left, right, tolerance, path + "[]")
            if found:
                if sorted(map(canonical, expected)) == sorted(map(canonical, actual)):
                    return differ("order only")
                return found
        return None
    if isinstance(expected, bool) or isinstance(actual, bool):
        if expected is actual:
            return None
        if expected is None or actual is None:
            return differ("false vs null" if False in (expected, actual) else "value differs")
        if is_number(expected) or is_number(actual):
            return differ("bool vs number")
        return differ("value differs")
    if is_number(expected) and is_number(actual):
        if numbers_equal(expected, actual, tolerance):
            return None
        if expected == -actual:
            return differ("sign flipped")
        unit = Decimal(1).scaleb(-max(decimals(expected), decimals(actual)))
        try:
            gap = abs(Decimal(repr(expected)) - Decimal(repr(actual)))
        except (InvalidOperation, ValueError):
            gap = None
        if gap is not None and gap == unit:
            return differ("one smallest-unit off (rounding)")
        return differ("value differs")
    if (is_number(expected) and isinstance(actual, str)) or (is_number(actual) and isinstance(expected, str)):
        return differ("number vs string")
    if type(expected) is type(actual) and expected == actual:
        return None
    if isinstance(expected, (dict, list)) or isinstance(actual, (dict, list)):
        return differ("type differs")
    return differ("value differs")


def compare_case(case, answer, tolerance, error_compare):
    if answer is None:
        return ("$", "no answer from runner", case.get("output", case.get("error")), "(nothing)")
    got_error = "error" in answer
    if got_error and answer["error"]["type"] == "NotPorted":
        return ("$", "not ported", case.get("output", case.get("error")), answer["error"])
    if "error" in case:
        if not got_error:
            return ("$", "error expected but got output", case["error"], answer["output"])
        expected, actual = case["error"], answer["error"]
        if expected.get("type") != actual["type"]:
            return ("$error.type", "error type", expected, actual)
        if error_compare != "type" and expected.get("message") != actual["message"]:
            return ("$error.message", "error wording only", expected, actual)
        return None
    if got_error:
        return ("$", "output expected but got error", case["output"], answer["error"])
    return compare_values(case["output"], answer["output"], tolerance)


# ---------------------------------------------------------------------------
# recordings and the runner

def strict_json(text):
    def constant(name):
        raise ValueError("%s is not JSON" % name)

    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("repeated key")
        return result

    return json.loads(text, parse_constant=constant, object_pairs_hook=pairs)


def read_cases(path, unit):
    cases = []
    for number, line in enumerate(read_text(path).split("\n"), 1):
        if not line.strip():
            continue
        try:
            case = strict_json(line)
            if not isinstance(case, dict) or not isinstance(case.get("id"), str) or "input" not in case:
                raise ValueError("needs id and input")
            if ("output" in case) == ("error" in case) or case.get("unit") != unit:
                raise ValueError("needs this unit and exactly one of output or error")
        except ValueError as error:
            raise ValueError("%s line %d: %s" % (path.name, number, error))
        cases.append(case)
    return cases


class Recording:
    """One unit's recording and what is wrong with it: problems is a list of (code, text)."""

    def __init__(self, port, config, unit, files=("cases.jsonl", "heldout.jsonl")):
        self.dir = port.unit_dir(unit)
        self.unit = unit
        self.problems = []
        meta_path = self.dir / "recorded-from.json"
        for required in (meta_path, self.dir / "cases.jsonl"):
            if not required.is_file():
                raise UsageError("unit %r is not recorded: missing %s" % (unit, required))
        self.meta = read_json(meta_path)
        self.tolerance = self.meta.get("float_tolerance") or 0
        self.error_compare = self.meta.get("error_compare") or "type+message"
        self.warnings = list(self.meta.get("warnings") or [])
        hashes = self.meta.get("sha256") or {}
        if self.meta.get("unit") != unit:
            self.bad("intact", "recorded-from.json belongs to unit %r" % self.meta.get("unit"))
        if not is_number(self.tolerance) or self.error_compare not in ("type", "type+message"):
            self.bad("intact", "recorded-from.json has an unknown comparison setting")
            self.tolerance, self.error_compare = 0, "type+message"

        self.cases = {}
        for name in files:
            path = self.dir / name
            self.cases[name] = []
            if not path.is_file():
                if name in hashes:
                    self.bad("intact", "%s is missing" % name)
                continue
            if hashes.get(name) != sha256_file(path):
                self.bad("intact", "%s does not match its recorded hash" % name)
            try:
                self.cases[name] = read_cases(path, unit)
            except ValueError as error:
                self.bad("intact", "unreadable recording: %s" % error if name == "cases.jsonl"
                         else "unreadable recording: heldout.jsonl")
        identifiers = [c["id"] for group in self.cases.values() for c in group]
        if len(identifiers) != len(set(identifiers)):
            self.bad("intact", "the recording repeats a case id")

        scenarios = [p for p in (self.dir / "scenario.py", self.dir / "scenario.mjs") if p.is_file()]
        self.scenario = None
        if "scenario" not in hashes:
            self.bad("intact", "recorded-from.json has no scenario hash")
        else:
            self.scenario = next((p for p in scenarios if sha256_file(p) == hashes["scenario"]), None)
            if self.scenario is None:
                self.bad("intact", "the scenario is missing or changed since recording")

        if odoo_major(self.meta.get("odoo_version") or "0") != odoo_major(config["odoo_version"]):
            self.bad("stale", "recorded on Odoo %s, port.json says %s"
                     % (self.meta.get("odoo_version"), config["odoo_version"]))
        sources = self.meta.get("sources") or {}
        if not sources:
            self.bad("stale", "recorded-from.json lists no source files, so currency cannot be checked")
        roots = [port.root]
        for addons in config["addons_paths"]:
            roots += [Path(addons), Path(addons).parent, Path(addons).parent.parent]
        for source, recorded in sorted(sources.items()):
            candidates = [Path(source)] if Path(source).is_absolute() else [r / source for r in roots]
            found = next((c for c in candidates if c.is_file()), None)
            if found is None:
                self.bad("stale", "source file is gone: %s" % source)
            elif sha256_file(found) != recorded:
                self.bad("stale", "source changed since recording: %s" % source)

        self.small_domain = self.meta.get("small_domain") or self.scenario_small_domain()

    def bad(self, code, text):
        self.problems.append((code, text))

    def scenario_small_domain(self):
        if self.scenario is None:
            return None
        text = read_text(self.scenario)
        match = re.search(r"^(?:export\s+const\s+)?SMALL_DOMAIN\s*=\s*(['\"])(.+?)\1", text, re.M)
        return match.group(2) if match else None

    def loosenings(self):
        notes = []
        if self.tolerance:
            notes.append("FLOAT_TOLERANCE=%s" % self.tolerance)
        if self.error_compare != "type+message":
            notes.append("ERROR_COMPARE=%s" % self.error_compare)
        if self.small_domain:
            notes.append("SMALL_DOMAIN=%r" % self.small_domain)
        notes += ["recorder warning: %s" % w for w in self.warnings]
        return "; ".join(notes) if notes else "exact comparison, no warnings"


def run_runner(port, config, cases, timeout):
    """(answers by id, faults as (code, text), stderr)."""
    command = config.get("runner")
    if not command or not isinstance(command, list):
        raise UsageError("port.json has no runner")
    cwd = port.root / config.get("runner_cwd", ".")
    payload = "".join(
        json.dumps({"id": c["id"], "unit": c["unit"], "input": c["input"]}, ensure_ascii=False) + "\n"
        for c in cases).encode("utf-8")
    faults = []
    try:
        process = subprocess.Popen(command, cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=True)
    except OSError as error:
        raise UsageError("cannot start the runner: %s" % error)
    try:
        stdout, stderr = process.communicate(payload, timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_group(process)
        stdout, stderr = process.communicate()
        faults.append(("runner", "runner did not finish within %s seconds" % timeout))
    except BaseException:
        kill_group(process)
        raise
    if process.returncode != 0 and not faults:
        faults.append(("runner", "runner exited with code %s" % process.returncode))

    wanted = {c["id"] for c in cases}
    answers, junk, repeated = {}, 0, set()
    lines = stdout.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    for raw in lines:
        try:
            answer = strict_json(raw.rstrip(b"\r").decode("utf-8"))
            if not isinstance(answer, dict) or set(answer) not in ({"id", "output"}, {"id", "error"}):
                raise ValueError("not an answer")
            if not isinstance(answer["id"], str) or answer["id"] not in wanted:
                raise ValueError("unknown id")
            if "error" in answer:
                error = answer["error"]
                if not (isinstance(error, dict) and set(error) == {"type", "message"}
                        and isinstance(error["type"], str) and isinstance(error["message"], str)):
                    raise ValueError("bad error")
        except (ValueError, UnicodeDecodeError, RecursionError):
            junk += 1
            continue
        if answer["id"] in answers:
            repeated.add(answer["id"])
        answers[answer["id"]] = answer
    if junk:
        faults.append(("junk", "%d stdout line(s) that are not answers" % junk))
    if repeated:
        faults.append(("duplicate", "%d case id(s) answered more than once" % len(repeated)))
    return answers, faults, stderr.decode("utf-8", "replace")


def kill_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        process.kill()


def group_mismatches(cases, answers, recording):
    groups = {}
    for case in cases:
        found = compare_case(case, answers.get(case["id"]), recording.tolerance, recording.error_compare)
        if found is None:
            continue
        path, cause, expected, actual = found
        group = groups.setdefault((path, cause), {"path": path, "cause": cause, "count": 0, "examples": []})
        group["count"] += 1
        group["examples"].append({"case": case["id"], "input": case["input"], "expected": expected,
                                  "actual": actual})
    ordered = sorted(groups.values(), key=lambda g: (-g["count"], g["path"], g["cause"]))
    for number, group in enumerate(ordered, 1):
        group["id"] = "g%d" % number
    return ordered


def trim_group(group, show):
    trimmed = {k: group[k] for k in ("id", "path", "cause", "count")}
    trimmed["examples"] = [
        {"case": e["case"], "input": shorten(e["input"]), "expected": shorten(e["expected"]),
         "actual": shorten(e["actual"])} for e in group["examples"][:show]]
    return trimmed


def print_group(group, out):
    out("  %s  %d case(s)  %s  at %s" % (group["id"], group["count"], group["cause"], group["path"]))
    for example in group.get("examples", []):
        out("      case     %s" % example["case"])
        out("      input    %s" % example["input"])
        out("      expected %s" % example["expected"])
        out("      actual   %s" % example["actual"])


# ---------------------------------------------------------------------------
# diff, gate, done

def evaluate_gate(port, config, unit, timeout):
    """The whole gate for one unit, without writing anything."""
    recording = Recording(port, config, unit)
    failures = list(recording.problems)
    cases = recording.cases.get("cases.jsonl", [])
    heldout = recording.cases.get("heldout.jsonl", [])
    everything = cases + heldout
    groups, held_groups = [], []
    ran = False
    if not any(code == "intact" for code, _text in failures):
        answers, faults, _stderr = run_runner(port, config, everything, timeout)
        ran = True
        failures += faults
        groups = group_mismatches(cases, answers, recording)
        held_groups = group_mismatches(heldout, answers, recording)
        for group in groups:
            failures.append(("mismatch:" + group["cause"], "%d case(s): %s at %s"
                             % (group["count"], group["cause"], group["path"])))
        for group in held_groups:
            failures.append(("heldout:" + group["cause"], "%d held-out case(s): %s at %s"
                             % (group["count"], group["cause"], group["path"])))
    outcomes = {}
    for case in everything:
        if "output" in case:
            key = ("output", canonical(case["output"]))
        else:
            error = case["error"]
            key = ("error", str(error.get("type") if isinstance(error, dict) else error))
        outcomes[key] = outcomes.get(key, 0) + 1
    errors = sum(1 for c in everything if "error" in c)
    if not everything:
        failures.append(("size", "the recording holds no case"))
    elif not recording.small_domain:
        enough = len(outcomes) >= 5 or (len(outcomes) >= 2 and min(outcomes.values()) >= 5)
        if len(everything) < 20 or not enough:
            failures.append(("size", "%d case(s) and %d distinct outcome(s), the rarest reached by %d; needs 20 "
                             "cases and either 5 outcomes or at least 2 that each have 5 cases"
                             % (len(everything), len(outcomes), min(outcomes.values()))))
    ledger = port.ledger()
    rows = [r for r in ledger["rows"] if r["status"] == "ported" and r["unit"] == unit]
    if not rows:
        failures.append(("no-rows", "no ledger row is ported to %s" % unit))
    needing = [r["id"] for r in rows if r["kind"] in NEED_ERROR_CASE]
    if needing and not errors:
        failures.append(("no-error", "rows %s are ported here but the recording holds no error"
                         % ", ".join(needing[:5])))
    return {
        "unit": unit, "passed": ran and not failures, "failures": failures,
        "loosenings": recording.loosenings(), "cases": len(cases), "heldout": len(heldout),
        "errors": errors, "distinct_outcomes": len(outcomes), "rows": len(rows),
        "sha256": recording.meta.get("sha256"), "sources": recording.meta.get("sources"),
    }


def fix_for(codes):
    order = ("intact", "stale", "runner", "junk", "duplicate", "heldout", "mismatch", "size", "no-rows",
             "no-error", "open-rows", "ledger", "no-recording", "not-gated")
    present = {c.split(":")[0] for c in codes}
    for code in order:
        if code in present:
            return FIX["protocol" if code in ("junk", "duplicate") else code]
    return FIX["usage"]


def command_diff(port, args, out):
    config = port.config()
    recording = Recording(port, config, args.unit, files=("cases.jsonl",))
    if recording.problems:
        out("DIFF REFUSED %s: the recording cannot be used" % args.unit)
        for _code, text in recording.problems:
            out("  %s" % text)
        out(fix_for([c for c, _t in recording.problems]))
        return 1
    cases = recording.cases["cases.jsonl"]
    answers, faults, stderr = run_runner(port, config, cases, args.timeout)
    groups = group_mismatches(cases, answers, recording)
    wrong = sum(g["count"] for g in groups)
    passed = bool(cases) and not faults and not wrong
    report = {
        "unit": args.unit, "passed": passed, "cases": len(cases), "matched": len(cases) - wrong,
        "loosenings": recording.loosenings(), "faults": [text for _code, text in faults],
        "groups": [trim_group(g, max(args.show, 1)) for g in groups],
    }
    codes = [c for c, _t in faults] + (["mismatch"] if wrong else [])
    fix = None if passed else fix_for(codes) if codes else FIX["size"]
    if fix:
        report["fix"] = fix
    write_json(recording.dir / "last-diff.json", report)
    shown = report["groups"]
    if args.group:
        shown = [g for g in shown if g["id"] == args.group]
        if not shown:
            raise UsageError("no group %s; groups: %s" % (args.group, ", ".join(g["id"] for g in report["groups"])))
    if args.json:
        out(json.dumps(dict(report, groups=shown), indent=1, ensure_ascii=False))
    else:
        out("DIFF %s %s: %d of %d cases match (%s)" % (
            "PASS" if passed else "FAIL", args.unit, len(cases) - wrong, len(cases), recording.loosenings()))
        for _code, text in faults:
            out("  runner fault: %s" % text)
        for group in shown:
            print_group(group, out)
        if faults and stderr.strip():
            out("  runner log (end): %s" % shorten(stderr[-1500:], 1500))
    if fix and not args.json:
        out(fix)
    return 0 if passed else 1


def command_gate(port, args, out):
    config = port.config()
    result = evaluate_gate(port, config, args.unit, args.timeout)
    out("GATE %s %s (%s)" % ("PASS" if result["passed"] else "FAIL", args.unit, result["loosenings"]))
    out("  %d cases + %d held out, %d errors, %d distinct outcomes, %d ledger rows" % (
        result["cases"], result["heldout"], result["errors"], result["distinct_outcomes"], result["rows"]))
    for _code, text in result["failures"]:
        out("  %s" % text)
    codes = [c for c, _t in result["failures"]]
    if not result["passed"]:
        out(fix_for(codes))
    write_json(port.unit_dir(args.unit) / "last-gate.json",
               dict(result, at=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")))
    return 0 if result["passed"] else 1


def command_done(port, args, out):
    config = port.config()
    ledger = port.ledger()
    failures, loosenings = [], []
    rows, _unscanned, _noise = scan_modules(config)
    fresh = {r["id"]: r["hash"] for r in rows}
    stored = {r["id"]: r["hash"] for r in ledger["rows"]}
    drift = sorted(k for k in set(fresh) | set(stored) if fresh.get(k) != stored.get(k))
    if drift:
        failures.append(("ledger", "%d ledger row(s) no longer match the source, e.g. %s"
                         % (len(drift), ", ".join(drift[:5]))))
    if not ledger["rows"]:
        failures.append(("ledger", "the ledger has no rows"))
    open_rows = [r["id"] for r in ledger["rows"] if r["status"] not in STATUSES or r["status"] == "open"]
    if open_rows:
        failures.append(("open-rows", "%d row(s) still open:\n      %s" % (
            len(open_rows), "\n      ".join(open_rows[:30] + (["..."] if len(open_rows) > 30 else [])))))
    for row in ledger["rows"]:
        if row["status"] in ("server", "platform", "dropped") and not (row.get("reason") or "").strip():
            failures.append(("open-rows", "%s is %s without a reason" % (row["id"], row["status"])))
        if row["status"] == "dropped" and not (row.get("approved") or "").strip():
            failures.append(("open-rows", "%s is dropped without the user's approval" % row["id"]))
        if row["status"] == "platform" and row["kind"] in NEVER_PLATFORM:
            failures.append(("open-rows", "%s cannot be platform" % row["id"]))
    units_dir = port.dir / "units"
    units = {p.name for p in units_dir.iterdir() if p.is_dir()} if units_dir.is_dir() else set()
    units |= {r["unit"] or "(none)" for r in ledger["rows"] if r["status"] == "ported"}
    for unit in sorted(units):
        directory = units_dir / unit
        if not (directory / "recorded-from.json").is_file() or not (directory / "cases.jsonl").is_file():
            failures.append(("no-recording", "unit %s has no recording" % unit))
            continue
        last = directory / "last-gate.json"
        previous = read_json(last) if last.is_file() else {}
        meta = read_json(directory / "recorded-from.json")
        if not previous.get("passed") or previous.get("sha256") != meta.get("sha256") \
                or previous.get("sources") != meta.get("sources"):
            failures.append(("not-gated", "unit %s: last gate did not pass on this recording" % unit))
        result = evaluate_gate(port, config, unit, args.timeout)
        if result["loosenings"] != "exact comparison, no warnings":
            loosenings.append("%s: %s" % (unit, result["loosenings"]))
        for code, text in result["failures"]:
            failures.append((code, "unit %s: %s" % (unit, text)))
    counts = {}
    for row in ledger["rows"]:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    out("DONE %s (%s)" % ("FAIL" if failures else "PASS",
                          " | ".join(loosenings) if loosenings else "exact comparison, no warnings"))
    out("  %d units, rows: %s" % (len(units), ", ".join("%s %d" % (s, counts.get(s, 0)) for s in STATUSES)))
    for _code, text in failures:
        out("  %s" % text)
    if failures:
        out(fix_for([c for c, _t in failures]))
    return 1 if failures else 0


# ---------------------------------------------------------------------------
# other commands

def command_init(port, args, out):
    if port.config_path.exists():
        raise UsageError("%s already exists; change what is ported with `oa modules`" % port.config_path)
    addons = [str(Path(p).resolve()) for p in args.addons]
    names = [m.strip() for m in args.modules.split(",") if m.strip()]
    odoo_major(args.version)
    modules = discover_modules(addons)
    missing = [m for m in names if m not in modules]
    if missing or not names:
        raise UsageError("modules not found in addons_paths: %s" % (", ".join(missing) or "(none given)"))
    core = list(dict.fromkeys(args.core_source or []))
    for value in core:
        resolve_core_source(value, addons)
    (port.dir / "units").mkdir(parents=True, exist_ok=True)
    write_json(port.config_path, {
        "schema": PORT_SCHEMA, "odoo_version": args.version, "addons_paths": addons, "modules": names,
        "core_sources": core,
        "runner": shlex.split(args.runner) if args.runner else [], "runner_cwd": "."})
    for name in ("MAP.md", "DECISIONS.md", "GLOSSARY.md", "RULES.md"):
        path = port.dir / name
        if not path.exists():
            path.write_text("# %s\n" % name[:-3].title(), encoding="utf-8")
    out("wrote %s" % port.config_path)
    return 0


def split_names(values):
    return [name for value in values or [] for name in re.split(r"[,\s]+", value) if name]


def command_modules(port, args, out):
    config = port.config()
    addons = config["addons_paths"]
    names = list(config["modules"])
    core = list(config.get("core_sources") or [])
    add, remove = split_names(args.add), split_names(args.remove)
    if add:
        known = discover_modules(addons)
        missing = [m for m in add if m not in known]
        if missing:
            raise UsageError("modules not found in addons_paths: %s" % ", ".join(missing))
        names += [m for m in dict.fromkeys(add) if m not in names]
    absent = [m for m in remove if m not in names]
    if absent:
        raise UsageError("not in `modules`: %s" % ", ".join(absent))
    names = [m for m in names if m not in remove]
    if not names:
        raise UsageError("`modules` cannot be empty")

    def label(value):
        try:
            return resolve_core_source(value, addons)[1]
        except UsageError:
            return value  # a file that is gone can still be removed by the name it was added with

    for value in args.add_core or []:
        wanted = resolve_core_source(value, addons)[1]
        if wanted not in [label(c) for c in core]:
            core.append(value)
    for value in args.remove_core or []:
        kept = [c for c in core if c != value and label(c) != label(value)]
        if len(kept) == len(core):
            raise UsageError("not in `core_sources`: %s" % value)
        core = kept

    changed = names != config["modules"] or core != list(config.get("core_sources") or [])
    if changed:
        config.update(modules=names, core_sources=core)
        write_json(port.config_path, config)
    out("modules: %s" % ",".join(names))
    out("core_sources: %s" % (", ".join(core) or "(none)"))
    if changed:
        out("port.json updated; run `oa inventory` to refresh the ledger")
    return 0


def read_installed(values, root):
    """Module names from --installed: a comma list, or a file of names."""
    names = []
    for value in values:
        path = root / value
        text = read_text(path) if path.is_file() else value
        for name in split_names([text]):
            if not re.fullmatch(r"\w+", name):
                raise UsageError("--installed: no such file, and not a module name: %s" % name)
            names.append(name)
    return set(names)


def command_extenders(port, args, out):
    if args.addons:
        if not args.version:
            raise UsageError("--addons needs --version")
        addons, version, listed = args.addons, args.version, []
    else:
        config = port.config()
        addons, version, listed = config["addons_paths"], config["odoo_version"], config["modules"]
    modules = discover_modules(addons)
    installed = read_installed(args.installed, port.root) if args.installed else None
    result = find_extenders(modules, args.module, odoo_major(version), {})
    if installed is not None:
        result.sort(key=lambda e: (e["module"] not in installed, e["module"]))
    out("%d module(s) extend %s" % (len(result), args.module))
    for entry in result:
        flags = ""
        if installed is not None and entry["module"] in installed:
            flags += "[installed] "
        if entry["module"] in listed:
            flags += "[in port] "
        if entry["auto_install"]:
            flags += "auto_install "
        out("  %-40s %smodels=%d js_patches=%d views=%d assets=%d  %s" % (
            entry["module"], flags, entry["inherits"], entry["patches"], entry["views"], entry["assets"],
            ",".join(entry["models"])))
        for file in entry["unreadable"]:
            out("      not readable: %s" % file)
    if installed is not None:
        if args.module not in installed:
            out("WARNING: %s itself is not in the installed list" % args.module)
        unknown = sorted(installed - set(modules))
        if unknown:
            out("WARNING: installed but not in addons_paths, so not checked: %s" % ",".join(unknown))
        chosen = [args.module] + sorted(e["module"] for e in result if e["module"] in installed)
        out("--modules %s" % ",".join(chosen))
    return 0


def command_inventory(port, args, out):
    started = time.monotonic()
    config = port.config()
    old_rows = port.ledger()["rows"] if port.ledger_path.exists() else []
    rows, unscanned, noise = scan_modules(config)
    added, changed, removed, renamed = merge_rows(old_rows, rows)
    write_json(port.ledger_path, {
        "schema": LEDGER_SCHEMA, "odoo_version": config["odoo_version"], "modules": config["modules"],
        "unscanned": unscanned, "rows": rows})
    out("%d rows written to %s" % (len(rows), port.ledger_path))
    counts = {}
    for row in rows:
        counts[(row["kind"], row["module"])] = counts.get((row["kind"], row["module"]), 0) + 1
    columns = config["modules"] + (["core"] if config.get("core_sources") else [])
    width = max([len(m) for m in columns] + [8])
    header = "  %-12s %7s " % ("kind", "total") + " ".join("%*s" % (width, m) for m in columns)
    out(header)
    for kind in KINDS:
        per = [counts.get((kind, m), 0) for m in columns]
        if sum(per):
            out("  %-12s %7d " % (kind, sum(per)) + " ".join("%*d" % (width, n) for n in per))
    if noise:
        out("not turned into rows: " + ", ".join("%s %d" % item for item in sorted(noise.items())))
    if old_rows:
        out("new %d, changed (reopened) %d, removed %d, renamed (status kept) %d"
            % (len(added), len(changed), len(removed), len(renamed)))
        for label, identifiers in (("new", added), ("changed", changed), ("removed", removed),
                                   ("renamed", renamed)):
            for identifier in identifiers[:30]:
                out("  %s %s" % (label, identifier))
            if len(identifiers) > 30:
                out("  ... and %d more %s" % (len(identifiers) - 30, label))
    if unscanned:
        out("UNSCANNED files (%d), each has an open ledger row:" % len(unscanned))
        for entry in unscanned:
            out("  %s: %s" % (entry["file"], entry["reason"]))
    else:
        out("unscanned files: none")
    modules = discover_modules(config["addons_paths"])
    cache, outside = {}, {}
    for module in config["modules"]:
        for entry in find_extenders(modules, module, odoo_major(config["odoo_version"]), cache):
            if entry["module"] not in config["modules"]:
                outside.setdefault(entry["module"], (entry["auto_install"], []))[1].append(module)
    if outside:
        out("WARNING: %d module(s) in addons_paths extend these modules and are not in `modules`. "
            "Is any installed?" % len(outside))
        for name, (auto, targets) in sorted(outside.items()):
            out("  %s%s extends %s" % (name, " (auto_install)" if auto else "", ",".join(targets)))
    out("took %.1f s" % (time.monotonic() - started))
    return 0


def select_rows(rows, pattern, kind=None, status=None):
    return [r for r in rows
            if (pattern is None or r["id"] == pattern or fnmatch.fnmatchcase(r["id"], pattern))
            and (kind is None or r["kind"] == kind) and (status is None or r["status"] == status)]


def ledger_table(rows, args, out):
    """Counts per group, one column per status, most open rows first."""
    groups = {}
    for row in rows:
        name = row.get(args.by) or "(none)"
        counts = groups.setdefault(name, dict.fromkeys(STATUSES, 0))
        counts[row["status"]] += 1
    table = [dict({args.by: name}, **counts, total=sum(counts.values())) for name, counts in groups.items()]
    table.sort(key=lambda g: (-g["open"], g[args.by]))
    shown = table[:args.limit] if args.limit is not None else table
    if args.json:
        out(json.dumps(shown, indent=1, ensure_ascii=False))
        return 0
    columns = STATUSES + ("total",)
    out("".join("%9s" % c for c in columns) + "  " + args.by)
    for group in shown:
        out("".join("%9d" % group[c] for c in columns) + "  " + group[args.by])
    out("%d row(s) in %d group(s), %d shown" % (len(rows), len(table), len(shown)))
    return 0


def command_ledger(port, args, out):
    rows = select_rows(port.ledger()["rows"], args.match, args.kind, args.status)
    if args.by:
        return ledger_table(rows, args, out)
    limited = rows[:args.limit] if args.limit is not None else rows
    if args.json:
        out(json.dumps(limited, indent=1, ensure_ascii=False))
        return 0
    for row in limited:
        out("%-9s %s  (%s:%d)" % (row["status"], row["id"], row["file"], row["line"]))
        if row["detail"]:
            out("          %s" % shorten(row["detail"], 200))
    counts = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    out("%d row(s), %d shown: %s" % (len(rows), len(limited),
                                     ", ".join("%s %d" % (s, counts.get(s, 0)) for s in STATUSES)))
    return 0


def command_mark(port, args, out):
    def refuse(text):
        out("REFUSED: %s" % text)
        out(FIX["mark"])
        return 1

    ledger = port.ledger()
    rows = select_rows(ledger["rows"], args.match, args.kind)
    if not rows:
        raise UsageError("no row matches %r" % args.match)
    status = args.status
    reason = (args.reason or "").strip()
    approved = (args.approved or "").strip()
    if status == "ported":
        if not args.unit:
            return refuse("--status ported needs --unit")
        directory = port.unit_dir(args.unit)
        if not (directory / "cases.jsonl").is_file():
            return refuse("unit %s has no recording (%s is missing)" % (args.unit, directory / "cases.jsonl"))
    if status in ("server", "platform", "dropped") and not reason:
        return refuse("--status %s needs --reason" % status)
    if status == "dropped" and not approved:
        return refuse("--status dropped needs --approved with the user's words")
    if status == "platform":
        carrying = [r["id"] for r in rows if r["kind"] in NEVER_PLATFORM or ":unscanned:" in r["id"]]
        if carrying:
            return refuse("these rows always carry a rule and cannot be platform: %s" % ", ".join(carrying[:10]))
    for row in rows:
        out("%s %s -> %s  %s" % ("mark" if args.write else "would mark", row["status"], status, row["id"]))
        row["status"] = status
        row["unit"] = args.unit if status == "ported" else None
        row["reason"] = reason if status not in ("open", "ported") else None
        row["approved"] = approved if status == "dropped" else None
        row.pop("was", None)
    if args.write:
        write_json(port.ledger_path, ledger)
        out("%d row(s) written" % len(rows))
    else:
        out("%d row(s); nothing written, add --write to the `oa mark` command" % len(rows))
    return 0


# ---------------------------------------------------------------------------
# selftest

SELFTEST_MODEL = '''from odoo import api, fields, models
from odoo.exceptions import UserError


class ShopOrder(models.Model):
    _name = "shop.order"

    total = fields.Float(compute="_compute_total")

    def _compute_total(self):
        for line in self.lines:
            if line.qty < 0:
                raise UserError("Quantity must be positive")
'''

SELFTEST_RUNNER = r'''import json
import os
import sys
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

PLANT = os.environ.get("OA_PLANT", "")


class UserError(Exception):
    pass


def total(data):
    amount = Decimal(0)
    for line in data["lines"]:
        if line["qty"] < 0 and PLANT != "swallow":
            raise UserError("Quantity must be > 0" if PLANT == "wording" else "Quantity must be positive")
        amount += Decimal(repr(line["qty"])) * Decimal(repr(line["price"]))
    mode = ROUND_HALF_EVEN if PLANT == "half-even" else ROUND_HALF_UP
    result = float(amount.quantize(Decimal("0.01"), rounding=mode))
    if PLANT == "cent":
        result = round(result + 0.01, 2)
    names = [line["name"] for line in data["lines"]]
    if PLANT == "reorder":
        names.reverse()
    return {"total": result, "names": names, "note": None if PLANT == "false-null" else False}


requests = [json.loads(line) for line in sys.stdin]
if PLANT == "junk":
    print("starting up")
for number, request in enumerate(requests):
    try:
        answer = {"id": request["id"], "output": total(request["input"])}
    except UserError as error:
        answer = {"id": request["id"], "error": {"type": "UserError", "message": str(error)}}
    if PLANT == "missing" and number == 0:
        continue
    print(json.dumps(answer))
    if PLANT == "duplicate" and number == 0:
        print(json.dumps(answer))
'''


def selftest_cases(with_errors):
    cases = []
    ties = [0.125, 0.375, 0.625, 0.875]
    for number in range(40):
        price = ties[number % 4] if number < 8 else (number * 7 % 90) + 0.5
        lines = [{"name": "a%d" % number, "qty": 1, "price": price},
                 {"name": "b%d" % number, "qty": number % 3 if number >= 8 else 0, "price": 2.25}]
        case = {"id": "total-%06d" % number, "unit": "total", "input": {"lines": lines}}
        if with_errors and number % 7 == 6:
            lines[1]["qty"] = -1
            case["error"] = {"type": "UserError", "message": "Quantity must be positive"}
        else:
            amount = sum(Decimal(repr(x["qty"])) * Decimal(repr(x["price"])) for x in lines)
            case["output"] = {"total": float(amount.quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")),
                              "names": [x["name"] for x in lines], "note": False}
        cases.append(case)
    return cases


def selftest_record(port, source, with_errors=True):
    unit = port.unit_dir("total")
    unit.mkdir(parents=True, exist_ok=True)
    cases = selftest_cases(with_errors)
    split = {"cases.jsonl": [c for n, c in enumerate(cases) if n % 5 != 4 or n < 8],
             "heldout.jsonl": [c for n, c in enumerate(cases) if n % 5 == 4 and n >= 8]}
    (unit / "scenario.py").write_text('UNIT = "total"\n', encoding="utf-8")
    hashes = {"scenario": sha256_file(unit / "scenario.py")}
    for name, content in split.items():
        (unit / name).write_text("".join(json.dumps(c) + "\n" for c in content), encoding="utf-8")
        hashes[name] = sha256_file(unit / name)
    write_json(unit / "recorded-from.json", {
        "schema": "odoo-to-anything/recording@1", "unit": "total", "recorder": "python", "odoo_version": "20.0",
        "modules": {}, "user": None, "seed": 1, "float_tolerance": 0, "error_compare": "type+message",
        "sha256": hashes, "sources": {str(source): sha256_file(source)}, "warnings": []})


def selftest_project(base):
    addons = base / "addons"
    module = addons / "demo_shop"
    (module / "models").mkdir(parents=True)
    (module / "__manifest__.py").write_text("{'name': 'Demo', 'depends': []}\n", encoding="utf-8")
    source = module / "models" / "shop_order.py"
    source.write_text(SELFTEST_MODEL, encoding="utf-8")
    project = base / "project"
    project.mkdir()
    port = Port(project)
    (project / "runner.py").write_text(SELFTEST_RUNNER, encoding="utf-8")
    quiet = []
    run_cli(["init", "--version", "20.0", "--addons", str(addons), "--modules", "demo_shop"], project, quiet.append)
    config = port.config()
    config["runner"] = [sys.executable, "-B", "runner.py"]
    write_json(port.config_path, config)
    run_cli(["inventory"], project, quiet.append)
    selftest_record(port, source)
    code = run_cli(["mark", "--match", "*", "--status", "ported", "--unit", "total", "--write"],
                   project, quiet.append)
    if code != 0:
        raise AssertionError("selftest set-up failed: %s" % "\n".join(quiet))
    return port, source


def command_selftest(port, args, out):
    previous = os.environ.pop("OA_PLANT", None)
    base = Path(tempfile.mkdtemp(prefix="oa-selftest-")).resolve()
    failed = 0
    try:
        demo, source = selftest_project(base)
        config = demo.config()

        def codes_of_gate():
            result = evaluate_gate(demo, config, "total", 60)
            return result["passed"], {c for c, _t in result["failures"]}

        def right_port_passes(label):
            quiet = []
            os.environ.pop("OA_PLANT", None)
            results = [run_cli([name, "total"], demo.root, quiet.append) for name in ("diff", "gate")]
            results.append(run_cli(["done"], demo.root, quiet.append))
            if results != [0, 0, 0]:
                out("FAIL  the right port does not pass %s: %s" % (label, " / ".join(quiet)))
                return 1
            return 0

        failed += right_port_passes("at the start")
        if not failed:
            out("ok    right port passes diff, gate and done")

        def verdict(label, passed, codes, expected):
            refused = not passed and any(c == expected or c.split(":", 1)[-1] == expected for c in codes)
            out("%s  %s: %s" % ("ok  " if refused else "FAIL", label,
                                "refused (%s)" % expected if refused
                                else "NOT refused for %s, got passed=%s %s" % (expected, passed, sorted(codes))))
            return 0 if refused else 1

        for label, plant, expected in (
                ("cent off", "cent", "one smallest-unit off (rounding)"),
                ("half-to-even rounding", "half-even", "one smallest-unit off (rounding)"),
                ("false turned into null", "false-null", "false vs null"),
                ("swallowed error", "swallow", "error expected but got output"),
                ("changed error text", "wording", "error wording only"),
                ("missing answer", "missing", "no answer from runner"),
                ("duplicate answer", "duplicate", "duplicate"),
                ("junk on stdout", "junk", "junk"),
                ("reordered array", "reorder", "order only")):
            os.environ["OA_PLANT"] = plant
            passed, codes = codes_of_gate()
            for name in ("diff", "gate"):
                lines = []
                code = run_cli([name, "total"], demo.root, lines.append)
                text = "\n".join(lines)
                # diff and gate word a duplicate and a junk line as runner faults, not as a cause
                marker = {"duplicate": "answered more than once", "junk": "not answers"}.get(expected, expected)
                if code != 1 or marker not in text or not lines[-1].startswith("fix: "):
                    passed = True
                    out("      %s did not refuse it properly: exit %d %s" % (name, code, shorten(text, 300)))
            failed += verdict(label, passed, codes, expected)
            os.environ.pop("OA_PLANT", None)

        cases = demo.unit_dir("total") / "cases.jsonl"
        kept = cases.read_bytes()
        edited = kept.replace(b"Quantity must be positive", b"Quantity is positive")
        if edited == kept:
            raise AssertionError("selftest: the cases.jsonl plant changed nothing")
        cases.write_bytes(edited)
        passed, codes = codes_of_gate()
        failed += verdict("edited cases.jsonl", passed, codes, "intact")
        cases.write_bytes(kept)

        original = source.read_bytes()
        source.write_bytes(original + b"\n# changed\n")
        passed, codes = codes_of_gate()
        failed += verdict("stale source", passed, codes, "stale")
        source.write_bytes(original)

        selftest_record(demo, source, with_errors=False)
        passed, codes = codes_of_gate()
        failed += verdict("no recorded error with a ported raise row", passed, codes, "no-error")
        selftest_record(demo, source)
        failed += right_port_passes("after the plants")

        ledger = demo.ledger()
        ledger["rows"][0]["status"] = "open"
        write_json(demo.ledger_path, ledger)
        lines = []
        code = run_cli(["done"], demo.root, lines.append)
        refused = code == 1 and any("still open" in line for line in lines)
        out("%s  open ledger row for done: %s" % ("ok  " if refused else "FAIL",
                                                 "refused (open-rows)" if refused else "NOT refused"))
        failed += 0 if refused else 1
    finally:
        if previous is not None:
            os.environ["OA_PLANT"] = previous
        shutil.rmtree(base, ignore_errors=True)
    out("selftest %s" % ("PASS" if not failed else "FAIL (%d)" % failed))
    return 1 if failed else 0


# ---------------------------------------------------------------------------
# command line

def build_parser():
    parser = argparse.ArgumentParser(prog="oa", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="create port/port.json")
    init.add_argument("--version", required=True)
    init.add_argument("--addons", nargs="+", action="extend", required=True)
    init.add_argument("--modules", required=True, help="comma separated")
    init.add_argument("--runner")
    init.add_argument("--core-source", action="append", help="one core Python or JavaScript file; repeatable")
    modules = sub.add_parser("modules", help="show or change what is ported")
    modules.add_argument("--add", action="append", help="comma separated")
    modules.add_argument("--remove", action="append", help="comma separated")
    modules.add_argument("--add-core", action="append", metavar="FILE")
    modules.add_argument("--remove-core", action="append", metavar="FILE")
    extenders = sub.add_parser("extenders", help="which modules extend a module")
    extenders.add_argument("module")
    extenders.add_argument("--addons", nargs="+", action="extend", help="use these paths instead of port.json")
    extenders.add_argument("--version", help="Odoo version, with --addons")
    extenders.add_argument("--installed", action="append", help="installed modules: comma list or a file")
    sub.add_parser("inventory", help="write or refresh port/ledger.json")
    ledger = sub.add_parser("ledger", help="list ledger rows")
    ledger.add_argument("--kind", choices=KINDS)
    ledger.add_argument("--status", choices=STATUSES)
    ledger.add_argument("--match")
    ledger.add_argument("--limit", type=int)
    ledger.add_argument("--json", action="store_true")
    ledger.add_argument("--by", choices=("file", "model", "kind", "module"), help="count rows per group")
    mark = sub.add_parser("mark", help="set the status of rows")
    mark.add_argument("--match", required=True)
    mark.add_argument("--kind", choices=KINDS)
    mark.add_argument("--status", required=True, choices=STATUSES)
    mark.add_argument("--unit")
    mark.add_argument("--reason")
    mark.add_argument("--approved")
    mark.add_argument("--write", action="store_true")
    diff = sub.add_parser("diff", help="compare the port with a unit's recording")
    diff.add_argument("unit")
    diff.add_argument("--group")
    diff.add_argument("--show", type=int, default=1)
    diff.add_argument("--json", action="store_true")
    gate = sub.add_parser("gate", help="decide whether a unit is ported")
    gate.add_argument("unit")
    done = sub.add_parser("done", help="decide whether the whole port is finished")
    for command in (diff, gate, done):
        command.add_argument("--timeout", type=float, default=300)
    sub.add_parser("selftest", help="prove that diff and gate refuse planted wrong ports")
    return parser


def run_cli(argv, root, out):
    args = build_parser().parse_args(argv)
    handler = globals()["command_" + args.command]
    try:
        return handler(Port(root), args, out)
    except UsageError as error:
        out("error: %s" % error)
        out(FIX["usage"])
        return 2


def main():
    try:
        sys.exit(run_cli(sys.argv[1:], os.getcwd(), print))
    except BrokenPipeError:
        sys.stderr.close()
        sys.exit(1)


if __name__ == "__main__":
    main()
