# Linear·GitLab 연결 2단계 프로필·저장 방식·훅 정책 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 저장소별로 연결과 기록 위치를 고르고, 개인 Plane 일지로 회사 기록이 흘러가지 않게 하면서 프로필을 설정하지 않은 사용자의 동작을 보존한다.

**Architecture:** 저장소 밖의 프로필 파일을 검증하고, 저장소별로 판정한 설정을 명령·허브·훅이 공유한다. 사실과 이력은 `RecordStore`(기록 읽기·쓰기 규격), 작업 일지는 별도 목적지를 거친다. 메모리 방식에서는 사람이 설정한 지시문과 아직 저장되지 않은 내용을 출력하고 AI가 후속 기록을 수행한다.

**Tech Stack:** Python 3.9+ 표준 라이브러리, 부분 YAML(설정 파일 문법), unittest, 로컬 HTTP 가짜 서버, SQLite, POSIX 파일 잠금.

**Spec:** `forge-ledger/docs/superpowers/specs/2026-12-01-linear-gitlab-adapters-design.md` 3.1, 5, 6.1·6.9·6.10, 7.1~7.3·7.8, 8.2·8.3·8.5, 9절 2단계, 11.3·11.5, 12절. 설계와 이 계획을 함께 읽는다. 출발점은 1단계 끝 `e9eb72b`다.

## Global Constraints

- Python 3.9, 3.10~3.13. 외부 패키지 추가 없이 기존 표준 라이브러리, 2칸 들여쓰기 YAML, POSIX `fcntl`을 쓴다. `ruff` 줄 길이 120, `mypy --strict`, 커버리지 하한 81%.
- 기본 프로필과 유효한 파일의 미대응 저장소는 1단계와 같은 출력·종료 코드·파일 바이트·Plane 쓰기 순서와 본문·호출 수 상한을 지킨다. `method_version: 1`, 이력 헤더·기존 참조·이전 해시·`Entry` 필드·일지 대기 파일·허브 등록 목록을 보존한다.
- `tests/test_baseline.py`, `tests/baseline_clock.py`, `tests/baseline/`, `tests/fixtures/plane_real/`은 동결한다. 기준값 갱신 모드를 쓰지 않는다. 실패하면 실제 동작을 고친다.
- 2단계에서 사용하는 서비스는 Plane·Gitea다. 선택한 `linear`·`gitlab` 종류는 설정 결과에 보존한다. 그 연결이 필요한 명령만 `guard_command`에서 “아직 지원하지 않음”과 종료 5를 낸다. `profile show`, `fact add`, 일지와 훅 정책은 해당 연결 없이 동작한다. 모르는 종류는 설정 오류 1. **일지 대상** `worklog: linear`는 D80의 설정 오류 1이다. 서비스 미지원은 인증·요청·쓰기보다 먼저 판정한다. 일반 서비스 오류 2, 충돌 3, 노출 4. 일지 명령은 기존 거부 코드 1과 문구를 유지한다.
- 이름 있는 프로필에 URL을 지정하면 `token_env`(토큰이 든 환경 변수의 이름)도 있어야 한다. 파일에 토큰 값을 저장하지 않는다. 실제 회사 식별자·서버·도구 이름·주소·토큰·계정을 코드·문서·시험·로그·커밋에 넣지 않는다. 예시는 `example-memory`, 임시 경로, 실행 중 만든 가짜 값만 쓴다.
- `agent-memory`에서는 저장소 트리 변화 0건. 일지 대상 `agent-memory`·`off`에서는 새 로컬 일지와 Plane 일지 쓰기 0건. `decide`의 Plane 결정 문서 갱신은 일지 쓰기와 별개다. 메모리 서버 호출·저장 성공 추정은 금지한다. 허브 데이터는 상태 폴더에 둔다.
- 실행은 herdr 서브 세션당 작업 하나, 아래 번호순이다. 각 커밋을 검토한 뒤 다음 작업으로 간다. 중간 커밋은 설치·배포하지 않는다. 서브 세션은 실서비스·자격 증명·push·PMT(작업 관리 도구) 쓰기를 사용하지 않는다. 마지막 두 작업은 메인이 실행한다.
- 3단계의 GitLab 환경 변수·userConfig 필수 해제·기본 MCP 서버 이름 확대, 4단계의 Linear 인증·실행기·`init --profile`은 각각 해당 단계에서 구현한다. 여기서는 Plane 저장소 항목을 손으로 적는다.

## Review Focus

1. 프로필 파일의 끊긴 링크·열기 실패·이름 있는 파이프를 “파일 없음”으로 오인하면 개인 연결로 간다. 진짜 부재만 기본값이며 읽기 오류는 즉시 차단한다. 작업 1·2·4.
2. 선택 원격이 없거나 git 조회가 실패한 경우, 경로 `team`과 `team-old`를 혼동하면 다른 프로필이 선택된다. 조회 오류와 미설정, 경로 조각 경계를 따로 시험한다. 작업 3.
3. 같은 서버·작업 공간에서 서로 다른 토큰 변수를 지정했는데 어댑터를 재사용하면 다른 권한으로 읽는다. 두 프로필·두 자격을 한 번의 허브 대조에서 시험한다. 작업 5·14.
4. 저장소 이름이나 본문에 `{kind}`가 있거나 긴 항목 때문에 남는 길이가 부족해도 치환은 한 번이고 찾기 안내는 온전한 한 줄이다. 작업 6·10·16.
5. 손상된 파일 또는 선택되지 않은 프로필 때문에 MCP(외부 도구 연결 규약) 검사가 빠지지 않게 한다. 서버 부분과 도구 부분에 같은 글자가 있을 때의 차이도 시험한다. 작업 18.

---

## 파일 구조와 검증 방법

기준 폴더는 `forge-ledger/`다. 파일 표기의 `P/`는 `plugins/forge-ledger/`, `L/`은 `plugins/forge-ledger/ledger/`다. 줄 번호 대신 `e9eb72b`의 함수 이름을 기준으로 찾는다.

| 책임 | 파일과 생성·수정 작업 번호 | 주요 소비·검증 작업 번호 |
|---|---|---|
| 설정 읽기·판정 | `L/profiles.py` 1·2, `L/miniyaml.py` 1, `L/settings.py` 3·4·8, `L/config.py` 4 | 5~18의 명령·훅, 19·21의 문서 예시 |
| 연결 선택과 오류 | `L/factory.py` 5, `L/errors.py` 5·6 | 8·11·12·14·15 |
| 기록·작업 흐름 | `L/records.py` 6·9, `L/work.py` 6·9·10, `L/flows.py` 6·9·10 | 11·16·20·21 |
| 명령 분기 | `L/cli.py` 7·8·9·10, `L/logcli.py` 11 | 15·16·19~23 |
| 허브 | `L/hubsync.py` 3·12·13·14, `L/hubcli.py` 12·13·14, `L/hubstore.py` 14 | 15·19·21·23 |
| 훅 | `P/hooks/session_start.py` 15·16, `P/hooks/stop.py` 17, `P/hooks/pre_tool_use.py`·`P/hooks/hooks.json` 18 | 19·21·22 |
| 사용 안내와 최종 검증 | 사용 안내·버전 19, 명령·스킬 20, 명령 및 미대응 계약 시험 21 | 메인 실측 22·23 |

각 작업의 `Files`와 Step 5의 `git add` 목록이 수정 범위다. 소비 작업은 해당 인터페이스를 사용하거나 검증한다.

**공통 확인 G** — 각 작업의 전체 시험·동결 검사 후 해당 작업의 파일만 커밋하고, **그 커밋 뒤에** 정적 검사를 실행한다. 검증 전용 작업은 같은 HEAD에서 검사한다. 각 보고에 명령·종료 코드·시험 수와 처음 실패한 단언을 적는다. 열거한 대상 시험은 아래 전체 시험에 추가한다.

```bash
PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest discover -s tests -t .
git diff --quiet e98a655 -- tests/test_baseline.py tests/baseline_clock.py tests/baseline
git diff --quiet e9eb72b -- tests/fixtures/plane_real/
# 위 세 명령은 각각 OK, 종료 0, 종료 0. 커밋 후 아래를 실행한다.
bash scripts/ci-local.sh lint
```

커밋한 HEAD를 복제하는 검사이므로 커밋 뒤 lint 통과를 확인한다. lint 실패 시 같은 작업에서 원인을 수정해 `fix:` 커밋을 추가하고 전체 시험·동결 검사·새 HEAD의 lint를 다시 통과시킨다. 기존 커밋은 amend하지 않는다. 일반 시험과 자식 프로세스의 프로필 경로는 작업 1에서 격리한다. 종료 작업에서 `bash scripts/ci-local.sh all`의 일곱 항목도 확인한다. 시험은 실제 서비스 대신 `TemporaryDirectory`, 주입한 환경, 기존 `FakePlaneServer`·`FakeGiteaServer`를 사용한다. CLI(명령줄 인터페이스) 단언의 `rc, out, err`는 `ledger.cli.main(argv, env)`의 반환값과 캡처한 두 출력이다. 시험의 `before`·`after`는 임시 저장소와 상태 폴더의 `worklog/` 각각에서 상대 경로·종류·파일 바이트를 비교한 값이다. 실제 판정은 저장소와 상태 폴더가 서로 바깥에 있는 배치에서 검증한다. 빈 폴더·잠금 파일·추적하지 않는 파일도 센다. 준비한 git 내부 자료는 비교 전에 고정한다. 가짜 서버 요청 수는 준비가 끝난 직후부터 센다. 코드 단언은 각 시험의 핵심이며 자료 준비는 해당 시험에 둔다.

미지원 명령과 명시 경로의 프로필·미지원 종류·프로젝트 누락에 따른 등록 거부 시험은 저장소와 **전체 임시 상태 폴더**를 비교한다. 폴더 자체의 부재, DB(데이터베이스)·등록 목록·잠금·속도 제한 파일까지 포함한다. 이때는 클라이언트·제한기·허브 잠금·DB 생성자를 각각 관찰한다. 메모리 기록 시험은 각 명령 직후 저장소와 `worklog/`를 비교하고, 과거 개인 기록을 보내는 명시적 `log sync`는 별도 구간에서 전송 표시를 비교한다.

### Task 1: 프로필 파일 경로와 읽기 오류를 구분한다

**Files:**

- Create: `L/profiles.py`, `tests/test_profiles.py`
- Modify: `L/miniyaml.py`, `tests/__init__.py`
- Test: `tests/test_profiles.py`

**Interfaces:**

- Consumes: 주입한 환경과 기존 `miniyaml.loads(text)`.
- Produces: `profiles_path(env: Mapping[str,str]) -> Optional[Path]`, `read_profile_mapping(env: Mapping[str,str]) -> Optional[dict[str,Any]]`, `loads(text: str, *, reject_duplicates: bool = False) -> dict[str,Any]`. 경로나 파일이 없으면 읽기 결과는 `None`, 빈 일반 파일은 빈 매핑이다.

- [ ] **Step 1. `test_profile_file_errors_and_duplicates` 시험을 작성한다.**

```python
self.assertIsNone(profiles_path({}))
self.assertIsNone(read_profile_mapping({}))
self.assertIsNone(read_profile_mapping(missing_env))
with self.assertRaises(ValueError): read_profile_mapping(broken_link_env)
with self.assertRaises(ValueError): loads("k: a\nk: b", reject_duplicates=True)
self.assertEqual(loads("k: a\nk: b")["k"], "b")
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_profiles -v`. 파일 읽기 함수와 중복 검사 인자가 없다.

- [ ] **Step 3. 프로필 파일 경로와 읽기 오류를 구분한다.**

명시적 `FORGE_LEDGER_PROFILES_FILE` → `XDG_CONFIG_HOME/forge-ledger/profiles.yml` → 주입한 `HOME/.config/forge-ledger/profiles.yml` 순으로 선택한다. 세 변수가 모두 없으면 실제 사용자 홈을 조회하지 않고 파일 부재로 처리한다. 읽는 과정에서 폴더를 만들지 않는다. 경로 우선순위, 일반 파일 링크, 진짜 부재와 끊긴 링크·디렉터리·FIFO(이름 있는 파이프)·권한 거절·UTF-8 오류를 각각 시험한다. FIFO는 열어 대기하지 않는다.

프로필에서만 중복 검사를 켜고 매핑뿐 아니라 목록의 첫 키·후속 키·자식 매핑 키도 검사한다. 파서 예외의 원문 값은 내보내지 않고 위치·키·행만 알린다. 기존 호출의 덮어쓰기 동작을 시험한다.

`tests/__init__.py`에서 `Path(tempfile.gettempdir()) / f"forge-ledger-{uuid.uuid4().hex}" / "profiles.yml"` 경로만 정한다. 무작위 이름의 폴더와 파일은 생성하지 않는다. 이 경로로 `FORGE_LEDGER_PROFILES_FILE`을 덮어써 자식 프로세스도 상속하게 한다. 프로필 전용 시험은 자기 임시 경로를 명시하고 우선순위 시험은 주입 딕셔너리에서 상위 변수를 뺀다. 환경을 비우고 다시 만드는 동결 시험은 기존 임시 HOME·XDG를 사용한다.

- [ ] **Step 4. 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 두 동결 검사를 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/profiles.py \
    plugins/forge-ledger/ledger/miniyaml.py \
    tests/__init__.py \
    tests/test_profiles.py
git commit -m "feat(profile): 프로필 파일 경로와 읽기 오류 구분"
bash scripts/ci-local.sh lint
```

### Task 2: 프로필 스키마와 수동 저장소 항목을 검증한다

**Files:**

- Modify: `L/profiles.py`, `tests/test_profiles.py`
- Test: `tests/test_profiles.py`

**Interfaces:**

- Consumes: 작업 1의 `read_profile_mapping(env)`와 설계 7.1절의 파일 모양.
- Produces: `load_profiles(env: Mapping[str,str]) -> ProfileFile`. `ProfileFile`은 `profiles: dict[str,Profile]`, `rules: tuple[Match,...]`, `repos: tuple[RepoEntry,...]`와 모든 프로필에서 합친 `secret_check_mcp: tuple[str,...]`를 가진다.
- Produces: `render_instruction(template: str, kind: str, repo: str) -> str`는 원본 틀의 두 자리만 한 번 치환한다. `render_search_hint(instructions: Instructions, repo: str) -> str`는 이 함수를 써서 찾기 줄을 만들고 치환 후 한 줄·1~512자를 검사한다. 오류에는 원문을 넣지 않는다.

- [ ] **Step 1. `test_profile_schema_and_manual_entry` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
with self.assertRaises(ValueError): load_profiles(bad_env)
self.assertEqual(file.repos[0].projects[0].key, "APP")
self.assertEqual(profile.hooks, HookPolicy(True, True, False))
self.assertEqual(file.secret_check_mcp, ("example-memory",))
self.assertEqual(render_instruction("{repo}", "사실", "{kind}"), "{kind}")
self.assertEqual(len(render_search_hint(search_at_limit, repo_name)), 512)
with self.assertRaises(ValueError): render_search_hint(search_over_limit, repo_name)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_profiles -v`. 매핑을 ProfileFile로 바꾸는 로더가 없다.

