/**
 * "How this works" help panel for the canvas inspector (C8). Same
 * content as docs/canvas.md, kept short enough to read in the panel.
 */
export default function CanvasHelp() {
  return (
    <div className="space-y-4 text-sm" data-testid="canvas-help">
      <section>
        <h4 className="font-medium mb-1">Nodes</h4>
        <p className="text-xs text-surface-400 leading-relaxed">
          A workflow is a DAG: nodes run in topological order, left to right. Drag a node from the
          palette, connect output dots to input dots. Agent nodes take an agent (pick one in the
          inspector, or name it and the run resolves it); the model, memory and tool chips under an
          agent node are config slots, not graph nodes.
        </p>
      </section>
      <section>
        <h4 className="font-medium mb-1">Edges and branches</h4>
        <p className="text-xs text-surface-400 leading-relaxed">
          A condition node has true/false outputs; a switch routes to the case whose expression
          matches, or the default edge. A node on a branch that was not taken is skipped, not
          failed. Loops run their body once per item.
        </p>
      </section>
      <section>
        <h4 className="font-medium mb-1">Templates</h4>
        <p className="text-xs text-surface-400 leading-relaxed">
          Templates in the top bar are starting DAGs: bind your agents, swap the placeholder Slack
          URLs for real ones, and save. Applying a template replaces the canvas (undo brings it
          back) and switches the workflow&apos;s trigger when the template needs another one.
        </p>
      </section>
      <section>
        <h4 className="font-medium mb-1">Test runs</h4>
        <p className="text-xs text-surface-400 leading-relaxed">
          Run / Test executes the workflow for real with test input. Deliveries are stubbed on test
          runs (Slack, email and webhooks never fire for real unless you confirm delivery for that
          run), and a failed run can be debugged from the banner: fix the node, re-run it, and the
          run replays upstream outputs instead of repeating side effects. Pin a node&apos;s output
          in the inspector to reuse it on later test runs.
        </p>
      </section>
      <section>
        <h4 className="font-medium mb-1">Cost</h4>
        <p className="text-xs text-surface-400 leading-relaxed">
          Every model call is billed to the run and shown per node, live, as it finishes. The
          totals on the canvas, the execution trace, Dashboard and Telemetry all read the same
          ledger, so they agree for the same run id. A run that hits the workspace budget hard
          limit stops at the node where the call was refused.
        </p>
      </section>
      <section>
        <h4 className="font-medium mb-1">State between nodes</h4>
        <p className="text-xs text-surface-400 leading-relaxed">
          Each node&apos;s output is stored under its node id. Templates read it as{' '}
          <code className="font-mono text-surface-300">{'{{node_id.field}}'}</code>, and the trigger
          input as <code className="font-mono text-surface-300">{'{{trigger.field}}'}</code> (form
          runs: <code className="font-mono text-surface-300">{'{{trigger.form.name}}'}</code>).
          Declared flow-state keys live on the workflow and update through Transform nodes (
          <code className="font-mono text-surface-300">{'{{state.key}}'}</code>); a Transform node
          with write_static persists values across runs (
          <code className="font-mono text-surface-300">{'{{static.key}}'}</code>, 100 keys per
          workflow, 4 KB each).
        </p>
      </section>
    </div>
  )
}
