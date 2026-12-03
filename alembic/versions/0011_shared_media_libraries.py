"""Give media a library owner and register originals, evidence and operator imports."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def object_key(name, nullable=False):
    return sa.Column(name, sa.String(512), sa.ForeignKey("media_objects.key"), nullable=nullable)


def library_column():
    return sa.Column("library_id", sa.Uuid(), nullable=True)


def upgrade():
    op.create_table(
        "media_libraries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column(
            "brand_id", sa.Uuid(), sa.ForeignKey("brands.id", ondelete="CASCADE"), unique=True
        ),
        sa.CheckConstraint(
            "(kind = 'PLATFORM' AND brand_id IS NULL) OR (kind = 'BRAND' AND brand_id IS NOT NULL)",
            name="media_library_owner",
        ),
    )
    op.create_index(
        "uq_platform_library",
        "media_libraries",
        ["kind"],
        unique=True,
        postgresql_where=sa.text("kind = 'PLATFORM'"),
    )
    op.execute(
        "INSERT INTO media_libraries (id, kind, brand_id) "
        "SELECT gen_random_uuid(), 'BRAND', id FROM brands"
    )
    op.execute("INSERT INTO media_libraries (id, kind) VALUES (gen_random_uuid(), 'PLATFORM')")

    op.create_table(
        "media_objects",
        sa.Column("key", sa.String(512), primary_key=True),
        sa.Column("backend", sa.String(8), nullable=False),
        sa.Column("bucket", sa.String(255)),
        sa.Column("bucket_owner", sa.String(12)),
        sa.Column("region", sa.String(40)),
        sa.Column("version_id", sa.Text()),
        sa.Column("sha256", sa.String(64)),
        sa.Column("size_bytes", sa.Integer()),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "(backend = 'local' AND bucket IS NULL AND version_id IS NULL) "
            "OR (backend = 's3' AND bucket IS NOT NULL AND bucket_owner IS NOT NULL "
            "AND region IS NOT NULL)",
            name="media_object_location",
        ),
    )
    op.create_index("ix_media_object_expiry", "media_objects", ["expires_at"])
    op.execute("""
        INSERT INTO media_objects (key, backend, sha256, size_bytes)
        SELECT DISTINCT ON (key) key, 'local', sha, size_bytes
        FROM (
            SELECT original_key AS key, content_hash AS sha,
                   (details->>'file_bytes')::integer AS size_bytes FROM media_assets
            UNION ALL
            SELECT normalized_key, details->>'render_hash', NULL FROM media_assets
            UNION ALL
            SELECT thumbnail_key, NULL, NULL FROM media_assets
            UNION ALL
            SELECT 'visual/' || v.brand_id || '/' || v.id || '/' || (frame->>'id') || '.jpg',
                   frame->>'sha256', NULL
            FROM media_visual_evidence v CROSS JOIN LATERAL jsonb_array_elements(v.frames) frame
        ) locations
        WHERE key IS NOT NULL
        ORDER BY key, sha NULLS LAST
    """)
    op.create_table(
        "media_files",
        sa.Column(
            "library_id",
            sa.Uuid(),
            sa.ForeignKey("media_libraries.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("content_hash", sa.String(64), primary_key=True),
        object_key("original_key"),
        object_key("normalized_key", nullable=True),
        object_key("thumbnail_key"),
        sa.Column("details", JSONB(), nullable=False),
    )
    op.execute("""
        INSERT INTO media_files
            (library_id, content_hash, original_key, normalized_key, thumbnail_key, details)
        SELECT DISTINCT ON (l.id, a.content_hash)
            l.id, a.content_hash, a.original_key, a.normalized_key, a.thumbnail_key,
            a.details - ARRAY['provider', 'source_type', 'source_identity', 'description',
                              'tags', 'ownership_scope', 'usage_permission', 'license', 'author',
                              'source_page', 'provider_asset_id', 'license_url', 'source_url',
                              'creator', 'license_name', 'expected_media_type']
        FROM media_assets a JOIN media_libraries l ON l.brand_id = a.brand_id
        ORDER BY l.id, a.content_hash, a.created_at, a.id
    """)
    op.add_column("media_assets", sa.Column("permissions", JSONB()))
    op.add_column("media_assets", sa.Column("provenance", JSONB()))
    op.execute("""
        UPDATE media_assets SET
            provenance = jsonb_build_object('legacy', true, 'source_type', source_type,
                                            'source_identity', source_identity),
            permissions = jsonb_build_object(
                'analyze_visual', true, 'analyze_audio', false, 'store_dialogue', false,
                'transfer_frames', false, 'transfer_dialogue', false, 'customer_preview', false,
                'commercial_picture',
                    COALESCE(details->>'usage_permission' = 'CAMPAIGN_RENDER', false),
                'commercial_audio', false, 'commercial_dialogue', false, 'license_reference', NULL
            )
    """)
    for column in ("permissions", "provenance"):
        op.alter_column("media_assets", column, nullable=False)

    op.add_column("media_visual_evidence", sa.Column("frame_prefix", sa.String(400)))
    op.execute("UPDATE media_visual_evidence SET frame_prefix = 'visual/' || brand_id || '/' || id")
    op.alter_column("media_visual_evidence", "frame_prefix", nullable=False)

    for table in ("media_assets", "media_visual_evidence", "machine_transcripts"):
        op.add_column(table, library_column())
        op.execute(f"""
            UPDATE {table} t SET library_id = l.id
            FROM media_libraries l WHERE l.brand_id = t.brand_id
        """)
        op.alter_column(table, "library_id", nullable=False)

    for table, index, columns in (
        (
            "media_assets",
            "uq_media_content",
            ["content_hash", "source_type", "purpose", "source_identity"],
        ),
        ("machine_transcripts", "uq_machine_transcript_key", ["cache_key"]),
        ("media_visual_evidence", "uq_visual_evidence_cache", ["cache_key"]),
    ):
        op.drop_index(index, table_name=table)
        op.create_index(index, table, ["library_id", *columns], unique=True)
        if table != "media_assets":
            op.create_foreign_key(
                f"{table}_library_id_fkey",
                table,
                "media_libraries",
                ["library_id"],
                ["id"],
                ondelete="CASCADE",
            )
        op.drop_column(table, "brand_id")
    op.create_foreign_key(
        "media_asset_file_fkey",
        "media_assets",
        "media_files",
        ["library_id", "content_hash"],
        ["library_id", "content_hash"],
        ondelete="CASCADE",
    )
    op.create_index("ix_media_assets_library_id", "media_assets", ["library_id"])

    op.create_table(
        "media_import_batches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("library_id", sa.Uuid(), sa.ForeignKey("media_libraries.id"), nullable=False),
        sa.Column("key", sa.String(120), nullable=False),
        sa.Column("manifest_hash", sa.String(64), nullable=False),
        sa.Column("operator", sa.String(160), nullable=False),
        sa.Column("account_id", sa.Uuid()),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("concurrency", sa.Integer(), nullable=False),
        sa.Column("request_budget", sa.Integer(), nullable=False),
        sa.Column("requests_reserved", sa.Integer(), nullable=False),
        sa.Column("paused", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("library_id", "key", name="uq_media_import_batch_key"),
        sa.CheckConstraint(
            "0 <= requests_reserved AND requests_reserved <= request_budget "
            "AND (request_budget = 0 OR account_id IS NOT NULL)",
            name="media_import_budget",
        ),
        sa.CheckConstraint("concurrency BETWEEN 1 AND 4", name="media_import_concurrency"),
    )
    op.add_column(
        "media_understandings",
        sa.Column("import_batch_id", sa.Uuid(), sa.ForeignKey("media_import_batches.id")),
    )
    op.create_index(
        "ix_media_understandings_import_batch_id", "media_understandings", ["import_batch_id"]
    )

    op.create_table(
        "media_import_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "batch_id",
            sa.Uuid(),
            sa.ForeignKey("media_import_batches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.String(120), nullable=False),
        sa.Column("request", JSONB(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("media_assets.id")),
        sa.Column("transcript_id", sa.Uuid(), sa.ForeignKey("media_analyses.id")),
        sa.Column("understanding_id", sa.Uuid(), sa.ForeignKey("media_understandings.id")),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(24), nullable=False),
        sa.Column("error", JSONB()),
        sa.Column("diagnostics", JSONB(), nullable=False),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("batch_id", "key", name="uq_media_import_item_key"),
        sa.CheckConstraint(
            "status IN ('PENDING','RUNNING','SUCCEEDED','PARTIAL','FAILED')",
            name="media_import_item_status",
        ),
    )
    op.create_index(
        "ix_media_import_claim", "media_import_items", ["batch_id", "status", "lease_until"]
    )


def downgrade():
    # Slice 2 has no way to represent platform ownership or S3 object locations.
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM media_import_batches)
               OR EXISTS (SELECT 1 FROM media_objects WHERE backend = 's3')
               OR EXISTS (
                    SELECT 1 FROM media_visual_evidence v
                    JOIN media_libraries l ON l.id = v.library_id
                    WHERE v.frame_prefix <> 'visual/' || l.brand_id || '/' || v.id
               )
               OR EXISTS (
                    SELECT 1 FROM media_assets a JOIN media_libraries l ON l.id = a.library_id
                    WHERE l.kind = 'PLATFORM'
               )
            THEN RAISE EXCEPTION 'Slice 2 cannot address platform assets or new storage locations';
            END IF;
        END $$;
    """)
    op.drop_table("media_import_items")
    op.drop_index("ix_media_understandings_import_batch_id", table_name="media_understandings")
    op.drop_column("media_understandings", "import_batch_id")
    op.drop_table("media_import_batches")
    op.drop_constraint("media_asset_file_fkey", "media_assets", type_="foreignkey")
    op.drop_index("ix_media_assets_library_id", table_name="media_assets")
    for table, index, columns in (
        (
            "media_assets",
            "uq_media_content",
            ["content_hash", "source_type", "purpose", "source_identity"],
        ),
        ("machine_transcripts", "uq_machine_transcript_key", ["cache_key"]),
        ("media_visual_evidence", "uq_visual_evidence_cache", ["cache_key"]),
    ):
        op.add_column(table, sa.Column("brand_id", sa.Uuid()))
        op.execute(f"""
            UPDATE {table} t SET brand_id = l.brand_id
            FROM media_libraries l WHERE l.id = t.library_id
        """)
        op.alter_column(table, "brand_id", nullable=False)
        op.create_foreign_key(
            f"{table}_brand_id_fkey",
            table,
            "brands",
            ["brand_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.drop_index(index, table_name=table)
        op.create_index(index, table, ["brand_id", *columns], unique=True)
        op.drop_column(table, "library_id")
    op.create_index("ix_media_assets_brand_id", "media_assets", ["brand_id"])
    op.drop_column("media_visual_evidence", "frame_prefix")
    op.drop_column("media_assets", "provenance")
    op.drop_column("media_assets", "permissions")
    op.drop_table("media_files")
    op.drop_table("media_objects")
    op.drop_table("media_libraries")
