import sqlite3
from collections import Counter
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from requests import Response

from prime.hw4_payments import PaymentDay, variant_week
from prime.hw4_report import format_report


def main():
    first_day, _, currency = variant_week(36)
    payments = [
        PaymentDay(first_day + timedelta(days=i), 10, 8, 10_000 + 100 * i)
        for i in range(7)
    ]
    failed_day = payments[-1].day
    failed_date = failed_day.strftime("%d/%m/%Y")
    once_per_day = Counter(
        row.day.strftime("%d/%m/%Y") for row in payments
    )

    def run_case(cache, failure_status=None):
        calls = Counter()

        def mock_get(url, *, params, timeout):
            requested = params["date_req"]
            calls[requested] += 1
            response = Response()
            response.url = url
            response.status_code = 200
            if requested == failed_date and failure_status is not None:
                response.status_code = failure_status
            rate_date = requested.replace("/", ".")
            response._content = (
                f'<ValCurs Date="{rate_date}"><Valute>'
                f"<CharCode>{currency}</CharCode>"
                "<Nominal>100</Nominal><Value>50,00</Value>"
                "<VunitRate>0,5</VunitRate></Valute></ValCurs>"
            ).encode("ascii")
            return response

        # Подменяем HTTP и ожидание, оставляя настоящий код отчета и SQLite
        with (
            patch("prime.hw4_rates.requests.get", side_effect=mock_get),
            patch("prime.hw4_rates.sleep"),
        ):
            report = format_report(payments, currency, cache)

        with closing(sqlite3.connect(cache)) as db:
            count = db.execute("SELECT COUNT(*) FROM fx_rates").fetchone()[0]

        rows = [
            [cell.strip() for cell in line.split("|")[1:-1]]
            for line in report.splitlines()[2:]
        ]
        for payment, row in zip(payments, rows, strict=True):
            assert row[:4] == [
                payment.day.isoformat(), str(payment.attempts),
                str(payment.successful), str(payment.revenue_kopecks),
            ]
            if payment.day == failed_day and failure_status is not None:
                assert row[5:8] == ["", "", ""]
                assert row[8] == f"Нет курса: HTTP {failure_status}"
            else:
                assert row[7] == f"{payment.revenue_kopecks / 50:.2f}"
                assert row[8] == ""

        return report, calls, count

    with TemporaryDirectory() as directory:
        cache = Path(directory) / "retry.sqlite3"
        _, calls, count = run_case(cache, 503)
        assert calls == once_per_day + Counter({failed_date: 2})
        assert count == 6
        print(f"503 ({failed_day}): 3 запроса за день, 6 курсов, 7 строк выручки")

        recovered, calls, count = run_case(cache)
        assert calls == Counter({failed_date: 1})
        assert count == 7
        print(f"Восстановление: запрос только за {failed_day}, 7 курсов")

        repeated, calls, count = run_case(cache)
        assert not calls and count == 7 and repeated == recovered
        print("Повтор: 0 запросов, 7 курсов, отчёт совпадает")

        _, calls, count = run_case(Path(directory) / "blocked.sqlite3", 403)
        assert calls == once_per_day and count == 6
        print(f"403 ({failed_day}): 1 запрос за день, 6 курсов, 7 строк выручки")


if __name__ == "__main__":
    main()
