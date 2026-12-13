# Real employee migration - audit summary (READ-ONLY, nothing executed)

Source: ExportXLS_users (1).xlsx, sha256 `c1d8553a1890dd4bd3c2dd19ea77e13d577ac9be47253af1687365481759d8d1` (1 sheet, 210 rows x 38 columns, no hidden sheets/columns, no formulas).
The 56-row ExportXLS_users.xlsx is fully contained in it (the 56 active employees). Database: mssql / mediate_mr_db (SELECT only).

## Final numbers
| # | Item | Value |
|---|---|---|
| 1 | Employee rows in Excel | 210 (56 active, 154 deactivated/resigned) |
| 2 | Unique registration codes | 210 |
| 3 | Existing database users | 66 |
| 4 | Matching employees (code + mobile) | 1 (MED01, the Admin) |
| 5 | New employees (not in DB) | 194 - but none can be created yet: the Excel has no role column |
| 6 | Conflicting employees | 15 (MED02-MED16 are held by demo "Test ..." users with different mobiles) |
| 7 | Duplicate records | 0 duplicate codes/mobiles/emails; 2 duplicate names (SAURABH YADAV x2, VISHAL SINGH x2, different codes - not merged) |
| 8 | Invalid / incomplete | 29 (28 names with stray tab/space; MED210 holds sample-looking PAN/Aadhaar/bank values) |
| 9 | Unresolved locations | 68 of 210 (state spelling 54, district 41, city 3) |
| 10 | Confirmed Manager-MR relationships | 0 (the Excel has no manager column) |
| 11 | Existing users safe to deactivate with no history | 0 |
| 12 | Existing users with historical references | 65 (50 already inactive; 15 active demo users holding MED02-MED16) + Admin MED01 |
| 13 | Strategy | see below |
| 14 | Open decisions | see below |

Plan SHA-256 (deterministic, proposal only): `3d752593384af95590af515cd2a648612295a9429aaddca7518d1125b2ffce7b`

## Recommended strategy
1. Never delete any user. All 65 non-Admin existing users have history (visits, attendance, DCR, approvals, audit).
2. The 15 demo users (ids 121-135) hold MED02-MED16 and each code is unique. To give those codes to the real employees, the demo users first need their code released (set to empty) and soft-deactivated, which is an UPDATE needing approval.
3. Keep Admin MED01 (mobile matches the Excel; name differs: "System Administrator" vs "MEDIATE HEALTHCARE").
4. Create the 194 new employees only after roles are supplied; deactivated rows (154) would be created inactive with login disabled so history can attach.
5. Location text in employee_profiles is stored as names (no master IDs), so spelling variants (ORISSA, UTTARPRADESH, CHHATTISGARGH ...) are not blockers for storing, but normalizing them needs an approved mapping (suggestions only in location_validation.csv).

## Unresolved decisions
- Role for each employee (ADMIN/MANAGER/MR): not in source.
- Manager for each MR: not in source.
- Whether to use the Excel's "IS DEACTIVATED" rows (154 resigned) as inactive accounts.
- Code release for the 15 demo users (MED02-MED16).
- Name/state spelling normalization; email blank on 209 rows (app derives <code>@mediate.com).
- Unmapped columns: RESG. DATE, IsApproved, GUID, "PAN No." (no destination fields; a schema change would need approval). "Name1" assumed bank beneficiary name (uncertain).
- MED210 looks like test data.
