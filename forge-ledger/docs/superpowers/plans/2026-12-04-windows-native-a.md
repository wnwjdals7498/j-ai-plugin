# forge-ledger 0.4.0 Windows 네이티브 지원(방식 A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Windows 11 + Git for Windows + Python 3.9~3.13의 Windows용 Claude Code에서 훅 3개·`ledger.py` 전체 명령·대시보드가 Linux와 같은 결과를 내고, Linux 동작은 한 바이트도 바뀌지 않게 한다.

**Architecture:** Python은 POSIX `sh` 래퍼 `P/scripts/py.sh` 하나로 실행한다. 플랫폼 차이는 `L/` 아래 작은 플랫폼 모듈 여덟 개(잠금·위치·입출력·줄바꿈·권한·프로세스)에 모으고, 나머지 코드는 이 모듈만 부른다. Windows 분기는 `os.name == "nt"`(= `oscompat.IS_NT`)일 때만 탄다. 규칙 함수는 호출 시점에 `oscompat.IS_NT`를 읽으므로, 시험은 이 값을 패치해 Linux에서도 Windows 규칙을 시험한다. 실제 Windows API 시험은 GitHub Actions `windows-latest`에서만 돈다.

**Tech Stack:** Python 3.9 표준 라이브러리(`msvcrt`, `ctypes` advapi32, `ntpath`, `subprocess`), POSIX `sh`, unittest, GitHub Actions(Windows), Gitea Actions(Linux docker, 그대로).

**Spec:** `forge-ledger/docs/superpowers/specs/2026-12-04-windows-native-design.md` 전체(D84~D99, 6.1~6.10절, 7·8·10·11절). 설계와 계획을 함께 읽는다. 기준 커밋은 0.3.0 병합본 `fe8b26c`다. 설계서의 `파일:줄`은 `8910890` 기준이라 몇 곳이 밀렸다. 이 계획의 `파일:줄`은 모두 `fe8b26c`에서 다시 확인한 값이다.

## Global Constraints

- Python 3.9~3.13, 표준 라이브러리만(D86). `Path.write_text(newline=)`은 3.10부터라 쓰지 않는다. ruff 줄 길이 120, mypy strict, 커버리지 하한 81%(`pyproject.toml:16`).
- Linux 동작 불변(D86): 명령 출력·종료 코드·저장 파일 바이트·기존 시험 결과가 같다. Windows 분기는 `os.name == "nt"`일 때만 탄다. 분기 없이 두는 것은 POSIX 결과가 같은 값(`getattr(os, "O_BINARY", 0)`, `getattr(os, "O_NONBLOCK", 0)`은 POSIX에서 원래 값, `newline="\n"`)과 D96 줄바꿈 규칙뿐이다. 예외 하나: 홈 경로 탐지가 드라이브 문자 뒤 슬래시 형식도 잡는다(작업 6 Step 4a, PMT D36). Linux에서도 이 형식이 든 글은 차단·검사 실패가 된다. 새로 걸리는 것은 이름이 없거나 단어 문자가 아닌 글자로 시작하는 경우뿐이다. 이름이 있는 경우는 지금도 macOS 대안이 잡는다.
- `msvcrt`·`ctypes.windll` 코드는 `if sys.platform == "win32":` 블록 안에 두고, POSIX 전용 `fcntl` 코드는 같은 검사의 `else:` 쪽에 둔다. mypy는 `os.name` 검사로는 타입을 좁히지 못한다. Linux mypy와 `mypy --platform win32`가 둘 다 통과해야 한다. Windows 블록에는 `# pragma: no cover - Windows 전용(GitHub Actions)`을 붙여 Linux 커버리지 하한을 지킨다.
- `creationflags` 값은 `sys.platform` 블록에 넣지 않고 모듈 상수로 둔다(`_CREATE_NEW_PROCESS_GROUP = 0x00000200`, `_CREATE_BREAKAWAY_FROM_JOB = 0x01000000`, `_CREATE_NO_WINDOW = 0x08000000` 등). typeshed의 `Popen`은 모든 플랫폼에 `creationflags: int`가 있어 두 mypy가 통과하고, 플래그 선택과 재시도 규칙을 Linux에서 시험할 수 있다. 규칙 함수(경로·줄바꿈·후보 순서·플래그 선택)에는 `pragma`를 붙이지 않는다.
- 주입 인자의 기본값은 `None`이고, 호출 시점에 모듈 속성(`subprocess.Popen`, `shutil.which`, `time.sleep`, `oscompat.IS_NT`, `privacy._windacl`, `locations.run_cygpath` 등)을 찾는다. 함수에 `nt` 인자를 두지 않는다. 다른 모듈은 `from ledger import oscompat` 뒤 `oscompat.IS_NT`로 읽는다(`from ledger.oscompat import IS_NT`는 금지, 작업 1의 `P10`). 시험은 `patch("ledger.oscompat.IS_NT", True)` 한 가지 방식이다. `tests/platform_support.nt_rules()`가 이 패치를 돌려주며, 이 계획의 시험 코드에서 `with nt_rules():`가 그것이다. 이유: 정의할 때 묶이는 기본값은 동결 기준값 시험의 `patch("subprocess.Popen")`(`tests/test_baseline.py:212-219`)을 비켜 간다.
- `nt_rules()` 안에서 프로세스를 띄우는 시험은 반드시 가짜 `popen`을 주입한다(또는 `subprocess.Popen`을 패치한다). Linux에서 Windows `creationflags`로 진짜 프로세스를 띄우면 `ValueError`가 나거나 의도하지 않은 프로세스가 남는다.
- 플랫폼 모듈은 `L/oscompat.py`, `L/newlines.py`, `L/filelock.py`, `L/locations.py`, `L/stdio.py`, `L/proc.py`, `L/privacy.py`, `L/_windacl.py` 여덟 개다. 작업 1의 점검 시험이 이 밖의 금지 API를 막는다.
- 래퍼 실행 형식: 훅은 `sh "${CLAUDE_PLUGIN_ROOT}"/scripts/py.sh "${CLAUDE_PLUGIN_ROOT}"/hooks/<이름>.py`, 문서는 `sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" <명령>`. 후보 순서 `FORGE_LEDGER_PYTHON` → `python3` → `py -3` → `python`, 최소 3.9(D88).
- Windows 기본 위치: 프로필 `%APPDATA%\forge-ledger\profiles.yml`, 상태 `%LOCALAPPDATA%\forge-ledger\`, 매니페스트 그 아래 `migrations\`. `FORGE_LEDGER_PROFILES_FILE`·`FORGE_LEDGER_STATE_DIR`·`XDG_CONFIG_HOME`·`XDG_STATE_HOME`이 우선. Windows에서 `HOME`은 쓰지 않고 `~`는 `USERPROFILE`(D90).
- 잠금 실패를 "잠금 없이 계속"으로 넘기지 않는다(D89). 권한 적용 실패는 쓰기를 막지 않고 `profile show`가 경고한다(D93).
- 동결 파일 불변: `tests/test_baseline.py`, `tests/baseline_clock.py`, `tests/baseline/`, `tests/fixtures/plane_real/`, `tests/test_unmatched_baseline.py`.
- 공개 저장소다. 예시 경로는 `C:/Users/<사용자>`. 회사 이름·내부 주소·IP·토큰·사용자 이름을 코드·문서·시험·커밋 메시지에 쓰지 않는다. 커밋 전 `python3 ci/scan_exposure.py --staged`(커밋 훅).
- 구현 서브는 push하지 않는다. GitHub Actions 결과는 작업 15의 "사용자 push 요청 대기" 지점에서만 본다. 그 결과 전에는 0.4.0을 완료로 보고하지 않는다(D87·D95).
- 총 16개 작업. 1~14는 herdr 서브 세션이 하나씩, 각 커밋 검토 뒤 다음으로. 15는 메인(사용자 push 요청), 16은 사용자 PC 점검이다. 순서는 1~13 → 15 Step 1(1차, 권장) → 14 → 15 Step 2 → 16이다(작업 13 뒤에 15 Step 1을 끼운다). 각 작업에 공통 확인 G를 적용한다.

## Review Focus

1. 사용자 폴더 이름에 공백이나 한글이 든 경로(`C:/Users/<한글 이름>/…`, `C:/Program Files/…`)에서 래퍼의 인자 전달·`cygpath`·`git` 루트 판정이 깨지지 않는다. 작업 7(`test_wrapper_keeps_arguments_with_spaces`), 작업 8(`test_git_root_with_korean_folder`, Windows 전용).
2. Git Bash가 `HOME=/c/Users/<사용자>`를 넘기는 세션과 `HOME`이 없는 일반 터미널에서 같은 프로필 파일·상태 폴더를 본다. 작업 5(`test_nt_ignores_msys_home`).
3. 잠금을 쥔 프로세스가 강제 종료되면 다음 프로세스가 끝없이 기다리지 않고 들어간다. 작업 2(`test_lock_released_when_holder_killed`, 공통).
4. 끝 줄에 줄바꿈이 없거나 CRLF·LF가 섞인 저장소 파일에 덧붙여도 새 혼합이 생기지 않는다. 작업 4(`test_append_follows_first_newline_of_mixed_file`).
5. Windows에서 재시도를 다 써서 바꿔치기가 실패하고 임시 파일 정리도 `PermissionError`를 내는 경우, 사용자가 받는 오류는 원래의 바꿔치기 실패이고 정리 오류에 가려지지 않는다. 작업 10(`test_cleanup_failure_does_not_mask_replace_error`). 0.3.0 이하에서 넓은 ACL로 만든 `hub.db`가 그대로 남지 않는 것은 작업 11(`test_existing_db_narrowed_on_open`)이 본다.

---

## 파일 구조와 검증 방법

기준 폴더는 `forge-ledger/`다. `P/` = `plugins/forge-ledger/`, `L/` = `P/ledger/`. 저장소 최상위 파일은 `../`로 적는다.

| 파일 | 책임 | 작업 |
|---|---|---|
| `tests/test_platform_guard.py`, `tests/platform_support.py` | 금지 API 점검, `posix_only`·`windows_only` 장식자, `nt_rules()`, `child_env()`, `home_env()`, `make_executable()` | 1 생성 → 2~13 목록 축소(7: `make_executable` 추가) → 14 빈 목록 단언 |
| `L/oscompat.py` | `IS_NT`, `BINARY_FLAG`, `NONBLOCK_FLAG`, `text_encoding()`, `write_text_lf()`, `ledger_command()`, `replace_file()`, `discard_temp()` | 2 생성 → 3 → 7 → 10 수정 |
| `L/filelock.py`, `tests/test_filelock.py` | 대기·비대기 잠금 | 2 생성 → 3 → 11 수정 |
| `L/newlines.py`, `tests/test_newlines.py` | D96 줄바꿈 판정·정규화·덧붙이기 | 4 생성 |
| `L/locations.py`, `tests/test_locations.py` | D90 위치표, 절대 경로, D98 경로 변환, 경로 비교 키 | 5 생성 → 6 수정 |
| `L/stdio.py`, `tests/test_stdio.py` | 진입점 입출력 설정, 래퍼 환경 정리 | 8 생성 |
| `L/proc.py`, `tests/test_proc.py` | 분리 실행, `sh` 찾기 | 9 생성 |
| `L/privacy.py`, `L/_windacl.py`, `tests/test_privacy.py` | 본인 전용 폴더·파일, DACL | 11 생성 |
| `P/scripts/py.sh`, `tests/test_wrapper.py` | Python 실행 래퍼 | 7 생성 |
| `tests/test_platform_bytes.py` | 새로 쓴 파일 바이트를 Linux 기준값과 비교 | 3 생성 → 4 수정 |
| `L/worklog.py`, `L/hubstore.py`, `L/hubsync.py`, `L/ratelimit.py` | 잠금·`O_BINARY`·권한·바꿔치기 | 2 → 3 → 10 → 11 |
| `L/profiles.py`, `L/settings.py`, `L/migrate.py` | 위치·`~`·`O_NONBLOCK` | 3(`O_NONBLOCK`) → 5 → 6 |
| `L/cli.py`, `L/hubcli.py` | 경로 인자, `verify --run`, `profile show` 경고 | 6 → 9 → 11 |
| `L/history.py`, `L/facts.py`, `L/config.py`, `L/records.py`, `L/migrate_apply.py` | 줄바꿈 | 3 → 4 |
| `L/flows.py` | `git` 출력 인코딩 | 8 |
| `L/dashboard.py` | 대기·포트 재사용 | 9 |
| `P/hooks/*.py`, `P/scripts/ledger.py` | 진입점 설정, 자기 점검, 안내문 | 7 → 8 → 9 → 12 |
| `P/hooks/hooks.json`, `P/commands/*.md`, `P/skills/*/SKILL.md`, `P/docs/*.md` | 래퍼 형식, `onFailure` | 7 |
| `tests/test_layout.py`, `tests/test_skill.py`, `tests/test_stop_hook.py`, `ci/install_smoke.py`, `tests/test_install_smoke.py` | 래퍼 단언·smoke, Windows 필수 환경 변수 목록 `WINDOWS_ENV_KEYS` | 1(`install_smoke` 상수) → 7 → 8(smoke 환경) |
| 시험 파일들(부록 A의 T행) | POSIX 가정 정리 | 2(잠금), 13(나머지) |
| `ci/windows_tests.py`, `../.github/workflows/forge-ledger-windows.yml`, `../.gitattributes`, `ci/run-checks.sh`, `tests/test_ci_workflow.py` | Windows CI, LF 고정, lint 확장 | 13 |
| `P/docs/windows.md`, `../README.md`, `P/.claude-plugin/plugin.json`, `../.claude-plugin/marketplace.json`, `tests/test_skill.py` | 안내·0.4.0 | 14 |

**공통 확인 G.** 대상 시험은 `ut`로 실패를 먼저 보고, 구현 뒤 같은 명령으로 `OK`를 얻는다. 이어 전체 시험·동결 비교를 하고, 지정 파일만 커밋한 뒤 그 HEAD에서 lint를 돌린다.

```bash
cd forge-ledger
ut() { PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest -v "$@"; }
PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest discover -s tests -t .   # 마지막 줄 OK (skipped 수는 늘 수 있다)
git diff --quiet e98a655 -- tests/test_baseline.py tests/baseline_clock.py tests/baseline
git diff --quiet e9eb72b -- tests/fixtures/plane_real/
git diff --quiet 3ce6a3e -- tests/test_unmatched_baseline.py
# 세 diff 모두 종료 0. 커밋 뒤:
bash scripts/ci-local.sh lint                                              # 종료 0
# 작업 2부터 13까지(작업 13에서 lint에 들어가기 전): Windows 기준 타입 검사. 작업 트리를 읽기 전용으로 붙인다
mypy_win32() { docker run --rm -v "$PWD:/src:ro" -w /src -e MYPY_CACHE_DIR=/tmp/mc "forge-ledger-ci:$(cat ci/image/TAG)" \
  bash -c 'uv venv -q /tmp/v --python 3.9 && uv pip install -q --python /tmp/v/bin/python --require-hashes -r ci/requirements-py39.txt && /tmp/v/bin/mypy --platform win32'; }
mypy_win32                                                                 # Success: no issues found
```

Linux에서 Windows 실 API 시험은 `skipped`로 보인다. 각 보고에 커밋 해시·명령·종료 코드·시험 수(실행/건너뜀)를 남긴다. 각 작업의 "(b) Windows 전용" 시험은 `@windows_only`(= `unittest.skipUnless(os.name == "nt", …)`)이고 **작업 15에서 GitHub Actions로만 확인된다.** 그 전까지 이 시험의 통과는 주장하지 않는다.

## 확인한 외부 사실

- [검증] Gitea 구성 문서 [Configuration Cheat Sheet (1.26) · `[actions]` `WORKFLOW_DIRS`](https://docs.gitea.com/1.26/administration/config-cheat-sheet/): 기본값 `.gitea/workflows,.github/workflows`, "the first one to exist in a repo is used". 이 저장소에는 `../.gitea/workflows/pr-check.yml`이 있으므로 기본 설정의 Gitea는 `.github/workflows/`를 읽지 않는다. 열람 2026-12-04.
- [추론] 서버 관리자가 `WORKFLOW_DIRS`를 바꿨거나 1.26보다 오래된 Gitea의 동작은 확인하지 않았다(Gitea 1.19 출시 글은 두 폴더를 모두 지원한다고만 적는다). 그래서 Windows 작업에 `if: github.server_url == 'https://github.com'`를 두 번째 방어로 둔다. Gitea는 `github.server_url`에 자기 주소를 넣으므로 Gitea에서 이 작업이 돌더라도 건너뛴다 [추론]. 시험(작업 13)이 이 조건의 존재를 단언한다.
- [검증] 설계서 3절 F1~F12(Claude Code 공식 문서, 2026-12-04 열람)를 그대로 따른다. 다시 열지 않았다.

## 완료 조건 대응

| 설계 | 작업 |
|---|---|
| D84 범위(훅 3개·전체 명령·대시보드·4단계 바탕) | 2~12 |
| D86 Linux 불변·동결 불변 | 모든 작업의 G, 3·4의 바이트 시험 |
| D87 0.4.0, Actions 통과 | 14, 15 |
| D88 래퍼 / D98 MSYS 변환 | 7 / 6·7·8 |
| D89 잠금 | 2 |
| D90 위치 | 5 |
| D91 인코딩·LF / D92 `.gitattributes` | 3·8 / 13 |
| D93 DACL(+ `-wal`·`-shm`, 메인 판단) | 11 |
| D94 `onFailure` / D97 자기 점검 | 7 / 12 |
| D95 Windows CI·사용자 PC | 13·15 / 16 |
| D96 CRLF 유지 | 4 |
| D99 분리 실행 | 9 |
| 6.6 바꿔치기 재시도·DB 재생성 오류 | 10 |
| 6.7 대시보드 | 9 |
| 6.10 추가 장애물·시험 격리 | 3·7·13 |
| 8절 안내 | 14 |

---

### Task 1: 금지 API 점검 시험으로 POSIX 가정이 늘지 않게 막는다

**Files:**
- Create: `tests/test_platform_guard.py`, `tests/platform_support.py`
- Modify: `ci/install_smoke.py`(상수 `WINDOWS_ENV_KEYS`만 추가. `_run`은 작업 8이 바꾼다)
- Test: `tests/test_platform_guard.py`, `tests/test_install_smoke.py`

**Interfaces:**
- Consumes: 없음
- Produces: `tests/platform_support.py`의 `posix_only: Callable[[T], T]` = `unittest.skipIf(os.name == "nt", "POSIX 전용")`, `windows_only` = `unittest.skipUnless(os.name == "nt", "Windows 전용(GitHub Actions에서 확인)")`, `IS_NT: bool`, `nt_rules() -> ContextManager[Any]` = `patch("ledger.oscompat.IS_NT", True)`(작업 2에서 `oscompat`이 생긴 뒤부터 쓴다), `ci/install_smoke.WINDOWS_ENV_KEYS: tuple[str, ...] = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATHEXT", "COMSPEC")`(Windows 하위 프로세스 필수 환경 변수 목록. 이 목록은 여기 한 곳에만 둔다), `child_env(extra: Mapping[str, str]) -> dict[str, str]`(`PATH`와, 있으면 `WINDOWS_ENV_KEYS`의 변수를 옮긴다. Linux에서는 `PATH`만 남아 지금과 같다. `platform_support`는 `tests/test_install_smoke.py:12-16`처럼 `ci/`를 `sys.path`에 넣고 `install_smoke`에서 이 상수를 가져온다. `ci/`는 `tests/`를 가져오지 않는다), `home_env(tmp: Path) -> dict[str, str]`(`HOME`·`USERPROFILE` = `tmp`, `APPDATA` = `tmp/AppData/Roaming`, `LOCALAPPDATA` = `tmp/AppData/Local`; 작업 13이 쓴다). `test_platform_guard.KNOWN: dict[tuple[str, str], int]`((상대 경로, 규칙 ID) → 개수). 뒤 작업은 고친 만큼 `KNOWN`에서 줄인다.

- [ ] **Step 1: 점검기와 시험을 쓴다.** `ast`로 아래 대상을 읽는다. 동결 파일(Global Constraints)과 `tests/baseline/`은 제외한다. 플랫폼 모듈 여덟 개(Global Constraints)는 `P1`~`P9`에서 제외한다.

| 규칙 | 범위 | 잡는 것 |
|---|---|---|
| `P1` | `P/**/*.py`, `ci/*.py` | `import fcntl`·`msvcrt`·`pwd`·`grp`·`termios`·`resource` |
| `P2` | 같음 | 속성 `os.O_NONBLOCK`·`os.mkfifo`·`os.getuid`·`os.geteuid`·`os.getgid`·`os.setsid`·`os.killpg`·`os.fork`·`time.tzset` |
| `P3` | 같음 | 호출 키워드 `start_new_session`·`preexec_fn`, 리스트 리터럴 `["sh", "-c", …]` |
| `P4` | 같음 | `os.open(...)` 호출의 플래그 식에 `BINARY_FLAG` 이름이 없음 |
| `P5` | 같음 | `.write_text(` 호출, 쓰기 모드(`w`·`a`·`x`, `b` 없음) `open`/`.open`/`os.fdopen` 호출에 `newline=` 없음 |
| `P6` | 같음 | `subprocess.run`/`Popen`의 `text=True`에 `encoding=` 없음 |
| `P7` | 같음 | 값이 384·448인 정수 상수(`0o600`·`0o700`, `ast`는 표기를 구분하지 않으므로 값으로 비교), `tempfile.mkstemp`, `os.chmod` |
| `P8` | 같음 | `os.replace` |
| `P9` | `P/**/*.py`(주석 제외), `P/**/*.md`, `P/hooks/hooks.json` | 문자열 `python3 ` 또는 `python3 "`. Linux용 안내문 문자열은 작업 7에서 `oscompat.ledger_command`(플랫폼 모듈)로 옮긴다 |
| `P10` | `P/**/*.py`, `ci/*.py`(플랫폼 모듈 포함) | `ImportFrom`의 모듈이 `ledger.oscompat`이거나 상대 가져오기 `.oscompat`(`level=1`)이고 이름에 `IS_NT`가 있음(`from ledger.oscompat import IS_NT`, `from .oscompat import IS_NT`. 호출 시점 해석 규칙, Global Constraints) |
| `T1` | `tests/**/*.py`(이 파일과 `tests/platform_support.py` 제외. `platform_support`는 시험 쪽 플랫폼 도우미 자리라 플랫폼 모듈 여덟 개처럼 뺀다) | `fcntl`, `os.mkfifo`, `os.geteuid`, `time.tzset`, `select.select`, `os.chmod`/`.chmod(`, `stat.S_IMODE`, `st_mode & 0o777` 가 `posix_only`·`windows_only`·`skipIf(os.name == "nt"…)` 장식자가 붙은 함수·클래스 밖에 있음. 모듈 수준 도우미(예: `tests/test_hubstore.py:49-50`의 `_mode()`)는 도우미 자체에 `posix_only`를 붙인다(부르면 `SkipTest`) |

