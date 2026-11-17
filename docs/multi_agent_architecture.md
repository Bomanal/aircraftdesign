# Multi-Agent Conceptual Design: Architecture

Status: 2026-11-16. All five phases have code in [`DesignTeam/`](../DesignTeam/README.md), with the gaps listed in its README (kernel gaps of section 14 other than stability, budget negotiation, hold-out validation). Results of live runs are in `DesignTeam/validation/`.

## 1. Purpose

Turn the deterministic tools in this repository (`eacsize`, `hs1_weights`) into a generic conceptual-design
system for battery-electric light aircraft, run by a team of specialist agents. The goal is a better aircraft
design, of the quality a real project office would produce, with every number traceable.

**In scope:** requirements to a converged, checked conceptual baseline with P10/P50/P90 masses and performance,
a down-select between concepts, and an audit trail.

**Out of scope:** preliminary design (CFD, FEM, loads loops), and any aircraft class the kernel cannot model.

## 2. Principles

| # | Principle | Consequence |
|---|---|---|
| P1 | Agents decide, the code computes. | No agent writes a number into a result. Every result comes from a kernel tool call. This extends the LLM boundary in `WeightEstimation/docs/09_reasoning_layer.md` to the whole system. |
| P2 | Values enter the kernel only through the reviewed ledger. | An agent can propose an assumption value or range; it is used only after review (section 5). |
| P3 | Numeric optimisers handle continuous variables; agents handle everything else. | Two-level loop (section 8). Agents do not hand-tune aspect ratio. |
| P4 | Disagreements are settled in a common currency. | Budgets and exchange rates (section 9), not debate. |
| P5 | One versioned baseline. | Immutable, content-hashed design states with a parent link. |
| P6 | Everything is reproducible. | Every tool call is logged with inputs, seed, code commit and output hash. |
| P7 | The team must prove it beats simpler alternatives. | Validation and ablations (section 12) gate each build phase. |
| P8 | A human is chief engineer. | Humans approve requirements, ledger changes and gate reviews. |

## 3. Layers

```mermaid
flowchart TB
    H[Human chief engineer: gates, ledger review, escalations]
    subgraph L4[L4 Process]
        O[Orchestrator: design loop, change control board, gates]
    end
    subgraph L3[L3 Agents]
        INT[Integrator]
        REQ[Requirements and operations]
        AERO[Aerodynamics]
        STR[Structures and weights]
        PROP[Propulsion and energy]
        FM[Flight mechanics and control]
        CERT[Certification]
        CHK[Independent checker]
        RES[Researcher]
    end
    subgraph L2[L2 Shared state]
        DS[Design state store]
        LED[Assumption ledger]
        CR[Change requests and findings]
        MEM[Per-agent memory]
        LOG[Tool-call log]
    end
    subgraph L1[L1 Tool API]
        T[Typed, permissioned tools]
    end
    subgraph L0[L0 Deterministic kernel]
        E[eacsize]
        W[hs1_weights]
        N[New kernel modules]
    end
    H --> O --> L3
    L3 --> L2
    L3 --> T --> L0
    T --> LOG
```

| Layer | Contents | Changes needed |
|---|---|---|
| L0 Kernel | `eacsize` (sizing, drag, performance, mission), `hs1_weights` (component weights, certification loads, CG, calibration, Monte Carlo, Sobol) | New modules listed in section 14. No behaviour change to existing ones; `python3 -m eacsize verify` and the `WeightEstimation` tests must keep passing. |
| L1 Tool API | Typed functions over the kernel, with per-agent permissions | New |
| L2 Shared state | Design state, ledger, change requests, memory, logs | New; extends `eacsize/store.py` records |
| L3 Agents | Nine roles (section 6) | New |
| L4 Process | Orchestrator, change control board, gates | New |
| Human | Chief engineer | The existing dashboard gains review screens |

## 4. Design state

One JSON document per baseline, stored immutably. Its id is the hash of its content.

