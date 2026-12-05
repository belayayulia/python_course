from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, DecimalException
from xml.etree import ElementTree as ET
import logging
from time import sleep
import sqlite3
from contextlib import closing
from pathlib import Path

import requests

CBR_URL = "https://www.cbr.ru/scripts/XML_daily.asp"


@dataclass(frozen=True)
class Rate:
    requested_day: date
    rate_day: date
    currency: str
    rub_per_unit: Decimal


def parse_rate(content: bytes, day: date, currency: str) -> Rate:
    # Парсер получает байты и сам читает кодировку из объявления XML
    root = ET.fromstring(content)
    rate_day = datetime.strptime(root.attrib["Date"], "%d.%m.%Y").date()

    for valute in root.iter("Valute"):
        if valute.findtext("CharCode") != currency:
            continue

        # Value может быть ценой за 10 или 100 единиц, VunitRate — за одну
        unit_rate = valute.findtext("VunitRate")
        if unit_rate:
            rub_per_unit = Decimal(unit_rate.replace(",", "."))
        else:
            value = Decimal(valute.findtext("Value").replace(",", "."))
            nominal = int(valute.findtext("Nominal"))
            rub_per_unit = value / nominal

        return Rate(day, rate_day, currency, rub_per_unit)

    raise ValueError(f"В ответе ЦБ за {day} нет валюты {currency}")


logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3


class RateUnavailable(RuntimeError):
    """ЦБ не вернул пригодный курс на запрошенный день."""


def fetch_rate(day: date, currency: str) -> Rate:
    params = {"date_req": day.strftime("%d/%m/%Y")}

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = requests.get(CBR_URL, params=params, timeout=(3, 10))
            response.raise_for_status()
        except requests.HTTPError as error:
            status = error.response.status_code
            reason = f"HTTP {status}"
            # Перегрузка и ошибки сервера могут пройти, при отказе 403 не повторяем
            retryable = status == 429 or 500 <= status < 600
        except (
            requests.Timeout,
            requests.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
        ) as error:
            reason = type(error).__name__
            retryable = True
        except requests.RequestException as error:
            reason = type(error).__name__
            retryable = False
        else:
            try:
                return parse_rate(response.content, day, currency)
            except (ET.ParseError, KeyError, ValueError, AttributeError, DecimalException):
                reason = "некорректный XML или отсутствует курс"
                retryable = False

        logger.warning(
            "ЦБ: %s %s, попытка %d/%d — %s",
            day, currency, attempt, MAX_ATTEMPTS, reason,
        )
        if not retryable or attempt == MAX_ATTEMPTS:
            raise RateUnavailable(reason)

        # Перед вторым запросом ждём 1 секунду, перед третьим 2
        sleep(2 ** (attempt - 1))

def collect_rates(
    cache_path: Path, days: list[date], currency: str
) -> tuple[dict[date, Rate], dict[date, str]]:
    """Использовать сохранённые курсы и запросить только пропущенные дни."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    rates = {}
    missing = {}

    with closing(sqlite3.connect(cache_path)) as db:
        # Дни с одним курсом ЦБ не сливаются: ключ это день запроса и валюта
        # Курс храним как текст, чтобы восстановить Decimal без перевода во float
        db.execute("""
            CREATE TABLE IF NOT EXISTS fx_rates (
                requested_day TEXT NOT NULL,
                currency TEXT NOT NULL,
                rate_day TEXT NOT NULL,
                rub_per_unit TEXT NOT NULL,
                PRIMARY KEY (requested_day, currency)
            )
        """)

        for day in days:
            key = (day.isoformat(), currency)
            cached = db.execute("""
                SELECT rate_day, rub_per_unit
                FROM fx_rates
                WHERE requested_day = ? AND currency = ?
            """, key).fetchone()

            if cached is not None:
                rate_day, rub_per_unit = cached
                rates[day] = Rate(
                    day, date.fromisoformat(rate_day), currency, Decimal(rub_per_unit)
                )
                continue

            try:
                rate = fetch_rate(day, currency)
            except RateUnavailable as error:
                missing[day] = str(error)
                continue

            # Фиксируем каждый полученный курс отдельно, чтобы пережить сбой позже
            with db:
                db.execute("""
                    INSERT INTO fx_rates
                        (requested_day, currency, rate_day, rub_per_unit)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT (requested_day, currency) DO UPDATE SET
                        rate_day = excluded.rate_day,
                        rub_per_unit = excluded.rub_per_unit
                """, (*key, rate.rate_day.isoformat(), str(rate.rub_per_unit)))

            rates[day] = rate

    return rates, missing
