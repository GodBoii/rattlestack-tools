"""Run the emitted completion through Bash against local index and lock fixtures."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

import rattle_stack as stack
import test_registry_client


@unittest.skipUnless(shutil.which("bash"), "requires Bash")
class BashCompletionTests(unittest.TestCase):
    setUp = test_registry_client.RegistryClientTest.setUp
    add_source = test_registry_client.RegistryClientTest.add_source
    save = test_registry_client.RegistryClientTest.save
    cli = test_registry_client.RegistryClientTest.cli

    def bash(self, line, *, cwd=None):
        # Use the real command entry point, including a directory with a space.
        root = self.path.resolve().parent.parent
        exe = root / "local bin" / "rattle-stack"
        exe.parent.mkdir(exist_ok=True)
        exe.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, "-B", stack.__file__]) + ' "$@"\n')
        exe.chmod(0o755)
        env = {**os.environ, "HOME": str(root), "PATH": str(exe.parent) + os.pathsep + os.environ["PATH"]}
        script = """
        set -e
        generated=$(rattle-stack completion bash)
        source /dev/stdin <<< "$generated"
        # Paths such as '--index ./mir' fall back to Readline's file names.
        [[ $(complete -p rattle-stack) == *'-o default'* ]]
        COMP_LINE=$1
        COMP_POINT=${#COMP_LINE}
        COMP_WORDBREAKS=:=@
        _rattle_stack_complete
        for match in "${COMPREPLY[@]}"; do printf '%s\\n' "$match"; done
        """
        result = subprocess.run(["bash", "--noprofile", "--norc", "-c", script, "test", line],
                                cwd=cwd, env=env, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertFalse((root / ".bashrc").exists())
        return result.stdout.splitlines()

    def test_show_uses_only_an_explicit_index(self):
        self.assertIn("show", self.bash("rattle-stack sh"))
        self.assertEqual(self.bash("rattle-stack show core-"), [])
        hits = self.bash(f"rattle-stack --index {self.path} show core-")
        self.assertIn("core-binary", hits)
        self.assertTrue(all(x.startswith("core-") for x in hits))
        self.assertEqual(self.bash("rattle-stack --index missing show core-"), [])
        self.assertIn("--json", self.bash("rattle-stack --index missing show --"))

    def test_command_and_delegated_flags_are_available_without_files(self):
        flags = self.bash("rattle-stack upgrade --")
        self.assertIn("--expect-plan", flags)
        self.assertIn("--dry-run", flags)
        self.assertNotIn("--kind", flags)
        self.assertIn("--distdir", self.bash("rattle-stack check --"))
        self.assertIn("--out", self.bash("rattle-stack pack --"))

    def test_why_suggests_checked_qualified_names_in_a_project_with_spaces(self):
        self.cli("new", "app", "--with", "core-text")
        self.cli("add", "packet-text", "--project", "app", "--apply")
        root = Path("a project")
        Path("app").rename(root)
        line = "rattle-stack why --project 'a project' "
        hits = self.bash(line)
        self.assertIn("rattlestack_core:text", hits)
        self.assertIn("sample_data:text", hits)
        self.assertNotIn("text", hits)
        # With Bash's default word breaks, Readline replaces only the part after ':'.
        self.assertEqual(self.bash(line + "sample_data:te"), ["text"])
        self.assertIn("sample_data:text", self.bash("rattle-stack why ", cwd=root))
        (root / "MODULE.bazel").write_text("out of date\n")
        self.assertEqual(self.bash(line), [])
        self.assertIn("--project", self.bash(line + "--"))

    def test_upgrade_and_rollback_need_a_checked_project_and_a_local_index(self):
        self.cli("new", "receiver", "--with", "packet-wire")
        self.cli("add", "packet-text", "--project", "receiver", "--apply")
        metadata = self.index["modules"]["sample_data"]
        for pin in ("0.9.0", "1.0.1", "1.0.2"):
            metadata["versions"][pin] = metadata["versions"]["1.0.0"]
        metadata["versions"]["1.1.0"] = {"exports": ["wire"]}
        metadata["yanked"]["1.0.2"] = "withdrawn"
        self.save()
        prefix = f"rattle-stack --index {self.path} "
        self.assertEqual(self.bash(prefix + "upgrade --project receiver packet-wire@"), ["1.0.1"])
        self.assertEqual(self.bash(prefix + "rollback --project receiver packet-text@"), ["0.9.0"])
        self.assertEqual(self.bash("rattle-stack upgrade --project receiver packet-"), [])
        self.assertEqual(self.bash(prefix + "upgrade --project missing packet-"), [])

    def test_new_accepts_package_ids_after_with_not_as_the_project_name(self):
        prefix = f"rattle-stack --index={self.path} new "
        self.assertEqual(self.bash(prefix + "core-"), [])
        self.assertIn("core-binary", self.bash(prefix + "client --with core-"))
        self.assertIn("core-binary", self.bash(prefix + "client --with=core-"))

    def test_completing_an_argument_never_dispatches_a_command_or_fetches(self):
        with (patch.object(stack, "build_opener", side_effect=AssertionError("network")),
              patch.object(stack, "run", side_effect=AssertionError("command dispatch"))):
            self.assertEqual(stack.main(["--complete-bash", "rattle-stack show core-", ":="]), 0)
            self.assertEqual(stack.main(["--complete-bash", "rattle-stack upgrade --apply ", ":="]), 0)
