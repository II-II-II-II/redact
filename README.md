# redact

Remove personal information from documents **on your Mac**, and get back a copy in the
same format that is safe to hand to a cloud AI, a colleague or a vendor. Nothing leaves
the machine: the models run locally and the tool makes no network calls.

```
Employee's name: Margaret A. Thornbury         ->   Employee's name: [PERSON_1]
SSN: 531-74-2286                               ->   SSN: [SSN_1]
Account 4820193377, joint with Delroy Okafor   ->   Account [ACCOUNT_1], joint with [PERSON_2]
Dear Margaret,                                 ->   Dear [PERSON_1],
```

- **Same format out.** PDF (text or scanned), Word `.docx`, Excel `.xlsx`, CSV/TSV, and
  JPG/PNG/HEIC/TIFF in; the same type out, with the layout kept.
- **Real removal.** Redacted text is deleted from the file, not hidden under a black box. Hidden
  data goes too: form fields, tracked deletions, comments, document properties, PDF
  metadata and attachments, photo EXIF/GPS.
- **Consistent labels.** `[PERSON_1]` is the same person everywhere in a file, and across
  files processed together, so whoever reads the copy can still follow who paid whom.
- **You choose.** A checklist shows everything found; untick what to keep (say, names but
  not SSNs). If nobody answers, everything is redacted.
- **Reversible, locally.** A private key file maps labels to real values, so you can put
  the real names back into an AI's answer on your Mac.

## How it finds things

Three detectors, then a second look:

