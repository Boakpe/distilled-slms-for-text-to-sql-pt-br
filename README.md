# On the Feasibility of Distilled Small Language Models for Agentic Text-to-SQL in Portuguese under Real-World Conditions

This repository provides the runnable artifact for the study "On the Feasibility of Distilled Small Language Models for Agentic Text-to-SQL in Portuguese under Real-World Conditions". It contains the agent implementation used in the experiments, a reproducible PostgreSQL version of the public-health transfer database, database metadata, prompt context, and the 100-question `rede_saude_publica` test set.

The related Hugging Face collection is:

https://huggingface.co/collections/YnJhY2lzMjAyNnRleHQyc3Fs/distilled-slms-for-text-to-sql-pt

The collection contains the fine-tuned Qwen3-4B model, the GGUF quantization, the distilled trajectory dataset, and the two public test sets:

- `Qwen3-4B-Thinking-2507-Text-to-SQL-Agent-FT`
- `Qwen3-4B-Thinking-2507-Text-to-SQL-Agent-FT-GGUF`
- `pt-br-agentic-text2sql-distilled-trajectories`
- `rede_saude_publica_test_set`
- `environmental_registry_test_set`

## What Is Included

- `agent/core/`: tool-using Text-to-SQL agent and execution scorer.
- `agent/cli/init_db.py`: creates and loads the PostgreSQL database from `setup.sql`.
- `agent/cli/ask.py`: runs one natural-language question.
- `agent/cli/chat.py`: interactive REPL.
- `agent/cli/eval_sql_benchmark.py`: benchmark runner for SQL, clarification, and unanswerable rows.
- `agent/databases/rede_saude_publica/`: seed SQL, metadata, prompt context, `questions.json`, and `test_set.json`.
- `agent/config/models.yaml`: model endpoint examples.
- `pyproject.toml`: `uv` project definition.

## Requirements

- `uv`
- Docker with Docker Compose
- A recent `llama.cpp` build with `llama-server`, or another OpenAI-compatible model server

If you do not have `uv`, install it first:

```bash
# macOS/Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# Windows PowerShell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Alternative package-manager installs also work, for example `brew install uv`, `winget install --id=astral-sh.uv -e`, or `pipx install uv`.

## Quick Start

Run all commands from the repository root:

```bash
uv sync
docker compose up -d
uv run python -m agent.cli.init_db --database rede_saude_publica --recreate
uv run python -m agent.cli.ask --list-models
```

If port `5432` is already in use:

```bash
export SQL_AGENT_PG_PORT=55432
docker compose up -d
uv run python -m agent.cli.init_db --database rede_saude_publica --recreate
```

The same `SQL_AGENT_PG_PORT` value must be present when running the agent or benchmark.

## Recommended Model: GGUF Q8_0

For local use, prefer the GGUF Q8_0 model from the collection:

https://huggingface.co/YnJhY2lzMjAyNnRleHQyc3Fs/Qwen3-4B-Thinking-2507-Text-to-SQL-Agent-FT-GGUF

The Hugging Face page lists a `Q8_0` GGUF file of about 4.28 GB and a BF16 GGUF file of about 8.05 GB. The Q8_0 file is the practical default for local inference.

Download the Q8_0 file:

```bash
uvx --from huggingface-hub hf download \
  YnJhY2lzMjAyNnRleHQyc3Fs/Qwen3-4B-Thinking-2507-Text-to-SQL-Agent-FT-GGUF \
  qwen-3-4b-thinking-2004-checkpoint-1500-merged-Q8_0.gguf \
  --local-dir models
```

You can serve the model with either LM Studio or `llama.cpp`.

### Option A: LM Studio

For the easiest setup, use LM Studio:

https://lmstudio.ai/

Load the downloaded `qwen-3-4b-thinking-2004-checkpoint-1500-merged-Q8_0.gguf` file, start the local OpenAI-compatible server, and make sure the server exposes:

```text
base_url: http://localhost:8080/v1
model_name: text2sql
```

If LM Studio uses another model name or port, edit `agent/config/models.yaml` so the first entry matches it.

### Option B: llama.cpp

For a reproducible command-line setup, build or install `llama.cpp`:

https://github.com/ggml-org/llama.cpp

Then start `llama-server` as an OpenAI-compatible server. This command is tuned for the Q8_0 artifact and mirrors the configuration used in our local runs:

```bash
SERVER_BIN="${SERVER_BIN:-llama.cpp/build/bin/llama-server}"
MODEL_PATH="${MODEL_PATH:-models/qwen-3-4b-thinking-2004-checkpoint-1500-merged-Q8_0.gguf}"
CTX_SIZE="${CTX_SIZE:-37000}"
N_GPU_LAYERS="${N_GPU_LAYERS:-999}"
N_PARALLEL="${N_PARALLEL:-1}"
THREADS="$(nproc --all 2>/dev/null || sysctl -n hw.logicalcpu 2>/dev/null || echo 8)"

"$SERVER_BIN" \
  --model "$MODEL_PATH" \
  --ctx-size "$CTX_SIZE" \
  --n-gpu-layers "$N_GPU_LAYERS" \
  --threads "$THREADS" \
  --threads-batch "$THREADS" \
  --parallel "$N_PARALLEL" \
  --flash-attn on \
  --mlock \
  --no-mmap \
  --cont-batching \
  --batch-size 512 \
  --ubatch-size 512 \
  --host 127.0.0.1 \
  --port 8080 \
  --alias text2sql \
  --temp 0.6 \
  --top-p 0.95 \
  --top-k 20
