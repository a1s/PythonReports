#! /usr/bin/env python
"""Tests of the migration tools: PythonReports to s-reports

Run from this directory with "python test_migrate.py",
or from the top of the source tree with
"python -m unittest discover -s test -p test_migrate.py".
The tests that check results with s-reports, and the printout tests,
are skipped where the s-reports package is not installed;
the RSON test, where rsonlite is not.

"""

import contextlib
import datetime
import io
import os
import re
import shutil
import struct
import sys
import tempfile
import unittest
import zlib

from PythonReports.migrate import cli
from PythonReports.migrate import kdl
from PythonReports.migrate import template
from PythonReports.migrate.expressions import Names, Translator, printf_spec

try:
    from sr.kdl import parse as parse_kdl
    from sr.template.load import load_text
except ImportError:
    parse_kdl = load_text = None

try:
    import rsonlite
except ImportError:
    rsonlite = None

HERE = os.path.dirname(os.path.abspath(__file__))

def translate(source, deferred=False, **declared):
    """Return the translation of an expression, with names declared."""
    _names = Names()
    _names.parameters = dict((_name, _name)
        for _name in declared.get("parameters", ()))
    _names.variables = dict((_name, _name)
        for _name in declared.get("variables", ()))
    _names.counted = set(declared.get("counted", ()))
    _names.groups = set(declared.get("groups", ()))
    _names.imports = dict(declared.get("imports", {}))
    return Translator(_names).translate(source, deferred)

def flat(text):
    """Return a KDL document with its continued lines joined."""
    return re.sub(r" [\\]\n +", " ", text)

def png(width, height):
    """Return the bytes of a white RGB PNG image."""
    def _chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data \
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    _rows = b"".join(b"\0" + b"\xff" * 3 * width for _row in range(height))
    return b"\x89PNG\r\n\x1a\n" \
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2,
            0, 0, 0)) \
        + _chunk(b"IDAT", zlib.compress(_rows)) + _chunk(b"IEND", b"")

