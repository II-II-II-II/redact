#!/usr/bin/env python3
"""One-time setup on macOS, Linux and Windows: the Python environment, the NER model,
llama.cpp, the local LLM, then `redact install` (folders, folder watcher, right-click menu,
the `redact` command). setup.sh and setup.ps1 run this with a suitable Python.

    python3 bootstrap.py                 # asks before the big downloads
    python3 bootstrap.py --yes           # don't ask
    python3 bootstrap.py --no-install    # everything except `redact install`
    python3 bootstrap.py --no-model      # no 37 GB model download (e.g. with REDACT_LLM_URL)
    python3 bootstrap.py --llama cpu     # Linux/Windows: which llama.cpp build to download
                                         #   (cuda, vulkan or cpu; default: what this PC has)

After this the redactor runs offline; this script is the only part that downloads.
Standard library only: it runs before the environment exists."""
import argparse, ctypes, json, os, platform, re, shutil, subprocess, sys, tarfile, tempfile, urllib.request, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
WIN, MAC, LINUX = os.name == "nt", sys.platform == "darwin", sys.platform.startswith("linux")
VENV = os.path.join(HERE, ".venv")
BIN = os.path.join(VENV, "Scripts" if WIN else "bin")
VPY = os.path.join(BIN, "python.exe" if WIN else "python")
VENDOR = os.path.join(HERE, "vendor", "llama.cpp")
EXE = "llama-server.exe" if WIN else "llama-server"
MODEL_REPO = "unsloth/Qwen4-35B-A3B-GGUF"
MODEL_FILES = ["UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
               "UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf", "mmproj-F16.gguf"]
RELEASES = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=20"
YES = False


def say(msg):
    print(f"\n== {msg}", flush=True)


def ask(q):
    if YES:
        return True
    if not sys.stdin or not sys.stdin.isatty():
        return False
    return input(f"{q} [y/N] ").strip().lower().startswith("y")


def run(args, **kw):
    print("   $ " + " ".join(args), flush=True)
    return subprocess.run(args, check=True, **kw)


def config_file():
    if os.environ.get("REDACT_CONFIG"):
        return os.path.expanduser(os.environ["REDACT_CONFIG"])
    base = (os.environ.get("APPDATA") if WIN else os.environ.get("XDG_CONFIG_HOME")) or os.path.expanduser("~/.config")
    return os.path.join(base, "redact", "env")


def settings():
    """The few settings setup cares about, from the environment or the settings file."""
    out = {}
    try:
        for ln in open(config_file(), encoding="utf-8"):
            k, _, v = ln.strip().removeprefix("export ").partition("=")
            if k in ("REDACT_MODEL", "REDACT_LLM_URL", "LLAMA_BIN"):
                out[k] = os.path.expanduser(os.path.expandvars(v.strip().strip("'\"")))
    except OSError:
        pass
    out.update({k: os.environ[k] for k in ("REDACT_MODEL", "REDACT_LLM_URL", "LLAMA_BIN") if os.environ.get(k)})
    return out


def ram_gb():
    try:
        if WIN:
            class MS(ctypes.Structure):
                _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong),
                            ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ae", ctypes.c_ulonglong)]
            m = MS(); m.len = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.total / 2 ** 30
        if MAC:
            return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"])) / 2 ** 30
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30
    except Exception:
        return 0


def checks():
    if sys.version_info < (3, 11):
        sys.exit("need Python 3.11+")
    arch = platform.machine().lower()
    print(f"{platform.system()} {platform.release()} {arch}, Python {platform.python_version()}, {ram_gb():.0f} GB RAM")
    if MAC and arch != "arm64":
        print("warning: not Apple Silicon; the local model will be very slow.")
    if 0 < ram_gb() < 48:
        print(f"warning: {ram_gb():.0f} GB RAM. The default model needs about 36 GB of memory: RAM, plus GPU memory\n"
              "if you have a GPU (llama.cpp splits the model between them).")


def venv():
    say("Python environment (.venv)")
    if not os.path.exists(VPY):
        try:
            run([sys.executable, "-m", "venv", VENV])
        except subprocess.CalledProcessError:
            sys.exit("could not create .venv. On Debian/Ubuntu: sudo apt install python3-venv")
    pip = [VPY, "-m", "pip", "install", "-q", "--disable-pip-version-check"]
    run(pip + ["--upgrade", "pip"])
    if LINUX:
        # The CPU build of torch: the NER model is small, and the CUDA build is about 4 GB more.
        torch = next(ln.split("#")[0].strip() for ln in open(os.path.join(HERE, "requirements.txt")) if ln.startswith("torch"))
        run(pip + ["--index-url", "https://download.pytorch.org/whl/cpu", torch])
    run(pip + ["-r", os.path.join(HERE, "requirements.txt")])
    run(pip + ["-e", HERE, "--no-deps"])        # the redact / redactw commands
    print("ok (" + subprocess.check_output([VPY, "--version"], text=True).strip() + ")")


