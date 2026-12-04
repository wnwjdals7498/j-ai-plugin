# Windows 네이티브 지원 설계 (방식 A)

- 작성일: 2026-12-04
- 상태: 초안(사용자 승인 전)
- 앞선 설계: `2026-12-01-linear-gitlab-adapters-design.md`(D40~D83). 결정 번호를 D84부터 잇는다
- 코드 기준: `feat/linear-gitlab-stage3` `8910890`(3단계 GitLab 읽기까지). 이 문서의 `파일:줄`은 모두 이 커밋이다. 구현자 점검으로 더한 곳(D96~D99, 6.10절)의 줄은 `c4d3ccd`, 6.8절의 줄은 `6653713`에서 확인했다

표기

- 경로 약칭: `P/` = `forge-ledger/plugins/forge-ledger/`, `L/` = `P/ledger/`, `T/` = `forge-ledger/tests/`, `F/` = `forge-ledger/`
- **[검증]**: 공식 문서에서 직접 확인했다. 2026-12-04에 다음을 열어 읽었다. `CS` = https://code.claude.com/docs/en/setup.md , `CE` = …/env-vars.md , `CH` = …/hooks.md , `CP` = …/plugins-reference.md . Python 표준 라이브러리 동작은 Python 공식 문서 기준이다
- **[추론]**: 문서나 코드로 확인하지 못했지만 근거가 있는 판단
- **[실서버 확인 필요: Wn]**: Windows에서 돌려 봐야 아는 것. 10절 번호를 함께 적는다. 확인 장소가 `CI`(GitHub Actions Windows)인지 `PC`(사용자 Windows 11)인지도 10절에 적는다
- 용어: **Git Bash** = Git for Windows에 들어 있는 bash(MSYS2라는 POSIX 흉내 층 위에서 돈다). **네이티브 Python** = python.org 설치본처럼 Windows 프로그램으로 도는 Python. **CRLF** = Windows 줄바꿈(`\r\n`), **LF** = Linux 줄바꿈(`\n`). **ACL** = Windows 파일 접근 권한 목록

## 1. 의도와 이유

사용자는 Windows 11 Pro 노트북·데스크톱에서도 WSL(Windows 안의 Linux)이 아닌 **Windows용 Claude Code**로 forge-ledger를 쓰려 한다. 지금 플러그인은 Linux만 가정한다. Windows에서는 첫 단계부터 막힌다.

- 훅 세 개와 명령 문서가 모두 `python3`로 실행한다(`P/hooks/hooks.json:8,19,29`, 명령·스킬·안내 문서 24줄). python.org 설치본에는 `python3`가 없고, 있으면 Microsoft Store 설치 안내용 가짜 실행 파일일 수 있다 [추론, W2].
- `L/worklog.py:5`가 맨 위에서 `import fcntl`(POSIX 전용 잠금 모듈)을 한다. 이 모듈을 가져오는 명령·훅(SessionStart, Stop, `log`, 허브 대조)이 Windows에서 시작부터 실패한다.
- 훅이 `fail open`(오류면 통과)이라(`P/hooks/pre_tool_use.py:79-96`) 실패가 보이지 않는다. 특히 PreToolUse 비밀값 검사가 조용히 꺼진다.

목표

- Windows 11 + Git for Windows + Python 3.9 이상에서 플러그인 전체가 Linux와 같은 결과를 낸다: 훅 3개(SessionStart 요약·자동 대조, PreToolUse 비밀값 검사, Stop 작업 일지), `scripts/ledger.py`의 모든 명령(`work`·`next`·`decide`·`log`·`fact`·`sync`·`status`·`dashboard`·`profile`·`init`·`plan`·`migrate`), 대시보드.
- 4단계(Linear)의 일반 터미널 실행기와 `auth linear login`이 Windows에서도 돌 수 있는 바탕: Python 실행 방식, 상태 폴더 위치, 잠금, 원자적 저장(임시 파일에 쓰고 바꿔치기)이 Windows에서 동작한다.
- Windows에서 새로 만든 저장소 파일(`.ledger/` 아래)과 상태 파일의 **바이트가 Linux와 같다**. 이미 CRLF인 저장소 파일은 CRLF를 유지한다(D96).

비목표

- Git Bash 없이 PowerShell만 있는 환경(방식 B, 다음 버전. 9절에 메모만).
- Windows 설치 프로그램, PowerShell 전용 스크립트, Windows 서비스 등록.
- WSL 안의 Claude Code(지금도 Linux로 동작한다).
- macOS 확인(이 설계로 깨지지 않게만 한다. POSIX 분기는 지금 코드 그대로다).

반목표 (Windows에서 돌아가도 실패로 본다)

- Linux의 명령 출력, 종료 코드, 저장 파일, 기존 시험 1,112개와 기준값 시험의 결과가 바뀐다.
- Windows에서 잠금이 없거나 흉내만 내어 허브 DB, 작업 일지(`worklog/*.jsonl`, `sent.json`), 호출 한도 상태가 동시 실행으로 깨진다. 잠금 실패를 "잠금 없이 계속"으로 넘긴다.
- 토큰·상태 파일이 같은 PC의 다른 일반 사용자에게 읽힌다. 또는 보호가 안 되는데 된다고 안내한다.
- `.ledger/` 파일이나 세션 환경 파일(`CLAUDE_ENV_FILE`)에 줄바꿈이 섞이거나 바뀌어 git 변경이 생기거나 bash가 값 끝에 `\r`을 붙인다.
- 한국어가 든 도구 입력에서 PreToolUse가 디코딩 오류로 fail open되어 비밀값 검사가 빠진다.
- 동결 파일(`T/test_baseline.py`, `T/baseline_clock.py`, `T/baseline/`, `T/fixtures/plane_real/`, `T/test_unmatched_baseline.py`)을 고친다.

## 2. 제약 (사용자 결정)

- 사용자 한 명, Windows 11 Pro 두 대(노트북·데스크톱), Windows용 Claude Code 네이티브.
- 전제: Python 3.9 이상, Git for Windows 설치. 지원 Python은 3.9~3.13 그대로.
- 외부 패키지를 더하지 않는다(표준 라이브러리만).
- Linux 동작 불변. 동결 파일 불변.
- 하지 않을 것: Windows 설치 프로그램, PowerShell 전용 스크립트(B 전까지), Windows 서비스 등록.
- 공개 저장소다. 예시 경로는 `C:/Users/<사용자>` 같은 자리표시로 쓴다. 커밋은 `F/ci/scan_exposure.py`를 통과해야 한다.

## 3. Claude Code의 Windows 동작 (공식 문서)

