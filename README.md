# Factura MELI

Aplicación de escritorio que emite comprobantes electrónicos (Factura A/B/C)
contra los Web Services de ARCA (ex AFIP), sin que el usuario tenga que
tocar OpenSSL, un CSR, un Token o WSAA a mano.

Implementa el asistente de primera ejecución completo:

1. Bienvenida
2. Datos (CUIT, razón social, domicilio, punto de venta)
3. Generación automática de la clave privada y el CSR (sin OpenSSL externo:
   usa la librería `cryptography`, que viaja adentro del propio ejecutable)
4. Ida a ARCA para autorizar el certificado (este paso es manual a
   propósito: ARCA exige Clave Fiscal y ninguna app puede ni debe
   automatizarlo)
5. Carga del certificado descargado, con validación de que corresponde a la
   clave generada en el Paso 2
6. Prueba de conexión (WSAA + WSFE)

Después del primer uso, la app arranca directo en una pantalla de estado
con el certificado (días para el vencimiento, botón "Renovar") y un botón
para emitir facturas, que genera el PDF con CAE y el código QR obligatorio.

## Estructura

```
app.py                  Interfaz (Tkinter) — el asistente + las pantallas
core/
  config.py              Dónde vive la carpeta de datos y el config.json
  crypto_utils.py         Clave privada, CSR, firma CMS del TRA (reemplaza a OpenSSL)
  wsaa_client.py           Cliente del WSAA (login / Token+Sign)
  wsfe_client.py            Cliente del WSFE (FEDummy, último comprobante, CAE)
  qr_afip.py                 QR obligatorio (RG 4291)
  invoice_pdf.py              PDF de la factura ya autorizada
requirements.txt
FacturaMELI.spec        Config de PyInstaller para el ejecutable único
.github/workflows/      Build automático del .exe en Windows real
```

## Correr en modo desarrollo

```bash
python -m venv .venv
source .venv/bin/activate  # en Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

La carpeta de datos del usuario (`config.json`, `certificados/`, `facturas/`)
se crea en:

- Windows: `%APPDATA%\Factura MELI`
- macOS: `~/Library/Application Support/Factura MELI`
- Linux: `~/.local/share/Factura MELI`

## Compilar el .exe de Windows

PyInstaller **no** cross-compila: para generar un `.exe` de Windows hace
falta correrlo en Windows. Hay dos caminos:

**A) GitHub Actions (recomendado, no necesitás una PC con Windows):**
Empujá un tag `vX.Y.Z` (o disparalo a mano desde la pestaña *Actions* →
*Compilar FacturaMELI.exe* → *Run workflow*). El workflow corre en una
máquina Windows de GitHub, instala las dependencias y sube el `.exe`
resultante como artifact descargable.

**B) Localmente, en una PC con Windows:**
```powershell
pip install -r requirements.txt
pip install pyinstaller
pyinstaller FacturaMELI.spec
```
El ejecutable queda en `dist\FacturaMELI.exe`. Es un único archivo: el
usuario final lo descarga, hace doble clic, y no necesita instalar Python,
OpenSSL ni ninguna librería.

*(Este mismo `.spec` ya se probó de punta a punta armando el equivalente
Linux dentro de este entorno de desarrollo, para validar que el
empaquetado con `cryptography`, `fpdf2`, `qrcode`, `Pillow` y Tkinter
embebidos funciona sin depender de nada del sistema.)*

## Cosas para tener en cuenta

- **Endpoints de ARCA**: están como constantes al principio de
  `wsaa_client.py` y `wsfe_client.py` (son los históricos de AFIP, que ARCA
  mantuvo funcionando tras el cambio de nombre). Si en algún momento ARCA
  publica endpoints propios, alcanza con actualizar esas constantes.
- **Entorno de homologación**: el Paso 1 tiene un checkbox chico para
  desarrolladores ("Usar entorno de pruebas"). Para homologación hace falta
  un certificado distinto, gestionado desde el WSASS de ARCA — no es el
  mismo certificado de producción.
- **Alcance de la emisión de facturas**: cubre un renglón por comprobante,
  con una sola alícuota de IVA para Factura A/B, y sin discriminar IVA
  para Factura C (monotributista). Para comprobantes multi-ítem, notas de
  crédito/débito, o Factura de Exportación hay que extender
  `core/wsfe_client.py` y la pantalla `pantalla_factura` en `app.py` — la
  estructura ya está para que sea incremental.
- **Seguridad**: la clave privada se guarda sin cifrar en
  `certificados/privada.key`, en la carpeta de datos del propio usuario
  (no en la carpeta del proyecto). Es el mismo modelo que usan la mayoría
  de los facturadores de escritorio, pero si vas a distribuir esto a
  terceros vale la pena evaluar cifrarla con una contraseña maestra.
