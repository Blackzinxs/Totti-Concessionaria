from flask import Blueprint, render_template, request, redirect, url_for, session, abort
from datetime import datetime, date
from decimal import Decimal, ROUND_HALF_UP
import secrets

PERCENTUAL_DIARIA = Decimal("0.001")
STATUS_ATIVOS = ("Pendente", "Em análise", "Aprovado", "Em uso")

def criar_alugueis_blueprint(conectar):
    bp = Blueprint("alugueis", __name__)

    def perfis():
        lista = session.get("usuario_perfis") or []
        if isinstance(lista, str):
            lista = [lista]
        if not lista and session.get("usuario_perfil"):
            lista = [session.get("usuario_perfil")]
        return set(lista)

    def tem_perfil(*nomes):
        return bool(perfis().intersection(nomes))

    def token():
        valor = session.get("csrf_aluguel")
        if not valor:
            valor = secrets.token_urlsafe(32)
            session["csrf_aluguel"] = valor
        return valor

    def validar_token():
        esperado = session.get("csrf_aluguel")
        recebido = request.form.get("csrf_token", "")
        if not esperado or not secrets.compare_digest(esperado, recebido):
            abort(400, description="Formulário expirado. Reabra a página.")

    def data_br(texto):
        try:
            return datetime.strptime((texto or "").strip(), "%d/%m/%Y").date()
        except ValueError:
            raise ValueError("Informe a data no formato DD/MM/AAAA.")

    def escolher_responsavel(cursor):
        cursor.execute("""
            SELECT
                u.id_usuario,
                COUNT(a.id_aluguel) AS carga,
                MIN(CASE up.perfil
                    WHEN 'Vendedor' THEN 1
                    WHEN 'Administrador' THEN 2
                    ELSE 3
                END) AS prioridade
            FROM usuarios u
            JOIN usuarios_perfis up
              ON up.id_usuario = u.id_usuario
             AND up.perfil IN ('Vendedor','Administrador','Superuser')
            LEFT JOIN solicitacoes_aluguel a
              ON a.id_responsavel = u.id_usuario
             AND a.status IN ('Pendente','Em análise','Aprovado','Em uso')
            WHERE u.ativo = TRUE
            GROUP BY u.id_usuario
            ORDER BY carga ASC, prioridade ASC, u.id_usuario ASC
            LIMIT 1
        """)
        return cursor.fetchone()

    def buscar(cursor, id_aluguel, bloquear=False):
        cursor.execute("""
            SELECT
                a.id_aluguel, a.id_usuario, a.id_cliente, a.id_veiculo,
                a.data_inicio, a.data_fim, a.quantidade_dias,
                a.valor_diaria, a.valor_total, a.status, a.observacoes,
                a.id_responsavel, a.criado_em, a.atualizado_em,
                ma.nome, mo.nome, v.ano_modelo, v.placa, v.status,
                COALESCE(c.nome,c.razao_social), COALESCE(c.cpf,c.cnpj),
                c.telefone, c.email, c.endereco, r.nome,
                a.saida_em, a.devolucao_em, a.quilometragem_saida,
                a.quilometragem_retorno, a.vistoria_saida,
                a.vistoria_retorno, a.danos_relatados, a.valor_danos
            FROM solicitacoes_aluguel a
            JOIN veiculos v ON v.id_veiculo=a.id_veiculo
            JOIN modelos mo ON mo.id_modelo=v.id_modelo
            JOIN marcas ma ON ma.id_marca=mo.id_marca
            JOIN clientes c ON c.id_cliente=a.id_cliente
            LEFT JOIN usuarios r ON r.id_usuario=a.id_responsavel
            WHERE a.id_aluguel=%s
        """ + (" FOR UPDATE OF a" if bloquear else ""), (id_aluguel,))
        return cursor.fetchone()

    @bp.route("/aluguel")
    def catalogo():
        if not tem_perfil("Cliente"):
            abort(403)
        con = conectar()
        try:
            with con.cursor() as cur:
                cur.execute("""
                    SELECT v.id_veiculo, ma.nome, mo.nome, v.ano_modelo,
                           v.cor, v.preco_venda, v.placa, v.imagem
                    FROM veiculos v
                    JOIN modelos mo ON mo.id_modelo=v.id_modelo
                    JOIN marcas ma ON ma.id_marca=mo.id_marca
                    WHERE v.status='Disponível'
                      AND v.preco_venda IS NOT NULL
                    ORDER BY ma.nome, mo.nome, v.ano_modelo DESC
                """)
                carros = cur.fetchall()
            return render_template("aluguel_catalogo.html", carros=carros)
        finally:
            con.close()

    @bp.route("/aluguel/<int:id_veiculo>/solicitar", methods=["GET","POST"])
    def solicitar(id_veiculo):
        if not tem_perfil("Cliente") or not session.get("id_cliente"):
            abort(403)
        con = conectar()
        try:
            with con.cursor() as cur:
                cur.execute("""
                    SELECT v.id_veiculo, ma.nome, mo.nome, v.ano_modelo,
                           v.placa, v.preco_venda, v.status, v.imagem
                    FROM veiculos v
                    JOIN modelos mo ON mo.id_modelo=v.id_modelo
                    JOIN marcas ma ON ma.id_marca=mo.id_marca
                    WHERE v.id_veiculo=%s
                """, (id_veiculo,))
                carro = cur.fetchone()
                if not carro:
                    abort(404)
                if carro[6] != "Disponível" or carro[5] is None:
                    abort(409, description="Veículo indisponível para aluguel.")

                diaria = (Decimal(str(carro[5])) * PERCENTUAL_DIARIA).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )

                erro = None
                if request.method == "POST":
                    validar_token()
                    try:
                        inicio = data_br(request.form.get("data_inicio"))
                        fim = data_br(request.form.get("data_fim"))
                        hoje = date.today()
                        if inicio < hoje:
                            raise ValueError("A data de início não pode ser anterior a hoje.")
                        if fim < inicio:
                            raise ValueError("A data de término deve ser igual ou posterior ao início.")
                        dias = (fim - inicio).days + 1
                        if dias < 1 or dias > 30:
                            raise ValueError("O aluguel deve ter entre 1 e 30 dias.")
                        if request.form.get("aceite") != "1":
                            raise ValueError("Aceite as condições do aluguel.")
                    except ValueError as e:
                        erro = str(e)

                    if erro is None:
                        cur.execute("""
                            SELECT id_aluguel
                            FROM solicitacoes_aluguel
                            WHERE id_usuario=%s AND id_veiculo=%s
                              AND status IN ('Pendente','Em análise','Aprovado','Em uso')
                            LIMIT 1
                        """, (session["usuario_id"], id_veiculo))
                        existe = cur.fetchone()
                        if existe:
                            return redirect(url_for("alugueis.detalhe_cliente", id_aluguel=existe[0]))

                        cur.execute("""
                            SELECT 1 FROM solicitacoes_aluguel
                            WHERE id_veiculo=%s
                              AND status IN ('Aprovado','Em uso')
                              AND daterange(data_inicio, data_fim, '[]')
                                  && daterange(%s, %s, '[]')
                            LIMIT 1
                        """, (id_veiculo, inicio, fim))
                        if cur.fetchone():
                            erro = "Esse veículo já possui um aluguel aprovado nesse período."

                    if erro is None:
                        responsavel = escolher_responsavel(cur)
                        if not responsavel:
                            erro = "Não há responsável interno disponível para receber a solicitação."

                    if erro is None:
                        total = (diaria * dias).quantize(Decimal("0.01"))
                        cur.execute("""
                            INSERT INTO solicitacoes_aluguel
                            (id_usuario,id_cliente,id_veiculo,data_inicio,data_fim,
                             quantidade_dias,valor_diaria,valor_total,observacoes,
                             id_responsavel,responsavel_atribuido_em)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
                            RETURNING id_aluguel
                        """, (
                            session["usuario_id"], session["id_cliente"], id_veiculo,
                            inicio, fim, dias, diaria, total,
                            (request.form.get("observacoes") or "").strip()[:1500] or None,
                            responsavel[0]
                        ))
                        numero = cur.fetchone()[0]
                        con.commit()
                        return redirect(url_for("alugueis.detalhe_cliente", id_aluguel=numero))

                return render_template(
                    "aluguel_solicitar.html",
                    carro=carro,
                    diaria=diaria,
                    erro=erro,
                    csrf_token=token()
                )
        finally:
            con.close()

    @bp.route("/meus-alugueis")
    def meus_alugueis():
        if not tem_perfil("Cliente"):
            abort(403)
        con = conectar()
        try:
            with con.cursor() as cur:
                cur.execute("""
                    SELECT a.id_aluguel,a.criado_em,ma.nome,mo.nome,v.ano_modelo,
                           a.data_inicio,a.data_fim,a.quantidade_dias,
                           a.valor_total,a.status,r.nome
                    FROM solicitacoes_aluguel a
                    JOIN veiculos v ON v.id_veiculo=a.id_veiculo
                    JOIN modelos mo ON mo.id_modelo=v.id_modelo
                    JOIN marcas ma ON ma.id_marca=mo.id_marca
                    LEFT JOIN usuarios r ON r.id_usuario=a.id_responsavel
                    WHERE a.id_usuario=%s
                    ORDER BY a.criado_em DESC
                """, (session["usuario_id"],))
                linhas = cur.fetchall()
            return render_template("meus_alugueis.html", linhas=linhas)
        finally:
            con.close()

    @bp.route("/meus-alugueis/<int:id_aluguel>")
    def detalhe_cliente(id_aluguel):
        if not tem_perfil("Cliente"):
            abort(403)
        con = conectar()
        try:
            with con.cursor() as cur:
                linha = buscar(cur, id_aluguel)
            if not linha or linha[1] != session.get("usuario_id"):
                abort(404)
            return render_template("aluguel_detalhe_cliente.html", a=linha, csrf_token=token())
        finally:
            con.close()

    @bp.route("/meus-alugueis/<int:id_aluguel>/cancelar", methods=["POST"])
    def cancelar_cliente(id_aluguel):
        if not tem_perfil("Cliente"):
            abort(403)
        validar_token()
        con = conectar()
        try:
            with con.cursor() as cur:
                cur.execute("""
                    UPDATE solicitacoes_aluguel
                    SET status='Cancelado', atualizado_em=now()
                    WHERE id_aluguel=%s AND id_usuario=%s
                      AND status IN ('Pendente','Em análise')
                    RETURNING id_aluguel
                """, (id_aluguel, session["usuario_id"]))
                if not cur.fetchone():
                    con.rollback()
                    abort(409, description="Essa solicitação já não pode ser cancelada.")
            con.commit()
        finally:
            con.close()
        return redirect(url_for("alugueis.detalhe_cliente", id_aluguel=id_aluguel))

    def pode_atender(linha):
        if tem_perfil("Superuser","Administrador"):
            return True
        if tem_perfil("Vendedor"):
            return linha[11] == session.get("usuario_id")
        return False

    @bp.route("/alugueis")
    def admin_lista():
        if not tem_perfil("Superuser","Administrador","Vendedor"):
            abort(403)
        con = conectar()
        try:
            with con.cursor() as cur:
                sql = """
                    SELECT a.id_aluguel,a.criado_em,COALESCE(c.nome,c.razao_social),
                           ma.nome,mo.nome,a.data_inicio,a.data_fim,
                           a.valor_total,a.status,r.nome
                    FROM solicitacoes_aluguel a
                    JOIN clientes c ON c.id_cliente=a.id_cliente
                    JOIN veiculos v ON v.id_veiculo=a.id_veiculo
                    JOIN modelos mo ON mo.id_modelo=v.id_modelo
                    JOIN marcas ma ON ma.id_marca=mo.id_marca
                    LEFT JOIN usuarios r ON r.id_usuario=a.id_responsavel
                """
                params = []
                if tem_perfil("Vendedor") and not tem_perfil("Administrador","Superuser"):
                    sql += " WHERE a.id_responsavel=%s "
                    params.append(session["usuario_id"])
                sql += " ORDER BY a.criado_em DESC "
                cur.execute(sql, params)
                linhas = cur.fetchall()
            return render_template("admin_alugueis.html", linhas=linhas)
        finally:
            con.close()

    @bp.route("/alugueis/<int:id_aluguel>", methods=["GET","POST"])
    def admin_detalhe(id_aluguel):
        if not tem_perfil("Superuser","Administrador","Vendedor"):
            abort(403)
        con = conectar()
        try:
            with con.cursor() as cur:
                linha = buscar(cur, id_aluguel, bloquear=(request.method=="POST"))
                if not linha or not pode_atender(linha):
                    abort(404)

                erro = None
                if request.method == "POST":
                    validar_token()
                    acao = request.form.get("acao","")
                    if acao == "aprovar":
                        if linha[9] not in ("Pendente","Em análise"):
                            erro = "Solicitação não pode ser aprovada nesse status."
                        else:
                            cur.execute("SELECT status FROM veiculos WHERE id_veiculo=%s FOR UPDATE", (linha[3],))
                            st = cur.fetchone()
                            if not st or st[0] != "Disponível":
                                erro = "Veículo não está mais disponível."
                            else:
                                cur.execute("""
                                    UPDATE solicitacoes_aluguel
                                    SET status='Aprovado', atualizado_em=now()
                                    WHERE id_aluguel=%s
                                """, (id_aluguel,))
                                cur.execute("UPDATE veiculos SET status='Reservado para aluguel' WHERE id_veiculo=%s", (linha[3],))
                    elif acao == "analise":
                        cur.execute("""
                            UPDATE solicitacoes_aluguel SET status='Em análise', atualizado_em=now()
                            WHERE id_aluguel=%s AND status='Pendente'
                        """, (id_aluguel,))
                    elif acao == "recusar":
                        cur.execute("""
                            UPDATE solicitacoes_aluguel SET status='Recusado', atualizado_em=now()
                            WHERE id_aluguel=%s AND status IN ('Pendente','Em análise','Aprovado')
                        """, (id_aluguel,))
                        if linha[9] == "Aprovado":
                            cur.execute("UPDATE veiculos SET status='Disponível' WHERE id_veiculo=%s", (linha[3],))
                    elif acao == "retirada":
                        if linha[9] != "Aprovado":
                            erro = "O aluguel precisa estar aprovado."
                        else:
                            km = request.form.get("quilometragem_saida","").strip()
                            vistoria = (request.form.get("vistoria_saida") or "").strip()[:2000]
                            cur.execute("""
                                UPDATE solicitacoes_aluguel
                                SET status='Em uso',saida_em=now(),
                                    quilometragem_saida=%s,vistoria_saida=%s,atualizado_em=now()
                                WHERE id_aluguel=%s
                            """, (int(km) if km else None, vistoria or None, id_aluguel))
                            cur.execute("UPDATE veiculos SET status='Alugado' WHERE id_veiculo=%s", (linha[3],))
                    elif acao == "devolucao":
                        if linha[9] != "Em uso":
                            erro = "O veículo precisa estar em uso."
                        else:
                            km = request.form.get("quilometragem_retorno","").strip()
                            vistoria = (request.form.get("vistoria_retorno") or "").strip()[:2000]
                            danos = (request.form.get("danos_relatados") or "").strip()[:2000]
                            valor_danos_txt = (request.form.get("valor_danos") or "").strip().replace(".","").replace(",",".")
                            valor_danos = Decimal(valor_danos_txt) if valor_danos_txt else Decimal("0")
                            cur.execute("""
                                UPDATE solicitacoes_aluguel
                                SET status='Devolvido',devolucao_em=now(),
                                    quilometragem_retorno=%s,vistoria_retorno=%s,
                                    danos_relatados=%s,valor_danos=%s,atualizado_em=now()
                                WHERE id_aluguel=%s
                            """, (
                                int(km) if km else None, vistoria or None,
                                danos or None, valor_danos, id_aluguel
                            ))
                            cur.execute("UPDATE veiculos SET status='Disponível' WHERE id_veiculo=%s", (linha[3],))
                    else:
                        erro = "Ação inválida."

                    if erro:
                        con.rollback()
                    else:
                        con.commit()
                        return redirect(url_for("alugueis.admin_detalhe", id_aluguel=id_aluguel))

            return render_template("admin_aluguel_detalhe.html", a=linha, erro=erro, csrf_token=token())
        finally:
            con.close()

    return bp