class ExpressionTests(unittest.TestCase):

    """Python expressions into Starlark"""

    def check(self, source, expected, deferred=False, **declared):
        self.assertEqual(translate(source, deferred, **declared).text,
            expected)

    def test_identity(self):
        self.check("float(amount)", "float(amount)")
        self.check("customer['last_name']", "customer['last_name']")

    def test_is_none(self):
        self.check("x is None or y is not None", "x == None or y != None")

    def test_chained_comparison(self):
        self.check("0 < a < 10", "0 < a and a < 10")

    def test_power(self):
        _result = translate("2 ** n")
        self.assertEqual(_result.text, "math.pow(2, n)")
        self.assertTrue(_result.notes)

    def test_item_number_base(self):
        self.check("ITEM_NUMBER", "ITEM_NUMBER - 1")
        self.check("ITEM_NUMBER + 1", "ITEM_NUMBER")
        self.check("ITEM_NUMBER + 3", "ITEM_NUMBER + 2")
        self.check("ITEM_NUMBER * 2", "(ITEM_NUMBER - 1) * 2")

    def test_deferred(self):
        _result = translate("(PAGE_NUMBER, total, customer_COUNT, title, x)",
            True, variables=["total"], groups=["customer"],
            parameters=["title"])
        self.assertEqual(_result.text, "(FINAL.PAGE_NUMBER, FINAL.total, "
            "FINAL.customer_COUNT, title, FINAL.THIS.x)")
        self.assertTrue(_result.final)
        self.assertFalse(translate("title + '!'", True,
            parameters=["title"]).final)
        self.check("VERTICAL_SPACE", "VERTICAL_SPACE", True)

    def test_strftime(self):
        self.check("rental_date.strftime('%d.%m.%Y')",
            "strftime(rental_date, '%d.%m.%Y')")

    def test_field_like_builtin(self):
        self.check("type == 'A'", "THIS.type == 'A'")
        self.check("str(type)", "str(THIS.type)")
        self.check("load", "THIS['load']")
        # A module of s-reports since 0.4.0.
        self.check("regex + 'x'", "THIS.regex + 'x'")

    def test_lambda(self):
        _result = translate("sorted(items, key=lambda item: item.no)")
        self.assertEqual(_result.text,
            "sorted(items, key=lambda item: item.no)")
        self.assertEqual(_result.notes, [])

    def test_percent_with_width(self):
        self.check("'%5.2f' % amount", "format('%5.2f', amount)")
        self.check("'%-10s|%3d' % (name, qty)",
            "format('%-10s|%3d', name, qty)")
        self.check("'%s, %s' % (a, b)", "'%s, %s' % (a, b)")

    def test_str_format(self):
        self.check("'{0:.2f} of {1}'.format(a, b)",
            "format('%.2f of %s', a, b)")
        self.check("'{} {}'.format(a, b)", "'{} {}'.format(a, b)")

    def test_fstring(self):
        self.check("f'{a:>8.2f} x'", "format('%8.2f x', a)")

    def test_python_format_builtin(self):
        self.check("format(amount, '.2f')", "format('%.2f', amount)")

    def test_imports(self):
        _imports = {"datetime": "datetime.datetime", "math": "math",
            "Decimal": "decimal.Decimal", "dt": "datetime"}
        self.check("datetime.now()", "BUILD_TIME", imports=_imports)
        self.check("dt.datetime.now()", "BUILD_TIME", imports=_imports)
        self.check("datetime(2005, 1, 2)",
            "time.time(year=2005, month=1, day=2)", imports=_imports)
        self.check("math.floor(x)", "math.floor(x)", imports=_imports)
        self.check("Decimal('1.5')", "decimal('1.5')", imports=_imports)
        self.assertTrue(translate("math.fsum(x)", imports=_imports).notes)

    def test_counted_variable(self):
        self.check("seen", "len(seen)", variables=["seen"], counted=["seen"])

    def test_sets_and_generators(self):
        self.check("{1, 2}", "set([1, 2])")
        self.check("max(x.a for x in items)", "max([x.a for x in items])")

    def test_strings(self):
        self.check("u'caf\\xe9'", "'caf" + chr(0xe9) + "'")
        self.check("'\\x80'", "'\\u0080'")
        self.check("'a\\\\b'", "'a\\\\b'")

    def test_unparsable_source_is_kept(self):
        _result = translate("print >> x")
        self.assertEqual(_result.text, "print >> x")
        _result = translate("a b")
        self.assertEqual(_result.text, "a b")
        self.assertTrue(_result.notes)

    def test_records_are_collected(self):
        _names = Names()
        _translator = Translator(_names)
        _translator.translate("customer.name + strftime_me.strftime('%Y')")
        _translator.translate("items[0]")
        self.assertEqual(_names.records, {"customer": ["object"],
            "strftime_me": ["datetime"], "items": ["list"]})

    def test_type_hints(self):
        _names = Names()
        _names.imports = {"Decimal": "decimal.Decimal"}
        _translator = Translator(_names)
        for _source in ("float(amount) + Decimal(fee)",
            "'%d at %.2f' % (qty, price)", "due is None or paid != None",
            "(note or '') + ('*' if flag else '') + str(not gone)",
        ):
            _translator.translate(_source)
        _translator.translate("(number, total)", hint=["int", "decimal"])
        _translator.translate("shown", hint="nullable")
        self.assertEqual(_names.records, {"amount": ["decimal"],
            "fee": ["decimal"], "qty": ["int"], "price": ["decimal"],
            "due": ["nullable"], "paid": ["nullable"], "note": ["truth"],
            "flag": ["truth"], "gone": ["truth"], "number": ["int"],
            "total": ["decimal"], "shown": ["nullable"]})

    def test_iterated_fields(self):
        _names = Names()
        _translator = Translator(_names)
        for _source in ("[_line.text for _line in lines]",
            "sorted(request_items, key=lambda item: item.no)",
            "list(zip(left, right))", "max(sizes) + max(one, two)",
            "[_cell for _row in rows for _cell in _row]",
        ):
            _translator.translate(_source)
        self.assertEqual(_names.records, {"lines": ["list"],
            "request_items": ["list"], "left": ["list"], "right": ["list"],
            "sizes": ["list"], "one": [], "two": [], "rows": ["list"]})

    def test_iterated_text(self):
        _names = Names()
        _translator = Translator(_names)
        # The loop variable tested as a character: the field holds text.
        _translator.translate("any(_ch.isdigit() for _ch in code)")
        _translator.translate("[_ch for _ch in name if _ch.isupper()]")
        # Methods that a list has as well tell nothing.
        _translator.translate("[_item.count(0) for _item in rows]")
        # Other string methods are as common on a list of strings.
        _translator.translate("', '.join([_tag.strip() for _tag in tags])")
        _translator.translate("[_line.upper() for _line in lines]")
        self.assertEqual(_names.records, {"code": [], "name": [],
            "rows": ["list"], "tags": ["list"], "lines": ["list"]})

    def test_truth_tests(self):
        _names = Names()
        _translator = Translator(_names)
        _translator.translate("res2pat", hint="truth")
        _translator.translate("'!' if cito else ''")
        _translator.translate("a and (b or c)", hint="truth")
        _translator.translate("checked is not None and checked",
            hint="truth")
        _translator.translate("[_row for _row in rows if wanted]")
        _translator.translate("name if name else '-'")
        _translator.translate("due is None")
        for _name in ("res2pat", "cito", "a", "b", "c", "checked", "wanted"):
            self.assertTrue(_names.only_tested(_name), _name)
        # Read for its value, iterated over, or only compared with None.
        for _name in ("name", "rows", "due"):
            self.assertFalse(_names.only_tested(_name), _name)
        self.assertEqual(_names.records["checked"], ["truth", "nullable"])

    def test_printf_spec(self):
        self.assertEqual(printf_spec(">8.2f")[0], "%8.2f")
        self.assertEqual(printf_spec("<10s")[0], "%-10s")
        self.assertEqual(printf_spec("+05d")[0], "%+05d")
        self.assertIsNone(printf_spec("^10")[0])
        self.assertIsNone(printf_spec(",d")[0])

