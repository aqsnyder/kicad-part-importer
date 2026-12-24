"""Files the installed KiCad saves (fp upgrade, sym upgrade, sch upgrade) go through
every command that reads or edits them, and that KiCad opens what comes out. The
file formats differ between KiCad versions (11 puts a footprint inside a
(kicad_footprint_lib ...) block), so these tests are worth a run with each.
Skipped when KiCad is not found, unless KPI_REQUIRE_KICAD is set."""
import base64
import hashlib
import io
import json
import re
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

import libtest_helpers as H
import kicad_lib_3d as lib3d
import kicad_lib_config as libcfg
import kicad_part_importer as kpi

KICAD_CLI = H.find_kicad()

# KiCad 8 files. The symbol has a pin without a name, an empty field ("~", as KiCad wrote
# them before version 10) and an arc of 270 degrees.
SYMBOL = '''(kicad_symbol_lib
	(version 20231120)
	(generator "kicad_symbol_editor")
	(generator_version "8.0")
	(symbol "{name}"
		(exclude_from_sim no)
		(in_bom yes)
		(on_board yes)
		(property "Reference" "U"
			(at 0 5.08 0)
			(effects (font (size 1.27 1.27)))
		)
		(property "Value" "{name}"
			(at 0 -5.08 0)
			(effects (font (size 1.27 1.27)))
		)
		(property "Footprint" "{fp}"
			(at 0 0 0)
			(effects (font (size 1.27 1.27)) (hide yes))
		)
		(property "Datasheet" "~"
			(at 0 0 0)
			(effects (font (size 1.27 1.27)) (hide yes))
		)
		(symbol "{name}_0_1"
			(arc
				(start 2.54 0)
				(mid -1.796 1.796)
				(end 0 -2.54)
				(stroke (width 0) (type default))
				(fill (type none))
			)
		)
		(symbol "{name}_1_1"
			(pin passive line
				(at -5.08 0 0)
				(length 2.54)
				(name "~" (effects (font (size 1.27 1.27))))
				(number "1" (effects (font (size 1.27 1.27))))
			)
			(pin passive line
				(at 5.08 0 180)
				(length 2.54)
				(name "OUT" (effects (font (size 1.27 1.27))))
				(number "2" (effects (font (size 1.27 1.27))))
			)
		)
	)
)
'''
# A footprint with a line on the board outline's layer, as an edge connector has.
FOOTPRINT = '''(footprint "{name}"
	(version 20240108)
	(generator "pcbnew")
	(generator_version "8.0")
	(layer "F.Cu")
	(descr "a (test) footprint")
	(property "Reference" "REF**"
		(at 0 -2 0)
		(layer "F.SilkS")
		(effects (font (size 1 1) (thickness 0.15)))
	)
	(property "Value" "{name}"
		(at 0 2 0)
		(layer "F.Fab")
		(effects (font (size 1 1) (thickness 0.15)))
	)
	(attr smd)
	(fp_line
		(start -2 1)
		(end 2 1)
		(stroke (width 0.05) (type default))
		(layer "Edge.Cuts")
	)
	(pad "1" smd rect (at -1 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
	(pad "2" smd rect (at 1 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask"))
{model})
'''
MODEL = '''	(model "{path}"
		(offset (xyz 0 0 0))
		(scale (xyz 1 1 1))
		(rotate (xyz 0 0 0))
	)
'''


def embedded_model(name, data):
    """A model stored inside the footprint: a zstd frame (here of uncompressed blocks) in base64."""
    frame = b"\x28\xb5\x2f\xfd\xa0" + struct.pack("<I", len(data))
    for i in range(0, len(data), 65536):
        block = data[i:i + 65536]
        frame += struct.pack("<I", len(block) << 3 | (i + 65536 >= len(data)))[:3] + block
    return '\t(embedded_files (file (name "%s") (type model)\n\t\t(data |%s|)\n\t\t(checksum "%s")))\n' % (
        name, base64.b64encode(frame).decode(), hashlib.sha256(data).hexdigest())


