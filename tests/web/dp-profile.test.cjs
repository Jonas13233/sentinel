"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { webcrypto, createHash } = require("node:crypto");
const profile = require("../../web/dp-profile.js");
const history = require("../../web/profile-history.js");
const diagnosis = require("../../web/dp-diagnosis.js");
const typeLine = fs.readFileSync(__dirname + "/../../examples/mischprofil.typabgleich.txt", "utf8").trimEnd();
const past = fs.readFileSync(__dirname + "/../../examples/mischprofil.verlauf.txt", "utf8");
const bus = require("../../web/bus-plan.js");
const { htmlDocument } = require("./support/offline-dom.cjs");

const html = fs.readFileSync(__dirname + "/../../web/index.html", "utf8");
const example = fs.readFileSync(__dirname + "/../../examples/mischprofil.shadow.json", "utf8");
const doc = JSON.parse(example);
const flush = () => new Promise(resolve => setImmediate(resolve));
const data = () => ({ master: 0, stations: [
  {address: 5, ident: 23, input: "0000", computed: 32768, at_zero: 0},
  {address: 6, ident: 23, input: "0100", computed: 1, at_zero: 0},
  {address: 7, ident: 21, input: "01000080", computed: null, at_zero: null},
] });
const inputs = ["0000", "0100", "01000080"];
const file = text => ({ size: Buffer.byteLength(text), arrayBuffer: async () => new TextEncoder().encode(text).buffer });

function fixture() {
  const calls = [], files = [], dialogs = [];
  const { document } = htmlDocument(html, name => () => assert.fail(name), link => files.push(link.download));
  const get = id => document.getElementById("mp-" + id);
  const win = Object.assign(new EventTarget(), {
    confirm(message) { dialogs.push(message); return win.yes; },
    yes: true, Blob, AbortSignal, crypto: webcrypto, SentinelProfileHistory: history,
    SentinelDPDiagnosis: diagnosis,
    URL: { createObjectURL(blob) { win.saved = blob; return "blob:test"; }, revokeObjectURL() {} },
    setTimeout() {},
    fetch(url, options) {
      return new Promise((resolve, reject) => {
        calls.push({url, options, fail: reject, answer: (body, ok = true) => resolve({ ok, json: async () => body })});
      });
    },
  });
  const click = id => get(id).click();
  const edit = (node, value) => {
    node.value = value;
    node.dispatchEvent(new Event(node.tagName === "SELECT" ? "change" : "input"));
  };
  const rows = () => get("stations").children.map(group => {
    const [addr, input] = group.querySelectorAll("input");
    return { addr, input, type: group.querySelector("select"), remove: group.querySelector("button") };
  });
  const load = item => {
    get("file").files = [item];
    get("file").dispatchEvent(new Event("change"));
  };
  const sample = () => {
    click("example");
    rows().forEach((row, i) => edit(row.input, inputs[i]));
  };
  document.createElementNS = (ns, tag) => {
    assert.equal(ns, "http://www.w3.org/2000/svg");
    return document.createElement(tag);
  };
  document.events = new EventTarget();
  document.addEventListener = document.events.addEventListener.bind(document.events);
  const draft = profile.mount(document.getElementById("dp-profile"), bus, win);
  return { document, get, win, click, calls, files, dialogs, edit, rows, load, sample, draft };
}

function watchFixture(f = fixture()) {
  let now = 0, wall = 1000000, seq = 0;
  const times = new Map(), values = {
    run:"abcdef0123456789", phase:"NULL", scans:1, rounds:4, age_ns:0, same_file:true, same_plan:true,
  };
  Object.assign(f.win, {
    location:{protocol:"http:", hostname:"127.0.0.1"}, AbortController,
    performance:{now:()=>now}, Date:{now:()=>wall},
    crypto:{subtle:{digest:async (kind, data) => {
      assert.equal(kind, "SHA-256");
      return createHash("sha256").update(data).digest();
    }}},
    setTimeout(cb, delay) {
      times.set(++seq, {cb, due:now+delay});
      return seq;
    },
    clearTimeout(id) { times.delete(id); },
    fetch(url, options) {
      return new Promise((resolve, reject) => {
        f.calls.push({url, options, fail:reject, respond:resolve,
          answer:(row, status=200) => resolve({status, ok:status===200,
            arrayBuffer:async () => new TextEncoder().encode(JSON.stringify(await row)).buffer})});
      });
    },
  });
  const button = f.get("watch-toggle"), view = f.get("watch-result"), state = f.get("watch-state");
  f.sample();
  const advance = async (delta, elapsed=delta) => {
    now += delta;
    wall += elapsed;
    for (const [id, {cb,due}] of [...times]) {
      if (due <= now && times.delete(id)) cb();
    }
    await flush();
  };
  return {...f, view, state, button, advance, times, values,
    async start() { button.click(); await flush(); },
    async answer(change={}, status=200, call=f.calls.at(-1)) {
      call.answer({...values,...change}, status);
      await flush();
    },
    jump(delta, elapsed=delta) { now += delta; wall += elapsed; },
    empty() {
      assert.equal(view.hidden, true, view.textContent);
      assert.equal(view.textContent.trim(), "");
      assert.equal(times.size, 0);
      assert.equal(button.textContent, "Stand abfragen");
    },
  };
}

test("Dienstabfrage: explizit, nur Planhash, getrennte Ergebnisse und manuell beenden", async () => {
  const f = fixture();
  const button = f.get("watch-toggle");
  assert.ok(button, "Standabfrage fehlt");
  assert.equal(button.disabled, true);
  const w = watchFixture(f);
  assert.equal(button.disabled, false);
  assert.equal(f.calls.length, 0);
  await w.start();
  const {url, options} = f.calls[0];
  assert.equal(url, "/api/shadow-status");
  assert.deepEqual(JSON.parse(options.body), {
    plan_sha256:"e2e9c6338f4690b3e4f608103e91a7ea300dffb071bfcc9290e5f1dcd598706f",
  });
  assert.equal(options.method, "POST");
  assert.equal(options.mode, "same-origin");
  assert.equal(options.redirect, "error");
  assert.equal(options.cache, "no-store");
  assert.deepEqual(options.headers, {"Content-Type":"application/json"});
  await w.answer({same_file:false});
  assert.equal(w.view.hidden, false);
  assert.match(w.view.textContent, /Plan und ST: gleich/);
  assert.match(w.view.textContent, /Dateibytes: abweichend/);
  assert.match(w.view.textContent, /1 von 4/);
  assert.match(button.textContent, /beenden/);
  button.click();
  w.empty();
  await w.advance(1000);
  assert.equal(f.calls.length, 1);
  assert.deepEqual(f.draft.get(), doc);
});

test("Dienstabfrage: vor Dialog und beim Seitenwechsel Ergebnis verwerfen", async () => {
  for (const action of ["remove","pagehide","offline","beforeunload","visibilitychange"]) {
    const w = watchFixture();
    await w.start();
    await w.answer();
    assert.equal(w.view.hidden, false);
    if (action === "remove") {
      let hidden;
      w.win.confirm = () => { hidden = w.view.hidden; w.jump(310); return false; };
      w.rows()[0].remove.click();
      assert.equal(hidden, true, "vor dem Öffnen des Dialogs");
      assert.deepEqual(w.draft.get(),doc);
    } else if (action === "visibilitychange") {
      w.document.hidden = true;
      w.document.events.dispatchEvent(new Event(action));
    } else w.win.dispatchEvent(new Event(action));
    w.empty();
  }
});

test("Dienstabfrage: 300 ms mit Anfragedauer, Alter und Wanduhr strikt", async () => {
  for (const [mono, wall, age, allowed] of [[0,0,299999999,true], [31,31,268999999,true],
    [31,31,269000000,false], [0,300,0,false], [300,0,0,false], [-1,0,0,false],
    [0,-1,0,false], [NaN,0,0,false], [0,Infinity,0,false], [0,0,300000000,false]]) {
    const w = watchFixture();
    await w.start();
    w.jump(mono, wall);
    await w.answer({age_ns:age});
    assert.equal(!w.view.hidden, allowed, JSON.stringify([mono, wall, age]));
    if (allowed) await w.advance(1);
    w.empty();
  }
});

test("Dienstabfrage: ein laufender Abruf, alte Runde verlängert die Anzeige nicht", async () => {
  const w = watchFixture();
  await w.start();
  await w.answer({age_ns:50000000});
  await w.advance(100);
  assert.equal(w.calls.length, 2);
  await w.answer({age_ns:60000000});
  await w.advance(100);
  assert.equal(w.calls.length, 3);
  await w.advance(49);
  assert.equal(w.view.hidden,false);
  await w.advance(1);
  w.empty();
  assert.ok(w.calls[2].options.signal.aborted);
  await w.answer({scans:2});
  w.empty();
  const hung = watchFixture();
  await hung.start();
  await hung.advance(299);
  assert.equal(hung.calls.length,1);
  await hung.advance(1);
  hung.empty();
});

test("Dienstabfrage: neue Runde ersetzt alte Frist, Fehler beendet sofort", async () => {
  for (const error of [403,404,409,503,500,"offline","json"]) {
    const w = watchFixture();
    await w.start();
    await w.answer({age_ns:150000000});
    await w.advance(100);
    await w.answer({scans:3,age_ns:20000000});
    await w.advance(80);
    assert.match(w.view.textContent,/3 von 4/);
    await w.advance(20);
    assert.equal(w.calls.length,3);
    if (error === "offline") w.calls[2].fail(Error("intern"));
    else if (error === "json") w.calls[2].answer(Promise.reject(Error("intern")));
    else await w.answer({error:"intern"},error);
    await flush();
    w.empty();
    assert.doesNotMatch(w.state.textContent,/intern/);
    if (error === 409) assert.match(w.state.textContent,/Serverreferenz/);
    if (error === 404) assert.match(w.state.textContent,/nicht freigeschaltet/);
  }
});

test("Dienstabfrage: nur vor erster Meldung auf 503 warten, nach 15 s Schluss", async () => {
  const w = watchFixture();
  await w.start();
  for (let i=0; i<150; i++) {
    await w.answer({},503);
    assert.equal(w.view.hidden,true);
    await w.advance(100);
  }
  assert.equal(w.calls.length,150);
  w.empty();
  assert.match(w.state.textContent,/15 Sekunden/);
  const a = watchFixture();
  await a.start();
  await a.answer({},503);
  await a.advance(100);
  await a.answer({scans:255,rounds:256,same_file:false,same_plan:false});
  assert.match(a.view.textContent,/255 von 256/);
  assert.equal(a.get("watch-plan").dataset.equal,"false");
  assert.equal(a.get("watch-file").dataset.equal,"false");
  await a.advance(100);
  await a.answer({},503);
  a.empty();
});

test("Dienstabfrage: falsche Felder, Rücksprung und fremder Lauf", async () => {
  for (const change of [{run:"d".repeat(16)},{run:"Z".repeat(16)},{phase:"RUN"},{extra:1},
    {rounds:3},{rounds:257},{scans:1},{scans:2.5},{scans:4},{age_ns:-1},{age_ns:0.1},
    {age_ns:1},{same_plan:false},{same_file:1},{same_file:false},{same_file:false,same_plan:false}]) {
    const w = watchFixture();
    await w.start();
    await w.answer({scans:2,age_ns:10});
    await w.advance(100);
    await w.answer({scans:2,age_ns:1000,...change});
    w.empty();
  }
});

test("Dienstabfrage: Quellenwechsel während Digest, Antwort und JSON; kein Wiederaufleben", async () => {
  for (const phase of ["digest","request","json","idle","silent","file","cancel"]) {
    const w = watchFixture();
    let release;
    const late = new Promise(resolve=>{ release=resolve; });
    const crypto = w.win.crypto;
    if (phase==="digest") w.win.crypto = {subtle:{digest:()=>late}};
    await w.start();
    w.win.crypto = crypto;
    if (phase==="json") { w.calls[0].answer(late); await flush(); }
    if (phase==="idle") await w.answer();
    if (phase==="file") {
      w.load({size:1,arrayBuffer:()=>late});
      assert.equal(w.button.disabled,true);
    } else if (phase==="cancel") w.button.click();
    else if (phase==="silent") w.get("program").value += " ";
    else w.edit(w.get("program"),doc.program+" ");
    if (phase==="request" || phase==="cancel") {
      w.edit(w.get("program"),doc.program);
      await w.start();
      await w.answer({run:"b".repeat(16)});
      await w.answer({},200,w.calls[0]);
      assert.match(w.view.textContent,/b{16}/);
      w.button.click();
    }
    if (phase==="silent") await w.answer();
    release(phase==="json"?w.values:new Uint8Array(32));
    await flush();
    w.empty();
    if (phase==="digest") assert.equal(w.calls.length,0);
    if (phase==="file") assert.equal(w.button.disabled,false);
  }
});

test("Dienstabfrage: keine Anfrage an LAN, ungeschützten Kontext oder bei ungültigem Entwurf", async () => {
  for (const fault of ["lan","file","master","crypto","clock"]) {
    const w = watchFixture();
    if(fault==="lan") w.win.location.hostname="192.0.2.1";
    if(fault==="file") w.win.location.protocol="file:";
    if(fault==="master") w.edit(w.get("master"),"5");
    if(fault==="crypto") delete w.win.crypto;
    if(fault==="clock") w.jump(NaN,1);
    await w.start();
    w.empty();
    assert.equal(w.calls.length,0);
  }
});

test("Dienstabfrage: Originalantwort streng lesen und Frist nach dem Zeichnen prüfen", async () => {
  const cases = ["duplicate","float","oversize","bad","truncated","slow","paint","wall"];
  for (const kind of cases) {
    const w=watchFixture();
    if (kind==="wall") w.jump(0,1700000000000);
    await w.start();
    const row=JSON.stringify({...w.values,age_ns:kind==="wall"?299999999:0});
    const raw={
      duplicate:row.replace("{",'{"scans":3,'),
      float:row.replace('"scans":1','"scans":1.00000000000000001'),
      oversize:row+" ".repeat(512),
      bad:"[]",
      truncated:row.slice(0,-1),
    }[kind] ?? row;
    if (kind==="paint") {
      let hidden=true;
      Object.defineProperty(w.view, "hidden", {get:()=>hidden,set(v){hidden=v;if(!v)w.jump(300);}});
    }
    const response=new Response(raw);
    if (kind==="slow") {
      const read=response.arrayBuffer.bind(response);
      response.arrayBuffer=async()=>{const result=await read();w.jump(300);return result;};
    }
    w.calls[0].respond(response);
    await flush();
    if (kind==="wall") {
      assert.equal(w.view.hidden, false, "unterhalb der Altersgrenze bei heutiger Wanduhr");
      await w.advance(1);
    }
    assert.equal(w.view.hidden,true,kind);
    w.empty();
  }
});

