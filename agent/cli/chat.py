"""
chat.py – Interactive REPL for the SQL agent.

Usage:
    python -m agent.cli.chat [--database DATABASE] [--model MODEL_INDEX] [--max-iterations N]

After each run the agent's conversation JSON is saved automatically (as usual).
You are then asked whether to accept it — accepted files are *copied* to
output/conversations/accepted/ so you can later use them for fine-tuning or
evaluation filtering.
"""

import argparse
import html
import json
import os
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import warnings
import yaml
warnings.filterwarnings("ignore")

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.shortcuts import CompleteStyle
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm
from rich.rule import Rule
from rich.syntax import Syntax
from rich.table import Table
from rich import box

from agent.core.database_profiles import (
    DEFAULT_DATABASE,
    available_database_names,
    load_database_profile,
)
from agent.core.sql_agent import question_to_sql

console = Console()
AGENT_DIR = Path(__file__).resolve().parents[1]
MODELS_CONFIG_PATH = AGENT_DIR / "config" / "models.yaml"
CHAT_HISTORY_DIR = AGENT_DIR / "output" / "chat_history"
CHAT_HISTORY_FILE = CHAT_HISTORY_DIR / "chat_history.txt"
DEFAULT_MAX_ITERATIONS = 40
ITERATION_PRESETS = [10, 20, 30, 40, 60, 80]
RATE_LIMIT_RETRY_WAIT_SECONDS = 10
RATE_LIMIT_MAX_RETRIES = 3

CLI_STYLE = Style.from_dict({
    "prompt": "#e2e8f0",
    "prompt.brand": "bold #99f6e4",
    "prompt.db": "bold #67e8f9",
    "prompt.meta": "#94a3b8",
    "prompt.chevron": "bold #14b8a6",
    "rprompt": "#94a3b8",
    "rprompt.accent": "bold #f59e0b",
    "completion-menu": "bg:#111827 #cbd5e1",
    "completion-menu.completion": "bg:#111827 #cbd5e1",
    "completion-menu.completion.current": "bg:#14b8a6 #04130f",
    "completion-menu.meta": "bg:#0f172a #64748b",
    "completion-menu.meta.completion.current": "bg:#0f766e #d1fae5",
    "scrollbar.background": "bg:#0b1120",
    "scrollbar.button": "bg:#334155",
    "auto-suggestion": "#64748b italic",
    "placeholder": "#64748b italic",
})


@dataclass
class SessionState:
    model_index: int
    database: str
    schema_override: str | None = None
    max_iterations: int = DEFAULT_MAX_ITERATIONS
    last_run_file: str | None = None
    last_sql: str | None = None

    @property
    def effective_schema(self) -> str:
        return self.schema_override or load_database_profile(self.database).default_schema


@dataclass
class SavedRun:
    conversation_file: Path
    question: str
    database: str
    schema: str | None
    max_iterations: int
    model_index: int | None
    model_name: str | None
    provider: str | None
    status: str
    sql_query: str | None
    messages: list[dict]
    resume_points: list[dict[str, int]]

    @property
    def available_iterations(self) -> list[int]:
        return [point["iteration"] for point in self.resume_points]


def _load_models() -> list[dict]:
    with open(MODELS_CONFIG_PATH, "r", encoding="utf-8") as file:
        config = yaml.safe_load(file) or {}
    return config.get("models", [])


def _model_ref(model_index: int, models: list[dict]) -> str:
    model = models[model_index]
    return f"{model_index} ({model['provider']}/{model['model_name']})"


def _resolve_model_index(model_value: str, models: list[dict]) -> int:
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
            model["model_name"].lower(),
            f"{model['provider']}/{model['model_name']}".lower(),
        }
        if normalized in candidates:
            return index

    raise ValueError(f"Unknown model '{model_value}'. Use /models to see the available options.")


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise ValueError("Value must be a positive integer.")
    return parsed


def _escape_prompt(value: str) -> str:
    return html.escape(str(value), quote=False)


def _accepted_dir(database: str) -> str:
    return str(AGENT_DIR / "output" / "conversations" / "accepted" / database)


def _conversation_source_dir(database: str) -> Path:
    profile = load_database_profile(database)
    return AGENT_DIR / "output" / "conversations" / profile.output_subdir


def _latest_conversation_in_dir(directory: Path) -> Path | None:
    candidates: list[Path] = []
    if not directory.exists():
        return None

    for path in directory.glob("conversation_*.json"):
        try:
            path.stat()
        except OSError:
            continue
        candidates.append(path)

    if not candidates:
        return None

    return max(candidates, key=lambda path: path.stat().st_mtime)


def _find_latest_conversation_file(preferred_database: str | None = None) -> Path | None:
    if preferred_database:
        preferred = _latest_conversation_in_dir(_conversation_source_dir(preferred_database))
        if preferred is not None:
            return preferred

    root = AGENT_DIR / "output" / "conversations"
    candidates: list[Path] = []
    if not root.exists():
        return None

    for path in root.rglob("conversation_*.json"):
        if "accepted" in path.parts:
            continue
        try:
            path.stat()
        except OSError:
            continue
        candidates.append(path)

    if not candidates:
        return None

    return max(candidates, key=lambda path: path.stat().st_mtime)


def _question_from_messages(messages: list[dict]) -> str:
    for message in messages:
        if str(message.get("role", "")).lower() == "user":
            content = str(message.get("content", "")).strip()
            if content:
                return content
    return ""


def _parse_tool_arguments(raw_arguments: object) -> dict:
    if isinstance(raw_arguments, dict):
        return raw_arguments
    if not isinstance(raw_arguments, str):
        return {}
    try:
        parsed = json.loads(raw_arguments)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _is_final_execute_sql(raw_arguments: object, parsed_arguments: dict) -> bool:
    if parsed_arguments.get("is_final_query"):
        return True
    if not isinstance(raw_arguments, str):
        return False
    compact = raw_arguments.replace(" ", "").lower()
    return '"is_final_query":true' in compact


