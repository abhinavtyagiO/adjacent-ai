import {execFileSync} from 'node:child_process';
import {randomUUID} from 'node:crypto';
import {mkdir} from 'node:fs/promises';
import {expect, test, type Page} from '@playwright/test';
import {fixturePassphrase} from '../playwright.config';

function observeWorkflow(page: Page) {
  const sideEffects = {extraction: 0, generation: 0, render: 0, production: 0, regenerate: 0, captionRender: 0, mediaSearch: 0};
  const browserErrors: string[] = [];
  page.on('pageerror', error => browserErrors.push(error.message));
  page.on('request', request => {
    if (!request.url().includes('/api/backend/')) return;
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/media/search')) sideEffects.mediaSearch++;
    if (request.method() !== 'POST') return;
    if (path.endsWith('/extractions')) sideEffects.extraction++;
    if (path.endsWith('/generations')) sideEffects.generation++;
    if (path.endsWith('/renders')) sideEffects.render++;
    if (path.endsWith('/productions')) sideEffects.production++;
    if (path.endsWith('/regenerate')) sideEffects.regenerate++;
    if (path.endsWith('/caption-render')) sideEffects.captionRender++;
  });
  return {sideEffects, browserErrors};
}

async function prepareApprovedConcept(page: Page, duration: number) {
  await page.goto('/sign-in');
  await page.getByLabel('Workspace passphrase').fill(fixturePassphrase);
  await page.getByRole('button', {name: 'Sign in', exact: true}).click();
  await page.getByLabel('Switch brand').selectOption('new');
  await page.getByLabel('Brand website').fill(`https://phase2c-${randomUUID()}.example/`);
  await expect(page.getByRole('heading', {name: 'Tell us about your brand.'})).toBeVisible();
  await page.getByRole('button', {name: 'Analyze my brand'}).click();
  await expect(page).toHaveURL(/\/research\/[a-f0-9-]{36}$/);
  const researchUrl = page.url();
  await page.reload();
  await expect(page).toHaveURL(researchUrl);
  await page.getByRole('link', {name: 'Review profile'}).click({timeout: 25_000});
  await expect(page.getByRole('heading', {name: 'Focus Map', level: 1})).toBeVisible();
  await page.getByRole('button', {name: /Products and catalog/}).click();
  await expect(page.getByRole('dialog').getByRole('link', {name: 'Focus Timer'})).toBeVisible();
  await page.keyboard.press('Escape');
  await page.getByRole('button', {name: 'Edit brand summary'}).click();
  await page.getByLabel('Description').fill('Planning tools for independent study sessions.');
  await page.getByRole('button', {name: 'Save changes'}).click();
  await expect(page.getByText('Planning tools for independent study sessions.').first()).toBeVisible();
  await page.getByRole('button', {name: 'Confirm profile'}).click();
  await expect(page.getByText('Confirmed profile', {exact: true})).toBeVisible();

  await page.getByRole('link', {name: 'Create campaign'}).click();
  await page.getByLabel('Objective').fill('Awareness');
  await page.getByLabel('Audience', {exact: true}).fill('Students');
  await page.getByLabel('Platform (optional)').fill('Instagram Reels');
  await page.getByLabel('Duration (seconds)').fill(String(duration));
  await page.getByRole('button', {name: 'Save campaign'}).click();
  await page.getByRole('link', {name: 'Past ideas'}).click();
  await expect(page.getByText('Your brief is saved', {exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Generate ideas', exact: true}).click();
  await expect(page).toHaveURL(/\?generation=[a-f0-9-]{36}$/);
  const ideasUrl = page.url();
  await page.reload();
  await expect(page).toHaveURL(ideasUrl);
  await expect(page.getByText('5 shortlisted')).toBeVisible({timeout: 25_000});
  await page.getByRole('link', {name: /The interrupted paragraph/}).click();
  await page.getByRole('button', {name: 'Edit creative'}).click();
  const newCaption = 'Make room for your next study session.';
  await page.getByLabel('On-screen caption', {exact: true}).fill(newCaption);
  await page.getByRole('button', {name: 'Save changes'}).click();
  await expect(page.getByText(newCaption, {exact: true})).toBeVisible();
  await expect(page.getByRole('button', {name: /Approve/})).toBeDisabled();
  for (const label of [
    'Review final advertising copy',
    'Confirm product claims and assumptions',
    'Acknowledge asset rights requirements',
  ]) {
    await page.getByRole('checkbox', {name: label}).check();
  }
  await page.getByRole('button', {name: /Approve/}).click();
  await expect(page.getByRole('button', {name: 'Generate video', exact: true})).toBeVisible();
  const [, , brandId, , , , conceptId] = new URL(page.url()).pathname.split('/');
  return {brandId, conceptId, newCaption};
}

function checkVideo(path: string, duration: number) {
  const probe = JSON.parse(execFileSync('ffprobe', [
    '-v', 'error', '-show_streams', '-show_format', '-of', 'json', path,
  ], {encoding: 'utf8'}));
  expect(probe.streams).toHaveLength(1);
  expect(probe.streams[0]).toMatchObject({codec_name: 'h264', width: 1080, height: 1920, pix_fmt: 'yuv420p', r_frame_rate: '30/1'});
  expect(Number(probe.format.duration)).toBeCloseTo(duration);
}

test('the manual studio remains available for an approved concept', async ({page}, testInfo) => {
  test.setTimeout(180_000);
  const {sideEffects, browserErrors} = observeWorkflow(page);
  const {brandId, conceptId, newCaption} = await prepareApprovedConcept(page, 5);
  await page.goto(`/workspace/${brandId}/studio/${conceptId}`);
  await expect(page.getByText(newCaption, {exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Select background'}).click();
  await page.getByPlaceholder('Search by keyword').fill('study desk fixture');
  await page.getByRole('button', {name: 'Search Pixabay'}).click();
  await page.getByRole('button', {name: 'Select asset', exact: true}).click();
  await expect(page.getByRole('button', {name: 'Import selected asset'})).toBeDisabled();
  await page.getByRole('checkbox', {name: /I have checked the license/}).check();
  await page.getByRole('button', {name: 'Import selected asset'}).click();
  await expect(page.getByRole('button', {name: 'Change background'})).toBeVisible({timeout: 30_000});

  // Upload a second clip, then choose the saved stock asset again.
  const uploadPath = testInfo.outputPath('own-background.mp4');
  await mkdir(testInfo.outputDir, {recursive: true});
  execFileSync('ffmpeg', [
    '-v', 'error', '-f', 'lavfi', '-i', 'color=c=0x97685b:s=360x640:r=30:d=6',
    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-threads', '2', uploadPath,
  ]);
  await page.getByRole('button', {name: 'Change background'}).click();
  await page.getByRole('button', {name: 'Upload media'}).click();
  const upload = page.getByRole('dialog', {name: 'Upload media'});
  await upload.getByLabel('File').setInputFiles(uploadPath);
  await upload.getByRole('checkbox', {name: /I have permission/}).check();
  await upload.getByRole('button', {name: 'Upload media'}).click();
  await expect(page.getByText('own-background.mp4', {exact: true})).toBeVisible({timeout: 30_000});
  await page.getByRole('button', {name: 'Change background'}).click();
  const stock = page.getByRole('dialog', {name: 'Select background'}).locator('article')
    .filter({hasText: 'study desk'});
  await stock.getByRole('button', {name: 'Use this asset'}).click();
  await page.getByRole('checkbox', {name: 'Confirm media rights'}).check();
  await page.getByRole('button', {name: 'Save video setup'}).click();
  await expect(page).toHaveURL(/\?spec=[a-f0-9-]{36}$/);
  const preview = page.locator('.studio-player video');
  await expect.poll(() => preview.evaluate((video: HTMLVideoElement) => video.readyState)).toBeGreaterThan(0);
  const source = await preview.evaluate((video: HTMLVideoElement) => video.currentSrc);
  expect(new URL(source).pathname).toMatch(/^\/api\/backend\/v1\/video-specs\/.+\/media\/[^/]+$/);
  const range = await page.request.get(source, {headers: {Range: 'bytes=0-31'}});
  expect(range.status()).toBe(206);
  expect((await range.body()).length).toBe(32);
  await page.getByRole('button', {name: 'Play video', exact: true}).click();
  await expect.poll(() => preview.evaluate((video: HTMLVideoElement) => video.currentTime)).toBeGreaterThan(0.35);
  await page.getByRole('button', {name: 'Pause video', exact: true}).click();
  await page.screenshot({path: testInfo.outputPath('video-studio.png')});

  await page.getByLabel('Caption position').selectOption('TOP');
  expect(sideEffects.render).toBe(0);
  await page.getByRole('button', {name: 'Generate video'}).click();
  await expect(page).toHaveURL(/\/videos\/[a-f0-9-]{36}$/);
  const renderUrl = page.url();
  await page.reload();
  await expect(page).toHaveURL(renderUrl);
  await expect(page.getByRole('heading', {name: 'Your video is ready'})).toBeVisible({timeout: 125_000});
  const playback = page.getByLabel('Rendered video');
  await expect(playback).toBeVisible();
  await expect(page.getByText('Technical validation passed', {exact: true})).toBeVisible();
  await expect(page.getByRole('list', {name: 'Saved render versions'})).toContainText('Version 2');

  const downloaded = page.waitForEvent('download');
  await page.getByRole('link', {name: 'Download MP4'}).click();
  const artifact = testInfo.outputPath('focus-map-ad.mp4');
  await (await downloaded).saveAs(artifact);
  checkVideo(artifact, 5);
  expect(sideEffects).toMatchObject({extraction: 1, generation: 1, render: 1, production: 0, regenerate: 0, captionRender: 0});
  expect(browserErrors).toEqual([]);
  await expect.poll(() => playback.evaluate((video: HTMLVideoElement) => video.readyState)).toBeGreaterThan(0);
  await playback.evaluate(async (video: HTMLVideoElement) => {
    const loaded = new Promise<void>(resolve => video.addEventListener('seeked', () => resolve(), {once: true}));
    video.currentTime = 1;
    await loaded;
  });
  await page.screenshot({path: testInfo.outputPath('rendered-video.png')});
  await page.setViewportSize({width: 390, height: 844});
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

async function readSavedVideo(page: Page) {
  const productionId = new URL(page.url()).pathname.split('/').at(-1);
  const productionResponse = await page.request.get(`/api/backend/v1/productions/${productionId}`);
  expect(productionResponse.ok()).toBe(true);
  const production = await productionResponse.json();
  expect(production.status).toBe('SUCCEEDED');
  const [specResponse, renderResponse] = await Promise.all([
    page.request.get(`/api/backend/v1/video-specs/${production.video_spec_id}`),
    page.request.get(`/api/backend/v1/renders/${production.render_job_id}`),
  ]);
  expect(specResponse.ok()).toBe(true);
  expect(renderResponse.ok()).toBe(true);
  const {payload} = await specResponse.json();
  const render = await renderResponse.json();
  expect(render).toMatchObject({status: 'SUCCEEDED', artifact: {metadata: {validated: true}}});
  return {specId: production.video_spec_id, renderId: production.render_job_id, payload, diagnostics: production.diagnostics};
}

/** Compare a unique caption background in a decoded frame with the browser label bounds. */
function captionPixelBounds(file: string, x: number, y: number) {
  const width = 1080, height = 1920;
  const pixels = execFileSync('ffmpeg', [
    '-v', 'error', '-ss', '0.5', '-i', file, '-frames:v', '1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-',
  ], {maxBuffer: width * height * 4});
  expect(pixels.length).toBe(width * height * 3);
  let left = width, right = 0, top = height, bottom = 0;
  for (let row = Math.max(0, Math.floor(y - 230)); row < Math.min(height, y + 230); row++) {
    for (let col = Math.max(0, Math.floor(x - 465)); col < Math.min(width, x + 465); col++) {
      const i = (row * width + col) * 3;
      if (Math.abs(pixels[i] - 228) > 9 || Math.abs(pixels[i + 1] - 255) > 9 || Math.abs(pixels[i + 2] - 207) > 9) continue;
      left = Math.min(left, col);
      right = Math.max(right, col + 1);
      top = Math.min(top, row);
      bottom = Math.max(bottom, row + 1);
    }
  }
  return {left, right, top, bottom};
}

test('an automatically rendered ad supports caption drag, touch and a same-media rerender', async ({page}, testInfo) => {
  test.setTimeout(540_000);
  const renderTimeout = 240_000;
  const {sideEffects, browserErrors} = observeWorkflow(page);
  const {newCaption} = await prepareApprovedConcept(page, 10);
  expect(sideEffects.production).toBe(0);

  await page.getByRole('button', {name: 'Generate video', exact: true}).click();
  const consent = page.getByRole('dialog', {name: 'Generate video'});
  const authorize = consent.getByRole('checkbox', {name: /authorize Adjacent AI/i});
  const generate = consent.getByRole('button', {name: 'Generate video', exact: true});
  await expect(generate).toBeDisabled();
  await expect(authorize).not.toBeChecked();
  await authorize.check();
  await generate.click();
  await expect(page).toHaveURL(/\/productions\/[a-f0-9-]{36}$/);
  const productionUrl = page.url();
  const generating = page.getByRole('heading', {name: 'Generating your video'});
  await expect(generating).toBeVisible();
  await page.screenshot({path: testInfo.outputPath('automatic-progress.png')});
  await page.reload();
  await expect(page).toHaveURL(productionUrl);
  await expect(page.getByRole('heading', {name: 'Your video is ready'})).toBeVisible({timeout: renderTimeout});

  const original = await readSavedVideo(page);
  expect(original.diagnostics.media_plan.queries.length).toBeGreaterThan(0);
  expect(original.diagnostics.media_searches[0]).toMatchObject({source: 'INTERNAL', eligible_count: 0});
  expect(original.diagnostics.media_searches).toContainEqual(expect.objectContaining({
    source: 'PIXABAY', eligible_count: 1, cache_hit: expect.any(Boolean),
  }));
  expect(original.payload.duration_frames).toBe(300);
  expect(original.payload.captions.map((caption: {text: string}) => caption.text)).toEqual([newCaption]);
  expect(original.payload.caption_layout.layers[0].style.preset).toBe('SOCIAL_WHITE');
  expect(original.payload.brand_label).toBe('Focus Map');
  expect(original.payload.cta_overlay).toBe('Learn more');
  const playback = page.getByLabel('Rendered video');
  await expect(playback).toBeVisible();
  await expect.poll(() => playback.evaluate((video: HTMLVideoElement) => video.readyState)).toBeGreaterThan(0);
  await playback.evaluate(async (video: HTMLVideoElement) => {
    video.muted = true;
    await video.play();
  });
  await expect.poll(() => playback.evaluate((video: HTMLVideoElement) => video.currentTime)).toBeGreaterThan(0.25);
  await playback.evaluate((video: HTMLVideoElement) => video.pause());
  const firstDownload = page.waitForEvent('download');
  await page.getByRole('link', {name: 'Download MP4'}).click();
  const artifact = testInfo.outputPath('automatic-ad.mp4');
  await (await firstDownload).saveAs(artifact);
  checkVideo(artifact, 10);

  const mediaSearchesBefore = sideEffects.mediaSearch;
  await page.getByRole('link', {name: 'Edit captions'}).click();
  await expect(page).toHaveURL(/\/captions\/[a-f0-9-]{36}$/);
  const editorUrl = page.url();
  const canvas = page.getByRole('group', {name: /^Video canvas/});
  const caption = canvas.locator('[data-caption-layer="caption-001"]');
  await expect(caption).toHaveCSS('font-family', /Adjacent TikTok Sans/);
  const loadedWeights = await page.evaluate(() => Promise.all([400, 600, 700, 800].map(async weight => {
    const faces = await document.fonts.load(`${weight} 64px "Adjacent TikTok Sans"`, 'Caption');
    return faces.filter(face => face.status === 'loaded').map(face => face.weight);
  })));
  expect(loadedWeights).toEqual([['400'], ['600'], ['700'], ['800']]);
  const startingBox = (await caption.boundingBox())!;
  const start = {x: startingBox.x + startingBox.width / 2, y: startingBox.y + startingBox.height / 2};
  await page.mouse.move(start.x, start.y);
  await page.mouse.down();
  await page.mouse.move(start.x + 26, start.y + 93, {steps: 12});
  await page.mouse.up();
  await expect.poll(async () => (await caption.boundingBox())!.y - startingBox.y).toBeGreaterThan(85);
  await expect.poll(async () => (await caption.boundingBox())!.x - startingBox.x).toBeGreaterThan(20);
  const dragged = (await caption.boundingBox())!;
  await canvas.press('Shift+ArrowDown');
  await expect.poll(async () => (await caption.boundingBox())!.y - dragged.y).toBeGreaterThan(8);

  const captionPosition = () => canvas.evaluate(stage => {
    const layer = stage.querySelector('[data-caption-layer="caption-001"]');
    if (!layer) throw new Error('The first caption is missing from the preview');
    const preview = stage.getBoundingClientRect();
    const label = layer.getBoundingClientRect();
    const center = {x: label.x + label.width / 2, y: label.y + label.height / 2};
    return {
      center, width: preview.width, height: preview.height,
      x: (center.x - preview.x) / preview.width, y: (center.y - preview.y) / preview.height,
    };
  });
  const desktopPosition = await captionPosition();
  await page.setViewportSize({width: 400, height: 844});
  const session = await page.context().newCDPSession(page);
  try {
    await session.send('Emulation.setTouchEmulationEnabled', {enabled: true});
    await caption.scrollIntoViewIfNeeded();
    // Wait for the Player's resize observer to finish scaling the caption to the new canvas.
    await expect.poll(async () => {
      const position = await captionPosition();
      return Math.hypot(position.x - desktopPosition.x, position.y - desktopPosition.y);
    }).toBeLessThan(0.005);
    const before = await captionPosition();
    const dx = -20, dy = 28;
    await session.send('Input.dispatchTouchEvent', {type: 'touchStart', touchPoints: [before.center]});
    await session.send('Input.dispatchTouchEvent', {
      type: 'touchMove', touchPoints: [{x: before.center.x + dx, y: before.center.y + dy}],
    });
    await session.send('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []});
    await expect.poll(async () => {
      const position = await captionPosition();
      return Math.hypot((position.x - before.x) * before.width - dx, (position.y - before.y) * before.height - dy);
    }).toBeLessThan(3);
  } finally {
    await session.send('Emulation.setTouchEmulationEnabled', {enabled: false});
    await session.detach();
  }
  await page.setViewportSize({width: 1440, height: 900});
  await page.getByLabel('Font family').selectOption('PUBLIC_SANS');
  await page.getByLabel('Font weight').selectOption('800');
  await page.getByLabel('Font size').press('End');
  await page.getByLabel('Background color').fill('#e4ffcf');
  await page.getByLabel('Text color').fill('#192840');
  await expect(caption).toHaveCSS('font-family', /Adjacent Public Sans/);
  await expect(caption).toHaveCSS('font-weight', '800');
  await expect(caption).toHaveCSS('font-size', '96px');
  await expect(caption).toHaveCSS('color', 'rgb(25, 40, 64)');
  expect(sideEffects).toMatchObject({captionRender: 0, production: 1, regenerate: 0, mediaSearch: mediaSearchesBefore});
  const preview = (await caption.boundingBox())!;
  const bounds = (await canvas.boundingBox())!;
  const expected = {
    left: (preview.x - bounds.x) / bounds.width * 1080,
    right: (preview.x + preview.width - bounds.x) / bounds.width * 1080,
    top: (preview.y - bounds.y) / bounds.height * 1920,
    bottom: (preview.y + preview.height - bounds.y) / bounds.height * 1920,
  };
  await page.screenshot({path: testInfo.outputPath('caption-editor.png')});
  await page.getByRole('button', {name: 'Apply changes and render'}).click();
  await expect(page).not.toHaveURL(productionUrl);
  await expect(page).toHaveURL(/\/videos\/[a-f0-9-]{36}$/);
  const updatedRenderId = new URL(page.url()).pathname.split('/').at(-1);
  expect(updatedRenderId).not.toBe(original.renderId);
  await expect(page.getByRole('heading', {name: 'Your video is ready'})).toBeVisible({timeout: renderTimeout});
  const {payload: updated, revision} = await (await page.request.get(`/api/backend/v1/video-specs/${original.specId}`)).json();
  expect(revision).toBe(2);
  expect(updated.background).toEqual(original.payload.background);
  expect(updated.captions).toEqual(original.payload.captions);
  expect(updated.caption_layout.layers[0].style).toMatchObject({
    font_family: 'PUBLIC_SANS', font_weight: 800, font_size: 96, background: '#e4ffcf',
  });
  await expect(page.getByRole('link', {name: 'Version 1 · Ready'})).toBeVisible();
  const secondDownload = page.waitForEvent('download');
  await page.getByRole('link', {name: 'Download MP4'}).click();
  const customized = testInfo.outputPath('automatic-ad-customized.mp4');
  await (await secondDownload).saveAs(customized);
  checkVideo(customized, 10);
  const position = updated.caption_layout.layers[0].position;
  const rendered = captionPixelBounds(customized, position.x * 1080, position.y * 1920);
  for (const side of ['top', 'left', 'bottom', 'right'] as const) {
    expect(Math.abs(rendered[side] - expected[side])).toBeLessThan(8);
  }
  await page.screenshot({path: testInfo.outputPath('automatic-ready.png')});
  await page.goto(editorUrl);
  await page.reload();
  await expect(caption).toHaveCSS('font-family', /Adjacent Public Sans/);
  await expect.poll(async () => (await caption.boundingBox())!.x).toBeCloseTo(preview.x, 0);
  await expect.poll(async () => (await caption.boundingBox())!.y).toBeCloseTo(preview.y, 0);
  expect(sideEffects).toEqual({extraction: 1, generation: 1, render: 0, production: 1, regenerate: 0,
    captionRender: 1, mediaSearch: mediaSearchesBefore});
  expect(browserErrors).toEqual([]);
});
