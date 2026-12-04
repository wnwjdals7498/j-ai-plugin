"""GitLab 파이프라인을 공통 실행 정보로 변환한다."""

from __future__ import annotations

import re
from typing import Any, Mapping

from ledger.adapters import RunInfo, to_utc_iso
from ledger.errors import ServiceError

_MR_REF = re.compile(r"refs/merge-requests/([1-9][0-9]*)/(?:head|merge|train)\Z")
_RESULTS = {"success": "success", "failed": "failure", "canceled": "cancelled", "skipped": "skipped"}


def translate_run(row: dict[str, Any], heads: Mapping[tuple[str, str], tuple[int, ...]]) -> RunInfo:
    number = row.get("id")
    status = row.get("status")
    source = row.get("source")
    ref = row.get("ref")
    sha = row.get("sha")
    stamp = row.get("started_at")
    if stamp is None:
        stamp = row.get("created_at")
    if (
        isinstance(number, bool)
        or not isinstance(number, int)
        or not isinstance(status, str)
        or not isinstance(source, str)
        or not isinstance(ref, str)
        or (sha is not None and not isinstance(sha, str))
        or not isinstance(stamp, str)
        or not stamp
        or ("tag" in row and not isinstance(row["tag"], bool))
    ):
        raise ServiceError("파이프라인 응답 형식 오류")
    try:
        started_at = to_utc_iso(stamp)
    except (ValueError, OverflowError):
        raise ServiceError("파이프라인 시각 형식 오류") from None

    sha = sha or ""
    match = _MR_REF.fullmatch(ref)
    pulls: tuple[int, ...] = ()
    if match:
        pulls = (int(match.group(1)),)
    elif ref.startswith("refs/merge-requests/"):
        pass
    elif row.get("tag", False) or ref.startswith("refs/tags/"):
        if not ref.startswith("refs/tags/"):
            ref = "refs/tags/" + ref.removeprefix("refs/heads/")
    else:
        branch = ref.removeprefix("refs/heads/")
        ref = "refs/heads/" + branch
        if sha:
            pulls = heads.get((branch, sha), ())

    conclusion = _RESULTS.get(status, "")
    neutral_status = "completed" if status in _RESULTS else "unknown" if status == "completed" else status
    return RunInfo(number, number, source, neutral_status, conclusion, "", ref, sha, pulls, started_at)
