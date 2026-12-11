/* =====================================================================================
   02_reporting_views.sql                      STAGE 1 PROPOSAL - NOT APPLIED
   Read-only views over customer_assignments. Safe to re-run (CREATE OR ALTER).
   Open in SSMS and: SELECT * FROM dbo.<view>.
   ===================================================================================== */
SET QUOTED_IDENTIFIER ON;
GO

/* ---- helper: every non-deleted customer as one row, with the real FK columns ---- */
CREATE OR ALTER VIEW dbo.vw_all_customers AS
SELECT 'DOCTOR'   AS customer_type, d.id AS customer_id, d.code AS customer_code, d.full_name   AS customer_name,
       d.is_active, d.created_by, d.created_at, d.id AS doctor_id, CAST(NULL AS BIGINT) AS chemist_id, CAST(NULL AS BIGINT) AS stockist_id
FROM dbo.doctors d   WHERE d.is_deleted = 0
UNION ALL
SELECT 'CHEMIST',  c.id, c.code, c.shop_name,   c.is_active, c.created_by, c.created_at, NULL, c.id, NULL
FROM dbo.chemists c  WHERE c.is_deleted = 0
UNION ALL
SELECT 'STOCKIST', s.id, s.code, s.agency_name, s.is_active, s.created_by, s.created_at, NULL, NULL, s.id
FROM dbo.stockists s WHERE s.is_deleted = 0;
GO

/* ---- 1. vw_customer_assignment_details : one row per customer, CURRENT assignment ---- */
CREATE OR ALTER VIEW dbo.vw_customer_assignment_details AS
SELECT  c.customer_type,
        c.customer_id,
        c.customer_name,
        c.customer_code,
        c.is_active                          AS customer_is_active,
        a.id                                 AS assignment_id,
        a.employee_id                        AS assigned_employee_id,
        e.full_name                          AS assigned_employee,
        e.registration_code                  AS employee_registration_code,
        er.code                              AS employee_role,
        CASE WHEN er.code = 'MR' THEN m.full_name END AS employee_current_manager,   -- the MR's manager today
        a.assigned_at                        AS assignment_date,
        ab.full_name                         AS assigned_by_admin,
        a.assignment_source,
        CASE WHEN a.id IS NULL THEN 'UNASSIGNED' ELSE 'ASSIGNED' END AS current_assignment_status,
        c.created_by                         AS original_creator_id,       -- created_by is never changed
        cu.full_name                         AS original_creator
FROM dbo.vw_all_customers c
LEFT JOIN dbo.customer_assignments a
       ON a.is_active = 1
      AND ((c.customer_type = 'DOCTOR'   AND a.doctor_id   = c.customer_id)
        OR (c.customer_type = 'CHEMIST'  AND a.chemist_id  = c.customer_id)
        OR (c.customer_type = 'STOCKIST' AND a.stockist_id = c.customer_id))
LEFT JOIN dbo.users e   ON e.id  = a.employee_id
LEFT JOIN dbo.roles er  ON er.id = e.role_id
LEFT JOIN dbo.users ab  ON ab.id = a.assigned_by
LEFT JOIN dbo.users cu  ON cu.id = c.created_by
LEFT JOIN dbo.manager_mr_assignments mma
       ON mma.mr_id = a.employee_id AND mma.is_active = 1 AND mma.unassigned_at IS NULL AND mma.is_deleted = 0
LEFT JOIN dbo.users m   ON m.id = mma.manager_id;
GO

/* ---- 2. vw_customer_assignment_history : every assignment ever made, newest first ---- */
CREATE OR ALTER VIEW dbo.vw_customer_assignment_history AS
SELECT  a.id AS assignment_id,
        a.customer_type,
        COALESCE(a.doctor_id, a.chemist_id, a.stockist_id) AS customer_id,
        COALESCE(d.full_name, ch.shop_name, st.agency_name) AS customer_name,
        COALESCE(d.code, ch.code, st.code)                  AS customer_code,
        e.full_name AS employee, e.registration_code, r.code AS employee_role,
        a.assigned_at, ab.full_name AS assigned_by,
        a.unassigned_at, ub.full_name AS unassigned_by,
        CASE WHEN a.is_active = 1 THEN 'ACTIVE' ELSE 'CLOSED' END AS status,
        a.assignment_source, a.notes
FROM dbo.customer_assignments a
JOIN dbo.users e ON e.id = a.employee_id
JOIN dbo.roles r ON r.id = e.role_id
JOIN dbo.users ab ON ab.id = a.assigned_by
LEFT JOIN dbo.users ub ON ub.id = a.unassigned_by
LEFT JOIN dbo.doctors d    ON d.id  = a.doctor_id
LEFT JOIN dbo.chemists ch  ON ch.id = a.chemist_id
LEFT JOIN dbo.stockists st ON st.id = a.stockist_id;
GO

/* ---- 3. vw_employee_customer_summary : one row per MR and Manager, DIRECT assignments only ---- */
CREATE OR ALTER VIEW dbo.vw_employee_customer_summary AS
SELECT  u.id AS employee_id, u.full_name AS employee_name, u.registration_code, r.code AS role,
        SUM(CASE WHEN a.customer_type = 'DOCTOR'   THEN 1 ELSE 0 END) AS total_doctors,
        SUM(CASE WHEN a.customer_type = 'CHEMIST'  THEN 1 ELSE 0 END) AS total_chemists,
        SUM(CASE WHEN a.customer_type = 'STOCKIST' THEN 1 ELSE 0 END) AS total_stockists,
        COUNT(a.id)                                                  AS total_customers