const readerPage = fs.readFileSync(__dirname + "/../../web/shadow-view.html", "utf8");

function readerFixture() {
  const {document} = htmlDocument(readerPage, name => () => assert.fail(name), () => assert.fail("Navigation"));
  const events = new EventTarget();
  document.addEventListener = events.addEventListener.bind(events);
  const win = new EventTarget();
  const get = id => document.getElementById("mp-" + id);
  const root = document.getElementById("stand-view");
  const w = watchFixture({win, document, get, calls:[], sample() {}});
  profile.mountReader(root, bus, win);
  const load = async (item=file(example)) => {
    get("file").files = [item];
    get("file").dispatchEvent(new Event("change"));
    await flush();
  };
  return {...w, root, events, load};
}

test("Standansicht: beide Prüfsummen vor dem Start, nur Planhash an den Server", async () => {
  const w = readerFixture();
  assert.deepEqual(w.root.querySelectorAll("button").map(b=>b.id),["mp-choose","mp-clear","mp-watch-toggle"]);
  assert.deepEqual(w.root.querySelectorAll("input").map(b=>b.type),["file"]);
  assert.doesNotMatch(readerPage,/app\.js|Simulator|\bRUN\b|\bSTOP\b|<form|<textarea/);
  assert.equal(w.button.disabled,true);
  const bytes = JSON.stringify(doc,null,4);
  await w.load({...file(bytes),name:"Lokal <Profil>.json"});
  assert.equal(w.get("source").hidden,false);
  assert.equal(w.get("name").textContent,"Lokal <Profil>.json");
  assert.match(w.get("stations").textContent,/Master 0 · S5 .*S6 .*S7 \(32 DI\)/);
  assert.equal(w.get("program").textContent,doc.program);
  const digest = "e2e9c6338f4690b3e4f608103e91a7ea300dffb071bfcc9290e5f1dcd598706f";
  assert.equal(w.get("digest").textContent,createHash("sha256").update(bytes).digest("hex"));
  assert.equal(w.get("plan-digest")?.textContent,digest);
  assert.equal(w.calls.length,0);
  await w.start();
  assert.equal(w.calls.length,1);
  assert.equal(w.calls[0].url,"/api/shadow-status");
  assert.equal(w.calls[0].options.body,JSON.stringify({plan_sha256:digest}));
  await w.answer({same_file:false});
  assert.match(w.view.textContent,/Plan und ST: gleich · Dienst ↔ Profil/);
  assert.match(w.view.textContent,/Dateibytes: abweichend · Dienst ↔ Serverreferenz/);
  w.get("clear").click();
  w.empty();
  assert.equal(w.document.activeElement,w.get("choose"));
  assert.equal(w.get("source").hidden,true);
  for(const name of ["name","stations","program","digest","plan-digest"]) assert.equal(w.get(name).textContent,"");
});

test("Standansicht: Reihenfolge, Unicode und originale Zeilenenden einschließlich CRLF zählen", async () => {
  const w=readerFixture(), hashes=new Set();
  for(const sorted of [true,false]){
    for(const ending of ["\n","\r\n","\r"]){
      const stations=sorted?doc.stations:[...doc.stations].reverse();
      const program="(* Öl 🚦 *)"+ending+doc.program;
      const canonical=JSON.stringify({format:doc.format,master:doc.master,program,stations,version:1});
      const digest=createHash("sha256").update(canonical).digest("hex");
      await w.load(file(JSON.stringify({...doc,program,stations})));
      assert.equal(w.get("program").textContent,program);
      await w.start();
      assert.equal(JSON.parse(w.calls.at(-1).options.body).plan_sha256,digest);
      hashes.add(digest);
      await w.answer({},409);
      w.empty();
      assert.match(w.state.textContent,/Profil passt nicht zur Serverreferenz/);
    }
  }
  assert.equal(hashes.size,6);
});

test("Standansicht: auch fehlgeschlagene oder abgebrochene Auswahl verwirft den Stand", async () => {
  for(const item of [file("{}"), file(example.replace("{",'{"version":1,')),
    file(example.replace('"master": 0','"master": 0.0')), {size:65537}, {...file(example),size:1},
    {size:1,arrayBuffer:async()=>new Uint8Array([255]).buffer},
    {size:1,arrayBuffer:async()=>{throw Error("intern");}},null]) {
    const w=readerFixture();
    await w.load();
    await w.start();
    await w.answer();
    assert.equal(w.view.hidden,false);
    if(item) await w.load(item);
    else {
      w.get("choose").click();
      w.empty();
      w.get("file").dispatchEvent(new Event("cancel"));
    }
    w.empty();
    assert.equal(w.button.disabled,true);
    assert.equal(w.get("source").hidden,true);
    assert.equal(w.get("status").dataset.error,String(!!item));
    assert.doesNotMatch(w.get("status").textContent,/intern/);
    assert.equal(w.calls.length,1);
  }
});

test("Standansicht: überholte Dateilesung, SHA-Prüfung und ausstehende Antwort", async () => {
  for(const phase of ["file","hash","request"]) {
    const w=readerFixture();
    let release;
    const pending=new Promise(resolve=>{release=resolve;});
    if(phase==="file") await w.load({size:Buffer.byteLength(example),arrayBuffer:()=>pending});
    else if(phase==="hash"){
      const crypto=w.win.crypto;
      w.win.crypto={subtle:{digest:()=>pending}};
      await w.load();
      w.win.crypto=crypto;
    } else {
      await w.load();
      await w.start();
    }
    await w.load({...file(JSON.stringify({...doc,master:12})),name:"neu.json"});
    await w.start();
    await w.answer({scans:3});
    if(phase==="request") {
      assert.equal(w.calls[0].options.signal.aborted,true);
      await w.answer({},200,w.calls[0]);
    } else release(phase==="file"?await file(example).arrayBuffer():new Uint8Array(32));
    await flush();
    assert.match(w.get("stations").textContent,/Master 12/);
    assert.equal(w.get("name").textContent,"neu.json");
    assert.match(w.view.textContent,/3 von 4/);
    w.win.dispatchEvent(new Event("pagehide"));
    w.empty();
    assert.equal(w.get("source").hidden,true);
  }
});

test("Standansicht: Frist, Kanalende und fremde Antwort löschen jeden Vergleich", async () => {
  for(const end of ["expire","pipe","malformed","change","offline"]) {
    const w=readerFixture();
    await w.load();
    await w.start();
    await w.answer({age_ns:120000000});
    await w.advance(100);
    assert.equal(w.view.hidden,false);
    if(end==="expire") await w.advance(80);
    if(end==="pipe") await w.answer({},503);
    if(end==="malformed") await w.answer({inputs:[1]});
    if(end==="change") await w.answer({run:"b".repeat(16)});
    if(end==="offline") w.win.dispatchEvent(new Event("offline"));
    w.empty();
    assert.equal(w.get("source").hidden,false);
  }
});

function chooseLink(f) {
  f.sample();
  f.edit(f.get("from"), "7");
  f.edit(f.get("to"), "6");
  f.get("di").children[31].click();
  f.get("do").children[15].click();
}

function linkedData() {
  const reply = data();
  reply.stations[0].computed = 0;
  reply.stations[1].input = "0000";
  reply.stations[1].computed = 32768;
  reply.stations[2].input = "00000080";
  return reply;
}

test("Direktverbindung: alle I-Bits in Empfangsreihenfolge, Q nur bei 0x0017", () => {
  for (const [station, width] of [[5, 16], [6, 16], [7, 32]]) {
    for (let bit = 0; bit < width; bit++) {
      const { inputs, line } = profile.directLink(doc, station, bit, 5, bit % 16);
      assert.equal(line, "S5.Q" + bit % 16 + " := S" + station + ".I" + bit + ";");
      for (let i = 0; i < inputs.length; i++) {
        const value = Buffer.from(inputs[i], "hex");
        assert.equal(value.length, i === 2 ? 4 : 2);
        assert.equal(value.readUIntLE(0, value.length), doc.stations[i].address === station ? 2 ** bit : 0);
      }
    }
  }
  for (const pins of [[7, 32, 5, 1], [6, 16, 5, 1], [5, -1, 5, 0], [5, 0, 7, 0],
    [6, 0, 5, 16], [7, 1.5, 5, 1], [9, 0, 6, 0]]) {
    assert.throws(() => profile.directLink(doc, ...pins));
  }
  const empty = { ...doc, program: "" };
  const full = { ...doc, program: "x".repeat(65536 - Buffer.byteLength(profile.encode(empty))) };
  assert.throws(() => profile.directLink(full, 7, 0, 5, 0), /64 KiB/);
  const zero = { ...empty, master: 4, stations: [{address: 0, ident: 23}] };
  assert.equal(profile.directLink(zero, 0, 0, 0, 0).candidate.program, "S0.Q0 := S0.I0;");
});

test("Direktverbindung: erst Vorschlag, eine bestätigte Probe, getrennt anhängen und exportieren", async () => {
  const f = fixture();
  chooseLink(f);
  const proposed = doc.program + "\nS6.Q15 := S7.I31;";
  assert.equal(f.get("line").textContent, "S6.Q15 := S7.I31;");
  assert.equal(f.get("di").children.length, 32);
  assert.equal(f.get("do").children.length, 16);
  assert.equal(f.get("di").children[31].getAttribute("aria-pressed"), "true");
  assert.deepEqual(f.get("to").children.map(n => n.value), ["", "5", "6"]);
  f.win.yes = false;
  f.click("test-line");
  assert.equal(f.calls.length, 0);
  f.win.yes = true;
  f.click("test-line");
  f.click("test-line");
  assert.equal(f.document.activeElement, f.get("link-status"));
  assert.equal(f.calls.length, 1);
  const { url, options, answer } = f.calls[0];
  assert.equal(url, "/api/profile-check");
  assert.deepEqual(JSON.parse(options.body), {
    profile: profile.encode({ ...doc, program: proposed }), inputs: ["S5:0000", "S6:0000", "S7:00000080"]
  });
  assert.ok(f.get("append").disabled);
  answer(linkedData());
  await flush();
  assert.equal(f.get("program").value, doc.program);
  assert.match(f.get("link-status").textContent, /Nullbild: 0 .*Eingang: 1/);
  f.click("append");
  f.click("append");
  assert.equal(f.get("program").value, proposed);
  assert.equal(f.document.activeElement, f.get("program"));
  assert.deepEqual(f.rows().map(r => r.input.value), inputs);
  assert.equal(f.calls.length, 1);
  f.click("save");
  assert.deepEqual(JSON.parse(await f.win.saved.text()), { ...doc, program: proposed });
});

test("Direktverbindung: Serverablehnung, widersprüchliche Probe und falsches Echo sperren Anhängen", async () => {
  const f = fixture();
  chooseLink(f);
  const zero = linkedData(), wrong = linkedData(), echo = linkedData();
  zero.stations[1].at_zero = 32768;
  wrong.stations[1].computed = 1;
  echo.stations[2].input = "00000001";
  for (const reply of [{ error: "nur ein Schreiber je Ausgang" }, zero, wrong, echo]) {
    f.click("test-line");
    f.calls.at(-1).answer(reply, !reply.error);
    await flush();
    assert.equal(f.get("link-status").dataset.error, "true");
    assert.ok(f.get("append").disabled);
    assert.equal(f.get("program").value, doc.program);
  }
});

test("Direktverbindung: Wechsel von Bit, Profil und Adresse sperrt alte Antworten und Kacheln", async () => {
  const f = fixture();
  chooseLink(f);
  f.click("test-line");
  f.get("di").children[0].click();
  f.calls[0].answer(linkedData());
  await flush();
  assert.ok(f.get("append").disabled);
  f.get("di").children[31].click();
  f.click("test-line");
  f.calls[1].answer(linkedData());
  await flush();
  assert.equal(f.get("append").disabled, false);
  f.edit(f.get("program"), doc.program + " ");
  assert.ok(f.get("append").disabled);
  const old = f.get("di").children[31];
  f.edit(f.rows()[2].type, "23");
  assert.equal(f.get("di").children.length, 0);
  f.edit(f.get("from"), "7");
  assert.equal(f.get("di").children.length, 16);
  old.click();
  assert.equal(f.get("line").textContent, "");
  f.edit(f.get("master"), "7");
  assert.ok(f.get("from").disabled);
  assert.ok(f.get("test-line").disabled);
  assert.match(f.get("link-status").textContent, /bereits belegt/);
});

test("Direktverbindung: stiller Stationswechsel darf eine alte Kachel nicht umdeuten", () => {
  const f = fixture();
  chooseLink(f);
  f.get("to").value = "5";
  const old = f.get("do").children[1];
  assert.equal(old.getAttribute("aria-label"), "S6.Q1");
  old.click();
  assert.equal(f.get("line").textContent, "");
  assert.ok(f.get("test-line").disabled);
  f.click("test-line");
  assert.equal(f.calls.length, 0);
  f.edit(f.get("to"), "5");
  f.get("do").children[1].click();
  assert.equal(f.get("line").textContent, "S5.Q1 := S7.I31;");
  f.win.confirm = () => { f.get("program").value = ""; return true; };
  f.click("test-line");
  assert.equal(f.calls.length, 0);
});

test("Direktverbindung: Nullbildwarnung für andere Bits, stille Änderung vor Anhängen", async () => {
  const f = fixture();
  chooseLink(f);
  f.edit(f.get("program"), "S5.Q1 := TRUE;");
  f.click("test-line");
  const reply = linkedData();
  reply.stations[0].computed = reply.stations[0].at_zero = 2;
  f.calls[0].answer(reply);
  await flush();
  assert.match(f.get("link-status").textContent, /Andere Ausgänge .* EIN/);
  assert.equal(f.get("append").disabled, false);
  f.get("program").value = "S5.Q1 := FALSE;";
  f.click("append");
  assert.equal(f.get("program").value, "S5.Q1 := FALSE;");
  assert.ok(f.get("append").disabled);
});

const usageData = () => ({master: 0, stations: [
  { address: 5, ident: 23, read_mask: 0, write_mask: 32768 },
  { address: 6, ident: 23, read_mask: 1, write_mask: 1 },
  { address: 7, ident: 21, read_mask: 2147483649, write_mask: null },
]});

