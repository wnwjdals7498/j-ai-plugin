# Linear·GitLab 연결 1단계: 중립 규격과 Plane·Gitea 이전 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 동작을 바꾸지 않고, 공통 코드가 Plane·Gitea의 응답 모양과 예외를 모르도록 forge-ledger를 중립 규격 위로 옮긴다.

**Architecture:** 공통 코드(`work`, `flows`, `check`, `migrate_apply`, 허브, CLI)는 중립 예외·데이터·`Protocol`만 쓴다. Plane 전용 처리(HTML, 상태 그룹, 원천 표식, 해시 입력)는 새 Plane 어댑터 모듈이 맡고, `PlaneClient`·`PlaneLike`는 그 안의 원시 클라이언트로 남는다. 먼저 바꾸기 전 동작을 기준값 시험으로 고정하고, 그 뒤에 한 영역씩 옮긴다.

**Tech Stack:** Python 3.9+ 표준 라이브러리, `unittest`, SQLite, 로컬 HTTP 가짜 서버(`tests/fakes.py`, `tests/hub_fakes.py`)

**Spec:** `forge-ledger/docs/superpowers/specs/2026-12-01-linear-gitlab-adapters-design.md` (6절, 7.2절, 8.5절, 9절 1단계). 실행자는 계획과 설계 문서를 함께 읽는다.

**범위:** 이 계획은 설계 문서 9절의 **1단계만** 다룬다. 2~4단계(프로필·저장 방식·훅 정책, GitLab, Linear)의 계획은 1단계가 병합된 뒤 따로 쓴다.

**실행 방식:** subagent-driven(herdr 서브 세션). 작업 하나를 서브 세션 하나가 맡는다. 제목에 `[메인 실행]`이 붙은 작업은 자격 증명이 필요하므로 메인 세션이 실행한다.

**경로 표기:** 따로 적지 않으면 모든 경로와 명령의 기준 폴더는 `forge-ledger/`다. `L/` = `plugins/forge-ledger/ledger/`. `L/`은 설명 글과 파일 목록에서만 쓰는 약칭이다. **셸에 넣는 명령에는 실제 경로를 적는다.**

**검색 확인:** 검색 확인은 `grep …; echo "grep rc=$?"` 꼴이다. 통과는 출력 없이 `rc=1`(일치 없음)이며 `rc=0`은 일치가 있어 실패, `rc=2`는 파일 경로 오류라 실패다. 줄 번호는 이 계획을 시작할 때(`master` `a7bb453`의 코드)의 것이다. 앞 작업이 파일을 고친 뒤에는 함수 이름으로 찾는다.

## Global Constraints

설계 문서에서 그대로 옮긴 요구다. 모든 작업에 적용한다.

- 외부 패키지를 더하지 않는다. Python 표준 라이브러리만 쓴다. 검사·시험은 Python 3.9와 3.10~3.13 매트릭스에서 통과해야 한다.
- `ruff`(줄 길이 120), `mypy --strict`(`ledger`, `hooks`, `ci`)를 통과한다. 커버리지 하한 81%.
- "Plane·Gitea 사용자에게 명령 출력, 종료 코드, Plane에 쓰는 내용, `ledger.yml` 모양이 달라진다"는 실패다.
- **허용하는 시험 수정:** "가짜 객체를 어댑터로 감싸기, 바꾼 내부 이름·시그니처, `DictSource`의 새 원천 규격(`T/fakes.py:43-65`), 허브 DB 스키마와 DB 안의 소스·엔터티 이름."
- **바꾸면 안 되는 기대값:** "사용자에게 보이는 문구, JSON 출력의 키, 종료 코드, Plane에 보내는 쓰기 요청의 순서와 본문, 이전 해시. 명령별 Plane 호출 횟수는 늘지 않는다."
- **허용하는 동작 변화는 하나다.** "`ledger.yml`이 있는데 읽을 수 없으면 `work`도 설정 오류가 된다."
- 저장 데이터: 이전 해시의 입력은 바이트까지 같아야 한다. `Entry`에 필드를 더하지 않는다. `history.md` 헤더 문구와 `plane:KEY-N@시각` 형식을 바꾸지 않는다. Plane+Gitea의 `render_config` 출력은 바이트까지 같다.
- `PlaneClient`의 메서드와 `PlaneLike`는 고치지 않는다(D62). 예외 클래스의 부모를 바꾸는 것은 6.1절이 요구한다.
- 종료 코드: 1 입력·규칙·설정, 2 그 밖의 `ServiceError`, 3 `ConflictError`·이전 충돌, 4 노출 패턴, 5 `UnsupportedError`.
- Plane 어댑터는 `checks_revision = False`다. `work start`의 재판정·착수 취소(D78)와 `RecordStore`(6.10절), 프로필, Linear·GitLab 코드는 이 계획에서 만들지 않는다.
- 이 저장소는 공개 저장소다. IP, 접속 주소, 토큰, 계정, 회사 이름은 코드·문서·시험·고정 자료·커밋 메시지에 넣지 않는다. 검사를 끄거나 예외를 더하지 않는다.
- push·배포는 하지 않는다.
- `tests/test_baseline.py`, `tests/baseline_clock.py`, `tests/baseline/`은 **Task 1 뒤에 고치지 않는다.** 기준값 시험이 실패하면 코드를 고친다. 기준값 자체가 틀렸다고 판단하면 고치지 말고 메인에게 보고한다.

**공통 확인** (코드를 바꾸는 모든 작업의 커밋 전후에 실행한다)

| 이름 | 명령 | 통과 |
|---|---|---|
| 전체 시험 | `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest discover -s tests -t .` | 마지막 줄 `OK` (시작 시점 764개) |
| 기준값 불변 | `git diff --quiet "$(git log --format=%H --grep='1단계 기준값 시험' -1)" -- tests/test_baseline.py tests/baseline_clock.py tests/baseline` | 종료 코드 0 (Task 2부터) |
| 정적 검사 | 커밋한 뒤 `bash scripts/ci-local.sh lint` | `lint` 통과. 커밋한 `HEAD`만 검사한다. 실패하면 고쳐서 커밋을 더한다 |

한 시험 파일만 돌릴 때: `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.<모듈> -v`

## Review Focus

설계가 암시하지만 아래 시험을 일부러 넣지 않으면 어느 작업도 건드리지 않는 입력이다. 가능성이 높은 순서이며, 각 줄의 시험은 적힌 작업에 들어 있다.

1. **Plane 웹 편집기가 고친 댓글·설명**(속성 붙은 태그, `<br/>`, `&nbsp;`, 앞의 빈 문단) → 작업 기록의 첫 줄과 `차단:` 키를 지금과 똑같이 읽는다. (Task 6)
2. **`state`·`labels`·`assignees`가 `null`이거나, 목록에 없는 상태 id를 가진 항목** → `next`와 `work`가 예외 없이 지금과 같게 동작한다(알 수 없는 상태의 항목은 `next`에 안 나온다). (Task 6)
3. **옛 코드가 이전 도중에 멈추며 남긴 `applied.json`**(`remote_updated_at`이 빈 항목) → 새 코드로 다시 실행하면 충돌이나 중복 없이 이어 쓴다. 예약만 한 댓글도 같다. (Task 14·15)
4. **UTF-8이 아니거나 읽을 권한이 없는 `ledger.yml`** → `work`가 요청을 하나도 보내지 않고 종료 코드 1로 끝나며 traceback이 나오지 않는다. (Task 5)
5. **`-wal`·`-shm` 파일이 남은 옛 허브 DB** → DB를 다시 만들고 등록 목록은 남는다. (Task 18)

## 파일 구조

| 파일 | 책임 | 작업 |
|---|---|---|
| `L/errors.py` (새) | 도구 중립 예외 | 4 |
| `L/adapters.py` | 중립 데이터와 `WorkTracker`·`PmAdapter`·`ForgeAdapter`·`WorklogStore` | 6, 7, 9, 19 |
| `L/documents.py` (새) | 계획서의 중립 구조와 `UnitDocSource`·`DocumentStore`·`PlanAdmin` | 10, 11 |
| `L/migration_target.py` (새) | 이전 대상의 중립 데이터와 `DecisionCodec`·`MigrationTarget` | 12, 13 |
| `L/plane_tracker.py` (새) | `WorkTracker`의 Plane 구현, 상태 선택 | 6, 8 |
| `L/plane_documents.py` (새) | Plane HTML ↔ 구조, `DocumentStore`·`PlanAdmin` 구현 | 10, 11 |
| `L/plane_migration.py` (새) | `DecisionCodec`·`MigrationTarget`의 Plane 구현(해시 입력 포함) | 12~15 |
| `L/factory.py` (새) | 클라이언트·어댑터를 만드는 한곳 | 17 |
| `L/work.py`, `L/flows.py`, `L/check.py`, `L/migrate_apply.py` | 공통 흐름. 도구 모양을 걷어 낸다 | 7~16 |
| `L/hubstore.py`, `L/hubsync.py`, `L/hubview.py` | 허브 DB·코드 이름 중립화 | 18, 19 |
| `tests/test_baseline.py`, `tests/baseline_clock.py`, `tests/baseline/` (새) | 바꾸기 전 동작의 기준값 | 1 |
| `tests/fixtures_replay.py`, `tests/fixtures/plane_real/` (새) | 실제 Plane 응답의 고정 자료와 재생 | 2, 3 |
| `tests/contract/` (새) | 구현마다 같은 시나리오를 돌리는 계약 시험 | 20 |

작업 순서: 1 → 2 → **3(메인 실행, 4보다 먼저 끝낸다)** → 4 → 5 → 6 → 7 → 8 → 9 → 10 → 11 → 12 → 13 → 14 → 15 → 16 → 17 → 18 → 19 → 20 → 21 → **22(메인 실행)**. 모든 작업은 전체 시험과 기준값이 통과한 상태로 끝난다.

---

### Task 1: 바꾸기 전 동작을 고정하는 기준값 시험

**Files:**
- Create: `tests/test_baseline.py`, `tests/baseline_clock.py`, `tests/baseline/*.txt`, `tests/baseline/input/`
- Modify: `tests/fakes.py:94-441` (`FakePlaneServer`)

**Interfaces:**
- Consumes: 지금 코드의 공개 진입점만. `ledger.cli.main(argv, env)`, `hooks/session_start.py`의 `main()`, `ledger.hubstore.HubStore(state_dir)`, `ledger.hubview.health(store, now)`·`worklog_view(store, from_, to, user)`.
- Produces: `FakePlaneServer(stable_ids: bool = False)`, `python3.9 -m tests.baseline_clock`(시계를 바꿔 기준값을 다시 돌리는 실행기). 이후 작업은 이 시험을 **고치지 않고** 통과해야 한다.

이 시험은 리팩터링 내내 그대로여야 하므로 위 진입점 말고는 `ledger`의 어떤 이름도 import하거나 patch하지 않는다.

`stable_ids=True`가 필요한 이유: 지금 가짜 서버는 새 id를 `len(self.requests)`(읽기 포함)로 매긴다(`tests/fakes.py`의 `seq = len(owner.requests)`). 읽기 호출이 하나만 줄어도 라벨 id가 밀려 이전 해시 기준값이 깨진다. `True`면 `seq`를 **GET이 아닌 요청 수**로 한다. 기본값 `False`의 동작은 그대로다.

**비교 규칙**
- `assert_golden(name: str, text: str)`: `tests/baseline/<name>.txt`와 같아야 한다. 환경 변수 `FORGE_BASELINE_UPDATE=1`이면 파일을 쓴다. 파일이 없고 갱신 모드가 아니면 실패다.
- `assert_requests(name: str, requests, ids: IdMap)`: 요청 줄마다 **`normalize(줄, ids)`를 적용한 뒤** 비교한다(경로·query·본문 모두). 요청 한 건은 `"<METHOD> <path와 query> <본문 JSON 또는 ->"` 한 줄이다. 본문은 키 순서를 보존한다(`json.dumps(..., ensure_ascii=False)`, 정렬하지 않음). ① GET이 아닌 줄의 목록은 기준값과 **정확히 같다** ② 전체 줄 목록은 기준값 전체 목록의 **부분 수열**이다(읽기가 줄 수는 있어도 늘거나 순서가 바뀔 수 없다).

**결정적 실행:** `ledger log add`는 현재 폴더에서 저장소 이름을 얻으므로 시험용 저장소로 `os.chdir`한다(끝나면 되돌린다). 고정 입력의 날짜는 모두 2026-11-30 이전으로 둔다(`<TODAY>` 치환과 겹치지 않게). 환경 `TZ=UTC`(설정 뒤 `time.tzset()`), `HOME`·`XDG_*`·`FORGE_LEDGER_STATE_DIR`는 임시 폴더, `GIT_CONFIG_NOSYSTEM=1`. patch는 표준 라이브러리만: `socket.gethostname` → `"basehost"`, `secrets.token_hex` → `"abcd"`(결정 ID), 훅 실행 때 `subprocess.Popen`. `FORGE_LEDGER_WORKLOG_HOST=basehost`.

**ID 대응표(`IdMap`).** 일지 id는 실행마다 새로 생긴다(`L/worklog.py:83`). 하나의 이름으로 뭉개면 두 기록의 연결이 뒤바뀌어도 통과하므로, **원문 id마다 `<ID1>`, `<ID2>`를 하나씩** 준다. 번호는 로컬 `worklog/*.jsonl`의 기록 순서(만든 순서)다. 시나리오마다 `IdMap.from_local_log(state_dir)`로 한 번 만들고 **같은 대응표**를 stdout·stderr, 요청 경로·본문, 로컬 jsonl에 쓴다. 전체 32자리는 `<ID1>`, 출력에 보이는 앞 8자리(`log add`의 `기록: …`)는 `<ID1:8>`이 된다. 치환 뒤에도 대응표에 없는 32자리 16진수가 남으면 시험은 실패한다(시험이 값을 직접 정해 심은 id는 32자리가 아닌 글자로 둔다).

**정규화**(`normalize(text: str, ids: IdMap) -> str`, 치환 순서대로)

| 대상 | 바꿀 값 |
|---|---|
| 가짜 서버의 base URL, 임시 폴더 경로 | `<PLANE>`, `<GITEA>`, `<TMP>` |
| 일지 id(32자리와 앞 8자리) | `ids`의 `<IDn>`, `<IDn:8>` |
| 지금 시각 `\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00` 중 고정 입력이 아닌 것 | `<NOW>` |
| 오늘 날짜(`date.today().isoformat()`)와 `D-` 뒤의 오늘 `yymmdd` | `<TODAY>`, `D-<YMD>` |
| 독립된 시·분 `(?<![\d:T+-])\d{2}:\d{2}(?![\d:])`(시간대 `+00:00`·`-05:00`은 대상이 아니다. `-` 바로 뒤의 시·분은 바꾸지 않는다) 중 `FIXED_TIMES`에 없는 것 | `<HM>` |
| 독립된 연·월 `(?<![\d-])\d{4}-(0[1-9]\|1[0-2])(?!-?\d)` 중 `FIXED_MONTHS`에 없는 것(항목 이름 `테스트 2026-11`, `external_id`의 `user-1/2026-11`, 로컬 파일명 `2026-11.jsonl` 포함) | `<YM>` |
| `head=[0-9a-f]{7}` | `head=<HEAD>` |
| `\d+분 전` | `<N>분 전` |

`FIXED_TIMES`·`FIXED_MONTHS`·고정 시각은 시험이 입력으로 준 값(아래 `--at`)의 목록이다. 고정 값은 바꾸지 않으므로 시각이나 월을 잘못 만드는 회귀가 드러난다.

허브 출력에는 `normalize_hub(text, ids)`를 더 적용한다: `...Z` 시각 → `<TS>`, `"duration_ms": \d+` → `0`, `\d+일` → `<N>일`, `"(gate_days|oldest_days)": -?\d+` → `<N>`. 가짜 서버의 시각(`Z`)과 매니페스트의 시각은 값이 고정이라 `normalize`에서는 바꾸지 않는다.

**날짜에 좌우되는 동작을 없앤다.** ① `log add`는 모두 `--at 2026-11-20T09:05:00+00:00`, 둘째는 `--at 2026-11-20T09:06:00+00:00`을 준다. ② `log show`는 `--date 2026-11-20`과 `--all --from 2026-11-01 --to 2026-11-30`으로만 부른다. ③ 허브 `sync`는 부를 때마다 앞서 상태 폴더의 `hub-worklog.json`을 지워 항상 전체 수집이 되게 한다(최근 수집은 "이번 달과 지난달"만 읽어, 다음 달에 돌리면 Plane 호출 수가 달라진다).

**시계 바꾸기(`tests/baseline_clock.py`).** `logcli.run_log`는 `now=datetime.now`를 import할 때 잡으므로(`L/logcli.py:160`) 시계는 **`ledger`를 import하기 전에** 바꾼다. 이 모듈은 환경 변수 `FORGE_BASELINE_NOW`(ISO, UTC)를 읽어 표준 라이브러리 `datetime.datetime`·`datetime.date`를 하위 클래스로 바꾼 뒤(`now()`·`today()`만 덮고, `isinstance`가 깨지지 않게 메타클래스의 `__instancecheck__`를 원래 클래스로 넘긴다) `unittest.main(module="tests.test_baseline")`을 실행한다. `ledger`의 이름은 건드리지 않는다.

- [ ] **Step 1: `FakePlaneServer(stable_ids=...)`를 넣고 기존 시험이 통과하는지 본다**

Run: 전체 시험. Expected: `OK`, 764개.

- [ ] **Step 2: 시나리오 9개와 비교 도구 검사 2개를 작성한다**

각 시나리오는 명령마다 `(종료 코드, 정규화한 stdout, 정규화한 stderr)`를 한 파일로, 요청 목록을 다른 파일로 남긴다. 가짜 서버의 상태 목록은 비어 있으므로 `init` 뒤에 `server.states[<프로젝트 id>]`에 다섯 상태(id `st-<group>`, group `backlog, unstarted, started, completed, cancelled`)를 직접 넣는다. 시험용 작업 항목도 `server.items`에 직접 넣는다.

