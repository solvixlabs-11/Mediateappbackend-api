/*
===============================================================================
  MEDIATE MR - SQL SERVER READ-ONLY DATABASE CLEANUP PREVIEW SCRIPT
  File:    database/cleanup/01_database_cleanup_preview.sql
  Target:  mediate_mr_db (SQL Server)
  Safety:  100% READ-ONLY. Executes NO DELETE, UPDATE, TRUNCATE, DROP, or ALTER.
===============================================================================
*/

SET NOCOUNT ON;
GO

PRINT '===============================================================================';
PRINT '1. DATABASE IDENTIFICATION & STORAGE OVERVIEW';
PRINT '===============================================================================';
SELECT
    DB_NAME() AS current_database,
    @@SERVERNAME AS server_instance,
    CAST(SUM(size) * 8.0 / 1024 AS DECIMAL(12, 2)) AS total_size_mb
FROM sys.database_files;

SELECT COUNT(*) AS total_user_tables
FROM sys.tables
WHERE is_ms_shipped = 0;

PRINT '===============================================================================';
PRINT '2. ALL EXISTING TABLES & ROW COUNTS';
PRINT '===============================================================================';
SELECT
    s.name AS schema_name,
    t.name AS table_name,
    SUM(p.rows) AS row_count
FROM sys.tables t
INNER JOIN sys.schemas s ON t.schema_id = s.schema_id
INNER JOIN sys.partitions p ON t.object_id = p.object_id AND p.index_id IN (0, 1)
WHERE t.is_ms_shipped = 0
GROUP BY s.name, t.name
ORDER BY s.name, t.name;

PRINT '===============================================================================';
PRINT '3. CLEANUP CANDIDATE SUMMARY (EXACT ROW COUNTS)';
PRINT '===============================================================================';
SELECT 'dbo.report_definitions (obsolete keys)' AS candidate_group, COUNT(*) AS would_delete_rows
FROM dbo.report_definitions
WHERE [key] IN (
    'expense_statement',
    'order_register',
    'sample_balance',
    'product_comparison',
    'chemist_wise_sales',
    'stockist_wise_sales',
    'primary_sales',
    'monthly_business',
    'target_vs_achievement',
    'collection_report',
    'credit_note_report',
    'outstanding_report',
    'pp_and_ivset',
    'steriport_and_ffs'
)
UNION ALL
SELECT 'dbo.app_settings (obsolete keys)', COUNT(*)
FROM dbo.app_settings
WHERE [key] IN ('expense.limit_enforcement')
UNION ALL
SELECT 'dbo.master_items (obsolete types)', COUNT(*)
FROM dbo.master_items
WHERE type IN ('ENTRY_CONFIG', 'APPLICATION_SETTING', 'HOSPITAL_CATEGORY', 'ISSUE_TYPE', 'PRODUCT_GALLERY', 'UNIT')
UNION ALL
SELECT 'dbo.master_items (obsolete GENERAL_SETTING codes)', COUNT(*)
FROM dbo.master_items
WHERE type = 'GENERAL_SETTING'
  AND code IN (
      'chemist_sales.nrv_formula',
      'reimbursement.cutoff_day_next_month',
      'sample_issue.show_total_value',
      'reimbursement.allow_edit_distance',
      'reimbursement.allow_edit_allowance'
  )
UNION ALL
SELECT 'dbo.role_permissions (for obsolete permissions)', COUNT(*)
FROM dbo.role_permissions rp
INNER JOIN dbo.permissions p ON p.id = rp.permission_id
WHERE p.code IN ('expense_limits:read', 'expense_limits:write', 'orders:read', 'orders:write')
UNION ALL
SELECT 'dbo.permissions (obsolete permission codes)', COUNT(*)
FROM dbo.permissions
WHERE code IN ('expense_limits:read', 'expense_limits:write', 'orders:read', 'orders:write');

PRINT '===============================================================================';
PRINT '4. OBSOLETE REPORT DEFINITIONS DETAIL (14 EXPECTED)';
PRINT '===============================================================================';
SELECT id, [key], name, [group], status
FROM dbo.report_definitions
WHERE [key] IN (
    'expense_statement',
    'order_register',
    'sample_balance',
    'product_comparison',
    'chemist_wise_sales',
    'stockist_wise_sales',
    'primary_sales',
    'monthly_business',
    'target_vs_achievement',
    'collection_report',
    'credit_note_report',
    'outstanding_report',
    'pp_and_ivset',
    'steriport_and_ffs'
)
ORDER BY id;

