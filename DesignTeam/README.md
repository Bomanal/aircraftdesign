# designteam: multi-agent conceptual design

The agent layer over `eacsize` and `hs1_weights`, described in
[docs/multi_agent_architecture.md](../docs/multi_agent_architecture.md). **All five build phases have code. The
agents run on whichever model provider has credentials: OpenRouter (`OPENROUTER_API_KEY` and `OPENROUTER_MODEL`) or
Anthropic (`ANTHROPIC_API_KEY`). Keys go in the environment or in `DesignTeam/.env`, which git ignores.**

Results of the live runs are in [validation/](validation/) and [projects/](projects/). Read
[the limits](#limits-so-far) before relying on any of them.

## Results so far (2026-11-17, model `qwen/qwen3.8-flash` through OpenRouter)

Mean absolute error against the reference over MTOM, empty mass, pack energy, wing area, span, aspect ratio and
power, from [validation/team.md](validation/team.md). One run each; repeatability has not been measured.

| Run | Velis Electro (flown) | E-Hansa 950 (study) |
|---|---|---|
| Kernel sizing, default variables | 13% | 33% |
| Ablation A: kernel + optimiser | 12% | 41% |
| Ablation B: one agent with all tools | 13% | 49% |
| Agent team, one design loop | 6% | 40% |

- On the Velis the team beat both ablations, mainly by bounding thickness and taper and moving aspect ratio to
  12 (the real aircraft is 12.06). The aspect-ratio bound of 6 to 12 was the certification agent's choice and the
  optimum sits on it, so part of that match is the bound, not the physics.
- On the E-Hansa nothing comes close: every run is about 40% light, because the weight methods are calibrated
  to a composite aircraft and the E-Hansa is a metal conversion. That is a weight-model problem no agent can fix
  from inside the loop.
- Each baseline ended with one open blocker from the checker (requirements met with zero margin), so none is
  gate-ready without a human answer.
- A research ticket on pack specific energy ran end to end: the researcher found 143 to 212 Wh/kg at pack level
  on flown aircraft against the 300 Wh/kg default, with quotes verified against the fetched pages, and closed
  the ticket as insufficient evidence for one new value. See `data/live/tickets.json` after running it yourself;
  `data/` is not tracked.
- A new four-seat brief was taken through two concepts in [projects/four_seat_200km/report.md](projects/four_seat_200km/report.md).

| Module | What it does |
|---|---|
| `state.py` | Design state: an immutable, content-hashed baseline holding requirements, architecture, variables and ledger references. It holds no results. |
| `ledger.py` | Assumption ledger: one entry per kernel assumption (72, seeded from eacsize's defaults, ranges and sources), each with versions. The kernel is given only `default` and `reviewed` values. |
| `fieldmap.py` | Maps every eacsize input field to one place in the design state, and back. |
| `tools.py` | Tool API: `evaluate`, `what_if`, `sweep`, `exchange_rates`, `constraint_diagram`, `polar`, `mission`, `weights`, `derive_state`, `propose_ledger_change`, with a per-role allow-list. |
| `log.py` | Tool-call log: every call with inputs, seed, kernel commit and output hash. Results live only here. |
| `verify.py` | Phase 0 acceptance check. |
| `optimise.py` | Bounded numeric optimiser (Nelder-Mead with restarts and a penalty for failed checks), used by the `optimise` tool. |
| `tickets.py` | Research tickets, the leverage ranking that opens them, and the human review that closes them. |
| `agents/runtime.py` | One Claude tool-use loop per agent, with a full transcript of every turn and tool call. |
| `agents/researcher.py` | Takes a ticket to an evidence dossier and, where justified, a ledger proposal. Has web search and fetch. |
| `agents/integrator.py` | Takes a brief to a submitted baseline using every analysis tool and the optimiser. |
| `agents/<role>/` | Each role's `profile.md` (its prompt) and memory: `methods/`, `lessons/`, `evidence/`. |
| `agents/discipline.py` | Six discipline agents (aerodynamics, structures and weights, propulsion and energy, flight mechanics, requirements and operations, certification) and the independent checker, in review mode. |
| `agents/providers.py` | Model providers: Anthropic, or OpenRouter through a translating client. |
| `agents/webtools.py` | Page fetch for the researcher when the provider has no hosted web tools. No search. |
| `reviews.py` | Change requests, whose effect the kernel computes, and findings. |
| `process.py` | The design loop, change control board, budgets, concept exploration and down-select. |
| `ui.py` | Ledger review screen. |
| `validation.py` | Reconstruction cases and Ablation A, the no-agent baseline. Results are in [validation/baseline_A.md](validation/baseline_A.md). |

## Run

From `DesignTeam/`, Python 3.9 or later, standard library only (the `weights` tool also needs the
`WeightEstimation` environment):

```
python3 -m designteam verify                    # presets and stored runs round-trip and reproduce exactly
python3 -m designteam import-preset e750_new_design
python3 -m designteam states
python3 -m designteam evaluate <state id>
python3 -m designteam ledger [entry id]
python3 -m designteam review assumptions.pack_wh_kg 1 accept --reviewer "Your Name"
python3 -m designteam log
python3 -m designteam optimise <state id> aspect_ratio taper t_c --metric summary.mtom_kg --sense min
python3 -m designteam reconstruct               # Ablation A; takes a few minutes; rewrites validation/baseline_A.*
python3 -m pytest
```

Data is kept in `DesignTeam/data/` (not tracked by git); `--data-dir` selects another store.

## Rules the code enforces

- A state references ledger versions, never raw assumption values.
- `evaluate` refuses a state that references a `proposed` version. `what_if` accepts it and labels the output;
  a `rejected` version is never evaluated.
- A proposal needs evidence and must lie inside the kernel's valid range. Only `Ledger.review`, with a
  reviewer's name, makes it usable.
- States are immutable: the id is the hash of the content, and a file edited on disk is refused.
- Outputs are reused from the log only when the kernel code is committed; with uncommitted kernel changes every
  call is recomputed.

## Agents (Phase 2)

Each run costs API tokens. With Anthropic credentials the agents use `claude-opus-5-5` and hosted web search;
with OpenRouter they use `OPENROUTER_MODEL` and have page fetch but **no web search**.

```
python3 -m designteam leverage <state id>       # which assumptions could move the objective most
python3 -m designteam open-tickets <state id>   # open tickets for the top unreviewed ones
python3 -m designteam research T0001            # researcher agent: dossier, and a proposal if justified
python3 -m designteam ui                        # review the proposal at http://127.0.0.1:8766
python3 -m designteam integrate <state id>      # integrator agent: brief to submitted baseline
python3 -m designteam ablation-b                # one agent with all tools on the reconstruction cases
python3 -m designteam stability <state id>      # tail volumes, neutral point, aft CG limit
python3 -m designteam review-design aerodynamics <state id>   # one discipline's review of a baseline
python3 -m designteam loop <state id>           # the full team design loop on one state
python3 -m designteam team                      # the full team on the reconstruction cases
python3 -m designteam project NAME --preset four_seat_solve_200km   # a brief from G0 to G2 over two concepts
```

### The design loop (Phases 3 to 5)

Per concept: the baseline is evaluated and reported against budgets; the six discipline agents review it in
parallel and raise change requests and findings; the checker gives a verdict on every change request; the change
control board decides them by fixed rules; the optimiser re-tunes the continuous variables inside whatever bounds
were accepted; the result is the next baseline.

- **Nobody claims an effect.** When a change request is raised the kernel computes what it does, and the board
  recomputes it before deciding. A recorded effect that does not reproduce is rejected.
- **Two kinds of change.** An improvement must still gain more than 0.1% on the objective once earlier accepted
  changes are applied. A credibility change (usually narrower bounds on a variable, to keep the optimiser out of
  a gap in the kernel) needs the checker's endorsement.
- **Vetoes.** Only the checker and the certification agent can raise a blocker. A blocker on the baseline is
  never decided by code: it is listed for the human and the baseline is not gate-ready.
- **Gates G0, G1, G2 are recorded as awaiting the human.** The code recommends a concept; it approves nothing.

What the code enforces, whatever the model does:

- An agent acts only through its tools; every turn and tool call is saved under `data/agents/`.
- A dossier may cite only URLs opened in that run, or files in this repository. A change needs a Tier A or B
  source; quotes are at most 25 words. For repository files and pages fetched by this process, the quote must
  appear in the text. With Anthropic's hosted web tools the page text is not held, so there the reviewer must
  check the quote.
- The integrator cannot submit a state that changes the requirements or objective, that does not descend from
  its brief, or that uses unreviewed assumptions.
- In Ablation B the agent gets the brief under a neutral name. A model may still recognise a well-known aircraft
  from its requirements, so a close match on the Velis is weaker evidence than a match on an obscure type.

Ticket ranking uses |elasticity of the objective| x half-width of the kernel's valid range. It stands in for the
variance share of rule C6 until the weights Monte Carlo is in the loop.

## Reconstruction (Phase 1)

A reconstruction case hides the size of a reference aircraft, gives the sizing process only a requirements
brief, and compares the result with the real aircraft. Ablation A does this with the kernel and the optimiser
alone; later the agent team must beat it.

- **The brief is derived, not published.** The reference aircraft is analysed by the kernel at its real geometry
  and masses, and the performance the kernel computes for it becomes the requirement set. So the test covers
  the sizing logic and the weight methods, not the kernel's absolute performance prediction.
- **Only one flown aircraft is available.** The repository holds sourced masses and geometry together for the
  Velis Electro only. The E-Hansa case is a design study. More flown cases need sourced wing area, span, cruise
  speed and battery mass; add them as eacsize presets and list them in `validation.CASES`.
- For the regression weight method, the case aircraft is excluded from the fit.

## Limits so far

- **Legacy values.** Assumption values in presets and stored runs that differ from the defaults are imported as
  `reviewed` versions attributed to `legacy:<source>`. They have not been independently reviewed.
- **Exchange rates and the optimiser** run on the eacsize evaluation, not yet on the coupled weights closure.
- **Generic weights config.** The state carries a structural selection (`architecture.weights_selection`) that
  is passed to the weights pipeline; without one, the HS1 default overlay is used. `hs1_weights` itself still
  has HS1 naming and placeholder defaults.
- **One mission per state**, as in eacsize.
- **Stability is a first-order limit check.** The `stability` tool gives the neutral point and aft CG limit; CG
  itself is not in the loop, and four of its inputs are unsourced placeholders in the ledger.
- **Kernel gaps not built:** propeller map, battery voltage and thermal model, propulsion-airframe interaction,
  multi-mission evaluation, operating cost in the loop, and a neutral (non-HS1) weights configuration.
- **Budgets are reported, not negotiated:** each loop shows mass, drag, power and energy lines against the
  previous baseline. There is no cascading of targets or trading between owners yet.
- **Concepts differ only by landing gear**, the one discrete choice eacsize models. Propulsion layout lives in
  the weights pipeline, which is not in the loop.
- **No hold-out validation:** there is one flown reference aircraft, so the team cannot be tested on an aircraft
  it has not seen.
