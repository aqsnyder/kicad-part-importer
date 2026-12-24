"""--migrate, --migrate-schematic and --init-libraries on scratch libraries and
projects (subprocess, no KiCad needed): what gets copied, what the schematic is
pointed at, and that files keep their line endings on every OS."""
import json
import re
import tempfile
import unittest
import zipfile
from pathlib import Path

import libtest_helpers as H
import kicad_lib_3d as lib3d
import kicad_part_importer as kpi


def crlf_free(path):
    return b"\r" not in Path(path).read_bytes()


def all_crlf(path):
    raw = Path(path).read_bytes()
    return raw.count(b"\n") == raw.count(b"\r\n") > 0


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


class MigrateSymbols(Base):
    """--migrate FILE / --migrate: one menu per symbol, the footprint it names comes along."""

    def setUp(self):
        super().setUp()
        self.lib = H.make_library(self.t / "partlib")
        self.old = H.write_eol(self.lib / "lib_sym" / "old_parts.kicad_sym",
                               H.old_symbol_library(("OLDREG", "old_footprints:SOT_DEMO")))
        self.fp = H.write_eol(self.lib / "lib_fp" / "old_footprints.pretty" / "SOT_DEMO.kicad_mod",
                              H.old_footprint("SOT_DEMO", "the one the field names"))
        # A footprint of the same name in another library: the field's library wins.
        H.write_eol(self.lib / "lib_fp" / "a_decoy.pretty" / "SOT_DEMO.kicad_mod", H.old_footprint("SOT_DEMO", "decoy"))
        self.target = self.lib / "lib_sym" / "lib_power_management.kicad_sym"
        self.target_fp = self.lib / "lib_fp" / "lib_power_management.pretty" / "SOT_DEMO.kicad_mod"

    def migrate(self, *args, stdin="5\n"):
        return H.run_importer("--library", self.lib, "--migrate", *args, stdin=stdin)

    def test_symbol_name_footprint_and_wording(self):
        r = self.migrate(self.old)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Component: OLDREG\n", r.stdout)  # not the unit sub-symbol OLDREG_1_1
        self.assertIn("Added OLDREG to power_management", r.stdout)
        self.assertNotIn("OLDREG_1_1 to", r.stdout)
        self.assertEqual(lib3d.read_text(self.target).count('(symbol "OLDREG"'), 1)
        # The footprint "old_footprints:SOT_DEMO" names is found and copied, not moved.
        self.assertEqual(self.target_fp.read_bytes(), self.fp.read_bytes())
        self.assertTrue(self.fp.is_file())
        self.assertIn("Copied footprint SOT_DEMO to power_management", r.stdout)
        self.assertNotIn("Moved", r.stdout)
        self.assertNotIn("not found", r.stdout)

    def test_running_again_does_not_duplicate_the_symbol(self):
        self.assertEqual(self.migrate(self.old).returncode, 0)
        before = H.snapshot(self.lib)
        r = self.migrate(self.old)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)  # the symbol was not migrated this time
        self.assertIn("OLDREG already exists in lib_power_management", r.stdout)
        self.assertEqual(lib3d.read_text(self.target).count('(symbol "OLDREG"'), 1)
        self.assertEqual(H.snapshot(self.lib), before)
        # Every other .kicad_sym in the symbol folder: the same.
        r = self.migrate()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(lib3d.read_text(self.target).count('(symbol "OLDREG"'), 1)

    def test_skipping_is_not_a_failure(self):
        r = self.migrate(self.old, stdin="0\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Skipping OLDREG", r.stdout)
        self.assertNotIn("OLDREG", lib3d.read_text(self.target))

    def test_a_stock_footprint_is_left_alone(self):
        old = H.write_eol(self.t / "stock.kicad_sym", H.old_symbol_library(("R1K", "Resistor_SMD:R_0603")))
        r = self.migrate(old)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Footprint Resistor_SMD:R_0603 not found", r.stdout)
        self.assertIn('(symbol "R1K"', lib3d.read_text(self.target))


