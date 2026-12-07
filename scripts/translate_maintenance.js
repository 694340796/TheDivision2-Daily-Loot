#!/usr/bin/env node
"use strict";
const Translation = require("translation.js");
const text = require("fs").readFileSync(0, "utf8").trim();
if (!text) process.exit(2);
const translator = new Translation();
const apis = ["GoogleCN", "Bing", "Google"];
(async () => {
  for (const api of apis) {
    try {
      translator.create(api);
      const result = await translator.translate({ api, text, from: "en", to: "zh-CN" });
      const translated = Array.isArray(result.result) ? result.result.join("\n").trim() : "";
      if (translated && translated.toLowerCase() !== text.toLowerCase()) {
        process.stdout.write(translated);
        return;
      }
    } catch (_) {}
  }
  process.exit(1);
})();