| 시험 메서드 | 내용 | 파일에 담는 것 |
|---|---|---|
| `test_init_plan_decide` | `init` → `plan new "앱 첫 출시" --key APP` → `plan get APP PRD1` → `plan put APP PRD1 --from <파일>` → `plan check --project APP`, `--json` → `decide "첫 결정" --project APP --body-file <파일>` | 출력, 요청, `ledger.yml`, `history.md` |
| `test_plan_check_corpus` | `tests/baseline/input/check_corpus.json`의 사례마다 해당 컨테이너 항목의 `description_html`을 바꾸고 `plan check --project APP --json` | 사례 이름별 JSON 출력 |
| `test_work_cycle` | 커밋이 하나 있는 git 저장소에서 `work start` → `note` → `verify --exit 0 --limits x` → `end --pause` → `start` → `end --done --unverified y` → 새 항목 `start` → `end --fail --cause a --fix b` → 새 항목 `start` → `end --skip --reason c`. 상태 라벨이 아닌 라벨 하나를 미리 단 항목을 포함한다. `note`의 `--did`에는 `"`, `'`, `<`, `&`를 모두 넣는다. 거부 사례: 다른 담당자의 최근 착수가 있는 항목 `start`, 착수 없이 `end`. 점유 거부에 쓰는 댓글 시각은 시험의 `datetime.now(timezone.utc)`에서 10분을 뺀 값으로 심는다 | 출력, 요청 |
| `test_next` | 항목 구성: 진행 중(인계 2개), 착수 가능 3개, `paused` 라벨, `blocked` 라벨, 자식이 있는 부모, 설명 첫 줄 `차단: pmt:x, pmt:y`(x는 완료된 `forge-ledger-pmt` 항목, y는 없음), `차단: pmt:x`, 완료 항목. `history.md`의 결정 4개, `facts.md`의 사실 4개. `ledger next` | 출력, 요청 |
| `test_worklog` | `log init` → `log add --at <고정 1> "한 일\n둘째 줄 <b> & ```"` → `log add --at <고정 2> --item SAMPM-1 "x"` → `log sync` → `log show --date 2026-11-20` → `log show --all --from 2026-11-01 --to 2026-11-30` | 출력, 요청, 로컬 `worklog/`의 파일 이름 목록과 jsonl 내용(정규화) |
| `test_migrate` | 브랜치 `migrate/demo`. `tests/baseline/input/manifest.json`은 `tests/test_migrate_apply_plane.py`의 `_full_manifest()`에 `test_migrate_apply_git.py`의 결정 3개(`replaced_by` 포함)·사실 2개·resource 1개를 합친 것. `migrate preview` → `apply` → `apply` → 한 항목의 `description_html`을 바꿔 `preview` | 출력, 요청, `applied.json`(`applied_at` 키 제거. **`digest`는 정규화 없이 그대로**), `.ledger/`의 `project.md`·`history.md`·`facts.md` |
| `test_hub` | `FakeGiteaServer`(이슈 2, PR 2개 중 초안 1, 실패·성공 실행)와 cycle이 있는 Plane. origin이 `https://example.invalid/o/n.git`인 저장소에서 `sync --repo` → `status` → `status --json` → `health()` → `worklog_view()`. 이어서 `ledger.yml`을 지우고 `sync` | 출력, stderr의 JSON 로그, 두 함수의 JSON, 요청 |
| `test_session_start` | ① 허브에 없는 `.ledger` 저장소 + Plane 토큰(`next` 요약 포함) ② 허브에 동기화한 저장소 ③ `.ledger`가 없는 저장소 | 표준 출력 |
| `test_error_precedence` | `work`를 **뺀** 명령(`next`, `init`, `plan check`, `plan get APP PRD1`, `decide`, `migrate preview`)을 두 조건에서 실행한다. (a) `ledger.yml`이 깨졌고(`init`은 파일이 이미 있는 상태) Plane 환경 변수가 없음 (b) 같은 파일이고 환경 변수는 있음 | 명령·조건별 종료 코드, stderr, 요청(지금의 오류 우선순위. 예: (a)는 `설정 없음: FORGE_LEDGER_PLANE_URL`이 먼저다) |

`check_corpus.json`의 사례(각각 `{"name", "container", "html"}`). 각 규칙마다 통과 하나와 실패 하나를 만든다: PRD1(필드 표, 진행 상태 값 오류), PRD2(`th` 머리에 `확인 방법`이 있는 표 / `th`는 있으나 그 이름이 없는 표 / 머리 없는 표 / `<table>` 없이 `<tr>`만 / 빈 칸), PRD4(`고르지 않은 안` 뒤가 빈 것과 있는 것), PRD5, PRD8, PRD9(`<li>` 없음), IMPL7, `해당 없음: 이유`(허용 문서와 불가 문서), `{{` 자리표시자, 본문 글에 `&lt;b&gt;`가 든 것, 같은 코드의 `<h2>`가 두 번 있는 것, 표 밖에 남은 `<tr>`이 있는 PRD1·PRD5, 절 밖에 비밀값 패턴이 든 것(패턴 문자열은 시험 코드에서 조각을 이어 만든다).

비교 도구 검사도 `test_baseline.py`에 상시 시험으로 둔다.

① `test_id_mapping_detects_swapped_links`: `test_worklog` 시나리오의 **정규화 전** 요청에서 두 일지 id를 서로 바꾼 사본을 만들어 `assert_requests`에 넘기면 `AssertionError`가 나야 한다(같은 대응표를 쓴다). 기준값 파일을 읽는 시험이므로 `FORGE_BASELINE_UPDATE=1`이면 `skipTest`한다(갱신 모드에서는 바꾼 사본이 기준값을 덮어쓴다).

② `test_normalize_keeps_offsets_and_fixed_times`: 시간대와 고정 시각은 남고 그 밖의 시·분은 바뀐다. `FIXED_TIMES`에는 `09:05`가 있고 `09:30`은 없다. `self.empty_state_dir`는 기록이 없는 임시 상태 폴더다.

```python
def test_normalize_keeps_offsets_and_fixed_times(self):
    ids = IdMap.from_local_log(self.empty_state_dir)
    for sample, expected in (
        ("x +09:00", "x +09:00"),                                      # 양수 시간대
        ("x -05:00", "x -05:00"),                                      # 음수 시간대
        ("2026-01-01T09:30:00+09:00", "2026-01-01T09:30:00+09:00"),
        ("2026-01-01T09:30:00-05:00", "2026-01-01T09:30:00-05:00"),
        ("at 09:05 done", "at 09:05 done"),                            # 고정 HH:MM
        ("at 09:30 done", "at <HM> done"),                             # 일반 HH:MM
    ):
        with self.subTest(sample=sample):
            self.assertEqual(normalize(sample, ids), expected)
```

- [ ] **Step 3: 기준값을 만들고 두 번 확인한다**

Run: `FORGE_BASELINE_UPDATE=1 PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_baseline -v`, 이어서 갱신 변수 없이 두 번.
Expected: 갱신 실행은 11개 `OK (skipped=1)`(Step 2의 ①만 건너뛴다). 갱신 변수 없는 실행은 11개(시나리오 9개와 비교 도구 검사 2개)가 두 번 모두 건너뜀 없이 `OK`. 한 번이라도 다르면 정규화나 patch를 고치고 다시 만든다.

- [ ] **Step 3-1: 분·월 경계를 넘겨 다시 돌린다** — 갱신 변수 없이, 한 번에 하나씩:

```bash
for moment in 2027-01-31T23:59:59+00:00 2027-02-01T00:00:00+00:00 2027-12-31T23:59:59+00:00; do
  TZ=UTC FORGE_BASELINE_NOW=$moment PYTHONDONTWRITEBYTECODE=1 python3.9 -m tests.baseline_clock || echo "FAIL $moment"
done
```

Expected: 세 번 모두 `OK`이고 `FAIL` 줄이 없다. 분, 날짜, 월, 연도가 바뀌어도 같은 기준값이어야 한다.

- [ ] **Step 4: 기준값이 바뀜을 잡는지 확인한다**

`plugins/forge-ledger/ledger/work.py`의 `_post`에서 `quote=False`를 잠시 `quote=True`로 바꿔 돌린다. Expected: `test_work_cycle` 실패. 되돌린다(`git diff --quiet -- plugins/forge-ledger/ledger`의 종료 코드 0).

- [ ] **Step 5: 전체 시험, 노출 검사, 커밋**

Run: 전체 시험(`OK`), `git add tests/ && python3 ci/scan_exposure.py --staged`(`노출 없음`).

```bash
git commit -m "test(baseline): 1단계 기준값 시험"
```

---

### Task 2: 실서버 고정 자료 채집 도구와 재생 도우미

**Files:**
- Create: `tests/fixtures_replay.py`, `tests/e2e/capture_stage1_fixtures.py`, `tests/test_capture_fixtures.py`

**Interfaces:**
- Consumes: `PlaneClient`의 읽기 메서드, 지금의 `work._first_line`, `work.render_next`, `worklog_plane.parse_comment`, `migrate_apply._marker_keys`.
- Produces:
  - `tests.fixtures_replay.require_fixture(case: unittest.TestCase, kind: str) -> tuple[dict, dict]`: 폴더가 없으면 `case.skipTest("고정 자료 없음")`, `kind`가 `expected["missing"]`에 있으면 `case.skipTest(f"missing: {kind}")`, 아니면 두 dict를 돌려준다. 종류는 `work_comments`, `worklog_comments`, `blocked_items`, `attribute_markers`, `visible_markers`다.
  - `tests.fixtures_replay.ReplayPlane(snapshot: dict)`: `list_projects`, `list_items(project_id)`, `list_states(project_id)`, `list_labels(project_id)`, `list_comments(project_id, item_id)`, `get_item(project_id, item_id)`를 `snapshot`에서 돌려주는 읽기 전용 원시 클라이언트. 쓰기 메서드는 없다. Task 6·9·15·19의 고정 자료 시험이 쓴다.
  - `load_snapshot(directory: Path) -> Optional[tuple[dict, dict]]`: `snapshot.json`, `expected.json`. 폴더가 없으면 `None`.
  - `snapshot.json` 키: `projects`, `items{project_id}`, `states{project_id}`, `labels{project_id}`, `comments{item_id}`, `worklog_comments`, `workspace`.
  - `expected.json` 키: `first_lines{comment_id}`, `worklog_entries{comment_id}`(`Entry` 필드 dict 또는 `null`), `marker_keys{comment_id}`(정렬한 목록), `next_text`, `counts{종류: 개수}`, `missing`(개수가 0인 종류 이름 목록). 개수의 뜻: `work_comments`는 첫 줄이 `[착수]`·`[착수 취소]`·`[인계]`·`[검증]`·`[종료]`인 댓글, `worklog_comments`는 `parse_comment`가 읽은 댓글, `blocked_items`는 **착수 가능 후보**(`unstarted`, `paused` 아님) 중 설명 첫 줄이 `차단: `인 항목, `attribute_markers`·`visible_markers`는 각 모양의 표식으로 키가 읽힌 댓글.
  - 도구: `capture(client, *, project_key, codes, worklog_key, month) -> dict`, `sanitize(snapshot: dict) -> dict`, `expectations(snapshot: dict) -> dict`, CLI `--project KEY --item CODE(여러 번) --worklog-project WLOG --worklog-month YYYY-MM [--out DIR]`.

**원본과 중간 산출물은 저장소 밖에만 둔다.** `--out`의 기본값은 `~/.local/state/forge-ledger/fixtures-raw/`다. 도구는 폴더를 0700, 파일을 0600으로 만들고, 경로가 어떤 git 작업 트리 안이면 쓰지 않고 종료 코드 2로 끝낸다(심볼릭 링크를 푼 경로로 판정). 그 폴더에 쓰는 것: `raw.json`(채집 원본, 비교용), `snapshot.json`·`expected.json`(정리본). 저장소로 옮기는 일은 도구가 하지 않는다.

**동작**
- `capture`는 GET만 한다. 고르는 것: `--item`의 항목, 설명 첫 줄이 `차단: `인 `forge-ledger-pmt` 항목 최대 3개(**착수 가능 후보를 먼저**)와 그 줄이 가리키는 항목, 속성 표식과 보이는 표식의 댓글이 각각 있는 항목(있으면 하나씩), 그 항목들의 댓글, 해당 달의 일지 월 항목과 댓글, 상태·라벨 목록.
- `sanitize`는 **허용한 것만 남긴다.** 같은 원문은 같은 대체값이 된다(실행 안에서 대응표 하나).

| 값 | 처리 |
|---|---|
| id, `actor`, `assignees`, `parent`, `state`, 라벨 id | `uid-N` |
| `name`, `title`, `display_name`, 작업 공간 | `이름-N`(사람·저장소·프로젝트 이름 모두). 상태 라벨 이름(`paused`·`failed`·`skipped`·`blocked`)은 그대로 |
| 프로젝트 `identifier`와 항목 코드 접두어 | `FX`, `FY`, … |
| `sequence_id` | 1부터 다시 매긴다 |
| `external_id`, `data-fl-key`, `fl:` 뒤, `차단:` 뒤의 각 키 | `/`로 나눈 조각마다 대응. `pmt:` 접두어는 유지. 월(`YYYY-MM`) 조각은 아래 시각 규칙의 달 `2026-01` |
| **모든 시각**(`created_at`, `updated_at`, 본문과 일지 머리 줄의 ISO 시각) | 가명 시각. 채집한 시각 전체를 정렬해 순위 n번째를 `2026-01-01T00:00:00` + n분으로 바꾼다. 같은 시각은 같게, 순서는 그대로, 시간대는 모두 UTC(원문이 `Z`면 `Z`, 아니면 `+00:00`). 일지의 달, 월 항목 이름과 `external_id`의 달은 `2026-01`로 맞춘다 |
| `group`, `external_source` | 유지(`external_source`는 `forge-ledger-pmt`·`forge-ledger-worklog`만, 그 밖은 대체) |
| HTML 태그 | **고정 허용 목록**(`p br span div ul ol li strong em b i code pre a h1 h2 h3 h4 h5 h6 table thead tbody tr th td blockquote`). 그 밖의 태그 이름은 `span`. 주석과 선언은 버린다 |
| HTML 속성 | **`class`, `data-id`, `data-fl-key`만** 남기고 나머지(`href`·`src`·`title`·`style` 등)는 버린다. `class` 값은 모두 `editor`, `data-id` 값은 `x`, `data-fl-key`는 위 키 대응 |
| HTML 글 조각 | 앞의 구조 표지(`[착수 취소]` `[착수]` `[인계]` `[검증]` `[종료]` `[일지]` `차단:` `fl:` `ref=` `head=` `did:` `next:`)와 공백·`&nbsp;`를 남기고 나머지를 `글`로. `head=` 뒤의 값은 `abcdef0`. 일지 머리 줄의 host·repo·item은 `host-N`·`repo-N`·`ITEM-N`, `auto`·`manual`은 유지 |
| 그 밖의 모든 키 | 버린다 |

- `expectations`는 **정리한** 자료를 `ReplayPlane`에 올려 지금 코드로 계산한다. `snapshot["projects"]`의 첫 항목은 `--project`의 프로젝트다. `next_text`는 그 프로젝트로, `.ledger/`가 없는 임시 폴더의 `Repo.at(...)`과 큰 `limit`을 주어 `render_next`를 부른 결과다.

- [ ] **Step 1: 실패하는 시험을 쓴다** (`tests/test_capture_fixtures.py`)

입력은 시험 안에서 만든 합성 자료다: 편집기 속성이 붙은 `[착수]` 댓글, `ref=`가 있는 `[종료]`, 일지 댓글, `data-fl-key` 댓글과 보이는 `fl:` 댓글, `차단: pmt:ws/a, pmt:ws/b` 설명이 있는 착수 가능 항목. 모든 사람 이름·호스트·본문·**`class` 값·속성 이름(`data-secretword`)·모르는 태그 이름·`href`**에 `SECRETWORD`(대소문자 무관하게 검사)를 넣고, 한 댓글의 시각은 `2027-03-17T13:37:41Z`로 둔다.

```python
def test_sanitize_removes_every_original_word(self):
    text = json.dumps(sanitize(RAW), ensure_ascii=False)
    self.assertNotIn("secretword", text.lower())
    self.assertNotIn("2027-03-17", text)
    self.assertNotIn("13:37:41", text)
    self.assertLessEqual(set(re.findall(r'class=\\"([^"\\]*)\\"', text)), {"editor"})

def test_refuses_output_inside_repository(self):
    inside = ROOT / "tests" / "fixtures" / "nope"
    self.assertEqual(main(["--project", "FL", "--item", "FL-1", "--worklog-project", "WLOG",
                           "--worklog-month", "2026-11", "--out", str(inside)]), 2)
    self.assertFalse(inside.exists())

def test_output_directory_and_files_are_private(self):
    out = self.tmp / "raw"
    write_outputs(out, RAW, sanitize(RAW), expectations(sanitize(RAW)))
    self.assertEqual(out.stat().st_mode & 0o777, 0o700)
    self.assertEqual({p.stat().st_mode & 0o777 for p in out.iterdir()}, {0o600})

def test_counts_and_missing(self):
    expected = expectations(sanitize(RAW))
    self.assertEqual(expected["missing"], [])
    self.assertTrue(all(count >= 1 for count in expected["counts"].values()), expected["counts"])
    empty = expectations(sanitize({**RAW, "worklog_comments": []}))
    self.assertEqual((empty["counts"]["worklog_comments"], empty["missing"]), (0, ["worklog_comments"]))

def test_sanitize_keeps_what_the_parsers_read(self):
    before, after = expectations(RAW), expectations(sanitize(RAW))
    self.assertEqual(len(before["first_lines"]), len(after["first_lines"]))
    self.assertEqual([v.split(" ")[0] for v in before["first_lines"].values()],
                     [v.split(" ")[0] for v in after["first_lines"].values()])
    self.assertEqual([v is None for v in before["worklog_entries"].values()],
                     [v is None for v in after["worklog_entries"].values()])
    self.assertEqual([len(v) for v in before["marker_keys"].values()],
                     [len(v) for v in after["marker_keys"].values()])
    self.assertEqual(len(before["next_text"].splitlines()), len(after["next_text"].splitlines()))

def test_capture_only_reads(self):
    capture(client_for(self.server), project_key="FL", codes=["FL-1"], worklog_key="WLOG", month="2026-11")
    self.assertEqual({r.method for r in self.server.requests}, {"GET"})
```

