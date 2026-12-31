"""Draft a rattle-package/1 manifest from a module's source tree, without running Bazel."""

import ast
import json
import os
from pathlib import Path
import sys

from rattle_init import argument_parser, version_flag, wants_json
from rattle_pack import _plan
from rattle_vendor import SOURCE_LIMIT, _directory, check_module, read_member, source_name


# Directories that hold checks and examples. The archive carries what a dependent needs to build.
SKIPPED = frozenset({"tests", "test", "examples", "example", "benches", "bench", "docs", "vendor", "assets", "tools"})
SCAN_LIMIT = 20000


def _calls(source: bytes, name: str):
    """Yield top-level calls with their literal keyword arguments. Nothing is evaluated."""
    try:
        tree = ast.parse(source.decode("utf-8"))
    except (SyntaxError, ValueError) as exc:
        raise ValueError(f"Cannot read {name} as a plain Bazel file.") from exc
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name):
            fields = {}
            for word in node.value.keywords:
                try:
                    fields[word.arg] = ast.literal_eval(word.value)
                except (ValueError, TypeError):
                    fields[word.arg] = None
            yield node.value.func.id, fields


def _scan(root: Path):
    """List allowed source files below root. Links, hidden and skipped folders are left out."""
    found, seen = [], 0
    def visit(folder, prefix):
        nonlocal seen
        with os.scandir(folder) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                seen += 1
                if seen > SCAN_LIMIT:
                    raise ValueError(f"More than {SCAN_LIMIT} files. Run this in the module's own folder.")
                if entry.name.startswith(".") or entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if entry.name.lower() not in SKIPPED and not entry.name.startswith("bazel-"):
                        visit(entry.path, prefix + entry.name + "/")
                elif entry.is_file(follow_symlinks=False):
                    found.append(prefix + entry.name)
    visit(root, "")
    return found


def _label(value, package):
    """Return (package, target) for a label in this module, or None for another module."""
    if not isinstance(value, str) or value.startswith("@"):
        return None
    if value.startswith("//"):
        folder, _, target = value[2:].partition(":")
        return folder, target or folder.rsplit("/", 1)[-1]
    return package, value.removeprefix(":")


