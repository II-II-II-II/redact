# redact

Remove personal information from documents **on your own computer** (macOS, Linux or
Windows), and get back a copy in the same format that is safe to hand to a cloud AI, a
colleague or a vendor. Nothing leaves the machine: the models run locally and the tool
makes no network calls.

```
Employee's name: Margaret A. Thornbury         ->   Employee's name: [PERSON_1]
SSN: 531-74-2286                               ->   SSN: [SSN_1]
Account 4820193377, joint with Delroy Okafor   ->   Account [ACCOUNT_1], joint with [PERSON_2]
Dear Margaret,                                 ->   Dear [PERSON_1],
```

- **Same format out.** PDF (text or scanned), Word `.docx`, Excel `.xlsx`, CSV/TSV, and
  JPG/PNG/HEIC/TIFF in; the same type out, with the layout kept.
- **Real removal.** Redacted text is deleted from the file, not hidden under a black box, and
  picture pixels under a box are overwritten. Hidden data goes too: form fields and their
  stored values, tracked deletions, comments, document properties, thumbnails, PDF
  metadata, attachments, JavaScript and tagged-PDF alt text, anything outside the visible
  page, Word/Excel template paths, embedded workbooks, pivot caches, photo EXIF/GPS. An
  attack test suite tries to get the data back with independent tools (see Tests).
- **Consistent labels.** `[PERSON_1]` is the same person everywhere in a file, and across
  files processed together, so whoever reads the copy can still follow who paid whom.
- **You choose.** A checklist shows everything found; untick what to keep (say, names but
  not SSNs). If nobody answers, everything is redacted.
- **Reversible, locally.** A private key file maps labels to real values, so you can put
  the real names back into an AI's answer on your computer.

## How it finds things

Three detectors, then a second look:

| Stage | Code | What it does |
|---|---|---|
| Read | `extract.py`, `ocr.py` | PDF text layer plus OCR of every rendered page (Apple Vision on macOS, [RapidOCR](https://github.com/RapidAI/RapidOCR) on Linux and Windows, with character-level boxes), so scans, text drawn as shapes and fonts that don't decode are read too; hidden layers, text outside the crop box, form fields, annotations, bookmarks; Word/Excel XML including headers, footers, comments, tracked deletions, properties, glossary, charts, pivot caches, link targets, document variables, embedded workbooks and pictures; CSV in any encoding Excel writes |
| Find | `patterns.py` | Checksum- and context-validated SSN (also in comb boxes), EIN/ITIN, card numbers (Luhn), routing numbers (ABA), IBAN, account numbers, crypto wallet addresses (Bitcoin and Ethereum, checksums verified), VINs (check digit), phones, emails, dates of birth, IPs, MRNs, licenses |
| Find | `ner.py` | [GLiNER-PII](https://huggingface.co/nvidia/gliner-PII) for names and addresses, as a safety net |
| Find | `llm.py`, `detect.py` | A local LLM ([Qwen4-35B-A3B](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF)) reads the text with the candidates, rejects false hits, finds what the rules can't (a lone first name, a child's school, a diagnosis), groups every spelling of a name under one person, classifies table columns, and uses vision to find signatures and photos |
| Write | `apply.py` | PyMuPDF redaction (text deleted, image pixels blanked, glyphs drawn as shapes removed, content outside the visible page cut away), then the PDF's other parts are stripped and every string left in it is checked; XML-level edits in Word/Excel that work across formatting runs, embedded files included; pixel boxes on images |
| Check | `verify.py` | Re-reads the output the way an outsider would (every page re-OCR'd, every PDF object and Office part searched): any removed value still present, new pattern hits, the LLM asked "is anything personal left?", hidden data. Anything found is redacted and the file rewritten (at most 2 rounds). The copy is built in a private folder and only moved to `output/` when finished |

Matching is by value, not position: every spelling of every entity is replaced everywhere,
and each person also covers the parts of their name, so a lone surname is caught. That
includes a surname in the file name.

## Requirements

| | macOS | Linux | Windows |
|---|---|---|---|
| Computer | Apple Silicon | x86-64 or ARM64 (Ubuntu 22.04+ or similar) | Windows 10 or 11, x64 |
| Memory | 64 GB recommended | RAM plus GPU memory of 48 GB or more | as Linux |
| OCR | Apple Vision, built in | RapidOCR, installed by setup | RapidOCR, installed by setup |
| llama.cpp | Homebrew | downloaded by setup | downloaded by setup |
| Python | 3.11+ | 3.11+ with venv (`sudo apt install python3-venv`) | 3.11+ ([python.org](https://www.python.org) or `winget install Python.Python.3.13`) |

The default model takes about 36 GB of memory while loaded and 35 GB of disk. On Linux and
Windows llama.cpp puts as much of it on the GPU as fits and keeps the rest in RAM, so RAM
and GPU memory together need about 40 GB free (say, 32 GB of RAM and a 12 GB graphics
card). Setup picks the llama.cpp build for the GPU: CUDA for NVIDIA, Vulkan for AMD and
Intel, otherwise the CPU build, which is slow. The full model has not yet been run on a
Linux or Windows PC; see Tests for what has.

## Install

macOS and Linux:
```bash
git clone https://github.com/II-II-II-II/redact.git ~/.local/share/redact
cd ~/.local/share/redact
./setup.sh
```

Windows (PowerShell):
```powershell
git clone https://github.com/II-II-II-II/redact.git $HOME\.local\share\redact
cd $HOME\.local\share\redact
powershell -ExecutionPolicy Bypass -File setup.ps1
```

Setup (`bootstrap.py`, which both scripts run) does six things:
1. Creates `.venv` and installs the Python packages (on Linux, the CPU build of PyTorch:
   the NER model is small).
2. Downloads GLiNER-PII (about 2 GB).
3. Gets llama.cpp: `brew install llama.cpp` on macOS; elsewhere the build for your GPU from
   [its releases](https://github.com/ggml-org/llama.cpp/releases), into `vendor/`. To use
   your own build, set `LLAMA_BIN`.
4. Offers to download the model (about 35 GB). Below is the manual command.
5. Runs `redact install`, which creates `~/Redact`, the folder watcher, the right-click
   menu entry and the `redact` command (see Use).
6. Uninstalls with `redact uninstall`; your files are kept.

`--yes` skips the questions, `--no-model` skips the model, and `--llama cuda|vulkan|cpu`
picks the llama.cpp build. `python3 bootstrap.py --help` lists the options.

On macOS, keep the checkout **out of** `~/Documents`, `~/Desktop` and `~/Downloads`. macOS
blocks background agents from reading those folders, so the folder watcher would fail there.

To download the model manually (Windows: `.venv\Scripts\hf.exe`, and `$HOME\models\...`):
```bash
.venv/bin/hf download unsloth/Qwen4-35B-A3B-GGUF \
  UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf \
  UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf \
  mmproj-F16.gguf --local-dir ~/models/Qwen4-35B-A3B-GGUF
```

The model server starts by itself when needed and stays up for the next document.
`redact server status` shows it, and `redact server stop` stops it.

## Use

| Where | What you do | What happens |
|---|---|---|
| **Finder** (macOS) | Right-click a file > Quick Actions > **Redact** | Checklist, then the copy appears in `~/Redact/output/` and Finder shows it |
| **File Explorer** (Windows) | Right-click a file > **Redact** (Windows 11: Show more options > **Redact**) | The same; Explorer shows the copy |
| **File manager** (Linux) | GNOME Files and Caja: right-click > Scripts > **Redact**. Dolphin and Nemo: right-click > **Redact**. Any: Open With > **Redact** | The same; the file manager shows the copy |
| **Drop folder** | Put files in `~/Redact/input/` | Same checklist. The original moves to `~/Redact/originals/` (copy the file in to keep it where it was) |
| **Terminal** | `redact review FILE...` or `redact auto FILE...` | `auto` redacts everything without asking and prints labels only |
| **AI agents** | Install the skill in `skills/redact-docs/` | The agent redacts a file before reading it, and only ever reads the copy |
| **Local chat agent** | Open an agent that runs on the local model (e.g. OpenClaude) in `~/Redact` | `~/Redact/CLAUDE.md` teaches it to scan, show what it found, and ask what to keep |

The checklist starts with everything selected. Untick (on macOS, Cmd-click) what you want
to keep, then click **Redact selected**. No answer in 2 minutes means redact everything; so
does no screen. Cancel makes no copy; from the drop folder, the original then moves to
`~/Redact/originals/skipped/`. On Linux the checklist is zenity or kdialog when the desktop
has one, else a Tk window; on Windows it is a Tk window.

`~/Redact` is `%USERPROFILE%\Redact` on Windows.

Each run writes three files:
- `~/Redact/output/<name>.redacted.<ext>`: the copy. Safe to share.
- `~/Redact/output/<name>.redacted.report.md`: what was removed, by label and count, and how
  the check went. It holds no values.
- `~/Redact/keys/<name>.<time>.key.json` (private to you): label to real value. **Never share it.**

Turn labeled text (an AI's answer, say) back into real values:
```bash
redact restore answer.md --doc ~/Redact/output/statement.redacted.pdf -o answer.restored.md
```

All commands:
```
redact scan FILE                       find personal info, print it, save the findings
redact apply FILE --findings ID [--keep PERSON_2,ADDRESS_1] [--keep-category ADDRESS]
redact auto FILE... [--show-values]    redact everything; prints labels only
redact review FILE...                  checklist dialog, then redact
redact restore FILE|- (--doc COPY | --key KEY) [-o OUT]
redact watch [--forever]               the folder watcher (one pass, or keep watching)
redact server start|stop|status        the local model server
redact install | uninstall
```

### With Claude Code and other cloud agents

`skills/redact-docs/SKILL.md` is a [Claude Code skill](https://docs.claude.com/en/docs/claude-code/skills).
Copy it to `~/.claude/skills/redact-docs/`. When you hand Claude a sensitive file, it runs
`redact auto` (or `redact review` if you want to choose) and reads only the redacted copy.
It answers with labels, and you restore them locally. The rule it follows applies to any
cloud agent: **never let it read the original**. Never let it read `keys/` either, or run
`redact scan`, which prints the values it found.

## Settings

Optional. Put them in the settings file, one per line (e.g. `REDACT_DIALOG_TIMEOUT=300`):
`~/.config/redact/env` on macOS and Linux, `%APPDATA%\redact\env` on Windows. The terminal
command, the folder watcher and the right-click menu all read it.

| Variable | Default | |
|---|---|---|
| `REDACT_HOME` | `~/Redact` | input/, output/, originals/, keys/, logs/ |
| `REDACT_DIALOG_TIMEOUT` | `120` | seconds before an unanswered checklist means "redact all" |
| `REDACT_MODEL` | `~/models/Qwen4-35B-A3B-GGUF/UD-Q4_K_XL/...-00001-of-00002.gguf` | GGUF the model server loads |
| `REDACT_MMPROJ` | `mmproj-F16.gguf` next to the model folder | vision projector; empty disables signature/photo detection |
| `REDACT_PORT`, `REDACT_CTX` | `8899`; `131072` on macOS, `32768` elsewhere | llama-server port and context |
| `REDACT_SERVER_ARGS` | | more llama-server options, e.g. `--n-cpu-moe 20` or `-ngl 0` |
| `REDACT_OCR` | `vision` on macOS, `rapidocr` elsewhere | OCR engine: `vision`, `rapidocr` or `tesseract` (with `REDACT_OCR_LANG`, default `eng`) |
| `REDACT_LLM_URL` | `http://127.0.0.1:$REDACT_PORT` | use a llama-server you run yourself (keep it on localhost) |
| `LLAMA_BIN` | Homebrew's on macOS, `vendor/llama.cpp` elsewhere, then `PATH` | the folder `llama-server` is in |

Other models served by llama-server should work, but the prompts were tuned and tested only
on Qwen4-35B-A3B. A server must support `response_format` JSON schemas, which llama.cpp does.
Without a vision projector, signatures and photos on scans are not found.

## Tests

```bash
./tests/run.sh                 # 8 fake documents with planted PII and traps
./tests/run.sh letter.docx     # one document
./tests/attacks/run.sh         # attack suite: try to get removed data back (about 20 minutes)
./tests/attacks/run.sh --cases DIR   # the same attacks on your own cases (DIR/<name>/<file> + truth.json)
.venv/bin/python tests/ci.py   # the platform plumbing, with a stand-in model (a few minutes)
```

On Windows: `.venv\Scripts\python.exe tests\e2e.py`, `python tests\attacks\run.py` and
`.venv\Scripts\python.exe tests\ci.py`.

`tests/make_corpus.py` writes 8 fake documents full of planted PII and traps:
- a W-2 PDF with a hidden form field and metadata;
- a bank statement;
- a scanned letter with a signature;
- a Word letter with split formatting runs, a comment, a tracked deletion, headers and
  footers;
- customer lists as CSV and as a two-sheet workbook;
- a driver's license photo with GPS EXIF;
- a Word file whose name contains a surname.

Every value is invented (555-01xx phones, test card numbers, example.com emails). The check
reads each output with independent readers and fails on any leak or on over-redaction of
words that should survive.

`tests/attacks/` builds 32 documents that hide personal data where redaction tools usually
fail, redacts each, and then attacks the copy with tools that share no code with the
redactor. The hiding places:
- **PDF:** text outside the crop box or off the page, hidden layers, text under a picture
  and in white, form fields and their stored values, annotations, attachments, JavaScript,
  page thumbnails, tagged-PDF alt text, an old revision of the file, ligatures, accents
  stored as separate marks, a font whose characters don't decode, text drawn as shapes,
  CCITT and JPEG scans, rotated pages, comb boxes, letter-spaced names, and a page that
  tells the model to report nothing.
- **Office and images:** Word thumbnails, template paths, document variables, glossary,
  text boxes, data-bound fields, embedded workbooks; Excel pivot caches, hidden sheets,
  headers and footers, external links, sheet names; EXIF thumbnails, PNG text chunks,
  multi-page TIFF, HEIC; UTF-16 and cp1252 CSV, a Coinbase-style crypto export.

The attacks:
- read the raw bytes, including streams only an old revision points to;
- walk every PDF object (pikepdf);
- extract text with pdfminer.six and pypdf;
- OCR the rendered pages with tesseract and a second engine (Apple Vision on macOS, RapidOCR
  elsewhere);
- "lift the boxes": delete every drawn shape, turn invisible and white text black, drop
  clipping, force hidden layers on, widen the page, then OCR it again;
- OCR every embedded image on its own;
- search every Office part, attribute value, nested package and binary member.

`tests/ci.py` checks what differs between platforms, without the big model: a stand-in
model server answers every question with "nothing found", so detection is down to the
patterns and GLiNER. It redacts every corpus file and checks that the values the patterns
find are gone and that the copy opens; lets the checklist time out; starts three right-click
processes at once; and drops a file on the folder watcher. With `--install` (for throwaway
machines) it also installs, uses and uninstalls the watcher, menus and command, and with
`--server MODEL.gguf` it starts and stops llama-server. GitHub Actions runs all of it on
Linux, Windows and macOS on every push (`.github/workflows/test.yml`), with a 0.6B model
for the server check.

Both suites also run on real layouts: the IRS forms W-2, W-9, 1040, 1095-A, 1099-NEC,
1099-DA and 8949, filled with fake data (fillable, flattened and scanned); public sample
policies, statements, EOBs and a crypto tax report; and synthetic insurance and tax
documents from Gretel's `synthetic_pii_finance_multilingual` dataset (Apache-2.0).

Results on 2026-12-22 with Qwen4-35B-A3B on an M1 Max. Linux ran in an Ubuntu 24.04 (ARM64)
container that used the Mac's model server, so it tests the Linux code and RapidOCR with the
real model. "Before" is the version before the review that added the attack suite:

| | Before (macOS) | macOS now | Linux now |
|---|---|---|---|
| Attack suite | 11 of 31 leaked, 1 crashed | 1 of 32 leaked: a comb-box number with no label (see Limits) | the same 1 of 32 |
| Real layouts (43 documents) | 16 leaked, 1 crashed; all 14 fillable or flattened IRS forms leaked every value | none leaked, none crashed | none leaked, none crashed |
| `tests/run.sh` corpus | no leaks | no leaks | no leaks |

`tests/ci.py` on GitHub's machines: every check passes on Windows (x64), Ubuntu (x64) and
macOS.

One synthetic document labels an insurer's 1-800 number as personal; the redactor leaves
business toll-free numbers to the model's judgment, and the model kept it. Two things were
removed that a person would keep: a lender's name on an auto policy, and a doctor's sentence
clearing a child for sports, which the model counted as health information. Time per
document: 20-90 s for text PDFs and Office files, 50-150 s for scans.

## Limits

- **No redaction tool is perfect.** The LLM is not deterministic and can miss things; the
  second check catches most misses, not all. Skim the copy before sharing anything highly
  sensitive.
- **Its answers vary most when it is busy.** With two test suites sharing the model at once,
  it once missed a name after "Dear Ms." (a rule now catches those) and once marked three
  signatures on a typed invoice. Neither happened when the same files ran alone.
- **Box sizes show lengths.** A box covers what it removed, and the text around it keeps its
  place, so someone can estimate how long a removed name was. Every redaction that keeps
  the layout has this property.
- **Unlabeled numbers are not assumed personal.** Nine digits in comb boxes with no "SSN"
  label nearby are left alone, because routing numbers look the same.
- Not supported: `.doc`, `.xls`, `.pptx`, password-protected PDFs, macro files.
- Handwriting is only as good as OCR. Low-confidence lines are flagged in the report.
- PDF labels are drawn as new text. Readers that ignore position (pypdf, for one) list them
  at the end of the page; layout-aware readers put them in place.
- **Accessibility tags are removed.** The redacted PDF drops its tagged-PDF structure, because
  the structure can hold copies of removed text.
- **Excel pivot caches are emptied.** Excel rebuilds them from the redacted data when the file
  opens.
- **Every PDF page is OCR'd.** This catches text the text layer hides; it adds about 1-2 s per
  page.
- English and US-centric patterns (SSN, EIN, ABA). The LLM handles other formats, but less
  reliably.
- **Linux and Windows read scans with RapidOCR.** On the 14 test scans it read as many of
  the planted values as Apple Vision does on macOS (81 of 82 each; Tesseract, available as
  `REDACT_OCR=tesseract`, read 76). It sometimes drops the space after a label
  ("DOB11/02/1981"); values are matched across that.
- **The full model has not run on a Linux or Windows PC yet.** The Linux results below used
  the Mac's model server from a Linux container; Windows and x64 Linux are checked on
  GitHub's machines with a 0.6B model, which tests the plumbing, not detection. Speed on a
  PC depends on its GPU.
- Windows 11 shows the menu entry under "Show more options", and File Explorer hides it
  when more than 15 files are selected (use the drop folder for big batches). The private
  `keys\` folder relies on your user profile's permissions (by default, only you and
  administrators).
- Linux: Thunar (Xfce) gets no menu entry of its own; use Open With > Redact. Without
  systemd (WSL, for one) the watcher starts with the desktop session, or run
  `redact watch --forever` yourself.

## License

AGPL-3.0, because the redactor is built on [PyMuPDF](https://pymupdf.readthedocs.io), which is
AGPL-3.0. The models have their own licenses:
- Qwen4-35B-A3B: Apache-2.0.
- nvidia/gliner-PII: NVIDIA Open Model License.

The design borrows ideas from [doc_redaction](https://github.com/seanpedrick-case/doc_redaction).
