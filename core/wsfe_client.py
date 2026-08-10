"""
core/wsfe_client.py
---------------------
Cliente del Web Service de Facturación Electrónica (WSFEv1) de ARCA.

Implementa las tres llamadas que necesita la app:
    - fe_dummy()                  -> probar que el servicio está arriba
                                      (Paso 5 del asistente: "WSFE conectado")
    - fe_comp_ultimo_autorizado() -> último número usado en un punto de venta
    - fe_cae_solicitar()          -> pedir el CAE de una factura nueva

Las URLs son las históricas de AFIP (dominio afip.gov.ar para los
servicios SOAP, distinto del sitio afip.gob.ar). ARCA las mantuvo
operativas después del cambio de nombre en 2024. Si ARCA publica
endpoints propios más adelante, esto es lo único que hay que tocar.
"""
from __future__ import annotations

import re
import ssl
import html
from dataclasses import dataclass
from datetime import date
from typing import Optional

import requests
from requests.adapters import HTTPAdapter

WSFE_URL = {
    "produccion": "https://servicios1.afip.gov.ar/wsfev1/service.asmx",
    "homologacion": "https://wswhomo.afip.gov.ar/wsfev1/service.asmx",
}


class _AfipTLSAdapter(HTTPAdapter):
    """
    Adapter de requests que baja el nivel mínimo de seguridad de OpenSSL
    (SECLEVEL) SOLO para las conexiones que usan este adapter.

    Motivo: el servidor de WSFE de ARCA (servicios1.afip.gov.ar) todavía
    negocia parámetros Diffie-Hellman "chicos" que OpenSSL 3.x (el que
    trae Python 3.11+) rechaza por default con:
        ssl.SSLError: [SSL: DH_KEY_TOO_SMALL] dh key too small

    Esto es un problema del lado del servidor de ARCA, no de esta app ni
    de tu certificado. Bajar el SECLEVEL a 1 le permite a OpenSSL seguir
    negociando esas claves DH viejas sin tocar la configuración TLS
    global de Python (que se mantiene estricta para todo lo demás).
    """

    def _contexto_relajado(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
        return ctx

    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = self._contexto_relajado()
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, *args, **kwargs):
        kwargs["ssl_context"] = self._contexto_relajado()
        return super().proxy_manager_for(*args, **kwargs)


def _session_wsfe() -> requests.Session:
    """Sesión de requests con el adapter especial montado solo para los
    hosts de WSFE de ARCA (producción y homologación)."""
    s = requests.Session()
    s.mount("https://servicios1.afip.gov.ar", _AfipTLSAdapter())
    s.mount("https://wswhomo.afip.gov.ar", _AfipTLSAdapter())
    return s


# Una sola sesión reutilizada entre llamadas (evita rehacer el setup TLS
# en cada request).
_SESSION = _session_wsfe()

NS = "http://ar.gov.afip.dif.FEV1/"

# Alícuotas de IVA que usa ARCA (Id -> porcentaje)
ALICUOTAS_IVA = {
    3: 0.0,
    4: 10.5,
    5: 21.0,
    6: 27.0,
    8: 5.0,
    9: 2.5,
}

# Tipos de comprobante más comunes para un comercio chico / monotributista
TIPO_COMPROBANTE = {
    "A": 1,
    "B": 6,
    "C": 11,
}

# Qué letras puede emitir un emisor según su condición IVA.
TIPOS_PERMITIDOS_POR_CONDICION_IVA = {
    "Monotributo": ["C"],
    "Responsable Inscripto": ["A", "B"],
    "Exento": ["C"],
}


def tipos_comprobante_permitidos(condicion_iva_emisor: str) -> list[str]:
    """Letras de comprobante que puede emitir un emisor según su condición
    IVA. Si la condición no está mapeada, devuelve ["C"] como fallback
    seguro (nunca habilita A/B para un emisor mal configurado)."""
    return TIPOS_PERMITIDOS_POR_CONDICION_IVA.get(condicion_iva_emisor, ["C"])


class WSFEError(Exception):
    pass


