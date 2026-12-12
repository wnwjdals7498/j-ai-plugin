# L1 보안 훅 (설계서 6장)

데몬 모드 서브 세션의 도구 호출을 호출 직전에 가로채 **허용 / L2(메인 일회성 허용) / L3(사람)** 로 가른다. 판정 규칙은 `hflow/policy.py`, 실행은 `hflow/guard.py`, 훅 진입점은 `hooks/pre_tool_use.py`다.

## 훅이 로드되는 조건

- `hooks/hooks.json`은 셸(bash) 형식이다. Windows는 **Git Bash가 필요**하다(Claude Code가 못 찾으면 `CLAUDE_CODE_GIT_BASH_PATH`를 지정한다).
- Python은 환경 변수 `HFLOW_PYTHON` → 플러그인 설정 `python_path`(`CLAUDE_PLUGIN_OPTION_PYTHON_PATH`) → `python` 순이다. `${user_config.*}` 치환은 쓰지 않는다. 값을 저장하지 않은 플러그인(`--plugin-dir`)에서는 훅이 실행되지 않고 호출이 통과했다(Claude Code 2.1.346에서 확인). 데몬은 자기 Python을 `HFLOW_PYTHON`으로 넘긴다.
- 작업 세션이 아니면 셸이 Python을 띄우지 않고 0으로 끝낸다. 작업 세션에서 훅 실행이 실패하면 `exit 2`(차단)다.
- 훅 자체를 시작하지 못하는 경우(bash 없음·시간 초과)는 `onFailure: "continue"`라 **호출이 통과한다.** 그래야 플러그인을 켠 일반 세션이 통째로 막히지 않는다. 대신 데몬은 배정 전에 로드를 확인한다.
- **배정 전 로드 점검**(`guard_hosts.load_probe`): 배정할 계정의 claude를 같은 `--plugin-dir`로 띄워 SessionStart 훅이 표지를 남기는 것을 확인하고 곧바로 끝낸다(모델 호출을 막으려고 닿지 않는 `ANTHROPIC_BASE_URL`을 준다. 계정 `settings.json`의 `env`가 이 값을 덮으면 짧은 호출이 나갈 수 있다). PreToolUse는 같은 파일·같은 방식이라 함께 로드된다. 확인하지 못하면 배정하지 않는다. 결과는 계정별로 `GUARD_CHECK_TTL`초 재사용한다. 손으로 쓰는 `hflow guard check`는 계정 로드까지는 보지 않는다.
- 손으로 큐 작업을 돌리는 서브는 플러그인을 설치했거나 `--plugin-dir`로 띄워야 L1이 걸린다(`install-hosts`는 PreToolUse를 등록하지 않는다).

## 데몬 메인의 제한

데몬이 띄우는 메인은 작업 서브가 아니라 위 판정을 받지 않는다. 대신 `--permission-mode dontAsk`와 `--allowedTools Read Glob Grep Edit(//<큐 폴더>/reports/**) Edit(//<저장소>/.hflow-input/**) Bash(<hflow>:*)`로 띄운다(`Edit` 규칙은 `Write`에도 걸린다. Claude Code 2.1.346에서 확인). 훅도 `HFLOW_ROLE=daemon-main`이면 두 폴더 밖의 `Write`·`Edit`를 막는다(계정 설정의 allow 규칙이 넓어도 걸리게 하는 2차 방어). 셸 명령은 권한 규칙만 거른다.

## 적용 대상

- **판정표는 환경 변수 `HFLOW_TASK`가 있는 세션(데몬 모드 서브)에만 적용한다.** 그 밖의 세션(일반 사용자 세션, 대화형 herdr-crew 메인·서브)은 입력도 읽지 않고 `hflow`도 불러오지 않은 채 즉시 통과한다. 시험이 이를 고정한다.
- 적용 대상은 **fail-closed**다. 입력 파싱 실패, 예외, 큐 DB 접근 실패, 진행 중이 아니거나 이 세션의 것이 아닌 작업(`HFLOW_WORKER` 불일치 포함), 모르는 도구·명령은 허용하지 않는다. 훅 스크립트는 `hflow`를 불러오지 못해도 종료 코드 2로 끝난다.
- 막을 때는 **종료 코드 2 + stderr 사유**다(Claude Code·Codex 모두 차단으로 읽는다). 허용할 때 Claude는 `permissionDecision: "allow"` JSON을, Codex는 빈 성공을 받는다.

