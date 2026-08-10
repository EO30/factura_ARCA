"""
Factura MELI (Flet)
====================
Migración de la versión Tkinter a Flet. La lógica de negocio (core/*) no
se toca: sólo cambia la interfaz.

Conceptos clave respecto de la versión Tkinter:
- Las pantallas son funciones que DEVUELVEN un control (ft.Column), no que
  pintan sobre un `parent`.
- La navegación usa rutas (`page.push_route("/paso1")`) en vez de destruir widgets.
- Para actualizar algo en pantalla: cambiás una propiedad del control
  (`texto.value = "..."`) y llamás `page.update()`. No existe `.config()`.
- Los hilos ya no necesitan cola de mensajes: `page.update()` se puede
  llamar de forma segura desde `page.run_thread`.

Multi-emisor:
- Antes de mostrar cualquier pantalla del wizard/config, el usuario elige
  (o crea) un emisor en /seleccionar-emisor. cfg.seleccionar_emisor() fija
  qué carpeta usa el resto de las funciones de core/config.py.
"""
from __future__ import annotations

import os
import sys
import subprocess
import tempfile
import webbrowser
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

import flet as ft

from core import config as cfg
from core import crypto_utils as cu
from core import wsaa_client as wsaa
from core import wsfe_client as wsfe
from core import facturacion_service as facturacion
from core.invoice_pdf import generar_pdf_factura, DatosEmisor, DatosReceptor

# --- Módulos del pipeline de la app de escritorio, reutilizados tal cual ---

from grouping import agrupar_viajes
from input_parser import leer_viajes
from mailer import enviar_factura_por_mail
from models import Factura as FacturaDB
from config import MailConfig

ARCA_PORTAL_URL = "https://www.arca.gob.ar/"
UPLOADS_DIR = Path(tempfile.gettempdir()) / "factura_meli_uploads"
UPLOADS_DIR.mkdir(exist_ok=True)

# ---------------------------------------------------------------------------
# Estética (idéntica en espíritu a la versión Tkinter)
# ---------------------------------------------------------------------------
COLOR_FONDO = "#F7F8FA"
COLOR_TARJETA = "#FFFFFF"
COLOR_TEXTO = "#1B1F27"
COLOR_TEXTO_SUAVE = "#6B7280"
COLOR_ACENTO = "#0F766E"
COLOR_ACENTO_HOVER = "#0B5C56"
COLOR_OK = "#15803D"
COLOR_WARN = "#B45309"
COLOR_ERROR = "#B91C1C"
COLOR_BORDE = "#E5E7EB"


# ---------------------------------------------------------------------------
# Utilidades — esto NO cambia respecto de Tkinter: es Python puro
# ---------------------------------------------------------------------------
def validar_cuit(cuit: str) -> bool:
    digitos = "".join(ch for ch in cuit if ch.isdigit())
    if len(digitos) != 11:
        return False
    mult = [5, 4, 3, 2, 7, 6, 5, 4, 3, 2]
    total = sum(int(d) * m for d, m in zip(digitos[:10], mult))
    resto = 11 - (total % 11)
    verificador = 0 if resto == 11 else (9 if resto == 10 else resto)
    return verificador == int(digitos[10])


def formatear_cuit(cuit: str) -> str:
    digitos = "".join(ch for ch in cuit if ch.isdigit())
    if len(digitos) != 11:
        return cuit
    return f"{digitos[0:2]}-{digitos[2:10]}-{digitos[10]}"


def fmt_money(v: float) -> str:
    return f"$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def slug_desde_nombre(nombre: str) -> str:
    """Convierte una razón social/alias en un nombre de carpeta seguro."""
    limpio = "".join(ch.lower() if ch.isalnum() else "-" for ch in nombre.strip())
    while "--" in limpio:
        limpio = limpio.replace("--", "-")
    return limpio.strip("-") or "emisor"


def abrir_carpeta(ruta: Path) -> None:
    ruta = str(ruta)
    try:
        if sys.platform.startswith("win"):
            os.startfile(ruta)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", ruta])
        else:
            subprocess.Popen(["xdg-open", ruta])
    except Exception:
        pass


def abrir_archivo(ruta: Path) -> None:
    abrir_carpeta(ruta)


def ejecutar_en_hilo(page: ft.Page, trabajo: Callable[[], object],
                      al_terminar: Callable[[object, Exception | None], None]) -> None:
    """
    Equivalente a tu `ejecutar_en_hilo` de Tkinter, pero más simple:
    Flet permite llamar page.update() de forma segura desde el hilo de
    fondo, así que no hace falta cola + polling. `al_terminar` corre
    DENTRO del hilo — ahí es donde tocás los controles y llamás
    page.update(), igual que antes.
    """
    def _run():
        try:
            resultado = trabajo()
            al_terminar(resultado, None)
        except Exception as e:  # noqa: BLE001
            al_terminar(None, e)

    page.run_thread(_run)


# ---------------------------------------------------------------------------
# Componentes reutilizables (equivalentes a boton_primario, tarjeta, etc.)
# ---------------------------------------------------------------------------
def boton_primario(texto, on_click, ancho=None) -> ft.ElevatedButton:
    return ft.ElevatedButton(
        texto, on_click=on_click, width=ancho,
        bgcolor=COLOR_ACENTO, color="white",
        style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=6),
            overlay_color=COLOR_ACENTO_HOVER,
        ),
    )


def boton_secundario(texto, on_click, ancho=None) -> ft.OutlinedButton:
    return ft.OutlinedButton(
        texto, on_click=on_click, width=ancho,
        style=ft.ButtonStyle(
            color=COLOR_ACENTO,
            shape=ft.RoundedRectangleBorder(radius=6),
            side=ft.BorderSide(1, COLOR_ACENTO),
        ),
    )


def tarjeta(contenido: ft.Control) -> ft.Container:
    return ft.Container(
        content=contenido,
        bgcolor=COLOR_TARJETA,
        border_radius=12,
        padding=24,
        border=ft.Border.all(width=1, color=COLOR_BORDE),
    )


def fila_check(texto: str) -> tuple[ft.Row, ft.Text]:
    """Devuelve (fila_para_mostrar, referencia_a_la_marca_para_actualizar)."""
    marca = ft.Text("○", size=14, color=COLOR_TEXTO_SUAVE, width=24)
    fila = ft.Row([marca, ft.Text(texto, color=COLOR_TEXTO, expand=True)])
    return fila, marca


def marcar_ok(marca: ft.Text) -> None:
    marca.value = "✓"
    marca.color = COLOR_OK


def marcar_error(marca: ft.Text) -> None:
    marca.value = "✗"
    marca.color = COLOR_ERROR


def titulo_pantalla(paso_texto: str, titulo: str) -> ft.Column:
    return ft.Column(
        [
            ft.Text(paso_texto, color=COLOR_TEXTO_SUAVE),
            ft.Text(titulo, size=20, weight=ft.FontWeight.BOLD, color=COLOR_TEXTO),
        ],
        spacing=2,
    )


