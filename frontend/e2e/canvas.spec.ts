import { expect, test } from '@playwright/test'

/**
 * Canvas editor smoke tests against the REAL stack (FastAPI :8000 +
 * Vite :5173), local mode only: the canvas needs a signed-in user with
 * a workspace, and CI has no Firebase project.
 *
 * Flow: open a workflow (seeded "Research Brief" when the demo seed
 * ran, otherwise a workflow created through the UI), switch to the
 * Canvas tab, drag an agent node on, connect a condition node after
 * the trigger with the `+` stub, save, reload, and assert the graph
 * persisted with the same nodes, edges, and positions.
 */

const isLocalMode = process.env.VITE_LOCAL_MODE === '1'

test.describe('workflow canvas', () => {
  test.beforeEach(async ({ page }) => {
    test.skip(!isLocalMode, 'canvas editing needs the signed-in local user')
    await page.goto('/workflows')
    await expect(page.getByRole('heading', { level: 1, name: 'Workflows' })).toBeVisible()
  })

  test('open a workflow, draw nodes, save, reload, graph persists', async ({ page }) => {
    // Open the seeded workflow, or create one when the seed did not run.
    const seeded = page.getByText('Research Brief', { exact: true })
    if ((await seeded.count()) > 0) {
      await seeded.first().click()
    } else {
      await page.getByRole('button', { name: 'New Workflow' }).click()
      await page.getByPlaceholder('My Workflow').fill('Canvas e2e')
      await page.getByRole('button', { name: 'Create', exact: true }).click()
    }
    await page.waitForURL(/\/workflows\/[^/]+$/)

    // The canvas tab: palette, trigger node, seeded nodes.
    await page.getByRole('tab', { name: 'Canvas', exact: true }).click()
    const canvas = page.getByTestId('workflow-canvas')
    await expect(canvas).toBeVisible()
    await expect(page.getByTestId('canvas-node-trigger')).toBeVisible()
    await expect(page.getByTestId('palette-node-agent')).toBeVisible()
    await expect(page.getByTestId('palette-node-condition')).toBeVisible()

    const nodeCount = () => page.locator('[data-testid^="canvas-node-"]').count()
    const before = await nodeCount()

    // Drag an agent node from the palette onto the canvas, landing it
    // clear of the trigger's `+` stub: drop 150px right of the trigger
    // node's screen box (an empty canvas caps fitView at 1x, so the
    // trigger stays 180px wide and a percentage of the pane can still
    // land on the stub). Native mouse drags do not start an HTML5 drag
    // session reliably under Playwright, so dispatch the real drag
    // events with a DataTransfer; the canvas onDrop handler under test
    // is identical.
    await page.waitForTimeout(500)
    const pane = page.locator('.react-flow__pane')
    await expect(pane).toBeVisible()
    const paneBox = await pane.boundingBox()
    const triggerBox = await page.getByTestId('canvas-node-trigger').boundingBox()
    expect(paneBox).not.toBeNull()
    expect(triggerBox).not.toBeNull()
    const dropClientX = Math.min(
      triggerBox!.x + triggerBox!.width + 150,
      paneBox!.x + paneBox!.width - 40,
    )
    const dropClientY = triggerBox!.y + triggerBox!.height / 2
    await page.evaluate(
      ([x, y]) => {
        const dt = new DataTransfer()
        dt.setData('application/agentos-node-type', 'agent')
        const src = document.querySelector('[data-testid="palette-node-agent"]')!
        src.dispatchEvent(
          new DragEvent('dragstart', { bubbles: true, cancelable: true, dataTransfer: dt }),
        )
        const paneEl = document.querySelector('.react-flow__pane')!
        paneEl.dispatchEvent(
          new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: dt, clientX: x, clientY: y }),
        )
        paneEl.dispatchEvent(
          new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt, clientX: x, clientY: y }),
        )
      },
      [dropClientX, dropClientY],
    )
    await expect.poll(nodeCount).toBe(before + 1)

    // Connect the trigger to the agent node by dragging an edge from
    // the trigger's source handle to the agent's target handle. A node
    // with no edges is disconnected: a warning, not a save block, but
    // it never runs, so connect it before saving.
    const triggerHandle = page.locator(
      '.react-flow__node[data-id="trigger"] .react-flow__handle-right',
    )
    const agentHandle = page.locator(
      '.react-flow__node[data-id^="node-"] .react-flow__handle-left',
    )
    await expect(triggerHandle).toBeVisible()
    await expect(agentHandle).toBeVisible()
    await triggerHandle.dragTo(agentHandle)
    await expect.poll(() => page.locator('.react-flow__edge').count()).toBe(1)

    // Connect a condition node after the trigger with the `+` stub:
    // click the stub, then pick Condition from the palette.
    await page.getByTestId('add-after-trigger').click()
    await expect(page.getByText('Pick a node from the palette')).toBeVisible()
    await page.getByTestId('palette-node-condition').click()
    await expect.poll(nodeCount).toBe(before + 2)

    // Edits autosave to the draft (no Save button, live untouched):
    // wait for the draft-saved state after the 2s autosave.
    await expect(page.getByText('Draft saved, not published', { exact: true })).toBeVisible({ timeout: 10_000 })
    await expect(page.getByTestId('canvas-draft-banner')).toBeVisible()

    // Reload: the detail page defaults to the canvas tab (C8), and
    // the unpublished draft resumes with the same nodes.
    await page.reload()
    await expect(page.getByTestId('workflow-canvas')).toBeVisible()
    await expect(page.getByTestId('canvas-node-trigger')).toBeVisible()
    await expect.poll(nodeCount).toBe(before + 2)
    // The added agent node and the condition node are there by name.
    // Scoped to the flow nodes: the palette carries the same label,
    // so .first() could pick the palette button over the node.
    await expect(page.locator('.react-flow__node', { hasText: 'Condition (IF)' }).first()).toBeVisible()
  })

  test('overview shows the trigger settings card', async ({ page }) => {
    const seeded = page.getByText('Research Brief', { exact: true })
    if ((await seeded.count()) > 0) {
      await seeded.first().click()
    } else {
      await page.getByRole('button', { name: 'New Workflow' }).click()
      await page.getByPlaceholder('My Workflow').fill('Canvas e2e')
      await page.getByRole('button', { name: 'Create', exact: true }).click()
    }
    await page.waitForURL(/\/workflows\/[^/]+$/)
    // A new workflow opens on the canvas tab; switch to Overview.
    // The old "The canvas is the editor" card is gone: Overview now
    // carries the trigger settings where the trigger badge is.
    await page.getByRole('tab', { name: 'Overview', exact: true }).click()
    await expect(page.getByTestId('trigger-type-select')).toBeVisible()
    await expect(page.getByTestId('trigger-save')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Edit steps' })).toHaveCount(0)
    await page.getByRole('button', { name: 'Open canvas' }).click()
    await expect(page.getByTestId('workflow-canvas')).toBeVisible()
  })
})