| # | 사실 | 근거 |
|---|---|---|
| F1 | Git for Windows는 필수가 아니고 권장이다. 있으면 Bash 도구는 Git Bash를 쓴다. 못 찾으면 `settings.json`의 `env.CLAUDE_CODE_GIT_BASH_PATH`에 `bash.exe` 경로를 준다. 경로가 없거나 이름이 `bash.exe`·`sh.exe`·`bash`·`sh`가 아니면 무시하고 자동 탐지한다 | [검증] CS "Install on native Windows"(`Without/With Git for Windows`), CE `CLAUDE_CODE_GIT_BASH_PATH` |
| F2 | Git for Windows가 있어도 claude.ai·Console 계정에서는 PowerShell 도구가 함께 켜진다(`CLAUDE_CODE_USE_POWERSHELL_TOOL=0`으로 끔) | [검증] CS 같은 절, CE `CLAUDE_CODE_USE_POWERSHELL_TOOL` |
| F3 | 셸 형식(shell form, `args` 없이 `command` 문자열만 준 훅)은 Linux에서 `sh -c`, Windows에서 Git Bash, Git Bash가 없으면 PowerShell로 실행한다. 훅의 `shell` 필드는 `"bash"`\|`"powershell"`, 기본은 bash(Git Bash가 없으면 powershell) | [검증] CH "Command hook fields", "Exec form and shell form" |
| F4 | exec 형식(`command`+`args`, 셸 없이 실행)은 Windows에서 실제 `.exe`만 실행한다. `.cmd`·`.bat`은 안 된다 | [검증] CH "Exec form and shell form" 주의 |
| F5 | `${CLAUDE_PLUGIN_ROOT}`는 셸보다 먼저 치환되고 훅 환경 변수로도 들어온다. Windows에서는 대부분 `C:/Users/<사용자>/...`처럼 슬래시 형태이고, exec 형식과 PowerShell 훅에서는 백슬래시를 유지한다. 셸 형식에서는 큰따옴표로 감싼다 | [검증] CP "Environment variables", "Quoting and path separators" |
| F6 | 이 경로 변수는 Bash 도구 명령의 환경에는 없다. 명령·스킬 문서 본문의 `${CLAUDE_PLUGIN_ROOT}`는 불러올 때 치환된다 | [검증] CP "Where each variable resolves" |
| F7 | userConfig 값은 훅 프로세스에 `CLAUDE_PLUGIN_OPTION_<KEY 대문자>`로 들어온다. `sensitive` 값은 OS의 보안 자격 저장소에 둔다 | [검증] CP "Reference a saved value", "Where values are stored" |
| F8 | `CLAUDE_ENV_FILE`은 SessionStart·Setup·CwdChanged·FileChanged 훅에서 쓰며 bash 코드로 평가된다. PowerShell로 도는 훅은 이 변수를 받지 못한다. PowerShell 명령에는 모든 줄이 단순 할당일 때만 값이 전달되고, Windows에서는 값에 `/`나 `\`가 있으면 그 변수는 빠진다 | [검증] CH "Persist environment variables", "Persisted variables in PowerShell commands" |
| F9 | Git Bash가 없는 Windows에서 셸 형식 PreToolUse 훅이 실패하면 `onFailure`를 비워 둔 경우 도구 호출을 **막을 수 있다**. `"onFailure": "continue"`면 진행한다(Claude Code v2.1.295 이상). 다른 경우 `onFailure`가 없으면 훅 실패는 진행이다 | [검증] CH "Block the action when a hook fails", "Failed hooks on Windows without Git Bash" |
| F10 | 훅에는 `/dev/tty`가 없고 Windows에는 아예 없다 | [검증] CH 훅 실행 환경 절 |
| F11 | 플러그인 최상위 `bin/`은 Bash 도구 PATH에 오르지만, claude.ai·Cowork는 이 폴더가 있는 플러그인을 설치하지 않는다 | [검증] CP "Standard layout" |
| F12 | 훅 stdin·stdout의 문자 인코딩, Python 명령 이름, CRLF 처리는 문서에 없다 | 문서에 없음. W1·W2·W5 |

## 4. 방식 비교 (사용자 결정)

| 방식 | 내용 | 장점 | 단점 |
|---|---|---|---|
| **A (채택, 이번 버전)** | Git for Windows를 전제로, 훅과 Bash 도구 명령은 Linux처럼 bash에서 돈다. Windows에서 막히는 곳(Python 실행, 잠금, 경로, 인코딩·줄바꿈, 프로세스 분리, 권한)만 고친다 | 훅·명령 문자열과 `CLAUDE_ENV_FILE` 내보내기를 Linux와 함께 쓴다(F3·F8). Linux와 같은 코드 경로가 대부분이라 회귀 위험이 작다 | Git for Windows가 없으면 동작하지 않는다(F9). PowerShell 도구로 명령을 돌리면 실패할 수 있다 |
| B (다음 버전) | Git Bash 없이 PowerShell만으로도 동작 | 설치 전제가 가장 적다 | 훅 명령 하나가 sh와 PowerShell을 함께 만족해야 하고, `CLAUDE_ENV_FILE`을 못 쓰며 URL 값이 PowerShell 명령에 전달되지 않는다(F8). 연결 설정 전달 방식부터 다시 설계해야 한다 |
| C | A를 먼저 하고, 필요해지면 B | A와 같다 | B를 할지 정하지 않은 채 남는다 |

**사용자가 A를 이번 버전으로, B를 다음 버전으로 정했다.** C와 달리 B는 조건 없이 다음 버전의 범위다. 이번 문서는 B의 설계를 하지 않고 범위·이유·알려진 장애물만 남긴다(9절).

## 5. 결정

| ID | 내용 | 결정 주체 |
|---|---|---|
| D84 | forge-ledger를 Windows 11 네이티브 Claude Code에서 지원한다. 범위는 훅 3개, `ledger.py` 전체 명령, 대시보드, 4단계 터미널 실행기·`auth linear login`의 바탕이다 | 사용자 결정 |
| D85 | 방식 A(Git for Windows 전제)를 이번 버전에, 방식 B(PowerShell만)를 다음 버전에 한다. 이번 문서는 B를 설계하지 않는다 | 사용자 결정 |
| D86 | Linux 동작 불변, 동결 파일 불변, Python 3.9~3.13, 표준 라이브러리만. Windows용 분기는 `os.name == "nt"`(또는 같은 뜻의 검사)일 때만 탄다. 플랫폼 차이를 없애는 변경(`os.O_BINARY`처럼 POSIX에서 0인 값, `newline="\n"`처럼 POSIX 기본과 같은 값)만 분기 없이 둔다. D96의 줄바꿈 규칙도 분기 없이 두며(분기 여부는 설계 판단, 12절) LF 파일의 결과는 같다(변경 이유: 줄바꿈은 플랫폼이 아니라 파일의 상태를 따른다) | 사용자 결정 |
| D87 | 버전: 0.3.0 = 3단계 GitLab 읽기, 0.4.0 = Windows A, 0.5.0 = 4단계 Linear, 0.6.0 = Windows B. `P/.claude-plugin/plugin.json`의 `version`과 `.claude-plugin/marketplace.json`의 forge-ledger 항목 `version`을 함께 올린다. 0.4.0 완료 조건에는 "GitHub Actions Windows 작업 통과"가 들어간다(D95에 따라 더함) | 사용자 결정 |
| D88 | Python은 POSIX `sh` 래퍼 하나로 실행한다(6.1절). Linux·macOS에서는 바로 `exec python3`, Windows(Git Bash)에서는 `FORGE_LEDGER_PYTHON` → `python3` → `py -3` → `python` 순으로 **실제로 3.9 이상이 도는 것**을 고른다. 훅 3개와 명령·스킬·안내 문서가 모두 이 래퍼를 거친다 | 설계 판단 |
| D89 | 파일 잠금은 한 곳의 플랫폼 잠금으로 모은다. POSIX는 지금의 `fcntl.flock` 그대로, Windows는 `msvcrt.locking` 1바이트 잠금. 잠금을 잡지 못했을 때 잠금 없이 계속하는 경로를 Windows에 새로 만들지 않는다 | 설계 판단 |
| D90 | Windows 기본 위치: 프로필 파일 `%APPDATA%\forge-ledger\profiles.yml`, 상태 폴더 `%LOCALAPPDATA%\forge-ledger\`(이전 매니페스트는 그 아래 `migrations\`). `FORGE_LEDGER_PROFILES_FILE`·`FORGE_LEDGER_STATE_DIR`·`XDG_CONFIG_HOME`·`XDG_STATE_HOME`이 있으면 지금 순서대로 우선한다. Windows에서 `HOME`은 위치 결정에 쓰지 않고, `~`는 `USERPROFILE`로 푼다. 위치를 바꾸는 방법은 8절 안내에 예시와 함께 적는다(변경 이유: 사용자가 기본 위치 + 변경 가능을 골랐다) | 사용자 결정(C) |
| D91 | Windows에서 표준 입출력은 UTF-8·LF로, `git` 출력은 UTF-8로 읽는다. 모든 파일 쓰기는 줄바꿈 번역 없이 LF로 쓰고, `os.open`에는 `os.O_BINARY`를 더한다. 결과: Windows에서 새로 쓴 파일 바이트가 Linux와 같다. 사용자 저장소의 기존 파일은 D96이 우선한다(변경 이유: CRLF 체크아웃을 LF로 바꾸지 않는다) | 설계 판단 |
| D92 | 저장소 최상위 `.gitattributes`에 forge-ledger 폴더를 LF로 체크아웃하는 규칙을 더한다 | 설계 판단 |
| D93 | Windows에서는 0600·0700을 주는 파일·폴더에 `ctypes`(advapi32)로 상속을 끊은 DACL(현재 사용자 SID 한 항목, 전체 권한)을 적용하고 다시 읽어 확인한다. 폴더는 플러그인이 새로 만든 것과 기본 위치만 좁히고, 변수로 지정한 이미 있는 폴더는 바꾸지 않고 넓으면 경고만 한다. 0600 대상 파일은 항상 좁힌다. 적용·확인이 실패해도 쓰기는 막지 않고 경고한다(토큰 파일도 경고 후 저장). Linux 경로는 바뀌지 않는다(6.8절) (변경 이유: 사용자가 기본 ACL에 맡기는 안 대신 본인 전용 ACL 적용을 골랐다) | 사용자 결정(B) |
| D94 | PreToolUse 훅에 `"onFailure": "continue"`를 명시한다. Linux에서 지금과 같은 뜻(실패하면 진행)이고, Git Bash가 없는 Windows에서 모든 쓰기·MCP 호출이 막히는 것(F9)을 피한다. 조용히 꺼지는 것은 D97의 점검으로 알린다(변경 이유: 고장 통과만으로는 검사가 빠진 것이 보이지 않는다) | 설계 판단 |
| D95 | 검증은 공개 GitHub 저장소의 GitHub Actions `windows-latest`(Python 3.9~3.13, 단위 시험 전체 + Windows 전용 시험)와 사용자 PC 점검 목록으로 한다. 동결 시험 중 Windows에서 돌 수 없는 것은 CI 쪽 제외 목록에 이유와 함께 적고 파일은 고치지 않는다. Gitea CI(Linux docker)는 그대로다. 채택안으로 쓰며 Windows 작업 통과가 0.4.0 완료 조건이다 | 사용자 결정(추천안 A) |
| D96 | 작업 저장소의 줄바꿈: 비교할 때 CRLF/LF 차이를 무시하고, 쓸 때는 그 파일의 기존 줄바꿈을 따른다. 새 파일은 LF. 사용자 저장소에 `.gitattributes`를 만들지 않는다(6.4절) | 사용자 결정(추천안 A) |
| D97 | PreToolUse 훅이 고장 나면 통과한다(D94 유지). 대신 SessionStart 훅이 PreToolUse 검사 경로를 스스로 점검해 실패하면 세션 시작 요약에 경고 한 줄을 낸다(6.9절) | 사용자 결정(추천안 A) |
| D98 | Windows 래퍼는 Python을 부를 때 MSYS 인자 변환을 끄고, 파일·경로 인자만 Python의 경로 해석 한 곳에서 Windows 경로로 바꾼다(6.1·6.3절) | 설계 판단 |
| D99 | 백그라운드 동기화의 요구는 "부모 세션이 끝나도 계속 돌고, 손자 `git` 실행을 포함해 콘솔 창이 뜨지 않는다"이다. 생성 플래그는 못박지 않는다(6.5절) | 설계 판단 |

## 6. 장애물별 설계

각 항목: 현재 동작 → Windows에서 일어나는 일 → 바꿀 동작 → Linux 불변 근거 → 시험. 공통 모듈을 둘지, 이름을 무엇으로 할지는 구현자가 정한다. 여기서는 규칙만 정한다. **이 절의 장애물 목록은 전수 조사가 아니다.** 계획의 첫 작업에서 전수 점검한다(11절).

### 6.1 Python 실행 (D88)

- **현재:** 훅은 `python3 "${CLAUDE_PLUGIN_ROOT}"/hooks/<이름>.py`(`P/hooks/hooks.json:8,19,29`). 명령·스킬은 `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" …`(`P/commands/*.md` 8줄, `P/skills/*/SKILL.md` 11줄, `P/docs/*.md` 5줄). `T/test_layout.py:18`이 PreToolUse 명령 문자열을 그대로 비교하고, `F/ci/install_smoke.py:81`이 훅 명령을 `shlex`로 나눠 파일을 찾는다.
- **Windows:** python.org 설치본은 `python.exe`와 `py.exe`(실행기)만 둔다 [추론]. `python3`는 없거나, PATH의 `WindowsApps` 가짜 실행 파일이 Store 안내를 띄우고 실패한다 [추론, W2]. 훅은 모두 실패하고 F9 밖의 훅 실패는 진행이라 조용히 꺼진다.
- **바꿀 동작:** `P/scripts/` 아래에 POSIX `sh` 래퍼 하나(이름 예: `py.sh`)를 두고 `sh "<래퍼>" "<파이썬 파일>" [인자…]`로 부른다. 실행 비트에 기대지 않으려고 `sh`로 직접 부르고, `.sh` 확장자라 기존 `.gitattributes`의 `*.sh text eol=lf`와 lint의 `shellcheck`(`F/ci/run-checks.sh:57`) 대상이 된다. 최상위 `bin/`은 쓰지 않는다(F11).
  - `uname -s`가 `MINGW*`·`MSYS*`·`CYGWIN*`가 아니면 `exec python3 "$@"` 한 줄로 끝난다.
  - Windows면 후보를 `FORGE_LEDGER_PYTHON`(설정되어 있을 때만) → `python3` → `py -3` → `python` 순서로, `<후보> -c "import sys; sys.exit(sys.version_info < (3, 9))"`가 0으로 끝나는 첫 후보를 `exec`한다. 없으면 stderr에 "Python 3.9 이상을 찾지 못함. Python을 설치하거나 FORGE_LEDGER_PYTHON에 python.exe 경로를 지정" 한 줄을 쓰고 종료 1(훅에서는 진행, D94).
  - Windows 분기는 `exec` 전에 `MSYS2_ARG_CONV_EXCL='*'`와 `MSYS_NO_PATHCONV=1`을 내보내 MSYS 인자 변환을 끈다(D98). 켜 두면 `work note --did`, `--cmd`, `decide` 제목 같은 자유 문장이 경로로 바뀌어 Plane에 기록될 수 있다 [추론, W3].
    - 첫 인자인 Python 파일 경로는 Python이 뜨기 전에 필요하므로, `/…` 형식이면 래퍼가 `cygpath -w`로 바꾼다.
    - 래퍼가 켠 두 변수는 `verify --run`의 `sh` 같은 자식 프로세스에 물려주지 않는다.
  - 훅 3개, 명령·스킬·안내 문서 24줄을 모두 바꾼다. `T/test_layout.py`의 기대 문자열과 `install_smoke.py`의 파일 찾기도 새 형식에 맞춘다(둘 다 동결 아님).