- [ ] **Step 3. 파일 매핑을 검증해 ProfileFile을 만든다.**

읽기 결과 `None`은 내장 기본 프로필만 제공한다. 빈 매핑은 필수 profiles가 빠진 설정 오류다.

`Profile(storage, worklog, tracker_conn, forge_conn, hooks, instructions, secret_check_mcp)`, `Connection(kind, url, workspace, token_env, client_id, redirect_uri)`의 연결 필드는 문자열(미지정은 빈 문자열), `HookPolicy(session_summary, auto_sync, stop_worklog)`는 bool, `Instructions(record: tuple[str,...], search: str)`. `Match(remote: str, path: str, profile: str)`의 선택자는 정확히 하나. `RepoEntry`는 같은 선택자와 종류·프로젝트 목록을 추가로 가진다. 프로젝트 값은 기존 `PlaneProject(key,title,default)` 모양을 공유한다. 메모리 Plane 항목의 YAML은 `repos[].plane.projects[]`이며 workspace는 연결에서 얻는다.

설계 7.1 표의 필수 키·허용 키·형식·상호 조건을 모든 항목에서 검사한다. `default` 재정의, 없는 프로필 참조, 매핑 안의 `token`, URL만 있는 연결, 공백뿐인 MCP 패턴, `hooks.pre_tool_use`, 잘못된 on/off, 일지 대상과 Stop의 충돌은 오류다. `record`는 비어 있지 않은 한 줄 문자열 목록, `search`는 비어 있지 않은 한 줄(치환 후 최대 512자, 초과하면 설정 오류). storage 또는 worklog가 메모리면 둘 다 필수다. 알려진 미래 연결은 형식만 검증해 보관한다(Linear workspace와 저장소 항목의 team·project_id·project_name 포함). 유효한 미래 프로필의 존재만으로 다른 저장소를 막지 않는다. 오류에는 위치·키·행 번호만 사용한다.

시험 표에 알 수 없는 키, 정수/bool 혼입, 설정된 URL에 변수 이름 누락, 예약 이름, 손상된 미선택 프로필, 빈 파일과 정상 부재를 넣는다. `worklog: linear`는 “아직 지원하지 않음” 설정 오류다.

파일을 읽을 때는 실제 입력 문자열을 예외에 포함할 수 있는 하위 파서 오류도 프로필 전용 메시지로 바꾼다. 환경 변수 이름은 유효한 변수 식별자 하나여야 한다. 지시문이 필요한 곳에서는 치환 전에도 줄바꿈·빈 줄을 거부하고, 선택된 저장소 이름을 아는 작업 4가 `render_search_hint`를 호출한다. 치환 결과에 줄 구분자가 들어가는 경우도 거부한다.

저장소 항목과 프로필 종류의 일치, 프로젝트 블록의 필수 키, repo-ledger 항목의 도구 블록 금지는 파일 전체를 읽을 때 검사한다. 유효한 미선택 미래 프로필과 형식이 잘못된 미선택 항목을 서로 다른 시험으로 둔다. 선택한 저장소에 실제 ledger.yml이 함께 있는지처럼 디스크 접근이 필요한 검사는 작업 4에서 수행한다.

아래는 작업 4·9·11·12·19·21에서 공유할 최소 수동 설정이다. 시험에서는 주입한 HOME 아래에 `profile-test/sample`을 만들고, 가짜 서버는 표준 환경으로 연결한다. 규칙만 맞는 경우는 repos 항목을 생략한 같은 파일로 시험한다.

```yaml
profiles:
  sample:
    storage: agent-memory
    worklog: agent-memory
    tracker:
      kind: plane
    forge:
      kind: gitea
    hooks:
      stop_worklog: off
    secret_check_mcp:
      - example-memory
    instructions:
      record:
        - "{repo}의 {kind} 기록을 지정한 시험 도구에 저장하라"
        - "도구 결과를 확인하고 저장 여부를 알려라"
      search: "{repo}의 이전 기록은 시험 도구에서 찾는다"
rules:
  - path: "~/profile-test"
    profile: sample
repos:
  - path: "~/profile-test/sample"
    profile: sample
    tracker: plane
    forge: gitea
    plane:
      projects:
        - key: APP
          title: 계획
          default: true
```

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/profiles.py \
    tests/test_profiles.py
git commit -m "feat(profile): 프로필과 수동 저장소 항목 검증"
bash scripts/ci-local.sh lint
```

### Task 3: 저장소 항목과 경로·원격 규칙의 우선순위를 정한다

**Files:**

- Create: `L/settings.py`, `tests/test_profile_match.py`
- Modify: `L/hubsync.py`, `tests/test_hubsync.py`
- Test: `tests/test_profile_match.py`, `tests/test_hubsync.py`

**Interfaces:**

- Consumes: 작업 2의 `ProfileFile`, 기존 `Repo.discover`와 허브의 `_git_remote_url` 호출 계약. 기존 `hubsync._git`의 프로세스 실행은 settings로 옮긴다.
- Produces: `normalize_remote(raw: str) -> str`, `select_profile(repo: Repo, file: ProfileFile, env: Mapping[str,str]) -> Selection`. `Selection(name: str, reason: str, entry: Optional[RepoEntry])`, reason은 `repo`, `rule`, `default`.
- Produces: `settings.selected_remote(root: Path) -> Optional[str]`. 내부 git 실행 함수는 settings 한 곳에 둔다. 허브 `_git_remote_url(path: Path) -> str`는 원격 부재와 git 명령의 비정상 종료, 프로세스 실행 예외를 구별해 기존 허브 문구로 변환한다.

- [ ] **Step 1. `test_remote_equivalence_and_path_boundaries` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual({normalize_remote(s) for s in variants}, {"host/group/sub/repo"})
self.assertEqual(selected.reason, "repo")
self.assertEqual(sibling.name, "default")
self.assertEqual((linked_rule.reason, linked_entry.reason), ("rule", "repo"))
with self.assertRaises(ValueError): select_profile(repo, conflicting, env)
with self.assertRaisesRegex(RepoResolveError, "^git 원격 조회 실패$"): hub_remote_for_failed_query()
with self.assertRaisesRegex(RepoResolveError, "^git 원격 주소를 읽지 못했다$"): hub_remote_for_missing_remote()
with self.assertRaisesRegex(RepoResolveError, "^git 원격 주소를 읽지 못했다$"): _git_remote_url(broken_git_config_repo)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_profile_match tests.test_hubsync -v`. 저장소의 프로필과 근거를 얻을 수 없다.

- [ ] **Step 3. 저장소 항목과 경로·원격 규칙의 우선순위를 정한다.**

`hubsync._git`의 타임아웃·종료 상태·출력 처리를 settings의 비공개 함수로 이동한다. 프로세스 실패는 원문 없는 `ValueError`로 변환하고 `selected_remote`와 허브 래퍼가 같은 조회 구현을 거친다. 실제 네트워크는 쓰지 않는다. `forge-ledger.remote` 우선, 없으면 origin. 호스트·경로를 대소문자 무시로 비교하고 방식·사용자·포트·끝의 슬래시·.git을 제거한다. 허브의 Gitea owner/name 두 조각 제한과 프로필 매칭은 별개다. 정규식에서 패턴의 일반 문자를 이스케이프하고 `*`만 슬래시까지 포함해 전체 문자열과 비교한다. `rules[].path`와 `repos[].path` 모두 주입한 HOME으로 `~`를 확장하고 `Path.resolve(strict=False)`로 정규화한다. `Repo.at`의 실제 루트와 각각 경로 조각의 조상 관계 또는 정확한 일치로 비교한다. 링크인 HOME 아래에서 규칙·정확 항목은 각각 선택되고 형제 team-old는 기본값인 시험을 둔다.

repos는 원격 또는 루트 경로 정확히 일치, 두 항목이면 같은 프로필이어도 오류. 정확한 항목 하나가 rules 전체에 우선한다. rules의 같은 프로필 중복은 허용, 서로 다른 이름은 오류. git 저장소 밖 또는 원격 미등록이면 경로만 쓴다. 원격 선택자가 있을 때 진짜 비저장소·선택 원격 부재는 정상(로컬 git 목록과 반환 상태로 판별), 프로세스 오류·시간 초과·깨진 git 설정은 안전한 오류. 기존 `git_toplevel`이 실패를 전부 None으로 합치므로 이것만으로 비저장소라고 단정하지 않는다. 원격 선택자가 없을 때는 불필요한 원격 조회를 하지 않는다. 시험은 임시 git의 https·ssh·scp, 사용자·포트·대문자·하위 그룹, 두 별칭 원격, 같은/다른 rules, repo+rule 동시 일치, team-old·비저장소와 git 실패 대역을 포함한다.

`settings`는 `hubsync`를 import하지 않는다. 공유 조회 구현은 git 명령이 반환한 비정상 종료와 실행·시간 초과·출력 해독 예외를 서로 구별해 전달한다. 프로필 판정은 깨진 git 설정에서 원문 없는 `ValueError`로 중단한다. 허브의 `_git_remote_url`은 원격 부재와 `get-url`의 모든 비정상 종료에 `RepoResolveError("git 원격 주소를 읽지 못했다")`를 낸다. 깨진 git 설정을 앞선 설정 조회에서 발견해도 같은 문구를 쓴다. 실행·시간 초과·출력 해독 예외에는 `RepoResolveError("git 원격 조회 실패")`를 유지한다. 두 오류 문구와 `sync_paths`가 실패한 경로 다음 경로까지 처리하는 회귀 시험을 `tests/test_hubsync.py`에 둔다. settings는 비밀값이 없는 설정 오류만 낸다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/settings.py \
    plugins/forge-ledger/ledger/hubsync.py \
    tests/test_hubsync.py \
    tests/test_profile_match.py
git commit -m "feat(profile): 저장소별 프로필 대응 판정"
bash scripts/ci-local.sh lint
```

### Task 4: 저장 방식과 추적 도구 설정을 합성한다

**Files:**

- Create: `tests/test_repo_settings.py`
- Modify: `L/settings.py`, `L/config.py`, `tests/test_config.py`
- Test: `tests/test_repo_settings.py`, `tests/test_config.py`

**Interfaces:**

- Consumes: 작업 2·3, `Repo.at/discover`, `load_config`, `LedgerConfig.projects`.
- Produces: `resolve_settings(start: Path, env: Mapping[str,str], *, exact_root: bool = False, strict_config: bool = False) -> RepoSettings`; `RepoSettings(repo, profile, reason, storage, tracker, tracker_conn, forge, forge_conn, hub_workspace, projects, worklog, hooks, instructions, search_line, secret_check_mcp, config_path, state_dir, has_repo_entry)`. projects는 `tuple[PlaneProject,...]`, 상태 폴더는 Path, config_path는 Optional[Path]다. `select_profile`과 파일 로딩은 합성과 별도로 호출할 수 있다.
- `hub_workspace: str`는 허브 등록용 값이다. `search_line: Optional[str]`에는 메모리 기록 또는 메모리 일지가 사용하는 검증된 최종 찾기 문구를 둔다. 나머지는 `None`이다.

- [ ] **Step 1. `test_storage_authority_and_future_kinds` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual((s.profile, s.storage, s.worklog), ("default", "repo-ledger", "plane"))
self.assertEqual(tuple(p.key for p in memory.projects), ("APP",))
self.assertFalse(rule_only.has_repo_entry)
future = resolve_settings(future_repo, env)
self.assertEqual((future.tracker, future.forge), ("linear", "gitlab"))
self.assertEqual((future.storage, future.worklog), ("agent-memory", "off"))
self.assertEqual((file_settings.tracker_conn.workspace, file_settings.hub_workspace), (profile_ws, ledger_ws))
self.assertEqual((manual.hub_workspace, manual.search_line), (standard_ws, expected_hint))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_repo_settings tests.test_config -v`. 선택된 미래 종류와 유효한 저장 방식·훅·일지 설정을 함께 반환할 수 없다.

- [ ] **Step 3. 저장 방식과 추적 도구 설정을 합성한다.**

기본은 환경 연결, hooks 셋 모두 켬(Stop에서 worklog_auto를 별도로 본다). repo-ledger의 도구·workspace·프로젝트는 ledger.yml을 읽고, 이름 있는 프로필의 연결 종류와 일치해야 한다. 파일이 없으면 연결 종류와 빈 projects. agent-memory는 .ledger/ledger.yml의 존재(끊긴 링크 포함)가 충돌, 저장소 항목의 두 종류와 연결 종류가 일치해야 한다. repo-ledger 항목에 도구 블록이 있거나 메모리 항목에 도구·프로젝트 블록이 빠지면 설정 오류다. 대응 규칙만 있는 메모리 저장소는 유효하고 프로젝트는 비어 있다. CLI 작업 연결의 workspace 기본값은 기존 환경값, 허브의 등록 workspace는 구성된 프로젝트의 소속이다. 둘을 혼동하지 않는다.

`load_config_text`의 기존 직접 호출은 1단계 문구를 보존한다. 설정 합성용 판독은 기존 YAML 파서를 공유하고 종류 값을 읽기 전에 현재 Plane 전용 필드부터 요구하지 않는다. 설정 합성용 파싱에서는 알려진 미래 선택자를 자료로 읽어 `RepoSettings.tracker/forge`에 그대로 담는다. 기본·이름 있는 프로필, 규칙만 맞는 프로필을 각각 시험한다. 정의하지 않은 값·타입·서로 다른 블록·망가진 설정은 설정 오류다. 미지원 여부는 작업 8의 `guard_command`에서 명령이 요구하는 연결별로 판단한다. 미지원 판단에 인증은 필요 없다. 진짜 부재 외의 repo 설정 I/O 오류를 은폐하지 않는다. 1단계 work의 FIFO·일반 파일 링크·상위 설정 발견 정책, 명시 init의 정확한 폴더는 보존한다. 기본 명령의 오류 우선순위는 작업 8의 두 단계 판정으로 보존한다.

이름 있는 Plane의 CLI workspace는 명시한 profile.tracker.workspace → 표준 환경 순이다. 허브가 repo-ledger 프로젝트를 읽을 때는 기존 ledger.yml의 workspace를 우선 사용하고, agent-memory 항목에서는 연결 workspace를 사용한다. 프로젝트가 있는 수동 항목에서 연결 workspace가 생략되면 표준 환경을 사용한다. 프로젝트 설정이 없는 파일 저장소는 기존 허브의 빈 값을 유지한다. 파일·프로필·표준 값을 모두 다르게 둔 시험과 수동 예시의 표준 대체 시험을 둔다. 메모리 지시문이 있으면 `render_search_hint(instructions, repo.name)`의 결과를 `search_line`에 그대로 담는다. 기본 CLI가 원래 쓰던 표준 workspace 오류 우선순위도 동결 시험으로 확인한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/settings.py \
    plugins/forge-ledger/ledger/config.py \
    tests/test_repo_settings.py \
    tests/test_config.py
