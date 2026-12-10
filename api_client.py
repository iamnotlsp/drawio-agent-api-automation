import json
import logging
from contextlib import contextmanager
from time import perf_counter

import allure
import requests


logger = logging.getLogger(__name__)

SENSITIVE_KEYWORDS = (
    "authorization",
    "password",
    "token",
    "cookie",
    "secret",
    "api_key",
    "apikey",
    "imagedataurl",
)
MAX_LOG_BODY_LENGTH = 2000


def _mask_sensitive(value):
    if isinstance(value, dict):
        return {
            key: (
                "***"
                if any(keyword in str(key).lower() for keyword in SENSITIVE_KEYWORDS)
                else _mask_sensitive(item)
            )
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [_mask_sensitive(item) for item in value]

    return value


def _truncate(value):
    if len(value) <= MAX_LOG_BODY_LENGTH:
        return value

    return f"{value[:MAX_LOG_BODY_LENGTH]}...<truncated>"


def _format_response_body(response):
    try:
        body = json.dumps(
            _mask_sensitive(response.json()),
            ensure_ascii=False,
            default=str
        )
    except ValueError:
        body = response.text

    return _truncate(body.replace("\r", "\\r").replace("\n", "\\n"))


def _attach_json(name, value):
    allure.attach(
        json.dumps(
            _mask_sensitive(value),
            ensure_ascii=False,
            indent=2,
            default=str
        ),
        name=name,
        attachment_type=allure.attachment_type.JSON
    )


def _iter_sse_events(response, deadline):
    pending = bytearray()
    fields = {}
    data = []

    for chunk in response.iter_content(chunk_size=None):
        if perf_counter() >= deadline:
            raise TimeoutError("等待 SSE 结束事件超时")

        pending.extend(chunk)
        *lines, pending = pending.split(b"\n")
        for raw_line in lines:
            line = raw_line.removesuffix(b"\r").decode("utf-8")
            if not line:
                if data:
                    yield {**fields, "data": json.loads("\n".join(data))}
                fields.clear()
                data.clear()
                continue

            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "data":
                data.append(value)
            elif field in {"event", "id"}:
                fields[field] = value


class ApiClient:

    def __init__(self, base_url, timeout=5):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

        self.session.headers.update({
            "Accept": "application/json"
        })

    def request(self, method, path, **kwargs):
        with allure.step(
                f"HTTP {method.upper()} {path}"
        ):
            return self._request(method, path, **kwargs)

    def _request(self, method, path, **kwargs):
        timeout = kwargs.pop("timeout", self.timeout)
        url = f"{self.base_url}/{path.lstrip('/')}"

        logger.info(
            "HTTP request method=%s url=%s timeout=%ss",
            method.upper(),
            url,
            timeout
        )
        logger.debug(
            "HTTP request details params=%s json=%s",
            _mask_sensitive(kwargs.get("params")),
            _mask_sensitive(kwargs.get("json"))
        )
        _attach_json(
            f"请求 {method.upper()} {path}",
            {
                "method": method.upper(),
                "url": url,
                "timeoutSeconds": timeout,
                "params": kwargs.get("params"),
                "json": kwargs.get("json")
            }
        )

        started_at = perf_counter()

        try:
            response = self.session.request(
                method=method,
                url=url,
                timeout=timeout,
                **kwargs
            )
        except requests.RequestException as exc:
            elapsed_ms = (perf_counter() - started_at) * 1000
            logger.exception(
                "HTTP request failed method=%s url=%s elapsed_ms=%.2f",
                method.upper(),
                url,
                elapsed_ms
            )
            allure.attach(
                str(exc),
                name=f"请求异常 {method.upper()} {path}",
                attachment_type=allure.attachment_type.TEXT
            )
            raise

        elapsed_ms = (perf_counter() - started_at) * 1000
        if kwargs.get("stream"):
            logger.info(
                "HTTP stream method=%s url=%s status=%s elapsed_ms=%.2f",
                method.upper(), url, response.status_code, elapsed_ms
            )
            return response

        logger.info(
            "HTTP response method=%s url=%s status=%s elapsed_ms=%.2f body=%s",
            method.upper(),
            url,
            response.status_code,
            elapsed_ms,
            _format_response_body(response)
        )
        try:
            response_body = response.json()
        except ValueError:
            response_body = response.text

        _attach_json(
            f"响应 {method.upper()} {path}",
            {
                "statusCode": response.status_code,
                "elapsedMilliseconds": round(elapsed_ms, 2),
                "body": response_body
            }
        )

        return response

    @contextmanager
    def open_sse(self, method, path, *, max_duration=90, **kwargs):
        deadline = perf_counter() + max_duration
        events_read = []
        with self.request(
            method, path, stream=True,
            headers={"Accept": "text/event-stream"},
            timeout=(self.timeout, 20), **kwargs
        ) as response:
            try:
                assert response.status_code == 200, (
                    f"{method} {path}: HTTP {response.status_code} "
                    f"{_format_response_body(response)}"
                )
                assert response.headers.get("Content-Type", "").split(";", 1)[0] == (
                    "text/event-stream"
                ), f"{method} {path} 未返回 SSE: {response.headers.get('Content-Type')}"

                def read_events():
                    for event in _iter_sse_events(response, deadline):
                        events_read.append(event)
                        yield event

                yield read_events()
            finally:
                _attach_json(f"SSE 响应 {method} {path}", {
                    "statusCode": response.status_code,
                    "contentType": response.headers.get("Content-Type"),
                    "events": events_read,
                })

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, json=None, **kwargs):
        return self.request("POST", path, json=json, **kwargs)

    def close(self):
        self.session.close()
