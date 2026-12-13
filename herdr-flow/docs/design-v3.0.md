# 장기 작업 처리 프로세스 설계서 (v3.0)

메인 세션의 컨텍스트 소모를 최소화하면서 문서화된 대량의 작업을 안정적으로 장시간 처리하기 위한 **3계층 오케스트레이션 프로세스**입니다.

> ⚠️ **출처 표기 안내**
> 이 문서의 설계 결정 대부분은 외부 출처가 없는 설계 판단입니다. 외부 근거가 있는 항목에는 본문에 `[근거 A]`처럼 표시했고, 원문 위치는 **부록 A**에 정리했습니다. 표시가 없는 항목은 모두 **출처 없는 설계 판단**입니다.

---

## 0. v2.0 → v3.0 변경 요약

| # | 영역 | v2.0 | v3.0 |
| :- | :--- | :--- | :--- |
| 1 | 메인 세션 | 상주 + 60~70%에서 자체 리셋 | **비상주(이벤트 구동)**: 이벤트마다 새로 띄우고 판단이 끝나면 종료. 리셋 로직 삭제 |
| 2 | 컨텍스트 측정 | 주체 불명확 | **데몬이 API 토큰 사용량으로 측정**. LLM이 직접 보고한 값은 쓰지 않음 |
| 3 | 서브 세션 한도 | 작업 완료 시점에만 60% 검사 | 60%(완료 후 종료) / **80%(작업 도중 인계 후 종료)** / 90%(강제 종료)의 3단계 |
| 4 | 작업 크기 | 제한 없음 | 작업을 나눌 때 **크기 예산(S/M/L)**을 함께 지정. 인계를 반복하면 메인 세션이 작업을 재분할 |
| 5 | 보안 | 명령어 화이트리스트가 1차 방어 | **샌드박스가 1차 방어**, 훅 필터가 2차, 메인 판단이 3차. "테스트 실행 = 안전"이라는 전제 폐기 |
| 6 | 인간 승인 | 서브 세션이 대기(동기식) | **비동기식**: 서브 세션은 결정 문서를 쓰고 즉시 종료하며, 결정이 나오면 작업을 재개 |
| 7 | 큐 저장소 | JSON 또는 SQLite | **SQLite(WAL)로 고정**. 모든 쓰기는 큐 CLI를 거쳐 검증 |
| 8 | 상태 코드 | `BLOCKED`를 저장 | `BLOCKED`는 **조회할 때 계산하는 파생 상태**. `CANCELLED` 추가 |
| 9 | 장애 복구 | 타임아웃만 있음 | **리스(lease)**로 버려진 `IN_PROGRESS` 작업을 회수 |
| 10 | 실패 전파 | 규칙 없음 | 선행 작업 실패를 이벤트로 알리고, 취소는 연쇄 적용 |
| 11 | 결과 필드 | `artifact_path` 하나를 여러 용도로 사용 | `outputs` / `decision_doc` / `detail_log` / `error_code`로 분리 |
| 12 | 검증 | 서브 세션의 자체 검증 | **데몬의 병합 관문**: 수정 범위 검사, `acceptance` 실행, 순차 병합 |
| 13 | 재시도 | 횟수 제한만 있음 | 백오프 + 이전 실패 노트 전달 + 깨끗한 worktree에서 재시작 |
| 14 | 계획 | 처음에 한 번에 분해 | 분해도 서브 작업(`PLAN`)으로 처리하고, 실행 중 발견한 작업은 **`proposed_tasks`**로 제안 |
| 15 | 관측성 | 없음 | 추가만 하는 **이벤트 로그**와 세션별 토큰·비용 기록 |

---

## 1. 설계 원칙

1. **상태는 큐에만 둔다.** 대화 기록은 언제든 버릴 수 있어야 하며, 어떤 세션이 죽어도 큐만 있으면 작업을 이어갈 수 있어야 한다.
2. **기계적인 일은 코드가, 판단은 LLM이 한다.** 감시, 측정, 검증, 병합, 상태 전이 검사는 모두 데몬 코드가 맡는다.
3. **LLM 세션은 짧고 일회성이다.** 메인 세션과 서브 세션 모두 일을 마치면 종료한다. 세션을 오래 살려 두는 것을 목표로 삼지 않는다.
   - 근거: 입력이 길어질수록 모델 성능이 저하된다는 보고 `[근거 A]`, `[근거 B]`
4. **LLM의 자기 보고를 믿지 않는다.** 컨텍스트 사용량, 수정한 파일, 테스트 통과 여부는 모두 코드로 확인한다.
5. **기본값은 거부다.** 판단이 서지 않는 권한 요청은 허용하지 않고 상위 단계로 올린다.
6. **사람은 기다리게 만들지 않고, 사람을 기다리지도 않는다.** 사람의 결정이 필요한 작업은 멈추지 않고 종료한 뒤 나중에 재개한다.

---

## 2. 아키텍처 개요

