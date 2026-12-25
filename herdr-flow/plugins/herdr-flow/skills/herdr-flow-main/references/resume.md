# 멈춘 서브 재개 (herdr-flow)

긴 작업을 서브에게 순서대로 맡길 때 서브가 멈추는 경우와 재개하는 방법을 정리한다. 메인은 서브를 감시하다가 멈추면 종류를 가려 아래 순서대로 처리한다. [`rules.md`](rules.md) 6절(서브 기동·지시·회수)을 보완한다. `HFLOW`·`CREW`는 [`hosts.md`](hosts.md)의 값이다.

## 1. 멈춤 종류와 감지

| 종류 | 감지 | 처리 |
|---|---|---|
| 완료 | `$RUN/<task>.report.md` 생성 또는 화면 `CREW-DONE <task>` | 3절 검증 → 회수 → 다음 작업 |
| 질문 | `$RUN/<task>.question.md` 또는 화면 `CREW-QUESTION <task>` | 사용자에게 묻고 답을 서브에 보냄 |
| 권한 확인창 | 화면 문구: claude `Do you want to proceed?`·`Do you want to make this edit`, agy `Run this command?`·`Requesting permission`, 공통 `1. Yes` | 4절 |
| 폴더 신뢰창 | `trust this folder`·`Accessing workspace` | 4절(작업 폴더면 신뢰 대상) |
| 사용량 한도 | `usage limit`·`rate limit`·`limit reached`·`hit your limit`·`quota exceeded`·`RESOURCE_EXHAUSTED`·`resets at`·`try again in` | 5절 인수인계 |
| 패널 사라짐 | `herdr pane read`가 `not found` | handoff로 새 세션(5절) |

감시는 메인이 직접 폴링하지 않는다. 백그라운드 셸에서 `hflow watch`를 돌리고 이벤트가 나면 끝나게 한다(종료 알림이 메인을 깨운다). 화면은 60초마다 읽는다(`WATCH_INTERVAL` 환경 변수로 초 단위 변경). PowerShell·Git Bash·POSIX 셸 어디서든 같다. 확인창은 두 번 연속 보일 때만 멈춤으로 본다(잠깐 지나가는 화면 제외).

```bash
HFLOW watch <task-id> <pane> <agent-name>
# 출력 첫 줄: DONE | QUESTION | LIMIT | PROMPT | GONE (PROMPT·LIMIT은 화면 꼬리 20줄을 같이 출력)
```

`DONE`·`QUESTION` 마커 줄은 `CREW-DONE <task>`만 있는 줄(앞에 `●` 같은 글머리 기호는 허용)이어야 한다. 지시문 속 문장은 마커로 보지 않는다.

## 2. 순차 실행 루프

단계형 작업(예: 구현 로드맵 R1~Rn)은 한 세션에 한 단계씩 맡긴다.

1. 지시문 `$RUN/<task>.brief.md`를 쓴다. 공통 규칙 파일 하나(`<project>-common.md`)를 가리키고, 앞 단계 보고서의 "다음 단계에 넘길 것"과 이월 메모를 넣는다.
2. `CREW pick <task종류>` → `slot` → `launch` → `herdr agent prompt`로 지시한다.
3. `HFLOW watch`를 백그라운드로 건다.
4. `DONE`이면 보고서·커밋을 확인하고, 필요하면 캡처를 직접 본다. push가 허용된 원격에만 push한다.
5. `CREW release <name>`로 회수하고 다음 단계로 간다(1로).

지시 문장 안 경로는 슬래시(`<RUN>/<task>.brief.md` 형태)로 쓴다. 셸 큰따옴표 안의 `\\$t`는 변수가 풀리지 않고 `$t`가 그대로 간다.

## 3. 서브 공통 규칙에 넣을 것

- **인수인계 파일:** `$RUN/<task>.handoff.md`를 큰 단계마다(최소 30분마다) 갱신한다. 담을 것은 목표 요약, 끝난 것과 커밋 해시, 진행 중인 것, 커밋 안 된 변경, 다음 할 일 순서, 마지막 테스트 결과, 잠금 파일 상태, 스스로 정한 판단이다.
- **커밋:** 작은 단위로 자주 한다. 언제 끊겨도 다음 세션이 `git log`로 이어받을 수 있어야 한다.
- **질문 규칙:** 결정이 없으면 더 진행할 수 없을 때만 `question.md`를 쓰고 `CREW-QUESTION <task>`를 출력하고 멈춘다. 기본값으로 정할 수 있으면 정하고 보고서 "판단"에 적는다.
- **보고서:** 결과 한 줄 → 근거(커밋, 테스트 명령과 결과 수, 캡처 경로) → 판단 → 남은 것·다음 단계에 넘길 것 순서다.

## 4. 권한·신뢰 확인창

권한·신뢰 확인창은 **메인이 직접 관리한다**. 메인은 아래 기준으로 판단해 "승인" 열은 직접 승인하고, "사용자에게 묻기" 열과 기준으로 판단이 서지 않는 요청만 사용자에게 묻는다. 사용자가 "승인은 모두 물어봐"처럼 되돌리면 그 말을 따르고, 프로젝트 메모리 등에 사용자 말 그대로 기록한다.

