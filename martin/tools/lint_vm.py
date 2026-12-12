"""Static check against the Space Race Python-subset VM grammar (from the RK4 cookbook, extended).

Usage: python3 tools/lint_vm.py flight_sw/ascent_v1.py step
"""
import ast
import sys
from pathlib import Path

FORBIDDEN_NODES = (ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global, ast.Nonlocal,
                   ast.Delete, ast.Assert, ast.Yield, ast.YieldFrom, ast.AsyncFunctionDef,
                   ast.Await, ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp,
                   ast.Set, ast.Starred, ast.JoinedStr, ast.NamedExpr)
FORBIDDEN_OPS = (ast.Is, ast.IsNot)
FORBIDDEN_AUG = (ast.FloorDiv, ast.Mod, ast.Pow)


def lint(path: Path, entry: str) -> list[str]:
    src = path.read_text()
    errs = []
    size = len(src.encode("utf-8"))
    if size > 24_576:
        errs.append(f"source is {size} B, limit 24,576 B")
    tree = ast.parse(src, filename=str(path))
    if not any(isinstance(n, ast.FunctionDef) and n.name == entry for n in tree.body):
        errs.append(f"missing top-level def {entry}(telem, mem):")
    for node in ast.walk(tree):
        line = getattr(node, "lineno", "?")
        if isinstance(node, FORBIDDEN_NODES):
            errs.append(f"line {line}: {type(node).__name__} is not supported by the VM")
        elif isinstance(node, ast.Compare) and any(isinstance(o, FORBIDDEN_OPS) for o in node.ops):
            errs.append(f"line {line}: use == None / != None instead of is / is not")
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, FORBIDDEN_AUG):
            errs.append(f"line {line}: augmented {type(node.op).__name__} is not supported")
        elif isinstance(node, ast.Import) and any(a.name != "math" for a in node.names):
            errs.append(f"line {line}: only 'import math' is allowed")
        elif isinstance(node, ast.ImportFrom):
            errs.append(f"line {line}: 'from ... import' is not allowed")
    return errs


if __name__ == "__main__":
    p = Path(sys.argv[1])
    issues = lint(p, sys.argv[2] if len(sys.argv) > 2 else "step")
    for msg in issues:
        print("VM LINT ERROR:", msg)
    if issues:
        sys.exit(1)
    print(f"OK: {p} passes Space Race Python-subset VM checks")