def _auth_xml(token: str, sign: str, cuit: str) -> str:
    return f"""<ar:Auth>
        <ar:Token>{token}</ar:Token>
        <ar:Sign>{sign}</ar:Sign>
        <ar:Cuit>{cuit}</ar:Cuit>
      </ar:Auth>"""


def _post(ambiente: str, soap_action: str, body_xml: str, timeout: int = 25) -> str:
    envelope = f"""<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    {body_xml}
  </soap:Body>
</soap:Envelope>"""
    url = WSFE_URL[ambiente]
    headers = {
        "Content-Type": "text/xml; charset=utf-8",
        "SOAPAction": f"{NS}{soap_action}",
    }
    try:
        resp = _SESSION.post(url, data=envelope.encode("utf-8"), headers=headers, timeout=timeout)
    except requests.RequestException as e:
        raise WSFEError(f"No se pudo conectar al WSFE ({ambiente}): {e}") from e
    if resp.status_code != 200:
        raise WSFEError(f"WSFE respondió {resp.status_code} en {soap_action}: {resp.text[:500]}")
    return resp.text


def _extraer(tag: str, texto: str, default: Optional[str] = None) -> Optional[str]:
    m = re.search(fr"<{tag}[^>]*>(.*?)</{tag}>", texto, re.DOTALL)
    if not m:
        return default
    return html.unescape(m.group(1)).strip()


@dataclass
class EstadoWSFE:
    app_server: str
    db_server: str
    auth_server: str

    @property
    def ok(self) -> bool:
        return "OK" in (self.app_server, self.db_server, self.auth_server)

@dataclass
class CondicionIVAReceptor:
    id: int
    descripcion: str

def fe_dummy(ambiente: str = "produccion") -> EstadoWSFE:
    """Paso 5 del asistente: prueba de conexión. No requiere Token/Sign."""
    body = "<ar:FEDummy xmlns:ar=\"http://ar.gov.afip.dif.FEV1/\"/>"
    texto = _post(ambiente, "FEDummy", body)
    return EstadoWSFE(
        app_server=_extraer("AppServer", texto, "?"),
        db_server=_extraer("DbServer", texto, "?"),
        auth_server=_extraer("AuthServer", texto, "?"),
    )


def fe_comp_ultimo_autorizado(token: str, sign: str, cuit: str, punto_venta: int, tipo_cbte: int,
                               ambiente: str = "produccion") -> int:
    body = f"""<ar:FECompUltimoAutorizado xmlns:ar="http://ar.gov.afip.dif.FEV1/">
      {_auth_xml(token, sign, cuit)}
      <ar:PtoVta>{punto_venta}</ar:PtoVta>
      <ar:CbteTipo>{tipo_cbte}</ar:CbteTipo>
    </ar:FECompUltimoAutorizado>"""
    texto = _post(ambiente, "FECompUltimoAutorizado", body)
    numero = _extraer("CbteNro", texto)
    if numero is None:
        raise WSFEError(f"No se pudo obtener el último comprobante: {texto[:400]}")
    return int(numero)

def fe_param_get_condicion_iva_receptor(
    token: str,
    sign: str,
    cuit: str,
    ambiente: str = "produccion",
) -> list[CondicionIVAReceptor]:

    body = f"""
    <ar:FEParamGetCondicionIvaReceptor xmlns:ar="http://ar.gov.afip.dif.FEV1/">
        {_auth_xml(token, sign, cuit)}
    </ar:FEParamGetCondicionIvaReceptor>
    """

    texto = _post(
        ambiente,
        "FEParamGetCondicionIvaReceptor",
        body,
    )

    condiciones = []

    patron = re.compile(
        r"<CondicionIvaReceptor>"
        r".*?<Id>(.*?)</Id>"
        r".*?<Desc>(.*?)</Desc>",
        re.DOTALL,
    )

    for m in patron.finditer(texto):
        condiciones.append(
            CondicionIVAReceptor(
                id=int(m.group(1)),
                descripcion=html.unescape(m.group(2)).strip(),
            )
        )

    return condiciones


