# herdr-flow 설계 결정

설계서 v3.0([`design-v3.0.md`](design-v3.0.md), 사본·내용 변경 없음)과 herdr-crew를 합쳐 `herdr-flow` 플러그인을 만든다. 둘이 다르면 설계서가 우선하고, 아래 "사용자 결정"은 둘보다 우선한다.

## 사용자 결정

1. **이중 모드.** 대화형(기존 herdr-crew 방식: 상주 메인 + idle 서브 재사용)과 데몬(설계서 방식: 비상주 메인 + 1작업 1세션)을 함께 둔다. 모델 선택·슬롯·감시는 두 모드가 공유한다.
2. **컨테이너 격리는 선택 기능.** 기본은 저장소 밖 worktree + L1 훅 + 각 CLI 자체 샌드박스다. 컨테이너(L0)는 켤 때만 쓴다.
3. **이번 범위는 0~4단계.** 골격, herdr-crew 이관, SQLite 큐, 병합 관문, L1 보안 훅. 제어 데몬·컨텍스트 측정·컨테이너 어댑터는 이번에 만들지 않는다.
4. **herdr-crew는 플러그인으로 이전한다.** 옛 링크·훅 해제는 사용자가 따로 지시할 때 한다(`hflow install-hosts --legacy-only --apply`). 원본 폴더는 남긴다.

## 설계안 4절의 충돌별 해소 방향

설계서와 herdr-crew가 부딪히는 9곳을 사용자 결정에 맞춰 정리한다. "이번"은 0~4단계 안에서 하는 일이다.

| # | 항목 | 해소 방향 |
|---|---|---|
| 1 | 메인 세션 수명(비상주 vs 상주) | 이중 모드로 둘 다 지원한다(결정 1). 이번에는 대화형만 동작하고, 데몬 모드는 큐·병합 관문까지 만든 뒤 다음 범위에서 붙인다. |
| 2 | 서브 수명·재사용·병렬 수 | 큐 작업은 1작업 1세션(재사용 없음)이다. 대화형에서만 같은 에이전트·모델·맥락이 이어질 때 idle 서브를 재사용한다. 동시 서브 수는 herdr의 2x2 상한 4를 넘지 않는다. |
| 3 | 감시·검증·병합 주체 | 기계적인 것(diff 범위, 테스트 실행, 병합, 감시)은 코드로 올린다: `hflow watch`(이번), 병합 관문(3~4단계). 메인은 의미 판단·교차 확인·설계 리뷰만 한다. |
| 4 | `S/M/L` 의미 충돌 | 작업 크기 예산은 `size_budget`, 모델 성능 등급은 `perf_tier`로 필드를 나눈다. herdr-crew의 `lookup/edit/impl/review/hard`는 모델 선택용 `task`로 그대로 두고, 큐의 작업 유형(`PLAN/RESEARCH/EDIT/DELETE/VERIFY`)과는 매핑표로 잇는다(`PLAN`·`VERIFY`→`review`, `RESEARCH`→`lookup`, `EDIT`·`DELETE`→`edit`/`impl`, 재시도 2회 실패→`hard`). |
| 5 | 모델 선택·다중 에이전트 | 겹치지 않는다. 설계서가 비워 둔 부분을 herdr-crew의 `pick`·`catalog`·`cooldown`이 채운다. `hflow crew`로 이관했다(1단계). |
| 6 | 한도 축(컨텍스트 vs 구독 사용량) | 서로 다른 축이라 둘 다 둔다. 구독 사용량(95% 차단·쿨다운)은 이관했다. 컨텍스트 60/80/90% 실측은 이번 범위 밖이다(결정 3). |
| 7 | 보안·권한 승인 | `--auto-approve`(정규식으로 키 입력) 방식은 옮기지 않았다. 권한 창은 메인이 판단하고, 자동화는 L1 훅(4단계, fail-closed)과 CLI 허용 규칙으로 한다. 컨테이너가 없어도 기본 경로가 성립해야 하므로(결정 2) L1 훅과 worktree 경계가 기본 방어선이다. |
| 8 | 사람에게 묻는 방식 | 데몬 모드는 비동기 `NEEDS_HUMAN`(결정 문서 작성 후 서브 즉시 종료)을 강제한다. 대화형 모드는 기존대로 `question.md` + `CREW-QUESTION`으로 동기 대기를 허용한다. |
| 9 | 상태 저장·격리·완료 판정 | 모델 카탈로그·계정 설정(`~/.config/herdr-crew/`)과 실행 폴더(`~/.local/state/herdr-crew/`)는 호환을 위해 그대로 둔다. 작업 큐·이벤트·세션은 프로젝트별 SQLite(WAL)로 둔다(2단계). 코드 변경 작업은 worktree + 병합 관문을 거친다(3~4단계). |

## 1단계(herdr-crew 이관)에서 정한 것

- **이름과 호환.** 환경 변수 `HERDR_CREW_ROLE`·`HERDR_CREW_HOME`·`HERDR_CREW_MAIN`, 설정 폴더 `~/.config/herdr-crew/`, 상태 폴더 `~/.local/state/herdr-crew/`는 그대로 쓴다. 옛 세션과 새 세션이 같은 카탈로그·쿨다운·실행 폴더를 공유한다.
- **명령.** `crew.py <명령>`은 `hflow crew <명령>`이다. 하위 명령, 출력, 종료 코드(0/2/3/4/5)는 원본과 같다.
- **모듈.** `models.py`(등급표·사용량·순위·후보 선택·모델 추출)와 `herdr_backend.py`(herdr 실행·슬롯·기동 명령 생성)로 나눴다. 명령 해석은 `crew_cli.py`다.
- **개인 환경 값.** `seed-tiers.json`에서 opencode의 `hosts`(특정 호스트 이름)를 뺐다. 호스트별 값은 `local.json`의 `agents` 항목으로 덮어쓴다. `claude-co`·`claude-per`의 기본 실행 명령·설정 폴더는 `~` 기준 일반값이라 남겼다.
- **감시.** `watch_sub.sh`는 Python `hflow watch`로 바꿨다. 첫 줄 `DONE|QUESTION|LIMIT|PROMPT|GONE`은 같다. `--auto-approve`와 프로젝트 전용 정규식은 옮기지 않았다.
- **훅.** 세션 시작 훅은 플러그인 훅이다. Claude는 `${user_config.python_path}`, Codex는 `HFLOW_PYTHON`(없으면 Windows `py -3`)으로 Python을 찾는다. `python3`을 가정하지 않는다.
- **호스트 설치.** 플러그인으로 설치할 수 없는 agy와 다중 Claude 계정은 `hflow install-hosts`로 등록한다. 기본은 dry-run이고 `--apply`가 있어야 바꾼다. 설치는 옛 herdr-crew를 건드리지 않고, 해제는 `--legacy-only`에서만 한다(원본 폴더는 지우지 않는다). 훅 명령은 실제로 실행해 확인한 뒤에만 기록한다.
- **opencode 설치.** `install-hosts --host opencode`(명시할 때만)는 스킬 링크와 플러그인 파일 하나를 만든다. 세션 시작 훅이 없어 플러그인이 모델 요청의 시스템 문맥에 안내를 넣는다. 설정 JSON과 전역 `AGENTS.md`는 고치지 않는다(전역 `AGENTS.md`를 만들면 OpenCode가 `~/.claude/CLAUDE.md`를 더는 읽지 않고, 정적 파일은 메인·서브를 가를 수 없다). 제거(`--remove`)는 opencode만 있다. L1 훅은 옮기지 않아 데몬 모드 서브 미지원을 유지한다.
- **이중 훅 위험.** 옛 훅과 새 훅이 같은 호스트에 함께 있으면 세션 시작 문구가 두 번 나온다. 옛 것을 해제할 때까지 겹친다.

## 2단계(SQLite 큐)에서 정한 것

사용법은 [`queue.md`](../plugins/herdr-flow/skills/herdr-flow-main/references/queue.md)다. 여기에는 설계서 4장에 없는 것과 모호한 곳을 어떻게 정했는지만 적는다.

**구조**
- `db.py`(위치·연결·스키마) / `queue_ops.Queue`(전이표·검증·파생 상태·서브 보고·메인 판단) / `queue_daemon.DaemonQueue`(데몬 전용) / `queue_cli.py`(CLI) / `scope.py`(glob 판정) / `params.py`(13장 값). CLI는 `Queue`만 쓰므로 데몬 전용 동작이 CLI로 나갈 길이 없다(테스트로 고정).
- 3~5단계가 부르는 진입점은 `DaemonQueue.open(cwd, env)`와 `scope` 모듈의 `uncovered`·`overlaps`·`covers`다.

**스키마(4.2 그대로 + 추가)**
- `tasks.report_kind`(`FINISH|FAIL|HANDOFF|HUMAN`)·`report_at`: 서브의 종료 보고 표시. `finish`는 상태를 안 바꾸므로 데몬이 "보고 도착"을 이 열로 안다. 보고는 작업당 한 번이고, 리스를 새로 잡으면 지운다.
- `proposals`: `type`·`size_budget`·`acceptance`·`depends_on`(JSON, `T-`·`P-` id)·`priority`·`accepted_task`·`decided_at`·`decision_reason`. 설계서 10장이 제안에 "크기·의존성·acceptance"를 담는다고 했는데 스키마에 열이 없어서 더했다. `P-` 의존은 승인 때 만들어진 작업 id로 바꾼다.
- `permission_requests`(`REQ-nnn`)·`permit_tokens`: L1→L2 권한 요청과 일회성 허용. 토큰은 작업·행동 종류·범위·남은 횟수(1)·만료(`PERMIT_TTL`)를 가진다. 경로 행동(`read|write|edit|delete`)은 범위 glob으로, 그 밖(설치·명령 등)은 문자열 완전 일치로 비교한다.
- `meta`: id 순번(`T-`·`P-`·`REQ-`). `events`는 UPDATE·DELETE 트리거로 추가 전용을 DB가 강제한다.
- 시각은 UTC 고정 폭(`2026-12-12T03:04:05.123Z`)이라 문자열 비교가 시간순이다. 설계서 예시의 `+09:00` 표기는 쓰지 않았다.

