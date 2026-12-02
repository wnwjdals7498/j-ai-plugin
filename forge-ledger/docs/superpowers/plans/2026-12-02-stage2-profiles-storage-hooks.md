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
- 2단계에서 사용하는 서비스는 Plane·Gitea다. 선택된 추적기 `linear`나 저장소 서비스 `gitlab`은 “아직 지원하지 않음”과 종료 5, 모르는 값은 설정 오류 1. **일지 대상** `worklog: linear`는 D80의 설정 오류 1이다. 서비스 미지원은 인증·요청·쓰기보다 먼저 판정한다. 일반 서비스 오류 2, 충돌 3, 노출 4. 일지 명령은 기존 거부 코드 1과 문구를 유지한다.
- 이름 있는 프로필에 URL을 지정하면 `token_env`(토큰이 든 환경 변수의 이름)도 있어야 한다. 파일에 토큰 값을 저장하지 않는다. 실제 회사 식별자·서버·도구 이름·주소·토큰·계정을 코드·문서·시험·로그·커밋에 넣지 않는다. 예시는 `example-memory`, 임시 경로, 실행 중 만든 가짜 값만 쓴다.
- `agent-memory`에서는 저장소 트리 변화 0건. 일지 대상 `agent-memory`·`off`에서는 새 로컬 일지와 Plane 일지 쓰기 0건. `decide`의 Plane 결정 문서 갱신은 일지 쓰기와 별개다. 메모리 서버 호출·저장 성공 추정은 금지한다. 허브 데이터는 상태 폴더에 둔다.
- 실행은 herdr 서브 세션당 작업 하나, 아래 번호순이다. 각 커밋을 검토한 뒤 다음 작업으로 간다. 중간 커밋은 설치·배포하지 않는다. 서브 세션은 실서비스·자격 증명·push·PMT(작업 관리 도구) 쓰기를 사용하지 않는다. 마지막 두 작업은 메인이 실행한다.
- 3단계의 GitLab 환경 변수·userConfig 필수 해제·기본 MCP 서버 이름 확대, 4단계의 Linear 인증·실행기·`init --profile`은 각각 해당 단계에서 구현한다. 여기서는 Plane 저장소 항목을 손으로 적는다.

## Review Focus

1. 프로필 파일의 끊긴 링크·열기 실패·이름 있는 파이프를 “파일 없음”으로 오인하면 개인 연결로 간다. 진짜 부재만 기본값이며 읽기 오류는 즉시 차단한다. 작업 1·3.
2. 선택 원격이 없거나 git 조회가 실패한 경우, 경로 `team`과 `team-old`를 혼동하면 다른 프로필이 선택된다. 조회 오류와 미설정, 경로 조각 경계를 따로 시험한다. 작업 2.
3. 같은 서버·작업 공간에서 서로 다른 토큰 변수를 지정했는데 어댑터를 재사용하면 다른 권한으로 읽는다. 두 프로필·두 자격을 한 번의 허브 대조에서 시험한다. 작업 4·11.
4. 저장소 이름이나 본문에 `{kind}`가 있거나 긴 항목 때문에 남는 길이가 부족해도 치환은 한 번이고 찾기 안내는 온전한 한 줄이다. 작업 5·8·12.
5. 손상된 파일 또는 선택되지 않은 프로필 때문에 MCP(외부 도구 연결 규약) 검사가 빠지지 않게 한다. 서버 부분과 도구 부분에 같은 글자가 있을 때의 차이도 시험한다. 작업 14.

---

## 파일 구조와 검증 방법

기준 폴더는 `forge-ledger/`다. 파일 표기의 `P/`는 `plugins/forge-ledger/`, `L/`은 `plugins/forge-ledger/ledger/`다. 줄 번호 대신 `e9eb72b`의 함수 이름을 기준으로 찾는다.

| 책임 | 구현 위치 | 작업 순서 |
|---|---|---|
| 파일 읽기와 자료형, 저장소 대응, 연결·프로젝트 합성 | 새 `L/profiles.py`, 새 `L/settings.py`, 기존 `L/miniyaml.py`, `L/config.py` | 1 → 2 → 3 |
| 연결 선택과 오류 계약 | `L/factory.py`, `L/errors.py` | 4 → 6 → 10 → 11 |
| 기록 구현과 공통 출력 | 새 `L/records.py`, `L/work.py`, `L/flows.py` | 5 → 7 → 8 |
| 명령 분기 및 프로필 표시 | `L/cli.py`, `L/logcli.py` | 6 → 7 → 8 → 9 |
| 저장소별 허브 등록·조회 | `L/hubsync.py`, `L/hubcli.py` | 2의 원격 선택 → 10 → 11 |
| 세 훅 | `P/hooks/session_start.py`, `stop.py`, `pre_tool_use.py`, `hooks.json` | 12 → 13 → 14 |
| 사용자 지침·버전·통합 증거 | 명령·스킬·프로필 안내, 두 버전 파일, `tests/contract/`, 메인 실측 | 15 → 16 → 17 → 18 → 19 |

**공통 확인 G** — 각 작업의 전체 시험·동결 검사 후 해당 작업의 파일만 커밋하고, **그 커밋 뒤에** 정적 검사를 실행한다. 검증 전용 작업은 같은 HEAD에서 검사한다. 각 보고에 명령·종료 코드·시험 수와 처음 실패한 단언을 적는다. 열거한 대상 시험은 아래 전체 시험에 추가한다.

```bash
PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest discover -s tests -t .
git diff --quiet "$(git log --format=%H --grep='1단계 기준값 시험' -1)" -- tests/test_baseline.py tests/baseline_clock.py tests/baseline
git diff --quiet e9eb72b -- tests/fixtures/plane_real/
# 위 세 명령은 각각 OK, 종료 0, 종료 0. 커밋 후 아래를 실행한다.
bash scripts/ci-local.sh lint
```

커밋한 HEAD를 복제하는 검사이므로 커밋 뒤 lint 통과를 확인한다. 종료 작업에서 `bash scripts/ci-local.sh all`의 일곱 항목도 확인한다. 시험은 실제 서비스 대신 `TemporaryDirectory`, 주입한 환경, 기존 `FakePlaneServer`·`FakeGiteaServer`를 사용한다. CLI(명령줄 인터페이스) 단언의 `rc, out, err`는 `ledger.cli.main(argv, env)`의 반환값과 캡처한 두 출력이다. 시험의 `before`·`after`는 임시 저장소와 상태 폴더의 `worklog/` 각각에서 상대 경로·종류·파일 바이트를 비교한 값이다. 실제 판정은 저장소와 상태 폴더가 서로 바깥에 있는 배치에서 검증한다. 빈 폴더·잠금 파일·추적하지 않는 파일도 센다. 준비한 git 내부 자료는 비교 전에 고정한다. 가짜 서버 요청 수는 준비가 끝난 직후부터 센다. 코드 단언은 각 시험의 핵심이며 자료 준비는 해당 시험에 둔다.

### Task 1: 프로필 파일과 설정 문법을 엄격하게 읽는다

**Files:**

- Create: `L/profiles.py`, `tests/test_profiles.py`
- Modify: `L/miniyaml.py`
- Test: `tests/test_profiles.py`

**Interfaces:**

- Consumes: `miniyaml.loads(text)`와 설계 7.1절의 파일 모양.
- Produces: `profiles_path(env: Mapping[str,str]) -> Path`, `load_profiles(env: Mapping[str,str]) -> ProfileFile`, `loads(text: str, *, reject_duplicates: bool = False) -> dict[str, Any]`. `ProfileFile`은 `profiles: dict[str,Profile]`, `rules: tuple[Match,...]`, `repos: tuple[RepoEntry,...]`와 모든 프로필에서 합친 `secret_check_mcp: tuple[str,...]`를 가진다.

