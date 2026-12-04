# Linear·GitLab 연결 설계

- 작성일: 2026-12-01
- 상태: 승인(2026-12-01, 사용자). 1차 수정에서 사용자 답을 반영했고, 승인과 함께 D82를 더했다
- 구현 계획: `../plans/2026-12-01-stage1-neutral-adapters.md`(1단계). 2~4단계 계획은 앞 단계가 병합된 뒤 따로 쓴다
- 앞선 설계: `2026-11-25-hub-skeleton-design.md`(D22~D29), `2026-11-26-pmt-migration-design.md`(D30~D36), `2026-11-26-worklog-design.md`(D37~D39)
- 코드 기준: `master` `a7bb453`. 이 문서의 `파일:줄`은 모두 이 커밋이다.

표기

- 경로 약칭: `L/` = `forge-ledger/plugins/forge-ledger/ledger/`, `P/` = `forge-ledger/plugins/forge-ledger/`, `T/` = `forge-ledger/tests/`, `F/` = `forge-ledger/`
- **[실서버 확인 필요]**: 공식 문서로 확인하지 못했거나 실제 서버에서 돌려 보지 않은 사실. 10절의 번호를 함께 적는다(Claude Code의 동작 항목에도 같은 표시를 쓴다). Linear·GitLab에 대한 호출은 아직 한 번도 하지 않았으므로, 공식 문서로 확인한 사실도 실제 동작은 구현 단계에서 점검한다.
- 외부 API 근거: `LD` = https://linear.app/developers , `GD` = https://docs.gitlab.com . `스키마 L숫자`는 Linear 공식 저장소 GraphQL 스키마의 줄 번호다. 표와 괄호에 `L숫자`(세 자리 이상)만 적은 것도 같다(https://github.com/linear/linear/blob/31f4dd9db7020b6c6a472b7cdf58be900115a02d/packages/sdk/src/schema.graphql). 공식 문서는 2026-12-01에 읽었다.

## 1. 의도와 이유

forge-ledger는 작업을 PM 도구와 git에 남겨, 컴퓨터나 작업자가 바뀌어도 이어받게 하는 Claude Code 플러그인이다. `ledger` CLI(Python 표준 라이브러리), 훅 세 개, 로컬 SQLite 허브와 대시보드로 되어 있다. 지금 PM 도구는 Plane, 코드 저장소는 Gitea만 지원한다.

| 명령 | 하는 일 | 원격 |
|---|---|---|
| `work start·note·verify·end` | 작업 항목의 상태·담당자·라벨을 바꾸고 인계·검증을 댓글로 남긴다. 점유 여부도 댓글에서 읽는다 | PM 쓰기 |
| `next` | 점유 중인 일, 착수 가능한 일, 최근 결정·사실. SessionStart 요약에 쓴다 | PM 읽기 |
| `log add·sync·show·init` | 사람·날짜 단위 작업 일지 | PM 쓰기 |
| `sync·status·dashboard` | 저장소와 PM 상태를 로컬 허브에 모아 보여 준다 | PM·저장소 읽기 |
| `init`, `plan`, `decide`, `migrate` | 계획서 항목, 결정 기록, PMT 이전 | PM 쓰기 |
| `fact` | `.ledger/facts.md`에 사실 추가 | 없음 |

회사는 Linear(구매, 클라우드)와 GitLab 무료판(직접 설치)을 쓴다. 목표는 forge-ledger로 **회사 도구 위에서 작업을 이어받게** 하는 것이다. 한 컴퓨터에서 개인 저장소(Plane·Gitea)와 회사 저장소를 함께 쓴다. 회사 저장소에는 forge-ledger 파일(`.ledger/`)을 커밋하지 않고, 결정·사실·작업 일지는 **사내 메모리 플러그인**(회사에서 AI의 작업 기록을 저장하고 검색하는 도구. MCP로 연결한다)에 남긴다. 이 플러그인의 이름·주소·도구 이름은 이 공개 저장소에 적지 않는다.

D25는 "골격은 Plane과 Gitea만 구현하고, 다른 서비스는 연결 규격만 정의하고 배포 전에 연결·시험한다"고 정했다(`2026-11-25-hub-skeleton-design.md:19`, `F/.ledger/history.md:28`). 이 설계가 그 연결 작업이다. 지금 코드는 "규격만 지키면 된다"는 상태가 아니다.

- 허브 읽기 규격(`ForgeAdapter`, `PmAdapter`)은 중립 데이터를 돌려준다(`L/adapters.py:23-102`). 다만 저장소 원격 해석, 오류 분류, 소스 이름, DB 열이 Gitea·Plane에 묶여 있다(`L/hubsync.py:44-50, 69-90, 149-154`, `L/hubstore.py:39`).
- `WorkTracker`는 "도구가 준 딕셔너리 그대로"가 규격이다(`L/adapters.py:105-130`, 106). 그래서 `comment_html`, `sequence_id`, `external_source`, `description_html`, Plane 상태 그룹이 공통 코드에 있다(`L/work.py:78-98, 158-182, 418-449`).
- `plan`·`decide`·`migrate`에는 공통 규격이 없고 Plane 클라이언트 규격 `PlaneLike`(20개 메서드)에 직접 의존한다(`L/plane.py:113-179`).
- 명령줄·작업 일지·허브가 `Plane*` 예외로 종료 코드와 오프라인 처리를 정한다(`L/cli.py:338-346`, `L/logcli.py:57-69, 119-127`). 새 어댑터의 예외는 여기에 걸리지 않는다.
- 저장 위치도 고정돼 있다. `.ledger/` 경로를 명령, 훅, 허브가 각자 만든다(6.9절). 연결 정보는 도구마다 환경 변수 한 벌뿐이다.

## 2. 목표 · 비목표 · 반목표

목표

- Linear를 쓰는 저장소에서 `work start·note·verify·end`, `next`, 허브 읽기(`sync`·`status`·대시보드)가 동작한다(범위 B).
- GitLab 저장소의 허브 읽기가 동작한다: 저장소 정보, 열린 이슈, 열린 MR, 파이프라인.
- 추적 도구와 저장소를 따로 고른다. Plane+Gitea, Plane+GitLab, Linear+Gitea, Linear+GitLab 네 조합이 모두 된다.
- 한 컴퓨터에 개인과 회사의 연결을 함께 두고, 저장소마다 **프로필**이 연결·저장 방식·작업 일지 대상·훅 동작을 정한다.
- 저장 방식 `agent-memory`에서는 저장소 안에 파일을 만들지 않고, forge-ledger가 만든 내용을 AI가 사내 메모리 플러그인에 기록하고 검색으로 읽는다.
- 프로필 설정이 없는 컴퓨터와 대응이 없는 저장소는 지금과 똑같이 동작한다. 이미 쌓인 데이터를 그대로 읽는다.
- 다른 컴퓨터에서 프로필을 만들고 로그인한 뒤 저장소를 클론하고 저장소 항목을 한 번 설정하면(`init --profile`), `ledger next`에 Linear의 같은 남은 일이 나온다. 결정·사실은 사내 메모리 검색으로 찾는다.
- 나중에 Linear의 `plan`·`decide`·`migrate`(범위 C)는 Linear 구현만 더해 만든다. 단 `migrate`의 매니페스트 형식은 예외일 수 있다(6.7절).

비목표

- Linear의 `plan`·`decide`·`migrate` 구현.
- Linear 작업 일지 어댑터. 개인 일지는 Plane, 회사 일지는 사내 메모리라 지금은 쓸 곳이 없다. 필요해지면 같은 규격(`WorklogStore`)으로 더한다.
- Linear 로그인의 `localhost` 콜백 대기와 개인 API 키.
- forge-ledger가 사내 메모리 서버를 직접 부르는 것. AI가 저장했는지 forge-ledger가 확인하는 것.
- GitLab 쓰기(MR 생성·병합, 커밋 상태, 보호 규칙). 지금 Gitea 쪽도 읽기만 한다(`L/gitea.py:262-285`).
- GitHub.
- 팀별 상태 선택 설정(같은 종류의 상태가 여러 개일 때 고르는 규칙을 바꾸는 설정).
- `history.md`의 헤더 문구와 기존 `plane:` 참조 형식 변경.
- Linear MCP 서버를 플러그인에 넣는 것.

반목표 (기술적으로 돌아가도 실패로 본다)

- Plane·Gitea 사용자에게 명령 출력, 종료 코드, Plane에 쓰는 내용, `ledger.yml` 모양이 달라진다. 허용하는 변화는 9절 1단계에 적은 것뿐이다.
- 이미 Plane에 있는 HTML(이전된 204건, 작업 일지 댓글, 작업 댓글)을 읽지 못하거나, `migrate apply`를 다시 실행했을 때 해시가 달라져 충돌이나 중복이 생긴다.
- 회사 프로필 저장소에서 실행한 `ledger` 명령이나 훅이 남긴 기록이 개인 Plane으로 가거나, 그 저장소 안에 파일이 생긴다.
- 프로필 판정이 모호하거나 설정 파일이 깨졌는데 조용히 기본 프로필로 동작한다.
- `agent-memory`에서 아직 저장되지 않은 내용을 저장된 것처럼 알린다.
- Linear 어댑터가 Plane 모양의 딕셔너리·HTML·`cancelled` 철자를 흉내 내어 공통 코드를 통과한다.
- Linear에서 댓글이 재전송으로 중복되거나, 상태·담당자를 바꾸지 못한 것이 분명한 `start`의 착수 댓글이 아무 알림 없이 남아 다른 곳의 착수를 막는다.
- Linear에서 지원하지 않는 명령이 일부를 쓰고 나서 실패한다.
- 토큰, 인증 코드, 회사 주소, 팀 키, 사내 도구 이름이 이 공개 저장소에 남거나, 토큰·인증 코드가 출력·로그에 남는다.
- 추적 도구에 따라 오프라인일 때의 동작이나 종료 코드가 다르다.

## 3. 제약

- 이 저장소는 공개 저장소다. IP, 접속 주소, 토큰, 계정, 회사 식별 값, 사내 도구 이름은 코드·문서·시험·커밋 메시지에 넣지 않는다. 커밋은 `F/ci/scan_exposure.py`를 통과해야 한다. 회사 값은 사용자 컴퓨터의 프로필 파일에만 있다.
- 외부 패키지를 더하지 않는다. Python 표준 라이브러리만 쓴다. 검사·시험은 Python 3.9(`F/ci/run-checks.sh:30-34`)와 3.10~3.13 매트릭스(`:124`)에서 통과해야 한다. YAML은 지금의 부분 구현(`L/miniyaml.py`)으로 읽는다: 2칸 들여쓰기, `|` 같은 여러 줄 표기와 `{…}` 표기는 없다.
- 잠금은 지금처럼 POSIX(`fcntl`)를 쓴다.
- 허브는 읽기 전용이고, 허브 DB는 다시 만들 수 있는 사본이다(`L/hubstore.py:1`).
- push·배포는 사용자가 명시적으로 요청할 때만 한다.
- 실서버 시험 환경(D69)은 이 개발 VM이다. Linear는 사용자의 개인 작업 공간, GitLab은 사용자가 줄 비공개 저장소 하나를 쓰고, 사용자가 자격을 준 뒤에만 시험한다. **회사 GitLab은 VPN과 지정된 IP에서만 접속되므로 이 서버의 시험 대상이 아니다.** 회사 환경에서만 확인할 수 있는 것은 10절에 따로 표시한다.

### 3.1 깨면 안 되는 저장 데이터

| 데이터 | 형식을 정하는 코드 | 요구 |
|---|---|---|
| `.ledger/ledger.yml` | `L/config.py:9-12, 159-189` | 옛 파일을 그대로 읽는다. Plane+Gitea면 쓰는 결과도 바이트까지 같다 |
| `.ledger/history.md` | `L/history.py:10, 45`, `L/flows.py:324, 426-428` | 헤더 문구를 바꾸면 기존 헤더 줄이 항목으로 읽힌다. `plane:KEY-N@시각`을 계속 읽는다 |
| Plane 작업 댓글 `<p>[착수] …</p>` | `L/work.py:36-41, 78-98, 135-139` | 파싱 결과가 같다 |
| Plane 작업 일지 항목·댓글 | `L/worklog_plane.py:13-57, 81-141` | 원천 표식, 헤더 줄, HTML이 정확히 같아야 읽는 규칙(`:36`), 작성자 확인(`:136`)을 유지한다 |
| 이전된 Plane 항목(`external_source=forge-ledger-pmt`, 첫 줄 `차단: …`) | `L/migrate_apply.py:53, 538-554`, `L/work.py:430-443` | `next`의 차단 판정이 같다 |
| 이전 댓글 표식(`data-fl-key` 속성, 보이는 `fl:` 줄) | `L/migrate_apply.py:56-57, 579-607` | 계속 알아본다 |
| `<slug>.applied.json`의 해시 | `L/migrate_apply.py:47, 557-576, 253-256` | **해시 입력이 바이트까지 같아야 한다.** 달라지면 다시 실행할 때 모두 충돌이 된다 |
| 로컬 작업 일지 `worklog/*.jsonl`, `sent.json` | `L/worklog.py:23-33, 145` | `Entry`에 필드를 더하지 않는다. 옛 플러그인은 모르는 필드가 있는 줄을 손상으로 보고 건너뛴다(`Entry(**…)`) |
| 허브 등록 목록 `hub-repos.json` | `L/hubstore.py:18` | DB를 다시 만들어도 남는다 |

## 4. 접근 방식

| 방식 | 내용 | 장점 | 단점 |
|---|---|---|---|
| 1 전면 공통화 (선택) | `work`, `next`, 작업 일지, 허브 읽기, `plan`, `decide`, `migrate`까지 중립 규격으로 바꾸고 그 위에 Plane·Linear, Gitea·GitLab 어댑터를 둔다 | 의미가 한 곳에 모인다. 도구 응답 형식이 공통 코드로 새지 않는다. 범위 C는 Linear 구현만 더하면 된다 | 변경이 가장 크고 Plane 회귀 위험이 있다. `migrate`(`migrate_apply.py` 1,036줄)는 해시 호환까지 지켜야 한다. `plan`·`decide`·`migrate` 규격은 당분간 구현이 하나뿐이라 두 번째 구현 때 고칠 수 있다 |
| 2 Plane 흉내 | Linear 어댑터가 Plane 모양의 딕셔너리를 돌려준다 | 고칠 파일이 가장 적다 | Plane 키·HTML·상태 그룹 철자가 사실상의 규격이 된다. Markdown을 HTML로 바꿨다가 되돌려야 하고, Linear에 없는 개념(`external_source`, `sequence_id`, module)을 꾸며내야 한다 |
| 3 범위 B만 공통화 | `work`·`next`·작업 일지·허브만 중립화하고 `plan`·`decide`·`migrate`는 `PlaneLike`에 둔다 | 변경과 위험이 작고 범위 B가 빨리 나온다 | 두 구조가 함께 남는다. 범위 C 때 한 번 더 크게 고쳐야 한다 |

**사용자가 1(전면 공통화)을 골랐다.** 위험은 단계 나누기(9절)로 줄인다. 1단계는 Linear·GitLab 코드 없이 Plane·Gitea만 새 규격으로 옮기고, 동작이 같음을 확인한 뒤에 다음 단계로 간다.

## 5. 결정

