#!/usr/bin/env node
// Demo capture recorder: one raw video per scene, 1920x1080.
//
// Runs in CI against the local-mode frontend (vite dev on :5173) and
// the seeded backend. Playwright is imported from the frontend's
// node_modules, never installed separately for this script.
//
// Per scene it writes, under CAPTURE_OUT (default: ./out next to this
// script):
//   raw-<scene>/*.webm        the recorded video (1920x1080, DSF 1)
//   clicks-<scene>.json       {scene, offset, clicks:[{t,x,y,label}]}
//                             t is seconds from the scene start mark,
//                             offset is where that mark sits in the raw
//                             video, so post can trim the warm-up.
//   shots/<scene>.png         1920x1080 still from the recording page
//   shots/<scene>@2x.png      same page from a separate DSF-2 context
//
// A scene that cannot find its selector fails loudly in the log and
// in summary.json, and the remaining scenes still record. Exit code
// is non-zero only when every scene failed.
//
// Env: CAPTURE_OUT, SEED_JSON, FRONTEND_URL (default
// http://127.0.0.1:5173), SCENES (comma list, default all),
// PLAYWRIGHT_MODULE (explicit path to playwright's index.mjs).

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const OUT = process.env.CAPTURE_OUT || path.join(SCRIPT_DIR, 'out');
const FRONTEND = (process.env.FRONTEND_URL || 'http://127.0.0.1:5173').replace(/\/$/, '');
const W = 1920;
const H = 1080;

async function loadPlaywright() {
  const candidates = [];
  if (process.env.PLAYWRIGHT_MODULE) candidates.push(process.env.PLAYWRIGHT_MODULE);
  // frontend/node_modules relative to wherever this script landed in
  // the repo, and relative to the working directory CI runs it from.
  for (const base of [SCRIPT_DIR, process.cwd()]) {
    let dir = base;
    for (let i = 0; i < 5; i++) {
      candidates.push(path.join(dir, 'frontend/node_modules/playwright/index.mjs'));
      candidates.push(path.join(dir, 'node_modules/playwright/index.mjs'));
      dir = path.dirname(dir);
    }
  }
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      console.log(`[record] playwright from ${candidate}`);
      return import(pathToFileURL(candidate).href);
    }
  }
  console.log('[record] playwright from bare specifier');
  return import('playwright');
}

function readSeed() {
  const candidates = [
    process.env.SEED_JSON,
    path.join(SCRIPT_DIR, 'seed.json'),
    path.join(OUT, 'seed.json'),
    path.join(process.cwd(), 'seed.json'),
  ].filter(Boolean);
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      console.log(`[record] seed from ${candidate}`);
      return JSON.parse(fs.readFileSync(candidate, 'utf8'));
    }
  }
  throw new Error(`seed.json not found (looked in ${candidates.join(', ')}); run seed.py first`);
}

const seed = readSeed();
const WS_ID = seed.workspace_id;
const WS_NAME = seed.workspace_name || 'Demo Workspace';
const WORKFLOW_ID = seed.workflow_id;

