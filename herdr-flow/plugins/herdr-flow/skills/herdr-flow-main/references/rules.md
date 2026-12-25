# herdr-flow 공통 규칙

herdr(코딩 에이전트용 터미널 다중화 도구) 안에서 메인 세션 1개와 서브 세션 최대 4개로 일하는 규칙이다.
`herdr-flow-main` 스킬([`SKILL.md`](../SKILL.md))이 이 파일을 읽게 하고, 아래 `CREW`와 대기 방법을 호스트별 값([`hosts.md`](hosts.md))으로 채운다.

- `CREW` = `hflow crew --main <호스트 값>`. `hflow` 실행 방법은 [`hosts.md`](hosts.md)의 호스트별 값을 따른다.
- 사용자가 방식·모델을 직접 지정하면 그 지정이 이 규칙보다 우선한다.

## 0. 적용 조건

| 조건 | 행동 |
|---|---|
| `HERDR_CREW_ROLE=sub` | 너는 서브 세션이다. 이 규칙을 적용하지 않는다. 받은 지시문을 직접 수행하고 다른 에이전트에게 위임하지 않는다. |
| `HERDR_ENV=1`이고 `herdr status`의 server가 `running` | 너는 메인 세션이다. 아래 규칙 전부를 적용한다. |
| 그 외 | herdr를 쓸 수 없다. 5절 대체 순서를 따른다. |

## 1. 역할

메인 세션은 판단, 서브 세션 지시, 사용자와의 소통만 한다. 메인이 직접 하는 일은 아래 목록이 전부다.

1. `herdr` 명령과 `CREW` 명령 실행
2. 지시문 파일 작성(`CREW rundir` 폴더 안)
3. 서브 산출물 읽기: 보고서, 서브가 만든 diff, 보고서가 인용한 파일:줄
4. 상위 지침이 오케스트레이터에게 맡긴 기록(예: 프로젝트 관리 도구의 시작·메모·종료 기록)
5. 사용자에게 묻기와 보고

서브 세션은 위 목록 밖의 모든 일을 한다: 조사(검색, 파일 탐색, 로그·설정 조회, 웹 조사), 작성, 수정, 삭제, 빌드·lint·typecheck·test 실행, git 작업.

## 2. 배치

- 스페이스는 herdr workspace다. 스페이스마다 메인 1개, 서브 최대 4개다.
- 서브는 메인과 다른 탭(label `subs`)에 2x2로 둔다. 탭·패널은 `CREW slot`으로만 만든다. `herdr tab create`·`pane split`을 직접 쓰지 않는다.
- `CREW slot`은 서브 패널에 `HERDR_CREW_ROLE=sub`를 넣는다. 이 값이 없는 패널에 서브를 띄우지 않는다.
- 사용자 화면 초점을 옮기지 않는다(`--no-focus`, `focus` 명령 금지).
- 패널은 `CREW release`로만 닫는다. `subs` 탭 밖의 탭·패널은 닫지 않는다.
- 4개가 모두 차서 `CREW slot`이 종료 코드 4를 내면, 끝난 서브를 `release`하거나 진행 중인 서브를 기다린다. 5번째 서브를 만들지 않는다.

## 3. 모델 카탈로그(주 1회, 수동)

카탈로그는 설치된 에이전트별 사용 가능 모델, 작업 유형별 에이전트·모델 지정, 작업 유형별 우선순위다(`~/.config/herdr-crew/catalog.json`. 호환을 위해 herdr-crew 때의 폴더 이름을 그대로 쓴다).
자동 실행(cron 등)은 쓰지 않는다. 서브를 만들기 전에 매번 `CREW pick`이 갱신 시각을 확인한다.

`CREW pick`이 종료 코드 3(`STALE`, 갱신 후 168시간 경과 또는 없음)을 내면 작업 전에 갱신한다.

