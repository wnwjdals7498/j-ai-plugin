---
description: 작업 계획서 생성·조회·갱신·검사를 실행한다
argument-hint: "new <제목> --key KEY | check [--project KEY] | get KEY DOC | put KEY DOC --from FILE"
---

먼저 아래 명령을 실행해 대상 저장소의 프로필을 판정한다. 대상이 현재 저장소와 다르면 `profile show --repo <경로>`로 해당 저장소를 지정한다.

Bash 도구로 실행한다(PowerShell 도구 아님).

```bash
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" profile show
```

종료 코드가 0이 아니거나 저장 방식이 `agent-memory`이면 스킬을 중단한다. 종료 코드가 0이 아니면 안전한 오류를 알리고, `agent-memory`이면 이 스킬이 지원되지 않음을 알린다. 성공하고 저장 방식이 `repo-ledger`일 때만 계속한다.

`ledger-plan` 스킬을 실행한다. 그 절차와 규칙을 따른다.

아래 명령을 실행해 요청된 계획서 작업을 수행하고 결과를 간결히 보고한다.

Bash 도구로 실행한다(PowerShell 도구 아님).

```bash
sh "${CLAUDE_PLUGIN_ROOT}/scripts/py.sh" "${CLAUDE_PLUGIN_ROOT}/scripts/ledger.py" plan $ARGUMENTS
```
