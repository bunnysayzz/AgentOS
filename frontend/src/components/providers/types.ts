export interface ProviderConfig {
  provider: string
  default_model: string | null
  display_name: string | null
  key_hint: string | null
  is_configured: boolean
  base_url: string | null
  health?: string
  last_tested_at?: string | null
  last_error?: string | null
  created_at: string
}

export interface DetectResult {
  detected: boolean
  provider: string | null
  label: string
  base_url: string | null
  default_model: string | null
}

export interface TestResult {
  provider: string
  success: boolean
  message: string
}

export type AddStatus = 'idle' | 'detecting' | 'saving' | 'done' | 'error'

// One-click provider presets: pick a provider, paste the key, save.
// base_url is left null so the backend fills its own default for the provider.
export interface ProviderPreset {
  provider: string
  label: string
  default_model: string
}

export const PROVIDER_PRESETS: ProviderPreset[] = [
  { provider: 'openai', label: 'OpenAI', default_model: 'gpt-4o' },
  { provider: 'anthropic', label: 'Anthropic', default_model: 'claude-3-5-sonnet' },
  { provider: 'google', label: 'Google Gemini', default_model: 'gemini-1.5-pro' },
  { provider: 'groq', label: 'Groq', default_model: 'openai/gpt-oss-120b' },
  { provider: 'deepseek', label: 'DeepSeek', default_model: 'deepseek-chat' },
  { provider: 'openrouter', label: 'OpenRouter', default_model: 'openai/gpt-4o-mini' },
  // Mistral keys carry no reliable prefix (32 unprefixed alphanumerics,
  // or sk- which reads as OpenAI), so auto-detect cannot find them:
  // the preset is the only quick-add path for Mistral.
  { provider: 'mistral', label: 'Mistral', default_model: 'open-mistral-nemo' },
]

export const PROVIDER_COLORS: Record<string, string> = {
  openai: 'from-emerald-500 to-emerald-600',
  anthropic: 'from-amber-500 to-amber-600',
  google: 'from-blue-500 to-blue-600',
  groq: 'from-primary-500 to-primary-600',
  cerebras: 'from-orange-500 to-orange-600',
  openrouter: 'from-rose-500 to-rose-600',
  mistral: 'from-sky-500 to-sky-600',
  huggingface: 'from-yellow-500 to-yellow-600',
  nvidia_nim: 'from-green-500 to-green-600',
  github_models: 'from-gray-500 to-gray-600',
  sambanova: 'from-teal-500 to-teal-600',
  deepseek: 'from-blue-700 to-blue-800',
  custom: 'from-surface-500 to-surface-600',
}

export const PROVIDER_LABELS: Record<string, string> = {
  openai: 'OpenAI', anthropic: 'Anthropic', google: 'Google Gemini',
  groq: 'Groq', mistral: 'Mistral AI', deepseek: 'DeepSeek',
  github_models: 'GitHub Models', nvidia_nim: 'NVIDIA NIM',
  sambanova: 'SambaNova', llmapi: 'LLM API',
  openrouter: 'OpenRouter', cerebras: 'Cerebras',
  huggingface: 'HuggingFace', together_ai: 'Together AI',
  ollama: 'Ollama', azure: 'Azure OpenAI',
  agentrouter: 'AgentRouter (DeepSeek V4)',
  custom: 'Custom',
}

export function getProviderLabel(provider: string): string {
  return PROVIDER_LABELS[provider] || provider.replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase())
}

export function getProviderColor(provider: string): string {
  return PROVIDER_COLORS[provider] || 'from-surface-500 to-surface-600'
}

/** Body for PUT /mcp/providers/:provider. */
export interface ProviderSaveData {
  provider: string
  api_key: string
  base_url: string | null
  default_model: string | null
  display_name?: string | null
}
