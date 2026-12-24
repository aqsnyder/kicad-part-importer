"""Check that footprints' 3D models load in KiCad, with kicad-cli alone
(kicad_lib_3d.verify_in_kicad() calls verify()). The same steps for KiCad 9,
10 and 11; no KiCad Python is involved.

1. The footprints are copied into one folder library as V<n>.kicad_mod and
   `kicad-cli fp upgrade` writes them in this KiCad's own format. It fails for
   the whole library, without a name, when KiCad cannot read one of the files,
   so the library is then split in halves until the unreadable ones are alone.
2. The work folder is laid out like a project that mounts the library: every
   model path of the form <MOUNT>/<rel> gets <library root>/<rel> copied to
   where <MOUNT> points in that throwaway project (first library root that has
   it wins; for a ${VAR} mount, kicad-cli runs with VAR set to a folder in the
   work folder). Other path forms are left as they are, so they fail exactly
   as they would in a real project.
3. verify.kicad_pcb gets one footprint KPI_CHECK_<n> per file, on a grid inside
   a board outline, with the (model ...) and (embedded_files ...) blocks KiCad
   wrote in step 1: all a STEP export needs. With a minimal verify.kicad_pro (kicad-cli
   needs the project file for ${KIPRJMOD}), `kicad-cli pcb export step` runs.

MOUNT is how projects reach the library root: ``${KIPRJMOD}`` or
``${KIPRJMOD}/<path>`` (the library inside, or next to, the project), or
``${VAR}`` / ``${VAR}/<path>`` for any other path variable.

A model loaded when the STEP file has an occurrence named KPI_CHECK_<n> for it.
The exit code cannot tell (0 when models are missing, 2 for a good .stpz in
KiCad 9), and the messages do not name every model. They give the reasons:
"Could not add 3D model for KPI_CHECK_3." + why on the next line, or "No model
for filename '<path>'." for a file that exists but is not a model.
"""
import collections
import os
import posixpath
import re
import shutil
import subprocess
import time

import kicad_lib_3d as lib3d

_MOUNT_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}(?:/(.*))?$")
_NO_MODEL_RE = re.compile(r"No model for filename '(.+)'\.?$")
# The reference of footprint n on the check board: a model exported from a real board can hold
# the references of that board, so it is one no real part has.
_REF = "KPI_CHECK_%d"
_BODY_RE = re.compile(rb"NEXT_ASSEMBLY_USAGE_OCCURRENCE\s*\(\s*'[^']*'\s*,\s*'(KPI_CHECK_\d+)'")
# A STEP export leaves VRML models out, good or bad, so they do not count as failed.
_VRML = (".wrl", ".wrz")
_COLS, _PITCH = 8, 20  # the grid the footprints stand on, in mm
# From this board format on (KiCad 11), a footprint's place is a (transform ...).
_TRANSFORM_FORMAT = 20260616

# Any KiCad reads this one: to learn which format the installed one writes.
_PLAIN_FOOTPRINT = '(footprint "V0" (version 20211014) (generator pcbnew)\n  (layer "F.Cu")\n)\n'

_BOARD = """(kicad_pcb (version %d) (generator "kicad_part_importer")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (2 "B.Cu" signal)
    (5 "F.SilkS" user)
    (25 "Edge.Cuts" user)
  )
  (gr_rect (start 0 0) (end %d %d) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts"))
%s
)
"""