```python
def test_no_new_platform_assumptions(self) -> None:
    self.assertEqual(scan(ROOT), KNOWN)   # dict 비교: 새 위반도, 고쳤는데 남은 항목도 실패

def test_scanner_detects_each_rule(self) -> None:
    # 규칙마다 위반 한 줄과 허용 한 줄을 임시 파일로 만들어 개수를 본다
    self.assertEqual(scan_source("import fcntl\n", "P"), {"P1": 1})
    self.assertEqual(scan_source("os.open(p, os.O_RDWR | BINARY_FLAG, 0)\n", "P"), {})
    self.assertEqual(scan_source("open(p, 'a', encoding='utf-8')\n", "P"), {"P5": 1})
    self.assertEqual(scan_source("open(p, 'ab')\n", "P"), {})
    self.assertEqual(scan_source("@posix_only\ndef test_x():\n    os.mkfifo(p)\n", "T"), {})
    self.assertEqual(scan_source("from .oscompat import IS_NT\n", "P"), {"P10": 1})
```

- [ ] **Step 2: `ut tests.test_platform_guard`로 실패를 확인한다.** `KNOWN`이 비어 있어 `test_no_new_platform_assumptions`가 실제 위반 dict와 다르다고 실패한다.

- [ ] **Step 2a: 기존 코드에 `mypy --platform win32`를 한 번 돌려 오류 수를 기록한다.** G의 `mypy_win32`를 쓴다(이 VM에는 mypy가 없어 CI 이미지 안에서 돈다). 계획을 쓸 때 `fe8b26c`에서 돌린 결과(2026-12-04)는 Linux mypy `Success: no issues found in 46 source files`, win32는 `Found 12 errors in 4 files`이었다. 모두 `fcntl`의 `attr-defined` 오류다: `L/worklog.py:110`(2), `:120`(3), `L/ratelimit.py:77,78`, `L/hubstore.py:129`(2), `L/hubsync.py:808`(3). 작업 2가 전부 고친다(`fcntl` 코드를 `sys.platform` 검사의 `else:` 쪽으로 옮긴다). 같은 12개가 아니면 보고에 출력을 붙인다.

- [ ] **Step 3: `KNOWN`을 채운다.** `scan(ROOT)` 결과를 부록 A와 대조한다. 부록 A에서 "가드" 열이 규칙 ID인 행의 (파일, 규칙) 개수와 정확히 같아야 한다. 다르면 부록에 없는 것이 새로 발견된 것이므로 부록 A에 행을 더해 보고하고 `KNOWN`에 넣는다(목록은 이 작업에서만 늘 수 있다). `KNOWN` 위에 "작업 N에서 줄인다" 주석을 규칙별로 단다.

- [ ] **Step 4: `ut tests.test_platform_guard`를 다시 돌려 `OK`를 확인한다.** 이어 G.

- [ ] **Step 5: 커밋한다.**

```bash
git add -- tests/test_platform_guard.py tests/platform_support.py ci/install_smoke.py
git commit -m "test(platform): POSIX 전용 API 사용 점검 추가"
bash scripts/ci-local.sh lint
```

### Task 2: 파일 잠금을 한 곳으로 모으고 Windows `msvcrt` 잠금을 더한다 (D89)

**Files:**
- Create: `L/oscompat.py`(`IS_NT`, `BINARY_FLAG`만), `L/filelock.py`, `tests/test_filelock.py`
- Modify: `L/worklog.py:5,107-125`, `L/hubstore.py:122-131`, `L/hubsync.py:799-814`, `L/ratelimit.py:73-78,125-128,180-182`, `tests/test_logcli.py:3,109-127`, `tests/test_profile_cli.py:191,283,306,350,404`, `tests/test_platform_guard.py`(`KNOWN`)
- Test: `tests/test_filelock.py`, `tests/test_worklog.py`, `tests/test_logcli.py`, `tests/test_hubstore.py`, `tests/test_hubsync.py`, `tests/test_ratelimit.py`, `tests/test_profile_cli.py`

**Interfaces:**
- Consumes: 없음
- Produces: `oscompat.IS_NT: bool`(= `os.name == "nt"`), `oscompat.BINARY_FLAG: int`(= `getattr(os, "O_BINARY", 0)`). `filelock.locked(path: Path, *, blocking: bool) -> ContextManager[bool]` — 잠금 파일을 `O_CREAT|O_RDWR|O_BINARY`, 모드 `0o600`으로 연다. `blocking=True`면 들어갈 때까지 기다리고 항상 `True`, `False`면 이미 잠겨 있을 때 `False`를 낸다. 나갈 때 Windows는 `LK_UNLCK` 뒤 닫고 POSIX는 닫는다. 그 밖의 `OSError`는 그대로 올린다(잠금 없이 계속하지 않는다). `filelock.POLL_SECONDS = 0.05`(Windows 대기 반복 간격). 부르는 쪽은 `from ledger import filelock` 뒤 `filelock.locked(...)`로 부른다(`from ledger.filelock import locked` 금지). 그래야 `patch("ledger.filelock.locked")`가 걸린다.

- [ ] **Step 1: 공통 시험(a)을 쓴다.** 별도 프로세스는 `multiprocessing`(spawn 방식 명시)으로 띄운다.

```python
def test_nonblocking_reports_busy_while_other_process_holds(self): ...
    self.assertFalse(acquired_in_child)        # 부모가 쥔 동안 자식 blocking=False
def test_blocking_waits_until_release(self): ...
    self.assertGreaterEqual(child_entered_at, parent_released_at)
def test_lock_released_when_holder_killed(self): ...   # Review Focus 3
    holder.kill(); holder.join()
    with locked(path, blocking=False) as ok: self.assertTrue(ok)
def test_concurrent_appends_keep_every_line(self):    # 4프로세스 × 50회 LocalLog.append
    self.assertEqual(len(lines), 200)
def test_concurrent_sync_only_one_runs(self):          # 두 자식이 multiprocessing.Barrier로 맞춘 뒤 sync_lock 진입,
    self.assertEqual(sorted(results), [False, True])    # 잡은 쪽은 잠금 안에서 0.5초 쥔다
```

(b) Windows 전용: `test_msvcrt_lock_blocks_byte_zero_beyond_eof`(빈 잠금 파일에서 배타가 성립, W6), `test_windows_blocking_does_not_time_out_after_10s`(부모가 12초 쥐고 자식이 기다려 들어감). GitHub Actions에서만 확인된다.

- [ ] **Step 2: `ut tests.test_filelock`로 실패(가져오기 실패)를 확인한다.**

