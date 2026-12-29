"""esquema inicial

Revision ID: 0001_inicial
Revises: 
Create Date: 2026-12-29 18:30:13.631684
"""
from alembic import op
import sqlalchemy as sa


revision = '0001_inicial'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('centros_locales',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('id_territorio', sa.String(length=50), nullable=False),
    sa.Column('nombre', sa.String(length=200), nullable=False),
    sa.Column('departamento', sa.String(length=100), nullable=False),
    sa.Column('contacto', sa.String(length=200), nullable=True),
    sa.Column('contacto_verificado', sa.Boolean(), nullable=True),
    sa.Column('activo', sa.Boolean(), nullable=True),
    sa.Column('lat', sa.Float(), nullable=True),
    sa.Column('lon', sa.Float(), nullable=True),
    sa.Column('creado_en', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_centros_locales_departamento'), 'centros_locales', ['departamento'], unique=False)
    op.create_index(op.f('ix_centros_locales_id'), 'centros_locales', ['id'], unique=False)
    op.create_index(op.f('ix_centros_locales_id_territorio'), 'centros_locales', ['id_territorio'], unique=True)
    op.create_table('colectivos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('nombre', sa.String(length=200), nullable=False),
    sa.Column('tipo', sa.Enum('voluntariado', 'logistica', 'salud', 'alimentos', 'refugio', 'rescate', 'construccion', 'general', name='tipocolectivo'), nullable=True),
    sa.Column('descripcion', sa.Text(), nullable=True),
    sa.Column('zona_cobertura', sa.String(length=300), nullable=True),
    sa.Column('contacto', sa.String(length=200), nullable=True),
    sa.Column('verificado', sa.Boolean(), nullable=True),
    sa.Column('creado_en', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_colectivos_id'), 'colectivos', ['id'], unique=False)
    op.create_index(op.f('ix_colectivos_tipo'), 'colectivos', ['tipo'], unique=False)
    op.create_table('eventos_sismicos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('id_externo', sa.String(length=120), nullable=False),
    sa.Column('magnitud', sa.Float(), nullable=False),
    sa.Column('profundidad', sa.Float(), nullable=True),
    sa.Column('lat', sa.Float(), nullable=False),
    sa.Column('lon', sa.Float(), nullable=False),
    sa.Column('lugar', sa.String(length=300), nullable=True),
    sa.Column('fuente', sa.String(length=30), nullable=True),
    sa.Column('timestamp', sa.DateTime(), nullable=False),
    sa.Column('activo_modo_emergencia', sa.Boolean(), nullable=True),
    sa.Column('creado_en', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('id_externo')
    )
    op.create_index(op.f('ix_eventos_sismicos_id'), 'eventos_sismicos', ['id'], unique=False)
    op.create_table('envios',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('centro_id', sa.Integer(), nullable=False),
    sa.Column('categoria', sa.Enum('alimentos', 'agua', 'refugio', 'salud', 'medicamentos', 'aseo', 'ropa', 'rescate_escombros', 'mascotas', 'reconstruccion', 'otro', name='categorianecesidad'), nullable=False),
    sa.Column('cantidad', sa.Integer(), nullable=False),
    sa.Column('origen', sa.String(length=200), nullable=False),
    sa.Column('notas', sa.Text(), nullable=True),
    sa.Column('estado', sa.Enum('comprometido', 'en_transito', 'entregado', 'cancelado', name='estadoenvio'), nullable=True),
    sa.Column('verificado', sa.Boolean(), nullable=True),
    sa.Column('creado_en', sa.DateTime(), nullable=True),
    sa.Column('actualizado_en', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['centro_id'], ['centros_locales.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_envios_categoria'), 'envios', ['categoria'], unique=False)
    op.create_index(op.f('ix_envios_estado'), 'envios', ['estado'], unique=False)
    op.create_index(op.f('ix_envios_id'), 'envios', ['id'], unique=False)
    op.create_table('nodo_credenciales',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('centro_id', sa.Integer(), nullable=False),
    sa.Column('secreto_hash', sa.String(length=200), nullable=False),
    sa.Column('creado_en', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['centro_id'], ['centros_locales.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('centro_id')
    )
    op.create_index(op.f('ix_nodo_credenciales_id'), 'nodo_credenciales', ['id'], unique=False)
    op.create_table('reportes_ciudadanos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('id_externo', sa.String(length=120), nullable=True),
    sa.Column('canal', sa.Enum('whatsapp', 'ushahidi', 'web', 'sms', 'manual', name='canalreporte'), nullable=False),
    sa.Column('contenido_original', sa.Text(), nullable=False),
    sa.Column('categoria', sa.Enum('alimentos', 'agua', 'refugio', 'salud', 'medicamentos', 'aseo', 'ropa', 'rescate_escombros', 'mascotas', 'reconstruccion', 'otro', name='categorianecesidad'), nullable=True),
    sa.Column('urgencia', sa.Enum('alta', 'media', 'baja', 'sin_clasificar', name='urgenciareporte'), nullable=True),
    sa.Column('resumen_ia', sa.Text(), nullable=True),
    sa.Column('clasificado_por_ia', sa.Boolean(), nullable=True),
    sa.Column('lat', sa.Float(), nullable=True),
    sa.Column('lon', sa.Float(), nullable=True),
    sa.Column('zona', sa.String(length=120), nullable=True),
    sa.Column('verificado', sa.Boolean(), nullable=True),
    sa.Column('centro_id', sa.Integer(), nullable=True),
    sa.Column('posible_duplicado_de_id', sa.Integer(), nullable=True),
    sa.Column('creado_en', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['centro_id'], ['centros_locales.id'], ),
    sa.ForeignKeyConstraint(['posible_duplicado_de_id'], ['reportes_ciudadanos.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_reportes_ciudadanos_categoria'), 'reportes_ciudadanos', ['categoria'], unique=False)
    op.create_index(op.f('ix_reportes_ciudadanos_id'), 'reportes_ciudadanos', ['id'], unique=False)
    op.create_index(op.f('ix_reportes_ciudadanos_id_externo'), 'reportes_ciudadanos', ['id_externo'], unique=False)
    op.create_index(op.f('ix_reportes_ciudadanos_urgencia'), 'reportes_ciudadanos', ['urgencia'], unique=False)
    op.create_table('solicitudes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('reporte_id', sa.Integer(), nullable=True),
    sa.Column('centro_id', sa.Integer(), nullable=False),
    sa.Column('categoria', sa.Enum('alimentos', 'agua', 'refugio', 'salud', 'medicamentos', 'aseo', 'ropa', 'rescate_escombros', 'mascotas', 'reconstruccion', 'otro', name='categorianecesidad'), nullable=False),
    sa.Column('estado', sa.Enum('pendiente', 'asignada', 'en_proceso', 'completada', 'descartada', name='estadosolicitud'), nullable=True),
    sa.Column('creado_en', sa.DateTime(), nullable=True),
    sa.Column('actualizado_en', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['centro_id'], ['centros_locales.id'], ),
    sa.ForeignKeyConstraint(['reporte_id'], ['reportes_ciudadanos.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_solicitudes_categoria'), 'solicitudes', ['categoria'], unique=False)
    op.create_index(op.f('ix_solicitudes_estado'), 'solicitudes', ['estado'], unique=False)
    op.create_index(op.f('ix_solicitudes_id'), 'solicitudes', ['id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_solicitudes_id'), table_name='solicitudes')
    op.drop_index(op.f('ix_solicitudes_estado'), table_name='solicitudes')
    op.drop_index(op.f('ix_solicitudes_categoria'), table_name='solicitudes')
    op.drop_table('solicitudes')
    op.drop_index(op.f('ix_reportes_ciudadanos_urgencia'), table_name='reportes_ciudadanos')
    op.drop_index(op.f('ix_reportes_ciudadanos_id_externo'), table_name='reportes_ciudadanos')
    op.drop_index(op.f('ix_reportes_ciudadanos_id'), table_name='reportes_ciudadanos')
    op.drop_index(op.f('ix_reportes_ciudadanos_categoria'), table_name='reportes_ciudadanos')
    op.drop_table('reportes_ciudadanos')
    op.drop_index(op.f('ix_nodo_credenciales_id'), table_name='nodo_credenciales')
    op.drop_table('nodo_credenciales')
    op.drop_index(op.f('ix_envios_id'), table_name='envios')
    op.drop_index(op.f('ix_envios_estado'), table_name='envios')
    op.drop_index(op.f('ix_envios_categoria'), table_name='envios')
    op.drop_table('envios')
    op.drop_index(op.f('ix_eventos_sismicos_id'), table_name='eventos_sismicos')
    op.drop_table('eventos_sismicos')
    op.drop_index(op.f('ix_colectivos_tipo'), table_name='colectivos')
    op.drop_index(op.f('ix_colectivos_id'), table_name='colectivos')
    op.drop_table('colectivos')
    op.drop_index(op.f('ix_centros_locales_id_territorio'), table_name='centros_locales')
    op.drop_index(op.f('ix_centros_locales_id'), table_name='centros_locales')
    op.drop_index(op.f('ix_centros_locales_departamento'), table_name='centros_locales')
    op.drop_table('centros_locales')
    if op.get_bind().dialect.name == 'postgresql':
        for tipo in (
            'estadosolicitud', 'estadoenvio', 'urgenciareporte',
            'canalreporte', 'categorianecesidad', 'tipocolectivo',
        ):
            op.execute(sa.text(f'DROP TYPE IF EXISTS {tipo}'))