def mount_layout(work, mount):
    """Where the throwaway project and the mounted library go inside ``work``.

    Returns (project_dir, mount_dir, env): the folder that holds the board and
    project file, the folder <MOUNT> resolves to, and the environment
    variables kicad-cli needs. A mount that climbs out of the project
    (``${KIPRJMOD}/../lib``) gets a project folder nested deep enough that
    everything stays inside ``work``."""
    m = _MOUNT_RE.match(mount.replace("\\", "/").rstrip("/"))
    if not m:
        raise ValueError("mount %r must be ${KIPRJMOD}[/<path>] or ${VAR}[/<path>]" % mount)
    var, sub = m.group(1), posixpath.normpath(m.group(2) or ".")
    parts = [] if sub == "." else sub.split("/")
    ups = 0
    while ups < len(parts) and parts[ups] == "..":
        ups += 1
    base = work if var == "KIPRJMOD" else os.path.join(work, "env_" + var)
    anchor = os.path.join(base, *(["p"] * ups)) if ups else base
    mount_dir = os.path.normpath(os.path.join(anchor, *parts)) if parts else anchor
    if var == "KIPRJMOD":
        return anchor, mount_dir, {}
    return work, mount_dir, {var: anchor}


class _KiCad:
    """Runs one kicad-cli, all runs together within ``timeout`` seconds."""

    def __init__(self, cli, timeout):
        self.cli = cli
        self.end = time.monotonic() + timeout
        self.last = None

    def run(self, *args, env=None):
        try:
            self.last = subprocess.run([self.cli] + list(args), capture_output=True, text=True, encoding="utf-8",
                                       errors="replace", env=env, timeout=max(0.1, self.end - time.monotonic()))
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("KiCad check could not run: %s" % exc)
        return self.last

    def failure(self, what):
        """The error for a last run that did not do its work."""
        r = self.last
        return RuntimeError("KiCad check failed: kicad-cli %s (exit %d): %s"
                            % (what, r.returncode, (r.stderr.strip() or r.stdout.strip())[-2000:]))


def _upgrade(kicad, files, work):
    """{n: text} of the footprint files {n: path} in this KiCad's format, or None
    when KiCad cannot read one of them (or runs into another error)."""
    src, dst = os.path.join(work, "footprints.pretty"), os.path.join(work, "upgraded.pretty")
    for d in (src, dst):
        shutil.rmtree(d, ignore_errors=True)
    os.makedirs(src)
    for n, path in files.items():
        shutil.copyfile(path, os.path.join(src, "V%d.kicad_mod" % n))
    r = kicad.run("fp", "upgrade", "--force", "-o", dst, src)
    if r.returncode != 0:
        return None
    try:
        return {n: lib3d.read_text(os.path.join(dst, "V%d.kicad_mod" % n)) for n in files}
    except OSError:
        return None


