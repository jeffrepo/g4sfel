import base64

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..services.certificate import check_void, read_certificate
from ..services.g4s import G4SError
from .configuration import DTE_TYPES, ENVIRONMENTS
from .dte import void_xml


# Los clientes RPC no pueden proporcionar estos objetos de Python mediante el contexto.
_POST = object()
_CANCEL = object()
_RECOVER = object()
CERT_FIELDS = {
    "g4s_environment", "g4s_internal_id", "g4s_type", "g4s_uuid", "g4s_series", "g4s_number",
    "g4s_issuer", "g4s_receiver", "g4s_issued_at", "g4s_certified_at", "g4s_xml", "g4s_pdf",
    "g4s_void_xml", "g4s_voided_at",
}
INPUT_FIELDS = {
    "g4s_id_type", "g4s_special_id", "g4s_origin_id", "g4s_adjustment_reason",
    "g4s_consignee_id", "g4s_country_name", "g4s_phrase_ids",
}


class AccountMove(models.Model):
    _inherit = "account.move"

    g4s_journal_type = fields.Selection(related="journal_id.g4s_dte_type")
    g4s_export = fields.Boolean(related="journal_id.g4s_export")
    g4s_company_environment = fields.Selection(related="company_id.g4s_environment")
    g4s_phrase_ids = fields.Many2many("g4sfel.phrase", string="Frases FEL adicionales", check_company=True)
    g4s_id_type = fields.Selection([("CUI", "CUI"), ("EXT", "Documento extranjero")], "Identificación especial")
    g4s_special_id = fields.Char("Número de identificación especial")
    g4s_origin_id = fields.Many2one(
        "account.move", "Factura original G4S", check_company=True, copy=False, ondelete="restrict",
    )
    g4s_adjustment_reason = fields.Char("Motivo del ajuste", size=200, copy=False)
    g4s_consignee_id = fields.Many2one("res.partner", "Consignatario o destinatario", check_company=True)
    g4s_country_name = fields.Char("Nombre del país según SAT", help="Vacío para usar el país del consignatario.")
    g4s_void_reason = fields.Char("Motivo de anulación", size=255, copy=False, tracking=True)

    g4s_environment = fields.Selection(ENVIRONMENTS, "Ambiente de emisión", readonly=True, copy=False)
    g4s_internal_id = fields.Char("ID interno G4S", readonly=True, copy=False)
    g4s_type = fields.Selection(DTE_TYPES, "DTE emitido", readonly=True, copy=False)
    g4s_uuid = fields.Char("Autorización FEL G4S", copy=False, readonly=True, tracking=True, index="btree_not_null")
    g4s_series = fields.Char("Serie FEL", copy=False, readonly=True)
    g4s_number = fields.Char("Número FEL", copy=False, readonly=True)
    g4s_issuer = fields.Char("NIT emisor", readonly=True, copy=False)
    g4s_receiver = fields.Char("ID receptor", readonly=True, copy=False)
    g4s_issued_at = fields.Char("Fecha y hora de emisión", readonly=True, copy=False)
    g4s_certified_at = fields.Char("Fecha y hora de certificación", readonly=True, copy=False)
    g4s_voided_at = fields.Datetime("Anulación FEL", readonly=True, copy=False, tracking=True)
    g4s_xml = fields.Binary("XML certificado", readonly=True, copy=False, attachment=True)
    g4s_pdf = fields.Binary("PDF de G4S", readonly=True, copy=False, attachment=True)
    g4s_void_xml = fields.Binary("XML de anulación", readonly=True, copy=False, attachment=True)

    _g4s_unique_uuid = models.Constraint(
        "UNIQUE (g4s_environment, g4s_uuid)", "El DTE de G4S ya está vinculado a otra factura.",
    )

    g4s_xml_name = fields.Char(compute="_compute_g4s_filenames")
    g4s_pdf_name = fields.Char(compute="_compute_g4s_filenames")
    g4s_void_name = fields.Char(compute="_compute_g4s_filenames")

    @api.depends("g4s_uuid")
    def _compute_g4s_filenames(self):
        for move in self:
            move.g4s_xml_name = f"{move.g4s_uuid}.xml"
            move.g4s_pdf_name = f"{move.g4s_uuid}.pdf"
            move.g4s_void_name = f"Anulacion-{move.g4s_uuid}.xml"

    def _prepare_create_values(self, vals_list):
        values = super()._prepare_create_values(vals_list)
        if any(any(vals.get(key) for key in CERT_FIELDS) for vals in values):
            raise AccessError(_("Los datos de certificación los asigna G4S."))
        return values

    def write(self, vals):
        if CERT_FIELDS.intersection(vals):
            raise AccessError(_("Los datos de certificación los asigna G4S."))
        if INPUT_FIELDS.intersection(vals) and any(m.state != "draft" or m.g4s_uuid for m in self):
            raise UserError(_("Los datos FEL solo se editan en borrador."))
        if "g4s_void_reason" in vals:
            if not self.env.user.has_group("account.group_account_manager"):
                raise AccessError(_("Solo un administrador de contabilidad puede indicar el motivo de anulación."))
            if any(m.g4s_voided_at for m in self):
                raise UserError(_("El motivo de una anulación confirmada no se puede modificar."))
        if vals.get("state") == "posted" and self.env.context.get("_g4s_post") is not _POST:
            if any(m.state != "posted" and m.journal_id.g4s_dte_type and m.is_invoice() for m in self):
                raise UserError(_("Use la acción de contabilizar para certificar la factura en G4S."))
        if "state" in vals and self.env.context.get("_g4s_cancel") is not _CANCEL:
            if any(m.g4s_uuid and m.state != vals["state"] for m in self):
                raise UserError(_("Use Anular en G4S. Un DTE certificado no puede volver a borrador."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_g4s(self):
        if any(self.mapped("g4s_uuid")):
            raise UserError(_("Conserve la factura y su historial de certificación G4S."))

    def _g4s_id(self):
        # El número contable puede cambiar tras un rollback. El ID del borrador guardado no.
        db_id = self.env["ir.config_parameter"].sudo().get_param("database.uuid")
        return f"ODOO-{db_id[:8]}-{self.id}"

    def _post(self, soft=True):
        if not any(m.journal_id.g4s_dte_type and m.is_invoice() for m in self):
            return super()._post(soft=soft)
        with self.env.cr.savepoint():
            moves = self.with_context(_g4s_post=_POST)
            posted = super(AccountMove, moves)._post(soft=soft).with_context(self.env.context)
            posted._g4s_post_documents(self.env.context.get("_g4s_recover") is _RECOVER)
        return posted

    def _g4s_post_documents(self, recovering):
        jobs = []
        for move in self:
            if move.g4s_uuid:
                raise UserError(_("Esta factura ya fue certificada por G4S."))
            kind = move._g4s_type()
            if kind:
                move = move.with_company(move.company_id)
                client = move.company_id._g4s_client(move.company_id.g4s_environment)
                jobs.append((move, kind, client, move._g4s_build_xml(kind)))
        # Validar todo el lote antes de la primera llamada externa.
        for move, kind, client, xml in jobs:
            move._g4s_certify(kind, client, xml, recovering)

    def _g4s_certify(self, kind, client, xml, recovering):
        internal_id = self._g4s_id()
        issued_pdf = b""
        try:
            if recovering:
                guid = client.lookup(internal_id)
                response = client.get(guid)
            else:
                response = client.issue(xml, internal_id)
                guid = response.guid
                if not response.xml and guid:
                    issued_pdf = response.pdf
                    response = client.get(guid)
            cert = read_certificate(response, xml, guid, recovering=recovering)
        except G4SError as exc:
            raise UserError(_(
                "%(error)s\nFactura %(invoice)s · ID interno %(key)s. "
                "Si la emisión quedó pendiente de confirmar, use Recuperar de G4S en el borrador antes de reenviar.",
                error=str(exc), invoice=self.display_name, key=internal_id,
            )) from exc
        super().write({
            "g4s_internal_id": internal_id, "g4s_type": kind, "g4s_environment": self.company_id.g4s_environment,
            "g4s_uuid": cert.guid, "g4s_series": cert.series, "g4s_number": cert.number,
            "g4s_issuer": cert.issuer, "g4s_receiver": cert.receiver,
            "g4s_issued_at": cert.issued, "g4s_certified_at": cert.certified,
            "g4s_xml": base64.b64encode(response.xml),
            "g4s_pdf": base64.b64encode(response.pdf or issued_pdf) or False,
        })

    def action_g4s_recover(self):
        self.ensure_one()
        self.check_access("write")
        self.lock_for_update()
        if self.state != "draft" or self.g4s_uuid or not self._g4s_type():
            raise UserError(_("Seleccione un borrador de un diario G4S sin certificar."))
        self.with_context(_g4s_recover=_RECOVER)._post(soft=False)
        return True

    def _g4s_original_client(self):
        if not self.g4s_uuid:
            raise UserError(_("No hay un DTE certificado en esta factura."))
        client = self.company_id._g4s_client(self.g4s_environment)
        if client.nit != self.g4s_issuer:
            raise UserError(_("El NIT de la compañía difiere del NIT del emisor certificado."))
        return client

    def action_g4s_download(self):
        self.ensure_one()
        self.check_access("write")
        self.lock_for_update()
        try:
            client = self._g4s_original_client()
            response = client.get(self.g4s_uuid)
            original = base64.b64decode(self.with_context(bin_size=False, bin_size_g4s_xml=False).g4s_xml)
            if response.xml:
                read_certificate(response, original, self.g4s_uuid)
            elif not (response.guid and response.pdf):
                raise G4SError("No se pudo verificar el DTE devuelto por G4S.")
            if not response.pdf:
                # El DTE ya se verificó. Pedir únicamente su PDF, sin volver a emitir.
                response = client.get(self.g4s_uuid, pdf_only=True)
                if response.pdf and response.xml:
                    read_certificate(response, original, self.g4s_uuid)
        except G4SError as exc:
            raise UserError(str(exc)) from exc
        if not response.pdf:
            raise UserError(_(
                "G4S confirmó el XML pero no devolvió un PDF válido. "
                "Consulte con G4S la disponibilidad del PDF para el UUID %(uuid)s. "
                "La factura ya está certificada. No vuelva a emitirla.", uuid=self.g4s_uuid,
            ))
        super().write({"g4s_pdf": base64.b64encode(response.pdf)})
        return True

    def button_draft(self):
        if self.env.context.get("_g4s_cancel") is not _CANCEL and any(self.mapped("g4s_uuid")):
            raise UserError(_("Use Anular en G4S. Si necesita corregir la factura, duplíquela después de anular."))
        return super().button_draft()

    def action_g4s_void(self):
        self.ensure_one()
        self.check_access("write")
        if not self.env.user.has_group("account.group_account_manager"):
            raise AccessError(_("Solo un administrador de contabilidad puede anular un DTE."))
        self.lock_for_update()
        reason = (self.g4s_void_reason or "").strip()
        if self.state != "posted" or self.g4s_voided_at or not reason:
            raise UserError(_("Indique el motivo y seleccione un DTE contabilizado y vigente."))
        client = self._g4s_original_client()
        xml = void_xml(self.g4s_uuid, self.g4s_issuer, self.g4s_receiver, self.g4s_issued_at, reason)
        # Validar primero las restricciones contables. Un rechazo revierte la cancelación local.
        with self.env.cr.savepoint():
            self.with_context(_g4s_cancel=_CANCEL).button_cancel()
            try:
                response = client.void(xml)
                if response.xml:
                    check_void(response.xml, self.g4s_uuid)
            except G4SError as exc:
                raise UserError(str(exc)) from exc
            super().write({
                "g4s_voided_at": fields.Datetime.now(),
                "g4s_void_xml": base64.b64encode(response.xml or xml),
            })
        return True
