import { memo } from 'react'
import { BaseEdge, EdgeLabelRenderer, getBezierPath, useStore, type EdgeProps } from '@xyflow/react'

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
  // V-P2-6: edge pills drop out below 0.7x zoom, where 10px text
  // renders at 7px and under. The edge itself stays.
  const zoom = useStore((s) => s.transform[2])
  const showLabel = !!label && zoom >= 0.7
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
      {showLabel && (
        <EdgeLabelRenderer>
          <div
            style={{
              position: 'absolute',
              transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
              pointerEvents: 'all',
            }}
            // V-P2-5: the pill is capped at 64px with truncation and the
            // full label on hover, so a long case label no longer
            // overlaps both neighbouring nodes by 25px a side.
            title={label}
            className={`px-1.5 py-0.5 rounded text-[10px] font-semibold max-w-[64px] truncate ${
              isTrue
                ? 'bg-emerald-500/15 canvas-label-emerald border border-emerald-500/30'
                : isFalse
                  ? 'bg-red-500/15 canvas-label-red border border-red-500/30'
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
