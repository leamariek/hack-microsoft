"""Grammar check for step_site sources (Space Race site VM). Reuses tools/lint_vm.py.

Usage: .venv/bin/python tools/lint_site.py site_sw/powersat_v1.py
Adds site-specific checks: entry point signature step_site(telem, mem), and the
VM builtin/name whitelist (flags calls to names the VM does not provide).
"""
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lint_vm import lint as lint_vm  # noqa: E402

VM_BUILTINS = {"abs", "fabs", "sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "hypot",
               "exp", "log", "log10", "pow", "floor", "ceil", "round", "radians", "degrees", "clamp",
               "min", "max", "sum", "len", "int", "float", "bool", "isnan", "isinf", "range"}
DICT_METHODS = {"get", "keys", "values", "items", "append"}


def lint(path: Path) -> list[str]:
    path = Path(path)
    errs = lint_vm(path, "step_site")
    tree = ast.parse(path.read_text())
    defs = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name == "step_site":
            args = [a.arg for a in n.args.args]
            if len(args) != 2:
                errs.append(f"step_site must take (telem, mem), got {args}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            name = node.func.id
            if name not in VM_BUILTINS and name not in defs:
                errs.append(f"line {node.lineno}: call to '{name}' is not a VM builtin")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            base = node.func.value
            if isinstance(base, ast.Name) and base.id == "math":
                continue
            if node.func.attr not in DICT_METHODS:
                errs.append(f"line {node.lineno}: method '.{node.func.attr}()' may not exist in the VM")
    return errs


if __name__ == "__main__":
    p = Path(sys.argv[1])
    issues = lint(p)
    for msg in issues:
        print("SITE LINT ERROR:", msg)
    if issues:
        sys.exit(1)
    print(f"OK: {p} passes step_site checks")