def _terminal_tool_kind(function_name: str, raw_arguments: object, parsed_arguments: dict) -> str | None:
    if function_name == "final_answer":
        answer_type = str(parsed_arguments.get("answer_type", "")).strip().lower()
        if answer_type in {"sql", "clarification", "unanswerable"}:
            return answer_type
        if isinstance(raw_arguments, str):
            compact = raw_arguments.replace(" ", "").lower()
            for candidate in ("sql", "clarification", "unanswerable"):
                if f'"answer_type":"{candidate}"' in compact:
                    return candidate
        return None

    if function_name == "request_clarification":
        return "clarification"
    if function_name == "report_unanswerable":
        return "unanswerable"
    if function_name == "execute_sql" and _is_final_execute_sql(raw_arguments, parsed_arguments):
        return "sql"
    return None


def _extract_sql_from_messages(messages: list[dict]) -> str | None:
    for message in reversed(messages):
        if str(message.get("role", "")).lower() != "assistant":
            continue

        for tool_call in reversed(message.get("tool_calls") or []):
            function_info = tool_call.get("function") or {}
            function_name = str(function_info.get("name", "")).strip()
            raw_arguments = function_info.get("arguments")
            parsed_arguments = _parse_tool_arguments(raw_arguments)
            if _terminal_tool_kind(function_name, raw_arguments, parsed_arguments) != "sql":
                continue

            sql_query = parsed_arguments.get("sql")
            if isinstance(sql_query, str) and sql_query.strip():
                return sql_query

    return None


def _derive_resume_points(messages: list[dict]) -> list[dict[str, int]]:
    initial_count = min(2, len(messages))
    points = [{"iteration": 0, "message_count": initial_count}]
    iteration = 0
    index = initial_count

    while index < len(messages):
        message = messages[index]
        role = str(message.get("role", "")).lower()

        if role == "assistant":
            tool_calls = message.get("tool_calls") or []
            if not tool_calls:
                break

            saw_terminal_tool = False
            for tool_call in tool_calls:
                function_info = tool_call.get("function") or {}
                function_name = str(function_info.get("name", "")).strip()
                raw_arguments = function_info.get("arguments")
                parsed_arguments = _parse_tool_arguments(raw_arguments)
                if _terminal_tool_kind(function_name, raw_arguments, parsed_arguments):
                    saw_terminal_tool = True
                    break

            index += 1
            while index < len(messages) and str(messages[index].get("role", "")).lower() == "tool":
                index += 1

            if saw_terminal_tool:
                break

            iteration += 1
            points.append({"iteration": iteration, "message_count": index})
            continue

        if role == "user":
            break

        index += 1

    return points


def _normalize_resume_points(raw_points: list[dict] | None, messages: list[dict]) -> list[dict[str, int]]:
    max_message_count = len(messages)
    normalized: dict[int, dict[str, int]] = {}
    entries: list[tuple[int, int]] = []

    for point in raw_points or []:
        if not isinstance(point, dict):
            continue
        try:
            iteration = int(point["iteration"])
            message_count = int(point["message_count"])
        except (KeyError, TypeError, ValueError):
            continue

        if iteration < 0:
            continue

        message_count = max(0, min(message_count, max_message_count))
        entries.append((iteration, message_count))

    for iteration, message_count in sorted(entries):
        normalized.setdefault(
            iteration,
            {"iteration": iteration, "message_count": message_count},
        )

    if 0 not in normalized:
        normalized[0] = {"iteration": 0, "message_count": min(2, max_message_count)}

    return [normalized[iteration] for iteration in sorted(normalized)]


def _load_saved_run(conversation_file: str | Path, fallback_max_iterations: int = DEFAULT_MAX_ITERATIONS) -> SavedRun:
    path = Path(conversation_file).expanduser().resolve()
    with open(path, "r", encoding="utf-8") as file:
        payload = json.load(file)

    metadata = payload.get("metadata", {})
    payload_result = payload.get("result")
    if not isinstance(payload_result, dict):
        payload_result = {}
    messages = payload.get("messages", [])
    if not isinstance(messages, list):
        raise ValueError(f"Invalid conversation format in {path}")

    raw_resume_points = metadata.get("resume_points") or _derive_resume_points(messages)
    resume_points = _normalize_resume_points(raw_resume_points, messages)

    max_iterations = metadata.get("max_iterations")
    if not isinstance(max_iterations, int) or max_iterations <= 0:
        max_iterations = fallback_max_iterations

    question = str(metadata.get("question") or _question_from_messages(messages)).strip()
    schema = metadata.get("schema")
    schema = str(schema).strip() if schema is not None and str(schema).strip() else None

    model_index = metadata.get("model_index")
    model_index = model_index if isinstance(model_index, int) else None

    sql_query = _extract_saved_sql_query(payload_result, messages)

    return SavedRun(
        conversation_file=path,
        question=question,
        database=str(metadata.get("database") or DEFAULT_DATABASE),
        schema=schema,
        max_iterations=max_iterations,
        model_index=model_index,
        model_name=str(metadata.get("model") or "").strip() or None,
        provider=str(metadata.get("provider") or "").strip() or None,
        status=str(payload.get("result", {}).get("status") or metadata.get("status") or "unknown"),
        sql_query=sql_query,
        messages=messages,
        resume_points=resume_points,
    )


def _resolve_saved_model_index(saved_run: SavedRun, models: list[dict]) -> int:
    candidates: list[str] = []
    if saved_run.model_index is not None:
        candidates.append(str(saved_run.model_index))
    if saved_run.provider and saved_run.model_name:
        candidates.append(f"{saved_run.provider}/{saved_run.model_name}")
    if saved_run.model_name:
        candidates.append(saved_run.model_name)

    for candidate in candidates:
        try:
            return _resolve_model_index(candidate, models)
        except ValueError:
            continue

    raise ValueError(
        f"Could not restore the saved model for {saved_run.conversation_file.name}. "
        "Update models.yaml or run a fresh query."
    )