test("Kanalbelegung: bestehendes Profil ohne Vorschlag oder Prüfbytes, inklusive I31 und Q15", async () => {
  const f = fixture();
  assert.ok(f.get("usage").disabled);
  chooseLink(f);
  f.edit(f.rows()[0].input, "keine Prüfbytes");
  f.win.yes = false;
  f.click("usage");
  assert.equal(f.calls.length, 0);
  f.win.yes = true;
  f.click("usage");
  f.click("usage");
  assert.equal(f.calls.length, 1);
  const [{url, options, answer}] = f.calls;
  assert.equal(url, "/api/profile-usage");
  assert.equal(options.body, profile.encode(doc));
  assert.deepEqual([options.method, options.mode, options.redirect], ["POST", "same-origin", "error"]);
  assert.equal(f.document.activeElement, f.get("usage-status"));
  f.get("from").focus();
  answer(usageData());
  await flush();
  assert.equal(f.document.activeElement, f.get("from"));
  const list = f.get("usage-list");
  assert.equal(list.hidden, false);
  assert.deepEqual(list.children.map(c => c.children.map(n => n.textContent)), [
    ["S5", "Gelesen: keine", "Nicht gelesen: I0–I15", "Beschrieben: Q15", "Nicht beschrieben: Q0–Q14"],
    ["S6", "Gelesen: I0", "Nicht gelesen: I1–I15", "Beschrieben: Q0", "Nicht beschrieben: Q1–Q15"],
    ["S7", "Gelesen: I0, I31", "Nicht gelesen: I1–I30", "Keine Ausgänge"],
  ]);
  assert.match(f.get("allocation").textContent, /Eingang gelesen .* Ausgang nicht beschrieben/);
  f.get("do").children[0].click();
  assert.match(f.get("allocation").textContent, /bereits beschrieben/);
  assert.equal(f.get("allocation").dataset.error, "true");
  f.get("di").children[16].click();
  assert.match(f.get("allocation").textContent, /Eingang nicht gelesen/);
  assert.equal(f.get("program").value, doc.program);
  assert.equal(f.calls.length, 1);
  f.edit(f.rows()[1].addr, "12");
  assert.ok(list.hidden && f.get("allocation").hidden);
  assert.equal(list.textContent, "");
});

test("Kanalbelegung: stiller Wechsel vor Antwort zeigt keine fremde Belegung am Vorschlag", async () => {
  const f = fixture();
  chooseLink(f);
  f.click("usage");
  f.get("to").value = "5";
  f.calls[0].answer(usageData());
  await flush();
  assert.ok(f.get("allocation").hidden);
  assert.equal(f.get("allocation").textContent, "");
  f.click("test-line");
  assert.equal(f.calls.length, 1);
});

test("Kanalbelegung: Auswahl nach stiller ST-Änderung verwirft die alte Belegung", async () => {
  const f = fixture();
  chooseLink(f);
  f.click("usage");
  f.calls[0].answer(usageData());
  await flush();
  f.get("program").value = "S6.Q15 := TRUE;";
  f.get("do").children[15].click();
  assert.ok(f.get("allocation").hidden && f.get("usage-list").hidden);
  assert.equal(f.get("allocation").textContent, "");
});

test("Kanalbelegung: falsche Stationen, Bitbreiten oder fehlende Schreiber zeigen keine Teilstände", async () => {
  const f = fixture();
  chooseLink(f);
  for (const change of [r => r.reverse(), r => r.pop(), r => r[0].read_mask = 65536,
    r => r[0].write_mask = 65536, r => r[0].extra = "x", r => r[1].read_mask = true,
    r => r[1].write_mask = -1, r => r[2].write_mask = 0, r => r[2].read_mask = 4294967296,
    r => r[2].read_mask = -2147483648, r => r[0].write_mask = r[1].write_mask = 0]) {
    const data = usageData();
    change(data.stations);
    f.click("usage");
    f.calls.at(-1).answer(data);
    await flush();
    assert.ok(f.get("usage-list").hidden && f.get("allocation").hidden);
    assert.match(f.get("usage-status").textContent, /passt nicht/);
    assert.equal(f.get("usage").disabled, false);
  }
});

test("Kanalbelegung: Änderungen, Fehler und Anhängen verwerfen verspätete Ergebnisse", async () => {
  const f = fixture();
  chooseLink(f);
  f.click("usage");
  f.edit(f.get("program"), doc.program + " ");
  f.click("usage");
  f.calls[0].answer(usageData());
  await flush();
  assert.ok(f.get("usage-list").hidden && f.get("usage").disabled);
  f.calls[1].answer({error: "Unbekanntes Symbol"}, false);
  await flush();
  assert.match(f.get("usage-status").textContent, /Unbekanntes Symbol/);
  f.click("usage");
  f.calls[2].fail(Error("Offline"));
  await flush();
  assert.ok(f.get("usage-list").hidden && !f.get("usage").disabled);
  f.click("test-line");
  f.calls[3].answer(linkedData());
  await flush();
  f.click("usage");
  f.click("append");
  f.calls[4].answer(usageData());
  await flush();
  assert.match(f.get("program").value, /S6.Q15 := S7.I31;/);
  assert.ok(f.get("usage-list").hidden && f.get("allocation").hidden);
});

// Mit ShadowEvents.comparison_line über die Beispieldatei und deren kompakten Download erzeugt.
const run = "b1370ee6a2826835", stand = "a".repeat(32);
const original = "0c3a8db0b43e7d1b428a93f29401ae7271db08c00ec1237eced581ea82880e96";
const exported = "b6ce49b528d8a2af331692fd3727689913278a675ac17d6dca0333ed98d7de54";
const plan = "e2e9c6338f4690b3e4f608103e91a7ea300dffb071bfcc9290e5f1dcd598706f";
const line = "SENTINEL-MISCHLAUF 1 " + run + " " + stand + " 2 " + original + " " + plan;
const exact = line.replace(original, exported);
const sha = text => createHash("sha256").update(text).digest("hex");

const decodePast = (raw, draft = doc) => history.decode(raw, draft, webcrypto.subtle, profile.compareReceipt);

const boundPast = fs.readFileSync(__dirname + "/../../examples/mischprofil.verlauf-v2.txt", "utf8");

test("Verlauf V2: alle Runden und Laufdaten, LF und CRLF, 1 bis 256 Runden", async () => {
  const bind = text => {
    const rows = text.trimEnd().split("\n"), prefix = rows.pop().replace("MISCHLAUF 1", "MISCHLAUF 2");
    return rows.concat(prefix + " " + sha([prefix, ...rows].join("\n"))).join("\n");
  };
  assert.equal(bind(past), boundPast.trimEnd());
  const rows = past.trimEnd().split("\n");
  for (const n of [1, 256]) {
    const record = Array.from({length:n}, (_, i) => rows[0].replace("#1", "#" + (i+1)))
      .concat(rows.at(-1).replace(" - 5 ", " - " + n + " ")).join("\n");
    const result = await decodePast(bind(record));
    assert.equal(result.samples.length, n);
    assert.ok(result.receipt.checksum);
  }
  assert.deepEqual((await decodePast(boundPast.replaceAll("\n","\r\n"))).samples, (await decodePast(past)).samples);
  const bad = boundPast.trimEnd();
  for (const text of [bad.replace("+90.", "+91."), bad.replace("2147483649","1").replace("berechnet=32768","berechnet=0"),
    bad.replace("0000000000000001",run), bad.replace(" - ", " "+stand+" "), bad.replace(original, "b".repeat(64)),
    bad.replace("S7 IW=0","S7 IW=9"), bad.replace("berechnet=0","berechnet=1"), bad.slice(0,-1)+"0"]) {
    await assert.rejects(decodePast(text), /Rundenprüfsumme/);
  }
  for (const text of [bad.slice(0,-65),bad.slice(0,-1),bad.replace("MISCHLAUF 2","MISCHLAUF 1"),bad+" "]) {
    await assert.rejects(decodePast(text),/Vergleichszeile/);
  }
  const boundary = " ".repeat(65536 - Buffer.byteLength(bad)) + bad;
  await assert.rejects(decodePast(boundary), /Rundenprüfsumme/);
  await assert.rejects(decodePast(boundary + "\n"), /64 KiB/);
  await assert.rejects(decodePast(bind(past.replace("#5", "#4"))),/widersprüchliche/);
});

test("Verlauf V2: Zeile allein ist kein Rundenvergleich, falsche Kopie entfernt Kurven", async () => {
  const f = fixture();
  f.win.crypto = {subtle: {digest: async (_, data) => Buffer.from(sha(data), "hex")}};
  f.sample();
  f.edit(f.get("receipt"), boundPast.trimEnd().split("\n").at(-1));
  f.click("compare");
  await flush();
  assert.match(f.get("comparison").textContent, /nur mit vollständigem Verlauf prüfbar/);
  const paste = async text => {
    f.edit(f.get("past-text"),text);
    f.click("past-load");
    await flush();
  };
  await paste(boundPast);
  assert.match(f.get("past-status").textContent,/Rundenprüfsumme V2 stimmt · kein Abschlussnachweis/);
  assert.ok(!f.get("past-view").hidden);
  await paste(boundPast.replace("+200.", "+201."));
  assert.match(f.get("past-status").textContent,/Rundenprüfsumme stimmt nicht/);
  assert.ok(f.get("past-view").hidden);
  assert.equal(f.get("past-chart").children.length, 0);
  assert.equal(f.calls.length, 0);
});

test("Verlauf V2: späte Rundenprüfung nach Eingabewechsel verworfen", async () => {
  const f = fixture();
  let resolve;
  f.win.crypto = {subtle:{digest:async (_,data) => new TextDecoder().decode(data).startsWith("SENTINEL-MISCHLAUF")
    ? new Promise(done => {resolve = () => done(Buffer.from(sha(data),"hex"));}) : Buffer.from(sha(data),"hex")}};
  f.sample();
  f.edit(f.get("past-text"),boundPast);
  f.click("past-load");
  await flush();
  f.edit(f.get("past-text"),"Neu");
  resolve();
  await flush();
  assert.ok(f.get("past-view").hidden);
  assert.doesNotMatch(f.get("past-status").textContent,/V2 stimmt/);
  assert.ok(!f.get("past-load").disabled);
});

const contactHistory = fs.readFileSync(__dirname + "/../../examples/mischprofil.rueckmeldung.txt","utf8");
async function feedbackView(text = contactHistory) {
  const f = fixture();
  f.win.crypto = {subtle: {digest: async (_, data) => Buffer.from(sha(data), "hex")}};
  const p = key => f.get("past-" + key);
  f.sample();
  async function show(value) {
    f.edit(p("text"), value);
    f.click("past-load");
    await flush();
  }
  await show(text);
  assert.ok(!p("view").hidden, p("status").textContent);
  return {...f, p, show};
}

test("Rückmeldespur: nur nach Auswahl, Nullvorgabe nie aus dem Rechenbit", async () => {
  const {p, edit, click, calls, document} = await feedbackView();
  assert.ok(p("feedback"), "Rückmeldeauswahl fehlt");
  assert.ok(!p("feedback").hidden);
  assert.equal(p("contact").children.length, 65);
  assert.equal(p("contact").value, "-");
  const plot = () => p("chart").children[0];
  const paths = () => plot().querySelectorAll("path");
  assert.equal(paths().length, 2);
  edit(p("out"), "15");
  assert.match(p("for").textContent, /S5\.Q15/);
  edit(p("contact"), "62");
  assert.equal(paths().length, 3);
  assert.ok(p("source").hidden);
  assert.match(p("deviation").textContent, /2 von 5 .*Runde 2 .*40 ms/);
  assert.equal(p("deviation").dataset.mismatch, "true");
  assert.deepEqual(p("chart").children[1].children.map(c=>c.textContent),
    ["Eingang\nS7.I30","Bericht\nS5.Q15","Vorgabe\nNull"]);
  assert.match(p("values").textContent, /S7.I30 = 0 .*S5.Q15 .* = 0 .*Nullvorgabe = 0/);
  assert.equal(paths()[0].getAttribute("d"),"M6 48 H163.6 V12 H360.6 V48 H597 V12 H794 V48");
  assert.equal(paths()[1].getAttribute("d"),"M6 112 H163.6 V112 H360.6 V76 H597 V112 H794 V112");
  assert.equal(paths()[2].getAttribute("d"),"M6 176 H163.6 V176 H360.6 V176 H597 V176 H794 V176");
  p("next").focus();
  for (const n of [1,3,1]) {
    click("past-next");
    assert.equal(p("round").value,String(n));
    assert.match(p("values").textContent, /S7.I30 = 1 .*S5.Q15 .* = 0 .*Abweichung/);
    assert.equal(document.activeElement,p("next"));
  }
  edit(p("round"), "2");
  assert.match(p("values").textContent, /S7.I30 = 0 .*S5.Q15 .* = 1 .*Nullvorgabe = 0/);
  assert.doesNotMatch(p("values").textContent, /Abweichung/);
  edit(p("contact"), "-");
  assert.ok(!p("source").hidden && p("next").hidden);
  assert.equal(paths().length,2);
  assert.equal(p("deviation").textContent,"");
  assert.deepEqual(calls,[]);
});

test("Rückmeldespur: neue Paarung nach Ausgangswechsel, nie für V1 oder falsche Prüfsumme", async () => {
  const {p, edit, show, click, calls} = await feedbackView();
  edit(p("out"), "15");
  edit(p("contact"), "62");
  edit(p("out"), "16");
  assert.match(p("for").textContent, /S6.Q0/);
  assert.equal(p("contact").value, "-");
  assert.ok(p("next").hidden && !p("source").hidden);
  assert.equal(p("deviation").textContent, "");
  edit(p("contact"), "63");
  assert.match(p("deviation").textContent, /2 von 5 .*Runde 3/);
  p("out").value = "15";
  click("past-next");
  assert.equal(p("contact").value, "-");
  assert.equal(p("round").value,"0");
  assert.doesNotMatch(p("values").textContent,/Nullvorgabe/);
  edit(p("contact"), "62");
  await show(past);
  assert.ok(!p("view").hidden && p("feedback").hidden);
  assert.equal(p("contact").children.length, 0);
  assert.equal(p("deviation").textContent, "");
  assert.equal(p("chart").children[0].querySelectorAll("path").length,2);
  await show(boundPast);
  assert.equal(p("contact").value, "-");
  edit(p("contact"), "62");
  assert.match(p("deviation").textContent, /0 von 5/);
  assert.equal(p("deviation").dataset.mismatch, "false");
  assert.ok(p("next").hidden);
  await show(contactHistory.replace("1073741825","1"));
  assert.match(p("status").textContent,/Rundenprüfsumme stimmt nicht/);
  assert.ok(p("view").hidden && p("feedback").hidden && p("next").hidden);
  for (const id of ["for","deviation","chart","contact","values"]) assert.equal(p(id).textContent,"");
  assert.deepEqual(calls,[]);
});

