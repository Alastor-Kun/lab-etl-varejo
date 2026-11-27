#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Diagnóstico complementar da Semana 1 (somente leitura)."""

import json
import re
import unicodedata
from collections import Counter

import pandas as pd
from sqlalchemy import text

from config import ARQ_AVALIACOES, ARQ_SAC, eng_mysql, eng_origem


def sec(t):
    print("\n" + "=" * 78)
    print(t)
    print("=" * 78)


def norm_digitos(s):
    if pd.isna(s):
        return ""
    return re.sub(r"\D", "", str(s))


def cpf_dv_valido(cpf):
    if not cpf or len(cpf) != 11 or cpf == cpf[0] * 11:
        return False
    for pos in (9, 10):
        soma = sum(int(cpf[i]) * (pos + 1 - i) for i in range(pos))
        dig = (soma * 10) % 11
        dig = 0 if dig == 10 else dig
        if dig != int(cpf[pos]):
            return False
    return True


def norm_texto(s):
    if pd.isna(s):
        return ""
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", s.strip().upper())


def norm_tel(s):
    d = norm_digitos(s)
    if len(d) == 13 and d.startswith("55"):
        d = d[2:]
    return d


eng_my = eng_mysql()
eng_pg = eng_origem()

# ============================================================================
# 1. VOLUMETRIA EXATA E INTEGRIDADE REFERENCIAL (SEM LIMIT 200K)
# ============================================================================
sec("1. VOLUMETRIA EXATA E INTEGRIDADE REFERENCIAL")
with eng_my.connect() as cx:
    for tb in ["CLIENTES", "PRODUTOS", "PEDIDOS", "ITENS_PEDIDO"]:
        n = cx.execute(text(f"SELECT COUNT(*) FROM {tb}")).scalar()
        print(f"MySQL.{tb:15s}: {n:>10,d}")

    q_orf_my = """
    SELECT
      (SELECT COUNT(*) FROM PEDIDOS p LEFT JOIN CLIENTES c ON c.ID_CLIENTE = p.ID_CLIENTE WHERE c.ID_CLIENTE IS NULL) AS ped_cli_orfao,
      (SELECT COUNT(*) FROM ITENS_PEDIDO i LEFT JOIN PEDIDOS p ON p.ID_PEDIDO = i.ID_PEDIDO WHERE p.ID_PEDIDO IS NULL) AS item_ped_orfao,
      (SELECT COUNT(*) FROM ITENS_PEDIDO i LEFT JOIN PRODUTOS pr ON pr.ID_PRODUTO = i.ID_PRODUTO WHERE pr.ID_PRODUTO IS NULL) AS item_prod_orfao,
      (SELECT COUNT(*) FROM PEDIDOS p LEFT JOIN (SELECT DISTINCT ID_PEDIDO FROM ITENS_PEDIDO) i ON i.ID_PEDIDO = p.ID_PEDIDO WHERE i.ID_PEDIDO IS NULL) AS ped_sem_item
    """
    print("\nOrfaos MySQL:")
    print(pd.read_sql(text(q_orf_my), cx).to_string(index=False))

with eng_pg.connect() as cx:
    for tb in ["category", "customer", "product", "orders", "order_item"]:
        n = cx.execute(text(f"SELECT COUNT(*) FROM shop.{tb}")).scalar()
        print(f"PG.shop.{tb:13s}: {n:>10,d}")

    q_orf_pg = """
    SELECT
      (SELECT COUNT(*) FROM shop.orders o LEFT JOIN shop.customer c ON c.customer_id = o.customer_id WHERE c.customer_id IS NULL) AS ord_cli_orfao,
      (SELECT COUNT(*) FROM shop.order_item i LEFT JOIN shop.orders o ON o.order_id = i.order_id WHERE o.order_id IS NULL) AS item_ord_orfao,
      (SELECT COUNT(*) FROM shop.order_item i LEFT JOIN shop.product pr ON pr.product_id = i.product_id WHERE pr.product_id IS NULL) AS item_prod_orfao,
      (SELECT COUNT(*) FROM shop.orders o LEFT JOIN (SELECT DISTINCT order_id FROM shop.order_item) i ON i.order_id = o.order_id WHERE i.order_id IS NULL) AS ord_sem_item
    """
    print("\nOrfaos PostgreSQL:")
    print(pd.read_sql(text(q_orf_pg), cx).to_string(index=False))

