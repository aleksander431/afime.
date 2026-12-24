import json
import re
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request
from xml.etree import ElementTree

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from . import shikimori
from .media_services import SEARCH_HEADERS, opener
from .models import IntegrationCheck


Status = IntegrationCheck.Status
Service = IntegrationCheck.Service
MAX_REPLY_BYTES = 128 * 1024
TIMEOUT = 3


@dataclass(frozen=True)
class Endpoint:
    service: Service
    address_setting: str
    url: str
    key: str = ""

    @property
    def configuration(self):
        return salted_hmac(
            "afime.integration", f"{self.url}\0{self.key}", algorithm="sha256",
        ).hexdigest()

    def configuration_problem(self):
        if not self.url:
            return f"Укажите {self.address_setting} в .env."
        try:
            address = urlsplit(self.url)
            port = address.port
            if (
                address.scheme in {"http", "https"} and address.hostname and port != 0
                and not address.fragment and (self.service == Service.SHIKIMORI or not address.query)
            ):
                return ""
        except ValueError:
            pass
        return f"Проверьте адрес HTTP(S) в {self.address_setting}."


@dataclass(frozen=True)
class Probe:
    status: Status = Status.CONNECTED
    detail: str = ""
    indexer_count: int | None = None
    indexed_tracker_count: int | None = None
    tracker_counts: dict | None = None


class UnexpectedReply(Exception):
    pass


def endpoints():
    sources = (
        Endpoint(Service.SHIKIMORI, "SHIKIMORI_GRAPHQL_URL", settings.SHIKIMORI_GRAPHQL_URL.strip()),
        Endpoint(Service.JACRED, "JACRED_URL", settings.JACRED_URL.strip(), settings.JACRED_API_KEY),
        Endpoint(Service.TORRSERVER, "TORRSERVER_URL", settings.TORRSERVER_URL.strip()),
    )
    if settings.LITE:
        return tuple(s for s in sources if s.service == Service.TORRSERVER or
                     (settings.LITE_SEARCH and s.service == Service.JACRED))
    return sources


def read_response(endpoint, path, accept):
    headers = {**SEARCH_HEADERS, "Accept": accept}
    if endpoint.key:
        headers["X-Api-Key"] = endpoint.key
    with opener.open(Request(endpoint.url.rstrip("/") + path, headers=headers), timeout=TIMEOUT) as response:
        payload = response.read(MAX_REPLY_BYTES + 1)
    if len(payload) > MAX_REPLY_BYTES:
        raise UnexpectedReply
    return payload


def check_shikimori(_endpoint):
    data, paths = shikimori.query("query IntegrationCheck { animes(limit: 1) { id } }", {})
    rows = data.get("animes")
    if paths or not isinstance(rows, list) or any(
        not isinstance(row, dict) or not shikimori.positive_id(row.get("id")) for row in rows
    ):
        raise UnexpectedReply
    return Probe()


def check_jacred(endpoint):
    access = json.loads(read_response(endpoint, "/api/v1.0/conf", "application/json"))
    if not isinstance(access, dict) or access.get("jacred") is not True or type(access.get("apikey")) is not bool:
        raise UnexpectedReply
    if not access["apikey"]:
        return jacred_access_failure(endpoint)

    indexers = ElementTree.fromstring(read_response(
        endpoint, "/torznab/api?t=indexers&configured=true", "application/xml",
    ))
    if indexers.tag == "error" and indexers.get("code") in {"100", "101"}:
        return jacred_access_failure(endpoint)
    if indexers.tag != "indexers":
        raise UnexpectedReply
    indexer_count = len({
        row.get("id") for row in indexers.findall("indexer")
        if row.get("id") not in (None, "", "all") and row.get("configured") == "true"
    })

    try:
        trackers = json.loads(read_response(endpoint, "/stats/torrents", "application/json"))
        if not isinstance(trackers, list) or not all(
            isinstance(row, dict) and isinstance(row.get("trackerName"), str)
            and type(row.get("alltorrents")) is int for row in trackers
        ):
            raise UnexpectedReply
    except (HTTPException, OSError, ValueError, UnexpectedReply) as error:
        if isinstance(error, HTTPError):
            error.close()
        return Probe(detail="Статистика трекеров недоступна.", indexer_count=indexer_count)
    populated = {row["trackerName"] for row in trackers if row["trackerName"] and row["alltorrents"] > 0}
    return Probe(
        detail="" if populated else "Локальный индекс пуст. Запустите импорт в JacRed.",
        indexer_count=indexer_count,
        indexed_tracker_count=len(populated),
        tracker_counts={row["trackerName"].lower(): row["alltorrents"] for row in trackers if row["trackerName"]},
    )