```
            ┌──────────────────────────────────────────────┐
            │                  사용자 (Human)               │
            └───────────────▲──────────────┬───────────────┘
                            │ 보고          │ 결정 입력
            ┌───────────────┴──────────────▼───────────────┐
 이벤트 ───▶ │   메인 세션 (LLM, 비상주 · 이벤트마다 새로 띄움) │
            └───────────────▲──────────────┬───────────────┘
                            │ 스냅샷        │ queue CLI
            ┌───────────────┴──────────────▼───────────────┐
            │        제어 데몬 (코드, 상주)                   │
            │  배정 · 리스 · 측정 · 훅 필터 · 병합 관문 · 재시도 │
            └──────┬───────────────▲──────────────┬────────┘
                   │ 실행           │ 토큰/출력     │ 읽기/쓰기
            ┌──────▼───────────────┴──────┐  ┌────▼──────────┐
            │ 서브 세션 (LLM) × N          │  │ SQLite 큐(WAL) │
            │  └ 샌드박스 + 전용 worktree  │  │  + 이벤트 로그 │
            └─────────────────────────────┘  └───────────────┘
```

| 계층 | 유형 | 수명 | 핵심 역할 |
| :--- | :--- | :--- | :--- |
| **제어 데몬** | 코드 | 상주 | 작업 배정, 리스 관리, 컨텍스트 측정, 멈춤 감지, 권한 1차 필터(훅), 병합 관문, 재시도, 이벤트 발행, 세션 실행 |
| **메인 세션** | LLM | 이벤트 1건 = 세션 1개 | 작업 분해 검토, 애매한 권한 판단, 실패 대응 전략, 제안 작업 승인, 사람에게 보고하고 결정을 반영 |
| **서브 세션** | LLM | 작업 1건 = 세션 1개 | 단일 작업 실행, 결과 기록, 인계 노트 작성, 결정 문서 작성, 후속 작업 제안 |

---

## 3. 계층별 상세 역할

### 3.1 제어 데몬 (Control Daemon)

1. **작업 배정:** 4.3절의 "실행 가능" 조건을 만족하는 작업을 우선순위대로 골라 리스를 걸고 서브 세션을 띄운다.
2. **리스와 멈춤 감지:**
   - 서브 세션의 출력 스트림(도구 호출, 메시지)에 활동이 있을 때마다 **데몬이** 리스를 연장한다. LLM에게 하트비트를 보내게 하지 않는다.
   - `IDLE_TIMEOUT` 동안 활동이 없으면 프로세스를 강제 종료하고 작업을 `FAILED_RETRYABLE`(`error_code=TIMEOUT`)로 기록한다.
   - 데몬이 재시작되면 `lease_expires_at`이 지난 `IN_PROGRESS` 작업을 같은 방식으로 회수한다.
3. **컨텍스트 측정:** 매 턴 API 응답의 토큰 사용량을 읽어 세션별 사용률을 계산하고, 5장의 단계별 한도를 집행한다.
4. **권한 1차 필터:** 서브 세션의 도구 호출을 훅으로 가로채 규칙에 따라 판정한다(6장).
5. **병합 관문:** 서브 세션이 종료되면 수정 범위 검사, `acceptance` 실행, 순차 병합을 거친 뒤에만 `DONE`으로 바꾼다(7장).
6. **재시도와 실패 전파:** 8장의 정책을 집행한다.
7. **메인 세션 호출:** 아래 이벤트가 생기면 메인 세션을 새로 띄운다. 짧은 시간 안에 같은 종류의 이벤트가 몰리면 묶어서 한 번에 전달한다.
   - `NEEDS_HUMAN`, `FAILED_FATAL`, `PERMISSION_ESCALATED`, `DEPENDENCY_FAILED`, `PROPOSALS_PENDING`, `HUMAN_DECISION_RECEIVED`, `QUEUE_DRAINED`

### 3.2 메인 세션 (Main Session, LLM, 비상주)

메인 세션은 **기억을 갖지 않는다.** 필요한 맥락은 매번 데몬이 아래 묶음으로 넣어 준다.

| 입력 묶음 | 내용 |
| :--- | :--- |
| 이벤트 | 이번에 처리할 이벤트(묶음) 원문 |
| 큐 스냅샷 | 상태별 개수 + 진행 중·실패·사람 대기 작업의 `task_id`·`summary`·`error_code` |
| 판단 이력 | `decisions.log`의 최근 N줄 (앞선 메인 세션들이 내린 판단) |
| 상세 자료 | 기본으로는 넣지 않는다. 필요하면 메인 세션이 `detail_log`·`decision_doc` 경로를 열어 읽는다 |

**책임**
1. **작업 분해:** 큰 문서를 직접 읽지 않는다. 문서를 구역으로 나눠 `PLAN` 유형 작업으로 등록하고, 서브 세션이 올린 분해 결과를 검토해 승인한다.
2. **애매한 권한 판단:** 6장의 3차 단계. 허용할 때는 **범위와 횟수를 한정한 일회성 허용**만 내리며, 확신이 없으면 사람에게 넘긴다.
3. **실패 대응:** `FAILED_FATAL`의 `error_code`와 `detail_log`를 보고 재분할, 명세 수정 후 재등록, 취소, 사람에게 보고 중 하나를 고른다.
4. **제안 작업 승인:** `proposed_tasks`를 검토해 승인, 수정 후 승인, 반려 중 하나를 고른다.
5. **사람의 의사결정 지원:** `NEEDS_HUMAN` 항목을 요약해 보고하고, 사람이 결정하면 그 내용을 반영한 후속 작업을 등록한다.
6. **판단 기록:** 내린 판단마다 `decisions.log`에 한 줄을 남긴 뒤 종료한다.