# ============================================================================
# 2. ITEM (c) — RECONCILIACAO FINANCEIRA: VALOR_TOTAL vs total_amount
# ============================================================================
sec("2. RECONCILIACAO FINANCEIRA (ITEM c)")
q_rec_my = """
WITH itens AS (
  SELECT ID_PEDIDO,
         COUNT(*) AS n_itens,
         SUM(QTD * VL_UNITARIO) AS bruto,
         SUM(CASE WHEN VL_DESCONTO > 0 THEN VL_DESCONTO ELSE 0 END) AS desc_pos,
         SUM(VL_DESCONTO) AS desc_raw,
         SUM(CASE WHEN VL_DESCONTO > 0 THEN QTD * VL_DESCONTO ELSE 0 END) AS desc_por_qtd,
         SUM(CASE WHEN VL_DESCONTO < 0 THEN 1 ELSE 0 END) AS qtd_desc_neg
  FROM ITENS_PEDIDO
  GROUP BY ID_PEDIDO
)
SELECT
  COUNT(*) AS total_pedidos,
  SUM(CASE WHEN ABS(p.VALOR_TOTAL - i.bruto) <= 0.02 THEN 1 ELSE 0 END) AS igual_bruto,
  SUM(CASE WHEN ABS(p.VALOR_TOTAL - (i.bruto - i.desc_pos)) <= 0.02 THEN 1 ELSE 0 END) AS igual_liq_sem_frete,
  SUM(CASE WHEN ABS(p.VALOR_TOTAL - (i.bruto - i.desc_pos + p.VALOR_FRETE)) <= 0.02 THEN 1 ELSE 0 END) AS igual_liq_com_frete,
  SUM(CASE WHEN ABS(p.VALOR_TOTAL - (i.bruto + p.VALOR_FRETE)) <= 0.02 THEN 1 ELSE 0 END) AS igual_bruto_com_frete,
  SUM(CASE WHEN ABS(p.VALOR_TOTAL - (i.bruto - i.desc_raw)) <= 0.02 THEN 1 ELSE 0 END) AS igual_bruto_menos_descraw,
  SUM(CASE WHEN ABS(p.VALOR_TOTAL - (i.bruto - i.desc_por_qtd)) <= 0.02 THEN 1 ELSE 0 END) AS igual_liq_por_qtd,
  SUM(CASE WHEN ABS(p.VALOR_TOTAL - (i.bruto - i.desc_por_qtd + p.VALOR_FRETE)) <= 0.02 THEN 1 ELSE 0 END) AS igual_liq_por_qtd_frete,
  SUM(CASE WHEN p.VALOR_FRETE < 0 THEN 1 ELSE 0 END) AS ped_frete_neg,
  SUM(CASE WHEN i.qtd_desc_neg > 0 THEN 1 ELSE 0 END) AS ped_com_desc_neg
FROM PEDIDOS p
JOIN itens i ON i.ID_PEDIDO = p.ID_PEDIDO
"""
with eng_my.connect() as cx:
    print("MySQL — Teste de formulas contra PEDIDOS.VALOR_TOTAL (tolerancia <= 0.02):")
    print(pd.read_sql(text(q_rec_my), cx).T.to_string(header=False))

    q_amp_my = """
    WITH itens AS (
      SELECT ID_PEDIDO,
             SUM(QTD * VL_UNITARIO) AS bruto,
             SUM(CASE WHEN VL_DESCONTO > 0 THEN VL_DESCONTO ELSE 0 END) AS desc_pos,
             SUM(VL_DESCONTO) AS desc_raw
      FROM ITENS_PEDIDO GROUP BY ID_PEDIDO
    )
    SELECT p.ID_PEDIDO, p.STATUS, p.VALOR_TOTAL, p.VALOR_FRETE, i.bruto, i.desc_pos, i.desc_raw,
           ROUND(p.VALOR_TOTAL - (i.bruto - i.desc_pos), 2) AS diff_liq_sf,
           ROUND(p.VALOR_TOTAL - (i.bruto - i.desc_pos + p.VALOR_FRETE), 2) AS diff_liq_cf
    FROM PEDIDOS p JOIN itens i ON i.ID_PEDIDO = p.ID_PEDIDO
    WHERE i.desc_pos > 0 AND p.VALOR_FRETE > 0
    LIMIT 5
    """
    print("\nMySQL — Amostra de 5 pedidos normais (com desconto e frete > 0):")
    print(pd.read_sql(text(q_amp_my), cx).to_string(index=False))

    q_amp_my_anom = """
    WITH itens AS (
      SELECT ID_PEDIDO,
             SUM(QTD * VL_UNITARIO) AS bruto,
             SUM(CASE WHEN VL_DESCONTO > 0 THEN VL_DESCONTO ELSE 0 END) AS desc_pos,
             SUM(VL_DESCONTO) AS desc_raw,
             SUM(CASE WHEN VL_DESCONTO < 0 THEN 1 ELSE 0 END) AS n_neg
      FROM ITENS_PEDIDO GROUP BY ID_PEDIDO
    )
    SELECT p.ID_PEDIDO, p.VALOR_TOTAL, p.VALOR_FRETE, i.bruto, i.desc_pos, i.desc_raw, i.n_neg
    FROM PEDIDOS p JOIN itens i ON i.ID_PEDIDO = p.ID_PEDIDO
    WHERE p.VALOR_FRETE < 0 OR i.n_neg > 0
    LIMIT 6
    """
    print("\nMySQL — Amostra de pedidos com frete < 0 ou desconto < 0:")
    print(pd.read_sql(text(q_amp_my_anom), cx).to_string(index=False))

