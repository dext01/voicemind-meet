#!/bin/bash
set -e
cd "$(dirname "$0")"
.venv/bin/python scripts/pilot.py start
open http://127.0.0.1:8700
