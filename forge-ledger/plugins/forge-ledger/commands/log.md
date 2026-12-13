---
description: 작업 일지를 기록한다
argument-hint: "init|add|show|sync [옵션]"
---

아래 명령을 실행하고 결과를 간결히 보고한다.

Bash 도구로 실행한다(PowerShell 도구 아님).

```bash
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" log $ARGUMENTS
```

출력 첫 줄이 `forge-ledger: 파일에 쓰지 않았다. 아직 저장되지 않은 기록이다.`이면 종료 코드 0이어도 저장 완료가 아니다. `----- 기록할 내용 시작 -----`과 `----- 기록할 내용 끝 -----` 경계 안의 내용만 지시문에 따라 저장한다. 실제 도구 결과를 확인한다. 성공 또는 저장하지 못한 사실을 보고한다. 도구를 사용할 수 없으면 저장하지 못했다고 보고한다.

세션 시작의 `작업 일지 미전송 N건`은 로컬 대기 파일만 센다. Plane에 연결하지 않으므로 서버가 응답하지 않아도 뜨고, 전송은 별도 백그라운드 `log sync`가 맡는다. `docs: outline` 전환은 일지에 영향을 주지 않는다(일지는 계속 Plane이나 프로필이 정한 대상으로 간다). 일지에는 IP, 접속 주소, 토큰, 계정, 홈 경로를 넣지 않는다.
