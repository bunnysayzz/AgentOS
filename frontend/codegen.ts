import type { CodegenConfig } from '@graphql-codegen/cli'

/**
 * GraphQL codegen: typed frontend operations from the real schema.
 *
 * The schema source is the committed backend snapshot
 * (backend/tests/snapshots/schema.graphql), not a live endpoint, so
 * codegen runs in CI with no backend up: if the backend schema moves
 * and the generated files are not regenerated, `codegen:check` fails
 * the build. The documents live in src/services/graphql.ts as `gql`
 * tags next to the fetchers that run them.
 *
 * Two outputs, not one: the schema types live in types.ts and the
 * operation types in generated.ts, which imports the schema types.
 * Both plugins emit an enum declaration for every enum a query
 * selects, so one combined file collides on the name (TS2300) no
 * matter which form the enums take; the split is what makes the
 * operations plugin skip its own enum output
 * (importSchemaTypesFrom). Never merge them back into one file.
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
    'src/graphql/types.ts': {
      plugins: ['typescript'],
      config: {
        skipTypename: true,
        enumsAsTypes: true,
        scalars: {
          DateTime: 'string',
          JSON: 'unknown',
        },
      },
    },
    'src/graphql/generated.ts': {
      plugins: ['typescript-operations'],
      config: {
        skipTypename: true,
        scalars: {
          DateTime: 'string',
          JSON: 'unknown',
        },
        // Resolved from the directory codegen runs in (frontend/),
        // so this points at frontend/src/graphql/types.ts and the
        // generated import in generated.ts reads './types'.
        importSchemaTypesFrom: './src/graphql/types',
      },
    },
  },
}

export default config