- [ ] **Step 2: 실패를 확인한다** — Run: `python3.9 -m unittest tests.test_capture_fixtures -v`. Expected: import 오류로 FAIL.
- [ ] **Step 3: `ReplayPlane`, `load_snapshot`, `require_fixture`, `capture`, `sanitize`, `expectations`, `write_outputs(out: Path, raw: dict, snapshot: dict, expected: dict) -> None`, CLI `main(argv) -> int`를 구현한다** — CLI는 `--out`이 거부 대상인지 **먼저** 확인한 뒤 `PlaneSettings.from_env(os.environ)`를 쓰고, 세 파일을 쓴 뒤 `counts`와 `missing`만 출력한다(자료 내용은 출력하지 않는다).
- [ ] **Step 4: 통과를 확인한다** — Expected: 6개 `OK`.
- [ ] **Step 5: 공통 확인, 커밋**

```bash
git add tests/fixtures_replay.py tests/e2e/capture_stage1_fixtures.py tests/test_capture_fixtures.py
git commit -m "test: 1단계 실서버 고정 자료 채집 도구"
```

---

### Task 3: [메인 실행] 실서버 고정 자료 채집과 "바꾸기 전" 결과 저장

**Files:**
- Create: `tests/fixtures/plane_real/snapshot.json`, `tests/fixtures/plane_real/expected.json`(저장소 밖에서 검토를 마친 정리본)
- Delete: `tests/e2e/capture_stage1_fixtures.py`, `tests/test_capture_fixtures.py` (지금 코드의 내부 함수를 써서 다음 작업부터 동작하지 않는다. git 이력에 남는다)

**Interfaces:**
- Consumes: Task 2의 도구.
- Produces: Task 6·9·15·19가 읽는 고정 자료. 저장소 **밖**의 "바꾸기 전" 결과(Task 22이 비교한다).

**Task 4를 시작하기 전에** 실행한다. 플러그인 코드는 아직 바뀌지 않았다. 자격 값은 환경 변수로만 주고 어디에도 적지 않는다. 이 작업과 Task 22의 `ledger`는 **설치된 플러그인이 아니라 이 작업 트리의** `python3 "$PLUGIN/scripts/ledger.py"`이며, 대상 저장소는 `--repo`로 준다(`log`는 대상 저장소 폴더에서 실행한다). `PLUGIN`은 이 작업 트리 플러그인의 **절대 경로**다. 대상 저장소는 작업 트리와 다른 폴더일 수 있으므로 상대 경로를 쓰지 않는다.

- [ ] **Step 1: 바꾸기 전 결과를 저장소 밖 폴더(예: 상태 폴더 옆 `stage1-before/`, 권한 0700)에 저장한다**

먼저 **`PLUGIN`을 정하고 확인한다.** 새 셸을 열면 다시 정한다. 첫 줄은 이 작업 트리의 `forge-ledger/`에서 실행한다. 확인은 **빈 임시 폴더**(작업 트리와 다른 곳에서 되는가)와 **대상 저장소 폴더**(그 안의 `ledger/`가 가리지 않는가) 두 곳에서 한다. `-c`와 `-`로 실행한 파이썬은 현재 폴더를 `PYTHONPATH`보다 먼저 찾는다.

```bash
PLUGIN="$(cd plugins/forge-ledger && pwd -P)"
for dir in "$(mktemp -d)" "<대상 저장소 폴더>"; do
  (cd "$dir" && PYTHONPATH="$PLUGIN" python3 -c 'import sys, ledger.logcli, ledger.hubview; sys.exit(0 if ledger.__file__.startswith(sys.argv[1] + "/") else 1)' "$PLUGIN"; echo "rc=$?")
done
```

Expected: `rc=0`이 두 번. 아니면 중단한다.

먼저 **조회 기간을 정해 파일로 남긴다.** `range.env`에 `FROM=2000-01-01`과 `TO=<이 작업을 하는 날짜>` 두 줄을 쓴다. Task 22는 이 파일의 값을 그대로 쓴다(`log show`는 날짜를 안 주면 오늘만 조회한다, `L/logcli.py:94-104`).

| 파일 | 명령(대상 저장소에서) |
|---|---|
| `next.txt` | `ledger next` |
| `log-all.txt` | `ledger log show --all --from "$FROM" --to "$TO"` |
| `log-counts.txt` | 표 아래 **건수 명령**의 출력 세 줄(`remote=`, `pending=`, `both=`). 명령이 0이 아닌 코드로 끝나면(연결 실패, 일지 프로젝트 없음 등) 중단한다. `log sync`는 실행하지 않는다(대기 기록이 전송된다) |
| `status.json` | `ledger sync` 뒤 `ledger status --json` |
| `hub-count.txt` | 같은 기간의 허브 일지 건수: `PYTHONPATH="$PLUGIN" python3 -c 'import os,sys; from datetime import date; from ledger.hubstore import HubStore; from ledger.hubview import worklog_view; from ledger.ratelimit import default_state_dir; print(len(worklog_view(HubStore(default_state_dir(os.environ)), date.fromisoformat(sys.argv[1]), date.fromisoformat(sys.argv[2]), None)["entries"]))' "$FROM" "$TO"` |
| `migrate-preview.txt` | 전에 쓴 매니페스트와 적용 기록이 있을 때만 `ledger migrate preview <매니페스트>` (쓰지 않는 명령) |

**건수 명령**(대상 저장소에서). `log show` 출력의 `(미전송)` 접미사로는 세지 않는다. 원격에 저장됐지만 응답을 잃어 로컬에 미전송으로 남은 기록에도 접미사가 붙는다(`L/logcli.py:131-144`). 원격 id 집합과 같은 기간의 로컬 pending id 집합을 따로 구하고 교집합 크기를 센다. id와 본문은 출력하지 않는다.

```bash
PYTHONPATH="$PLUGIN" python3 - "$FROM" "$TO" <<'PY'
import os, sys
from datetime import date
from ledger.logcli import make_worklog_store
from ledger.ratelimit import default_state_dir
from ledger.worklog import LocalLog

start, end = (date.fromisoformat(value) for value in sys.argv[1:3])
store = make_worklog_store(os.environ)
if store is None:
    sys.exit("Plane 설정 없음")
workspace = os.environ.get("FORGE_LEDGER_PLANE_WORKSPACE", "").strip()
remote = {item.entry.id for item in store.list_entries(start, end, None)}
local = LocalLog(default_state_dir(os.environ)).pending(workspace)
pending = {entry.id for entry in local if start <= entry.local_date() <= end}
print(f"remote={len(remote)}\npending={len(pending)}\nboth={len(remote & pending)}")
PY
```

`remote`와 `hub-count`는 같은 원격 집합이므로 같아야 한다(다르면 이유를 적는다). `pending`은 이 컴퓨터에서 아직 전송 표시가 없는 기록이고 `both`는 그중 원격에도 있는 수라 0이 아니어도 된다. 보고에는 건수만 남기고 기록의 본문과 id는 남기지 않는다. 그리고 지금 상태 폴더를 통째로 복사해 둔다(옛 허브 DB 확인용).

- [ ] **Step 2: 저장소 밖에 채집한다** — 작업 기록 댓글(`[착수]`·`[종료]`)이 있는 항목 코드를 2개 이상 준다. `--out`은 주지 않는다(기본 `~/.local/state/forge-ledger/fixtures-raw/`). Expected: 폴더 0700, 세 파일 0600, `counts`와 `missing` 출력. `git status --short`에는 아무것도 나타나지 않는다.
- [ ] **Step 3: 정리본을 저장소 밖에서 검토한다** — `snapshot.json`과 `expected.json`을 **처음부터 끝까지** 읽는다(`raw.json`과 대조). 사람·호스트·저장소·프로젝트·회사 이름, 주소, 실제 본문, 실제 시각이 하나라도 있으면 옮기지 않고 도구를 고쳐 다시 채집한다. 이어서 파일마다 `python3 ci/scan_exposure.py --stdin --label <파일 이름> < <파일>` → `노출 없음`. 노출 검사는 이름을 잡지 못하므로 읽기를 대신하지 않는다.
- [ ] **Step 4: 통과한 두 파일만 `tests/fixtures/plane_real/`로 옮긴다** — `snapshot.json`, `expected.json`만. `raw.json`은 저장소에 복사하지 않는다. `git add tests/fixtures/plane_real && python3 ci/scan_exposure.py --staged` → `노출 없음`.
- [ ] **Step 5: 도구와 그 시험을 지우고 전체 시험을 돌린다** — Expected: `OK`.
- [ ] **Step 6: 커밋**

```bash
git add -A tests/fixtures/plane_real tests/e2e tests/test_capture_fixtures.py
git commit -m "test: 1단계 실서버 고정 자료"
```

- [ ] **Step 7: 원본을 지운다** — 커밋한 두 파일이 검토한 정리본과 같은지 확인한 뒤(`cmp`), `rm -rf ~/.local/state/forge-ledger/fixtures-raw`. 커밋하지 못하고 중단하는 경우에도 그날 지운다. "바꾸기 전" 결과 폴더와 상태 폴더 사본은 실제 자료이므로 0700으로 두고 **Task 22가 끝난 뒤** 지운다.

채집하지 못한 종류(`missing`)는 보고에 적는다. 그 종류의 고정 자료 시험은 이유를 남기며 건너뛰고, 설계 9절 1단계 완료 조건 3은 **그 종류에 대해 미충족**이다. Task 22의 전후 비교는 표식 읽기 검증을 대신하지 않는다.

---

### Task 4: 도구 중립 예외와 종료 코드

**Files:**
- Create: `L/errors.py`, `tests/test_errors.py`
- Modify: `L/plane.py:41-59`, `L/gitea.py:31-40`, `L/worklog_plane.py:112-115`, `L/cli.py:338-346`, `L/work.py:401-403`, `L/logcli.py:57-69, 115-130, 149-153, 240-246`, `L/hubsync.py:149-154`, `L/hubcli.py` (`run_hub`의 `except`), `L/flows.py:523-526`
- Modify (시험): `tests/test_logcli.py:186`

**Interfaces:**
- Produces (`L/errors.py`):

```python
class ServiceError(Exception): """도구 요청 실패 일반."""
class AuthError(ServiceError): ...
class UnavailableError(ServiceError): ...
class ConflictError(ServiceError): ...
class DuplicateError(ServiceError):
    existing_id: str          # __init__을 정의하지 않는다(아래)
class UnsupportedError(ServiceError): ...
class WorklogProjectMissing(ServiceError): ...
```

- 기존 클래스의 부모: `PlaneError(ServiceError)`, `PlaneAuthError(PlaneError, AuthError)`, `PlaneUnavailable(PlaneError, UnavailableError)`, `PlaneConflict(PlaneError, ConflictError)`, `PlaneDuplicate(PlaneError, DuplicateError)`, `GiteaError(ServiceError)`, `GiteaAuthError(GiteaError, AuthError)`, `GiteaUnavailable(GiteaError, UnavailableError)`. 새 `PlaneWorklogMissing(PlaneError, WorklogProjectMissing)`는 `L/worklog_plane.py`에 둔다.
- `DuplicateError`에 `__init__`을 만들지 않는 이유: `PlaneDuplicate.__init__`의 `super().__init__("Plane 원천 표식 중복")`이 다중 상속 순서상 `DuplicateError.__init__`으로 가서 메시지가 `existing_id`가 된다.

공통 코드는 중립 예외만 잡는다. `cli.main`의 `except` 순서는 `SecretFound`(4) → `ConflictError`(3) → `UnsupportedError`(5) → `ServiceError`(2) → 기존 목록(1)이다. `logcli._show`의 문구 접두어 비교(`str(exc).startswith(...)`)는 `except WorklogProjectMissing`으로 바꾸고 출력 문구는 그대로 둔다. `_show`에서 저장소 객체가 없을 때 던지는 `PlaneUnavailable("")`는 `UnavailableError("")`가 된다.

- [ ] **Step 1: 실패하는 시험을 쓴다** (`tests/test_errors.py`)

```python
def test_hierarchy(self):
    for cls, bases in ((PlaneAuthError, (PlaneError, AuthError)), (PlaneUnavailable, (PlaneError, UnavailableError)),
                       (PlaneConflict, (PlaneError, ConflictError)), (PlaneDuplicate, (PlaneError, DuplicateError)),
                       (GiteaAuthError, (GiteaError, AuthError)), (GiteaUnavailable, (GiteaError, UnavailableError)),
                       (PlaneWorklogMissing, (PlaneError, WorklogProjectMissing))):
        for base in bases:
            self.assertTrue(issubclass(cls, base), (cls, base))
    self.assertTrue(issubclass(PlaneError, ServiceError))
    self.assertTrue(issubclass(GiteaError, ServiceError))

def test_duplicate_keeps_message_and_id(self):
    exc = PlaneDuplicate("c-1")
    self.assertEqual((str(exc), exc.existing_id), ("Plane 원천 표식 중복", "c-1"))

def test_cli_exit_codes(self):
    # `fact add`는 Plane 설정보다 먼저 돌아서 서버 없이 매핑만 본다.
    for exc, code in ((ConflictError("x"), 3), (UnsupportedError("x"), 5), (AuthError("x"), 2),
                      (UnavailableError("x"), 2), (ServiceError("x"), 2), (ValueError("x"), 1)):
        with patch("ledger.cli.work.fact_add", side_effect=exc):
            self.assertEqual(main(["--repo", str(self.tmp), "fact", "add", "a"], env={}), code, exc)
```

`logcli` 시험 둘: `list_entries`가 `WorklogProjectMissing("작업 일지 프로젝트 없음: WLOG")`를 던지면 그 줄을 출력하고 로컬 기록을 보이며 종료 0. 같은 문구의 `ServiceError`면 종료 1(문구가 아니라 클래스로 가른다는 확인).

- [ ] **Step 2: 실패 확인** — Expected: `ModuleNotFoundError: ledger.errors`.
- [ ] **Step 3: `L/errors.py`를 만들고 부모 클래스와 잡는 곳을 바꾼다** — `worklog_plane.list_entries`는 `PlaneWorklogMissing(f"작업 일지 프로젝트 없음: {self.project_key}")`를 던진다. `tests/test_logcli.py:186`의 `side_effect`를 `PlaneWorklogMissing`으로 바꾼다.
- [ ] **Step 4: 남은 도구 예외 의존을 확인한다** — Run: `grep -nE "except.*(Plane|Gitea)[A-Za-z]*" plugins/forge-ledger/ledger/{cli,work,logcli,hubsync,hubcli,flows}.py; echo "grep rc=$?"`. Expected: 출력 없이 `grep rc=1`.
- [ ] **Step 5: 공통 확인, 커밋**

```bash
git add plugins/forge-ledger/ledger tests && git commit -m "refactor(errors): 도구 중립 예외로 종료 코드와 오프라인 처리를 정한다"
```

---

### Task 5: `ledger.yml`의 `tracker`·`forge`와 `work`의 설정 확인

**Files:**
- Modify: `L/config.py:9-12, 24-34, 69-128`, `L/cli.py:279-302`
- Test: `tests/test_config.py`, `tests/test_work.py`

**Interfaces:**
- Produces: `LedgerConfig`에 맨 끝 필드 `tracker: str = "plane"`, `forge: str = "gitea"`. `PlaneProject`·`workspace`·`projects`의 이름은 그대로다.

검증 규칙: 문자열이 아니면 `expected string for tracker`. `tracker: linear`는 `아직 지원하지 않음: tracker: linear`, `forge: gitlab`은 `아직 지원하지 않음: forge: gitlab`, 그 밖의 값은 `알 수 없는 값: tracker: <값>`(forge도 같다). 모두 `MiniYamlError`(종료 1). `render_config`는 기본값의 줄을 쓰지 않는다. 1단계에서는 기본값만 가능하므로 출력 코드는 바뀌지 않는다.

`work`: 새 선행 검사는 **`args.command == "work"`일 때만** 한다. `cli.main`에서 `fact` 분기 뒤, `PlaneSettings.from_env` **앞**에 `if args.command == "work":`를 두고 그 안에서 `repo.root/.ledger/ledger.yml`이 파일이면 `load_config`를 부른다. 파일이 없으면 지금과 같다. 다른 명령(`next`, `init`, `plan`, `decide`, `migrate`)의 오류 우선순위는 바꾸지 않는다(Task 1의 `test_error_precedence`가 고정한다).

- [ ] **Step 1: 실패하는 시험을 쓴다**

```python
# tests/test_config.py
def test_tracker_and_forge_defaults_are_not_rendered(self):
    cfg = load_config_text(BASE + "tracker: plane\nforge: gitea\n")
    self.assertEqual((cfg.tracker, cfg.forge), ("plane", "gitea"))
    self.assertEqual(render_config(cfg), render_config(load_config_text(BASE)))

def test_unsupported_and_unknown_values(self):
    for line, message in (("tracker: linear", "아직 지원하지 않음: tracker: linear"),
                          ("forge: gitlab", "아직 지원하지 않음: forge: gitlab"),
                          ("tracker: jira", "알 수 없는 값: tracker: jira"),
                          ("forge: 3", "expected string for forge")):
        with self.assertRaisesRegex(MiniYamlError, re.escape(message)):
            load_config_text(BASE + line + "\n")
```

`BASE`는 `method_version`과 `plane` 블록이 있는 최소 설정이다.

