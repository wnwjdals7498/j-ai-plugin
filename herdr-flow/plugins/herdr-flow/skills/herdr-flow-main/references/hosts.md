# herdr-flow 호스트별 값

`references/rules.md`에서 쓰는 호스트별 값이다. `hflow`를 실행하는 방법은 호스트마다 다르다. 세션 시작 문맥의 `hflow 폴더: <경로>`가 플러그인 폴더이고, 아래 `HFLOW`는 이 값으로 채운다.

| 호스트 | `HFLOW` |
|---|---|
| claude (플러그인 설치) | `hflow`(플러그인 `bin`이 PATH에 들어간다. PowerShell은 `hflow.cmd`도 같다) |
| codex, agy, opencode, 플러그인 없이 링크만 건 claude | `python <hflow 폴더>/scripts/hflow.py`. Windows에서 `python3`은 쓰지 않는다. `python`, `py -3`, 설정한 경로 중 되는 것을 쓴다 |

아래 `CREW`는 모두 `<HFLOW> crew --main <호스트>`다.

## 에이전트 켜고 끄기(호스트별)

명령은 어느 호스트나 `CREW agents [disable|enable <이름>...]`다. 규칙은 `rules.md` 4절.

| 호스트 | 쓰는 법 |
|---|---|
| claude (플러그인 설치) | 슬래시 명령 `/herdr-flow:agents`(목록 → 질문 → 반영), `/herdr-flow:agents disable agy` |
| claude (링크만 건 경우) | 슬래시 명령이 없다. "쓸 에이전트를 고르자"라고 말하면 메인이 `python <hflow 폴더>/scripts/hflow.py crew agents`를 실행한다 |
| codex, agy, opencode | 슬래시 명령이 없다. 같은 말로 요청하면 메인이 `python <hflow 폴더>/scripts/hflow.py crew agents`로 목록을 보여 주고 답을 받아 `disable`·`enable`한다 |

설정은 호스트가 아니라 PC(`~/.config/herdr-crew/agents.json`)에 저장돼 모든 호스트의 메인에 똑같이 적용된다.

## claude (Claude Code)

| 항목 | 값 |
|---|---|
| `CREW` | `<HFLOW> crew --main claude` |
| 메인 에이전트 | `--main claude`를 hflow가 `CLAUDE_CONFIG_DIR`(없으면 `~/.claude`)와 각 claude 에이전트의 `config_dir`을 비교해 claude-co(회사) 또는 claude-per(개인)로 정한다. 기본값은 claude-co=`~/.claude`, claude-per=`~/.claude-personal`(`claude-per` 래퍼)이고, 호스트마다 다른 값은 `~/.config/herdr-crew/local.json`이 덮어쓴다(`INSTALL.md`). |
| 대기 방법 | Bash 도구 `run_in_background: true`로 `herdr agent wait <name> --timeout <ms>; herdr pane wait-output <pane> --regex "(?m)^[^\r\n[:alnum:]]*CREW-DONE <task-id>[ \t\r]*$" --source recent-unwrapped --lines 400 --timeout 3000`을 실행한다. 완료 알림이 오기 전에는 사용자와 소통하거나 다른 서브를 지시한다. 출력 파일을 폴링하지 않는다. |
| 내장 서브에이전트 | `Agent` 도구. `references/rules.md` 5절 마지막 순위다. |

## codex (Codex)

| 항목 | 값 |
|---|---|
| `CREW` | `<HFLOW> crew --main codex` |
| 메인 에이전트 | codex. `pick`은 codex 모델을 다른 모든 에이전트 뒤로 보낸다. |
| 대기 방법 | 셸 명령 `herdr agent wait <name> --timeout 600000`을 실행한다(셸 도구 시간 제한보다 짧게). 시간 초과면 `herdr agent read <name> --source recent-unwrapped --lines 40`으로 진행 여부만 보고 다시 기다린다. 그다음 `herdr pane wait-output <pane> --regex "(?m)^[^\r\n[:alnum:]]*CREW-DONE <task-id>[ \t\r]*$" --source recent-unwrapped --lines 400 --timeout 3000`. |
| 내장 서브에이전트 | Codex 하위 에이전트 기능. `references/rules.md` 5절 마지막 순위다. |

## agy (Antigravity CLI)

| 항목 | 값 |
|---|---|
| `CREW` | `<HFLOW> crew --main agy` |
| 메인 에이전트 | agy. `pick`은 agy 모델(hydrogen, argon 등 agy가 제공하는 모든 모델)을 다른 모든 에이전트 뒤로 보낸다. |
| 대기 방법 | 셸 명령 `herdr agent wait <name> --timeout 600000`을 실행한다. 시간 초과면 `herdr agent read <name> --source recent-unwrapped --lines 40`으로 진행 여부만 보고 다시 기다린다. 그다음 `herdr pane wait-output <pane> --regex "(?m)^[^\r\n[:alnum:]]*CREW-DONE <task-id>[ \t\r]*$" --source recent-unwrapped --lines 400 --timeout 3000`. |
| 내장 서브에이전트 | agy swarm·subagent 기능. `references/rules.md` 5절 마지막 순위다. |

## opencode (OpenCode)

| 항목 | 값 |
|---|---|
| `CREW` | `<HFLOW> crew --main opencode` |
| 메인 에이전트 | opencode. |
| 대기 방법 | 셸 명령 `herdr agent wait <name> --timeout 600000`을 실행한다(셸 도구 시간 제한보다 짧게). 시간 초과면 `herdr agent read <name> --source recent-unwrapped --lines 40`으로 진행 여부만 보고 다시 기다린다. 그다음 `herdr pane wait-output <pane> --regex "(?m)^[^\r\n[:alnum:]]*CREW-DONE <task-id>[ \t\r]*$" --source recent-unwrapped --lines 400 --timeout 3000`. |
| 내장 서브에이전트 | OpenCode의 하위 에이전트 기능. `references/rules.md` 5절 마지막 순위다. |

OpenCode 2는 `opencode --standalone`으로 띄워야 세션 시작 안내가 들어간다(`CREW launch`는 `--help`에 이 옵션이 있으면 붙인다)(`INSTALL.md`).