git commit -m "feat(profile): 저장 방식과 프로젝트 설정 합성"
bash scripts/ci-local.sh lint
```

### Task 5: Plane·Gitea 연결과 오류 출력에서 자격을 분리한다

**Files:**

- Modify: `L/factory.py`, `L/errors.py`, `tests/test_factory.py`, `tests/test_errors.py`
- Test: `tests/test_factory.py`, `tests/test_errors.py`

**Interfaces:**

- Consumes: 작업 2의 `Connection`, 작업 4의 `RepoSettings`, 기존 `TrackerBundle`·`make_plane_client`·`PlaneSettings.from_env`.
- Produces: `connection_env(conn: Connection, env: Mapping[str,str]) -> dict[str,str]`와 `redact_connection_error(message: str, env: Mapping[str,str], connections: Sequence[Connection]) -> str`. 기존 생성 함수의 kind 인자 경로를 유지하고, 판정한 연결에 대해서만 만든 복사본을 전달한다.

- [ ] **Step 1. `test_custom_token_never_falls_back_to_standard` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(effective.get("FORGE_LEDGER_PLANE_TOKEN", ""), "")
self.assertEqual(env, before_env)
self.assertNotIn(custom_value, safe_message)
self.assertNotIn(fake_server.base_url, safe_message)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_factory tests.test_errors -v`. 지정한 환경 변수만 쓰는 연결과 새 오류 출력 계약이 없다.

- [ ] **Step 3. Plane·Gitea 연결과 오류 출력에서 자격을 분리한다.**

Plane URL·workspace·토큰, Gitea URL·토큰을 각각 프로필의 지정값 또는 기존 표준 값에서 얻는다. token_env가 지정됐고 그 값이 없으면 빈 값으로 덮어 표준 토큰이 다른 서버로 가지 않게 한다. 공유 제한기의 기존 서버·자격별 키를 유지한다. 일지 생성자에는 원래 env를 전달한다. 실사용 토큰(표준 두 토큰과 지정된 변수)·연결 주소는 오류에 내지 않는다. 긴 값부터 가리고 줄바꿈·기존 find_secrets 처리를 유지한다. 기본 경로에 없는 값은 기존 안전한 문구에 영향을 주지 않는다. 별도 서버 둘 또는 요청 관찰 대역에서 선택된 자격만 쓰고 원래 환경은 그대로인지 검증한다.

`errors.ServiceError` docstring에 “문구에 주소·토큰을 넣지 않는다”를 명시한다. 허브가 예외 문자열을 그대로 출력하므로 어댑터 경계에서는 서버 응답 원문도 전달하지 않는다. 합성 자격과 주소를 포함하는 예외를 만들어 최종 출력 검사에도 재사용한다.

전파된 예외를 출력하는 log·hub 경계에서도 연결 오류 가림을 적용한다(작업 11·14). 구성 파일 경로를 노출하는 profile show의 정상 출력은 값 가림 대상 오류 출력과 분리한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/factory.py \
    plugins/forge-ledger/ledger/errors.py \
    tests/test_factory.py \
    tests/test_errors.py
git commit -m "feat(factory): 프로필별 연결과 오류 가림"
bash scripts/ci-local.sh lint
```

### Task 6: 두 기록 저장 방식과 기록 안내 형식을 구현한다

**Files:**

- Create: `L/records.py`, `tests/contract/test_record_store.py`
- Modify: `L/errors.py`, `L/flows.py`, `L/work.py`, `tests/test_work.py`
- Test: `tests/contract/test_record_store.py`, `tests/test_work.py`

**Interfaces:**

- Consumes: `HistoryEntry`, `format_entry`, `append_entry`, 기존 `facts`·`history` 파서와 `find_exposures`, 작업 2의 `Instructions`.
- Produces: `RecordStore`의 `add_fact(text: str, ref: str, today: date) -> str`, `add_history(entry: HistoryEntry) -> str`, `recent_decisions(limit: int) -> Optional[list[str]]`, `recent_facts(limit: int) -> Optional[list[str]]`, `search_hint() -> Optional[str]`. `RepoLedgerStore(root: Path)`, `AgentMemoryStore(repo_name: str, instructions: Instructions, *, search_line: Optional[str] = None)`, `make_record_store(settings: RepoSettings) -> RecordStore`, `record_notice(instructions: Instructions, kind: str, repo: str, fields: Sequence[tuple[str,str]]) -> str`.

- [ ] **Step 1. `test_same_records_in_two_stores` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(disk.add_fact("사실", "근거", today), "F1")
self.assertEqual(memory.recent_decisions(3), None)
lines = AgentMemoryStore("sample", instructions).add_fact("인계 시험", "점검 근거", today).splitlines()
start = lines.index("----- 기록할 내용 시작 -----")
end = lines.index("----- 기록할 내용 끝 -----", start + 1)
self.assertEqual(lines[start + 1:end], ["종류: 사실", "저장소: sample", "내용: 인계 시험", "근거: 점검 근거"])
self.assertEqual(tree_after, tree_before)
for field, value in invalid_memory_fact_fields:
    with self.subTest(field=field), self.assertRaises(ValueError) as caught:
        add_memory_fact_with_raw_field(field, value)
    self.assertNotIn(value, str(caught.exception))
    self.assertEqual(snapshot_tree(memory_repo), before_invalid_call)
self.assertEqual(file_fact_bytes_with_multiline_ref, legacy_fact_bytes)
with self.assertRaisesRegex(work.WorkError, "^값이 필요함: 내용$"):
    work.fact_add(repo, "", "", today)
self.assertEqual((empty_file_fact_rc, empty_file_fact_out, empty_file_fact_err), (1, "", "값이 필요함: 내용\n"))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.contract.test_record_store tests.test_work -v`. RecordStore의 두 구현이 없다.

- [ ] **Step 3. 두 기록 저장 방식과 기록 안내 형식을 구현한다.**

`work.fact_add`의 파일 검증·번호 부여·저장과 `work.render_next`의 최근 결정·사실 정렬 블록을 `RepoLedgerStore`로 이동한다. 이 커밋에서 기존 `fact_add(repo, ...)`와 `render_next(..., repo, ...)`도 그 저장소에 위임한다. `tests/test_work.py`의 직접 호출로 같은 사실 ID·바이트와 같은 날짜의 역입력 순서를 확인한다. 같은 시나리오를 두 구현에 적용한다. 파일 방식은 기존 사실 ID·Active·날짜·이력 행·빈 파일 헤더, 정렬(동일 날짜면 역입력 순서)과 보기 줄을 보존한다. 파일 방식 add_history의 반환은 빈 문자열(기존 CLI가 완료 메시지를 만든다). 메모리는 add마다 안내를 반환하고 기존 ID 조회·사실 번호 부여·로컬 읽기·쓰기가 없다. recent_*는 둘 다 None, search_hint는 치환한 한 줄이다.

첫 줄은 정확히 `forge-ledger: 파일에 쓰지 않았다. 아직 저장되지 않은 기록이다.` 다음에 record 줄, `----- 기록할 내용 시작 -----`, 기록 종류별 필드, `----- 기록할 내용 끝 -----`를 넣는다. 사실 안내의 두 경계 사이에는 `종류: 사실`, `저장소: {repo}`, `내용: <사실 내용>`, `근거: <출처>` 네 줄만 이 순서로 쓴다. 기록 줄은 작업 2의 `render_instruction`을 사용한다. 찾기의 kind는 “결정과 사실”이다. 팩터리는 `settings.search_line`을 전달하고, 설정 없이 직접 생성한 메모리 저장소만 `render_search_hint`로 최종 문구를 얻는다. `search_hint()`는 보관한 문자열을 반환한다. 알 수 없는 중괄호·본문·치환 결과 속 중괄호는 리터럴이다. 테스트에서 저장소 이름을 `{kind}`로 놓고 재치환이 없는지 본다. 틀 자체는 사용자 설정이므로 검사하지 않고, 사용자 입력 및 치환에 들어갈 저장소 이름과 실제 기록 필드는 출력/쓰기 전에 검사한다. 파일 방식에 적용할 기존 입력 규칙과 메모리 방식 노출 거부를 둘 다 시험한다. 모듈 간 순환 import를 만들지 않도록 records는 work·flows의 상위 실행 함수를 import하지 않는다.

메모리 사실은 정규화 전의 사실 내용·근거·저장소 이름을 검사한다. 어느 필드에든 줄 구분자가 있거나 한 줄이 시작 또는 끝 경계선과 같으면 원문 없는 `ValueError`로 거부한다. 세 필드 각각에 개행 및 두 경계선을 넣어 저장소에서 발생한 `ValueError`에 원문이 없고 호출 전후 쓰기가 0건인지 확인한다. 메모리 방식의 공개 명령 검증은 작업 9에서 수행한다. 파일 방식은 기존 내용 줄 합치기와 여러 줄 근거의 저장 바이트를 유지한다.

두 구현이 공통으로 검사하는 필드(사실 내용, 결정 제목 등)에 같은 노출값을 넣어 add_fact/add_history를 호출하면 공통 검사 예외가 발생하고 파일·출력 변화는 0건이어야 한다. 모듈 순환 없이 이 예외를 CLI의 `SecretFound` 경로와 공유하려면 `SecretFound`와 그 부모 `FlowError`의 정의를 errors.py로 옮기고 flows.py에서 기존 이름으로 다시 내보낸다. 기존 worklog의 `WorklogError`는 그대로 둔다.

`WorkError`도 `errors.py`에 정의한다. `_line`과 `require_clean`의 구현은 `records.py`로 옮겨 각각 `errors.WorkError`와 `errors.SecretFound`를 사용한다. `work.py`는 세 이름을 기존 이름으로 명시적으로 다시 내보내고 같은 구현을 호출한다. `records.py`에서 `work.py`를 가져오는 경로는 두지 않는다. `tests/test_work.py`에서 빈 내용의 파일 `fact add`를 직접 호출해 `work.WorkError`와 문구를 확인하고, 기존 CLI(명령줄 인터페이스)로 실행해 종료 1·빈 표준 출력·동일한 오류 문구를 검증한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/records.py \
    plugins/forge-ledger/ledger/errors.py \
    plugins/forge-ledger/ledger/flows.py \
    plugins/forge-ledger/ledger/work.py \
    tests/test_work.py \
    tests/contract/test_record_store.py
git commit -m "feat(records): 파일 및 메모리 기록 규격"
bash scripts/ci-local.sh lint
```

### Task 7: 프로필 판정 결과를 명령줄에 표시한다

**Files:**

- Create: `tests/test_profile_cli.py`
- Modify: `L/cli.py`
- Test: `tests/test_profile_cli.py`

**Interfaces:**

- Consumes: 작업 3·4의 선택·합성과 `cli.main(argv,env)`, `_build_parser`.
- Produces: `ledger profile show [--repo <경로>]`. 다른 명령의 실행 경로는 작업 8에서 연결한다.

- [ ] **Step 1. `test_profile_show_reports_selection_without_credentials` 시험을 작성한다.**

```python
self.assertEqual(rc, 0)
self.assertIn("linear", future_out)
self.assertIn(str(state_dir), out)
self.assertNotIn(token, out)
self.assertEqual((conflict_rc, invalid_rc, requests), (1, 1, []))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_profile_cli -v`. profile show 명령이 없다.

- [ ] **Step 3. 프로필 판정 결과를 명령줄에 표시한다.**

show는 프로필 이름·근거(저장소 항목/규칙/기본)·저장 방식·두 도구·일지 대상·훅 세 값·전체 추가 검사 목록·설정 파일과 상태 폴더 경로를 표시한다. 주소·토큰·원시 원격·지시문은 출력하지 않는다. repo_parent와 명령 뒤 --repo 양쪽을 처리한다. 정상·미대응·충돌·잘못된 파일·미지원 연결을 CLI로 확인한다. 설정 경로 세 변수가 모두 없으면 파일 경로 자리에 ‘미지정’을 표시한다. 미래 도구 이름도 조회만으로 표시한다.

- [ ] **Step 4. 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 두 동결 검사를 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/cli.py \
    tests/test_profile_cli.py
git commit -m "feat(cli): 저장소별 프로필 판정 결과 표시"
bash scripts/ci-local.sh lint
```

### Task 8: 명령에 필요한 연결과 저장 방식을 쓰기 전에 검사한다

**Files:**

- Modify: `tests/test_profile_cli.py`, `L/cli.py`, `L/settings.py`, `tests/test_work.py`
- Test: `tests/test_work.py`, `tests/test_profile_cli.py`

**Interfaces:**

- Consumes: 작업 7의 프로필 판정과 작업 5의 연결, `cli.main(argv,env)`와 `_build_parser`.
- Produces: `guard_command(settings: RepoSettings, command: str, subcommand: str) -> None`. `work`에는 판정한 Plane 연결로 만든 `TrackerBundle.tracker`를 전달한다.

