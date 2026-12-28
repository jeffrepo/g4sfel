-- No conservar las credenciales de producción al neutralizar una copia de la base.
UPDATE res_company
   SET g4s_prod_requestor = NULL,
       g4s_prod_username = NULL,
       g4s_environment = 'test';