class KdlTests(unittest.TestCase):

    """The KDL writer"""

    def test_quote(self):
        self.assertEqual(kdl.quote("abc"), "\"abc\"")
        self.assertEqual(kdl.quote("a\"b"), "\"a\\\"b\"")
        self.assertEqual(kdl.quote("a\\b"), "#\"a\\b\"#")
        self.assertEqual(kdl.quote("\"#\\"), "##\"\"#\\\"##")
        self.assertEqual(kdl.quote("a\nb"), "\"a\\nb\"")
        self.assertEqual(kdl.quote("a\u200eb"), "\"a\\u{200e}b\"")
        # A raw string opening with three quotes is a multi-line one.
        self.assertEqual(kdl.quote("\"\"\\x"), "\"\\\"\\\"\\\\x\"")

    @unittest.skipIf(parse_kdl is None, "s-reports is not installed")
    def test_quote_is_read_back(self):
        for _text in ("a\\b", "\"#\\", "\"\"\\x", "\"\"\"\\x", "a\nb"):
            _node = parse_kdl("field text=%s" % kdl.quote(_text)).nodes[0]
            self.assertEqual(_node.properties["text"], _text)

    def test_number(self):
        self.assertEqual(kdl.number(1.0), "1")
        self.assertEqual(kdl.number(0.1), "0.1")
        self.assertEqual(kdl.number(-27.346), "-27.346")

    def test_lines_are_wrapped(self):
        _node = kdl.Node("field")
        for _idx in range(12):
            _node.set("property%i" % _idx, "value %i" % _idx)
        _text = kdl.dumps([_node])
        self.assertTrue(all(len(_line) <= 79
            for _line in _text.splitlines()))
        self.assertTrue(_text.splitlines()[0].endswith(" \\"))

GEOMETRY = """<report>
 <font name="f" typeface="Arial" size="10" />
 <layout width="200" height="300" leftmargin="10" rightmargin="10">
  <style font="f" color="black" bgcolor="LIGHTGRAY" />
  <detail>
   <box height="20" />
   <field expr="name"><box x="-51" width="50" /></field>
   <field expr="total" format="%.2f"><box x="5mm" height="7" />
    <style printwhen="total &gt; 0" />
   </field>
   <rectangle pen="0"><box x="10" width="30" /></rectangle>
   <line pen="1"><box y="-1" height="0" /></line>
   <line pen="dot"><box x="5" width="10" height="10" /></line>
   <line pen="dash"><box y="-1" /></line>
  </detail>
 </layout>
</report>
"""

