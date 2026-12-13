"""OPT-IN seeder: client State / District / City / Area data (LGD + client Excel).

Never part of a default or --dev run. It only runs when named explicitly:

    python -m seed.seed_all --only client_geography                       # DRY RUN: prints the plan + hash, writes nothing
    python -m seed.seed_all --only client_geography --geo-plan-hash <hash> # applies exactly that reviewed plan

The plan (and its SHA-256) depends on the target database's current contents, so every database
needs its own dry run and its own approved hash. A wrong or stale hash is refused. Inserts only:
nothing existing is updated or deleted. Logic lives in scripts/import_geography.py (same engine as
the standalone script) and its reviewed inputs in seed/data/lgd and seed/data/client_geo.
"""

from sqlalchemy.orm import Session

from scripts import import_geography as geo
from seed.base import SeedResult

# Set by seed_all from --geo-plan-hash. None => dry run.
PLAN_HASH: str | None = None


def run(session: Session, dev: bool = False) -> SeedResult:
    result = SeedResult(name="client_geography")
    plan = geo.compute_plan(session)
    ops = {k: plan[k] for k in ("state_ops", "dist_ops", "city_ops", "area_ops")}
    inserts = {k: sum(o["op"] == "insert" for o in v) for k, v in ops.items()}
    total_insert = sum(inserts.values())
    db = plan["identity"]
    print(f"  target: {db['dialect']} {db['host'] or ''} / {db['database']}")
    print(f"  to insert -> states {inserts['state_ops']}, districts {inserts['dist_ops']}, "
          f"cities {inserts['city_ops']}, areas {inserts['area_ops']}")
    print(f"  plan sha256: {plan['hash']}")

    if PLAN_HASH is None:
        print("  DRY RUN - nothing written. Re-run with --geo-plan-hash <hash> to apply this exact plan.")
        result.unchanged = total_insert  # reported only; no mutation
        return result
    if PLAN_HASH != plan["hash"]:
        raise RuntimeError("client_geography: --geo-plan-hash does not match the current plan "
                           "(database or sources changed). Nothing was written.")
    geo.write_plan(session, **ops)  # flush only; seed_all commits (or rolls back on error)
    result.created = total_insert
    return result