**전이·보고**
- 표는 12행·13쌍이다(`FAILED_FATAL → CANCELLED / NEEDS_HUMAN`이 한 행). 주체는 `sub|main|daemon`이고, `HERDR_CREW_ROLE=sub`가 아니면 CLI는 `main`으로 본다. 표에 없는 전이는 종료 코드 3, 표에 있는데 주체가 아니면 4다.
- `finish`는 종료 보고만 기록한다. `fail`·`handoff`·`human`은 표가 서브에게 허용한 전이(`IN_PROGRESS → FAILED_*·NEEDS_HUMAN`)를 바로 수행하고 보고 열도 남긴다. 그래서 데몬은 서브 종료 뒤 `report_kind`로 분기한다(`FINISH`면 병합 관문, 그 밖은 이미 전이됨).
- `FAILED_FATAL → NEEDS_HUMAN`(메인)은 별도 명령 없이 `human`을 메인이 쓴다. 결정 문서는 실제 파일이고 비어 있지 않아야 한다(설계서는 "있는지"만 요구).
- `handoff`는 노트 파일이 있어야 한다(설계서에 없는 검사). 다음 세션이 그 노트로 이어가기 때문이다.
- `SCOPE_VIOLATION`은 4.6 표에서 "치명"이고 7장 1번은 "첫 위반은 재시도"라 서로 다르다. 7장을 따라 **첫 위반만 재시도, 반복되면 치명**으로 했다. `ACCEPTANCE_FAILED`는 재시도이되 **연속 2번째면 치명**(`REPEAT_FATAL`, 마지막 `requeue` 이후 같은 코드의 연속 횟수로 센다).
- 서브가 `fail`로 보고할 수 있는 코드는 `TOOL_ERROR|SPEC_AMBIGUOUS|PERMISSION_DENIED|ACCEPTANCE_FAILED`뿐이다. 나머지 6종은 데몬만 기록한다. `--retryable`은 재시도 분류 코드에만 쓸 수 있다.
- `CONTEXT_HANDOFF` 뒤 재개는 `attempt`를 올리지 않고 백오프도 없다. `handoff_count`가 `MAX_HANDOFFS`(2)보다 크면(3번째 인계) `settle_retryable`이 `FAILED_FATAL`(`TASK_TOO_LARGE`)로 바꾼다. 인계에는 `MAX_ATTEMPTS`를 적용하지 않는다.
- 백오프는 실패를 기록할 때 `next_attempt_at = 지금 + BACKOFF[attempt-1]`로 정한다(3회째 이상은 마지막 값). `FAILED_RETRYABLE → PENDING`은 데몬이 `settle_retryable`로 한다. `attempt >= max_attempts`면 `FAILED_FATAL`로 바꾼다.
- `requeue`: `FAILED_FATAL`은 `attempt`·`handoff_count`를 0으로, `NEEDS_HUMAN`은 `attempt`를 유지한다. `NEEDS_HUMAN`은 `human_decision`이 있어야 한다(`--decision`). 의존성을 바꾸면 순환을 거부한다. `add`는 새 작업이라 순환이 생길 수 없다.
- `cancel --cascade`는 CLI에 두지 않았다. 지시문이 "취소 연쇄는 데몬 전용"이라 해서, CLI `cancel`은 한 건만 취소하고 데몬이 `cancel_cascade`·`cascade_cancelled`로 후속 `PENDING`을 취소한다. 진행 중 작업의 취소 전이는 표에 없어 거부한다.
- 파생 상태: 선행이 `FAILED_FATAL·NEEDS_HUMAN·CANCELLED`이거나, 선행이 `PENDING`인데 그 위에 실패가 있으면 "선행 실패". 선행이 `FAILED_RETRYABLE`이면 재시도 중이라 "선행 대기"다. 범위 충돌은 `IN_PROGRESS` 작업과만 비교한다.
- `DEPENDENCY_FAILED` 이벤트는 작업이 `FAILED_FATAL`·`NEEDS_HUMAN`이 되는 전이 안에서 자동으로 남긴다(후속 미완료 작업 목록 포함). `PROPOSALS_PENDING`은 열린 제안이 `PROPOSAL_BATCH` 이상일 때 제안마다, `PERMISSION_ESCALATED`는 권한 요청마다 남긴다. `QUEUE_DRAINED`는 `is_drained()`로 계산한다(실행 가능·진행 중·재시도 대기·백오프 대기가 없고 작업이 있을 때).
- 리스 연장은 events에 남기지 않는다(활동마다 부르므로). 획득·회수·전이는 남긴다.

**동시성**: 모든 쓰기는 `BEGIN IMMEDIATE` 트랜잭션 안에서 상태를 다시 읽고 `UPDATE ... WHERE status = <읽은 값>`으로 바꾼다. 리스 획득은 같은 트랜잭션에서 실행 가능 여부(선행·범위 충돌·백오프)를 다시 계산하므로, 같은 작업과 겹치는 범위의 작업이 동시에 잡히지 않는다.

**저장 위치·환경 변수**: `HFLOW_DIR` > 원본 저장소 `.herdr-flow/` > 현재 폴더 `.herdr-flow/`. 분리된 git 폴더·맨 저장소는 git 폴더 안 `herdr-flow/`. `HFLOW_ROOT`(경로 검사 기준), `HFLOW_TASK`(다른 작업 id 거부), `HFLOW_WORKER`(낡은 작업자 거부)는 데몬이 서브를 띄울 때 넣는다. 결정 문서·인계 노트·명세는 서브의 worktree 안에 있고 DB에는 `/` 구분 상대 경로만 저장되므로, worktree를 지우기 전에 데몬이 보존해야 한다(5단계).

**파라미터**: 13장 15개 + `REASON_MAX`(60)·`DECISION_MAX`(200)·`PERMIT_TTL`(900초)·`BUSY_TIMEOUT`(30초)·`REPEAT_FATAL`(2). `SUMMARY_MAX`·`REASON_MAX`는 스키마 CHECK(30·60)와 맞춰야 해서 낮출 수만 있다.

## 3단계(병합 관문·worktree)에서 정한 것

사용법과 표는 [`queue.md`](../plugins/herdr-flow/skills/herdr-flow-main/references/queue.md) 8~11절이다. 여기에는 선택과 이유만 적는다.

**2단계 결정을 고친 것**
- `cancel --cascade`를 메인 전용 CLI로 추가했다(설계서 4.5). 2단계의 "연쇄 취소는 데몬 전용"은 잘못이었다. 서브는 `cancel` 자체가 거부돼 그대로 못 쓴다. 데몬 루프용 `DaemonQueue.cancel_cascade`는 그대로 둔다. 후속 중 취소할 수 없는 것(진행 중 등)은 건드리지 않고 `skipped`로 알리고, 연쇄는 한 트랜잭션이다.
- `hflow queue lease`를 메인 전용으로 추가했다. 손으로 돌리는 흐름에 리스 획득이 빠져 있었다. 이것만 CLI가 `DaemonQueue`를 연다(`Queue`에는 여전히 없다). 작업자 id 기본값은 `hand-<작업 id>`다.
- `reclaim_expired`는 종료 보고(`report_kind`)를 낸 작업을 회수하지 않는다. 관문이 보류 중일 때 `TIMEOUT`으로 되돌아가면 안 된다.

**worktree**
- 상태는 따로 저장하지 않고 `git worktree list`에서 읽는다. 관리 대상은 `<WORKTREE_ROOT>/T-<n>`과 `T-<n>.kept-<n>`뿐이다. 보존은 폴더·브랜치 이름 바꾸기(`.kept-N`·`-kept-N`)로 표현한다.
- 통합 브랜치 이름은 설정값이다. 비었으면 `main`, 그것도 없으면 `master`. 사용자가 지금 어느 브랜치에 있는지로 정하지 않는다(다른 브랜치로 옮겨 가 있어도 엉뚱한 곳에 병합되지 않게).
- worktree 위치 기본값은 저장소 옆 `<저장소>.hflow-wt`다. 저장소 안이면 거부한다. 기준은 로컬 통합 브랜치 끝이고 fetch하지 않는다.
- 재시도는 새 worktree, `CONTEXT_HANDOFF`만 재사용, `CONTEXT_KILLED`는 `.kept-N` 보존이다. 이전 시도 정리는 `force` 제거라 안 모인 미커밋 변경이 사라지지만, 문서는 먼저 큐 폴더로 복사하고 병합 안 된 커밋이 있는 브랜치는 이름만 바꿔 남긴다.
- **`.hflow/` 문서 폴더**: 서브가 `git add -A`로 커밋하면 명세 복사본·로그·결정 문서가 범위 밖 변경이 된다. worktree 안에 `.hflow/`(안의 `.gitignore`가 `*`)를 만들어 git에서 숨기고, 서브는 문서를 여기에 쓴다. 커밋되지 않은 명세는 `.hflow/spec/<명세 경로>`로 복사한다. 서브 스킬이 이 규칙을 안내한다.
- 보존: 지우거나 옮기기 전, 그리고 관문 시작 때 `spec_path`·`decision_doc`·`handoff_note`·`detail_log`를 `<큐 폴더>/artifacts/<작업>/files/<상대 경로>`로 복사한다. DB의 경로 열은 바꾸지 않는다(`queue show`가 보존 폴더를 알려 준다). 작업 폴더 밖을 가리키는 링크는 복사하지 않는다.