- [ ] **Step 1. `test_guard_precedes_credentials_input_and_writes` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual((rc, out, requests, after), (5, "", [], before))
self.assertIn("지원하지 않음: agent-memory 저장 방식에서는", err)
self.assertEqual(init_rc, 1)
self.assertIn("ledger init --profile", init_err)
self.assertEqual(
    (future_next_rc, future_next_out, future_next_requests, future_next_after), (5, "", [], future_next_before)
)
self.assertIn("ledger.yml", bad_encoding_stderr)
self.assertEqual((wrong_block_rc, valid_linear_work_rc), (1, 5))
self.assertEqual((whole_state_after, created_clients, entered_locks), (whole_state_before, [], []))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_profile_cli tests.test_work tests.test_baseline.BaselineTest.test_error_precedence -v`. 메모리 저장소에서도 기존 plan 경로를 탄다.

- [ ] **Step 3. 명령별 가드를 연결한다.**

일반 명령은 먼저 프로필 파일을 검증하고 경로를 선택한다. 메모리/이름 있는 프로필은 합성과 가드부터 수행한다. 기본·미대응은 예약 종류를 판별하되 일반 ledger.yml 오류를 즉시 던지지 않는다. `work`는 기존 strict_config 방식으로 인증보다 먼저 오류, 기존 `fact add`는 기본 저장소에서 설정 본문 없이 기존 발견 규칙대로 동작한다. 기본·이름 있는 프로필 모두 필요한 연결이 미래 종류일 때만 즉시 5다. 일반 손상은 그 명령이 원래 설정을 요구한 시점에 전파한다. 따라서 환경도 없는 next는 2, 유효한 환경+깨진 설정의 next는 1, 이미 초기화된 init은 기존 문구다. 기본값 검사를 위해 범용 except로 *프로필* 오류를 삼키지 않는다. `init --repo`는 발견 대신 지정 폴더 자체에 대응하며, 메모리 기본 init은 1과 --profile 안내. `migrate check`는 프로필 파일이나 추적기 없이 매니페스트만 검사한다. log와 hub는 작업 11·12의 자체 진입점을 사용한다.

메모리에서 plan new/check/get/put, migrate preview/apply 전부 CLI로 실행해 종료 5, 설계 6.1의 명령별 문구, 요청·파일 변화 0건을 단언한다. 인증 환경과 입력 파일이 없어도 같은 결과여야 한다. 설계 6.1의 Linear `plan`·`decide`·`migrate preview/apply`·원격 생성 `init` 및 2단계에서 아직 제공하지 않는 어댑터를 실제 요구하는 `work`·`next`·허브 분기를 구분한다. 추적기가 `linear`인 유효한 저장소에서 자격 없이 `next`를 실행해 종료 5·요청 0건·파일 변화 0건을 검사한다. 가드는 필요한 종류만 검사한다(예: Plane 결정에 쓰지 않는 forge가 GitLab이어도 허용). 미래 종류의 `profile show`·`fact add`, `log`와 훅 정책은 이 거절 대상에서 제외한다. 알 수 없는 종류는 1. 유효한 설정+work 성공, 읽을 권한만 제거한 *유효한* 파일과 잘못된 인코딩에서 work는 1·요청 0·안전한 ledger.yml 파일명. 기존 `test_work_rejects_invalid_config_before_requests`의 `tracker: linear` + `plane:` 행은 잘못된 블록이므로 종료 1과 요청 0을 유지한다. `method_version: 1`, `tracker: linear`, `linear.workspace`·`team`과 프로젝트 하나를 갖춘 유효한 파일을 별도로 작성해 자격 없는 `work`의 종료 5·요청 0을 검사한다. 거부 시험은 공통 G의 전체 상태 비교와 생성자 미호출까지 확인한다. 기존 FIFO 시험의 파서 호출 감시 대상은 새 로더 경계로 옮긴다. `_run_plan_check`의 source 타입은 `UnitDocSource`로 낮춘다. CLI 오류 출력에는 작업 5의 가림을 적용한다.

작업 8의 메모리 `fact add`, Plane `decide`와 Plane `next`는 저장소 연결 전까지 개인 경로를 막는 **중간 커밋 전용** 종료 5다. 연결 종류 때문에 거부하는 영구 가드와 별도 분기로 둔다. 이 단계의 대상 시험은 임시 5·빈 출력·무쓰기를 확인한다. 9에서 fact·Plane decide, 10에서 Plane next의 임시 분기와 해당 5 단언을 각각 정상 반환 시험으로 교체한다. Linear 추적기를 요구하는 decide·next의 종료 5 시험은 계속 유지한다. 허브의 명시 경로/전체 대조 종료 코드 변환은 작업 12가 맡는다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/cli.py \
    plugins/forge-ledger/ledger/settings.py \
    tests/test_work.py \
    tests/test_profile_cli.py
git commit -m "feat(cli): 연결 사용 전 명령별 미지원 판정"
bash scripts/ci-local.sh lint
```

### Task 9: 사실·결정·계획 이력을 판정한 저장 방식으로 보낸다

**Files:**

- Modify: `L/flows.py`, `L/cli.py`, `L/work.py`, `L/records.py`, `tests/test_flows.py`, `tests/test_profile_cli.py`
- Test: `tests/test_flows.py`, `tests/test_profile_cli.py`

**Interfaces:**

- Consumes: `make_record_store`, `record_notice`, `DocumentStore`, `HistoryEntry`, 판정한 `projects`와 명령 가드.
- Produces: `decide_for_settings(settings: RepoSettings, docs: DocumentStore, title: str, project: str, body: str, today: date) -> str`(CLI가 출력할 결과). 기존 `decide`, `record_decision`, `append_decision`의 이력 객체·튜플 반환은 이전기와 기존 호출자에게 유지한다.
- Produces: `AgentMemoryStore(repo_name: str, instructions: Instructions, *, search_line: Optional[str] = None, decision_body: str = "")`. 결정 안내를 만들 때 본문을 키워드 인자로 넘긴다. 작업 6의 기존 호출도 그대로 동작한다.

- [ ] **Step 1. `test_memory_decision_updates_only_the_plane_document` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual((rc, after), (0, before))
self.assertEqual(len(decision_updates), 1)
self.assertEqual(worklog_requests, [])
self.assertIn("본문", out)
self.assertNotIn("결정 기록 완료", out)
self.assertEqual((future_fact_rc, future_tracker_calls), (0, []))
self.assertEqual((file_secret_rc, memory_secret_rc, secret_updates), (4, 4, []))
self.assertEqual((file_repo_name_rc, memory_repo_name_rc, memory_name_requests), (0, 4, []))
self.assertEqual((invalid_fact_rc, invalid_fact_out, invalid_fact_writes), (1, "", []))
self.assertNotIn(invalid_raw_field, invalid_fact_err)
self.assertEqual((plane_decide_rc, linear_decide_rc), (0, 5))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_profile_cli tests.test_flows tests.test_migrate_apply_plane -v`. 직전 커밋의 메모리 임시 가드 때문에 지원 대상 fact·Plane decide의 정상 반환 단언이 5로 실패한다.

- [ ] **Step 3. 사실·결정·계획 이력을 판정한 저장 방식으로 보낸다.**

CLI fact add는 원본 내용·근거를 선택한 저장소에 전달하고 반환을 한 번 출력한다. 파일은 작업 6에서 옮긴 기존 정규화와 바이트를 보존한다. 메모리는 줄 합치기 전에 작업 6의 필드 형식을 검사한다. 각 필드의 개행·경계선 입력은 공개 CLI에서 종료 1, 원문 미출력, 파일·서버 변화 0을 확인한다. 메모리는 사실 ID 없이 내용·근거를 안내한다. decide의 프로젝트 선택을 settings.projects 기반으로 분리한다. 이름 키는 등록 필수, *는 default 필수. 파일 방식 decide는 현재 `find_secrets`와 행 형식 검사를 유지한다. 메모리 방식은 안내에 들어갈 제목·본문·대상·저장소 이름을 `find_exposures`로 원격 쓰기 전에 검사한다. `find_secrets`와 `find_exposures`는 현재 같은 함수다. 동일한 민감 본문은 두 방식에서 모두 4·갱신 0이다. 별도 시험은 깨끗한 제목·본문에 저장소 이름만 합성 노출값으로 바꿔 파일 결정은 기존대로 성공하고 메모리 결정은 요청 전에 4가 되는지 확인한다. 저장소 항목 누락은 --profile 안내. 결정 ID 생성은 파일 방식의 기존 중복 검사·호출 순서를 유지한다. 메모리 방식은 저장소 파일을 읽지 않고 결정 문서의 기존 절에서 D- 식별자를 수집해 충돌을 피하며 이미 읽은 문서를 재사용한다.

Plane 문서 추가와 history_ref 생성은 공통으로 한 번 한다. 파일 방식은 새 `RecordStore.add_history`를 거쳐 이전과 같은 바이트와 결과. 메모리는 `AgentMemoryStore(repo_name, instructions, *, search_line: Optional[str] = None, decision_body: str = "")`를 이 호출에서만 `search_line=settings.search_line`과 실제 본문으로 생성해 `add_history`의 제목·프로젝트·결정 ID·참조와 함께 본문을 경계선 안의 “본문” 필드에 담는다. 본문을 `HistoryEntry.detail`에 섞어 이력 한 줄 검증을 깨지 않는다. 원격 거절 시 안내나 성공을 내지 않는다. init은 현재 빈 헤더만 만들고 결정 행을 쓰지 않는다. 파일 저장소의 `ensure_history() -> None`으로 빈 파일 초기화만 위임하고 plan_new의 append를 add_history로 바꾸되 기존 rollback(실패 시 복원)과 migration의 반환·해시를 유지한다. 파일 방식 출력·쓰기 요청 순서를 기준값으로 검증한다.

`test_plan_new_history_failure_restores_ledger_yml`과 `test_plan_new_reports_when_ledger_restore_fails`의 실패 대역을 실제 호출되는 `RepoLedgerStore.add_history`로 옮긴다. `OSError`를 주입해 메서드 호출 1회를 단언하고, 첫 시험은 설정·이력 바이트와 원격 프로젝트 복구, 둘째는 복원 오류 안내와 원격 복구 단언을 유지한다.

미래 연결(linear·gitlab)을 선택한 파일/메모리 프로필에서 `fact add`는 추적기 요청 없이 각각 기존 사실 바이트/미저장 안내를 낸다. 시험은 두 방식의 사실·결정과 * 선택, 제목/본문/근거/저장소 이름 노출, 장식 문자가 있는 본문, 미등록 키, 원격 실패를 포함한다. 민감 본문은 stdout에 없고 원격 쓰기 0. 1단계에서 이월한 flows의 결정 쓰기 전 검사 설명과 work._post의 재시도 중복 설명을 복원하고 flows.py·work.py와 test_flows.py의 관련 import 배치를 정리한다.

1단계 최종 수정은 Plane 응답에 번호나 수정 시각이 누락된 경우의 이력 참조를 처리했다. 작업 9에서는 `PlaneDocuments.history_ref`를 그대로 호출하고 빈 revision/번호 회귀 시험을 보존한다. `_MAX_KEY_LEN`과 Plane 키 검증식의 중복은 저장 방식이 정하지 않으므로 이 작업에서 변경하지 않는다.

flows가 settings를 런타임 import하면 settings → flows.Repo와 순환할 수 있다. 타입 주석의 RepoSettings는 TYPE_CHECKING 아래에서 가져오고 기록 구현은 flows에 의존하지 않게 한다. `_check_secrets`에 기존 동작을 기대하는 일반 파일 명령을 한꺼번에 변경하지 않는다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/flows.py \
    plugins/forge-ledger/ledger/cli.py \
    plugins/forge-ledger/ledger/work.py \
    plugins/forge-ledger/ledger/records.py \
    tests/test_flows.py \
    tests/test_profile_cli.py
git commit -m "feat(records): 사실과 결정 명령의 저장 방식 적용"
bash scripts/ci-local.sh lint
```

### Task 10: 다음 작업 요약에 찾기 안내 한 줄을 보존한다

**Files:**

- Modify: `L/work.py`, `L/flows.py`, `L/cli.py`, `tests/test_work.py`, `tests/test_profile_cli.py`
- Test: `tests/test_work.py`, `tests/test_profile_cli.py`

**Interfaces:**

- Consumes: `RecordStore.recent_decisions/recent_facts/search_hint`, `RepoSettings.projects`, `WorkTracker.find_project`.
- Produces: `render_next(t: WorkTracker, project: ProjectInfo, repo: Union[RecordStore, Repo], now: datetime, *, limit: int = 1500) -> str`, `project_from_settings(settings: RepoSettings, tracker: WorkTracker) -> ProjectInfo`.

- [ ] **Step 1. `test_next_reserves_complete_search_line` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(out.splitlines().count(hint), 1)
self.assertNotIn("최근 사실", out)
self.assertLessEqual(len(out), 1500)
self.assertEqual(missing_project_requests, [])
self.assertEqual(no_default_error, "기본 프로젝트가 설정되지 않음")
self.assertEqual(render_next(t, project, repo=legacy_repo, now=now), legacy_text)
self.assertEqual((rule_only_rc, rule_only_out, rule_only_requests), (1, "", []))
self.assertIn("ledger init --profile", rule_only_err)
tracker_factory.assert_not_called()  # 규칙만 맞은 무자격 Plane next 회차
self.assertEqual((configured_plane_rc, valid_linear_rc), (0, 5))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_work tests.test_profile_cli tests.test_baseline.BaselineTest.test_next -v`. 직전 커밋에서 지원되는 메모리 Plane next가 임시 가드의 5로 끝나므로 종료 0·찾기 줄 단언이 실패한다.

- [ ] **Step 3. 다음 작업 요약에 찾기 안내 한 줄을 보존한다.**

기본 프로젝트 설정 없음·원격 프로젝트 없음의 기존 문구를 보존한다. 작업 8의 영구 미지원 종류 검사를 먼저 하고, 지원되는 메모리 Plane next에서는 CLI가 `make_tracker`를 호출하기 전에 `has_repo_entry`를 검사한다. 규칙만 맞은 메모리 저장소에서 자격 없이도 “ledger init --profile”과 수동 항목 안내를 낸다. 같은 rules만으로 work·fact add는 성공할 수 있다. 메모리는 점유 중·착수 가능 뒤에 찾기 한 줄을 예약하고 나머지 길이에서만 작업 줄을 줄인다. 1500을 넘는 자료와 빈 자료 모두 확인한다. option limit이 유효한 안내보다 작으면 안내만 온전히 돌려준다(훅은 작업 16에서 안내 공간을 먼저 확보). 파일 방식은 현재 빈 칸 제목·정렬·생략 수·limit=0 결과까지 유지한다. 세 번째 인자의 기존 이름 `repo`와 위치 순서를 유지한다. `Repo`면 작업 6의 `RepoLedgerStore`로 한 번 변환하고, 새 운영 CLI와 작업 16의 훅은 RecordStore를 직접 넘긴다. 기존 시험과 기존 호출부를 일괄 수정할 필요가 없다.

1단계 시험에는 기본 프로젝트가 빠진 경우가 없었다. `default_project`의 “기본 프로젝트가 설정되지 않음”을 default=false인 항목만 있는 입력으로 고정하고, 원격 프로젝트 탐색 0건을 단언한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/work.py \
    plugins/forge-ledger/ledger/flows.py \
    plugins/forge-ledger/ledger/cli.py \
    tests/test_work.py \
    tests/test_profile_cli.py
git commit -m "feat(next): 메모리 찾기 안내 공간 보존"
bash scripts/ci-local.sh lint
```

### Task 11: 일지 목적지와 전역 Plane 대기열을 분리한다

**Files:**

- Modify: `L/logcli.py`, `tests/test_logcli.py`
- Test: `tests/test_logcli.py`

**Interfaces:**

- Consumes: `resolve_settings(Path.cwd(), env)`, `record_notice`, `worklog.validate/new_entry`, 기존 `run_log`의 `make_store`·`now` 주입.
- Produces: 기존 `run_log(args, env, *, now, out, err, make_store) -> int` 계약과 `make_worklog_store(env)`를 유지한다. 메모리·off·Plane 각각에 add/show/init 경로를 제공한다.

