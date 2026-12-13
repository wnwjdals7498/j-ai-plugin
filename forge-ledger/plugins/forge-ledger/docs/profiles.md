# 프로필과 저장 방식

개인 저장소만 사용한다면 설정 파일 없이 기본 프로필을 사용합니다. 기본값은 `repo-ledger` 저장 방식과 `plane` 일지입니다. 회사 저장소를 클론하기 전에 모든 컴퓨터의 플러그인을 0.4.0으로 업데이트하세요. 0.2.0보다 이전 버전은 프로필 파일을 무시하므로 회사 일지가 Plane으로 갈 수 있습니다. 같은 상태 폴더를 쓰는 플러그인도 버전을 맞추세요. 버전이 다르면 허브 데이터베이스를 서로 다시 만들 수 있습니다.

## 컴퓨터마다 설정

프로필 파일은 저장소 밖에 두고 권한 `0600`을 권장합니다. 파일 경로의 우선순위는 `FORGE_LEDGER_PROFILES_FILE`, `XDG_CONFIG_HOME/forge-ledger/profiles.yml`, `HOME/.config/forge-ledger/profiles.yml`입니다. Windows의 위치와 경로 형식은 [Windows 안내](windows.md)를 따르세요. `FORGE_LEDGER_PROFILES_FILE`과 `XDG_CONFIG_HOME`은 절대 경로로 지정하세요. 파일에 토큰 값을 쓰지 마세요. 연결에 `url`을 적으면 그 연결의 토큰이 들어 있는 환경 변수 이름을 `token_env`에 함께 적어야 합니다.

다음은 복사 가능한 완전한 파일입니다. `~/profile-test`는 저장소 밖의 경로 규칙이며 `~/profile-test/sample`은 저장소 항목입니다. 실제 환경에 맞게 경로와 지시문을 바꾸세요. Plane과 Gitea의 주소와 인증은 각각 표준 환경 변수 `FORGE_LEDGER_PLANE_URL`, `FORGE_LEDGER_PLANE_WORKSPACE`, `FORGE_LEDGER_PLANE_TOKEN`, `FORGE_LEDGER_GITEA_URL`, `FORGE_LEDGER_GITEA_TOKEN`을 사용합니다. `example-memory`는 메모리 도구의 가상 이름입니다.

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

`repos`의 `plane.projects`에는 프로젝트의 `key`, `title`, `default`를 손으로 적습니다. 메모리 저장 방식에서는 저장소 안에 `.ledger/ledger.yml`을 두지 않습니다. 규칙만 일치해도 일지와 훅 정책이 적용되고 `fact add`는 저장소 항목 없이 동작합니다. `next`, `decide`, 허브 동기화에는 저장소 항목이 필요하며, 항목이 없을 때 `next`와 `decide`는 종료 코드 1을 반환합니다.

원격 규칙도 클론 전에 추가하세요. 예를 들어 `remote: "<원격-호스트>/*"`는 자리표시자이며 실제 호스트로 바꾸어야 합니다. 원격 주소는 호스트와 경로로 정규화되고 `*`는 경로 구분자를 포함해 일치합니다. 저장소 항목이 규칙보다 우선하며 서로 다른 프로필의 규칙이 동시에 일치하면 오류입니다. 일치하지 않으면 기본 프로필입니다.

저장소에서 다음 기존 플러그인 실행기로 판정 결과와 추가 검사 목록을 확인하세요. `${CLAUDE_PLUGIN_ROOT}`는 플러그인 실행 환경에서 제공하는 경로입니다. 일반 셸에서는 설치된 플러그인 폴더의 실제 경로로 바꾸세요.

```bash
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" profile show
```

다른 경로는 명령 끝에 `--repo <경로>`를 붙입니다. 출력의 프로필, 판정 근거, 저장 방식, 일지 대상, 훅 정책, 설정과 상태 폴더를 확인하세요. `ledger profile show`는 토큰 값을 출력하지 않습니다.

메모리 저장소를 등록하려면 위 예시처럼 프로필 파일의 `repos` 항목을 직접 작성하세요. GitLab 연결은 [GitLab 안내](gitlab.md)를 따르세요. Linear 연결이 필요한 명령은 아직 지원하지 않으며 종료 코드 5를 반환합니다. 설정 오류는 종료 코드 1을 반환합니다.

## Plane MCP(선택)

