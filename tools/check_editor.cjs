/**
 * Optional browser regression check for the installed PLC-IDF CLI.
 *
 * Requires a bootstrapped local MatIEC, Node.js and Playwright Chromium.
 * Set PLCIDF_CLI for an explicit executable and PLCIDF_BROWSER_CHANNEL for
 * an installed Chrome channel. Only temporary memory-only projects are used.
 * Reports the first failed assertion, always closes its own servers. No PLC.
 */
"use strict";
const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const { mkdtempSync, rmSync, readFileSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const { chromium } = require("playwright");

const cli = process.env.PLCIDF_CLI || "plcidf";
const env = { ...process.env };
delete env.PLCIDF_OPEN_LINUX_STATE;

async function session(browser, root, mode, check) {
  const proc = spawn(cli, ["-C", root, "edit", mode, "--trace", "--sample-ms", "100", "--json"],
    { env, stdio: ["ignore", "pipe", "inherit"] });
  const lines = createInterface({ input: proc.stdout });
  const timeout = setTimeout(() => proc.kill("SIGINT"), 120000);
  const context = await browser.newContext({ viewport: { width: 1540, height: 960 } });
  const errors = [];
  context.on("page", page => {
    page.setDefaultTimeout(10000);
    page.on("pageerror", error => errors.push(error.message));
  });
  try {
    const [first] = await Promise.race([once(lines, "line"), once(proc, "exit")]);
    const receipt = JSON.parse(first);
    assert(receipt.ok && receipt.device_access === false);
    const page = await context.newPage();
    await page.goto(receipt.url);
    await page.waitForSelector("#draftgraph .network");
    await check(page, receipt);
    assert.deepEqual(errors, []);
  } finally {
    clearTimeout(timeout);
    await context.close();
    if (proc.exitCode === null && proc.signalCode === null) {
      const finished = once(proc, "exit");
      proc.kill("SIGINT");
      const hardStop = setTimeout(() => proc.kill("SIGTERM"), 10000);
      const [code] = await finished;
      clearTimeout(hardStop);
      assert.equal(code, 0);
    }
  }
}

async function checkDraft(page, sourceFile) {
  const source = readFileSync(sourceFile, "utf8");
  const rung = page.locator('#draftgraph [data-id="5"]');
  const draft = page.locator("#draft");
  const ready = () => rung.locator("[data-contact]").first().waitFor({ state: "attached" });
  const line = page.locator("#linewatch");
  await page.click('.point[data-key="FAULTED"]');
  await page.click('#numbers [data-line="25"]');
  assert.equal(await page.locator("#draftgraph .chosen").getAttribute("data-id"), "4");
  await page.click("#next");
  await page.click("#next");
  assert.match(await line.innerText(), /STARTUP_DELAY.ET = 40 ms/);
  await page.click("#next");
  assert.match(await line.innerText(), /STARTUP_DELAY.Q = 1/);
  await rung.locator('[data-contact="1"]').click();
  assert.match(await line.innerText(), /MOTOR = 1/);
  await page.click('[data-op="toggle"]');
  await page.waitForFunction(() => document.getElementById("draft").value.includes("MOTOR := requested AND NOT startup_delay.Q;"));
  assert.match(await line.innerText(), /MOTOR = 未知/);
  await page.click("#undo");
  await ready();
  assert.equal(await draft.inputValue(), source);
  await page.locator('.point[data-key="PERMISSIVE"]').dragTo(rung.locator('[data-contact="0"]'));
  await page.waitForFunction(() => document.getElementById("draft").value.includes("MOTOR := PERMISSIVE AND"));
  await page.click("#undo");
  await ready();
  await draft.fill(source.replace("T#60ms", "T#100ms"));
  await page.waitForFunction(() => document.getElementById("draftgraph").textContent.includes("T#100ms"));
  await page.click("#verify");
  await page.waitForFunction(() => document.getElementById("ednote").textContent.includes("条断言"), null, { timeout: 60000 });
  assert.equal(await page.locator("#scenario-state").textContent(), "失败");
  assert.equal(readFileSync(sourceFile,"utf8"), source);
  await page.click("#undo");
  await ready();
  await page.click("#verify");
  await page.waitForFunction(() => document.getElementById("ednote").textContent.includes("56/56"), null, { timeout: 60000 });
  await page.click('[data-tab="events"]');
  assert.equal(await page.locator(".event-row").count(), 6);
  await page.click('[data-tab="edit"]');
  await page.setViewportSize({ width: 390, height: 844 });
  assert(await draft.isVisible() && await rung.isVisible());
}

async function checkLive(page, receipt) {
  const old = await page.context().newPage();
  await old.goto(receipt.url);
  const active = () => Number(document.querySelector('.point[data-key="COUNTER"] .value')?.textContent) > 0;
  await old.waitForFunction(active);
  const draft = page.locator("#draft");
  await draft.fill((await draft.inputValue()).replace("+ 1;", "+ 3;"));
  await page.waitForFunction(() => document.getElementById("draftgraph").textContent.includes("COUNTER + 3"));
  assert((await page.locator("#draftgraph").innerText()).includes("未知"));
  assert(await page.locator("#restartLocal").isDisabled());
  await page.click("#save");
  await page.click("#restartLocal");
  await page.waitForFunction(prev => JSON.parse(document.getElementById("data").textContent).run_id !== prev,
    receipt.run_id, { timeout: 60000 });
  await page.waitForFunction(active);
  await old.waitForFunction(() => document.getElementById("status").textContent.includes("切换"));
  await old.waitForFunction(() => document.getElementById("draft").value.includes("+ 3;"));
  const point = '.point[data-key="COUNTER"] .value';
  assert.equal(await old.locator(point).innerText(), "未知");
  await page.click('#numbers [data-line="7"]');
  await page.click("#play");
  const scan = Number((await page.locator("#scan").innerText()).slice(1));
  assert.equal(Number(await page.locator(point).innerText()), scan * 3);
  assert.equal(await page.locator("#linewatch .value").innerText(), "COUNTER = "+scan*3);
  await page.click("#play");
  await page.context().setOffline(true);
  await page.waitForFunction(sel => document.querySelector(sel).textContent === "未知", point);
  assert.equal(await page.locator("#linewatch .value").innerText(), "COUNTER = 未知");
  await page.context().setOffline(false);
  await page.waitForFunction(active);
}

(async () => {
  const browser = await chromium.launch({ headless: true, channel: process.env.PLCIDF_BROWSER_CHANNEL || undefined });
  const root = mkdtempSync(join(tmpdir(), "plcidf-editor-"));
  try {
    for (const template of ["motor", "counter"]) {
      const dir = join(root, template);
      execFileSync(cli, ["init", dir, "--template", template, "--json"], { env, timeout: 30000 });
      if (template === "motor") await session(browser, dir, "--verify", p => checkDraft(p, join(dir, "main.st")));
      else await session(browser, dir, "--live", checkLive);
    }
    console.log("ST/LD editing, drag, replay, trace, local restart and stale tabs passed");
  } finally {
    await browser.close();
    rmSync(root, { recursive: true, force: true });
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