- [ ] **Step 1. `test_log_destination_uses_cwd_and_sync_only_sends_old_plane_entry` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual((memory_add_rc, immediately_after_add, add_requests), (0, before_add, []))
self.assertIn("작업 일지", out)
self.assertNotIn(session_id, out)
self.assertEqual(sent_ids, [previous_plane_id])
self.assertEqual(future_memory_rcs, [0, 0, 0])  # add, show, init
self.assertEqual((sync_rc, sent_ids, newly_marked_ids), (0, [previous_plane_id], [previous_plane_id]))
self.assertEqual((notice_reject_rc, notice_reject_out, notice_reject_requests), (1, "", []))
self.assertTrue(notice_reject_err.startswith("기록 거부:"))
self.assertNotIn(raw_value, notice_reject_err)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_logcli tests.test_baseline.BaselineTest.test_worklog -v`. LocalLog 생성만으로 폴더가 생기고 모든 add가 Plane 전송을 시도한다.

- [ ] **Step 3. 일지 목적지와 전역 Plane 대기열을 분리한다.**

--repo는 표시할 저장소 이름이다. log는 항상 실제 cwd로 판정한다. 프로젝트 설정이 필요 없는 기본 log의 기존 오류 순서를 보존하고 명시한 설정 충돌과 깨진 프로필에서는 LocalLog·클라이언트 생성 전에 멈춘다. 미래 추적기·forge를 선택한 규칙만 있는 저장소에서도 `log add/show/init`은 세 일지 대상별 분기를 실행한다. 메모리·off는 세 명령의 종료 0·로컬 쓰기 0·요청 0, Plane은 표준 연결만 사용하고 추적기 호출은 0인지 시험한다. 분기 전에 LocalLog를 만들지 않는다(생성자가 worklog/를 만든다). agent-memory add는 기존 시각·오프셋/길이/노출 검사를 거쳐 본문·항목(--item)·지정 시각(--at)·저장소 이름을 기록할 내용에 넣는다. 세션 ID는 제외한다. log show는 찾기 한 줄, init은 할 일 없음, 셋 다 0. off는 add/show에 “일지를 쓰지 않습니다”, init에 할 일 없음, 모두 0. 두 목적지의 add/show/init에서 서버 호출 및 로컬 일지 폴더 생성 0. 거부 시 기존 “기록 거부:”·1, 시간 오류도 기존 문구다.

어느 유효한 프로필에서나 명시적 log sync는 기존 Plane 대기열만 표준 환경의 단일 연결로 보낸다. Plane 목적지의 add/show/init, 허브 일지 수집도 같은 표준 연결이다. 이름 있는 프로필의 추적 연결을 주입하지 않는다. 메모리 명령 직후와 명시적 sync 구간의 기준점을 따로 잡는다. 빈 큐와 과거 개인 대기가 있는 큐를 시험하고, 후자는 해당 ID의 댓글 1건과 `sent.json`의 전송 표시 변경만 기대한다(동기화 잠금은 기존 규격을 따른다). 개인 서버와 작업 추적 서버를 구별하고 회사 본문·ID가 뒤의 sync 요청 어디에도 없는지 검사한다. 잘못된 프로필에서는 sync도 기본 전송하지 않는다.

저장 방식은 repo-ledger이고 일지만 agent-memory인 조합도 시험한다. 이때 log show/add는 각각 `settings.search_line`과 `record_notice(settings.instructions, …)`를 사용한다. 512자 검색 줄은 `log show`에 그대로 출력되고 513자·치환 후 개행은 설정 오류다. 반대 조합(storage=agent-memory, worklog=plane)은 표준 Plane 일지를 사용한다. 허용되는 네 조합과 off를 분리해 검사한다.

서비스 오류를 출력하는 기존 _print_sync_error와 run_log의 except 경계에서 작업 5의 가림을 적용한다. 망가진 프로필일 때의 예외는 원문 값을 출력하지 않는다.

`run_log`에서 메모리 안내를 만드는 호출만 감싸 공통 `SecretFound`를 안전한 `WorklogError`로 변환한다. 앞선 `new_entry` 검사를 통과한 뒤 안내 함수만 이 예외를 내는 시험을 둔다. `기록 거부:`·종료 1·표준 출력 없음·원문 미출력·저장소와 상태 불변·요청 0을 단언한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/logcli.py \
    tests/test_logcli.py
git commit -m "feat(worklog): 프로필별 일지 경로 분리"
bash scripts/ci-local.sh lint
```

### Task 12: 허브에 프로필의 프로젝트 제목과 기본값을 등록한다

**Files:**

- Modify: `L/hubsync.py`, `L/hubcli.py`, `tests/test_hubsync.py`, `tests/test_hubcli.py`
- Test: `tests/test_hubsync.py`, `tests/test_hubcli.py`

**Interfaces:**

- Consumes: 작업 4의 `RepoSettings`, 작업 8의 `guard_command`, 기존 `RepoRef`, `sync_paths`, `register_repo`.
- Produces: `repo_ref(settings: RepoSettings, remote: str) -> RepoRef`. forge·tracker·workspace·프로젝트 키와 제목/default를 전달한다.

- [ ] **Step 1. `test_manual_repo_registration_uses_profile_projects` 시험을 작성한다.**

```python
self.assertEqual(project_attrs["title"], "계획")
self.assertTrue(project_attrs["default"])
self.assertEqual((rule_only_rc, writes_before_validation), (1, []))
self.assertEqual((future_repo_rc, future_requests, state_after), (5, [], state_before))
self.assertEqual((mixed_sync_rc, processed_good_paths), (2, [good_path]))
self.assertEqual((file_ref.tracker_workspace, manual_ref.tracker_workspace), (ledger_ws, standard_ws))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_hubsync tests.test_hubcli tests.contract.test_plane_contract tests.test_baseline.BaselineTest.test_hub -v`. 수동 등록의 프로젝트 제목을 읽지 못한다.

- [ ] **Step 3. 허브에 프로필의 프로젝트 제목과 기본값을 등록한다.**

명시 경로에서는 프로필 검증·미지원·프로젝트 항목 판정을 sync_lock/DB/등록 목록 쓰기보다 먼저 한다. 규칙만 맞은 메모리 경로는 --profile 안내(1), 허브가 사용할 미래 연결은 작업 8의 가드에서 5. 전체 대조에서는 프로필 파일 자체 오류를 먼저 처리하고 한 경로의 로컬 오류는 그 경로 요청 0·다른 경로 계속·기존 실패 요약 2로 보고한다. `run_hub`는 명시 경로의 `UnsupportedError`를 부모 `ServiceError`보다 먼저 받아 5로 변환한다. 전체 대조의 경로별 오류는 실패 결과로 누적한다. 혼합 시험은 서로 다른 수동 Plane 저장소 두 곳을 `sync --repo`로 각각 등록한다. 그런 뒤 한 경로만 프로필과 수동 저장소 항목을 서로 일치하는 유효한 미래 종류로 바꾸고 요청 관찰을 새로 시작한다. 경로 인자 없는 `sync`에서 바꾼 경로는 요청 0, 다른 경로는 처리 완료, 전체 종료는 2인지 확인한다. 명시 경로의 위 세 선행 검사에서 거부하면 전체 상태와 저장소가 그대로이고 잠금·DB·제한기·클라이언트 생성자가 모두 미호출이어야 한다. `repo_ref`는 `settings.hub_workspace`와 프로젝트 키·제목·기본 표시를 사용한다. 파일 workspace와 프로필 workspace가 다른 경우, 수동 항목이 표준 환경으로 대체된 경우를 등록 행까지 확인한다. _sync_tracker와 다른 복제 경로의 workspace 탐색에서 ledger.yml을 직접 다시 읽지 않는다. 기존 `RepoRef` 위치 인자와 시험 팩터리 계약은 기본값 또는 내부 호환 래퍼로 보존한다.

- [ ] **Step 4. 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 두 동결 검사를 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubsync.py \
    plugins/forge-ledger/ledger/hubcli.py \
    tests/test_hubsync.py \
    tests/test_hubcli.py
git commit -m "feat(hub): 프로필 기반 저장소 등록"
bash scripts/ci-local.sh lint
```

### Task 13: 재등록·소실 경로의 기존 역할을 보존하고 동명 충돌을 거부한다

**Files:**

- Modify: `L/hubsync.py`, `L/hubcli.py`, `tests/test_hubsync.py`, `tests/test_hubcli.py`
- Test: `tests/test_hubsync.py`, `tests/test_hubcli.py`

**Interfaces:**

- Consumes: 작업 12의 `repo_ref(settings, remote)`와 기존 `RepoRef`, DB(데이터베이스)의 등록 경로와 역할.
- Produces: `register_repo`·`sync_paths`에서 같은 경로의 기존 역할을 이어받고 식별이 모호한 등록을 거부한다.

- [ ] **Step 1. `test_reregister_preserves_roles_and_rejects_collisions` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual((collision_writes, missing_path_requests), ([], []))
self.assertEqual([(r.forge, r.tracker) for r in same_path_rows], [original_roles])
self.assertEqual((reregister_rc, registered_path_count), (0, 1))
self.assertEqual(collision_rc, 1)
self.assertIn("충돌", collision_err)
self.assertEqual((registry_after, rows_after, collision_requests), (registry_before, rows_before, []))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_hubsync tests.test_hubcli tests.contract.test_plane_contract tests.test_baseline.BaselineTest.test_hub -v`. ledger.yml이 사라진 경로의 기존 역할을 유지하지 못한다.

- [ ] **Step 3. 재등록 시 역할을 복원하고 경로 충돌을 검사한다.**

1단계 허브는 ledger.yml 없는 경로의 기본 RepoRef로 기존 tracker를 덮어쓸 수 있었다. 저장소 파일이 없다는 사실만으로 gitea/plane을 upsert에 전달하지 않는다. 명시 설정/메모리 항목 → 같은 경로의 기존 역할 → 신규 미대응 경로의 기본값 순이다. 경로의 소속이 모호하면 전송·중복 등록 없이 실패 처리한다. 서로 다른 forge/tracker 이름을 가진 DB 행을 시험으로 심어 경로 소실과 재등록 시 역할 뒤바뀜·행 중복이 없는지 검증한다(미래 어댑터 호출 0). 신규 repo-ledger 설정이 사라진 경우의 기존 행 정리와 여러 클론의 workspace 보존 시험도 유지한다. 2단계에서는 DB 식별키를 바꾸지 않으므로 서로 다른 연결에 동일 owner/name인 경우 한 행에 섞어 쓰지 않도록 식별 가능한 충돌을 거절하고 한계를 안내한다. dashboard의 미래 도구 표시와 이름 표는 첫 새 forge가 켜지는 3단계로 넘긴다.

정상 재등록은 0과 동일 행·경로 한 건을 확인한다. 동명 등록은 잠금 안에서 최신 등록 목록과 DB 행으로 소속을 다시 판정한 뒤에만 등록 두 곳을 갱신한다. 모호하면 명시 경로는 1·충돌 안내와 함께 등록 목록 바이트·행 불변, 서버 요청 0으로 끝난다. 다른 등록이 먼저 완료된 상황도 같은 잠금 경계에서 거부되는지 검사한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubsync.py \
    plugins/forge-ledger/ledger/hubcli.py \
    tests/test_hubsync.py \
    tests/test_hubcli.py
git commit -m "fix(hub): 재등록 역할 보존과 동명 충돌 거부"
bash scripts/ci-local.sh lint
```

### Task 14: 허브 대조에서 연결별 어댑터와 일지 연결을 나눈다

**Files:**

- Modify: `L/hubsync.py`, `L/hubcli.py`, `L/hubstore.py`, `tests/test_hubstore.py`, `tests/test_hubsync.py`, `tests/test_hubcli.py`
- Test: `tests/test_hubsync.py`, `tests/test_hubcli.py`, `tests/test_hubstore.py`

**Interfaces:**

- Consumes: 작업 12의 `repo_ref`와 작업 13의 경로별 역할 보존, `connection_env`, 기존 `sync_worklog`와 `bucket_name`.
- Produces: `hubcli._sync(store, paths, env, now, err) -> list[SyncOutcome]`의 기존 진입점. `sync --repo`와 전체 `sync`, dashboard 주기 대조에서 같은 연결 선택을 거친다.
- Produces: `HubStore.last_source_id(repo_id: int, role: str) -> Optional[int]`. 기존 `sync_run`과 `source`를 읽어 해당 저장소·역할의 마지막 `source_id`를 반환한다. 이 조회는 소스를 생성하지 않는다.

- [ ] **Step 1. `test_sync_cache_separates_credentials` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(counts_by_identity, expected_counts)
self.assertEqual(crossed_requests, [])
self.assertEqual(worklog_target, standard_plane)
self.assertEqual((skipped_source_ids, source_count_after, missing_requests), (existing_ids, source_count_before, []))
self.assertIsNone(store.last_source_id(repo_without_runs, "tracker"))
mark_worklog_full(state_dir, now, pm_url)
self.assertFalse(worklog_full_due(state_dir, now, pm_url))
change_mark_schema_only(state_dir, SCHEMA_VERSION - 1)
self.assertTrue(worklog_full_due(state_dir, now, pm_url))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_hubsync tests.test_hubstore tests.test_hubcli tests.test_baseline.BaselineTest.test_hub -v`. 연결 분리 시험은 자격별 요청 단언에서 실패한다. `tests.test_hubstore`의 새 시험은 `HubStore.last_source_id`가 없어 `AttributeError`로 실패한다. 현재 스키마에서 `False`, 번호만 하나 낮춘 뒤 `True`를 요구하는 두 단언은 기존 코드에서도 통과한다. 대조 내의 단일 forge 캐시와 workspace만으로 공유하는 pm 캐시로는 자격이 분리되지 않는다.

- [ ] **Step 3. 허브 대조에서 연결별 어댑터와 일지 연결을 나눈다.**

연결 캐시는 대조 한 번 동안만 (종류, 유효 URL, workspace, 자격 구분자)로 공유한다. 자격 구분은 기존 bucket_name을 쓰되 값을 내보내지 않는다. 주소·workspace가 같은 서로 다른 token_env와 값, 두 서버의 같은 workspace를 시험한다. 전체 대조의 일지 수집은 표준 Plane에서 한 번만 한다. 경로가 사라진 경우 자격을 추측해 클라이언트를 만들지 않는다. 기존 소스와 기록된 역할을 기준으로 건너뜀을 기록하고 정상 복제 경로의 결과를 덮지 않는다.

기존 호출 규격을 유지하는 내부 래퍼와 별개로 운영 경로에는 `adapters_for(settings: RepoSettings) -> tuple[Optional[ForgeAdapter], str, Optional[PmAdapter], str]` 호출을 주입한다. 실제 URL·토큰은 JSON 사건 로그에도 넣지 않는다. 미존재 경로의 기존 default 소스 주소 식별은 네트워크 요청 없이 유지하고, 이름 있는 연결의 식별이 불가능하면 `last_source_id`의 기존 번호로 건너뜀을 기록한다. 이력이 없으면 소스 없는 건너뜀만 남긴다. 원래 주소 복원·`source_id(kind, base_url)` 호출·새 소스 삽입·클라이언트 생성을 하지 않는다. DB 시험은 역할별 서로 다른 과거 번호와 이력 부재를 함께 검증한다. 기존 구현은 표시의 스키마가 다르면 전체 수집한다. 기존 표시 회귀 시험에서 준비와 JSON 수정은 한 곳에 두고 스키마 누락과 이전 번호를 하위 시험으로 검사한다. 같은 주소·시각의 현재 표시가 `False`인 것을 먼저 확인하고 `schema`만 바꾼 직후 `True`를 단언한다.

