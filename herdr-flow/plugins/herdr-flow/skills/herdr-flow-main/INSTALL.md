# herdr-flow 설치 (Linux·macOS·Windows)

전제: herdr, Python 3.9 이상, 쓰려는 CLI(`claude`, `codex`, `agy`, `opencode`)가 설치돼 있고 각 CLI에 한 번 로그인해 설정 폴더가 있다. Windows에서 `python3`은 Microsoft Store 별칭이라 실행이 막힐 수 있다. `python`, `py -3` 또는 절대 경로를 쓴다.

## 1. 플러그인 설치

```text
claude plugin marketplace add <저장소 주소 또는 소유자/저장소>
claude plugin install herdr-flow@j-ai-plugins
codex plugin marketplace add <저장소 주소 또는 소유자/저장소>
codex plugin add herdr-flow@j-ai-plugins
```

- Claude: 훅은 `HFLOW_PYTHON` → `/plugin`의 `python_path` → `python` 순으로 Python을 고른다. Windows에서 `python`이 막혀 있으면 `python_path`나 `HFLOW_PYTHON`에 절대 경로를 넣는다. **Windows는 Git Bash가 필요하다.** Claude Code가 못 찾으면 `CLAUDE_CODE_GIT_BASH_PATH`를 지정한다(없으면 데몬은 서브를 배정하지 않는다).
- Codex: 환경 변수 `HFLOW_PYTHON`에 Python 경로를 지정할 수 있다(없으면 Windows는 `py -3`, 그 외는 `python`). 새 세션의 `/hooks`에서 herdr-flow 훅을 신뢰한다.
- 플러그인 `bin`의 `hflow`(PowerShell은 `hflow.cmd`)가 Claude 세션의 PATH에 들어간다.

## 2. agy·여러 Claude 계정

agy는 플러그인 마켓플레이스가 없고, 같은 PC의 Claude 계정이 여러 개면 계정마다 설정 폴더가 다르다. 이때 `hflow install-hosts`로 스킬(Claude·Codex는 링크, agy는 복사본)과 세션 시작 훅을 등록한다.

```bash
hflow install-hosts                 # dry-run: 바꿀 내용만 출력
hflow install-hosts --apply         # 실제로 적용
python <플러그인 폴더>/scripts/hflow.py install-hosts   # hflow가 PATH에 없을 때
```

- **꺼 둔 Claude 계정은 건너뛴다.** `hflow crew agents disable <이름>`으로 끈 계정에는 링크·훅을 새로 넣거나 갱신하지 않고 이유를 출력한다(같은 설정 폴더를 켜 둔 계정도 쓰면 설치한다). 이미 있는 것을 지우지는 않는다. `--legacy-only`는 꺼 둔 계정에도 동작한다. `agents.json`이 깨져 있으면 `STOP:`이다. 마켓플레이스로 설치한 플러그인은 이 설정과 무관하므로 빼려면 그 계정에서 `claude plugin uninstall herdr-flow@j-ai-plugins`를 한다.
- 기본 대상은 Claude 계정(아래 3절 `local.json` 반영)과 agy다. 플러그인으로 이미 설치한 호스트에 또 등록하면 세션 시작 문구가 두 번 나오므로 그 호스트는 `--host`로 고른다(예: `--host agy`). Codex는 `--host codex`.
- 등록하는 것: `<호스트 스킬 폴더>/herdr-flow-main`, `herdr-flow-sub`(Claude·Codex는 링크, agy는 복사본)와 SessionStart 훅. 훅은 `--python`으로 고른 Python(기본: 지금 실행 중인 것)을 쓴다.
- **agy는 복사본이다.** agy 1.5.30은 junction으로 건 스킬 폴더를 목록에 올리지 않았다(실제 폴더는 올린다). 복사본의 표지 `.herdr-flow-copy.json`에 파일별 sha256을 남긴다. **플러그인을 갱신하면 `--apply`를 다시 해야** 복사본이 따라온다. 표지가 없는 같은 이름 폴더, 내용을 고치거나 파일을 더한 복사본이 있으면 `STOP:`이다. 복사본 안의 파일을 다른 프로그램이 열고 있어도 `STOP:`이며 옛 복사본은 그대로 남는다(닫고 다시 실행). 예전 링크는 링크만 지우고 복사본으로 바꾼다. agy 스킬 폴더가 다른 호스트의 스킬 폴더와 같은 곳(폴더 링크)이면 그 호스트의 링크를 지키려고 복사하지 않고 `주의:`를 낸다. 되돌리려면 두 복사본 폴더를 지우고 `hooks.json`의 `herdr-flow` 항목을 뺀다.
- **원본 고정:** 스킬과 훅 경로는 이 명령을 실행한 플러그인 폴더에서 온다. 다른 폴더를 원본으로 하려면 `--plugin-root <플러그인 폴더>`(예: Claude에 설치된 플러그인 캐시)를 준다. 브랜치를 바꾸는 작업 폴더는 원본으로 쓰지 않는다.
- **옛 herdr-crew는 건드리지 않는다.** 남아 있으면 알려 주기만 한다. 해제는 4절.
- 훅 명령은 기록하기 전에 실제로 실행해 확인한다(Windows: Git Bash·cmd·PowerShell, 그 밖: sh). 하나라도 실패하면 `STOP:`이고 아무것도 바꾸지 않는다. Windows에서 Python 경로에 공백이 있으면 8.3 짧은 경로로 적고, 짧은 이름이 꺼진 볼륨이면 `--python`으로 공백 없는 경로를 준다. Windows에서 `--python`에 맨이름이나 상대 경로를 주면 PATH(현재 폴더 제외)에서 찾은 절대 경로를 적는다. 스크립트 경로에 `herdr-flow`가 없으면 훅 명령 끝에 `--herdr-flow`를 붙여 다음 실행에서 같은 훅으로 알아본다.
- **install-hosts는 보안 훅(PreToolUse, L1)을 등록하지 않는다.** 데몬 모드 서브는 데몬이 `--plugin-dir`로 플러그인을 직접 싣는다(`references/security.md`). 손으로 큐 작업을 돌리는 서브에 L1을 적용하려면 1절의 플러그인 설치나 `claude --plugin-dir <플러그인 폴더>`를 쓴다.