def check_torrserver(endpoint):
    version = read_response(endpoint, "/echo", "text/plain").strip()
    if not re.fullmatch(rb"MatriX\.\d+[\w.-]*", version, flags=re.IGNORECASE | re.ASCII):
        raise UnexpectedReply
    return Probe()


CHECKS = {
    Service.SHIKIMORI: check_shikimori,
    Service.JACRED: check_jacred,
    Service.TORRSERVER: check_torrserver,
}


def jacred_access_failure(endpoint):
    if not endpoint.key:
        return Probe(Status.NOT_CONFIGURED, "Для JacRed нужен ключ. Укажите JACRED_API_KEY в .env.")
    return Probe(Status.UNAVAILABLE, "JacRed отклонил ключ API. Проверьте JACRED_API_KEY.")


def explain_failure(endpoint, error):
    if isinstance(error, HTTPError):
        code = error.code
        error.close()
        if code in (401, 403) and endpoint.service == Service.JACRED:
            return jacred_access_failure(endpoint)
        if code in (401, 403):
            return Probe(Status.UNAVAILABLE, f"Сервис отклонил доступ (HTTP {code}).")
        if code == 429:
            return Probe(Status.UNAVAILABLE, "Сервис ограничил частоту запросов. Повторите позже.")
        if code == 404:
            return Probe(Status.UNAVAILABLE, "Путь API не найден (HTTP 404).")
        return Probe(Status.UNAVAILABLE, f"Сервис вернул ошибку HTTP {code}.")

    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, TimeoutError):
        detail = "Сервис не ответил вовремя."
    elif isinstance(reason, socket.gaierror):
        detail = "Не удалось разрешить имя сервиса."
    elif isinstance(reason, ssl.SSLError):
        detail = "Не удалось установить TLS-соединение."
    elif isinstance(reason, OSError):
        detail = "Не удалось подключиться к сервису."
    else:
        detail = "API вернул неожиданный ответ."
    return Probe(Status.UNAVAILABLE, detail)


def probe(endpoint):
    if problem := endpoint.configuration_problem():
        return Probe(Status.NOT_CONFIGURED, problem)
    try:
        return CHECKS[endpoint.service](endpoint)
    except shikimori.ShikimoriError as error:
        if error.rate_limited:
            return Probe(Status.UNAVAILABLE, "Shikimori ограничил частоту запросов. Повторите позже.")
        return explain_failure(endpoint, error.__cause__ or error)
    except (HTTPException, OSError, ValueError, ElementTree.ParseError, UnexpectedReply) as error:
        return explain_failure(endpoint, error)


def snapshots():
    stored = IntegrationCheck.objects.in_bulk()
    rows = []
    for endpoint in endpoints():
        row = stored.get(endpoint.service)
        if row is None or row.configuration != endpoint.configuration:
            problem = endpoint.configuration_problem()
            row = IntegrationCheck(
                service=endpoint.service, status=Status.NOT_CONFIGURED if problem else Status.UNCHECKED,
                detail=problem,
            )
        row.events = [
            {**entry, "date": datetime.fromtimestamp(entry["at"], tz=timezone.get_current_timezone()),
             "label": Status(entry["status"]).label}
            for entry in row.history
        ]
        rows.append(row)
    return rows


def check_integrations():
    sources = endpoints()
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        results = list(pool.map(probe, sources))
    with transaction.atomic():
        for endpoint, result in zip(sources, results, strict=True):
            record, _ = IntegrationCheck.objects.select_for_update().get_or_create(service=endpoint.service)
            checked_at = timezone.now()
            if record.configuration != endpoint.configuration:
                record.last_success_at = None
                record.tracker_counts = {}
            if result.status == Status.CONNECTED:
                record.last_success_at = checked_at
            record.configuration = endpoint.configuration
            record.status = result.status
            record.checked_at = checked_at
            record.detail = result.detail
            record.indexer_count = result.indexer_count
            record.indexed_tracker_count = result.indexed_tracker_count
            if result.tracker_counts is not None:
                record.tracker_counts = result.tracker_counts
            record.history = ([{
                "at": int(checked_at.timestamp()), "status": result.status,
                "detail": result.detail, "indexed": result.indexed_tracker_count,
            }] + record.history)[:50]
            record.save()