test("Rückmeldespur: einzelne oder 256 gleichzeitige Runden und I31 ausdrücklich wählbar", async () => {
  for (const count of [1,256]) {
    const lines = past.trimEnd().split("\n");
    const prefix = lines.pop().replace("MISCHLAUF 1","MISCHLAUF 2").replace(" - 5 "," - "+count+" ");
    const rows = Array.from({length:count},(_,i) => lines[0].replace("#1","#"+(i+1))
      .replace("S7 IW=0","S7 IW="+(i===count-1 ? 2147483648 : 0)));
    const text = rows.concat(prefix+" "+sha([prefix,...rows].join("\n"))).join("\r\n");
    const {p,edit,click} = await feedbackView(text);
    edit(p("contact"), "63");
    const unit = count === 1 ? " Runde" : " Runden";
    assert.ok(p("deviation").textContent.includes("1 von "+count+unit+" · zuerst Runde "+count+" · +0 ms"));
    assert.equal(p("chart").children[0].querySelectorAll("circle").length,3*count);
    click("past-next");
    assert.equal(p("round").value,String(count-1));
    assert.match(p("values").textContent,/S7.I31 = 1 .*Abweichung/);
    if (count > 1) assert.match(p("scale").textContent,/Gleiche Zeiten/);
  }
});

test("Rückmeldespur: bei stiller Änderung vor Sprung oder geleertem Verlauf keine Altdaten", async () => {
  for (const field of ["past-text","program","past-contact","clear"]) {
    const {p,get,click,edit} = await feedbackView();
    edit(p("contact"), "62");
    if (field === "clear") click("past-clear");
    else {
      get(field).value = field === "past-contact" ? "63" : "neu";
      click("past-next");
    }
    assert.ok(p("view").hidden && p("feedback").hidden && p("next").hidden);
    assert.equal(p("deviation").textContent,"");
    assert.equal(p("chart").children.length,0);
  }
});

test("Verlauf: nur vollständige, geordnete und zum Plan passende Kopie, Nanosekunden und I31", async () => {
  const parsed = await decodePast(past.trimEnd().replaceAll("\n", "\r\n") + "\r\n");
  assert.deepEqual(parsed.deltas, [40000000, 50000000, 60000000, 50000000]);
  assert.equal(parsed.samples[2].words[2].input, 2147483649);
  assert.equal(parsed.samples[2].words[0].output, 32768);
  assert.equal(parsed.samples[2].words[2].output, null);
  assert.equal(parsed.receipt.sameBytes, false);
  assert.ok(parsed.receipt.samePlan);
  await assert.rejects(decodePast(past, {...doc, program: doc.program + " "}), /Plan oder ST/);
  await assert.rejects(history.decode(past, doc, null, profile.compareReceipt), /Browserkontext/);
  for (const bad of [past + "\n\n", past.repeat(2), past.slice(past.indexOf("#2")), "Ä".repeat(32769),
    past.replace(" - 5 ", " - 4 "), past.replace("S7 IW", "S6 IW"), past.replace("IW=0", "IW=-1"),
    past.replace("IW=0", "IW=65536"), past.replace("2147483649", "4294967296"),
    past.replace("berechnet=0", "berechnet=65536"), past.replace("berechnet=0", "keine Ausgänge"),
    past.replace("keine Ausgänge", "berechnet=0"), past.replace("#4", "#3"),
    past.replace("+0.", "+1."), past.replace("+90.", "+39."), past.replace("+200.", "+450."),
    past.replace("+150.", "+150,")]) await assert.rejects(decodePast(bad));
});

test("Verlauf: 1 und 256 Runden, gleiche Zeiten, knapp unter Frist, Gesamtgrenze", async () => {
  const rows = past.trimEnd().split("\n"), receipt = rows.at(-1);
  const make = times => times.map((t, i) => rows[0].replace("#1 +0.000000", "#" + (i + 1) + " +" + t))
    .concat(receipt.replace(" - 5 ", " - " + times.length + " ")).join("\n");
  assert.deepEqual((await decodePast(make(["0.000000"]))).deltas, []);
  const raw = make(Array(256).fill("0.000000"));
  assert.equal((await decodePast(raw)).samples.length, 256);
  assert.equal((await decodePast(make(["0.000000", "299.999999"]))).span, 299999999);
  const times = Array.from({length: 41}, (_, i) => (i * 250).toFixed(6));
  await assert.rejects(decodePast(make(times)));
  times[40] = "9999.999999";
  assert.equal((await decodePast(make(times))).span, 9999999999);
});

test("Verlauf: echte Zeitpositionen, ausgewählte Bits, Einzelrunde und Leeren ohne POST", async () => {
  const f = fixture();
  f.win.crypto = { subtle: { digest: async (_, data) => Buffer.from(sha(data), "hex") } };
  const p = key => f.get("past-" + key);
  f.sample();
  f.edit(p("text"), past);
  f.click("past-load");
  assert.equal(f.document.activeElement, p("status"));
  await flush();
  assert.equal(p("view").hidden, false, p("status").textContent);
  assert.match(p("stats").textContent, /40 \/ 50 \/ 60/);
  assert.equal(p("in").children.length, 64);
  assert.equal(p("out").children.length, 32);
  f.edit(p("in"), "63");
  f.edit(p("out"), "15");
  f.edit(p("round"), "2");
  assert.match(p("values").textContent, /Runde 3 .*90 ms .*S7.I31 = 1 .*S5.Q15 berechnet = 1/);
  assert.equal(Number(p("chart").querySelector("line").getAttribute("x1")), 6 + 788 * 90 / 200);
  f.edit(p("round"), "3");
  assert.match(p("values").textContent, /S7.I31 = 1 .*S5.Q15 berechnet = 0/);
  f.edit(f.get("program"), doc.program + " ");
  assert.ok(p("view").hidden);
  assert.equal(p("chart").children.length, 0);
  f.edit(f.get("program"), doc.program);
  const rows = past.trimEnd().split("\n");
  f.edit(p("text"), rows[0] + "\n" + rows.at(-1).replace(" - 5 ", " - 1 "));
  f.click("past-load");
  await flush();
  assert.match(p("stats").textContent, /kein Startabstand/);
  assert.ok(!p("view").hidden);
  f.click("past-clear");
  assert.equal(p("text").value, "");
  assert.ok(p("view").hidden && p("load").disabled && p("clear").disabled);
  assert.equal(f.document.activeElement, p("text"));
  assert.equal(f.calls.length, 0);
});

test("Verlauf: stiller Wechsel des ST oder der Runden vor Kanalauswahl entfernt die Kurven", async () => {
  for (const field of ["program", "past-text"]) {
    const f = fixture();
    f.sample();
    f.win.crypto = { subtle: { digest: async (_, data) => Buffer.from(sha(data), "hex") } };
    f.edit(f.get("past-text"), past);
    f.click("past-load");
    await flush();
    assert.equal(f.get("past-view").hidden, false);
    f.get(field).value += " ";
    f.edit(f.get("past-round"), "2");
    assert.ok(f.get("past-view").hidden);
    assert.equal(f.get("past-values").textContent, "");
  }
});

test("Verlauf: verspätete Hashantwort darf ungültige neue Eingabe nicht ersetzen", async () => {
  const f = fixture(), pending = [];
  f.sample();
  f.win.crypto = { subtle: { digest: () => new Promise(ok => pending.push(ok)) } };
  f.edit(f.get("past-text"), past);
  f.click("past-load");
  f.edit(f.get("past-text"), "falsch");
  f.click("past-load");
  pending[0](Buffer.from(exported, "hex"));
  pending[1](Buffer.from(plan, "hex"));
  await flush();
  assert.match(f.get("past-status").textContent, /Vergleichszeile/);
  assert.ok(f.get("past-view").hidden);
  assert.equal(f.calls.length, 0);
});

test("Laufvergleich: Datei, Download und Plan mit ST unterscheiden, keine Aktualität ableiten", async () => {
  const compare = (text, draft = doc) => profile.compareReceipt(text, draft, webcrypto.subtle);
  assert.equal(sha(example), original);
  assert.equal(sha(profile.encode(doc)), exported);
  const base = { run, installation: stand, rounds: 2, sameBytes: false, samePlan: true };
  assert.deepEqual(await compare(line + "\r\n"), base);
  assert.deepEqual(await compare(exact), { ...base, sameBytes: true });
  assert.deepEqual(await compare(exact.replace(stand + " 2", "- 256")),
    { ...base, installation: "-", rounds: 256, sameBytes: true });
  for (const change of [{master: 1}, {stations: [...doc.stations].reverse()},
    {program: doc.program + " "}, {program: doc.program.replace("\n", "\r\n")}]) {
    assert.deepEqual(await compare(exact, { ...doc, ...change }), { ...base, samePlan: false });
  }
});

test("Laufvergleich: falsche Version, Form, Rundenzahl, widersprüchliche Hashes und fehlendes SHA-256", async () => {
  for (const value of ["", line.repeat(2), line + "\n\n", line + " ", line.replace(" 1 ", " 2 "),
    line.replace(run, "XYZ"), line.replace(stand, "abc"), line.replace(original, original.toUpperCase()),
    ...["257", "0", "01", "1.5"].map(n => line.replace(" 2 ", " " + n + " "))]) {
    await assert.rejects(profile.compareReceipt(value, doc, webcrypto.subtle), /Vergleichszeile/);
  }
  await assert.rejects(profile.compareReceipt(exact.replace(plan, original), doc, webcrypto.subtle), /Widersprüchlich/);
  await assert.rejects(profile.compareReceipt(line, doc), /sicheren Browserkontext/);
  await assert.rejects(profile.compareReceipt(line, doc, { digest: async () => new Uint8Array(0) }), /fehlgeschlagen/);
});

const stopLine = "SENTINEL-MISCHSTAND 1 " + stand + " " + original + " " + plan;

const checkTypes = (text, draft = doc) => profile.compareDiagnosis(text, draft, webcrypto.subtle);

test("Typabgleich: vollständige Diagnosefenster, Solltyp, abweichende und fehlende Antworten", async () => {
  const report = await checkTypes(typeLine + "\r\n");
  assert.equal(report.samePlan, true);
  assert.equal(report.sameBytes, false);
  assert.deepEqual(report.stations.map(s => [s.address, s.ident, s.matches, s.verdict]), [
    [5, 23, true, "Identnummer in beiden Antwortfenstern passend"],
    [6, 23, false, "Abweichende Identnummer"],
    [7, 21, false, "Nur eine passende Beobachtung"],
  ]);
  assert.deepEqual(report.stations[0].seen[0], {ident: 23, master: 255, status: [4, 4, 0]});
  assert.equal(report.stations[2].seen[0], null);
  const other = await checkTypes(typeLine.replace(original, exported)
    .replace("S6=000400FF0015", "S6=00040000FFFE").replace("S7=-/000400FF0015", "S7=-/-"));
  assert.equal(other.sameBytes, true);
  assert.equal(other.stations[1].verdict, "Wechselnde Identnummer");
  assert.equal(other.stations[1].seen[0].master, 0);
  assert.equal(other.stations[2].verdict, "Keine Antwort");
});

test("Typabgleich: maximaler Plan, hohe Adressen und beide Masterdarstellungen", async () => {
  const stations = Array.from({length: 32}, (_, i) => ({address: 125 - i, ident: 23}));
  const draft = {...doc, master: 93, stations, program: "S125.Q15 := S94.I0;"};
  const canonical = JSON.stringify(draft, ["format", "master", "program", "stations", "address", "ident", "version"]);
  const fields = stations.map(s => "S" + s.address + "=0004005D0017/000400FF0017");
  const text = ["SENTINEL-MISCHDIAG", 1, sha(profile.encode(draft)), sha(canonical), ...fields].join(" ");
  const report = await checkTypes(text, draft);
  assert.equal(report.stations.length, 32);
  assert.ok(report.stations.every(row => row.matches));
  assert.deepEqual(report.stations[31].seen.map(s => s.master), [93, 255]);
});

test("Typabgleich: keine Teilzuordnung bei Planänderung, ungültigen Rahmen oder Fremdmaster", async () => {
  for (const change of [{master: 1}, {program: doc.program + " "}, {stations: [...doc.stations].reverse()}]) {
    await assert.rejects(checkTypes(typeLine, {...doc, ...change}), /Keine Stationszuordnung/);
  }
  for (const text of [null, line, stopLine, typeLine + "\n\n", typeLine + " S8=-/-", typeLine.repeat(6),
    typeLine.replace(" 1 ", " 2 "), typeLine.replace("S7=", "S6="), typeLine.replace("S5=", "S05="),
    typeLine.slice(0, -1), typeLine.split(" S7")[0], typeLine.replace("-/", ""), typeLine + "/-",
    ...["000400FF0000", "000400FFFFFF", "000400010017", "000000FF0017", "800400FF0017",
      "000400ff0017", "000400FF001X"].map(value => typeLine.replace("040400FF0017", value))]) {
    await assert.rejects(checkTypes(text), /Vergleichszeile/);
  }
  await assert.rejects(profile.compareDiagnosis(typeLine, doc, null), /Browserkontext/);
  await assert.rejects(profile.compareStand(typeLine, doc, webcrypto.subtle), /Vergleichszeile/);
  await assert.rejects(profile.compareReceipt(typeLine, doc, webcrypto.subtle), /Vergleichszeile/);
});