**데몬 모드를 herdr 패널에서 돌리기 전**: 서브·메인에 쓸 계정(`CLAUDE_CONFIG_DIR`)마다 대상 저장소의 원본 폴더에서 `claude`를 한 번 실행해 폴더 신뢰를 직접 승인한다(worktree는 원본 저장소의 신뢰를 따른다. 데몬은 대신 승인하지 않는다. 미리 안 해 두면 창이 뜬 패널을 닫지 않고 남기니 `hflow status`의 "사람이 눌러야 함" 줄이 알려 주는 패널에서 직접 누른다). herdr 백엔드는 실제 Claude Code로 끝까지 도는 것을 확인했다(`references/daemon.md` 2절). 확인된 경로는 headless(`BACKEND=headless`)다.
- 바꾸는 설정 파일은 `<파일>.bak-<시각>-herdr-flow`로 백업한다. 링크가 아닌 실제 폴더가 같은 이름으로 있거나 JSON이 깨져 있으면 `STOP:`을 내고 아무것도 바꾸지 않는다.
- Windows에서 심볼릭 링크 권한(개발자 모드)이 없으면 디렉터리 연결(junction)을 만든다.

### opencode

```bash
hflow install-hosts --host opencode                    # dry-run
hflow install-hosts --host opencode --apply            # 적용
hflow install-hosts --host opencode --remove --apply   # 제거
```