// Injected cursor: 34px arrow, smooth arc moves, click ripple. The
// real mouse still does the clicking; this is only what the video
// shows, since headless recording has no OS cursor.
function initScript(ws) {
  try {
    localStorage.setItem(
      'agentos-workspace',
      JSON.stringify({
        state: {
          selectedWorkspaceId: ws.id,
          selectedWorkspaceName: ws.name,
          selectedWorkspaceMode: 'signed-in',
        },
        version: 2,
      }),
    );
  } catch (e) { /* storage unavailable, app falls back to its default */ }
  const install = () => {
    if (document.getElementById('demo-cursor')) return;
    const c = document.createElement('div');
    c.id = 'demo-cursor';
    c.style.cssText =
      'position:fixed;left:0;top:0;width:34px;height:34px;z-index:2147483647;' +
      'pointer-events:none;transform:translate(960px,540px);' +
      'filter:drop-shadow(0 2px 5px rgba(0,0,0,.55))';
    c.innerHTML =
      '<svg width="34" height="34" viewBox="0 0 24 24">' +
      '<path d="M4 2 L20 12 L12.5 13.5 L9.5 21 Z" fill="#fff" stroke="#111" ' +
      'stroke-width="1.6" stroke-linejoin="round"/></svg>';
    document.documentElement.appendChild(c);
    let x = 960;
    let y = 540;
    window.__demoMove = (tx, ty, ms) =>
      new Promise((resolve) => {
        const sx = x;
        const sy = y;
        const dx = tx - sx;
        const dy = ty - sy;
        const dist = Math.hypot(dx, dy) || 1;
        const arc = Math.min(52, dist * 0.12);
        const px = -dy / dist;
        const py = dx / dist;
        const t0 = performance.now();
        const step = (now) => {
          const t = Math.min(1, (now - t0) / ms);
          const e = t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
          const a = Math.sin(t * Math.PI) * arc;
          x = sx + dx * e + px * a;
          y = sy + dy * e + py * a;
          c.style.transform = `translate(${x - 4}px,${y - 3}px)`;
          if (t < 1) requestAnimationFrame(step);
          else resolve();
        };
        requestAnimationFrame(step);
      });
    addEventListener(
      'mousedown',
      (e) => {
        const r = document.createElement('div');
        r.style.cssText =
          `position:fixed;left:${e.clientX - 16}px;top:${e.clientY - 16}px;` +
          'width:32px;height:32px;border:3px solid #f5b921;border-radius:50%;' +
          'z-index:2147483646;pointer-events:none;opacity:.95';
        document.documentElement.appendChild(r);
        r.animate(
          [
            { transform: 'scale(.5)', opacity: 0.95 },
            { transform: 'scale(2.4)', opacity: 0 },
          ],
          { duration: 420, easing: 'ease-out' },
        ).onfinish = () => r.remove();
      },
      true,
    );
  };
  if (document.readyState === 'loading') addEventListener('DOMContentLoaded', install);
  else install();
  new MutationObserver(install).observe(document.documentElement, { childList: true });
}

class Scene {
  constructor(page, name) {
    this.page = page;
    this.name = name;
    this.t0 = Date.now();
    this.offset = 0;
    this.clicks = [];
  }
  now() {
    return (Date.now() - this.t0) / 1000 - this.offset;
  }
  // Warm-up (page load, pre-navigation) happens before start(); the
  // offset tells post where the real scene begins in the raw video.
  async start() {
    await this.page.waitForTimeout(700);
    this.offset = (Date.now() - this.t0) / 1000;
    console.log(`[record] ${this.name}: start mark at ${this.offset.toFixed(1)}s`);
  }
  async go(route) {
    await this.page.goto(FRONTEND + route, { waitUntil: 'domcontentloaded' });
  }
  async waitText(text, timeout = 20000) {
    await this.page.getByText(text, { exact: false }).first().waitFor({ timeout });
  }
  async moveTo(x, y, ms = 750) {
    await this.page.evaluate(([mx, my, m]) => window.__demoMove(mx, my, m), [x, y, ms]);
    await this.page.mouse.move(x, y);
  }
  async clickLoc(locator, label, ms = 750) {
    await locator.scrollIntoViewIfNeeded().catch(() => {});
    await this.page.waitForTimeout(250);
    const box = await locator.boundingBox();
    if (!box) throw new Error(`no bounding box for ${label}`);
    const x = box.x + box.width / 2;
    const y = box.y + box.height / 2;
    await this.moveTo(x, y, ms);
    await this.page.waitForTimeout(340);
    this.clicks.push({ t: +this.now().toFixed(2), x: Math.round(x), y: Math.round(y), label });
    console.log(`[record] ${this.name}: click ${label} at ${Math.round(x)},${Math.round(y)}`);
    await this.page.mouse.down();
    await this.page.waitForTimeout(90);
    await this.page.mouse.up();
    await this.page.waitForTimeout(350);
  }
  async typeInto(locator, label, text) {
    await this.clickLoc(locator, label, 650);
    await locator.pressSequentially(text, { delay: 42 });
    await this.page.waitForTimeout(400);
  }
  async scroll(dy, ms = 900) {
    await this.page.mouse.wheel(0, dy);
    await this.page.waitForTimeout(ms);
  }
  hold(ms) {
    return this.page.waitForTimeout(ms);
  }
}

