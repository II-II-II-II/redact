---
name: redact-docs
description: Remove personal information from a document ON THIS COMPUTER before you read it, using the local redactor (Qwen4 + GLiNER + patterns, nothing leaves the machine). Use whenever the user gives you, or you are about to open, a file that may hold personal or sensitive data -- tax forms, W-2s, bank or card statements, pay stubs, medical or legal records, IDs, contracts, HR files, customer lists, CSV/Excel exports with names, SSNs, account numbers, addresses, phones or emails -- or says redact, anonymize, de-identify, scrub, sanitize, mask PII, "remove personal info", "make it safe to share", or "don't show Claude the real names". Also use to turn an answer that uses labels like [PERSON_1] back into real names for the user. Handles PDF (text and scanned), Word .docx, Excel .xlsx, CSV/TSV and images (JPG/PNG/HEIC/TIFF), and writes a same-format copy.
---

# Redact documents locally before reading them

`redact` (`~/.local/bin/redact`; on Windows `%USERPROFILE%\.local\bin\redact.exe`) finds personal information with patterns, a local NER
model and the local Qwen4 model, and writes a copy in the same format where each item is
replaced by a consistent label: `[PERSON_1]`, `[SSN_1]`, `[ACCOUNT_2]`. The same label always
means the same person or value, so you can still reason about who paid whom. The real
values stay on this computer in a key file you must never open.

## The one rule

**Never read the original.** No `Read`, `cat`, `head`, `pdftotext`, `strings` or `grep` on
it -- whatever you read is sent to the cloud, which is the thing this avoids. Pass it to
`redact` by path, then read only the redacted copy.

Also never read anything in `~/Redact/keys/`, `~/Redact/originals/` or `~/Redact/input/` (on
Windows, `%USERPROFILE%\Redact\...`), and
never run `redact scan` (it prints the real values; it is for the user and the local agent).

## Redact, then read

```bash
redact auto "/path/to/file.pdf"            # several files at once share labels
```

- Runs unattended and redacts everything it finds. It takes about 10-40 s per document
  (longer for scans), so use `run_in_background: true` for big files or batches.
- It prints labels and counts only, plus the copy's path, e.g.
  `~/Redact/output/statement.redacted.pdf`. The file name is redacted too.
- Read the copy and the report next to it (`...redacted.report.md`, labels only).
- Exit status: 0 = clean; 3 = the copy was written but its check wants a look (the output
  says CHECK) -- tell the user before you rely on it; 1 = a file failed and no copy was
  written for it (the reason is printed; other files in the batch still run).
- If the user wants to choose what to keep (e.g. keep names, drop SSNs), run
  `redact review "/path/to/file"` instead: a checklist opens on their screen, they untick
  what to keep, and the copy lands in `~/Redact/output/`. No answer in 2 minutes = redact
  all. Then read the newest copy in `~/Redact/output/`.

Tell the user you worked from a redacted copy, and that no redaction tool is perfect.

## Answering with real names

Write your answer using the labels, save it to a file, and let the user restore it locally:

```bash
redact restore answer.md --doc "$HOME/Redact/output/statement.redacted.pdf" -o answer.restored.md
```

Always use `-o` and **don't read the restored file**: printing it would send the real values
to you. Tell the user where it is.

## Good to know

- Formats: PDF (text and scanned; scans are read with OCR, signatures and photos
  found by Qwen4's vision), .docx (headers, footers, comments, tracked changes, properties),
  .xlsx (all sheets, comments, properties), CSV/TSV, JPG/PNG/HEIC/TIFF (EXIF/GPS removed).
  Not supported: .doc, .xls, .pptx, password-protected PDFs.
- It needs the local model (it starts it: about 35 GB of RAM). If `redact` reports another
  model server is running, ask the user before stopping it.
- People can also drop files into `~/Redact/input/` (folder watcher) or right-click a file >
  Redact (macOS: Quick Actions > Redact). Both put copies in `~/Redact/output/`.
- Code, tests and settings: the redactor's README.md (usually `~/.local/share/redact/`).
