# forge-ledger 3단계 GitLab 읽기 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Plane을 쓰는 저장소에서 기본 또는 이름 있는 연결로 GitLab의 저장소·열린 이슈·열린 MR(병합 요청)·파이프라인(자동 빌드 실행)을 읽어 허브와 화면에 표시한다.

**Architecture:** 선택한 저장소 설정 하나에서 연결 주소·자격·원격 경로를 정한다. GitLab 어댑터가 HTTP(웹 요청 규약) 응답을 기존 `ForgeAdapter` 자료형으로 번역하고, 허브는 기존 SQLite(로컬 데이터베이스)와 CI(자동 빌드·시험) 집계를 사용한다. GitLab에서 읽은 자료와 인증은 로컬에 한정한다.

**Tech Stack:** Python 3.9 표준 라이브러리, urllib, unittest, SQLite, POSIX 파일 잠금, 기존 대시보드 JavaScript.

**Spec:** `forge-ledger/docs/superpowers/specs/2026-12-01-linear-gitlab-adapters-design.md` 3·3.1·5절, 6.1·6.2·6.5·6.9절, 7.1~7.3·7.5·7.6·7.8절, 8.4·8.5절, 9절 시험 환경·계약 시험·3단계, 10절 G1~G6·V5~V7·C1, 11.1·12절. 설계와 계획을 함께 읽는다. 기준 커밋은 2단계 병합본 `3ce6a3e`다.

## Global Constraints

- Python 3.9, 3.10~3.13. 외부 패키지 추가 없이 표준 라이브러리, 2칸 들여쓰기 부분 YAML(설정 파일 문법), POSIX `fcntl`을 쓴다. ruff 줄 길이 120, mypy 엄격 검사, 시험 커버리지 하한 81%.
- Plane+Gitea 기본·미대응의 출력·종료 코드·파일 바이트·Plane 요청과 호출 수를 지킨다(D43). `method_version: 1`, 기존 이력·해시·일지·등록 목록·허브 스키마 2를 유지한다. 3.1절의 동결 데이터와 `tests/test_unmatched_baseline.py`의 단언을 수정하거나 재생성하지 않는다.
- GitLab은 GET(조회)만 사용한다. 허브 DB와 상태 폴더만 갱신한다. `init`의 기존 Plane 프로젝트 생성은 별도 명령이다. Linear는 4단계, `agent-memory` 규칙만 맞는 저장소는 수동 등록 안내, `init --profile`은 4단계다. 메모리 방식의 저장소 트리 변화는 0건이다.
- 프로젝트별 주소를 지정하면 `token_env`(비밀값을 읽을 환경 변수 이름)가 필요하다. 저장소 원격이나 서버가 돌려준 주소로 인증 요청을 만들지 않는다. 실제 주소·계정·토큰·회사 식별값·도구 이름을 코드·문서·시험·보고에 싣지 않는다. 예시는 예약 도메인과 실행 중 만든 시험용 값만 쓴다.
- 명령 입력·설정 오류 1, 일반 서비스 오류 2, 충돌 3, 노출 4, 미지원 5. 허브에서 한 종류 실패는 `partial`, 모두 실패한 소스가 있으면 `sync` 종료 2, 토큰이 없으면 기존 `skipped (no_token)`. 이름 있는 프로필의 오류를 기본 자격으로 재시도하지 않는다.
- 번호순 실행. 작업 1~14는 herdr 서브 세션 하나씩, 각 커밋 검토 뒤 다음 작업으로 넘어간다. 서브 작업은 로컬 HTTP 가짜 서버만 사용한다. 실서버·자격 증명·push·원격 쓰기·PMT(작업 관리 도구) 쓰기는 금지한다. 15~17은 메인이 최종 구현 커밋에서 실행한다. 각 작업에 공통 확인 G를 적용한다.

## Review Focus

1. 두 프로필이 같은 서버에 다른 토큰으로 접근하거나 응답에 다른 호스트의 다음 쪽·이동 주소가 있을 때 선택한 연결에만 요청이 간다. 작업 2·3·6·10.
2. 하위 설치 경로와 같은 글자로 시작하는 그룹, 여러 하위 그룹, 옮긴 복제본, 과거 역할만 남은 DB 행이 다른 저장소와 합쳐지지 않는다. 작업 7·8·10.
3. 태그와 기본 브랜치의 이름이 같거나 fork(별도 복제 프로젝트)의 브랜치 이름만 같을 때 실패를 잘못 세지 않는다. 최근 완료 실행과 열린 MR만 센다. 작업 4·5.
4. 파이프라인 접근 거부, 누락된 목록 헤더, MR 조회 실패, 알 수 없는 실행 상태에서도 독립적으로 읽은 이슈·MR·저장소 정보와 기존 성공 기록을 보존한다. 작업 3~5·10.
5. 상대 HOME, 잘못된 프로필, 빈 플러그인 설정에서 명령과 훅의 선택이 갈리지 않고 기본 비밀값 검사가 작동한다. 작업 1·12·13·15.

---

## 파일 구조와 검증 방법

기준 폴더는 `forge-ledger/`다. `L/`는 `plugins/forge-ledger/ledger/`, `P/`는 `plugins/forge-ledger/`다. 현재 파일은 기준 커밋의 함수 이름으로 찾는다. 아래 순서가 같은 파일의 편집 순서다.

| 책임 | 파일 | 작업 |
|---|---|---|
| 프로필 위치와 설정 판정 | `L/profiles.py`, `L/settings.py` | 1 → 10 → 11 |
| GitLab 읽기·중립 변환 | 새 `L/gitlab.py`, 새 `L/gitlab_runs.py`, 새 `tests/gitlab_fake.py`, 새 `tests/test_gitlab.py`, 새 `tests/test_gitlab_runs.py`, 새 `tests/contract/test_gitlab_contract.py` | 2 → 3 → 4 → 5 |
| 연결 생성·오류 가림 | `L/factory.py`, `L/errors.py` | 6 |
| 저장소 판정·등록·동기화 | `L/hubsync.py`, `L/hubcli.py`, 기존 `L/hubstore.py`의 저장소·소스 조회 | 7 → 8 → 10 |
| 화면·명령 | `L/hubview.py`, `P/dashboard/app.js`, `L/cli.py`, `L/flows.py`, `L/config.py` | 9 → 11 |
| 플러그인 사용자 설정·훅 | `P/.claude-plugin/plugin.json`, `P/hooks/session_start.py`, `P/hooks/pre_tool_use.py` | 12 → 13 |
| 사용자 안내·실측 | `P/docs/profiles.md`, 새 `P/docs/gitlab.md`, `../README.md`, 메인의 격리된 임시 자료 | 14 → 15 → 16 → 17 |

**공통 확인 G.** 각 작업의 대상 시험 명령은 아래 `ut`로 실행한다. 실패 단언을 먼저 관찰하고 구현 뒤 같은 명령에서 `OK`를 얻는다. 변경 작업은 아래 전체 시험과 동결 검사 후 명시한 파일만 커밋한다. 검증 전용 작업은 같은 HEAD에서 실행한다.

```bash
ut() { PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest -v "$@"; }
PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest discover -s tests -t .
git diff --quiet e98a655 -- tests/test_baseline.py tests/baseline_clock.py tests/baseline
git diff --quiet e9eb72b -- tests/fixtures/plane_real/
git diff --quiet 3ce6a3e -- tests/test_unmatched_baseline.py
# 전체 시험 OK, diff 각각 종료 0. 커밋 후 아래 명령이 종료 0이어야 한다.
bash scripts/ci-local.sh lint
```

`lint`는 커밋한 HEAD를 복제해 검사한다. 실패하면 원인 작업에서 수정 커밋을 만들고 새 HEAD에서 G를 반복한다. 각 보고에는 해시·명령·종료 코드·시험 수를 남긴다. 각 Step 1의 코드는 unittest의 핵심 단언이다. 임시 폴더와 명시적 환경에서 실행하고 HTTP 서버는 매 시험 정리한다. 가짜 요청 수는 준비 후부터 세고 실제 자격과 본문은 출력하지 않는다. CLI 시험의 `rc, out, err`는 `ledger.cli.main(argv, env)`의 종료 코드와 캡처한 두 출력이다.

## GitLab 공식 문서와 시험 가정

[검증] 2026-12-03 열람한 공식 문서의 절과 대응하는 요청은 아래와 같다. 날짜는 열람일이다. 문서의 버전별 이력과 시험 서버의 버전은 작업 15에서 대조한다.

