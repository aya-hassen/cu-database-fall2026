"""Shared database helpers for every script in this repository.

Connection settings come from environment variables, never from the code:
    DB_HOST (default 127.0.0.1), DB_PORT (default 3306), DB_USER (default root),
    DB_PASSWORD (required), DB_NAME (default sql_features_project)
"""
import os
import re

import mysql.connector

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


def get_connection(database=None):
    """Open a connection from the environment.

    `database` overrides DB_NAME; pass "" to connect without selecting a database."""
    if database is None:
        database = os.environ.get("DB_NAME", "sql_features_project")
    return mysql.connector.connect(
        host=os.environ.get("DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("DB_PORT", "3306")),
        user=os.environ.get("DB_USER", "root"),
        password=os.environ["DB_PASSWORD"],
        database=database or None,
    )


def ident(name):
    """Return `name` as a quoted SQL identifier, or raise ValueError.

    Identifiers (table and database names) cannot be sent as %s parameters, so
    every script that builds a statement around a table name passes the name
    through here first: only letters, digits and underscores are accepted, and
    the result is wrapped in backticks. Values always go through %s parameters.
    """
    if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
        raise ValueError(f"not a safe SQL identifier: {name!r}")
    return f"`{name}`"


def server_version(cursor):
    cursor.execute("SELECT VERSION()")
    return cursor.fetchone()[0]


def version_tuple(version_string):
    """'13.0.2-MariaDB' -> (13, 0, 2); '10.11.14-MariaDB-0ubuntu0.24.04.1' -> (10, 11, 14)."""
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", version_string)
    if not match:
        raise ValueError(f"cannot parse version: {version_string!r}")
    return tuple(int(part) for part in match.groups())


def statements(sql_text):
    """Split a SQL script into statements, dropping `--` comments.

    Good enough for the scripts in this repository, which contain no semicolons
    or `--` inside string literals."""
    lines = [re.sub(r"--.*$", "", line) for line in sql_text.splitlines()]
    return [part.strip() for part in "\n".join(lines).split(";") if part.strip()]