test("Typabgleich: Status getrennt vom Typ, Entwurfsbindung, keine Geräte- oder Serveraktion", async () => {
  const f = fixture();
  f.sample();
  const result = f.get("comparison"), list = f.get("findings"), input = f.get("receipt");
  f.win.crypto = {subtle: {digest: async (_, data) => Buffer.from(sha(data), "hex")}};
  f.edit(input, typeLine);
  f.click("compare");
  await flush();
  assert.equal(f.document.activeElement, result);
  assert.match(result.textContent, /kein Online-Status/);
  assert.match(result.textContent, /1 von 3/);
  assert.equal(result.dataset.error, "true");
  assert.equal(list.children.length, 3);
  assert.match(list.children[0].textContent, /Konfigurationsfehler/);
  assert.match(list.children[1].textContent, /Soll 0x0017.*Abweichende Identnummer/);
  assert.match(list.children[2].textContent, /Timeout/);
  assert.deepEqual(f.rows().map(r => r.input.value), inputs);
  f.edit(f.get("program"), doc.program + " ");
  assert.equal(list.children.length, 0);
  f.click("compare");
  await flush();
  assert.match(result.textContent, /Keine Stationszuordnung/);
  f.edit(f.get("program"), doc.program);
  f.click("compare");
  await flush();
  assert.equal(list.children.length, 3);
  f.edit(input, stopLine);
  assert.equal(list.children.length, 0);
  f.edit(input, typeLine);
  delete f.win.SentinelDPDiagnosis;
  f.click("compare");
  await flush();
  assert.match(result.textContent, /Statusauswertung nicht verfügbar/);
  assert.equal(list.children.length, 0);
  assert.equal(f.calls.length, 0);
});

test("Typabgleich: geänderte ST-Zeilenenden beim Import melden, keine Zuordnung zum Original", async () => {
  for (const ending of ["\r", "\r\n"]) {
    const f = fixture();
    const draft = {...doc, program: doc.program.replace("\n", ending)};
    const source = profile.encode(draft);
    const target = JSON.stringify(draft, ["format", "master", "program", "stations", "address", "ident", "version"]);
    f.load(file(source));
    await flush();
    assert.equal(f.get("program").value, doc.program);
    assert.match(f.get("status").textContent, /ST-Zeilenenden auf LF geändert.*Planhash weicht/);
    f.win.crypto = {subtle: {digest: async (_, data) => Buffer.from(sha(data), "hex")}};
    f.edit(f.get("receipt"), typeLine.replace(original, sha(source)).replace(plan, sha(target)));
    f.click("compare");
    await flush();
    assert.match(f.get("comparison").textContent, /Keine Stationszuordnung/);
    assert.equal(f.get("findings").children.length, 0);
  }
});

test("Typabgleich: verspätete Antwort nach stiller ST- oder Zeilenänderung verwerfen", async () => {
  for (const field of ["program", "receipt"]) {
    const f = fixture(), pending = [];
    f.sample();
    f.win.crypto = {subtle: {digest: () => new Promise(resolve => pending.push(resolve))}};
    f.edit(f.get("receipt"), typeLine);
    f.click("compare");
    f.get(field).value += " ";
    pending[0](Buffer.from(exported, "hex"));
    pending[1](Buffer.from(plan, "hex"));
    await flush();
    assert.equal(f.get("comparison").textContent, "Kein Vergleich durchgeführt.");
    assert.equal(f.get("findings").children.length, 0);
    assert.equal(f.get("compare").disabled, false);
  }
});

const moment = "Momentaufnahme · Lauf " + run + " · RAM-Stand " + stand +
  " · Datei SHA-256: " + original + " · Plan und ST SHA-256: " + plan +
  " · Nullprüfbetrieb · 1/3 Scans · letzter Scanstart vor 299.999999 ms" +
  " · noch kein Startabstand · keine AUS-Bestätigung";
const second = moment.replace("1/3", "2/3").replace("noch kein Startabstand",
  "Startabstände bisher Min/Mittel/Max [ms]: 45.000000 / 45.000000 / 45.000000");

test("Dienstkopie: beide Hashes, kein Ersatz für Stand, Abschluss oder Verlauf", async () => {
  const check = (text, draft = doc) => profile.compareService(text, draft, webcrypto.subtle);
  const expected = { run, installation: stand, scans: 1, rounds: 3, sameBytes: false, samePlan: true };
  const sample = fs.readFileSync(__dirname + "/../../examples/mischprofil.dienststand.txt", "utf8");
  assert.deepEqual(await check(sample), { ...expected, run: "0000000000000002", scans: 3, rounds: 5 });
  assert.deepEqual(await check(moment + "\r\n"), expected);
  assert.deepEqual(await check(second.replace(original, exported)), { ...expected, sameBytes: true, scans: 2 });
  assert.deepEqual(await check(moment, { ...doc, program: doc.program + " " }), { ...expected, samePlan: false });
  const third = second.replace("2/3", "3/3").replace("45.000000 / 45.000000", "44.999999 / 45.000000");
  assert.equal((await check(third)).scans, 3); // Mittel gerundet
  await assert.rejects(check(moment.replace(original, exported).replace(plan, original)), /Widersprüchlich/);
  await assert.rejects(profile.compareService(moment, doc), /Browserkontext/);
  await assert.rejects(profile.compareReceipt(moment, doc, webcrypto.subtle), /Vergleichszeile/);
  await assert.rejects(profile.compareStand(moment, doc, webcrypto.subtle), /Vergleichszeile/);
  await assert.rejects(decodePast(past.slice(0, past.indexOf("SENTINEL-MISCHLAUF")) + moment), /Vergleichszeile/);
  for (const invalid of [line, stopLine, typeLine, moment + " ", moment + "\n\n", moment.slice(0, -1),
    moment.replace(stand, "-"), moment.replace(run, "Test"), moment.replace("Nullprüfbetrieb", "Abschluss"),
    moment.replace("1/3", "0/3"), moment.replace("1/3", "1/257"), moment.replace("1/3", "4/3"),
    moment.replace("1/3", "2/3"), second.replace("2/3", "1/3"), second.replace("45.000000", "44.000000"),
    second.replace("2/3", "256/256"), second.replace("299.999999", "300.000000"),
    second.replace("299.999999", "NaN"), second.replace("45.000000", "045.000000"),
    moment.replace(/letzter Scanstart.*Startabstand/, "kein frischer Scan bestätigt")]) {
    await assert.rejects(check(invalid), /Momentaufnahme/);
  }
});

test("Dienstkopie: exakt erzwungene zehn Sekunden sind trotz gerundetem Mittel nicht möglich", async () => {
  const fixed = second.replace("2/3", "101/101").replaceAll("45.000000", "100.000000");
  await assert.rejects(profile.compareService(fixed, doc, webcrypto.subtle), /Momentaufnahme/);
  const below = fixed.replaceAll("100.000000", "99.999999");
  assert.equal((await profile.compareService(below, doc, webcrypto.subtle)).scans, 101);
});

test("Dienstkopie: Anzeige nur lokal, kein Aktualitätsversprechen und kein nachträglicher Entwurfswechsel", async () => {
  const f = fixture();
  f.sample();
  const result = f.get("comparison"), receipt = f.get("receipt");
  f.win.crypto = { subtle: { digest: async (_, data) => Buffer.from(sha(data), "hex") } };
  f.edit(receipt, second);
  f.click("compare");
  await flush();
  assert.equal(f.document.activeElement, result);
  for (const part of ["kein Online-Status", "kein Abschlussnachweis", run, stand, "damals 2/3 Scans",
    "Plan und ST: gleich", "Laufdatei: abweichend"]) assert.ok(result.textContent.includes(part));
  assert.doesNotMatch(result.textContent, /letzter Scanstart|45\.000000/);
  f.edit(f.get("master"), "1");
  f.click("compare");
  await flush();
  assert.match(result.textContent, /Plan und ST: abweichend/);
  f.click("compare");
  f.edit(receipt, stopLine);
  await flush();
  assert.equal(result.textContent, "Kein Vergleich durchgeführt.");
  assert.equal(f.calls.length, 0);
});

test("STOP-Stand: Stand-ID und beide Hashes, kein Ersatz für abgeschlossene Läufe", async () => {
  const check = (text, draft = doc) => profile.compareStand(text, draft, webcrypto.subtle);
  const expected = {installation: stand, sameBytes: false, samePlan: true};
  assert.deepEqual(await check(stopLine + "\r\n"), expected);
  const compact = stopLine.replace(original, exported);
  assert.deepEqual(await check(compact), {...expected, sameBytes: true});
  assert.deepEqual(await check(stopLine, {...doc, program: doc.program + " "}), {...expected, samePlan: false});
  for (const invalid of ["", line, stopLine + " ", stopLine + "\n\n", stopLine.replace(stand, "-"),
    stopLine.replace(stand, stand.toUpperCase()), stopLine.replace(" 1 ", " 2 "), stopLine.slice(0, -1)]) {
    await assert.rejects(check(invalid), /Vergleichszeile/);
  }
  await assert.rejects(check(compact.replace(plan, original)), /Widersprüchlich/);
  await assert.rejects(profile.compareStand(stopLine, doc, null), /Browserkontext/);
  await assert.rejects(profile.compareReceipt(stopLine, doc, webcrypto.subtle), /Vergleichszeile/);
  const rowsWithStand = past.slice(0, past.indexOf("SENTINEL-MISCHLAUF")) + stopLine;
  await assert.rejects(decodePast(rowsWithStand), /Vergleichszeile/);
});

test("STOP-Stand: 32 Stationen im RAM, kein passender Prüflauf oberhalb von drei Stationen", async () => {
  const large = { ...doc, stations: Array.from({length: 32}, (_, i) => ({address: i + 1, ident: 23})),
    program: "S1.Q0 := S32.I15;" };
  const canonical = JSON.stringify(large, ["format", "master", "program", "stations", "address", "ident", "version"]);
  const source = sha(profile.encode(large)), target = sha(canonical);
  const change = s => s.replace(original, source).replace(plan, target);
  assert.deepEqual(await profile.compareStand(change(stopLine), large, webcrypto.subtle),
    { installation: stand, sameBytes: true, samePlan: true });
  await assert.rejects(profile.compareReceipt(change(line), large, webcrypto.subtle), /Vergleichszeile/);
  await assert.rejects(profile.compareService(change(moment), large, webcrypto.subtle), /Momentaufnahme/);
});

test("STOP-Stand: lokale Anzeige ohne Laufbehauptung, alte Antwort überschreibt keinen Laufvergleich", async () => {
  const f = fixture();
  f.sample();
  const result = f.get("comparison"), receipt = f.get("receipt"), pending = [];
  f.win.crypto = { subtle: { digest: async (_, data) => Buffer.from(sha(data), "hex") } };
  f.edit(receipt, stopLine);
  f.click("compare");
  await flush();
  assert.equal(f.document.activeElement, result);
  assert.match(result.textContent, /Kopie aus der STOP-Konsole · kein Online-Status/);
  assert.ok(result.textContent.includes("RAM-Stand " + stand));
  assert.match(result.textContent, /Plan und ST: gleich/);
  assert.match(result.textContent, /übernommener Datei: abweichend/);
  assert.doesNotMatch(result.textContent, /Lauf|Rechenrunden/);
  f.win.crypto = { subtle: { digest: () => new Promise(ok => pending.push(ok)) } };
  f.click("compare");
  f.edit(receipt, line);
  f.click("compare");
  for (const i of [2, 0]) {
    pending[i](Buffer.from(exported, "hex"));
    pending[i+1](Buffer.from(plan, "hex"));
    await flush();
    assert.match(result.textContent, /Historischer Vergleich/);
    assert.doesNotMatch(result.textContent, /STOP-Konsole/);
  }
  assert.equal(f.calls.length, 0);
});

test("Laufvergleich: lokaler Klick, Ergebnis und Fokus, Eingabe- und Entwurfsänderungen", async () => {
  const f = fixture();
  f.win.crypto = { subtle: { digest: async (_, data) => Buffer.from(sha(data), "hex") } };
  const result = f.get("comparison"), receipt = f.get("receipt");
  assert.ok(f.get("compare").disabled);
  f.sample();
  f.edit(receipt, exact);
  f.click("compare");
  assert.equal(f.document.activeElement, result);
  await flush();
  assert.match(result.textContent, /kein Online-Status/);
  assert.match(result.textContent, /Plan und ST: gleich/);
  assert.match(result.textContent, /bytegleich/);
  f.edit(f.get("master"), "1");
  assert.equal(result.textContent, "Kein Vergleich durchgeführt.");
  f.click("compare");
  await flush();
  assert.match(result.textContent, /Plan und ST: abweichend/);
  f.edit(receipt, "");
  assert.equal(result.textContent, "Kein Vergleich durchgeführt.");
  assert.ok(f.get("compare").disabled);
  assert.equal(f.calls.length, 0);
  assert.equal(f.dialogs.length, 1);
});

test("Laufvergleich: verzögerte Hashes und Fehler dürfen neueren Stand nicht überschreiben", async () => {
  const f = fixture(), pending = [], result = f.get("comparison");
  f.sample();
  f.win.crypto = { subtle: { digest: () => new Promise((ok, fail) => pending.push({ok, fail})) } };
  f.edit(f.get("receipt"), exact);
  f.click("compare");
  f.edit(f.get("program"), "S5.Q1 := TRUE;");
  pending[0].ok(Buffer.from(exported, "hex"));
  pending[1].ok(Buffer.from(plan, "hex"));
  await flush();
  assert.equal(result.textContent, "Kein Vergleich durchgeführt.");
  f.click("compare");
  f.edit(f.get("receipt"), "falsch");
  f.click("compare");
  await flush();
  pending[2].fail(Error("veraltet"));
  pending[3].fail(Error("veraltet"));
  await flush();
  assert.match(result.textContent, /Vollständige Vergleichszeile/);
  assert.equal(f.calls.length, 0);
});

test("Mischprofil: Originaldatei, Unicode, Duplikate, strikte Zahlen und Größenlimit", () => {
  const decode = text => profile.decode(Buffer.from(text), bus);
  assert.deepEqual(decode(example), doc);
  for (const raw of [example.replace('"version": 1', '"version": 1.0'), example.replace("23", "23e0"),
    example.replace('"master": 0', '"master": 9, "ma\\u0073ter": 0'), example.replace("23", "true"),
    example.replace('"master": 0', '"master": 7'), example.replace("S7.I0", "\\ud800"), example.padEnd(65537)]) {
    assert.throws(() => decode(raw));
  }
  assert.deepEqual(decode(example.padEnd(65536)), doc);
  const empty = { ...doc, program: "" };
  const program = "x".repeat(65532 - Buffer.byteLength(profile.encode(empty))) + "🧪";
  assert.equal(Buffer.byteLength(profile.encode({ ...doc, program })), 65536);
  assert.throws(() => profile.encode({ ...doc, program: program + "x" }));
});