- 대상은 `~/.config/opencode`(`XDG_CONFIG_HOME`이 있으면 `$XDG_CONFIG_HOME/opencode`)다. PATH에 `opencode`가 없으면 설치하지 않는다. 기본 대상(`--host` 없음)에는 들지 않는다.
- 등록하는 것: `skills/herdr-flow-main`, `skills/herdr-flow-sub` 링크와 `plugins/herdr-flow.js`. `opencode.json(c)`와 `AGENTS.md`는 고치지 않는다. 모델 제공자 설정은 이 명령의 일이 아니다.
- OpenCode에는 세션 시작 훅이 없다. 플러그인이 `session_start.py opencode`의 출력을 **모델 요청마다** 시스템 문맥에 넣는다(herdr 밖이면 아무것도 넣지 않는다). OpenCode가 안에서 띄우는 하위 에이전트의 요청에도 같은 안내가 들어간다.
- **OpenCode 2의 공유 백그라운드 서비스**는 패널의 환경 변수(`HERDR_ENV`, `HERDR_CREW_ROLE`)를 받지 않으므로 플러그인이 안내를 넣지 않는다. herdr 패널에서는 `opencode --standalone`(`opencode run --standalone`)으로 띄우거나 `opencode service set disabled true`를 쓴다. 직접 띄운 `opencode serve`에 붙는 경우도 같다.
- 링크와 플러그인 파일은 **이 명령을 실행한 플러그인 폴더**를 가리킨다. 브랜치를 바꾸는 작업 폴더가 아니라 고정된 사본에서 실행하고, 폴더를 옮기면 다시 `--apply` 한다.
- `--remove`는 이 명령이 만든 링크(링크만, 원본은 그대로)와 플러그인 파일만 지운다. 이 플러그인 폴더나 `herdr-flow.js`에 적힌 폴더의 스킬을 가리키는 링크만 지운다. 다른 곳을 가리키는 링크, 같은 이름의 실제 폴더, 다른 사람이 만든 `herdr-flow.js`는 두고 알린다. `opencode/skills`가 다른 호스트의 스킬 폴더와 같은 곳이면 스킬 링크는 지우지 않는다.
- `hflow crew launch opencode`는 `opencode --help`에 `--standalone`이 있으면(OpenCode 2) 붙여서 띄운다.
- OpenCode는 `~/.claude/skills`와 `~/.agents/skills`도 읽는다. 거기 남은 옛 `herdr-crew` 링크는 opencode에도 보인다(4절에서 해제).
- **L1 보안 훅은 등록하지 않는다.** herdr-flow의 L1은 Claude Code의 PreToolUse용이고 opencode용은 만들지 않았다. 그래서 opencode는 데몬 모드 서브로 쓰지 않는다.
- 근거: OpenCode 공식 문서(skills·plugins·config)와 저장소 소스(1.19.6, 2.0.0). 자동 시험은 생성된 플러그인을 Node로 불러 확인한다. **실제 OpenCode에서는 아직 확인하지 않았다.**

### 버전을 올릴 때

플러그인 캐시의 폴더 이름에 버전이 들어 있다(`…/herdr-flow/<버전>/`). 플러그인을 갱신해도 `install-hosts`가 만든 것은 옛 버전 폴더를 가리키거나 옛 내용 그대로다. 마켓플레이스 설치만 쓰는 호스트는 1번이면 끝난다.

1. 플러그인 갱신 뒤 새 세션을 연다(열려 있던 세션의 `hflow`는 옛 폴더다).
   - Claude: `claude plugin marketplace update j-ai-plugins`, `claude plugin update herdr-flow@j-ai-plugins`
   - Codex: `codex plugin marketplace upgrade`, `codex plugin add herdr-flow@j-ai-plugins`. 훅이 바뀌었으면 `/hooks`에서 다시 신뢰한다.
2. `install-hosts`로 만든 **스킬 링크**(추가 Claude 계정, Codex, opencode)는 옛 폴더를 가리키면 `--apply`가 `STOP: 다른 대상이 이미 있음`을 낸다. 링크만 먼저 지운다.
   - opencode: 새 버전으로 `install-hosts --host opencode --remove --apply`
   - Claude·Codex: `<설정 폴더>/skills/herdr-flow-main`과 `herdr-flow-sub` 링크를 지운다. Windows는 `cmd /c rmdir "<링크>"`, Linux·macOS는 `rm "<링크>"`. 끝에 `/`를 붙이거나 `-r`·`/s`를 쓰지 않는다(원본이 지워진다).
3. **새 버전 폴더의** `scripts/hflow.py`로 처음 설치할 때와 같은 `--host`를 붙여 `install-hosts --apply`를 실행한다. agy 스킬 복사본과 SessionStart 훅 경로가 새 버전으로 바뀐다.
4. `--python`을 줬던 호스트는 같은 값을 다시 준다.

## 3. 호스트별 계정 설정(필요할 때만)

`seed-tiers.json`의 기본값은 아래와 같다. 이 호스트가 같으면 이 단계를 건너뛴다.

| 에이전트 | 계정 | 실행 | 설정 폴더 |
|---|---|---|---|
| `claude-co` | 회사 | `env -u CLAUDE_CONFIG_DIR claude` | `~/.claude` |
| `claude-per` | 개인 | `claude-per`(래퍼, `CLAUDE_CONFIG_DIR=~/.claude-personal`) | `~/.claude-personal` |

다르면 `~/.config/herdr-crew/local.json`에 바뀐 값만 적는다. `tiers.json`의 같은 에이전트 항목에 덮어쓴다(주간 갱신과 무관하게 유지된다). 경로 이름은 herdr-crew와 호환을 위해 그대로다(`HERDR_CREW_HOME`으로 바꿀 수 있다).