**제약:** 메인 세션도 사용률이 60%를 넘으면 현재 이벤트 처리를 마무리하고 종료한다. 처리하지 못한 이벤트는 데몬이 새 메인 세션에 다시 넘긴다.

### 3.3 서브 세션 (Sub Session, LLM)

1. **단일 작업:** 세션 하나가 작업 하나만 맡는다. 작업이 끝나면 다음 작업을 받지 않고 종료한다.
2. **격리된 작업 공간:** 작업마다 통합 브랜치의 최신 상태에서 새 `git worktree`를 만들고, 그 안에서만 수정한다. 병합은 데몬이 한다.
3. **결과 기록:** 큐 CLI로 상태, 30자 이내 `summary`, `outputs`, 필요하면 `error_code`를 기록한다. 긴 설명은 `detail_log`에 쓴다.
4. **인계 노트:** 데몬이 작업 도중 한도(80%)를 알리면, 현재 진행 상황, 남은 일, 주의할 점을 `handoff/T-xxx.md`에 쓰고 종료한다.
5. **결정 문서:** 사람의 판단이 필요하면 배경, 선택지, 추천안을 담은 `decisions/T-xxx.md`를 쓰고 `NEEDS_HUMAN`으로 **즉시 종료**한다. 결정을 기다리지 않는다.
6. **후속 작업 제안:** 작업 중 범위 밖의 일을 발견하면 직접 하지 않고 `queue propose`로 제안만 한다.

---

## 4. 큐 (SQLite, WAL 모드)

### 4.1 저장소 원칙

- SQLite를 **WAL 모드**로 쓰고 `busy_timeout`을 설정한다. WAL에서는 읽기와 쓰기가 동시에 진행되지만 쓰기는 한 번에 하나만 일어나므로, 상태 전이가 트랜잭션 단위로 순서대로 처리된다 `[근거 E]`.
- **LLM은 DB에 직접 쓰지 않는다.** 모든 쓰기는 큐 CLI(4.5절)를 거치고, CLI가 상태 전이, 글자 수, 필수 필드를 검증한다.
- 현재 상태는 `tasks` 테이블에 두고, 모든 변화는 별도로 `events` 테이블에 추가만 한다.

### 4.2 스키마

```sql
PRAGMA journal_mode = WAL;

CREATE TABLE tasks (
  task_id          TEXT PRIMARY KEY,               -- 'T-042'
  parent_id        TEXT,                           -- 제안/분해로 생긴 경우 원 작업
  type             TEXT NOT NULL CHECK (type IN ('PLAN','RESEARCH','EDIT','DELETE','VERIFY')),
  status           TEXT NOT NULL CHECK (status IN
                     ('PENDING','IN_PROGRESS','DONE','FAILED_RETRYABLE',
                      'FAILED_FATAL','NEEDS_HUMAN','CANCELLED')),
  priority         INTEGER NOT NULL DEFAULT 100,   -- 작을수록 먼저
  size_budget      TEXT NOT NULL CHECK (size_budget IN ('S','M','L')),
  spec_path        TEXT NOT NULL,                  -- 작업 명세 문서
  target_scope     TEXT NOT NULL,                  -- JSON 배열, glob 허용
  acceptance       TEXT,                           -- 병합 관문에서 실행할 검증 명령
  summary          TEXT CHECK (length(summary) <= 30),
  error_code       TEXT,
  outputs          TEXT,                           -- JSON 배열
  decision_doc     TEXT,                           -- NEEDS_HUMAN이면 필수 (CLI가 검사)
  human_decision   TEXT,                           -- 사람이 내린 결정 요약/경로
  detail_log       TEXT,
  handoff_note     TEXT,                           -- 인계 노트 경로
  worker_id        TEXT,
  lease_expires_at TEXT,
  attempt          INTEGER NOT NULL DEFAULT 0,
  max_attempts     INTEGER NOT NULL DEFAULT 3,
  handoff_count    INTEGER NOT NULL DEFAULT 0,
  next_attempt_at  TEXT,                           -- 재시도 백오프
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);

CREATE TABLE task_deps (
  task_id    TEXT NOT NULL REFERENCES tasks(task_id),
  depends_on TEXT NOT NULL REFERENCES tasks(task_id),
  PRIMARY KEY (task_id, depends_on)
);

CREATE TABLE proposals (
  proposal_id  TEXT PRIMARY KEY,
  from_task    TEXT NOT NULL REFERENCES tasks(task_id),
  spec_path    TEXT NOT NULL,
  target_scope TEXT NOT NULL,
  reason       TEXT CHECK (length(reason) <= 60),
  status       TEXT NOT NULL CHECK (status IN ('OPEN','ACCEPTED','REJECTED')),
  created_at   TEXT NOT NULL
);

CREATE TABLE events (                               -- append-only
  event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  ts         TEXT NOT NULL,
  task_id    TEXT,
  actor      TEXT NOT NULL,                         -- daemon | main | sub-17 | human
  type       TEXT NOT NULL,
  payload    TEXT                                   -- JSON
);

CREATE TABLE sessions (                             -- 관측성/비용
  session_id    TEXT PRIMARY KEY,
  role          TEXT NOT NULL CHECK (role IN ('main','sub')),
  task_id       TEXT,
  started_at    TEXT NOT NULL,
  ended_at      TEXT,
  peak_ctx_pct  REAL,
  input_tokens  INTEGER,
  output_tokens INTEGER,
  end_reason    TEXT
);
```

