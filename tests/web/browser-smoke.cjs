// Optional integration test: NODE_PATH=<directory containing jsdom> node tests/web/browser-smoke.cjs
// Uses only a temporary server on loopback. Never addresses the installed instance.
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const assert = require("node:assert/strict");
const { JSDOM } = require("jsdom");

async function main() {
  const proc = spawn("python3", ["-u", "-c",
    "from server import Simulator; s=Simulator(0); print(s.server_port); s.serve_forever()"],
    { cwd: require("node:path").resolve(__dirname, "../.."), stdio: ["ignore", "pipe", "ignore"] });
  let dom;
  try {
    const port = Number(String((await once(proc.stdout, "data"))[0]).trim());
    assert(port > 0);
    const url = "http://127.0.0.1:" + port;
    dom = await JSDOM.fromURL(url, { resources: "usable", runScripts: "dangerously",
      beforeParse(w) { w.fetch = (p, o) => fetch(new URL(p, url), o); w.AbortSignal = AbortSignal; } });
    const w = dom.window, d = w.document, id = k => d.getElementById(k);
    async function until(f) {
      for (let n = 0; n < 120; n++) {
        if (f()) return;
        await new Promise(resolve => setTimeout(resolve, 40));
      }
      throw Error("Zeitlimit: " + f);
    }
    const edit = (k, v) => { id(k).value = v; id(k).dispatchEvent(new w.Event("input")); };
    await until(() => !id("run").disabled && id("logic-builder").querySelector("button"));
    edit("addresses", "7, 9");
    edit("editor", "S9.Q15 := S7.I0 AND NOT S7.I1;");
    assert(id("run").disabled);
    id("save").click();
    await until(() => !id("run").disabled && id("station-9"));
    id("run").click(); await until(() => !id("stop").disabled);
    id("station-7").querySelector("button").click();
    await until(() => id("station-9").querySelector("span[data-active=true]")?.textContent === "Q15: 1");
    id("stop").click();
    await until(() => id("stop").disabled && !id("run").disabled);
    assert(!d.querySelector("span[data-active=true]"));
    assert.equal((await (await fetch(url + "/api/hardware")).json()).active, false);
    console.log("OK: Browser → Projekt speichern → zwei Stationen → RUN → E/A → STOP");
  } finally {
    dom?.window.close();
    proc.kill();
  }
}
main().catch(e => { console.error(e); process.exitCode = 1; });
