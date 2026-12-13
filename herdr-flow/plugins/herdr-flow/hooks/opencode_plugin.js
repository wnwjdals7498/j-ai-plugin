// herdr-flow:opencode-plugin — `hflow install-hosts --host opencode`가 만든 파일이다. 직접 고치지 않는다.
// OpenCode에는 세션 시작 훅이 없어, 모델 요청의 시스템 문맥에 session_start.py가 낸 안내를 넣는다.
// OpenCode 1은 server(), OpenCode 2는 setup()을 읽는다. OpenCode 패키지는 import하지 않는다.
import { execFileSync } from 'node:child_process'

const PYTHON = __HFLOW_PYTHON__
const SCRIPT = __HFLOW_SCRIPT__

// 여러 클라이언트가 함께 쓰는 서버의 환경 변수는 지금 패널의 것이 아니므로 안내를 넣지 않는다:
// OpenCode 2의 백그라운드 서비스(serve --service)와 직접 띄운 serve. --standalone 서버(serve --stdio)는 클라이언트 환경을 받는다.
function sharedServer(argv) {
  return argv.includes('--service') || (argv.includes('serve') && !argv.includes('--stdio'))
}

function guidance() {
  if (sharedServer(process.argv)) return ''
  try {
    return execFileSync(PYTHON, [SCRIPT, 'opencode'], {
      encoding: 'utf8', timeout: 5000, windowsHide: true, stdio: ['ignore', 'pipe', 'ignore'],
    }).trim()
  } catch {
    return '' // 안내를 못 만들어도 OpenCode는 그대로 쓴다
  }
}

export default {
  id: 'herdr-flow',
  async server() {
    const text = guidance()
    if (!text) return {}
    return {
      'experimental.chat.system.transform': async (_input, output) => {
        output.system.push(text)
      },
    }
  },
  async setup(ctx) {
    const text = guidance()
    if (!text) return
    await ctx.session.hook('context', (event) => {
      event.system.push({ type: 'text', text })
    })
  },
}
