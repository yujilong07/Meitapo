"""The layers of the core (docs/architecture.md): what may import what.

    machine   hardware, catalog, calibration, download, planner, models, engines (and the leaf modules they share):
              knows nothing of tasks, files of a project or the window
    agent     the model's tools and the loop's pieces: no window, no API, no command line
    services  review, github, history, explain, jira, running, settings: no window, no command line
    app       the chats, the API and the window's server; `app/desktop.py` alone holds the native window
    cli       the command line: the one place that starts the app

A lower layer never imports a higher one, so the machine's core never jumps straight into the window, and a change
in the window cannot reach what runs the model. The rules are read from the imports themselves (lazy ones too).
One import that breaks a rule today is named in `KNOWN`: it is debt, and the test fails for any new one.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).parent.parent / "src" / "meitapo"

# Leaves import nothing of the core above them: the machine, the agent and the services all use them.
LEAVES = {"errors", "paths", "files", "gitread", "secretfiles", "redact", "tomodel", "__version__", "__init__"}
LAYERS: dict[str, int] = {
    **dict.fromkeys(("hardware", "catalog", "calibration", "download", "planner", "models", "engines", *LEAVES), 0),
    "agent": 1,
    **dict.fromkeys(("review", "github", "history", "explain", "jira", "running", "settings"), 2),
    "app": 3,
    "eval": 4,
    "cli": 4,
    "__main__": 5,
}
# (importing module, imported part): a rule broken today. Remove the line when the code is fixed.
KNOWN = {
    ("review.service", "app"),  # the review service publishes on the app's event bus (app/events.py)
    ("agent.issue_draft", "github"),  # sizes of an issue's title and body, from the module that sends it
}

def imports() -> list[tuple[str, str, str]]:
    """(module, part of the core it imports, the full import), for every import of `meitapo` in the source."""
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        module = ".".join(path.relative_to(ROOT).with_suffix("").parts)
        for node in ast.walk(ast.parse(path.read_text())):
            names: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module == "meitapo":
                    names = [alias.name for alias in node.names]
                elif node.module.startswith("meitapo."):
                    names = [node.module.split(".", 1)[1]]
            elif isinstance(node, ast.Import):
                names = [alias.name.split(".", 1)[1] for alias in node.names if alias.name.startswith("meitapo.")]
            for name in names:
                found.append((module, name.split(".")[0], name))
    return found


def part_of(module: str) -> str:
    return module.split(".")[0]


def test_every_part_of_the_core_has_a_layer():
    parts = {part_of(".".join(p.relative_to(ROOT).with_suffix("").parts)) for p in ROOT.rglob("*.py")}
    assert not parts - set(LAYERS), f"a new part must be placed in a layer: {sorted(parts - set(LAYERS))}"


def test_a_lower_layer_never_imports_a_higher_one():
    broken = [
        f"{module} imports {full}"
        for module, imported, full in imports()
        if imported in LAYERS and LAYERS[imported] > LAYERS[part_of(module)] and (module, imported) not in KNOWN
    ]
    assert not broken, "\n".join(broken)


def test_the_known_breaks_are_still_there_so_the_list_does_not_keep_what_was_fixed():
    still = {(module, imported) for module, imported, _ in imports() if LAYERS.get(imported, 0) > LAYERS[part_of(module)]}
    assert KNOWN <= {(module, imported) for module, imported in still}, f"fixed, remove from KNOWN: {KNOWN - still}"


def test_only_the_command_line_imports_it_and_nothing_imports_the_start_module():
    users = {module for module, imported, _ in imports() if imported in ("cli", "__main__")}
    assert all(part_of(module) in ("cli", "__main__") for module in users), users


def test_the_native_window_is_imported_by_the_desktop_module_alone():
    users = set()
    for path in ROOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            if any(name.split(".")[0] == "webview" for name in names):
                users.add(path.relative_to(ROOT).as_posix())
    assert users <= {"app/desktop.py"}, users


def test_the_api_and_the_chats_never_reach_into_the_desktop_module():
    users = {module for module, _, full in imports() if full.startswith("app.desktop") and not module.startswith(("cli", "app.desktop"))}
    assert not users, users