def draft(root: Path) -> tuple[dict, list[str]]:
    root = root.resolve(strict=True)
    names = _scan(root)
    if "MODULE.bazel" not in names:
        raise ValueError("No MODULE.bazel here. Run this in the module's own folder.")
    contents = read_member(root, "MODULE.bazel")
    module = next((f for name, f in _calls(contents, "MODULE.bazel") if name == "module"), None)
    if not module or not all(isinstance(module.get(k), str) for k in ("name", "version")):
        raise ValueError("Use a literal module name and version in MODULE.bazel.")
    check_module(contents, module["name"], module["version"])
    if any(name.startswith("local_") or name.endswith("_override") for name, _ in _calls(contents, "MODULE.bazel")):
        raise ValueError("MODULE.bazel has an override, which a published archive must not carry.")

    notes, targets, packages = [], {}, set()
    for name in names:
        if name.rsplit("/", 1)[-1] != "BUILD.bazel":
            continue
        package = name.removesuffix("BUILD.bazel").rstrip("/")
        for rule, fields in _calls(read_member(root, name), name):
            if rule != "rattle_library":
                continue
            target, deps = fields.get("name"), fields.get("deps", [])
            if not isinstance(target, str) or not isinstance(deps, list):
                notes.append(f"{name}: skipped a rattle_library whose name or deps are not plain values")
                continue
            public = "//visibility:public" in (fields.get("visibility") or [])
            targets[package, target] = (deps, public)
            packages.add(package)
    if len({target for _, target in targets}) != len(targets):
        raise ValueError("Two libraries have the same target name. Each crate needs its own.")
    keys = {at: at[1] for at in targets}
    libraries = {}
    for at, (deps, public) in sorted(targets.items()):
        package, target = at
        if not public:
            notes.append(f"//{package}:{target} is not public, so other projects cannot depend on it")
        uses = []
        for dep in deps:
            inner = _label(dep, package)
            if inner in keys:
                uses.append(keys[inner])
            elif inner is not None:
                raise ValueError(f"//{package}:{target} depends on {dep}, which is not a rattle_library listed here.")
            elif not dep.startswith("@rattle//"):
                raise ValueError(f"//{package}:{target} depends on {dep}. The registry accepts only modules "
                                 "that need nothing beyond Rattle itself.")
        libraries[target] = {"label": f'@{module["name"]}//{package}:{target}', "crate": target, "uses": sorted(uses)}
    if not libraries:
        raise ValueError("Found no rattle_library in this module.")

    for package in sorted(packages):
        proofs = f"{package}/proofs/Lib.antt".lstrip("/")
        if proofs not in names:
            raise ValueError(f"{proofs} is missing. Rattle can build without it, but installed clients ask for it. "
                             "Add the default one that rattle-stack new writes, and rebuild.")

    # A file belongs to a library if the nearest package above it holds one.
    all_packages = {n.removesuffix("BUILD.bazel").rstrip("/") for n in names if n.rsplit("/", 1)[-1] == "BUILD.bazel"}
    files, total = [], 0
    for name in names:
        try:
            source_name(name)
        except ValueError:
            continue
        folder = name.rpartition("/")[0]
        while folder and folder not in all_packages:
            folder = folder.rpartition("/")[0]
        if name in ("MODULE.bazel", "LICENSE", "NOTICE") or folder in packages:
            files.append(name)
            total += (root / name).stat().st_size
    if total > SOURCE_LIMIT:
        raise ValueError("The source files exceed 32 MiB in total.")
    manifest = {"schema": "rattle-package/1", "module": module["name"], "version": module["version"],
                "libraries": libraries, "files": sorted(files)}
    _plan(manifest, None)
    return manifest, notes


def make_parser(json_mode=False):
    parser = argument_parser(
        json_mode, prog="rattle-stack manifest", description=__doc__, allow_abbrev=False,
        epilog="Tests, examples, benchmarks, docs, hidden files and links are left out. Read the list before "
               "you publish: it decides which files leave your machine. Continue with rattle-stack prepare.")
    version_flag(parser)
    parser.add_argument("--project", type=Path, default=Path("."), help="folder with MODULE.bazel, default here")
    parser.add_argument("--write", action="store_true", help="save it as a new rattle-package.json in that folder")
    parser.add_argument("--json", action="store_true", help="report the manifest and notes as one JSON object")
    return parser


def main(argv=None) -> int:
    json_mode = wants_json(argv)
    parser = make_parser(json_mode)
    try:
        args = parser.parse_args(argv)
        manifest, notes = draft(args.project)
        body = json.dumps(manifest, indent=2) + "\n"
        if args.write:
            with _directory(args.project.resolve(strict=True)):
                with (args.project / "rattle-package.json").open("x", encoding="utf-8", newline="\n") as stream:
                    stream.write(body)
    except FileExistsError:
        return _fail(json_mode, "rattle-package.json already exists. Move it away, or omit --write and compare.")
    except (OSError, ValueError, RecursionError) as exc:
        return _fail(json_mode, str(exc))
    if json_mode:
        print(json.dumps({"schema": "rattle-manifest-draft/1", "status": "ok", "written": args.write,
                          "manifest": manifest, "notes": notes}))
        return 0
    if args.write:
        print(f'Wrote rattle-package.json: libraries {len(manifest["libraries"])}, files {len(manifest["files"])}')
    else:
        print(body, end="")
    for note in notes:
        print("note: " + ascii(note)[1:-1], file=sys.stderr)
    return 0


def _fail(json_mode, message):
    if json_mode:
        print(json.dumps({"schema": "rattle-manifest-draft/1", "status": "error", "error": message}))
    else:
        print("rattle-stack manifest: " + ascii(message)[1:-1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