XREF = """<report>
 <font name="f" typeface="Arial" size="10" />
 <parameter name="SHOW" default="True" />
 <layout width="200" height="300">
  <title>
   <box height="20" />
   <xref type="url" target="'https://example.com/'">
    <box x="0" y="0" width="50" height="10" />
    <style printwhen="SHOW" />
    <field expr="name"><box x="0" y="0" width="50" height="10" />
     <style printwhen="name != ''" />
    </field>
    <field expr="other"><box x="0" y="0" width="50" height="10" /></field>
   </xref>
  </title>
  <detail><box height="10" /></detail>
  <summary>
   <field expr="'below'"><box y="-1" height="20" /></field>
  </summary>
 </layout>
</report>
"""

# 180 mm between the margins.
RULES = """<report>
 <font name="f" typeface="Arial" size="10" />
 <layout width="220mm" height="300mm" leftmargin="20mm" rightmargin="20mm">
  <style font="f" />
  <embedded name="rows">
   <header><box height="12" />
    <field expr="'head'"><box width="50" height="12" /></field>
   </header>
   <footer><box height="12" />
    <field expr="'foot'"><box width="50" height="12" /></field>
   </footer>
   <detail><box height="12" />
    <field expr="text"><box width="50" height="12" /></field>
   </detail>
  </embedded>
  <embedded name="wide">
   <header><box height="12" />
    <field expr="'head'"><box width="50" height="12" /></field>
   </header>
   <columns count="2" />
   <detail><box height="12" />
    <field expr="text"><box width="50" height="12" /></field>
   </detail>
  </embedded>
  <group name="person" expr="name">
   <title><box height="12" />
    <eject when="person_COUNT &gt; 0 or urgent" />
    <field expr="name"><box width="50" height="12" /></field>
   </title>
   <detail><box height="24" />
    <eject require="30" />
    <field expr="age"><box x="161mm" width="30mm" height="12" /></field>
    <field expr="'gone'"><box x="181mm" width="10mm" height="12" /></field>
    <barcode type="Code128" expr="code" module="11.5"><box x="10" /></barcode>
    <barcode type="Code39" expr="code"><box x="10" /></barcode>
    <barcode type="2of5i" expr="'%04d' % number">
     <box x="200" width="100" halign="right" />
    </barcode>
    <subreport seq="1" embedded="rows" data="lines" when="shown" />
    <subreport seq="2" embedded="wide" data="[THIS]" />
    <field expr="'!'"><box x="100" width="10" height="12" />
     <style printwhen="cito" />
    </field>
   </detail>
  </group>
 </layout>
</report>
"""

EJECTS = """<report>
 <font name="f" typeface="Arial" size="10" />
 <layout width="220mm" height="300mm">
  <style font="f" />
  <detail><box height="12" />
   <eject when="first" />
   <eject type="column" when="second" />
   <field expr="text"><box width="50" height="12" /></field>
  </detail>
  <summary><box height="12" />
   <eject />
   <eject type="column" when="third" />
  </summary>
 </layout>
</report>
"""

STYLED_COLUMNS = """<report>
 <font name="f" typeface="Arial" size="10" />
 <font name="small" typeface="Arial" size="6" />
 <layout width="220mm" height="300mm">
  <style font="f" />
  <embedded name="rows">
   <header><box height="12" />
    <field expr="'head'"><box width="50" height="12" /></field>
   </header>
   <columns count="1"><style font="small" /></columns>
   <detail><box height="12" />
    <field expr="text"><box width="50" height="12" /></field>
   </detail>
  </embedded>
  <detail><box height="12" />
   <subreport seq="1" embedded="rows" data="lines" />
  </detail>
 </layout>
</report>
"""

