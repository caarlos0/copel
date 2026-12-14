"""Turns the stored series into the report's findings, in pt-BR."""

import datetime

from .fmt import (dd_mm, dd_mm_yyyy, money, money_signed, next_month, num,
                  pct_signed, quartiles, to_date)

# "finish the cycle N% below the previous one" - the goal turned into a daily
# allowance by meta(). The CLI overrides it with META_REDUCAO_PCT from .env.
META_PCT = 10.0


def variacao_conta(monthly):
    """Split the change in the last invoice into a consumption effect and an
    effective-cost-per-kWh effect. The two add up to the total change."""
    hist = [m for m in monthly if m["cost"] and m["kwh"]]
    if len(hist) < 2:
        return None
    a, b = hist[-2], hist[-1]
    pa, pb = a["cost"] / a["kwh"], b["cost"] / b["kwh"]
    total = b["cost"] - a["cost"]
    ef_consumo = (b["kwh"] - a["kwh"]) * pa
    ef_preco = (pb - pa) * b["kwh"]
    dominante = "consumo" if abs(ef_consumo) >= abs(ef_preco) else "custo por kWh"
    texto = (
        f"A fatura de {b['label']} {'subiu' if total >= 0 else 'caiu'} "
        f"{money(abs(total))} ({pct_signed(total / a['cost'] * 100)}) em relação a {a['label']}. "
        f"O consumo ({pct_signed((b['kwh'] - a['kwh']) / a['kwh'] * 100)}, "
        f"{num(b['kwh'] - a['kwh'])} kWh) responde por {money_signed(ef_consumo)} e o custo "
        f"efetivo ({num(pb, 3)} R$/kWh, {pct_signed((pb - pa) / pa * 100)}) por {money_signed(ef_preco)} "
        f"— ou seja, o fator dominante foi o {dominante}."
    )
    notas = ["Custo efetivo = valor da fatura ÷ kWh do ciclo. Inclui impostos, "
             "bandeiras, encargos fixos e, com geração própria, os créditos "
             "compensados, portanto não é a tarifa."]
    if a["dias"] and b["dias"] and a["dias"] != b["dias"]:
        notas.append(
            f"Os ciclos têm durações diferentes ({a['dias']} e {b['dias']} dias). "
            f"Normalizado, o consumo foi de {num(a['kwhDia'], 1)} para "
            f"{num(b['kwhDia'], 1)} kWh/dia "
            f"({pct_signed((b['kwhDia'] - a['kwhDia']) / a['kwhDia'] * 100)})."
        )
    return {
        "titulo": f"Por que a conta mudou ({a['label']} → {b['label']})",
        "texto": texto, "notas": notas,
        "labels": ["Efeito consumo", "Efeito custo por kWh", "Variação total"],
        "valores": [round(ef_consumo, 2), round(ef_preco, 2), round(total, 2)],
        "destaque": (f"A conta {'subiu' if total >= 0 else 'caiu'} {money(abs(total))} "
                     f"de {a['label']} para {b['label']}, puxada principalmente "
                     f"pelo {dominante}."),
    }


def ano_anterior(monthly):
    """Same billing month, previous year, normalized to kWh/day."""
    atual = next((m for m in reversed(monthly) if m["kwhDia"]), None)
    if not atual:
        return None
    ant = next((m for m in monthly
                if m["ano"] == atual["ano"] - 1 and m["mes"] == atual["mes"] and m["kwhDia"]), None)
    if not ant:
        return None
    var = (atual["kwhDia"] - ant["kwhDia"]) / ant["kwhDia"] * 100
    texto = (f"No mesmo mês de {ant['ano']} o consumo foi de {num(ant['kwhDia'], 1)} kWh/dia "
             f"contra {num(atual['kwhDia'], 1)} kWh/dia agora ({pct_signed(var)}).")
    if ant["cost"] and atual["cost"]:
        pa, pb = ant["cost"] / ant["kwh"], atual["cost"] / atual["kwh"]
        texto += (f" O custo efetivo passou de {num(pa, 3)} para {num(pb, 3)} R$/kWh "
                  f"({pct_signed((pb - pa) / pa * 100)}).")
    return {"titulo": f"{atual['label']} contra o ano anterior", "texto": texto,
            "destaque": f"Contra {ant['label']}, o consumo diário está {pct_signed(var)}."}