```json
{
  "agents": {
    "claude-co":  {"command": "claude", "config_dir": "~/.claude-company", "env": {"CLAUDE_CONFIG_DIR": "~/.claude-company"}},
    "claude-per": {"command": "claude", "config_dir": "~/.claude",         "env": {"CLAUDE_CONFIG_DIR": null}},
    "opencode":   {"hosts": ["<HOST>"]}
  }
}
```

- `command`: 실행 파일과 인자. 셸 문법을 쓰지 않는다(앞쪽 `env -u X`·`K=V`만 해석한다).
- `env`: 서브를 띄울 때 넣을 환경변수. `null`은 지운다. `~`로 시작하는 값은 절대경로로 바꾼다.
- `config_dir`: 메인 계정 판별(`CLAUDE_CONFIG_DIR`, 없으면 `~/.claude`와 비교)과 사용량 캐시 위치에 쓴다.
- `opencode.hosts`: opencode를 쓸 호스트 이름 목록(`<HOST>`는 `hostname` 출력). 비워 두면 `opencode`가 PATH에 있는 모든 호스트에서 후보가 된다.

`hflow crew`는 서브 패널의 셸(PowerShell, cmd, POSIX 셸)을 `herdr pane process-info`로 보고 그 문법으로 실행 줄을 만든다.

### 쓸 에이전트 고르기

설치돼 있어도 서브로 쓰고 싶지 않은 에이전트는 끈다. 기본은 전부 사용이다.

```bash
hflow crew agents                  # 설치·herdr 기동 가능·사용/미사용·사용량·차단 사유
hflow crew agents disable agy      # 끄기(여러 이름 가능)
hflow crew agents enable agy       # 다시 켜기
```

`~/.config/herdr-crew/agents.json`(`HERDR_CREW_HOME`으로 바뀐다)에 `{"disabled": [...]}`로 저장된다. `local.json`·`tiers.json`과 다른 파일이라 플러그인 갱신과 카탈로그 갱신에도 남는다. 호스트별 쓰는 법은 [`references/hosts.md`](references/hosts.md).

## 4. herdr-crew에서 옮기기

옛 herdr-crew 스킬(링크 + 훅)이 남아 있으면 세션 시작 문구가 두 번 나오고 스킬 이름이 겹친다. 먼저 확인한다.

```bash
hflow install-hosts --legacy-only            # dry-run: 해제할 링크·훅 목록
hflow install-hosts --legacy-only --apply    # 해제
```

- `--host`가 없으면 설치된 모든 호스트에서 해제한다. 새 것을 등록한 호스트만 해제하려면 `--host`로 고른다. Codex에 새 것을 설치하지 않았는데 해제하면 Codex에는 세션 시작 지시가 남지 않는다.

- 옛 링크(`herdr-crew`, `herdr-crew-claude|codex|agy`)는 링크 자체만 지운다. 가리키는 원본 폴더는 지우지 않는다. 링크가 아닌 실제 폴더는 건드리지 않고 알린다.
- 옛 훅(`.../herdr-crew/hooks/session-start.(py|sh)`)은 설정 파일에서 그 항목만 뺀다. 같은 파일의 다른 훅은 그대로다. 바꾸기 전에 백업한다.
- **Codex 훅 재승인:** 훅 명령이 바뀌면 Codex에서 `/hooks`를 열어 SessionStart 훅을 다시 승인해야 할 수 있다.
- 진행 중인 옛 herdr-crew 세션이 있으면 끝낸 뒤에 옮긴다.
- 상태·설정 폴더(`~/.config/herdr-crew/`, `~/.local/state/herdr-crew/`)와 환경 변수 `HERDR_CREW_ROLE`은 그대로 쓴다. 옮길 것이 없다.

명령 대응: `crew.py <명령>` → `hflow crew <명령>`, `watch_sub.sh <task> <pane> <name>` → `hflow watch <task> <pane> <name>`(`--auto-approve`는 없다).

## 5. 사용량

claude 사용률은 `<설정 폴더>/plugins/oh-my-claudecode/.usage-cache-anthropic.json`(oh-my-claudecode HUD)과 `~/.hud/cache/claude-usage-<해시>.json`(`hud.mjs` 상태줄) 중 더 최근 것을 쓴다. 둘 다 없으면 unknown이고 95% 차단이 적용되지 않는다. Codex는 `~/.codex/sessions` 로그를 읽는다.

## 6. 확인

```bash
hflow --help
hflow crew refresh --dry-run    # error·missing·untiered 확인
hflow crew pick lookup          # 첫 실행은 종료 코드 3(STALE)이 정상
hflow crew status
hflow crew agents
```