// Each scene: warm-up navigation, start(), then the recorded action.
// `shot` is the route + wait used for the @2x still.
const SCENES = {
  async dashboard(s) {
    await s.go('/');
    await s.waitText('Tokens Processed');
    await s.start();
    await s.hold(900);
    await s.moveTo(1150, 360, 1000); // stat cards
    await s.hold(1100);
    await s.moveTo(700, 620, 850);
    await s.hold(700);
    await s.scroll(520, 1100); // recent runs
    await s.moveTo(1100, 700, 800);
    await s.hold(1300);
    await s.scroll(-900, 900); // back to the top for the still
    await s.moveTo(1150, 360, 700);
    await s.hold(900);
  },

  async agents(s) {
    await s.go('/agents');
    await s.waitText('Support Hero');
    await s.start();
    await s.hold(900);
    await s.moveTo(900, 420, 800);
    await s.hold(600);
    await s.clickLoc(s.page.getByText('Support Hero', { exact: true }).first(), 'agent-card', 800);
    await s.waitText('Open in Playground');
    await s.hold(800);
    await s.moveTo(1050, 430, 800);
    await s.hold(700);
    await s.scroll(420, 1000);
    await s.hold(900);
  },

  async canvas(s) {
    if (!WORKFLOW_ID) throw new Error('seed.json has no workflow_id');
    await s.go(`/workflows/${WORKFLOW_ID}`);
    await s.waitText(seed.workflow_name || 'Launch Brief Pipeline');
    await s.page.getByText('Canvas', { exact: true }).first().click();
    await s.page.locator('.react-flow__node').first().waitFor({ timeout: 20000 });
    await s.hold(1200); // fitView settles
    // Back to Overview so the recorded scene opens the canvas itself.
    await s.page.getByText('Overview', { exact: true }).first().click().catch(() => {});
    await s.hold(600);
    await s.start();
    await s.hold(700);
    await s.clickLoc(s.page.getByText('Canvas', { exact: true }).first(), 'canvas-tab', 650);
    await s.page.locator('.react-flow__node').first().waitFor({ timeout: 20000 });
    await s.hold(1200);
    // Fit view shrinks the nodes; zoom in twice on the real control so
    // node labels stay readable in the recording.
    const zoomIn = s.page.locator('.react-flow__controls-zoomin');
    for (let i = 0; i < 2; i++) {
      await s.clickLoc(zoomIn, 'canvas-zoomin', 550);
      await s.hold(450);
    }
    const node = s.page.locator('.react-flow__node', { hasText: 'Write brief' }).first();
    await s.clickLoc(node, 'canvas-node-write-brief', 800);
    const toggle = s.page.getByTestId('map-field-toggle-input');
    await toggle.waitFor({ timeout: 15000 }).catch(() => {
      throw new Error('Map a field toggle not found in inspector (pre-v0.4.23 build?)');
    });
    await s.hold(700);
    await s.clickLoc(toggle, 'map-a-field', 700);
    const list = s.page.getByTestId('map-field-list-input');
    await list.waitFor({ timeout: 10000 });
    await s.hold(900);
    // Pick the upstream research output; fall back to any field chip
    // that is not the trigger/workflow input already in the prompt.
    let chip = list.getByRole('button', { name: /Research topic/ }).first();
    if ((await chip.count()) === 0) chip = list.locator('button').last();
    await s.clickLoc(chip, 'map-field-chip', 700);
    await s.hold(600);
    const promptValue = await s.page.getByTestId('inspector-field-input').inputValue();
    if (!promptValue.includes('{{')) {
      throw new Error(`no {{...}} token in inspector after mapping: ${promptValue.slice(0, 200)}`);
    }
    console.log(`[record] canvas: inspector input now: ${promptValue.split('\n')[0]}`);
    await s.moveTo(1500, 620, 750);
    await s.hold(1500);
  },

  async playground(s) {
    await s.go('/playground');
    await s.waitText('Run inspector');
    await s.start();
    await s.hold(700);
    const select = s.page.getByLabel('Agent to test');
    await select.waitFor({ timeout: 15000 });
    const box = await select.boundingBox();
    if (box) {
      await s.moveTo(box.x + box.width / 2, box.y + box.height / 2, 700);
      await s.hold(350);
      s.clicks.push({
        t: +s.now().toFixed(2),
        x: Math.round(box.x + box.width / 2),
        y: Math.round(box.y + box.height / 2),
        label: 'playground-agent-select',
      });
    }
    await select.selectOption({ label: 'Support Hero' });
    await s.hold(700);
    const input = s.page.getByPlaceholder(/Type a message/);
    await s.typeInto(input, 'playground-input', 'Where is my order ORD-1234?');
    await s.clickLoc(s.page.getByLabel('Send message'), 'playground-run', 600);
    await s.moveTo(1520, 480, 850); // run inspector / trace side
    await s.page
      .getByText('on its way', { exact: false })
      .first()
      .waitFor({ timeout: 60000 })
      .catch(() => {
        throw new Error('playground answer never arrived (mock LLM or provider down?)');
      });
    await s.hold(900);
    await s.moveTo(1520, 680, 700); // trace steps, tokens, cost
    await s.hold(1600);
  },

  async connectors(s) {
    await s.go('/connectors');
    await s.waitText('connected in this workspace');
    await s.start();
    await s.hold(1000);
    await s.moveTo(800, 520, 850);
    await s.hold(800);
    await s.scroll(560, 1100);
    await s.moveTo(1100, 600, 800);
    await s.hold(900);
    await s.scroll(560, 1100);
    await s.hold(1200);
    // Catalog only: nothing is connected in this scene, on purpose.
  },

  async knowledge(s) {
    await s.go('/knowledge');
    await s.page.getByTestId('knowledge-search-input').waitFor({ timeout: 20000 }).catch(() => {
      throw new Error('knowledge page not found (pre-v0.4.23 build?)');
    });
    await s.start();
    await s.hold(800);
    await s.scroll(1400, 1100); // documents list, refund-policy.md
    await s.waitText('refund-policy.md', 10000);
    await s.moveTo(950, 640, 800);
    await s.hold(1000);
    await s.scroll(-1400, 900); // back to Test search
    await s.typeInto(
      s.page.getByTestId('knowledge-search-input'),
      'knowledge-search-input',
      'What is the refund policy?',
    );
    await s.clickLoc(s.page.getByTestId('knowledge-search'), 'knowledge-search', 600);
    await s.page.getByTestId('knowledge-citation').first().waitFor({ timeout: 20000 }).catch(() => {
      throw new Error('no citation returned for refund policy search');
    });
    await s.scroll(320, 800);
    await s.moveTo(950, 620, 750);
    await s.hold(1700);
  },

  async members(s) {
    await s.go('/members');
    await s.waitText('Members');
    await s.start();
    await s.hold(1000);
    await s.moveTo(950, 480, 850);
    await s.hold(900);
    await s.scroll(420, 1000); // pending invite row, if seeded
    await s.moveTo(950, 620, 750);
    await s.hold(1300);
  },

  async settings(s) {
    await s.go('/settings');
    await s.waitText('Settings');
    await s.start();
    await s.hold(800);
    await s.clickLoc(s.page.getByRole('tab', { name: 'API Keys' }), 'settings-api-keys', 700);
    await s.hold(1400);
    await s.moveTo(1000, 560, 800);
    await s.hold(800);
    await s.clickLoc(s.page.getByRole('tab', { name: 'About' }), 'settings-about', 700);
    await s.waitText('Current version', 15000);
    await s.moveTo(1000, 560, 800);
    await s.hold(1600);
  },

  async budget(s) {
    await s.go('/budget');
    await s.waitText('Budget & Cost Alerts');
    await s.start();
    await s.hold(1000);
    await s.moveTo(1050, 460, 850); // monthly / daily usage bars
    await s.hold(1000);
    await s.scroll(560, 1100); // cost breakdown by agent
    await s.moveTo(1000, 640, 800);
    await s.hold(1500);
  },
};