| Section | Contents | Owner |
|---|---|---|
| `meta` | id, parent id, concept id, loop number, kernel commit, created by | Orchestrator |
| `requirements` | Missions (one or more), payload, field, climb, ceiling, stall, certification basis, operating constraints | Requirements agent, human-approved |
| `objective` | Figure of merit and weights, hard constraints, margin policy | Requirements agent, human-approved |
| `architecture` | Discrete choices: propulsion layout, bay count, tail type, gear, materials, seat layout | Owning discipline per choice |
| `variables` | Continuous design variables with bounds (wing loading, aspect ratio, taper, t/c, span limits, installed power, pack energy) | Integrator |
| `assumptions` | References to ledger entries by id and version, never raw values | Owning discipline |
| `budgets` | Mass, drag, power and energy targets per owner, with margin | Integrator |
| `results` | Kernel outputs: sizing, weights (P10/P50/P90), CG, performance, rule flags, sensitivities | Tools only |
| `issues` | Open findings and research tickets | Any agent |

The `eacsize` dataclasses (`DesignInputs`, `Mission`, `Requirements`, `Assumptions`) and the `hs1_weights`
config and Structural Config map onto `requirements`, `architecture`, `variables` and `assumptions`. An adapter
builds kernel inputs from the design state, in the same way `hs1_weights/adapters/eacsize.py` does today.

## 5. Assumption ledger

The single gate between agent judgement and the numeric path.

| Field | Meaning |
|---|---|
| `id`, `version` | Stable id, incremented on change |
| `owner` | The agent role accountable for it |
| `value`, `distribution` | Point value plus range or distribution for the Monte Carlo |
| `evidence` | Citations with quoted passages and source tier (A/B/C, as in the fleet database) |
| `status` | `default` (from kernel), `proposed`, `reviewed`, `rejected` |
| `reviewer`, `date` | Human who approved it |
| `sobol_share` | Latest share of output variance, filled by the tools |

Rules:

- The kernel reads only `default` and `reviewed` entries.
- A `proposed` entry can be evaluated in a what-if run, which is labelled as such and can never become a baseline.
- Entries start from the existing `Assumptions` metadata (default, range, source) and the HS1 `Param` values.

## 6. Agents

Each agent has a system prompt, a tool allow-list, a memory directory, and a defined authority.

| Agent | Optimises for | Owns | Authority |
|---|---|---|---|
| Integrator | The objective function, subject to all constraints | Baseline, continuous variables, budgets, exchange rates | Chairs the change board; accepts or rejects change requests |
| Requirements and operations | Mission value to the operator | Requirements, objective, mission set, turnaround, operating cost | Proposes requirement changes to the human; cannot change them alone |
| Aerodynamics | Lift-to-drag at the mission points, usable C_Lmax | Polar, drag build-up, laminar fractions, high-lift assumptions, wing planform choices | Change requests |
| Structures and weights | Minimum empty mass with margin | Component weights, materials, structural layout, bay installation, mass budget reporting | Change requests |
| Propulsion and energy | Energy delivered to the airstream per kg installed | Motors, inverters, propellers, pack energy and power, thermal, efficiency chain | Change requests |
| Flight mechanics and control | Trim, stability, control power, point performance | CG envelope, tail and control sizing, take-off, climb, stall, handling criteria | Change requests |
| Certification | Compliance with the chosen basis | Certification basis, load envelope criteria, rule checks | **Veto** on any baseline that fails an `error`-severity rule |
| Independent checker | Finding what is wrong | Nothing | Raises findings that must be answered before a gate; cannot be overruled by the integrator, only by the human |
| Researcher | Reducing the uncertainty that matters most | Research tickets and evidence dossiers | Proposes ledger changes |

### 6.1 Battery interface contract

The pack touches four disciplines, so ownership is fixed here.

| Quantity | Owner | Consumers |
|---|---|---|
| Pack energy, power limit, specific energy, depth of discharge, end-of-life capacity, thermal | Propulsion and energy | Integrator, mission |
| Bay structure, retention, cutouts, installation mass | Structures and weights | Integrator |
| Pack position and CG travel, including with bays removed | Flight mechanics and control | Structures |
| Swap time, charging, pack life in service | Requirements and operations | Propulsion |
| Containment and crash loads | Certification | Structures |

