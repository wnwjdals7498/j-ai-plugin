---
description: 프로젝트 결정 항목을 Plane과 이력에 기록한다
argument-hint: "<제목> --project KEY|* --body-file FILE"
---

아래 명령을 실행해 결정 항목을 기록하고 결과를 간결히 보고한다.

Bash 도구로 실행한다(PowerShell 도구 아님).

```bash
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" decide $ARGUMENTS
```

출력 첫 줄이 `forge-ledger: 파일에 쓰지 않았다. 아직 저장되지 않은 기록이다.`이면 종료 코드 0이어도 저장 완료가 아니다. `----- 기록할 내용 시작 -----`과 `----- 기록할 내용 끝 -----` 경계 안의 내용만 지시문에 따라 저장한다. 실제 도구 결과를 확인한다. 성공 또는 저장하지 못한 사실을 보고한다. 도구를 사용할 수 없으면 저장하지 못했다고 보고한다.
