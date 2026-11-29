/*
===============================================================================
  MEDIATE MR - SQL SERVER DATABASE CLEANUP EXECUTION SCRIPT
  File:    database/cleanup/02_database_cleanup_execute.sql
  Target:  mediate_mr_db (SQL Server)

  SAFETY DEFAULTS:
    @ApproveExecution = 0  --> SAFE PREVIEW MODE (runs inside transaction and
                               automatically executes ROLLBACK TRANSACTION).
    @ApproveExecution = 1  --> COMMIT MODE (set ONLY after reviewing preview
                               output and taking a verified full DB backup).
===============================================================================
*/

SET NOCOUNT ON;
SET XACT_ABORT ON;
GO

-- =============================================================================
-- EXPLICIT APPROVAL GATE (KEEP AT 0 UNTIL REVIEWED AND BACKED UP)
-- =============================================================================
DECLARE @ApproveExecution BIT = 0;
DECLARE @CurrentDb NVARCHAR(128) = DB_NAME();

-- 1. Verify Target Database Name
IF @CurrentDb <> N'mediate_mr_db'
BEGIN
    RAISERROR(N'SAFETY ABORT: Connected database is [%s], expected [mediate_mr_db].', 16, 1, @CurrentDb);
    RETURN;
END

PRINT '===============================================================================';
PRINT 'MEDIATE MR CLEANUP EXECUTION STARTING ON DATABASE: ' + DB_NAME();
IF @ApproveExecution = 0
    PRINT 'MODE: SAFE PREVIEW MODE (@ApproveExecution = 0) -> Changes WILL BE ROLLED BACK.';
ELSE
    PRINT 'MODE: COMMIT MODE (@ApproveExecution = 1) -> Changes WILL BE COMMITTED.';
PRINT '===============================================================================';

DECLARE @DeletedRolePerms INT = 0;
DECLARE @DeletedPerms INT = 0;
DECLARE @DeletedReports INT = 0;
DECLARE @DeletedAppSettings INT = 0;
DECLARE @DeletedMasterItems INT = 0;
DECLARE @TablesDropped INT = 0;