| 절 | 확인한 사실 |
|---|---|
| [REST API · Namespaced paths](https://docs.gitlab.com/api/rest/#namespaced-paths), [REST API authentication · Personal, project, and group access tokens](https://docs.gitlab.com/api/rest/authentication/#personal-project-and-group-access-tokens) | `/api/v4`와 `PRIVATE-TOKEN` 헤더. 프로젝트 경로 전체의 슬래시를 인코딩한다. |
| [Projects API · Retrieve a project](https://docs.gitlab.com/api/projects/#retrieve-a-project) | `GET /projects/:id`는 숫자 또는 인코딩한 경로를 받는다. `path_with_namespace`, `default_branch`, `web_url`을 읽는다. |
| [Issues API · List all project issues](https://docs.gitlab.com/api/issues/#list-all-project-issues) | `GET /projects/:id/issues`, `state=opened`, `scope=all`. `iid`는 프로젝트 안에서의 번호다. 제목·라벨 이름 목록·생성 시각을 읽는다. |
| [Merge requests API · List project merge requests](https://docs.gitlab.com/api/merge_requests/#list-project-merge-requests) | `GET /projects/:id/merge_requests`, `state=opened`, `scope=all`. `iid,title,draft,created_at,source_branch,sha`를 읽는다. `sha`는 변경분의 최신 커밋이다. |
| [Pipelines API · List project pipelines](https://docs.gitlab.com/api/pipelines/#list-project-pipelines), [Retrieve a single pipeline](https://docs.gitlab.com/api/pipelines/#retrieve-a-single-pipeline) | `GET /projects/:id/pipelines`는 기본 `id desc`, 하위 실행 기본 제외, `page/per_page` 지원. 목록 예에는 `id,status,source,ref,sha,created_at`이 있다. `success,failed,canceled,skipped,running,manual` 등 상태 값이 명시돼 있다. 상세 예에는 `tag`와 `started_at`도 있다. |
| [REST API · Offset-based pagination](https://docs.gitlab.com/api/rest/#offset-based-pagination), [Other pagination headers](https://docs.gitlab.com/api/rest/#other-pagination-headers), [User and IP rate limits · Additional headers for throttled requests](https://docs.gitlab.com/administration/settings/user_and_ip_rate_limits/#additional-headers-for-throttled-requests) | 쪽 번호는 1부터, `per_page` 최대 100. 다음 쪽은 `Link`와 `x-next-page`로 표시할 수 있고 일부 헤더는 생략된다. 제한 시 HTTP 429와 대기 초 `Retry-After`가 쓰인다. |
| [Users API · Retrieve the current user](https://docs.gitlab.com/api/users/#retrieve-the-current-user), [REST API troubleshooting · Status codes](https://docs.gitlab.com/api/rest/troubleshooting/#status-codes) | `GET /user`의 `username`은 진단용이다. 프로젝트 조회의 404에는 경로와 접근 권한 확인을 안내한다. |
| [Project access tokens · Create a project access token](https://docs.gitlab.com/user/project/settings/project_access_tokens/#create-a-project-access-token), [Group access tokens · Create a group access token](https://docs.gitlab.com/user/group/settings/group_access_tokens/#create-a-group-access-token), [Access token scopes · read_api](https://docs.gitlab.com/security/tokens/access_token_scopes/), [Pipeline settings · Change which users can view your pipelines](https://docs.gitlab.com/ci/pipelines/settings/#change-which-users-can-view-your-pipelines) | 직접 설치의 프로젝트·그룹 토큰, 발급자 역할, 읽기 범위와 비공개 파이프라인 가시성을 안내한다. GitLab.com 프로젝트 토큰은 Premium/Ultimate 구독이 필요하다. |

[추론·가정] 설계 9절대로 FakeGitLab의 동작은 가정이다. (가) MR 전용 ref의 세 끝말 `head/merge/train`과 설치 버전별 실제 형태, (나) 목록의 선택 필드 유무·null, 태그 정보의 위치, (다) 대상 서버가 내는 마지막 쪽·429 헤더와 조직별 권한·404·프로젝트 토큰의 `/user` 결과는 실측 전 확정하지 않는다. 가짜 서버는 각각 존재·부재·거부 응답을 돌려준다. 분당 120회는 클라이언트의 자체 제한이다. `source`와 중립 상태 번역은 설계 8.4의 정책이다. 실측과 다르면 해당 자료를 익명화해 가짜 시험부터 수정하고 최종 해시에서 다시 대조한다.

## 2단계에서 이어받는 판정

| 이전 검토 항목 | 3단계 처리와 이유 |
|---|---|
| 최종 재검토의 상대 HOME·옛 허브 판독기 | 작업 1은 실행 폴더가 달라도 같은 연결을 선택하게 한다. 작업 7은 직접 호출·운영 경로 모두 설정을 먼저 판정한다. 작업 11은 직접 읽는 기존 파일 API에서도 새 초기화 결과를 왕복한다. |
| 프로필 읽기·선택(이전 작업 1~5) | 파일 읽기 실패 시 기본 연결로 돌아가지 않는 규칙, 이름 있는 프로필의 양쪽 종류 불일치, 오류 가림의 단방향 의존을 작업 1·6·11에서 시험한다. 기존 FIFO(이름 있는 파이프)·권한 시험 방식, import 정렬, 자료형 주석, 중복 문자열, 진단 문구에 위치 추가는 읽기 연결과 독립이어서 보류한다. |
| 명령·기록(이전 작업 6~11) | 최종 수정의 판정 전 입력 비노출과 수동 등록 안내를 유지한다. GitLab 오류에는 작업 2·6의 실제 HTTP 요청 관찰을 쓴다. 결정 본문·일지의 경계선, 내부 함수 정리, 단언 재배치·시험 분할은 기존 기록 흐름의 후속으로 둔다. |
| 허브(이전 작업 12~14, 최종 I1·I2·I5·I6·I11·M1·N1·N2) | 작업 7·8·10에서 죽은 옛 판독 경로, 하위 그룹 비교, 과거 역할과 현재 어댑터 불일치를 처리한다. 기본 workspace 우선·빈 주소 비교 생략·기본 사건 필드·경로별 실패 격리를 보존한다. 잠금 안 재판정, 기존 주입 함수와 이중 캐시는 이전 호출자 호환을 위해 둔다. DB와 등록 JSON 사이의 부분 실패에 대한 복구 설계는 별도 저장 형식 작업이다. 이력 없는 동명 이동은 이전 단계처럼 구별할 수 없다. |
| 훅·문서(이전 작업 15~21) | 작업 12는 선택 자격과 갱신만 변경하고 요약 길이·찾기 안내·Stop 정책은 기존 시험으로 보호한다. 작업 13은 설치 경로 단언을 추가한다. 추가 MCP 이름의 앞뒤 공백은 병합본이 처리한다. 같은 패턴 중복, 검색 출력 내부 정리, 판정과 무관한 시험 분할, 명령 설명 반복, 동결 시험 구조 정리는 보류한다. 작업 14는 기존 수동 등록 안내를 링크한다. |

### Task 1: 상대 HOME에서 프로필 판정이 갈리는 경로를 막는다

**Files:**

- Modify: `L/profiles.py`, `L/settings.py`, `tests/test_profiles.py`, `tests/test_profile_match.py`
- Test: `tests/test_profiles.py`, `tests/test_profile_match.py`

**Interfaces:**

- Consumes: profiles_path(env), settings._path(value, env), select_profile(repo, file, env)
- Produces: 기존 반환형 유지. HOME을 실제로 써야 할 때만 절대 경로 검증.

- [ ] **Step 1. `test_relative_home_fails_in_two_workdirs`의 실패 단언을 작성한다.**

```python
with self.assertRaisesRegex(ValueError, 'HOME'): profiles_path({'HOME': 'relative'})
with self.assertRaisesRegex(ValueError, 'HOME'): select_profile(repo, tilde_rule, bad_env)
self.assertEqual(profiles_path(explicit_env), explicit_path)
```

- [ ] **Step 2. `ut tests.test_profiles tests.test_profile_match`를 실행해 실패를 확인한다.** 실행 폴더 두 곳에서 같은 상대 HOME으로 후보 경로나 ~/ 선택자가 달라진다.

- [ ] **Step 3. 상대 HOME에서 프로필 판정이 갈리는 경로를 막는다.**

profiles_path의 HOME 분기와 settings._path의 ~ 확장 직전에 검사한다. 우선순위가 높은 절대 프로필 파일·XDG 경로는 그대로 선택하고 실제로 ~를 펼칠 때만 HOME 오류를 낸다. 두 폴더 모두 같은 오류, 새 폴더·상태 파일 0건, HOME 미지정의 기존 결과를 단언한다.

주입 환경에 없는 사용자 홈을 조회하지 않는다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/profiles.py \
    plugins/forge-ledger/ledger/settings.py \
    tests/test_profiles.py \
    tests/test_profile_match.py
git commit -m "fix(profile): 상대 홈에 의존하는 설정 거부"
bash scripts/ci-local.sh lint
```

### Task 2: 프로젝트 조회와 인증 요청의 경계를 만든다

**Files:**

- Create: `L/gitlab.py`, `tests/gitlab_fake.py`, `tests/test_gitlab.py`
- Test: `tests/test_gitlab.py`

**Interfaces:**

- Consumes: RepoInfo(full_name, default_branch, html_url), RateLimiter.acquire(), AuthError·ServiceError·UnavailableError
- Produces: GitLabSettings(base_url: str, token: str), GitLabClient(settings, *, limiter=None, sleep=time.sleep, notify=None), calls: int, get_repo(owner: str, name: str) -> RepoInfo, whoami() -> str. 내부 _get(path: str, query: Optional[dict[str,str]]=None) -> tuple[Any,Optional[str]]의 둘째 값은 X-Next-Page.

- [ ] **Step 1. `test_project_get_stays_on_configured_server`의 실패 단언을 작성한다.**

```python
self.assertEqual(client.get_repo('A/B', 'C').full_name, 'A/B/C')
self.assertEqual(fake.paths, ['/install/api/v4/projects/A%2FB%2FC'])
self.assertTrue(fake.auth_matches)
with self.assertRaises(ServiceError): client.whoami()
self.assertEqual(other.paths, [])
```

- [ ] **Step 2. `ut tests.test_gitlab`를 실행해 실패를 확인한다.** 클라이언트가 없어 가져오기가 실패한다. 마지막 두 단언은 /user에 다른 가짜 서버를 가리키는 302를 준 회차다.

- [ ] **Step 3. 프로젝트 조회와 인증 요청의 경계를 만든다.**

tests/gitlab_fake.py의 FakeGitLab은 기존 FakeGiteaServer처럼 루프백 임의 포트, base_url·close(), 의도한 요청만 받는 경로별 응답·상태 큐, 원시 경로 paths·기대 헤더 일치 여부를 제공한다. 요청은 GET만, 토큰은 헤더에만 둔다. 고정된 기본 주소와 /api/v4 접두에 quote(owner+'/'+name,safe='')를 한 번 적용한다.

/user는 username을 읽고 운영 sync에서는 부르지 않는다. 설정 객체의 token은 repr=False. Gitea 전송 정책과 같은 30초 제한, 매 시도 limiter.acquire와 calls 증가, 루프백 주소의 프록시 우회, 모든 리다이렉트 거부, 인증서 검증 유지. 401·403은 AuthError, 404는 접근과 경로를 함께 안내하는 ServiceError, 429는 최대 3회(대기 기본 60초, 0~65초), 5xx·연결 오류는 1·2·4초 후 UnavailableError. 원시 응답·주소·잘못된 헤더의 토큰은 예외에 넣지 않는다. 잘못된 URL·JSON·헤더, 429/5xx 회복·소진, 404, 프록시 설정에서도 loopback 성공, calls와 sleep 횟수를 독립 시험한다.

임의 sleep 주입으로 실제 대기를 없앤다. GitLabSettings.from_env(env: Mapping[str,str]) -> GitLabSettings의 필수 값 누락 진단은 '설정 없음: <환경 변수>'이고, 허브의 누락 처리는 작업 6에서 이 생성 전 건너뛴다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/gitlab.py \
    tests/gitlab_fake.py \
    tests/test_gitlab.py
git commit -m "feat(gitlab): 읽기 전송과 프로젝트 조회 추가"
bash scripts/ci-local.sh lint
```

### Task 3: 여러 쪽의 열린 이슈와 MR을 중립 자료로 읽는다

**Files:**

- Modify: `L/gitlab.py`, `tests/gitlab_fake.py`, `tests/test_gitlab.py`
- Test: `tests/test_gitlab.py`

**Interfaces:**

- Consumes: 작업 2의 _get, to_utc_iso, IssueInfo·PullInfo
- Produces: list_open_issues(owner: str,name: str) -> list[IssueInfo], list_open_pulls(owner: str,name: str) -> list[PullInfo], _open_mrs(owner: str,name: str) -> list[dict[str,Any]], _pages(path: str,query: dict[str,str],limit: Optional[int]=None) -> list[dict[str,Any]]

- [ ] **Step 1. `test_open_lists_use_local_page_numbers`의 실패 단언을 작성한다.**

```python
self.assertEqual([row.number for row in issues], list(range(1, 121)))
self.assertEqual((issues[0].labels, pulls[-1].draft), (('버그',), True))
self.assertEqual(fake.issue_pages, [1, 2, 3])
self.assertEqual(other.paths, [])
```

- [ ] **Step 2. `ut tests.test_gitlab`를 실행해 실패를 확인한다.** 목록 메서드가 없다.

- [ ] **Step 3. 여러 쪽의 열린 이슈와 MR을 중립 자료로 읽는다.**

두 목록은 state=opened·scope=all, per_page=50. limit이 있으면 첫 쪽에서 정한 per_page=min(50,limit)를 마지막 쪽까지 유지해 offset(시작 위치)이 변하지 않게 하고, limit에서 결과를 자른다. id와 iid가 다른 자료, 한국어 제목·초안·UTC 시각을 두 쪽 이상에 둔다. _open_mrs는 같은 GET의 원시 행이며 어댑터 안에서만 소비한다. 다음 번호가 있으면 길이가 짧아도 그 번호로 같은 경로에 요청한다.

빈 헤더면 종료, 헤더 부재는 받은 길이 < 요청 크기면 종료, 꽉 차면 다음 정수 쪽(정확히 50개면 빈 마지막 쪽까지). 숫자가 아니거나 뒤로 가거나 같은 다음 번호는 ServiceError. 외부 Link URL을 열지 않는다. limit 도달 즉시 멈춘다. 이슈·MR 이름별 시험, 빈 배열과 잘못된 본문·자료형(숫자에 bool, labels에 객체, draft에 문자열)을 분리한다.

한 쪽 실패를 정상 빈 목록으로 바꾸지 않는다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/gitlab.py \
    tests/gitlab_fake.py \
    tests/test_gitlab.py
git commit -m "feat(gitlab): 열린 이슈와 병합 요청 목록 조회"
bash scripts/ci-local.sh lint
```

### Task 4: 파이프라인 한 건을 RunInfo로 번역한다

**Files:**

- Create: `L/gitlab_runs.py`, `tests/test_gitlab_runs.py`
- Test: `tests/test_gitlab_runs.py`

**Interfaces:**

- Consumes: RunInfo(run_id,run_number,event,status,conclusion,workflow,ref,head_sha,pull_numbers,started_at), to_utc_iso, count_ci_failures
- Produces: translate_run(row: dict[str,Any], heads: Mapping[tuple[str,str],tuple[int,...]]) -> RunInfo. heads는 (source_branch, sha) → 열린 iid들.

- [ ] **Step 1. `test_run_translation_table`의 실패 단언을 작성한다.**

```python
self.assertEqual((failed.run_id, failed.run_number, failed.event, failed.workflow), (8, 8, 'push', ''))
self.assertEqual((failed.ref, failed.head_sha, failed.pull_numbers), ('refs/heads/topic', 'b', (3, 5)))
self.assertEqual((unknown.status, unknown.conclusion), ('future_state', ''))
self.assertEqual(count_ci_failures(translated, {3, 5}, 'main'), 2)
```

- [ ] **Step 2. `ut tests.test_gitlab_runs`를 실행해 실패를 확인한다.** 변환 함수가 없다. 마지막 자료는 MR 3의 최근 완료 성공, MR 5의 실패, main push 실패를 담는다.

- [ ] **Step 3. 파이프라인 한 건을 RunInfo로 번역한다.**

표 기반 subTest로 success→completed/success, failed→completed/failure, canceled→completed/cancelled, skipped→completed/skipped, 나머지(running·manual·미지의 값)→원래 status/빈 결과. id를 두 번호에 복사, source는 그대로, workflow는 빈 문자열, sha 보존. started_at 또는 created_at을 UTC로 변환한다. MR ref는 refs/merge-requests/<양의 iid>/(head|merge|train) 전체 일치일 때 그대로 두고 그 번호 하나를 낸다. 태그는 refs/tags/와 빈 번호, 일반 브랜치는 refs/heads/와 브랜치·비어 있지 않은 SHA가 모두 같은 열린 MR 번호만 낸다.

이미 완전한 heads/tags 참조는 접두를 중복하지 않는다. 잘못된 MR 전용 ref는 원문·빈 번호를 보존한다. 동일 이름·다른 SHA, 닫힌 MR, 기본명과 같은 태그, schedule·web, 더 최신 진행 중 실행, 이름이 다른 파이프라인의 같은 workflow를 count_ci_failures에 넣어 대상별 최신 완료만 반영됨을 고정한다.

미지의 값과 이름만 같은 브랜치/태그는 새로운 완료 상태나 실패 수로 추정하지 않는다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/gitlab_runs.py \
    tests/test_gitlab_runs.py
git commit -m "feat(gitlab): 파이프라인 상태와 병합 대상 번역"
bash scripts/ci-local.sh lint
```

### Task 5: 실행 목록을 연결하고 두 저장소 어댑터 계약을 통과시킨다

**Files:**

- Create: `tests/contract/test_gitlab_contract.py`
- Modify: `L/gitlab.py`, `tests/gitlab_fake.py`, `tests/test_gitlab.py`
- Test: `tests/test_gitlab.py`, `tests/test_gitlab_runs.py`, `tests/contract/test_gitlab_contract.py`, `tests/contract/test_gitea_contract.py`

**Interfaces:**

- Consumes: 작업 3의 _pages·_open_mrs, 작업 4의 translate_run, tests/contract/forge_contract.py의 ForgeContract 및 ForgeEnv
- Produces: GitLabClient.list_runs(owner: str,name: str,limit: int=50) -> list[RunInfo]. GitLabTests(ForgeContract, unittest.TestCase)와 GitLabEnv가 동일한 7개 공용 사례를 제공.

- [ ] **Step 1. `test_run_window_with_current_open_heads`의 실패 단언을 작성한다.**

```python
self.assertEqual([r.run_id for r in runs], [9, 8])
self.assertEqual((runs[0].ref, runs[0].pull_numbers), ('refs/tags/main', ()))
self.assertEqual(runs[1].pull_numbers, (7,))
self.assertEqual(client.list_runs('o','n',0), [])
```

- [ ] **Step 2. `ut tests.test_gitlab tests.test_gitlab_runs tests.contract.test_gitlab_contract tests.contract.test_gitea_contract`를 실행해 실패를 확인한다.** 공용 계약의 list_runs 호출과 창 크기 시험이 실패한다.

- [ ] **Step 3. 실행 목록을 연결하고 두 저장소 어댑터 계약을 통과시킨다.**

프로젝트별 pipelines에 order_by=id, sort=desc, limit만큼만 페이지를 읽는다. 양수가 아니면 호출 0건. 목록의 started_at이 없으면 생성 시각을 쓴다. tag 정보 없이 평범한 push ref이면 해당 id의 상세 GET 한 번으로 tag를 확인한다(상세에 시각이 있으면 사용). 상세에도 tag가 없으면 설계 8.4의 브랜치 대체 규칙을 쓴다.

나머지는 목록만 사용한다. 상세 조회 자체의 권한/전송 실패는 실행 종류 실패로 알린다. 연결 후보인 일반 브랜치가 있으면 그 호출 안에서 열린 MR을 한 번 더 읽어 브랜치·SHA→정렬된 iid 튜플을 만든다.

호출 간 공유 캐시 없음. MR 보조 조회 실패는 실행 종류의 실패로 올려 기존 CI 행을 보존한다. 태그·MR 전용 ref만 있는 창은 보조 조회 없이 번역해 MR 목록 권한과 독립적으로 처리한다. 다음 주기에 자료를 다시 읽는다.

HTTP 시험은 창 크기 0·2·50 초과, 연속 호출 사이 MR 닫힘·head 변경, 현재 프로젝트별 분리, 상세·MR 보조 요청 수까지 센다. GitLabEnv의 issues(count), statuses(*values), draft_pull(), failed_run()은 기존 ForgeContract를 그대로 상속해 HTTP 접점에서 120건·401·429·5xx·302·초안·실패 집계를 실행한다. 기존 Gitea 계약도 함께 실행한다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/gitlab.py \
    tests/gitlab_fake.py \
    tests/test_gitlab.py \
    tests/contract/test_gitlab_contract.py
git commit -m "feat(gitlab): 실행 조회와 공용 어댑터 계약 연결"
bash scripts/ci-local.sh lint
```

### Task 6: 선택한 GitLab 연결을 만들고 오류를 가린다

**Files:**

- Modify: `L/factory.py`, `L/errors.py`, `tests/test_factory.py`, `tests/test_errors.py`
- Test: `tests/test_factory.py`, `tests/test_errors.py`

**Interfaces:**

- Consumes: Connection.kind/url/token_env, connection_env, bucket_name, make_shared_limiter, 작업 2~5 GitLabClient
- Produces: forge_credentials(kind: str,env: Mapping[str,str]) -> tuple[str,str] (주소, 토큰). make_forge(kind: Union[str,RepoSettings],env) -> tuple[Optional[ForgeAdapter],str] 기존 서명.

- [ ] **Step 1. `test_gitlab_named_credentials_and_redaction`의 실패 단언을 작성한다.**

```python
self.assertEqual(make_forge(missing_named, env), (None, named_url))
self.assertEqual(adapter.get_repo('o','n').full_name, 'o/n')
self.assertEqual((selected.auth_matches, default.paths), (True, []))
for value in sensitive_markers: self.assertNotIn(value, redacted)
```

- [ ] **Step 2. `ut tests.test_factory tests.test_errors`를 실행해 실패를 확인한다.** 종류 gitlab이 거부되고 표준 GitLab 주소·토큰이 가림 목록에 없다.

- [ ] **Step 3. 선택한 GitLab 연결을 만들고 오류를 가린다.**

connection_env의 종류→환경 접두에 GitLab을 더한다. 이름 있는 token_env가 비었으면 표준 토큰으로 되돌리지 않는다. 주소만 있고 token_env가 없으면 기존 프로필 판독 오류 1. 종류별로 공백을 제거한 같은 주소·자격을 팩터리, 제한기(120), 작업 10의 캐시에 쓴다.

둘 중 하나가 비면 (None,url), 모르는 종류는 기존 오류. 표준 GitLab 주소·토큰도 redact_connection_error 대상에 넣고 이름 있는 토큰, 포트 유무·대소문자·끝 슬래시를 시험한다. 시험 서버 둘로 실제 헤더의 선택과 오발송 0건을 확인한다. errors→profiles의 기존 단방향 의존을 유지한다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/factory.py \
    plugins/forge-ledger/ledger/errors.py \
    tests/test_factory.py \
    tests/test_errors.py
git commit -m "feat(factory): 프로필별 GitLab 읽기 연결 생성"
bash scripts/ci-local.sh lint
```

### Task 7: 설정을 먼저 읽고 GitLab 원격을 해석한다

**Files:**

- Modify: `L/hubsync.py`, `L/hubcli.py`, `tests/test_hubsync.py`
- Test: `tests/test_hubsync.py`, `tests/test_hubcli.py`

**Interfaces:**

- Consumes: 작업 6의 forge_credentials·connection_env, resolve_settings, selected_remote, RepoRef
- Produces: parse_remote(url: str, *, forge: str='gitea', base_url: str='') -> tuple[str,str], repo_ref(settings: RepoSettings,remote: str,*,env: Mapping[str,str]) -> RepoRef, resolve_repo(path,git_remote=_git_remote_url,*,env=None) -> RepoRef.

- [ ] **Step 1. `test_gitlab_remote_and_settings_first`의 실패 단언을 작성한다.**

```python
self.assertEqual(parse_remote(remote, forge='gitlab', base_url=installed), ('Group/Sub/Deep','Repo'))
self.assertEqual((ref.owner, ref.name, ref.forge, ref.tracker_keys), ('Group/Sub/Deep','Repo','gitlab',('APP',)))
with self.assertRaises(RepoResolveError): parse_remote(remote)
```

- [ ] **Step 2. `ut tests.test_hubsync tests.test_hubcli`를 실행해 실패를 확인한다.** Gitea의 두 조각 제한과 resolve_repo의 옛 load_config 때문에 다단계 GitLab 원격이 실패한다.

- [ ] **Step 3. 설정을 먼저 읽고 GitLab 원격을 해석한다.**

기존 Gitea 기본 인자·문구·두 조각 규칙을 보존한다. GitLab은 HTTPS·SSH(포트 포함)·scp에서 마지막 경로가 name, 앞 한 조각 이상 전체가 owner다. 대소문자 보존, 끝 /와 .git 처리, 빈 조각·상대 이동 조각 거부. HTTP(S)에서는 선택한 연결의 설치 경로를 호스트가 같은 경우 경로 조각 단위로 한 번만 제거한다.

SSH·scp에서는 제거하지 않는다. /lab와 /lab-other의 경계, 설치 접두 제거 뒤 그룹 없음, 사용자 정보가 든 잘못된 원격의 오류 원문 비노출을 시험한다. 규칙 선택용 normalize_remote의 소문자 결과를 API 경로로 쓰지 않는다.

resolve_repo의 주입 git_remote와 기존 호출을 유지하고 env 생략 시 os.environ 사용. 설정 판독→선택 원격→repo_ref 순으로 통합해 _ledger_config와 해당 load_config 의존을 제거한다. public resolve_repo에도 기본 손상 파일의 기존 RepoResolveError 문구를 보존한다. hub_settings의 설정 판독/오류 변환을 지원 판정과 분리해 양쪽이 공유한다.

운영 _run_sync·sync_paths의 repo_ref 호출에도 env를 전달한다. GitLab 허브 가드는 작업 10까지 유지한다. git 원격 선택은 forge-ledger.remote → origin이며 지정한 원격 누락은 오류다.

시험 자료의 SSH와 scp는 예약 호스트에 git 사용자와 포트를 합성한 문자열로 만들고 원격 조회에 네트워크를 사용하지 않는다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubsync.py \
    plugins/forge-ledger/ledger/hubcli.py \
    tests/test_hubsync.py
git commit -m "feat(hub): 설정에 따라 하위 그룹 원격 해석"
bash scripts/ci-local.sh lint
```

### Task 8: 동명 저장소의 재등록과 이동에서 연결을 보존한다

**Files:**

- Modify: `L/hubsync.py`, `tests/test_hubsync.py`
- Test: `tests/test_hubsync.py`

**Interfaces:**

- Consumes: 작업 7의 parse_remote 및 repo_ref, HubStore.last_source·find_repo_by_path, url_digest, RepoSettings
- Produces: registration_ref·register_repo·_record_missing_path 기존 서명. 동명 충돌·역할 복원 결과는 RepoRef 또는 RepoResolveError.

- [ ] **Step 1. `test_gitlab_subgroup_relocation_preserves_source`의 실패 단언을 작성한다.**

```python
self.assertEqual(moved_id, original_id)
with self.assertRaisesRegex(RepoResolveError, '충돌'): register_other()
self.assertEqual(after_conflict, before_conflict)
self.assertEqual((missing.source, missing.error_kind), ('gitlab','path_missing'))
```

- [ ] **Step 2. `ut tests.test_hubsync`를 실행해 실패를 확인한다.** 다른 복제본에 parse_remote(remote) 기본값과 Gitea 표준 주소가 적용된다.

- [ ] **Step 3. 동명 저장소의 재등록과 이동에서 연결을 보존한다.**

registration_ref의 다른 등록 경로도 그 경로의 설정 또는 저장된 역할을 이용해 해석한다. 알려진 행을 먼저 좁히고 경로 충돌·다른 연결의 동명은 기존 정책대로 거부한다. 살아 있는 복제본, 사라진 뒤 같은 연결 이동, 다른 설치 경로/서버 이동, 이력 없음, 빈 현재 주소(N2)를 별도 시험한다.

_check_previous_sources는 ref의 실제 forge 종류에 맞는 주소와 과거 요약값을 비교하고, _record_missing_path는 마지막 소스 우선, 이력 없고 표준 연결로 판별될 때만 해당 종류의 기본 주소를 쓴다. 재등록에서 명시적 근거 없는 행의 역할 복원은 유지한다. 복원 뒤 판정한 설정과 역할이 다르면 잘못된 클라이언트를 만들지 않도록 작업 10에 전달한다.

복제 경로 하나의 읽기 실패가 무관한 다음 경로를 막지 않는 시험과 DB·등록 목록 변경 0건을 포함한다. 기존 스키마를 사용한다. 다른 경로의 역할 식별에는 작업 7에서 분리한 지원 판정 전 설정 읽기를 사용한다.

역할을 알아내는 동안 2단계 GitLab 미지원 가드를 호출하지 않는다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubsync.py \
    tests/test_hubsync.py
git commit -m "fix(hub): GitLab 복제본의 등록 신원 보존"
bash scripts/ci-local.sh lint
```

### Task 9: 허브와 화면에 GitLab 집계 이름을 표시한다

**Files:**

- Modify: `L/hubview.py`, `P/dashboard/app.js`, `tests/test_hubview.py`, `tests/test_dashboard.py`
- Test: `tests/test_hubview.py`, `tests/test_dashboard.py`

**Interfaces:**

- Consumes: repo_summary.sources·review_prs·open_issues·ci_failures, _sources_of, 기존 dashboard API와 render_session
- Produces: render_text·render_session·commonTiles가 저장소별 명칭 출력. JSON 키와 수치는 기존 계약 유지.

- [ ] **Step 1. `test_gitlab_summary_health_and_labels`의 실패 단언을 작성한다.**

```python
self.assertEqual(set(summary_row['sources']), {'gitlab','plane'})
self.assertEqual((summary_row['open_issues'], summary_row['review_prs']['count']), (3, 1))
self.assertIn('리뷰 대기 MR: 1', text)
self.assertIn('GitLab: 정상', session)
self.assertEqual({r['source'] for r in health_rows}, {'gitlab','plane'})
```

- [ ] **Step 2. `ut tests.test_hubview tests.test_dashboard`를 실행해 실패를 확인한다.** GitLab 소스로 텍스트를 그리면 이름 표에 없어 실패한다.

- [ ] **Step 3. 허브와 화면에 GitLab 집계 이름을 표시한다.**

GitLab·Gitea 두 행을 만든다. 열린 MR 2개 중 초안 1개를 제외한 review_prs.count=1, DB의 열린 pull=2를 구분한다. GitLab은 ‘열린 결함 (GitLab)’, ‘리뷰 대기 MR’, Gitea는 기존 문구. app.js의 SOURCE_NAMES·commonTiles·수집 상태/경고에 같은 규칙을 적용한다.

Python 경로는 render_text·render_session, HTTP의 /api/v1/summary·/api/v1/health·두 조각 중 owner를 인코딩한 저장소 상세 경로의 실제 응답을 검증한다. 제공되는 app.js의 분기와 레이블을 시험하고 작업 15에서 렌더링한 카드도 확인한다. 새 JSON 필드나 DB 변경이 필요하지 않다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubview.py \
    plugins/forge-ledger/dashboard/app.js \
    tests/test_hubview.py \
    tests/test_dashboard.py
git commit -m "feat(view): 저장소별 GitLab과 MR 이름 표시"
bash scripts/ci-local.sh lint
```

### Task 10: 기본·이름 있는 허브에서 GitLab 읽기를 켠다

**Files:**

- Modify: `L/hubcli.py`, `L/hubsync.py`, `L/settings.py`, `tests/test_repo_settings.py`, `tests/test_hubcli.py`
- Test: `tests/test_repo_settings.py`, `tests/test_hubcli.py`, `tests/test_hubsync.py`

**Interfaces:**

- Consumes: 작업 6의 forge_credentials와 make_forge, 작업 7·8의 RepoRef, 작업 9의 화면
- Produces: sync --repo, 전체 sync 및 dashboard 갱신의 adapters_for(settings); guard_command(settings,'hub','sync'), guard_repo_roles(ref).

- [ ] **Step 1. `test_gitlab_sync_isolated_profiles_and_partial`의 실패 단언을 작성한다.**

```python
self.assertEqual((rc, row['sources']['gitlab']['state']), (0, 'ok'))
self.assertEqual((first.auth_matches, second.auth_matches, decoy.paths), (True, True, []))
self.assertEqual(partial['sources']['gitlab']['state'], 'partial')
self.assertEqual((partial['open_issues'], partial['review_prs']['count']), (3, 1))
```

- [ ] **Step 2. `ut tests.test_repo_settings tests.test_hubcli tests.test_hubsync`를 실행해 실패를 확인한다.** 허브 가드가 5로 거부한다. 가드만 풀면 기본 팩터리와 캐시가 Gitea 값을 읽는다.

- [ ] **Step 3. 기본·이름 있는 허브에서 GitLab 읽기를 켠다.**

가드는 hub에서 Plane+GitLab 허용, Linear 미지원 5 유지, init은 작업 11까지 별도 거부한다. 2단계 허브 가드 시험에서 GitLab 기대만 새 성공으로 바꾼다. _sync.adapters_for에서 기본도 판정한 forge를 사용한다.

같은 실효 종류·주소·workspace·bucket_name(주소,실제 토큰) 조합으로만 재사용한다. 기본 Plane에는 hub_workspace를 그대로 전달하고 이름 있는 Plane의 workspace 선택·표준 일지 팩터리는 보존한다. 저장된 GitLab 역할만 있고 현재 기본 설정이 Gitea를 가리키면 과거 이름 있는 자격을 추측하지 말고 등록/요청 전 거부한다.

운영과 주입용 기존 sync_paths 호출을 함께 시험한다. 실제 가짜 서버로 (1) 기본 GitLab+Plane, (2) 다른 URL의 이름 있는 연결, (3) 같은 URL의 서로 다른 token_env 두 저장소를 한 전체 sync로 검증한다. 각 서버에서 허용된 프로젝트와 헤더를 짝지어 비교한다.

/user 요청 0건, 누락된 토큰은 skipped, 보조 MR 조회가 필요 없는 전용 ref 자료에서 4종 각각 실패 시 성공 3종 갱신·실패 종류 기존 행 보존, 전체 실패 때 종료 2를 확인한다. 전체 sync에서 이름 있는 경로 오류 격리, 기본 공통 설정 오류는 기존 종료 1(N1), 명시적 규칙만 맞는 메모리 경로 요청·상태 쓰기 0건, 정상 메모리 수동 항목은 .ledger/ 없이 등록까지 검사한다. 보호 시점은 명시 sync의 register_repo·save_registry 앞과 sync_paths의 adapters_for 앞 모두다.

이미 등록한 GitLab 행에서 설정이 사라졌을 때 Gitea 토큰·서버로 접근한 요청은 0건이어야 한다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubcli.py \
    plugins/forge-ledger/ledger/hubsync.py \
    plugins/forge-ledger/ledger/settings.py \
    tests/test_repo_settings.py \
    tests/test_hubcli.py
git commit -m "feat(hub): Plane과 GitLab 저장소 동기화 지원"
bash scripts/ci-local.sh lint
```

### Task 11: Plane 초기화에서 GitLab 저장소 종류를 기록한다

**Files:**

- Modify: `L/cli.py`, `L/flows.py`, `L/settings.py`, `tests/test_profile_cli.py`, `tests/test_flows.py`, `L/config.py`, `tests/test_config.py`
- Test: `tests/test_flows.py`, `tests/test_profile_cli.py`, `tests/test_baseline.py`, `tests/test_config.py`

**Interfaces:**

- Consumes: resolve_settings, guard_command, init_repo, LedgerConfig.forge 및 render_config의 기존 비기본 forge 행
- Produces: ledger init [--forge {gitea,gitlab}], flows.init_repo(repo,store,workspace,templates,today,*,forge: str='gitea') -> LedgerConfig.

- [ ] **Step 1. `test_init_forge_writes_only_one_extra_line`의 실패 단언을 작성한다.**

```python
self.assertEqual(rc, 0)
self.assertEqual(gitlab_yml.splitlines(True).count(b'forge: gitlab\n'), 1)
self.assertEqual(gitlab_yml.replace(b'forge: gitlab\n', b''), gitea_yml)
self.assertEqual((gitlab_requests, plane_request_shapes), ([], original_plane_request_shapes))
```

- [ ] **Step 2. `ut tests.test_flows tests.test_profile_cli tests.test_baseline tests.test_config`를 실행해 실패를 확인한다.** 파서가 --forge를 받아들이지 않고 이름 있는 GitLab 초기화는 미지원이다.

- [ ] **Step 3. Plane 초기화에서 GitLab 저장소 종류를 기록한다.**

인자 생략 시 판정한 forge(기본 gitea), 명시하면 그 값. 이름 있는 프로필 kind와 명시 인자 불일치는 연결 생성·쓰기 전 오류 1, agent-memory는 수동 항목 안내 1, Linear 미지원 가드는 보존한다. 원래 Plane 프로젝트·DECISION 생성, rollback, 템플릿·이력·출력, method_version=1을 유지하고 LedgerConfig 생성 시 forge만 넘긴다. 두 독립 임시 저장소에 같은 이름·자료를 써서 바이트·쓰기 순서를 비교한다.

지원된 조합에 한해 GitLab init 가드를 해제한다. test_gitlab_file_init_stops_before_project_creation의 과거 미지원 기대를 이름 있는 Plane+GitLab 성공으로 대체하고 별도 충돌·이미 초기화된 파일·잘못된 인자 시험에서 새 Plane 프로젝트·파일 쓰기 0을 확인한다. gitlab 자격 없이도 초기화할 수 있다.

저장한 YAML을 Repo.at(...).require_config()와 load_settings_config_text 양쪽으로 다시 읽어 같은 forge가 나와야 한다. config._load_config_text의 구형 경로도 Plane+GitLab을 허용하고 tests/test_config.py의 과거 GitLab 거부 한 줄을 명시적 수용 단언으로 옮긴다. Linear·모르는 종류 오류와 Plane 기본 파일 바이트는 그대로 시험한다.

이름 있는 tracker 불일치와 forge 불일치 각각에서 요청·파일 변경이 없음을 별도 사례로 검사한다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/cli.py \
    plugins/forge-ledger/ledger/flows.py \
    plugins/forge-ledger/ledger/settings.py \
    tests/test_profile_cli.py \
    tests/test_flows.py \
    plugins/forge-ledger/ledger/config.py \
    tests/test_config.py
git commit -m "feat(init): 저장소 초기화에 forge 선택 추가"
bash scripts/ci-local.sh lint
```

### Task 12: 선택적 사용자 설정과 SessionStart 자동 동기화를 연결한다

**Files:**

- Modify: `P/.claude-plugin/plugin.json`, `P/hooks/session_start.py`, `tests/test_layout.py`, `tests/test_hooks.py`
- Test: `tests/test_layout.py`, `tests/test_hooks.py`

**Interfaces:**

- Consumes: 작업 6의 connection_env·forge_credentials, 작업 10의 sync --repo, _last_sync_start·build_exports·child_env_with_options
- Produces: gitlab_url·gitlab_token → FORGE_LEDGER_GITLAB_URL·FORGE_LEDGER_GITLAB_TOKEN. 기존 maybe_refresh·build_exports 서명 유지.

- [ ] **Step 1. `test_gitlab_option_export_and_profile_refresh`의 실패 단언을 작성한다.**

```python
self.assertIs(uc['gitlab_token']['sensitive'], True)
self.assertFalse(any(uc[k].get('required', False) for k in optional_names))
self.assertEqual(child['FORGE_LEDGER_GITLAB_URL'], fake.base_url)
self.assertEqual((selected_started, missing_named_started, fresh_started), (True, False, False))
```

- [ ] **Step 2. `ut tests.test_layout tests.test_hooks`를 실행해 실패를 확인한다.** 새 설정 키가 없고 _refresh_prepared가 GitLab이면 중단한다.

- [ ] **Step 3. 선택적 사용자 설정과 SessionStart 자동 동기화를 연결한다.**

plane_url·plane_api_key·plane_mcp_url·gitea_url·gitea_token의 required 해제, GitLab 두 키는 선택, gitlab_token만 민감값으로 지정한다. 기존 기본값과 키는 보존한다. CLAUDE_PLUGIN_OPTION_GITLAB_URL과 CLAUDE_PLUGIN_OPTION_GITLAB_TOKEN을 대응표에 더하고 build_exports의 셸 인용·자식 환경 전달·stdout/stderr/argv 비노출을 단언한다.

_TOKEN_KEYS의 위치 인덱스 대신 선택한 tracker·forge 연결의 토큰으로 판단한다. Plane 토큰 없이도 선택 GitLab 토큰이면 시작, 이름 있는 토큰 누락에 Gitea·표준 GitLab 토큰만 있으면 시작 0건. 600초 경계·등록 전·auto_sync off·메모리 rule-only·프로필 오류·기본 Gitea 프로젝트 없음 유지. 실제 spawn은 시험 대역으로 수와 인자만 관찰한다. 환경 내보내기는 요약 off에도 수행하고 log sync는 원래 표준 Plane 목적지를 쓴다.

.mcp.json의 빈 plane_mcp_url 로드 여부는 작업 15의 C1로 넘긴다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/.claude-plugin/plugin.json \
    plugins/forge-ledger/hooks/session_start.py \
    tests/test_layout.py \
    tests/test_hooks.py
git commit -m "feat(hook): GitLab 사용자 설정과 자동 대조 연결"
bash scripts/ci-local.sh lint
```

### Task 13: MCP 서버 이름 기준의 비밀값 차단을 넓힌다

**Files:**

- Modify: `P/hooks/pre_tool_use.py`, `tests/test_hooks.py`, `tests/test_layout.py`
- Test: `tests/test_hooks.py`, `tests/test_layout.py`

**Interfaces:**

- Consumes: should_block(payload,extra_servers=()), _matches_extra_server, load_profiles, find_secrets, hooks.json의 mcp__.*
- Produces: 서버 이름 안의 plane·linear·gitea·gitlab + 기존 secret_check_mcp, 비밀값 입력 시 훅 종료 2.

- [ ] **Step 1. `test_mcp_defaults_match_server_only`의 실패 단언을 작성한다.**

```python
for server in ('myPlane','LINEAR-test','gItEa','team-GitLab'):
    self.assertIsNotNone(check('mcp__'+server+'__write', secret_input))
self.assertIsNone(check('mcp__other__gitlab_write', secret_input))
self.assertEqual((broken_defaults_rc, unrelated_rc), (2, 0))
```

- [ ] **Step 2. `ut tests.test_hooks tests.test_layout`를 실행해 실패를 확인한다.** 기본 Plane 번들 이름 외의 이름에 대해 민감 입력이 통과한다.

- [ ] **Step 3. MCP 서버 이름 기준의 비밀값 차단을 넓힌다.**

기존 mcp__ 다음 첫 __까지가 서버 이름이다. 기본 네 이름과 모든 프로필의 추가 부분 문자열을 대소문자 무시로 비교한다. __ 뒤 도구가 없는 불완전 이름은 기존 보수 판정을 유지한다.

profile 깨짐에도 기본 네 이름 검사, 추가 이름은 정상 설정에서만 검사. 깨끗한 내용·관계없는 서버는 통과, .ledger/ Write/Edit/MultiEdit은 프로필 판독 없이 계속 검사한다. check는 JSON payload로 should_block을 호출하는 시험 도우미다. 별도의 훅 프로세스에서 종료 2·종류만 담은 stderr와 값 비노출을 확인한다.

이미 넓어진 matcher의 설치 상대 경로가 실제 파일인지 layout 시험에 단언한다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/hooks/pre_tool_use.py \
    tests/test_hooks.py \
    tests/test_layout.py
git commit -m "feat(hook): 기본 MCP 서버의 비밀값 검사 확대"
bash scripts/ci-local.sh lint
```

### Task 14: 토큰 발급과 두 가지 연결 절차를 배포 문서에 싣는다

**Files:**

- Create: `P/docs/gitlab.md`
- Modify: `P/docs/profiles.md`, `../README.md`, `tests/test_skill.py`
- Test: `tests/test_skill.py`, `tests/contract/test_record_commands.py`

**Interfaces:**

- Consumes: 작업 6·10~13, 공식 문서 표, 설계 11.1. 기존 profiles.md의 첫 YAML 예시는 계약 시험 자료.
- Produces: 설치 루트 기준 docs/gitlab.md와 연결된 profiles.md. GitLab용 이름 있는 예시는 repo-ledger·Plane+GitLab.

- [ ] **Step 1. `test_gitlab_guide_profile_is_loadable`의 실패 단언을 작성한다.**

```python
self.assertEqual((p.storage,p.tracker_conn.kind,p.forge_conn.kind), ('repo-ledger','plane','gitlab'))
self.assertEqual(p.forge_conn.token_env, 'SAMPLE_GITLAB_READ')
self.assertIn('read_api', guide)
self.assertIn('ledger sync', guide)
```

- [ ] **Step 2. `ut tests.test_skill tests.contract.test_record_commands`를 실행해 실패를 확인한다.** 새 사용자 문서가 없다.

- [ ] **Step 3. 토큰 발급과 두 가지 연결 절차를 배포 문서에 싣는다.**

문서 예시를 실제 load_profiles로 읽고 임시 경로에서 profile show 결과를 검사한다. 직접 설치 Free는 프로젝트 Settings → Access tokens에서 Maintainer/Owner가 프로젝트 토큰 발급, 같은 그룹 여러 개면 Owner의 그룹 토큰, 역할 Reporter, read_api만, 정책상 365일 이내·만료 전 Rotate. GitLab.com Free는 필요한 경우 해당 비공개 프로젝트를 볼 수 있는 사용자의 개인 read_api 토큰을 사용하며 권한 범위 차이를 알린다. 생성 제한 시 관리자 문의. 기본 환경·userConfig·이름 있는 url+token_env의 설정 위치, 프로필 파일에는 변수 이름만 기록, 일반 터미널과 세션 환경 차이, init --forge gitlab의 Plane 쓰기와 기존 프로젝트에 수동 로컬 설정하는 방법, profile show → sync → status를 구분한다.

본문에는 프로젝트 경로 인코딩, 리뷰 수의 초안 제외, 최근 50건, 태그·MR 대체 규칙과 실제 서버 버전별 한계, GET /user 비필수, 기본 MCP 이름/추가 패턴과 손상된 프로필의 한계, 사용자 지정 토큰 접두는 기존 비밀값 패턴으로 검출되지 않을 수 있음을 적는다. profiles.md의 옛 GitLab 종료 5 설명을 수정하고 첫 YAML 예시·수동 repos 안내는 보존한다. 기존 버전 번호 변경과 배포는 이 계획 범위 밖이다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/docs/gitlab.md \
    plugins/forge-ledger/docs/profiles.md \
    ../README.md \
    tests/test_skill.py
git commit -m "docs(gitlab): 읽기 토큰과 프로필 연결 안내"
bash scripts/ci-local.sh lint
```

### Task 15: [메인 실행] 비공개 GitLab의 기본 연결과 실제 화면을 대조한다

**Files:** 저장소 변경 없음. 메인이 준비한 임시 클론, 저장소 밖의 절대 프로필 파일과 전용 상태 폴더를 사용한다.

**Interfaces:**

- Consumes: 작업 14까지 검토한 HEAD, 읽기 가능한 비공개 저장소 한 곳과 그 프로젝트의 화면, 기존 Plane 프로젝트의 읽기 연결. 저장소와 토큰은 아직 전달받지 않았다.
- Produces: 완료 조건 4의 대조 결과, 서버 종류·버전, G1~G3·V5~V7·C1별 관찰·제한과 검증한 해시.

- [ ] **Step 1. 시험 자료를 준비한다.** 사용자가 접근을 허용한 저장소·Reporter 역할·`read_api` 범위의 자격을 메인이 비공개로 받는다. 사용자가 가진 UI(웹 화면)에서 같은 권한으로 열린 이슈·열린 MR·초안·최근 파이프라인을 읽을 수 있어야 한다. 시험용 HEAD의 `plugins/forge-ledger/scripts/ledger.py` 절대 경로를 셸 변수 `runner`에 보관하고 아래 실행 형식을 쓴다. 셸 추적을 끈다. 표준 변수 이름은 `FORGE_LEDGER_GITLAB_URL`, `FORGE_LEDGER_GITLAB_TOKEN`, `FORGE_LEDGER_PLANE_URL`, `FORGE_LEDGER_PLANE_WORKSPACE`, `FORGE_LEDGER_PLANE_TOKEN`이다. 이미 승인된 시험 연결에서만 환경으로 주입한다. 비밀값을 인자·셸 이력·보고에 남기지 않는다.

```bash
umask 077
trial=$(mktemp -d)
export FORGE_LEDGER_PROFILES_FILE="$trial/profiles.yml"
export FORGE_LEDGER_STATE_DIR="$trial/state"
ledger() { python3 "$runner" "$@"; }
```

`$trial/repo`에 둘 클론은 메인이 승인된 시험 저장소의 기존 로컬 복제본에서 만든다. 로컬 복제로 생긴 origin 대신 권한을 받은 원래 원격을 로컬 git 설정에 지정한다(토큰 없는 원격). 기존 설정이 없는 시험 사본에 `method_version: 1`, `forge: gitlab`, `plane.workspace`와 기존 프로젝트의 `projects[].key/title/default`만 담은 임시 `.ledger/ledger.yml`을 작성한다. 기본 회차는 프로필 파일을 만들지 않는다. 실측에서는 Plane 프로젝트를 생성하는 `init`을 실행하지 않는다. 모든 명령에 같은 복제 경로를 사용한다.

- [ ] **Step 2. 기본 연결을 확인한다.** `ledger profile show --repo "$trial/repo"`에서 default·repo-ledger·plane·gitlab을 확인한다. `ledger sync --repo "$trial/repo"` 종료 0, gitlab·plane 각각 ok여야 한다. `ledger status --json`과 로컬 대시보드의 요약·상태·카드를 확인한다. 대시보드는 기본 루프백에서 실행하고 검증 후 프로세스를 종료한다. 기록에는 명령·종료·개수만 옮긴다. 실제 주소가 보이는 결과·접속 링크·화면 캡처를 첨부하지 않는다.
- [ ] **Step 3. 같은 시점의 자료를 대조한다.** 전후 UI의 최신 실행 번호·이슈/MR 변동 시각을 대조해 원천이 바뀌면 다시 수집한다. SQLite의 `HubStore.entities(repo_id,"issue"/"pull")` 열린 행을 UI의 모든 열린 이슈·MR 수와 비교한다. `status --json`의 open_issues는 전체 열린 이슈, review_prs.count는 초안을 제외한 열린 MR로 비교한다. 파이프라인은 최근 50건에서 열린 MR과 기본 브랜치 push별 최신 **완료** 결과를 화면으로 산출해 ci_failures와 비교한다. 저장소에 실제 실패가 있으면 MR 실패와 기본 브랜치 실패 각각의 기여를 확인한다. 실패·하위 그룹·태그·여러 쪽 표본이 없으면 ‘대상 자료 없음, 작업 3~5·7에서 가짜로 검증’으로 기록한다. 실제 실패 사례를 만들기 위한 push나 원격 변경은 하지 않는다.
- [ ] **Step 4. 서버별 확인표를 작성한다.** G1은 관찰한 status/source/ref 종류, G2는 프로젝트·이슈·MR·파이프라인 필드와 태그·head·시각의 존재 여부, G3는 페이지·속도 제한 헤더 존재 여부. 429를 유발하지 않는다. V5는 부여받은 역할에서 프로젝트 조회 성공 여부(최소 역할 실험과 구분), V6은 별도 `whoami()`의 성공/실패만, V7은 읽을 수 있는 파이프라인 가시성 설정·기본값 근거를 기록한다. 배포 종류와 버전은 시험 인스턴스의 도움말/관리자 표시로 확인한다. 보이지 않는 값은 ‘관찰 불가’로 남긴다. C1은 격리된 실제 Claude Code에 해당 HEAD 플러그인을 로드해 빈 `plane_mcp_url`에서 명령 목록·훅 실행·번들 MCP의 진단을 각각 확인한다. 다른 저장된 설정이 값을 채우지 않았음을 확인한다. 로드가 깨지면 빈 값과 현상을 기록하고 번들 제거/별도 등록에 따른 Plane 사용자 영향은 설계 10절대로 사용자 판단에 맡긴다. 회사 환경 G4~G6은 이 시험의 대상 밖이다.
- [ ] **Step 5. 공통 확인 G를 실행한다.** 개수 일치·불일치와 관찰 범위를 해시에 연결한다. 입력 미제공은 ‘미실행’으로 남긴다. 성공으로 집계하지 않는다. 작업 16에는 수치·조건과 시험 사본만 이어 주고, 실패/중단 시 이번 회차 전용 자격 환경을 해제하고 생성한 임시 자료를 정리한다.

### Task 16: [메인 실행] 이름 있는 연결의 결과와 토큰 목적지를 확인한다

**Files:** 저장소 변경 없음. 메인의 전용 프로필 파일과 새로운 임시 상태 폴더.

**Interfaces:**

- Consumes: 작업 15의 비공개 프로젝트·같은 시점의 기준 수치, 같은 읽기 범위의 자격, 작업 2·3·6·10의 별도 가짜 수신지 미호출 시험.
- Produces: 완료 조건 5의 프로필 선택·수치 동등성·목적지 확인 결과.

- [ ] **Step 1. 새 상태 폴더로 분리한다.** 작업 15의 시험 사본을 계속 쓰고 절대 `FORGE_LEDGER_PROFILES_FILE`에 이름 있는 `repo-ledger` 프로필을 작성한다. `tracker.kind=plane`, `forge.kind=gitlab`, `forge.url`에 승인받은 주소, `forge.token_env`에 `SAMPLE_GITLAB_READ`, `rules[].path`에 시험 저장소 절대 경로, `profile`에 같은 프로필 이름을 지정한다. 값은 메인 로컬에서만 넣는다. 표준 GitLab URL·토큰은 프로세스 환경에서 제거하고 기존 Plane 연결은 같은 권한을 유지한다. 새 상태 폴더는 비워 과거 캐시로 성공할 가능성을 없앤다.
- [ ] **Step 2. 전송 경계에서 목적지를 검사한다.** 메인의 임시 Python 실행기에서 `urllib.request.OpenerDirector.open`을 감싼 뒤 동일 프로세스에서 `ledger.cli.main`을 호출한다. `Request`에 대소문자 무시 `PRIVATE-TOKEN` 헤더가 있을 때만 검사한다. 설정한 기본 주소와 요청의 (scheme, hostname, 유효 port) 및 설치 경로+`/api/v4/` 경계를 비교하고 다른 목적지는 **전송 전에** 거부한다. 일치·불일치 요청 횟수만 저장한다. 헤더값·경로·주소는 기록하지 않는다. 정상 요청은 원래 opener로 보내고 시험 후 원복한다. 작업 2·3의 두 가짜 서버 시험이 목적지 차단기 없이 통과한 결과도 함께 남긴다.
- [ ] **Step 3. 새 상태에서 실측한다.** `ledger profile show --repo "$trial/repo"`에서 이름 있는 프로필·규칙 선택·GitLab을 확인한다. Step 2 실행기로 `sync --repo "$trial/repo"`, 이어 `status --json`을 실행한다. 일치 요청 > 0, 불일치 0, 종료 0, gitlab·plane 정상, 열린 이슈·전체 열린 MR·리뷰 대기 MR·CI 실패가 작업 15와 각각 일치해야 한다. 두 회차 사이 원천이 바뀌면 같은 구간에서 두 회차를 다시 측정한다. `SAMPLE_GITLAB_READ`를 제거한 별도 회차는 GitLab 요청 0·no_token인지 확인한다.
- [ ] **Step 4. 공통 확인 G를 실행한다.** 해시·기본/이름 있는 두 회차·자격 누락 회차의 결과를 기록한다. 개수나 목적지 불일치는 해당 구현 작업에서 재현하고 수정한 새 HEAD에서 메인 실측을 반복한다.
- [ ] **Step 5. 정리한다.** 대시보드와 시험 세션을 종료하고 전용 환경 변수를 해제한다. 이번에 만든 로컬 사본·프로필·상태 폴더·임시 실행기만 정리하고 임시 경로 부재를 확인한다. 실서버의 항목은 읽기만 수행한다.

### Task 17: [메인 실행] Plane+Gitea 실서버 회귀와 일곱 검사를 마친다

**Files:** 저장소 변경 없음. 메인이 2단계 기준과 구현 HEAD에 같은 읽기 자료를 제공한다.

**Interfaces:**

- Consumes: `3ce6a3e`와 최종 HEAD, 검증된 Plane·Gitea 시험 연결, 작업 15·16 결과.
- Produces: 완료 조건 6의 동결·미대응·실측 결과, 최종 해시의 일곱 검사 판정.

- [ ] **Step 1. 이전 버전과 같은 초기 상태를 만든다.** 두 커밋의 플러그인을 별도 로컬 사본에서 사용한다. 같은 Plane+Gitea 시험 저장소·권한·날짜 구간, 절대 임시 HOME 또는 프로필 파일과 비어 있는 독립 상태 폴더 둘을 준비한다. 기존 자격 이름은 `FORGE_LEDGER_GITEA_URL`, `FORGE_LEDGER_GITEA_TOKEN`, `FORGE_LEDGER_PLANE_URL`, `FORGE_LEDGER_PLANE_WORKSPACE`, `FORGE_LEDGER_PLANE_TOKEN`이다. 사용자의 일반 허브·일지 대기를 건드리지 않는다.
- [ ] **Step 2. 읽기 회귀를 비교한다.** 각각 같은 로컬 저장소에서 `next`, `log show --all --from <시작일> --to <끝일>`, `sync --repo <시험 경로>`, `status --json`을 실행한다. 종료 코드·표시 문구·소스 키·프로젝트/이슈/리뷰/실패 집계·권한 범위·호출 수를 비교한다. 원천 시각과 식별자는 로컬 비교에만 사용한다. `generated_at`, `last_ok_at`, `last_sync_at`, 실행 소요와 경과 시간만 같은 규칙으로 정규화한다. 전후 원천 버전이나 날짜 경계가 바뀐 회차는 제외하고 재실행한다. 쓰기 경로의 증거는 동결 기준값의 요청 본문·순서·파일 바이트 단언이다.
- [ ] **Step 3. 동결 증거를 확인한다.** `ut tests.test_baseline tests.test_unmatched_baseline tests.contract.test_gitea_contract tests.contract.test_gitlab_contract`가 `OK`여야 한다. 공통 확인 G의 전체 시험·세 diff와 커밋 뒤 lint, `python3 ci/scan_exposure.py --range 3ce6a3e..HEAD`의 `노출 없음`을 기록한다.
- [ ] **Step 4. 전체 CI를 실행한다.** `bash scripts/ci-local.sh all` → `lint test secrets sast deps matrix install` **7/7**, 종료 0. 실측·가짜 시험·CI 각각의 해시를 맞춘다. 실패하면 해당 작업에서 수정하고 새 HEAD에서 G·all과 영향을 받은 실측을 재실행한다. 최종 해시의 실측 증거가 빠지면 그 회차를 다시 실행한다.
- [ ] **Step 5. 완료 판정을 남긴다.** 독립 사본·임시 상태를 정리하고 1~6 각각에 해시·건수·판정·가짜로만 확인한 사례를 적는다. 자격이 없거나 메인 회차가 남아 있으면 구현 시험과 실서버 판정을 구분해 보고한다. 실서버 결과를 추정해 단계를 닫지 않는다.
