# herdr-flow 작업 큐 (데몬 모드)

설계서 v3.0 4장의 큐를 쓰는 방법이다. 대화형 모드(`rules.md`)에서는 쓰지 않는다. 큐는 SQLite(WAL) 파일 하나이고, LLM은 DB를 직접 건드리지 않고 `hflow queue`로만 쓴다. `HFLOW`는 [`hosts.md`](hosts.md)의 호스트별 값이고 아래 `Q`는 `<HFLOW> queue`다.

## 1. 위치와 환경 변수

| 항목 | 값 |
|---|---|
| 큐 폴더 | 대상 저장소의 **원본 폴더** `.herdr-flow/`. `git rev-parse --git-common-dir`로 찾아서 worktree에서도 같은 DB를 본다. 폴더 안 `.gitignore`(`*`)가 있어 저장소를 더럽히지 않는다. `Q path`로 확인한다 |
| `HFLOW_DIR` | 큐 폴더를 직접 지정한다. 컨테이너 모드는 이 폴더만 RW로 마운트한다 |
| `HFLOW_ROOT` | 경로 검사 기준 폴더. 기본은 git 최상위(worktree면 그 worktree) |
| `HERDR_CREW_ROLE=sub` | 메인용 명령을 거부한다(종료 코드 4) |
| `HFLOW_TASK` | 설정돼 있으면 다른 작업 id를 거부한다(종료 코드 4). 데몬이 서브를 띄울 때 넣는다 |
| `HFLOW_WORKER` | 설정돼 있으면 작업의 `worker_id`와 같을 때만 보고를 받는다(리스가 넘어간 낡은 서브 차단) |
| 파라미터 | 설계서 13장 기본값은 `hflow/params.py` 한 곳에 있다. `<큐 폴더>/config.json`이나 `HFLOW_<이름>`(예: `HFLOW_MAX_ATTEMPTS=5`, `HFLOW_BACKOFF=60,300,900`)으로 덮어쓴다. `SUMMARY_MAX`·`REASON_MAX`는 스키마 제약(30·60자) 때문에 낮출 수만 있다 |

경로(`--spec`·`--log`·`--outputs`·`--doc`·`--note`)는 작업 폴더 안이어야 한다(밖이면 `PATH_OUTSIDE`). 저장은 `/` 구분 상대 경로다.

## 2. 상태와 전이

저장 상태 7개: `PENDING` `IN_PROGRESS` `DONE` `FAILED_RETRYABLE` `FAILED_FATAL` `NEEDS_HUMAN` `CANCELLED`. `BLOCKED`는 저장하지 않고 `show`·`snapshot`이 계산한다(차단 사유: 선행 대기 / 선행 실패 / 범위 충돌 / 백오프 중).

| 현재 → 다음 | 주체 | CLI |
|---|---|---|
| `PENDING` → `IN_PROGRESS` | 데몬 | (없음) |
| `PENDING` → `CANCELLED` | 데몬·메인 | `cancel` |
| `IN_PROGRESS` → `DONE` | **데몬만** | (없음) |
| `IN_PROGRESS` → `FAILED_RETRYABLE` | 서브·데몬 | `fail --retryable`, `handoff` |
| `IN_PROGRESS` → `FAILED_FATAL` | 서브·데몬 | `fail` |
| `IN_PROGRESS` → `NEEDS_HUMAN` | 서브·데몬 | `human` |
| `FAILED_RETRYABLE` → `PENDING` / `FAILED_FATAL` | 데몬 | (없음) |
| `FAILED_FATAL` → `PENDING` | 메인 | `requeue` |
| `FAILED_FATAL` → `CANCELLED` / `NEEDS_HUMAN` | 메인 | `cancel` / `human` |
| `NEEDS_HUMAN` → `PENDING` / `CANCELLED` | 메인 | `requeue` / `cancel` |

표에 없는 전이는 종료 코드 3으로 거부한다. 진행 중인 작업은 취소할 수 없다.

## 3. 서브용 명령

```
Q finish  T-042 --summary "인증 미들웨어 예외 처리 수정 완료" --outputs src/a.ts [src/b.ts ...] --log logs/T-042.md
Q fail    T-042 --code TOOL_ERROR --retryable --summary "의존 패키지 설치 실패" --log logs/T-042.md
Q handoff T-042 --note handoff/T-042.md [--summary "..."]
Q human   T-042 --doc decisions/T-042.md --summary "DB 마이그레이션 방식 결정 필요"
Q propose --from T-042 --spec specs/proposed/P.md --scope "src/auth/session.ts" --reason "세션 만료 처리 누락 발견" [--type EDIT --size M --deps T-040 --acceptance "..."]
```