class TemplateTests(unittest.TestCase):

    """Templates into s-reports templates"""

    def setUp(self):
        self.directory = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.directory)

    def write(self, name, text):
        _path = os.path.join(self.directory, name)
        with io.open(_path, "w", encoding="utf-8", newline="\n") as _file:
            _file.write(text)
        return _path

    def validate(self, text, name="test.kdl", warnings=False):
        """Return the error messages s-reports has about a template.

        With warnings true, return the warnings as well.

        """
        if load_text is None:
            self.skipTest("s-reports is not installed")
        from pathlib import Path
        _loaded = load_text(text, name, Path(self.directory))
        _found = list(_loaded.errors)
        if warnings:
            _found.extend(_loaded.warnings)
        return [str(_item) for _item in _found]

    def test_geometry(self):
        _text = flat(template.convert(self.write("g.prt", GEOMETRY)).text)
        self.assertIn("field expr=\"name\" right=0 width=50 "
            "valign=\"bottom\"", _text)
        # Seven points high: one line of 10 point text, as in PythonReports.
        self.assertIn("field expr=\"total\" format=\"%.2f\" left=\"5mm\" "
            "height=12 valign=\"bottom\" printwhen=\"total > 0\"", _text)
        self.assertIn("rectangle stroke=#false left=10 right=140", _text)
        self.assertIn("line width=1 bottom=0 height=0\n", _text)
        self.assertIn("line width=1 dash=\"dot\" backslant=#true left=5 "
            "right=165 height=10", _text)
        # Level, by the height the box takes from the bottom edge.
        self.assertIn("line width=1 dash=\"dash\" bottom=0 height=0\n", _text)
        self.assertIn("bgcolor=\"#C0C0C0\"", _text)
        self.assertIn("member \"total\" type=\"decimal\"", _text)
        self.assertEqual(self.validate(_text), [])

    def test_xref_and_bottom_edge(self):
        _text = flat(template.convert(self.write("x.prt", XREF)).text)
        _xref = [_line for _line in _text.splitlines()
            if _line.lstrip().startswith("xref ")]
        self.assertEqual(len(_xref), 1)
        self.assertNotIn("printwhen", _xref[0])
        self.assertIn("field expr=\"name\" width=50 height=10 "
            "valign=\"bottom\" printwhen=\"(SHOW) and (name != '')\"", _text)
        self.assertIn("field expr=\"other\" width=50 height=10 "
            "valign=\"bottom\" printwhen=\"SHOW\"", _text)
        # PythonReports makes the band as tall as the field it hangs.
        self.assertIn("summary height=20 {", _text)
        self.assertEqual(self.validate(_text, warnings=True), [])

    def test_rules(self):
        _result = template.convert(self.write("r.prt", RULES))
        _text = flat(_result.text)
        _rows = _text[_text.index("embedded \"rows\""):
            _text.index("embedded \"wide\"")]
        _wide = _text[_text.index("embedded \"wide\""):
            _text.index("group \"person\"")]
        # A repeating header and footer go on a block of one column,
        # unless the layout has columns of its own.
        self.assertIn("columns count=1 {", _rows)
        self.assertNotIn("title", _rows)
        self.assertNotIn("summary", _rows)
        self.assertIn("title height=12 {", _wide)
        self.assertNotIn("count=1", _wide)
        # A page eject waits for something on the page.
        self.assertIn("eject when=\"(person_COUNT > 0 or urgent) and "
            "VERTICAL_POSITION > 0\"", _text)
        self.assertIn("eject require=30\n", _text)
        # An empty subreport is skipped.
        self.assertIn("subreport seq=1 embedded=\"rows\" data=\"lines\" "
            "when=\"shown and lines\"", _text)
        self.assertIn("embedded=\"wide\" data=\"[THIS]\" inline=#true", _text)
        # Narrowed to end at the margin, or left out.
        self.assertIn("field expr=\"age\" left=\"161mm\" width=53.858 ",
            _text)
        self.assertIn("/-field text=\"gone\"", _text)
        # Quiet zones of 22 modules at 11.5 mil, 10 for Code39 at 10 mil,
        # and 25 for 2of5i at 10 mil.
        self.assertIn("barcode type=\"Code128\" expr=\"code\" "
            "module=\"11.5mil\" paper=\"#FFFFFF\" left=19.936 ", _text)
        self.assertIn("barcode type=\"Code39\" expr=\"code\" "
            "paper=\"#FFFFFF\" left=10 ", _text)
        self.assertIn("left=200 width=89.2 halign=\"right\"", _text)
        # A field tested for truth may be null, which tests false.
        for _name in ("urgent", "shown", "cito"):
            self.assertIn("member \"%s\" type=\"bool\" nullable=#true\n"
                % _name, _text)
        self.assertIn("member \"lines\" type=\"list\"", _text)
        self.assertIn("member \"age\"\n", _text)
        # The guesses to check are named.
        self.assertTrue(any(("is a list: lines." in _note.message)
            and ("is a bool: urgent, cito, shown." in _note.message)
            for _note in _result.notes), _result.notes)
        self.assertEqual(self.validate(_text), [])

    def test_eject_selection(self):
        _text = flat(template.convert(self.write("e.prt", EJECTS)).text)
        # PythonReports stops at the first eject whose when holds,
        # and does nothing on an empty page.
        self.assertIn("eject when=\"first and VERTICAL_POSITION > 0\"\n",
            _text)
        self.assertIn("eject type=\"column\" when=\"second and not first\"\n",
            _text)
        # Never reached after a page eject that has no when.
        self.assertIn("eject when=\"VERTICAL_POSITION > 0\"\n", _text)
        self.assertIn("/-eject type=\"column\" when=\"third\"\n", _text)
        self.assertEqual(self.validate(_text), [])

    def test_styled_columns(self):
        _result = template.convert(self.write("s.prt", STYLED_COLUMNS))
        _text = flat(_result.text)
        # s-reports would apply the styles of the block to the header.
        _rows = _text[_text.index("embedded \"rows\""):
            _text.index("subreport seq=1")]
        self.assertIn("title height=12 {", _rows)
        self.assertNotIn("header", _rows)
        self.assertTrue(any("its columns have styles" in _note.message
            for _note in _result.notes), _result.notes)
        self.assertEqual(self.validate(_text), [])

    def test_sakila(self):
        _result = template.convert(os.path.join(HERE, "sakila.prt"))
        _text = flat(_result.text)
        self.assertIn("field expr=\"FINAL.PAGE_NUMBER\" evaltime=\"report\"",
            _text)
        self.assertIn("variable \"report_timestamp\" expr=\"BUILD_TIME\"",
            _text)
        self.assertIn("expr=\"strftime(rental_date, '%d.%m.%Y')\"", _text)
        self.assertIn("printwhen=\"page_amount != None\"", _text)
        self.assertIn("member \"customer\" type=\"object\"", _text)
        # Summed as a number, and tested for truth.
        self.assertIn("member \"amount\" type=\"decimal\"\n", _text)
        self.assertIn("member \"return_date\" type=\"datetime\" "
            "nullable=#true", _text)
        self.assertIn("line width=1 dash=\"dot\" bottom=0 height=0\n", _text)
        self.assertTrue(any("named 'top'" in _note.message
            for _note in _result.notes))
        # The original links to an outline it never names.
        _errors = self.validate(_text)
        self.assertEqual(len(_errors), 1)
        self.assertIn("no outline is named 'top'", _errors[0])

    def test_sample_records(self):
        _records = [{"customer_id": 1, "amount": 2.5,
            "rental_date": "2005-05-24T22:53:30Z", "return_date": None,
            "customer": {"last_name": "SMITH"}, "film": {"title": "A"}}]
        _text = flat(template.convert(os.path.join(HERE, "sakila.prt"),
            _records).text)
        self.assertIn("member \"customer_id\" type=\"int\"", _text)
        self.assertIn("member \"amount\" type=\"float\"", _text)
        self.assertIn("member \"rental_date\" type=\"datetime\"", _text)
        self.assertIn("member \"return_date\" type=\"datetime\" "
            "nullable=#true", _text)

    @unittest.skipIf(rsonlite is None, "rsonlite is not installed")
    def test_sakila_rson(self):
        _text = flat(template.convert(os.path.join(HERE,
            "sakila.prtr")).text)
        self.assertIn("outline title=\"'DVD rental payments'\" "
            "name=\"'top'\" closed=#true", _text)
        self.assertEqual(self.validate(_text), [])

    def test_subreports(self):
        for _name in ("submain.prt", "subsub.prt"):
            shutil.copy(os.path.join(HERE, _name), self.directory)
        _sub = template.convert(os.path.join(self.directory, "subsub.prt"))
        self.write("subsub.kdl", _sub.text)
        _main = template.convert(os.path.join(self.directory, "submain.prt"))
        self.assertEqual(_main.subreports, [("subsub.prt", "subsub.kdl")])
        self.assertIn("subreport seq=-3 embedded=\"loop\" data=\"sub\"",
            _main.text)
        # An embedded subreport runs inline, where a header and a footer
        # go on a block of one column.
        self.assertIn("embedded \"loop\" {", _main.text)
        self.assertIn("columns count=1 {", _main.text)
        self.assertIn("inline=#true", _main.text)
        self.assertIn("header height=7 {", _main.text)
        self.assertTrue(any(("page header and footer" in _note.message)
            and ("columns count=1" in _note.message)
            for _note in _main.notes))
        self.assertEqual(self.validate(_sub.text, "subsub.kdl"), [])
        # subsub.prt runs inline and has a header and a footer,
        # which s-reports refuses until they are taken out.
        _errors = self.validate(_main.text, "submain.kdl")
        self.assertTrue(_errors)
        self.assertTrue(all("inline subreport" in _error
            for _error in _errors))

