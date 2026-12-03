"""Repositorio de deudores: frecuentes, apodos y búsqueda difusa pg_trgm."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.db.models import Debtor, DebtorMatch


class DebtorRepository:
    """Gestiona la tabla `deudores` en Supabase."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def get_by_id(self, debtor_id: UUID) -> Debtor | None:
        """Obtiene un deudor por su UUID."""
        response = (
            self._client.table("deudores")
            .select("*")
            .eq("id", str(debtor_id))
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return Debtor.model_validate(rows[0]) if rows else None

    def get_top_frequent(self, limit: int = 20) -> list[Debtor]:
        """Retorna los deudores más frecuentes para inyectar contexto en la IA."""
        response = (
            self._client.table("deudores")
            .select("*")
            .order("frecuencia_uso", desc=True)
            .order("ultima_actividad", desc=True)
            .limit(limit)
            .execute()
        )
        return [Debtor.model_validate(row) for row in (response.data or [])]

    def list_all(self) -> list[Debtor]:
        """Lista todos los deudores ordenados por frecuencia de uso."""
        response = (
            self._client.table("deudores")
            .select("*")
            .order("frecuencia_uso", desc=True)
            .order("alias_principal")
            .execute()
        )
        return [Debtor.model_validate(row) for row in (response.data or [])]

    def find_by_alias(
        self,
        query: str,
        similarity_threshold: float = 0.4,
    ) -> DebtorMatch | None:
        """Resuelve un alias probando coincidencia exacta, array `apodos` y `pg_trgm`."""
        cleaned = query.strip()
        if not cleaned:
            return None

        # 1. Coincidencia exacta (insensible a mayúsculas) sobre alias_principal
        exact_resp = (
            self._client.table("deudores")
            .select("*")
            .ilike("alias_principal", cleaned)
            .limit(1)
            .execute()
        )
        if exact_resp.data:
            return DebtorMatch(
                debtor=Debtor.model_validate(exact_resp.data[0]),
                match_type="exact",
                similarity=1.0,
            )

        # 2. Coincidencia exacta dentro del array `apodos`
        nick_resp = (
            self._client.table("deudores")
            .select("*")
            .contains("apodos", [cleaned])
            .limit(1)
            .execute()
        )
        if nick_resp.data:
            return DebtorMatch(
                debtor=Debtor.model_validate(nick_resp.data[0]),
                match_type="nickname",
                similarity=1.0,
            )

        # 3. Búsqueda difusa con pg_trgm (RPC fn_buscar_deudores_similares)
        trgm_resp = self._client.rpc(
            "fn_buscar_deudores_similares",
            {
                "p_query": cleaned,
                "p_umbral": similarity_threshold,
                "p_limite": 1,
            },
        ).execute()
        if trgm_resp.data:
            best = trgm_resp.data[0]
            sim_score = float(best.get("similitud", similarity_threshold))
            debtor_payload = {k: v for k, v in best.items() if k != "similitud"}
            return DebtorMatch(
                debtor=Debtor.model_validate(debtor_payload),
                match_type="trigram",
                similarity=min(max(sim_score, 0.0), 1.0),
            )

        return None

    def create(self, alias_principal: str, apodos: list[str] | None = None) -> Debtor:
        """Crea un nuevo deudor normalizando alias y deduplicando apodos."""
        clean_alias = alias_principal.strip()
        if not clean_alias:
            raise ValueError("alias_principal no puede estar vacío.")

        clean_apodos: list[str] = []
        seen = {clean_alias.lower()}
        for apodo in apodos or []:
            candidate = apodo.strip()
            if candidate and candidate.lower() not in seen:
                clean_apodos.append(candidate)
                seen.add(candidate.lower())

        response = (
            self._client.table("deudores")
            .insert({"alias_principal": clean_alias, "apodos": clean_apodos})
            .execute()
        )
        rows = response.data or []
        if not rows:
            raise RuntimeError("Supabase no retornó el deudor creado.")
        return Debtor.model_validate(rows[0])

    def get_or_create(
        self,
        alias: str,
        similarity_threshold: float = 0.4,
    ) -> tuple[Debtor, bool]:
        """Busca un deudor existente o lo crea si no hay coincidencia suficiente.

        Retorna `(debtor, created)`.
        """
        match = self.find_by_alias(alias, similarity_threshold=similarity_threshold)
        if match is not None:
            return match.debtor, False
        return self.create(alias_principal=alias), True

    def add_nickname(self, debtor_id: UUID, nickname: str) -> Debtor:
        """Agrega un apodo nuevo al array `apodos` sin duplicados."""
        clean_nick = nickname.strip()
        if not clean_nick:
            raise ValueError("El apodo no puede estar vacío.")

        existing = self.get_by_id(debtor_id)
        if existing is None:
            raise LookupError(f"Deudor no encontrado: {debtor_id}")

        existing_lower = {existing.alias_principal.lower(), *(a.lower() for a in existing.apodos)}
        if clean_nick.lower() in existing_lower:
            return existing

        updated_apodos = [*existing.apodos, clean_nick]
        response = (
            self._client.table("deudores")
            .update({"apodos": updated_apodos})
            .eq("id", str(debtor_id))
            .execute()
        )
        rows = response.data or []
        if not rows:
            raise RuntimeError(f"No se pudo actualizar apodos para {debtor_id}")
        return Debtor.model_validate(rows[0])