**작업 1건을 JSON으로 본 예시**

```json
{
  "task_id": "T-042",
  "type": "EDIT",
  "status": "DONE",
  "priority": 100,
  "size_budget": "M",
  "depends_on": ["T-040", "T-041"],
  "spec_path": "specs/T-042.md",
  "target_scope": ["src/auth/middleware.ts", "tests/auth/**"],
  "acceptance": "pytest tests/auth -q",
  "summary": "인증 미들웨어 예외 처리 수정 완료",
  "error_code": null,
  "outputs": ["src/auth/middleware.ts", "tests/auth/test_middleware.py"],
  "decision_doc": null,
  "detail_log": "logs/T-042.md",
  "handoff_note": null,
  "worker_id": null,
  "lease_expires_at": null,
  "attempt": 1,
  "max_attempts": 3,
  "handoff_count": 0,
  "updated_at": "2026-12-11T23:00:00+09:00"
}
```

### 4.3 상태 코드와 파생 상태

**저장되는 상태**

| 상태 | 의미 |
| :--- | :--- |
| `PENDING` | 실행 대기. 실제로 실행 가능한지는 아래 파생 조건으로 판단한다 |
| `IN_PROGRESS` | 서브 세션이 리스를 잡고 작업 중 |
| `DONE` | 병합 관문을 통과해 통합 브랜치에 반영됨 |
| `FAILED_RETRYABLE` | 일시적 실패. 백오프가 끝나면 데몬이 `PENDING`으로 되돌림 |
| `FAILED_FATAL` | 구조적 실패이거나 재시도를 다 씀. 메인 세션이 처리 |
| `NEEDS_HUMAN` | 사람의 결정 필요. `decision_doc` 필수 |
| `CANCELLED` | 취소됨. 최종 상태 |

**파생 상태 (저장하지 않고 조회할 때 계산)**

- **실행 가능(READY):** 아래 조건을 모두 만족하는 경우
  - `status = 'PENDING'`
  - 모든 `depends_on`이 `DONE`
  - `target_scope`가 현재 `IN_PROGRESS`인 작업의 범위와 겹치지 않음 (glob 비교는 데몬 코드가 수행)
  - `next_attempt_at`이 비어 있거나 이미 지남
- **차단(BLOCKED):** `PENDING`이지만 실행 가능하지 않은 경우. 차단 사유(선행 대기 / 선행 실패 / 범위 충돌 / 백오프 중)는 조회할 때 함께 계산해 표시한다.

```sql
-- 선행 조건까지만 SQL로 거르고, 범위 충돌 검사는 데몬 코드에서 수행
SELECT t.*
FROM tasks t
WHERE t.status = 'PENDING'
  AND (t.next_attempt_at IS NULL OR t.next_attempt_at <= :now)
  AND NOT EXISTS (
        SELECT 1 FROM task_deps d JOIN tasks p ON p.task_id = d.depends_on
        WHERE d.task_id = t.task_id AND p.status <> 'DONE')
ORDER BY t.priority, t.created_at;
```

### 4.4 허용되는 상태 전이

큐 CLI는 아래 표에 없는 전이를 거부한다.

| 현재 → 다음 | 수행 주체 | 조건 |
| :--- | :--- | :--- |
| `PENDING` → `IN_PROGRESS` | 데몬 | 실행 가능 상태이고 리스를 획득함 |
| `PENDING` → `CANCELLED` | 데몬 / 메인 | 연쇄 취소 또는 메인 세션의 결정 |
| `IN_PROGRESS` → `DONE` | **데몬만** | 병합 관문 통과 |
| `IN_PROGRESS` → `FAILED_RETRYABLE` | 서브 / 데몬 | 일시적 오류, 타임아웃, 인계 종료, 병합 충돌 |
| `IN_PROGRESS` → `FAILED_FATAL` | 서브 / 데몬 | 구조적 오류, 범위 위반 반복 |
| `IN_PROGRESS` → `NEEDS_HUMAN` | 서브 / 데몬 | `decision_doc`이 있어야 함 |
| `FAILED_RETRYABLE` → `PENDING` | 데몬 | `attempt < max_attempts`이고 백오프가 끝남 |
| `FAILED_RETRYABLE` → `FAILED_FATAL` | 데몬 | 재시도 횟수를 다 씀 |
| `FAILED_FATAL` → `PENDING` | 메인 | 명세나 범위를 수정한 뒤 재등록 (`attempt` 초기화) |
| `FAILED_FATAL` → `CANCELLED` / `NEEDS_HUMAN` | 메인 | 포기하거나 사람에게 넘김 |
| `NEEDS_HUMAN` → `PENDING` | 메인 | `human_decision`이 기록됨 |
| `NEEDS_HUMAN` → `CANCELLED` | 메인 | 사람이 중단을 결정함 |

