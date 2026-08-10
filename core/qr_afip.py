"""
core/qr_afip.py
------------------
Genera el código QR obligatorio (RG AFIP/ARCA 4291) que tiene que llevar
todo comprobante electrónico. El QR codifica una URL con un JSON en
base64:

    https://www.afip.gob.ar/fe/qr/?p=<base64(json)>

con el JSON:
    {
      "ver": 1,
      "fecha": "2026-08-04",
      "cuit": 20307123456,
      "ptoVta": 1,
      "tipoCmp": 11,
      "nroCmp": 43,
      "importe": 1000.00,
      "moneda": "PES",
      "ctz": 1,
      "tipoDocRec": 99,
      "nroDocRec": 0,
      "tipoCodAut": "E",
      "codAut": 71234567891234
    }
"""
from __future__ import annotations

import json
import base64
from io import BytesIO
from datetime import date

import qrcode
from PIL import Image


def construir_url_qr(
    cuit_emisor: str,
    punto_venta: int,
    tipo_comprobante_afip: int,
    numero_comprobante: int,
    importe_total: float,
    tipo_doc_receptor: int,
    nro_doc_receptor: int,
    cae: str,
    fecha: date | None = None,
) -> str:
    fecha = fecha or date.today()
    payload = {
        "ver": 1,
        "fecha": fecha.strftime("%Y-%m-%d"),
        "cuit": int(cuit_emisor.replace("-", "")),
        "ptoVta": punto_venta,
        "tipoCmp": tipo_comprobante_afip,
        "nroCmp": numero_comprobante,
        "importe": round(importe_total, 2),
        "moneda": "PES",
        "ctz": 1,
        "tipoDocRec": tipo_doc_receptor,
        "nroDocRec": nro_doc_receptor,
        "tipoCodAut": "E",
        "codAut": int(cae),
    }
    data_b64 = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    return f"https://www.afip.gob.ar/fe/qr/?p={data_b64}"


def generar_imagen_qr(url: str) -> Image.Image:
    qr = qrcode.QRCode(border=1, box_size=6)
    qr.add_data(url)
    qr.make(fit=True)
    return qr.make_image(fill_color="black", back_color="white").convert("RGB")


def generar_qr_png_bytes(url: str) -> bytes:
    img = generar_imagen_qr(url)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
