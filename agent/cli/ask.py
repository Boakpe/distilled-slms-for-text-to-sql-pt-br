#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml

from agent.core.database_profiles import DEFAULT_DATABASE, available_database_names
from agent.core.sql_agent import question_to_sql


AGENT_DIR = Path(__file__).resolve().parents[1]
MODELS_CONFIG_PATH = AGENT_DIR / "config" / "models.yaml"


def load_models() -> list[dict[str, Any]]:
    config = yaml.safe_load(MODELS_CONFIG_PATH.read_text(encoding="utf-8")) or {}
    return list(config.get("models") or [])


def resolve_model_index(model_value: str, models: list[dict[str, Any]]) -> int:
    try:
        index = int(model_value)
    except ValueError:
        index = None

    if index is not None:
        if -len(models) <= index < len(models):
            return index % len(models)
        raise ValueError(f"Invalid model index: {model_value}")

    normalized = model_value.strip().lower()
    for index, model in enumerate(models):
        provider = str(model.get("provider", ""))
        model_name = str(model.get("model_name", ""))
        if normalized in {model_name.lower(), f"{provider}/{model_name}".lower()}:
            return index
    raise ValueError(f"Unknown model: {model_value}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one question through the SQL agent.")
    parser.add_argument("question", nargs="?", help="Question in Portuguese.")
    parser.add_argument("--database", "-d", default=DEFAULT_DATABASE, help="Database profile name.")
    parser.add_argument("--schema", "-s", default=None, help="Optional schema override.")
    parser.add_argument("--model", "-m", default="0", help="Model index or provider/model name from models.yaml.")
    parser.add_argument("--max-iterations", "-i", type=int, default=25, help="Maximum agent iterations.")
    parser.add_argument("--verbose", "-v", type=int, choices=[0, 1, 2], default=1, help="Agent verbosity.")
    parser.add_argument("--json", action="store_true", help="Print the full result JSON.")
    parser.add_argument("--list-models", action="store_true", help="List configured models and exit.")
    parser.add_argument("--list-databases", action="store_true", help="List database profiles and exit.")
    args = parser.parse_args()

    if args.list_databases:
        for name in available_database_names():
            print(name)
        return

    models = load_models()
    if args.list_models:
        for index, model in enumerate(models):
            print(f"{index}: {model.get('provider')}/{model.get('model_name')}")
        return

    if not args.question:
        parser.error("question is required unless using --list-models or --list-databases")

    model_index = resolve_model_index(str(args.model), models)
    result = question_to_sql(
        args.question,
        model_index=model_index,
        database=args.database,
        schema=args.schema,
        max_iterations=args.max_iterations,
        verbose=args.verbose,
    )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return

    print(f"status: {result.get('status')}")
    if result.get("message"):
        print(result["message"])
    if result.get("sql_query"):
        print("\nSQL:")
        print(result["sql_query"])
    if result.get("file_path"):
        print(f"\nresult_csv: {result['file_path']}")
    if result.get("conversation_file"):
        print(f"conversation_json: {result['conversation_file']}")


if __name__ == "__main__":
    main()
