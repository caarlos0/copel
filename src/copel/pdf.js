function createPDF(title, subtitle, generated) {
  const pdf = new window.jspdf.jsPDF({ unit: "mm", format: "a4", compress: true });
  const margin = 16, width = 178, bottom = 276;
  const ink = "#0f172a", muted = "#475569", accent = "#0e7490", border = "#e6e8ec";
  const normalize = value => String(value).replaceAll("≈", "~").replaceAll("→", "->")
    .replaceAll("−", "-").replaceAll("\u00a0", " ");
  const number = (value, digits = 0) => value.toLocaleString("pt-BR", {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  });
  const doc = { pdf, margin, width, bottom, ink, muted, accent, border, normalize, number,
    y: 20, text, newPage, ensure, paragraph, heading, chart, finish };

  function text(value, x, baseline, size = 9, color = ink, bold = false, options = {}) {
    pdf.setFont("courier", bold ? "bold" : "normal");
    pdf.setFontSize(size);
    pdf.setTextColor(color);
    pdf.text(normalize(value), x, baseline, options);
  }

  function newPage() {
    pdf.addPage();
    text(title, margin, 17, 10, ink, true);
    text(subtitle, margin, 23, 8, muted);
    doc.y = 35;
  }

  function ensure(height) {
    if (doc.y + height > bottom) newPage();
  }

  function paragraph(value, size = 8, color = muted) {
    pdf.setFont("courier", "normal");
    pdf.setFontSize(size);
    for (const line of pdf.splitTextToSize(normalize(value), width)) {
      ensure(5);
      text(line, margin, doc.y, size, color);
      doc.y += 4;
    }
    doc.y += 2;
  }

  function heading(value) {
    ensure(15);
    text(value, margin, doc.y, 10, ink, true);
    doc.y += 7;
  }

  function chart(title, labels, datasets, { height = 43, unit = "kWh", legend = false } = {}) {
    ensure(height + 30 + (legend ? datasets.length * 5 : 0));
    heading(title);
    const colors = [accent, muted, "#64748b"];
    const color = index => datasets[index].color || colors[index % colors.length];
    if (legend) {
      datasets.forEach((dataset, index) => {
        pdf.setDrawColor(color(index));
        pdf.setFillColor(color(index));
        pdf.setLineWidth(.55);
        pdf.setLineDashPattern(dataset.dash || [], 0);
        if (dataset.type === "bar") pdf.rect(margin, doc.y - 2, 7, 2, "F");
        else pdf.line(margin, doc.y - 1, margin + 7, doc.y - 1);
        text(dataset.label, margin + 10, doc.y, 7, muted);
        doc.y += 5;
      });
    }
    pdf.setLineDashPattern([], 0);
    const top = doc.y + 5;
    let minimum = 0, maximum = 0;
    for (const dataset of datasets) {
      for (const value of dataset.values) {
        if (value == null) continue;
        const ends = Array.isArray(value) ? value : [value, value];
        minimum = Math.min(minimum, ...ends);
        maximum = Math.max(maximum, ...ends);
      }
    }
    const range = maximum - minimum || 1;
    const magnitude = 10 ** Math.floor(Math.log10(range / 4));
    const step = [1, 2, 5, 10].map(value => value * magnitude).find(value => value >= range / 4);
    const floor = Math.floor(minimum / step) * step;
    const ceiling = maximum === minimum ? floor + step : Math.ceil(maximum / step) * step;
    const digits = Math.max(0, -Math.floor(Math.log10(step)));
    pdf.setFont("courier", "normal");
    pdf.setFontSize(7);
    const tickWidth = Math.max(pdf.getTextWidth(number(floor, digits)), pdf.getTextWidth(number(ceiling, digits)));
    const left = margin + Math.max(11, tickWidth + 2), plotWidth = margin + width - left - 2;
    const slots = Math.max(1, labels.length);
    const xFor = index => left + (index + .5) * plotWidth / slots;
    const yFor = value => top + height * (ceiling - value) / (ceiling - floor);
    pdf.setLineWidth(.15);
    for (let i = 0; i <= Math.round((ceiling - floor) / step); i++) {
      const tick = floor + i * step, baseline = yFor(tick);
      pdf.setDrawColor(border);
      pdf.line(left, baseline, left + plotWidth, baseline);
      text(number(tick, digits), left - 2, baseline + 1, 7, muted, false, { align: "right" });
    }
    text(unit, margin, top - 2, 7, muted);
    pdf.setFont("courier", "normal");
    pdf.setFontSize(6.5);
    const labelWidth = labels.reduce((longest, label) => Math.max(longest, pdf.getTextWidth(normalize(label))), 1);
    const interval = Math.ceil(slots / Math.max(2, Math.min(12, Math.floor(plotWidth / (labelWidth + 3)))));
    const labelBox = index => {
      const half = pdf.getTextWidth(normalize(labels[index])) / 2;
      const x = Math.max(margin + half, Math.min(margin + width - half, xFor(index)));
      return { x, left: x - half, right: x + half };
    };
    const lastLabel = labels.length ? labelBox(labels.length - 1) : null;
    let previousRight = -Infinity;
    labels.forEach((label, index) => {
      if (index !== slots - 1 && index % interval !== 0) return;
      const box = labelBox(index);
      if (box.left < previousRight + 2) return;
      if (index !== slots - 1 && box.right + 2 > lastLabel.left) return;
      text(label, box.x, top + height + 5, 6.5, muted, false, { align: "center" });
      previousRight = box.right;
    });
    const bars = datasets.filter(dataset => dataset.type === "bar");
    datasets.forEach((dataset, series) => {
      pdf.setDrawColor(color(series));
      pdf.setFillColor(color(series));
      pdf.setLineWidth(.55);
      pdf.setLineDashPattern(dataset.dash || [], 0);
      let segment = [];
      const stroke = () => {
        if (segment.length > 1) {
          const relative = segment.slice(1).map((point, i) =>
            [point[0] - segment[i][0], point[1] - segment[i][1]]);
          pdf.lines(relative, segment[0][0], segment[0][1], [1, 1], "S", false);
        }
        segment = [];
      };
      dataset.values.forEach((value, index) => {
        if (value == null) { stroke(); return; }
        if (dataset.type === "bar") {
          const [start, end] = Array.isArray(value) ? value : [0, value];
          if (start === end) return;
          const groupWidth = plotWidth / slots * .7, barWidth = groupWidth / bars.length;
          const x = xFor(index) - groupWidth / 2 + bars.indexOf(dataset) * barWidth;
          pdf.rect(x, Math.min(yFor(start), yFor(end)), barWidth, Math.abs(yFor(end) - yFor(start)), "F");
        } else {
          const previous = dataset.values[index - 1];
          segment.push([xFor(index), yFor(value)]);
          if (dataset.points || (previous == null && dataset.values[index + 1] == null)) {
            pdf.circle(xFor(index), yFor(value), .65, "F");
          }
        }
      });
      stroke();
    });
    pdf.setLineDashPattern([], 0);
    doc.y = top + height + 9;
  }

  function finish() {
    const pages = pdf.getNumberOfPages();
    for (let page = 1; page <= pages; page++) {
      pdf.setPage(page);
      text("Gerado em " + generated, margin, 286, 7, muted);
      text(page + " / " + pages, margin + width, 286, 7, muted, false, { align: "right" });
      pdf.setFont("courier", "normal");
      pdf.setFontSize(7);
      pdf.setTextColor(accent);
      pdf.textWithLink("github.com/caarlos0/copel", margin, 291, { url: "https://github.com/caarlos0/copel" });
    }
    return pdf;
  }
  return doc;
}

async function downloadPDF(link, errorElement, filename, build) {
  if (link.dataset.busy) return;
  const label = link.textContent;
  link.dataset.busy = "true";
  link.textContent = "gerando PDF\u2026";
  link.removeAttribute("href");
  errorElement.hidden = true;
  try {
    const pdf = build();
    await pdf.save(filename, { returnPromise: true });
  } catch (error) {
    console.error("Falha ao gerar PDF", error);
    errorElement.textContent = "Não foi possível gerar o PDF. Verifique a conexão e tente novamente.";
    errorElement.hidden = false;
  } finally {
    link.textContent = label;
    link.href = "#";
    delete link.dataset.busy;
  }
}
