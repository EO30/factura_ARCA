"""
core/facturacion_service.py
-----------------------------
Lógica de negocio para emitir una factura: arma los ítems, pide el CAE
a ARCA, genera el PDF y actualiza el "último receptor" en la config.
No depende de Flet — se puede testear standalone.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from datetime import date

from core import config as cfg
from core import crypto_utils as cu
from core import wsaa_client as wsaa
from core import wsfe_client as wsfe
from core.invoice_pdf import generar_pdf_factura, DatosEmisor, DatosReceptor, ItemDetallePDF

def formatear_cuit(cuit: str) -> str:
    digitos = "".join(ch for ch in cuit if ch.isdigit())
    if len(digitos) != 11:
        return cuit
    return f"{digitos[0:2]}-{digitos[2:10]}-{digitos[10]}"


ID_ALICUOTA = {"21%": 5, "10.5%": 4, "27%": 6, "5%": 8, "2.5%": 9, "0%": 3}

DOC_TIPO_MAP = {
    "Consumidor Final": (99, 0),
    "CUIT": (80, None),
    "DNI": (96, None),
}

# Concepto AFIP: 1 = Productos, 2 = Servicios, 3 = Productos y Servicios.
# Si hay período facturado cargado, el comprobante corresponde a un
# servicio prestado en ese lapso -> Concepto 2. Si no se cargó período,
# se factura como producto/prestación puntual -> Concepto 1.
CONCEPTO_PRODUCTOS = 1
CONCEPTO_SERVICIOS = 2


@dataclass
class LineaFactura:
    patente: str
    ubicacion: str
    dias: list[str]
    cantidad: float
    precio_unitario: float
    subtotal: float
    # Descripción ya armada por models.LineaFactura.descripcion (incluye
    # vehículo, patente, quincena/mes/año del período y ubicación). Se
    # arma una sola vez, en un solo lugar (models.py), y acá simplemente
    # se usa tal cual para el ítem de ARCA y para el PDF, en vez de
    # reconstruirla con menos datos.
    descripcion: str = ""

    def __post_init__(self):
        if not self.descripcion:
            # Respaldo por si algún llamador viejo no la pasa todavía.
            self.descripcion = f"{self.patente} · {self.ubicacion or 'Río Cuarto'} ({', '.join(self.dias)})"


@dataclass
class DatosReceptorForm:
    doc_tipo_label: str          # "Consumidor Final" | "CUIT" | "DNI"
    doc_nro_texto: str
    nombre: str
    condicion_iva: str = ""
    domicilio: str = ""
    email: str = ""


@dataclass
class ResultadoFacturacion:
    aprobado: bool
    cae: str | None
    numero_comprobante: int
    pdf_path: Path | None
    observaciones: str = ""


class ErrorValidacion(Exception):
    """Datos de entrada inválidos, detectados antes de llamar a ARCA."""


def validar_receptor(receptor: DatosReceptorForm) -> tuple[int, int]:
    """Valida y devuelve (doc_tipo_afip, doc_nro) o levanta ErrorValidacion."""
    doc_tipo, doc_nro_fijo = DOC_TIPO_MAP[receptor.doc_tipo_label]
    if doc_nro_fijo is not None:
        return doc_tipo, 0
    texto = (receptor.doc_nro_texto or "").strip().replace("-", "")
    if not texto.isdigit():
        raise ErrorValidacion("Ingresá el número de documento del cliente.")
    return doc_tipo, int(texto)


def validar_periodo(periodo_desde: date | None, periodo_hasta: date | None) -> None:
    """Uno de los dos vacío y el otro cargado = error: ARCA exige el par
    completo cuando se declara período de servicios."""
    if bool(periodo_desde) != bool(periodo_hasta):
        raise ErrorValidacion(
            "Si cargás período facturado, completá tanto 'desde' como 'hasta'."
        )
    if periodo_desde and periodo_hasta and periodo_desde > periodo_hasta:
        raise ErrorValidacion("'Período desde' no puede ser posterior a 'Período hasta'.")


def validar_vencimiento_pago(vencimiento_pago: date, fecha_emision: date) -> None:
    """ARCA rechaza el comprobante si FchVtoPago es anterior a CbteFch.
    Esto pasa típicamente cuando se factura un período ya cerrado (p.ej.
    'julio' facturado en agosto) y el vencimiento se calculaba igual al
    fin del período -> queda en el pasado respecto de hoy."""
    if vencimiento_pago < fecha_emision:
        raise ErrorValidacion(
            "El vencimiento de pago no puede ser anterior a la fecha de emisión "
            f"({fecha_emision.strftime('%d/%m/%Y')}). No uses el fin del período "
            "facturado como vencimiento si el período ya pasó: elegí una fecha "
            "de vencimiento a partir de hoy."
        )


def _condicion_iva_receptor_id(
    token: str, sign: str, cuit: str, ambiente: str,
    tipo_letra: str, doc_tipo_label: str,
) -> int:
    condiciones = wsfe.fe_param_get_condicion_iva_receptor(token, sign, cuit, ambiente=ambiente)
    por_desc = {x.descripcion.strip().lower(): x.id for x in condiciones}

    if doc_tipo_label == "Consumidor Final":
        return por_desc["consumidor final"]
    if tipo_letra == "A":
        return por_desc["iva responsable inscripto"]
    if tipo_letra == "C":
        # BUGFIX: la clave original tenía un typo ("eesponsable monotributo")
        # y nunca matcheaba, así que Factura C con receptor CUIT/DNI caía
        # siempre en Consumidor Final. Corregido acá.
        return por_desc.get("responsable monotributo", por_desc["consumidor final"])
    return por_desc["consumidor final"]


def facturar(
    c: cfg.AppConfig,
    tipo_letra: str,
    receptor: DatosReceptorForm,
    lineas: list[LineaFactura],
    alicuota_iva_label: str = "21%",
    periodo_desde: date | None = None,
    periodo_hasta: date | None = None,
    condicion_venta: str = "",
    vencimiento_pago: date | None = None,
) -> ResultadoFacturacion:
    """Pide el CAE, genera el PDF y — si se aprueba — guarda el receptor
    como 'último receptor' en la config automáticamente. No envía mail
    (eso lo hace la pantalla, fuera de esta función, para separar errores
    de red/SMTP de errores de facturación).

    vencimiento_pago es INDEPENDIENTE de periodo_hasta: uno es hasta
    cuándo se prestó el servicio, el otro hasta cuándo hay plazo de pago.
    Si no se especifica, se usa la fecha de emisión (hoy) como default
    seguro (ARCA exige vencimiento_pago >= fecha de emisión)."""
    doc_tipo, doc_nro = validar_receptor(receptor)
    validar_periodo(periodo_desde, periodo_hasta)

    concepto = CONCEPTO_SERVICIOS if periodo_desde and periodo_hasta else CONCEPTO_PRODUCTOS
    fecha_emision = date.today()
    vencimiento_pago = vencimiento_pago or fecha_emision
    if concepto != CONCEPTO_PRODUCTOS:
        validar_vencimiento_pago(vencimiento_pago, fecha_emision)

    items = [
        wsfe.ItemFactura(
            descripcion=l.descripcion,
            importe_neto=l.subtotal,
            alicuota_iva_id=ID_ALICUOTA.get(alicuota_iva_label, 5),
        )
        for l in lineas
    ]

    clave = cu.cargar_clave_privada(cfg.key_path(c.ambiente))
    certificado = cu.cargar_certificado(cfg.cert_path(c.ambiente))
    ta = wsaa.obtener_ta_vigente(clave, certificado, cfg.ta_path(c.ambiente, "wsfe"), ambiente=c.ambiente)

    condicion_iva_id = _condicion_iva_receptor_id(
        ta.token, ta.sign, c.cuit, c.ambiente, tipo_letra, receptor.doc_tipo_label,
    )

    cbte_tipo_afip = wsfe.TIPO_COMPROBANTE[tipo_letra]
    ultimo = wsfe.fe_comp_ultimo_autorizado(
        ta.token, ta.sign, c.cuit, c.punto_venta, cbte_tipo_afip, ambiente=c.ambiente,
    )
    numero_nuevo = ultimo + 1

    resultado = wsfe.fe_cae_solicitar(
        ta.token, ta.sign, c.cuit, c.punto_venta, tipo_letra, numero_nuevo,
        doc_tipo, doc_nro, condicion_iva_id, items,
        fecha=fecha_emision, ambiente=c.ambiente,
        concepto=concepto,
        fch_serv_desde=periodo_desde,
        fch_serv_hasta=periodo_hasta,
        fch_vto_pago=vencimiento_pago,
    )

    if not resultado.aprobado:
        return ResultadoFacturacion(
            aprobado=False, cae=None, numero_comprobante=numero_nuevo,
            pdf_path=None, observaciones=resultado.observaciones or "sin detalle",
        )

    
    emisor = DatosEmisor(
        razon_social=c.razon_social, cuit=formatear_cuit(c.cuit),
        domicilio=c.domicilio_comercial, punto_venta=c.punto_venta,
    )
    receptor_pdf = DatosReceptor(
        doc_tipo=doc_tipo, doc_nro=doc_nro,
        nombre=receptor.nombre.strip() or "Consumidor Final",
        condicion_iva=receptor.condicion_iva.strip(),
        domicilio=receptor.domicilio.strip(),
    )

    # Ítems para el PDF: se arman desde `lineas`, no desde `items` de WSFE,
    # porque ItemFactura no lleva cantidad/unidad/precio unitario por renglón.
    items_pdf = [
        ItemDetallePDF(
            descripcion=l.descripcion,
            cantidad=l.cantidad,
            unidad="unidades",
            precio_unitario=l.precio_unitario,
            subtotal=l.subtotal,
        )
        for l in lineas
    ]

    nombre_pdf = f"{c.punto_venta:05d}-{numero_nuevo:08d}.pdf"
    destino = cfg.get_facturas_dir() / nombre_pdf
    generar_pdf_factura(
        destino, emisor, receptor_pdf, tipo_letra, items_pdf, resultado,
        fecha=fecha_emision,
        periodo_desde=periodo_desde,
        periodo_hasta=periodo_hasta,
        condicion_venta=condicion_venta,
    )

    # Guardado automático del último receptor (siempre, sin checkbox)
    c.ultimo_receptor_doc_tipo = receptor.doc_tipo_label
    c.ultimo_receptor_doc_nro = receptor.doc_nro_texto
    c.ultimo_receptor_razon_social = receptor.nombre
    c.ultimo_receptor_domicilio = receptor.domicilio
    c.ultimo_receptor_condicion_iva = receptor.condicion_iva
    c.ultimo_receptor_email = receptor.email
    cfg.save_config(c)

    return ResultadoFacturacion(
        aprobado=True, cae=resultado.cae, numero_comprobante=numero_nuevo, pdf_path=destino,
    )