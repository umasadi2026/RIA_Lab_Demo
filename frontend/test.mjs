// Run only with the disposable launcher. Preserves all previous test sessions.
import { chromium } from "playwright-core";
import { PDFDocument } from "pdf-lib";
import assert from "node:assert/strict";
import fs from "node:fs";
import { createHash } from "node:crypto";
const dir = "../runtime/wp13d_v1/browser-" + Date.now();
fs.mkdirSync(dir, { recursive: true });
const base = "http://127.0.0.1:8130/";
const browser = await chromium.launch({
  executablePath: "C:/Program Files/Google/Chrome/Application/chrome.exe",
  args: ["--disable-background-networking"],
});
const ctx = await browser.newContext({
  viewport: { width: 1440, height: 900 },
});
const page = await ctx.newPage();
page.setDefaultTimeout(7000);
const log = (...v) => {
  console.log(...v);
  fs.appendFileSync(dir + "/checks.txt", v.join(" ") + "\n");
};
log(dir);
const writes = [],
  errors = [];
ctx.on("page", (p) => p.on("pageerror", (e) => errors.push(e.message)));
page.on("pageerror", (e) => errors.push(e.message));
ctx.on("request", (req) => {
  if (req.method() === "POST") writes.push(req.url());
});
ctx.on("response", (r) => {
  if (r.url().startsWith(base))
    fs.appendFileSync(
      dir + "/http.txt",
      r.request().method() + " " + r.url() + " " + r.status() + "\n",
    );
});
const button = (name, p = page) => p.getByRole("button", { name, exact: true });
const txt = (name, p = page) =>
  p.getByText(name, { exact: true }).first().waitFor();