**병합 관문**
- 1~3단계(범위·보정·검증)는 잠금 밖, 4단계(rebase·재검증·ff)만 파일 잠금(`merge.lock`) 안이다. 설계서가 rebase 뒤 재검증을 두므로 병렬 검증이 안전하고, "병합은 한 번에 하나"는 4단계가 지킨다. 잠금 방식은 forge-ledger `filelock.py`를 따르되 시간 제한을 더했다(플러그인끼리 import하지 않으려고 복사).
- **범위 검사 대상**: `base..HEAD`의 모든 커밋이 건드린 경로의 합집합 + 미커밋·스테이징·삭제·미추적 변경. `base`는 통합 브랜치와의 merge-base다. 이름 바꿈은 `--no-renames`로 옛·새 경로를 따로 받아 둘 다 검사한다. 합집합으로 보는 이유는 중간에 범위 밖을 건드렸다 되돌려도 그 커밋이 통합 브랜치 이력으로 들어가기 때문이다.
- **미커밋 변경 방침**: 범위 안이면 관문이 한 커밋으로 모아 병합하고(`--no-verify`, 저장소 훅 비활성), 범위 밖이면 `SCOPE_VIOLATION`. 서브가 보고한 문서가 **미추적**이면 위반으로 세지 않고 보존 뒤 worktree에서 지운다(acceptance가 기대지 못하게). `assume-unchanged`·`skip-worktree`는 검사 전에 풀어 숨긴 변경을 드러낸다. 무시 규칙(.gitignore)에 걸린 파일은 검사하지 않는다(알려진 한계).
- **RESEARCH·PLAN**: 설계서의 "`outputs/` 아래 산출물"을 저장소 최상위 `OUTPUTS_DIR`(기본 `outputs`)로 읽었고, `target_scope` 안이라는 조건도 함께 건다. acceptance는 건너뛰고 병합은 한다.
- **원본 폴더 보호**: 통합 브랜치가 어디에도 체크아웃돼 있지 않으면 `update-ref`(옛 값 확인)만, 체크아웃돼 있으면 그 폴더에서 `merge --ff-only`만 쓴다. 병합이 건드릴 경로와 겹치는 미커밋·스테이징·미추적·무시된 기존 파일이 있거나 병합·rebase가 멈춰 있으면 보류한다. 모든 미커밋 변경에서 거부하지 않은 이유는 이 저장소처럼 원본 폴더에 항상 미추적 파일이 있어서다. `reset --hard`·`clean`·`checkout --force`·`stash`·강제 ref 갱신은 쓰지 않고, 시험이 호출한 git 명령 목록으로 확인한다.
- **보류(DEFERRED)**: 작업 탓이 아닌 이유(사용자 변경·잠금·멈춘 병합)로는 작업을 실패시키지 않는다. 상태·`report_kind`는 그대로 두고 `gate_deferred` 이벤트만 남기며, 같은 `gate`를 다시 부르면 이어진다. error_code 10종에 맞는 것이 없고, 실패 처리하면 시도 횟수와 새 worktree 비용을 낭비하기 때문이다. 5단계 데몬은 보류를 주기적으로 다시 시도하고 사용자에게 알려야 한다.
- **통합 중 브랜치가 움직이면** `MERGE_ROUNDS`(3)까지 rebase부터 다시 하고, 넘으면 `MERGE_CONFLICT`(재시도). rebase가 필요 없었으면 재검증하지 않는다. rebase 충돌은 `rebase --abort` 뒤 `MERGE_CONFLICT`.
- **복구**: 병합(ff) 직후 `gate_merged` 이벤트(커밋·`outputs`)를 남기고 `mark_done`을 한다. 그 사이에 죽으면 다음 `gate`가 이 이벤트를 보고 DONE 기록만 이어 간다(`outputs`가 빈 diff로 덮이지 않는다).
- **기록**: 성공은 `mark_done(outputs=실제 diff)`, 실패는 `fail_task`. 실패 상세는 큐 폴더의 `gate-<attempt>.log`이고 `detail_log`에는 `@flow/<큐 폴더 기준 경로>`로 저장한다(작업 폴더 밖이라 `rel_path` 검사를 못 거치므로 데몬 전용 `log_stored`로 넣는다). 재시도하는 서브에게는 이 로그를 넘긴다(5단계가 읽는다).
- **acceptance 실행기**: `runner(command, cwd, timeout) -> AcceptanceResult`를 주입한다. 기본 실행기는 `HERDR_CREW_ROLE`·`HFLOW_TASK`·`HFLOW_WORKER`를 지운 환경에서 셸로 실행하고 시간이 넘으면 프로세스 트리를 끊는다(Windows `taskkill /T`, POSIX 프로세스 그룹). 실행기가 예외를 내면 `TOOL_ERROR`, 시간 초과·0 아닌 종료는 `ACCEPTANCE_FAILED`다. 컨테이너 어댑터(6단계)가 같은 시그니처로 감싼다.
- **CLI 종료 코드**: `hflow gate`는 0 `DONE`, 6 실패 기록, 7 보류. 서브 거부는 4(큐 CLI와 같다).

**알려진 한계·위험**
- 서브가 쓴 `acceptance`나 심볼릭 링크 내용은 검사하지 않는다(링크는 경로만 본다). 실행 격리는 4단계 훅·6단계 컨테이너의 몫이다.
- `.gitignore`로 무시된 파일의 변경은 범위 검사를 받지 않는다. 병합되지 않으므로 통합 브랜치에는 영향이 없지만 acceptance 결과에는 영향을 줄 수 있다.
- 서브가 worktree 밖(예: 저장소의 공통 `.git`)을 건드리는 것은 이 단계가 막지 못한다(4단계 L1 훅 범위).
- 원본 폴더에서 `merge --ff-only`가 사용자의 작업 폴더 파일을 갱신한다. 통합 브랜치를 체크아웃한 폴더라면 피할 수 없고, 겹치는 변경은 보류로 지킨다.

## 4단계(L1 보안 훅)에서 정한 것

사용법과 판정표는 [`security.md`](../plugins/herdr-flow/skills/herdr-flow-main/references/security.md)다. 여기에는 선택과 이유만 적는다.

**적용 범위**
- 판정표는 `HFLOW_TASK`가 있는 세션에만 적용하고, 데몬 메인(`HFLOW_ROLE=daemon-main`)에는 쓰기 위치 제한만 건다. 그 밖의 세션은 훅 명령이 Python을 띄우지 않고 0으로 끝난다.
- 훅을 `hooks.json`(Claude, `matcher: "*"`)과 `codex.json`에 일반 플러그인 훅으로 등록한다. Claude Code의 `onFailure`는 `continue`로 명시한다: `block`은 플러그인 전체에 걸려 bash가 없거나 훅이 못 뜨면 일반 세션의 모든 도구 호출이 막힌다. 작업 세션에서 Python 실행이 실패하면 명령이 `exit 2`로 막고, 훅 자체가 못 뜨는 환경은 배정 전 로드 점검으로 거른다.

**호스트 동작(공식 문서, 2026-12 확인)**
- Claude Code: PreToolUse에서 종료 코드 2만 차단이다. 시간 초과·실행 실패·다른 종료 코드·잘못된 출력은 호출을 막지 않는다(문서: "On most events, when a hook fails or times out, Claude Code still carries out the action"). 그래서 훅 안에서는 어떤 예외도 종료 코드 2로 바꾸고(`BaseException` 포함, import 실패·문법 오류도), 훅이 아예 못 뜨는 경우는 배정 전 점검으로 막는다. 훅 기본 제한은 600초다.
- Claude 훅은 `${user_config.*}`를 쓰지 않는다. 실제 Claude Code 2.1.346에서 `--plugin-dir`로 로드하면 `python_path` 기본값이 적용되지 않아 두 훅이 모두 실행되지 않았고 도구 호출이 그대로 진행됐다. 셸(bash) 형식에서 `HFLOW_PYTHON` → `CLAUDE_PLUGIN_OPTION_PYTHON_PATH` → `python` 순으로 고른다(Windows는 Git Bash 필요). `python3`은 쓰지 않는다.
- Codex: 로컬 명령 훅의 실패·시간 초과 동작이 문서에 없고(클라우드 문서는 오류·시간 초과·잘못된 응답이면 도구가 실행될 수 있다고 적음), 훅 신뢰 승인(`--dangerously-bypass-hook-trust`로 우회)과 "완전한 강제 경계가 아니다"라는 주의, 호스팅 도구 미적용이 있다. **불확실로 보아 배정 불가**다. 이 부분은 문서 요약으로 확인한 것이라(원문 일부만 읽음) 5단계 전에 원문을 한 번 더 보는 편이 안전하다.
- agy: 훅 형식을 공식 문서로 확인하지 못했다. 배정 불가. `pre_tool_use.py agy`가 불리면 막는다(세션 시작 훅 형식과 달리 차단 형식이 불명).

