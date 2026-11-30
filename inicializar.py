import os

from app import app, conectar

from cliente_portal import (
    criar_cliente_blueprint
)

from superuser_clientes import (
    criar_superuser_clientes_blueprint
)


# ============================================================
# SEGURANÇA DA SESSÃO
# ============================================================

app.secret_key = os.environ.get(
    "SECRET_KEY",
    "totti-concessionaria-chave-local"
)


# ============================================================
# IMPORTANTE
# ============================================================
# O app.py atual já registra:
# - autenticação
# - usuários
# - experiências (Teste Estendido e Leilão)
#
# Por isso estes blueprints NÃO devem ser registrados
# novamente aqui.
# ============================================================


# ============================================================
# PORTAL DO CLIENTE
# ============================================================

cliente_bp = criar_cliente_blueprint(
    conectar
)

app.register_blueprint(
    cliente_bp
)


# ============================================================
# FUNÇÕES EXCLUSIVAS DO SUPERUSER
# ============================================================

superuser_clientes_bp = (
    criar_superuser_clientes_blueprint(
        conectar
    )
)

app.register_blueprint(
    superuser_clientes_bp
)


# ============================================================
# INICIAR SISTEMA
# ============================================================

if __name__ == "__main__":

    app.run(
        debug=os.getenv(
            "FLASK_DEBUG",
            "0"
        ) == "1"
    )