`tests/test_work.py`의 CLI 시험(FakePlaneServer 사용): ① `ledger.yml`이 `tracker: linear` → `work note FL-1 --did a --next b` 종료 1, `server.requests == []` ② 형식이 깨진 파일 → 같음 ③ **(Review Focus 4)** 내용이 `b"\xff\xfe\x00"` → 종료 1, 요청 0, stderr에 `Traceback` 없음 ④ **(Review Focus 4)** 권한 000 → 같음(`os.geteuid() == 0`이면 건너뜀) ⑤ 파일이 없으면 지금처럼 요청을 보낸다 ⑥ 깨진 `ledger.yml`이 있고 Plane 환경 변수가 없을 때 `next`는 지금처럼 `설정 없음: FORGE_LEDGER_PLANE_URL`, 종료 2다.

- [ ] **Step 2: 실패 확인** — Expected: `unknown key: tracker`, ①~④는 종료 0 또는 2.
- [ ] **Step 3: 구현한다**
- [ ] **Step 4: 통과 확인** — Run: `python3.9 -m unittest tests.test_config tests.test_work tests.test_baseline -v`.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "feat(config): tracker·forge 키를 읽고 work도 깨진 설정을 거부한다"`

---

### Task 6: 중립 작업 데이터와 `PlaneTracker` (아직 연결하지 않음)

**Files:**
- Modify: `L/adapters.py` (데이터 클래스 추가. `WorkTracker` 프로토콜은 Task 7에서 바꾼다)
- Create: `L/plane_tracker.py`, `tests/test_plane_tracker.py`

**Interfaces:**
- Consumes: `L/errors.py`, `ProjectInfo`, `PlaneLike` 계열의 원시 클라이언트.
- Produces (`L/adapters.py`, 클래스는 모두 `@dataclass(frozen=True)`):

```python
MIGRATION_SOURCE = "forge-ledger-pmt"      # 이전 항목의 원천 표식. 공통 코드와 Plane 어댑터가 함께 쓴다
StateKind = Literal["backlog", "unstarted", "started", "completed", "canceled"]
class Marker:      source: str; key: str
class ItemRef:     id: str; project_id: str; code: str; title: str; state_id: str
                   assignee_ids: tuple[str, ...]; revision: str
                   handle: object = field(default=None, compare=False, repr=False)
class StateRef:    id: str; kind: StateKind
class Blocker:     ref: str; state: Optional[StateKind]
class ActiveItem:  ref: ItemRef; kind: Literal["started", "unstarted"]; labels: tuple[str, ...]
                   has_children: bool; blockers: Optional[tuple[Blocker, ...]]
class Comment:     id: str; author_id: str; created_at: str; lines: tuple[str, ...]
class ItemChange:  state: StateRef; add_labels: tuple[str, ...] = ()
                   remove_labels: tuple[str, ...] = (); assignee_ids: Optional[tuple[str, ...]] = None
```

- Produces (`L/plane_tracker.py`):

```python
LABEL_COLOR = "#6b7280"
def state_kind(group: str) -> Optional[StateKind]          # "cancelled" → "canceled", 모르는 그룹 → None
def pick_state(states: Sequence[Mapping[str, Any]], kind: str) -> str
class PlaneWorkClient(Protocol)  # 메서드: whoami_id, resolve_code, get_item, list_projects, list_items,
                                 # list_states, list_labels, create_label, update_item, list_comments, create_comment
class PlaneTracker:
    display_name = "Plane"
    checks_revision = False
    def __init__(self, client: PlaneWorkClient) -> None
    def current_user_id(self) -> str                                    # client.whoami_id()
    def find_item(self, code: str) -> ItemRef                           # client.resolve_code(code)
    def reload(self, item: ItemRef) -> ItemRef                          # client.get_item
    def find_project(self, key: str) -> Optional[ProjectInfo]           # list_projects에서 identifier == key
    def list_active_items(self, project: ProjectInfo) -> list[ActiveItem]
    def list_comments(self, item: ItemRef) -> list[Comment]
    def add_comment(self, item: ItemRef, lines: Sequence[str]) -> str
    def resolve_state(self, project_id: str, kind: StateKind) -> StateRef
    def apply_change(self, item: ItemRef, change: ItemChange) -> None
```

설계 6.3절을 다듬은 점: `find_project`는 `Optional`을 돌려준다. 못 찾았을 때의 문구와 종료 코드(1, `FlowError`)를 지금처럼 공통 코드가 정하게 하기 위해서다. 문구의 도구 이름은 `display_name`에서 온다.

**지금 동작을 그대로 옮기는 규칙**
- `ItemRef`: `code`는 `find_item`이면 받은 문자열, 목록이면 `f"{project.identifier}-{item.get('sequence_id', '')}"`. `title = str(item.get("name", ""))`, `state_id = str(item.get("state"))`, `assignee_ids`는 `item.get("assignees") or []`를 문자열로, `revision = str(item.get("updated_at", ""))`, `handle`은 원본 dict.
- `Comment.lines`: `L/work.py:37-38, 78-80`의 변환(`<br>`·`</p>`를 줄 바꿈으로, 태그 제거, `html.unescape`)을 한 뒤 `split("\n")`. `author_id = str(c.get("actor", ""))`.
- `add_comment`: `"".join(f"<p>{html.escape(line, quote=False)}</p>" for line in lines)`. 노출 검사는 하지 않는다(공통 코드가 먼저 한다).
- `resolve_state`: `pick_state(client.list_states(project_id), kind)`. `pick_state`는 `canceled`를 Plane 그룹 `cancelled`로 바꿔 찾고, 없으면 `ValueError(f"Plane에 상태 그룹이 없음: {Plane 그룹 이름}")`.
- `apply_change`: `item.handle`의 라벨과 상태를 쓴다(추가 조회 없음). `list_labels`를 **항상** 한 번 부른다. `remove_labels` 이름의 id를 현재 라벨에서 빼고, `add_labels`는 없으면 `create_label(project_id, name, LABEL_COLOR)`로 만든 뒤 **끝에** 붙인다. 본문 dict의 키 순서는 `state`, `labels`(집합이 달라졌을 때만), `assignees`(`assignee_ids`가 있을 때만). `labels`가 없고 `str(handle.get("state")) == state.id`이고 `assignee_ids is None`이면 `update_item`을 부르지 않는다.
- `list_active_items`: 호출은 `list_items`, `list_states`, `list_labels` 순서로 한 번씩. 상태 종류가 `started`·`unstarted`인 항목만 목록 순서대로. `has_children`은 **전체** 목록의 `parent`로 정한다. `blockers`는 설명의 첫 글 줄(`Comment.lines`와 같은 변환 뒤 비어 있지 않은 첫 줄)이 `차단: `로 시작할 때만 만든다. 뒤를 `,`로 나눠 `strip`한 각 키를 `external_source == MIGRATION_SOURCE`인 항목에서 찾아, 키가 비지 않았고 정확히 하나면 그 항목의 상태 종류, 아니면 `None`.

- [ ] **Step 1: 실패하는 시험을 쓴다** (`tests/test_plane_tracker.py`, `FakePlane`을 감싼다)

```python
def test_find_item_and_missing(self):
    ref = self.tracker.find_item("FL-1")
    self.assertEqual((ref.code, ref.title, ref.assignee_ids), ("FL-1", "작업", ()))
    with self.assertRaisesRegex(ServiceError, "항목 없음: FL-9"):
        self.tracker.find_item("FL-9")

def test_comment_lines_survive_editor_markup(self):          # Review Focus 1
    cases = {
        '<p class="a"></p><p class="editor-paragraph" data-id="1">[착수] h 2026-11-26T00:00:00+00:00</p>':
            "[착수] h 2026-11-26T00:00:00+00:00",
        "<p>[인계] did: a<br/>next</p>": "[인계] did: a",
        "<p><span>[종료]</span> done ref=c1</p>": "[종료] done ref=c1",
        "<p>[검증] head=abc exit=0 cmd=a &lt;b&gt;</p>": "[검증] head=abc exit=0 cmd=a <b>",
    }
    for html_text, first in cases.items():
        lines = self.comment_lines(html_text)
        self.assertEqual(next(l.strip() for l in lines if l.strip()), first, html_text)

def test_blockers_from_edited_description(self):             # Review Focus 1
    self.done_source("pmt:a")                                 # 완료 상태의 forge-ledger-pmt 항목
    item = self.make("후행", description='<p class="x"></p><p data-y="1">차단: pmt:a,&nbsp;pmt:b</p>')
    self.assertEqual(self.active(item).blockers,
                     (Blocker("pmt:a", "completed"), Blocker("pmt:b", None)))
    self.assertIsNone(self.active(self.make("보통", description="<p>본문</p>")).blockers)

def test_null_and_unknown_fields(self):                       # Review Focus 2
    item = self.make("빈 값", state="started")
    self.store(item).update(labels=None, assignees=None)
    self.assertEqual((self.active(item).labels, self.active(item).ref.assignee_ids), ((), ()))
    ghost = self.make("없는 상태"); self.store(ghost)["state"] = "gone"
    self.assertNotIn(ghost, [a.ref.id for a in self.tracker.list_active_items(self.project)])
    nothing = self.make("상태 없음"); self.store(nothing)["state"] = None
    self.assertEqual(self.tracker.find_item(self.code(nothing)).state_id, "None")

def test_resolve_state_translates_canceled(self):
    self.assertEqual(self.tracker.resolve_state(self.pid, "canceled").id, f"{self.pid}-state-cancelled")
    with self.assertRaisesRegex(ValueError, "Plane에 상태 그룹이 없음: cancelled"):
        pick_state([{"id": "1", "group": "started"}], "canceled")

def test_apply_change_writes_only_differences(self):
    ref = self.tracker.find_item(self.code(self.make("대상", labels=["keep", "paused"])))
    cancelled = self.tracker.resolve_state(self.pid, "canceled")
    self.tracker.apply_change(ref, ItemChange(cancelled, ("failed",), ("failed", "paused", "skipped"), ("user-1",)))
    body = self.updates()[-1]                       # FakePlane.calls의 마지막 update_item 본문
    self.assertEqual(list(body), ["state", "labels", "assignees"])
    self.assertEqual(self.label_names(body["labels"]), ["keep", "failed"])
    again, count = self.tracker.reload(ref), len(self.updates())
    self.tracker.apply_change(again, ItemChange(cancelled, ("failed",), ("failed", "paused", "skipped")))
    self.assertEqual(len(self.updates()), count)     # 상태·라벨 집합이 같고 담당자를 건드리지 않음
    self.tracker.apply_change(again, ItemChange(cancelled, (), (), ("user-1",)))
    self.assertEqual(list(self.updates()[-1]), ["state", "assignees"])

def test_real_fixture_work_comments(self):
    snapshot, expected = require_fixture(self, "work_comments")
    tracker, records = PlaneTracker(ReplayPlane(snapshot)), 0
    for item_id in snapshot["comments"]:
        for comment in tracker.list_comments(ref_for(item_id)):
            first = next((l.strip() for l in comment.lines if l.strip()), "")
            self.assertEqual(first, expected["first_lines"][comment.id])
            records += first.startswith(("[착수", "[인계]", "[검증]", "[종료]"))
    self.assertEqual(records, expected["counts"]["work_comments"])
    self.assertGreaterEqual(records, 1)
```

`make`, `code`, `store`, `active`, `done_source`, `comment_lines`, `updates`, `label_names`, `ref_for`는 이 시험 파일의 도우미다(`FakePlane`의 저장 객체와 `calls`를 읽는다). `add_comment` 시험: `["[착수] h <x> & \"y\""]` → 본문 `<p>[착수] h &lt;x&gt; &amp; "y"</p>`.

- [ ] **Step 2: 실패 확인** — Expected: `ModuleNotFoundError: ledger.plane_tracker`.
- [ ] **Step 3: 데이터 클래스와 `PlaneTracker`를 구현한다**
- [ ] **Step 4: 통과 확인** — Run: `python3.9 -m unittest tests.test_plane_tracker -v`.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "feat(plane): 중립 작업 데이터와 PlaneTracker"`

---

### Task 7: 중립 `WorkTracker` 프로토콜과 상태 호환

**Files:**
- Modify: `L/adapters.py:105-130`, `L/statusmap.py`, `L/work.py`(import와 `_state_id`·`_status_fields` 안의 이름), `L/migrate_apply.py:41`(import)
- Modify (시험): `tests/test_plane.py:921-946`, `tests/test_migrate_apply_plane.py:18, 243-265`

**Interfaces:**
- Consumes: Task 6의 데이터, `PlaneTracker`, `plane_tracker.pick_state`·`LABEL_COLOR`.
- Produces:
  - `L/adapters.py`: `class WorkTracker(Protocol)` = 속성 `display_name: str`, `checks_revision: bool`과 Task 6 `PlaneTracker`의 메서드 9개(같은 서명). 지금의 딕셔너리 규격은 **`RawWorkTracker`로 이름만 바꿔 남긴다**(Task 9가 지운다).
  - `L/statusmap.py`: `STATUS_MAP`의 `cancelled` → `canceled`. `pick_state`와 `LABEL_COLOR`는 지운다.
  - `RunInfo`의 설명 문자열. 설계 6.5절의 표를 그대로 옮긴다: `status`(`completed`면 끝난 실행), `conclusion`(끝났을 때의 결과, `failure`만 실패), `event`(`push`면 브랜치 push), `ref`(브랜치 실행은 `refs/heads/<브랜치>`), `workflow`(같은 대상의 최신 실행을 고르는 묶음 키), `pull_numbers`(속한 열린 PR·MR 번호, `PullInfo.number`와 같은 체계), `run_number`(클수록 새 실행). 필드는 바꾸지 않는다.

**호환 경로:** `work.py`는 아직 `RawWorkTracker`로 원시 메서드를 부른다. 상태 id는 `plane_tracker.pick_state(…, STATUS_MAP[상태][0])`로 얻으며, 이 함수가 `canceled`를 Plane 그룹 `cancelled`로 바꾸므로 Plane에 보내는 값과 오류 문구는 같다. `work.py`·`migrate_apply.py`가 `plane_tracker`를 import하는 것은 임시다(각각 Task 9, Task 16이 없앤다).

- [ ] **Step 1: 시험을 고친다** — `tests/test_plane.py`의 `WorkTrackerTest`: `_members(WorkTracker)`의 기대 집합을 `current_user_id, find_item, reload, find_project, list_active_items, list_comments, add_comment, resolve_state, apply_change`로 바꾸고 `PlaneTracker`가 모두 제공하는지 확인한다. 지금의 11개 이름 단언은 `_members(RawWorkTracker)`로 남긴다. `PlaneLike`·`RawWorkTracker`를 `PlaneClient`·`FakePlane`이 제공하는지의 단언은 그대로다. `tests/test_migrate_apply_plane.py`의 import를 `plane_tracker`로 바꾸고 `STATUS_MAP` 기대값의 `cancelled`를 `canceled`로 바꾼다. `pick_state(states, "completed")`·`"unstarted"` 단언은 그대로다.
- [ ] **Step 2: 실패 확인** — Run: `python3.9 -m unittest tests.test_plane tests.test_migrate_apply_plane -v`. Expected: `ImportError`(`RawWorkTracker`) FAIL.
- [ ] **Step 3: 구현한다**
- [ ] **Step 4: 경계 확인** — 전체 시험과 기준값(`python3.9 -m unittest tests.test_baseline -v`)이 모두 `OK`.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "refactor(work): 중립 WorkTracker 규격과 canceled 상태"`

---

### Task 8: `work start·note·verify·end`를 중립 규격으로 옮긴다

**Files:**
- Modify: `L/work.py:78-404`, `L/plane_tracker.py`, `L/cli.py:164-197, 297-302`
- Modify (시험): `tests/test_work.py`, `tests/test_migrate_apply_plane.py:180, 193, 195`

**Interfaces:**
- Consumes: Task 7의 `WorkTracker`.
- Produces: `work.start`·`note`·`verify`·`end(t: WorkTracker, …)`(첫 인자 타입만 바뀌고 이름·나머지 서명은 같다). `plane_tracker.plane_item_ref(project_id: str, item: Mapping[str, Any], code: str = "") -> ItemRef`.

**호환 경로:** `render_next`의 서명은 이 작업에서 바꾸지 않는다(원시 클라이언트와 프로젝트 id). 안에서 `PlaneTracker(t)`를 만들고 `plane_item_ref(project_id, item)`로 `_records`를 부른다. 차단 판정이 쓰는 `_first_line`·`_BREAK_RE`·`_TAG_RE`는 Task 9까지 남는다. 그래서 `session_start.py`와 `tests/test_hooks.py`는 바뀌지 않는다. `cli`는 `_run_work(args, PlaneTracker(client))`를 부른다.

**옮기는 규칙**(설계 6.3절 표)
- `_records(t, item: ItemRef)`는 `t.list_comments(item)`의 `lines`에서 비어 있지 않은 첫 줄을 쓴다. `_state_id`·`_status_fields`는 없앤다.
- `_post(t, item, *lines)`는 `require_clean("\n".join(lines))` 뒤에 `t.add_comment(item, lines)`.
- 상태 변경은 `ItemChange(state, add_labels=(wanted,) if wanted else (), remove_labels=tuple(sorted(_STATUS_LABELS)), assignee_ids=...)`. `start`는 `assignee_ids=(me,)`, `end`는 `None`.
- **호출 순서를 지킨다.** `start`: `find_item` → `current_user_id` → 댓글 → 점유 판정 → `resolve_state` → 착수 댓글 → 댓글 → 경쟁 확인 → `apply_change`. `end`: `require_clean` → `find_item` → 댓글 → `current_user_id` → 판정들 → `resolve_state` → `apply_change` → `[종료]` 댓글.

**직접 호출 시험의 변환**(기대 문구·본문·순서 단언은 **한 글자도 바꾸지 않는다**)

| 위치 | 변환 |
|---|---|
| `tests/test_work.py`의 `self.t`를 넘기는 호출(97곳) | `setUp`에서 `self.w = PlaneTracker(self.t)`를 만들고 `work.start·note·verify·end(self.t, …)`의 첫 인자를 `self.w`로 |
| `tests/test_work.py:127, 206, 393, 394, 738, 792, 793, 815, 816`의 지역 `t` | `PlaneTracker(t)`를 넘긴다. 같은 줄 주변의 `render_next(t, …)` 호출은 Task 9까지 그대로 |
| `tests/test_migrate_apply_plane.py:193, 195` | `start(PlaneTracker(self.plane), …)`, `end(PlaneTracker(self.plane), …)` |

- [ ] **Step 1: 표대로 시험을 바꾸고, 빠진 호출이 없는지 찾는다** — Run: `grep -nE "(work\.|^\s+)(start|note|verify|end)\((t,|self\.t,|self\.plane,)" tests/test_work.py tests/test_migrate_apply_plane.py; echo "grep rc=$?"`. Expected: 출력 없이 `grep rc=1`(`rc=2`는 파일 오류이므로 실패).
- [ ] **Step 2: 실패 확인** — Run: `python3.9 -m unittest tests.test_work -v`. Expected: `AttributeError`(`PlaneTracker`에 옛 메서드가 없음) FAIL.
- [ ] **Step 3: 구현한다**
- [ ] **Step 4: 경계 확인** — 전체 시험과 기준값이 모두 `OK`. `test_work_cycle`이 실패하면 호출 순서나 본문이 달라진 것이다.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "refactor(work): 작업 명령을 중립 WorkTracker로 옮긴다"`

