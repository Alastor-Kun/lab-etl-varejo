#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Recalcula TODOS os números citados no Relatório de Diagnóstico (Entrega 1).

Uso (dentro do contêiner de trabalho, onde ./dados já foi gerado):

    docker compose exec etl python diagnostico_numeros.py            # lê /dados
    python diagnostico_numeros.py --dados ./dados                    # fora do Docker

Depende só de pandas e numpy. Não toca nos bancos: lê os mesmos arquivos que o
serviço `seed` carrega (dados/_carga/*.csv, atendimentos_sac.csv e
avaliacoes_marketplace.json). Grava diagnostico_numeros.json ao lado do script.

Se algum número do PDF entregue divergir da saída deste script na sua máquina,
vale o script: ele é a evidência, e o relatório deve ser corrigido.
"""
import argparse
import json
import os
import re
import unicodedata

import numpy as np
import pandas as pd

ap = argparse.ArgumentParser()
ap.add_argument("--dados", default=os.environ.get("DIR_DADOS", "/dados"))
ap.add_argument("--saida", default="diagnostico_numeros.json")
args = ap.parse_args()
D = args.dados
R = {}                      # resultados (vai para o JSON)


def sec(t):
    print("\n" + "=" * 78 + "\n" + t + "\n" + "=" * 78)


def reg(chave, valor):
    R[chave] = valor
    print(f"  {chave}: {valor}")


def pct(a, b):
    return round(100 * a / b, 2) if b else None


# --------------------------------------------------------------------------
# leitura (encodings conforme o enunciado)
# --------------------------------------------------------------------------
def L(p, **k):
    return pd.read_csv(f"{D}/_carga/{p}", encoding="latin-1", keep_default_na=False, na_values=[""], **k)


def U(p, **k):
    return pd.read_csv(f"{D}/_carga/{p}", encoding="utf-8", keep_default_na=False, na_values=[""], **k)


cli_l, prod_l = L("legado_clientes.csv", dtype=str), L("legado_produtos.csv", dtype=str)
ped_l, it_l = L("legado_pedidos.csv"), L("legado_itens.csv")
cli_e, prod_e = U("ecom_customer.csv", dtype=str), U("ecom_product.csv", dtype=str)
ped_e, it_e, cat_e = U("ecom_orders.csv"), U("ecom_order_item.csv"), U("ecom_category.csv")
sac = pd.read_csv(f"{D}/atendimentos_sac.csv", sep=";", encoding="latin-1", dtype=str,
                  keep_default_na=False, na_values=[""])
rows = [json.loads(l) for l in open(f"{D}/avaliacoes_marketplace.json", encoding="utf-8")]


def dig(s):
    return None if pd.isna(s) else re.sub(r"\D", "", s)


def cpf_valido(c):
    if c is None or (isinstance(c, float) and np.isnan(c)):
        return False
    if len(c) != 11 or c == c[0] * 11:
        return False
    for n in (9, 10):
        s = sum(int(c[i]) * (n + 1 - i) for i in range(n))
        if (s * 10 % 11) % 10 != int(c[n]):
            return False
    return True


def nn(s):
    if pd.isna(s):
        return None
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().upper()
    return re.sub(r"\s+", " ", s).strip()


# --------------------------------------------------------------------------
sec("1. VOLUMES")
vol = {"erp": len(cli_l) + len(prod_l) + len(ped_l) + len(it_l),
       "ecom": len(cli_e) + len(prod_e) + len(ped_e) + len(it_e),
       "sac": len(sac), "avaliacoes": len(rows)}
for k, v in vol.items():
    reg(f"volume_{k}", v)
reg("volume_total", sum(vol.values()))
reg("clientes_erp", len(cli_l)); reg("clientes_ecom", len(cli_e))
reg("pedidos_erp", len(ped_l)); reg("pedidos_ecom", len(ped_e))
reg("itens_erp", len(it_l)); reg("itens_ecom", len(it_e))

# --------------------------------------------------------------------------
sec("2. CHAVES DE JUNÇÃO — CPF")
cli_l["cpf_n"], cli_e["cpf_n"] = cli_l.CPF.map(dig), cli_e.tax_id.map(dig)


def fmt(s):
    if pd.isna(s):
        return "ausente"
    return "com máscara" if ("." in s or "-" in s) else "somente dígitos"


reg("erp_cpf_formatos", cli_l.CPF.map(fmt).value_counts().to_dict())
reg("ecom_cpf_formatos", cli_e.tax_id.map(fmt).value_counts().to_dict())
for nome, df in (("erp", cli_l), ("ecom", cli_e)):
    pres = int(df.cpf_n.notna().sum())
    inval = pres - int(df.cpf_n.map(cpf_valido).sum())
    reg(f"{nome}_cpf_presentes", pres)
    reg(f"{nome}_cpf_presentes_pct", pct(pres, len(df)))
    reg(f"{nome}_cpf_invalidos_dv", inval)
    reg(f"{nome}_cpf_invalidos_pct_dos_presentes", pct(inval, pres))
    d = df.dropna(subset=["cpf_n"])
    reg(f"{nome}_cpf_distintos", int(d.cpf_n.nunique()))
    reg(f"{nome}_cpfs_em_mais_de_um_cadastro", int((d.cpf_n.value_counts() > 1).sum()))
a, b = set(cli_l.cpf_n.dropna()), set(cli_e.cpf_n.dropna())
inter = a & b
reg("cpf_intersecao_erp_ecom", len(inter))
reg("cpf_intersecao_com_dv_invalido", len([c for c in inter if not cpf_valido(c)]))
m = cli_l.dropna(subset=["cpf_n"]).merge(cli_e.dropna(subset=["cpf_n"]), on="cpf_n", suffixes=("_l", "_e"))
reg("pares_cpf_total", len(m))
reg("pares_cpf_mesmo_nome_normalizado", int((m.NOME.map(nn) == m.full_name.map(nn)).sum()))

sec("2b. ERP — duplicidade interna e chave alternativa (nome|cidade|UF)")
reg("erp_emails_repetidos(cadastros_extra)", len(cli_l) - cli_l.EMAIL.nunique())
dupe = cli_l[cli_l.EMAIL.duplicated(keep=False)]
g = dupe.groupby("EMAIL").CPF.apply(lambda s: s.notna().sum())
reg("erp_pares_duplicados_cpf_detecta(2 CPFs presentes)", int((g == 2).sum()))
reg("erp_pares_duplicados_so_um_cpf", int((g == 1).sum()))
reg("erp_pares_duplicados_nenhum_cpf", int((g == 0).sum()))
cli_l["k"] = cli_l.NOME.map(nn) + "|" + cli_l.CIDADE.map(nn).fillna("") + "|" + cli_l.UF.fillna("")
cli_e["k"] = cli_e.full_name.map(nn) + "|" + cli_e.city.map(nn).fillna("") + "|" + cli_e.state.fillna("")
ka, kb = cli_l.k.value_counts(), cli_e.k.value_counts()
comum = set(cli_l.k) & set(cli_e.k)
reg("chave_nome_cidade_uf_em_comum", len(comum))
unic = [k for k in comum if ka[k] == 1 and kb[k] == 1]
reg("chave_nome_cidade_uf_unica_nos_dois_lados", len(unic))
j = cli_l[cli_l.k.isin(unic)].set_index("k")[["cpf_n"]].join(
    cli_e[cli_e.k.isin(unic)].set_index("k")[["cpf_n"]], lsuffix="_l", rsuffix="_e").dropna()
reg("chave_nome: pares com CPF dos dois lados", len(j))
reg("chave_nome: desses, CPF igual", int((j.cpf_n_l == j.cpf_n_e).sum()))
reg("chave_nome: desses, CPF diferente", int((j.cpf_n_l != j.cpf_n_e).sum()))
reg("emails_em_comum_erp_ecom", len(set(cli_l.EMAIL.dropna().str.lower()) & set(cli_e.email.dropna().str.lower())))

sec("2c. INTEGRIDADE REFERENCIAL")
reg("erp_itens_orfaos(ID_PEDIDO inexistente)", int((~it_l.ID_PEDIDO.isin(set(ped_l.ID_PEDIDO))).sum()))
reg("erp_pedidos_orfaos_distintos", int(it_l[~it_l.ID_PEDIDO.isin(set(ped_l.ID_PEDIDO))].ID_PEDIDO.nunique()))
reg("ecom_itens_orfaos(order_id inexistente)", int((~it_e.order_id.isin(set(ped_e.order_id))).sum()))
reg("ecom_pedidos_orfaos_distintos", int(it_e[~it_e.order_id.isin(set(ped_e.order_id))].order_id.nunique()))
reg("erp_pedidos_cliente_inexistente", int((~ped_l.ID_CLIENTE.isin(set(cli_l.ID_CLIENTE.astype(int)))).sum()))
reg("clientes_sem_pedido_erp", int((~cli_l.ID_CLIENTE.astype(int).isin(set(ped_l.ID_CLIENTE))).sum()))
reg("clientes_sem_pedido_ecom", int((~cli_e.customer_id.astype(int).isin(set(ped_e.customer_id))).sum()))

sec("2d. SAC → pedido")
sac["id"] = pd.to_numeric(sac.id_pedido_origem)
sac["cpf_n"] = sac.cpf_cliente.map(dig)
pl_ids, pe_ids = set(ped_l.ID_PEDIDO), set(ped_e.order_id)
leg, eco = sac[sac.origem_sistema == "LEGADO"], sac[sac.origem_sistema == "ECOM"]
reg("sac_LEGADO_linhas", len(leg)); reg("sac_ECOM_linhas", len(eco))
reg("sac_LEGADO_resolve_no_erp", int(leg.id.isin(pl_ids).sum()))
reg("sac_ECOM_resolve_no_ecom", int(eco.id.isin(pe_ids).sum()))
reg("sac_ECOM_id_tambem_existe_no_erp(colisao)", int(eco.id.isin(pl_ids).sum()))
reg("sac_LEGADO_id_tambem_existe_no_ecom(colisao)", int(leg.id.isin(pe_ids).sum()))
cpf_ped_l = ped_l.merge(cli_l.assign(ID_CLIENTE=cli_l.ID_CLIENTE.astype(int))[["ID_CLIENTE", "cpf_n"]], on="ID_CLIENTE") \
    .drop_duplicates("ID_PEDIDO").set_index("ID_PEDIDO").cpf_n
cpf_ped_e = ped_e.merge(cli_e.assign(customer_id=cli_e.customer_id.astype(int))[["customer_id", "cpf_n"]], on="customer_id") \
    .drop_duplicates("order_id").set_index("order_id").cpf_n
x = pd.concat([leg.assign(cp=leg.id.map(cpf_ped_l)), eco.assign(cp=eco.id.map(cpf_ped_e))]).dropna(subset=["cpf_n", "cp"])
reg("sac_ambos_cpfs_presentes", len(x))
reg("sac_cpf_igual_ao_do_cliente_do_pedido", int((x.cpf_n == x.cp).sum()))
sac["ab"] = pd.to_datetime(sac.data_abertura, format="%d/%m/%Y")
dpl = ped_l.set_index("ID_PEDIDO").DT_PEDIDO.pipe(pd.to_datetime)
dpe = ped_e.set_index("order_id").placed_at.str[:19].pipe(pd.to_datetime)
sac["dped"] = pd.to_datetime(np.where(sac.origem_sistema == "LEGADO", sac.id.map(dpl), sac.id.map(dpe)))
dd = (sac.ab.dt.normalize() - sac.dped.dt.normalize()).dt.days
reg("sac_aberto_antes_do_pedido", int((dd < 0).sum()))
reg("sac_aberto_antes_do_pedido_pct", pct(int((dd < 0).sum()), len(sac)))

sec("2e. Avaliações → pedido e produto")
av = pd.DataFrame([{"ref": o["order"]["ref"], "ch": o["order"]["channel"], "sku": o["product"]["sku"],
                    "sub": o["submitted_at"]} for o in rows])
av["sis"], av["id"] = av.ref.str.split("-").str[0], av.ref.str.split("-").str[1].astype(int)
reg("aval_prefixos", av.sis.value_counts().to_dict())
reg("aval_ref_resolve", int(((av.sis == "LEG") & av.id.isin(pl_ids)).sum() + ((av.sis == "ECOM") & av.id.isin(pe_ids)).sum()))
reg("aval_sku_existe_no_catalogo_ecom", int(av.sku.isin(set(prod_e.sku)).sum()))
reg("aval_LEG_sku_existe", int(av[av.sis == "LEG"].sku.isin(set(prod_e.sku)).sum()))
ie = it_e.merge(prod_e.assign(product_id=prod_e.product_id.astype(int))[["product_id", "sku"]], on="product_id")
ke = set(zip(ie.order_id, ie.sku))
ex = av[(av.sis == "ECOM") & av.id.isin(pe_ids)]
reg("aval_ECOM_sku_esta_nos_itens_do_pedido", int(sum((i, s) in ke for i, s in zip(ex.id, ex.sku))))
reg("aval_ECOM_canal_real_do_pedido", ex.id.map(ped_e.set_index("order_id").channel).value_counts().to_dict())
reg("aval_ECOM_pedido_cancelado_ou_recusado", int(ex.id.map(ped_e.set_index("order_id").status).isin(["canceled", "payment_declined"]).sum()))
av["dped"] = pd.to_datetime(np.where(av.sis == "ECOM", av.id.map(dpe), av.id.map(dpl)))
dv = (pd.to_datetime(av["sub"].str[:19]) - av.dped).dt.days
reg("aval_antes_do_pedido", int((dv < 0).sum())); reg("aval_antes_do_pedido_pct", pct(int((dv < 0).sum()), len(av)))

# --------------------------------------------------------------------------
sec("3. CASO B — O QUE É 'VALOR TOTAL' (reconciliação com a soma dos itens)")


def recon(ped, it, pk, tot, fr, q, p, d, nome, sentinela=None):
    it = it.copy()
    if sentinela is not None:
        it[d] = it[d].where(it[d] != sentinela, 0)
    it["bruto"], it["liq"] = it[q] * it[p], it[q] * it[p] - it[d]
    s = it.groupby(pk).agg(bruto=("bruto", "sum"), liq=("liq", "sum"))
    m = ped.merge(s, left_on=pk, right_index=True)
    out = {}
    for rot, e in (("itens_brutos", m.bruto), ("itens_menos_desc", m.liq),
                   ("itens_brutos_mais_frete", m.bruto + m[fr]), ("itens_menos_desc_mais_frete", m.liq + m[fr])):
        out[rot] = int((np.abs(m[tot] - e) <= 0.011).sum())
    reg(f"{nome}_pedidos_comparados", len(m))
    for rot, v in out.items():
        reg(f"{nome}_total_bate_com[{rot}]", f"{v} ({pct(v, len(m))}%)")
    return m


recon(ped_l, it_l, "ID_PEDIDO", "VALOR_TOTAL", "VALOR_FRETE", "QTD", "VL_UNITARIO", "VL_DESCONTO", "erp")
recon(ped_e, it_e, "order_id", "total_amount", "freight_amount", "quantity", "unit_price", "discount", "ecom")
reg("erp_itens_VL_DESCONTO_igual_menos1", int((it_l.VL_DESCONTO == -1).sum()))
reg("erp_pedidos_com_desconto_menos1", int(it_l[it_l.VL_DESCONTO == -1].ID_PEDIDO.nunique()))
recon(ped_l, it_l, "ID_PEDIDO", "VALOR_TOTAL", "VALOR_FRETE", "QTD", "VL_UNITARIO", "VL_DESCONTO", "erp_sem_sentinela", sentinela=-1)
reg("erp_frete_negativo", int((ped_l.VALOR_FRETE < 0).sum())); reg("ecom_frete_negativo", int((ped_e.freight_amount < 0).sum()))
reg("erp_frete_zero", int((ped_l.VALOR_FRETE == 0).sum())); reg("ecom_frete_zero", int((ped_e.freight_amount == 0).sum()))

sec("3. CASO C — STATUS")
reg("erp_status", ped_l.STATUS.value_counts().to_dict())
reg("ecom_status", ped_e.status.value_counts().to_dict())
reg("erp_cancelado_pct", pct(int((ped_l.STATUS == "CANCELADO").sum()), len(ped_l)))
reg("ecom_cancel_ou_recusa_pct", pct(int(ped_e.status.isin(["canceled", "payment_declined"]).sum()), len(ped_e)))
reg("erp_canal", ped_l.CANAL.value_counts().to_dict()); reg("ecom_canal", ped_e.channel.value_counts().to_dict())
reg("erp_entrega_nula_igual_nao_entregue", bool((ped_l.DT_ENTREGA.isna() == (ped_l.STATUS != "ENTREGUE")).all()))
reg("ecom_entrega_nula_igual_nao_entregue", bool((ped_e.delivered_at.isna() == (ped_e.status != "delivered")).all()))

sec("3. CASO A — IDENTIDADE DO CLIENTE (impacto na unidade de análise)")
cli_l["id"], cli_e["id"] = cli_l.ID_CLIENTE.astype(int), cli_e.customer_id.astype(int)
CORTE, FIM = pd.Timestamp("2025-06-30"), pd.Timestamp("2025-09-28")
P = pd.concat([
    ped_l.assign(sis="L", cid=ped_l.ID_CLIENTE.astype(int), dt=pd.to_datetime(ped_l.DT_PEDIDO).dt.normalize(),
                 cancel=ped_l.STATUS.eq("CANCELADO"))[["sis", "cid", "dt", "cancel"]],
    ped_e.assign(sis="E", cid=ped_e.customer_id.astype(int), dt=pd.to_datetime(ped_e.placed_at.str[:19]).dt.normalize(),
                 cancel=ped_e.status.isin(["canceled", "payment_declined"]))[["sis", "cid", "dt", "cancel"]]],
    ignore_index=True)


def componentes(usar_cpf=True, so_valido=False, email_erp=False):
    nodes = {("L", i): k for k, i in enumerate(cli_l.id)}
    off = len(nodes)
    nodes.update({("E", i): off + k for k, i in enumerate(cli_e.id)})
    par = list(range(len(nodes)))

    def f(x):
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x

    def uni(a, b):
        ra, rb = f(a), f(b)
        if ra != rb:
            par[rb] = ra

    if usar_cpf:
        allc = pd.concat([cli_l.assign(sis="L")[["sis", "id", "cpf_n"]], cli_e.assign(sis="E")[["sis", "id", "cpf_n"]]]).dropna(subset=["cpf_n"])
        if so_valido:
            allc = allc[allc.cpf_n.map(cpf_valido)]
        for _, gr in allc.groupby("cpf_n"):
            if len(gr) > 1:
                ks = [nodes[(s, i)] for s, i in zip(gr.sis, gr.id)]
                for k in ks[1:]:
                    uni(ks[0], k)
    if email_erp:
        for _, gr in cli_l.groupby("EMAIL"):
            if len(gr) > 1:
                ks = [nodes[("L", i)] for i in gr.id]
                for k in ks[1:]:
                    uni(ks[0], k)
    return {n: f(k) for n, k in nodes.items()}


def avalia(comp, excl=False):
    Q = P[~P.cancel] if excl else P
    Q = Q.assign(u=[comp[(s, c)] for s, c in zip(Q.sis, Q.cid)])
    hist = Q[Q.dt <= CORTE].groupby("u").size()
    alvo = Q[(Q.dt > CORTE) & (Q.dt <= FIM)].groupby("u").size()
    return len(hist), int(hist.index.isin(alvo.index).sum())


comps = {}
for nome, kw in (("R0_sem_unificar", dict(usar_cpf=False)), ("R1_cpf_so_valido", dict(so_valido=True)),
                 ("R2_cpf_qualquer", dict()), ("R3_cpf_mais_email_erp", dict(email_erp=True))):
    comp = componentes(**kw)
    comps[nome] = comp
    reg(f"{nome}_linhas_dim_cliente(pessoas_distintas)", len(set(comp.values())))
    n, p = avalia(comp); n2, p2 = avalia(comp, True)
    reg(f"{nome}", {"unidades_com_compra_ate_corte": n, "recompraram": p, "taxa_pct": pct(p, n),
                    "sem_cancel_unidades": n2, "sem_cancel_recompraram": p2, "sem_cancel_taxa_pct": pct(p2, n2)})
    if nome == "R3_cpf_mais_email_erp":
        comp_f = comp
dup = cli_l[cli_l.EMAIL.duplicated(keep=False)].groupby("EMAIL").id.apply(list)
com = set(ped_l.ID_CLIENTE)
reg("erp_pares_duplicados_com_pedidos_nas_duas_contas", sum(1 for ids in dup if all(i in com for i in ids)))
cu_l = pd.Series({i: componentes_ for i, componentes_ in ((i, comp_f[("L", i)]) for i in cli_l.id)})
cu_e = pd.Series({i: componentes_ for i, componentes_ in ((i, comp_f[("E", i)]) for i in cli_e.id)})
reg("pessoas_com_pedido_nos_dois_sistemas(R3)",
    len(set(ped_l.ID_CLIENTE.astype(int).map(cu_l)) & set(ped_e.customer_id.astype(int).map(cu_e))))

sec("3. CASOS RESERVA — categoria, fuso, cadastro")
reg("erp_categoria_distintas", int(prod_l.CATEGORIA.nunique())); reg("erp_categoria_nula", int(prod_l.CATEGORIA.isna().sum()))
reg("erp_categoria_normalizada_distintas", int(prod_l.CATEGORIA.map(nn).nunique()))
reg("erp_categoria_OUTROS_DIVERSOS", int(prod_l.CATEGORIA.isin(["OUTROS", "DIVERSOS"]).sum()))
reg("erp_categoria_informatica_e_games", int((prod_l.CATEGORIA == "informatica e games").sum()))
reg("ecom_taxonomia_nos", len(cat_e)); reg("ecom_taxonomia_raizes", int(cat_e.parent_id.isna().sum()))
loc = pd.to_datetime(ped_e.placed_at.str[:19])
reg("ecom_placed_at_todos_com_offset_-03", bool(ped_e.placed_at.str.endswith("-03").all()))
reg("ecom_pedidos_21h_a_23h59_locais", int((loc.dt.hour >= 21).sum()))
reg("ecom_pedidos_21h_a_23h59_pct", pct(int((loc.dt.hour >= 21).sum()), len(loc)))
d30 = loc.dt.date == pd.Timestamp("2025-06-30").date()
reg("ecom_pedidos_em_30_06_2025", int(d30.sum())); reg("ecom_pedidos_30_06_apos_21h", int((d30 & (loc.dt.hour >= 21)).sum()))
reg("erp_pedidos_em_30_06_2025", int((pd.to_datetime(ped_l.DT_PEDIDO).dt.date == pd.Timestamp("2025-06-30").date()).sum()))
reg("erp_entrega_antes_do_pedido", int((pd.to_datetime(ped_l.DT_ENTREGA) < pd.to_datetime(ped_l.DT_PEDIDO)).sum()))
reg("ecom_entrega_antes_do_pedido", int((pd.to_datetime(ped_e.delivered_at.str[:19]) < loc).sum()))
pm = ped_l.groupby("ID_CLIENTE").DT_PEDIDO.min().pipe(pd.to_datetime)
cad = pd.to_datetime(cli_l.set_index(cli_l.ID_CLIENTE.astype(int)).DT_CADASTRO)
jj = pd.concat([pm.rename("p"), cad.rename("c")], axis=1).dropna()
reg("erp_cadastro_posterior_ao_1o_pedido", f"{int((jj.c > jj.p.dt.normalize()).sum())} de {len(jj)}")
pme = ped_e.groupby("customer_id").placed_at.min().str[:19].pipe(pd.to_datetime)
cade = pd.to_datetime(cli_e.set_index(cli_e.customer_id.astype(int)).created_at.str[:19])
jj = pd.concat([pme.rename("p"), cade.rename("c")], axis=1).dropna()
reg("ecom_cadastro_posterior_ao_1o_pedido", f"{int((jj.c > jj.p.dt.normalize()).sum())} de {len(jj)}")

# --------------------------------------------------------------------------
sec("5. ANOMALIAS DENTRO DE CADA FONTE")
reg("sac_linhas_identicas_repetidas", int(sac.duplicated().sum()))
reg("sac_nota_0", int((sac.nota_satisfacao == "0").sum())); reg("sac_nota_nula", int(sac.nota_satisfacao.isna().sum()))
reg("sac_motivo_com_quebra_de_linha", int(sac.motivo.fillna("").str.contains("\n").sum()))
reg("sac_motivos_distintos", int(sac.motivo.nunique()))
reg("sac_motivos_normalizados", int(sac.motivo.dropna().str.lower().str.strip().str.replace(r"\s+", " ", regex=True).nunique()))
reg("sac_canal_grafias", int(sac.canal.nunique())); reg("sac_canal_normalizado", int(sac.canal.str.upper().nunique()))
reg("sac_cpf_formatos", sac.cpf_cliente.map(lambda s: "com máscara" if "." in s else "dígitos").value_counts().to_dict())
t = pd.to_numeric(sac.tempo_resolucao_horas.str.replace(",", "."), errors="coerce")
reg("sac_tempo_resolucao_negativo", int((t < 0).sum())); reg("sac_sem_data_fechamento", int(sac.data_fechamento.isna().sum()))
from collections import Counter
ks, tr = Counter(), Counter()
fuso = Counter()
for o in rows:
    ks.update(o.keys()); tr[type(o.get("rating")).__name__ if "rating" in o else "ausente"] += 1
    fuso["com" if re.search(r"(Z|[+-]\d{2}:\d{2})$", o["submitted_at"]) else "sem"] += 1
reg("aval_presenca_chaves_pct", {k: round(100 * v / len(rows), 1) for k, v in ks.items()})
reg("aval_rating_tipos", dict(tr)); reg("aval_submitted_at_fuso", dict(fuso))
reg("erp_nome_100pct_caixa_alta", bool(cli_l.NOME.str.isupper().all()))
for p in ("legado_clientes.csv", "legado_produtos.csv"):
    try:
        open(f"{D}/_carga/{p}", "rb").read().decode("utf-8"); ok = True
    except UnicodeDecodeError:
        ok = False
    reg(f"{p}_decodifica_como_utf8", ok)


sec("6. MEDIDAS DE APOIO AO GRÃO, AO CORTE E À SOBREPOSIÇÃO ENTRE SISTEMAS")
reg("erp_frete_medio", round(float(ped_l.VALOR_FRETE.mean()), 2)); reg("ecom_frete_medio", round(float(ped_e.freight_amount.mean()), 2))
reg("sac_protocolos_distintos", int(sac.protocolo.nunique()))
reg("aval_review_ids_distintos", len({o["review_id"] for o in rows}))
reg("aval_refs_de_pedido_com_mais_de_uma_avaliacao", int((av.ref.value_counts() > 1).sum()))
reg("itens_erp_validos(com_pedido)", int(it_l.ID_PEDIDO.isin(pl_ids).sum()))
reg("itens_ecom_validos(com_pedido)", int(it_e.order_id.isin(pe_ids).sum()))
ped_l_dt = pd.to_datetime(ped_l.DT_PEDIDO).dt.normalize()
reg("erp_pedidos_apos_corte", int((ped_l_dt > CORTE).sum())); reg("erp_pedidos_apos_corte_pct", pct(int((ped_l_dt > CORTE).sum()), len(ped_l)))
loc_d = loc.dt.normalize()
reg("ecom_pedidos_apos_corte", int((loc_d > CORTE).sum())); reg("ecom_pedidos_apos_corte_pct", pct(int((loc_d > CORTE).sum()), len(ped_e)))
reg("sac_aberturas_apos_corte", int((sac.ab > CORTE).sum())); reg("sac_aberturas_apos_corte_pct", pct(int((sac.ab > CORTE).sum()), len(sac)))
reg("aval_apos_corte", int((pd.to_datetime(av["sub"].str[:19]) > CORTE + pd.Timedelta(days=1)).sum()))
# o mesmo pedido existe nos dois sistemas? (ERP canal SITE x e-commerce), mesma pessoa (R2) e mesmo dia
cl_l = pd.Series({i: comps["R2_cpf_qualquer"][("L", i)] for i in cli_l.id})
cl_e = pd.Series({i: comps["R2_cpf_qualquer"][("E", i)] for i in cli_e.id})
Lp = ped_l.assign(u=ped_l.ID_CLIENTE.astype(int).map(cl_l), dt=ped_l_dt, val=ped_l.VALOR_TOTAL)
Ep = ped_e.assign(u=ped_e.customer_id.astype(int).map(cl_e), dt=loc_d, val=ped_e.total_amount)
jx = Lp[["u", "dt", "val"]].merge(Ep[["u", "dt", "val"]], on=["u", "dt"])
reg("pares_pedido_erp_x_ecom_mesma_pessoa_mesmo_dia", len(jx))
reg("pares_com_valor_identico", int((np.abs(jx.val_x - jx.val_y) < 0.011).sum()))
reg("erp_pedidos_canal_SITE", int((ped_l.CANAL == "SITE").sum()))

with open(args.saida, "w", encoding="utf-8") as f:
    json.dump(R, f, ensure_ascii=False, indent=1, default=str)
print(f"\n>> {len(R)} medidas gravadas em {args.saida}")