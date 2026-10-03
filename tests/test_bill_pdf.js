const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

class PDFRecorder {
  constructor() {
    this.pages = [[]];
    this.page = 0;
    this.fontSize = 9;
  }
  setProperties() {}
  setFont() {}
  setFontSize(value) { this.fontSize = value; }
  setTextColor() {}
  setDrawColor() {}
  setFillColor() {}
  setLineWidth() {}
  setLineDashPattern() {}
  getTextWidth(value) { return value.length * this.fontSize * .6 * 25.4 / 72; }
  splitTextToSize(value, width) {
    const lines = [""];
    for (const word of value.split(/\s+/)) {
      const candidate = lines.at(-1) ? lines.at(-1) + " " + word : word;
      if (this.getTextWidth(candidate) > width && lines.at(-1)) lines.push(word);
      else lines[lines.length - 1] = candidate;
    }
    return lines;
  }
  text(value, x, y, options = {}) {
    this.pages[this.page].push({ type: "text", value, x, y, options });
  }
  textWithLink(...args) { this.text(...args); }
  line(x, y, x2, y2) {
    this.pages[this.page].push({ type: "line", x, y, x2, y2 });
  }
  rect(x, y, width, height, style) {
    this.pages[this.page].push({ type: "rect", x, y, x2: x + width, y2: y + height, style });
  }
  roundedRect(x, y, width, height) { this.rect(x, y, width, height); }
  addPage() { this.pages.push([]); this.page++; }
  setPage(value) { this.page = value - 1; }
  getNumberOfPages() { return this.pages.length; }
}

const context = vm.createContext({ window: { jspdf: { jsPDF: PDFRecorder } } });
vm.runInContext(fs.readFileSync(path.join(__dirname, "../src/copel/bill_pdf.js"), "utf8"), context);

function fixture(hourlyDays = 12) {
  const daily = Array.from({ length: 31 }, (_, index) => ({
    data: `2026-01-${String(index + 1).padStart(2, "0")}`,
    label: `${String(index + 1).padStart(2, "0")}/01`,
    kwh: index < 2 ? null : 10,
  }));
  return {
    kind: "bill", label: "01/2026", reference: "01/2026", period: "01/01/2026 – 31/01/2026",
    days: 31, dailyDays: 29, hourlyDays, daily, flags: { items: [], missing: [] },
    hourly: Array.from({ length: hourlyDays }, (_, index) => ({
      data: daily[index % 31].data,
      points: Array.from({ length: 24 }, (_, hour) => ({
        hora: `${String(hour).padStart(2, "0")}:00`, kwh: hour === 23 ? null : hour / 10,
      })),
    })),
  };
}

function build(entry, stats = [{ label: "Consumo faturado", value: "300 kWh" }]) {
  return context.buildBillPDF({ uc: "111111" }, entry, "03/10/2026 16:00", stats);
}

function checkBounds(pdf) {
  for (const [index, page] of pdf.pages.entries()) {
    for (const item of page) {
      const message = `Page ${index + 1}: ${JSON.stringify(item)}`;
      assert.ok(item.x >= 16 && item.x <= 194.001, message);
      assert.ok(item.y >= 0 && item.y <= 291, message);
      if (item.x2 != null) {
        assert.ok(item.x2 >= 16 && item.x2 <= 194.001, message);
        assert.ok(item.y2 >= 0 && item.y2 <= 276, message);
      }
      if (item.type === "text" && item.y > 276) {
        assert.match(item.value, /^(Gerado em|github\.com|\d+ \/ \d+)/, message);
      }
    }
  }
}

test("a closed bill fits on one page with native text and all 24 hours", () => {
  const pdf = build(fixture());
  assert.equal(pdf.pages.length, 1);
  const values = pdf.pages[0].filter(item => item.type === "text").map(item => item.value);
  assert.ok(values.includes("300 kWh"));
  assert.ok(values.includes("Consumo diário"));
  assert.ok(values.includes("Consumo por hora de cada dia"));
  assert.ok(values.includes("23"));
  assert.equal(pdf.pages[0].filter(item => item.type === "rect").length, 1 + 29 + 12 * 24);
  checkBounds(pdf);
});

test("an empty feed has an explicit message instead of a blank chart", () => {
  const entry = fixture(0);
  entry.daily = [];
  entry.dailyDays = 0;
  const pdf = build(entry);
  assert.ok(pdf.pages.flat().some(item => item.value === "Sem dados diários para este período."));
  assert.ok(pdf.pages.flat().some(item => item.value === "Sem dados horários para este período."));
  assert.equal(pdf.pages.flat().filter(item => item.type === "line").length, 0);
  checkBounds(pdf);
});

test("a long hourly feed repeats its headings without clipping any rows", () => {
  const pdf = build(fixture(65));
  assert.ok(pdf.pages.length > 1);
  const shapes = pdf.pages.flat().filter(item => item.type === "rect");
  assert.equal(shapes.length, 1 + 29 + 65 * 24);
  for (const page of pdf.pages.slice(1)) {
    assert.ok(page.some(item => item.value.startsWith("Consumo por hora")));
    assert.ok(page.some(item => item.value === "23"));
  }
  checkBounds(pdf);
});

test("projection values and tariff ranges remain selectable text", () => {
  const entry = fixture(2);
  entry.kind = "current";
  entry.label = "Ciclo atual";
  entry.elapsed = 8;
  entry.text = "Ciclo aberto com consumo parcial; fim estimado pela leitura anterior.";
  entry.notes = ["Faixa estimada de R$ 300 a R$ 360."];
  entry.projection = {
    labels: entry.daily.map(day => day.label),
    real: entry.daily.map((_, index) => index < 8 ? index * 10 : null),
    estimated: entry.daily.map((_, index) => index >= 7 ? index * 10 : null),
  };
  entry.flags.items = [{
    name: "Amarela", start: "2026-01-01", end: "2026-01-31", additional: 18.85,
  }];
  const pdf = build(entry, [{ label: "Fatura estimada", value: "≈R$ 330" }]);
  const values = pdf.pages.flat().filter(item => item.type === "text").map(item => item.value);
  assert.ok(values.includes("~R$ 330"));
  assert.ok(values.includes("Projeção do ciclo"));
  assert.ok(values.some(value => value.includes("18,85 R$/MWh")));
  checkBounds(pdf);
});