q_rec_pg = """
WITH itens AS (
  SELECT order_id,
         COUNT(*) AS n_itens,
         SUM(quantity * unit_price) AS bruto,
         SUM(CASE WHEN discount > 0 THEN discount ELSE 0 END) AS desc_pos,
         SUM(discount) AS desc_raw,
         SUM(CASE WHEN discount > 0 THEN quantity * discount ELSE 0 END) AS desc_por_qtd
  FROM shop.order_item
  GROUP BY order_id
)
SELECT
  COUNT(*) AS total_pedidos,
  SUM(CASE WHEN ABS(o.total_amount - i.bruto) <= 0.02 THEN 1 ELSE 0 END) AS igual_bruto,
  SUM(CASE WHEN ABS(o.total_amount - (i.bruto - i.desc_pos)) <= 0.02 THEN 1 ELSE 0 END) AS igual_liq_sem_frete,
  SUM(CASE WHEN ABS(o.total_amount - (i.bruto - i.desc_pos + o.freight_amount)) <= 0.02 THEN 1 ELSE 0 END) AS igual_liq_com_frete,
  SUM(CASE WHEN ABS(o.total_amount - (i.bruto + o.freight_amount)) <= 0.02 THEN 1 ELSE 0 END) AS igual_bruto_com_frete,
  SUM(CASE WHEN ABS(o.total_amount - (i.bruto - i.desc_pos + ABS(o.freight_amount))) <= 0.02 THEN 1 ELSE 0 END) AS igual_liq_abs_frete,
  SUM(CASE WHEN ABS(o.total_amount - (i.bruto - i.desc_por_qtd + o.freight_amount)) <= 0.02 THEN 1 ELSE 0 END) AS igual_liq_por_qtd_frete,
  SUM(CASE WHEN o.freight_amount < 0 THEN 1 ELSE 0 END) AS ord_frete_neg
FROM shop.orders o
JOIN itens i ON i.order_id = o.order_id
"""
with eng_pg.connect() as cx:
    print("\nPostgreSQL — Teste de formulas contra shop.orders.total_amount (tolerancia <= 0.02):")
    print(pd.read_sql(text(q_rec_pg), cx).T.to_string(header=False))

    q_amp_pg = """
    WITH itens AS (
      SELECT order_id,
             SUM(quantity * unit_price) AS bruto,
             SUM(discount) AS desc_pos
      FROM shop.order_item GROUP BY order_id
    )
    SELECT o.order_id, o.status, o.total_amount, o.freight_amount, i.bruto, i.desc_pos,
           ROUND(o.total_amount - (i.bruto - i.desc_pos), 2) AS diff_liq_sf,
           ROUND(o.total_amount - (i.bruto - i.desc_pos + o.freight_amount), 2) AS diff_liq_cf
    FROM shop.orders o JOIN itens i ON i.order_id = o.order_id
    WHERE i.desc_pos > 0 AND o.freight_amount > 0
    LIMIT 5
    """
    print("\nPostgreSQL — Amostra de 5 pedidos normais (com desconto e frete > 0):")
    print(pd.read_sql(text(q_amp_pg), cx).to_string(index=False))

    q_amp_pg_neg = """
    WITH itens AS (
      SELECT order_id, SUM(quantity * unit_price) AS bruto, SUM(discount) AS desc_pos
      FROM shop.order_item GROUP BY order_id
    )
    SELECT o.order_id, o.total_amount, o.freight_amount, i.bruto, i.desc_pos,
           ROUND(o.total_amount - (i.bruto - i.desc_pos + o.freight_amount), 2) AS diff_com_frete_neg,
           ROUND(o.total_amount - (i.bruto - i.desc_pos + ABS(o.freight_amount)), 2) AS diff_com_abs_frete
    FROM shop.orders o JOIN itens i ON i.order_id = o.order_id
    WHERE o.freight_amount < 0
    LIMIT 5
    """
    print("\nPostgreSQL — Amostra de 5 pedidos com freight_amount < 0:")
    print(pd.read_sql(text(q_amp_pg_neg), cx).to_string(index=False))

