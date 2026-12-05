#!/usr/bin/env bash
# Run the LLM explorer's model server without installing a system service.
set -euo pipefail
repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
ollama_bin="${OLLAMA_BIN:-ollama}"
if [[ "$ollama_bin" == ollama ]] && ! command -v ollama >/dev/null 2>&1; then
    ollama_bin="$repo_dir/../runtime/bin/ollama"
fi
if ! command -v "$ollama_bin" >/dev/null 2>&1; then
    printf 'Install Ollama or set OLLAMA_BIN to its executable path.\n' >&2
    exit 1
fi
export OLLAMA_HOST=127.0.0.1:11434
export OLLAMA_MODELS="${HOME}/.ollama/models"
export OLLAMA_NO_CLOUD=1
export OLLAMA_NUM_PARALLEL=1
export OLLAMA_CONTEXT_LENGTH=4096
exec "$ollama_bin" serve
