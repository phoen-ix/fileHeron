import { defineConfig } from 'eslint/config';
import eslintConfigPrettier from 'eslint-config-prettier';
import tseslint from 'typescript-eslint';

// Type-aware linting with typescript-eslint's strict and stylistic presets. The rule that matters most in Playwright
// code is no-floating-promises: an un-awaited promise (a forgotten `await` before an expect or an action) lets the
// test run on before its step has happened. Findings that existed when the presets were switched on are parked in
// eslint-suppressions.json: they do not fail `npm run lint`, any new one does. Rewritten code sheds its entries
// (`npx eslint . --prune-suppressions`); never add entries by hand.
export default defineConfig(
  { ignores: ['test-results/', 'playwright-report/', 'docs-tour-out/'] },
  {
    files: ['**/*.ts'],
    extends: [tseslint.configs.strictTypeChecked, tseslint.configs.stylisticTypeChecked],
    languageOptions: { parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname } },
  },
  eslintConfigPrettier,
);
