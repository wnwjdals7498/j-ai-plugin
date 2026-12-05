---
description: PMT 프로젝트를 검토한 뒤 forge-ledger로 이전한다
argument-hint: "<PMT 프로젝트 slug>"
---

먼저 아래 명령을 실행해 대상 저장소의 프로필을 판정한다. 대상이 현재 저장소와 다르면 `profile show --repo <경로>`로 해당 저장소를 지정한다.

Bash 도구로 실행한다(PowerShell 도구 아님).

```bash
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" profile show
```

종료 코드가 0이 아니거나 저장 방식이 `agent-memory`이면 스킬을 중단한다. 종료 코드가 0이 아니면 안전한 오류를 알리고, `agent-memory`이면 이 스킬이 지원되지 않음을 알린다. 성공하고 저장 방식이 `repo-ledger`일 때만 계속한다.

`ledger-migrate` 스킬을 실행한다. 그 절차와 승인·중단 조건을 따른다. `$ARGUMENTS`를 이전할 PMT 프로젝트로 사용한다.

독립 명령 `ledger migrate check <file>`은 `agent-memory`에서도 사용할 수 있다.
