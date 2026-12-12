# 데몬 모드: 제어 데몬과 비상주 메인 (설계서 v3.0)

장기 작업을 큐에 맡기는 모드다. 대화형 모드(이 스킬의 `rules.md`: 상주 메인이 서브에게 위임)와 **다르다**. 이 문서는 (1) 사용자가 쓰는 명령, (2) 데몬이 하는 일, (3) **데몬이 띄운 비상주 메인**이 따를 절차를 담는다.

## 1. 사용자 명령 (`/herdr-flow:*` 또는 `hflow`)

| 하고 싶은 일 | 명령 |
|---|---|
| 요구 문서를 맡기고 시작 | `hflow start <문서>` (`/herdr-flow:start`) |
| 현황 | `hflow status` (`/herdr-flow:status`) |
| 사람 결정 대기 목록·결정 입력 | `hflow decide`, `hflow decide <작업> "<결정>"` (`/herdr-flow:decide`) |
| 데몬 시작·중지·진단 | `hflow daemon start|stop|status|run-once` (`/herdr-flow:daemon`) |
| 모델 카탈로그 갱신 | `/herdr-flow:catalog` (`rules.md` 3절) |

- 데몬은 저장소 하나에 하나만 뜬다(`<큐 폴더>/daemon.lock`). 기록은 `<큐 폴더>/daemon.log`, 상태는 `daemon-state.json`.
- 서브 세션은 이 명령들을 쓸 수 없다(종료 코드 4).

## 2. 데몬이 하는 일 (코드, LLM 아님)

한 바퀴(`DAEMON_TICK`초마다)가 순서대로 한다.

1. 살아 있는 세션을 지켜본다. 출력이 있으면 **데몬이** 리스를 연장한다(LLM 하트비트 없음). `IDLE_TIMEOUT` 동안 조용하면 강제 종료하고 `TIMEOUT`으로 기록한다. L2 허용을 기다리는 서브는 조용해도 죽이지 않는다.
2. 끝난 세션을 `report_kind`로 가른다: `FINISH`면 병합 관문, 보고 없이 끝났으면 `TOOL_ERROR`, `FAIL|HANDOFF|HUMAN`은 서브가 이미 전이시켰다(`NEEDS_HUMAN`이면 결정 문서를 큐 폴더로 보존).
3. 병합 관문(`queue.md` 9절). 사용자 변경·잠금 같은 작업 탓이 아닌 이유로 보류(`DEFERRED`)되면 `GATE_RETRY`초마다 다시 시도하고, `GATE_DEFER_NOTIFY`번 연달아 보류되면 `GATE_STUCK`으로 메인을 부른다.
4. 만료된 리스 회수, 백오프가 끝난 재시도 복귀(횟수 초과는 치명), 취소 연쇄.
5. 배정: 실행 가능한 작업에 `MAX_WORKERS` 안에서 **모델 선택 → L1 훅 점검 → 리스 → worktree → 서브 기동**. 모델이 없거나(사용량 95%·쿨다운·카탈로그 STALE) 훅 점검이 실패하면 작업은 `PENDING`에 둔 채 기다린다(시도 횟수를 쓰지 않고 `assign_waiting` 이벤트와 `hflow status`의 "배정 대기"로 보인다).
6. 메인 호출(아래 3절).

데몬이 다시 시작되면(`recover`) 이전 데몬이 남긴 세션을 끝내고, 보고 없이 남은 작업과 리스가 만료된 작업을 `TIMEOUT`으로 회수한다. 종료 보고가 있는 작업은 그대로 병합 관문으로 간다.

### 모델 선택과 작업 크기는 별개

- `size_budget`(S/M/L): 설계서의 **컨텍스트 예산**(세션의 20/40/60%). 작업을 쪼갤 때 쓴다.
- 모델 성능 등급: herdr-crew의 `tiers.json`(perf S/M/L)과 작업 종류. 데몬은 `size_budget`을 모델 선택에 쓰지 않는다.

| 작업 유형 | 모델 작업 종류 | 비고 |
|---|---|---|
| `PLAN`, `VERIFY` | `review` | |
| `RESEARCH` | `lookup` | |
| `EDIT` | `impl` | |
| `DELETE` | `edit` | |
| 위 모두, 이미 2번 시도하고도 못 끝낸 작업(`attempt >= 2`) | `hard` | `CONTEXT_HANDOFF`는 시도로 세지 않는다 |
| 비상주 메인 | `review` | |