- **비교한 대안:**

| 대안 | 판단 |
|---|---|
| 셸 형식 문자열 안에 `command -v python3 \|\| …` | Store 가짜 실행 파일도 `command -v`에 잡혀 거르지 못한다. 문자열이 길어지고 명령 문서 24곳에 반복된다 |
| exec 형식 `"command": "py"` | `py.exe`는 실제 실행 파일이라 Windows에선 되지만(F4) Linux에 `py`가 없다. `hooks.json`은 하나뿐이라 두 플랫폼을 함께 못 만족한다 |
| `sys.executable`을 어딘가 기록해 재사용 | 첫 실행을 누가 하는지 닭과 달걀 문제가 남는다 |
| 래퍼에서 `PYTHONUTF8=1`도 켜기 | 사용자의 `work verify --run` 명령 같은 자식 프로세스까지 동작이 바뀐다. 인코딩은 코드에서 고친다(6.4절) |

  `FORGE_LEDGER_PYTHON`은 메인 제안에 더한 것이다. 여러 Python이 깔린 PC에서 사용자가 `settings.json`의 `env`로 고정할 수 있게 한다. Windows에서만 읽는다(Linux 불변).
- **Linux 불변:** Linux 분기는 `exec python3`라 인터프리터, 표준 입출력, 종료 코드가 지금과 같다. 추가 비용은 `sh`와 `uname` 한 번이다.
- **시험:** 래퍼 단위 시험(가짜 `uname`·후보를 PATH 앞에 둔 폴더로 순서·버전 거르기·전부 실패 시 종료 1과 문구 확인)은 Linux에서도 돈다. `T/test_layout.py`는 훅 3개가 모두 래퍼를 쓰는지, 명령·스킬 문서에 맨 `python3 "${CLAUDE_PLUGIN_ROOT}`가 남지 않았는지 본다. Windows CI에서 `install_smoke.py`를 Git Bash로 돌린다. 후보별 실제 동작과 훅당 지연은 W2.

### 6.2 파일 잠금 (D89)

- **현재:** `L/worklog.py:5`(맨 위 `import fcntl`), `:110`(대기 잠금), `:120`(비대기, 실패면 `SyncBusy`). `L/hubstore.py:125-133` 허브 DB 잠금, `L/hubsync.py:802-815` 대조 잠금(비대기), `L/ratelimit.py:73-78` 호출 한도 잠금(가져오기 실패면 `:182`가 받아 프로세스 안 제한기로 돌아간다). 시험: `T/test_logcli.py:3,114,124`가 `fcntl`을 직접 쓰고, `T/test_profile_cli.py:191,283,306,350,404`가 `patch("fcntl.flock")`을 한다.
- **Windows:** `fcntl`이 없다. `worklog`을 가져오는 SessionStart·Stop 훅과 `log`가 시작부터 실패하고, 허브·DB 잠금도 실패한다. 호출 한도는 조용히 프로세스 안으로 물러나 여러 프로세스가 함께 한도를 넘을 수 있다.
- **바꿀 동작:** 잠금 함수 하나(대기·비대기 두 방식)로 모으고 네 곳이 그것을 쓴다.
  - POSIX: 지금 그대로 `fcntl.flock(fd, LOCK_EX[|LOCK_NB])`, 닫으면 풀린다.
  - Windows: 잠금 파일을 `O_RDWR|O_CREAT|O_BINARY`로 열고 0번 바이트 1개를 `msvcrt.locking(fd, LK_NBLCK, 1)`로 잠근다. 비대기는 실패하면 지금과 같은 "바쁨"(worklog `SyncBusy`, 대조 `False`)으로 바꾼다. 대기는 `LK_LOCK`(약 10초 뒤 포기하고 오류)을 쓰지 않고, `LK_NBLCK`을 짧게 쉬며 되풀이해 `flock`처럼 끝없이 기다린다. 풀 때는 닫기 전에 `LK_UNLCK`을 부른다. 잠금 영역은 파일 끝을 넘어도 된다 [추론, W6].
  - 다른 점: `msvcrt` 잠금은 그 바이트의 읽기·쓰기도 막는다(강제 잠금). 잠금 파일은 잠금 전용이라 영향이 없다.
  - `L/hubstore.py:136-145`의 주석(DB 파일을 열고 닫으면 POSIX 잠금이 풀림)은 POSIX 이야기라 Windows 분기에 필요 없다.
  - `ratelimit`의 프로세스 안 대체 경로는 "잠금 파일을 만들 수 없음"(`OSError`)에만 남기고 Windows도 공유 제한기를 쓴다.
- **Linux 불변:** POSIX 분기의 호출 순서와 의미가 같다. 바뀌는 것은 `fcntl`을 가져오는 위치뿐이다.
- **시험:** 잠금 단위 시험(두 프로세스 경쟁에서 하나만 들어감, 비대기는 바쁨, 대기는 풀린 뒤 들어감)을 플랫폼 공통으로 둔다. `test_logcli`·`test_profile_cli`는 `fcntl`을 직접 부르지 말고 새 잠금 함수를 쓰거나 패치하게 고친다(동결 아님). Windows CI에서 같은 시험이 `msvcrt`로 돈다.