| Stage | Code | What it does |
|---|---|---|
| Read | `extract.py`, `ocr.py` | PDF text layer, form fields and annotations; scans and pictures through Apple Vision OCR (character-exact boxes); Word/Excel XML including headers, footers, comments, tracked deletions, properties and embedded pictures; CSV |
| Find | `patterns.py` | Checksum- and context-validated SSN, EIN/ITIN, card numbers (Luhn), routing numbers (ABA), IBAN, account numbers, phones, emails, dates of birth, IPs, MRNs, licenses |
| Find | `ner.py` | [GLiNER-PII](https://huggingface.co/nvidia/gliner-PII) for names and addresses, as a safety net |
| Find | `llm.py`, `detect.py` | A local LLM ([Qwen4-35B-A3B](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF)) reads the text with the candidates, rejects false hits, finds what the rules can't (a lone first name, a child's school, a diagnosis), groups every spelling of a name under one person, classifies table columns, and uses vision to find signatures and photos |
| Write | `apply.py` | PyMuPDF redaction (text deleted, image pixels blanked); XML-level edits in Word/Excel that work across formatting runs; pixel boxes on images |
| Check | `verify.py` | Re-reads the output the way an outsider would (scans are re-OCR'd): any removed value still present, new pattern hits, the LLM asked "is anything personal left?", hidden data. Anything found is redacted and the file rewritten (at most 2 rounds) |

Matching is by value, not position: every spelling of every entity is replaced everywhere,
and each person also covers the parts of their name, so a lone surname is caught. That
includes a surname in the file name.

## Requirements

- macOS on Apple Silicon. It uses Apple Vision for OCR, plus Finder and launchd.
- 64 GB of memory recommended: the default model uses about 36 GB while loaded.
- About 40 GB of disk for the model, Python 3.11+, and [Homebrew](https://brew.sh) for
  llama.cpp.

## Install

```bash
git clone https://github.com/II-II-II-II/redact.git ~/.local/share/redact
cd ~/.local/share/redact
./setup.sh
```

`setup.sh` does six things:
1. Creates `.venv` and installs the Python packages.
2. Downloads GLiNER-PII (about 2 GB).
3. Offers to `brew install llama.cpp`.
4. Offers to download the model (about 37 GB). Below is the manual command.
5. Runs `redact install`, which creates `~/Redact`, the folder watcher, the Finder Quick
   Action and `~/.local/bin/redact`.
6. Uninstalls with `redact uninstall`; your files are kept.

Keep the checkout **out of** `~/Documents`, `~/Desktop` and `~/Downloads`. macOS blocks
background agents from reading those folders, so the folder watcher would fail there.

To download the model manually:
```bash
.venv/bin/hf download unsloth/Qwen4-35B-A3B-GGUF \
  UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf \
  UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf \
  mmproj-F16.gguf --local-dir ~/models/Qwen4-35B-A3B-GGUF
```

The model server starts by itself when needed (`bin/model_server.sh`) and stays up for the
next document. Stop it with `bin/model_server.sh stop`.

## Use

| Where | What you do | What happens |
|---|---|---|
| **Finder** | Right-click a file > Quick Actions > **Redact** | Checklist, then the copy appears in `~/Redact/output/` and Finder shows it |
| **Drop folder** | Put files in `~/Redact/input/` | Same checklist. The original moves to `~/Redact/originals/` (Option-drag to copy instead) |
| **Terminal** | `redact review FILE...` or `redact auto FILE...` | `auto` redacts everything without asking and prints labels only |
| **AI agents** | Install the skill in `skills/redact-docs/` | The agent redacts a file before reading it, and only ever reads the copy |
| **Local chat agent** | Open an agent that runs on the local model (e.g. OpenClaude) in `~/Redact` | `~/Redact/CLAUDE.md` teaches it to scan, show what it found, and ask what to keep |

The checklist starts with everything selected. Cmd-click to deselect what you want to
keep, then click **Redact selected**. No answer in 2 minutes means redact everything; so
does no screen. Cancel makes no copy; from the drop folder, the original then moves to
`~/Redact/originals/skipped/`.

Each run writes three files:
- `~/Redact/output/<name>.redacted.<ext>`: the copy. Safe to share.
- `~/Redact/output/<name>.redacted.report.md`: what was removed, by label and count, and how
  the check went. It holds no values.
- `~/Redact/keys/<name>.<time>.key.json` (mode 0600): label to real value. **Never share it.**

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

Optional. Put them in `~/.config/redact/env` (shell syntax, e.g. `REDACT_DIALOG_TIMEOUT=300`).
The terminal command, the folder watcher and the Quick Action all read this file.

| Variable | Default | |
|---|---|---|
| `REDACT_HOME` | `~/Redact` | input/, output/, originals/, keys/, logs/ |
| `REDACT_DIALOG_TIMEOUT` | `120` | seconds before an unanswered checklist means "redact all" |
| `REDACT_MODEL` | `~/models/Qwen4-35B-A3B-GGUF/UD-Q4_K_XL/...-00001-of-00002.gguf` | GGUF for `bin/model_server.sh` |
| `REDACT_MMPROJ` | `mmproj-F16.gguf` next to the model folder | vision projector; empty disables signature/photo detection |
| `REDACT_PORT`, `REDACT_CTX` | `8899`, `131072` | llama-server port and context |
| `REDACT_LLM_URL` | `http://127.0.0.1:$REDACT_PORT` | use a llama-server you run yourself (keep it on localhost) |
| `LLAMA_BIN` | `/opt/homebrew/opt/llama.cpp/bin` | where `llama-server` is |

Other models served by llama-server should work, but the prompts were tuned and tested only
on Qwen4-35B-A3B. A server must support `response_format` JSON schemas, which llama.cpp does.
Without a vision projector, signatures and photos on scans are not found.

## Tests

```bash
./tests/run.sh                 # builds the fake corpus, redacts it, checks every output
./tests/run.sh letter.docx     # one document
```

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
reads each output with independent readers: PDF text, metadata and OCR of the rendered
pages; raw Word/Excel XML including attribute values; EXIF. It fails on any leak or on
over-redaction of words that should survive.

Last two runs: 0 leaks and 0 over-redactions across all 8, about 8-30 s per document on an
M1 Max. When a name is deliberately withheld from the first pass, the second check catches it.

## Limits

- **No redaction tool is perfect.** The LLM is not deterministic and can miss things; the
  second check catches most misses, not all. Skim the copy before sharing anything highly
  sensitive.
- Not supported: `.doc`, `.xls`, `.pptx`, password-protected PDFs.
- Handwriting is only as good as OCR. Low-confidence lines are flagged in the report.
- PDF labels are drawn as new text. Readers that ignore position (pypdf, for one) list them
  at the end of the page; layout-aware readers put them in place.
- Excel comments are blanked, not deleted. Chart caches are not re-checked.
- English and US-centric patterns (SSN, EIN, ABA). The LLM handles other formats, but less
  reliably.

## License

AGPL-3.0, because the redactor is built on [PyMuPDF](https://pymupdf.readthedocs.io), which is
AGPL-3.0. The models have their own licenses:
- Qwen4-35B-A3B: Apache-2.0.
- nvidia/gliner-PII: NVIDIA Open Model License.

The design borrows ideas from [doc_redaction](https://github.com/seanpedrick-case/doc_redaction).
