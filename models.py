"""Modelos de datos usados en todo el pipeline."""
from dataclasses import dataclass, field
from datetime import date
from typing import List


@dataclass
class Viaje:
    """Un viaje individual, tal como viene en la planilla/imagen de origen."""
    fecha: date
    patente: str          # ej: "AI 256 QH"
    vehiculo: str          # ej: "Furgón Renault Kangoo" (nunca viene en la planilla, siempre manual)
    ubicacion: str         # ej: "BENGOLEA", "GENERAL DEHEZA", "" (=> Rio Cuarto)
    cantidad: float
    precio_unitario: float

    @property
    def ubicacion_normalizada(self) -> str:
        return self.ubicacion.strip().upper() if self.ubicacion.strip() else "RIO CUARTO"

    @property
    def subtotal(self) -> float:
        return round(self.cantidad * self.precio_unitario, 2)


@dataclass
class LineaFactura:
    """Un renglón agrupado, listo para ir a la factura (como en el PDF de AFIP)."""
    patente: str
    vehiculo: str
    ubicacion: str
    precio_unitario: float
    cantidad: float
    dias: List[str] = field(default_factory=list)
    periodo_texto: str = ""  # ej: "Segunda quincena mes de Julio 2026"

    @property
    def subtotal(self) -> float:
        return round(self.cantidad * self.precio_unitario, 2)

    @property
    def ubicacion_texto(self) -> str:
        """Nombre de la ubicación listo para mostrar. Si viene vacía, es Río Cuarto."""
        return self.ubicacion.strip().title() if self.ubicacion.strip() else "Rio Cuarto"

    @property
    def dias_ordenados(self) -> List[str]:
        """self.dias son strings 'DD/MM'. Se ordenan por (mes, día) real,
        no alfabéticamente por string (si no, '05/08' queda antes que
        '31/07' aunque cronológicamente sea al revés)."""
        def clave(d: str) -> tuple:
            dia, mes = d.split("/")
            return (int(mes), int(dia))
        return sorted(self.dias, key=clave)

    @property
    def descripcion(self) -> str:
        dias_ordenados = self.dias_ordenados
        if not dias_ordenados:
            dias_txt = ""
        elif len(dias_ordenados) == 1:
            dias_txt = dias_ordenados[0]
        else:
            # "18/07, 28/07 y 31/07" -- antes quedaba "18/07/, 28/07/, 31/07"
            # por agregar la barra ANTES de unir en vez de usarla solo
            # como separador de día/mes dentro de cada elemento.
            dias_txt = ", ".join(dias_ordenados[:-1]) + f" y {dias_ordenados[-1]}"
        dia_txt = "día" if len(self.dias) == 1 else "días"
        return (
            f"Distribución MELI {self.vehiculo} {self.patente} {self.periodo_texto} "
            f"{self.ubicacion_texto} {dia_txt} {dias_txt}."
        ).strip()


@dataclass
class Factura:
    """Encabezado + líneas + datos que devuelve AFIP tras autorizar el CAE."""
    lineas: List[LineaFactura]
    receptor_cuit: str
    receptor_razon_social: str
    periodo_desde: date
    periodo_hasta: date
    cae: str = ""
    cae_vto: str = ""
    numero_comprobante: int = 0
    punto_venta: int = 1

    @property
    def subtotal(self) -> float:
        return round(sum(l.subtotal for l in self.lineas), 2)

    @property
    def importe_total(self) -> float:
        return self.subtotal  # sin otros tributos por ahora