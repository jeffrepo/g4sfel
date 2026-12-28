"""XML nativo SAT que G4S firma por el emisor y el certificador."""
import re
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from lxml import etree as ET

from odoo import _, models
from odoo.exceptions import UserError

from .configuration import nit


DTE = "http://www.sat.gob.gt/dte/fel/0.2.0"
VOID = "http://www.sat.gob.gt/dte/fel/0.1.0"
NOTE = "http://www.sat.gob.gt/face2/ComplementoReferenciaNota/0.1.0"
EXPORT = "http://www.sat.gob.gt/face2/ComplementoExportaciones/0.1.0"
SPECIAL = "http://www.sat.gob.gt/face2/ComplementoFacturaEspecial/0.1.0"
TERMS = "http://www.sat.gob.gt/dte/fel/CompCambiaria/0.1.0"
NO_VAT = {"FPEQ", "FCAP", "NABN", "RDON", "RECI"}
GT = ZoneInfo("America/Guatemala")


def timestamp(day=None):
    now = datetime.now(GT)
    if day:
        now = datetime.combine(day, now.time(), GT)
    return now.isoformat(timespec="seconds")


def serialize(root):
    return ET.tostring(root, encoding="UTF-8", xml_declaration=True)


def child(parent, name, value=None, **attrs):
    namespace = ET.QName(parent).namespace
    node = ET.SubElement(parent, f"{{{namespace}}}{name}", **attrs)
    if value is not None:
        node.text = str(value)
    return node


def amount(value):
    return f"{value:.6f}"


def street(partner):
    return " ".join(filter(None, (partner.street, partner.street2))).strip()


def address(node, partner, issuer=False):
    # El esquema de G4S permite omitir la dirección del receptor, pero exige
    # los cinco campos cuando se proporciona. No inventar datos faltantes.
    if not (street(partner) and partner.city and partner.state_id and (partner.zip or "").isdigit()):
        if issuer:
            raise UserError(_("Complete calle, municipio, departamento y código postal numérico del establecimiento."))
        return
    address_node = child(node, "DireccionEmisor" if issuer else "DireccionReceptor")
    child(address_node, "Direccion", street(partner))
    child(address_node, "CodigoPostal", partner.zip)
    child(address_node, "Municipio", partner.city)
    child(address_node, "Departamento", partner.state_id.name)
    child(address_node, "Pais", "GT" if issuer else partner.country_id.code or "GT")


def complement(parent, prefix, namespace, name):
    wrapper = child(parent, "Complemento", IDComplemento=name, NombreComplemento=name, URIComplemento=namespace)
    return ET.SubElement(wrapper, f"{{{namespace}}}{name}", nsmap={prefix: namespace}, Version="1")


def void_xml(guid, issuer, receiver, issued, reason):
    root = ET.Element(f"{{{VOID}}}GTAnulacionDocumento", nsmap={"dte": VOID}, Version="0.1")
    body = child(child(root, "SAT"), "AnulacionDTE", ID="DatosCertificados")
    child(
        body, "DatosGenerales", ID="DatosAnulacion", NumeroDocumentoAAnular=guid,
        NITEmisor=issuer, IDReceptor=receiver, FechaEmisionDocumentoAnular=issued,
        FechaHoraAnulacion=timestamp(), MotivoAnulacion=reason,
    )
    return serialize(root)