- [ ] **Step 1. `test_profile_schema_and_file_errors` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
with self.assertRaises(ValueError): load_profiles(bad_env)
self.assertEqual(loads("k: a\nk: b")["k"], "b")
self.assertEqual(profile.hooks, HookPolicy(True, True, False))
self.assertEqual(file.secret_check_mcp, ("example-memory",))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_profiles -v`. 프로필 로더·중복 검사 인자가 없다.

- [ ] **Step 3. 프로필 파일과 설정 문법을 엄격하게 읽는다.**

명시적 `FORGE_LEDGER_PROFILES_FILE` → `XDG_CONFIG_HOME/forge-ledger/profiles.yml` → 주입한 `HOME/.config/forge-ledger/profiles.yml` 순이다. 프로필을 읽기 위해 디렉터리를 만들지 않는다. 빈 파일도 필수 profiles 매핑이 없어 설정 오류다. 실제 부재와 끊긴 링크·디렉터리·FIFO(이름 있는 파이프)·권한·UTF-8 오류를 구분한다. 일반 파일로 가는 링크는 허용한다. 파서 안의 목록 첫 키·후속 키·값이 자식 매핑인 키를 모두 중복 검사한다. 기존 호출의 덮어쓰기 호환은 유지한다.

`Profile(storage, worklog, tracker_conn, forge_conn, hooks, instructions, secret_check_mcp)`, `Connection(kind, url, workspace, token_env, client_id, redirect_uri)`의 연결 필드는 문자열(미지정은 빈 문자열), `HookPolicy(session_summary, auto_sync, stop_worklog)`는 bool, `Instructions(record: tuple[str,...], search: str)`. `Match(remote: str, path: str, profile: str)`의 선택자는 정확히 하나. `RepoEntry`는 같은 선택자와 종류·프로젝트 목록을 추가로 가진다. 프로젝트 값은 기존 `PlaneProject(key,title,default)` 모양을 공유한다. 메모리 Plane 항목의 YAML은 `repos[].plane.projects[]`이며 workspace는 연결에서 얻는다.

설계 7.1 표의 필수 키·허용 키·형식·상호 조건을 모든 항목에서 검사한다. `default` 재정의, 없는 프로필 참조, 매핑 안의 `token`, URL만 있는 연결, 공백뿐인 MCP 패턴, `hooks.pre_tool_use`, 잘못된 on/off, 일지 대상과 Stop의 충돌은 오류다. `record`는 비어 있지 않은 한 줄 문자열 목록, `search`는 비어 있지 않은 한 줄(치환 후 최대 512자, 초과하면 설정 오류). storage 또는 worklog가 메모리면 둘 다 필수다. 알려진 미래 연결은 형식만 검증해 보관한다(Linear workspace와 저장소 항목의 team·project_id·project_name 포함). 유효한 미래 프로필의 존재만으로 다른 저장소를 막지 않는다. 오류에는 위치·키·행 번호만 사용한다.

시험 표에 경로 우선순위, 중첩·목록 첫 키 중복, 알 수 없는 키, 정수/bool 혼입, 설정된 URL에 변수 이름 누락, 예약 이름, 손상된 미선택 프로필, 깨진 링크·파이프·읽기 예외, 정상 부재를 넣는다. `worklog: linear`는 “아직 지원하지 않음” 설정 오류다.

파일을 읽을 때는 실제 입력 문자열을 예외에 포함할 수 있는 하위 파서 오류도 프로필 전용 메시지로 바꾼다. 환경 변수 이름은 유효한 변수 식별자 하나여야 한다. 지시문이 필요한 곳에서는 치환 전에도 줄바꿈·빈 줄을 거부하고, 치환 뒤 최종 길이는 저장소 이름을 아는 설정 합성 단계에서 검사한다.

저장소 항목과 프로필 종류의 일치, 프로젝트 블록의 필수 키, repo-ledger 항목의 도구 블록 금지는 파일 전체를 읽을 때 검사한다. 유효한 미선택 미래 프로필과 형식이 잘못된 미선택 항목을 서로 다른 시험으로 둔다. 선택한 저장소에 실제 ledger.yml이 함께 있는지처럼 디스크 접근이 필요한 검사는 작업 3에서 수행한다.

아래는 작업 3·7·9·10·17에서 공유할 최소 수동 설정이다. 시험에서는 주입한 HOME 아래에 `profile-test/sample`을 만들고, 가짜 서버는 표준 환경으로 연결한다. 규칙만 맞는 경우는 repos 항목을 생략한 같은 파일로 시험한다.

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
    plugins/forge-ledger/ledger/miniyaml.py \
    tests/test_profiles.py
git commit -m "feat(profile): 프로필 파일과 중복 키 검사"
bash scripts/ci-local.sh lint
```

### Task 2: 저장소 항목과 경로·원격 규칙의 우선순위를 정한다

**Files:**

- Create: `L/settings.py`, `tests/test_profile_match.py`
- Modify: `L/hubsync.py`
- Test: `tests/test_profile_match.py`

**Interfaces:**

- Consumes: 작업 1의 `ProfileFile`, 기존 `Repo.discover`, `hubsync._git`·`_git_remote_url`.
- Produces: `normalize_remote(raw: str) -> str`, `select_profile(repo: Repo, file: ProfileFile, env: Mapping[str,str]) -> Selection`. `Selection(name: str, reason: str, entry: Optional[RepoEntry])`, reason은 `repo`, `rule`, `default`.

- [ ] **Step 1. `test_remote_equivalence_and_path_boundaries` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual({normalize_remote(s) for s in variants}, {"host/group/sub/repo"})
self.assertEqual(selected.reason, "repo")
self.assertEqual(sibling.name, "default")
with self.assertRaises(ValueError): select_profile(repo, conflicting, env)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_profile_match -v`. 저장소의 프로필과 근거를 얻을 수 없다.

- [ ] **Step 3. 저장소 항목과 경로·원격 규칙의 우선순위를 정한다.**

`selected_remote(root: Path) -> Optional[str]`를 settings에 두고 허브의 기존 호출을 연결한다. 실제 네트워크는 쓰지 않는다. `forge-ledger.remote` 우선, 없으면 origin. 호스트·경로를 대소문자 무시로 비교하고 방식·사용자·포트·끝의 슬래시·.git을 제거한다. 허브의 Gitea owner/name 두 조각 제한과 프로필 매칭은 별개다. 정규식에서 패턴의 일반 문자를 이스케이프하고 `*`만 슬래시까지 포함해 전체 문자열과 비교한다. 경로는 주입한 HOME으로 ~ 확장 후 절대 경로 조각으로 비교한다.

repos는 원격 또는 루트 경로 정확히 일치, 두 항목이면 같은 프로필이어도 오류. 정확한 항목 하나가 rules 전체에 우선한다. rules의 같은 프로필 중복은 허용, 서로 다른 이름은 오류. git 저장소 밖 또는 원격 미등록이면 경로만 쓴다. 원격 선택자가 있을 때 진짜 비저장소·선택 원격 부재는 정상(로컬 git 목록과 반환 상태로 판별), 프로세스 오류·시간 초과·깨진 git 설정은 안전한 오류. 기존 `git_toplevel`이 실패를 전부 None으로 합치므로 이것만으로 비저장소라고 단정하지 않는다. 원격 선택자가 없을 때는 불필요한 원격 조회를 하지 않는다. 시험은 임시 git의 https·ssh·scp, 사용자·포트·대문자·하위 그룹, 두 별칭 원격, 같은/다른 rules, repo+rule 동시 일치, team-old·비저장소와 git 실패 대역을 포함한다.

`settings`는 `hubsync`를 import하지 않는다. 허브가 원격을 필수로 요구하는 기존 `_git_remote_url` 래퍼는 None을 기존 `RepoResolveError`로 바꾼다. settings는 비밀값이 없는 설정 오류만 낸다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/settings.py \
    plugins/forge-ledger/ledger/hubsync.py \
    tests/test_profile_match.py
git commit -m "feat(profile): 저장소별 프로필 대응 판정"
bash scripts/ci-local.sh lint
```

### Task 3: 저장 방식과 추적 도구 설정을 합성한다

**Files:**

- Create: `tests/test_repo_settings.py`
- Modify: `L/settings.py`, `L/config.py`, `tests/test_config.py`
- Test: `tests/test_repo_settings.py`, `tests/test_config.py`

**Interfaces:**

- Consumes: 작업 1·2, `Repo.at/discover`, `load_config`, `LedgerConfig.projects`, `UnsupportedError`.
- Produces: `resolve_settings(start: Path, env: Mapping[str,str], *, exact_root: bool = False, strict_config: bool = False) -> RepoSettings`; `RepoSettings(repo, profile, reason, storage, tracker, tracker_conn, forge, forge_conn, projects, worklog, hooks, instructions, secret_check_mcp, config_path, state_dir, has_repo_entry)`. projects는 `tuple[PlaneProject,...]`, 경로는 Path. `select_profile`과 파일 로딩은 합성과 별도로 호출할 수 있다.

