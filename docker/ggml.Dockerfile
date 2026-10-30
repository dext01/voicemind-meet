# whisper-server или llama-server из исходников на зафиксированных коммитах.
#   docker build -f docker/ggml.Dockerfile --build-arg PROJECT=whisper .
#   docker build -f docker/ggml.Dockerfile --build-arg PROJECT=llama .
# Сборка под процессор. Для NVIDIA: --build-arg BASE=nvidia/cuda:12.6.3-devel-ubuntu24.04
#   --build-arg RUNTIME=nvidia/cuda:12.6.3-runtime-ubuntu24.04 --build-arg GPU=-DGGML_CUDA=ON
ARG BASE=debian:bookworm-slim
ARG RUNTIME=debian:bookworm-slim

FROM ${BASE} AS build
ARG PROJECT=whisper
ARG GPU=
ARG WHISPER_REF=4bf733672b2871d4153158af4f621a6dd9104f4a
ARG LLAMA_REF=d4b0c22f9e67f0295e91dc1ab4f17c0fb2557fa4
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake ninja-build git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN set -eux; \
    if [ "$PROJECT" = whisper ]; then url=https://github.com/ggml-org/whisper.cpp; ref=$WHISPER_REF; target=whisper-server; \
    else url=https://github.com/ggml-org/llama.cpp; ref=$LLAMA_REF; target=llama-server; fi; \
    git init -q . && git remote add origin "$url" && git fetch -q --depth 1 origin "$ref" && git checkout -q FETCH_HEAD; \
    cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF \
      -DWHISPER_BUILD_TESTS=OFF -DWHISPER_SDL2=OFF -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF $GPU; \
    cmake --build build --target "$target" -j"$(nproc)"; \
    cp "build/bin/$target" /server

FROM ${RUNTIME}
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libstdc++6 curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /server /usr/local/bin/server
ENTRYPOINT ["/usr/local/bin/server"]
