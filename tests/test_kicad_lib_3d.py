"""Unit tests for kicad_lib_3d (no KiCad needed). Run from the repository root:
    python -m unittest discover -s tests -v
"""
import collections
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import libtest_helpers as H
import kicad_lib_3d as lib3d
import kicad_lib_config as libcfg
import kicad_lib_verify as verify

PREFIX = "${KIPRJMOD}/kicad_library/3d_models"

MODERN = """(footprint "PKG6_TEX"
\t(version 20241229)
\t(generator "pcbnew")
\t(layer "F.Cu")
\t(pad "1" smd rect
\t\t(at -0.65 -0.65)
\t\t(size 0.4 0.4)
\t\t(layers "F.Cu" "F.Mask" "F.Paste")
\t)
\t(embedded_fonts no)
\t(model "OLD.stp"
\t\t(offset
\t\t\t(xyz 0.1 0.2 0)
\t\t)
\t\t(scale
\t\t\t(xyz 1 1 1)
\t\t)
\t\t(rotate
\t\t\t(xyz 0 0 90)
\t\t)
\t)
)
"""

# The same kind of file as KiCad 11 saves it (cut down from one it wrote).
KICAD11 = """(kicad_footprint_lib
\t(version 20261031)
\t(generator "kicad_footprint_editor")
\t(generator_version "11.0")
\t(footprint "PKG8"
\t\t(layer "F.Cu")
\t\t(descr "a :( footprint")
\t\t(attr smd)
\t\t(pad "1" smd rect
\t\t\t(at 0 0)
\t\t\t(size 1 1)
\t\t\t(layers "F.Cu" "F.Mask" "F.Paste")
\t\t\t(uuid "ed874325-885c-44bb-afc4-39b3aa98bbe1")
\t\t)
\t\t(embedded_fonts no)
\t)
)
"""
# A body that KiCad 11 makes from the footprint's own outline: a model without a file.
EXTRUDED = """\t\t(model
\t\t\t(type extruded)
\t\t\t(overall_height 2)
\t\t)
"""


def balanced(text):
    depth, in_str, esc = 0, False, False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


class ModelFiles(unittest.TestCase):
    def test_extensions(self):
        for n in ("a.step", "A.STEP", "b.stp", "c.wrl", "d.stpz"):
            self.assertTrue(lib3d.is_model_file(n), n)

    def test_text_with_3d_in_its_name_is_not_a_model(self):
        # A rule like "'3d' in the name" would copy this vendor readme into the model folder.
        self.assertFalse(lib3d.is_model_file("readme-and-terms-of-use-3d-cad-models.txt"))
        self.assertFalse(lib3d.is_model_file("How_To_Use_Models.pdf"))


class ModelRefs(unittest.TestCase):
    def test_quoted_and_unquoted(self):
        self.assertEqual(lib3d.model_refs(MODERN), ["OLD.stp"])
        legacy = H.FP_SAMACSYS.format(name="X", model="TVS16CA.stp")
        self.assertEqual(lib3d.model_refs(legacy), ["TVS16CA.stp"])
        self.assertEqual(lib3d.model_refs(H.crlf(legacy)), ["TVS16CA.stp"])

    def test_windows_path_with_escaped_backslashes(self):
        t = '(footprint "x"\n  (model "D:\\\\parts\\\\models\\\\X.stp"\n  )\n)\n'
        self.assertEqual(lib3d.model_refs(t), ["D:\\parts\\models\\X.stp"])
        self.assertEqual(lib3d.model_basename(lib3d.model_refs(t)[0]), "X.stp")

    def test_footprint_name(self):
        self.assertEqual(lib3d.footprint_name(MODERN), "PKG6_TEX")
        self.assertEqual(lib3d.footprint_name(H.FP_SAMACSYS.format(name="DIONM", model="a.stp")), "DIONM")
        self.assertEqual(lib3d.footprint_name("\n(footprint \"IC_X\" (layer \"F.Cu\"))"), "IC_X")