```

Notes:

- Use a recent `llama.cpp`; old builds may not handle the chat template or OpenAI-compatible tool calls correctly.
- `--n-gpu-layers 999` asks `llama.cpp` to offload all layers that fit on the GPU. Lower it if you have limited VRAM.
- `--flash-attn on` usually reduces memory use and improves speed on supported hardware.
- `--mlock` and `--no-mmap` can reduce latency spikes, at the cost of loading the model fully into memory.
- `--parallel 1` is best for single-user latency. Increase it only if you need concurrent requests and have enough KV-cache memory.
- If you run CPU-only, set `N_GPU_LAYERS=0`.
- If you choose a different port, edit `agent/config/models.yaml`.
- The default model entry already expects `model_name: text2sql` and `base_url: http://localhost:8080/v1`.

## Run One Question

```bash
uv run python -m agent.cli.ask \
  --model 0 \
  "Quantas unidades de saude ativas existem por estado?"
```

The model should inspect table schemas, execute exploratory SQL when needed, and end with `final_answer`.

## Interactive Chat

```bash
uv run python -m agent.cli.chat --model 0
```

Useful commands inside the REPL:

- `/models`
- `/database rede_saude_publica`
- `/iterations 40`
- `/exit`

## Run the Benchmark

Small smoke test:

```bash
uv run python -m agent.cli.eval_sql_benchmark \
  --database rede_saude_publica \
  --eval-scope all \
  --model 0 \
  --limit 5 \
  --agent-verbose 1
```

Full `rede_saude_publica` benchmark:

```bash
uv run python -m agent.cli.eval_sql_benchmark \
  --database rede_saude_publica \
  --eval-scope all \
  --model 0 \
  --agent-verbose 1
```

Results are written under:

```text
agent/output/paper_results/rede_saude_publica/
```

Conversation traces and CSV query outputs are written under:

```text
agent/output/
```

## Database Setup

The bundled `docker-compose.yml` starts PostgreSQL with:

```text
host: 127.0.0.1
port: 5432
user: postgres
password: postgre
database: rede_saude_publica
schema: saude_publica
```

These values match `agent/databases/rede_saude_publica/profile.yaml`. The profile supports environment overrides:

```bash
export SQL_AGENT_PG_HOST=127.0.0.1
export SQL_AGENT_PG_PORT=5432
export SQL_AGENT_PG_USER=postgres
export SQL_AGENT_PG_PASSWORD=postgre
export SQL_AGENT_PG_DATABASE=rede_saude_publica
```

`init_db` creates the target database if needed and executes:

```text
agent/databases/rede_saude_publica/setup.sql
```

That SQL drops and recreates only the `saude_publica` schema inside the target database.

## Configuring Other Models

Models are listed in `agent/config/models.yaml`. The agent selects a model by index, starting at `0`.

```bash
uv run python -m agent.cli.ask --list-models
```

Default local entry:

```yaml
provider: openai
model_name: text2sql
api_key: lmstudio
base_url: http://localhost:8080/v1
tool_choice: auto
```

Fields:

- `provider`: `openai`, `openrouter`, or another OpenAI-compatible provider handled by the wrapper.
- `model_name`: model id expected by the server. With `llama-server --alias text2sql`, keep `text2sql`.
- `api_key`: dummy local key or an environment placeholder such as `${OPENAI_API_KEY}`.
- `base_url`: `null` for the official OpenAI API, or a local/proxy OpenAI-compatible endpoint.
- `tool_choice`: usually `auto`; the model/server must support function/tool calling.
- `reasoning_effort` and `extra_body`: optional provider-specific fields.

API-backed example:

```bash
export OPENAI_API_KEY="..."
uv run python -m agent.cli.ask --model 1 \
  "Qual especialidade possui mais profissionais ativos na rede?"
```

## Test Set Format

`agent/databases/rede_saude_publica/test_set.json` has 100 rows:

- 50 SQL questions with gold SQL and relaxed execution flags.
- 25 clarification cases where the correct terminal action is `final_answer(answer_type="clarification")`.
- 25 unanswerable cases where the correct terminal action is `final_answer(answer_type="unanswerable")`.

The benchmark runner executes generated SQL and gold SQL against the same PostgreSQL database. It reports strict SQL accuracy, relaxed SQL accuracy, non-SQL accuracy, and overall accuracy for `--eval-scope all`.

The same test set is published as:

https://huggingface.co/datasets/YnJhY2lzMjAyNnRleHQyc3Fs/rede_saude_publica_test_set

The primary anonymized environmental-registry test set is published as:

https://huggingface.co/datasets/YnJhY2lzMjAyNnRleHQyc3Fs/environmental_registry_test_set

## Published Distillation Dataset

The distilled message-only trajectories used for training are published as:

https://huggingface.co/datasets/YnJhY2lzMjAyNnRleHQyc3Fs/pt-br-agentic-text2sql-distilled-trajectories

The dataset has 7,442 rows in the `train` split. Each row contains a `messages` list.

## Cleanup

Stop the database container:

```bash
docker compose down
```

Remove the database volume too:

```bash
docker compose down -v
```
