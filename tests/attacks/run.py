#!/usr/bin/env python3
"""Attack tests: build documents that hide personal data everywhere we know of (outside the
crop box, hidden layers, form fields, JavaScript, thumbnails, tagged-PDF alt text, old
revisions, fonts that don't decode, text drawn as shapes, comb boxes, Word thumbnails,
template paths, embedded workbooks, pivot caches, EXIF thumbnails, multi-page TIFFs,
UTF-16 CSVs, prompt injection ...), redact each one, then try to get the data back with
independent tools: other PDF parsers, raw bytes, every object, OCR of the page with all
boxes and shapes removed, OCR of each embedded image. Exit status 1 if anything leaks.

    python3 tests/attacks/run.py            # all cases (about 20 minutes)
    python3 tests/attacks/run.py a02 c01    # cases whose name starts with these
    python3 tests/attacks/run.py --cases DIR   # your own cases: DIR/<name>/<file> + truth.json

The attack tools live in their own environment (tests/attacks/.venv), made on first run.
Tesseract is used when installed (an OCR engine the redactor doesn't use)."""
import glob, json, os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HERE = os.path.join(ROOT, "tests", "attacks")
WIN = os.name == "nt"


def venv_python(d):
    return os.path.join(d, "Scripts", "python.exe") if WIN else os.path.join(d, "bin", "python")


def main():
    vpy = venv_python(os.path.join(HERE, ".venv"))
    if not os.path.exists(vpy):
        subprocess.run([sys.executable, "-m", "venv", os.path.join(HERE, ".venv")], check=True)
        subprocess.run([vpy, "-m", "pip", "install", "-q", "--upgrade", "pip"], check=True)
        subprocess.run([vpy, "-m", "pip", "install", "-q", "-r", os.path.join(HERE, "requirements.txt")], check=True)
    redactor_py = os.environ.get("REDACT_PYTHON") or venv_python(os.path.join(ROOT, ".venv"))
    args = sys.argv[1:]
    work = tempfile.mkdtemp(prefix="redact-attacks-")
    if "--cases" in args:
        i = args.index("--cases")
        import shutil
        cases = os.path.join(work, "cases")
        shutil.copytree(args[i + 1], cases, ignore=shutil.ignore_patterns("out", "forensic", "*.log", "forensic.json"))
        del args[i:i + 2]
    else:
        cases = os.path.join(work, "cases")
        os.makedirs(cases)
        for gen in ("make_pdf.py", "make_office.py"):
            r = subprocess.run([vpy, "-I", os.path.join(HERE, gen), cases], capture_output=True, text=True)
            if r.returncode:
                print(r.stderr[-2000:]); sys.exit(2)
    env = dict(os.environ, REDACT_HOME=os.path.join(work, "home"), PYTHONPATH=ROOT,
               FORENSIC_VISION_PY=venv_python(os.path.join(ROOT, ".venv")))
    bad = n = 0
    for c in sorted(glob.glob(os.path.join(cases, "*", ""))):
        c = c.rstrip("/\\")
        name = os.path.basename(c)
        if args and not any(name.startswith(p) for p in args):
            continue
        src = next((f for f in sorted(os.listdir(c)) if os.path.isfile(os.path.join(c, f))
                    and not f.endswith((".json", ".log", ".err", ".md"))), None)
        if src is None:
            continue
        out_dir = os.path.join(c, "out")
        with open(os.path.join(c, "redact.log"), "w", encoding="utf-8") as log:
            subprocess.run([redactor_py, "-m", "redactor.cli", "auto", os.path.join(c, src), "--out", out_dir],
                           stdout=log, stderr=subprocess.STDOUT, env=env, cwd=ROOT)
        outs = [f for f in sorted(os.listdir(out_dir)) if not f.endswith(".report.md")] if os.path.isdir(out_dir) else []
        n += 1
        if not outs:
            print(f"FAIL  {name}: no copy written (see {os.path.join(c, 'redact.log')})", flush=True)
            bad = 1
            continue
        r = subprocess.run([vpy, "-I", os.path.join(HERE, "forensic.py"), os.path.join(out_dir, outs[0]),
                            os.path.join(c, "truth.json"), "--workdir", os.path.join(c, "forensic")],
                           capture_output=True, text=True, encoding="utf-8")
        with open(os.path.join(c, "forensic.json"), "w", encoding="utf-8") as f:
            f.write(r.stdout)
        try:
            rep = json.loads(r.stdout)
        except ValueError:
            print(f"FAIL  {name}: the checker failed: {r.stderr.strip()[-300:]}", flush=True)
            bad = 1
            continue
        if rep["leaked_secrets"]:
            where = sorted({l["where"].split(" obj")[0] for l in rep["leaks"]})[:4]
            print(f"LEAK  {name}: {rep['leaked_secrets']} via {where}", flush=True)
            bad = 1
        else:
            print(f"ok    {name}" + (f"  (lost: {rep['lost_keep']})" if rep["lost_keep"] else ""), flush=True)
    print(f"\n{n} case(s); outputs and evidence in {work}")
    print("No leaks." if not bad else "LEAKS FOUND.")
    sys.exit(bad)


if __name__ == "__main__":
    main()