def ciclo_atual(monthly, daily, as_of=None):
    """Project the open cycle from the days already measured."""
    as_of = as_of or datetime.date.today()
    fechado = next((m for m in reversed(monthly) if m["fim"]), None)
    if not fechado or not daily:
        return None
    inicio = to_date(fechado["fim"]) + datetime.timedelta(days=1)
    fim = next_month(to_date(fechado["fim"]))
    if not inicio <= as_of <= fim:
        return None
    dias_ciclo = (fim - inicio).days + 1
    no_ciclo = [d for d in daily if inicio <= to_date(d["data"]) <= as_of and d["kwh"] is not None]
    if not no_ciclo:
        return None
    ultimo = to_date(no_ciclo[-1]["data"])
    decorridos = (as_of - inicio).days + 1
    medido = sum(d["kwh"] for d in no_ciclo)
    media = medido / len(no_ciclo)
    sem_medicao = decorridos - len(no_ciclo)
    restantes = dias_ciclo - decorridos
    estimated_to_date = medido + media * sem_medicao
    projecao = estimated_to_date + media * restantes

    por_data = {d["data"]: d["kwh"] for d in no_ciclo}
    labels, real, proj = [], [], []
    acum, estimated_total = 0.0, 0.0
    for i in range(dias_ciclo):
        dia = inicio + datetime.timedelta(days=i)
        labels.append(dd_mm(dia.isoformat()))
        reading = por_data.get(dia.isoformat())
        if reading is not None:
            acum += reading
            real.append(round(acum, 1))
        else:
            real.append(None)
        estimated_total += reading if reading is not None else media
        proj.append(round(estimated_total, 1))

    texto = (f"Ciclo aberto de {dd_mm_yyyy(inicio.isoformat())} a {dd_mm_yyyy(fim.isoformat())} "
             f"({dias_ciclo} dias, fim estimado pela data de leitura anterior). "
             f"{num(medido)} kWh medidos em {len(no_ciclo)} dias "
             f"({num(media, 1)} kWh/dia), com leituras até {dd_mm_yyyy(ultimo.isoformat())}. "
             f"Após {dd_mm_yyyy(as_of.isoformat())}, restam {restantes} dias. "
             f"Mantido esse ritmo, o ciclo fecha em ≈{num(projecao)} kWh.")
    if fechado["kwh"]:
        var = (projecao - fechado["kwh"]) / fechado["kwh"] * 100
        texto += f" Isso é {pct_signed(var)} contra {fechado['label']} ({num(fechado['kwh'])} kWh)."
    notas = []
    if sem_medicao:
        notas.append(f"{sem_medicao} dia(s) até {dd_mm_yyyy(as_of.isoformat())} estão sem leitura. "
                     f"A linha tracejada usa a média nesses dias e nos dias futuros; "
                     f"a linha contínua soma apenas as leituras publicadas, sem preencher lacunas. "
                     f"Acumulado estimado até essa data: {num(estimated_to_date)} kWh.")
    precos = [m["preco"] for m in monthly if m["preco"] is not None][-3:]
    faixa = None
    faixa_txt = None
    if precos:
        lo, hi = min(precos), max(precos)
        faixa = [round(projecao * lo, 2), round(projecao * hi, 2)]
        faixa_txt = f"{money(faixa[0], 0)}–{num(faixa[1])}"
        notas.append(f"Estimativa grosseira de fatura: {faixa_txt}, "
                     f"aplicando o custo efetivo dos últimos {len(precos)} ciclos "
                     f"({num(lo, 3)}–{num(hi, 3)} R$/kWh). Não considera mudança de "
                     f"bandeira, reajuste, encargos ou créditos de geração.")
    cards = [
        {"label": "Medido no ciclo", "value": f"{num(medido)} kWh",
         "note": f"{len(no_ciclo)} de {decorridos} dias decorridos"},
        {"label": "Média diária", "value": f"{num(media, 1)} kWh/dia"},
        {"label": "Projeção do ciclo", "value": f"≈{num(projecao)} kWh",
         "note": f"{restantes} dias restantes"},
    ]
    if faixa:
        cards.append({"label": "Fatura estimada",
                      "value": "≈" + money(sum(faixa) / 2, 0)})
    destaque = (f"Projeção do ciclo atual: ≈{num(projecao)} kWh "
                f"({num(media, 1)} kWh/dia, {restantes} dias restantes).")
    if faixa_txt:
        destaque += f" Fatura estimada em {faixa_txt}."
    return {
        "titulo": "Ciclo atual", "texto": texto, "notas": notas, "cards": cards,
        "labels": labels, "real": real, "proj": proj,
        "inicio": inicio.isoformat(), "fim": fim.isoformat(), "dias": dias_ciclo,
        "asOf": as_of.isoformat(), "measuredThrough": ultimo.isoformat(),
        "medido": round(medido, 1), "media": round(media, 2), "restantes": restantes,
        "estimatedToDate": round(estimated_to_date, 1),
        "semMedicao": sem_medicao, "projecao": round(projecao, 1), "faixa": faixa,
        "base": fechado["kwh"], "baseLabel": fechado["label"],
        "destaque": destaque,
    }


