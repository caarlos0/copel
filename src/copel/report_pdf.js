function buildReportPDF(unit, generated, plots) {
  const doc = createPDF("Copel · Consumo e fatura", "UC " + unit.uc + " · " + unit.period, generated);
  const { pdf, margin, width, ink, muted, accent, text, heading, paragraph } = doc;
  pdf.setProperties({ title: "Copel - consumo e fatura", subject: unit.period, creator: "copel" });
  text("Copel", margin, doc.y, 21, ink, true);
  text("CONSUMO E FATURA", margin + width, doc.y, 9, muted, false, { align: "right" });
  doc.y += 9;
  paragraph("UC " + unit.uc + " · " + unit.period, 9);
  paragraph(unit.freshness);
  paragraph("Fonte: Copel. Os kWh medem importação da rede, não o consumo total com geração própria.", 7);
  doc.y += 4;

  heading("Resumo");
  unit.summary.forEach(stat => {
    doc.ensure(18);
    paragraph(stat.label + " · " + stat.value, 10, accent);
    if (stat.note) paragraph(stat.note);
  });
  if (unit.highlights.length) {
    heading("O que importa agora");
    unit.highlights.forEach(item => paragraph(item));
  }
  if (unit.goal) {
    heading(unit.goal.titulo);
    paragraph(unit.goal.texto);
  }
  const byId = new Map(plots.map(plot => [plot.id, plot]));
  function chart(id) {
    const plot = byId.get(id);
    if (!plot) return;
    doc.chart(plot.title, plot.labels, plot.datasets, {
      height: 52, unit: plot.unit, legend: plot.datasets.length > 1,
    });
    if (plot.description && id !== "ciclo" && id !== "conta") paragraph(plot.description, 7);
  }
  for (const [id, section] of [["ciclo", unit.cycle], ["conta", unit.billChange]]) {
    if (!section) continue;
    heading(section.titulo);
    paragraph(section.texto);
    section.notas.forEach(note => paragraph(note, 7));
    chart(id);
  }
  unit.insights.forEach(insight => {
    heading(insight.titulo);
    paragraph(insight.texto);
  });
  for (const id of ["pordia", "preco", "monthly", "monthly-cost", "cobertura", "disc",
    "daily", "hprofile", "hseries"]) chart(id);
  heading("Qualidade dos dados e limitações");
  unit.coverage.forEach(note => paragraph(note, 7));
  return doc.finish();
}