### 6.2 Role versions

Each role is defined by a versioned profile (prompt, tool list, memory snapshot). Variants of a role can be run
against the same baseline to compare them, and a profile version is recorded in every change request.

## 7. Tool API and memory

### 7.1 Tools

| Tool | Backed by | Available to |
|---|---|---|
| `evaluate(state)` | `eacsize.sizing.run_from_dict` | All |
| `close(state, mode)` | `hs1_weights.closure.close_point_coupled`, `close_mc_coupled` via `HS1Bridge` | Integrator |
| `weights(state)` | `hs1_weights.api.predict` | Structures, integrator, checker |
| `cert_envelope(state)` | `hs1_weights.certification`, `run_cert_envelope` | Certification, structures |
| `cg(state)` | `hs1_weights.cg.compute_cg` | Flight mechanics, structures |
| `constraint_diagram(state)` | `eacsize.performance.constraint_diagram` | Flight mechanics, integrator |
| `polar(state)` | `eacsize.physics.cd0_buildup`, `oswald`, `Polar` | Aerodynamics |
| `mission(state)` | `eacsize.mission` | Requirements, propulsion |
| `sweep(state, variable, range)` | Repeated `evaluate` or `close` | All |
| `exchange_rates(state)` | Finite differences on `close`; Sobol from `hs1_weights` | Integrator; read by all |
| `optimise(state, variables)` | New: bounded numeric optimiser over `close` | Integrator |
| `what_if(state, proposed entries)` | `close` with `proposed` ledger entries, labelled | All |
| `analogs(state)` | `hs1_weights.reasoning.analogs`, `eacsize.regression` | All |
| `propose_ledger_change`, `raise_change_request`, `raise_finding`, `open_research_ticket` | L2 store | Per authority |
| `search_literature`, `fetch_source` | Web search and fetch | Researcher only |

All tools are pure functions of the design state and ledger, plus a seed. Agents cannot run arbitrary code
against the kernel.

### 7.2 Memory

Per-agent directory, plus the shared ledger.

| Store | Contents | Written by |
|---|---|---|
| `methods/` | Which methods the agent uses, validity ranges, known failure modes | Human-curated, agent can propose additions |
| `evidence/` | Dossiers and source extracts relevant to its assumptions | Researcher, agent |
| `lessons/` | What worked or failed in earlier projects and loops, each tied to a baseline id | Agent, after each gate |
| `profile.md` | Role prompt and version | Human |

Memory informs judgement only. Under P2, a number in memory reaches the kernel only by becoming a reviewed
ledger entry.

## 8. Design process

```mermaid
flowchart LR
    G0[G0 Requirements freeze] --> C[Concept generation]
    C --> LOOP
    subgraph LOOP[Design loop, per concept]
        A1[Close baseline, exchange rates, cascade budgets] --> A2[Discipline reviews in parallel]
        A2 --> A3[Checker attacks]
        A3 --> A4[Change control board]
        A4 --> A5[Numeric optimisation of continuous variables]
        A5 --> A1
    end
    LOOP --> G1[G1 Concept down-select]
    G1 --> G2[G2 Baseline review]
```

1. **G0, requirements freeze.** The requirements agent drafts requirements and objective from the human's brief.
   The certification agent confirms the basis. The human approves.
2. **Concept generation.** The integrator asks each discipline for architecture options and assembles three to
   five distinct concepts (for example, single tractor, twin wing tractors, wing tractors plus pusher).
3. **Design loop**, run per concept:
   1. The integrator closes the baseline, computes exchange rates and cascades budgets.
   2. Discipline agents review in parallel. Each reports against its budget and raises change requests or findings.
   3. The checker attacks the baseline and the open change requests.
   4. The change control board decides (section 9).
   5. The integrator re-optimises the continuous variables numerically for the accepted architecture and assumptions.
   6. The new baseline is stored.
4. **Convergence.** A concept is converged when the objective changes by less than a set tolerance over two
   loops, no accepted change request is pending, and no `error` rule is open. A loop limit stops runaway cost.
