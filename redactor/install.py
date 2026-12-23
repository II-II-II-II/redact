"""Set up ~/Redact and the ways in: the `redact` command, the folder watcher and the
right-click menu. Per platform:

  macOS    a LaunchAgent that runs on every change to input/; a Finder Quick Action
  Linux    see install_linux.py: a systemd user service (or desktop autostart); menus for
           GNOME Files, Dolphin, Nemo and Caja, and "Open With"
  Windows  see install_windows.py: a watcher started at sign-in; a File Explorer menu entry
"""
import json, os, plistlib, shutil, subprocess, sys, uuid

from . import config, plat

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
WRAPPER = os.path.join(HERE, "redact")          # the shell wrapper (macOS, Linux)
LABEL = "local.redact.watch"
AGENT = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
WORKFLOW = os.path.expanduser("~/Library/Services/Redact.workflow")
LINK = os.path.expanduser("~/.local/bin/redact")

MENU = {
    "mac": "Anywhere in Finder: right-click a file > Quick Actions > Redact.",
    "linux": "In the file manager: right-click a file > Scripts > Redact (GNOME Files, Caja), or\n"
             "Redact (Dolphin, Nemo), or Open With > Redact.",
    "win": "In File Explorer: right-click a file > Redact (Windows 11: Show more options first).",
}


def platform_key():
    return "mac" if plat.MAC else "win" if plat.WIN else "linux"


def readme():
    return f"""Redact -- remove personal information from documents, on this computer only.

Drop a file into  input/  -> a checklist pops up (everything selected = redact all;
deselect what to keep; no answer in {config.DIALOG_TIMEOUT // 60} min = redact all). Then:
  output/     the redacted copy (same format) + a report. Safe to share.
  originals/  your original, moved here.
  keys/       which label is which real value. PRIVATE: never share these.

{MENU[platform_key()]} Same thing; the copy lands in output/ and the folder opens.

In a terminal:   redact scan FILE | redact auto FILE | redact restore ANSWER.txt --doc COPY
Chat with the local agent about it: open OpenClaude in this folder.

Labels are consistent: [PERSON_1] is the same person everywhere in a file (and across
files dropped in together), so an AI can still follow who did what. To turn an AI's answer
back into real names: redact restore answer.txt --doc output/<copy>.

Supported: PDF (text or scanned), Word .docx, Excel .xlsx, CSV/TSV, JPG/PNG/HEIC/TIFF.
Code: {HERE}
"""


AGENT_MD = """# Redaction workspace

You help the user remove personal information from documents. The `redact` command does
the work -- do not try to redact by editing files yourself, and never write into keys/ or
copy anything from it.

These instructions are for an agent running on a LOCAL model (for example OpenClaude on
the local Qwen4). If you are a cloud-hosted model, the files here must not reach you:
never run `redact scan`, never read input/, originals/ or keys/. Use `redact review "<path>"`
(the user picks what to keep in a dialog on their screen) or `redact auto "<path>"`, and
read only what lands in output/.

## When the user wants a file redacted

1. `redact scan "<path>"` -- prints numbered findings like `PERSON_1  Jane Doe [3x, page 1]`
   and a findings id. Files to work on are usually in input/ (or a path the user gives).
2. Show the findings grouped by kind (names, SSNs, accounts, addresses...) and ask what to
   KEEP. Everything not kept is removed. Example answers: "keep the names", "remove only SSNs
   and account numbers" (= keep everything else), "redact it all".
3. Run `redact apply "<path>" --findings <id>` adding `--keep LABEL,LABEL` and/or
   `--keep-category PERSON,ADDRESS` for what they keep.
4. Tell them where the copy and the report are (printed by apply) and any CHECK warnings.

If they say "redact everything" or "just do it": `redact auto "<path>"`.
To turn text with labels back into real values: `redact restore <file> --doc <redacted copy>`.

Categories: PERSON SSN TAX_ID ACCOUNT CARD ROUTING ADDRESS PHONE EMAIL DOB ID_NUMBER
MEDICAL_ID HEALTH ORG IP URL VEHICLE OTHER SIGNATURE PHOTO.
Folders: input/ (drop zone), output/ (safe copies), originals/, keys/ (private).
"""


