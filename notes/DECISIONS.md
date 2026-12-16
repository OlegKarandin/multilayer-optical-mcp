# Decisions and rejected ideas: multilayer-optical-mcp

_One or two lines each, newest first within a section. Source = where the decision is recorded. The contract
rules are in `CLAUDE.md` and are not repeated here. Decisions about the network model are in the simulator's
notes/DECISIONS.md. "Project memory" = Claude's local notes. Before 2026-08-15 the server and the simulator were
one repository. The plans, designs and logs named as sources were removed on 2026-12-16; those up to 2026-07-19 are
still in the simulator's git history (its notes say how to read them)._

## Decisions in force
- 2026-12-16 — The server moves to simulator v0.3.0; the storm benchmark stays on v0.2.3 with the server as it was
  (commit `4a53150`). It replaces "stay on v0.2.3" of the same day. Why: the benchmark's saved networks and results
  belong to v0.2.3, the fixes are wanted here. Source: user; the pinned commit is Claude's choice, it is what the
  benchmark's GitHub tests installed.
- 2026-12-16 — Every tool returns an error record for an unknown name instead of raising, from simulator v0.3.0 on (first
  planned for when work on the client resumes). Why: the client is pinned to the older server, so it does not see the
  change. It includes tools that answered a typo as if it were harmless, such as `get_affected_services`. Source: user;
  the last part is Claude's reading of "every".
- 2026-12-16 — `master` no longer requires signed commits. Why: local commits are unsigned, so every push had to bypass
  the rule. Source: user.
- 2026-12-16 — A plan is rejected if any step on the way breaks something, even if the end state is fine. Why: it
  protects live traffic; light the replacement first. Source: user.
- 2026-12-16 — `commit_plan` validates the plan again by itself. Why: the network may have changed since the last
  check. Source: user.
- 2026-12-16 — Protection capacity is fully reserved: two services never share backup capacity. It uses more capacity
  than shared protection; name it as a modelling assumption in a paper. Source: user.
- 2026-12-16 — Risk groups accept names the network does not know (a power station, say), but `define_risk_group` lists
  them in its answer (`unknown_asset_ids`), so that a typo shows. Source: user.
- 2026-12-16 — No tool creates a service: the agent moves traffic, it does not invent demand. Source: user.
- 2026-12-16 — Single changes (`provision_lightpath`, `teardown_lightpath`, `set_modulation_format`) ignore damage that
  was there before the call; only new harm to other assets refuses them. Why: after a failure even a repair was
  refused. Source: user.
- 2026-12-16 — `recompute_qot_under_loading` answers a what-if question and does not save its result. Why: the
  question alone could take a working lightpath down. Source: user.
- 2026-12-16 — The server bugs found on 2026-12-16 are fixed on their own branch, each with a test, and misleading
  tool descriptions are corrected. Simulator bugs are handed to the simulator repo. Source: user.
- 2026-12-16 — The end-to-end test sets older problems aside with `baseline="standing"`. It replaces the choice of
  2026-07-27 to repair every violation in the network first; that option did not exist then. Source: user.
- 2026-12-16 — Old plans and reviews whose content the notes now hold are removed, after a backup. Source: user.
- 2026-08-24 — Plans, designs and reviews stay out of git; only code and main documents are committed. Source:
  simulator commit `f2ff8d2`; user's global instructions.
- 2026-08-15 — Server and simulator are separate repositories, and the server installs a simulator tag. Why: the
  simulator is usable without MCP, and each repo stays small. Source: repo-split plan, project memory.
- 2026-08-04 — `provision_lightpath`, `teardown_lightpath` and `set_modulation_format` check themselves first and are
  refused only if they harm *other* assets. Their own direct effects (the mode does not work, the traffic they
  carried drops, their own link overloads) are reported, not blocked. Why: tearing down a lightpath in use can be
  intended. Capacity reserved for protection on their own link still refuses. They need no `confirm`. Source: user, project memory.
- 2026-08-04 — `compute_restoration` brings back the working path only and sets `protection_pending`; protecting the
  service again is a second step by the caller. Source: user, project memory.
- 2026-08-04 — Disjointness results say whether `level` had any effect (`level_applied`), because it has none for
  the `srlg` and `risk_group` bases. Source: user agreed, project memory.
- 2026-07-30 — Tools that change the network return full diagnostics and warnings: "these outputs will be processed
  by an LLM agent. More outputs, the better". Source: user, work log of the audit follow-ups (local).
- 2026-07-30 — The check for an occupied wavelength sits in the `provision_lightpath` tool, not in the simulator's
  `add_lightpath`. Why: `validate_plan` must be able to build a clash on its copy in order to report it. Source:
  same work log, "locked in with the user".
- 2026-07-24 — `avoid.risk_groups` matches runtime risk groups only; design-time groups go under `avoid.srlgs`.
  Breaking change on purpose: one key for both avoided too much when names collided. Source: open-work list,
  section 6; plan of 2026-07-24.
- 2026-07-14 — Building a loaded network is an offline job, never a tool. Why: the server works on a network that is
  already operating. Source: user corrected the first draft, project memory.
- 2026-07-13 — One tool, `route_service`, covers first-time routing and restoration. It returns a ranked menu and
  changes nothing; `compute_restoration` stays as a thin wrapper so that its name survives. Source: design of
  2026-07-13, "decisions locked".
- 2026-06-14 — Restoration lists candidates for one service at a time, including partial ones with their shortfall.
  The agent picks, orders the services and commits. Source: approved design of 2026-06-14, "locked during
  brainstorming".
- 2026-06-06 — `simulate_ip_routing` only adds up traffic on the paths services already have; it never routes.
  A service is the one unit of demand, and the traffic matrix is derived from it. Source: "with the user", plan
  of 2026-06-06 for the IP layer.
- 2026-06-02 — Signal-quality tools return a short result plus a `result_id`; `get_qot_breakdown` gives the detail
  per element. Why: the agent must see where a path fails, not only that it does. Source: agreed during planning,
  plan of 2026-06-02.

## Rejected or tried and failed (do not propose again without new evidence)
- 2026-12-16 — Using the simulator's estimate of signal quality (`increment_cache`) in the routing tools. Why not: it is
  about 3 times faster, but results differ from the exact ones by up to 0.43 dB, some modes and the order of some
  routes change, and the answer depends on earlier calls (measured on `german_17` and the client's networks).
  Source: user's condition that results match.
- 2026-12-16 — A heatwave end-to-end test here (planned 2026-07-26). Why not: the client tests its heat case against
  this server. Source: user.
- 2026-08-04 — Refusing a single change on *any* violation. Why not: it blocked legitimate changes (two existing
  tests broke). Source: user confirmed the narrower rule, project memory.
- 2026-08-04 — Making `level` filter SRLGs or risk groups. Why not: some levels would then miss real shared risk.
  Use `basis="union"`. Source: user agreed, project memory.
- 2026-07-30 — Forcing `validate_plan` plus `confirm` on every single-change tool. Why not: it turns one action into a
  plan. The narrower check of 2026-08-04 came instead. Source: user, same work log.
- 2026-07-13 — Counting a shared wavelength as shared risk in disjoint routing. Why not: disjointness is about
  physical equipment; the wavelength is chosen when lighting. Source: design of 2026-07-13.
- 2026-06-06 — Letting `simulate_ip_routing` recompute shortest paths after a change. Why not: it hides a routing
  policy inside a read tool, and "who rides this lightpath" stops having a stable answer. Source: plan of
  2026-06-06 for the IP layer.
