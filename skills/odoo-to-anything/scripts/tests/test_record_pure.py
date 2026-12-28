"""record_odoo.py in direct mode against a synthetic Odoo root: no Odoo, no database."""
import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

RECORDER = Path(__file__).resolve().parents[1] / "record_odoo.py"

SCENARIO = """
from odoo.tools.mini import double
from helper import OFFSET

UNIT = "mini"
SOURCES = ["odoo/tools/mini.py"]
NEEDS_DB = False


def inputs(rng):
    for i in range(60):
        yield i


def run(env, fx, data):
    return double(data) + OFFSET
"""


class RecordPure(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "odoo_root"
        self.unit = Path(folder.name).resolve() / "port" / "units" / "mini"
        self.write(self.root / "odoo" / "__init__.py", "")
        self.write(self.root / "odoo" / "release.py", 'version_info = (99, 0)\nmajor_version = "99.0"\n')
        self.write(self.root / "odoo" / "tools" / "__init__.py", "")
        self.write(self.root / "odoo" / "tools" / "mini.py", "def double(x):\n    return x * 2\n")
        self.write(self.unit / "helper.py", "OFFSET = 1\n")

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")

    def record(self, scenario=SCENARIO, seed=1):
        self.write(self.unit / "scenario.py", scenario)
        return subprocess.run(
            [sys.executable, str(RECORDER), "--scenario", str(self.unit / "scenario.py"),
             "--odoo-root", str(self.root), "--seed", str(seed)],
            capture_output=True, text=True, timeout=120)

    def recorded(self):
        return json.loads((self.unit / "recorded-from.json").read_text(encoding="utf-8"))

    def lines(self, name):
        return [json.loads(line) for line in (self.unit / name).read_text(encoding="utf-8").splitlines()]

    def test_recording_and_helper_in_sources(self):
        done = self.record()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.lines("cases.jsonl")) + len(self.lines("heldout.jsonl")), 60)
        self.assertEqual(self.recorded()["odoo_version"], "99.0")
        self.assertEqual(
            sorted(Path(p).name for p in self.recorded()["sources"]), ["helper.py", "mini.py"])
        self.assertEqual(self.recorded()["warnings"], ["no case throws"])

    def test_heldout_depends_on_the_seed(self):
        held = []
        for seed in (1, 1, 2):
            self.assertEqual(self.record(seed=seed).returncode, 0)
            held.append([case["input"] for case in self.lines("heldout.jsonl")])
        self.assertEqual(held[0], held[1])
        self.assertNotEqual(held[0], held[2])

    def test_prepare_result_is_passed_to_run(self):
        done = self.record(SCENARIO.replace("def run(env, fx, data):", textwrap.dedent("""\
            def prepare(env, fx, data):
                return data * 10


            def run(env, fx, data, ready):""")).replace("double(data) + OFFSET", "ready + OFFSET"))
        self.assertEqual(done.returncode, 0, done.stderr)
        for case in self.lines("cases.jsonl"):
            self.assertEqual(case["output"], case["input"] * 10 + 1)

    def test_failing_prepare_writes_nothing(self):
        done = self.record(SCENARIO + "\n\ndef prepare(env, fx, data):\n    raise ValueError('no journal')\n")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("prepare() failed", done.stderr)
        self.assertIn("input 0", done.stderr)
        self.assertIn("ValueError: no journal", done.stderr)
        self.assertFalse((self.unit / "cases.jsonl").exists())

    def test_nondeterminism_is_refused(self):
        done = self.record(SCENARIO + "\nimport random\n\n\ndef run(env, fx, data):\n    return random.random()\n")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("not deterministic", done.stderr)
        self.assertFalse((self.unit / "cases.jsonl").exists())

    def test_warns_about_setup_exceptions_only(self):
        done = self.record(SCENARIO + textwrap.dedent("""

            def run(env, fx, data):
                if data % 10 == 0:
                    raise KeyError("missing")
                if data % 10 == 1:
                    raise ValueError("a real answer")
                return data
            """))
        self.assertEqual(done.returncode, 0, done.stderr)
        warnings = " ".join(self.recorded()["warnings"])
        self.assertIn("(KeyError 6)", warnings)
        self.assertNotIn("ValueError", warnings)


if __name__ == "__main__":
    unittest.main()
