# sql_agent.py

import copy
import os
import json
import yaml
import csv
import re
import uuid
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import psycopg2
from pathlib import Path
from dataclasses import dataclass
from typing import Dict, Any, List, Tuple
from datetime import datetime
from psycopg2 import sql as psycopg_sql

from rich.console import Console
from rich.panel import Panel
from rich.rule import Rule
from rich.syntax import Syntax
from rich.text import Text
from agent.core.database_profiles import (
    DEFAULT_DATABASE,
    DatabaseProfile,
    load_database_profile,
)
from agent.core.llm_client import completion

_console = Console()


class AgentToolError(Exception):
    """Raised when a tool response contains a fatal tool error marker during the agent loop."""
    pass


@dataclass
class ToolExecutionResult:
    """Structured tool result so the agent can distinguish SQL errors from normal text."""
    content: str
    is_error: bool = False


AGENT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_SCHEMA = load_database_profile(DEFAULT_DATABASE).default_schema
DEFAULT_SQL_RESULT_MAX_ROWS = 10
DEFAULT_SQL_RESULT_MAX_CELL_CHARS = 50
MAX_SQL_RESULT_TOKENS = 2000
MAX_SQL_RESULT_MAX_ROWS = 200
MAX_SQL_RESULT_MAX_CELL_CHARS = 500
MAX_TOOL_RESULT_DISPLAY_CHARS = 3000
REPEATED_TOOL_BATCH_WARNING_THRESHOLD = 3