**판정 선택**
- 거부 목록 중 설계서 6장 표의 항목(밖 쓰기, 대량 삭제, 푸시·배포·전송, 비밀 값)과 지시문이 더한 변조 항목(큐·`.git` 직접 접근, 세션 환경 변수 변경, 훅·설정 파일 수정)은 L3(`NEEDS_HUMAN`)다. **메인 전용 `hflow` 호출과 형식이 틀린 입력은 막기만** 한다(CLI가 어차피 거부하는 서브의 실수에 작업을 끝내지 않으려고).
- 읽기: worktree 안·원본 저장소는 허용, 그 밖은 L2, 비밀·큐·`.git`은 거부. 설계서 표의 "worktree 밖 접근 → 거부"를 쓰기에만 엄격히 적용했다. 서브가 파이썬 표준 라이브러리나 시스템 헤더를 읽는 일이 흔해서다(읽기 전용 L0 마운트와 맞춘다).
- 처음 보는 명령·도구, `WebFetch`·`WebSearch`는 L2. 설계서는 "허용 목록 밖 전송 → 거부"인데 허용 목록 설정이 없고 URL 한 건을 메인이 판단하게 두는 편이 쓸모 있어서 올림으로 했다.
- 비밀 값 **내용**: 토큰·개인 키처럼 확실한 것은 거부, JWT·`password=…` 같은 모호한 것은 시험 값일 수 있어 L2.
- 셸 분석은 "명령 위치의 단어"를 본다(`grep curl README`는 명령이 아니다). 해석이 불확실한 문자열(치환·괄호 등)에서는 강한 신호(`git push`·`curl`·환경 변수 대입·`.git/`)만 정규식으로 찾는다. 감싸기(`sudo`·`env`·`xargs`·`find -exec`·`bash -c`·`cmd /c`·`powershell -Command/-EncodedCommand`)는 벗기고 안쪽을 본다. 허용은 안쪽까지 확실할 때만이다.
- 파일 도구의 L2 대상은 worktree 상대 경로(허용 범위는 glob), 셸은 명령 원문 전체(앞뒤 공백만 뺀 완전 일치, 4000자 초과는 올리지 않고 거부)다. 여러 파일을 건드리는 호출(`apply_patch`·`MultiEdit`)은 파일마다 허용을 받는다(`worst`가 `needs`를 합친다). 처음에는 첫 파일만 올려서 한 번의 허용으로 패치 전체가 통과하는 결함이 있었고 시험으로 고쳤다.
- acceptance와 원문이 같은 명령(앞뒤 공백만 무시)은 거부 목록에 걸리지 않으면 허용한다. 설계서 6장 표의 "등록된 acceptance 명령 실행 (L0 안에서)"를 L0 없이 허용하는 것이므로, **L0가 없으면 acceptance는 격리되지 않는다**(`security.md`에 한계로 적음).
- 비밀 패턴은 `forge-ledger/ledger/secrets.py`에서 훅에 필요한 것만 옮겼다(플러그인이 단독 설치되므로 import하지 않는다). IP·이메일·홈 경로 같은 노출 검사용 패턴은 도구 입력 검사에 쓰지 않았다.

