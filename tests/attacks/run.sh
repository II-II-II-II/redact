#!/bin/bash
# The attack tests (see run.py). Windows: python tests\attacks\run.py
exec python3 "$(dirname "$0")/run.py" "$@"
