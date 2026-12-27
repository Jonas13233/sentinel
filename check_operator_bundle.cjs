// Nur für project_versions.py: Daten aus stdin, feste lokale Browsermodelle.
// Keine Quelldaten, Pfade oder Parserdiagnosen an die Konsole weitergeben.
"use strict";
const { readFileSync } = require("node:fs");
const hmi = require("./web/hmi-model.js");
const recipes = require("./web/recipe-model.js");

function check() {
  if (Number(process.versions.node.split(".")[0]) < 22) return 1;
  const { project, picture, book } = JSON.parse(readFileSync(0, "utf8"));
  for (const [model, source, invalid, mismatch] of [
    [hmi, picture, 10, 11],
    [recipes, book, 12, 13],
  ]) {
    let document;
    try {
      document = model.decode(new TextEncoder().encode(source));
    } catch {
      return invalid;
    }
    if (!model.sameProject(project, document.project)) return mismatch;
  }
  process.stdout.write("OK");
  return 0;
}

try {
  process.exitCode = check();
} catch {
  process.exitCode = 1;
}
