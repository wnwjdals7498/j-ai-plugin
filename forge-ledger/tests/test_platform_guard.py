from __future__ import annotations

import ast
import tempfile
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KNOWN: dict[tuple[str, str], int] = {
    # P1: 작업 2에서 줄인다.
    ("plugins/forge-ledger/ledger/hubstore.py", "P1"): 1,
    ("plugins/forge-ledger/ledger/hubsync.py", "P1"): 1,
    ("plugins/forge-ledger/ledger/ratelimit.py", "P1"): 1,
    ("plugins/forge-ledger/ledger/worklog.py", "P1"): 1,
    # P2: 작업 3에서 줄인다.
    ("plugins/forge-ledger/ledger/profiles.py", "P2"): 1,
    ("plugins/forge-ledger/ledger/settings.py", "P2"): 1,
    # P3: 작업 9에서 줄인다.
    ("plugins/forge-ledger/hooks/session_start.py", "P3"): 1,
    ("plugins/forge-ledger/ledger/cli.py", "P3"): 1,
    # P4: 작업 2와 3에서 줄인다.
    ("plugins/forge-ledger/ledger/hubstore.py", "P4"): 3,
    ("plugins/forge-ledger/ledger/hubsync.py", "P4"): 2,
    ("plugins/forge-ledger/ledger/profiles.py", "P4"): 1,
    ("plugins/forge-ledger/ledger/ratelimit.py", "P4"): 2,
    ("plugins/forge-ledger/ledger/settings.py", "P4"): 1,
    ("plugins/forge-ledger/ledger/worklog.py", "P4"): 4,
    # P5: 작업 3과 4에서 줄인다.
    ("plugins/forge-ledger/hooks/session_start.py", "P5"): 1,
    ("plugins/forge-ledger/ledger/config.py", "P5"): 1,
    ("plugins/forge-ledger/ledger/history.py", "P5"): 3,
    ("plugins/forge-ledger/ledger/hubstore.py", "P5"): 1,
    ("plugins/forge-ledger/ledger/hubsync.py", "P5"): 1,
    ("plugins/forge-ledger/ledger/migrate_apply.py", "P5"): 1,
    ("plugins/forge-ledger/ledger/ratelimit.py", "P5"): 1,
    ("plugins/forge-ledger/ledger/records.py", "P5"): 1,
    ("plugins/forge-ledger/ledger/worklog.py", "P5"): 1,
    # P6: 작업 8에서 줄인다.
    ("ci/install_smoke.py", "P6"): 1,
    ("plugins/forge-ledger/ledger/cli.py", "P6"): 1,
    ("plugins/forge-ledger/ledger/flows.py", "P6"): 1,
    ("plugins/forge-ledger/ledger/migrate_apply.py", "P6"): 1,
    ("plugins/forge-ledger/ledger/settings.py", "P6"): 1,
    # P7: 작업 2와 11에서 줄인다.
    ("plugins/forge-ledger/ledger/hubstore.py", "P7"): 4,
    ("plugins/forge-ledger/ledger/hubsync.py", "P7"): 4,
    ("plugins/forge-ledger/ledger/ratelimit.py", "P7"): 7,
    ("plugins/forge-ledger/ledger/worklog.py", "P7"): 5,
    # P8: 작업 10에서 줄인다.
    ("plugins/forge-ledger/ledger/hubstore.py", "P8"): 1,
    ("plugins/forge-ledger/ledger/migrate_apply.py", "P8"): 1,
    ("plugins/forge-ledger/ledger/ratelimit.py", "P8"): 1,
    ("plugins/forge-ledger/ledger/worklog.py", "P8"): 1,
    # P9: 작업 7에서 줄인다.
    ("plugins/forge-ledger/commands/dashboard.md", "P9"): 1,
    ("plugins/forge-ledger/commands/decide.md", "P9"): 1,
    ("plugins/forge-ledger/commands/fact.md", "P9"): 1,
    ("plugins/forge-ledger/commands/log.md", "P9"): 1,
    ("plugins/forge-ledger/commands/migrate.md", "P9"): 1,
    ("plugins/forge-ledger/commands/plan.md", "P9"): 2,
    ("plugins/forge-ledger/commands/work.md", "P9"): 1,
    ("plugins/forge-ledger/docs/gitlab.md", "P9"): 4,
    ("plugins/forge-ledger/docs/profiles.md", "P9"): 1,
    ("plugins/forge-ledger/hooks/hooks.json", "P9"): 3,
    ("plugins/forge-ledger/hooks/stop.py", "P9"): 1,
    ("plugins/forge-ledger/skills/ledger-migrate/SKILL.md", "P9"): 4,
    ("plugins/forge-ledger/skills/ledger-plan/SKILL.md", "P9"): 7,
    # T1: 작업 2, 11, 13에서 줄인다.
    ("tests/test_dashboard.py", "T1"): 3,
    ("tests/test_hubstore.py", "T1"): 1,
    ("tests/test_hubsync.py", "T1"): 2,
    ("tests/test_logcli.py", "T1"): 8,
    ("tests/test_migrate_apply_plane.py", "T1"): 2,
    ("tests/test_profiles.py", "T1"): 1,
    ("tests/test_ratelimit.py", "T1"): 7,
    ("tests/test_work.py", "T1"): 3,
    ("tests/test_worklog.py", "T1"): 2,
}
PLATFORM = {
    "oscompat.py",
    "newlines.py",
    "filelock.py",
    "locations.py",
    "stdio.py",
    "proc.py",
    "privacy.py",
    "_windacl.py",
}
FROZEN = {"test_baseline.py", "baseline_clock.py", "test_unmatched_baseline.py"}


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return dotted(node.value) + "." + node.attr
    return ""