Plane MCP(Claude가 `mcp__plane__*` 도구로 Plane을 직접 읽고 쓰는 연결)는 선택 기능입니다. 플러그인이 자동으로 등록하지 않으므로 쓰려면 직접 등록합니다. 등록하지 않아도 `ledger` 명령·훅·대시보드는 Plane API를 직접 호출하므로 그대로 동작합니다. 영향을 받는 것은 Claude가 `mcp__plane__*` 도구로 Plane을 조작하는 일뿐입니다.

설치 옵션 `plane_mcp_url`은 플러그인이 MCP를 등록하는 데 쓰이지 않습니다. 직접 등록한 주소를 적어 두는 곳이며, 비어 있으면 SessionStart가 세션마다 한 줄 경고를 냅니다(네트워크 호출 없음). 그래서 두 가지에 주의하세요.

- 옵션만 채우고 아래 명령으로 등록하지 않으면 경고만 사라지고 `mcp__plane__*` 도구는 생기지 않습니다.
- 이미 `claude mcp add`로 등록했다면 옵션에도 같은 주소를 적으세요. 경고가 사라집니다. MCP를 쓰지 않는다면 경고는 무시해도 됩니다.

옵션에는 `https://<PLANE_HOST>/http/api-key/mcp`처럼 `/http/api-key/mcp`로 끝나는 주소를 적습니다.

등록 명령(한 줄이라 bash·PowerShell 모두 그대로 붙여 넣을 수 있습니다. 자리표시를 실제 값으로 바꾸세요):

```text
claude mcp add --transport http --scope user plane "<PLANE_MCP_URL>" --header "Authorization: Bearer <PLANE_API_KEY>" --header "X-Workspace-slug: <PLANE_WORKSPACE>"
```

서버 이름은 `plane`으로 두세요. 비밀값 검사 훅이 서버 이름에 `plane`이 든 MCP 입력을 기본으로 검사합니다. 키가 셸 기록에 남는 점에 유의하세요.

**0.4.1에서 달라진 점**: 이전에는 `plane_mcp_url`을 지정하면 플러그인이 MCP를 `plugin:forge-ledger:plane`으로 자동 등록했고 도구 이름은 `mcp__plugin_forge-ledger_plane__*`였습니다. 0.4.1부터는 자동 등록이 없으므로 위 명령으로 한 번 등록해야 하고, 도구 이름은 `mcp__plane__*`가 됩니다. 값을 비워 둔 사용자는 "Invalid MCP server config" 오류 대신 위 경고만 봅니다.

## Outline 문서 연결

문서를 Outline에 두려면 프로필의 `docs` 연결과 저장소의 `.ledger/ledger.yml`을 함께 설정합니다. `docs`를 적지 않으면 `plane`이며 기존 동작과 같습니다.

```yaml
profiles:
  team:
    storage: repo-ledger
    worklog: plane
    tracker:
      kind: plane
    forge:
      kind: gitea
    docs:
      kind: outline
      url: "https://<OUTLINE_HOST>"
      token_env: TEAM_OUTLINE_TOKEN
      allow_plaintext_hosts: []
```

- 주소와 키는 표준 환경 변수 `FORGE_LEDGER_OUTLINE_URL`, `FORGE_LEDGER_OUTLINE_TOKEN`으로도 줄 수 있습니다. 파일에 키 값을 쓰지 마세요.
- `http://` 주소는 호스트가 `allow_plaintext_hosts`(또는 환경 변수 `FORGE_LEDGER_OUTLINE_PLAINTEXT_HOSTS`, 쉼표 구분)에 있을 때만 키를 보냅니다. 목록에 없으면 요청 전에 거부합니다. 같은 컴퓨터(루프백)는 항상 허용합니다. VPN 안의 주소만 목록에 넣으세요.
- 키는 `ol_api_` 접두어로 발급하고 범위를 좁힙니다. 필요한 경로는 `auth.info`, `collections.list`, `documents.info`·`list`·`create`·`update`, `comments.create`·`list`입니다. `documents.delete`는 주지 않습니다.
- 저장소의 `.ledger/ledger.yml`에는 `docs: outline`과 `outline:` 아래 `collection:`(컬렉션 이름 또는 id)을 적습니다. 저장소당 컬렉션은 1개입니다. 모든 컴퓨터의 플러그인을 올린 다음에 이 키를 추가하세요(옛 플러그인은 모르는 키를 거부합니다). 프로필 `docs.kind`와 `ledger.yml`의 `docs`가 다르면 충돌 오류입니다.
- 저장소 항목(`repos`)에는 `docs: outline`과 `docs_collection:`을 적을 수 있습니다.
- 플러그인 설치 옵션 `outline_url`·`outline_api_key`(선택, 키는 sensitive)에 적으면 세션 시작 훅이 각각 `FORGE_LEDGER_OUTLINE_URL`·`FORGE_LEDGER_OUTLINE_TOKEN`으로 내보냅니다. 프로필의 `docs` 연결이 있으면 그 값이 우선합니다. 주소와 키 중 한쪽만 적으면 기본 연결을 쓰지 않도록 둘 다 비우고 세션 시작에 경고합니다. 옵션을 비워 두면 기존 사용자에게 아무 영향이 없습니다.