class SetModelPath(unittest.TestCase):
    def test_rewrite_keeps_offset_and_rotation(self):
        new, action = lib3d.set_model_path(MODERN, PREFIX + "/PKG0006A.stp")
        self.assertEqual(action, "rewrite")
        self.assertIn('(model "${KIPRJMOD}/kicad_library/3d_models/PKG0006A.stp"', new)
        self.assertIn("(xyz 0.1 0.2 0)", new)
        self.assertIn("(xyz 0 0 90)", new)
        self.assertEqual(new.count("\n"), MODERN.count("\n"))

    def test_rewrite_unquoted_legacy_and_keep_crlf(self):
        legacy = H.crlf(H.FP_SAMACSYS.format(name="X", model="TVS16CA.stp"))
        new, action = lib3d.set_model_path(legacy, PREFIX + "/TVS16CA.stp")
        self.assertEqual(action, "rewrite")
        self.assertEqual(lib3d.model_refs(new), [PREFIX + "/TVS16CA.stp"])
        self.assertEqual(new.count("\r\n"), legacy.count("\r\n"))
        self.assertNotIn("\n", new.replace("\r\n", ""))

    def test_no_change_when_already_there(self):
        once, _ = lib3d.set_model_path(MODERN, PREFIX + "/A.stp")
        twice, action = lib3d.set_model_path(once, PREFIX + "/A.stp")
        self.assertEqual(action, "keep")
        self.assertEqual(once, twice)

    def test_predicate_limits_rewrite(self):
        t = MODERN.replace('\t(model "OLD.stp"', '\t(model "KEEP.wrl"\n\t)\n\t(model "OLD.stp"')
        new, _ = lib3d.set_model_path(t, PREFIX + "/NEW.stp", replace=lambda o: o == "OLD.stp")
        self.assertEqual(lib3d.model_refs(new), ["KEEP.wrl", PREFIX + "/NEW.stp"])

    def test_insert_space_style_crlf(self):
        fp = H.crlf(H.FP_UL.format(declared="PKG-IPC_A"))
        new, action = lib3d.set_model_path(fp, PREFIX + "/PKG.stp")
        self.assertEqual(action, "insert")
        self.assertEqual(lib3d.model_refs(new), [PREFIX + "/PKG.stp"])
        self.assertTrue(balanced(new))
        self.assertTrue(new.rstrip().endswith(")"))
        self.assertNotIn("\n", new.replace("\r\n", ""))  # every line CRLF
        self.assertIn('  (model "%s/PKG.stp"\r\n    (offset (xyz 0 0 0))\r\n' % PREFIX, new)
        self.assertEqual(new.count("\r\n"), fp.count("\r\n") + 5)

    def test_insert_tab_style(self):
        t = MODERN.split("\t(model")[0] + ")\n"
        new, action = lib3d.set_model_path(t, PREFIX + "/X.step")
        self.assertEqual(action, "insert")
        self.assertIn('\n\t(model "%s/X.step"\n\t\t(offset\n\t\t\t(xyz 0 0 0)' % PREFIX, new)
        self.assertTrue(balanced(new))

    def test_model_ref_for(self):
        self.assertEqual(lib3d.model_ref_for("A.stp", PREFIX + "/"), PREFIX + "/A.stp")


class KiCad11Footprint(unittest.TestCase):
    """KiCad 11 puts the footprint inside a (kicad_footprint_lib ...) block."""

    BLOCK = '''\t\t(model "%s/A.stp"
\t\t\t(offset
\t\t\t\t(xyz 0 0 0)
\t\t\t)
\t\t\t(scale
\t\t\t\t(xyz 1 1 1)
\t\t\t)
\t\t\t(rotate
\t\t\t\t(xyz 0 0 0)
\t\t\t)
\t\t)
''' % PREFIX

    def test_name_and_format(self):
        self.assertEqual(lib3d.footprint_name(KICAD11), "PKG8")
        self.assertEqual(lib3d.footprint_name("# a comment\n" + MODERN), "PKG6_TEX")
        self.assertIsNone(lib3d.footprint_name("<html></html>"))
        self.assertEqual([lib3d.format_version(x) for x in (KICAD11, MODERN, H.FP_SAMACSYS)],
                         [20261031, 20241229, None])

    def test_newer_kicad(self):
        self.assertEqual(lib3d.newer_kicad(KICAD11, 20260206), "11.0")
        self.assertIsNone(lib3d.newer_kicad(KICAD11, 20261031))
        self.assertIsNone(lib3d.newer_kicad(MODERN, 20211014))  # no generator_version: KiCad tries to read it

    def test_insert_goes_into_the_footprint(self):
        head, tail = KICAD11[:-len("\t)\n)\n")], "\t)\n)\n"
        for eol in ("\n", "\r\n"):
            new, action = lib3d.set_model_path(KICAD11.replace("\n", eol), PREFIX + "/A.stp")
            self.assertEqual((new, action), ((head + self.BLOCK + tail).replace("\n", eol), "insert"))

    def test_insert_when_everything_is_on_one_line(self):
        text = '(kicad_footprint_lib (version 20261031) (footprint "X" (layer "F.Cu")))'
        new, _ = lib3d.set_model_path(text, "A.stp")
        self.assertTrue(balanced(new), new)
        start = lib3d.footprint_start(new)
        self.assertEqual([h for h, _, _ in lib3d.child_blocks(new, start)], ["layer", "model"])

    def test_no_footprint_to_insert_into(self):
        with self.assertRaisesRegex(ValueError, "no footprint"):
            lib3d.set_model_path("(kicad_footprint_lib (version 20261031))", "A.stp")

    def test_rewrite_and_remove(self):
        text, _ = lib3d.set_model_path(KICAD11, "A.stp")
        new, action = lib3d.fix_ref(text, "A.stp", PREFIX + "/A.stp")
        self.assertEqual((new, action), (text.replace('"A.stp"', '"%s/A.stp"' % PREFIX), "rewrite"))
        self.assertEqual(lib3d.remove_model_block(text, "A.stp"), KICAD11)

    def test_a_body_without_a_file_is_not_a_model_path(self):
        text = KICAD11.replace("\t)\n)\n", EXTRUDED + "\t)\n)\n")
        self.assertEqual(lib3d.model_refs(text), [])
        new, action = lib3d.set_model_path(text, PREFIX + "/A.stp")
        self.assertEqual((new, action), (text.replace("\t)\n)\n", self.BLOCK + "\t)\n)\n"), "insert"))