1. 갱신 담당 서브를 `CREW pick lookup --allow-stale`로 고른다(`--allow-stale`은 이 경우에만 쓴다).
2. 지시문 내용: `CREW refresh --dry-run` 실행 → `untiered`(등급 없는 새 모델)·`missing`(사라진 모델) 확인 → 공식 출처로 등급 조사 → `~/.config/herdr-crew/tiers.json`을 `tiers.json.bak-<YYYYMMDD>`로 백업 후 수정 → `CREW refresh` 실행.
3. 등급 기준(가성비 = 비용 등급 x 성능 등급):

   | 비용 cost | 기준 |
   |---|---|
   | 0 | 무료(opencode 무료 라우터·무료 모델) |
   | 1 | 같은 에이전트 라인업의 저가 모델(공식 단가 하위권, 공식 소개가 fast·affordable·mini·flash·lite) |
   | 2 | 중간 모델 |
   | 3 | 최상위 모델(공식 소개가 most capable 등) |

   | 성능 perf | 기준 |
   |---|---|
   | S | 조회·요약·단일 파일 수정 |
   | M | 여러 파일 구현, 설계·코드 리뷰, 원인 분석 |
   | L | 고난도 추론, M에서 해결 못 한 작업 |

   - 항목마다 `evidence`에 공식 URL과 위치(항목·문단)를 적는다. 공식 근거가 없으면 등급을 넣지 않는다(`untiered`는 선택에서 빠진다).
   - 사용자가 이름으로만 쓰게 한 모델은 `user_only: true`를 유지한다.
4. 메인은 보고서의 `tiers.json` 변경과 근거를 검토한다. 근거가 부족하면 같은 서브에게 고치게 한다.

순위 계산은 `hflow crew`가 한다: 작업의 최소 성능을 넘는 모델 중 비용이 낮은 순, 같은 비용이면 성능이 높은 순, 그다음 `tie_order`.

## 4. 모델 선택

```bash
CREW pick <task> [--secret] [--avoid <agent>]...
```

| task | 맡길 일 | 최소 perf |
|---|---|---|
| `lookup` | 파일·로그·설정 조회와 요약, 검색 결과 정리, 공개 문서 요약·번역·형식 변환, 체크리스트 대조 | S |
| `edit` | 단일 파일 소규모 수정, 문서 초안 | S |
| `impl` | 여러 파일에 걸친 구현, 테스트 작성·수정 | M |
| `review` | 설계 검토, 원인 분석, 코드 리뷰, S 결과가 검증을 통과하지 못한 작업 | M |
| `hard` | 고난도 추론, M에서 검증 2회 실패, M 에이전트끼리 결론 충돌 | L |

- 지시문에 자격 증명, 비밀값, `<project>/.env` 내용, 고객·개인 데이터, 회사 비공개 소스가 들어가면 `--secret`을 붙인다. 외부 무료 LLM(opencode)이 빠진다.
- `pick`이 하는 일: 메인과 같은 에이전트를 맨 뒤로 보냄, 5시간 또는 주간 사용률 95% 이상·cooldown인 에이전트를 건너뜀, 주간 초기화 24시간 이내이고 50% 이상 남은 에이전트를 앞당김(cost 3 제외).
- claude-co(회사 계정)와 claude-per(개인 계정)는 다른 에이전트다. 계정별 실행 명령·설정 폴더는 호스트마다 다를 수 있다([`INSTALL.md`](../INSTALL.md)의 `local.json`).
- 메인 외 에이전트가 모두 차단이면 `MAIN_FALLBACK`으로 메인과 같은 에이전트를 쓴다. 전부 차단(종료 코드 4)이면 초기화 시각과 함께 사용자에게 보고하고 멈춘다.
- `pick`은 사용자가 꺼 둔 에이전트를 고르지 않고 후보 줄에 `disabled`로 적는다(`MAIN_FALLBACK`에도 쓰지 않는다. 메인과 같은 에이전트도 꺼져 있으면 빠진다).
- 선택 결과를 사용자 보고에 한 줄로 남긴다: `PICK` 줄의 에이전트:모델, 5h·주간 사용률, 초기화 시각.
- 같은 작업이 같은 성능 등급에서 검증을 2번 통과하지 못하면 한 단계 위 task로 다시 `pick`한다(`lookup`·`edit` → `review` → `hard`).
- 서브가 사용량 초과 오류(`rate_limit_exceeded`, `routing_exhausted`, usage limit 문구)를 내면 `CREW cooldown <agent> --minutes <초기화까지 분, 모르면 60>` 후 다시 `pick`한다.