def _common():
    """The folders and the files every platform gets."""
    config.ensure_dirs()
    for d in (config.INPUT, config.ORIGINALS):
        os.chmod(d, 0o700)
    with open(os.path.join(config.HOME, "README.txt"), "w", encoding="utf-8") as f:
        f.write(readme())
    with open(os.path.join(config.HOME, "CLAUDE.md"), "w", encoding="utf-8") as f:
        f.write(AGENT_MD)
    os.makedirs(os.path.join(config.HOME, ".openclaude"), exist_ok=True)
    with open(os.path.join(config.HOME, ".openclaude", "settings.json"), "w", encoding="utf-8") as f:
        json.dump({"permissions": {"allow": ["Bash(redact scan:*)", "Bash(redact apply:*)", "Bash(redact auto:*)",
                                             "Bash(redact restore:*)", "Bash(ls:*)"],
                                   "deny": ["Read(./keys/**)", "Edit(./keys/**)", "Write(./keys/**)"]}}, f, indent=2)


def link_command():
    """~/.local/bin/redact -> the shell wrapper (macOS, Linux)."""
    os.makedirs(os.path.dirname(LINK), exist_ok=True)
    if os.path.islink(LINK) or os.path.exists(LINK):
        os.remove(LINK)
    os.symlink(WRAPPER, LINK)


def install():
    _common()
    if plat.WIN:
        from . import install_windows
        install_windows.install()
    elif plat.MAC:
        _install_mac()
    else:
        from . import install_linux
        install_linux.install()


def uninstall():
    if plat.WIN:
        from . import install_windows
        install_windows.uninstall()
    elif plat.MAC:
        _uninstall_mac()
    else:
        from . import install_linux
        install_linux.uninstall()
    print(f"Your files in {config.HOME} are untouched.")


# ---------------- macOS ----------------

def _workflow():
    cmd = f'"{WRAPPER}" review "$@" >> "{config.LOGS}/quick-action.log" 2>&1'
    action = {
        "AMAccepts": {"Container": "List", "Optional": True, "Types": ["com.apple.cocoa.string"]},
        "AMActionVersion": "2.0.3", "AMApplication": ["Automator"],
        "AMParameterProperties": {k: {} for k in ("COMMAND_STRING", "CheckedForUserDefaultShell", "inputMethod", "shell", "source")},
        "AMProvides": {"Container": "List", "Types": ["com.apple.cocoa.string"]},
        "ActionBundlePath": "/System/Library/Automator/Run Shell Script.action",
        "ActionName": "Run Shell Script",
        "ActionParameters": {"COMMAND_STRING": cmd, "CheckedForUserDefaultShell": True, "inputMethod": 1,
                             "shell": "/bin/bash", "source": ""},
        "BundleIdentifier": "com.apple.RunShellScript", "CFBundleVersion": "2.0.3",
        "CanShowSelectedItemsWhenRun": False, "CanShowWhenRun": True, "Category": ["AMCategoryUtilities"],
        "Class Name": "RunShellScriptAction", "InputUUID": str(uuid.uuid4()).upper(),
        "Keywords": ["Shell", "Script", "Command", "Run", "Unix"], "OutputUUID": str(uuid.uuid4()).upper(),
        "UUID": str(uuid.uuid4()).upper(), "UnlocalizedApplications": ["Automator"],
        "arguments": {str(i): {"default value": dv, "name": n, "required": "0", "type": "0", "uuid": str(i)}
                      for i, (n, dv) in enumerate([("inputMethod", 0), ("CheckedForUserDefaultShell", True),
                                                   ("source", ""), ("COMMAND_STRING", ""), ("shell", "/bin/sh")])},
        "isViewVisible": 1, "location": "309.000000:253.000000", "nibPath": "/System/Library/Automator/Run Shell Script.action/Contents/Resources/Base.lproj/main.nib",
    }
    wflow = {"AMApplicationBuild": "523", "AMApplicationVersion": "2.10", "AMDocumentVersion": "2",
             "actions": [{"action": action}], "connectors": {},
             "workflowMetaData": {"applicationBundleIDsByPath": {}, "applicationPaths": [],
                                  "inputTypeIdentifier": "com.apple.Automator.fileSystemObject",
                                  "outputTypeIdentifier": "com.apple.Automator.nothing", "presentationMode": 15,
                                  "processesInput": False, "serviceApplicationBundleID": "com.apple.finder",
                                  "serviceApplicationPath": "/System/Library/CoreServices/Finder.app",
                                  "serviceInputTypeIdentifier": "com.apple.Automator.fileSystemObject",
                                  "serviceOutputTypeIdentifier": "com.apple.Automator.nothing",
                                  "serviceProcessesInput": False, "systemImageName": "NSActionTemplate",
                                  "useAutomaticInputType": False, "workflowTypeIdentifier": "com.apple.Automator.servicesMenu"}}
    info = {"NSServices": [{"NSBackgroundColorName": "background", "NSIconName": "NSActionTemplate",
                            "NSMenuItem": {"default": "Redact"}, "NSMessage": "runWorkflowAsService",
                            "NSRequiredContext": {"NSApplicationIdentifier": "com.apple.finder"},
                            "NSSendFileTypes": ["public.item"]}]}
    shutil.rmtree(WORKFLOW, ignore_errors=True)
    os.makedirs(os.path.join(WORKFLOW, "Contents"))
    with open(os.path.join(WORKFLOW, "Contents", "document.wflow"), "wb") as f:
        plistlib.dump(wflow, f)
    with open(os.path.join(WORKFLOW, "Contents", "Info.plist"), "wb") as f:
        plistlib.dump(info, f)


