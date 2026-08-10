"""
Etapa 1 del pipeline: Imagen/Excel -> lista de Viaje

- Si la entrada es una imagen (jpg/png), se usa OCR (pytesseract) para
  extraer el texto de la tabla y luego se parsea con expresiones regulares.
  Antes del OCR se preprocesa la imagen (escala de grises, upscale y
  eliminación de las líneas de la grilla) porque tesseract intenta leer
  esas líneas como texto y eso rompe la segmentación de columnas
  (ej: la cantidad "1" desaparece o se confunde con el borde).
- Si la entrada es Excel/CSV, se usa pandas directamente (mucho más
  confiable que el OCR, por eso se prefiere siempre que esté disponible).

IMPORTANTE: para el flujo de imagen, la patente NO se detecta desde la
foto. En las planillas de origen la celda de patente suele venir
combinada/compartida entre varias filas, y solo aparece una vez pegada a
otra fila de datos (ej: "AI 256 QH 18-jul 1 $ 94.953,18"), lo que hace que
la detección por línea sea poco confiable. Por eso `leer_desde_imagen`
ahora exige `patente_default` y lo usa para todas las filas.

Lo mismo pasa con el vehículo: no viene en ninguna columna de la planilla
de origen (ver formato más abajo), así que tanto `leer_desde_imagen` como
`leer_desde_excel` exigen `vehiculo_default` y lo usan para todas las
filas leídas.

Formato esperado de la tabla de origen (como la planilla de ejemplo):

    Patente     | Fecha        | Cantidad | Precio
    ------------|--------------|----------|-----------
    AI 256 QH   | 17-jul BENGOLEA | 1     | 126.036,42
    AI 256 QH   | 18-jul          | 1     | 94.953,18
    ...
"""
import os
import re
from datetime import date
from pathlib import Path
from typing import List, Optional

import cv2
import numpy as np
import pandas as pd
import pytesseract

from config import PathConfig
from models import Viaje

MESES = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
    "jul": 7, "ago": 8, "sep": 9, "oct": 10, "nov": 11, "dic": 12,
}

# "17-jul BENGOLEA"  -> día=17, mes=jul, ubicacion="BENGOLEA"
FECHA_UBIC_RE = re.compile(
    r"(?P<dia>\d{1,2})[\-/](?P<mes>[a-zA-Záéíóú]{3,})\s*(?P<ubic>[A-ZÁÉÍÓÚa-z ]*)"
)


def _parse_fecha_ubicacion(texto: str, anio: int) -> tuple[date, str]:
    """Convierte '17-jul BENGOLEA' -> (date(anio,7,17), 'BENGOLEA')."""
    match = FECHA_UBIC_RE.search(texto.strip())
    if not match:
        raise ValueError(f"No se pudo interpretar la fecha/ubicación: {texto!r}")
    dia = int(match.group("dia"))
    mes_txt = match.group("mes")[:3].lower()
    mes = MESES.get(mes_txt)
    if mes is None:
        raise ValueError(f"Mes no reconocido en: {texto!r}")
    ubicacion = match.group("ubic").strip()
    return date(anio, mes, dia), ubicacion


def _parse_monto_ar(texto: str) -> float:
    """'126.036,42' -> 126036.42 (formato numérico argentino)."""
    limpio = str(texto).strip().replace("$", "").strip()
    limpio = limpio.replace(".", "").replace(",", ".")
    return float(limpio)


def _requerir_vehiculo(vehiculo_default: Optional[str], nombre_func: str) -> str:
    """Valida y normaliza vehiculo_default: es obligatorio en ambos lectores
    porque el vehículo nunca viene en la planilla/imagen de origen."""
    if not vehiculo_default or not vehiculo_default.strip():
        raise ValueError(
            f"{nombre_func} requiere vehiculo_default: el vehículo no viene "
            "en el archivo de origen, hay que indicarlo manualmente "
            f"(ej: {nombre_func}(path, anio, patente_default=..., vehiculo_default='Furgón Kangoo'))."
        )
    return vehiculo_default.strip()


def leer_desde_excel(
    path: str | Path,
    anio: int,
    patente_default: Optional[str] = None,
    vehiculo_default: Optional[str] = None,
) -> List[Viaje]:
    """
    Lee viajes desde un archivo .xlsx/.csv usando pandas.
    Se asume que la planilla tiene columnas: Patente (opcional, puede venir
    como encabezado de sección tipo la del ejemplo), Fecha/Ubicación, Cantidad, Precio.
    El vehículo nunca viene en la planilla, así que `vehiculo_default` es
    obligatorio y se usa para todas las filas.
    """
    vehiculo_default = _requerir_vehiculo(vehiculo_default, "leer_desde_excel")

    path = Path(path)
    if path.suffix.lower() in (".xlsx", ".xls"):
        df = pd.read_excel(path, header=None)
    else:
        df = pd.read_csv(path, header=None)

    viajes: List[Viaje] = []
    patente_actual = patente_default or ""

    for _, row in df.iterrows():
        col_patente, col_fecha, col_cant, col_precio = (row.iloc[0], row.iloc[1], row.iloc[2], row.iloc[3])

        # Si la primera columna trae una patente nueva, actualizamos el contexto
        if pd.notna(col_patente) and str(col_patente).strip():
            patente_actual = str(col_patente).strip()

        if pd.isna(col_fecha) or pd.isna(col_cant) or pd.isna(col_precio):
            continue  # fila de totales u otra fila no relevante

        try:
            fecha, ubicacion = _parse_fecha_ubicacion(str(col_fecha), anio)
            cantidad = float(col_cant)
            precio = _parse_monto_ar(col_precio) if isinstance(col_precio, str) else float(col_precio)
        except (ValueError, TypeError):
            continue  # fila que no matchea el patrón esperado (headers, totales, etc.)

        viajes.append(Viaje(
            fecha=fecha,
            patente=patente_actual,
            vehiculo=vehiculo_default,
            ubicacion=ubicacion,
            cantidad=cantidad,
            precio_unitario=precio,
        ))

    return viajes