def _build_resume_state(saved_run: SavedRun, iteration: int) -> dict:
    point = next((item for item in saved_run.resume_points if item["iteration"] == iteration), None)
    if point is None:
        available = ", ".join(str(value) for value in saved_run.available_iterations) or "none"
        raise ValueError(f"Iteration {iteration} is not available. Choose one of: {available}.")

    message_count = point["message_count"]
    trimmed_resume_points = [
        {"iteration": item["iteration"], "message_count": item["message_count"]}
        for item in saved_run.resume_points
        if item["iteration"] <= iteration and item["message_count"] <= message_count
    ]

    return {
        "messages": saved_run.messages[:message_count],
        "conversation_file": str(saved_run.conversation_file),
        "start_iteration": iteration,
        "resume_points": trimmed_resume_points,
        "resumed_from_iteration": iteration,
        "resume_source_file": str(saved_run.conversation_file),
    }


def _format_resume_points(saved_run: SavedRun) -> str:
    return ", ".join(str(iteration) for iteration in saved_run.available_iterations) or "none"


def _print_saved_run(saved_run: SavedRun) -> None:
    summary = Table(box=box.ROUNDED, show_header=False, padding=(0, 1), expand=True)
    summary.add_column(style="bold #94a3b8", ratio=1)
    summary.add_column(style="#e2e8f0", ratio=4)
    model_label = (
        f"{saved_run.provider}/{saved_run.model_name}"
        if saved_run.provider and saved_run.model_name
        else str(saved_run.model_index) if saved_run.model_index is not None else "?"
    )
    summary.add_row("File", str(saved_run.conversation_file))
    summary.add_row("Status", saved_run.status)
    summary.add_row("Database", saved_run.database)
    summary.add_row("Schema", saved_run.schema or load_database_profile(saved_run.database).default_schema)
    summary.add_row("Model", model_label)
    summary.add_row("Iterations", str(saved_run.max_iterations))
    summary.add_row("Resume from", _format_resume_points(saved_run))
    summary.add_row("Question", saved_run.question or "(missing)")
    console.print(Panel(
        summary,
        title="[bold #f59e0b]Last Run[/bold #f59e0b]",
        border_style="#f59e0b",
        box=box.ROUNDED,
    ))


def _print_resume_hint(saved_run: SavedRun) -> None:
    if not saved_run.resume_points:
        return
    console.print(
        f"[dim]Resume points:[/dim] [cyan]{_format_resume_points(saved_run)}[/cyan] "
        f"[dim](use /resume <iteration> or /last-run)[/dim]"
    )


def _prompt_message(state: SessionState) -> HTML:
    return HTML(
        "<prompt.brand>sql-agent</prompt.brand> "
        "<prompt.chevron>›</prompt.chevron> "
    )


def _prompt_rprompt(state: SessionState) -> HTML:
    return HTML(
        f"<rprompt>{_escape_prompt(state.database)}</rprompt>"
        f"  <rprompt>schema</rprompt> <rprompt.accent>{_escape_prompt(state.effective_schema)}</rprompt.accent>"
        f"  <rprompt>model</rprompt> <rprompt.accent>#{state.model_index}</rprompt.accent>"
        f"  <rprompt>max</rprompt> <rprompt.accent>{state.max_iterations}</rprompt.accent>"
    )


def _prompt_accept_conversation() -> bool:
    return Confirm.ask(
        "[bold]Accept this conversation?[/bold] [dim](copies JSON to accepted/)[/dim]",
        default=False,
    )


def _prompt_copy_sql() -> bool:
    return Confirm.ask(
        "[bold]Copy generated SQL to clipboard?[/bold]",
        default=False,
    )


def _extract_sql_query(payload: dict | None) -> str | None:
    if not isinstance(payload, dict):
        return None

    sql_query = payload.get("sql_query")
    if not isinstance(sql_query, str) or not sql_query.strip():
        return None

    return sql_query


def _extract_saved_sql_query(payload_result: dict | None, messages: list[dict]) -> str | None:
    sql_query = _extract_sql_query(payload_result)
    if sql_query:
        return sql_query
    return _extract_sql_from_messages(messages)


