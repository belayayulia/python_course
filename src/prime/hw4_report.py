import argparse
import logging
from decimal import Decimal
from pathlib import Path

from prime.config import get_engine
from prime.hw4_payments import (
    PaymentDay,
    fetch_clickhouse,
    fetch_postgres,
    open_clickhouse,
    variant_week,
)
from prime.hw4_rates import collect_rates

logger = logging.getLogger(__name__)


def load_payments(first_day, end_day) -> list[PaymentDay]:
    try:
        engine = get_engine()
        try:
            with engine.connect() as conn:
                postgres, _ = fetch_postgres(conn, first_day, end_day)
        finally:
            engine.dispose()
    except Exception as error:
        # Текст исключения драйвера может содержать параметры подключения
        raise RuntimeError(f"PostgreSQL: {type(error).__name__}") from None

    try:
        with open_clickhouse() as client:
            clickhouse, _ = fetch_clickhouse(client, first_day, end_day)
    except Exception as error:
        raise RuntimeError(f"ClickHouse: {type(error).__name__}") from None

    # PaymentDay сравнивает дату и все три показателя, включая целые копейки
    for pg_day, ch_day in zip(postgres, clickhouse, strict=True):
        if pg_day != ch_day:
            raise RuntimeError(
                f"Расхождение за {pg_day.day}: "
                f"PostgreSQL {pg_day}; ClickHouse {ch_day}"
            )

    return postgres


def format_report(
    payments: list[PaymentDay], currency: str, cache_path: Path
) -> str:
    rates, missing = collect_rates(
        cache_path, [row.day for row in payments], currency
    )
    lines = [
        "| День UTC | Попытки | Успешные | Выручка, коп. | Валюта | "
        "Дата курса | Руб. за единицу | Выручка в валюте | Примечание |",
        "|---|---:|---:|---:|---|---|---:|---:|---|",
    ]

    for row in payments:
        # При пропуске курса валютные поля остаются пустыми, строка выручки в отчете
        rate = rates.get(row.day)
        rate_day = ""
        rub_per_unit = ""
        converted = ""
        if rate is not None:
            rate_day = rate.rate_day.isoformat()
            rub_per_unit = str(rate.rub_per_unit)
            # Делим рубли на рубли за единицу валюты, округляем только при выводе
            rubles = Decimal(row.revenue_kopecks) / 100
            converted = f"{rubles / rate.rub_per_unit:.2f}"

        note = f"Нет курса: {missing[row.day]}" if row.day in missing else ""
        lines.append(
            f"| {row.day} | {row.attempts} | {row.successful} | "
            f"{row.revenue_kopecks} | {currency} | {rate_day} | "
            f"{rub_per_unit} | {converted} | {note} |"
        )

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Недельный отчёт по выручке")
    parser.add_argument("--variant", type=int, required=True)
    parser.add_argument("--cache", type=Path, default=Path("data/hw4_rates.sqlite3"))
    args = parser.parse_args()
    if args.variant < 1:
        parser.error("--variant должен быть положительным")

    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s")
    first_day, end_day, currency = variant_week(args.variant)
    try:
        payments = load_payments(first_day, end_day)
    except RuntimeError as error:
        logger.error("%s", error)
        return 1

    print(format_report(payments, currency, args.cache))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