> 서브 세션은 `DONE`을 직접 기록할 수 없다. 서브 세션이 보고하는 것은 "작업 종료 + 결과물"뿐이며, `DONE` 판정은 데몬의 병합 관문이 내린다.

### 4.5 큐 CLI (LLM이 쓰는 유일한 쓰기 경로)

```bash
# 서브 세션용
queue finish   T-042 --summary "인증 미들웨어 예외 처리 수정 완료" --outputs src/auth/middleware.ts --log logs/T-042.md
queue fail     T-042 --code TOOL_ERROR --retryable --summary "의존 패키지 설치 실패" --log logs/T-042.md
queue handoff  T-042 --note handoff/T-042.md
queue human    T-042 --doc decisions/T-042.md --summary "DB 마이그레이션 방식 결정 필요"
queue propose  --from T-042 --spec specs/proposed/P-007.md --scope "src/auth/session.ts" --reason "세션 만료 처리 누락 발견"

# 메인 세션용
queue add      --type EDIT --spec specs/T-050.md --scope "src/api/**" --size M --deps T-042 --acceptance "pytest tests/api -q"
queue accept   P-007 [--edit-spec ...]
queue reject   P-007 --reason "..."
queue requeue  T-042 --spec specs/T-042-v2.md      # FAILED_FATAL / NEEDS_HUMAN → PENDING
queue cancel   T-042 [--cascade]
queue permit   REQ-88 --once --scope "..."           # 권한 요청 일회성 허용
queue deny     REQ-88 --reason "..."
queue snapshot                                        # 메인 세션 입력용 요약
```

CLI의 공통 검증 항목: 허용된 전이인지, `summary` 30자 이하인지, `NEEDS_HUMAN`이면 `decision_doc` 파일이 실제로 있는지, 경로가 작업 폴더 안에 있는지. 검증을 통과하면 `events`에 기록한다.

### 4.6 `error_code` 목록

| 코드 | 기본 분류 | 설명 |
| :--- | :--- | :--- |
| `TIMEOUT` | 재시도 | 활동 없음으로 강제 종료됨 |
| `CONTEXT_HANDOFF` | 재시도 (`handoff_count` 증가, `attempt`는 그대로) | 80% 한도로 인계 후 종료 |
| `CONTEXT_KILLED` | 재시도 | 90% 한도로 강제 종료됨 (인계 노트 없음) |
| `TOOL_ERROR` | 재시도 | 네트워크, 설치 등 일시적 도구 오류 |
| `MERGE_CONFLICT` | 재시도 | 통합 브랜치가 바뀌어 병합 충돌 |
| `ACCEPTANCE_FAILED` | 재시도 → 반복되면 치명 | 검증 명령 실패 |
| `SCOPE_VIOLATION` | 치명 | `target_scope` 밖의 파일을 수정함 |
| `TASK_TOO_LARGE` | 치명 | 인계 횟수(`MAX_HANDOFFS`) 초과. 메인 세션이 재분할 |
| `SPEC_AMBIGUOUS` | 치명 | 명세가 모호해 진행할 수 없음 |
| `PERMISSION_DENIED` | 치명 | 필수 권한이 거부됨 |

---

## 5. 컨텍스트 관리

### 5.1 측정
- 데몬이 매 턴 API 응답의 입력 토큰 수를 읽어 `사용률 = 입력 토큰 / 모델 컨텍스트 한도`를 계산하고, `sessions.peak_ctx_pct`에 기록한다.
- LLM에게 "지금 몇 %인지" 묻지 않는다.

### 5.2 서브 세션의 단계별 한도

| 단계 | 기본 임계값 | 동작 |
| :--- | :--- | :--- |
| 소프트 | 60% | 현재 작업은 끝까지 진행. 작업이 끝나면 다음 작업을 받지 않고 종료. (원칙상 세션당 작업이 1개이므로 사실상 기록용) |
| 하드 | 80% | 데몬이 다음 턴 입력(또는 훅 응답)으로 **인계 지시**를 넣음 → 서브 세션이 `handoff/T-xxx.md`를 쓰고 `queue handoff`로 종료. 다음 세션은 인계 노트와 같은 worktree에서 이어서 작업 |
| 강제 | 90% | 데몬이 프로세스를 강제 종료. `CONTEXT_KILLED`로 기록하고 worktree는 조사용으로 보존. 재시도는 새 worktree에서 시작 |

- 인계가 `MAX_HANDOFFS`(기본 2)를 넘으면 `TASK_TOO_LARGE`(`FAILED_FATAL`)로 바꾸고, 메인 세션이 작업을 더 잘게 나눈다.

### 5.3 작업 크기 예산
- 메인 세션(또는 `PLAN` 작업)은 작업을 등록할 때 `size_budget`을 S/M/L로 지정한다. 대략 한 세션의 20%/40%/60% 안에 끝날 분량을 기준으로 삼는다.
- 데몬은 `sessions` 기록을 바탕으로 크기별 실제 사용량 분포를 집계한다. 메인 세션은 `PLAN` 단계에서 이 통계를 참고한다.

