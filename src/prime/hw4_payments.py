from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from time import perf_counter


@dataclass(frozen=True)
class PaymentDay:
    day: date
    attempts: int
    successful: int
    revenue_kopecks: int


def variant_week(variant: int) -> tuple[date, date, str]:
    """Вернуть начало недели, исключающую верхнюю границу и валюту."""
    if variant < 1:
        raise ValueError("Номер варианта должен быть положительным")

    first_day = date(2025, 4, 7) + timedelta(days=variant - 1)
    end_day = first_day + timedelta(days=7)
    currency = ("USD", "CNY", "JPY")[(variant - 1) % 3]
    return first_day, end_day, currency


def fill_missing_days(
    rows: list[PaymentDay], first_day: date, end_day: date
) -> list[PaymentDay]:
    """Добавить нулевые строки за дни, которых нет в результате GROUP BY."""
    by_day = {row.day: row for row in rows}
    days = (
        first_day + timedelta(days=offset)
        for offset in range((end_day - first_day).days)
    )
    return [by_day.get(day, PaymentDay(day, 0, 0, 0)) for day in days]


def fetch_postgres(
    conn, first_day: date, end_day: date
) -> tuple[list[PaymentDay], float]:
    """Посчитать дневные итоги на сервере и вернуть время запроса в мс."""
    from sqlalchemy import text

    query = text("""
        SELECT
            (paid_at AT TIME ZONE 'UTC')::date AS day,
            COUNT(*) AS attempts,
            COUNT(*) FILTER (WHERE status = 'success') AS successful,
            CAST(
                COALESCE(SUM(amount) FILTER (WHERE status = 'success'), 0) * 100
                AS bigint
            ) AS revenue_kopecks
        FROM prime.payments
        WHERE paid_at >= :start_at AND paid_at < :end_at
        GROUP BY 1
        ORDER BY 1
    """)
    params = {
        "start_at": datetime.combine(first_day, time.min, tzinfo=UTC),
        "end_at": datetime.combine(end_day, time.min, tzinfo=UTC),
    }

    # Замеряем выполнение SQL и получение всех строк, нули добавляем позже
    start = perf_counter()
    rows = conn.execute(query, params).all()
    elapsed_ms = (perf_counter() - start) * 1000

    payments = fill_missing_days(
        [PaymentDay(*row) for row in rows], first_day, end_day
    )
    return payments, elapsed_ms

def open_clickhouse():
    # Импортируем драйвер при подключении, чтобы он не влиял на замер PostgreSQL
    import os

    import clickhouse_connect
    from dotenv import find_dotenv, load_dotenv

    load_dotenv(find_dotenv(usecwd=True))
    return clickhouse_connect.get_client(
        host=os.environ["CH_HOST"],
        port=int(os.environ["CH_PORT"]),
        username=os.environ["CH_USER"],
        password=os.environ["CH_PASSWORD"],
        database=os.environ["CH_DATABASE"],
        secure=True,
        connect_timeout=8,
        send_receive_timeout=10,
    )


def fetch_clickhouse(
    client, first_day: date, end_day: date
) -> tuple[list[PaymentDay], float]:
    query = """
        SELECT
            toDate(paid_at, 'UTC') AS day,
            count() AS attempts,
            countIf(status = 'success') AS successful,
            toInt64(sumIf(amount, status = 'success') * 100) AS revenue_kopecks
        FROM prime.payments
        WHERE paid_at >= toDateTime64({start_at:String}, 9, 'UTC')
          AND paid_at < toDateTime64({end_at:String}, 9, 'UTC')
        GROUP BY day
        ORDER BY day
    """
    # Даты передаем отдельно от SQL; сервер трактует полночь как UTC
    params = {
        "start_at": first_day.isoformat() + " 00:00:00",
        "end_at": end_day.isoformat() + " 00:00:00",
    }

    start = perf_counter()
    rows = client.query(query, parameters=params).result_rows
    elapsed_ms = (perf_counter() - start) * 1000

    payments = fill_missing_days(
        [PaymentDay(*row) for row in rows], first_day, end_day
    )
    return payments, elapsed_ms