def ocr_check():
    say("OCR")
    if MAC:
        print("ok (Apple Vision, part of macOS)")
        return
    code = ("from PIL import Image, ImageDraw; import tempfile, os\n"
            "im = Image.new('RGB', (420, 80), 'white'); ImageDraw.Draw(im).text((10, 30), 'Hello 123', fill='black')\n"
            "p = os.path.join(tempfile.mkdtemp(), 't.png'); im.resize((1260, 240)).save(p)\n"
            "from redactor import ocr_rapid; print('ok (RapidOCR):', [l.text for l in ocr_rapid.read(p)])")
    r = subprocess.run([VPY, "-c", code], cwd=HERE, capture_output=True, text=True)
    print(r.stdout.strip() or ("OCR check failed:\n" + r.stderr[-800:]))


def gliner():
    say("NER model (nvidia/gliner-PII, about 2 GB, into the Hugging Face cache)")
    env = dict(os.environ, HF_HUB_DISABLE_TELEMETRY="1", PYTHONWARNINGS="ignore")
    r = subprocess.run([VPY, "-c", 'from gliner import GLiNER; GLiNER.from_pretrained("nvidia/gliner-PII"); print("ok")'],
                       env=env, capture_output=True, text=True)
    print(r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else "failed:\n" + r.stderr[-800:])


# ---- llama.cpp ----

def find_llama(cfg):
    dirs = ([cfg["LLAMA_BIN"]] if cfg.get("LLAMA_BIN") else []) + (["/opt/homebrew/opt/llama.cpp/bin"] if MAC else []) + [VENDOR]
    for d in dirs:
        if os.path.isfile(os.path.join(d, EXE)):
            return os.path.join(d, EXE)
    return shutil.which("llama-server")


def gpu():
    """('cuda', (major, minor)) | ('vulkan', None) | ('cpu', None): what this PC can run."""
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.run(["nvidia-smi"], capture_output=True, text=True, timeout=30).stdout
            m = re.search(r"CUDA Version:\s*(\d+)\.(\d+)", out)
            if m:
                return "cuda", (int(m.group(1)), int(m.group(2)))
        except (OSError, subprocess.SubprocessError):
            pass
    if WIN and os.path.exists(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "vulkan-1.dll")):
        return "vulkan", None
    if LINUX and any(os.path.exists(os.path.join(d, "libvulkan.so.1")) for d in
                     ("/usr/lib", "/usr/lib64", "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu")):
        return "vulkan", None
    return "cpu", None


def pick_assets(release, kind, cuda):
    """The llama.cpp archive for this OS, CPU and GPU (plus the CUDA runtime for CUDA)."""
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    osname = "win" if WIN else "ubuntu"
    names = {a["name"]: a["browser_download_url"] for a in release["assets"]}
    if kind == "cuda":
        builds = []
        for n in names:
            m = re.fullmatch(rf"llama-b\d+-bin-{osname}-cuda-(\d+)\.(\d+)-{arch}\.(zip|tar\.gz)", n)
            if m and int(m.group(1)) == cuda[0]:
                builds.append(((int(m.group(1)), int(m.group(2))), n))
        if builds:
            ver, n = max(builds)
            rt = next((x for x in names if x.startswith("cudart-") and f"-cuda-{ver[0]}.{ver[1]}-{arch}" in x), None)
            return [names[n]] + ([names[rt]] if rt else [])
        kind = "vulkan"
    pat = {"vulkan": rf"llama-b\d+-bin-{osname}-vulkan-{arch}\.(zip|tar\.gz)",
           "cpu": rf"llama-b\d+-bin-{osname}-{'cpu-' if WIN else ''}{arch}\.(zip|tar\.gz)"}[kind]
    n = next((n for n in names if re.fullmatch(pat, n)), None)
    return [names[n]] if n else []


def download(url, dest):
    print(f"   downloading {url.rsplit('/', 1)[-1]}", flush=True)
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "redact-setup"}), timeout=60) as r, open(dest, "wb") as f:
        total, done, step = int(r.headers.get("Content-Length") or 0), 0, 0
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b); done += len(b)
            if total and done * 10 // total > step:
                step = done * 10 // total
                print(f"   {done * 100 // total}%", end="\r", flush=True)
    print()


def unpack(archive, into):
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(into)
    else:
        with tarfile.open(archive) as t:
            t.extractall(into, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))


