"""허브 시험용 가짜 서버."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlsplit


class FakeGiteaServer:
    """127.0.0.1 임의 포트에서 도는 테스트용 Gitea HTTP 서버(저장소 하나, 읽기 전용)."""

    def __init__(self) -> None:
        self.repo: dict[str, Any] = {"full_name": "o/n", "default_branch": "main", "html_url": ""}
        self.issues: list[dict[str, Any]] = []
        self.pulls: list[dict[str, Any]] = []
        self.runs: list[dict[str, Any]] = []
        self.commits: list[dict[str, Any]] = []
        self.commits_limit_cap: Optional[int] = None  # 서버 API.MAX_RESPONSE_ITEMS처럼 limit을 줄인다
        self.commits_total_header = True
        self.after_commits: Optional[Callable[[], None]] = None  # 커밋 쪽 응답을 보낸 직후 호출
        self.status_queue: list[int] = []
        self.redirect_location = ""
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self._closed = False

        owner = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, status: int, body: Any, total: Optional[int] = None) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                if total is not None:
                    self.send_header("X-Total-Count", str(total))
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _send_page(
                self,
                entries: list[dict[str, Any]],
                query: dict[str, list[str]],
                limit_cap: Optional[int] = None,
                send_total: bool = True,
            ) -> None:
                page = int(query.get("page", ["1"])[0])
                limit = int(query.get("limit", ["50"])[0])
                if limit_cap is not None:
                    limit = min(limit, limit_cap)
                start = (page - 1) * limit
                total = len(entries) if send_total else None
                self._send_json(200, entries[start : start + limit], total=total)

            def do_GET(self) -> None:
                owner.requests.append(("GET", self.path, dict(self.headers.items())))
                if owner.status_queue:
                    status = owner.status_queue.pop(0)
                    if 300 <= status < 400:
                        self.send_response(status)
                        self.send_header("Location", owner.redirect_location)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    if status >= 400:
                        self._send_json(status, {"message": f"forced status {status}"})
                        return

                url = urlsplit(self.path)
                query = parse_qs(url.query)
                parts = url.path.strip("/").split("/")
                if parts == ["api", "v1", "user"]:
                    self._send_json(200, {"login": "tester"})
                    return
                if parts[:3] == ["api", "v1", "repos"] and len(parts) >= 5:
                    rest = parts[5:]
                    if not rest:
                        self._send_json(200, owner.repo)
                        return
                    if rest == ["issues"]:
                        self._send_page(owner.issues, query)
                        return
                    if rest == ["pulls"]:
                        self._send_page(owner.pulls, query)
                        return
                    if rest == ["commits"]:
                        entries = owner.commits
                        if "sha" in query:  # 그 커밋에서 시작하는 이력(없으면 기본 브랜치 전체)
                            starts = [i for i, c in enumerate(entries) if c.get("sha") == query["sha"][0]]
                            entries = entries[starts[0] :] if starts else entries
                        self._send_page(entries, query, owner.commits_limit_cap, owner.commits_total_header)
                        if owner.after_commits is not None:
                            owner.after_commits()
                        return
                    if len(rest) == 3 and rest[:2] == ["git", "commits"]:
                        found = [c for c in owner.commits if c.get("sha") == rest[2]]
                        if found:
                            self._send_json(200, found[0])
                            return
                    if rest == ["actions", "runs"]:
                        limit = int(query.get("limit", ["50"])[0])
                        total = len(owner.runs)
                        body = {"total_count": total, "workflow_runs": owner.runs[:limit]}
                        self._send_json(200, body, total=total)
                        return
                self._send_json(404, {"message": "not found"})

        self._server = HTTPServer(("127.0.0.1", 0), _Handler)
        self._port = int(self._server.server_address[1])
        self.repo["html_url"] = f"{self.base_url}/o/n"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._server.shutdown()
        self._thread.join(timeout=5.0)
        self._server.server_close()