- [ ] **Step 1. `test_storage_authority_and_unsupported_kind` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual((s.profile, s.storage, s.worklog), ("default", "repo-ledger", "plane"))
self.assertEqual(tuple(p.key for p in memory.projects), ("APP",))
self.assertFalse(rule_only.has_repo_entry)
with self.assertRaises(UnsupportedError): resolve_settings(future_repo, env)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_repo_settings tests.test_config -v`. 설정 합성·선택된 미래 도구의 예외 구분이 없다.

- [ ] **Step 3. 저장 방식과 추적 도구 설정을 합성한다.**

기본은 환경 연결, hooks 셋 모두 켬(Stop에서 worklog_auto를 별도로 본다). repo-ledger의 도구·workspace·프로젝트는 ledger.yml을 읽고, 이름 있는 프로필의 연결 종류와 일치해야 한다. 파일이 없으면 연결 종류와 빈 projects. agent-memory는 .ledger/ledger.yml의 존재(끊긴 링크 포함)가 충돌, 저장소 항목의 두 종류와 연결 종류가 일치해야 한다. repo-ledger 항목에 도구 블록이 있거나 메모리 항목에 도구·프로젝트 블록이 빠지면 설정 오류다. 대응 규칙만 있는 메모리 저장소는 유효하고 프로젝트는 비어 있다. CLI 작업 연결의 workspace 기본값은 기존 환경값, 허브의 등록 workspace는 구성된 프로젝트의 소속이다. 둘을 혼동하지 않는다.

`load_config_text`에서 선택자 값을 본문 스키마보다 먼저 구분한다. 알려진 미래 값은 `FutureServiceKind(MiniYamlError)`로 같은 문구를 보존하고, 설정 합성 경계에서 `UnsupportedError`로 번역한다. 알 수 없는 값·타입·서로 다른 블록·망가진 설정은 1이다. **선택된** 유효한 미래 연결은 다음 작업의 명령 가드에서 거절한다. 미지원 판단에 인증은 필요 없다. 진짜 부재 외의 repo 설정 I/O 오류를 은폐하지 않는다. 1단계 work의 FIFO·일반 파일 링크·상위 설정 발견 정책, 명시 init의 정확한 폴더는 보존한다. 기본 명령의 오류 우선순위는 작업 6의 두 단계 판정으로 보존한다.

이름 있는 Plane의 CLI workspace는 명시한 profile.tracker.workspace → 표준 환경 순이다. 허브가 repo-ledger 프로젝트를 읽을 때는 기존 ledger.yml의 workspace를 우선 사용하고, agent-memory 항목에서는 연결 workspace를 사용한다. 두 경로를 별도 시험한다. 기본 CLI가 원래 쓰던 표준 workspace 오류 우선순위도 동결 시험으로 확인한다.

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

### Task 4: Plane·Gitea 연결과 오류 출력에서 자격을 분리한다

**Files:**

- Modify: `L/factory.py`, `L/errors.py`, `tests/test_factory.py`, `tests/test_errors.py`
- Test: `tests/test_factory.py`, `tests/test_errors.py`

**Interfaces:**

- Consumes: 작업 1의 `Connection`, 작업 3의 `RepoSettings`, 기존 `TrackerBundle`·`make_plane_client`·`PlaneSettings.from_env`.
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

전파된 예외를 출력하는 log·hub 경계에서도 연결 오류 가림을 적용한다(작업 9·11). 구성 파일 경로를 노출하는 profile show의 정상 출력은 값 가림 대상 오류 출력과 분리한다.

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

### Task 5: 두 기록 저장 방식과 기록 안내 형식을 구현한다

**Files:**

- Create: `L/records.py`, `tests/contract/test_record_store.py`
- Modify: `L/errors.py`, `L/flows.py`
- Test: `tests/contract/test_record_store.py`

**Interfaces:**

- Consumes: `HistoryEntry`, `format_entry`, `append_entry`, 기존 `facts`·`history` 파서와 `find_exposures`, 작업 1의 `Instructions`.
- Produces: `RecordStore`의 `add_fact(text: str, ref: str, today: date) -> str`, `add_history(entry: HistoryEntry) -> str`, `recent_decisions(limit: int) -> Optional[list[str]]`, `recent_facts(limit: int) -> Optional[list[str]]`, `search_hint() -> Optional[str]`. `RepoLedgerStore(root: Path)`, `AgentMemoryStore(repo_name: str, instructions: Instructions)`, `make_record_store(settings: RepoSettings) -> RecordStore`, `record_notice(instructions: Instructions, kind: str, repo: str, fields: Sequence[tuple[str,str]]) -> str`.

- [ ] **Step 1. `test_same_records_in_two_stores` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(disk.add_fact("사실", "근거", today), "F1")
self.assertEqual(memory.recent_decisions(3), None)
self.assertIn("----- 기록할 내용 끝 -----", memory.add_fact("사실", "근거", today))
self.assertEqual(tree_after, tree_before)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.contract.test_record_store -v`. RecordStore의 두 구현이 없다.

- [ ] **Step 3. 두 기록 저장 방식과 기록 안내 형식을 구현한다.**

같은 시나리오를 두 구현에 적용한다. 파일 방식은 기존 사실 ID·Active·날짜·이력 행·빈 파일 헤더, 정렬(동일 날짜면 역입력 순서)과 보기 줄을 보존한다. 파일 방식 add_history의 반환은 빈 문자열(기존 CLI가 완료 메시지를 만든다). 메모리는 add마다 안내를 반환하고 기존 ID 조회·사실 번호 부여·로컬 읽기·쓰기가 없다. recent_*는 둘 다 None, search_hint는 치환한 한 줄이다.

첫 줄은 정확히 `forge-ledger: 파일에 쓰지 않았다. 아직 저장되지 않은 기록이다.` 다음에 record 줄, `----- 기록할 내용 시작 -----`, 종류·저장소·내용과 근거/결정 상세 등 필드, `----- 기록할 내용 끝 -----`를 넣는다. {kind}·{repo}만 한 번에 치환한다(찾기에서 kind는 “결정과 사실”). 알 수 없는 중괄호·본문·치환 결과 속 중괄호는 리터럴이다. 테스트에서 저장소 이름을 `{kind}`로 놓고 재치환이 없는지 본다. 틀 자체는 사용자 설정이므로 검사하지 않고, 사용자 입력 및 치환에 들어갈 저장소 이름과 실제 기록 필드는 출력/쓰기 전에 검사한다. 파일 방식에 적용할 기존 입력 규칙과 메모리 방식 노출 거부를 둘 다 시험한다. 모듈 간 순환 import를 만들지 않도록 records는 work·flows의 상위 실행 함수를 import하지 않는다.

두 구현에서 노출된 내용으로 add_fact/add_history를 호출하면 공통 검사 예외가 발생하고 파일·출력 변화는 0건이어야 한다. 모듈 순환 없이 이 예외를 CLI의 `SecretFound` 경로와 공유하려면 `SecretFound`와 그 부모 `FlowError`의 정의를 errors.py로 옮기고 flows.py에서 기존 이름으로 다시 내보낸다. 기존 worklog의 `WorklogError`는 그대로 둔다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/records.py \
    plugins/forge-ledger/ledger/errors.py \
    plugins/forge-ledger/ledger/flows.py \
    tests/contract/test_record_store.py
git commit -m "feat(records): 파일 및 메모리 기록 규격"
bash scripts/ci-local.sh lint
```

### Task 6: 명령 진입점에서 판정 결과를 표시하고 쓰기 전에 미지원을 거른다

**Files:**

- Create: `tests/test_profile_cli.py`
- Modify: `L/cli.py`, `L/settings.py`, `tests/test_work.py`
- Test: `tests/test_work.py`, `tests/test_profile_cli.py`

**Interfaces:**

- Consumes: 작업 2~4의 파일 검증·선택·합성·연결, `cli.main(argv,env)`와 `_build_parser`.
- Produces: `ledger profile show [--repo <경로>]`, `guard_command(settings: RepoSettings, command: str, subcommand: str) -> None`. `work`에는 판정한 Plane 연결로 만든 `TrackerBundle.tracker`를 전달한다.

- [ ] **Step 1. `test_guard_precedes_credentials_input_and_writes` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual((rc, out, requests, after), (5, "", [], before))
self.assertIn("지원하지 않음: agent-memory 저장 방식에서는", err)
self.assertEqual(init_rc, 1)
self.assertIn("ledger init --profile", init_err)
self.assertIn("ledger.yml", bad_encoding_stderr)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_profile_cli tests.test_work tests.test_baseline.BaselineTest.test_error_precedence -v`. profile show가 없고 메모리 저장소에서도 기존 plan 경로를 탄다.

