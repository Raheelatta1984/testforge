import { test } from '@playwright/test';
const { replay } = require('./testforge_runtime.js');
test("Session 6 Dec 2026 1:41:02 AM google", async ({ page }, testInfo) => {
  await replay(page, require('./steps.json'), testInfo.outputPath('files'));
});
