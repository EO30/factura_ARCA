"""
core/wsaa_client.py
---------------------
Cliente del Web Service de Autenticación y Autorización (WSAA) de ARCA.

Flujo:
    1) Armar el TRA (Ticket de Requerimiento de Acceso), un XML chico
       con un uniqueId y una ventana de tiempo de validez.
    2) Firmarlo con CMS/PKCS7 (ver core/crypto_utils.py).
    3) Mandarlo en base64 al método LoginCms del WSAA (SOAP 1.1).
    4) Guardar el Token + Sign devuelto (el "TA", vale 12hs) en disco
       para no pedir uno nuevo en cada factura.

Nota sobre las URLs: son las históricas de AFIP, que ARCA mantuvo
funcionando igual tras el cambio de nombre (ver wsfe_client.py para más
detalle). Si en algún momento ARCA publica endpoints nuevos, alcanza con
actualizar las constantes de este archivo.
"""
from __future__ import annotations

import re
import time
import base64
from pathlib import Path
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from typing import Optional

import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography import x509

from . import crypto_utils

WSAA_URL = {
    "produccion": "https://wsaa.afip.gov.ar/ws/services/LoginCms",
    "homologacion": "https://wsaahomo.afip.gov.ar/ws/services/LoginCms",
}

SOAP_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:wsaa="http://wsaa.view.sua.dvadac.desein.afip.gov">
  <soapenv:Header/>
  <soapenv:Body>
    <wsaa:loginCms>
      <wsaa:in0>{cms_b64}</wsaa:in0>
    </wsaa:loginCms>
  </soapenv:Body>
</soapenv:Envelope>"""


class WSAAError(Exception):
    pass


@dataclass
class TicketAcceso:
    token: str
    sign: str
    expiration_time: datetime

    def vencido(self, margen_minutos: int = 5) -> bool:
        return datetime.now(timezone.utc) >= (self.expiration_time - timedelta(minutes=margen_minutos))


def _armar_tra(servicio: str = "wsfe") -> bytes:
    ahora = datetime.now(timezone.utc)
    generation_time = (ahora - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S%z")
    expiration_time = (ahora + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S%z")
    # formatear el offset como +00:00 en vez de +0000
    generation_time = generation_time[:-2] + ":" + generation_time[-2:]
    expiration_time = expiration_time[:-2] + ":" + expiration_time[-2:]

    tra = f"""<?xml version="1.0" encoding="UTF-8"?>
<loginTicketRequest version="1.0">
  <header>
    <uniqueId>{int(time.time())}</uniqueId>
    <generationTime>{generation_time}</generationTime>
    <expirationTime>{expiration_time}</expirationTime>
  </header>
  <service>{servicio}</service>
</loginTicketRequest>"""
    return tra.encode("utf-8")


def _parsear_respuesta(xml_texto: str) -> TicketAcceso:
    def extraer(tag: str) -> str:
        m = re.search(fr"<{tag}>(.*?)</{tag}>", xml_texto, re.DOTALL)
        if not m:
            raise WSAAError(f"No se encontró <{tag}> en la respuesta del WSAA")
        return m.group(1)

    token = extraer("token")
    sign = extraer("sign")
    exp_str = extraer("expirationTime")
    # Acepta tanto "2026-08-04T18:30:00-03:00" (formato típico del WSAA)
    # como variantes con microsegundos (p.ej. al releer nuestro propio caché).
    expiration = datetime.fromisoformat(exp_str)
    if expiration.tzinfo is None:
        expiration = expiration.replace(tzinfo=timezone.utc)
    else:
        expiration = expiration.astimezone(timezone.utc)
    return TicketAcceso(token=token, sign=sign, expiration_time=expiration)


def solicitar_ta(
    clave: rsa.RSAPrivateKey,
    certificado: x509.Certificate,
    ambiente: str = "produccion",
    servicio: str = "wsfe",
    timeout: int = 20,
) -> TicketAcceso:
    """Pide un Token+Sign nuevo al WSAA. Lanza WSAAError si algo falla."""
    tra = _armar_tra(servicio)
    cms = crypto_utils.firmar_tra_cms(clave, certificado, tra)
    cms_b64 = base64.b64encode(cms).decode("ascii")

    body = SOAP_TEMPLATE.format(cms_b64=cms_b64)
    url = WSAA_URL[ambiente]
    headers = {
        "Content-Type": "text/xml; charset=utf-8",
        "SOAPAction": "",
    }
    try:
        resp = requests.post(url, data=body.encode("utf-8"), headers=headers, timeout=timeout)
    except requests.RequestException as e:
        raise WSAAError(f"No se pudo conectar al WSAA ({ambiente}): {e}") from e

    if resp.status_code != 200:
        if "coe.alreadyAuthenticated" in resp.text:
            raise WSAAError(
                "ARCA ya tiene un Token vigente para este certificado y servicio. "
                "Esperá a que venza o reutilizá el TA guardado."
            )
        raise WSAAError(f"WSAA respondió {resp.status_code}: {resp.text[:400]}")

    # La respuesta SOAP trae adentro, escapado, el XML de loginTicketResponse
    m = re.search(r"<loginCmsReturn>(.*?)</loginCmsReturn>", resp.text, re.DOTALL)
    if not m:
        raise WSAAError(f"Respuesta inesperada del WSAA: {resp.text[:400]}")
    import html
    login_ticket_xml = html.unescape(m.group(1))
    return _parsear_respuesta(login_ticket_xml)


def guardar_ta(ta: TicketAcceso, destino: Path) -> None:
    xml = (
        "<loginTicketResponse>"
        f"<token>{ta.token}</token>"
        f"<sign>{ta.sign}</sign>"
        f"<expirationTime>{ta.expiration_time.isoformat()}</expirationTime>"
        "</loginTicketResponse>"
    )
    destino.write_text(xml, encoding="utf-8")


def cargar_ta(origen: Path) -> Optional[TicketAcceso]:
    if not origen.exists():
        return None
    texto = origen.read_text(encoding="utf-8")
    try:
        return _parsear_respuesta(texto)
    except WSAAError:
        return None


def obtener_ta_vigente(
    clave: rsa.RSAPrivateKey,
    certificado: x509.Certificate,
    ruta_cache: Path,
    ambiente: str = "produccion",
    servicio: str = "wsfe",
) -> TicketAcceso:
    """
    Devuelve un TA utilizable: reusa el cacheado en disco si todavía no
    venció (ni está por vencer en los próximos 5 minutos); si no, pide
    uno nuevo y lo guarda.
    """
    ta = cargar_ta(ruta_cache)
    if ta and not ta.vencido():
        return ta
    ta = solicitar_ta(clave, certificado, ambiente=ambiente, servicio=servicio)
    guardar_ta(ta, ruta_cache)
    return ta
