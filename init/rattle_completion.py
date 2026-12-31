"""Read-only Bash completion. Partial input is inspected, never dispatched or evaluated."""

import argparse
from collections import Counter
from pathlib import Path
import shlex

import rattle_inspect


BASH = r"""_rattle_stack_complete() {
    local match
    COMPREPLY=()
    while IFS= read -r match; do
        COMPREPLY+=("$match")
    done < <(command rattle-stack --complete-bash "${COMP_LINE:0:COMP_POINT}" "$COMP_WORDBREAKS")
}
complete -o default -F _rattle_stack_complete rattle-stack"""


def _words(line):
    # Adding a marker makes 'why ' end in an empty word. Close a quote left
    # open at the cursor. Unlike eval, shlex does not expand or execute input.
    for quote in ("", "'", '"'):
        try:
            words = shlex.split(line + "_" + quote)
        except ValueError:
            continue
        words[-1] = words[-1][:-1]
        return words
    return []


def _registry_names(items, tools):
    for key, row in items.items():
        if tools or row["kind"] != "tool":
            yield key


def _lock_names(project, direct):
    # Only suggest the shorthand where 'why' can resolve it unambiguously,
    # including when 'remove' permits only a direct selection.
    counts = Counter(name for item in project.packages for name in item.spec.libraries)
    for item in project.packages:
        for name in item.direct if direct else item.spec.libraries:
            yield f"{item.spec.module}:{name}"
            if counts[name] == 1:
                yield name


def _versions(registry, project, upgrade):
    modules, items = registry
    for key, row in items.items():
        if row["kind"] == "tool":
            continue
        item = project.find(row["module"])
        if not item or item.spec.local or row["name"] not in item.direct:
            continue
        metadata = modules[row["module"]]
        if item.spec.version not in metadata["versions"]:
            continue
        current = tuple(map(int, item.spec.version.split(".")))
        for pin, release in metadata["versions"].items():
            candidate = tuple(map(int, pin.split(".")))
            if (candidate != current and (candidate > current) == upgrade
                    and pin not in metadata["yanked"] and set(item.direct).issubset(release["exports"])):
                yield f"{key}@{pin}"


def candidates(line, breaks, parser, local_commands, read_index):
    words = _words(line)
    if len(words) < 2 or Path(words[0]).name != "rattle-stack":
        return []
    choices = next(a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    command = pending = None
    values, positionals = {}, []
    options = True
    for word in words[1:-1]:
        if pending is not None:
            values[pending.dest] = word
            pending = None
        elif options and word == "--":
            options = False
        elif options and word.startswith("-"):
            key, sep, value = word.partition("=")
            action = parser._option_string_actions.get(key)
            if action is None:
                return []
            if sep:
                values[action.dest] = value
            elif action.nargs != 0:
                pending = action
        elif command is None:
            if word not in choices:
                return []
            command = word
            parser = local_commands[word][0].make_parser() if word in local_commands else choices[word]
        else:
            positionals.append(word)

    fragment = words[-1]
    prefix = ""
    if pending is None and options and fragment.startswith("-"):
        if "=" not in fragment:
            return sorted(flag for flag in parser._option_string_actions if flag.startswith(fragment))
        flag, _, fragment = fragment.partition("=")
        prefix = "" if "=" in breaks else flag + "="
        pending = parser._option_string_actions.get(flag)
        if pending is None or pending.nargs == 0:
            return []

    # Match flags above, before touching an index or a project. Omitting
    # --index must *not* call read_index(None): that is the online registry.
    try:
        if pending and pending.choices:
            names = pending.choices
        elif pending and not (command == "new" and pending.dest == "package"):
            return []
        elif command is None:
            names = choices
        elif command == "completion" and not positionals:
            names = ("bash",)
        elif (command in ("show", "add") and not positionals) or (command == "new" and pending):
            if not values.get("index"):
                return []
            names = _registry_names(read_index(Path(values["index"]))[1], tools=command == "show")
        elif command in ("why", "remove", "upgrade", "rollback") and not positionals:
            root = Path(values.get("project", "."))
            if command in ("upgrade", "rollback") and (not values.get("index") or values.get("catalog")):
                return []
            project = rattle_inspect.checked_project(root)
            if command in ("why", "remove"):
                names = _lock_names(project, direct=command == "remove")
            else:
                names = _versions(read_index(Path(values["index"])), project, upgrade=command == "upgrade")
        else:
            return []
        # Readline replaces only the part after a word-break character, e.g.
        # 'text' in 'sample_data:text'. Do not duplicate the module prefix.
        start = max((i + 1 for i, char in enumerate(fragment) if char in breaks), default=0)
        return sorted({prefix + name[start:] for name in names if name.startswith(fragment)})
    except (OSError, ValueError, KeyError, AttributeError, TypeError, RecursionError):
        # A missing, stale or incomplete local source must not spoil typing.
        return []