# ============================================================================
# 3. ANOMALIAS EM DATAS, DESCONTOS, FRETES, STATUS, CANAIS E CIDADES (ITENS b, d)
# ============================================================================
sec("3. DETALHAMENTO DE DATAS, DESCONTOS, FRETES, CANAIS E CIDADES")
with eng_my.connect() as cx:
    print("MySQL — DT_ENTREGA por STATUS:")
    print(pd.read_sql(text("""
        SELECT STATUS,
               COUNT(*) AS total,
               SUM(CASE WHEN DT_ENTREGA IS NULL THEN 1 ELSE 0 END) AS nulos,
               SUM(CASE WHEN DT_ENTREGA = '1900-01-01 00:00:00' THEN 1 ELSE 0 END) AS sentinela_1900,
               SUM(CASE WHEN DT_ENTREGA IS NOT NULL AND DT_ENTREGA <> '1900-01-01 00:00:00' AND DT_ENTREGA < DT_PEDIDO THEN 1 ELSE 0 END) AS antes_do_pedido,
               SUM(CASE WHEN DT_ENTREGA IS NOT NULL AND DT_ENTREGA <> '1900-01-01 00:00:00' AND DT_ENTREGA >= DT_PEDIDO THEN 1 ELSE 0 END) AS valida
        FROM PEDIDOS GROUP BY STATUS ORDER BY total DESC
    """), cx).to_string(index=False))

    print("\nMySQL — Intervalo de DT_PEDIDO:")
    print(pd.read_sql(text("SELECT MIN(DT_PEDIDO) AS min_dt, MAX(DT_PEDIDO) AS max_dt FROM PEDIDOS"), cx).to_string(index=False))

    print("\nMySQL — VL_DESCONTO (base completa):")
    print(pd.read_sql(text("""
        SELECT
          COUNT(*) AS total_itens,
          SUM(CASE WHEN VL_DESCONTO < 0 THEN 1 ELSE 0 END) AS negativos,
          SUM(CASE WHEN VL_DESCONTO = -1 THEN 1 ELSE 0 END) AS igual_menos_1,
          SUM(CASE WHEN VL_DESCONTO = 0 THEN 1 ELSE 0 END) AS zero,
          SUM(CASE WHEN VL_DESCONTO > 0 THEN 1 ELSE 0 END) AS positivos,
          SUM(CASE WHEN VL_DESCONTO > QTD * VL_UNITARIO THEN 1 ELSE 0 END) AS maior_que_bruto
        FROM ITENS_PEDIDO
    """), cx).to_string(index=False))

    print("\nMySQL — CIDADES (todas distintas):")
    print(pd.read_sql(text("SELECT CIDADE, COUNT(*) AS n FROM CLIENTES GROUP BY CIDADE ORDER BY n DESC"), cx).to_string(index=False))