PRINT '===============================================================================';
PRINT '5. OBSOLETE APP SETTINGS & MASTER ITEMS DETAIL';
PRINT '===============================================================================';
SELECT id, [group], [key], value, value_type
FROM dbo.app_settings
WHERE [key] IN ('expense.limit_enforcement')
ORDER BY id;

SELECT id, type, code, name, description
FROM dbo.master_items
WHERE type IN ('ENTRY_CONFIG', 'APPLICATION_SETTING', 'HOSPITAL_CATEGORY', 'ISSUE_TYPE', 'PRODUCT_GALLERY', 'UNIT')
   OR (
       type = 'GENERAL_SETTING'
       AND code IN (
           'chemist_sales.nrv_formula',
           'reimbursement.cutoff_day_next_month',
           'sample_issue.show_total_value',
           'reimbursement.allow_edit_distance',
           'reimbursement.allow_edit_allowance'
       )
   )
ORDER BY type, id;

PRINT '===============================================================================';
PRINT '6. OBSOLETE PERMISSIONS & ROLE PERMISSIONS DETAIL';
PRINT '===============================================================================';
SELECT p.id AS permission_id, p.code, p.module, r.code AS role_code, rp.id AS role_permission_id
FROM dbo.permissions p
LEFT JOIN dbo.role_permissions rp ON rp.permission_id = p.id
LEFT JOIN dbo.roles r ON r.id = rp.role_id
WHERE p.code IN ('expense_limits:read', 'expense_limits:write', 'orders:read', 'orders:write')
ORDER BY p.code, r.code;

PRINT '===============================================================================';
PRINT '7. EXCLUSIVE UNUSED TABLES & FOREIGN KEY DEPENDENCIES';
PRINT '===============================================================================';
SELECT 'dbo.expense_payouts' AS table_name, COUNT(*) AS existing_rows FROM dbo.expense_payouts
UNION ALL SELECT 'dbo.expense_limits', COUNT(*) FROM dbo.expense_limits
UNION ALL SELECT 'dbo.financial_years', COUNT(*) FROM dbo.financial_years
UNION ALL SELECT 'dbo.mobile_registrations', COUNT(*) FROM dbo.mobile_registrations
UNION ALL SELECT 'dbo.order_items', COUNT(*) FROM dbo.order_items
UNION ALL SELECT 'dbo.orders', COUNT(*) FROM dbo.orders
UNION ALL SELECT 'dbo.product_visual_aids', COUNT(*) FROM dbo.product_visual_aids
UNION ALL SELECT 'dbo.sample_allocations', COUNT(*) FROM dbo.sample_allocations
UNION ALL SELECT 'dbo.sample_inwards', COUNT(*) FROM dbo.sample_inwards
UNION ALL SELECT 'dbo.sample_issues', COUNT(*) FROM dbo.sample_issues
UNION ALL SELECT 'dbo.sample_ledgers', COUNT(*) FROM dbo.sample_ledgers
UNION ALL SELECT 'dbo.sample_stocks', COUNT(*) FROM dbo.sample_stocks
UNION ALL SELECT 'dbo.products', COUNT(*) FROM dbo.products
UNION ALL SELECT 'dbo.targets', COUNT(*) FROM dbo.targets;

SELECT
    fk.name AS fk_name,
    ps.name + '.' + pt.name AS parent_table,
    pc.name AS parent_column,
    rs.name + '.' + rt.name AS referenced_table,
    fk.delete_referential_action_desc AS on_delete
