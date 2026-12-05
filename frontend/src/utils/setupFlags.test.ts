import { describe, expect, it } from 'vitest'
import { passwordMinLength, instanceName, instanceEyebrow } from './setupFlags'

describe('setupFlags', () => {
  it('passwordMinLength never drops below the Firebase floor of 6', () => {
    expect(passwordMinLength()).toBe(8)
    expect(passwordMinLength({} as never)).toBe(8)
    expect(passwordMinLength({ password_min_length: 12 } as never)).toBe(12)
    expect(passwordMinLength({ password_min_length: 4 } as never)).toBe(6)
    expect(passwordMinLength({ password_min_length: 0 } as never)).toBe(8)
  })

  it('instanceName falls back to the default brand', () => {
    expect(instanceName()).toBe('AgentOS Studio')
    expect(instanceName({ instance_name: '' } as never)).toBe('AgentOS Studio')
    expect(instanceName({ instance_name: 'My Lab' } as never)).toBe('My Lab')
  })

  it('instanceEyebrow uses the tagline when set', () => {
    expect(instanceEyebrow()).toBe('AgentOS Studio | agent orchestration')
    expect(instanceEyebrow({ instance_name: 'My Lab', instance_tagline: 'ship fast' } as never)).toBe('My Lab | ship fast')
  })
})
