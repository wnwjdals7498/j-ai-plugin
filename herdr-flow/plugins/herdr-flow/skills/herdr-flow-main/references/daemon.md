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
5. 배정: 실행 가능한 작업에 `MAX_WORKERS` 안에서 **모델 선택 → L1 훅 점검 → 리스 → worktree → 서브 기동**. 모델이 없거나(사용량 95%·쿨다운·카탈로그 STALE) 훅 점검이 실패하면 작업은 `PENDING`에 둔 채 기다린다(시도 횟수를 쓰지 않고 `assign_waiting` 이벤트와 `hflow status`의 "배정 대기"로 보인다). `crew agents`로 꺼 둔 에이전트는 배정과 비상주 메인 선택에서 빠지고(설정은 배정 때마다 다시 읽는다. 떠 있는 세션은 그대로), 후보가 전부 꺼져 있으면 `ALL_DISABLED`, `agents.json`이 깨져 있으면 `AGENT_SETTINGS`로 기다린다.
   서브를 띄우려다 **빈 패널이 없으면(`NO_SLOT`)** 실패가 아니다: 리스를 되돌리고(`attempt` 그대로) 60→300→600초 간격으로 다시 시도한다. `hflow status`의 "기다리는 중" 줄에 원인과 사용자가 할 일이 보인다.
   **승인·폴더 신뢰 창(`TRUST_PROMPT`·`BLOCKED`)이 뜬 패널은 닫지 않고 남긴다**(닫으면 사람이 누를 수 없다). 데몬은 대신 승인하지 않는다. `hflow status`의 "사람이 눌러야 함" 줄이 어느 패널(`subs` 탭)에서 무엇을 누를지 알려 주고, 사람이 누르면 같은 패널에서 이어 간다. 패널은 반복해서 새로 만들지 않고(작업당·메인당 하나), 남은 패널은 `subs` 탭 4개 안에 든다. 서브는 기다리는 동안 리스 하나(시도 1회)를 쥐고, 사람이 패널을 닫으면 리스를 돌려 시도를 쓰지 않은 것으로 되돌린 뒤 백오프로 다시 시도한다. 데몬이 멈추면(또는 비정상 종료 뒤 재시작하면) 남은 패널을 닫고 리스를 돌려준다: 승인은 그때 다시 한다.
   메인 기동이 막혀도 이벤트를 버리지 않는다.
6. 메인 호출(아래 3절).

데몬이 다시 시작되면(`recover`) 이전 데몬이 남긴 세션을 끝내고(headless는 PID의 **시작 시각**, herdr는 패널의 **에이전트 이름**이 기록과 같을 때만. 확인하지 못하면 건드리지 않는다), 보고 없이 남은 작업과 리스가 만료된 작업을 `TIMEOUT`으로 회수한다. 종료 보고가 있는 작업은 그대로 병합 관문으로 간다.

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

`hflow crew pick`과 같은 순서(순위표 → 사용률 95%·쿨다운 → 가성비)로 고르고, **L1 훅을 강제할 수 없는 호스트(`codex`·`agy`·`opencode`)는 후보에서 뺀다**(`security.md`). 한도 판정은 headless는 **실패로 끝난** 프로세스의 마지막 출력, herdr는 호스트의 한도 문구가 화면 끝에 있고 60초 넘게 화면이 그대로일 때(L2 대기 중 제외)다. 서브가 사용량 한도를 만나면 그 에이전트를 `LIMIT_COOLDOWN`초 쉬게 하고 `TOOL_ERROR`(재시도)로 기록한다. 계정이 여럿이면(`claude-co`·`claude-per`) 다른 계정으로 넘어간다.

### 세션 실행 백엔드

| 백엔드 | 언제 | 특징 |
|---|---|---|
| `herdr` | `HERDR_ENV=1`이면 기본 | herdr 패널에서 실행. 진행이 보인다. 완료는 `CREW-DONE <id>` 표지 또는 패널 종료. **메인·권한 메인**은 표지를 빼먹어도 일한 뒤 `agent_status`가 idle·done으로 `MAIN_DONE_IDLE`초 이어지고 화면이 그대로면 완료로 본다(blocked·상태를 못 읽음·다른 에이전트·일하는 모습을 못 본 경우는 제외, 서브는 쓰지 않음) |
| `headless` | 그 밖 | `claude -p --output-format stream-json`. 출력 줄이 활동. 사용자가 없어도 돈다 |