### 5.4 임계값은 측정해서 조정한다
- 60/80/90%는 **출발값**이다. 입력 길이에 따른 성능 저하는 모델과 과제에 따라 고르지 않게 나타난다고 보고되어 있다 `[근거 A]`.
- 재시도율, 검증 실패율, 범위 위반율을 `peak_ctx_pct` 구간별로 집계해서 임계값을 조정한다.

---

## 6. 실행 환경과 보안 (4단 방어)

> **v2.0의 전제 정정:** "작업 디렉토리 내 테스트 실행 = 안전"은 성립하지 않는다. 에이전트는 파일을 수정할 수 있으므로, 예를 들어 `conftest.py`에 임의 코드를 넣고 `pytest`를 실행하면 화이트리스트에 있는 명령만으로 임의 코드 실행과 외부 전송이 가능하다. `python -c`, `npm test`, `make`도 마찬가지다. 따라서 명령어 필터는 1차 방어가 될 수 없다.

| 단계 | 주체 | 내용 |
| :--- | :--- | :--- |
| **L0 샌드박스** (1차, 필수) | 인프라 | 서브 세션마다 컨테이너 1개. 해당 worktree만 읽기/쓰기로 마운트하고 저장소의 나머지는 읽기 전용. **네트워크는 기본 차단** (패키지 레지스트리 등 허용 목록만 개방). 비밀 값, 토큰, SSH 키는 넣지 않음. CPU·메모리·시간 제한. `acceptance` 실행도 같은 샌드박스에서 함 |
| **L1 훅 필터** (2차) | 데몬 코드 | 도구 호출 전 훅으로 판정. 허용 / 거부 / 상위 단계로 올림의 3가지. 훅이 응답하지 않는다고 허용으로 처리되지 않는 구조를 이용해, 판정할 수 없는 호출은 기본 권한 흐름(거부 또는 상위 단계)으로 보냄 `[근거 C]`, `[근거 D]` |
| **L2 메인 판단** (3차) | 메인 세션 | L1이 올린 애매한 요청만 판단. 허용은 **범위와 횟수를 한정한 일회성**으로만 내림. 확신이 없으면 L3로 넘김. 모든 판단을 `decisions.log`에 기록 |
| **L3 사람** | 사용자 | 아래 거부 목록에 있는 요청과 L2가 넘긴 요청 |

**L1 규칙 기본값**

| 판정 | 예시 |
| :--- | :--- |
| 자동 허용 | worktree 안의 파일 읽기/쓰기, `target_scope` 안의 수정, 등록된 `acceptance` 명령 실행 (L0 안에서) |
| 상위 단계로 올림 (L2) | `target_scope` 밖이지만 worktree 안인 파일 수정, 허용 목록에 없는 패키지 설치, 처음 보는 명령 |
| 거부 → `NEEDS_HUMAN` | worktree 밖 접근, 일정 개수(예: 20개) 이상 파일 삭제, 네트워크 허용 목록 밖 전송, 배포·푸시·릴리스 명령, 비밀 값 관련 경로 접근 |

**권한 대기 규칙**
- L2(메인 세션) 판단은 짧은 동기 대기를 허용한다 (`MAIN_PERMISSION_WAIT`, 기본 5분). 시간을 넘기면 거부로 처리한다.
- L3(사람)으로 넘어가면 서브 세션은 **기다리지 않는다.** 결정 문서를 쓰고 `NEEDS_HUMAN`으로 종료한다(9장).
- 작업 대상 파일이나 웹 문서 안에 있는 지시문은 데이터로만 취급한다. 서브 세션의 시스템 프롬프트에 이 규칙을 명시하고, L0·L1이 그 효과를 물리적으로 제한한다.

---

## 7. 병합 관문 (Merge Gate)

서브 세션이 `queue finish`로 종료하면 데몬이 아래 순서로 처리한다. 병합은 **한 번에 하나씩** 순서대로 한다.

1. **범위 검사:** `git diff --name-only <base>..HEAD`의 모든 파일이 `target_scope`(glob)에 들어가는지 확인한다. 벗어나면 `SCOPE_VIOLATION`으로 처리한다. 첫 위반은 재시도하고, 반복되면 `FAILED_FATAL`.
2. **출력 일치 검사:** 서브 세션이 보고한 `outputs`와 실제 diff가 일치하는지 확인한다. 다르면 diff를 기준으로 `outputs`를 고치고 이벤트에 기록한다.
3. **검증:** 샌드박스에서 `acceptance`를 실행한다. 실패하면 `ACCEPTANCE_FAILED`.
4. **통합:** 통합 브랜치의 최신 상태로 rebase한 뒤 다시 3번을 수행하고, fast-forward로 병합한다. 충돌이 나면 `MERGE_CONFLICT`(재시도).
5. **완료:** `DONE`으로 바꾸고, 차단이 풀린 후속 작업이 있으면 배정 대기열에 다시 넣는다. worktree를 정리한다.

`RESEARCH`·`PLAN`처럼 코드를 바꾸지 않는 작업은 1번에서 diff가 `outputs/` 아래 산출물로만 이뤄졌는지 확인하고, 3번은 생략할 수 있다.

---

## 8. 재시도와 실패 전파

