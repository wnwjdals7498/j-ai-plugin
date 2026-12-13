"""Windows 콘솔 상태 조사기(시험용, `test_proc.py`가 띄운다). 창을 만들지 않는 호출만 쓴다.

  chain <결과.json> <플러그인 경로>   자기 콘솔 상태를 적고, hflow.proc로 자식을 띄워 자식의 상태도 적는다
  leaf                                 자기 콘솔 상태를 JSON 한 줄로 낸다
  attach <결과.json> <pid>             자기 콘솔을 놓고 <pid>의 콘솔에 붙어 본다(그 프로세스에 콘솔이 있는지, 창이 있는지)
"""
import ctypes
import json
import sys


def state():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetConsoleWindow.restype = ctypes.c_void_p
    ids = (ctypes.c_uint * 64)()
    return {'console_procs': kernel.GetConsoleProcessList(ids, 64), 'hwnd': kernel.GetConsoleWindow() or 0}


def main(argv):
    mode = argv[1]
    if mode == 'leaf':
        print(json.dumps(state()))
    elif mode == 'chain':
        sys.path.insert(0, argv[3])
        from hflow import proc
        own = state()
        done = proc.run([sys.executable, __file__, 'leaf'], capture_output=True, timeout=60)
        with open(argv[2], 'w', encoding='utf-8') as out:
            json.dump({'self': own, 'child': json.loads(done.stdout.decode('utf-8'))}, out)
    elif mode == 'attach':
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.FreeConsole()
        attached = bool(kernel.AttachConsole(int(argv[3])))
        error = ctypes.get_last_error()
        result = {'attached': attached, 'error': 0 if attached else error}
        if attached:
            result.update(state())
            kernel.FreeConsole()
        with open(argv[2], 'w', encoding='utf-8') as out:
            json.dump(result, out)


if __name__ == '__main__':
    main(sys.argv)