**확인 상태**: headless는 실제 Claude Code로 전체 흐름을 돌렸다(2차 수정 전 코드). **herdr 백엔드도 실제 herdr·Claude Code(haiku)로 요구 문서 → PLAN → 메인 승인 → EDIT → 병합 → `QUEUE_DRAINED` → 최종 보고까지 돌렸다**(hf-f5, 폴더 신뢰 창 승인 포함. 서브의 지시문·보존 문서 읽기 예외, 메인의 PowerShell 규칙, `agent_status` 완료 판정, 사람 결정 재개, L2 허용 왕복 확인). 아직 실제로 보지 못한 것: 서브의 컨텍스트 80% 인계·90% 종료, 리스 연장이 필요한 긴 세션(시험 세션은 모두 1분 안에 끝났다), 사용량 한도 판정.

**폴더 신뢰 창**(대화형 세션에만 뜬다. `-p`에는 없다): Claude Code는 신뢰를 git 저장소 최상위에 기록하고 worktree는 **원본 저장소의 신뢰를 따른다**(공식 문서 `permissions`). 그래서 계정(`CLAUDE_CONFIG_DIR`)마다 원본 저장소에서 `claude`를 한 번 실행해 승인해 두면 새 worktree에서 창이 뜨지 않는다.

`BACKEND`(`herdr`|`headless`)로 고정할 수 있다. 둘 다 서브에 `HERDR_CREW_ROLE=sub`, `HFLOW_TASK`, `HFLOW_WORKER`, `HFLOW_ROOT`, `HFLOW_DIR`, `HFLOW_PYTHON`, `PYTHONDONTWRITEBYTECODE=1`을 넣고 `HERDR_ENV`는 지운다(옛 herdr-crew의 "너는 메인이다" 훅 문구가 섞이지 않게. 메인도 같다). `--plugin-dir`로 이 플러그인을 로드시켜 L1 훅이 걸리게 한다. 배정 전에 그 계정에서 훅이 실제로 로드되는지 확인한다(`security.md`).

## 3. 비상주 메인 세션(이 절이 "데몬이 띄운 메인"의 절차)

세션 시작 문맥에 "제어 데몬이 이벤트 때문에 띄운 비상주 메인(`HFLOW_ROLE=daemon-main`)"이 있으면 이 절을 따른다. **기억이 없다.** 입력은 지시문 하나다.

**입력(데몬이 넣는다)**: ① 이벤트(묶음) 원문 ② 큐 스냅샷 ③ `decisions.log` 최근 `DECISIONS_TAIL`줄 ④ 상세 자료 **경로**(`detail_log`, 보존된 결정 문서). 상세 자료는 필요할 때만 연다.

**규칙**
- 위임하지 않는다. 판단과 `hflow queue` 호출을 직접 한다(`rules.md`의 "메인은 위임" 규칙은 대화형 모드용이다).
- 큐는 `hflow queue ...`로만 쓴다. DB를 열지 않는다. 다른 `hflow` 명령은 거부된다. 지시문의 명령 문자열 그대로, 한 번에 한 명령만 쓴다(변수·`cd`·`;`·`&&`를 붙이면 권한 규칙에 맞지 않아 거부된다).
- **아무것도 남기지 않고 끝내지 않는다**(`queue` 기록이나 보고서). 남긴 것이 없으면 종료 코드 0이어도 실패로 보고 같은 이벤트를 다시 낸다.
- 내린 판단마다 `queue log "<한 줄>" [--task T-id]`를 남긴다. 다음 메인이 이것을 입력으로 받는다.
- 파일은 보고서 폴더와 저장소의 `.hflow-input/`(새 명세·결정 문서)에만 쓴다. 다른 편집은 거부된다.
- 사용자에게 알릴 내용은 지시문이 알려 준 보고서 파일에 마크다운으로 쓴다. 여러 건은 한 보고로 묶는다. 사용자는 `hflow decide`·`hflow status`로 읽는다.
- 데몬이 컨텍스트 사용률을 실측한다(네가 재지 않는다). `MAIN_LIMIT`(60%)을 넘으면 도구 결과 옆에 `[herdr-flow 컨텍스트 안내]`가 붙는다. 그러면 지금 이벤트만 마무리하고 끝낸다. 이벤트 하나를 끝낼 때마다 `queue ack <event_id>`를 불러 두면, ack하지 않은 이벤트는 데몬이 새 메인에 다시 넘긴다(하나도 ack하지 않으면 첫 이벤트까지만 넘어가서 멈추지 않는다).
- 끝났다는 표지로 화면에 `CREW-DONE <세션 id>` 한 줄을 출력한다(지시문이 알려 준다).
- 판단을 보류하거나 사람에게 넘기는 이벤트(`NEEDS_HUMAN` 등)도 `queue log`와 `queue ack`는 똑같이 부른다. 명령이 거부되면 거부 원문을 보고서에 옮기고, 시도하지 않은 명령을 못 했다고 쓰지 않는다.
- 패널 셸이 PowerShell이라 Bash 대신 PowerShell 도구를 쓸 수 있다. 어느 도구든 지시문의 명령 문자열을 그대로 쓴다(권한 규칙이 두 도구에 모두 걸려 있다).