def meta(ciclo, pct=None):
    """Turn the reduction goal (`pct`, default META_PCT) into a kWh/day
    allowance for the rest of the cycle."""
    if not ciclo or not ciclo["base"] or not ciclo["restantes"]:
        return None
    pct = META_PCT if pct is None else pct
    alvo = ciclo["base"] * (1 - pct / 100)
    consumido = ciclo["estimatedToDate"]
    cota = (alvo - consumido) / ciclo["restantes"]
    cota_empate = (ciclo["base"] - consumido) / ciclo["restantes"]
    alvo_txt = (f"Meta: fechar o ciclo {num(pct)}% abaixo de {ciclo['baseLabel']}, "
                f"ou seja, até {num(alvo)} kWh.")
    balance = (f"{num(consumido)} kWh "
               f"{'estimados' if ciclo['semMedicao'] else 'medidos'} "
               f"até {dd_mm_yyyy(ciclo['asOf'])}")
    if cota >= 0:
        texto = (f"{alvo_txt} Com {balance}, restam "
                 f"{num(alvo - consumido)} kWh para {ciclo['restantes']} dias: "
                 f"a partir de amanhã, no máximo {num(cota, 1)} kWh/dia, contra os {num(ciclo['media'], 1)} "
                 f"kWh/dia do ciclo até aqui.")
    else:
        texto = (f"{alvo_txt} Com {balance}, a meta já foi ultrapassada "
                 f"{'nesse cenário estimado' if ciclo['semMedicao'] else 'neste ciclo'}. ")
        texto += (f"Para pelo menos não passar de {ciclo['baseLabel']} "
                  f"({num(ciclo['base'])} kWh), o teto é {num(max(cota_empate, 0), 1)} kWh/dia "
                  f"nos {ciclo['restantes']} dias restantes.")
    allowance_label = "Cota estimada" if ciclo["semMedicao"] else "Cota"
    return {"titulo": "Meta e cota diária", "texto": texto,
            "cota": round(cota, 2), "alvo": round(alvo, 1),
            "destaque": (f"{allowance_label} para bater a meta: {num(cota, 1)} kWh/dia nos "
                         f"{ciclo['restantes']} dias após {dd_mm(ciclo['asOf'])}." if cota >= 0 else
                         f"O acumulado {'estimado' if ciclo['semMedicao'] else 'medido'} "
                         f"já supera a meta de -{num(pct)}%.")}


def tendencia(daily):
    """Last 7 measured days against the 7 before them, only if contiguous."""
    if len(daily) < 14:
        return None
    janela = daily[-14:]
    if (to_date(janela[-1]["data"]) - to_date(janela[0]["data"])).days != 13:
        return None
    ant = sum(d["kwh"] for d in janela[:7]) / 7
    ult = sum(d["kwh"] for d in janela[7:]) / 7
    if not ant:
        return None
    var = (ult - ant) / ant * 100
    return {
        "titulo": "Tendência recente",
        "texto": (f"Os últimos 7 dias medidos ({dd_mm(janela[7]['data'])} a "
                  f"{dd_mm(janela[-1]['data'])}) têm média de {num(ult, 1)} kWh/dia, contra "
                  f"{num(ant, 1)} kWh/dia nos 7 anteriores ({pct_signed(var)})."),
        "destaque": f"Os últimos 7 dias estão {pct_signed(var)} sobre os 7 anteriores "
                    f"({num(ant, 1)} → {num(ult, 1)} kWh/dia).",
    }


def dias_atipicos(daily):
    """Days above the upper IQR fence of the recent baseline."""
    if len(daily) < 10:
        return None, None
    vals = [d["kwh"] for d in daily]
    q1, med, q3 = quartiles(vals)
    limite = q3 + 1.5 * (q3 - q1)
    fora = [d for d in daily if d["kwh"] > limite]
    stats = {"mediana": round(med, 1), "limite": round(limite, 1)}
    if fora:
        itens = ", ".join(f"{dd_mm(d['data'])} ({num(d['kwh'])} kWh, "
                          f"{num(d['kwh'] - med)} acima da mediana)" for d in fora[-5:])
        texto = (f"Dia(s) acima da linha de base recente (mediana {num(med, 1)} kWh, "
                 f"limite {num(limite, 1)} kWh): {itens}. O dado mostra o excesso, "
                 f"não a causa — vale conferir o que rodou nesses dias.")
    else:
        texto = (f"Nenhum dia fora do padrão: a mediana é {num(med, 1)} kWh/dia e "
                 f"nenhum dia passou de {num(limite, 1)} kWh.")
    return {"titulo": "Dias atípicos", "texto": texto,
            "destaque": (f"{len(fora)} dia(s) atípico(s) no período medido."
                         if fora else None)}, stats


