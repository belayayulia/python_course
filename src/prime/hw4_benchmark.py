import argparse
import json
import logging
import subprocess
import sys
from dataclasses import asdict
from statistics import median

from prime.hw4_payments import (
    fetch_clickhouse,
    fetch_postgres,
    open_clickhouse,
    variant_week,
)

logger = logging.getLogger(__name__)


def peak_mib() -> float:
    """Пиковая резидентная память текущего процесса Python, в МиБ."""
    if sys.platform == "win32":
        import psutil

        return psutil.Process().memory_info().peak_wset / 2**20

    import resource

    # ru_maxrss на macOS выражен в байтах, на Linux в КиБ
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (2**20 if sys.platform == "darwin" else 2**10)


def measure(fetch, connection, first_day, end_day, repeats: int) -> dict:
    # Прогрев на том же соединении, его время не входит в итоговую таблицу
    reference, _ = fetch(connection, first_day, end_day)
    times = []

    for _ in range(repeats):
        rows, elapsed_ms = fetch(connection, first_day, end_day)
        for expected, actual in zip(reference, rows, strict=True):
            if actual != expected:
                raise RuntimeError(f"Данные изменились за {expected.day}")
        times.append(elapsed_ms)

    return {
        "rows": [asdict(row) for row in reference],
        "times_ms": times,
        "peak_mib": peak_mib(),
    }


def run_worker(backend: str, variant: int, repeats: int) -> dict:
    first_day, end_day, _ = variant_week(variant)

    if backend == "postgres":
        from prime.config import get_engine

        engine = get_engine()
        try:
            with engine.connect() as conn:
                return measure(fetch_postgres, conn, first_day, end_day, repeats)
        finally:
            engine.dispose()

    with open_clickhouse() as client:
        return measure(fetch_clickhouse, client, first_day, end_day, repeats)


def main() -> int:
    parser = argparse.ArgumentParser(description="Сравнение PostgreSQL и ClickHouse")
    parser.add_argument("--variant", type=int, required=True)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--worker", choices=("postgres", "clickhouse"),
                        help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.variant < 1:
        parser.error("--variant должен быть положительным")
    if args.repeats < 3:
        parser.error("--repeats должен быть не меньше 3")

    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s")

    if args.worker:
        logging.getLogger("clickhouse_connect").setLevel(logging.CRITICAL)
        try:
            result = run_worker(args.worker, args.variant, args.repeats)
        except Exception as error:
            logger.error("%s: %s", args.worker, type(error).__name__)
            return 1
        print(json.dumps(result, default=str))
        return 0

    results = {}
    for backend in ("postgres", "clickhouse"):
        # Пик RSS считается за жизнь процесса, поэтому каждой базе нужен свой Python
        command = [
            sys.executable, "-m", "prime.hw4_benchmark",
            "--variant", str(args.variant),
            "--repeats", str(args.repeats),
            "--worker", backend,
        ]
        try:
            completed = subprocess.run(
                command, stdout=subprocess.PIPE, encoding="utf-8", check=True
            )
        except subprocess.CalledProcessError:
            return 1
        results[backend] = json.loads(completed.stdout)

    pg_rows = results["postgres"]["rows"]
    ch_rows = results["clickhouse"]["rows"]
    for pg_day, ch_day in zip(pg_rows, ch_rows, strict=True):
        if pg_day != ch_day:
            logger.error("Расхождение за %s: %s / %s", pg_day["day"], pg_day, ch_day)
            return 1

    print(f"Данные совпадают: {pg_rows[0]['day']} — {pg_rows[-1]['day']} UTC.")
    print("| Хранилище | Повторы, мс | Медиана, мс | Пик RSS, МиБ |")
    print("|---|---|---:|---:|")
    for backend, label in [("postgres", "PostgreSQL"), ("clickhouse", "ClickHouse")]:
        result = results[backend]
        times = result["times_ms"]
        formatted_times = ", ".join(f"{value:.2f}" for value in times)
        print(
            f"| {label} | {formatted_times} | {median(times):.2f} | "
            f"{result['peak_mib']:.2f} |"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
