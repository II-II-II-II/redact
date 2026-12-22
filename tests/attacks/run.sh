#!/bin/bash
# Attack tests: build documents that hide personal data everywhere we know of (outside the
# crop box, hidden layers, form fields, JavaScript, thumbnails, tagged-PDF alt text, old
# revisions, fonts that don't decode, text drawn as shapes, comb boxes, Word thumbnails,
# template paths, embedded workbooks, pivot caches, EXIF thumbnails, multi-page TIFFs,
# UTF-16 CSVs, prompt injection ...), redact each one, then try to get the data back with
# independent tools: other PDF parsers, raw bytes, every object, OCR of the page with all
# boxes and shapes removed, OCR of each embedded image. Exit status 1 if anything leaks.
#
#   ./tests/attacks/run.sh            # all cases (about 20 minutes)
#   ./tests/attacks/run.sh a02 c01    # cases whose name starts with these
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"; HERE="$ROOT/tests/attacks"; VENV="$HERE/.venv"
if [ ! -x "$VENV/bin/python" ]; then
  python3 -m venv "$VENV" && "$VENV/bin/python" -m pip install -q --upgrade pip && "$VENV/bin/python" -m pip install -q -r "$HERE/requirements.txt" || exit 2
fi
WORK="$(mktemp -d -t redact-attacks)"; CASES="$WORK/cases"; mkdir -p "$CASES"
"$VENV/bin/python" -I "$HERE/make_pdf.py" "$CASES" >/dev/null && "$VENV/bin/python" -I "$HERE/make_office.py" "$CASES" >/dev/null || exit 2
export REDACT_HOME="$WORK/home" FORENSIC_VISION_PY="$ROOT/.venv/bin/python"
bad=0; n=0
for c in "$CASES"/*/; do
  c="${c%/}"; name="$(basename "$c")"
  if [ $# -gt 0 ]; then ok=0; for p in "$@"; do case "$name" in "$p"*) ok=1;; esac; done; [ $ok = 1 ] || continue; fi
  f="$(find "$c" -maxdepth 1 -type f ! -name truth.json | head -1)"
  "$ROOT/redact" auto "$f" --out "$c/out" > "$c/redact.log" 2>&1
  o="$(find "$c/out" -type f ! -name '*.report.md' 2>/dev/null | head -1)"
  n=$((n + 1))
  if [ -z "$o" ]; then echo "FAIL  $name: no copy written (see $c/redact.log)"; bad=1; continue; fi
  "$VENV/bin/python" -I "$HERE/forensic.py" "$o" "$c/truth.json" --workdir "$c/forensic" > "$c/forensic.json" 2>/dev/null
  "$VENV/bin/python" -I -c "
import json, sys
r = json.load(open(sys.argv[1]))
if r['leaked_secrets']:
    print(f\"LEAK  {sys.argv[2]}: {r['leaked_secrets']} via {sorted({l['where'].split(' obj')[0] for l in r['leaks']})[:4]}\"); sys.exit(1)
print(f\"ok    {sys.argv[2]}\" + (f\"  (lost: {r['lost_keep']})\" if r['lost_keep'] else ''))
" "$c/forensic.json" "$name" || bad=1
done
echo; echo "$n case(s); outputs and evidence in $WORK"; [ $bad = 0 ] && echo "No leaks." || echo "LEAKS FOUND."
exit $bad