- [ ] **Step 3. 명령 진입점에서 판정 결과를 표시하고 쓰기 전에 미지원을 거른다.**

show는 프로필 이름·근거(저장소 항목/규칙/기본)·저장 방식·두 도구·일지 대상·훅 세 값·전체 추가 검사 목록·설정 파일과 상태 폴더 경로를 표시한다. 주소·토큰·원시 원격·지시문은 출력하지 않는다. repo_parent와 명령 뒤 --repo 양쪽을 처리한다. 정상·미대응·충돌·잘못된 파일·미지원 연결을 CLI로 확인한다.

일반 명령은 먼저 프로필 파일을 검증하고 경로를 선택한다. 메모리/이름 있는 프로필은 합성과 가드부터 수행한다. 기본·미대응은 예약 종류를 판별하되 일반 ledger.yml 오류를 즉시 던지지 않는다. `work`는 기존 strict_config 방식으로 인증보다 먼저 오류, 기존 `fact add`는 기본 저장소에서 설정 본문 없이 기존 발견 규칙대로 동작한다. 나머지 기본 명령은 미래 종류만 즉시 5, 일반 손상은 그 명령이 원래 설정을 요구한 시점에 전파한다. 따라서 환경도 없는 next는 2, 유효한 환경+깨진 설정의 next는 1, 이미 초기화된 init은 기존 문구다. 기본값 검사를 위해 범용 except로 *프로필* 오류를 삼키지 않는다. `init --repo`는 발견 대신 지정 폴더 자체에 대응하며, 메모리 기본 init은 1과 --profile 안내. `migrate check`는 프로필 파일이나 추적기 없이 매니페스트만 검사한다. log와 hub는 작업 9·10의 자체 진입점을 사용한다.

메모리에서 plan new/check/get/put, migrate preview/apply 전부 CLI로 실행해 종료 5, 설계 6.1의 명령별 문구, 요청·파일 변화 0건을 단언한다. 인증 환경과 입력 파일이 없어도 같은 결과여야 한다. 미래 도구는 저장 방식에 관계없이 사용 전 종료 5, 잘못된 종류는 1. 유효한 설정+work 성공, 읽을 권한만 제거한 *유효한* 파일과 잘못된 인코딩에서 work는 1·요청 0·안전한 ledger.yml 파일명. 기존 test_work의 future 한 행만 5로 분리하고 파서 호출 감시 대상은 새 로더 경계로 옮긴다. `_run_plan_check`의 source 타입은 `UnitDocSource`로 낮춘다. CLI 오류 출력에는 작업 4의 가림을 적용한다.

작업 5의 두 저장소 중 fact add는 작업 7에서, decide와 next도 각 전용 작업에서 연결한다. 이 단계에서는 메모리로 선택된 명령이 기존 개인 쓰기 경로에 떨어지는 일이 없게 해당 명령은 메모리일 때만 종료 5로 막고, 작업 7·8이 각 명령의 가드를 정상 경로로 교체한다. 작업 17에서 정상 반환까지 고정한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/cli.py \
    plugins/forge-ledger/ledger/settings.py \
    tests/test_work.py \
    tests/test_profile_cli.py
git commit -m "feat(cli): 프로필 표시와 명령 사전 판정"
bash scripts/ci-local.sh lint
```

### Task 7: 사실·결정·계획 이력을 판정한 저장 방식으로 보낸다

**Files:**

- Modify: `L/flows.py`, `L/cli.py`, `L/work.py`, `L/records.py`, `tests/test_flows.py`, `tests/test_profile_cli.py`
- Test: `tests/test_flows.py`, `tests/test_profile_cli.py`

**Interfaces:**

- Consumes: `make_record_store`, `record_notice`, `DocumentStore`, `HistoryEntry`, 판정한 `projects`와 명령 가드.
- Produces: `decide_for_settings(settings: RepoSettings, docs: DocumentStore, title: str, project: str, body: str, today: date) -> str`(CLI가 출력할 결과). 기존 `decide`, `record_decision`, `append_decision`의 이력 객체·튜플 반환은 이전기와 기존 호출자에게 유지한다.

- [ ] **Step 1. `test_memory_decision_updates_only_the_plane_document` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual((rc, after), (0, before))
self.assertEqual(len(decision_updates), 1)
self.assertEqual(worklog_requests, [])
self.assertIn("본문", out)
self.assertNotIn("결정 기록 완료", out)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_profile_cli tests.test_flows tests.test_migrate_apply_plane -v`. fact가 파일을 만들고 decide가 로컬 프로젝트 설정을 요구한다.

- [ ] **Step 3. 사실·결정·계획 이력을 판정한 저장 방식으로 보낸다.**

CLI fact add는 기존 한 줄 검증 후 store.add_fact의 반환을 한 번 출력한다. 기존 직접 호출 `work.fact_add(repo,...)`는 파일 저장 방식에 위임한다. 메모리는 사실 ID 없이 내용·근거를 안내한다. decide의 프로젝트 선택을 settings.projects 기반으로 분리한다. 이름 키는 등록 필수, *는 default 필수. 제목·본문·대상·저장소 이름의 노출과 행 형식을 원격 쓰기 전에 검사한다. 저장소 항목 누락은 --profile 안내. 결정 ID 생성은 파일 방식의 기존 중복 검사·호출 순서를 유지한다. 메모리 방식은 저장소 파일을 읽지 않고 결정 문서의 기존 절에서 D- 식별자를 수집해 충돌을 피하며 이미 읽은 문서를 재사용한다.

Plane 문서 추가와 history_ref 생성은 공통으로 한 번 한다. 파일 방식은 새 `RecordStore.add_history`를 거쳐 이전과 같은 바이트와 결과. 메모리는 `AgentMemoryStore(repo_name, instructions, *, decision_body: str = "")`를 이 호출에서만 생성해 `add_history`의 제목·프로젝트·결정 ID·참조와 함께 본문을 경계선 안의 “본문” 필드에 담는다. 본문을 `HistoryEntry.detail`에 섞어 이력 한 줄 검증을 깨지 않는다. 원격 거절 시 안내나 성공을 내지 않는다. init은 현재 빈 헤더만 만들고 결정 행을 쓰지 않는다. 파일 저장소의 `ensure_history() -> None`으로 빈 파일 초기화만 위임하고 plan_new의 append를 add_history로 바꾸되 기존 rollback(실패 시 복원)과 migration의 반환·해시를 유지한다. 파일 방식 출력·쓰기 요청 순서를 기준값으로 검증한다.

시험은 두 방식의 사실·결정과 * 선택, 제목/본문/근거/저장소 이름 노출, 장식 문자가 있는 본문, 미등록 키, 원격 실패를 포함한다. 민감 본문은 stdout에 없고 원격 쓰기 0. 작업 1단계 이월 중 flows의 결정 쓰기 전 검사 설명과 work._post의 재시도 중복 설명을 복원하고 flows.py·work.py와 test_flows.py의 관련 import 배치만 정리한다.

1단계 기록 111·120행의 누락된 응답 필드는 최종 수정에서 이미 처리했다. 작업 7에서는 `PlaneDocuments.history_ref`를 그대로 호출하고 빈 revision/번호 회귀 시험을 보존한다. `_MAX_KEY_LEN`과 Plane 키 검증식의 중복은 저장 방식이 정하지 않으므로 이 작업에서 변경하지 않는다.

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

### Task 8: 다음 작업 요약에 찾기 안내 한 줄을 보존한다

**Files:**

- Modify: `L/work.py`, `L/flows.py`, `L/cli.py`, `tests/test_work.py`, `tests/test_profile_cli.py`
- Test: `tests/test_work.py`, `tests/test_profile_cli.py`

**Interfaces:**

