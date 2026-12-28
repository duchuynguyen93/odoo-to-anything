"""Tests for odoo_to_anything.py. Run: python3 -m unittest discover -s scripts/tests"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import odoo_to_anything as oa  # noqa: E402

MODEL = '''from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


class ShopError(UserError):
    pass


class ShopOrder(models.Model):
    _name = "shop.order"
    _inherit = ["mail.thread", "shop.mixin"]

    _unique_uuid = models.Constraint("unique (uuid)", "Already there")
    _uuid_index = models.Index("(uuid)")
    _sql_constraints = [("positive", "check(total > 0)", "Total must be positive")]

    name = fields.Char()
    state = fields.Selection([("draft", "Draft")])
    total = fields.Float(compute="_compute_total", store=True)

    @api.depends("lines")
    def _compute_total(self):
        if not self:
            raise UserError(self.env._("No %s", "order"))
        for line in self:
            if line.qty < 0:
                raise ShopError(f"Bad {line.qty}")

    @api.constrains("name")
    def _check_name(self):
        raise ValidationError(_("Name {} is taken").format(self.name))

    @api.ondelete(at_uninstall=False)
    def _unlink_except_done(self):
        pass

    def write(self, vals):
        return super().write(vals)


class ShopLine(models.Model):
    _inherit = "shop.line"

    _unique_uuid = models.Constraint("unique (uuid)", "Already there")
'''

CONTROLLER = '''from odoo import http


class Shop(http.Controller):
    @http.route("/shop", auth="public", type="jsonrpc")
    def index(self):
        return self._helper()

    def _helper(self):
        return 1
'''

XML = '''<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <record id="rule_company" model="ir.rule">
        <field name="model_id" ref="model_shop_order"/>
        <field name="domain_force">[("company_id", "in", company_ids)]</field>
    </record>
    <record id="cron_clean" model="ir.cron"><field name="code">model._clean()</field></record>
    <record id="access_x" model="ir.access"><field name="operation">r</field></record>
    <record id="action_orders" model="ir.actions.act_window"><field name="name">Orders</field></record>
    <record id="view_order" model="ir.ui.view">
        <field name="model">shop.order</field>
        <field name="arch" type="xml">
            <form>
                <field name="total" readonly="state != 'draft'"/>
                <field name="total" readonly="state != 'draft'"/>
                <xpath expr="//field[@name='name']" position="attributes">
                    <attribute name="invisible">not total</attribute>
                </xpath>
            </form>
        </field>
    </record>
</odoo>
'''

JS = r'''import { patch } from "@web/core/utils/patch";
// patch(Nothing, { commented() {} })
const re = /[{}]\//g;
const text = `a ${ { b: "}" }.b } } {`;

export class Cart extends Base {
    static template = "x";
    total = 0;
    onClick = () => { if (this.total) { this.clear(); } };
    get amount() { return 4 / 2 / 1; }
    set amount(value) { this.total = value; }
    static create(a = {}, { b } = {}) { return new Cart(); }
    async *walk() {}
    clear() { super.clear(...arguments); return this.items.filter((x) => { return x; }); }
}

export const helpers = {
    value: 3,
    round(amount) { return amount; },
    split: (amount) => amount / 2,
    join: async function (parts) { return parts; },
};

export function rounding(value) { return value; }
export const tax = (value) => value;

patch(Order.prototype, {
    setup() { super.setup(...arguments); },
    get total() { return 1; },
    label: "x",
});
patch(Order, extra);
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="oa-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)

    def write(self, relative, text):
        path = self.base / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def module(self, name, depends=(), data=(), demo=()):
        self.write("addons/%s/__manifest__.py" % name, "{'name': %r, 'depends': %r, 'data': %r, 'demo': %r}\n"
                   % (name, list(depends), list(data), list(demo)))
        return "addons/%s/" % name

    def cli(self, *argv):
        lines = []
        code = oa.run_cli(list(argv), self.base / "project", lines.append)
        return code, "\n".join(lines)

    def project(self, modules="shop", version="20.0"):
        (self.base / "project").mkdir(exist_ok=True)
        code, text = self.cli("init", "--version", version, "--addons", str(self.base / "addons"),
                              "--modules", modules)
        self.assertEqual(code, 0, text)
        return oa.Port(self.base / "project")

    def shop(self):
        root = self.module("shop", data=[
            "./views/order.xml", "security/ir.access.csv", "security/ir.model.access.csv"])
        self.write(root + "models/order.py", MODEL)
        self.write(root + "controllers/main.py", CONTROLLER)
        self.write(root + "views/order.xml", XML)
        self.write(root + "security/ir.access.csv",
                   "id,name,model_id,group_id/id,operation,domain\n"
                   "rule_c,Company,shop.order,,crud,\"[('company_id', 'in', company_ids)]\"\n")
        self.write(root + "security/ir.model.access.csv",
                   "id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink\n"
                   "access_o,o,model_shop_order,base.group_user,1,0,0,0\n")
        self.write(root + "static/src/cart.js", JS)
        self.write(root + "tests/test_x.py", "class T(models.Model):\n    _name = 'no'\n    def a(self): pass\n")


class InventoryTest(Base):
    def rows(self):
        self.shop()
        port = self.project()
        code, text = self.cli("inventory")
        self.assertEqual(code, 0, text)
        return port, {r["id"]: r for r in port.ledger()["rows"]}

    def test_python_rows(self):
        _port, rows = self.rows()
        expected = {
            "shop:constraint:shop.order._unique_uuid", "shop:constraint:shop.line._unique_uuid",
            "shop:constraint:shop.order.positive", "shop:constraint:shop.order._check_name",
            "shop:field:shop.order.state", "shop:field:shop.order.total", "shop:method:shop.order._compute_total",
            "shop:ondelete:shop.order._unlink_except_done", "shop:crud:shop.order.write",
            "shop:raise:shop.order._compute_total#1", "shop:raise:shop.order._compute_total#2",
            "shop:raise:shop.order._check_name#1", "shop:route:Shop.index",
            "shop:method:controllers/main.py:Shop._helper",
        }
        self.assertEqual(expected - set(rows), set())
        self.assertNotIn("shop:field:shop.order.name", rows)
        self.assertFalse([i for i in rows if "_uuid_index" in i or "tests/" in i])
        self.assertIn("UserError: No %s", rows["shop:raise:shop.order._compute_total#1"]["detail"])
        self.assertIn("ShopError: Bad {line.qty}", rows["shop:raise:shop.order._compute_total#2"]["detail"])
        self.assertIn("Name {} is taken", rows["shop:raise:shop.order._check_name#1"]["detail"])
        self.assertIn("calls super()", rows["shop:crud:shop.order.write"]["detail"])

    def test_xml_and_csv_rows(self):
        _port, rows = self.rows()
        self.assertEqual(rows["shop:rule:rule_company"]["kind"], "rule")
        self.assertIn("shop:rule:access_x", rows)
        self.assertIn("shop:cron:cron_clean", rows)
        self.assertNotIn("shop:data:action_orders", rows)
        self.assertIn("operation=crud", rows["shop:access:rule_c"]["detail"])
        self.assertIn("company_ids", rows["shop:access:rule_c"]["detail"])
        self.assertIn("perm_read=1", rows["shop:access:access_o"]["detail"])
        views = [r for r in rows.values() if r["kind"] == "view"]
        self.assertEqual(len(views), 3, [r["id"] for r in views])

    def test_js_rows(self):
        _port, rows = self.rows()
        prefix = "shop:js:static/src/cart.js:"
        names = {i[len(prefix):] for i in rows if i.startswith(prefix)}
        self.assertEqual(names, {
            "Cart.onClick", "Cart.amount:get", "Cart.amount:set", "Cart.create:static", "Cart.walk",
            "Cart.clear", "helpers.round", "helpers.split", "helpers.join", "rounding", "tax"})
        patches = {i.split("cart.js:")[1] for i in rows if rows[i]["kind"] == "js_patch"}
        self.assertEqual(patches, {
            "Order.prototype.setup", "Order.prototype.total:get", "Order.prototype.label", "Order"})

    def test_rerun_keeps_status_moves_lines_and_reopens_changes(self):
        port, rows = self.rows()
        code, text = self.cli("mark", "--match", "shop:method:*", "--status", "server", "--reason", "r", "--write")
        self.assertEqual(code, 0, text)
        kept = ("shop:constraint:shop.order._check_name", "shop:crud:shop.order.write")
        for identifier in kept:
            code, text = self.cli("mark", "--match", identifier, "--status", "server", "--reason", "r", "--write")
            self.assertEqual(code, 0, text)
        before = port.ledger_path.read_bytes()
        self.cli("inventory")
        self.assertEqual(before, port.ledger_path.read_bytes())

        source = self.base / "addons/shop/models/order.py"
        source.write_text("\n\n" + MODEL.replace('@api.depends("lines")', '@api.depends("lines", "name")'),
                          encoding="utf-8")
        self.cli("inventory")
        after = {r["id"]: r for r in port.ledger()["rows"]}
        self.assertEqual(set(after), set(rows))
        changed = after["shop:method:shop.order._compute_total"]
        self.assertEqual((changed["status"], changed["was"]), ("open", "server"))
        self.assertEqual(after["shop:method:controllers/main.py:Shop._helper"]["status"], "server")
        for identifier in kept:
            self.assertEqual(after[identifier]["status"], "server", identifier)
            self.assertEqual(after[identifier]["line"], rows[identifier]["line"] + 2)

    def test_unscanned_file_is_a_row(self):
        self.shop()
        self.write("addons/shop/models/broken.py", "def (:\n")
        port = self.project()
        code, text = self.cli("inventory")
        self.assertIn("UNSCANNED files (1)", text)
        row = next(r for r in port.ledger()["rows"] if r["name"] == "unscanned")
        self.assertEqual(row["status"], "open")
        code, text = self.cli("mark", "--match", row["id"], "--status", "platform", "--reason", "x")
        self.assertEqual(code, 1, text)

    def test_model_name_without_name(self):
        tree = oa.ast.parse("class ShopThing(models.Model):\n    _inherit = ['a.b']\n")
        self.assertEqual(oa.model_of(tree.body[0], 18)[0], "a.b")
        self.assertEqual(oa.model_of(tree.body[0], 20)[0], "shop.thing")

    def test_extenders(self):
        self.shop()
        self.write(self.module("shop_extra", ["shop"]) + "models/o.py",
                   "class O(models.Model):\n    _inherit = 'shop.order'\n")
        self.write(self.module("shop_js", ["shop_extra"]) + "static/src/p.js",
                   'import { Cart } from "@shop/cart";\npatch(Cart.prototype, { a() {} });\n')
        self.module("shop_idle", ["shop"])
        self.project()
        code, text = self.cli("extenders", "shop")
        self.assertEqual(code, 0, text)
        self.assertIn("2 module(s)", text)
        self.assertNotIn("shop_idle", text)
        _code, text = self.cli("inventory")
        self.assertIn("WARNING: 2 module(s)", text)


OWL = '''<?xml version="1.0" encoding="UTF-8"?>
<templates xml:space="preserve">
    <t t-name="shop.Screen">
        <button t-att-disabled="!this.order.lines.length" t-on-click="refund">Refund</button>
        <button disabled="false">A</button>
        <input disabled="disabled" readonly="true"/>
        <Pay isDisabled="this.locked" readonly="this.ui.isSmall"/>
        <t t-if="this.total &gt;
                 0"><span/></t>
        <t t-elif="this.total"><span/></t>
        <div t-att-readonly="x" t-att-required="y" t-att-class="z"/>
    </t>
    <t t-inherit="base.Dialog" t-inherit-mode="extension">
        <xpath expr="//button" position="attributes">
            <attribute name="t-if">this.props.canClose</attribute>
        </xpath>
    </t>
</templates>
'''

QWEB = '''<odoo>
    <template id="receipt"><div t-if="order.tip"/></template>
    <record id="view_q" model="ir.ui.view">
        <field name="type">qweb</field>
        <field name="arch" type="xml"><t t-name="q"><a disabled="not ok" t-if="ok"/></t></field>
    </record>
    <record id="view_form" model="ir.ui.view">
        <field name="model">shop.order</field>
        <field name="arch" type="xml">
            <form><field name="a" readonly="state"/><templates><t t-name="card"><t t-if="record.a"/></t></templates></form>
        </field>
    </record>
</odoo>
'''


class TemplateTest(Base):
    def templates(self, owl=OWL):
        root = self.module("shop", data=["views/q.xml"])
        self.write(root + "static/src/screen.xml", owl)
        self.write(root + "views/q.xml", QWEB)
        port = self.project()
        code, text = self.cli("inventory")
        self.assertEqual(code, 0, text)
        return port, [r for r in port.ledger()["rows"] if r["kind"] == "template"]

    def test_conditions_and_literals(self):
        port, rows = self.templates()
        found = sorted((r["name"].split("#")[0], r["detail"].split("; ", 1)[1]) for r in rows)
        self.assertEqual(found, sorted([
            ("shop.Screen.t-att-disabled", "t-att-disabled=!this.order.lines.length"),
            ("shop.Screen.isDisabled", "isDisabled=this.locked"),
            ("shop.Screen.readonly", "readonly=this.ui.isSmall"),
            ("shop.Screen.t-if", "t-if=this.total > 0"),
            ("shop.Screen.t-elif", "t-elif=this.total"),
            ("shop.Screen.t-att-readonly", "t-att-readonly=x"),
            ("shop.Screen.t-att-required", "t-att-required=y"),
            ("base.Dialog.t-if", "t-if=this.props.canClose"),
            ("receipt.t-if", "t-if=order.tip"),
            ("view_q:q.disabled", "disabled=not ok"),
            ("view_q:q.t-if", "t-if=ok"),
            ("view_form:card.t-if", "t-if=record.a"),
        ]))
        code, text = self.cli("mark", "--match", "shop:template:*", "--status", "platform", "--reason", "r",
                              "--write")
        self.assertEqual(code, 0, text)

    def test_ids_survive_moved_lines_and_new_duplicates(self):
        port, rows = self.templates()
        identifier = next(r["id"] for r in rows if ".t-att-disabled#" in r["id"])
        self.cli("mark", "--match", identifier, "--status", "server", "--reason", "r", "--write")
        twice = OWL.replace('<button disabled="false">A</button>',
                            '<button t-att-disabled="!this.order.lines.length" t-on-click="refund">Refund</button>')
        self.write("addons/shop/static/src/screen.xml", twice.replace("<templates", "\n\n<templates"))
        self.cli("inventory")
        after = {r["id"]: r for r in port.ledger()["rows"]}
        self.assertEqual(sorted(after[i]["status"] for i in (identifier, identifier + "~2")), ["open", "server"])

    def test_broken_template_file_is_a_row(self):
        _port, _rows = self.templates("<templates><t t-name='x'>")
        self.assertIn("shop:data:unscanned:shop/static/src/screen.xml",
                      {r["id"] for r in _port.ledger()["rows"]})


class SuffixStatusTest(Base):
    ONE = "class A(models.Model):\n    _name = 'a'\n\n    def f(self):\n        return 1\n"
    OTHER = "class A2(models.Model):\n    _inherit = 'a'\n\n    def f(self):\n        return 2\n"

    def test_status_follows_the_unchanged_row_to_its_suffixed_id(self):
        root = self.module("shop")
        self.write(root + "models/one.py", self.ONE)
        port = self.project()
        self.cli("inventory")
        self.cli("mark", "--match", "shop:method:a.f", "--status", "server", "--reason", "r", "--write")
        self.write(root + "models/two.py", self.OTHER)
        _code, text = self.cli("inventory")
        self.assertIn("renamed (status kept) 1", text)
        rows = {r["id"]: r["status"] for r in port.ledger()["rows"]}
        self.assertEqual(rows, {"shop:method:a.f@models/one.py": "server",
                                "shop:method:a.f@models/two.py": "open"})
        (self.base / "addons/shop/models/two.py").unlink()
        self.cli("inventory")
        self.assertEqual({r["id"]: r["status"] for r in port.ledger()["rows"]}, {"shop:method:a.f": "server"})

    def test_one_status_goes_to_one_row(self):
        old = [{"id": "x", "hash": "h", "file": "f", "status": "server"}]
        new = [{"id": "x@a", "base": "x", "hash": "h", "file": "a", "status": "open"},
               {"id": "x@b", "base": "x", "hash": "h", "file": "b", "status": "open"}]
        added, _changed, removed, renamed = oa.merge_rows(old, new)
        self.assertEqual(([r["status"] for r in new], added, removed, renamed),
                         (["server", "open"], ["x@b"], [], ["x@a"]))


class CompanyAndDataTest(Base):
    def test_check_company(self):
        root = self.module("shop")
        self.write(root + "models/m.py",
                   "class A(models.Model):\n    _name = 'a'\n    _check_company_auto = True\n"
                   "    b = fields.Many2one('b', check_company=True)\n"
                   "    c = fields.Many2one('b', check_company=False)\n\n\n"
                   "class B(models.Model):\n    _name = 'b'\n    _check_company_auto = False\n")
        port = self.project()
        self.cli("inventory")
        self.assertEqual({r["id"] for r in port.ledger()["rows"]},
                         {"shop:constraint:a._check_company_auto", "shop:field:a.b"})

    def test_data_rows_only_from_files_the_manifest_installs(self):
        def xml(prefix):
            return ('<odoo><record id="%s_thing" model="x.y"/>'
                    '<record id="%s_cron" model="ir.cron"/></odoo>') % (prefix, prefix)

        root = self.module("shop", data=["data/real.xml"], demo=["data/demo.xml"])
        for name in ("real", "demo", "loose"):
            self.write(root + "data/%s.xml" % name, xml(name))
        self.write(root + "data/broken.xml", "<odoo>")
        port = self.project()
        _code, text = self.cli("inventory")
        self.assertIn("data record in a demo or unlisted file 2", text)
        self.assertEqual({r["id"] for r in port.ledger()["rows"]}, {
            "shop:data:real_thing", "shop:cron:real_cron", "shop:cron:demo_cron", "shop:cron:loose_cron",
            "shop:data:unscanned:shop/data/broken.xml"})


class LedgerTableTest(Base):
    def test_by(self):
        self.shop()
        self.project()
        self.cli("inventory")
        self.cli("mark", "--match", "shop:js:*", "--status", "platform", "--reason", "r", "--write")
        code, text = self.cli("ledger", "--by", "kind", "--json")
        self.assertEqual(code, 0, text)
        table = json.loads(text)
        self.assertEqual([g["open"] for g in table], sorted((g["open"] for g in table), reverse=True))
        js = next(g for g in table if g["kind"] == "js")
        self.assertEqual((js["open"], js["platform"], js["total"]), (0, 11, 11))
        for by in ("file", "model", "module"):
            code, text = self.cli("ledger", "--by", by)
            self.assertEqual(code, 0, text)
        _code, text = self.cli("ledger", "--by", "model", "--kind", "js", "--status", "platform", "--json")
        self.assertEqual(json.loads(text), [{"model": "(none)", "open": 0, "ported": 0, "server": 0,
                                             "platform": 11, "dropped": 0, "total": 11}])


class CoreSourceTest(Base):
    CORE = ("@overload\ndef float_round(value, digits: int) -> float: ...\n\n\n"
            "def float_round(value, digits):\n    if digits < 0:\n        raise ValueError('x')\n"
            "    return round(value, digits)\n")
    CURRENCY = ("class ResCurrency(models.Model):\n    _name = 'res.currency'\n\n"
                "    def round(self, amount):\n        raise UserError('no')\n")

    def root(self):
        self.write("odoo/release.py", "version_info = (20, 0)\n")
        self.write("odoo/tools/float_utils.py", self.CORE)
        self.write("odoo/addons/base/models/res_currency.py", self.CURRENCY)
        self.module("shop")
        (self.base / "project").mkdir(exist_ok=True)

    def init(self, *extra):
        return self.cli("init", "--version", "20.0", "--addons", str(self.base / "addons"), "--modules", "shop",
                        *extra)

    def test_core_rows_drift_and_done(self):
        self.root()
        code, text = self.init("--core-source", "odoo/tools/float_utils.py",
                               "--core-source", "odoo/addons/base/models/res_currency.py")
        self.assertEqual(code, 0, text)
        code, text = self.cli("inventory")
        self.assertEqual(code, 0, text)
        port = oa.Port(self.base / "project")
        rows = {r["id"]: r for r in port.ledger()["rows"]}
        self.assertEqual(set(rows), {
            "core:method:odoo/tools/float_utils.py.float_round", "core:method:res.currency.round",
            "core:raise:res.currency.round#1"})
        self.assertTrue(all(r["module"] == "core" for r in rows.values()))
        self.write("odoo/tools/float_utils.py", self.CORE.replace("round(value", "round(-value"))
        code, text = self.cli("done")
        self.assertIn("no longer match the source", text)

    def test_missing_core_source(self):
        self.root()
        code, text = self.init("--core-source", "odoo/tools/nothing.py")
        self.assertEqual(code, 2, text)

    def test_modules_command_and_second_init(self):
        self.root()
        self.module("shop_extra", ["shop"])
        self.assertEqual(self.init()[0], 0)
        code, text = self.init()
        self.assertEqual(code, 2)
        self.assertIn("oa modules", text)
        code, text = self.cli("modules", "--add", "shop_extra", "--add-core", "odoo/tools/float_utils.py")
        self.assertEqual(code, 0, text)
        config = oa.Port(self.base / "project").config()
        self.assertEqual((config["modules"], config["core_sources"]),
                         (["shop", "shop_extra"], ["odoo/tools/float_utils.py"]))
        self.assertEqual(self.cli("modules", "--add", "nothing")[0], 2)
        self.assertEqual(self.cli("modules", "--remove", "shop,shop_extra")[0], 2)
        code, text = self.cli("modules", "--remove", "shop_extra", "--remove-core",
                              str(self.base / "odoo/tools/float_utils.py"))
        self.assertEqual(code, 0, text)
        config = oa.Port(self.base / "project").config()
        self.assertEqual((config["modules"], config["core_sources"]), (["shop"], []))


class ExtendersTest(Base):
    def test_assets_installed_and_before_init(self):
        self.module("pos")
        self.write("addons/asset_only/__manifest__.py",
                   "{'name': 'a', 'depends': ['pos'], 'assets': {'pos._assets_pos': ['asset_only/static/src/**/*',"
                   " ('include', 'x')]}}\n")
        self.write("addons/test_only/__manifest__.py",
                   "{'name': 't', 'depends': ['pos'], 'assets': {'pos.assets_prod': ['test_only/static/tests/a.js'],"
                   " 'web.assets_backend': ['test_only/static/src/a.js']}}\n")
        self.write(self.module("z_model", ["pos"]) + "models/m.py",
                   "class A(models.Model):\n    _name = 'x'\n")
        self.write("addons/pos/models/p.py", "class P(models.Model):\n    _name = 'pos.order'\n")
        self.write("addons/z_model/models/n.py", "class B(models.Model):\n    _inherit = 'pos.order'\n")
        (self.base / "project").mkdir()
        base = ["extenders", "pos", "--addons", str(self.base / "addons"), "--version", "20.0"]
        code, text = self.cli(*base)
        self.assertEqual(code, 0, text)
        self.assertIn("asset_only", text)
        self.assertNotIn("test_only", text)
        self.assertNotIn("--modules", text)
        code, text = self.cli(*base, "--installed", "pos,z_model,ghost")
        lines = text.split("\n")
        self.assertTrue(lines[1].strip().startswith("z_model"), text)
        self.assertIn("[installed]", lines[1])
        self.assertIn("ghost", text)
        self.assertEqual(lines[-1], "--modules pos,z_model")
        self.write("project/installed.txt", "pos\nasset_only, z_model\n")
        _code, text = self.cli(*base, "--installed", "installed.txt")
        self.assertEqual(text.split("\n")[-1], "--modules pos,asset_only,z_model")
        self.assertEqual(self.cli(*base, "--installed", "gone.txt")[0], 2)
        self.assertEqual(self.cli("extenders", "pos", "--addons", str(self.base / "addons"))[0], 2)


class OutcomeRuleTest(unittest.TestCase):
    def gate(self, cases):
        base = Path(tempfile.mkdtemp(prefix="oa-test-")).resolve()
        self.addCleanup(shutil.rmtree, base, True)
        port, _source = oa.selftest_project(base)
        unit = port.unit_dir("total")
        meta = json.loads((unit / "recorded-from.json").read_text(encoding="utf-8"))
        for name, part in (("cases.jsonl", cases[::2]), ("heldout.jsonl", cases[1::2])):
            (unit / name).write_text("".join(json.dumps(c) + "\n" for c in part), encoding="utf-8")
            meta["sha256"][name] = oa.sha256_file(unit / name)
        meta["counts"] = {"distinct_outputs": 999}
        (unit / "recorded-from.json").write_text(json.dumps(meta), encoding="utf-8")
        result = oa.evaluate_gate(port, port.config(), "total", 60)
        return "size" in {code for code, _text in result["failures"]}

    def cases(self, kinds):
        made = []
        for number, kind in enumerate(kinds):
            case = {"id": "total-%06d" % number, "unit": "total", "input": {"lines": [], "n": number}}
            if kind.startswith("E"):
                case["error"] = {"type": kind, "message": str(number)}
            else:
                case["output"] = kind
            made.append(case)
        return made

    def test_rule(self):
        for kinds, refused in (
                (["yes", "no"] * 10, False),
                (["yes"] * 16 + ["no"] * 4, True),
                (["yes"] * 20, True),
                (["yes"] * 10 + ["ErrorA"] * 10, False),
                (["a", "b", "c", "d", "ErrorA"] + ["a"] * 15, False),
                (["a", "b", "c"] + ["ErrorA"] * 17, True),
                (["yes", "no"] * 9, True)):
            with self.subTest(kinds=sorted(set(kinds)), n=len(kinds)):
                self.assertEqual(self.gate(self.cases(kinds)), refused)


class HintTest(unittest.TestCase):
    def test_commands_are_written_as_oa(self):
        for line in oa.FIX.values():
            for command in ("inventory", "mark", "diff", "gate", "done"):
                self.assertNotRegex(line, r"(?<!oa )(?<![\w-])(run|with) `?%s\b" % command)
        self.assertEqual(oa.build_parser().prog, "oa")


class MarkTest(Base):
    def test_refusals(self):
        self.shop()
        port = self.project()
        self.cli("inventory")
        row = "shop:method:shop.order._compute_total"
        for argv in (
                ["--status", "ported"], ["--status", "ported", "--unit", "nothing"], ["--status", "server"],
                ["--status", "platform"], ["--status", "dropped", "--reason", "r"],
                ["--status", "dropped", "--approved", "yes"]):
            code, text = self.cli("mark", "--match", row, "--write", *argv)
            self.assertEqual(code, 1, argv)
            self.assertIn("\nfix:", text)
        for kind in oa.NEVER_PLATFORM:
            code, text = self.cli("mark", "--match", "*", "--kind", kind, "--status", "platform",
                                  "--reason", "r", "--write")
            self.assertEqual(code, 1, kind)
        self.assertTrue(all(r["status"] == "open" for r in port.ledger()["rows"]))
        code, _text = self.cli("mark", "--match", row, "--status", "platform", "--reason", "r")
        self.assertEqual(code, 0)
        self.assertTrue(all(r["status"] == "open" for r in port.ledger()["rows"]), "dry run wrote")


class CompareTest(unittest.TestCase):
    def cause(self, expected, actual, tolerance=0):
        found = oa.compare_values(expected, actual, tolerance)
        return None if found is None else (found[0], found[1])

    def test_causes(self):
        for expected, actual, cause in (
                ({"a": 1}, {}, "missing key"), ({}, {"a": 1}, "extra key"), (False, None, "false vs null"),
                ({"a": None}, {}, "null vs missing"), (1, "1", "number vs string"), (True, 1, "bool vs number"),
                (0, False, "bool vs number"), (10.5, 10.51, "one smallest-unit off (rounding)"),
                (5.5, -5.5, "sign flipped"), ([1, 2], [2, 1], "order only"), ([1], [1, 2], "array length")):
            with self.subTest(expected=expected, actual=actual):
                self.assertEqual(self.cause(expected, actual)[1], cause)

    def test_equal(self):
        self.assertIsNone(self.cause({"a": 3, "b": -0.0}, {"b": 0, "a": 3.0}))
        self.assertIsNone(self.cause(1.0, 1.0 + 1e-12, 1e-9))
        self.assertIsNotNone(self.cause(1.0, 1.0 + 1e-12))

    def test_paths_replace_indexes(self):
        self.assertEqual(self.cause({"l": [{"p": 1}, {"p": 2}]}, {"l": [{"p": 1}, {"p": 9}]})[0], "$.l[].p")

    def test_errors(self):
        case = {"error": {"type": "UserError", "message": "a"}}

        def cause(answer, mode="type+message"):
            found = oa.compare_case(case, answer, 0, mode)
            return found and found[1]

        self.assertEqual(cause({"output": 1}), "error expected but got output")
        self.assertEqual(cause({"error": {"type": "X", "message": "a"}}), "error type")
        self.assertEqual(cause({"error": {"type": "UserError", "message": "b"}}), "error wording only")
        self.assertIsNone(cause({"error": {"type": "UserError", "message": "b"}}, "type"))
        self.assertEqual(cause({"error": {"type": "NotPorted", "message": "u"}}), "not ported")
        self.assertEqual(cause(None), "no answer from runner")

    def test_strict_json(self):
        for text in ('{"a": NaN}', '{"a": 1, "a": 2}'):
            with self.assertRaises(ValueError):
                oa.strict_json(text)


class GateTest(Base):
    def setUp(self):
        super().setUp()
        self.port, self.source = oa.selftest_project(self.base)

    def cli(self, *argv):
        lines = []
        code = oa.run_cli(list(argv), self.port.root, lines.append)
        return code, "\n".join(lines)

    def test_heldout_failures_hide_inputs(self):
        unit = self.port.unit_dir("total")
        held = unit / "heldout.jsonl"
        text = held.read_text(encoding="utf-8")
        runner = self.port.root / "runner.py"
        secret = json.loads(text.split("\n")[0])["id"]
        runner.write_text(runner.read_text(encoding="utf-8").replace(
            "    print(json.dumps(answer))\n",
            "    if request['id'] == %r:\n        answer = {'id': request['id'], 'output': 'x'}\n"
            "    print(json.dumps(answer))\n" % secret, 1), encoding="utf-8")
        code, out = self.cli("gate", "total")
        self.assertEqual(code, 1, out)
        self.assertIn("held-out case(s)", out)
        self.assertIn("another seed", out)
        saved = (unit / "last-gate.json").read_text(encoding="utf-8")
        for value in (secret, '"lines"'):
            self.assertNotIn(value, out)
            self.assertNotIn(value, saved)
        code, out = self.cli("diff", "total")
        self.assertEqual(code, 0, out)

    def test_diff_json_stays_json_and_heldout_fix_wins(self):
        runner = self.port.root / "runner.py"
        runner.write_text(runner.read_text(encoding="utf-8").replace('"names": names', '"names": []'),
                          encoding="utf-8")
        code, out = self.cli("diff", "total", "--json")
        self.assertEqual(code, 1)
        self.assertTrue(json.loads(out)["fix"].startswith("fix: "))
        code, out = self.cli("gate", "total")
        self.assertEqual(out.split("\n")[-1], oa.FIX["heldout"])

    def test_done_refuses_ledger_that_lags_the_source(self):
        self.assertEqual(self.cli("gate", "total")[0], 0)
        extra = self.base / "addons/demo_shop/models/extra.py"
        extra.write_text("class A(models.Model):\n    _name = 'a'\n    def b(self):\n        pass\n",
                         encoding="utf-8")
        code, out = self.cli("done")
        self.assertEqual(code, 1, out)
        self.assertIn("no longer match the source", out)

    def test_done_needs_a_gate(self):
        code, out = self.cli("done")
        self.assertEqual(code, 1, out)
        self.assertIn("last gate did not pass", out)

    def test_runner_crash_and_timeout(self):
        runner = self.port.root / "runner.py"
        original = runner.read_text(encoding="utf-8")
        runner.write_text(original + "\nsys.exit(3)\n", encoding="utf-8")
        code, out = self.cli("diff", "total")
        self.assertEqual(code, 1, out)
        self.assertIn("exited with code 3", out)
        runner.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        code, out = self.cli("gate", "total", "--timeout", "1")
        self.assertEqual(code, 1, out)
        self.assertIn("did not finish", out)

    def test_missing_unit_is_usage_error(self):
        self.assertEqual(self.cli("diff", "nothing")[0], 2)

    def test_loosening_is_in_the_first_line(self):
        unit = self.port.unit_dir("total")
        meta = json.loads((unit / "recorded-from.json").read_text(encoding="utf-8"))
        meta.update(float_tolerance=1e-9, small_domain="two branches", warnings=["ran as superuser"])
        (unit / "recorded-from.json").write_text(json.dumps(meta), encoding="utf-8")
        code, out = self.cli("gate", "total")
        self.assertEqual(code, 0, out)
        first = out.split("\n")[0]
        for note in ("FLOAT_TOLERANCE=1e-09", "SMALL_DOMAIN", "ran as superuser"):
            self.assertIn(note, first)


class FixLineTest(unittest.TestCase):
    def test_no_fix_line_suggests_cheating(self):
        banned = ("toleran", "error_compare", "float_", "small_domain", "edit ", "loosen", "delete the case")
        for key, line in oa.FIX.items():
            self.assertTrue(line.startswith("fix: "), key)
            self.assertNotIn("\n", line)
            for word in banned:
                self.assertNotIn(word, line.lower(), key)


class SelftestTest(unittest.TestCase):
    def test_selftest(self):
        lines = []
        self.assertEqual(oa.run_cli(["selftest"], ".", lines.append), 0, "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
