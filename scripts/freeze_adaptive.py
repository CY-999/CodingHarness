"""Materialize the preregistered choice before discovery or before independent scoring."""
import argparse
from decimal import Decimal
import hashlib
import json

from scripts.adaptive_study import IMPLEMENTATION, LEDGER, PROTOCOL, ROOT, SELECTION, STORE, verify_implementation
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


def freeze():
    data=read(SELECTION)
    verify_implementation(data,ROOT)
    rows=read(LEDGER)
    if data.get("frozen_policy") or any(r["wave"]=="validation" for r in rows):
        raise ValueError("The candidate is already frozen or independent validation has begun")
    protocol=read(PROTOCOL)
    ids=protocol["ablation"]
    main=data["discovery_policy"]
    other,=set(protocol["discovery_candidates"])-{main}
    if any(r["state"]!="finished" or r.get("uncertain") for r in rows):
        raise ValueError("Active or uncertain study runs")
    paired={}
    for wave,p in (("train",main),("ablation",other)):
        subset=[r for r in rows if r["wave"]==wave and r["policy"]==p and r["instance"] in ids]
        if len(subset)!=len(ids) or {r["instance"] for r in subset}!=set(ids):
            raise ValueError("Incomplete registered ablation")
        paired[p]=subset
    scored={"resolved","unresolved","empty_patch"}
    complete=all(r["status"] in scored and r["estimated_cny"] is not None for v in paired.values() for r in v)
    def stats(group):
        return (sum(r["status"]=="resolved" for r in group),sum(r["model_calls"] for r in group),
                sum(Decimal(r["estimated_cny"]) for r in group))
    choose=False
    if complete:
        a,b=stats(paired[main]),stats(paired[other])
        choose=b[0]>a[0] or (b[0]==a[0] and 10*b[1]<=9*a[1] and 10*b[2]<=9*a[2])
    data.update(frozen_policy=other if choose else main,freeze_source_runs={p:[r["run"] for r in v] for p,v in paired.items()},
        freeze_reason=("Ablation met the preregistered replacement rule" if choose else
                       "Ablation did not meet the replacement rule" if complete else
                       "Ablation incomplete or unscored; retain the original candidate with this limitation"))
    return data


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage",choices=("discovery","validation"))
    mode=cli.parse_args().stage
    if mode=="discovery" and SELECTION.exists():
        raise SystemExit("Discovery choice already exists")
    selection=discovery() if mode=="discovery" else freeze()
    save(SELECTION,selection)
    print(json.dumps(selection,indent=2))