// Route + readiness text for the @2x still of each scene.
const SHOTS = {
  dashboard: ['/', 'Tokens Processed'],
  agents: ['/agents', 'Support Hero'],
  canvas: [`/workflows/${WORKFLOW_ID}`, seed.workflow_name || 'Launch Brief Pipeline'],
  playground: ['/playground', 'Run inspector'],
  connectors: ['/connectors', 'connected in this workspace'],
  knowledge: ['/knowledge', 'Documents agents can cite'],
  members: ['/members', 'Members'],
  settings: ['/settings?tab=api-keys', 'Settings'],
  budget: ['/budget', 'Budget & Cost Alerts'],
};

async function recordScene(browser, name) {
  const rawDir = path.join(OUT, `raw-${name}`);
  fs.mkdirSync(rawDir, { recursive: true });
  fs.mkdirSync(path.join(OUT, 'shots'), { recursive: true });
  const ctx = await browser.newContext({
    viewport: { width: W, height: H },
    deviceScaleFactor: 1,
    recordVideo: { dir: rawDir, size: { width: W, height: H } },
    colorScheme: 'dark',
  });
  await ctx.addInitScript(initScript, { id: WS_ID, name: WS_NAME });
  const page = await ctx.newPage();
  page.on('pageerror', (err) => console.log(`[record] ${name}: pageerror ${err.message}`));
  const scene = new Scene(page, name);
  let error = null;
  try {
    await SCENES[name](scene);
    await page.screenshot({ path: path.join(OUT, 'shots', `${name}.png`) });
  } catch (err) {
    error = err;
    console.error(`[record] ${name}: FAIL ${err.message}`);
    await page
      .screenshot({ path: path.join(OUT, 'shots', `${name}-failed.png`) })
      .catch(() => {});
  }
  const duration = scene.now();
  fs.writeFileSync(
    path.join(OUT, `clicks-${name}.json`),
    JSON.stringify(
      { scene: name, offset: +scene.offset.toFixed(2), duration: +duration.toFixed(2), clicks: scene.clicks },
      null,
      2,
    ) + '\n',
  );
  await ctx.close(); // flushes the video file
  const videos = fs.readdirSync(rawDir).filter((f) => f.endsWith('.webm'));
  console.log(
    `[record] ${name}: ${error ? 'FAILED' : 'ok'} duration=${duration.toFixed(1)}s ` +
      `clicks=${scene.clicks.length} videos=${videos.join(',') || 'none'}`,
  );
  return { scene: name, ok: !error, error: error ? error.message : null, videos };
}

