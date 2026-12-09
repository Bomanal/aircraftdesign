"""Command line: python3 -m designteam <command>   (run from DesignTeam/)

  verify                        Phase 0 acceptance: presets and stored runs round-trip and reproduce exactly
  seed                          create or refresh the ledger from the kernel's assumptions
  import-preset NAME            store an eacsize preset as a design state
  states                        list stored states
  evaluate STATE_ID             run the evaluate tool and print the summary
  ledger [ENTRY_ID]             list ledger entries, or show one with its versions
  review ENTRY_ID VERSION accept|reject --reviewer NAME
  log                           list tool calls
  ui                            ledger review screen at http://127.0.0.1:8766
  leverage STATE_ID             rank assumptions by how far their uncertainty could move the objective
  open-tickets STATE_ID         open research tickets for the highest-leverage unreviewed assumptions
  tickets                       list research tickets
  research TICKET_ID            run the researcher agent on a ticket (needs Anthropic API credentials)
  integrate STATE_ID            run the integrator agent from a state to a submitted baseline (needs credentials)
  ablation-b                    Ablation B: one agent with all tools on the reconstruction cases (needs credentials);
                                writes DesignTeam/validation/baseline_B.json and .md
  stability STATE_ID            tail volumes, neutral point and aft CG limit
  review-design ROLE STATE_ID   one discipline agent reviews a baseline (needs credentials)
  loop STATE_ID                 the full team design loop on one state (needs credentials)
  team                          the full team on the reconstruction cases; writes validation/team.json and .md
  project NAME --preset P       a design brief from G0 to G2 over several concepts; writes projects/NAME/report.md
  optimise STATE_ID VAR [VAR..] optimise variables for the state's objective (--metric/--sense to set one)
  reconstruct                   Ablation A: reconstruct the reference aircraft with kernel + optimiser, no agents;
                                writes DesignTeam/validation/baseline_A.json and .md
"""
from __future__ import annotations
import argparse, json, os, sys

from . import kernel
from .fieldmap import from_eacsize
from .tools import ToolAPI
from . import verify as _verify