| ID | 내용 | 결정 주체 |
|---|---|---|
| D40 | 회사 도구(Linear 클라우드, GitLab 무료판 직접 설치) 위에서 forge-ledger로 작업을 이어받게 한다 | 사용자 결정 |
| D41 | 범위 B: Linear에서 `work start·note·verify·end`, `next`, 허브 읽기(sync·status·대시보드). GitLab은 허브 읽기(저장소, 열린 이슈, 열린 MR, 파이프라인). 처음 범위에 있던 Linear 작업 일지는 회사 일지가 사내 메모리로 가면서(D67) 뺐다(D75) | 사용자 결정 |
| D42 | 방식 1(전면 공통화). `plan`·`decide`·`migrate`까지 중립 규격으로 바꾼다 | 사용자 결정 |
| D43 | Plane·Gitea 환경은 지금과 똑같이 동작한다 | 사용자 결정 |
| D44 | GitLab은 필요한 토큰 권한을 안내하고 사용자가 발급한 토큰으로 연결한다. Linear는 OAuth로 연결한다 | 사용자 결정 |
| D45 | Linear 구현은 범위 B만. `plan`·`decide`·`migrate`는 중립 규격과 Plane 구현까지 만든다. 지원하지 않는 명령은 "지원하지 않음" 오류를 분명한 문구와 종료 코드 5로 낸다 | 설계 판단 |
| D46 | 추적 도구와 저장소 서비스는 서로 독립으로 고른다. 저장 방식이 `repo-ledger`면 `ledger.yml`의 `tracker: plane\|linear`, `forge: gitea\|gitlab`(없으면 plane·gitea), `agent-memory`면 프로필 파일의 저장소 항목이 정한다. `method_version`은 1로 둔다(7.2절) | 설계 판단 |
| D47 | Linear는 작업 공간 1개에 팀 1개를 둔다. **저장소 1개 = Linear Project 1개**다. 작업자는 이슈 작성자로 구별한다. 이전 초안의 "프로젝트 키 = 팀 키, Linear Project는 대응시키지 않음"을 뒤집는다 | 사용자 결정 |
| D48 | 중립 데이터 모델은 HTML·Markdown이 아니라 구조다. 어댑터가 자기 형식으로 그리고 자기가 그린 것을 다시 읽는다. 기존 Plane HTML은 계속 읽는다 | 설계 판단 |
| D49 | 상태 종류는 `backlog, unstarted, started, completed, canceled`. Plane `cancelled`와 Linear `canceled`의 철자 차이는 어댑터가 흡수한다. Linear `triage`→backlog, `duplicate`→canceled로 읽고, 쓸 때는 두 상태를 고르지 않는다 | 설계 판단 |
| D50 | 오류는 도구 중립 예외(인증, 사용 불가, 충돌, 중복, 미지원)로 통일한다. 종료 코드와 오프라인 처리가 도구와 무관하다 | 설계 판단 |
| D51 | **보류.** Linear 원천 표식(외부 ID를 대신하는 방법)은 이번 범위에서 쓰는 곳이 없다. 조사 결과만 남기고, Linear 작업 일지나 범위 C를 만들 때 확정한다(8.6절) | 설계 판단 |
| D52 | Linear에는 조건부 갱신이 없으므로 쓰기 직전에 다시 읽어 `updatedAt`을 비교한다. 남는 경쟁 구간을 받아들인다(6.4절) | 설계 판단 |
| D53 | Linear OAuth는 authorization code + PKCE(S256), `actor=user`. scope는 `read,issues:create,comments:create`로 시작하고, 실서버에서 상태·담당자 변경이 거부되면 `write`로 올린다. client secret은 쓰지도 저장하지도 않는다 | 설계 판단 |
| D54 | `ledger auth linear login\|status\|logout`. logout은 토큰 폐기를 호출한다. 토큰은 상태 폴더에 프로필별로 0600, 갱신은 잠금 + 원자적 저장. 30일 동안 갱신이 없으면 다시 로그인한다 | 설계 판단 |
| D55 | 회사 관리자는 `localhost` 리디렉션을 허용하지 않는다. 로그인은 승인 뒤 **브라우저 주소창의 리디렉션 주소를 붙여 넣는 방식만** 쓴다. 리디렉션 주소는 관리자가 등록한 값을 설정으로 받는다. `localhost` 콜백 대기는 만들지 않고, 개인 API 키를 대체 수단으로 두지 않는다 | 사용자 결정 |
| D56 | Linear OAuth 앱은 회사 작업 공간 관리자가 한 번 등록한다(배포 private). 시험용 개인 작업 공간의 앱은 사용자가 등록한다 | 설계 판단 |
| D57 | GitLab 연결은 기본 프로필이면 `FORGE_LEDGER_GITLAB_URL`·`FORGE_LEDGER_GITLAB_TOKEN`, 이름 있는 프로필이면 그 프로필의 연결 설정이다. 권장 토큰은 프로젝트 액세스 토큰(여러 저장소면 그룹), Reporter, `read_api`, 만료 365일 이내. `GET /user` 실패는 치명 오류가 아니다. 원격 주소는 하위 그룹을 지원한다 | 설계 판단 |
| D58 | 허브의 소스 이름과 DB 열을 도구 중립으로 바꾸고 `SCHEMA_VERSION`을 올린다 | 설계 판단 |
| D59 | Linear 토큰 노출 패턴을 더하고(접두어는 공식 근거 확인 뒤), MCP 비밀값 차단을 서버 여러 개에 맞춘다 | 설계 판단 |
| D60 | 같은 시험 묶음을 FakePlane·FakeLinear, FakeGitea·FakeGitLab에 똑같이 돌리는 계약 시험을 둔다. 두 저장 방식도 같은 규격 위에서 시험한다 | 설계 판단 |
| D61 | 단계: ① 중립 규격 + Plane·Gitea 이전(동작 변화 없음) ② 프로필·저장 방식·훅 정책(기본 프로필은 지금 동작) ③ GitLab 읽기(Plane+GitLab 시험 저장소로 확인) ④ Linear OAuth(붙여 넣기) + 허브 읽기 + `work`·`next` | 설계 판단 |
| D62 | `PlaneClient`와 `PlaneLike`는 Plane 어댑터 **내부**의 원시 클라이언트로 남긴다. 중립 규격은 그 위의 새 어댑터가 구현한다 | 설계 판단 |
| D63 | 회사 연결과 개인 연결을 함께 두고 **저장소마다 프로필을 지정한다.** 작업 일지는 프로필별로 보낸다. 이전 초안의 "사용자 설정 하나로 일지 도구를 고른다"를 대체한다 | 사용자 결정 |
| D64 | 회사 저장소 설정은 `ledger init --profile <이름> --tracker linear --forge gitlab`(4단계)으로 만든다. Linear에는 아무것도 만들지 않는다. `agent-memory`면 로컬 프로필 파일에만 쓰고, `repo-ledger`면 로컬 `.ledger/`를 만든다(7.2절) | 설계 판단 |
| D65 | forge-ledger의 상태 쓰기를 설계대로 허용한다: `end --fail`·`--skip` → Canceled, `started` 종류의 첫 상태 사용, 상태 라벨 자동 생성. 회사에서는 이미 AI가 Linear를 쓰고 있다 | 사용자 결정 |
| D66 | 저장 방식: 개인 프로필은 지금처럼 `.ledger/`를 저장소에 커밋한다. 회사 프로필은 커밋하지 않고, forge-ledger가 내용을 만들면 AI가 사내 메모리 플러그인(MCP 도구)으로 기록하고 검색으로 읽는다. forge-ledger는 그 서버를 직접 부르지 않는다 | 사용자 결정 |
| D67 | 회사 작업 일지는 사내 메모리 플러그인으로만 기록한다. 회사 프로필에서는 forge-ledger의 Stop 일지 요구를 끄고 그 플러그인의 자체 Stop 훅에 맡긴다 | 사용자 결정 |
| D68 | 훅 동작을 프로필마다 정하는 기능을 둔다 | 사용자 결정 |
| D69 | 시험 환경은 이 개발 VM이다. Linear는 사용자의 개인 작업 공간, GitLab은 사용자가 줄 비공개 저장소 하나. 회사 GitLab은 VPN·지정 IP에서만 접속되므로 이 서버의 시험 대상이 아니다 | 사용자 결정 |
| D70 | 프로필 설정은 저장소 밖 사용자 설정 파일에 둔다. 프로필 = 추적 도구 연결, 저장소 서비스 연결, 저장 방식(`repo-ledger`\|`agent-memory`), 작업 일지 대상(`plane`\|`linear`\|`agent-memory`\|`off`), 훅 정책. 저장소 → 프로필은 git 원격의 호스트·경로 패턴이나 로컬 경로 접두어로 대응시킨다. 대응이 없으면 기본 프로필 = 지금 동작(Plane·Gitea, `.ledger/` 커밋)이라 기존 사용자는 아무것도 바꾸지 않아도 된다 | 설계 판단 |
| D71 | `agent-memory` 저장소에는 `.ledger/`가 없다. 그 저장소의 `tracker`·`forge`·Linear Project 같은 설정은 프로필 파일의 저장소별 항목에 둔다(컴퓨터마다 한 번). `ledger.yml`이 없어도 프로필 대응으로 저장소를 발견해 동작한다. 컴퓨터 간 이어받기는 Linear(작업 상태·댓글)와 사내 메모리 검색으로 한다 | 설계 판단 |
| D72 | 사내 메모리 플러그인의 이름, 서버 주소, 도구 이름은 공개 저장소에 넣지 않는다. `agent-memory`는 일반 기능으로 만들고, "기록할 때 AI에게 줄 지시문"과 "찾을 때 AI에게 줄 지시문" 틀을 프로필 파일에서 받는다 | 설계 판단 |
| D73 | `agent-memory`에서 `.ledger/`에 쓰던 동작(`fact add`, 초기화 기록 등)은 파일을 쓰지 않고 기록할 내용과 지시문을 출력한다(훅·스킬이 AI에게 전달). 읽기(`next`의 최근 결정·사실 칸)는 비우고 "사내 메모리에서 찾으라"는 안내 한 줄로 대신한다 | 설계 판단 |
| D74 | 프로필별 훅 정책: SessionStart 요약 켬·끔, 자동 동기화 켬·끔, Stop 일지 요구 `on`\|`off`. PreToolUse 비밀값 검사는 항상 켜며 끄는 설정을 두지 않는다 | 설계 판단 |
| D75 | Linear 작업 일지 어댑터는 이번 범위에서 뺀다. 개인 일지는 Plane, 회사 일지는 사내 메모리라 쓸 곳이 없다. 나중에 필요하면 같은 규격으로 더한다 | 설계 판단 |
| D76 | Linear `next`의 진행 중 칸은 저장소의 Linear Project 안에서 **내가 작성했거나 나에게 배정된** 이슈를 보여 준다. 점유 판정은 지금처럼 담당자로 한다 | 설계 판단 |
| D77 | 일반 터미널용 `ledger` 실행기를 제공한다. `client_id`와 리디렉션 주소는 프로필 또는 명령 인자에서 읽는다. 둘 다 비밀값이 아니다(설정 출처 부분은 D83이 대체한다. 실행기 제공은 유지한다) | 설계 판단 |
| D78 | 조건부 갱신을 검사하는 도구의 `work start`는 방금 쓴 내 착수 댓글을 **빼고** 점유를 다시 판정한다. 거부나 충돌이면 `[착수 취소]`를 남긴다 | 설계 판단 |
| D79 | 프로필 판정은 안전한 쪽으로 실패한다. 설정 파일이 깨졌거나 대응 규칙이 서로 다른 프로필을 가리키면 기본 프로필로 돌아가지 않고 오류다. 토큰 값은 프로필 파일에 두지 않으며, 연결 주소를 지정하면 토큰 환경 변수 이름도 지정해야 한다. 판정 결과를 보는 `ledger profile show`를 둔다 | 설계 판단 |
| D80 | 작업 일지 대상 `plane`은 프로필의 추적 도구 연결과 무관하게 표준 `FORGE_LEDGER_PLANE_*` 연결 하나를 뜻한다. 로컬 대기 기록에 목적지 필드를 더할 수 없기 때문이다(3.1절). `agent-memory`와 `off`는 로컬에도 기록하지 않는다. `linear` 값은 자리만 두고 설정 오류("아직 지원하지 않음")로 낸다 | 설계 판단 |
| D81 | Linear `next`의 착수 가능 칸은 저장소의 Linear Project 안 전부를 보여 준다(작성자·담당자로 거르지 않는다). Plane에서 프로젝트 전체를 보여 주는 것과 같고, 아직 배정되지 않은 일이 숨지 않게 하기 위해서다 | 설계 판단 |
| D82 | 프로필 파일에서 **추가로 비밀값 검사할 MCP 서버 이름 패턴** 목록을 받는다. PreToolUse 비밀값 검사는 기본 대상(`.ledger/` 쓰기, 이름이 맞는 MCP)에 이 목록의 MCP 도구 입력을 더한다. 회사 프로필은 사내 메모리 플러그인의 서버 이름을 여기에 적는다(값은 사용자 컴퓨터에만 있다). 구현은 2단계(프로필)다 | 설계 판단 |
| D83 | Linear 연결 설정은 기본 프로필이면 환경 변수 `FORGE_LEDGER_LINEAR_WORKSPACE`·`FORGE_LEDGER_LINEAR_CLIENT_ID`·`FORGE_LEDGER_LINEAR_REDIRECT_URI`(userConfig `linear_workspace`·`linear_client_id`·`linear_redirect_uri`)에서, 이름 있는 프로필이면 그 프로필의 `tracker` 설정에서 읽는다. 두 출처를 섞지 않는다(D57과 같은 규칙). 세 값은 비밀값이 아니며 userConfig는 `sensitive`도 `required`도 아니고, SessionStart가 다른 값처럼 세션 환경 파일로 내보낸다. `ledger auth linear login`의 `--client-id`·`--redirect-uri`는 이 출처보다 우선한다. 값이 없으면 쓰는 시점에 `설정 없음: <환경 변수>`와 설정 오류(종료 1)를 낸다. `client_id`·`redirect_uri`는 로그인에만, `workspace`는 Linear를 쓰는 모든 명령에 필요하다. 토큰은 OAuth 로그인으로만 받아 상태 폴더에 저장하며 토큰용 환경 변수·userConfig는 두지 않는다(D55 유지. 접근 토큰은 24시간이고 갱신마다 새 쌍이라 고정 값으로 둘 수 없다). Linear API 주소를 바꾸는 설정도 계속 두지 않는다. D77의 설정 출처 부분을 대체하며, 일반 터미널 실행기 제공은 유지한다(2026-12-04) | 사용자 결정 |

앞선 결정과의 관계: D36(동시 착수는 최선 보장), D37·D38(작업 일지의 목적과 기록 경로. 자동 경로는 프로필의 훅 정책을 따른다)은 그대로다. 저장 방식이 `agent-memory`인 프로필에는 D24의 "결정·사실은 git `.ledger/`", D30의 "명령이 git에 직접 쓴다", D39의 "일지의 원천은 Plane"을 적용하지 않는다. 그 프로필에서는 AI가 사내 메모리에 쓴다.

## 6. 중립 규격

여기서는 이름·시그니처·데이터 필드까지만 정한다. 모듈 배치는 12절에 따른다. 원칙은 셋이다.

1. 공통 코드(`work`, `next`, `plan check`, 허브, CLI)는 도구의 응답 딕셔너리, 태그, Markdown, 상태 그룹 문자열, 도구 예외를 알지 못한다.
2. 도구 안의 식별자·수정 시각은 **불투명한 문자열**이다. 공통 코드는 비교와 전달만 한다.
3. 사용자가 쓴 원문(계획서 절 본문)은 어댑터가 **손실 없이 보존**한다. 구조는 읽기용 보기이고, 원문을 구조에서 다시 만들지 않는다.

### 6.1 오류

```
ServiceError(Exception)                 # 도구 요청 실패 일반
  AuthError                             # 인증·권한
  UnavailableError                      # 연결 실패, 재시도 뒤에도 남은 5xx·429
  ConflictError                         # 그사이에 바뀌어 덮어쓰기를 멈춤
  DuplicateError(existing_id: str)      # 서버가 중복 생성을 거부함. 어댑터 안에서 처리한다
  UnsupportedError                      # 이 도구나 저장 방식에서 지원하지 않는 명령
  WorklogProjectMissing                 # 작업 일지를 담을 프로젝트가 없음
```

기존 예외는 지우지 않고 중립 예외의 하위 클래스로 만든다(예: `PlaneAuthError(PlaneError, AuthError)`, `PlaneError(ServiceError)`, `GiteaUnavailable(GiteaError, UnavailableError)`). 공통 코드는 중립 예외만 잡는다. 고칠 곳: `L/cli.py:338-346`, `L/work.py:402`, `L/logcli.py:57-69, 115-130, 150-152, 240-246`, `L/hubsync.py:149-154`, `L/hubcli.py:179`, `L/flows.py:523-526`.

`logcli._show`는 지금 문구 접두어로 "일지 프로젝트 없음"을 구분한다(`L/logcli.py:120`). `WorklogProjectMissing` 클래스로 바꾸고 문구는 유지한다.

| 종료 코드 | 원인 | 지금 |
|---|---|---|
| 1 | 입력·규칙 위반(`FlowError`, `WorkError`, 설정 파일·프로필 판정, `OSError`, `ValueError`) | 같음 |
| 2 | 그 밖의 `ServiceError`(인증, 사용 불가 포함) | 같음(`L/cli.py:344-346`) |
| 3 | `ConflictError`, `migrate apply` 충돌 | 같음 |
| 4 | 노출 패턴 발견 | 같음 |
| 5 | `UnsupportedError` | **새로 씀** |

`log`와 허브 명령은 지금의 종료 코드를 유지한다(예: 미전송이어도 `log add`는 0, `sync`에 실패한 소스가 있으면 2).

미지원은 두 가지다. **인증, 네트워크 호출, 파일 쓰기보다 먼저** 저장소의 설정 판정(6.9절)만 보고 낸다. 로그인하지 않았어도 같은 결과다.

| 조건 | 대상 | 문구 |
|---|---|---|
| 추적 도구가 Linear | `plan`의 모든 하위 명령, `decide`, `migrate preview·apply`, 원격 프로젝트를 만드는 `init` | `지원하지 않음: Linear 프로젝트에서는 'ledger <명령>'을 아직 지원하지 않습니다` |
| 저장 방식이 `agent-memory` | `plan`의 모든 하위 명령, `migrate preview·apply`(저장소의 `.ledger/` 문서·자원 파일이 필요하다) | `지원하지 않음: agent-memory 저장 방식에서는 'ledger <명령>'을 지원하지 않습니다` |

`migrate check`는 지금도 설정 없이 돈다(`L/cli.py:272-277`).

### 6.2 공통 데이터

```
StateKind = "backlog" | "unstarted" | "started" | "completed" | "canceled"

Marker(source: str, key: str)                  # 원천 표식
ProjectInfo(id, identifier, name)              # 필드는 지금 그대로(L/adapters.py:60-64). identifier = 설정의 프로젝트 key와 맞추는 값

ItemRef(id, project_id, code, title,           # 항목 하나를 코드로 찾은 결과
        state_id: str, assignee_ids: tuple[str, ...], revision: str,
        handle: object)                        # 어댑터 전용 자료. 공통 코드는 열지 않는다

StateRef(id: str, kind: StateKind)
Blocker(ref: str, state: Optional[StateKind])  # state None = 가리키는 것을 하나로 정하지 못함
ActiveItem(ref: ItemRef, kind: "started" | "unstarted",
           labels: tuple[str, ...],            # 라벨 이름
           has_children: bool,
           blockers: Optional[tuple[Blocker, ...]])   # None = 명시한 차단 정보 없음

Comment(id, author_id, created_at: str, lines: tuple[str, ...])   # 태그·마크업이 없는 줄
ItemChange(state: StateRef,
           add_labels: tuple[str, ...], remove_labels: tuple[str, ...],   # 이름
           assignee_ids: Optional[tuple[str, ...]])                       # None = 건드리지 않음
```

`ProjectInfo.identifier`는 허브가 설정의 키와 맞추는 값이다(`L/hubsync.py:214`). Plane에서는 지금처럼 프로젝트 식별자(항목 코드의 접두어)이고, Linear에서는 **Linear Project id**다. Linear의 코드 접두어는 팀 키라서 저장소를 구별하지 못한다(D47). 공통 코드는 이 값으로 항목 코드를 만들지 않고 `ItemRef.code`를 쓴다.

`ItemRef`와 `ActiveItem`을 나누는 이유: `note`·`verify`는 항목을 찾은 뒤 댓글만 쓴다. 상태 종류와 라벨 이름까지 한 형식에 담으면 Plane에서 상태·라벨 목록 호출이 늘어난다.

`Entry`·`RemoteEntry`(`L/worklog.py:23-46`)와 `RepoInfo`·`IssueInfo`·`PullInfo`·`RunInfo`·`CycleInfo`(`L/adapters.py:23-74`)는 이미 중립이라 필드를 바꾸지 않는다.

### 6.3 `WorkTracker`

```
class WorkTracker(Protocol):
    checks_revision: bool                                  # 쓰기 직전 수정 시각을 비교하는가
    def current_user_id(self) -> str
    def find_item(self, code: str) -> ItemRef              # 없으면 ServiceError("항목 없음: <코드>")
    def reload(self, item: ItemRef) -> ItemRef
    def find_project(self, key: str) -> Optional[ProjectInfo]
    def list_active_items(self, project: ProjectInfo) -> list[ActiveItem]   # 도구가 준 순서 유지. `next`에 보일 범위는 어댑터가 정한다(8.1절)
    def list_comments(self, item: ItemRef) -> list[Comment]
    def add_comment(self, item: ItemRef, lines: Sequence[str]) -> str       # 새 댓글 id. 실패해도 다시 보내지 않는다
    def resolve_state(self, project_id: str, kind: StateKind) -> StateRef   # 쓸 상태가 없으면 ValueError
    def apply_change(self, item: ItemRef, change: ItemChange) -> None       # 바뀌는 것이 없으면 아무것도 보내지 않는다
```

