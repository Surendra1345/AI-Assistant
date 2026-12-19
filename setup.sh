#!/usr/bin/env bash
# One-time setup. Run:  bash setup.sh
set -e
cd "$(dirname "$0")"

PY=$(command -v python3.12 || command -v python3.11 || command -v python3 || true)
if [ -z "$PY" ]; then echo "Python 3 not found. Install it with: brew install python@3.12"; exit 1; fi
echo "Using $($PY --version)"

[ -d .venv ] || $PY -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

[ -f .env ] || cp .env.example .env
echo
echo "Done. Next:"
echo "  1. Put your GROQ_API_KEY (free: console.groq.com) in .env"
echo "     For screen control and Live mode, also GEMINI_API_KEY (aistudio.google.com/apikey)"
echo "  2. Run: source .venv/bin/activate && python -m assistant"
echo "  3. Hold Control+Space and talk; let go when you're done. Or type a request and press Enter."
echo "     Or: python -m assistant --live   (hands-free with Gemini Live)"