def _copy_text_to_clipboard(value: str) -> tuple[bool, str]:
    """Best-effort clipboard copy with common platform tools.

    Some tools (notably xclip/xsel variants) can stay alive to own the
    clipboard selection. We avoid blocking the REPL by waiting briefly and
    accepting a background process as success.
    """
    if not value.strip():
        return False, "empty value"

    candidates = [
        ("wl-copy", ["wl-copy"]),
        ("xclip", ["xclip", "-selection", "clipboard"]),
        ("xsel", ["xsel", "--clipboard", "--input"]),
        ("pbcopy", ["pbcopy"]),
        ("clip", ["clip"]),
    ]

    for label, command in candidates:
        executable = shutil.which(command[0])
        if not executable:
            continue
        try:
            process = subprocess.Popen(
                [executable, *command[1:]],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except OSError:
            continue

        try:
            if process.stdin is not None:
                process.stdin.write(value)
                process.stdin.close()

            try:
                return_code = process.wait(timeout=0.35)
            except subprocess.TimeoutExpired:
                return True, f"{label} (background)"

            if return_code == 0:
                return True, label

            error_details = ""
            if process.stderr is not None:
                error_details = (process.stderr.read() or "").strip()
            if error_details:
                continue
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        finally:
            if process.stderr is not None:
                process.stderr.close()

    return False, "No clipboard command found (tried wl-copy, xclip, xsel, pbcopy, clip)."


def _copy_sql_with_feedback(sql_query: str) -> bool:
    copied, details = _copy_text_to_clipboard(sql_query)
    if copied:
        console.print(f"[bold green]✔ SQL copied to clipboard via {details}.[/bold green]")
        return True

    console.print(f"[yellow]Could not copy SQL automatically:[/yellow] {details}")
    return False


def _print_sql_panel(sql_query: str, title: str = "[bold #34d399]SQL[/bold #34d399]") -> None:
    console.print(Panel(
        Syntax(sql_query, "sql", theme="monokai", word_wrap=True),
        title=title,
        border_style="#34d399",
        box=box.ROUNDED,
    ))


def _print_result(result: dict) -> None:
    """Render the agent result to the console."""
    status = result.get("status", "unknown")

    if status == "success":
        sql = result.get("sql_query", "")
        rows = result.get("rows_exported", "?")
        filepath = result.get("file_path", "")
        explanation = result.get("sql_explanation", "")

        summary = Table(box=box.ROUNDED, show_header=False, padding=(0, 1), expand=True)
        summary.add_column(style="bold #94a3b8", ratio=1)
        summary.add_column(style="#e2e8f0", ratio=4)
        summary.add_row("Status", "[bold #22c55e]Success[/bold #22c55e]")
        summary.add_row("Rows exported", str(rows))
        summary.add_row("Output file", filepath)
        console.print(Panel(
            summary,
            title="[bold #22c55e]Query Ready[/bold #22c55e]",
            border_style="#22c55e",
            box=box.ROUNDED,
        ))

        if sql:
            _print_sql_panel(sql, title="[bold #34d399]Final SQL[/bold #34d399]")

        if explanation:
            console.print(Panel(
                explanation,
                title="[bold #60a5fa]Query Notes[/bold #60a5fa]",
                border_style="#60a5fa",
                box=box.ROUNDED,
            ))

    elif status == "unanswerable":
        console.print(Panel(
            result.get("message", ""),
            title="[bold #f87171]Unanswerable[/bold #f87171]",
            border_style="#f87171",
            box=box.ROUNDED,
        ))

    elif status == "clarification_needed":
        message = result.get("message", "").strip()
        if message:
            message += "\n\n[bold]Refaça a pergunta com as informações completas.[/bold]"
        else:
            message = "[bold]Refaça a pergunta com as informações completas.[/bold]"

        console.print(Panel(
            message,
            title="[bold #fbbf24]Clarification Needed[/bold #fbbf24]",
            border_style="#fbbf24",
            box=box.ROUNDED,
        ))

    elif status == "interrupted":
        console.print(Panel(
            result.get("message", "Run interrupted."),
            title="[bold #f59e0b]Interrupted[/bold #f59e0b]",
            border_style="#f59e0b",
            box=box.ROUNDED,
        ))

    else:
        console.print(Panel(
            result.get("error") or result.get("message") or str(result),
            title="[bold #f87171]Error[/bold #f87171]",
            border_style="#f87171",
            box=box.ROUNDED,
        ))


def _is_rate_limit_error(error: Exception) -> bool:
    type_name = type(error).__name__.lower()
    message = str(error).lower()
    return (
        "ratelimit" in type_name
        or "rate_limit" in type_name
        or "429" in message
        or "rate limit" in message
        or "too many requests" in message
        or "requests per minute" in message
    )


def _run_with_clarifications(
    question: str,
    model_index: int,
    database: str,
    schema: str | None,
    max_iterations: int,
    *,
    resume_state: dict | None = None,
    return_interrupted_result: bool = False,
) -> dict | None:
    """Run the agent once and retry short-lived provider rate limits."""
    total_attempts = RATE_LIMIT_MAX_RETRIES + 1

    for attempt in range(1, total_attempts + 1):
        try:
            return question_to_sql(
                question,
                model_index=model_index,
                database=database,
                schema=schema,
                max_iterations=max_iterations,
                verbose=2,
                resume_state=resume_state,
                return_interrupted_result=return_interrupted_result,
            )
        except Exception as error:
            if not _is_rate_limit_error(error):
                raise

            if attempt >= total_attempts:
                return {
                    "status": "error",
                    "error": (
                        "Rate limit hit repeatedly and retries were exhausted "
                        f"({RATE_LIMIT_MAX_RETRIES} retries, "
                        f"{RATE_LIMIT_RETRY_WAIT_SECONDS}s wait each). "
                        f"Last error: {error}"
                    ),
                }

            console.print(
                "[yellow]Rate limit from provider. "
                f"Retrying in {RATE_LIMIT_RETRY_WAIT_SECONDS}s "
                f"({attempt}/{RATE_LIMIT_MAX_RETRIES})...[/yellow]"
            )
            time.sleep(RATE_LIMIT_RETRY_WAIT_SECONDS)

    return None


def _accept_conversation(result: dict, database: str) -> None:
    """Copy the conversation JSON to the accepted directory."""
    conv_file = result.get("conversation_file")
    if not conv_file or not os.path.isfile(conv_file):
        console.print("[yellow]⚠  No conversation file found to accept.[/yellow]")
        return

    accepted_dir = _accepted_dir(database)
    os.makedirs(accepted_dir, exist_ok=True)
    dest = os.path.join(accepted_dir, os.path.basename(conv_file))
    shutil.copy2(conv_file, dest)
    console.print(f"[bold green]✔  Saved to:[/bold green] [cyan]{dest}[/cyan]")


def _conversation_dirs(database: str) -> list[Path]:
    profile = load_database_profile(database)
    return [
        AGENT_DIR / "output" / "conversations" / profile.output_subdir,
        Path(_accepted_dir(database)),
    ]


def _load_past_question_records(database: str, limit: int = 250) -> list[tuple[float, str]]:
    records: list[tuple[float, str]] = []
    seen_paths: set[Path] = set()

    for directory in _conversation_dirs(database):
        if not directory.exists():
            continue

        for path in directory.glob("conversation_*.json"):
            resolved = path.resolve()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)

            try:
                with open(path, "r", encoding="utf-8") as file:
                    payload = json.load(file)
            except (OSError, json.JSONDecodeError):
                continue

            question = str(payload.get("metadata", {}).get("question", "")).strip()
            if question:
                records.append((path.stat().st_mtime, question))

    records.sort(key=lambda item: item[0], reverse=True)

    seen_questions: set[str] = set()
    deduped_records: list[tuple[float, str]] = []
    for timestamp, question in records:
        key = question.casefold()
        if key in seen_questions:
            continue
        seen_questions.add(key)
        deduped_records.append((timestamp, question))
        if len(deduped_records) >= limit:
            break

    return deduped_records


