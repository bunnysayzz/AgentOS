import { describe, expect, it } from 'vitest'
import {
  quotaMessage,
  describeFailure,
  isQuotaError,
  ensureSentence,
  isSafeDisplayMessage,
} from './apiError'

/** The raw graphql-request ClientError message for the Dec 9 dashboard
 * failure: it embeds the full query document and the variables, and
 * rendering it is the dump the owner saw on the page. */
const RAW_CLIENT_ERROR = new Error(
  'GraphQL Error (Code: 500): {"response": {"errors": [{"message": "Internal server error", "extensions": {}}], "data": null}, "request": {"query": "query DashboardStats($workspaceId: ID) { dashboardStats(workspaceId: $workspaceId) { workspaceCount } }", "variables": {"workspaceId": "5731aa76-e552-4ab7-b60b-0f1fecf76fd0"}}}',
)
;(RAW_CLIENT_ERROR as { response?: unknown }).response = {
  status: 500,
  errors: [{ message: 'Internal server error' }],
}

describe('isSafeDisplayMessage', () => {
  it('rejects the raw GraphQL client error dump', () => {
    expect(isSafeDisplayMessage(RAW_CLIENT_ERROR.message)).toBe(false)
  })

  it('accepts short plain server messages', () => {
    expect(isSafeDisplayMessage('Internal server error')).toBe(true)
    expect(isSafeDisplayMessage('Daily quota exhausted. Your data is back at 13:30 IST.')).toBe(true)
  })

  it('rejects long or JSON-shaped messages', () => {
    expect(isSafeDisplayMessage('x'.repeat(201))).toBe(false)
    expect(isSafeDisplayMessage('{"detail": "boom"}')).toBe(false)
  })
})

describe('describeFailure', () => {
  it('never surfaces the raw GraphQL request dump', () => {
    const failure = describeFailure('GraphQL query', RAW_CLIENT_ERROR)
    expect(failure.message).toBe('Internal server error')
    expect(failure.message).not.toContain('DashboardStats')
    expect(failure.message).not.toContain('5731aa76')
    expect(failure.message).not.toContain('variables')
  })

  it('detects quota from the typed GraphQL code', () => {
    const err = {
      response: {
        status: 200,
        errors: [
          {
            message: 'Daily quota exhausted. Your data is safe and will be back at 13:30 IST.',
            extensions: { code: 'QUOTA_EXHAUSTED' },
          },
        ],
      },
    }
    expect(isQuotaError(err)).toBe(true)
    const failure = describeFailure('GraphQL query', err)
    expect(failure.status).toBe(429)
    expect(failure.message).toBe(quotaMessage())
  })

  it('detects quota from a REST 429 detail', () => {
    const err = {
      response: {
        status: 429,
        data: { detail: 'Daily quota exhausted. Your data is safe and will be back at 13:30 IST.' },
      },
    }
    expect(isQuotaError(err)).toBe(true)
    expect(describeFailure('Dashboard stats', err).message).toBe(quotaMessage())
  })

  it('does not mistake the per-IP rate limiter 429 for quota', () => {
    const err = {
      response: {
        status: 429,
        data: { detail: 'Too many requests. Limit is 60 requests per minute. Please slow down.' },
      },
    }
    expect(isQuotaError(err)).toBe(false)
    expect(describeFailure('Dashboard stats', err).message).toBe(
      'Too many requests. Limit is 60 requests per minute. Please slow down.',
    )
  })

  it('prefers the short GraphQL server message over the client dump', () => {
    const err = new Error('GraphQL Error (Code: 200): {"response": {"errors": [{"message": "Workspace not found"}]}}')
    ;(err as { response?: unknown }).response = {
      status: 200,
      errors: [{ message: 'Workspace not found' }],
    }
    expect(describeFailure('Agents', err).message).toBe('Workspace not found')
  })
})

describe('422 validation detail (#439)', () => {
  const budgetErr = {
    response: {
      status: 422,
      data: {
        detail: [
          {
            loc: ['body', 'monthly_limit_usd'],
            msg: 'Input should be greater than or equal to 0',
            type: 'greater_than_equal',
          },
        ],
      },
    },
  }

  it('formats the validation list field by field instead of dropping it', async () => {
    const { apiErrorDetail, apiFieldErrors } = await import('./apiError')
    expect(apiErrorDetail(budgetErr)).toBe(
      'Monthly limit: Input should be greater than or equal to 0',
    )
    expect(apiFieldErrors(budgetErr)).toEqual({
      monthly_limit_usd: 'Input should be greater than or equal to 0',
    })
  })

  it('shows the invite email reason', async () => {
    const { apiErrorDetail } = await import('./apiError')
    const inviteErr = {
      response: {
        status: 422,
        data: {
          detail: [
            { loc: ['body', 'email'], msg: 'value is not a valid email address', type: 'value_error' },
          ],
        },
      },
    }
    expect(apiErrorDetail(inviteErr)).toBe('Email: value is not a valid email address')
  })

  it('caps a long validation list', async () => {
    const { formatValidationDetail } = await import('./apiError')
    const detail = ['a', 'b', 'c', 'd', 'e'].map((f) => ({
      loc: ['body', f],
      msg: 'is required',
    }))
    expect(formatValidationDetail(detail)).toContain('and 2 more')
  })
})

describe('ensureSentence (#470)', () => {
  it('adds the missing full stop, keeps existing punctuation', () => {
    expect(ensureSentence('Daily quota exhausted (HTTP 429)')).toBe(
      'Daily quota exhausted (HTTP 429).',
    )
    expect(ensureSentence('Already done.')).toBe('Already done.')
    expect(ensureSentence('Really?')).toBe('Really?')
    expect(ensureSentence('  spaced  ')).toBe('spaced.')
  })
})

describe('quotaMessage (#553)', () => {
  it('names today before the 13:30 IST reset', () => {
    // 2027-01-01 10:00 IST = 04:30 UTC
    expect(quotaMessage(new Date('2027-01-01T04:30:00Z'))).toBe(
      'Daily quota exhausted. Your data is back today, 01 Jan 2027 at 13:30 IST.',
    )
  })

  it('names tomorrow after the 13:30 IST reset has passed', () => {
    // 2027-01-01 19:00 IST = 13:30 UTC, the Jan 1 run's failure time
    expect(quotaMessage(new Date('2027-01-01T13:30:00Z'))).toBe(
      'Daily quota exhausted. Your data is back tomorrow, 02 Jan 2027 at 13:30 IST.',
    )
  })
})