- [ ] **Step 3: `L/filelock.py`를 만들고 네 곳을 옮긴다.**
  - 분기는 `if sys.platform == "win32": … else: …`다. POSIX는 `else:` 쪽에서 `import fcntl`, `flock(fd, LOCK_EX[|LOCK_NB])`, `BlockingIOError`면 `False`. 호출 순서가 지금과 같다.
  - Windows는 `msvcrt.locking(fd, LK_NBLCK, 1)`을 `POLL_SECONDS`마다 되풀이한다(`LK_LOCK`은 쓰지 않는다). `msvcrt.locking`은 현재 파일 위치부터 잠그므로, 잠그기 전과 `LK_UNLCK` 전에 `os.lseek(fd, 0, os.SEEK_SET)`을 부른다. 비대기는 첫 실패(`OSError`, errno `EACCES`/`EDEADLK`)에서 `False`.
  - `worklog._lock` → `locked(..., blocking=True)`, `worklog.sync_lock` → `False`면 `SyncBusy`. `hubstore._exclusive_lock` → `blocking=True`. `hubsync.sync_lock` → `blocking=False`의 값을 그대로 `yield`. `ratelimit`은 생성자의 `import fcntl`을 빼고 `_try_take`에서 `locked(self._lock_path, blocking=True)`. `make_shared_limiter`의 `except (ImportError, OSError)`를 `except OSError`로 줄인다(Windows도 공유 제한기, 설계 6.2).
  - `worklog.py:5`의 맨 위 `import fcntl`을 지운다.
  - 시험: `test_logcli.py`는 `fcntl` 직접 사용 대신 `with locked(lock_path, blocking=True):` 안에서 `add`·`sync`를 부른다. 모드 단언(123·127행)은 `posix_only` 하위 시험으로 나눈다. `test_profile_cli.py`의 `patch("fcntl.flock")` 다섯 곳은 `patch("ledger.filelock.locked")`로 바꾸고 `assert_not_called()`는 그대로 둔다. 이 패치가 실제로 걸리는지 보는 양성 시험 `test_lock_patch_is_effective`(Linear가 아닌 정상 `log add`에서 같은 패치가 한 번 이상 호출됨)를 같은 파일에 더한다.
  - `KNOWN`에서 `P1`(fcntl 네 파일)과 `T1`(`test_logcli.py`의 fcntl과 123·127행 모드 단언)을 뺀다. 잠금 파일 열기 다섯 곳(`L/worklog.py:108,117`, `L/hubstore.py:127`, `L/hubsync.py:805`, `L/ratelimit.py:127`, 모두 `os.open(..., 0o600)`)이 플랫폼 모듈 `filelock`으로 옮겨가므로, 그 파일들의 `P4`(각 한 곳씩, 합계 5)와 `P7`(`0o600` 각 한 곳씩, 합계 5)도 같은 수만큼 줄인다. `KNOWN`은 정확한 dict 비교라 하나라도 남거나 덜 줄이면 G가 실패한다.

- [ ] **Step 4: Step 1의 시험과 Files의 Test 목록을 `ut`로 돌려 `OK`를 확인한다.** 이어 G. `mypy_win32`가 `Success`(12 → 0)여야 한다.

- [ ] **Step 5: 커밋한다.**

```bash
git add -- plugins/forge-ledger/ledger/oscompat.py plugins/forge-ledger/ledger/filelock.py plugins/forge-ledger/ledger/worklog.py \
    plugins/forge-ledger/ledger/hubstore.py plugins/forge-ledger/ledger/hubsync.py \
    plugins/forge-ledger/ledger/ratelimit.py tests/test_filelock.py tests/test_logcli.py \
    tests/test_profile_cli.py tests/test_platform_guard.py
git commit -m "feat(lock): 플랫폼 잠금을 한 곳으로 모으고 Windows 잠금 추가"
bash scripts/ci-local.sh lint
```

### Task 3: 새로 쓰는 파일의 바이트를 플랫폼과 무관하게 만든다 (D91 쓰기, 6.10 `O_NONBLOCK`)

**Files:**
- Create: `tests/test_platform_bytes.py`
- Modify: `L/oscompat.py`, `L/worklog.py:130,179-181`, `L/hubstore.py:141,476-478`, `L/hubsync.py:844-845`, `L/ratelimit.py:87,114`, `L/profiles.py:61`, `L/settings.py:190`, `L/records.py:57`, `L/migrate_apply.py:115`, `P/hooks/session_start.py:202-211`, `tests/test_platform_guard.py`
- Test: `tests/test_platform_bytes.py`, `tests/test_hooks.py`, `tests/test_worklog.py`, `tests/test_hubstore.py`, `tests/test_profiles.py`, `tests/test_repo_settings.py`

**Interfaces:**
- Consumes: `filelock.locked`, `oscompat.IS_NT`, `oscompat.BINARY_FLAG`(작업 2)
- Produces: `oscompat.NONBLOCK_FLAG: int`(= `getattr(os, "O_NONBLOCK", 0)`), `oscompat.write_text_lf(path: Path, text: str) -> None`(UTF-8 바이트로 그대로 쓴다), `oscompat.text_encoding() -> Optional[str]`(nt면 `"utf-8"`, 아니면 `None`; 작업 8이 쓴다).

- [ ] **Step 1: 바이트 시험(a)을 쓴다.** 기대 바이트는 시험 안의 상수다(Linux에서 지금 코드가 쓰는 바이트를 먼저 확인해 넣는다). 기존 기준값 시험과 별도 파일이다.

```python
def test_new_history_and_config_bytes(self):      # RepoLedgerStore.ensure_history, save_config
    self.assertEqual(history_bytes, EXPECTED_HISTORY); self.assertNotIn(b"\r", config_bytes)
def test_worklog_and_sent_bytes(self):             # append 두 번, mark_sent
    self.assertEqual(jsonl_bytes.count(b"\n"), 2); self.assertNotIn(b"\r", sent_bytes)
def test_state_files_bytes(self):                  # save_registry, mark_worklog_full, SharedRateLimiter._write, AppliedState.save
    for data in states: self.assertNotIn(b"\r", data)
def test_env_file_lines_are_lf(self):              # session_start._append_exports
    self.assertEqual(env_file.read_bytes(), b"export A=1\nexport B='x y'\n")
```

(b) Windows 전용: 같은 네 시험이 Windows에서도 같은 상수와 비교된다(장식자 없이 공통으로 두면 자동으로 Windows CI에서 돈다). 추가로 `test_binary_flag_prevents_crlf_on_fd`(W7: `BINARY_FLAG` 없이 연 fd는 `\r\n`, 있으면 `\n`)와 `test_env_file_sourced_by_bash_has_no_cr`(SessionStart가 쓴 환경 파일을 Git Bash `sh`로 `source`한 값 끝에 `\r`이 없음)를 `@windows_only`로 둔다. GitHub Actions에서만 확인된다.

- [ ] **Step 2: `ut tests.test_platform_bytes`로 실패(가져오기 실패 또는 `oscompat` 없음)를 확인한다.**

- [ ] **Step 3: 플래그와 쓰기를 바꾼다.** 남은 모든 `os.open`에 `| BINARY_FLAG`(잠금 파일 열기 다섯 곳은 작업 2에서 이미 `filelock`으로 옮겼다). `os.O_NONBLOCK` 두 곳은 `NONBLOCK_FLAG`. `os.fdopen(fd, "w", encoding="utf-8")`에 `newline="\n"`. `records.py:57`·`migrate_apply.py:115`의 `write_text`는 `write_text_lf`. `session_start._append_exports`는 `env_file.open("a", encoding="utf-8", newline="\n")`. `history.py`·`config.py`·`facts.py`는 작업 4에서 바꾼다. `KNOWN`에서 해당 `P2`·`P4`·`P5`를 뺀다.

- [ ] **Step 4: Files의 Test 목록을 `ut`로 돌려 `OK`.** 이어 G.

- [ ] **Step 5: 커밋한다.** 메시지 `fix(io): 새로 쓰는 파일을 줄바꿈 번역 없이 이진 모드로 쓰기`.

### Task 4: 작업 저장소 파일의 기존 줄바꿈을 따른다 (D96)

**Files:**
- Create: `L/newlines.py`, `tests/test_newlines.py`
- Modify: `L/history.py:50-63`, `L/facts.py:110-141`, `L/config.py:247-250`, `L/migrate_apply.py:134,186-202`, `tests/test_platform_bytes.py`, `tests/test_platform_guard.py`
- Test: `tests/test_newlines.py`, `tests/test_history.py`, `tests/test_facts.py`, `tests/test_config.py`, `tests/test_migrate_apply_git.py`, `tests/test_migrate_apply_plane.py`, `tests/test_platform_bytes.py`

**Interfaces:**
- Consumes: `oscompat.write_text_lf`
- Produces: `newlines.detect(data: bytes) -> bytes`(처음 나오는 줄 끝이 `\r\n`이면 `b"\r\n"`, 아니면 `b"\n"`; 줄 끝이 없으면 `b"\n"`), `newlines.normalize(data: bytes) -> bytes`(`\r\n`→`\n`), `newlines.encode(text: str, newline: bytes) -> bytes`(LF 텍스트를 그 줄바꿈으로), `newlines.append_text(path: Path, text: str) -> None`(기존 파일의 `detect`를 따라 덧붙이고 없으면 LF로 새로 쓴다), `newlines.write_like_existing(path: Path, text: str) -> None`(기존 파일이 있으면 그 줄바꿈으로, 없으면 LF).

- [ ] **Step 1: 시험을 쓴다.** 모두 (a) 공통이다(분기 없음, D86).

```python
def test_detect(self):
    self.assertEqual(detect(b"a\r\nb\n"), b"\r\n"); self.assertEqual(detect(b"a"), b"\n")
def test_append_follows_first_newline_of_mixed_file(self):   # Review Focus 4
    path.write_bytes(b"# h\r\nx\ny"); append_text(path, "z\n")
    self.assertEqual(path.read_bytes(), b"# h\r\nx\ny\r\nz\r\n")
def test_crlf_history_append_stays_crlf(self): ...            # history.append_entry
def test_crlf_facts_upsert_keeps_crlf(self): ...              # 새 행·수정 행 모두 \r\n
def test_crlf_ledger_yml_save_keeps_crlf(self): ...           # config.save_config
def test_migrate_apply_treats_crlf_copy_as_same(self):
    self.assertEqual(outcome.action, "same")                  # 내용이 줄바꿈만 다른 기존 파일
def test_migrate_recorded_sha_ignores_newlines(self):
    self.assertEqual(_sha(b"a\r\nb\r\n"), _sha(b"a\nb\n"))
def test_lf_files_unchanged(self): ...                         # LF 파일은 지금과 바이트 같음
```

- [ ] **Step 2: Step 1을 `ut tests.test_newlines`로 돌려 실패를 확인한다.**

- [ ] **Step 3: 구현한다.** `history.append_entry`는 새 파일이면 `write_text_lf`, 있으면 `append_text`(끝 줄바꿈 보충도 그 줄바꿈으로). `facts.upsert_fact`는 읽은 바이트의 `detect` 결과로 새 행과 보충 줄바꿈을 만든다(기존 행 끝 보존 로직은 그대로). `save_config`는 `write_like_existing`. `migrate_apply._sha(data)`는 `normalize(data)`의 sha를 낸다(LF 파일의 기록 sha는 그대로). `_apply_file`의 `current == content`는 `normalize`끼리 비교하고, 갱신해 쓸 때 기존 파일이 있으면 `encode(content.decode("utf-8"), detect(current))`로 쓴다. `KNOWN`에서 `P5`(`history`·`config`의 `write_text`·`open("a")`)를 뺀다.

- [ ] **Step 4: Files의 Test 목록을 `ut`로 돌려 `OK`.** `tests/test_baseline.py`가 G에서 그대로 통과해야 한다(LF 기준값).

- [ ] **Step 5: 커밋한다.** 메시지 `feat(newline): 작업 저장소 파일의 기존 줄바꿈 유지`.

### Task 5: Windows 기본 위치와 절대 경로 규칙을 더한다 (D90)

**Files:**
- Create: `L/locations.py`, `tests/test_locations.py`
- Modify: `L/profiles.py:17-38,250`, `L/ratelimit.py:151-161`, `L/migrate.py:173-195`, `L/settings.py:100-106`, `tests/test_platform_guard.py`
- Test: `tests/test_locations.py`, `tests/test_profiles.py`, `tests/test_profile_match.py`, `tests/test_ratelimit.py`, `tests/test_migrate.py`, `tests/test_repo_settings.py`

**Interfaces:**
- Consumes: `oscompat.IS_NT`
- Produces (모든 함수는 호출 시점의 `oscompat.IS_NT`로 규칙을 고른다. nt면 `ntpath`로 만든 `str`을 돌려준다):
  - `locations.is_absolute(value: str) -> bool` — nt: `PureWindowsPath(value).is_absolute()`와 같음. POSIX: 지금 `Path(value).is_absolute()`.
  - `locations.home(env: Mapping[str, str]) -> Optional[str]` — nt: `USERPROFILE`. 없으면 `None`이고, `~`가 필요한 곳에서 지금 `HOME 설정 없음`과 같은 자리에서 `ValueError("USERPROFILE 설정 없음")`을 낸다. 상대 경로면 `ValueError("USERPROFILE must be absolute (예: C:/Users/<사용자>)")`. POSIX: 지금 `validated_home`과 같다.
  - `locations.profiles_file(env) -> Optional[str]`, `locations.state_dir(env) -> str`, `locations.migrations_dir(env) -> str` — 설계 6.3절 표의 순서. POSIX는 지금 순서를 이 함수로 옮긴 것이다. nt에서 `state_dir`는 설계 표대로 `FORGE_LEDGER_STATE_DIR` → `XDG_STATE_HOME` → `LOCALAPPDATA` → `USERPROFILE\AppData\Local`이고, 마지막 후보까지 없으면(`LOCALAPPDATA`와 `USERPROFILE`이 모두 없음) `ValueError("상태 폴더를 정할 수 없음: LOCALAPPDATA·USERPROFILE 없음")`(설정 오류 1). nt에서 `migrations_dir`는 설계 표대로 `XDG_STATE_HOME\forge-ledger\migrations` → `%LOCALAPPDATA%\forge-ledger\migrations`뿐이다(`USERPROFILE` 대체 없음, `FORGE_LEDGER_STATE_DIR` 무시). 둘 다 없으면 `ValueError("이전 매니페스트 폴더를 정할 수 없음: XDG_STATE_HOME·LOCALAPPDATA 없음")`(설정 오류 1).
  - `locations.default_state_root(env) -> Optional[str]` — nt의 기본 상태 폴더(`%LOCALAPPDATA%\forge-ledger`, 없으면 `USERPROFILE\AppData\Local\forge-ledger`)를 변수 무시하고 돌려준다. POSIX는 `None`. 작업 11의 "기본 위치" 판정이 쓴다.
  - 상대 경로 오류 문구 끝에 ` (예: C:/Users/<사용자>/…)`를 nt에서만 붙인다.

- [ ] **Step 1: 규칙 시험(a)을 쓴다.** Linux에서 `nt_rules()` 안에서 돈다.

```python
ABS = {r"C:\x": True, "C:/x": True, "C:x": False, "/c/x": False, r"\\s\h\x": True, "//s/h/x": True, r"\x": False}
def test_nt_absolute_rules(self):
    with nt_rules():
        for value, expected in ABS.items(): self.assertIs(is_absolute(value), expected, value)
def test_nt_profiles_order(self):
    with nt_rules():
        self.assertEqual(profiles_file({"APPDATA": r"D:\Profiles\u\AppData\Roaming"}),
                         r"D:\Profiles\u\AppData\Roaming\forge-ledger\profiles.yml")
        self.assertIsNone(profiles_file({}))
        self.assertEqual(profiles_file({"XDG_CONFIG_HOME": "C:/cfg", "APPDATA": "C:/a"}), r"C:/cfg\forge-ledger\profiles.yml")
def test_nt_state_dir_order(self): ...    # FORGE_LEDGER_STATE_DIR → XDG_STATE_HOME → LOCALAPPDATA → USERPROFILE\AppData\Local → ValueError
def test_nt_migrations_ignore_state_dir_var(self): ...
def test_nt_migrations_without_localappdata_is_config_error(self):   # USERPROFILE만 있어도 대체하지 않는다(설계 6.3 표)
    with nt_rules(), self.assertRaisesRegex(ValueError, "이전 매니페스트 폴더를 정할 수 없음"):
        migrations_dir({"USERPROFILE": r"D:\Profiles\u"})
def test_nt_ignores_msys_home(self):      # Review Focus 2
    env = {"HOME": "/d/profiles/u", "USERPROFILE": r"D:\Profiles\u", "LOCALAPPDATA": r"D:\Profiles\u\AppData\Local"}
    with nt_rules():
        self.assertEqual(state_dir(env), state_dir({k: v for k, v in env.items() if k != "HOME"}))
def test_nt_missing_or_relative_userprofile_is_config_error(self): ...   # "~/x" 선택자: 없음·상대 모두 ValueError
def test_posix_order_unchanged(self): ...  # 패치 없이 현재 시험의 기대값을 다시 확인
```