### `docs: outline` 전환 순서

`.ledger/ledger.yml`은 모르는 키를 거부하므로 다음 순서를 지킵니다.

1. 이 저장소를 쓰는 모든 컴퓨터와 서버의 forge-ledger 플러그인을 먼저 업그레이드합니다.
2. 그다음 `.ledger/ledger.yml`에 `docs: outline`과 `outline.collection`을 추가하고 `method_version`을 올립니다. `docs:`를 넣지 않은 저장소는 계속 `plane` 동작입니다.
3. `ledger doc init`으로 상위 문서 5개를 만들고 `ledger sync`로 허브에 문서를 수집합니다.

### 허브 수집과 복원

`ledger sync`는 평시에 직전 수집 이후만 읽는 증분 대조입니다. `ledger sync --full-commits`는 직전 수집 지점을 무시하고 커밋과 작업 상세(관계·댓글의 `[문서]` 기록)를 처음부터 다시 읽습니다. 허브 DB를 지웠거나, Plane의 라벨·상태 이름을 바꾼 뒤 허브 표시에 반영하고 싶을 때(이름 표를 서버에서 다시 읽습니다), 상한 때문에 `불완전 동기화` 경고가 나올 때 사용합니다. 호출이 많으므로 평소에는 쓰지 않고, 상한에 닿으면 `outline.links_since_commit`으로 시작 지점을 정할 수도 있습니다.

세션 시작 요약은 서버를 부르지 않고 허브 DB와 저장소 파일만 읽습니다(1초 안에 끝나며 실패해도 세션은 계속됩니다). Plane·Outline이 응답하지 않아도 첫 줄의 `마지막 수집 N분 전`과 함께 캐시를 바로 보여 주고, 갱신은 별도 백그라운드 `ledger sync`가 맡습니다. 요약에는 DB에서 `병렬 시작 가능 N건`, `경고: 고정 문서 변경됨: …`(D8), `경고: 불완전 동기화: …`와 진행 중(`started`) 작업(`진행 중`)이, 저장소 파일에서 `최근 결정`·`최근 사실`이 나옵니다. 허브에 등록하지 않은 저장소는 `허브 미등록: ledger sync로 …` 안내 한 줄이 나옵니다. `ledger status`도 같은 DB만 읽으며 소스별 `마지막 성공` 시각과 같은 경고를 보여 줍니다. 점유자·인계가 필요하면 Plane을 직접 읽는 `ledger next`를 쓰세요. 연결된 작업·문서·커밋은 `ledger trace <작업코드|urlId|해시>`로 DB에서 바로 조회합니다(네트워크 호출 없음).

옛 플러그인과 새 플러그인이 같은 상태 폴더를 쓰면 허브 DB 스키마 버전(2와 3)이 달라 서로 DB를 다시 만들 수 있습니다. 같은 컴퓨터의 플러그인 버전을 맞추세요.

## 기록과 일지

`repo-ledger`는 저장소의 `.ledger/`에 결정과 사실을 기록합니다. `agent-memory`는 파일 대신 저장 안내를 출력합니다. 종료 코드 0은 안내를 만들었다는 뜻이며 메모리에 저장되었다는 뜻이 아닙니다. 안내에 따라 메모리 도구로 저장하고 결과를 사용자에게 보고하세요. 아래 Stop 훅 동작은 세션 프로젝트 폴더가 있을 때 적용되는 프로필 정책입니다.