---

### Task 9: `next`와 SessionStart를 중립 규격에 연결한다

**Files:**
- Modify: `L/work.py:418-498`, `L/adapters.py`(`RawWorkTracker` 삭제), `L/flows.py:144-158`, `L/cli.py:297-299`, `plugins/forge-ledger/hooks/session_start.py:193-208`
- Modify (시험): `tests/test_work.py`, `tests/test_migrate_apply_plane.py:180-200`, `tests/test_hooks.py:195, 258-307`, `tests/test_plane.py`

**Interfaces:**
- Consumes: Task 8까지의 결과.
- Produces:
  - `work.render_next(t: WorkTracker, project: ProjectInfo, repo: Repo, now: datetime, *, limit: int = 1500) -> str`
  - `flows.default_project(repo: Repo, tracker: WorkTracker) -> ProjectInfo`. 오류는 `FlowError("기본 프로젝트가 설정되지 않음")`, `FlowError(f"{tracker.display_name} 프로젝트 없음: {key}")`. `default_project_id`는 `migrate_apply`가 쓰므로 Task 16까지 남긴다.

**옮기는 규칙**
- 차단 규칙: `blockers is None`이면 `"blocked" in labels`, 아니면 `not blockers or any(b.state not in ("completed", "canceled") for b in blockers)`.
- 제목은 `f"{ref.code} {ref.title}"`, 담당은 `", ".join(ref.assignee_ids) or "없음"`.
- 지금의 `WorkError("Plane 프로젝트 식별자를 찾을 수 없습니다")`는 `find_project`가 식별자로 찾은 `ProjectInfo`를 넘기므로 낼 수 없는 문구가 된다. 지운다.
- `work.py`에서 `html`, `_BREAK_RE`, `_TAG_RE`, `_first_line`, `plane_tracker` import를 없앤다. `RawWorkTracker`와 그 시험 단언을 지운다(`PlaneLike`를 `PlaneClient`·`FakePlane`이 제공한다는 단언은 남긴다).
- `cli`와 `session_start`는 `PlaneTracker(client)`를 직접 만든다(Task 17이 한곳으로 모은다).

**직접 호출 시험의 변환**

| 위치 | 변환 | 보존할 단언 |
|---|---|---|
| `tests/test_work.py:735` (`test_next_code_can_be_used_to_start_the_item`) | `w = PlaneTracker(t)`; `render_next(w, w.find_project("FL"), Repo.at(…), NOW)` | 첫 항목 코드 `FL-1`, 그 코드로 `start`한 결과에 `FL-1` |
| `:757` (`test_next_sections_and_limit`) | 같음 | 길이 ≤ 1500, `외 `, `작업0`, 네 절의 순서, `D1`이 `D2`보다 앞 |
| `:779` (`test_same_day_recent_entries_use_reverse_file_order`) | 같음 | 결정·사실의 `5 → 4 → 3` 순서, `1`·`2` 없음 |
| `:802, 807` (`test_small_limits_keep_complete_sections`) | 같음(`limit=limit` 유지) | 길이 ≤ limit, `건`으로 끝남, `최근 사실\n… 외 1건`, 0~59의 빈 결과 허용 |
| `:822` (`test_claim_handoff_and_planned_filters`) | 같음 | `담당: user-1`, 인계 줄, `자식` 있음, `부모`·`차단항목` 없음 |
| `tests/test_migrate_apply_plane.py:190-200`의 6회(`FinalReviewIntegrationTest`) | `w = PlaneTracker(self.plane)`; `project = w.find_project("SAMPM")`; `assert project.id == self.pid`; `render_next(w, project, self.repo, now)` | `후속`의 `assertNotIn` 4회와 `assertIn` 2회가 지금 순서 그대로 |
| `tests/test_hooks.py:195, 258, 273, 294, 307` | `default_project_id` patch를 `default_project`로, 반환값 `"p"`·`tracker.project_id`는 `ProjectInfo(…)`로. `render_next` patch(259, 275)는 그대로 | 경고 문구·출력 순서·길이 단언 |

- [ ] **Step 1: 표대로 시험을 바꾸고 새 시험을 더한다**

`test_next_matches_old_output_on_real_fixtures`는 `next_text`에 목록 항목이 없어도 통과해야 한다. `work_comments`는 댓글 종류만 세므로, 작업 댓글이 완료된 항목에만 있으면 `next`의 진행 중·착수 가능 목록은 빈 것이 맞다. 작업 댓글 읽기의 최소 건수는 Task 6의 `test_real_fixture_work_comments`가 확인하고, 목록이 있는 `next` 출력은 기준값 `test_next`가 확인한다. 설계 9절 1단계 완료 조건 3은 실자료의 `next` 목록을 요구하지 않으므로 채집 종류를 늘리지 않는다.

```python
def test_next_matches_old_output_on_real_fixtures(self):
    snapshot, expected = require_fixture(self, "work_comments")
    tracker = PlaneTracker(ReplayPlane(snapshot))
    project = tracker.find_project(snapshot["projects"][0]["identifier"])
    self.assertEqual(work.render_next(tracker, project, Repo.at(self.empty_dir), NOW, limit=100000),
                     expected["next_text"])

def test_real_fixture_blocked_next(self):
    snapshot, expected = require_fixture(self, "blocked_items")
    tracker = PlaneTracker(ReplayPlane(snapshot))
    project = tracker.find_project(snapshot["projects"][0]["identifier"])
    blocked = [a for a in tracker.list_active_items(project) if a.kind == "unstarted" and a.blockers is not None]
    self.assertGreaterEqual(len(blocked), 1)
    self.assertEqual(work.render_next(tracker, project, Repo.at(self.empty_dir), NOW, limit=100000),
                     expected["next_text"])

def test_default_project_not_found_message(self):
    with self.assertRaisesRegex(FlowError, "Plane 프로젝트 없음: "):
        flows.default_project(self.repo_with_config, PlaneTracker(FakePlane()))
```

- [ ] **Step 2: 남은 옛 호출을 찾는다** — Run: `grep -nE "render_next\((self\.plane|t),|default_project_id\"" tests/test_work.py tests/test_migrate_apply_plane.py tests/test_hooks.py; echo "grep rc=$?"`. Expected: 출력 없이 `grep rc=1`. 이어서 `python3.9 -m unittest tests.test_work -v` → FAIL.
- [ ] **Step 3: 구현한다**
- [ ] **Step 4: 경계 확인** — 전체 시험과 기준값이 모두 `OK`(`test_next`, `test_session_start`).
- [ ] **Step 5: 공통 코드의 Plane 모양을 확인한다** — Run: `grep -nE "comment_html|sequence_id|external_source|description_html|cancelled|plane_tracker|_first_line|RawWorkTracker" plugins/forge-ledger/ledger/work.py; echo "grep rc=$?"`. Expected: 출력 없이 `grep rc=1`.
- [ ] **Step 6: 공통 확인, 커밋** — `git commit -m "refactor(work): next와 SessionStart를 중립 규격에 연결한다"`

---

### Task 10: 계획서 구조 보기와 `plan check`

**Files:**
- Create: `L/documents.py`, `L/plane_documents.py`, `tests/test_plane_documents.py`
- Modify: `L/check.py:74-129, 229-348`, `L/sections.py:92-107`(`section_state`), `L/flows.py:486-528`(`PlaneDocSource` 삭제), `L/cli.py:208-238`
- Modify (시험): `tests/fakes.py:43-65`, `tests/test_check.py`, `tests/test_flows.py:258-280, 370-380`

**Interfaces:**
- Produces (`L/documents.py`, 데이터는 `@dataclass(frozen=True)`):

```python
class Table:   header: Optional[tuple[str, ...]]; rows: tuple[tuple[str, ...], ...]
class Section: key: Optional[str]; heading: str; source: str; text: str
               tables: tuple[Table, ...]; rows: tuple[tuple[str, ...], ...]; list_items: tuple[str, ...]
class PlanDoc: item_id: str; project_id: str; number: str; revision: str; raw: str; sections: tuple[Section, ...]
    def section(self, key: str) -> Optional[Section]   # 같은 key가 여럿이면 마지막 것
class UnitDocSource(Protocol):
    def get_container(self, project_key: str, container: str) -> Optional[PlanDoc]: ...
```

- Produces (`L/plane_documents.py`): `parse_section(key: Optional[str], heading: str, source: str) -> Section`, `plane_doc(project_id: str, item: Mapping[str, Any]) -> PlanDoc`, `class PlaneDocuments: __init__(self, client: PlaneLike, templates: Optional[Path] = None)` 와 `get_container`(지금 `PlaneDocSource`의 캐시와 `AuthError`·`UnavailableError` → `SourceUnavailable` 변환을 그대로).
- Produces (`L/check.py`): `unit_rules(code: str, section: Section) -> list[str]`, `repo_rules(code: str, body: str, repo_root: Optional[Path]) -> list[str]`. `doc_rules`는 없앤다. (`L/sections.py`): `section_text_state(text: str, na_allowed: bool) -> tuple[str, list[str]]`, `section_state(body, na_allowed)`는 태그를 지운 뒤 이것을 부른다.

설계 6.6절을 다듬은 점: `Section`에 `rows`를 둔다. PRD1·PRD5는 지금 절 전체의 모든 행을 보기 때문이다(`L/check.py:238, 258`, 표 밖의 `<tr>` 포함).

**구조를 만드는 규칙**(`parse_section`): `text`는 태그 제거·`unescape`·`strip`. `rows = html_table_rows(source)`. `list_items`는 `<li>`마다 태그 제거한 글. `tables`는 `<table>` 블록마다 하나이고, **블록이 하나도 없으면 `source` 전체를 표 하나로** 본다. `header`는 `th`가 있는 첫 `<tr>`의 `th` 글, 없으면 `None`. `plane_doc`은 `<h2>`마다 절을 만들고(코드가 없는 제목은 `key=None`), `number = str(item.get("sequence_id", ""))`, `revision = str(item.get("updated_at", ""))`, `raw`는 `description_html`이 문자열이면 그 값, 아니면 빈 글(지금 `PlaneDocSource`와 같다, `L/flows.py:527-528`), `item_id = str(item.get("id", ""))`.

**규칙의 대응:** `unit_rules`는 PRD1·PRD5에 `section.rows`, PRD4에 `section.text`, PRD9에 `list_items`, PRD2·PRD8·IMPL7의 빈칸 검사에 `tables`를 쓴다. 빈칸 검사: 머리에 이름이 든 표를 대상으로 하고, 그런 표가 하나도 없으면 `header is None`인 표를 기본 열 번호로 본다(머리는 있는데 이름이 없는 표는 어느 쪽에도 넣지 않는다). 대상이 없거나, 대상 표에 행이 없거나, 그 열이 없거나 비었으면 "빈칸"이다. `해당 없음` 판정은 `section_text_state(section.text, …)`, 비밀값은 `section.source`와 `doc.raw`. `repo_rules`는 지금 `doc_rules`의 IMPL1·4·6·8·9 가지와 공통 앞부분이다.

- [ ] **Step 1: 실패하는 시험을 쓴다** (`tests/test_plane_documents.py`)

```python
def test_headerless_body_is_one_table(self):
    section = parse_section("PRD2", "PRD 2", "<tr><td>a</td><td>b</td><td>c</td></tr>")
    self.assertEqual(section.tables, (Table(None, (("a", "b", "c"),)),))

def test_header_rows_lists_and_text(self):
    section = parse_section("X", "h", "<table><tr><th>목표</th><th>확인 방법</th></tr>"
                            "<tr><td>a</td><td></td></tr></table><ul><li><b>x</b></li></ul><p>&lt;b&gt;</p>")
    self.assertEqual(section.tables[0].header, ("목표", "확인 방법"))
    self.assertEqual((section.tables[0].rows, section.list_items), ((("a", ""),), ("x",)))
    self.assertIn("<b>", section.text)

def test_stray_rows_count_only_in_section_rows(self):
    section = parse_section("PRD1", "h", "<table><tr><td>a</td><td>1</td></tr></table><tr><td>b</td><td>2</td></tr>")
    self.assertEqual((len(section.rows), len(section.tables[0].rows)), (2, 1))

def test_duplicate_heading_keeps_the_last(self):
    doc = plane_doc("p", {"id": "i", "sequence_id": 3, "updated_at": "u",
                          "description_html": "<h2>PRD 1 머리</h2>first<h2>PRD 1 머리</h2>second"})
    self.assertEqual((doc.section("PRD1").source, doc.number, doc.revision), ("second", "3", "u"))
```

`tests/fakes.py`: `DictSource.get_container`는 HTML이 있으면 `plane_doc(project_key, {"id": container, "sequence_id": 1, "updated_at": "", "description_html": html})`, 없으면 `None`. `RaisingSource.get_container`. `tests/test_check.py`의 `doc_rules(code, html, root)`는 단위 문서면 `unit_rules(code, parse_section(code, "", html))`, 저장소 문서면 `repo_rules(code, body, root)`로 바꾼다. 기대 사유는 그대로다. `tests/test_flows.py`의 `PlaneDocSource(plane, cfg).get_container_html(...)`는 `PlaneDocuments(plane).get_container(...)`의 `.raw`가 된다.

- [ ] **Step 2: 실패 확인** — Expected: `ModuleNotFoundError: ledger.plane_documents`.
- [ ] **Step 3: 구현한다** — `cli._run_plan_check`는 `PlaneDocuments(client)`를 쓴다. 파서는 `L/sections.py`의 정규식 함수를 `plane_documents`에서 불러 쓴다(옮기지 않아도 된다).
- [ ] **Step 4: 통과와 기준값 확인** — Run: `python3.9 -m unittest tests.test_plane_documents tests.test_check tests.test_flows tests.test_baseline -v`. Expected: `OK`. `test_plan_check_corpus`가 실패하면 구조 보기가 지금과 다른 것이다.
- [ ] **Step 5: 공통 확인, 커밋** — `grep -nE "<table|<tr|<li|<th" plugins/forge-ledger/ledger/check.py; echo "grep rc=$?"`가 출력 없이 `grep rc=1`이어야 한다. `git commit -m "refactor(check): 계획서 검사를 구조 보기로 바꾼다"`

---

### Task 11: `init`·`plan new`·`plan get`·`plan put`을 문서 규격으로 옮긴다

**Files:**
- Modify: `L/documents.py`, `L/plane_documents.py`, `L/flows.py:19-27, 95-98, 161-166, 206-403`, `L/cli.py:304-328`
- Modify (시험): `tests/test_flows.py`, `tests/test_migrate_apply_git.py:98` (`init_repo` 호출)

**Interfaces:**
- Consumes: Task 10의 `PlanDoc`, `PlaneDocuments`.
- Produces (`L/documents.py`):

```python
class DocumentStore(UnitDocSource, Protocol):
    display_name: str
    def require_container(self, project_key: str, container: str) -> PlanDoc: ...
    def replace_section(self, doc: PlanDoc, key: str, source: str) -> PlanDoc: ...   # 절이 없으면 KeyError
    def append_section(self, doc: PlanDoc, heading: str, source: str) -> PlanDoc: ...
    def history_ref(self, project_key: str, doc: PlanDoc) -> str: ...
class PlanAdmin(Protocol):
    def list_project_infos(self) -> list[ProjectInfo]: ...
    def normalize_title(self, text: str) -> str: ...
    def valid_key(self, key: str) -> bool: ...
    def check_scaffold(self, containers: Sequence[str]) -> None: ...   # 만들기 전에 템플릿을 읽어 둔다
    def create_project(self, title: str, key: str) -> ProjectInfo: ...
    def delete_project(self, project_id: str) -> None: ...
    def create_plan_scaffold(self, project_id: str, containers: Sequence[str], *, start_cycle: bool) -> dict[str, PlanDoc]: ...
class PlanStore(DocumentStore, PlanAdmin, Protocol): ...
```

- `PlaneDocuments`가 `PlanStore`를 구현한다(`display_name = "Plane"`). `plane_project_name(text) -> str`와 `L/flows.py:19, 21-27`의 상수(키 규칙, 라벨·module·cycle 이름, 라벨 색, 금지 문자)는 `plane_documents`로 옮긴다.
- `require_container`가 만드는 문서의 `raw`는 지금 `plan get·put`·`decide`처럼 `str(item.get("description_html", ""))`다(`L/flows.py:365, 393, 445`). `plan check`가 쓰는 규칙(Task 10의 `plane_doc`)과 `null`일 때 결과가 다르지만, 합치면 Plane에 쓰는 내용이 달라지므로 1단계에서는 두 동작을 그대로 둔다.
- `plan_get`의 단위 문서는 `docs.require_container(key, 컨테이너).section(code)`의 `source`를 돌려주고, 없으면 지금처럼 `FlowError(f"절 없음: {code}")`다. 저장소 문서(Markdown) 경로는 그대로 `split_md_sections`를 쓴다.
- `flows`: `init_repo(repo, store: PlanStore, workspace: str, templates: Path, today: date)`, `plan_new(repo, store: PlanStore, title, key, templates: Path, today)`, `plan_get(repo, docs: DocumentStore, key, code) -> str`, `plan_put(repo, docs: DocumentStore, key, code, body: str) -> str`. `templates`는 `.ledger/` 뼈대 복사에 계속 쓴다. `decide` 계열은 Task 12까지 `PlaneLike`를 받는다.