FROM dbo.users u
JOIN dbo.roles r ON r.id = u.role_id AND r.code IN ('MR','MANAGER')
LEFT JOIN dbo.customer_assignments a ON a.employee_id = u.id AND a.is_active = 1
WHERE u.is_deleted = 0
GROUP BY u.id, u.full_name, u.registration_code, r.code;
GO

/* ---- 4. vw_manager_customer_breakdown : Manager's OWN customers vs customers of their current MRs ----
   No double counting: a customer has exactly one active assignment, so it is either direct (employee = manager)
   or via one MR. A customer is counted once per manager even if data ever had two active links (DISTINCT). */
CREATE OR ALTER VIEW dbo.vw_manager_customer_breakdown AS
WITH team AS (       -- current (manager, mr) pairs, closed links excluded
    SELECT DISTINCT manager_id, mr_id
    FROM dbo.manager_mr_assignments
    WHERE is_active = 1 AND unassigned_at IS NULL AND is_deleted = 0
),
pairs AS (           -- (manager, source, customer) - direct and through-MR
    SELECT a.employee_id AS manager_id, 'DIRECT' AS src, a.id AS assignment_id, a.customer_type
    FROM dbo.customer_assignments a
    JOIN dbo.users m ON m.id = a.employee_id JOIN dbo.roles r ON r.id = m.role_id AND r.code = 'MANAGER'
    WHERE a.is_active = 1
    UNION ALL
    SELECT t.manager_id, 'VIA_MR', a.id, a.customer_type
    FROM team t JOIN dbo.customer_assignments a ON a.employee_id = t.mr_id AND a.is_active = 1
)
SELECT  u.id AS manager_id, u.full_name AS manager_name, u.registration_code,
        SUM(CASE WHEN p.src='DIRECT' AND p.customer_type='DOCTOR'   THEN 1 ELSE 0 END) AS direct_doctors,
        SUM(CASE WHEN p.src='DIRECT' AND p.customer_type='CHEMIST'  THEN 1 ELSE 0 END) AS direct_chemists,
        SUM(CASE WHEN p.src='DIRECT' AND p.customer_type='STOCKIST' THEN 1 ELSE 0 END) AS direct_stockists,
        SUM(CASE WHEN p.src='DIRECT' THEN 1 ELSE 0 END)                                AS direct_total,
        SUM(CASE WHEN p.src='VIA_MR' AND p.customer_type='DOCTOR'   THEN 1 ELSE 0 END) AS via_mr_doctors,
        SUM(CASE WHEN p.src='VIA_MR' AND p.customer_type='CHEMIST'  THEN 1 ELSE 0 END) AS via_mr_chemists,
        SUM(CASE WHEN p.src='VIA_MR' AND p.customer_type='STOCKIST' THEN 1 ELSE 0 END) AS via_mr_stockists,
        SUM(CASE WHEN p.src='VIA_MR' THEN 1 ELSE 0 END)                                AS via_mr_total,
        COUNT(DISTINCT p.assignment_id)                                                AS grand_total_distinct
FROM dbo.users u
JOIN dbo.roles r ON r.id = u.role_id AND r.code = 'MANAGER'
LEFT JOIN pairs p ON p.manager_id = u.id
WHERE u.is_deleted = 0
GROUP BY u.id, u.full_name, u.registration_code;
GO

/* ---- 5. vw_unassigned_customer_review : worklist for the Admin (existing ~260 customers) ---- */
CREATE OR ALTER VIEW dbo.vw_unassigned_customer_review AS
SELECT  d.customer_type, d.customer_id, d.customer_code, d.customer_name, d.customer_is_active,
        d.original_creator, d.original_creator_id,
        v.visit_count, v.last_visit_date, v.distinct_visitors,
        CASE WHEN d.original_creator_id IS NULL THEN 'SEED/IMPORT (no creator)'
             WHEN cr.code = 'ADMIN' OR cr.code = 'ERP ADMIN' THEN 'CREATED BY ADMIN'
             ELSE 'CREATED BY ' + cr.code END AS origin,
        d.original_creator_id AS suggested_employee_id      -- only meaningful when creator is a live MR/MANAGER
FROM dbo.vw_customer_assignment_details d
LEFT JOIN dbo.users cu ON cu.id = d.original_creator_id
LEFT JOIN dbo.roles cr ON cr.id = cu.role_id
OUTER APPLY (
    SELECT COUNT(*) AS visit_count, MAX(x.dcr_date) AS last_visit_date, COUNT(DISTINCT x.user_id) AS distinct_visitors
    FROM dbo.dcr_visits x
    WHERE x.deleted_at IS NULL
      AND ((d.customer_type='DOCTOR'   AND x.doctor_id   = d.customer_id)
        OR (d.customer_type='CHEMIST'  AND x.chemist_id  = d.customer_id)
        OR (d.customer_type='STOCKIST' AND x.stockist_id = d.customer_id))
) v
WHERE d.current_assignment_status = 'UNASSIGNED';
GO