const click = (name, p = page) => button(name, p).click();
const open = (n, p = page) => p.getByLabel("Open CLM-00" + n).click();
async function shot(n) {
  await page.mouse.move(1, 1);
  assert(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
    "viewport overflow " + n,
  );
  await page.screenshot({ path: dir + "/" + n + ".png", fullPage: true });
}
const list = async () => {
  await page.getByRole("link", { name: "Command Center" }).click();
  await txt("Total claims");
};
const review = async () => {
  await page.getByRole("link", { name: "Human review", exact: true }).click();
  await txt("Supporting evidence");
  await txt("Investigation Summary");
  assert.equal(await page.getByText("Welcome Uma", { exact: true }).count(), 0);
  assert.deepEqual(await page.locator(".brief h3").allTextContents(), [
    "What happened?",
    "What did we find?",
    "What do you need to do?",
  ]);
};
const investigate = async (n) => {
  await open(n);
  await click("Start investigation");
  await txt("Agent Workflow");
  await review();
};
async function decide(choice, confirm = true) {
  await page.getByLabel(choice, { exact: true }).check();
  assert(await button("Record decision").isDisabled());
  await page
    .getByLabel("Reason for decision")
    .fill("Synthetic browser control");
  if (confirm) {
    assert(await button("Record decision").isDisabled());
    await page.getByRole("checkbox").check();
  }
  await click("Record decision");
  await txt("Decision recorded");
}
async function reset() {
  await click("Reset Demo");
  await click("Confirm reset");
  await page.getByText(/Demo session changed/).waitFor();
  await txt("Not started");
  assert.equal(await page.evaluate(() => sessionStorage.getItem("workflow")), null);
}
try {
  await page.goto(base);
  await txt("Explore");
  await shot("01-welcome");
  await click("Explore");
  await txt("Total claims");
  await reset();
  await page.reload();
  await txt("Total claims");
  assert.equal(await page.locator("tbody tr").count(), 10);
  for (let v of ["$8,000", "$1,600", "$6,400", "Gross charges $12,000"])
    assert((await page.locator(".cards").innerText()).includes(v), v);
  assert.equal(await page.getByText("Welcome Uma", { exact: true }).count(), 1);
  await shot("02-queue");
  const displayWrites = writes.length;
  await page.getByRole("link", { name: "Agent Hub" }).click();
  const cards = page.locator(".agentCard");
  await cards.first().waitFor();
  assert.equal(await cards.count(), 5);
  for (const card of await cards.all()) {
    await page.locator(".hub dialog").evaluate((modal) => {
      window.profileAtFocus = null;
      modal.addEventListener("focus", () => {
        const label = document.getElementById(modal.getAttribute("aria-labelledby"));
        window.profileAtFocus = [label.querySelector("strong").textContent, modal.querySelector(".profile").textContent];
      }, { capture: true, once: true });
      window.profileClosed = new Promise((resolve) => modal.addEventListener("close", () => resolve(true), { once: true }));
    });
    await card.focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog");
    await dialog.waitFor();
    assert((await dialog.innerText()).includes(await card.locator("strong").innerText()));
    assert.deepEqual(await page.evaluate(() => window.profileAtFocus), [
      await card.locator("strong").innerText(),
      await dialog.locator(".profile").textContent(),
    ]);
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    await page.evaluate(() => window.profileClosed);
    assert(await card.evaluate((el) => document.activeElement === el));
  }
  await list();
  assert.equal(writes.length, displayWrites);
  await click("Paid 2");
  assert.equal(await page.locator("tbody tr").count(), 2);
  await open(9);
  await txt("Not required");
  assert.equal(await button("Start investigation").count(), 0);
  await page.reload();
  await txt("Not required");
  await list();
  assert.equal(await page.locator("tbody tr").count(), 2);
  await click("All 10");
  await page.getByLabel("Search claims").fill("Lane");
  assert.equal(await page.locator("tbody tr").count(), 1);
  await page.getByLabel("Search claims").clear();
  await page.getByRole("button", { name: /Patient/ }).click();
  assert.equal(
    await page.locator("tbody td").first().innerText(),
    "Avery Lane",
  );
  const before = writes.length;
  await open(1);
  await txt("Start investigation");
  assert.equal(writes.length, before);
  await shot("03-open");
  log(
    "PASS portfolio, filter, search, sort, paid suppression and read-only open",
  );
  await page.route(
    "**/investigate",
    async (route) => {
      const r = await route.fetch();
      await new Promise((r) => setTimeout(r, 1250));
      await route.fulfill({ response: r });
    },
    { times: 1 },
  );
  await button("Start investigation").dblclick();
  await page.getByText(/Investigation requested/).waitFor();
  await shot("04-wait");
  await txt("Agent Workflow");
  assert.equal(writes.length, before + 1);
  await click("Next step");
  await txt("Step 2 of 6");
  await click("Next step");
  await txt("Step 3 of 6");
  const picked = await page.locator(".sequence [aria-pressed=true]").getAttribute("data-step");
  assert(picked);
  assert.equal(await page.locator(".inspector [data-invocation]").getAttribute("data-invocation"), picked);
  await shot("05-workflow");
  await click("Activity Timeline");
  await txt("Step 3 of 6");
  assert.equal(await page.locator(".timeline .selected").first().getAttribute("data-step"), picked);
  await shot("06-timeline");
  await click("Agent Workflow");
  await txt("Step 3 of 6");
  log("PASS single start, saved workflow, timeline and selected decision");
  await review();
  await txt("Proposed correction");
  assert.equal(await page.locator("input:checked").count(), 0);
  assert.match(await page.locator(".brief").innerText(), /blank.*AUTH-4601/);
  await shot("07-review");
  await page.getByRole("button", { name: /DOC-005/ }).click();
  await page.locator("iframe").waitFor();
  await click("Close original");
  await decide("Approve simulation");
  await page.reload();
  await txt("Decision recorded");
  assert.match(await page.locator(".brief").innerText(), /Resume/);
  await shot("08-decision");
  assert.equal(await button("Preview PDF").count(), 0);
  const n = writes.length;
  await button("Resume").dblclick();
  await txt("Simulated correction prepared");
  assert.equal(writes.length, n + 1);
  assert.equal(await page.locator("tr.changed").count(), 1);
  await txt("Preview PDF");
  await shot("09-comparison");
  await click("Preview PDF");
  const url = await page.locator("iframe").getAttribute("src");
  const bytes = Buffer.from(
    await page.evaluate(
      async (u) =>
        Array.from(new Uint8Array(await (await fetch(u)).arrayBuffer())),
      url,
    ),
  );
  const file = page.waitForEvent("download");
  await page.getByRole("dialog").getByText("Download PDF").click();
  await (await file).saveAs(dir + "/simulation.pdf");
  assert(bytes.equals(fs.readFileSync(dir + "/simulation.pdf")));
  assert.equal((await PDFDocument.load(bytes)).getPageCount(), 1);
  await page.waitForTimeout(850);
  await shot("10-preview");
  await click("Close preview");
  await page.reload();
  await txt("Simulated correction prepared");
  log(
    "PASS decision, separate resume, persisted comparison and identical PDF SHA256",
    createHash("sha256").update(bytes).digest("hex"),
  );
  await page.setViewportSize({ width: 1280, height: 720 });
  await list();
  await investigate(8);
  await txt("Conflicting evidence");
  await txt("Record AR-005");
  await txt("Record AR-006");
  assert.equal(await page.getByLabel("Approve simulation").count(), 0);
  assert.match(
    await page.locator(".brief").innerText(),
    /AR-005.*approved.*AR-006.*cancelled/i,
  );
  await shot("11-conflict");
  await decide("Request clarification");
  await click("Resume");
  await txt("Case remains on hold");
  await shot("13-hold");
  await list();
  await investigate(2);
  await txt("Document verification required");
  assert.match(
    await page.locator(".brief").innerText(),
    /DOC-001.*Nov 5, 2026/,
  );
  await shot("12-document");
  await page.getByRole("button", { name: /DOC-001/ }).click();
  await page.locator("iframe").waitFor();
  await click("Close original");
  assert.equal(await page.getByLabel("Approve simulation").count(), 0);
  await decide("Request evidence", false);
  await click("Resume");
  await txt("Case remains on hold");
  log(
    "PASS conflicting and document evidence, no approval or automatic release",
  );
  await list();
  await investigate(3);
  await decide("Reject", false);
  await click("Resume");
  await txt("Correction rejected");
  await page.reload();
  await txt("Correction rejected");
  assert.equal(await button("Preview PDF").count(), 0);
  await list();
  await shot("14-updated");
  await txt("$6,400");
  log("PASS rejection and unchanged finances");
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  const y = await page.evaluate(() => scrollY);
  await open(7);
  await txt("Start investigation");
  await list();
  log("Scroll before / on return", y, await page.evaluate(() => scrollY));
  assert(y > 0);
  await page.waitForFunction((y) => scrollY === y, y);
  await click("Reset Demo");
  await click("Cancel");
  await txt("Rejected");
  const stale = await ctx.newPage();
  await stale.goto(base + "#case/CLM-007");
  await txt("Start investigation", stale);
  await reset();
  const refused = stale.waitForResponse((r) =>
    r.url().endsWith("/investigate"),
  );
  await click("Start investigation", stale);
  assert.equal((await refused).status(), 409);
  await stale.getByRole("alert").waitFor();
  await txt("Total claims", stale);
  await stale.close();
  log("PASS scroll return, reset confirmation, stale tab refusal");
  await open(4);
  await txt("Start investigation");
  const i = writes.length;
  await page.route(
    "**/investigate",
    async (r) => {
      await r.fetch();
      await r.abort();
    },
    { times: 1 },
  );
  await click("Start investigation");
  await txt("Agent Workflow");
  await page.getByRole("alert").waitFor();
  assert.equal(writes.length, i + 1);
  await list();
  await page.route(
    "**/demo/reset",
    async (r) => {
      await r.fetch();
      await r.abort();
    },
    { times: 1 },
  );
  await click("Reset Demo");
  await click("Confirm reset");
  await page.getByText(/Demo session changed/).waitFor();
  assert.equal(writes.length, i + 2);
  assert.equal(await page.getByText("Not started", { exact: true }).count(), 8);
  log("PASS lost post-commit responses, reload without repeat");
  await page.route(
    "**/cases",
    (r) =>
      r.fulfill({
        status: 503,
        json: { message: "Demo storage is unavailable." },
      }),
    { times: 1 },
  );
  await page.reload();
  await txt("Reload");
  await click("Reload");
  await txt("Total claims");
  assert.deepEqual(errors, []);
  log("PASS controlled storage error and recovery, no browser exceptions");
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  await page.route(
    "**/cases/CLM-006",
    async (r) => {
      const saved = await r.fetch();
      await gate;
      await r.fulfill({ response: saved });
    },
    { times: 1 },
  );
  const requested = page.waitForRequest((r) => r.url().endsWith("/CLM-006"));
  await open(6);
  await requested;
  await list();
  const late = page.waitForResponse((r) => r.url().endsWith("/CLM-006"));
  await reset();
  release();
  await late;
  await page.waitForTimeout(250);
  assert.equal(await page.locator("tbody tr").count(), 10);
  assert.equal(await button("Start investigation").count(), 0);
  assert.deepEqual(errors, []);
  log("PASS late case response ignored after session reset");
} catch (e) {
  log("FAIL", String(e));
  await page.screenshot({ path: dir + "/failure.png", fullPage: true });
  throw e;
} finally {
  await browser.close();
}
