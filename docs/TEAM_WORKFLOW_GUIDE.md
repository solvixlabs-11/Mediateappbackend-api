# Mediate MR — Team Workflow Guide (Code Pull / Push / Migration)

Ye guide dono developers ke liye hai. Teeno repos: `Mediateappbackend-api`, `Mediateappweb`, `Mediateappfrontent`. Sabka kaam **`main` branch** par hota hai.
Commands PowerShell ke hain (Windows). `<repo>` ka matlab us repo ka folder.

---
## 1. Golden rules (hamesha yaad rakho)
1. Kaam shuru karne se pehle **`git pull`**, kaam ke baad **commit + push**. Sirf `main` par.
2. **Kabhi nahi:** `git push --force`, `git reset --hard`, `git clean -fd` / `git clean -fdx` (ye ignored folders jaise `Mediateappfrontent/android/` aur `node_modules/` mita sakta hai), `git stash drop`, branch badalna bina bataye.
3. **Secrets (password, token, key) kabhi commit mat karo.** `.env` mein asli secret mat rakho (web aur mobile ki `.env` Git mein tracked hai — usme sirf API URL jaisi safe cheezein).
4. **Real/production database par kuch bhi apne aap mat chalao** (migration, seed, script). Pehle backup + dusre developer ko batao.
5. **Purani, chal chuki migration file kabhi edit mat karo.** Naya change = nayi migration file.
6. Tests pass hone ke baad hi push.

---
## 2. Roz ka kaam (daily flow)
```powershell
cd E:\Mediate\<repo>
git status                 # kuch uncommitted to nahi? kis branch par ho? (main hona chahiye)
git branch --show-current  # "main" dikhna chahiye
git pull                   # teammate ka naya code lao
```
Agar `git pull` ke baad kuch naya aaya, to **section 4 (pull ke baad kya karein)** dekho.

Kaam karo → test chalao → phir:
```powershell
git status                              # kaunsi files badli
git add <file1> <file2> ...             # sirf jo files badli hain (git add . mat use karo jab tak pata na ho kya hai)
git commit -m "feat(attendance): short clear message"
git pull                                # push se pehle dobara, taaki teammate ka kaam mil jaye
git push                                # origin/main par
```
Commit message ka format: `type(area): kya badla` — types: `feat`, `fix`, `chore`, `test`, `docs`.

**Push ka sahi order (agar teeno repos badle):** pehle **backend**, phir **web**, phir **mobile** (frontend naye API par depend karte hain).

### Agar `git pull` / `git push` conflict de
- `git push` reject ho (non-fast-forward): pehle `git pull`, phir dobara `git push`. Force-push kabhi nahi.
- Merge conflict: `git status` dekho kaunsi files conflict mein hain, file kholkar `<<<<<<<` / `>>>>>>>` ke beech ka hissa soch kar theek karo (dono ka kaam rakho), phir `git add <file>` aur `git commit`. Samajh na aaye to **ruko aur teammate se pucho**, kuch delete mat karo.
- Aadhe kaam ko hataye bina pull karna ho: `git stash` (naya stash banta hai), `git pull`, `git stash pop`. Stash `drop` mat karo.

---
## 3. Kaam shuru karne se pehle setup (ek baar)
**Backend**
```powershell
cd E:\Mediate\Mediateappbackend-api
.\.venv\Scripts\Activate.ps1
```
`.env` mein ye **zaroori** hai (iske bina backend start nahi hota):
```
ENVIRONMENT=development
```
Chalane ka tareeka: `uvicorn app.main:app --reload`. Tests: `pytest`.

**Web:** `cd E:\Mediate\Mediateappweb` → `npm install` (pehli baar) → `npm run dev`.
**Mobile:** `cd E:\Mediate\Mediateappfrontent` → `npm install` → `npm run start:dev` (dev-client build chahiye, Expo Go nahi). Android: `npm run android`.

---
## 4. Pull ke baad kya karein (checklist)
`git pull` ke baad dekho kya badla: `git log --stat -5` ya `git diff --stat HEAD@{1} HEAD`.

| Agar ye badla ho | To ye karo |
|---|---|
| `package.json` / `package-lock.json` | `npm install` us repo mein |
| `pyproject.toml` | backend venv mein `pip install -e .` (ya jo tum use karte ho) |
| `migrations/versions/` mein nayi file | **section 5** (apna local database update karo) |
| `.env.example` / config | dekho kya naya variable aaya, apni `.env` mein jodo (`.env.example` copy nahi, sirf naye naam) |
| `openapi.json` / `schema.d.ts` | kuch nahi, ye generated hain (section 6) |
| backend ka kuch bhi | `pytest` chalao |
| web / mobile ka kuch bhi | `npm run typecheck`, `npm test` (+ mobile: `npm run check:static`, web: `npm run lint`) |

---
## 5. Database migrations (Alembic) — sabse zaroori hissa
**Yaad rakho:** `git pull` sirf code laata hai. **Tumhara local database apne aap update nahi hota.**

### 5.1 Naya migration aaya hai — apna local database update karo
```powershell
cd E:\Mediate\Mediateappbackend-api
.\.venv\Scripts\Activate.ps1
alembic current        # tumhare DB ki revision
alembic heads          # code ka latest (sirf EK line honi chahiye)
```
| Situation | Kya karo |
|---|---|
| `alembic current` kuch revision dikhata hai | `alembic upgrade head` |
| `alembic current` **khaali** hai par tables maujood hain (DB haath ke scripts se bana tha) | pehle `alembic stamp g1a2b3c4d5e6` (sirf Alembic ka record likhta hai), phir `alembic upgrade head` |
| Local data ki zaroorat nahi / pakka nahi pata | naya khaali local database banao, `alembic upgrade head`, phir `python -m seed.seed_all --dev` |

