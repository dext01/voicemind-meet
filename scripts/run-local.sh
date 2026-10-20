#!/usr/bin/env bash
# Запуск без Docker: whisper-server, llama-server и веб-приложение.
# Первый раз: ./scripts/setup-local.sh (окружение, сборка, модели).
# Остановить — Ctrl+C, остановятся все три процесса.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data

WHISPER_THREADS=${WHISPER_THREADS:-4}

build/whisper/bin/whisper-server -m models/ggml-whisper-podlodka-turbo-q4_0.bin \
  -l ru -t "$WHISPER_THREADS" -bs 5 -fa --host 127.0.0.1 --port 8178 > data/whisper.log 2>&1 &
W=$!
build/llama/bin/llama-server -m models/gemma-3-4b-it-Q4_K_M.gguf \
  -c "${VM_LLM_CTX:-32768}" -ngl 99 -fa on --parallel 1 --no-webui \
  --host 127.0.0.1 --port 8179 > data/llama.log 2>&1 &
L=$!
trap 'kill $W $L 2>/dev/null; wait 2>/dev/null' EXIT INT TERM

echo -n "Жду модели"
until curl -sf http://127.0.0.1:8178/ >/dev/null && curl -sf http://127.0.0.1:8179/health >/dev/null; do
  kill -0 $W 2>/dev/null || { echo; echo "whisper-server упал, см. data/whisper.log"; exit 1; }
  kill -0 $L 2>/dev/null || { echo; echo "llama-server упал, см. data/llama.log"; exit 1; }
  echo -n "."; sleep 1
done
echo " готово"
echo "Откройте http://${VM_HOST:-127.0.0.1}:${VM_PORT:-8700}"
.venv/bin/python -m meetbot.server