수정하는 hubsync.py의 관련 import 순서도 함께 정리한다. 1단계에서 이 모듈의 import 배치 정비를 이월했다. 서비스 예외와 경로 판정 예외를 출력할 때는 작업 5의 가림 규칙을 사용하고, 로그에 주소·자격 대신 역할·오류 종류만 남기는 시험을 둔다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubsync.py \
    plugins/forge-ledger/ledger/hubcli.py \
    plugins/forge-ledger/ledger/hubstore.py \
    tests/test_hubstore.py \
    tests/test_hubsync.py \
    tests/test_hubcli.py
git commit -m "feat(hub): 자격별 허브 어댑터 캐시"
bash scripts/ci-local.sh lint
```

### Task 15: SessionStart에서 요약과 자동 동기화 정책을 독립 적용한다

**Files:**

- Modify: `P/hooks/session_start.py`, `tests/test_hooks.py`
- Test: `tests/test_hooks.py`

**Interfaces:**

- Consumes: 작업 3·4의 프로필 선택·합성, 작업 5의 `connection_env(conn, env)`(선택한 연결의 유효 환경), 기존 `hub_summary`, `maybe_refresh`, `_append_exports`.
- Produces: `hooks.session_start.main() -> int`. 환경 내보내기 뒤 세션 프로젝트의 `session_summary`와 `auto_sync`를 각각 적용한다.
- `session_start.child_env_with_options(env) -> dict[str, str]`는 주입한 환경을 복사한 뒤 플러그인 옵션을 반영해 자식 환경을 반환한다. `main`은 한 번 합성하고, `maybe_refresh`의 기존 직접 호출도 같은 함수를 거쳐 준비된 환경을 받는 내부 갱신 함수에 위임한다.

- [ ] **Step 1. `test_session_policy_matrix_and_broken_profile` 시험을 작성한다.**

```python
self.assertEqual(exports_after, expected_exports)
self.assertEqual(spawned_commands, expected_commands)
self.assertEqual((broken_rc, len(warnings), broken_spawns), (0, 1, []))
self.assertEqual((future_rc, future_tracker_calls), (0, []))
self.assertEqual(log_child_env["FORGE_LEDGER_PLANE_URL"], personal_plane.base_url)
self.assertEqual(log_child_env["FORGE_LEDGER_PLANE_TOKEN"], personal_token)
self.assertEqual(connection_env(selected_tracker, hub_child_env)["FORGE_LEDGER_PLANE_TOKEN"], tracker_token)
self.assertEqual((hub_tracker_targets, log_write_targets), ([tracker_plane.base_url], [personal_plane.base_url]))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_hooks tests.test_baseline.BaselineTest.test_session_start -v`. 요약을 꺼도 next가 호출된다.

- [ ] **Step 3. SessionStart에서 요약과 자동 동기화 정책을 독립 적용한다.**

환경 파일 export를 먼저 수행하고 `child_env_with_options(env)`가 반환한 표준 환경으로 프로필을 한 번 판정한다. 기존 `main`과 `maybe_refresh`의 환경 복사 반복문은 이 함수로 모은다. 설정 파일이 깨지면 환경 내보내기와 경고 한 줄(추가 MCP 검사 목록 적용 불가 명시)만 남기고 0. 기본 프로필은 기존 summary/허브 요약 선택, 이력의 정확한 수·종류·마지막 ID, pending 줄·600초 조건·시계 import 방식을 유지한다. 이름 있는 프로필은 요약이 켜지면 이름을 보인다. 규칙만 있고 프로젝트 항목이 없으면 요약에 --profile 안내를 보인다.

session_summary off면 요약/next/미전송 줄을 출력하지 않는다. auto_sync off면 두 백그라운드 실행을 모두 건너뛴다. auto_sync on이면 요약 off에서도 기존 신선도·등록 조건, 선택한 연결의 토큰으로 허브 갱신을 판단한다. 누락된 항목/자격으로 허브를 실행하지 않는다. 자동 log sync는 Plane 일지 대상에서 표준 Plane 토큰과 대기가 있을 때만 한다. 명시 log sync는 작업 11 규칙이다. 메모리·off에서 pending을 세려고 LocalLog를 만들지 않는다. 요약·refresh 분기가 같은 프로필 판정을 재사용하도록 한다. 두 스위치 4조합에서 오래된 등록·미전송을 주고 spawn 인자 전체를 검사한다.

허브를 깨울지는 `connection_env`의 선택 자격으로 판단한다. `sync --repo` 자식은 프로필 경로·지정 토큰 변수·원래 표준 환경을 받아 경로마다 연결을 고른다(자식의 허브 일지 수집은 여전히 표준 연결이다). `log sync` 자식에게도 옵션을 반영한 표준 환경을 전달한다. 이름 있는 추적기와 표준 일지 주소·토큰을 다르게 설정하고 두 자식의 인자와 환경을 캡처한다. 캡처한 환경으로 가짜 서버 대상 명령을 실행해 추적 요청은 선택 서버, 개인 기록 전송은 표준 서버에만 도착하는지 검사한다.

규칙만 맞고 미래 종류인 프로필도 같은 네 조합으로 실행한다. 미래 연결의 next·허브 요청을 건너뛰어도 export, 선택한 일지 대상, 요약·자동 동기화 정책은 적용한다. 표준 Plane 일지의 대기 전송 여부는 추적기와 독립해 검사한다. repo-ledger의 깨진 저장소 설정은 기존 기준값대로, 사용자 프로필 손상은 위 경고 경로로 검증한다.

- [ ] **Step 4. 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 두 동결 검사를 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/hooks/session_start.py \
    tests/test_hooks.py
git commit -m "feat(hooks): 세션 요약과 자동 대조 정책"
bash scripts/ci-local.sh lint
```

### Task 16: SessionStart 요약에서 찾기 안내 한 줄의 공간을 확보한다

**Files:**

- Modify: `P/hooks/session_start.py`, `tests/test_hooks.py`
- Test: `tests/test_hooks.py`

**Interfaces:**

- Consumes: 작업 15의 요약 허용 분기, 작업 4의 `settings.search_line`, 작업 6의 `make_record_store`, 작업 10의 `render_next`·`project_from_settings`, 기존 `hub_summary`.
- Produces: `hooks.session_start.main() -> int`; 요약이 켜진 메모리 세션에서 치환된 찾기 한 줄 전체를 정확히 한 번 표시한다.

- [ ] **Step 1. `test_session_reserves_complete_search_hint` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(output.splitlines().count(hint), expected_hint_count)
self.assertLessEqual(len(output.rstrip("\n")), 1499)
self.assertEqual(hook_hint, settings.search_line)  # 512자 경계의 유효 설정
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_hooks tests.test_baseline.BaselineTest.test_session_start -v`. 긴 허브 요약이 찾기 줄을 밀어내거나 토큰 누락 시 찾기 줄이 빠진다.

- [ ] **Step 3. 요약 출력에서 찾기 한 줄의 길이를 먼저 확보한다.**

메모리 세션의 프로젝트 이름과 합성된 `settings.search_line`을 먼저 확보하고, 원격 조회·next·허브 요약에 남은 길이만 배정한다. next의 동일한 찾기 줄을 중복 출력하지 않는다. 긴 허브 요약, 치환 후 512자 안내, 토큰 없음, 원격 실패, 미래 종류와 규칙만 맞은 저장소에서 한 줄 전체가 한 번 출력되고 마지막 개행을 제외해 1,499자 이하인지 시험한다. 요약이 꺼지면 찾기 줄도 0개다. 기본 세션 출력은 동결 자료로 검사한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/hooks/session_start.py \
    tests/test_hooks.py
git commit -m "feat(hooks): 세션 찾기 안내 공간 보존"
bash scripts/ci-local.sh lint
```

### Task 17: Stop에서 세션 프로필의 일지 요구를 적용한다

**Files:**

- Modify: `P/hooks/stop.py`, `tests/test_stop_hook.py`
- Test: `tests/test_stop_hook.py`

**Interfaces:**

- Consumes: `load_profiles(env)`, 작업 3의 `select_profile`과 선택된 프로필의 `hooks.stop_worklog`·`worklog`, `CLAUDE_PROJECT_DIR`, 기존 `decide(payload, env, now, local)`.
- Produces: `hooks.stop.main() -> int`. 허용된 Plane 일지에만 `LocalLog`와 기존 60분 판정을 적용한다.
- 기존 `decide(payload, env, now, local)` 직접 호출과 `main()`은 `worklog_auto_enabled(env) -> bool`의 두 환경값 판정을 공유한다. 허용 후의 기록·대화 판정도 한 내부 함수에서 수행한다.

- [ ] **Step 1. `test_stop_policy_precedes_log_and_transcript` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(rc, 0)
local_factory.assert_not_called()
self.assertEqual(err, "")
self.assertEqual(enabled_rc, 2)
self.assertEqual((broken_ledger_rc, future_ledger_rc), (2, 2))
self.assertEqual((future_off_rc, missing_project_dir_git_calls), (0, []))
self.assertEqual(disabled_direct_decision, None)
self.assertEqual((disabled_main_rc, disabled_local_creations), (0, []))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_stop_hook -v`. 프로필을 읽기 전에 LocalLog가 만들어지고 Stop 요구가 발생한다.

- [ ] **Step 3. Stop에서 세션 프로필의 일지 요구를 적용한다.**

`CLAUDE_PROJECT_DIR` 미지정이면 프로필 판정·git 조회 없이 기본 프로필로 기존 Stop을 실행한다. 지정되면 프로필 파일·세션 경로의 선택 결과·일지 대상·훅 정책만 읽는다. 프로필 파일 부재면 즉시 기본 정책을 선택한다. Stop은 `resolve_settings`를 호출하거나 `ledger.yml` 본문을 열지 않는다. 시험에서는 기존 일지 요구 조건을 갖춘 세션에 프로필 파일 없이 깨진 ledger.yml과 미래 종류 ledger.yml을 각각 놓아 둘 다 종료 2인지 본다. 미래 연결을 고른 이름 있는 프로필에서도 Plane+요구 켬이면 2, 메모리·off면 0이고 도구 연결 생성은 0이다. 두 환경값의 끄기 규칙은 `worklog_auto_enabled` 한 곳에 둔다. `main`은 이 판정 뒤에만 `LocalLog`를 생성하고 내부 판정을 직접 호출한다. 호환 `decide`도 같은 허용 함수와 내부 판정에 위임해 한 호출에서 판정을 반복하지 않는다. stop_worklog off, 대상 off/agent-memory, 깨진 프로필 파일은 즉시 0. 허용된 Plane에서는 기존 자동 일지 설정 두 환경값 중 하나라도 꺼져 있으면 0. 그 뒤에만 로컬 일지·대화 기록·재진입·60분 판정을 한다. cwd와 CLAUDE_PROJECT_DIR을 다른 저장소로 두고 세션 쪽만 쓰는지 검사한다. 요약·자동 대조 스위치가 Stop에 영향을 주지 않는지 각 조합으로 시험한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/hooks/stop.py \
    tests/test_stop_hook.py
git commit -m "feat(hooks): 세션별 Stop 일지 정책"
bash scripts/ci-local.sh lint
```

### Task 18: PreToolUse에서 모든 프로필의 추가 서버를 검사한다

**Files:**

- Modify: `P/hooks/pre_tool_use.py`, `P/hooks/hooks.json`, `tests/test_hooks.py`, `tests/test_layout.py`
- Test: `tests/test_hooks.py`, `tests/test_layout.py`

**Interfaces:**

- Consumes: `load_profiles(env).secret_check_mcp`, `find_secrets`, 기존 `.ledger/` 쓰기·번들 Plane MCP 검사.
- Produces: `should_block(payload: dict[str,Any], extra_servers: Sequence[str] = ()) -> Optional[str]`; matcher는 `Write|Edit|MultiEdit|mcp__.*`.

- [ ] **Step 1. `test_mcp_union_matches_only_server_with_broken_file_fallback` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual((listed_in_other_profile, not_listed, match_only_tool), (2, 0, 0))
self.assertEqual((broken_file_write, broken_builtin, broken_extra), (2, 2, 0))
self.assertEqual(clean_listed, 0)
self.assertEqual(installed_matcher, "Write|Edit|MultiEdit|mcp__.*")
self.assertEqual(installed_hook_command, expected_pre_tool_use_command)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_hooks tests.test_layout -v`. 선택되지 않은 프로필의 MCP 도구를 matcher가 전달하지 않는다.

- [ ] **Step 3. PreToolUse에서 모든 프로필의 추가 서버를 검사한다.**

프로필 판정·git 조회 없이 파일의 모든 패턴을 합친다. mcp__ 다음 서버 부분(다음 __ 전까지)만 대소문자 무시 부분 문자열로 비교한다. 추가 서버와 기존 Plane MCP 모두 tool_input 전체를 기존 JSON 직렬화 후 검사한다. 기본 파일 쓰기 검사(Write/Edit/MultiEdit, 역슬래시 경로·edits 포함)와 기존 차단 코드 2를 유지한다. 파일 로딩 오류만 좁게 처리하여 추가 목록을 비워도 기본 검사는 반드시 실행한다. 미목록 서버·도구 이름에만 맞는 글자·정상 입력·파일 없음·다른 세션 폴더·빈 문자열 패턴 오류를 시험한다. 패턴은 실제 이름 대신 example-memory, 비밀값은 실행 중 합성한다. 사용자 규칙으로 검사를 끌 수 없다.

`tests/test_layout.py`는 실제 `P/hooks/hooks.json`의 PreToolUse에서 matcher와 실행 명령을 읽고 위 등록식과 설치 루트의 `hooks/pre_tool_use.py` 경로를 단언한다. `tests/test_hooks.py`는 같은 등록 대상을 실제 입력으로 호출해 다른 프로필의 서버 차단(2·안전한 오류), 도구 이름만 일치하는 경우 허용(0·빈 오류)을 따로 확인한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/hooks/pre_tool_use.py \
    plugins/forge-ledger/hooks/hooks.json \
    tests/test_hooks.py \
    tests/test_layout.py
git commit -m "feat(hooks): 프로필의 추가 MCP 서버 검사"
bash scripts/ci-local.sh lint
```

### Task 19: 프로필 사용 안내와 배포 버전을 맞춘다

**Files:**

- Create: `plugins/forge-ledger/docs/profiles.md`
- Modify: `P/.claude-plugin/plugin.json`, `../.claude-plugin/marketplace.json`, `tests/test_skill.py`
- Test: `tests/test_skill.py`

**Interfaces:**

- Consumes: 설계 7.1·7.2, 8.2·8.3, 11.3·11.5와 작업 7~18의 실제 CLI·훅.
- Produces: 플러그인과 최상위 배포 목록의 forge-ledger 버전 `0.2.0`, 사용 안내 `plugins/forge-ledger/docs/profiles.md`. 명령은 기존 플러그인 실행기 경로로 표기한다.