지금 코드에서 옮기는 곳

| 지금 | 위치 | 옮긴 뒤 |
|---|---|---|
| `whoami_id()` | `L/work.py:236, 379` | `current_user_id()` |
| `whoami()` | `L/adapters.py:108` | 운영 코드 호출이 없다. 규격에서 뺀다 |
| `resolve_code` → `find_by_code` | `L/plane.py:95-110` | `find_item` (Plane 어댑터 안) |
| `_first_line`의 태그 제거 | `L/work.py:37-38, 78-80` | Plane 어댑터가 `Comment.lines`를 만든다. 공통 코드는 비어 있지 않은 첫 줄만 본다 |
| `comment_html`, `created_at`, `actor` 키 | `L/work.py:87-95` | `Comment` 필드 |
| `<p>` 조립 | `L/work.py:138` | Plane `add_comment`. 노출 검사(`require_clean`)는 그리기 전 줄에 공통 코드가 한다(`:137`) |
| `_state_id` | `L/work.py:158-160` | `resolve_state`. **댓글을 남기기 전에** 부르는 순서를 유지한다(`:238-240`) |
| `_status_fields` | `L/work.py:163-182` | 공통 코드는 상태 라벨 이름(`paused`, `failed`, `skipped`) 중 뺄 것과 더할 것만 정한다. 이름↔id, 없는 라벨 만들기, 색은 어댑터 안. 라벨 만들기는 거부될 수 있는 확인을 모두 마친 뒤다 |
| `end`의 변경 확인 | `L/work.py:398-399` | `apply_change`의 "바뀌는 것이 없으면 보내지 않는다" |
| `render_next`의 식별자·상태·라벨·부모·원천 표식·차단 줄 | `L/work.py:420-443, 449, 462-467` | `list_active_items`. 코드 문자열은 `ref.code`, 부모 제외는 `has_children` |
| `STATUS_MAP`의 `cancelled` | `L/statusmap.py:9-18` | 중립 `canceled` |
| `pick_state` | `L/statusmap.py:24-29` | 각 어댑터 안. Plane은 "그룹의 첫 상태"와 지금 오류 문구를 유지한다 |

공통 차단 규칙(`L/work.py:433-443`과 같은 결과): `blockers`가 `None`이면 라벨 `blocked`가 있을 때 차단. 아니면 `blockers`가 비었거나, 하나라도 `state`가 `completed`·`canceled`가 아니면 차단.

Plane 어댑터의 `blockers`: 설명의 첫 글 줄이 `차단: `으로 시작할 때만 값이 있다. 쉼표로 나눈 각 원천 키를 `external_source=forge-ledger-pmt`인 항목에서 찾아, 정확히 하나면 그 상태를, 아니면(빈 키 포함) `None`을 넣는다. 코드(`FL-3`)로 해석하는 규칙을 더하지 않는다(동작 변화가 된다).

### 6.4 충돌 검사와 남는 경쟁 구간

- Plane의 `work` 경로에는 지금 수정 시각 검사가 없다. Plane 어댑터는 `checks_revision = False`이고 호출 순서와 횟수를 바꾸지 않는다.
- `checks_revision = True`(Linear)면 공통 `start`·`end`는 변경 직전에 `reload`한다. 내 댓글이 `updatedAt`을 바꾸는지 모르기 때문에 처음 읽은 값을 쓸 수 없다 **[실서버 확인 필요: R2]**. `end`는 `apply_change` 앞에서 `reload`하고, `start`의 순서는 아래와 같다.
- Linear `apply_change`는 `issueUpdate` 직전에 이슈를 한 번 더 읽어 `updatedAt`이 `item.revision`과 다르면 `ConflictError`(종료 3)다.

**`start`의 재판정과 착수 취소**(D78, `checks_revision = True`)

1. 지금처럼 점유를 판정하고, `[착수]` 댓글을 쓰고, 다시 읽어 먼저 착수한 곳이 있는지 본다(`L/work.py:236-244`).
2. 항목을 `reload`하고 점유 판정(`_require_free`, `L/work.py:192-208`)을 다시 한다. 이때 댓글 기록에서 **방금 쓴 내 착수 댓글을 뺀다.** 빼지 않으면 담당자가 아직 이전 사람인 정상 인계와 `--take`가 모두 "0분 전 점유 중"으로 거부된다.
3. `apply_change`를 부른다.
4. 2에서 거부되거나, 3에서 `ConflictError`가 나거나 서버가 변경을 거부한 것이 분명하면(권한 부족, 라벨 생성 거부 등) `[착수 취소] <host> <시각> ref=<내 착수 id>`를 남기고 원래 오류로 끝낸다(종료 코드는 원래 오류의 것). 남기지 않으면 내 착수가 남아 다른 곳을 막는다.
   `apply_change`를 부르기 전의 실패(`reload` 실패 등)도 바꾼 것이 없으므로 취소를 시도한다.
5. `apply_change`의 연결 실패처럼 **변경이 반영됐는지 알 수 없으면** 취소하지 않는다. 반영됐을 수 있으므로 "`start`를 다시 실행하라"고 알린다.
6. `[착수 취소]`도 남기지 못하면 원래 오류에 "내 `[착수]` 댓글이 남았다"를 덧붙인다.

Plane(`checks_revision = False`)은 재판정과 이 취소를 하지 않는다. 실패했을 때 쓰는 내용도 지금과 같다(D43).

남는 경쟁 구간

- Linear의 `issueUpdate` 입력과 인자에는 버전·`updatedAt` 조건이 없다(스키마 `IssueUpdateInput` L18030-18151, `issueUpdate` L21763). **마지막 읽기와 쓰기 사이(요청 한 번의 왕복)에 남이 바꾼 상태·담당자는 알리지 못하고 덮어쓴다.**
- `updatedAt`은 일부 배경 작업에서 갱신되지 않는다(스키마 `Issue.updatedAt` L14187).
- 보내지 않은 필드는 유지되고(L21763), 라벨은 `addedLabelIds`·`removedLabelIds`(L18034, L18106)로 보내 남의 라벨 변경을 지우지 않는다.
- 팀 설정·자동화가 상태·담당자·주기를 바꿀 수 있다(스키마 L21306, L21763).
- 동시 착수는 지금처럼 댓글의 서버 작성 시각으로 판정한다(D36, `L/work.py:211-247`). 이 방식은 방금 쓴 댓글이 바로 읽혀야 한다 **[실서버 확인 필요: R3]**. 읽히지 않으면 지금 코드는 실패로 끝낸다(`:218-219`).

### 6.5 허브 읽기와 작업 일지

`PmAdapter`(`L/adapters.py:93-102`): `calls`, `list_project_infos()`, `current_cycle(project_id) -> Optional[CycleInfo]`. 형식은 그대로다. `whoami()`는 남겨도 되지만 어떤 명령도 그 성공에 의존하지 않는다. Linear의 `current_cycle`은 그 Project가 속한 팀의 현재 주기이고, 이슈 수는 그 Project의 것만 센다 **[R8]**.

`ForgeAdapter`(`L/adapters.py:77-90`): 시그니처를 유지한다. `owner`에는 `/`가 들어갈 수 있다(GitLab 하위 그룹). `whoami()`도 위와 같다. `RunInfo`의 **값 체계를 규격으로 문서화한다**. 허브 계산이 이 값을 쓴다(`L/hubview.py:42-53, 130`).

| 필드 | 중립 의미(지금 Gitea 값) |
|---|---|
| `status` | `completed`면 끝난 실행 |
| `conclusion` | 끝났을 때의 결과. `failure`만 실패로 센다 |
| `event` | `push`면 브랜치 push로 시작한 실행 |
| `ref` | 브랜치 실행은 `refs/heads/<브랜치>` |
| `workflow` | 같은 대상에서 최신 실행을 고르는 묶음 키 |
| `pull_numbers` | 이 실행이 속한 열린 PR·MR 번호(`PullInfo.number`와 같은 번호 체계) |
| `run_number` | 클수록 새 실행 |

`WorklogStore`(`L/adapters.py:15-20`): 이번 범위의 구현은 Plane 하나다(D75). 메서드 5개(`ensure_project`, `ensure_month_item`, `post_entry`, `list_entries`, `current_user`)를 유지하고 `calls: int`를 더한다. `sync_worklog`가 `getattr(pm, "client", pm)`로 호출 수를 읽는 부분(`L/hubsync.py:488-489`)을 없앤다. `post_entry`의 계약: **같은 `Entry.id`를 다시 보내면 새로 만들지 않고 기존 댓글 id를 돌려준다.** 순차 재시도에 대한 계약이며, 같은 컴퓨터의 동시 전송은 이미 잠금으로 막는다(`L/worklog.py:115-125`).

### 6.6 계획서와 결정 (`plan`·`decide`)

`check.py`는 이미 원천 규격 `UnitDocSource`(`L/check.py:74-77`)만 보지만 HTML 문자열을 받아 태그를 직접 파싱한다(`L/check.py:17-21, 92-129, 229-269`, `L/sections.py:35-57, 92-120`). 구조 보기로 바꾼다.

```
Table(header: Optional[tuple[str, ...]], rows: tuple[tuple[str, ...], ...])   # th만 있는 행은 rows에 넣지 않는다
Section(key: Optional[str], heading: str,
        source: str,                       # 도구에 저장된 본문 원문. 손실 없이 보존
        text: str,                         # 마크업을 뺀 글
        tables: tuple[Table, ...], list_items: tuple[str, ...])
PlanDoc(item_id, project_id, number: str, revision: str,
        raw: str,                          # 문서 전체 원문(절 밖까지 비밀값 검사, L/check.py:327-346)
        sections: tuple[Section, ...])

class UnitDocSource(Protocol):
    def get_container(self, project_key: str, container: str) -> Optional[PlanDoc]

class DocumentStore(UnitDocSource, Protocol):
    def require_container(self, project_key: str, container: str) -> PlanDoc   # 프로젝트·항목이 없으면 지금 문구의 FlowError(L/flows.py:144-166)
    def replace_section(self, doc: PlanDoc, key: str, source: str) -> PlanDoc      # doc.revision과 다르면 ConflictError
    def append_section(self, doc: PlanDoc, heading: str, source: str) -> PlanDoc   # 같음
    def history_ref(self, project_key: str, doc: PlanDoc) -> str                   # Plane: "plane:KEY-N@시각"

class PlanAdmin(Protocol):
    def list_project_infos(self) -> list[ProjectInfo]
    def normalize_title(self, text: str) -> str            # Plane 금지 문자(L/flows.py:25-27, 95-98)
    def valid_key(self, key: str) -> bool                  # 지금 규칙 L/flows.py:19, 276
    def create_project(self, title: str, key: str) -> ProjectInfo
    def delete_project(self, project_id: str) -> None      # 실패 때 되돌리기(L/flows.py:206-211)
    def create_plan_scaffold(self, project_id: str, containers: Sequence[str],
                             *, start_cycle: bool) -> dict[str, PlanDoc]
```

- `plan get`은 `Section.source`를 그대로 출력하고, `plan put`·`decide`의 입력 파일은 그대로 `source`가 된다. Plane에서는 지금처럼 HTML이다. 입력 형식은 도구의 것이다.
- 문서 코드와 항목 이름(`UNIT_ITEMS`, `L/spec.py:21-28`), 문서별 검사 규칙(`L/check.py:229-291`)은 공통이다. 표가 없는 본문의 대체 처리(`L/check.py:104-129`, `L/sections.py:110-120`)까지 구조 보기가 같은 결과를 내야 한다.
- 저장소 문서(`.ledger/`의 Markdown) 검사는 바꾸지 않는다(`L/check.py:351-388`).
- HTML 템플릿 6개, 라벨 `계획서`, module `계획서`, cycle `프로토타입`(`L/flows.py:21-24`)은 Plane 어댑터의 것이다. `init`은 결정 항목만 만들고 cycle을 만들지 않으며, `plan new`는 6개와 cycle을 만든다(`L/flows.py:237-245, 299-313`).
- 유지보수 프로젝트 키 정하기(`L/flows.py:101-119`), `ledger.yml`·`history.md` 쓰기, 비밀값 검사는 공통이다. `history.md` 쓰기는 6.10절의 저장 방식 규격을 지난다.

### 6.7 이전 (`migrate`)

판정 흐름(만들기·연결·갱신·같음·충돌, `L/migrate_apply.py:610-949`)은 공통에 두고, 도구에 묶인 부분을 `MigrationTarget`으로 뺀다.

```
DesiredItem(name, body: str, status: str, state: StateRef, labels: tuple[str, ...], parent_key: str)
TargetItem(id, marker: Optional[Marker], revision: str, handle: object)
TargetComment(id, markers: frozenset[str], handle: object)

class MigrationTarget(Protocol):
    def snapshot(self, project_id: str) -> list[TargetItem]
    def reload(self, item_id: str) -> TargetItem
    def resolve_state(self, project_id: str, kind: StateKind) -> StateRef
    def desired(self, record, state: StateRef) -> DesiredItem          # 차단 줄·상태 라벨을 붙인 결과
    def desired_fingerprint(self, record, desired: DesiredItem) -> str  # 지금 _manifest_digest와 같은 값
    def stored_fingerprint(self, item: TargetItem) -> str               # 지금 _item_digest와 같은 값
    def matches(self, item: TargetItem, desired: DesiredItem, parent_id: Optional[str]) -> bool
    def create_item(self, project_id, desired, parent_id, marker: Marker) -> TargetItem
    def update_item(self, item, desired, parent_id) -> TargetItem
    def attach_marker(self, item, marker: Marker) -> TargetItem         # link_to
    def list_comments(self, item_id: str) -> list[TargetComment]
    def comment_matches(self, comment: TargetComment, body: str, key: Optional[str]) -> bool
    def create_comment(self, item_id: str, body: str, key: str) -> TargetComment
    def ensure_comment_marker(self, item_id, comment: TargetComment, body: str, key: str) -> TargetComment
```

- `create_comment`와 `ensure_comment_marker`를 나눈 이유: 지금은 만든 직후 댓글 id를 적용 기록에 먼저 남기고, 표식이 저장됐는지 확인한 뒤 필요하면 고친다(`L/migrate_apply.py` `_comment`). 그 사이에 멈춰도 이어 갈 수 있어야 한다.
- 댓글이 항목의 수정 시각을 바꾸는 동작에 기대는 처리(`_before_comment_write`, `_settle`)는 `revision`만 비교하므로 공통에 둘 수 있다. 시험 대역은 이 동작을 흉내 낸다(`T/fakes.py:326-328`).
- **해시 호환:** 해시의 입력(필드 순서, `description_html` 원문, 상태 id, 정렬한 라벨 id, 부모)을 바꾸지 않는다. 그래서 해시는 어댑터가 계산한다. 결정 해시(`L/migrate_apply.py:253-256`)와 절 글 추출(`_section_texts`, `:281-285`)도 같다.
- 매니페스트 v1은 바꾸지 않는다. `description_html`, `body_html`(`L/migrate.py:48-54, 59`)은 Plane 대상 입력이다. Linear 이전을 만들 때는 매니페스트의 본문 형식을 새로 정해야 할 수 있다(범위 C의 결정).

### 6.8 `PlaneLike` 20개 메서드가 가는 곳

`PlaneClient`와 `PlaneLike`(`L/plane.py:113-179, 261-614`)는 고치지 않고 Plane 어댑터 안의 원시 클라이언트로 남긴다(D62). 그래서 `FakePlane`(`T/fakes.py:457-763`)은 어댑터로 감싸 계속 쓸 수 있다.

| `PlaneLike` 메서드 | 중립 규격에서의 자리 |
|---|---|
| `whoami_profile` | `WorklogStore.current_user`(Plane 일지 내부) |
| `list_projects` | `find_project`, `list_project_infos` |
| `create_project`, `delete_project` | `PlanAdmin` |
| `create_module`, `add_to_module`, `create_cycle` | `PlanAdmin.create_plan_scaffold` 내부 |
| `create_label`, `list_labels` | `apply_change`, `create_plan_scaffold`, `MigrationTarget` 내부 |
| `list_states` | `resolve_state`, `list_active_items` 내부 |
| `create_item` | `create_plan_scaffold`, `MigrationTarget.create_item`, 일지 내부 |
| `update_item` | `apply_change`, `MigrationTarget.update_item`·`attach_marker` |
| `find_item_by_external` | 일지 내부 |
| `list_comments` | `WorkTracker.list_comments`, `MigrationTarget.list_comments` |
| `create_comment` | `add_comment`, `MigrationTarget.create_comment`, 일지 내부 |
| `update_comment` | `ensure_comment_marker` 내부 |
| `resolve_code` | `find_item` |
| `list_items` | `list_active_items`, `snapshot`, `get_container` 내부 |
| `get_item` | `reload`, `get_container` 내부 |
| `update_item_description` | `replace_section`, `append_section` |

### 6.9 설정 판정과 어댑터 만들기

지금은 다섯 곳이 클라이언트를 직접 만든다(`L/cli.py:291-294`, `L/hubcli.py:73, 83`, `L/logcli.py:40`, `P/hooks/session_start.py:196-198`). 저장소 설정과 기록도 각자 읽는다: `ledger.yml`(`L/flows.py:126-130, 151-158`, `L/cli.py:215-218`, `P/hooks/session_start.py:58-65`, `L/hubsync.py:122-142, 215`), `history.md`·`facts.md`(`L/work.py:407-415, 469-480`, `P/hooks/session_start.py:71-72`). `Repo.discover`(`L/flows.py:52-66`)는 `ledger.yml`이 없으면 이미 git 최상위를 돌려준다. 바꿔야 하는 것은 발견 규칙이 아니라 **그 뒤에 `ledger.yml`을 직접 찾는 코드**다. 둘을 한곳으로 모은다.

```
RepoSettings(
    profile: str,                              # 기본 프로필은 "default"
    storage: "repo-ledger" | "agent-memory",
    tracker: "plane" | "linear", tracker_conn,
    forge: "gitea" | "gitlab",   forge_conn,
    projects: tuple[ProjectRef(key, title, default), ...],   # 저장소 설정이 없으면 빈 목록
    worklog: "plane" | "agent-memory" | "off",
    hooks: HookPolicy(session_summary: bool, auto_sync: bool, stop_worklog: bool),
    instructions: Optional[Instructions(record: tuple[str, ...], search: str)],
)
resolve_settings(start: Path, env) -> RepoSettings          # 판정 규칙은 7.1절
```

