"""
Etapa 2 del pipeline: Agrupar viajes.

Junta los viajes individuales en renglones de factura, agrupando por
(patente, vehículo, ubicación, precio_unitario) -- así es como se ve en la
factura real: Bengolea y Gral. Deheza quedan como renglones separados
(distinto lugar) aunque tengan el mismo precio, mientras que los 3 viajes
de Río Cuarto al mismo precio se combinan en un solo renglón con
cantidad=3.
"""
from collections import OrderedDict
from datetime import date
from typing import List, Optional, Tuple

from models import LineaFactura, Viaje

MESES_TXT = {
    1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril", 5: "Mayo", 6: "Junio",
    7: "Julio", 8: "Agosto", 9: "Septiembre", 10: "Octubre", 11: "Noviembre", 12: "Diciembre",
}


def _periodo_texto(
    periodo_desde: Optional[date],
    periodo_hasta: Optional[date],
    viajes: List[Viaje],
) -> str:
    """Ej: 'Segunda quincena mes de Julio 2026'.

    La quincena ahora se calcula a partir del período facturado (los
    campos "Período desde/hasta" que carga el usuario), NO de las fechas
    de los viajes sueltos: días 1 al 15 = Primera quincena, días 16 al
    30/31 = Segunda quincena. El mes/año del texto también se toman del
    período (se usa `periodo_desde`, o `periodo_hasta` si falta el
    primero).

    Si todavía no se cargó ningún período (los dos campos vacíos), se usa
    como respaldo la fecha del primer viaje, igual que antes, para que la
    vista previa no se rompa.
    """
    referencia = periodo_desde or periodo_hasta
    if referencia is not None:
        dia, mes, anio = referencia.day, referencia.month, referencia.year
    elif viajes:
        dia, mes, anio = viajes[0].fecha.day, viajes[0].fecha.month, viajes[0].fecha.year
    else:
        return ""

    quincena = "Primera quincena" if dia <= 15 else "Segunda quincena"
    return f"{quincena} mes de {MESES_TXT[mes]} {anio}"


def agrupar_viajes(
    viajes: List[Viaje],
    periodo_desde: Optional[date] = None,
    periodo_hasta: Optional[date] = None,
) -> List[LineaFactura]:
    """Agrupa una lista de Viaje en renglones de LineaFactura.

    `periodo_desde` / `periodo_hasta` son el período facturado que carga
    el usuario en la pantalla (no las fechas de los viajes individuales);
    se usan únicamente para calcular la quincena/mes/año del texto de la
    descripción. Son opcionales para no romper la vista previa si el
    usuario todavía no los completó.
    """
    grupos: "OrderedDict[Tuple[str, str, str, float], LineaFactura]" = OrderedDict()
    periodo_txt = _periodo_texto(periodo_desde, periodo_hasta, viajes)

    for v in viajes:
        clave = (v.patente, v.vehiculo, v.ubicacion_normalizada, round(v.precio_unitario, 2))
        if clave not in grupos:
            grupos[clave] = LineaFactura(
                patente=v.patente,
                vehiculo=v.vehiculo,
                ubicacion=v.ubicacion,  # se conserva el texto original (puede ser "")
                precio_unitario=v.precio_unitario,
                cantidad=0,
                dias=[],
                periodo_texto=periodo_txt,
            )
        linea = grupos[clave]
        linea.cantidad += v.cantidad
        linea.dias.append(f"{v.fecha.day:02d}/{v.fecha.month:02d}")

    return list(grupos.values())