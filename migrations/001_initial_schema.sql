-- =============================================================================
-- DeudAgente — Migración 001: Esquema inicial en Supabase (PostgreSQL)
-- =============================================================================

-- 1. Extensiones requeridas
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 2. Tipos enumerados
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'tipo_transaccion') THEN
        CREATE TYPE tipo_transaccion AS ENUM (
            'deuda_por_cobrar',
            'deuda_por_pagar',
            'abono_recibido',
            'abono_realizado',
            'entrada',
            'salida'
        );
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'moneda_tipo') THEN
        CREATE TYPE moneda_tipo AS ENUM ('USD', 'VES', 'USDT');
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'estado_transaccion') THEN
        CREATE TYPE estado_transaccion AS ENUM ('pending', 'confirmed', 'voided', 'cancelled');
    END IF;
END
$$;

-- 3. Tablas obligatorias

-- 3.1 Deudores / contactos frecuentes
CREATE TABLE IF NOT EXISTS deudores (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    alias_principal text NOT NULL UNIQUE,
    apodos text[] NOT NULL DEFAULT '{}',
    frecuencia_uso integer NOT NULL DEFAULT 0 CHECK (frecuencia_uso >= 0),
    ultima_actividad timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 3.2 Transacciones con triple referencia cambiaria congelada
CREATE TABLE IF NOT EXISTS transacciones (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    wamid text NOT NULL UNIQUE,
    deudor_id uuid REFERENCES deudores(id),
    deuda_padre_id uuid REFERENCES transacciones(id),
    tipo tipo_transaccion NOT NULL,
    monto numeric(14, 2) NOT NULL CHECK (monto > 0),
    moneda moneda_tipo NOT NULL,
    fecha_movimiento timestamptz NOT NULL DEFAULT now(),
    referencia text,
    descripcion text,
    tasa_bcv numeric(12, 4) CHECK (tasa_bcv IS NULL OR tasa_bcv > 0),
    tasa_usdt_p2p numeric(12, 4) CHECK (tasa_usdt_p2p IS NULL OR tasa_usdt_p2p > 0),
    tasa_personalizada numeric(12, 4) CHECK (tasa_personalizada IS NULL OR tasa_personalizada > 0),
    estado estado_transaccion NOT NULL DEFAULT 'pending',
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 3.3 Evidencias (captures privados en Google Drive con SHA-256 y OCR)
CREATE TABLE IF NOT EXISTS evidencias (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    transaccion_id uuid NOT NULL REFERENCES transacciones(id),
    drive_file_id text NOT NULL UNIQUE,
    drive_web_view_link text NOT NULL,
    file_name text NOT NULL,
    mime_type text NOT NULL,
    sha256_hash text NOT NULL,
    ocr_raw_json jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 3.4 Caché diario/intradía de tasas de cambio
CREATE TABLE IF NOT EXISTS tasas_cache (
    fecha date PRIMARY KEY,
    tasa_bcv numeric(12, 4) CHECK (tasa_bcv IS NULL OR tasa_bcv > 0),
    tasa_usdt_p2p numeric(12, 4) CHECK (tasa_usdt_p2p IS NULL OR tasa_usdt_p2p > 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- 3.5 Auditoría inmutable
CREATE TABLE IF NOT EXISTS auditoria (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    transaccion_id uuid NOT NULL REFERENCES transacciones(id),
    accion text NOT NULL,
    payload_anterior jsonb,
    payload_nuevo jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 4. Índices de rendimiento y búsqueda difusa
CREATE INDEX IF NOT EXISTS idx_deudores_alias_trgm
    ON deudores USING gin (alias_principal gin_trgm_ops);

CREATE INDEX IF NOT EXISTS idx_deudores_apodos_gin
    ON deudores USING gin (apodos);

CREATE INDEX IF NOT EXISTS idx_deudores_frecuencia
    ON deudores (frecuencia_uso DESC, ultima_actividad DESC NULLS LAST);

CREATE INDEX IF NOT EXISTS idx_transacciones_estado_fecha
    ON transacciones (estado, fecha_movimiento DESC);

CREATE INDEX IF NOT EXISTS idx_transacciones_deudor_id
    ON transacciones (deudor_id);

CREATE INDEX IF NOT EXISTS idx_transacciones_referencia
    ON transacciones (referencia)
    WHERE referencia IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_evidencias_transaccion_id
    ON evidencias (transaccion_id);

CREATE INDEX IF NOT EXISTS idx_auditoria_transaccion_id
    ON auditoria (transaccion_id);

-- 5. Triggers de contabilidad inmutable (sin DELETE físico en confirmed ni alteración en auditoria)
CREATE OR REPLACE FUNCTION fn_prevent_confirmed_delete()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.estado = 'confirmed' THEN
        RAISE EXCEPTION 'Contabilidad inmutable: prohibido eliminar transacciones confirmadas (id=%). Use anulación (voided).', OLD.id;
    END IF;
    RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS trg_prevent_confirmed_delete ON transacciones;
CREATE TRIGGER trg_prevent_confirmed_delete
    BEFORE DELETE ON transacciones
    FOR EACH ROW
    EXECUTE FUNCTION fn_prevent_confirmed_delete();

CREATE OR REPLACE FUNCTION fn_prevent_auditoria_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'La tabla auditoria es inmutable: no se permite %.', TG_OP;
END;
$$;

DROP TRIGGER IF EXISTS trg_prevent_auditoria_mutation ON auditoria;
CREATE TRIGGER trg_prevent_auditoria_mutation
    BEFORE UPDATE OR DELETE ON auditoria
    FOR EACH ROW
    EXECUTE FUNCTION fn_prevent_auditoria_mutation();

-- 6. Vista de saldos por deudor y moneda (exclusivamente transacciones confirmed)
CREATE OR REPLACE VIEW v_saldos_deudores AS
SELECT
    t.deudor_id,
    d.alias_principal,
    t.moneda,
    COALESCE(SUM(CASE WHEN t.tipo = 'deuda_por_cobrar' THEN t.monto ELSE 0 END), 0)::numeric(14, 2) AS total_por_cobrar,
    COALESCE(SUM(CASE WHEN t.tipo = 'abono_recibido' THEN t.monto ELSE 0 END), 0)::numeric(14, 2) AS total_abonos_recibidos,
    (
        COALESCE(SUM(CASE WHEN t.tipo = 'deuda_por_cobrar' THEN t.monto ELSE 0 END), 0)
        - COALESCE(SUM(CASE WHEN t.tipo = 'abono_recibido' THEN t.monto ELSE 0 END), 0)
    )::numeric(14, 2) AS saldo_por_cobrar,
    COALESCE(SUM(CASE WHEN t.tipo = 'deuda_por_pagar' THEN t.monto ELSE 0 END), 0)::numeric(14, 2) AS total_por_pagar,
    COALESCE(SUM(CASE WHEN t.tipo = 'abono_realizado' THEN t.monto ELSE 0 END), 0)::numeric(14, 2) AS total_abonos_realizados,
    (
        COALESCE(SUM(CASE WHEN t.tipo = 'deuda_por_pagar' THEN t.monto ELSE 0 END), 0)
        - COALESCE(SUM(CASE WHEN t.tipo = 'abono_realizado' THEN t.monto ELSE 0 END), 0)
    )::numeric(14, 2) AS saldo_por_pagar,
    (
        (
            COALESCE(SUM(CASE WHEN t.tipo = 'deuda_por_cobrar' THEN t.monto ELSE 0 END), 0)
            - COALESCE(SUM(CASE WHEN t.tipo = 'abono_recibido' THEN t.monto ELSE 0 END), 0)
        )
        - (
            COALESCE(SUM(CASE WHEN t.tipo = 'deuda_por_pagar' THEN t.monto ELSE 0 END), 0)
            - COALESCE(SUM(CASE WHEN t.tipo = 'abono_realizado' THEN t.monto ELSE 0 END), 0)
        )
    )::numeric(14, 2) AS saldo_neto
FROM transacciones t
INNER JOIN deudores d ON d.id = t.deudor_id
WHERE t.estado = 'confirmed'
  AND t.deudor_id IS NOT NULL
GROUP BY t.deudor_id, d.alias_principal, t.moneda;

-- 7. Funciones RPC para búsqueda difusa pg_trgm y operaciones atómicas

-- 7.1 Búsqueda difusa de deudores usando pg_trgm (umbral por defecto >= 0.4)
CREATE OR REPLACE FUNCTION fn_buscar_deudores_similares(
    p_query text,
    p_umbral real DEFAULT 0.4,
    p_limite integer DEFAULT 5
)
RETURNS TABLE (
    id uuid,
    alias_principal text,
    apodos text[],
    frecuencia_uso integer,
    ultima_actividad timestamptz,
    created_at timestamptz,
    similitud real
)
LANGUAGE sql
STABLE
AS $$
    SELECT
        d.id,
        d.alias_principal,
        d.apodos,
        d.frecuencia_uso,
        d.ultima_actividad,
        d.created_at,
        GREATEST(
            similarity(lower(d.alias_principal), lower(p_query)),
            COALESCE(
                (
                    SELECT MAX(similarity(lower(a), lower(p_query)))
                    FROM unnest(d.apodos) AS a
                ),
                0.0
            )
        )::real AS similitud
    FROM deudores d
    WHERE GREATEST(
            similarity(lower(d.alias_principal), lower(p_query)),
            COALESCE(
                (
                    SELECT MAX(similarity(lower(a), lower(p_query)))
                    FROM unnest(d.apodos) AS a
                ),
                0.0
            )
        ) >= p_umbral
    ORDER BY similitud DESC, d.frecuencia_uso DESC
    LIMIT p_limite;
$$;

-- 7.2 Confirmación atómica: estado pending -> confirmed, frecuencia_uso + 1 y auditoria
CREATE OR REPLACE FUNCTION fn_confirmar_transaccion(
    p_transaccion_id uuid
)
RETURNS SETOF transacciones
LANGUAGE plpgsql
AS $$
DECLARE
    v_before transacciones%ROWTYPE;
    v_after transacciones%ROWTYPE;
BEGIN
    SELECT *
    INTO v_before
    FROM transacciones
    WHERE id = p_transaccion_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Transacción no encontrada: %', p_transaccion_id;
    END IF;

    IF v_before.estado <> 'pending' THEN
        RAISE EXCEPTION 'Solo se pueden confirmar transacciones en estado pending (actual: %).', v_before.estado;
    END IF;

    UPDATE transacciones
    SET estado = 'confirmed'
    WHERE id = p_transaccion_id
    RETURNING * INTO v_after;

    IF v_after.deudor_id IS NOT NULL THEN
        UPDATE deudores
        SET frecuencia_uso = frecuencia_uso + 1,
            ultima_actividad = now()
        WHERE id = v_after.deudor_id;
    END IF;

    INSERT INTO auditoria (transaccion_id, accion, payload_anterior, payload_nuevo)
    VALUES (
        p_transaccion_id,
        'confirm',
        to_jsonb(v_before),
        to_jsonb(v_after)
    );

    RETURN NEXT v_after;
END;
$$;

-- 7.3 Anulación atómica: estado confirmed -> voided + contra-asiento + auditoria
CREATE OR REPLACE FUNCTION fn_anular_transaccion(
    p_transaccion_id uuid,
    p_motivo text DEFAULT 'Anulación solicitada por el usuario',
    p_contra_wamid text DEFAULT NULL
)
RETURNS SETOF transacciones
LANGUAGE plpgsql
AS $$
DECLARE
    v_before transacciones%ROWTYPE;
    v_voided transacciones%ROWTYPE;
    v_contra_tipo tipo_transaccion;
    v_contra_row transacciones%ROWTYPE;
BEGIN
    SELECT *
    INTO v_before
    FROM transacciones
    WHERE id = p_transaccion_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Transacción no encontrada: %', p_transaccion_id;
    END IF;

    IF v_before.estado <> 'confirmed' THEN
        RAISE EXCEPTION 'Solo se pueden anular transacciones confirmadas (actual: %).', v_before.estado;
    END IF;

    UPDATE transacciones
    SET estado = 'voided'
    WHERE id = p_transaccion_id
    RETURNING * INTO v_voided;

    INSERT INTO auditoria (transaccion_id, accion, payload_anterior, payload_nuevo)
    VALUES (
        p_transaccion_id,
        'void',
        to_jsonb(v_before),
        jsonb_build_object(
            'transaccion', to_jsonb(v_voided),
            'motivo', p_motivo
        )
    );

    IF p_contra_wamid IS NOT NULL THEN
        v_contra_tipo := CASE v_before.tipo
            WHEN 'deuda_por_cobrar' THEN 'abono_recibido'::tipo_transaccion
            WHEN 'abono_recibido' THEN 'deuda_por_cobrar'::tipo_transaccion
            WHEN 'deuda_por_pagar' THEN 'abono_realizado'::tipo_transaccion
            WHEN 'abono_realizado' THEN 'deuda_por_pagar'::tipo_transaccion
            WHEN 'entrada' THEN 'salida'::tipo_transaccion
            WHEN 'salida' THEN 'entrada'::tipo_transaccion
        END;

        INSERT INTO transacciones (
            wamid,
            deudor_id,
            deuda_padre_id,
            tipo,
            monto,
            moneda,
            fecha_movimiento,
            referencia,
            descripcion,
            tasa_bcv,
            tasa_usdt_p2p,
            tasa_personalizada,
            estado
        )
        VALUES (
            p_contra_wamid,
            v_before.deudor_id,
            v_before.id,
            v_contra_tipo,
            v_before.monto,
            v_before.moneda,
            now(),
            v_before.referencia,
            CONCAT('Contra-asiento de anulación (', v_before.id, '): ', COALESCE(p_motivo, '')),
            v_before.tasa_bcv,
            v_before.tasa_usdt_p2p,
            v_before.tasa_personalizada,
            'voided'
        )
        RETURNING * INTO v_contra_row;

        INSERT INTO auditoria (transaccion_id, accion, payload_anterior, payload_nuevo)
        VALUES (
            v_contra_row.id,
            'void_contra_entry',
            NULL,
            to_jsonb(v_contra_row)
        );
    END IF;

    RETURN NEXT v_voided;
END;
$$;

-- 8. Row Level Security (RLS) estricto: sin políticas para anon ni authenticated
ALTER TABLE deudores ENABLE ROW LEVEL SECURITY;
ALTER TABLE transacciones ENABLE ROW LEVEL SECURITY;
ALTER TABLE evidencias ENABLE ROW LEVEL SECURITY;
ALTER TABLE tasas_cache ENABLE ROW LEVEL SECURITY;
ALTER TABLE auditoria ENABLE ROW LEVEL SECURITY;

ALTER TABLE deudores FORCE ROW LEVEL SECURITY;
ALTER TABLE transacciones FORCE ROW LEVEL SECURITY;
ALTER TABLE evidencias FORCE ROW LEVEL SECURITY;
ALTER TABLE tasas_cache FORCE ROW LEVEL SECURITY;
ALTER TABLE auditoria FORCE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE deudores, transacciones, evidencias, tasas_cache, auditoria FROM anon, authenticated;
REVOKE ALL ON TABLE v_saldos_deudores FROM anon, authenticated;
REVOKE ALL ON FUNCTION fn_buscar_deudores_similares(text, real, integer) FROM anon, authenticated;
REVOKE ALL ON FUNCTION fn_confirmar_transaccion(uuid) FROM anon, authenticated;
REVOKE ALL ON FUNCTION fn_anular_transaccion(uuid, text, text) FROM anon, authenticated;