`hflow crew pick`과 같은 순서(순위표 → 사용률 95%·쿨다운 → 가성비)로 고르고, **L1 훅을 강제할 수 없는 호스트(`codex`·`agy`·`opencode`)는 후보에서 뺀다**(`security.md`). 서브가 사용량 한도를 만나면 그 에이전트를 `LIMIT_COOLDOWN`초 쉬게 하고 `TOOL_ERROR`(재시도)로 기록한다. 계정이 여럿이면(`claude-co`·`claude-per`) 다른 계정으로 넘어간다.

### 세션 실행 백엔드

| 백엔드 | 언제 | 특징 |
|---|---|---|
| `herdr` | `HERDR_ENV=1`이면 기본 | herdr 패널에서 실행. 진행이 보인다. 완료는 `CREW-DONE <id>` 표지 또는 패널 종료 |
| `headless` | 그 밖 | `claude -p --output-format stream-json`. 출력 줄이 활동. 사용자가 없어도 돈다 |

`BACKEND`(`herdr`|`headless`)로 고정할 수 있다. 둘 다 서브에 `HERDR_CREW_ROLE=sub`, `HFLOW_TASK`, `HFLOW_WORKER`, `HFLOW_ROOT`, `HFLOW_DIR`, `HFLOW_PYTHON`을 넣고 `--plugin-dir`로 이 플러그인을 로드시켜 L1 훅이 걸리게 한다. 배정 전에 그 계정에서 훅이 실제로 로드되는지 확인한다(`security.md`).

## 3. 비상주 메인 세션(이 절이 "데몬이 띄운 메인"의 절차)

세션 시작 문맥에 "제어 데몬이 이벤트 때문에 띄운 비상주 메인(`HFLOW_ROLE=daemon-main`)"이 있으면 이 절을 따른다. **기억이 없다.** 입력은 지시문 하나다.

**입력(데몬이 넣는다)**: ① 이벤트(묶음) 원문 ② 큐 스냅샷 ③ `decisions.log` 최근 `DECISIONS_TAIL`줄 ④ 상세 자료 **경로**(`detail_log`, 보존된 결정 문서). 상세 자료는 필요할 때만 연다.

**규칙**
- 위임하지 않는다. 판단과 `hflow queue` 호출을 직접 한다(`rules.md`의 "메인은 위임" 규칙은 대화형 모드용이다).
- 큐는 `hflow queue ...`로만 쓴다. DB를 열지 않는다.
- 내린 판단마다 `queue log "<한 줄>" [--task T-id]`를 남긴다. 다음 메인이 이것을 입력으로 받는다.
- 파일은 보고서 폴더와 저장소의 `.hflow-input/`(새 명세·결정 문서)에만 쓴다. 다른 편집은 거부된다.
- 사용자에게 알릴 내용은 지시문이 알려 준 보고서 파일에 마크다운으로 쓴다. 여러 건은 한 보고로 묶는다. 사용자는 `hflow decide`·`hflow status`로 읽는다.
- 사용률이 `MAIN_LIMIT`(60%)을 넘으면 지금 이벤트를 마무리하고 끝낸다. 처리 못 한 이벤트는 데몬이 새 메인에 다시 넘긴다.
- 끝났다는 표지로 화면에 `CREW-DONE <세션 id>` 한 줄을 출력한다(지시문이 알려 준다).

**이벤트별 처리**

| 이벤트 | 할 일 |
|---|---|
| `DOCUMENT_REGISTERED` | 구역 나눔이 타당한지만 본다. 이상하면 `queue cancel`로 취소하고 문서를 다시 등록하게 한다. |
| `PROPOSALS_PENDING` | 열린 제안을 묶어서 `queue accept`(필요하면 `--scope`·`--size`·`--deps`·`--acceptance`·`--edit-spec`로 수정)·`queue reject --reason`. 범위가 겹치거나 큰 제안은 고쳐서 승인한다. |
| `FAILED_FATAL` | `error_code`·상세 로그로 판단: 재분할·명세 수정 뒤 `queue requeue`, `queue cancel [--cascade]`, 사람에게 넘기기(`queue human`). `TASK_TOO_LARGE`는 더 잘게 쪼갠다. |
| `DEPENDENCY_FAILED` | 막힌 후속 작업을 본다. 선행을 고쳐 `requeue`하거나, 선행을 `cancel --cascade`로 취소하거나, 후속의 선행을 바꾼다. |
| `NEEDS_HUMAN` | 결정 문서를 읽고 **여러 건을 하나의 보고**로 묶는다(질문·선택지·추천안·막히는 작업). 대신 결정하지 않는다. |
| `HUMAN_DECISION_RECEIVED` | 사용자 결정이 작업의 `human_decision`에 들어 있다. 필요하면 명세·범위를 고치고 `queue requeue <task>`로 되살린다. |
| `PERMISSION_ESCALATED` | `security.md` 4절. 범위와 횟수를 한정한 일회성 허용만, 확신이 없으면 `deny`. 이 이벤트는 **기다리지 않고 따로** 불린다(서브가 최대 `MAIN_PERMISSION_WAIT`초 동기로 기다린다). 빨리 끝낸다. |
| `GATE_STUCK` | 병합 관문이 작업 탓이 아닌 이유로 계속 보류된다. 원인(`gate_deferred` 이벤트의 `reason`: `INTEGRATION_DIRTY`·`INTEGRATION_BUSY`·`LOCK_BUSY`…)을 사용자에게 알리고 조치를 요청한다. |
| `QUEUE_DRAINED` | 실행 가능·진행 중인 작업이 없다. 최종 보고서: 완료·취소·미해결(`NEEDS_HUMAN`·`FAILED_FATAL`) 항목과 다음에 사용자가 할 일. |

