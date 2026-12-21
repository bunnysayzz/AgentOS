import http from 'node:http'
import { expect, test, type APIRequestContext } from '@playwright/test'

/**
 * C8 templates, against the REAL stack (FastAPI :8000 + Vite :5173),
 * local mode only: the canvas needs a signed-in user with a workspace,
 * and CI has no Firebase project.
 *
 * Setup mirrors journey.py: a stub OpenAI-compatible model server, a
 * workspace-scoped `custom` provider override pointing at it, a stub
 * agent named exactly like the template's agent node (so the run binds
 * it by name), and an empty form-trigger workflow created through the
 * API. The UI part is the canvas: open Templates, apply the Manager
 * intake template, save, run it, and watch every node finish.
 */

const isLocalMode = process.env.VITE_LOCAL_MODE === '1'
const STUB_PORT = 8298

let stub: http.Server
let wsId = ''
let workflowId = ''

function startStub(port: number): Promise<http.Server> {
  const server = http.createServer((req, res) => {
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
                message: { role: 'assistant', content: 'manager' },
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

test.describe('canvas templates', () => {
  test.beforeAll(async ({ request }) => {
    test.skip(!isLocalMode, 'canvas template runs need the signed-in local user')
    stub = await startStub(STUB_PORT)
    const ws = await api(request, 'POST', '/api/v1/workspaces/', { name: 'C8 Templates' })
    wsId = ws.id
    await api(request, 'PUT', `/api/v1/workspaces/${wsId}/providers/custom`, {
      provider: 'custom',
      api_key: 'stub-key',
      base_url: `http://127.0.0.1:${STUB_PORT}/v1`,
      default_model: 'stub-model',
    })
    const agent = await api(request, 'POST', `/api/v1/workspaces/${wsId}/agents/`, {
      name: 'Research Analyst',
      system_prompt: 'You are a test agent.',
      model_provider: 'custom',
      model_name: 'stub-model',
    })
    await api(request, 'PATCH', `/api/v1/workspaces/${wsId}/agents/${agent.id}`, { status: 'active' })
    const wf = await api(request, 'POST', `/api/v1/workspaces/${wsId}/workflows`, {
      name: 'C8 Template WF',
      trigger_type: 'form',
      trigger_config: {
        fields: [
          { name: 'name', type: 'text', required: true },
          { name: 'request', type: 'text', required: true },
        ],
      },
    })
    workflowId = wf.id
  })

  test.afterAll(async () => {
    await new Promise<void>((resolve) => stub?.close(() => resolve()))
  })

  test('create from the Manager intake template, run it, all nodes complete', async ({ page }) => {
    test.setTimeout(120_000)
    // The canvas is the default tab now (C8): the workflow opens on it.
    await page.goto(`/workspaces/${wsId}/workflows/${workflowId}`)
    const canvas = page.getByTestId('workflow-canvas')
    await expect(canvas).toBeVisible()
    await expect(page.getByTestId('canvas-node-trigger')).toBeVisible()

    // Empty canvas offers the templates; apply Manager intake. The
    // workflow is already a form trigger, so no trigger switch is needed.
    await page.getByTestId('canvas-empty-templates').click()
    await expect(page.getByTestId('template-picker')).toBeVisible()
    await page.getByTestId('template-manager-intake').click()
    expect(await page.getByTestId('template-trigger-warning').count()).toBe(0)
    await page.getByTestId('template-apply').click()
    await expect(page.getByTestId('template-picker')).toBeHidden()

    for (const id of ['research', 'is-manager', 'notify-manager', 'notify-requester']) {
      await expect(page.getByTestId(`canvas-node-${id}`)).toBeVisible()
    }

    // The template lands in the draft: wait for the draft save, then
    // review the diff and publish, since Run / Test runs live.
    await expect(page.getByText('Draft saved, not published', { exact: true })).toBeVisible({ timeout: 10_000 })
    await page.getByTestId('canvas-review-publish').click()
    await expect(page.getByTestId('canvas-draft-diff')).toContainText('Node added')
    await page.getByTestId('canvas-draft-publish').click()
    await expect(page.getByText('Saved', { exact: true })).toBeVisible({ timeout: 10_000 })
    await page.getByTestId('canvas-run-test').click()
    await expect(page.getByTestId('test-drawer')).toBeVisible()
    await expect(page.getByTestId('test-drawer-preflight')).toContainText('Estimated cost')
    await page.getByTestId('test-drawer-field-name').fill('Acme')
    await page.getByTestId('test-drawer-field-request').fill('need a laptop')
    // The template has two Slack deliver nodes, so the drawer asks for
    // the write-node confirmation first. The one checkbox confirms the
    // writes; Slack deliveries stay stubbed on a test run (real delivery
    // only ever goes to the email test inbox).
    await expect(page.getByTestId('test-drawer-write-nodes')).toBeVisible()
    await page.getByTestId('test-drawer-deliver-for-real').check()
    await page.getByTestId('test-drawer-run').click()

    const banner = page.getByTestId('canvas-run-banner')
    await expect(banner).toBeVisible()
    await expect(banner).toContainText('Run completed (test)', { timeout: 60_000 })

    await expect(page.getByTestId('node-run-research')).toContainText('completed')
    await expect(page.getByTestId('node-run-is-manager')).toContainText('completed')
    await expect(page.getByTestId('node-run-notify-manager')).toContainText('completed')
    await expect(page.getByTestId('node-run-notify-requester')).toContainText('skipped')
    // No node failed anywhere on the canvas.
    await expect(page.locator('[data-run-status="failed"]')).toHaveCount(0)
  })
})
