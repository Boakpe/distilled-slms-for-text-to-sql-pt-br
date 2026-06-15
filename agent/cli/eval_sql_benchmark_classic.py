#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.cli.eval_sql_benchmark import (  # noqa: E402
    DEFAULT_DATASET_NAME,
    MAX_SEMANTIC_ATTEMPTS,
    RATE_LIMIT_MAX_RETRIES,
    RATE_LIMIT_RETRY_WAIT_SECONDS,
    _load_models,
    _model_ref,
    _model_slug,
    _resolve_model_index,
    benchmark_id_for_row,
    compute_multi_sample_metrics,
    compute_multi_sample_summary,
    compute_summary,
    default_dataset_path,
    default_output_paths,
    evaluate_sql_pair,
    expected_row_type,
    expected_sql,
    is_rate_limit_error,
    load_json_list,
    load_results_map,
    ordered_results,
    pct,
    question_text,
    save_json,
    to_relative,
    truncate_text,
    utc_now_iso,
)
from agent.core.classic_text2sql import (  # noqa: E402
    DEFAULT_FEW_SHOT_EXAMPLES,
    DEFAULT_MAX_COMPLETION_TOKENS,
    DEFAULT_MAX_SAMPLE_COLUMNS,
    DEFAULT_SAMPLE_ROWS_PER_TABLE,
    classic_question_to_sql,
)
from agent.core.database_profiles import (  # noqa: E402
    DEFAULT_DATABASE,
    available_database_names,
    load_database_profile,
)


def context_slug(args: argparse.Namespace) -> str:
    tables_slug = f"tables{args.max_tables}" if args.max_tables is not None else "tablesall"
    examples_slug = f"ex{args.few_shot_examples}"
    rows_slug = f"rows{args.sample_rows_per_table}"
    columns_slug = f"cols{args.max_sample_columns}"

    if args.temperature is None:
        temperature_slug = "tempdefault"
    else:
        temperature_text = str(args.temperature).replace("-", "m").replace(".", "p")
        temperature_slug = f"temp{temperature_text}"

    return f"{tables_slug}_{rows_slug}_{columns_slug}_{examples_slug}_{temperature_slug}"


def should_retry_sql_attempt(evaluation: dict[str, Any]) -> bool:
    if not evaluation.get("gold_sql_executed"):
        return False
    return not bool(evaluation.get("relaxed_match"))


def run_classic_once(
    *,
    question: str,
    model_index: int,
    database: str,
    schema: str | None,
    max_tables: int | None,
    sample_rows_per_table: int,
    max_sample_columns: int,
    few_shot_examples: int,
    temperature: float | None,
    max_completion_tokens: int,
    artifacts_dir: Path,
    artifact_stem: str,
    runner_verbose: int,
) -> dict[str, Any]:
    status = "exception"
    generated_sql = ""
    message = ""
    error_msg = ""
    raw_response = ""
    attempts = 0
    rate_limit_retries = 0
    prompt_file = ""
    response_file = ""
    prompt_char_count = 0
    prompt_estimated_tokens = 0
    selected_tables: list[str] = []
    selected_examples: list[str] = []
    total_attempts = RATE_LIMIT_MAX_RETRIES + 1

    while attempts < total_attempts:
        attempts += 1
        try:
            result = classic_question_to_sql(
                question,
                model_index=model_index,
                database=database,
                schema=schema,
                verbose=runner_verbose,
                max_tables=max_tables,
                sample_rows_per_table=sample_rows_per_table,
                max_sample_columns=max_sample_columns,
                few_shot_examples=few_shot_examples,
                temperature=temperature,
                max_completion_tokens=max_completion_tokens,
                artifacts_dir=artifacts_dir,
                artifact_stem=artifact_stem,
            )
            status = str(result.get("status", "unknown"))
            generated_sql = str(result.get("sql_query", "") or "")
            message = str(result.get("message", "") or "")
            error_msg = message
            raw_response = str(result.get("raw_response", "") or "")
            prompt_file = str(result.get("prompt_file", "") or "")
            response_file = str(result.get("response_file", "") or "")
            prompt_char_count = int(result.get("prompt_char_count") or 0)
            prompt_estimated_tokens = int(result.get("prompt_estimated_tokens") or 0)
            selected_tables = list(result.get("selected_tables") or [])
            selected_examples = [str(item) for item in (result.get("selected_examples") or [])]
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
        "message": message,
        "error_msg": error_msg,
        "raw_response": raw_response,
        "prompt_file": prompt_file,
        "response_file": response_file,
        "prompt_char_count": prompt_char_count,
        "prompt_estimated_tokens": prompt_estimated_tokens,
        "selected_tables": selected_tables,
        "selected_examples": selected_examples,
        "attempts": attempts,
    }