설계 6.6절에 `check_scaffold`를 더한다. 지금은 템플릿을 모두 읽은 **뒤에** 프로젝트를 만든다(`L/flows.py:231-237, 288-293`). 이 순서를 지켜야 템플릿 오류 때 원격에 아무것도 생기지 않는다.

**Plane 구현의 호출 순서**(지금 그대로): `require_container` = `list_projects` → `list_items` → `get_item`. 프로젝트가 없으면 `FlowError(f"Plane 프로젝트 없음: {key}")`, 항목이 없으면 `FlowError(f"계획서 항목 없음: {UNIT_ITEMS[container]}")`. `create_plan_scaffold` = `create_label("계획서", "#6b7280")` → `create_module("계획서")` → 받은 순서대로 `create_item(…, [라벨])` → `add_to_module` → `start_cycle`이면 `create_cycle("프로토타입")`. 반환하는 `PlanDoc`은 생성 응답으로 만든다. `replace_section`·`append_section`은 `update_item_description(project_id, item_id, 새 HTML, expected_updated_at=doc.revision)`를 부르고 응답으로 `PlanDoc`을 만든다. 응답에 `description_html`이 없거나 비면 보낸 HTML을 `raw`로 한다. `history_ref` = `f"plane:{key}-{doc.number}@{doc.revision}"`. `list_project_infos`는 `list_projects` 결과에서 `identifier`가 있는 것만(지금 `maintenance_key`가 보는 것과 같다, `L/flows.py:233-234`). `valid_key`는 `[A-Z0-9]{1,12}`.

- [ ] **Step 1: 시험을 고치고 더한다**

`tests/test_flows.py`: `setUp`에서 `self.docs = PlaneDocuments(self.plane, TEMPLATES)`. `init_repo`·`plan_new`·`plan_get`·`plan_put` 호출의 `self.plane`을 `self.docs`로 바꾼다. `plane_project_name` import를 옮긴다. `FakePlane` 호출 기록·결과 단언은 그대로다. 새 시험:

```python
def test_missing_template_creates_nothing_remote(self):
    with self.assertRaises(OSError):
        init_repo(self.repo, PlaneDocuments(self.plane, self.tmp / "no-templates"), "forge", TEMPLATES, TODAY)
    self.assertEqual(self.plane.list_projects(), [])

def test_require_container_messages(self):
    with self.assertRaisesRegex(FlowError, "Plane 프로젝트 없음: NOPE"):
        self.docs.require_container("NOPE", "PRD")
```

- [ ] **Step 2: 실패 확인** — Expected: `AttributeError: 'PlaneDocuments' object has no attribute 'check_scaffold'`.
- [ ] **Step 3: 구현한다** — 되돌리기(`_rollback_project`)는 `store.delete_project`를 부르고 문구의 `Plane`은 `store.display_name`에서 온다. `plan_put`의 `KeyError`는 `FlowError(f"절 없음: {code}")`. `_find_project_id`·`_find_container_item`은 `decide`와 `migrate_apply`가 쓰는 동안 남긴다.
- [ ] **Step 4: 통과와 기준값 확인** — Run: `python3.9 -m unittest tests.test_flows tests.test_cli tests.test_baseline -v`. Expected: `OK`.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "refactor(flows): init·plan을 DocumentStore·PlanAdmin으로 옮긴다"`

---

### Task 12: 결정 기록과 이전의 결정 부분

**Files:**
- Create: `L/migration_target.py`, `L/plane_migration.py`
- Modify: `L/flows.py:144-166, 405-483`, `L/migrate_apply.py:245-457, 463-521, 955-1036`, `L/cli.py:309-311, 330-334`
- Modify (시험): `tests/test_migrate_apply_git.py`, `tests/test_migrate_apply_plane.py`(`apply_git`·`plan_apply`·`run_apply` 호출), `tests/test_flows.py`(`decide`·`record_decision` 호출)

**Interfaces:**
- Produces (`L/migration_target.py`):

```python
@dataclass(frozen=True)
class DecisionSection:
    body_text: str   # 절 본문의 글
    lead_text: str   # 본문 첫 문단의 글
    full_text: str   # 제목 + 본문의 글(공백 정리). 결정 해시의 입력이다
class DecisionCodec(Protocol):
    def decision_body(self, meta: str, detail: str) -> str: ...
    def plain_text(self, source: str) -> str: ...
    def decision_sections(self, doc: PlanDoc) -> dict[str, DecisionSection]: ...
```

- `L/plane_migration.py`: `class PlaneDecisionCodec`. `decision_body`는 지금 `_decision_body`(`L/migrate_apply.py:288-290`), `plain_text`는 `_plain_text`(`:277-278`), `decision_sections`는 `split_html_sections`·`split_html_headings`로 만든다: `body_text = plain_text(body)`, `lead_text = plain_text(body.split("</p>")[0])`, `full_text = " ".join(f"{heading} {body_text}".split())`.
- `flows`: `decision_item(repo, docs: DocumentStore, projects: str) -> tuple[str, PlanDoc]`(대상 키, `[계획서] 결정` 문서), `append_decision(repo, docs, entry, body: str) -> tuple[HistoryEntry, PlanDoc]`, `record_decision(repo, docs, entry, body) -> HistoryEntry`, `decide(repo, docs, title, project, body, today) -> HistoryEntry`. `plane_ref`·`_find_project_id`·`_find_container_item`은 지운다(`default_project_id`는 자체 조회로 Task 16까지 남긴다).
- `migrate_apply`: `apply_git(m, repo, docs: DocumentStore, codec: DecisionCodec, state, *, env=None)`, `plan_apply(m, repo, docs, codec, tracker: PlaneLike, project_id, state, *, env=None)`, `run_preview(path, repo, docs, codec, tracker, env)`, `run_apply(…같음)`.

설계 6.7절은 결정 처리의 자리를 정하지 않았다(12절이 구현에 맡긴다). `DecisionCodec`으로 둔다. 결정 해시의 입력(`_Decision.digest`, `L/migrate_apply.py:253-256`)은 `body_html` 원문과 `full_text`이므로 **두 값의 바이트가 지금과 같아야 한다.**

**옮기는 규칙:** `_assign_ids`는 `sections: Mapping[str, DecisionSection]`을 받아 표지 비교에 `body_text`, 첫머리에 `lead_text`를 쓴다. `_Decision.expected_section()`은 `codec.plain_text(body_html)`을 미리 담은 필드로 만든다. 절 글 비교에는 `full_text`를 쓴다. 저장 응답의 절은 `codec.decision_sections(updated_doc)`에서 얻고 없으면 `expected_section()`이다. `decide`의 절 제목은 `f"{entry.ref_id} {entry.title}"`, 이력 참조는 `docs.history_ref(target_key, doc)`.

- [ ] **Step 1: 시험을 고치고 더한다**

`tests/test_migrate_apply_git.py`의 `_ApplyCase.setUp`에 `self.docs = PlaneDocuments(self.plane, TEMPLATES)`, `self.codec = PlaneDecisionCodec()`를 두고 `init_repo`·`apply_git` 호출을 바꾼다. `FakePlane`의 `update_item_description` patch는 그대로 동작한다(어댑터가 원시 클라이언트를 부른다). 새 시험(`tests/test_plane_migration.py`를 새로 만든다):

```python
def test_decision_codec_matches_stored_html_rules(self):
    codec = PlaneDecisionCodec()
    body = codec.decision_body("원래 ID: demo D1 · 상태: 승인", "근거 <b> & 둘\n다음 줄\n\n둘째 문단")
    self.assertEqual(body, "<p>원래 ID: demo D1 · 상태: 승인</p><p>근거 &lt;b&gt; &amp; 둘<br>다음 줄</p><p>둘째 문단</p>")
    doc = plane_doc("p", {"id": "i", "description_html": f"<h2>D-261120-abcd  첫  결정</h2>{body}"})
    section = codec.decision_sections(doc)["D-261120-abcd"]
    self.assertEqual(section.lead_text, "원래 ID: demo D1 · 상태: 승인")
    self.assertTrue(section.full_text.startswith("D-261120-abcd 첫 결정 원래 ID: demo D1"))
```

- [ ] **Step 2: 실패 확인** — Expected: `ModuleNotFoundError: ledger.plane_migration`.
- [ ] **Step 3: 구현한다** — 호출 순서 유지: `_plan_decisions`는 결정 문서를 **한 번만** 읽는다. 매니페스트 검사 실패는 요청 0건이어야 한다.
- [ ] **Step 4: 통과와 기준값 확인** — Run: `python3.9 -m unittest tests.test_plane_migration tests.test_migrate_apply_git tests.test_flows tests.test_baseline -v`. Expected: `OK`. `test_migrate`의 `applied.json` digest가 다르면 해시 입력이 바뀐 것이다. 기준값이 아니라 코드를 고친다.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "refactor(migrate): 결정 기록을 DocumentStore·DecisionCodec으로 옮긴다"`

---

### Task 13: 이전의 데이터와 해시를 `PlaneMigration`으로 옮긴다

**Files:**
- Modify: `L/migration_target.py`, `L/plane_migration.py`, `L/migrate_apply.py:524-573, 912-949`
- Test: `tests/test_plane_migration.py`

**Interfaces:**
- Consumes: Task 6의 `Marker`·`StateRef`·`MIGRATION_SOURCE`(`L/adapters.py`)·`pick_state`(`L/plane_tracker.py`), Task 12의 `DecisionCodec`·`PlaneDecisionCodec`.
- Produces (`L/migration_target.py`, 데이터는 `@dataclass(frozen=True)`, `handle`은 `compare=False, repr=False`):

```python
class DesiredItem:   name: str; body: str; status: str; state: StateRef; labels: tuple[str, ...]; parent_key: str
class TargetItem:    id: str; marker: Optional[Marker]; marked: bool; revision: str; handle: object
class TargetComment: id: str; markers: frozenset[str]; handle: object
class MigrationTarget(DecisionCodec, Protocol):
    display_name: str
    def snapshot(self, project_id: str) -> list[TargetItem]: ...
    def reload(self, item_id: str) -> TargetItem: ...
    def resolve_state(self, project_id: str, kind: StateKind) -> StateRef: ...
    def desired(self, record: Mapping[str, Any], state: StateRef) -> DesiredItem: ...
    def desired_fingerprint(self, record: Mapping[str, Any], desired: DesiredItem) -> str: ...
    def stored_fingerprint(self, item: TargetItem) -> str: ...
    def matches(self, item: TargetItem, desired: DesiredItem, parent_id: Optional[str]) -> bool: ...
    def create_item(self, project_id: str, desired: DesiredItem, parent_id: Optional[str], marker: Marker) -> TargetItem: ...
    def update_item(self, item: TargetItem, desired: DesiredItem, parent_id: Optional[str]) -> TargetItem: ...
    def attach_marker(self, item: TargetItem, marker: Marker) -> TargetItem: ...
    def with_marker(self, item: TargetItem, marker: Marker) -> TargetItem: ...      # 미리 보기용 사본. 원격 쓰기 없음
    def list_comments(self, item_id: str) -> list[TargetComment]: ...
    def comment_body(self, at: str, body: str) -> str: ...
    def comment_matches(self, comment: TargetComment, body: str, key: Optional[str]) -> bool: ...
    def create_comment(self, item_id: str, body: str, key: str) -> TargetComment: ...
    def ensure_comment_marker(self, item_id: str, comment: TargetComment, body: str, key: str) -> TargetComment: ...
```

- `class PlaneMigration(PlaneDecisionCodec)`: `__init__(self, client: PlaneLike)`. 이 작업에서 구현하는 것은 `display_name`, `snapshot`, `resolve_state`, `desired`, `desired_fingerprint`, `stored_fingerprint`, `matches`와 모듈 함수 `plane_target_item(item: Mapping[str, Any]) -> TargetItem`이다. 나머지는 Task 14·15가 더한다. Task 16까지 `migrate_apply`의 타입 표기는 `MigrationTarget`이 아니라 `PlaneMigration`이다.

설계 6.7절에 더한 것: `TargetItem.marked`(두 표식 필드 중 하나라도 있는가. `link_to`는 이것으로 거부한다, `L/migrate_apply.py:741`), `with_marker`, `comment_body`.

**Plane 구현 규칙**
- `snapshot`: `list_items` → `list_states` → `list_labels` 순서. 상태·라벨은 캐시하고 `resolve_state`는 **추가 호출 없이** 캐시에서 `pick_state`한다.
- `TargetItem`: `marker`는 `external_source`와 `external_id`가 모두 문자열로 있을 때, `marked`는 둘 중 하나라도 참일 때, `revision = str(item.get("updated_at", ""))`, `handle`은 원본 dict.
- `desired`·`desired_fingerprint`·`stored_fingerprint`: 지금 `_desired`·`_manifest_digest`·`_item_digest`(`:538-573`)의 식 그대로. JSON 배열의 순서, `ensure_ascii=False`, 라벨 정렬, `item.get("parent") or None`을 바꾸지 않는다.
- `matches`: 지금 `_matches`(`:699-709`). `desired.parent_key`가 있는데 `parent_id`가 `None`이면 `False`, 모르는 라벨 이름이 있으면 `False`.

**이 작업의 연결(호환 경로):** `migrate_apply`는 `_Desired`·`_desired`·`_manifest_digest`·`_item_digest`를 지우고 `DesiredItem`과 `PlaneMigration(tracker)`의 순수 메서드(`desired`, `desired_fingerprint`, `stored_fingerprint(plane_target_item(dict))`)를 쓴다. `_PlaneRun`의 원시 dict 흐름과 `_PlaneRun._matches`는 남기고, `PlaneMigration`의 `matches`·`snapshot`은 아직 부르지 않는다(`state`는 `StateRef(pick_state(run.states, kind), kind)`로 만든다). `apply_plane`의 서명은 바뀌지 않는다. `migrate_apply`가 `plane_migration`·`plane_tracker`를 import하는 것은 Task 16까지의 임시다.

**필드 이름은 소비자를 함께 바꾼다.** `DesiredItem`에는 `description_html`·`state_id`가 없고 임시 호환 속성도 두지 않는다(그래서 Task 14에서 지울 속성이 없다). 남는 소비자는 이 작업에서 아래처럼 바꾼다. 값, 인자 순서, 키 이름은 바꾸지 않는다. Plane에 보내는 `"state"`·`"description_html"` 키와 `found.get("description_html")`은 그대로다.

| 위치(`L/migrate_apply.py`) | 변환 |
|---|---|
| `_matches`(`:699-709`) | `desired.description_html` → `desired.body`, `desired.state_id` → `desired.state.id` |
| `_create`(`:719-735`) | 같음 |
| `_update`(`:751-769`) | 같음 |
| `_PlaneRun`의 타입 표기 `_Desired` | `DesiredItem` |

- [ ] **Step 1: 실패하는 시험을 쓴다**

```python
def test_fingerprints_keep_the_old_input_bytes(self):
    item = {"id": "i", "name": "이름", "description_html": "<p>a</p>", "state": "s", "labels": ["b", "a"], "parent": ""}
    raw = json.dumps(["이름", "<p>a</p>", "s", ["a", "b"], None], ensure_ascii=False).encode()
    self.assertEqual(PlaneMigration(FakePlane()).stored_fingerprint(plane_target_item(item)),
                     hashlib.sha256(raw).hexdigest())

def test_marked_when_only_one_field_is_present(self):
    one = plane_target_item({"id": "i", "external_source": "x", "external_id": None})
    self.assertEqual((one.marker, one.marked), (None, True))

def test_desired_adds_blocked_line_and_status_labels_in_order(self):
    record = {"name": "n", "status": "Failed", "labels": ["k"], "description_html": "<p>d</p>",
              "blocked_by": ["a<", "b"]}
    desired = PlaneMigration(FakePlane()).desired(record, StateRef("s", "canceled"))
    self.assertEqual((desired.body, desired.labels), ("<p>차단: a&lt;, b</p><p>d</p>", ("k", "blocked", "failed")))
    raw = json.dumps(["n", desired.body, "Failed", ["blocked", "failed", "k"], ""], ensure_ascii=False).encode()
    self.assertEqual(PlaneMigration(FakePlane()).desired_fingerprint(record, desired), hashlib.sha256(raw).hexdigest())
```

