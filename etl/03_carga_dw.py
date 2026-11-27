#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ETAPA 3 — CARGA NO DATA WAREHOUSE E VERIFICAÇÃO (Fichas RDT-10 a RDT-13)

Popula o esquema estrela oficial `dw.*` preservando todas as chaves primárias,
chaves estrangeiras, constraints e índices definidos em `01_schema_dw.sql`.
Isola itens órfãos em `qa.quarentena_itens_orfaos` e executa a reconciliação
financeira oficial comparando `dw.fato_pedido` diretamente com as origens.
"""

import time
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import text

from config import eng_dw, eng_mysql, eng_origem
from qualidade.assercoes import Suite


def limpa_dw(dw):
    with dw.begin() as cx:
        cx.execute(text("""
            TRUNCATE TABLE
                dw.fato_avaliacao,
                dw.fato_atendimento,
                dw.fato_item_pedido,
                dw.fato_pedido,
                dw.dim_cliente,
                dw.dim_produto,
                dw.dim_canal,
                dw.dim_status,
                dw.dim_tempo
            RESTART IDENTITY CASCADE
        """))


def carrega_dim_tempo(dw, ini=date(2022, 1, 1), fim=date(2026, 12, 31)):
    MESES = [
        "janeiro", "fevereiro", "março", "abril", "maio", "junho",
        "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
    ]
    linhas = []
    d = ini
    while d <= fim:
        linhas.append(dict(
            data_sk=d,
            ano=d.year,
            trimestre=(d.month - 1) // 3 + 1,
            mes=d.month,
            dia=d.day,
            dia_semana=d.isoweekday(),
            nome_mes=MESES[d.month - 1],
            eh_fim_semana=d.isoweekday() >= 6,
        ))
        d += timedelta(days=1)

    df = pd.DataFrame(linhas)
    df.to_sql("dim_tempo", dw, schema="dw", if_exists="append", index=False, method="multi", chunksize=1000)
    print(f"  [DIM] dw.dim_tempo   : {len(df):>10,d} datas ({ini} .. {fim})")
    return len(df)


def carrega_dimensoes(dw, qa):
    with dw.begin() as cx:
        # 1. dim_cliente
        cx.execute(text("""
            INSERT INTO dw.dim_cliente (
                cliente_sk, cpf_normalizado, cpf_valido, nome_padronizado,
                cidade, uf, dt_primeiro_cadastro, id_legado, id_ecommerce,
                origem_unificacao, regra_pareamento
            )
            SELECT
                cliente_temp_id::BIGINT,
                cpf_normalizado::CHAR(11),
                cpf_valido::BOOLEAN,
                nome_padronizado::TEXT,
                cidade::TEXT,
                uf::CHAR(2),
                dt_primeiro_cadastro::DATE,
                id_legado::INT,
                id_ecommerce::BIGINT,
                origem_unificacao::TEXT,
                regra_pareamento::TEXT
            FROM stg.dim_cliente_temp
        """))
        cx.execute(text(
            "SELECT setval(pg_get_serial_sequence('dw.dim_cliente', 'cliente_sk'), "
            "COALESCE((SELECT MAX(cliente_sk) FROM dw.dim_cliente), 1))"
        ))

        # 2. dim_produto
        cx.execute(text("""
            INSERT INTO dw.dim_produto (
                produto_sk, sku, descricao, categoria_nivel1, categoria_nivel2,
                categoria_origem, preco_referencia, ativo, id_legado, id_ecommerce, origem
            )
            SELECT
                produto_temp_id::BIGINT,
                sku::TEXT,
                descricao::TEXT,
                categoria_nivel1::TEXT,
                categoria_nivel2::TEXT,
                categoria_origem::TEXT,
                preco_referencia::NUMERIC(12,2),
                ativo::BOOLEAN,
                id_legado::INT,
                id_ecommerce::BIGINT,
                origem::TEXT
            FROM stg.dim_produto_temp
        """))
        cx.execute(text(
            "SELECT setval(pg_get_serial_sequence('dw.dim_produto', 'produto_sk'), "
            "COALESCE((SELECT MAX(produto_sk) FROM dw.dim_produto), 1))"
        ))

        # 3. dim_canal
        cx.execute(text("""
            INSERT INTO dw.dim_canal (canal_sk, canal_origem, canal_conformado, sistema)
            SELECT canal_temp_id::INT, canal_origem::TEXT, canal_conformado::TEXT, sistema::TEXT
            FROM stg.dim_canal_temp
        """))
        cx.execute(text(
            "SELECT setval(pg_get_serial_sequence('dw.dim_canal', 'canal_sk'), "
            "COALESCE((SELECT MAX(canal_sk) FROM dw.dim_canal), 1))"
        ))

        # 4. dim_status
        cx.execute(text("""
            INSERT INTO dw.dim_status (
                status_sk, status_origem, sistema, status_conformado, motivo_cancelamento
            )
            SELECT
                status_temp_id::INT, status_origem::TEXT, sistema::TEXT,
                status_conformado::TEXT, motivo_cancelamento::TEXT
            FROM stg.dim_status_temp
        """))
        cx.execute(text(
            "SELECT setval(pg_get_serial_sequence('dw.dim_status', 'status_sk'), "
            "COALESCE((SELECT MAX(status_sk) FROM dw.dim_status), 1))"
        ))

    with dw.connect() as cx:
        for tb in ["dim_cliente", "dim_produto", "dim_canal", "dim_status"]:
            n_dw = int(cx.execute(text(f"SELECT COUNT(*) FROM dw.{tb}")).scalar())
            n_stg = int(cx.execute(text(f"SELECT COUNT(*) FROM stg.{tb}_temp")).scalar())
            qa.igual(f"volumetria dw.{tb}", n_dw, n_stg, f"carga integral de stg.{tb}_temp")
            print(f"  [DIM] dw.{tb:<12s}: {n_dw:>10,d} linhas")


def carrega_fato_pedido(dw, qa):
    with dw.begin() as cx:
        cx.execute(text("""
            INSERT INTO dw.fato_pedido (
                pedido_sk, id_origem, sistema_origem, cliente_sk,
                data_pedido_sk, data_entrega_sk, canal_sk, status_sk,
                qtd_itens, valor_mercadoria, valor_frete, valor_desconto,
                valor_total, dias_entrega
            )
            SELECT
                pedido_temp_id::BIGINT,
                id_origem::TEXT,
                sistema_origem::TEXT,
                cliente_temp_id::BIGINT,
                data_pedido_sk::DATE,
                data_entrega_sk::DATE,
                canal_temp_id::INT,
                status_temp_id::INT,
                qtd_itens::INT,
                valor_mercadoria::NUMERIC(12,2),
                valor_frete::NUMERIC(12,2),
                valor_desconto::NUMERIC(12,2),
                valor_total::NUMERIC(12,2),
                dias_entrega::INT
            FROM stg.fato_pedido_temp
        """))
        cx.execute(text(
            "SELECT setval(pg_get_serial_sequence('dw.fato_pedido', 'pedido_sk'), "
            "COALESCE((SELECT MAX(pedido_sk) FROM dw.fato_pedido), 1))"
        ))

    with dw.connect() as cx:
        n_dw = int(cx.execute(text("SELECT COUNT(*) FROM dw.fato_pedido")).scalar())
        n_stg = int(cx.execute(text("SELECT COUNT(*) FROM stg.fato_pedido_temp")).scalar())
        n_dist = int(cx.execute(text(
            "SELECT COUNT(DISTINCT (id_origem, sistema_origem)) FROM dw.fato_pedido"
        )).scalar())
        min_dias = cx.execute(text(
            "SELECT MIN(dias_entrega) FROM dw.fato_pedido WHERE data_entrega_sk IS NOT NULL"
        )).scalar()
        n_ped_sem_cpf = int(cx.execute(text("""
            SELECT COUNT(*) FROM dw.fato_pedido p
            JOIN dw.dim_cliente c ON c.cliente_sk = p.cliente_sk
            WHERE c.cpf_normalizado IS NULL
        """)).scalar())
        n_cli_orfaos = int(cx.execute(text("""
            SELECT COUNT(*) FROM dw.fato_pedido p
            LEFT JOIN dw.dim_cliente c ON c.cliente_sk = p.cliente_sk
            WHERE c.cliente_sk IS NULL
        """)).scalar())

    qa.igual("volumetria dw.fato_pedido", n_dw, n_stg, "RDT-11: todos os 410.000 pedidos carregados")
    qa.igual("grao dw.fato_pedido unico", n_dist, n_dw, "RDT-11: 1 linha por (id_origem, sistema_origem)")
    qa.igual("pedidos sem cliente no DW", n_cli_orfaos, 0, "RDT-12: integridade referencial cliente_sk")
    qa.maior_igual("prazo_nao_negativo", int(min_dias), 0, "dias_entrega >= 0 quando entregue")
    print(f"  [FAT] dw.fato_pedido     : {n_dw:>10,d} linhas (de clientes sem CPF preservados={n_ped_sem_cpf:,d})")


def carrega_fato_item_e_quarentena(dw, qa):
    with dw.begin() as cx:
        # Tabela de quarentena para auditoria dos itens órfãos (RDT-10)
        cx.execute(text("DROP TABLE IF EXISTS qa.quarentena_itens_orfaos"))
        cx.execute(text("""
            CREATE TABLE qa.quarentena_itens_orfaos AS
            SELECT
                id_item_origem,
                id_pedido_origem,
                sistema_origem,
                produto_temp_id::BIGINT AS produto_sk,
                quantidade::INT,
                valor_unitario::NUMERIC(12,2),
                valor_desconto::NUMERIC(12,2),
                valor_linha::NUMERIC(12,2),
                'PEDIDO_ORIGEM_INEXISTENTE'::TEXT AS motivo_quarentena
            FROM stg.fato_item_temp
            WHERE pedido_temp_id IS NULL
        """))

        # Carga dos itens válidos na fato oficial (RDT-10 / RDT-11)
        cx.execute(text("""
            INSERT INTO dw.fato_item_pedido (
                pedido_sk, produto_sk, quantidade,
                valor_unitario, valor_desconto, valor_linha
            )
            SELECT
                pedido_temp_id::BIGINT,
                produto_temp_id::BIGINT,
                quantidade::INT,
                valor_unitario::NUMERIC(12,2),
                valor_desconto::NUMERIC(12,2),
                valor_linha::NUMERIC(12,2)
            FROM stg.fato_item_temp
            WHERE pedido_temp_id IS NOT NULL
        """))

    with dw.connect() as cx:
        n_stg = int(cx.execute(text("SELECT COUNT(*) FROM stg.fato_item_temp")).scalar())
        n_dw = int(cx.execute(text("SELECT COUNT(*) FROM dw.fato_item_pedido")).scalar())
        n_quar = int(cx.execute(text("SELECT COUNT(*) FROM qa.quarentena_itens_orfaos")).scalar())
        quar_det = pd.read_sql(text("""
            SELECT sistema_origem, COUNT(*) AS qtd_itens,
                   ROUND(SUM(valor_linha), 2) AS valor_quarentena
            FROM qa.quarentena_itens_orfaos
            GROUP BY sistema_origem ORDER BY sistema_origem
        """), cx)
        n_orfaos_dw = int(cx.execute(text("""
            SELECT COUNT(*) FROM dw.fato_item_pedido i
            LEFT JOIN dw.fato_pedido p ON p.pedido_sk = i.pedido_sk
            WHERE p.pedido_sk IS NULL
        """)).scalar())

    qa.igual("conservacao itens (dw + quarentena)", n_dw + n_quar, n_stg,
             "RDT-10: nenhum item perdido entre stg, dw e quarentena")
    qa.igual("itens orfaos em dw.fato_item_pedido", n_orfaos_dw, 0,
             "RDT-10: 0 chaves orfas na tabela fato oficial")
    print(f"  [FAT] dw.fato_item_pedido: {n_dw:>10,d} linhas | Quarentena={n_quar:,d}")
    print("\n  Detalhe da Quarentena (RDT-10):")
    print(quar_det.to_string(index=False))


def carrega_fatos_auxiliares(dw, qa):
    with dw.begin() as cx:
        cx.execute(text("""
            INSERT INTO dw.fato_atendimento (
                protocolo, cliente_sk, pedido_sk, data_abertura_sk,
                data_fechamento_sk, canal, motivo_conformado,
                nota_satisfacao, horas_resolucao
            )
            SELECT
                protocolo::TEXT,
                cliente_temp_id::BIGINT,
                pedido_temp_id::BIGINT,
                data_abertura_sk::DATE,
                data_fechamento_sk::DATE,
                canal::TEXT,
                motivo_conformado::TEXT,
                nota_satisfacao::INT,
                horas_resolucao::NUMERIC(10,2)
            FROM stg.fato_atendimento_temp
        """))

        cx.execute(text("""
            INSERT INTO dw.fato_avaliacao (
                review_id, pedido_sk, produto_sk, data_sk,
                nota, compra_verificada, votos_uteis
            )
            SELECT
                review_id::TEXT,
                pedido_temp_id::BIGINT,
                produto_temp_id::BIGINT,
                data_sk::DATE,
                nota::INT,
                compra_verificada::BOOLEAN,
                votos_uteis::INT
            FROM stg.fato_avaliacao_temp
        """))

    with dw.connect() as cx:
        n_sac = int(cx.execute(text("SELECT COUNT(*) FROM dw.fato_atendimento")).scalar())
        n_sac_sem_ped = int(cx.execute(text("SELECT COUNT(*) FROM dw.fato_atendimento WHERE pedido_sk IS NULL")).scalar())
        n_sac_sem_cli = int(cx.execute(text("SELECT COUNT(*) FROM dw.fato_atendimento WHERE cliente_sk IS NULL")).scalar())

        # Diagnóstico RDT-13: quantos SAC têm cpf_cliente divergente do cliente dono do pedido
        sac_cpf_diag = pd.read_sql(text("""
            WITH sac_uniq AS (
                SELECT DISTINCT protocolo, regexp_replace(COALESCE(cpf_cliente, ''), '[^0-9]', '', 'g') AS cpf_sac
                FROM stg.sac_chamados
            )
            SELECT
                COUNT(*) AS total_sac,
                SUM(CASE WHEN c.cpf_normalizado IS NULL THEN 1 ELSE 0 END) AS cliente_pedido_sem_cpf,
                SUM(CASE WHEN c.cpf_normalizado IS NOT NULL AND c.cpf_normalizado = s.cpf_sac THEN 1 ELSE 0 END) AS cpf_bate_exato,
                SUM(CASE WHEN c.cpf_normalizado IS NOT NULL AND c.cpf_normalizado <> s.cpf_sac THEN 1 ELSE 0 END) AS cpf_diverge_do_pedido
            FROM dw.fato_atendimento a
            JOIN sac_uniq s ON s.protocolo = a.protocolo
            JOIN dw.dim_cliente c ON c.cliente_sk = a.cliente_sk
        """), cx)

        n_aval = int(cx.execute(text("SELECT COUNT(*) FROM dw.fato_avaliacao")).scalar())
        n_aval_sem_ped = int(cx.execute(text("SELECT COUNT(*) FROM dw.fato_avaliacao WHERE pedido_sk IS NULL")).scalar())
        n_aval_sem_prod = int(cx.execute(text("SELECT COUNT(*) FROM dw.fato_avaliacao WHERE produto_sk IS NULL")).scalar())

        # Diagnóstico RDT-13: avaliações ligadas a pedidos cancelados ou produto não presente nos itens do pedido
        aval_diag = pd.read_sql(text("""
            WITH itens_unicos AS (
                SELECT DISTINCT pedido_sk, produto_sk
                FROM dw.fato_item_pedido
            )
            SELECT
                COUNT(*) AS total_aval,
                SUM(CASE WHEN s.status_conformado = 'CANCELADO' THEN 1 ELSE 0 END) AS aval_pedido_cancelado,
                SUM(CASE WHEN iu.pedido_sk IS NULL THEN 1 ELSE 0 END) AS aval_prod_fora_do_pedido
            FROM dw.fato_avaliacao av
            JOIN dw.fato_pedido p ON p.pedido_sk = av.pedido_sk
            JOIN dw.dim_status s ON s.status_sk = p.status_sk
            LEFT JOIN itens_unicos iu
                   ON iu.pedido_sk = av.pedido_sk AND iu.produto_sk = av.produto_sk
        """), cx)

    qa.igual("volumetria dw.fato_atendimento", n_sac, 95000, "RDT-13: 95.000 protocolos únicos carregados")
    qa.igual("SAC sem pedido_sk no DW", n_sac_sem_ped, 0, "RDT-13: 100% dos atendimentos ligados a pedido")
    qa.igual("SAC sem cliente_sk no DW", n_sac_sem_cli, 0, "RDT-13: 100% dos atendimentos ligados a cliente via pedido")
    qa.igual("volumetria dw.fato_avaliacao", n_aval, 160000, "RDT-13: 160.000 avaliações carregadas")
    qa.igual("avaliacoes sem pedido_sk no DW", n_aval_sem_ped, 0, "RDT-13: 100% ligadas a pedido")
    qa.igual("avaliacoes sem produto_sk no DW", n_aval_sem_prod, 0, "RDT-13: 100% ligadas a produto")

    print(f"  [FAT] dw.fato_atendimento: {n_sac:>10,d} linhas")
    print(f"  [FAT] dw.fato_avaliacao  : {n_aval:>10,d} linhas")
    print("\n  Diagnóstico cruzado SAC (RDT-13):")
    print(sac_cpf_diag.to_string(index=False))
    print("\n  Diagnóstico cruzado Avaliações (RDT-13):")
    print(aval_diag.to_string(index=False))


def reconciliacao_financeira_oficial(dw, qa):
    """Compara somas no DW diretamente contra os bancos de origem (exigência <= 0,1%)."""
    eng_my = eng_mysql()
    eng_pg = eng_origem()

    with eng_my.connect() as cx:
        orig_leg_total = float(cx.execute(text("SELECT SUM(VALOR_TOTAL) FROM PEDIDOS")).scalar())

    with eng_pg.connect() as cx:
        row = cx.execute(text(
            "SELECT SUM(total_amount) AS liq, SUM(total_amount + freight_amount) AS conf FROM shop.orders"
        )).fetchone()
        orig_eco_liq = float(row[0])
        orig_eco_conf = float(row[1])

    with dw.connect() as cx:
        df_dw = pd.read_sql(text("""
            SELECT sistema_origem,
                   COUNT(*) AS qtd_pedidos,
                   SUM(valor_mercadoria - valor_desconto) AS soma_liq_merc,
                   SUM(valor_frete) AS soma_frete,
                   SUM(valor_total) AS soma_total
            FROM dw.fato_pedido
            GROUP BY sistema_origem
        """), cx).set_index("sistema_origem")

        soma_itens_dw = float(cx.execute(text("SELECT SUM(valor_linha) FROM dw.fato_item_pedido")).scalar())

    dw_leg_tot = float(df_dw.loc["LEGADO", "soma_total"])
    dw_eco_tot = float(df_dw.loc["ECOM", "soma_total"])
    dw_eco_liq = float(df_dw.loc["ECOM", "soma_liq_merc"])
    dw_ped_liq_all = float(df_dw["soma_liq_merc"].sum())

    diff_leg_pct = abs(dw_leg_tot - orig_leg_total) / orig_leg_total * 100.0
    diff_eco_conf_pct = abs(dw_eco_tot - orig_eco_conf) / orig_eco_conf * 100.0
    diff_eco_liq_pct = abs(dw_eco_liq - orig_eco_liq) / orig_eco_liq * 100.0
    diff_itens_ped = abs(soma_itens_dw - dw_ped_liq_all)

    qa.entre("reconciliacao oficial DW vs MySQL (%)", round(diff_leg_pct, 6), 0.0, 0.1,
             "Semana 3: soma valor_total LEGADO no DW deve ficar dentro de 0,1% da origem MySQL")
    qa.entre("reconciliacao oficial DW vs ECOM conformado (%)", round(diff_eco_conf_pct, 6), 0.0, 0.1,
             "Semana 3: soma valor_total ECOM no DW deve ficar dentro de 0,1% de (total_amount+freight) na origem")
    qa.entre("reconciliacao oficial DW vs ECOM mercadoria liq (%)", round(diff_eco_liq_pct, 6), 0.0, 0.1,
             "Semana 3: soma (valor_mercadoria-valor_desconto) ECOM deve ficar dentro de 0,1% de total_amount")
    qa.entre("consistencia interna fato_item vs fato_pedido (R$)", round(diff_itens_ped, 2), 0.0, 0.05,
             "RDT-11: soma de valor_linha nos itens deve igualar mercadoria liquida nos pedidos")

    print("\n=== RECONCILIAÇÃO FINANCEIRA OFICIAL (DW vs ORIGENS DIRETAS) ===")
    print(f"  LEGADO valor_total      : DW = R$ {dw_leg_tot:>15,.2f} | MySQL Origem      = R$ {orig_leg_total:>15,.2f} | diff = {diff_leg_pct:.6f}%")
    print(f"  ECOM   valor_total      : DW = R$ {dw_eco_tot:>15,.2f} | PG (total+frete)  = R$ {orig_eco_conf:>15,.2f} | diff = {diff_eco_conf_pct:.6f}%")
    print(f"  ECOM   mercadoria liq.  : DW = R$ {dw_eco_liq:>15,.2f} | PG (total_amount) = R$ {orig_eco_liq:>15,.2f} | diff = {diff_eco_liq_pct:.6f}%")
    print(f"  INTERNO Itens x Pedidos : Itens = R$ {soma_itens_dw:>12,.2f} | Pedidos liq.      = R$ {dw_ped_liq_all:>15,.2f} | diff = R$ {diff_itens_ped:.2f}")


if __name__ == "__main__":
    t0 = time.perf_counter()
    print("=== ETAPA 3 — CARGA DO ESQUEMA ESTRELA (DW) ===")
    dw = eng_dw()
    qa = Suite(etapa="03_carga_dw")

    limpa_dw(dw)
    carrega_dim_tempo(dw)
    carrega_dimensoes(dw, qa)
    carrega_fato_pedido(dw, qa)
    carrega_fato_item_e_quarentena(dw, qa)
    carrega_fatos_auxiliares(dw, qa)
    reconciliacao_financeira_oficial(dw, qa)

    qa.registrar(dw)
    qa.imprimir()
    print(f"Tempo total da Etapa 3: {time.perf_counter() - t0:.1f}s")