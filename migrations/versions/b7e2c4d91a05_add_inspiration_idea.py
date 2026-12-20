"""Add inspiration_idea table

Creates the per-wedding Inspiration board table. Ideas may optionally link to
a vendor, task or photo shot of the same wedding; those links are nullable and
are cleared (not cascaded) when the parent row is deleted.

The app calls db.create_all() for development convenience, so a database may
already contain inspiration_idea (and its indexes) when this migration runs.
Both the table and each index are therefore created only where missing.
The migration is purely additive.

Revision ID: b7e2c4d91a05
Revises: 9acbe1e907c8
"""
from alembic import op
import sqlalchemy as sa


revision = 'b7e2c4d91a05'
down_revision = '9acbe1e907c8'
branch_labels = None
depends_on = None

TABLE = 'inspiration_idea'
INDEX_COLUMNS = ['wedding_id', 'vendor_id', 'task_id', 'photo_shot_id']


def _index_names(inspector):
    if TABLE not in inspector.get_table_names():
        return set()
    return {ix['name'] for ix in inspector.get_indexes(TABLE)}


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE not in inspector.get_table_names():
        op.create_table(
            TABLE,
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('wedding_id', sa.Integer(), nullable=False),
            sa.Column('title', sa.String(length=200), nullable=False),
            sa.Column('link_url', sa.String(length=2000), nullable=True),
            sa.Column('image_url', sa.String(length=2000), nullable=True),
            sa.Column('notes', sa.Text(), nullable=True),
            sa.Column('area', sa.String(length=50), nullable=False),
            sa.Column('is_favorite', sa.Boolean(), nullable=True),
            sa.Column('is_decided', sa.Boolean(), nullable=True),
            sa.Column('vendor_id', sa.Integer(), nullable=True),
            sa.Column('task_id', sa.Integer(), nullable=True),
            sa.Column('photo_shot_id', sa.Integer(), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['wedding_id'], ['wedding.id']),
            sa.ForeignKeyConstraint(['vendor_id'], ['vendor.id']),
            sa.ForeignKeyConstraint(['task_id'], ['task.id']),
            sa.ForeignKeyConstraint(['photo_shot_id'], ['photo_shot.id']),
            sa.PrimaryKeyConstraint('id'),
        )
    inspector = sa.inspect(bind)
    present = _index_names(inspector)
    for column in INDEX_COLUMNS:
        name = f'ix_{TABLE}_{column}'
        if name not in present:
            op.create_index(name, TABLE, [column], unique=False)


def downgrade():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return
    present = _index_names(inspector)
    for column in INDEX_COLUMNS:
        name = f'ix_{TABLE}_{column}'
        if name in present:
            op.drop_index(name, table_name=TABLE)
    op.drop_table(TABLE)