### 6.3 위치와 경로 (D90)

- **현재:** 프로필 파일 `FORGE_LEDGER_PROFILES_FILE` → `XDG_CONFIG_HOME/forge-ledger/profiles.yml` → `HOME/.config/forge-ledger/profiles.yml`, `HOME`이 상대 경로면 오류(`L/profiles.py:17-38`, D43이 허용한 변화). 상태 폴더 `FORGE_LEDGER_STATE_DIR` → `XDG_STATE_HOME/forge-ledger` → `HOME/.local/state/forge-ledger` → `~`(`L/ratelimit.py:151-161`). 이전 매니페스트는 `XDG_STATE_HOME` → `HOME/.local/state`(`L/migrate.py:173-195`, `FORGE_LEDGER_STATE_DIR`은 보지 않는다). 프로필의 `path:`와 매니페스트 `source_dir`의 `~`는 `HOME`으로 푼다(`L/settings.py:100-106`, `L/migrate.py:178-181`).
- **Windows:** 네이티브 Python의 `os.path.expanduser`는 3.8부터 `HOME`을 보지 않고 `USERPROFILE`을 쓴다. Git Bash는 `HOME`을 넘기지만 PowerShell·일반 터미널에서는 보통 없다 [추론, W3]. 그러면 같은 PC에서 Claude 세션과 4단계 터미널 실행기가 서로 다른 프로필 파일·상태 폴더(로그인 토큰 포함)를 볼 수 있다. 또 `Path("/c/Users/…").is_absolute()`는 Windows에서 거짓이다.
- **바꿀 동작 (Windows만):**

| 대상 | 순서 |
|---|---|
| 프로필 파일 | `FORGE_LEDGER_PROFILES_FILE` → `XDG_CONFIG_HOME\forge-ledger\profiles.yml` → `%APPDATA%\forge-ledger\profiles.yml` → (`APPDATA` 없음) 프로필 없음 |
| 상태 폴더 | `FORGE_LEDGER_STATE_DIR` → `XDG_STATE_HOME\forge-ledger` → `%LOCALAPPDATA%\forge-ledger` → `USERPROFILE\AppData\Local\forge-ledger` |
| 이전 매니페스트 | `XDG_STATE_HOME\forge-ledger\migrations` → `%LOCALAPPDATA%\forge-ledger\migrations` |
| `~` | `USERPROFILE`. 없거나 상대 경로면 지금 `HOME`과 같은 종류의 설정 오류 |

  - 토큰이 들 상태 폴더는 로밍(도메인 PC에서 다른 PC로 복사)되지 않는 `LOCALAPPDATA`, 프로필 파일은 `APPDATA`에 둔다. 두 변수는 Git Bash·PowerShell·cmd에서 같은 값이라 실행기와 세션이 같은 곳을 본다.
  - 절대 경로 판정: 드라이브와 루트가 있는 `C:\…`·`C:/…`, UNC `\\서버\공유\…`·`//서버/공유/…`만 절대 경로다(`PureWindowsPath.is_absolute()`와 같다). `C:foo`, `\foo`, 설정 파일에 적힌 `/c/Users/…`는 지금 규칙대로 "절대 경로여야 함" 오류이고, 문구에 `C:/Users/<사용자>/…` 형식 예를 붙인다.
  - MSYS 형식 인자(D98): 파일·경로를 받는 인자(`--repo` `L/cli.py:53,56`·`L/logcli.py:91`, `--from` `L/cli.py:84`, `--body-file` `:89`, `migrate`의 `file` `:94-98` 등)와 `CLAUDE_PROJECT_DIR`은 경로 해석 한 곳에서 `/c/…`·`/tmp/…`를 Windows 경로로 바꾼 뒤 위 판정을 한다. `cygpath -w`를 쓰고, 없으면 `/c/…`만 규칙으로 바꾸며 `/tmp/…` 같은 마운트 경로는 오류다. 자유 문장 인자와 날짜 `log show --from`은 바꾸지 않는다. (변경 이유: 래퍼가 자동 변환을 끄므로 `/c/…`를 일괄 오류로 두면 Bash 도구의 정상 경로가 막힌다.)
  - 경로 비교: 프로필 `path:` 대응(`L/settings.py:115-118`)은 `Path` 비교라 Windows에서 대소문자·구분자를 무시한다. 허브 등록 목록과 DB의 저장소 경로(`P/hooks/session_start.py:124,179`, `L/hubstore.py:455-480`)는 `str(resolve())` 문자열이라 Windows에서는 `os.path.normcase`로 비교한다. 저장 형식은 그대로다.
  - 원격 주소: `C:/repos/x.git`, `C:\repos\x`처럼 드라이브 문자로 시작하는 원격은 로컬 경로다. 지금은 scp 형식(`호스트:경로`)으로 읽힌다(`L/settings.py:91-93`, `L/hubsync.py:43`). 이 형식은 Windows에서 "원격 아님"으로 처리한다(git도 같은 규칙이다).
  - 4단계 실행기 규칙(앞선 설계 7.7절 "같은 프로필 파일과 상태 폴더")은 이 표로 지킨다. `profile show`와 `auth linear status`가 실제 위치를 보여 준다.
- **Linux 불변:** 표는 Windows 분기다. POSIX 분기의 `HOME`·XDG 순서와 상대 `HOME` 오류는 그대로다.
- **시험:** 경로 함수를 `nt` 규칙으로 부르는 단위 시험(`PureWindowsPath`로 Linux에서도 돈다): 순서표, 절대 경로 판정 7가지(`C:\x`, `C:/x`, `C:x`, `/c/x`, `\\s\h\x`, `//s/h/x`, `\x`), 드라이브 문자 원격. Windows CI에서 실제 `APPDATA`·`LOCALAPPDATA` 기본값, 대소문자 다른 등록 경로의 대조 재사용. 프로필 YAML의 `path: C:/work/x`와 따옴표 안 `C:\work\x`가 `L/miniyaml.py`로 읽히는지.

### 6.4 인코딩과 줄바꿈 (D91, D92)

- **현재:** 플러그인의 `open()`·`read_text`·`write_text`는 모두 `encoding="utf-8"`이 있다. 빠진 곳은 문자 모드 `subprocess`의 디코딩 4곳(`L/settings.py:48`, `L/cli.py:150`, `L/flows.py:79`, `L/migrate_apply.py:155`)과 `F/ci/install_smoke.py:33`, 시험 코드 57곳이다(메인이 본 "약 15곳"보다 많다). 표준 입출력은 손대지 않는다: 훅 stdin(`P/hooks/pre_tool_use.py:83`, `P/hooks/stop.py:71`), 출력(`print`, `L/cli.py:370`). 문자 모드 쓰기는 `newline`을 지정하지 않는다(`L/history.py:56-64`, `L/config.py:250`, `L/records.py:57`, `L/migrate_apply.py:115`, `L/ratelimit.py:114`, `L/hubstore.py:475`, `L/hubsync.py:845`, `L/worklog.py:181`, `P/hooks/session_start.py:210`). `os.open`에 `O_BINARY`가 없다(`L/worklog.py:108,117,130,179`, `L/hubstore.py:127,141,473`, `L/hubsync.py:805,844`, `L/ratelimit.py:87,127`).
- **Windows:**
  - 한국어 Windows의 기본 코드 페이지는 cp949다. 파이프로 이어진 stdin·stdout은 cp949로 읽고 쓴다 [추론, W1]. Claude Code가 UTF-8 JSON을 주면 PreToolUse의 `sys.stdin.read()`가 디코딩 오류나 깨진 글자를 내고, 오류면 fail open이라 **비밀값 검사가 빠진다**. 요약·경고의 한국어가 깨지고, cp949에 없는 글자(이모지 등)를 출력하면 오류가 난다.
  - `git rev-parse --show-toplevel`은 경로를 UTF-8로 내는데 cp949로 디코딩한다. 사용자 이름이 한글인 `C:/Users/<사용자>`에서 저장소 루트가 깨진다 [추론].
  - 문자 모드 쓰기는 `\n`을 CRLF로 바꾼다. `.ledger/history.md`·`ledger.yml`에 CRLF가 섞이고, **세션 환경 파일은 `export KEY='값'\r` 줄이 되어 bash가 값 끝에 `\r`을 붙인다**(연결 주소·토큰이 모두 틀린 값이 된다).
  - `O_BINARY` 없이 연 fd는 C 런타임에서 문자 모드라 `os.fdopen(fd, "a+b")`로 써도 `\n`이 CRLF로 바뀌고, 읽을 때 Ctrl+Z를 파일 끝으로 본다 [추론, W7]. `worklog/*.jsonl`의 끝 줄 검사(`L/worklog.py:130-136`)가 어긋난다.
  - Git for Windows의 기본 `core.autocrlf=true`면 체크아웃과 마켓플레이스 설치본의 문자 파일이 CRLF가 된다 [추론, W5]. 저장소 최상위 `.gitattributes`는 지금 `*.sh`와 몇 파일만 LF로 고정한다.