async function shot2x(browser, name) {
  const [route, readyText] = SHOTS[name];
  const ctx = await browser.newContext({
    viewport: { width: W, height: H },
    deviceScaleFactor: 2,
    colorScheme: 'dark',
  });
  await ctx.addInitScript(initScript, { id: WS_ID, name: WS_NAME });
  try {
    const page = await ctx.newPage();
    await page.goto(FRONTEND + route, { waitUntil: 'domcontentloaded' });
    await page.getByText(readyText, { exact: false }).first().waitFor({ timeout: 20000 });
    if (name === 'canvas') {
      await page.getByText('Canvas', { exact: true }).first().click();
      await page.locator('.react-flow__node').first().waitFor({ timeout: 20000 });
    }
    await page.waitForTimeout(1200);
    await page.screenshot({ path: path.join(OUT, 'shots', `${name}@2x.png`) });
    console.log(`[record] ${name}: @2x shot saved`);
    return { scene: name, ok: true };
  } catch (err) {
    console.error(`[record] ${name}: @2x shot FAIL ${err.message}`);
    return { scene: name, ok: false, error: err.message };
  } finally {
    await ctx.close();
  }
}

async function main() {
  const requested = (process.env.SCENES || Object.keys(SCENES).join(','))
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  for (const name of requested) {
    if (!SCENES[name]) throw new Error(`unknown scene ${name}; known: ${Object.keys(SCENES).join(', ')}`);
  }
  fs.mkdirSync(OUT, { recursive: true });
  const { chromium } = await loadPlaywright();
  const browser = await chromium.launch({
    args: ['--no-sandbox', '--force-color-profile=srgb'],
  });
  const results = [];
  try {
    for (const name of requested) {
      results.push(await recordScene(browser, name));
    }
    for (const name of requested) {
      const shot = await shot2x(browser, name);
      const row = results.find((r) => r.scene === name);
      if (row) row.shot2x = shot.ok;
    }
  } finally {
    await browser.close();
  }
  fs.writeFileSync(path.join(OUT, 'summary.json'), JSON.stringify(results, null, 2) + '\n');
  const ok = results.filter((r) => r.ok).length;
  console.log(`[record] done: ${ok}/${results.length} scenes ok -> ${OUT}`);
  if (ok === 0) process.exit(1);
}

main().catch((err) => {
  console.error(`[record] FAIL: ${err.stack || err.message}`);
  process.exit(1);
});
