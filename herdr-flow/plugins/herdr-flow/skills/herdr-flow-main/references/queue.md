# herdr-flow 작업 큐 (데몬 모드)

설계서 v3.0 4장의 큐를 쓰는 방법이다. 대화형 모드(`rules.md`)에서는 쓰지 않는다. 큐는 SQLite(WAL) 파일 하나이고, LLM은 DB를 직접 건드리지 않고 `hflow queue`로만 쓴다. `HFLOW`는 [`hosts.md`](hosts.md)의 호스트별 값이고 아래 `Q`는 `<HFLOW> queue`다.

## 1. 위치와 환경 변수

| 항목 | 값 |
|---|---|
| 큐 폴더 | 대상 저장소의 **원본 폴더** `.herdr-flow/`. `git rev-parse --git-common-dir`로 찾아서 worktree에서도 같은 DB를 본다. 폴더 안 `.gitignore`(`*`)가 있어 저장소를 더럽히지 않는다. `Q path`로 확인한다 |
| `HFLOW_DIR` | 큐 폴더를 직접 지정한다. 컨테이너 모드는 이 폴더만 RW로 마운트한다 |
| `HFLOW_ROOT` | 경로 검사 기준 폴더. 기본은 git 최상위(worktree면 그 worktree) |
| `HERDR_CREW_ROLE=sub` | 메인용 명령을 거부한다(종료 코드 4) |
| `HFLOW_TASK` | 설정돼 있으면 서브로 본다(`HERDR_CREW_ROLE`이 없어도 메인용 명령 거부). 다른 작업 id도 거부한다(종료 코드 4). 데몬이 서브를 띄울 때 넣는다 |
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
| `IN_PROGRESS` → `PENDING` | 데몬(세션을 띄우지 못하고 기다릴 때. 시도 횟수를 쓰지 않는다) | (없음) |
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
Q finish  T-042 --summary "인증 미들웨어 예외 처리 수정 완료" --outputs src/a.ts [src/b.ts ...] --log .hflow/logs/T-042.md
Q fail    T-042 --code TOOL_ERROR --retryable --summary "의존 패키지 설치 실패" --log .hflow/logs/T-042.md
Q handoff T-042 --note .hflow/handoff/T-042.md [--summary "..."]
Q human   T-042 --doc .hflow/decisions/T-042.md --summary "DB 마이그레이션 방식 결정 필요"
Q propose --from T-042 --spec specs/proposed/P.md --scope "src/auth/session.ts" --reason "세션 만료 처리 누락 발견" [--type EDIT --size M --deps T-040 --acceptance "..."]
```

- `finish`는 **종료 보고만** 기록한다. 상태는 `IN_PROGRESS` 그대로이고 `DONE` 판정은 데몬의 병합 관문이 한다. 보고는 한 번만 받는다.
- `fail`이 받는 코드는 `TOOL_ERROR` `SPEC_AMBIGUOUS` `PERMISSION_DENIED` `ACCEPTANCE_FAILED`다. `--retryable`은 `TOOL_ERROR`·`ACCEPTANCE_FAILED`에만 쓴다. `ACCEPTANCE_FAILED`가 연속 2번째면 `--retryable`이어도 치명이 된다.
- `handoff`는 노트 파일이 있어야 하고 `attempt`는 올리지 않는다. `human`은 결정 문서가 있고 비어 있지 않아야 한다. 결정 문서는 서브가 쓰고 **즉시 종료**한다(기다리지 않는다).
- `summary`는 30자 이하, `reason`은 60자 이하다(글자 수). 넘으면 거부하고 자르지 않는다.
- `propose`한 제안은 직접 처리하지 않는다. 제안한 작업이 `IN_PROGRESS`일 때만 받는다.
- `propose --spec`은 **자기 작업 폴더에 있는 파일**이어야 한다(`.hflow/spec/proposals/` 권장). 비밀 경로·비밀 값이 든 파일, 256KB 초과는 거부한다. 명세는 `<큐 폴더>/proposals/<P-id>/`로 복사되고, 승인한 작업의 worktree에는 `.hflow/spec/proposals/<P-id>/`로 들어간다.
- `--acceptance`가 거부 목록(`security.md`)에 걸리면 `add`·`propose`·`accept`·`requeue` 모두 `ACCEPTANCE_DENIED`다.

## 4. 메인용 명령

```
Q add     --type EDIT --spec specs/T-050.md --scope "src/api/**" --size M [--deps T-042,T-043] [--acceptance "pytest tests/api -q"] [--priority 100]
Q accept  P-007 [--acceptance "..." | --no-acceptance] [--edit-spec specs/x.md --scope ... --size ... --deps ...]
Q reject  P-007 --reason "..."
Q requeue T-042 [--spec specs/T-042-v2.md --scope ... --deps ... --decision "A안으로 진행"]
Q cancel  T-042 [--cascade] [--reason "..."]
Q lease   T-042 [--worker w1]      # 데몬 없이 손으로 돌릴 때만(8절). 서브에 넣을 환경 변수를 출력한다
Q reclaim T-042 [--force]          # 손으로 돌리다 보고 없이 멈춘 작업 되돌리기(8절)
Q permit  REQ-088 --once [--scope "docs/**"]   # 명령 요청은 --scope를 빼면 요청 원문 그대로
Q deny    REQ-088 --reason "..." [--human]      # --human: 사람이 정해야 함(작업이 NEEDS_HUMAN)
Q snapshot [--decisions 20] [--all] [--json]
Q log     "T-042는 범위를 줄여 재등록" [--task T-042]
Q ack     123                      # 이벤트 123까지 처리했다고 데몬에 알린다(컨텍스트 한도로 일찍 끝나는 메인용, daemon.md 7절)
Q show    T-042 | P-007 | REQ-088 [--json]
```

- `--scope`는 glob(`*` `?` `[a-z]` `**`)이고 여러 번 쓰거나 JSON 배열 하나로 준다. 상대 경로만 된다(`..`·절대 경로 거부). 끝이 `/`면 `/**`다.
- `accept`: 메인은 승인 전에 스냅샷의 `target_scope`·`acceptance`·명세(`spec_file`)를 읽는다. 제안에 `acceptance`가 있으면 `--acceptance`로 다시 적거나 `--no-acceptance`를 줘야 한다(`ACCEPTANCE_UNCONFIRMED`).
- `requeue`: `FAILED_FATAL`이면 `attempt`를 0으로 되돌린다. 마지막 사람 결정 뒤 `MAX_REQUEUES`(3)번까지만 되고, 넘으면 `REQUEUE_LIMIT`이다(`human`으로 넘긴다). `NEEDS_HUMAN`이 될 때 이전 `human_decision`은 비운다(이력은 `events`). 따라서 질문마다 결정을 새로 받아야 한다. `NEEDS_HUMAN`은 `--decision`(사람 결정 요약·경로)이 있어야 한다. 의존성을 바꾸면 순환을 거부한다(`DEP_CYCLE`).
- `permit`은 `--once`가 있어야 하고, 경로 요청은 `--scope`도 있어야 한다(범위·횟수를 한정한 일회성 허용만). 15분 안에 쓰지 않으면 만료된다. 확신이 없으면 허용하지 말고 `human`으로 사람에게 넘긴다. 요청의 `target`(파일은 상대 경로, 작업 폴더 밖 읽기는 절대 경로, 셸은 명령 원문 전체)과 L1 훅의 규칙은 `security.md`다.
- `cancel`은 기본으로 그 작업 하나만 취소하고, 후속은 `PENDING`으로 남아 `BLOCKED(선행 실패)`다. `--cascade`를 주면 후속 `PENDING`을 한 트랜잭션으로 함께 취소하고(각각 이벤트 기록), 취소할 수 없는 후속(진행 중 등)은 건드리지 않고 알려 준다. 서브는 `cancel`을 쓸 수 없다.
- 판단을 내릴 때마다 `log`로 한 줄을 남기고 종료한다(다음 메인 세션의 입력이다).
- `ack <event_id>`는 `main_ack` 이벤트만 남긴다(상태를 바꾸지 않는다). 데몬은 메인이 컨텍스트 한도(60%)에 닿은 뒤 끝났을 때만 이것을 읽어 처리 커서를 부분 전진시킨다. 서브는 쓸 수 없다.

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
| `CONTEXT_KILLED` | 재시도(컨텍스트 90%에서 강제 종료, worktree는 `.kept-N`으로 보존) | 데몬 |
| `TOOL_ERROR` | 재시도 | 서브·데몬 |
| `MERGE_CONFLICT` | 재시도 | 데몬 |
| `ACCEPTANCE_FAILED` | 재시도, 연속 2번째면 치명 | 서브·데몬 |
| `SCOPE_VIOLATION` | 치명(첫 위반만 재시도, 7장) | 데몬 |
| `TASK_TOO_LARGE` | 치명 | 데몬(인계 3회째) |
| `SPEC_AMBIGUOUS` | 치명 | 서브·데몬 |
| `PERMISSION_DENIED` | 치명 | 서브·데몬 |

## 7. 데몬 전용 동작(라이브러리만, 5단계 데몬이 부른다)

(제어 데몬 본체와 메인 호출 절차는 [`daemon.md`](daemon.md).)

`hflow/queue_daemon.py`의 `DaemonQueue`에만 있고 CLI에는 없다: 리스 획득·연장·만료 회수, `DONE` 판정, 백오프(1/5/15분) 뒤 `PENDING` 복귀, `MAX_ATTEMPTS`(기본 3)·`MAX_HANDOFFS`(기본 2) 처리, 선행 실패 후속 목록, 취소 연쇄(`cancel_cascade`, 데몬 루프용), L1 훅의 권한 요청과 일회성 허용 소비, 병합 관문 호출(`merge_gate.MergeGate`). 단 메인이 손으로 돌릴 수 있게 `lease`·`cancel --cascade`·`gate`는 메인 전용 CLI로도 둔다. 메인·서브는 이 동작을 부르지 않는다.

## 8. 손으로 돌리는 흐름(데몬 없이, 메인 전용)

```
Q add --type EDIT --spec specs/T-050.md --scope "src/api/**" --size M --acceptance "pytest tests/api -q"
Q lease T-050 [--worker w1]            # 리스를 잡는다(PENDING → IN_PROGRESS). 실행 가능 상태여야 한다
hflow worktree add T-050               # 작업 worktree를 만들고 서브 환경 변수·명세 경로를 출력한다
   → 서브를 그 worktree에서 띄운다(HFLOW_TASK·HFLOW_WORKER·HFLOW_ROOT·HERDR_CREW_ROLE=sub)
   → 서브가 `Q finish T-050 ...`로 종료 보고
hflow gate T-050                       # 병합 관문: 범위 검사 → 출력 보정 → acceptance → rebase·재검증 → fast-forward → DONE
```

서브가 보고 없이 끝나면 작업이 `IN_PROGRESS`로 남는다. `Q reclaim T-050`은 리스가 만료된 작업을 `TIMEOUT` 실패로 기록하고, 백오프가 끝난 `FAILED_RETRYABLE`을 `PENDING`(횟수를 다 썼으면 `FAILED_FATAL`)으로 옮긴다. 백오프 중이면 시간이 지난 뒤 한 번 더 부른다. 리스가 남아 있으면 거부하므로, 서브가 끝난 것을 확인한 경우에만 `--force`를 준다. 종료 보고가 있는 작업은 `gate`로 처리한다.

`gate`는 종료 보고(`finish`)를 낸 `IN_PROGRESS` 작업만 처리한다. 종료 코드: 0 `DONE` / 3 보고 없음·상태 아님 / 4 서브는 불가 / 6 실패로 기록함(`ERROR_CODE`와 로그 경로 출력) / 7 **보류**(상태 그대로, 원인을 고친 뒤 같은 명령을 다시 실행). `--json`으로 전체 결과를 받는다.

## 9. 병합 관문(설계서 7장)

| 단계 | 하는 일 | 실패하면 |
|---|---|---|
| 1 범위 검사 | 추적하지 않는 `__pycache__` 바이트코드를 지운 뒤(심어 둔 `.pyc`가 검증을 속이지 못하게, acceptance 앞에서도 지운다), `base..HEAD`의 **모든 커밋**이 건드린 경로 + 미커밋·미추적 변경이 `target_scope` 안인가. 이름 바꿈·삭제는 옛 경로·새 경로 모두 | `SCOPE_VIOLATION`(첫 위반은 재시도, 두 번째는 치명) |
| 2 출력 보정 | 서브가 보고한 `outputs`와 실제 diff 비교. 다르면 diff로 고치고 `outputs_corrected` 이벤트 | (실패 없음) |
| 3 검증 | worktree에서 `acceptance` 실행(제한 `ACCEPTANCE_TIMEOUT`, 기본 900초) | `ACCEPTANCE_FAILED`(연속 2번째는 치명) |
| 4 통합 | **병합 잠금**(`<큐 폴더>/merge.lock`) 아래 통합 브랜치 최신으로 rebase → 바뀌었으면 3 재실행 → 범위 재검사 → 저장소 `pre-commit` → 검사한 커밋 해시로 fast-forward | 충돌·계속 움직임은 `MERGE_CONFLICT`(재시도) |
| 5 완료 | `mark_done`(차단 풀린 후속 목록 `unblocked`) → worktree 정리 | |

- 검증 전에 병합할 커밋을 고정한다. 검증 중에 작업 브랜치에 커밋이 생기거나 브랜치가 바뀌면 병합하지 않는다(범위 밖이면 `SCOPE_VIOLATION`, 아니면 `TOOL_ERROR`). 같은 작업의 관문은 하나만 돈다(`GATE_BUSY` 보류). 종료 보고 뒤에는 L1 훅이 서브의 모든 도구 호출을 막는다.
- 1~3은 병렬로 돌 수 있고, 4만 한 번에 하나다. 통합 브랜치가 그새 움직이면 `MERGE_ROUNDS`(3)번까지 rebase부터 다시 한다. rebase가 필요 없었으면(브랜치가 안 움직였으면) 3을 다시 돌리지 않는다.
- `RESEARCH`·`PLAN`: 모든 변경이 `target_scope` 안이면서 `outputs/`(설정 `OUTPUTS_DIR`) 아래여야 하고, acceptance는 건너뛴다. 병합은 같다.
- acceptance 실행기는 주입한다: `MergeGate(queue, runner=fn)`, `fn(command, cwd, timeout) -> AcceptanceResult(returncode, output, timed_out)`. 컨테이너 어댑터는 기본 실행기(`default_runner`)를 감싸 바꿔 끼운다. 기본 실행기는 `HERDR_CREW_ROLE`·`HFLOW_TASK`·`HFLOW_WORKER`를 지우고 `PYTHONDONTWRITEBYTECODE=1`을 넣어 셸로 실행하며 시간이 넘으면 프로세스 트리를 끊는다.
- 실패 상세는 `<큐 폴더>/artifacts/<작업>/gate-<attempt>.log`에 쓰고 `detail_log`에는 `@flow/artifacts/<작업>/gate-<attempt>.log`(**`@flow/`는 큐 폴더 기준**)로 저장한다. 재시도하는 서브에게 이 로그와 `error_code`를 넘긴다.

### 워크트리 안의 미커밋·미추적 변경
- 범위 **안**의 미커밋·미추적 변경: 관문이 한 커밋(`hflow: T-xxx 미커밋 변경 수집`)으로 모아 함께 병합한다. 그 커밋을 만들 때는 저장소 훅을 실행하지 않고, 병합 직전에 저장소의 `pre-commit`을 병합할 변경 전체에 돌린다(임시 worktree에 통합 브랜치를 두고 변경을 스테이지에 올린다). 실패하면 `ACCEPTANCE_FAILED`다. `pre-commit` 밖의 훅은 돌리지 않는다.
- 범위 **밖**의 미커밋·미추적·스테이징·삭제 변경: `SCOPE_VIOLATION`. `assume-unchanged`·`skip-worktree`로 숨겨도 검사 전에 풀어서 찾는다. 범위 밖을 건드렸다 되돌린 커밋도 위반이다(이력이 통합 브랜치로 들어가므로).
- 서브가 보고한 문서(명세·결정 문서·인계 노트·상세 로그)가 **미추적 파일**이면 위반으로 세지 않는다. 큐 폴더로 복사한 뒤 worktree에서 지우고 병합하지 않는다(acceptance가 기대지 못하게). 추적 파일이면 일반 규칙이다.
- `.gitignore`에 걸린 파일은 검사하지 않는다(빌드 산출물·가상환경 등). 병합되지 않으니 통합 브랜치에는 영향이 없다.

### 사용자의 원본 폴더 보호
- 통합 브랜치가 어느 worktree에도 체크아웃돼 있지 않으면 `update-ref`(옛 값 확인)로 포인터만 옮긴다.
- 체크아웃돼 있으면(보통 원본 폴더) 그 폴더에서 `merge --ff-only`만 쓴다. 병합이 건드릴 경로와 겹치는 **미커밋 수정·스테이징·미추적 파일·무시된 기존 파일**(디렉터리와 파일의 충돌 포함)이 있거나, 그 폴더에서 병합·rebase·cherry-pick이 멈춰 있으면 **아무것도 건드리지 않고 보류**(`gate_deferred` 이벤트, 종료 코드 7)한다. 겹치지 않는 사용자 변경은 그대로 남는다.
- `reset --hard`·`clean`·`checkout --force`·`stash`·강제 ref 갱신은 쓰지 않는다(시험이 호출 목록으로 확인).
- 보류 사유: `INTEGRATION_DIRTY` `INTEGRATION_BUSY` `INTEGRATION_REFUSED` `LOCK_BUSY` `GATE_BUSY`. 보류 중인 작업은 `IN_PROGRESS`·`report_kind=FINISH`로 남고 리스 회수(`reclaim_expired`) 대상이 아니다.

## 10. worktree(`hflow worktree`, 메인 전용)

```
hflow worktree add T-050                 # IN_PROGRESS 작업의 worktree. 경로·브랜치·서브 환경 변수·명세 경로 출력
hflow worktree list [--json]             # 작업, 종류(active|kept), 경로, 브랜치, 미커밋 여부, 통합 브랜치보다 앞선 커밋 수
hflow worktree remove T-050 [--force]    # 지우기. 미커밋 변경이 있으면 --force가 있어야 한다
hflow worktree keep T-050 [--reason ...] # 조사용 보존: <작업>.kept-N으로 옮기고 브랜치 이름도 바꾼다
```

- 위치: `<WORKTREE_ROOT>/<작업 id>`, 저장소 **밖**이다(안이면 `WORKTREE_INSIDE_REPO`). 설정이 없으면 저장소 옆 `<저장소 이름>.hflow-wt`. 상대 경로는 저장소의 부모 폴더 기준이다. 브랜치는 `hflow/<작업 id>`이고 통합 브랜치 **현재 끝**에서 갈라진다(로컬 브랜치 기준, fetch하지 않는다).
- 통합 브랜치: `HFLOW_INTEGRATION_BRANCH`(또는 `config.json`), 없으면 `main`, 그것도 없으면 `master`.
- 재시도는 깨끗한 새 worktree다(이전 것은 문서를 보존하고 지운다). `CONTEXT_HANDOFF`는 같은 worktree를 **재사용**한다(`reused`). 이전 시도가 `CONTEXT_KILLED`였으면 지우지 않고 `.kept-N`으로 보존한다. 병합 안 된 커밋이 있는 낡은 브랜치는 지우지 않고 `-kept-N`으로 이름만 바꾼다.
- **작업 문서 폴더 `.hflow/`**: worktree 안에 만들고 안의 `.gitignore`(`*`)로 git에서 숨긴다. 서브는 로그·인계 노트·결정 문서를 여기(`.hflow/logs|handoff|decisions/`)에 쓴다. 명세가 커밋돼 있지 않으면 원본 폴더에서 `.hflow/spec/<명세 경로>`로 복사한다(원래 경로에 두면 서브의 `git add -A`가 커밋해 범위 위반이 된다). `worktree add` 출력의 `명세:`가 실제 경로다.
- **보존**: worktree를 지우거나 옮기기 전(그리고 관문 시작 때)에 `spec_path`·`decision_doc`·`handoff_note`·`detail_log`가 가리키는 파일을 `<큐 폴더>/artifacts/<작업>/files/<원래 상대 경로>`로 복사한다. 작업 폴더 밖을 가리키는 링크는 복사하지 않는다. `queue show`가 보존 폴더(`artifacts_dir`)를 알려 준다. `CONTEXT_HANDOFF`로 재개하는데 worktree가 없으면 보존해 둔 인계 노트를 새 worktree에 되돌려 놓는다.
- 관리 대상은 `WORKTREE_ROOT` 아래 `T-<n>`·`T-<n>.kept-<n>` worktree뿐이다. 그 밖의 worktree는 건드리지 않는다.

## 11. 설정(3단계 추가분)

`config.json` 키 = 환경 변수 `HFLOW_<이름>`.

| 이름 | 기본 | 뜻 |
|---|---|---|
| `INTEGRATION_BRANCH` | (비움 → main, master) | 병합 대상 브랜치 |
| `WORKTREE_ROOT` | (비움 → `<저장소>.hflow-wt`) | worktree 폴더(저장소 밖) |
| `OUTPUTS_DIR` | `outputs` | RESEARCH·PLAN 산출물 폴더(저장소 최상위 기준) |
| `ACCEPTANCE_TIMEOUT` | 900 | acceptance 한 번의 제한(초) |
| `MERGE_LOCK_TIMEOUT` | 600 | 병합 잠금 대기(초). 넘으면 보류 |
| `MERGE_ROUNDS` | 3 | 통합 브랜치가 움직일 때 rebase를 다시 하는 최대 횟수 |
| `GIT_TIMEOUT` | 120 | git 명령 한 번의 제한(초) |
