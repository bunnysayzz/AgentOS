import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import { keys } from '@/api/keys'

export interface RefOption {
  id: string
  name: string
  hint?: string
}

interface McpServerRow {
  id: string
  name: string
  enabled?: boolean
  tools?: { name: string; description?: string }[] | null
}

/** Ref-id fields get a picker instead of a raw text box. */
export const REF_PICKERS: Record<string, 'agent' | 'team' | 'tool' | 'prompt' | 'workflow' | 'orchestrator'> = {
  agent_id: 'agent',
  team_id: 'team',
  tool_id: 'tool',
  prompt_id: 'prompt',
  workflow_id: 'workflow',
  orchestrator_id: 'orchestrator',
}

/** Placeholder for a ref picker (#536): "Pick an agent", never
 * "Pick a agent". One shared builder so every picker agrees. */
export function pickerPlaceholder(kind: string): string {
  const article = /^[aeiou]/i.test(kind) ? 'an' : 'a'
  return `Pick ${article} ${kind}…`
}

/** Which config key holds the bound ref for each node type. */
const BOUND_REF_FIELD: Record<string, { field: string; kind: keyof RefOptions }> = {
  agent: { field: 'agent_id', kind: 'agent' },
  team: { field: 'team_id', kind: 'team' },
  tool: { field: 'tool_id', kind: 'tool' },
  prompt: { field: 'prompt_id', kind: 'prompt' },
  sub_workflow: { field: 'workflow_id', kind: 'workflow' },
  orchestrator: { field: 'orchestrator_id', kind: 'orchestrator' },
}

export type RefOptions = Record<'agent' | 'team' | 'tool' | 'prompt' | 'workflow' | 'orchestrator', RefOption[]>

/**
 * Workspace ref lists for the canvas (agents, teams, tools, prompts,
 * workflows, orchestrators). Shared by the inspector pickers and the
 * node cards: both read the same react-query cache keys, so the lists
 * are fetched once no matter how many places use them.
 */
export function useRefOptions(wsId: string | undefined): RefOptions {
  const agents = useQuery({
    queryKey: keys.canvasAgents(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId,
  })
  const teams = useQuery({
    queryKey: keys.canvasTeams(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/teams`).then((r) => r.data),
    enabled: !!wsId,
  })
  const tools = useQuery({
    queryKey: keys.canvasTools(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/tools`).then((r) => r.data),
    enabled: !!wsId,
  })
  const mcpServers = useQuery({
    queryKey: keys.canvasMcpServers(wsId),
    queryFn: () => api.get<McpServerRow[]>(`/workspaces/${wsId}/mcp-servers`).then((r) => r.data),
    enabled: !!wsId,
  })
  const prompts = useQuery({
    queryKey: keys.canvasPrompts(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/prompts`).then((r) => r.data),
    enabled: !!wsId,
  })
  const workflows = useQuery({
    queryKey: keys.canvasWorkflows(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/workflows/`).then((r) => r.data),
    enabled: !!wsId,
  })
  const orchestrators = useQuery({
    queryKey: keys.canvasOrchestrators(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/orchestrators`).then((r) => r.data),
    enabled: !!wsId,
  })

  return useMemo(() => {
    const list = (rows: unknown): RefOption[] => {
      const arr = Array.isArray(rows)
        ? rows
        : rows && typeof rows === 'object'
          ? ((rows as Record<string, unknown>).teams ??
            (rows as Record<string, unknown>).orchestrators ??
            (rows as Record<string, unknown>).items ??
            [])
          : []
      return Array.isArray(arr)
        ? arr.filter((r): r is { id: string; name: string } => !!r && typeof r.id === 'string' && typeof r.name === 'string')
        : []
    }
    const toolOptions: RefOption[] = list(tools.data)
    for (const server of Array.isArray(mcpServers.data) ? mcpServers.data : []) {
      if (server.enabled === false) continue
      for (const t of server.tools || []) {
        if (!t?.name) continue
        toolOptions.push({ id: `mcp:${server.id}:${t.name}`, name: t.name, hint: server.name })
      }
    }
    return {
      agent: list(agents.data),
      team: list(teams.data),
      tool: toolOptions,
      prompt: list(prompts.data),
      workflow: list(workflows.data),
      orchestrator: list(orchestrators.data),
    } satisfies Record<string, RefOption[]>
  }, [agents.data, teams.data, tools.data, mcpServers.data, prompts.data, workflows.data, orchestrators.data])
}

/**
 * The display name of the ref a node is bound to (agent, team, tool,
 * prompt, workflow, orchestrator), or null when the node binds no ref
 * or the ref is not in the workspace lists (yet to load, or deleted).
 * The node card shows this instead of the bare "agent bound" summary,
 * so the wiring reads off the canvas without opening the inspector.
 */
export function boundRefName(
  nodeType: string,
  config: Record<string, unknown>,
  options: RefOptions,
): string | null {
  const bound = BOUND_REF_FIELD[nodeType]
  if (!bound) return null
  const id = config[bound.field]
  if (typeof id !== 'string' || id === '') return null
  return options[bound.kind].find((o) => o.id === id)?.name ?? null
}
