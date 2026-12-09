"""Shared coding rules, captured per execution and used by every coding stage."""
from pydantic import BaseModel, ConfigDict, StrictBool


class CodingPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code_probes: StrictBool = False

    def requires_code(self, kind: str) -> bool:
        return kind == "evaluada" or (kind == "sondeo" and self.code_probes)

    @property
    def instructions(self) -> str:
        scope = (
            'Las preguntas evaluadas y las de sondeo deben llevar un código exacto del libro, no vacío.'
            if self.code_probes else
            'Solo las preguntas evaluadas deben llevar un código exacto del libro, no vacío. '
            'Para sondeos, "codigo" debe ser exactamente "" (vacío).'
        )
        return (
            scope + ' Todas las preguntas deben incluir comentario_pregunta, extracto_1, '
            'extracto_2, extracto_3 y reflexion_codigo basados en evidencia textual. '
            'La macrocategoría la asigna el programa desde el libro; no la incluyas en la respuesta. '
            'Esta configuración determina qué preguntas llevan código; el contexto del estudio orienta la interpretación.'
        )

    def validate_code(self, kind: str, code: str, labels: set[str] | None = None) -> None:
        if kind not in {"evaluada", "sondeo"}:
            raise ValueError("Tipo de pregunta inválido.")
        if self.requires_code(kind):
            if not code or (labels is not None and code not in labels):
                raise ValueError(f"En {kind}, codigo debe ser una etiqueta exacta del libro, no vacía.")
        elif code != "":
            raise ValueError("En sondeo, codigo debe ser '' con la configuración actual.")


def resolve_policy(value=None) -> CodingPolicy:
    return CodingPolicy.model_validate(value if value is not None else {})