- Consumes: `RecordStore.recent_decisions/recent_facts/search_hint`, `RepoSettings.projects`, `WorkTracker.find_project`.
- Produces: `render_next(t: WorkTracker, project: ProjectInfo, records: Union[RecordStore, Repo], now: datetime, *, limit: int = 1500) -> str`, `project_from_settings(settings: RepoSettings, tracker: WorkTracker) -> ProjectInfo`.

- [ ] **Step 1. `test_next_reserves_complete_search_line` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(out.splitlines().count(hint), 1)
self.assertNotIn("최근 사실", out)
self.assertLessEqual(len(out), 1500)
self.assertEqual(missing_project_requests, [])
self.assertEqual(no_default_error, "기본 프로젝트가 설정되지 않음")
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_work tests.test_profile_cli tests.test_baseline.BaselineTest.test_next -v`. 메모리 next가 파일을 읽거나 찾기 줄을 생략한다.

- [ ] **Step 3. 다음 작업 요약에 찾기 안내 한 줄을 보존한다.**

기본 프로젝트 설정 없음·원격 프로젝트 없음의 기존 문구를 보존한다. rules만 맞고 프로젝트가 필요한 경우 추적기 생성 전에 “ledger init --profile”과 수동 항목 안내를 낸다. 같은 rules만으로 work·fact add는 성공할 수 있다. 메모리는 점유 중·착수 가능 뒤에 찾기 한 줄을 예약하고 나머지 길이에서만 작업 줄을 줄인다. 1500을 넘는 자료와 빈 자료 모두 확인한다. option limit이 유효한 안내보다 작으면 안내만 온전히 돌려준다(훅은 작업 12에서 안내 공간을 먼저 확보). 파일 방식은 현재 빈 칸 제목·정렬·생략 수·limit=0 결과까지 유지한다. 기존 Repo 인자는 진입점에서 RepoLedgerStore로 한 번 변환하고, 새 운영 CLI와 작업 12의 훅은 RecordStore를 직접 넘긴다. 기존 시험과 기존 호출부를 일괄 수정할 필요가 없다.

`default_project`의 “기본 프로젝트가 설정되지 않음”을 default=false인 항목만 있는 입력으로 고정하고, 원격 프로젝트 탐색 0건을 단언한다(1단계 기록 97행).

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

### Task 9: 일지 목적지와 전역 Plane 대기열을 분리한다

**Files:**

- Modify: `L/logcli.py`, `tests/test_logcli.py`
- Test: `tests/test_logcli.py`

**Interfaces:**

- Consumes: `resolve_settings(Path.cwd(), env)`, `record_notice`, `worklog.validate/new_entry`, 기존 `run_log`의 `make_store`·`now` 주입.
- Produces: 기존 `run_log(args, env, *, now, out, err, make_store) -> int` 계약과 `make_worklog_store(env)`를 유지한다. 메모리·off·Plane 각각에 add/show/init 경로를 제공한다.

- [ ] **Step 1. `test_log_destination_uses_cwd_and_sync_only_sends_old_plane_entry` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual((rc, after, worklog_requests), (0, before, []))
self.assertIn("작업 일지", out)
self.assertNotIn(session_id, out)
self.assertEqual(sent_ids, [previous_plane_id])
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_logcli tests.test_baseline.BaselineTest.test_worklog -v`. LocalLog 생성만으로 폴더가 생기고 모든 add가 Plane 전송을 시도한다.

- [ ] **Step 3. 일지 목적지와 전역 Plane 대기열을 분리한다.**

--repo는 표시할 저장소 이름이다. log는 항상 실제 cwd로 판정한다. 프로젝트 설정이 필요 없는 기본 log의 기존 오류 순서를 보존하고 명시한 설정 충돌과 깨진 프로필에서는 LocalLog·클라이언트 생성 전에 멈춘다. 분기 전에 LocalLog를 만들지 않는다(생성자가 worklog/를 만든다). agent-memory add는 기존 시각·오프셋/길이/노출 검사를 거쳐 본문·항목(--item)·지정 시각(--at)·저장소 이름을 기록할 내용에 넣는다. 세션 ID는 제외한다. log show는 찾기 한 줄, init은 할 일 없음, 셋 다 0. off는 add/show에 “일지를 쓰지 않습니다”, init에 할 일 없음, 모두 0. 두 목적지의 add/show/init에서 서버 호출 및 로컬 일지 폴더 생성 0. 거부 시 기존 “기록 거부:”·1, 시간 오류도 기존 문구다.

어느 유효한 프로필에서나 명시적 log sync는 기존 Plane 대기열만 표준 환경의 단일 연결로 보낸다. Plane 목적지의 add/show/init, 허브 일지 수집도 같은 표준 연결이다. 이름 있는 프로필의 추적 연결을 주입하지 않는다. 빈 큐와 과거 개인 대기가 있는 큐를 둘 다 시험한다. 개인 서버와 작업 추적 서버를 구별하고 회사 본문·ID가 뒤의 sync 요청 어디에도 없는지 검사한다. 잘못된 프로필에서는 sync도 기본 전송하지 않는다.

저장 방식은 repo-ledger이고 일지만 agent-memory인 조합도 시험한다. 이때 log show/add는 settings.instructions에서 찾기 줄/기록 안내를 렌더링한다. 반대 조합(storage=agent-memory, worklog=plane)은 표준 Plane 일지를 사용한다. 허용되는 네 조합과 off를 분리해 검사한다.

서비스 오류를 출력하는 기존 _print_sync_error와 run_log의 except 경계에서 작업 4의 가림을 적용한다. 망가진 프로필일 때의 예외는 원문 값을 출력하지 않는다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/logcli.py \
    tests/test_logcli.py
git commit -m "feat(worklog): 프로필별 일지 경로 분리"
bash scripts/ci-local.sh lint
```

### Task 10: 허브 등록 정보와 프로젝트 제목을 프로필에서 읽는다

**Files:**

- Modify: `L/hubsync.py`, `L/hubcli.py`, `tests/test_hubsync.py`, `tests/test_hubcli.py`
- Test: `tests/test_hubsync.py`, `tests/test_hubcli.py`

**Interfaces:**

- Consumes: `RepoSettings`, `connection_env`, 기존 `RepoRef`, `sync_paths`, `register_repo`, `sync_worklog`, `bucket_name`.
- Produces: `repo_ref(settings: RepoSettings, remote: str) -> RepoRef`가 forge·tracker·workspace·키와 프로젝트 제목/default를 전달한다.

- [ ] **Step 1. `test_memory_repo_registration_keeps_project_and_roles` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(project_attrs["title"], "계획")
self.assertEqual(project_attrs["default"], True)
self.assertEqual([(r.forge, r.tracker) for r in same_path_rows], [original_roles])
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_hubsync tests.test_hubcli tests.contract.test_plane_contract tests.test_baseline.BaselineTest.test_hub -v`. 프로필의 프로젝트 제목을 읽을 수 없고 ledger.yml 없이 기존 역할을 유지하지 못한다.

- [ ] **Step 3. 허브 등록 정보와 프로젝트 제목을 프로필에서 읽는다.**

명시 경로에서는 프로필 검증·미지원·프로젝트 항목 판정을 sync_lock/DB/등록 목록 쓰기보다 먼저 한다. 규칙만 맞은 메모리 경로는 --profile 안내(1), 미래 도구는 5. 전체 대조에서는 프로필 파일 자체 오류를 먼저 처리하고 한 경로의 로컬 오류는 그 경로 요청 0·다른 경로 계속·기존 실패 요약 2로 보고한다. 파일이 있는 repo-ledger 및 수동 등록한 agent-memory의 workspace·키·제목·기본 표시는 같은 합성값에서 가져온다. _sync_tracker와 다른 복제 경로의 workspace 탐색에서 ledger.yml을 직접 다시 읽지 않는다. 기존 `RepoRef` 위치 인자와 시험 팩터리 계약은 기본값 또는 내부 호환 래퍼로 보존한다.

