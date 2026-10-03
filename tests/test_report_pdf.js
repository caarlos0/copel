const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { PDFRecorder, checkBounds } = require("./pdf_recorder.js");

const context = vm.createContext({ window: { jspdf: { jsPDF: PDFRecorder } } });
for (const file of ["pdf.js", "report_pdf.js"]) {
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../src/copel", file), "utf8"), context);
}

function fixture() {
  return {
    uc: "111111", period: "Faturas: 01/2025 – 09/2026 · 21 ciclos",
    freshness: "Diário até 30/09/2026 (3 dias de atraso).",
    summary: [{ label: "Ciclo atual", value: "≈300 kWh", note: "Fatura estimada: R$ 300–360." }],
    highlights: ["Cota estimada de 8,9 kWh/dia."],
    goal: { titulo: "Meta e cota diária", texto: "30 kWh estimados até 03/10/2026." },
    cycle: { titulo: "Ciclo atual", texto: "Ciclo com leituras parciais.",
      notas: ["Dias sem leitura não são consumo zero."] },
    billChange: { titulo: "Por que a conta mudou", texto: "Efeito consumo: −R$ 100,00.",
      notas: ["Custo efetivo não é tarifa."] },
    insights: [{ titulo: "Tendência recente", texto: "Média: 10 → 12 kWh/dia." }],
    coverage: ["O feed horário não fecha com o diário."],
  };
}

test("the report includes native text, all available charts and numbered pages", () => {
  const ids = ["ciclo", "conta", "pordia", "preco", "monthly", "monthly-cost",
    "cobertura", "disc", "daily", "hprofile", "hseries"];
  const plots = ids.map(id => ({
    id, title: "Gráfico " + id, unit: id === "preco" ? "R$/kWh" : "kWh",
    labels: ["01/10", "02/10", "03/10"],
    datasets: [{ label: "Consumo", values: [10, null, 20], type: "line" }],
    description: "Leituras publicadas no período.",
  }));
  const pdf = context.buildReportPDF(fixture(), "03/10/2026 12:00", plots);
  const text = pdf.pages.flat().filter(item => item.type === "text").map(item => item.value);
  for (const plot of plots) assert.ok(text.includes(plot.title), plot.title);
  assert.ok(text.includes("Ciclo atual · ~300 kWh"));
  assert.ok(text.includes("Média: 10 -> 12 kWh/dia."));
  assert.ok(text.includes("Efeito consumo: -R$ 100,00."));
  assert.ok(text.includes("R$/kWh"));
  assert.ok(text.includes("Qualidade dos dados e limitações"));
  assert.ok(pdf.pages.length >= 3);
  for (const [index, page] of pdf.pages.entries()) {
    assert.ok(page.some(item => item.value === `${index + 1} / ${pdf.pages.length}`));
    assert.ok(page.some(item => item.value === "Gerado em 03/10/2026 12:00"));
    for (const item of page.filter(item => item.type === "text" && item.value.startsWith("Gráfico "))) {
      assert.ok(item.y + 52 < 276, "Chart must not split across pages: " + item.value);
    }
  }
  checkBounds(pdf);
});

test("unavailable sections are omitted without inventing chart data", () => {
  const unit = { ...fixture(), summary: [], highlights: [], goal: null, cycle: null,
    billChange: null, insights: [], coverage: ["Sem leituras."] };
  const pdf = context.buildReportPDF(unit, "03/10/2026", []);
  assert.equal(pdf.pages.length, 1);
  assert.equal(pdf.pages.flat().filter(item => item.type === "rect" || item.type === "line").length, 0);
  assert.ok(pdf.pages.flat().some(item => item.value === "Sem leituras."));
  checkBounds(pdf);
});

test("vector lines do not bridge missing samples and retain isolated readings", () => {
  const doc = context.createPDF("Teste", "UC 111111", "03/10/2026");
  doc.chart("Série horária", ["01/10", "02/10", "03/10", "04/10"],
    [{ values: [2, null, 3, 4], type: "line" }]);
  const dataLines = doc.pdf.pages.flat().filter(item => item.type === "line" && item.color === doc.accent);
  assert.equal(dataLines.length, 1);
  assert.equal(doc.pdf.pages.flat().filter(item => item.type === "circle").length, 1);
  assert.ok(Math.abs(dataLines[0].x2 - dataLines[0].x - 165 / 4) < .001);
  checkBounds(doc.finish());
});

test("waterfall bars preserve negative baselines and effect magnitudes", () => {
  const doc = context.createPDF("Teste", "UC 111111", "03/10/2026");
  doc.chart("Variação", ["Consumo", "Custo", "Total"], [
    { values: [[0, -100], [-100, -50], [0, -50]], type: "bar" },
  ], { unit: "R$" });
  const shapes = doc.pdf.pages.flat();
  const bars = shapes.filter(item => item.type === "rect");
  assert.equal(bars.length, 3);
  const zero = shapes.find(item => item.type === "text" && item.value === "0").y - 1;
  assert.equal(bars[0].y, zero);
  assert.equal(bars[2].y, zero);
  assert.ok(Math.abs((bars[0].y2 - bars[0].y) / (bars[1].y2 - bars[1].y) - 2) < .001);
  assert.equal(bars[0].y2, bars[1].y2);
  checkBounds(doc.finish());
});

test("grouped bars stay separate and very small values keep localized tick precision", () => {
  const doc = context.createPDF("Teste", "UC 111111", "03/10/2026");
  doc.chart("Comparação", ["01/10", "02/10"], [
    { values: [.0001, null], type: "bar" }, { values: [.00005, 0], type: "bar" },
  ]);
  const shapes = doc.pdf.pages.flat(), bars = shapes.filter(item => item.type === "rect");
  assert.equal(bars.length, 2);
  assert.ok(bars[0].x2 <= bars[1].x);
  assert.ok(shapes.some(item => item.type === "text" && item.value === "0,00010"));
  checkBounds(doc.finish());
});

test("long timestamp labels do not overlap the final axis label", () => {
  const labels = Array.from({ length: 1368 }, (_, i) => {
    const date = new Date(Date.UTC(2026, 7, 5, i));
    return date.toLocaleString("pt-BR", { timeZone: "UTC", dateStyle: "short", timeStyle: "short" });
  });
  const doc = context.createPDF("Teste", "UC 111111", "03/10/2026");
  doc.chart("Horário", labels, [{ values: labels.map(() => 1), type: "line" }]);
  const ticks = doc.pdf.pages.flat().filter(item => item.type === "text" && item.options.align === "center");
  const half = item => item.value.length * item.fontSize * .6 * 25.4 / 72 / 2;
  assert.equal(ticks.at(-1).value, labels.at(-1));
  for (let i = 1; i < ticks.length; i++) {
    assert.ok(ticks[i].x - half(ticks[i]) >= ticks[i - 1].x + half(ticks[i - 1]) + 1.99,
      JSON.stringify(ticks.slice(i - 1, i + 1)));
  }
  checkBounds(doc.finish());
});

test("dashed reference lines use continuous paths instead of restarting each dash", () => {
  const doc = context.createPDF("Teste", "UC 111111", "03/10/2026");
  doc.chart("Mediana", Array.from({ length: 213 }, (_, i) => String(i)), [
    { values: Array(213).fill(30), type: "line", dash: [1, 1] },
  ]);
  assert.equal(doc.pdf.paths.length, 1);
  assert.equal(doc.pdf.paths[0].relative.length, 212);
  assert.deepEqual(doc.pdf.paths[0].dash, [1, 1]);
  checkBounds(doc.finish());
});
