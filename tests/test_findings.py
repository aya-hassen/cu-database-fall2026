"""Automated checks of what the README claims.

Run:  python -m unittest discover -s tests -v        (from the repository root)
Needs a MariaDB server and the usual DB_* environment variables (DB_PASSWORD is
required). The tests build their own database, `sql_features_test` (override
with TEST_DB_NAME), from database/schema.sql and drop it at the end, so the
project database is never touched.

Each test states a claim from the README and checks it against the server:
the column types, that INET4 sorts and ranges correctly where VARCHAR does not,
that RETURNING gives the rows a separate SELECT would, the 5-against-9 statement
count, that converting existing tables keeps every row, that the schema in the
README is the schema in database/schema.sql, and that every example in
examples/ runs. Tests for features a server is too old for are skipped with
the reason, not silently passed.
"""
import ipaddress
import os
import pathlib
import re
import time
import unittest
import uuid

import mysql.connector

import app_baseline
import app_modern
import generate_data
import measure_range_query
import returning_demo
from db import get_connection, ident, statements, version_tuple

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEST_DB = os.environ.get("TEST_DB_NAME", "sql_features_test")
STRICT = "STRICT_TRANS_TABLES,STRICT_ALL_TABLES,ERROR_FOR_DIVISION_BY_ZERO"


def run_script(cursor, sql_text):
    for statement in statements(sql_text):
        cursor.execute(statement)
        if cursor.with_rows:
            cursor.fetchall()


def normalise(sql_text):
    """Compare two CREATE TABLE statements without caring about layout or comments."""
    text = re.sub(r"--.*$", "", sql_text, flags=re.M)
    text = re.sub(r"\s+", " ", text).strip().lower()
    return re.sub(r"\s*([(),])\s*", r"\1", text)


def create_tables(sql_text):
    return {normalise(s) for s in statements(sql_text) if s.lower().startswith("create table")}


def setUpModule():
    admin = get_connection("")
    cursor = admin.cursor()
    cursor.execute(f"DROP DATABASE IF EXISTS {ident(TEST_DB)}")
    schema = (ROOT / "database" / "schema.sql").read_text(encoding="utf-8")
    run_script(cursor, schema.replace("sql_features_project", TEST_DB))
    admin.commit()
    cursor.close()
    admin.close()
    os.environ["DB_NAME"] = TEST_DB  # the app modules read this when they connect


def tearDownModule():
    admin = get_connection("")
    cursor = admin.cursor()
    cursor.execute(f"DROP DATABASE IF EXISTS {ident(TEST_DB)}")
    admin.commit()
    cursor.close()
    admin.close()


class DatabaseTestCase(unittest.TestCase):
    def setUp(self):
        self.conn = get_connection(TEST_DB)
        self.cursor = self.conn.cursor()
        self.cursor.execute("SELECT VERSION()")
        self.version = version_tuple(self.cursor.fetchone()[0])
        self.cursor.execute("SET SESSION sql_mode = %s", (STRICT,))

    def tearDown(self):
        self.conn.rollback()
        self.cursor.close()
        self.conn.close()

    def scratch(self, ddl):
        """Create a scratch table for one test (dropped with the whole database)."""
        self.cursor.execute(ddl)