def _load(kicad, files, work, known_bad=False):
    """{n: text} of those of the footprint files {n: path} that KiCad reads.
    known_bad: one of them is known to be unreadable, so do not try them all."""
    texts = None if known_bad else _upgrade(kicad, files, work)
    if texts is not None:
        return texts
    if len(files) == 1:
        return {}
    keys = list(files)
    first, second = ({n: files[n] for n in part} for part in (keys[:len(keys) // 2], keys[len(keys) // 2:]))
    texts = _load(kicad, first, work)
    texts.update(_load(kicad, second, work, known_bad=len(texts) == len(first)))
    return texts


def load_footprints(kicad, paths, version, work):
    """Have KiCad read every footprint file. Returns ({n: text}, [load error]): n
    counts ``paths`` from 1, the text is the footprint in this KiCad's format,
    and a load error is {"footprint": path, "error": why}."""
    errors, files = {}, {}
    for n, path in enumerate(paths, 1):
        if os.path.isfile(path):
            files[n] = path
        else:
            errors[n] = "no such file"
    texts = _upgrade(kicad, files, work) if files else {}
    if texts is None:
        # Which ones? First those a newer KiCad saved: a KiCad refuses any file whose
        # format is newer than its own, and a library can be full of them.
        plain = os.path.join(work, "plain.kicad_mod")
        lib3d.write_text(plain, _PLAIN_FOOTPRINT)
        own = _upgrade(kicad, {0: plain}, work)
        if own is None:
            raise kicad.failure("fp upgrade")
        own_format = lib3d.format_version(own[0])
        for n, path in list(files.items()):
            with open(path, encoding="utf-8", errors="replace") as fh:
                newer = lib3d.newer_kicad(fh.read(1000), own_format)
            if newer:
                errors[n] = "saved by KiCad %s, which KiCad %s cannot read" % (newer, version)
                del files[n]
        texts = _load(kicad, files, work) if files else {}
        for n in files:
            if n not in texts:
                errors[n] = "FootprintLoad returned None"
    return texts, [{"footprint": paths[n - 1], "error": errors[n]} for n in sorted(errors)]


def model_blocks(text):
    """The (model ...) blocks of a footprint that KiCad loads: those with a file (a
    body KiCad 11 extrudes has none) that are not hidden."""
    blocks = [text[s:e] for head, s, e in lib3d.child_blocks(text, lib3d.footprint_start(text)) if head == "model"]
    return [b for b in blocks if lib3d.model_refs(b) and "(hide yes)" not in b]


def board_text(texts):
    """The board: one footprint KPI_CHECK_<n> per {n: text} of load_footprints, carrying its
    models and embedded files only."""
    version = lib3d.format_version(next(iter(texts.values())))
    place = "(transform (translate %d %d) (rotate 0) (scale 1 1))" if version >= _TRANSFORM_FORMAT else "(at %d %d)"
    out = []
    for n, text in sorted(texts.items()):
        row, col = divmod(n - 1, _COLS)
        blocks = [text[s:e] for head, s, e in lib3d.child_blocks(text, lib3d.footprint_start(text))
                  if head == "embedded_files"] + model_blocks(text)
        out += ['  (footprint "%s" (layer "F.Cu") %s' % (_REF % n, place % (10 + _PITCH * col, 10 + _PITCH * row)),
                '    (property "Reference" "%s" (at 0 0 0) (layer "F.SilkS"))' % (_REF % n)]
        out += ["    " + b for b in blocks] + ["  )"]
    rows = (max(texts) - 1) // _COLS + 1
    return _BOARD % (version, 20 + _PITCH * _COLS, 20 + _PITCH * rows, "\n".join(out))


def _file_name(path):
    return lib3d.model_basename(path).lower()


def read_messages(log, placed):
    """The models that did not load, as far as the lines `kicad-cli pcb export step`
    printed name them: one {"footprint", "ref", "model", "reason"} per model.
    ``placed`` is {ref: {"footprint": path, "models": [path, ...]}}."""
    failed = []
    unreadable_seen = set()  # (ref, model file name) already reported as unreadable
    for k, ln in enumerate(log):
        m = re.match(r"Could not add 3D model for (\S+?)\.?$", ln)
        if m and m.group(1) in placed:
            ref = m.group(1)
            reason = log[k + 1] if k + 1 < len(log) else ""
            model = reason.split(":", 1)[1].strip() if reason.startswith("File not found:") else None
            failed.append({"footprint": placed[ref]["footprint"], "ref": ref, "model": model, "reason": reason})
            continue
        m = _NO_MODEL_RE.match(ln)
        if m:
            base = _file_name(m.group(1))
            why = log[k - 1] if k > 0 and log[k - 1].startswith("Cannot identify") else ln
            for ref, info in placed.items():
                if (ref, base) in unreadable_seen:  # the line repeats once per footprint using the file
                    continue
                if any(_file_name(x) == base for x in info["models"]):
                    failed.append({"footprint": info["footprint"], "ref": ref, "model": m.group(1),
                                   "reason": "not a readable model file: " + why})
                    unreadable_seen.add((ref, base))
    return failed


def check_bodies(placed, failed, bodies):
    """Compare the models of every footprint with the bodies the STEP file has for it
    ({ref: count}). Adds a row to ``failed`` for each model that is not there and
    that no message named, and sets "body_loaded" in all rows. (KiCad names an
    embedded model by a temporary file, and KiCad 10 on Linux can lose messages.)"""
    for ref, info in placed.items():
        rows = [f for f in failed if f["ref"] == ref]
        named = {_file_name(f["model"]) for f in rows if f["model"]}
        rest = [m for m in info["models"] if _file_name(m) not in named]
        solid = [m for m in rest if not m.lower().endswith(_VRML)]
        missing = len(solid) - bodies[ref] - sum(not f["model"] for f in rows)
        # With another body there, nothing tells which of the models is missing.
        for model in solid if missing == len(solid) else [None] * missing:
            rows.append({"footprint": info["footprint"], "ref": ref, "model": model,
                         "reason": "KiCad could not read the model: " + (model or "one of " + ", ".join(solid))})
            failed.append(rows[-1])
        for f in rows:
            f["body_loaded"] = bodies[ref] > 0 or len(rest) > len(solid)


def verify(kicad_cli, footprints, lib_roots, mount, work, timeout=600):
    """Check the models of footprint files; returns the report:

      {"kicad_version", "kicad_cli_exit", "checked", "loaded": [...],
       "failed": [{footprint, ref, model, reason, body_loaded}],
       "no_body": [...], "no_model": [...],
       "load_errors": [{footprint, error}], "log": [...]}

    "failed" has one row per model that did not load ("model" is None when nothing
    tells which one). body_loaded is true when another (model ...) of the same
    footprint did load, so the part still has its 3D body and the failing block is
    a dead extra reference. "no_body" lists the footprints that carry models but
    got no body at all. "load_errors" lists the footprints KiCad cannot read.

    ``work`` is a folder for the scratch files. Raises RuntimeError when the
    check itself could not be made."""
    work = os.path.abspath(work)
    project, mount_dir, env_extra = mount_layout(work, mount)
    mount_prefix = mount.replace("\\", "/").rstrip("/") + "/"
    os.makedirs(project, exist_ok=True)
    kicad = _KiCad(kicad_cli, timeout)
    r = kicad.run("version")
    if r.returncode != 0:
        raise kicad.failure("version")
    version = r.stdout.strip()

    texts, load_errors = load_footprints(kicad, footprints, version, work)
    placed = {_REF % n: {"footprint": footprints[n - 1], "models": lib3d.model_refs("".join(model_blocks(text)))}
              for n, text in sorted(texts.items())}
    log, failed, code = [], [], None
    if placed:
        for m in {m for info in placed.values() for m in info["models"] if m.startswith(mount_prefix)}:
            rel = m[len(mount_prefix):].split("/")
            src = next((p for p in (os.path.join(root, *rel) for root in lib_roots) if os.path.isfile(p)), None)
            dst = os.path.join(mount_dir, *rel)
            if src and not os.path.exists(dst):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
        pcb, step = os.path.join(project, "verify.kicad_pcb"), os.path.join(work, "verify.step")
        if os.path.exists(step):  # of an earlier check in the same folder
            os.remove(step)
        lib3d.write_text(pcb, board_text(texts))
        lib3d.write_text(os.path.join(project, "verify.kicad_pro"),
                         '{"meta": {"filename": "verify.kicad_pro", "version": 1}}\n')
        r = kicad.run("pcb", "export", "step", "-f", "-o", step, pcb, env=dict(os.environ, **env_extra))
        code = r.returncode
        log = [ln.strip() for ln in (r.stdout + "\n" + r.stderr).splitlines() if ln.strip()]
        if not os.path.isfile(step):
            raise kicad.failure("pcb export step")
        with open(step, "rb") as fh:
            bodies = collections.Counter(ref.decode() for ref in _BODY_RE.findall(fh.read()))
        failed = read_messages(log, placed)
        check_bodies(placed, failed, bodies)

    failed_refs = {f["ref"] for f in failed}
    return {
        "kicad_version": version,
        "kicad_cli_exit": code,
        "checked": len(footprints),
        "loaded": [info["footprint"] for ref, info in placed.items() if info["models"] and ref not in failed_refs],
        "failed": failed,
        "no_body": sorted({f["footprint"] for f in failed if not f["body_loaded"]}),
        "no_model": [info["footprint"] for info in placed.values() if not info["models"]],
        "load_errors": load_errors,
        "log": log[-50:],
    }
