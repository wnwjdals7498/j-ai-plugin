---
description: 주간 모델 카탈로그 갱신 절차를 실행한다(등급표 조사 → catalog.json 갱신)
argument-hint: "[--dry-run]"
---

`herdr-flow-main` 스킬의 `references/rules.md` 3절 "모델 카탈로그(주 1회)"를 그대로 따른다. 카탈로그가 168시간 넘게 갱신되지 않으면 모델 선택(`hflow crew pick`)과 데몬의 서브 배정이 멈추므로, 이 명령으로 갱신한다.

1. 변경 후보를 먼저 본다.

```bash
hflow crew refresh --dry-run
```

2. `untiered`(등급 없는 새 모델)·`missing`(사라진 모델)이 있으면 공식 출처로 등급을 조사한 뒤 `~/.config/herdr-crew/tiers.json`을 `tiers.json.bak-<날짜>`로 백업하고 수정한다(조사는 `rules.md`대로 서브에게 맡긴다).
3. 갱신을 반영한다.

```bash
hflow crew refresh
```

`$ARGUMENTS`에 `--dry-run`이 있으면 1번까지만 하고 결과를 보고한다.