test("Mischprofil: bestätigte vollständige Anfrage, zwei berechnete Ausgänge und Eingangsstation", async () => {
  const f = fixture();
  f.sample();
  f.win.yes = false;
  f.click("check");
  assert.equal(f.calls.length, 0);
  f.win.yes = true;
  f.click("check");
  f.click("check");
  assert.equal(f.calls.length, 1);
  const [{url, options, answer}] = f.calls;
  assert.equal(url, "/api/profile-check");
  assert.deepEqual([options.method, options.mode, options.redirect], ["POST", "same-origin", "error"]);
  assert.deepEqual(JSON.parse(options.body), {profile: JSON.stringify(doc), inputs: ["S5:0000", "S6:0100", "S7:01000080"]});
  assert.equal(f.document.activeElement.id, "mp-status");
  f.get("program").focus();
  answer(data());
  await flush();
  assert.equal(f.document.activeElement.id, "mp-program");
  assert.equal(f.get("result").hidden, false);
  assert.match(f.get("result").textContent, /32768.*berechnet 1.*keine Ausgänge/);
  f.edit(f.get("master"), "5");
  assert.equal(f.get("result").textContent, "");
  f.click("check");
  assert.match(f.get("status").textContent, /belegt/);
  assert.equal(f.calls.length, 1);
});

test("Mischprofil: Prüfbytes zurücksetzen, Zeilengrenzen und Löschbestätigung", () => {
  const f = fixture();
  f.sample();
  const { addr, input, type, remove } = f.rows()[2];
  f.edit(addr, "9");
  assert.equal(input.value, "00000000");
  f.edit(type, "23");
  assert.equal(input.value, "0000");
  f.edit(input, "ab");
  f.click("check");
  assert.match(f.get("status").textContent, /4 Hexziffern/);
  assert.equal(f.calls.length, 0);
  f.win.yes = false;
  remove.click();
  assert.equal(f.rows().length, 3);
  f.win.yes = true;
  remove.click();
  assert.equal(f.rows().length, 2);
  for (let i = 0; i < 31; i++) f.click("add");
  assert.equal(f.rows().length, 32);
  assert.equal(f.get("add").disabled, true);
  assert.equal(f.rows()[31].addr.value, "");
});

test("Mischprofil: geänderter Stand, veraltete Antwort und HTTP-Fehler ohne Teilziel", async () => {
  const f = fixture();
  f.sample();
  f.click("check");
  f.edit(f.get("program"), "abc");
  f.edit(f.get("program"), doc.program);
  f.click("check");
  f.calls[0].answer(data());
  await flush();
  assert.equal(f.get("check").disabled, true);
  assert.equal(f.get("result").hidden, true);
  f.calls[1].answer({ error: "Fehler in Zeile 1" }, false);
  await flush();
  assert.match(f.get("status").textContent, /Zeile 1/);
  f.click("check");
  f.calls[2].fail(Error("Timeout"));
  await flush();
  assert.equal(f.get("result").textContent, "");
  assert.equal(f.get("check").disabled, false);
  assert.equal(f.calls.length, 3);
});

test("Mischprofil: widersprüchliche Ergebnisse bleiben unsichtbar, Nullwarnung sichtbar", async () => {
  const f = fixture();
  f.sample();
  for (const patch of [r => r.master++, r => r.stations.reverse(), r => r.stations[2].computed = 0,
    r => r.stations[0].input = "FFFF", r => r.stations[0].computed = 65536, r => r.stations[0].at_zero = null]) {
    const value = data();
    patch(value);
    f.click("check");
    f.calls.at(-1).answer(value);
    await flush();
    assert.equal(f.get("result").hidden, true);
  }
  const value = data();
  value.stations[0].at_zero = 1;
  f.click("check");
  f.calls.at(-1).answer(value);
  await flush();
  assert.match(f.get("status").textContent, /Warnung.*EIN/);
  assert.equal(f.get("result").hidden, false);
  f.click("example");
  value.stations.forEach(row => row.input = "0".repeat(row.input.length));
  f.click("check");
  f.calls.at(-1).answer(value);
  await flush();
  assert.equal(f.get("result").hidden, true);
});

test("Mischprofil: Dateiaustausch ohne API-Aufruf, kein Überschreiben verspäteter Edits", async () => {
  const f = fixture();
  f.sample();
  f.click("save");
  assert.deepEqual(f.files, ["sentinel.shadow.json"]);
  assert.deepEqual(JSON.parse(await f.win.saved.text()), doc);
  const unload = new Event("beforeunload", { cancelable: true });
  f.win.dispatchEvent(unload);
  assert.equal(unload.defaultPrevented, true);
  let release;
  f.load({size: 123, arrayBuffer() { return new Promise(r => release = r); }});
  f.edit(f.get("program"), "mein Entwurf");
  release(Buffer.from(example));
  await flush();
  assert.equal(f.get("program").value, "mein Entwurf");
  f.win.yes = false;
  f.load(file(example));
  await flush();
  assert.equal(f.get("program").value, "mein Entwurf");
  f.win.yes = true;
  f.load(file(example));
  await flush();
  assert.equal(f.get("program").value, doc.program);
  assert.equal(f.rows()[2].input.value, "00000000");
  f.load(file("x".repeat(65537)));
  await flush();
  assert.match(f.get("status").textContent, /64 KiB/);
  assert.equal(f.get("check").disabled, false);
  assert.equal(f.calls.length, 0);
});

const pm = require("../../web/profile-map.js");
const v2File = fs.readFileSync(__dirname + "/../../examples/symbolik.json", "utf8");
const channelFile = fs.readFileSync(__dirname + "/../../examples/mischprofil.kanaele.json", "utf8");
const mapHash = text => createHash("sha256").update(text).digest("hex");
function previewReply(text = channelFile, source = v2File, program = "S6.Q15 := S7.I31;\n", at_zero = [0, 0, null]) {
  const target = JSON.stringify({format:doc.format, master:0, program, stations:doc.stations, version:1});
  const review = mapHash(["sentinel-profile-export-v1", mapHash(source), mapHash(text), mapHash(target)].join("\n"));
  return {target, review, at_zero, zero_sha256:mapHash("sentinel-profile-zero-v1\n" + review + "\n" + JSON.stringify(at_zero))};
}

test("FUP-Kanaldatei: separater Download oder ST-Prüfung ändert den Plan nicht", async () => {
  const text = fs.readFileSync(__dirname + "/../../examples/funktionsplan.json", "utf8");
  for (const action of ["save","check"]) {
    const f = fixture();
    f.win.SentinelFupSource = {read(raw) {
      assert.equal(raw,text);
      return {symbols:JSON.parse(raw).symbols,inputs:["Wahl","Links","Rechts"],connections:new Map()};
    }};
    f.win.crypto = {subtle:{digest: (_, data) => createHash("sha256").update(data).digest()}};
    pm.mount(f.get("map"), f.draft, f.win);
    f.sample();
    const field = id => f.document.getElementById("pm-" + id);
    let deliver;
    field("source-fup").files = [{size:text.length,arrayBuffer:()=>new Promise(r=>{deliver=r;})}];
    field("source-fup").dispatchEvent(new Event("change"));
    f.click(action);
    if (action==="check") {
      assert.equal(f.calls[0].url,"/api/profile-check");
      assert.ok(!f.calls[0].options.body.includes("Wahl"));
      f.calls[0].answer(data());
    }
    deliver(Buffer.from(text));
    await flush();
    assert.match(field("bound").textContent,/FUP V4/,action);
    assert.ok(field("check").hidden);
    assert.equal(f.calls.length,action==="check"?1:0);
  }
});

async function mappingFixture() {
  const f = fixture();
  const field = id => f.document.getElementById("pm-" + id);
  const pick = async (id, value) => {
    field(id).files = [typeof value === "string" ? file(value) : value];
    field(id).dispatchEvent(new Event("change"));
    await flush();
  };
  f.win.crypto = {subtle:{digest: (_, data) => createHash("sha256").update(data).digest()}};
  pm.mount(f.get("map"), f.draft, f.win);
  f.sample();
  await pick("source", v2File);
  assert.equal(field("edit").hidden, false, field("status").textContent);
  return {...f, field, pick};
}

const originalST = fs.readFileSync(__dirname + "/../../examples/zeitzaehler.json", "utf8");
const originalMap = fs.readFileSync(__dirname + "/../../examples/zeitzaehler.kanaele.json", "utf8");
function originalAnswer() {
  return {project_sha256:mapHash(originalST), mapping_sha256:mapHash(originalMap), master:0,
    stations:[[5,2,2],[6,2,2],[7,4,0]],
    inputs:[["S7.I31","S5.I0"],["S5.I0","S5.I1"],["S6.I15","S5.I2"]],
    outputs:[["S5.Q0","S6.Q15"],["S5.Q1","S5.Q3"]]};
}

async function pairFixture() {
  const f = await mappingFixture();
  await f.pick("source", originalST);
  await f.pick("file", originalMap);
  assert.equal(f.field("pair").hidden, false);
  assert.equal(f.field("links").children.length, 5, f.field("status").textContent);
  return f;
}

test("Originalpaar: TON und CTU nur nach Rückfrage, kein Ziel-ST oder Nullbild", async () => {
  const {field, win, dialogs, calls, draft, files} = await pairFixture();
  const old = draft.get();
  win.yes = false;
  field("pair-check").click();
  assert.match(dialogs.at(-1), /Vollständiges V2-ST-Original.*Simulatorserver/);
  assert.equal(calls.length, 0);
  win.yes = true;
  field("pair-check").click();
  assert.equal(field("pair-check").disabled, true);
  assert.equal(calls.length, 1);
  const {url, options, answer} = calls[0];
  assert.equal(url, "/api/profile-map-original");
  assert.equal(options.method, "POST");
  assert.equal(options.mode, "same-origin");
  assert.equal(options.redirect, "error");
  assert.deepEqual(JSON.parse(options.body), {source:originalST, mapping:originalMap});
  answer(originalAnswer());
  await flush();
  const result = field("pair-result");
  assert.equal(result.hidden, false, field("pair-status").textContent);
  assert.match(result.textContent, /S7.I31 → Start \(S5.I0\)/);
  assert.match(result.textContent, /ZeitFertig \(S5.Q0\) → S6.Q15/);
  assert.ok(result.textContent.includes(mapHash(originalMap)));
  assert.equal(field("review").hidden, true);
  assert.equal(field("zero").textContent, "");
  assert.equal(field("program").textContent, "");
  assert.equal(field("past").hidden, true);
  assert.deepEqual(draft.get(), old);
  assert.deepEqual(files, []);
  field("links").querySelector("button").click();
  assert.equal(result.textContent, "");
  assert.equal(result.hidden, true);
  field("pair-check").click();
  calls.at(-1).answer({error:"Zuordnung für Start fehlt."}, false);
  await flush();
  assert.match(field("pair-status").textContent, /Start fehlt/);
  assert.equal(field("pair-check").disabled, false);
});

test("Originalpaar: kein Versand nach Lösen beim Fokuswechsel", async () => {
  for (const prefix of ["pair-", ""]) {
    const {field, calls} = await pairFixture();
    field(prefix + "status").focus = () => field("links").querySelector("button").click();
    field(prefix + "check").click();
    assert.equal(field("links").children.length, 4);
    assert.equal(calls.length, 0, prefix || "Übersetzung");
    assert.equal(field("pair-result").hidden, true);
  }
});

test("Originalpaar: falsche Hashes, Reihenfolge, Richtung oder Zusatzfelder ablehnen", async () => {
  const {field, calls} = await pairFixture();
  for (const change of [{master:1}, {project_sha256:mapHash(v2File)}, {mapping_sha256:mapHash(originalMap+" ")},
      {stations:originalAnswer().stations.reverse()}, {inputs:originalAnswer().inputs.slice(1)},
      {outputs:[["S6.Q15","S5.Q0"],["S5.Q1","S5.Q3"]]}, {target:"ST"}, {inputs:null}]) {
    field("pair-check").click();
    calls.at(-1).answer({...originalAnswer(), ...change});
    await flush();
    assert.equal(field("pair-status").dataset.error, "true");
    assert.equal(field("pair-result").textContent, "");
    assert.equal(field("pair-check").disabled, false);
  }
});

test("Originalpaar: keine späte Freigabe nach Projekt-, Plan- oder Kanalwechsel", async () => {
  for (const change of [f => f.pick("source", v2File), f => f.edit(f.rows()[0].addr, "8"),
      f => f.field("links").querySelector("button").click(), f => f.pick("file", originalMap+" ")]) {
    const f = await pairFixture();
    f.field("pair-check").click();
    let finish;
    f.calls[0].answer(new Promise(resolve => { finish = resolve; }));
    await flush();
    await change(f);
    finish(originalAnswer());
    await flush();
    assert.equal(f.field("pair-result").hidden, true);
    assert.equal(f.field("pair-status").textContent, "");
  }
});

test("Originalpaar: späte Hashprüfung überschreibt weder neuen Fehler noch Übersetzung", async () => {
  const {field, win, calls, pick} = await pairFixture();
  const digest = win.crypto.subtle.digest;
  let finish;
  win.crypto.subtle.digest = (...args) => new Promise(resolve => { finish = () => resolve(digest(...args)); });
  field("pair-check").click();
  calls[0].answer(originalAnswer());
  await flush();
  win.crypto.subtle.digest = digest;
  await pick("source", v2File);
  await pick("file", channelFile);
  field("check").click();
  calls[1].answer(previewReply(channelFile));
  await flush();
  assert.equal(field("review").hidden, false, field("status").textContent);
  field("pair-check").click();
  calls[2].fail(Error("abgebrochen"));
  await flush();
  finish();
  await flush();
  assert.match(field("pair-status").textContent, /abgebrochen/);
  assert.equal(field("pair-result").hidden, true);
  assert.equal(field("review").hidden, false);
});

test("V2-Kanalplan bleibt nach abgelehntem und fehlerhaftem Profilimport verfügbar", async () => {
  const f = await mappingFixture();
  await f.pick("file", channelFile);
  for (const raw of ["{", example]) {
    f.win.yes = false;
    f.load(file(raw));
    await flush();
    assert.equal(f.field("edit").hidden, false);
    assert.equal(f.field("links").children.length, 2);
  }
});

test("V2-Kanalplan ist unabhängig von der Größe des separaten direkten ST", async () => {
  const f = await mappingFixture();
  f.edit(f.get("program"), "x".repeat(65537));
  assert.equal(f.field("edit").hidden, false);
  assert.throws(() => f.draft.get(), /64 KiB/);
});