## 판정표

| 판정 | 예 |
| :--- | :--- |
| 허용(파일 도구) | worktree 안 읽기, `target_scope` 안 `Write`·`Edit`, `.hflow/`(작업 문서) 쓰기, 원본 저장소의 **파일 하나** 읽기, 작업 폴더 안 `Grep`·`Glob` |
| 허용(셸) | 아래 "셸 자동 허용" 세 가지만 |
| L2로 올림 | 그 밖의 모든 셸 명령(`git add`·`commit`, `rm`·`cp`·`mv`·`mkdir`·`touch`, `cd`, `find`, `sort`, `pytest`, `python`, `npm` …), 글롭·치환·리다이렉션·괄호·백슬래시가 있는 셸 문자열, `target_scope` 밖(worktree 안) 수정, worktree 밖 읽기, 작업 폴더 밖 폴더나 비밀 파일이 있는 폴더의 검색, `WebFetch`·`WebSearch`, 처음 보는 도구·MCP 도구, 비밀 값처럼 보이는 내용 |
| 거부 → `NEEDS_HUMAN` | worktree 밖 쓰기·삭제(심볼릭 링크·`..`·Windows 8.3/대소문자/UNC/대체 스트림 포함), 한 호출에서 합쳐 `BULK_DELETE_THRESHOLD`(20)개 이상 삭제, `git push`·배포·릴리스·패키지 게시, 네트워크 전송 명령(`curl wget ssh scp nc …`), 비밀 값 경로(`.env`·키·자격 증명)와 확실한 비밀 값 내용, 큐 폴더 `.herdr-flow/`·`.git` 내부 접근, `HERDR_CREW_ROLE`·`HERDR_ENV`·`HFLOW_*` 환경 변수 변경·해제, 훅·설정 파일(`.claude/` `.codex/` `.gemini/` `.githooks/` `.mcp.json` …) 수정 |
| 거부(사람 호출 없음) | 메인 전용 `hflow` 명령 호출(`queue add|permit|snapshot…`, `gate`, `worktree`, `crew`), 형식이 맞지 않는 입력, 종료 보고 뒤의 모든 도구 호출 |

## 셸 자동 허용

셸 문자열 해석은 우회가 쉬우므로 거부에 걸리지 않았어도 **아래에 맞는 것만** 허용한다(`hflow/guard_allow.py`). 조금이라도 불확실하면 올린다.

1. **acceptance**: 작업에 등록된 명령과 원문이 같은 것(앞뒤 공백만 무시. 공백·줄바꿈이 다르면 다른 명령이다).
2. **서브용 hflow**: `python <플러그인>/scripts/hflow.py queue finish|fail|handoff|human|propose|show|path …`(또는 플러그인 `bin/hflow`의 전체 경로). 스크립트 경로를 `realpath`로 비교한다. 맨이름 `hflow`, `python -m hflow`, 다른 위치의 `hflow.py`는 올린다. 지시문에 적힌 명령을 그대로 쓰면 된다.
3. **작은 읽기 명령**: 경로 없는 이름만(`./cat`·`cat.cmd`는 아니다).
   - Bash: `ls cat head tail wc grep pwd echo true false`, `git status|diff|log|show|ls-files|rev-parse`, `git branch`(목록만).
   - PowerShell: `Get-Content Get-ChildItem Select-String Get-Location Write-Output Select-Object`와 그 별칭, 같은 `git`.
   - 명령마다 정해 둔 옵션만 받는다. 옵션 축약·모르는 옵션은 올린다.
   - `grep -r`은 작업 폴더 안이고 그 아래에 비밀 파일이 없을 때만. `git` 경로 인자는 작업 폴더 안만.

