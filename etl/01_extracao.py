#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ETAPA 1 — EXTRAÇÃO PARA STAGING (camada stg)

Regra arquitetural: trazer os dados das quatro fontes para o esquema `stg`
do PostgreSQL DW preservando nomes, valores e semântica originais.
Nenhuma regra de negócio ou filtragem é aplicada aqui (RDT-01).
"""

import json
from datetime import datetime, timezone

import pandas as pd
from sqlalchemy import text

from config import ARQ_AVALIACOES, ARQ_SAC, eng_dw, eng_mysql, eng_origem
from qualidade.assercoes import Suite

AGORA = datetime.now(timezone.utc)
LOTE = 50_000


def grava_stg(df, tabela, engine, primeiro_bloco):
    df = df.copy()
    df["_fonte"] = tabela.split("_")[0]
    df["_extraido_em"] = AGORA
    df.to_sql(
        tabela,
        engine,
        schema="stg",
        if_exists="replace" if primeiro_bloco else "append",
        index=False,
        method="multi",
        chunksize=5_000,
    )


def conta_stg(dw, tabela):
    with dw.connect() as cx:
        return int(cx.execute(text(f"SELECT COUNT(*) FROM stg.{tabela}")).scalar())


def extrai_mysql(qa):
    eng, dw = eng_mysql(), eng_dw()
    tabelas = {
        "CLIENTES": "ID_CLIENTE",
        "PRODUTOS": "ID_PRODUTO",
        "PEDIDOS": "ID_PEDIDO",
        "ITENS_PEDIDO": "ID_ITEM",
    }
    for tab, pk in tabelas.items():
        with eng.connect() as cx:
            n_origem = int(cx.execute(text(f"SELECT COUNT(*) FROM {tab}")).scalar())

        n_nulos_pk = 0
        for i, chunk in enumerate(pd.read_sql(f"SELECT * FROM {tab}", eng, chunksize=LOTE)):
            n_nulos_pk += int(chunk[pk].isna().sum())
            grava_stg(chunk, f"legado_{tab.lower()}", dw, primeiro_bloco=(i == 0))

        tab_stg = f"legado_{tab.lower()}"
        n_destino = conta_stg(dw, tab_stg)
        qa.igual(f"volumetria stg.{tab_stg}", n_destino, n_origem,
                 f"contagem extraída deve igualar origem MySQL.{tab}")
        qa.igual(f"pk sem nulos stg.{tab_stg}", n_nulos_pk, 0,
                 f"chave {pk} não pode conter nulos na extração")
        print(f"  [MySQL] {tab:15s} -> stg.{tab_stg:22s} ({n_destino:,d} linhas)")


def extrai_postgres(qa):
    eng, dw = eng_origem(), eng_dw()
    tabelas = {
        "category": "category_id",
        "customer": "customer_id",
        "product": "product_id",
        "orders": "order_id",
        "order_item": "order_item_id",
    }
    for tab, pk in tabelas.items():
        with eng.connect() as cx:
            n_origem = int(cx.execute(text(f"SELECT COUNT(*) FROM shop.{tab}")).scalar())

        n_nulos_pk = 0
        for i, chunk in enumerate(pd.read_sql(f"SELECT * FROM shop.{tab}", eng, chunksize=LOTE)):
            cols_datetime = chunk.select_dtypes(include=["datetimetz"]).columns
            for col in cols_datetime:
                chunk[col] = chunk[col].dt.tz_convert("UTC")
            n_nulos_pk += int(chunk[pk].isna().sum())
            grava_stg(chunk, f"ecom_{tab}", dw, primeiro_bloco=(i == 0))

        tab_stg = f"ecom_{tab}"
        n_destino = conta_stg(dw, tab_stg)
        qa.igual(f"volumetria stg.{tab_stg}", n_destino, n_origem,
                 f"contagem extraída deve igualar origem shop.{tab}")
        qa.igual(f"pk sem nulos stg.{tab_stg}", n_nulos_pk, 0,
                 f"chave {pk} não pode conter nulos na extração")
        print(f"  [PG]    shop.{tab:10s} -> stg.{tab_stg:22s} ({n_destino:,d} linhas)")


def extrai_sac(qa):
    dw = eng_dw()
    df_sac = pd.read_csv(ARQ_SAC, sep=";", encoding="latin-1", dtype=str)
    grava_stg(df_sac, "sac_chamados", dw, primeiro_bloco=True)

    n_destino = conta_stg(dw, "sac_chamados")
    qa.igual("volumetria stg.sac_chamados", n_destino, len(df_sac),
             "todas as linhas do CSV SAC devem pousar em stg.sac_chamados")
    qa.sem_nulos("pk sem nulos stg.sac_chamados", df_sac["protocolo"],
                 "protocolo do SAC não pode ser nulo")
    print(f"  [CSV]   SAC             -> stg.sac_chamados           ({n_destino:,d} linhas)")


def extrai_avaliacoes(qa):
    dw = eng_dw()
    registros = []
    with open(ARQ_AVALIACOES, encoding="utf-8") as f:
        for linha in f:
            obj = json.loads(linha)
            # Preserva objetos aninhados serializados como JSON bruto na staging
            for k, v in list(obj.items()):
                if isinstance(v, (dict, list)):
                    obj[k] = json.dumps(v, ensure_ascii=False)
            registros.append(obj)

    df_aval = pd.DataFrame(registros)
    # Converte rating para string bruta na staging para preservar tipagem mista original
    if "rating" in df_aval.columns:
        df_aval["rating"] = df_aval["rating"].apply(
            lambda x: None if pd.isna(x) else str(x)
        )

    for i in range(0, len(df_aval), LOTE):
        bloco = df_aval.iloc[i : i + LOTE]
        grava_stg(bloco, "aval_reviews", dw, primeiro_bloco=(i == 0))

    n_destino = conta_stg(dw, "aval_reviews")
    qa.igual("volumetria stg.aval_reviews", n_destino, len(df_aval),
             "todos os objetos NDJSON devem pousar em stg.aval_reviews")
    qa.sem_nulos("pk sem nulos stg.aval_reviews", df_aval["review_id"],
                 "review_id não pode ser nulo")
    print(f"  [JSON]  Avaliações      -> stg.aval_reviews           ({n_destino:,d} linhas)")


if __name__ == "__main__":
    print("=== ETAPA 1 — EXTRAÇÃO PARA CAMADA STG ===")
    qa = Suite(etapa="01_extracao")
    extrai_mysql(qa)
    extrai_postgres(qa)
    extrai_sac(qa)
    extrai_avaliacoes(qa)
    qa.registrar(eng_dw())
    qa.imprimir()