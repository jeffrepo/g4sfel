import re
from uuid import UUID

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..services.g4s import ENDPOINTS, Client, G4SError, service_url


ENVIRONMENTS = [("test", "Pruebas"), ("prod", "Producción")]
DTE_TYPES = [
    ("FACT", "FACT · Factura"),
    ("FCAM", "FCAM · Factura cambiaria"),
    ("FPEQ", "FPEQ · Factura de pequeño contribuyente"),
    ("FCAP", "FCAP · Factura cambiaria de pequeño contribuyente"),
    ("FESP", "FESP · Factura especial de compra"),
    ("NCRE", "NCRE · Nota de crédito"),
    ("NDEB", "NDEB · Nota de débito"),
    ("NABN", "NABN · Nota de abono"),
    ("RDON", "RDON · Recibo de donación"),
    ("RECI", "RECI · Recibo"),
]


def nit(value):
    return re.sub(r"[\s/-]", "", value or "").upper().removeprefix("GT")


class Company(models.Model):
    _inherit = "res.company"

    g4s_environment = fields.Selection(ENVIRONMENTS, "Ambiente G4S", default="test", required=True)
    g4s_request_pdf = fields.Boolean(
        "Solicitar PDF al certificar", default=True, groups="base.group_system",
        help="Usa POST_DOCUMENT_SAT_PDF para pedir el XML y el PDF juntos. "
             "Desactive esta opción si G4S indica que su cuenta solo admite POST_DOCUMENT_SAT.",
    )
    g4s_test_url = fields.Char(
        "URL de pruebas", groups="base.group_system", default=ENDPOINTS["test"], required=True,
    )
    g4s_test_requestor = fields.Char("Requestor de pruebas", groups="base.group_system", copy=False)
    g4s_test_username = fields.Char("Usuario de pruebas", groups="base.group_system", default="ADMINISTRADOR")
    g4s_prod_url = fields.Char(
        "URL de producción", groups="base.group_system", default=ENDPOINTS["prod"], required=True,
    )
    g4s_prod_requestor = fields.Char("Requestor de producción", groups="base.group_system", copy=False)
    g4s_prod_username = fields.Char("Usuario de producción", groups="base.group_system", default="ADMINISTRADOR")
    g4s_exporter_code = fields.Char("Código de exportador", size=17)
    g4s_phrase_ids = fields.Many2many(
        "g4sfel.phrase", string="Frases predeterminadas", check_company=True,
    )

    @api.constrains("g4s_phrase_ids")
    def _check_g4s_phrase_company(self):
        self._check_company(["g4s_phrase_ids"])

    @api.constrains("g4s_test_url", "g4s_prod_url")
    def _check_g4s_urls(self):
        for company in self.sudo():
            try:
                test_url = service_url("test", company.g4s_test_url)
                prod_url = service_url("prod", company.g4s_prod_url)
            except G4SError as exc:
                raise ValidationError(str(exc)) from exc
            if test_url.lower() == prod_url.lower():
                raise ValidationError(_("Use distintas URL para pruebas y producción de G4S."))

    def _g4s_client(self, environment):
        self.ensure_one()
        if environment not in dict(ENVIRONMENTS):
            raise UserError(_("Seleccione el ambiente de G4S."))
        if environment == "prod" and self.env["ir.config_parameter"].sudo().get_param("database.is_neutralized"):
            raise UserError(_("G4S producción está deshabilitado en una base neutralizada."))
        entity = nit(self.vat)
        if not re.fullmatch(r"[1-9][0-9]{0,11}[0-9K]", entity):
            raise UserError(_("Configure el NIT del emisor en la compañía."))
        company = self.sudo()
        requestor = (company[f"g4s_{environment}_requestor"] or "").strip()
        username = (company[f"g4s_{environment}_username"] or "").strip()
        try:
            if not username or not UUID(requestor).int:
                raise ValueError
        except ValueError:
            raise UserError(_("Revise el Requestor (GUID) y el usuario de G4S en la compañía.")) from None
        try:
            return Client(
                environment, entity, requestor, username,
                url=company[f"g4s_{environment}_url"], request_pdf=company.g4s_request_pdf,
            )
        except G4SError as exc:
            raise UserError(str(exc)) from exc