def _load_past_questions(database: str, limit: int = 250) -> list[str]:
    return [question for _, question in _load_past_question_records(database, limit=limit)]


def _seed_history_from_saved_conversations(history: FileHistory) -> None:
    if CHAT_HISTORY_FILE.exists():
        return

    CHAT_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    records: list[tuple[float, str]] = []
    for database_name in available_database_names():
        records.extend(_load_past_question_records(database_name, limit=200))

    records.sort(key=lambda item: item[0])

    seen: set[str] = set()
    for _, question in records:
        key = question.casefold()
        if key in seen:
            continue
        seen.add(key)
        history.append_string(question)


def _build_key_bindings() -> KeyBindings:
    bindings = KeyBindings()

    @bindings.add("tab")
    def _(event) -> None:
        buffer = event.app.current_buffer
        suggestion = buffer.suggestion

        if suggestion and suggestion.text:
            buffer.insert_text(suggestion.text)
            return

        if buffer.complete_state:
            buffer.complete_next()
            return

        buffer.start_completion(select_first=False)

    @bindings.add("s-tab")
    def _(event) -> None:
        buffer = event.app.current_buffer
        if buffer.complete_state:
            buffer.complete_previous()
            return

        buffer.start_completion(select_first=False)

    @bindings.add("c-space")
    def _(event) -> None:
        event.app.current_buffer.start_completion(select_first=False)

    @bindings.add("enter")
    def _(event) -> None:
        buffer = event.app.current_buffer
        if buffer.complete_state and buffer.complete_state.current_completion:
            buffer.apply_completion(buffer.complete_state.current_completion)
            return

        buffer.validate_and_handle()

    return bindings


class ChatCompleter(Completer):
    def __init__(
        self,
        question_supplier,
        model_supplier,
        database_supplier,
        resume_point_supplier,
    ):
        self.question_supplier = question_supplier
        self.model_supplier = model_supplier
        self.database_supplier = database_supplier
        self.resume_point_supplier = resume_point_supplier

    def _command_completions(self, command: str, remainder: str) -> Iterable[Completion]:
        remainder = remainder or ""
        remainder_lower = remainder.lower()

        if command in {"/database", "/db"}:
            for name in self.database_supplier():
                if not remainder or name.lower().startswith(remainder_lower):
                    yield Completion(name, start_position=-len(remainder), display_meta="database")
            return

        if command in {"/model", "/m"}:
            for index, model in enumerate(self.model_supplier()):
                model_ref = f"{model['provider']}/{model['model_name']}"
                choices = [str(index), str(index - len(self.model_supplier())), model_ref, model["model_name"]]
                for choice in choices:
                    if not remainder or choice.lower().startswith(remainder_lower):
                        yield Completion(
                            choice,
                            start_position=-len(remainder),
                            display_meta=f"model {index}",
                        )
            return

        if command in {"/iterations", "/iter"}:
            for choice in ITERATION_PRESETS:
                choice_text = str(choice)
                if not remainder or choice_text.startswith(remainder_lower):
                    yield Completion(choice_text, start_position=-len(remainder), display_meta="iterations")
            return

        if command in {"/resume", "/recover"}:
            for choice in self.resume_point_supplier():
                if not remainder or choice.startswith(remainder_lower):
                    yield Completion(choice, start_position=-len(remainder), display_meta="iteration")
            return

        if command == "/schema":
            for choice in ("default", "reset"):
                if not remainder or choice.startswith(remainder_lower):
                    yield Completion(choice, start_position=-len(remainder), display_meta="schema")
            return

        if command in {"/sql", "/last-sql"}:
            for choice in ("show", "copy"):
                if not remainder or choice.startswith(remainder_lower):
                    yield Completion(choice, start_position=-len(remainder), display_meta="sql")

    def _inline_command_choices(self, command: str) -> Iterable[Completion]:
        if command in {"/database", "/db"}:
            for name in self.database_supplier():
                profile = load_database_profile(name)
                yield Completion(
                    f"/database {name}",
                    start_position=-len(command),
                    display=name,
                    display_meta=f"{profile.default_schema} schema",
                )
            return

        if command in {"/model", "/m"}:
            models = self.model_supplier()
            for index, model in enumerate(models):
                model_ref = f"{model['provider']}/{model['model_name']}"
                yield Completion(
                    f"/model {index}",
                    start_position=-len(command),
                    display=f"{index}  {model_ref}",
                    display_meta="model",
                )
            return

        if command in {"/iterations", "/iter"}:
            for choice in ITERATION_PRESETS:
                yield Completion(
                    f"/iterations {choice}",
                    start_position=-len(command),
                    display=f"{choice} iterations",
                    display_meta="limit",
                )
            return

        if command in {"/resume", "/recover"}:
            for choice in self.resume_point_supplier():
                yield Completion(
                    f"/resume {choice}",
                    start_position=-len(command),
                    display=f"resume {choice}",
                    display_meta="iteration",
                )
            return

        if command in {"/sql", "/last-sql"}:
            yield Completion(
                "/sql",
                start_position=-len(command),
                display="show last SQL",
                display_meta="sql",
            )
            yield Completion(
                "/sql copy",
                start_position=-len(command),
                display="copy last SQL",
                display_meta="sql",
            )
            return

    def get_completions(self, document, complete_event):
        raw_text = document.text_before_cursor
        stripped = raw_text.lstrip()

        if stripped.startswith("/"):
            exact_inline_commands = {
                "/model", "/m", "/database", "/db", "/iterations", "/iter", "/resume", "/recover", "/sql", "/last-sql"
            }
            if stripped.lower() in exact_inline_commands:
                yield from self._inline_command_choices(stripped.lower())
                return

            if " " not in stripped:
                commands = [
                    "/help",
                    "/status",
                    "/models",
                    "/model",
                    "/databases",
                    "/database",
                    "/iterations",
                    "/last-run",
                    "/resume",
                    "/sql",
                    "/schema",
                    "/clear",
                    "/exit",
                    "/quit",
                ]
                lowered = stripped.lower()
                for command in commands:
                    if not lowered or command.startswith(lowered):
                        yield Completion(command, start_position=-len(stripped), display_meta="command")
                return

            command, remainder = stripped.split(" ", 1)
            yield from self._command_completions(command.lower(), remainder)
            return

        prefix = stripped.casefold()
        suggestions = self.question_supplier()
        max_suggestions = 20
        ranked: list[str] = []
        secondary: list[str] = []

        if not prefix:
            return

        for question in suggestions:
            candidate = question.strip()
            if not candidate:
                continue

            if candidate == stripped:
                continue

            normalized = candidate.casefold()
            if prefix:
                if normalized.startswith(prefix):
                    ranked.append(candidate)
                elif prefix in normalized:
                    secondary.append(candidate)
                continue

            ranked.append(candidate)

        for candidate in ranked + secondary:
            yield Completion(candidate, start_position=-len(raw_text), display_meta="past conversation")
            max_suggestions -= 1
            if max_suggestions <= 0:
                break


