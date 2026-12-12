# herdr-flow 설계 결정

설계서 v3.0([`design-v3.0.md`](design-v3.0.md), 사본·내용 변경 없음)과 herdr-crew를 합쳐 `herdr-flow` 플러그인을 만든다. 둘이 다르면 설계서가 우선하고, 아래 "사용자 결정"은 둘보다 우선한다.

## 사용자 결정

1. **이중 모드.** 대화형(기존 herdr-crew 방식: 상주 메인 + idle 서브 재사용)과 데몬(설계서 방식: 비상주 메인 + 1작업 1세션)을 함께 둔다. 모델 선택·슬롯·감시는 두 모드가 공유한다.
2. **컨테이너 격리는 선택 기능.** 기본은 저장소 밖 worktree + L1 훅 + 각 CLI 자체 샌드박스다. 컨테이너(L0)는 켤 때만 쓴다.
3. **이번 범위는 0~4단계.** 골격, herdr-crew 이관, SQLite 큐, 병합 관문, L1 보안 훅. 제어 데몬·컨텍스트 측정·컨테이너 어댑터는 이번에 만들지 않는다.
4. **herdr-crew는 플러그인으로 이전한다.** 옛 링크·훅 해제는 사용자가 따로 지시할 때 한다(`hflow install-hosts --legacy-only --apply`). 원본 폴더는 남긴다.

## 설계안 4절의 충돌별 해소 방향

설계서와 herdr-crew가 부딪히는 9곳을 사용자 결정에 맞춰 정리한다. "이번"은 0~4단계 안에서 하는 일이다.

| # | 항목 | 해소 방향 |
|---|---|---|
| 1 | 메인 세션 수명(비상주 vs 상주) | 이중 모드로 둘 다 지원한다(결정 1). 이번에는 대화형만 동작하고, 데몬 모드는 큐·병합 관문까지 만든 뒤 다음 범위에서 붙인다. |
| 2 | 서브 수명·재사용·병렬 수 | 큐 작업은 1작업 1세션(재사용 없음)이다. 대화형에서만 같은 에이전트·모델·맥락이 이어질 때 idle 서브를 재사용한다. 동시 서브 수는 herdr의 2x2 상한 4를 넘지 않는다. |
| 3 | 감시·검증·병합 주체 | 기계적인 것(diff 범위, 테스트 실행, 병합, 감시)은 코드로 올린다: `hflow watch`(이번), 병합 관문(3~4단계). 메인은 의미 판단·교차 확인·설계 리뷰만 한다. |
| 4 | `S/M/L` 의미 충돌 | 작업 크기 예산은 `size_budget`, 모델 성능 등급은 `perf_tier`로 필드를 나눈다. herdr-crew의 `lookup/edit/impl/review/hard`는 모델 선택용 `task`로 그대로 두고, 큐의 작업 유형(`PLAN/RESEARCH/EDIT/DELETE/VERIFY`)과는 매핑표로 잇는다(`PLAN`·`VERIFY`→`review`, `RESEARCH`→`lookup`, `EDIT`·`DELETE`→`edit`/`impl`, 재시도 2회 실패→`hard`). |
| 5 | 모델 선택·다중 에이전트 | 겹치지 않는다. 설계서가 비워 둔 부분을 herdr-crew의 `pick`·`catalog`·`cooldown`이 채운다. `hflow crew`로 이관했다(1단계). |
| 6 | 한도 축(컨텍스트 vs 구독 사용량) | 서로 다른 축이라 둘 다 둔다. 구독 사용량(95% 차단·쿨다운)은 이관했다. 컨텍스트 60/80/90% 실측은 이번 범위 밖이다(결정 3). |
| 7 | 보안·권한 승인 | `--auto-approve`(정규식으로 키 입력) 방식은 옮기지 않았다. 권한 창은 메인이 판단하고, 자동화는 L1 훅(4단계, fail-closed)과 CLI 허용 규칙으로 한다. 컨테이너가 없어도 기본 경로가 성립해야 하므로(결정 2) L1 훅과 worktree 경계가 기본 방어선이다. |
| 8 | 사람에게 묻는 방식 | 데몬 모드는 비동기 `NEEDS_HUMAN`(결정 문서 작성 후 서브 즉시 종료)을 강제한다. 대화형 모드는 기존대로 `question.md` + `CREW-QUESTION`으로 동기 대기를 허용한다. |
| 9 | 상태 저장·격리·완료 판정 | 모델 카탈로그·계정 설정(`~/.config/herdr-crew/`)과 실행 폴더(`~/.local/state/herdr-crew/`)는 호환을 위해 그대로 둔다. 작업 큐·이벤트·세션은 프로젝트별 SQLite(WAL)로 둔다(2단계). 코드 변경 작업은 worktree + 병합 관문을 거친다(3~4단계). |

## 1단계(herdr-crew 이관)에서 정한 것

- **이름과 호환.** 환경 변수 `HERDR_CREW_ROLE`·`HERDR_CREW_HOME`·`HERDR_CREW_MAIN`, 설정 폴더 `~/.config/herdr-crew/`, 상태 폴더 `~/.local/state/herdr-crew/`는 그대로 쓴다. 옛 세션과 새 세션이 같은 카탈로그·쿨다운·실행 폴더를 공유한다.
- **명령.** `crew.py <명령>`은 `hflow crew <명령>`이다. 하위 명령, 출력, 종료 코드(0/2/3/4/5)는 원본과 같다.
- **모듈.** `models.py`(등급표·사용량·순위·후보 선택·모델 추출)와 `herdr_backend.py`(herdr 실행·슬롯·기동 명령 생성)로 나눴다. 명령 해석은 `crew_cli.py`다.
- **개인 환경 값.** `seed-tiers.json`에서 opencode의 `hosts`(특정 호스트 이름)를 뺐다. 호스트별 값은 `local.json`의 `agents` 항목으로 덮어쓴다. `claude-co`·`claude-per`의 기본 실행 명령·설정 폴더는 `~` 기준 일반값이라 남겼다.
- **감시.** `watch_sub.sh`는 Python `hflow watch`로 바꿨다. 첫 줄 `DONE|QUESTION|LIMIT|PROMPT|GONE`은 같다. `--auto-approve`와 프로젝트 전용 정규식은 옮기지 않았다.
- **훅.** 세션 시작 훅은 플러그인 훅이다. Claude는 `${user_config.python_path}`, Codex는 `HFLOW_PYTHON`(없으면 Windows `py -3`)으로 Python을 찾는다. `python3`을 가정하지 않는다.
- **호스트 설치.** 플러그인으로 설치할 수 없는 agy와 다중 Claude 계정은 `hflow install-hosts`로 등록한다. 기본은 dry-run이고 `--apply`가 있어야 바꾼다. 옛 herdr-crew 링크·훅도 이 명령이 찾아 해제하되 원본 폴더는 지우지 않는다.
- **이중 훅 위험.** 옛 훅과 새 훅이 같은 호스트에 함께 있으면 세션 시작 문구가 두 번 나온다. 옛 것을 해제할 때까지 겹친다.
