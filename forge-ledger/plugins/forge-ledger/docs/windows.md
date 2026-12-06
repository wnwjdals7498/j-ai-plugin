# Windows에서 사용하기

forge-ledger는 0.4.0부터 Windows 11의 네이티브 Claude Code(WSL 없이 Windows에 바로 설치한 Claude Code)에서 동작합니다. 훅과 명령은 Git for Windows에 든 Git Bash의 `sh`로 Python 래퍼(플러그인의 `py.sh`, Python을 찾아 실행하는 작은 셸 스크립트)를 거쳐 실행합니다.

## 설치 전제

- Windows 11
- Windows용 Claude Code v2.1.295 이상. 비밀값 검사 훅(PreToolUse, 파일 쓰기·MCP 호출 전에 도는 훅)에는 `"onFailure": "continue"`(훅이 실패해도 도구 호출을 막지 않음)가 들어 있고, Claude Code는 이 설정을 v2.1.295부터 지원합니다. 이 설정이 동작하지 않으면 Git Bash가 없는 Windows에서 훅 실패가 모든 파일 쓰기와 MCP 호출을 막을 수 있습니다.
- Git for Windows(Git Bash 포함)
- Python 3.9 이상. python.org 설치본을 권장하며, 설치 화면에서 "PATH에 추가"를 선택하세요. Microsoft Store 별칭이 `python3`를 가로채면 설정 > 앱 > 앱 실행 별칭에서 끄거나 `FORGE_LEDGER_PYTHON`을 지정하세요.

## Git Bash를 못 찾을 때

Claude Code가 Git Bash를 찾지 못하면 `settings.json`의 `env.CLAUDE_CODE_GIT_BASH_PATH`에 `bash.exe` 경로를 지정하고 새 세션을 여세요.

```json
{
  "env": {
    "CLAUDE_CODE_GIT_BASH_PATH": "C:/Program Files/Git/bin/bash.exe"
  }
}
```

Windows에서 `work verify --run`은 검증 명령을 PATH의 `sh`로 실행하고, 없으면 `CLAUDE_CODE_GIT_BASH_PATH`가 가리키는 파일을 씁니다. 둘 다 없으면 `검증 명령을 실행할 sh가 없음(Git for Windows 필요)` 오류로 끝나고 아무것도 기록하지 않습니다.

## 여러 Python이 있을 때

래퍼는 `FORGE_LEDGER_PYTHON` → `python3` → `py -3` → `python` 순서로 실제로 Python 3.9 이상이 도는 첫 후보를 씁니다. 특정 Python을 고정하려면 `settings.json`의 `env.FORGE_LEDGER_PYTHON`에 경로를 지정하세요.

```json
{
  "env": {
    "FORGE_LEDGER_PYTHON": "C:/Users/<사용자>/AppData/Local/Programs/Python/Python312/python.exe"
  }
}
```

쓸 수 있는 후보가 없으면 래퍼가 `forge-ledger: Python 3.9 이상을 찾지 못함. Python을 설치하거나 FORGE_LEDGER_PYTHON에 python.exe 경로를 지정`을 출력하고 종료 코드 1로 끝납니다.

## 파일 위치