- [ ] **Step 2: 실패 확인** — Expected: `ImportError`(`PlaneMigration`) FAIL.
- [ ] **Step 3: 구현한다**
- [ ] **Step 4: 경계 확인** — 전체 시험과 기준값이 모두 `OK`. 기존 이전 시험은 한 줄도 바꾸지 않는다. `test_migrate`의 `applied.json` digest가 다르면 해시 입력이 바뀐 것이다. 이어서 옛 자료형과 옛 필드 접근이 남지 않았는지 본다. Run: `grep -nE "desired\.(description_html|state_id)|_Desired\b|def _desired\b|_manifest_digest|_item_digest" plugins/forge-ledger/ledger/migrate_apply.py; echo "grep rc=$?"`. Expected: 출력 없이 `grep rc=1`.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "refactor(migrate): 이전 데이터와 해시를 PlaneMigration으로 옮긴다"`

---

### Task 14: 이전의 항목 생성·갱신·미리 보기를 옮긴다

**Files:**
- Modify: `L/plane_migration.py`, `L/migrate_apply.py:610-793, 893-949`
- Test: `tests/test_migrate_apply_plane.py`, `tests/test_plane_migration.py`

**Interfaces:**
- Consumes: Task 13.
- Produces: `PlaneMigration.reload`, `create_item`, `update_item`, `attach_marker`, `with_marker`(위 서명). `snapshot`이 기억한 프로젝트 id를 `reload`·수정에 쓴다.

**Plane 구현 규칙:** `create_item`·`update_item`은 없는 라벨을 만든 뒤 지금과 같은 인자·키 순서(`state, labels, parent, description_html`)로 부른다. `attach_marker`는 두 표식 필드만 보낸다. `with_marker`는 원격에 쓰지 않는다.

**공통 흐름:** 항목 처리(`item`, `_judge_item`, `_existing`, `_create`, `_link`, `_update`, `_written`, `_as_written`, `_settle`)가 `TargetItem`을 쓴다. `_items`는 `dict[str, TargetItem]`이고 `snapshot`으로 채운다. 원천 표식 찾기는 `item.marker == Marker(MIGRATION_SOURCE, key)`인 첫 항목. `_update`의 직전 확인은 `target.reload(item_id).revision != found.revision`. 모든 레코드의 `desired`는 `target.resolve_state(project_id, STATUS_MAP[record["status"]][0])`를 넘겨 **첫 쓰기 전에** 만든다(`L/migrate_apply.py:940-941`). 적용 기록의 순서와 값은 바꾸지 않는다.

**호환 경로:** 댓글 처리는 아직 원시 클라이언트(`self._tracker`)와 항목 id를 쓴다. `apply_plane`의 서명은 그대로이며 `_run_plane`이 안에서 `PlaneMigration(tracker)`를 만든다.

- [ ] **Step 1: 고치기 전에 지금 동작을 고정하는 시험을 더한다** **(Review Focus 3, 항목 재개)** — `tests/test_migrate_apply_plane.py`:

```python
def test_resumes_a_half_written_record_from_the_old_code(self):
    self.assertEqual(self.apply_actions()[_I3], "created")
    data = json.loads(self.state_path.read_text(encoding="utf-8"))
    data["entries"][_I3]["remote_updated_at"] = ""            # 댓글을 쓰다 멈춘 모양
    self.state_path.write_text(json.dumps(data), encoding="utf-8")
    before = len(self.stored())
    _record(self.data, _I3)["description_html"] = "<p>바뀐 설명</p>"
    self.assertEqual(self.apply_actions()[_I3], "updated")
    self.assertEqual(len(self.stored()), before)
```

Run: `python3.9 -m unittest tests.test_migrate_apply_plane -v`. Expected: **구현 전에 PASS**.

- [ ] **Step 2: 새 메서드의 실패하는 시험을 쓴다** — `tests/test_plane_migration.py`: `with_marker`를 부른 뒤 `FakePlane.calls`에 `create_item`·`update_item`·`create_label`이 0건이고 돌려받은 항목의 `marker`가 준 값이며 `marked`가 참이다. `attach_marker`의 `update_item` 본문 키는 `["external_source", "external_id"]`다. `update_item`의 본문 키 순서는 `["state", "labels", "parent", "description_html"]`다. Expected: `AttributeError` FAIL.
- [ ] **Step 3: 구현한다**
- [ ] **Step 4: 경계 확인** — 전체 시험과 기준값이 모두 `OK`. Step 1의 시험이 통과한다. 기존 이전 시험의 단언은 바꾸지 않는다.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "refactor(migrate): 항목 생성·갱신·미리 보기를 TargetItem으로 옮긴다"`

---

### Task 15: 이전의 댓글 표식과 재개를 옮긴다

**Files:**
- Modify: `L/plane_migration.py`, `L/migrate_apply.py:576-607, 794-892`
- Test: `tests/test_migrate_apply_plane.py`, `tests/test_plane_migration.py`

**Interfaces:**
- Consumes: Task 14.
- Produces: `PlaneMigration.list_comments`, `comment_body`, `comment_matches`, `create_comment`, `ensure_comment_marker`. 표식 도우미(`_marker_attribute`, `_visible_marker`, `_same_text`, `_same_marked_text`, `_marker_keys`)는 `plane_migration`으로 옮긴다.

**Plane 구현 규칙:** `comment_body` = `f"<p>{at}</p>{body}"`. `comment_matches(c, body, None)` = 지금 `_same_text`, `key`가 있으면 `_same_marked_text`. `create_comment`는 속성 표식(서버가 속성을 지운 것을 확인한 뒤에는 보이는 표식)을 붙인다. `ensure_comment_marker`는 `key in comment.markers`면 그대로 돌려주고, 아니면 보이는 표식으로 고친 결과를 돌려주며 저장이 확인되면 이후 보이는 표식을 쓴다.

**공통 흐름:** `_comment`·`_unclaimed_copy`가 `TargetComment`를 쓴다. `ensure_comment_marker` 뒤에도 `key`가 표식에 없으면 `FlowError(f"댓글 표식이 저장되지 않음: {key} (다시 실행하기 전에 {target.display_name} 댓글을 확인하세요)")`. 적용 기록에 남기는 순서(만든 직후 댓글 id 예약 → 표식 확인 → digest)와 digest 입력(`comment_body`의 바이트)을 바꾸지 않는다. `_PlaneRun`은 이름을 `_TargetRun`으로 바꾸고 `PlaneMigration`만 받는다.

**호환 경로:** `apply_plane`·`plan_apply`·`run_preview`·`run_apply`의 서명은 그대로다.

- [ ] **Step 1: 고치기 전에 지금 동작을 고정하는 시험을 더한다** **(Review Focus 3, 댓글 재개)**

```python
def test_resumes_a_reserved_comment_from_the_old_code(self):
    self.run_plane()
    data = json.loads(self.state_path.read_text(encoding="utf-8"))
    data["entries"][_C1].update(applied_at="", digest="")      # id만 예약하고 멈춘 모양
    self.state_path.write_text(json.dumps(data), encoding="utf-8")
    count = lambda: sum(len(v) for v in self.plane._project_by_id(self.pid).comments.values())
    before = count()
    self.assertEqual(self.run_plane()[_C1].action, "same")
    self.assertEqual(count(), before)
    self.assertTrue(json.loads(self.state_path.read_text(encoding="utf-8"))["entries"][_C1]["digest"])
```

Run: `python3.9 -m unittest tests.test_migrate_apply_plane -v`. Expected: **구현 전에 PASS**.

- [ ] **Step 2: 새 메서드와 고정 자료의 실패하는 시험을 쓴다** (`tests/test_plane_migration.py`)

```python
def fixture_comments(self, snapshot):
    target = PlaneMigration(ReplayPlane(snapshot))
    target.snapshot(snapshot["projects"][0]["id"])
    return [c for item_id in snapshot["comments"] for c in target.list_comments(item_id)]

def check_markers(self, kind):
    snapshot, expected = require_fixture(self, kind)
    comments = self.fixture_comments(snapshot)
    for comment in comments:
        self.assertEqual(sorted(comment.markers), expected["marker_keys"][comment.id])
    pattern = 'data-fl-key' if kind == "attribute_markers" else '<p>fl:'
    matched = [c for c in comments if c.markers and pattern in str(c.handle.get("comment_html", ""))]
    self.assertEqual(len(matched), expected["counts"][kind])
    self.assertGreaterEqual(len(matched), 1)

def test_real_fixture_attribute_markers(self):
    self.check_markers("attribute_markers")

def test_real_fixture_visible_markers(self):
    self.check_markers("visible_markers")
```

Expected: `AttributeError`(`list_comments`) FAIL(고정 자료가 없거나 그 종류가 `missing`이면 그 시험은 `skipped`).

- [ ] **Step 3: 구현한다**
- [ ] **Step 4: 경계 확인** — 전체 시험과 기준값이 모두 `OK`. Task 14와 이 작업의 재개 시험이 통과한다.
- [ ] **Step 5: 공통 확인, 커밋** — `grep -nE "comment_html|data-fl-key|_marker_keys|self\._tracker" plugins/forge-ledger/ledger/migrate_apply.py; echo "grep rc=$?"`가 출력 없이 `grep rc=1`이어야 한다. `git commit -m "refactor(migrate): 댓글 표식과 재개를 TargetComment로 옮긴다"`

---

### Task 16: 이전 명령을 `MigrationTarget`으로 연결한다

**Files:**
- Modify: `L/migrate_apply.py:912-1036`, `L/flows.py`(`default_project_id` 삭제), `L/cli.py:309-311`
- Modify (시험): `tests/test_migrate_apply_plane.py:122, 606, 878, 969, 978, 1133`

**Interfaces:**
- Consumes: Task 15까지의 `PlaneMigration`(이제 `MigrationTarget`을 모두 구현한다).
- Produces:
  - `apply_plane(m, target: MigrationTarget, project_id: str, state)`
  - `plan_apply(m, repo, docs: DocumentStore, target: MigrationTarget, project_id, state, *, env=None)`(`DecisionCodec`은 `target`)
  - `run_preview(path: Path, repo: Repo, docs: DocumentStore, target: MigrationTarget, resolve_project: Callable[[], str], env) -> int`, `run_apply(…같음)`. `apply_git(m, repo, docs, target, state, …)`로 부른다.

`resolve_project`를 함수로 받는 이유: 지금은 매니페스트 검사를 통과한 **뒤에** 프로젝트를 조회한다(`L/migrate_apply.py:1018-1021`). `cli`는 `lambda: flows.default_project(repo, PlaneTracker(client)).id`를 넘긴다.

- [ ] **Step 1: 시험의 호출을 바꾼다** — 위 줄의 `apply_plane`·`plan_apply`·`run_apply`에 `PlaneMigration(self.plane)`, `self.docs`, `lambda: self.pid`를 넘긴다. `FakePlane`의 저장 객체·호출 기록 단언은 그대로다. Run: `python3.9 -m unittest tests.test_migrate_apply_plane -v`. Expected: FAIL.
- [ ] **Step 2: 구현한다**
- [ ] **Step 3: 경계 확인** — 전체 시험과 기준값이 모두 `OK`. `test_migrate`의 요청 목록에서 매니페스트 검사 실패는 요청 0건이다.
- [ ] **Step 4: 공통 코드의 Plane 모양을 확인한다** — Run: `grep -nE "from ledger\.plane|html_sections|html_section\b|external_source|external_id|comment_html|data-fl-key|<p[ >]|default_project_id" plugins/forge-ledger/ledger/migrate_apply.py plugins/forge-ledger/ledger/flows.py; echo "grep rc=$?"`. Expected: 출력 없이 `grep rc=1`. 매니페스트 v1의 필드(`record["description_html"]`, `body_html`)는 바꾸지 않으며 이 검사에 걸리지 않는다. `flows.py`의 `split_md_sections` import는 남는다.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "refactor(migrate): 이전 명령을 MigrationTarget으로 연결한다"`

---

### Task 17: 클라이언트와 어댑터를 만드는 곳을 하나로 모은다

**Files:**
- Create: `L/factory.py`, `tests/test_factory.py`
- Modify: `L/cli.py:253-334`, `L/hubcli.py:65-83, 100-103`, `L/logcli.py:34-41`, `plugins/forge-ledger/hooks/session_start.py:193-208`
- Modify (시험): `tests/test_hooks.py:292-295`, `tests/test_hubcli.py:238`

**Interfaces:**
- Produces:

```python
CAPABILITIES = frozenset({"work", "hub", "documents", "plan_admin", "migration"})
def make_plane_client(url: str, workspace: str, token: str, env: Mapping[str, str]) -> PlaneClient
@dataclass(frozen=True)
class TrackerBundle:
    client: PlaneClient; tracker: PlaneTracker; documents: PlaneDocuments; migration: PlaneMigration
    capabilities: frozenset[str]
def make_tracker(kind: str, env: Mapping[str, str], *, templates: Optional[Path] = None,
                 check_workspace: bool = False) -> TrackerBundle
def make_forge(kind: str, env: Mapping[str, str]) -> tuple[Optional[ForgeAdapter], str]
def make_pm(kind: str, env: Mapping[str, str], workspace: str) -> tuple[Optional[PmAdapter], str]
```

- `make_plane_client`는 공유 호출 제한기(분당 50)를 붙인다. `make_tracker`는 `PlaneSettings.from_env` → (`check_workspace`면) 작업 공간 비밀값 검사(`SecretFound`, `L/cli.py:287-290`의 순서) → 클라이언트. `kind`가 `plane`이 아니면 `ValueError`(설정 단계에서 이미 걸러진다). `make_forge`·`make_pm`은 지금 `hubcli._make_forge`·`_make_pm`의 동작(분당 120 / 50, 값이 없으면 `(None, url)`) 그대로다.
- `capabilities`는 1단계에서 언제나 전부다. 미지원 판정은 Linear를 넣는 단계에서 만든다.
- `logcli.make_worklog_store`는 이름·서명을 두고 안에서 `make_plane_client`를 쓴다.

- [ ] **Step 1: 실패하는 시험을 쓴다**

```python
def test_missing_setting_message(self):
    with self.assertRaisesRegex(PlaneError, "설정 없음: FORGE_LEDGER_PLANE_URL"):
        make_tracker("plane", {})

def test_secret_workspace_is_refused_before_any_request(self):
    env = {**self.env, "FORGE_LEDGER_PLANE_WORKSPACE": self.fake_secret}
    with self.assertRaises(SecretFound):
        make_tracker("plane", env, check_workspace=True)
    self.assertEqual(self.server.requests, [])

def test_forge_and_pm_without_token(self):
    self.assertEqual(make_forge("gitea", {"FORGE_LEDGER_GITEA_URL": "http://forge.invalid"}), (None, "http://forge.invalid"))
    self.assertEqual(make_pm("plane", {}, "ws"), (None, ""))

def test_only_the_factory_builds_clients(self):
    offenders = [str(p) for p in PLUGIN.rglob("*.py")
                 if p.name not in ("factory.py", "plane.py", "gitea.py")
                 and re.search(r"\b(PlaneClient|GiteaClient)\(", p.read_text(encoding="utf-8"))]
    self.assertEqual(offenders, [])
```

`self.fake_secret`은 조각을 이어 만든 노출 패턴 문자열이다. `tests/test_hooks.py`의 `patch.object(session_start, "PlaneClient", …)`는 `patch.object(session_start, "make_tracker", return_value=<tracker를 담은 가짜 묶음>)`으로, `tests/test_hubcli.py`의 `patch.object(hubcli, "make_shared_limiter", spy)`는 `patch.object(factory, "make_shared_limiter", spy)`로 바꾼다.

- [ ] **Step 2: 실패 확인** — Expected: `ModuleNotFoundError: ledger.factory`.
- [ ] **Step 3: 구현한다** — `cli.main`은 `fact` 분기와 `work`의 설정 확인 뒤에 `make_tracker("plane", env, templates=_TEMPLATES_DIR, check_workspace=True)`를 한 번 만들고 명령마다 묶음의 객체를 넘긴다.
- [ ] **Step 4: 통과 확인** — Run: `python3.9 -m unittest tests.test_factory tests.test_cli tests.test_hooks tests.test_hubcli tests.test_logcli tests.test_baseline -v`.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "refactor(factory): 어댑터 생성을 한 모듈로 모은다"`

---

### Task 18: 허브의 DB·코드 이름 중립화 (스키마 2)

**Files:**
- Modify: `L/hubstore.py:16-107, 208-253`, `L/hubsync.py:44-50, 137-142, 172-247, 286, 301-401`, `L/hubview.py:23-24, 86-88, 91-158`, `plugins/forge-ledger/hooks/session_start.py:99-111`
- Modify (시험): `tests/test_hubstore.py`, `tests/test_hubsync.py`, `tests/test_hubview.py`, `tests/test_hooks.py:323-340, 429`

**Interfaces:**
- `SCHEMA_VERSION = 2`. `repo` 표: `forge TEXT NOT NULL`, `tracker TEXT NOT NULL`, `tracker_workspace TEXT NOT NULL`(`plane_workspace` 대신), `UNIQUE (forge, owner, name)`.
- `RepoRow`: 필드 `forge`, `tracker`, `tracker_workspace`. `upsert_repo(owner, name, local_path, tracker_workspace, *, forge: str = "gitea", tracker: str = "plane") -> int`. 같은 저장소 판정은 `(forge, owner, name)`.
- `RepoRef(path, owner, name, tracker_workspace, tracker_keys, forge: str = "gitea", tracker: str = "plane")`. `resolve_repo`는 `ledger.yml`의 `forge`·`tracker`를 담는다.
- DB 안의 `source.kind`는 `forge`·`tracker`·`worklog`, 엔터티 종류는 `tracker_project`. 함수 이름 `_sync_forge`, `_sync_tracker`, `_close_tracker_rows`, `_repo_tracker_workspace`.
- **밖으로 나가는 이름은 도구 이름이다.** `SyncOutcome.source`, 로그의 `source`, `status`·`health`의 JSON 키와 `source` 값, 화면 문구는 `ref.forge`·`ref.tracker`(= `gitea`·`plane`)를 쓴다. `hubview._sources_of(repo) -> tuple[tuple[str, str], ...]`는 `(DB 역할, 도구 이름)` 쌍을 돌려준다.
- `_record_missing_path`는 저장된 `repo.forge`·`repo.tracker`를 쓴다.

- [ ] **Step 1: 시험을 고치고 더한다**

시험에서 바꾸는 것은 **DB 안의 이름뿐이다**: `source_id("gitea"|"plane", …)`·`last_run(…, "gitea"|"plane")`·`last_good_run` → `"forge"|"tracker"`, `"plane_project"` → `"tracker_project"`, `SCHEMA_VERSION` 기대값 2, `RepoRow.plane_workspace` → `tracker_workspace`. `SyncOutcome`의 `source`, `repo_summary(...)["sources"]`의 키, `health`의 `source` 값 단언은 **바꾸지 않는다.** `tests/test_hubstore.py`에 더한다:

```python
def test_old_database_is_rebuilt_and_registry_kept(self):     # Review Focus 5
    save_registry(self.state_dir, ["/work/a"])
    old = sqlite3.connect(self.state_dir / DB_NAME)
    old.execute("PRAGMA journal_mode=WAL")
    old.execute("CREATE TABLE repo (id INTEGER PRIMARY KEY, owner TEXT, name TEXT, plane_workspace TEXT)")
    old.execute("PRAGMA user_version = 1"); old.commit()
    # 연결을 닫지 않아 -wal·-shm이 남아 있는 상태
    self.assertTrue((self.state_dir / f"{DB_NAME}-wal").exists())
    store = HubStore(self.state_dir)
    self.assertEqual((store.repos(), load_registry(self.state_dir)), ([], ["/work/a"]))
    with sqlite3.connect(store.path) as conn:
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
    old.close()

def test_same_owner_name_on_two_forges_are_two_repos(self):
    a = self.store.upsert_repo("o", "n", "/a", "")
    b = self.store.upsert_repo("o", "n", "/b", "", forge="other")
    self.assertNotEqual(a, b)
```