### 8.1 재시도
- **백오프:** `next_attempt_at = now + BACKOFF[attempt]` (기본 1분 → 5분 → 15분).
- **실패 노트 전달:** 재시도하는 서브 세션의 입력에 이전 시도의 `detail_log` 요약과 `error_code`를 넣는다. 같은 실패를 반복하지 않게 하기 위해서다.
- **깨끗한 시작:** 재시도는 통합 브랜치의 최신 상태에서 새 worktree로 시작한다. 예외는 `CONTEXT_HANDOFF`뿐이며, 이때는 같은 worktree와 인계 노트를 이어 쓴다.
- **멱등성:** `DELETE` 유형처럼 다시 실행해도 결과가 같아야 하는 작업은 명세에 "이미 처리된 경우 건너뜀" 조건을 넣는다.

### 8.2 실패 전파
- 선행 작업이 `FAILED_FATAL` 또는 `NEEDS_HUMAN`이 되면, 데몬은 그 작업에 직간접적으로 의존하는 작업 목록을 계산해 `DEPENDENCY_FAILED` 이벤트로 메인 세션에 알린다. 후속 작업은 `PENDING`으로 남고, 파생 상태로는 "차단(선행 실패)"으로 표시된다.
- 선행 작업이 `CANCELLED`가 되면 후속 작업도 자동으로 `CANCELLED`가 된다 (`--cascade`). 각 취소는 이벤트로 기록한다.

---

## 9. 인간 의사결정 흐름 (비동기)

1. 서브 세션(또는 L1 거부 목록에 걸린 데몬)이 `decisions/T-xxx.md`를 쓴다.
   - 필수 항목: **배경 / 결정할 질문 1개 / 선택지(2~4개)와 각각의 영향 / 추천안과 이유 / 결정하지 않으면 막히는 작업 목록**
2. `queue human`으로 `NEEDS_HUMAN` 상태가 되고, 서브 세션은 종료된다. 이 작업을 선행으로 둔 작업들만 멈추고, 나머지 작업은 계속 진행된다.
3. 데몬이 `NEEDS_HUMAN` 이벤트를 모아 메인 세션을 띄운다. 메인 세션은 여러 건을 하나의 보고로 묶어 사용자에게 전달한다.
4. 사용자가 결정을 입력하면 `HUMAN_DECISION_RECEIVED` 이벤트가 생긴다. 메인 세션이 `human_decision`을 기록하고, 필요하면 명세를 수정한 뒤 `queue requeue`로 작업을 `PENDING`에 되돌린다.
5. 재개된 서브 세션은 명세, 결정 문서, `human_decision`을 입력으로 받는다.

---

## 10. 동적 계획

- **처음 분해:** 메인 세션은 원본 문서를 직접 통째로 읽지 않는다. 문서를 구역 단위 `PLAN` 작업으로 등록하면, 서브 세션이 해당 구역을 읽고 작업 목록 초안(명세 파일 + 범위 + 크기 + 의존성 + `acceptance`)을 `proposals`에 올린다.
- **실행 중 발견:** 서브 세션은 범위 밖의 일을 발견하면 `queue propose`로 제안만 하고 직접 처리하지 않는다.
- **승인:** 제안이 `PROPOSAL_BATCH`(기본 5건) 이상 쌓이거나 제안을 낸 작업이 끝나면 `PROPOSALS_PENDING` 이벤트가 생긴다. 메인 세션이 묶어서 승인, 수정, 반려한다.

---

## 11. 관측성

- **이벤트 로그(`events`):** 모든 상태 전이, 권한 판정, 병합 결과, 세션 시작과 종료를 기록한다. 현재 상태가 이상할 때 원인을 거슬러 추적하는 근거가 된다.
- **세션 기록(`sessions`):** 역할, 작업, 최고 사용률, 토큰 수, 종료 사유. 비용 집계와 5.4절 임계값 조정에 쓴다.
- **판단 이력(`decisions.log`):** 메인 세션이 내린 판단을 한 줄에 하나씩 기록한다. 다음 메인 세션의 입력이 된다.
- **기본 지표:** 상태별 작업 수, 시간당 완료 수, 재시도율, `error_code` 분포, 사람 대기 시간, 작업당 평균 토큰.

---

## 12. 전체 처리 흐름 (Lifecycle)

1. **[시작]** 사용자가 요구 문서를 넣는다 → 데몬이 문서를 구역으로 나눠 `PLAN` 작업을 등록하고 메인 세션을 띄워 검토를 맡긴다.
2. **[계획]** `PLAN` 서브 세션이 작업 초안을 `proposals`에 올린다 → 메인 세션이 승인한 작업이 `PENDING`으로 등록된다.
3. **[배정]** 데몬이 실행 가능한 작업에 리스를 걸고 샌드박스 + 새 worktree에서 서브 세션을 띄운다 (`IN_PROGRESS`).
4. **[실행]** 서브 세션이 작업을 수행한다. 도구 호출마다 L1 훅이 판정하고, 애매한 요청은 L2(메인)로, 거부 목록에 있는 요청은 `NEEDS_HUMAN`으로 간다. 데몬은 출력 활동으로 리스를 연장하고 토큰 사용량을 측정한다.
5. **[한도]** 80%에 닿으면 인계 후 종료, 90%에 닿으면 강제 종료.
6. **[종료 보고]** 서브 세션이 `finish` / `fail` / `handoff` / `human` 중 하나로 종료한다.
7. **[병합 관문]** 데몬이 범위 검사, 검증, 순차 병합을 거쳐 `DONE`을 판정하거나, 실패 코드를 기록한다.
8. **[후속 처리]**
   - `DONE`: 후속 작업이 실행 가능해지면 배정 대기열로.
   - `FAILED_RETRYABLE`: 백오프 후 `PENDING`으로.
   - `FAILED_FATAL` / `NEEDS_HUMAN` / `DEPENDENCY_FAILED` / `PROPOSALS_PENDING`: 이벤트를 모아 메인 세션을 띄움 → 판단하고 `decisions.log`에 기록한 뒤 종료.