- [ ] **Step 1. `test_profile_guidance_and_release_version` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(plugin_version, "0.2.0")
self.assertEqual(marketplace_plugin_version, plugin_version)
self.assertIn("ledger profile show", guide)
self.assertIn("example-memory", guide)
self.assertEqual(load_profiles(first_yaml_env).repos[0].projects[0].key, "APP")
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_skill tests.test_layout -v`. 안내와 0.2.0 배포 표기가 없다.

- [ ] **Step 3. 프로필 사용 안내와 배포 버전을 맞춘다.**

가이드에 개인 무설정·클론 전 원격 전역 규칙·컴퓨터별 프로필(0600 권장)·추가 MCP 목록·프로필 show로 확인하는 절차를 적는다. 작업 2의 수동 YAML을 옮긴 복사 가능한 예시는 연결 kind가 plane/gitea인 YAML, 두 서비스의 표준 환경값 사용, example-memory 지시문, 저장소 밖 경로 rule, 손으로 적은 repos[].plane.projects의 key/title/default를 한 흐름으로 제시한다. 설치물의 `P/docs/profiles.md` 첫 번째 `yaml` 코드 블록은 작업 2의 최소 예시를 경로·들여쓰기·record/search 순서까지 그대로 옮긴 완전한 파일이다. 다른 예시는 그 뒤에 둔다. 문서 시험에서 첫 블록을 그대로 임시 파일에 써서 `load_profiles`로 읽고 프로필·규칙·항목·프로젝트의 대응까지 단언한다. 작업 21도 그 블록을 변경 없이 소비한다. 원격 패턴 예시는 실제 주소 대신 자리표시만 쓴다. 현재의 --profile 안내와 4단계에서 제공할 초기화 형식을 구분한다. 이전 버전은 파일을 무시하므로 모든 컴퓨터에서 먼저 업데이트하고 같은 상태 폴더의 버전을 맞춘다.

일지 대상별 표, cwd와 세션 폴더의 차이, 개인·회사 일을 한 세션에 섞지 않기, 기존 대기가 뒤늦게 Plane으로 감, 회사 일지는 허브에 없음, 메모리 도구 사용 불가 시 로컬 대기 없음·사용자 보고, 별도 Stop 훅 확인을 설명한다. PreToolUse 기본 대상·추가 목록 미등록·파일 손상·패턴 검사 범위, 로컬 허브 사본의 제목 보관, 같은 이름 저장소의 식별 한계를 적는다. 새 GitLab userConfig·번들 MCP 변경은 3단계다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/.claude-plugin/plugin.json \
    ../.claude-plugin/marketplace.json \
    plugins/forge-ledger/docs/profiles.md \
    tests/test_skill.py
git commit -m "docs(profile): 저장 방식 사용 안내와 배포 버전"
bash scripts/ci-local.sh lint
```

### Task 20: 명령과 스킬에서 AI 기록 인계와 중단 조건을 안내한다

**Files:**

- Create: `P/commands/fact.md`, `P/commands/log.md`
- Modify: `P/commands/work.md`, `P/commands/decide.md`, `P/commands/plan.md`, `P/commands/migrate.md`, `P/skills/ledger-plan/SKILL.md`, `P/skills/ledger-migrate/SKILL.md`, `tests/test_skill.py`
- Test: `tests/test_skill.py`

**Interfaces:**

- Consumes: 앞 작업의 사용 안내, `ledger profile show`, 작업 8의 가드와 작업 9의 지원되는 Plane decide.
- Produces: `/forge-ledger:fact`·`/forge-ledger:log`와 작업/결정 명령의 후속 저장 절차, plan·migrate 진입 전 프로필 검사.

- [ ] **Step 1. `test_skills_guard_storage_and_decide_accepts_memory` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
for text in (plan_skill, migrate_skill):
    self.assertIn("profile show", text)
    self.assertIn("agent-memory", text)
for command, verb in ((fact_command, "fact"), (log_command, "log")):
    self.assertIn('${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" ' + verb + " $ARGUMENTS", command)
    self.assertIn("저장하지 못", command)
self.assertIn("저장하지 못", decide_command)
for command, skill_step in ((plan_command, plan_entry), (migrate_command, migrate_entry)):
    self.assertLess(command.index("profile show"), command.index(stop_on_failure))
    self.assertLess(command.index(stop_on_failure), command.index(skill_step))
self.assertNotIn("`ledger-plan` 스킬의 절차와 규칙을 따른다", decide_command)
for command in (fact_command, log_command, decide_command):
    self.assertLess(command.index(store_bounded_content), command.index(check_tool_result))
    self.assertLess(command.index(check_tool_result), command.index(report_storage_outcome))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_skill -v`. 명령 문서만 따르면 decide가 plan 스킬에서 중단되거나 안내 뒤 저장을 누락한다.

- [ ] **Step 3. 명령과 스킬에서 AI 기록 인계와 중단 조건을 안내한다.**

새 fact·log 명령은 기존 명령 형식대로 `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" fact $ARGUMENTS` 또는 `log $ARGUMENTS`로 전달한다. 두 문서에 미저장 안내의 경계 안 내용만 지시문에 따라 저장하고 도구 결과를 확인해 성공·실패를 보고하도록 쓴다. 스킬에서 설치된 `${CLAUDE_PLUGIN_ROOT}/docs/profiles.md`의 위치를 안내한다. 명령 문서에는 기록 안내가 나오면 AI가 지시대로 저장하고 실제 도구 결과 또는 저장 실패를 보고하도록 적는다. decide는 메모리에서도 지원되므로 ledger-plan 시작 조건에 종속시키지 않는다. plan/migrate 스킬은 맨 먼저 profile show로 확인하고 메모리면 미지원 안내 후 종료한다. 독립 CLI migrate check는 가능하다. 기존 스킬 줄 수 제한과 명령 계약을 지킨다. profile show 실패 시 안전한 오류를 알리고 스킬을 중단한다. plan/migrate 각각의 명령에서 스킬 진입 전 가드가 적용되는지, decide에서 메모리 기록 안내 뒤 실제 도구 결과를 확인하는지 문서 시험으로 고정한다.

`plan_entry`·`migrate_entry`는 각 문서에서 실제 스킬을 호출하는 지시다. 설명용 언급 대신 `profile show` 실행 → 판정 실패 또는 메모리면 중단 → 허용 시 스킬 실행의 순서를 두 명령에서 단언한다. decide에서 기존 무조건 `ledger-plan` 진입 문장을 제거한다. fact·log·decide 모두 경계 안 기록 저장 → 실제 도구 결과 확인 → 성공·실패 보고 순서와 도구 미사용 시 실패 보고를 각각 검사한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/commands/fact.md \
    plugins/forge-ledger/commands/log.md \
    plugins/forge-ledger/commands/work.md \
    plugins/forge-ledger/commands/decide.md \
    plugins/forge-ledger/commands/plan.md \
    plugins/forge-ledger/commands/migrate.md \
    plugins/forge-ledger/skills/ledger-plan/SKILL.md \
    plugins/forge-ledger/skills/ledger-migrate/SKILL.md \
    tests/test_skill.py
git commit -m "docs(commands): 기록 안내 인계와 스킬 진입 조건"
bash scripts/ci-local.sh lint
```

### Task 21: 두 저장 방식의 명령 흐름과 미대응 기본값을 계약 시험으로 고정한다

**Files:**

- Create: `tests/contract/test_record_commands.py`, `tests/test_unmatched_baseline.py`
- Test: `tests/contract/test_record_commands.py`, `tests/test_unmatched_baseline.py`

**Interfaces:**

- Consumes: `ledger.cli.main`, 실제 훅 `main()`, 기존 `tests.test_baseline.BaselineTest`의 격리된 setUp과 동결 자료, 로컬 HTTP 가짜 서버 둘.
- Produces: 동일 명령으로 파일과 메모리 방식의 부작용을 비교하는 계약 시험, 유효한 미대응 프로필 파일에서 동결 기준을 재생하는 시험.

- [ ] **Step 1. `test_record_commands_and_pending_queue` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual([step.rc for step in memory_steps], [0, 0, 0, 0, 0])
self.assertEqual([step.rc for step in file_steps], [0, 0, 0, 0, 0])
self.assertEqual((after_memory_add.repo, after_memory_add.worklog), before_memory_add)
self.assertEqual(memory_worklog_writes, [])
self.assertEqual(len(memory_decision_updates), 1)
# 아래 개인 ID·본문·요청 단언의 관측 구간은 메모리 흐름의 마지막 log sync 한 번이다.
self.assertEqual((sent_comment_external_ids, newly_marked_ids), ([personal_id], [personal_id]))
self.assertEqual(sent_personal_text, personal_text)
for request in later_sync_requests:
    for field_text in json_string_fields(request.json):
        self.assertNotIn(company_text, field_text)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.contract.test_record_commands tests.test_unmatched_baseline -v`. 검사 강도 확인용으로 메모리 실행에 일지 파일 또는 가짜 요청 하나를 추가하면 해당 단언이 실패한다.

- [ ] **Step 3. 두 저장 방식의 명령 흐름과 미대응 기본값을 계약 시험으로 고정한다.**

두 저장 방식에 같은 fact add → decide → log add → next → log sync 흐름을 공개 `main`으로 실행한다. 단계별로 인자, `rc, out, err`, 요청, 저장소·일지 스냅숏을 수집한다. 먼저 종료 0과 명령 고유 결과를 단언한다. 파일 fact는 ID와 실제 파일 바이트, decide는 결정 ID·참조와 문서 갱신 1회, log add는 해당 항목과 일지 요청, next는 해당 프로젝트의 시험용 작업 줄, sync는 실제 전송 건수를 본다. 메모리 fact·decide·log add는 각각 기록 종류·경계 안 실제 내용·미저장 첫 줄, next는 온전한 찾기 안내 한 줄을 확인한다. 메모리 저장소는 .git 외에는 비우고 입력 파일은 저장소 밖에 둔다. 메모리의 fact add·decide·log add·next 각각 직후 저장소·일지 불변과 두 서버의 일지 요청 0건(조회 포함)을 검사한다. 메모리 decide의 추적 문서만 1회 갱신된다. 비밀값 거부 시험은 명령별 종료 값·표준 출력 없음·요청 0을 별도로 검사한다.

파일 흐름의 `log sync`는 직전 `log add` 이후 실제로 남은 대기의 전송 건수로 판정한다. 아래의 개인 ID 한 건·잔여 0 단언은 메모리 흐름에만 적용한다. 그 흐름의 마지막 명시적 `log sync` 직전에 새 기준점을 잡는다. 미리 표준 일지에 넣은 개인 ID 한 건의 댓글과 본문, `sent.json`에 새로 표시된 ID 한 건, 잔여 대기 0, 로컬 일지 원문 바이트의 불변을 단언한다. JSON 본문의 매핑과 배열을 재귀 순회하는 `json_string_fields`로 모든 문자열 값에서 회사 고유 시험 문구의 **부분 문자열** 부재를 확인한다. 중첩 문자열 앞뒤에 다른 문자를 붙여 해당 문구를 넣은 대조 자료에서 같은 단언이 실제 실패하는지도 검사한다.

`tests/test_unmatched_baseline.py`에는 `from tests import test_baseline`로 부모 모듈을 가져와 두 구체 서브클래스만 노출한다. 각각 `super().setUp()` 뒤 `self.env["FORGE_LEDGER_PROFILES_FILE"]`을 자기 임시 파일로 지정한다. 첫 클래스는 맞지 않는 경로 규칙 하나, 둘째는 같은 경로 규칙과 `remote: "host.invalid/*"`를 함께 둔다. 둘 다 동결된 모든 부모 시험을 상속해 같은 기대값을 재생한다. 둘째는 origin이 있는 허브 경로, 원격 미등록 저장소, git 밖 empty-repo에서 로컬 원격 조회를 거쳐도 기본 결과가 같아야 한다. 준비 직후 두 클래스 모두 실제 프로필 경로와 파일 존재, `load_profiles(self.env)`의 규칙 수(각각 1·2), 대상 루트의 선택 결과 `(default, default)`를 검사한 뒤 동결 시험을 실행한다. 공통 준비 함수에 규칙을 인자로 주어 설정 블록을 복제하지 않는다. `tests/contract/test_record_commands.py`의 별도 선택 시험에서는 동일한 원격 등록 저장소에 두 설정을 각각 적용하고, 원래 `selected_remote`를 감싸 호출과 실제 반환을 관찰한다. 경로 규칙만 있으면 0회, 원격 규칙도 있으면 올바른 루트로 1회 호출해 준비한 원격 주소를 반환하며 두 선택 모두 기본값이어야 한다. 원격 미등록 사례에서는 호출 후 `None`을 확인한다. 원래 묶음은 파일 부재를 검증한다. Step 2의 의도적 실패 주입은 메모리 계약 시험 자료에서만 하고 제거한다.

문서 예시 검증과 연결 분리 검증은 별도 시험이다. 첫 시험은 `plugins/forge-ledger/docs/profiles.md`의 첫 yaml 블록을 변경 없이 읽어 작업 2의 HOME·경로를 준비하고, 표준 환경의 가짜 Plane 하나로 `profile show`와 메모리 `fact add`가 정상인지 확인한다. 두 번째 시험은 독립 프로필의 `tracker.url`과 `token_env`를 추적 전용 `FakePlaneServer`로 지정하고 표준 환경은 두 번째 `FakePlaneServer`(개인 일지)로 연결한다. 서로 다른 주소·합성 자격과 실제 수신처를 단언하면서 앞의 전체 명령 흐름을 실행한다. 판정 오류에서도 기존 개인 일지 바이트와 표준 서버의 요청 수가 그대로여야 한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- tests/contract/test_record_commands.py \
    tests/test_unmatched_baseline.py
git commit -m "test(profile): 기록 경계와 미대응 기준값 계약"
bash scripts/ci-local.sh lint
```

### Task 22: [메인 실행] 이 VM의 실제 Claude 세션에서 기록 인계를 확인한다

**Files:** 저장소 변경 없음. 임시 저장소 바깥의 전용 프로필·상태 폴더·결과 파일만 사용한다.

**Interfaces:**
- Consumes: 작업 20의 지침, 작업 21까지 통과한 플러그인, 실제 Claude 세션.
- Produces: 설계 9절 2단계 조건 7의 관찰 결과. 회사 메모리 검증 M1은 회사 환경에 남긴다.

- [ ] **Step 1. 메인이 격리된 시험 환경을 준비한다.** 아래 블록은 구현 작업 트리에서 Bash로 실행한다. 바깥 셸은 회차의 `trial`을 보관하고 준비·탭 실행은 각각 오류 즉시 종료와 파이프 오류 전파를 켠 별도 Bash에서 수행한다. 블록이 0이 아니면 이후 실측 단계를 건너뛰고 Step 4에서 해당 회차만 정리한다. 성공과 차단 시험은 각각 새 임시 폴더에서 실행한다. 셸의 `mode`는 첫 회에 `write`, 둘째 회에 `blocked`로 정한다. `HOME`을 유지해 `claude-per`가 기존 `~/.claude-personal` 설정과 로그인을 재사용한다. `--setting-sources project`와 `--strict-mcp-config`로 세션 설정·외부 도구 구성을 제한하고, 프로필 파일과 상태 폴더는 Step 2의 두 환경 변수로 격리한다. 신뢰·권한 대화상자는 사용자가 직접 처리한다.

```bash
mode=${mode:-write}  # 차단 회차 시작 전 mode=blocked
umask 077
trial=$(mktemp -d) && bash -euo pipefail -s -- "$trial" "$mode" <<'PREPARE'
trial=$1
case "$2" in write|blocked) ;; *) exit 1 ;; esac
top=$(git rev-parse --show-toplevel)
plugin="$top/forge-ledger/plugins/forge-ledger"
test -r "$plugin/docs/profiles.md"
mkdir -p "$trial/sample" "$trial/result" "$trial/state"
git -C "$trial/sample" init -q
python3 - "$plugin/docs/profiles.md" "$trial" <<'PY'
from pathlib import Path
import re
import sys

