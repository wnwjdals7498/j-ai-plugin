# GitLab 읽기 연결

GitLab 연결은 저장소·이슈·병합 요청(MR)·파이프라인을 읽어 Plane과 함께 로컬 허브에 대조합니다. GitLab에는 쓰지 않습니다. Plane 프로젝트를 만드는 `init`은 별도의 쓰기 작업입니다.

GitLab 설정을 기록하기 전에 **그 저장소를 쓰는 모든 컴퓨터**의 설치 플러그인을 GitLab 읽기를 지원하는 0.3.0 이상(Windows 컴퓨터는 0.4.0 이상)으로 갱신하고 각 설치본의 버전을 확인하세요. 같은 상태 폴더를 공유하는 설치본도 맞추세요.

## 읽기 토큰 발급

- 직접 설치한 Free에서 저장소 하나는 프로젝트의 Settings → Access tokens에서 Maintainer 또는 Owner가 프로젝트 액세스 토큰을 만듭니다. 한 그룹의 여러 저장소는 그룹의 Settings → Access tokens에서 Owner가 그룹 토큰을 만듭니다.
- 역할은 Reporter, 범위는 `read_api`만 선택합니다. 만료일은 정책상 365일 이내로 정하고 만료 전에 Rotate로 갱신해 연결 설정을 바꾸세요.
- GitLab.com Free에서 필요한 경우 대상 비공개 프로젝트를 볼 수 있는 사용자의 개인 `read_api` 토큰을 사용합니다. 개인 토큰은 프로젝트나 그룹 토큰보다 범위가 넓어 그 사용자가 접근하는 모든 프로젝트를 읽을 수 있습니다.
- 직접 설치에서 여러 그룹의 저장소를 한 자격으로 읽을 때도 개인 `read_api` 토큰을 쓸 수 있으며, 그 사용자가 접근하는 모든 프로젝트가 읽기 범위에 들어갑니다. 토큰 생성이 제한되면 관리자에게 문의하세요.