with eng_pg.connect() as cx:
    print("\nPostgreSQL — delivered_at por status (base completa):")
    print(pd.read_sql(text("""
        SELECT status,
               COUNT(*) AS total,
               SUM(CASE WHEN delivered_at IS NULL THEN 1 ELSE 0 END) AS nulos,
               SUM(CASE WHEN delivered_at IS NOT NULL AND EXTRACT(YEAR FROM delivered_at) < 2000 THEN 1 ELSE 0 END) AS ano_lt_2000,
               SUM(CASE WHEN delivered_at IS NOT NULL AND delivered_at < placed_at THEN 1 ELSE 0 END) AS antes_do_pedido,
               SUM(CASE WHEN delivered_at IS NOT NULL AND delivered_at >= placed_at THEN 1 ELSE 0 END) AS valida
        FROM shop.orders GROUP BY status ORDER BY total DESC
    """), cx).to_string(index=False))

    print("\nPostgreSQL — Intervalo de placed_at e distribuicao de channel (base completa):")
    print(pd.read_sql(text("SELECT MIN(placed_at) AS min_dt, MAX(placed_at) AS max_dt FROM shop.orders"), cx).to_string(index=False))
    print(pd.read_sql(text("SELECT channel, COUNT(*) AS n FROM shop.orders GROUP BY channel ORDER BY n DESC"), cx).to_string(index=False))

    print("\nPostgreSQL — discount e freight_amount (base completa):")
    print(pd.read_sql(text("""
        SELECT
          COUNT(*) AS total_itens,
          SUM(CASE WHEN discount < 0 THEN 1 ELSE 0 END) AS disc_neg,
          SUM(CASE WHEN discount = 0 THEN 1 ELSE 0 END) AS disc_zero,
          SUM(CASE WHEN discount > 0 THEN 1 ELSE 0 END) AS disc_pos,
          SUM(CASE WHEN discount > quantity * unit_price THEN 1 ELSE 0 END) AS disc_gt_bruto
        FROM shop.order_item
    """), cx).to_string(index=False))
    print(pd.read_sql(text("""
        SELECT
          COUNT(*) AS total_orders,
          SUM(CASE WHEN freight_amount < 0 THEN 1 ELSE 0 END) AS frete_neg,
          SUM(CASE WHEN freight_amount = 0 THEN 1 ELSE 0 END) AS frete_zero
        FROM shop.orders
    """), cx).to_string(index=False))

# ============================================================================
# 4. ITEM (a) — CHAVES CANDIDATAS E COBERTURA REAL ENTRE TODAS AS FONTES
# ============================================================================
sec("4. CHAVES CANDIDATAS E COBERTURA REAL (ITEM a)")
with eng_my.connect() as cx:
    cli_leg = pd.read_sql(text("SELECT ID_CLIENTE, NOME, CPF, EMAIL, CIDADE, UF, TELEFONE FROM CLIENTES"), cx)
    ped_leg_ids = set(pd.read_sql(text("SELECT ID_PEDIDO FROM PEDIDOS"), cx)["ID_PEDIDO"])

with eng_pg.connect() as cx:
    cli_ec = pd.read_sql(text("SELECT customer_id, full_name, tax_id, email, city, state, phone FROM shop.customer"), cx)
    ord_ec_ids = set(pd.read_sql(text("SELECT order_id FROM shop.orders"), cx)["order_id"])
    skus_ec = set(pd.read_sql(text("SELECT sku FROM shop.product"), cx)["sku"])