`--dev` seed me **nakli test data** (fake users, visits) aata hai — **sirf apne local dev database par**, production par kabhi nahi.

### 5.2 Naya migration likhna (jab model badle)
1. Pehle `app/modules/.../models.py` mein change karo.
2. Migration banao: `alembic revision --autogenerate -m "short_description"`.
3. **Generated file ko dhyan se padho aur saaf karo:**
   - `drop_table`, `drop_column`, `alter_column` jaise risky lines ko **bina soche mat rakho** (data udd sakta hai). Zaroorat ho to teammate se review karwao.
   - Naye table/column/index ke saath guard lagao ("pehle se hai to skip"), jaise `h2b3c4d5e6f7_sync_models_missing_objects.py` mein hai.
   - NOT NULL column bhare hue table par jodo to `server_default` do.
4. **Scratch (throwaway) database par test karo, real par nahi:**
   ```powershell
   $env:ENVIRONMENT="development"
   $env:DATABASE_URL="sqlite:///C:/temp/test_migration.db"
   alembic upgrade head
   ```
   Phir `pytest tests/test_migrations_fresh_build.py` aur poora `pytest`.
5. Migration file + model badlav **ek hi commit** mein push karo, aur teammate ko batao ("naya migration aaya, `alembic upgrade head` chalao").

### 5.3 Do log ek saath migration banaye to
Agar `alembic heads` mein **2 line** dikhe (dono ne alag migration banayi), to:
```powershell
alembic merge heads -m "merge migrations"
```
Ye ek nayi merge-migration banata hai. Commit karke push karo. Ye ek hi person kare, aur dusre ko bata de.

### 5.4 SQLite (tests) vs SQL Server (asli)
Tests SQLite par chalte hain, jo SQL Server ke saare DDL ko prove nahi karta. Asli SQL Server par migration chalane se pehle **backup** zaroor lo, aur pehle dev/staging par rehearsal karo.

### 5.5 Production / staging par (sirf tab, jab dono sehmat ho)
1. Backup lo aur restore test kar lo.
2. Production ka `.env` / environment sahi ho (`ENVIRONMENT=production`, lamba `SECRET_KEY`, `DEBUG` band, `ALLOWED_ORIGINS` sirf apni site) — nahi to backend start hi nahi hoga.
3. `alembic current` likh lo → `alembic upgrade head` → `alembic current` dobara likh lo.
4. Seed sirf **bina `--dev`** ke (`python -m seed.seed_all`) — wo sirf configuration (roles, permissions, settings) daalta hai.
5. **Kabhi nahi:** `scripts/migrate_w*_schema.py` (ye tables udaa sakte hain; ab bina confirm flag ke chalte bhi nahi), `--dev` seed, `alembic stamp` bina dump dekhe.

Real DB ko samajhne ke liye (read-only, koi data nahi): `scripts/s4_schema_dump.py` — steps `S4_MIGRATION_DRIFT_PLAN.md` mein.

---
## 6. API badla? (backend → web → mobile)
Jab backend ke endpoint/response badle:
```powershell
cd E:\Mediate\Mediateappbackend-api
$env:ENVIRONMENT="development"
python scripts/export_openapi.py        # openapi.json update (ye web/mobile ki copies bhi likhta hai)
cd ..\Mediateappweb;      npm run gen:api
cd ..\Mediateappfrontent; npm run gen:api
```
Phir teeno ke tests chalao, aur **backend, web, mobile teeno ka badlav push karo** (backend pehle). `openapi.json` / `schema.d.ts` haath se edit mat karo.

Naya **write** endpoint (POST/PUT/DELETE) banaya? To use `app/core/rbac.py` ki allow-list mein jodo, nahi to MANAGER/MR ko 403 milega (default-deny — ye jaan-boojh kar hai) aur permission/scoping (`core/visibility.py`) lagao.

---
## 7. Push se pehle checklist
- [ ] `git status` mein sirf wahi files hain jo mujhe commit karni hain (koi `.env` secret, `*.db`, `node_modules` nahi)
- [ ] Backend: `pytest` pass (aur `ruff check` apni badli files par)
- [ ] Web: `npm run typecheck`, `npm test`, `npm run lint`
- [ ] Mobile: `npm run typecheck`, `npm test`, `npm run check:static`
- [ ] API/model badla to: migration + openapi regenerate + web/mobile types
- [ ] `git pull` kiya, phir `git push`
- [ ] Teammate ko message: kya badla, aur kya karna hai (migration / npm install / `.env`)

---
## 8. Kabhi nahi karna (poori list)
- `git push --force`, `git reset --hard`, `git clean`, `git stash drop` (bina dusre ko bataye)
- Real DB par seed / migration / script (backup ke bina), `scripts/migrate_w*_schema.py`
- Chal chuki migration file edit karna
- Password/token/secret commit karna ya chat mein bhejna
- `Mediateappfrontent/android/` ko delete ya regenerate karna (usme local native files hain). Android security code ab `plugins/device-security/` + `plugins/withDeviceSecurity.js` se bhi aata hai; **clean `expo prebuild` abhi verified nahi hai**, isliye pehle alag clone mein test karo.
- Removed features wapas laana: products, orders, targets, sample stock, financial years, reimbursement, POB metrics.
- `main` par force-push ya branch delete (GitHub par "Block force pushes" rule lagana achha rahega).

## 9. Madad kahan milegi
- Poori docs ki list: `project-docs/DOCUMENTATION_INDEX.md`
- Project ki rules: `CLAUDE.md` (workspace root)
- Migration / DB: `S4_MIGRATION_DRIFT_PLAN.md`, `DB_DRIFT_REPORT.md`
- Pata na ho to **ruko aur pucho**; kuch delete/overwrite mat karo.
