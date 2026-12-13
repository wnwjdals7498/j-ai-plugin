---
description: 제어 데몬을 시작·중지하거나 상태를 본다(start|stop|status|run-once)
argument-hint: "start|stop|status|run-once [옵션]"
---

제어 데몬은 저장소 하나에 하나만 뜬다. 데몬이 배정·리스·병합 관문·재시도·메인 호출을 맡는다(설계서 v3.0).

```bash
hflow daemon $ARGUMENTS
```

- `start`: 백그라운드로 시작한다. 시작 전에 `hflow guard check claude`로 L1 보안 훅이 시작되는지 점검하면 안전하다(데몬도 서브를 띄울 때마다 점검한다).
- `stop`: 살아 있는 세션을 끝내고 멈춘다. 진행 중이던 작업은 다음 `start`에서 회수된다.
- `status`: 데몬·큐·세션 현황.
- `run-once`: 이 터미널에서 지금 할 수 있는 일이 없어질 때까지 한 번 돌린다(진단용).
- 데몬이 안 뜨거나 이상하면 큐 폴더의 `daemon.log`와 `hflow status`의 "데몬 오류"를 본다.