**이벤트별 처리**

| 이벤트 | 할 일 |
|---|---|
| `DOCUMENT_REGISTERED` | 구역 나눔이 타당한지만 본다. 이상하면 `queue cancel`로 취소하고 문서를 다시 등록하게 한다. |
| `PROPOSALS_PENDING` | 열린 제안을 **모두** `queue accept`(필요하면 `--scope`·`--size`·`--deps`·`--acceptance`·`--edit-spec`로 수정)·`queue reject --reason`. 승인 전에 범위·`acceptance`·명세를 읽는다(서브가 적은 값이다). `acceptance`가 있는 제안은 `--acceptance`로 다시 적거나 `--no-acceptance`. 열린 채 남기면 `MAIN_MAX_RETRY`번까지 다시 올라온다. |
| `FAILED_FATAL` | `error_code`·상세 로그로 판단: 재분할·명세 수정 뒤 `queue requeue`, `queue cancel [--cascade]`, 사람에게 넘기기(`queue human`). `TASK_TOO_LARGE`는 더 잘게 쪼갠다. |
| `DEPENDENCY_FAILED` | 막힌 후속 작업을 본다. 선행을 고쳐 `requeue`하거나, 선행을 `cancel --cascade`로 취소하거나, 후속의 선행을 바꾼다. |
| `NEEDS_HUMAN` | 결정 문서를 읽고 **여러 건을 하나의 보고**로 묶는다(질문·선택지·추천안·막히는 작업). 대신 결정하지 않는다. |
| `HUMAN_DECISION_RECEIVED` | 사용자 결정이 작업의 `human_decision`에 들어 있다. 필요하면 명세·범위를 고치고 `queue requeue <task>`로 되살린다. |
| `PERMISSION_ESCALATED` | `security.md`의 L2 절. `target`이 실행될 원문 전체다. 일회성 허용(`permit <REQ> --once`)만, 확신이 없으면 `deny`, 사람이 정해야 하면 `deny --human`. 결정하지 않고 끝나면 바로 거부된다. 이 이벤트는 **기다리지 않고 따로** 불린다(서브가 최대 `MAIN_PERMISSION_WAIT`초 동기로 기다린다). 빨리 끝낸다. |
| `GATE_STUCK` | 병합 관문이 작업 탓이 아닌 이유로 계속 보류된다. 원인(`gate_deferred` 이벤트의 `reason`: `INTEGRATION_DIRTY`·`INTEGRATION_BUSY`·`LOCK_BUSY`·`SANDBOX_UNAVAILABLE`(컨테이너 격리를 켰는데 쓸 수 없음)…)을 사용자에게 알리고 조치를 요청한다. 격리 설정은 사용자의 몫이다(네가 `CONTAINER_STRICT`를 바꾸지 않는다). |
| `QUEUE_DRAINED` | 실행 가능·진행 중인 작업이 없다(메인이 아직 결정할 수 있는 열린 제안이 있으면 내지 않는다. 다시 올리기를 다 쓴 제안은 막지 않고 이벤트의 `proposals_unhandled`에 실린다. `hflow status`의 "처리되지 않은 제안"에도 남으니 `queue accept`·`reject`로 처리한다). 최종 보고서에 처리되지 않은 제안도 적는다: 완료·취소·미해결(`NEEDS_HUMAN`·`FAILED_FATAL`) 항목과 다음에 사용자가 할 일. |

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
| `MAIN_MAX_RETRY` | 3 | 메인 호출이 이만큼 연달아 실패하면 그 묶음을 포기하고 `main_failed`를 기록. 권한 요청은 요청마다 따로 세고 다 쓰면 거부한다(다른 이벤트는 버리지 않는다). 남긴 제안을 다시 올리는 횟수이기도 하다 |
| `MAX_REQUEUES` | 3 | 메인이 같은 실패 작업을 사람 결정 없이 다시 등록할 수 있는 횟수 |
| `MAIN_RUN_LIMIT` | 1800 | 메인 세션 한 번의 최대 실행 시간(초) |
| `MAIN_DONE_IDLE` | 30 | herdr 메인·권한 메인 패널이 일한 뒤 `agent_status`가 idle·done으로 이만큼(초) 이어지고 화면도 그대로면 `CREW-DONE` 없이도 끝난 것으로 본다(3절) |
| `DECISIONS_TAIL` | 20 | 메인 입력에 넣는 `decisions.log` 줄 수 |
| `GUARD_CHECK_TTL` | 300 | L1 훅 배정 전 점검 결과 재사용 시간(초) |
| `LIMIT_COOLDOWN` | 3600 | 사용량 한도를 만난 에이전트를 쉬게 하는 시간(초) |
| `PLAN_SECTION_CHARS` | 12000 | `hflow start`가 나누는 구역 하나의 최대 글자 수 |
| `GATE_WORKERS` | 2 | 병합 관문을 동시에 돌리는 스레드 수 |
| `BACKEND` | (비움 → 자동) | `herdr` 또는 `headless` |
| `HEADLESS_COMMAND` | (비움) | headless가 실행할 명령. JSON 배열 권장(시험·특수 설치용) |
| `STALE_CATALOG` | `block` | 카탈로그가 168시간 넘게 갱신 안 됐을 때 `block`(배정을 기다림) 또는 `allow` |

