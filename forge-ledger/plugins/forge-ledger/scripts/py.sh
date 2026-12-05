#!/bin/sh
# 사용법: sh py.sh <python 파일 또는 -c> [인자…] (D88, D98)
# Linux·macOS는 python3를 바로 실행한다. Windows(Git Bash)는 3.9 이상이 실제로 도는 후보를 고른다.
case "$(uname -s)" in
MINGW* | MSYS* | CYGWIN*) ;;
*) exec python3 "$@" ;;
esac

# 표준 입력은 고른 Python의 몫이라 버전 검사에는 넘기지 않는다.
usable() {
    "$@" -c 'import sys; sys.exit(sys.version_info < (3, 9))' </dev/null >/dev/null 2>&1
}

launcher=
if [ -n "${FORGE_LEDGER_PYTHON:-}" ] && usable "$FORGE_LEDGER_PYTHON"; then
    python=$FORGE_LEDGER_PYTHON
elif usable python3; then
    python=python3
elif usable py -3; then
    python=py
    launcher=py
elif usable python; then
    python=python
else
    echo 'forge-ledger: Python 3.9 이상을 찾지 못함. Python을 설치하거나 FORGE_LEDGER_PYTHON에 python.exe 경로를 지정' >&2
    exit 1
fi

# 첫 인자인 파일 경로는 Python이 뜨기 전에 필요하다. 나머지 경로 인자는 Python 쪽에서 바꾼다.
case "${1-}" in
/*)
    if converted=$(cygpath -w "$1"); then
        shift
        set -- "$converted" "$@"
    fi
    ;;
esac

# 자유 문장 인자가 경로로 바뀌지 않게 MSYS 변환을 끈다(D98). 원래 값은 FORGE_LEDGER_SAVED_*에 남긴다.
if [ -n "${MSYS2_ARG_CONV_EXCL+set}" ]; then
    export FORGE_LEDGER_SAVED_MSYS2_ARG_CONV_EXCL="$MSYS2_ARG_CONV_EXCL"
fi
if [ -n "${MSYS_NO_PATHCONV+set}" ]; then
    export FORGE_LEDGER_SAVED_MSYS_NO_PATHCONV="$MSYS_NO_PATHCONV"
fi
export MSYS2_ARG_CONV_EXCL='*' MSYS_NO_PATHCONV=1 FORGE_LEDGER_WRAPPED=1

if [ -n "$launcher" ]; then
    set -- -3 "$@"
fi
exec "$python" "$@"