# ---------------------------------------------------------------------------
# App — reemplaza a la clase App(tk.Tk). Guarda page + estado del wizard.
# ---------------------------------------------------------------------------
class App:
    def __init__(self, page: ft.Page):
        self.page = page
        page.title = "Factura MELI"
        page.bgcolor = COLOR_FONDO
        page.window.width = 1240
        page.window.height = 700
        page.window.min_width = 560
        page.window.min_height = 560
        page.padding = 0
        page.fonts_default_family = "Segoe UI"

        # Estado compartido entre pantallas del asistente — idéntico al
        # diccionario `self.wiz` de la versión Tkinter, no cambia en nada.
        self.wiz = self._wiz_vacio()

        # FilePicker se registra una sola vez, a nivel de app (Flet lo
        # requiere agregado al overlay de la página).
        self.file_picker = ft.FilePicker()
        page.services.append(self.file_picker)

        page.on_route_change = self.route_change

        # OJO: push_route es una corrutina en esta versión de Flet. Para la
        # carga inicial no necesitamos historial de navegación, así que
        # fijamos page.route directamente y construimos la vista llamando
        # route_change() nosotros mismos (page.push_route no dispara el
        # evento si la ruta "no cambia", y llamarla sin await tampoco hace
        # nada: queda como corrutina sin ejecutar).
        page.route = self.ruta_inicial()
        self.route_change(None)

    @staticmethod
    def _wiz_vacio() -> dict:
        return {
            "cuit": "",
            "razon_social": "",
            "domicilio_comercial": "",
            "punto_venta": 1,
            "ambiente": "produccion",
            "clave": None,
            "certificado": None,
        }

    def ruta_inicial(self) -> str:
        # Siempre arranca eligiendo emisor: recién ahí se sabe si ese
        # emisor tiene config.json completo (-> /config) o es nuevo (-> /paso1).
        return "/seleccionar-emisor"

    def ir_a(self, ruta: str) -> None:
        # push_route es async: la programamos con run_task para que se
        # ejecute en el loop de eventos de Flet. Un simple
        # self.page.push_route(ruta) NO alcanza — crea la corrutina pero
        # nunca la corre.
        self.page.run_task(self.page.push_route, ruta)

    def cambiar_emisor(self) -> None:
        """Vuelve al selector de emisor, limpiando cualquier estado en
        memoria del emisor anterior (wizard, certificado cargado, etc.)
        para no arrastrar datos mezclados entre emisores."""
        cfg.deseleccionar_emisor()
        self.wiz = self._wiz_vacio()
        self.ir_a("/seleccionar-emisor")

    def route_change(self, e) -> None:
        contenido = self.construir_pantalla(self.page.route)
        vista = ft.View(
            route=self.page.route,
            controls=[ft.Container(content=contenido, padding=30, expand=True)],
            scroll=ft.ScrollMode.AUTO,
            bgcolor=COLOR_FONDO,
        )
        self.page.views.clear()
        self.page.views.append(vista)
        self.page.update()

    def construir_pantalla(self, route: str) -> ft.Control:
        pantallas = {
            "/seleccionar-emisor": pantalla_seleccionar_emisor,
            "/": pantalla_bienvenida,
            "/paso1": pantalla_paso1,
            "/paso2": pantalla_paso2,
            "/paso3": pantalla_paso3,
            "/paso4": pantalla_paso4,
            "/paso5": pantalla_paso5,
            "/paso5-standalone": pantalla_paso5_standalone,
            "/config": pantalla_config,
            "/factura": pantalla_factura,
        }
        builder = pantallas.get(route)
        if builder is None:
            return ft.Text("Página no encontrada")
        return builder(self)


# ---------------------------------------------------------------------------
# Selector de emisor (primera pantalla, siempre)
# ---------------------------------------------------------------------------
def pantalla_seleccionar_emisor(app: App) -> ft.Control:
    page = app.page
    emisores = cfg.listar_emisores()
    lbl_error = ft.Text("", color=COLOR_ERROR)

    def _ir_segun_estado():
        c = cfg.load_config()
        app.ir_a("/config" if c.configurado else "/paso1")

    def elegir(nombre: str):
        cfg.seleccionar_emisor(nombre)
        _ir_segun_estado()

    e_nuevo = ft.TextField(label="Nombre del nuevo emisor (razón social o alias)", width=340)

    def crear(e):
        nombre = (e_nuevo.value or "").strip()
        if not nombre:
            lbl_error.value = "Ingresá un nombre para el nuevo emisor."
            page.update()
            return

        slug = slug_desde_nombre(nombre)
        try:
            cfg.crear_emisor(slug)
        except FileExistsError:
            lbl_error.value = "Ya existe un emisor con ese nombre. Elegí otro o seleccionalo de la lista."
            page.update()
            return

        elegir(slug)

    items = [
        ft.ListTile(
            title=ft.Text(nombre),
            leading=ft.Icon(ft.Icons.BUSINESS),
            on_click=lambda e, n=nombre: elegir(n),
        )
        for nombre in emisores
    ]

    lista_o_vacio = (
        items
        if items
        else [ft.Text("Todavía no configuraste ningún emisor.", italic=True, color=COLOR_TEXTO_SUAVE)]
    )

    return ft.Column(
        [
            ft.Text("🧾", size=40),
            ft.Text("¿Con qué emisor querés facturar?", size=20, weight=ft.FontWeight.BOLD, color=COLOR_TEXTO),
            ft.Container(height=10),
            tarjeta(
                ft.Column(
                    lista_o_vacio
                    + [
                        ft.Divider(),
                        ft.Text("Agregar nuevo emisor", weight=ft.FontWeight.BOLD, color=COLOR_TEXTO),
                        ft.Row([e_nuevo, boton_primario("Crear y continuar", crear)]),
                        lbl_error,
                    ],
                    spacing=10,
                )
            ),
        ],
        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        spacing=8,
        expand=True,
    )


# ---------------------------------------------------------------------------
# Bienvenida
# ---------------------------------------------------------------------------
def pantalla_bienvenida(app: App) -> ft.Control:
    return ft.Column(
        [
            ft.Text("🧾", size=40),
            ft.Text("Bienvenido a Factura MELI", size=20, weight=ft.FontWeight.BOLD, color=COLOR_TEXTO),
            ft.Text(
                "Esta aplicación emite comprobantes electrónicos con tu CUIT,\n"
                "conectando directamente con los Web Services de ARCA.",
                color=COLOR_TEXTO_SUAVE, text_align=ft.TextAlign.CENTER,
            ),
            ft.Container(height=10),
            boton_primario("Comenzar configuración", lambda e: app.ir_a("/paso1")),
        ],
        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        alignment=ft.MainAxisAlignment.CENTER,
        spacing=8,
        expand=True,
    )


