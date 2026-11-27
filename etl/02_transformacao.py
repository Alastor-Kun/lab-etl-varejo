#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ETAPA 2 — TRANSFORMAÇÃO E CONFORMAÇÃO (Fichas RDT-02 a RDT-09)

Lê exclusivamente da camada `stg`, aplica deduplicação, unificação de
identidade, conformação semântica, tratamento de ausências, padronização
de fuso horário e resolução de chaves de arquivos, gravando `stg.*_temp`
via COPY nativo do PostgreSQL para alta performance e reprodutibilidade.
"""

import io
import json
import re
import time
import unicodedata

import numpy as np
import pandas as pd
from sqlalchemy import Date, text

from config import eng_dw
from qualidade.assercoes import Suite


def so_digitos(txt):
    if pd.isna(txt):
        return None
    d = re.sub(r"\D", "", str(txt))
    return d if d else None


def cpf_dv_valido(cpf):
    if not cpf or len(cpf) != 11 or cpf == cpf[0] * 11:
        return False
    b = [int(x) for x in cpf]
    s1 = sum((10 - i) * b[i] for i in range(9))
    d1 = 0 if (s1 * 10) % 11 == 10 else (s1 * 10) % 11
    s2 = sum((11 - i) * b[i] for i in range(10))
    d2 = 0 if (s2 * 10) % 11 == 10 else (s2 * 10) % 11
    return b[9] == d1 and b[10] == d2


def norm_texto(txt):
    if pd.isna(txt):
        return ""
    s = unicodedata.normalize("NFKD", str(txt).strip().upper())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", s)


def grava_temp(df, tabela, dw, dtypes=None):
    """Cria a tabela vazia em `stg` e carrega em alta velocidade via COPY."""
    with dw.begin() as cx:
        cx.execute(text(f"DROP TABLE IF EXISTS stg.{tabela} CASCADE"))
        cx.execute(text(f"DROP TYPE IF EXISTS stg.{tabela} CASCADE"))
    df.head(0).to_sql(
        tabela, dw, schema="stg", if_exists="replace", index=False, dtype=dtypes
    )
    raw = dw.raw_connection()
    try:
        with raw.cursor() as cur:
            colunas = ", ".join(f'"{c}"' for c in df.columns)
            sql_copy = (
                f"COPY stg.{tabela} ({colunas}) "
                f"FROM STDIN WITH (FORMAT CSV, NULL '__NULL__')"
            )
            passo = 100_000
            for ini in range(0, len(df), passo):
                buf = io.StringIO()
                df.iloc[ini : ini + passo].to_csv(
                    buf, index=False, header=False, na_rep="__NULL__"
                )
                buf.seek(0)
                cur.copy_expert(sql_copy, buf)
        raw.commit()
    finally:
        raw.close()


# ===========================================================================
# RDT-02 e RDT-03 — Deduplicação interna do legado e Unificação de Clientes
# ===========================================================================
def transforma_clientes(dw, qa):
    t0 = time.perf_counter()
    leg = pd.read_sql("SELECT * FROM stg.legado_clientes", dw)
    eco = pd.read_sql("SELECT * FROM stg.ecom_customer", dw)

    n_leg_bruto = len(leg)
    n_eco_bruto = len(eco)

    # Normalização Legado
    leg["cpf_norm"] = leg["CPF"].apply(so_digitos)
    leg.loc[leg["cpf_norm"].str.len() != 11, "cpf_norm"] = None
    leg["cpf_ok"] = leg["cpf_norm"].apply(cpf_dv_valido)
    leg["email_norm"] = leg["EMAIL"].fillna("").str.strip().str.lower()
    leg["nome_norm"] = leg["NOME"].apply(norm_texto)
    leg["cidade_limpa"] = leg["CIDADE"].apply(
        lambda x: None if pd.isna(x) or str(x).strip().upper() in ("", "N/A", "NULL") else str(x).strip()
    )
    leg["uf_limpa"] = leg["UF"].fillna("").str.strip().str.upper().replace({"": None})
    leg["dt_cad"] = pd.to_datetime(leg["DT_CADASTRO"], errors="coerce").dt.date

    # RDT-03: Deduplicação interna do legado preservando mapa ID_CLIENTE -> ID canônico
    leg["score_qual"] = (
        leg["cpf_ok"].astype(int) * 4
        + leg["cpf_norm"].notna().astype(int) * 2
        + leg["cidade_limpa"].notna().astype(int) * 1
    )
    leg_ord = leg.sort_values(["score_qual", "ID_CLIENTE"], ascending=[False, True]).copy()

    leg_ord["chave_dup"] = np.where(
        leg_ord["cpf_norm"].notna(),
        "CPF:" + leg_ord["cpf_norm"].fillna(""),
        np.where(leg_ord["email_norm"] != "", "EM:" + leg_ord["email_norm"], "ID:" + leg_ord["ID_CLIENTE"].astype(str)),
    )
    canon_chave = leg_ord.drop_duplicates("chave_dup", keep="first").set_index("chave_dup")["ID_CLIENTE"]
    leg_ord["id_legado_canonico"] = leg_ord["chave_dup"].map(canon_chave)

    canon_email = (
        leg_ord[leg_ord["email_norm"] != ""]
        .sort_values(["score_qual", "id_legado_canonico"], ascending=[False, True])
        .drop_duplicates("email_norm", keep="first")
        .set_index("email_norm")["id_legado_canonico"]
    )
    mask_em = leg_ord["email_norm"] != ""
    leg_ord.loc[mask_em, "id_legado_canonico"] = leg_ord.loc[mask_em, "email_norm"].map(canon_email)

    mapa_legado_id = dict(zip(leg_ord["ID_CLIENTE"], leg_ord["id_legado_canonico"]))
    leg_dedup = leg_ord[leg_ord["ID_CLIENTE"] == leg_ord["id_legado_canonico"]].copy()
    n_dup_legado_removidas = n_leg_bruto - len(leg_dedup)

    # Normalização E-commerce
    eco["cpf_norm"] = eco["tax_id"].apply(so_digitos)
    eco.loc[eco["cpf_norm"].str.len() != 11, "cpf_norm"] = None
    eco["cpf_ok"] = eco["cpf_norm"].apply(cpf_dv_valido)
    eco["nome_norm"] = eco["full_name"].apply(norm_texto)
    eco["cidade_limpa"] = eco["city"].apply(
        lambda x: None if pd.isna(x) or str(x).strip().upper() in ("", "N/A", "NULL") else str(x).strip()
    )
    eco["uf_limpa"] = eco["state"].fillna("").str.strip().str.upper().replace({"": None})
    eco["dt_cad"] = pd.to_datetime(eco["created_at"], utc=True).dt.tz_convert("America/Sao_Paulo").dt.date

    # Deduplicação residual de CPF no e-commerce (3 casos)
    eco_ord = eco.sort_values(["cpf_ok", "customer_id"], ascending=[False, True]).copy()
    eco_ord["chave_ec"] = np.where(
        eco_ord["cpf_norm"].notna(),
        "CPF:" + eco_ord["cpf_norm"].fillna(""),
        "ID:" + eco_ord["customer_id"].astype(str),
    )
    canon_ec = eco_ord.drop_duplicates("chave_ec", keep="first").set_index("chave_ec")["customer_id"]
    eco_ord["id_ecom_canonico"] = eco_ord["chave_ec"].map(canon_ec)
    mapa_ecom_id = dict(zip(eco_ord["customer_id"], eco_ord["id_ecom_canonico"]))
    eco_dedup = eco_ord[eco_ord["customer_id"] == eco_ord["id_ecom_canonico"]].copy()
    n_dup_ecom_removidas = n_eco_bruto - len(eco_dedup)

    # RDT-02: Unificação vetorizada por CPF normalizado (11 dígitos)
    cols_leg = ["ID_CLIENTE", "cpf_norm", "cpf_ok", "nome_norm", "cidade_limpa", "uf_limpa", "dt_cad"]
    cols_eco = ["customer_id", "cpf_norm", "cpf_ok", "nome_norm", "cidade_limpa", "uf_limpa", "dt_cad"]

    leg_com_cpf = leg_dedup.loc[leg_dedup["cpf_norm"].notna(), cols_leg]
    leg_sem_cpf = leg_dedup.loc[leg_dedup["cpf_norm"].isna(), cols_leg]
    eco_com_cpf = eco_dedup.loc[eco_dedup["cpf_norm"].notna(), cols_eco]
    eco_sem_cpf = eco_dedup.loc[eco_dedup["cpf_norm"].isna(), cols_eco]

    m = pd.merge(leg_com_cpf, eco_com_cpf, on="cpf_norm", how="outer", suffixes=("_leg", "_eco"))
    tem_leg = m["ID_CLIENTE"].notna()
    tem_eco = m["customer_id"].notna()

    dt_leg = pd.to_datetime(m["dt_cad_leg"])
    dt_eco = pd.to_datetime(m["dt_cad_eco"])
    dt_min = dt_leg.where(dt_eco.isna() | (dt_leg <= dt_eco), dt_eco).dt.date

    cpf_ok_unif = (
        m["cpf_ok_eco"].astype("boolean").fillna(False)
        | m["cpf_ok_leg"].astype("boolean").fillna(False)
    ).astype("boolean")

    nome_unif = (
        m["nome_norm_eco"].replace("", np.nan)
        .fillna(m["nome_norm_leg"].replace("", np.nan))
        .fillna("CLIENTE SEM NOME")
    )

    df_com_cpf = pd.DataFrame({
        "cpf_normalizado": m["cpf_norm"],
        "cpf_valido": cpf_ok_unif,
        "nome_padronizado": nome_unif,
        "cidade": m["cidade_limpa_eco"].fillna(m["cidade_limpa_leg"]),
        "uf": m["uf_limpa_eco"].fillna(m["uf_limpa_leg"]),
        "dt_primeiro_cadastro": dt_min,
        "id_legado": m["ID_CLIENTE"].astype("Int64"),
        "id_ecommerce": m["customer_id"].astype("Int64"),
        "origem_unificacao": np.where(tem_leg & tem_eco, "AMBOS", np.where(tem_leg, "LEGADO", "ECOM")),
        "regra_pareamento": "CPF_EXATO_11D",
    })

    df_leg_sc = pd.DataFrame({
        "cpf_normalizado": pd.Series([None] * len(leg_sem_cpf), dtype="object"),
        "cpf_valido": pd.Series([pd.NA] * len(leg_sem_cpf), dtype="boolean"),
        "nome_padronizado": leg_sem_cpf["nome_norm"].replace("", "CLIENTE SEM NOME").values,
        "cidade": leg_sem_cpf["cidade_limpa"].values,
        "uf": leg_sem_cpf["uf_limpa"].values,
        "dt_primeiro_cadastro": leg_sem_cpf["dt_cad"].values,
        "id_legado": leg_sem_cpf["ID_CLIENTE"].astype("Int64").values,
        "id_ecommerce": pd.Series([pd.NA] * len(leg_sem_cpf), dtype="Int64"),
        "origem_unificacao": "LEGADO",
        "regra_pareamento": "SEM_CPF_ISOLADO",
    })

    df_eco_sc = pd.DataFrame({
        "cpf_normalizado": pd.Series([None] * len(eco_sem_cpf), dtype="object"),
        "cpf_valido": pd.Series([pd.NA] * len(eco_sem_cpf), dtype="boolean"),
        "nome_padronizado": eco_sem_cpf["nome_norm"].replace("", "CLIENTE SEM NOME").values,
        "cidade": eco_sem_cpf["cidade_limpa"].values,
        "uf": eco_sem_cpf["uf_limpa"].values,
        "dt_primeiro_cadastro": eco_sem_cpf["dt_cad"].values,
        "id_legado": pd.Series([pd.NA] * len(eco_sem_cpf), dtype="Int64"),
        "id_ecommerce": eco_sem_cpf["customer_id"].astype("Int64").values,
        "origem_unificacao": "ECOM",
        "regra_pareamento": "SEM_CPF_ISOLADO",
    })

    df_cli = pd.concat([df_com_cpf, df_leg_sc, df_eco_sc], ignore_index=True)
    df_cli["cliente_temp_id"] = np.arange(1, len(df_cli) + 1, dtype=np.int64)

    grava_temp(df_cli, "dim_cliente_temp", dw, dtypes={"dt_primeiro_cadastro": Date()})

    canon_leg_to_sk = df_cli.dropna(subset=["id_legado"]).set_index("id_legado")["cliente_temp_id"].to_dict()
    canon_eco_to_sk = df_cli.dropna(subset=["id_ecommerce"]).set_index("id_ecommerce")["cliente_temp_id"].to_dict()
    raw_leg_to_sk = {raw_id: canon_leg_to_sk[can_id] for raw_id, can_id in mapa_legado_id.items()}
    raw_eco_to_sk = {raw_id: canon_eco_to_sk[can_id] for raw_id, can_id in mapa_ecom_id.items()}

    n_ambos = int((df_cli["origem_unificacao"] == "AMBOS").sum())
    n_ambos_dv_inv = int(((df_cli["origem_unificacao"] == "AMBOS") & (df_cli["cpf_valido"] == False)).sum())
    n_sem_cpf = int(df_cli["cpf_normalizado"].isna().sum())

    qa.igual("duplicatas internas legado removidas", n_dup_legado_removidas, 2250,
             "RDT-03: 47.250 cadastros devem reduzir para 45.000 clientes únicos no legado")
    qa.entre("clientes unificados AMBOS", n_ambos, 12000, 13000,
             "RDT-02: pareamento exato por CPF normalizado entre sistemas")
    qa.unico("cpf_normalizado único quando preenchido", df_cli["cpf_normalizado"].dropna(),
             "nenhum CPF pode gerar duas linhas na dim_cliente")

    print(f"[RDT-03] Legado: {n_leg_bruto:,d} -> {len(leg_dedup):,d} únicos (-{n_dup_legado_removidas:,d} dup) | Ecom: -{n_dup_ecom_removidas:,d} dup")
    print(f"[RDT-02] dim_cliente_temp: {len(df_cli):,d} clientes | AMBOS={n_ambos:,d} (DV inválido={n_ambos_dv_inv:,d}) | SEM_CPF={n_sem_cpf:,d} ({time.perf_counter()-t0:.1f}s)")
    return raw_leg_to_sk, raw_eco_to_sk


# ===========================================================================
# RDT-07 — Conformação da Taxonomia de Produtos
# ===========================================================================
def transforma_produtos(dw, qa):
    t0 = time.perf_counter()
    cats = pd.read_sql("SELECT category_id, name, parent_id FROM stg.ecom_category", dw)
    cat_nome = cats.set_index("category_id")["name"].to_dict()
    cat_pai = cats.set_index("category_id")["parent_id"].to_dict()

    eco_prod = pd.read_sql("SELECT * FROM stg.ecom_product", dw)
    leg_prod = pd.read_sql("SELECT * FROM stg.legado_produtos", dw)

    def resolve_cat_ecom(cid):
        if pd.isna(cid):
            return ("Não Classificado", None)
        cid = int(cid)
        pai = cat_pai.get(cid)
        if pd.isna(pai):
            return (cat_nome[cid], None)
        return (cat_nome[int(pai)], cat_nome[cid])

    res_eco = eco_prod["category_id"].apply(resolve_cat_ecom)
    df_eco_p = pd.DataFrame({
        "sku": eco_prod["sku"],
        "descricao": eco_prod["title"].str.strip(),
        "categoria_nivel1": [x[0] for x in res_eco],
        "categoria_nivel2": [x[1] for x in res_eco],
        "categoria_origem": eco_prod["category_id"].map(cat_nome),
        "preco_referencia": pd.to_numeric(eco_prod["list_price"], errors="coerce"),
        "ativo": eco_prod["active"].astype(bool),
        "id_legado": pd.Series([pd.NA] * len(eco_prod), dtype="Int64"),
        "id_ecommerce": eco_prod["product_id"].astype("Int64"),
        "origem": "ECOM",
    })

    mapa_legado_cat = {
        "FERRAMENTAS": ("Ferramentas", None),
        "FERRAMENTAS E CONSTRUCAO": ("Ferramentas", None),
        "CASA": ("Casa e Decoração", None),
        "CASA E DECORACAO": ("Casa e Decoração", None),
        "MOVEIS": ("Casa e Decoração", "Móveis"),
        "TELEVISORES": ("Áudio e TV", "Televisores"),
        "AUDIO/VIDEO": ("Áudio e TV", None),
        "TV E SOM": ("Áudio e TV", None),
        "ESPORTE": ("Esporte e Lazer", None),
        "ESPORTES E LAZER": ("Esporte e Lazer", None),
        "TELEFONIA": ("Telefonia", None),
        "CELULARES": ("Telefonia", "Smartphones"),
        "CELULAR/SMARTPHONE": ("Telefonia", "Smartphones"),
        "INFORMATICA": ("Informática", None),
        "INFO": ("Informática", None),
        "INFORMATICA E GAMES": ("Informática", None),
        "GAMES": ("Games", None),
        "GAMES E CONSOLES": ("Games", "Consoles"),
        "ELETRO": ("Eletrodomésticos", None),
        "ELETRODOMESTICOS": ("Eletrodomésticos", None),
        "ELETRO-DOMESTICOS": ("Eletrodomésticos", None),
        "OUTROS": ("Não Classificado", None),
        "DIVERSOS": ("Não Classificado", None),
        "": ("Não Classificado", None),
    }

    cat_norm_leg = leg_prod["CATEGORIA"].apply(norm_texto)
    nao_mapeadas = set(cat_norm_leg.unique()) - set(mapa_legado_cat.keys())
    qa.igual("categorias legado sem mapeamento", len(nao_mapeadas), 0,
             f"RDT-07: todas as categorias do legado devem ser mapeadas ({nao_mapeadas})")

    res_leg = cat_norm_leg.map(mapa_legado_cat)
    df_leg_p = pd.DataFrame({
        "sku": "LEG-" + leg_prod["ID_PRODUTO"].astype(int).astype(str),
        "descricao": leg_prod["DESCRICAO"].str.strip(),
        "categoria_nivel1": [x[0] for x in res_leg],
        "categoria_nivel2": [x[1] for x in res_leg],
        "categoria_origem": leg_prod["CATEGORIA"].replace({"": None}),
        "preco_referencia": pd.to_numeric(leg_prod["PRECO_TABELA"], errors="coerce"),
        "ativo": leg_prod["ATIVO"].str.upper() == "S",
        "id_legado": leg_prod["ID_PRODUTO"].astype("Int64"),
        "id_ecommerce": pd.Series([pd.NA] * len(leg_prod), dtype="Int64"),
        "origem": "LEGADO",
    })

    df_prod = pd.concat([df_eco_p, df_leg_p], ignore_index=True)
    df_prod["produto_temp_id"] = np.arange(1, len(df_prod) + 1, dtype=np.int64)
    grava_temp(df_prod, "dim_produto_temp", dw)

    n_nao_class = int((df_leg_p["categoria_nivel1"] == "Não Classificado").sum())
    n_ambig = int((cat_norm_leg == "INFORMATICA E GAMES").sum())
    qa.sem_nulos("categoria_nivel1 sem nulos", df_prod["categoria_nivel1"],
                 "todo produto conformado deve ter categoria_nivel1")
    print(f"[RDT-07] dim_produto_temp: {len(df_prod):,d} produtos | Não Classificado={n_nao_class} | Ambíguo 'informatica e games'={n_ambig} ({time.perf_counter()-t0:.1f}s)")

    mapa_prod_leg = df_prod.loc[df_prod["origem"] == "LEGADO"].set_index("id_legado")["produto_temp_id"].to_dict()
    mapa_prod_eco = df_prod.loc[df_prod["origem"] == "ECOM"].set_index("id_ecommerce")["produto_temp_id"].to_dict()
    mapa_sku_to_prod = df_prod.set_index("sku")["produto_temp_id"].to_dict()
    return mapa_prod_leg, mapa_prod_eco, mapa_sku_to_prod


# ===========================================================================
# RDT-04 — Conformação de Status e Canais
# ===========================================================================
def transforma_status_e_canal(dw, qa):
    df_st = pd.DataFrame([
        {"status_origem": "ENTREGUE",         "sistema": "LEGADO", "status_conformado": "ENTREGUE",    "motivo_cancelamento": None},
        {"status_origem": "CANCELADO",        "sistema": "LEGADO", "status_conformado": "CANCELADO",   "motivo_cancelamento": "NAO_DISTINGUIDO_ORIGEM"},
        {"status_origem": "EM TRANSITO",      "sistema": "LEGADO", "status_conformado": "EM_TRANSITO", "motivo_cancelamento": None},
        {"status_origem": "SEPARACAO",        "sistema": "LEGADO", "status_conformado": "SEPARACAO",   "motivo_cancelamento": None},
        {"status_origem": "delivered",        "sistema": "ECOM",   "status_conformado": "ENTREGUE",    "motivo_cancelamento": None},
        {"status_origem": "canceled",         "sistema": "ECOM",   "status_conformado": "CANCELADO",   "motivo_cancelamento": "CANCELAMENTO_PEDIDO"},
        {"status_origem": "payment_declined", "sistema": "ECOM",   "status_conformado": "CANCELADO",   "motivo_cancelamento": "RECUSA_PAGAMENTO"},
        {"status_origem": "shipped",          "sistema": "ECOM",   "status_conformado": "EM_TRANSITO", "motivo_cancelamento": None},
        {"status_origem": "processing",       "sistema": "ECOM",   "status_conformado": "SEPARACAO",   "motivo_cancelamento": None},
    ])
    df_st["status_temp_id"] = np.arange(1, len(df_st) + 1, dtype=np.int64)
    grava_temp(df_st, "dim_status_temp", dw)

    df_cn = pd.DataFrame([
        {"canal_origem": "LOJA",        "canal_conformado": "FISICO",         "sistema": "LEGADO"},
        {"canal_origem": "TELEVENDAS",  "canal_conformado": "TELEVENDAS",     "sistema": "LEGADO"},
        {"canal_origem": "SITE",        "canal_conformado": "ONLINE_PROPRIO", "sistema": "LEGADO"},
        {"canal_origem": "web",         "canal_conformado": "ONLINE_PROPRIO", "sistema": "ECOM"},
        {"canal_origem": "app",         "canal_conformado": "ONLINE_PROPRIO", "sistema": "ECOM"},
        {"canal_origem": "marketplace", "canal_conformado": "MARKETPLACE",    "sistema": "ECOM"},
    ])
    df_cn["canal_temp_id"] = np.arange(1, len(df_cn) + 1, dtype=np.int64)
    grava_temp(df_cn, "dim_canal_temp", dw)

    mapa_st = {(r["sistema"], r["status_origem"]): int(r["status_temp_id"]) for _, r in df_st.iterrows()}
    mapa_cn = {(r["sistema"], r["canal_origem"]): int(r["canal_temp_id"]) for _, r in df_cn.iterrows()}
    print("[RDT-04] dim_status_temp (9 mapeamentos) e dim_canal_temp (6 mapeamentos) gravados.")
    return mapa_st, mapa_cn


# ===========================================================================
# RDT-05, RDT-06, RDT-08, RDT-09 — Pedidos e Itens Conformados
# ===========================================================================
def transforma_pedidos_e_itens(dw, qa, raw_leg_to_sk, raw_eco_to_sk, mapa_prod_leg, mapa_prod_eco, mapa_st, mapa_cn):
    t0 = time.perf_counter()
    ped_leg = pd.read_sql("SELECT * FROM stg.legado_pedidos", dw)
    itm_leg = pd.read_sql("SELECT * FROM stg.legado_itens_pedido", dw)
    ped_eco = pd.read_sql("SELECT * FROM stg.ecom_orders", dw)
    itm_eco = pd.read_sql("SELECT * FROM stg.ecom_order_item", dw)

    # --- RDT-06: Desconto sentinela -1 no legado ---
    itm_leg["qtd"] = pd.to_numeric(itm_leg["QTD"], errors="coerce").fillna(0).astype(int)
    itm_leg["vl_unit"] = pd.to_numeric(itm_leg["VL_UNITARIO"], errors="coerce").fillna(0.0)
    vl_desc_raw = pd.to_numeric(itm_leg["VL_DESCONTO"], errors="coerce").fillna(0.0)
    itm_leg["desconto_nao_informado"] = vl_desc_raw < 0
    itm_leg["vl_desc"] = np.where(vl_desc_raw < 0, 0.0, vl_desc_raw)
    itm_leg["vl_bruto"] = (itm_leg["qtd"] * itm_leg["vl_unit"]).round(2)
    itm_leg["vl_linha"] = (itm_leg["vl_bruto"] - itm_leg["vl_desc"]).round(2)
    n_desc_sentinela = int(itm_leg["desconto_nao_informado"].sum())

    ped_leg_ids = set(ped_leg["ID_PEDIDO"])
    agg_leg = (
        itm_leg[itm_leg["ID_PEDIDO"].isin(ped_leg_ids)]
        .groupby("ID_PEDIDO", as_index=False)
        .agg(qtd_itens=("qtd", "sum"), valor_mercadoria=("vl_bruto", "sum"), valor_desconto=("vl_desc", "sum"))
    )

    # --- RDT-08 e RDT-09: Datas e Fuso Horário no Legado ---
    dt_ped_leg_utc = (
        pd.to_datetime(ped_leg["DT_PEDIDO"], errors="coerce")
        .dt.tz_localize("America/Sao_Paulo")
        .dt.tz_convert("UTC")
    )
    dt_ent_raw = pd.to_datetime(ped_leg["DT_ENTREGA"], errors="coerce")
    sentinela_1900 = dt_ent_raw == pd.Timestamp("1900-01-01 00:00:00")
    dt_ent_leg_utc = (
        dt_ent_raw.mask(sentinela_1900, pd.NaT)
        .dt.tz_localize("America/Sao_Paulo")
        .dt.tz_convert("UTC")
    )
    inv_leg = dt_ent_leg_utc.notna() & (dt_ent_leg_utc < dt_ped_leg_utc)
    dt_ent_leg_utc = dt_ent_leg_utc.mask(inv_leg, pd.NaT)

    data_ped_leg_sk = dt_ped_leg_utc.dt.tz_convert("America/Sao_Paulo").dt.date
    data_ent_leg_sk = dt_ent_leg_utc.dt.tz_convert("America/Sao_Paulo").dt.date
    dias_ent_leg = np.floor((dt_ent_leg_utc - dt_ped_leg_utc).dt.total_seconds() / 86400.0).astype("Int64")

    df_p_leg = ped_leg[["ID_PEDIDO", "ID_CLIENTE", "STATUS", "CANAL", "VALOR_FRETE", "VALOR_TOTAL"]].merge(
        agg_leg, on="ID_PEDIDO", how="left"
    )
    df_p_leg["id_origem"] = "LEG-" + df_p_leg["ID_PEDIDO"].astype(int).astype(str)
    df_p_leg["sistema_origem"] = "LEGADO"
    df_p_leg["cliente_temp_id"] = df_p_leg["ID_CLIENTE"].map(raw_leg_to_sk).astype("Int64")
    df_p_leg["data_pedido_sk"] = data_ped_leg_sk.values
    df_p_leg["data_entrega_sk"] = data_ent_leg_sk.values
    df_p_leg["canal_temp_id"] = [mapa_cn[("LEGADO", c)] for c in df_p_leg["CANAL"]]
    df_p_leg["status_temp_id"] = [mapa_st[("LEGADO", s)] for s in df_p_leg["STATUS"]]
    df_p_leg["qtd_itens"] = df_p_leg["qtd_itens"].fillna(0).astype(int)
    df_p_leg["valor_mercadoria"] = df_p_leg["valor_mercadoria"].fillna(0.0).round(2)
    df_p_leg["valor_desconto"] = df_p_leg["valor_desconto"].fillna(0.0).round(2)
    df_p_leg["valor_frete"] = pd.to_numeric(df_p_leg["VALOR_FRETE"], errors="coerce").fillna(0.0).round(2)
    df_p_leg["valor_total"] = (df_p_leg["valor_mercadoria"] + df_p_leg["valor_frete"] - df_p_leg["valor_desconto"]).round(2)
    df_p_leg["dias_entrega"] = dias_ent_leg.values
    df_p_leg["entrega_sem_data"] = sentinela_1900.values
    df_p_leg["data_entrega_invalida"] = inv_leg.values
    df_p_leg["frete_negativo"] = (df_p_leg["valor_frete"] < 0).values

    # --- E-commerce ---
    itm_eco["qtd"] = pd.to_numeric(itm_eco["quantity"], errors="coerce").fillna(0).astype(int)
    itm_eco["vl_unit"] = pd.to_numeric(itm_eco["unit_price"], errors="coerce").fillna(0.0)
    itm_eco["vl_desc"] = pd.to_numeric(itm_eco["discount"], errors="coerce").fillna(0.0)
    itm_eco["vl_bruto"] = (itm_eco["qtd"] * itm_eco["vl_unit"]).round(2)
    itm_eco["vl_linha"] = (itm_eco["vl_bruto"] - itm_eco["vl_desc"]).round(2)

    ped_eco_ids = set(ped_eco["order_id"])
    agg_eco = (
        itm_eco[itm_eco["order_id"].isin(ped_eco_ids)]
        .groupby("order_id", as_index=False)
        .agg(qtd_itens=("qtd", "sum"), valor_mercadoria=("vl_bruto", "sum"), valor_desconto=("vl_desc", "sum"))
    )

    dt_ped_eco_utc = pd.to_datetime(ped_eco["placed_at"], utc=True)
    dt_ent_eco_utc = pd.to_datetime(ped_eco["delivered_at"], utc=True)
    inv_eco = dt_ent_eco_utc.notna() & (dt_ent_eco_utc < dt_ped_eco_utc)
    dt_ent_eco_utc = dt_ent_eco_utc.mask(inv_eco, pd.NaT)

    data_ped_eco_utc_date = dt_ped_eco_utc.dt.date
    data_ped_eco_sk = dt_ped_eco_utc.dt.tz_convert("America/Sao_Paulo").dt.date
    n_mudaram_dia_fuso = int((data_ped_eco_utc_date != data_ped_eco_sk).sum())
    n_cruzaram_corte = int(
        ((data_ped_eco_utc_date.astype(str) == "2025-07-01") & (data_ped_eco_sk.astype(str) == "2025-06-30")).sum()
    )

    data_ent_eco_sk = dt_ent_eco_utc.dt.tz_convert("America/Sao_Paulo").dt.date
    dias_ent_eco = np.floor((dt_ent_eco_utc - dt_ped_eco_utc).dt.total_seconds() / 86400.0).astype("Int64")

    df_p_eco = ped_eco[["order_id", "customer_id", "status", "channel", "freight_amount", "total_amount"]].merge(
        agg_eco, on="order_id", how="left"
    )
    df_p_eco["id_origem"] = "ECOM-" + df_p_eco["order_id"].astype(int).astype(str)
    df_p_eco["sistema_origem"] = "ECOM"
    df_p_eco["cliente_temp_id"] = df_p_eco["customer_id"].map(raw_eco_to_sk).astype("Int64")
    df_p_eco["data_pedido_sk"] = data_ped_eco_sk.values
    df_p_eco["data_entrega_sk"] = data_ent_eco_sk.values
    df_p_eco["canal_temp_id"] = [mapa_cn[("ECOM", c)] for c in df_p_eco["channel"]]
    df_p_eco["status_temp_id"] = [mapa_st[("ECOM", s)] for s in df_p_eco["status"]]
    df_p_eco["qtd_itens"] = df_p_eco["qtd_itens"].fillna(0).astype(int)
    df_p_eco["valor_mercadoria"] = df_p_eco["valor_mercadoria"].fillna(0.0).round(2)
    df_p_eco["valor_desconto"] = df_p_eco["valor_desconto"].fillna(0.0).round(2)
    df_p_eco["valor_frete"] = pd.to_numeric(df_p_eco["freight_amount"], errors="coerce").fillna(0.0).round(2)
    df_p_eco["valor_total"] = (df_p_eco["valor_mercadoria"] + df_p_eco["valor_frete"] - df_p_eco["valor_desconto"]).round(2)
    df_p_eco["dias_entrega"] = dias_ent_eco.values
    df_p_eco["entrega_sem_data"] = False
    df_p_eco["data_entrega_invalida"] = inv_eco.values
    df_p_eco["frete_negativo"] = (df_p_eco["valor_frete"] < 0).values

    cols_ped = [
        "id_origem", "sistema_origem", "cliente_temp_id", "data_pedido_sk", "data_entrega_sk",
        "canal_temp_id", "status_temp_id", "qtd_itens", "valor_mercadoria", "valor_frete",
        "valor_desconto", "valor_total", "dias_entrega",
        "entrega_sem_data", "data_entrega_invalida", "frete_negativo",
    ]
    df_pedidos = pd.concat([df_p_leg[cols_ped], df_p_eco[cols_ped]], ignore_index=True)
    df_pedidos["pedido_temp_id"] = np.arange(1, len(df_pedidos) + 1, dtype=np.int64)
    grava_temp(
        df_pedidos,
        "fato_pedido_temp",
        dw,
        dtypes={"data_pedido_sk": Date(), "data_entrega_sk": Date()},
    )

    # Itens vetorizados (preserva órfãos com pedido_temp_id = NA para RDT-10 na Semana 3)
    ids_ped_leg = df_pedidos.loc[df_pedidos["sistema_origem"] == "LEGADO", "pedido_temp_id"].values
    ids_ped_eco = df_pedidos.loc[df_pedidos["sistema_origem"] == "ECOM", "pedido_temp_id"].values
    mapa_ped_leg = dict(zip(df_p_leg["ID_PEDIDO"].values, ids_ped_leg))
    mapa_ped_eco = dict(zip(df_p_eco["order_id"].values, ids_ped_eco))

    df_i_leg = pd.DataFrame({
        "id_item_origem": "LEG-" + itm_leg["ID_ITEM"].astype(int).astype(str),
        "id_pedido_origem": "LEG-" + itm_leg["ID_PEDIDO"].astype(int).astype(str),
        "sistema_origem": "LEGADO",
        "pedido_temp_id": itm_leg["ID_PEDIDO"].map(mapa_ped_leg).astype("Int64"),
        "produto_temp_id": itm_leg["ID_PRODUTO"].map(mapa_prod_leg).astype("Int64"),
        "quantidade": itm_leg["qtd"],
        "valor_unitario": itm_leg["vl_unit"].round(2),
        "valor_desconto": itm_leg["vl_desc"].round(2),
        "valor_linha": itm_leg["vl_linha"],
        "desconto_nao_informado": itm_leg["desconto_nao_informado"],
    })

    df_i_eco = pd.DataFrame({
        "id_item_origem": "ECOM-" + itm_eco["order_item_id"].astype(int).astype(str),
        "id_pedido_origem": "ECOM-" + itm_eco["order_id"].astype(int).astype(str),
        "sistema_origem": "ECOM",
        "pedido_temp_id": itm_eco["order_id"].map(mapa_ped_eco).astype("Int64"),
        "produto_temp_id": itm_eco["product_id"].map(mapa_prod_eco).astype("Int64"),
        "quantidade": itm_eco["qtd"],
        "valor_unitario": itm_eco["vl_unit"].round(2),
        "valor_desconto": itm_eco["vl_desc"].round(2),
        "valor_linha": itm_eco["vl_linha"],
        "desconto_nao_informado": False,
    })

    df_itens = pd.concat([df_i_leg, df_i_eco], ignore_index=True)
    grava_temp(df_itens, "fato_item_temp", dw)

    # Asserções
    qa.igual("descontos sentinela -1 zerados", int((df_itens["valor_desconto"] < 0).sum()), 0,
             "RDT-06: nenhum item pode manter VL_DESCONTO < 0")
    qa.igual("pedidos sem cliente", int(df_pedidos["cliente_temp_id"].isna().sum()), 0,
             "RDT-02/03: 100% dos pedidos devem mapear para um cliente na dimensão")
    dias_validos = df_pedidos["dias_entrega"].dropna()
    qa.maior_igual("prazo entrega não negativo", int(dias_validos.min()), 0,
                   "RDT-08: dias_entrega >= 0 para todo pedido com entrega válida")

    soma_leg_dw = float(df_p_leg["valor_total"].sum())
    soma_leg_orig = float(pd.to_numeric(ped_leg["VALOR_TOTAL"]).sum())
    diff_leg_pct = abs(soma_leg_dw - soma_leg_orig) / soma_leg_orig * 100.0

    soma_eco_dw = float(df_p_eco["valor_total"].sum())
    soma_eco_orig_conf = float((pd.to_numeric(ped_eco["total_amount"]) + pd.to_numeric(ped_eco["freight_amount"])).sum())
    diff_eco_pct = abs(soma_eco_dw - soma_eco_orig_conf) / soma_eco_orig_conf * 100.0

    qa.entre("reconciliação financeira legado (%)", round(diff_leg_pct, 6), 0.0, 0.1,
             "RDT-05: diferença deve ser <= 0.1%")
    qa.entre("reconciliação financeira e-commerce (%)", round(diff_eco_pct, 6), 0.0, 0.1,
             "RDT-05: diferença conformada deve ser <= 0.1%")

    n_itens_orfaos = int(df_itens["pedido_temp_id"].isna().sum())
    print(f"[RDT-05] Reconciliação Legado: DW={soma_leg_dw:,.2f} vs Origem={soma_leg_orig:,.2f} (diff={diff_leg_pct:.6f}%)")
    print(f"[RDT-05] Reconciliação E-com : DW={soma_eco_dw:,.2f} vs Origem+Frete={soma_eco_orig_conf:,.2f} (diff={diff_eco_pct:.6f}%)")
    print(f"[RDT-06] Itens desconto -1 -> 0: {n_desc_sentinela:,d} | Pedidos frete < 0: {int(df_pedidos['frete_negativo'].sum()):,d} (Leg={int(df_p_leg['frete_negativo'].sum())}, Eco={int(df_p_eco['frete_negativo'].sum())})")
    print(f"[RDT-08] Sentinela 1900-01-01={int(sentinela_1900.sum()):,d} | Entregas invertidas anuladas={int(inv_leg.sum()+inv_eco.sum()):,d} (Leg={int(inv_leg.sum())}, Eco={int(inv_eco.sum())}) | Itens órfãos marcados={n_itens_orfaos:,d}")
    print(f"[RDT-09] Fuso E-com UTC->BRT: {n_mudaram_dia_fuso:,d} pedidos mudaram de dia calendário ({n_cruzaram_corte} cruzaram a data de corte 30/06->01/07) ({time.perf_counter()-t0:.1f}s)")

    mapa_ped_id = dict(zip(df_pedidos["id_origem"].values, df_pedidos["pedido_temp_id"].values))
    mapa_ped_cli = dict(zip(df_pedidos["id_origem"].values, df_pedidos["cliente_temp_id"].values))
    return mapa_ped_id, mapa_ped_cli


# ===========================================================================
# RDT-08, RDT-09, RDT-13 — Conformação de SAC e Avaliações
# ===========================================================================
def transforma_sac_e_avaliacoes(dw, qa, mapa_ped_id, mapa_ped_cli, mapa_sku_to_prod):
    t0 = time.perf_counter()

    # --- SAC ---
    sac = pd.read_sql("SELECT * FROM stg.sac_chamados", dw)
    n_sac_bruto = len(sac)
    cols_negocio = [c for c in sac.columns if not c.startswith("_")]
    sac_dedup = sac.drop_duplicates(subset=cols_negocio).copy()
    n_sac_dup = n_sac_bruto - len(sac_dedup)

    mapa_motivos = {
        "PRODUTO AVARIADO": "Produto Avariado",
        "ATRASO NA ENTREGA": "Atraso na Entrega",
        "ATRASO ENTREGA": "Atraso na Entrega",
        "PRODUTO NAO RECEBIDO": "Produto Não Recebido",
        "DEVOLUCAO": "Devolução",
        "TROCA DE PRODUTO": "Troca de Produto",
        "TROCA": "Troca de Produto",
        "ESTORNO NAO REALIZADO": "Estorno Não Realizado",
        "CANCELAMENTO A PEDIDO DO CLIENTE": "Cancelamento a Pedido do Cliente",
        "CANCELAMENTO CLIENTE": "Cancelamento a Pedido do Cliente",
        "ENDERECO INCORRETO": "Endereço Incorreto",
        "COBRANCA INDEVIDA": "Cobrança Indevida",
        "PRODUTO COM DEFEITO": "Produto com Defeito",
        "DUVIDA SOBRE PAGAMENTO": "Dúvida sobre Pagamento",
        "ELOGIO": "Elogio",
    }

    motivo_raw = sac_dedup["motivo"].fillna("")
    reiteracao = motivo_raw.str.contains("\n", regex=False)
    motivo_base = motivo_raw.str.split("\n").str[0].apply(norm_texto)
    motivo_conf = motivo_base.map(mapa_motivos).fillna("Outros")

    nota_num = pd.to_numeric(sac_dedup["nota_satisfacao"], errors="coerce")
    n_nota_zero = int((nota_num == 0).sum())
    nota_limpa = nota_num.where(nota_num.isin([1, 2, 3, 4, 5]), np.nan).astype("Int64")

    dt_ab = pd.to_datetime(sac_dedup["data_abertura"], format="%d/%m/%Y", errors="coerce").dt.date
    dt_fe = pd.to_datetime(sac_dedup["data_fechamento"], format="%d/%m/%Y", errors="coerce").dt.date
    horas = pd.to_numeric(sac_dedup["tempo_resolucao_horas"].str.replace(",", ".", regex=False), errors="coerce")
    fech_presente = pd.Series(dt_fe).notna().values
    n_horas_neg = int((horas < 0).sum())
    n_horas_aberto = int((~fech_presente).sum())
    horas_limpa = horas.where((horas >= 0) & fech_presente, np.nan).round(2)

    prefixo_sac = sac_dedup["origem_sistema"].map({"LEGADO": "LEG", "ECOM": "ECOM"})
    id_ped_comp = prefixo_sac + "-" + sac_dedup["id_pedido_origem"].str.strip()

    df_sac_temp = pd.DataFrame({
        "protocolo": sac_dedup["protocolo"].str.strip().values,
        "id_pedido_origem": id_ped_comp.values,
        "pedido_temp_id": id_ped_comp.map(mapa_ped_id).astype("Int64").values,
        "cliente_temp_id": id_ped_comp.map(mapa_ped_cli).astype("Int64").values,
        "data_abertura_sk": dt_ab.values,
        "data_fechamento_sk": dt_fe.values,
        "canal": sac_dedup["canal"].str.strip().str.upper().values,
        "motivo_conformado": motivo_conf.values,
        "reiteracao_contato": reiteracao.values,
        "nota_satisfacao": nota_limpa.values,
        "horas_resolucao": horas_limpa.values,
    })
    grava_temp(
        df_sac_temp,
        "fato_atendimento_temp",
        dw,
        dtypes={"data_abertura_sk": Date(), "data_fechamento_sk": Date()},
    )

    qa.unico("protocolo único em fato_atendimento_temp", df_sac_temp["protocolo"],
             "deduplicação exata deve garantir 1 linha por protocolo")
    qa.igual("SAC sem pedido órfão", int(df_sac_temp["pedido_temp_id"].isna().sum()), 0,
             "100% dos protocolos SAC devem ligar a um pedido válido")

    # --- AVALIAÇÕES ---
    aval = pd.read_sql("SELECT * FROM stg.aval_reviews", dw)
    ref_ped = pd.Series([json.loads(s).get("ref") for s in aval["order"]])
    sku_prod = pd.Series([json.loads(s).get("sku") for s in aval["product"]])

    # RDT-09: Parsing vetorizado de timestamps mistos (com fuso vs sem fuso)
    tem_fuso = aval["submitted_at"].str.contains(r"(?:Z|[+-]\d{2}:\d{2})$", regex=True, na=False)
    ts_utc = pd.Series(pd.NaT, index=aval.index, dtype="datetime64[ns, UTC]")
    ts_utc.loc[tem_fuso] = pd.to_datetime(aval.loc[tem_fuso, "submitted_at"], format="ISO8601", utc=True)
    ts_utc.loc[~tem_fuso] = (
        pd.to_datetime(aval.loc[~tem_fuso, "submitted_at"], format="ISO8601")
        .dt.tz_localize("America/Sao_Paulo")
        .dt.tz_convert("UTC")
    )
    data_sk = ts_utc.dt.tz_convert("America/Sao_Paulo").dt.date

    rating_num = pd.to_numeric(aval["rating"], errors="coerce")
    rating_limpo = rating_num.where(rating_num.isin([1, 2, 3, 4, 5]), np.nan).astype("Int64")

    mapa_bool = {True: True, False: False, "True": True, "False": False, "true": True, "false": False}
    verif = aval["verified_purchase"].map(mapa_bool).astype("boolean")
    votos = pd.to_numeric(aval["helpful_votes"], errors="coerce").astype("Int64")

    df_aval_temp = pd.DataFrame({
        "review_id": aval["review_id"].str.strip().values,
        "id_pedido_origem": ref_ped.values,
        "pedido_temp_id": ref_ped.map(mapa_ped_id).astype("Int64").values,
        "sku_origem": sku_prod.values,
        "produto_temp_id": sku_prod.map(mapa_sku_to_prod).astype("Int64").values,
        "data_sk": data_sk.values,
        "nota": rating_limpo.values,
        "compra_verificada": verif.values,
        "votos_uteis": votos.values,
    })
    grava_temp(df_aval_temp, "fato_avaliacao_temp", dw, dtypes={"data_sk": Date()})

    qa.unico("review_id único em fato_avaliacao_temp", df_aval_temp["review_id"],
             "1 linha por review_id")
    qa.igual("avaliações sem pedido órfão", int(df_aval_temp["pedido_temp_id"].isna().sum()), 0,
             "100% das avaliações devem ligar a um pedido")
    qa.igual("avaliações sem produto órfão", int(df_aval_temp["produto_temp_id"].isna().sum()), 0,
             "100% das avaliações devem ligar a um produto (via SKU- ou LEG-)")

    print(f"[SAC/AVAL] SAC: {n_sac_bruto:,d} -> {len(df_sac_temp):,d} (-{n_sac_dup:,d} dup | nota 0->{n_nota_zero:,d} NULL | horas neg={n_horas_neg} | abertos={n_horas_aberto:,d} | reiteração={int(reiteracao.sum()):,d})")
    print(f"[SAC/AVAL] Avaliações: {len(df_aval_temp):,d} conformadas | sem fuso localizadas={int((~tem_fuso).sum()):,d} ({time.perf_counter()-t0:.1f}s)")


if __name__ == "__main__":
    t_inicio = time.perf_counter()
    print("=== ETAPA 2 — TRANSFORMAÇÃO E CONFORMAÇÃO ===")
    dw = eng_dw()
    qa = Suite(etapa="02_transformacao")

    raw_leg_to_sk, raw_eco_to_sk = transforma_clientes(dw, qa)
    mapa_prod_leg, mapa_prod_eco, mapa_sku_to_prod = transforma_produtos(dw, qa)
    mapa_st, mapa_cn = transforma_status_e_canal(dw, qa)
    mapa_ped_id, mapa_ped_cli = transforma_pedidos_e_itens(
        dw, qa, raw_leg_to_sk, raw_eco_to_sk, mapa_prod_leg, mapa_prod_eco, mapa_st, mapa_cn
    )
    transforma_sac_e_avaliacoes(dw, qa, mapa_ped_id, mapa_ped_cli, mapa_sku_to_prod)

    qa.registrar(dw)
    qa.imprimir()
    print(f"Tempo total da Etapa 2: {time.perf_counter() - t_inicio:.1f}s")