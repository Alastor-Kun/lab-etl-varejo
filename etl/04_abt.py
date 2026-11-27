#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ETAPA 4 — CONSTRUÇÃO DA ABT E EXPERIMENTO DE VAZAMENTO (Fichas RDT-14 e RDT-15)

Uso:
    docker compose exec etl python 04_abt.py --correta
    docker compose exec etl python 04_abt.py --vazamento

Contrato obrigatório:
    cliente_sk (BIGINT), data_corte (DATE), alvo_recompra_90d (SMALLINT 0/1)
    PRIMARY KEY (cliente_sk, data_corte)
"""

import argparse
import io
import time

import numpy as np
import pandas as pd
from sqlalchemy import Date, SmallInteger, BigInteger, text

from config import DATA_CORTE, DATA_FIM_ALVO, eng_dw
from qualidade.assercoes import Suite

SQL_ALVO = f"""
WITH base AS (
    SELECT DISTINCT c.cliente_sk
    FROM dw.dim_cliente c
    JOIN dw.fato_pedido p ON p.cliente_sk = c.cliente_sk
    WHERE p.data_pedido_sk <= DATE '{DATA_CORTE}'
),
compras_na_janela AS (
    SELECT DISTINCT p.cliente_sk
    FROM dw.fato_pedido p
    JOIN dw.dim_status s ON s.status_sk = p.status_sk
    WHERE p.data_pedido_sk >  DATE '{DATA_CORTE}'
      AND p.data_pedido_sk <= DATE '{DATA_FIM_ALVO}'
      AND s.status_conformado <> 'CANCELADO'
)
SELECT b.cliente_sk,
       DATE '{DATA_CORTE}' AS data_corte,
       CASE WHEN j.cliente_sk IS NOT NULL THEN 1 ELSE 0 END AS alvo_recompra_90d