# ---------------------------------------------------------------------------
# Paso 1: datos
# ---------------------------------------------------------------------------
def pantalla_paso1(app: App) -> ft.Control:
    e_cuit = ft.TextField(
        label="CUIT (formato 20-XXXXXXXX-X)",
        value=formatear_cuit(app.wiz["cuit"]) if app.wiz["cuit"] else "",
    )
    e_razon = ft.TextField(label="Razón social / nombre", value=app.wiz["razon_social"])
    e_domicilio = ft.TextField(label="Domicilio comercial", value=app.wiz["domicilio_comercial"])
    e_pv = ft.TextField(
        label="Punto de venta",
        value=f"{app.wiz['punto_venta']:05d}" if app.wiz["punto_venta"] else "00001",
    )
    var_homolog = ft.Checkbox(
        label="Usar entorno de pruebas de ARCA (homologación) — para desarrolladores",
        value=(app.wiz["ambiente"] == "homologacion"),
    )
    lbl_error = ft.Text("", color=COLOR_ERROR)

    def siguiente(e):
        cuit = e_cuit.value.strip()
        razon = e_razon.value.strip()
        domicilio = e_domicilio.value.strip()
        pv_texto = e_pv.value.strip()

        if not validar_cuit(cuit):
            lbl_error.value = "El CUIT no es válido. Revisá los números."
            app.page.update()
            return
        if not razon:
            lbl_error.value = "Ingresá una razón social o nombre."
            app.page.update()
            return
        if not domicilio:
            lbl_error.value = "Ingresá el domicilio comercial (es obligatorio en la factura)."
            app.page.update()
            return
        if not pv_texto.isdigit() or not (1 <= int(pv_texto) <= 99999):
            lbl_error.value = "El punto de venta tiene que ser un número entre 1 y 99999."
            app.page.update()
            return

        app.wiz["cuit"] = "".join(ch for ch in cuit if ch.isdigit())
        app.wiz["razon_social"] = razon
        app.wiz["domicilio_comercial"] = domicilio
        app.wiz["punto_venta"] = int(pv_texto)
        app.wiz["ambiente"] = "homologacion" if var_homolog.value else "produccion"
        app.ir_a("/paso2")

    return ft.Column(
        [
            titulo_pantalla("Paso 1 de 5", "Tus datos"),
            ft.Container(height=10),
            tarjeta(ft.Column([e_cuit, e_razon, e_domicilio, e_pv, var_homolog], spacing=14)),
            lbl_error,
            ft.Row([boton_primario("Siguiente", siguiente)], alignment=ft.MainAxisAlignment.END),
        ],
        spacing=10,
    )


# ---------------------------------------------------------------------------
# Paso 2: generar clave + CSR
# ---------------------------------------------------------------------------
def pantalla_paso2(app: App) -> ft.Control:
    page = app.page

    fila1, m1 = fila_check("Generar la clave privada")
    fila2, m2 = fila_check("Generar el pedido de certificado (CSR)")
    fila3, m3 = fila_check("Guardar todo en tu carpeta de datos")
    barra = ft.ProgressBar(value=0)
    lbl_estado = ft.Text("", color=COLOR_ERROR, selectable=True)
    btn_siguiente = boton_primario("Siguiente", lambda e: app.ir_a("/paso3"))
    btn_siguiente.disabled = True

    def trabajo():
        clave = cu.generar_clave_privada()
        cu.guardar_clave_privada(clave, cfg.key_path(app.wiz["ambiente"]))
        csr_pem = cu.generar_csr(
            clave, cuit=app.wiz["cuit"], razon_social=app.wiz["razon_social"],
            nombre_comun="Factura MELI",
        )
        cu.guardar_csr(csr_pem, cfg.csr_path(app.wiz["ambiente"]))
        return clave

    def al_terminar(clave, error):
        if error is not None:
            lbl_estado.value = f"No se pudo generar la clave/CSR: {error}"
            lbl_estado.color = COLOR_ERROR
            page.update()
            return

        app.wiz["clave"] = clave
        marcar_ok(m1)
        barra.value = 0.33
        page.update()

        marcar_ok(m2)
        barra.value = 0.66
        page.update()

        marcar_ok(m3)
        barra.value = 1.0
        lbl_estado.value = f"Listo. El pedido de certificado se guardó en:\n{cfg.csr_path(app.wiz['ambiente'])}"
        lbl_estado.color = COLOR_OK
        btn_siguiente.disabled = False
        page.update()

    ejecutar_en_hilo(page, trabajo, al_terminar)

    return ft.Column(
        [
            titulo_pantalla("Paso 2 de 5", "Preparando tus credenciales"),
            ft.Container(height=10),
            tarjeta(
                ft.Column(
                    [
                        ft.Text("La aplicación hace esto automáticamente:", color=COLOR_TEXTO_SUAVE),
                        fila1, fila2, fila3,
                        barra,
                    ],
                    spacing=10,
                )
            ),
            lbl_estado,
            ft.Row([btn_siguiente], alignment=ft.MainAxisAlignment.END),
        ],
        spacing=10,
    )


# ---------------------------------------------------------------------------
# Paso 3: ir a ARCA
# ---------------------------------------------------------------------------
def pantalla_paso3(app: App) -> ft.Control:
    texto_instrucciones = (
        "Esta parte la tenés que hacer vos, porque ARCA exige que entres "
        "con tu Clave Fiscal — ninguna aplicación puede hacerlo en tu lugar.\n\n"
        "1. Iniciá sesión en ARCA con tu Clave Fiscal.\n"
        "2. Buscá \u201cAdministración de Certificados Digitales\u201d\n"
        "   (si es la primera vez, antes hay que habilitarlo desde\n"
        "   \u201cAdministrador de Relaciones de Clave Fiscal\u201d).\n"
        "3. Agregá un alias nuevo y subí el archivo del pedido de\n"
        "   certificado (CSR) que se generó en el paso anterior.\n"
        "4. Descargá el certificado (.crt) que te entrega ARCA."
    )

    return ft.Column(
        [
            titulo_pantalla("Paso 3 de 5", "Autorizar el certificado en ARCA"),
            ft.Container(height=10),
            tarjeta(
                ft.Column(
                    [
                        ft.Text(texto_instrucciones, color=COLOR_TEXTO),
                        ft.Row(
                            [
                                boton_secundario("Abrir carpeta con el CSR", lambda e: abrir_carpeta(cfg.get_cert_dir())),
                                boton_primario("Abrir ARCA", lambda e: webbrowser.open(ARCA_PORTAL_URL)),
                            ]
                        ),
                    ],
                    spacing=16,
                )
            ),
            ft.Row(
                [boton_primario("Ya descargué el certificado, continuar", lambda e: app.ir_a("/paso4"))],
                alignment=ft.MainAxisAlignment.END,
            ),
        ],
        spacing=10,
    )