FROM sys.foreign_keys fk
INNER JOIN sys.foreign_key_columns fkc ON fk.object_id = fkc.constraint_object_id
INNER JOIN sys.tables pt ON fkc.parent_object_id = pt.object_id
INNER JOIN sys.schemas ps ON pt.schema_id = ps.schema_id
INNER JOIN sys.columns pc ON fkc.parent_object_id = pc.object_id AND fkc.parent_column_id = pc.column_id
INNER JOIN sys.tables rt ON fkc.referenced_object_id = rt.object_id
INNER JOIN sys.schemas rs ON rt.schema_id = rs.schema_id
WHERE rt.name IN (
    'expense_payouts', 'expense_limits', 'financial_years', 'mobile_registrations',
    'order_items', 'orders', 'product_visual_aids', 'sample_allocations',
    'sample_inwards', 'sample_issues', 'sample_ledgers', 'sample_stocks',
    'products', 'targets'
)
ORDER BY referenced_table, parent_table;

PRINT '===============================================================================';
PRINT '8. PRESERVED SHARED DATA & ORPHAN / INTEGRITY CHECKS';
PRINT '===============================================================================';
SELECT 'dbo.expenses (preserved)' AS preserved_object, COUNT(*) AS row_count FROM dbo.expenses
UNION ALL
SELECT 'dbo.master_items [FINANCIAL_YEAR] (preserved)', COUNT(*) FROM dbo.master_items WHERE type = 'FINANCIAL_YEAR'
UNION ALL
SELECT 'dbo.master_items [EXPENSE_TYPE] (preserved)', COUNT(*) FROM dbo.master_items WHERE type = 'EXPENSE_TYPE'
UNION ALL
SELECT 'dbo.approval_requests [EXPENSE] (preserved)', COUNT(*) FROM dbo.approval_requests WHERE entity_type = 'EXPENSE'
UNION ALL
SELECT 'dbo.approval_requests [LEAVE/TOUR] (preserved)', COUNT(*) FROM dbo.approval_requests WHERE entity_type IN ('LEAVE', 'TOUR')
UNION ALL
SELECT 'dbo.dcr_product_details (preserved)', COUNT(*) FROM dbo.dcr_product_details
UNION ALL
SELECT 'dbo.users (preserved)', COUNT(*) FROM dbo.users
UNION ALL
SELECT 'dbo.doctors (preserved)', COUNT(*) FROM dbo.doctors
UNION ALL
SELECT 'dbo.chemists (preserved)', COUNT(*) FROM dbo.chemists
UNION ALL
SELECT 'dbo.stockists (preserved)', COUNT(*) FROM dbo.stockists
UNION ALL
SELECT 'dbo.hospitals (preserved)', COUNT(*) FROM dbo.hospitals
UNION ALL
SELECT 'dbo.dcr_visits (preserved)', COUNT(*) FROM dbo.dcr_visits;

SELECT
    (SELECT COUNT(*) FROM dbo.expenses e LEFT JOIN dbo.users u ON u.id = e.user_id WHERE u.id IS NULL) AS orphan_expenses_user,
    (SELECT COUNT(*) FROM dbo.expenses e LEFT JOIN dbo.approval_requests a ON a.id = e.approval_request_id WHERE e.approval_request_id IS NOT NULL AND a.id IS NULL) AS orphan_expenses_approval,
    (SELECT COUNT(*) FROM dbo.approval_requests ar LEFT JOIN dbo.expenses e ON e.id = ar.entity_id WHERE ar.entity_type = 'EXPENSE' AND e.id IS NULL) AS orphan_approval_expense,
    (SELECT COUNT(*) FROM (SELECT [key] FROM dbo.report_definitions GROUP BY [key] HAVING COUNT(*) > 1) d) AS duplicate_report_keys,
    (SELECT COUNT(*) FROM (SELECT code FROM dbo.permissions GROUP BY code HAVING COUNT(*) > 1) d) AS duplicate_permission_codes;

PRINT '===============================================================================';
PRINT '9. MANUAL REVIEW ITEMS (HISTORICAL / IMMUTABLE LOGS - NOT AUTO-DELETED)';
PRINT '===============================================================================';
SELECT module, action, COUNT(*) AS row_count
FROM dbo.audit_logs
WHERE module IN ('STOCK', 'ORDERS', 'REIMBURSEMENT', 'PRODUCT', 'SALES')
GROUP BY module, action;

SELECT notification_type, COUNT(*) AS row_count
FROM dbo.notifications
WHERE notification_type IN ('TASK')
   OR LOWER(title) LIKE '%sample%'
   OR LOWER(body) LIKE '%sample%'
GROUP BY notification_type;
GO