test("V2-Kanalplan misst Quelldateibytes statt Größe nach Einrückung", async () => {
  const project = JSON.parse(v2File);
  project.program += " ".repeat(65536 - Buffer.byteLength(JSON.stringify(project)));
  const raw = Buffer.from(JSON.stringify(project));
  assert.equal(raw.length, 65536);
  assert.equal((await pm.source(raw, webcrypto.subtle)).digest, mapHash(raw));
  await assert.rejects(pm.source(Buffer.concat([raw,Buffer.from("\n")]), webcrypto.subtle), /64 KiB/);
});

test("V2-Kanalplan weist nachträglich verändertes Nullbild zurück", async () => {
  const src = await pm.source(Buffer.from(v2File), webcrypto.subtle);
  const reply = previewReply();
  const check = () => pm.verify(reply, src, channelFile, doc, webcrypto.subtle);
  await check();
  reply.at_zero[1] = 32768;
  await assert.rejects(check(), /Prüfantwort/);
});

test("V2-Kanalplan: explizite Bitwahl, Download, geprüfter Zieltext ohne Projektübernahme", async () => {
  const {field, calls, files, edit, draft, win} = await mappingFixture();
  const old = draft.get();
  assert.equal(field("links").children.length, 0);
  assert.equal(field("bits").children.length, 0);
  edit(field("symbol"), "Start");
  assert.equal(field("station").value, "");
  edit(field("station"), "7");
  assert.equal(field("bits").children.length, 32);
  const oldBit = field("bits").children[31];
  oldBit.click();
  edit(field("symbol"), "Lampe");
  assert.deepEqual(field("station").children.map(node => node.value), ["","5","6"]);
  edit(field("station"), "6");
  assert.equal(field("bits").children.length, 16);
  oldBit.click();
  field("bits").children[15].click();
  assert.equal(field("symbol").disabled, true);
  assert.deepEqual(calls, []);
  field("save").click();
  const text = await win.saved.text();
  assert.deepEqual(JSON.parse(text), JSON.parse(channelFile));
  assert.deepEqual(files, ["mischprofil.kanaele.json"]);
  win.yes = false;
  field("check").click();
  assert.deepEqual(calls, []);
  win.yes = true;
  field("check").click();
  assert.equal(calls.length, 1);
  const {url, options, answer} = calls[0];
  assert.equal(url, "/api/profile-map-preview");
  assert.equal(options.method, "POST");
  assert.equal(options.mode, "same-origin");
  assert.equal(options.redirect, "error");
  assert.deepEqual(JSON.parse(options.body), {source:v2File, mapping:text});
  answer(previewReply(text));
  await flush();
  assert.equal(field("review").hidden, false, field("status").textContent);
  assert.equal(field("program").textContent, "S6.Q15 := S7.I31;\n");
  assert.match(field("zero").textContent,/S5: 0 · S6: 0 · S7: keine Ausgänge/);
  assert.deepEqual(draft.get(), old);
  field("links").querySelector("button").click();
  assert.equal(field("review").hidden, true);
  assert.equal(field("hashes").textContent, "");
  assert.equal(field("links").children.length, 1);
});

test("V2-Kanalplan behält Originalbytes und lehnt veraltete oder ungültige Zuordnungen ab", async () => {
  const f = await mappingFixture();
  const {field, pick, win} = f;
  await pick("file", channelFile);
  assert.equal(field("links").children.length, 2);
  const doc = JSON.parse(channelFile);
  const [i, q] = doc.links;
  for (const raw of ["{", channelFile.replace('"master"', '"master":0,"master"'),
    channelFile.replace("31}", "31.0}"), channelFile.padEnd(65537),
    ...[{master:1}, {stations:[...doc.stations].reverse()}, {project_sha256:mapHash(v2File + "\n")},
      {links:[q,q]}, {links:[{...q,address:7}]}, {links:[{...i,port:"Q"}]}, {links:[{...i,address:5}]},
      {links:[{...i,bit:32}]}, {links:[{...q,bit:16}]}, {links:[{...q,symbol:"lampe"}]},
      {links:[{...i,extra:0}]}].map(change=>JSON.stringify({...doc,...change}))]) {
    await pick("file", raw);
    assert.equal(field("status").dataset.error, "true", raw.slice(-75));
    assert.equal(field("links").children.length, 2);
  }
  win.yes = false;
  await pick("source", v2File);
  field("save").click();
  assert.equal(await win.saved.text(), channelFile);
  win.yes = true;
  await pick("source", v2File.replaceAll("\n","\r\n"));
  await pick("file", channelFile);
  assert.match(field("status").textContent, /exakten Projektdatei/);
  assert.equal(field("links").children.length, 0);
  assert.deepEqual(f.calls, []);
});

test("V2-Kanalplan: verspätete Datei, Prüfantwort und SHA nach Planwechsel oder Lösen verwerfen", async () => {
  const {field,pick,edit,get,calls,win} = await mappingFixture();
  let deliver;
  await pick("file", {size:1, arrayBuffer:()=>new Promise(resolve=>{deliver=resolve;})});
  edit(get("master"), "8");
  assert.equal(field("edit").hidden,true);
  edit(get("master"), "0");
  deliver(Buffer.from(channelFile));
  await flush();
  assert.equal(field("links").children.length,0);
  await pick("file",channelFile);
  field("check").click();
  edit(get("master"), "8");
  edit(get("master"), "0");
  calls[0].answer(previewReply());
  await flush();
  assert.equal(field("review").hidden,true);
  field("check").click();
  win.crypto.subtle.digest = (_,raw)=>new Promise(resolve=>{
    if (Buffer.from(raw).toString() === channelFile) deliver=()=>resolve(createHash("sha256").update(raw).digest());
    else resolve(createHash("sha256").update(raw).digest());
  });
  calls[1].answer(previewReply());
  await flush();
  field("links").querySelector("button").click();
  deliver();
  await flush();
  assert.equal(field("review").hidden,true);
  assert.equal(field("program").textContent,"");
  assert.equal(field("check").disabled,false);
  field("check").click();
  calls[2].answer({error:"Zuordnung für Start (S5.I0) fehlt."},false);
  await flush();
  assert.match(field("status").textContent,/Start/);
  assert.equal(field("review").hidden,true);
});

test("V2-Kanalplan: Nullwarnung, Beleg und Rückgabefelder werden geprüft", async () => {
  const {field,pick,calls} = await mappingFixture();
  const source = v2File.replace(":= Start",":= NOT Start");
  const text = channelFile.replace(mapHash(v2File),mapHash(source));
  await pick("source", source);
  await pick("file", text);
  const good = previewReply(text, source, "S6.Q15 := NOT S7.I31;\n", [0,32768,null]);
  const send = async reply => {
    field("check").click();
    calls.at(-1).answer(reply);
    await flush();
  };
  await send(good);
  assert.equal(field("review").hidden, false, field("status").textContent);
  assert.match(field("zero").textContent, /Warnung.*32768/);
  for (const change of [{review:""}, {target:good.target.replace('"master":0','"master":1')},
    {target:good.target.replace("I31","I30")}, {at_zero:[0,0,null]}, {at_zero:[0,65536,null]},
    {at_zero:[0,32768,0]}, {at_zero:[0]}, {at_zero:[true,32768,null]}, {unknown:null}]) {
    await send({...good,...change});
    assert.equal(field("review").hidden,true);
    assert.equal(field("status").dataset.error,"true");
  }
});

test("V2-Kanalplan: Alias, Doppelbelegung, fehlendes WebCrypto und unzulässige Quelle", async () => {
  const project = JSON.parse(v2File), input = project.symbols[0];
  const src = data => pm.source(Buffer.from(JSON.stringify(data)),webcrypto.subtle);
  await assert.rejects(pm.source(Buffer.from(v2File)), /SHA-256/);
  for (const patch of [{version:1}, {symbols:[input,{...input,name:"Alias"}]}, {symbols:[]},
    {version:3}, {unknown:"x"}, {addresses:[2]}]) await assert.rejects(src({...project,...patch}));
  project.symbols.push({...input, name:"Andere", bit:1});
  const source = await src(project);
  const data = JSON.parse(channelFile);
  data.project_sha256 = source.digest;
  data.links.push({...data.links[0],symbol:"Andere"});
  assert.throws(()=>pm.mapping(Buffer.from(JSON.stringify(data)),source,doc), /doppelt/);
});

async function signalFixture() {
  const f = await mappingFixture();
  const field = f.field;
  assert.equal(field("run-probe").disabled,true);
  await f.pick("file",channelFile);
  field("check").click();
  f.calls[0].answer(previewReply());
  await flush();
  const input = field("inputs").querySelector("button");
  const button = field("run-probe"), values = field("values");
  assert.equal(input.getAttribute("aria-pressed"),"false");
  assert.equal(button.disabled,false);
  return {...f,input,button,values};
}

test("V2-Einzelrevision: nur geprüfte Originaltexte, getrennte Bestätigung und beide Prüfsummen", async () => {
  const {field, calls, files, dialogs, win, draft, input} = await signalFixture();
  const old = draft.get();
  const save = field("download"), status = field("revision-status");
  assert.ok(save.disabled);
  input.click();
  field("prepare").click();
  assert.ok(save.disabled);
  await flush();
  assert.equal(save.disabled, false);
  assert.deepEqual(files, []);
  win.yes = false;
  save.click();
  assert.deepEqual(files, []);
  assert.match(status.textContent, /abgebrochen/);
  win.yes = true;
  save.click();
  assert.deepEqual(files, ["0001.sentinel-rev"]);
  const file = await win.saved.text();
  const {checksum, ...record} = JSON.parse(file);
  const source = {"mischprofil.kanaele.json": channelFile, "mischprofil.shadow.json": previewReply().target,
    "projekt.json": v2File};
  assert.deepEqual(record, {created_utc: record.created_utc, format: "sentinel-dp-package-revision",
    label: "Engineering V2", number: 1, sha256: mapHash(JSON.stringify(source)), source, version: 1});
  assert.equal(new Date(record.created_utc).toISOString(), record.created_utc);
  // Referenz: project_versions.py --mischpaket check mit den unveränderten Beispieldateien.
  assert.equal(record.sha256, "9af4c44db330460433cd27e95c211b3f703104bc87ce214d739a1b2e165f998f");
  assert.equal(checksum, mapHash(JSON.stringify(record)));
  for (const message of [dialogs.at(-1), status.textContent]) {
    assert.ok(message.includes(record.sha256));
    assert.ok(message.includes(mapHash(file)));
  }
  assert.match(dialogs.at(-1), /Master 0.*S7/);
  assert.match(dialogs.at(-1), /Alle Eingänge 0/);
  assert.equal(input.getAttribute("aria-pressed"), "true");
  assert.deepEqual(draft.get(), old);
  assert.equal(calls.length, 1);
  field("links").querySelector("button").click();
  assert.ok(save.disabled && field("prepare").disabled);
  assert.equal(status.textContent, "");
  save.click();
  assert.equal(files.length, 1);
});

test("V2-Einzelrevision: Prüffehler, fehlendes WebCrypto und fehlgeschlagener Download", async () => {
  const {field, calls, win, files, pick} = await mappingFixture();
  await pick("file", channelFile);
  const prepare = field("prepare"), save = field("download"), status = field("revision-status");
  assert.ok(prepare.disabled && save.disabled);
  field("check").click();
  calls[0].answer({...previewReply(), target: previewReply().target + " "});
  await flush();
  assert.ok(prepare.disabled && save.disabled);
  field("check").click();
  calls[1].answer(previewReply());
  await flush();
  const crypto = win.crypto;
  win.crypto = null;
  prepare.click();
  await flush();
  assert.match(status.textContent, /SHA-256 fehlt/);
  assert.ok(save.disabled);
  win.crypto = crypto;
  prepare.click();
  await flush();
  win.URL.createObjectURL = () => { throw Error("offline"); };
  save.click();
  assert.match(status.textContent, /nicht bestätigt/);
  assert.deepEqual(files, []);
  assert.equal(calls.length, 2);
});

test("V2-Einzelrevision: Planwechsel während SHA oder Bestätigung blockiert alte Downloads", async () => {
  for (const stage of ["digest", "confirm", "blob"]) {
    const {field, files, win, get, edit, calls} = await signalFixture();
    const reset = () => { edit(get("master"), "8"); edit(get("master"), "0"); };
    let finish;
    if (stage === "digest") {
      const digest = win.crypto.subtle.digest;
      win.crypto.subtle.digest = (...args) => new Promise(resolve => {
        win.crypto.subtle.digest = digest;
        finish = () => resolve(digest(...args));
      });
    }
    field("prepare").click();
    if (stage === "digest") { reset(); finish(); }
    else {
      await flush();
      if (stage === "confirm") win.confirm = () => { reset(); return true; };
      else win.URL.createObjectURL = () => { reset(); return "blob:test"; };
      field("download").click();
    }
    await flush();
    assert.ok(field("download").disabled && field("review").hidden, stage);
    assert.equal(field("revision-status").textContent, "");
    assert.deepEqual(files, []);
    assert.equal(calls.length, 1);
  }
});

test("V2-Einzelrevision: Unicode, CRLF, 64 KiB und Nullwarnung bleiben erhalten", async () => {
  const {field, pick, win, dialogs, calls, files} = await mappingFixture();
  const raw = v2File.replace("Lampe := Start;", "(* Öl 🚦 *) Lampe := NOT Start;").replaceAll("\n", "\r\n");
  const source = raw + " ".repeat(65536 - Buffer.byteLength(raw));
  const channels = channelFile.replace(mapHash(v2File), mapHash(source));
  const mapping = channels + " ".repeat(65536 - Buffer.byteLength(channels));
  await pick("source", source);
  await pick("file", mapping);
  field("check").click();
  const reply = previewReply(mapping, source, "S6.Q15 := NOT S7.I31;\n", [0,32768,null]);
  calls[0].answer(reply);
  await flush();
  field("prepare").click();
  await flush();
  field("download").click();
  assert.deepEqual(files, ["0001.sentinel-rev"]);
  assert.match(dialogs.at(-1), /Warnung: Ausgänge EIN!.*S6: 32768/);
  const record = JSON.parse(await win.saved.text());
  assert.equal(record.source["projekt.json"], source);
  assert.equal(record.source["mischprofil.kanaele.json"], mapping);
  assert.equal(record.source["mischprofil.shadow.json"], reply.target);
  await pick("source", source + " ");
  assert.ok(field("prepare").disabled && field("download").disabled);
  assert.equal(field("revision-status").textContent, "");
  assert.equal(calls.length, 1);
});

