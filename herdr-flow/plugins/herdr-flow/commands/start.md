---
description: 요구 문서를 구역별 PLAN 작업으로 등록하고 제어 데몬을 시작한다(데몬 모드)
argument-hint: "<요구 문서 경로> [--section-chars N] [--no-daemon]"
---

`herdr-flow-main` 스킬의 `references/daemon.md`(데몬 모드)를 따른다. 이 명령은 대화형 모드(상주 메인)가 아니라 장기 작업을 큐와 데몬에 맡길 때만 쓴다.

아래 명령을 실행한다. 문서를 제목 단위 구역으로 나눠 `PLAN` 작업을 등록하고, 데몬이 없으면 백그라운드로 시작한다. 결과(구역 수, 작업 id, 데몬 상태)를 간결히 보고한다.

```bash
hflow start $ARGUMENTS
```

- 이 세션이 문서를 직접 읽거나 분해하지 않는다. 분해는 `PLAN` 서브가 하고, 데몬이 필요할 때 비상주 메인을 부른다.
- 진행은 `/herdr-flow:status`, 사람의 결정이 필요한 일은 `/herdr-flow:decide`로 본다.