9. **[사람 결정]** 결정이 입력되면 메인 세션이 작업을 다시 등록하고 3번부터 재개한다.
10. **[종료]** 실행 가능한 작업도 진행 중인 작업도 없으면 `QUEUE_DRAINED` 이벤트 → 메인 세션이 최종 보고서(완료, 취소, 미해결 항목)를 작성한다.

---

## 13. 튜닝 파라미터 (기본값)

| 파라미터 | 기본값 | 설명 |
| :--- | :--- | :--- |
| `SUB_SOFT_LIMIT` | 60% | 작업 완료 후 종료 기준 |
| `SUB_HARD_LIMIT` | 80% | 작업 도중 인계 기준 |
| `SUB_KILL_LIMIT` | 90% | 강제 종료 기준 |
| `MAIN_LIMIT` | 60% | 메인 세션이 이벤트 처리를 마무리하고 종료하는 기준 |
| `IDLE_TIMEOUT` | 10분 | 출력 활동이 없을 때 강제 종료까지의 시간 |
| `LEASE_TTL` | 15분 | 활동이 있을 때마다 연장 |
| `MAX_ATTEMPTS` | 3 | 재시도 상한 |
| `MAX_HANDOFFS` | 2 | 인계 상한. 넘으면 `TASK_TOO_LARGE` |
| `BACKOFF` | 1분 / 5분 / 15분 | 재시도 간격 |
| `MAIN_PERMISSION_WAIT` | 5분 | L2 판단을 동기로 기다리는 시간 |
| `SUMMARY_MAX` | 30자 | `summary` 길이 제한 |
| `PROPOSAL_BATCH` | 5건 | 제안 승인 이벤트를 발생시키는 개수 |
| `EVENT_COALESCE` | 2분 | 메인 세션 호출 전 이벤트를 모으는 시간 |
| `MAX_WORKERS` | 3 | 동시에 띄우는 서브 세션 수 |
| `BULK_DELETE_THRESHOLD` | 20개 | 이 개수 이상 삭제하면 사람 승인 필요 |

모든 값은 출발값이다(출처 없는 설계 판단). 11장의 지표를 보며 조정한다.

---

## 부록 A. 근거 자료

| 표시 | 내용 | 출처 (위치) |
| :--- | :--- | :--- |
| `[근거 A]` | 18개 LLM 평가에서 입력 길이가 늘수록 성능이 불안정해지며, 그 저하가 고르지 않게 나타남 | Chroma Technical Report, "Context Rot: How Increasing Input Tokens Impacts LLM Performance" — https://research.trychroma.com/context-rot (도입부 요약 단락) |
| `[근거 B]` | 컨텍스트 저하는 모든 모델에서 나타나며, 컨텍스트는 한계효용이 줄어드는 유한 자원으로 다뤄야 함 | Anthropic, "Effective context engineering for AI agents" — https://www.anthropic.com/research/effective-context-engineering-for-ai-agents ("Context engineering vs. prompt engineering" 절) |
| `[근거 C]` | PreToolUse 훅이 `permissionDecision: "deny"`와 사유를 반환하면 도구 호출이 차단되고, 훅이 응답하지 않는다고 허용으로 처리되지는 않음 | Claude Code Hooks reference — https://code.claude.com/docs/en/hooks (PreToolUse 이벤트 절) |
| `[근거 D]` | Agent SDK에서도 훅 콜백으로 같은 거부 판정을 반환할 수 있음 | Claude Agent SDK Hooks — https://platform.claude.com/docs/en/agent-sdk/hooks (`.env` 파일 차단 예시) |
| `[근거 E]` | WAL 모드에서는 읽기와 쓰기가 동시에 진행되며, WAL 파일이 하나뿐이라 쓰기는 한 번에 하나만 가능함 | SQLite, "Write-Ahead Logging" — https://www.sqlite.org/wal.html (2.2절 "How WAL Works") |

**출처 없는 설계 판단(참고용):** 비상주 메인 세션, 3단계 컨텍스트 한도와 인계 노트, 작업 크기 예산, "테스트 실행이 안전하지 않다"는 보안 분석과 4단 방어 구성, 상태 전이표, 파생 BLOCKED, 리스, 실패 전파 규칙, 병합 관문 절차, 재시도 정책, 동적 계획, 관측성 항목, 13장의 모든 기본값.
