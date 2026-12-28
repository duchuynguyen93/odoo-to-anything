"""Record what the original Odoo Python code does, as language-neutral JSONL.

Two entry modes (see references/formats.md):

    OA_SCENARIO=... OA_THROWAWAY_DB=db <odoo-python> odoo-bin shell -d db --no-http < record_odoo.py
    <odoo-python> record_odoo.py --scenario ... --odoo-root ...        # NEEDS_DB = False only

In shell mode this file is exec'ed from stdin: there is no __file__, and `env` is a global.
It supports Odoo 16 and later, so keep the syntax old and feature-detect every ORM call.
"""
import argparse
import collections
import contextlib
import datetime
import hashlib
import importlib.util
import json
import math
import os
import random
import smtplib
import sys
import traceback

SCHEMA = "odoo-to-anything/recording@1"
HELDOUT_MODULUS = 5
HELDOUT_MIN_CASES = 20


class Failure(Exception):
    """The recording cannot be made; nothing is written."""


class Refused(BaseException):
    """The code under test tried something forbidden. A BaseException, so that
    `except Exception` in that code cannot turn it into recorded behaviour."""


class CaseDone(Exception):
    """Raised to force the rollback of a case savepoint."""


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

def to_json(value, path="$", is_input=False):
    """Return `value` as plain JSON data with sorted keys, or raise Failure."""
    if value is None or value is True or value is False:
        return value
    if isinstance(value, str):
        return str.__str__(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if math.isfinite(value):
            return float(value)
        if is_input:
            raise Failure("%s: inputs must be plain JSON, got the float %r" % (path, value))
        name = "nan" if math.isnan(value) else ("inf" if value > 0 else "-inf")
        return {"$float": name}
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise Failure("%s: object keys must be strings, got %r" % (path, key))
        return {
            str(key): to_json(value[key], "%s.%s" % (path, key), is_input)
            for key in sorted(value)
        }
    if isinstance(value, (list, tuple)):
        return [to_json(item, "%s[%d]" % (path, i), is_input) for i, item in enumerate(value)]
    if not is_input:
        if isinstance(value, datetime.datetime):
            if value.utcoffset() is not None:
                value = value.astimezone(datetime.timezone.utc)
            return value.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(value, datetime.date):
            return value.strftime("%Y-%m-%d")
    kind = type(value).__name__
    if hasattr(value, "_name") and hasattr(value, "_ids"):
        kind = "recordset %s (return ids or chosen fields)" % value._name
    raise Failure("%s: JSON cannot hold a %s" % (path, kind))


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    with open(path, "rb") as handle:
        return sha256_bytes(handle.read())


# ---------------------------------------------------------------------------
# Scenario
# ---------------------------------------------------------------------------

def load_scenario(path):
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise Failure("scenario not found: %s" % path)
    sys.dont_write_bytecode = True
    sys.path.insert(0, os.path.dirname(path))
    spec = importlib.util.spec_from_file_location("oa_scenario", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["oa_scenario"] = module
    spec.loader.exec_module(module)
    for name in ("UNIT", "SOURCES", "inputs", "run"):
        if not hasattr(module, name):
            raise Failure("scenario must define %s" % name)
    compare = getattr(module, "ERROR_COMPARE", "type+message")
    if compare not in ("type", "type+message"):
        raise Failure('ERROR_COMPARE must be "type" or "type+message", got %r' % compare)
    return module


def hash_sources(sources, odoo_root):
    hashes = {}
    for source in sources:
        path = source if os.path.isabs(source) else os.path.join(odoo_root, source)
        if not os.path.isfile(path):
            path = _find_in_addons(source) or path
        if not os.path.isfile(path):
            raise Failure("SOURCES: no such file: %s" % path)
        hashes[os.path.abspath(path)] = sha256_file(path)
    return hashes


def helper_files(scenario_path):
    """Modules the scenario imported from port/units: changing one makes the recording stale too."""
    units = os.path.dirname(os.path.dirname(os.path.abspath(scenario_path))) + os.sep
    files = {os.path.abspath(getattr(m, "__file__", None) or "") for m in list(sys.modules.values())}
    return sorted(f for f in files if f.startswith(units) and f != os.path.abspath(scenario_path))


def _find_in_addons(source):
    """Packaged installs keep addons away from the Odoo root: ask Odoo where the module is."""
    parts = source.split("/")
    if "addons" not in parts:
        return None
    rest = parts[parts.index("addons") + 1:]
    if len(rest) < 2:
        return None
    try:
        from odoo.modules.module import get_module_path
        module_path = get_module_path(rest[0], display_warning=False)
    except Exception:  # noqa: BLE001
        return None
    return os.path.join(module_path, *rest[1:]) if module_path else None


def collect_inputs(module, seed):
    """Unique inputs in generation order, as canonical JSON strings."""
    unique = collections.OrderedDict()
    for index, data in enumerate(module.inputs(random.Random(seed))):
        unique[dumps(to_json(data, "inputs[%d]" % index, is_input=True))] = None
    if not unique:
        raise Failure("inputs() yielded nothing")
    return list(unique)


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def patched(target, name, value):
    had_own = name in vars(target)
    original = vars(target).get(name)
    setattr(target, name, value)
    try:
        yield
    finally:
        if had_own:
            setattr(target, name, original)
        else:
            delattr(target, name)


class Guard:
    def __init__(self):
        self.violation = None

    def forbid(self, message):
        def forbidden(*args, **kwargs):
            self.violation = message
            raise Refused(message)
        return forbidden

    def check(self):
        if self.violation:
            raise Refused(self.violation)


@contextlib.contextmanager
def no_network(guard):
    """Refuse the two ways Odoo code usually talks to the outside: `requests` and SMTP."""
    no_mail = guard.forbid("sending mail is refused while recording; use a neutralized database")
    with patched(smtplib.SMTP, "connect", no_mail):
        with no_http(guard):
            yield


@contextlib.contextmanager
def no_http(guard):
    try:
        import requests
    except ImportError:
        yield
        return
    forbidden = guard.forbid(
        "outgoing HTTP through `requests` is refused while recording; "
        "stub that call in the scenario if the rule does not depend on it")
    with patched(requests.Session, "send", forbidden):
        yield


@contextlib.contextmanager
def frozen_clock(now, cr):
    if not now:
        yield
        return
    try:
        import freezegun
    except ImportError:
        raise Failure("NOW is set but freezegun is not installed in this Python")
    moment = datetime.datetime.fromisoformat(now)
    with freezegun.freeze_time(moment):
        if cr is None:
            yield
        else:
            # cr.now() reads the database clock, which freezegun cannot reach.
            with patched(cr, "now", lambda: moment):
                yield


@contextlib.contextmanager
def no_transaction_end(guard, cr):
    from odoo import sql_db
    with patched(sql_db.Cursor, "commit", guard.forbid(
            "something called cr.commit(); recording never commits")):
        with patched(cr, "rollback", guard.forbid(
                "something called cr.rollback(), which would discard the fixtures")):
            yield


# ---------------------------------------------------------------------------
# Running cases
# ---------------------------------------------------------------------------

def clear_orm(env):
    """Drop caches and pending writes without flushing anything."""
    transaction = getattr(env, "transaction", None)
    if transaction is not None and hasattr(transaction, "clear"):
        transaction.clear()
    else:
        env.clear()
    env.cr.cache.clear()
    # Before Odoo 20 the ormcache is global to the registry and survives a rollback.
    for name in ("clear_all_caches", "clear_cache", "clear_caches"):
        method = getattr(env.registry, name, None)
        if method is not None:
            method()
            break


def error_of(exc):
    diag = getattr(exc, "diag", None)
    primary = getattr(diag, "message_primary", None)
    if primary:
        # The DETAIL lines of a database error carry row ids and timestamps.
        message = primary
    elif type(exc).__name__ == "RedirectWarning" and exc.args:
        message = str(exc.args[0])
    else:
        message = str(exc)
    return {"type": type(exc).__name__, "message": message}


def is_answer(exc, has_db):
    """False when the exception looks like a broken setup rather than Odoo answering a user."""
    if any(cls.__module__ == "odoo.exceptions" for cls in type(exc).__mro__):
        return True
    if not has_db:
        # A pure function may well answer with ValueError or AssertionError.
        return not isinstance(exc, (TypeError, KeyError, AttributeError, NameError, IndexError, ImportError))
    try:
        import psycopg2
    except ImportError:
        return False
    return isinstance(exc, psycopg2.IntegrityError)


def run_case(module, env, fixtures, data, guard):
    """Return ({"output": ...} or {"error": ...}, type name of a suspicious exception or None)."""
    result = {}
    suspicious = []

    def call():
        parsed = json.loads(data)
        extra = ()
        prepare = getattr(module, "prepare", None)
        if prepare is not None:
            try:
                extra = (prepare(env, fixtures, parsed),)
                if env is not None:
                    env.flush_all()
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                raise Failure(
                    "prepare() failed, so the scenario is broken (this is not behaviour).\n"
                    "  input %s\n  %s: %s" % (data[:300], type(exc).__name__, exc))
        try:
            value = module.run(env, fixtures, parsed, *extra)
            if env is not None:
                env.flush_all()
        except Exception as exc:  # noqa: BLE001
            result["error"] = error_of(exc)
            if not is_answer(exc, env is not None):
                suspicious.append(type(exc).__name__)
        else:
            result["output"] = to_json(value, "output")

    if env is None:
        call()
    else:
        try:
            with env.cr.savepoint():
                try:
                    call()
                finally:
                    clear_orm(env)
                raise CaseDone()
        except CaseDone:
            pass
        finally:
            clear_orm(env)
    guard.check()
    return result, suspicious[0] if suspicious else None


def same_answer(first, second, error_compare):
    if error_compare == "type" and "error" in first and "error" in second:
        return first["error"]["type"] == second["error"]["type"]
    return dumps(first) == dumps(second)


def run_all(module, env, fixtures, inputs, guard):
    unit = module.UNIT
    results = []
    suspicious = collections.Counter()

    def one(index):
        try:
            return run_case(module, env, fixtures, inputs[index], guard)
        except Failure as exc:
            raise Failure("case %s-%06d, %s" % (unit, index + 1, exc))

    for index in range(len(inputs)):
        result, kind = one(index)
        results.append(result)
        if kind:
            suspicious[kind] += 1
    # Second pass in reverse order: state leaking from one case to the next shows up.
    compare = getattr(module, "ERROR_COMPARE", "type+message")
    differing = []
    for index in reversed(range(len(inputs))):
        again = one(index)[0]
        if not same_answer(results[index], again, compare):
            differing.append((index, again))
    if differing:
        lines = ["unit %s is not deterministic: %d of %d cases answered differently the second time."
                 % (unit, len(differing), len(inputs))]
        for index, again in sorted(differing)[:10]:
            lines.append("  %s-%06d input %s" % (unit, index + 1, inputs[index][:200]))
            lines.append("    first  %s" % dumps(results[index])[:300])
            lines.append("    second %s" % dumps(again)[:300])
        lines.append("Freeze NOW, sort, and drop generated ids and sequence numbers from the output.")
        raise Failure("\n".join(lines))
    return results, suspicious


def case_env(env, module):
    """The env the cases run in: the scenario's user, language and time zone."""
    lang = getattr(module, "LANG", "en_US")
    tz = getattr(module, "TZ", "UTC")
    if not env["res.lang"].sudo().search([("code", "=", lang)]):
        raise Failure("LANG %r is not an active language in this database" % lang)
    context = dict(env.context, lang=lang, tz=tz)
    context.pop("allowed_company_ids", None)
    login = getattr(module, "USER", None)
    if not login:
        return env(context=context)
    user = env["res.users"].sudo().search([("login", "=", login)])
    if not user:
        raise Failure("USER %r: no active user has this login (create it in fixtures())" % login)
    main = user.company_id.id
    context["allowed_company_ids"] = [main] + [cid for cid in user.company_ids.ids if cid != main]
    return env(user=user.id, context=context)


def record_with_db(module, shell_env, inputs, guard):
    cr = shell_env.cr
    with no_transaction_end(guard, cr), no_network(guard), \
            frozen_clock(getattr(module, "NOW", None), cr):
        setup = getattr(module, "fixtures", None)
        fixtures = setup(shell_env) if setup else None
        shell_env.flush_all()
        guard.check()
        env = case_env(shell_env, module)
        clear_orm(env)
        return run_all(module, env, fixtures, inputs, guard)


def record_pure(module, inputs, guard):
    with no_network(guard), frozen_clock(getattr(module, "NOW", None), None):
        setup = getattr(module, "fixtures", None)
        fixtures = setup(None) if setup else None
        return run_all(module, None, fixtures, inputs, guard)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def write_recording(scenario_path, module, inputs, results, meta):
    unit = module.UNIT
    split = len(inputs) >= HELDOUT_MIN_CASES
    files = {"cases.jsonl": [], "heldout.jsonl": []}
    errors = collections.Counter()
    outputs = set()
    for index, (data, result) in enumerate(zip(inputs, results)):
        case = {"id": "%s-%06d" % (unit, index + 1), "unit": unit, "input": json.loads(data)}
        case.update(result)
        digest = sha256_bytes(("%d\n%s" % (meta["seed"], data)).encode("utf-8"))
        held = split and int(digest, 16) % HELDOUT_MODULUS == 0
        files["heldout.jsonl" if held else "cases.jsonl"].append(dumps(case) + "\n")
        if "error" in result:
            errors[result["error"]["type"]] += 1
        else:
            outputs.add(dumps(result["output"]))

    warnings = []
    total_errors = sum(errors.values())
    if total_errors * 3 > len(inputs):
        warnings.append("over a third of cases throw (%d of %d)" % (total_errors, len(inputs)))
    if not total_errors:
        warnings.append("no case throws")
    if meta["suspicious"]:
        kinds = ", ".join("%s %d" % item for item in sorted(meta["suspicious"].items()))
        warnings.append("cases threw exceptions that are not Odoo's answers to a user (%s): "
                        "this mostly means a broken setup" % kinds)
    if meta["superuser"]:
        warnings.append("ran as superuser")

    blobs = {name: "".join(lines).encode("utf-8") for name, lines in files.items()}
    record = {
        "schema": SCHEMA,
        "unit": unit,
        "recorder": "python",
        "odoo_version": meta["odoo_version"],
        "modules": meta["modules"],
        "user": meta["user"],
        "seed": meta["seed"],
        "float_tolerance": getattr(module, "FLOAT_TOLERANCE", 0),
        "error_compare": getattr(module, "ERROR_COMPARE", "type+message"),
        "counts": {
            "cases": len(files["cases.jsonl"]),
            "heldout": len(files["heldout.jsonl"]),
            "errors": total_errors,
            "distinct_outputs": len(outputs),
        },
        "sha256": {name: sha256_bytes(blob) for name, blob in blobs.items()},
        "sources": meta["sources"],
        "warnings": warnings,
    }
    record["sha256"]["scenario"] = sha256_file(scenario_path)
    if getattr(module, "SMALL_DOMAIN", None):
        record["small_domain"] = str(module.SMALL_DOMAIN)
    blobs["recorded-from.json"] = (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    folder = os.path.dirname(os.path.abspath(scenario_path))
    temporary = []
    try:
        for name, blob in blobs.items():  # recorded-from.json was added last
            target = os.path.join(folder, name)
            temporary.append((target + ".tmp", target))
            with open(target + ".tmp", "wb") as handle:
                handle.write(blob)
        for source, target in temporary:
            os.replace(source, target)
    finally:
        for source, _target in temporary:
            if os.path.exists(source):
                os.remove(source)

    counts = record["counts"]
    print("recorded %s: %d cases + %d held out (seed %d)"
          % (unit, counts["cases"], counts["heldout"], record["seed"]))
    detail = ", ".join("%s %d" % item for item in sorted(errors.items()))
    print("errors: %d%s" % (total_errors, " (%s)" % detail if detail else ""))
    print("distinct outputs: %d" % counts["distinct_outputs"])
    for warning in warnings:
        print("warning: %s" % warning)
    print("written to %s" % folder)


def record(scenario_path, seed, shell_env=None, odoo_root=None):
    import odoo.release
    module = load_scenario(scenario_path)
    needs_db = getattr(module, "NEEDS_DB", True)
    if needs_db and shell_env is None:
        raise Failure("this scenario needs a database: pipe this file into `odoo-bin shell -d <db>` "
                      "(NEEDS_DB = False is for pure functions)")
    if odoo_root is None:
        import odoo.tools
        odoo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(odoo.tools.__file__))))
    sources = hash_sources(module.SOURCES, odoo_root)
    inputs = collect_inputs(module, seed)
    meta = {
        "odoo_version": odoo.release.major_version,
        "modules": {},
        "user": None,
        "seed": seed,
        "sources": sources,
        "superuser": False,
    }
    guard = Guard()
    if needs_db:
        installed = shell_env["ir.module.module"].sudo().search([("state", "=", "installed")])
        meta["modules"] = {m.name: m.latest_version for m in installed.sorted("name")}
        meta["user"] = getattr(module, "USER", None)
        meta["superuser"] = not meta["user"]
        cr = shell_env.cr
        try:
            results, meta["suspicious"] = record_with_db(module, shell_env, inputs, guard)
        finally:
            clear_orm(shell_env)
            cr.rollback()
    else:
        results, meta["suspicious"] = record_pure(module, inputs, guard)
    guard.check()
    sources.update((path, sha256_file(path)) for path in helper_files(scenario_path))
    write_recording(scenario_path, module, inputs, results, meta)


