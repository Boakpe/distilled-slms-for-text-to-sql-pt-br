#!/usr/bin/env python3

from __future__ import annotations

import argparse

import psycopg2
from psycopg2 import sql as psycopg_sql

from agent.core.database_profiles import (
    DEFAULT_DATABASE,
    available_database_names,
    load_database_profile,
)


def ensure_database(database: str, recreate: bool = False) -> None:
    profile = load_database_profile(database)
    if profile.dbms != "postgres":
        raise ValueError(f"Database bootstrap currently supports only postgres profiles, not '{profile.dbms}'.")
    if profile.setup_sql_path is None or not profile.setup_sql_path.exists():
        raise ValueError(f"Database profile '{database}' does not define a setup SQL file.")

    maintenance_config = dict(profile.connection)
    target_database = maintenance_config.pop("database")
    maintenance_config["database"] = "postgres"
    client_encoding = profile.client_encoding

    conn = psycopg2.connect(**maintenance_config, client_encoding=client_encoding)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (target_database,))
            exists = cur.fetchone() is not None

            if exists and recreate:
                cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()", (target_database,))
                cur.execute(
                    psycopg_sql.SQL("DROP DATABASE {}").format(
                        psycopg_sql.Identifier(target_database)
                    )
                )
                exists = False

            if not exists:
                cur.execute(
                    psycopg_sql.SQL("CREATE DATABASE {}").format(
                        psycopg_sql.Identifier(target_database)
                    )
                )
    finally:
        conn.close()

    target_config = dict(profile.connection)
    setup_sql = profile.setup_sql_path.read_text(encoding="utf-8")
    with psycopg2.connect(**target_config, client_encoding=client_encoding) as conn:
        with conn.cursor() as cur:
            cur.execute(setup_sql)
        conn.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description="Create or refresh a database from a profile seed SQL file.")
    parser.add_argument(
        "--database",
        "-d",
        default=DEFAULT_DATABASE,
        help="Database profile name.",
    )
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="Drop and recreate the target database before loading the seed SQL.",
    )
    parser.add_argument(
        "--list-databases",
        action="store_true",
        help="List the available database profiles and exit.",
    )
    args = parser.parse_args()

    if args.list_databases:
        for name in available_database_names():
            print(name)
        return

    ensure_database(args.database, recreate=args.recreate)
    print(f"Database '{args.database}' is ready.")


if __name__ == "__main__":
    main()
