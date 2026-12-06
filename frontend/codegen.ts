import type { CodegenConfig } from '@graphql-codegen/cli'

/**
 * GraphQL codegen: typed frontend operations from the real schema.
 *
 * The schema source is the committed backend snapshot
 * (backend/tests/snapshots/schema.graphql), not a live endpoint, so
 * codegen runs in CI with no backend up: if the backend schema moves
 * and the generated file is not regenerated, `codegen:check` fails
 * the build. The documents live in src/services/graphql.ts as `gql`
 * tags next to the fetchers that run them.
 *
 * Section 14 finding: the first migrated page (Dashboard) needs
 * DateTime as string, because the service stores ISO strings and the
 * frontend formats them with `new Date(...)`. The JSON scalar maps
 * to unknown: no query in this file selects a JSON field, and an
 * `any` here would trip the no-explicit-any lint rule.
 */
const config: CodegenConfig = {
  schema: '../backend/tests/snapshots/schema.graphql',
  documents: 'src/services/graphql.ts',
  generates: {
    'src/graphql/generated.ts': {
      plugins: ['typescript', 'typescript-operations'],
      config: {
        skipTypename: true,
        scalars: {
          DateTime: 'string',
          JSON: 'unknown',
        },
      },
    },
  },
}

export default config