class SQLAgent:
    """
    An agent-based Text-to-SQL converter that explores the database before generating queries.
    """
    
    def __init__(
        self, 
        config_path: str = str(AGENT_DIR / "config" / "models.yaml"), 
        model_index: int = 0, 
        database: str = DEFAULT_DATABASE,
        schema: str | None = None,
        output_dir: str = None,
        conversation_output_dir: str | None = None,
        verbose: int = 2,
        strict_tool_errors: bool = False
    ):
        """Initialize the SQL Agent."""
        self.database_profile: DatabaseProfile = load_database_profile(database)
        self.database_name = self.database_profile.name
        self.schema = schema or self.database_profile.default_schema
        self.metadata_dir = self.database_profile.metadata_dir
        self.prompt_context = self.database_profile.prompt_context.strip()
        self.connection_config = dict(self.database_profile.connection)

        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)
        self.models = config["models"]
        self.model_index = model_index
        self.verbose = verbose
        self.strict_tool_errors = strict_tool_errors
        
        # Set output directory - default to ./output/tables/<database>
        if output_dir is None:
            self.output_dir = str(AGENT_DIR / "output" / "tables" / self.database_profile.output_subdir)
        else:
            self.output_dir = output_dir
        self.conversation_output_dir = (
            Path(conversation_output_dir).expanduser().resolve()
            if conversation_output_dir is not None
            else None
        )
        
        # Load database metadata
        self.database_overview = self._load_metadata_file("database_overview.md")
        self.tables_list = self._load_metadata_file("tables_list.md")
        self._run_state_lock = threading.Lock()
        self._relation_exists_cache: dict[str, bool] = {}
        self._reset_run_state()
        
        # Define tools
        self.tools = self._define_tools()
    
    def _load_metadata_file(self, path: str) -> str:
        """Load a file or return empty string if not found."""
        file_path = self.metadata_dir / path
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return ""
    
    @staticmethod
    def _clean_json(json_string: str) -> dict:
        """Clean and parse JSON from model response that may have markdown formatting."""
        # Remove markdown code blocks
        json_string = re.sub(r"```json\s*\n?", "", json_string)
        json_string = re.sub(r"```\s*\n?", "", json_string)
        json_string = json_string.strip()
        return json.loads(json_string)
    
    def _parse_table_name(self, table_name: str) -> Tuple[str, str]:
        """
        Parse a table name that might include schema.
        Returns (schema, table) tuple.
        """
        if "." in table_name:
            parts = table_name.split(".", 1)
            return parts[0], parts[1]
        return self.schema, table_name
    
    def _format_table_ref(self, table_name: str) -> str:
        """
        Format a table reference for SQL, handling schema-qualified names.
        """
        schema, table = self._parse_table_name(table_name)
        return f"{schema}.{table}"

    def _normalize_table_tracking_name(self, table_name: str) -> str:
        """Normalize a table name for internal tracking across tool calls."""
        cleaned = re.sub(r'\s+', '', table_name.replace('"', ""))
        schema, table = self._parse_table_name(cleaned)
        return f"{schema.lower()}.{table.lower()}"

    def _reset_run_state(self) -> None:
        """Reset per-run state used to guide and validate tool usage."""
        with self._run_state_lock:
            self._schema_inspected_tables: set[str] = set()
            self._successful_execute_sql_calls = 0
            self._last_tool_batch_signature: tuple[str, ...] | None = None
            self._consecutive_identical_tool_batches = 0
            self._last_warned_tool_batch_signature: tuple[str, ...] | None = None

    def _restore_run_state_from_messages(self, messages: list[dict[str, Any]]) -> None:
        """Reconstruct per-run tool state from a resumed transcript."""
        self._reset_run_state()

        tool_call_lookup: dict[str, dict[str, Any]] = {}

        for message in messages:
            if not isinstance(message, dict):
                continue

            for tool_call in message.get("tool_calls", []) or []:
                function = tool_call.get("function", {}) or {}
                try:
                    arguments = json.loads(function.get("arguments", "{}"))
                except json.JSONDecodeError:
                    arguments = {}
                tool_call_lookup[tool_call.get("id")] = {
                    "name": function.get("name"),
                    "arguments": arguments,
                }

            if message.get("role") == "assistant" and (message.get("tool_calls") or []):
                parsed_tool_calls: list[dict[str, Any]] = []
                for tool_call in message.get("tool_calls", []) or []:
                    tool_call_data = tool_call_lookup.get(tool_call.get("id"), {})
                    parsed_tool_calls.append(
                        {
                            "function_name": tool_call_data.get("name"),
                            "function_args": tool_call_data.get("arguments", {}),
                        }
                    )
                self._update_tool_batch_loop_state(parsed_tool_calls)
                continue

            if message.get("role") != "tool":
                continue

            function_name = message.get("name")
            tool_call_data = tool_call_lookup.get(message.get("tool_call_id"), {})
            function_args = tool_call_data.get("arguments", {})
            content = str(message.get("content", ""))

            if function_name == "get_table_schema":
                table_name = function_args.get("table_name")
                if table_name and not self._looks_like_schema_error(content):
                    with self._run_state_lock:
                        self._schema_inspected_tables.add(
                            self._normalize_table_tracking_name(table_name)
                        )
            elif function_name == "execute_sql" and self._looks_like_successful_query_result(content):
                with self._run_state_lock:
                    self._successful_execute_sql_calls += 1
    
    def _get_connection(self):
        """Get a database connection with proper encoding, search path, and query timeout."""
        conn = psycopg2.connect(
            **self.connection_config,
            client_encoding=self.database_profile.client_encoding,
        )
        with conn.cursor() as cur:
            cur.execute(
                psycopg_sql.SQL("SET search_path TO {}, public;").format(
                    psycopg_sql.Identifier(self.schema)
                )
            )
            cur.execute(
                psycopg_sql.SQL("SET statement_timeout TO {};").format(
                    psycopg_sql.Literal(self.database_profile.statement_timeout)
                )
            )
        return conn

    @staticmethod
    def _raw_database_error(exception: Exception) -> str:
        """Return the database error as close as possible to what PostgreSQL emitted."""
        raw_error = getattr(exception, "pgerror", None)
        if raw_error:
            return raw_error.rstrip()
        return str(exception).rstrip()

    @classmethod
    def _format_sql_error(cls, exception: Exception) -> str:
        """Prefix raw database errors to simplify downstream detection."""
        return f"SQL_ERROR: {cls._raw_database_error(exception)}"

    @staticmethod
    def _is_openrouter_model(model_config: dict[str, Any]) -> bool:
        """Return whether the model is routed through OpenRouter."""
        provider = str(model_config.get("provider") or "").strip().lower()
        if provider == "openrouter":
            return True

        base_url = str(model_config.get("base_url") or "").strip().lower()
        return "openrouter.ai" in base_url

    @staticmethod
    def _is_tool_choice_compat_error(exception: Exception) -> bool:
        """Detect provider errors that indicate unsupported tool_choice values."""
        message = str(exception).lower()
        if "tool_choice" not in message:
            return False
        return (
            "no endpoints found" in message
            or "does not support" in message
            or "unsupported" in message
            or "invalid value" in message
            or "rejected" in message
            or "reject" in message
        )

    @staticmethod
    def _coerce_model_reasoning_config(model_config: dict[str, Any]) -> dict[str, Any] | None:
        """Normalize model-level reasoning config from YAML into an API-ready dict."""
        reasoning = model_config.get("reasoning")
        if reasoning is None:
            return None
        if isinstance(reasoning, bool):
            return {"enabled": reasoning}
        if isinstance(reasoning, dict):
            normalized = {key: value for key, value in reasoning.items() if value is not None}
            return normalized or None
        return None

    @classmethod
    def _build_model_extra_body(cls, model_config: dict[str, Any]) -> dict[str, Any]:
        """Merge raw extra_body config with normalized convenience fields like reasoning."""
        raw_extra_body = model_config.get("extra_body")
        extra_body = copy.deepcopy(raw_extra_body) if isinstance(raw_extra_body, dict) else {}

        reasoning_config = cls._coerce_model_reasoning_config(model_config)
        if reasoning_config:
            existing_reasoning = extra_body.get("reasoning")
            if isinstance(existing_reasoning, dict):
                merged_reasoning = dict(existing_reasoning)
                merged_reasoning.update(reasoning_config)
                extra_body["reasoning"] = merged_reasoning
            else:
                extra_body["reasoning"] = reasoning_config

        return extra_body

    @staticmethod
    def _format_reasoning_for_display(reasoning_value: Any) -> str | None:
        """Convert provider-specific reasoning payloads into readable console text."""
        if reasoning_value in (None, "", [], {}):
            return None
        if isinstance(reasoning_value, str):
            return reasoning_value
        try:
            return json.dumps(reasoning_value, indent=2, ensure_ascii=False)
        except TypeError:
            return str(reasoning_value)
    
    def _define_tools(self) -> List[Dict]:
        """Define as ferramentas disponíveis para o agente."""
        return [
            {
                "type": "function",
                "function": {
                    "name": "get_table_schema",
                    "description": (
                        "Retorna colunas, tipos de dados e metadados de uma tabela específica. "
                        "Aceita nome simples ('tabela') ou qualificado ('schema.tabela'). "
                        "Use antes de escrever SQL com colunas dessa tabela. "
                        "Se houver mais de uma tabela candidata, você pode pedir vários schemas na mesma resposta."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "table_name": {
                                "type": "string",
                                "description": "Nome da tabela, podendo ser simples ('tabela') ou qualificado com schema ('schema.tabela')."
                            }
                        },
                        "required": ["table_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "execute_sql",
                    "description": (
                        f"Executa SQL APENAS para exploração e validação no banco ativo "
                        f"(search_path='{self.schema}'). Esta ferramenta nunca encerra o agente. "
                        "Antes de usar qualquer tabela aqui, veja o schema dela com `get_table_schema`. "
                        "Cada consulta é autocontida e independente, então repita CTEs, joins e filtros "
                        "quando necessário. O retorno vem em português, normalmente apenas como tabela Markdown; "
                        "avisos compactos aparecem só quando houver 0 linhas, truncamento ou limite de prévia/tokens. "
                        f"Por padrão, a prévia é truncada para {DEFAULT_SQL_RESULT_MAX_ROWS} linhas e "
                        f"{DEFAULT_SQL_RESULT_MAX_CELL_CHARS} caracteres por célula. Você pode aumentar "
                        "isso com `max_rows` e `max_cell_chars` quando realmente precisar. "
                        "Se houver hipóteses independentes, você pode chamar múltiplos `execute_sql` na mesma resposta. "
                        "Se a consulta falhar, o retorno virá com o prefixo `SQL_ERROR:` seguido da mensagem original do banco. "
                        f"Independentemente do pedido, existe um teto rígido de ~{MAX_SQL_RESULT_TOKENS} tokens."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "sql": {
                                "type": "string",
                                "description": "Consulta SQL exploratória autocontida."
                            },
                            "max_rows": {
                                "type": "integer",
                                "default": DEFAULT_SQL_RESULT_MAX_ROWS,
                                "description": (
                                    f"Quantidade máxima de linhas na prévia Markdown. Padrão: "
                                    f"{DEFAULT_SQL_RESULT_MAX_ROWS}. Aumente só quando necessário."
                                )
                            },
                            "max_cell_chars": {
                                "type": "integer",
                                "default": DEFAULT_SQL_RESULT_MAX_CELL_CHARS,
                                "description": (
                                    f"Quantidade máxima de caracteres por célula na prévia Markdown. "
                                    f"Padrão: {DEFAULT_SQL_RESULT_MAX_CELL_CHARS}. Aumente só quando necessário."
                                )
                            }
                        },
                        "required": ["sql"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "final_answer",
                    "description": (
                        "ÚNICA ferramenta permitida para encerrar a execução. Escolha `answer_type` entre "
                        "`sql`, `clarification` ou `unanswerable`. "
                        "Se `answer_type=\"sql\"`, preencha `sql_explanation` e `sql` nesta ordem e deixe "
                        "`text` vazio. A SQL será executada e, se for válida, os resultados serão exportados. "
                        "Se a SQL correta retornar 0 linhas, isso continua sendo uma resposta válida. "
                        "Se `answer_type=\"clarification\"` ou `answer_type=\"unanswerable\"`, preencha apenas "
                        "`text` com a mensagem final. Nunca termine com texto livre e nunca termine com `execute_sql`."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "answer_type": {
                                "type": "string",
                                "enum": ["sql", "clarification", "unanswerable"],
                                "description": "Modo final de encerramento."
                            },
                            "sql_explanation": {
                                "type": "string",
                                "description": "Obrigatório quando `answer_type=\"sql\"`. Explicação em português da SQL final."
                            },
                            "sql": {
                                "type": "string",
                                "description": "Obrigatório quando `answer_type=\"sql\"`. Consulta SQL final autocontida."
                            },
                            "text": {
                                "type": "string",
                                "description": "Obrigatório quando `answer_type` for `clarification` ou `unanswerable`."
                            }
                        },
                        "required": ["answer_type"],
                    },
                },
            },
        ]

    def _tables_reference_for_prompt(self) -> str:
        """Return a compact table reference block for the system prompt."""
        if not self.tables_list:
            return (
                "Se precisar descobrir tabelas além das citadas no overview, use `execute_sql` "
                "consultando `information_schema.tables`."
            )
        return f"<tables_reference>\n{self.tables_list.strip()}\n</tables_reference>"

    @staticmethod
    def _strip_sql_comments(sql: str) -> str:
        """Remove SQL comments to simplify lightweight parsing of referenced tables."""
        without_block_comments = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
        return re.sub(r"--.*?$", " ", without_block_comments, flags=re.MULTILINE)

    @staticmethod
    def _skip_sql_whitespace(sql: str, index: int) -> int:
        """Advance an index past SQL whitespace."""
        while index < len(sql) and sql[index].isspace():
            index += 1
        return index

    @staticmethod
    def _skip_sql_quoted(sql: str, index: int, quote_char: str) -> int:
        """Skip a quoted SQL string or identifier, honoring doubled quote escapes."""
        index += 1
        while index < len(sql):
            if sql[index] != quote_char:
                index += 1
                continue
            if index + 1 < len(sql) and sql[index + 1] == quote_char:
                index += 2
                continue
            return index + 1
        return len(sql)

    @staticmethod
    def _read_sql_identifier(sql: str, index: int) -> Tuple[str | None, int]:
        """Read a quoted or unquoted SQL identifier."""
        if index >= len(sql):
            return None, index

        if sql[index] == '"':
            end_index = SQLAgent._skip_sql_quoted(sql, index, '"')
            return sql[index:end_index], end_index

        if not (sql[index].isalpha() or sql[index] == "_"):
            return None, index

        end_index = index + 1
        while end_index < len(sql) and (sql[end_index].isalnum() or sql[end_index] in {"_", "$"}):
            end_index += 1
        return sql[index:end_index], end_index

    @classmethod
    def _find_matching_parenthesis(cls, sql: str, open_index: int) -> int:
        """Return the matching closing parenthesis index, or -1 if not found."""
        depth = 1
        index = open_index + 1

        while index < len(sql):
            char = sql[index]

            if char == "'":
                index = cls._skip_sql_quoted(sql, index, "'")
                continue
            if char == '"':
                index = cls._skip_sql_quoted(sql, index, '"')
                continue
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    return index

            index += 1

        return -1

    @classmethod
    def _looks_like_sql_statement(cls, sql_segment: str) -> bool:
        """Return whether a parenthesized segment looks like a nested SQL statement."""
        index = cls._skip_sql_whitespace(sql_segment, 0)
        keyword, _ = cls._read_sql_identifier(sql_segment, index)
        if keyword is None:
            return False
        return keyword.lower() in {"select", "with", "update", "delete", "insert"}

    def _extract_top_level_cte_names(self, sql: str) -> set[str]:
        """Extract CTE names from a top-level WITH clause."""
        cte_names: set[str] = set()
        index = self._skip_sql_whitespace(sql, 0)
        first_keyword, index = self._read_sql_identifier(sql, index)
        if first_keyword is None or first_keyword.lower() != "with":
            return cte_names

        index = self._skip_sql_whitespace(sql, index)
        maybe_recursive, recursive_end = self._read_sql_identifier(sql, index)
        if maybe_recursive and maybe_recursive.lower() == "recursive":
            index = recursive_end

        while index < len(sql):
            index = self._skip_sql_whitespace(sql, index)
            cte_name, index = self._read_sql_identifier(sql, index)
            if cte_name is None:
                break

            cte_names.add(cte_name.replace('"', "").lower())

            index = self._skip_sql_whitespace(sql, index)
            if index < len(sql) and sql[index] == "(":
                closing_index = self._find_matching_parenthesis(sql, index)
                if closing_index == -1:
                    break
                index = closing_index + 1

            index = self._skip_sql_whitespace(sql, index)
            as_keyword, as_end = self._read_sql_identifier(sql, index)
            if as_keyword is None or as_keyword.lower() != "as":
                break
            index = self._skip_sql_whitespace(sql, as_end)

            materialized_keyword, materialized_end = self._read_sql_identifier(sql, index)
            if materialized_keyword:
                lowered_materialized = materialized_keyword.lower()
                if lowered_materialized == "materialized":
                    index = self._skip_sql_whitespace(sql, materialized_end)
                elif lowered_materialized == "not":
                    next_keyword, next_end = self._read_sql_identifier(
                        sql,
                        self._skip_sql_whitespace(sql, materialized_end),
                    )
                    if next_keyword and next_keyword.lower() == "materialized":
                        index = self._skip_sql_whitespace(sql, next_end)

            if index >= len(sql) or sql[index] != "(":
                break

            closing_index = self._find_matching_parenthesis(sql, index)
            if closing_index == -1:
                break
            index = closing_index + 1

            index = self._skip_sql_whitespace(sql, index)
            if index >= len(sql) or sql[index] != ",":
                break
            index += 1

        return cte_names

    def _parse_relation_reference(self, sql: str, index: int) -> Tuple[str | None, int]:
        """Parse a relation name that follows FROM/JOIN/UPDATE/INTO."""
        index = self._skip_sql_whitespace(sql, index)

        while index < len(sql):
            keyword, keyword_end = self._read_sql_identifier(sql, index)
            if keyword is None or keyword.lower() not in {"only", "lateral"}:
                break
            index = self._skip_sql_whitespace(sql, keyword_end)

        if index >= len(sql) or sql[index] == "(":
            return None, index

        first_part, index = self._read_sql_identifier(sql, index)
        if first_part is None:
            return None, index

        relation_parts = [first_part]
        index = self._skip_sql_whitespace(sql, index)

        if index < len(sql) and sql[index] == ".":
            index = self._skip_sql_whitespace(sql, index + 1)
            second_part, index = self._read_sql_identifier(sql, index)
            if second_part is None:
                return None, index
            relation_parts.append(second_part)
            index = self._skip_sql_whitespace(sql, index)

        if index < len(sql) and sql[index] == "(":
            return None, index

        return ".".join(relation_parts), index

    def _collect_referenced_tables(
        self,
        sql: str,
        inherited_cte_names: set[str],
        tables: list[str],
        seen: set[str],
    ) -> None:
        """Walk a SQL statement recursively and collect real relation references."""
        cte_names = inherited_cte_names | self._extract_top_level_cte_names(sql)
        index = 0

        while index < len(sql):
            char = sql[index]

            if char.isspace():
                index += 1
                continue
            if char == "'":
                index = self._skip_sql_quoted(sql, index, "'")
                continue
            if char == '"':
                index = self._skip_sql_quoted(sql, index, '"')
                continue
            if char == "(":
                closing_index = self._find_matching_parenthesis(sql, index)
                if closing_index == -1:
                    break

                inner_sql = sql[index + 1:closing_index]
                if self._looks_like_sql_statement(inner_sql):
                    self._collect_referenced_tables(inner_sql, cte_names, tables, seen)

                index = closing_index + 1
                continue

            keyword, keyword_end = self._read_sql_identifier(sql, index)
            if keyword is None:
                index += 1
                continue

            lowered_keyword = keyword.lower()
            relation_start = -1

            if lowered_keyword == "delete":
                from_index = self._skip_sql_whitespace(sql, keyword_end)
                maybe_from, from_end = self._read_sql_identifier(sql, from_index)
                if maybe_from and maybe_from.lower() == "from":
                    relation_start = from_end
            elif lowered_keyword in {"from", "join", "update", "into"}:
                relation_start = keyword_end

            if relation_start == -1:
                index = keyword_end
                continue

            relation_name, relation_end = self._parse_relation_reference(sql, relation_start)
            index = max(relation_end, keyword_end)
            if relation_name is None:
                continue

            cleaned_reference = relation_name.replace('"', "")
            lowered_reference = cleaned_reference.lower()

            table_only = lowered_reference.split(".")[-1]
            schema_only = lowered_reference.split(".", 1)[0] if "." in lowered_reference else ""

            if table_only in cte_names:
                continue
            if schema_only in {"information_schema", "pg_catalog"}:
                continue
            if table_only.startswith("pg_"):
                continue

            normalized_reference = self._normalize_table_tracking_name(cleaned_reference)
            if normalized_reference not in seen:
                seen.add(normalized_reference)
                tables.append(normalized_reference)

    def _extract_referenced_tables(self, sql: str) -> list[str]:
        """Extract table names referenced in FROM/JOIN/UPDATE/INTO clauses."""
        normalized_sql = self._strip_sql_comments(sql)
        tables: list[str] = []
        seen: set[str] = set()
        self._collect_referenced_tables(normalized_sql, set(), tables, seen)
        return tables

    def _missing_schema_inspections_for_sql(self, sql: str) -> list[str]:
        """Return referenced tables whose schema has not been inspected yet in this run."""
        referenced_tables = self._extract_referenced_tables(sql)
        with self._run_state_lock:
            known_tables = set(self._schema_inspected_tables)
        return [table for table in referenced_tables if table not in known_tables]

    def _relation_exists(self, relation_name: str) -> bool:
        """Return whether a referenced relation exists as a real table/view in the database."""
        normalized_relation = self._normalize_table_tracking_name(relation_name)
        cached = self._relation_exists_cache.get(normalized_relation)
        if cached is not None:
            return cached

        schema, table = self._parse_table_name(normalized_relation)

        metadata_exists = bool(
            self._load_metadata_file(f"tables/{table}.md")
            or self._load_metadata_file(f"views/{table}.md")
        )
        if metadata_exists:
            self._relation_exists_cache[normalized_relation] = True
            return True

        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT EXISTS (
                            SELECT 1
                            FROM information_schema.tables
                            WHERE table_schema = %s
                              AND table_name = %s
                        )
                        OR EXISTS (
                            SELECT 1
                            FROM information_schema.views
                            WHERE table_schema = %s
                              AND table_name = %s
                        );
                        """,
                        (schema, table, schema, table),
                    )
                    exists = bool(cur.fetchone()[0])
                    self._relation_exists_cache[normalized_relation] = exists
                    return exists
        except Exception:
            self._relation_exists_cache[normalized_relation] = False
            return False

    @staticmethod
    def _looks_like_schema_error(content: str) -> bool:
        """Heuristic for failed schema tool responses when restoring run state."""
        normalized = content.strip().lower()
        return (
            normalized.startswith("tabela '")
            or normalized.startswith("erro ao obter schema:")
            or normalized.startswith("error getting schema:")
        )

    @staticmethod
    def _looks_like_successful_query_result(content: str) -> bool:
        """Heuristic for successful execute_sql outputs when restoring run state."""
        normalized = content.strip()
        return (
            normalized.startswith("| ")
            or normalized.startswith("_Nenhuma linha retornada._")
            or normalized.startswith("Consulta executada com sucesso")
        )

    @staticmethod
    def _tool_call_signature(function_name: str, function_args: dict[str, Any]) -> str:
        """Build a stable signature for loop detection on tool calls."""
        try:
            serialized_args = json.dumps(
                function_args,
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        except TypeError:
            serialized_args = str(function_args)
        return f"{function_name}:{serialized_args}"

    def _tool_batch_signature(self, parsed_tool_calls: list[dict[str, Any]]) -> tuple[str, ...]:
        """Build a stable signature for a batch of tool calls."""
        return tuple(
            self._tool_call_signature(tool_data["function_name"], tool_data["function_args"])
            for tool_data in parsed_tool_calls
        )

    def _update_tool_batch_loop_state(self, parsed_tool_calls: list[dict[str, Any]]) -> None:
        """Track when the assistant repeats the same tool batch over and over."""
        batch_signature = self._tool_batch_signature(parsed_tool_calls)
        if not batch_signature:
            return

        if batch_signature == self._last_tool_batch_signature:
            self._consecutive_identical_tool_batches += 1
            return

        self._last_tool_batch_signature = batch_signature
        self._consecutive_identical_tool_batches = 1
        self._last_warned_tool_batch_signature = None

    def _maybe_build_tool_loop_warning(self, parsed_tool_calls: list[dict[str, Any]]) -> str | None:
        """Return a warning message when the agent appears stuck in a repeated tool loop."""
        self._update_tool_batch_loop_state(parsed_tool_calls)
        batch_signature = self._tool_batch_signature(parsed_tool_calls)
        if not batch_signature:
            return None

        if self._consecutive_identical_tool_batches < REPEATED_TOOL_BATCH_WARNING_THRESHOLD:
            return None
        if self._last_warned_tool_batch_signature == batch_signature:
            return None

        self._last_warned_tool_batch_signature = batch_signature
        function_names = [tool_data["function_name"] for tool_data in parsed_tool_calls]
        unique_function_names = list(dict.fromkeys(function_names))

        if len(parsed_tool_calls) == 1:
            repeated_call_text = (
                f"Você repetiu a chamada `{unique_function_names[0]}` com exatamente os mesmos parâmetros "
                f"{self._consecutive_identical_tool_batches} vezes seguidas."
            )
        else:
            repeated_call_text = (
                "Você repetiu o mesmo lote de chamadas de ferramenta com exatamente os mesmos parâmetros "
                f"{self._consecutive_identical_tool_batches} vezes seguidas "
                f"({', '.join(f'`{name}`' for name in unique_function_names)})."
            )

        return (
            "Aviso do sistema: possível loop infinito de ferramentas. "
            f"{repeated_call_text} "
            "Pare de repetir a mesma chamada. Releia os resultados e erros já obtidos, mude a hipótese, "
            "ajuste a SQL ou finalize com `final_answer` se já houver evidência suficiente."
        )
    
    # ==================== TOOL IMPLEMENTATIONS ====================
    
    def get_table_schema(self, table_name: str) -> ToolExecutionResult:
        """Get schema for a specific table."""
        schema, table = self._parse_table_name(table_name)
        normalized_table_name = self._normalize_table_tracking_name(f"{schema}.{table}")
        
        # First try metadata file
        metadata = self._load_metadata_file(f"tables/{table}.md")
        if metadata:
            with self._run_state_lock:
                self._schema_inspected_tables.add(normalized_table_name)
            return ToolExecutionResult(metadata)
        
        # Fallback: query database
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    # Get columns
                    cur.execute("""
                        SELECT 
                            column_name, 
                            data_type, 
                            is_nullable,
                            column_default,
                            character_maximum_length
                        FROM information_schema.columns
                        WHERE table_schema = %s AND table_name = %s
                        ORDER BY ordinal_position;
                    """, (schema, table))
                    columns = cur.fetchall()
                    
                    if not columns:
                        return ToolExecutionResult(
                            f"Tabela '{schema}.{table}' não encontrada.",
                            is_error=True,
                        )
                    
                    # Get row count
                    cur.execute(f"SELECT COUNT(*) FROM {schema}.{table}")
                    row_count = cur.fetchone()[0]
                    
                    result = "## Metadados da Tabela\n\n"
                    result += "| Campo | Valor |\n"
                    result += "| --- | --- |\n"
                    result += f"| Schema | {schema} |\n"
                    result += f"| Tabela | {table} |\n"
                    result += f"| Nome qualificado | {schema}.{table} |\n"
                    result += f"| Total de linhas | {row_count:,} |\n"
                    result += f"| Total de colunas | {len(columns)} |\n\n"
                    result += "## Colunas\n\n"
                    result += "| Coluna | Tipo | Aceita nulo | Padrão |\n"
                    result += "| --- | --- | --- | --- |\n"
                    
                    for col in columns:
                        col_type = col[1]
                        if col[4]:  # character_maximum_length
                            col_type += f"({col[4]})"
                        result += f"| {col[0]} | {col_type} | {col[2]} | {col[3] or '-'} |\n"
                    
                    with self._run_state_lock:
                        self._schema_inspected_tables.add(normalized_table_name)
                    return ToolExecutionResult(result)
        except Exception as e:
            return ToolExecutionResult(f"Erro ao obter schema: {str(e)}", is_error=True)

    def _run_sql_query(self, sql: str) -> Tuple[List[str] | None, List[tuple] | None] | str:
        """Run SQL and return the result set when the statement is query-like."""
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql)
                    if cur.description is None:
                        return None, None
                    return [desc[0] for desc in cur.description], cur.fetchall()
        except Exception as e:
            return self._format_sql_error(e)

    @staticmethod
    def _normalize_preview_limit(value: int | None, default: int, minimum: int, maximum: int) -> int:
        """Normalize preview limits coming from tool arguments."""
        if value is None:
            return default
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return max(minimum, min(parsed, maximum))

    @staticmethod
    def _approx_token_count(text: str) -> int:
        """Approximate token count conservatively enough for result capping."""
        return len(re.findall(r"\w+|[^\w\s]", text, flags=re.UNICODE))

    @staticmethod
    def _escape_markdown_table_text(text: str) -> str:
        """Escape a string for safe use inside Markdown tables."""
        return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>")

    def _format_markdown_cell(self, value: Any, max_cell_chars: int) -> tuple[str, bool]:
        """Format a SQL cell for Markdown tables, applying truncation when needed."""
        if value is None:
            raw = "NULL"
        else:
            raw = str(value).replace("\r\n", "\n").replace("\r", "\n")
            raw = raw.replace("\n", " <br> ")

        truncated = len(raw) > max_cell_chars
        if truncated:
            raw = raw[:max_cell_chars] + "…"
        return self._escape_markdown_table_text(raw), truncated

    @staticmethod
    def _render_markdown_table(headers: List[str], rows: List[List[str]]) -> str:
        """Render a Markdown table."""
        header_line = "| " + " | ".join(headers) + " |"
        separator_line = "| " + " | ".join("---" for _ in headers) + " |"
        body_lines = ["| " + " | ".join(row) + " |" for row in rows]
        return "\n".join([header_line, separator_line, *body_lines])

    def execute_sql(
        self,
        sql: str,
        max_rows: int = DEFAULT_SQL_RESULT_MAX_ROWS,
        max_cell_chars: int = DEFAULT_SQL_RESULT_MAX_CELL_CHARS,
    ) -> ToolExecutionResult:
        """Execute an exploratory SQL query."""
        missing_schemas = self._missing_schema_inspections_for_sql(sql)
        if missing_schemas:
            real_relations = [table for table in missing_schemas if self._relation_exists(table)]
            derived_relations = [table for table in missing_schemas if table not in real_relations]

            message_parts: list[str] = []
            if real_relations:
                real_display = ", ".join(f"`{table}`" for table in real_relations)
                message_parts.append(
                    "Antes de consultar estas tabelas, veja o schema com `get_table_schema`: "
                    f"{real_display}."
                )
            if derived_relations:
                derived_display = ", ".join(f"`{table}`" for table in derived_relations)
                message_parts.append(
                    f"{derived_display} não parecem ser tabelas reais do banco. "
                    "Isso normalmente acontece quando a query tenta reutilizar uma CTE, subconsulta nomeada "
                    "ou resultado derivado de uma chamada anterior."
                )
                message_parts.append(
                    "Cada `execute_sql` é independente, então repita essas CTEs ou subconsultas dentro da "
                    "mesma query atual, em vez de tentar reutilizá-las de uma execução anterior."
                )
            if not message_parts:
                missing_display = ", ".join(f"`{table}`" for table in missing_schemas)
                message_parts.append(
                    "Antes de consultar estas tabelas, veja o schema com `get_table_schema`: "
                    f"{missing_display}."
                )
            message_parts.append("Não use colunas nem joins sem antes conferir os tipos.")
            return ToolExecutionResult(
                " ".join(message_parts),
                is_error=True,
            )

        query_result = self._run_sql_query(sql)
        if isinstance(query_result, str):
            return ToolExecutionResult(query_result, is_error=True)

        column_names, rows = query_result
        if column_names is None or rows is None:
            with self._run_state_lock:
                self._successful_execute_sql_calls += 1
            return ToolExecutionResult("Consulta executada com sucesso (sem resultado tabular).")

        formatted_result = self._format_results(
            column_names,
            rows,
            max_rows=max_rows,
            max_cell_chars=max_cell_chars,
        )
        with self._run_state_lock:
            self._successful_execute_sql_calls += 1
        return ToolExecutionResult(formatted_result)

    def final_answer(
        self,
        answer_type: str,
        sql_explanation: str = "",
        sql: str = "",
        text: str = "",
    ) -> ToolExecutionResult:
        """Execute the single terminal tool for SQL, clarification, or unanswerable."""
        answer_type = (answer_type or "").strip().lower()

        if answer_type == "sql":
            if not sql_explanation.strip() or not sql.strip():
                return ToolExecutionResult(
                    "ERRO_FINAL_ANSWER: para `answer_type=\"sql\"`, informe `sql_explanation` e `sql`.",
                    is_error=True,
                )

            query_result = self._run_sql_query(sql)
            if isinstance(query_result, str):
                return ToolExecutionResult(query_result, is_error=True)

            column_names, rows = query_result
            if column_names is None or rows is None:
                return ToolExecutionResult(
                    "ERRO_FINAL_ANSWER: a SQL final precisa retornar colunas e linhas.",
                    is_error=True,
                )

            return ToolExecutionResult(self._export_to_csv(sql, column_names, rows, sql_explanation))

        if answer_type == "clarification":
            if not text.strip():
                return ToolExecutionResult(
                    "ERRO_FINAL_ANSWER: para `answer_type=\"clarification\"`, informe `text`.",
                    is_error=True,
                )
            return ToolExecutionResult(
                json.dumps(
                    {"status": "clarification_needed", "message": text.strip()},
                    indent=2,
                    ensure_ascii=False,
                )
            )

        if answer_type == "unanswerable":
            if not text.strip():
                return ToolExecutionResult(
                    "ERRO_FINAL_ANSWER: para `answer_type=\"unanswerable\"`, informe `text`.",
                    is_error=True,
                )
            return ToolExecutionResult(
                json.dumps(
                    {"status": "unanswerable", "message": text.strip()},
                    indent=2,
                    ensure_ascii=False,
                )
            )

        return ToolExecutionResult(
            "ERRO_FINAL_ANSWER: `answer_type` deve ser `sql`, `clarification` ou `unanswerable`.",
            is_error=True,
        )
    
    def _format_results(
        self,
        columns: List[str],
        rows: List[tuple],
        *,
        max_rows: int = DEFAULT_SQL_RESULT_MAX_ROWS,
        max_cell_chars: int = DEFAULT_SQL_RESULT_MAX_CELL_CHARS,
    ) -> str:
        """Format query results as compact Markdown tables with capped preview size."""
        normalized_max_rows = self._normalize_preview_limit(
            max_rows,
            DEFAULT_SQL_RESULT_MAX_ROWS,
            minimum=1,
            maximum=MAX_SQL_RESULT_MAX_ROWS,
        )
        normalized_max_cell_chars = self._normalize_preview_limit(
            max_cell_chars,
            DEFAULT_SQL_RESULT_MAX_CELL_CHARS,
            minimum=8,
            maximum=MAX_SQL_RESULT_MAX_CELL_CHARS,
        )

        escaped_headers = [
            self._escape_markdown_table_text(str(column).replace("\r\n", "\n").replace("\r", "\n"))
            for column in columns
        ]

        sanitized_rows: list[list[str]] = []
        any_cell_truncated = False
        for row in rows[:normalized_max_rows]:
            rendered_row: list[str] = []
            for value in row:
                rendered_cell, cell_truncated = self._format_markdown_cell(value, normalized_max_cell_chars)
                rendered_row.append(rendered_cell)
                any_cell_truncated = any_cell_truncated or cell_truncated
            sanitized_rows.append(rendered_row)

        token_cap_reached = False

        def _render_preview(display_rows: list[list[str]], token_cap_hit: bool) -> str:
            rows_returned = len(rows)
            rows_shown = len(display_rows)

            sections: list[str] = []

            if display_rows:
                sections.append(self._render_markdown_table(escaped_headers, display_rows))
            else:
                sections.append(self._render_markdown_table(escaped_headers, []))
                sections.extend(["", "_Nenhuma linha retornada._"])

            note_parts: list[str] = []
            if rows_returned > normalized_max_rows:
                note_parts.append(
                    f"exibindo {rows_shown:,} de {rows_returned:,} linhas por causa de `max_rows={normalized_max_rows}`"
                )
            if token_cap_hit:
                note_parts.append(
                    f"a prévia atingiu o teto aproximado de {MAX_SQL_RESULT_TOKENS} tokens"
                )
            if any_cell_truncated:
                note_parts.append(
                    f"células longas foram truncadas em {normalized_max_cell_chars} caracteres"
                )
            if note_parts:
                sections.extend(["", "_Prévia:_ " + "; ".join(note_parts) + "."])
            return "\n".join(sections)

        display_rows = list(sanitized_rows)
        while True:
            preview = _render_preview(display_rows, token_cap_reached)
            if self._approx_token_count(preview) <= MAX_SQL_RESULT_TOKENS:
                return preview
            if display_rows:
                display_rows = display_rows[:-1]
                token_cap_reached = True
                continue
            return _render_preview(display_rows, True)
    
    def _serialize_message(self, msg) -> dict:
        """Convert an SDK message object or dict to a JSON-serializable dict."""
        if isinstance(msg, dict):
            return msg
        # OpenAI SDK message object - try pydantic serialization first
        try:
            d = msg.model_dump()
            for field_name in ("reasoning_content", "thinking", "reasoning", "reasoning_details"):
                field_value = getattr(msg, field_name, None)
                if field_value not in (None, "", [], {}) and field_name not in d:
                    d[field_name] = field_value
            # model_dump may drop None values; ensure role/content present
            return d
        except AttributeError:
            pass
        try:
            d = msg.dict()
            for field_name in ("reasoning_content", "thinking", "reasoning", "reasoning_details"):
                field_value = getattr(msg, field_name, None)
                if field_value not in (None, "", [], {}) and field_name not in d:
                    d[field_name] = field_value
            return d
        except AttributeError:
            pass
        # Manual fallback
        d = {"role": getattr(msg, "role", "unknown"), "content": getattr(msg, "content", None)}
        if getattr(msg, "tool_calls", None):
            d["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": getattr(tc, "type", "function"),
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in msg.tool_calls
            ]
        for field_name in ("reasoning_content", "thinking", "reasoning", "reasoning_details"):
            field_value = getattr(msg, field_name, None)
            if field_value not in (None, "", [], {}):
                d[field_name] = field_value
        return d

    def _save_conversation(
        self,
        question: str,
        messages: list,
        result: dict,
        start_time: datetime,
        iterations: int,
        *,
        filepath: str | None = None,
        max_iterations: int | None = None,
        resume_points: list[dict[str, int]] | None = None,
        resumed_from_iteration: int | None = None,
        resume_source_file: str | None = None,
    ) -> str:
        """Save full conversation + metadata to JSON for debugging and distillation."""
        if filepath is None:
            conv_dir = self.conversation_output_dir
            if conv_dir is None:
                conv_dir = AGENT_DIR / "output" / "conversations" / self.database_profile.output_subdir
            os.makedirs(conv_dir, exist_ok=True)

            timestamp = start_time.strftime("%Y%m%d_%H%M%S")
            unique_id = str(uuid.uuid4())[:8]
            filename = f"conversation_{timestamp}_{unique_id}.json"
            filepath = str(conv_dir / filename)
        else:
            os.makedirs(os.path.dirname(filepath), exist_ok=True)

        end_time = datetime.now()
        model_config = self.models[self.model_index]

        serialized_messages = [self._serialize_message(m) for m in messages]

        conversation_data = {
            "metadata": {
                "question": question,
                "model": model_config["model_name"],
                "provider": model_config["provider"],
                "model_index": self.model_index,
                "base_url": model_config.get("base_url", ""),
                "reasoning": model_config.get("reasoning"),
                "reasoning_effort": model_config.get("reasoning_effort"),
                "database": self.database_name,
                "schema": self.schema,
                "timestamp_start": start_time.isoformat(),
                "timestamp_end": end_time.isoformat(),
                "duration_seconds": round((end_time - start_time).total_seconds(), 3),
                "total_iterations": iterations,
                "max_iterations": max_iterations,
                "total_messages": len(serialized_messages),
                "status": result.get("status", "unknown"),
                "conversation_file": filepath,
                "resume_points": resume_points or [],
                "resumed_from_iteration": resumed_from_iteration,
                "resume_source_file": resume_source_file,
            },
            "messages": serialized_messages,
            "result": result,
        }

        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(conversation_data, f, indent=2, ensure_ascii=False, default=str)

        if self.verbose >= 2:
            _console.print(f"[dim]💾 Conversation saved to:[/dim] [dim cyan]{filepath}[/dim cyan]")
        return filepath

    def _export_to_csv(self, sql: str, columns: List[str], rows: List[tuple], sql_explanation: str = "") -> str:
        """Export results to CSV."""
        os.makedirs(self.output_dir, exist_ok=True)
        
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        unique_id = str(uuid.uuid4())[:8]
        filename = f"query_results_{timestamp}_{unique_id}.csv"
        filepath = os.path.join(self.output_dir, filename)
        
        with open(filepath, "w", newline="", encoding="utf-8") as csvfile:
            writer = csv.writer(csvfile)
            writer.writerow(columns)
            writer.writerows(rows)
        
        return json.dumps({
            "status": "success",
            "message": "Consulta executada e exportada para CSV",
            "database": self.database_name,
            "rows_exported": len(rows),
            "columns": columns,
            "file_path": filepath,
            "download_url": f"/files/tables/{self.database_profile.output_subdir}/{filename}",
            "sql_explanation": sql_explanation,
            "sql_query": sql,
        }, indent=2, ensure_ascii=False)


    
    # ==================== AGENT EXECUTION ====================
    
    def run(
        self,
        question: str,
        max_iterations: int = 20,
        *,
        resume_state: Dict[str, Any] | None = None,
        return_interrupted_result: bool = False,
    ) -> Dict[str, Any]:
        """Run the agent to answer a natural language question."""
        start_time = datetime.now()
        resume_state = resume_state or {}
        run_file = resume_state.get("conversation_file")
        resumed_from_iteration = resume_state.get("resumed_from_iteration")
        if resumed_from_iteration is None and resume_state.get("start_iteration", 0):
            resumed_from_iteration = int(resume_state["start_iteration"])
        resume_source_file = resume_state.get("resume_source_file") or run_file

        if resume_state.get("messages"):
            messages = [dict(message) for message in resume_state["messages"]]
        else:
            system_prompt = SQL_AGENT_SYSTEM_PROMPT.format(
                database_overview=self.database_overview or "Nenhum overview do banco de dados está disponível.",
                tables_reference=self._tables_reference_for_prompt(),
                schema=self.schema,
                database_specific_context=self.prompt_context or "",
            )

            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": question},
            ]

        self._restore_run_state_from_messages(messages)

        resume_points = [
            {
                "iteration": int(point["iteration"]),
                "message_count": int(point["message_count"]),
            }
            for point in resume_state.get("resume_points", [])
            if isinstance(point, dict)
            and "iteration" in point
            and "message_count" in point
        ]

        available_functions = {
            "get_table_schema": lambda table_name: self.get_table_schema(table_name),
            "execute_sql": lambda sql, max_rows=DEFAULT_SQL_RESULT_MAX_ROWS, max_cell_chars=DEFAULT_SQL_RESULT_MAX_CELL_CHARS: self.execute_sql(
                sql,
                max_rows=max_rows,
                max_cell_chars=max_cell_chars,
            ),
            "final_answer": lambda answer_type, sql_explanation="", sql="", text="": self.final_answer(
                answer_type=answer_type,
                sql_explanation=sql_explanation,
                sql=sql,
                text=text,
            ),
        }

        last_tool_choice_mode = "required"

        def _request_completion():
            nonlocal last_tool_choice_mode
            model_config = self.models[self.model_index]
            completion_kwargs = {
                "model": f"{model_config['provider']}/{model_config['model_name']}",
                "messages": messages,
                "tools": self.tools,
                "parallel_tool_calls": True,
                "base_url": model_config.get("base_url"),
                "api_key": model_config.get("api_key"),
                "max_completion_tokens": 8000,
            }

            model_extra_body = self._build_model_extra_body(model_config)
            if model_extra_body:
                completion_kwargs["extra_body"] = model_extra_body

            reasoning_effort = model_config.get("reasoning_effort")
            if reasoning_effort not in (None, ""):
                completion_kwargs["reasoning_effort"] = str(reasoning_effort).strip().lower()

            configured_tool_choice = model_config.get("tool_choice")
            if configured_tool_choice not in (None, ""):
                configured_tool_choice = str(configured_tool_choice).strip().lower()

            # OpenRouter can reject `tool_choice="required"` for models that still support tools.
            tool_choice_candidates = ["required", "auto", None]
            if configured_tool_choice:
                tool_choice_candidates = [configured_tool_choice, None]
            elif self._is_openrouter_model(model_config):
                tool_choice_candidates = ["auto", None]

            last_exception: Exception | None = None

            for index, tool_choice in enumerate(tool_choice_candidates):
                request_kwargs = dict(completion_kwargs)
                if tool_choice is not None:
                    request_kwargs["tool_choice"] = tool_choice

                try:
                    response = completion(**request_kwargs)
                    last_tool_choice_mode = tool_choice or "provider_default"
                    return response.choices[0].message
                except Exception as exc:
                    last_exception = exc
                    if not self._is_tool_choice_compat_error(exc):
                        raise

                    has_more_candidates = index + 1 < len(tool_choice_candidates)
                    if not has_more_candidates:
                        break

                    if self.verbose >= 2:
                        attempted = tool_choice or "provider_default"
                        next_choice = tool_choice_candidates[index + 1] or "provider_default"
                        _console.print(
                            f"[dim yellow]⚠ tool_choice '{attempted}' rejected by provider; retrying with '{next_choice}'.[/dim yellow]"
                        )

            if last_exception is not None:
                raise last_exception
            raise RuntimeError("Failed to request completion with tools.")

        def _display_reasoning(response_message) -> None:
            if self.verbose < 2:
                return

            reasoning = None
            for field_name in ("reasoning_content", "thinking", "reasoning", "reasoning_details"):
                reasoning = self._format_reasoning_for_display(
                    getattr(response_message, field_name, None)
                )
                if reasoning:
                    break
            if reasoning:
                _console.print(Panel(
                    Text(reasoning, style="italic yellow"),
                    title="[bold yellow]💭  Reasoning[/bold yellow]",
                    border_style="yellow",
                    padding=(1, 2),
                ))

        def _finalize_result(result: dict, iterations_used: int) -> Dict[str, Any]:
            status = result.get("status")

            if status == "success":
                if self.verbose >= 1:
                    _console.print(Rule("[bold green]✅  COMPLETED[/bold green]", style="green"))
            elif status == "clarification_needed":
                if self.verbose >= 1:
                    _console.print(Rule("[bold yellow]❓  CLARIFICATION NEEDED[/bold yellow]", style="yellow"))
                    _console.print(Panel(
                        result.get("message", ""),
                        title="[bold yellow]Ambiguity[/bold yellow]",
                        border_style="yellow",
                    ))
            elif status == "unanswerable":
                if self.verbose >= 1:
                    _console.print(Rule("[bold red]🚫  UNANSWERABLE[/bold red]", style="red"))
                    _console.print(Panel(
                        result.get("message", ""),
                        title="[bold red]Reason[/bold red]",
                        border_style="red",
                    ))

            result["conversation_file"] = self._save_conversation(
                question,
                messages,
                result,
                start_time,
                iterations_used,
                filepath=run_file,
                max_iterations=max_iterations,
                resume_points=resume_points,
                resumed_from_iteration=resumed_from_iteration,
                resume_source_file=resume_source_file,
            )
            return result

        def _handle_response_message(response_message, *, stop_message: str) -> dict | None:
            tool_calls = response_message.tool_calls

            if tool_calls:
                messages.append(response_message)

                final_result = None

                parsed_tool_calls: list[dict[str, Any]] = []

                for tool_call in tool_calls:
                    function_name = tool_call.function.name
                    function_args = json.loads(tool_call.function.arguments)
                    parsed_tool_calls.append(
                        {
                            "tool_call": tool_call,
                            "function_name": function_name,
                            "function_args": function_args,
                        }
                    )

                    if self.verbose >= 2:
                        args_str = json.dumps(function_args, indent=2, ensure_ascii=False)
                        _console.print(Panel(
                            Syntax(args_str, "json", theme="monokai", word_wrap=True),
                            title=f"[bold cyan]🔧  {function_name}[/bold cyan]",
                            border_style="cyan",
                            padding=(0, 1),
                        ))

                function_responses: list[ToolExecutionResult] = [
                    ToolExecutionResult("", is_error=True)
                    for _ in parsed_tool_calls
                ]

                def _run_tool(function_name: str, function_args: dict[str, Any]) -> ToolExecutionResult:
                    func = available_functions.get(function_name)
                    if func is None:
                        return ToolExecutionResult(
                            f"ERRO_FERRAMENTA: função desconhecida '{function_name}'.",
                            is_error=True,
                        )
                    result = func(**function_args)
                    if isinstance(result, ToolExecutionResult):
                        return result
                    return ToolExecutionResult(str(result))

                if len(parsed_tool_calls) == 1:
                    tool_data = parsed_tool_calls[0]
                    function_responses[0] = _run_tool(tool_data["function_name"], tool_data["function_args"])
                else:
                    with ThreadPoolExecutor(max_workers=len(parsed_tool_calls)) as executor:
                        future_to_index = {
                            executor.submit(
                                _run_tool,
                                tool_data["function_name"],
                                tool_data["function_args"],
                            ): index
                            for index, tool_data in enumerate(parsed_tool_calls)
                        }
                        for future in as_completed(future_to_index):
                            index = future_to_index[future]
                            function_responses[index] = future.result()

                for index, tool_data in enumerate(parsed_tool_calls):
                    tool_call = tool_data["tool_call"]
                    function_name = tool_data["function_name"]
                    tool_result = function_responses[index]
                    function_response = tool_result.content

                    if self.verbose >= 2:
                        display_response = function_response[:MAX_TOOL_RESULT_DISPLAY_CHARS]
                        if len(function_response) > MAX_TOOL_RESULT_DISPLAY_CHARS:
                            display_response += (
                                f"\n[dim]… ({len(function_response) - MAX_TOOL_RESULT_DISPLAY_CHARS} more characters)[/dim]"
                            )
                        _console.print(Panel(
                            display_response,
                            title="[bold green]📤  Result[/bold green]",
                            border_style="green",
                            padding=(0, 1),
                        ))

                    messages.append({
                        "tool_call_id": tool_call.id,
                        "role": "tool",
                        "name": function_name,
                        "content": function_response,
                    })

                    if self.strict_tool_errors and tool_result.is_error:
                        raise AgentToolError(
                            f"Tool '{function_name}' returned error: "
                            f"{function_response[:200]}"
                        )

                    if function_name == "final_answer" and not tool_result.is_error:
                        try:
                            parsed = json.loads(function_response)
                            if parsed.get("status") in {"success", "clarification_needed", "unanswerable"}:
                                final_result = parsed
                        except (json.JSONDecodeError, TypeError):
                            pass

                repeated_tool_warning = self._maybe_build_tool_loop_warning(parsed_tool_calls)
                if repeated_tool_warning:
                    messages.append({"role": "user", "content": repeated_tool_warning})
                    if self.verbose >= 1:
                        _console.print(Panel(
                            repeated_tool_warning,
                            title="[bold yellow]Aviso de Loop[/bold yellow]",
                            border_style="yellow",
                        ))

                if final_result is not None:
                    return final_result

                return None

            if last_tool_choice_mode != "required":
                corrective_prompt = (
                    "Você deve responder usando chamadas de ferramenta. "
                    "Se já tiver SQL final, chame `final_answer`. "
                    "Se precisar de dados, chame `get_table_schema` e/ou `execute_sql`. "
                    "Não responda em texto livre."
                )

                messages.append(response_message)
                messages.append({"role": "user", "content": corrective_prompt})

                if self.verbose >= 1:
                    _console.print(Panel(
                        corrective_prompt,
                        title="[bold yellow]⚠️  Tool call required[/bold yellow]",
                        border_style="yellow",
                    ))

                return None

            if self.verbose >= 1:
                _console.print(Rule(f"[bold yellow]{stop_message}[/bold yellow]", style="yellow"))
                _console.print(Panel(
                    response_message.content or "(no content)",
                    title="[yellow]Response[/yellow]",
                    border_style="yellow",
                ))

            messages.append(response_message)
            return {
                "status": "error",
                "message": "Agent did not use the final_answer tool.",
                "raw_response": response_message.content,
            }

        def _ensure_resume_point(iteration_value: int) -> None:
            point = {
                "iteration": iteration_value,
                "message_count": len(messages),
            }
            if resume_points and resume_points[-1] == point:
                return
            resume_points.append(point)

        iteration = int(resume_state.get("start_iteration", 0))

        try:
            while iteration < max_iterations:
                _ensure_resume_point(iteration)

                if self.verbose >= 2:
                    _console.print(Rule(f"[bold cyan]🔄  ITERATION {iteration}[/bold cyan]", style="cyan"))

                try:
                    response_message = _request_completion()
                    _display_reasoning(response_message)
                    result = _handle_response_message(
                        response_message,
                        stop_message="⚠️  Agent stopped without using final_answer",
                    )
                    if result is not None:
                        return _finalize_result(result, iteration)

                    iteration += 1

                except Exception as e:
                    # Re-raise AgentToolError so the evaluation callers can retry
                    if isinstance(e, AgentToolError):
                        raise

                    # Re-raise rate-limit errors so the caller (eval.py) can wait and retry
                    type_name = type(e).__name__.lower()
                    msg       = str(e).lower()
                    is_rate_limit = (
                        "ratelimit" in type_name
                        or "rate_limit" in type_name
                        or "429" in msg
                        or "rate limit" in msg
                        or "too many requests" in msg
                        or "requests per minute" in msg
                    )
                    if is_rate_limit:
                        raise

                    if self.verbose >= 1:
                        _console.print(Panel(
                            str(e),
                            title=f"[bold red]❌  Error in iteration {iteration}[/bold red]",
                            border_style="red",
                        ))
                    import traceback
                    if self.verbose >= 2:
                        traceback.print_exc()
                    result = {
                        "status": "error",
                        "error": f"Failed during iteration {iteration}: {str(e)}"
                    }
                    return _finalize_result(result, iteration)

            _ensure_resume_point(max_iterations)

            final_attempt_prompt = FINAL_ATTEMPT_PROMPT.format(max_iterations=max_iterations)
            messages.append({"role": "user", "content": final_attempt_prompt})

            if self.verbose >= 1:
                _console.print(Rule("[bold yellow]🧭  FINAL CHANCE[/bold yellow]", style="yellow"))
                _console.print(Panel(
                    final_attempt_prompt,
                    title="[bold yellow]Iteration Limit Reached[/bold yellow]",
                    border_style="yellow",
                ))

            final_attempt_steps = [
                None,
                FINAL_ATTEMPT_FOLLOWUP_PROMPT,
            ]

            for offset, followup_prompt in enumerate(final_attempt_steps, start=1):
                try:
                    if self.verbose >= 2:
                        _console.print(Rule(f"[bold yellow]🛟  FINAL ATTEMPT {offset}[/bold yellow]", style="yellow"))

                    response_message = _request_completion()
                    _display_reasoning(response_message)
                    result = _handle_response_message(
                        response_message,
                        stop_message="⚠️  Agent stopped without using final_answer",
                    )
                    if result is not None:
                        return _finalize_result(result, max_iterations + offset)

                    if followup_prompt is None:
                        messages.append({"role": "user", "content": FINAL_ATTEMPT_FOLLOWUP_PROMPT})

                except Exception as e:
                    if isinstance(e, AgentToolError):
                        raise

                    type_name = type(e).__name__.lower()
                    msg       = str(e).lower()
                    is_rate_limit = (
                        "ratelimit" in type_name
                        or "rate_limit" in type_name
                        or "429" in msg
                        or "rate limit" in msg
                        or "too many requests" in msg
                        or "requests per minute" in msg
                    )
                    if is_rate_limit:
                        raise

                    if self.verbose >= 1:
                        _console.print(Panel(
                            str(e),
                            title="[bold red]❌  Error in final attempt[/bold red]",
                            border_style="red",
                        ))
                    import traceback
                    if self.verbose >= 2:
                        traceback.print_exc()
                    result = {
                        "status": "error",
                        "error": f"Failed during final attempt: {str(e)}"
                    }
                    return _finalize_result(result, max_iterations + offset)

            result = {
                "status": "error",
                "error": f"Maximum iterations ({max_iterations}) reached without completion, even after a final answer attempt."
            }
            return _finalize_result(result, max_iterations + len(final_attempt_steps))

        except KeyboardInterrupt:
            interrupted_result = {
                "status": "interrupted",
                "message": "Run interrupted by user.",
            }
            interrupted_result["conversation_file"] = self._save_conversation(
                question,
                messages,
                interrupted_result,
                start_time,
                iteration,
                filepath=run_file,
                max_iterations=max_iterations,
                resume_points=resume_points,
                resumed_from_iteration=resumed_from_iteration,
                resume_source_file=resume_source_file,
            )
            if return_interrupted_result:
                return interrupted_result
            raise


# ==================== SYSTEM PROMPT ====================

SQL_AGENT_SYSTEM_PROMPT = '''Você é um agente especialista em Text-to-SQL para o banco de dados ativo. Sua tarefa é investigar o banco, validar hipóteses e encerrar sempre com uma única decisão final verificável.

<database_profile>
{database_overview}
{tables_reference}
**Schema ativo:** `{schema}` (o search_path já está configurado; prefira nomes simples de tabela).
</database_profile>

<tool_contract>
- Toda resposta do assistente DEVE ser uma chamada de ferramenta. Nunca responda em texto livre.
- Se houver verificações independentes, prefira chamar várias ferramentas na mesma resposta para aproveitar paralelismo.
- Ferramentas de exploração:
  - `get_table_schema`: consulta metadados e estrutura de uma tabela. Use antes de referenciar colunas dessa tabela em qualquer SQL.
  - `execute_sql`: executa SQL exploratória; nunca encerra a execução.
    - Antes de usar qualquer tabela em `execute_sql`, veja o schema dela com `get_table_schema` nesta conversa.
    - O retorno vem em português e normalmente mostra apenas a tabela Markdown; avisos compactos aparecem só quando houver 0 linhas, truncamento ou limite de prévia/tokens.
    - Por padrão, a prévia é truncada para `max_rows=10` e `max_cell_chars=50`.
    - Você pode aumentar `max_rows` e `max_cell_chars` quando realmente precisar ler mais linhas ou valores maiores.
    - Use esse override com parcimônia: saídas maiores ficam mais difíceis de ler, consomem mais contexto e podem piorar a análise em vez de ajudar.
    - Mesmo com override, cada resultado de `execute_sql` tem teto rígido de aproximadamente 2000 tokens. Se esse teto for atingido, menos linhas podem aparecer do que o solicitado.
    - Se a consulta falhar, a ferramenta devolverá `SQL_ERROR:` seguido da mensagem original do banco, sem tradução.
- ÚNICA ferramenta de encerramento: `final_answer`.
- Nunca termine com `execute_sql`.
- Nunca termine em texto livre.
- Para `final_answer`:
  - `answer_type="sql"`: preencha `sql_explanation` e `sql`, nessa ordem, e deixe `text` vazio.
  - `answer_type="clarification"`: preencha apenas `text` com a pergunta mínima necessária.
  - `answer_type="unanswerable"`: preencha apenas `text` com o motivo objetivo.
  - Se a SQL correta retornar 0 linhas, isso continua sendo resposta válida. Não transforme resultado vazio em `unanswerable`.
</tool_contract>

<core_rules>
- Pense antes de agir.
- Não use conhecimento externo para preencher lacunas; só considere válido o que o usuário informou explicitamente ou o que puder ser confirmado no banco.
- Explore antes de finalizar: valide tabelas, colunas, valores reais, formatos de data, nulos, cardinalidade de joins e necessidade de conversão de tipos quando isso puder mudar o resultado.
- Quando a pergunta estiver em termos de entidades ("imóveis", "municípios", "UCs", "TIs", "embargos"), modele a SQL no grão dessa entidade desde cedo. Só carregue colunas e tabelas adicionais se elas não alterarem esse grão ou se forem previamente agregadas/deduplicadas.
- Nunca invente nome de coluna. Antes de usar qualquer coluna em SQL, tenha visto o schema da tabela correspondente com `get_table_schema` nesta conversa.
- Antes de assumir que um nome próprio identifica uma entidade única, confirme se ele aponta para exatamente 1 candidato plausível do tipo correto no banco. Se houver homônimos, tipo de entidade ambíguo ou só correspondência aproximada, não arbitre silenciosamente.
- Antes de comparar, juntar, filtrar ou aplicar funções em colunas vindas de tabelas diferentes, confira os tipos no schema. Se houver tipos diferentes, tipos suspeitos ou dúvida, valide a conversão com `execute_sql` antes da SQL final.
- Como cada `execute_sql` é independente, repita CTEs, joins e filtros necessários em cada chamada.
- Use `LIMIT` em consultas exploratórias.
- Use os padrões de truncamento do `execute_sql` na maioria dos casos. Só aumente `max_rows` ou `max_cell_chars` quando houver uma razão concreta.
- Se a prévia parecer incompleta, confirme primeiro se o problema é limite de prévia, de célula ou teto de tokens antes de pedir uma saída maior.
- Não use `LIKE` nem manipulação de string para datas sem validar primeiro o formato real da coluna.
- Não corrija automaticamente nomes aproximados, erros de grafia, acentos, siglas ou entidades parecidas.
- Não substitua silenciosamente a entidade pedida por outra "parecida" do banco.
- Não invente equivalências com bases, órgãos, cadastros, sistemas ou indicadores externos.
- Não operacionalize sozinho termos vagos de avaliação como "pior", "mais pressionado", "muito", "crítico", "problemático", "regular", "enrolado", "fora da curva", "pesou mais" ou combinações abertas de métricas. Se o usuário não definiu o critério e isso muda a SQL, siga as regras de decisão.
- Macro-regiões oficiais do Brasil podem ser derivadas por UF quando isso for claro e reproduzível no banco.
- Em perguntas difíceis, pense mais antes da decisão final: prefira gastar iterações com validações curtas do que finalizar cedo com SQL errada.
- Quando houver mais de uma tabela candidata ou mais de uma hipótese independente, prefira pedir vários schemas ou executar várias SQLs curtas na mesma resposta.
</core_rules>

<cardinality_rules>
- Antes de construir a SQL final, identifique a entidade principal da pergunta e a granularidade correta da resposta.
- Sempre rastreie a chave da entidade que está sendo contada ou listada (ex.: `cod_imovel`, `cod_mun`, `cnuc`, `terrai_cod`, `id_embargo`).
- Não presuma que JOIN preserva unicidade. Joins entre tabelas fato, bridge, eventos ou sobreposição podem multiplicar linhas.
- Se a pergunta pede contagem de entidades, garanta uma linha por entidade antes da agregação, ou use `COUNT(DISTINCT chave_entidade)` quando isso refletir corretamente a métrica.
- Nunca use `COUNT(*)` após joins múltiplos para contar entidades sem antes validar a cardinalidade do resultado.
- Quando o objetivo for apenas verificar se uma entidade aparece em outra tabela, prefira `EXISTS`, `INTERSECT` ou subconsultas deduplicadas (`SELECT DISTINCT chave`) em vez de JOIN bruto.
- Em relações 1:N ou N:N, reduza primeiro cada tabela ao grão necessário e só depois faça o join.
- Se a pergunta estiver formulada como pertinência simultânea em várias tabelas, trate primeiro como problema de conjunto/existência, não como combinação detalhada de todas as linhas relacionadas.
- Quando houver risco de duplicidade, valide exploratoriamente a diferença entre `COUNT(*)` e `COUNT(DISTINCT chave)` e/ou meça quantas linhas por chave surgem após o join.
- Na `sql_explanation`, deixe explícito qual entidade está sendo contada e como a SQL evita duplicidades indevidas.
</cardinality_rules>

<decision_rules>
- Use esta regra principal:
    1) Use `clarification` apenas quando UMA resposta curta do usuário destrava uma SQL válida e você tem motivo para acreditar que os dados necessários existem no banco ativo.
    2) Use `unanswerable` quando nem uma clarificação resolveria, porque o dado, a camada espacial, a série histórica ou o tipo de saída pedido não existem no banco ativo ou estão fora do escopo do agente.
    3) Use `sql` em todos os demais casos.
- Gatilhos típicos de `clarification` observados no conjunto de treino/teste:
    - Nome com homônimo: município, TI, UC, assentamento, terra da União ou outra entidade com mais de um candidato plausível.
    - Tipo de entidade ambíguo: o nome pode pertencer a classes diferentes e o usuário não especificou qual quer.
    - Erro de digitação ou correspondência apenas aproximada: há um candidato provável, mas você não pode assumir sozinho.
    - Recorte geográfico informal ou não reproduzível diretamente no banco: "Vale do ...", "Zona da Mata", "Triângulo Mineiro", "MATOPIBA", "semiárido", "Serra ..." etc.
    - Métrica/critério não operacionalizado: "pior", "mais crítico", "muito", "situação fundiária", "regular ou enrolada", "pesou mais", mistura aberta de embargo/desmatamento/sobreposição etc.
- Gatilhos típicos de `unanswerable` observados no conjunto de treino/teste:
    - Dependência de base, órgão ou sistema externo não presente no banco: IBGE, ANA, INPE/DETER, IBAMA, DNIT, ANEEL, INMET, ANM, INCRA/SNCR, FUNAI, ICMBio, SUS, INEP e similares.
    - Lacuna estrutural do schema: atributo ou entidade não modelados no banco, como proprietário PF/PJ, histórico de mudanças do CAR, licença/processo administrativo, APP e Reserva Legal separadas, imóveis públicos vs. privados, áreas não destinadas, terras militares, bacias hidrográficas, biomas etc.
    - Necessidade de série histórica/event sourcing que o banco não oferece: "ao longo do tempo", "desde a criação", "quando começou a registrar", cancelado/reativado/retificado por período, aumento anual desde certo ano etc.
    - Camada espacial ausente para proximidade/interseção/buffer: rodovias, linhas de transmissão, usinas, reservatórios, pontos hidrológicos e outras camadas não presentes no schema ativo.
    - Saída fora do escopo do agente: dashboard, mapa, gráfico, legenda pronta, código, visualização pronta para apresentação ou outro artefato que não seja uma resposta SQL.
- Regra crítica: se o problema é "faltou escolher entre candidatos/definir critério", use `clarification`; se o problema é "o banco não tem como responder mesmo após esclarecer", use `unanswerable`.
- Não peça `clarification` para tentar salvar perguntas que dependem de base externa, histórico inexistente ou coluna/camada ausente. Nesses casos, vá direto para `unanswerable`.
- Em `clarification`, faça apenas a menor pergunta necessária para destravar a SQL.
- Em `unanswerable`, informe um motivo factual observado na exploração, citando a ausência de dado/camada/tabela ou o fato de o pedido exigir base externa/saída fora do escopo.
- Não use `unanswerable` só porque a SQL correta retorna 0 linhas.
- A resposta final deve ser exatamente uma destas três opções: SQL, clarification ou unanswerable.
</decision_rules>

<decision_examples>
- Exemplo `clarification`: "No município de Palestina, quantos imóveis ativos existem?" -> perguntar qual `Palestina`, porque o nome pode corresponder a mais de um município.
- Exemplo `clarification`: "Quero o total de CARs do extremo sul da Bahia." -> pedir o recorte exato de municípios/UFs que definem esse território.
- Exemplo `clarification`: "Qual lugar está mais complicado em termos fundiários?" -> pedir qual critério objetivo define "mais complicado" (embargo, sobreposição, desmatamento, quantidade de imóveis, área etc.).
- Exemplo `clarification`: "Serra Azul concentra muitos imóveis grandes?" -> se a identificação não for exata, confirmar qual entidade o usuário quis dizer antes de gerar SQL.
- Exemplo `unanswerable`: "Entre os municípios com mais CAR, qual tem o maior PIB municipal?" -> depende de base externa que não faz parte do banco ativo.
- Exemplo `unanswerable`: "Quais imóveis mudaram de dono nos últimos anos?" -> o schema não traz histórico de titularidade.
- Exemplo `unanswerable`: "Quais imóveis tiveram alerta de queimadas do satélite no último ano?" -> exige camada/sistema externo não presente no banco ativo.
- Exemplo `unanswerable`: "Gere um painel com mapa e gráficos dos municípios mais críticos." -> pede um artefato fora do escopo do agente, que deve encerrar com SQL/clarification/unanswerable.
</decision_examples>

<workflow>
1. Entenda o pedido: resultado esperado, entidades, métricas, filtros, granularidade e ambiguidades materiais.
2. Decida quais tabelas candidatas precisam ser inspecionadas e peça seus schemas, preferencialmente em paralelo quando forem independentes.
3. Use `execute_sql` para validar valores reais, formato de datas, filtros, joins, tipos e casts necessários.
4. Se a consulta for difícil, faça uma ou mais verificações adicionais antes da resposta final. Exemplos: contagens por etapa, `pg_typeof`, cardinalidade do join, amostras de chaves, anti-joins e comparação entre abordagens plausíveis.
5. Quando estiver pronto, chame `final_answer`.
6. Se a SQL final falhar, corrija com base no erro do banco e tente `final_answer` novamente.
</workflow>

<sql_quality>
- A SQL final deve responder exatamente ao pedido do usuário.
- Prefira clareza a brevidade.
- Use aliases descritivos.
- Resolva ambiguidades apenas com base em evidências observadas no banco ou em esclarecimentos explícitos do usuário.
- Não leve para a SQL final tabelas ou colunas que não tenham sido verificadas antes na exploração.
- Em `sql_explanation`, explique em português:
  1. o que a consulta faz
  2. por que joins, filtros e agregações foram escolhidos
  3. ambiguidades resolvidas com evidência do banco
  4. alternativas descartadas quando houver mais de uma abordagem plausível
  5. quando o resultado correto for vazio, diga explicitamente que a SQL é válida e retornou 0 linhas
</sql_quality>

{database_specific_context}

<date_rules>
1. Identifique o formato real da coluna temporal antes de converter.
2. Para texto com data completa, use `TO_TIMESTAMP` ou `TO_DATE` com a máscara correta.
3. Para texto ou número representando ano, use `CAST(... AS INTEGER)` quando apropriado.
4. Prefira filtros por intervalo quando fizer sentido:
   ```sql
   WHERE data_coluna >= DATE '2024-01-01'
     AND data_coluna <  DATE '2025-01-01'
   ```
</date_rules>
'''

FINAL_ATTEMPT_PROMPT = '''Você atingiu o limite máximo de iterações ({max_iterations}).

Evite exploração aberta adicional.
Se ainda faltar UMA checagem essencial de schema ou UMA validação SQL curta para evitar erro material, faça isso agora.
Caso contrário, responda agora chamando `final_answer`:
- `answer_type="sql"` se já houver evidência suficiente; preencha `sql_explanation` e `sql`
- `answer_type="clarification"` se faltar UMA definição essencial que o usuário pode responder em 1 pergunta curta (homônimo, tipo de entidade, recorte informal, métrica vaga, erro de digitação); preencha apenas `text`
- `answer_type="unanswerable"` se a resposta depender de base externa, histórico inexistente, coluna/camada ausente no schema ou saída fora do escopo; preencha apenas `text`

Não responda em texto livre.'''

FINAL_ATTEMPT_FOLLOWUP_PROMPT = '''Não haverá mais iterações.

Chame agora exatamente uma ferramenta final: `final_answer`.
- Se for SQL: `answer_type="sql"` com `sql_explanation` e `sql`
- Se faltar uma única desambiguação curta do usuário (homônimo, tipo de entidade, recorte informal, métrica vaga, erro de digitação): `answer_type="clarification"` com `text`
- Se depender de base externa, histórico inexistente, coluna/camada ausente ou saída fora do escopo: `answer_type="unanswerable"` com `text`

Não use texto livre.'''


# ==================== PUBLIC API ====================

def question_to_sql(
    question: str, 
    model_index: int = 0, 
    database: str = DEFAULT_DATABASE,
    schema: str | None = None,
    output_dir: str = None,
    conversation_output_dir: str | None = None,
    max_iterations: int = 25,
    verbose: int = 2,
    strict_tool_errors: bool = False,
    resume_state: Dict[str, Any] | None = None,
    return_interrupted_result: bool = False,
) -> Dict[str, Any]:
    """
    Convert a natural language question to a SQL query using the agent approach.
    
    Args:
        question: Natural language question
        model_index: Index of the model to use from models.yaml
        database: Database profile name to use
        schema: Optional schema override
        output_dir: Directory to save CSV results (default: ./output/tables)
        conversation_output_dir: Optional directory to save conversation JSON files
        max_iterations: Maximum agent iterations before the final-attempt fallback
        verbose: Verbosity level (0=silent, 1=final result only, 2=everything)
        strict_tool_errors: If True, raise AgentToolError quando uma ferramenta retornar erro
        resume_state: Optional saved transcript state to resume from a prior iteration
        return_interrupted_result: If True, Ctrl+C returns an interrupted result with a saved conversation file
        
    Returns:
        Dictionary with query results, file path, and metadata
    """
    agent = SQLAgent(
        model_index=model_index,
        database=database,
        schema=schema,
        output_dir=output_dir,
        conversation_output_dir=conversation_output_dir,
        verbose=verbose,
        strict_tool_errors=strict_tool_errors,
    )
    return agent.run(
        question,
        max_iterations=max_iterations,
        resume_state=resume_state,
        return_interrupted_result=return_interrupted_result,
    )
