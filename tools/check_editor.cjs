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
const { mkdtempSync, rmSync, readFileSync, writeFileSync } = require("node:fs");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const { chromium } = require("playwright");

const cli = process.env.PLCIDF_CLI || "plcidf";
const env = { ...process.env };
delete env.PLCIDF_OPEN_LINUX_STATE;

async function session(browser, root, mode, check, command="edit") {
  const args=command==="dev"?[command,mode]:[command,mode,"--trace"];
  const proc = spawn(cli, ["-C", root, ...args, "--sample-ms", "100", "--json"],
    { env, stdio: ["ignore", "pipe", "inherit"] });
  const lines = createInterface({ input: proc.stdout });
  // Bound even a session doing multiple independent compilations. The
  // runtime's sample expiry and device timeouts are unchanged.
  const timeout = setTimeout(() => proc.kill("SIGINT"), 240000);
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

async function checkPanel(page) {
  await page.waitForFunction(()=>document.body.dataset.binding==="matched");
  const snapshot=await page.evaluate(()=>{
    const view=JSON.parse(document.getElementById("data").textContent);
    return {hash:view.source_sha256.slice(0,8),session:view.traces[0].run_id.slice(0,8),
      io:[...Object.keys(view.signals.inputs),...Object.keys(view.signals.outputs)].map(s=>s.toUpperCase())};
  });
  assert.equal(await page.innerText("#origin"),"本机 · open-linux");
  assert.equal(await page.innerText("#sampleVersion"),"ST "+snapshot.hash+" · 会话 "+snapshot.session);
  assert.equal(await page.innerText("#binding"),"草稿与回放版一致");
  const all=await page.locator("#signals .point").count();
  assert(all>snapshot.io.length);
  assert.equal(await page.innerText("#total"),"有值 "+all+"/"+all);
  await page.click("#ioOnly");
  assert.equal(await page.getAttribute("#ioOnly","aria-pressed"),"true");
  const points=await page.locator("#signals .point").evaluateAll(nodes=>nodes.map(n=>n.dataset.key));
  assert.deepEqual(points.sort(),snapshot.io.sort());
  const coverage="有值 "+points.length+"/"+points.length;
  assert.equal(await page.innerText("#total"),coverage);
  await page.fill("#filter","MOTOR");
  assert.equal(await page.locator("#signals .point").count(),1);
  assert.equal(await page.innerText("#total"),coverage);
  await page.click("#unknownOnly");
  assert.equal(await page.locator("#signals .point").count(),0);
  assert.equal(await page.innerText("#total"),coverage);
  await page.click("#unknownOnly");
  await page.fill("#filter","");
  await page.click("#ioOnly");
  assert.equal(await page.locator("#signals .point").count(),all);
}

// Subscribe before clicking. Keep both promises attached even if a slow
// export or a disabled button times out, so the session can still clean up.
async function downloadGraph(page) {
  const [file]=await Promise.all([
    page.waitForEvent("download",{timeout:30000}),
    page.click("#xmlout",{timeout:30000}),
  ]);
  return file.path();
}

async function checkDraft(page, sourceFile) {
  const source = readFileSync(sourceFile, "utf8");
  await checkPanel(page);
  const originalVersion=await page.innerText("#sampleVersion");
  const rung = page.locator('#draftgraph [data-id="5"]');
  const draft = page.locator("#draft");
  const ready = () => rung.locator("[data-contact]").first().waitFor({ state: "attached" });
  const line = page.locator("#linewatch");
  const xml = readFileSync(await downloadGraph(page),"utf8");
  assert(xml.includes('typeName="TON"') && xml.includes('typeName="R_TRIG"'));
  await page.click("#compare");
  await page.waitForFunction(() => document.getElementById("ednote").textContent.includes("所测接口值一致"), null, {timeout:60000});
  assert.match(await page.locator("#ednote").innerText(), /75 次扫描 · 7 个接口/);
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
  assert.equal(await page.innerText("#binding"),"草稿未绑定");
  assert.equal(await page.innerText("#signalTitle"),"回放变量");
  assert.equal(await page.innerText("#sampleVersion"),originalVersion);
  assert.equal(await page.innerText('.point[data-key="MOTOR"] .value'),"1");
  await page.click("#undo");
  await ready();
  assert.equal(await page.innerText("#binding"),"草稿与回放版一致");
  assert.equal(await draft.inputValue(), source);
  await page.locator('.point[data-key="PERMISSIVE"]').dragTo(rung.locator('[data-contact="0"]'));
  await page.waitForFunction(() => document.getElementById("draft").value.includes("MOTOR := PERMISSIVE AND"));
  await page.click("#undo");
  await ready();
  await draft.fill(source.replace("T#60ms", "T#100ms"));
  await page.waitForFunction(() => document.getElementById("draftgraph").textContent.includes("T#100ms"));
  await page.click("#compare");
  await page.waitForFunction(() => document.getElementById("ednote").textContent.includes("首处差异"), null, {timeout:60000});
  assert.match(await page.locator("#ednote").innerText(), /#4\s+60 ms\s+MOTOR\s+1 → 0/);
  await page.click("#verify");
  await page.waitForFunction(() => document.getElementById("ednote").textContent.includes("条断言"), null, { timeout: 60000 });
  assert.equal(await page.locator("#scenario-state").textContent(), "失败");
  assert.equal(await page.innerText("#binding"),"草稿与回放版一致");
  assert.notEqual(await page.innerText("#sampleVersion"),originalVersion);
  assert.equal(readFileSync(sourceFile,"utf8"), source);
  await page.click("#undo");
  await ready();
  await page.click("#verify");
  await page.waitForFunction(() => document.getElementById("ednote").textContent.includes("56/56"), null, { timeout: 60000 });
  await page.click('[data-tab="events"]');
  assert.equal(await page.locator(".event-row").count(), 6);
  await page.click('[data-tab="edit"]');
  for (const [width,height] of [[390,844],[740,390],[320,568]]) {
    await page.setViewportSize({width,height});
    assert(await draft.isVisible() && await rung.isVisible());
    for (const id of ["#origin","#sampleVersion","#binding","#total","#ioOnly","#signals","#draftgraph"]) {
      assert(await page.isVisible(id),id+" is hidden at "+width);
    }
    assert(await page.evaluate(()=>document.body.scrollWidth===window.innerWidth
      && ["header",".sidebar-top","#sampleVersion","#origin"].every(selector=>{
        const el=document.querySelector(selector);
        return el.scrollWidth<=el.clientWidth;
      })),"overflow in monitor panel at "+width);
  }
}

async function checkControl(page) {
  const draft = page.locator("#draft");
  const source = await draft.inputValue();
  const row = page.locator('#draftgraph [data-id="11"]');
  assert.equal(await page.inputValue("#ldFormat"),"plcopen");
  const file=await downloadGraph(page);
  const exchange=readFileSync(file,"utf8");
  for (const tag of ["<array", "<jump", "<return", "<label"]) assert(exchange.includes(tag));
  assert(!exchange.includes("<ST") && !exchange.includes("addData"));
  await page.selectOption("#ldFormat","structured");
  const path=await downloadGraph(page);
  const graph=JSON.parse(readFileSync(path,"utf8"));
  assert.equal(graph.schema,"plcidf.structured-ld.v1");
  await page.selectOption("#ldFormat","plcopen");
  await page.click("#compare");
  await page.waitForFunction(()=>document.getElementById("ednote").textContent.includes("所测接口值一致"),null,{timeout:60000});
  assert.match(await page.locator("#ednote").innerText(), /22 次扫描 · 11 个接口/);
  assert.match(await row.locator(".ran").innerText(), /执行 3 次 · 120 → 350 → 700/);
  assert.match(await row.locator(".reads").innerText(),/TRAY\[1\] = 120 → TRAY\[2\] = 230 → TRAY\[3\] = 350/);
  // VALID is reset before the CASE and written again after the CASE.
  // The first coil stays de-energized even though its final value is 1.
  const cleared=page.locator('#draftgraph [data-id="8"]');
  assert.match(await cleared.locator(".ran").innerText(), /写入 0/);
  assert.match(await cleared.locator("[data-coil]").textContent(), /末值 1/);
  assert.equal(await cleared.locator("[data-coil] .symbol.off").count(),1);
  assert.equal(await cleared.locator(".wire").last().getAttribute("class"),"wire off");
  assert.equal(await page.locator("#draftgraph .jump").count(),2);
  assert.equal(await page.locator("#unknownOnly").innerText(),"未知 0");
  await page.click("#unknownOnly");
  assert.equal(await page.locator("#signals .point").count(),0);
  await page.click("#unknownOnly");
  await page.click("#captureBase");
  await page.click("#next");
  await page.click("#changedOnly");
  assert.equal(await page.locator('.point[data-key="TARGET_G"] .previous').innerText(),"500 →");
  assert.equal(await page.locator('.point[data-key="TARGET_G"] .value').innerText(),"700");
  assert.equal(await page.locator('.point[data-key="REVERSE"] .previous').innerText(),"0 →");
  assert.equal(await page.locator('.point[data-key="TOTAL_G"]').count(),0);
  await page.fill("#filter","reverse");
  assert.equal(await page.locator("#signals .point").count(),1);
  await page.fill("#filter","");
  await page.selectOption("#scenario",{index:1});
  assert.equal(await page.innerText("#captureBase"),"设为基准");
  assert.equal(await page.locator("#changedOnly").isDisabled(),true);
  await page.selectOption("#scenario",{index:0});
  await page.click("#captureBase");
  await row.locator('[data-region="1"]').click();
  await page.selectOption("#controlField", "to");
  assert.equal(await page.inputValue("#arg"),"3");
  await page.fill("#arg","2");
  await page.click('#editform [type="submit"]');
  await page.waitForFunction(()=>document.getElementById("draft").value.includes("FOR IDX := 1 TO 2 DO"));
  assert.equal(await draft.inputValue(), source.replace("1 TO 3 DO","1 TO 2 DO"));
  assert.equal(await row.locator(".ran").count(),0);
  await page.click("#verify");
  await page.waitForFunction(()=>document.getElementById("ednote").textContent.includes("条断言"), null, {timeout:60000});
  assert.match(await row.locator(".ran").innerText(), /执行 2 次 · 120 → 350/);
  assert.equal(await page.innerText("#captureBase"),"设为基准");
  assert.equal(await page.locator('.point[data-key="TOTAL_G"] .value').innerText(),"350");
  await page.click("#undo");
  await page.waitForFunction(()=>document.getElementById("draftgraph").textContent.includes("1 TO 3 DO"));
  assert.equal(await draft.inputValue(),source);
  await draft.fill(source.replace("0..1:", "0, 1:"));
  await page.waitForFunction(()=>document.getElementById("draftgraph").textContent.includes("0, 1:"));
  await row.locator('[data-region="0"]').click();
  await page.selectOption("#controlField","labels");
  await page.fill("#arg","0..1");
  await page.click('#editform [type="submit"]');
  await page.waitForFunction(s=>document.getElementById("draft").value===s,source);
  await draft.fill(source.replace("1 TO 3 DO","1 TO 2 DO"));
  page.once("dialog",dialog=>dialog.accept());
  await page.locator("#xml").setInputFiles({name:"program.ld.json",mimeType:"application/json",buffer:readFileSync(path)});
  await page.waitForFunction(s=>document.getElementById("draft").value===s,source);
  // Combine two same-scope assignments directly in the graphic editor.
  await page.click('#numbers [data-line="31"]');
  await page.click("#wrap");
  await page.selectOption("#wrapLast","5");
  assert.equal(await page.locator('#wrapLast option[value="9"]').count(),0);
  await page.selectOption("#wrapKind","FOR");
  await page.fill("#w_counter","IDX");
  await page.fill("#w_from","1");
  await page.fill("#w_to","2");
  await page.fill("#w_by","0");
  await page.waitForFunction(()=>document.getElementById("wrapPreview").textContent.includes("非零"));
  assert.equal(await draft.inputValue(),source);
  await page.fill("#w_by","1");
  await page.waitForFunction(()=>document.getElementById("wrapPreview").textContent.includes("END_FOR;"));
  const preview=await page.locator("#wrapPreview").textContent();
  assert.match(preview,/FOR IDX := 1 TO 2 BY 1 DO\s+COUNTED := 0;\s+TOTAL_G := 0;\s+END_FOR;/);
  await page.click('#editform [type="submit"]');
  await page.waitForFunction(p=>document.getElementById("draft").value.includes(p),preview);
  await page.click("#verify");
  await page.waitForFunction(()=>document.getElementById("ednote").textContent.includes("105/105"),null,{timeout:60000});
  await page.click("#undo");
  await page.waitForFunction(s=>document.getElementById("draft").value===s,source);
  // Inline XML -> ST -> LD, then nested SEL pin -> ST -> XML.
  await page.click("#xmlMode");
  const xml=page.locator("#xmlDraft");
  await page.waitForFunction(()=>document.getElementById("xmlDraft").value.includes("<jump"));
  const original=await xml.inputValue();
  await xml.fill("<project>");
  await page.waitForSelector("#ednote.warn");
  assert(await page.isDisabled("#save"));
  assert.equal(await draft.inputValue(),source);
  assert.equal(await page.innerText("#syncState"),"XML 待修正");
  await page.click("#xmlReset");
  await page.click("#xmlMode");
  assert.equal(await xml.inputValue(),original);
  assert.equal(await xml.isEditable(),true);
  assert.equal(await xml.isVisible(),true);
  // This expanded ladder document exceeds 100 KiB. Allow the browser to
  // lay out the text under compiler load, then check both downstream views.
  await xml.fill(original.replace("<expression>3000</expression>","<expression>2999</expression>"),{timeout:30000});
  await page.waitForFunction(()=>document.getElementById("draft").value.includes("2999"));
  assert.match(await row.innerText(), /1 TO 3 DO/);
  const pin=page.locator('#draftgraph [data-id="1"] [data-call="1"][data-port="1"]');
  await pin.click();
  assert.equal(await page.inputValue("#arg"),"A_G");
  await page.fill("#arg","B_G");
  await page.click('#editform [type="submit"]');
  await page.waitForFunction(()=>document.getElementById("xmlDraft").value.includes("<expression>B_G</expression>") &&
    !document.getElementById("draft").value.includes("SEL(REVERSE, A_G, C_G)"));
  assert((await draft.inputValue()).includes("SEL(REVERSE, B_G, C_G)"));
  await page.click("#stMode");
  await page.click("#undo");
  await page.waitForFunction(()=>document.getElementById("draft").value.includes("SEL(REVERSE, A_G, C_G)"));
  await page.click("#undo");
  await page.waitForFunction(s=>document.getElementById("draft").value===s,source);
  // Hold the imported graph response. Before it arrives, the prior draft
  // and all its networks must remain visible, even immediately after undo.
  let release, started;
  const pendingGraph=new Promise(resolve=>{started=resolve;});
  const gate=new Promise(resolve=>{release=resolve;});
  const delayAnalysis=async route=>{
    const body=route.request().postDataJSON();
    if (body.action==="analyze" && body.source.includes("IF ((MODE = 1)")) {
      started();
      await gate;
    }
    await route.continue();
  };
  await page.route("**/draft",delayAnalysis);
  page.once("dialog",dialog=>dialog.accept());
  await page.locator("#xml").setInputFiles({name:"program.ld.xml",mimeType:"application/xml",buffer:readFileSync(file)});
  let timer;
  try {
    await Promise.race([pendingGraph,new Promise((_,reject)=>{
      timer=setTimeout(()=>reject(Error("No imported graph request")),10000);
    })]);
    assert.equal(await draft.inputValue(),source);
    assert.equal(await page.locator("#draftgraph .network").count(),22);
  } finally {clearTimeout(timer);release();}
  await page.waitForFunction(()=>document.getElementById("draft").value.includes("IF ((MODE = 1)"));
  await page.unroute("**/draft",delayAnalysis);
  assert.equal(await page.locator("#draftgraph .network").count(),22);
}

// Actual writable variables are separate from a compiler's internal copies.
// Use a running 20 ms memory task, then edit uncompiled exchange drafts.
async function checkExchange(page) {
  const draft=page.locator("#draft"), xml=page.locator("#xmlDraft");
  const source=await draft.inputValue();
  const submit=()=>page.click('#editform [type="submit"]');
  const synced=value=>page.waitForFunction(s=>document.getElementById("xmlDraft").value.includes(s),value);
  const changed=value=>page.waitForFunction(s=>document.getElementById("draft").value.includes(s),value);
  await synced("<inOutVariables>");
  assert.equal(await page.innerText("#syncState"),"ST · LD · XML 已同步");
  await page.click("#addCall");
  await page.selectOption("#callName","ADVANCE");
  await page.fill('#callPins [data-pin="DELTA"]',"2");
  await page.fill('#callPins [data-pin="COUNTN"]',"COUNTER");
  await page.fill('#callPins [data-group="result"]',"COUNTER");
  await submit();
  await page.waitForFunction(()=>document.getElementById("formerror").textContent.length>0);
  assert.equal(await draft.inputValue(),source);
  await page.fill('#callPins [data-group="result"]',"STEPN");
  assert.equal(await page.innerText("#callPreview"),"STEPN := ADVANCE(2, COUNTER);");
  await submit();
  await changed("STEPN := ADVANCE(2, COUNTER);");
  await synced("<expression>2</expression>");
  assert.equal(await page.locator("#draftgraph .network").count(),3);
  await page.click("#undo");
  await page.waitForFunction(s=>document.getElementById("draft").value===s,source);
  await synced("<inOutVariables>");
  await page.waitForFunction(()=>Number(document.querySelector('.point[data-key="COUNTER"] .value')?.textContent)>0);
  const ref=page.locator('#draftgraph [data-pin="LAMP"]');
  assert.match(await ref.textContent(),/↔ LAMP +[01]/);
  assert.match(await page.locator("#draftgraph").innerText(),/COUNTN ↔ COUNTER/);
  await page.click('.point[data-key="HEARTBEAT"]');
  assert.equal(await page.locator("#draftgraph .chosen").getAttribute("data-id"),"1");
  await page.click('.point[data-key="COUNTER"]');
  assert.equal(await page.locator("#draftgraph .chosen").getAttribute("data-id"),"0");
  await ref.click();
  assert.match(await page.locator("#pinname option:checked").innerText(),/双向/);
  await page.fill("#arg","COUNTER");
  await submit();
  await page.waitForFunction(()=>document.getElementById("formerror").textContent.length>0);
  assert.equal(await draft.inputValue(),source);
  await page.fill("#arg","SPARE");
  await submit();
  await changed("Lamp := SPARE");
  await synced("<expression>SPARE</expression>");
  assert.match(await ref.textContent(),/未知/);
  await page.click("#xmlMode");
  await xml.fill((await xml.inputValue()).replace("<expression>SPARE</expression>","<expression>HEARTBEAT</expression>"));
  await changed("LAMP := HEARTBEAT");
  assert.match(await ref.textContent(),/HEARTBEAT/);
  await page.click("#stMode");
  const suffix=source.slice(source.indexOf("CONFIGURATION"));
  const header="PROGRAM MAIN\nVAR COUNTER : DINT; HEARTBEAT : BOOL; END_VAR\n";
  const jumps=header+"IF HEARTBEAT THEN JMP Done; END_IF;\nStartHere:\nCOUNTER := COUNTER + 1;\n"+
    "IF COUNTER < 3 THEN JMP StartHere; END_IF;\nDone:\nHEARTBEAT := TRUE;\nEND_PROGRAM\n"+suffix;
  await draft.fill(jumps);
  await synced('label="STARTHERE"');
  await page.locator('#draftgraph [data-id="0"] [data-contact="0"]').first().click();
  await page.click('[data-op="toggle"]');
  await changed("IF NOT HEARTBEAT THEN JMP Done;");
  await page.click("#undo");
  await changed("IF HEARTBEAT THEN JMP Done;");
  await page.locator("#draftgraph [data-action=rename_label]").first().click();
  await page.fill("#arg","NextStep");
  await submit();
  await changed("JMP NextStep;");
  await synced('label="NEXTSTEP"');
  await page.locator("#draftgraph [data-action=redirect]").first().click();
  await page.selectOption("#arg","NEXTSTEP");
  await submit();
  await changed("HEARTBEAT THEN JMP NEXTSTEP;");
  await page.locator("#draftgraph [data-follow]").first().click();
  assert.match(await page.locator("#draftgraph .chosen").innerText(),/NEXTSTEP/);
  await page.click("#portable");
  await changed("WHILE LDPC <> 0 DO");
  assert.doesNotMatch(await draft.inputValue(),/JMP /);
  await page.click("#undo");
  await changed("HEARTBEAT THEN JMP NEXTSTEP;");
  const external=header+"COUNTER := Demo.Plus(COUNTER, 2);\nEND_PROGRAM\n"+suffix;
  await draft.fill(external);
  await synced('typeName="DEMO.PLUS"');
  await page.locator('#draftgraph [data-port="1"]').click();
  await page.fill("#arg","7");
  await submit();
  await changed("Demo.Plus(COUNTER, 7)");
  await synced("<expression>7</expression>");
  await page.click("#xmlMode");
  await xml.fill((await xml.inputValue()).replace("<expression>7</expression>","<expression>9</expression>"));
  await changed("DEMO.PLUS(COUNTER, 9)");
  await page.click("#stMode");
  const recursive="FUNCTION Down : DINT\nVAR_INPUT N : DINT; END_VAR\n"+
    "IF N <= 0 THEN Down := 0; ELSE Down := 1 + Down(N - 1); END_IF;\nEND_FUNCTION\n";
  await draft.fill(recursive+header+"COUNTER := Down(4);\nEND_PROGRAM\n"+suffix);
  await synced('typeName="DOWN"');
  await page.selectOption("#unitPick","@DOWN");
  await page.waitForFunction(()=>document.getElementById("unitInfo").textContent.includes("递归调用 DOWN"));
  await page.locator('#draftgraph [data-port="0"]').first().click();
  await page.fill("#arg","N - 2");
  await submit();
  await changed("Down(N - 2)");
  await synced("<expression>2</expression>");
  assert.equal(await page.locator("#draftgraph .ran").count(),0);
  await page.click("#portable");
  await changed("WHILE LDTail0Cursor <> N DO");
  await synced("LDTAIL");
  assert.match(await page.innerText("#ednote"),/整数递推/);
  await page.click("#undo");
  await changed("Down(N - 2)");
  await synced('typeName="DOWN"');
  assert.match(await draft.inputValue(),/1 \+ Down\(N - 2\)/);
  await draft.fill((await draft.inputValue()).replace("1 + Down(N - 2)","Down(N - 2)"));
  await page.waitForFunction(()=>!document.getElementById("portable").hidden);
  await page.click("#portable");
  await changed("WHILE TRUE DO");
  await synced("LDTAIL");
  assert.doesNotMatch(await draft.inputValue(),/Down\(N - 2\)/);
}

async function checkInstances(page) {
  await page.selectOption("#unitPick","@MYINVERT");
  await page.waitForFunction(()=>document.getElementById("unitInfo").textContent.includes("所有调用处"));
  assert.equal(await page.locator("#draftgraph .ran").count(),0);
  assert.match(await page.locator("#draftgraph").innerText(), /未知/);
  await page.click('[data-op="toggle"]');
  await page.waitForFunction(()=>document.getElementById("draft").value.includes("MYINVERT := BITIN;"));
  await page.click("#undo");
  await page.waitForFunction(()=>!document.getElementById("unitPick").disabled);
  await page.selectOption("#unitPick","");
  const call=page.locator('#draftgraph [data-call="0"][data-port="0"]').first();
  await call.click();
  assert.equal(await page.inputValue("#arg"),"HEARTBEAT");
  await page.fill("#arg","TRUE");
  await page.click('#editform [type="submit"]');
  await page.waitForFunction(()=>document.getElementById("draft").value.includes("MYINVERT(TRUE)"));
  await page.click("#undo");
  await page.waitForFunction(()=>!document.getElementById("unitPick").disabled);
  await page.click("#xmlMode");
  await page.waitForFunction(()=>document.getElementById("xmlDraft").value.includes('pouType="functionBlock"'));
  assert.match(await page.inputValue("#xmlDraft"),/pouType="function"/);
  await page.click("#stMode");
  for (const [key, expected] of [["FIRST", "1"], ["SECOND", "0"]]) {
    await page.selectOption("#unitPick",key);
    await page.waitForFunction(k=>document.getElementById("unitInfo").textContent.includes(k),key);
    assert.match(await page.locator("#unitInfo").innerText(), /2 个实例/);
    assert.match(await page.locator("#linewatch").innerText(), new RegExp(key+"\\.BITOUT = "+expected));
    assert.equal(await page.locator(`#draftgraph [data-key="${key}.BITOUT"]`).count(),1);
  }
  await page.click('[data-op="toggle"]');
  await page.waitForFunction(()=>document.getElementById("draft").value.includes("BITOUT := NOT BITIN;"));
  assert.equal(await page.locator("#draftgraph .ran").count(),0);
  assert.equal(await page.inputValue("#unitPick"),"SECOND");
}

async function checkLive(page, receipt) {
  const old = await page.context().newPage();
  await old.goto(receipt.url);
  const active = () => Number(document.querySelector('.point[data-key="COUNTER"] .value')?.textContent) > 0;
  await old.waitForFunction(active);
  await page.waitForFunction(active);
  const runningVersion=await page.innerText("#sampleVersion");
  assert(runningVersion.includes(receipt.run_id.slice(0,8)));
  assert.equal(await page.innerText("#binding"),"草稿与运行版一致");
  assert.equal(await page.innerText("#total"),"有值 2/2");
  await old.click("#captureBase");
  const draft = page.locator("#draft");
  await draft.fill((await draft.inputValue()).replace("+ 1;", "+ 3;"));
  await page.waitForFunction(() => document.getElementById("draftgraph").textContent.includes("COUNTER + 3"));
  assert((await page.locator("#draftgraph").innerText()).includes("未知"));
  assert.equal(await page.innerText("#binding"),"草稿未绑定");
  assert.equal(await page.innerText("#signalTitle"),"运行变量");
  assert.equal(await page.innerText("#sampleVersion"),runningVersion);
  await page.waitForFunction(active);
  assert(await page.locator("#restartLocal").isDisabled());
  await page.click("#save");
  await page.waitForFunction(()=>!document.getElementById("restartLocal").disabled);
  assert.equal(await page.innerText("#binding"),"草稿未绑定");
  assert.equal(await page.innerText("#sampleVersion"),runningVersion);
  await page.click("#restartLocal");
  await page.waitForFunction(prev => JSON.parse(document.getElementById("data").textContent).run_id !== prev,
    receipt.run_id, { timeout: 60000 });
  await page.waitForFunction(active);
  await page.waitForFunction(()=>document.body.dataset.binding==="matched");
  assert.notEqual(await page.innerText("#sampleVersion"),runningVersion);
  await old.waitForFunction(() => document.getElementById("status").textContent.includes("切换"));
  await old.waitForFunction(() => document.getElementById("draft").value.includes("+ 3;"));
  const point = '.point[data-key="COUNTER"] .value';
  assert.equal(await old.locator(point).innerText(), "未知");
  assert.equal(await old.innerText("#binding"),"原会话已失效");
  assert.equal(await old.innerText("#total"),"有值 0/2");
  assert.equal(await old.innerText("#captureBase"),"设为基准");
  await page.click('#numbers [data-line="7"]');
  await page.click("#play");
  const scan = Number((await page.locator("#scan").innerText()).slice(1));
  assert.equal(Number(await page.locator(point).innerText()), scan * 3);
  assert.equal(await page.locator("#linewatch .value").innerText(), "COUNTER = "+scan*3);
  await page.click("#captureBase");
  await page.click("#play");
  await page.waitForSelector('.point[data-key="COUNTER"] .previous');
  assert.equal(await page.locator('.point[data-key="COUNTER"] .previous').innerText(),scan*3+" →");
  await page.click("#changedOnly");
  // A delayed fetch must not keep an old frame looking live. A drag normally
  // freezes the DOM but may never prevent removal of unverified observations.
  // Start with a fresh frame. Capture the synchronous drag label in the same
  // browser task, before a delayed automation round trip can expire it.
  const drag=await page.waitForFunction(()=>{
    const el=document.querySelector('.point[data-key="COUNTER"]');
    const status=document.getElementById("status");
    if (!status.classList.contains("running") || !el?.querySelector(".previous")) return false;
    el.dispatchEvent(new DragEvent("dragstart",{bubbles:true,dataTransfer:new DataTransfer()}));
    return status.textContent;
  });
  assert.match(await drag.jsonValue(),/拖动中/);
  let resume;
  const hold=new Promise(resolve=>{resume=resolve;});
  const pending=page.waitForRequest("**/sample");
  await page.route("**/sample", async route=>{
    const response=await route.fetch();
    await hold;
    await route.fulfill({response});
  },{times:1});
  await pending;
  await page.waitForFunction(()=>document.getElementById("status").textContent.includes("数据过期"));
  assert.equal(await page.innerText("#changedOnly"),"只看变化 —");
  assert.equal(await page.locator("#signals .previous").count(),0);
  assert.equal(await page.locator(point).innerText(),"未知");
  assert.equal(await page.innerText("#total"),"有值 0/2");
  assert.equal(await page.locator("#linewatch .value").innerText(),"COUNTER = 未知");
  assert.equal(await page.locator("#draftgraph .ran").count(),0);
  resume();
  await page.waitForFunction(active);
  await page.context().setOffline(true);
  await page.waitForFunction(sel => document.querySelector(sel).textContent === "未知", point);
  assert.equal(await page.locator("#linewatch .value").innerText(), "COUNTER = 未知");
  await page.context().setOffline(false);
  await page.waitForFunction(active);
  assert.equal(await page.innerText("#total"),"有值 2/2");
  await page.click("#clearBase");
  assert.equal(await page.locator("#signals .previous").count(),0);
}

// A device project can replay portable ST in memory before adapter setup.
// The page must keep this provenance after verifying an edited draft too.
async function checkMemoryPreview(page, receipt) {
  assert.equal(receipt.application_target,"demo-controller");
  assert.equal(receipt.adapter_executed,false);
  assert.equal(receipt.memory_only,true);
  assert.equal(receipt.summary.assertions_passed,10);
  const origin="本机模拟 · demo-controller 未连接";
  assert.equal(await page.innerText("#origin"),origin);
  assert.equal(await page.innerText("#total"),"有值 4/4");
  await page.click("#next");
  const output='.point[data-key="VALUE_OUT"] .value';
  assert.equal(await page.innerText(output),"12");
  const draft=page.locator("#draft");
  await draft.fill((await draft.inputValue()).replace("VALUE_OUT := VALUE_IN;", "VALUE_OUT := 0;"));
  await page.waitForFunction(()=>document.body.dataset.binding==="different");
  assert.equal(await page.innerText(output),"12");
  await page.click("#verify");
  await page.waitForFunction(()=>document.getElementById("scenario-state").textContent==="失败"
    && document.body.dataset.binding==="matched",null,{timeout:60000});
  assert.equal(await page.innerText("#origin"),origin);
  await page.click("#next");
  assert.equal(await page.innerText(output),"0");
}

(async () => {
  const browser = await chromium.launch({ headless: true, channel: process.env.PLCIDF_BROWSER_CHANNEL || undefined });
  const root = mkdtempSync(join(tmpdir(), "plcidf-editor-"));
  try {
    for (const template of ["exchange", "motor", "counter", "structured","instances"]) {
      const dir = join(root, template);
      execFileSync(cli, ["init", dir, "--template", ["instances","exchange"].includes(template)?"counter":template, "--json"], { env, timeout: 30000 });
      if (template==="exchange") {
        const file=join(dir,"main.st"), source=readFileSync(file,"utf8");
        writeFileSync(join(dir,"plcopen-vendor.json"),JSON.stringify({schema:"plcidf.vendor.v1",
          instructions:[{name:"Demo.Plus",kind:"function",inputs:{X:"DINT",Y:"DINT"},result:"DINT"}]}));
        writeFileSync(file,`(* Local memory only, 20 ms task. No RETAIN. COUNTER starts
   at zero and advances once per scan. HEARTBEAT toggles
   every ten scans. No inputs, no physical outputs. *)
FUNCTION Advance : DINT
VAR_INPUT Delta : DINT; END_VAR
VAR_IN_OUT CountN : DINT; END_VAR
CountN := CountN + Delta;
Advance := CountN;
END_FUNCTION

FUNCTION_BLOCK Blink
VAR_INPUT Tick : DINT; END_VAR
VAR_IN_OUT Lamp : BOOL; END_VAR
VAR_OUTPUT LastTick : DINT; END_VAR
IF (Tick MOD 10) = 0 THEN
    Lamp := NOT Lamp;
END_IF;
LastTick := Tick;
END_FUNCTION_BLOCK

PROGRAM MAIN
VAR
    COUNTER : DINT := 0;
    HEARTBEAT : BOOL := FALSE;
    StepN, Last : DINT := 0;
    Spare : BOOL := FALSE;
    Indicator : Blink;
END_VAR
StepN := Advance(1, COUNTER);
Indicator(Tick := StepN, Lamp := HEARTBEAT, LastTick => Last);
END_PROGRAM
`+source.slice(source.indexOf("CONFIGURATION")));
        await session(browser,dir,"--live",checkExchange);
      } else if (template === "motor") await session(browser, dir, "--verify", p => checkDraft(p, join(dir, "main.st")));
      else if (template === "counter") await session(browser, dir, "--live", checkLive);
      else if (template === "structured") await session(browser, dir, "--verify", checkControl);
      else {
        const file=join(dir,"main.st");
        const source=readFileSync(file,"utf8");
        // Non-retained BOOLs in a 20 ms memory task, inverse instance inputs.
        writeFileSync(file,`FUNCTION MYINVERT : BOOL
VAR_INPUT BITIN : BOOL; END_VAR
MYINVERT := NOT BITIN;
END_FUNCTION
FUNCTION_BLOCK MIRROR
VAR_INPUT BITIN : BOOL; END_VAR
VAR_OUTPUT BITOUT : BOOL; END_VAR
BITOUT := BITIN;
END_FUNCTION_BLOCK
`+source.replace("END_VAR","FIRST, SECOND : MIRROR;\nPULSE : BOOL;\nEND_VAR\nPULSE := MYINVERT(HEARTBEAT);\nFIRST(BITIN:=TRUE); SECOND(BITIN:=FALSE);"));
        await session(browser,dir,"--live",checkInstances);
      }
    }
    const device=join(root,"device");
    execFileSync(cli, ["init",device,"--target","demo-controller","--json"],{env,timeout:30000});
    await session(browser,device,"--verify",checkMemoryPreview,"dev");
    console.log("ST, LD, XML, typed calls, writable pins, recursion, jump targets, scenarios, I/O coverage, draft identity, mobile layout, live restart, stale tabs and isolated device replay passed");
  } finally {
    await browser.close();
    rmSync(root, { recursive: true, force: true });
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