def install_llama(kind):
    with urllib.request.urlopen(urllib.request.Request(RELEASES, headers={"User-Agent": "redact-setup"}), timeout=60) as r:
        releases = json.load(r)
    cuda = None
    if kind is None:
        kind, cuda = gpu()
    elif kind == "cuda":
        k, cuda = gpu()
        cuda = cuda or (13, 0)
    for rel in releases:
        urls = pick_assets(rel, kind, cuda)
        if urls:
            break
    else:
        sys.exit("no llama.cpp build found for this computer; build it yourself and set LLAMA_BIN (see README.md)")
    print(f"   llama.cpp {rel['tag_name']} ({kind}{f', CUDA {cuda[0]}.{cuda[1]} driver' if cuda else ''})")
    tmp = tempfile.mkdtemp(prefix="redact-llama-")
    try:
        main_dir = None
        for k, url in enumerate(urls):
            arc = os.path.join(tmp, url.rsplit("/", 1)[-1])
            download(url, arc)
            out = os.path.join(tmp, f"x{k}")
            unpack(arc, out)
            if k == 0:
                main_dir = next(d for d, _, fs in os.walk(out) if EXE in fs)
                shutil.rmtree(VENDOR, ignore_errors=True)
                os.makedirs(os.path.dirname(VENDOR), exist_ok=True)
                shutil.move(main_dir, VENDOR)
            else:      # the CUDA runtime goes next to the program
                for d, _, fs in os.walk(out):
                    for f in fs:
                        shutil.move(os.path.join(d, f), os.path.join(VENDOR, f))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    exe = os.path.join(VENDOR, EXE)
    if not WIN:
        os.chmod(exe, 0o755)
    r = subprocess.run([exe, "--version"], capture_output=True, text=True)
    print("ok: " + ((r.stdout + r.stderr).strip().splitlines() or ["(no version)"])[0])


def llama(cfg, kind):
    say("llama.cpp")
    if cfg.get("REDACT_LLM_URL"):
        print(f"skipped: REDACT_LLM_URL is set ({cfg['REDACT_LLM_URL']})")
        return
    found = find_llama(cfg)
    if found and not kind:
        print(f"ok ({found})")
        return
    if MAC:
        if shutil.which("brew") and ask("Install llama.cpp with Homebrew?"):
            run(["brew", "install", "llama.cpp"])
        else:
            print("missing: install it with  brew install llama.cpp")
        return
    what = kind or gpu()[0]
    if ask(f"Download llama.cpp ({what} build) from github.com/ggml-org/llama.cpp into vendor/?"):
        install_llama(kind)
    else:
        print("missing: rerun setup and answer yes, or set LLAMA_BIN to your own llama.cpp build")


def model(cfg, skip):
    say("Local model (Qwen4-35B-A3B UD-Q4_K_XL + vision projector, about 37 GB)")
    path = cfg.get("REDACT_MODEL") or os.path.join(os.path.expanduser("~"), "models", "Qwen4-35B-A3B-GGUF", *MODEL_FILES[0].split("/"))
    if cfg.get("REDACT_LLM_URL"):
        print(f"skipped: REDACT_LLM_URL is set ({cfg['REDACT_LLM_URL']})")
    elif os.path.isfile(path):
        print(f"ok ({path})")
    elif not skip and not cfg.get("REDACT_MODEL") and ask("Download it to ~/models/Qwen4-35B-A3B-GGUF now?"):
        run([os.path.join(BIN, "hf.exe" if WIN else "hf"), "download", MODEL_REPO, *MODEL_FILES,
             "--local-dir", os.path.join(os.path.expanduser("~"), "models", "Qwen4-35B-A3B-GGUF")],
            env=dict(os.environ, HF_HUB_DISABLE_TELEMETRY="1"))
    else:
        print(f"missing: {path}\ndownload it later with the command in README.md, or set REDACT_MODEL / REDACT_LLM_URL")


def main():
    global YES
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--yes", "-y", action="store_true")
    ap.add_argument("--no-install", action="store_true")
    ap.add_argument("--no-model", action="store_true")
    ap.add_argument("--llama", choices=["cuda", "vulkan", "cpu"])
    a = ap.parse_args()
    YES = a.yes
    checks()
    cfg = settings()
    venv()
    ocr_check()
    gliner()
    llama(cfg, a.llama)
    model(cfg, a.no_model)
    if not a.no_install:
        say("redact install")
        run([VPY, "-m", "redactor.cli", "install"], cwd=HERE)
    print("\nDone. Try it: " + ("right-click a document in Finder > Quick Actions > Redact." if MAC else
                               "right-click a document in File Explorer > Redact (Windows 11: Show more options)." if WIN else
                               "put a document in ~/Redact/input, or right-click it in your file manager."))


if __name__ == "__main__":
    main()