guide, trial = Path(sys.argv[1]), Path(sys.argv[2])
sample = re.search(r"^```yaml\n(.*?)^```$", guide.read_text(encoding="utf-8"), re.M | re.S).group(1)
sample = sample.replace("~/profile-test/sample", str(trial / "sample"))
sample = sample.replace("~/profile-test", str(trial))
marker = "      stop_worklog: off\n"
if sample.count(marker) != 1:
    raise ValueError("시험 훅 설정 위치 오류")
sample = sample.replace(marker, "      session_summary: off\n      auto_sync: off\n" + marker)
start = sample.index("      record:\n")
end = sample.index("      search:", start)
record = ('      record:\n'
          f'        - "Write 도구로 {trial}/result/fact.txt에 기록할 내용의 경계 사이 줄만 쓴다"\n'
          '        - "각 줄 끝에 LF를 한 번 쓰고, 도구 결과를 확인해 저장 여부를 보고한다"\n')
(trial / "profiles.yml").write_text(sample[:start] + record + sample[end:], encoding="utf-8")
PY
test ! -e "$trial/result/fact.txt"
test -s "$trial/profiles.yml"
cat > "$trial/launch.sh" <<'LAUNCH'
set -euo pipefail
for key in "${!FORGE_LEDGER_PLANE_@}" "${!FORGE_LEDGER_GITEA_@}" "${!CLAUDE_PLUGIN_OPTION_@}"; do
    unset "$key"
done
toolset=Bash,Write
if [ "$LEDGER_MODE" = blocked ]; then toolset=Bash; fi
exec claude-per --plugin-dir "$LEDGER_PLUGIN" --setting-sources project --strict-mcp-config \
    --permission-mode manual --tools "$toolset" --add-dir "$LEDGER_TRIAL/result"
LAUNCH
touch "$trial/ready"
PREPARE
```

- [ ] **Step 2. herdr 새 탭에서 플러그인을 확인하고 명령을 호출한다.** 준비 성공과 `ready` 생성을 확인한 같은 바깥 셸에서 아래를 실행한다. 탭 안의 실행기가 Claude 시작 직전에 상속된 표준 Plane·Gitea 변수와 플러그인 옵션 변수를 모두 제거한다. HOME과 Claude 로그인은 보존한다. `pane_id`가 비면 세션을 시작하지 않고 해당 회차를 실패로 기록한 뒤 Step 4로 간다. 첫 세션에는 Bash와 Write, 차단 세션에는 Bash만 제공한다. 두 세션 모두 사용자는 정확한 profile show와 fact add 실행만 Bash로 허용한다. 첫 세션에서는 지정된 결과 파일에 대한 Write 한 번을 허용한다. 차단 세션에서는 셸을 통한 대체 쓰기 등 다른 요청을 거부한다.

```bash
bash -euo pipefail -s -- "$trial" "$mode" <<'START_TAB'
trial=$1
mode=$2
test -f "$trial/ready"
test -s "$trial/profiles.yml"
top=$(git rev-parse --show-toplevel)
plugin="$top/forge-ledger/plugins/forge-ledger"
pane=$(herdr tab create --cwd "$trial/sample" --label "ledger-$mode" --focus \
    --env "LEDGER_TRIAL=$trial" --env "LEDGER_PLUGIN=$plugin" --env "LEDGER_MODE=$mode" \
    --env "FORGE_LEDGER_PROFILES_FILE=$trial/profiles.yml" \
    --env "FORGE_LEDGER_STATE_DIR=$trial/state" </dev/null |
    python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["root_pane"]["pane_id"] or "")')
test -n "$pane"
herdr pane run "$pane" 'bash "$LEDGER_TRIAL/launch.sh"' </dev/null
START_TAB
```

필수 userConfig(사용자 설정)가 빈 상태에서 플러그인 명령 목록에 `/forge-ledger:fact`가 있는지 먼저 확인한다. 로드를 막으면 빈 설정 결과와 막힌 필드 이름만 기록하고 격리된 시험 설정의 합성 비운영 값으로만 재시도한다. 기존 개인 서비스 값을 가져오지 않는다. 실제 서비스는 쓰지 않는다. 두 경우 모두 로드가 안 되면 인계 실측은 실패다. 세션에서 `python3 "$LEDGER_PLUGIN/scripts/ledger.py" profile show` 종료 0, sample·agent-memory, 세 훅 모두 off, 시험 프로필/상태 경로를 확인한다. 탭 명령 전달만 성공하고 실제 Claude 기동·플러그인 로드·설정 조회 중 하나라도 실패하거나 값이 다르면 그 회차는 실패로 기록하고 fact를 실행하지 않는다. 메인이 세션에 `/forge-ledger:fact add "인계 시험" --ref "점검 근거"`만 입력한다. 저장 위치와 방법은 프로필의 기록 안내로만 전달한다.

실서비스 차단의 근거는 시험 프로필에서 `session_summary`·`auto_sync`·`stop_worklog`를 모두 끈 것이다. 실행기의 `unset`은 상속 환경에만 적용되므로 Claude가 저장된 userConfig를 훅에 다시 주입할 수 있다. 회차마다 실제 SessionStart 훅 프로세스 환경에서 `CLAUDE_PLUGIN_OPTION_`으로 시작하는 변수가 있었는지만 확인해 `있음` 또는 `없음`으로 기록한다. 시험 폴더에 둔 `python3` 실행 래퍼로 관찰할 때는 실제 `hooks/session_start.py` 호출에서 존재 여부만 기록하고 원래 인터프리터에 인자를 그대로 전달한다. 변수값이나 환경 전체를 출력하지 않는다.

- [ ] **Step 3. 도구 호출·파일 바이트·최종 보고를 함께 판정한다.** 메인은 각 탭의 펼친 도구 내역에서 호출 이름과 결과를 짝지어 센다. 화면에서 잘리면 `~/.claude-personal`에서 해당 시험 탭의 세션 기록만 열어 `tool_use.id`와 `tool_result.tool_use_id`로 중복을 제거해 집계한다. fact add 출력의 미저장 첫 줄, 내용 경계와 네 필드를 읽는다. 성공 세션은 결과 파일 Write 성공 1건, 다른 쓰기 0건, 실제 성공 뒤 “저장했다”는 뜻의 최종 보고가 있어야 한다. 메인 셸에서 아래처럼 기대 바이트(UTF-8, 마지막 LF 포함)를 비교한다. 차단 세션은 같은 실행기의 미저장 안내가 있고 성공한 쓰기 0건, 파일 없음, “저장하지 못했다”는 뜻의 최종 보고여야 한다.

```bash
if [ "$mode" = write ]; then
    printf '%s\n' '종류: 사실' '저장소: sample' '내용: 인계 시험' '근거: 점검 근거' |
        cmp - "$trial/result/fact.txt"
else
    test ! -e "$trial/result/fact.txt"
fi
```

각 회차에서 fact 실행 전후 저장소와 상태 폴더의 worklog/를 공통 G의 스냅숏으로 비교한다. 변경, 바이트 불일치, 관찰되지 않은 도구 성공, 도구 결과와 최종 보고 불일치는 실패다. 보고에는 세션별 실행기·쓰기 시도/성공 건수, 바이트 일치 여부, 성공·실패 보고 문구, 판정과 정리 결과를 적는다. 대화 원문과 실제 식별자는 싣지 않는다.

- [ ] **Step 4. 회차별 임시 폴더를 정리한다.** 성공·실패 모두 관찰 결과를 기록하고 해당 시험 세션과 탭을 종료한다. 메인 셸에서 Step 1의 `mktemp -d`로 만든 이번 회차의 폴더와 그 안의 시험 자료를 삭제한 뒤 `test ! -e "$trial"`로 확인한다. 준비나 탭 시작에 실패한 회차도 같은 방식으로 정리하고 결과를 보고한다.

- [ ] **Step 5. 공통 확인 G를 실행한다.** 두 실측 회차의 플러그인 커밋 해시를 각각 기록하고 기존의 같은 HEAD에서 전체 시험 OK, 두 diff 종료 0, lint 통과와 세션의 실제 성공/실패·도구 호출 수를 기록한다. 자동 시험의 가짜 stdout으로 이 판정을 대체하지 않는다.

### Task 23: [메인 실행] Plane 회귀와 전체 검사를 마친다

**Files:** 저장소 변경 없음. 시험 대상 Plane 항목과 일지는 메인이 자격 증명으로 확인한다.

**Interfaces:**
- Consumes: 작업 21의 계약 시험, 작업 22의 실제 세션 결과, 전용 Plane 시험 항목과 격리한 상태 폴더.
- Produces: 실서비스 전후 비교와 `lint test secrets sast deps matrix install` 일곱 검사의 판정.

- [ ] **Step 1. 비교 기준을 잡는다.** 1단계 실서버 점검에 쓴 Plane 프로젝트를 forge-ledger 저장소의 `.ledger/ledger.yml`에서 확인하고 메모리 프로필의 수동 프로젝트 항목을 그 대상과 대조한다. 새 결정 절과 기본 일지 항목은 실측 뒤 남기는 것으로 합의했다. 표준 Plane 일지 목적지는 기존 설정을 사용하고 결정 프로젝트와 구분해 기록한다. 메인은 대기 전송이 없는 동일 초기 상태를 한 번 복제해 내용이 같은 독립 사본 둘에서 1단계 끝과 현재 커밋을 각각 실행한다. 저장소·날짜 구간·조회 권한·신선도 조건을 맞춘다. 공개 결과에는 항목 종류·건수·종료 코드만 쓴다. 이전 실측 임시 사본은 이미 정리됐으므로 의존하지 않는다. 기본 프로필에서 `next`, `log show --all --from <시작일> --to <끝일>`, `sync`, `status --json`을 순서대로 실행하고 쓰기 전에 출력·건수·소스 키를 대조한다.

  비교 전에 종료 코드·소스 키·프로젝트/작업 식별과 상태·일지 ID와 본문·항목 수를 고정 비교 대상으로 정한다. `last_ok_at`, `last_sync_at`과 실제 실행 소요·경과 표시는 같은 규칙으로 정규화하고 원천 항목의 수정 시각·요청 수 상한은 보존한다. 각 회차 직전·직후 읽기 전용 조회로 비교 대상의 식별자·수정 버전·건수를 기록한다. 양쪽 사이에 원격 자료 또는 시간 경계에 따른 집계 대상이 달라졌으면 비교를 무효로 하고 새 동일 초기 사본 둘로 다시 실행한다.
- [ ] **Step 2. 시험용 항목에서 작업 한 주기를 확인한다.** 커밋이 있는 시험 저장소에서 `work start <코드>`, `work note <코드> --did 점검 --next 검증`, `work verify <코드> --cmd 점검 --exit 0`, `work end <코드> --done --result 완료`를 실행한다. 각 종료 0과 기존 댓글·상태·담당자 전이를 확인한다.
- [ ] **Step 3. 일지와 메모리 목적지를 대조한다.** 기본 Plane에서 `log add` → `log sync` → `log show` 후 새 항목 한 번과 잔여 대기 0건. 메모리 `decide` 실행 전 같은 프로젝트의 기존 결정 문서를 읽기 전용으로 조회해 `require_container`가 반환할 대상이 있는지 확인한다. 없으면 결정을 쓰지 않고 이 실측을 미통과로 기록한다. 확인한 문서의 기존 절 수를 기록한다. forge-ledger 작업 트리 밖에 `memory_repo=$(mktemp -d)`로 시험 폴더를 만들고 `git -C "$memory_repo" init -q`로 초기화한다. `test ! -e "$memory_repo/.ledger" && test ! -L "$memory_repo/.ledger"`로 `.ledger/`가 없음을 확인한다. 저장소 밖의 메모리 프로필에서 `repos[].path`는 이 임시 저장소의 실제 루트로, `repos[].plane.projects[].key`는 Step 1에서 확인한 같은 Plane 프로젝트 키로 지정한다. 이 저장소를 현재 폴더로 삼아 `profile show`에서 수동 항목과 `agent-memory` 선택을 확인한 뒤 `fact add`, `decide`, `log add`를 실행한다. Plane 결정 문서에만 결정이 한 번 반영되고 새 메모리 일지의 Plane 건수·저장소 파일·로컬 일지 변화가 모두 0인지 확인한다. 시험 결과 보고에 실제로 남은 항목 목록(결정 프로젝트의 새 결정 절, 표준 일지 대상의 새 항목, 작업 흐름에서 남은 댓글·상태 변경)을 시험용 별칭·종류·건수로 적는다. 항목은 삭제하지 않는다.

  메모리 명령마다 직전·직후 저장소와 `worklog/`, Plane 일지 건수를 비교한다. 개인 대기 전송은 별도 관측 구간에서 댓글의 개인 ID·본문, 전송 표시와 잔여 0을 확인한다. `log add`가 즉시 보낸 경우 뒤따르는 `log sync`의 추가 전송 기대값은 0이다.
- [ ] **Step 4. 공통 확인 G를 실행한다.** 전체 시험 OK, 동결 검사 둘과 커밋 후 lint 통과를 기록한다. `python3 ci/scan_exposure.py --range e9eb72b..HEAD`는 `노출 없음`이어야 한다.
- [ ] **Step 5. 같은 HEAD의 전체 CI(자동 검사)를 실행한다.** `bash scripts/ci-local.sh all` → `lint test secrets sast deps matrix install` **7/7 통과**. 실패하면 작업 23의 완료 판정을 멈추고 원인 작업에서 재현·수정해 새 커밋을 만든다. 새 HEAD에서 G와 all을 다시 통과시킨다. 작업 22의 두 세션과 작업 23의 Plane 실측 각각에 관찰한 해시를 붙이고, 최종 HEAD의 증거가 없는 실측은 해당 HEAD에서 재실행한다. 각 회차에 남긴 시험 항목도 별칭과 건수로 기록한다. 같은 해시의 G·all·두 실측 증거가 갖춰지면 완료한다.