class MatchModel(unittest.TestCase):
    def test_named_by_footprint_wins(self):
        self.assertEqual(lib3d.match_model("DIOM5436X261N", ["tvs16ca.STP"], ["TVS16CA.stp", "Other.stp"]),
                         ("TVS16CA.stp", "named by footprint"))

    def test_only_model(self):
        self.assertEqual(lib3d.match_model("SMA_DIO-L", [], ["SMA_DIO.step"])[0], "SMA_DIO.step")

    def test_density_variants(self):
        models = ["PKG0005A.stp", "PKG0006A.stp"]
        for stem in ("PKG0005A-IPC_A", "PKG0005A-IPC_B", "PKG0005A-MFG"):
            self.assertEqual(lib3d.match_model(stem, [], models), ("PKG0005A.stp", "same stem"), stem)
        self.assertEqual(lib3d.match_model("PKG0006A_N", [], models)[0], "PKG0006A.stp")

    def test_stem_prefix(self):
        self.assertEqual(lib3d.match_model("SOT23-5_HAND", [], ["SOT23-5.step", "SOT23.step"]),
                         ("SOT23-5.step", "stem prefix"))

    def test_ambiguous_and_none(self):
        name, rule = lib3d.match_model("QFN", [], ["A.stp", "B.stp"])
        self.assertIsNone(name)
        self.assertTrue(rule.startswith("ambiguous"))
        self.assertEqual(lib3d.match_model("QFN", [], []), (None, "no model offered"))

    def test_variant_base(self):
        self.assertEqual(lib3d.variant_base("PKG0005A-IPC_B"), "PKG0005A")
        self.assertEqual(lib3d.variant_base("SMA_DIO-L"), "SMA_DIO")
        self.assertEqual(lib3d.variant_base("QFN24_2P5XP85X1P45_TEX-M"), "QFN24_2P5XP85X1P45_TEX")
        self.assertEqual(lib3d.variant_base("SOIC-8"), "SOIC-8")