def _install_mac():
    home = os.path.expanduser("~")
    for d in ("Documents", "Desktop", "Downloads", "Library/Mobile Documents"):
        if (HERE + "/").startswith(os.path.join(home, d) + "/"):
            print(f"warning: the code is in ~/{d}, which macOS hides from background agents, so the\n"
                  f"folder watcher will fail. Move the checkout (e.g. to ~/.local/share/redact) and run\n"
                  f"install again.")
    link_command()
    plist = {"Label": LABEL, "ProgramArguments": [WRAPPER, "watch"], "WatchPaths": [config.INPUT],
             "RunAtLoad": True, "ProcessType": "Interactive",
             "AbandonProcessGroup": True,   # a model server the watcher starts must outlive it
             "StandardOutPath": os.path.join(config.LOGS, "watch.log"),
             "StandardErrorPath": os.path.join(config.LOGS, "watch.log"),
             "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                                      "REDACT_HOME": config.HOME,
                                      "REDACT_DIALOG_TIMEOUT": str(config.DIALOG_TIMEOUT)}}
    os.makedirs(os.path.dirname(AGENT), exist_ok=True)
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
    with open(AGENT, "wb") as f:
        plistlib.dump(plist, f)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", AGENT], capture_output=True, text=True)
    if r.returncode != 0:
        print("folder watcher failed to load:", r.stderr.strip())
    _workflow()
    subprocess.run(["/System/Library/CoreServices/pbs", "-update"], capture_output=True)
    print(f"Installed.\n  drop zone:     {config.INPUT}\n  redacted:      {config.OUTPUT}\n"
          f"  command:       {LINK}\n  folder watch:  {AGENT}\n  Finder:        right-click > Quick Actions > Redact ({WORKFLOW})")


def _uninstall_mac():
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    for p in (AGENT, LINK):
        if os.path.lexists(p):
            os.remove(p)
    shutil.rmtree(WORKFLOW, ignore_errors=True)
    subprocess.run(["/System/Library/CoreServices/pbs", "-update"], capture_output=True)
    print("Removed the folder watcher, Quick Action and command.")
