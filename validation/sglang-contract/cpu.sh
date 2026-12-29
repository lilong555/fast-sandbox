#!/usr/bin/env bash
set -euo pipefail
cd "$GITHUB_WORKSPACE/sglang"
uv venv --python 3.12 "$RUNNER_TEMP/cpu"
source "$RUNNER_TEMP/cpu/bin/activate"
torch=$(grep -oE '"torch==[0-9.]+"' python/pyproject.toml | head -1 | tr -d '"')
vision=$(grep -oE '"torchvision==[0-9.]+"' python/pyproject.toml | head -1 | tr -d '"')
uv pip install --index https://download.pytorch.org/whl/cpu "$torch" "$vision"
uv pip install "transformers==5.19.0" "msgspec==0.23.0" "pillow<13" "openai==2.8.0" "meteorjson>=3.13,<4" \
    aiohttp attrs blake3 datasets fastapi filelock gguf grpcio httpx ijson jsonlines numpy packaging \
    prometheus-client protobuf psutil pybase64 pydantic python-multipart pyyaml pyzmq regex requests \
    safetensors scipy sentencepiece setproctitle tabulate tiktoken tqdm uvicorn uvloop xxhash einops \
    "triton==3.8.0" "sgl-eval==0.1.3" "ruff==0.15.1"
uv pip install "openai-harmony==0.0.4" "partial-json-parser" "interegular" "llguidance>=1.7.6,<2.0.0" \
    ninja uvicorn colorama cloudpickle "anthropic>=0.20.0" aiofiles rich fire ormsgpack dill prometheus-client \
    "sgl-deepseek-recipe==0.2.3" py-spy nest-asyncio tensorboard "timm==1.0.25" "mistral-common>=1.11.5" "easydict" "soundfile==0.13.1" "blobfile==3.0.0"
export PYTHONPATH="$PWD/python"
export PYTHONDONTWRITEBYTECODE=1
export OMP_NUM_THREADS=1
export HF_HUB_OFFLINE=1
export TOKENIZERS_PARALLELISM=false
python -c 'import torch,transformers,msgspec; print("VERSIONS",torch.__version__,transformers.__version__,msgspec.__version__)'
ruff check --select F401,F821,F823,F841,F811,B018,E722,UP037 test/registered/unit/api/v1/test_integer_ranges.py
ruff format --check test/registered/unit/api/v1/test_integer_ranges.py
fail=0
for entry in test_integer_ranges test_json_contract test_parity; do
    echo "REGISTERED $entry"
    python "test/registered/unit/api/v1/$entry.py" -v || fail=1
done
git diff --exit-code
test "$(git write-tree)" = "$(cat "$RUNNER_TEMP/results/final.tree")"

test "$fail" = 0