## 4. 지시문 틀

데몬이 만드는 지시문(`<큐 폴더>/runs/<세션 id>/prompt.md`)의 틀은 `hflow/prompts.py`다.

- **서브용**: 작업 id·유형·`size_budget`, hflow 명령, 작업 폴더, 명세, `target_scope`, `acceptance`, 끝내는 법(`finish|fail|human|propose|handoff`), 재시도면 지난 `error_code`·요약·상세 로그 끝부분, `CONTEXT_HANDOFF` 재개면 인계 노트, 사람 결정 재개면 결정 문서·결정, 완료 표지(`CREW-DONE <task>`).
- **메인용**: 이벤트 종류별 안내, 이벤트 원문, 큐 스냅샷, 상세 자료 경로, 판단 이력, 끝낼 때 할 일(`queue log`·보고서·`CREW-DONE`).

## 5. 설정(5단계 추가분)

`config.json` 키 = 환경 변수 `HFLOW_<이름>`.

| 이름 | 기본 | 뜻 |
|---|---|---|
| `DAEMON_TICK` | 2 | 데몬 루프 간격(초) |
| `REPORT_GRACE` | 30 | 종료 보고 뒤 세션이 스스로 끝나기를 기다리는 시간(초). 넘으면 강제 종료 |
| `GATE_RETRY` | 60 | 보류된 병합 관문 재시도 간격(초) |
| `GATE_DEFER_NOTIFY` | 3 | 연달아 이만큼 보류되면 `GATE_STUCK` |
| `MAIN_MAX_RETRY` | 3 | 메인 호출이 이만큼 연달아 실패하면 그 묶음을 포기하고 `main_failed`를 기록 |
| `MAIN_RUN_LIMIT` | 1800 | 메인 세션 한 번의 최대 실행 시간(초) |
| `DECISIONS_TAIL` | 20 | 메인 입력에 넣는 `decisions.log` 줄 수 |
| `GUARD_CHECK_TTL` | 300 | L1 훅 배정 전 점검 결과 재사용 시간(초) |
| `LIMIT_COOLDOWN` | 3600 | 사용량 한도를 만난 에이전트를 쉬게 하는 시간(초) |
| `PLAN_SECTION_CHARS` | 12000 | `hflow start`가 나누는 구역 하나의 최대 글자 수 |
| `GATE_WORKERS` | 2 | 병합 관문을 동시에 돌리는 스레드 수 |
| `BACKEND` | (비움 → 자동) | `herdr` 또는 `headless` |
| `HEADLESS_COMMAND` | (비움) | headless가 실행할 명령. JSON 배열 권장(시험·특수 설치용) |
| `STALE_CATALOG` | `block` | 카탈로그가 168시간 넘게 갱신 안 됐을 때 `block`(배정을 기다림) 또는 `allow` |

## 6. 알려진 한계

- 메인은 `dontAsk` 모드에서 읽기, `hflow`, 보고서·`.hflow-input/` 편집만 쓴다(`security.md`). herdr 패널 메인에도 같은 인자를 주지만, 폴더 신뢰·권한 창에서 멈추면 데몬은 `BLOCKED`로 보고 기동 실패로 처리한다(자동 승인하지 않는다).
- 컨텍스트 사용률(60/80/90%) 측정과 인계 지시 주입, 컨테이너(L0)는 6단계다. 지금은 `IDLE_TIMEOUT`·`MAIN_RUN_LIMIT`·리스 만료로만 멈춤을 잡는다.
- 데몬이 죽으면 살아 있던 headless 자식은 출력 파이프가 끊겨 같이 끝난다. herdr 패널은 남을 수 있고, 다음 `start`의 복구가 기록된 패널을 닫는다.
