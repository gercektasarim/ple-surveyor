#!/usr/bin/env bash
# Runs the harness test suite. Feature groups are switched in tests/features.json, or per run:
#   tests/run.sh --features spec,guard        only these groups
#   tests/run.sh --skip-features assure       all switched-on groups except these
#   tests/run.sh -k snapshot                  any pytest selection
cd "$(dirname "$0")/.."
exec uv run -q --with pytest --with openai==3.26.1 --with websockets==15.0.1 --with pillow==11.3.0 \
  --with openpyxl --with python-docx pytest -q -p no:cacheprovider tests "$@"