FROM base b
LEFT JOIN compras_na_janela j ON j.cliente_sk = b.cliente_sk
ORDER BY b.cliente_sk
"""

SQL_ATRIBUTOS_CORRETOS = f"""
WITH ped_corte AS (
    SELECT
        p.pedido_sk,
        p.cliente_sk,
        p.sistema_origem,
        p.data_pedido_sk,
        p.data_entrega_sk,
        p.qtd_itens,
        p.valor_total,
        p.dias_entrega,
        s.status_conformado,
        c.canal_conformado
    FROM dw.fato_pedido p
    JOIN dw.dim_status s ON s.status_sk = p.status_sk
    JOIN dw.dim_canal  c ON c.canal_sk  = p.canal_sk
    WHERE p.data_pedido_sk <= DATE '{DATA_CORTE}'
),
agg_ped AS (
    SELECT
        cliente_sk,
        (DATE '{DATA_CORTE}' - MAX(data_pedido_sk))::INT AS recencia_dias,
        (DATE '{DATA_CORTE}' - MIN(data_pedido_sk))::INT AS tempo_relacionamento_dias,
        COUNT(*)::INT AS frequencia_pedidos,
        COUNT(*) FILTER (WHERE status_conformado <> 'CANCELADO')::INT AS frequencia_validos,
        ROUND(
            COUNT(*) FILTER (WHERE status_conformado = 'CANCELADO')::NUMERIC
            / NULLIF(COUNT(*), 0), 4
        )::DOUBLE PRECISION AS taxa_cancelamento,
        COALESCE(SUM(valor_total) FILTER (WHERE status_conformado <> 'CANCELADO'), 0)::DOUBLE PRECISION AS valor_monetario_total,
        COALESCE(AVG(valor_total) FILTER (WHERE status_conformado <> 'CANCELADO'), 0)::DOUBLE PRECISION AS ticket_medio,
        COALESCE(SUM(qtd_itens), 0)::INT AS qtd_itens_total,
        AVG(dias_entrega) FILTER (
            WHERE data_entrega_sk IS NOT NULL AND data_entrega_sk <= DATE '{DATA_CORTE}'
        )::DOUBLE PRECISION AS prazo_medio_entrega,
        CASE
            WHEN COUNT(DISTINCT sistema_origem) = 2 THEN 'AMBOS'
            ELSE MIN(sistema_origem)
        END AS sistemas_ate_corte
    FROM ped_corte
    GROUP BY cliente_sk
),
canal_rank AS (
    SELECT
        cliente_sk,
        canal_conformado,
        ROW_NUMBER() OVER (
            PARTITION BY cliente_sk
            ORDER BY COUNT(*) DESC, canal_conformado ASC
        ) AS rn
    FROM ped_corte
    GROUP BY cliente_sk, canal_conformado
),
agg_cat AS (
    SELECT
        p.cliente_sk,
        COUNT(DISTINCT pr.categoria_nivel1)::INT AS categorias_distintas
    FROM ped_corte p
    JOIN dw.fato_item_pedido i ON i.pedido_sk = p.pedido_sk
    JOIN dw.dim_produto pr ON pr.produto_sk = i.produto_sk
    GROUP BY p.cliente_sk
),
agg_sac AS (
    SELECT
        a.cliente_sk,
        COUNT(*)::INT AS qtd_atendimentos_sac,
        AVG(a.nota_satisfacao) FILTER (
            WHERE a.data_fechamento_sk IS NOT NULL AND a.data_fechamento_sk <= DATE '{DATA_CORTE}'
        )::DOUBLE PRECISION AS nota_media_sac
    FROM dw.fato_atendimento a
    WHERE a.data_abertura_sk <= DATE '{DATA_CORTE}'
    GROUP BY a.cliente_sk
),
agg_aval AS (
    SELECT
        p.cliente_sk,
        COUNT(*)::INT AS qtd_avaliacoes,
        AVG(av.nota)::DOUBLE PRECISION AS nota_media_avaliacoes
    FROM dw.fato_avaliacao av
    JOIN dw.fato_pedido p ON p.pedido_sk = av.pedido_sk
    WHERE av.data_sk <= DATE '{DATA_CORTE}'
    GROUP BY p.cliente_sk
)
SELECT
    ap.cliente_sk,
    ap.recencia_dias,
    ap.tempo_relacionamento_dias,
    ap.frequencia_pedidos,
    ap.frequencia_validos,
    ap.taxa_cancelamento,
    ap.valor_monetario_total,
    ap.ticket_medio,
    ap.qtd_itens_total,
    ap.prazo_medio_entrega,
    COALESCE(ac.categorias_distintas, 0)::INT AS categorias_distintas,
    COALESCE(asac.qtd_atendimentos_sac, 0)::INT AS qtd_atendimentos_sac,
    asac.nota_media_sac,
    COALESCE(aav.qtd_avaliacoes, 0)::INT AS qtd_avaliacoes,
    aav.nota_media_avaliacoes,
    cr.canal_conformado AS canal_predominante,
    ap.sistemas_ate_corte
FROM agg_ped ap
LEFT JOIN canal_rank cr ON cr.cliente_sk = ap.cliente_sk AND cr.rn = 1
LEFT JOIN agg_cat ac ON ac.cliente_sk = ap.cliente_sk
LEFT JOIN agg_sac asac ON asac.cliente_sk = ap.cliente_sk
LEFT JOIN agg_aval aav ON aav.cliente_sk = ap.cliente_sk
ORDER BY ap.cliente_sk
"""

# Dois atributos calculados deliberadamente sobre a BASE INTEIRA (sem filtro <= DATA_CORTE)
SQL_VAZAMENTO_DOIS_ATRIBUTOS = """
SELECT
    p.cliente_sk,
    COUNT(*)::INT AS frequencia_pedidos_full,
    COALESCE(SUM(p.valor_total) FILTER (WHERE s.status_conformado <> 'CANCELADO'), 0)::DOUBLE PRECISION AS valor_monetario_total_full