class HelperTests(unittest.TestCase):
    """No database needed."""

    def test_ident_accepts_plain_names_and_quotes_them(self):
        self.assertEqual(ident("users_modern"), "`users_modern`")

    def test_ident_rejects_anything_that_could_carry_sql(self):
        for bad in ("users; DROP TABLE x", "a b", "a`b", "", "1abc", "x" * 70):
            with self.assertRaises(ValueError, msg=bad):
                ident(bad)

    def test_version_tuple(self):
        self.assertEqual(version_tuple("13.0.2-MariaDB"), (13, 0, 2))
        self.assertEqual(version_tuple("10.11.14-MariaDB-0ubuntu0.24.04.1"), (10, 11, 14))

    def test_generated_data_is_reproducible_and_mixes_address_widths(self):
        first = generate_data.build_rows(200, 200, "pw")
        second = generate_data.build_rows(200, 200, "pw")
        self.assertEqual(first, second, "the fixed seed must give identical rows")
        parts = {len(p) for _id, _u, ip in first[1] for p in ip.split(".")}
        self.assertTrue({1, 2, 3} <= parts, "text sorting only goes wrong with mixed widths")

    def test_readme_schema_is_the_schema_file(self):
        """README section 3 says it must always agree with database/schema.sql."""
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        block = re.search(r"```sql\n(-- Modern:.*?)```", readme, flags=re.S)
        self.assertIsNotNone(block, "the schema block is missing from the README")
        schema = (ROOT / "database" / "schema.sql").read_text(encoding="utf-8")
        in_readme, in_file = create_tables(block.group(1)), create_tables(schema)
        self.assertEqual(len(in_file), 4)
        self.assertEqual(in_readme, in_file)


class ColumnTypeTests(DatabaseTestCase):
    EXPECTED = {
        ("users_modern", "id"): "uuid",
        ("login_log_modern", "id"): "uuid",
        ("login_log_modern", "user_id"): "uuid",
        ("login_log_modern", "ip_address"): "inet4",
        ("users_baseline", "id"): "char(36)",
        ("login_log_baseline", "id"): "char(36)",
        ("login_log_baseline", "user_id"): "char(36)",
        ("login_log_baseline", "ip_address"): "varchar(15)",
    }

    def test_every_column_has_the_documented_type(self):
        for (table, column), expected in self.EXPECTED.items():
            self.cursor.execute(
                "SELECT COLUMN_TYPE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND COLUMN_NAME = %s",
                (TEST_DB, table, column))
            self.assertEqual(self.cursor.fetchone()[0].lower(), expected, f"{table}.{column}")


class Inet4Tests(DatabaseTestCase):
    ADDRESSES = ["192.168.1.10", "192.168.1.9", "10.0.0.2", "100.0.0.1",
                 "192.168.1.2", "9.255.255.255", "10.0.0.10", "192.168.1.100"]

    def setUp(self):
        super().setUp()
        self.scratch("CREATE OR REPLACE TABLE t_native (ip INET4 NOT NULL)")
        self.scratch("CREATE OR REPLACE TABLE t_text (ip VARCHAR(15) CHARACTER SET ascii NOT NULL)")
        for table in ("t_native", "t_text"):
            self.cursor.executemany(f"INSERT INTO {ident(table)} VALUES (%s)",
                                    [(ip,) for ip in self.ADDRESSES])

    def column(self, sql):
        self.cursor.execute(sql)
        return [str(r[0]) for r in self.cursor.fetchall()]

    def test_inet4_sorts_numerically_and_varchar_does_not(self):
        expected = [str(ip) for ip in sorted(ipaddress.ip_address(a) for a in self.ADDRESSES)]
        self.assertEqual(self.column("SELECT ip FROM t_native ORDER BY ip"), expected)
        self.assertNotEqual(self.column("SELECT ip FROM t_text ORDER BY ip"), expected)

    def test_range_query_is_complete_on_inet4_and_silently_incomplete_on_varchar(self):
        low, high = ipaddress.ip_address("192.168.1.2"), ipaddress.ip_address("192.168.1.20")
        expected = sorted((a for a in self.ADDRESSES if low <= ipaddress.ip_address(a) <= high),
                          key=ipaddress.ip_address)
        sql = "SELECT ip FROM {} WHERE ip BETWEEN '192.168.1.2' AND '192.168.1.20'"
        got_native = sorted(self.column(sql.format("t_native")), key=ipaddress.ip_address)
        got_text = sorted(self.column(sql.format("t_text")), key=ipaddress.ip_address)
        self.assertEqual(got_native, expected)
        self.assertEqual(len(expected), 3)
        self.assertLess(len(got_text), len(expected))

    def test_inet4_rejects_bad_addresses_under_strict_mode_and_varchar_keeps_them(self):
        for bad in ("256.1.1.1", "192.168.1", "::1", "not-an-ip"):
            with self.assertRaises(mysql.connector.Error, msg=bad):
                self.cursor.execute("INSERT INTO t_native VALUES (%s)", (bad,))
        self.cursor.execute("INSERT INTO t_text VALUES ('256.1.1')")  # no complaint


