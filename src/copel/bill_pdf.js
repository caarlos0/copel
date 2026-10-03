function buildBillPDF(unit, entry, generated, stats) {
  const pdf = new window.jspdf.jsPDF({ unit: "mm", format: "a4", compress: true });
  const margin = 16;
  const width = 178;
  const bottom = 276;
  const ink = "#0f172a";
  const muted = "#475569";
  const accent = "#0e7490";
  const border = "#e6e8ec";
  const normalize = value => String(value).replaceAll("≈", "~").replaceAll("\u00a0", " ");
  const number = (value, digits = 0) => value.toLocaleString("pt-BR", {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  });
  const dateLabel = value => value.slice(8, 10) + "/" + value.slice(5, 7) + "/" + value.slice(0, 4);
  let y = 20;

  pdf.setProperties({ title: "Copel - " + entry.label, subject: entry.period, creator: "copel" });

  function text(value, x, baseline, size = 9, color = ink, bold = false, options = {}) {
    pdf.setFont("courier", bold ? "bold" : "normal");
    pdf.setFontSize(size);
    pdf.setTextColor(color);
    pdf.text(normalize(value), x, baseline, options);
  }

  function newPage() {
    pdf.addPage();
    text("Copel · " + entry.label, margin, 17, 10, ink, true);
    text("UC " + unit.uc + " · " + entry.period, margin, 23, 8, muted);
    y = 35;
  }

  function ensure(height) {
    if (y + height > bottom) newPage();
  }

  function paragraph(value, size = 8, color = muted) {
    pdf.setFont("courier", "normal");
    pdf.setFontSize(size);
    const lines = pdf.splitTextToSize(normalize(value), width);
    for (const line of lines) {
      ensure(5);
      text(line, margin, y, size, color);
      y += 4;
    }
    y += 2;
  }

  function heading(value) {
    text(value, margin, y, 10, ink, true);
    y += 7;
  }

  function chart(title, labels, datasets, bars = false) {
    const plotHeight = entry.kind === "current" ? 34 : 43;
    ensure(plotHeight + 29);
    heading(title);
    const left = margin + 11;
    const top = y + 5;
    const plotWidth = width - 13;
    const values = datasets.flatMap(dataset => dataset.values).filter(value => value != null);
    const maximum = Math.max(1, ...values);
    const magnitude = 10 ** Math.floor(Math.log10(maximum / 4));
    const step = [1, 2, 5, 10].map(value => value * magnitude)
      .find(value => value >= maximum / 4);
    const ceiling = Math.ceil(maximum / step) * step;
    const slots = Math.max(1, labels.length);
    const xFor = index => left + (index + .5) * plotWidth / slots;
    const yFor = value => top + plotHeight * (1 - value / ceiling);
    pdf.setLineWidth(.15);
    for (let tick = 0; tick <= ceiling; tick += step) {
      const baseline = yFor(tick);
      pdf.setDrawColor(border);
      pdf.line(left, baseline, left + plotWidth, baseline);
      text(number(tick, step < 1 ? 1 : 0), left - 2, baseline + 1, 7, muted, false, { align: "right" });
    }
    text("kWh", margin, top - 2, 7, muted);
    const interval = Math.ceil(slots / 12);
    labels.forEach((label, index) => {
      if (index === slots - 1 || (index % interval === 0 && slots - 1 - index >= interval / 2)) {
        text(label, xFor(index), top + plotHeight + 5, 6.5, muted, false, { align: "center" });
      }
    });
    datasets.forEach(dataset => {
      if (bars) {
        pdf.setFillColor(accent);
        dataset.values.forEach((value, index) => {
          if (value != null && value > 0) {
            const barWidth = plotWidth / slots * .7;
            pdf.rect(xFor(index) - barWidth / 2, yFor(value), barWidth, top + plotHeight - yFor(value), "F");
          }
        });
      } else {
        pdf.setDrawColor(accent);
        pdf.setLineWidth(.55);
        pdf.setLineDashPattern(dataset.dashed ? [1.5, 1] : [], 0);
        dataset.values.forEach((value, index) => {
          if (index > 0 && value != null && dataset.values[index - 1] != null) {
            pdf.line(xFor(index - 1), yFor(dataset.values[index - 1]), xFor(index), yFor(value));
          }
        });
      }
    });
    pdf.setLineDashPattern([], 0);
    y = top + plotHeight + 9;
    if (!bars) paragraph("Linha contínua: leituras acumuladas, sem preencher lacunas. Tracejada: estimativa e projeção.", 7);
  }

  text("Copel", margin, y, 21, ink, true);
  text(entry.kind === "current" ? "CICLO ATUAL" : "FATURA · " + entry.reference,
    margin + width, y, 9, muted, false, { align: "right" });
  y += 8;
  text("UC " + unit.uc + " · " + entry.period, margin, y, 9, muted);
  y += 6;
  text("Diário: " + entry.dailyDays + " dias · Horário: " + entry.hourlyDays + " dias",
    margin, y, 8, muted);
  y += 9;
  const statWidth = (width - (stats.length - 1) * 3) / stats.length;
  stats.forEach((stat, index) => {
    const x = margin + index * (statWidth + 3);
    pdf.setFillColor("#fbfbfc");
    pdf.setDrawColor(border);
    pdf.setLineWidth(.2);
    pdf.roundedRect(x, y, statWidth, 24, 2, 2, "FD");
    text(stat.label.toUpperCase(), x + 3, y + 7, 6.5, muted);
    pdf.setFont("courier", "bold");
    pdf.setFontSize(14);
    const value = normalize(stat.value);
    const size = Math.min(14, 14 * (statWidth - 6) / pdf.getTextWidth(value));
    text(value, x + 3, y + 17, size, accent, true);
  });
  y += 32;

  for (const flag of entry.flags.items) {
    paragraph(flag.name + " · " + dateLabel(flag.start) + " – " + dateLabel(flag.end)
      + " · " + number(flag.additional, 2) + " R$/MWh (ANEEL).", 7);
  }
  for (const missing of entry.flags.missing) {
    paragraph("Bandeira ainda não publicada: " + dateLabel(missing.start) + " – " + dateLabel(missing.end) + ".", 7);
  }
  if (entry.kind === "current") {
    chart("Projeção do ciclo", entry.projection.labels, [
      { values: entry.projection.real },
      { values: entry.projection.estimated, dashed: true },
    ]);
    paragraph(entry.text);
    entry.notes.forEach(note => paragraph(note, 7));
  }

  if (entry.dailyDays) {
    chart("Consumo diário", entry.daily.map(day => day.label), [
      { values: entry.daily.map(day => day.kwh) },
    ], true);
    paragraph(entry.dailyDays + " de " + (entry.kind === "current" ? entry.elapsed : entry.days || 0)
      + " dias com leitura diária. Lacunas não representam consumo zero.", 7);
  } else {
    ensure(20);
    heading("Consumo diário");
    paragraph("Sem dados diários para este período.");
  }
  y += 4;

  const rowHeight = 4;
  const tableHeight = entry.hourly.length * rowHeight + 30;
  if (tableHeight < bottom - 35) ensure(tableHeight);
  else ensure(28);
  heading("Consumo por hora de cada dia");
  if (!entry.hourly.length) {
    paragraph("Sem dados horários para este período.");
  } else {
    const maximum = Math.max(0, ...entry.hourly.flatMap(day =>
      day.points.map(point => point.kwh ?? 0)));
    const columnWidth = (width - 14) / 24;
    function hours() {
      text("dia", margin, y, 6.5, muted);
      for (let hour = 0; hour < 24; hour++) {
        text(String(hour), margin + 14 + (hour + .5) * columnWidth,
          y, 6.5, muted, false, { align: "center" });
      }
      y += 3;
    }
    hours();
    for (const day of entry.hourly) {
      if (y + rowHeight > bottom - 12) {
        newPage();
        heading("Consumo por hora de cada dia · continuação");
        hours();
      }
      text(day.data.slice(8, 10) + "/" + day.data.slice(5, 7), margin, y + 2.8, 6.5, muted);
      const byHour = new Map(day.points.map(point => [Number(point.hora.slice(0, 2)), point.kwh]));
      for (let hour = 0; hour < 24; hour++) {
        const value = byHour.get(hour);
        const x = margin + 14 + hour * columnWidth;
        if (value != null) {
          const alpha = maximum ? .12 + .88 * value / maximum : .12;
          pdf.setFillColor(...[14, 116, 144].map(color => Math.round(255 + (color - 255) * alpha)));
          pdf.rect(x, y, columnWidth - .5, rowHeight - .5, "F");
        } else {
          pdf.setDrawColor(border);
          pdf.setLineWidth(.15);
          pdf.rect(x, y, columnWidth - .5, rowHeight - .5, "S");
        }
      }
      y += rowHeight;
    }
    y += 5;
    paragraph("Escala: 0 a " + number(maximum, 3)
      + " kWh/h. Mais escuro = maior uso. Células vazias = sem leitura.", 7);
    paragraph("O feed horário é exploratório e não fecha com o total diário.", 7);
  }

  const totalPages = pdf.getNumberOfPages();
  for (let page = 1; page <= totalPages; page++) {
    pdf.setPage(page);
    text("Gerado em " + generated, margin, 286, 7, muted);
    text(page + " / " + totalPages, margin + width, 286, 7, muted, false, { align: "right" });
    pdf.setFont("courier", "normal");
    pdf.setFontSize(7);
    pdf.setTextColor(accent);
    pdf.textWithLink("github.com/caarlos0/copel", margin, 291, { url: "https://github.com/caarlos0/copel" });
  }
  return pdf;
}
