# forge-ledger 3단계 GitLab 읽기 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Plane을 쓰는 저장소에서 기본 또는 이름 있는 연결로 GitLab의 저장소·열린 이슈·열린 MR(병합 요청)·파이프라인(자동 빌드 실행)을 읽어 허브와 화면에 표시한다.

**Architecture:** 선택한 저장소 설정 하나에서 연결 주소·자격·원격 경로를 정한다. GitLab 어댑터가 HTTP(웹 요청 규약) 응답을 기존 `ForgeAdapter` 자료형으로 번역하고, 허브는 기존 SQLite(로컬 데이터베이스)와 CI(자동 빌드·시험) 집계를 사용한다. GitLab에서 읽은 자료와 인증은 로컬에 한정한다.

**Tech Stack:** Python 3.9 표준 라이브러리, urllib, unittest, SQLite, POSIX 파일 잠금, 기존 대시보드 JavaScript.

**Spec:** `forge-ledger/docs/superpowers/specs/2026-12-01-linear-gitlab-adapters-design.md` 3·3.1·5절, 6.1·6.2·6.5·6.9절, 7.1~7.3·7.5·7.6·7.8절, 8.4·8.5절, 9절 시험 환경·계약 시험·3단계, 10절 G1~G6·V5~V7·C1, 11.1·12절. 설계와 계획을 함께 읽는다. 기준 커밋은 2단계 병합본 `3ce6a3e`다.

## Global Constraints

- Python 3.9, 3.10~3.13. 외부 패키지 추가 없이 표준 라이브러리, 2칸 들여쓰기 부분 YAML(설정 파일 문법), POSIX `fcntl`을 쓴다. ruff 줄 길이 120, mypy 엄격 검사, 시험 커버리지 하한 81%.
- Plane+Gitea 기본·미대응의 출력·종료 코드·파일 바이트·Plane 요청과 호출 수를 지킨다(D43). 의도된 변화는 프로필 판정 경로(프로필 탐색·`~` 확장)를 거치는 명령에서 상대 `HOME`의 설정 오류 1(프로필 파일 없이도 요청·쓰기 전에 종료, 작업 1), 설치 userConfig의 일곱 연결 키 선택화(12), MCP 서버 이름 기준 비밀값 차단 확대(13)다. `method_version: 1`, 기존 이력·해시·일지·등록 목록·허브 스키마 2를 유지한다. 3.1절의 동결 데이터와 `tests/test_unmatched_baseline.py`의 단언을 수정하거나 재생성하지 않는다.
- GitLab은 GET(조회)만 사용한다. 허브 DB와 상태 폴더만 갱신한다. `init`의 기존 Plane 프로젝트 생성은 별도 명령이다. Linear는 4단계, `agent-memory` 규칙만 맞는 저장소는 수동 등록 안내, `init --profile`은 4단계다. 메모리 방식의 저장소 트리 변화는 0건이다.
- 프로젝트별 주소를 지정하면 `token_env`(비밀값을 읽을 환경 변수 이름)가 필요하다. 저장소 원격이나 서버가 돌려준 주소로 인증 요청을 만들지 않는다. 실제 주소·계정·토큰·회사 식별값·도구 이름을 코드·문서·시험·보고에 싣지 않는다. 예시는 예약 도메인과 실행 중 만든 시험용 값만 쓴다.
- 명령 입력·설정 오류 1, 일반 서비스 오류 2, 충돌 3, 노출 4, 미지원 5. 허브에서 한 종류 실패는 `partial`, 모두 실패한 소스가 있으면 `sync` 종료 2, 토큰이 없으면 기존 `skipped (no_token)`. 이름 있는 프로필의 오류를 기본 자격으로 재시도하지 않는다.
- 총 18개 작업이다. 실행 순서는 1~9 → 10a → 10b → 11~14 → 15~17이다. 앞의 15개 작업(1~14, 10a·10b 포함)은 herdr 서브 세션 하나씩, 각 커밋 검토 뒤 다음 작업으로 넘어간다. 서브 작업은 로컬 HTTP 가짜 서버만 사용한다. 실서버·자격 증명·push·원격 쓰기·PMT(작업 관리 도구) 쓰기는 금지한다. 15~17은 메인이 최종 구현 커밋에서 실행한다. 각 작업에 공통 확인 G를 적용한다.

## Review Focus

1. 두 프로필이 같은 서버에 다른 토큰으로 접근하거나 응답에 다른 호스트의 다음 쪽·이동 주소가 있을 때 선택한 연결에만 요청이 간다. 작업 2·3·6·10a·10b.
2. 하위 설치 경로와 같은 글자로 시작하는 그룹, 여러 하위 그룹, 옮긴 복제본, 과거 역할만 남은 DB 행이 다른 저장소와 합쳐지지 않는다. 주소 없는 비교 후보와 무관한 등록 경로를 구별한다. 작업 7·8·10a.
3. 태그와 기본 브랜치의 이름이 같거나 fork(별도 복제 프로젝트)의 브랜치 이름만 같을 때 실패를 잘못 세지 않는다. 최근 완료 실행과 열린 MR만 센다. 작업 4·5.
4. 파이프라인 접근 거부, 누락된 목록 헤더, MR 조회 실패, 알 수 없는 실행 상태에서도 독립적으로 읽은 이슈·MR·저장소 정보와 기존 성공 기록을 보존한다. 작업 3~5·10b.
5. 상대 HOME, 잘못된 프로필, 빈 플러그인 설정에서 명령과 훅의 선택이 갈리지 않고 기본 비밀값 검사가 작동한다. 작업 1·12·13·15.

---

## 파일 구조와 검증 방법

기준 폴더는 `forge-ledger/`다. `L/`는 `plugins/forge-ledger/ledger/`, `P/`는 `plugins/forge-ledger/`다. 아래는 파일별 작업 순서다. 생성·수정 작업은 해당 단계에서 대상 시험도 실행한다. ‘시험’은 그 파일을 실행만 하는 작업이다.

| 파일 | 작업 순서 |
|---|---|
| `L/profiles.py`, `tests/test_profiles.py`, `tests/test_profile_match.py` | 1 수정 |
| `L/settings.py` | 1 수정 → 8 수정 → 10a 수정 → 11 수정 |
| `tests/test_profile_cli.py` | 1 수정 → 11 수정 |
| `L/forge_http.py` | 2 생성 |
| `L/gitlab.py`, `tests/test_gitlab.py` | 2 생성 → 3 수정 → 5 수정 |
| `tests/gitlab_fake.py` | 2 생성 → 3 수정 → 5 수정 → 10a 수정 → 10b 수정 |
| `L/gitea.py` | 2 수정 |
| `tests/test_gitea.py` | 2 수정 |
| `tests/contract/test_gitea_contract.py` | 2 시험 → 5 시험 → 17 시험 |
| `L/gitlab_runs.py` | 4 생성 |
| `tests/test_gitlab_runs.py` | 4 생성 → 5 시험 |
| `tests/contract/test_gitlab_contract.py` | 5 생성 → 17 시험 |
| `L/factory.py`, `L/errors.py`, `tests/test_factory.py`, `tests/test_errors.py` | 6 수정 |
| `L/hubsync.py` | 7 수정 → 8 수정 → 10a 수정 |
| `L/hubcli.py` | 7 수정 → 10a 수정 |
| `tests/test_hubsync.py` | 7 수정 → 8 수정 → 10a 수정 → 10b 수정 |
| `tests/test_hubcli.py` | 7 수정 → 10a 수정 → 10b 수정 |
| `L/hubstore.py`, `tests/test_hubstore.py` | 8 수정 |
| `L/config.py` | 8 수정 → 11 수정 |
| `tests/test_repo_settings.py` | 8 수정 → 10a 수정 → 11 수정 |
| `L/hubview.py`, `P/dashboard/app.js`, `tests/test_hubview.py`, `tests/test_dashboard.py` | 9 수정 |
| `L/cli.py`, `L/flows.py`, `tests/test_flows.py`, `tests/test_config.py` | 11 수정 |
| `tests/test_baseline.py` | 11 시험 → 17 시험 |
| `P/.claude-plugin/plugin.json`, `P/hooks/session_start.py` | 12 수정 |
| `tests/test_layout.py`, `tests/test_hooks.py` | 12 수정 → 13 수정 |
| `P/hooks/pre_tool_use.py` | 13 수정 |
| `P/docs/gitlab.md` | 14 생성 |
| `P/docs/profiles.md`, `../README.md`, `tests/test_skill.py` | 14 수정 |
| `tests/contract/test_record_commands.py` | 14 시험 |
| `tests/test_unmatched_baseline.py` | 17 시험 |
| 저장소 밖 임시 자료 | 15 기본 연결 실측 → 16 이름 있는 연결 실측 → 17 독립 사본에서 회귀 검사 |

