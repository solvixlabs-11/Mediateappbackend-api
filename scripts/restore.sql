/*
  restore.sql - restore the shared copy of mediate_mr_db into a NEW database, then verify it. One command:

    sqlcmd -S .\SQLEXPRESS -E -b -i restore.sql -v BackupFile="D:\Restore\mediate_mr_db_full_20261213_212824.bak" TargetDb="mediate_mr_db_copy" DryRun="0"

  Use DryRun="1" first: it runs every check (server version, target name free, backup readable + CHECKSUM verified) and
  prints what it WOULD do, without restoring anything.

  Safety
  * Never overwrites: there is no REPLACE. If TargetDb already exists the script stops before touching anything.
  * Never drops or alters any existing database. If the post-restore check fails the new database is left in place for you
    to inspect (drop it yourself with DROP DATABASE only if you are sure).
  * -E = Windows login. For a SQL login use: -U <login> (sqlcmd then prompts for the password; never put it in the command line).
  * BackupFile must be readable by the SQL Server SERVICE ACCOUNT (e.g. NT SERVICE\MSSQL$SQLEXPRESS), and must not contain a ' character.
  * Needs a SQL Server 17 (SQL Server 2025) or newer instance and the permission to restore databases (sysadmin / dbcreator).

  The expected counts below belong to the backup mediate_mr_db_full_20261213_212824.bak
  (sha256 63dc1b960a9860a97cd2f2b347cbee20003585741a60b3dbf349fe0a570a8b83); check the hash with Get-FileHash first.
*/
:on error exit
SET NOCOUNT ON;

DECLARE @bak nvarchar(520) = N'$(BackupFile)';
DECLARE @tgt sysname       = N'$(TargetDb)';
DECLARE @dry int           = $(DryRun);

DECLARE @exp_tables int = 71, @exp_rows bigint = 8300, @exp_users int = 211, @exp_active int = 65, @exp_profiles int = 211,
        @exp_mappings int = 56, @exp_imported int = 209, @exp_alembic nvarchar(50) = N't4b5c6d7e8f9';

DECLARE @sql nvarchar(max), @msg nvarchar(2000);

-- 1. server version
IF CAST(SERVERPROPERTY('ProductMajorVersion') AS int) < 17
BEGIN
    SET @msg = N'This backup was taken on SQL Server 17 (2025). This server is ' + CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(50)) + N'; it cannot restore it. Nothing was changed.';
    THROW 50001, @msg, 1;
END

-- 2. target name must be free (the script never replaces anything)
IF DB_ID(@tgt) IS NOT NULL
BEGIN
    SET @msg = N'Database [' + @tgt + N'] already exists. Nothing was restored or changed. Choose another TargetDb name.';
    THROW 50002, @msg, 1;
END

-- 3. backup must be readable and intact on THIS server
SET @sql = N'RESTORE VERIFYONLY FROM DISK = @f WITH CHECKSUM;';
BEGIN TRY
    EXEC sys.sp_executesql @sql, N'@f nvarchar(520)', @f = @bak;
END TRY
BEGIN CATCH
    SET @msg = N'Backup not usable (missing, unreadable by the SQL Server service account, or corrupt): ' + ERROR_MESSAGE() + N' Nothing was restored.';
    THROW 50003, @msg, 1;
END CATCH