6단계 추가분(컨텍스트 측정·컨테이너):

| 이름 | 기본 | 뜻 |
|---|---|---|
| `CONTEXT_LIMIT` | 200000 | 모델 컨텍스트 한도(토큰). 사용률의 분모. 1M 컨텍스트 모델은 `CONTEXT_LIMITS`로 따로 정한다 |
| `CONTEXT_LIMITS` | (비움) | 모델별 한도. JSON 객체 `{"모델 이름 조각": 토큰 수}`. 모델 이름에 조각이 들어 있는 첫 항목이 `CONTEXT_LIMIT`보다 우선 |
| `CONTEXT_FIRST_READ` | 120 | 세션을 띄운 뒤 이 시간(초) 안에 토큰 실측값이 없으면 "측정 불가"로 기록한다 |
| `CONTAINER` | (비움 = 꺼짐) | `auto`·`docker`·`podman`이면 병합 관문의 `acceptance`를 컨테이너에서 돌린다(선택 기능, `security.md` "L0 컨테이너") |
| `CONTAINER_STRICT` | `yes` | `yes`: 켰는데 런타임을 쓸 수 없으면 관문을 보류한다(`SANDBOX_UNAVAILABLE`, 비격리로 내려가지 않는다). `no`: 호스트에서 돌리고 기록·`status`에 표시 |
| `CONTAINER_IMAGE` | (비움) | 미리 받아 둔 이미지. 이미지는 내려받지 않는다(`--pull never`) |
| `CONTAINER_NETWORK` | `none` | `none`은 네트워크 차단. 다른 값은 사용자가 만든 네트워크 이름(호스트 단위 허용 목록은 강제하지 못한다) |
| `CONTAINER_CPUS` | 2 | CPU 제한(코어 수) |
| `CONTAINER_MEMORY` | 2g | 메모리 제한(스왑 포함) |
| `CONTAINER_PIDS` | 512 | 프로세스 수 제한 |

## 6. 알려진 한계

- 메인은 `dontAsk` 모드에서 읽기, `hflow queue`, 보고서·`.hflow-input/` 편집만 쓴다(`security.md`). herdr 패널 메인에도 같은 인자를 주고, 폴더 신뢰·권한 창에서 멈추면 데몬은 대기하며 `status`에 할 일을 보인다(자동 승인하지 않는다).
- 화면 글자로 보는 한도·신뢰 창 판정은 호스트 문구가 바뀌면 빗나간다. herdr 백엔드의 긴 세션(리스 연장·컨텍스트 인계)은 실제로 확인하지 못했다(2절).
- 데몬은 시작할 때 저장소 경로를 실제 경로로 푼다(Windows `C:\Users`가 `D:\Users`로 가는 링크 등). Claude Code의 `Edit(...)` 규칙은 경로를 글자로 견주고 링크 표기의 파일 쓰기는 푼 경로의 규칙에도 맞지 않아서, 지시문의 경로와 규칙이 같은 표기여야 메인의 보고서·명세 쓰기가 통과한다.
- 컨텍스트 측정은 claude 세션만 된다(아래 7절). 측정할 수 없는 세션은 60/80/90%가 집행되지 않고 `IDLE_TIMEOUT`·`MAIN_RUN_LIMIT`·리스 만료로만 멈춤을 잡는다.
- 컨테이너(L0)는 **병합 관문의 `acceptance`만** 가둔다. 서브·메인 세션을 컨테이너에서 띄우는 기능은 만들지 않았다(이유는 `security.md`).
- 데몬이 죽으면 살아 있던 headless 자식은 출력 파이프가 끊겨 같이 끝난다. herdr 패널은 남을 수 있고, 다음 `start`의 복구가 같은 에이전트 이름이 확인되는 패널만 닫는다.