- `make_tracker(settings, env)`: 중립 객체와 그 도구가 지원하는 기능 집합(`work`, `hub`, `documents`, `plan_admin`, `migration`)을 돌려준다. 명령은 클라이언트를 만들기 전에 기능을 확인해 6.1절의 미지원 오류를 낸다. Linear는 4단계에서 `work`·`hub`가 켜진다.
- `make_forge(settings, env) -> (Optional[ForgeAdapter], base_url)`.
- `make_worklog_store(env)`는 지금처럼 Plane 연결만 만든다(D80, `L/logcli.py:34-41`).
- 1단계에는 프로필이 없다. `tracker`·`forge`는 `ledger.yml`에서 읽고, 파일이 없으면 plane·gitea다. 2단계부터 `resolve_settings`가 이를 대신한다.
- 지금 `work`는 `ledger.yml`의 내용을 읽지 않는다(`L/cli.py:284-302`). 도구를 고르려면 읽어야 한다. **파일이 있는데 읽을 수 없으면 설정 오류(종료 1)** 로 끝낸다. plane으로 가정하면 Linear 저장소의 명령이 Plane으로 갈 수 있기 때문이다.
- CLI 오류 문구에서 가릴 토큰은 `FORGE_LEDGER_PLANE_TOKEN`만이 아니라(`L/cli.py:255`) 실제로 쓰는 토큰 전부(프로필이 가리키는 토큰, Linear 접근·갱신 토큰, 인증 코드)다.

### 6.10 저장 방식 규격

`.ledger/`에 쓰고 읽던 것 가운데 작업 중에 쌓이는 기록(사실, 이력)을 규격 뒤로 옮긴다(2단계).

```
class RecordStore(Protocol):
    def add_fact(self, text: str, ref: str, today: date) -> str      # 명령이 출력할 글
    def add_history(self, entry: HistoryEntry) -> str                # init·plan new·decide의 이력. 명령이 출력할 글
    def recent_decisions(self, limit: int) -> Optional[list[str]]    # None = 이 저장 방식은 직접 읽지 않는다
    def recent_facts(self, limit: int) -> Optional[list[str]]
    def search_hint(self) -> Optional[str]                           # None = 안내 없음
```

- `repo-ledger` 구현은 지금 함수를 그대로 부른다. 파일의 바이트와 사실 ID 규칙(`L/work.py:407-415`)이 같다.
- `agent-memory` 구현은 **파일을 만들거나 고치지 않는다.** `add_*`는 기록 안내 글(8.2절)을 돌려주고, `recent_*`는 `None`, `search_hint`는 프로필의 찾기 지시문이다.
- `render_next`는 `Repo` 대신 `RecordStore`를 받는다(`L/work.py:418, 469-480`). `recent_*`가 `None`이면 "최근 결정"·"최근 사실" 두 칸 대신 안내 한 줄을 넣고, 길이 제한에서 이 줄은 자르지 않는다.
- 비밀값 검사는 두 구현 모두 쓰기·출력 **앞**에서 공통 코드가 한다.

## 7. 설정과 인증

### 7.1 프로필

저장소마다 연결·저장 방식·작업 일지·훅 동작을 고르는 단위다(D63, D70).

**설정 파일.** 저장소 밖의 사용자 설정 파일 하나다. 경로는 구현자가 상태 폴더와 같은 방식(명시 환경 변수 → XDG 변수 → `HOME` 아래, `L/ratelimit.py:151-161`)으로 정한다. 예: `~/.config/forge-ledger/profiles.yml`. **파일이 없으면 모든 저장소가 기본 프로필이다.** 회사 식별 값이 들어가므로 저장소에 넣지 않고 권한 0600을 권한다.

**기본 프로필**(`default`)은 코드에 들어 있고 파일에서 다시 정의하지 않는다.

| 항목 | 값 |
|---|---|
| 저장 방식 | `repo-ledger` |
| 추적 도구·저장소 서비스 | `ledger.yml`의 `tracker`·`forge`. 없으면 plane·gitea |
| 연결 | 표준 환경 변수(7.3절). Linear는 `FORGE_LEDGER_LINEAR_*`(D83)와 `ledger auth linear login`으로 저장한 토큰이다 |
| 작업 일지 | `plane` |
| 훅 | 지금 동작 전부 켬(Stop은 지금의 `worklog_auto` 설정을 따른다) |

**파일 모양**(값은 모두 예시다)

```yaml
profiles:
  company:
    storage: agent-memory
    worklog: agent-memory
    tracker:
      kind: linear
      workspace: <작업 공간 URL 키>
      client_id: <관리자가 준 Client ID>
      redirect_uri: "<관리자가 등록한 리디렉션 주소>"
    forge:
      kind: gitlab
      url: "https://gitlab.example.com"
      token_env: FORGE_LEDGER_GITLAB_TOKEN
    hooks:
      session_summary: on
      auto_sync: on
      stop_worklog: off
    secret_check_mcp:
      - "<사내 메모리 플러그인의 MCP 서버 이름>"
    instructions:
      record:
        - "사내 메모리 플러그인의 기록 도구로 아래 {kind} 기록을 저장하라. 저장소: {repo}"
        - "저장 결과를 사용자에게 알려라. 도구를 쓸 수 없으면 저장하지 못했다고 알려라"
      search: "이전 결정과 사실은 사내 메모리 플러그인의 검색 도구로 찾는다. 저장소: {repo}"
rules:
  - remote: "gitlab.example.com/*"
    profile: company
repos:
  - remote: "gitlab.example.com/<그룹>/<프로젝트>"
    profile: company
    tracker: linear
    forge: gitlab
    linear:
      team: <팀 키>
      project_id: <Linear Project id>
      project_name: "<Project 이름>"
```

| 키 | 규칙 |
|---|---|
| `profiles.<이름>` | `default`라는 이름은 쓸 수 없다. `storage`, `worklog`, `tracker`, `forge`는 필수 |
| `storage` | `repo-ledger` \| `agent-memory` |
| `worklog` | `plane` \| `agent-memory` \| `off`. `linear`는 "아직 지원하지 않음" 설정 오류(D80) |
| `tracker` | `kind: plane`이면 `url`·`workspace`·`token_env`가 모두 선택(없으면 표준 환경 변수). `kind: linear`면 `workspace` 필수, `client_id`·`redirect_uri`는 로그인에 필요(명령 인자로 줄 수도 있다). 이 Linear 규칙은 이름 있는 프로필의 것이다. 기본 프로필은 D83의 환경 변수를 쓰며 두 출처를 섞지 않는다 |
| `forge` | `kind: gitea\|gitlab`, `url`·`token_env` 선택(없으면 표준 환경 변수) |
| 토큰 | **파일에 토큰 값을 두지 않는다.** `token` 키는 오류다. `url`을 적으면 `token_env`도 적어야 한다. 표준 변수의 토큰이 다른 서버로 가지 않게 하기 위해서다(D79) |
| `hooks` | `session_summary`·`auto_sync`·`stop_worklog`: `on` \| `off`. 생략하면 앞의 둘은 `on`, `stop_worklog`는 일지 대상이 `plane`일 때만 `on`. 대상이 `plane`이 아닌데 `stop_worklog: on`이면 오류다. Stop 훅은 로컬 기록이 생겼는지로 판단하므로(`P/hooks/stop.py:38-41`) 요구를 채울 방법이 없다 |
| `secret_check_mcp` | 선택. 문자열 목록. 아래 "추가 비밀값 검사"(D82). 빈 문자열 항목은 설정 오류다 |
| `instructions` | `storage`나 `worklog`가 `agent-memory`면 필수. `record`는 줄 목록, `search`는 한 줄. 치환하는 자리는 `{kind}`와 `{repo}`뿐이다 |
| `rules[]` | `remote`(패턴) 또는 `path`(경로 접두어) 중 하나 + `profile` |
| `repos[]` | `remote` 또는 `path` 중 하나 + `profile`. 그 프로필이 `agent-memory`면 `tracker`·`forge`와 추적 도구 블록(`linear` 또는 `plane`)을 더 적는다. `plane` 블록은 `ledger.yml`의 `projects` 모양이다. `repo-ledger` 프로필의 항목은 프로필 지정만 하고 이 값들을 적으면 오류다(`ledger.yml`이 정한다) |

파일 읽기는 지금 설정처럼 모르는 키를 거부한다(`L/config.py:44-48`). 지금 YAML 읽기는 같은 키가 두 번 나오면 뒤의 값으로 조용히 덮으므로(`L/miniyaml.py:252`), 프로필 파일을 읽을 때는 **중복 키를 오류**로 만든다(`ledger.yml`의 동작은 바꾸지 않는다). 이 YAML 읽기에서 `on`·`off`는 문자열이다.

**저장소 → 프로필 판정**(`resolve_settings`)

1. 저장소 루트는 지금 `Repo.discover` 규칙으로 정한다. 원격은 지금 규칙(`git config forge-ledger.remote`, 없으면 `origin`, `L/hubsync.py:109-119`)으로 고른다.
2. 원격 주소는 `호스트/경로`로 정규화한다: 방식(scheme), 사용자, 포트, 끝의 `.git`과 `/`를 뗀다. ssh·scp·https 형식이 같은 값이 된다. 비교는 대소문자를 구분하지 않는다.
3. `repos[]`에서 원격이나 루트 경로가 같은 항목이 있으면 그 프로필이다. 두 항목이 걸리면 오류.
4. 없으면 `rules[]`에서 맞는 것을 모두 찾는다. `remote` 패턴의 `*`는 `/`를 포함한 아무 글자다. `path`는 `~`를 풀고 경로 조각 단위의 접두어로 비교한다. 맞는 규칙이 모두 같은 프로필이면 그것, **서로 다른 프로필이면 오류**다.
5. 맞는 것이 없으면 기본 프로필이다.

원격이 없는 저장소와 git 저장소가 아닌 폴더에는 경로 규칙만 적용한다. 원격 규칙이 있는데 git 조회 자체가 실패하면(원격이 없는 것과 다르다) 오류다. **설정 파일이 있는데 읽을 수 없거나 형식이 틀리면 모든 판정이 오류**이고 기본 프로필로 돌아가지 않는다(D79). 파일을 만든 적 없는 사용자에게는 영향이 없다.

**저장 방식과 저장소 설정의 일치**

- `repo-ledger`: `ledger.yml`이 있으면 그 `tracker`·`forge`가 프로필 연결의 `kind`와 같아야 한다. 다르면 오류. `ledger.yml`이 없으면 프로필 연결의 종류를 쓴다.
- `agent-memory`: 저장소에 `.ledger/ledger.yml`이 있으면 오류다(어느 쪽이 설정인지 정할 수 없다). 저장소 항목의 `tracker`·`forge`는 프로필 연결의 `kind`와 같아야 한다. `repos[]` 항목이 없어도 프로필 연결만으로 `work`, `fact add`, `log`는 동작한다. `next`, SessionStart의 Project 요약, 허브 `sync`는 항목이 필요하며, 없으면 `ledger init --profile` 안내를 낸다. **규칙만 맞아도 훅 정책과 작업 일지 대상은 바로 적용된다.**

**확인 명령.** `ledger profile show [--repo <경로>]`는 판정된 프로필 이름, 근거(저장소 항목·규칙·기본), 저장 방식, 도구, 일지 대상, 훅 정책, 설정 파일과 상태 폴더의 위치를 보여 준다. 토큰 값은 내지 않는다. SessionStart 요약도 기본 프로필이 아니면 프로필 이름을 보인다.

**훅 정책**(D68, D74). 훅은 세션의 프로젝트 폴더(`CLAUDE_PROJECT_DIR`)로 프로필을 판정한다.

| 동작 | 설정 | 끄면 |
|---|---|---|
| SessionStart 요약 | `session_summary` | 요약, `next`, 미전송 일지 줄을 내지 않는다. 플러그인 설정을 환경 값으로 내보내는 일(`P/hooks/session_start.py:168-169`)과 설정 오류 경고는 계속한다 |
| 자동 동기화 | `auto_sync` | 백그라운드 `sync --repo`와 `log sync`를 시작하지 않는다(`P/hooks/session_start.py:218-221`) |
| Stop 일지 요구 | `stop_worklog` | 요구하지 않는다. `on`이어도 `worklog_auto`를 껐으면 요구하지 않는다(`P/hooks/stop.py:30-34`) |
| PreToolUse 비밀값 검사 | **끄는 설정 없음. 항상 켬** | 끌 수 없다. 끄는 키를 적으면 "모르는 키" 오류다. `secret_check_mcp`는 검사 대상을 늘리기만 한다 |

설정 파일이 깨졌을 때의 훅: SessionStart는 환경 값 내보내기와 경고 한 줄만 하고(요약·동기화 없음) 세션을 막지 않는다. Stop은 요구하지 않고 통과한다(회사 작업을 Plane 일지로 쓰라고 요구하지 않게). PreToolUse는 기본 대상을 그대로 검사한다. 추가 목록은 읽지 못하므로 적용하지 못하며, SessionStart 경고에 그 사실을 적는다.

**추가 비밀값 검사**(D82, 구현은 2단계)

- 사내 메모리 플러그인처럼 서버 이름을 이 공개 저장소에 적을 수 없는 MCP 서버를 검사 대상으로 더한다.
- 도구 이름 `mcp__<서버>__<도구>`의 **서버 부분에** 목록의 문자열이 들어 있으면(대소문자 무시) 도구 입력 전체를 7.8절의 MCP 검사와 같은 방식으로 검사한다.
- PreToolUse는 세션의 프로필을 판정하지 않고 **파일에 있는 모든 프로필의 목록을 합쳐** 적용한다. 검사를 늘리는 것은 어느 세션에서도 해가 없고, 판정이 틀려 회사 목록이 빠지는 일이 없다.
- 이 목록이 동작하려면 훅의 matcher가 모든 MCP 도구(`mcp__.*`)를 받아야 한다. matcher 확장도 2단계에서 한다. 목록에 없는 서버의 처리는 그대로다.
- 프로필 파일이 없으면 지금과 같다. `ledger profile show`는 적용 중인 목록을 보여 준다.

### 7.2 `ledger.yml`과 `init`

`ledger.yml`은 저장 방식이 `repo-ledger`인 저장소의 설정이다.

```yaml
method_version: 1
tracker: linear          # 생략하면 plane
forge: gitlab            # 생략하면 gitea
linear:                  # tracker에 맞는 블록 하나만
  workspace: <작업 공간 URL 키>
  team: <팀 키>
  projects:
    - key: <Linear Project id>
      title: <Project 이름>
      default: true
screens:
  tool: penpot
  team: ""
  files: []
hub: ""
```

- 최상위 키에 `tracker`, `forge`, `linear`를 더한다(`L/config.py:9`). `linear`의 `projects`는 `plane`과 같은 모양이지만 **항목이 정확히 하나**이고(D47) `key`는 Linear Project id다. `team`은 항목 코드의 접두어인 팀 키다.
- `tracker`에 맞는 블록은 필수이고 다른 블록이 있으면 오류다. 지금은 `plane`이 늘 필수다(`L/config.py:80-85`). 모르는 `tracker`·`forge` 값은 설정 오류(종료 1)다.
- 메모리의 설정 객체는 도구 중립 이름(`tracker`, `forge`, `workspace`, `projects`)을 쓴다.
- 쓰기(`render_config`, `L/config.py:159-189`): Plane+Gitea로 초기화하거나 `forge` 키가 없는 기본 설정을 다시 쓸 때는 기본 도구 줄을 생략해 기존 바이트를 유지한다. 사용자가 기존 파일에 `forge`를 명시했으면 `forge: gitea`를 포함해 해당 줄을 보존한다.

옛 플러그인과의 호환

- 옛 플러그인은 모르는 키를 거부한다(`L/config.py:44-48`).
- Plane+Gitea 저장소: 새 키가 없으므로 옛 플러그인도 계속 읽는다.
- `ledger.yml`에 Linear나 GitLab을 적은 저장소: 옛 플러그인은 `unknown key: …`로 실패한다. 피할 방법이 없고, 옛 플러그인은 그 도구를 다룰 수도 없으므로 받아들인다. 그 저장소를 쓰는 모든 컴퓨터의 플러그인을 먼저 올리라고 안내한다.
- **옛 플러그인은 프로필 파일을 모른다.** 회사 저장소를 다루는 컴퓨터에 옛 버전이 남아 있으면 그 저장소의 일지가 Plane으로 갈 수 있다. 그런 컴퓨터는 플러그인을 먼저 올린다.
- `method_version`은 **1로 둔다.** 이 값은 계획서 작성방식 규격의 버전이고(`L/spec.py:5`, `L/check.py:57`), 설정을 읽을 때는 정수인지만 보고 값을 비교하지 않는다(`L/config.py:74-78`). 올려도 옛 플러그인의 동작이나 오류 문구가 달라지지 않는다.
- 플러그인 버전(`P/.claude-plugin/plugin.json`, 지금 0.1.0)은 2단계에서 올려 안내의 기준으로 쓴다.

`ledger init`

| 형식 | 단계 | 동작 |
|---|---|---|
| `ledger init` | 지금 | 그대로(Plane 유지보수 프로젝트 + `.ledger/`). 대응되는 프로필이 `agent-memory`면(2단계부터) 아무것도 쓰지 않고 `--profile` 형식을 안내하며 종료 1 |
| `ledger init --forge gitlab` | 3 | `repo-ledger` + Plane. 지금의 초기화에 `forge` 줄만 더한다 |
| `ledger init --profile <이름> --tracker linear --forge gitlab --project <이름 또는 id> [--team <팀 키>]` | 4 | 아래 |

4단계 형식의 동작(D64)

1. 프로필은 사용자가 설정 파일에 이미 정의해 둔다(연결, 저장 방식, 지시문). `init`은 프로필을 만들지 않는다. 저장소가 규칙으로 다른 이름 있는 프로필에 대응되면 오류다.
2. 로그인을 확인한다. 작업 공간에 팀이 하나면 그 팀을 쓰고, 여럿이면 `--team`이 필요하다.
3. `--project`로 기존 Linear Project를 찾는다. 이름이 여러 개면 후보를 보이고 실패한다. 그 Project에 팀이 속하는지 확인한다 **[R16]**. **Linear에는 아무것도 쓰지 않는다.**
4. `agent-memory`: 프로필 파일의 `repos[]`에 항목을 더한다. 저장소 안에는 파일을 만들지 않고, 초기화 기록 안내(8.2절)를 출력한다. `repo-ledger`: `ledger.yml`, `history.md`, `.ledger/` 문서 뼈대(`L/flows.py:169-178`)를 만든다.
5. 같은 값의 항목이 이미 있으면 "이미 설정됨"으로 성공한다. 값이 다르면 덮지 않고 실패한다. 프로필 파일을 고칠 때는 다른 내용(주석, 지시문)을 잃지 않고 원자적으로 쓴다.

