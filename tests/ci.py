#!/usr/bin/env python3
"""Platform checks for CI and new machines: everything except the big model.

A stand-in model server (fake_llm.py) answers every request with an empty reply, so these
check the plumbing on this OS, not detection quality (tests/run.sh and tests/attacks/ do
that, with the real model):

  formats   every corpus file is read, redacted and written in its own format, and the
            values the patterns find (SSNs, cards, emails, phones) are gone from the copy
  dialog    the checklist gives up after its timeout, which means "redact everything"
  queue     three `review --queue` processes started together finish all three files
  watcher   a file dropped into input/ is redacted by `watch --forever`; the original moves
  install   (--install; for throwaway machines) redact install, the watcher it starts, and
            redact uninstall
  server    (--server MODEL.gguf) redact server start, one chat request, redact server stop,
            with a small real model

    python tests/ci.py [--install] [--server MODEL.gguf]
Exit status 1 if any check fails."""
import json, os, re, subprocess, sys, tempfile, time, urllib.request, zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
TMP = tempfile.mkdtemp(prefix="redact-ci-")
HOME = os.path.join(TMP, "home")
os.environ.update(REDACT_HOME=HOME, REDACT_DIALOG_TIMEOUT="4", PYTHONPATH=ROOT, HF_HUB_OFFLINE="1",
                  TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false")
import fake_llm   # noqa: E402

os.environ["REDACT_LLM_URL"] = fake_llm.start()
REDACT = [sys.executable, "-m", "redactor.cli"]
HARD = re.compile(r"^\d{3}-\d{2}-\d{4}$|@|^\(\d{3}\) \d{3}-\d{4}$|^\d{4} \d{4} \d{4} \d{4}$")
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""), flush=True)


def redact(*args, **kw):
    return subprocess.run(REDACT + list(args), capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)


def text_of(path):
    """The copy as an outsider reads it: text, XML parts, OCR of pages and pictures."""
    from redactor import ocr
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        import pymupdf
        d = pymupdf.open(path)
        t = "\n".join(p.get_text() for p in d)
        for i, p in enumerate(d):
            png = os.path.join(TMP, f"ci-page{i}.png")
            p.get_pixmap(dpi=200).save(png)
            t += "\n" + "\n".join(ln.text for ln in ocr.read(png))
        return t
    if ext in (".docx", ".xlsx"):
        with zipfile.ZipFile(path) as z:
            return "\n".join(re.sub(r"<[^>]+>", " ", z.read(n).decode("utf-8", "replace")) for n in z.namelist() if n.endswith(".xml"))
    if ext in (".csv", ".tsv"):
        return open(path, encoding="utf-8", errors="replace").read()
    return "\n".join(ln.text for ln in ocr.read(path))


def present(v, text):
    if re.search(r"\d", v) and len(re.sub(r"\D", "", v)) >= 7 and "@" not in v:
        return re.sub(r"\D", "", v) in re.sub(r"\D", "", text)
    return v.lower() in text.lower()


def newest(folder, before):
    new = [f for f in os.listdir(folder) if f not in before and not f.endswith(".report.md")] if os.path.isdir(folder) else []
    return os.path.join(folder, sorted(new)[-1]) if new else None


def opens(path):
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".pdf":
            import pymupdf
            return pymupdf.open(path).page_count > 0
        if ext == ".docx":
            import docx
            docx.Document(path)
        elif ext == ".xlsx":
            import openpyxl
            openpyxl.load_workbook(path)
        elif ext in (".jpg", ".jpeg", ".png"):
            from PIL import Image
            Image.open(path).verify()
        return True
    except Exception as e:
        print(f"      cannot open {os.path.basename(path)}: {e}")
        return False