따옴표는 괜찮지만 글롭(`*?[`)·`$`·백틱·리다이렉션·괄호·`~`·bash의 따옴표 밖 `\`·PowerShell의 `--%`·PowerShell이 따옴표·대시·공백으로 보는 유니코드 문자가 있으면 올린다. PowerShell의 둥근 따옴표는 ASCII 따옴표로 바꿔 거부 규칙을 검사한다. Bash·PowerShell을 둘 다 판정하며, Codex 호스트는 두 방언 모두에서 안전해야 허용한다(Codex의 `["bash","-lc",<문자열>]` 형식은 안쪽 문자열을 판정한다).

### L2가 쏟아지지 않는가

서브의 일상 작업은 파일 도구(`Read`·`Write`·`Edit`·`Grep`·`Glob`)가 하고 이것은 훅이 직접 판정한다. 커밋은 서브가 하지 않아도 된다(병합 관문이 범위 안 미커밋 변경을 모아 커밋한다). L2가 생기는 흔한 경우는 다음이다.

- **파일 삭제·이름 바꾸기**(`DELETE` 작업 포함): 도구에 삭제가 없어 `rm`·`git mv`를 쓰면 한 번 올라간다. 한 명령에 모아 쓴다.
- 등록되지 않은 검사 명령(`pytest` 등): `acceptance`로 등록하면 바로 돈다.
- `cd …`를 앞에 붙이는 습관: 작업 폴더가 이미 현재 폴더이므로 붙이지 않는다(지시문에 적는다).

## L2: 일회성 허용

올림이 나오면 훅이 `request_permission`으로 요청을 남기고(이벤트 `PERMISSION_ESCALATED`) `MAIN_PERMISSION_WAIT`(기본 300초) 동안 기다린다. 메인이 `hflow queue permit <REQ> --scope <범위> --once`로 허용하면 `consume_permit`이 토큰을 1회 소비해 통과시킨다.

- 대상 문자열: 파일 도구는 worktree 기준 상대 경로(허용 범위는 glob. 작업 폴더 밖 읽기는 절대 경로가 그대로 일치), 셸은 **명령 원문**(앞뒤 공백만 뺀 완전 일치. 200자를 넘거나 여러 줄이면 앞부분 + `#해시`라서 `--scope`에 요청에 적힌 값을 그대로 넣는다), 네트워크는 URL, 처음 보는 도구는 `tool:<이름>`.
- 여러 파일을 건드리는 호출(`apply_patch` 등)은 파일마다 요청이 생기고 모두 허용돼야 통과한다.
- 시간 초과·거부·토큰 없음은 **거부**다. 시간 초과한 요청은 `DENIED`(`decided_by=daemon`)로 닫아 나중에 허용해도 토큰이 생기지 않는다.
- 훅 `timeout`은 600초이고 대기는 최대 570초로 잘린다(`guard.HOOK_TIMEOUT`·`WAIT_MARGIN`). 호스트가 훅을 먼저 끊으면 호출이 막히지 않을 수 있으므로 대기를 이 안에 둔다.

## L3: 사람

거부 목록에 걸리면 훅이 `.hflow/decisions/<작업 id>-L1.md`(배경·선택지·추천안. 비밀 값처럼 보이는 글자는 가린다)를 쓰고 `human(...)`으로 작업을 `NEEDS_HUMAN`으로 바꾼 뒤 호출을 막는다. 서브는 기다리지 않고 종료한다. 이후 이 세션의 모든 도구 호출은 "작업이 진행 중이 아님"으로 막힌다.

## 호스트별 강제 가능 여부

