/** Shared cron presets: the same chips everywhere a cron is typed
    (RunSchedules, the workflow create modal, the trigger inspector),
    so a preset means the same thing in every spot. */
export const CRON_PRESETS = [
  { label: 'Every minute', cron: '* * * * *' },
  { label: 'Hourly', cron: '0 * * * *' },
  { label: 'Daily at 9am', cron: '0 9 * * *' },
  { label: 'Weekdays at 9am', cron: '0 9 * * 1-5' },
  { label: 'Mondays at 9am', cron: '0 9 * * 1' },
  { label: '1st of the month, 9am', cron: '0 9 1 * *' },
]
