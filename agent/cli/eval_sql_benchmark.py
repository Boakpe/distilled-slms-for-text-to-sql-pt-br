#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import warnings
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import psycopg2
import yaml
from psycopg2 import sql as psycopg_sql

warnings.filterwarnings("ignore")

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.core.database_profiles import (  # noqa: E402
    DEFAULT_DATABASE,
    available_database_names,
    load_database_profile,
)
from agent.core.execution_accuracy import semantic_compare  # noqa: E402
from agent.core.sql_agent import AgentToolError, question_to_sql  # noqa: E402


DEFAULT_DATASET_NAME = "test_set.json"
SQL_PREFIX_RE = re.compile(r"^\s*(select|with)\b", flags=re.IGNORECASE)
ROW_TYPE_CHOICES = {"sql", "clarification", "unanswerable"}
NON_SQL_ROW_TYPES = {"clarification", "unanswerable"}
ROW_TYPE_ALIASES = {
    "clarification": "clarification",
    "clarification_needed": "clarification",
    "request_clarification": "clarification",
    "unanswerable": "unanswerable",
    "report_unanswerable": "unanswerable",
}
EXPECTED_STATUS_BY_ROW_TYPE = {
    "sql": "success",
    "clarification": "clarification_needed",
    "unanswerable": "unanswerable",
}

AGENT_DIR = Path(__file__).resolve().parents[1]
OUTPUT_DIR = AGENT_DIR / "output" / "paper_results"
MODELS_CONFIG_PATH = AGENT_DIR / "config" / "models.yaml"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

RATE_LIMIT_RETRY_WAIT_SECONDS = 10
RATE_LIMIT_MAX_RETRIES = 3
MAX_SEMANTIC_ATTEMPTS = 1


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def truncate_text(value: str, limit: int = 280) -> str:
    text = str(value or "").strip().replace("\n", " ")
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def to_relative(path: str) -> str:
    if not path:
        return path
    candidate = Path(path)
    if not candidate.is_absolute():
        return str(candidate)
    try:
        return str(candidate.resolve().relative_to(AGENT_DIR))
    except ValueError:
        return str(candidate)


def resolve_agent_path(path: str) -> Path:
    candidate = Path(path)
    if candidate.is_absolute():
        return candidate
    return AGENT_DIR / candidate


def load_json_list(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"Expected a JSON list in {path}")
    return payload