1. 화면(`herdr agent read <name> --source visible`)에서 요청 명령 전체를 읽는다.
2. 판단 기준

   | 승인 | 사용자에게 묻기 |
   |---|---|
   | 저장소 안 읽기·검색, 빌드·테스트(프로젝트의 빌드·테스트 명령, 검사 스크립트) | `git push`(특히 공개 원격), `--force`, `reset --hard` |
   | `git status/diff/log/show/add/commit` | 대량 삭제(`rm -rf`, `Remove-Item -Recurse`) |
   | 작업용 잠금 파일 생성·삭제 | 원본·읽기 전용 자료 쓰기 |
   | 자기가 띄운 에뮬레이터 프로세스 | 사용자 프로그램(에디터 등) 종료, `taskkill`·`Stop-Process` |
   | 작업 폴더 신뢰 | 외부 전송(`curl`·`Invoke-WebRequest`), 비밀값 |

3. 승인은 `herdr agent send-keys <name> 1`(이번만)이다. 같은 형태가 반복되면 `3`(설정에 영구 저장)을 고른다. 이 경우 접두사가 길어 재사용되지 않는 일이 많으니 5단계의 규칙 추가가 낫다.
4. 승인한 명령은 `$RUN/<task>.approvals.log`에 시각과 함께 메인이 남긴다. `hflow watch`에는 자동 승인 기능이 없다(`PROMPT`로 끝나면 메인이 위 기준으로 판단한다). 권한 자동화는 서브 CLI의 허용 규칙(5단계)과 보안 훅으로 한다.
5. 자주 나오는 명령은 도구별 허용 규칙에 미리 넣는다. 바꾸기 전에 백업한다.

   | 도구 | 파일 | 형식 | 주의 |
   |---|---|---|---|
   | claude | `<config_dir>/settings.json` `permissions.allow` | `Bash(git add:*)`, `PowerShell(<빌드·테스트 명령>:*)` | 계정마다 설정 폴더가 다르다(claude-co·claude-per 둘 다) |
   | agy | `~/.gemini/antigravity-cli/settings.json` `permissions.allow` | `command(<명령 접두사>)` | 접두사 일치라 뒤에 이어 붙인 명령도 통과한다. 같은 일을 `$psi = ...`, `Start-Process ...`, `& '...exe'`처럼 여러 형태로 쓰니 형태마다 넣는다. agy가 `3`으로 저장할 때 파일을 다시 쓰므로 저장 뒤 내 규칙이 남았는지 확인한다 |
   | codex | `~/.codex/rules/default.rules` | `prefix_rule(pattern=["git","add"], decision="allow")` | 인자 목록 접두사라 `powershell.exe -Command "<문자열>"`로 감싼 명령에는 닿지 않는다 |

   이미 떠 있는 세션은 시작 때 읽은 설정을 쓰므로, 새 규칙은 다음 세션부터 확실하다.
6. 폴더 신뢰창이 작업 폴더가 아닌 곳에서 뜨면, 승인하는 대신 이미 신뢰된 폴더(예: `$RUN`)를 작업 폴더로 다시 띄우고 지시문에서 절대 경로로 작업하게 한다.

## 5. 사용량 한도 → 인수인계

사용자가 "한도로 멈추면 다른 에이전트로 이어서"를 허용했을 때 쓴다. 허용이 없으면 cooldown을 걸고 초기화까지 기다린 뒤 사용자에게 알린다.

1. `CREW cooldown <agent> --minutes <초기화까지 분, 모르면 60>`
2. `CREW pick <task종류> --avoid <agent>`로 다른 에이전트를 고른다.
3. 새 세션을 띄우고 이렇게 지시한다: "이전 세션이 사용량 한도로 멈춰서 네가 인수인계받는다. 먼저 `<task>.handoff.md`와 `git log/status`를 읽고 이어서 해: `<task>.brief.md`"
4. 이전 세션이 남긴 잠금 파일(예: 편집기·빌드 도구가 남긴 잠금)은 새 세션이 확인하고 지운다.
5. 기존 세션을 `CREW release`로 닫는다.
6. 새 세션에 감시를 다시 건다.

모든 에이전트가 막혔으면(`pick` 종료 코드 4) 초기화 시각과 함께 사용자에게 알리고 멈춘다.

## 6. 흔한 실수

| 실수 | 대신 |
|---|---|
| 감시 없이 서브를 띄우고 사용자 질문에만 확인 | 띄우자마자 `HFLOW watch`를 백그라운드로 건다 |
| 확인창을 몇십 분 방치 | 감시가 확인창을 잡아 `PROMPT`로 깨운다 |
| 저장소 읽기·테스트 승인까지 사용자에게 넘김 | 4절 "승인" 열은 메인이 직접 승인하고 approvals.log에 남긴다 |
| `3`(영구 허용)을 눌렀으니 끝 | agy·claude 접두사는 명령 전체 앞부분이라 다음엔 다른 형태로 또 묻는다. 형태별 규칙을 넣는다 |
| 한도에 걸린 세션을 살려 둔 채 새 세션 시작 | 같은 파일·잠금을 두 세션이 잡는다. 기존 세션은 닫는다 |
| handoff 없이 새 세션에 처음부터 지시 | 중복 커밋·충돌이 난다. handoff와 `git log`부터 읽게 한다 |
