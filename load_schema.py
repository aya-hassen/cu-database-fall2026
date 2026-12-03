"""Load database/schema.sql into the server, without needing the mariadb command-line client.

Run:  python load_schema.py            create the database and the four tables
      python load_schema.py --reset    drop the database first (DESTROYS its data)

Uses the same DB_* environment variables as every other script (DB_PASSWORD is
required). DB_NAME (default sql_features_project) is the database that is created.
"""
import os
import pathlib
import sys

import mysql.connector

from db import get_connection, ident, statements

DEFAULT_NAME = "sql_features_project"  # the name written in database/schema.sql


def main():
    name = os.environ.get("DB_NAME", DEFAULT_NAME)
    schema = (pathlib.Path(__file__).parent / "database" / "schema.sql").read_text(encoding="utf-8")
    conn = get_connection("")  # no database selected yet
    cursor = conn.cursor()
    try:
        if "--reset" in sys.argv:
            cursor.execute(f"DROP DATABASE IF EXISTS {ident(name)}")
        for statement in statements(schema.replace(DEFAULT_NAME, name)):
            cursor.execute(statement)
        conn.commit()
        print(f"Schema loaded into database {name}.")
    except mysql.connector.Error as err:
        sys.exit(f"Could not load the schema: {err}\n"
                 "If the tables already exist, run  python load_schema.py --reset  "
                 "(this drops the database first).")
    finally:
        cursor.close()
        conn.close()


if __name__ == "__main__":
    main()
