"""경로별 응답을 제공하는 로컬 GitLab 가짜 서버."""

from __future__ import annotations

import json
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Optional


class FakeGitLab:
    def __init__(self) -> None:
        self.token = secrets.token_hex()
        self.paths: list[str] = []
        self.expected_tokens: dict[str, str] = {}
        self.foreign_requests = 0
        self.accepted_by_project: dict[str, int] = {}
        self.user_requests = 0
        self.issue_pages: list[int] = []
        self.pipeline_pages = 0
        self.scope_requests = 0
        self.detail_requests = 0
        self.ambiguous_push_ids: list[int] = []
        self.mr_requests = 0
        self._matches: list[bool] = []
        self.responses: dict[str, list[tuple[int, Any, dict[str, str]]]] = {}
        self._closed = False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                owner.paths.append(self.path)
                parsed = urllib.parse.urlsplit(self.path)
                if "/projects/" in parsed.path:
                    project = urllib.parse.unquote(parsed.path.split("/projects/", 1)[1].split("/", 1)[0])
                    expected = owner.expected_tokens.get(project)
                    if owner.expected_tokens:
                        if self.headers.get("PRIVATE-TOKEN") == expected:
                            owner.accepted_by_project[project] = owner.accepted_by_project.get(project, 0) + 1
                        else:
                            owner.foreign_requests += 1
                query = urllib.parse.parse_qs(parsed.query)
                if parsed.path.endswith("/user"):
                    owner.user_requests += 1
                if parsed.path.endswith("/pipelines"):
                    if query.get("scope") == ["tags"]:
                        owner.scope_requests += 1
                    else:
                        owner.pipeline_pages += 1
                elif "/pipelines/" in parsed.path:
                    owner.detail_requests += 1
                    owner.ambiguous_push_ids.append(int(parsed.path.rsplit("/", 1)[1]))
                elif parsed.path.endswith("/merge_requests"):
                    owner.mr_requests += 1
                if parsed.path.endswith("/issues"):
                    page = urllib.parse.parse_qs(parsed.query).get("page", [])
                    if page:
                        owner.issue_pages.append(int(page[0]))
                owner._matches.append(self.headers.get("PRIVATE-TOKEN") == owner.token)
                queue = owner.responses.get(self.path, [])
                status, body, headers = queue.pop(0) if queue else (404, {}, {})
                if not queue and status == 404 and parsed.path.endswith("/repository/commits"):
                    status, body = 200, []  # 허브 대조가 부르는 기본 브랜치 커밋 목록. 등록하지 않으면 커밋 없음
                raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    @property
    def auth_matches(self) -> bool:
        return bool(self._matches) and all(self._matches)

    def respond(self, path: str, status: int, body: Any, headers: Optional[dict[str, str]] = None) -> None:
        self.responses.setdefault(path, []).append((status, body, headers or {}))

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._server.shutdown()
            self._thread.join(timeout=5)
            self._server.server_close()
