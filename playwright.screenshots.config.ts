import base from './playwright.config';

// `npm run screenshots`: the README pictures, kept out of the e2e run.
export default {
  ...base,
  testDir: './test/screenshots',
  reporter: 'list',
  use: { ...base.use, deviceScaleFactor: 2 },
  // The device preset would set the scale back to 1.
  projects: [{ name: 'chromium' }],
};