def formats(corpus, truth):
    out = os.path.join(TMP, "formats")
    os.makedirs(out, exist_ok=True)
    for f in truth:
        before = set(os.listdir(out))
        t0 = time.time()
        r = redact("auto", os.path.join(corpus, f), "--out", out)
        copy = newest(out, before)
        if r.returncode not in (0, 3) or not copy:
            check(f"formats: {f}", False, f"exit {r.returncode}: {(r.stdout + r.stderr).strip()[-400:]}")
            continue
        leaks = [v for v in truth[f]["pii"] if HARD.search(v) and present(v, text_of(copy))]
        check(f"formats: {f} -> {os.path.basename(copy)}", not leaks and opens(copy),
              f"{time.time() - t0:.0f}s" + (f", still there: {leaks}" if leaks else ""))


def dialog():
    from redactor import ui
    from redactor.model import Entity
    ents = [Entity(f"PERSON_{i}", "PERSON", [f"Test Person {i}"], 1) for i in range(1, 4)]
    t0 = time.time()
    keep = ui.review("ci-test.pdf", ents, timeout=4)
    check("dialog: no answer means redact everything", keep == set(), f"{time.time() - t0:.0f}s, keep={keep}")


def queue(corpus):
    """Three processes at once, as File Explorer starts them for three selected files."""
    out = os.path.join(HOME, "output")
    before = set(os.listdir(out)) if os.path.isdir(out) else set()
    names = ["bank_statement.pdf", "letter.docx", "customers.csv"]
    procs = [subprocess.Popen(REDACT + ["review", "--queue", os.path.join(corpus, n)], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) for n in names]
    for p in procs:
        p.wait(timeout=900)
    made = [f for f in os.listdir(out) if f not in before and not f.endswith(".report.md")]
    check("queue: three review --queue processes, three copies", len(made) == 3, ", ".join(sorted(made)))


def watcher(corpus, start=True):
    import shutil
    inbox, out, orig = (os.path.join(HOME, d) for d in ("input", "output", "originals"))
    os.makedirs(inbox, exist_ok=True)
    proc = subprocess.Popen(REDACT + ["watch", "--forever", "--no-dialog"]) if start else None
    try:
        before = set(os.listdir(out)) if os.path.isdir(out) else set()
        shutil.copy(os.path.join(corpus, "w2_2025.pdf"), os.path.join(inbox, "ci-drop.pdf"))
        t0 = time.time()
        while time.time() - t0 < 600 and os.path.exists(os.path.join(inbox, "ci-drop.pdf")):
            time.sleep(2)
        time.sleep(1)
        made = [f for f in os.listdir(out) if f not in before and f.startswith("ci-drop") and not f.endswith(".report.md")] if os.path.isdir(out) else []
        moved = os.path.exists(os.path.join(orig, "ci-drop.pdf"))
        failed = os.path.exists(os.path.join(orig, "failed", "ci-drop.pdf"))
        log = os.path.join(HOME, "logs", "errors.log")
        check(f"watcher: dropped file redacted ({'started here' if start else 'the installed one'})", bool(made) and moved,
              f"{time.time() - t0:.0f}s, copy={made}, original moved={moved}" + (", FAILED: " + open(log, encoding="utf-8").read()[-300:] if failed and os.path.exists(log) else ""))
    finally:
        if proc:
            proc.terminate()
            proc.wait(timeout=30)


def install(corpus):
    # A watcher started at login (systemd, launchd) doesn't inherit this environment; it
    # reads the settings file, so the stand-in model's address goes there.
    from redactor import plat
    conf = plat.config_file()
    saved = open(conf, encoding="utf-8").read() if os.path.exists(conf) else None
    os.makedirs(os.path.dirname(conf), exist_ok=True)
    with open(conf, "a", encoding="utf-8") as f:
        f.write(f"\nREDACT_LLM_URL={os.environ['REDACT_LLM_URL']}\n")
    try:
        _install(corpus)
    finally:
        if saved is None:
            os.remove(conf)
        else:
            with open(conf, "w", encoding="utf-8") as f:
                f.write(saved)


