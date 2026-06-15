from __future__ import annotations

import copy
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg2
import yaml
from psycopg2 import sql as psycopg_sql

from agent.core.database_profiles import DEFAULT_DATABASE, DatabaseProfile, load_database_profile
from agent.core.llm_client import completion

AGENT_DIR = Path(__file__).resolve().parents[1]
MODELS_CONFIG_PATH = AGENT_DIR / "config" / "models.yaml"

DEFAULT_SAMPLE_ROWS_PER_TABLE = 2
DEFAULT_MAX_SAMPLE_COLUMNS = 8
DEFAULT_FEW_SHOT_EXAMPLES = 0
DEFAULT_MAX_COMPLETION_TOKENS = 12000

STOPWORDS = {
    "a",
    "ao",
    "aos",
    "as",
    "com",
    "da",
    "das",
    "de",
    "do",
    "dos",
    "e",
    "em",
    "entre",
    "me",
    "na",
    "nas",
    "no",
    "nos",
    "o",
    "os",
    "ou",
    "para",
    "por",
    "qual",
    "quais",
    "quanto",
    "quantos",
    "que",
    "se",
    "sem",
    "tem",
    "tipo",
    "uma",
    "um",
}

SYSTEM_PROMPT = """Voce e um sistema classico de Text-to-SQL para PostgreSQL.
Responda com exatamente uma unica consulta SQL.
Nao use markdown.
Nao inclua explicacoes.
Nao invente tabelas, colunas ou regras fora do contexto fornecido.
"""


@dataclass(frozen=True)
class PromptBuildResult:
    system_prompt: str
    user_prompt: str
    prompt_text: str
    selected_tables: list[str]
    selected_examples: list[str]
    prompt_char_count: int
    prompt_estimated_tokens: int