(b) Windows 전용: `test_real_appdata_defaults`(실제 `APPDATA`·`LOCALAPPDATA` 아래로 해석), `test_profile_yaml_windows_paths`(`path: C:/work/x`와 `path: "C:\\work\\x"`가 `L/miniyaml.py`로 읽혀 같은 저장소에 대응). GitHub Actions에서만 확인된다.

- [ ] **Step 2: `ut tests.test_locations`로 실패를 확인한다.**

- [ ] **Step 3: 네 곳을 `locations`로 옮긴다.** `profiles.validated_home`·`profiles_path`, `ratelimit.default_state_dir`, `migrate._home`·`manifest_path`·`resolve_source_dir`, `settings._path`가 `locations` 함수를 부르고, `Path`가 필요한 곳은 돌려받은 `str`을 `Path(...)`로 감싼다(예: `default_state_dir(env) -> Path`는 `Path(state_dir(env))`). POSIX 결과와 오류 문구는 그대로다. `profiles._match`(`L/profiles.py:250`)의 `Path(path).is_absolute()`는 `is_absolute(path)`로 바꾼다.

- [ ] **Step 4: Files의 Test 목록을 `ut`로 돌려 `OK`.** 이어 G.

- [ ] **Step 5: 커밋한다.** 메시지 `feat(paths): Windows 기본 위치와 절대 경로 규칙 추가`.

### Task 6: MSYS 형식 경로 인자·저장소 경로 비교·드라이브 문자 원격을 처리한다 (D98, 6.3)

**Files:**
- Modify: `L/locations.py`, `L/cli.py:168,272,284,297,353,373,379`, `L/hubcli.py:74-80,173-196`, `L/hubstore.py:307-308`, `L/hubsync.py:43,390,456`, `L/settings.py:88-93`, `P/hooks/session_start.py:124,179-181,224`, `P/hooks/stop.py:73`, `L/secrets.py:15`, `tests/test_locations.py`, `tests/test_secrets.py`
- Test: `tests/test_locations.py`, `tests/test_secrets.py`, `tests/test_cli.py`, `tests/test_profile_match.py`, `tests/test_hubcli.py`, `tests/test_hubsync.py`, `tests/test_hooks.py`, `tests/test_repo_settings.py`

**Interfaces:**
- Consumes: `locations.is_absolute`(작업 5), `oscompat.IS_NT`(작업 2)
- Produces:
  - `locations.native_path(value: str, *, cygpath: Optional[Callable[[str], Optional[str]]] = None) -> str` — `cygpath`가 `None`이면 호출 시점에 `locations.run_cygpath`를 쓴다. nt에서 `/`로 시작하면 `cygpath -w` 결과, `cygpath`가 없으면(`None`) `/<드라이브>/…`만 `<드라이브>:\…`로 바꾸고 그 밖의 `/…`는 `ValueError("경로를 Windows 형식으로 바꿀 수 없음: Git Bash의 cygpath가 필요 (예: C:/Users/<사용자>/…)")`. POSIX는 값 그대로.
  - `locations.run_cygpath(value: str) -> Optional[str]` — `["cygpath", "-w", value]`, 실패·없음이면 `None`.
  - `locations.path_key(path: str) -> str` — nt: `os.path.normcase` 같은 `ntpath.normcase`. POSIX: 그대로.
  - `locations.is_local_path_remote(raw: str) -> bool` — 호출 시점의 `oscompat.IS_NT`가 참이고 `^[A-Za-z]:[\\/]` 형식이면 `True`. POSIX는 항상 `False`(설계 6.3 "이 형식은 Windows에서 원격 아님"; Linux에서는 지금처럼 scp 형식으로 읽는다).
- 바꾸는 인자: `cli`의 `--repo`(전역·하위 명령), `plan put --from`, `decide --body-file`, `migrate check|preview|apply`의 `file`, `hubcli sync --repo`, 훅의 `CLAUDE_PROJECT_DIR`. **바꾸지 않는 것:** `log add --repo`(`L/logcli.py:91`, 저장소 이름표이지 경로가 아니다 — 설계 6.3과 다름), `log show --from`(날짜), `--did`·`--cmd`·제목 등 자유 문장.

- [ ] **Step 1: 시험(a)을 쓴다.**

```python
def test_native_path_uses_cygpath(self):
    with nt_rules(): self.assertEqual(native_path("/tmp/x", cygpath=lambda v: r"C:\msys\tmp\x"), r"C:\msys\tmp\x")
def test_native_path_without_cygpath(self):
    with nt_rules():
        self.assertEqual(native_path("/d/work/r", cygpath=lambda v: None), r"D:\work\r")
        with self.assertRaisesRegex(ValueError, "cygpath가 필요"): native_path("/tmp/x", cygpath=lambda v: None)
def test_native_path_posix_identity(self): self.assertEqual(native_path("/tmp/x"), "/tmp/x")
def test_log_repo_label_not_converted(self):      # cli.main(["log", "add", "작업", "--repo", "/x/y"], env) 를 nt_rules()와
    self.assertEqual(LocalLog(state).pending("")[0].repo, "/x/y")   # cygpath가 C:\\…를 돌려주는 패치 안에서 실행
def test_registry_match_ignores_case_on_nt(self):
    with nt_rules(): self.assertEqual(path_key(r"C:\Work\Repo"), path_key("c:/work/repo"))
def test_drive_letter_remote_is_local_on_nt(self):
    with nt_rules():
        self.assertTrue(is_local_path_remote("C:/repos/x.git")); self.assertFalse(is_local_path_remote("git@h:o/n"))
def test_drive_letter_remote_unchanged_on_posix(self):   # 패치 없음: 지금 결과 그대로
    self.assertFalse(is_local_path_remote("C:/repos/x.git"))
    self.assertEqual(normalize_remote("C:/repos/x.git"), "c//repos/x")
```

(b) Windows 전용: `test_registered_path_with_other_case_reuses_repo`(등록은 `C:\Work\R`, SessionStart는 `c:\work\r`로 같은 DB 행을 찾고 대조를 다시 띄우지 않음), `test_msys_repo_argument_from_git_bash`(`sh`로 `ledger.py --repo /c/…` 실행이 성공). GitHub Actions에서만 확인된다.

- [ ] **Step 2: `ut tests.test_locations`로 실패를 확인한다.**

- [ ] **Step 3: 구현한다.** `cli`·`hubcli`는 인자를 받는 즉시 `native_path`를 한 번 거친다(한 곳: `cli`의 인자 파싱 직후 `_native_args(args)`). `args.command == "log"`이면 `args.repo`를 바꾸지 않는다(`log add --repo`는 `L/logcli.py:91`이 같은 `dest`로 받는 이름표다). 훅의 `CLAUDE_PROJECT_DIR`도 같은 함수를 거친다. 저장 형식은 그대로 두고 비교만 `path_key`로 한다: `session_start.py:181`의 `path not in load_registry(...)`, `hubstore.find_repo_by_path`, `hubcli`의 등록 중복 검사, `hubsync.py:390,456`. 드라이브 문자 원격은 `settings.normalize_remote`를 바꾸지 않고(반환형 `str` 유지) 호출부 세 곳에서 걸러 "원격 아님"으로 처리한다. ① `settings.select_profile`(`L/settings.py:113`): `remote = normalize_remote(raw) if raw and not is_local_path_remote(raw) else None`(이미 있는 `remote is None → 원격 선택자 불일치` 경로를 탄다). ② `hubsync.remote_identity`(`L/hubsync.py:147`의 `else:`): `is_local_path_remote(url)`면 `_SCP_RE`를 보지 않아 `path`가 `None`으로 남고, 지금의 `RepoResolveError("원격 주소에서 owner/name을 읽지 못했다")`로 끝난다. ③ `hubsync._remote_name_candidate`(`L/hubsync.py:432`): `is_local_path_remote(remote)`면 `False`. `hubsync.py:519,564`의 `normalize_remote` 비교는 그대로 둔다(두 로컬 경로를 문자열로 비교할 뿐이다). POSIX 경로는 모두 그대로다.

- [ ] **Step 4: Files의 Test 목록을 `ut`로 돌려 `OK`.** 이어 G.