function packageLine({id="a".repeat(32), project=v2File, mapping=channelFile, target=previewReply().target}={}) {
  const fields = ["SENTINEL-MISCHPAKET", "1", id, ...[project,mapping,target].map(mapHash)].join(" ");
  return fields + " " + mapHash(fields);
}

test("V2-Paket: drei Dateihashes, gemeinsame Prüfsumme inklusive ID und exaktes Format", async () => {
  const src = await pm.source(Buffer.from(v2File), webcrypto.subtle);
  const proof = await pm.verify(previewReply(), src, channelFile, doc, webcrypto.subtle);
  const line = packageLine(), check = text => pm.comparePackage(text, proof, webcrypto.subtle);
  const expected = {installation:"a".repeat(32),sameProject:true,sameMap:true,sameTarget:true};
  for (const suffix of ["", "\n", "\r\n"]) assert.deepEqual(await check(line+suffix), expected);
  await assert.rejects(pm.comparePackage(line, proof, null), /Browserkontext/);
  await assert.rejects(profile.compareStand(line, doc, webcrypto.subtle), /Vergleichszeile/);
  for (const bad of [false,null,{},line+" ",line+"\n\n",line+"\r",line.repeat(2)," "+line,
    line.replace(" 1 "," 2 "),line.replace("PAKET","STAND"),line.replace(" a"," A"),line.replace(" a"," b"),
    line.replace(" 1 ","  1 "),line.slice(0,-1),line.slice(0,-1)+(line.endsWith("0")?"1":"0"),
    line.replace(mapHash(channelFile),mapHash(v2File)),packageLine({id:"a".repeat(31)})])
    await assert.rejects(check(bad), /Paketzeile|MISCHPAKET/);
  await assert.rejects(check(packageLine({project:v2File+" "})),/Projektbindung/);
  assert.deepEqual(await check(packageLine({mapping:channelFile+"\n"})), {...expected,sameMap:false});
  const project = v2File.replaceAll("\n","\r\n");
  const mapping = channelFile.replace(mapHash(v2File),mapHash(project));
  assert.deepEqual(await check(packageLine({project,mapping})), {...expected,sameProject:false,sameMap:false});
  assert.deepEqual(await check(packageLine({target:previewReply().target+" "})), {...expected,sameTarget:false});
});

test("V2-Paket: nur nach Vorschau, lokale Einzelangaben und keine Änderung am Signalbild", async () => {
  const {field,edit,get,rows,calls,dialogs,input,button,values,draft} = await signalFixture();
  const line = field("package-line"), compare = field("package-check"), result = field("package-status");
  const before = draft.get(), n = dialogs.length;
  assert.ok(compare.disabled);
  input.click();
  edit(line,packageLine());
  assert.equal(compare.disabled,false);
  compare.click();
  await flush();
  assert.match(result.textContent,/Alle drei Dateihashes stimmen überein/);
  assert.match(result.textContent,/RAM-ID der Kopie: a{32}/);
  assert.equal(result.dataset.error,"false");
  assert.deepEqual(draft.get(),before);
  assert.equal(input.getAttribute("aria-pressed"),"true");
  assert.equal(values.hidden,true);
  assert.equal(button.disabled,false);
  edit(rows()[0].input,"ffff");
  edit(get("program"),"S6.Q15 := FALSE;");
  assert.match(result.textContent,/Alle drei/);
  edit(line,packageLine({mapping:channelFile+" "}));
  assert.equal(result.textContent,"");
  compare.click();
  await flush();
  assert.equal(result.dataset.error,"true");
  assert.match(result.textContent,/Paket weicht ab.\nV2-Projekt: gleich\nKanaldatei: abweichend\nZielprofil: gleich/);
  edit(line,"SENTINEL-MISCHSTAND 1");
  compare.click();
  await flush();
  assert.equal(result.dataset.error,"true");
  assert.doesNotMatch(result.textContent,/RAM-ID|: gleich/);
  assert.equal(calls.length,1);
  assert.equal(dialogs.length,n);
  field("links").querySelector("button").click();
  assert.equal(result.textContent,"");
  assert.equal(line.value,"");
  assert.ok(compare.disabled);
  assert.ok(field("review").hidden);
});

test("V2-Paket: verspätete Prüfung nach Zeilen-, Master- und Dateiwechsel verfällt", async () => {
  const {field,edit,get,win,calls} = await signalFixture();
  const line = field("package-line"), compare = field("package-check"), result = field("package-status");
  const digest = win.crypto.subtle.digest;
  const wait = () => {
    let finish;
    win.crypto.subtle.digest = (...args) => new Promise(resolve=>{finish=()=>resolve(digest(...args));});
    edit(line,packageLine());
    compare.click();
    assert.ok(compare.disabled);
    win.crypto.subtle.digest = digest;
    return finish;
  };
  const old = wait();
  edit(line,packageLine({mapping:channelFile+" "}));
  compare.click();
  await flush();
  old();
  await flush();
  assert.match(result.textContent,/Paket weicht ab/);
  const stale = wait();
  edit(get("master"),"8");
  edit(get("master"),"0");
  stale();
  await flush();
  assert.equal(result.textContent,"");
  assert.equal(line.value,"");
  assert.ok(compare.disabled);
  field("check").click();
  calls.at(-1).answer(previewReply());
  await flush();
  const late = wait();
  field("load").click();
  late();
  await flush();
  assert.equal(result.textContent,"");
  assert.equal(line.value,"");
  assert.ok(compare.disabled);
  assert.equal(calls.length,2);
});

test("V2-Paket: während Dateilesen kein unbemerkter Versand der vorherigen Zuordnung", async () => {
  const {field,pick,edit,rows,calls,files} = await signalFixture();
  let deliver;
  const changed = channelFile+" ";
  await pick("file",{size:changed.length,arrayBuffer:()=>new Promise(resolve=>{deliver=resolve;})});
  edit(rows()[0].input,"ffff");
  assert.ok(field("review").hidden);
  assert.ok(field("package-check").disabled);
  assert.ok(field("check").disabled);
  field("check").click();
  field("save").click();
  assert.equal(calls.length,1);
  assert.equal(files.length,0);
  deliver(Buffer.from(changed));
  await flush();
  assert.equal(field("check").disabled,false);
  field("check").click();
  assert.equal(JSON.parse(calls.at(-1).options.body).mapping,changed);
  calls.at(-1).answer(previewReply(changed));
  await flush();
  edit(field("package-line"),packageLine());
  field("package-check").click();
  await flush();
  assert.match(field("package-status").textContent,/Kanaldatei: abweichend/);
  await pick("source","{");
  assert.equal(field("package-status").textContent,"");
  assert.equal(field("check").disabled,false);
  assert.equal(field("edit").hidden,false);
  assert.equal(field("status").dataset.error,"true");
});

function signalReply(active, rows, review = previewReply().review) {
  const stations = rows || [[5,"0000",0],[6,"0000",active.length ? 32768 : 0],
    [7,active.length ? "00000080" : "00000000",null]];
  return {stations,sample_sha256:mapHash("sentinel-profile-probe-v1\n" + JSON.stringify([review,active,stations]))};
}

test("Symbolprobe: AUS → EIN → AUS mit Bestätigung und ohne Eingriff in Entwurf und Prüfbytes", async () => {
  const {input,button,values,win,field,calls,draft,rows} = await signalFixture();
  const old = draft.get();
  win.yes = false;
  button.click();
  assert.equal(calls.length,1);
  assert.equal(values.hidden,true);
  win.yes = true;
  for (const [step,on] of [false,true,false].entries()) {
    if (step) input.click();
    assert.equal(calls.length,step+1);
    assert.equal(values.hidden,true);
    assert.equal(values.textContent,"");
    assert.equal(input.getAttribute("aria-pressed"),String(on));
    const active = on ? ["Start"] : [];
    button.click();
    assert.equal(button.disabled,true);
    const {url,options,answer} = calls.at(-1);
    assert.equal(url,"/api/profile-map-probe");
    assert.deepEqual([options.method,options.mode,options.redirect,options.cache],["POST","same-origin","error","no-store"]);
    assert.deepEqual(JSON.parse(options.body),{source:v2File,mapping:channelFile,review:previewReply().review,active});
    answer(signalReply(active));
    await flush();
    assert.equal(button.disabled,false);
    assert.equal(values.hidden,false,field("probe-status").textContent);
    assert.match(values.textContent,on ? /Lampe · S6.Q15 = EIN/ : /Lampe · S6.Q15 = AUS/);
    assert.match(values.textContent,on ? /QW 32768/ : /QW 0/);
    assert.deepEqual(draft.get(),old);
    assert.deepEqual(rows().map(r=>r.input.value),inputs);
  }
  assert.equal(calls.length,4);
});

test("Symbolprobe: Wechsel während Dialog, Antwort, JSON und SHA verwirft auch zurückgewechselte Bilder", async () => {
  const {input,button,values,win,calls,field,edit,get} = await signalFixture();
  const flip = () => { input.click(); input.click(); };
  win.confirm = () => { flip(); return true; };
  button.click();
  assert.equal(calls.length,1);
  win.confirm = () => true;
  button.click();
  const old = calls.at(-1);
  flip();
  button.click();
  calls.at(-1).answer(signalReply([]));
  await flush();
  old.fail(Error("alt"));
  await flush();
  assert.equal(values.hidden,false);
  assert.match(field("probe-status").textContent,/stimmen/);
  button.click();
  let resolve;
  calls.at(-1).answer(new Promise(done=>{resolve=done;}));
  await flush();
  flip();
  resolve(signalReply([]));
  await flush();
  assert.equal(values.hidden,true);
  const digest = win.crypto.subtle.digest;
  let finish;
  win.crypto.subtle.digest = (...args) => new Promise(done=>{finish=()=>done(digest(...args));});
  button.click();
  calls.at(-1).answer(signalReply([]));
  await flush();
  edit(get("master"),"8");
  finish();
  await flush();
  assert.equal(values.textContent,"");
  assert.equal(field("review").hidden,true);
  assert.equal(button.disabled,true);
  assert.equal(field("inputs").children.length,0);
  assert.equal(field("probe-status").textContent,"");
});

test("Symbolprobe: keine Anzeige bei falschen Bytes, Reihenfolge, Prüfstand, Richtung oder Nullbild", async () => {
  const {input,button,values,calls,field} = await signalFixture();
  const wrong = rows=>signalReply([],rows);
  const a=[5,"0000",0], b=[6,"0000",0], c=[7,"00000000",null];
  for (const answer of [wrong([b,a,c]),wrong([a,b]),wrong([a,b,[7,"00000001",null]]),
    wrong([a,b,[7,"00000000",0]]),wrong([a,[6,"0000",32768],c]),wrong([a,[6,"0000",false],c]),
    wrong([a,[6,"0000",65536],c]),signalReply([],null,"alt"),{...wrong([a,b,c]),extra:1}]) {
    button.click();
    calls.at(-1).answer(answer);
    await flush();
    assert.equal(values.hidden,true);
    assert.equal(field("probe-status").dataset.error,"true");
  }
  input.click();
  button.click();
  calls.at(-1).answer(signalReply(["Start"],[a,[6,"0000",1],[7,"00000080",null]]));
  await flush();
  assert.equal(values.hidden,true);
  button.click();
  calls.at(-1).answer({error:"Signalprobe nicht bestätigt."},false);
  await flush();
  assert.match(field("probe-status").textContent,/nicht bestätigt/);
  assert.equal(values.hidden,true);
  assert.equal(button.disabled,false);
});

test("Symbolprobe: offene Probe nach Lösen der Bindung nicht wieder verwendbar", async () => {
  const {input,button,field,calls,values} = await signalFixture();
  input.click();
  button.click();
  field("links").querySelector("button").click();
  calls.at(-1).answer(signalReply(["Start"]));
  await flush();
  assert.equal(button.disabled,true);
  assert.equal(values.hidden,true);
  assert.equal(field("review").hidden,true);
  input.click();
  button.click();
  assert.equal(calls.length,2);
});

test("Symbolprobe: zwei Eingänge, unabhängige Ausgänge und konstantes Programm", async () => {
  const {field, pick, calls} = await mappingFixture();
  const project = JSON.parse(v2File), map = JSON.parse(channelFile);
  project.symbols.push({name:"Sperre",address:5,port:"I",bit:1},{name:"Ruhe",address:5,port:"Q",bit:1});
  map.links.push({symbol:"Sperre",address:7,port:"I",bit:0},{symbol:"Ruhe",address:5,port:"Q",bit:3});
  const load = async (target, zero) => {
    const source = JSON.stringify(project);
    map.project_sha256 = mapHash(source);
    const mapping = JSON.stringify(map);
    await pick("source", source);
    await pick("file", mapping);
    const reply = previewReply(mapping,source,target,zero);
    field("check").click();
    calls.at(-1).answer(reply);
    await flush();
    assert.equal(field("review").hidden, false, field("status").textContent);
    return reply.review;
  };
  project.program = "Lampe := Start AND NOT Sperre; Ruhe := Sperre;";
  const review = await load("S6.Q15 := S7.I31 AND NOT S7.I0;\nS5.Q3 := S7.I0;\n",[0,0,null]);
  const [start,block] = field("inputs").children;
  block.click();
  start.click();
  field("run-probe").click();
  const active = ["Start","Sperre"];
  assert.deepEqual(JSON.parse(calls.at(-1).options.body).active,active);
  calls.at(-1).answer(signalReply(active,[[5,"0000",8],[6,"0000",0],[7,"01000080",null]],review));
  await flush();
  assert.match(field("values").textContent,/Lampe · S6.Q15 = AUS.*Ruhe · S5.Q3 = EIN/);
  project.program = "Ruhe := TRUE;";
  map.links = map.links.slice(-1);
  const constant = await load("S5.Q3 := TRUE;\n",[8,0,null]);
  assert.equal(field("inputs").children.length,0);
  assert.match(field("inputs").textContent,/konstantes/);
  field("run-probe").click();
  assert.deepEqual(JSON.parse(calls.at(-1).options.body).active,[]);
  calls.at(-1).answer(signalReply([],[[5,"0000",8],[6,"0000",0],[7,"00000000",null]],constant));
  await flush();
  assert.match(field("values").textContent,/Ruhe · S5.Q3 = EIN/);
});
