import type { DagDefinition } from '@/types/canvas'

/**
 * Built-in canvas templates (C8). A template is a starting DAG, not a
 * finished workflow: agent nodes name the agent they need (bind one in
 * the inspector, or create an agent with that name and the run resolves
 * it), Slack deliver nodes carry a placeholder webhook URL to swap for
 * a real one, and the research template's orchestrator node needs an
 * orchestrator picked before the DAG saves.
 */

export type TemplateTriggerType = 'manual' | 'webhook' | 'form' | 'schedule'

export interface CanvasTemplate {
  id: string
  name: string
  description: string
  /** The trigger this template is built for. Applying it to a workflow
      with a different trigger switches the workflow's trigger (the
      picker asks first) so the template's trigger refs resolve. */
  triggerType: TemplateTriggerType
  /** Form fields the template's refs need (form templates only). */
  triggerConfig?: { fields: { name: string; type: string; required: boolean }[] }
  /** What the user still has to provide, shown in the picker. */
  needs: string[]
  dag: DagDefinition
}

const SLACK_PLACEHOLDER = 'https://hooks.slack.com/services/REPLACE-WITH-YOUR-WEBHOOK'

function slackDeliver(id: string, name: string, message: string) {
  return {
    id,
    type: 'deliver',
    name,
    config: { channel: 'slack', target: SLACK_PLACEHOLDER, message },
  }
}

export const CANVAS_TEMPLATES: CanvasTemplate[] = [
  {
    id: 'manager-intake',
    name: 'Manager intake',
    description:
      'The owner\u2019s screenshot flow rebuilt with AgentOS pieces: a form request is read by an agent, managers go to one Slack channel, everyone else to another.',
    triggerType: 'form',
    triggerConfig: {
      fields: [
        { name: 'name', type: 'text', required: true },
        { name: 'request', type: 'text', required: true },
      ],
    },
    needs: ['an agent named Research Analyst (or bind one in the inspector)', 'your Slack webhook URL on both deliver nodes'],
    dag: {
      nodes: [
        {
          id: 'research',
          type: 'agent',
          name: 'Research Analyst',
          config: {
            prompt:
              'Decide whether the request from {{trigger.form.name}} needs a manager. Reply with exactly one word: manager or requester.\n\nRequest: {{trigger.form.request}}',
            memory: { mode: 'session', max_turns: 10 },
          },
        },
        {
          id: 'is-manager',
          type: 'condition',
          name: 'Is a manager?',
          config: {
            expression: { operator: 'contains', left: '{{research.response}}', right: 'manager' },
          },
        },
        slackDeliver(
          'notify-manager',
          'Notify manager',
          'Manager request from {{trigger.form.name}}: {{trigger.form.request}} (agent said: {{research.response}})',
        ),
        slackDeliver(
          'notify-requester',
          'Notify requester',
          'Thanks {{trigger.form.name}}, your request was received: {{trigger.form.request}}',
        ),
      ],
      edges: [
        { source: 'trigger', target: 'research' },
        { source: 'research', target: 'is-manager' },
        { source: 'is-manager', target: 'notify-manager', condition: 'true' },
        { source: 'is-manager', target: 'notify-requester', condition: 'false' },
      ],
    },
  },
  {
    id: 'research-and-write',
    name: 'Research and write',
    description:
      'Research a topic, draft it with an orchestrator, hold it for a human approval, then deliver the result.',
    triggerType: 'manual',
    needs: ['an agent named Research Analyst (or bind one)', 'an orchestrator to draft with', 'someone to approve the draft'],
    dag: {
      nodes: [
        {
          id: 'research',
          type: 'agent',
          name: 'Research Analyst',
          config: {
            prompt: 'Research this topic and return the key findings: {{input}}',
            memory: { mode: 'session', max_turns: 10 },
          },
        },
        {
          id: 'write',
          type: 'orchestrator',
          name: 'Write draft',
          config: {},
        },
        {
          id: 'approve',
          type: 'approval',
          name: 'Approve draft',
          config: { message: 'Approve the draft to deliver it.' },
        },
        {
          id: 'deliver',
          type: 'deliver',
          name: 'Deliver draft',
          config: { channel: 'reply', message: 'Research complete: {{research.response}}' },
        },
      ],
      edges: [
        { source: 'trigger', target: 'research' },
        { source: 'research', target: 'write' },
        { source: 'write', target: 'approve' },
        { source: 'approve', target: 'deliver' },
      ],
    },
  },
  {
    id: 'support-triage',
    name: 'Support triage',
    description:
      'A webhook ticket is triaged by an agent and routed by topic: billing, technical, or anything else.',
    triggerType: 'webhook',
    needs: ['an agent named Support Triage Agent (or bind one)', 'your Slack webhook URL on the deliver nodes'],
    dag: {
      nodes: [
        {
          id: 'triage',
          type: 'agent',
          name: 'Support Triage Agent',
          config: {
            prompt: 'Triage this ticket in one word (billing, technical, or general): {{trigger.summary}}',
            memory: { mode: 'session', max_turns: 10 },
          },
        },
        {
          id: 'route',
          type: 'switch',
          name: 'Route by topic',
          config: {
            cases: [
              {
                label: 'billing',
                expression: { operator: 'contains', left: '{{triage.response}}', right: 'billing' },
              },
              {
                label: 'technical',
                expression: { operator: 'contains', left: '{{triage.response}}', right: 'technical' },
              },
            ],
          },
        },
        slackDeliver(
          'deliver-billing',
          'Notify billing',
          'Billing ticket: {{trigger.summary}} (triage said: {{triage.response}})',
        ),
        slackDeliver(
          'deliver-technical',
          'Notify technical',
          'Technical ticket: {{trigger.summary}} (triage said: {{triage.response}})',
        ),
        slackDeliver(
          'deliver-general',
          'Notify general',
          'General ticket: {{trigger.summary}} (triage said: {{triage.response}})',
        ),
      ],
      edges: [
        { source: 'trigger', target: 'triage' },
        { source: 'triage', target: 'route' },
        { source: 'route', target: 'deliver-billing', label: 'billing' },
        { source: 'route', target: 'deliver-technical', label: 'technical' },
        { source: 'route', target: 'deliver-general', label: 'default' },
      ],
    },
  },
]

export function getCanvasTemplate(id: string): CanvasTemplate | undefined {
  return CANVAS_TEMPLATES.find((t) => t.id === id)
}
