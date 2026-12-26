# App Version Management (backend)

Written for developers building the Admin Web and mobile parts. Code: `app/modules/releases/version_*.py`.

The backend announces versions and holds the policy. It does not upload to Google Play, deploy the web, or serve APKs.
Publishing here comes **after** the version is live, and the Admin confirms that (`confirm_live: true`).

## Endpoints (`/api/v1/app-version`)

| Method and path | Who | Purpose |
|---|---|---|
| `GET /check?platform=ANDROID&version_code=2` | signed in | Update status for the installed version |
| `GET /releases`, `GET /releases/{id}` | signed in | History. Non-Admins get published releases only |
| `POST /releases` | Admin | Create a draft |
| `PUT /releases/{id}` | Admin | Replace a draft's content |
| `POST /releases/{id}/publish` | Admin | Make it the latest; a `MANDATORY` one also becomes the minimum |
| `POST /releases/{id}/deactivate` | Admin | Withdraw it (reason needed); clients fall back to the previous published one |
| `POST /releases/{id}/retire` | Admin | End of life, final (reason needed); also discards a draft |
| `GET /policies`, `PUT /policies/{platform}` | Admin | Minimum versionCode, prompts on/off (reason needed) |
| `GET /adoption` | Admin | Installed versions by user; `preview_minimum` counts who a new minimum would affect |

The older `GET /releases` ("What's New") is read-only now, and drafts are visible to Admins only. Its POST, PUT and
DELETE are gone. Notes written before this feature have `platform` NULL, stay as they are, and never count as versions.

## Rules

* `versionCode` is never reused, not even after a draft is retired, and must exceed every code ever published.
* The minimum can never exceed the latest published versionCode, so nobody is told to install something that does not exist.
* A release that carries the minimum cannot be deactivated until the Admin lowers the minimum.
* Android releases need a versionCode; web releases need the deployed `build_id` to be published and are never mandatory.
* The Play Store address is fixed in code. It is not editable.
* Title and summary accept English only (existing varchar columns); release notes accept any language.

## Unsupported version and unavailable update service are two different things

| | Unsupported version | Update service failure |
|---|---|---|
| Meaning | The installed versionCode is below the Admin's minimum | Google Play or this API cannot be reached, or Play does not offer the update yet (staged rollout, app not installed from Play) |
| Who knows | The backend: `is_supported: false`, `update_status: MANDATORY` | Only the phone: Play's in-app update result, or the failed request |
| Lasts | Until the user updates or the Admin lowers the minimum | Temporary |
| App behaviour | Clear mandatory warning, start the Play immediate update | Keep the warning, offer **Open Play Store**, and **let the user continue**. Ask again at the next check |

So `MANDATORY` alone must never lock the app. The backend refuses no request because of the app's version: the version
is sent by the client and could be false.

If this API fails, apply the last stored answer for at most `policy_valid_hours`, comparing the stored minimum with the
version installed **now** (after an update the old answer no longer applies). With no stored answer, do nothing.

## Reporting the installed version

The app adds `app_version_code` to the existing `POST /security/device-status`. An unusable value is dropped, never
refused. No new device identifier is collected.

## Audit

Each change writes one `audit_logs` row (`module = APP_VERSION`) with before and after values, in the same transaction.

## Database

Migration `h4d5e6f7a8b9`, additive. **Apply it before starting this backend**: without
`device_registrations.app_version_code` mobile sign-in fails. The previous backend also works on the new schema, so going
back to it needs no downgrade.

Status:

* **Development:** applied on 2026-12-27.
* **Production:** not applied. It needs the owner's approval and a verified backup.

The automated tests use SQLite, which proves neither SQL Server DDL nor row locking. Both were checked by hand on
2026-12-27 on a full copy of the development database (SQL Server 2025): upgrade, rollback after a failure, repeat,
downgrade, and simultaneous publishing. Load, production-size data and other SQL Server versions were not tested.