def scan_source(source: str, scope: str, *, check_p9: bool = True) -> dict[str, int]:
    tree = ast.parse(source)
    counts: Counter[str] = Counter()

    class Visitor(ast.NodeVisitor):
        guarded = False

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._scope(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._scope(node)

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self._scope(node)

        def _scope(self, node: ast.AST) -> None:
            previous = self.guarded
            decorators = node.decorator_list  # type: ignore[attr-defined]
            for field, value in ast.iter_fields(node):
                if field == "body":
                    continue
                if isinstance(value, ast.AST):
                    self.visit(value)
                elif isinstance(value, list):
                    for child in value:
                        if isinstance(child, ast.AST):
                            self.visit(child)
            self.guarded = previous or any(
                dotted(d) in {"posix_only", "windows_only"}
                or (
                    isinstance(d, ast.Call)
                    and dotted(d.func).endswith("skipIf")
                    and any(
                        isinstance(n, ast.Compare)
                        and ast.unparse(n).replace(" ", "") in {"os.name=='nt'", "'nt'==os.name"}
                        for n in ast.walk(d)
                    )
                )
                for d in decorators
            )
            for statement in node.body:  # type: ignore[attr-defined]
                self.visit(statement)
            self.guarded = previous

        def visit_Import(self, node: ast.Import) -> None:
            names = {"fcntl", "msvcrt", "pwd", "grp", "termios", "resource"}
            if scope == "P":
                counts["P1"] += sum(alias.name.split(".")[0] in names for alias in node.names)
            elif not self.guarded:
                counts["T1"] += sum(alias.name.split(".")[0] == "fcntl" for alias in node.names)
            self.generic_visit(node)

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            if scope == "P":
                if node.module in {"fcntl", "msvcrt", "pwd", "grp", "termios", "resource"}:
                    counts["P1"] += 1
                if node.module == "ledger.oscompat" or (node.module == "oscompat" and node.level == 1):
                    counts["P10"] += sum(alias.name == "IS_NT" for alias in node.names)
            elif not self.guarded and node.module == "fcntl":
                counts["T1"] += 1
            self.generic_visit(node)

        def visit_Name(self, node: ast.Name) -> None:
            if scope == "T" and not self.guarded and node.id == "fcntl":
                counts["T1"] += 1

        def visit_Attribute(self, node: ast.Attribute) -> None:
            name = dotted(node)
            if scope == "P":
                if name in {
                    "os.O_NONBLOCK",
                    "os.mkfifo",
                    "os.getuid",
                    "os.geteuid",
                    "os.getgid",
                    "os.setsid",
                    "os.killpg",
                    "os.fork",
                    "time.tzset",
                }:
                    counts["P2"] += 1
                if name in {"tempfile.mkstemp", "os.chmod"}:
                    counts["P7"] += 1
                if name == "os.replace":
                    counts["P8"] += 1
            elif not self.guarded and name in {
                "os.mkfifo",
                "os.geteuid",
                "time.tzset",
                "select.select",
                "os.chmod",
                "stat.S_IMODE",
            }:
                counts["T1"] += 1
            self.generic_visit(node)

        def visit_Constant(self, node: ast.Constant) -> None:
            if scope == "P" and type(node.value) is int and node.value in {384, 448}:
                counts["P7"] += 1
            if scope == "P" and check_p9 and isinstance(node.value, str):
                counts["P9"] += node.value.count("python3 ")

        def visit_BinOp(self, node: ast.BinOp) -> None:
            if scope == "T" and not self.guarded and isinstance(node.op, ast.BitAnd):
                if (
                    isinstance(node.right, ast.Constant)
                    and node.right.value == 0o777
                    and dotted(node.left).endswith("st_mode")
                ):
                    counts["T1"] += 1
            self.generic_visit(node)

        def visit_List(self, node: ast.List) -> None:
            if scope == "P" and len(node.elts) >= 2 and all(isinstance(n, ast.Constant) for n in node.elts[:2]):
                if [n.value for n in node.elts[:2]] == ["sh", "-c"]:  # type: ignore[attr-defined]
                    counts["P3"] += 1
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            name = dotted(node.func)
            keys = {kw.arg for kw in node.keywords}
            if scope == "P":
                counts["P3"] += len(keys & {"start_new_session", "preexec_fn"})
                if name == "os.open":
                    flags = (
                        node.args[1]
                        if len(node.args) > 1
                        else next((k.value for k in node.keywords if k.arg == "flags"), None)
                    )
                    if flags is None or not any(
                        isinstance(n, ast.Name) and n.id == "BINARY_FLAG" for n in ast.walk(flags)
                    ):
                        counts["P4"] += 1
                if isinstance(node.func, ast.Attribute) and node.func.attr == "write_text":
                    counts["P5"] += 1
                if (
                    name == "open"
                    or name == "os.fdopen"
                    or (isinstance(node.func, ast.Attribute) and node.func.attr == "open" and name != "os.open")
                ):
                    mode_index = (
                        0
                        if isinstance(node.func, ast.Attribute) and node.func.attr == "open" and name != "os.fdopen"
                        else 1
                    )
                    mode = (
                        node.args[mode_index]
                        if len(node.args) > mode_index
                        else next((k.value for k in node.keywords if k.arg == "mode"), None)
                    )
                    if (
                        isinstance(mode, ast.Constant)
                        and isinstance(mode.value, str)
                        and any(c in mode.value for c in "wax")
                        and "b" not in mode.value
                        and "newline" not in keys
                    ):
                        counts["P5"] += 1
                if name in {"subprocess.run", "subprocess.Popen"} and "encoding" not in keys:
                    if any(
                        k.arg == "text" and isinstance(k.value, ast.Constant) and k.value.value is True
                        for k in node.keywords
                    ):
                        counts["P6"] += 1
            elif (
                not self.guarded
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "chmod"
                and name != "os.chmod"
            ):
                counts["T1"] += 1
            self.generic_visit(node)

    Visitor().visit(tree)
    return {key: value for key, value in counts.items() if value}


def scan(root: Path) -> dict[tuple[str, str], int]:
    found: dict[tuple[str, str], int] = {}
    plugin = root / "plugins" / "forge-ledger"
    files = list(plugin.rglob("*.py")) + list((root / "ci").glob("*.py")) + list((root / "tests").rglob("*.py"))
    for path in files:
        rel = path.relative_to(root).as_posix()
        if (
            path.name in FROZEN
            or "baseline" in path.relative_to(root).parts
            or rel in {"tests/test_platform_guard.py", "tests/platform_support.py"}
        ):
            continue
        scope = "T" if path.is_relative_to(root / "tests") else "P"
        result = scan_source(path.read_text(encoding="utf-8"), scope, check_p9=path.is_relative_to(plugin))
        if path.parent == plugin / "ledger" and path.name in PLATFORM:
            result = {k: v for k, v in result.items() if k == "P10"}
        found.update({(rel, k): v for k, v in result.items()})
    for path in list(plugin.rglob("*.md")) + [plugin / "hooks" / "hooks.json"]:
        count = path.read_text(encoding="utf-8").count("python3 ")
        if count:
            found[(path.relative_to(root).as_posix(), "P9")] = count
    return found


class PlatformGuardTests(unittest.TestCase):
    def test_no_new_platform_assumptions(self) -> None:
        self.assertEqual(scan(ROOT), KNOWN)

    def test_scanner_detects_each_rule(self) -> None:
        cases = [
            ("import fcntl\n", "P", {"P1": 1}),
            ("import os\n", "P", {}),
            ("os.mkfifo(p)\n", "P", {"P2": 1}),
            ("os.stat(p)\n", "P", {}),
            ("run(start_new_session=True)\n", "P", {"P3": 1}),
            ("run(check=True)\n", "P", {}),
            ("os.open(p, os.O_RDWR, 0)\n", "P", {"P4": 1}),
            ("os.open(p, os.O_RDWR | BINARY_FLAG, 0)\n", "P", {}),
            ("open(p, 'a', encoding='utf-8')\n", "P", {"P5": 1}),
            ("open(p, 'ab')\n", "P", {}),
            ("subprocess.run(a, text=True)\n", "P", {"P6": 1}),
            ("subprocess.run(a, text=True, encoding='utf-8')\n", "P", {}),
            ("x = 0o600\n", "P", {"P7": 1}),
            ("x = 0o644\n", "P", {}),
            ("os.replace(a, b)\n", "P", {"P8": 1}),
            ("os.rename(a, b)\n", "P", {}),
            ('x = "python3 foo"\n', "P", {"P9": 1}),
            ('x = f"python3 {name}"\n', "P", {"P9": 1}),
            ("# python3 foo\n", "P", {}),
            ("from .oscompat import IS_NT\n", "P", {"P10": 1}),
            ("from ledger import oscompat\n", "P", {}),
            ("os.mkfifo(p)\n", "T", {"T1": 1}),
            ("@posix_only\n@skipIf(os.geteuid() == 0, 'x')\ndef test_x(): pass\n", "T", {"T1": 1}),
            ("@posix_only\ndef test_x(x=os.geteuid()): pass\n", "T", {"T1": 1}),
            ("@posix_only\ndef test_x():\n    os.mkfifo(p)\n", "T", {}),
        ]
        for source, scope, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(scan_source(source, scope), expected)

    def test_ci_python3_is_not_p9(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = root / "plugins" / "forge-ledger"
            (plugin / "hooks").mkdir(parents=True)
            (plugin / "hooks" / "hooks.json").write_text("{}", encoding="utf-8")
            (plugin / "example.py").write_text('x = "python3 command"\n', encoding="utf-8")
            (root / "ci").mkdir()
            (root / "ci" / "example.py").write_text('x = "python3 command"\nimport fcntl\n', encoding="utf-8")
            self.assertEqual(
                scan(root),
                {("plugins/forge-ledger/example.py", "P9"): 1, ("ci/example.py", "P1"): 1},
            )