# Normalizacoes de clientes
cli_leg["cpf_d"] = cli_leg["CPF"].map(norm_digitos)
cli_leg["cpf_ok"] = cli_leg["cpf_d"].map(cpf_dv_valido)
cli_leg["email_n"] = cli_leg["EMAIL"].fillna("").str.strip().str.lower()
cli_leg["tel_n"] = cli_leg["TELEFONE"].map(norm_tel)
cli_leg["nome_uf"] = cli_leg["NOME"].map(norm_texto) + "|" + cli_leg["UF"].fillna("").str.strip().str.upper()

cli_ec["cpf_d"] = cli_ec["tax_id"].map(norm_digitos)
cli_ec["cpf_ok"] = cli_ec["cpf_d"].map(cpf_dv_valido)
cli_ec["email_n"] = cli_ec["email"].fillna("").str.strip().str.lower()
cli_ec["tel_n"] = cli_ec["phone"].map(norm_tel)
cli_ec["nome_uf"] = cli_ec["full_name"].map(norm_texto) + "|" + cli_ec["state"].fillna("").str.strip().str.upper()

def resumo_cli(df, nome):
    n = len(df)
    preench = (df["cpf_d"] != "").sum()
    len11 = (df["cpf_d"].str.len() == 11).sum()
    validos = df["cpf_ok"].sum()
    inv = preench - validos
    cpf_dist = df.loc[df["cpf_d"] != "", "cpf_d"].nunique()
    cpf_dup_linhas = preench - cpf_dist
    print(f"\n[{nome}] total={n:,d}")
    print(f"  CPF preenchido    : {preench:>7,d} ({100*preench/n:5.2f}%) | len=11: {len11:,d}")
    print(f"  CPF DV valido     : {validos:>7,d} ({100*validos/n:5.2f}%) | DV invalido (entre preenchidos): {inv:,d}")
    print(f"  CPF distintos     : {cpf_dist:>7,d} | excedente duplicado interno: {cpf_dup_linhas:,d}")
    print(f"  EMAIL distintos   : {df['email_n'].nunique():>7,d} | excedente duplicado interno: {n - df['email_n'].nunique():,d}")
    print(f"  TELEFONE distintos: {df['tel_n'].nunique():>7,d} | excedente duplicado interno: {n - df['tel_n'].nunique():,d}")
    print(f"  NOME+UF distintos : {df['nome_uf'].nunique():>7,d} | colisoes internas: {n - df['nome_uf'].nunique():,d}")

resumo_cli(cli_leg, "LEGADO.CLIENTES")
resumo_cli(cli_ec, "ECOM.customer")

# Intersecoes Legado x Ecom
set_cpf_leg = set(cli_leg.loc[cli_leg["cpf_d"] != "", "cpf_d"])
set_cpf_ec = set(cli_ec.loc[cli_ec["cpf_d"] != "", "cpf_d"])
set_cpfv_leg = set(cli_leg.loc[cli_leg["cpf_ok"], "cpf_d"])
set_cpfv_ec = set(cli_ec.loc[cli_ec["cpf_ok"], "cpf_d"])
set_em_leg = set(cli_leg["email_n"]) - {""}
set_em_ec = set(cli_ec["email_n"]) - {""}
set_tel_leg = set(cli_leg["tel_n"]) - {""}
set_tel_ec = set(cli_ec["tel_n"]) - {""}
set_nuf_leg = set(cli_leg["nome_uf"])
set_nuf_ec = set(cli_ec["nome_uf"])

print("\n[CRUZAMENTO LEGADO x ECOM]")
print(f"  CPF (todos preenchidos) intersecao : {len(set_cpf_leg & set_cpf_ec):,d}")
print(f"  CPF (apenas DV valido)  intersecao : {len(set_cpfv_leg & set_cpfv_ec):,d}")
print(f"  EMAIL                   intersecao : {len(set_em_leg & set_em_ec):,d}")
print(f"  TELEFONE (sem +55)      intersecao : {len(set_tel_leg & set_tel_ec):,d}")
print(f"  NOME+UF                 intersecao : {len(set_nuf_leg & set_nuf_ec):,d}")