- `finish`는 **종료 보고만** 기록한다. 상태는 `IN_PROGRESS` 그대로이고 `DONE` 판정은 데몬의 병합 관문이 한다. 보고는 한 번만 받는다.
- `fail`이 받는 코드는 `TOOL_ERROR` `SPEC_AMBIGUOUS` `PERMISSION_DENIED` `ACCEPTANCE_FAILED`다. `--retryable`은 `TOOL_ERROR`·`ACCEPTANCE_FAILED`에만 쓴다. `ACCEPTANCE_FAILED`가 연속 2번째면 `--retryable`이어도 치명이 된다.
- `handoff`는 노트 파일이 있어야 하고 `attempt`는 올리지 않는다. `human`은 결정 문서가 있고 비어 있지 않아야 한다. 결정 문서는 서브가 쓰고 **즉시 종료**한다(기다리지 않는다).
- `summary`는 30자 이하, `reason`은 60자 이하다(글자 수). 넘으면 거부하고 자르지 않는다.
- `propose`한 제안은 직접 처리하지 않는다. 제안한 작업이 `IN_PROGRESS`일 때만 받는다.

## 4. 메인용 명령

```
Q add     --type EDIT --spec specs/T-050.md --scope "src/api/**" --size M [--deps T-042,T-043] [--acceptance "pytest tests/api -q"] [--priority 100]
Q accept  P-007 [--edit-spec specs/x.md --scope ... --size ... --deps ...]
Q reject  P-007 --reason "..."
Q requeue T-042 [--spec specs/T-042-v2.md --scope ... --deps ... --decision "A안으로 진행"]
Q cancel  T-042 [--reason "..."]
Q permit  REQ-088 --once --scope "docs/**"
Q deny    REQ-088 --reason "..."
Q snapshot [--decisions 20] [--all] [--json]
Q log     "T-042는 범위를 줄여 재등록" [--task T-042]
Q show    T-042 [--json]
```

- `--scope`는 glob(`*` `?` `[a-z]` `**`)이고 여러 번 쓰거나 JSON 배열 하나로 준다. 상대 경로만 된다(`..`·절대 경로 거부). 끝이 `/`면 `/**`다.
- `requeue`: `FAILED_FATAL`이면 `attempt`를 0으로 되돌린다. `NEEDS_HUMAN`은 `--decision`(사람 결정 요약·경로)이 있어야 한다. 의존성을 바꾸면 순환을 거부한다(`DEP_CYCLE`).
- `permit`은 `--once --scope`가 둘 다 있어야 한다(범위·횟수를 한정한 일회성 허용만). 15분 안에 쓰지 않으면 만료된다. 확신이 없으면 허용하지 말고 `human`으로 사람에게 넘긴다.
- `cancel`은 그 작업 하나만 취소한다. 후속 작업의 연쇄 취소는 데몬이 하고, 그때까지 후속은 `BLOCKED(선행 실패)`다.
- 판단을 내릴 때마다 `log`로 한 줄을 남기고 종료한다(다음 메인 세션의 입력이다).

## 5. 종료 코드

| 코드 | 뜻 |
|---|---|
| 0 | 성공 |
| 2 | 입력 오류·대상 없음(글자 수, 경로, 범위, 순환 의존, 파일 없음 포함) |
| 3 | 현재 상태에서 할 수 없는 일(전이표 위반, 이미 보고함, 재시도 조건) |
| 4 | 이 주체는 할 수 없는 일(서브가 메인 명령, 다른 작업 id, 낡은 `worker_id`) |
| 5 | 저장소 오류(DB·파일 입출력) |

오류 한 줄은 `ERROR [코드] 설명`으로 stderr에 나온다. `--json`을 주면 결과를 JSON으로 stdout에 낸다.

## 6. error_code 10종

| 코드 | 기본 분류 | 누가 기록 |
|---|---|---|
| `TIMEOUT` | 재시도 | 데몬 |
| `CONTEXT_HANDOFF` | 재시도(`handoff_count`+1, `attempt` 그대로) | `handoff` |
| `CONTEXT_KILLED` | 재시도 | 데몬 |
| `TOOL_ERROR` | 재시도 | 서브·데몬 |
| `MERGE_CONFLICT` | 재시도 | 데몬 |
| `ACCEPTANCE_FAILED` | 재시도, 연속 2번째면 치명 | 서브·데몬 |
| `SCOPE_VIOLATION` | 치명(첫 위반만 재시도, 7장) | 데몬 |
| `TASK_TOO_LARGE` | 치명 | 데몬(인계 3회째) |
| `SPEC_AMBIGUOUS` | 치명 | 서브·데몬 |
| `PERMISSION_DENIED` | 치명 | 서브·데몬 |

## 7. 데몬 전용 동작(라이브러리만)

`hflow/queue_daemon.py`의 `DaemonQueue`에만 있고 CLI에는 없다: 리스 획득·연장·만료 회수, `DONE` 판정, 백오프(1/5/15분) 뒤 `PENDING` 복귀, `MAX_ATTEMPTS`(기본 3)·`MAX_HANDOFFS`(기본 2) 처리, 선행 실패 후속 목록, 취소 연쇄, L1 훅의 권한 요청과 일회성 허용 소비. 메인·서브는 이 동작을 부르지 않는다.