| 일지 대상 | `log add` | `log show`와 `log init` | Stop 훅 |
|---|---|---|---|
| `plane` | 로컬에 기록하고 Plane 전송을 처리 | 기존 Plane 일지 사용 | `stop_worklog`와 자동 일지 설정에 따름 |
| `agent-memory` | 저장 안내만 출력, 로컬과 Plane에 쓰지 않음 | 찾기 안내 또는 할 일 없음 | 요구하지 않음 |
| `off` | 일지를 쓰지 않음 | 일지를 쓰지 않음 또는 할 일 없음 | 요구하지 않음 |

`log sync`는 어느 프로필에서 실행해도 기존 Plane 로컬 대기 목록을 표준 Plane 연결로 보냅니다. 프로필 설정 전에 만든 대기 기록도 나중에 Plane으로 갑니다. 메모리 도구를 사용할 수 없으면 메모리 일지를 위한 로컬 대기는 없으므로 저장 실패를 사용자에게 알려야 합니다. 허브는 Plane 일지만 수집하므로 메모리에 저장한 회사 일지는 허브에 없습니다. 메모리 도구의 별도 Stop 훅이 켜져 있는지도 직접 확인하세요.

일지 명령은 실행한 현재 폴더의 프로필을 사용하며 `--repo`는 표시할 저장소 이름일 뿐입니다. Stop 훅은 세션 프로젝트 폴더 `CLAUDE_PROJECT_DIR`가 있을 때 그 폴더의 프로필 정책을 적용합니다. 이 값이 없으면 프로필을 읽지 않고 기본 일지 판정을 합니다. 한 세션에서 개인 일과 회사 일을 섞지 마세요. 다른 폴더에서 실행하면 의도와 다른 일지 대상이 선택될 수 있습니다.

## 훅과 검사 범위

`session_summary`와 `auto_sync`는 각각 세션 요약과 자동 동기화를 제어합니다. `stop_worklog`는 Plane 일지에만 켤 수 있으며 자동 일지 설정이 꺼져 있으면 요구하지 않습니다. 비밀값 검사인 PreToolUse 훅은 끌 수 없습니다. 기본적으로 `.ledger/`의 파일 쓰기와 서버 이름에 plane·linear·gitea·gitlab·outline이 들어간 MCP(도구 연결 규격) 입력을 검사합니다. `secret_check_mcp`는 모든 프로필의 목록을 합쳐 서버 이름에 대소문자 구분 없이 포함되는 문자열로 MCP 입력 전체를 추가 검사합니다. 짧은 패턴은 의도하지 않은 서버 이름에도 포함될 수 있으므로 구별할 수 있는 이름을 적으세요. 기본 이름이나 추가 목록에 해당하지 않는 MCP 서버는 검사 대상이 아닙니다. 설정된 Outline 주소(`FORGE_LEDGER_OUTLINE_URL`, 설치 옵션 `outline_url`, 프로필의 Outline `docs.url`)의 호스트가 이 MCP 입력의 값(키 이름은 제외)에 들어 있으면 `outline_host`로 차단합니다. 호스트는 이름 경계를 지켜 찾고(대소문자·퍼센트 인코딩 무시, `wiki`가 `wikipedia`에 걸리지 않음) 같은 컴퓨터 주소(`localhost`, `*.localhost`, `127.0.0.1`, `::1`)는 제외합니다. `.ledger/` 파일 쓰기에도 환경 변수로 준 주소는 같은 방식으로 검사합니다(프로필은 읽지 않습니다). 검사는 알려진 비밀값 패턴과 이 호스트 문자열을 대상으로 하며 모든 민감 정보를 찾아낸다고 보장하지 않습니다.

프로필 파일이 손상되면 명령은 설정 오류를 내고, SessionStart는 경고하며 요약과 동기화를 건너뜁니다. Stop은 세션 프로젝트 폴더가 있으면 일지를 요구하지 않고, 없으면 기본 일지 판정을 합니다. PreToolUse는 기본 검사와 환경 변수(`FORGE_LEDGER_OUTLINE_URL`, `CLAUDE_PLUGIN_OPTION_OUTLINE_URL`)의 Outline 호스트 검사를 유지하지만, 추가 목록(`secret_check_mcp`)과 프로필의 Outline `docs.url` 호스트는 읽지 못합니다.

허브의 로컬 사본에는 프로젝트 제목이 보관됩니다. 저장소 이름이 같으면 이름만으로 서로 구별할 수 없으므로 허브 등록 시 충돌과 식별에 주의하세요.
