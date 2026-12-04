-- =============================================================================
-- DeudAgente — Migración 002: Balance de Divisas (FX) y Recordatorios de Cobro
-- =============================================================================

-- 1. Ampliar enum tipo_transaccion para compra y venta de divisas (USD / USDT)
ALTER TYPE tipo_transaccion ADD VALUE IF NOT EXISTS 'compra_divisa';
ALTER TYPE tipo_transaccion ADD VALUE IF NOT EXISTS 'venta_divisa';

-- 2. Enums para recordatorios de cobro
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'estado_recordatorio') THEN
        CREATE TYPE estado_recordatorio AS ENUM ('pending', 'sent', 'completed', 'cancelled');
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'recurrencia_recordatorio') THEN
        CREATE TYPE recurrencia_recordatorio AS ENUM ('once', 'daily', 'weekly', 'monthly');
    END IF;
END
$$;

-- 3. Tabla de recordatorios de cobro
CREATE TABLE IF NOT EXISTS recordatorios_cobro (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    deudor_id uuid NOT NULL REFERENCES deudores(id),
    transaccion_id uuid REFERENCES transacciones(id),
    monto_esperado numeric(14, 2) CHECK (monto_esperado IS NULL OR monto_esperado > 0),
    moneda moneda_tipo NOT NULL DEFAULT 'USD',
    mensaje text,
    programado_para timestamptz NOT NULL,
    recurrencia recurrencia_recordatorio NOT NULL DEFAULT 'once',
    estado estado_recordatorio NOT NULL DEFAULT 'pending',
    ultimo_envio timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 4. Índices de rendimiento
CREATE INDEX IF NOT EXISTS idx_recordatorios_estado_programado
    ON recordatorios_cobro (estado, programado_para ASC);

CREATE INDEX IF NOT EXISTS idx_recordatorios_deudor_id
    ON recordatorios_cobro (deudor_id);

CREATE INDEX IF NOT EXISTS idx_transacciones_fx_confirmed
    ON transacciones (moneda, tipo, fecha_movimiento DESC)
    WHERE estado = 'confirmed' AND tipo IN ('compra_divisa', 'venta_divisa');

-- 5. Vista v_balance_divisas (USD y USDT comprados vs. vendidos, tasa promedio ponderada y spread)
CREATE OR REPLACE VIEW v_balance_divisas AS
WITH fx_rows AS (
    SELECT
        t.moneda,
        t.tipo,
        t.monto,
        COALESCE(t.tasa_personalizada, t.tasa_usdt_p2p, t.tasa_bcv) AS tasa_efectiva
    FROM transacciones t
    WHERE t.estado = 'confirmed'
      AND t.tipo IN ('compra_divisa', 'venta_divisa')
      AND t.moneda IN ('USD', 'USDT')
),
agg AS (
    SELECT
        moneda,
        COALESCE(SUM(CASE WHEN tipo = 'compra_divisa' THEN monto ELSE 0 END), 0)::numeric(14, 2) AS total_comprado,
        COALESCE(SUM(CASE WHEN tipo = 'venta_divisa' THEN monto ELSE 0 END), 0)::numeric(14, 2) AS total_vendido,
        COALESCE(SUM(CASE WHEN tipo = 'compra_divisa' THEN monto * COALESCE(tasa_efectiva, 0) ELSE 0 END), 0)::numeric(18, 2) AS ves_gastado_compras,
        COALESCE(SUM(CASE WHEN tipo = 'venta_divisa' THEN monto * COALESCE(tasa_efectiva, 0) ELSE 0 END), 0)::numeric(18, 2) AS ves_recibido_ventas,
        COUNT(*) FILTER (WHERE tipo = 'compra_divisa')::integer AS operaciones_compra,
        COUNT(*) FILTER (WHERE tipo = 'venta_divisa')::integer AS operaciones_venta
    FROM fx_rows
    GROUP BY moneda
)
SELECT
    moneda,
    total_comprado,
    total_vendido,
    (total_comprado - total_vendido)::numeric(14, 2) AS saldo_neto_divisa,
    ves_gastado_compras,
    ves_recibido_ventas,
    CASE
        WHEN total_comprado > 0 THEN ROUND(ves_gastado_compras / total_comprado, 4)
        ELSE NULL
    END::numeric(12, 4) AS tasa_promedio_compra,
    CASE
        WHEN total_vendido > 0 THEN ROUND(ves_recibido_ventas / total_vendido, 4)
        ELSE NULL
    END::numeric(12, 4) AS tasa_promedio_venta,
    CASE
        WHEN total_comprado > 0 AND total_vendido > 0
            THEN ROUND((ves_recibido_ventas / total_vendido) - (ves_gastado_compras / total_comprado), 4)
        ELSE NULL
    END::numeric(12, 4) AS spread_promedio_ves,
    operaciones_compra,
    operaciones_venta
FROM agg;

-- 6. Actualizar fn_anular_transaccion para contemplar contra-asientos de compra/venta de divisas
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
            WHEN 'compra_divisa' THEN 'venta_divisa'::tipo_transaccion
            WHEN 'venta_divisa' THEN 'compra_divisa'::tipo_transaccion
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

-- 7. Row Level Security (RLS) estricto para recordatorios_cobro y v_balance_divisas
ALTER TABLE recordatorios_cobro ENABLE ROW LEVEL SECURITY;
ALTER TABLE recordatorios_cobro FORCE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE recordatorios_cobro FROM anon, authenticated;
REVOKE ALL ON TABLE v_balance_divisas FROM anon, authenticated;