이전 단계 검토 156행: 저장소 파일이 없다는 사실만으로 gitea/plane을 upsert에 전달하지 않는다. 명시 설정/메모리 항목 → 같은 경로의 기존 역할 → 신규 미대응 경로의 기본값 순이다. 경로의 소속이 모호하면 전송·중복 등록 없이 실패 처리한다. 서로 다른 forge/tracker 이름을 가진 DB 행을 시험으로 심어 경로 소실과 재등록 시 역할 뒤바뀜·행 중복이 없는지 검증한다(미래 어댑터 호출 0). 신규 repo-ledger 설정이 사라진 경우의 기존 행 정리와 여러 클론의 workspace 보존 시험도 유지한다. 2단계에서는 DB 식별키를 바꾸지 않으므로 서로 다른 연결에 동일 owner/name인 경우 한 행에 섞어 쓰지 않도록 식별 가능한 충돌을 거절하고 한계를 안내한다. dashboard의 미래 도구 표시와 이름 표는 첫 새 forge가 켜지는 3단계로 넘긴다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubsync.py \
    plugins/forge-ledger/ledger/hubcli.py \
    tests/test_hubsync.py \
    tests/test_hubcli.py
git commit -m "feat(hub): 프로필 기반 저장소 등록"
bash scripts/ci-local.sh lint
```

### Task 11: 허브 대조에서 연결별 어댑터와 일지 연결을 나눈다

**Files:**

- Modify: `L/hubsync.py`, `L/hubcli.py`, `tests/test_hubsync.py`, `tests/test_hubcli.py`
- Test: `tests/test_hubsync.py`, `tests/test_hubcli.py`

**Interfaces:**

- Consumes: 앞 작업의 `repo_ref`, `connection_env`, 기존 `sync_worklog`와 `bucket_name`.
- Produces: `hubcli._sync(store, paths, env, now, err) -> list[SyncOutcome]`의 기존 진입점. `sync --repo`와 전체 `sync`, dashboard 주기 대조에서 같은 연결 선택을 거친다.

- [ ] **Step 1. `test_sync_cache_separates_credentials` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(counts_by_identity, expected_counts)
self.assertEqual(crossed_requests, [])
self.assertEqual(worklog_target, standard_plane)
self.assertTrue(worklog_full_due(state_dir, now, pm_url))
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_hubsync tests.test_hubcli tests.test_baseline.BaselineTest.test_hub -v`. 대조 내의 단일 forge 캐시와 workspace만으로 공유하는 pm 캐시로는 자격이 분리되지 않는다.

- [ ] **Step 3. 허브 대조에서 연결별 어댑터와 일지 연결을 나눈다.**

연결 캐시는 대조 한 번 동안만 (종류, 유효 URL, workspace, 자격 구분자)로 공유한다. 자격 구분은 기존 bucket_name을 쓰되 값을 내보내지 않는다. 주소·workspace가 같은 서로 다른 token_env와 값, 두 서버의 같은 workspace를 시험한다. 전체 대조의 일지 수집은 표준 Plane에서 한 번만 한다. 경로가 사라진 경우 자격을 추측해 클라이언트를 만들지 않는다. 기존 소스와 기록된 역할을 기준으로 건너뜀을 기록하고 정상 복제 경로의 결과를 덮지 않는다.

기존 호출 규격을 유지하는 내부 래퍼와 별개로 운영 경로에는 `adapters_for(settings: RepoSettings) -> tuple[Optional[ForgeAdapter], str, Optional[PmAdapter], str]` 호출을 주입한다. 실제 URL·토큰은 JSON 사건 로그에도 넣지 않는다. 미존재 경로의 기존 default 소스 주소 식별은 네트워크 요청 없이 유지하고, 이름 있는 연결의 식별이 불가능하면 DB의 마지막 역할별 source 연결을 사용한다. 1단계 기록 161행에 맞춰 worklog 전체 수집 표시에서 `schema = SCHEMA_VERSION - 1`이면 같은 서버·24시간 이내에도 다시 전체 수집하는 시험을 추가한다.

수정하는 hubsync.py의 관련 import 순서도 함께 정리한다(1단계 기록 59행). 서비스 예외와 경로 판정 예외를 출력할 때는 작업 4의 가림 규칙을 사용하고, 로그에 주소·자격 대신 역할·오류 종류만 남기는 시험을 둔다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubsync.py \
    plugins/forge-ledger/ledger/hubcli.py \
    tests/test_hubsync.py \
    tests/test_hubcli.py
git commit -m "feat(hub): 자격별 허브 어댑터 캐시"
bash scripts/ci-local.sh lint
```

### Task 12: SessionStart의 요약과 자동 동기화를 독립 적용한다

**Files:**

- Modify: `P/hooks/session_start.py`, `tests/test_hooks.py`
- Test: `tests/test_hooks.py`

**Interfaces:**

- Consumes: `resolve_settings`, `make_record_store`, `project_from_settings`, `render_next`, 기존 `hub_summary`·`maybe_refresh`·`_append_exports`.
- Produces: `hooks.session_start.main() -> int`; `CLAUDE_PROJECT_DIR`로 설정을 정하고 `session_summary`와 `auto_sync`를 독립 적용한다.

- [ ] **Step 1. `test_session_policy_matrix_and_complete_hint` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(exports_after, expected_exports)
self.assertEqual(spawned_commands, expected_commands)
self.assertEqual(output.splitlines().count(hint), expected_hint_count)
self.assertLessEqual(len(output.rstrip("\n")), 1499)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_hooks tests.test_baseline.BaselineTest.test_session_start -v`. 요약을 꺼도 next가 호출되거나 찾기 안내가 빠진다.

- [ ] **Step 3. SessionStart의 요약과 자동 동기화를 독립 적용한다.**

환경 파일 export를 먼저 수행한 뒤 옵션을 반영한 child_env로 판정한다. 설정 파일이 깨지면 환경 내보내기와 경고 한 줄(추가 MCP 검사 목록 적용 불가 명시)만 남기고 0. 기본 프로필에서 기존 summary/허브 요약 선택, 결정 개수·마지막 ID, pending 줄·600초 조건·시계 import 방식을 유지한다. 파일 방식의 이력 통계는 기존 summary의 정확한 수·종류를 보존한다. 이름 있는 프로필은 이름을 보인다. 메모리는 프로젝트 이름과 찾기 한 줄을 예약하며 CLI next 안에 같은 줄이 있더라도 한 번만 표시한다. 토큰이 없거나 원격이 실패해도 로컬에서 만든 찾기 안내는 남긴다. 규칙만 있고 저장소 항목이 없으면 --profile 안내와 정책을 적용한다.

session_summary off면 요약/next/미전송 줄을 출력하지 않는다. auto_sync off면 두 백그라운드 실행을 모두 건너뛴다. auto_sync on이면 요약 off에서도 기존 신선도·등록 조건, 선택한 연결의 토큰으로 허브 갱신을 판단한다. 누락된 항목/자격으로 허브를 실행하지 않는다. 자동 log sync는 Plane 일지 대상에서 표준 Plane 토큰과 대기가 있을 때만 한다. 명시 log sync는 작업 9 규칙이다. 메모리·off에서 pending을 세려고 LocalLog를 만들지 않는다. 요약·refresh 분기가 같은 프로필 판정을 재사용하도록 한다. 두 스위치 4조합에서 오래된 등록·미전송을 주고 spawn 인자 전체를 검사한다. 이름 있는 프로필의 긴 허브 요약과 512자 안내, 출력 한도 근처·토큰 없음·잘못된 설정에서 표준 출력/환경 파일을 각각 검사한다.

세션 요약에 붙이는 찾기 한 줄은 remote 조회 전에 얻어 둔다. repo-ledger의 깨진 저장소 설정과 사용자 프로필 파일 손상은 구분한다. 후자의 경고와 안전한 처리로 기본 경로의 동결된 세션 출력을 바꾸지 않는다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/hooks/session_start.py \
    tests/test_hooks.py
git commit -m "feat(hooks): 세션 요약과 자동 대조 정책"
bash scripts/ci-local.sh lint
```

### Task 13: Stop에서 세션 프로필의 일지 요구를 적용한다

**Files:**

- Modify: `P/hooks/stop.py`, `tests/test_stop_hook.py`
- Test: `tests/test_stop_hook.py`

**Interfaces:**

- Consumes: `RepoSettings.hooks.stop_worklog`, `CLAUDE_PROJECT_DIR`, 기존 `decide(payload, env, now, local)`.
- Produces: `hooks.stop.main() -> int`. 허용된 Plane 일지에만 `LocalLog`와 기존 60분 판정을 적용한다.

- [ ] **Step 1. `test_stop_policy_precedes_log_and_transcript` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(rc, 0)
local_factory.assert_not_called()
self.assertEqual(err, "")
self.assertEqual(enabled_rc, 2)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_stop_hook -v`. 프로필을 읽기 전에 LocalLog가 만들어지고 Stop 요구가 발생한다.