| 호스트 | 강제 | 근거 |
| :--- | :--- | :--- |
| claude | 가능(조건부) | PreToolUse 훅이 종료 코드 2로 차단한다. **시간 초과·실행 실패·2가 아닌 오류는 호출을 막지 않는다**(공식 문서). 그래서 배정 전에 `hflow guard check claude`(= `guard_hosts.check`)로 훅이 실제로 시작하고 차단 신호를 내는지 확인한다. `disableAllHooks`는 settings 검사로 잡는다. |
| codex | 불확실 → 배정 불가 | 훅 실패·시간 초과 때 막히는지 문서에 없다(클라우드 문서는 실행될 수 있다고 적음). 훅 신뢰 승인과 `--dangerously-bypass-hook-trust` 우회가 있고, WebSearch 같은 호스팅 도구는 훅이 불리지 않으며, 문서가 "완전한 강제 경계가 아니다"라고 적는다. |
| agy | 불확실 → 배정 불가 | PreToolUse에 해당하는 훅의 입력·차단 형식을 공식 문서로 확인하지 못했다. |

`guard_hosts.unassignable_hosts()`가 배정 불가 호스트와 이유를 돌려준다(5단계 데몬이 쓴다). 컨테이너(L0) 어댑터가 있으면 정책을 다시 정할 수 있다.

## 이 훅이 막지 못하는 것

L1은 **명령어 필터이고 1차 방어가 아니다**(설계서 6장 첫머리). 아래는 막지 못한다.

- **테스트·빌드를 통한 임의 실행**: `acceptance`로 등록된 명령(`pytest`·`npm test`·`make` …)은 L1이 허용한다. 서브가 `conftest.py`·`Makefile`·테스트 코드에 임의 코드를 넣고 그 명령이 돌면 외부 전송·밖 쓰기도 가능하다. 등록되지 않은 같은 명령은 L2로 올라가지만, **메인이 허용하면 그 안에서도 마찬가지**다.
- **acceptance 실행은 격리되지 않는다.** 병합 관문의 `acceptance`는 호스트에서 그대로 돈다(`merge_gate.default_runner`). 격리는 6단계 컨테이너 어댑터의 몫이다.
- **저장소 설정이 부르는 프로그램**: 허용한 `git diff`·`log`는 사용자가 미리 설정해 둔 `diff.external`·textconv·`core.fsmonitor`를 부를 수 있다(서브는 `.git` 설정을 못 바꾼다).
- **언어 런타임 안의 동작**: 허용된 `python script.py`가 있다면(등록 acceptance 등) 그 안의 파일·네트워크 접근은 보이지 않는다. 문자열로 쪼개 조립한 명령(`$(...)` 등)은 올리기만 하고 내용을 풀지 못한다.
- **심볼릭 링크·junction을 만드는 명령**은 올리지만, 이미 있는 링크가 가리키는 곳은 파일 도구·셸 경로 인자에서만 `realpath`로 푼다. 명령 안에서 서브 프로세스가 따라가는 경로는 모른다.
- **파일 내용의 비밀 값**은 정규식으로 찾는다. 쪼개 쓰거나 인코딩하면 못 찾는다.
- **훅이 시작조차 못 하는 경우**(Python 실행 파일 없음, 훅 비활성화, Codex 신뢰 미승인)는 호스트가 호출을 막지 않는다. 배정 전 `check`와 호스트 선택으로만 줄일 수 있다.
- **WebSearch 같은 호스팅 도구와 호스트가 훅을 부르지 않는 경로**는 보이지 않는다.
- **탐지는 이름 기준**이다. 허용 목록 밖의 명령으로 `git push`와 같은 일을 하는 도구(`gh`·`curl`은 거부 목록에 있으나 새 도구는 없다)는 올라가기만 한다.
- 서브가 큐 파일을 직접 여는 것은 경로 인자에서만 막는다. 같은 사용자 권한의 다른 프로세스가 DB를 여는 것은 막지 못한다(L0 마운트의 몫).

따라서 데몬 모드는 L1을 **보조 방어**로 두고, 신뢰할 수 없는 입력(외부 문서·웹)을 다루는 작업은 컨테이너(L0)에서 돌린다.

## 확인과 점검

```
hflow guard hosts            # 호스트별 강제 가능 여부
hflow guard check claude     # 배정 전 점검: 훅이 시작하고 차단 신호(종료 코드 2)를 내는지, disableAllHooks 여부
python -m unittest discover -s herdr-flow/tests -p "test_guard_*.py"
```