def _preprocesar_imagen(path: str | Path) -> np.ndarray:
    """
    Prepara la imagen para el OCR:
      1. Escala de grises + upscale (x4) para que los números chicos
         (ej. la columna "Cantidad") sean legibles.
      2. Elimina las líneas horizontales/verticales de la grilla de la
         tabla, que tesseract intenta leer como texto y termina
         confundiendo la segmentación de columnas (esto es lo que hacía
         que la cantidad "1" desapareciera o el monto saliera incompleto).

    Devuelve una imagen en blanco y negro (texto negro sobre fondo blanco)
    lista para pasarle a pytesseract.
    """
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError(f"No se pudo abrir la imagen: {path}")

    factor = 4
    img = cv2.resize(
        img, (img.shape[1] * factor, img.shape[0] * factor), interpolation=cv2.INTER_CUBIC
    )

    # Binarizamos (texto blanco sobre fondo negro para las operaciones morfológicas)
    _, bw = cv2.threshold(img, 150, 255, cv2.THRESH_BINARY_INV)

    # Detectamos líneas largas horizontales y verticales (los bordes de la tabla)
    horiz_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (60, 1))
    vert_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 60))
    horiz = cv2.morphologyEx(bw, cv2.MORPH_OPEN, horiz_kernel)
    vert = cv2.morphologyEx(bw, cv2.MORPH_OPEN, vert_kernel)
    lineas = cv2.bitwise_or(horiz, vert)

    # Las restamos de la imagen original, dejando solo el texto
    limpia = cv2.bitwise_and(bw, cv2.bitwise_not(lineas))
    limpia = cv2.bitwise_not(limpia)  # volvemos a texto negro sobre blanco

    return limpia


def leer_desde_imagen(
    path: str | Path,
    anio: int,
    patente_default: Optional[str] = None,
    vehiculo_default: Optional[str] = None,
) -> List[Viaje]:
    """
    Lee viajes desde una imagen (foto/captura de planilla) usando OCR.
    Requiere tesseract-ocr instalado en el sistema (o empaquetado con la app).

    `patente_default` y `vehiculo_default` son OBLIGATORIOS acá: ni la
    patente ni el vehículo se detectan de forma confiable desde la imagen
    (ver docstring del módulo), así que se le asignan a todos los viajes
    leídos de esta tabla.
    """
    if not patente_default or not patente_default.strip():
        raise ValueError(
            "leer_desde_imagen requiere patente_default: la patente no se "
            "detecta de forma confiable desde la imagen, hay que indicarla "
            "manualmente (ej: leer_desde_imagen(path, anio, patente_default='AI 256 QH'))."
        )
    patente_default = patente_default.strip()
    vehiculo_default = _requerir_vehiculo(vehiculo_default, "leer_desde_imagen")

    if PathConfig.TESSERACT_CMD:
        pytesseract.pytesseract.tesseract_cmd = PathConfig.TESSERACT_CMD
    if PathConfig.TESSDATA_PREFIX:
        os.environ["TESSDATA_PREFIX"] = PathConfig.TESSDATA_PREFIX

    img_procesada = _preprocesar_imagen(path)
    # OCR en modo texto plano; --psm 6 asume un bloque uniforme de texto (tabla)
    texto_ocr = pytesseract.image_to_string(img_procesada, lang="spa", config="--psm 6")

    viajes: List[Viaje] = []

    for linea in texto_ocr.splitlines():
        linea = linea.strip()
        if not linea:
            continue

        # Detectar línea con fecha [+ ubicación] + cantidad + precio
        try:
            fecha, ubicacion = _parse_fecha_ubicacion(linea, anio)
        except ValueError:
            continue  # línea que no es un renglón de viaje (encabezado, total, etc.)

        # Filtramos "números" que en realidad son ruido del OCR sin ningún
        # dígito (ej. un "." o "," suelto tomado de un borde de la tabla),
        # porque si no se cuelan como si fueran la cantidad o el precio.
        numeros = [n for n in re.findall(r"[\d.,]+", linea) if any(c.isdigit() for c in n)]
        if len(numeros) < 2:
            continue  # no encontramos cantidad + precio

        try:
            cantidad = float(numeros[-2].replace(",", "."))
            precio = _parse_monto_ar(numeros[-1])
        except ValueError:
            continue

        viajes.append(Viaje(
            fecha=fecha,
            patente=patente_default,
            vehiculo=vehiculo_default,
            ubicacion=ubicacion,
            cantidad=cantidad,
            precio_unitario=precio,
        ))

    return viajes


def leer_viajes(
    path: str | Path,
    anio: int,
    patente_default: Optional[str] = None,
    vehiculo_default: Optional[str] = None,
) -> List[Viaje]:
    """Punto de entrada único: detecta el tipo de archivo y delega."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg", ".png", ".webp"):
        return leer_desde_imagen(path, anio, patente_default, vehiculo_default)
    elif ext in (".xlsx", ".xls", ".csv"):
        return leer_desde_excel(path, anio, patente_default, vehiculo_default)
    else:
        raise ValueError(f"Formato de archivo no soportado: {ext}")