5. **G1, down-select.** Concepts are compared on the objective at P50, constraint compliance at P90, and risk
   (count and variance share of unreviewed assumptions). The human chooses.
6. **G2, baseline review.** The checker's findings are all answered; the human signs off the baseline.

## 9. Negotiation

### 9.1 Budgets

The integrator sets a target and margin per owner: mass by component group, zero-lift drag by component,
installed power, mission energy. Agents report actual against target every loop. An overrun must come with a
change request or a request for budget from another owner.

### 9.2 Exchange rates

Computed by `exchange_rates` at each baseline, for example:

- kg of MTOM per kg of empty mass (the growth factor);
- change in objective per drag count, per percent of propulsive efficiency, per Wh/kg of pack;
- change in objective per knot of stall speed or metre of take-off distance.

Any proposal is converted to the objective through these rates before the board sees it.

### 9.3 Change request

| Field | Contents |
|---|---|
| Proposer, role profile version | |
| Change | Deltas to `architecture`, `variables` bounds, or ledger entries |
| Rationale and evidence | Text plus citations |
| Claimed effect | From `what_if` or `sweep` tool calls, by call id |
| Affected owners | Disciplines whose budgets move |
| Risk | New unreviewed assumptions introduced |

### 9.4 Decision rules

1. The integrator re-runs the claimed effect independently.
2. Reject if any hard constraint fails at the required percentile, or the certification agent vetoes.
3. Accept if the objective improves by more than the noise threshold and affected owners have no unanswered finding.
4. Competing change requests are ranked by objective gain per unit of added risk.
5. A change that needs a `proposed` ledger entry is parked until the entry is reviewed.
6. Escalate to the human: requirement changes, vetoes the integrator disputes, checker findings the integrator disputes.

## 10. Research loop

| Step | Detail |
|---|---|
| Trigger | Rule C6 (an assumption above 10% of variance), a checker finding, an agent request, or a parked change request |
| Ticket | Hypothesis, the ledger entry it concerns, its current variance share, what result would change the design |
| Work | Literature and data search; every claim carries a fetched source and quoted passage |
| Dossier | Evidence table with tiers, conflicts between sources, recommendation, proposed value and range |
| Gate | Human reviews; the ledger entry becomes `reviewed` or `rejected` |
| Follow-through | Parked change requests are released; the next loop uses the new entry |

Tickets are prioritised by variance share times exchange rate, so effort goes where it changes the design most.

## 11. Uncertainty and margins

- Weights already carry P10/P50/P90 from `hs1_weights`. The Monte Carlo closure extends this to MTOM and pack.
- Ledger distributions feed the same Monte Carlo, so performance outputs also get percentiles.
- Default policy, set in `objective`: optimise at P50, meet hard constraints at P90, hold explicit mass margin.
- Risk is reported per baseline as the variance share held by unreviewed assumptions.

## 12. Validation

| Test | Method | Pass criterion (to be set at G0 of the build) |
|---|---|---|
| Kernel regression | `python3 -m eacsize verify`, `WeightEstimation` tests | Unchanged |
| Reconstruction | Give the team only the requirements of a flown aircraft (Velis Electro, Risen and others in the fleet database) | MTOM, wing area, power and pack within a tolerance band of the real aircraft |
| Hold-out | Reconstruction on an aircraft excluded from calibration and from agent memory | As above |
| Ablation A | Kernel plus numeric optimiser, no agents | The team must beat it on objective or on constraint compliance |
| Ablation B | One agent with all tools | The team must beat it, or the team is not worth its cost |
| Repeatability | Same brief, several seeds | Spread of the converged objective within a set band |
| Audit | Sample results and trace each to tool calls and reviewed ledger entries | 100% traceable |

## 13. Risk controls

