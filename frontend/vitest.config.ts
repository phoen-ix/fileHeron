import { defineConfig, mergeConfig } from 'vitest/config';

import viteConfig from './vite.config.ts';

export default mergeConfig(
  viteConfig,
  defineConfig({
    test: {
      globals: true,
      environment: 'happy-dom',
      include: ['tests/**/*.test.ts'],
      // Fail any test that makes a real HTTP request, or that leaves a Vue
      // warning behind (see the files).
      setupFiles: ['tests/setup/noRealNetwork.ts', 'tests/setup/noVueWarnings.ts', 'tests/setup/selectionModify.ts'],
      // A test that runs the real @uppy/tus gets the tus-js-client the SPA ships:
      // the build its package.json `browser` field names, over XMLHttpRequest.
      // Left to Node, the package resolves to its Node build, which reads only a
      // Buffer or a stream and never touches XHR.
      server: { deps: { inline: ['@uppy/tus'] } },
      alias: [{ find: /^tus-js-client$/, replacement: 'tus-js-client/lib.esm/browser/index.js' }],
    },
  }),
);
