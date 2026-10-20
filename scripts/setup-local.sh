#!/usr/bin/env bash
# Подготовка к запуску без Docker (macOS с Apple Silicon или Linux):
# Python-окружение, Chromium для бота, сборка whisper.cpp и llama.cpp, модели.
set -euo pipefail
cd "$(dirname "$0")/.."

WHISPER_REF=4bf733672b2871d4153158af4f621a6dd9104f4a   # те же коммиты, что в приложении VoiceMind
LLAMA_REF=d4b0c22f9e67f0295e91dc1ab4f17c0fb2557fa4

command -v uv >/dev/null || { echo "Нужен uv: https://docs.astral.sh/uv/"; exit 1; }
uv venv -q --python 3.12 .venv
uv pip install -q --python .venv/bin/python -r requirements.txt cmake ninja
.venv/bin/playwright install chromium-headless-shell
export PATH="$PWD/.venv/bin:$PATH"

checkout() {   # каталог  адрес  коммит
  if [[ ! -d $1/.git ]]; then
    git init -q "$1" && git -C "$1" remote add origin "$2"
  fi
  git -C "$1" fetch -q --depth 1 origin "$3" && git -C "$1" checkout -q FETCH_HEAD
}
mkdir -p build/src
checkout build/src/whisper.cpp https://github.com/ggml-org/whisper.cpp "$WHISPER_REF"
checkout build/src/llama.cpp https://github.com/ggml-org/llama.cpp "$LLAMA_REF"

GPU=()
if [[ $(uname) == Darwin ]]; then
  GPU=(-DGGML_METAL=ON)
elif command -v nvcc >/dev/null; then
  GPU=(-DGGML_CUDA=ON)
fi

configure() {   # исходники  сборка
  cmake -S "$1" -B "$2" -G Ninja -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF -DWHISPER_SDL2=OFF \
    -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF "${GPU[@]}" ${SYSROOT:+-DCMAKE_OSX_SYSROOT=$SYSROOT} >/dev/null && return
  # На macOS свежий SDK из Command Line Tools иногда не принимается линкером
  # («tapi error: unknown architecture») — пробуем остальные установленные SDK.
  [[ $(uname) == Darwin ]] || return 1
  for sdk in $(ls -d /Library/Developer/CommandLineTools/SDKs/MacOSX[0-9]*.sdk 2>/dev/null | sort -rV); do
    rm -rf "$2"
    if cmake -S "$1" -B "$2" -G Ninja -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF -DWHISPER_SDL2=OFF \
        -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF "${GPU[@]}" -DCMAKE_OSX_SYSROOT="$sdk" >/dev/null 2>&1; then
      SYSROOT=$sdk; echo "SDK: $sdk"; return
    fi
  done
  return 1
}

configure build/src/whisper.cpp build/whisper
cmake --build build/whisper --target whisper-server -j
configure build/src/llama.cpp build/llama
cmake --build build/llama --target llama-server -j

scripts/fetch-models.sh
echo "Готово. Запуск: ./scripts/run-local.sh"