DEFAULT_DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="designteam", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", default=DEFAULT_DATA)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--runs", default=None, help="eacsize runs.json (default WPPestimation/runs/runs.json)")
    sub.add_parser("seed")
    sub.add_parser("states")
    sub.add_parser("log")
    sub.add_parser("import-preset").add_argument("name", choices=sorted(kernel.PRESETS))
    sub.add_parser("evaluate").add_argument("state_id")
    sub.add_parser("ledger").add_argument("entry_id", nargs="?")
    r = sub.add_parser("review")
    r.add_argument("entry_id"), r.add_argument("version", type=int), r.add_argument("decision", choices=["accept", "reject"])
    r.add_argument("--reviewer", required=True), r.add_argument("--note", default="")
    o = sub.add_parser("optimise")
    o.add_argument("state_id"), o.add_argument("variables", nargs="+")
    o.add_argument("--metric", default=None), o.add_argument("--sense", default="min", choices=["min", "max"])
    o.add_argument("--max-evals", type=int, default=300), o.add_argument("--seed", type=int, default=0)
    c = sub.add_parser("reconstruct")
    c.add_argument("--max-evals", type=int, default=300), c.add_argument("--seed", type=int, default=0)
    c.add_argument("--out", default=os.path.join(os.path.dirname(DEFAULT_DATA), "validation"))
    sub.add_parser("ui").add_argument("--port", type=int, default=8766)
    sub.add_parser("tickets")
    sub.add_parser("leverage").add_argument("state_id")
    t = sub.add_parser("open-tickets")
    t.add_argument("state_id"), t.add_argument("--top", type=int, default=3)
    sub.add_parser("stability").add_argument("state_id")
    for name, args in (("research", ["ticket_id"]), ("integrate", ["state_id"]), ("ablation-b", []),
                       ("review-design", ["role", "state_id"]), ("loop", ["state_id"]), ("team", []), ("project", ["name"])):
        g = sub.add_parser(name)
        for arg in args:
            g.add_argument(arg)
        if name in ("loop", "team", "project"):
            g.add_argument("--max-loops", type=int, default=2 if name != "project" else 1)
        if name == "project":
            g.add_argument("--preset", required=True, choices=sorted(kernel.PRESETS))
            g.add_argument("--metric", default="summary.mtom_kg"), g.add_argument("--sense", default="min", choices=["min", "max"])
            g.add_argument("--no-margins", action="store_true", help="disable default 5% stall/MTOM and 10% field margin policy")
            g.add_argument("--concepts", default="default", choices=["default", "matrix"],
                           help="concept set: default (retractable vs fixed) or matrix (4 orthogonal topologies)")
        g.add_argument("--model", default=None), g.add_argument("--effort", default="high")
        g.add_argument("--max-turns", type=int, default=40)
    a = ap.parse_args(argv)
    agent_kw = {k: v for k, v in (("model", getattr(a, "model", None)), ("effort", getattr(a, "effort", None)),
                                  ("max_turns", getattr(a, "max_turns", None))) if v is not None}

    if a.cmd == "verify":
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:        # acceptance runs in a scratch store
            text, ok = _verify.report(_verify.run(tmp, a.runs))
        print(text)
        return 0 if ok else 1
    if a.cmd == "reconstruct":
        from . import validation
        result = validation.run(os.path.join(a.data_dir, "validation"), max_evals=a.max_evals, seed=a.seed)
        validation.write(result, a.out)
        print(validation.markdown(result))
        return 0
    from .agents.providers import load_env
    load_env()
    out_root = os.path.dirname(DEFAULT_DATA)
    if a.cmd == "team":
        from . import validation
        result = validation.run_team(os.path.join(a.data_dir, "validation_team"), max_loops=a.max_loops, **agent_kw)
        vdir = os.path.join(out_root, "validation")
        with open(os.path.join(vdir, "team.json"), "w") as f:
            json.dump(result, f, indent=1)
        with open(os.path.join(vdir, "team.md"), "w") as f:
            f.write(validation.comparison_markdown(result, vdir))
        print(f"written: {os.path.join(vdir, 'team.md')}")
        return 0
    if a.cmd in ("loop", "project", "review-design"):
        from . import process
        if a.cmd == "review-design":
            from .agents.discipline import run_checker, run_review
            run = run_checker(a.data_dir, a.state_id, **agent_kw) if a.role == "checker" else \
                run_review(a.data_dir, a.role, a.state_id, **agent_kw)
            print(json.dumps(dict(run["deliverable"], turns=run["turns"], transcript=run["transcript_path"]), indent=1))
        elif a.cmd == "loop":
            rep = process.design_loop(a.data_dir, a.state_id, max_loops=a.max_loops, **agent_kw)
            print("\n".join(process.loop_markdown(rep)))
        else:
            pdir = os.path.join(out_root, "projects", a.name)
            os.makedirs(pdir, exist_ok=True)
            obj = dict(metric=a.metric, sense=a.sense, kernel_checks=True, constraints=[])
            margins = None if a.no_margins else process.DEFAULT_MARGINS
            concepts = process.generate_concept_matrix() if a.concepts == "matrix" else process.DEFAULT_CONCEPTS
            p = process.run_project(os.path.join(a.data_dir, "projects", a.name), a.name, kernel.preset(a.preset), obj,
                                    concepts=concepts, max_loops=a.max_loops, margins=margins, **agent_kw)
            with open(os.path.join(pdir, "report.json"), "w") as f:
                json.dump(p, f, indent=1)
            with open(os.path.join(pdir, "report.md"), "w") as f:
                f.write(process.project_markdown(p))
            print(f"written: {os.path.join(pdir, 'report.md')}")
        return 0
    if a.cmd == "ui":
        from .ui import serve
        serve(a.data_dir, a.port)
        return 0
    if a.cmd == "ablation-b":
        from . import validation
        result = validation.run_ablation_b(os.path.join(a.data_dir, "validation_B"), **agent_kw)
        out_dir = os.path.join(os.path.dirname(DEFAULT_DATA), "validation")
        with open(os.path.join(out_dir, "baseline_B.json"), "w") as f:
            json.dump(result, f, indent=1)
        with open(os.path.join(out_dir, "baseline_B.md"), "w") as f:
            f.write(validation.markdown_b(result))
        print(validation.markdown_b(result))
        return 0
    api = ToolAPI(a.data_dir)
    if a.cmd in ("tickets", "leverage", "open-tickets", "research", "integrate"):
        from . import tickets as tk
        if a.cmd == "tickets":
            for t in tk.Tickets(a.data_dir).all():
                print(f"{t['id']}  {t['status']:<18} {t['entry_id']:<36} {t['outcome'] or '':<10} {t['hypothesis'][:70]}")
        elif a.cmd == "leverage":
            lev = tk.leverage(api, a.state_id)
            print(f"objective metric: {lev['metric']}")
            for r in lev["rows"][:15]:
                print(f"{r['leverage']:6.3f}  {r['entry_id']:<38} value {r['value']:<8g} elasticity {r['elasticity']:+.2f}  "
                      f"{r['status']}")
        elif a.cmd == "open-tickets":
            for t in tk.open_from_leverage(api, a.state_id, a.top):
                print(f"{t['id']}  {t['entry_id']}  leverage {t['leverage']:.3f}")
        elif a.cmd == "research":
            from .agents.researcher import run_researcher
            run = run_researcher(a.data_dir, a.ticket_id, **agent_kw)
            print(json.dumps(dict(run["deliverable"], turns=run["turns"], usage=run["usage"],
                                  transcript=run["transcript_path"]), indent=1))
        else:
            from .agents.integrator import run_integrator
            run = run_integrator(a.data_dir, a.state_id, **agent_kw)
            print(json.dumps(dict(run["deliverable"], turns=run["turns"], usage=run["usage"],
                                  transcript=run["transcript_path"]), indent=1))
        return 0
    if a.cmd == "seed":
        added = api.ledger.seed()
        print(f"{len(api.ledger.entries())} ledger entries; {len(added)} default versions added")
    elif a.cmd == "import-preset":
        api.ledger.seed()
        state, _ = from_eacsize(kernel.preset(a.name), api.ledger, source=f"preset:{a.name}",
                                note=kernel.PRESETS[a.name]["title"])
        print(api.states.put(state))
    elif a.cmd == "states":
        for sid in api.states.ids():
            m = api.states.get(sid)["meta"]
            print(f"{sid}  loop {m['loop']}  parent {m['parent'] or '-':<17}  {m['note']}")
    elif a.cmd == "evaluate":
        out = api.evaluate(a.state_id)
        print(f"{out['call_id']}  status {out['output']['status']}  kernel {out['kernel_commit']}")
        print(json.dumps(out["output"]["summary"], indent=1))
    elif a.cmd == "stability":
        print(json.dumps(api.stability(a.state_id)["output"], indent=1))
    elif a.cmd == "optimise":
        obj = dict(metric=a.metric, sense=a.sense, kernel_checks=True) if a.metric else None
        out = api.optimise(a.state_id, a.variables, obj, a.max_evals, seed=a.seed)["output"]
        print(json.dumps({k: out[k] for k in ("start", "best", "improved", "at_bounds", "evaluations",
                                               "child_state_id")}, indent=1))
    elif a.cmd == "ledger":
        if a.entry_id:
            print(json.dumps(api.ledger.entry(a.entry_id), indent=1))
        else:
            for eid, e in api.ledger.entries().items():
                n = sum(v["status"] == "proposed" for v in e["versions"])
                d = e["versions"][api.ledger.current_default(eid)]["value"]
                print(f"{eid:<42} {e['owner']:<24} default {d!s:<18} {len(e['versions'])} version(s)"
                      + (f", {n} awaiting review" if n else ""))
    elif a.cmd == "review":
        from .tickets import review
        v = review(a.data_dir, a.entry_id, a.version, a.reviewer, a.decision == "accept", a.note)
        print(f"{a.entry_id} v{a.version}: {v['status']} by {v['reviewer']}"
              + (f"; ticket {v['ticket']} closed" if v["ticket"] else ""))
    elif a.cmd == "log":
        for c in api.log.calls():
            print(f"{c['call_id']}  {c['tool']:<22} {c['state_id'] or '-':<18} {c['role']:<12} "
                  f"{'ok' if c['ok'] else 'ERROR':<5} {'what-if' if c['what_if'] else ''}")
    return 0


if __name__ == "__main__":
    from .agents import AgentError
    try:
        sys.exit(main())
    except AgentError as exc:
        sys.exit(f"designteam: {exc}")