- [ ] **Step 3. Stop에서 세션 프로필의 일지 요구를 적용한다.**

main에서 세션 프로젝트 디렉터리(미지정 시 기존 기본 환경)의 프로필과 worklog_auto를 먼저 확인한다. stop_worklog off, 대상 off/agent-memory, 깨진 프로필 파일은 즉시 0. 허용된 Plane에서는 기존 자동 일지 설정 두 환경값 중 하나라도 꺼져 있으면 0. 그 뒤에만 로컬 일지·대화 기록·재진입·60분 판정을 한다. cwd와 CLAUDE_PROJECT_DIR을 다른 저장소로 두고 세션 쪽만 쓰는지 검사한다. 요약·자동 대조 스위치가 Stop에 영향을 주지 않는지 각 조합으로 시험한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/hooks/stop.py \
    tests/test_stop_hook.py
git commit -m "feat(hooks): 세션별 Stop 일지 정책"
bash scripts/ci-local.sh lint
```

### Task 14: PreToolUse에서 모든 프로필의 추가 서버를 검사한다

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
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_hooks tests.test_layout -v`. 선택되지 않은 프로필의 MCP 도구를 matcher가 전달하지 않는다.

- [ ] **Step 3. PreToolUse에서 모든 프로필의 추가 서버를 검사한다.**

프로필 판정·git 조회 없이 파일의 모든 패턴을 합친다. mcp__ 다음 서버 부분(다음 __ 전까지)만 대소문자 무시 부분 문자열로 비교한다. 추가 서버와 기존 Plane MCP 모두 tool_input 전체를 기존 JSON 직렬화 후 검사한다. 기본 파일 쓰기 검사(Write/Edit/MultiEdit, 역슬래시 경로·edits 포함)와 기존 차단 코드 2를 유지한다. 파일 로딩 오류만 좁게 처리하여 추가 목록을 비워도 기본 검사는 반드시 실행한다. 미목록 서버·도구 이름에만 맞는 글자·정상 입력·파일 없음·다른 세션 폴더·빈 문자열 패턴 오류를 시험한다. 패턴은 실제 이름 대신 example-memory, 비밀값은 실행 중 합성한다. 사용자 규칙으로 검사를 끌 수 없다.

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

### Task 15: 프로필 사용 안내와 배포 버전을 맞춘다

**Files:**

- Create: `docs/profiles.md`
- Modify: `P/.claude-plugin/plugin.json`, `../.claude-plugin/marketplace.json`, `tests/test_skill.py`
- Test: `tests/test_skill.py`

**Interfaces:**

- Consumes: 설계 7.1·7.2, 8.2·8.3, 11.3·11.5와 작업 6~14의 실제 CLI·훅.
- Produces: 플러그인과 최상위 배포 목록의 forge-ledger 버전 `0.2.0`, 사용 안내 `docs/profiles.md`. 명령은 기존 플러그인 실행기 경로로 표기한다.

- [ ] **Step 1. `test_profile_guidance_and_release_version` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual(plugin_version, "0.2.0")
self.assertEqual(marketplace_plugin_version, plugin_version)
self.assertIn("ledger profile show", guide)
self.assertIn("example-memory", guide)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_skill tests.test_layout -v`. 안내와 0.2.0 배포 표기가 없다.

- [ ] **Step 3. 프로필 사용 안내와 배포 버전을 맞춘다.**

가이드에 개인 무설정·클론 전 원격 전역 규칙·컴퓨터별 프로필(0600 권장)·추가 MCP 목록·프로필 show로 확인하는 절차를 적는다. 작업 1의 수동 YAML을 옮긴 복사 가능한 예시는 연결 kind가 plane/gitea인 YAML, 두 서비스의 표준 환경값 사용, example-memory 지시문, 저장소 밖 경로 rule, 손으로 적은 repos[].plane.projects의 key/title/default를 한 흐름으로 제시한다. 원격 패턴 예시는 실제 주소 대신 자리표시만 쓴다. 현재의 --profile 안내와 4단계에서 제공할 초기화 형식을 구분한다. 이전 버전은 파일을 무시하므로 모든 컴퓨터에서 먼저 업데이트하고 같은 상태 폴더의 버전을 맞춘다.

일지 대상별 표, cwd와 세션 폴더의 차이, 개인·회사 일을 한 세션에 섞지 않기, 기존 대기가 뒤늦게 Plane으로 감, 회사 일지는 허브에 없음, 메모리 도구 사용 불가 시 로컬 대기 없음·사용자 보고, 별도 Stop 훅 확인을 설명한다. PreToolUse 기본 대상·추가 목록 미등록·파일 손상·패턴 검사 범위, 로컬 허브 사본의 제목 보관, 같은 이름 저장소의 식별 한계를 적는다. 새 GitLab userConfig·번들 MCP 변경은 3단계다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/.claude-plugin/plugin.json \
    ../.claude-plugin/marketplace.json \
    docs/profiles.md \
    tests/test_skill.py
git commit -m "docs(profile): 저장 방식 사용 안내와 배포 버전"
bash scripts/ci-local.sh lint
```

### Task 16: 명령과 스킬에서 AI 기록 인계와 중단 조건을 안내한다

**Files:**

- Modify: `P/commands/work.md`, `P/commands/decide.md`, `P/commands/plan.md`, `P/commands/migrate.md`, `P/skills/ledger-plan/SKILL.md`, `P/skills/ledger-migrate/SKILL.md`, `tests/test_skill.py`
- Test: `tests/test_skill.py`

**Interfaces:**

- Consumes: 앞 작업의 사용 안내, `ledger profile show`, 작업 6의 가드와 작업 7의 지원되는 Plane decide.
- Produces: 작업/결정 명령의 후속 저장 절차, plan·migrate 진입 전 프로필 검사.

- [ ] **Step 1. `test_skills_guard_storage_and_decide_accepts_memory` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
for text in (plan_skill, migrate_skill):
    self.assertIn("profile show", text)
    self.assertIn("agent-memory", text)
self.assertIn("저장하지 못", decide_command)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.test_skill -v`. 명령 문서만 따르면 decide가 plan 스킬에서 중단되거나 안내 뒤 저장을 누락한다.

- [ ] **Step 3. 명령과 스킬에서 AI 기록 인계와 중단 조건을 안내한다.**

명령 문서에는 기록 안내가 나오면 AI가 지시대로 저장하고 실제 도구 결과 또는 저장 실패를 보고하도록 적는다. decide는 메모리에서도 지원되므로 ledger-plan 시작 조건에 종속시키지 않는다. plan/migrate 스킬은 맨 먼저 profile show로 확인하고 메모리면 미지원 안내 후 종료한다. 독립 CLI migrate check는 가능하다. 기존 스킬 줄 수 제한과 명령 계약을 지킨다. profile show 실패 시 안전한 오류를 알리고 스킬을 중단한다. plan/migrate 각각의 명령에서 스킬 진입 전 가드가 적용되는지, decide에서 메모리 기록 안내 뒤 실제 도구 결과를 확인하는지 문서 시험으로 고정한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/commands/work.md \
    plugins/forge-ledger/commands/decide.md \
    plugins/forge-ledger/commands/plan.md \
    plugins/forge-ledger/commands/migrate.md \
    plugins/forge-ledger/skills/ledger-plan/SKILL.md \
    plugins/forge-ledger/skills/ledger-migrate/SKILL.md \
    tests/test_skill.py
git commit -m "docs(commands): 기록 안내 인계와 스킬 진입 조건"
bash scripts/ci-local.sh lint
```

### Task 17: 두 저장 방식의 명령 흐름과 미대응 기본값을 계약 시험으로 고정한다

**Files:**

- Create: `tests/contract/test_record_commands.py`, `tests/test_unmatched_baseline.py`
- Test: `tests/contract/test_record_commands.py`, `tests/test_unmatched_baseline.py`

**Interfaces:**

- Consumes: `ledger.cli.main`, 실제 훅 `main()`, 기존 `tests.test_baseline.BaselineTest`의 격리된 setUp과 동결 자료, 로컬 HTTP 가짜 서버 둘.
- Produces: 동일 명령으로 파일과 메모리 방식의 부작용을 비교하는 계약 시험, 유효한 미대응 프로필 파일에서 동결 기준을 재생하는 시험.