class CliTests(unittest.TestCase):

    """The pr2sr command"""

    def setUp(self):
        self.directory = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.directory)

    def path(self, name):
        return os.path.join(self.directory, name)

    def run_cli(self, *argv):
        """Return the exit status of pr2sr and what it wrote to stderr."""
        _stderr = io.StringIO()
        with contextlib.redirect_stderr(_stderr):
            _status = cli.main(list(argv))
        return (_status, _stderr.getvalue())

    def test_checks_follow_all_writes(self):
        if load_text is None:
            self.skipTest("s-reports is not installed")
        for _name in ("submain.prt", "subsub.prt"):
            shutil.copy(os.path.join(HERE, _name), self.directory)
        # submain.prt runs subsub.prt, which is converted after it.
        (_status, _text) = self.run_cli("template",
            self.path("submain.prt"), self.path("subsub.prt"))
        self.assertEqual(_status, 1)
        self.assertNotIn("cannot read", _text)
        self.assertIn("submain.kdl: s-reports: error: ", _text)
        self.assertIn("inline subreport", _text)

    def test_unwritable_output(self):
        for _name in ("a.prt", "b.prt"):
            with io.open(self.path(_name), "w", encoding="utf-8") as _file:
                _file.write(GEOMETRY)
        os.mkdir(self.path("a.kdl"))
        (_status, _text) = self.run_cli("template", self.path("a.prt"),
            self.path("b.prt"))
        self.assertEqual(_status, 1)
        self.assertIn("a.prt: not written: ", _text)
        self.assertTrue(os.path.isfile(self.path("b.kdl")))

    def test_output_directories_are_made(self):
        with io.open(self.path("a.prt"), "w", encoding="utf-8") as _file:
            _file.write(GEOMETRY)
        _out = os.path.join(self.directory, "sr", "a", "a.kdl")
        (_status, _text) = self.run_cli("template", self.path("a.prt"),
            "-o", _out)
        self.assertEqual(_status, 0, _text)
        self.assertTrue(os.path.isfile(_out))