# Verificar taxa de homonimos em NOME+UF (quando ambos tem CPF preenchido)
leg_com_cpf = cli_leg[cli_leg["cpf_d"] != ""].drop_duplicates("cpf_d")[["nome_uf", "cpf_d"]]
ec_com_cpf = cli_ec[cli_ec["cpf_d"] != ""].drop_duplicates("cpf_d")[["nome_uf", "cpf_d"]]
m_nuf = leg_com_cpf.merge(ec_com_cpf, on="nome_uf", suffixes=("_leg", "_ec"))
mesmo_cpf = (m_nuf["cpf_d_leg"] == m_nuf["cpf_d_ec"]).sum()
diff_cpf = (m_nuf["cpf_d_leg"] != m_nuf["cpf_d_ec"]).sum()
print(f"  Validacao NOME+UF (pares onde ambos tem CPF): total={len(m_nuf):,d} | mesmo CPF={mesmo_cpf:,d} | CPF diferente (HOMONIMOS!)={diff_cpf:,d}")

# ============================================================================
# 5. SAC (CSV) — DETALHES DE CHAVES E ANOMALIAS
# ============================================================================
sec("5. SAC (CSV) — CHAVES E ANOMALIAS")
sac = pd.read_csv(ARQ_SAC, sep=";", encoding="latin-1", dtype=str)
sac_dedup = sac.drop_duplicates()
print(f"SAC bruto: {len(sac):,d} | sem linhas identicas: {len(sac_dedup):,d} | protocolos distintos: {sac['protocolo'].nunique():,d}")

for label, df_s in [("Bruto (96.140)", sac), ("Deduplicado (95.000)", sac_dedup)]:
    leg_mask = df_s["origem_sistema"] == "LEGADO"
    ec_mask = df_s["origem_sistema"] == "ECOM"
    leg_ids = pd.to_numeric(df_s.loc[leg_mask, "id_pedido_origem"], errors="coerce")
    ec_ids = pd.to_numeric(df_s.loc[ec_mask, "id_pedido_origem"], errors="coerce")
    hit_leg = leg_ids.isin(ped_leg_ids).sum()
    hit_ec = ec_ids.isin(ord_ec_ids).sum()
    cpf_s = df_s["cpf_cliente"].map(norm_digitos)
    cpf_ok_s = cpf_s.map(cpf_dv_valido).sum()
    hit_cli = cpf_s.isin(set_cpf_leg | set_cpf_ec).sum()
    print(f"\n[{label}]")
    print(f"  Pedido LEGADO encontrado : {hit_leg:,d} / {leg_mask.sum():,d} ({100*hit_leg/leg_mask.sum():.2f}%) | orfaos: {leg_mask.sum()-hit_leg:,d}")
    print(f"  Pedido ECOM encontrado   : {hit_ec:,d} / {ec_mask.sum():,d} ({100*hit_ec/ec_mask.sum():.2f}%) | orfaos: {ec_mask.sum()-hit_ec:,d}")
    print(f"  CPF cliente valido (DV)  : {cpf_ok_s:,d} / {len(df_s):,d} ({100*cpf_ok_s/len(df_s):.2f}%)")
    print(f"  CPF cliente bate c/ base : {hit_cli:,d} / {len(df_s):,d} ({100*hit_cli/len(df_s):.2f}%)")

print("\nSAC — Distribuicao de nota_satisfacao (deduplicado):")
print(sac_dedup["nota_satisfacao"].fillna("<NULO>").value_counts().to_string())

print("\nSAC — Distribuicao de canal (deduplicado):")
print(sac_dedup["canal"].value_counts().to_string())

horas = pd.to_numeric(sac_dedup["tempo_resolucao_horas"].str.replace(",", ".", regex=False), errors="coerce")
fech_nulo = sac_dedup["data_fechamento"].isna()
dt_ab = pd.to_datetime(sac_dedup["data_abertura"], format="%d/%m/%Y", errors="coerce")
dt_fe = pd.to_datetime(sac_dedup["data_fechamento"], format="%d/%m/%Y", errors="coerce")
print(f"\nSAC — tempo_resolucao_horas: min={horas.min()}, max={horas.max()}, negativos={(horas<0).sum()}, zero={(horas==0).sum()}")
print(f"SAC — Quando data_fechamento e NULO ({fech_nulo.sum():,d} linhas): tempo_resolucao min={horas[fech_nulo].min()}, max={horas[fech_nulo].max()}, top valores={dict(horas[fech_nulo].value_counts().head(5))}")
print(f"SAC — data_fechamento < data_abertura: {(dt_fe < dt_ab).sum():,d}")
print(f"SAC — Intervalo data_abertura: {dt_ab.min()} .. {dt_ab.max()}")

