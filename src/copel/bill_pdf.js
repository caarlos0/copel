function buildBillPDF(unit, entry, generated, stats) {
  const doc = createPDF("Copel · " + entry.label, "UC " + unit.uc + " · " + entry.period, generated);
  const { pdf, margin, width, bottom, ink, muted, accent, border, normalize, number,
    text, newPage, ensure, paragraph, heading } = doc;
  const dateLabel = value => value.slice(8, 10) + "/" + value.slice(5, 7) + "/" + value.slice(0, 4);

  pdf.setProperties({ title: "Copel - " + entry.label, subject: entry.period, creator: "copel" });

  text("Copel", margin, doc.y, 21, ink, true);
  text(entry.kind === "current" ? "CICLO ATUAL" : "FATURA · " + entry.reference,
    margin + width, doc.y, 9, muted, false, { align: "right" });
  doc.y += 8;
  text("UC " + unit.uc + " · " + entry.period, margin, doc.y, 9, muted);
  doc.y += 6;
  text("Diário: " + entry.dailyDays + " dias · Horário: " + entry.hourlyDays + " dias",
    margin, doc.y, 8, muted);
  doc.y += 9;
  const statWidth = (width - (stats.length - 1) * 3) / stats.length;
  stats.forEach((stat, index) => {
    const x = margin + index * (statWidth + 3);
    pdf.setFillColor("#fbfbfc");
    pdf.setDrawColor(border);
    pdf.setLineWidth(.2);
    pdf.roundedRect(x, doc.y, statWidth, 24, 2, 2, "FD");
    text(stat.label.toUpperCase(), x + 3, doc.y + 7, 6.5, muted);
    pdf.setFont("courier", "bold");
    pdf.setFontSize(14);
    const value = normalize(stat.value);
    const size = Math.min(14, 14 * (statWidth - 6) / pdf.getTextWidth(value));
    text(value, x + 3, doc.y + 17, size, accent, true);
  });
  doc.y += 32;

  for (const flag of entry.flags.items) {
    paragraph(flag.name + " · " + dateLabel(flag.start) + " – " + dateLabel(flag.end)
      + " · " + number(flag.additional, 2) + " R$/MWh (ANEEL).", 7);
  }
  for (const missing of entry.flags.missing) {
    paragraph("Bandeira ainda não publicada: " + dateLabel(missing.start) + " – " + dateLabel(missing.end) + ".", 7);
  }
  if (entry.kind === "current") {
    doc.chart("Projeção do ciclo", entry.projection.labels, [
      { values: entry.projection.real },
      { values: entry.projection.estimated, dash: [1.5, 1] },
    ], { height: 34 });
    paragraph("Linha contínua: leituras acumuladas, sem preencher lacunas. Tracejada: estimativa e projeção.", 7);
    paragraph(entry.text);
    entry.notes.forEach(note => paragraph(note, 7));
  }

  if (entry.dailyDays) {
    doc.chart("Consumo diário", entry.daily.map(day => day.label), [
      { values: entry.daily.map(day => day.kwh), type: "bar" },
    ], { height: entry.kind === "current" ? 34 : 43 });
    paragraph(entry.dailyDays + " de " + (entry.kind === "current" ? entry.elapsed : entry.days || 0)
      + " dias com leitura diária. Lacunas não representam consumo zero.", 7);
  } else {
    ensure(20);
    heading("Consumo diário");
    paragraph("Sem dados diários para este período.");
  }
  doc.y += 4;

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
      text("dia", margin, doc.y, 6.5, muted);
      for (let hour = 0; hour < 24; hour++) {
        text(String(hour), margin + 14 + (hour + .5) * columnWidth,
          doc.y, 6.5, muted, false, { align: "center" });
      }
      doc.y += 3;
    }
    hours();
    for (const day of entry.hourly) {
      if (doc.y + rowHeight > bottom - 12) {
        newPage();
        heading("Consumo por hora de cada dia · continuação");
        hours();
      }
      text(day.data.slice(8, 10) + "/" + day.data.slice(5, 7), margin, doc.y + 2.8, 6.5, muted);
      const byHour = new Map(day.points.map(point => [Number(point.hora.slice(0, 2)), point.kwh]));
      for (let hour = 0; hour < 24; hour++) {
        const value = byHour.get(hour);
        const x = margin + 14 + hour * columnWidth;
        if (value != null) {
          const alpha = maximum ? .12 + .88 * value / maximum : .12;
          pdf.setFillColor(...[14, 116, 144].map(color => Math.round(255 + (color - 255) * alpha)));
          pdf.rect(x, doc.y, columnWidth - .5, rowHeight - .5, "F");
        } else {
          pdf.setDrawColor(border);
          pdf.setLineWidth(.15);
          pdf.rect(x, doc.y, columnWidth - .5, rowHeight - .5, "S");
        }
      }
      doc.y += rowHeight;
    }
    doc.y += 5;
    paragraph("Escala: 0 a " + number(maximum, 3)
      + " kWh/h. Mais escuro = maior uso. Células vazias = sem leitura.", 7);
    paragraph("O feed horário é exploratório e não fecha com o total diário.", 7);
  }

  return doc.finish();
}