### 7.3 환경 변수와 userConfig

| 환경 변수 | userConfig | 용도 |
|---|---|---|
| `FORGE_LEDGER_PLANE_URL`, `_WORKSPACE`, `_TOKEN` | `plane_url`, `plane_workspace`, `plane_api_key` | 그대로. 작업 일지 대상 `plane`의 연결 |
| `FORGE_LEDGER_GITEA_URL`, `_TOKEN` | `gitea_url`, `gitea_token` | 그대로 |
| `FORGE_LEDGER_GITLAB_URL`, `_TOKEN` (새) | `gitlab_url`, `gitlab_token`(sensitive) | 기본 프로필의 GitLab. 이름 있는 프로필의 `token_env`로도 쓸 수 있다 |
| `FORGE_LEDGER_LINEAR_WORKSPACE`, `_CLIENT_ID`, `_REDIRECT_URI` (새) | `linear_workspace`, `linear_client_id`, `linear_redirect_uri`(셋 다 `sensitive` 아님, 필수 아님) | 기본 프로필의 Linear(D83). 토큰용 변수는 없다 |
| `FORGE_LEDGER_WORKLOG_PROJECT` | `worklog_project_key` | 그대로(Plane 일지 프로젝트 키, 기본 `WLOG`) |
| 프로필 파일 경로 지정(새, 이름은 구현자) | 없음 | 시험과 특별한 배치용 |

- Linear의 작업 공간·`client_id`·리디렉션 주소는 기본 프로필이면 위 환경 변수에서, 이름 있는 프로필이면 그 프로필의 `tracker` 설정에서 읽고 두 출처를 섞지 않는다(D83). `ledger auth linear login`의 `--client-id`·`--redirect-uri`가 있으면 그 값이 우선이다. 세 값은 비밀값이 아니다. 값이 없으면 쓰는 시점에 `설정 없음: <환경 변수>`와 설정 오류(종료 1)를 낸다. `client_id`·리디렉션 주소는 로그인에만, 작업 공간은 Linear를 쓰는 모든 명령에 필요하다. 토큰용 환경 변수·userConfig는 두지 않는다. 토큰은 OAuth 로그인으로만 받아 상태 폴더에 저장한다(D55). client secret 설정은 없다.
- SessionStart의 대응 표(`P/hooks/session_start.py:34-44`)와 토큰 목록(`:32`)에 새 값을 더한다(Linear 세 값은 토큰이 아니므로 대응 표에만 더한다). 자동 동기화의 "토큰이 있는가" 판단(`:125`)은 프로필의 연결 기준으로 바꾼다.
- 이 값들은 SessionStart가 Claude 세션의 환경 파일에만 내보낸다(`P/hooks/session_start.py:168-169`). 일반 터미널에는 없다(7.7절).
- `plane_url`, `plane_api_key`, `plane_mcp_url`, `gitea_url`, `gitea_token`은 지금 `required: true`다(`P/.claude-plugin/plugin.json`). 필수를 푼다. 값이 없으면 쓰는 시점에 `설정 없음: <환경 변수>`를 낸다(`L/plane.py:68-77`, `L/gitea.py:50-59`와 같은 방식). `T/test_layout.py`는 userConfig 키 목록 전체와 필수 여부를 검사하므로(`:35-36` 등) 키를 바꾸는 단계에서 함께 고친다.
- `P/.mcp.json`은 Plane MCP 서버를 `plane_mcp_url`로 선언한다. 값이 비었을 때 Claude Code가 플러그인을 어떻게 다루는지는 확인하지 않았다 **[실서버 확인 필요: C1]**.
- Linear 어댑터에는 API 주소를 바꾸는 설정을 두지 않는다. 설정 값 조작으로 토큰이 다른 서버에 가는 길을 만들지 않기 위해서다. 시험은 생성자로 가짜 서버 주소를 넣는다.

### 7.4 Linear OAuth

공식 문서로 확인한 사실

| 사실 | 근거 |
|---|---|
| 인증 `GET https://linear.app/oauth/authorize`. `client_id`, `redirect_uri`, `response_type=code`, `scope`(쉼표 구분), 권장 `state` | LD/oauth-2-0-authentication 「Redirect user access requests to Linear」 |
| 토큰 `POST https://api.linear.app/oauth/token`(form) | 같은 문서 「Exchange code for an access token」 |
| PKCE 지원(`S256`). PKCE면 교환·갱신에서 client secret이 선택 | 「PKCE」, 「Refresh an access token」 |
| `issues:create`는 이슈 생성·**수정**, 첨부 생성. `comments:create`는 새 댓글만(수정 불가). `read`는 항상 포함 | 「Redirect user access requests to Linear」 `scope` |
| `actor=user`(기본)는 인증한 사용자 이름으로 기록 | 같은 절 `actor`, LD/oauth-actor-authorization |
| 접근 토큰 기본 24시간. refresh token은 30일이며 갱신할 때마다 새 쌍과 새 30일. API 호출은 수명을 늘리지 않음 | 「Token lifetimes and renewal」, 「Refresh an access token」 |
| 갱신 성공 응답을 잃으면 최초 성공 후 30분 안에는 같은 refresh token으로 다시 시도 가능 | 「Refresh an access token」 |
| 폐기 `POST https://api.linear.app/oauth/revoke`(`token`, 선택 `token_type_hint`). 200·400·401 | 「Revoke an access token」 |
| redirect URI는 http·https 절대 URL이고 앱이 쓰는 값과 정확히 일치해야 함 | LD/oauth-app-manifests 「oauth.redirect_uris」, https://linear.app/.well-known/oauth-app-manifest.schema.json |

회사 관리자는 `localhost` 리디렉션을 허용하지 않는다(D55). 그래서 forge-ledger는 포트를 열지 않는다.

동작

1. 프로필을 정한다: `--profile`, 없으면 현재 저장소의 프로필(추적 도구가 Linear일 때), 그것도 없으면 Linear 프로필이 하나뿐일 때 그것. 정하지 못하면 오류. `client_id`, `redirect_uri`, 작업 공간은 기본 프로필이면 `FORGE_LEDGER_LINEAR_*` 환경 변수에서, 이름 있는 프로필이면 그 프로필의 `tracker`에서 읽는다(D83). `--client-id`, `--redirect-uri`가 있으면 그 값이 우선이다.
2. 인증 주소를 출력한다: `actor=user`, scope `read,issues:create,comments:create`, 무작위 `state`, PKCE `code_challenge`(S256), 등록한 값과 글자까지 같은 `redirect_uri`. 요청·교환·갱신에 client secret을 보내지 않는다.
3. 사용자는 아무 컴퓨터의 브라우저에서 열어 승인한다. 브라우저는 `<redirect_uri>?code=…&state=…`로 이동한다. 그 화면이 열리지 않아도 된다. 필요한 것은 **주소창의 주소**다.
4. 그 주소 전체를 터미널에 붙여 넣는다. 명령 인자가 아니라 표준 입력으로 받고(셸 기록에 남지 않게) 입력을 화면에 되비추지 않는다. 검사: 방식·호스트·포트·경로가 `redirect_uri`와 같고, `state`가 같고, `error` 값이 없고, `code`가 있다. 하나라도 어긋나면 교환하지 않는다.
5. `code`, `code_verifier`, `redirect_uri`, `client_id`로 토큰을 받는다. 코드가 만료됐으면 처음부터 다시 한다.
6. 작업 공간 URL 키와 사용자 id를 읽어 저장한다 **[실서버 확인 필요: R9]**. 프로필의 `workspace`와 다르면 `AuthError`(다른 작업 공간의 토큰)이고 저장하지 않는다.

- `login`은 입력을 받을 수 있는 터미널에서 **사람이** 실행한다. 에이전트가 대신 실행하지 않는다.
- scope를 올리는 일은 **실행 중 자동 승격이 아니다.** 4단계 실서버 점검에서 상태·담당자 변경이 거부되면(V2) 코드의 기본 scope를 `write`를 포함하게 바꾸고, 사용자는 다시 로그인한다.
- 인증 코드는 브라우저 방문 기록에 남고, 리디렉션 주소에 실제 서버가 있으면 그 서버의 요청 기록에도 남는다. PKCE가 걸린 코드는 `code_verifier` 없이 교환되지 않아야 한다. Linear가 이를 강제하는지 시험한다 **[실서버 확인 필요: R15]**. 리디렉션 주소를 고르는 기준은 11.2절이다.
- 리디렉션 대상 화면이 다른 주소로 넘기면 주소창에서 `code`가 사라질 수 있다 **[실서버 확인 필요: R14]**.

토큰 저장과 갱신

- 위치: 상태 폴더(`default_state_dir`, `L/ratelimit.py:151-161`) 아래 프로필별 파일(예: `auth/linear-<프로필>.json`). 폴더 0700, 파일 0600.
- 필드: `access_token`, `refresh_token`, `access_expires_at`, `refreshed_at`, `scope`, `client_id`, `workspace`, `user_id`. 프로필의 `client_id`나 `workspace`가 저장한 값과 다르면 토큰을 쓰지 않고 다시 로그인하라고 알린다.
- 훅과 여러 세션이 동시에 돈다(SessionStart는 동기화를 백그라운드로 띄운다, `P/hooks/session_start.py:218-221`). 갱신 순서: ① 잠금 파일(`fcntl`) 획득 ② 파일을 **다시 읽어** 다른 프로세스가 이미 갱신했으면 그 값을 사용 ③ 갱신 요청 ④ 새 쌍을 임시 파일에 0600으로 쓰고 `os.replace` ⑤ 잠금 해제. 원자적 교체는 `LocalLog.mark_sent`(`L/worklog.py:174-185`)와 같은 방식이다.
- 만료 5분 전부터 미리 갱신한다. API가 401을 주면 한 번만 강제 갱신해 다시 시도하고, 또 실패하면 `AuthError`다.
- 갱신 요청이 연결 문제로 실패하면 기존 파일을 그대로 두고 `UnavailableError`다. 다음 시도가 같은 refresh token을 쓰므로 30분 재시도 창을 쓸 수 있다.
- 서버가 갱신을 거부하면 `AuthError`와 `ledger auth linear login` 안내를 낸다. 마지막 갱신 뒤 30일이 지나면 같은 안내다.
- 두 번째 컴퓨터에서 로그인했을 때 첫 번째 컴퓨터의 토큰이 끊기는지는 모른다 **[실서버 확인 필요: R10, 4단계의 첫 선행 시험]**. 끊기면 **컴퓨터별 재로그인 안내**를 기본 대응으로 한다: 갱신 거부·401 안내에 "다른 컴퓨터에서 로그인하면 이 컴퓨터의 로그인이 끊긴다. 여기서 `ledger auth linear login`을 다시 실행하라"를 넣고 11.4절에 적는다. 로그인은 사람이 해야 하므로 끊긴 컴퓨터의 자동 동기화는 다시 로그인할 때까지 경고만 낸다.

명령(모두 `--profile`을 받는다)

| 명령 | 동작 | 종료 코드 |
|---|---|---|
| `ledger auth linear login` | 위 흐름 | 성공 0, 실패 2(프로필을 정하지 못하면 1) |
| `ledger auth linear status` | 프로필, 로그인 여부, 작업 공간, scope, 접근 만료, 재로그인 기한(마지막 갱신 + 30일), 상태 폴더 위치. 토큰 값은 내지 않는다. 호출하지 않는다 | 쓸 수 있으면 0, 로그인 필요면 2 |
| `ledger auth linear logout` | refresh token으로 폐기를 호출한다. 200 또는 400(공식 문서의 예: 이미 폐기됨)이면 파일을 지운다. 400의 다른 원인은 확인하지 않았으므로 400일 때는 Linear의 앱 연결 화면에서 확인하라고 한 줄 알린다. 그 밖에는 파일을 남기고 실패를 알린다(서버에 살아 있는 토큰을 잊지 않게) | 0 또는 2. 로그인 상태가 아니면 0 |

폐기를 refresh token으로 부를 때 접근 토큰까지 무효가 되는지는 확인하지 않았다 **[실서버 확인 필요: R10]**. 아니면 두 토큰을 차례로 폐기한다.

### 7.5 GitLab 연결

- 인증 헤더 `PRIVATE-TOKEN`(GD/user/profile/personal_access_tokens/ 「Use REST API」), API 접두 `/api/v4`.
- 주소와 토큰은 판정한 프로필의 연결에서 온다. 없으면 지금 Gitea처럼 허브에서 "토큰 없음"으로 건너뛴다(`L/hubcli.py:66-73`, `L/hubsync.py:290-291`).
- `GET /user`는 연결 확인의 조건이 아니다. 프로젝트 액세스 토큰에서의 동작을 확인하지 못했고, 지금 운영 코드도 `whoami()`를 부르지 않는다. 연결 확인은 `get_repo`로 한다. 진단에서 `whoami`를 부를 때 실패해도 경고로만 처리한다.
- 지금 `GiteaClient`의 방어를 같이 둔다: 리다이렉트 거부, 루프백 프록시 우회, 오류 문구의 토큰 가림, 잘못된 헤더 오류 문구 차단(`L/gitea.py:62-66, 178-188, 241-243`).

### 7.6 원격 주소 해석

`resolve_repo`는 원격 주소를 해석하기 **전에** 저장소 설정 판정에서 `forge`를 얻는다(지금은 주소를 먼저 해석하고 `ledger.yml`을 나중에 읽는다, `L/hubsync.py:137-142`). 원격 선택 규칙은 같다(`:109-119`).

- Gitea: 지금처럼 경로가 정확히 두 조각(`:87-89`).
- GitLab: 두 조각 이상. 마지막이 `name`, 앞 전체를 `/`로 이은 것이 `owner`다. 예: `git@gitlab.example.com:group/sub/project.git` → (`group/sub`, `project`). http(s) 원격이고 GitLab 연결 주소에 하위 경로가 있으면(서버를 하위 경로에 설치한 경우) 그 접두를 먼저 뗀다.
- API에는 전체 경로를 `/`까지 URL 인코딩해 한 조각으로 보낸다(`group%2Fsub%2Fproject`). 프로젝트 `id`는 숫자나 URL 인코딩한 경로다(GD/api/projects/ 「Retrieve a project」).
- GitLab 저장소는 `forge`가 `gitlab`으로 판정돼야 한다(`ledger.yml`, 프로필 파일의 저장소 항목, 또는 `ledger.yml`이 없을 때의 프로필 연결). 아니면 Gitea로 본다.

### 7.7 일반 터미널용 `ledger` 실행기

지금 명령은 `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py"`로만 부르고(`P/commands/work.md:9`) PATH에 둘 실행 파일이 없다. 로그인은 사람이 터미널에서 해야 하므로 4단계에서 실행기를 제공한다(D77). 설치 방식은 구현자가 정하되 다음을 지킨다.

- 일반 터미널에서 `ledger <명령>`으로 실행된다.
- Claude 세션과 **같은 프로필 파일과 상태 폴더**를 쓴다. 두 환경의 `FORGE_LEDGER_STATE_DIR`이나 XDG 변수가 다르면 한쪽의 로그인이 다른 쪽에 안 보이므로, `auth linear status`와 `profile show`가 위치를 보여 준다.
- 플러그인을 올린 뒤에도 옛 버전을 부르지 않는다. 그러지 못하면 다시 설치하라고 알린다.
- 실행기에는 비밀값을 저장하지 않는다. 로그인에는 토큰 환경 변수가 필요 없다. 터미널에서 다른 원격 명령을 쓰려면 토큰 환경 변수를 사용자가 직접 줘야 한다.

### 7.8 보안

- **노출 패턴:** `L/secrets.py:9-13, 34-48`에는 Linear 전용 패턴이 없다. OAuth 토큰의 접두어를 공식 근거에서 확인하지 못했다. **[실서버 확인 필요: R11]** 확인되면 `linear_token` 패턴을 더한다. OAuth 문서의 응답 예시 토큰에는 접두어가 없어(LD/oauth-2-0-authentication 「Response」) 모양으로 잡지 못할 수 있다. 그때의 방어는 대입 패턴(`L/secrets.py:26-32`), 상태 폴더 밖에 쓰지 않기, 출력에서 실제 값 가리기다. 시험에는 실제 토큰을 넣지 않는다.
- GitLab 패턴 `glpat-`는 이미 있다(`L/secrets.py:11`). 관리자는 접두어를 바꿀 수 있고 프로젝트·그룹 토큰도 따른다(GD/administration/settings/account_and_limit_settings/ 「Personal access token prefix」). 바꾼 설치라면 이 패턴에 걸리지 않는다 **[실서버 확인 필요: G5]**.
- **MCP 차단:** 지금은 도구 이름이 `mcp__plugin_forge-ledger_plane__`로 시작할 때만 검사한다(`P/hooks/pre_tool_use.py:18, 60-62`, matcher `P/hooks/hooks.json:15`). 사용자가 Linear MCP를 따로 붙이면 검사하지 않는다. 훅의 matcher를 `mcp__.*`까지 넓히고(2단계, D82), 3단계부터 훅 안에서 **서버 이름에** `plane`, `linear`, `gitea`, `gitlab` 중 하나가 들어 있으면 검사한다(대소문자 무시). 관계없는 MCP 서버는 막지 않는다. 이름에 이 단어가 없는 서버는 잡지 못하는 한계를 안내에 적는다.
- **사내 메모리 쓰기:** 그 서버 이름은 공개 저장소에 적을 수 없으므로 기본 대상이 아니다. 회사 프로필의 `secret_check_mcp`에 적으면 AI가 메모리에 쓰는 입력도 검사한다(D82). forge-ledger가 만든 기록 내용은 이와 별개로 **출력하기 전에** 검사한다.
- **알려진 한계와 위험:** ① `secret_check_mcp`에 적지 않은 서버는 검사하지 않는다 ② 프로필 파일이 깨지면 추가 목록이 적용되지 않는다 ③ PreToolUse의 검사는 비밀값 패턴(`find_secrets`, `P/hooks/pre_tool_use.py:15, 59, 62`)이며, forge-ledger가 자기 기록에 쓰는 더 넓은 노출 검사(`L/work.py:128-132`)와 같지 않다.
- 회사 주소, 작업 공간 키, 팀 키, client_id, 리디렉션 주소, 지시문의 회사 값, 토큰은 이 공개 저장소의 코드·문서·시험에 넣지 않는다. 시험과 문서의 주소는 `gitlab.example.com` 같은 문서용 이름만 쓴다.

## 8. 어댑터별 대응표

### 8.1 추적 도구: Plane · Linear

Plane 열은 지금 동작이다. Linear 열의 필드는 공식 스키마에 있는 것이며 동작은 실서버 점검 대상이다.

