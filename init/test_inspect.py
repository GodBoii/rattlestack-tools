"""The dependency graph export and the structured search filters."""
from contextlib import redirect_stderr, redirect_stdout
import io
import re
from types import SimpleNamespace
import unittest

import rattle_inspect as inspect
import rattle_stack as stack
import test_registry_client


def package(module, version, direct, uses):
    def closure(names):
        found, pending = set(), list(names)
        while pending:
            name = pending.pop()
            if name not in found:
                found.add(name)
                pending.extend(uses[name])
        return found
    libraries = {name: SimpleNamespace(uses=children) for name, children in uses.items()}
    return SimpleNamespace(direct=direct, spec=SimpleNamespace(
        module=module, version=version, libraries=libraries, closure=closure))


class GraphTests(unittest.TestCase):
    def test_diamond_and_a_second_module_with_the_same_export_name(self):
        project = SimpleNamespace(name="app", packages=(
            package("one", "1.0.0", ("top",),
                    {"top": ("right", "left"), "left": ("text",), "right": ("text",), "text": ()}),
            package("two", "2.1.0", ("text",), {"text": ()})))
        dot = inspect.graph(project)
        self.assertEqual(dot, inspect.graph(project))
        edges = re.findall(r'^  "(.+)" -> "(.+)";$', dot, re.M)
        self.assertEqual(sorted(edges), [("app", "one:top"), ("app", "two:text"), ("one:left", "one:text"),
                                         ("one:right", "one:text"), ("one:top", "one:left"),
                                         ("one:top", "one:right")])
        self.assertIn('"one:text" [label="text\\none@1.0.0"];', dot)
        self.assertIn('"two:text" [label="text\\ntwo@2.1.0", style=filled, fillcolor=lightgrey];', dot)

    def test_quotes_and_backslashes_stay_inside_the_label(self):
        odd = SimpleNamespace(name='a"b\\c', packages=())
        self.assertEqual(inspect.graph(odd).splitlines()[0], 'digraph "a\\"b\\\\c" {')


class CommandTests(unittest.TestCase):
    setUp = test_registry_client.RegistryClientTest.setUp
    add_source = test_registry_client.RegistryClientTest.add_source
    save = test_registry_client.RegistryClientTest.save
    cli = test_registry_client.RegistryClientTest.cli

    def test_graph_of_real_projects(self):
        self.cli("new", "frames", "--with", "frames")
        dot = self.cli("graph", "--project", "frames")
        self.assertEqual(re.findall(r'^  "(.+)" -> "(.+)";$', dot, re.M), [
            ("rattlestack_core:binary", "rattlestack_core:bytes"), ("frames", "rattlestack_core:frames"),
            ("rattlestack_core:frames", "rattlestack_core:binary")])
        self.cli("new", "empty")
        self.assertEqual(self.cli("graph", "--project", "empty").splitlines(),
                         ['digraph "empty" {', "  node [shape=box];", '  "empty" [shape=doubleoctagon];', "}"])

    def test_kind_and_tag_filters(self):
        rows = self.index["packages"]
        base = rows[0]
        rows.append({**base, "id": "packet-lab", "name": "lab", "kind": "example", "tags": ["Networking"]})
        tool = {key: base[key] for key in ("author", "license", "source", "version")}
        rows.append({**tool, "id": "sniffer", "name": "sniffer", "kind": "tool", "tags": ["cli"],
                     "summary": "Watch the network"})
        for row in rows:
            if row["id"].startswith("core-") or row["id"] == "packet-text":
                row["tags"] = ["core"]
        self.save()
        ids = lambda *args: re.findall(r"^(\S+)@", self.cli("search", *args), re.M)
        self.assertEqual(ids("network"), ["packet-lab", "packet-wire", "sniffer"])
        self.assertEqual(ids("--tag", "NETWORK"), ["packet-wire"])
        self.assertEqual(ids("--kind", "Example"), ["packet-lab"])
        self.assertEqual(ids("--kind", "tool", "network"), ["sniffer"])
        self.assertEqual(ids("--tag", "network", "--tag", "core"), [])
        self.assertIn("No matching", self.cli("search", "--kind", "tool", "--tag", "network"))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            stack.main(["--index", str(self.path), "search", "--kind", "crate"])
        self.assertIn("invalid choice", err.getvalue())


if __name__ == "__main__":
    unittest.main()
