const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

test("report presentation in Chromium", { timeout: 30000 }, async t => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), "copel-report-test-"));
  const chrome = spawn(process.argv[2], [
    "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--disable-background-networking", "--disable-component-update", "--disable-sync",
    "--disable-extensions", "--remote-debugging-pipe",
    `--user-data-dir=${path.join(directory, "profile")}`,
  ], { stdio: ["ignore", "ignore", "pipe", "pipe", "pipe"] });
  const closed = once(chrome, "close");
  let stderr = "";
  chrome.stderr.on("data", data => { stderr += data; });
  let sequence = 0, buffer = "";
  const pending = new Map(), events = new Map();
  chrome.stdio[4].on("data", data => {
    buffer += data.toString();
    let end;
    while ((end = buffer.indexOf("\0")) >= 0) {
      const message = JSON.parse(buffer.slice(0, end));
      buffer = buffer.slice(end + 1);
      if (message.id) {
        const request = pending.get(message.id);
        pending.delete(message.id);
        if (message.error) request.reject(new Error(JSON.stringify(message.error)));
        else request.resolve(message.result);
      } else {
        for (const handler of events.get(message.method) || []) handler(message);
      }
    }
  });
  chrome.on("close", () => {
    for (const request of pending.values()) request.reject(new Error("Chrome closed: " + stderr));
    pending.clear();
  });
  const call = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++sequence;
    pending.set(id, { resolve, reject });
    chrome.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + "\0");
  });
  t.after(async () => {
    if (chrome.exitCode === null) await call("Browser.close");
    await closed;
    await fs.rm(directory, { recursive: true });
  });
  const { targetId } = await call("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await call("Target.attachToTarget", { targetId, flatten: true });
  const cdp = (method, params) => call(method, params, sessionId);
  const evaluate = async expression => {
    const result = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
    assert.equal(result.exceptionDetails, undefined, JSON.stringify(result.exceptionDetails));
    return result.result.value;
  };
  await cdp("Page.enable");
  await cdp("Runtime.enable");
  await cdp("Emulation.setFocusEmulationEnabled", { enabled: true });
  const errors = [];
  events.set("Runtime.exceptionThrown", [message => errors.push(message.params.exceptionDetails)]);
  // Record chart configuration without a CDN dependency; Chromium exercises the
  // real DOM, CSS, keyboard controls and tables, not Chart.js drawing.
  await cdp("Page.addScriptToEvaluateOnNewDocument", { source: `
    class Chart {
      static defaults = { font: {}, plugins: { legend: { labels: {} } }, set() {} };
      constructor(canvas, config) {
        this.canvas = canvas; this.config = config;
        canvas.style.width = "100%"; canvas.style.height = "100%";
      }
      destroy() {}
    }
  ` });
  const template = await fs.readFile(path.join(__dirname, "../src/copel/report.html"), "utf8");
  const payload = await fs.readFile(process.argv[3], "utf8");
  const scripts = await Promise.all(["pdf.js", "report_pdf.js"].map(name =>
    fs.readFile(path.join(__dirname, "../src/copel", name), "utf8")));
  const html = template.replace("__PAYLOAD__", payload)
    .replace("__PDF_SCRIPT__", scripts.join("\n"))
    .replace(/<script src="[^"]*"><\/script>/g, "").replace(/<link[^>]*>/g, "");
  const file = path.join(directory, "report.html");
  await fs.writeFile(file, html);
  const loaded = new Promise(resolve => events.set("Page.loadEventFired", [resolve]));
  await cdp("Page.navigate", { url: "file://" + file });
  await loaded;
  assert.deepEqual(errors, []);

  await t.test("every chart has its own row at every viewport width", async () => {
    for (const width of [1440, 1040, 1039, 390]) {
      await cdp("Emulation.setDeviceMetricsOverride", {
        width, height: 1100, deviceScaleFactor: 1, mobile: width < 500,
      });
      const boxes = await evaluate(`(() => {
        const box = id => {
          const r = document.getElementById(id).getBoundingClientRect();
          return { x: r.x, y: r.y, bottom: r.bottom };
        };
        return { charts: [...document.querySelectorAll(".chart")].filter(e => e.getClientRects().length)
            .map(e => { const r = e.getBoundingClientRect(); return {id:e.querySelector("canvas").id,y:r.y,bottom:r.bottom}; }),
          overflow: document.documentElement.scrollWidth > innerWidth,
          freshness: box("freshness"), summary: box("sec-cards"), goal: box("sec-meta"), cycle: box("sec-ciclo") };
      })()`);
      assert.equal(boxes.overflow, false, JSON.stringify({ width, boxes }));
      for (let i = 1; i < boxes.charts.length; i++) {
        assert.ok(boxes.charts[i].y >= boxes.charts[i - 1].bottom, JSON.stringify({ width, boxes }));
      }
      assert.ok(boxes.freshness.y < boxes.summary.y);
      assert.ok(boxes.goal.y < boxes.cycle.y);
    }
  });

  await t.test("charts have accessible names and keyboard-operated data tables", async () => {
    assert.equal(await evaluate(`charts.every(c =>
      c.canvas.getAttribute("role") === "img" && c.canvas.getAttribute("aria-label") &&
      document.getElementById(c.canvas.getAttribute("aria-details")))`), true);
    await evaluate(`globalThis.tableOpened = new Promise(resolve =>
      document.getElementById("daily-dados").addEventListener("toggle", () => resolve(true), {once:true}));
      document.querySelector("#daily-dados > summary").focus(); true`);
    await cdp("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", text: "\r", windowsVirtualKeyCode: 13 });
    await cdp("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 });
    assert.equal(await evaluate('document.getElementById("daily-dados").open'), true,
      await evaluate('JSON.stringify({focused:document.activeElement.outerHTML,hasFocus:document.hasFocus()})'));
    await evaluate("tableOpened");
    const rows = await evaluate(`[...document.querySelectorAll("#daily-dados tbody tr")]
      .map(row => [...row.children].map(cell => cell.textContent))`);
    assert.deepEqual(rows.find(row => row[0] === "02/10/2026"), ["02/10/2026", "Não informado"]);
    assert.deepEqual(rows.find(row => row[0] === "03/10/2026"), ["03/10/2026", "0,00"]);
    assert.equal(await evaluate('Chart.defaults.locale'), "pt-BR");
    const price = await evaluate(`(async () => {
      const details = document.getElementById("preco-dados");
      const opened = new Promise(resolve => details.addEventListener("toggle", resolve, {once:true}));
      details.open = true; await opened;
      return [...details.querySelectorAll("tbody td")].map(cell => cell.textContent);
    })()`);
    assert.deepEqual(price, ["1,0000", "1,2506"]);
  });

  await t.test("essential chart marks meet non-text contrast", async () => {
    const colors = await evaluate("[C.muted, C.faint, C.accent]");
    for (const color of colors) {
      const rgb = color.slice(1).match(/../g).map(hex => parseInt(hex, 16) / 255)
        .map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
      const luminance = rgb[0] * .2126 + rgb[1] * .7152 + rgb[2] * .0722;
      assert.ok(1.05 / (luminance + .05) >= 3, color + " has insufficient contrast on white");
    }
  });

  await t.test("dark mode restyles the page and charts but keeps PDF charts light", async () => {
    const lightPalette = ["#0f172a", "#475569", "#64748b", "#0e7490"];
    const luminance = color => {
      const rgb = color.slice(1).match(/../g).map(hex => parseInt(hex, 16) / 255)
        .map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
      return rgb[0] * .2126 + rgb[1] * .7152 + rgb[2] * .0722;
    };
    const contrast = (a, b) => {
      const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x);
      return (high + .05) / (low + .05);
    };
    const setScheme = async value => {
      await evaluate(`globalThis.themed = new Promise(resolve =>
        matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => resolve(true), {once:true})); true`);
      await cdp("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value }] });
      await evaluate("themed");
    };
    const snapshot = () => evaluate(`({
      background: getComputedStyle(document.body).backgroundColor,
      surface: getComputedStyle(document.querySelector(".card")).backgroundColor,
      accent: C.accent, surfaceColor: C.surface, marks: [C.muted, C.faint, C.accent, C.ink],
      tooltip: charts[0].config.options.plugins.tooltip.backgroundColor,
      pdf: pdfCharts.flatMap(plot => plot.datasets.map(dataset => dataset.color)).filter(Boolean),
      charts: charts.length,
    })`);

    await setScheme("dark");
    const dark = await snapshot();
    assert.equal(dark.background, "rgb(11, 15, 23)");
    assert.equal(dark.surface, "rgb(17, 24, 39)");
    assert.equal(dark.tooltip, "#f1f5f9");
    for (const color of dark.marks) {
      assert.ok(contrast(color, dark.surfaceColor) >= 4.5, color + " is hard to see on the dark surface");
    }
    assert.ok(dark.charts > 0);
    assert.ok(dark.pdf.length > 0);
    for (const color of dark.pdf) assert.ok(lightPalette.includes(color), color + " leaked into the PDF");
    assert.deepEqual(errors, []);

    await setScheme("light");
    const light = await snapshot();
    assert.equal(light.background, "rgb(251, 251, 252)");
    assert.equal(light.accent, "#0e7490");
    assert.deepEqual(light.pdf, dark.pdf);
  });

  await t.test("waterfalls retain signed effects in charts, tooltips and tables", async () => {
    for (const values of [[100, -40, 60], [-20, -30, -50], [-100, 50, -50]]) {
      const result = await evaluate(`(async () => {
        const unit = structuredClone(DATA.ucs[0]);
        unit.billChange.valores = ${JSON.stringify(values)};
        render(unit);
        const c = charts.find(c => c.canvas.id === "conta").config;
        const details = document.getElementById("conta-dados");
        const opened = new Promise(resolve => details.addEventListener("toggle", resolve, {once:true}));
        details.open = true; await opened;
        return { bars: c.data.datasets[0].data,
          tooltip: c.options.plugins.tooltip.callbacks.label({dataIndex:1,raw:c.data.datasets[0].data[1]}),
          cells: [...details.querySelectorAll("tbody td")].map(e => e.textContent) };
      })()`);
      assert.deepEqual(result.bars, [[0, values[0]], [values[0], values[0] + values[1]], [0, values[2]]]);
      assert.match(result.tooltip, values[1] >= 0 ? /\+R\$/ : /−R\$/);
      assert.deepEqual(result.cells, values.map(v => v.toLocaleString("pt-BR", { minimumFractionDigits: 2 })));
    }
  });

  await t.test("UC switches remove stale tables and keep genuine zero metrics visible", async () => {
    await evaluate(`globalThis.changed = new Promise(resolve => window.addEventListener("hashchange", () => resolve(true), {once:true}));
      const picker = document.getElementById("uc");
      picker.value = "222222"; picker.dispatchEvent(new Event("change")); true`);
    await evaluate("changed");
    const state = await evaluate(`({
      charts: charts.map(c => c.canvas.id).sort(),
      tables: document.querySelectorAll("table").length,
      details: document.querySelectorAll(".chart-data").length,
      priceHidden: document.getElementById("pordia-preco-wrap").hidden,
      hourlyHidden: document.getElementById("sec-hora").hidden,
      goalHidden: document.getElementById("sec-meta").hidden,
      monthly: charts.find(c => c.canvas.id === "monthly").config.data.datasets[0].data
    })`);
    assert.deepEqual(state, { charts: ["monthly", "monthly-cost", "pordia"], tables: 0,
      details: 3, priceHidden: true, hourlyHidden: true, goalHidden: true, monthly: [0] });
    assert.deepEqual(errors, []);
  });

  await t.test("a missing PDF library produces an explicit, recoverable error", async () => {
    const state = await evaluate(`(() => {
      document.getElementById("pdf").click();
      return {error:document.getElementById("pdf-error").textContent,
        hidden:document.getElementById("pdf-error").hidden,
        busy:!!document.getElementById("pdf").dataset.busy,
        href:document.getElementById("pdf").getAttribute("href")};
    })()`);
    assert.match(state.error, /Não foi possível gerar o PDF/);
    assert.equal(state.hidden, false);
    assert.equal(state.busy, false);
    assert.equal(state.href, "#");
  });

  await t.test("PDF download captures the selected UC and prevents duplicate saves", async () => {
    const state = await evaluate(`(() => {
      globalThis.saved = new Promise(resolve => { globalThis.finishSave = resolve; });
      globalThis.downloads = [];
      buildReportPDF = (unit, generated, plots) => ({
        save: (filename, options) => {
          downloads.push({uc:unit.uc,generated,plots:plots.map(p=>p.id).sort(),filename,options});
          return saved;
        }
      });
      document.getElementById("pdf").click();
      document.getElementById("pdf").click();
      return {downloads,busy:!!document.getElementById("pdf").dataset.busy,
        label:document.getElementById("pdf").textContent,errorHidden:document.getElementById("pdf-error").hidden};
    })()`);
    assert.deepEqual(state.downloads, [{ uc: "222222", generated: "03/10/2026 12:00",
      plots: ["monthly", "monthly-cost", "pordia"], filename: "copel-222222-relatorio.pdf",
      options: { returnPromise: true } }]);
    assert.equal(state.busy, true);
    assert.equal(state.label, "gerando PDF…");
    assert.equal(state.errorHidden, true);
    const restored = await evaluate(`(async () => {
      select(DATA.ucs[0]); finishSave(); await saved;
      return {busy:!!document.getElementById("pdf").dataset.busy,
        label:document.getElementById("pdf").textContent,uc:document.getElementById("uc").value,
        downloadedUC:downloads[0].uc};
    })()`);
    assert.deepEqual(restored, { busy: false, label: "baixar PDF", uc: "111111", downloadedUC: "222222" });
  });

  await t.test("a failed save restores the download control and shows the error", async () => {
    const state = await evaluate(`(async () => {
      buildReportPDF = () => ({save:async () => {throw new Error("Falha simulada");}});
      const error = document.getElementById("pdf-error");
      const shown = new Promise(resolve => {
        const observer = new MutationObserver(() => {
          if (!error.hidden) {observer.disconnect();resolve();}
        });
        observer.observe(error,{attributes:true});
      });
      document.getElementById("pdf").click(); await shown;
      return {error:error.textContent,busy:!!document.getElementById("pdf").dataset.busy,
        label:document.getElementById("pdf").textContent,href:document.getElementById("pdf").getAttribute("href")};
    })()`);
    assert.match(state.error, /Não foi possível gerar o PDF/);
    assert.equal(state.busy, false);
    assert.equal(state.label, "baixar PDF");
    assert.equal(state.href, "#");
  });
});
