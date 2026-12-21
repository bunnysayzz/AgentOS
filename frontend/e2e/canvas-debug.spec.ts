import http from 'node:http'
import { expect, test, type APIRequestContext } from '@playwright/test'

/**
 * C7 debug flow, against the REAL stack (FastAPI :8000 + Vite :5173),
 * local mode only: the canvas needs a signed-in user with a workspace,
 * and CI has no Firebase project.
 *
 * Setup mirrors journey.py: a stub OpenAI-compatible model server, a
 * workspace-scoped `custom` provider override pointing at it, a stub
 * agent, and a workflow whose agent node points at an agent id that
 * does not exist, so the run fails deterministically. The UI part is
 * the canvas: fail a run, "Debug this run", failed input pinned to the
 * trigger, fix the node, re-run against the original input, then pin
 * the node output and re-run with the pin reused.
 */

const isLocalMode = process.env.VITE_LOCAL_MODE === '1'
const STUB_PORT = 8300
const MISSING_AGENT_ID = '00000000-0000-0000-0000-000000000000'

let stub: http.Server
let wsId = ''
let workflowId = ''
let goodAgentId = ''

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

test.describe('canvas debug', () => {
  test.beforeAll(async ({ request }) => {
    test.skip(!isLocalMode, 'canvas debug needs the signed-in local user')
    stub = await startStub(STUB_PORT)
    const ws = await api(request, 'POST', '/api/v1/workspaces/', { name: 'C7 Debug' })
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
    goodAgentId = agent.id
    await api(request, 'PATCH', `/api/v1/workspaces/${wsId}/agents/${agent.id}`, { status: 'active' })
    const wf = await api(request, 'POST', `/api/v1/workspaces/${wsId}/workflows`, {
      name: 'C7 Debug WF',
      trigger_type: 'manual',
      dag_definition: {
        nodes: [
          {
            id: 'research',
            name: 'Research topic',
            type: 'agent',
            config: { agent_id: MISSING_AGENT_ID, prompt: 'Research this topic: {{input}}' },
          },
        ],
      },
    })
    workflowId = wf.id
  })

  test.afterAll(async () => {
    await new Promise<void>((resolve) => stub?.close(() => resolve()))
  })

  test('fail a run, debug it, fix the node, re-run, pin the output, re-run with the pin', async ({
    page,
  }) => {
    test.setTimeout(180_000)
    await page.goto(`/workspaces/${wsId}/workflows/${workflowId}`)
    await page.getByRole('tab', { name: 'Canvas', exact: true }).click()
    await expect(page.getByTestId('canvas-node-research')).toBeVisible()

    // Fail the run: the agent node points at an agent that does not exist.
    await page.getByTestId('canvas-run-test').click()
    await page.getByTestId('test-drawer-input').fill('{"topic": "c7 debug"}')
    await page.getByTestId('test-drawer-run').click()
    const banner = page.getByTestId('canvas-run-banner')
    await expect(banner).toBeVisible()
    await expect(banner).toContainText('Run failed', { timeout: 60_000 })
    await expect(banner).toContainText('not found')
    await expect(page.getByTestId('node-run-research')).toContainText('Failed')

    // Debug this run: the failed input is pinned in the drawer.
    await page.getByTestId('canvas-debug-run').click()
    await expect(page.getByTestId('test-drawer-debug-banner')).toBeVisible()
    await expect(page.getByTestId('test-drawer-input')).toHaveValue(/c7 debug/)

    // Close the drawer, fix the node in the inspector, save.
    await page.getByLabel('Close test drawer').click()
    await page.getByTestId('canvas-node-research').click()
    const agentSelect = page.getByTestId('inspector-field-agent_id')
    await expect(agentSelect).toBeVisible()
    await agentSelect.selectOption(goodAgentId)
    // The fix autosaves to the draft; publish it (diff first) so the
    // re-run, which runs live, picks it up.
    await expect(page.getByText('Draft saved, not published', { exact: true })).toBeVisible({ timeout: 10_000 })
    await page.getByTestId('canvas-review-publish').click()
    await expect(page.getByTestId('canvas-draft-diff')).toBeVisible()
    await page.getByTestId('canvas-draft-publish').click()
    await expect(page.getByText('Saved', { exact: true })).toBeVisible({ timeout: 10_000 })

    // Re-open the drawer: the debug pin survived, input is the original.
    await page.getByTestId('canvas-run-test').click()
    await expect(page.getByTestId('test-drawer-debug-banner')).toBeVisible()
    await expect(page.getByTestId('test-drawer-input')).toHaveValue(/c7 debug/)
    await page.getByTestId('test-drawer-run').click()
    await expect(banner).toContainText('Run completed (test)', { timeout: 60_000 })
    await expect(page.getByTestId('node-run-research')).toContainText('completed')
    await expect(page.getByTestId('node-run-research')).toContainText('120 tok')

    // Pin the node output from the inspector, re-run, the pin is reused.
    await page.getByTestId('canvas-node-research').click()
    await expect(page.getByTestId('inspector-run')).toContainText('completed')
    await page.getByTestId('inspector-pin-node').click()
    await expect(page.getByTestId('inspector-pin-node')).toHaveText('Unpin output')
    // The pin saves into the draft DAG; publish so the live test run reuses it.
    await page.getByTestId('canvas-review-publish').click()
    await expect(page.getByTestId('canvas-draft-diff')).toBeVisible()
    await page.getByTestId('canvas-draft-publish').click()
    await expect(page.getByText('Saved', { exact: true })).toBeVisible({ timeout: 10_000 })
    await page.getByTestId('canvas-run-test').click()
    await page.getByTestId('test-drawer-run').click()
    await expect(banner).toContainText('Run completed (test)', { timeout: 60_000 })
    await expect(banner).toContainText('Pinned output reused for: research')
  })
})