PRINTOUT = """<printout name="test">
 <font name="f" typeface="Arial" size="10" />
 <data name="pic" encoding="base64">%(png)s</data>
 <page width="200" height="300" leftmargin="10" rightmargin="10"
  topmargin="10" bottommargin="10">
  <outline name="o1" title="Top" level="1" x="10" y="10" />
  <outline name="o2" title="Deep" level="3" x="10" y="20" />
  <text font="f" color="#000000" align="right">
   <box x="10" y="30" width="100" height="10" /><data>Hello</data>
  </text>
  <text font="f" color="#000000">
   <box x="10" y="50" width="100" height="22" /><data>two
lines</data>
  </text>
  <line pen="dot" color="#FF0000">
   <box x="10" y="80" width="50" height="20" />
  </line>
  <rectangle pen="0" pencolor="#000000" color="#00FF00">
   <box x="10" y="110" width="20" height="20" />
  </rectangle>
  <image type="png" data="pic">
   <box x="10" y="140" width="10" height="10" />
  </image>
  <barcode type="Code39" value="A" stripes="10,1,1,10" module="10">
   <box x="10" y="160" width="20" height="18" />
  </barcode>
  <xref type="outline" target="o1">
   <box x="100" y="200" width="50" height="20" />
   <text font="f" color="#000000">
    <box x="0" y="5" width="50" height="10" /><data>link</data>
   </text>
  </xref>
 </page>
</printout>
"""

