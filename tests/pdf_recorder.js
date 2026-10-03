const assert = require("node:assert/strict");

class PDFRecorder {
  constructor() {
    this.pages = [[]];
    this.page = 0;
    this.fontSize = 9;
    this.dash = [];
    this.paths = [];
  }
  setProperties(value) { this.properties = value; }
  setFont() {}
  setFontSize(value) { this.fontSize = value; }
  setTextColor(value) { this.textColor = value; }
  setDrawColor(value) { this.drawColor = value; }
  setFillColor(...values) { this.fillColor = values.length === 1 ? values[0] : values; }
  setLineWidth() {}
  setLineDashPattern(value) { this.dash = value; }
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
    this.pages[this.page].push({
      type: "text", value, x, y, options, fontSize: this.fontSize, color: this.textColor,
    });
  }
  textWithLink(...args) { this.text(...args); }
  line(x, y, x2, y2) {
    this.pages[this.page].push({ type: "line", x, y, x2, y2, color: this.drawColor, dash: this.dash });
  }
  lines(relative, x, y) {
    this.paths.push({ relative, x, y, dash: this.dash, color: this.drawColor });
    for (const [dx, dy] of relative) {
      this.line(x, y, x + dx, y + dy);
      x += dx;
      y += dy;
    }
  }
  rect(x, y, width, height, style) {
    this.pages[this.page].push({
      type: "rect", x, y, x2: x + width, y2: y + height, style, color: this.fillColor,
    });
  }
  roundedRect(x, y, width, height) { this.rect(x, y, width, height); }
  circle(x, y, radius) {
    this.pages[this.page].push({ type: "circle", x: x - radius, y: y - radius,
      x2: x + radius, y2: y + radius, color: this.fillColor });
  }
  addPage() { this.pages.push([]); this.page++; }
  setPage(value) { this.page = value - 1; }
  getNumberOfPages() { return this.pages.length; }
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
      if (item.type === "text") {
        const width = item.value.length * item.fontSize * .6 * 25.4 / 72;
        const offset = item.options.align === "right" ? width : item.options.align === "center" ? width / 2 : 0;
        assert.ok(item.x - offset >= 15.999, message);
        assert.ok(item.x - offset + width <= 194.001, message);
        if (item.y > 276) assert.match(item.value, /^(Gerado em|github\.com|\d+ \/ \d+)/, message);
      }
    }
  }
}

module.exports = { PDFRecorder, checkBounds };