| 중립 개념 | Plane | Linear |
|---|---|---|
| `workspace` | 작업 공간 slug | 작업 공간 URL 키 **[R9]** |
| 프로젝트(`ProjectInfo`) | 프로젝트, `identifier` | **Linear Project**(저장소당 하나, D47). `identifier`에는 Project id **[R16]**. 한 Project는 여러 팀을 포함할 수 있고 이슈의 팀을 포함해야 한다(L14862) |
| 항목 코드 | `<identifier>-<sequence_id>`. 프로젝트 항목 목록에서 찾음(`L/plane.py:95-110`) | `Issue.identifier`(L13832). 접두어가 팀 키라 같은 팀의 모든 저장소가 같다. `issue(id: "ENG-123")`로 조회(L34127). 지금 `work`처럼 코드만 보고 처리하며, 이 저장소의 Project에 속하는지는 검사하지 않는다. 팀을 옮기면 코드가 바뀐다 **[R13]** |
| `ItemRef.id` / `revision` | `id` / `updated_at` | `id` / `updatedAt`(L14187) |
| 제목 | `name` | `title` |
| 상태 읽기 | `state` → 상태 `group`. `cancelled`→`canceled`. 모르는 그룹은 종류 없음 | `state.type`(L46017). 아래 표 |
| 상태 쓰기 | 그룹의 첫 상태(`L/statusmap.py:24-29`) | 같은 type의 팀 상태 중 `position`(L46009)이 가장 작은 것 → `stateId` |
| 담당자 | `assignees`(목록) | `assignee` 한 명(0 또는 1개 목록) → `assigneeId`(L18042). 점유 판정은 담당자로 한다. 작업자 구별에 쓰는 이슈 작성자는 아래 `next` 범위에서 쓴다 |
| 라벨 | id 목록 전체를 교체 | `addedLabelIds`·`removedLabelIds`. 라벨 만들기에 필요한 권한·방법은 **[R6]** |
| 하위 항목(`has_children`) | 목록의 `parent`로 계산 | `Issue.children`(L13586) |
| 차단(`blockers`) | 설명 첫 줄 `차단: <원천 키>`(6.3절) | 이 이슈를 막는 관계(`Issue.inverseRelations` L13844)의 상대 이슈 상태. `ref`는 상대 코드. 관계가 없으면 `None`(라벨 `blocked` 규칙). 관계 종류 값은 **[R7]**, 확인 실패면 항상 `None` |
| 댓글 읽기 | `comment_html`을 줄로, `actor`, `created_at` | `Issue.comments`(L13619)의 `body`, `user.id`, `createdAt`. `createdAt` 입력은 보내지 않는다 |
| 댓글 쓰기 | 줄마다 `<p>`(HTML 이스케이프) | `commentCreate`의 `body`(Markdown, L2977). 계약: 그린 것을 다시 읽으면 줄이 같다 **[R1]** |
| 본문 | `description_html` | `description`(Markdown, L14818). 범위 B는 본문을 쓰지 않는다 |
| 원천 표식 | `external_source`·`external_id`, 중복이면 409(`L/plane.py:350-357`) | 이번 범위에서 쓰지 않는다(8.6절) |
| 조건부 갱신 | 문서만: 다시 읽어 `updated_at` 비교(`L/plane.py:600-614`) | 6.4절 |
| 현재 주기 | cycle 조회(`L/plane.py:450-463`) | 팀의 `Team.activeCycle`(L39956), `startsAt`·`endsAt`(L5876, L5787). 이름과, 이 Project의 전체·완료 이슈 수를 얻는 방법은 **[R8]** |
| 사용자 | `users/me`의 `id`, `display_name` | `viewer`(L35764) |
| 인증 | `X-API-Key` | `Authorization: Bearer <접근 토큰>`(LD/graphql 「OAuth」) |
| 요청 방식 | REST | GraphQL 한 곳 `https://api.linear.app/graphql`(LD/graphql) |
| 오류 | HTTP 상태 | HTTP 상태와 `errors` 배열. **HTTP 200에도 오류가 있을 수 있으므로 `errors`가 있으면 전체를 실패로 본다**(LD/graphql 「Error handling」). 인증·권한·없음을 가르는 코드 값은 **[R12]** |
| 속도 제한 | 분당 50(공유 제한기) | OAuth 앱 사용자당 시간당 5,000회와 복잡도 한도, 단일 쿼리 10,000점. 초과는 429 `RATELIMITED` + `Retry-After`(LD/rate-limiting). 제한기는 분당 60으로 시작 |
| 목록 | `per_page` + cursor | `first`/`after` + `pageInfo`(LD/pagination). 보관 항목은 기본 제외 |

생성 요청(이슈, 댓글, 첨부)은 지금 Plane처럼 연결 오류·5xx에서 자동 재전송하지 않는다(`L/plane.py:315-317, 538, 578`).

`list_active_items`는 SessionStart마다 불린다(`P/hooks/session_start.py:193-208`). Linear에서 보이는 범위는 다음과 같다. 점유 중인 항목은 하나마다 댓글을 따로 읽으므로(`L/work.py:450-451`) 범위를 좁히면 호출도 준다.

| `next`의 칸 | Plane(그대로) | Linear |
|---|---|---|
| 점유 중(`started`) | 프로젝트 전체 | 저장소의 Project 안에서 **내가 작성했거나 나에게 배정된** 것(D76) |
| 착수 가능(`unstarted`) | 프로젝트 전체에서 제외 규칙 적용 | 저장소의 Project 전체에서 같은 제외 규칙 적용(D81) |

"나"는 로그인한 사용자다. Project가 없는 이슈(`Issue.project`가 null, L13971)는 나오지 않는다. 상태 type이 `unstarted`·`started`인 이슈만 거르고 라벨·담당자·작성자·하위 여부·차단을 한 번에 가져와 호출 수와 복잡도를 줄인다. 이슈 목록 필터는 담당자·Project 조건을 받는다(L34427). 작성자 조건은 `IssueFilter.creator`(L15061)이며, 두 조건의 OR 결합은 확인하지 않았다 **[R16]**. 안 되면 가져온 뒤 거른다. 완료 항목을 걸러도 `has_children`은 서버의 하위 목록으로 정하므로 "하위가 있으면 착수 가능에서 제외"(`L/work.py:427, 466`)가 유지된다.

Linear 상태 대응

| Linear `type` | 중립 종류(읽기) | 쓸 때 고를 수 있나 |
|---|---|---|
| `triage` | backlog | 아니오. 아직 받아들이지 않은 일이라 착수 가능으로 보이면 안 된다 |
| `backlog` | backlog | 예 |
| `unstarted` | unstarted | 예 |
| `started` | started | 예 |
| `completed` | completed | 예 |
| `canceled` | canceled | 예 |
| `duplicate` | canceled | 아니오. 중복 관계가 먼저 있어야 하는 예약 상태다(스키마 `IssueUpdateInput.stateId` L18130) |
| 그 밖 | 종류 없음 | 아니오 |

`duplicate`를 canceled로 읽으면 그 이슈에 막힌 일이 풀린다. 실제 일은 원본 이슈에 남아 있을 수 있다는 점은 받아들인다.

한 팀에 `started` 상태가 여럿이면(예: 진행·리뷰) `start`는 `position`이 가장 작은 것을 쓴다. 이미 다른 `started` 상태인 이슈도 그 상태로 옮긴다. 지금 Plane 동작과 같다. `fail`·`skip`을 Canceled로 바꾸는 것, 첫 `started` 상태를 쓰는 것, 상태 라벨을 자동으로 만드는 것은 사용자가 허용했다(D65).

### 8.2 저장 방식: `repo-ledger` · `agent-memory`

| 동작 | `repo-ledger`(지금) | `agent-memory` |
|---|---|---|
| `.ledger/` | 저장소에 커밋 | 만들지 않는다 |
| 도구·프로젝트 설정 | `ledger.yml` | 프로필 파일의 저장소 항목 |
| `init` | `.ledger/` 생성 | 프로필 파일의 저장소 항목(4단계, Linear) + 초기화 기록 안내 |
| `fact add` | `facts.md`에 쓰고 사실 ID 출력 | 기록 안내 출력. 사실 ID가 없고, 기존 사실과의 대조를 하지 않는다 |
| `decide`(추적 도구가 지원할 때) | 도구에 항목 + `history.md` | 도구에 항목 + 이력 대신 기록 안내 |
| `next` | "최근 결정"·"최근 사실" 칸 | 두 칸 대신 찾기 안내 한 줄 |
| SessionStart 요약 | `ledger.yml`·`history.md`에서 | 프로필 이름·저장소 항목 + 찾기 안내 한 줄(길이 제한에서 자르지 않는다) |
| `work` | 파일을 쓰지 않는다 | 같다. 댓글과 상태는 추적 도구에 남는다 |
| `plan` 전체, `migrate preview·apply` | 지금(Linear는 미지원) | 미지원(6.1절) |
| `migrate check` | 지금 | 같다 |
| 허브 `sync` | `ledger.yml`에서 키를 읽는다 | 저장소 항목에서 읽는다 |

**기록 안내.** `agent-memory`에서 파일에 쓰는 대신 표준 출력으로 내는 글이다.

```
forge-ledger: 파일에 쓰지 않았다. 아직 저장되지 않은 기록이다.
<프로필 instructions.record의 줄들. {kind}·{repo}를 채운 것>
----- 기록할 내용 시작 -----
종류: 사실
저장소: <저장소 이름>
내용: …
근거: …
----- 기록할 내용 끝 -----
```

- 내용은 출력하기 **전에** 비밀값을 검사한다. 걸리면 지금처럼 종료 코드 4이고 내용을 출력하지 않는다(`log add`는 지금의 거부 문구와 종료 코드).
- 종료 코드 0은 "내용을 만들었다"는 뜻이지 저장됐다는 뜻이 아니다. forge-ledger는 저장 여부를 확인하지 못한다. 그래서 첫 줄에 아직 저장되지 않았다고 적는다.
- 치환은 한 번만 한다. `{kind}`·`{repo}` 말고 다른 중괄호는 그대로 두고, 기록 내용은 지시문에 끼워 넣지 않는다.
- 전달 경로는 AI가 실행한 명령의 출력과 SessionStart 출력이다. 명령 문서(`P/commands/`)에는 "기록 안내가 나오면 그 지시대로 저장하고, 도구를 쓸 수 없으면 사용자에게 알린다"를 적는다. `ledger-plan`·`ledger-migrate` 스킬은 `agent-memory` 저장소에서는 시작하지 않고 미지원임을 알린다.
- 지시문 틀은 사용자 컴퓨터의 설정이므로 비밀값 검사 대상이 아니다.

다른 컴퓨터에서 이어받을 때 작업 상태·담당자·인계 댓글은 추적 도구(Linear)에서, 결정·사실·일지는 사내 메모리 검색에서 온다.

### 8.3 작업 일지

| 일지 대상 | `log add` | `log sync` | `log show` | `log init` | Stop 요구 |
|---|---|---|---|---|---|
| `plane` | 지금과 같다 | 지금과 같다 | 지금과 같다 | 지금과 같다 | `stop_worklog`를 따른다 |
| `agent-memory` | 비밀값 검사 → 기록 안내 출력. **로컬에도 Plane에도 쓰지 않는다.** 종료 0 | 아래 | 찾기 안내 한 줄, 종료 0 | 할 일이 없다고 알리고 종료 0 | 항상 끔. 사내 메모리 플러그인의 자체 Stop 훅에 맡긴다(D67). forge-ledger는 그 훅이 있는지 확인하지 않는다 |
| `off` | 기록하지 않는다고 알리고 종료 0 | 아래 | 일지를 쓰지 않는다고 알리고 종료 0 | 위와 같다 | 항상 끔 |

- `log`의 프로필은 **명령을 실행한 폴더**의 저장소로 판정한다. `--repo`는 저장소 이름 문자열일 뿐이라(`L/logcli.py:182-183`) 판정에 쓰지 않는다. 저장소 밖이면 경로 규칙만 적용하고, 없으면 기본 프로필이다.
- 로컬 대기 목록에는 대상이 `plane`일 때 만든 기록만 들어간다. 그래서 `log sync`는 실행한 폴더와 상관없이 지금처럼 대기 목록을 Plane에 보내도 회사 기록이 섞이지 않는다. `Entry` 형식과 대기 판정(`L/worklog.py:23-33, 164-167`)은 바꾸지 않는다(3.1절).
- `agent-memory`는 로컬 대기 목록이 없다. 메모리 도구를 쓸 수 없을 때 forge-ledger에는 그 기록이 남지 않는다.
- `log add`의 `--item`, `--at`과 저장소 이름은 기록 안내의 내용에 넣는다. 세션 식별자는 넣지 않는다.
- 허브의 일지 수집은 지금처럼 Plane만이다(`L/hubsync.py:460-527`). 회사 일지는 대시보드에 나오지 않는다.

**한 세션에서 회사 일과 개인 일을 섞는 것은 지원하지 않는 사용법이며, 섞으면 막지 못한다.** Stop 훅은 세션의 프로젝트 폴더로 판정하고, `log add`는 실행한 폴더로 판정한다. 개인 저장소에서 연 세션이 회사 일도 했다면 Stop 훅이 일지를 요구하고, 개인 폴더에서 실행한 기록에는 회사 일이 들어갈 수 있다. 회사 세션에서 대응 규칙 밖의 폴더에서 `log add`를 실행해도 Plane으로 간다. 11.5절에 안내한다. 프로필 대응을 설정하기 **전에** 만든 미전송 기록도 Plane으로 간다.

### 8.4 저장소: Gitea · GitLab

GitLab 열에서 **[G1]~[G3]** 표시는 응답 필드·값·헤더를 공식 문서로 대조하지 않은 것이다. 3단계에서 실제 응답으로 확인한다.

| 중립 개념 | Gitea(그대로) | GitLab |
|---|---|---|
| 접두·인증 | `/api/v1`, `Authorization: token` | `/api/v4`, `PRIVATE-TOKEN` |
| 저장소 | `/repos/{owner}/{name}` | `/projects/{URL 인코딩한 전체 경로}` |
| `RepoInfo` | `full_name`, `default_branch`, `html_url` | `path_with_namespace`, `default_branch`, `web_url` **[G2]** |
| 열린 이슈 | `…/issues?state=open&type=issues` | `/projects/:id/issues`, 열린 상태만(GD/api/issues/ 「List all project issues」). `number`=`iid`, `labels`는 이름 목록 **[G2]**. 비밀 이슈는 Reporter에게 보인다(권한 표 「View confidential issues」는 Planner부터) |
| 열린 MR → `PullInfo` | `…/pulls?state=open` | `/projects/:id/merge_requests?state=opened`(GD/api/merge_requests/ 「List project merge requests」). `number`=`iid`, `draft` **[G2]** |
| 실행 → `RunInfo` | `…/actions/runs` | `/projects/:id/pipelines`(GD/api/pipelines/ 「List project pipelines」). 기본 정렬 `id` 내림차순, 하위 파이프라인은 기본 제외 |
| 목록 넘김 | `page`·`limit` 50, `X-Total-Count`, 빈 목록 `null` | `page`·`per_page`. 다음 쪽 판단 헤더 **[G3]** |
| 속도 제한 | 분당 120, 429 `Retry-After` | 같은 재시도 규칙. 분당 120으로 시작 **[G3]** |
| 오류 | 401·403 → 인증, 5xx·연결 → 사용 불가 | 같음. 권한이 없는 비공개 프로젝트가 404로 보일 수 있으므로 404 안내에 토큰의 프로젝트 접근을 확인하라고 적는다 |

시각은 지금처럼 `to_utc_iso`(`L/adapters.py:139-157`)로 맞춘다. 허브의 네 가지 읽기는 서로 독립이라 파이프라인만 거부돼도 나머지는 반영된다(`L/hubsync.py:192-206`).

파이프라인 → `RunInfo` 번역

| `RunInfo` | 규칙 |
|---|---|
| `run_id`, `run_number` | 파이프라인 `id`(클수록 새것) |
| `status`, `conclusion` | `success`→(`completed`,`success`), `failed`→(`completed`,`failure`), `canceled`→(`completed`,`cancelled`), `skipped`→(`completed`,`skipped`). **그 밖의 값은 모두** `status`=원래 값, `conclusion`=`""`(끝나지 않음). `success`는 GD/api/pipelines/ 「List project pipelines」의 `status` 값에서 보았고, `failed`·`canceled`·`skipped`의 값 이름은 대조하지 않았다 **[G1]** |
| `event` | `source`가 `push`면 `push`, 아니면 `source` 그대로 **[G1]**. 예약·수동 파이프라인은 기본 브랜치 실패로 세지 않는다(Gitea에서 push만 세는 것과 같다) |
| `ref` | 브랜치 파이프라인은 `refs/heads/<ref>`. MR 파이프라인의 `refs/merge-requests/<iid>/…`는 그대로 |
| `workflow` | 빈 문자열(프로젝트의 파이프라인 정의는 하나로 본다). 파이프라인 이름은 묶음 키로 쓰지 않는다 |
| `head_sha`, `started_at` | `sha`, 시작 시각이 없으면 생성 시각 **[G2]** |
| `pull_numbers` | (a) `ref`가 `refs/merge-requests/<iid>/(head\|merge\|train)`이면 그 `iid` (b) 브랜치 파이프라인은 열린 MR 중 원본 브랜치가 같고 **현재 head 커밋도 같은** 것의 `iid`. MR 전용 파이프라인 설정이 없는 프로젝트의 실패를 놓치지 않기 위해서이고, 커밋 일치를 요구하는 것은 fork의 같은 브랜치 이름을 막기 위해서다 **[G1, G2]** |

`태그` 파이프라인의 `ref`도 `refs/heads/`가 붙을 수 있으나 기본 브랜치 이름과 같을 때만 세어지고 `event`가 `push`여야 한다. 태그 여부를 구분하는 필드가 있으면 태그는 `refs/tags/`로 만든다 **[G2]**.

### 8.5 허브와 화면