**공통 확인 G.** 변경 작업의 대상 시험은 아래 `ut`로 실패 단언을 먼저 관찰하고 구현 뒤 같은 명령에서 `OK`를 얻는다. 전체 시험·동결 검사 뒤 지정 파일만 커밋하고 해당 HEAD에서 lint를 실행한다. 15~17의 G는 동일한 최종 커밋의 전체 시험·세 동결 비교·lint만 수행한다.
새 모듈·이름의 부재는 구현 공통 계약 `implementer-contract.md`의 ‘수집 실패’ 규칙을 따른다.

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
| [Issues API · List all project issues](https://docs.gitlab.com/api/issues/#list-all-project-issues) | `GET /projects/:id/issues`, `state=opened`, `scope=all`. `iid`는 프로젝트 안에서의 번호다. 제목·라벨 이름 목록·생성 시각을 읽는다. `issue_type`과 `confidential`은 선택 필터다. 15·16의 비교는 둘 다 생략하고 응답의 유형별 건수도 센다. |
| [Merge requests API · List project merge requests](https://docs.gitlab.com/api/merge_requests/#list-project-merge-requests) | `GET /projects/:id/merge_requests`, `state=opened`, `scope=all`. `iid,title,draft,created_at,source_branch,sha`를 읽는다. `sha`는 변경분의 최신 커밋이다. |
| [Pipelines API · List project pipelines](https://docs.gitlab.com/api/pipelines/#list-project-pipelines), [Retrieve a single pipeline](https://docs.gitlab.com/api/pipelines/#retrieve-a-single-pipeline) | `GET /projects/:id/pipelines`는 기본 `id desc`, 하위 실행 기본 제외, `page/per_page` 지원. 목록 예에는 `id,status,source,ref,sha,created_at`이 있다. `success,failed,canceled,skipped,running,manual` 등 상태 값이 명시돼 있다. 상세 예에는 `tag`와 `started_at`도 있다. `scope=tags`는 태그 ref별 최신 실행을 돌려준다. |
| [REST API · null vs false](https://docs.gitlab.com/api/rest/#null-vs-false), [Redirects](https://docs.gitlab.com/api/rest/#redirects) | 일부 불리언 응답의 null을 false처럼 처리한다. 프로젝트 이동 후 GET 응답의 Location은 새 경로를 가리킬 수 있다. 작업 2는 이동을 따라가지 않고 원격 주소 확인을 안내한다. |
| [REST API · Offset-based pagination](https://docs.gitlab.com/api/rest/#offset-based-pagination), [Other pagination headers](https://docs.gitlab.com/api/rest/#other-pagination-headers), [User and IP rate limits · Additional headers for throttled requests](https://docs.gitlab.com/administration/settings/user_and_ip_rate_limits/#additional-headers-for-throttled-requests) | 쪽 번호는 1부터, `per_page` 최대 100. 다음 쪽은 `Link`와 `x-next-page`로 표시할 수 있고 일부 헤더는 생략된다. 제한 시 HTTP 429와 대기 초 `Retry-After`가 쓰인다. |
| [Users API · Retrieve the current user](https://docs.gitlab.com/api/users/#retrieve-the-current-user), [REST API troubleshooting · Status codes](https://docs.gitlab.com/api/rest/troubleshooting/#status-codes) | `GET /user`의 `username`은 진단용이다. 프로젝트 조회의 404에는 경로와 접근 권한 확인을 안내한다. |
| [Project access tokens · Create a project access token](https://docs.gitlab.com/user/project/settings/project_access_tokens/#create-a-project-access-token), [Group access tokens · Create a group access token](https://docs.gitlab.com/user/group/settings/group_access_tokens/#create-a-group-access-token), [Access token scopes · read_api](https://docs.gitlab.com/security/tokens/access_token_scopes/), [Pipeline settings · Change which users can view your pipelines](https://docs.gitlab.com/ci/pipelines/settings/#change-which-users-can-view-your-pipelines) | 직접 설치의 프로젝트·그룹 토큰, 발급자 역할, 읽기 범위와 비공개 파이프라인 가시성을 안내한다. GitLab.com 프로젝트 토큰은 Premium/Ultimate 구독이 필요하다. |

[추론·가정] 설계 9절대로 FakeGitLab의 동작은 가정이다. (가) MR 전용 ref의 세 끝말 `head/merge/train`과 설치 버전별 실제 형태, (나) 목록의 선택 필드 유무·null, 태그 정보의 위치, (다) 대상 서버가 내는 마지막 쪽·429 헤더와 조직별 권한·404·프로젝트 토큰의 `/user` 결과는 실측 전 확정하지 않는다. 가짜 서버는 각각 존재·부재·거부 응답을 돌려준다. 분당 120회는 클라이언트의 자체 제한이다. `source`와 중립 상태 번역은 설계 8.4의 정책이다. 실측과 다르면 해당 자료를 익명화해 가짜 시험부터 수정하고 최종 해시에서 다시 대조한다.

## 사용자가 준비할 것

| 시점 | 사용자가 제공하거나 확인할 자료 | 메인의 확인 방법 |
|---|---|---|
| 작업 15 시작 전 | 비공개 GitLab 시험 저장소 한 곳, 설치 하위 경로까지 포함한 GitLab 기본 주소, 토큰 없는 원래 git 원격 주소, 접근 가능한 기존 로컬 클론 경로, Reporter 역할·`read_api` 자격을 비공개 경로로 준비한다. | 메인은 로컬 클론에서 선택한 원격을 읽고 원래 원격과 대조한 뒤 별도 시험 사본을 만든다. 설정한 주소로만 조회한다. 공개 기록에는 값과 주소를 옮기지 않는다. |
| 작업 15~17 시작 전 | 기존 Plane 시험 workspace와 프로젝트 key·title·기본 여부, 17의 쓰기용 시험 항목과 표준 Plane 일지 대상, 기존 Gitea 시험 연결을 지정한다. | 메인은 읽기 권한과 작업 17의 시험 항목·일지 쓰기 권한을 구분한다. 읽기 비교가 끝난 뒤 지정한 시험 자료만 쓴다. |
| 작업 15·16의 sync 직전·직후 | 메인에게 GitLab 웹 로그인이 없으므로 **사용자**가 토큰과 같은 가시 권한으로 프로젝트 화면을 열어 아래 양식을 제공한다. 설치 종류와 버전은 도움말의 인스턴스 정보나 관리자가 제공한 버전 표시에서 읽고 근거 화면 이름만 적는다. | 메인은 사용자 수치와 API(서비스 조회 규약)·로컬 허브의 수치를 같은 시점에 대조한다. 원천에 변경이 있으면 두 관측을 함께 다시 한다. |
| 작업 15의 C1 두 회차 | 메인이 새 Claude Code 세션을 열었다고 알릴 때 각 시험 폴더의 신뢰 창을 사용자가 승인한다. 이어 플러그인 명령·훅 확인용 읽기 명령의 권한 창이 실제로 뜨면 사용자가 그 요청을 확인해 승인한다. | 메인은 회차별 플러그인 로드·명령·훅·MCP 진단을 기록한다. 창이 뜨지 않았거나 사용자가 참석하지 못해 진행하지 못한 경우도 구분한다. |

사용자는 화면에서 필터를 모두 지운 이슈 **Open** 총수와 보이는 유형별 수를 제공한다. 비밀 이슈도 같은 역할이 읽을 수 있는 범위에서 포함한다. 초안은 열린 MR 전체에 포함하고 리뷰 대기에서만 제외한다. 파이프라인은 프로젝트 최근 50건 안에서 열린 MR 각각과 기본 브랜치 push 각각의 가장 최근 **완료** 결과를 읽는다. 완료 실행이 없으면 ‘없음’으로 적는다. 주소·이슈 제목·브랜치명·스크린샷 대신 시험용 별칭·건수·종류만 주고받는다.

```text
회차 | 관측 시각(UTC) | 서버 종류 | 서버 버전 | 버전 근거 화면
이슈 Open 전체 | issue | incident | test_case | task | 기타 유형별 수 | 이 중 비밀
MR 열린 전체 | 이 중 초안 | 초안 제외
최근 창 크기 | 대상 별칭(MR별 또는 기본 브랜치 push) | 최신 완료 실행 번호 | 결과 | 실패 기여(0/1)
sync 직전·직후 원천 변화 유무 | 관찰 불가 항목과 사유
```

## 완료 조건 대응

| 설계 9절 3단계 | 작업과 완료 증거 |
|---|---|
| 1. 공통 계약 | 2·3에서 각 메서드를 시험하고, 5에서 두 HTTP 가짜 서버에 같은 ForgeContract 7개 사례를 실행한다. 17에서 두 계약을 재실행한다. |
| 2. 원격 해석 | 7·8·10a에서 다단계 SSH·scp·HTTPS, 설치 접두·이종 복제본·주소 누락·Gitea 회귀를 확인한다. |
| 3. 실행 번역 | 4·5에서 상태표·미지 상태·태그·MR head와 자동 빌드 실패 집계, 상세 조회 상한을 단언한다. |
| 4. 비공개 기본 연결 | 9·10a·10b와 메인 15에서 사용자 화면 수치와 허브 자료를 대조한다. |
| 5. 이름 있는 연결 | 2·3·6·10a·10b와 메인 16에서 동일 수치·지정한 목적지·다른 수신지 0건을 확인한다. |
| 6. Plane+Gitea 회귀 | 전 작업 G와 메인 17에서 동결 시험, 실서버 읽기·쓰기, 최종 일곱 검사를 확인한다. |

## 2단계에서 이어받는 판정

| 이전 검토 항목 | 3단계 처리와 이유 |
|---|---|
| 최종 재검토의 상대 HOME·옛 허브 판독기 | 작업 1은 실행 폴더가 달라도 같은 연결을 선택하게 한다. 작업 7은 직접 호출·운영 경로 모두 설정을 먼저 판정한다. 작업 11은 직접 읽는 기존 파일 API에서도 새 초기화 결과를 왕복한다. |
| 프로필 읽기·선택(이전 작업 1~5) | 파일 읽기 실패 시 기본 연결로 돌아가지 않는 규칙, 이름 있는 프로필의 양쪽 종류 불일치, 오류 가림의 단방향 의존을 작업 1·6·11에서 시험한다. 기존 FIFO(이름 있는 파이프)·권한 시험 방식, import 정렬, 자료형 주석, 중복 문자열, 진단 문구에 위치 추가는 읽기 연결과 독립이어서 보류한다. |
| 명령·기록(이전 작업 6~11) | 최종 수정의 판정 전 입력 비노출과 수동 등록 안내를 유지한다. GitLab 오류에는 작업 2·6의 실제 HTTP 요청 관찰을 쓴다. 결정 본문·일지의 경계선, 내부 함수 정리, 단언 재배치·시험 분할은 기존 기록 흐름의 후속으로 둔다. |
| 허브(이전 작업 12~14, 최종 I1·I2·I5·I6·I11·M1·N1·N2) | 작업 7·8·10a·10b에서 죽은 옛 판독 경로, 하위 그룹 비교, 과거 역할과 현재 어댑터 불일치를 처리한다. 기본 workspace 우선·빈 주소 비교 생략·기본 사건 필드·경로별 실패 격리를 보존한다. 잠금 안 재판정, 기존 주입 함수와 이중 캐시는 이전 호출자 호환을 위해 둔다. DB와 등록 JSON 사이의 부분 실패에 대한 복구 설계는 별도 저장 형식 작업이다. 이력 없는 동명 이동은 이전 단계처럼 구별할 수 없다. |
| 훅·문서(이전 작업 15~21) | 작업 12는 선택 자격과 갱신만 변경하고 요약 길이·찾기 안내·Stop 정책은 기존 시험으로 보호한다. 작업 13은 설치 경로 단언을 추가한다. 추가 MCP 이름의 앞뒤 공백은 병합본이 처리한다. 같은 패턴 중복, 검색 출력 내부 정리, 판정과 무관한 시험 분할, 명령 설명 반복, 동결 시험 구조 정리는 보류한다. 작업 14는 기존 수동 등록 안내를 링크한다. |

### Task 1: 상대 HOME에서 프로필 판정이 갈리는 경로를 막는다

**Files:**

- Modify: `L/profiles.py`, `L/settings.py`, `tests/test_profiles.py`, `tests/test_profile_match.py`, `tests/test_profile_cli.py`
- Test: `tests/test_profiles.py`, `tests/test_profile_match.py`, `tests/test_profile_cli.py`

**Interfaces:**

- Consumes: profiles_path(env), settings._path(value, env), select_profile(repo, file, env)
- Produces: 기존 반환형 유지. 비어 있지 않은 HOME이 상대 경로이면 명시적 프로필 경로 유무와 무관하게 ValueError. CLI의 설정 오류 종료 코드는 1이다.

- [ ] **Step 1. `test_relative_home_fails_in_two_workdirs`의 실패 단언을 작성한다.**

```python
with self.assertRaisesRegex(ValueError, 'HOME'): profiles_path({'HOME': 'relative'})
with self.assertRaisesRegex(ValueError, 'HOME'): select_profile(repo, tilde_rule, bad_env)
with self.assertRaisesRegex(ValueError, 'HOME'): profiles_path({**explicit_env, 'HOME': 'relative'})
self.assertEqual((rc, fake.paths, files_after), (1, [], files_before))
```

- [ ] **Step 2. `ut tests.test_profiles tests.test_profile_match tests.test_profile_cli`를 실행해 실패를 확인한다.** 실행 폴더 두 곳에서 같은 상대 HOME으로 후보 경로나 ~/ 선택자가 달라진다.

- [ ] **Step 3. 상대 HOME에서 프로필 판정이 갈리는 경로를 막는다.**

profiles_path 진입 시 상대 HOME을 검사한다. 절대 경로·미지정 HOME에서는 기존 프로필 파일 → XDG → HOME 순서를 유지한다. settings._path의 ~ 확장도 같은 기준을 쓴다. 프로필 파일이 없는 기본 저장소와 명시적 프로필 환경 각각에서 실행 폴더를 바꿔 `profile show`와 쓰기를 수반하는 `log add`를 실행한다. 반환 1, 가짜 원격 요청 0, 저장소와 상태 폴더의 생성·변경 0을 단언한다. 허용한 호환 변화와 절대 HOME 사용법은 작업 14에서 안내한다.

프로필 파일 탐색과 `~` 규칙 확장에는 주입한 HOME만 쓴다. 격리 시험에는 전용 `FORGE_LEDGER_STATE_DIR`도 지정한다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/profiles.py \
    plugins/forge-ledger/ledger/settings.py \
    tests/test_profiles.py \
    tests/test_profile_match.py \
    tests/test_profile_cli.py
git commit -m "fix(profile): 상대 홈에 의존하는 설정 거부"
bash scripts/ci-local.sh lint
```

### Task 2: 프로젝트 조회와 인증 요청의 경계를 만든다

**Files:**

- Create: `L/forge_http.py`, `L/gitlab.py`, `tests/gitlab_fake.py`, `tests/test_gitlab.py`
- Modify: `L/gitea.py`, `tests/test_gitea.py`
- Test: `tests/test_gitlab.py`, `tests/test_gitea.py`, `tests/contract/test_gitea_contract.py`

**Interfaces:**

- Consumes: RepoInfo(full_name, default_branch, html_url), RateLimiter.acquire(), AuthError·ServiceError·UnavailableError
- Produces: GitLabSettings(base_url: str, token: str), GitLabClient(settings, *, limiter=None, sleep=time.sleep, notify=None), calls: int, get_repo(owner: str, name: str) -> RepoInfo, whoami() -> str. 내부 _get(path: str, query: Optional[dict[str,str]]=None) -> tuple[Any,Optional[str]]의 둘째 값은 X-Next-Page.

- [ ] **Step 1. `test_project_get_stays_on_configured_server`의 실패 단언을 작성한다.**

```python
self.assertEqual(client.get_repo('A/B', 'C').full_name, 'A/B/C')
self.assertEqual(fake.paths, ['/install/api/v4/projects/A%2FB%2FC'])
self.assertTrue(fake.auth_matches)
with self.assertRaisesRegex(ServiceError, '프로젝트 경로가 바뀌었을 수 있음, 원격 주소 확인') as caught:
    client.whoami()
self.assertNotIn(other.base_url, str(caught.exception))
self.assertEqual(other.paths, [])
```

공용 모듈로 재시도·대기·opener를 옮기기 전에 `tests/test_gitea.py`에 기존 Gitea 동작의 회귀 시험을 추가한다. 독립된 두 회차에서 429 뒤에 성공 응답을 주고, `Retry-After` 7과 120에 대해 주입한 `sleep`의 호출 목록이 각각 `[7.0]`, `[65.0]`인지 단언한다. `notify`도 회차마다 정확히 한 번 `Gitea 호출 한도에 걸려 7초 기다립니다`, `Gitea 호출 한도에 걸려 65초 기다립니다`를 받는지 비교한다. `ut tests.test_gitea`로 옮기기 전 통과를 확인한다.

- [ ] **Step 2. `ut tests.test_gitlab tests.test_gitea tests.contract.test_gitea_contract`를 실행해 실패를 확인한다.** 클라이언트가 없어 가져오기가 실패한다. 마지막 두 단언은 /user에 다른 가짜 서버를 가리키는 302를 준 회차다.

- [ ] **Step 3. 프로젝트 조회와 인증 요청의 경계를 만든다.**

tests/gitlab_fake.py의 FakeGitLab은 기존 FakeGiteaServer처럼 루프백 임의 포트, base_url·close(), 의도한 요청만 받는 경로별 응답·상태 큐, `paths: list[str]`(원시 경로)·`auth_matches: bool`(요청이 있고 모두 기대 헤더와 일치)를 제공한다. 요청은 GET만, 토큰은 헤더에만 둔다. 고정된 기본 주소와 /api/v4 접두에 quote(owner+'/'+name,safe='')를 한 번 적용한다.

/user는 username을 읽고 운영 sync에서는 부르지 않는다. 설정 객체의 token은 repr=False. `L/forge_http.py`에서 Gitea와 GitLab이 재시도 루프·대기 계산·opener 구성을 공유한다. 인증·응답 헤더와 예외 변환·진단 문구는 각 서비스가 정하고 기존 Gitea 시험으로 요청 수와 출력을 보호한다. 30초 제한, 매 시도 limiter.acquire와 calls 증가, 루프백 주소의 프록시 우회, 모든 리다이렉트 거부, 인증서 검증 유지. 3xx는 상태 코드와 ‘프로젝트 경로가 바뀌었을 수 있음, 원격 주소 확인’만 담은 ServiceError다. 301·302 모두 Location, 본문, 토큰이 오류와 로그에 없는지, 다음 서버의 수신이 0건인지 확인한다. 401·403은 AuthError, 404는 접근과 경로를 함께 안내하는 ServiceError, 429는 최대 3회(대기 기본 60초, 0~65초), 5xx·연결 오류는 1·2·4초 후 UnavailableError. 원시 응답·주소·잘못된 헤더의 토큰은 예외에 넣지 않는다. 잘못된 URL·JSON·헤더, 429/5xx 회복·소진, 404, 프록시 설정에서도 loopback 성공, calls와 sleep 횟수를 독립 시험한다.

임의 sleep 주입으로 실제 대기를 없앤다. GitLabSettings.from_env(env: Mapping[str,str]) -> GitLabSettings의 필수 값 누락 진단은 '설정 없음: <환경 변수>'이고, 허브의 누락 처리는 작업 6에서 이 생성 전 건너뛴다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/forge_http.py \
    plugins/forge-ledger/ledger/gitea.py \
    plugins/forge-ledger/ledger/gitlab.py \
    tests/gitlab_fake.py \
    tests/test_gitlab.py \
    tests/test_gitea.py
git commit -m "feat(gitlab): 읽기 전송과 프로젝트 조회 추가"
bash scripts/ci-local.sh lint
```

### Task 3: 여러 쪽의 열린 이슈와 MR을 중립 자료로 읽는다

**Files:**

- Modify: `L/gitlab.py`, `tests/gitlab_fake.py`, `tests/test_gitlab.py`
- Test: `tests/test_gitlab.py`

**Interfaces:**

- Consumes: 작업 2의 _get, to_utc_iso, IssueInfo·PullInfo
- Produces: list_open_issues(owner: str,name: str) -> list[IssueInfo], list_open_pulls(owner: str,name: str) -> list[PullInfo], _open_mrs(owner: str,name: str) -> list[dict[str,Any]], _pages(path: str, query: dict[str,str], limit: Optional[int]=None, *, per_page: int=50, max_pages: Optional[int]=None) -> list[dict[str,Any]]. 목록 형식 오류는 `L/errors.py`의 기존 `ServiceError`로 보고한다.

- [ ] **Step 1. `test_open_lists_use_local_page_numbers`의 실패 단언을 작성한다.**

```python
self.assertEqual([row.number for row in issues], list(range(1, 121)))
self.assertEqual((issues[0].labels, pulls[-1].draft), (('버그',), True))
self.assertIs(null_draft_pull.draft, False)
self.assertEqual(null_labels_issue.labels, ())
self.assertEqual(fake.issue_pages, [1, 2, 3])
self.assertEqual(other.paths, [])
```

- [ ] **Step 2. `ut tests.test_gitlab`를 실행해 실패를 확인한다.** 목록 메서드가 없다.

- [ ] **Step 3. 여러 쪽의 열린 이슈와 MR을 중립 자료로 읽는다.**

이슈·MR은 state=opened·scope=all, 기본 쪽 크기 50. `limit`은 반환 행 상한, `max_pages`는 요청 쪽 수 상한이다. 요청 크기는 `limit`이 있으면 `min(per_page,limit)`, 없으면 `per_page`로 정해 마지막 쪽까지 유지한다. `fake.issue_pages: list[int]`에 요청 번호를 순서대로 기록한다. 두 쪽 이상에 서로 다른 id·iid, 한국어 제목·초안·UTC 시각을 두고 `_open_mrs`는 같은 GET의 원시 행을 반환한다. 짧은 쪽도 다음 번호가 있으면 그 번호를 쓴다.

빈 헤더면 종료, 헤더 부재는 받은 길이 < 요청 크기면 종료, 꽉 차면 다음 정수 쪽(정확히 50개면 빈 마지막 쪽까지). 숫자가 아니거나 뒤로 가거나 같은 다음 번호는 ServiceError. 외부 Link URL을 열지 않는다. `limit` 또는 `max_pages` 도달 시 다음 요청을 보내지 않는다. 100건으로 꽉 찬 응답도 `per_page=100, max_pages=1`이면 다음 쪽 헤더 유무와 무관하게 요청은 1회다. 이슈·MR 이름별 시험, 빈 배열과 잘못된 본문·자료형(숫자에 bool, labels에 객체, draft에 문자열)을 분리한다.

가짜 응답의 `draft: null`은 False, `labels: null`은 빈 튜플, MR의 `sha: null`은 번호·제목 조회는 유지하고 브랜치 연결 표에서 제외한다. labels가 문자열 목록도 null도 아니거나 원소가 문자열이 아니면 ServiceError다. labels·sha의 null 처리는 클라이언트가 정한 가정으로 시험한다. 한 쪽 실패를 정상 빈 목록으로 바꾸지 않는다.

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
- Produces: translate_run(row: dict[str,Any], heads: Mapping[tuple[str,str],tuple[int,...]]) -> RunInfo. heads는 (source_branch, sha) → 열린 iid들. `L/gitlab_runs.py`는 `L/errors.py`의 `ServiceError`를 직접 가져온다. 누락된 필수 값·잘못된 자료형·시각은 원문 없는 `ServiceError`이며 `L/gitlab.py`를 역으로 가져오지 않는다.

- [ ] **Step 1. `test_run_translation_table`의 실패 단언을 작성한다.**

```python
self.assertEqual((failed.run_id, failed.run_number, failed.event, failed.workflow), (8, 8, 'push', ''))
self.assertEqual((failed.ref, failed.head_sha, failed.pull_numbers), ('refs/heads/topic', 'b', (3, 5)))
self.assertEqual((unknown.status, unknown.conclusion), ('future_state', ''))
self.assertEqual((reserved.status, reserved.conclusion), ('unknown', ''))
from dataclasses import asdict
self.assertEqual(count_ci_failures([asdict(r) for r in translated], {3, 5}, 'main'), 2)
self.assertEqual(count_ci_failures([asdict(reserved), asdict(older_failed_push)], set(), 'main'), 1)
for invalid in (
    row_with_bool_id, row_without_times, row_with_empty_time, row_without_offset, row_with_invalid_time, row_with_list_sha,
):
    with self.assertRaises(ServiceError): translate_run(invalid, heads)
self.assertEqual((branch_no_sha.head_sha, branch_no_sha.pull_numbers), ('', ()))
self.assertEqual((mr7_no_sha.head_sha, mr7_no_sha.pull_numbers), ('', (7,)))
```

- [ ] **Step 2. `ut tests.test_gitlab_runs`를 실행해 실패를 확인한다.** 변환 함수가 없다. 마지막 자료는 MR 3의 최근 완료 성공, MR 5의 실패, main push 실패를 담는다.

- [ ] **Step 3. 파이프라인 한 건을 RunInfo로 번역한다.**

표 기반 subTest로 success→completed/success, failed→completed/failure, canceled→completed/cancelled, skipped→completed/skipped, 원천 `completed`→`unknown`/빈 결과(중립 완료 표지와 충돌), 그 밖의 미완료·미지 값→원래 status/빈 결과. `reserved`는 `older_failed_push`보다 번호가 큰 같은 main push다. id를 두 번호에 복사, source는 그대로, workflow는 빈 문자열, sha 보존. started_at 또는 created_at을 UTC로 변환한다. MR ref는 refs/merge-requests/<양의 iid>/(head|merge|train) 전체 일치일 때 그대로 두고 그 번호 하나를 낸다. 태그는 refs/tags/와 빈 번호, 일반 브랜치는 refs/heads/와 브랜치·비어 있지 않은 SHA가 모두 같은 열린 MR 번호만 낸다.

이미 완전한 heads/tags 참조는 접두를 중복하지 않는다. 잘못된 MR 전용 ref는 원문·빈 번호를 보존한다. 동일 이름·다른 SHA, 닫힌 MR, 기본명과 같은 태그, schedule·web, 더 최신 진행 중 실행, 이름이 다른 파이프라인의 같은 workflow를 count_ci_failures에 넣어 대상별 최신 완료만 반영됨을 고정한다.

일반 브랜치의 null SHA는 `('', ())`, `refs/merge-requests/7/head`의 null SHA는 `('', (7,))`로 단언한다(커밋·MR 번호). `started_at`이 없거나 null일 때만 `created_at`을 선택한다. 선택값이 누락·빈 문자열·비문자열이면 변환 전에 `ServiceError`, 오프셋 누락·형식 오류도 원문 없는 같은 오류다. id의 bool·비정수, 상태·출처·ref의 비문자열도 거부한다.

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

- Consumes: 작업 3의 `_pages(path, query, limit=None, *, per_page=50, max_pages=None) → list[dict]`·`_open_mrs(owner,name)`, 작업 4의 translate_run, tests/contract/forge_contract.py의 ForgeContract 및 ForgeEnv
- Produces: GitLabClient.list_runs(owner: str,name: str,limit: int=50) -> list[RunInfo]. GitLabTests(ForgeContract, unittest.TestCase)와 GitLabEnv가 동일한 7개 공용 사례를 제공.

- [ ] **Step 1. `test_run_window_with_current_open_heads`의 실패 단언을 작성한다.**

```python
self.assertEqual([r.run_id for r in runs], [9, 8])
self.assertEqual((runs[0].ref, runs[0].pull_numbers), ('refs/tags/main', ()))
self.assertEqual(runs[1].pull_numbers, (7,))
self.assertEqual(client.list_runs('o','n',0), [])
self.assertEqual((no_tags.scope_requests, no_tags.detail_requests), (1, 0))
self.assertEqual((overlap.scope_requests, overlap.detail_requests), (1, 2))
self.assertLessEqual(overlap.detail_requests, len(set(overlap.ambiguous_push_ids)))
self.assertEqual([(f.pipeline_pages, f.scope_requests) for f in windows_50_100_101], [(1, 1), (2, 1), (3, 1)])
```

- [ ] **Step 2. `ut tests.test_gitlab tests.test_gitlab_runs tests.contract.test_gitlab_contract tests.contract.test_gitea_contract`를 실행해 실패를 확인한다.** 공용 계약의 list_runs 호출과 창 크기 시험이 실패한다.

- [ ] **Step 3. 실행 목록을 연결하고 두 저장소 어댑터 계약을 통과시킨다.**

프로젝트별 pipelines를 `order_by=id, sort=desc`로 읽는다. `limit<=0`이면 호출 0건, 양수면 `_pages`에 `limit`과 `per_page=min(50,limit)`를 준다. 명시적 tag·완전한 ref는 바로 번역한다. 태그 여부가 없는 일반 push가 있으면 같은 `_pages(tag_path, tag_query, per_page=100, max_pages=1)`로 최신 태그 대표를 한 번 읽는다(`scope=tags, order_by=id, sort=desc`). 창이 100건 이하면 창 안의 태그마다 대표가 그 안의 실행만큼 최신이다. 100건 초과 창에서 대표 100개가 꽉 찼다면 마지막 대표 ID보다 오래된 후보는 목록에 이름이 없어도 상세로 판별한다. 대표 정렬·가시성은 G1~G3에서 대조한다.

태그 이름이 겹치거나 위 확장 창에서 판별이 남은 push만 실행 ID별 상세 GET 한 번으로 동명 브랜치와 태그를 구분한다. 상세에 tag가 없으면 설계 8.4의 대체 규칙, started_at이 있으면 그 시각을 쓴다. 기본 창에서 태그용 보조 요청 수는 최대 `1 + K`다(K는 태그 이름과 겹치고 명시적 tag가 없는 고유 push ID 수). 후보가 없으면 두 조회 모두 0건이다. 가짜 서버에 보통 브랜치 push 50개인 경우 보조 1+0, 태그와 이름이 겹친 두 실행만 있는 혼합 자료는 1+2, 명시 tag·MR 전용 ref만 있으면 0+0을 단언한다. 태그 목록 권한 실패는 실행 종류 실패로 올려 기존 행을 보존한다. 상세 조회 자체의 권한/전송 실패는 실행 종류 실패로 알린다. 연결 후보인 비어 있지 않은 SHA의 일반 브랜치가 있으면 그 호출 안에서 열린 MR을 한 번 더 읽어 브랜치·SHA→정렬된 iid 튜플을 만든다. null SHA의 열린 MR은 목록에는 보이고 이 표에는 들어가지 않는지 단언한다.

호출 간 공유 캐시 없음. MR 보조 조회 실패는 실행 종류의 실패로 올려 기존 CI 행을 보존한다. 태그·MR 전용 ref만 있는 창은 보조 조회 없이 번역해 MR 목록 권한과 독립적으로 처리한다. 다음 주기에 자료를 다시 읽는다.

5에서 가짜 서버의 `pipeline_pages`, `scope_requests`, `detail_requests`는 요청 횟수(int), `ambiguous_push_ids`는 후보 ID 목록(list[int])이다. 50·100·101건을 각각 같은 크기 창으로 읽고 일반 목록 1·2·3회, 태그 대표 각 1회와 마지막 행까지 검증한다. 101번째 후보에 필요한 상세 조회도 센다. 같은 main push의 최신 원천 `completed`와 이전 `failed`를 HTTP로 읽어 실패 1을 단언한다. 창 크기 0·2, 연속 호출 사이 MR 닫힘·head 변경, 현재 프로젝트별 분리, 상세·MR 보조 요청 수까지 센다. GitLabEnv의 issues(count), statuses(*values), draft_pull(), failed_run()은 기존 ForgeContract를 그대로 상속해 HTTP 접점에서 120건·401·429·5xx·302·초안·실패 집계를 실행한다. 기존 Gitea 계약도 함께 실행한다.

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
for value in (standard_url, standard_token, named_url, named_token):
    self.assertIn(value, original_message)
    self.assertNotIn(value, redacted)
```

- [ ] **Step 2. `ut tests.test_factory tests.test_errors`를 실행해 실패를 확인한다.** 종류 gitlab이 거부되고 표준 GitLab 주소·토큰이 가림 목록에 없다.

- [ ] **Step 3. 선택한 GitLab 연결을 만들고 오류를 가린다.**

connection_env의 종류→환경 접두에 GitLab을 더한다. 이름 있는 token_env가 비었으면 표준 토큰으로 되돌리지 않는다. 주소만 있고 token_env가 없으면 기존 프로필 판독 오류 1. 종류별로 공백을 제거한 같은 주소·자격을 팩터리, 제한기(120), 작업 10a의 캐시에 쓴다.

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

- Modify: `L/hubsync.py`, `L/hubcli.py`, `tests/test_hubsync.py`, `tests/test_hubcli.py`
- Test: `tests/test_hubsync.py`, `tests/test_hubcli.py`

**Interfaces:**

- Consumes: 작업 6의 forge_credentials·connection_env, resolve_settings, selected_remote, RepoRef
- Produces: parse_remote(url: str, *, forge: str='gitea', base_url: str='') -> tuple[str,str], repo_ref(settings: RepoSettings,remote: str,*,env: Mapping[str,str]) -> RepoRef, resolve_repo(path,git_remote=_git_remote_url,*,env=None) -> RepoRef. `remote_identity(url: str, *, forge: str, base_url: str) -> tuple[str,str,str]`는 (소문자 호스트, owner, name)이다. GitLab HTTP(S) 원격의 실효 base_url이 비면 `MissingForgeUrl(RepoResolveError)`로 건너뜀을 전달한다.

- [ ] **Step 1. `test_gitlab_remote_and_settings_first`의 실패 단언을 작성한다.**

```python
self.assertEqual(parse_remote(remote, forge='gitlab', base_url=installed), ('Group/Sub/Deep','Repo'))
self.assertEqual((ref.owner, ref.name, ref.forge, ref.tracker_keys), ('Group/Sub/Deep','Repo','gitlab',('APP',)))
with self.assertRaises(RepoResolveError): parse_remote(remote)
self.assertEqual(remote_identity(ssh, **conn), remote_identity(https_with_prefix, **conn))
with self.assertRaises(MissingForgeUrl): parse_remote(https_with_prefix, forge='gitlab')
```

- [ ] **Step 2. `ut tests.test_hubsync tests.test_hubcli`를 실행해 실패를 확인한다.** Gitea의 두 조각 제한과 resolve_repo의 옛 load_config 때문에 다단계 GitLab 원격이 실패한다.

- [ ] **Step 3. 설정을 먼저 읽고 GitLab 원격을 해석한다.**

기존 Gitea 기본 인자·문구·두 조각 규칙을 보존한다. GitLab은 HTTPS·SSH(포트 포함)·scp에서 마지막 경로가 name, 앞 한 조각 이상 전체가 owner다. 대소문자 보존, 끝 /와 .git 처리, 빈 조각·상대 이동 조각 거부. HTTP(S)에서는 원격과 선택한 연결의 hostname을 대소문자 무시로 비교하고, 같으면 설치 접두를 경로 조각 단위로 한 번 제거한다. GitLab 복제본 비교는 두 경로 모두 이 함수를 써서 (소문자 호스트, 접두 제거 후 owner, name)을 얻는다. 경로의 대소문자는 보존한다. 동일 설치의 HTTPS와 SSH 포트가 다를 수 있고 scp식 원격에는 포트 필드가 없으므로 **복제본 신원**에서 포트를 제외한다. 실제 API 접속과 자격 캐시는 설정 주소의 scheme·포트를 보존한다. [Git 공식 문서 · GIT URLS](https://git-scm.com/docs/git-clone#_git_urls)

SSH·scp에서는 제거하지 않는다. /lab와 /lab-other의 경계, 설치 접두 제거 뒤 그룹 없음, 사용자 정보가 든 잘못된 원격의 오류 원문 비노출을 시험한다. 규칙 선택용 normalize_remote의 소문자 결과를 API 경로로 쓰지 않는다.

resolve_repo의 주입 git_remote와 기존 호출을 유지하고 env 생략 시 os.environ 사용. 설정 판독→선택 원격→repo_ref 순으로 통합해 _ledger_config와 해당 load_config 의존을 제거한다. public resolve_repo에도 기본 손상 파일의 기존 RepoResolveError 문구를 보존한다. hub_settings의 설정 판독/오류 변환을 지원 판정과 분리해 양쪽이 공유한다. `_run_sync`와 `sync_paths`도 설정 판독 → Plane+GitLab의 주소 누락 분류 → GitLab 지원 가드 순서를 쓴다. Linear 조합은 주소 누락으로 바꾸지 않고 기존 명시 경로 종료 5를 시험한다. 수동 항목이 필요한 메모리 규칙 판정도 보존한다.

운영 _run_sync·sync_paths 및 tests/test_hubcli.py의 file_ref·manual_ref 두 호출에 판정에 쓴 `env=env`를 전달한다. ResolveRepoTest에서 env를 생략하던 모든 호출에는 임시 HOME과 저장소 밖 절대 경로의 전용 FORGE_LEDGER_PROFILES_FILE을 담은 env를 명시한다. 시험 실행자의 프로필이 개입하지 않는지 검사한다. GitLab 허브 가드는 작업 10a까지 유지한다. git 원격 선택은 forge-ledger.remote → origin이며 지정한 원격 누락은 오류다.

HTTP(S) GitLab에서 선택한 프로필 url과 표준 FORGE_LEDGER_GITLAB_URL 모두 적용되지 않으면 owner를 추측하지 않는다. 새 경로와 과거 등록 경로 각각에서 실제 주소를 비워 발생한 MissingForgeUrl을 `_run_sync`와 `sync_paths`가 일반 RepoResolveError보다 먼저 처리하는지 시험한다. 대상별 `SyncOutcome(경로, 'gitlab', 'skipped', 0, 'no_token')` 한 건, 단독 종료 0, 해당 경로의 어댑터 요청·새 등록 0건, 기존 행과 등록 목록 보존이 기대값이다. 명시 경로만 요청했다면 등록·일지 수집 전에 이 결과를 반환한다. 전체 대조는 다른 경로를 계속 처리한다. 작업 10a에서 가드 해제 뒤 같은 시험을 운영 진입점으로 반복한다. 주소가 있고 토큰만 없으면 기존 허브 등록·skipped 규칙을 따른다.

두 진입점은 같은 함수로 `MissingForgeUrl`의 `SyncOutcome`을 만들고 `_emit`으로 대상당 기존 no_token 형식의 JSON 사건 한 줄을 남긴다(소스 gitlab, 결과 skipped, 호출 0, 실행 행이 없어 correlation_id는 빈 문자열, error_kind는 기존 프로필별 표기 규칙 적용). `sync_run`은 추가하지 않아 기존 `status`가 유지된다.

시험 자료의 SSH와 scp는 예약 호스트에 git 사용자와 포트를 합성한 문자열로 만들고 원격 조회에 네트워크를 사용하지 않는다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubsync.py \
    plugins/forge-ledger/ledger/hubcli.py \
    tests/test_hubsync.py \
    tests/test_hubcli.py
git commit -m "feat(hub): 설정에 따라 하위 그룹 원격 해석"
bash scripts/ci-local.sh lint
```

### Task 8: 동명 저장소의 재등록과 이동에서 연결을 보존한다

**Files:**

- Modify: `L/hubsync.py`, `L/hubstore.py`, `L/config.py`, `L/settings.py`, `tests/test_hubsync.py`, `tests/test_hubstore.py`, `tests/test_repo_settings.py`
- Test: `tests/test_hubsync.py`, `tests/test_hubstore.py`, `tests/test_repo_settings.py`

**Interfaces:**

- Consumes: 작업 7의 parse_remote 및 repo_ref, HubStore.last_source·find_repo_by_path, url_digest, RepoSettings
- Produces: registration_ref·register_repo·_record_missing_path 기존 서명. `RepoSettings.forge_explicit: bool`은 저장소 설정이 forge를 실제로 지정했는지 나타낸다. `HubStore.change_repo_forge(repo_id: int, path: str, old_forge: str, ref_owner: str, ref_name: str, new_forge: str) -> None`은 기존 행을 한 트랜잭션으로 옮긴다.

- [ ] **Step 1. `test_gitlab_subgroup_relocation_preserves_source`의 실패 단언을 작성한다.**

```python
self.assertEqual(moved_id, original_id)
with self.assertRaisesRegex(RepoResolveError, '충돌'): register_other()
self.assertEqual(after_conflict, before_conflict)
self.assertEqual((single_after.id, single_after.forge, single_after.local_paths), (old_id, 'gitlab', (path,)))
self.assertEqual((ssh_id, https_id, len(clone_paths)), (original_id, original_id, 2))
self.assertIn('docs/gitlab.md', ambiguous_error)
self.assertEqual((missing.source, missing.error_kind), ('gitlab','path_missing'))
```

- [ ] **Step 2. `ut tests.test_hubsync tests.test_hubstore tests.test_repo_settings`를 실행해 실패를 확인한다.** 다른 복제본에 parse_remote(remote) 기본값과 Gitea 표준 주소가 적용된다.

- [ ] **Step 3. 동명 저장소의 재등록과 이동에서 연결을 보존한다.**

registration_ref의 다른 등록 경로도 그 경로의 설정 또는 저장된 역할을 이용해 해석한다. GitLab 복제본을 비교하는 두 쪽에서 normalize_remote 대신 작업 7의 remote_identity를 사용한다. 같은 그룹의 SSH/scp·하위 설치 HTTPS 복제본은 호스트 대소문자와 전송 포트가 달라도 한 행·경로 두 개여야 한다. 다른 호스트·다른 API 연결은 동명이어도 합치지 않는다. 살아 있는 복제본, 사라진 뒤 같은 연결 이동, 다른 설치 경로/서버 이동, 이력 없음, 빈 현재 주소(N2)를 별도 시험한다.

`registration_ref`는 저장된 같은 행 또는 같은 `(owner,name)` 후보로 확인한 복제본에서만 `MissingForgeUrl`을 먼저 전파한다. 등록 목록에만 있고 비교 근거가 없는 경로의 주소 누락은 현재 대상에 전파하지 않는다. 전체 sync에서 그 경로 차례에만 작업 7의 건너뜀 사건을 한 번 내고 나머지 경로를 계속 처리한다.

`tests/test_hubsync.py`의 `test_first_ssh_sync_skips_when_registered_https_clone_has_no_url`은 같은 행의 HTTPS 복제본·이력·등록 목록을 준비한 뒤 주소를 비우고 새 SSH의 첫 `sync --repo`를 실행한다. 종료 0, gitlab의 `skipped (no_token)` 사건 1건, 준비 후 요청 0건, 실행 행 수·등록 목록 불변을 단언한다. `test_full_sync_skips_unrelated_https_path_without_url_and_syncs_ssh_repo`은 다른 이름의 정상 SSH 대상에 독립된 유효 연결을 주고, 등록 목록에만 있는 무관한 HTTPS 경로의 주소를 비운다. 정상 SSH 대상의 `sync --repo`는 등록·동기화에 성공해 종료 0이다. 이어 전체 `sync`도 종료 0이고, HTTPS 경로만 `skipped (no_token)` 한 번, 정상 대상은 `ok`임을 단언한다. 등록 자료 준비를 공유하고 8에서는 닫힌 GitLab 지원 가드만 대체한다. 10a가 같은 두 시험에서 대역을 제거한다.

_check_previous_sources는 ref의 실제 forge 종류에 맞는 주소와 과거 요약값을 비교하고, _record_missing_path는 마지막 소스 우선, 이력 없고 표준 연결로 판별될 때만 해당 종류의 기본 주소를 쓴다. 재등록에서 명시적 근거 없는 행의 역할 복원은 유지한다. 복원 뒤 판정한 설정과 역할이 다르면 잘못된 클라이언트를 만들지 않도록 작업 10a의 가드에서 확인한다.

복제 경로 하나의 읽기 실패가 무관한 다음 경로를 막지 않는 시험과 DB·등록 목록 변경 0건을 포함한다. 기존 스키마를 사용한다. 다른 경로의 역할 식별에는 작업 7에서 분리한 지원 판정 전 설정 읽기를 사용한다.

같은 경로의 단일 Gitea 행을 만든 뒤 설정에 `forge: gitlab`을 명시하고 재등록한다. 저장소 설정 판독 시 이미 읽은 YAML의 최상위 forge 키 존재 여부를 보존한다(기존 판독기 반환 계약 유지). 메모리 방식은 선택한 repos 항목의 명시 forge를 쓴다. 파일 없는 repo-ledger에서 저장소 항목·규칙이 이름 있는 프로필을 실제 선택하고 그 프로필이 forge.kind를 명시한 경우에도 그 지정값을 쓴다. 미대응 기본값을 추론한 경우나 ledger.yml에 다른 키만 있는 경우는 역할 전환 근거가 없다. 역할 전환의 명시성은 기존 행에서 역할을 복원하는 판단과 구분한다. `registration_ref`는 읽기만 한다. 대상 행의 유일한 local_paths 원소가 현재 경로이고 forge가 명시된 경우, 같은 tracker에서 새 종류를 허용한다. `register_repo`가 잠금 안에서 이 조건을 재검사한 뒤 DB 쓰기 경계에서 전환한다. 같은 요청을 반복해도 행 번호·등록 경로 수가 유지된다.

DB 트랜잭션 안에서 원래 종류·경로·목표 키 충돌을 다시 검사하고 같은 행의 forge·정규화된 owner/name을 갱신한다. 이전 forge의 메타데이터(default_branch·html_url)와 이 행의 forge 소스에 속한 entity·sync_run만 비운다. 다른 행·공유 source·Plane 이력·등록 JSON은 보존한다. 중간 예외 시 전체 롤백을 시험한다. 다중 경로, 다른 경로의 동명, 목표 키가 이미 점유된 경우에는 자동 전환하지 않는다. 거부 문구는 ‘저장소 등록 충돌: 복제본의 forge 설정을 맞춘 뒤 허브 DB를 재생성하세요(docs/gitlab.md)’다. 실제 거부에서 기존 행·등록 목록 불변과 원격 요청 0을 확인한다. 설정이 누락되어 과거 역할을 복원한 경우의 별도 문구는 작업 10a에 있다. 작업 14에 복구 순서를 싣는다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`를 확인하고 공통 확인 G의 전체 시험과 동결 검사를 실행한다.

- [ ] **Step 5. 검증한 파일을 커밋하고 그 HEAD의 lint를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubsync.py \
    plugins/forge-ledger/ledger/hubstore.py \
    plugins/forge-ledger/ledger/config.py \
    plugins/forge-ledger/ledger/settings.py \
    tests/test_hubsync.py \
    tests/test_hubstore.py \
    tests/test_repo_settings.py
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
for repo_name, forge_kind in ((gitlab_repo, 'gitlab'), (gitea_repo, 'gitea')):
    self.assertEqual({r['source'] for r in health_rows if r['repo'] == repo_name}, {forge_kind, 'plane'})
```

- [ ] **Step 2. `ut tests.test_hubview tests.test_dashboard`를 실행해 실패를 확인한다.** GitLab 소스로 텍스트를 그리면 이름 표에 없어 실패한다.

- [ ] **Step 3. 허브와 화면에 GitLab 집계 이름을 표시한다.**

Plane 작업 공간이 있는 GitLab·Gitea 두 행을 만든다. `health_rows`는 `/api/v1/health` 전체 응답의 `sources`다. 열린 MR 2개 중 초안 1개를 제외한 review_prs.count=1, DB의 열린 pull=2를 구분한다. GitLab은 ‘열린 결함 (GitLab)’, ‘리뷰 대기 MR’, Gitea 행은 ‘열린 결함 (Gitea)’·‘리뷰 대기 PR’를 단언한다. app.js의 SOURCE_NAMES·commonTiles·수집 상태/경고에 같은 규칙을 적용한다.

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

### Task 10a: 기본 GitLab 허브를 켜고 자격과 저장 역할을 검사한다

**Files:**

- Modify: `L/hubcli.py`, `L/hubsync.py`, `L/settings.py`, `tests/test_repo_settings.py`, `tests/test_hubcli.py`, `tests/test_hubsync.py`, `tests/gitlab_fake.py`
- Test: `tests/test_repo_settings.py`, `tests/test_hubcli.py`, `tests/test_hubsync.py`

**Interfaces:**

- Consumes: 작업 6의 forge_credentials·make_forge, 작업 7의 MissingForgeUrl, 작업 8의 등록 판정, 작업 9의 화면.
- Produces: `adapters_for(settings)`는 선택한 연결의 어댑터와 주소를 반환한다. `guard_repo_roles(ref: RepoRef, settings: RepoSettings) -> None`은 복원된 역할과 현재 설정을 함께 검사한다.

- [ ] **Step 1. 기본 왕복과 저장 역할 불일치 시험을 작성한다.** `test_default_gitlab_sync_round_trip`은 FakeGitLab과 FakePlaneServer에 임시 저장소를 등록한다. `test_restored_forge_must_match_settings`는 기존 미대응 시험 외에 tracker가 plane으로 같고 forge만 다른 행을 넣는다. `tests/test_repo_settings.py`의 `test_hub_guard_checks_future_connections_only_for_hub`에서 `forge`와 `forge_conn.kind`가 모두 gitlab인 Plane 설정으로 허브 허용을 검사한다. 기존 Linear 허브 거부를 보존하고 GitLab init 거부는 11까지 별도로 검사한다.

```python
self.assertEqual((rc, row['sources']['gitlab']['state'], row['sources']['plane']['state']), (0, 'ok', 'ok'))
self.assertEqual((fake.auth_matches, fake.user_requests, gitea_requests), (True, 0, []))
self.assertEqual((mismatch_rc, mismatch_err.strip()), (1, '지원하지 않는 저장소 역할'))
self.assertEqual((after_rows, after_registry, adapters_created), (before_rows, before_registry, []))
```

- [ ] **Step 2. `ut tests.test_repo_settings tests.test_hubsync tests.test_hubcli`로 실패를 확인한다.** 기존 허브 가드는 첫 왕복을 종료 5로 막는다.
- [ ] **Step 3. 판정한 종류로 허브를 연결한다.** hub의 Plane+GitLab을 허용하고 init 해제는 작업 11, Linear는 기존 미지원 5로 둔다. 기본 프로필도 `settings.forge`를 써서 작업 6 팩터리와 같은 실효 주소·토큰을 얻는다. 캐시 키는 종류·선택한 주소·워크스페이스·bucket_name(주소, 실제 토큰)이다. 기본 Plane의 hub_workspace, 이름 있는 Plane의 workspace, 표준 일지 팩터리를 보존한다. `FakeGitLab.user_requests: int`로 /user 요청 0건을 확인한다. `tests/test_hubsync.py`의 `test_first_ssh_sync_skips_when_registered_https_clone_has_no_url`과 `test_full_sync_skips_unrelated_https_path_without_url_and_syncs_ssh_repo`에서 8의 지원 가드 대역을 제거하고 등록 자료·단언을 그대로 재실행한다.

  `_run_sync`는 `registration_ref` 직후, `register_repo`·`save_registry` 전에 `guard_repo_roles(ref, settings)`를 호출한다. `sync_paths`도 복원 직후, `adapters_for`나 주입 팩터리 호출 전에 같은 가드를 부른다. `ref.forge != settings.forge` 또는 지원하지 않는 역할 조합이면 `RepoResolveError("지원하지 않는 저장소 역할")`이다. 명시 경로는 종료 1과 원래 문구, 전체 대조는 해당 경로 failed·나머지 계속·최종 2, 해당 경로 등록 변경·연결 생성·요청 0이다. 작업 8에서 허용한 명시 전환은 새 ref와 설정이 일치한다. 주소가 없는 HTTP(S) 원격은 작업 7의 별도 건너뜀으로 두 진입점에서 확인한다. 주소는 있고 토큰만 없으면 기존 skipped 처리다.

- [ ] **Step 4. Step 2를 다시 실행한다.** `OK`와 공통 확인 G의 전체 시험·동결 검사를 확인한다.
- [ ] **Step 5. 해당 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- plugins/forge-ledger/ledger/hubcli.py \
    plugins/forge-ledger/ledger/hubsync.py \
    plugins/forge-ledger/ledger/settings.py \
    tests/test_repo_settings.py tests/test_hubcli.py tests/test_hubsync.py tests/gitlab_fake.py
git commit -m "feat(hub): GitLab 연결과 복원 역할 검사"
bash scripts/ci-local.sh lint
```

### Task 10b: 이름 있는 연결 격리와 허브 실패 처리를 검증한다

**Files:**

- Modify: `tests/test_hubcli.py`, `tests/test_hubsync.py`, `tests/gitlab_fake.py`
- Test: `tests/test_hubcli.py`, `tests/test_hubsync.py`

**Interfaces:**

- Consumes: 10a의 실제 sync 진입점·자격별 캐시·역할 가드, 기존 `sync_paths`의 adapters_for·make_forge_settings·make_pm_settings와 위치 인자 팩터리.
- Produces: 서로 다른 자격의 HTTP 수신 결과, `SyncOutcome.result/error_kind/api_calls`, 종류별 보존 행과 CLI 종료 코드의 회귀 시험.

- [ ] **Step 1. 격리·부분 실패·정책을 독립 시험으로 작성한다.** `test_named_gitlab_sync_isolates_credentials`, `test_gitlab_partial_preserves_failed_kind`, `test_gitlab_memory_and_factory_errors`를 나눈다. 기존 응답 큐에 실패를 넣는다. `FakeGitLab.foreign_requests: int`는 프로젝트·자격 조합의 불일치 횟수, `accepted_by_project: dict[str,int]`는 프로젝트별 기대 자격의 수신 횟수다.

```python
self.assertEqual((first.foreign_requests, second.foreign_requests, decoy.paths), (0, 0, []))
self.assertGreater(min(first.accepted_by_project[project_a], second.accepted_by_project[project_b]), 0)
self.assertEqual((partial.result, partial_rc), ('partial', 0))
self.assertEqual(after_rows_by_kind, expected_rows_by_kind)
self.assertEqual((all_failed_rc, bad_default_config_rc, rule_only_rc), (2, 1, 1))
```

- [ ] **Step 2. 시험이 잘못된 동작을 잡는지 확인한다.** `ut tests.test_hubcli tests.test_hubsync`. 시험 전용 주입에서 두 프로필에 첫 연결을 반환하면 두 번째 수신 단언이 실패해야 한다. 부분 실패 시험도 실패 종류의 이전 행을 비운 주입에서 행 비교가 실패하는지 확인하고 주입을 제거한다.
- [ ] **Step 3. HTTP 왕복 결과와 저장 자료를 검사한다.** 서로 다른 URL의 두 프로필, 같은 URL의 서로 다른 token_env 두 프로필을 각각 전체 sync 한 번에 넣고 프로젝트·허용 헤더 조합별 수신을 단언한다. 별도로 지정한 token_env가 비면 표준 자격이 있어도 그 연결 요청 0이다. 각 종류의 전후 자료를 구별해 저장 키와 실제 속성값을 비교한다. MR 전용 ref 창에서 한 종류씩 거부하면 그 종류의 이전 행과 나머지 셋의 새 행이어야 한다. 일반 브랜치·비어 있지 않은 SHA 창에서 열린 MR 조회를 거부하면 MR·실행은 이전 행, 이슈·프로젝트는 새 행이다. 두 경우 모두 partial·종료 0, 네 종류 전부 거부하면 failed·종료 2를 각각 단언한다.

  명시/전체 sync와 주입형 sync_paths에서 이름 있는 경로 오류를 격리하고 정상 경로를 처리한다. 기본 공통 연결 생성 오류(N1)는 기존 종료 1을 유지한다. 규칙만 맞은 메모리 경로는 요청·상태 쓰기 0, 수동 repos 항목이 있으면 저장소에 .ledger/를 만들지 않고 등록한다. 시험이 10a의 구현 오류를 드러내면 원인 작업에서 수정하고 새 HEAD로 두 작업의 검증을 반복한다.

- [ ] **Step 4. Step 2의 정상 명령을 실행한다.** `OK`와 공통 확인 G의 전체 시험·동결 검사를 확인한다.
- [ ] **Step 5. 해당 파일을 커밋하고 정적 검사를 실행한다.**

```bash
git add -- tests/test_hubcli.py tests/test_hubsync.py tests/gitlab_fake.py
git commit -m "test(hub): GitLab 자격 격리와 부분 실패 검증"
bash scripts/ci-local.sh lint
```

### Task 11: Plane 초기화에서 GitLab 저장소 종류를 기록한다

**Files:**

- Modify: `L/cli.py`, `L/flows.py`, `L/settings.py`, `tests/test_profile_cli.py`, `tests/test_flows.py`, `L/config.py`, `tests/test_config.py`, `tests/test_repo_settings.py`
- Test: `tests/test_flows.py`, `tests/test_profile_cli.py`, `tests/test_baseline.py`, `tests/test_config.py`, `tests/test_repo_settings.py`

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

- [ ] **Step 2. `ut tests.test_flows tests.test_profile_cli tests.test_baseline tests.test_config tests.test_repo_settings`를 실행해 실패를 확인한다.** 파서가 --forge를 받아들이지 않고 이름 있는 GitLab 초기화는 미지원이다.

- [ ] **Step 3. Plane 초기화에서 GitLab 저장소 종류를 기록한다.**

인자 생략 시 판정한 forge(기본 gitea), 명시하면 그 값. 이름 있는 프로필 kind와 명시 인자 불일치는 연결 생성·쓰기 전 오류 1, agent-memory는 수동 항목 안내 1, Linear 미지원 가드는 보존한다. 원래 Plane 프로젝트·DECISION 생성, rollback, 템플릿·이력·출력, method_version=1을 유지하고 LedgerConfig 생성 시 forge만 넘긴다. 두 독립 임시 저장소에 같은 이름·자료를 써서 바이트·쓰기 순서를 비교한다.

지원된 조합에 한해 GitLab init 가드를 해제한다. test_gitlab_file_init_stops_before_project_creation의 과거 미지원 기대를 이름 있는 Plane+GitLab 성공으로 대체한다. 10a의 설정 시험에서도 GitLab init 거부를 허용으로 바꾸고 Linear 거부를 유지한다. 별도 충돌·이미 초기화된 파일·잘못된 인자 시험에서 새 Plane 프로젝트·파일 쓰기 0을 확인한다. gitlab 자격 없이도 초기화할 수 있다.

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
    tests/test_config.py \
    tests/test_repo_settings.py
git commit -m "feat(init): 저장소 초기화에 forge 선택 추가"
bash scripts/ci-local.sh lint
```

### Task 12: 선택적 사용자 설정과 SessionStart 자동 동기화를 연결한다

**Files:**

- Modify: `P/.claude-plugin/plugin.json`, `P/hooks/session_start.py`, `tests/test_layout.py`, `tests/test_hooks.py`
- Test: `tests/test_layout.py`, `tests/test_hooks.py`

**Interfaces:**

- Consumes: 작업 6의 connection_env·forge_credentials, 작업 10a·10b의 sync --repo, _last_sync_start·build_exports·child_env_with_options
- Produces: gitlab_url·gitlab_token → FORGE_LEDGER_GITLAB_URL·FORGE_LEDGER_GITLAB_TOKEN. 기존 maybe_refresh·build_exports 서명 유지.

- [ ] **Step 1. `test_gitlab_option_export_and_profile_refresh`의 실패 단언을 작성한다.**

```python
self.assertIs(uc['gitlab_token']['sensitive'], True)
optional_names = (
    'plane_url', 'plane_api_key', 'plane_mcp_url', 'gitea_url', 'gitea_token', 'gitlab_url', 'gitlab_token',
)
for name in optional_names:
    self.assertFalse(uc[name].get('required', False))
self.assertEqual(child['FORGE_LEDGER_GITLAB_URL'], fake.base_url)
self.assertEqual((selected_started, missing_named_started, fresh_started), (True, False, False))
```

- [ ] **Step 2. `ut tests.test_layout tests.test_hooks`를 실행해 실패를 확인한다.** 새 설정 키가 없고 _refresh_prepared가 GitLab이면 중단한다.

- [ ] **Step 3. 선택적 사용자 설정과 SessionStart 자동 동기화를 연결한다.**

plane_url·plane_api_key·plane_mcp_url·gitea_url·gitea_token의 required 해제, GitLab 두 키는 선택, gitlab_token만 민감값으로 지정한다. `tests/test_layout.py`의 `test_plugin_manifest_user_config`에서 정확한 기존 키 집합에 GitLab 두 키를 더하고, Gitea 두 키의 필수 단언을 위 일곱 키의 선택 단언으로 교체한다. 기존 민감값 표시·기본값·키별 형식 단언은 유지한다. CLAUDE_PLUGIN_OPTION_GITLAB_URL과 CLAUDE_PLUGIN_OPTION_GITLAB_TOKEN을 대응표에 더하고 build_exports의 셸 인용·자식 환경 전달·stdout/stderr/argv 비노출을 단언한다.

_TOKEN_KEYS의 위치 인덱스 대신 선택한 tracker·forge 연결의 토큰으로 판단한다. Plane 토큰 없이도 선택 GitLab 토큰이면 시작, 이름 있는 토큰 누락에 Gitea·표준 GitLab 토큰만 있으면 시작 0건. 600초 경계·등록 전·auto_sync off·메모리 rule-only·프로필 오류·기본 Gitea 프로젝트 없음 유지. 실제 spawn은 시험 대역으로 수와 인자만 관찰한다. 환경 내보내기는 요약 off에도 수행하고 log sync는 원래 표준 Plane 목적지를 쓴다.

번들 .mcp.json은 plane_mcp_url·plane_api_key·plane_workspace를 참조한다. layout 시험은 세 참조와 키의 선택 여부를 확인한다. 실제 로드·명령 목록·훅·번들 진단은 작업 15의 C1 두 회차(Plane 전부 빈 GitLab 전용, URL만 있고 키가 빈 구성)에서 확인한다.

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

- Consumes: 작업 6·10a·10b·11~13, 공식 문서 표, 설계 11.1. 기존 profiles.md의 첫 YAML 예시는 계약 시험 자료.
- Produces: 설치 루트 기준 docs/gitlab.md와 연결된 profiles.md. GitLab용 이름 있는 예시는 repo-ledger·Plane+GitLab.

- [ ] **Step 1. `test_gitlab_guide_profile_is_loadable`의 실패 단언을 작성한다.**

```python
self.assertEqual((p.storage,p.tracker_conn.kind,p.forge_conn.kind), ('repo-ledger','plane','gitlab'))
self.assertEqual(p.forge_conn.token_env, 'SAMPLE_GITLAB_READ')
self.assertIn('read_api', guide)
self.assertIn('ledger sync', guide)
for needle in ('모든 컴퓨터', '상대 HOME', 'hub.sqlite3', '여러 그룹'):
    self.assertIn(needle, guide)
```

- [ ] **Step 2. `ut tests.test_skill tests.contract.test_record_commands`를 실행해 실패를 확인한다.** 새 사용자 문서가 없다.

- [ ] **Step 3. 토큰 발급과 두 가지 연결 절차를 배포 문서에 싣는다.**

문서 예시를 실제 load_profiles로 읽고 임시 경로에서 profile show 결과를 검사한다. 직접 설치 Free는 프로젝트 Settings → Access tokens에서 Maintainer/Owner가 프로젝트 토큰 발급, 같은 그룹 여러 개면 Owner의 그룹 토큰, 역할 Reporter, read_api만, 정책상 365일 이내·만료 전 Rotate. GitLab.com Free는 필요한 경우 해당 비공개 프로젝트를 볼 수 있는 사용자의 개인 read_api 토큰을 사용하며 권한 범위 차이를 알린다. 직접 설치에서 여러 그룹에 걸친 저장소를 한 자격으로 읽으려면 개인 read_api 토큰을 쓸 수 있으나 그 사용자가 접근하는 모든 프로젝트가 읽기 범위에 들어간다고 안내한다. 생성 제한 시 관리자에게 문의한다. 기본 환경·userConfig·이름 있는 url+token_env의 설정 위치, 프로필 파일에는 변수 이름만 기록, 일반 터미널과 세션 환경 차이, init --forge gitlab의 Plane 쓰기와 기존 프로젝트에 수동 로컬 설정하는 방법, profile show → sync → status를 구분한다.

본문에는 프로젝트 경로 인코딩, 리뷰 수의 초안 제외, 최근 50건, 태그·MR 대체 규칙과 실제 서버 버전별 한계, GET /user 비필수, 기본 MCP 이름/추가 패턴과 손상된 프로필의 한계, 사용자 지정 토큰 접두는 기존 비밀값 패턴으로 검출되지 않을 수 있음을 적는다. profiles.md의 옛 GitLab 종료 5 설명을 수정하고 첫 YAML 예시·수동 repos 안내는 보존한다. GitLab 설정을 기록하기 전에 **그 저장소를 쓰는 모든 컴퓨터**의 설치 플러그인을 GitLab 지원 빌드로 먼저 갱신하도록 안내한다. 기존 0.2.0과 구별되는 배포는 후속 작업이다. 배포 담당자가 본체·플러그인 manifest·마켓플레이스 항목 버전을 함께 올리고 설치본을 확인한다. 작업 1의 허용 변화도 사용자 문서에 한 줄 싣는다. “상대 HOME이면 프로필 파일이 없어도 설정 오류 1로 멈춥니다. HOME에 절대 경로를 지정하세요.”

단일 경로·명시 forge의 자동 역할 전환과 그 밖의 충돌 복구를 설명한다. 먼저 같은 저장소를 가리키는 모든 복제본의 원격·forge 설정을 바로잡는다. 동명인 별도 서버는 전용 상태 폴더를 분리한다. 기존 허브를 다시 만들 때는 대시보드·자동 대조를 중단한 후 상태 폴더의 허브 DB `hub.sqlite3`와 존재하는 SQLite 보조 파일을 같은 백업 위치로 옮기고 `hub-repos.json`은 보존한다. 전체 `sync` 후 저장소와 수치를 확인한다. 개인 일지·프로필 파일은 옮기지 않는다. 이 절은 구현 시 쓸 안내이며 실측에서 사용자의 운영 DB를 변경하지 않는다.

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

- Consumes: 작업 14까지 검토한 HEAD, 읽기 가능한 비공개 저장소 한 곳과 사용자가 제공하는 같은 권한의 화면 집계표, 기존 Plane 프로젝트의 읽기 연결. 저장소와 토큰은 아직 전달받지 않았다.
- Produces: 완료 조건 4의 대조 결과, 서버 종류·버전, G1~G3·V5~V7·C1별 관찰·제한과 검증한 해시.

- [ ] **Step 1. 시험 자료를 준비한다.** 사용자가 접근을 허용한 저장소·Reporter 역할·`read_api` 범위의 자격을 메인이 비공개로 받는다. 사용자는 ‘사용자가 준비할 것’ 양식으로 웹 화면 수치를 제공한다. 메인은 같은 프로젝트·권한·시간 창인지 확인한다. 시험용 HEAD의 `plugins/forge-ledger/scripts/ledger.py` 절대 경로를 셸 변수 `runner`에 보관하고 아래 실행 형식을 쓴다. 15·16의 임시 Python 도구에도 같은 `runner` 경로를 인자로 전달한다. 셸 추적을 끈다. 표준 변수 이름은 `FORGE_LEDGER_GITLAB_URL`, `FORGE_LEDGER_GITLAB_TOKEN`, `FORGE_LEDGER_PLANE_URL`, `FORGE_LEDGER_PLANE_WORKSPACE`, `FORGE_LEDGER_PLANE_TOKEN`이다. 이미 승인된 시험 연결에서만 환경으로 주입한다. 비밀값을 인자·셸 이력·보고에 남기지 않는다.

```bash
umask 077
trial=$(mktemp -d)
export FORGE_LEDGER_PROFILES_FILE="$trial/profiles.yml"
export FORGE_LEDGER_STATE_DIR="$trial/state"
ledger() { python3 "$runner" "$@"; }
```

`$trial/repo`에 둘 클론은 메인이 승인된 시험 저장소의 기존 로컬 복제본에서 만든다. 로컬 복제로 생긴 origin 대신 권한을 받은 원래 원격을 로컬 git 설정에 지정한다(토큰 없는 원격). 기존 설정이 없는 시험 사본에 `method_version: 1`, `forge: gitlab`, `plane.workspace`와 기존 프로젝트의 `projects[].key/title/default`만 담은 임시 `.ledger/ledger.yml`을 작성한다. 기본 회차는 프로필 파일을 만들지 않는다. 실측에서는 Plane 프로젝트를 생성하는 `init`을 실행하지 않는다. 모든 명령에 같은 복제 경로를 사용한다.

- [ ] **Step 2. 기본 연결을 확인한다.** `ledger profile show --repo "$trial/repo"`에서 default·repo-ledger·plane·gitlab을 확인한다. `ledger sync --repo "$trial/repo"` 종료 0, gitlab·plane 각각 ok여야 한다. `ledger status --json`과 로컬 대시보드의 요약·상태·카드를 확인한다. 대시보드는 기본 루프백에서 실행하고 검증 후 프로세스를 종료한다. 기록에는 명령·종료·개수만 옮긴다. 실제 주소가 보이는 결과·접속 링크·화면 캡처를 첨부하지 않는다.
- [ ] **Step 3. 같은 시점의 자료를 대조한다.** 사용자가 준 직전·직후 표와 메인의 조회 시각을 대조한다. 원천이 바뀌면 사용자 화면과 허브를 함께 다시 수집한다. 이슈 API에는 `state=opened`와 `scope=all`로 범위를 잡고 `issue_type`·`confidential`은 생략한다. 임시 도구는 `Path(runner).resolve().parents[1]`를 `sys.path` 맨 앞에 넣고 `ledger.gitlab.__file__`이 그 루트의 `ledger/gitlab.py`인지 대조한다. 그 모듈에서 `GitLabClient`와 `GitLabSettings`를 가져와 `client = GitLabClient(GitLabSettings.from_env(env))`로 연결한다. 같은 임시 프로세스에서 `urllib.request.OpenerDirector.open`을 감싸 `get_repo`, `list_open_issues`, `list_open_pulls`, `list_runs`를 호출한다. 각 호출의 원래 응답과 자연 발생한 `HTTPError`에서 `X-Next-Page`, `Link`, 속도 제한 헤더와 `Retry-After`의 존재 여부만 기록한다. 응답은 그대로 반환하고 예외는 다시 올리며 관찰 후 원래 메서드를 복원한다. 인코딩한 프로젝트 이슈 경로와 위 조회 조건을 `client._pages(path, query)`에 넘겨 같은 리다이렉트 거부 정책으로 모든 쪽을 읽는다. 응답은 메모리에서 집계하고 전체·`issue_type`별·보이는 비밀 이슈 건수만 출력한다. 표준 출력과 표준 오류에 응답 본문·주소·토큰을 내보내지 않는다. 비교 스크립트와 필요한 임시 파일은 이번 시험 폴더 `$trial` 안에 둔다. 중립 IssueInfo나 DB 스키마에 필드를 더하지 않는다. 권한이 같은 사용자의 필터 없는 Open 총수·유형별 수·비밀 부분집합을 각각 비교한다. 유형 필터가 고정된 화면·다른 권한이라면 불일치 원인과 미관찰을 남긴다. SQLite의 `HubStore.entities(repo_id,"issue"/"pull")` 열린 행을 UI의 모든 열린 이슈·MR 수와 비교한다. `status --json`의 open_issues는 전체 열린 이슈, review_prs.count는 초안을 제외한 열린 MR로 비교한다. 메인은 사용자가 표에 적은 최근 50건의 대상별 최신 완료 결과에서 실패 기여를 합산해 ci_failures와 비교한다. 저장소에 실제 실패가 있으면 MR 실패와 기본 브랜치 실패 각각의 기여를 확인한다. 실패·하위 그룹·태그·여러 쪽 표본이 없으면 ‘대상 자료 없음, 작업 3~5·7에서 가짜로 검증’으로 기록한다. 실제 실패 사례를 만들기 위한 push나 원격 변경은 하지 않는다.
- [ ] **Step 4. 서버별 확인표를 작성한다.** G1은 관찰한 status/source/ref 종류, G2는 프로젝트·이슈·MR·파이프라인 필드와 태그·head·시각의 존재 여부, G3는 GitLab 응답 수신 시점에 `X-Next-Page`, `Link`, 속도 제한 헤더와 `Retry-After`의 존재 여부만 기록한다. 원시 헤더값을 보관하거나 429를 유발하지 않는다. V5는 부여받은 역할에서 프로젝트 조회 성공 여부(최소 역할 실험과 구분), V6은 별도 `whoami()`의 성공/실패만, V7은 읽을 수 있는 파이프라인 가시성 설정·기본값 근거를 기록한다. 배포 종류와 버전은 사용자가 도움말 또는 관리자 표시에서 읽어 준 값과 근거 화면 이름을 기록한다. 보이지 않는 값은 ‘관찰 불가’로 남긴다. C1은 해당 HEAD의 격리된 실제 Claude Code 세션을 두 번 새로 연다. 첫 회는 GitLab만 설정하고 모든 Plane 설정을 비운다. 둘째 회는 Plane 설정 중 `plane_mcp_url`만 시험용 URL로 주고 `plane_api_key`는 빈 값이다. 두 회차 모두 `plane_workspace`를 포함한 실제 옵션의 빈 값·기본값 적용 여부를 값 출력 없이 기록한다. 기존 사용자 설정이 주입되지 않게 하고 제품이 기본 workspace를 강제하면 관찰된 차이를 명시한다. 각 세션을 열 때 사용자가 신뢰 창을, 시험 명령 실행 시 해당 권한 창을 처리한다. 메인은 설정 조합별 플러그인 로드·명령 목록·훅 실행·번들 MCP 진단을 각각 확인한다. 로드가 깨지면 빈 값과 현상을 기록하고 번들 제거/별도 등록에 따른 Plane 사용자 영향은 설계 10절대로 사용자 판단에 맡긴다. 회사 환경 G4~G6은 이 시험의 대상 밖이다.
- [ ] **Step 5. 공통 확인 G를 실행한다.** 개수 일치·불일치와 관찰 범위를 해시에 연결한다. 입력 미제공은 ‘미실행’으로 남긴다. 성공으로 집계하지 않는다. 작업 16에는 수치·조건과 시험 사본만 이어 주고, 실패/중단 시 이번 회차 전용 자격 환경을 해제하고 생성한 임시 자료를 정리한다.

### Task 16: [메인 실행] 이름 있는 연결의 결과와 토큰 목적지를 확인한다

**Files:** 저장소 변경 없음. 메인의 전용 프로필 파일과 새로운 임시 상태 폴더.

**Interfaces:**

- Consumes: 작업 15의 비공개 프로젝트·같은 시점의 기준 수치, 같은 읽기 범위의 자격, 작업 2·3·6·10a·10b의 별도 가짜 수신지 미호출 시험.
- Produces: 완료 조건 5의 프로필 선택·수치 동등성·목적지 확인 결과.

- [ ] **Step 1. 새 상태 폴더로 분리한다.** 작업 15의 시험 사본을 계속 쓰고 절대 `FORGE_LEDGER_PROFILES_FILE`에 이름 있는 프로필에 필수인 `storage: repo-ledger`, `worklog: off`를 명시한다. `tracker.kind=plane`, `forge.kind=gitlab`, `forge.url`에 승인받은 주소, `forge.token_env`에 `SAMPLE_GITLAB_READ`, `rules[].path`에 시험 저장소 절대 경로, `profile`에 같은 프로필 이름을 지정한다. 승인된 토큰 값을 자식 환경의 `SAMPLE_GITLAB_READ`에 비공개로 주입한 뒤 표준 GitLab URL·토큰을 제거한다. 값은 출력하지 않고 기존 Plane 연결은 같은 권한을 유지한다. 새 상태 폴더는 비워 과거 캐시로 성공할 가능성을 없앤다.
- [ ] **Step 2. 전송 경계에서 목적지를 검사한다.** 새 임시 Python 프로세스에서 `Path(runner).resolve().parents[1]`를 `sys.path` 맨 앞에 넣고 `ledger.cli`·`ledger.gitlab`의 `__file__`을 해당 커밋의 두 파일과 대조한다. 여기서 `urllib.request.OpenerDirector.open`을 감싼 뒤 동일 프로세스에서 `ledger.cli.main`을 호출한다. `Request`에 대소문자 무시 `PRIVATE-TOKEN` 헤더가 있을 때만 검사한다. 설정한 기본 주소와 요청의 (scheme, hostname, 유효 port) 및 설치 경로+`/api/v4/` 경계를 비교하고 다른 목적지는 **전송 전에** 거부한다. 요청 측은 일치·불일치 횟수만, 응답 측은 작업 15 Step 3과 같은 방법으로 위 네 조회(`get_repo`, `list_open_issues`, `list_open_pulls`, `list_runs`)의 정상 응답·`HTTPError`에서 다음 쪽·속도 제한 헤더의 존재 여부만 기록한다. 헤더값·경로·주소는 기록하지 않는다. 정상 요청은 원래 opener로 보내고 시험 후 원복한다. 작업 2·3의 두 가짜 서버 시험이 목적지 차단기 없이 통과한 결과도 함께 남긴다.
- [ ] **Step 3. 새 상태에서 실측한다.** `ledger profile show --repo "$trial/repo"`에서 이름 있는 프로필·규칙 선택·GitLab을 확인한다. Step 2 실행기로 `sync --repo "$trial/repo"`, 이어 `status --json`을 실행한다. 새 상태 폴더의 `HubStore.find_repo_by_path`로 시험 사본의 행 번호를 얻고 `len(store.entities(repo_id, 'pull'))`을 초안 포함 총수로, `review_prs.count`를 리뷰 수로 각각 비교한다. 일치 요청 > 0, 불일치 0, 종료 0, gitlab·plane 정상, 열린 이슈·전체 열린 MR·리뷰 대기 MR·CI 실패가 작업 15와 각각 일치해야 한다. 비교 자료는 사용자가 작업 16에서도 같은 양식으로 제공한다. 두 회차 사이 원천이 바뀌면 같은 구간에서 두 회차를 다시 측정한다. `SAMPLE_GITLAB_READ`를 제거한 별도 회차는 GitLab 요청 0·no_token인지 확인한다.
- [ ] **Step 4. 공통 확인 G를 실행한다.** 해시·기본/이름 있는 두 회차·자격 누락 회차의 결과를 기록한다. 개수나 목적지 불일치는 해당 구현 작업에서 재현하고 수정한 새 HEAD에서 메인 실측을 반복한다.
- [ ] **Step 5. 정리한다.** 대시보드와 시험 세션을 종료하고 전용 환경 변수를 해제한다. 이번에 만든 로컬 사본·프로필·상태 폴더·임시 실행기만 정리하고 임시 경로 부재를 확인한다. 실서버의 항목은 읽기만 수행한다.

### Task 17: [메인 실행] Plane+Gitea 실서버 회귀와 일곱 검사를 마친다

**Files:** 저장소 변경 없음. 메인이 2단계 기준과 구현 HEAD에 같은 읽기 자료를 제공한다. 최종 HEAD로 기존 Plane 시험 프로젝트의 전용 항목과 표준 일지 대상에 쓰기 실측을 한다.

**Interfaces:**

- Consumes: `3ce6a3e`와 최종 HEAD, 검증된 Plane·Gitea 시험 연결, 작업 15·16 결과.
- Produces: 완료 조건 6의 동결·미대응·실측 결과, 최종 해시의 일곱 검사 판정.

- [ ] **Step 1. 이전 버전과 같은 초기 상태를 만든다.** 두 커밋의 플러그인을 별도 로컬 사본에서 사용한다. 같은 Plane+Gitea 시험 저장소·권한·날짜 구간, 절대 임시 HOME 또는 프로필 파일과 비어 있는 독립 상태 폴더 둘을 준비한다. 기존 자격 이름은 `FORGE_LEDGER_GITEA_URL`, `FORGE_LEDGER_GITEA_TOKEN`, `FORGE_LEDGER_PLANE_URL`, `FORGE_LEDGER_PLANE_WORKSPACE`, `FORGE_LEDGER_PLANE_TOKEN`이다. 양쪽 환경의 `FORGE_LEDGER_WORKLOG_PROJECT`에 승인된 기존 일지 프로젝트 키를 지정한다. 사용자의 일반 허브·일지 대기를 건드리지 않는다.
- [ ] **Step 2. 읽기 회귀를 비교한다.** 각각 같은 로컬 저장소에서 `next`, `log show --all --from <시작일> --to <끝일>`, `sync --repo <시험 경로>`, `status --json`을 실행한다. 종료 코드·표시 문구·소스 키·프로젝트/이슈/리뷰/실패 집계·권한 범위를 비교한다. 호출 수는 두 `sync`의 표준 오류 JSON 사건에 실제로 기록된 소스별 `api_calls`만 비교한다. `next`와 `log show`의 종료·내용은 비교하며 호출 수를 추정하지 않는다. 원천 시각과 식별자는 로컬 비교에만 사용한다. `generated_at`, `last_ok_at`, `last_sync_at`, 실행 소요와 경과 시간만 같은 규칙으로 정규화한다. 전후 원천 버전이나 날짜 경계가 바뀐 회차는 제외하고 재실행한다. 쓰기 실측은 읽기 비교가 끝난 후 시작한다.
- [ ] **Step 3. 최종 HEAD로 Plane 쓰기 한 주기를 실측한다.** 첫 쓰기 전에 최종 환경에서 표준 Plane 주소·작업 공간과 `FORGE_LEDGER_WORKLOG_PROJECT`가 가리키는 기존 프로젝트를 읽기 조회해 승인된 일지 대상과 대조한다. 일치할 때만 진행하고 값은 기록하지 않는다. 커밋이 있는 시험용 로컬 복제본에서 메인이 기존 Plane 시험 프로젝트의 착수 가능한 전용 항목을 사용한다. `work start <코드>` → `work note <코드> --did 점검 --next 검증` → 검증 명령 실행 후 `work verify <코드> --cmd <실행한 명령> --exit <종료 코드>` → `work end <코드> --done --result 완료`를 한 번씩 실행한다. 각 종료 0, 상태·담당자 전이, 착수·인계·검증·종료 댓글을 실제 항목에서 확인한다. 같은 격리 상태에서 `log add "3단계 회귀 점검" --item <코드>` → `log sync` → `log show`로 같은 일지가 정확히 한 번 원격에 남고 로컬 미전송 0건인지 확인한다. add가 즉시 전송했다면 sync의 추가 전송은 0건이어야 한다. 재시도 전 항목 상태·댓글·일지 ID를 확인해 중복 작성을 피한다. 시험 항목과 댓글은 기존 Plane 시험 프로젝트에, 일지는 지정된 기존 Plane 일지 프로젝트에 남기고 별칭·종류·건수만 보고한다.
- [ ] **Step 4. 동결 증거를 확인한다.** `ut tests.test_baseline tests.test_unmatched_baseline tests.contract.test_gitea_contract tests.contract.test_gitlab_contract`가 `OK`여야 한다. 공통 확인 G의 전체 시험·세 diff와 커밋 뒤 lint, `python3 ci/scan_exposure.py --range 3ce6a3e..HEAD`의 `노출 없음`을 기록한다.
- [ ] **Step 5. 전체 CI를 실행한다.** `bash scripts/ci-local.sh all` → `lint test secrets sast deps matrix install` **7/7**, 종료 0. 실측·가짜 시험·CI 각각의 해시를 맞춘다. 실패하면 해당 작업에서 수정하고 새 HEAD에서 G·all과 영향을 받은 실측을 재실행한다. 최종 해시의 실측 증거가 빠지면 그 회차를 다시 실행한다.
- [ ] **Step 6. 완료 판정을 남긴다.** 독립 사본·임시 상태를 정리하고 1~6 각각에 해시·건수·판정·가짜로만 확인한 사례를 적는다. 자격이 없거나 메인 회차가 남아 있으면 구현 시험과 실서버 판정을 구분해 보고한다. 실서버 결과를 추정해 단계를 닫지 않는다.