FROM dw.fato_pedido p
JOIN dw.dim_status s ON s.status_sk = p.status_sk
GROUP BY p.cliente_sk
"""

COLUNAS_NUMERICAS_NORM = [
    "recencia_dias",
    "tempo_relacionamento_dias",
    "frequencia_pedidos",
    "frequencia_validos",
    "taxa_cancelamento",
    "valor_monetario_total",
    "ticket_medio",
    "qtd_itens_total",
    "prazo_medio_entrega",
    "categorias_distintas",
    "qtd_atendimentos_sac",
    "nota_media_sac",
    "qtd_avaliacoes",
    "nota_media_avaliacoes",
]


def grava_abt(df, dw, tabela):
    with dw.begin() as cx:
        cx.execute(text(f"DROP TABLE IF EXISTS abt.{tabela} CASCADE"))
        cx.execute(text(f"DROP TYPE IF EXISTS abt.{tabela} CASCADE"))

    dtypes = {
        "cliente_sk": BigInteger(),
        "data_corte": Date(),
        "alvo_recompra_90d": SmallInteger(),
    }
    df.head(0).to_sql(tabela, dw, schema="abt", if_exists="replace", index=False, dtype=dtypes)

    raw = dw.raw_connection()
    try:
        with raw.cursor() as cur:
            colunas = ", ".join(f'"{c}"' for c in df.columns)
            sql_copy = f"COPY abt.{tabela} ({colunas}) FROM STDIN WITH (FORMAT CSV, NULL '__NULL__')"
            buf = io.StringIO()
            df.to_csv(buf, index=False, header=False, na_rep="__NULL__")
            buf.seek(0)
            cur.copy_expert(sql_copy, buf)
        raw.commit()
    finally:
        raw.close()

    with dw.begin() as cx:
        cx.execute(text(f"ALTER TABLE abt.{tabela} ADD PRIMARY KEY (cliente_sk, data_corte)"))
        cx.execute(text(
            f"ALTER TABLE abt.{tabela} ADD CONSTRAINT fk_{tabela}_cli "
            f"FOREIGN KEY (cliente_sk) REFERENCES dw.dim_cliente (cliente_sk)"
        ))
        cx.execute(text(
            f"ALTER TABLE abt.{tabela} ADD CONSTRAINT ck_{tabela}_alvo "
            f"CHECK (alvo_recompra_90d IN (0, 1))"
        ))


def executa(modo):
    t0 = time.perf_counter()
    dw = eng_dw()
    qa = Suite(etapa=f"04_abt_{modo}")

    alvo = pd.read_sql(text(SQL_ALVO), dw)
    atrib = pd.read_sql(text(SQL_ATRIBUTOS_CORRETOS), dw)
    abt = alvo.merge(atrib, on="cliente_sk", how="left")

    if modo == "correta":
        tabela = "recompra_90d"
        grava_abt(abt, dw, tabela)

        # Asserções de contrato e ausência de vazamento (RDT-14)
        qa.unico("grao 1 linha por cliente_sk", abt["cliente_sk"], "RDT-14: PK única na ABT")
        qa.sem_nulos("alvo_recompra_90d sem nulos", abt["alvo_recompra_90d"])
        qa.dominio("alvo_recompra_90d binario", abt["alvo_recompra_90d"], {0, 1})
        qa.maior_igual("recencia_dias nao negativa (sem futuro)", int(abt["recencia_dias"].min()), 0,
                       "RDT-14: nenhum pedido posterior a 2025-06-30 pode entrar nos atributos")
        qa.maior_igual("frequencia_pedidos >= 1 na base", int(abt["frequencia_pedidos"].min()), 1)

        with dw.connect() as cx:
            n_futuro_ped = int(cx.execute(text(f"""
                SELECT COUNT(*) FROM abt.recompra_90d a
                JOIN (
                    SELECT cliente_sk, COUNT(*) AS n_corte
                    FROM dw.fato_pedido
                    WHERE data_pedido_sk <= DATE '{DATA_CORTE}'
                    GROUP BY cliente_sk
                ) p ON p.cliente_sk = a.cliente_sk
                WHERE a.frequencia_pedidos <> p.n_corte
            """)).scalar())
        qa.igual("auditoria anti-vazamento frequencia", n_futuro_ped, 0,
                 "RDT-14: frequencia_pedidos na ABT deve bater 100% com pedidos <= data_corte")

        print(f"[RDT-14] abt.{tabela}: {len(abt):,d} clientes | {abt.shape[1]} colunas | positivos={int(abt['alvo_recompra_90d'].sum()):,d} ({100*abt['alvo_recompra_90d'].mean():.2f}%)")

    else:
        tabela = "recompra_90d_vazamento"
        full = pd.read_sql(text(SQL_VAZAMENTO_DOIS_ATRIBUTOS), dw)
        abt_v = abt.merge(full, on="cliente_sk", how="left")

        n_afetados_freq = int((abt_v["frequencia_pedidos_full"] > abt_v["frequencia_pedidos"]).sum())
        n_afetados_val = int((abt_v["valor_monetario_total_full"] > abt_v["valor_monetario_total"] + 0.01).sum())

        # 1) Vazamento explícito: 2 atributos substituídos pela versão calculada sobre a base inteira
        abt_v["frequencia_pedidos"] = abt_v["frequencia_pedidos_full"]
        abt_v["valor_monetario_total"] = abt_v["valor_monetario_total_full"]
        abt_v = abt_v.drop(columns=["frequencia_pedidos_full", "valor_monetario_total_full"])

        # 2) Vazamento sutil: normalização Z-score sobre 100% da base ANTES da partição treino/teste
        for col in COLUNAS_NUMERICAS_NORM:
            media = abt_v[col].mean()
            desvio = abt_v[col].std(ddof=0)
            if pd.notna(desvio) and desvio > 0:
                abt_v[col] = ((abt_v[col] - media) / desvio).round(6)

        grava_abt(abt_v, dw, tabela)

        # Asserções de controle do experimento de vazamento (RDT-15)
        qa.igual("mesma volumetria que ABT correta", len(abt_v), len(abt),
                 "RDT-15: mesma população de clientes para comparação justa no Orange")
        qa.igual("mesmo numero de colunas que ABT correta", abt_v.shape[1], abt.shape[1],
                 "RDT-15: esquema idêntico para usar exatamente o mesmo fluxo no Orange")
        qa.maior_igual("clientes contaminados por frequencia futura", n_afetados_freq, 1,
                       "RDT-15: confirma introdução deliberada de vazamento temporal")
        qa.entre("media Z-score valor_monetario_total (~0)", round(float(abt_v["valor_monetario_total"].mean()), 4), -0.01, 0.01,
                 "RDT-15: confirma normalização pré-partição aplicada sobre toda a base")

        print(f"[RDT-15] abt.{tabela}: {len(abt_v):,d} clientes | {abt_v.shape[1]} colunas")
        print(f"[RDT-15] Vazamento explícito -> clientes com frequencia futura: {n_afetados_freq:,d} ({100*n_afetados_freq/len(abt_v):.2f}%) | com valor futuro: {n_afetados_val:,d} ({100*n_afetados_val/len(abt_v):.2f}%)")
        print(f"[RDT-15] Vazamento sutil     -> normalização Z-score pré-partição aplicada em {len(COLUNAS_NUMERICAS_NORM)} atributos numéricos (100% dos registros)")

    qa.registrar(dw)
    qa.imprimir()
    print(f"Tempo total (04_abt --{modo}): {time.perf_counter() - t0:.1f}s")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--correta", action="store_true")
    ap.add_argument("--vazamento", action="store_true")
    args = ap.parse_args()

    if not (args.correta or args.vazamento):
        ap.error("escolha --correta ou --vazamento")

    if args.correta:
        executa("correta")
    if args.vazamento:
        executa("vazamento")