-- 4. where the new files go (instance defaults; falls back to the folder of master)
DECLARE @data nvarchar(400) = CAST(SERVERPROPERTY('InstanceDefaultDataPath') AS nvarchar(400));
DECLARE @log  nvarchar(400) = CAST(SERVERPROPERTY('InstanceDefaultLogPath')  AS nvarchar(400));
IF @data IS NULL SELECT @data = LEFT(physical_name, LEN(physical_name) - CHARINDEX(N'\', REVERSE(physical_name)) + 1) FROM master.sys.database_files WHERE file_id = 1;
IF @log  IS NULL SET @log = @data;
DECLARE @mdf nvarchar(520) = @data + @tgt + N'.mdf';
DECLARE @ldf nvarchar(520) = @log  + @tgt + N'_log.ldf';

PRINT N'Server        : ' + CAST(SERVERPROPERTY('ServerName') AS nvarchar(200)) + N'  (SQL Server ' + CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(50)) + N')';
PRINT N'Backup        : ' + @bak + N'   (CHECKSUM verified)';
PRINT N'New database  : [' + @tgt + N']';
PRINT N'Data file     : ' + @mdf;
PRINT N'Log file      : ' + @ldf;

IF @dry = 1
BEGIN
    PRINT N'DRY RUN: all checks passed. Nothing was restored. Run again with DryRun="0" to restore.';
    RETURN;
END

-- 5. restore under the new name (no REPLACE)
SET @sql = N'RESTORE DATABASE ' + QUOTENAME(@tgt) + N' FROM DISK = @f WITH CHECKSUM, RECOVERY, STATS = 20, '
         + N'MOVE N''mediate_mr_db'' TO @m, MOVE N''mediate_mr_db_log'' TO @l;';
EXEC sys.sp_executesql @sql, N'@f nvarchar(520), @m nvarchar(520), @l nvarchar(520)', @f = @bak, @m = @mdf, @l = @ldf;

-- 6. verify the restored database against the source snapshot
DECLARE @t int, @r bigint, @u int, @a int, @p int, @m2 int, @i int, @alembic nvarchar(50);
DECLARE @q nvarchar(max) = N'
  SELECT @t = COUNT(*) FROM ' + QUOTENAME(@tgt) + N'.sys.tables;
  SELECT @r = SUM(p.rows) FROM ' + QUOTENAME(@tgt) + N'.sys.partitions p JOIN ' + QUOTENAME(@tgt) + N'.sys.tables t ON t.object_id = p.object_id WHERE p.index_id IN (0, 1);
  SELECT @u = COUNT(*) FROM ' + QUOTENAME(@tgt) + N'.dbo.users WHERE is_deleted = 0;
  SELECT @a = COUNT(*) FROM ' + QUOTENAME(@tgt) + N'.dbo.users WHERE is_deleted = 0 AND is_active = 1;
  SELECT @p = COUNT(*) FROM ' + QUOTENAME(@tgt) + N'.dbo.employee_profiles;
  SELECT @m2 = COUNT(*) FROM ' + QUOTENAME(@tgt) + N'.dbo.employee_territory_mappings;
  SELECT @i = COUNT(*) FROM ' + QUOTENAME(@tgt) + N'.dbo.audit_logs WHERE action = ''EMPLOYEE_MIGRATION_IMPORTED'';
  SELECT @alembic = MAX(version_num) FROM ' + QUOTENAME(@tgt) + N'.dbo.alembic_version;';
EXEC sys.sp_executesql @q, N'@t int OUT, @r bigint OUT, @u int OUT, @a int OUT, @p int OUT, @m2 int OUT, @i int OUT, @alembic nvarchar(50) OUT',
     @t OUT, @r OUT, @u OUT, @a OUT, @p OUT, @m2 OUT, @i OUT, @alembic OUT;

PRINT N'Tables ' + CAST(@t AS nvarchar(20)) + N' / rows ' + CAST(@r AS nvarchar(20)) + N' / users ' + CAST(@u AS nvarchar(20)) + N' / active ' + CAST(@a AS nvarchar(20))
    + N' / profiles ' + CAST(@p AS nvarchar(20)) + N' / territory mappings ' + CAST(@m2 AS nvarchar(20)) + N' / imported-employee audit rows ' + CAST(@i AS nvarchar(20))
    + N' / alembic ' + ISNULL(@alembic, N'(none)');

IF @t = @exp_tables AND @r = @exp_rows AND @u = @exp_users AND @a = @exp_active AND @p = @exp_profiles
   AND @m2 = @exp_mappings AND @i = @exp_imported AND @alembic = @exp_alembic
    PRINT N'RESTORE OK AND VERIFIED: [' + @tgt + N'] matches the source snapshot. Next: set DATABASE_URL to this database and run scripts/db_copy.py check (see project-docs/DATABASE_COPY_RESTORE.md).';
ELSE
BEGIN
    SET @msg = N'Restored, but the counts differ from the expected snapshot (expected tables ' + CAST(@exp_tables AS nvarchar(20)) + N', rows ' + CAST(@exp_rows AS nvarchar(20))
             + N', users ' + CAST(@exp_users AS nvarchar(20)) + N', alembic ' + @exp_alembic + N'). Do not use this database until the owner confirms. It was left in place for inspection.';
    THROW 50004, @msg, 1;
END