| Risk | Control |
|---|---|
| Agents invent numbers | P1, P2; results section is tool-written only |
| Consensus without scrutiny | Independent checker; integrator re-runs every claimed effect |
| Local optimisation by each discipline | Budgets and exchange rates; single objective |
| Fabricated citations | Researcher must fetch and quote; human review gate |
| Non-reproducible runs | Tool-call log, seeds, content hashes, role profile versions |
| Runaway cost | Loop limit, parallel reviews only where independent, cheaper models for routine reviews |
| Agents exceed kernel validity | Rule C7 (extrapolation) and method validity ranges in `methods/`; checker flags |
| Thin toolbox produces talk, not analysis | Kernel gaps in section 14 are built before the agent that needs them |

## 14. Kernel gaps

In priority order. Each is deterministic code with tests, built before the dependent agent goes live.

| Gap | Needed by | Note |
|---|---|---|
| Generic aircraft config | All | `hs1_weights` carries HS1 naming and defaults; a neutral project config with HS1 as one preset |
| Stability and control | Flight mechanics | Static margin, trim, rotation and tail sizing, CG envelope limits; today only tail volume coefficients |
| Numeric optimiser | Integrator | Bounded, constraint-handling, over `close` |
| Multi-mission evaluation | Requirements | Today one mission profile per run |
| Propeller model | Propulsion | Efficiency against advance ratio; today constant |
| Battery model | Propulsion | Voltage sag, power fade with state of charge, thermal; today constant specific energy |
| Propulsion-airframe interaction | Aerodynamics | Slipstream effects on lift and drag for distributed propulsion |
| Operating cost in the loop | Requirements | Port from `risen_eas.py` |

## 15. Implementation

```
DesignTeam/designteam/
  state.py, fieldmap.py   design state schema, store, hashing, mapping to kernel inputs   (built)
  ledger.py               assumption ledger, review workflow                              (built)
  tools.py, log.py        L1 tool API over eacsize and hs1_weights, tool-call log         (built)
  verify.py               Phase 0 acceptance                                              (built)
  optimise.py             bounded numeric optimiser                                       (built)
  validation.py           reconstruction cases, Ablation A                                (built)
  tickets.py, ui.py       research tickets, ledger review screen                          (built)
  agents/                 runtime, providers, integrator, researcher, discipline agents, checker; one directory per role  (built)
  reviews.py, process.py  change requests and findings; design loop, change control board, concepts, down-select  (built)
```

- **Runtime:** a tool-use loop per agent over the Anthropic Messages shape, served by the Anthropic Python SDK or by OpenRouter through a translating client (`agents/runtime.py`), chosen over the
  Claude Agent SDK because the agents need only the designteam tools, and the loop must log every turn and end
  on a validated submission. One profile per role, tools in-process, the orchestrator as plain Python that calls
  agents at defined steps. The process in section 8 is code, not an agent conversation.
- **Models:** the most capable model for integrator, checker and researcher; a cheaper one for routine reviews.
  Chosen per role profile.
- **Python:** 3.10 or later, matching `hs1_weights`. `eacsize` stays standard-library only.

## 16. Build phases

| Phase | Deliverable | Acceptance |
|---|---|---|
| 0 | Design state, ledger, tool API, tool-call log, generic config | Existing presets round-trip through the design state and reproduce stored runs exactly |
| 1 | Numeric optimiser; Ablation A baseline; reconstruction cases | Reconstruction results recorded for the no-agent baseline |
| 2 | Integrator and researcher agents; ledger review screen | One research ticket taken end to end; Ablation B recorded |
| 3 | Stability and control kernel; discipline agents and checker in review mode | Agents raise change requests on a fixed baseline; every claimed effect reproduces |
| 4 | Change control board, budgets, full design loop | Team beats Ablations A and B on reconstruction and hold-out |
| 5 | Multi-concept exploration and down-select; remaining kernel gaps | A new design brief taken from G0 to G2 |

## 17. Decisions needed

| # | Decision | Default assumed here |
|---|---|---|
| A1 | Objective function for a generic tool | Set per project at G0; no global default |
| A2 | Percentile for constraint compliance | P90 |
| A3 | Who reviews ledger entries | The project owner |
| A4 | Whether `hs1_weights` is renamed or wrapped for generic use | Wrapped, with HS1 as a preset |
| A5 | Aircraft classes in scope | Battery-electric, 1 to 4 seats, within the certification bases already modelled |
