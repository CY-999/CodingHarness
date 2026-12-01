"""Materialize the preregistered choice before discovery or before independent scoring."""
import argparse
from decimal import Decimal
import hashlib
import json

from scripts.adaptive_study import (CHALLENGER, IMPLEMENTATION, LEDGER, PROTOCOL, ROOT, SCORED, SELECTION, STORE,
                                    confirm_fits, registered, validate_generation, verify_implementation)
from scripts.context_study import read, save


def discovery():
    replay=read(STORE/"offline.json")
    candidates=read(PROTOCOL)["discovery_candidates"]
    stable,verified=(replay["totals"][k] for k in candidates)
    if len(replay["runs"])!=28 or stable.get("rewrites",0) or verified.get("rewrites",0):
        raise ValueError("Missing or unstable counterfactual histories")
    use_notes=(verified.get("verification",0)>0 and verified["message_tokens"]<=1.05*stable["message_tokens"])
    return dict(discovery_policy=candidates[int(use_notes)],frozen_policy=None,
        offline_evidence=dict(episodes=28,decisions=stable["steps"],source_digest=hashlib.sha256(
            (STORE/"offline.json").read_bytes()).hexdigest(),stable_message_tokens=stable["message_tokens"],
            verified_message_tokens=verified["message_tokens"],notes=verified.get("verification",0)),
        implementation_sha256={k:hashlib.sha256((ROOT/k).read_bytes().replace(b"\r\n",b"\n")).hexdigest()
                               for k in IMPLEMENTATION})


def compare(incumbent,challenger):
    def totals(group):
        if any(r["status"] not in SCORED or r.get("estimated_cny") is None
               or r.get("uncertain") or r.get("uncertain_tariff") or type(r.get("model_calls")) is not int
               for r in group):
            return None
        return (sum(r["status"]=="resolved" for r in group),sum(r["model_calls"] for r in group),
                sum(Decimal(r["estimated_cny"]) for r in group))
    a,b=totals(incumbent),totals(challenger)
    if a is None or b is None:
        return "inconclusive"
    if b[0]>a[0] or (b[0]==a[0] and a[1]>0 and a[2]>0 and 10*b[1]<=9*a[1] and 10*b[2]<=9*a[2]):
        return "promoted"
    return "retained"


def freeze_choice(data,protocol,rows):
    validate_generation(protocol,data,rows)
    if data.get("frozen_policy") or any(r["wave"]=="validation" for r in rows):
        raise ValueError("The candidate is already frozen or independent validation has begun")
    if any(r["state"]!="finished" for r in rows):
        raise ValueError("Active study runs")
    if "iteration" not in protocol and any(r.get("uncertain") for r in rows):
        raise ValueError("Uncertain study runs")
    ids=protocol["ablation"]
    main=data["discovery_policy"]
    other,=set(protocol["discovery_candidates"])-{main}
    paired={}
    waves=[("train",main),("ablation",other)]
    challenger_deferred=False
    if "iteration" in protocol:
        if {r["instance"] for r in rows if r["wave"]=="train" and r["policy"]==main} != set(protocol["train"]):
            raise ValueError("Discovery runs are incomplete")
        extra=registered(protocol,data,"iteration")
        challenger_deferred=not any(r["wave"]=="iteration" for r in rows) and not confirm_fits(rows,extra,"iteration")
        if not challenger_deferred:
            waves.append(("iteration",CHALLENGER))
    for wave,p in waves:
        subset=[r for r in rows if r["wave"]==wave and r["policy"]==p and r["instance"] in ids]
        if len(subset)!=len(ids) or {r["instance"] for r in subset}!=set(ids):
            raise ValueError("Incomplete registered ablation")
        paired[p]=sorted(subset,key=lambda r:ids.index(r["instance"]))
    decision=compare(paired[main],paired[other])
    incumbent=other if decision=="promoted" else main
    frozen=incumbent
    result=dict(data)
    reason=f"Original two-task ablation {decision}"
    if "iteration" in protocol:
        if challenger_deferred:
            outcome="budget_deferred"
        else:
            outcome=compare(paired[incumbent],paired[CHALLENGER])
        if outcome=="promoted":
            frozen=CHALLENGER
        result.update(ablation_outcome=decision,original_incumbent=incumbent,iteration_outcome=outcome)
        reason+=f". Two-task readiness comparison {outcome}"
    result.update(frozen_policy=frozen,freeze_source_runs={p:[r["run"] for r in v] for p,v in paired.items()},
                  freeze_reason=reason)
    return result


def freeze():
    data=read(SELECTION)
    verify_implementation(data,ROOT)
    return freeze_choice(data,read(PROTOCOL),read(LEDGER))


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage",choices=("discovery","validation"))
    mode=cli.parse_args().stage
    if mode=="discovery" and SELECTION.exists():
        raise SystemExit("Discovery choice already exists")
    selection=discovery() if mode=="discovery" else freeze()
    save(SELECTION,selection)
    print(json.dumps(selection,indent=2))
