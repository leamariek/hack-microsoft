import ast, sys
src = open(sys.argv[1]).read()
t = ast.parse(src)
bad = (ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global, ast.Nonlocal, ast.Delete, ast.Assert, ast.Yield, ast.Import, ast.ImportFrom, ast.ListComp, ast.DictComp, ast.GeneratorExp, ast.SetComp)
errs = []
for n in ast.walk(t):
    if isinstance(n, bad): errs.append((n.lineno, type(n).__name__))
    if isinstance(n, ast.AugAssign) and not isinstance(n.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)): errs.append((n.lineno, "augop"))
    if isinstance(n, ast.Compare) and any(isinstance(o, (ast.Is, ast.IsNot)) for o in n.ops): errs.append((n.lineno, "is"))
print(len(src.encode()), "bytes", errs or "OK")
