/** Browser Pyodide tier: Python runs in the user's own tab (WASM),
 * inside a Web Worker, so the browser sandbox is the boundary. This
 * is a test-run convenience for pure Python: no server, no key, no
 * cost. It is NOT how agent runs execute (those need a server
 * sandbox: Modal, Vercel, E2B, Microsandbox or Docker+gVisor), and
 * code here can only touch what this tab can touch. Network calls
 * from the worker are refused by not exposing fetch/XHR/WebSocket
 * helpers to user code and by the worker having no credentials. */

const PYODIDE_CDN = 'https://cdn.jsdelivr.net/pyodide/v0.27.5/full/'

const WORKER_SOURCE = `
let pyodidePromise = null
async function load() {
  if (!pyodidePromise) {
    importScripts('${PYODIDE_CDN}pyodide.js')
    pyodidePromise = loadPyodide({ indexURL: '${PYODIDE_CDN}' })
  }
  return pyodidePromise
}
self.onmessage = async (event) => {
  const { code, params } = event.data
  try {
    const pyodide = await load()
    pyodide.globals.set('__agentos_code', code)
    pyodide.globals.set('__agentos_params_json', JSON.stringify(params || {}))
    const out = await pyodide.runPythonAsync(\`
import io, json, sys, traceback
params = json.loads(__agentos_params_json)
buf = io.StringIO()
real = sys.stdout
sys.stdout = buf
result = None
error = None
try:
    ns = {"__name__": "__agentos_tool__", "params": params}
    exec(compile(__agentos_code, "<python-tool>", "exec"), ns)
    if callable(ns.get("run")):
        result = ns["run"](params)
    elif "result" in ns:
        result = ns["result"]
except BaseException:
    error = traceback.format_exc(limit=5)
finally:
    sys.stdout = real
json.dumps({"result": result, "stdout": buf.getvalue(), "error": error}, default=str)
\`)
    self.postMessage({ ok: true, payload: JSON.parse(out) })
  } catch (err) {
    self.postMessage({ ok: false, error: String(err && err.message ? err.message : err) })
  }
}
`

export interface BrowserPyodideResult {
  ok: boolean
  provider: 'browser_pyodide'
  result: unknown
  stdout: string
  error: string | null
  capability_limited: true
}

export function runBrowserPyodide(
  code: string,
  params: Record<string, unknown>,
  timeoutMs = 30000,
): Promise<BrowserPyodideResult> {
  return new Promise((resolve) => {
    let worker: Worker
    try {
      worker = new Worker(
        URL.createObjectURL(new Blob([WORKER_SOURCE], { type: 'text/javascript' })),
      )
    } catch (err) {
      resolve({
        ok: false, provider: 'browser_pyodide', result: null, stdout: '',
        error: `Browser worker unavailable: ${String(err)}`, capability_limited: true,
      })
      return
    }
    const timer = setTimeout(() => {
      worker.terminate()
      resolve({
        ok: false, provider: 'browser_pyodide', result: null, stdout: '',
        error: 'Browser Python timed out.', capability_limited: true,
      })
    }, timeoutMs)
    worker.onmessage = (event: MessageEvent) => {
      clearTimeout(timer)
      worker.terminate()
      const data = event.data as { ok: boolean; payload?: { result: unknown; stdout: string; error: string | null }; error?: string }
      if (!data.ok || !data.payload) {
        resolve({
          ok: false, provider: 'browser_pyodide', result: null, stdout: '',
          error: data.error || 'Browser Python failed to load (CDN unreachable?).',
          capability_limited: true,
        })
        return
      }
      resolve({
        ok: !data.payload.error, provider: 'browser_pyodide',
        result: data.payload.result, stdout: data.payload.stdout,
        error: data.payload.error, capability_limited: true,
      })
    }
    worker.onerror = (event) => {
      clearTimeout(timer)
      worker.terminate()
      resolve({
        ok: false, provider: 'browser_pyodide', result: null, stdout: '',
        error: event.message || 'Browser Python worker error.', capability_limited: true,
      })
    }
    worker.postMessage({ code, params })
  })
}
