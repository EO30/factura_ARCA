"""
Etapa 5c del pipeline: Enviar por mail.

Envía el PDF de la factura ya generada al destinatario configurado.
"""
import smtplib
from email.message import EmailMessage
from pathlib import Path

from config import MailConfig
from models import Factura


def _asunto_factura(factura: Factura, razon_social_emisor: str) -> str:
    """Arma el asunto: RAZÓN SOCIAL - 1RA/2DA QNA MM AAAA.

    La quincena se determina por el día de 'periodo_desde': días 1-15 son
    primera quincena, 16 en adelante segunda quincena. Ej: "OCELLO - 2DA
    QNA 06 2026".
    """
    quincena = "1RA QNA" if factura.periodo_desde.day <= 15 else "2DA QNA"
    mes = factura.periodo_desde.month
    anio = factura.periodo_desde.year
    razon = (razon_social_emisor or "").strip().upper()
    return f"{razon} - {quincena} {mes:02d} {anio}"


def enviar_factura_por_mail(
    factura: Factura,
    pdf_path: Path,
    destinatario: str | None = None,
    razon_social_emisor: str = "",
) -> None:
    destinatario = destinatario or MailConfig.DEFAULT_TO
    if not destinatario:
        raise ValueError("No hay destinatario configurado (MAIL_DEFAULT_TO o parámetro explícito).")

    msg = EmailMessage()
    msg["Subject"] = _asunto_factura(factura, razon_social_emisor)
    msg["From"] = MailConfig.FROM_ADDR
    msg["To"] = destinatario
    msg.set_content(
        f"Adjuntamos la factura correspondiente al período "
        f"{factura.periodo_desde:%d/%m/%Y} a {factura.periodo_hasta:%d/%m/%Y}.\n\n"
        f"CAE: {factura.cae}\n"
        f"Total: $ {factura.importe_total:,.2f}\n"
    )

    with open(pdf_path, "rb") as f:
        msg.add_attachment(
            f.read(), maintype="application", subtype="pdf", filename=pdf_path.name
        )

    with smtplib.SMTP(MailConfig.SMTP_HOST, MailConfig.SMTP_PORT) as server:
        server.starttls()
        server.login(MailConfig.SMTP_USER, MailConfig.SMTP_PASSWORD)
        server.send_message(msg)