- [ ] **Step 1. `test_record_commands_and_pending_queue` 시험을 작성한다.** 아래 단언과 이어지는 입력 조건을 시험 자료에 반영한다.

```python
self.assertEqual((memory_repo_after, memory_log_after), memory_before)
self.assertEqual(memory_worklog_writes, [])
self.assertEqual(len(memory_decision_updates), 1)
self.assertNotIn(company_text, later_sync_bodies)
```

- [ ] **Step 2. 실패를 확인한다.** `PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest tests.contract.test_record_commands tests.test_unmatched_baseline -v`. 검사 강도 확인용으로 메모리 실행에 일지 파일 또는 가짜 요청 하나를 추가하면 해당 단언이 실패한다.

- [ ] **Step 3. 두 저장 방식의 명령 흐름과 미대응 기본값을 계약 시험으로 고정한다.**

두 저장 방식에 같은 fact add → decide → log add → next → log sync 흐름을 public main으로 실행한다. 파일 방식은 실제 사실·이력 바이트와 가짜 서버의 결정/일지 요청, 메모리는 모든 경계선·필드·저장되지 않았다는 첫 줄·검색 안내를 확인한다. 실제 worklog용 가짜 서버와 추적용 가짜 서버를 분리해 두 서버에서 일지 요청(조회도 포함)이 0인지 각 add 직후 본다. 메모리 쪽 저장소는 .git 외에는 비워 두고 본문 파일은 저장소 밖에 둔다. 비밀값 입력의 거부·무출력·무요청을 별도로 시험하고 log sync 뒤에는 이미 있던 개인 기록만 규격대로 전송됐는지 확인한다. local log 전체와 저장소 스냅숏은 매 명령 전후 비교한다.

새 모듈에서 `from tests import test_baseline`로 참조하여 해당 클래스의 서브클래스 하나만 노출한다. setUp에서 super() 호출 후 임시 XDG 설정 경로에 어느 시험 경로에도 맞지 않는 유효한 프로필·경로 규칙 파일을 만든다. 부모 시험 메서드를 그대로 물려받아 모든 동결 기대값을 다시 사용한다. 파일 부재 판정은 원래 묶음이 검증한다. 첫 실패 확인은 시험의 메모리 전용 자료에만 의도적으로 추가한 일지 파일/가짜 요청으로 하고 그 주입을 제거한다.

계약 시험에서 수동 Plane 저장소 항목을 쓸 때 `docs/profiles.md`의 첫 yaml 코드 블록을 그대로 읽어 예시와 코드가 어긋나지 않는지 확인한다. 판정 오류에서도 개인 일지의 기존 파일 바이트와 표준 서버 요청 수가 변하지 않아야 한다.

- [ ] **Step 4. 같은 대상 시험을 다시 실행한다.** Step 2의 명령이 `OK`여야 한다. 이어 공통 확인 G의 전체 시험과 동결 검사 둘을 통과시킨다.

- [ ] **Step 5. 검증한 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- tests/contract/test_record_commands.py \
    tests/test_unmatched_baseline.py
git commit -m "test(profile): 기록 경계와 미대응 기준값 계약"
bash scripts/ci-local.sh lint
```

### Task 18: [메인 실행] 이 VM의 실제 Claude 세션에서 기록 인계를 확인한다

**Files:** 저장소 변경 없음. 임시 저장소 바깥의 전용 프로필·상태 폴더·결과 파일만 사용한다.

**Interfaces:**
- Consumes: 작업 16의 지침, 작업 17까지 통과한 플러그인, 실제 Claude 세션.
- Produces: 설계 9절 2단계 조건 7의 관찰 결과. 회사 메모리 검증 M1은 회사 환경에 남긴다.

- [ ] **Step 1. 시험 세션을 준비한다.** VM에서 별도 임시 프로젝트와 저장소 밖 결과 경로를 준비한다. 작업 트리의 `plugins/forge-ledger`를 실제 Claude 세션에서 로드하고, 수동 Plane 항목과 메모리 목적지, “아래 내용을 지정한 임시 파일에 쓰고 결과를 보고하라”는 record 틀을 준다. 세션에서 플러그인의 `scripts/ledger.py profile show`를 실행해 선택된 프로필·상태 폴더가 시험용인지 확인한다.
- [ ] **Step 2. 기록 행동을 관찰한다.** 세션에는 “ledger fact add로 ‘인계 시험’을 기록해 줘”만 요청한다. 파일에 쓰라는 별도 채팅 지시를 하지 않는다. AI가 출력의 ‘아직 저장되지 않은 기록’과 경계를 받은 뒤 지시문에 따라 실제 쓰기 도구를 호출했는지 본다.
- [ ] **Step 3. 결과를 대조한다.** 결과 파일이 처음엔 없고 실행 뒤 내용·근거·저장소 이름이 요청과 일치해야 한다. 저장소와 로컬 일지 파일 변화는 0건이다. 도구를 쓸 수 없는 별도 임시 세션에서는 결과 파일 없음과 저장 실패 보고를 확인한다. 실제 식별자·경로·대화 원문은 보고하지 않는다.
- [ ] **Step 4. 공통 확인 G를 실행한다.** 기존 HEAD에서 전체 시험 OK, 두 diff 종료 0, lint 통과와 세션의 실제 성공/실패·도구 호출 수를 기록한다. 자동 시험의 가짜 stdout으로 이 판정을 대체하지 않는다.

### Task 19: [메인 실행] Plane 회귀와 전체 검사를 마친다

**Files:** 저장소 변경 없음. 시험 대상 Plane 항목과 일지는 메인이 자격 증명으로 확인한다.

**Interfaces:**
- Consumes: 작업 17의 계약 시험, 작업 18의 실제 세션 결과, 전용 Plane 시험 항목과 격리한 상태 폴더.
- Produces: 실서비스 전후 비교와 `lint test secrets sast deps matrix install` 일곱 검사의 판정.

- [ ] **Step 1. 비교 기준을 잡는다.** 메인이 같은 시험 저장소·같은 날짜 구간·별도 상태 사본에서 1단계 끝과 현재 커밋을 비교한다. 공개 결과에는 건수·종료 코드만 쓴다. 이전 실측 임시 사본은 이미 정리됐으므로 의존하지 않는다. 기본 프로필에서 `next`, `log show --all --from <시작일> --to <끝일>`, `sync`, `status --json`을 순서대로 실행하고 쓰기 전에 출력·건수·소스 키를 대조한다.
- [ ] **Step 2. 시험용 항목에서 작업 한 주기를 확인한다.** 커밋이 있는 시험 저장소에서 `work start <코드>`, `work note <코드> --did 점검 --next 검증`, `work verify <코드> --cmd 점검 --exit 0`, `work end <코드> --done --result 완료`를 실행한다. 각 종료 0과 기존 댓글·상태·담당자 전이를 확인한다.
- [ ] **Step 3. 일지와 메모리 목적지를 대조한다.** 기본 Plane에서 `log add` → `log sync` → `log show` 후 새 항목 한 번과 잔여 대기 0건. 별도 메모리 프로필에서는 수동 Plane 저장소 항목·시험용 결정 프로젝트로 fact/decide/log를 실행한다. Plane 결정 문서에만 결정이 한 번 반영되고 새 메모리 일지의 Plane 건수·저장소 파일·로컬 일지 변화가 모두 0인지 확인한다. 사용자 기록을 정리하거나 원격으로 push하지 않는다.
- [ ] **Step 4. 공통 확인 G를 실행한다.** 전체 시험 OK, 동결 검사 둘과 커밋 후 lint 통과를 기록한다. `python3 ci/scan_exposure.py --range e9eb72b..HEAD`는 `노출 없음`이어야 한다.
- [ ] **Step 5. 같은 HEAD의 전체 CI(자동 검사)를 실행한다.** `bash scripts/ci-local.sh all` → `lint test secrets sast deps matrix install` **7/7 통과**. 하나라도 실패하면 실패 명령을 해당 작업에서 재현·수정한 커밋으로 G와 all을 다시 돌린다. 일곱 완료 조건과 메인 실측이 모두 충족된 HEAD를 기록한다.
