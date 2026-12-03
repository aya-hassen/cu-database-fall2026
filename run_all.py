"""Run the project's scripts in the right order with one command.

Run:  python run_all.py                 demos, edge cases and tests (about a minute)
      python run_all.py --full          also loads the data and runs every measurement
      python run_all.py --full --rows 20000
                                        the same, on a smaller data set (fast, but the
                                        sizes are then dominated by InnoDB's 1 MB steps)

Connection settings come from the same DB_* environment variables as every
script (DB_PASSWORD is required). The schema must already be loaded:
    mariadb -u root -p < database/schema.sql      (docker compose does this for you)

The script stops at the first step that fails and says which one.
With --save the text output of the steps that write to results/ is saved
under results/ with the server version in the file name, so a run on your
own machine never overwrites the files committed from ours.
"""
import argparse
import os
import subprocess
import sys
import time

from db import get_connection, server_version

HERE = os.path.dirname(os.path.abspath(__file__))


def steps(full, rows, save_dir):
    quick = [
        ("type check", ["describe_tables.py"]),
        ("modern app", ["app_modern.py"]),
        ("baseline app", ["app_baseline.py"]),
        ("INET4 demo", ["inet4_demo.py"]),
        ("RETURNING demo", ["returning_demo.py", "50"]),
        ("edge cases", ["edge_cases.py"] + ([f"{save_dir}/edge_cases.txt"] if save_dir else [])),
    ]
    measured = [
        ("generate data", ["generate_data.py", str(rows), str(rows)]),
        # migration reads the modern tables "as loaded", and measure_storage's
        # OPTIMIZE TABLE packs them, so migration has to come first
        ("migration", ["measure_migration.py"]),
        ("split", ["measure_split.py", str(rows), str(rows)]),
        ("storage", ["measure_storage.py"]),
        ("range query", ["measure_range_query.py", str(rows), "20"]),
        ("insert speed", ["measure_insert_speed.py", str(min(rows, 100_000)), "3"]
         + ([f"{save_dir}/insert_speed.txt"] if save_dir else [])),
        ("concurrent ALTER", ["measure_concurrent_alter.py", str(rows), "3"]
         + ([f"{save_dir}/concurrent_alter.txt"] if save_dir else [])),
    ]
    tests = [("tests", ["-m", "unittest", "discover", "-s", "tests"])]
    return quick + (measured if full else []) + tests


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--full", action="store_true", help="load data and run all measurements")
    parser.add_argument("--rows", type=int, default=200_000, help="users and logins for --full")
    parser.add_argument("--save", action="store_true", help="save outputs to results/ with the server version")
    args = parser.parse_args()

    conn = get_connection()
    cursor = conn.cursor()
    version = server_version(cursor).split("-")[0]
    cursor.close()
    conn.close()
    print(f"Server: MariaDB {version}\n")

    save_dir = None
    if args.save:
        save_dir = os.path.join("results", f"run_{version}")
        os.makedirs(os.path.join(HERE, save_dir), exist_ok=True)

    for name, command in steps(args.full, args.rows, save_dir):
        print(f"=== {name} " + "=" * max(0, 60 - len(name)))
        started = time.perf_counter()
        # these scripts only print, so with --save their output is captured here
        capture = bool(save_dir) and name in ("migration", "split", "storage", "range query")
        result = subprocess.run([sys.executable] + command, cwd=HERE, text=True,
                                stdout=subprocess.PIPE if capture else None)
        if capture:
            print(result.stdout, end="")
            path = os.path.join(HERE, save_dir, name.replace(" ", "_") + ".txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(result.stdout)
        print(f"--- {name}: {time.perf_counter() - started:.1f}s\n")
        if result.returncode != 0:
            sys.exit(f"Step '{name}' failed (exit status {result.returncode}). Stopping.")
    print("All steps finished.")


if __name__ == "__main__":
    main()