- DB 스키마(`L/hubstore.py:25-67`): `repo`에 `forge`를 더하고 `UNIQUE (forge, owner, name)`, `plane_workspace` → `tracker_workspace`, `tracker`를 더한다. `source.kind`는 `forge`·`tracker`·`worklog`, 엔터티 종류 `plane_project` → `tracker_project`. `SCHEMA_VERSION` 1 → 2. 버전이 다르면 DB를 지우고 다시 만든다(`:163-189`).
- **DB를 다시 만들면 `hub-worklog.json`(마지막 전체 수집 시각)도 무효로 해야 한다.** 이 파일은 DB 밖에 있어(`L/hubsync.py:460-476`), 그대로 두면 새 DB에는 최대 24시간 동안 최근 두 달의 일지만 있게 된다. 스키마 버전을 파일에 함께 적어 다르면 전체 수집한다.
- 코드 이름: `RepoRef.plane_workspace`·`plane_keys` → `tracker_workspace`·`tracker_keys`에 `tracker`·`forge` 추가(`L/hubsync.py:44-50`), `_sync_gitea`·`_sync_plane`·`_close_plane_rows`·`_repo_plane_workspace` 중립화, `_record_missing_path`는 저장된 `forge`·`tracker`를 쓴다.
- 저장소마다 `resolve_settings`로 도구, 연결, 프로젝트 키를 정한다. 지금 `_sync_plane`이 `ledger.yml`을 다시 읽어 제목을 얻는 곳(`L/hubsync.py:215`)도 같은 값을 쓴다. `ledger.yml`이 없는 `agent-memory` 저장소도 저장소 항목이 있으면 `sync --repo <경로>`로 등록한다.
- 어댑터는 연결마다 만든다. 한 번의 `sync`에서 저장소마다 다른 도구·서버를 쓸 수 있으므로 지금의 캐시(`L/hubsync.py:413-415`)는 (종류, 주소, 작업 공간)을 키로 한다.
- Linear의 프로젝트 키는 Linear Project id라 사람이 읽기 어렵다. 화면과 `status` 글에는 Project 이름을 보인다.
- **보이는 이름은 도구 이름을 유지한다.** `sync` 출력 `owner/name gitea: ok`(`L/hubcli.py:95-97`), `status` 글(`L/hubview.py:23-24, 172-189`), 화면(`P/dashboard/app.js:7, 31, 57, 113, 126`)은 Plane+Gitea에서 지금과 같다. GitLab은 "GitLab", "리뷰 대기 MR", Linear는 "Linear", "Linear Project"를 쓴다. SessionStart의 첫 줄(`P/hooks/session_start.py:81-84`)과 경고 문구(`:210`)도 같다. 갱신 시점 판단의 소스 이름(`:107`)은 역할 이름으로 바꾼다.
- 중립 이름은 **DB 안과 코드 안**에서만 쓴다. `status --json`과 `/api/v1/health`·요약 API로 나가는 소스 키(`sources`의 키, `health`의 `source`)는 지금처럼 **도구 이름**이다(Plane+Gitea면 `gitea`·`plane`, 그대로). 저장된 `repo.forge`·`repo.tracker`로 역할을 도구 이름에 대응시킨다. 새 값은 `gitlab`·`linear`다(`app.js`의 이름 표에 더한다). 이렇게 해야 D43이 지켜진다.
- SessionStart의 `next`는 지금 `.ledger/`가 있고 Plane 토큰이 있을 때만 돈다(`P/hooks/session_start.py:193`). 판정한 설정에 따라 바꾼다: 프로젝트 설정이 있고, Plane은 토큰, Linear는 로그인 파일이 있을 때다. 실패는 지금처럼 경고 한 줄이고 세션을 막지 않는다.
- 허브 DB는 사용자 컴퓨터의 상태 폴더에 있는 사본이다. 회사 저장소의 이슈·MR 제목도 그 로컬 DB에 들어가며 저장소에는 들어가지 않는다.

### 8.6 Linear 원천 표식 — 보류

이번 범위의 Linear 동작은 이슈를 만들지 않아 원천 표식이 필요 없다(D51). Linear 작업 일지나 범위 C를 만들 때를 위해 조사한 것만 남긴다.

- 이슈·댓글의 생성 입력과 조회 필드에는 임의의 외부 ID·custom field·metadata가 없다(스키마 `IssueCreateInput` L14790-14915, `CommentCreateInput` L2973-3038, `Issue`, `Comment`의 필드를 확인).
- 이슈의 후보: 고유 URL 첨부 + `attachmentsForURL`(L33171). 같은 URL의 `attachmentCreate` 갱신은 같은 이슈 안에서만이라(L19212, L1845) 중복 이슈 생성을 막지 못한다.
- 댓글의 후보: 본문의 표식 줄 + `CommentFilter.body`(L3065) 조회, 클라이언트 지정 `id`(L3005, 이슈는 L14834). 같은 `id`로 다시 만들 때의 동작은 확인하지 않았다.
- 확정하려면 V4, R4, R5를 확인해야 한다.

## 9. 단계별 완료 조건

각 단계는 앞 단계가 완료 조건을 만족한 뒤 시작한다. 모든 단계에서 `bash ci/run-checks.sh all`이 통과해야 한다.

### 시험 환경 (D69)

| 대상 | 환경 |
|---|---|
| Plane·Gitea | 지금까지의 실서버 점검 방식 |
| GitLab | 사용자가 줄 비공개 저장소 하나. 그 저장소에 없는 경우(하위 그룹, 실패한 파이프라인 등)는 가짜 서버로만 확인하고 그렇게 기록한다 |
| Linear | 사용자의 개인 작업 공간. OAuth 앱은 사용자가 등록한다 |
| 두 컴퓨터 | 이 VM의 상태 폴더 둘. 단 **host 이름이 같아** 착수 판정이 같은 컴퓨터로 본다(`L/work.py:142-144, 211-223`. 명령에 host를 바꾸는 옵션이 없다). 컴퓨터를 나눠야 하는 점검은 호스트 이름이 다른 컨테이너를 쓰거나, host를 받는 `work.start`·`work.end`를 시험 스크립트에서 부른다 |
| 두 사용자 | 확보한 환경이 없다. 남의 점유 거부와 `--take`는 가짜 서버로 확인한다 |
| 회사 GitLab·회사 작업 공간·사내 메모리 | 이 서버의 시험 대상이 아니다. 아래 "회사 적용 확인"에서 사용자가 회사 컴퓨터로 확인한다 |

### 계약 시험 (D60)

같은 시험 시나리오를 구현마다 돌린다. 추적 도구와 저장소 어댑터는 그리기·읽기까지 검사하도록 **HTTP 가짜 서버** 위에서 실행한다.

| 묶음 | 실행 대상 | 꼭 넣을 사례 |
|---|---|---|
| `WorkTracker` + `work`·`next` | Plane 어댑터 + FakePlaneServer(`T/fakes.py:94-441`), Linear 어댑터 + FakeLinear | 댓글 줄 왕복(`[착수] …`, `ref=`, 특수문자, 한글), 동시 착수 판정, 점유·넘겨받기, 재판정에서 내 착수 댓글 제외(6.4절), 상태 번역(`cancelled` 철자, triage·duplicate), 없는 상태면 댓글 전에 실패, 상태 라벨 추가·제거와 다른 라벨 보존, 차단 해제, 하위 있는 항목 제외, 오류 종류별 종료 코드. `next`의 보이는 범위는 도구별 사례로 따로 둔다(8.1절) |
| `PmAdapter` | 같음 | 프로젝트 없음, 주기 없음, 부분 실패 |
| `WorklogStore` | Plane 어댑터 | 지금 시험을 규격 시험으로 옮긴다. 두 번째 구현이 생기면 그대로 쓴다 |
| `ForgeAdapter` | Gitea + FakeGiteaServer(`T/hub_fakes.py:12-106`), GitLab + FakeGitLab | 여러 쪽 목록, 401·429·5xx·리다이렉트, 초안 MR, 번역한 실행을 `count_ci_failures`에 넣은 결과 |
| `RecordStore` + 명령 | `repo-ledger`, `agent-memory` | 같은 명령 흐름에서 `repo-ledger`는 지금과 같은 파일, `agent-memory`는 저장소 트리 변화 0건과 기록 안내. 비밀값이 든 입력은 둘 다 거부 |

`FakeLinear`는 GraphQL 한 곳의 응답, HTTP 200의 `errors`, 커서 넘김, 429를 흉내 내야 하므로 경로로 분기하는 `FakePlaneServer`를 재사용하지 못한다. `FakeLinear`·`FakeGitLab`의 동작은 가정이다. 실서버 점검에서 다른 것이 나오면 가짜부터 고치고 시험을 다시 돌린다.

### 1단계: 중립 규격과 Plane·Gitea 이전 (동작 변화 없음)

만드는 것: 중립 예외·데이터·규격, 어댑터 생성 모듈, Plane 어댑터(작업·문서·계획 관리·이전·일지), Gitea 정리, 설정의 `tracker`·`forge` 읽기(plane·gitea 외의 값은 "아직 지원하지 않음"), 허브 중립화(8.5절의 DB·코드 이름), 계약 시험 틀.

완료 조건

1. 기존 시험이 모두 통과한다. **허용하는 시험 수정:** 가짜 객체를 어댑터로 감싸기, 바꾼 내부 이름·시그니처, `DictSource`의 새 원천 규격(`T/fakes.py:43-65`), 허브 DB 스키마와 DB 안의 소스·엔터티 이름. **바꾸면 안 되는 기대값:** 사용자에게 보이는 문구, JSON 출력의 키, 종료 코드, Plane에 보내는 쓰기 요청의 순서와 본문, 이전 해시. 명령별 Plane 호출 횟수는 늘지 않는다.
   **허용하는 동작 변화는 하나다.** `ledger.yml`이 있는데 읽을 수 없으면 `work`도 설정 오류가 된다(6.9절).
2. 바꾸기 전 코드로 만든 기준값과 비교하는 시험: 작업·일지 댓글 HTML, 이전 해시 3종, `render_config` 출력, `next`·`plan check`·`status` 글 출력, SessionStart 출력이 같다. **이 기준값은 코드를 바꾸기 전에 가장 먼저 만든다.**
3. 실제 Plane 응답에서 민감값을 바꿔 만든 고정 자료(작업 댓글, 일지 댓글, 이전된 항목의 `차단:` 줄, 두 가지 댓글 표식)를 새 어댑터가 같은 결과로 읽는다.
4. 옛 허브 DB가 있는 상태 폴더에서 실행하면 등록 목록은 남고 DB가 다시 만들어지며 일지는 전체를 다시 수집한다.
5. Plane 실서버 점검이 전과 같은 결과다: ① 작업 주기 `start → note → verify → end` ② 작업 일지 `add → sync → show` ③ 허브 `sync`와 `status`. 추가로 바꾸기 전후를 비교한다: 같은 저장소의 `ledger next` 출력, 전체 기간 `log show --all`의 건수, 이전에 쓴 매니페스트와 적용 기록이 있으면 `migrate preview`의 종류별 개수(쓰지 않는 명령).

`T/e2e/run_p1_e2e.py`는 Plane 전용이며 그대로 Plane 점검에 쓴다.

### 2단계: 프로필 · 저장 방식 · 훅 정책

만드는 것: 프로필 파일 읽기와 `resolve_settings`, `ledger profile show`, `RecordStore` 두 구현, 일지 대상 라우팅, 훅 정책, 추가 비밀값 검사(D82, matcher 확장 포함), 명령 문서·스킬 안내, 사용자 안내(11.3, 11.5절). 이 단계에서 쓸 수 있는 도구는 Plane·Gitea뿐이다(`linear`·`gitlab`은 "아직 지원하지 않음"). 그래서 `agent-memory`는 Plane 저장소 항목을 손으로 적어 시험한다.

완료 조건

1. **프로필 파일이 없으면** 1단계 완료 조건 2의 기준값(명령·훅 출력과 쓰는 파일)이 그대로다. 파일이 있어도 대응이 없는 저장소는 같다.
2. 판정 시험: ssh·scp·https 원격의 같은 정규화, 저장소 항목 우선, 서로 다른 프로필을 가리키는 규칙 → 오류, 깨진 파일 → 기본 프로필로 돌아가지 않고 오류, 중복 키·`token` 키·`url`만 있는 연결 거부, `agent-memory` 저장소의 `ledger.yml` 거부.
3. `agent-memory`에서 `fact add`, `decide`, `log add`: 저장소 트리 변화 0건, 로컬 일지 파일 변화 0건, Plane 일지 요청 0건. 출력에 지시문·내용·"아직 저장되지 않음"이 있다. 비밀값이 든 입력은 내용을 출력하지 않고 거부한다. 그 뒤의 `log sync`가 그 내용을 보내지 않는다.
4. `agent-memory`의 `next`와 SessionStart에 찾기 안내 한 줄이 잘리지 않고 나온다.
5. `plan`과 `migrate preview·apply`가 `agent-memory`에서 요청 0건, 파일 변경 0건, 종료 코드 5다.
6. 훅 정책의 각 조합: 요약을 꺼도 환경 값 내보내기는 한다. 자동 동기화를 끄면 백그라운드 실행이 없다. Stop 끔이면 통과한다. 어떤 프로필에서도, 설정 파일이 깨져도 PreToolUse의 기본 대상 검사는 막는다. `secret_check_mcp`에 적은 서버의 도구 입력에 비밀값이 있으면 세션 프로필과 상관없이 막고, 적지 않은 서버는 막지 않으며, 프로필 파일이 없으면 지금과 같다.
7. 이 VM의 실제 Claude 세션에서 예시 지시문(저장 대신 임시 폴더의 파일에 적으라는 식)으로 AI가 기록 안내를 받아 그대로 따르는지 본다. 사내 메모리로의 시험은 여기서 하지 않는다(M1).

### 3단계: GitLab 읽기

만드는 것: GitLab 어댑터, 원격 해석(7.6절), `gitlab` 켜기와 `init --forge`, 환경 변수·userConfig(필수 해제 포함), 화면 이름, MCP 차단의 기본 이름 규칙, 사용자 안내(11.1절).

확인 저장소: 사용자가 준 비공개 저장소의 로컬 클론에 **Plane + `forge: gitlab`** 설정을 둔다. 로컬 `.ledger/`로 충분하며 그 저장소에 커밋할 필요는 없다.

완료 조건

1. `ForgeAdapter` 계약 시험이 두 구현에서 통과한다.
2. 원격 해석 시험: ssh·scp·https 형식, 하위 그룹 2단계 이상, 하위 경로 설치, Gitea의 기존 사례 불변.
3. 파이프라인 번역표의 모든 줄과 모르는 상태 값을 시험한다.
4. 시험 저장소를 `sync`한다. 열린 이슈·열린 MR 수가 GitLab 화면과 같고, 그 저장소에 있는 실패한 MR 파이프라인과 기본 브랜치 실패가 CI 실패 수에 반영된다. G1~G3, V5~V7, C1을 확인 가능한 만큼 기록하고, 시험한 서버의 종류와 버전을 함께 적는다.
5. 이름 있는 프로필 연결(`url` + `token_env`)로도 같은 결과다. 지정하지 않은 서버로 토큰이 가지 않는다.
6. Plane+Gitea 회귀가 없다.

### 4단계: Linear OAuth + 허브 읽기 + `work`·`next`

만드는 것: `auth linear` 명령(붙여 넣기)과 토큰 저장, `ledger` 실행기, Linear GraphQL 클라이언트와 `WorkTracker`·`PmAdapter`, `init --profile`, 미지원 오류, `work start`의 재판정과 취소(6.4절), SessionStart 분기, Linear 환경 변수·userConfig(D83, 필수 아님·`sensitive` 아님)와 `T/test_layout.py`의 userConfig 키 목록 갱신, Linear 노출 패턴(R11이 확인되면), 사용자 안내(11.2, 11.4, 11.5절).

**선행 시험**(구현을 크게 진행하기 전에, 작은 시험 코드로)

1. **R10(가장 먼저):** 상태 폴더 A에서 로그인 → 폴더 B에서 같은 사용자·같은 앱으로 로그인 → A의 API 호출과 갱신이 되는지. 끊겨도 4단계를 계속하며, 7.4절의 컴퓨터별 재로그인 안내를 기본 대응으로 넣고 결과를 사용자에게 알린다.
2. R14·R15: 붙여 넣기로 로그인이 되는지, `code_verifier` 없는 교환이 거부되는지.
3. R1·R3: 댓글 줄 왕복과 방금 쓴 댓글의 조회.

완료 조건

1. `WorkTracker`·`PmAdapter` 계약 시험이 두 구현에서 통과한다.
2. 인증 시험(가짜 서버): 붙여 넣은 주소의 `state`·경로·호스트 불일치와 `error` 값 거부, 두 프로세스 동시 갱신에서 갱신 요청 한 번, 응답 유실 뒤 재시도, 갱신 거부 안내, 폐기 성공·실패, 파일 권한, 프로필별 토큰 분리, 출력·로그에 토큰과 코드가 없음, 어떤 포트도 열지 않음.
3. Linear 저장소에서 `plan`의 모든 하위 명령, `decide`, `migrate preview·apply`가 **요청 0건, 파일 변경 0건**으로 종료 코드 5를 낸다(로그인 전에도).
4. `init --profile`: `agent-memory`는 프로필 파일만 바뀌고 저장소 트리 변화 0건, Linear 쓰기 요청 0건. 기존 파일의 주석과 지시문이 남는다. `repo-ledger`는 로컬 `.ledger/`만 만든다.
5. 실행기로 일반 터미널에서 로그인하고, Claude 세션에서 그 로그인을 쓴다.
6. 개인 작업 공간 실서버 점검: `start → note → verify → end(done·pause·fail·skip)`, `next`의 범위(내가 만든 것·나에게 배정된 것·남의 것·Project 밖 이슈), 컴퓨터를 나눈 동시 착수, 두 상태 폴더에서 `next`가 같은 결과, 허브 `sync`. Linear 항목(V2, R1~R3, R6~R16) 가운데 개인 작업 공간에서 확인할 수 있는 것을 기록하고 **scope를 확정한다.**
7. Plane+Gitea 회귀와 2·3단계의 완료 조건이 유지된다.

### 회사 적용 확인 (이 VM의 완료 조건 밖)

회사에서 쓰기 전에 사용자가 회사 컴퓨터에서 확인한다: 관리자의 OAuth 앱 등록과 그 리디렉션 주소로의 로그인(R14), G4·G5·G6, 시험용 이슈로 `work` 한 주기, 사내 메모리 플러그인에 기록하고 검색으로 되찾기(M1), `ledger profile show`로 회사 저장소가 회사 프로필인지.

## 10. 실서버 확인 항목

"V"는 공식 문서 확인에서 답을 찾지 못한 일곱 항목이다. "R"(Linear)·"G"(GitLab)·"C"(Claude Code)·"M"(사내 메모리)은 이 설계에서 추가로 생긴 항목이다. 실서버 확인에는 사용자가 준 자격을 쓰고, 결과를 이 문서의 후속 기록으로 남긴다(실제 식별 값은 적지 않는다). "시점"의 숫자는 단계, "회사"는 회사 적용 확인이다.