BEGIN TRY
    BEGIN TRANSACTION;

    -- -------------------------------------------------------------------------
    -- STEP 1: Delete Child role_permissions BEFORE Parent permissions
    -- -------------------------------------------------------------------------
    DELETE rp
    FROM dbo.role_permissions rp
    INNER JOIN dbo.permissions p ON p.id = rp.permission_id
    WHERE p.code IN (
        'expense_limits:read',
        'expense_limits:write',
        'orders:read',
        'orders:write'
    );
    SET @DeletedRolePerms = @@ROWCOUNT;
    PRINT 'Deleted dbo.role_permissions rows: ' + CAST(@DeletedRolePerms AS VARCHAR(20));

    DELETE FROM dbo.permissions
    WHERE code IN (
        'expense_limits:read',
        'expense_limits:write',
        'orders:read',
        'orders:write'
    );
    SET @DeletedPerms = @@ROWCOUNT;
    PRINT 'Deleted dbo.permissions rows: ' + CAST(@DeletedPerms AS VARCHAR(20));

    -- -------------------------------------------------------------------------
    -- STEP 2: Delete Obsolete Report Definitions (14 removed reports)
    -- -------------------------------------------------------------------------
    DELETE FROM dbo.report_definitions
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
    );
    SET @DeletedReports = @@ROWCOUNT;
    PRINT 'Deleted dbo.report_definitions rows: ' + CAST(@DeletedReports AS VARCHAR(20));

    -- -------------------------------------------------------------------------
    -- STEP 3: Delete Obsolete Application Settings
    -- (Preserves expense.receipt_required_above_amount and all shared settings)
    -- -------------------------------------------------------------------------
    DELETE FROM dbo.app_settings
    WHERE [key] IN ('expense.limit_enforcement');
    SET @DeletedAppSettings = @@ROWCOUNT;
    PRINT 'Deleted dbo.app_settings rows: ' + CAST(@DeletedAppSettings AS VARCHAR(20));

    -- -------------------------------------------------------------------------
    -- STEP 4: Delete Obsolete Master Items
    -- (Preserves FINANCIAL_YEAR, EXPENSE_TYPE, and all active master types)
    -- -------------------------------------------------------------------------
    DELETE FROM dbo.master_items
    WHERE type IN (
        'ENTRY_CONFIG',
        'APPLICATION_SETTING',
        'HOSPITAL_CATEGORY',
        'ISSUE_TYPE',
        'PRODUCT_GALLERY',
        'UNIT'
    )
    OR (
        type = 'GENERAL_SETTING'
        AND code IN (
            'chemist_sales.nrv_formula',
            'reimbursement.cutoff_day_next_month',
            'sample_issue.show_total_value',
            'reimbursement.allow_edit_distance',
            'reimbursement.allow_edit_allowance'
        )
    );
    SET @DeletedMasterItems = @@ROWCOUNT;
    PRINT 'Deleted dbo.master_items rows: ' + CAST(@DeletedMasterItems AS VARCHAR(20));

    -- -------------------------------------------------------------------------
    -- STEP 5: Drop Exclusive Unused Tables (Child -> Parent FK-safe order)
    -- Note: Verify whether you want historical order/sample/product/mobile_reg
    -- data archived before running with @ApproveExecution = 1.
    -- -------------------------------------------------------------------------
    IF OBJECT_ID('dbo.expense_payouts', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.expense_payouts;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.expense_payouts';
    END

    IF OBJECT_ID('dbo.expense_limits', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.expense_limits;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.expense_limits';
    END

    IF OBJECT_ID('dbo.financial_years', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.financial_years;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.financial_years';
    END

    IF OBJECT_ID('dbo.mobile_registrations', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.mobile_registrations;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.mobile_registrations';
    END

    IF OBJECT_ID('dbo.order_items', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.order_items;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.order_items';
    END

    IF OBJECT_ID('dbo.orders', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.orders;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.orders';
    END

    IF OBJECT_ID('dbo.product_visual_aids', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.product_visual_aids;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.product_visual_aids';
    END

    IF OBJECT_ID('dbo.sample_allocations', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.sample_allocations;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.sample_allocations';
    END

    IF OBJECT_ID('dbo.sample_inwards', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.sample_inwards;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.sample_inwards';
    END

    IF OBJECT_ID('dbo.sample_issues', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.sample_issues;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.sample_issues';
    END

    IF OBJECT_ID('dbo.sample_ledgers', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.sample_ledgers;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.sample_ledgers';
    END

    IF OBJECT_ID('dbo.sample_stocks', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.sample_stocks;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.sample_stocks';
    END

    IF OBJECT_ID('dbo.products', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.products;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.products';
    END

    IF OBJECT_ID('dbo.targets', 'U') IS NOT NULL
    BEGIN
        DROP TABLE dbo.targets;
        SET @TablesDropped += 1;
        PRINT 'Dropped table dbo.targets';
    END

    -- -------------------------------------------------------------------------
    -- STEP 6: Update Alembic Version Header if Executed (matches forward migration)
    -- -------------------------------------------------------------------------
    IF EXISTS (SELECT 1 FROM dbo.alembic_version WHERE version_num = 'b2c3d4e5f6a7')
    BEGIN
        UPDATE dbo.alembic_version SET version_num = 'c4d5e6f7a8b9';
        PRINT 'Updated dbo.alembic_version -> c4d5e6f7a8b9';
    END

    -- -------------------------------------------------------------------------
    -- STEP 7: Post-Deletion Verification Inside Transaction
    -- -------------------------------------------------------------------------
    PRINT '--- Post-Deletion In-Transaction Verification ---';
    SELECT
        (SELECT COUNT(*) FROM sys.tables WHERE is_ms_shipped = 0) AS remaining_tables,
        (SELECT COUNT(*) FROM dbo.report_definitions) AS remaining_reports,
        (SELECT COUNT(*) FROM dbo.app_settings) AS remaining_app_settings,
        (SELECT COUNT(*) FROM dbo.master_items) AS remaining_master_items,
        (SELECT COUNT(*) FROM dbo.master_items WHERE type = 'FINANCIAL_YEAR') AS preserved_financial_years,
        (SELECT COUNT(*) FROM dbo.master_items WHERE type = 'EXPENSE_TYPE') AS preserved_expense_types,
        (SELECT COUNT(*) FROM dbo.permissions) AS remaining_permissions,
        (SELECT COUNT(*) FROM dbo.role_permissions) AS remaining_role_permissions,
        (SELECT COUNT(*) FROM dbo.expenses) AS preserved_expenses;

    IF @ApproveExecution = 1
    BEGIN
        COMMIT TRANSACTION;
        PRINT 'SUCCESS: Cleanup transaction COMMITTED.';
    END
    ELSE
    BEGIN
        ROLLBACK TRANSACTION;
        PRINT 'PREVIEW COMPLETE: Transaction ROLLED BACK. No changes were persisted.';
    END
END TRY
BEGIN CATCH
    IF @@TRANCOUNT > 0
        ROLLBACK TRANSACTION;

    DECLARE @ErrMsg NVARCHAR(4000) = ERROR_MESSAGE();
    DECLARE @ErrSeverity INT = ERROR_SEVERITY();
    DECLARE @ErrState INT = ERROR_STATE();
    PRINT 'ERROR: Transaction rolled back due to failure: ' + @ErrMsg;
    RAISERROR(@ErrMsg, @ErrSeverity, @ErrState);
END CATCH;
GO

/*
===============================================================================
  MANUAL REVIEW SECTION (NOT EXECUTED AUTOMATICALLY)
  -----------------------------------------------------------------------------
  1. Historical Audit Logs (dbo.audit_logs):
     16 rows exist with module = 'STOCK' (actions: SAMPLE_INWARD, SAMPLE_ISSUE).
     Audit logs are compliance history and are intentionally preserved.
     Review before purging:
       -- DELETE FROM dbo.audit_logs WHERE module IN ('STOCK', 'ORDERS', 'REIMBURSEMENT', 'PRODUCT', 'SALES');

  2. Legacy Sample/Test Notifications (dbo.notifications):
     Synthetic seed/broadcast rows exist (e.g., TASK reminders referencing
     sample delivery, and dev broadcast tests). Review before purging:
       -- SELECT id, user_id, title, body, notification_type FROM dbo.notifications
       -- WHERE LOWER(title) LIKE '%sample%' OR LOWER(body) LIKE '%sample%';
===============================================================================
*/
