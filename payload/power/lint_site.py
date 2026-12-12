"""Check a flight program against the VM subset in flight-vm.md. Usage: python3 lint_vm.py file.py"""
import ast, sys
BAD = (ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global, ast.Nonlocal, ast.Delete, ast.Assert, ast.Yield, ast.YieldFrom,
       ast.Import, ast.ImportFrom, ast.AsyncFunctionDef, ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp, ast.JoinedStr, ast.Starred)
OKB = set("abs fabs sqrt sin cos tan asin acos atan atan2 hypot exp log log10 pow floor ceil round radians degrees clamp min max sum len int float bool isnan isinf range math".split())
def lint(path):
    src = open(path).read()
    errs = []
    if len(src.encode()) > 24576: errs.append("source too large")
    tree = ast.parse(src)
    defined = set()
    for n in ast.walk(tree):
        if isinstance(n, BAD): errs.append("line %d: unsupported %s" % (n.lineno, type(n).__name__))
        if isinstance(n, ast.AugAssign) and isinstance(n.op, (ast.FloorDiv, ast.Mod, ast.Pow)): errs.append("line %d: bad augassign" % n.lineno)
        if isinstance(n, ast.Compare) and any(isinstance(o, (ast.Is, ast.IsNot)) for o in n.ops): errs.append("line %d: is" % n.lineno)
        if isinstance(n, ast.FunctionDef): defined.add(n.name)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store): defined.add(n.id)
        if isinstance(n, ast.arg): defined.add(n.arg)
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in defined and n.id not in OKB and n.id not in ("True","False","None"):
            errs.append("line %d: unknown name %s" % (n.lineno, n.id))
    if "step_site" not in defined: errs.append("no step()")
    return errs
if __name__ == "__main__":
    e = lint(sys.argv[1]); print("OK" if not e else "\n".join(e)); sys.exit(1 if e else 0)
