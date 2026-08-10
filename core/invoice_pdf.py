"""
core/invoice_pdf.py
----------------------
Arma el PDF imprimible de la factura ya autorizada (con CAE), siguiendo
la disposición del comprobante oficial que ARCA muestra en "Comprobantes
Emitidos": franja ORIGINAL/DUPLICADO, caja de encabezado en tres columnas
(emisor | letra+código | datos del comprobante), caja de período
facturado, caja de datos del receptor, tabla de ítems con
Código/Cantidad/U.Medida/Precio Unitario/Bonificación/Subtotal, caja de
totales, y pie con QR, CAE y las leyendas obligatorias.

El PDF final es UN SOLO ARCHIVO con varias páginas: por defecto ORIGINAL
(para el receptor) seguida de DUPLICADO (para que el emisor la guarde en
sus registros) — ambas páginas son idénticas salvo la franja superior.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

from fpdf import FPDF

from . import qr_afip
from .wsfe_client import ResultadoCAE, TIPO_COMPROBANTE


@dataclass
class DatosEmisor:
    razon_social: str
    cuit: str
    domicilio: str
    punto_venta: int
    condicion_iva: str = ""              # "Responsable Monotributo" | "IVA Responsable Inscripto" | etc.
    ingresos_brutos: str = ""            # típicamente = CUIT si es Convenio Multilateral / IIBB local
    fecha_inicio_actividades: date | None = None


@dataclass
class DatosReceptor:
    doc_tipo: int  # 80 CUIT, 96 DNI, 99 Consumidor Final
    doc_nro: int
    nombre: str = "Consumidor Final"
    condicion_iva: str = ""
    domicilio: str = ""


@dataclass
class ItemDetallePDF:
    """Detalle de un ítem tal como se imprime en la tabla del PDF. No es
    lo mismo que wsfe.ItemFactura (que es lo que se manda a ARCA): ARCA
    solo necesita neto + alícuota agrupados, pero el PDF quiere mostrar
    cantidad/unidad/precio unitario por renglón."""
    descripcion: str
    cantidad: float = 1.0
    unidad: str = "unidades"
    precio_unitario: float = 0.0
    porcentaje_bonif: float = 0.0
    importe_bonif: float = 0.0
    subtotal: float = 0.0
    codigo: str = ""


LETRA_COMPROBANTE = {"A": "A", "B": "B", "C": "C"}

# Código de comprobante AFIP de 3 dígitos, impreso debajo de la letra.
COD_COMPROBANTE = {"A": "001", "B": "006", "C": "011"}

# Copias que se generan por defecto, en orden, dentro del mismo PDF.
COPIAS_DEFAULT = ["ORIGINAL", "DUPLICADO"]


def _fmt_fecha(f: date | None) -> str:
    return f.strftime("%d/%m/%Y") if f else ""


def _fmt_money(v: float) -> str:
    """Mismo formato que usa ARCA en su PDF: coma decimal, sin separador
    de miles (ej. 536932.38 -> "536932,38")."""
    return f"{v:.2f}".replace(".", ",")


def _doc_label_receptor(doc_tipo: int) -> str:
    return {80: "CUIT", 86: "CUIL", 96: "DNI", 99: "—"}.get(doc_tipo, "Doc.")


def _wrap_text(pdf: FPDF, texto: str, ancho_mm: float) -> list[str]:
    """Parte `texto` en líneas que entran en `ancho_mm` con la fuente
    actual del pdf. multi_cell ya hace esto solo, pero acá lo necesitamos
    calcular ANTES de dibujar para saber cuánto mide la fila completa."""
    palabras = texto.split()
    if not palabras:
        return [""]
    lineas = []
    actual = palabras[0]
    for palabra in palabras[1:]:
        candidato = f"{actual} {palabra}"
        if pdf.get_string_width(candidato) <= ancho_mm - 2:
            actual = candidato
        else:
            lineas.append(actual)
            actual = palabra
    lineas.append(actual)
    return lineas

def _campo_bold_label(pdf, x, y, ancho, alto_linea, label, valor):
    """Escribe 'label' en negrita seguido de 'valor' en texto normal,
    con wrap manual: primera línea = label + tanto del valor como
    entre, líneas siguientes = resto del valor en texto normal."""
    pdf.set_font("DejaVu", "B", 8.5)
    ancho_label = pdf.get_string_width(label) if label else 0

    if not label:
        lineas = _wrap_text(pdf, valor, ancho)
        for i, linea in enumerate(lineas):
            pdf.set_font("DejaVu", "", 8.5)
            pdf.set_xy(x, y + i * alto_linea)
            pdf.cell(ancho, alto_linea, linea)
        return len(lineas)

    # Primera línea: label + inicio del valor que entre en lo que
    # sobra de ancho después del label.
    ancho_resto_primera = ancho - ancho_label
    pdf.set_font("DejaVu", "", 8.5)
    palabras = valor.split()
    primera_valor = ""
    resto_palabras = palabras[:]
    for palabra in palabras:
        candidato = f"{primera_valor} {palabra}".strip()
        if pdf.get_string_width(candidato) <= ancho_resto_primera - 2:
            primera_valor = candidato
            resto_palabras = resto_palabras[1:]
        else:
            break

    pdf.set_font("DejaVu", "B", 8.5)
    pdf.set_xy(x, y)
    pdf.cell(ancho_label, alto_linea, label)
    pdf.set_font("DejaVu", "", 8.5)
    pdf.set_xy(x + ancho_label, y)
    pdf.cell(ancho - ancho_label, alto_linea, primera_valor)

    lineas_resto = _wrap_text(pdf, " ".join(resto_palabras), ancho) if resto_palabras else []
    for i, linea in enumerate(lineas_resto):
        pdf.set_xy(x, y + (i + 1) * alto_linea)
        pdf.cell(ancho, alto_linea, linea)

    return 1 + len(lineas_resto)

def generar_pdf_factura(
    destino: Path,
    emisor: DatosEmisor,
    receptor: DatosReceptor,
    tipo_comprobante: str,
    items: list[ItemDetallePDF],
    resultado: ResultadoCAE,
    fecha: date | None = None,
    periodo_desde: date | None = None,
    periodo_hasta: date | None = None,
    condicion_venta: str = "",
    vencimiento_pago: date | None = None,
    copias: list[str] | None = None,
    # "ORIGINAL" | "DUPLICADO" | "TRIPLICADO", en el orden en que se
    # imprimen. Por defecto: Original (para el receptor) + Duplicado
    # (para que el emisor lo guarde). Todas las páginas van en el MISMO
    # archivo PDF, una atrás de la otra.
) -> Path:
    fecha = fecha or date.today()
    copias = copias if copias else list(COPIAS_DEFAULT)

    # Los importes se toman de resultado (lo que ARCA efectivamente
    # autorizó), nunca se recalculan acá. Ver notas de versiones
    # anteriores: dos módulos calculando el mismo número con redondeos
    # distintos es la forma más fácil de que el PDF no coincida con ARCA.
    imp_neto = resultado.imp_neto
    imp_iva = resultado.imp_iva
    imp_total = resultado.imp_total

    url_qr = qr_afip.construir_url_qr(
        cuit_emisor=emisor.cuit,
        punto_venta=emisor.punto_venta,
        tipo_comprobante_afip=TIPO_COMPROBANTE[tipo_comprobante],
        numero_comprobante=resultado.numero_comprobante,
        importe_total=imp_total,
        tipo_doc_receptor=receptor.doc_tipo,
        nro_doc_receptor=receptor.doc_nro,
        cae=resultado.cae or "0",
        fecha=fecha,
    )
    qr_png = qr_afip.generar_qr_png_bytes(url_qr)
    with NamedTemporaryFile(suffix=".png", delete=False) as tmp_qr:
        tmp_qr.write(qr_png)
        qr_tmp_path = tmp_qr.name

    pdf = FPDF(format="A4", unit="mm")

    # Fuente Unicode vendorizada en el proyecto (assets/fonts). Helvetica
    # (core font) no soporta acentos, °, — y otros caracteres del español.
    FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
    pdf.add_font("DejaVu", "", str(FONT_DIR / "DejaVuSans.ttf"))
    pdf.add_font("DejaVu", "B", str(FONT_DIR / "DejaVuSans-Bold.ttf"))
    pdf.add_font("DejaVu", "I", str(FONT_DIR / "DejaVuSans-Oblique.ttf"))
    pdf.add_font("DejaVu", "BI", str(FONT_DIR / "DejaVuSans-BoldOblique.ttf"))

    pdf.set_auto_page_break(auto=True, margin=15)
    MARGEN = 15
    ANCHO_UTIL = 210 - 2 * MARGEN

    def _dibujar_pagina(tipo_copia_pagina: str) -> None:
        """Dibuja una página completa del comprobante (Original,
        Duplicado o Triplicado — el contenido es idéntico, solo cambia
        la franja de arriba). Se llama una vez por cada elemento de
        `copias`, sobre una página ya agregada con pdf.add_page()."""

        # ========================================================== #
        # Franja ORIGINAL / DUPLICADO / TRIPLICADO
        # ========================================================== #
        pdf.set_xy(MARGEN, pdf.get_y())
        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.3)
        pdf.rect(MARGEN, pdf.get_y(), ANCHO_UTIL, 8)
        pdf.set_font("DejaVu", "B", 12)
        pdf.cell(ANCHO_UTIL, 8, tipo_copia_pagina.upper(), align="C", ln=1)
        pdf.ln(0)

        # ========================================================== #
        # Caja de encabezado: emisor | letra+código | datos del comprobante
        # ========================================================== #
        y0 = pdf.get_y()
        col1_w, col2_w, col3_w = 75, 25, ANCHO_UTIL - 75 - 25
        x_col1, x_col2, x_col3 = MARGEN, MARGEN + col1_w, MARGEN + col1_w + col2_w
        alto_caja = 42

        pdf.rect(MARGEN, y0, ANCHO_UTIL, alto_caja)
        pdf.line(x_col2, y0, x_col2, y0 + alto_caja)
        pdf.line(x_col3, y0, x_col3, y0 + alto_caja)

        # --- Columna 1: emisor ---
        pdf.set_xy(x_col1 + 2, y0 + 2)
        pdf.set_font("DejaVu", "B", 11)
        pdf.multi_cell(col1_w - 4, 5, emisor.razon_social)
        pdf.set_x(x_col1 + 2)
        pdf.set_font("DejaVu", "", 8)
        pdf.multi_cell(col1_w - 4, 4.5, f"Domicilio Comercial: {emisor.domicilio}")
        if emisor.condicion_iva:
            pdf.set_x(x_col1 + 2)
            pdf.multi_cell(col1_w - 4, 4.5, f"Condici\u00f3n frente al IVA: {emisor.condicion_iva}")

        # --- Columna 2: letra + código de comprobante ---
        pdf.set_xy(x_col2, y0 + 3)
        pdf.set_font("DejaVu", "B", 22)
        pdf.cell(col2_w, 14, LETRA_COMPROBANTE[tipo_comprobante], align="C")
        pdf.set_xy(x_col2, y0 + 18)
        pdf.set_font("DejaVu", "", 8)
        pdf.cell(col2_w, 5, f"COD. {COD_COMPROBANTE[tipo_comprobante]}", align="C")

        # --- Columna 3: FACTURA + datos del comprobante + datos fiscales ---
        pdf.set_xy(x_col3 + 2, y0 + 2)
        pdf.set_font("DejaVu", "B", 16)
        pdf.cell(col3_w - 4, 7, "FACTURA", ln=1)
        pdf.set_x(x_col3 + 2)
        pdf.set_font("DejaVu", "", 8.5)
        pdf.cell(col3_w - 4, 4.5,
                  f"Punto de Venta: {emisor.punto_venta:05d}   Comp. Nro: {resultado.numero_comprobante:08d}",
                  ln=1)
        pdf.set_x(x_col3 + 2)
        pdf.cell(col3_w - 4, 4.5, f"Fecha de Emisi\u00f3n: {_fmt_fecha(fecha)}", ln=1)
        pdf.set_x(x_col3 + 2)
        pdf.ln(1)
        pdf.set_x(x_col3 + 2)
        pdf.cell(col3_w - 4, 4.5, f"CUIT: {emisor.cuit}", ln=1)
        if emisor.ingresos_brutos:
            pdf.set_x(x_col3 + 2)
            pdf.cell(col3_w - 4, 4.5, f"Ingresos Brutos: {emisor.ingresos_brutos}", ln=1)
        if emisor.fecha_inicio_actividades:
            pdf.set_x(x_col3 + 2)
            pdf.cell(col3_w - 4, 4.5,
                      f"Fecha de Inicio de Actividades: {_fmt_fecha(emisor.fecha_inicio_actividades)}", ln=1)

        pdf.set_y(y0 + alto_caja)

        # ========================================================== #
        # Caja de período facturado (solo si aplica: comprobante de servicios)
        # ========================================================== #
        if periodo_desde and periodo_hasta:
                y0 = pdf.get_y()
                pdf.rect(MARGEN, y0, ANCHO_UTIL, 8)
                pdf.set_xy(MARGEN + 2, y0 + 1.5)
                vto_txt = _fmt_fecha(vencimiento_pago) if vencimiento_pago else _fmt_fecha(fecha)

                partes = [
                    ("Período Facturado Desde: ", True),
                    (f"{_fmt_fecha(periodo_desde)}    ", False),
                    ("Hasta: ", True),
                    (f"{_fmt_fecha(periodo_hasta)}    ", False),
                    ("Fecha de Vto. para el pago: ", True),
                    (vto_txt, False),
                ]
                for texto, negrita in partes:
                    pdf.set_font("DejaVu", "B" if negrita else "", 8.5)
                    pdf.cell(pdf.get_string_width(texto), 5, texto)

                pdf.set_y(y0 + 8)

        # ========================================================== #
        # Caja de receptor
        # ========================================================== #
        y0 = pdf.get_y()
        mitad = ANCHO_UTIL / 2
        ancho_izq = mitad - 2
        ancho_der = mitad - 4
        alto_linea = 4.5

        if receptor.doc_nro:
            label_doc = f"{_doc_label_receptor(receptor.doc_tipo)}: "
            valor_doc = str(receptor.doc_nro)
        else:
            label_doc = ""
            valor_doc = "Consumidor Final"

        label_nombre = "Apellido y Nombre / Razón Social: "
        label_domicilio = "Domicilio: "
        label_iva = "Condición frente al IVA: "
        label_venta = "Condición de venta: "

        lineas_doc = _wrap_text(pdf, f"{label_doc}{valor_doc}", ancho_izq)
        lineas_nombre = _wrap_text(pdf, f"{label_nombre}{receptor.nombre}", ancho_der)
        lineas_iva = _wrap_text(pdf, f"{label_iva}{receptor.condicion_iva or '—'}", ancho_izq)
        lineas_domicilio = _wrap_text(pdf, f"{label_domicilio}{receptor.domicilio or '—'}", ancho_der)
        lineas_venta = _wrap_text(pdf, f"{label_venta}{condicion_venta or '—'}", ancho_izq)

        # Alto de cada fila = el máximo entre lo que ocupa la columna
        # izquierda y la derecha (cualquiera de las dos puede envolver a
        # 2+ líneas si el texto es largo).
        alto_fila1 = max(len(lineas_doc), len(lineas_nombre), 1) * alto_linea
        alto_fila2 = max(len(lineas_iva), len(lineas_domicilio), 1) * alto_linea
        alto_fila3 = max(len(lineas_venta), 1) * alto_linea
        alto_receptor = alto_fila1 + alto_fila2 + alto_fila3 + 3  # + padding

        pdf.rect(MARGEN, y0, ANCHO_UTIL, alto_receptor)

        y_fila1 = y0 + 1.5
        _campo_bold_label(pdf, MARGEN + 2, y_fila1, ancho_izq, alto_linea, label_doc, valor_doc)
        _campo_bold_label(pdf, MARGEN + mitad, y_fila1, ancho_der, alto_linea, label_nombre, receptor.nombre)

        y_fila2 = y_fila1 + alto_fila1
        _campo_bold_label(pdf, MARGEN + 2, y_fila2, ancho_izq, alto_linea, label_iva, receptor.condicion_iva or "—")
        _campo_bold_label(pdf, MARGEN + mitad, y_fila2, ancho_der, alto_linea, label_domicilio, receptor.domicilio or "—")

        y_fila3 = y_fila2 + alto_fila2
        _campo_bold_label(pdf, MARGEN + 2, y_fila3, ancho_izq, alto_linea, label_venta, condicion_venta or "—")

        pdf.set_y(y0 + alto_receptor)

        # ========================================================== #
        # Tabla de ítems
        # ========================================================== #
        anchos = {"codigo": 15, "desc": 62, "cant": 15, "unidad": 18,
                  "precio": 22, "bonif_pct": 14, "bonif_imp": 17, "subtotal": ANCHO_UTIL - 163}
        x = {"codigo": MARGEN}
        x["desc"] = x["codigo"] + anchos["codigo"]
        x["cant"] = x["desc"] + anchos["desc"]
        x["unidad"] = x["cant"] + anchos["cant"]
        x["precio"] = x["unidad"] + anchos["unidad"]
        x["bonif_pct"] = x["precio"] + anchos["precio"]
        x["bonif_imp"] = x["bonif_pct"] + anchos["bonif_pct"]
        x["subtotal"] = x["bonif_imp"] + anchos["bonif_imp"]

        y0 = pdf.get_y()
        pdf.set_font("DejaVu", "B", 8)
        pdf.set_fill_color(230, 230, 230)
        encabezados = [
            ("codigo", "C\u00f3digo"), ("desc", "Producto / Servicio"), ("cant", "Cantidad"),
            ("unidad", "U. Medida"), ("precio", "Precio Unit."), ("bonif_pct", "% Bonif"),
            ("bonif_imp", "Imp. Bonif."), ("subtotal", "Subtotal"),
        ]
        pdf.set_xy(MARGEN, y0)
        for clave, titulo in encabezados:
            pdf.set_xy(x[clave], y0)
            pdf.cell(anchos[clave], 7, titulo, border=1, fill=True, align="C")
        pdf.set_y(y0 + 7)

        pdf.set_font("DejaVu", "", 8)
        for it in items:
            y0 = pdf.get_y()
            lineas_desc = _wrap_text(pdf, it.descripcion, anchos["desc"])
            alto_texto_desc = len(lineas_desc) * 4.2
            alto_fila = max(alto_texto_desc, 8)
            offset_desc = (alto_fila - alto_texto_desc) / 2  # centra el texto si la fila es más alta

            pdf.set_xy(x["codigo"], y0)
            pdf.cell(anchos["codigo"], alto_fila, it.codigo, border=1, align="C")

            pdf.set_xy(x["desc"], y0 + offset_desc)
            pdf.multi_cell(anchos["desc"], 4.2, "\n".join(lineas_desc), border=0)
            pdf.rect(x["desc"], y0, anchos["desc"], alto_fila)  # marco con la altura real de la fila

            pdf.set_xy(x["cant"], y0)
            pdf.cell(anchos["cant"], alto_fila, f"{it.cantidad:.2f}".replace(".", ","), border=1, align="C")
            pdf.set_xy(x["unidad"], y0)
            pdf.cell(anchos["unidad"], alto_fila, it.unidad, border=1, align="C")
            pdf.set_xy(x["precio"], y0)
            pdf.cell(anchos["precio"], alto_fila, _fmt_money(it.precio_unitario), border=1, align="R")
            pdf.set_xy(x["bonif_pct"], y0)
            pdf.cell(anchos["bonif_pct"], alto_fila, _fmt_money(it.porcentaje_bonif), border=1, align="R")
            pdf.set_xy(x["bonif_imp"], y0)
            pdf.cell(anchos["bonif_imp"], alto_fila, _fmt_money(it.importe_bonif), border=1, align="R")
            pdf.set_xy(x["subtotal"], y0)
            pdf.cell(anchos["subtotal"], alto_fila, _fmt_money(it.subtotal), border=1, align="R")
            pdf.set_y(y0 + alto_fila)

        pdf.ln(6)

        # ========================================================== #
        # Caja de totales
        # ========================================================== #
        ancho_totales = 80
        x_tot = MARGEN + ANCHO_UTIL - ancho_totales
        y0 = pdf.get_y()
        alto_linea_tot = 5
        padding_sup = 2
        padding_inf = 3
        # Otros Tributos+Total ("C", sin IVA discriminado), o
        # Subtotal+IVA+Otros Tributos+Total ("A"/"B", con IVA discriminado)
        cant_lineas = 2 if tipo_comprobante == "C" else 4
        alto_totales = padding_sup + cant_lineas * alto_linea_tot + padding_inf

        pdf.rect(x_tot, y0, ancho_totales, alto_totales)
        pdf.set_font("DejaVu", "", 9)
        y_linea = y0 + padding_sup
        if tipo_comprobante != "C":
            pdf.set_xy(x_tot + 2, y_linea)
            pdf.cell(ancho_totales - 30, alto_linea_tot, "Subtotal:")
            pdf.cell(28, alto_linea_tot, f"$ {_fmt_money(imp_neto)}", align="R")
            y_linea += alto_linea_tot
            pdf.set_xy(x_tot + 2, y_linea)
            pdf.cell(ancho_totales - 30, alto_linea_tot, "IVA:")
            pdf.cell(28, alto_linea_tot, f"$ {_fmt_money(imp_iva)}", align="R")
            y_linea += alto_linea_tot
            pdf.set_xy(x_tot + 2, y_linea)
            pdf.cell(ancho_totales - 30, alto_linea_tot, "Importe Otros Tributos:")
            pdf.cell(28, alto_linea_tot, "$ 0,00", align="R")
            y_linea += alto_linea_tot
        else:
            pdf.set_xy(x_tot + 2, y_linea)
            pdf.cell(ancho_totales - 30, alto_linea_tot, "Importe Otros Tributos:")
            pdf.cell(28, alto_linea_tot, "$ 0,00", align="R")
            y_linea += alto_linea_tot
        pdf.set_xy(x_tot + 2, y_linea)
        pdf.set_font("DejaVu", "B", 10)
        pdf.cell(ancho_totales - 30, alto_linea_tot, "Importe Total:")
        pdf.cell(28, alto_linea_tot, f"$ {_fmt_money(imp_total)}", align="R")

        pdf.set_y(y0 + alto_totales + 8)

        # ========================================================== #
        # Pie: QR + logo/leyenda ARCA + CAE + página + leyendas obligatorias
        # ========================================================== #
        pdf.set_line_width(0.2)
        pdf.line(MARGEN, pdf.get_y(), MARGEN + ANCHO_UTIL, pdf.get_y())
        pdf.ln(4)

        y_pie = pdf.get_y()
        pdf.image(qr_tmp_path, x=MARGEN, y=y_pie, w=26)

        pdf.set_xy(MARGEN + 30, y_pie)
        pdf.set_font("DejaVu", "B", 14)
        pdf.cell(40, 6, "ARCA")
        pdf.set_font("DejaVu", "B", 8)
        pdf.cell(ANCHO_UTIL - 30 - 40 - 60, 6, "P\u00e1g. 1/1", align="C")
        pdf.set_font("DejaVu", "B", 9)
        pdf.cell(60, 6, f"CAE N\u00b0: {resultado.cae}", align="R", ln=1)

        pdf.set_xy(MARGEN + 30, y_pie + 5)
        pdf.set_font("DejaVu", "", 7)
        pdf.cell(ANCHO_UTIL - 30 - 60, 5, "AGENCIA DE RECAUDACI\u00d3N Y CONTROL ADUANERO")
        vto = resultado.cae_vencimiento or ""
        if len(vto) == 8:
            vto = f"{vto[6:8]}/{vto[4:6]}/{vto[0:4]}"
        pdf.set_font("DejaVu", "B", 9)
        pdf.cell(60, 5, f"Fecha de Vto. de CAE: {vto}", align="R", ln=1)

        pdf.set_xy(MARGEN + 30, y_pie + 14)
        pdf.set_font("DejaVu", "BI", 9)
        pdf.cell(ANCHO_UTIL - 30, 5, "Comprobante Autorizado", ln=1)
        pdf.set_x(MARGEN + 30)
        pdf.set_font("DejaVu", "I", 6.5)
        pdf.multi_cell(
            ANCHO_UTIL - 30, 4,
            "Esta Agencia no se responsabiliza por los datos ingresados en el detalle de la operaci\u00f3n",
        )

    # ------------------------------------------------------------------
    # Una página por cada copia solicitada (Original, Duplicado, ...),
    # todas en el mismo archivo PDF.
    # ------------------------------------------------------------------
    for tipo_copia_pagina in copias:
        pdf.add_page()
        _dibujar_pagina(tipo_copia_pagina)

    Path(qr_tmp_path).unlink(missing_ok=True)

    destino.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(destino))
    return destino