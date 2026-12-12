---
description: Outline 문서를 읽고 쓰고 작업 버전에 고정한다
argument-hint: "list|get|init|new|put|freeze|stamp [옵션]"
---

아래 명령을 실행하고 결과를 간결히 보고한다. `.ledger/ledger.yml`에 `docs: outline`과 `outline.collection`이 있어야 한다.

Bash 도구로 실행한다(PowerShell 도구 아님).

```bash
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" doc $ARGUMENTS
```

- `list`: 컬렉션 문서 목록(`urlId`, `revision`, 위치, 제목).
- `get <urlId> [--out FILE]`: 본문과 `revision`, `sha256`을 출력한다. 고치기 전에 반드시 먼저 읽는다.
- `init`: 상위 문서 5개(기획 `plan`·설계 `design`·운영 `ops`·지식 `knowledge`·기준 `standard`)를 표지로 확인하고 없는 것만 만든다. 몇 번 실행해도 같다.
- `new <제목> --under <plan|design|ops|knowledge|standard> [--kind 틀] [--from FILE]`: 상위 문서 아래에 새 문서를 만든다. `--under`는 필수다. 틀은 `prd`, `structure`, `glossary`, `data`, `function`, `contract`, `screen`, `logging`, `notify`, `security`, `scope`, `maintenance`, `deploy`, `decision`, `fact`, `pitfall`, `checklist`이며 각 틀은 권장 상위 문서가 있지만 강제하지 않는다(결정·사실·함정은 `knowledge`, 설계 틀은 `design`).
- `put <urlId> --from FILE --revision R --expect-sha SHA [--work 코드]`: 본문 전체를 바꾼다. `--revision`과 `--expect-sha`는 둘 다 `get`에서 읽은 값이다. 그사이 문서가 바뀌었으면 종료 코드 3으로 멈춘다(덮어쓰지 않는다). `--work`를 주면 Plane에 `[진행]`을 남긴다.
- `freeze <urlId> --work 코드 --expect-sha SHA [--verify-delay 초]`: 읽은 본문 그대로인지 확인하고 Plane에 `[문서] <urlId>@<revision> id=… sha256=…`을 남긴다. 같은 기록이 있으면 다시 쓰지 않는다.
- `stamp <urlId> --commit 해시 --work 코드`: 기본 브랜치 병합 커밋 해시를 위치 없는 댓글로 남긴다. 본문과 `revision`은 바뀌지 않는다. 같은 커밋·작업 기록이 있으면 다시 쓰지 않는다.

종료 코드: 3은 문서가 그사이 바뀐 충돌, 2는 Outline 서비스 오류, 4는 비밀값 감지다. 충돌이면 우회하지 말고 `get`으로 다시 읽어 사용자에게 알린다. 본문·댓글에는 IP, 접속 주소, 토큰, 계정, 홈 경로를 넣지 않는다.