**실행**
- L2 대기: `request_permission` 후 `consume_permit`을 1초 간격으로 확인한다. 대기는 `MAIN_PERMISSION_WAIT`와 `훅 제한 시간(600) - 30`의 작은 쪽이다. 시간 초과 요청은 `DaemonQueue.expire_request`(이 단계에서 추가)로 `DENIED`(`decided_by=daemon`)로 닫는다. 스키마의 `status` CHECK에 `EXPIRED`가 없어서 `DENIED`를 썼다.
- L3: 결정 문서를 worktree의 `.hflow/decisions/<작업>-L1[-n].md`에 쓰고(기존 파일은 덮지 않는다, 비밀처럼 보이는 글자는 가림) `human(actor=DAEMON)`으로 전이한다. 기록이 실패해도 호출은 막는다.
- 훅이 DB를 호출마다 새로 연다. 허용 경로는 DB를 열고 닫는 비용만 든다.
- 경로: `realpath`는 실행 중인 OS와 flavor가 같을 때만 쓴다. UNC(`\\서버\공유`)는 `realpath`가 네트워크를 조회해 30초씩 멈추는 것을 시험에서 발견해 파일시스템을 건드리지 않고 어휘로만 판정한다. 끝이 점·공백인 이름, 대체 데이터 스트림(`:`), `\\?\`·`\\.\` 장치 경로, 드라이브 상대 경로, 풀리지 않는 8.3 이름은 해석할 수 없는 경로로 거부한다.
- 프로브: `HFLOW_GUARD_PROBE=1`과 도구 이름 `__hflow_guard_probe__`가 같이 있을 때만 DB 없이 차단 신호를 낸다. 호스트가 아닌 일반 세션 환경에는 이 변수가 없다.

**알려진 한계**
- 위 문서 `security.md`의 "막지 못하는 것" 절 전체. 특히 acceptance·테스트 코드를 통한 임의 실행과 acceptance 비격리.
- Windows에서 Git Bash 스타일 경로(`/c/...`)는 현재 드라이브 기준 절대 경로로 읽어 worktree 밖(쓰기는 거부, 읽기는 L2)이 된다. Claude Code는 Windows에서 백슬래시 경로를 주므로 실사용에는 영향이 적다.
- Bash 문자열의 따옴표 없는 백슬래시는 셸처럼 이스케이프로 읽는다(`C:\x` → `C:x`는 드라이브 상대 경로로 거부).

## 5단계(제어 데몬·데몬 모드 진입점)에서 정한 것

사용법은 [`daemon.md`](../plugins/herdr-flow/skills/herdr-flow-main/references/daemon.md)다. 여기에는 선택과 이유만 적는다.

**구조**
- 데몬은 `Daemon.tick()` 한 바퀴를 `DAEMON_TICK`초마다 돈다(`hflow/daemon.py`). 시계·잠자기·세션 백엔드·모델 선택·훅 점검·병합 관문 실행기를 모두 주입할 수 있어서 시험은 가짜 시계와 가짜 세션으로 전 수명주기를 돌린다(실제 LLM·herdr 없음).
- 저장소당 하나: `<큐 폴더>/daemon.lock`(파일 잠금, 프로세스가 죽으면 OS가 푼다). 상태는 `daemon-state.json`(메인 커서, 세션 참조, 보류 횟수, 배정 대기 사유, 최근 오류).
- 병합 관문은 데몬 `run`에서는 스레드(`GATE_WORKERS`)로 돌려 다른 세션의 리스 관리가 막히지 않게 한다. 스레드마다 자기 `DaemonQueue`를 연다. 시험·`run-once`는 같은 코드를 동기로 돌린다.
- `hflow daemon start`는 분리된 자식 프로세스(`daemon start --foreground`)를 띄운다(Windows `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`, POSIX `start_new_session`). Windows에서 실제로 띄우고 멈추는 시험이 있다.
- **콘솔 창을 만들지 않는다(Windows)**: 프로세스는 `hflow/proc.py`의 `run`·`popen`·`spawn_detached`로만 만든다. 모든 자식은 `CREATE_NO_WINDOW`(+`SW_HIDE`)로 띄운다. 데몬 분리에 `DETACHED_PROCESS`를 쓰지 않는 이유: 이 플래그는 콘솔을 없애고 `CREATE_NO_WINDOW`를 무시하게 만들어, 데몬이 띄우는 콘솔 프로그램(git·claude·taskkill·cmd)마다 보이는 새 창이 생긴다. 데몬이 자기 숨은 콘솔을 갖게 하면 터미널을 닫아도 살아 있고 창도 없다. `tests/test_proc_guard.py`가 소스·시험의 직접 `subprocess` 호출을 막고, `test_proc.py`와 `test_daemon_cli.py`가 분리 프로세스·실제 데몬의 콘솔 상태와 새 창 유무를 창을 띄우지 않고 검사한다. 시험은 Windows 작업 개체로 감싸져 강제 종료돼도 분리 프로세스가 남지 않는다.

**서브 종료 뒤 분기** (2·3단계가 넘긴 규칙)
- 세션이 끝나면 작업을 다시 읽어 `IN_PROGRESS`이고 `report_kind='FINISH'`면 병합 관문, 보고가 없으면 실패를 **데몬이 기록**한다: `IDLE_TIMEOUT`으로 죽였으면 `TIMEOUT`, 사용량 한도면 `TOOL_ERROR`(재시도, 에이전트 쿨다운), 그 밖은 `TOOL_ERROR("보고 없이 종료")`. `FAIL|HANDOFF|HUMAN`은 서브가 이미 전이시켰다.
- 종료 보고를 냈는데 세션이 안 끝나면 `REPORT_GRACE`(30초) 뒤 강제 종료한다(서브 지시문이 "보고 뒤 바로 끝낸다"이므로 정상 경로는 기다리지 않는다).
- 보고(`FINISH`)만 남고 살아 있는 세션이 없는 작업(데몬 재시작 뒤·보류 재시도)은 매 바퀴 관문에 보낸다. 보류는 `GATE_RETRY`초 간격, 연달아 `GATE_DEFER_NOTIFY`번이면 `GATE_STUCK` 이벤트(설계서 7개 신호에 **더한** 신호)로 메인·사용자에게 알린다. 설계서의 신호 목록에 보류가 없지만 사용자 조치가 필요한 상태라 숨기면 작업이 영영 `IN_PROGRESS`로 남는다.
- `NEEDS_HUMAN`으로 끝난 작업은 결정 문서를 큐 폴더로 보존한다(`preserve_artifacts`). 메인 지시문에는 보존본 경로를 준다. worktree는 지우지 않는다(재시작할 때 `worktree add`가 깨끗이 바꾼다).
- 제안을 낸 작업이 끝나면(설계서 10장) 열린 제안이 `PROPOSAL_BATCH` 미만이어도 `PROPOSALS_PENDING`을 데몬이 낸다(큐 쪽은 개수 조건만 낸다).

**멈춤 감지·복구**
- 활동 = 백엔드 핸들의 `activity()` 값이 바뀜(headless는 stdout 줄 수, herdr는 화면 해시). 활동이 있는 바퀴마다 `extend_lease`. **L2 허용을 기다리는 서브(`permission_requests`에 열린 요청이 있는 작업)는 조용해도 활동으로 친다**(훅이 최대 `MAIN_PERMISSION_WAIT`초 동기로 기다린다, 4단계가 넘긴 요구).
- 리스가 만료됐는데 세션이 남아 있으면 죽이고 기록만 정리한다(`reclaim_expired`가 이미 `TIMEOUT`으로 회수).
- 시작할 때 `recover()`: ① 이전 데몬이 남긴 세션 참조로 세션을 끝내고 보고 없는 작업을 **리스가 안 만료됐어도** 즉시 `TIMEOUT`으로 회수한다(설계서는 "만료된 리스 회수"만 적었지만, 세션을 직접 끝냈으니 15분 기다릴 이유가 없다) ② 상태 파일에 없는 작업은 만료된 리스만 회수한다(`reclaim_expired`). ③ 정상 `shutdown`이 끝내 둔 세션은 참조를 남기지 않고(프로세스 id 재사용 위험) 작업 정보만 남겨 바로 회수한다. 종료 보고가 있는 작업은 회수하지 않는다.
- 죽은 데몬이 남긴 세션을 참조(`pid:`·`pane:`)로 끝내는 것은 프로세스 id 재사용 때문에 완전히 안전하지는 않다(headless 자식은 파이프가 끊겨 대개 같이 끝난다).

**메인 호출**
- 신호: `PERMISSION_ESCALATED`, `PROPOSALS_PENDING`, `DEPENDENCY_FAILED`, `HUMAN_DECISION_RECEIVED`, `QUEUE_DRAINED`, 추가한 `DOCUMENT_REGISTERED`(설계서 12장 1단계 "메인을 띄워 검토를 맡긴다")·`GATE_STUCK`, 그리고 `transition` 이벤트 중 `to`가 `NEEDS_HUMAN`·`FAILED_FATAL`인 것. **메인 자신의 전이와 그 부수 이벤트(`DEPENDENCY_FAILED`)는 신호가 아니다**(메인이 `human`으로 넘길 때 메인을 또 부르는 되먹임 방지, 시험이 고정).
- 일반 이벤트는 가장 오래된 처리 대기 신호 시각부터 `EVENT_COALESCE` 동안 모아 **세션 하나**로 보낸다. 메인 한 번이 끝나면(종료 코드 0) 그 묶음의 마지막 이벤트까지 커서를 옮긴다. 실패하면 `EVENT_COALESCE`초 뒤 다시, `MAIN_MAX_RETRY`번 실패하면 `main_failed`를 기록하고 포기한다(메인이 계속 죽을 때 데몬이 같은 호출을 영원히 되풀이하지 않게; 상태는 다음 메인의 스냅샷에 그대로 보인다).
- **L2 권한 요청은 기다리지 않고 따로 부른다**(`perm` 세션, 일반 메인과 동시에 하나 더). 열린 요청이 있고 이미 `MAIN_MAX_RETRY`번 부르지 않은 것만 대상이라 메인이 답하지 않아도 무한 호출하지 않는다(요청은 서브 훅이 시간 초과로 닫는다).
- `QUEUE_DRAINED`는 실행 가능·진행 중·백오프 대기·보류 작업이 없고 처리 대기 신호도 없고 메인이 안 돌 때 낸다. **사람 결정을 기다리는 작업이 남아 있어도** 설계서 정의(실행 가능한 작업도 진행 중인 작업도 없음)대로 낸다 — 최종 보고에 "미해결 항목"으로 적히므로 의도된 동작이다. 같은 상태에서 다시 내지 않고, 그 뒤 `task_added`·`transition`·`requeue`가 있어야 다시 낸다.
- 메인 지시문 = 이벤트 원문 + `snapshot`(상태별 개수·진행·실패·사람 대기·열린 제안·열린 허용 요청) + `decisions.log` 최근 `DECISIONS_TAIL`줄 + 상세 자료 **경로**. 상세 본문은 넣지 않는다(설계서 3.2).
- 메인 세션에는 `HFLOW_ROLE=daemon-main`을 주고 `HERDR_CREW_ROLE`을 해제한다(없으면 큐 CLI가 메인으로 본다). 세션 시작 훅이 이 값을 알아 "상주 메인(위임)" 안내 대신 비상주 메인 안내를 낸다. 데몬 모드 서브는 `HERDR_ENV` 없이도 안내를 받는다(`HFLOW_TASK` + `HERDR_CREW_ROLE=sub`).
- 보고서는 메인이 지시문이 알려 준 경로(`<큐 폴더>/reports/`)에 쓰고 `hflow decide`·`hflow status`가 보여 준다. 메인이 사용자에게 직접 말을 거는 통로는 없다(비상주이므로).

**세션 백엔드** (`hflow/sessions.py`: 인터페이스 하나 + 구현 둘)
- 핸들은 `activity()`·`exited()`·`kill()`·`close()`·`limit_hit()`만 노출한다. `herdr`(1단계 `herdr_backend`의 `allocate_slot`·`launch_agent`를 `crew_cli`에서 꺼내 재사용; `HERDR_ENV=1`이면 기본)와 `headless`(`claude -p --output-format stream-json --verbose`, 자식 프로세스, 프롬프트는 stdin).
- **훅이 반드시 로드되게**: 두 백엔드 모두 `--plugin-dir <플러그인 폴더>`를 준다(`claude --help`로 `--plugin-dir`·`-p`·`--output-format stream-json`·`--verbose`·`--allowedTools` 존재를 로컬 Claude Code 2.1.346에서 확인했다). **`--bare`는 훅을 끄므로 쓰지 않는다.** 이 인자가 실제로 훅·`${user_config.python_path}`를 로드하는지는 실제 Claude Code로 확인해야 한다(미확인 항목).
- 서브에 넣는 환경: `HERDR_CREW_ROLE=sub`, `HFLOW_TASK`, `HFLOW_WORKER`, `HFLOW_ROOT`(= worktree), `HFLOW_DIR`(큐 폴더, 컨테이너 마운트 지점), 계정이 있으면 `CLAUDE_CONFIG_DIR`. 시험은 가짜 서브가 이 환경으로 **실제 `hflow queue` CLI와 실제 L1 훅(`guard.run`)** 을 부르게 해서 환경이 충분한지 확인한다(`HFLOW_WORKER`가 다르면 훅이 막는다).
- 사용량 한도 판정은 headless에서 **실패로 끝난 프로세스의 마지막 출력**만 본다(성공한 세션의 작업 내용에 "rate limit"이 있어도 한도가 아니다). herdr는 호스트 한도 문구가 화면 끝에 있고 60초 넘게 화면이 그대로일 때만(L2 대기 중 제외).
- herdr 패널의 빈 패널 재사용 때 작업 폴더가 다를 수 있어 실행 줄 앞에 `cd`/`Set-Location`을 붙인다. 승인·폴더 신뢰 창에서 멈추면(`BLOCKED`) 자동 승인하지 않고, 패널을 닫지 않은 채 시도 횟수를 쓰지 않고 기다린다(아래 2차 검토 절과 hf-f4 항목).
- `HEADLESS_COMMAND`로 실행 명령을 바꿀 수 있다(JSON 배열 권장). 시험은 가짜 `claude`(`tests/_fake_claude.py`)를 실제 자식 프로세스로 띄워 인자·환경·stdin·출력 활동·강제 종료·한도 판정을 확인한다.
- **메인 세션의 도구 허용**: `--permission-mode dontAsk --allowedTools Read Glob Grep Edit(//<큐 폴더>/reports/**) Edit(//<저장소>/.hflow-input/**) Bash(<hflow 명령> queue:*)`. 훅도 두 폴더 밖의 파일 쓰기를 막는다. 규칙 형식과 거부 동작은 2.1.346에서 임시 HOME·가짜 API로 확인했다. 셸 명령은 권한 규칙만 거르므로 신뢰할 수 없는 입력을 메인이 읽는 구조라면 L0(6단계)가 필요하다.

**모델 선택** (`hflow/dispatch.py`)
- 작업 유형 → 모델 작업 종류: `PLAN·VERIFY → review`, `RESEARCH → lookup`, `EDIT → impl`, `DELETE → edit`, 이미 2번 시도했으면(`attempt >= 2`, `CONTEXT_HANDOFF` 제외) `hard`, 비상주 메인은 `review`. **`size_budget`(컨텍스트 예산 S/M/L)은 읽지 않는다**(별개 필드; 시험이 같은 크기·다른 유형의 선택이 크기와 무관함을 고정한다). 분석 보고서의 "EDIT/DELETE → edit/impl"은 크기로 가르는 해석이 될 수 있어 유형으로만 정했다.
- `crew pick`과 같은 계산(`models.rank → select_candidates`)을 호출 가능한 함수로 감쌌다. STALE(168시간)이면 `STALE_CATALOG=block`(기본)에서 배정을 기다리고 `allow`면 그대로 쓴다. 후보가 없거나 95%·쿨다운이면 작업을 `PENDING`에 두고 기다린다(시도 횟수를 쓰지 않음, `assign_waiting` 이벤트는 사유가 바뀔 때만).
- 배정 불가 호스트: `guard_hosts.unassignable_hosts()` + 에이전트의 호스트가 `SUPPORT`에 없는 것(opencode)을 후보 제외(`avoid`)로 넘긴다. 서브를 띄우기 직전 `guard_hosts.check`(훅을 실제로 실행해 차단 신호 확인 + 설정의 `disableAllHooks`·`allowManagedHooksOnly` + **그 계정의 claude에서 플러그인 훅이 로드되는지**)를 계정별로 `GUARD_CHECK_TTL`초 재사용해서 부르고, 통과하지 못하면 그 에이전트를 빼고 다시 고른다. 모두 실패하면 `GUARD_FAILED`로 기다린다. 결과적으로 **데몬 모드 서브는 claude 계정만** 쓴다(L0 컨테이너 어댑터가 생기면 재결정, 6단계).
- 사용량 한도를 만난 에이전트는 `LIMIT_COOLDOWN`초 쿨다운(`state.json`, `hflow crew cooldown`과 같은 파일)에 넣어 다음 선택에서 다른 계정으로 넘어가게 한다.

**요구 문서 분할** (`hflow/plan_docs.py`, `hflow start`)
- 마크다운을 가장 얕은 제목 단계로 자르고, `PLAN_SECTION_CHARS`를 넘는 구역은 더 깊은 제목으로, 그래도 크면 빈 줄(없으면 글자 수)에서 자른다. 코드 블록 안의 `#`은 제목이 아니다. LLM을 쓰지 않는다.
- 구역마다 `PLAN` 작업 하나와 명세 파일(`<저장소>/.hflow-input/<문서>-<해시>/plan-NN.md`, 안의 `.gitignore`가 `*`)을 만든다. 구역 본문은 명세에 **원문 그대로 넣는다**: 서브의 L1 훅이 큐 폴더(`.herdr-flow`) 읽기를 막으므로 큐 폴더 밖에 둔다. 범위는 `outputs/<문서>-<해시>/plan-NN/**`(구역끼리 겹치지 않고 RESEARCH·PLAN 예외 규칙에 맞는다). `size_budget`은 구역 글자 수(<4000 S, <9000 M, 그 이상 L)로 정한다.

**사용자 진입점**
- `hflow start|decide|status|daemon`은 서브 세션(`HERDR_CREW_ROLE=sub` 또는 `HFLOW_TASK`)에서 종료 코드 4로 거부하고, L1 훅의 메인 전용 `hflow` 거부 목록에도 넣었다(훅 시험이 고정).
- `hflow decide <작업> "<결정>"`은 `receive_human_decision`을 부르기만 한다(상태는 `NEEDS_HUMAN` 그대로). 작업을 되살리는 `requeue`는 메인이 `HUMAN_DECISION_RECEIVED`를 받아 한다(설계서 9장).
- `run-once`는 지금 할 수 있는 일이 없어질 때까지 이 터미널에서 도는 진단·수동 실행이다(`--max-ticks 1`이면 한 바퀴). 백오프만 남은 작업은 기다리지 않는다.

**스스로 정한 그 밖의 것**
- `sessions` 테이블에 데몬이 쓰는 `session_start`·`session_end`와 6단계용 `session_usage`(최고 사용률은 낮아지지 않는다)를 `DaemonQueue`에 더했다. 서브·메인·권한 전용 메인 모두 기록하고(`role`은 main|sub), 모델·에이전트·크기·시도는 `session_started` 이벤트 payload에 둔다.
- `queue_cli.main`에 `clock` 인자를 더했다(시험이 같은 가짜 시계로 서브의 CLI 호출을 돌리려고).
- `herdr_backend.shell_command`가 추가 환경 변수·변수 해제·인자·시작 폴더를 받는다(없으면 기존 줄 그대로).
- 실행 파일 없음처럼 원인을 모르는 기동 실패는 `TOOL_ERROR`로 시도 횟수를 쓴다(3번이면 치명이라 메인이 본다). 원인이 분명하고 사용자가 풀 수 있는 것(빈 패널 없음·승인 창)은 시도를 쓰지 않고 기다린다.
- `graphify`는 이 환경에 없어 `graphify update .`를 실행하지 못했다(2~4단계와 같다).

## 검토(hf-r1) 뒤 고치면서 정한 것

- **셸 자동 허용은 좁은 목록이다**: 등록한 `acceptance` 원문, 플러그인 실제 경로의 서브용 `hflow`, 경로 없는 읽기 전용 명령과 아는 옵션. `git commit`·`cd`·리다이렉션·글롭·치환은 L2다. 커밋하지 않은 변경은 관문이 모은다.
- **`HFLOW_TASK`가 있으면 서브다**(역할 변수가 빠져도 메인 명령을 거부).
- **옛 herdr-crew 해제는 `--legacy-only`에서만** 한다(`--keep-legacy` 제거).
- **관문은 저장소 `pre-commit`을 병합할 변경에 돌린다.** 사용자 폴더에 설치된 훅 스크립트를 쓴다. `commit-msg` 등 다른 훅은 돌리지 않는다. 훅이 환경 문제로 실패해도 병합하지 않는다.
- **로드 점검은 SessionStart 표지로 한다.** 모델을 부르지 않고 확인할 수 있는 신호이고, PreToolUse는 같은 `hooks.json`·같은 방식이다.

## 6단계(컨텍스트 측정·집행, 선택형 컨테이너)에서 정한 것

**컨텍스트 측정** (`hflow/context.py`, `daemon._measure`)
- 사용률 = 마지막 요청의 `input_tokens + cache_creation_input_tokens + cache_read_input_tokens` / 모델 한도. 누적 합이 아니라 마지막 한 턴이다(요청마다 앞선 대화 전체가 다시 들어가므로 그 값이 곧 지금 컨텍스트 크기). 서브에이전트(사이드체인) 턴과 `result`의 누적 `usage`는 세지 않는다. 한도는 설정값이다(`CONTEXT_LIMIT` 기본 200000, 모델별 `CONTEXT_LIMITS`). 모델 이름에서 한도를 추측하지 않는다(1M 모델은 사용자가 적는다).
- 출처: headless는 stream-json `assistant` 줄, herdr의 claude 패널은 transcript JSONL 마지막 줄이다. transcript 경로는 L1 훅이 받는 `transcript_path`를 훅이 세션 폴더에 적어 데몬이 읽는다(데몬이 `~/.claude*`를 뒤져 추측하지 않는다). 그래서 herdr 서브는 첫 도구 호출 뒤부터 측정된다. 메인도 같다(메인에도 훅이 걸려 있다).
- **측정할 수 없는 세션은 집행하지 않고 드러낸다**: 호스트가 claude가 아니면(원리상) 또는 `CONTEXT_FIRST_READ`초 안에 실측값이 없으면 `context_unmeasured` 이벤트를 한 번 남기고, `hflow status`의 세션 줄에 사유가 보인다. 값을 지어내지 않는다(`peak_ctx_pct`는 NULL 그대로).
- 임계값 판정은 **현재 값**으로 하고(압축으로 줄면 다시 내려간다) `peak_ctx_pct`는 낮아지지 않는다. 단계는 세션마다 올라가기만 한다(soft→hard→kill, 한 번에 건너뛸 수 있다).

**80% 인계 지시는 훅 응답으로 넣는다**
- 설계서의 "다음 턴 입력 또는 훅 응답" 중 훅 응답을 골랐다. 공식 문서 확인: PreToolUse 훅 출력 `hookSpecificOutput.additionalContext`는 "도구 결과 옆에" 시스템 알림으로 들어가고 `permissionDecision`과 함께 쓸 수 있다. herdr·headless 모두 같은 claude 훅이라 백엔드별 코드가 없다(`herdr agent prompt`로 다음 턴 입력을 넣는 방식은 쓰지 않았다: 패널이 턴 중일 때 입력이 섞이고, headless는 stdin을 이미 닫았다).
- 데몬이 `notice.json`을 쓰고 훅이 다음 도구 호출부터 최대 3번 붙인다(`NOTICE_REPEAT`). 문서가 "명령조 시스템 문구는 모델이 따르지 않고 사용자에게 보일 수 있다"고 경고해서 안내문은 사실 진술(데몬이 측정한 사용률, 작업 지시문의 인계 규약)로 쓰고, 지시문(`sub_prompt`)에 "`[herdr-flow 컨텍스트 안내]`가 붙으면 이것이 인계 규약이 발동한 상황"이라고 미리 적는다.
- 한계: 도구를 한 번도 안 쓰고 오래 생각하는 세션에는 안내가 닿지 않는다. 백스톱은 90% 강제 종료다.
- 데몬은 보고하지 않은 서브(`IN_PROGRESS`, 같은 `worker`, `report_kind` 없음)에만 지시·강제 종료를 한다. 이미 `finish`·`handoff`를 낸 세션은 90%여도 건드리지 않는다(병합 관문이 곧 처리한다).
- 인계 흐름은 5단계 구현을 그대로 쓴다(`CONTEXT_HANDOFF` → `settle_retryable` → 같은 worktree 재사용 → 지시문의 이어서 하는 작업 절). 6단계에서 더한 것은 앞 세션이 아직 끝나는 중이면 같은 작업의 새 세션을 띄우지 않는 보호(`_assign`)다. 이것이 없으면 인계 직후 같은 worktree에 두 세션이 겹친다.
- 90% 강제 종료: `fail_task(CONTEXT_KILLED)`(분류는 재시도, 시도 횟수를 쓴다) + 즉시 `Worktrees.keep`(`<작업>.kept-N`). 재시도는 새 worktree이고 지시문에 "컨텍스트 90%에서 끊겼다, 작게 읽어라"를 넣는다.

**메인 60%와 `queue ack`**
- 메인은 상한이 하나(`MAIN_LIMIT`)다. 닿으면 훅이 마무리 안내를 붙인다. "일부만 처리"를 데몬이 알 방법이 없어서 메인 전용 `queue ack <event_id>`를 더했다(`main_ack` 이벤트, 상태 불변). 한도에 닿은 뒤 정상 종료한 메인은 ack한 마지막 이벤트까지만 처리한 것으로 보고 나머지는 새 메인에 넘긴다(`main_partial`). 하나도 ack하지 않았으면 묶음의 첫 이벤트까지만 넘어간다(같은 묶음이 무한히 되풀이되지 않게 하는 안전장치). 한도에 닿지 않고 끝난 메인은 5단계처럼 묶음 전체를 소비한다.

**컨테이너(L0)** (`hflow/container.py`)
- **범위: 병합 관문의 `acceptance`만 가둔다.** `merge_gate`의 `runner` 주입점에 `ContainerRunner`를 꽂는다(데몬과 `hflow gate` 둘 다). 기본 꺼짐(`CONTAINER` 비움).
- **서브·메인 세션의 컨테이너화는 만들지 않았다.** 공식 문서(개발 컨테이너·인증)로 확인한 이유: ① 인증 정보를 컨테이너에 넣어야 하는데 개발 컨테이너 문서가 "컨테이너 안에서 접근 가능한 모든 것의 유출을 막지 못한다"고 경고한다 ② 모델 API 통신 때문에 네트워크 기본 차단이 불가능하고 송신 방화벽은 `NET_ADMIN`·iptables로 직접 만들어야 한다 ③ 서브의 `hflow queue`가 쓰는 큐 DB를 마운트해야 해서 역할 검사 우회가 생긴다 ④ Windows에서 worktree `.git` 링크가 호스트 경로다. 그래서 L0 도입으로 codex·agy 정책(배정 불가)을 바꾸지도 않았다.
- 저장소 본체는 마운트하지 않는다(설계서의 "나머지 읽기 전용"보다 엄격). git 읽기를 위해 POSIX에서만 `.git`을 같은 경로에 읽기 전용으로 붙인다.
- 네트워크 허용 목록은 구현하지 않았다. 런타임만으로는 호스트 단위 강제가 안 된다. `none` 또는 사용자가 만든 네트워크 이름만 받는다.
- **엄격 모드가 기본**이다: 켰는데 못 쓰면 비격리로 내려가지 않고 관문을 `SANDBOX_UNAVAILABLE`로 보류한다(`SandboxRefused` → `_defer`). 작업 탓이 아니므로 실패로 세지 않고, 3번 연달아면 `GATE_STUCK`으로 메인·사용자가 안다. 런타임 확인은 `GUARD_CHECK_TTL`초 재사용 뒤 다시 한다. `CONTAINER_STRICT=no`는 호스트 실행을 허용하되 이벤트·`status`로 드러낸다.
- `docker run`의 종료 코드 125(런타임 자신의 실패)는 `ACCEPTANCE_FAILED`가 아니라 보류다(진짜 테스트가 125로 끝나는 경우는 이것으로 보류될 수 있다).
- 이미지는 내려받지 않는다(`--pull never`). 이 PC에는 도커·포드가 없어 실제 컨테이너 시험은 하지 못했다(스모크 시험은 런타임과 `HFLOW_TEST_CONTAINER_IMAGE`가 있으면 돈다).
- 상태 파일(`daemon-state.json`)에 `sandbox`를 남기고 `hflow status`가 `격리:` 줄로 보인다(꺼짐도 "acceptance는 호스트에서 실행된다"로 드러낸다).

**스스로 정한 그 밖의 것**
- `sessions.output_tokens`에는 마지막 요청의 출력 토큰을 적는다(누적이 아니다).
- `graphify`는 이 환경에 없어 `graphify update .`를 실행하지 못했다(2~5단계와 같다).

## 2차 검토(hf-r2)·실사용 시험(hf-s1) 뒤에 정한 것

**메인이 보는 것 = 실행되는 것**
- L2 대상은 원문 전체를 저장한다. 해시 대조 대신 문자열 완전 일치를 그대로 쓴다(저장 길이 4000자 상한이 있어 해시가 필요 없다). `permit`의 `--scope` 200자 제한은 경로 요청과 손으로 적는 범위에만 남는다.
- 서브가 낸 `acceptance`는 메인이 다시 적어야(`--acceptance`) 등록된다. 거부 목록은 두 셸 문법으로 보고, 인터프리터에 코드를 직접 넘기는 명령만 문자열 안의 강한 신호까지 찾는다(항상 찾으면 `tests/hub` 같은 평범한 경로가 걸린다).
- 제안 명세는 제안 시점에 큐 폴더로 복사한다. worktree 보존 목록을 늘리는 방식은 제안한 작업의 정리 시점에 기대서 택하지 않았다. 그래서 `propose`는 자기 작업 폴더의 파일만 받는다(원본 폴더에만 있는 미커밋 파일은 받지 않는다).

**L2 → L3** (설계서 6장 "확신이 없으면 L3")
- 메인은 진행 중인 작업을 직접 `NEEDS_HUMAN`으로 바꾸지 않는다. `deny --human`을 받은 **훅이** L3 절차(결정 문서 + `NEEDS_HUMAN`)를 밟는다. 서브가 살아 있는 동안 결정 문서를 쓰는 주체가 하나로 남는다.
- 메인이 결정하지 않고 정상 종료하면 바로 거부한다. 명령이 권한 규칙에 막혀도 종료 코드가 0이라(hf-s1 D3), 다시 부르는 것보다 서브를 빨리 풀어 주는 쪽을 골랐다.

**데몬**
- 일반 메인의 "처리함"은 종료 코드가 아니라 흔적(큐의 메인 이벤트나 보고서)으로 본다. 흔적 판정은 근사다: 같은 때 권한 메인이나 사람이 남긴 메인 이벤트도 세어진다.
- 메인이 아직 결정할 수 있는 열린 제안이 있으면 `QUEUE_DRAINED`를 내지 않는다. **다시 올리기를 다 쓴 제안(제안당 `MAIN_MAX_RETRY`번, 또는 메인이 계속 실패해 묶음을 넘긴 경우)은 막지 않는다**(hf-r3 중요 1: 그대로 두면 최종 보고 없이 영영 멈춘다). 그 제안은 `QUEUE_DRAINED`의 `proposals_unhandled`와 최종 보고 지시문, `hflow status`의 "처리되지 않은 제안"에 드러나고, 열린 채 남아 사람이 `accept`·`reject`한다.
- **폴더 신뢰·승인 창이 뜬 herdr 패널은 닫지 않고 남긴다**(hf-s2 F1: 5초 만에 닫혀 사람이 누를 수 없었다). 자동 승인은 여전히 하지 않는다. 결정: ① 서브는 리스를 쥔 채(IN_PROGRESS) 기다린다. 리스가 곧 이 세션의 시도 하나라 사람이 누르면 같은 패널·같은 worktree·같은 worker id로 이어 간다(worker id·worktree 경로가 패널의 환경에 이미 들어 있어서 PENDING으로 돌려놓고 다시 잡는 방식은 쓸 수 없다). 패널이 닫히면 `release_lease`로 시도를 되돌리고 새 worktree를 지운 뒤 기존 백오프(60→300→600초)로 다시 시도한다. ② 작업·메인마다 남기는 패널은 하나이고, 남은 패널은 에이전트가 떠 있어 빈 패널로 재배정되지 않으므로 `subs` 탭 4개 상한 안에서 자리를 쥔다(`MAX_WORKERS`에도 센다). ③ 사람이 눌렀는지는 `agent get`의 상태(`idle`)로 보고, 우리 에이전트가 3번 연달아 안 보이면(사람이 "No, exit"를 고른 경우 등) 닫힌 것으로 본다. ④ 데몬이 멈추거나 비정상 종료 뒤 재시작하면 남은 패널을 닫고 리스를 돌려준다(지켜볼 이가 없는 패널을 남기지 않는다. 신뢰 승인은 계정에 기록되므로 한 번 누르면 이후 패널에는 뜨지 않는다). ⑤ 메인이 패널에 남았을 때는 이어 쓰기 직전에 지시문을 최신 스냅샷으로 다시 쓴다.
- 전이 `IN_PROGRESS → PENDING`(데몬 전용)을 설계서 4장의 표에 **더했다**. 빈 패널 없음·승인 창에서 시도 횟수를 쓰지 않기 위해서다. 새로 만든 worktree는 지우고, 인계 재개로 쓰던 worktree는 그대로 둔다.
- 폴더 신뢰: 공식 문서(`permissions`)에 따르면 신뢰는 git 저장소 최상위에 기록되고 worktree는 원본 체크아웃의 것을 쓴다. 그래서 새 worktree에서 창이 뜨는 것은 그 계정이 원본 저장소를 신뢰한 적이 없을 때다. 사용자가 할 일로 안내하고 자동 승인하지 않는다.
- 세션 참조: `pid:<번호>:<시작 시각>`, `pane:<패널>|<에이전트 이름>`. 같은지 확인하지 못하면 죽이지 않는다(남을 수 있는 쪽이 남의 것을 죽이는 것보다 낫다).
- 데몬이 띄운 세션에는 `HERDR_ENV`를 주지 않는다. herdr의 상태 감지는 herdr가 직접 하므로 영향이 없다고 보았다(실제 패널 완주는 미확인).

**설계서와 다른데 아직 만들지 않은 것**
- 11장 "기본 지표"(시간당 완료 수·재시도율·`error_code` 분포·사람 대기 시간·작업당 평균 토큰)의 집계와 출력. 원자료는 `events`·`sessions`에 있다. `status`는 상태별 작업 수만 보인다.
- 5.3·5.4의 크기 예산 집계와 임계값 조정 지표.
- herdr 백엔드로 서브가 끝까지 도는 것의 실제 확인.


## 실제 herdr·Claude Code 시험(hf-s3) 뒤에 정한 것

hf-s3에서 원본 코드로는 herdr 패널 방식이 끝까지 돌지 않았다(서브가 지시문을 못 읽고, 메인이 `hflow queue`를 못 부름). 고친 것과 이유:

- **D1 서브의 큐 폴더 읽기 예외**: herdr 백엔드는 `<큐 폴더>/runs/<세션>/prompt.md`를 읽으라고 서브에게 보내는데 L1 훅이 큐 폴더를 무조건 거부했다. 데몬이 지시문으로 읽으라고 시키는 경로만 **읽기로** 허용한다: 내 세션의 `prompt.md`, 내 작업의 `artifacts/<작업>/files/`, 내 작업 명세가 가리키는 `proposals/` 사본. 지시문 방식(파일 경로 전달)을 바꾸는 대신 훅을 좁혀 연 이유: headless는 지시문을 인자로 넘기지만 herdr 패널에는 긴 지시문을 줄 입력으로 넣기 어렵다. 허용은 실제 경로 비교라 링크·`..`·다른 세션·DB는 막히고, 쓰기·셸 읽기는 그대로 거부한다. 지시문 속 큐 폴더 경로가 전부 훅을 통과하는지 데몬 시험이 자동 검사한다(앞으로 지시문에 경로를 더하면 이 시험이 먼저 깨진다). 큐 폴더 명세(`@flow/...`)는 서브가 열 수 있게 실제 경로로 적는다.
- **D2 메인의 PowerShell 규칙**: 패널의 메인은 PowerShell 도구를 골라 `Bash(...)` 규칙에 걸려 거부됐다. `PowerShell(<hflow> queue *)`를 더했다. 공식 문서는 PowerShell 규칙이 Bash 규칙과 같은 모양이고 연결은 하위 명령마다 허용돼야 한다고 한다. 실제 `claude -p --permission-mode dontAsk`로 `:*`와 `*` 형태를 견줬고 `*`(공백+별표)가 앞의 변수 대입도 거부해 더 좁아서 이쪽을 골랐다(둘 다 `; New-Item`·`| Set-Content`·`&&`·`> 파일` 거부). 읽기 전용 cmdlet(`Get-Date`)을 덧붙인 연결은 문서대로 통과한다(쓰기 효과 없음). 서브는 L1 훅이 `Bash`·`PowerShell` 도구 이름 모두 같은 셸 규칙으로 판정해 불일치가 없다(시험으로 고정).
- **D3 메인 패널 완료 판정**: 메인이 `CREW-DONE`을 빼먹으면 `IDLE_TIMEOUT`(600초)까지 다음 이벤트가 밀렸다. 메인·권한 메인 패널은 `agent_status`를 쓴다. 일찍 죽이지 않도록: 일하는(working·blocked) 모습을 본 뒤에만, idle·done이 `MAIN_DONE_IDLE`(30초) 이어지고 화면이 그대로일 때만, 우리 에이전트 이름이 맞고 상태를 읽을 수 있을 때만. 서브는 적용하지 않았다(서브는 종료 보고와 병합 관문이 있어 표지 없이 끝나면 `TOOL_ERROR`로 기록되고, 일찍 끝내면 작업이 깨진다).
- **D4 사람 결정 재개의 시도 횟수**: `NEEDS_HUMAN`은 모델 실패가 아니라 질문이다. `requeue`가 FAILED_FATAL처럼 `attempt`·`handoff_count`를 0으로 되돌린다. 결정이 없으면 되살릴 수 없어(`HUMAN_DECISION_REQUIRED`) 끝없이 돌지 않는다. 그래도 `hard` 때문에 후보가 없으면 `hflow status`의 배정 대기 줄에 이유(몇 번 시도해 올라갔는지)가 나온다.
- **D5 메인의 기록 의무**: 약한 모델이 "대신 결정하지 않는다"를 "기록하지 않는다"로 읽었다. 지시문이 `queue log`·`ack`를 판단과 무관한 의무로 적고, 시도하지 않은 명령을 못 했다고 쓰지 못하게 한다. ack가 없으면 데몬이 이벤트를 다시 넘기는 기존 보호는 그대로다.
- **링크 경로(실동작에서 확인)**: 이 PC는 `C:\Users`가 `D:\Users`로 가는 링크라 `C:` 표기로 데몬을 띄우면 지시문의 경로(`C:`)와 `Edit(//d/...)` 규칙이 달라 메인의 보고서·명세 쓰기가 거부됐다(hf-s1 D3와 같다). 실제 `claude -p`로 확인: `C:` 표기 파일 쓰기는 `//d/` 규칙에도 `//c/` 규칙에도 맞지 않고 `D:` 표기만 통과한다. 규칙에 두 표기를 모두 넣는 방법은 소용없어서(시도해 확인) 데몬이 시작할 때 저장소 경로를 실제 경로로 풀게 했다. 지시문·권한 규칙·worktree 경로가 모두 같은 표기가 된다.
- **herdr 백엔드 실동작**: 고친 원본 코드로 요구 문서부터 `QUEUE_DRAINED` 최종 보고까지 돌렸다(`hf-f5` 보고서). 메인 하나가 표지를 안 찍은 채 끝났고 `agent_status`로 완료를 알아챘으며, 메인이 PowerShell 도구로 `queue log`·`ack`를 불렀다. 사람 결정 재개(결정 문서 읽기)·시도 횟수 초기화·L2 허용 왕복도 확인했다.

## 에이전트 켜고 끄기(`hflow crew agents`)

- **저장 위치는 별도 파일 `agents.json`**: `local.json`은 사람이 손으로 쓰는 파일이라 명령이 다시 쓰지 않고, `tiers.json`·`catalog.json`은 주간 갱신이 고친다. 끄는 목록만 적어 새 에이전트는 기본이 사용이다.
- **거르는 곳은 선택 단계**(`select_candidates`)다. 순위표·카탈로그에서는 빼지 않아 다시 켜면 `refresh` 없이 바로 뽑히고, `pick`이 빠진 이유(`disabled`)를 보일 수 있다. 꺼 둔 에이전트의 모델 목록 명령(`agy models`)은 `pick`에서 실행하지 않는다.
- **이름을 지정한 `launch`는 막지 않고 경고만** 낸다: "사용자가 방식·모델을 직접 지정하면 그 지정이 이 규칙보다 우선한다"(`rules.md`). 자동 선택(`pick`·`MAIN_FALLBACK`·데몬)에서만 뺀다.
- **깨진 설정은 전부 사용으로 보지 않는다**: 외부 무료 LLM처럼 일부러 끈 에이전트가 파일 오류 때문에 다시 뽑히면 안 된다.
- `crew` 명령은 L1 훅에서 이미 메인 전용이라 데몬 서브는 이 설정을 바꿀 수 없다.

## Codex의 Windows 훅 명령

- **확인한 실행 방식**(rust-v0.177.4 `codex-rs/hooks/src/engine/command_runner.rs`, `core/src/session/mod.rs`, `shell-command/src/shell_detect.rs`): 기본은 PowerShell(`CODEX_POWERSHELL_PATH` > pwsh > powershell) `-NoProfile -Command`이고 Codex가 종료 코드 보존 줄을 덧붙인다. PowerShell이 없거나 로컬 환경이 하나가 아니면 `cmd /c "<명령>"`이다. 훅 프로세스에는 `PLUGIN_ROOT`가 있다.
- **그래서**: `commandWindows`는 두 셸에서 같은 뜻인 `cmd /d /v:on /c "!PLUGIN_ROOT!\hooks\codex_hook.cmd" <스크립트> codex` 한 줄이고, `HFLOW_PYTHON` 분기는 `hooks/codex_hook.cmd`에 둔다. 이전 값은 cmd 문법(`if defined`)이라 PowerShell에서 늘 실패했다.
- **`${PLUGIN_ROOT}`를 명령에 치환해 넣지 않는 이유**: PowerShell 5.1은 공백 없는 인자의 따옴표를 떼고 넘겨서, 경로에 `(`·`&`가 있으면 cmd가 잘라 읽는다. 지연 확장은 cmd가 줄을 해석한 뒤에 경로를 펼친다.
- **시험**: `tests/test_codex_hook_windows.py`가 Codex와 같은 방식으로 실제 셸에서 실행한다. 문자열 포함만 보는 시험은 이 버그를 놓쳤다.

## Codex의 SessionStart 출력

- **확인한 판정 규칙**(rust-v0.177.4 `codex-rs/hooks/src/events/session_start.rs`의 `parse_completed`, `engine/output_parser.rs`의 `looks_like_json`): 종료 코드 0의 stdout이 출력 형식에 맞는 JSON 객체가 아니면서 `{`·`[`로 시작하면 `hook returned invalid session start JSON output`으로 실패하고 문맥에 아무것도 들어가지 않는다.
- **그래서**: codex 호스트만 `hookSpecificOutput.additionalContext` JSON으로 낸다. 안내문의 머리말 `[herdr-flow]`를 바꾸는 방법은 claude·agy·OpenCode의 출력까지 바뀌어 쓰지 않았다.
- **시험**: `tests/codexsupport.py`가 판정 규칙을 흉내 낸다. `[herdr-flow]` 글이 들어 있는지만 보던 시험은 이 버그를 놓쳤다.
- **PreToolUse는 맞다**: codex에는 허용이면 출력 없이 0, 차단이면 종료 코드 2와 stderr 사유만 낸다(`events/pre_tool_use.rs`).

## 서브 권한 창은 메인이 관리 (0.1.3)

- **바뀐 것**: 대화형 모드에서 서브의 권한·폴더 신뢰 창은 메인이 `resume.md` 4절 기준으로 직접 판단한다. 전에는 사용자가 위임한 경우에만 메인이 승인했고 기본은 사용자에게 묻기였다.
- **이유**: 실제 사용에서 저장소 읽기·dry-run 같은 요청까지 사용자에게 넘어가 서브가 오래 멈췄다. 사용자가 승인 관리를 메인에게 맡기라고 정했다.
- **그대로 둔 것**: `git push`·`--force`·대량 삭제·외부 전송·비밀값은 여전히 사용자에게 묻는다. 서브의 질문(`CREW-QUESTION`)도 사용자에게 묻는다. 데몬 모드(`daemon.md`)는 자동 승인하지 않는 규칙을 유지한다. 사용자가 "모두 물어봐"라고 하면 그 말이 우선한다.
- **지시문의 `hflow`**: claude 외 서브(codex·agy·opencode)에는 PATH에 `hflow`가 없어서, 지시문에 `hflow`만 쓰면 agy가 "실행 파일을 확인할 수 없다"며 권한 창으로 멈췄다. 지시문에는 서브 호스트 기준 `python <hflow 폴더>/scripts/hflow.py`를 쓴다고 `rules.md` 6절에 적었다.
