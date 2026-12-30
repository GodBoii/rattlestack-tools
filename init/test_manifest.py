"""Draft manifests from real folders. No draft may read a build file as code or list a private file."""

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import rattle_manifest
import rattle_pack
import rattle_stack


HERE = Path(__file__).resolve().parent
MODULE = 'module(name = "wires", version = "1.2.0")\n\nbazel_dep(name = "rattle")\n'
LIBRARY = '''load("@rattle//bazel:rules.bzl", "rattle_library")

rattle_library(
    name = "{name}",
    visibility = ["//visibility:public"],
    deps = [{deps}],
)
'''


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="rattle-manifest-"))) / "wires"
        self.put("MODULE.bazel", MODULE)
        self.put("LICENSE", "terms\n")
        self.library("reader", "reader", '"@rattle//library/std"')
        self.library("frames", "frames", '"//reader:reader"')

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def library(self, folder, name, deps=""):
        prefix = folder + "/" if folder else ""
        self.put(prefix + "BUILD.bazel", LIBRARY.format(name=name, deps=deps))
        self.put(prefix + "src/lib.rt", "//! code\n")
        self.put(prefix + "proofs/Lib.antt", "-- proofs\n")

    def cli(self, *args, status=0):
        out, err = io.StringIO(), io.StringIO()
        with (patch("socket.create_connection", side_effect=AssertionError("network")),
              patch("subprocess.Popen", side_effect=AssertionError("process")),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            try:
                code = rattle_stack.main(["manifest", "--project", str(self.root), *args])
            except SystemExit as stop:
                code = stop.code
        self.assertEqual(code, status, out.getvalue() + err.getvalue())
        return out.getvalue(), err.getvalue()

    def refuse(self, words):
        out, err = self.cli("--json", status=2)
        self.assertEqual(err, "")
        report = json.loads(out)
        self.assertEqual((report["schema"], report["status"]), ("rattle-manifest-draft/1", "error"))
        self.assertIn(words, report["error"])

    def test_draft_can_be_packed(self):
        out, _ = self.cli()
        manifest = json.loads(out)
        self.assertEqual(manifest["libraries"], {
            "frames": {"label": "@wires//frames:frames", "crate": "frames", "uses": ["reader"]},
            "reader": {"label": "@wires//reader:reader", "crate": "reader", "uses": []}})
        self.assertFalse((self.root / "rattle-package.json").exists())
        self.cli("--write")
        self.assertEqual(json.loads((self.root / "rattle-package.json").read_text()), manifest)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rattle_pack.main([str(self.root / "rattle-package.json"), "--dry-run"]), 0)

    def test_only_library_sources_are_listed(self):
        for name in ("reader/tests/src/main.rt", "examples/demo.rt", "notes/plan.rt", ".private/key.rt",
                     "reader/.env", "reader/README.md", "bazel-out/copy.rt", "frames/lemmas/Size.antt"):
            self.put(name, "text\n")
        self.put("reader/tests/BUILD.bazel", LIBRARY.format(name="wrong", deps='"//reader:reader"'))
        if hasattr(os, "symlink") and os.name == "posix":
            (self.root / "reader/linked.rt").symlink_to(self.root / "notes/plan.rt")
        files = json.loads(self.cli()[0])["files"]
        self.assertEqual(files, ["LICENSE", "MODULE.bazel", "frames/BUILD.bazel", "frames/lemmas/Size.antt",
                                 "frames/proofs/Lib.antt", "frames/src/lib.rt", "reader/BUILD.bazel",
                                 "reader/proofs/Lib.antt", "reader/src/lib.rt"])

    def test_library_at_the_root(self):
        self.library("", "wires", '"//frames"')
        manifest = json.loads(self.cli()[0])
        self.assertEqual(manifest["libraries"]["wires"], {"label": "@wires//:wires", "crate": "wires", "uses": ["frames"]})
        self.assertIn("src/lib.rt", manifest["files"])

    def test_missing_proofs_file_is_named(self):
        (self.root / "frames/proofs/Lib.antt").rename(self.root / "moved.txt")
        self.refuse("frames/proofs/Lib.antt is missing")

    def test_private_library_is_reported(self):
        self.put("reader/BUILD.bazel", 'rattle_library(name = "reader")\n')
        self.assertIn("not public", self.cli()[1])
        self.assertIn("not public", json.loads(self.cli("--json")[0])["notes"][0])

    def test_refusals_say_what_to_change(self):
        cases = (
            ("reader/BUILD.bazel", LIBRARY.format(name="reader", deps='"@other//x"'), "nothing beyond Rattle"),
            ("reader/BUILD.bazel", LIBRARY.format(name="reader", deps='"//missing:x"'), "not a rattle_library"),
            ("reader/BUILD.bazel", LIBRARY.format(name="frames", deps=""), "same target name"),
            ("reader/BUILD.bazel", "rattle_library(", "plain Bazel file"),
            ("MODULE.bazel", MODULE + 'local_path_override(module_name = "rattle", path = "../r")\n', "override"),
            ("MODULE.bazel", "module(name = NAME)\n", "literal module name"),
        )
        for name, text, words in cases:
            with self.subTest(words=words):
                before = (self.root / name).read_text()
                self.put(name, text)
                try:
                    self.refuse(words)
                finally:
                    self.put(name, before)
        (self.root / "LICENSE").rename(self.root / "TERMS")
        self.refuse("LICENSE")

    def test_build_files_are_never_run(self):
        mark = self.root / "ran"
        self.put("reader/BUILD.bazel", f'open({str(mark)!r}, "w")\n' + LIBRARY.format(name="reader", deps=""))
        self.cli()
        self.assertFalse(mark.exists())

    def test_existing_manifest_is_kept(self):
        self.put("rattle-package.json", "mine\n")
        self.assertIn("already exists", self.cli("--write", status=2)[1])
        self.assertEqual((self.root / "rattle-package.json").read_text(), "mine\n")

    def test_shipped_example_matches_its_hand_written_manifest(self):
        folder = HERE / "examples/sample_data"
        written = json.loads((folder / "rattle-package.json").read_text())
        drafted, _ = rattle_manifest.draft(folder)
        self.assertEqual(sorted(drafted["files"]), sorted(written["files"]))
        self.assertEqual({v["label"] for v in drafted["libraries"].values()},
                         {v["label"] for v in written["libraries"].values()})


if __name__ == "__main__":
    unittest.main()