## 7. 컨텍스트 측정·집행(설계서 5장)

데몬이 매 바퀴 세션의 토큰 실측값으로 `사용률 = 마지막 요청의 입력 토큰(입력+캐시 생성+캐시 읽기) / 모델 한도`를 구해 `sessions.peak_ctx_pct`(최고값, 낮아지지 않음)·`input_tokens`에 적는다. LLM에게 묻지 않는다.

| 백엔드 | 실측 출처 |
|---|---|
| headless | `claude -p --output-format stream-json`의 `assistant` 줄의 `message.usage`(서브에이전트 줄은 제외) |
| herdr(claude 패널) | 세션 transcript(JSONL)의 마지막 `assistant` 줄. 경로는 L1 훅이 받은 `transcript_path`를 `<큐 폴더>/runs/<세션 id>/transcript.path`에 남긴 것이다(서브 첫 도구 호출 때부터 읽힌다) |
| 그 밖의 호스트(codex·agy…) | 측정 불가. `context_unmeasured` 이벤트를 한 번 남기고 `hflow status`의 세션 줄에 `컨텍스트 측정 불가(사유)`가 보인다. 이 세션에는 60/80/90%가 집행되지 않는다 |

| 사용률 | 서브 | 메인 |
|---|---|---|
| `SUB_SOFT_LIMIT`/`MAIN_LIMIT` 60% | `context_soft` 이벤트 기록만(세션당 작업 1개라 사실상 기록용) | 훅이 마무리 안내를 붙인다. 메인은 `queue ack`한 이벤트까지만 소비된다(`main_partial` 이벤트) |
| `SUB_HARD_LIMIT` 80% | 훅이 **인계 안내**를 붙인다(`context_handoff_requested`). 서브가 `.hflow/handoff/<id>.md`를 쓰고 `queue handoff`로 끝내면 `CONTEXT_HANDOFF` → 같은 worktree에서 새 세션이 이어서 한다(`attempt` 그대로). 인계가 `MAX_HANDOFFS`(2)를 넘으면 `TASK_TOO_LARGE`(`FAILED_FATAL`)로 메인이 더 잘게 나눈다 | - |
| `SUB_KILL_LIMIT` 90% | 데몬이 강제 종료(`context_killed`) → `CONTEXT_KILLED`(재시도), worktree는 `<작업>.kept-N`으로 보존, 재시도는 새 worktree에서 시작(시도 횟수를 쓴다) | - |

- **안내는 훅 응답으로 넣는다**(`hookSpecificOutput.additionalContext`, 공식 문서: PreToolUse에서는 도구 결과 옆에 시스템 알림으로 들어간다). 그래서 herdr·headless에서 같다. 데몬이 세션 폴더에 `notice.json`을 쓰면 L1 훅이 다음 도구 호출부터 최대 3번 붙인다(막은 호출에는 붙이지 않는다). 도구를 한 번도 안 쓰고 오래 생각하는 세션에는 닿지 않는다 — 그 경우의 백스톱이 90% 강제 종료다.
- 인계 지시를 받은 서브가 L1 때문에 막히지 않는다: `.hflow/` 아래 쓰기와 서브용 `queue handoff`는 자동 허용이고(시험으로 고정), 데몬은 보고하지 않은 서브에만 지시·강제 종료를 한다(이미 `finish`한 세션은 건드리지 않는다).
- 인계·실패 보고를 낸 앞 세션이 아직 끝나는 중이면(`REPORT_GRACE` 안) 같은 작업의 새 세션을 띄우지 않는다. 같은 worktree에 둘이 겹치지 않게 한다.
- 임계값은 출발값이다(설계서 5.4). `peak_ctx_pct` 구간별 재시도율 집계(5.3·5.4)는 만들지 않았다. `sessions` 표에서 직접 집계할 수 있다.