def evaluate_classic_response(
    *,
    row: dict[str, Any],
    partial: dict[str, Any],
    database: str,
    schema: str | None,
    statement_timeout: str | None,
) -> dict[str, Any]:
    sql_evaluation = evaluate_sql_pair(
        row=row,
        generated_sql=partial["generated_sql"],
        database=database,
        schema=schema,
        statement_timeout=statement_timeout,
    )
    return {
        "expected_row_type": "sql",
        "expected_status": "success",
        "model_category": "sql" if partial["generated_sql"] else "error",
        "terminal_tool_call": "",
        "saw_request_clarification": False,
        "saw_final_sql": bool(partial["generated_sql"]),
        "saw_report_unanswerable": False,
        "verification_error": "",
        "is_correct": bool(sql_evaluation["relaxed_match"]),
        **sql_evaluation,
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
        "message": partial["message"],
        "error_msg": partial["error_msg"],
        "raw_response_excerpt": truncate_text(partial["raw_response"], 1000),
        "prompt_file": to_relative(partial["prompt_file"]),
        "response_file": to_relative(partial["response_file"]),
        "prompt_char_count": partial["prompt_char_count"],
        "prompt_estimated_tokens": partial["prompt_estimated_tokens"],
        "selected_tables": partial["selected_tables"],
        "selected_examples": partial["selected_examples"],
        "provider_attempts": partial["attempts"],
        "elapsed_seconds": round(elapsed_seconds, 3),
        **evaluation,
    }


def build_record(
    *,
    row: dict[str, Any],
    partial: dict[str, Any],
    model_index: int,
    model_ref: str,
    database: str,
    schema: str | None,
    sql_timeout: str | None,
    elapsed_seconds: float,
    sample_rows_per_table: int,
    max_sample_columns: int,
    few_shot_examples: int,
    max_tables: int | None,
    evaluation: dict[str, Any],
    semantic_attempts_used: int,
    selected_semantic_attempt: int,
    provider_attempts_total: int,
    selected_attempt_elapsed_seconds: float,
    attempt_history: list[dict[str, Any]],
) -> dict[str, Any]:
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
        "rows_exported": "",
        "query_result_csv": "",
        "conversation_json": "",
        "runner_attempts": partial["attempts"],
        "semantic_attempts_used": semantic_attempts_used,
        "selected_semantic_attempt": selected_semantic_attempt,
        "provider_attempts_total": provider_attempts_total,
        "elapsed_seconds": round(elapsed_seconds, 3),
        "selected_attempt_elapsed_seconds": round(selected_attempt_elapsed_seconds, 3),
        "evaluated_at": utc_now_iso(),
        "sql_timeout": sql_timeout or "",
        "analysis_mode": "classic_single_shot",
        "classic_prompt_max_tables": max_tables,
        "classic_sample_rows_per_table": sample_rows_per_table,
        "classic_max_sample_columns": max_sample_columns,
        "classic_few_shot_examples": few_shot_examples,
        "prompt_char_count": partial["prompt_char_count"],
        "prompt_estimated_tokens": partial["prompt_estimated_tokens"],
        "selected_tables": partial["selected_tables"],
        "selected_table_count": len(partial["selected_tables"]),
        "selected_examples": partial["selected_examples"],
        "selected_example_count": len(partial["selected_examples"]),
        "prompt_file": to_relative(partial["prompt_file"]),
        "response_file": to_relative(partial["response_file"]),
        "raw_response_excerpt": truncate_text(partial["raw_response"], 1000),
        "attempt_history": attempt_history,
        **evaluation,
    }