def zipped(name, data):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, data)
    return out.getvalue()


@unittest.skipUnless(KICAD_CLI, "KiCad not found")
class SavedByKiCad(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._step_dir = tempfile.TemporaryDirectory(prefix="kpi_step_")
        cls.step = H.make_step_with_kicad(KICAD_CLI, Path(cls._step_dir.name) / "BOX.step")
        cls.major = int(H.kicad_cli(KICAD_CLI, "version").split(".")[0])

    @classmethod
    def tearDownClass(cls):
        cls._step_dir.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.lib = H.make_library(self.t / "partlib")
        self.syms = self.lib / "lib_sym"
        self.pretty = self.lib / "lib_fp" / "lib_protection.pretty"
        self.mount = libcfg.LibraryConfig(self.lib).library_mount

    def tearDown(self):
        self.tmp.cleanup()

    def save_symbols(self, path):
        """Have KiCad write a symbol library again, in its own format."""
        out = self.t / "saved.kicad_sym"
        H.kicad_cli(KICAD_CLI, "sym", "upgrade", "--force", "-o", out, path)
        Path(path).write_bytes(out.read_bytes())
        out.unlink()
        return path

    def save_footprints(self, pretty):
        """The same for every footprint of a folder library."""
        H.kicad_cli(KICAD_CLI, "fp", "upgrade", "--force", pretty)
        return pretty

    def make_symbols(self, path, *parts):
        """A library of SYMBOL parts (name, Footprint field), saved by KiCad."""
        head, _, _ = SYMBOL.partition("\t(symbol")
        blocks = [SYMBOL.format(name=n, fp=fp)[len(head):].rstrip()[:-1] for n, fp in parts]
        return self.save_symbols(H.write_eol(path, head + "".join(blocks) + ")\n"))

    def make_footprint(self, pretty, name, model=None):
        block = MODEL.format(path=model) if model else ""
        return H.write_eol(Path(pretty) / (name + ".kicad_mod"), FOOTPRINT.format(name=name, model=block))

    def opens(self, *paths):
        """KiCad reads these symbol and footprint libraries. Returns how it saves the symbols."""
        text = ""
        with tempfile.TemporaryDirectory(dir=self.t) as d:
            for p in paths:
                out = Path(d) / p.name
                H.kicad_cli(KICAD_CLI, "fp" if p.is_dir() else "sym", "upgrade", "--force", "-o", out, p)
                text += "" if p.is_dir() else out.read_text(encoding="utf-8")
        return text

    def report(self, *args, code=0):
        r = H.run_importer("--library-root", self.lib, "--json", *args)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def test_import_and_link(self):
        fps = self.save_footprints(self.make_footprint(self.t / "zip.pretty", "PKG8").parent)
        sym = self.make_symbols(self.t / "PART.kicad_sym", ("PART8", "lib_protection:PKG8"))
        with zipfile.ZipFile(self.t / "part.zip", "w") as z:
            z.write(sym, "KiCad/PART.kicad_sym")
            z.write(fps / "PKG8.kicad_mod", "KiCad/PKG8.kicad_mod")
            z.writestr("PKG8.step", self.step)
        rep = self.report(self.t / "part.zip", "--category", "protection", "--link-3d", "--verify-3d", "--yes")
        model = self.mount + "/3d_models/PKG8.step"
        self.assertEqual((rep["footprints"][0]["model"]["action"], rep["footprints"][0]["model"]["after"]),
                         ("insert", [model]))
        self.assertEqual((len(rep["verify_3d"]["loaded"]), rep["verify_3d"]["failed"]), (1, []))
        self.assertTrue(H.kicad_cli(KICAD_CLI, "version").startswith(rep["verify_3d"]["kicad_version"]))
        # KiCad 9 cannot read what 10 and 11 save, and the report says so.
        self.assertEqual(len([w for w in rep["warnings"] if "KiCad 9 cannot" in w]), 0 if self.major == 9 else 2)
        self.assertEqual(self.opens(self.syms / "lib_protection.kicad_sym", self.pretty), self.opens(sym))
        # KiCad reads the added block as it reads its own.
        self.save_footprints(self.pretty)
        self.assertEqual(lib3d.model_refs(lib3d.read_text(self.pretty / "PKG8.kicad_mod")), [model])

    def test_fix_3d(self):
        (self.lib / "3d_models" / "BOX.step").write_bytes(self.step)
        self.make_footprint(self.pretty, "CASE", self.mount + "/3D_models/box.step")
        self.make_footprint(self.pretty, "BARE", "BOX.step")
        two = MODEL.format(path="BOX.step") + MODEL.format(path=self.mount + "/3d_models/BOX.step")
        H.write_eol(self.pretty / "TWO.kicad_mod", FOOTPRINT.format(name="TWO", model=two))
        self.save_footprints(self.pretty)
        rep = self.report("--check-3d", code=1)
        self.assertEqual(rep["counts"], {"case": 1, "bare": 2, "ok": 1})
        rep = self.report("--check-3d", "--fix-3d", "--verify-3d", "--yes")
        self.assertEqual(len(rep["changed"]), 3)
        self.assertEqual((len(rep["verify_3d"]["loaded"]), rep["verify_3d"]["failed"]), (3, []))
        self.assertEqual(self.report("--check-3d")["counts"], {"ok": 3})

    def test_models_that_do_not_load(self):
        # Every footprint has a line on Edge.Cuts: KiCad's complaint about the board
        # outline must not hide the lines about the models.
        models = self.lib / "3d_models"
        (models / "GOOD.step").write_bytes(self.step)
        (models / "BAD.step").write_text("not a step file\n", encoding="utf-8")
        for name in ("GOOD", "BAD", "GONE"):
            self.make_footprint(self.pretty, name, "%s/3d_models/%s.step" % (self.mount, name))
        self.make_footprint(self.pretty, "NONE")
        self.save_footprints(self.pretty)
        v = self.report("--check-3d", "--verify-3d", code=1)["verify_3d"]
        self.assertEqual([Path(p).stem for p in v["loaded"]], ["GOOD"])
        self.assertEqual([Path(p).stem for p in v["no_model"]], ["NONE"])
        reasons = {Path(f["footprint"]).stem: f["reason"] for f in v["failed"]}
        self.assertEqual(sorted(reasons), ["BAD", "GONE"])
        self.assertIn("not a readable model file", reasons["BAD"])
        self.assertIn("File not found: ", reasons["GONE"])

    def verify_3d(self, code=1):
        """--check-3d --verify-3d: (names that loaded, {name: reason} of those that did not)."""
        v = self.report("--check-3d", "--verify-3d", code=code)["verify_3d"]
        self.assertEqual(v["load_errors"], [])
        return [Path(p).stem for p in v["loaded"]], {Path(f["footprint"]).stem: f["reason"] for f in v["failed"]}

    def test_embedded_models(self):
        # KiCad's messages name an embedded model by a temporary file, not by its footprint.
        for name, data in (("GOOD", self.step), ("HTML", b"<html>404</html>\n"),
                           ("CUT", self.step[:len(self.step) // 2])):
            block = embedded_model("M.step", data) + MODEL.format(path="kicad-embed://M.step")
            H.write_eol(self.pretty / (name + ".kicad_mod"),
                        FOOTPRINT.format(name=name, model=block).replace("20240108", "20241229"))
        why = "KiCad could not read the model: kicad-embed://M.step"
        self.assertEqual(self.verify_3d(), (["GOOD"], {"HTML": why, "CUT": why}))
        self.save_footprints(self.pretty)
        self.assertEqual(self.verify_3d(), (["GOOD"], {"HTML": why, "CUT": why}))

    def test_compressed_models(self):
        # KiCad 9 reads the good one and complains all the same.
        models = self.lib / "3d_models"
        (models / "GOOD.stpz").write_bytes(zipped("GOOD.step", self.step))
        self.make_footprint(self.pretty, "GOOD", self.mount + "/3d_models/GOOD.stpz")
        self.assertEqual(self.verify_3d(code=0), (["GOOD"], {}))
        # KiCad 10 on Linux prints nothing about the bad one, nor about any model after it.
        (models / "BAD.stpz").write_bytes(b"<html>404</html>\n")
        (models / "BAD.step").write_bytes(b"<html>404</html>\n")
        self.make_footprint(self.pretty, "BAD1", self.mount + "/3d_models/BAD.stpz")
        self.make_footprint(self.pretty, "BAD2", self.mount + "/3d_models/BAD.step")
        loaded, failed = self.verify_3d()
        self.assertEqual((loaded, sorted(failed)), (["GOOD"], ["BAD1", "BAD2"]))

    def test_hidden_models(self):
        # KiCad does not load a hidden model: it is not reported, and does not count as a body either.
        (self.lib / "3d_models" / "GOOD.step").write_bytes(self.step)
        (self.lib / "3d_models" / "BAD.step").write_bytes(b"<html>404</html>\n")
        good, bad = (MODEL.format(path="%s/3d_models/%s.step" % (self.mount, n)) for n in ("GOOD", "BAD"))
        hidden_good, hidden_bad = (m.replace('.step"\n', '.step"\n\t\t(hide yes)\n') for m in (good, bad))
        for name, block in (("ONE", hidden_bad), ("TWO", good + hidden_bad), ("THREE", bad + hidden_good)):
            H.write_eol(self.pretty / (name + ".kicad_mod"), FOOTPRINT.format(name=name, model=block))
        self.save_footprints(self.pretty)
        self.assertIn("(hide yes)", lib3d.read_text(self.pretty / "ONE.kicad_mod"))
        v = self.report("--check-3d", "--verify-3d", code=1)["verify_3d"]
        self.assertEqual([[Path(p).stem for p in v[k]] for k in ("loaded", "no_body", "no_model")],
                         [["TWO"], ["THREE"], ["ONE"]])

    def test_footprint_from_a_newer_kicad(self):
        text = FOOTPRINT.format(name="NEW", model="").replace("20240108", "20991231").replace('"8.0"', '"99.0"')
        H.write_eol(self.pretty / "NEW.kicad_mod", text)
        self.make_footprint(self.pretty, "OLD")
        v = self.report("--check-3d", "--verify-3d", code=1)["verify_3d"]
        self.assertEqual([(Path(e["footprint"]).stem, e["error"]) for e in v["load_errors"]],
                         [("NEW", "saved by KiCad 99.0, which KiCad %s cannot read" % v["kicad_version"])])
        self.assertEqual([Path(p).stem for p in v["no_model"]], ["OLD"])

    def test_old_symbols_in_a_library_kicad_saved(self):
        # The same symbol in a library of its own and in a category library that this
        # KiCad has saved: it must stay the same symbol.
        old = H.write_eol(self.t / "OLD.kicad_sym", SYMBOL.format(name="OLD", fp=""))
        target = self.make_symbols(self.syms / "lib_protection.kicad_sym", ("OTHER", ""))
        manager = kpi.LibraryManager(str(self.lib))
        self.assertTrue(manager.add_symbol_to_library(old, "protection"))
        saved = self.opens(target)
        self.assertIn(self.opens(old).partition("\t(symbol")[2].rstrip()[:-1], saved)
        # And in one that is still empty, with the header the tool writes.
        target = self.syms / "lib_sensors.kicad_sym"
        self.assertTrue(manager.add_symbol_to_library(old, "sensors"))
        self.assertEqual(self.opens(target), self.opens(old))

    def test_arcs_in_libraries_of_every_format(self):
        # A header from before KiCad 7 makes KiCad read an arc over 180 degrees in another
        # way. Whatever is imported first, each symbol must look as it does in its own file.
        points = ("(start 2.54 0)", "(mid -1.796 1.796)", "(end 0 -2.54)")
        self.assertEqual([SYMBOL.count(p) for p in points], [1, 1, 1])
        files, shown = {}, {}
        for name, version, ends in (("OLD1", 20211014, "SE"), ("OLD2", 20230121, "ES"), ("NEW1", 20231120, "SE"),
                                    ("NEW2", 20241209, "ES")):
            text = SYMBOL.format(name=name, fp="").replace("20231120", str(version))
            if ends == "ES":  # the same arc the other way round
                text = text.replace(points[0], "(start 0 -2.54)").replace(points[2], "(end 2.54 0)")
            files[name] = H.write_eol(self.t / (name + ".kicad_sym"), text)
            shown.update(self.arcs(files[name]))
        self.assertEqual(len({mid for _, mid, _ in shown.values()}), 3)  # both old ones are read in their own way
        for i, order in enumerate((("OLD1", "NEW1", "OLD2", "NEW2"), ("NEW2", "OLD2", "OLD1", "NEW1"),
                                   ("OLD2", "OLD1", "NEW2"))):
            category = ("sensors", "protection", "connectors")[i]
            manager = kpi.LibraryManager(str(self.lib))
            for name in order:
                self.assertTrue(manager.add_symbol_to_library(files[name], category))
            self.assertEqual(self.arcs(self.syms / ("lib_%s.kicad_sym" % category)), {n: shown[n] for n in order})

    def arcs(self, path):
        """{symbol: (one end, mid, other end)} of its arc as KiCad shows it, in steps of 1 um."""
        found = re.findall(r'\(symbol "(\w+)_0_1"\s+\(arc\s+\(start ([^)]*)\)\s+\(mid ([^)]*)\)\s+\(end ([^)]*)\)',
                           self.opens(path))
        return {name: tuple(tuple(round(float(v), 3) for v in p.split()) for p in points) for name, *points in found}

    def test_migrate_a_derived_symbol_listed_before_its_base(self):
        # KiCad 10 and 11 open a library with the derived symbol first, KiCad 9 does not.
        derived = '\t(symbol "DERIVED"\n\t\t(extends "BASE")\n' \
                  '\t\t(property "Reference" "U"\n\t\t\t(at 0 0 0)\n\t\t)\n' \
                  '\t\t(property "Value" "DERIVED"\n\t\t\t(at 0 0 0)\n\t\t)\n\t)\n'
        source = H.write_eol(self.t / "Old.kicad_sym",
                             SYMBOL.format(name="BASE", fp="").replace("\t(symbol", derived + "\t(symbol", 1))
        r = H.run_importer("--library-root", self.lib, "--migrate", source, stdin="12\n12\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('(symbol "DERIVED"', self.opens(self.syms / "lib_protection.kicad_sym"))

    def test_migrate_a_library(self):
        self.make_footprint(self.lib / "lib_fp" / "Old.pretty", "PKG8")
        self.save_footprints(self.lib / "lib_fp" / "Old.pretty")
        source = self.make_symbols(self.t / "Old.kicad_sym", ("PART_A", "Old:PKG8"), ("PART_B", ""))
        r = H.run_importer("--library-root", self.lib, "--migrate", source, stdin="12\n12\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("KiCad 9 cannot open lib_protection.kicad_sym"), 0 if self.major == 9 else 1)
        self.assertEqual(self.opens(self.syms / "lib_protection.kicad_sym", self.pretty), self.opens(source))
        self.assertTrue((self.pretty / "PKG8.kicad_mod").is_file())

    def test_migrate_a_schematic(self):
        # A project as KiCad saves it; the netlist then names the category libraries.
        project = self.t / "board"
        self.lib = H.make_library(project / "partlib")
        self.make_footprint(project / "Old.pretty", "PKG8")
        self.save_footprints(project / "Old.pretty")
        source = self.make_symbols(project / "Old.kicad_sym", ("PART_A", "Old:PKG8"), ("PART_B", "Old:PKG8"))
        H.write_eol(project / "sym-lib-table", H.lib_table("sym", [("Old", "${KIPRJMOD}/Old.kicad_sym")]))
        H.write_eol(project / "fp-lib-table", H.lib_table("fp", [("Old", "${KIPRJMOD}/Old.pretty")]))
        H.write_eol(project / "board.kicad_pro", '{"meta": {"filename": "board.kicad_pro", "version": 1}}\n')
        symbols = source.read_text(encoding="utf-8")
        entries = [s.replace('(symbol "PART', '(symbol "Old:PART', 1)
                   for s in kpi.LibraryManager(str(self.lib)).extract_symbols_from_library(symbols)]
        placed = "".join(PLACED.format(name=n, i=i, x=50 * i) for i, n in enumerate(("PART_A", "PART_B"), 1))
        sch = H.write_eol(project / "board.kicad_sch", H.SCHEMATIC_HEAD.replace(
            "20231120", str(lib3d.format_version(symbols) if self.major == 9 else 20231120))
            + "\t(lib_symbols\n" + "\n".join(entries) + "\n\t)\n" + placed + ")\n")
        if self.major > 9:  # KiCad 9 has no command that saves a schematic
            H.kicad_cli(KICAD_CLI, "sch", "upgrade", "--force", sch)
        netlist = self.t / "board.net"

        def parts():
            H.kicad_cli(KICAD_CLI, "sch", "export", "netlist", "-o", netlist, sch)
            text = netlist.read_text(encoding="utf-8")
            return (re.findall(r'\(libsource\s+\(lib "([^"]*)"\)\s+\(part "([^"]*)"\)', text),
                    re.findall(r'\(footprint "([^"]+)"\)', text), text)

        self.assertEqual(parts()[:2], ([("Old", "PART_A"), ("Old", "PART_B")], ["Old:PKG8"] * 2))
        r = H.run_importer("--library-root", self.lib, "--migrate-schematic", sch, stdin="12\n9\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        libsources, footprints, _ = parts()
        self.assertEqual(libsources, [("lib_protection", "PART_A"), ("lib_sensors", "PART_B")])
        self.assertEqual(footprints, ["lib_protection:PKG8", "lib_sensors:PKG8"])
        self.opens(self.lib / "lib_sym" / "lib_protection.kicad_sym", self.lib / "lib_sym" / "lib_sensors.kicad_sym",
                   self.lib / "lib_fp" / "lib_protection.pretty")
        # KiCad finds the category library through the entry the tool adds to the project's table.
        manager = kpi.LibraryManager(str(self.lib))
        self.assertTrue(manager._update_sym_lib_table(project / "sym-lib-table", ["protection", "sensors"]))
        self.assertRegex(parts()[2], r'\(logical "lib_protection"\)\s+\(uri "[^"]*/lib_protection.kicad_sym"\)')


PLACED = '''	(symbol
		(lib_id "Old:{name}")
		(at {x} 50 0)
		(unit 1)
		(exclude_from_sim no)
		(in_bom yes)
		(on_board yes)
		(dnp no)
		(uuid "00000000-0000-0000-0000-00000000001{i}")
		(property "Reference" "U{i}" (at {x} 45 0) (effects (font (size 1.27 1.27))))
		(property "Value" "{name}" (at {x} 55 0) (effects (font (size 1.27 1.27))))
		(property "Footprint" "Old:PKG8" (at {x} 50 0) (effects (font (size 1.27 1.27)) (hide yes)))
		(pin "1" (uuid "00000000-0000-0000-0000-00000000002{i}"))
		(pin "2" (uuid "00000000-0000-0000-0000-00000000003{i}"))
		(instances
			(project "board"
				(path "/00000000-0000-0000-0000-000000000001" (reference "U{i}") (unit 1))
			)
		)
	)
'''


if __name__ == "__main__":
    unittest.main()
