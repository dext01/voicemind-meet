#!/bin/bash
set -e
cd "$(dirname "$0")"
.venv/bin/python scripts/pilot.py start
.venv/bin/python scripts/pilot.py open