참고: [프로젝트 토큰](https://docs.gitlab.com/user/project/settings/project_access_tokens/), [그룹 토큰](https://docs.gitlab.com/user/group/settings/group_access_tokens/), [토큰 범위](https://docs.gitlab.com/security/tokens/access_token_scopes/).

토큰 값은 저장소·대화·로그·프로필 파일에 넣지 마세요. 아래 주소는 예약 도메인을 사용하는 예시입니다.

## 기본 연결

토큰을 보호하려면 HTTPS(암호화 연결)를 권장합니다. 평문 HTTP 연결은 환경 프록시(중계 서버)를 사용하지 않고 GitLab에 직접 접속합니다.

일반 터미널에서는 `FORGE_LEDGER_GITLAB_URL`과 `FORGE_LEDGER_GITLAB_TOKEN` 환경 변수를 설정합니다. 플러그인 세션에서는 설치 플러그인의 `userConfig`(사용자 설정)에서 `gitlab_url`과 민감 설정 `gitlab_token`을 함께 지정하세요. 한쪽만 지정하면 세션 시작 시 경고를 표시하고 기본 GitLab 연결의 주소와 토큰을 모두 해제합니다. Plane 연결도 기존 Plane 주소·작업 공간·토큰으로 설정하세요. 터미널의 환경 변수가 이미 실행 중인 플러그인 세션에 자동으로 전달된다고 가정하지 말고, 명령과 SessionStart(세션 시작 훅) 각각에서 사용할 환경을 준비하세요.

새 저장소에서 아래 실행기의 `init --forge gitlab`을 실행하면 로컬 설정을 만들고 Plane에 유지보수 프로젝트를 생성합니다. GitLab 프로젝트를 생성하지는 않습니다.

```bash
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" init --forge gitlab
```

이미 초기화한 저장소는 다시 `init`하지 말고 기존 `.ledger/ledger.yml`의 최상위에 `forge: gitlab`을 설정하세요. 기존 Plane 작업 공간과 프로젝트 항목은 유지합니다. 저장소의 Git 원격 경로는 실제 GitLab 프로젝트와 일치해야 합니다.

## 이름 있는 연결

컴퓨터별 프로필 파일은 `FORGE_LEDGER_PROFILES_FILE`, `XDG_CONFIG_HOME/forge-ledger/profiles.yml`, `HOME/.config/forge-ledger/profiles.yml` 순서로 선택합니다. 지정 경로는 절대 경로로 두고 파일 권한 `0600`을 권장합니다. 상대 HOME이면 프로필 파일이 없어도 설정 오류 1로 멈춥니다. HOME에 절대 경로를 지정하세요. 작업 일지나 허브 명령에는 각각 `작업 일지 명령 실패: ValueError`, `허브 명령 실패: ValueError`만 표시될 수 있습니다. `status`는 상대 HOME에서도 멈추지 않습니다. `FORGE_LEDGER_STATE_DIR`과 `XDG_STATE_HOME`이 모두 없으면 상대 HOME에서 `status`·`dashboard`의 상태 폴더는 실행 폴더 기준이 됩니다.

아래 파일의 경로를 실제 복제본에 맞게 바꾸세요. 프로필에는 토큰 값 대신 환경 변수 이름만 기록합니다. URL을 지정한 연결에는 `token_env`가 필수입니다. 이 예시는 Plane 기본 연결과 별도 GitLab 연결을 사용합니다.

```yaml
profiles:
  sample-gitlab:
    storage: repo-ledger
    worklog: plane
    tracker:
      kind: plane
    forge:
      kind: gitlab
      url: https://gitlab.example.com
      token_env: SAMPLE_GITLAB_READ
rules:
  - path: "~/sample-repo"
    profile: sample-gitlab
```

`SAMPLE_GITLAB_READ`에 토큰을 해당 터미널과 플러그인 세션의 환경에 각각 안전하게 제공하세요. 이름 있는 연결의 인증 실패는 기본 자격으로 재시도하지 않습니다. 저장소에 기존 `.ledger/ledger.yml`이 있으면 `forge: gitlab`과 프로필 종류를 일치시키세요. `agent-memory` 저장 방식은 규칙만으로 허브에 등록되지 않으므로 [프로필 안내](profiles.md)의 `repos`를 수동으로 등록하세요.

## 선택과 대조 확인

저장소에서 다음 순서로 실행합니다. 일반 셸에서는 `${CLAUDE_PLUGIN_ROOT}`를 설치된 플러그인 폴더의 실제 경로로 바꾸세요.

```bash
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" profile show
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" sync
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" status
```

`ledger profile show`는 선택한 프로필·저장 방식·도구·상태 폴더를 보여주며 인증을 시험하지 않습니다. `ledger sync`는 등록된 저장소들을 대조하고, `ledger status`는 로컬 허브의 결과를 보여줍니다. 특정 저장소는 `sync --repo <경로>`로 등록하고 대조할 수 있습니다. SessionStart 자동 대조는 해당 세션의 설정과 환경을 사용합니다. 토큰이 없으면 해당 소스는 `skipped (no_token)`입니다.

## 읽기 범위와 한계

프로젝트 경로는 그룹과 하위 그룹을 포함해 전체 경로를 인코딩하여 조회합니다. 열린 MR의 검토 수는 초안을 제외합니다. 파이프라인은 최근 50건을 읽고 완료된 실행을 집계합니다. 태그 여부가 목록에 없으면 태그 목록과 필요한 상세 조회로 구분합니다. MR 전용 참조는 MR 번호를 사용하고, 일반 브랜치는 열린 MR의 브랜치와 커밋이 모두 같을 때 연결합니다. 서버 버전마다 목록·상세 응답의 태그 정보와 권한이 달라 대체 조회가 제한될 수 있습니다. MR이나 파이프라인 조회가 실패하면 결과가 부분적일 수 있으므로 대조 결과를 확인하세요. `GET /user` 성공은 동기화의 필수 조건이 아닙니다.

비밀값 검사 훅은 기본적으로 `.ledger/` 파일 쓰기와 서버 이름에 `plane`, `linear`, `gitea`, `gitlab`, `outline`이 포함된 MCP(도구 연결 규격) 입력을 검사합니다. `secret_check_mcp`에 서버 이름 패턴을 추가할 수 있습니다. 프로필이 손상되면 기본 검사는 유지되지만 추가 패턴은 읽지 못합니다. 알려진 비밀값 패턴만 검사하며 사용자 지정 토큰 접두는 검출되지 않을 수 있습니다.

## 저장소 충돌과 허브 복구

경로가 하나뿐인 저장소의 설정에 forge(저장소 서비스) 종류를 명시해 변경하면, 예를 들어 `gitea`에서 `gitlab`으로 바꾸면, 그 저장소의 이전 저장소 서비스 기록(이슈·MR·실행)이 지워지고 다음 동기화에서 새로 쌓입니다. Plane 이력은 유지됩니다. 그 밖의 충돌은 거부됩니다. `sync` 결과가 `failed (error)`이면 `sync --repo <실패한 경로>`로 상세 오류를 확인하세요. 전체 `sync`에서 잘못된 GitLab 연결 주소는 해당 경로에 `failed (config)`로 표시됩니다. 나머지 경로 대조 후 종료 코드는 1입니다. 다른 소스의 장애(종료 코드 2)가 함께 있으면 설정 오류(1)보다 우선해 2를 반환합니다. 등록 충돌로 실패한 전체 `sync`는 종료 코드 2를 반환하고, 충돌한 경로를 명시하면 예를 들어 `저장소 등록 충돌: 복제본의 forge 설정을 맞춘 뒤 허브 DB를 재생성하세요(docs/gitlab.md)`를 표시하며 종료 코드 1을 반환합니다.

1. 같은 저장소를 가리키는 모든 복제본의 원격과 forge 설정을 먼저 바로잡습니다. 이름이 같은 별도 서버는 전용 상태 폴더를 분리합니다.
2. 같은 상태 폴더를 쓰는 모든 등록 저장소의 자동·수동 대조를 중지하고 대시보드를 종료합니다. 자동 대조를 시작하는 Claude 세션을 모두 닫고 복구가 끝날 때까지 새 대조가 시작되지 않게 합니다. 진행 중인 대조가 모두 끝난 뒤 `profile show`에 표시된 상태 폴더의 `hub.sqlite3`와 존재하는 SQLite(로컬 데이터베이스) 보조 파일을 같은 백업 위치로 옮깁니다. `hub-repos.json`은 보존하고 개인 일지와 프로필 파일은 옮기지 않습니다.
3. `sync`를 `--repo` 없이 실행해 등록된 저장소 전체를 대조한 뒤 `status`에서 저장소와 수치를 확인합니다. DB만 옮겨 재생성하면 `hub-worklog.json`이 남으므로 마지막 전체 수집 뒤 24시간 안에는 작업 일지가 최근 2개월만 들어오며, 24시간이 지난 뒤 다음 전체 수집에서 채워집니다.