| ID | 확인할 것 | 시점 | 실패(또는 아니오)일 때 |
|---|---|---|---|
| V1 | redirect URI에 `127.0.0.1` 허용 여부 | **해당 없음** | `localhost` 콜백을 만들지 않는다(D55) |
| V2 | `read,issues:create,comments:create`로 `issueUpdate`의 `stateId`·`assigneeId`·라벨 변경이 되는가(첨부 갱신 부분은 보류) | 4 | 기본 scope를 `write` 포함으로 올리고 다시 로그인 |
| V3 | `actor=app`에서 사람을 담당자로 지정할 수 있는가 | 없음 | 설계는 `actor=user`라 쓰지 않는다. `actor=app`으로 바꾸자는 요구가 생길 때만 확인하고, 안 되면 `user`를 유지 |
| V4 | 같은 클라이언트 지정 `id`로 `issueCreate`·`commentCreate`를 다시 부를 때의 동작 | 보류(8.6) | 원천 표식을 확정할 때 정한다 |
| V5 | 비공개 GitLab 프로젝트 `GET /projects/:id`의 최소 역할 | 3 | 권장 역할이 Reporter이고 비공개 프로젝트는 구성원에게 보이므로 될 것으로 추론한다. 안 되면 토큰의 프로젝트·scope를 확인하고 필요한 최소 역할을 안내에 반영 |
| V6 | 프로젝트 액세스 토큰의 `GET /user` | 3 | 영향 없음(치명 오류로 보지 않음). 진단 문구만 정한다 |
| V7 | 「Project-based pipeline visibility」의 기본값 | 3 | Reporter는 이 설정과 무관하다. Guest·Planner 토큰을 허용하려 할 때만 필요 |
| R1 | 댓글 Markdown 왕복: `[착수] …` 첫 줄(대괄호 이스케이프 여부), `ref=`, 여러 줄, 코드 블록이 그대로 읽히는가. 본문 URL의 멘션 변환(LD/graphql 「Adding mentions in Markdown」) | 4 선행 | 어댑터의 그리기·읽기를 바꾼다(코드 블록, 이스케이프 해제). 어떤 방식으로도 왕복이 안 되면 첫 줄 기록 방식을 다시 설계 |
| R2 | 댓글 작성이 `Issue.updatedAt`을 바꾸는가 | 4 | 어느 쪽이든 6.4절의 `reload`로 동작한다. 결과를 가짜 서버에 반영 |
| R3 | 방금 만든 댓글이 바로 조회되는가, `createdAt` 순서가 작성 순서인가 | 4 선행 | 착수 확인에 짧은 재조회(횟수 제한)를 어댑터에 둔다. 순서를 믿을 수 없으면 동시 착수 보장(D36)을 Linear에서 낮춘다고 사용자에게 알린다 |
| R4 | `.invalid` 같은 URL 첨부를 받는가, `attachmentsForURL`에 바로 보이는가 | 보류(8.6) | 원천 표식을 확정할 때 정한다 |
| R5 | `CommentFilter.body`의 일치 방식과 반영 지연 | 보류(8.6) | 원천 표식을 확정할 때 정한다 |
| R6 | 라벨을 만드는 방법과 필요한 scope | 4 | 팀에 `paused`·`failed`·`skipped` 라벨을 미리 만들게 안내하고, 없으면 **댓글·상태를 바꾸기 전에** 실패한다. 또는 `write`로 올린다(사용자에게 확인) |
| R7 | 차단 관계의 종류 값과 방향 | 4 | `blockers`를 항상 `None`으로 두고 라벨 `blocked`만 쓴다. 이 경우 Linear 화면의 차단 관계가 `next`에 반영되지 않는다고 안내 |
| R8 | 현재 주기의 이름과, 그 주기에서 이 Project의 전체·완료 이슈 수를 얻는 방법 | 4 | 이름이 없으면 주기 번호로 만든다. 개수를 싸게 얻지 못하면 주기의 Project 이슈를 세거나 개수 없이 표시한다 |
| R9 | 로그인한 작업 공간의 URL 키를 읽는 쿼리 | 4 | 작업 공간 id로 비교하도록 설정 값을 바꾼다 |
| R10 | **같은 사용자가 두 번째 컴퓨터에서 로그인해도 첫 번째 컴퓨터의 토큰이 유지되는가**(문서의 "Updating an authorization-code app installation replaces its current access and refresh credentials"가 사용자 로그인에도 적용되는지, LD/oauth-2-0-authentication 「When credentials become invalid」). 함께: refresh token 폐기가 접근 토큰도 무효로 하는가 | **4의 첫 선행 시험** | 끊기면 **컴퓨터별 재로그인 안내**를 기본 대응으로 한다(7.4절). 폐기는 두 토큰을 차례로 폐기 |
| R11 | OAuth 토큰의 접두어 | 4 | 전용 패턴을 만들 수 없으면 7.8절의 다른 방어만 두고 한계를 안내 |
| R12 | 인증·권한 부족·없는 항목의 `errors` 코드와 HTTP 상태 | 4 | 모르는 코드는 `ServiceError`(종료 2). 변경 거부로 단정하지 못하면 6.4절의 자동 취소를 하지 않는다 |
| R13 | 팀을 옮긴 이슈를 옛 코드로 조회할 수 있는가 | 4 | 안 되면 "항목 없음"으로 끝내고 새 코드를 쓰라고 안내. 되면 돌려받은 코드가 다를 때 알린다 |
| R14 | 관리자가 등록한 리디렉션 주소로 승인했을 때 주소창에 `code`·`state`가 남는가(대상 화면이 다른 주소로 넘기지 않는가). Linear가 받는 주소의 형태(열리지 않는 이름의 https 주소 등) | 4 선행, 회사 | 관리자에게 다른 주소의 등록을 요청한다. 어떤 주소로도 안 되면 멈추고 사용자에게 알린다(대체 인증은 없다, D55) |
| R15 | PKCE로 받은 코드를 `code_verifier` 없이, 또는 틀린 값으로 교환하면 거부되는가 | 4 선행 | 거부되지 않으면 멈추고 사용자에게 알린다. 코드가 남지 않는(실제 서버가 없는) 리디렉션 주소만 허용할지 정한다 |
| R16 | Linear Project를 id·이름으로 찾는 방법과 속한 팀 목록, `IssueFilter`의 Project·담당자·작성자 조건과 그 OR 결합(스키마 설명은 담당자·Project 조건을 언급한다 L34427, `creator`는 L15061), 이슈 작성자 필드 | 4 | OR가 안 되면 Project의 진행 중 이슈를 모두 가져와 코드에서 거른다. 이름 검색이 안 되면 `--project`는 id만 받는다 |
| G1 | 파이프라인 `status`·`source`의 값 이름, MR 파이프라인의 `ref` 모양 | 3 | 번역표를 실제 값에 맞춘다. 모르는 값은 "끝나지 않음" |
| G2 | 프로젝트·이슈·MR·파이프라인 응답의 필드 이름(`iid`, `draft`, 원본 브랜치, head 커밋, 태그 구분 등) | 3 | 어댑터와 가짜 서버를 맞춘다. 브랜치 파이프라인을 MR에 잇지 못하면 MR 파이프라인만 센다고 안내 |
| G3 | 목록 넘김 헤더와 속도 제한 응답 | 3 | 받은 개수가 쪽 크기보다 작을 때 끝내는 방식으로 대체 |
| G4 | 회사 GitLab의 버전(공식 문서는 최신판 기준) | 회사 | 그 버전의 문서(`GD/<버전>/…`)로 토큰·권한·API를 다시 대조하고, 다르면 어댑터를 고친다 |
| G5 | 회사 GitLab이 토큰 접두어를 바꿨는지, 토큰 생성을 제한하는지 | 회사 | 접두어를 바꿨으면 노출 패턴의 한계를 알린다. 접두어 자체가 회사를 드러낼 수 있으므로 공개 저장소에 넣지 않는다 |
| G6 | 회사 컴퓨터(VPN)에서 `sync`가 되는가: 사설 인증서, 프록시 | 회사 | 이 설계에는 인증서·프록시 설정이 없다. 막히면 필요한 설정을 더한다. 인증서 검증을 끄는 설정은 두지 않는다 |
| C1 | `plane_mcp_url`이 비어 있을 때 Claude Code의 플러그인 `.mcp.json` 처리 | 3 | 오류가 나면 번들 MCP 선언을 없애고 Plane MCP는 사용자가 따로 등록하게 안내(Plane 사용자 환경이 달라지므로 사용자에게 먼저 확인) |
| M1 | AI가 기록 안내를 받아 사내 메모리 플러그인에 실제로 저장하는가, 찾기 안내로 다른 컴퓨터에서 되찾는가. 실제 회사 메모리에 쓰므로 사용자가 직접 확인한다 | 회사 | 프로필의 지시문 틀을 고친다. 그래도 저장이 빠지면 방식을 사용자와 다시 정한다 |

## 11. 사용자 안내

배포 문서에 옮길 내용이다. 화면 이름은 공식 문서 기준이며 설치한 버전에서 다를 수 있다.

### 11.1 GitLab 토큰 발급 (직접 설치, Free)

1. 저장소가 하나면 **프로젝트 액세스 토큰**: 프로젝트 → Settings → Access tokens → Add new token. 만드는 사람은 Maintainer 또는 Owner여야 한다.
   한 그룹의 여러 저장소면 **그룹 액세스 토큰**: 그룹 → Settings → Access tokens. Owner가 만든다. 둘 다 직접 설치의 Free에서 쓸 수 있다(GD/user/project/settings/project_access_tokens/ , GD/user/group/settings/group_access_tokens/ ).
2. 역할 **Reporter**. Guest는 직접 설치의 비공개 프로젝트에서 MR을 볼 수 없다(GD/user/permissions/ 「Project merge requests」). 파이프라인도 Reporter면 설정과 무관하게 보인다(GD/ci/pipelines/settings/ ).
3. scope **`read_api`만** 선택한다(GD/security/tokens/access_token_scopes/ ). `api`는 쓰기까지 되므로 고르지 않는다.
4. 만료일은 **365일 이내**로 정한다. 만료 전에 Rotate로 새 값을 받아 설정을 바꾼다.
5. 플러그인 설정에 `gitlab_url`(예: `https://gitlab.example.com`)과 `gitlab_token`을 넣는다. 토큰을 저장소·대화·로그·프로필 파일에 붙여 넣지 않는다.
6. 저장소의 `forge`가 `gitlab`인지 `ledger profile show`로 확인하고 `ledger sync`로 확인한다.

토큰을 만들 수 없으면 관리자에게 토큰 생성 제한 여부를 확인한다. 여러 그룹에 걸치면 개인 액세스 토큰이 필요하지만, 그 사용자가 접근하는 모든 프로젝트에 닿는다. 시험 저장소가 GitLab.com에 있으면 직접 설치와 다르다: 프로젝트 액세스 토큰은 유료 요금제가 필요하므로(GD/user/project/settings/project_access_tokens/ 서두) 무료라면 `read_api`만 준 개인 액세스 토큰을 쓴다.

### 11.2 Linear OAuth 앱 등록 (작업 공간 관리자, 한 번)

1. 작업 공간에서 **Settings → Administration → API**를 연다. 관리자 권한이 필요하다(https://linear.app/docs/api-and-webhooks 「Create a webhook」).
2. OAuth 애플리케이션을 새로 만든다.
   - 이름: `forge-ledger` 등. 이름에 "Linear"와 `http://`·`https://`를 넣을 수 없다. 개발자 이름과 홈페이지 URL도 입력한다(LD/oauth-app-manifests 「oauth.client_name」, 「developer.name」, 「oauth.client_uri」).
   - 배포 범위: **private**(이 작업 공간 전용).
   - Redirect URI: **회사가 허용하는 주소**를 관리자가 정한다(`localhost`는 쓰지 않는다). 고르는 기준: 회사가 관리하는 주소나 실제로 열리지 않는 주소를 쓴다. 남이 운영하는 도메인은 쓰지 않는다(인증 코드가 그 서버에 전달된다). 그 주소의 화면이 다른 주소로 넘기지 않아야 한다.
   - grant: authorization code만. client credentials는 켜지 않는다. webhook은 끈다.
3. 사용자에게 **Client ID와 등록한 Redirect URI**를 전달한다. 둘 다 비밀값이 아니다. Client secret은 forge-ledger에 쓰지 않으므로 전달하지 않는다.

시험용 개인 작업 공간에서는 사용자가 같은 절차로 직접 등록한다. 관리자가 등록할 수 없으면 대체 수단은 없다(D55).

### 11.3 프로필 설정 (컴퓨터마다 한 번)

개인 저장소만 쓰면 아무것도 하지 않는다. 회사 저장소를 쓸 때:

1. 프로필 파일(7.1절의 예)을 만든다. 회사 값(주소, 작업 공간, Client ID, Redirect URI, 지시문의 도구 이름)은 이 파일에만 적는다. 토큰은 적지 않는다.
2. **회사 저장소를 클론하기 전에** 회사 GitLab 호스트 전체를 가리키는 `rules` 항목(`remote: "<회사 GitLab 호스트>/*"`)을 넣는다. 새로 클론한 저장소가 기본 프로필로 판정돼 일지가 개인 Plane으로 가는 것을 막는다.
3. 회사 프로필의 `secret_check_mcp`에 사내 메모리 플러그인의 MCP 서버 이름을 적는다. 이름은 이 파일에만 적는다.
4. 회사 저장소에서 `ledger profile show`를 실행해 회사 프로필인지, 추가 검사 목록이 보이는지 확인한다.

### 11.4 Linear 로그인

1. 프로필에 `tracker`의 `workspace`, `client_id`, `redirect_uri`를 적는다(`client_id`, `redirect_uri`는 인자로도 줄 수 있다).
   기본 프로필이면 프로필 파일 대신 환경 변수 `FORGE_LEDGER_LINEAR_*`나 플러그인 설정 `linear_workspace`·`linear_client_id`·`linear_redirect_uri`로 준다. 플러그인 설정 값은 Claude 세션에만 전달되므로 터미널 로그인에는 환경 변수를 직접 준다.
2. **터미널에서 직접** `ledger auth linear login --profile <이름>`을 실행하고 출력한 주소를 브라우저로 연다. 승인 화면의 작업 공간이 맞는지 확인한다.
3. 승인하면 브라우저가 리디렉션 주소로 이동한다. 화면이 열리지 않아도 된다. **주소창의 주소 전체를 복사해 터미널에 붙여 넣는다.** 이 주소에는 일회용 인증 코드가 있으니 다른 곳에 붙이지 않는다.
4. `ledger auth linear status`로 확인한다. 30일 동안 한 번도 갱신되지 않으면(그동안 forge-ledger를 쓰지 않으면) 다시 로그인한다. 그만 쓸 때는 `ledger auth linear logout`.

로그인은 컴퓨터(상태 폴더)마다 한다. 다른 컴퓨터에서 로그인한 뒤 이 컴퓨터의 로그인이 거부되면 여기서 다시 로그인한다(R10의 결과에 따라 이 문장을 확정한다).

### 11.5 저장소 설정과 사용

- 회사 저장소: 로그인한 뒤 `ledger init --profile <이름> --tracker linear --forge gitlab --project <Project 이름>`. 저장소에는 파일이 생기지 않는다. **컴퓨터마다 한 번** 실행한다.
- 개인 저장소는 지금처럼 `ledger init`.
- Linear 이슈는 저장소의 **Project에 넣는다.** Project가 없는 이슈는 `next`에 나오지 않는다. 진행 중 칸에는 내가 만들었거나 나에게 배정된 이슈만 나온다.
- `end --fail`·`--skip`은 이슈를 Canceled로 바꾸고, `paused`·`failed`·`skipped` 라벨이 없으면 만든다.
- 회사 일지·결정·사실은 AI가 기록 안내를 받아 사내 메모리에 저장한다. forge-ledger는 저장을 확인하지 않으므로 AI의 결과 보고를 확인한다. 회사 프로필에서는 forge-ledger가 일지를 요구하지 않는다. 사내 메모리 플러그인의 Stop 훅이 켜져 있는지 확인한다.
- **한 세션에서 회사 일과 개인 일을 섞지 않는다.** 지원하지 않는 사용법이다(8.3절).
- Linear MCP 서버를 직접 붙일 때는 서버 이름에 `linear`가 들어가야 비밀값 쓰기 차단이 적용된다. 사내 메모리에 쓰는 내용은 회사 프로필의 `secret_check_mcp`에 서버 이름을 적어야 검사한다.
- Linear나 GitLab을 쓰는 저장소와 회사 저장소는, 그 저장소를 쓰는 모든 컴퓨터의 플러그인을 먼저 새 버전으로 올린다.
- 한 상태 폴더를 옛 버전과 새 버전 플러그인이 번갈아 쓰면 허브 DB를 서로 다시 만든다. 같은 컴퓨터에서는 버전을 맞춘다.
- Linear 저장소에서 `plan`·`decide`·`migrate`는 아직 지원하지 않는다. 결정을 남기려면 `ledger fact add`를 쓰거나 사내 메모리에 직접 기록한다.

## 12. 구현자에게 맡기는 것

- 모듈·파일 이름과 배치. 6절의 규격 이름·시그니처는 구현하면서 이유를 적고 다듬을 수 있으나 6절의 세 원칙, 3.1절의 호환 요구, 1단계의 "바꾸면 안 되는 기대값", 7.1절의 판정·안전 규칙은 바꾸지 않는다.
- 규격에 자리가 보이지 않는 이전 보조 처리(예: 결정 본문 HTML을 만드는 `_decision_body`, `L/migrate_apply.py:288-290`)를 어느 쪽에 둘지. 해시 호환(6.7절)은 지킨다.
- 프로필 파일의 경로와 그 경로를 바꾸는 환경 변수 이름. 중복 키 검사를 YAML 읽기에 더하는 방법.
- `init --profile`이 주석과 지시문을 보존하며 프로필 파일을 고치는 방법.
- 기록 안내의 정확한 문구(8.2절의 요소는 모두 넣는다), 찾기 지시문 한 줄의 최대 길이와 넘칠 때의 오류.
- `ledger` 실행기의 설치·갱신 방식(7.7절의 요구는 지킨다).
- 붙여 넣기 입력을 되비추지 않고 받는 방법.
- GraphQL 쿼리 모양, 쪽 크기(복잡도 한도 안에서), 캐시 방법.
- Linear Markdown의 그리기·읽기 세부(계약과 R1 결과를 만족).
- 플러그인 `userConfig` 기본값이 환경 값으로 실제 전달되는지에 기대는 처리가 있으면 구현할 때 확인한다.
- 가짜 서버의 내부 구조와 계약 시험의 구성 방식.
- GitLab의 열린 MR 목록을 파이프라인 번역에 다시 쓰는 방법(추가 호출 또는 한 번의 대조 안에서의 캐시).
