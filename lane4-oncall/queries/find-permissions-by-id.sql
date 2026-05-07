-- name: find-permissions-by-id
-- description: 직원 ID 의 PARTNER 권한 매핑 (회사/역할/부서/개인 grant 까지 펼쳐서)
-- params: employee_id (int, required), project_type (string, default 'PARTNER')
-- pii_columns: employee_name

SELECT
    e.id AS employee_id,
    e.name AS employee_name,
    e.company_code,
    e.role,
    d.id AS department_id,
    d.name AS department_name,
    gp.id AS grant_permission_id,
    gp.grant_type,
    gp.company_code AS gp_company_code,
    gp.role AS gp_role,
    gp.department_id AS gp_department_id,
    gp.employee_id AS gp_employee_id,
    p.id AS permission_id,
    p.name AS permission_name,
    p.project_type,
    p.parent_id,
    pp.id AS parent_permission_id,
    pp.name AS parent_permission_name
FROM EMPLOYEE e
         LEFT JOIN DEPARTMENT d
                   ON e.department_id = d.id
         LEFT JOIN GRANT_PERMISSION gp
                   ON (
                       (gp.grant_type = 'COMPANY'    AND e.company_code = gp.company_code)
                           OR (gp.grant_type = 'ROLE'       AND e.company_code = gp.company_code AND e.role = gp.role)
                           OR (gp.grant_type = 'DEPARTMENT' AND d.id = gp.department_id)
                           OR (gp.grant_type = 'INDIVIDUAL' AND e.id = gp.employee_id)
                       )
         LEFT JOIN PERMISSION p
                   ON gp.permission_id = p.id
         LEFT JOIN PERMISSION pp
                   ON p.parent_id = pp.id
WHERE e.id = :employee_id
  AND p.project_type = :project_type
LIMIT 500;
