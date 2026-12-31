# G4S FEL Guatemala para Odoo 19

El módulo `g4sfel` certifica documentos tributarios electrónicos al contabilizar en un diario habilitado. Envía el XML nativo de la SAT al servicio SOAP de G4S Documenta y solicita el PDF en la misma operación con `POST_DOCUMENT_SAT_PDF`. G4S firma por el emisor y por el certificador.

El módulo es independiente de Infile. Se instala desde la raíz de este repositorio, con el mismo esquema de carpetas que [infilefel 19.0](https://github.com/jeffrepo/infilefel/tree/19.0).

## Instalación y configuración

1. Clone la rama `19.0` en una carpeta llamada `g4sfel` dentro de su ruta de módulos. Odoo debe encontrar `g4sfel/__manifest__.py`.
2. Actualice la lista de aplicaciones, quite el filtro de aplicaciones e instale **G4S FEL Guatemala**. Depende de `account` y `account_debit_note`. Usa `requests` y `lxml` del entorno de Odoo.
3. En **Ajustes → Usuarios y compañías → Compañías → FEL G4S**, un administrador de ajustes selecciona **Pruebas**, verifica la **URL de pruebas** y registra el **Requestor** (GUID) y el **Usuario** proporcionados por G4S. Use el NIT del emisor autorizado para ese ambiente en la ficha de la compañía. G4S recibe ese NIT sin guion en `Entity` y el mismo GUID en `Requestor` y `User`. La contraseña de acceso al portal web no se usa en la conexión SOAP.
4. En **Contabilidad → Configuración → Frases FEL G4S**, cree las combinaciones de tipo y escenario que correspondan. Puede seleccionar frases predeterminadas en la compañía. Las frases elegidas en el diario reemplazan esas predeterminadas. La factura agrega sus etiquetas sin repetirlas.
5. En **Contabilidad → Configuración → Diarios → FEL G4S**, seleccione el tipo de DTE, el código de establecimiento y el nombre comercial. La dirección del establecimiento se toma del contacto elegido o de la compañía y requiere calle, código postal numérico, municipio y departamento.
6. Guarde un borrador y revise la pestaña **FEL G4S** antes de contabilizar. Un diario sin tipo de DTE conserva el comportamiento normal de Odoo. Habilite un solo certificador por diario para evitar envíos duplicados.

## URL del servicio y cambio de ambiente

Cada compañía conserva una URL, un usuario y un Requestor por ambiente. El selector **Ambiente G4S** muestra los campos correspondientes en **Acceso al servicio**. El ambiente inicial es **Pruebas**. Al actualizar el módulo con `-u g4sfel`, las compañías existentes reciben las URL predeterminadas y conservan su ambiente y credenciales.

| Ambiente | URL predeterminada del servicio SOAP |
| --- | --- |
| Pruebas | `https://pruebasfel.g4sdocumenta.com/webservicefront/factwsfront.asmx` |
| Producción | `https://fel.g4sdocumenta.com/webservicefront/factwsfront.asmx` |

Use la dirección HTTPS del servicio en un subdominio de `g4sdocumenta.com`. Si la dirección proporcionada termina en `.asmx?WSDL`, el módulo retira `?WSDL` al enviar la transacción. Se rechazan la página de acceso al portal, los servidores predeterminados del ambiente opuesto y el uso de la misma URL en ambos ambientes.

Antes de emitir en producción, confirme los datos de producción con G4S. Seleccione **Producción**, revise la URL, complete el usuario y el Requestor de ese ambiente y guarde. Una vez configurados ambos, basta con cambiar **Ambiente G4S** y guardar. Las consultas y anulaciones de documentos certificados usan el ambiente de emisión. Para recuperar un borrador tras una interrupción, conserve el ambiente en que se intentó emitir.

Solo el grupo de ajustes puede editar las URL y credenciales. El Requestor se muestra enmascarado y se almacena en la base de datos. Proteja también las copias de seguridad. La neutralización de Odoo elimina las credenciales de producción y selecciona pruebas.

## Frases y resoluciones

Para probar una factura **FACT** de un emisor sujeto a pagos trimestrales del ISR, cree la frase **Sujeto a pagos trimestrales ISR**, tipo **1**, escenario **1**. Deje vacíos el número y la fecha de resolución. Seleccione la frase en **Contabilidad → Configuración → Diarios → FEL G4S → Frases del diario**. Confirme el régimen del NIT de pruebas con G4S antes de elegir el escenario.

El [catálogo de frases de la SAT](https://github.com/notificacioneselectfel/Catalogo-FEL/blob/main/Catalogos/CatalogoFrases-0.6.0.json) determina los campos que se muestran y se envían al certificador.

| Tipo y escenario | Número de resolución | Fecha de resolución |
| --- | --- | --- |
| 1/1 · Pagos trimestrales, 1/2 · Retención definitiva y 1/4 · Exento | Se omite | Se omite |
| 1/3 · Pago directo | Obligatorio | Obligatoria |
| 7/1 y 7/2 · Regímenes electrónicos | Obligatorio | Se omite |
| Demás frases del catálogo | Se omite | Se omite |

Cuando corresponde, el número debe tener de 4 a 50 caracteres según el [esquema del DTE](https://github.com/notificacioneselectfel/Catalogo-FEL/blob/main/XSD/GT_Documento-0.2.1.xsd#L365-L386). Use el número asignado por la SAT. A partir de la versión `19.0.1.1.1`, si la frase 1/1 ya tenía esos datos guardados, se omiten en el XML sin borrar la configuración ni modificar documentos certificados.

## Documentos

| Tipo | Uso en Odoo |
| --- | --- |
| FACT | Factura de cliente con IVA del 12 %, exenta o con ambos tipos de línea. |
| FCAM | Factura cambiaria. Genera los abonos con importes y fechas del plazo de pago de Odoo. |
| FPEQ y FCAP | Factura de pequeño contribuyente, sin IVA. FCAP incluye los abonos. |
| FESP | Factura de proveedor en diario de compras. Requiere IVA del 12 %, retención de IVA del −12 % y retención de ISR del −5 % o −7 % en cada línea. Usa los importes de los impuestos configurados en Odoo. |
| NCRE y NDEB | Notas de crédito y débito. Se toma la factura de origen del flujo de Odoo o se selecciona manualmente. Debe estar contabilizada y certificada por este módulo en la misma compañía, ambiente y moneda, con el mismo receptor. |
| NABN | Nota de abono en una rectificativa de venta, sin IVA. |
| RDON y RECI | Recibo de donación y recibo de venta sin IVA. |

Las rectificativas de venta se emiten como NCRE, excepto en un diario NABN. Las notas de débito generadas desde una factura usan NDEB. Para las notas se puede indicar el motivo del ajuste.

- Se usa el NIT del contacto comercial. Si falta, se usa CF. Como control de entrada, con compañía en GTQ el módulo exige identificación a partir de Q 2,500. Para CUI o documento extranjero, seleccione el tipo y escriba el número en la factura.
- Las líneas sin impuesto o con tarifa cero usan el código IVA 2 en documentos con desglose. El IVA del 12 % usa el código 1. El módulo admite precios con IVA incluido o excluido, descuentos porcentuales y cantidades positivas. Verifica el total en la moneda de la factura.
- En exportación, configure el diario, use líneas exentas e indique el documento extranjero. El consignatario se toma del contacto elegido, de la dirección de entrega o del cliente. Requiere calle y país. Puede indicar el nombre exacto del país según la SAT. Si lo deja vacío, se usa la traducción al español instalada, con preferencia por `es_GT`. Se incluyen el Incoterm de Odoo y el código de exportador cuando están configurados.
- La cobertura no incluye firma local `POST_DOCUMENT_EMISOR`, contingencia, impuestos sectoriales, adendas personalizadas ni emisión directa desde el punto de venta. Los impuestos incompatibles impiden el envío.

## PDF de G4S

Desde la versión `19.0.1.2.0`, **Solicitar PDF al certificar** queda activado al instalar o actualizar el módulo (`-u g4sfel`). Revise la opción en **Ajustes → Usuarios y compañías → Compañías → FEL G4S → Emisión**. Se aplica a las nuevas emisiones de esa compañía en ambos ambientes.

- Con la opción activa, el módulo envía `SYSTEM_REQUEST` con `Data1=POST_DOCUMENT_SAT_PDF`. Si G4S entrega el PDF, queda junto al XML certificado en **Factura → FEL G4S → Documentos → PDF de G4S**.
- Si G4S indica que su cuenta solo admite `POST_DOCUMENT_SAT`, desactive la opción. El módulo conserva el mismo ID interno y nunca reintenta la emisión automáticamente con el otro comando.
- Para una factura ya certificada sin PDF, use **Consultar PDF en G4S** en la misma pestaña. El módulo consulta `GET_DOCUMENT` con el UUID y el ambiente originales. Pide `XML PDF` y, si recibe el XML correcto sin un PDF válido, vuelve a consultar solo `PDF`. La consulta conserva el XML y la autorización originales. Si sigue faltando el archivo, facilite el UUID a G4S para que verifiquen su disponibilidad. No vuelva a emitir la factura.

Desde la versión `19.0.1.2.1` el módulo también reconoce el PDF en `ResponseData3` cuando G4S devuelve el XML en `ResponseData1` y deja vacío `ResponseData2`. Si una factura quedó sin PDF por este motivo, actualice el módulo y pulse **Consultar PDF en G4S** en esa factura. Puede conservar la URL terminada en `.asmx`.

El reporte estándar de Odoo incorpora los datos de certificación y marca las pruebas y anulaciones. Para la representación del proveedor descargue **PDF de G4S**.

## Consulta, recuperación y anulación

El resultado queda en **FEL G4S** con ambiente, identificador interno, UUID, serie, número, fechas y XML certificado.

Si se interrumpe la emisión o G4S informa un ID duplicado, conserve el borrador original, su fecha y su configuración. Use **Recuperar de G4S** antes de reenviar. La acción busca el ID interno mediante `LOOKUP_ISSUED_INTERNAL_ID`, obtiene el XML por UUID y contrasta los datos con el borrador antes de contabilizar. No emite un nuevo DTE. El ID deriva de la base de datos y del registro guardado. Duplicar la factura crea otro ID.

La emisión es síncrona. El módulo valida el lote antes del primer envío. Si una respuesta posterior falla, Odoo puede revertir la contabilización de todo el lote aunque G4S haya certificado documentos anteriores. Revise y recupere cada borrador afectado por separado.

Un administrador de contabilidad puede indicar el **Motivo de anulación** y confirmar **Anular en G4S**. Se utiliza `VOID_DOCUMENT` con el UUID, emisor, receptor y fecha originales. Un rechazo revierte la cancelación contable. Si se pierde la respuesta, confirme el estado directamente con G4S antes de reintentar. Se conserva el XML devuelto o, si el servicio confirma sin XML, la solicitud enviada. Los documentos certificados se conservan y no pueden volver a borrador.

## Pruebas

En una base de pruebas con la localización de Guatemala instalada, ejecute

```bash
odoo-bin -d base_pruebas -i l10n_gt,g4sfel --test-tags /g4sfel --stop-after-init
```

Para un módulo ya instalado use `-u g4sfel`. Las pruebas simulan el transporte HTTP y no requieren credenciales. Cubren las URL por ambiente, el cambio de ambiente, emisión con y sin PDF, consulta de PDF por UUID, impuestos, complementos, rechazos, recuperación, permisos, documentos futuros, anulación y el reporte de factura.

Para validar también la estructura de los XML, defina `G4SFEL_XSD_DIR` con la ruta absoluta de la carpeta [XSD del catálogo FEL de la SAT](https://github.com/notificacioneselectfel/Catalogo-FEL/tree/main/XSD). El validador de pruebas importa los complementos y el esquema de firma local. Para el XML previo a la firma, excluye los nodos de firma y normaliza las anclas de expresiones regulares que libxml2 interpreta como caracteres literales. Los ajustes se hacen en memoria. La exportación incluye `PaisConsignatario` y la solicitud de anulación se genera antes de la certificación.

Antes de activar producción, pruebe emisión, consulta del PDF, recuperación y anulación con el NIT y las credenciales de pruebas asignadas por G4S. La aceptación del XML, las frases y los regímenes aplicables a cada emisor deben confirmarse con el proveedor.