- **바꿀 동작:**
  - Windows에서 진입점(훅 3개, `P/scripts/ledger.py`)이 시작할 때 stdin·stdout·stderr를 `reconfigure(encoding="utf-8", newline="\n")`(stdin은 `newline` 없이)로 바꾼다. 오류 처리는 stdout·stderr `"replace"`, stdin `"strict"`로 둔다. 디코딩 실패는 지금처럼 fail open이되 PreToolUse는 stderr에 "입력을 UTF-8로 읽지 못해 검사하지 못함" 한 줄을 남긴다.
  - Windows에서 `git` 등 문자 모드 `subprocess`에 `encoding="utf-8"`을 준다(POSIX는 지금처럼 로캘).
  - 모든 문자 모드 쓰기에 `newline="\n"`(또는 `""`)을 주고(저장소의 기존 파일은 아래 D96을 따른다), 모든 `os.open`에 `getattr(os, "O_BINARY", 0)`을 더한다. 둘 다 POSIX 결과가 같아 분기하지 않는다(D86).
  - 저장소 최상위 `.gitattributes`에 `forge-ledger/** text=auto eol=lf`를 더한다. 지금 색인에 있는 forge-ledger 파일은 모두 LF이거나 이진이라(`git ls-files --eol` 결과 `i/lf` 242개, `i/none` 7개) 색인과 Linux 체크아웃은 바뀌지 않는다. 동결 파일의 내용도 그대로다.
  - 문자 모드 읽기는 손대지 않는다. CRLF도 LF로 읽는다. 바이트로 읽어 비교·해시하는 곳과 기존 파일을 다시 쓰는 곳은 D96을 따른다.
  - **작업 저장소의 CRLF (D96):** 사용자 PC가 `core.autocrlf=true`면 `.ledger/`와 `docs` 파일이 CRLF일 수 있다 [추론]. D92의 `.gitattributes`는 이 플러그인 저장소만 다룬다.
    - 비교와 기록 sha는 줄바꿈 차이를 무시한다(대상 예: `L/migrate_apply.py:186-195`의 바이트 비교·sha).
    - 기존 파일에 쓸 때는 그 파일의 줄바꿈을 따른다(대상 예: `L/facts.py:114-141`, `L/history.py:63`의 덧붙이기, `L/config.py:247-250`의 `save_config`). 새 파일은 LF다. 상태 파일과 세션 환경 파일은 항상 LF다.
    - 플랫폼 분기를 두지 않는다. LF 파일이면 Linux 결과가 지금과 같아야 한다(D86). 사용자 저장소에 `.gitattributes`를 만들지 않는다.
- **Linux 불변:** reconfigure와 `subprocess` 인코딩은 Windows 분기, `newline="\n"`과 `O_BINARY`(=0)는 POSIX 결과가 같다. `.gitattributes`는 LF 저장소의 Linux 체크아웃을 바꾸지 않는다.
- **시험:** Windows 전용: 한국어·이모지가 든 PreToolUse 입력을 UTF-8 바이트로 넣어 비밀값이 막히는지, SessionStart가 쓴 환경 파일을 `bash`로 `source`한 값에 `\r`이 없는지, 새로 만든 `history.md`·`ledger.yml`과 `*.jsonl`·`sent.json`의 바이트에 `\r`이 없는지, CRLF 저장소 파일이 `migrate apply`에서 같다고 판정되고 덧붙인 뒤에도 줄바꿈이 섞이지 않는지(공통), 한글 폴더 안 저장소의 `git` 루트 판정. 공통: 이 파일들의 바이트를 Linux 기준값과 비교하는 시험(기존 기준값 시험과 별도 파일).

### 6.5 백그라운드 프로세스와 셸 명령

- **현재:** SessionStart가 대조와 일지 동기화를 `subprocess.Popen(…, start_new_session=True, stdin/stdout/stderr=DEVNULL)`로 띄운다(`P/hooks/session_start.py:191-199`, 부르는 곳 `:187,247`). `work verify --run`은 `["sh", "-c", 명령]`을 돌리고 음수 종료 코드를 `128+신호`로 바꾼다(`L/cli.py:160-163`).
- **Windows:** `start_new_session`은 POSIX 전용이라 무시된다. 자식이 훅의 콘솔·작업 개체(job object, 프로세스 묶음)에 묶여 훅이 끝날 때 함께 끝나거나 콘솔 창이 잠깐 뜰 수 있다 [추론, W4]. `sh`는 Git의 `usr\bin`이 PATH에 있을 때만 찾는다. Git Bash에서 띄운 Python은 대개 찾지만 4단계 터미널 실행기에서는 못 찾을 수 있다.
- **바꿀 동작:**
  - Windows 분리 실행의 요구(D99): 세션(부모)이 끝나도 계속 돌고, 콘솔 창이 뜨지 않는다(자식이 부르는 손자 `git` 포함, `L/settings.py:48`, `L/flows.py:79`). 생성 플래그 선택은 구현자 몫이다. 콘솔이 아예 없는 자식은 손자가 새 콘솔 창을 띄울 수 있다 [추론, W4]. 작업 개체 이탈을 요청했다가 `OSError`가 나면 그 요청만 빼고 한 번 더 띄운다. 표준 입출력은 지금처럼 `DEVNULL`.
  - `work verify --run`: Windows에서 `shutil.which("sh")` → `CLAUDE_CODE_GIT_BASH_PATH`가 가리키는 파일 → 못 찾으면 "검증 명령을 실행할 sh가 없음(Git for Windows 필요)" 설정 오류(종료 1)를 내고 아무것도 기록하지 않는다. 음수 종료 코드 변환은 POSIX에서만 생기므로 그대로 둔다.
- **Linux 불변:** POSIX 분기의 `Popen` 인자와 `sh -c`는 그대로다.
- **시험:** Windows CI: 분리 실행한 프로세스가 손자 `git`을 실행해도 창 없이 끝나고, 부모 종료 뒤에도 살아 표식 파일을 남기는지, `verify --run "exit 3"`의 종료 코드 3. PC: 훅이 끝난 뒤 대조 완료와 창 깜빡임 없음(W4).

### 6.6 원자적 저장과 파일 삭제

- **현재:** 임시 파일에 쓰고 `os.replace`로 바꾼다(`L/ratelimit.py:117`, `L/hubstore.py:477`, `L/migrate_apply.py:116`, `L/worklog.py:183`). 허브 DB가 다른 버전이면 DB·`-wal`·`-shm`을 지운다(`L/hubstore.py:175-176`).
- **Windows:** 다른 프로세스가 대상 파일을 열고 있으면 `os.replace`와 삭제가 `PermissionError`로 실패한다. 잠금 밖에서 읽는 등록 목록(`L/hubstore.py:455-465`)이 그런 경우다. 백신이 새 파일을 잠깐 열어도 같다 [추론, W8]. 대시보드나 백그라운드 대조가 DB를 연 채로 다른 프로세스가 DB를 다시 만들면 실패한다.
- **바꿀 동작 (Windows만):** `os.replace`는 `PermissionError`일 때 짧게 몇 번 다시 시도한다(횟수·간격은 구현자 몫, 합계 1초 안팎). 끝내 실패하면 지금의 쓰기 실패와 같게 처리한다. DB 재생성 중 삭제가 실패하면 "허브 DB를 다른 프로세스(대시보드 등)가 쓰는 중. 종료 뒤 다시 실행" 오류를 내고, 반쯤 지운 상태로 계속하지 않는다.
- **Linux 불변:** POSIX에서는 이 오류가 나지 않으므로 재시도 경로를 타지 않는다.
- **시험:** Windows CI: 읽는 쪽이 대상 파일을 연 채로 `save_registry`·`mark_sent`가 끝나는지, DB를 연 채 재생성이 위 오류를 내는지.

### 6.7 대시보드

- **현재:** `ThreadingHTTPServer`를 띄우고 주 스레드는 `stop.wait()`(시간 제한 없음)로 Ctrl+C를 기다린다(`L/dashboard.py:194-221`). 포트 기본 0(빈 포트, `L/hubcli.py:70`). 브라우저는 열지 않고 주소를 출력한다.
- **Windows:** 시간 제한 없는 `Event.wait()`는 Windows에서 Ctrl+C로 깨지 않을 수 있다 [추론, W9]. `HTTPServer`가 켜는 `SO_REUSEADDR`은 Windows에서 다른 프로세스가 같은 포트를 함께 잡게 한다 [추론]. 접근 토큰이 있어 데이터는 지켜지지만 가로채기 여지가 있다.
- **바꿀 동작:** 대기를 짧은 시간 제한의 반복(`while not stop.wait(1.0)`)으로 바꾼다(모든 플랫폼, 동작 같음). Windows에서는 서버의 `allow_reuse_address`를 끈다.
- **시험:** Windows CI: 서버를 띄운 자식 프로세스에 `CTRL_BREAK_EVENT`를 보내 종료 코드 0. PC: 콘솔에서 Ctrl+C(W9), 주소 클릭으로 브라우저 열기.

### 6.8 권한 (D93)