def save_json(payload: Any, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def paper_results_dir_for_database(database_name: str) -> Path:
    path = OUTPUT_DIR / database_name
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_output_paths(database_name: str, filename_prefix: str) -> tuple[Path, Path]:
    database_output_dir = paper_results_dir_for_database(database_name)
    return (
        database_output_dir / f"{filename_prefix}.json",
        database_output_dir / f"{filename_prefix}_summary.json",
    )


def load_results_map(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    rows = load_json_list(path)
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        benchmark_id = str(row.get("benchmark_id") or row.get("id") or "").strip()
        if benchmark_id:
            result[benchmark_id] = row
    return result


def ordered_results(
    results_by_id: dict[str, dict[str, Any]],
    benchmark_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()

    for row in benchmark_rows:
        benchmark_id = benchmark_id_for_row(row)
        if benchmark_id in results_by_id:
            ordered.append(results_by_id[benchmark_id])
            seen.add(benchmark_id)

    for benchmark_id, record in results_by_id.items():
        if benchmark_id not in seen:
            ordered.append(record)

    return ordered


def question_text(row: dict[str, Any]) -> str:
    return str(row.get("pergunta") or row.get("question") or "").strip()


def expected_sql(row: dict[str, Any]) -> str:
    return str(row.get("sql") or row.get("expected_sql") or "").strip()


def normalize_row_type(value: Any) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return ROW_TYPE_ALIASES.get(normalized, "")


def expected_row_type(row: dict[str, Any]) -> str:
    sql_value = expected_sql(row)
    if SQL_PREFIX_RE.match(sql_value):
        return "sql"

    normalized_sql_value = normalize_row_type(sql_value)
    if normalized_sql_value:
        return normalized_sql_value

    for key in (
        "expected_row_type",
        "row_type",
        "expected_category",
        "category",
        "categoria",
        "expected_status",
        "status",
        "answer_type",
        "tipo",
    ):
        normalized = normalize_row_type(row.get(key))
        if normalized:
            return normalized

    return "unknown"


def expected_status_for_row(row: dict[str, Any]) -> str:
    return EXPECTED_STATUS_BY_ROW_TYPE.get(expected_row_type(row), "")


def benchmark_id_for_row(row: dict[str, Any]) -> str:
    return str(row.get("benchmark_id") or row.get("id") or "").strip()


def row_flag(row: dict[str, Any], key: str, default: bool) -> bool:
    value = row.get(key)
    if value is None:
        return default
    return bool(value)


def is_sql_row(row: dict[str, Any]) -> bool:
    return expected_row_type(row) == "sql"


def should_include_row(row: dict[str, Any], eval_scope: str) -> bool:
    row_type = expected_row_type(row)
    if eval_scope == "sql":
        return row_type == "sql"
    if eval_scope == "non_sql":
        return row_type in NON_SQL_ROW_TYPES
    if eval_scope == "all":
        return row_type in ROW_TYPE_CHOICES
    raise ValueError(f"Unsupported eval scope: {eval_scope}")


def default_dataset_path(profile: Any) -> Path:
    repo_default = REPO_ROOT / DEFAULT_DATASET_NAME
    if repo_default.exists():
        return repo_default
    if profile.question_set_path and profile.question_set_path.exists():
        return profile.question_set_path
    raise FileNotFoundError(
        f"Could not find {DEFAULT_DATASET_NAME} or the question_set_path for database {profile.name!r}."
    )


def _load_models() -> list[dict[str, Any]]:
    with MODELS_CONFIG_PATH.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}
    return config.get("models", [])


def _resolve_model_index(model_value: str, models: list[dict[str, Any]]) -> int:
    try:
        index = int(model_value)
    except ValueError:
        index = None

    if index is not None:
        if -len(models) <= index < len(models):
            return index % len(models)
        raise ValueError(
            f"Invalid model index '{model_value}'. Expected a value between {-len(models)} and {len(models) - 1}."
        )

    normalized = model_value.strip().lower()
    for index, model in enumerate(models):
        candidates = {
            str(index),
            str(index - len(models)),
            str(model.get("model_name", "")).lower(),
            f"{model.get('provider', '')}/{model.get('model_name', '')}".lower(),
        }
        if normalized in candidates:
            return index

    raise ValueError(f"Unknown model '{model_value}'. Use --list-models to inspect the available options.")


def _model_ref(model_index: int, models: list[dict[str, Any]]) -> str:
    model = models[model_index]
    return f"{model_index} ({model['provider']}/{model['model_name']})"


def _model_slug(model_index: int, models: list[dict[str, Any]]) -> str:
    model = models[model_index]
    raw = f"m{model_index}_{model['provider']}_{model['model_name']}"
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", raw).strip("_").lower()


def is_rate_limit_error(exc: Exception) -> bool:
    type_name = type(exc).__name__.lower()
    msg = str(exc).lower()
    return (
        "ratelimit" in type_name
        or "rate_limit" in type_name
        or "429" in msg
        or "rate limit" in msg
        or "too many requests" in msg
        or "requests per minute" in msg
    )


def parse_tool_arguments(raw_arguments: Any) -> dict[str, Any]:
    if isinstance(raw_arguments, dict):
        return raw_arguments
    if not isinstance(raw_arguments, str):
        return {}
    try:
        parsed = json.loads(raw_arguments)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def is_final_execute_sql(raw_arguments: Any, parsed_arguments: dict[str, Any]) -> bool:
    if parsed_arguments.get("is_final_query"):
        return True
    if not isinstance(raw_arguments, str):
        return False
    compact = raw_arguments.replace(" ", "").lower()
    return '"is_final_query":true' in compact


def final_answer_type(raw_arguments: Any, parsed_arguments: dict[str, Any]) -> str:
    answer_type = normalize_row_type(parsed_arguments.get("answer_type"))
    if answer_type in ROW_TYPE_CHOICES:
        return answer_type
    if not isinstance(raw_arguments, str):
        return ""

    compact = raw_arguments.replace(" ", "").lower()
    for candidate in ("sql", "clarification", "unanswerable"):
        if f'"answer_type":"{candidate}"' in compact:
            return candidate
    return ""


def inspect_conversation(conversation_file: str) -> dict[str, Any]:
    verification = {
        "terminal_tool_call": "",
        "saw_request_clarification": False,
        "saw_final_sql": False,
        "saw_report_unanswerable": False,
        "verification_error": "",
    }

    if not conversation_file:
        verification["verification_error"] = "No conversation file returned."
        return verification

    path = resolve_agent_path(conversation_file)
    if not path.exists():
        verification["verification_error"] = f"Conversation file not found: {conversation_file}"
        return verification

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        verification["verification_error"] = f"Could not read conversation JSON: {exc}"
        return verification

    messages = payload.get("messages")
    if not isinstance(messages, list):
        verification["verification_error"] = "Conversation JSON does not contain a valid 'messages' list."
        return verification

    terminal_events: list[str] = []

    for message in messages:
        if str(message.get("role", "")).lower() != "assistant":
            continue

        for tool_call in message.get("tool_calls") or []:
            function_info = tool_call.get("function") or {}
            function_name = function_info.get("name", "")
            raw_arguments = function_info.get("arguments")
            function_args = parse_tool_arguments(raw_arguments)

            if function_name == "request_clarification":
                verification["saw_request_clarification"] = True
                terminal_events.append(function_name)
            elif function_name == "report_unanswerable":
                verification["saw_report_unanswerable"] = True
                terminal_events.append(function_name)
            elif function_name == "final_answer":
                answer_type = final_answer_type(raw_arguments, function_args)
                if answer_type == "clarification":
                    verification["saw_request_clarification"] = True
                    terminal_events.append("final_answer:clarification")
                elif answer_type == "unanswerable":
                    verification["saw_report_unanswerable"] = True
                    terminal_events.append("final_answer:unanswerable")
                elif answer_type == "sql":
                    verification["saw_final_sql"] = True
                    terminal_events.append("final_answer:sql")
            elif function_name == "execute_sql" and is_final_execute_sql(raw_arguments, function_args):
                verification["saw_final_sql"] = True
                terminal_events.append(function_name)

    if terminal_events:
        verification["terminal_tool_call"] = terminal_events[-1]

    return verification


def verification_from_record(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "terminal_tool_call": str(record.get("terminal_tool_call") or ""),
        "saw_request_clarification": bool(record.get("saw_request_clarification", False)),
        "saw_final_sql": bool(record.get("saw_final_sql", False)),
        "saw_report_unanswerable": bool(record.get("saw_report_unanswerable", False)),
        "verification_error": str(record.get("verification_error") or ""),
    }


def inspect_or_reuse_verification(record: dict[str, Any]) -> dict[str, Any]:
    conversation_file = str(record.get("conversation_json") or record.get("conversation_file") or "")
    inspected = inspect_conversation(conversation_file)
    stored = verification_from_record(record)

    merged = inspected.copy()
    merged["saw_request_clarification"] = (
        inspected["saw_request_clarification"] or stored["saw_request_clarification"]
    )
    merged["saw_final_sql"] = inspected["saw_final_sql"] or stored["saw_final_sql"]
    merged["saw_report_unanswerable"] = (
        inspected["saw_report_unanswerable"] or stored["saw_report_unanswerable"]
    )
    if not merged["terminal_tool_call"] and stored["terminal_tool_call"]:
        merged["terminal_tool_call"] = stored["terminal_tool_call"]
    if inspected["verification_error"] and not stored["verification_error"]:
        return merged
    if stored["verification_error"] and not merged["verification_error"]:
        merged["verification_error"] = stored["verification_error"]
    return merged


def derive_model_category(status: str, verification: dict[str, Any]) -> str:
    terminal_tool_call = verification.get("terminal_tool_call", "")
    if terminal_tool_call == "request_clarification":
        return "clarification"
    if terminal_tool_call == "report_unanswerable":
        return "unanswerable"
    if terminal_tool_call == "execute_sql":
        return "sql"
    if terminal_tool_call == "final_answer:clarification":
        return "clarification"
    if terminal_tool_call == "final_answer:unanswerable":
        return "unanswerable"
    if terminal_tool_call == "final_answer:sql":
        return "sql"

    normalized_status = str(status or "").strip().lower()
    if normalized_status == "clarification_needed":
        return "clarification"
    if normalized_status == "unanswerable":
        return "unanswerable"
    if normalized_status == "success" or verification.get("saw_final_sql"):
        return "sql"
    return "error"


def run_agent_once(
    question: str,
    model_index: int,
    database: str,
    schema: str | None,
    max_iterations: int,
    agent_verbose: int,
) -> dict[str, Any]:
    status = "exception"
    generated_sql = ""
    rows_exported: int | str = ""
    message = ""
    error_msg = ""
    query_result_csv = ""
    conversation_file = ""
    attempts = 0
    rate_limit_retries = 0
    total_attempts = RATE_LIMIT_MAX_RETRIES + 1

    while attempts < total_attempts:
        attempts += 1
        try:
            result = question_to_sql(
                question,
                model_index=model_index,
                database=database,
                schema=schema,
                max_iterations=max_iterations,
                verbose=agent_verbose,
                strict_tool_errors=False,
            )
            status = str(result.get("status", "unknown"))
            generated_sql = str(result.get("sql_query", "") or "")
            rows_exported = result.get("rows_exported", "")
            message = str(result.get("message", result.get("error", "")) or "")
            error_msg = str(result.get("error", "") or "")
            query_result_csv = str(result.get("file_path", "") or "")
            conversation_file = str(result.get("conversation_file", "") or "")

            # Reset retry counter once the provider responds normally.
            rate_limit_retries = 0
            break
        except AgentToolError as exc:
            status = "tool_error"
            error_msg = str(exc)
            message = error_msg
            break
        except Exception as exc:
            error_msg = str(exc)
            message = error_msg

            if not is_rate_limit_error(exc):
                status = "exception"
                break

            status = "rate_limit"
            rate_limit_retries += 1
            if rate_limit_retries > RATE_LIMIT_MAX_RETRIES:
                print(
                    "Rate limit retries exhausted "
                    f"({RATE_LIMIT_MAX_RETRIES} retries, "
                    f"{RATE_LIMIT_RETRY_WAIT_SECONDS}s each)."
                )
                break

            print(
                "Rate limit from provider. "
                f"Waiting {RATE_LIMIT_RETRY_WAIT_SECONDS}s before retry "
                f"({rate_limit_retries}/{RATE_LIMIT_MAX_RETRIES})..."
            )
            time.sleep(RATE_LIMIT_RETRY_WAIT_SECONDS)

    return {
        "status": status,
        "generated_sql": generated_sql,
        "rows_exported": rows_exported,
        "message": message,
        "error_msg": error_msg,
        "query_result_csv": query_result_csv,
        "conversation_file": conversation_file,
        "attempts": attempts,
    }


def should_retry_semantic_attempt(row: dict[str, Any], evaluation: dict[str, Any]) -> bool:
    row_type = expected_row_type(row)
    if row_type == "sql":
        if not evaluation.get("gold_sql_executed"):
            return False
        return not bool(evaluation.get("relaxed_match"))
    if row_type in NON_SQL_ROW_TYPES:
        return not bool(evaluation.get("is_correct"))
    return False


def execute_sql_result(
    sql_text: str,
    database: str,
    schema: str | None,
    statement_timeout: str | None,
) -> dict[str, Any]:
    profile = load_database_profile(database)
    effective_schema = schema or profile.default_schema
    effective_timeout = statement_timeout or profile.statement_timeout
    sql_text = str(sql_text or "").strip()

    if not sql_text:
        return {
            "success": False,
            "error": "Empty SQL string.",
            "dataframe": None,
            "row_count": None,
            "columns": [],
        }

    conn = None
    try:
        conn = psycopg2.connect(
            **profile.connection,
            client_encoding=profile.client_encoding,
        )
        with conn.cursor() as cur:
            cur.execute(
                psycopg_sql.SQL("SET search_path TO {}, public;").format(
                    psycopg_sql.Identifier(effective_schema)
                )
            )
            cur.execute(
                psycopg_sql.SQL("SET statement_timeout TO {};").format(
                    psycopg_sql.Literal(effective_timeout)
                )
            )
            cur.execute(sql_text)

            if cur.description is None:
                return {
                    "success": False,
                    "error": "Query did not return a result set.",
                    "dataframe": None,
                    "row_count": None,
                    "columns": [],
                }

            columns = [desc[0] for desc in cur.description]
            rows = cur.fetchall()
            dataframe = pd.DataFrame(rows, columns=columns)
            return {
                "success": True,
                "error": "",
                "dataframe": dataframe,
                "row_count": int(len(dataframe)),
                "columns": columns,
            }
    except Exception as exc:
        return {
            "success": False,
            "error": str(exc),
            "dataframe": None,
            "row_count": None,
            "columns": [],
        }
    finally:
        if conn is not None:
            conn.close()


def evaluate_sql_pair(
    row: dict[str, Any],
    generated_sql: str,
    database: str,
    schema: str | None,
    statement_timeout: str | None,
) -> dict[str, Any]:
    gold_sql = expected_sql(row)
    gold = execute_sql_result(gold_sql, database, schema, statement_timeout)
    generated = execute_sql_result(generated_sql, database, schema, statement_timeout)

    order_matters = row_flag(row, "order_matters", False)
    num_column_matters = row_flag(row, "num_column_matters", True)
    num_row_matters = row_flag(row, "num_row_matters", True)

    strict = semantic_compare(
        gold["dataframe"],
        generated["dataframe"],
        order_matters=order_matters,
        num_column_matters=num_column_matters,
        num_row_matters=num_row_matters,
        strict=True,
    )
    relaxed = semantic_compare(
        gold["dataframe"],
        generated["dataframe"],
        order_matters=order_matters,
        num_column_matters=num_column_matters,
        num_row_matters=num_row_matters,
        strict=False,
    )

    return {
        "gold_sql_executed": gold["success"],
        "generated_sql_executed": generated["success"],
        "gold_sql_error": gold["error"],
        "generated_sql_error": generated["error"],
        "gold_row_count": gold["row_count"],
        "generated_row_count": generated["row_count"],
        "gold_columns": gold["columns"],
        "generated_columns": generated["columns"],
        "strict_match": bool(strict["match"]),
        "strict_details": strict.get("details", {}),
        "strict_reason": str((strict.get("details") or {}).get("reason", "")),
        "relaxed_match": bool(relaxed["match"]),
        "relaxed_details": relaxed.get("details", {}),
        "relaxed_reason": str((relaxed.get("details") or {}).get("reason", "")),
        "order_matters": order_matters,
        "num_column_matters": num_column_matters,
        "num_row_matters": num_row_matters,
    }


def evaluate_benchmark_response(
    row: dict[str, Any],
    partial: dict[str, Any],
    database: str,
    schema: str | None,
    statement_timeout: str | None,
    verification: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row_type = expected_row_type(row)
    effective_verification = verification or inspect_conversation(partial["conversation_file"])
    model_category = derive_model_category(partial["status"], effective_verification)

    evaluation = {
        "expected_row_type": row_type,
        "expected_status": expected_status_for_row(row),
        "model_category": model_category,
        "terminal_tool_call": effective_verification["terminal_tool_call"],
        "saw_request_clarification": effective_verification["saw_request_clarification"],
        "saw_final_sql": effective_verification["saw_final_sql"],
        "saw_report_unanswerable": effective_verification["saw_report_unanswerable"],
        "verification_error": effective_verification["verification_error"],
    }

    if row_type == "sql":
        sql_evaluation = evaluate_sql_pair(
            row=row,
            generated_sql=partial["generated_sql"],
            database=database,
            schema=schema,
            statement_timeout=statement_timeout,
        )
        evaluation.update(sql_evaluation)
        evaluation["is_correct"] = bool(sql_evaluation["relaxed_match"])
        return evaluation

    if row_type in NON_SQL_ROW_TYPES:
        evaluation["is_correct"] = model_category == row_type
        return evaluation

    evaluation["is_correct"] = False
    return evaluation


def build_record(
    row: dict[str, Any],
    partial: dict[str, Any],
    model_index: int,
    model_ref: str,
    database: str,
    schema: str | None,
    sql_timeout: str | None,
    elapsed_seconds: float,
    evaluation: dict[str, Any] | None = None,
    semantic_attempts_used: int = 1,
    selected_semantic_attempt: int = 1,
    provider_attempts_total: int | None = None,
    selected_attempt_elapsed_seconds: float | None = None,
    attempt_history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if evaluation is None:
        evaluation = evaluate_benchmark_response(
            row=row,
            partial=partial,
            database=database,
            schema=schema,
            statement_timeout=sql_timeout,
        )

    return {
        "id": row.get("id"),
        "benchmark_id": benchmark_id_for_row(row),
        "question": question_text(row),
        "pergunta": question_text(row),
        "expected_sql": expected_sql(row),
        "generated_sql": partial["generated_sql"],
        "status": partial["status"],
        "agent_status": partial["status"],
        "message": partial["message"],
        "error_msg": partial["error_msg"] or partial["message"],
        "difficulty": row.get("difficulty", row.get("dificuldade", "")),
        "dificuldade": row.get("dificuldade", row.get("difficulty", "")),
        "categories": row.get("categories", row.get("categorias", [])),
        "categorias": row.get("categorias", row.get("categories", [])),
        "requested_model": str(model_index),
        "resolved_model_index": model_index,
        "model_ref": model_ref,
        "database": database,
        "schema": schema,
        "rows_exported": partial["rows_exported"],
        "query_result_csv": to_relative(partial["query_result_csv"]),
        "conversation_json": to_relative(partial["conversation_file"]),
        "runner_attempts": partial["attempts"],
        "semantic_attempts_used": semantic_attempts_used,
        "selected_semantic_attempt": selected_semantic_attempt,
        "provider_attempts_total": provider_attempts_total
        if provider_attempts_total is not None
        else int(partial["attempts"]),
        "elapsed_seconds": round(elapsed_seconds, 3),
        "selected_attempt_elapsed_seconds": round(
            selected_attempt_elapsed_seconds if selected_attempt_elapsed_seconds is not None else elapsed_seconds,
            3,
        ),
        "evaluated_at": utc_now_iso(),
        "sql_timeout": sql_timeout or "",
        "attempt_history": attempt_history or [],
        **evaluation,
    }


def build_attempt_record(
    *,
    semantic_attempt: int,
    partial: dict[str, Any],
    evaluation: dict[str, Any],
    elapsed_seconds: float,
) -> dict[str, Any]:
    return {
        "semantic_attempt": semantic_attempt,
        "status": partial["status"],
        "generated_sql": partial["generated_sql"],
        "rows_exported": partial["rows_exported"],
        "message": partial["message"],
        "error_msg": partial["error_msg"],
        "query_result_csv": to_relative(partial["query_result_csv"]),
        "conversation_json": to_relative(partial["conversation_file"]),
        "provider_attempts": partial["attempts"],
        "elapsed_seconds": round(elapsed_seconds, 3),
        **evaluation,
    }


def compute_multi_sample_metrics(
    attempts: list[dict[str, Any]],
    metric_k: int,
) -> dict[str, Any]:
    correctness_by_attempt = [bool(attempt.get("is_correct")) for attempt in attempts[:metric_k]]
    attempts_considered = len(correctness_by_attempt)
    correct_attempts = sum(1 for is_correct in correctness_by_attempt if is_correct)
    first_correct_attempt = next(
        (index for index, is_correct in enumerate(correctness_by_attempt, start=1) if is_correct),
        None,
    )
    pass_at_1 = correctness_by_attempt[0] if correctness_by_attempt else False
    pass_at_k = correct_attempts > 0
    avg_at_k = (correct_attempts / attempts_considered) if attempts_considered else 0.0

    return {
        "metric_k": metric_k,
        "sample_count": attempts_considered,
        "correctness_by_attempt": correctness_by_attempt,
        "correct_attempts": correct_attempts,
        "first_correct_attempt": first_correct_attempt,
        "pass_at_1": pass_at_1,
        "pass_at_k": pass_at_k,
        f"pass_at_{metric_k}": pass_at_k,
        "avg_at_k": round(avg_at_k, 6),
        f"avg_at_{metric_k}": round(avg_at_k, 6),
    }


def evaluate_row_with_retries(
    row: dict[str, Any],
    *,
    model_index: int,
    model_ref: str,
    database: str,
    schema: str | None,
    sql_timeout: str | None,
    max_iterations: int,
    agent_verbose: int,
    max_semantic_attempts: int,
) -> dict[str, Any]:
    attempts: list[dict[str, Any]] = []
    total_provider_attempts = 0
    total_elapsed_seconds = 0.0
    row_type = expected_row_type(row)

    final_partial: dict[str, Any] | None = None
    final_evaluation: dict[str, Any] | None = None
    selected_attempt_elapsed_seconds = 0.0

    for semantic_attempt in range(1, max_semantic_attempts + 1):
        start = time.time()
        partial = run_agent_once(
            question=question_text(row),
            model_index=model_index,
            database=database,
            schema=schema,
            max_iterations=max_iterations,
            agent_verbose=agent_verbose,
        )
        attempt_elapsed_seconds = time.time() - start
        total_elapsed_seconds += attempt_elapsed_seconds
        total_provider_attempts += int(partial["attempts"])

        evaluation = evaluate_benchmark_response(
            row=row,
            partial=partial,
            database=database,
            schema=schema,
            statement_timeout=sql_timeout,
        )
        attempts.append(
            build_attempt_record(
                semantic_attempt=semantic_attempt,
                partial=partial,
                evaluation=evaluation,
                elapsed_seconds=attempt_elapsed_seconds,
            )
        )

        final_partial = partial
        final_evaluation = evaluation
        selected_attempt_elapsed_seconds = attempt_elapsed_seconds

        if not should_retry_semantic_attempt(row, evaluation):
            break

        if semantic_attempt < max_semantic_attempts:
            if row_type == "sql":
                retry_reason = "Relaxed match not reached"
            else:
                retry_reason = (
                    f"Expected {row_type}, got {evaluation.get('model_category', 'error')}"
                )
            print(
                f"[{benchmark_id_for_row(row)}] "
                f"{retry_reason} on semantic attempt "
                f"{semantic_attempt}/{max_semantic_attempts}. Retrying..."
            )

    assert final_partial is not None
    assert final_evaluation is not None

    return build_record(
        row=row,
        partial=final_partial,
        model_index=model_index,
        model_ref=model_ref,
        database=database,
        schema=schema,
        sql_timeout=sql_timeout,
        elapsed_seconds=total_elapsed_seconds,
        evaluation=final_evaluation,
        semantic_attempts_used=len(attempts),
        selected_semantic_attempt=len(attempts),
        provider_attempts_total=total_provider_attempts,
        selected_attempt_elapsed_seconds=selected_attempt_elapsed_seconds,
        attempt_history=attempts,
    )


def evaluate_row_fixed_samples(
    row: dict[str, Any],
    *,
    model_index: int,
    model_ref: str,
    database: str,
    schema: str | None,
    sql_timeout: str | None,
    max_iterations: int,
    agent_verbose: int,
    sample_count: int,
) -> dict[str, Any]:
    attempts: list[dict[str, Any]] = []
    total_provider_attempts = 0
    total_elapsed_seconds = 0.0

    final_partial: dict[str, Any] | None = None
    final_evaluation: dict[str, Any] | None = None
    selected_attempt_elapsed_seconds = 0.0

    for semantic_attempt in range(1, sample_count + 1):
        start = time.time()
        partial = run_agent_once(
            question=question_text(row),
            model_index=model_index,
            database=database,
            schema=schema,
            max_iterations=max_iterations,
            agent_verbose=agent_verbose,
        )
        attempt_elapsed_seconds = time.time() - start
        total_elapsed_seconds += attempt_elapsed_seconds
        total_provider_attempts += int(partial["attempts"])

        evaluation = evaluate_benchmark_response(
            row=row,
            partial=partial,
            database=database,
            schema=schema,
            statement_timeout=sql_timeout,
        )
        attempts.append(
            build_attempt_record(
                semantic_attempt=semantic_attempt,
                partial=partial,
                evaluation=evaluation,
                elapsed_seconds=attempt_elapsed_seconds,
            )
        )

        final_partial = partial
        final_evaluation = evaluation
        selected_attempt_elapsed_seconds = attempt_elapsed_seconds

    assert final_partial is not None
    assert final_evaluation is not None

    record = build_record(
        row=row,
        partial=final_partial,
        model_index=model_index,
        model_ref=model_ref,
        database=database,
        schema=schema,
        sql_timeout=sql_timeout,
        elapsed_seconds=total_elapsed_seconds,
        evaluation=final_evaluation,
        semantic_attempts_used=len(attempts),
        selected_semantic_attempt=len(attempts),
        provider_attempts_total=total_provider_attempts,
        selected_attempt_elapsed_seconds=selected_attempt_elapsed_seconds,
        attempt_history=attempts,
    )
    record["analysis_mode"] = "robust_multi_sample"
    record.update(compute_multi_sample_metrics(attempts, sample_count))
    return record


def rebuild_record_from_existing(
    row: dict[str, Any],
    existing_record: dict[str, Any],
    model_index: int,
    model_ref: str,
    database: str,
    schema: str | None,
    sql_timeout: str | None,
) -> dict[str, Any]:
    partial = {
        "status": str(existing_record.get("status") or existing_record.get("agent_status") or "").strip(),
        "message": str(existing_record.get("message") or "").strip(),
        "error_msg": str(existing_record.get("error_msg") or existing_record.get("message") or "").strip(),
        "generated_sql": str(existing_record.get("generated_sql") or "").strip(),
        "rows_exported": existing_record.get("rows_exported", ""),
        "query_result_csv": str(existing_record.get("query_result_csv") or "").strip(),
        "conversation_file": str(
            existing_record.get("conversation_json") or existing_record.get("conversation_file") or ""
        ).strip(),
        "attempts": int(existing_record.get("runner_attempts") or existing_record.get("attempts") or 1),
    }
    verification = inspect_or_reuse_verification(existing_record)
    evaluation = evaluate_benchmark_response(
        row=row,
        partial=partial,
        database=database,
        schema=schema,
        statement_timeout=sql_timeout,
        verification=verification,
    )
    elapsed_seconds = float(existing_record.get("elapsed_seconds") or 0.0)
    return build_record(
        row=row,
        partial=partial,
        model_index=model_index,
        model_ref=model_ref,
        database=database,
        schema=schema,
        sql_timeout=sql_timeout,
        elapsed_seconds=elapsed_seconds,
        evaluation=evaluation,
        semantic_attempts_used=int(existing_record.get("semantic_attempts_used") or 1),
        selected_semantic_attempt=int(existing_record.get("selected_semantic_attempt") or 1),
        provider_attempts_total=int(
            existing_record.get("provider_attempts_total")
            or existing_record.get("runner_attempts")
            or existing_record.get("attempts")
            or 1
        ),
        selected_attempt_elapsed_seconds=float(
            existing_record.get("selected_attempt_elapsed_seconds") or elapsed_seconds
        ),
        attempt_history=list(existing_record.get("attempt_history") or []),
    )


def compute_summary(
    records_by_id: dict[str, dict[str, Any]],
    selected_rows: list[dict[str, Any]],
    dataset_rows: list[dict[str, Any]],
    dataset_path: Path,
    results_path: Path,
    summary_path: Path,
    database: str,
    schema: str | None,
    model_ref: str,
    model_index: int,
    sql_timeout: str | None,
    eval_scope: str,
    max_semantic_attempts: int,
) -> dict[str, Any]:
    ordered_pairs = [
        (row, records_by_id[benchmark_id_for_row(row)])
        for row in selected_rows
        if benchmark_id_for_row(row) in records_by_id
    ]
    ordered_records = [record for _, record in ordered_pairs]

    dataset_row_type_counts = Counter(expected_row_type(row) for row in dataset_rows)
    selected_row_type_counts = Counter(expected_row_type(row) for row in selected_rows)
    skipped_row_type_counts = dataset_row_type_counts - selected_row_type_counts

    total_selected_rows = len(selected_rows)
    processed_selected_rows = len(ordered_pairs)
    remaining_selected_rows = total_selected_rows - processed_selected_rows

    sql_pairs = [(row, record) for row, record in ordered_pairs if expected_row_type(row) == "sql"]
    non_sql_pairs = [
        (row, record) for row, record in ordered_pairs if expected_row_type(row) in NON_SQL_ROW_TYPES
    ]
    clarification_pairs = [
        (row, record) for row, record in ordered_pairs if expected_row_type(row) == "clarification"
    ]
    unanswerable_pairs = [
        (row, record) for row, record in ordered_pairs if expected_row_type(row) == "unanswerable"
    ]

    total_sql_rows = selected_row_type_counts.get("sql", 0)
    processed_sql_rows = len(sql_pairs)
    remaining_sql_rows = total_sql_rows - processed_sql_rows
    total_non_sql_rows = selected_row_type_counts.get("clarification", 0) + selected_row_type_counts.get(
        "unanswerable", 0
    )
    processed_non_sql_rows = len(non_sql_pairs)
    remaining_non_sql_rows = total_non_sql_rows - processed_non_sql_rows

    strict_correct = sum(1 for _, record in sql_pairs if record.get("strict_match") is True)
    relaxed_correct = sum(1 for _, record in sql_pairs if record.get("relaxed_match") is True)
    gold_exec_failures = sum(1 for _, record in sql_pairs if not record.get("gold_sql_executed"))
    generated_exec_failures = sum(1 for _, record in sql_pairs if not record.get("generated_sql_executed"))
    non_sql_correct = sum(1 for _, record in non_sql_pairs if record.get("is_correct"))
    clarification_correct = sum(1 for _, record in clarification_pairs if record.get("is_correct"))
    unanswerable_correct = sum(1 for _, record in unanswerable_pairs if record.get("is_correct"))
    overall_correct = relaxed_correct + non_sql_correct

    status_counts = Counter(str(record.get("status", "unknown")) for record in ordered_records)
    semantic_attempts = sum(int(record.get("semantic_attempts_used") or 1) for record in ordered_records)
    retried_questions = sum(
        1 for record in ordered_records if int(record.get("semantic_attempts_used") or 1) > 1
    )
    provider_attempts_total = sum(
        int(record.get("provider_attempts_total") or record.get("runner_attempts") or 1)
        for record in ordered_records
    )

    return {
        "updated_at": utc_now_iso(),
        "dataset_path": str(dataset_path),
        "results_path": str(results_path),
        "summary_path": str(summary_path),
        "database": database,
        "schema": schema,
        "sql_timeout": sql_timeout or "",
        "evaluation_scope": eval_scope,
        "model_ref": model_ref,
        "resolved_model_index": model_index,
        "max_semantic_attempts": max_semantic_attempts,
        "total_dataset_rows": len(dataset_rows),
        "dataset_row_type_counts": dict(dataset_row_type_counts),
        "selected_row_type_counts": dict(selected_row_type_counts),
        "skipped_row_type_counts": dict(skipped_row_type_counts),
        "total_selected_rows": total_selected_rows,
        "processed_selected_rows": processed_selected_rows,
        "remaining_selected_rows": remaining_selected_rows,
        "skipped_non_sql_rows": skipped_row_type_counts.get("clarification", 0)
        + skipped_row_type_counts.get("unanswerable", 0),
        "total_sql_rows": total_sql_rows,
        "processed_sql_rows": processed_sql_rows,
        "remaining_sql_rows": remaining_sql_rows,
        "strict_correct": strict_correct,
        "strict_accuracy": strict_correct / processed_sql_rows if processed_sql_rows else 0.0,
        "relaxed_correct": relaxed_correct,
        "relaxed_accuracy": relaxed_correct / processed_sql_rows if processed_sql_rows else 0.0,
        "total_non_sql_rows": total_non_sql_rows,
        "processed_non_sql_rows": processed_non_sql_rows,
        "remaining_non_sql_rows": remaining_non_sql_rows,
        "non_sql_correct": non_sql_correct,
        "non_sql_accuracy": non_sql_correct / processed_non_sql_rows if processed_non_sql_rows else 0.0,
        "clarification_total": selected_row_type_counts.get("clarification", 0),
        "clarification_correct": clarification_correct,
        "clarification_accuracy": clarification_correct / len(clarification_pairs) if clarification_pairs else 0.0,
        "unanswerable_total": selected_row_type_counts.get("unanswerable", 0),
        "unanswerable_correct": unanswerable_correct,
        "unanswerable_accuracy": unanswerable_correct / len(unanswerable_pairs)
        if unanswerable_pairs
        else 0.0,
        "overall_correct": overall_correct,
        "overall_accuracy": overall_correct / processed_selected_rows if processed_selected_rows else 0.0,
        "gold_sql_execution_failures": gold_exec_failures,
        "generated_sql_execution_failures": generated_exec_failures,
        "retried_questions": retried_questions,
        "total_semantic_attempts": semantic_attempts,
        "average_semantic_attempts": round(semantic_attempts / processed_selected_rows, 3)
        if processed_selected_rows
        else 0.0,
        "total_provider_attempts": provider_attempts_total,
        "average_provider_attempts": round(provider_attempts_total / processed_selected_rows, 3)
        if processed_selected_rows
        else 0.0,
        "status_counts": dict(status_counts),
    }


def _subset_multi_sample_metrics(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
    metric_k: int,
) -> dict[str, float | int]:
    pass_at_1_correct = sum(1 for _, record in pairs if bool(record.get("pass_at_1")))
    pass_at_k_correct = sum(
        1 for _, record in pairs if bool(record.get(f"pass_at_{metric_k}", record.get("pass_at_k")))
    )
    avg_at_k_sum = sum(
        float(record.get(f"avg_at_{metric_k}", record.get("avg_at_k", 0.0)) or 0.0)
        for _, record in pairs
    )
    total = len(pairs)

    return {
        "total": total,
        "pass_at_1_correct": pass_at_1_correct,
        "pass_at_1_accuracy": pass_at_1_correct / total if total else 0.0,
        "pass_at_k_correct": pass_at_k_correct,
        "pass_at_k_accuracy": pass_at_k_correct / total if total else 0.0,
        "avg_at_k_sum": round(avg_at_k_sum, 6),
        "avg_at_k_accuracy": round(avg_at_k_sum / total, 6) if total else 0.0,
    }


def compute_multi_sample_summary(
    records_by_id: dict[str, dict[str, Any]],
    selected_rows: list[dict[str, Any]],
    dataset_rows: list[dict[str, Any]],
    dataset_path: Path,
    results_path: Path,
    summary_path: Path,
    database: str,
    schema: str | None,
    model_ref: str,
    model_index: int,
    sql_timeout: str | None,
    eval_scope: str,
    metric_k: int,
) -> dict[str, Any]:
    ordered_pairs = [
        (row, records_by_id[benchmark_id_for_row(row)])
        for row in selected_rows
        if benchmark_id_for_row(row) in records_by_id
    ]
    ordered_records = [record for _, record in ordered_pairs]

    dataset_row_type_counts = Counter(expected_row_type(row) for row in dataset_rows)
    selected_row_type_counts = Counter(expected_row_type(row) for row in selected_rows)
    skipped_row_type_counts = dataset_row_type_counts - selected_row_type_counts

    total_selected_rows = len(selected_rows)
    processed_selected_rows = len(ordered_pairs)
    remaining_selected_rows = total_selected_rows - processed_selected_rows

    sql_pairs = [(row, record) for row, record in ordered_pairs if expected_row_type(row) == "sql"]
    non_sql_pairs = [
        (row, record) for row, record in ordered_pairs if expected_row_type(row) in NON_SQL_ROW_TYPES
    ]
    clarification_pairs = [
        (row, record) for row, record in ordered_pairs if expected_row_type(row) == "clarification"
    ]
    unanswerable_pairs = [
        (row, record) for row, record in ordered_pairs if expected_row_type(row) == "unanswerable"
    ]

    overall_metrics = _subset_multi_sample_metrics(ordered_pairs, metric_k)
    sql_metrics = _subset_multi_sample_metrics(sql_pairs, metric_k)
    non_sql_metrics = _subset_multi_sample_metrics(non_sql_pairs, metric_k)
    clarification_metrics = _subset_multi_sample_metrics(clarification_pairs, metric_k)
    unanswerable_metrics = _subset_multi_sample_metrics(unanswerable_pairs, metric_k)

    total_sql_rows = selected_row_type_counts.get("sql", 0)
    processed_sql_rows = len(sql_pairs)
    remaining_sql_rows = total_sql_rows - processed_sql_rows
    total_non_sql_rows = selected_row_type_counts.get("clarification", 0) + selected_row_type_counts.get(
        "unanswerable", 0
    )
    processed_non_sql_rows = len(non_sql_pairs)
    remaining_non_sql_rows = total_non_sql_rows - processed_non_sql_rows

    sample_counts = [
        int(record.get("sample_count") or len(record.get("attempt_history") or []) or 0)
        for record in ordered_records
    ]
    total_samples_collected = sum(sample_counts)
    provider_attempts_total = sum(
        int(record.get("provider_attempts_total") or record.get("runner_attempts") or 1)
        for record in ordered_records
    )
    status_counts = Counter(str(record.get("status", "unknown")) for record in ordered_records)

    summary: dict[str, Any] = {
        "updated_at": utc_now_iso(),
        "analysis_mode": "robust_multi_sample",
        "metric_k": metric_k,
        "dataset_path": str(dataset_path),
        "results_path": str(results_path),
        "summary_path": str(summary_path),
        "database": database,
        "schema": schema,
        "sql_timeout": sql_timeout or "",
        "evaluation_scope": eval_scope,
        "model_ref": model_ref,
        "resolved_model_index": model_index,
        "total_dataset_rows": len(dataset_rows),
        "dataset_row_type_counts": dict(dataset_row_type_counts),
        "selected_row_type_counts": dict(selected_row_type_counts),
        "skipped_row_type_counts": dict(skipped_row_type_counts),
        "total_selected_rows": total_selected_rows,
        "processed_selected_rows": processed_selected_rows,
        "remaining_selected_rows": remaining_selected_rows,
        "total_sql_rows": total_sql_rows,
        "processed_sql_rows": processed_sql_rows,
        "remaining_sql_rows": remaining_sql_rows,
        "total_non_sql_rows": total_non_sql_rows,
        "processed_non_sql_rows": processed_non_sql_rows,
        "remaining_non_sql_rows": remaining_non_sql_rows,
        "clarification_total": selected_row_type_counts.get("clarification", 0),
        "unanswerable_total": selected_row_type_counts.get("unanswerable", 0),
        "total_samples_collected": total_samples_collected,
        "average_samples_per_question": round(total_samples_collected / processed_selected_rows, 3)
        if processed_selected_rows
        else 0.0,
        "total_provider_attempts": provider_attempts_total,
        "average_provider_attempts": round(provider_attempts_total / processed_selected_rows, 3)
        if processed_selected_rows
        else 0.0,
        "status_counts": dict(status_counts),
        "completed": processed_selected_rows == total_selected_rows,
    }

    summary.update(
        {
            "pass_at_1_correct": int(overall_metrics["pass_at_1_correct"]),
            "pass_at_1_accuracy": float(overall_metrics["pass_at_1_accuracy"]),
            "pass_at_k_correct": int(overall_metrics["pass_at_k_correct"]),
            "pass_at_k_accuracy": float(overall_metrics["pass_at_k_accuracy"]),
            "avg_at_k_sum": float(overall_metrics["avg_at_k_sum"]),
            "avg_at_k_accuracy": float(overall_metrics["avg_at_k_accuracy"]),
            "pass_at_1": float(overall_metrics["pass_at_1_accuracy"]),
            "pass_at_k": float(overall_metrics["pass_at_k_accuracy"]),
            "avg_at_k": float(overall_metrics["avg_at_k_accuracy"]),
            f"pass_at_{metric_k}_correct": int(overall_metrics["pass_at_k_correct"]),
            f"pass_at_{metric_k}_accuracy": float(overall_metrics["pass_at_k_accuracy"]),
            f"avg_at_{metric_k}_sum": float(overall_metrics["avg_at_k_sum"]),
            f"avg_at_{metric_k}_accuracy": float(overall_metrics["avg_at_k_accuracy"]),
            f"pass_at_{metric_k}": float(overall_metrics["pass_at_k_accuracy"]),
            f"avg_at_{metric_k}": float(overall_metrics["avg_at_k_accuracy"]),
        }
    )

    summary.update(
        {
            "sql_pass_at_1_accuracy": float(sql_metrics["pass_at_1_accuracy"]),
            "sql_pass_at_k_accuracy": float(sql_metrics["pass_at_k_accuracy"]),
            "sql_avg_at_k_accuracy": float(sql_metrics["avg_at_k_accuracy"]),
            f"sql_pass_at_{metric_k}_accuracy": float(sql_metrics["pass_at_k_accuracy"]),
            f"sql_avg_at_{metric_k}_accuracy": float(sql_metrics["avg_at_k_accuracy"]),
            "non_sql_pass_at_1_accuracy": float(non_sql_metrics["pass_at_1_accuracy"]),
            "non_sql_pass_at_k_accuracy": float(non_sql_metrics["pass_at_k_accuracy"]),
            "non_sql_avg_at_k_accuracy": float(non_sql_metrics["avg_at_k_accuracy"]),
            f"non_sql_pass_at_{metric_k}_accuracy": float(non_sql_metrics["pass_at_k_accuracy"]),
            f"non_sql_avg_at_{metric_k}_accuracy": float(non_sql_metrics["avg_at_k_accuracy"]),
            "clarification_pass_at_1_accuracy": float(clarification_metrics["pass_at_1_accuracy"]),
            "clarification_pass_at_k_accuracy": float(clarification_metrics["pass_at_k_accuracy"]),
            "clarification_avg_at_k_accuracy": float(clarification_metrics["avg_at_k_accuracy"]),
            f"clarification_pass_at_{metric_k}_accuracy": float(clarification_metrics["pass_at_k_accuracy"]),
            f"clarification_avg_at_{metric_k}_accuracy": float(clarification_metrics["avg_at_k_accuracy"]),
            "unanswerable_pass_at_1_accuracy": float(unanswerable_metrics["pass_at_1_accuracy"]),
            "unanswerable_pass_at_k_accuracy": float(unanswerable_metrics["pass_at_k_accuracy"]),
            "unanswerable_avg_at_k_accuracy": float(unanswerable_metrics["avg_at_k_accuracy"]),
            f"unanswerable_pass_at_{metric_k}_accuracy": float(unanswerable_metrics["pass_at_k_accuracy"]),
            f"unanswerable_avg_at_{metric_k}_accuracy": float(unanswerable_metrics["avg_at_k_accuracy"]),
        }
    )

    return summary


def print_row_header(
    row: dict[str, Any],
    row_position: int,
    total_rows: int,
    model_ref: str,
) -> None:
    row_type = expected_row_type(row)
    print("\n" + "=" * 100)
    print(f"[{row_position}/{total_rows}] {benchmark_id_for_row(row)}")
    print(f"Question: {question_text(row)}")
    print(f"Expected row type: {row_type}")
    if row_type == "sql":
        print(
            "Flags: "
            f"order_matters={row_flag(row, 'order_matters', False)} | "
            f"num_column_matters={row_flag(row, 'num_column_matters', True)} | "
            f"num_row_matters={row_flag(row, 'num_row_matters', True)}"
        )
    print(f"Model: {model_ref}")


def print_row_result(
    row: dict[str, Any],
    record: dict[str, Any],
    summary: dict[str, Any],
    row_position: int,
    total_rows: int,
) -> None:
    row_type = expected_row_type(row)
    print(
        "Result: "
        f"status={record.get('status')} | "
        f"expected={row_type} | "
        f"predicted={record.get('model_category', 'unknown')} | "
        f"correct={record.get('is_correct')} | "
        f"semantic_attempts={record.get('semantic_attempts_used', 1)} | "
        f"time={record.get('elapsed_seconds')}s"
    )
    if record.get("generated_sql"):
        print(f"Generated SQL: {truncate_text(record.get('generated_sql'), 420)}")
    else:
        print("Generated SQL: <empty>")

    if row_type == "sql":
        print(
            "Execution: "
            f"gold_ok={record.get('gold_sql_executed')} | "
            f"gen_ok={record.get('generated_sql_executed')} | "
            f"gold_rows={record.get('gold_row_count')} | "
            f"gen_rows={record.get('generated_row_count')} | "
            f"gold_cols={len(record.get('gold_columns') or [])} | "
            f"gen_cols={len(record.get('generated_columns') or [])}"
        )
        if not record.get("strict_match"):
            print(
                "Strict detail: "
                f"{truncate_text(json.dumps(record.get('strict_details') or {}, ensure_ascii=False), 260)}"
            )
        if not record.get("relaxed_match"):
            print(
                "Relaxed detail: "
                f"{truncate_text(json.dumps(record.get('relaxed_details') or {}, ensure_ascii=False), 260)}"
            )
        if record.get("generated_sql_error"):
            print(f"Generated SQL error: {truncate_text(record.get('generated_sql_error'), 260)}")
        if record.get("gold_sql_error"):
            print(f"Gold SQL error: {truncate_text(record.get('gold_sql_error'), 260)}")
    else:
        print(
            "Verification: "
            f"terminal={record.get('terminal_tool_call') or '<none>'} | "
            f"saw_clarification={record.get('saw_request_clarification')} | "
            f"saw_unanswerable={record.get('saw_report_unanswerable')} | "
            f"saw_final_sql={record.get('saw_final_sql')}"
        )

    if record.get("error_msg"):
        print(f"Agent error: {truncate_text(record.get('error_msg'), 260)}")
    if record.get("verification_error"):
        print(f"Verification error: {truncate_text(record.get('verification_error'), 260)}")

    print(
        "Running metrics: "
        f"overall={summary['overall_correct']}/{summary['processed_selected_rows']} ({pct(summary['overall_accuracy'])}) | "
        f"sql_relaxed={summary['relaxed_correct']}/{summary['processed_sql_rows']} ({pct(summary['relaxed_accuracy'])}) | "
        f"non_sql={summary['non_sql_correct']}/{summary['processed_non_sql_rows']} ({pct(summary['non_sql_accuracy'])}) | "
        f"avg_attempts={summary.get('average_semantic_attempts', 0.0)} | "
        f"remaining={summary['remaining_selected_rows']} | "
        f"progress={row_position}/{total_rows}"
    )


def print_final_summary(summary: dict[str, Any], results_path: Path, summary_path: Path) -> None:
    print("\n" + "=" * 100)
    print("FINAL BENCHMARK SUMMARY")
    print("=" * 100)
    print(f"Evaluation scope: {summary['evaluation_scope']}")
    print(
        f"Processed {summary['processed_selected_rows']}/{summary['total_selected_rows']} selected rows "
        f"from {summary['total_dataset_rows']} dataset rows"
    )
    print(f"Dataset row types: {summary['dataset_row_type_counts']}")
    print(f"Selected row types: {summary['selected_row_type_counts']}")
    if summary.get("skipped_row_type_counts"):
        print(f"Skipped row types: {summary['skipped_row_type_counts']}")
    print(
        f"Overall: {summary['overall_correct']}/{summary['processed_selected_rows']} "
        f"({pct(summary['overall_accuracy'])})"
    )
    if summary["total_sql_rows"]:
        print(
            f"Strict SQL : {summary['strict_correct']}/{summary['processed_sql_rows']} "
            f"({pct(summary['strict_accuracy'])})"
        )
        print(
            f"Relaxed SQL: {summary['relaxed_correct']}/{summary['processed_sql_rows']} "
            f"({pct(summary['relaxed_accuracy'])})"
        )
    if summary["total_non_sql_rows"]:
        print(
            f"Non-SQL    : {summary['non_sql_correct']}/{summary['processed_non_sql_rows']} "
            f"({pct(summary['non_sql_accuracy'])})"
        )
        print(
            "Breakdown  : "
            f"clarification={summary['clarification_correct']}/{summary['clarification_total']} "
            f"({pct(summary['clarification_accuracy'])}) | "
            f"unanswerable={summary['unanswerable_correct']}/{summary['unanswerable_total']} "
            f"({pct(summary['unanswerable_accuracy'])})"
        )
    print(
        f"Semantic attempts: total={summary.get('total_semantic_attempts', 0)} | "
        f"avg={summary.get('average_semantic_attempts', 0.0)} | "
        f"retried_questions={summary.get('retried_questions', 0)} | "
        f"pass@{summary.get('max_semantic_attempts', 1)}"
    )
    print(
        f"Execution failures: gold={summary['gold_sql_execution_failures']} | "
        f"generated={summary['generated_sql_execution_failures']}"
    )
    print(f"Status counts: {summary['status_counts']}")
    print(f"Results JSON: {results_path}")
    print(f"Summary JSON: {summary_path}")
    print("=" * 100)


def print_multi_sample_row_result(
    record: dict[str, Any],
    summary: dict[str, Any],
    row_position: int,
    total_rows: int,
) -> None:
    metric_k = int(record.get("metric_k") or len(record.get("attempt_history") or []) or 1)
    attempts = list(record.get("attempt_history") or [])
    first_attempt = attempts[0] if attempts else {}
    last_attempt = attempts[-1] if attempts else {}

    print(
        "Result: "
        f"pass@1={record.get('pass_at_1')} | "
        f"pass@{metric_k}={record.get(f'pass_at_{metric_k}', record.get('pass_at_k'))} | "
        f"avg@{metric_k}={pct(float(record.get(f'avg_at_{metric_k}', record.get('avg_at_k', 0.0)) or 0.0))} | "
        f"correct_attempts={record.get('correct_attempts', 0)}/{metric_k} | "
        f"time={record.get('elapsed_seconds')}s"
    )
    print(
        "Attempts: "
        f"first_status={first_attempt.get('status', '<none>')} | "
        f"first_correct={first_attempt.get('is_correct', False)} | "
        f"last_status={last_attempt.get('status', '<none>')} | "
        f"last_correct={last_attempt.get('is_correct', False)} | "
        f"first_correct_attempt={record.get('first_correct_attempt') or '<none>'}"
    )

    print(
        "Running run metrics: "
        f"Pass@1={summary['pass_at_1_correct']}/{summary['processed_selected_rows']} ({pct(summary['pass_at_1'])}) | "
        f"Pass@{metric_k}={summary[f'pass_at_{metric_k}_correct']}/{summary['processed_selected_rows']} "
        f"({pct(summary[f'pass_at_{metric_k}'])}) | "
        f"Avg@{metric_k}={pct(summary[f'avg_at_{metric_k}'])} | "
        f"remaining={summary['remaining_selected_rows']} | "
        f"progress={row_position}/{total_rows}"
    )


def print_multi_sample_summary(
    summary: dict[str, Any],
    results_path: Path,
    summary_path: Path,
) -> None:
    metric_k = int(summary.get("metric_k") or 1)

    print("\n" + "=" * 100)
    print("ROBUST BENCHMARK SUMMARY")
    print("=" * 100)
    print(f"Evaluation scope: {summary['evaluation_scope']}")
    print(
        f"Processed {summary['processed_selected_rows']}/{summary['total_selected_rows']} selected rows "
        f"from {summary['total_dataset_rows']} dataset rows"
    )
    print(f"Dataset row types: {summary['dataset_row_type_counts']}")
    print(f"Selected row types: {summary['selected_row_type_counts']}")
    if summary.get("skipped_row_type_counts"):
        print(f"Skipped row types: {summary['skipped_row_type_counts']}")
    print(
        f"Pass@1 : {summary['pass_at_1_correct']}/{summary['processed_selected_rows']} "
        f"({pct(summary['pass_at_1'])})"
    )
    print(
        f"Pass@{metric_k}: {summary[f'pass_at_{metric_k}_correct']}/{summary['processed_selected_rows']} "
        f"({pct(summary[f'pass_at_{metric_k}'])})"
    )
    print(f"Avg@{metric_k} : {pct(summary[f'avg_at_{metric_k}'])}")
    print(
        f"Samples: total={summary['total_samples_collected']} | "
        f"avg_per_question={summary['average_samples_per_question']} | "
        f"provider_attempts={summary['total_provider_attempts']}"
    )
    print(f"Status counts: {summary['status_counts']}")
    print(f"Results JSON: {results_path}")
    print(f"Summary JSON: {summary_path}")
    print("=" * 100)


def run_robust_analysis(
    *,
    args: argparse.Namespace,
    dataset_path: Path,
    dataset_rows: list[dict[str, Any]],
    selected_rows: list[dict[str, Any]],
    model_index: int,
    model_ref: str,
    results_path: Path,
    summary_path: Path,
) -> None:
    if args.rescore_existing:
        raise ValueError("--rescore-existing is not supported in --analysis-mode robust.")

    dataset_row_type_counts = Counter(expected_row_type(row) for row in dataset_rows)
    selected_row_type_counts = Counter(expected_row_type(row) for row in selected_rows)
    row_positions = {
        benchmark_id_for_row(row): index
        for index, row in enumerate(selected_rows, start=1)
    }
    existing_results = {} if args.rerun_existing else load_results_map(results_path)
    existing_completed = set(existing_results.keys())
    pending_rows = [
        row for row in selected_rows if benchmark_id_for_row(row) not in existing_completed
    ]

    print(f"Dataset: {dataset_path}")
    print(f"Total rows in dataset: {len(dataset_rows)}")
    print(f"Evaluation scope: {args.eval_scope}")
    print(f"Dataset row types: {dict(dataset_row_type_counts)}")
    print(f"Selected row types: {dict(selected_row_type_counts)}")
    print(f"Rows to evaluate: {len(selected_rows)}")
    print(f"Model: {model_ref}")
    print(
        "Robust mode: "
        f"{args.samples_per_question} sample(s) per question "
        f"-> Pass@1, Pass@{args.samples_per_question}, Avg@{args.samples_per_question}"
    )
    print(f"Results JSON: {results_path}")
    print(f"Summary JSON: {summary_path}")
    if existing_completed and not args.rerun_existing:
        print(f"Resuming with {len(existing_completed)} already saved rows.")
    print(f"Pending rows now: {len(pending_rows)}")

    summary = compute_multi_sample_summary(
        existing_results,
        selected_rows,
        dataset_rows,
        dataset_path,
        results_path,
        summary_path,
        args.database,
        args.schema,
        model_ref,
        model_index,
        args.sql_timeout,
        args.eval_scope,
        args.samples_per_question,
    )
    save_json(ordered_results(existing_results, selected_rows), results_path)
    save_json(summary, summary_path)

    try:
        for row in pending_rows:
            benchmark_id = benchmark_id_for_row(row)
            row_position = row_positions[benchmark_id]
            print(
                f"\nROW {row_position}/{len(selected_rows)} | "
                f"samples={args.samples_per_question}"
            )
            print_row_header(row, row_position, len(selected_rows), model_ref)

            record = evaluate_row_fixed_samples(
                row=row,
                model_index=model_index,
                model_ref=model_ref,
                database=args.database,
                schema=args.schema,
                sql_timeout=args.sql_timeout,
                max_iterations=args.max_iterations,
                agent_verbose=args.agent_verbose,
                sample_count=args.samples_per_question,
            )

            existing_results[benchmark_id] = record
            save_json(ordered_results(existing_results, selected_rows), results_path)

            summary = compute_multi_sample_summary(
                existing_results,
                selected_rows,
                dataset_rows,
                dataset_path,
                results_path,
                summary_path,
                args.database,
                args.schema,
                model_ref,
                model_index,
                args.sql_timeout,
                args.eval_scope,
                args.samples_per_question,
            )
            save_json(summary, summary_path)
            print_multi_sample_row_result(
                record,
                summary,
                row_position,
                len(selected_rows),
            )

    except KeyboardInterrupt:
        print("\nInterrupted by user. Completed rows were already saved and can be resumed later.")

    final_summary = compute_multi_sample_summary(
        existing_results,
        selected_rows,
        dataset_rows,
        dataset_path,
        results_path,
        summary_path,
        args.database,
        args.schema,
        model_ref,
        model_index,
        args.sql_timeout,
        args.eval_scope,
        args.samples_per_question,
    )
    save_json(ordered_results(existing_results, selected_rows), results_path)
    save_json(final_summary, summary_path)
    print_multi_sample_summary(final_summary, results_path, summary_path)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate benchmark rows in real time. SQL rows are scored by executing the gold and generated SQL, "
            "while clarification/unanswerable rows are verified from the agent's terminal action."
        )
    )
    parser.add_argument("--database", "-d", default=DEFAULT_DATABASE, help="Database profile name.")
    parser.add_argument("--schema", "-s", default=None, help="Optional schema override.")
    parser.add_argument("--dataset", help=f"Benchmark JSON path. Defaults to {DEFAULT_DATASET_NAME} when present.")
    parser.add_argument("--results-json", help="Optional resumable results JSON path.")
    parser.add_argument("--summary-json", help="Optional summary JSON path.")
    parser.add_argument(
        "--analysis-mode",
        choices=["standard", "robust"],
        default="standard",
        help=(
            "Evaluation mode. 'standard' keeps the current early-stop pass@N flow. "
            "'robust' collects a fixed number of samples per question to report Avg@K, Pass@K, and Pass@1."
        ),
    )
    parser.add_argument(
        "--eval-scope",
        choices=["sql", "non_sql", "all"],
        default="sql",
        help="Evaluate only SQL rows (default), only clarification/unanswerable rows, or all benchmark rows.",
    )
    parser.add_argument(
        "--model",
        "-m",
        default="0",
        help="Model index or provider/model name from models.yaml.",
    )
    parser.add_argument(
        "--max-iterations",
        type=int,
        default=25,
        help="Maximum agent iterations for each question.",
    )
    parser.add_argument(
        "--max-semantic-attempts",
        type=int,
        default=MAX_SEMANTIC_ATTEMPTS,
        help="Maximum full question retries. Stops early when relaxed scoring becomes correct.",
    )
    parser.add_argument(
        "--samples-per-question",
        type=int,
        default=5,
        help="Number of model runs collected per question in robust mode.",
    )
    parser.add_argument(
        "--agent-verbose",
        type=int,
        choices=[0, 1, 2],
        default=2,
        help="Verbosity passed to question_to_sql. Default 2 to show live progress.",
    )
    parser.add_argument(
        "--sql-timeout",
        default=None,
        help="Optional Postgres statement_timeout for SQL execution scoring.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Run only the first N selected rows from the dataset.",
    )
    parser.add_argument(
        "--rerun-existing",
        action="store_true",
        help="Re-run rows even if they already exist in the results JSON.",
    )
    parser.add_argument(
        "--rescore-existing",
        action="store_true",
        help="Recompute saved row evaluations without calling the model again.",
    )
    parser.add_argument("--list-models", action="store_true", help="List available models from models.yaml and exit.")
    parser.add_argument("--list-databases", action="store_true", help="List available database profiles and exit.")
    args = parser.parse_args()

    if args.list_databases:
        for name in available_database_names():
            print(name)
        return

    models = _load_models()
    if args.list_models:
        for index, model in enumerate(models):
            print(f"{index}: {model['provider']}/{model['model_name']}")
        return

    if not models:
        raise ValueError(f"No models configured in {MODELS_CONFIG_PATH}")
    if args.samples_per_question < 1:
        raise ValueError("--samples-per-question must be at least 1.")

    model_index = _resolve_model_index(str(args.model), models)
    model_ref = _model_ref(model_index, models)
    model_slug = _model_slug(model_index, models)

    profile = load_database_profile(args.database)
    dataset_path = Path(args.dataset) if args.dataset else default_dataset_path(profile)
    dataset_rows = load_json_list(dataset_path)
    selected_rows = [row for row in dataset_rows if should_include_row(row, args.eval_scope)]
    dataset_row_type_counts = Counter(expected_row_type(row) for row in dataset_rows)

    if args.limit is not None:
        selected_rows = selected_rows[: args.limit]
    selected_row_type_counts = Counter(expected_row_type(row) for row in selected_rows)

    scope_suffix = "" if args.eval_scope == "sql" else f"_{args.eval_scope}"
    if args.analysis_mode == "robust":
        default_prefix = (
            f"sql_eval_{args.database}_{dataset_path.stem}_{model_slug}"
            f"_robust_k{args.samples_per_question}{scope_suffix}"
        )
    else:
        pass_suffix = f"_pass{args.max_semantic_attempts}" if args.max_semantic_attempts > 1 else ""
        default_prefix = f"sql_eval_{args.database}_{dataset_path.stem}_{model_slug}{pass_suffix}{scope_suffix}"
    default_results_path, default_summary_path = default_output_paths(args.database, default_prefix)
    results_path = Path(args.results_json) if args.results_json else default_results_path
    summary_path = Path(args.summary_json) if args.summary_json else default_summary_path

    if args.analysis_mode == "robust":
        run_robust_analysis(
            args=args,
            dataset_path=dataset_path,
            dataset_rows=dataset_rows,
            selected_rows=selected_rows,
            model_index=model_index,
            model_ref=model_ref,
            results_path=results_path,
            summary_path=summary_path,
        )
        return

    existing_results = {} if args.rerun_existing else load_results_map(results_path)
    if existing_results and args.rescore_existing and not args.rerun_existing:
        print(f"Rescoring {len(existing_results)} stored benchmark rows using the current evaluators.")
        rescored_results: dict[str, dict[str, Any]] = {}
        benchmark_ids = {benchmark_id_for_row(row) for row in selected_rows}
        for row in selected_rows:
            benchmark_id = benchmark_id_for_row(row)
            existing_record = existing_results.get(benchmark_id)
            if not existing_record:
                continue
            rescored_results[benchmark_id] = rebuild_record_from_existing(
                row=row,
                existing_record=existing_record,
                model_index=model_index,
                model_ref=model_ref,
                database=args.database,
                schema=args.schema,
                sql_timeout=args.sql_timeout,
            )
        for benchmark_id, existing_record in existing_results.items():
            if benchmark_id not in benchmark_ids:
                rescored_results[benchmark_id] = existing_record
        existing_results = rescored_results

    existing_completed = set(existing_results.keys())
    pending_rows = [
        row for row in selected_rows if benchmark_id_for_row(row) not in existing_completed
    ]
    row_positions = {
        benchmark_id_for_row(row): index
        for index, row in enumerate(selected_rows, start=1)
    }

    print(f"Dataset: {dataset_path}")
    print(f"Total rows in dataset: {len(dataset_rows)}")
    print(f"Evaluation scope: {args.eval_scope}")
    print(f"Dataset row types: {dict(dataset_row_type_counts)}")
    print(f"Selected row types: {dict(selected_row_type_counts)}")
    print(f"Rows to evaluate: {len(selected_rows)}")
    print(f"Model: {model_ref}")
    print(f"Pass mode: pass@{args.max_semantic_attempts} on relaxed scoring")
    print(f"Results JSON: {results_path}")
    print(f"Summary JSON: {summary_path}")
    if existing_completed and not args.rerun_existing:
        print(f"Resuming with {len(existing_completed)} already saved rows.")
    print(f"Pending rows now: {len(pending_rows)}")

    summary = compute_summary(
        existing_results,
        selected_rows,
        dataset_rows,
        dataset_path,
        results_path,
        summary_path,
        args.database,
        args.schema,
        model_ref,
        model_index,
        args.sql_timeout,
        args.eval_scope,
        args.max_semantic_attempts,
    )
    save_json(ordered_results(existing_results, selected_rows), results_path)
    save_json(summary, summary_path)

    try:
        for row in pending_rows:
            benchmark_id = benchmark_id_for_row(row)
            row_position = row_positions[benchmark_id]
            print_row_header(row, row_position, len(selected_rows), model_ref)

            record = evaluate_row_with_retries(
                row=row,
                model_index=model_index,
                model_ref=model_ref,
                database=args.database,
                schema=args.schema,
                sql_timeout=args.sql_timeout,
                max_iterations=args.max_iterations,
                agent_verbose=args.agent_verbose,
                max_semantic_attempts=args.max_semantic_attempts,
            )

            existing_results[benchmark_id] = record
            save_json(ordered_results(existing_results, selected_rows), results_path)

            summary = compute_summary(
                existing_results,
                selected_rows,
                dataset_rows,
                dataset_path,
                results_path,
                summary_path,
                args.database,
                args.schema,
                model_ref,
                model_index,
                args.sql_timeout,
                args.eval_scope,
                args.max_semantic_attempts,
            )
            save_json(summary, summary_path)
            print_row_result(row, record, summary, row_position, len(selected_rows))

    except KeyboardInterrupt:
        print("\nInterrupted by user. Completed rows were already saved and can be resumed later.")

    final_summary = compute_summary(
        existing_results,
        selected_rows,
        dataset_rows,
        dataset_path,
        results_path,
        summary_path,
        args.database,
        args.schema,
        model_ref,
        model_index,
        args.sql_timeout,
        args.eval_scope,
        args.max_semantic_attempts,
    )
    save_json(ordered_results(existing_results, selected_rows), results_path)
    save_json(final_summary, summary_path)
    print_final_summary(final_summary, results_path, summary_path)


if __name__ == "__main__":
    main()