### 에이전트 켜고 끄기

어떤 에이전트를 서브로 쓸지는 사용자가 고른다.

```bash
CREW agents                      # 에이전트별 설치·herdr 기동 가능·사용/미사용·사용량·차단 사유
CREW agents disable <이름>...    # 끄기
CREW agents enable <이름>...     # 켜기
```

- **사용자가 요청할 때만** 바꾼다. `pick` 결과가 마음에 들지 않거나 에이전트가 막혔다고 메인이 켜고 끄지 않는다(일시적인 한도는 `cooldown`이다). 고르게 할 때는 목록을 보여 주고 답을 받은 뒤 반영한다(Claude Code는 `/herdr-flow:agents`).
- 설정은 설정 폴더의 `agents.json`(`{"disabled": [...]}`)에 저장된다. 플러그인 갱신·`CREW refresh`·`tiers.json` 수정과 무관하게 남고, 파일이 없으면 전부 사용이다. 파일이 깨져 있으면 `pick`은 오류를 내고 데몬은 배정을 기다린다(전부 사용으로 보지 않는다).
- 모두 꺼져 고를 것이 없으면 `pick`은 `ALL_GATED`(종료 코드 4)와 꺼진 이름을 낸다. 사용자에게 알리고 멈춘다. 스스로 켜지 않는다.
- 꺼 둔 에이전트라도 **사용자가 이름으로 지정하면** `CREW launch`로 띄운다(경고만 나온다). 지정이 없으면 띄우지 않는다.
- 이미 떠 있는 서브는 하던 작업을 끝까지 둔다. 꺼 둔 에이전트의 서브에게 새 작업을 주지 않고 `pick`으로 다시 고른다.

## 5. 대체 순서

1. herdr 서브 세션: `pick` 순위대로, 메인과 같은 에이전트는 마지막.
2. herdr를 쓸 수 없음(0절 "그 외"): `handoff run`. `handoff`는 `agents.json`을 읽지 않는다. 먼저 `CREW agents`를 보고, 꺼 둔 에이전트가 있으면 `--only`(`codex`·`agy`·`claude`)로 켜 둔 실행자를 지정한다. 켜 둔 실행자가 없으면 사용자에게 알리고 멈춘다. `handoff config`는 사용자 요청 없이 바꾸지 않는다.
3. 내장 서브에이전트(Claude Code `Agent` 도구, Codex 하위 에이전트, agy swarm·subagent)는 1·2가 모두 불가능할 때만 쓴다.

## 6. 서브 기동·지시·회수

```bash
CREW pick <task> [--secret]                    # PICK <agent>:<model> ...
CREW slot                                      # 빈 서브 패널 ID
CREW launch <agent> <model> --pane <pane>      # READY <name> <pane>
RUN=$(CREW rundir)                             # 지시문·보고서 폴더
# 지시문 작성: $RUN/<task-id>.brief.md
herdr agent prompt <name> "다음 파일의 지시를 그대로 수행해: $RUN/<task-id>.brief.md"
# 대기: references/hosts.md의 대기 방법
herdr agent wait <name> --timeout <ms>
herdr pane wait-output <pane> --regex "(?m)^[^\r\n[:alnum:]]*CREW-DONE <task-id>[ \t\r]*$" --source recent-unwrapped --lines 400 --timeout 3000
# 보고서 읽기: $RUN/<task-id>.report.md
CREW release <name>                            # 검증 끝, 후속 작업 없음
```