| 무엇 | Linux | Windows |
|---|---|---|
| 프로필 파일 | `~/.config/forge-ledger/profiles.yml` | `%APPDATA%\forge-ledger\profiles.yml` |
| 상태 폴더(허브 DB, 일지, 호출 한도, 4단계 토큰) | `~/.local/state/forge-ledger/` | `%LOCALAPPDATA%\forge-ledger\` |
| 이전 매니페스트 | `~/.local/state/forge-ledger/migrations/` | `%LOCALAPPDATA%\forge-ledger\migrations\` |
| 바꾸는 변수 | `FORGE_LEDGER_PROFILES_FILE`, `FORGE_LEDGER_STATE_DIR`, `XDG_*` | 같음(절대 경로 `C:/…`로) |

허브 DB는 저장소 상태를 모아 두는 로컬 데이터베이스, 이전 매니페스트는 `migrate` 명령이 남기는 이전 기록입니다. 4단계 토큰은 0.5.0에서 더할 예정인 Linear 로그인 토큰입니다. Windows에서는 `HOME`을 위치 결정에 쓰지 않고, `~`는 `USERPROFILE`로 풉니다.

프로필의 `path:`는 `C:/work/repo` 형식(슬래시)으로 쓰세요.

## 위치 바꾸기

Windows 사용자 환경 변수로 지정하고 새 세션을 여세요. 그래야 Claude 세션과 일반 터미널이 같은 값을 봅니다. `FORGE_LEDGER_PROFILES_FILE`은 파일 경로, `FORGE_LEDGER_STATE_DIR`은 폴더 경로입니다. 기존 파일은 자동으로 옮겨지지 않습니다. 이전 매니페스트는 `FORGE_LEDGER_STATE_DIR`을 따르지 않고 `XDG_STATE_HOME`을 따릅니다.

- 예: `FORGE_LEDGER_PROFILES_FILE` = `C:/Users/<사용자>/forge-ledger-config/profiles.yml`
- 예: `FORGE_LEDGER_STATE_DIR` = `C:/Users/<사용자>/forge-ledger-state`

## 권한

플러그인은 자기가 쓰는 파일, 새로 만든 폴더, 기본 위치의 폴더를 본인 계정만 접근하도록 좁힙니다(ACL, 파일·폴더별 접근 권한 목록). 변수로 지정한 **이미 있는** 폴더의 권한은 바꾸지 않으며, 넓으면 `profile show`가 다음 경고만 냅니다.

`경고: 이 폴더는 본인 전용으로 보호되지 않음: <폴더> (docs/windows.md)`

아직 없는 forge-ledger 전용 경로를 지정하면 플러그인이 만들면서 좁힙니다. ACL이 없는 드라이브(FAT32 등)면 NTFS 로컬 드라이브로 옮기세요. 같은 PC의 관리자는 소유권을 가져가 읽을 수 있습니다.

## Bash 도구로 실행

명령은 Bash 도구로 실행됩니다. 명령·스킬 문서의 실행 줄은 bash 문법이라 PowerShell 도구로 돌리면 실패할 수 있습니다. PowerShell 도구를 쓰지 않으려면 `settings.json`의 `env.CLAUDE_CODE_USE_POWERSHELL_TOOL`을 `"0"`으로 지정하세요.

비밀값 검사 훅은 Write·Edit·MultiEdit 도구와 MCP 호출만 봅니다. PowerShell 도구로 `.ledger/`에 쓴 내용은 비밀값 검사를 하지 않습니다. Bash 도구 명령으로 쓴 내용을 검사하지 않는 것과 같은 한계입니다.

## 비밀값 검사 훅 경고

세션 시작 요약에 다음 경고가 보이면 비밀값 검사 훅이 동작하지 않는 상태입니다.

`경고: 비밀값 검사 훅(PreToolUse)이 동작하지 않습니다: <원인>. docs/windows.md 확인`

이 훅은 고장 나면 도구 호출을 막지 않고 통과시킵니다. 그래서 SessionStart 훅이 세션을 시작할 때 같은 검사 경로(래퍼·훅 파일 확인, `hooks/pre_tool_use.py` 불러오기, 표본 비밀값 차단)를 점검하고, 실패하면 이 경고를 냅니다. 경고가 보이는 동안에는 `.ledger/` 쓰기와 MCP 호출의 비밀값 검사가 빠집니다.

| `<원인>` | 뜻 | 대처 |
|---|---|---|
| `py.sh 파일이 없음`, `pre_tool_use.py 파일이 없음` | 설치본에서 래퍼나 검사 훅 파일이 빠졌습니다 | 플러그인을 다시 설치하고 새 세션을 엽니다 |
| `hooks.json을 읽지 못함(<오류 이름>)`, `hooks.json의 PreToolUse 명령이 래퍼와 pre_tool_use.py를 가리키지 않음` | 설치본의 훅 정의가 손상되거나 바뀌었습니다 | 플러그인을 다시 설치하고 새 세션을 엽니다 |
| `pre_tool_use.py를 불러오지 못함(<오류 이름>)`, `pre_tool_use.py를 읽지 못함` | Python이 검사 모듈을 불러오지 못했습니다 | 플러그인을 다시 설치하고 새 세션을 엽니다 |
| `표본 비밀값을 차단하지 못함` | 검사 모듈은 불러왔지만 표본 비밀값을 막지 못했습니다 | 플러그인을 다시 설치합니다. 계속되면 경고 문구와 함께 문제를 알려 주세요 |
| `점검 실패(<오류 이름>)` | 점검 자체가 실패했습니다 | 새 세션을 엽니다. 계속되면 다시 설치합니다 |

Git Bash(`sh`)나 Python을 찾지 못하면 SessionStart 훅의 점검도 돌지 않아 이 경고가 나오지 않습니다. 이때도 비밀값 검사는 빠집니다. Git Bash는 [Git Bash를 못 찾을 때](#git-bash를-못-찾을-때) 절, Python은 [여러 Python이 있을 때](#여러-python이-있을-때) 절을 따르세요.

## 그 밖의 메시지

- `forge-ledger: 입력을 UTF-8로 읽지 못해 검사하지 못함`: 비밀값 검사 훅이 Claude Code의 입력을 UTF-8로 읽지 못해 이번 호출을 검사하지 않고 통과시켰습니다.
- `허브 DB를 다른 프로세스(대시보드 등)가 쓰는 중. 종료 뒤 다시 실행`: 허브 DB를 다시 만들어야 하는데 대시보드 등 다른 프로세스가 DB를 열고 있습니다. 대시보드를 끄고(띄운 세션에 멈추라고 요청하거나 터미널에서 Ctrl+C) 다시 실행하세요.

## 줄바꿈

Git의 `core.autocrlf=true` 설정으로 CRLF(Windows 줄바꿈)로 체크아웃된 저장소 파일은 CRLF를 유지해 씁니다. 줄바꿈만 다른 파일은 같은 파일로 봅니다. 새로 만드는 파일은 LF입니다.