def _print_session_status(state: SessionState, models: list[dict]) -> None:
    summary = Table.grid(expand=True, padding=(0, 2))
    summary.add_column(style="bold #94a3b8", justify="right")
    summary.add_column(style="#e2e8f0", ratio=3)
    summary.add_column(style="bold #94a3b8", justify="right")
    summary.add_column(style="#e2e8f0", ratio=3)
    summary.add_row("Database", state.database, "Model", _model_ref(state.model_index, models))
    summary.add_row("Schema", state.effective_schema, "Iterations", str(state.max_iterations))
    console.print(Panel(
        summary,
        title="[bold #38bdf8]Session[/bold #38bdf8]",
        border_style="#155e75",
        box=box.ROUNDED,
        padding=(0, 1),
    ))


def _print_help(models: list[dict]) -> None:
    commands = Table(box=box.ROUNDED, show_header=True, header_style="bold #67e8f9", expand=True)
    commands.add_column("Command")
    commands.add_column("What it does")
    commands.add_row("/help", "Show this help.")
    commands.add_row("/status", "Show the current model, database, schema, and iteration limit.")
    commands.add_row("/models", f"List available models from {MODELS_CONFIG_PATH.name}.")
    commands.add_row("/model", "Show inline model suggestions under the prompt.")
    commands.add_row("/model 5", "Switch to a model by index or provider/model name.")
    commands.add_row("/databases", "List available database profiles.")
    commands.add_row("/database", "Show inline database suggestions under the prompt.")
    commands.add_row("/database dw_mgi", "Switch the active database and reset schema to its default.")
    commands.add_row("/iterations", "Show inline iteration-limit suggestions under the prompt.")
    commands.add_row("/iterations 60", "Set the max number of agent iterations.")
    commands.add_row("/last-run", "Show the latest saved run and its available restart iterations.")
    commands.add_row("/resume 4", "Rewind the latest run to iteration 4 and continue from there.")
    commands.add_row("/sql", "Show the latest generated SQL (session memory or latest saved run).")
    commands.add_row("/sql copy", "Copy the latest generated SQL to clipboard.")
    commands.add_row("/schema gold", "Override the schema. Use /schema default to reset.")
    commands.add_row("/clear", "Clear the terminal and redraw the session header.")
    commands.add_row("/exit", "Leave the chat session.")

    console.print(Panel(
        commands,
        title="[bold #14b8a6]Commands[/bold #14b8a6]",
        border_style="#14b8a6",
        box=box.ROUNDED,
    ))
    console.print(
        f"[dim]Tips:[/dim] suggestions appear automatically while you type. "
        f"Use [cyan]Up/Down[/cyan] to browse history and menus, [cyan]Tab[/cyan] to accept or advance, "
        f"[cyan]Shift-Tab[/cyan] to move backward, "
        f"and [cyan]/models[/cyan] shows the full model list ({len(models)} models)."
    )


def _print_models(models: list[dict]) -> None:
    table = Table(box=box.ROUNDED, header_style="bold #67e8f9", expand=True)
    table.add_column("Index", justify="right")
    table.add_column("Negative", justify="right")
    table.add_column("Provider")
    table.add_column("Model")

    for index, model in enumerate(models):
        table.add_row(
            str(index),
            str(index - len(models)),
            model["provider"],
            model["model_name"],
        )

    console.print(table)


def _print_databases() -> None:
    table = Table(box=box.ROUNDED, header_style="bold #67e8f9", expand=True)
    table.add_column("Database")
    table.add_column("Default Schema")
    table.add_column("Description")

    for name in available_database_names():
        profile = load_database_profile(name)
        table.add_row(profile.name, profile.default_schema, profile.description or "-")

    console.print(table)


def _clear_screen(state: SessionState, models: list[dict]) -> None:
    console.clear()
    _print_session_status(state, models)
    console.print()


