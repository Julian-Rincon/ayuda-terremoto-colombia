"""claves de idempotencia para reportes, colectivos y entregas

Revision ID: 0002_idempotencia
Revises: 0001_inicial
"""
from alembic import op
import sqlalchemy as sa


revision = '0002_idempotencia'
down_revision = '0001_inicial'
branch_labels = None
depends_on = None

COLUMNAS = (
    ('reportes_ciudadanos', 'clave_idempotencia'),
    ('colectivos', 'clave_idempotencia'),
    ('solicitudes', 'clave_entrega'),
)


def upgrade() -> None:
    for tabla, columna in COLUMNAS:
        op.add_column(tabla, sa.Column(columna, sa.String(length=64), nullable=True))
        op.create_index(op.f(f'ix_{tabla}_{columna}'), tabla, [columna], unique=True)


def downgrade() -> None:
    for tabla, columna in reversed(COLUMNAS):
        op.drop_index(op.f(f'ix_{tabla}_{columna}'), table_name=tabla)
        op.drop_column(tabla, columna)
