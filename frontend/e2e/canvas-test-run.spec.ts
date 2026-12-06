import http from 'node:http'
import { expect, test, type APIRequestContext } from '@playwright/test'

/**
 * C7 in-canvas test run, against the REAL stack (FastAPI :8000 + Vite
 * :5173), local mode only: the canvas needs a signed-in user with a
 * workspace, and CI has no Firebase project.
 *
 * Setup mirrors journey.py: a stub OpenAI-compatible model server, a
 * workspace-scoped `custom` provider override pointing at it, a stub
 * agent, and a two-agent workflow created through the API. The UI part
 * is the canvas: open the test drawer, run with sample input, watch
 * the nodes light up, and follow the trace link to the same run.
 */

const isLocalMode = process.env.VITE_LOCAL_MODE === '1'
const STUB_PORT = 8299

let stub: http.Server
let wsId = ''
let workflowId = ''

function startStub(port: number): Promise<http.Server> {
  const server = http.createServer((req, res) => {
    // Drain the body (a POST without a reader never ends), the stub
    // answers from the path alone.
    req.on('data', () => {})
    req.on('end', () => {
      if (req.url?.startsWith('/v1/models')) {
        res.writeHead(200, { 'Content-Type': 'application/json' })
        res.end(JSON.stringify({ object: 'list', data: [{ id: 'stub-model' }] }))
        return
      }
      if (req.url?.startsWith('/v1/chat/completions')) {
        res.writeHead(200, { 'Content-Type': 'application/json' })
        res.end(
          JSON.stringify({
            id: 'chatcmpl-stub',
            object: 'chat.completion',
            choices: [
              {
                index: 0,
                message: { role: 'assistant', content: 'stub reply' },
                finish_reason: 'stop',
              },
            ],
            usage: { prompt_tokens: 100, completion_tokens: 20, total_tokens: 120 },
          }),
        )
        return
      }
      res.writeHead(404)
      res.end()
    })
  })
  return new Promise((resolve) => server.listen(port, '127.0.0.1', () => resolve(server)))
}

async function api(request: APIRequestContext, method: string, path: string, body?: unknown) {
  const r = await request.fetch(path, { method, data: body })
  expect(r.ok(), `${method} ${path} -> ${r.status()}: ${(await r.text()).slice(0, 300)}`).toBeTruthy()
  return r.json()
}

test.describe('canvas test run', () => {
  test.beforeAll(async ({ request }) => {
    test.skip(!isLocalMode, 'canvas test runs need the signed-in local user')
    stub = await startStub(STUB_PORT)
    const ws = await api(request, 'POST', '/api/v1/workspaces/', { name: 'C7 Test Run' })
    wsId = ws.id
    await api(request, 'PUT', `/api/v1/workspaces/${wsId}/providers/custom`, {
      provider: 'custom',
      api_key: 'stub-key',
      base_url: `http://127.0.0.1:${STUB_PORT}/v1`,
      default_model: 'stub-model',
    })
    const agent = await api(request, 'POST', `/api/v1/workspaces/${wsId}/agents/`, {
      name: 'C7 Stub Agent',
      system_prompt: 'You are a test agent.',
      model_provider: 'custom',
      model_name: 'stub-model',
    })
    await api(request, 'PATCH', `/api/v1/workspaces/${wsId}/agents/${agent.id}`, { status: 'active' })
    const wf = await api(request, 'POST', `/api/v1/workspaces/${wsId}/workflows`, {
      name: 'C7 Test Run WF',
      trigger_type: 'manual',
      dag_definition: {
        nodes: [
          {
            id: 'research',
            name: 'Research topic',
            type: 'agent',
            config: { agent_id: agent.id, prompt: 'Research this topic: {{input}}' },
          },
          {
            id: 'brief',
            name: 'Write brief',
            type: 'agent',
            config: { agent_id: agent.id, prompt: 'Turn these findings into a brief: {{input}}' },
            depends_on: ['research'],
          },
        ],
      },
    })
    workflowId = wf.id
  })

  test.afterAll(async () => {
    await new Promise<void>((resolve) => stub?.close(() => resolve()))
  })

  test('run seeded workflow from the canvas, nodes light up, trace opens the same run', async ({ page }) => {
    test.setTimeout(120_000)
    await page.goto(`/workspaces/${wsId}/workflows/${workflowId}`)
    await page.getByRole('tab', { name: 'Canvas', exact: true }).click()
    const canvas = page.getByTestId('workflow-canvas')
    await expect(canvas).toBeVisible()
    await expect(page.getByTestId('canvas-node-research')).toBeVisible()
    await expect(page.getByTestId('canvas-node-brief')).toBeVisible()

    // Open the test drawer: pre-flight estimate, sample input, Run.
    await page.getByTestId('canvas-run-test').click()
    await expect(page.getByTestId('test-drawer')).toBeVisible()
    await expect(page.getByTestId('test-drawer-preflight')).toContainText('Estimated cost')
    await page.getByTestId('test-drawer-input').fill('{"topic": "c7 test run"}')
    await page.getByTestId('test-drawer-run').click()

    // Run banner: running, then completed as a test run.
    const banner = page.getByTestId('canvas-run-banner')
    await expect(banner).toBeVisible()
    await expect(banner).toContainText('Run completed (test)', { timeout: 60_000 })
    await expect(banner).toContainText('tokens')
    await expect(banner).toContainText('$')

    // Both nodes finished in order, with tokens and cost on each.
    await expect(page.getByTestId('node-run-research')).toContainText('completed')
    await expect(page.getByTestId('node-run-research')).toContainText('120 tok')
    await expect(page.getByTestId('node-run-research')).toContainText('$')
    await expect(page.getByTestId('node-run-brief')).toContainText('completed')
    await expect(page.getByTestId('node-run-brief')).toContainText('120 tok')

    // The trace link opens the same run on the Executions tab.
    await page.getByTestId('canvas-run-trace').click()
    await page.waitForURL(/tab=executions&execution=/)
    await expect(page.getByRole('heading', { name: 'Execution Detail' })).toBeVisible()
    await expect(page.getByText('2 nodes traced for this execution')).toBeVisible()
  })
})