# ---------------------------------------------------------------------------
# Paso 4: cargar el certificado descargado
# ---------------------------------------------------------------------------
def pantalla_paso4(app: App) -> ft.Control:
    page = app.page
    lbl_archivo = ft.Text("Ningún archivo seleccionado todavía.", color=COLOR_TEXTO_SUAVE)
    btn_continuar = boton_primario("Continuar", lambda e: app.ir_a("/paso5"))
    btn_continuar.disabled = True

    async def elegir_archivo(e):
        archivos = await app.file_picker.pick_files(
            allow_multiple=False,
            allowed_extensions=["crt", "pem", "cer"],
        )
        if not archivos:
            return
        ruta = Path(archivos[0].path)
        try:
            certificado = cu.cargar_certificado(ruta)
            # Sanity check: la clave pública del cert tiene que coincidir
            # con la clave privada generada en el Paso 2.
            pub_cert = certificado.public_key().public_numbers()
            pub_clave = app.wiz["clave"].public_key().public_numbers()
            if pub_cert.n != pub_clave.n:
                lbl_archivo.value = (
                    "⚠ Este certificado no corresponde a la clave privada generada en esta "
                    "PC. ¿Elegiste el archivo del CSR pedido más reciente?"
                )
                lbl_archivo.color = COLOR_ERROR
                btn_continuar.disabled = True
                page.update()
                return
        except Exception as ex:  # noqa: BLE001
            lbl_archivo.value = f"No se pudo leer el certificado: {ex}"
            lbl_archivo.color = COLOR_ERROR
            page.update()
            return

        cfg.cert_path(app.wiz["ambiente"]).write_bytes(ruta.read_bytes())
        app.wiz["certificado"] = certificado
        dias = cu.dias_para_vencimiento(certificado)
        lbl_archivo.value = f"✓ Certificado cargado. Válido por {dias} días."
        lbl_archivo.color = COLOR_OK
        btn_continuar.disabled = False
        page.update()

    return ft.Column(
        [
            titulo_pantalla("Paso 4 de 5", "Cargar el certificado"),
            ft.Container(height=10),
            tarjeta(
                ft.Column(
                    [
                        ft.Text("Seleccioná el archivo .crt que descargaste de ARCA.", color=COLOR_TEXTO),
                        lbl_archivo,
                        boton_secundario(
                            "Elegir archivo…",
                            lambda e: page.run_task(elegir_archivo, e),
                        ),
                    ],
                    spacing=12,
                )
            ),
            ft.Row([btn_continuar], alignment=ft.MainAxisAlignment.END),
        ],
        spacing=10,
    )


# ---------------------------------------------------------------------------
# Paso 5: probar conexión
# ---------------------------------------------------------------------------
def pantalla_paso5(app: App) -> ft.Control:
    page = app.page

    fila1, m1 = fila_check("Token obtenido (WSAA)")
    fila2, m2 = fila_check("WSFE conectado")
    fila3, m3 = fila_check("Configuración finalizada")
    lbl_estado = ft.Text("", color=COLOR_ERROR, selectable=True)

    btn_reintentar = boton_secundario("Reintentar", lambda e: app.ir_a("/paso5"))
    btn_finalizar = boton_primario("Ir a Factura MELI", lambda e: _finalizar(app))
    btn_reintentar.visible = False
    btn_finalizar.visible = False

    def _finalizar(app: App):
        c = cfg.load_config()
        c.cuit = app.wiz["cuit"]
        c.razon_social = app.wiz["razon_social"]
        c.domicilio_comercial = app.wiz["domicilio_comercial"]
        c.punto_venta = app.wiz["punto_venta"]
        c.ambiente = app.wiz["ambiente"]
        c.configurado = True
        c.fecha_configuracion = date.today().isoformat()
        cfg.save_config(c)
        app.ir_a("/config")

    def trabajo():
        ta = wsaa.obtener_ta_vigente(
            app.wiz["clave"], app.wiz["certificado"], cfg.ta_path(app.wiz["ambiente"], "wsfe"),
            ambiente=app.wiz["ambiente"], servicio="wsfe",
        )
        estado = wsfe.fe_dummy(ambiente=app.wiz["ambiente"])
        return ta, estado

    def al_terminar(resultado, error):
        if error is not None:
            marcar_error(m1)
            lbl_estado.value = (
                "No se pudo conectar con ARCA todavía. Esto es normal si autorizaste "
                f"el certificado hace muy poco (puede tardar unos minutos). Detalle: {error}"
            )
            btn_reintentar.visible = True
            page.update()
            return

        ta, estado = resultado
        marcar_ok(m1)
        if estado.ok:
            marcar_ok(m2)
        else:
            marcar_error(m2)
        marcar_ok(m3)
        btn_finalizar.visible = True
        page.update()

    ejecutar_en_hilo(page, trabajo, al_terminar)

    return ft.Column(
        [
            titulo_pantalla("Paso 5 de 5", "Probando la conexión"),
            ft.Container(height=10),
            tarjeta(ft.Column([fila1, fila2, fila3], spacing=10)),
            lbl_estado,
            ft.Row([btn_reintentar, btn_finalizar], alignment=ft.MainAxisAlignment.END),
        ],
        spacing=10,
    )


def pantalla_paso5_standalone(app: App) -> ft.Control:
    """Reutiliza la pantalla de prueba de conexión, cargando clave/cert desde disco."""
    c = cfg.load_config()
    app.wiz["cuit"] = c.cuit
    app.wiz["razon_social"] = c.razon_social
    app.wiz["domicilio_comercial"] = c.domicilio_comercial
    app.wiz["punto_venta"] = c.punto_venta
    app.wiz["ambiente"] = c.ambiente
    app.wiz["clave"] = cu.cargar_clave_privada(cfg.key_path(c.ambiente))
    app.wiz["certificado"] = cu.cargar_certificado(cfg.cert_path(c.ambiente))
    return pantalla_paso5(app)


