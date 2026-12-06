import { memo } from 'react'
import { BaseEdge, EdgeLabelRenderer, getBezierPath, type EdgeProps } from '@xyflow/react'

/**
 * Canvas edge. Condition/switch edges carry their label (true/false, or
 * a case label) rendered on the edge itself, so the branch is readable
 * without opening the node.
 */
function CanvasEdgeInner({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  data,
  selected,
}: EdgeProps) {
  const [edgePath, labelX, labelY] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  })
  const label = (data as { label?: string } | undefined)?.label
  const isTrue = label === 'true'
  const isFalse = label === 'false'
  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        style={{
          stroke: isTrue ? '#34d399' : isFalse ? '#f87171' : undefined,
          strokeWidth: selected ? 2.5 : 1.5,
        }}
      />
      {label && (
        <EdgeLabelRenderer>
          <div
            style={{
              position: 'absolute',
              transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
              pointerEvents: 'all',
            }}
            className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
              isTrue
                ? 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/30'
                : isFalse
                  ? 'bg-red-500/15 text-red-400 border border-red-500/30'
                  : 'bg-surface-800 text-surface-300 border border-surface-700/50'
            }`}
          >
            {label}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  )
}

export const CanvasEdge = memo(CanvasEdgeInner)