class PrintoutTests(unittest.TestCase):

    """Printouts into s-reports printouts"""

    def setUp(self):
        try:
            from PythonReports.migrate import printout
        except ImportError:
            self.skipTest("s-reports is not installed")
        self.module = printout
        self.directory = tempfile.mkdtemp()
        import base64
        _path = os.path.join(self.directory, "test.prp")
        self.source = _path
        with io.open(_path, "w", encoding="utf-8", newline="\n") as _file:
            _file.write(PRINTOUT % {"png": base64.b64encode(png(2, 3))
                .decode("ascii")})
        try:
            self.result = printout.convert(_path,
                datetime.datetime(2024, 1, 2, 3, 4, 5))
        except Exception as _error:
            if "font" in str(_error).lower():
                self.skipTest("no font: %s" % _error)
            raise
        self.marks = dict((_mark.kind + str(_idx), _mark) for (_idx, _mark)
            in enumerate(self.result.printout.pages[0].marks))

    def tearDown(self):
        shutil.rmtree(self.directory)

    def test_header(self):
        _printout = self.result.printout
        self.assertEqual(_printout.built, "2024-01-02T03:04:05Z")
        self.assertEqual(_printout.report.name, "test")
        self.assertEqual([_font.name for _font in _printout.fonts], ["f"])
        self.assertEqual(list(_printout.data), ["pic"])

    def test_outline_levels(self):
        _outlines = [_mark for _mark in self.result.printout.pages[0].marks
            if _mark.kind == "outline"]
        self.assertEqual([_mark.level for _mark in _outlines], [1, 2])
        # Only a name a link goes to is kept.
        self.assertEqual([_mark.name for _mark in _outlines], ["o1", None])

    def test_text(self):
        _hello = self.marks["text2"]
        self.assertEqual(_hello.lines, ("Hello",))
        self.assertEqual(_hello.align, "right")
        self.assertEqual(_hello.leading, 12)
        self.assertEqual(_hello.box.height, 12)
        self.assertEqual(self.marks["text3"].lines, ("two", "lines"))

    def test_line_and_rectangle(self):
        _line = self.marks["line4"]
        self.assertEqual((_line.width, _line.dash, _line.color), (1, "dot",
            "#FF0000"))
        self.assertTrue(_line.backslant)
        _rectangle = self.marks["rectangle5"]
        self.assertIsNone(_rectangle.stroke)
        self.assertEqual(_rectangle.fill, "#00FF00")

    def test_image_is_cut(self):
        _image = self.marks["image6"]
        self.assertEqual(_image.data, "pic")
        self.assertEqual((_image.box.y, _image.box.width,
            _image.box.height), (147, 2, 3))
        self.assertEqual((_image.crop.width, _image.crop.height), (2, 3))

    def test_barcode(self):
        _barcode = self.marks["barcode7"]
        self.assertEqual(_barcode.module, 0.72)
        self.assertEqual(_barcode.stripes, (10, 1, 1, 10))
        self.assertEqual(_barcode.box.width, 15.84)

    def test_xref(self):
        _xref = self.marks["xref8"]
        self.assertEqual(_xref.target, "o1")
        self.assertEqual(_xref.marks[0].box.x, 100)

    def test_tree(self):
        from PythonReports import printout as prp
        _result = self.module.convert_tree(prp.load(self.source),
            datetime.datetime(2024, 1, 2, 3, 4, 5), self.directory)
        self.assertEqual(_result.printout, self.result.printout)

    def test_output_directories_are_made(self):
        _out = os.path.join(self.directory, "sr", "test", "test.srp.jsonl")
        _stderr = io.StringIO()
        with contextlib.redirect_stderr(_stderr):
            _status = cli.main(["printout", self.source, "-o", _out,
                "--build-time", "2024-01-02T03:04:05Z"])
        self.assertEqual(_status, 0, _stderr.getvalue())
        self.assertTrue(os.path.isfile(_out))

    def test_written_and_read(self):
        from pathlib import Path
        from sr.pdf import render
        from sr.printout.read import read
        from sr.printout.write import write_jsonl
        _path = Path(self.directory) / "test.srp.jsonl"
        with _path.open("w", encoding="utf-8", newline="") as _file:
            write_jsonl(self.result.printout, _file, _path.parent)
        _again = read(_path)
        self.assertEqual(len(_again.pages), 1)
        self.assertTrue(render(_again).startswith(b"%PDF"))

if __name__ == "__main__":
    unittest.main()

# vim: set et sts=4 sw=4 :