def rebuild_record_from_existing(
    *,
    row: dict[str, Any],
    existing_record: dict[str, Any],
    model_index: int,
    model_ref: str,
    database: str,
    schema: str | None,
    sql_timeout: str | None,
    sample_rows_per_table: int,
    max_sample_columns: int,
    few_shot_examples: int,
    max_tables: int | None,
) -> dict[str, Any]:
    partial = {
        "status": str(existing_record.get("status") or existing_record.get("agent_status") or "").strip(),
        "generated_sql": str(existing_record.get("generated_sql") or "").strip(),
        "message": str(existing_record.get("message") or "").strip(),
        "error_msg": str(existing_record.get("error_msg") or existing_record.get("message") or "").strip(),
        "raw_response": str(existing_record.get("raw_response_excerpt") or "").strip(),
        "prompt_file": str(existing_record.get("prompt_file") or "").strip(),
        "response_file": str(existing_record.get("response_file") or "").strip(),
        "prompt_char_count": int(existing_record.get("prompt_char_count") or 0),
        "prompt_estimated_tokens": int(existing_record.get("prompt_estimated_tokens") or 0),
        "selected_tables": list(existing_record.get("selected_tables") or []),
        "selected_examples": list(existing_record.get("selected_examples") or []),
        "attempts": int(existing_record.get("runner_attempts") or existing_record.get("attempts") or 1),
    }
    evaluation = evaluate_classic_response(
        row=row,
        partial=partial,
        database=database,
        schema=schema,
        statement_timeout=sql_timeout,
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
        sample_rows_per_table=sample_rows_per_table,
        max_sample_columns=max_sample_columns,
        few_shot_examples=few_shot_examples,
        max_tables=max_tables,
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


def evaluate_row_with_retries(
    *,
    row: dict[str, Any],
    model_index: int,
    model_ref: str,
    database: str,
    schema: str | None,
    sql_timeout: str | None,
    sample_rows_per_table: int,
    max_sample_columns: int,
    few_shot_examples: int,
    max_tables: int | None,
    temperature: float | None,
    max_completion_tokens: int,
    artifacts_dir: Path,
    runner_verbose: int,
    max_semantic_attempts: int,
) -> dict[str, Any]:
    attempts: list[dict[str, Any]] = []
    total_provider_attempts = 0
    total_elapsed_seconds = 0.0

    final_partial: dict[str, Any] | None = None
    final_evaluation: dict[str, Any] | None = None
    selected_attempt_elapsed_seconds = 0.0

    benchmark_id = benchmark_id_for_row(row)

    for semantic_attempt in range(1, max_semantic_attempts + 1):
        start = time.time()
        partial = run_classic_once(
            question=question_text(row),
            model_index=model_index,
            database=database,
            schema=schema,
            max_tables=max_tables,
            sample_rows_per_table=sample_rows_per_table,
            max_sample_columns=max_sample_columns,
            few_shot_examples=few_shot_examples,
            temperature=temperature,
            max_completion_tokens=max_completion_tokens,
            artifacts_dir=artifacts_dir,
            artifact_stem=f"{benchmark_id}_semantic{semantic_attempt:02d}",
            runner_verbose=runner_verbose,
        )
        attempt_elapsed_seconds = time.time() - start
        total_elapsed_seconds += attempt_elapsed_seconds
        total_provider_attempts += int(partial["attempts"])

        evaluation = evaluate_classic_response(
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

        if not should_retry_sql_attempt(evaluation):
            break

        if semantic_attempt < max_semantic_attempts:
            print(
                f"[{benchmark_id}] Relaxed match not reached on semantic attempt "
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
        sample_rows_per_table=sample_rows_per_table,
        max_sample_columns=max_sample_columns,
        few_shot_examples=few_shot_examples,
        max_tables=max_tables,
        evaluation=final_evaluation,
        semantic_attempts_used=len(attempts),
        selected_semantic_attempt=len(attempts),
        provider_attempts_total=total_provider_attempts,
        selected_attempt_elapsed_seconds=selected_attempt_elapsed_seconds,
        attempt_history=attempts,
    )


def evaluate_row_fixed_samples(
    *,
    row: dict[str, Any],
    model_index: int,
    model_ref: str,
    database: str,
    schema: str | None,
    sql_timeout: str | None,
    sample_rows_per_table: int,
    max_sample_columns: int,
    few_shot_examples: int,
    max_tables: int | None,
    temperature: float | None,
    max_completion_tokens: int,
    artifacts_dir: Path,
    runner_verbose: int,
    sample_count: int,
) -> dict[str, Any]:
    attempts: list[dict[str, Any]] = []
    total_provider_attempts = 0
    total_elapsed_seconds = 0.0

    final_partial: dict[str, Any] | None = None
    final_evaluation: dict[str, Any] | None = None
    selected_attempt_elapsed_seconds = 0.0

    benchmark_id = benchmark_id_for_row(row)

    for semantic_attempt in range(1, sample_count + 1):
        start = time.time()
        partial = run_classic_once(
            question=question_text(row),
            model_index=model_index,
            database=database,
            schema=schema,
            max_tables=max_tables,
            sample_rows_per_table=sample_rows_per_table,
            max_sample_columns=max_sample_columns,
            few_shot_examples=few_shot_examples,
            temperature=temperature,
            max_completion_tokens=max_completion_tokens,
            artifacts_dir=artifacts_dir,
            artifact_stem=f"{benchmark_id}_sample{semantic_attempt:02d}",
            runner_verbose=runner_verbose,
        )
        attempt_elapsed_seconds = time.time() - start
        total_elapsed_seconds += attempt_elapsed_seconds
        total_provider_attempts += int(partial["attempts"])

        evaluation = evaluate_classic_response(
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
        sample_rows_per_table=sample_rows_per_table,
        max_sample_columns=max_sample_columns,
        few_shot_examples=few_shot_examples,
        max_tables=max_tables,
        evaluation=final_evaluation,
        semantic_attempts_used=len(attempts),
        selected_semantic_attempt=len(attempts),
        provider_attempts_total=total_provider_attempts,
        selected_attempt_elapsed_seconds=selected_attempt_elapsed_seconds,
        attempt_history=attempts,
    )
    record["analysis_mode"] = "classic_robust_multi_sample"
    record.update(compute_multi_sample_metrics(attempts, sample_count))
    return record


def print_row_header(
    *,
    row: dict[str, Any],
    row_position: int,
    total_rows: int,
    model_ref: str,
) -> None:
    print("\n" + "=" * 100)
    print(f"[{row_position}/{total_rows}] {benchmark_id_for_row(row)}")
    print(f"Question: {question_text(row)}")
    print(f"Expected row type: {expected_row_type(row)}")
    print(f"Model: {model_ref}")


def print_classic_row_result(
    *,
    record: dict[str, Any],
    summary: dict[str, Any],
    row_position: int,
    total_rows: int,
) -> None:
    print(
        "Result: "
        f"status={record.get('status')} | "
        f"correct={record.get('is_correct')} | "
        f"strict={record.get('strict_match')} | "
        f"relaxed={record.get('relaxed_match')} | "
        f"semantic_attempts={record.get('semantic_attempts_used', 1)} | "
        f"time={record.get('elapsed_seconds')}s"
    )
    print(
        "Prompt: "
        f"tables={record.get('selected_table_count', 0)} | "
        f"examples={record.get('selected_example_count', 0)} | "
        f"chars={record.get('prompt_char_count', 0)} | "
        f"est_tokens={record.get('prompt_estimated_tokens', 0)}"
    )
    if record.get("generated_sql"):
        print(f"Generated SQL: {truncate_text(record.get('generated_sql'), 420)}")
    else:
        print("Generated SQL: <empty>")
    print(
        "Execution: "
        f"gold_ok={record.get('gold_sql_executed')} | "
        f"gen_ok={record.get('generated_sql_executed')} | "
        f"gold_rows={record.get('gold_row_count')} | "
        f"gen_rows={record.get('generated_row_count')}"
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
    if record.get("error_msg"):
        print(f"Runner error: {truncate_text(record.get('error_msg'), 260)}")
    if record.get("prompt_file") or record.get("response_file"):
        print(
            "Artifacts: "
            f"prompt={record.get('prompt_file') or '<none>'} | "
            f"response={record.get('response_file') or '<none>'}"
        )
    print(
        "Running metrics: "
        f"overall={summary['overall_correct']}/{summary['processed_selected_rows']} ({pct(summary['overall_accuracy'])}) | "
        f"relaxed_sql={summary['relaxed_correct']}/{summary['processed_sql_rows']} ({pct(summary['relaxed_accuracy'])}) | "
        f"strict_sql={summary['strict_correct']}/{summary['processed_sql_rows']} ({pct(summary['strict_accuracy'])}) | "
        f"avg_attempts={summary.get('average_semantic_attempts', 0.0)} | "
        f"remaining={summary['remaining_selected_rows']} | "
        f"progress={row_position}/{total_rows}"
    )


def print_classic_multi_sample_row_result(
    *,
    record: dict[str, Any],
    summary: dict[str, Any],
    row_position: int,
    total_rows: int,
) -> None:
    metric_k = int(record.get("metric_k") or len(record.get("attempt_history") or []) or 1)
    print(
        "Result: "
        f"pass@1={record.get('pass_at_1')} | "
        f"pass@{metric_k}={record.get(f'pass_at_{metric_k}', record.get('pass_at_k'))} | "
        f"avg@{metric_k}={pct(float(record.get(f'avg_at_{metric_k}', record.get('avg_at_k', 0.0)) or 0.0))} | "
        f"correct_attempts={record.get('correct_attempts', 0)}/{metric_k} | "
        f"time={record.get('elapsed_seconds')}s"
    )
    print(
        "Prompt: "
        f"tables={record.get('selected_table_count', 0)} | "
        f"examples={record.get('selected_example_count', 0)} | "
        f"chars={record.get('prompt_char_count', 0)} | "
        f"est_tokens={record.get('prompt_estimated_tokens', 0)}"
    )
    if record.get("generated_sql"):
        print(f"Last generated SQL: {truncate_text(record.get('generated_sql'), 420)}")
    print(
        "Running metrics: "
        f"Pass@1={summary['pass_at_1_correct']}/{summary['processed_selected_rows']} ({pct(summary['pass_at_1'])}) | "
        f"Pass@{metric_k}={summary[f'pass_at_{metric_k}_correct']}/{summary['processed_selected_rows']} "
        f"({pct(summary[f'pass_at_{metric_k}'])}) | "
        f"Avg@{metric_k}={pct(summary[f'avg_at_{metric_k}'])} | "
        f"remaining={summary['remaining_selected_rows']} | "
        f"progress={row_position}/{total_rows}"
    )


def print_standard_summary(
    *,
    summary: dict[str, Any],
    results_path: Path,
    summary_path: Path,
    artifacts_dir: Path,
    args: argparse.Namespace,
) -> None:
    print("\n" + "=" * 100)
    print("CLASSIC TEXT-TO-SQL SUMMARY")
    print("=" * 100)
    print(
        f"Processed {summary['processed_selected_rows']}/{summary['total_selected_rows']} selected SQL rows "
        f"from {summary['total_dataset_rows']} dataset rows"
    )
    print(f"Dataset row types: {summary['dataset_row_type_counts']}")
    print(f"Selected row types: {summary['selected_row_type_counts']}")
    print(
        "Prompt context: "
        f"max_tables={'all' if args.max_tables is None else args.max_tables} | "
        f"sample_rows={args.sample_rows_per_table} | "
        f"sample_columns={args.max_sample_columns} | "
        f"few_shot_examples={args.few_shot_examples} | "
        f"temperature={args.temperature if args.temperature is not None else 'provider_default'}"
    )
    print(
        f"Overall: {summary['overall_correct']}/{summary['processed_selected_rows']} "
        f"({pct(summary['overall_accuracy'])})"
    )
    print(
        f"Strict SQL : {summary['strict_correct']}/{summary['processed_sql_rows']} "
        f"({pct(summary['strict_accuracy'])})"
    )
    print(
        f"Relaxed SQL: {summary['relaxed_correct']}/{summary['processed_sql_rows']} "
        f"({pct(summary['relaxed_accuracy'])})"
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
    print(f"Artifacts dir: {artifacts_dir}")
    print(f"Results JSON: {results_path}")
    print(f"Summary JSON: {summary_path}")
    print("=" * 100)


def print_robust_summary(
    *,
    summary: dict[str, Any],
    results_path: Path,
    summary_path: Path,
    artifacts_dir: Path,
    args: argparse.Namespace,
) -> None:
    metric_k = int(summary.get("metric_k") or 1)
    print("\n" + "=" * 100)
    print("CLASSIC TEXT-TO-SQL ROBUST SUMMARY")
    print("=" * 100)
    print(
        f"Processed {summary['processed_selected_rows']}/{summary['total_selected_rows']} selected SQL rows "
        f"from {summary['total_dataset_rows']} dataset rows"
    )
    print(f"Dataset row types: {summary['dataset_row_type_counts']}")
    print(f"Selected row types: {summary['selected_row_type_counts']}")
    print(
        "Prompt context: "
        f"max_tables={'all' if args.max_tables is None else args.max_tables} | "
        f"sample_rows={args.sample_rows_per_table} | "
        f"sample_columns={args.max_sample_columns} | "
        f"few_shot_examples={args.few_shot_examples} | "
        f"temperature={args.temperature if args.temperature is not None else 'provider_default'}"
    )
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
    print(f"Artifacts dir: {artifacts_dir}")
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
    artifacts_dir: Path,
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
    print(f"Dataset row types: {dict(dataset_row_type_counts)}")
    print(f"Selected row types: {dict(selected_row_type_counts)}")
    print(f"Rows to evaluate: {len(selected_rows)}")
    print(f"Model: {model_ref}")
    print("Method: classic single-shot Text-to-SQL benchmark")
    print(
        "Prompt context: "
        f"max_tables={'all' if args.max_tables is None else args.max_tables} | "
        f"sample_rows={args.sample_rows_per_table} | "
        f"sample_columns={args.max_sample_columns} | "
        f"few_shot_examples={args.few_shot_examples} | "
        f"temperature={args.temperature if args.temperature is not None else 'provider_default'} | "
        f"max_completion_tokens={args.max_completion_tokens}"
    )
    print(
        "Robust mode: "
        f"{args.samples_per_question} sample(s) per question "
        f"-> Pass@1, Pass@{args.samples_per_question}, Avg@{args.samples_per_question}"
    )
    print(f"Artifacts dir: {artifacts_dir}")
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
        "sql",
        args.samples_per_question,
    )
    save_json(ordered_results(existing_results, selected_rows), results_path)
    save_json(summary, summary_path)

    try:
        for row in pending_rows:
            benchmark_id = benchmark_id_for_row(row)
            row_position = row_positions[benchmark_id]
            print_row_header(
                row=row,
                row_position=row_position,
                total_rows=len(selected_rows),
                model_ref=model_ref,
            )

            record = evaluate_row_fixed_samples(
                row=row,
                model_index=model_index,
                model_ref=model_ref,
                database=args.database,
                schema=args.schema,
                sql_timeout=args.sql_timeout,
                sample_rows_per_table=args.sample_rows_per_table,
                max_sample_columns=args.max_sample_columns,
                few_shot_examples=args.few_shot_examples,
                max_tables=args.max_tables,
                temperature=args.temperature,
                max_completion_tokens=args.max_completion_tokens,
                artifacts_dir=artifacts_dir,
                runner_verbose=args.runner_verbose,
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
                "sql",
                args.samples_per_question,
            )
            save_json(summary, summary_path)
            print_classic_multi_sample_row_result(
                record=record,
                summary=summary,
                row_position=row_position,
                total_rows=len(selected_rows),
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
        "sql",
        args.samples_per_question,
    )
    save_json(ordered_results(existing_results, selected_rows), results_path)
    save_json(final_summary, summary_path)
    print_robust_summary(
        summary=final_summary,
        results_path=results_path,
        summary_path=summary_path,
        artifacts_dir=artifacts_dir,
        args=args,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate a classic single-shot Text-to-SQL baseline. Each question is answered by a single prompt "
            "containing DDL, metadata, column comments, sample rows, and optional few-shot examples."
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
        help="Standard pass@N evaluation or robust fixed-sample evaluation.",
    )
    parser.add_argument(
        "--model",
        "-m",
        default="0",
        help="Model index or provider/model name from models.yaml.",
    )
    parser.add_argument(
        "--max-semantic-attempts",
        type=int,
        default=MAX_SEMANTIC_ATTEMPTS,
        help="Maximum full-question retries. Stops early when relaxed scoring becomes correct.",
    )
    parser.add_argument(
        "--samples-per-question",
        type=int,
        default=5,
        help="Number of model runs collected per question in robust mode.",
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
        help="Run only the first N SQL rows from the dataset.",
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
    parser.add_argument(
        "--max-tables",
        type=int,
        default=None,
        help="Optional cap on how many tables are included in the prompt. Defaults to all tables.",
    )
    parser.add_argument(
        "--sample-rows-per-table",
        type=int,
        default=DEFAULT_SAMPLE_ROWS_PER_TABLE,
        help="How many sample rows to include per table in the prompt.",
    )
    parser.add_argument(
        "--max-sample-columns",
        type=int,
        default=DEFAULT_MAX_SAMPLE_COLUMNS,
        help="Maximum number of sampled columns shown per table.",
    )
    parser.add_argument(
        "--few-shot-examples",
        type=int,
        default=DEFAULT_FEW_SHOT_EXAMPLES,
        help="How many train-set examples to include in the prompt.",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=None,
        help="Optional temperature passed to the model. Defaults to provider/model default.",
    )
    parser.add_argument(
        "--max-completion-tokens",
        type=int,
        default=DEFAULT_MAX_COMPLETION_TOKENS,
        help="Maximum completion tokens for the model response.",
    )
    parser.add_argument(
        "--runner-verbose",
        type=int,
        choices=[0, 1, 2],
        default=0,
        help="Verbosity passed to the classic single-shot runner.",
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
        raise ValueError("No models configured in agent/config/models.yaml")
    if args.samples_per_question < 1:
        raise ValueError("--samples-per-question must be at least 1.")
    if args.max_semantic_attempts < 1:
        raise ValueError("--max-semantic-attempts must be at least 1.")
    if args.max_tables is not None and args.max_tables < 1:
        raise ValueError("--max-tables must be at least 1 when provided.")
    if args.sample_rows_per_table < 0:
        raise ValueError("--sample-rows-per-table cannot be negative.")
    if args.max_sample_columns < 1:
        raise ValueError("--max-sample-columns must be at least 1.")
    if args.few_shot_examples < 0:
        raise ValueError("--few-shot-examples cannot be negative.")
    if args.max_completion_tokens < 1:
        raise ValueError("--max-completion-tokens must be at least 1.")

    model_index = _resolve_model_index(str(args.model), models)
    model_ref = _model_ref(model_index, models)
    model_slug = _model_slug(model_index, models)

    profile = load_database_profile(args.database)
    dataset_path = Path(args.dataset) if args.dataset else default_dataset_path(profile)
    dataset_rows = load_json_list(dataset_path)
    selected_rows = [row for row in dataset_rows if expected_row_type(row) == "sql"]
    dataset_row_type_counts = Counter(expected_row_type(row) for row in dataset_rows)

    if args.limit is not None:
        selected_rows = selected_rows[: args.limit]
    selected_row_type_counts = Counter(expected_row_type(row) for row in selected_rows)

    prompt_slug = context_slug(args)
    if args.analysis_mode == "robust":
        default_prefix = (
            f"classic_sql_eval_{args.database}_{dataset_path.stem}_{model_slug}"
            f"_{prompt_slug}_robust_k{args.samples_per_question}"
        )
    else:
        pass_suffix = f"_pass{args.max_semantic_attempts}" if args.max_semantic_attempts > 1 else ""
        default_prefix = (
            f"classic_sql_eval_{args.database}_{dataset_path.stem}_{model_slug}"
            f"_{prompt_slug}{pass_suffix}"
        )
    default_results_path, default_summary_path = default_output_paths(args.database, default_prefix)
    results_path = Path(args.results_json) if args.results_json else default_results_path
    summary_path = Path(args.summary_json) if args.summary_json else default_summary_path
    artifacts_dir = results_path.parent / f"{results_path.stem}_artifacts"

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
            artifacts_dir=artifacts_dir,
        )
        return

    existing_results = {} if args.rerun_existing else load_results_map(results_path)
    if existing_results and args.rescore_existing and not args.rerun_existing:
        print(f"Rescoring {len(existing_results)} stored benchmark rows using the current SQL evaluator.")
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
                sample_rows_per_table=args.sample_rows_per_table,
                max_sample_columns=args.max_sample_columns,
                few_shot_examples=args.few_shot_examples,
                max_tables=args.max_tables,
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
    print(f"Dataset row types: {dict(dataset_row_type_counts)}")
    print(f"Selected row types: {dict(selected_row_type_counts)}")
    print(f"Rows to evaluate: {len(selected_rows)}")
    print(f"Model: {model_ref}")
    print("Method: classic single-shot Text-to-SQL benchmark")
    print(
        "Prompt context: "
        f"max_tables={'all' if args.max_tables is None else args.max_tables} | "
        f"sample_rows={args.sample_rows_per_table} | "
        f"sample_columns={args.max_sample_columns} | "
        f"few_shot_examples={args.few_shot_examples} | "
        f"temperature={args.temperature if args.temperature is not None else 'provider_default'} | "
        f"max_completion_tokens={args.max_completion_tokens}"
    )
    print(f"Pass mode: pass@{args.max_semantic_attempts} on relaxed scoring")
    print(f"Artifacts dir: {artifacts_dir}")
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
        "sql",
        args.max_semantic_attempts,
    )
    save_json(ordered_results(existing_results, selected_rows), results_path)
    save_json(summary, summary_path)

    try:
        for row in pending_rows:
            benchmark_id = benchmark_id_for_row(row)
            row_position = row_positions[benchmark_id]
            print_row_header(
                row=row,
                row_position=row_position,
                total_rows=len(selected_rows),
                model_ref=model_ref,
            )

            record = evaluate_row_with_retries(
                row=row,
                model_index=model_index,
                model_ref=model_ref,
                database=args.database,
                schema=args.schema,
                sql_timeout=args.sql_timeout,
                sample_rows_per_table=args.sample_rows_per_table,
                max_sample_columns=args.max_sample_columns,
                few_shot_examples=args.few_shot_examples,
                max_tables=args.max_tables,
                temperature=args.temperature,
                max_completion_tokens=args.max_completion_tokens,
                artifacts_dir=artifacts_dir,
                runner_verbose=args.runner_verbose,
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
                "sql",
                args.max_semantic_attempts,
            )
            save_json(summary, summary_path)
            print_classic_row_result(
                record=record,
                summary=summary,
                row_position=row_position,
                total_rows=len(selected_rows),
            )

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
        "sql",
        args.max_semantic_attempts,
    )
    save_json(ordered_results(existing_results, selected_rows), results_path)
    save_json(final_summary, summary_path)
    print_standard_summary(
        summary=final_summary,
        results_path=results_path,
        summary_path=summary_path,
        artifacts_dir=artifacts_dir,
        args=args,
    )


if __name__ == "__main__":
    main()