class SymbolFormats(Base):
    """A symbol goes into a category library that may be in another file format:
    what the format changes is how KiCad reads an arc and a "~"."""

    HEAD = '(kicad_symbol_lib\n\t(version %d)\n\t(generator "kicad_symbol_editor")\n'
    PIN = '\t(symbol "%s"\n\t\t(property "Datasheet" "~")\n\t\t(property "Note" "a ~ b")\n' \
          '\t\t(pin passive line\n\t\t\t(name "~")\n\t\t\t(number "~")\n\t\t)\n\t)\n'
    ARC = '\t(symbol "%s"\n\t\t(arc\n\t\t\t(start 1 0)\n\t\t\t(mid -1 1)\n\t\t\t(end 0 -1)\n\t\t)\n\t)\n'

    def setUp(self):
        super().setUp()
        self.lib = H.make_library(self.t / "partlib")
        self.target = self.lib / "lib_sym" / "lib_sensors.kicad_sym"
        self.sources = 0

    def add(self, version, symbol):
        """Migrate one symbol from a library in format ``version``; return what the tool printed."""
        self.sources += 1
        source = H.write_eol(self.t / "source.kicad_sym", self.HEAD % version + symbol % ("S%d" % self.sources) + ")\n")
        r = H.run_importer("--library", self.lib, "--migrate", source, stdin="9\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def test_an_empty_text_stays_empty(self):
        # Before format 20250318 KiCad wrote an empty text as "~"; later ones show that as a tilde.
        for have, source, kept in ((20251024, 20241209, False), (20251024, 20251024, True),
                                   (20241209, 20211014, True), (20211014, 20251024, True)):
            H.write_eol(self.target, self.HEAD % have + ")\n")
            self.add(source, self.PIN)
            text = lib3d.read_text(self.target)
            tilde = '"~"' if kept else '""'
            self.assertIn('(name %s)\n\t\t\t(number %s)' % (tilde, tilde), text)
            self.assertIn('(property "Datasheet" %s)' % tilde, text)
            self.assertIn('(property "Note" "a ~ b")', text)

    def test_the_header_is_raised_for_large_arcs_only(self):
        # With a header from before KiCad 7, KiCad turns an arc over 180 degrees round.
        half = self.ARC.replace("(mid -1 1)", "(mid 0 1)").replace("(end 0 -1)", "(end -1 0)")
        for source, symbol, header in ((20231120, self.PIN, 20211014), (20211014, self.ARC, 20211014),
                                       (20231120, half, 20211014),
                                       (20231120, self.ARC, 20231120), (20251024, self.ARC, 20241209)):
            H.write_eol(self.target, H.EMPTY_LIB)
            self.add(source, symbol)
            self.assertEqual(lib3d.format_version(lib3d.read_text(self.target)), header)
        # Arcs that are in the library already are written as the old header made KiCad show them.
        H.write_eol(self.target, self.HEAD % 20211014 + self.ARC % "OLD" + ")\n")
        self.add(20231120, self.ARC)
        text = lib3d.read_text(self.target)
        self.assertEqual(lib3d.format_version(text), 20231120)
        self.assertEqual(re.findall(r"\(mid ([^)]*)\)", text), ["0.3333 -0.3333", "-1 1"])
        self.add(20211014, self.ARC)
        self.assertEqual(re.findall(r"\(mid ([^)]*)\)", lib3d.read_text(self.target)),
                         ["0.3333 -0.3333", "-1 1", "0.3333 -0.3333"])

    def test_only_arcs_over_180_degrees_are_rewritten(self):
        # start, mid, end; the mid KiCad 9, 10 and 11 show with a header from before KiCad 7.
        for points, shown in ((("2.54 0", "-1.796 1.796", "0 -2.54"), "0.7439 -0.7439"),
                              (("0 -2.54", "-1.796 1.796", "2.54 0"), "1.7961 -1.7961"),
                              (("2.54 0", "1.796 1.796", "0 2.54"), None),      # 90 degrees
                              (("-2.54 0", "0 2.54", "2.54 0"), None),          # 180 degrees
                              (("0.6825 2.2982", "0.7339 4.0197", "2.4554 3.9683"), "2.404 2.2468"),   # 180
                              (("5.1001 -9.1432", "4.8268 -8.9101", "5.0599 -8.6368"), "5.3332 -8.8699"),  # 180 or more
                              (("0 0", "1 1", "2 2"), None)):                   # a straight line
            arc = "(arc\n\t(start %s) (mid %s)\n\t(end %s)\n\t(stroke (width 0)))"
            new = arc % (points[0], shown or points[1], points[2])
            self.assertEqual(kpi._fit_symbols(arc % points, 20211014, 20241209), new)
            self.assertEqual(kpi._fit_symbols(new, 20211014, 20241209), new)
            self.assertEqual(kpi._fit_symbols(arc % points, 20231120, 20241209), arc % points)
        center = "(arc (start 1 0) (end 0 1) (radius (at 0 0) (length 1) (angles 0 90)))"  # reads the same in all
        self.assertEqual(kpi._fit_symbols(center, 20211014, 20241209), center)

    def test_symbols_too_new_for_kicad_9_are_pointed_out(self):
        note = "KiCad 9 cannot open lib_sensors.kicad_sym"
        self.assertNotIn(note, self.add(20241209, self.PIN))
        self.assertEqual(self.add(20251024, self.PIN).count(note), 1)
        H.write_eol(self.target, self.HEAD % 20251024 + ")\n")  # saved by KiCad 10: no news
        self.assertNotIn(note, self.add(20261130, self.PIN))

    def test_the_zip_import_says_it_in_the_plan(self):
        z = self.t / "p.zip"
        with zipfile.ZipFile(z, "w") as zf:
            for name in ("A", "B"):
                zf.writestr(name + ".kicad_sym", self.HEAD % 20261130 + self.PIN % name + ")\n")
                zf.writestr(name + ".kicad_mod", H.old_footprint(name).replace(
                    '20240108)', '20261031)\n\t(generator_version "11.0")'))
            zf.writestr("C.kicad_mod", H.old_footprint("C"))
        for flag in ("--dry-run", "--yes"):
            r = H.run_importer("--library", self.lib, z, "--category", "sensors", flag, "--json")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual([w for w in json.loads(r.stdout)["warnings"] if "KiCad 9" in w], [
                "the symbols were saved by KiCad 10 or newer; KiCad 9 cannot open lib_sensors.kicad_sym with them "
                "in it",
                "footprint A, B: saved by KiCad 10 or newer; KiCad 9 cannot open such a file"])
            self.assertEqual(r.stderr.count("cannot open lib_sensors.kicad_sym"), 1)

    def test_footprints_too_new_for_kicad_9_are_pointed_out(self):
        # The prompting import, --migrate and --migrate-schematic; the plan says it above.
        note = "footprint NEW: saved by KiCad 10 or newer; KiCad 9 cannot open such a file"
        new = H.old_footprint("NEW").replace('20240108)', '20261031)\n\t(generator_version "11.0")')
        z = self.t / "p.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("NEW.kicad_mod", new)
            zf.writestr("OLD.kicad_mod", H.old_footprint("OLD"))
        r = H.run_importer("--library", self.lib, z, stdin="9\nn\n")
        self.assertEqual((r.returncode, r.stdout.count(note), r.stdout.count("cannot open")), (0, 1, 1), r.stdout)
        H.write_eol(self.lib / "lib_fp" / "Old.pretty" / "NEW.kicad_mod", new)
        source = H.write_eol(self.t / "Old.kicad_sym", H.old_symbol_library(("A", "Old:NEW"), ("B", "Old:NEW")))
        r = H.run_importer("--library", self.lib, "--migrate", source, stdin="9\n9\n")
        self.assertEqual((r.returncode, r.stdout.count(note)), (0, 1), r.stdout)  # once for one file
        project = self.lib.parent
        H.write_eol(project / "sym-lib-table", H.lib_table("sym", [("Old", "${KIPRJMOD}/Old.kicad_sym")]))
        H.write_eol(project / "fp-lib-table", H.lib_table("fp", [("Old", "${KIPRJMOD}/partlib/lib_fp/Old.pretty")]))
        sch = H.write_eol(project / "board.kicad_sch", H.schematic([("Old:A", "Old:NEW")]))
        r = H.run_importer("--library", self.lib, "--migrate-schematic", sch, stdin="12\n")
        self.assertEqual((r.returncode, r.stdout.count(note)), (0, 1), r.stdout)

    DERIVED = '\t(symbol "%s"\n\t\t(extends "S1")\n\t\t(property "Value" "x")\n\t)\n'

    def test_a_derived_symbol_needs_its_parent(self):
        # KiCad cannot open a library that holds a derived symbol without its parent.
        source = H.write_eol(self.t / "derived.kicad_sym",
                             self.HEAD % 20241209 + self.PIN % "S1" + self.DERIVED % "S2" + ")\n")
        r = H.run_importer("--library", self.lib, "--migrate", source, stdin="12\n9\n")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("S2 is derived from S1, which is not in lib_sensors; not copied (copy S1 there first)", r.stdout)
        self.assertEqual(lib3d.read_text(self.target), H.EMPTY_LIB)
        r = H.run_importer("--library", self.lib, "--migrate", source, stdin="9\n9\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(kpi._top_level_symbol_names(lib3d.read_text(self.target)), ["S1", "S2"])

    def test_a_derived_symbol_of_a_schematic_needs_its_parent(self):
        project = self.lib.parent
        H.write_eol(project / "Old.kicad_sym", self.HEAD % 20241209 + self.PIN % "S1" + self.DERIVED % "S2" + ")\n")
        H.write_eol(project / "sym-lib-table", H.lib_table("sym", [("Old", "${KIPRJMOD}/Old.kicad_sym")]))
        sch = H.write_eol(project / "board.kicad_sch", H.schematic([("Old:S2", "")]))
        before = sch.read_bytes()
        r = H.run_importer("--library", self.lib, "--migrate-schematic", sch, stdin="9\n")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("S2 is derived from S1, which is not in lib_sensors; not copied, and the schematic keeps Old:S2 "
                      "(copy S1 there first)", r.stdout)
        self.assertEqual((sch.read_bytes(), lib3d.read_text(self.target)), (before, H.EMPTY_LIB))

    def test_a_derived_symbol_comes_after_its_parent(self):
        # Listed first in the library and in the schematic: the parent is asked for first.
        third = self.DERIVED.replace('"S1"', '"S2"')
        project = self.lib.parent
        source = H.write_eol(project / "Old.kicad_sym", self.HEAD % 20241209 + third % "S3" + self.PIN % "S0"
                             + self.DERIVED % "S2" + self.PIN % "S1" + ")\n")
        r = H.run_importer("--library", self.lib, "--migrate", source, stdin="9\n" * 4)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(kpi._top_level_symbol_names(lib3d.read_text(self.target)), ["S1", "S2", "S3", "S0"])
        H.write_eol(project / "sym-lib-table", H.lib_table("sym", [("Old", "${KIPRJMOD}/Old.kicad_sym")]))
        sch = H.write_eol(project / "board.kicad_sch",
                          H.schematic([("Old:S0", ""), ("Old:S2", ""), ("Gone:S2", ""), ("Old:S1", "")]))
        r = H.run_importer("--library", self.lib, "--migrate-schematic", sch, stdin="12\n" * 3)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)  # Gone is in no table
        target = self.lib / "lib_sym" / "lib_protection.kicad_sym"
        self.assertEqual(kpi._top_level_symbol_names(lib3d.read_text(target)), ["S0", "S1", "S2"])
        self.assertEqual(re.findall(r'\(lib_id "([^"]*)"', lib3d.read_text(sch)),
                         ["lib_protection:S0", "lib_protection:S2", "Gone:S2", "lib_protection:S1"])

    def test_symbols_that_name_each_other_as_parent(self):
        self.assertEqual(kpi._bases_first({"A": "B", "B": "A", "C": "C", "D": None, "E": "gone"}),
                         ["B", "A", "C", "D", "E"])

    def test_an_old_symbol_loses_only_its_tildes(self):
        text = '(property "A \\" b" "~" (at 0 0 0)) (name "~x") (number "~")'
        self.assertEqual(kpi._fit_symbols(text, 20211014, 20251024),
                         '(property "A \\" b" "" (at 0 0 0)) (name "~x") (number "")')


class MigrateSchematic(Base):
    """--migrate-schematic: only parts whose symbol was copied are pointed at the
    category library; a footprint that was not copied keeps its Footprint field."""

    PARTS = [("OldLib:OLDREG", "OldFp:SOT_DEMO"),   # in the tables, symbol and footprint present
             ("Ghost:GHOST1", "OldFp:GHOSTFP"),     # symbol library not in sym-lib-table
             ("OldLib:OLDREG2", "OldFp:NOPE"),      # footprint library listed, footprint missing
             ("Device:R", "Resistor_SMD:R_0603")]   # stock: left alone

    def make_project(self, eol="\n", parts=None, symbols=(("OLDREG", "OldFp:SOT_DEMO"), ("OLDREG2", "OldFp:NOPE")),
                     embedded_footprints=False):
        self.project = self.t / "board"
        self.lib = H.make_library(self.project / "lib")
        H.write_eol(self.project / "old" / "OldLib.kicad_sym", H.old_symbol_library(*symbols), eol)
        self.fp = H.write_eol(self.project / "old" / "OldFp.pretty" / "SOT_DEMO.kicad_mod",
                              H.old_footprint("SOT_DEMO"), eol)
        H.write_eol(self.project / "sym-lib-table",
                    H.lib_table("sym", [("OldLib", "${KIPRJMOD}/old/OldLib.kicad_sym")]), eol)
        H.write_eol(self.project / "fp-lib-table", H.lib_table("fp", [("OldFp", "${KIPRJMOD}/old/OldFp.pretty")]), eol)
        self.sch = H.write_eol(self.project / "board.kicad_sch",
                               H.schematic(self.PARTS if parts is None else parts, embedded_footprints), eol)

    def migrate(self, stdin="5\n5\n5\n5\n"):
        return H.run_importer("--library", self.lib, "--migrate-schematic", self.sch, stdin=stdin)

    def test_only_copied_parts_are_rewritten(self):
        self.make_project()
        r = self.migrate()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)  # GHOST1 and the NOPE footprint were not migrated
        sch = lib3d.read_text(self.sch)
        # Copied: lib_id and lib_symbols entry point at the category library, footprint too.
        self.assertIn('(lib_id "lib_power_management:OLDREG")', sch)
        self.assertIn('(symbol "lib_power_management:OLDREG"', sch)
        self.assertIn('"Footprint" "lib_power_management:SOT_DEMO"', sch)
        # Not in sym-lib-table: no menu, nothing written, references kept.
        self.assertIn("Symbol library 'Ghost' not found in sym-lib-table; skipped", r.stdout)
        self.assertNotIn("Component: GHOST1", r.stdout)
        self.assertIn('(lib_id "Ghost:GHOST1")', sch)
        self.assertIn('(symbol "Ghost:GHOST1"', sch)
        # Symbol copied, footprint not found: the Footprint field is kept.
        self.assertIn('(lib_id "lib_power_management:OLDREG2")', sch)
        self.assertIn('"Footprint" "OldFp:NOPE"', sch)
        self.assertIn('(lib_id "Device:R")', sch)
        lib_sym = lib3d.read_text(self.lib / "lib_sym" / "lib_power_management.kicad_sym")
        self.assertEqual([lib_sym.count('(symbol "%s"' % n) for n in ("OLDREG", "OLDREG2", "GHOST1")], [1, 1, 0])
        self.assertIn("Migrated 2 component(s)", r.stdout)

    def test_a_symbol_already_in_the_category_is_not_copied_or_rewritten(self):
        self.make_project()
        target = self.lib / "lib_sym" / "lib_power_management.kicad_sym"
        H.write_eol(target, H.old_symbol_library(("OLDREG", "lib_power_management:OTHER")))
        r = self.migrate()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("OLDREG already exists in lib_power_management", r.stdout)
        self.assertEqual(lib3d.read_text(target).count('(symbol "OLDREG"'), 1)
        self.assertIn('(lib_id "OldLib:OLDREG")', lib3d.read_text(self.sch))

    def test_a_part_left_alone_keeps_a_footprint_it_shares(self):
        # GHOST1 (its library is not in sym-lib-table) and OLDREG2 (the category
        # already has it) use the footprint OLDREG uses. Only OLDREG, placed and in
        # lib_symbols, is pointed at the copied footprint.
        parts = [("OldLib:OLDREG", "OldFp:SOT_DEMO"), ("Ghost:GHOST1", "OldFp:SOT_DEMO"),
                 ("OldLib:OLDREG2", "OldFp:SOT_DEMO")]
        self.make_project(parts=parts, symbols=(("OLDREG", "OldFp:SOT_DEMO"), ("OLDREG2", "OldFp:SOT_DEMO")),
                          embedded_footprints=True)
        H.write_eol(self.lib / "lib_sym" / "lib_power_management.kicad_sym",
                    H.old_symbol_library(("OLDREG2", "lib_power_management:SOT_DEMO")))
        r = self.migrate(stdin="5\n5\n")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)  # GHOST1 and OLDREG2 were not migrated
        self.assertIn("Migrated 1 component(s)", r.stdout)
        sch = lib3d.read_text(self.sch)
        placed = dict(re.findall(r'\t\(symbol\n\t\t\(lib_id "([^"]+)"\).*?\(property "Footprint" "([^"]*)"', sch, re.S))
        embedded = dict(re.findall(r'\t\t\(symbol "([^"]+)"\n.*?\(property "Footprint" "([^"]*)"', sch, re.S))
        expected = {"lib_power_management:OLDREG": "lib_power_management:SOT_DEMO",
                    "Ghost:GHOST1": "OldFp:SOT_DEMO", "OldLib:OLDREG2": "OldFp:SOT_DEMO"}
        self.assertEqual(placed, expected)
        self.assertEqual(embedded, expected)
        self.assertTrue((self.lib / "lib_fp" / "lib_power_management.pretty" / "SOT_DEMO.kicad_mod").is_file())

    def test_line_endings_are_kept(self):
        for eol in ("\n", "\r\n"):
            with self.subTest(eol=repr(eol)):
                self.make_project(eol)
                r = self.migrate()
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                fp = self.lib / "lib_fp" / "lib_power_management.pretty" / "SOT_DEMO.kicad_mod"
                self.assertIn('(lib_id "lib_power_management:OLDREG")', lib3d.read_text(self.sch))
                if eol == "\n":
                    self.assertTrue(crlf_free(self.sch))
                    self.assertTrue(crlf_free(fp))
                else:
                    self.assertTrue(all_crlf(self.sch))
                    self.assertTrue(all_crlf(fp))
                self.assertEqual(fp.read_bytes(), self.fp.read_bytes())  # the footprint, byte for byte
                self.assertEqual((self.project / "board.kicad_sch.bak").read_bytes(),
                                 H.schematic(self.PARTS).replace("\n", eol).encode("utf-8"))
                self.tmp.cleanup()
                self.tmp = tempfile.TemporaryDirectory()
                self.t = Path(self.tmp.name)


