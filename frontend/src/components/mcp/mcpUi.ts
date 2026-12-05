/** Shared bits for the MCP surfaces (models, calls, costs). */

export const PROVIDER_LABELS: Record<string, string> = {
  openai: 'OpenAI', anthropic: 'Anthropic', google: 'Google Gemini',
  groq: 'Groq', mistral: 'Mistral AI', deepseek: 'DeepSeek',
  openrouter: 'OpenRouter', cerebras: 'Cerebras',
  huggingface: 'HuggingFace', together_ai: 'Together AI',
  ollama: 'Ollama', azure: 'Azure OpenAI',
  agentrouter: 'AgentRouter', custom: 'Custom',
}

export const PROVIDER_COLORS: Record<string, string> = {
  openai: 'from-emerald-500 to-emerald-600',
  anthropic: 'from-amber-500 to-amber-600',
  google: 'from-blue-500 to-blue-600',
  groq: 'from-primary-500 to-primary-600',
  cerebras: 'from-orange-500 to-orange-600',
  openrouter: 'from-rose-500 to-rose-600',
  mistral: 'from-sky-500 to-sky-600',
  deepseek: 'from-blue-700 to-blue-800',
  agentrouter: 'from-primary-500 to-primary-600',
  custom: 'from-surface-500 to-surface-600',
}

export function providerLabel(p: string) { return PROVIDER_LABELS[p] || p.replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase()) }
export function providerColor(p: string) { return PROVIDER_COLORS[p] || 'from-surface-600 to-surface-700' }

export function fmtUsd(n: number) {
  if (n >= 1) return `$${n.toFixed(2)}`
  if (n > 0) return `$${n.toFixed(6)}`
  return '$0'
}