def _handle_command(
    command_line: str,
    state: SessionState,
    models: list[dict],
    *,
    show_last_run,
    resume_last_run,
    show_last_sql,
) -> bool:
    try:
        parts = shlex.split(command_line)
    except ValueError as error:
        console.print(f"[red]Invalid command:[/red] {error}")
        return True

    if not parts:
        return True

    command = parts[0].lower()

    if command in {"/exit", "/quit"}:
        return False

    if command == "/help":
        _print_help(models)
        return True

    if command in {"/clear", "/cls"}:
        _clear_screen(state, models)
        return True

    if command == "/status":
        _print_session_status(state, models)
        return True

    if command == "/models":
        _print_models(models)
        return True

    if command == "/last-run":
        show_last_run()
        return True

    if command in {"/sql", "/last-sql"}:
        if len(parts) == 1:
            show_last_sql(copy_to_clipboard=False)
            return True

        if len(parts) != 2:
            console.print("[yellow]Usage:[/yellow] /sql [show|copy]")
            return True

        action = parts[1].lower()
        if action in {"show", "print"}:
            show_last_sql(copy_to_clipboard=False)
            return True

        if action in {"copy", "cp"}:
            show_last_sql(copy_to_clipboard=True)
            return True

        console.print("[yellow]Usage:[/yellow] /sql [show|copy]")
        return True

    if command in {"/databases", "/dbs"}:
        _print_databases()
        return True

    if command in {"/model", "/m"}:
        if len(parts) == 1:
            console.print("[dim]Start typing after /model and the suggestions will appear automatically.[/dim]")
            return True

        if len(parts) != 2:
            console.print("[yellow]Usage:[/yellow] /model [index|provider/model|model_name]")
            return True

        try:
            state.model_index = _resolve_model_index(parts[1], models)
        except ValueError as error:
            console.print(f"[red]{error}[/red]")
            return True

        console.print(f"[green]Switched model to[/green] [cyan]{_model_ref(state.model_index, models)}[/cyan]")
        return True

    if command in {"/database", "/db"}:
        if len(parts) == 1:
            console.print("[dim]Start typing after /database and the suggestions will appear automatically.[/dim]")
            return True

        if len(parts) != 2:
            console.print("[yellow]Usage:[/yellow] /database [name]")
            return True

        database_name = parts[1]
        try:
            load_database_profile(database_name)
        except ValueError as error:
            console.print(f"[red]{error}[/red]")
            return True

        state.database = database_name
        state.schema_override = None
        console.print(
            f"[green]Switched database to[/green] [cyan]{state.database}[/cyan] "
            f"[dim](schema reset to {state.effective_schema})[/dim]"
        )
        return True

    if command in {"/iterations", "/iter"}:
        if len(parts) == 1:
            console.print("[dim]Start typing after /iterations and the suggestions will appear automatically.[/dim]")
            return True

        if len(parts) != 2:
            console.print("[yellow]Usage:[/yellow] /iterations [positive_integer]")
            return True

        try:
            state.max_iterations = _positive_int(parts[1])
        except ValueError as error:
            console.print(f"[red]{error}[/red]")
            return True

        console.print(f"[green]Set max iterations to[/green] [cyan]{state.max_iterations}[/cyan]")
        return True

    if command in {"/resume", "/recover"}:
        if len(parts) == 1:
            resume_last_run(None)
            return True

        if len(parts) != 2:
            console.print("[yellow]Usage:[/yellow] /resume [iteration]")
            return True

        try:
            iteration = int(parts[1])
            if iteration < 0:
                raise ValueError("Iteration must be non-negative.")
        except ValueError as error:
            console.print(f"[red]{error}[/red]")
            return True

        resume_last_run(iteration)
        return True

    if command == "/schema":
        if len(parts) != 2:
            console.print("[yellow]Usage:[/yellow] /schema <name|default>")
            return True

        value = parts[1]
        if value.lower() in {"default", "reset"}:
            state.schema_override = None
            console.print(f"[green]Schema reset to[/green] [cyan]{state.effective_schema}[/cyan]")
            return True

        state.schema_override = value
        console.print(f"[green]Schema override set to[/green] [cyan]{state.effective_schema}[/cyan]")
        return True

    console.print(f"[yellow]Unknown command:[/yellow] {parts[0]} [dim](use /help)[/dim]")
    return True


