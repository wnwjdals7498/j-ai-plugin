"""읽기 전용 저장소 서비스의 공통 HTTP 전송."""

from __future__ import annotations

import http.client
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

from ledger.ratelimit import LocalRateLimiter, RateLimiter


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _retry_after_seconds(raw: Optional[str]) -> float:
    try:
        wait = float(int(raw.strip())) if raw is not None else 60.0
    except ValueError:
        wait = 60.0
    return max(0.0, min(wait, 65.0))


class ForgeHTTP:
    def _init_http(
        self,
        base_url: str,
        limiter: Optional[RateLimiter],
        sleep: Callable[[float], None],
        notify: Optional[Callable[[str], None]],
    ) -> None:
        self.calls = 0
        self._base_url = base_url.rstrip("/")
        try:
            parsed = urllib.parse.urlsplit(self._base_url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
                raise ValueError
            parsed.port
        except ValueError:
            raise self._url_error() from None
        self._sleep = sleep
        self._notify = notify if notify is not None else lambda message: print(message, file=sys.stderr)
        self._limiter = limiter if limiter is not None else LocalRateLimiter(per_minute=120, sleep=sleep)
        if parsed.hostname in ("127.0.0.1", "localhost", "::1"):
            self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
        else:
            self._opener = urllib.request.build_opener(_NoRedirect)

    def _url_error(self) -> Exception:
        raise NotImplementedError

    def _status_error(self, status: int) -> Exception:
        raise NotImplementedError

    def _connection_error(self, exc: Exception) -> Exception:
        raise NotImplementedError

    def _request_error(self) -> Exception:
        raise NotImplementedError

    def _json_error(self) -> Exception:
        raise NotImplementedError

    def _get_http(
        self,
        path: str,
        query: Optional[dict[str, str]],
        *,
        prefix: str,
        headers: dict[str, str],
        response_header: str,
        service: str,
    ) -> tuple[Any, Optional[str]]:
        url = f"{self._base_url}{prefix}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        attempt = 0
        rate_limited = 0
        while True:
            self._limiter.acquire()
            self.calls += 1
            try:
                req = urllib.request.Request(url, headers=headers, method="GET")
                with self._opener.open(req, timeout=30.0) as resp:
                    raw = resp.read()
                    header = resp.headers.get(response_header)
                try:
                    return json.loads(raw.decode("utf-8")), header
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raise self._json_error() from None
            except urllib.error.HTTPError as exc:
                status = exc.code
                retry_after = exc.headers.get("Retry-After") if exc.headers is not None else None
                exc.close()
                if status == 429 and rate_limited < 3:
                    rate_limited += 1
                    wait = _retry_after_seconds(retry_after)
                    self._notify(f"{service} 호출 한도에 걸려 {int(wait)}초 기다립니다")
                    self._sleep(wait)
                    continue
                if 500 <= status <= 599 and attempt < 3:
                    self._sleep((1.0, 2.0, 4.0)[attempt])
                    attempt += 1
                    continue
                raise self._status_error(status) from None
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
                if attempt < 3:
                    self._sleep((1.0, 2.0, 4.0)[attempt])
                    attempt += 1
                    continue
                raise self._connection_error(exc) from None
            except ValueError:
                raise self._request_error() from None