class AccountMoveDTE(models.Model):
    _inherit = "account.move"

    def _g4s_type(self):
        kind = self.journal_id.g4s_dte_type
        if not kind or self.move_type not in ("out_invoice", "out_refund", "in_invoice", "in_refund"):
            return False
        if self.move_type == "in_invoice" and kind == "FESP":
            return kind
        if self.move_type == "out_refund":
            return "NABN" if kind == "NABN" else "NCRE"
        if self.move_type == "out_invoice" and kind not in ("NCRE", "NABN", "FESP"):
            return "NDEB" if self.debit_origin_id else kind
        raise UserError(_("El tipo de documento no corresponde al diario FEL G4S seleccionado."))

    def _g4s_receiver(self):
        partner = self.commercial_partner_id
        special = self.g4s_id_type
        if self.journal_id.g4s_export:
            special = "EXT"
        if special == "EXT":
            identifier = (self.g4s_special_id or partner.vat or "").strip().upper()
            if not re.fullmatch(r"[A-Z0-9&%/#=-]{3,18}", identifier) or identifier == "C/F":
                raise UserError(_("Revise el documento extranjero del receptor (3 a 18 caracteres)."))
        elif special == "CUI":
            identifier = re.sub(r"[\s-]", "", self.g4s_special_id or "")
            if not re.fullmatch(r"[0-9]{13}", identifier):
                raise UserError(_("El CUI debe contener 13 dígitos."))
        else:
            identifier = nit(partner.vat) or "CF"
            if identifier == "CF":
                if self.company_currency_id.name == "GTQ" and abs(self.amount_total_signed) >= 2500:
                    raise UserError(_("Para este monto indique el NIT, CUI o documento extranjero del receptor."))
            elif not re.fullmatch(r"[1-9][0-9]{0,11}[0-9K]", identifier):
                raise UserError(_("Revise el NIT del receptor o seleccione otro tipo de identificación."))
        attrs = {"IDReceptor": identifier, "NombreReceptor": partner.name}
        if special:
            attrs["TipoEspecial"] = special
        if self.partner_id.email:
            attrs["CorreoReceptor"] = self.partner_id.email
        return attrs

    def _g4s_parties(self, emission, kind):
        company, journal = self.company_id, self.journal_id
        branch = journal.g4s_address_id or company.partner_id
        attrs = {
            "NITEmisor": nit(company.vat), "NombreEmisor": company.name,
            "NombreComercial": journal.g4s_trade_name or branch.name or company.name,
            "CodigoEstablecimiento": str(journal.g4s_establishment),
            "AfiliacionIVA": "PEQ" if kind in ("FPEQ", "FCAP") else "GEN",
        }
        if company.email:
            attrs["CorreoEmisor"] = company.email
        address(child(emission, "Emisor", **attrs), branch, issuer=True)
        address(child(emission, "Receptor", **self._g4s_receiver()), self.partner_id)

        defaults = journal.g4s_phrase_ids or company.g4s_phrase_ids
        phrases = defaults | self.g4s_phrase_ids
        if phrases:
            tags = child(emission, "Frases")
            for phrase in phrases:
                if phrase.company_id != company:
                    raise UserError(_("Use únicamente frases de la compañía de la factura."))
                attrs = {"TipoFrase": str(phrase.kind), "CodigoEscenario": str(phrase.scenario)}
                if phrase.resolution:
                    attrs.update(NumeroResolucion=phrase.resolution, FechaResolucion=str(phrase.resolution_date))
                child(tags, "Frase", **attrs)

    def _g4s_items(self, emission, kind):
        bases, _tax_lines = self._get_rounded_base_and_tax_lines()
        if not bases:
            raise UserError(_("Se necesita al menos una línea para certificar."))
        items = child(emission, "Items")
        gross = vat_total = vat_withheld = isr = Decimal(0)
        for index, base in enumerate(bases, 1):
            line = base["record"]
            if line.display_type != "product" or line.quantity <= 0 or line.price_unit < 0 or not 0 <= line.discount <= 100:
                raise UserError(_("Revise la línea %s. Use cantidades positivas, precios no negativos y descuentos de 0 a 100.", index))
            details = base["tax_details"]
            taxable = Decimal(str(details["total_excluded_currency"])) + Decimal(str(details["delta_total_excluded_currency"]))
            vat = Decimal(0)
            rates = set()
            for tax_data in details["taxes_data"]:
                tax = tax_data["tax"]
                rate = tax.amount
                value = Decimal(str(tax_data["tax_amount_currency"]))
                if tax.amount_type != "percent" or rate in rates:
                    raise UserError(_("Impuestos incompatibles con G4S en la línea %s.", index))
                rates.add(rate)
                if rate == 12 and kind not in NO_VAT and not self.journal_id.g4s_export:
                    vat = value
                elif kind == "FESP" and rate == -12:
                    vat_withheld -= value
                elif kind == "FESP" and rate in (-5, -7):
                    isr -= value
                elif rate != 0 or value:
                    raise UserError(_("El impuesto %s no está admitido para este DTE.", tax.display_name))
            if kind == "FESP" and not ({12, -12} <= rates and rates.intersection({-5, -7})):
                raise UserError(_("Para FESP configure IVA 12 % y las retenciones de IVA e ISR en cada línea."))
            total = taxable + vat
            gross += total
            vat_total += vat
            qty = Decimal(str(line.quantity))
            # Distribución de redondeos calculada por Odoo, también para precios con IVA incluido.
            price = total
            if line.discount:
                before_discount = Decimal(str(line.price_unit)) * qty
                if any(t["tax"].amount == 12 and not t["tax"].price_include for t in details["taxes_data"]):
                    before_discount *= Decimal("1.12")
                price = max(total, before_discount)
            description = (line.name or line.product_id.display_name or "").strip()
            if not description:
                raise UserError(_("Falta la descripción de la línea %s.", index))
            service = line.product_id.type == "service" or not line.product_id
            item = child(items, "Item", NumeroLinea=str(index), BienOServicio="S" if service else "B")
            child(item, "Cantidad", amount(qty))
            child(item, "UnidadMedida", "SER" if service else "UNI")
            child(item, "Descripcion", description)
            child(item, "PrecioUnitario", amount(price / qty))
            child(item, "Precio", amount(price))
            child(item, "Descuento", amount(price - total))
            if kind not in NO_VAT:
                tax_node = child(child(item, "Impuestos"), "Impuesto")
                child(tax_node, "NombreCorto", "IVA")
                child(tax_node, "CodigoUnidadGravable", "1" if 12 in rates else "2")
                child(tax_node, "MontoGravable", amount(taxable))
                child(tax_node, "MontoImpuesto", amount(vat))
            child(item, "Total", amount(total))

        if self.currency_id.compare_amounts(float(gross - vat_withheld - isr), self.amount_total):
            raise UserError(_("El total del DTE menos retenciones difiere del total de Odoo. Revise impuestos y redondeos."))
        totals = child(emission, "Totales")
        if kind not in NO_VAT:
            child(child(totals, "TotalImpuestos"), "TotalImpuesto", NombreCorto="IVA", TotalMontoImpuesto=amount(vat_total))
        child(totals, "GranTotal", amount(gross))
        return vat_withheld, isr

    def _g4s_note(self, parent):
        original = self.reversed_entry_id or self.debit_origin_id or self.g4s_origin_id
        if not original or not original.g4s_uuid or original.state != "posted":
            raise UserError(_("Seleccione la factura original certificada y vigente de la nota."))
        if (
            original.company_id != self.company_id or original.currency_id != self.currency_id
            or original.g4s_environment != self.company_id.g4s_environment
            or original.g4s_receiver != self._g4s_receiver()["IDReceptor"]
            or original.move_type != "out_invoice"
        ):
            raise UserError(_("Revise la compañía, moneda, ambiente y receptor de la factura original."))
        node = complement(parent, "cno", NOTE, "ReferenciasNota")
        node.attrib.update({
            "NumeroAutorizacionDocumentoOrigen": original.g4s_uuid,
            "FechaEmisionDocumentoOrigen": original.g4s_issued_at[:10],
            "MotivoAjuste": (self.g4s_adjustment_reason or self.ref or "Ajuste de factura")[:200],
            "SerieDocumentoOrigen": original.g4s_series, "NumeroDocumentoOrigen": original.g4s_number,
        })

    def _g4s_export_data(self, parent):
        buyer = self.commercial_partner_id
        recipient = self.g4s_consignee_id or self.partner_shipping_id or self.partner_id
        if not (street(recipient) and recipient.country_id):
            raise UserError(_("El consignatario necesita dirección y país para la exportación."))
        node = complement(parent, "cex", EXPORT, "Exportacion")
        child(node, "NombreConsignatarioODestinatario", recipient.name)
        child(node, "DireccionConsignatarioODestinatario", street(recipient))
        child(node, "NombreComprador", buyer.name)
        if street(buyer):
            child(node, "DireccionComprador", street(buyer))
        country = self.g4s_country_name
        if not country:
            installed = dict(self.env["res.lang"].get_installed())
            lang = next((code for code in ("es_GT", "es_ES", *installed) if code.startswith("es_") and code in installed), None)
            if not lang:
                raise UserError(_("Indique el nombre del país según SAT o active el idioma español en Odoo."))
            country = recipient.country_id.with_context(lang=lang).name
        child(node, "PaisConsignatario", country)
        if self.invoice_incoterm_id:
            child(node, "INCOTERM", self.invoice_incoterm_id.code)
        child(node, "NombreExportador", self.company_id.name)
        if self.company_id.g4s_exporter_code:
            child(node, "CodigoExportador", self.company_id.g4s_exporter_code)

    def _g4s_terms(self, parent):
        terms = self.line_ids.filtered(lambda line: line.display_type == "payment_term").sorted("date_maturity")
        if not terms or self.currency_id.compare_amounts(sum(abs(line.amount_currency) for line in terms), self.amount_total):
            raise UserError(_("Revise los importes y vencimientos del plazo de pago de la factura cambiaria."))
        node = complement(parent, "cfc", TERMS, "AbonosFacturaCambiaria")
        for index, line in enumerate(terms, 1):
            term = child(node, "Abono")
            child(term, "NumeroAbono", index)
            child(term, "FechaVencimiento", line.date_maturity)
            child(term, "MontoAbono", amount(abs(line.amount_currency)))

    def _g4s_build_xml(self, kind):
        self.ensure_one()
        root = ET.Element(f"{{{DTE}}}GTDocumento", nsmap={"dte": DTE}, Version="0.1")
        sat = child(root, "SAT", ClaseDocumento="dte")
        emission = child(child(sat, "DTE", ID="DatosCertificados"), "DatosEmision", ID="DatosEmision")
        general = child(
            emission, "DatosGenerales", Tipo=kind, FechaHoraEmision=timestamp(self.invoice_date),
            CodigoMoneda=self.currency_id.name,
        )
        export = self.journal_id.g4s_export
        if export:
            general.set("Exp", "SI")
        self._g4s_parties(emission, kind)
        withheld, isr = self._g4s_items(emission, kind)
        if export or kind in ("NCRE", "NDEB", "FCAM", "FCAP", "FESP"):
            extras = child(emission, "Complementos")
            if export:
                self._g4s_export_data(extras)
            if kind in ("NCRE", "NDEB"):
                self._g4s_note(extras)
            if kind in ("FCAM", "FCAP"):
                self._g4s_terms(extras)
            if kind == "FESP":
                node = complement(extras, "cfe", SPECIAL, "RetencionesFacturaEspecial")
                child(node, "RetencionISR", amount(isr))
                child(node, "RetencionIVA", amount(withheld))
                child(node, "TotalMenosRetenciones", amount(self.amount_total))
        return serialize(root)
