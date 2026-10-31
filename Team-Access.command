#!/bin/bash
cd "$(dirname "$0")" || exit 1
.venv/bin/python scripts/team_access.py wizard
read -r -p 'Нажмите Enter, чтобы закрыть окно…' _vm_answer