- **현재:** 플러그인이 0700·0600을 주는 곳은 아래가 전부다. 시험이 모드를 단언한다(`T/test_hubstore.py:49,112-147`, `T/test_ratelimit.py:100-115`, `T/test_worklog.py:89-93` 등).
  - 폴더(0700): 상태 폴더 `L/ratelimit.py:86`, `L/hubstore.py:119`, `L/hubsync.py:804,842`, 일지 폴더 `L/worklog.py:102`
  - 파일(0600): 호출 한도 잠금 `L/ratelimit.py:87,127`, 임시·상태 파일 `:112,116`(`mkstemp`, `chmod`), 쓰기 확인용 임시 파일 `:93`(`mkstemp`, 바로 삭제)
  - 파일(0600): 허브 잠금 `L/hubstore.py:127`, DB `:141`, 등록 목록 임시 파일 `:476`, 대조 잠금 `L/hubsync.py:805`, `hub-worklog.json` `:844`
  - 파일(0600): 일지 잠금 `L/worklog.py:108,117`, 월별 `*.jsonl` `:130`, `sent.json` 임시 파일 `:179`
- **Windows:** `chmod`는 읽기 전용 표시만 바꾸고 모드 인자는 대부분 무시된다. 파일 보호는 상위 폴더에서 물려받는 ACL이 정한다. `%LOCALAPPDATA%`는 기본으로 본인·SYSTEM·Administrators만 접근한다 [추론, W8]. Python 3.13(그리고 보안 수정이 들어간 3.12 일부)은 `mkdir(mode=0o700)`에 본인 전용 ACL을 붙인다 [추론, W8]. 버전에 따라 결과가 다르다.
- **바꿀 동작 (D93, `os.name == "nt"`일 때만):** 모드 인자는 그대로 두고, 위 지점의 폴더·파일에 보안 설명자를 더 적용한다. 4단계 Linear 토큰의 폴더·파일·임시 파일(앞선 설계 7절)도 같은 규칙이다.
  - 방법: 표준 라이브러리 `ctypes`로 advapi32를 부른다. 상속을 끊은(protected) DACL에 현재 사용자 SID 하나만 전체 권한을 준다. SDDL 예: 폴더 `D:P(A;OICI;FA;;;<사용자 SID>)`(`OICI`로 새 파일·하위 폴더가 상속), 파일 `D:P(A;;FA;;;<사용자 SID>)`. SQLite가 만드는 `-wal`·`-shm`은 폴더에서 상속한다.
  - **폴더를 좁히는 범위:** 플러그인이 새로 만든 폴더와 기본 위치(`%LOCALAPPDATA%\forge-ledger\`와 그 하위 폴더)만 좁힌다. `FORGE_LEDGER_STATE_DIR` 등 변수로 지정한 **이미 있는** 폴더는 DACL을 바꾸지 않고, 넓으면 `profile show`가 경고만 한다(POSIX `mkdir(exist_ok=True)`가 기존 폴더 모드를 바꾸지 않는 것과 같은 뜻).
  - **파일:** 플러그인이 쓰는 파일(0600 대상)은 폴더와 관계없이 항상 좁힌다. 지정한 넓은 폴더에서는 `-wal`·`-shm`이 넓은 권한을 상속해 DB 내용이 읽힐 수 있다 [추론, W8].
  - SID는 현재 프로세스 토큰에서 얻는다. 사용자 이름 문자열로 찾지 않는다(지역화·도메인 이름 문제). 현재 사용자 SID가 빠진 DACL은 만들지 않으며, SID를 못 얻으면 DACL을 바꾸지 않고 적용 실패로 다룬다.
  - `icacls` 하위 프로세스는 쓰지 않는다(사용자 이름·로캘 의존, 출력 해석, 창 생성).
  - 적용 뒤 같은 경로의 DACL을 다시 읽어 "보호됨 + 현재 사용자 SID 한 항목"인지 확인한다.
  - 적용·확인 실패(예: FAT32·네트워크 드라이브처럼 ACL이 없는 곳)는 쓰기를 막지 않는다. `profile show`(4단계는 `auth linear status`도)가 "이 폴더는 본인 전용으로 보호되지 않음" 경고를 낸다. **토큰 파일도 경고 후 저장한다.** 사용자는 안내를 보고 위치를 바꾼다(D90).
  - 이미 있는 파일과 기본 위치의 폴더(넓은 ACL)는 다음 쓰기 때 위 규칙으로 좁힌다.
  - 한계: 관리자는 소유권을 가져가 읽을 수 있다(POSIX의 root와 같은 수준). SYSTEM·Administrators 항목이 없어 백업·백신 도구의 접근이 막힐 수 있다 [추론, W8].
- **Linux 불변:** DACL 코드는 Windows 분기에서만 돈다. POSIX 경로는 그대로다(D86).
- **시험:** 모드 단언 시험은 `os.name == "nt"`에서 건너뛴다(`skipIf`, 동결 아닌 파일만). Windows 전용 시험은 7.2절의 권한 항목이다. 적용 실패는 API 호출을 패치해 쓰기가 계속되고 경고가 나는지 본다.

### 6.9 훅 정의 (D94)와 PowerShell 도구

- `hooks.json`의 PreToolUse에 `"onFailure": "continue"`를 둔다(F9). Linux에서는 지금도 훅 실패가 진행이라 뜻이 같다. Claude Code v2.1.295 미만에서 이 필드를 어떻게 다루는지는 문서에 없다. 구현 때 `claude plugin validate`(`F/ci/run-checks.sh:78`)가 통과하는지 확인하고, 실패하면 이 결정을 빼고 안내에 최소 버전을 적는다 [실서버 확인 필요: W13].
- 고장 알림(D97): 고장 시 통과는 유지한다. SessionStart 훅이 PreToolUse와 같은 검사 경로(래퍼로 Python 실행 + 검사 모듈 import)를 점검하고, 실패하면 세션 시작 요약에 경고 한 줄을 낸다. 문구와 짧은 시간 한도는 구현자 몫이며, **Linux 정상 경로에서는 출력이 바뀌지 않아야 한다.**
  - 한계: SessionStart도 같은 래퍼와 Python으로 돌므로, Python을 전혀 못 찾으면 이 경고도 나오지 않는다. 그때 래퍼의 stderr 문구가 사용자에게 보이는지는 PC 점검에서 확인한다 [추론, W2].
- PreToolUse matcher는 `Write|Edit|MultiEdit|mcp__.*`다(`P/hooks/hooks.json:15`). PowerShell 도구(F2)로 `.ledger/`에 쓰면 검사하지 않는다. Linux의 Bash 도구 쓰기와 같은 기존 한계라 이번에 넓히지 않고 안내에 적는다.
- 명령·스킬 문서의 실행 줄은 bash 문법이다. 문서에 "Bash 도구로 실행"을 적어 PowerShell 도구로 돌리지 않게 한다(W10).

### 6.10 구현자 점검에서 더한 장애물

- `os.O_NONBLOCK`(`L/profiles.py:61`, `L/settings.py:190`): Windows `os`에 없다(Unix 전용). 프로필·`ledger.yml`을 읽는 명령과 훅이 `AttributeError`로 실패한다. `getattr(os, "O_NONBLOCK", 0)`처럼 없으면 0으로 둔다.
- Stop 훅 안내문의 `python3`(`P/hooks/stop.py:62`): 6.1절의 24줄에 없다. Windows에서만 래퍼 형식을 낸다(D86). 문자열을 단언하는 `T/test_stop_hook.py:65`와, 명령 문서를 단언하는 `T/test_skill.py:202,208`을 함께 고친다.
- `os.mkfifo` 시험(`T/test_profiles.py:288`, `T/test_work.py:750`)과 장식자의 `os.geteuid()`(`T/test_work.py:690`, 모듈 import부터 실패): Windows에서 건너뛰게 한다.
- 시험 격리: `HOME`만 바꾸는 시험은 D90 뒤 Windows에서 실제 사용자 폴더를 읽는다. `USERPROFILE`·`APPDATA`·`LOCALAPPDATA`도 지정한다.

## 7. 검증 (D95)

### 7.1 GitHub Actions Windows 작업

- 파일: 저장소 최상위 `.github/workflows/forge-ledger-windows.yml`(이름은 구현자 몫). Gitea Actions는 `.gitea/workflows/`가 있으면 그 폴더만 읽는다 [추론]. 그래서 Gitea CI(`.gitea/workflows/pr-check.yml`, Linux docker)는 바뀌지 않는다.
- 실행 조건: forge-ledger 아래 변경이 있는 push·pull_request. 외부 액션은 지금처럼 커밋 SHA로 고정한다.
- 행렬: `windows-latest` × Python 3.9, 3.10, 3.11, 3.12, 3.13(`actions/setup-python`). 모든 단계는 `shell: bash`(러너의 Git Bash)로 돌려 방식 A와 같은 조건을 만든다.
- 단계:
  1. 체크아웃 뒤 `git ls-files --eol forge-ledger`에 `w/crlf`가 없음을 확인(D92 확인).
  2. `python ci/windows_tests.py`(이름은 구현자 몫): `unittest discover -s tests -t .`와 같은 시험을 모으되 아래 제외 목록의 모듈을 빼고 돌린다. 제외 목록은 모듈 이름과 이유를 함께 적고, 줄이 늘 때마다 이 문서나 후속 기록에 남긴다.
  3. `python ci/install_smoke.py --root plugins/forge-ledger --python python`(Windows에서 필요한 환경 변수 `SYSTEMROOT` 등을 넘기도록 고친 뒤).
- 제외 목록 초안: `tests.test_baseline`. 이유: 동결 파일이 `time.tzset()`을 부르는데(`T/test_baseline.py:184,195`) Unix 전용이다. 하위 프로세스 환경을 `PATH`·`LANG`·`LC_*`로만 좁혀(`T/test_baseline.py:152`) Windows Python에 필요한 `SYSTEMROOT`가 없다 [추론]. 다른 동결 시험은 CI에서 돌려 보고 정한다(W12). 기준값 출력의 Linux 정합성은 Gitea CI가 계속 지킨다. Windows의 바이트 동일성은 6.4절의 별도 시험이 맡는다.
- 넣지 않는 것: lint·mypy·shellcheck·actionlint, 동결 파일 검사, 노출 검사, gitleaks. 커밋 내용 검사라 플랫폼과 무관하므로 Linux 작업에 남긴다. 다만 Linux lint에 `mypy --platform win32`를 한 번 더 돌려 `msvcrt`·`creationflags`·`ctypes` 분기의 타입을 확인하고, actionlint 대상에 `.github/workflows/`를 더한다(Linux CI의 검사 대상만 늘고 플러그인 동작은 그대로다).
- 시험 코드의 POSIX 가정 정리(동결 아닌 파일만): 모드 단언 `skipIf(nt)`. `time.tzset`(`T/test_dashboard.py:236-246`)은 `skipIf(nt)`. `fcntl` 직접 사용은 6.2절대로 고친다. `sh -c`로 환경 파일을 읽는 시험(`T/test_hooks.py:770`)은 Windows CI에서 Git Bash `sh`로 돈다. 하위 프로세스 환경을 좁히는 시험은 Windows에서 `SYSTEMROOT`를 넘긴다. 인코딩이 빠진 시험 쪽 `open`·`read_text`·`subprocess` 57곳에 `encoding="utf-8"`을 준다.
- 결과 확인 시점: GitHub push는 사용자가 요청할 때만 한다. 구현자는 이 VM(Linux)에서 Gitea CI까지 끝낸 뒤 사용자에게 GitHub push를 요청한다. Actions 결과는 push 뒤 확인하고, 실패하면 Linux에서 고쳐 다시 push를 요청한다. Windows 전용 시험은 이때 처음 돌므로 이 고치기를 계획에 한두 번 넣는다. 0.4.0 완료 조건은 "GitHub Actions Windows 작업 통과"다. 그 결과는 사용자가 GitHub push를 요청할 때만 확인할 수 있으므로, 그 전에는 0.4.0을 완료로 보고하지 않는다.

### 7.2 Windows 전용 시험 목록

| 영역 | 확인 |
|---|---|
| 실행 | 래퍼의 후보 순서·버전 거르기·`FORGE_LEDGER_PYTHON`, 훅 3개를 래퍼로 실행 |
| 잠금 | `msvcrt` 잠금의 배타·비대기 바쁨·대기 후 진입, 동시 `log add` 두 프로세스에서 줄 손실 없음, 동시 `sync` 하나만 실행 |
| 위치 | `APPDATA`·`LOCALAPPDATA` 기본값, 명시 변수 우선, `~`=`USERPROFILE`, 절대 경로 판정, 대소문자 다른 경로의 등록 재사용, 드라이브 문자 원격 |
| 인코딩·줄바꿈 | UTF-8 훅 입력(한국어·이모지)의 비밀값 차단, 환경 파일 `\r` 없음, 새 `.ledger/`·상태 파일 바이트 LF, CRLF 저장소 파일 유지, 한글 경로 저장소 |
| 프로세스 | 분리 실행한 프로세스가 손자 `git`을 실행해도 창 없이 끝나고 부모 종료 뒤에도 산다, `verify --run` 종료 코드, `sh` 없을 때 설정 오류 |
| 파일 | 연 파일 위로 `os.replace` 재시도, 연 DB 재생성 오류 |
| 대시보드 | `CTRL_BREAK_EVENT` 종료, 포트 재사용 꺼짐 |
| 권한 | 적용 뒤 같은 프로세스가 읽고 쓰기 가능, DACL이 보호됨 + 항목 1개 + 현재 사용자 SID, 하위 새 파일이 상속, 적용 실패 시 저장 + 경고, 이미 있는 지정 폴더는 DACL 불변 + 경고(파일은 좁힘) |

### 7.3 사용자 PC 점검 목록 (Windows 11, Claude Code 실제 세션)

준비: Git for Windows, Python(python.org 설치본, PATH 추가), 플러그인 0.4.0 설치, 시험 저장소 하나(Plane·Gitea 연결). 기대 결과가 다르면 화면과 `claude --debug` 기록(토큰은 가림)을 남긴다.

1. `sh "<플러그인 경로>/scripts/<래퍼>" -c "import sys; print(sys.executable, sys.version)"`(Git Bash) → 3.9 이상, 기대한 python.exe.
2. 새 세션 시작 → SessionStart 요약 한 줄이 한국어로 깨지지 않고 나온다. `%LOCALAPPDATA%\forge-ledger\`가 생긴다.
3. 세션 안에서 Bash 도구로 `printf %s "$FORGE_LEDGER_PLANE_URL" | tail -c 2 | od -c`(주소 전체는 화면에 내지 않는다) → 값 끝에 `\r`이 없다.
4. AI에게 `.ledger/` 아래 파일에 가짜 비밀값(예: 사설 IPv4 모양 값)과 한국어를 함께 쓰게 한다 → PreToolUse가 막고 이유가 한국어로 보인다.
5. `/forge-ledger:work`로 `next`, `start`·`note`·`end` 한 바퀴 → Linux와 같은 출력. `git ls-files --eol -c -o --exclude-standard`에 `w/mixed`가 없고, 기존 파일은 원래 줄바꿈, 새 파일은 LF다. `autocrlf=true`에서 새 LF 파일에 나오는 "LF will be replaced by CRLF" 경고는 실패가 아니다.
6. `/forge-ledger:log add` 뒤 세션 종료 → Stop 훅이 일지를 요구·기록하고, `worklog\*.jsonl`에 `\r`이 없다.
7. 세션 두 개를 동시에 열어 `sync`를 함께 실행 → 하나는 "진행 중" 안내, DB 손상 없음.
8. 한 시간 넘게 지나 새 세션 → 백그라운드 대조가 끝나 `status`의 마지막 대조 시각이 바뀌고, 창이 깜빡이지 않는다(W4).
9. `/forge-ledger:dashboard` → 주소 클릭으로 브라우저가 열리고, Ctrl+C로 끝난다(W9).
10. `profile show` → 프로필 파일·상태 폴더 위치가 8절 위치 표와 같다. 기본 위치의 상태 폴더가 상속 꺼짐 + 본인 항목 하나이고(수동으로 `icacls` 확인) 다른 일반 사용자 계정으로 열 수 없다. 보호 경고가 없다(W8).
11. 훅 지연: 래퍼를 거친 PreToolUse 한 번의 시간(`claude --debug`의 훅 시간)을 적는다(W2).

## 8. 사용자 안내 변경

`P/docs/`에 Windows 안내 한 쪽을 더하고, 명령 문서의 실행 줄을 래퍼로 바꾼다.

- 설치 전제: Windows 11, Windows용 Claude Code, Git for Windows(Git Bash 포함), Python 3.9 이상(python.org 설치본 권장, "PATH에 추가" 선택). Store 별칭이 `python3`를 가로채면 설정 > 앱 > 앱 실행 별칭에서 끄거나 `FORGE_LEDGER_PYTHON`을 지정한다.
- Git Bash를 못 찾을 때: `settings.json`의 `env.CLAUDE_CODE_GIT_BASH_PATH`에 `C:/Program Files/Git/bin/bash.exe`처럼 지정하고 새 세션을 연다(F1).
- 여러 Python이 있을 때: `settings.json`의 `env.FORGE_LEDGER_PYTHON`에 `C:/Users/<사용자>/AppData/Local/Programs/Python/Python312/python.exe` 같은 경로를 준다.
- 위치 표:

| 무엇 | Linux | Windows |
|---|---|---|
| 프로필 파일 | `~/.config/forge-ledger/profiles.yml` | `%APPDATA%\forge-ledger\profiles.yml` |
| 상태 폴더(허브 DB, 일지, 호출 한도, 4단계 토큰) | `~/.local/state/forge-ledger/` | `%LOCALAPPDATA%\forge-ledger\` |
| 이전 매니페스트 | `~/.local/state/forge-ledger/migrations/` | `%LOCALAPPDATA%\forge-ledger\migrations\` |
| 바꾸는 변수 | `FORGE_LEDGER_PROFILES_FILE`, `FORGE_LEDGER_STATE_DIR`, `XDG_*` | 같음(절대 경로 `C:/…`로) |

- 프로필 `path:`는 `C:/work/repo` 형식(슬래시)으로 쓴다.
- 위치 바꾸기: Windows 사용자 환경 변수로 지정하고 새 세션을 연다(Claude 세션과 일반 터미널이 같은 값을 보게). `FORGE_LEDGER_PROFILES_FILE`은 파일 경로, `FORGE_LEDGER_STATE_DIR`은 폴더 경로다. 기존 파일은 자동으로 옮겨지지 않는다. 이전 매니페스트는 `FORGE_LEDGER_STATE_DIR`을 따르지 않고 `XDG_STATE_HOME`을 따른다.
  - 예: `FORGE_LEDGER_PROFILES_FILE` = `C:/Users/<사용자>/forge-ledger-config/profiles.yml`
  - 예: `FORGE_LEDGER_STATE_DIR` = `C:/Users/<사용자>/forge-ledger-state`
- 권한: 플러그인은 자기가 쓰는 파일, 새로 만든 폴더, 기본 위치의 폴더를 본인 계정만 접근하도록 좁힌다. 변수로 지정한 **이미 있는** 폴더의 권한은 바꾸지 않으며, 넓으면 `profile show`가 "본인 전용으로 보호되지 않음" 경고만 낸다. 아직 없는 forge-ledger 전용 경로를 지정하면 플러그인이 만들면서 좁힌다. ACL이 없는 드라이브(FAT32 등)면 NTFS 로컬 드라이브로 옮긴다. 같은 PC의 관리자는 소유권을 가져가 읽을 수 있다.
- 명령은 Bash 도구로 실행된다. PowerShell 도구로 돌리면 실패할 수 있다.

## 9. 방식 B를 위한 메모 (다음 버전)

범위: Git Bash가 없는 Windows에서 훅·명령이 PowerShell만으로 동작. 이번 버전에서 미루는 이유: 아래 장애물 때문에 연결 설정 전달부터 다시 설계해야 하고, 사용자 환경에는 Git for Windows가 있다.

- **`CLAUDE_ENV_FILE` 불가:** PowerShell로 도는 훅은 이 변수를 받지 못한다(F8). SessionStart가 userConfig 값을 세션 환경으로 내보내는 지금 방식(`P/hooks/session_start.py:71-76,220-222`)이 통째로 안 된다.
- **값 전달 제한:** 환경 파일이 있어도 PowerShell 명령에는 단순 할당만, Windows에서는 `/`·`\`가 든 값은 빠진다(F8). `FORGE_LEDGER_PLANE_URL` 같은 URL이 모두 빠진다. Bash 도구 환경에는 `CLAUDE_PLUGIN_OPTION_*`도 없다(F6). 후보: 상태 폴더의 세션 설정 파일을 `ledger`가 직접 읽기. 토큰은 파일에 두지 않는다는 기존 규칙(D79)과 충돌하므로 따로 결정해야 한다.
- **명령 문자열 이중 호환:** `hooks.json`은 하나다. 셸 형식 문자열이 sh와 PowerShell 둘 다에서 돌아야 하거나, exec 형식(`.exe`만, F4)으로 가야 하는데 Linux에는 `py`가 없다. `"shell": "powershell"`은 Windows 전용이다. 명령·스킬 문서의 bash 줄(`$ARGUMENTS`, 따옴표, `sh` 래퍼)도 PowerShell 문법과 다르다.
- **훅 실패 정책:** Git Bash가 없으면 PreToolUse 실패가 기본으로 차단이다(F9). D94의 `continue`를 B에서도 유지할지, 비밀값 검사는 `block`으로 바꿀지 정한다.
- **셸 명령:** `work verify --run`의 `sh -c`를 PowerShell로 바꿀지, 검증 기록에 셸 종류를 남길지.
- 이번 버전에서 B를 위해 해 두는 것: 경로·잠금·인코딩·프로세스 규칙은 셸과 무관하게 Python 안에 둔다(6.2~6.8절). 래퍼에만 의존하는 동작을 만들지 않는다.

## 10. 실서버 확인 항목

| ID | 확인할 것 | 장소 | 아니면 |
|---|---|---|---|
| W1 | Claude Code가 훅 stdin에 주고 stdout에서 기대하는 인코딩(UTF-8인가). 한국어 요약·차단 사유가 깨지지 않는가 | PC | 진입점 reconfigure의 인코딩을 맞춘다 |
| W2 | `python3`가 Store 가짜 실행 파일일 때의 종료 코드·소요 시간, 래퍼가 고르는 후보, 훅당 추가 지연 | PC | 지연이 크면 고른 후보를 상태 폴더에 기억하는 방식을 검토 |
| W3 | Git Bash가 네이티브 Python에 넘기는 `HOME`·`CLAUDE_PROJECT_DIR`·`--repo /c/…` 인자의 형태(MSYS 경로 변환). 원치 않는 변환: `--did`·`--cmd`·제목의 `/…` 문장이 그대로인가 | PC·CI | `/c/…`가 남으면 D98의 경로 해석 대상에 더한다. 문장이 바뀌면 래퍼의 변환 끄기를 고친다 |
| W4 | 분리 실행 플래그로 띄운 대조가 훅 종료 뒤에도 끝나는가, 창이 뜨지 않는가, Claude Code가 작업 개체 이탈을 허용하는가 | PC | 이탈 불가면 대체 실행으로만 돈다. 그래도 끊기면 대조를 훅 밖(다음 명령)으로 미룬다. 창이 뜨면 콘솔 없는 자식의 손자 `git`이 원인인지 보고, 보이지 않는 콘솔을 물려주는 플래그로 바꾼다 |
| W5 | 마켓플레이스 설치본(Claude Code가 받는 git 체크아웃)에 `.gitattributes`가 적용되어 LF인가 | PC | 래퍼·문서가 CRLF면 래퍼를 줄바꿈에 강하게 쓰고 안내에 `core.autocrlf` 설정을 적는다 |
| W6 | `msvcrt` 1바이트 잠금의 프로세스 간 배타성(파일 끝 너머 영역 포함) | CI | 잠금 파일에 1바이트를 써 두고 잠근다 |
| W7 | `O_BINARY` 없이 연 fd 위의 이진 쓰기가 CRLF로 바뀌는가(추론 확인) | CI | 바뀌지 않아도 `O_BINARY`를 두는 것은 무해하다 |
| W8 | 본인 전용 DACL의 적용·확인 결과(Python 버전별 `mkdir(0o700)` 뒤 포함), 백신·백업이 좁힌 폴더나 `os.replace`에서 막히는가 | PC·CI | 기본 위치에서 적용·확인이 실패하면 적용 코드를 고친다. ACL이 없는 곳은 경고만 남긴다. 백신·백업이 막히면 D93의 항목 구성을 다시 정한다(사용자 결정) |
| W9 | 대시보드 Ctrl+C 종료, `SO_REUSEADDR` 끈 뒤 재시작 시 포트 충돌 | PC·CI | 대기 방식·소켓 옵션을 바꾼다 |
| W10 | AI가 명령 문서의 실행 줄을 PowerShell 도구가 아니라 Bash 도구로 돌리는가 | PC | 문서 문구를 강하게 하거나 사용자 설정에서 PowerShell 도구를 끄라고 안내 |
| W11 | `CLAUDE_CODE_GIT_BASH_PATH`를 준 경우 훅과 `verify --run`의 `sh` 탐색 | PC | `sh` 탐색 순서를 고친다 |
| W12 | 동결 시험 중 Windows에서 실패하는 모듈 전체 목록 | CI | 7.1절 제외 목록에 이유와 함께 더한다 |
| W13 | 사용하는 Claude Code 버전이 `onFailure`를 받는가, `claude plugin validate` 통과 | PC·CI(Linux) | D94를 빼고 최소 버전을 안내 |

## 11. 구현자에게 남기는 것

- **계획의 첫 작업:** `P/`와 `T/`의 POSIX 전용 API(`fcntl`, `os.O_NONBLOCK`, `os.mkfifo`, `os.getuid`·`geteuid`, `signal.SIG*`, `start_new_session`, `/dev/` 경로 등)를 전수 점검해 목록으로 만든다. 심볼릭 링크 생성, 파이프에 대한 `select`처럼 Windows에서 제약이 있는 호출도 본다.
- 공통 모듈(잠금, 위치, 프로세스 분리, 진입점 입출력 설정)을 하나로 둘지 여럿으로 둘지, 이름, 래퍼 이름. `fcntl`·`msvcrt`는 함수 안에서 가져와 다른 플랫폼에서 import 오류가 나지 않게 한다.
- 계획 순서 제안(위 전수 점검 뒤): ① 잠금·`O_BINARY`·`newline`(Linux에서 이미 시험 가능) ② 위치·경로 ③ 래퍼와 문서 24줄·`hooks.json`·`test_layout`·`install_smoke` ④ 인코딩·프로세스·대시보드 ⑤ 시험 정리와 Windows 작업 ⑥ 안내·버전. 각 단계에서 Linux 전체 시험과 기준값 시험이 그대로 통과해야 한다.
- `os.replace` 재시도 횟수·간격, 잠금 대기 간격.
- 4단계 실행기는 이 래퍼를 그대로 쓰거나 같은 후보 규칙을 따른다(별도 결정은 4단계 계획에서).
- 3단계(0.3.0)가 병합된 뒤 시작한다. 그 사이 바뀐 `파일:줄`은 계획을 쓸 때 다시 확인한다.

## 12. 사용자 확인이 필요한 것

- (메인이 정한 것) D96 줄바꿈 규칙을 플랫폼 분기 없이 둔다. Linux에서도 CRLF 파일은 동작이 달라진다(LF 파일·기준값 시험은 같음). 대안: Windows에서만 적용.