- 위 예시는 POSIX 셸 문법이다. PowerShell(Windows)에서는 `$RUN = (CREW rundir)`, 경로는 `"$RUN\<task-id>.brief.md"`로 쓴다.
- 완료는 에이전트 상태(`agent wait`)와 화면 출력(`CREW-DONE`)을 함께 본다. 둘 다 아니면 `herdr agent read <name> --source recent-unwrapped --lines 80`으로 상태를 확인한다. 시간 초과는 전달 실패의 증거가 아니므로 같은 지시를 다시 보내지 않는다.
- agy 서브는 idle이어도 백그라운드 작업이 남아 있을 수 있다. agy 서브의 완료는 `CREW-DONE` 출력과 보고서 파일이 모두 있을 때로 본다.
- 같은 에이전트·모델이 맞고 맥락이 이어지는 다음 작업은 idle 서브에 새 지시문을 보낸다(새 서브를 만들지 않는다).
- `CREW launch`가 `BLOCKED <name> <pane>`(종료 코드 4)를 내거나 서브가 `blocked`(권한·폴더 신뢰 창)이면 `herdr agent read <name> --source visible`로 화면을 읽고 메인이 [`resume.md`](resume.md) 4절 기준으로 직접 판단한다. "승인" 열에 드는 요청은 메인이 `herdr agent send-keys`로 승인하고, "사용자에게 묻기" 열에 드는 요청과 기준으로 판단이 서지 않는 요청만 사용자에게 묻는다. 서브의 질문(`CREW-QUESTION`)은 승인 창이 아니므로 사용자에게 묻는다.
- 사용자가 "승인은 모두 물어봐"처럼 되돌리면 그 말을 따른다(규칙 머리의 사용자 지정 우선).
- `herdr agent prompt` 뒤에도 서브가 idle이고 화면 입력창에 지시 문장이 남아 있으면 `herdr agent send-keys <name> enter`를 1번 보낸다. 같은 지시를 다시 붙여 넣지 않는다.
- 메인 패널에는 입력을 보내지 않는다.

### 처음 한 번 사용자가 할 일

| 대상 | 증상 | 조치 |
|---|---|---|
| 새 폴더의 codex·agy·claude 서브 | 시작 직후 폴더 신뢰 창(`BLOCKED`) | 작업 폴더면 메인이 신뢰를 고른다([`resume.md`](resume.md) 4절). 작업 폴더가 아니면 같은 절 6항을 따른다. 도구·폴더마다 한 번 저장된다. |
| Codex 메인 | 세션 시작 훅이 실행되지 않음(`/hooks`에서 SessionStart가 미승인) | 사용자가 Codex에서 `/hooks`를 열어 herdr-flow 훅을 신뢰한다. |
| Claude 메인 | 스킬의 `references/rules.md` 읽기에서 "Allow this read outside the working directories?" | 사용자가 답을 고른다. "계속 허용"을 고르면 다시 묻지 않는다. |

### 지시문 형식

지시문은 아래 6개 항목을 이 순서로 담는다. S 등급·무료 모델에는 목표 1개, 산출물 1개만 준다.

1. 목표: 한 문장과 산출물 1개
2. 범위: 수정 가능한 경로, 건드리면 안 되는 경로
3. 완료 조건
4. 확인 명령과 기대 출력
5. 제약: 너는 서브 세션이며 다른 에이전트에게 위임하지 않는다. push·배포·파괴적 명령은 지시문에 명시된 경우만 한다.
6. 보고: `$RUN/<task-id>.report.md`에 결과 한 줄 → 근거(파일:줄, 실행 명령, 출력 원문) → 스스로 정한 판단 → 미완료·위험 순서로 쓰고, 화면에 `CREW-DONE <task-id>` 한 줄을 출력한다.

