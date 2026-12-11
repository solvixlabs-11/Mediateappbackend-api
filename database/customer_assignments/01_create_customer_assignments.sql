/* =====================================================================================
   01_create_customer_assignments.sql          STAGE 1 PROPOSAL - NOT APPLIED
   Purely additive: creates ONE new table + indexes + one trigger. Touches no existing
   table, column or row. Re-runnable (guarded by IF OBJECT_ID).
   Required session options for filtered indexes: SET QUOTED_IDENTIFIER ON (SSMS default).
   ===================================================================================== */
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO

IF OBJECT_ID(N'dbo.customer_assignments', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.customer_assignments (
        /* --- same audit columns as every other table (StandardAuditMixin) so the ORM model matches --- */
        id            BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT PK_customer_assignments PRIMARY KEY,
        client_uuid   VARCHAR(36)     NULL,
        created_at    DATETIMEOFFSET  NOT NULL,
        updated_at    DATETIMEOFFSET  NOT NULL,
        created_by    BIGINT          NULL,
        updated_by    BIGINT          NULL,
        is_active     BIT             NOT NULL,      -- 1 = CURRENT assignment, 0 = closed (history)
        is_deleted    BIT             NOT NULL CONSTRAINT DF_customer_assignments_is_deleted DEFAULT 0,
        row_version   INT             NOT NULL CONSTRAINT DF_customer_assignments_row_version DEFAULT 1,

        /* --- what is assigned: exactly ONE of three real foreign keys (no generic customer_id) --- */
        customer_type VARCHAR(20)     NOT NULL,      -- DOCTOR | CHEMIST | STOCKIST
        doctor_id     BIGINT          NULL CONSTRAINT FK_ca_doctor   FOREIGN KEY REFERENCES dbo.doctors(id),
        chemist_id    BIGINT          NULL CONSTRAINT FK_ca_chemist  FOREIGN KEY REFERENCES dbo.chemists(id),
        stockist_id   BIGINT          NULL CONSTRAINT FK_ca_stockist FOREIGN KEY REFERENCES dbo.stockists(id),

        /* --- to whom / by whom / when --- */
        employee_id   BIGINT          NOT NULL CONSTRAINT FK_ca_employee      FOREIGN KEY REFERENCES dbo.users(id), -- an MR or a MANAGER
        assigned_by   BIGINT          NOT NULL CONSTRAINT FK_ca_assigned_by   FOREIGN KEY REFERENCES dbo.users(id), -- the Admin
        assigned_at   DATETIMEOFFSET  NOT NULL,
        unassigned_at DATETIMEOFFSET  NULL,
        unassigned_by BIGINT          NULL CONSTRAINT FK_ca_unassigned_by     FOREIGN KEY REFERENCES dbo.users(id),
        assignment_source VARCHAR(20) NOT NULL CONSTRAINT DF_ca_source DEFAULT 'ADMIN',  -- ADMIN | ON_CREATE (see plan, decision D1)
        notes         NVARCHAR(500)   NULL,

        /* exactly one customer FK, and it must match customer_type */
        CONSTRAINT CK_ca_one_customer CHECK (
               (customer_type = 'DOCTOR'   AND doctor_id  IS NOT NULL AND chemist_id IS NULL     AND stockist_id IS NULL)
            OR (customer_type = 'CHEMIST'  AND chemist_id IS NOT NULL AND doctor_id  IS NULL     AND stockist_id IS NULL)
            OR (customer_type = 'STOCKIST' AND stockist_id IS NOT NULL AND doctor_id IS NULL     AND chemist_id  IS NULL)),
        /* "active" and "closed" can never disagree (the bug that left 35 stale manager links) */
        CONSTRAINT CK_ca_state CHECK (
               (is_active = 1 AND unassigned_at IS NULL     AND unassigned_by IS NULL)
            OR (is_active = 0 AND unassigned_at IS NOT NULL)),
        CONSTRAINT CK_ca_source CHECK (assignment_source IN ('ADMIN','ON_CREATE')),
        CONSTRAINT CK_ca_not_deleted CHECK (is_deleted = 0)      -- history rows are never soft-deleted
    );

    /* ONE active assignment per customer: one filtered unique index per customer table */
    CREATE UNIQUE INDEX UX_ca_active_doctor   ON dbo.customer_assignments(doctor_id)   WHERE is_active = 1 AND doctor_id   IS NOT NULL;
    CREATE UNIQUE INDEX UX_ca_active_chemist  ON dbo.customer_assignments(chemist_id)  WHERE is_active = 1 AND chemist_id  IS NOT NULL;
    CREATE UNIQUE INDEX UX_ca_active_stockist ON dbo.customer_assignments(stockist_id) WHERE is_active = 1 AND stockist_id IS NOT NULL;

    /* lookups: "everything of employee X", and per-customer history */
    CREATE INDEX IX_ca_employee_active ON dbo.customer_assignments(employee_id, is_active) INCLUDE (customer_type, doctor_id, chemist_id, stockist_id);
    CREATE INDEX IX_ca_doctor_hist     ON dbo.customer_assignments(doctor_id)   WHERE doctor_id   IS NOT NULL;
    CREATE INDEX IX_ca_chemist_hist    ON dbo.customer_assignments(chemist_id)  WHERE chemist_id  IS NOT NULL;
    CREATE INDEX IX_ca_stockist_hist   ON dbo.customer_assignments(stockist_id) WHERE stockist_id IS NOT NULL;
    CREATE UNIQUE INDEX ix_customer_assignments_client_uuid ON dbo.customer_assignments(client_uuid) WHERE client_uuid IS NOT NULL;
END
GO

/* Database-level role guard (a CHECK cannot look at another table): the employee of an ACTIVE
   assignment must be a live MR or MANAGER; the assigner must be an ADMIN / ERP ADMIN. */
CREATE OR ALTER TRIGGER dbo.trg_customer_assignments_guard
ON dbo.customer_assignments
AFTER INSERT, UPDATE
AS
BEGIN
    SET NOCOUNT ON;
    IF EXISTS (
        SELECT 1 FROM inserted i
        JOIN dbo.users u ON u.id = i.employee_id
        JOIN dbo.roles r ON r.id = u.role_id
        WHERE i.is_active = 1
          AND (r.code NOT IN ('MR','MANAGER') OR u.is_deleted = 1 OR u.is_active = 0))
    BEGIN
        RAISERROR('customer_assignments: employee must be an active MR or MANAGER.', 16, 1);
        ROLLBACK TRANSACTION; RETURN;
    END
    IF EXISTS (
        SELECT 1 FROM inserted i
        JOIN dbo.users u ON u.id = i.assigned_by
        JOIN dbo.roles r ON r.id = u.role_id
        WHERE i.assignment_source = 'ADMIN' AND r.code NOT IN ('ADMIN','ERP ADMIN'))
    BEGIN
        RAISERROR('customer_assignments: only an ADMIN can perform an ADMIN assignment.', 16, 1);
        ROLLBACK TRANSACTION; RETURN;
    END
END
GO

/* ---------------- ROLLBACK (drops only the objects above; no existing object is touched) ----------------
DROP TRIGGER IF EXISTS dbo.trg_customer_assignments_guard;
DROP TABLE   IF EXISTS dbo.customer_assignments;
------------------------------------------------------------------------------------------------------- */