class ClassifyAndFix(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = H.make_library(self.tmp.name)
        self.cfg = libcfg.LibraryConfig(self.root)
        (self.root / "3d_models" / "TVS24A.stp").write_bytes(H.FAKE_STEP)
        (self.root / "3d_models" / "Mixed.STEP").write_bytes(H.FAKE_STEP)

    def tearDown(self):
        self.tmp.cleanup()

    def test_kinds(self):
        r = self.root
        mount = self.cfg.library_mount
        self.assertEqual(lib3d.classify_ref(mount + "/3d_models/TVS24A.stp", r), ("ok", "3d_models/TVS24A.stp"))
        self.assertEqual(lib3d.classify_ref(mount + "/3d_models/mixed.step", r), ("case", "3d_models/Mixed.STEP"))
        self.assertEqual(lib3d.classify_ref(mount + "/3d_models/NOPE.stp", r), ("missing", None))
        self.assertEqual(lib3d.classify_ref("${KICAD10_3DMODEL_DIR}/Resistor_SMD.3dshapes/R.step", r),
                         ("stock", None))
        self.assertEqual(lib3d.classify_ref("TVS24A.stp", r), ("bare", "3d_models/TVS24A.stp"))
        self.assertEqual(lib3d.classify_ref("NOPE.stp", r), ("bare", None))
        self.assertEqual(lib3d.classify_ref("D:\\old\\lib\\TVS24A.stp", r), ("absolute", "3d_models/TVS24A.stp"))
        self.assertEqual(lib3d.classify_ref("${KICAD_3D_PROJECT_MODELS}/a/b/TVS24A.stp", r),
                         ("other-var", "3d_models/TVS24A.stp"))
        # A file inside the footprint: even one of that name in the library is not its replacement.
        self.assertEqual(lib3d.classify_ref("kicad-embed://TVS24A.stp", r), ("embedded", None))

    def test_an_embedded_model_is_no_problem(self):
        text = KICAD11.replace("\t)\n)\n", '\t\t(model "kicad-embed://A.step")\n\t)\n)\n')
        lib3d.write_text(self.root / "lib_fp" / "lib_protection.pretty" / "PKG8.kicad_mod", text)
        rep = lib3d.check_library(self.root)
        self.assertEqual((rep["counts"], rep["problems"]), ({"embedded": 1}, []))

    def test_folder_in_the_wrong_case_is_case_not_ok(self):
        # The folder part of the path counts too: "3D_Models/X" opens "3d_models/X"
        # on Windows and macOS only. (On Linux it used to be "missing", with no fix.)
        mount = self.cfg.library_mount
        self.assertEqual(lib3d.classify_ref(mount + "/3D_Models/TVS24A.stp", self.root),
                         ("case", "3d_models/TVS24A.stp"))
        self.assertEqual(lib3d.classify_ref(mount + "/3D_MODELS/mixed.step", self.root),
                         ("case", "3d_models/Mixed.STEP"))
        self.assertEqual(lib3d.classify_ref(mount + "/3D_Models/NOPE.stp", self.root), ("missing", None))
        self.assertEqual(lib3d.real_path_in(self.root, "3D_models/TVS24A.stp"), "3d_models/TVS24A.stp")
        self.assertIsNone(lib3d.real_path_in(self.root, "3d_models"))  # a folder, not a file

    def test_check_and_fix_a_folder_in_the_wrong_case(self):
        pretty = self.root / "lib_fp" / "lib_protection.pretty"
        bad = self.cfg.library_mount + "/3D_Models/TVS24A.stp"
        lib3d.write_text(pretty / "TVS24A.kicad_mod", H.FP_SAMACSYS.format(name="TVS24A", model='"%s"' % bad))
        rep = lib3d.check_library(self.root)
        self.assertEqual(rep["counts"], {"case": 1})
        self.assertEqual(rep["fixable"][0]["fix"], self.cfg.library_mount + "/3d_models/TVS24A.stp")
        lib3d.apply_fixes(self.root, rep["fixable"])
        self.assertEqual(lib3d.check_library(self.root)["counts"], {"ok": 1})

    def test_found_model_gets_the_folder_spelling_on_disk(self):
        # model_dir "3D_Models" names the folder 3d_models in another case: a model
        # found there is pointed at the folder as it is spelled on disk, which is the
        # one that opens on Linux too (the configured spelling used to be kept, and
        # on Linux the model was not found at all).
        (self.root / "3d_models" / "BARE.step").write_bytes(H.FAKE_STEP)
        cfg = libcfg.LibraryConfig(self.root, model_dir="3D_Models")
        self.assertEqual(lib3d.find_model_in_library("BARE.step", cfg), "3d_models/BARE.step")
        self.assertEqual(lib3d.find_model_in_library("bare.STEP", cfg), "3d_models/BARE.step")
        self.assertEqual(lib3d.classify_ref("BARE.step", cfg), ("bare", "3d_models/BARE.step"))
        pretty = self.root / "lib_fp" / "lib_protection.pretty"
        lib3d.write_text(pretty / "B.kicad_mod", H.FP_SAMACSYS.format(name="B", model="BARE.step"))
        rep = lib3d.check_library(cfg)
        self.assertEqual(rep["counts"], {"bare": 1})
        self.assertEqual(rep["fixable"][0]["fix"], cfg.library_mount + "/3d_models/BARE.step")

    def test_model_search_dirs_are_searched_after_the_model_dir(self):
        d = self.root / "vendor" / "Parts.3dshapes"
        d.mkdir(parents=True)
        (d / "XCVR1029.stp").write_bytes(H.FAKE_STEP)
        (d / "TVS24A.stp").write_bytes(H.FAKE_STEP)
        ref = "D:\\old\\vendor_export\\Parts.3dshapes\\XCVR1029.stp"
        # Not searched unless configured.
        self.assertEqual(lib3d.classify_ref(ref, self.root), ("absolute", None))
        cfg = libcfg.LibraryConfig(self.root, model_search_dirs=["vendor/Parts.3dshapes"])
        self.assertEqual(lib3d.classify_ref(ref, cfg), ("absolute", "vendor/Parts.3dshapes/XCVR1029.stp"))
        self.assertEqual(lib3d.find_model_in_library("TVS24A.stp", cfg), "3d_models/TVS24A.stp")

    def test_check_and_fix(self):
        pretty = self.root / "lib_fp" / "lib_protection.pretty"
        lib3d.write_text(pretty / "TVS24A.kicad_mod", H.crlf(H.FP_SAMACSYS.format(name="TVS24A", model="TVS24A.stp")))
        lib3d.write_text(pretty / "GONE.kicad_mod", H.FP_SAMACSYS.format(name="GONE", model="GONE.stp"))
        lib3d.write_text(pretty / "NOMODEL.kicad_mod", H.FP_UL.format(declared="NOMODEL"))
        rep = lib3d.check_library(self.root)
        self.assertEqual(rep["footprints"], 3)
        self.assertEqual(rep["counts"], {"bare": 2, "none": 1})
        self.assertEqual([r["footprint"] for r in rep["fixable"]], ["lib_fp/lib_protection.pretty/TVS24A.kicad_mod"])
        self.assertEqual([r["ref"] for r in rep["unfixable"]], ["GONE.stp"])

        before = H.snapshot(self.root)
        self.assertEqual(lib3d.apply_fixes(self.root, rep["fixable"], dry_run=True),
                         ["lib_fp/lib_protection.pretty/TVS24A.kicad_mod"])
        self.assertEqual(H.snapshot(self.root), before)

        lib3d.apply_fixes(self.root, rep["fixable"])
        text = lib3d.read_text(pretty / "TVS24A.kicad_mod")
        self.assertEqual(lib3d.model_refs(text), [self.cfg.library_mount + "/3d_models/TVS24A.stp"])
        self.assertNotIn("\n", text.replace("\r\n", ""))
        self.assertEqual(lib3d.check_library(self.root)["counts"], {"ok": 1, "bare": 1, "none": 1})

    def test_dead_duplicate_is_removed_not_rewritten(self):
        # A common form: a bare name KiCad cannot find, then the library path
        # that loads. Rewriting the bare one would give the part two coincident
        # bodies; it has to go instead.
        good = self.cfg.library_mount + "/3d_models/TVS24A.stp"
        dead = MODERN.replace("OLD.stp", "TVS24A.stp")
        both = dead.replace("\t)\n)\n", "\t)\n" + dead[dead.index("\t(model"):].replace(
            '"TVS24A.stp"', '"%s"' % good))
        self.assertEqual(lib3d.model_refs(both), ["TVS24A.stp", good])
        pretty = self.root / "lib_fp" / "lib_protection.pretty"
        lib3d.write_text(pretty / "TVS24A.kicad_mod", H.crlf(both))
        rep = lib3d.check_library(self.root)
        self.assertEqual([(r["kind"], r["fix_action"]) for r in rep["rows"]], [("bare", "remove"), ("ok", None)])
        self.assertEqual(lib3d.apply_fixes(self.root, rep["fixable"]),
                         ["lib_fp/lib_protection.pretty/TVS24A.kicad_mod"])
        text = lib3d.read_text(pretty / "TVS24A.kicad_mod")
        self.assertEqual(lib3d.model_refs(text), [good])
        self.assertTrue(balanced(text))
        self.assertNotIn("\n", text.replace("\r\n", ""))  # still all CRLF
        # Exactly the dead block's lines are gone: the rest is the original footprint.
        expected = H.crlf(both[:both.index("\t(model")] + both[both.index("\t(model", both.index("\t(model") + 1):])
        self.assertEqual(text, expected)
        self.assertEqual(lib3d.check_library(self.root)["counts"], {"ok": 1})

    def test_two_dead_refs_to_one_file_leave_one_block(self):
        pretty = self.root / "lib_fp" / "lib_protection.pretty"
        fp = H.FP_SAMACSYS.format(name="X", model="TVS24A.stp")
        extra = '  (model "D:\\\\old\\\\TVS24A.stp"\n    (at (xyz 0 0 0))\n    (scale (xyz 1 1 1))\n' \
                '    (rotate (xyz 0 0 0))\n  )\n'
        fp = fp[:fp.rstrip().rfind(")")] + extra + ")\n"
        lib3d.write_text(pretty / "X.kicad_mod", fp)
        rep = lib3d.check_library(self.root)
        self.assertEqual([r["fix_action"] for r in rep["fixable"]], ["rewrite", "remove"])
        lib3d.apply_fixes(self.root, rep["fixable"])
        text = lib3d.read_text(pretty / "X.kicad_mod")
        self.assertEqual(lib3d.model_refs(text), [self.cfg.library_mount + "/3d_models/TVS24A.stp"])
        self.assertTrue(balanced(text))

    def test_remove_model_block_inline(self):
        t = '(footprint "A" (layer "F.Cu") (model "x.stp" (offset (xyz 0 0 0))))\n'
        self.assertEqual(lib3d.remove_model_block(t, "x.stp"), '(footprint "A" (layer "F.Cu") )\n')
        self.assertEqual(lib3d.remove_model_block(t, "y.stp"), t)

    def test_only_category_libraries_are_checked_unless_all(self):
        other = self.root / "lib_fp" / "Vendor_Misc.pretty"
        other.mkdir()
        lib3d.write_text(other / "V.kicad_mod", H.FP_SAMACSYS.format(name="V", model="V.stp"))
        self.assertEqual(lib3d.check_library(self.root)["footprints"], 0)
        self.assertEqual(lib3d.check_library(self.root, all_libs=True)["footprints"], 1)


class MountLayout(unittest.TestCase):
    """Where the KiCad check puts its throwaway project and the mounted library (no KiCad needed)."""

    def setUp(self):
        self.layout = verify.mount_layout
        self.work = os.path.abspath("work")

    def inside_work(self, path):
        return os.path.commonpath([self.work, os.path.abspath(path)]) == self.work

    def test_project_relative_mounts(self):
        w = self.work
        self.assertEqual(self.layout(w, "${KIPRJMOD}"), (w, w, {}))
        self.assertEqual(self.layout(w, "${KIPRJMOD}/kicad_library/"), (w, os.path.join(w, "kicad_library"), {}))
        project, mount_dir, env = self.layout(w, "${KIPRJMOD}/../../shared/partlib")
        self.assertEqual(project, os.path.join(w, "p", "p"))
        self.assertEqual(mount_dir, os.path.join(w, "shared", "partlib"))
        self.assertEqual(env, {})
        self.assertTrue(self.inside_work(mount_dir))

    def test_variable_mounts(self):
        w = self.work
        project, mount_dir, env = self.layout(w, "${MY_LIB}")
        self.assertEqual((project, mount_dir), (w, os.path.join(w, "env_MY_LIB")))
        self.assertEqual(env, {"MY_LIB": mount_dir})
        project, mount_dir, env = self.layout(w, "${MY_LIB}/../lib")
        self.assertEqual(env, {"MY_LIB": os.path.join(w, "env_MY_LIB", "p")})
        self.assertEqual(mount_dir, os.path.join(w, "env_MY_LIB", "lib"))

    def test_bad_mount(self):
        for mount in ("partlib", "D:/libs/partlib", "$KIPRJMOD/x"):
            with self.assertRaises(ValueError, msg=mount):
                self.layout(self.work, mount)


class FakeKiCad:
    """Stands in for kicad-cli fp upgrade: refuses the folder when a file in it says BROKEN."""

    def __init__(self):
        self.runs = 0

    def run(self, *args, env=None):
        self.runs += 1
        out, src = Path(args[-2]), Path(args[-1])
        files = [(p.name, lib3d.read_text(p)) for p in src.iterdir()]
        ok = not any("BROKEN" in text for _, text in files)
        if ok:
            out.mkdir()
            for name, text in files:
                lib3d.write_text(out / name, text)
        return subprocess.CompletedProcess(args, 0 if ok else 2, "", "" if ok else "Unable to load library\n")


class VerifySteps(unittest.TestCase):
    """The parts of the KiCad check that need no KiCad."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_unreadable_footprints_are_found(self):
        paths = []
        for i in range(40):
            paths.append(str(self.t / ("F%d.kicad_mod" % i)))
            lib3d.write_text(paths[-1], MODERN + ("BROKEN" if i in (7, 30) else ""))
        kicad = FakeKiCad()
        texts, errors = verify.load_footprints(kicad, paths + [str(self.t / "GONE.kicad_mod")], "10.0.9", str(self.t))
        self.assertEqual(sorted(texts), [n for n in range(1, 41) if n not in (8, 31)])
        self.assertEqual([(Path(e["footprint"]).stem, e["error"]) for e in errors],
                         [("F7", "FootprintLoad returned None"), ("F30", "FootprintLoad returned None"),
                          ("GONE", "no such file")])
        self.assertLess(kicad.runs, 25)

    def test_all_readable_is_one_run(self):
        path = self.t / "F.kicad_mod"
        lib3d.write_text(path, MODERN)
        kicad = FakeKiCad()
        self.assertEqual(verify.load_footprints(kicad, [str(path)], "10.0.9", str(self.t)), ({1: MODERN}, []))
        self.assertEqual(kicad.runs, 1)

    def test_the_board_carries_models_and_embedded_files_only(self):
        model = '(model "kicad-embed://A.step" (offset (xyz 0 0 1)))'
        files = '(embedded_files (file (name "A.step") (type model) (data |KLUv/SAA|) (checksum "0")))'
        eleven = KICAD11.replace("\t)\n)\n", EXTRUDED + files + model + "\t)\n)\n")
        for text, place in ((eleven, "(transform (translate 10 10) "), (MODERN, "(at 10 10)")):
            board = verify.board_text({1: text, 9: text})
            self.assertTrue(balanced(board), board)
            self.assertEqual(lib3d.format_version(board), lib3d.format_version(text))
            self.assertEqual(lib3d.model_refs(board), lib3d.model_refs(text) * 2)
            self.assertIn('(footprint "KPI_CHECK_1" (layer "F.Cu") ' + place, board)
            self.assertIn('(property "Reference" "KPI_CHECK_9"', board)
            self.assertNotIn("(pad ", board)
            self.assertNotIn("extruded", board)
        self.assertEqual(verify.board_text({1: eleven}).count(files), 1)

    # What kicad-cli prints for footprint 2 (missing file), 3 and 4 (one unreadable file).
    MISSING = ["Could not add 3D model for KPI_CHECK_2.", "File not found: ${KIPRJMOD}/m/GONE.step"]
    UNREADABLE = ["Cannot identify actual file type for '/tmp/p/m/BAD.step'.",
                  "No model for filename '/tmp/p/m/BAD.step'."]
    NINE = ["Determining PCB data.", "Build STEP data.", "Adding component KPI_CHECK_1."] + MISSING + [
        "Adding component KPI_CHECK_3.", "Adding component KPI_CHECK_4.", "Create PCB solid model.",
        "STEP file '/tmp/v.step' created.", "Export time 0.007 s"] + UNREADABLE * 2
    TEN = MISSING + ["STEP file '/tmp/v.step' created.", "Export time 0.007 s"] + UNREADABLE * 2

    def test_messages(self):
        placed = {"KPI_CHECK_%d" % n: {"footprint": name, "models": ["${KIPRJMOD}/m/%s.step" % name]}
                  for n, name in ((1, "GOOD"), (2, "GONE"), (3, "BAD"), (4, "BAD"))}
        why = "not a readable model file: Cannot identify actual file type for '/tmp/p/m/BAD.step'."
        for log in (self.NINE, self.TEN):  # KiCad 9; KiCad 10 and 11
            self.assertEqual(
                [(f["ref"], f["model"], f["reason"]) for f in verify.read_messages(log, placed)],
                [("KPI_CHECK_2", "${KIPRJMOD}/m/GONE.step", "File not found: ${KIPRJMOD}/m/GONE.step"),
                 ("KPI_CHECK_3", "/tmp/p/m/BAD.step", why), ("KPI_CHECK_4", "/tmp/p/m/BAD.step", why)])

    def test_the_step_file_decides(self):
        # Every model that no message names must have a body of its footprint in the STEP file.
        a, b, w = "kicad-embed://A.step", "${KIPRJMOD}/m/B.stpz", "${KIPRJMOD}/m/W.wrl"
        lost = "KiCad could not read the model: "
        for models, bodies, rows in (
                ([a], 1, []), ([a, a], 2, []), ([w], 0, []), ([w, a], 1, []),
                ([a], 0, [(a, lost + a, False)]),
                ([a, b], 0, [(a, lost + a, False), (b, lost + b, False)]),
                ([a, b], 1, [(None, lost + "one of %s, %s" % (a, b), True)]),
                ([w, a], 0, [(a, lost + a, True)])):
            placed, failed = {"KPI_CHECK_1": {"footprint": "F", "models": models}}, []
            verify.check_bodies(placed, failed, collections.Counter({"KPI_CHECK_1": bodies, "KPI_CHECK_11": 3}))
            self.assertEqual([(f["model"], f["reason"], f["body_loaded"]) for f in failed], rows)
        # A model that a message names is not reported twice; one bad file in two blocks leaves no body.
        bad = "${KIPRJMOD}/m/BAD.step"
        for models, bodies, loaded in (([bad, a], 1, True), ([bad, bad], 0, False)):
            placed = {"KPI_CHECK_3": {"footprint": "F", "models": models}}
            failed = verify.read_messages(self.UNREADABLE * 2, placed)
            verify.check_bodies(placed, failed, collections.Counter({"KPI_CHECK_3": bodies}))
            self.assertEqual([(f["model"], f["body_loaded"]) for f in failed], [("/tmp/p/m/BAD.step", loaded)])

    def test_a_hidden_model_has_no_part_in_the_check(self):
        hidden = MODERN.replace('.stp"\n', '.stp"\n\t\t(hide yes)\n')
        self.assertEqual((len(verify.model_blocks(MODERN)), len(verify.model_blocks(hidden))), (1, 0))
        self.assertEqual(lib3d.model_refs(verify.board_text({1: hidden})), [])
        v = self.run_verify(0, "", self.BOARD, hidden)
        self.assertEqual((v["loaded"], v["failed"], len(v["no_model"])), ([], [], 1))

    def run_verify(self, code, stderr, step="STEP", text=MODERN):
        """verify() of one footprint, with an export that ends like this and writes ``step``."""
        path = self.t / "F.kicad_mod"
        lib3d.write_text(path, text)

        def run(cmd, **kwargs):
            if cmd[1] == "version":
                return subprocess.CompletedProcess(cmd, 0, "10.0.9\n", "")
            if cmd[1] == "fp":
                return FakeKiCad().run(*cmd)
            if step:
                Path(cmd[cmd.index("-o") + 1]).write_text(step, encoding="utf-8")
            return subprocess.CompletedProcess(cmd, code, "", stderr)

        with mock.patch.object(verify.subprocess, "run", side_effect=run):
            return verify.verify("kicad-cli", [str(path)], [str(self.t)], "${KIPRJMOD}/lib",
                                 tempfile.mkdtemp(dir=self.t))

    # What OCCT writes for the board and for a model of the first footprint.
    BOARD = "#5 = NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','=>[0:1:1:2]','',#5,#30,$);\n"
    BODY = "#9 = NEXT_ASSEMBLY_USAGE_OCCURRENCE('2','KPI_CHECK_1','',#5,#30,$);\n"

    def test_the_exit_code_does_not_decide(self):
        # KiCad 10 on Linux can lose the lines that name a model it did not read, and KiCad 9
        # complains about a .stpz that it does read.
        v = self.run_verify(2, "15:22:55: Error: error reading zip local header\n", self.BOARD)
        self.assertEqual((v["loaded"], [f["body_loaded"] for f in v["failed"]]), ([], [False]))
        self.assertEqual(v["no_body"], [str(self.t / "F.kicad_mod")])
        v = self.run_verify(2, "failed to decompress '/tmp/p/m/A.stpz'.\n", self.BOARD + self.BODY)
        self.assertEqual((len(v["loaded"]), v["failed"]), (1, []))
        # A part of a board that was exported to a STEP model is not a body of the footprint checked.
        v = self.run_verify(2, "", self.BOARD + self.BODY.replace("KPI_CHECK_1", "V1"))
        self.assertEqual((v["loaded"], len(v["failed"])), ([], 1))

    def test_no_step_file_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "KiCad check failed: kicad-cli pcb export step"):
            self.run_verify(0, "", None)

    def test_vrml_is_not_a_failure(self):
        for line in ("Cannot load any VRML model for this export.",
                     "Cannot use VRML models when exporting to non-mesh formats."):  # KiCad 9; 10 and 11
            v = self.run_verify(2, line + "\n", self.BOARD, MODERN.replace(".stp", ".wrl"))
            self.assertEqual((v["kicad_version"], v["kicad_cli_exit"], len(v["loaded"]), v["failed"]),
                             ("10.0.9", 2, 1, []))


class CustomLayout(unittest.TestCase):
    """The same checks on a library with its own names and folders."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = H.make_library(self.tmp.name, prefix="acme_", symbol_dir="symbols", footprint_dir="footprints",
                                   model_dir="models")
        self.cfg = libcfg.LibraryConfig(self.root, library_prefix="acme_", symbol_dir="symbols",
                                        footprint_dir="footprints", model_dir="models",
                                        library_mount="${ACME_KICAD_LIB}")
        (self.root / "models" / "TVS24A.stp").write_bytes(H.FAKE_STEP)

    def tearDown(self):
        self.tmp.cleanup()

    def test_classify_and_fix_with_custom_mount(self):
        self.assertEqual(lib3d.classify_ref("${ACME_KICAD_LIB}/models/TVS24A.stp", self.cfg),
                         ("ok", "models/TVS24A.stp"))
        pretty = self.root / "footprints" / "acme_protection.pretty"
        lib3d.write_text(pretty / "TVS24A.kicad_mod", H.FP_SAMACSYS.format(name="TVS24A", model="TVS24A.stp"))
        # A footprint folder without the prefix is not a category library.
        (self.root / "footprints" / "lib_protection.pretty").mkdir()
        lib3d.write_text(self.root / "footprints" / "lib_protection.pretty" / "Y.kicad_mod",
                         H.FP_SAMACSYS.format(name="Y", model="Y.stp"))
        rep = lib3d.check_library(self.cfg)
        self.assertEqual(rep["footprints"], 1)
        self.assertEqual(rep["fixable"][0]["fix"], "${ACME_KICAD_LIB}/models/TVS24A.stp")
        lib3d.apply_fixes(self.cfg, rep["fixable"])
        self.assertEqual(lib3d.check_library(self.cfg)["counts"], {"ok": 1})

    def test_category_whose_name_lacks_the_prefix_is_checked(self):
        # A category may name its library anything (name = "legacy_logic"); its
        # footprints are category footprints all the same, and the CI gate must see them.
        cfg = libcfg.LibraryConfig(self.root, library_prefix="acme_", symbol_dir="symbols",
                                   footprint_dir="footprints", model_dir="models",
                                   library_mount="${ACME_KICAD_LIB}",
                                   categories=["ics", {"key": "logic", "name": "legacy_logic"}])
        pretty = self.root / "footprints" / "legacy_logic.pretty"
        pretty.mkdir()
        lib3d.write_text(pretty / "SOD.kicad_mod", H.FP_SAMACSYS.format(name="SOD", model="TVS24A.stp"))
        self.assertIn(pretty, lib3d.footprint_dirs(cfg))
        rep = lib3d.check_library(cfg)
        self.assertEqual(rep["footprints"], 1)
        self.assertEqual(rep["counts"], {"bare": 1})
        self.assertEqual(rep["fixable"][0]["footprint"], "footprints/legacy_logic.pretty/SOD.kicad_mod")
        # A category library that carries the prefix is listed once, not twice.
        dirs = lib3d.footprint_dirs(libcfg.LibraryConfig(self.root, library_prefix="acme_",
                                                         footprint_dir="footprints", categories=["protection"]))
        self.assertEqual(dirs, sorted(d for d in (self.root / "footprints").glob("acme_*.pretty")))


if __name__ == "__main__":
    unittest.main()
