"""Print (never send) the JSON bodies to install a site program on an assembly.

  .venv/bin/python -m debris.site_actions --file site_sw/debris_guard.py --name debris_guard_v1 --assembly asm-37471
  .venv/bin/python -m debris.site_actions --file site_sw/debris_guard.py --stand     # $750 kessler_debris body

Prints: 1) upload_site_autonomy action, 2) bind_site_autonomy action (program_id = the edge-* id from
the upload receipt, or the program name), 3) with --stand, the autonomy test-stand request body.
Lints the file first (tools/lint_site.py) and refuses to print if it fails.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from lint_site import lint  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default="site_sw/debris_guard.py")
    ap.add_argument("--name", default="debris_guard_v1")
    ap.add_argument("--assembly", default="<assembly id>")
    ap.add_argument("--stand", action="store_true")
    ap.add_argument("--scenario", default="kessler_debris")
    a = ap.parse_args()
    p = Path(a.file) if Path(a.file).is_absolute() else ROOT / a.file
    errs = lint(p)
    if errs:
        sys.exit("lint failed: " + "; ".join(errs))
    src = p.read_text()
    print("# 1) POST /v1/company/actions  (upload)")
    print(json.dumps({"actions": [{"kind": "upload_site_autonomy", "name": a.name, "source": src}],
                      "idempotency_key": f"upload-{a.name}"}))
    print("# 2) POST /v1/company/actions  (bind; program_id = edge-* from the upload receipt, or the name)")
    print(json.dumps({"actions": [{"kind": "bind_site_autonomy", "assembly_id": a.assembly, "program_id": a.name}],
                      "idempotency_key": f"bind-{a.name}-{a.assembly}"}))
    if a.stand:
        print(f"# 3) POST /v1/company/test-stand/autonomy  ($750 per completed run; compile errors are free)")
        print(json.dumps({"code": src, "scenario": a.scenario, "ticks": 72, "seed": 42}))


if __name__ == "__main__":
    main()