@dataclass
class ItemFactura:
    descripcion: str
    importe_neto: float
    alicuota_iva_id: int = 5  # 21% por defecto
    # Los siguientes campos son solo para reproducir la tabla del PDF
    # (Cantidad / U.Medida / Precio Unit.) — WSFE no los usa, el request
    # a ARCA solo necesita importe_neto y alicuota_iva_id.
    cantidad: float = 1.0
    precio_unitario: Optional[float] = None  # si es None, se infiere de importe_neto/cantidad
    codigo: str = ""
    unidad_medida: str = "unidades"


@dataclass
class ResultadoCAE:
    resultado: str  # "A" aprobado, "R" rechazado, "P" parcial
    cae: Optional[str]
    cae_vencimiento: Optional[str]
    numero_comprobante: int
    imp_neto: float = 0.0
    imp_iva: float = 0.0
    imp_total: float = 0.0
    observaciones: str = ""

    @property
    def aprobado(self) -> bool:
        return self.resultado == "A"


def fe_cae_solicitar(
    token: str,
    sign: str,
    cuit_emisor: str,
    punto_venta: int,
    tipo_comprobante: str,  # "A" | "B" | "C"
    numero_comprobante: int,
    doc_tipo_receptor: int,  # 80 CUIT, 96 DNI, 99 Consumidor Final
    doc_nro_receptor: int,
    condicion_iva_receptor_id: int,
    items: list[ItemFactura],
    fecha: Optional[date] = None,
    ambiente: str = "produccion",
    concepto: int = 1,
    fch_serv_desde: Optional[date] = None,
    fch_serv_hasta: Optional[date] = None,
    fch_vto_pago: Optional[date] = None,
) -> ResultadoCAE:
    """
    Pide el CAE de una factura, un único comprobante.

    concepto: 1 = Productos, 2 = Servicios, 3 = Productos y Servicios.
    Si concepto != 1, ARCA EXIGE fch_serv_desde/fch_serv_hasta/fch_vto_pago;
    si falta alguno se levanta WSFEError acá mismo (antes de la llamada de
    red), para no gastar un request en un pedido que ARCA va a rechazar sí o sí.

    Para Factura C no se discrimina IVA (monotributista); para A/B sí,
    agrupando los ítems por alícuota.
    """
    cbte_tipo = TIPO_COMPROBANTE[tipo_comprobante]
    fecha = fecha or date.today()
    fecha_str = fecha.strftime("%Y%m%d")

    if concepto != 1 and not (fch_serv_desde and fch_serv_hasta and fch_vto_pago):
        raise WSFEError(
            "Concepto de servicios (2/3) requiere fch_serv_desde, "
            "fch_serv_hasta y fch_vto_pago."
        )
    if fch_vto_pago and fch_vto_pago < fecha:
        raise WSFEError(
            f"FchVtoPago ({fch_vto_pago.strftime('%Y%m%d')}) no puede ser anterior "
            f"a CbteFch ({fecha.strftime('%Y%m%d')}). No uses el fin del período "
            "facturado como vencimiento de pago si el período ya pasó."
        )

    imp_neto = sum(i.importe_neto for i in items)

    if tipo_comprobante == "C":
        imp_iva = 0.0
        imp_total = imp_neto
        iva_xml = ""
    else:
        por_alicuota: dict[int, float] = {}
        for it in items:
            por_alicuota.setdefault(it.alicuota_iva_id, 0.0)
            por_alicuota[it.alicuota_iva_id] += it.importe_neto

        partes_iva = []
        imp_iva = 0.0
        for alic_id, base in por_alicuota.items():
            pct = ALICUOTAS_IVA[alic_id]
            importe = round(base * pct / 100.0, 2)
            imp_iva += importe
            partes_iva.append(
                f"""<ar:AlicIva>
                    <ar:Id>{alic_id}</ar:Id>
                    <ar:BaseImp>{base:.2f}</ar:BaseImp>
                    <ar:Importe>{importe:.2f}</ar:Importe>
                  </ar:AlicIva>"""
            )
        imp_total = imp_neto + imp_iva
        iva_xml = f"<ar:Iva>{''.join(partes_iva)}</ar:Iva>"

    # Solo se incluyen si Concepto != 1 (si Concepto=1 y se mandan igual,
    # ARCA rechaza el comprobante por traer datos de servicio en un
    # comprobante de productos).
    servicio_xml = ""
    if concepto != 1:
        servicio_xml = f"""
            <ar:FchServDesde>{fch_serv_desde.strftime('%Y%m%d')}</ar:FchServDesde>
            <ar:FchServHasta>{fch_serv_hasta.strftime('%Y%m%d')}</ar:FchServHasta>
            <ar:FchVtoPago>{fch_vto_pago.strftime('%Y%m%d')}</ar:FchVtoPago>"""

    # IMPORTANTE — dos bugs corregidos acá:
    # 1) El tag se llamaba "CbteFecha", que no existe en el schema WSFEv1.
    #    El campo real es "CbteFch". Como ARCA no reconocía "CbteFecha",
    #    la fecha del comprobante llegaba vacía y por eso el rechazo:
    #    "campo CbteFch no corresponde a una fecha válida con formato yyyymmdd".
    # 2) El orden de los campos sigue ahora la secuencia real del tipo
    #    FECAEDetRequest (Concepto..DocNro..CbteDesde..CbteHasta..CbteFch..
    #    importes..datos de servicio..moneda..CondicionIVAReceptorId..Iva).
    body = f"""<ar:FECAESolicitar xmlns:ar="http://ar.gov.afip.dif.FEV1/">
      {_auth_xml(token, sign, cuit_emisor)}
      <ar:FeCAEReq>
        <ar:FeCabReq>
          <ar:CantReg>1</ar:CantReg>
          <ar:PtoVta>{punto_venta}</ar:PtoVta>
          <ar:CbteTipo>{cbte_tipo}</ar:CbteTipo>
        </ar:FeCabReq>
        <ar:FeDetReq>
          <ar:FECAEDetRequest>
            <ar:Concepto>{concepto}</ar:Concepto>
            <ar:DocTipo>{doc_tipo_receptor}</ar:DocTipo>
            <ar:DocNro>{doc_nro_receptor}</ar:DocNro>
            <ar:CbteDesde>{numero_comprobante}</ar:CbteDesde>
            <ar:CbteHasta>{numero_comprobante}</ar:CbteHasta>
            <ar:CbteFch>{fecha_str}</ar:CbteFch>
            <ar:ImpTotal>{imp_total:.2f}</ar:ImpTotal>
            <ar:ImpTotConc>0.00</ar:ImpTotConc>
            <ar:ImpNeto>{imp_neto:.2f}</ar:ImpNeto>
            <ar:ImpOpEx>0.00</ar:ImpOpEx>
            <ar:ImpIVA>{imp_iva:.2f}</ar:ImpIVA>
            <ar:ImpTrib>0.00</ar:ImpTrib>{servicio_xml}
            <ar:MonId>PES</ar:MonId>
            <ar:MonCotiz>1</ar:MonCotiz>
            <ar:CondicionIVAReceptorId>{condicion_iva_receptor_id}</ar:CondicionIVAReceptorId>
            {iva_xml}
          </ar:FECAEDetRequest>
        </ar:FeDetReq>
      </ar:FeCAEReq>
    </ar:FECAESolicitar>"""

    texto = _post(ambiente, "FECAESolicitar", body)

    resultado = _extraer("Resultado", texto, "R")
    cae = _extraer("CAE", texto)
    vto = _extraer("CAEFchVto", texto)

    observ = []
    for m in re.finditer(r"<Msg>(.*?)</Msg>", texto, re.DOTALL):
        observ.append(html.unescape(m.group(1)).strip())
    for m in re.finditer(r"<Observaciones>.*?</Observaciones>", texto, re.DOTALL):
        pass  # las Obs individuales ya quedan cubiertas por los <Msg> de arriba

    return ResultadoCAE(
        resultado=resultado,
        cae=cae,
        cae_vencimiento=vto,
        numero_comprobante=numero_comprobante,
        imp_neto=imp_neto,
        imp_iva=imp_iva,
        imp_total=imp_total,
        observaciones="; ".join(observ),
    )