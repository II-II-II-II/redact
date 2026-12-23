"""The review checklist on Linux and Windows. Every finding starts ticked; untick what to
keep. No answer before the timeout means "redact all", the same rule as everywhere else.

Linux uses the desktop's own dialog tool when it has one (zenity on GNOME and most others,
kdialog on KDE), then Tk. Windows uses Tk, which ships with Python. The Tk window runs in
its own process (python -m redactor.dialog), so a stuck window can always be killed.

ask() returns ("ok", chosen_items) | ("cancel", None) | ("timeout", None) | ("nogui", why)."""
import html, json, os, shutil, subprocess, sys

from . import plat

TITLE = "Redact"


def ask(items, prompt, timeout):
    if not plat.has_display():
        return "nogui", "no display"
    tried = []
    if plat.LINUX:
        for fn, tool in ((_zenity, "zenity"), (_kdialog, "kdialog")):
            if shutil.which(tool):
                r = fn(items, prompt, timeout)
                if r[0] != "nogui":
                    return r
                tried.append(f"{tool}: {r[1]}")
    r = _tk(items, prompt, timeout)
    if r[0] == "nogui" and tried:
        r = ("nogui", "; ".join(tried + [r[1]]))
    return r


def _zenity(items, prompt, timeout):
    args = ["zenity", "--list", "--checklist", f"--title={TITLE}", f"--text={html.escape(prompt, quote=False)}",
            "--column=Redact", "--column=Found", "--print-column=2", "--separator=\n", f"--timeout={timeout}",
            "--width=760", "--height=560", "--ok-label=Redact selected", "--cancel-label=Cancel"]
    for it in items:
        args += ["TRUE", it]
    try:
        p = plat.run(args, capture_output=True, text=True, timeout=timeout + 30)
    except subprocess.TimeoutExpired:
        return "timeout", None
    except OSError as e:
        return "nogui", str(e)
    if p.returncode == 0:
        return "ok", [ln for ln in p.stdout.splitlines() if ln in items]
    if p.returncode == 5:
        return "timeout", None
    if p.returncode == 1:
        return "cancel", None
    return "nogui", (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[-1][:120]


def _kdialog(items, prompt, timeout):
    args = ["kdialog", "--title", TITLE, "--separate-output", "--checklist", prompt]
    for k, it in enumerate(items):
        args += [str(k), it, "on"]
    try:
        p = plat.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout", None
    except OSError as e:
        return "nogui", str(e)
    if p.returncode == 0:
        return "ok", [items[int(t)] for t in p.stdout.split() if t.isdigit() and int(t) < len(items)]
    if p.returncode == 1:
        return "cancel", None
    return "nogui", (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[-1][:120]


def _tk(items, prompt, timeout):
    req = json.dumps({"items": items, "prompt": prompt, "timeout": timeout})
    py = sys.executable
    if plat.WIN and os.path.basename(py).lower() == "python.exe":
        w = os.path.join(os.path.dirname(py), "pythonw.exe")
        py = w if os.path.exists(w) else py
    try:
        p = plat.run([py, "-m", "redactor.dialog"], input=req, capture_output=True, text=True,
                     timeout=timeout + 30, env=dict(os.environ, PYTHONPATH=_root()), encoding="utf-8")
    except subprocess.TimeoutExpired:
        return "timeout", None
    except OSError as e:
        return "nogui", str(e)
    try:
        out = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return "nogui", (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[-1][:160]
    return out["result"], out.get("chosen") if out["result"] == "ok" else out.get("why")


def _root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _window(items, prompt, timeout):
    """The Tk checklist itself (runs in the child process)."""
    if plat.WIN:
        try:   # sharp text on high-DPI screens
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title(TITLE)
    if plat.LINUX:
        ttk.Style(root).theme_use("clam")      # clear check marks; Windows keeps its native look
    root.attributes("-topmost", True)
    result = {"result": "cancel"}
    left = [timeout]
    frm = ttk.Frame(root, padding=14)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text=prompt, wraplength=640, justify="left").pack(anchor="w", pady=(0, 10))
    box = ttk.Frame(frm)
    box.pack(fill="both", expand=True)
    canvas = tk.Canvas(box, highlightthickness=0, height=min(28 * len(items), 380), width=660,
                       background=ttk.Style(root).lookup("TFrame", "background") or None)
    bar = ttk.Scrollbar(box, orient="vertical", command=canvas.yview)
    inner = ttk.Frame(canvas)
    inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.create_window((0, 0), window=inner, anchor="nw")
    canvas.configure(yscrollcommand=bar.set)
    canvas.pack(side="left", fill="both", expand=True)
    if 28 * len(items) > 380:
        bar.pack(side="right", fill="y")
    canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))
    canvas.bind_all("<Button-4>", lambda e: canvas.yview_scroll(-1, "units"))
    canvas.bind_all("<Button-5>", lambda e: canvas.yview_scroll(1, "units"))
    marks = []
    for it in items:
        v = tk.BooleanVar(value=True)
        ttk.Checkbutton(inner, text=it, variable=v).pack(anchor="w", pady=2)
        marks.append(v)
    clock = ttk.Label(frm, text="")
    clock.pack(anchor="w", pady=(10, 0))
    btns = ttk.Frame(frm)
    btns.pack(fill="x", pady=(10, 0))

    def done(kind):
        result["result"] = kind
        if kind == "ok":
            result["chosen"] = [it for it, v in zip(items, marks) if v.get()]
        root.destroy()

    ttk.Button(btns, text="Redact selected", command=lambda: done("ok")).pack(side="right")
    ttk.Button(btns, text="Cancel", command=lambda: done("cancel")).pack(side="right", padx=8)
    ttk.Button(btns, text="Tick all", command=lambda: [v.set(True) for v in marks]).pack(side="left")
    ttk.Button(btns, text="Untick all", command=lambda: [v.set(False) for v in marks]).pack(side="left", padx=8)
    root.bind("<Return>", lambda e: done("ok"))
    root.bind("<Escape>", lambda e: done("cancel"))
    root.protocol("WM_DELETE_WINDOW", lambda: done("cancel"))

    def tick():
        if left[0] <= 0:
            done("timeout")
            return
        clock.config(text=f"No answer in {left[0] // 60}:{left[0] % 60:02d} = redact everything.")
        left[0] -= 1
        root.after(1000, tick)

    tick()
    root.update_idletasks()
    w, h = root.winfo_reqwidth(), root.winfo_reqheight()
    root.geometry(f"+{max((root.winfo_screenwidth() - w) // 2, 0)}+{max((root.winfo_screenheight() - h) // 3, 0)}")
    root.lift()
    root.focus_force()
    root.after(1500, lambda: root.attributes("-topmost", False))
    root.mainloop()
    return result


def main():
    req = json.loads(sys.stdin.read())
    try:
        out = _window(req["items"], req["prompt"], int(req["timeout"]))
    except Exception as e:      # no Tk, no display: the caller applies the unattended rule
        out = {"result": "nogui", "why": f"{type(e).__name__}: {e}"[:160]}
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