class Journal(models.Model):
    _inherit = "account.journal"

    g4s_dte_type = fields.Selection(
        DTE_TYPES, "Tipo de DTE", copy=False,
        help="Déjelo vacío para desactivar G4S en el diario. Las rectificativas de venta generan NCRE, salvo NABN.",
    )
    g4s_establishment = fields.Integer("Código de establecimiento", default=1)
    g4s_trade_name = fields.Char("Nombre comercial")
    g4s_address_id = fields.Many2one("res.partner", "Dirección del establecimiento", check_company=True)
    g4s_export = fields.Boolean("Factura de exportación")
    g4s_phrase_ids = fields.Many2many(
        "g4sfel.phrase", string="Frases del diario", check_company=True,
        help="Si selecciona frases aquí, sustituyen las predeterminadas de la compañía.",
    )

    @api.constrains("g4s_dte_type", "g4s_establishment", "type", "g4s_export")
    def _check_g4s_journal(self):
        for journal in self.filtered("g4s_dte_type"):
            expected = "purchase" if journal.g4s_dte_type == "FESP" else "sale"
            if journal.type != expected:
                raise ValidationError(_("Use un diario de compras para FESP y de ventas para los demás DTE."))
            if not 1 <= journal.g4s_establishment <= 9999:
                raise ValidationError(_("El establecimiento debe estar entre 1 y 9999."))
            if journal.g4s_export and journal.g4s_dte_type not in ("FACT", "FCAM", "NCRE", "NDEB"):
                raise ValidationError(_("La exportación requiere FACT, FCAM, NCRE o NDEB."))


class Phrase(models.Model):
    _name = "g4sfel.phrase"
    _description = "Frase FEL G4S"
    _order = "kind, scenario, id"

    name = fields.Char("Descripción", required=True)
    kind = fields.Integer("Tipo de frase", required=True)
    scenario = fields.Integer("Código de escenario", required=True)
    requires_resolution = fields.Boolean(compute="_compute_resolution_requirements")
    requires_resolution_date = fields.Boolean(compute="_compute_resolution_requirements")
    resolution = fields.Char(
        "Número de resolución", help="Número asignado por la SAT, de 4 a 50 caracteres.",
    )
    resolution_date = fields.Date("Fecha de resolución")
    active = fields.Boolean("Activa", default=True)
    company_id = fields.Many2one(
        "res.company", "Compañía", required=True, default=lambda self: self.env.company, index=True,
    )

    _codes = models.Constraint(
        "CHECK (kind BETWEEN 1 AND 12 AND scenario BETWEEN 1 AND 99)",
        "El tipo debe estar entre 1 y 12 y el escenario entre 1 y 99.",
    )
    _unique_code = models.Constraint(
        "UNIQUE (company_id, kind, scenario)",
        "Ya existe una frase con ese tipo y escenario en la compañía.",
    )

    @api.depends("kind", "scenario", "name")
    def _compute_display_name(self):
        for phrase in self:
            phrase.display_name = f"{phrase.kind}/{phrase.scenario} · {phrase.name or ''}"

    @api.depends("kind", "scenario")
    def _compute_resolution_requirements(self):
        # Catálogo de frases SAT 0.6.0: contieneResolucion y contieneFechaResolucion.
        for phrase in self:
            code = (phrase.kind, phrase.scenario)
            phrase.requires_resolution = code in {(1, 3), (7, 1), (7, 2)}
            phrase.requires_resolution_date = code == (1, 3)

    @api.onchange("kind", "scenario")
    def _onchange_resolution_requirements(self):
        if not self.requires_resolution:
            self.resolution = False
        if not self.requires_resolution_date:
            self.resolution_date = False

    def _resolution_attributes(self):
        self.ensure_one()
        # Las frases de versiones anteriores pueden tener datos que no les corresponden.
        if not self.requires_resolution:
            return {}
        number = " ".join((self.resolution or "").split())
        if not 4 <= len(number) <= 50:
            raise ValidationError(_(
                "La frase %(phrase)s requiere un número de resolución de la SAT de 4 a 50 caracteres.",
                phrase=self.display_name,
            ))
        attrs = {"NumeroResolucion": number}
        if self.requires_resolution_date:
            if not self.resolution_date:
                raise ValidationError(_(
                    "Complete la fecha de resolución de la frase %(phrase)s.", phrase=self.display_name,
                ))
            attrs["FechaResolucion"] = fields.Date.to_string(self.resolution_date)
        return attrs

    @api.constrains("kind", "scenario", "resolution", "resolution_date")
    def _check_resolution(self):
        for phrase in self:
            phrase._resolution_attributes()

    def _check_in_use(self):
        for model in ("account.move", "account.journal", "res.company"):
            if self.env[model].sudo().with_context(active_test=False).search_count(
                [("g4s_phrase_ids", "in", self.ids)], limit=1,
            ):
                raise UserError(_("La frase está en uso. Archívela o cree otra con los nuevos datos."))

    def write(self, vals):
        if {"kind", "scenario", "company_id", "resolution", "resolution_date"} & vals.keys():
            self.check_access("write")
            self._check_in_use()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_used(self):
        self._check_in_use()