`_repo_tracker_workspace`가 저장된 저장소를 찾을 때도 `(forge, owner, name)`으로 맞춘다.

- [ ] **Step 2: 실패 확인** — Expected: `SCHEMA_VERSION` 1 ≠ 2 등 FAIL.
- [ ] **Step 3: 구현한다**
- [ ] **Step 4: 통과와 기준값 확인** — Run: `python3.9 -m unittest tests.test_hubstore tests.test_hubsync tests.test_hubview tests.test_hubcli tests.test_dashboard tests.test_hooks tests.test_baseline -v`. Expected: `OK`. `test_hub`·`test_session_start`가 실패하면 밖으로 나가는 이름이 바뀐 것이다.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "refactor(hub)!: DB의 소스·열 이름을 도구 중립으로 바꾼다(스키마 2)"`

---

### Task 19: 일지 수집의 호출 수와 전체 수집 표시

**Files:**
- Modify: `L/adapters.py:15-20`, `L/worklog_plane.py:60-65`, `L/hubsync.py:460-527`
- Modify (시험): `tests/test_hubsync.py:740-876`, `tests/test_dashboard.py:236-250`(가짜 일지 저장소에 `calls = 0`), `tests/test_worklog_plane.py`

**Interfaces:**
- `WorklogStore`에 `calls: int`를 더한다. `PlaneWorklog.calls`는 속성이며 원시 클라이언트의 `calls`가 정수면 그 값, 아니면 0이다(`FakePlane.calls`는 목록이다).
- `sync_worklog`는 `pm.calls`만 읽는다(`getattr(pm, "client", pm)` 삭제).
- `mark_worklog_full`은 `{"at", "source_digest", "schema": SCHEMA_VERSION}`을 쓴다. `worklog_full_due`는 `schema`가 지금 값과 다르면 `True`다.

DB를 다시 만들어도 `hub-worklog.json`은 DB 밖에 남는다. 이 표시가 없으면 새 DB에는 하루 동안 최근 두 달의 일지만 있게 된다(설계 8.5절).

- [ ] **Step 1: 실패하는 시험을 쓴다**

```python
def test_worklog_mark_from_another_schema_forces_full(self):
    mark_worklog_full(self.state_dir, _now(), PM_URL)
    path = self.state_dir / "hub-worklog.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    self.assertEqual(data["schema"], SCHEMA_VERSION)
    del data["schema"]                                   # 스키마 1이 남긴 파일
    path.write_text(json.dumps(data), encoding="utf-8")
    self.assertTrue(worklog_full_due(self.state_dir, _now(), PM_URL))

def test_worklog_run_records_adapter_calls(self):
    class Counting:
        calls = 0
        def list_entries(self, from_, to, user=None):
            self.calls += 3
            return []
    self.assertEqual(sync_worklog(self.store, Counting(), PM_URL, _now, self.events.append, True).api_calls, 3)
```

`tests/test_worklog_plane.py`에 더한다(설계 9절 1단계 완료 조건 3의 일지 댓글):

```python
def test_real_fixture_worklog_comments(self):
    snapshot, expected = require_fixture(self, "worklog_comments")
    read = 0
    for comment in snapshot["worklog_comments"]:
        entry = parse_comment(comment, snapshot["workspace"])
        self.assertEqual(None if entry is None else asdict(entry), expected["worklog_entries"][comment["id"]])
        read += entry is not None
    self.assertEqual(read, expected["counts"]["worklog_comments"])
    self.assertGreaterEqual(read, 1)
```

- [ ] **Step 2: 실패 확인** — Expected: `KeyError: 'schema'`.
- [ ] **Step 3: 구현한다**
- [ ] **Step 4: 통과 확인** — Run: `python3.9 -m unittest tests.test_hubsync tests.test_dashboard tests.test_worklog_plane tests.test_baseline -v`.
- [ ] **Step 5: 공통 확인, 커밋** — `git commit -m "fix(hub): DB를 다시 만들면 일지도 전체를 다시 수집한다"`

---

### Task 20: 계약 시험 틀

**Files:**
- Create: `tests/contract/__init__.py`, `tests/contract/tracker_contract.py`, `tests/contract/pm_contract.py`, `tests/contract/forge_contract.py`, `tests/contract/worklog_contract.py`, `tests/contract/test_plane_contract.py`, `tests/contract/test_gitea_contract.py`

**Interfaces:**
- Consumes: `WorkTracker`, `PmAdapter`, `ForgeAdapter`, `WorklogStore`, `FakePlaneServer`, `FakeGiteaServer`.
- Produces: 두 번째 구현(3·4단계)은 아래 환경 클래스만 구현하면 같은 사례를 돌린다. 사례 클래스는 `unittest.TestCase`를 상속하지 않는 믹스인이다(직접 실행되지 않게).

```python
class TrackerEnv(Protocol):
    tracker: WorkTracker
    project: ProjectInfo
    me: str
    def seed_item(self, title: str, kind: StateKind, *, labels: Sequence[str] = (), assignees: Sequence[str] = (),
                  parent: Optional[str] = None, blocked_by: Optional[Sequence[str]] = None) -> str: ...   # 항목 코드
    def seed_comment(self, code: str, author: str, lines: Sequence[str], at: datetime) -> None: ...
    def remove_state(self, kind: StateKind) -> None: ...
    def item_state(self, code: str) -> Optional[StateKind]: ...
    def item_labels(self, code: str) -> set[str]: ...
    def item_assignees(self, code: str) -> tuple[str, ...]: ...
    def comment_count(self, code: str) -> int: ...
```

`blocked_by`의 값은 `seed_item`이 돌려준 코드이며, 각 환경이 자기 방식(Plane은 `차단:` 줄과 원천 표식)으로 심는다. Plane 환경은 **HTTP 가짜 서버** 위의 `PlaneClient`를 쓴다.

| 파일 | 사례(메서드 이름) |
|---|---|
| `tracker_contract.py` | `test_comment_lines_round_trip`(`[착수] …`, `ref=`, `<>&"'`, 백틱, 한글), `test_rival_start_is_cancelled`, `test_claim_rejects_and_take_over`, `test_status_translation`(`end --fail` → 읽으면 `canceled`), `test_missing_state_fails_before_any_comment`, `test_status_labels_keep_other_labels`, `test_blocked_items_are_released_when_blockers_finish`, `test_parent_is_not_ready`, `test_error_kinds_map_to_exit_codes`(401 → `AuthError`, 500 → `UnavailableError`) |
| `pm_contract.py` | `test_unknown_project_key_is_partial_not_found`, `test_no_current_cycle_is_none`, `test_cycle_failure_keeps_projects`(뒤 둘은 `sync_repo`를 거쳐 결과 `partial`) |
| `forge_contract.py` | `test_lists_follow_pages`(이슈 120개), `test_auth_error`(401), `test_rate_limit_then_success`(429), `test_server_error_is_unavailable`, `test_redirect_is_refused`, `test_draft_pull`, `test_runs_feed_ci_failure_count`(`count_ci_failures` 결과 1) |
| `worklog_contract.py` | `test_body_round_trip`(여러 줄, 마크업 문자, 코드 블록 기호), `test_same_id_is_not_posted_twice`, `test_resend_after_lost_response`, `test_duplicate_month_item_is_reused`, `test_other_authors_comments_are_ignored`, `test_offline_is_unavailable` |

설계 9절은 일지 시험을 "규격 시험으로 옮긴다"고 적는다. 지금 시험(`tests/test_worklog_plane.py`)은 기존 단언을 지키기 위해 지우지 않고, 같은 행동을 규격 시험으로 **더한다.**

- [ ] **Step 1: 사례와 Plane·Gitea 환경을 작성한다** — 사례의 단언은 규격의 타입만 본다(`PlaneClient`·HTML을 보지 않는다). 재시도 대기는 생성자의 `sleep`을 빈 함수로 바꾼다.
- [ ] **Step 2: 사례가 실제로 잡는지 확인한다** — `PlaneTracker.add_comment`의 이스케이프를 잠시 빼고 돌린다. Expected: `test_comment_lines_round_trip` FAIL. 되돌린다.
- [ ] **Step 3: 통과 확인** — Run: `python3.9 -m unittest discover -s tests/contract -t . -v`. Expected: 25개 `OK`.
- [ ] **Step 4: 공통 확인, 커밋** — `git commit -m "test(contract): 어댑터 계약 시험"`

---

### Task 21: 전체 검증

**Files:**
- Modify: 검사가 드러낸 결함이 있으면 그 파일. `tests/baseline*`는 제외한다.

**Interfaces:**
- Consumes: Task 1~20의 결과.
- Produces: 아래 확인의 출력 원문을 담은 보고. Task 22의 시작 조건이다.

- [ ] **Step 1: 로컬 CI 전체** — 모두 커밋한 상태에서 Run: `bash scripts/ci-local.sh all`. Expected: 요약의 `lint test secrets sast deps matrix install`이 모두 `통과`.
- [ ] **Step 2: 기준값 불변과 노출 검사** — Run: 공통 확인의 "기준값 불변"(종료 0), `python3 ci/scan_exposure.py --range master..HEAD`(`노출 없음`).
- [ ] **Step 3: 시험 수정 감사** — 기준은 **원본 코드 `a7bb453`부터 최종 `HEAD`까지**다.
  - 기존 파일의 변경: `git diff --diff-filter=MR a7bb453..HEAD -- tests`. Task 1의 `tests/fakes.py` 변경(`stable_ids`)과 Task 3 이전의 변경도 여기에 들어간다.
  - 삭제: `git diff --diff-filter=D --name-only a7bb453..HEAD -- tests`(Expected: 출력 없음. 채집 도구와 그 시험은 추가했다 지워 이 비교에 안 보인다). 기존 시험 메서드의 삭제는 아래 명령으로 `파일·클래스 경로·메서드 이름`을 비교해 찾는다. 이름이 같아도 클래스가 다르면 다른 시험이다.

    ```bash
    python3 - <<'PY'
    import ast, subprocess, sys
    from pathlib import Path

    BASE = "a7bb453"

    def git(*args):
        return subprocess.run(["git", *args], check=True, capture_output=True, encoding="utf-8").stdout

    def methods(source, path):
        found = set()

        def walk(node, classes):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.ClassDef):
                    walk(child, (*classes, child.name))
                elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if child.name.startswith("test_"):
                        found.add((path, ".".join(classes), child.name))
                else:
                    walk(child, classes)

        walk(ast.parse(source, filename=path), ())
        return found

    names = git("ls-tree", "-r", "--name-only", BASE, "--", "tests").splitlines()
    paths = [p for p in names if Path(p).name.startswith("test_") and p.endswith(".py")]
    errors = [] if paths else ["읽기 실패: 기준 커밋에서 시험 파일을 찾지 못함"]
    removed = []
    for path in paths:
        if not Path(path).is_file():
            errors.append(f"삭제된 파일: {path}")
            continue
        try:
            before = methods(git("show", f"{BASE}:./{path}"), path)
            after = methods(Path(path).read_text(encoding="utf-8"), path)
        except (OSError, UnicodeError, SyntaxError, subprocess.CalledProcessError) as exc:
            errors.append(f"읽기 실패: {path}: {type(exc).__name__}")
            continue
        removed += sorted(before - after)
    for item in removed:
        print("삭제된 시험: " + " · ".join(item))
    for line in errors:
        print(line)
    print(f"파일 {len(paths)}개, 삭제된 시험 {len(removed)}개, 오류 {len(errors)}개")
    sys.exit(2 if errors else 1 if removed else 0)
    PY
    echo "audit rc=$?"
    ```

    Expected: 마지막 줄이 `audit rc=0`. `rc=1`이면 출력한 시험을 하나씩 아래 분류 표에 근거와 함께 넣는다(옮기거나 이름을 바꾼 것은 새 위치를 적는다). `rc=2`(삭제된 파일, 읽기 실패)는 감사가 끝나지 않은 것이므로 실패다.
  - 새 파일은 **따로 분류**한다(감사 대상의 기대값 변경이 아니다): 기준값(`test_baseline.py`, `baseline_clock.py`, `baseline/`), 고정 자료(`fixtures/plane_real/`, `fixtures_replay.py`), 계약 시험(`contract/`), 그 밖의 새 시험 파일. 목록은 `git diff --diff-filter=A --name-only a7bb453..HEAD -- tests`.
  - 기존 파일에서 **삭제하거나 바꾼 기대값을 하나씩** "허용하는 시험 수정"의 네 종류 중 하나와 근거로 분류해 표로 보고한다. 새로 더한 단언은 개수만 적는다. 사용자에게 보이는 문구, JSON 키, 종료 코드, Plane 쓰기 본문·순서, 이전 해시의 기대값이 바뀐 것이 있으면 실패다.
- [ ] **Step 4: 공통 코드의 의존 확인** — Run: `grep -nE "from ledger\.(plane|gitea)" plugins/forge-ledger/ledger/{work,check,flows,migrate_apply,hubsync,hubview,hubcli,logcli,adapters,documents,migration_target,errors}.py; echo "grep rc=$?"`. Expected: 출력 없이 `grep rc=1`. 이 식은 `plane_tracker`·`plane_documents`·`plane_migration`도 잡는다(`logcli.py`의 `ledger.worklog_plane`은 일지 저장소를 만드는 곳이라 대상이 아니다). 남으면 중립 모듈에서 가져오도록 바꾼다.
- [ ] **Step 5: 설계 대응 확인** — 설계 9절 1단계의 "만드는 것"과 완료 조건 1~4를 한 줄씩 확인 근거(시험 이름)와 함께 보고한다. 완료 조건 5는 Task 22이다. 완료 조건 3은 `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_plane_tracker tests.test_work tests.test_plane_migration tests.test_worklog_plane -v 2>&1 | grep -E "real_fixture|synthetic_fixture"`로 확인한다. 대상은 실자료 시험 4개 `test_real_fixture_work_comments`, `test_next_matches_old_output_on_real_fixtures`, `test_real_fixture_attribute_markers`, `test_real_fixture_worklog_comments`와 합성 자료 시험 3개 `test_synthetic_fixture_blocked_items`, `test_synthetic_fixture_blocked_next`, `test_synthetic_fixture_visible_markers`다. `tests/fixtures/plane_real/`이 없으면 실패다. 실자료 시험은 `ok`이거나, `expected.json`의 `missing`에 있는 종류라서 `skipped 'missing: <종류>'`여야 한다. 합성 자료 시험은 `ok`여야 한다. 그 밖의 건너뜀은 실패다. **보고에 건너뛴 시험과 이유의 목록을 남기고**(없으면 "없음"), 그 종류의 완료 조건 3은 미충족으로 적는다. `graphify` 명령이 있으면 `graphify update .`를 실행한다(`AGENTS.md`).

  사용자 결정: 합성 시험으로 대체(실자료 증거 아님).
- [ ] **Step 6: 고친 것이 있으면 커밋하고 Step 1을 다시 실행한다** — `git commit -m "fix: 1단계 전체 검증에서 나온 문제"`

---

### Task 22: [메인 실행] Plane 실서버 점검

**Files:**
- 없음(저장소를 바꾸지 않는다). 결과는 보고에만 남기며 실제 식별 값은 적지 않는다.

**Interfaces:**
- Consumes: Task 3의 "바꾸기 전" 결과와 상태 폴더 사본, Task 21의 통과.
- Produces: 설계 9절 1단계 완료 조건 5의 판정.

- [ ] **Step 1: 옛 상태 폴더 사본으로 새 코드를 실행한다** — Task 3에서 저장한 상태 폴더를 한 번 더 복사해 `FORGE_LEDGER_STATE_DIR`로 지정한다(이 작업의 모든 명령에 같은 값을 쓴다. 실제 상태 폴더는 새 코드로 건드리지 않는다). `ledger sync`. Expected: 등록 목록이 남고 DB가 다시 만들어지며, 일지가 전체 수집된다.
- [ ] **Step 2: 전후 비교** — `ledger next`가 `next.txt`와 같다(그 사이에 Plane에서 바뀐 항목은 이유를 적는다). 일지는 Task 3의 `range.env`를 읽어 **같은** `FROM`·`TO`로 비교한다(Step 4에서 새 기록을 만들기 **전에** 한다). Task 3 Step 1의 방법으로 `PLUGIN`을 정해 확인한 뒤, Task 3의 **건수 명령**을 실행해 `remote`·`pending`·`both`를 각각 `log-counts.txt`와 비교하고, Task 3의 `hub-count.txt` 명령으로 센 허브 일지 건수를 `hub-count.txt`·`remote`와 비교한다. 로컬 미전송과 허브(원격 수집)는 섞어 세지 않는다. 차이가 있으면 그 사이에 새로 올라간 기록인지 확인해 이유를 적는다. 보고에는 건수만 남긴다. `status --json`의 키 구조가 `status.json`과 같다. 매니페스트가 있으면 `migrate preview`의 종류별 개수가 같다.
- [ ] **Step 3: 작업 주기** — 시험용 항목에서 `work start → note → verify → end`. Plane 화면의 댓글·상태·담당자가 이전 버전과 같은 모양인지 본다.
- [ ] **Step 4: 작업 일지** — `log add → log sync → log show`. 새 기록이 한 번만 올라간다.
- [ ] **Step 5: 허브** — `ledger sync`와 `ledger status`. `gitea`·`plane` 줄과 수치가 Step 2 전과 같은 모양이다.
- [ ] **Step 6: (선택) `python3 tests/e2e/run_p1_e2e.py`** — Expected: 마지막 줄 `E2E OK`.

어느 단계든 다르면 병합하지 않고 차이를 기록해 수정 작업을 만든다. 점검이 끝나면 Task 3의 "바꾸기 전" 결과 폴더와 상태 폴더 사본, 이 작업의 사본을 지운다.