class SchematicBlocks(unittest.TestCase):
    """The blocks a schematic update may change a Footprint field in: placed
    symbols by lib_id, and lib_symbols entries; parentheses in strings do not count."""

    def test_placed_and_embedded_symbols(self):
        import kicad_part_importer as kpi
        sch = ('(kicad_sch (version 20211123) (generator eeschema)\n'
               '  (lib_symbols\n'
               '    (symbol "A:X" (property "Footprint" "F:P") (symbol "X_0_1" (rectangle)))\n'
               '  )\n'
               '  (text "a (symbol (lib_id \\"A:Y\\")) in a note" (at 0 0 0))\n'
               '  (symbol (lib_id "A:X") (at 10 10 0) (property "Value" "1 (x)") (property "Footprint" "F:P"))\n'
               '  (sheet (at 0 0) (property "Sheetname" "s"))\n'
               ')\n')
        blocks = [(sch[s:e], lib_id) for s, e, lib_id in kpi._schematic_symbol_blocks(sch)]
        self.assertEqual(blocks, [
            ('(symbol "A:X" (property "Footprint" "F:P") (symbol "X_0_1" (rectangle)))', "A:X"),
            ('(symbol (lib_id "A:X") (at 10 10 0) (property "Value" "1 (x)") (property "Footprint" "F:P"))', "A:X")])


class InitLineEndings(Base):
    def test_new_symbol_libraries_are_lf(self):
        lib = self.t / "lib"
        r = H.run_importer("--init", "--library", lib)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        libs = sorted((lib / "lib_sym").glob("*.kicad_sym"))
        self.assertEqual(len(libs), 13)
        self.assertTrue(all(crlf_free(p) for p in libs))
        self.assertEqual(libs[0].read_bytes().decode("utf-8"), H.EMPTY_LIB)


if __name__ == "__main__":
    unittest.main()
