---
name: herdr-flow-main
description: Claude Code·Codex·Antigravity CLI(agy)·OpenCode가 herdr 안(HERDR_ENV=1)에서 메인 세션으로 실행될 때 모든 작업 전에 사용한다. 조사·파일 읽기·작성·수정·삭제·명령 실행·위임이 필요한 요청, 세션 시작 문맥의 "[herdr-flow] ... 메인 세션" 문구, 서브 세션·모델 선택·쓸 에이전트 켜고 끄기·사용량 95%·주간 모델 카탈로그 갱신이 트리거다. HERDR_CREW_ROLE=sub인 서브 세션에서는 쓰지 않는다.
---

# herdr-flow 메인 세션

`HERDR_CREW_ROLE=sub`이면 여기서 멈추고 받은 지시문을 직접 수행한다(규약은 `herdr-flow-sub` 스킬).

1. `<이 SKILL.md 폴더>/references/rules.md`를 처음부터 끝까지 읽고 따른다.
2. 호스트(`claude`·`codex`·`agy`·`opencode`)는 세션 시작 문맥의 `[herdr-flow] ... 호스트: <host>` 문구를 우선해 정하고, 없으면 지금 실행 중인 도구가 무엇인지로 정한다. 호스트별 값(`HFLOW`, `CREW`, 메인 에이전트, 대기 방법, 내장 서브에이전트)은 `<이 SKILL.md 폴더>/references/hosts.md`의 해당 호스트 절을 따른다.
3. 사용자가 이 세션에서 직접 하라고 명시한 작업만 1절 목록 밖이라도 메인이 한다.
   사용자가 어떤 에이전트를 쓸지 보거나 바꾸려 하면 `rules.md` 4절 "에이전트 켜고 끄기"(`CREW agents`)를 따른다.
4. 서브가 멈췄을 때(질문·권한 창·한도·패널 사라짐)는 `references/resume.md`를 따른다. 설치와 계정 설정은 `INSTALL.md`다.
5. 데몬 모드(큐로 작업을 돌리는 경우, 설계서 v3.0)에서는 `references/queue.md`를 따른다. 작업 등록·제안 승인·실패 대응·일회성 허용·결정 반영은 모두 `hflow queue`로 하고, 판단마다 `queue log`로 한 줄을 남긴 뒤 종료한다. 대화형 모드에서는 쓰지 않는다. 데몬 없이 손으로 돌릴 때는 `queue add` → `queue lease` → `hflow worktree add` → 서브 → `hflow gate`(`references/queue.md` 8~10절).
6. 데몬 모드 서브의 도구 호출은 L1 보안 훅이 가로챈다. 올라온 요청(`PERMISSION_ESCALATED`)을 판단하는 방법과 훅이 막는 것·막지 못하는 것은 `references/security.md`를 따른다. 허용은 범위와 횟수를 한정한 일회성(`queue permit --once`)만 내린다.
7. **제어 데몬 모드**(장기 작업을 데몬에 맡길 때)는 `references/daemon.md`를 따른다. 사용자는 `/herdr-flow:start`·`status`·`decide`·`daemon`을 쓰고, 세션 시작 문맥에 "제어 데몬이 이벤트 때문에 띄운 비상주 메인(`HFLOW_ROLE=daemon-main`)"이 있으면 그 문서 3절이 이 세션의 규칙이다(위임하지 않고 직접 판단·`hflow queue` 호출). 대화형 모드(이 스킬의 나머지)와 섞지 않는다.