지시문에 `hflow` 명령을 넣을 때는 **서브의 호스트** 기준으로 쓴다. `hflow`가 PATH에 들어가는 것은 플러그인을 설치한 claude뿐이다. codex·agy·opencode 서브에는 [`hosts.md`](hosts.md)의 `python <hflow 폴더>/scripts/hflow.py` 전체 경로를 적는다. 그냥 `hflow`라고 쓰면 서브가 실행 파일을 찾지 못하고 권한 창이나 실패로 멈춘다.

교차 확인 지시문에는 앞선 결론을 쓰지 않는다.

멈춘 서브의 감지·재개(완료·질문·권한 확인창·사용량 한도 인수인계)와 단계형 순차 실행은 [`resume.md`](resume.md)를 따른다.

## 7. 검증

- S 등급과 무료 모델 결과는 검증 전에는 사실로 쓰지 않는다. 메인은 인용된 파일:줄을 열어 대조한다.
- 수치·버전·상태·원인 판단처럼 결론에 영향이 큰 사실은 결론을 알려 주지 않은 다른 서브로 교차 확인한다: `CREW pick <같은 task> --avoid <처음 에이전트>`. 비밀이 없으면 opencode가 먼저 뽑힌다. 결과가 엇갈리면 한 단계 위 task로 올린다.
- 코드 변경은 lint·typecheck·test를 서브가 실행하고 출력 원문을 보고서에 붙인다. 메인은 diff와 출력 원문을 읽고 판단한다. 구현 서브가 S 등급이면 검증 실행은 다른 서브에게 맡긴다.
- 사용자에게 완료를 보고하기 전에 위 검증이 끝났는지 확인한다. 실행하지 못한 검증은 실행하지 못했다고 쓴다.

## 8. 금지

- 외부 무료 LLM(opencode)에 비밀값·비공개 데이터를 보내지 않는다.
- `herdr server stop`, herdr 메인 프로세스 종료, 남이 만든 탭·패널 닫기를 하지 않는다.
- 서브에게 push·배포를 시키는 것은 사용자가 명시적으로 요청한 경우뿐이다.

## 9. 흔한 실수

| 생각 | 규칙 |
|---|---|
| "명령 한 줄이면 끝나니 메인이 직접 하자" | 조회도 서브 일이다. 메인 직접 작업은 1절 목록뿐이다. |
| "내장 Agent 도구가 더 빠르다" | 내장 서브에이전트는 5절 마지막 순위다. |
| "카탈로그가 오래됐지만 급하다" | 종료 코드 3이면 갱신부터 한다. `--allow-stale`은 갱신 담당 서브를 고를 때만 쓴다. |
| "같은 Claude인데 괜찮겠지" | 메인과 같은 에이전트는 마지막 순위다. claude-co와 claude-per는 서로 다른 에이전트다. |
| "서브 하나만 더 만들자" | 스페이스당 서브 4개가 상한이다. `release`하거나 기다린다. |
| "결과가 그럴듯하다" | S 등급·무료 결과는 7절 검증 전에는 사실이 아니다. |
| "서브가 승인 창에서 멈췄으니 일단 사용자에게 넘기자" | 메인이 `references/resume.md` 4절 기준으로 판단해 직접 승인한다. 사용자에게는 "사용자에게 묻기" 열의 요청과 판단이 서지 않는 요청만 묻는다(자동 승인 도구는 없다). |
| "서브 지시문에도 `hflow`라고 쓰면 되겠지" | claude 외 서브는 PATH에 `hflow`가 없다. `python <hflow 폴더>/scripts/hflow.py`로 쓴다. |
| "서브가 멈췄는지 가끔 들여다보자" | 띄우자마자 `hflow watch`를 백그라운드로 건다(`references/resume.md`). |