def run_session(model_index: int, database: str, schema: str | None, max_iterations: int) -> None:
    models = _load_models()
    model_index = _resolve_model_index(str(model_index), models)
    load_database_profile(database)
    state = SessionState(
        model_index=model_index,
        database=database,
        schema_override=schema,
        max_iterations=max_iterations,
    )
    question_cache: dict[str, list[str]] = {}

    CHAT_HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    history = FileHistory(str(CHAT_HISTORY_FILE))
    _seed_history_from_saved_conversations(history)

    def current_questions() -> list[str]:
        if state.database not in question_cache:
            question_cache[state.database] = _load_past_questions(state.database)
        return question_cache[state.database]

    def resolve_last_run() -> SavedRun | None:
        candidates: list[Path] = []
        if state.last_run_file:
            candidates.append(Path(state.last_run_file))

        latest = _find_latest_conversation_file()
        if latest is not None:
            candidates.append(latest)

        preferred = _find_latest_conversation_file(state.database)
        if preferred is not None:
            candidates.append(preferred)

        seen: set[Path] = set()
        for candidate in candidates:
            resolved = candidate.expanduser().resolve()
            if resolved in seen or not resolved.exists():
                continue
            seen.add(resolved)
            try:
                saved_run = _load_saved_run(resolved, fallback_max_iterations=state.max_iterations)
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            state.last_run_file = str(saved_run.conversation_file)
            return saved_run

        return None

    def current_resume_choices() -> list[str]:
        saved_run = resolve_last_run()
        if saved_run is None:
            return []
        return [str(iteration) for iteration in saved_run.available_iterations]

    def remember_question(question: str) -> None:
        current_database_questions = current_questions()
        if question.casefold() not in {item.casefold() for item in current_database_questions}:
            current_database_questions.insert(0, question)

    def sync_state_with_saved_run(saved_run: SavedRun) -> None:
        state.model_index = _resolve_saved_model_index(saved_run, models)
        state.database = saved_run.database
        profile = load_database_profile(saved_run.database)
        if saved_run.schema and saved_run.schema != profile.default_schema:
            state.schema_override = saved_run.schema
        else:
            state.schema_override = None
        state.max_iterations = saved_run.max_iterations
        state.last_run_file = str(saved_run.conversation_file)
        if saved_run.sql_query:
            state.last_sql = saved_run.sql_query

    def handle_run_result(result: dict | None) -> None:
        if result is None:
            return

        sql_query = _extract_sql_query(result)
        if sql_query:
            state.last_sql = sql_query

        conversation_file = result.get("conversation_file")
        saved_run = None
        if conversation_file:
            state.last_run_file = conversation_file
            try:
                saved_run = _load_saved_run(conversation_file, fallback_max_iterations=state.max_iterations)
            except (OSError, json.JSONDecodeError, ValueError):
                saved_run = None

        console.print()
        _print_result(result)
        console.print()

        if saved_run is not None:
            _print_resume_hint(saved_run)
            console.print()

        if result.get("status") == "interrupted":
            return

        if sql_query:
            try:
                if _prompt_copy_sql():
                    _copy_sql_with_feedback(sql_query)
                else:
                    console.print("[dim]SQL not copied.[/dim]")
            except (KeyboardInterrupt, EOFError):
                console.print("[dim]SQL copy skipped.[/dim]")
            console.print()

        try:
            accept = _prompt_accept_conversation()
        except (KeyboardInterrupt, EOFError):
            accept = False

        if accept:
            _accept_conversation(result, state.database)
        else:
            console.print("[dim]Kept local only.[/dim]")

    def show_last_run() -> None:
        saved_run = resolve_last_run()
        if saved_run is None:
            console.print("[yellow]No saved run found yet.[/yellow]")
            return
        _print_saved_run(saved_run)

    def show_last_sql(copy_to_clipboard: bool = False) -> None:
        sql_query = state.last_sql
        source = "current session"

        if not sql_query:
            saved_run = resolve_last_run()
            if saved_run is not None and saved_run.sql_query:
                sql_query = saved_run.sql_query
                source = saved_run.conversation_file.name
                state.last_sql = sql_query

        if not sql_query:
            console.print("[yellow]No SQL found yet. Run a query first or use /last-run.[/yellow]")
            return

        _print_sql_panel(sql_query, title="[bold #34d399]Last SQL[/bold #34d399]")
        console.print(f"[dim]Source:[/dim] {source}")

        if copy_to_clipboard:
            _copy_sql_with_feedback(sql_query)

    def resume_last_run(iteration: int | None) -> None:
        saved_run = resolve_last_run()
        if saved_run is None:
            console.print("[yellow]No saved run found yet.[/yellow]")
            return

        if iteration is None:
            _print_saved_run(saved_run)
            return

        try:
            resume_state = _build_resume_state(saved_run, iteration)
            sync_state_with_saved_run(saved_run)
        except ValueError as error:
            console.print(f"[red]{error}[/red]")
            console.print()
            _print_saved_run(saved_run)
            return

        remember_question(saved_run.question)
        console.print(
            f"[green]Resuming[/green] [cyan]{saved_run.conversation_file.name}[/cyan] "
            f"[green]from iteration[/green] [cyan]{iteration}[/cyan]"
        )
        console.print()

        result = _run_with_clarifications(
            saved_run.question,
            model_index=state.model_index,
            database=state.database,
            schema=state.schema_override,
            max_iterations=state.max_iterations,
            resume_state=resume_state,
            return_interrupted_result=True,
        )
        handle_run_result(result)

    session = PromptSession(
        history=history,
        auto_suggest=AutoSuggestFromHistory(),
        completer=ChatCompleter(
            question_supplier=current_questions,
            model_supplier=lambda: models,
            database_supplier=available_database_names,
            resume_point_supplier=current_resume_choices,
        ),
        key_bindings=_build_key_bindings(),
        complete_style=CompleteStyle.COLUMN,
        complete_while_typing=True,
        enable_history_search=True,
        search_ignore_case=True,
        reserve_space_for_menu=6,
        style=CLI_STYLE,
        mouse_support=True,
    )

    _print_session_status(state, models)
    console.print()

    while True:
        console.print(Rule(style="#1e293b"))
        try:
            question = session.prompt(
                _prompt_message(state),
                rprompt=_prompt_rprompt(state),
                placeholder=HTML("<placeholder>Ask about the active database or type /help</placeholder>"),
            ).strip()
        except (KeyboardInterrupt, EOFError):
            break

        if not question:
            continue

        if question.lower() in {"exit", "quit"}:
            break

        if question.startswith("/"):
            if not _handle_command(
                question,
                state,
                models,
                show_last_run=show_last_run,
                resume_last_run=resume_last_run,
                show_last_sql=show_last_sql,
            ):
                break
            console.print()
            continue

        remember_question(question)

        console.print()

        try:
            result = _run_with_clarifications(
                question,
                model_index=state.model_index,
                database=state.database,
                schema=state.schema_override,
                max_iterations=state.max_iterations,
                return_interrupted_result=True,
            )
        except KeyboardInterrupt:
            console.print("\n[yellow]Interrupted.[/yellow]")
            continue

        handle_run_result(result)

    console.print(Rule("[dim]Session ended[/dim]", style="#1e293b"))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Interactive SQL agent chat",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--database", "-d",
        default=DEFAULT_DATABASE,
        help="Database profile name.",
    )
    parser.add_argument(
        "--model", "-m",
        type=int,
        default=0,
        help="Model index from models.yaml.",
    )
    parser.add_argument(
        "--schema", "-s",
        default=None,
        help="Optional schema override. Defaults to the selected database profile schema.",
    )
    parser.add_argument(
        "--max-iterations", "-i",
        type=_positive_int,
        default=DEFAULT_MAX_ITERATIONS,
        help="Maximum number of agent iterations before the final-answer fallback.",
    )
    parser.add_argument(
        "--list-databases",
        action="store_true",
        help="List available database profiles and exit.",
    )
    args = parser.parse_args()

    if args.list_databases:
        for name in available_database_names():
            console.print(name)
        return

    run_session(
        model_index=args.model,
        database=args.database,
        schema=args.schema,
        max_iterations=args.max_iterations,
    )


if __name__ == "__main__":
    main()