def perfil_semana(daily):
    fds = [d["kwh"] for d in daily if to_date(d["data"]).weekday() >= 5]
    uteis = [d["kwh"] for d in daily if to_date(d["data"]).weekday() < 5]
    if len(fds) < 4 or len(uteis) < 8:
        return None
    mf, mu = sum(fds) / len(fds), sum(uteis) / len(uteis)
    comparison = (f", {pct_signed((mf - mu) / mu * 100)}"
                  if mu else "; sem comparação percentual porque a média dos dias úteis é zero")
    return {
        "titulo": "Padrão semanal",
        "texto": (f"Fins de semana têm média de {num(mf, 1)} kWh/dia ({len(fds)} dias) contra "
                  f"{num(mu, 1)} kWh/dia nos dias úteis ({len(uteis)} dias)"
                  f"{comparison}. Com tão poucos dias, trate como "
                  f"indício e não como conclusão."),
    }


def custo_tendencia(monthly):
    ult = next((m for m in reversed(monthly) if m["preco"]), None)
    if not ult:
        return None
    ant = next((m for m in monthly if m["ano"] == ult["ano"] - 1
                and m["mes"] == ult["mes"] and m["preco"]), None)
    if not ant:
        return None
    var = (ult["preco"] - ant["preco"]) / ant["preco"] * 100
    return {
        "titulo": "Custo efetivo ao longo do tempo",
        "texto": (f"O custo efetivo saiu de {num(ant['preco'], 3)} R$/kWh em "
                  f"{ant['label']} para {num(ult['preco'], 3)} R$/kWh em {ult['label']} "
                  f"({pct_signed(var)} em 12 meses). Parte da variação da conta vem daí, "
                  f"e não do consumo. Com geração própria, isso inclui a variação dos "
                  f"créditos compensados, não só da tarifa."),
    }


def cobertura(daily, hsum, disc, incompletos, ciclos=(), as_of=None):
    hoje = as_of or datetime.date.today()
    itens = []
    if daily:
        ultimo = to_date(daily[-1]["data"])
        atraso = (hoje - ultimo).days
        buracos = (ultimo - to_date(daily[0]["data"])).days + 1 - len(daily)
        itens.append(f"Diário: {len(daily)} dias armazenados, último {dd_mm_yyyy(daily[-1]['data'])} "
                     f"({atraso} dia(s) de atraso)"
                     + (f", {buracos} dia(s) sem leitura no intervalo." if buracos else "."))
    else:
        itens.append("Diário: sem dados. Rode o sync.")
    if ciclos:
        c = ciclos[-1]
        perdido = (c["kwh_faturado"] or 0) - c["kwh_armazenado"]
        pct = perdido / c["kwh_faturado"] * 100 if c["kwh_faturado"] else 0
        itens.append(
            f"A Copel não publica leitura diária para todos os dias de um ciclo: no último "
            f"fechado ({c['mes']}) são {c['lidos']} dos {c['dias']} dias, "
            f"{num(c['kwh_armazenado'])} dos {num(c['kwh_faturado'])} kWh da fatura "
            f"({num(pct, 1)}% de fora)"
            + (f", e o mesmo vale para outros {len(ciclos) - 1} ciclos. " if len(ciclos) > 1
               else ". ")
            + "Para comparar ciclos entre si, use o gráfico mensal, que vem da fatura e "
              "está completo.")
    if hsum:
        ult_h = max(hsum)
        itens.append(f"Horário: {len(hsum)} dias armazenados, último {dd_mm_yyyy(ult_h)} "
                     f"({(hoje - to_date(ult_h)).days} dia(s) de atraso)"
                     + (f"; {incompletos} dia(s) com o feed cortado antes das 23h, "
                        f"com as horas faltantes tratadas como sem leitura." if incompletos else "."))
    else:
        itens.append("Horário: sem dados — nem todo medidor publica essa série.")
    if disc:
        raz = [d["hourly"] / d["daily"] for d in disc
               if d["daily"] and d["hourly"] < d["daily"] - 0.02]
        if raz:
            itens.append(
                f"Em {len(raz)} dias completos com as duas séries, o somatório horário dá "
                f"apenas ~{num(sum(raz) / len(raz) * 100)}% do total diário. O feed horário "
                f"pode cobrir só parte da instalação (por exemplo, uma das fases): use-o para "
                f"ver o formato do consumo, não para medir kWh, estimar consumo de base ou "
                f"atribuir gasto a aparelhos.")
    itens.append("Os kWh são a energia que o medidor registra vindo da rede. Com geração "
                 "própria (GD), o que é gerado e consumido na hora não aparece, e os créditos "
                 "da energia injetada reduzem a fatura sem que a tarifa mude.")
    return itens