def _install(corpus):
    r = redact("install")
    print("      " + r.stdout.strip().replace("\n", "\n      "))
    check("install: runs", r.returncode == 0, r.stderr.strip()[-400:])
    if os.name == "nt":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\SystemFileAssociations\.pdf\shell\Redact\command") as k:
            cmd = winreg.QueryValue(k, None)
        check("install: File Explorer menu entry", "review" in cmd and "--queue" in cmd, cmd)
        exe = os.path.join(os.path.expanduser("~"), ".local", "bin", "redact.exe")
        r2 = subprocess.run([exe, "server", "status"], capture_output=True, text=True)
        check("install: redact.exe on the command path works", r2.returncode in (0, 3) and r2.stdout.strip() in ("down", "up on 127.0.0.1:8899"),
              (r2.stdout + r2.stderr).strip()[-200:])
    elif sys.platform.startswith("linux"):
        from redactor import install_linux as L
        check("install: Open With entry", os.path.exists(L.APP_ENTRY), L.APP_ENTRY)
        r2 = subprocess.run([os.path.expanduser("~/.local/bin/redact"), "server", "status"], capture_output=True, text=True)
        check("install: ~/.local/bin/redact works", r2.returncode in (0, 3) and r2.stdout.strip() in ("down", "up on 127.0.0.1:8899"),
              (r2.stdout + r2.stderr).strip()[-200:])
    watcher(corpus, start=False)
    r = redact("uninstall")
    check("uninstall: runs", r.returncode == 0, (r.stdout + r.stderr).strip()[-300:])
    if os.name == "nt":
        import winreg
        try:
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\SystemFileAssociations\.pdf\shell\Redact")
            gone = False
        except FileNotFoundError:
            gone = True
        check("uninstall: menu entry removed", gone)
    time.sleep(3)
    import psutil
    left = [p.info["cmdline"] for p in psutil.process_iter(["cmdline"]) if p.info["cmdline"] and "--forever" in p.info["cmdline"]]
    check("uninstall: watcher stopped", not left, str(left)[:200])


def server(model):
    env = {k: v for k, v in os.environ.items() if k != "REDACT_LLM_URL"}
    env.update(REDACT_MODEL=model, REDACT_MMPROJ="", REDACT_PORT="18899", REDACT_CTX="4096")
    t0 = time.time()
    r = subprocess.run(REDACT + ["server", "start"], capture_output=True, text=True, env=env, timeout=600)
    check("server: start", r.returncode == 0, f"{time.time() - t0:.0f}s {(r.stdout + r.stderr).strip()[-600:]}")
    if r.returncode == 0:
        body = {"messages": [{"role": "user", "content": "Name one color."}], "max_tokens": 40, "temperature": 0,
                "response_format": {"type": "json_schema", "json_schema": {"name": "out", "schema": {
                    "type": "object", "properties": {"color": {"type": "string"}}, "required": ["color"]}}}}
        req = urllib.request.Request("http://127.0.0.1:18899/v1/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                content = json.load(resp)["choices"][0]["message"]["content"]
            check("server: answers with JSON", "color" in json.loads(content), content[:80])
        except Exception as e:
            check("server: answers with JSON", False, str(e))
    r = subprocess.run(REDACT + ["server", "stop"], capture_output=True, text=True, env=env, timeout=120)
    r2 = subprocess.run(REDACT + ["server", "status"], capture_output=True, text=True, env=env, timeout=60)
    check("server: stop", r2.returncode == 3, (r.stderr + r2.stdout).strip())


def main():
    corpus = os.path.join(TMP, "corpus")
    subprocess.run([sys.executable, os.path.join(ROOT, "tests", "make_corpus.py"), corpus], check=True, capture_output=True)
    with open(os.path.join(corpus, "truth.json"), encoding="utf-8") as f:
        truth = json.load(f)
    from redactor import ocr
    print(f"OCR engine: {ocr.engine()}; work in {TMP}", flush=True)
    formats(corpus, truth)
    dialog()
    queue(corpus)
    if "--install" in sys.argv:
        install(corpus)
    else:
        watcher(corpus)
    if "--server" in sys.argv:
        server(sys.argv[sys.argv.index("--server") + 1])
    print(f"\n{sum(results)} of {len(results)} checks passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