# ---------------------------------------------------------------------------
# Pantalla de estado / configuración (persistente)
# ---------------------------------------------------------------------------
def pantalla_config(app: App) -> ft.Control:
    c = cfg.load_config()

    try:
        certificado = cu.cargar_certificado(cfg.cert_path(c.ambiente))
        dias = cu.dias_para_vencimiento(certificado)
        if dias < 0:
            texto, color = f"✗ El certificado venció hace {abs(dias)} días.", COLOR_ERROR
        elif dias <= 30:
            texto, color = f"⚠ El certificado vence en {dias} días.", COLOR_WARN
        else:
            texto, color = f"✓ Certificado válido. Vence en {dias} días.", COLOR_OK
    except Exception:
        texto, color = "⚠ No se encontró un certificado válido.", COLOR_WARN

    ambiente_txt = "Producción" if c.ambiente == "produccion" else "Homologación (pruebas)"
    nombre_emisor = cfg.emisor_actual_nombre() or ""

    return ft.Column(
        [
            ft.Row(
                [
                    ft.Text("Factura MELI", size=20, weight=ft.FontWeight.BOLD, color=COLOR_TEXTO),
                    ft.Container(expand=True),
                    ft.Text(f"Emisor: {nombre_emisor}", size=12, color=COLOR_TEXTO_SUAVE),
                ]
            ),
            ft.Text(
                f"{c.razon_social}  ·  CUIT {formatear_cuit(c.cuit)}  ·  Punto de venta {c.punto_venta:05d}",
                color=COLOR_TEXTO_SUAVE,
            ),
            ft.Container(height=14),
            tarjeta(
                ft.Column(
                    [
                        ft.Text("Certificado", size=14, weight=ft.FontWeight.BOLD, color=COLOR_TEXTO),
                        ft.Row(
                            [
                                ft.Text(texto, color=color, expand=True),
                                boton_secundario("Renovar", lambda e: app.ir_a("/paso1")),
                            ]
                        ),
                        ft.Text(f"Entorno: {ambiente_txt}", size=12, color=COLOR_TEXTO_SUAVE),
                    ],
                    spacing=10,
                )
            ),
            ft.Container(height=16),
            boton_primario("Emitir factura", lambda e: app.ir_a("/factura"), ancho=10_000),
            ft.Container(height=10),
            ft.Row(
                [
                    boton_secundario("Abrir carpeta de facturas", lambda e: abrir_carpeta(cfg.get_facturas_dir())),
                    boton_secundario("Probar conexión", lambda e: app.ir_a("/paso5-standalone")),
                    boton_secundario("Cambiar de emisor", lambda e: app.cambiar_emisor()),
                ]
            ),
        ],
        spacing=4,
    )


# ---------------------------------------------------------------------------
# Emitir factura
# ---------------------------------------------------------------------------
NOMBRE_LETRA = {
    "A": "Responsable Inscripto",
    "B": "Consumidor final (con IVA)",
    "C": "Monotributista",
}


@dataclass
class EstadoFactura:
    archivo_path: Path | None = None
    viajes: list = field(default_factory=list)
    lineas: list = field(default_factory=list)
    pdf_path: Path | None = None
    # Bloqueo anti doble-facturación. Una vez que pasa a True (al apretar
    # "Confirmar y facturar") ya NO vuelve a False, ni en éxito ni en
    # error: facturar no es algo que se haga seguido, así que si algo
    # falla el usuario recarga /factura (por ejemplo con "← Volver" y
    # entrando de nuevo) en vez de reintentar sobre la misma pantalla.
    facturando: bool = False


def _crear_seccion_comprobante(c: cfg.AppConfig, page: ft.Page):
    """Radio group de tipo de comprobante, filtrado según la condición IVA
    del emisor: un Monotributo no puede elegir A/B, y viceversa."""
    letras_permitidas = wsfe.tipos_comprobante_permitidos(c.emisor_condicion_iva)
    default = (
        c.tipo_comprobante_default
        if c.tipo_comprobante_default in letras_permitidas
        else letras_permitidas[0]
    )

    var_tipo = ft.RadioGroup(
        value=default,
        content=ft.Column([
            ft.Radio(value=letra, label=f"{letra} · {NOMBRE_LETRA[letra]}")
            for letra in letras_permitidas
        ]),
    )
    combo_iva = ft.Dropdown(
        value="21%", width=140,
        options=[ft.dropdown.Option(v) for v in facturacion.ID_ALICUOTA],
        visible=(var_tipo.value != "C"),
    )

    def on_tipo_cambia(e):
        combo_iva.visible = var_tipo.value != "C"
        page.update()

    var_tipo.on_change = on_tipo_cambia

    controles = [ft.Text("Tipo de comprobante", color=COLOR_TEXTO_SUAVE), var_tipo]
    if len(letras_permitidas) == 1:
        controles.append(
            ft.Text(
                f"Tu condición IVA ({c.emisor_condicion_iva}) solo permite Factura {letras_permitidas[0]}.",
                size=12, color=COLOR_TEXTO_SUAVE, italic=True,
            )
        )
    controles.append(ft.Row([combo_iva], alignment=ft.MainAxisAlignment.END))

    control = ft.Column(controles, spacing=12)
    return control, var_tipo, combo_iva


def _crear_seccion_receptor(c: cfg.AppConfig):
    """Formulario de receptor, precargado con el último receptor facturado."""
    var_doc_tipo = ft.Dropdown(
        value=c.ultimo_receptor_doc_tipo or "Consumidor Final", width=180,
        options=[ft.dropdown.Option(v) for v in ("Consumidor Final", "CUIT", "DNI")],
    )
    e_doc_nro = ft.TextField(label="N° CUIT", width=160, value=c.ultimo_receptor_doc_nro)
    e_nombre_cliente = ft.TextField(
        label="Nombre del receptor", expand=True,
        value=c.ultimo_receptor_razon_social or "Consumidor Final",
    )
    e_condicion_iva_cliente = ft.TextField(
        label="Condición IVA del cliente (opcional)", width=220,
        value=c.ultimo_receptor_condicion_iva,
    )
    e_domicilio_cliente = ft.TextField(
        label="Domicilio del receptor", expand=True,
        value=c.ultimo_receptor_domicilio,
    )


    def leer() -> facturacion.DatosReceptorForm:
        return facturacion.DatosReceptorForm(
            doc_tipo_label=var_doc_tipo.value,
            doc_nro_texto=e_doc_nro.value,
            nombre=e_nombre_cliente.value,
            condicion_iva=e_condicion_iva_cliente.value,
            domicilio=e_domicilio_cliente.value,
            
        )

    control = ft.Column(
        [
            ft.Text("Receptor", color=COLOR_TEXTO_SUAVE),
            ft.Row([var_doc_tipo, e_doc_nro, e_nombre_cliente]),
            ft.Row([e_condicion_iva_cliente, e_domicilio_cliente]),
            
        ],
        spacing=12,
    )
    return control, leer