def main():
    if "__file__" in globals():
        parser = argparse.ArgumentParser(description="Record pure Odoo functions (NEEDS_DB = False).")
        parser.add_argument("--scenario", required=True)
        parser.add_argument("--odoo-root", required=True)
        parser.add_argument("--seed", type=int, default=1)
        args = parser.parse_args()
        root = os.path.abspath(args.odoo_root)
        sys.path.insert(0, root)
        scenario, seed, shell_env = args.scenario, args.seed, None
    else:
        root = None
        scenario = os.environ.get("OA_SCENARIO")
        if not scenario:
            sys.exit("record_odoo: set OA_SCENARIO to the path of scenario.py")
        seed = int(os.environ.get("OA_SEED") or 1)
        shell_env = globals().get("env")
        if shell_env is not None:
            expected = os.environ.get("OA_THROWAWAY_DB")
            if expected != shell_env.cr.dbname:
                sys.exit("record_odoo: refused. OA_THROWAWAY_DB is %r but the connected database is %r. "
                         "Set it to the name of a throwaway copy, never production."
                         % (expected, shell_env.cr.dbname))
    try:
        record(scenario, seed, shell_env=shell_env, odoo_root=root)
    except (Failure, Refused) as exc:
        sys.exit("record_odoo: nothing written. %s" % exc)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        sys.exit("record_odoo: nothing written. The scenario or its fixtures failed (see above).")


if __name__ == "__main__":
    main()
