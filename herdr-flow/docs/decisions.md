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
- **호스트 설치.** 플러그인으로 설치할 수 없는 agy와 다중 Claude 계정은 `hflow install-hosts`로 등록한다. 기본은 dry-run이고 `--apply`가 있어야 바꾼다. 옛 herdr-crew 링크·훅도 이 명령이 찾아 해제하되 원본 폴더는 지우지 않는다.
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