class ClassicTextToSQLRunner:
    def __init__(
        self,
        config_path: str = str(MODELS_CONFIG_PATH),
        model_index: int = 5,
        database: str = DEFAULT_DATABASE,
        schema: str | None = None,
        verbose: int = 0,
    ) -> None:
        self.database_profile: DatabaseProfile = load_database_profile(database)
        self.database_name = self.database_profile.name
        self.schema = schema or self.database_profile.default_schema
        self.metadata_dir = self.database_profile.metadata_dir
        self.prompt_context = self.database_profile.prompt_context.strip()
        self.connection_config = dict(self.database_profile.connection)
        self.verbose = verbose

        with open(config_path, "r", encoding="utf-8") as file:
            config = yaml.safe_load(file) or {}
        self.models = config.get("models", [])
        if not self.models:
            raise ValueError(f"No models configured in {config_path}")
        if not (-len(self.models) <= model_index < len(self.models)):
            raise ValueError(f"Invalid model index {model_index}.")
        self.model_index = model_index % len(self.models)

        self.database_overview = self._load_metadata_file("database_overview.md")
        self.tables_list = self._load_metadata_file("tables_list.md")
        self.relationships = self._load_metadata_file("relationships/relationships.md")

        self._table_names_cache: list[str] | None = None
        self._table_metadata_cache: dict[str, str] = {}
        self._table_columns_cache: dict[str, list[dict[str, Any]]] = {}
        self._table_primary_keys_cache: dict[str, list[str]] = {}

    def _load_metadata_file(self, relative_path: str) -> str:
        path = self.metadata_dir / relative_path
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8").strip()

    def _get_connection(self):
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
    def _normalize_text(value: str) -> str:
        normalized = unicodedata.normalize("NFKD", str(value or ""))
        without_accents = "".join(
            char for char in normalized if not unicodedata.combining(char)
        )
        return without_accents.lower()

    @classmethod
    def _tokenize_keywords(cls, text: str) -> list[str]:
        normalized = cls._normalize_text(text)
        tokens = re.findall(r"[a-z0-9_]+", normalized)
        return [token for token in tokens if len(token) > 1 and token not in STOPWORDS]

    @classmethod
    def _score_text(cls, text: str, keywords: list[str]) -> int:
        haystack = cls._normalize_text(text)
        return sum(haystack.count(keyword) for keyword in keywords if keyword in haystack)

    @staticmethod
    def _row_question(row: dict[str, Any]) -> str:
        return str(row.get("pergunta") or row.get("question") or "").strip()

    @staticmethod
    def _row_sql(row: dict[str, Any]) -> str:
        return str(row.get("sql") or row.get("expected_sql") or "").strip()

    def _list_tables(self) -> list[str]:
        if self._table_names_cache is not None:
            return list(self._table_names_cache)

        metadata_table_dir = self.metadata_dir / "tables"
        if metadata_table_dir.exists():
            table_names = sorted(path.stem for path in metadata_table_dir.glob("*.md"))
            if table_names:
                self._table_names_cache = table_names
                return list(table_names)

        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = %s
                    ORDER BY table_name;
                    """,
                    (self.schema,),
                )
                table_names = [row[0] for row in cur.fetchall()]

        self._table_names_cache = table_names
        return list(table_names)

    def _table_metadata(self, table_name: str) -> str:
        cached = self._table_metadata_cache.get(table_name)
        if cached is not None:
            return cached

        metadata = self._load_metadata_file(f"tables/{table_name}.md")
        self._table_metadata_cache[table_name] = metadata
        return metadata

    @staticmethod
    def _extract_markdown_section(markdown_text: str, heading: str) -> str:
        if not markdown_text:
            return ""
        pattern = re.compile(
            rf"(?ms)^##\s+{re.escape(heading)}\s*\n(.*?)(?=^##\s+|\Z)"
        )
        match = pattern.search(markdown_text)
        return match.group(1).strip() if match else ""

    @classmethod
    def _parse_column_comments(cls, markdown_text: str) -> dict[str, str]:
        section = cls._extract_markdown_section(markdown_text, "Colunas")
        lines = [line.strip() for line in section.splitlines() if line.strip().startswith("|")]
        if len(lines) < 3:
            return {}

        headers = [cell.strip() for cell in lines[0].strip("|").split("|")]
        normalized_headers = [cls._normalize_text(header) for header in headers]

        try:
            column_index = normalized_headers.index("coluna")
        except ValueError:
            return {}

        description_index = None
        for candidate in ("descricao", "descrição"):
            normalized_candidate = cls._normalize_text(candidate)
            if normalized_candidate in normalized_headers:
                description_index = normalized_headers.index(normalized_candidate)
                break
        if description_index is None:
            return {}

        result: dict[str, str] = {}
        for line in lines[2:]:
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) <= max(column_index, description_index):
                continue
            column_name = cells[column_index]
            description = cells[description_index]
            if column_name and description:
                result[column_name] = description
        return result

    def _table_columns(self, table_name: str) -> list[dict[str, Any]]:
        cached = self._table_columns_cache.get(table_name)
        if cached is not None:
            return [dict(column) for column in cached]

        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        attribute.attname AS column_name,
                        pg_catalog.format_type(attribute.atttypid, attribute.atttypmod) AS data_type,
                        attribute.attnotnull AS is_not_null,
                        pg_get_expr(defaults.adbin, defaults.adrelid) AS column_default
                    FROM pg_attribute AS attribute
                    JOIN pg_class AS relation
                      ON relation.oid = attribute.attrelid
                    JOIN pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    LEFT JOIN pg_attrdef AS defaults
                      ON defaults.adrelid = attribute.attrelid
                     AND defaults.adnum = attribute.attnum
                    WHERE namespace.nspname = %s
                      AND relation.relname = %s
                      AND attribute.attnum > 0
                      AND NOT attribute.attisdropped
                    ORDER BY attribute.attnum;
                    """,
                    (self.schema, table_name),
                )
                columns = [
                    {
                        "name": row[0],
                        "data_type": row[1],
                        "is_not_null": bool(row[2]),
                        "default": row[3],
                    }
                    for row in cur.fetchall()
                ]

        self._table_columns_cache[table_name] = columns
        return [dict(column) for column in columns]

    def _table_primary_keys(self, table_name: str) -> list[str]:
        cached = self._table_primary_keys_cache.get(table_name)
        if cached is not None:
            return list(cached)

        with self._get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT attribute.attname
                    FROM pg_index AS index_info
                    JOIN pg_class AS relation
                      ON relation.oid = index_info.indrelid
                    JOIN pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    JOIN pg_attribute AS attribute
                      ON attribute.attrelid = relation.oid
                     AND attribute.attnum = ANY(index_info.indkey)
                    WHERE namespace.nspname = %s
                      AND relation.relname = %s
                      AND index_info.indisprimary
                    ORDER BY array_position(index_info.indkey, attribute.attnum);
                    """,
                    (self.schema, table_name),
                )
                primary_keys = [row[0] for row in cur.fetchall()]

        self._table_primary_keys_cache[table_name] = primary_keys
        return list(primary_keys)

    def _render_table_ddl(self, table_name: str) -> str:
        column_lines: list[str] = []
        for column in self._table_columns(table_name):
            line = f"  {column['name']} {column['data_type']}"
            if column.get("default") is not None:
                line += f" DEFAULT {column['default']}"
            if column.get("is_not_null"):
                line += " NOT NULL"
            column_lines.append(line)

        primary_keys = self._table_primary_keys(table_name)
        if primary_keys:
            column_lines.append(f"  PRIMARY KEY ({', '.join(primary_keys)})")

        return (
            f"CREATE TABLE {self.schema}.{table_name} (\n"
            + ",\n".join(column_lines)
            + "\n);"
        )

    @staticmethod
    def _format_markdown_table(headers: list[str], rows: list[list[str]]) -> str:
        header_line = "| " + " | ".join(headers) + " |"
        separator_line = "| " + " | ".join("---" for _ in headers) + " |"
        body_lines = ["| " + " | ".join(row) + " |" for row in rows]
        return "\n".join([header_line, separator_line, *body_lines])

    @staticmethod
    def _format_sample_value(value: Any, max_chars: int = 60) -> str:
        if value is None:
            return "NULL"
        if isinstance(value, (dict, list, tuple)):
            rendered = json.dumps(value, ensure_ascii=False, default=str)
        else:
            rendered = str(value)
        rendered = rendered.replace("\r\n", " ").replace("\n", " ")
        rendered = re.sub(r"\s+", " ", rendered).strip()
        if len(rendered) > max_chars:
            rendered = rendered[: max_chars - 1] + "..."
        return rendered.replace("|", "\\|")

    def _sample_rows_markdown(
        self,
        table_name: str,
        sample_rows_per_table: int,
        max_sample_columns: int,
    ) -> str:
        if sample_rows_per_table <= 0:
            return "_Amostras desativadas._"

        columns = self._table_columns(table_name)
        candidate_columns = [
            column["name"]
            for column in columns
            if "geometry" not in str(column["data_type"]).lower()
        ]
        if not candidate_columns:
            candidate_columns = [column["name"] for column in columns]
        selected_columns = candidate_columns[:max_sample_columns]
        if not selected_columns:
            return "_Sem colunas para amostrar._"

        with self._get_connection() as conn:
            with conn.cursor() as cur:
                query = psycopg_sql.SQL("SELECT {columns} FROM {schema}.{table} LIMIT %s").format(
                    columns=psycopg_sql.SQL(", ").join(
                        psycopg_sql.Identifier(column_name) for column_name in selected_columns
                    ),
                    schema=psycopg_sql.Identifier(self.schema),
                    table=psycopg_sql.Identifier(table_name),
                )
                cur.execute(query, (sample_rows_per_table,))
                rows = cur.fetchall()

        if not rows:
            return "_Tabela sem linhas de exemplo._"

        rendered_rows = [
            [self._format_sample_value(cell) for cell in row]
            for row in rows
        ]
        return self._format_markdown_table(selected_columns, rendered_rows)

    def _select_tables(self, question: str, max_tables: int | None) -> list[str]:
        tables = self._list_tables()
        if max_tables is None or max_tables <= 0 or max_tables >= len(tables):
            return tables

        keywords = self._tokenize_keywords(question)
        scored_tables: list[tuple[int, str]] = []
        for table_name in tables:
            metadata = self._table_metadata(table_name)
            score = self._score_text(f"{table_name}\n{metadata}", keywords)
            scored_tables.append((score, table_name))

        scored_tables.sort(key=lambda item: (-item[0], item[1]))
        selected = [table_name for _, table_name in scored_tables[:max_tables]]
        return sorted(selected)

    def _select_examples(self, question: str, max_examples: int) -> list[dict[str, Any]]:
        if max_examples <= 0:
            return []

        train_set_path = self.database_profile.profile_dir / "train_set.json"
        if not train_set_path.exists():
            return []

        try:
            examples = json.loads(train_set_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if not isinstance(examples, list):
            return []

        keywords = self._tokenize_keywords(question)
        scored_examples: list[tuple[int, int, dict[str, Any]]] = []
        for index, row in enumerate(examples):
            example_question = self._row_question(row)
            example_sql = self._row_sql(row)
            if not example_question or not example_sql:
                continue
            score = self._score_text(example_question, keywords)
            scored_examples.append((score, index, row))

        scored_examples.sort(key=lambda item: (-item[0], item[1]))
        selected_rows = [row for _, _, row in scored_examples[:max_examples]]
        return selected_rows

    @staticmethod
    def _approx_token_count(text: str) -> int:
        return len(re.findall(r"\w+|[^\w\s]", text, flags=re.UNICODE))

    def _table_prompt_block(
        self,
        table_name: str,
        sample_rows_per_table: int,
        max_sample_columns: int,
    ) -> str:
        metadata = self._table_metadata(table_name)
        description = self._extract_markdown_section(metadata, "Descrição")
        business_rules = self._extract_markdown_section(metadata, "Regras de Negócio")
        relationships = self._extract_markdown_section(metadata, "Relacionamentos")
        column_comments = self._parse_column_comments(metadata)
        sample_rows = self._sample_rows_markdown(
            table_name,
            sample_rows_per_table=sample_rows_per_table,
            max_sample_columns=max_sample_columns,
        )

        parts = [f"### {self.schema}.{table_name}"]
        parts.append("DDL:")
        parts.append(f"```sql\n{self._render_table_ddl(table_name)}\n```")

        if description:
            parts.append("Descricao:")
            parts.append(description)

        if business_rules:
            parts.append("Regras de negocio:")
            parts.append(business_rules)

        if column_comments:
            parts.append("Comentarios das colunas:")
            parts.extend(f"- {column}: {description}" for column, description in column_comments.items())

        if relationships:
            parts.append("Relacionamentos:")
            parts.append(relationships)

        parts.append(
            f"Amostras de linhas (ate {sample_rows_per_table} linha(s), max {max_sample_columns} coluna(s), geometry omitida quando existir):"
        )
        parts.append(sample_rows)

        return "\n".join(parts).strip()

    def build_prompt(
        self,
        question: str,
        *,
        max_tables: int | None = None,
        sample_rows_per_table: int = DEFAULT_SAMPLE_ROWS_PER_TABLE,
        max_sample_columns: int = DEFAULT_MAX_SAMPLE_COLUMNS,
        few_shot_examples: int = DEFAULT_FEW_SHOT_EXAMPLES,
    ) -> PromptBuildResult:
        selected_tables = self._select_tables(question, max_tables=max_tables)
        selected_examples = self._select_examples(question, max_examples=few_shot_examples)

        prompt_parts = [
            f"Banco: {self.database_name}",
            f"Schema padrao: {self.schema}",
            "Dialeto SQL: PostgreSQL",
        ]

        if self.database_overview:
            prompt_parts.extend(
                [
                    "",
                    "<database_overview>",
                    self.database_overview,
                    "</database_overview>",
                ]
            )

        if self.tables_list:
            prompt_parts.extend(
                [
                    "",
                    "<tables_reference>",
                    self.tables_list,
                    "</tables_reference>",
                ]
            )

        if self.relationships:
            prompt_parts.extend(
                [
                    "",
                    "<relationships_reference>",
                    self.relationships,
                    "</relationships_reference>",
                ]
            )

        if self.prompt_context:
            prompt_parts.extend(
                [
                    "",
                    "<database_specific_context>",
                    self.prompt_context,
                    "</database_specific_context>",
                ]
            )

        if selected_examples:
            prompt_parts.extend(["", "<few_shot_examples>"])
            for example_index, example in enumerate(selected_examples, start=1):
                prompt_parts.extend(
                    [
                        f"Exemplo {example_index}:",
                        f"Pergunta: {self._row_question(example)}",
                        "SQL:",
                        self._row_sql(example),
                        "",
                    ]
                )
            prompt_parts.append("</few_shot_examples>")

        prompt_parts.extend(["", "<schema_context>"])
        for table_name in selected_tables:
            prompt_parts.append(
                self._table_prompt_block(
                    table_name,
                    sample_rows_per_table=sample_rows_per_table,
                    max_sample_columns=max_sample_columns,
                )
            )
            prompt_parts.append("")
        prompt_parts.append("</schema_context>")

        prompt_parts.extend(
            [
                "",
                "<instruction>",
                "Gere uma unica consulta SQL PostgreSQL que responda a pergunta do usuario.",
                "Regras:",
                "- Retorne somente a SQL final.",
                "- Nao use markdown nem blocos ```.",
                "- Nao inclua explicacoes.",
                "- Use apenas tabelas e colunas presentes no contexto fornecido.",
                "- Respeite as regras de negocio, metadados e exemplos.",
                "- Quando a pergunta pedir contagem, soma, media, ranking ou filtro temporal, reflita isso explicitamente na SQL.",
                "</instruction>",
                "",
                f"Pergunta do usuario: {question}",
                "",
                "SQL:",
            ]
        )

        user_prompt = "\n".join(prompt_parts).strip()
        prompt_text = f"[SYSTEM]\n{SYSTEM_PROMPT.strip()}\n\n[USER]\n{user_prompt}\n"

        return PromptBuildResult(
            system_prompt=SYSTEM_PROMPT.strip(),
            user_prompt=user_prompt,
            prompt_text=prompt_text,
            selected_tables=selected_tables,
            selected_examples=[
                str(example.get("id") or self._row_question(example)) for example in selected_examples
            ],
            prompt_char_count=len(prompt_text),
            prompt_estimated_tokens=self._approx_token_count(prompt_text),
        )

    @staticmethod
    def _coerce_model_reasoning_config(model_config: dict[str, Any]) -> dict[str, Any] | None:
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
    def _message_text(message: Any) -> str:
        content = getattr(message, "content", None)
        if content is None and isinstance(message, dict):
            content = message.get("content")

        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(str(item.get("text") or ""))
                else:
                    parts.append(str(item))
            return "\n".join(part for part in parts if part)
        return str(content or "")

    @staticmethod
    def _strip_code_fences(text: str) -> str:
        stripped = text.strip()
        stripped = re.sub(r"^\s*```(?:sql)?\s*", "", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"\s*```\s*$", "", stripped)
        return stripped.strip()

    @staticmethod
    def _extract_first_statement(sql_like_text: str) -> str:
        text = sql_like_text.strip()
        if not text:
            return ""

        start_match = re.search(r"\b(select|with)\b", text, flags=re.IGNORECASE)
        if not start_match:
            return ""
        text = text[start_match.start() :]

        depth = 0
        in_single_quote = False
        in_double_quote = False
        index = 0

        while index < len(text):
            char = text[index]
            next_char = text[index + 1] if index + 1 < len(text) else ""

            if in_single_quote:
                if char == "'" and next_char == "'":
                    index += 2
                    continue
                if char == "'":
                    in_single_quote = False
                index += 1
                continue

            if in_double_quote:
                if char == '"':
                    in_double_quote = False
                index += 1
                continue

            if char == "'":
                in_single_quote = True
                index += 1
                continue
            if char == '"':
                in_double_quote = True
                index += 1
                continue
            if char == "(":
                depth += 1
                index += 1
                continue
            if char == ")":
                depth = max(0, depth - 1)
                index += 1
                continue
            if char == ";" and depth == 0:
                return text[: index + 1].strip()
            index += 1

        return text.strip()

    @classmethod
    def extract_sql(cls, raw_response: str) -> str:
        cleaned = cls._strip_code_fences(raw_response)
        cleaned = re.sub(r"^\s*sql\s*:\s*", "", cleaned, flags=re.IGNORECASE)
        return cls._extract_first_statement(cleaned)

    @staticmethod
    def _slugify(value: str, fallback: str = "artifact") -> str:
        slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(value or "")).strip("._-")
        return slug or fallback

    def generate_sql(
        self,
        question: str,
        *,
        max_tables: int | None = None,
        sample_rows_per_table: int = DEFAULT_SAMPLE_ROWS_PER_TABLE,
        max_sample_columns: int = DEFAULT_MAX_SAMPLE_COLUMNS,
        few_shot_examples: int = DEFAULT_FEW_SHOT_EXAMPLES,
        temperature: float | None = None,
        max_completion_tokens: int = DEFAULT_MAX_COMPLETION_TOKENS,
        artifacts_dir: str | Path | None = None,
        artifact_stem: str | None = None,
    ) -> dict[str, Any]:
        prompt = self.build_prompt(
            question,
            max_tables=max_tables,
            sample_rows_per_table=sample_rows_per_table,
            max_sample_columns=max_sample_columns,
            few_shot_examples=few_shot_examples,
        )

        prompt_path = ""
        response_path = ""
        raw_response = ""

        if artifacts_dir is not None:
            artifacts_path = Path(artifacts_dir)
            artifacts_path.mkdir(parents=True, exist_ok=True)
            safe_stem = self._slugify(artifact_stem or question)
            prompt_file = artifacts_path / f"{safe_stem}_prompt.txt"
            prompt_file.write_text(prompt.prompt_text, encoding="utf-8")
            prompt_path = str(prompt_file)

        model_config = self.models[self.model_index]
        completion_kwargs: dict[str, Any] = {
            "model": f"{model_config['provider']}/{model_config['model_name']}",
            "messages": [
                {"role": "system", "content": prompt.system_prompt},
                {"role": "user", "content": prompt.user_prompt},
            ],
            "base_url": model_config.get("base_url"),
            "api_key": model_config.get("api_key"),
            "max_completion_tokens": max_completion_tokens,
        }

        if temperature is not None:
            completion_kwargs["temperature"] = temperature

        model_extra_body = self._build_model_extra_body(model_config)
        if model_extra_body:
            completion_kwargs["extra_body"] = model_extra_body

        reasoning_effort = model_config.get("reasoning_effort")
        if reasoning_effort not in (None, ""):
            completion_kwargs["reasoning_effort"] = str(reasoning_effort).strip().lower()

        response = completion(**completion_kwargs)
        response_message = response.choices[0].message
        raw_response = self._message_text(response_message).strip()
        generated_sql = self.extract_sql(raw_response)

        if artifacts_dir is not None:
            artifacts_path = Path(artifacts_dir)
            safe_stem = self._slugify(artifact_stem or question)
            response_file = artifacts_path / f"{safe_stem}_response.txt"
            response_file.write_text(raw_response + "\n", encoding="utf-8")
            response_path = str(response_file)

        status = "success" if generated_sql else "parse_error"
        message = "" if generated_sql else "Could not extract a SQL query from the model response."

        return {
            "status": status,
            "sql_query": generated_sql,
            "message": message,
            "raw_response": raw_response,
            "prompt_file": prompt_path,
            "response_file": response_path,
            "selected_tables": prompt.selected_tables,
            "selected_examples": prompt.selected_examples,
            "prompt_char_count": prompt.prompt_char_count,
            "prompt_estimated_tokens": prompt.prompt_estimated_tokens,
        }


def classic_question_to_sql(
    question: str,
    *,
    model_index: int = 5,
    database: str = DEFAULT_DATABASE,
    schema: str | None = None,
    config_path: str = str(MODELS_CONFIG_PATH),
    verbose: int = 0,
    max_tables: int | None = None,
    sample_rows_per_table: int = DEFAULT_SAMPLE_ROWS_PER_TABLE,
    max_sample_columns: int = DEFAULT_MAX_SAMPLE_COLUMNS,
    few_shot_examples: int = DEFAULT_FEW_SHOT_EXAMPLES,
    temperature: float | None = None,
    max_completion_tokens: int = DEFAULT_MAX_COMPLETION_TOKENS,
    artifacts_dir: str | Path | None = None,
    artifact_stem: str | None = None,
) -> dict[str, Any]:
    runner = ClassicTextToSQLRunner(
        config_path=config_path,
        model_index=model_index,
        database=database,
        schema=schema,
        verbose=verbose,
    )
    return runner.generate_sql(
        question,
        max_tables=max_tables,
        sample_rows_per_table=sample_rows_per_table,
        max_sample_columns=max_sample_columns,
        few_shot_examples=few_shot_examples,
        temperature=temperature,
        max_completion_tokens=max_completion_tokens,
        artifacts_dir=artifacts_dir,
        artifact_stem=artifact_stem,
    )
