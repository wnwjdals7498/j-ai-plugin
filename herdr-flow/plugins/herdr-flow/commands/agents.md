---
description: herdr 서브로 쓸 에이전트를 보고 켜고 끈다(목록을 보여 주고 고르게 한 뒤 반영)
argument-hint: "[enable|disable <이름>...]"
---

`$ARGUMENTS`에 `enable`이나 `disable`과 이름이 있으면 아래 명령으로 바로 반영하고, 인자 없이 한 번 더 실행해 바뀐 목록을 보고한다.

```bash
hflow crew agents $ARGUMENTS
```

인자가 없으면:

1. 위 명령으로 목록을 보고, 에이전트마다 설치 여부(`installed`)·herdr 기동 가능 여부(`herdr`)·사용/미사용(`use`)·사용량(`5h`·`week`)·차단 사유(`blocked`)를 표로 보여 준다.
2. 어떤 에이전트를 끄고 켤지 사용자에게 글로 묻는다(질문 도구는 선택지 수가 제한돼 에이전트를 다 담지 못할 수 있다). **답을 받기 전에는 바꾸지 않는다.**
3. 답대로 `hflow crew agents disable <이름>...`, `hflow crew agents enable <이름>...`를 실행하고 목록을 다시 보여 준다.

설정은 사용자 설정 폴더의 `agents.json`에 저장돼 플러그인·카탈로그 갱신 뒤에도 남는다. 이미 떠 있는 서브는 건드리지 않는다. 자세한 규칙은 `herdr-flow-main` 스킬의 `references/rules.md` 4절이다.
