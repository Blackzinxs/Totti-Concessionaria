"""Teste estendido opcional e leilão mensal da Totti Concessionária.

Este módulo não processa pagamentos e não substitui contrato/termo assinado.
As regras comerciais são registradas no banco para fins acadêmicos e operacionais.
"""
from datetime import date, datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
import hmac
import secrets

from flask import Blueprint, abort, redirect, render_template, request, session, url_for


FUSO_LOCAL = ZoneInfo("America/Sao_Paulo")

def parse_data_br(valor):
    """Aceita DD/MM/AAAA e, por compatibilidade, AAAA-MM-DD."""
    valor = (valor or "").strip()
    if not valor:
        raise ValueError("Data vazia")
    try:
        if "/" in valor:
            d, m, a = valor.split("/")
            return date(int(a), int(m), int(d))
        return date.fromisoformat(valor)
    except Exception as exc:
        raise ValueError("Data inválida") from exc



def criar_experiencias_blueprint(conectar):
    bp = Blueprint("experiencias", __name__)

    def perfis_sessao():
        atuais = session.get("usuario_perfis") or []
        if isinstance(atuais, str):
            atuais = [atuais]
        if not atuais and session.get("usuario_perfil"):
            atuais = [session.get("usuario_perfil")]
        return set(atuais)

    def exigir(perfis):
        if not session.get("usuario_id"):
            abort(401)
        if not perfis_sessao().intersection(set(perfis)):
            abort(403)

    def token():
        return session.setdefault("csrf_experiencias", secrets.token_urlsafe(32))

    def proteger_post():
        recebido = request.form.get("csrf_token", "")
        if not hmac.compare_digest(recebido, token()):
            abort(400, "Token de formulário inválido. Atualize a página.")

    def dinheiro(raw):
        try:
            texto = str(raw).strip()
            if "," in texto and "." in texto:
                if texto.rfind(",") > texto.rfind("."):
                    texto = texto.replace(".", "").replace(",", ".")
                else:
                    texto = texto.replace(",", "")
            elif "," in texto:
                texto = texto.replace(",", ".")
            valor = Decimal(texto)
            if not valor.is_finite() or valor <= 0 or valor.as_tuple().exponent < -2:
                raise ValueError
            return valor
        except (ValueError, InvalidOperation):
            abort(400, "Informe um valor monetário positivo com até duas casas decimais.")

    def carro(cursor, id_veiculo, bloqueio=False):
        sql = """
            SELECT
                v.id_veiculo,
                ma.nome,
                mo.nome,
                v.ano_modelo,
                v.preco_venda,
                v.status,
                v.placa,
                v.cor,
                v.imagem
            FROM veiculos v
            JOIN modelos mo ON mo.id_modelo = v.id_modelo
            JOIN marcas ma ON ma.id_marca = mo.id_marca
            WHERE v.id_veiculo = %s
        """
        if bloqueio:
            sql += " FOR UPDATE OF v"
        cursor.execute(sql, (id_veiculo,))
        return cursor.fetchone()

    def diaria_configurada(cursor, id_veiculo):
        cursor.execute(
            """
            SELECT valor_diaria, habilitado
            FROM veiculos_diarias
            WHERE id_veiculo = %s
            """,
            (id_veiculo,),
        )
        return cursor.fetchone()

    def responsavel_automatico(cursor):
        """Distribui a solicitação entre usuários internos ativos.

        Prioriza vendedores e, em seguida, administradores e superuser.
        Entre usuários do mesmo nível, escolhe quem possui menos testes
        ativos atribuídos.
        """
        cursor.execute(
            """
            SELECT
                u.id_usuario,
                u.nome,
                MIN(CASE up.perfil
                    WHEN 'Vendedor' THEN 1
                    WHEN 'Administrador' THEN 2
                    ELSE 3
                END) AS prioridade,
                COUNT(DISTINCT t.id_teste) AS carga
            FROM usuarios u
            JOIN usuarios_perfis up
                ON up.id_usuario = u.id_usuario
               AND up.perfil IN ('Vendedor','Administrador','Superuser')
            LEFT JOIN testes_estendidos t
                ON t.id_responsavel = u.id_usuario
               AND t.status IN ('Solicitado','Aguardando aceite','Aprovado','Em uso')
            WHERE u.ativo = TRUE
            GROUP BY u.id_usuario, u.nome
            ORDER BY
                COUNT(DISTINCT t.id_teste) ASC,
                MIN(CASE up.perfil
                    WHEN 'Vendedor' THEN 1
                    WHEN 'Administrador' THEN 2
                    ELSE 3
                END),
                u.id_usuario
            LIMIT 1
            """
        )
        return cursor.fetchone()

    # ========================================================
    # TESTE ESTENDIDO - CLIENTE
    # ========================================================

    @bp.route("/testar/<int:id_veiculo>", methods=["GET", "POST"])
    def solicitar_teste(id_veiculo):
        exigir({"Cliente"})

        id_cliente = session.get("id_cliente")
        if not id_cliente:
            abort(403, "Usuário não está vinculado a um cliente.")

        con = conectar()
        try:
            with con.cursor() as cursor:
                veiculo = carro(cursor, id_veiculo)
                if not veiculo:
                    abort(404)

                preco_venda = veiculo[4]
                teste_disponivel = bool(
                    veiculo[5] == "Disponível"
                    and preco_venda is not None
                    and Decimal(preco_venda) > 0
                )
                valor_diaria = (
                    (Decimal(preco_venda) * Decimal("0.001")).quantize(Decimal("0.01"))
                    if teste_disponivel
                    else None
                )

                if request.method == "POST":
                    recebido = request.form.get("csrf_token", "")
                    if not hmac.compare_digest(recebido, token()):
                        return redirect(
                            url_for(
                                "experiencias.solicitar_teste",
                                id_veiculo=id_veiculo,
                                erro="A página expirou. Atualize a tela e envie a solicitação novamente."
                            )
                        )

                    if not teste_disponivel:
                        return redirect(
                            url_for(
                                "experiencias.solicitar_teste",
                                id_veiculo=id_veiculo,
                                erro="Este veículo não está disponível para Teste Estendido."
                            )
                        )

                    try:
                        inicio = parse_data_br(request.form.get("data_inicio", ""))
                        fim = parse_data_br(request.form.get("data_fim", ""))
                    except (ValueError, TypeError):
                        return redirect(
                            url_for(
                                "experiencias.solicitar_teste",
                                id_veiculo=id_veiculo,
                                erro="Informe as duas datas no formato DD/MM/AAAA."
                            )
                        )

                    hoje_local = datetime.now(FUSO_LOCAL).date()
                    if inicio < hoje_local:
                        return redirect(
                            url_for(
                                "experiencias.solicitar_teste",
                                id_veiculo=id_veiculo,
                                erro="A data inicial deve ser hoje ou uma data futura."
                            )
                        )

                    if fim < inicio:
                        return redirect(
                            url_for(
                                "experiencias.solicitar_teste",
                                id_veiculo=id_veiculo,
                                erro="A data de término não pode ser anterior à data de início."
                            )
                        )

                    dias = (fim - inicio).days + 1
                    if not 1 <= dias <= 30:
                        return redirect(
                            url_for(
                                "experiencias.solicitar_teste",
                                id_veiculo=id_veiculo,
                                erro="O Teste Estendido deve ter entre 1 e 30 dias."
                            )
                        )

                    if request.form.get("aceito") != "sim":
                        return redirect(
                            url_for(
                                "experiencias.solicitar_teste",
                                id_veiculo=id_veiculo,
                                erro="Marque a opção de aceite das condições antes de enviar."
                            )
                        )

                    cursor.execute(
                        """
                        SELECT 1
                        FROM testes_estendidos
                        WHERE id_veiculo = %s
                          AND status IN ('Solicitado','Aguardando aceite','Aprovado','Em uso')
                        LIMIT 1
                        """,
                        (id_veiculo,),
                    )
                    if cursor.fetchone():
                        return redirect(
                            url_for(
                                "experiencias.solicitar_teste",
                                id_veiculo=id_veiculo,
                                erro="Este veículo já possui um Teste Estendido em andamento ou aguardando análise."
                            )
                        )

                    cursor.execute(
                        """
                        SELECT 1
                        FROM leiloes_totti
                        WHERE id_veiculo = %s
                          AND status IN ('Programado','Aberto')
                        LIMIT 1
                        """,
                        (id_veiculo,),
                    )
                    if cursor.fetchone():
                        return redirect(
                            url_for(
                                "experiencias.solicitar_teste",
                                id_veiculo=id_veiculo,
                                erro="Este veículo está reservado para um leilão e não pode ser solicitado para teste agora."
                            )
                        )

                    responsavel = responsavel_automatico(cursor)
                    if not responsavel:
                        return redirect(
                            url_for(
                                "experiencias.solicitar_teste",
                                id_veiculo=id_veiculo,
                                erro="Não há um responsável interno disponível para receber esta solicitação."
                            )
                        )

                    cursor.execute(
                        """
                        INSERT INTO testes_estendidos (
                            id_veiculo,
                            id_usuario,
                            id_cliente,
                            id_responsavel,
                            responsavel_atribuido_em,
                            inicio_previsto,
                            dias_solicitados,
                            valor_diaria,
                            termo_aceito_em,
                            observacoes
                        )
                        VALUES (%s,%s,%s,%s,now(),%s,%s,%s,now(),%s)
                        RETURNING id_teste
                        """,
                        (
                            id_veiculo,
                            session["usuario_id"],
                            id_cliente,
                            responsavel[0],
                            inicio,
                            dias,
                            valor_diaria,
                            request.form.get("observacoes", "")[:1000],
                        ),
                    )
                    con.commit()
                    return redirect(
                        url_for(
                            "experiencias.meus_testes",
                            sucesso="Solicitação de Teste Estendido enviada com sucesso."
                        )
                    )

            return render_template(
                "totti_teste_solicitar.html",
                v=veiculo,
                valor_diaria=valor_diaria,
                teste_disponivel=teste_disponivel,
                hoje=datetime.now(FUSO_LOCAL).date().isoformat(),
                percentual_diaria="0,10%",
                csrf_token=token(),
            )

        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    @bp.route("/meus-testes/<int:id_teste>/aceitar-diaria", methods=["POST"])
    def aceitar_diaria(id_teste):
        """Mantido para compatibilidade com solicitações antigas que aguardavam aceite de diária."""
        exigir({"Cliente"})
        proteger_post()

        if request.form.get("aceito") != "sim":
            abort(400, "Confirme a aceitação da diária.")

        con = conectar()
        try:
            with con.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT status, valor_diaria
                    FROM testes_estendidos
                    WHERE id_teste = %s AND id_usuario = %s
                    FOR UPDATE
                    """,
                    (id_teste, session["usuario_id"]),
                )
                teste = cursor.fetchone()
                if not teste:
                    abort(404)
                if teste[0] != "Aguardando aceite" or teste[1] is None:
                    abort(409)

                cursor.execute(
                    """
                    UPDATE testes_estendidos
                    SET status = 'Aprovado',
                        diaria_aceita_em = now(),
                        atualizado_em = now()
                    WHERE id_teste = %s
                    """,
                    (id_teste,),
                )
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

        return redirect(url_for("experiencias.meus_testes"))

    @bp.route("/meus-testes")
    def meus_testes():
        exigir({"Cliente"})

        con = conectar()
        try:
            with con.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        t.id_teste,
                        ma.nome,
                        mo.nome,
                        t.inicio_previsto,
                        (t.inicio_previsto + (GREATEST(t.dias_solicitados, 1) - 1) * INTERVAL '1 day')::date AS fim_previsto,
                        t.dias_solicitados,
                        t.status,
                        t.valor_diaria,
                        t.valor_taxa,
                        t.taxa_dispensada,
                        t.danos_relatados,
                        v.placa,
                        t.saida_em,
                        t.devolucao_em,
                        r.nome AS responsavel_nome,
                        r.perfil AS responsavel_perfil
                    FROM testes_estendidos t
                    JOIN veiculos v ON v.id_veiculo = t.id_veiculo
                    JOIN modelos mo ON mo.id_modelo = v.id_modelo
                    JOIN marcas ma ON ma.id_marca = mo.id_marca
                    LEFT JOIN usuarios r ON r.id_usuario = t.id_responsavel
                    WHERE t.id_usuario = %s
                    ORDER BY t.criado_em DESC
                    """,
                    (session["usuario_id"],),
                )
                linhas = cursor.fetchall()

            return render_template(
                "totti_meus_testes.html",
                linhas=linhas,
                csrf_token=token(),
            )
        finally:
            con.close()

    # ========================================================
    # TESTE ESTENDIDO - ADMINISTRAÇÃO
    # ========================================================

    @bp.route("/admin/testes")
    def admin_testes():
        exigir({"Superuser", "Administrador", "Vendedor"})

        perfis = perfis_sessao()
        perfil = "Administrador" if "Administrador" in perfis or "Superuser" in perfis else ("Vendedor" if "Vendedor" in perfis else session.get("usuario_perfil"))
        con = conectar()
        try:
            with con.cursor() as cursor:
                sql = """
                    SELECT
                        t.id_teste,
                        t.id_veiculo,
                        COALESCE(c.nome, c.razao_social) AS cliente,
                        ma.nome,
                        mo.nome,
                        v.placa,
                        t.inicio_previsto,
                        (t.inicio_previsto + (GREATEST(t.dias_solicitados, 1) - 1) * INTERVAL '1 day')::date AS fim_previsto,
                        t.dias_solicitados,
                        t.status,
                        t.valor_diaria,
                        t.saida_em,
                        t.devolucao_em,
                        t.valor_taxa,
                        t.taxa_dispensada,
                        t.danos_relatados,
                        r.nome AS responsavel_nome,
                        r.perfil AS responsavel_perfil
                    FROM testes_estendidos t
                    JOIN clientes c ON c.id_cliente = t.id_cliente
                    JOIN veiculos v ON v.id_veiculo = t.id_veiculo
                    JOIN modelos mo ON mo.id_modelo = v.id_modelo
                    JOIN marcas ma ON ma.id_marca = mo.id_marca
                    LEFT JOIN usuarios r ON r.id_usuario = t.id_responsavel
                """
                params = []
                if perfil == "Vendedor":
                    sql += " WHERE t.id_responsavel = %s "
                    params.append(session["usuario_id"])
                sql += " ORDER BY t.criado_em DESC LIMIT 300 "
                cursor.execute(sql, params)
                linhas = cursor.fetchall()

            return render_template(
                "totti_admin_testes.html",
                linhas=linhas,
                csrf_token=token(),
                perfil=perfil,
            )
        finally:
            con.close()

    @bp.route("/admin/testes/<int:id_teste>/acao", methods=["POST"])
    def admin_acao_teste(id_teste):
        exigir({"Superuser", "Administrador", "Vendedor"})
        proteger_post()

        acao = request.form.get("acao")
        if acao not in {"aprovar", "recusar", "saida", "devolucao", "encerrar"}:
            abort(400)

        con = conectar()
        try:
            with con.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT
                        id_veiculo,
                        status,
                        valor_diaria,
                        saida_em,
                        devolucao_em,
                        dias_solicitados,
                        id_responsavel
                    FROM testes_estendidos
                    WHERE id_teste = %s
                    FOR UPDATE
                    """,
                    (id_teste,),
                )
                teste = cursor.fetchone()
                if not teste:
                    abort(404)

                perfis = perfis_sessao()
                if "Vendedor" in perfis and not perfis.intersection({"Administrador", "Superuser"}) and teste[6] != session.get("usuario_id"):
                    abort(403, "Esta solicitação está atribuída a outro responsável.")

                veiculo = carro(cursor, teste[0], bloqueio=True)
                if not veiculo:
                    abort(404)

                if acao == "aprovar":
                    if teste[1] != "Solicitado" or veiculo[5] != "Disponível":
                        abort(409, "O teste não pode ser aprovado no estado atual.")

                    config = diaria_configurada(cursor, teste[0])
                    if not config or not config[1]:
                        abort(409, "Configure e habilite a diária deste veículo antes de aprovar o teste.")

                    cursor.execute(
                        """
                        SELECT 1
                        FROM testes_estendidos
                        WHERE id_veiculo = %s
                          AND id_teste <> %s
                          AND status IN ('Aguardando aceite','Aprovado','Em uso')
                        LIMIT 1
                        """,
                        (teste[0], id_teste),
                    )
                    if cursor.fetchone():
                        abort(409, "Já existe outro teste aprovado ou em uso para este veículo.")

                    cursor.execute(
                        """
                        UPDATE testes_estendidos
                        SET status = 'Aprovado',
                            valor_diaria = %s,
                            diaria_aceita_em = COALESCE(diaria_aceita_em, termo_aceito_em),
                            atualizado_em = now()
                        WHERE id_teste = %s
                        """,
                        (config[0], id_teste),
                    )

                elif acao == "recusar":
                    if teste[1] not in ("Solicitado", "Aguardando aceite", "Aprovado"):
                        abort(409)
                    cursor.execute(
                        """
                        UPDATE testes_estendidos
                        SET status = 'Recusado', atualizado_em = now()
                        WHERE id_teste = %s
                        """,
                        (id_teste,),
                    )

                elif acao == "saida":
                    if teste[1] != "Aprovado" or veiculo[5] != "Disponível":
                        abort(409, "O veículo não está disponível para retirada.")

                    vistoria = request.form.get("vistoria", "").strip()
                    if not vistoria:
                        abort(400, "Vistoria de saída obrigatória.")

                    cursor.execute(
                        """
                        UPDATE testes_estendidos
                        SET status = 'Em uso',
                            saida_em = now(),
                            vistoria_saida = %s,
                            atualizado_em = now()
                        WHERE id_teste = %s
                        """,
                        (vistoria[:4000], id_teste),
                    )
                    cursor.execute(
                        "UPDATE veiculos SET status = 'Em teste estendido' WHERE id_veiculo = %s",
                        (teste[0],),
                    )

                elif acao == "devolucao":
                    if teste[1] != "Em uso":
                        abort(409)

                    vistoria = request.form.get("vistoria", "").strip()
                    if not vistoria:
                        abort(400, "Vistoria de retorno obrigatória.")

                    cursor.execute(
                        """
                        UPDATE testes_estendidos
                        SET status = 'Devolvido',
                            devolucao_em = now(),
                            vistoria_retorno = %s,
                            danos_relatados = %s,
                            atualizado_em = now()
                        WHERE id_teste = %s
                        """,
                        (
                            vistoria[:4000],
                            request.form.get("danos", "")[:4000] or None,
                            id_teste,
                        ),
                    )
                    cursor.execute(
                        "UPDATE veiculos SET status = 'Disponível' WHERE id_veiculo = %s",
                        (teste[0],),
                    )

                else:
                    if teste[1] != "Devolvido":
                        abort(409)

                    cursor.execute(
                        """
                        SELECT 1
                        FROM vendas ve
                        JOIN testes_estendidos t ON t.id_cliente = ve.id_cliente
                        WHERE t.id_teste = %s
                          AND ve.id_veiculo = t.id_veiculo
                        LIMIT 1
                        """,
                        (id_teste,),
                    )
                    comprou = bool(cursor.fetchone())

                    cursor.execute(
                        """
                        UPDATE testes_estendidos
                        SET status = 'Encerrado',
                            taxa_dispensada = %s,
                            valor_taxa = CASE
                                WHEN %s THEN 0
                                ELSE valor_diaria * GREATEST(
                                    1,
                                    CEIL(EXTRACT(EPOCH FROM (devolucao_em - saida_em)) / 86400)::int
                                )
                            END,
                            finalizado_em = now(),
                            atualizado_em = now()
                        WHERE id_teste = %s
                        """,
                        (comprou, comprou, id_teste),
                    )

            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

        return redirect(url_for("experiencias.admin_testes"))

    @bp.route("/admin/diarias-teste", methods=["GET", "POST"])
    def admin_diarias():
        exigir({"Superuser", "Administrador"})
        # A diária deixou de ser configurada manualmente.
        # Agora é calculada automaticamente em 0,10% do preço do veículo por dia.
        return redirect(url_for("experiencias.admin_testes"))

    # ========================================================
    # LEILÃO MENSAL
    # ========================================================

    @bp.route("/leiloes")
    def leiloes():
        exigir({"Cliente", "Vendedor", "Administrador", "Superuser"})

        con = conectar()
        try:
            with con.cursor() as cursor:
                agora_utc = datetime.now(timezone.utc)
                cursor.execute(
                    """
                    UPDATE leiloes_totti
                    SET status = 'Aberto'
                    WHERE status = 'Programado'
                      AND inicio_em <= %s
                      AND fim_em > %s
                    """,
                    (agora_utc, agora_utc),
                )
                con.commit()

                cursor.execute(
                    """
                    SELECT
                        l.id_leilao,
                        l.id_veiculo,
                        ma.nome,
                        mo.nome,
                        l.inicio_em AT TIME ZONE 'America/Sao_Paulo',
                        l.fim_em AT TIME ZONE 'America/Sao_Paulo',
                        l.lance_inicial,
                        l.incremento_minimo,
                        l.status,
                        COALESCE(
                            (SELECT MAX(b.valor) FROM lances_totti b WHERE b.id_leilao = l.id_leilao),
                            0
                        ) AS maior_lance,
                        v.placa,
                        v.ano_modelo,
                        v.imagem,
                        (SELECT COUNT(*) FROM lances_totti b WHERE b.id_leilao = l.id_leilao) AS qtd_lances,
                        CASE
                            WHEN l.status = 'Cancelado' THEN 'Cancelado'
                            WHEN l.status = 'Encerrado' THEN 'Encerrado'
                            WHEN now() < l.inicio_em THEN 'Programado'
                            WHEN now() >= l.fim_em THEN 'Aguardando encerramento'
                            ELSE 'Aberto'
                        END AS status_exibicao,
                        (
                            l.status NOT IN ('Cancelado', 'Encerrado')
                            AND now() >= l.inicio_em
                            AND now() < l.fim_em
                        ) AS pode_lance,
                        CASE
                            WHEN (SELECT MAX(b.valor) FROM lances_totti b WHERE b.id_leilao = l.id_leilao) IS NULL
                                THEN l.lance_inicial
                            ELSE
                                (SELECT MAX(b.valor) FROM lances_totti b WHERE b.id_leilao = l.id_leilao)
                                + l.incremento_minimo
                        END AS proximo_lance_minimo
                    FROM leiloes_totti l
                    JOIN veiculos v ON v.id_veiculo = l.id_veiculo
                    JOIN modelos mo ON mo.id_modelo = v.id_modelo
                    JOIN marcas ma ON ma.id_marca = mo.id_marca
                    ORDER BY l.inicio_em DESC
                    LIMIT 100
                    """
                )
                linhas = cursor.fetchall()

            return render_template(
                "totti_leiloes.html",
                linhas=linhas,
                csrf_token=token(),
                admin=bool(perfis_sessao().intersection({"Superuser", "Administrador", "Vendedor"})),
            )
        finally:
            con.close()

    @bp.route("/leiloes/<int:id_leilao>/lance", methods=["POST"])
    def dar_lance(id_leilao):
        exigir({"Cliente"})
        proteger_post()
        valor = dinheiro(request.form.get("valor"))

        con = conectar()
        try:
            with con.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id_veiculo, inicio_em, fim_em, lance_inicial, incremento_minimo, status
                    FROM leiloes_totti
                    WHERE id_leilao = %s
                    FOR UPDATE
                    """,
                    (id_leilao,),
                )
                leilao = cursor.fetchone()
                if not leilao:
                    abort(404)

                agora = datetime.now(timezone.utc)
                if (
                    leilao[5] in ("Encerrado", "Cancelado")
                    or not (leilao[1] <= agora < leilao[2])
                ):
                    return redirect(
                        url_for(
                            "experiencias.leiloes",
                            erro="Este leilão não está disponível para lances neste momento."
                        )
                    )

                if leilao[5] == "Programado":
                    cursor.execute(
                        "UPDATE leiloes_totti SET status = 'Aberto' WHERE id_leilao = %s",
                        (id_leilao,),
                    )

                veiculo = carro(cursor, leilao[0], bloqueio=True)
                if not veiculo or veiculo[5] != "Em leilão":
                    return redirect(
                        url_for(
                            "experiencias.leiloes",
                            erro="O veículo deste leilão não está disponível."
                        )
                    )

                cursor.execute(
                    "SELECT MAX(valor) FROM lances_totti WHERE id_leilao = %s",
                    (id_leilao,),
                )
                atual = cursor.fetchone()[0]
                minimo = (atual + leilao[4]) if atual is not None else leilao[3]

                if valor < minimo:
                    minimo_br = f"{minimo:.2f}".replace(".", ",")
                    return redirect(
                        url_for(
                            "experiencias.leiloes",
                            erro=f"O lance mínimo neste momento é R$ {minimo_br}."
                        )
                    )

                cursor.execute(
                    """
                    INSERT INTO lances_totti (id_leilao, id_usuario, valor)
                    VALUES (%s,%s,%s)
                    """,
                    (id_leilao, session["usuario_id"], valor),
                )
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

        return redirect(
            url_for(
                "experiencias.leiloes",
                sucesso="Lance registrado com sucesso."
            )
        )

    @bp.route("/admin/leiloes/novo", methods=["GET", "POST"])
    def novo_leilao():
        exigir({"Superuser", "Administrador", "Vendedor"})

        con = conectar()
        try:
            with con.cursor() as cursor:
                if request.method == "POST":
                    proteger_post()

                    try:
                        id_veiculo = int(request.form.get("id_veiculo", ""))
                        inicio = datetime.fromisoformat(request.form.get("inicio_em", "")).replace(tzinfo=FUSO_LOCAL).astimezone(timezone.utc)
                        fim = datetime.fromisoformat(request.form.get("fim_em", "")).replace(tzinfo=FUSO_LOCAL).astimezone(timezone.utc)
                    except ValueError:
                        abort(400, "Data ou veículo inválido.")

                    agora = datetime.now(timezone.utc)
                    hoje_local = agora.astimezone(FUSO_LOCAL).date()
                    inicio_local = inicio.astimezone(FUSO_LOCAL)

                    if inicio_local.date() < hoje_local:
                        return redirect(
                            url_for(
                                "experiencias.novo_leilao",
                                erro="A data de início não pode ser anterior a hoje."
                            )
                        )

                    if fim <= inicio:
                        return redirect(
                            url_for(
                                "experiencias.novo_leilao",
                                erro="O encerramento deve ser posterior ao início do leilão."
                            )
                        )

                    if fim <= agora:
                        return redirect(
                            url_for(
                                "experiencias.novo_leilao",
                                erro="O encerramento precisa estar no futuro."
                            )
                        )

                    veiculo = carro(cursor, id_veiculo, bloqueio=True)
                    if not veiculo or veiculo[5] != "Disponível":
                        return redirect(
                            url_for(
                                "experiencias.novo_leilao",
                                erro="O veículo selecionado não está disponível."
                            )
                        )

                    cursor.execute(
                        """
                        SELECT 1
                        FROM testes_estendidos
                        WHERE id_veiculo = %s
                          AND status IN ('Aguardando aceite','Aprovado','Em uso')
                        LIMIT 1
                        """,
                        (id_veiculo,),
                    )
                    if cursor.fetchone():
                        return redirect(
                            url_for(
                                "experiencias.novo_leilao",
                                erro="Este veículo está em Teste Estendido e não pode entrar no leilão agora."
                            )
                        )

                    mes_referencia = date(inicio.year, inicio.month, 1)

                    cursor.execute(
                        """
                        SELECT id_leilao, status
                        FROM leiloes_totti
                        WHERE mes_referencia = %s
                          AND status <> 'Cancelado'
                        LIMIT 1
                        """,
                        (mes_referencia,),
                    )
                    existente = cursor.fetchone()
                    if existente:
                        return redirect(
                            url_for(
                                "experiencias.novo_leilao",
                                erro=(
                                    f"Já existe um leilão cadastrado para "
                                    f"{mes_referencia.strftime('%m/%Y')}."
                                )
                            )
                        )

                    cursor.execute(
                        """
                        INSERT INTO leiloes_totti (
                            id_veiculo,
                            mes_referencia,
                            inicio_em,
                            fim_em,
                            lance_inicial,
                            incremento_minimo,
                            status
                        )
                        VALUES (%s,%s,%s,%s,%s,%s,'Programado')
                        """,
                        (
                            id_veiculo,
                            mes_referencia,
                            inicio,
                            fim,
                            dinheiro(request.form.get("lance_inicial")),
                            dinheiro(request.form.get("incremento")),
                        ),
                    )
                    cursor.execute(
                        "UPDATE veiculos SET status = 'Em leilão' WHERE id_veiculo = %s",
                        (id_veiculo,),
                    )
                    con.commit()
                    return redirect(
                        url_for(
                            "experiencias.leiloes",
                            sucesso="Leilão criado com sucesso."
                        )
                    )

                cursor.execute(
                    """
                    SELECT v.id_veiculo, v.placa, ma.nome, mo.nome, v.ano_modelo
                    FROM veiculos v
                    JOIN modelos mo ON mo.id_modelo = v.id_modelo
                    JOIN marcas ma ON ma.id_marca = mo.id_marca
                    WHERE v.status = 'Disponível'
                    ORDER BY ma.nome, mo.nome
                    """
                )
                veiculos = cursor.fetchall()

            return render_template(
                "totti_novo_leilao.html",
                veiculos=veiculos,
                csrf_token=token(),
            )
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    @bp.route("/admin/leiloes/<int:id_leilao>/encerrar", methods=["POST"])
    def encerrar_leilao(id_leilao):
        exigir({"Superuser", "Administrador", "Vendedor"})
        proteger_post()

        con = conectar()
        try:
            with con.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id_veiculo, fim_em, status
                    FROM leiloes_totti
                    WHERE id_leilao = %s
                    FOR UPDATE
                    """,
                    (id_leilao,),
                )
                info = cursor.fetchone()
                if not info:
                    abort(404)

                if info[2] not in ("Aberto", "Programado") or info[1] > datetime.now(timezone.utc):
                    abort(409, "O leilão ainda não pode ser encerrado.")

                cursor.execute(
                    """
                    SELECT id_lance
                    FROM lances_totti
                    WHERE id_leilao = %s
                    ORDER BY valor DESC, criado_em ASC, id_lance ASC
                    LIMIT 1
                    """,
                    (id_leilao,),
                )
                vencedor = cursor.fetchone()

                cursor.execute(
                    """
                    UPDATE leiloes_totti
                    SET status = 'Encerrado', id_lance_vencedor = %s
                    WHERE id_leilao = %s
                    """,
                    (vencedor[0] if vencedor else None, id_leilao),
                )

                novo_status = "Reservado" if vencedor else "Disponível"
                cursor.execute(
                    "UPDATE veiculos SET status = %s WHERE id_veiculo = %s",
                    (novo_status, info[0]),
                )

            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

        return redirect(url_for("experiencias.leiloes"))

    @bp.route("/admin/leiloes/<int:id_leilao>/cancelar", methods=["POST"])
    def cancelar_leilao(id_leilao):
        exigir({"Superuser", "Administrador", "Vendedor"})
        proteger_post()

        con = conectar()
        try:
            with con.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id_veiculo, status
                    FROM leiloes_totti
                    WHERE id_leilao = %s
                    FOR UPDATE
                    """,
                    (id_leilao,),
                )
                info = cursor.fetchone()
                if not info:
                    abort(404)
                if info[1] not in ("Programado", "Aberto"):
                    abort(409)

                cursor.execute(
                    "UPDATE leiloes_totti SET status = 'Cancelado' WHERE id_leilao = %s",
                    (id_leilao,),
                )
                cursor.execute(
                    "UPDATE veiculos SET status = 'Disponível' WHERE id_veiculo = %s",
                    (info[0],),
                )
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

        return redirect(url_for("experiencias.leiloes"))

    return bp
