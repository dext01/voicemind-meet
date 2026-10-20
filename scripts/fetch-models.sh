#!/usr/bin/env bash
# Скачивает модели в ./models и сверяет SHA-256. Повторный запуск докачивает и пропускает готовое.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p models

MIRROR=https://github.com/dext01/voicemind-models/releases/download/models-v1
GEMMA=https://huggingface.co/bartowski/google_gemma-3-4b-it-GGUF/resolve/main/google_gemma-3-4b-it-Q4_K_M.gguf

sha_ok() {  # sha256  файл
  if command -v shasum >/dev/null; then echo "$1  $2" | shasum -a 256 -c --status
  else echo "$1  $2" | sha256sum -c --status; fi
}

fetch() {   # имя  адрес  sha256
  local name=$1 url=$2 sum=$3 path=models/$1
  if [[ -f $path ]] && sha_ok "$sum" "$path"; then
    echo "✓ $name"; return
  fi
  echo "↓ $name"
  curl -fL --http1.1 --retry 10 --retry-all-errors -C - -o "$path" "$url"
  sha_ok "$sum" "$path" || { echo "✗ $name: контрольная сумма не совпала"; exit 1; }
}

fetch ggml-whisper-podlodka-turbo-q4_0.bin "$MIRROR/ggml-whisper-podlodka-turbo-q4_0.bin" \
  172d761c921345082986689cb622f891184da29476b85e873bb272687a3c73a7
fetch silero_vad.onnx "$MIRROR/silero_vad.onnx" \
  1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3
fetch gemma-3-4b-it-Q4_K_M.gguf "$GEMMA" \
  4996030242583a40aa151ff93f49ed787ac8c25e4120c3ae4588b2e2a7d1ae94