def pantalla_factura(app: App) -> ft.Control:
    page = app.page
    c = cfg.load_config()
    state = EstadoFactura()

    seccion_comprobante, var_tipo, combo_iva = _crear_seccion_comprobante(c, page)
    seccion_receptor, leer_receptor = _crear_seccion_receptor(c)

    # --- período facturado y condición de venta ---
    e_periodo_desde = ft.TextField(label="Período facturado desde (dd/mm/aaaa)", width=200)
    e_periodo_hasta = ft.TextField(label="Período facturado hasta (dd/mm/aaaa)", width=200)
    combo_condicion_venta = ft.Dropdown(
        label="Condición de venta", width=220, value="Transferencia Bancaria",
        options=[ft.dropdown.Option(v) for v in (
            "Transferencia Bancaria", "Efectivo", "Cuenta Corriente",
            "Tarjeta de Crédito", "Tarjeta de Débito", "Cheque", "Otra",
        )],
    )
    seccion_periodo = ft.Column(
        [
            ft.Text("Período facturado y condición de venta", color=COLOR_TEXTO_SUAVE),
            ft.Row([e_periodo_desde, e_periodo_hasta]),
            combo_condicion_venta,
        ],
        spacing=12,
    )

    # --- helper: parseo de fechas del período (se usa en vista previa y al facturar) ---
    def _parsear_periodo(texto: str, etiqueta: str) -> date | None:
        """Convierte dd/mm/aaaa a date. Campo vacío = None (es opcional).
        Levanta ValueError con mensaje legible si el formato está mal."""
        texto = (texto or "").strip()
        if not texto:
            return None
        try:
            return date(*reversed([int(p) for p in texto.split("/")]))
        except (ValueError, TypeError):
            raise ValueError(f"'{etiqueta}' debe tener el formato dd/mm/aaaa (recibí: '{texto}')")

    # ---------------------------------------------------- archivo de viajes
    e_anio = ft.TextField(label="Año de los viajes", value=str(date.today().year), width=150)
    e_patente = ft.TextField(
        label="Patente por defecto (si no viene en el archivo)",
        value=getattr(c, "ultima_patente", "") or "",
        width=260,
    )
    e_vehiculo = ft.TextField(
        label="Vehículo",
        value=getattr(c, "ultimo_vehiculo", "") or "",
        width=260,
    )
    archivo_texto = ft.Text("Ningún archivo seleccionado", italic=True, color=COLOR_TEXTO_SUAVE)

    async def elegir_archivo_viajes(e):
        archivos = await app.file_picker.pick_files(
            allow_multiple=False,
            allowed_extensions=["jpg", "jpeg", "png", "webp", "xlsx", "xls", "csv"],
        )
        if not archivos:
            return
        origen = Path(archivos[0].path)
        destino = UPLOADS_DIR / origen.name
        try:
            destino.write_bytes(origen.read_bytes())
        except Exception as ex:  # noqa: BLE001
            archivo_texto.value = f"No se pudo leer el archivo: {ex}"
            archivo_texto.color = COLOR_ERROR
            page.update()
            return
        state.archivo_path = destino
        archivo_texto.value = f"Archivo: {origen.name}"
        archivo_texto.color = COLOR_TEXTO_SUAVE
        page.update()

    # -------------------------------------------------------- vista previa
    tabla_preview = ft.DataTable(
        columns=[
            ft.DataColumn(ft.Text("Patente")),
            ft.DataColumn(ft.Text("Vehículo")),
            ft.DataColumn(ft.Text("Ubicación")),
            ft.DataColumn(ft.Text("Días")),
            ft.DataColumn(ft.Text("Cantidad"), numeric=True),
            ft.DataColumn(ft.Text("Precio unit."), numeric=True),
            ft.DataColumn(ft.Text("Subtotal"), numeric=True),
            ft.DataColumn(ft.Text("")),  # acciones (botón de borrar renglón)
        ],
        rows=[],
    )
    total_texto = ft.Text("Total: $ 0,00", size=16, weight=ft.FontWeight.BOLD)

    GMAIL_APP_PASSWORDS_URL = "https://myaccount.google.com/apppasswords"

    chk_enviar_mail = ft.Checkbox(label="Enviar la factura por mail", value=True)
    f_smtp_host = ft.TextField(label="SMTP host", value=c.smtp_host or MailConfig.SMTP_HOST, width=200)
    f_smtp_port = ft.TextField(
        label="SMTP puerto", value=str(c.smtp_port or MailConfig.SMTP_PORT), width=110,
    )
    f_smtp_user = ft.TextField(
        label="SMTP usuario (tu dirección de Gmail)",
        value=c.smtp_user or MailConfig.SMTP_USER, width=260,
    )
    f_smtp_password = ft.TextField(
        label="SMTP contraseña (contraseña de aplicación, no la de tu cuenta)",
        value=c.smtp_password or MailConfig.SMTP_PASSWORD,
        password=True, can_reveal_password=True, width=320,
    )
    f_mail_destinatario = ft.TextField(
        label="Destinatario", value=c.mail_destinatario_default or MailConfig.DEFAULT_TO, width=260,
    )

    def usar_valores_gmail(e):
        f_smtp_host.value = "smtp.gmail.com"
        f_smtp_port.value = "587"
        page.update()

    instructivo_smtp = ft.Container(
        content=ft.Column(
            [
                ft.Text(
                    "Cómo configurar el envío con Gmail",
                    size=13, weight=ft.FontWeight.BOLD, color=COLOR_TEXTO,
                ),
                ft.Text(
                    "Gmail no acepta la contraseña normal de tu cuenta para enviar mails desde "
                    "otras aplicaciones: hay que generar una \"contraseña de aplicación\" específica.",
                    size=12, color=COLOR_TEXTO_SUAVE,
                ),
                ft.Column(
                    [
                        ft.Text("1. Activá la verificación en 2 pasos en tu cuenta de Google "
                                "(es un requisito: sin esto, Google no deja crear contraseñas de aplicación).",
                                size=12, color=COLOR_TEXTO),
                        ft.Text("2. Entrá al generador de contraseñas de aplicación (botón de abajo) "
                                "e iniciá sesión con la cuenta de Gmail que va a enviar las facturas.",
                                size=12, color=COLOR_TEXTO),
                        ft.Text("3. Ponele un nombre (por ejemplo \"Factura MELI\") y generá la contraseña. "
                                "Google te va a mostrar un código de 16 letras.",
                                size=12, color=COLOR_TEXTO),
                        ft.Text("4. Copiá esas 16 letras (sin espacios) y pegalas en el campo "
                                "\"SMTP contraseña\" de acá abajo. En \"SMTP usuario\" y \"Destinatario\" "
                                "usá tu dirección completa de Gmail.",
                                size=12, color=COLOR_TEXTO),
                        ft.Text("5. Host y puerto ya vienen precargados para Gmail "
                                "(smtp.gmail.com, puerto 587) — no hace falta tocarlos.",
                                size=12, color=COLOR_TEXTO),
                    ],
                    spacing=6,
                ),
                ft.Row(
                    [
                        boton_secundario(
                            "Abrir generador de contraseñas de aplicación",
                            lambda e: webbrowser.open(GMAIL_APP_PASSWORDS_URL),
                        ),
                        boton_secundario("Usar host/puerto de Gmail", usar_valores_gmail),
                    ],
                    wrap=True,
                ),
                ft.Text(
                    "Si no ves la opción \"Contraseñas de aplicaciones\" en tu cuenta, es porque la "
                    "verificación en 2 pasos todavía no está activada — activala primero desde "
                    "myaccount.google.com/security.",
                    size=11, italic=True, color=COLOR_TEXTO_SUAVE,
                ),
            ],
            spacing=8,
        ),
        bgcolor="#F0FDFA",
        border=ft.Border.all(1, COLOR_ACENTO),
        border_radius=8,
        padding=14,
    )

    seccion_mail = ft.ExpansionTile(
        title=ft.Text("Email"),
        controls=[
            chk_enviar_mail,
            instructivo_smtp,
            ft.Row([f_smtp_host, f_smtp_port, f_smtp_user, f_smtp_password], wrap=True),
            f_mail_destinatario,
        ],
    )

    lbl_resultado = ft.Text("")
    contenedor_extra = ft.Column([])

    def _parsear_numero(texto: str, default: float) -> float:
        texto = (texto or "").strip().replace(",", ".")
        try:
            return float(texto)
        except ValueError:
            return default

    def _actualizar_total():
        total = sum(l.subtotal for l in state.lineas)
        total_texto.value = f"Total: {fmt_money(total)}"

    def _eliminar_fila(idx: int):
        state.lineas.pop(idx)
        tabla_preview.rows = _construir_filas()
        _actualizar_total()
        page.update()

    def _construir_filas():
        filas = []
        for idx, l in enumerate(state.lineas):

            def _on_patente(e, linea=l):
                linea.patente = e.control.value

            def _on_vehiculo(e, linea=l):
                linea.vehiculo = e.control.value

            def _on_ubicacion(e, linea=l):
                linea.ubicacion = e.control.value

            txt_subtotal = ft.Text(fmt_money(l.subtotal))

            # BUGFIX: linea.subtotal es una @property de models.LineaFactura
            # (cantidad * precio_unitario) SIN setter. Antes estas dos
            # funciones hacían "linea.subtotal = ..." a mano y volaban con
            # AttributeError: property 'subtotal' of 'LineaFactura' object
            # has no setter. Como es property, se recalcula sola apenas
            # cambia cantidad/precio_unitario: solo hace falta LEERLA de
            # nuevo para refrescar el texto, no asignarle nada.
            def _on_cantidad(e, linea=l, txt_sub=txt_subtotal):
                linea.cantidad = _parsear_numero(e.control.value, linea.cantidad)
                txt_sub.value = fmt_money(linea.subtotal)
                _actualizar_total()
                page.update()

            def _on_precio(e, linea=l, txt_sub=txt_subtotal):
                linea.precio_unitario = _parsear_numero(e.control.value, linea.precio_unitario)
                txt_sub.value = fmt_money(linea.subtotal)
                _actualizar_total()
                page.update()

            filas.append(
                ft.DataRow(cells=[
                    ft.DataCell(ft.TextField(value=l.patente, width=90, dense=True, on_change=_on_patente)),
                    ft.DataCell(ft.TextField(value=l.vehiculo, width=90, dense=True, on_change=_on_vehiculo)),
                    ft.DataCell(ft.TextField(
                        value=l.ubicacion,
                        hint_text="Rio Cuarto" if not l.ubicacion.strip() else None,
                        width=130, dense=True, on_change=_on_ubicacion,
                    )),
                    ft.DataCell(ft.Text(", ".join(l.dias_ordenados))),
                    ft.DataCell(ft.TextField(
                        value=f"{l.cantidad:.2f}", width=70, dense=True,
                        text_align=ft.TextAlign.RIGHT, on_change=_on_cantidad,
                    )),
                    ft.DataCell(ft.TextField(
                        value=f"{l.precio_unitario:.2f}", width=100, dense=True,
                        text_align=ft.TextAlign.RIGHT, on_change=_on_precio,
                    )),
                    ft.DataCell(txt_subtotal),
                    ft.DataCell(ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE, icon_color=COLOR_ERROR,
                        tooltip="Quitar renglón", on_click=lambda e, i=idx: _eliminar_fila(i),
                    )),
                ])
            )
        return filas

    # ------------------------------------------------------- 1) vista previa
    def cargar_vista_previa(e):
        if not state.archivo_path:
            lbl_resultado.value = "Primero seleccioná una imagen o un Excel con los viajes."
            lbl_resultado.color = COLOR_ERROR
            page.update()
            return

        btn_preview.disabled = True
        lbl_resultado.value = "Leyendo viajes del archivo…"
        lbl_resultado.color = COLOR_TEXTO_SUAVE
        page.update()

        def trabajo():
            anio = int(e_anio.value or date.today().year)
            patente_default = (e_patente.value or "").strip() or None
            vehiculo_default = (e_vehiculo.value or "").strip() or None

            periodo_desde = _parsear_periodo(e_periodo_desde.value, "Período desde")
            periodo_hasta = _parsear_periodo(e_periodo_hasta.value, "Período hasta")
            if periodo_desde and periodo_hasta and periodo_desde > periodo_hasta:
                raise ValueError("'Período desde' no puede ser posterior a 'Período hasta'.")

            viajes = leer_viajes(state.archivo_path, anio, patente_default, vehiculo_default)
            if not viajes:
                raise ValueError("No se encontraron viajes válidos en el archivo.")
            lineas = agrupar_viajes(viajes, periodo_desde, periodo_hasta)
            return viajes, lineas, patente_default, vehiculo_default

        def al_terminar(resultado, error):
            btn_preview.disabled = False
            if error is not None:
                lbl_resultado.value = f"No se pudo generar la vista previa: {error}"
                lbl_resultado.color = COLOR_ERROR
                page.update()
                return

            viajes, lineas, patente_usada, vehiculo_usada = resultado
            state.viajes = viajes
            state.lineas = lineas

            if patente_usada or vehiculo_usada:
                if patente_usada:
                    c.ultima_patente = patente_usada
                if vehiculo_usada:
                    c.ultimo_vehiculo = vehiculo_usada
                try:
                    cfg.save_config(c)
                except Exception:  # noqa: BLE001
                    pass

            tabla_preview.rows = _construir_filas()
            total = sum(l.subtotal for l in lineas)
            total_texto.value = f"Total: {fmt_money(total)}"

            lbl_resultado.value = f"Vista previa generada: {len(viajes)} viajes -> {len(lineas)} renglones."
            lbl_resultado.color = COLOR_OK
            btn_confirmar.disabled = False
            page.update()

        ejecutar_en_hilo(page, trabajo, al_terminar)

    btn_preview = boton_secundario("1. Cargar y ver vista previa", cargar_vista_previa)

    # -------------------------------------------------- 2) confirmar y emitir
    def confirmar_y_facturar(e):
        # Bloqueo anti doble-click/doble-tap: en el primer click válido el
        # botón deja de ser "Confirmar y facturar" y se transforma en un
        # botón "Volver" (a /config). Así no hace falta reactivarlo ni
        # dejarlo muerto — facturar no es algo que se haga seguido, y el
        # usuario siempre tiene algo útil para apretar: si algo sale mal,
        # vuelve y reintenta desde /factura de nuevo.
        if state.facturando:
            return
        state.facturando = True
        btn_confirmar.content = "Volver"
        btn_confirmar.on_click = lambda e: app.ir_a("/config")
        page.update()

        if not state.lineas:
            lbl_resultado.value = "Primero generá la vista previa."
            lbl_resultado.color = COLOR_ERROR
            page.update()
            return

        try:
            receptor = leer_receptor()
            facturacion.validar_receptor(receptor)  # valida antes de arrancar el hilo
            periodo_desde = _parsear_periodo(e_periodo_desde.value, "Período desde")
            periodo_hasta = _parsear_periodo(e_periodo_hasta.value, "Período hasta")
            if periodo_desde and periodo_hasta and periodo_desde > periodo_hasta:
                raise ValueError("'Período desde' no puede ser posterior a 'Período hasta'.")
        except (facturacion.ErrorValidacion, ValueError) as ex:
            lbl_resultado.value = str(ex)
            lbl_resultado.color = COLOR_ERROR
            page.update()
            return

        tipo_letra = var_tipo.value

        # BUGFIX: facturacion.LineaFactura (core/facturacion_service.py)
        # necesita el campo `descripcion` para usar el texto ya armado por
        # models.LineaFactura.descripcion ("Distribución MELI ..."), en vez
        # de que facturar() reconstruya un texto genérico por su cuenta.
        # Ver core/facturacion_service.py: se agregó descripcion: str = ""
        # a la dataclass y armar_items la usa si viene cargada.
        lineas_service = [
            facturacion.LineaFactura(
                patente=l.patente,
                ubicacion=l.ubicacion_texto,
                dias=l.dias_ordenados,
                cantidad=l.cantidad,
                precio_unitario=l.precio_unitario,
                subtotal=l.subtotal,
                descripcion=l.descripcion,
            )
            for l in state.lineas
        ]

        MailConfig.SMTP_HOST = f_smtp_host.value
        MailConfig.SMTP_PORT = int(f_smtp_port.value or 587)
        MailConfig.SMTP_USER = f_smtp_user.value
        MailConfig.SMTP_PASSWORD = f_smtp_password.value
        MailConfig.FROM_ADDR = f_smtp_user.value
        MailConfig.DEFAULT_TO = f_mail_destinatario.value

        c.smtp_host = f_smtp_host.value
        c.smtp_port = MailConfig.SMTP_PORT
        c.smtp_user = f_smtp_user.value
        c.smtp_password = f_smtp_password.value
        c.mail_destinatario_default = f_mail_destinatario.value
        try:
            cfg.save_config(c)
        except Exception:  # noqa: BLE001
            pass

        lbl_resultado.value = "Solicitando CAE a ARCA…"
        lbl_resultado.color = COLOR_TEXTO_SUAVE
        page.update()

        def trabajo():
            return facturacion.facturar(
                c, tipo_letra, receptor, lineas_service, combo_iva.value,
                periodo_desde=periodo_desde,
                periodo_hasta=periodo_hasta,
                condicion_venta=combo_condicion_venta.value,
            )

        def al_terminar(resultado: facturacion.ResultadoFacturacion, error):
            # OJO: btn_confirmar ya se convirtió en "Volver" desde que se
            # hizo click (ver arriba); acá no se lo vuelve a tocar en
            # ningún camino (ni error, ni rechazo de ARCA, ni éxito).
            if error is not None:
                lbl_resultado.value = f"No se pudo emitir la factura: {error}"
                lbl_resultado.color = COLOR_ERROR
                page.update()
                return

            if not resultado.aprobado:
                lbl_resultado.value = f"ARCA rechazó el comprobante: {resultado.observaciones}"
                lbl_resultado.color = COLOR_ERROR
                page.update()
                return

            destino = resultado.pdf_path

            if chk_enviar_mail.value and destino is not None:
                try:
                    fecha_emision = date.today()
                    factura_para_mail = FacturaDB(
                        lineas=state.lineas,
                        receptor_cuit=receptor.doc_nro_texto or "",
                        receptor_razon_social=receptor.nombre,
                        periodo_desde=periodo_desde or fecha_emision,
                        periodo_hasta=periodo_hasta or fecha_emision,
                        cae=resultado.cae or "",
                        numero_comprobante=resultado.numero_comprobante,
                        punto_venta=c.punto_venta,
                    )
                    enviar_factura_por_mail(factura_para_mail, destino, f_mail_destinatario.value or None)
                except Exception as ex:  # noqa: BLE001
                    lbl_resultado.value = f"Factura emitida, pero falló el envío por mail: {ex}"
                    lbl_resultado.color = COLOR_WARN
                    contenedor_extra.controls = [boton_secundario("Abrir PDF", lambda e: abrir_archivo(destino))]
                    page.update()
                    return

            lbl_resultado.value = (
                f"✓ Factura {tipo_letra} N° {c.punto_venta:05d}-{resultado.numero_comprobante:08d} — "
                f"CAE {resultado.cae}"
            )
            lbl_resultado.color = COLOR_OK
            contenedor_extra.controls = [boton_secundario("Abrir PDF", lambda e: abrir_archivo(destino))]
            page.update()

        ejecutar_en_hilo(page, trabajo, al_terminar)

    btn_confirmar = boton_primario("2. Confirmar y facturar (CAE + guardar + PDF + mail)", confirmar_y_facturar)
    btn_confirmar.disabled = True

    return ft.Column(
        [
            ft.Row([boton_secundario("← Volver", lambda e: app.ir_a("/config"))]),
            ft.Text("Emitir factura", size=20, weight=ft.FontWeight.BOLD, color=COLOR_TEXTO),
            ft.Container(height=10),
            tarjeta(seccion_comprobante),
            ft.Container(height=6),
            tarjeta(seccion_receptor),
            ft.Container(height=6),
            tarjeta(seccion_periodo),
            ft.Container(height=6),
            tarjeta(
                ft.Column(
                    [
                        ft.Text("Origen de los viajes", color=COLOR_TEXTO_SUAVE),
                        ft.Row([e_anio, e_patente, e_vehiculo]),
                        ft.Row(
                            [
                                boton_secundario(
                                    "Seleccionar imagen o Excel",
                                    lambda e: page.run_task(elegir_archivo_viajes, e),
                                ),
                                archivo_texto,
                            ]
                        ),
                        btn_preview,
                        ft.Container(
                            content=tabla_preview,
                            padding=10,
                            border=ft.Border.all(1, COLOR_BORDE),
                            border_radius=8,
                        ),
                        total_texto,
                    ],
                    spacing=12,
                )
            ),
            ft.Container(height=6),
            seccion_mail,
            ft.Container(height=6),
            lbl_resultado,
            contenedor_extra,
            ft.Row([btn_confirmar], alignment=ft.MainAxisAlignment.END),
        ],
        spacing=10,
    )


# ---------------------------------------------------------------------------
def main(page: ft.Page):
    App(page)


if __name__ == "__main__":
    ft.run(main)  # , view=ft.AppView.WEB_BROWSER)