class UuidTests(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        self.scratch("CREATE OR REPLACE TABLE t_uuid (id UUID NOT NULL DEFAULT UUID(), n INT)")
        self.scratch("CREATE OR REPLACE TABLE t_char (id CHAR(36) CHARACTER SET ascii NOT NULL)")

    def test_server_generates_valid_unique_ids(self):
        self.cursor.executemany("INSERT INTO t_uuid (n) VALUES (%s)", [(i,) for i in range(500)])
        self.cursor.execute("SELECT id FROM t_uuid")
        ids = [str(r[0]) for r in self.cursor.fetchall()]
        self.assertEqual(len(set(ids)), 500)
        for value in ids:
            self.assertEqual(str(uuid.UUID(value)), value)  # canonical lower-case form

    def test_native_type_normalises_spelling(self):
        for spelling in ("5F4D2A10-3B7C-4E0A-9D51-0A1B2C3D4E5F", "5f4d2a103b7c4e0a9d510a1b2c3d4e5f"):
            self.cursor.execute("DELETE FROM t_uuid")
            self.cursor.execute("INSERT INTO t_uuid (id, n) VALUES (%s, 1)", (spelling,))
            self.cursor.execute("SELECT id FROM t_uuid")
            self.assertEqual(str(self.cursor.fetchone()[0]), "5f4d2a10-3b7c-4e0a-9d51-0a1b2c3d4e5f")

    def test_native_type_rejects_non_uuids_and_char36_keeps_them(self):
        for bad in ("not-a-uuid", "zzzzzzzz-3b7c-4e0a-9d51-0a1b2c3d4e5f", ""):
            with self.assertRaises(mysql.connector.Error, msg=repr(bad)):
                self.cursor.execute("INSERT INTO t_uuid (id, n) VALUES (%s, 1)", (bad,))
            self.cursor.execute("INSERT INTO t_char VALUES (%s)", (bad,))  # no complaint


class ReturningTests(DatabaseTestCase):
    def test_insert_returning_equals_a_following_select(self):
        self.cursor.execute(
            "INSERT INTO users_modern (email, password_hash) VALUES ('r@example.com', 'x') "
            "RETURNING id, created_at")
        returned = self.cursor.fetchone()
        self.cursor.execute("SELECT id, created_at FROM users_modern WHERE email = 'r@example.com'")
        self.assertEqual(returned, self.cursor.fetchone())

    def test_delete_returning_equals_select_for_update_then_delete(self):
        counter = returning_demo.Counter()
        for version in ("modern", "baseline"):
            self.cursor.execute(f"DELETE FROM {ident('login_log_' + version)}")
            self.cursor.execute(f"DELETE FROM {ident('users_' + version)}")
        uid_m = self.insert_user("users_modern", "m@example.com")
        uid_b = self.insert_user("users_baseline", "b@example.com", str(uuid.uuid4()))
        for ip in returning_demo.IPS:
            self.cursor.execute("INSERT INTO login_log_modern (user_id, ip_address) VALUES (%s, %s)",
                                (uid_m, ip))
            self.cursor.execute(
                "INSERT INTO login_log_baseline (id, user_id, ip_address) VALUES (%s, %s, %s)",
                (str(uuid.uuid4()), uid_b, ip))
        modern = returning_demo.delete_logins_modern(counter, self.cursor, uid_m)
        modern_statements, counter.n = counter.n, 0
        baseline = returning_demo.delete_logins_baseline(counter, self.cursor, uid_b)
        self.assertEqual(modern, baseline)
        self.assertEqual((modern_statements, counter.n), (1, 2))

    def insert_user(self, table, email, user_id=None):
        if user_id:
            self.cursor.execute(f"INSERT INTO {ident(table)} (id, email, password_hash) "
                                "VALUES (%s, %s, 'x')", (user_id, email))
            return user_id
        self.cursor.execute(f"INSERT INTO {ident(table)} (email, password_hash) "
                            "VALUES (%s, 'x') RETURNING id", (email,))
        return self.cursor.fetchone()[0]

    def test_update_returning_old_value(self):
        if self.version < (13, 0, 0):
            self.skipTest("UPDATE ... RETURNING and OLD_VALUE() need MariaDB 13.0 or newer")
        uid = self.insert_user("users_modern", "old@example.com")
        rows = returning_demo.change_email_modern(returning_demo.Counter(), self.cursor, uid,
                                                  "new@example.com")
        self.assertEqual(rows, [("old@example.com", "new@example.com")])

    def test_returning_values_are_not_kept_when_the_transaction_rolls_back(self):
        self.cursor.execute("INSERT INTO users_modern (email, password_hash) VALUES "
                            "('ghost@example.com', 'x') RETURNING id")
        self.assertIsNotNone(self.cursor.fetchone())
        self.conn.rollback()
        self.cursor.execute("SELECT COUNT(*) FROM users_modern WHERE email = 'ghost@example.com'")
        self.assertEqual(self.cursor.fetchone()[0], 0)


class StatementCountTests(DatabaseTestCase):
    """README: the same flow is 5 statements with the features and 9 without."""

    def flow(self, module, table):
        module.QUERY_COUNT = 0
        user_id, _created = module.signup(self.cursor, f"flow-{table}@example.com", "pw")
        for ip in ("192.168.1.10", "192.168.1.9", "10.0.0.2"):
            module.log_login(self.cursor, user_id, ip)
        module.run(self.cursor, f"SELECT ip_address FROM {ident(table)} "
                                "WHERE user_id = %s ORDER BY ip_address", (user_id,))
        self.cursor.fetchall()
        return module.QUERY_COUNT

    def test_five_statements_against_nine(self):
        self.assertEqual(self.flow(app_modern, "login_log_modern"), 5)
        self.assertEqual(self.flow(app_baseline, "login_log_baseline"), 9)

    def test_baseline_app_shows_the_text_ordering_problem(self):
        self.flow(app_baseline, "login_log_baseline")
        self.cursor.execute("SELECT ip_address FROM login_log_baseline ORDER BY ip_address")
        ips = [r[0] for r in self.cursor.fetchall()]
        self.assertLess(ips.index("192.168.1.10"), ips.index("192.168.1.9"))


class LimitTests(DatabaseTestCase):
    def test_aggregate_in_returning_is_refused(self):
        self.scratch("CREATE OR REPLACE TABLE t_ret (n INT)")
        with self.assertRaises(mysql.connector.Error):
            self.cursor.execute("INSERT INTO t_ret VALUES (1) RETURNING SUM(n)")

    def test_inet4_values_go_into_inet6_columns(self):
        if self.version < (11, 3, 0):
            self.skipTest("INET4 to INET6 conversion needs MariaDB 11.3 or newer")
        self.scratch("CREATE OR REPLACE TABLE t_a (v INET4 NOT NULL)")
        self.scratch("CREATE OR REPLACE TABLE t_b (v INET6 NOT NULL)")
        self.cursor.execute("INSERT INTO t_a VALUES ('192.168.1.10')")
        self.cursor.execute("INSERT INTO t_b SELECT v FROM t_a")
        self.cursor.execute("SELECT v FROM t_b")
        self.assertEqual(str(self.cursor.fetchone()[0]), "::ffff:192.168.1.10")

    def test_uuid_v7_sorts_in_creation_order(self):
        if self.version < (11, 7, 0):
            self.skipTest("UUID_V7() needs MariaDB 11.7 or newer")
        self.scratch("CREATE OR REPLACE TABLE t_v7 (n INT, v UUID NOT NULL DEFAULT UUID_V7())")
        for n in range(20):
            self.cursor.execute("INSERT INTO t_v7 (n) VALUES (%s)", (n,))
            time.sleep(0.005)
        self.cursor.execute("SELECT n FROM t_v7 ORDER BY v")
        self.assertEqual([r[0] for r in self.cursor.fetchall()], list(range(20)))


class RangeQueryTests(DatabaseTestCase):
    def test_inet4_range_is_correct_and_uses_the_index(self):
        ips = [ip for _id, _user, ip in generate_data.build_rows(100, 5000, "pw")[1]]
        measure_range_query.build(self.cursor, ips)
        self.conn.commit()
        expected = measure_range_query.expected_count(ips)
        self.cursor.execute(measure_range_query.QUERIES["inet4"][1])
        self.assertEqual(self.cursor.fetchone()[0], expected)
        self.assertEqual(measure_range_query.explain(self.cursor, "inet4")["type"], "range")
        self.cursor.execute(measure_range_query.QUERIES["text_naive"][1])
        self.assertNotEqual(self.cursor.fetchone()[0], expected)
        self.assertNotEqual(measure_range_query.explain(self.cursor, "text_inet_aton")["type"], "range")


class MigrationTests(DatabaseTestCase):
    def test_converting_existing_tables_keeps_every_row(self):
        for table in ("mig_logins", "mig_users"):
            self.cursor.execute(f"DROP TABLE IF EXISTS {ident(table)}")
        self.scratch("CREATE TABLE mig_users (id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin "
                     "NOT NULL PRIMARY KEY, email VARCHAR(60) NOT NULL)")
        self.scratch("CREATE TABLE mig_logins (id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin "
                     "NOT NULL PRIMARY KEY, user_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin "
                     "NOT NULL, ip VARCHAR(15) CHARACTER SET ascii NOT NULL, KEY (user_id), "
                     "CONSTRAINT fk_mig FOREIGN KEY (user_id) REFERENCES mig_users (id))")
        user_rows, login_rows = generate_data.build_rows(50, 200, "pw")
        self.cursor.executemany("INSERT INTO mig_users VALUES (%s, %s)",
                                [(i, e) for i, e, _pw in user_rows])
        self.cursor.executemany("INSERT INTO mig_logins VALUES (%s, %s, %s)", login_rows)
        self.cursor.execute("SELECT id, user_id, ip FROM mig_logins ORDER BY id")
        before = self.cursor.fetchall()

        self.cursor.execute("ALTER TABLE mig_logins DROP FOREIGN KEY fk_mig")
        self.cursor.execute("ALTER TABLE mig_users MODIFY id UUID NOT NULL")
        self.cursor.execute("ALTER TABLE mig_logins MODIFY id UUID NOT NULL, "
                            "MODIFY user_id UUID NOT NULL, MODIFY ip INET4 NOT NULL")
        self.cursor.execute("ALTER TABLE mig_logins ADD CONSTRAINT fk_mig "
                            "FOREIGN KEY (user_id) REFERENCES mig_users (id)")

        self.cursor.execute("SELECT id, user_id, ip FROM mig_logins ORDER BY id")
        after = [tuple(str(v) for v in row) for row in self.cursor.fetchall()]
        self.assertEqual(len(after), 200)
        self.assertEqual(sorted(after), sorted(tuple(map(str, row)) for row in before))


class ExampleScriptTests(DatabaseTestCase):
    """Every file in examples/ runs from top to bottom on a server new enough for it."""

    def run_example(self, name, minimum=(10, 10, 0)):
        if self.version < minimum:
            self.skipTest(f"{name} needs MariaDB {'.'.join(map(str, minimum))} or newer")
        run_script(self.cursor, (ROOT / "examples" / name).read_text(encoding="utf-8"))

    def test_uuid(self):
        self.run_example("uuid.sql")

    def test_inet4(self):
        self.run_example("inet4.sql")

    def test_returning(self):
        self.run_example("returning.sql")

    def test_migrate_char_to_uuid(self):
        self.run_example("migrate_char_to_uuid.sql")

    def test_returning_update(self):
        self.run_example("returning_update_13.sql", minimum=(13, 0, 0))


if __name__ == "__main__":
    unittest.main()