BEGIN;
ALTER TABLE purchase_request_lines DROP CONSTRAINT IF EXISTS purchase_request_lines_request_id_product_id_location_id_su_key;
ALTER TABLE purchase_request_lines DROP CONSTRAINT IF EXISTS purchase_request_lines_req_prod_loc_opt_sup_key;
ALTER TABLE purchase_request_lines DROP CONSTRAINT IF EXISTS uq_pr_lines_option;
ALTER TABLE purchase_request_lines
  ADD CONSTRAINT uq_pr_lines_option UNIQUE (request_id, product_id, location_id, option_type, supplier_id);
COMMIT;