- [ ] **Step 4a: 홈 경로 슬래시 형식 실패 시험을 쓴다.** 결정 A(PMT D36): 사용자 미응답이라 메인이 추천 A를 적용했고, 사용자가 바꾸면 되돌린다. 분기 없이 모든 운영체제에서 같다. D86(Linux 불변)의 예외로, Global Constraints에 적었다. 이 작업에 넣은 이유: Windows 경로 형식(드라이브 문자 뒤 `/`·`\`)을 다루는 작업이고, 같은 형식 판정(`is_local_path_remote`의 `^[A-Za-z]:[\\/]`)이 여기 있다. `tests/test_secrets.py`(`.exposure-allow`에 `home_path` 예외가 이미 있다)에 더한다:

```python
def test_home_path_drive_slash_form(self):  # PMT D36. 문자열을 이어 붙여 이 계획 문서가 검사에 걸리지 않게 한다
    self.assert_each(
        "home_path",
        ["D:/" + "Users/", "c://" + "Users/", "C:/" + "Users/.a", "C:/" + "Users/a/x", '"C:/' + 'Users/a"'],
        ["C:/Program Files/a", "XC:/" + "Users/", "C:/" + "Users/<사용자>/x", "C:/" + "Usersx/a"],
    )
```

  - 지금(`311a465`의 정규식)도 이름이 단어 문자로 시작하면 잡힌다. macOS 대안 `/Users/\w[\w.-]*`가 드라이브 문자 뒤의 `Users` 부분에 걸리기 때문이다. 그래서 양성 4·5번째는 지금도 통과하는 회귀 확인용이다. 이 시험을 실패시키는 것은 양성 앞의 셋이다: 이름 없이 끝나는 것, 슬래시 두 개 뒤 이름이 없는 것, 이름이 `.`으로 시작하는 것. 음성 2번째(앞에 글자가 붙은 드라이브)는 이름이 없어야 한다. 이름이 있으면 macOS 대안 때문에 지금도 앞으로도 잡힌다.

  - 기존 `test_home_path`(백슬래시 형식 양성 포함)는 그대로 통과해야 한다.
  - `<`로 시작하는 이름은 잡지 않는다. Windows 파일 이름에 `<`를 쓸 수 없으니 실제 경로가 아니라 자리표시다. 그래서 설계서·이 계획·작업 14의 `P/docs/windows.md`에 쓰는 자리표시 예시 경로는 `.exposure-allow` 없이 통과한다. 지금 `/home/<이름>`을 음성으로 둔 것과 같은 규칙이다.
  - `ut tests.test_secrets`로 새 시험만 실패하는지 확인한다.

- [ ] **Step 4b: 정규식을 고친다.** `L/secrets.py:15`의 `_HOME_PATH_REGEX` 끝에 `|(?<![A-Za-z])[A-Za-z]:/+Users/+(?!<)`를 더한다. 백슬래시 쪽 `(?<![A-Za-z])[A-Za-z]:\\+Users\\+`는 바꾸지 않는다. `ci/scan_exposure.py`는 같은 정규식을 따로 갖지 않는다(`from ledger.secrets import PATTERN_NAMES, find_exposures`, 21줄). 그래서 이 한 곳만 고치면 커밋 훅·`--all`·`--range`도 함께 바뀐다. PreToolUse 차단과 `migrate`·`log` 검사도 같은 함수를 쓴다.

- [ ] **Step 4c: 통과를 확인한다.** `ut tests.test_secrets tests.test_scan_exposure tests.test_ci_scripts tests.test_migrate tests.test_logcli` → `OK`. 이어 `python3 ci/scan_exposure.py --all` → 노출 없음. 계획 작성 시점(`311a465`) 확인 결과: `grep -rnE "[A-Za-z]:/+Users" tests/ plugins/ ci/ docs/ | grep -v superpowers/`는 0건이었다. 저장소 전체(`git ls-files`)에 새 정규식을 돌려도 0건이었다. 설계서와 이 계획의 예시는 모두 `<` 자리표시다. 동결 파일에도 걸리는 곳이 없다. 이어 G(정규식을 바꾼 뒤 전체 시험·동결 비교를 다시 한다).

- [ ] **Step 5: 커밋한다.** 메시지 `feat(paths): Git Bash 경로 인자와 Windows 경로 비교 처리`. 본문에 `secrets 홈 경로 탐지에 드라이브 슬래시 형식 추가(PMT D36)`를 적는다.

### Task 7: Python 실행 래퍼로 훅·명령 문서를 바꾼다 (D88, D94, 6.10 Stop 안내)

**Files:**
- Create: `P/scripts/py.sh`, `tests/test_wrapper.py`
- Modify: `L/oscompat.py`, `tests/platform_support.py`(`make_executable` 추가), `P/hooks/hooks.json:8,19,29`, `P/commands/{log,fact,dashboard,decide,migrate,work}.md:9`, `P/commands/plan.md:9,19`, `P/skills/ledger-plan/SKILL.md:13,37-42`, `P/skills/ledger-migrate/SKILL.md:13,37-39`, `P/docs/gitlab.md:27,61-63`, `P/docs/profiles.md:51`, `P/hooks/stop.py:60-64`, `tests/test_layout.py:12-21`, `tests/test_skill.py:202,208`, `tests/test_stop_hook.py:65`, `ci/install_smoke.py`, `tests/test_install_smoke.py`, `tests/test_platform_guard.py`
- Test: `tests/test_wrapper.py`, `tests/test_layout.py`, `tests/test_skill.py`, `tests/test_stop_hook.py`, `tests/test_install_smoke.py`

**Interfaces:**
- Consumes: `oscompat.IS_NT`(작업 2), `platform_support.nt_rules`(작업 1)
- Produces: `tests/platform_support.make_executable(path: Path) -> None` — `path`에 실행 비트를 준다(`os.chmod(path, mode | 0o755)`. Windows에서는 무해하다). `platform_support`는 `T1` 대상이 아니므로(작업 1 규칙표) 새 시험 파일은 `chmod`를 직접 부르지 않고 이 함수를 쓴다. `P/scripts/py.sh <python 파일 또는 -c> [인자…]`. 종료 코드는 고른 Python의 것, 못 찾으면 1과 stderr 한 줄 `forge-ledger: Python 3.9 이상을 찾지 못함. Python을 설치하거나 FORGE_LEDGER_PYTHON에 python.exe 경로를 지정`. Windows 분기에서 내보내는 변수: `MSYS2_ARG_CONV_EXCL='*'`, `MSYS_NO_PATHCONV=1`, 표식 `FORGE_LEDGER_WRAPPED=1`, 원래 값이 있었으면 `FORGE_LEDGER_SAVED_MSYS2_ARG_CONV_EXCL`·`FORGE_LEDGER_SAVED_MSYS_NO_PATHCONV`(작업 8의 `stdio.restore_wrapper_env`가 되돌린다). `oscompat.ledger_command(root: str) -> str` — nt면 `sh "<root>/scripts/py.sh" "<root>/scripts/ledger.py"`, POSIX면 `python3 "<root>/scripts/ledger.py"`(지금 문자열 그대로). 플랫폼 모듈에 두므로 금지 API 점검의 제외 대상이 한 곳으로 모인다. `stop.py:62`는 이 함수만 부르고, Linux 안내문은 바이트 그대로다.

- [ ] **Step 1: 래퍼 시험(a)을 쓴다.** 가짜 `uname`과 후보 실행 파일(`sh` 스크립트)을 임시 `bin`에 `make_executable`로 두고 `PATH` 앞에 붙여 `sh py.sh`를 돌린다. 가짜 후보는 받은 인자와 `-c` 버전 검사 결과를 기록한다.

```python
def test_posix_execs_python3_directly(self): ...           # uname=Linux → python3만 호출, 버전 검사 없음
def test_windows_order_and_version_filter(self):
    # uname=MINGW64_NT, python3=Store 가짜(종료 9009), py -3=3.8, python=3.12
    self.assertEqual(chosen, "python"); self.assertEqual(calls[:3], ["python3", "py -3", "python"])
def test_forge_ledger_python_first(self): ...
def test_none_found_exit_1_with_message(self):
    self.assertEqual((rc, err.strip()), (1, MESSAGE))
def test_windows_exports_msys_switches(self): ...           # 자식이 본 환경에 두 변수와 표식
def test_windows_first_argument_converted_by_cygpath(self): ...   # 가짜 cygpath가 /c/p/x.py → C:\p\x.py
def test_wrapper_keeps_arguments_with_spaces(self):         # Review Focus 1
    self.assertEqual(argv, ["/p/l.py", "work", "note", "--did", "a /b c", "C:/Program Files/x"])
```

  `tests/test_layout.py`: 훅 3개가 모두 `sh "${CLAUDE_PLUGIN_ROOT}"/scripts/py.sh "${CLAUDE_PLUGIN_ROOT}"/hooks/<이름>.py`, PreToolUse에 `"onFailure": "continue"`, 다른 두 훅에는 `onFailure` 없음, `P/` 문서 전체에 `python3 "${CLAUDE_PLUGIN_ROOT}`가 0건이고 래퍼 줄이 24건(명령 8·스킬 11·안내 5). `test_stop_hook.py:65`는 POSIX 기대 그대로 두고, `nt_rules()` 안의 래퍼 문자열 시험을 더한다. 명령·스킬 문서 실행 줄 앞에 "Bash 도구로 실행한다(PowerShell 도구 아님)" 한 줄이 있는지(6.9절, W10).

(b) Windows 전용: `test_hooks_run_through_wrapper_in_git_bash`(Git Bash `sh`로 세 훅을 `{}` 입력으로 실행해 종료 0). GitHub Actions에서만 확인된다.

- [ ] **Step 2: `ut tests.test_wrapper tests.test_layout`로 실패를 확인한다.**

- [ ] **Step 3: 래퍼와 문자열을 바꾼다.** `py.sh`는 POSIX `sh` 문법만(shellcheck 대상), Linux 분기는 `exec python3 "$@"` 한 줄. Windows 판정은 `uname -s`의 `MINGW*|MSYS*|CYGWIN*`. 버전 검사는 `"$cand" -c 'import sys; sys.exit(sys.version_info < (3, 9))'`, `py`는 `py -3`로 부른다. `install_smoke._check_hooks_json`은 그대로(토큰 두 개가 모두 파일인지 본다)이고, `_check_wrapper(root)`를 더해 `sh <root>/scripts/py.sh <root>/scripts/ledger.py --help`가 종료 0인지 본다. `stop.py`의 안내문은 `oscompat.ledger_command`로 바꾼다. `KNOWN`에서 `P9`를 모두 뺀다(남는 `python3` 문자열은 플랫폼 모듈 `oscompat` 안에만 있다).

- [ ] **Step 4: Files의 Test 목록을 `ut`로 돌리고, `bash scripts/ci-local.sh test`에서 `claude plugin validate .`가 `onFailure`를 받아들이는지 확인한다(W13).** 거부되면 `onFailure`를 빼고 그 출력을 보고에 붙인 뒤 작업 14의 안내에 최소 버전 문구를 넘긴다. 통과해도 그 버전의 Claude Code가 이 필드를 따르는지는 알 수 없다(모르는 필드를 무시할 수 있다). 보고에 "validate 통과 ≠ 동작 확인, W13은 사용자 PC 확인(작업 16)이 남음"을 적는다. 이어 G.

- [ ] **Step 5: 커밋한다.** 메시지 `feat(run): Python 실행 래퍼로 훅과 명령 문서 전환`.

### Task 8: 진입점 표준 입출력과 `git` 출력 인코딩을 UTF-8로 맞춘다 (D91 입출력)

**Files:**
- Create: `L/stdio.py`, `tests/test_stdio.py`
- Modify: `P/scripts/ledger.py:8-13`, `P/hooks/pre_tool_use.py:80-96`, `P/hooks/session_start.py`(main 첫머리), `P/hooks/stop.py`(main 첫머리), `L/settings.py:48-56`, `L/cli.py:150-152`, `L/flows.py:79-90`, `L/migrate_apply.py:155-160`, `ci/install_smoke.py:29-38`, `tests/test_platform_guard.py`
- Test: `tests/test_stdio.py`, `tests/test_hooks.py`, `tests/test_cli.py`, `tests/test_install_smoke.py`

**Interfaces:**
- Consumes: `oscompat.IS_NT`, `oscompat.text_encoding()`(작업 3), `install_smoke.WINDOWS_ENV_KEYS`(작업 1)
- Produces: `stdio.configure(*, streams: Optional[Any] = None) -> None` — `streams`가 `None`이면 호출 시점의 `sys`. nt에서만 `stdin.reconfigure(encoding="utf-8", errors="strict")`, `stdout`/`stderr.reconfigure(encoding="utf-8", errors="replace", newline="\n")`. `stdio.restore_wrapper_env(env: MutableMapping[str, str]) -> None` — `FORGE_LEDGER_WRAPPED`가 있을 때만 두 MSYS 변수를 `SAVED` 값으로 되돌리거나 지우고 표식·`SAVED` 변수를 지운다. 진입점 4개가 `from ledger import stdio` 뒤 `stdio.configure()`와 `stdio.restore_wrapper_env(os.environ)`를 가장 먼저 부른다(`patch("ledger.stdio.configure")`가 걸리게).
- PreToolUse 디코딩 실패 문구(stderr, 종료 0): `forge-ledger: 입력을 UTF-8로 읽지 못해 검사하지 못함`(설계 6.4 문구에 접두 `forge-ledger: `만 붙임). **nt에서만** 낸다(`configure()`가 stdin을 `strict`로 바꾼 경우의 `UnicodeDecodeError`). Linux stdin의 오류 처리는 로캘을 따른다(C·C.UTF-8에서는 `surrogateescape`라 `b"\xff"`가 디코딩 오류가 아니다). 그래서 Linux에서는 지금처럼 조용히 종료 0이고 stderr도 바뀌지 않는다(D86).

- [ ] **Step 1: 시험(a)을 쓴다.**

```python
def test_configure_noop_on_posix(self): ...     # 패치 없이 configure(streams=fake) → reconfigure 호출 0
def test_configure_nt_calls(self):                 # nt_rules() 안에서
    self.assertEqual(fake.stdout.calls, [{"encoding": "utf-8", "errors": "replace", "newline": "\n"}])
def test_restore_wrapper_env(self):
    env = {"FORGE_LEDGER_WRAPPED": "1", "MSYS2_ARG_CONV_EXCL": "*", "MSYS_NO_PATHCONV": "1",
           "FORGE_LEDGER_SAVED_MSYS_NO_PATHCONV": "0"}
    restore_wrapper_env(env); self.assertEqual(env, {"MSYS_NO_PATHCONV": "0"})
def test_restore_without_marker_keeps_user_values(self): ...
def test_pre_tool_use_reports_undecodable_input_on_nt(self):   # nt_rules() + read()가 UnicodeDecodeError인 가짜 stdin
    self.assertEqual((rc, err), (0, MESSAGE + "\n"))             # pre_tool_use.main()을 같은 프로세스에서 호출
    # patch("ledger.stdio.configure")로 막는다: 그대로 두면 시험 실행기의 진짜 sys.stdout/stderr를 reconfigure하고,
    # StringIO로 돌린 stderr에는 reconfigure가 없어 AttributeError가 난다
def test_pre_tool_use_undecodable_input_silent_on_posix(self):   # 패치 없음, 같은 가짜 stdin → 종료 0, stderr ""
```

(b) Windows 전용: `test_pre_tool_use_blocks_secret_in_korean_emoji_input`(UTF-8 바이트로 한국어·이모지·가짜 비밀값 → 종료 2, 차단 사유 한국어가 stderr에 깨지지 않음, W1), `test_git_root_with_korean_folder`(Review Focus 1: 한글 폴더 안 저장소에서 `flows`의 루트 판정), `test_verify_child_does_not_inherit_msys_switches`. GitHub Actions에서만 확인된다.

- [ ] **Step 2: `ut tests.test_stdio`로 실패를 확인한다.**

- [ ] **Step 3: 구현한다.** 문자 모드 `subprocess.run` 네 곳에 `encoding=text_encoding()`을 더한다(POSIX는 `None`이라 지금과 같다). `install_smoke._run`은 `encoding="utf-8"`을 주고, 작업 1이 만든 `WINDOWS_ENV_KEYS`로 Windows 필수 변수를 옮긴다(Linux에서는 `PATH`만 남는다). 목록은 `install_smoke`의 이 상수 한 곳뿐이고 `platform_support.child_env`도 같은 상수를 쓴다. `KNOWN`에서 `P6`을 뺀다.

- [ ] **Step 4: Files의 Test 목록을 `ut`로 돌려 `OK`.** 이어 G.

- [ ] **Step 5: 커밋한다.** 메시지 `fix(io): Windows 진입점 입출력과 git 출력을 UTF-8로`.

### Task 9: 분리 실행·`verify --run`의 `sh`·대시보드 대기를 고친다 (D99, 6.5, 6.7)

**Files:**
- Create: `L/proc.py`, `tests/test_proc.py`
- Modify: `P/hooks/session_start.py:191-199`, `L/cli.py:160-163`, `L/dashboard.py:172-173,215`, `tests/test_hooks.py:990-1003`, `tests/test_platform_guard.py`
- Test: `tests/test_proc.py`, `tests/test_hooks.py`, `tests/test_work.py`, `tests/test_dashboard.py`

**Interfaces:**
- Consumes: `oscompat.IS_NT`
- Produces:
  - `proc.spawn_detached(argv: list[str], env: dict[str, str], *, popen: Optional[Callable[..., Any]] = None) -> None` — `popen`이 `None`이면 호출 시점의 `subprocess.Popen`을 쓴다. 동결 기준값 시험의 `patch("subprocess.Popen")`이 이 호출에 걸려야 하기 때문이다. POSIX: 지금 인자 그대로(`start_new_session=True`, 표준 입출력 `DEVNULL`). 동결 기준값 시험이 `start_new_session` 키워드로 분리 실행을 찾으므로 POSIX 호출의 키워드 집합을 바꾸지 않는다. nt: `creationflags`(Global Constraints의 모듈 상수)로 새 프로세스 그룹·작업 개체 이탈·창 없음을 준다. 손자 `git`도 창이 뜨지 않게 숨은 콘솔을 물려주는 조합을 고르고, 고른 플래그와 이유를 주석에 남긴다. `OSError`면 작업 개체 이탈 플래그만 빼고 한 번 더 띄운다. 플래그 선택과 재시도는 공통 코드라 Linux에서 `nt_rules()`와 가짜 `popen`으로 시험한다.
  - `proc.find_sh(env: Mapping[str, str], *, which: Optional[Callable[[str], Optional[str]]] = None) -> str` — `which`가 `None`이면 호출 시점의 `shutil.which`. POSIX: `"sh"`. nt: `which("sh")` → `CLAUDE_CODE_GIT_BASH_PATH`가 가리키는 파일 → 없으면 `ShellNotFound("검증 명령을 실행할 sh가 없음(Git for Windows 필요)")`. `ShellNotFound(ValueError)`라 `cli`의 설정 오류 경로에서 종료 1이고 기록하지 않는다.
  - `dashboard.serve`의 대기(`L/dashboard.py:215`)는 `while not stop.wait(1.0): pass`. `make_server`는 nt에서 `allow_reuse_address = False`인 하위 클래스를 쓴다.

- [ ] **Step 1: 시험(a)을 쓴다.**

```python
def test_posix_spawn_kwargs_unchanged(self):
    popen.assert_called_once_with(["x"], env={"A": "1"}, start_new_session=True,
                                  stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)
def test_nt_spawn_retries_without_breakaway(self):   # nt_rules(): 첫 popen이 OSError → 두 번째 creationflags에 이탈 비트 없음
def test_find_sh_nt_order(self): ...                 # nt_rules(): which 실패 → CLAUDE_CODE_GIT_BASH_PATH, 둘 다 없음 → ShellNotFound
def test_verify_without_sh_records_nothing(self):    # nt_rules() 없이 cli 경로만 본다
    with patch("ledger.proc.find_sh", side_effect=ShellNotFound("검증 명령을 실행할 sh가 없음(Git for Windows 필요)")):
        rc, out, err = run_cli(["work", "verify", "FL-1", "--cmd", "exit 0", "--run"])   # --cmd 필수, --run은 값 없는 플래그(L/cli.py:131,134)
    self.assertEqual(rc, 1); self.assertIn("검증 명령을 실행할 sh가 없음", err); self.assertEqual(recorded_verifications, [])
def test_baseline_popen_patch_reaches_spawn(self):   # patch("subprocess.Popen") 안에서 spawn_detached → 패치가 start_new_session=True로 한 번 호출됨
def test_serve_stops_when_event_set(self): ...       # 대기 반복이 stop 뒤 1.5초 안에 끝남
```

  `tests/test_hooks.py:990-1003`은 `spawn_detached(..., popen=fake)`의 단언으로 바꾼다(POSIX 키워드 동일).

(b) Windows 전용: `test_detached_child_outlives_parent_without_window`(부모 프로세스가 자식을 분리 실행 후 종료, 자식이 손자 `git --version` 실행 후 표식 파일을 남김, 콘솔 창 생성은 `STARTUPINFO`/플래그 단언으로 대신), `test_verify_run_records_exit_code_3`(`work verify FL-1 --cmd "exit 3" --run` → 프로세스 종료 1(`L/cli.py:183`), 기록된 검증의 exit_code 3), `test_dashboard_ctrl_break_exits_0`(`CREATE_NEW_PROCESS_GROUP`으로 띄운 대시보드에 `CTRL_BREAK_EVENT` → 종료 0), `test_dashboard_port_not_shared`(같은 포트로 두 번째 서버가 `OSError`). GitHub Actions에서만 확인된다.

- [ ] **Step 2: `ut tests.test_proc`로 실패를 확인한다.**

- [ ] **Step 3: 구현한다.** `session_start._spawn_detached`는 `proc.spawn_detached`를 부른다. `cli._run_shell`은 `[proc.find_sh(os.environ), "-c", command]`이고 `from ledger import proc`로 가져온다(`patch("ledger.proc.find_sh")`가 걸리게). `KNOWN`에서 `P3`을 뺀다.

- [ ] **Step 4: Files의 Test 목록을 `ut`로 돌려 `OK`.** 특히 G의 전체 시험에서 `tests.test_baseline`의 `test_session_start`가 통과해야 한다.

- [ ] **Step 5: 커밋한다.** 메시지 `feat(proc): Windows 분리 실행과 검증 셸 탐색, 대시보드 대기 개선`.

### Task 10: 바꿔치기 재시도와 사용 중인 허브 DB 재생성 오류 (6.6)

**Files:**
- Create: `tests/test_oscompat.py`
- Modify: `L/oscompat.py`, `L/ratelimit.py:111-122`, `L/hubstore.py:166-177,473-482`, `L/hubcli.py:262-267`, `L/worklog.py:174-185`, `L/migrate_apply.py:110-116`, `tests/test_platform_guard.py`
- Test: `tests/test_oscompat.py`, `tests/test_hubstore.py`, `tests/test_hubcli.py`, `tests/test_worklog.py`, `tests/test_ratelimit.py`

**Interfaces:**
- Consumes: 없음
- Produces: `oscompat.replace_file(src: Union[Path, str], dst: Union[Path, str], *, sleep: Optional[Callable[[float], None]] = None) -> None` — `sleep`이 `None`이면 호출 시점의 `time.sleep`. POSIX: `os.replace` 한 번. nt: `PermissionError`면 `REPLACE_DELAYS = (0.05, 0.1, 0.2, 0.25, 0.4)`(합계 1초)만큼 쉬며 다시, 끝내 실패하면 마지막 오류를 올린다. `oscompat.discard_temp(path: Path) -> None` — `unlink(missing_ok=True)`. nt에서는 `PermissionError`를 삼킨다. 바꿔치기 실패 뒤 `finally`에서 정리 오류가 원래 오류를 덮지 않게 하려는 것이다. `hubstore.HubInUseError(sqlite3.OperationalError)` — 문구 `허브 DB를 다른 프로세스(대시보드 등)가 쓰는 중. 종료 뒤 다시 실행`.

- [ ] **Step 1: 시험(a)을 쓴다.**

```python
def test_replace_retries_permission_error_on_nt(self):   # nt_rules(), os.replace를 패치: 두 번 PermissionError 뒤 성공
    self.assertEqual(sleeps, [0.05, 0.1])
def test_replace_gives_up_after_one_second(self):
    self.assertAlmostEqual(sum(sleeps), 1.0)
def test_posix_no_retry(self): ...                       # 패치 없이 첫 PermissionError를 그대로
def test_cleanup_failure_does_not_mask_replace_error(self):   # Review Focus 5: nt_rules(), replace는 6번 모두
    with self.assertRaises(PermissionError) as caught: save_registry(state, ["a"])   # PermissionError("replace"),
    self.assertEqual(str(caught.exception), "replace")                              # unlink도 PermissionError("unlink")
def test_recreate_delete_failure_raises_in_use(self):    # nt_rules(): 지우기 실패 시 HubInUseError, -wal·-shm 남은 상태로 계속하지 않음
def test_recreate_delete_failure_unchanged_on_posix(self):   # 패치 없음: 지금처럼 본체 → -wal → -shm 순서, PermissionError 그대로
def test_hub_in_use_message_shown(self):                 # hubcli: HubInUseError → stderr에 고정 문구 전체, 종료 1
    self.assertIn("허브 DB를 다른 프로세스(대시보드 등)가 쓰는 중. 종료 뒤 다시 실행", err)
```

(b) Windows 전용: `test_save_registry_while_reader_holds_file`(다른 스레드가 대상 파일을 열어 둔 채 0.3초 뒤 닫음 → `save_registry`·`mark_sent` 성공), `test_recreate_with_open_db_reports_in_use`. GitHub Actions에서만 확인된다.

- [ ] **Step 2: `ut tests.test_oscompat`로 실패를 확인한다.**

- [ ] **Step 3: 구현한다.** `os.replace` 네 곳 → `replace_file`, 임시 파일 정리 → `discard_temp`. `HubStore._ensure_schema`의 세 파일 삭제는 **nt에서만**(설계 6.6 "Windows만") 먼저 모두 지워 보고, 하나라도 `PermissionError`면 `HubInUseError`를 올린다(DB 본체를 먼저 지우지 않도록 `-wal`·`-shm`·본체 순서로). POSIX는 지금 순서(본체 → `-wal` → `-shm`, `L/hubstore.py:175-176`)와 오류 전파를 그대로 둔다. `HubInUseError`는 `sqlite3.OperationalError`의 하위 클래스라 `L/hubcli.py:266`의 `except (OSError, ValueError, sqlite3.Error)`에 걸려 형식 이름만 출력된다. 그래서 그 앞에 `except HubInUseError as exc: print(str(exc), file=err)`를 둔다(고정 문구라 주소·토큰이 섞이지 않는다). 종료 코드는 지금 경로대로 1(`status`는 0)이다. `KNOWN`에서 `P8`을 뺀다.

- [ ] **Step 4: Files의 Test 목록을 `ut`로 돌려 `OK`.** 이어 G.

- [ ] **Step 5: 커밋한다.** 메시지 `fix(io): Windows 바꿔치기 재시도와 사용 중 DB 재생성 오류`.

### Task 11: 본인 전용 권한을 Windows DACL로 적용한다 (D93, `-wal`·`-shm` 포함)

**Files:**
- Create: `L/privacy.py`, `L/_windacl.py`, `tests/test_privacy.py`
- Modify: `L/ratelimit.py:86-95,111-117`, `L/hubstore.py:118-119,141,170-200,476`, `L/hubsync.py:804,842-844`, `L/worklog.py:102,130,179`, `L/filelock.py`(작업 2가 옮긴 잠금 파일 열기 다섯 곳은 여기서 한 번에 바꾼다), `L/cli.py:283-296`(`profile show`), `tests/test_hubstore.py`, `tests/test_ratelimit.py`, `tests/test_worklog.py`, `tests/test_hubsync.py`, `tests/test_platform_guard.py`
- Test: `tests/test_privacy.py`, `tests/test_hubstore.py`, `tests/test_ratelimit.py`, `tests/test_worklog.py`, `tests/test_profile_cli.py`

**Interfaces:**
- Consumes: `oscompat.IS_NT`, `oscompat.BINARY_FLAG`, `locations.default_state_root`, `locations.path_key`(기본 위치 판정)
- Produces:
  - 모든 함수는 호출 시점의 `oscompat.IS_NT`와 모듈 속성 `privacy._windacl`을 쓴다. 시험은 `nt_rules()`와 `patch("ledger.privacy._windacl", fake)`로 가짜 DACL을 넣는다(함수 인자로 주입하지 않는다).
  - `privacy.make_dir(path: Path, *, env: Optional[Mapping[str, str]] = None) -> None` — `mkdir(mode=0o700, parents=True, exist_ok=True)`. `env`가 `None`이면 `os.environ`. nt에서는 두 경우에만 폴더 DACL(`OICI` 상속)을 적용한다. ① 이번 호출로 새로 생긴 폴더: `mkdir` 전에 없던 상위 폴더를 포함해 모두 좁힌다(플러그인이 만든 폴더다). ② 기본 위치: `locations.default_state_root(env)`와 그 하위(`path_key`로 비교). 변수로 지정한 이미 있는 폴더는 바꾸지 않는다.
  - `privacy.open_file(path: Path, flags: int) -> int` — `os.open(path, flags | BINARY_FLAG, 0o600)` 뒤 nt면 파일 DACL을 적용한다(실패는 삼키고 쓰기 계속).
  - `privacy.protect(path: Path, *, is_dir: bool) -> bool` — 적용 후 다시 읽어 확인한 결과. POSIX는 호출 0회로 `True`. 실패·`OSError`면 `False`.
  - `privacy.make_temp(directory: Path, prefix: str, suffix: str) -> tuple[int, str]` — `tempfile.mkstemp` 뒤 POSIX는 `chmod 0o600`(지금 `ratelimit.py:116`과 같음), nt는 `protect`.
  - `privacy.warning(path: Path) -> Optional[str]` — nt에서 폴더가 본인 전용이 아니면 `경고: 이 폴더는 본인 전용으로 보호되지 않음: <경로> (docs/windows.md)`. POSIX는 항상 `None`.
  - `_windacl.current_user_sid() -> str`, `_windacl.set_private(path: str, *, is_dir: bool) -> None`, `_windacl.is_private(path: str) -> bool`(보호됨 + 항목 1개 + 현재 사용자 SID). SDDL 폴더 `D:P(A;OICI;FA;;;<SID>)`, 파일 `D:P(A;;FA;;;<SID>)`. advapi32의 `OpenProcessToken`·`GetTokenInformation(TokenUser)`·`ConvertSidToStringSidW`·`ConvertStringSecurityDescriptorToSecurityDescriptorW`·`SetNamedSecurityInfoW`(`DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION`)·`GetNamedSecurityInfoW`. SID를 못 얻으면 아무것도 바꾸지 않고 `OSError`. Windows가 아니면 세 함수 모두 `OSError("Windows 전용")`을 낸다(Linux에서 `nt_rules()`로 상위 흐름을 시험할 때 `AttributeError`가 아니라 적용 실패 경로를 타게). `icacls`는 쓰지 않는다.
  - **DB 본체·`-wal`·`-shm`(메인 판단, 설계 W8 한계 해결):** nt에서 `hubstore._open`이 `PRAGMA journal_mode=WAL` 직후 `<db>`, `<db>-wal`, `<db>-shm` 중 있는 것에 `privacy.protect(…, is_dir=False)`를 부른다. SQLite가 마지막 연결을 닫을 때 `-wal`·`-shm`을 지우고 다음 연결 때 다시 만들기 때문에, 한 번이 아니라 **매 연결마다** 적용한다. DB 본체를 넣는 이유: `_create_private_file`(`L/hubstore.py:136-145`)은 `O_EXCL`이라 이미 있는 파일에는 손대지 않는다. 그러면 0.3.0 이하에서 넓은 ACL로 만든 `hub.db`가 끝내 좁혀지지 않는다(설계 6.8 "이미 있는 파일은 다음 쓰기 때 좁힌다"). POSIX는 호출 0회다.
  - `profile show`는 nt에서 `privacy.warning(settings.state_dir)`이 있으면 `상태 폴더:` 줄 다음에 그 줄을 출력한다. POSIX 출력은 같다.

- [ ] **Step 1: 시험(a)을 쓴다.** 가짜 DACL 객체(호출 기록, 실패 주입)를 `patch("ledger.privacy._windacl", fake)`로 넣어 Linux에서 돈다. `nt`가 필요한 시험은 `nt_rules()` 안에서 돈다.

```python
@posix_only
def test_posix_calls_no_dacl(self): ...                  # 패치 없음 → 가짜 호출 0, 모드 0o700/0o600 그대로(모드 단언이라 T1)
def test_nt_new_dir_and_new_parents_narrowed(self): ...  # 없던 a/b/c를 만들면 셋 모두 좁힘
def test_nt_default_location_narrowed_even_if_existing(self): ...
def test_nt_existing_specified_dir_untouched_but_warned(self):
    self.assertEqual(fake.calls, []); self.assertIn("본인 전용으로 보호되지 않음", warning(d))
def test_nt_file_always_narrowed(self): ...              # 지정 폴더 안 파일도
def test_nt_apply_failure_keeps_writing(self):           # set_private가 OSError → 파일 생성·쓰기 성공
def test_wal_and_shm_protected_on_each_open(self):       # HubStore 두 번 열기 → -wal/-shm protect 각 2회
def test_existing_db_narrowed_on_open(self):             # 미리 만든 hub.db → 첫 연결에서 본체 protect 1회 이상
def test_profile_show_unchanged_on_posix(self): ...
```

  모드 단언 시험(`tests/test_hubstore.py:49-50,112-161,224,233,401-409`, `tests/test_ratelimit.py:100-115`, `tests/test_worklog.py:89-93`, `tests/test_hubsync.py:1575-1576`)에 `posix_only`를 붙인다. 읽기 전용 폴더 시험(`tests/test_ratelimit.py:153-165`)은 작업 13이 맡는다.

(b) Windows 전용(7.2절 권한 항목): `test_dacl_private_after_apply`(보호됨 + 항목 1 + 현재 SID), `test_owner_can_read_write_after_apply`, `test_child_file_inherits`, `test_existing_specified_dir_unchanged_files_narrowed`, `test_wal_shm_private_in_wide_specified_dir`. GitHub Actions에서만 확인된다(W8).

- [ ] **Step 2: `ut tests.test_privacy`로 실패를 확인한다.**

- [ ] **Step 3: 구현한다.** 설계 6.8절 목록의 폴더 5곳·파일 11곳을 `privacy` 함수로 바꾼다(부록 A의 `P7` 행). `filelock`의 잠금 파일 열기도 `privacy.open_file`을 쓴다. `KNOWN`에서 `P7`과 모드 단언 `T1`을 뺀다.

- [ ] **Step 4: Files의 Test 목록을 `ut`로 돌려 `OK`.** 이어 G. Linux에서 `_windacl.py`는 가져오기만 되고 본문은 `pragma: no cover`라 커버리지 하한이 유지되는지 `bash scripts/ci-local.sh test`의 `coverage report`로 확인한다.

- [ ] **Step 5: 커밋한다.** 메시지 `feat(security): Windows 본인 전용 권한 적용`.

### Task 12: SessionStart가 PreToolUse 검사 경로를 스스로 점검한다 (D97)

**Files:**
- Modify: `P/hooks/session_start.py`, `P/hooks/pre_tool_use.py`
- Test: `tests/test_hooks.py`

**Interfaces:**
- Consumes: `pre_tool_use.should_block(payload: dict[str, Any], extra_servers: Sequence[str] = ()) -> Optional[str]`(기존), `hooks.json`의 래퍼 형식 PreToolUse 명령(작업 7)
- Produces: `session_start.check_secret_hook(plugin_root: Path) -> Optional[str]` — 정상이면 `None`, 실패면 경고 한 줄 `경고: 비밀값 검사 훅(PreToolUse)이 동작하지 않습니다: <원인>. docs/windows.md 확인`. 점검 내용: (1) `hooks.json`의 PreToolUse 명령이 래퍼와 `pre_tool_use.py`를 가리키고 두 파일이 있음, (2) `importlib.util.spec_from_file_location`으로 `<plugin_root>/hooks/pre_tool_use.py` 파일을 호출마다 고유한 모듈 이름으로 읽음(모듈 이름으로 가져오면 `sys.modules`에 이미 있는 것이나 진짜 플러그인의 모듈이 잡혀, 임시 복사본의 삭제·문법 오류 시험이 이상을 놓친다), (3) 고정 표본(사설 IPv4 모양 값이 든 `.ledger/x.md` 쓰기)에 `should_block`이 차단 사유를 냄. 표본 주소는 `ci/install_smoke.py:107`처럼 문자열을 이어 붙여 만든다(`"10." + "1.2.3"`). 소스에 주소 문자열이 그대로 있으면 커밋 훅의 노출 검사에 걸린다. 하위 프로세스는 띄우지 않는다(SessionStart 자신이 이미 같은 래퍼·Python으로 돌고 있으므로 래퍼 단계는 확인된 것으로 본다. 동결 기준값 시험의 `subprocess.Popen` 패치와 부딪히지 않는다).

- [ ] **Step 1: 시험(a)을 쓴다.**

```python
def test_secret_hook_check_silent_when_healthy(self):
    self.assertIsNone(check_secret_hook(PLUGIN))
def test_secret_hook_check_reports_missing_file(self): ...   # 임시 복사본에서 pre_tool_use.py 삭제
def test_secret_hook_check_reports_import_error(self): ...   # 복사본의 pre_tool_use.py를 문법 오류로
def test_session_start_output_unchanged_when_healthy(self): ...   # 기존 출력과 바이트 같음
```

- [ ] **Step 2: `ut tests.test_hooks`로 실패를 확인한다.**

- [ ] **Step 3: 구현한다.** `session_start.main`에서 GitLab 설치 옵션 경고(`P/hooks/session_start.py:218-219`) 바로 다음, `CLAUDE_ENV_FILE` 처리와 프로젝트 판정 전에 한 번 부른다. 그래서 `CLAUDE_PROJECT_DIR`이 없거나 `session_summary`가 꺼져 있거나 프로필 오류로 일찍 돌아가는(`:233`) 세션에서도 점검한다. 경고가 있으면 한 줄 출력하고, 점검 자체의 예외도 경고로 바꾼다(훅은 계속 fail open). 정상이면 출력이 없어 Linux 출력은 같다.

- [ ] **Step 4: `ut tests.test_hooks` → `OK`, G(특히 `tests.test_baseline`).**

- [ ] **Step 5: 커밋한다.** 메시지 `feat(hooks): 세션 시작 때 비밀값 검사 훅 자기 점검`.

### Task 13: 시험의 POSIX 가정을 정리하고 Windows CI를 만든다 (D92, D95, 7.1)

**Files:**
- Create: `ci/windows_tests.py`, `../.github/workflows/forge-ledger-windows.yml`
- Modify: `../.gitattributes`, `ci/run-checks.sh:50-64`, `tests/test_ci_workflow.py`, 부록 A의 T행 시험 파일들, `tests/test_platform_guard.py`
- Test: `tests/test_ci_workflow.py`, `tests/test_ci_scripts.py`, 전체 시험

**Interfaces:**
- Consumes: `tests/platform_support.py`(`posix_only`, `windows_only`, `child_env`, `home_env`)
- Produces: `ci/windows_tests.py` — `EXCLUDED: dict[str, str]`(모듈 이름 → 이유), `main(argv: Sequence[str], *, loader: Optional[unittest.TestLoader] = None) -> int`(`unittest` 탐색 `-s tests -t .`에서 제외 모듈을 뺀 묶음을 돌리고 결과를 종료 코드로). `ci`는 커버리지 대상이라(`pyproject.toml:12`) Linux 단위 시험이 가짜 loader로 `main`을 돈다.

- [ ] **Step 1: 워크플로 시험(a)을 쓴다.**

```python
# block = _extract_job_blocks(text)["windows"] (지금 파일의 정규식 방식, YAML 해석기 없음)
def test_windows_workflow_matrix(self):
    self.assertRegex(block, r"(?m)^    runs-on: windows-latest$")
    self.assertRegex(block, r'(?m)^        python: \["3\.9", "3\.10", "3\.11", "3\.12", "3\.13"\]$')
    self.assertRegex(block, r"(?m)^        shell: bash$")
    self.assertRegex(block, r"(?m)^        working-directory: forge-ledger$")
def test_windows_workflow_runs_only_on_github(self):
    self.assertRegex(block, r"(?m)^    if: github\.server_url == 'https://github\.com'$")
def test_windows_workflow_actions_pinned_by_sha(self): ...   # uses: 모두 40자리 SHA
def test_windows_workflow_paths(self): ...    # push·pull_request의 paths: forge-ledger/**, .github/workflows/forge-ledger-windows.yml, .gitattributes
def test_excluded_modules_have_reasons(self):
    self.assertIn("tests.test_baseline", EXCLUDED)
    self.assertTrue(all(reason.strip() for reason in EXCLUDED.values()))
def test_windows_tests_main_skips_excluded(self):   # 가짜 loader: 모은 모듈 이름 목록에서 EXCLUDED가 빠지고 결과가 종료 코드로
    self.assertEqual(main([], loader=fake_loader), 0); self.assertNotIn("tests.test_baseline", fake_loader.loaded)
def test_windows_workflow_crlf_check_uses_if_exit_form(self):
    # if … exit 1: 정상(0건)이면 통과, CRLF면 run 블록 안 위치와 관계없이 실패(`!` 반전은 set -e가 무시)
    # grep -q는 첫 일치에서 끝나 git이 SIGPIPE(141)를 받을 수 있고, pipefail이면 if가 거짓이 되어 CRLF를 놓친다
    self.assertIn('if git ls-files --eol . | grep "w/crlf" >/dev/null; then echo "CRLF 체크아웃 발견" >&2; exit 1; fi', block)
    self.assertNotIn("grep -c", block); self.assertNotIn("grep -q", block); self.assertNotIn("! git ls-files", block)
def test_gitattributes_forces_lf_for_forge_ledger(self):
    self.assertIn("forge-ledger/** text=auto eol=lf", attributes)
```

  YAML은 `tests/test_ci_workflow.py`가 지금 쓰는 정규식 방식(`_extract_job_blocks`, `:24-40`)을 그대로 쓰고, 워크플로 파일은 위 단언에 맞는 들여쓰기(작업 이름 `windows`, 2칸 단위, 행렬 목록은 한 줄)로 쓴다.

- [ ] **Step 2: `ut tests.test_ci_workflow`로 실패를 확인한다.**

- [ ] **Step 3: 워크플로·제외 목록·`.gitattributes`를 만든다.**
  - 워크플로 단계: ① `actions/checkout`(`../.gitea/workflows/pr-check.yml`과 같은 SHA `3d3c42e5aac5ba805825da76410c181273ba90b1`) ② `actions/setup-python`(태그의 커밋 SHA로 고정. `git ls-remote https://github.com/actions/setup-python 'refs/tags/v5*'`로 찾고 주석에 태그를 적는다) ③ `if git ls-files --eol . | grep "w/crlf" >/dev/null; then echo "CRLF 체크아웃 발견" >&2; exit 1; fi`(`grep -c`는 0건일 때 종료 1이라 `-eo pipefail`에서 정상일 때 실패하고, `!`로 반전한 명령의 실패에는 `set -e`가 멈추지 않아 run 블록 마지막 줄이 아니면 CRLF가 있어도 통과한다. `if … exit 1`은 위치와 관계없이 CRLF일 때만 실패한다. `grep -q`는 첫 일치에서 끝나 `git`이 SIGPIPE를 받을 수 있고 `pipefail`이면 파이프가 실패해 `if`가 거짓, 곧 CRLF를 놓치므로 입력을 끝까지 읽는 `>/dev/null` 형식을 쓴다) ④ `python ci/windows_tests.py` ⑤ `python ci/install_smoke.py --root plugins/forge-ledger --python python`. 작업 수준 `defaults.run`에 `shell: bash`와 `working-directory: forge-ledger`를 둬 ③~⑤가 모두 `forge-ledger/`에서 돈다(단계마다 셸이 새로 뜬다). `permissions: contents: read`.
  - `EXCLUDED` 초안: `tests.test_baseline`(동결: `time.tzset` Unix 전용, 하위 프로세스 환경에 `SYSTEMROOT` 없음). 다른 동결 시험은 작업 15에서 실패하면 이유와 함께 더한다(W12).
  - `../.gitattributes`에 `forge-ledger/** text=auto eol=lf`. 확인: `git ls-files --eol forge-ledger | grep -v 'i/lf\|i/none'`가 빈 출력, `git add --renormalize forge-ledger && git status --short`에 변화 없음.
  - `ci/run-checks.sh` lint: `"$CI_VENV_DIR/py39/bin/mypy" --platform win32` 한 줄 추가, actionlint 대상에 `"$toplevel/.github/workflows/"*.yml`을 더한다. 이 파일은 이미지 입력(`ci/inputs_hash.py:15-25`: `ci/Dockerfile`·`ci/image/`)이 아니라 이미지 재빌드가 필요 없다.
- [ ] **Step 4: 시험의 POSIX 가정을 정리한다(부록 A의 T행).** `posix_only`: `time.tzset`(`tests/test_dashboard.py:236-252`, `tests/test_migrate_apply_plane.py:1013-1020`), `os.mkfifo`(`tests/test_profiles.py:288`, `tests/test_work.py:750`), `os.geteuid` 장식자(`tests/test_work.py:690` → `posix_only`와 `hasattr` 검사로; 모듈 import 실패 해소), `chmod` 권한 거부 시험(`tests/test_work.py:699`, `tests/test_ratelimit.py:153-165`), `select` 파이프(`tests/test_dashboard.py:460` → 한 줄 읽기를 스레드+시간 제한으로 바꿔 공통으로 둔다), `tests/test_ci_scripts.py`의 shebang 가짜 실행 파일 클래스. 하위 프로세스 환경을 `PATH`만으로 좁히는 곳(`tests/test_hooks.py:48`, `tests/test_dashboard.py:454`)은 `child_env`로. `HOME`만 바꾸는 시험 15개 파일은 `platform_support.home_env(tmp)`로 `USERPROFILE`·`APPDATA`·`LOCALAPPDATA`도 같은 임시 폴더 아래로 지정한다(6.10). `HOME/.config/forge-ledger/profiles.yml`에 프로필을 두고 기본 위치로 찾게 하는 시험은 `FORGE_LEDGER_PROFILES_FILE`로 같은 경로를 명시한다(Linux 결과는 같다). 다만 CLI 수준에서 POSIX 기본 위치(`HOME/.config/forge-ledger/profiles.yml`)를 끝에서 끝까지 찾는 시험 하나(`tests/test_profile_cli.py`의 `test_profile_show_finds_default_posix_location`, 없으면 새로 만든다)는 변수 없이 두고 `posix_only`를 붙인다. 인코딩 없는 시험의 `read_text`·`write_text`·`subprocess(text=True)`에 `encoding="utf-8"`을 준다(`fe8b26c` 기준 약 100곳, `P5`·`P6`과 같은 점검을 `tests/`에 한 번 돌려 0이 되게). 심볼릭 링크 시험은 그대로 둔다(작업 15에서 실패하면 `posix_only`). `KNOWN`에서 남은 `T1`을 뺀다.

- [ ] **Step 5: 전체 시험·`ut tests.test_ci_workflow`·G를 돌리고 커밋한다.** `bash scripts/ci-local.sh lint`에서 `mypy --platform win32`와 actionlint가 통과해야 한다. 이때부터 G의 `mypy_win32`는 lint가 대신한다. 메시지 `ci(windows): GitHub Actions Windows 작업과 시험 정리`.

### Task 14: 안내 문서와 0.4.0 (D87, 8절)

**Files:**
- Create: `P/docs/windows.md`
- Modify: `P/docs/profiles.md`, `P/docs/gitlab.md`(버전 문구), `../README.md:39-49`, `P/.claude-plugin/plugin.json`(`version`), `../.claude-plugin/marketplace.json`(forge-ledger 항목 `version`), `tests/test_skill.py:96`, `tests/test_platform_guard.py`
- Test: `tests/test_skill.py`, `tests/test_platform_guard.py`, 전체

**Interfaces:**
- Consumes: 모든 앞 작업의 문구(래퍼 실패 문구, 권한 경고, `sh` 없음 오류, PreToolUse 점검 경고)
- Produces: 없음

- [ ] **Step 1: 시험을 쓴다.** `tests/test_skill.py`: `plugin_version == "0.4.0"`과 마켓플레이스 일치, `docs/windows.md`에 설계 8절 위치 표 세 행, `CLAUDE_CODE_GIT_BASH_PATH`, `FORGE_LEDGER_PYTHON`, `C:/Users/<사용자>`, "Bash 도구", PowerShell 도구로 쓴 `.ledger/` 파일은 검사하지 않는다는 한계(6.9절)가 있는지. `tests/test_platform_guard.py`: `self.assertEqual(KNOWN, {})`(작업 7에서 `stop.py`의 Linux 안내문을 `oscompat`으로 옮겼으므로 `P9`도 0이다).

- [ ] **Step 2: `ut tests.test_skill tests.test_platform_guard`로 실패를 확인한다.**

- [ ] **Step 3: 문서와 버전을 바꾼다.** `windows.md` 내용은 설계 8절 그대로(설치 전제, Git Bash 경로, 여러 Python, 위치 표, 위치 바꾸기 예, 권한, Bash 도구). 최소 Claude Code 버전(v2.1.295, `onFailure`)을 적는다. 작업 7에서 `onFailure`를 뺐다면 그 이유도 적는다. `README.md`의 forge-ledger 절에 Windows 안내 링크 한 줄. 버전 올리기는 `bc6a03b`와 같은 다섯 파일 방식.

- [ ] **Step 4: 마지막 확인을 돌린다.**

```bash
PYTHONDONTWRITEBYTECODE=1 python3.9 -m unittest discover -s tests -t .      # OK
git diff --quiet e98a655 -- tests/test_baseline.py tests/baseline_clock.py tests/baseline
git diff --quiet e9eb72b -- tests/fixtures/plane_real/
git diff --quiet 3ce6a3e -- tests/test_unmatched_baseline.py
python3 ci/scan_exposure.py --range fe8b26c..HEAD                           # 노출 없음, 종료 0
timeout 3000 bash scripts/ci-local.sh all                                    # 7/7 통과
```

- [ ] **Step 5: 커밋한다.** 메시지 `chore(release): forge-ledger 0.4.0 — Windows 네이티브(방식 A)`. 보고에 HEAD 해시와 7/7 결과를 남긴다. **0.4.0은 아직 완료가 아니다**(작업 15).

### Task 15: [메인 실행·사용자 push 요청 대기] GitHub Actions Windows 작업 결과를 확인한다

구현 서브는 하지 않는다. 메인이 사용자에게 요청한다.

- [ ] **Step 1 (1차, 권장): 작업 13 커밋 직후** 그 커밋 해시로 사용자에게 "`feat/windows-native-a`를 GitHub에 push해 달라"고 요청하고 기다린다. Windows 전용 시험이 처음 도는 시점이라 실패를 일찍 본다. 결과를 받으면 실패한 행렬 칸·시험 이름·오류를 정리한다. 동결 시험의 실패는 `ci/windows_tests.py`의 `EXCLUDED`에 이유와 함께 더하고(W12, 파일은 고치지 않음), 그 밖의 실패는 원인 작업의 파일을 고치는 수정 커밋으로 처리한다(서브 세션 하나, 공통 확인 G). 수정이 끝나면 작업 14로 간다.
- [ ] **Step 2 (2차, 필수): 작업 14 커밋(0.4.0) 뒤** Gitea CI까지 통과한 HEAD 해시로 다시 push를 요청한다. 행렬 5칸이 모두 통과하면 0.4.0 완료로 보고한다. 실패하면 Step 1과 같이 고치고 새 HEAD로 push를 다시 요청한다. 계획상 고치기는 두 번까지 잡고, 세 번째에도 실패하면 사용자와 범위를 다시 정한다.
- [ ] **Step 3:** 확인한 W 항목(W6·W7·W8·W9·W12, CI 쪽)의 결과를 설계 10절 표 옆 보고에 적는다.

### Task 16: [사용자 PC] Windows 11에서 실제 세션을 점검한다 (7.3절)

사용자가 직접 한다. 준비와 11개 항목은 설계 7.3절 그대로이고, 그 앞에 한 항목을 더한다.

- [ ] **Step 0:** `claude --version`이 v2.1.295 이상인지 확인한다(`onFailure`, F9·W13). 미만이면 업데이트하거나, 작업 7에서 `onFailure`를 남겼다면 그 버전에서 플러그인이 로드되는지(`/plugin` 목록, `claude --debug`의 훅 등록) 먼저 본다.
- [ ] **Step 1~11:** 설계 7.3절 1~11. 결과(기대와 다르면 화면과 토큰을 가린 `claude --debug` 기록)를 메인에게 준다. W1·W2·W3·W4·W5·W9·W10·W11은 여기서만 확인된다.

---

## 부록 A. POSIX 전용 API 전수 점검 결과 (`fe8b26c`)

범위: `P/`(ledger·hooks·scripts·commands·skills·docs), `tests/`, `ci/`, `scripts/`. 방법: 아래 이름을 grep하고 해당 줄을 읽었다. `fcntl`, `os.O_NONBLOCK`, `os.mkfifo`, `os.getuid`/`geteuid`/`getgid`, `pwd`/`grp`, `signal.`, `start_new_session`, `preexec_fn`, `os.setsid`/`killpg`/`fork`, `/dev/`·`/tmp` 문자열, `os.chmod`·모드 인자·`mkstemp`, `python3`, `shell=True`·`sh -c`, `os.sep`·`split("/")`, `time.tzset`, `select`, 심볼릭 링크, `os.open`, 문자 모드 쓰기, `text=True`, `os.replace`, `HOME`·`expanduser`, 경로 문자열 비교.

"설계" 열: ○ = 설계서 6절·6.10절에 있음, **★ = 설계서에 없던 것**, △ = 설계서에 있으나 줄 번호·범위가 달라졌음. "가드" 열: 작업 1의 규칙 ID(없으면 가드 대상 아님).

### A.1 플러그인 코드 (`P/`)

| 위치 | 내용 | 작업 | 설계 | 가드 |
|---|---|---|---|---|
| `L/worklog.py:5,110,120` | `import fcntl`, `flock` | 2 | ○ | P1 |
| `L/hubstore.py:125,129` | `fcntl.flock` | 2 | ○ | P1 |
| `L/hubsync.py:802,808` | `fcntl.flock` 비대기 | 2 | ○ | P1 |
| `L/ratelimit.py:73-78,128,182` | `fcntl`, `ImportError` 대체 | 2 | ○ | P1 |
| `L/profiles.py:61`, `L/settings.py:190` | `os.O_NONBLOCK` | 3 | ○ | P2 |
| `L/worklog.py:108,117,130,179`, `L/hubstore.py:127,141,476`, `L/hubsync.py:805,844`, `L/ratelimit.py:87,127`, `L/profiles.py:61`, `L/settings.py:190` | `os.open`에 `O_BINARY` 없음(13곳) | 2(잠금 파일)·3 | ○ | P4 |
| `L/worklog.py:181`, `L/hubstore.py:478`, `L/hubsync.py:845`, `L/ratelimit.py:114` | `fdopen("w")`에 `newline` 없음 | 3 | ○ | P5 |
| `L/records.py:57`, `L/migrate_apply.py:115` | `write_text`(CRLF 번역) | 3 | ○ | P5 |
| `P/hooks/session_start.py:210` | 환경 파일 `open("a")` | 3 | ○ | P5 |
| `L/history.py:56,60,63`, `L/config.py:250` | `write_text`·`open("a")`, D96 대상 | 4 | ○ | P5 |
| `L/facts.py:114,122,141` | 바이트 쓰기, 새 행을 LF로 더함(D96) | 4 | ○ | — |
| `L/migrate_apply.py:134,186-202` | 바이트 비교·sha(D96) | 4 | ○ | — |
| **(전체)** | **`Path.write_text(newline=)`가 3.10부터라 3.9에서 쓸 수 없음** → `write_text_lf` 도입 | 3·4 | ★ | P5 |
| `L/profiles.py:17-38`, `L/ratelimit.py:151-161`, `L/migrate.py:173-195`, `L/settings.py:100-106` | `HOME`·XDG·`expanduser` | 5 | ○ | — |
| `L/profiles.py:250` | 선택자 `path`의 `is_absolute()`·`~/` | 5 | ★ | — |
| `L/cli.py:53,56,84,89,168,272,284,297,353,373,379` | 경로 인자 | 6 | △ | — |
| `L/hubcli.py:74-80,139,173-196` | `sync --repo` 경로 인자, 등록 목록 비교 | 6 | ★ | — |
| `L/logcli.py:91,116-117` | `log add --repo`는 **이름표**라 변환하지 않음(설계 6.3은 경로 인자로 적음) | 6(제외) | ★ | — |
| `P/hooks/session_start.py:124,179-181,224`, `P/hooks/stop.py:73` | `CLAUDE_PROJECT_DIR`, 등록 목록 문자열 비교 | 6 | ○ | — |
| `L/hubstore.py:307-308` | `find_repo_by_path` 문자열 비교(설계는 `:455-480`) | 6 | △ | — |
| `L/hubsync.py:390,456` | `local_paths` 문자열 비교 | 6 | ★ | — |
| `L/settings.py:88-93,113`, `L/hubsync.py:43,147,432` | 드라이브 문자 원격을 scp 형식으로 읽음(nt에서만 호출부에서 "원격 아님") | 6 | ○ | — |
| `L/migrate.py:430-441` | resource 경로: 이미 `\\`·드라이브를 거부하고 `resolve` 비교 | 없음(확인만) | ★ | — |
| `P/hooks/hooks.json:8,19,29` | `python3` | 7 | ○ | P9 |
| `P/commands/*.md` 8줄, `P/skills/*/SKILL.md` 11줄, `P/docs/gitlab.md:27,61-63`, `P/docs/profiles.md:51` | `python3`(합계 24줄, 설계와 같음) | 7 | ○ | P9 |
| `P/hooks/stop.py:62` | 안내문 `python3`(Linux 문자열은 `oscompat.ledger_command`로 옮김) | 7 | ○ | P9 |
| `P/hooks/*.py:1`, `P/scripts/ledger.py:1` | shebang `#!/usr/bin/env python3`(주석, 실행에 쓰지 않음) | 없음 | ★ | — |
| `P/hooks/pre_tool_use.py:83`, `P/hooks/stop.py:71`, 출력 전체 | 표준 입출력 인코딩 | 8 | ○ | — |
| `L/settings.py:52`, `L/cli.py:151`, `L/flows.py:83`, `L/migrate_apply.py:159` | `text=True`에 `encoding` 없음(설계 줄 48·150·79·155) | 8 | △ | P6 |
| `P/hooks/session_start.py:195` | `start_new_session` | 9 | ○ | P3 |
| `L/cli.py:162` | `["sh", "-c", …]` | 9 | ○ | P3 |
| `L/dashboard.py:173,215` | `SO_REUSEADDR`, 시간 제한 없는 `wait()` | 9 | ○ | — |
| `L/ratelimit.py:117`, `L/hubstore.py:480`, `L/migrate_apply.py:116`, `L/worklog.py:183` | `os.replace` | 10 | ○ | P8 |
| `L/hubstore.py:175-176,190` | DB·`-wal`·`-shm`·`hub-worklog.json` 삭제 | 10 | ○ | — |
| `L/ratelimit.py:86,93,112,116`, `L/hubstore.py:119`, `L/hubsync.py:804,842`, `L/worklog.py:102` 및 위 `os.open` 0o600 | 모드 인자·`mkstemp`·`chmod` | 2(잠금 파일 열기 5곳: `worklog:108,117`, `hubstore:127`, `hubsync:805`, `ratelimit:127`)·11(나머지) | ○ | P7 |
| `L/hubstore.py:155-164` | SQLite `-wal`·`-shm`(폴더 상속에만 기댐) | 11 | ○(W8 한계 → 메인 판단으로 해결) | — |
| `L/hubstore.py:136-145` | `_create_private_file`이 `O_EXCL`이라 기존 `hub.db`의 넓은 ACL이 남음 | 11 | ★ | — |
| (`mypy --platform win32`) | `fcntl` `attr-defined` 12건(`L/worklog.py:110,120`, `L/ratelimit.py:77,78`, `L/hubstore.py:129`, `L/hubsync.py:808`) | 2 | ★ | — |
| **`L/secrets.py:15`** | **홈 경로 탐지 정규식의 드라이브 문자 대안은 백슬래시 `Users` 형식만 잡는다. F5의 슬래시 형식은 이름이 단어 문자로 시작하면 macOS 대안 `/Users/\w`가 잡지만, 이름이 없거나 `.` 등으로 시작하면 놓친다** | 6(결정 A, PMT D36) | ★ | — |

### A.2 시험·CI (`tests/`, `ci/`, `scripts/`)

| 위치 | 내용 | 작업 | 설계 | 가드 |
|---|---|---|---|---|
| `tests/test_logcli.py:3,114,124` | `fcntl` 직접 | 2 | ○ | T1 |
| `tests/test_profile_cli.py:191,283,306,350,404` | `patch("fcntl.flock")` | 2 | ○ | — |
| `tests/test_logcli.py:123,127` | 모드 단언 | 2 | ○ | T1 |
| `tests/test_hubstore.py:49-50,113-161,224,233,401-409`, `tests/test_ratelimit.py:100-115`, `tests/test_worklog.py:89-93` | 모드 단언 | 11 | ○ | T1 |
| `tests/test_hubsync.py:1575-1576` | 모드 단언 | 11 | ★ | T1 |
| `tests/test_ratelimit.py:153-165` | `chmod(0o500)` 읽기 전용 폴더 시험 | 13 | ★ | T1 |
| `tests/test_work.py:690,699-700` | `os.geteuid()` 장식자(import 실패), `chmod(0)` | 13 | ○(chmod는 ★) | T1 |
| `tests/test_profiles.py:288`, `tests/test_work.py:750` | `os.mkfifo` | 13 | ○ | T1 |
| `tests/test_dashboard.py:236-252` | `time.tzset` | 13 | ○ | T1 |
| `tests/test_migrate_apply_plane.py:1013-1020` | `time.tzset` | 13 | ★ | T1 |
| `tests/test_dashboard.py:460` | 파이프에 `select.select`(Windows는 소켓만) | 13 | ★ | T1 |
| `tests/test_dashboard.py:454`, `tests/test_hooks.py:48` | 하위 프로세스 환경을 `PATH`만으로 | 13 | ★(일반 규칙만 있었음) | — |
| `ci/install_smoke.py:29-38` | 환경 `PATH`만, `encoding` 없음(필수 변수 목록 상수는 1, `_run` 변경은 8) | 1·8 | ○ | P6 |
| `tests/test_hooks.py:770` | `sh -c`로 환경 파일 읽기(Git Bash `sh`로 돎) | 13(확인만) | ○ | — |
| `tests/test_hooks.py:990-1003` | `start_new_session` 키워드 단언 | 9 | ★ | — |
| `tests/test_ci_scripts.py:122-165,293-350` | shebang 가짜 실행 파일, `bash` 실행(Linux CI 스크립트 시험) | 13 | ★ | — |
| `tests/test_profiles.py:70,281`, `tests/test_work.py:714,733,764`, `tests/test_repo_settings.py:208,262`, `tests/test_logcli.py:85`, `tests/test_profile_match.py:42`, `tests/test_migrate.py:427`, `tests/test_migrate_apply_git.py:243`, `tests/test_scan_exposure.py:162`, `tests/test_profile_cli.py:698` | 심볼릭 링크 생성(Windows는 권한 필요. GitHub 러너는 관리자라 될 것으로 [추론]) | 15에서 판정 | ★ | — |
| `tests/*.py` 약 100곳 | `read_text`·`write_text`·`text=True`에 `encoding` 없음(설계는 57곳) | 13 | △ | — |
| `HOME`만 바꾸는 시험 15개 파일(72곳) | `USERPROFILE`·`APPDATA`·`LOCALAPPDATA` 미지정 | 13 | ○ | — |
| `tests/test_baseline.py:184,195,215,624` | 동결: `tzset`, `start_new_session` | 13(`EXCLUDED`) | ○ | 제외 |
| `scripts/dev-check.sh:7`, `scripts/dev-setup.sh:5`, `ci/run-checks.sh` | `python3`·`python3.9`(Linux 개발·CI 전용) | 없음 | ★ | — |

합계: 플러그인 39행, 시험·CI 21행. 그중 설계서에 없던 것(★)은 20행(플러그인 10, 시험·CI 10). △(설계서에 있으나 줄·범위가 달라짐)는 따로 세지 않았다.

## 부록 B. 설계서와 다르게 정한 것

1. `log add --repo`(`L/logcli.py:91`)는 경로가 아니라 저장소 이름표라 D98 변환 대상에서 뺐다(설계 6.3은 경로 인자로 적었다). 변환하면 `/`로 시작하는 이름표가 바뀐다. 전역 `--repo`와 `dest`가 같아, `args.command == "log"`일 때 변환하지 않는 방식으로 뺀다(작업 6). 계획 승인(PMT D36)으로 사용자 승인. 설계서는 고치지 않는다.
2. D97 자기 점검을 하위 프로세스 없이 SessionStart 안에서 한다. SessionStart가 이미 같은 래퍼와 Python으로 돌고 있으므로 래퍼 단계는 확인된 셈이다. 하위 프로세스를 띄우면 모든 세션 시작마다 Python을 한 번 더 띄워 Linux 훅 지연이 는다. 동결 기준값 시험(`tests/test_baseline.py:212-219`)의 `spawn`은 `start_new_session`이 없는 호출을 진짜 `Popen`으로 넘기므로 그 시험과 부딪히지는 않는다. 문제는 지연뿐이다. 계획 승인(PMT D36)으로 사용자 승인. 설계서는 고치지 않는다.
3. DB 본체·`-wal`·`-shm`에 본인 전용 DACL을 매 연결마다 적용한다(메인 판단, 설계 W8 한계의 해결). SQLite가 마지막 연결을 닫으면 `-wal`·`-shm`을 지우고 다시 만들기 때문이다. 본체를 넣은 이유는 작업 11에 적었다(기존 `hub.db`).
4. Windows 작업에 `if: github.server_url == 'https://github.com'`를 더했다. 설계 7.1의 [추론](Gitea는 `.gitea/workflows`만 읽음)은 공식 문서로 [검증]으로 올렸다. 이 조건은 관리자 설정이 다를 때를 위한 두 번째 방어다.
5. 플랫폼 판정을 함수 인자(`nt`)로 주입하지 않고, 호출 시점에 `oscompat.IS_NT`를 읽는다. 시험은 이 값을 패치한다(메인 결정, Global Constraints). 설계 11절은 이 방식을 구현자에게 맡겼다.
6. `oscompat`(`IS_NT`, `BINARY_FLAG`)을 작업 3이 아니라 작업 2에서 만든다. 잠금 파일이 처음부터 `BINARY_FLAG`를 쓰게 하고, `mypy --platform win32`를 작업 2부터 0으로 유지하기 위해서다.
7. 홈 경로 탐지가 운영체제와 관계없이 드라이브 문자 뒤 슬래시 형식도 잡는다(작업 6 Step 4a~4c). 이것은 D86(Linux 불변)의 예외다. Linux에서도 이 형식이 든 글은 차단된다. `<`로 시작하는 자리표시는 잡지 않는다. 계획 승인(PMT D36)으로 사용자 승인. 설계서는 고치지 않는다.

## 부록 C. 사용자만 답할 수 있는 질문

남은 질문 없음.

결정: A(PMT D36). 이전 질문 1은 `L/secrets.py:15` 홈 경로 탐지에 드라이브 문자 뒤 슬래시 형식을 더할지였다. 사용자가 답하지 않아 메인이 추천 A를 적용했다. 사용자가 바꾸면 되돌린다. 담당은 작업 6이다.

해결된 것: D96 줄바꿈 규칙을 플랫폼 분기 없이 두는 것(설계 12절)은 사용자가 승인했다(설계 승인, PMT D35). 작업 4가 이대로 구현한다.