# ============================================================================
# 6. AVALIACOES (NDJSON) — CHAVES E ANOMALIAS
# ============================================================================
sec("6. AVALIACOES (NDJSON) — CHAVES E ANOMALIAS")
rev_ids = set()
dup_rev = 0
hit_leg_j = tot_leg_j = hit_ec_j = tot_ec_j = 0
hit_sku = tot_sku = 0
sku_leg_hit = sku_leg_tot = sku_ec_hit = sku_ec_tot = 0
sku_exemplos_nmatch = []
rating_int = Counter()
rating_str = Counter()
canais_j = Counter()
dts_min, dts_max = None, None

with open(ARQ_AVALIACOES, encoding="utf-8") as f:
    for linha in f:
        o = json.loads(linha)
        rid = o.get("review_id")
        if rid in rev_ids:
            dup_rev += 1
        rev_ids.add(rid)

        ref = o["order"]["ref"]
        canais_j[o["order"].get("channel")] += 1
        pref, num_s = ref.split("-", 1)
        num = int(num_s) if num_s.isdigit() else -1
        sku = o["product"].get("sku")
        tot_sku += 1
        bate_sku = sku in skus_ec
        if bate_sku:
            hit_sku += 1
        elif len(sku_exemplos_nmatch) < 5:
            sku_exemplos_nmatch.append((ref, sku))

        if pref == "LEG":
            tot_leg_j += 1
            if num in ped_leg_ids:
                hit_leg_j += 1
            sku_leg_tot += 1
            if bate_sku:
                sku_leg_hit += 1
        elif pref == "ECOM":
            tot_ec_j += 1
            if num in ord_ec_ids:
                hit_ec_j += 1
            sku_ec_tot += 1
            if bate_sku:
                sku_ec_hit += 1

        r = o.get("rating")
        if isinstance(r, int) and not isinstance(r, bool):
            rating_int[r] += 1
        elif isinstance(r, str):
            rating_str[r] += 1

        dt = o["submitted_at"][:10]
        if dts_min is None or dt < dts_min:
            dts_min = dt
        if dts_max is None or dt > dts_max:
            dts_max = dt

print(f"review_id distintos: {len(rev_ids):,d} | duplicados: {dup_rev:,d}")
print(f"order.ref LEG  encontrados em PEDIDOS : {hit_leg_j:,d} / {tot_leg_j:,d} ({100*hit_leg_j/tot_leg_j:.2f}%) | orfaos: {tot_leg_j-hit_leg_j:,d}")
print(f"order.ref ECOM encontrados em orders  : {hit_ec_j:,d} / {tot_ec_j:,d} ({100*hit_ec_j/tot_ec_j:.2f}%) | orfaos: {tot_ec_j-hit_ec_j:,d}")
print(f"product.sku encontrados em shop.product (geral) : {hit_sku:,d} / {tot_sku:,d} ({100*hit_sku/tot_sku:.2f}%)")
print(f"  - quando order.ref=ECOM : {sku_ec_hit:,d} / {sku_ec_tot:,d} ({100*sku_ec_hit/sku_ec_tot:.2f}%)")
print(f"  - quando order.ref=LEG  : {sku_leg_hit:,d} / {sku_leg_tot:,d} ({100*sku_leg_hit/sku_leg_tot:.2f}%)")
print(f"  - exemplos de SKU sem match: {sku_exemplos_nmatch}")
print(f"rating (int): {dict(sorted(rating_int.items()))}")
print(f"rating (str): {dict(rating_str.most_common(15))}")
print(f"order.channel: {dict(canais_j)}")
print(f"Intervalo submitted_at (data): {dts_min} .. {dts_max}")