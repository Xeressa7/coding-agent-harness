# Multi-agent coding delegation: cross-source evidence, disagreements, and design rules for Openhood Kadro

Prepared 2026-12-28. Scope: when a coding-agent leader should delegate to subagents, how to brief and isolate them, how to verify, how to route models, and how to account for cost. Sources are public vendor guidance, docs, and arXiv papers; Openhood's own demo runs are used only in §10 and are labelled as n=1 observations.

Confidence notation: **[P]** peer-reviewed/preprint with reported experiments; **[V]** vendor engineering/guide, plausible but selectively reported; **[D]** docs/opinion without controlled evidence; **[I]** internal Openhood observation (not a controlled experiment).

---

## 0. Bottom line

1. **Delegation pays when work is genuinely parallelizable or compressible, not merely when a task is large.** Anthropic's own multi-agent research win (+90.2% over single agent) came on breadth-first research and cost ~15× chat tokens; Anthropic explicitly says most coding tasks have fewer parallelizable parts [Anthropic-MAS]. Google's controlled study finds +80.9% on parallelizable financial reasoning but −39% to −70% on sequential planning, and independent parallel agents amplifying errors 17.2× versus 4.4× with a centralized orchestrator [Google-Scaling]. [P/V]
2. **The strongest coding use of a subagent is a fresh, read-only reviewer plus a cheap read-only researcher.** Claude Code's own list of when subagents pay off is: independent parallel work, keeping long output out of the main context, a reviewer that has not seen how the code was written, and fewer tools [CC-Best]. Start with those; fan-out writers need more discipline. [D/P]
3. **Context isolation is compression, not amnesia.** Isolated subagents return 1,000–2,000-token summaries from tens of thousands of tokens and keep the main context focused [Anthropic-CE]. But workers must receive the *decisions and interfaces* that the conversation already fixed, or they make conflicting assumptions [Cognition]. Isolate research; share decisions (or fork) for implementation. [V/D]
4. **A brief is a contract, not a task title.** Give each part: objective, output format, files/ownership, constraints, interfaces, acceptance checks, evidence requirements, budget, and a stop-and-report rule. Vague briefs caused duplicated work and gaps in Anthropic's system [Anthropic-MAS]; ambiguity and inter-agent misalignment are measurable failure categories in MAST (44% design/spec issues, 32% inter-agent misalignment) [MAST]. [P/V]
5. **Verification must be independent and executable.** A reviewer that has not seen the author's reasoning catches things the author cannot; tests, typechecks, and acceptance runs catch what reading misses. MAST reports that superficial checks pass code that still fails at runtime, while adding a high-level objective verification step improved task success by +15.6% [MAST]. Do not turn verification into unguided debate: homogeneous debate cost 2.1–3.4× more tokens for equal or lower accuracy [Cost-of-Consensus]. [P/D]
6. **Model routing by role is an evidence-backed cost lever.** Claude Code routes simple subagent work to cheaper models and says a same-model reviewer gives "a fresh pair of eyes, but not a smarter answer" [CC-Best]. Heterogeneous role assignment reached up to +44% accuracy over cost-equivalent homogeneous teams, or matched the strongest homogeneous team at up to 12× lower cost; but assigning the wrong model to the bottleneck role hurt by up to 36% [AgentCARD]. Orchestration itself has a capability floor: delegation was usable only on the two strongest tested models [Harness-Effect]. [P/V]
7. **Budget and observability are part of the delegation design.** The orchestration layer can matter more than model choice for cost: changing only orchestration cut cost per task 41% and tokens 38% at quality parity [Harness-Effect]. Yet Openhood's session summary currently omits subagents, hiding the real spend [Openhood report]. Count every agent. [P/I]
8. **Sequential work should not be split into a relay of agents.** A researcher → worker → reviewer → worker → reviewer chain is not fan-out; it pays hand-over and wait costs with no parallelism. Anthropic's synchronous subagents are a known bottleneck [Anthropic-MAS]; Google finds multi-agent variants degrade sequential tasks [Google-Scaling]. Dependent steps belong in one context, or in one resumable worker. [P]
9. **Measure cost per accepted outcome, not number of parts.** Both Openhood demo runs passed tests, but the prompted 6-part run used 6.07M vs 2.68M tokens and 14:48 vs 6:44 [Openhood report]. With run-to-run coding score swings of 2.2–6.0 pp on SWE-bench Verified [Randomness], one run proves nothing about quality; paired, repeated trials and cost-aware metrics are required [AI-Agents-Matter]. [P/I]

---

## 1. Evidence base

| Source | Date | Type | Key contribution |
|---|---|---|---|
| Anthropic, "How we built our multi-agent research system" [Anthropic-MAS] | 2025-06-13 | Vendor engineering [V] | Orchestrator-worker, 90.2% gain on research eval, 15× tokens, prompting/delegation rules, evaluation and tracing |
| Anthropic, "Building effective agents" [Anthropic-BEA] | 2024-12-19 | Vendor engineering [V] | Workflows vs agents; orchestrator-workers and evaluator-optimizer patterns |
| Anthropic, "Effective context engineering for AI agents" [Anthropic-CE] | 2025-09-29 | Vendor engineering [V] | Attention budget; subagent summaries as compression |
| Claude Code docs, "Create custom subagents" [CC-Subagents] | accessed 2026-12-28 | Product docs [D] | Fresh isolated context; what a subagent loads; fork behavior; limits; accounting |
| Claude Code docs, "Orchestrate teams of Claude Code sessions" [CC-Teams] | accessed 2026-12-28 | Product docs [D] | Subagents vs teams; when parallel teams pay; same-file/sequential caveats |
| Claude Code docs, "Best practices" [CC-Best] | accessed 2026-12-28 | Product docs [D] | When subagents pay/cost; fresh reviewer; "skip style"; evidence; `/usage` by subagent |
| Cognition, "Don't Build Multi-Agents" [Cognition] | 2025-06-12 | Position essay [D] | Share context and full traces; actions carry implicit decisions; single-thread reliability |
| OpenAI, "A practical guide to building agents" [OpenAI-Guide] | Apr 2025; page updated 2026-01-15 | Vendor guide [V] | Maximize single agent first; manager vs decentralized patterns; split on complex logic/tool overload; max turns |
| Google Developers Blog, "Architecting efficient context-aware multi-agent framework" [Google-ADK] | 2025-12-04 | Vendor engineering [V] | Context as compiled view; scope by default; agents-as-tools vs transfer; context bloat |
| Google Cloud, "Choose a design pattern for your agentic AI system" [Google-Patterns] | accessed 2026-12-28 | Vendor architecture guide [D] | Start single-agent; sequential/parallel patterns; cost/latency trade-offs |
| "Towards a Science of Scaling Agent Systems" [Google-Scaling] | arXiv 2512.08296; v1 2025-12-09, v3 2026-04-08; blog 2026-01-28 | Empirical [P] | 180 configurations; parallel +80.9%, sequential −39 to −70%; error amplification; tool-coordination tax |
| "Why Do Multi-Agent LLM Systems Fail?" (MAST) [MAST] | arXiv 2503.13657; v1 2025-03-17, v3 2025-10-26 | Empirical [P] | 1642 traces; 14 failure modes; 41–86.7% failure rates; verification interventions |
| "Do More Agents Help?" (BenchAgent) [BenchAgent] | arXiv 2606.05670; v1 2026-06-04, v2 2026-10-09 | Empirical [P] | 6 MAS vs single controller across 10 benchmarks with token accounting |
| "The Harness Effect" [Harness-Effect] | arXiv 2607.06906; v1 2026-07-08, v2 2026-10-05 | Empirical, vendor-authored [P] | Orchestration vs model cost; quality parity; capability floor for delegation |
| "Specialize Roles, Mix Deployments" (AgentCARD) [AgentCARD] | arXiv 2606.20629; 2026-05-28 | Empirical [P] | Role-aware accuracy/cost frontier; heterogeneous teams; bottleneck roles |
| "The Cost of Consensus" [Cost-of-Consensus] | arXiv 2605.00914; 2026-04-29 | Empirical [P] | Homogeneous debate: sycophancy, 2.1–3.4× tokens, worse/equal accuracy |
| "Agentless" [Agentless] | arXiv 2407.01489; v1 2024-07-01, v2 2024-10-29 | Empirical [P] | Simple localize–repair–validate pipeline beat open-source agents on SWE-bench Lite at $0.70 |
| "AI Agents That Matter" [AI-Agents-Matter] | arXiv 2407.01502; 2024-07-01 | Position/analysis [P] | Accuracy-only evaluation rewards complexity; optimize cost+quality jointly |
| "TRAIL" [TRAIL] | arXiv 2505.08638; 2025-05-13, v3 2025-06-23 | Dataset [P] | Error taxonomy for agent traces; best model only 11% at trace debugging |
| "On Randomness in Agentic Evals" [Randomness] | arXiv 2602.07150; 2026-02-06, v3 2026-03-25 | Empirical [P] | SWE-bench Verified single-run swing 2.2–6.0 pp; repeat and power analysis needed |

Openhood sources used in §10: `src/openhood/prompts/subagents.md`, `src/openhood/prompts/roles/*.md`, `src/openhood/core/crew.py`, and `reports/kadro-demo-2026-12-28/README.md` (plus `chatgpt-degerlendirme.md`).

---

## 2. When delegation pays, and when it hurts

### 2.1 Conditions that support delegation

- **Independent subproblems / breadth-first search.** Anthropic's research agent decomposes a query into simultaneous explorations; 3–5 subagents in parallel plus parallel tool calls cut research time by up to 90% on complex queries [Anthropic-MAS]. Google's controlled comparison finds centralized multi-agent coordination +80.9% on parallelizable finance reasoning [Google-Scaling].
- **Context compression.** A subagent can read tens of thousands of tokens and return a 1–2k-token summary, keeping the lead's attention budget for synthesis [Anthropic-CE, Anthropic-MAS]. Claude Code's Explore agent exists for this: keep search results out of the main transcript [CC-Subagents].
- **Fresh eyes on a finished change.** Claude Code lists "a reviewer that hasn't seen how the code was written" as a first-class reason to spawn a subagent, and its `/code-review` runs in a fresh subagent that has not seen the conversation [CC-Best]. The clean Openhood run's reviewer found two Windows-specific bugs that the author's own context missed [Openhood report].
- **Cheap, narrow work.** Routing simple subagent jobs to a smaller model controls cost; Claude Code suggests Haiku for tasks like collecting files that import a module [CC-Best].
- **A clear split with stable interfaces.** OpenAI's manager pattern keeps one agent in control and delegates narrow tasks as tools; it is the recommended pattern when one agent should retain workflow ownership and user access [OpenAI-Guide]. Anthropic's orchestrator-workers pattern is explicitly suggested for coding changes spread across multiple files when subtasks are not predictable in advance [Anthropic-BEA].

### 2.2 Conditions that predict failure or waste

- **Sequential dependencies.** Google's sequential tasks (PlanCraft) degraded 39–70% under every multi-agent variant tested, because communication overhead fragmented the reasoning [Google-Scaling]. Anthropic notes most coding tasks have fewer truly parallelizable tasks than research and that agents are "not yet great at coordinating and delegating to other agents in real time" [Anthropic-MAS].
- **Conflicting implicit decisions.** Cognition's Flappy Bird example: two subagents build a background and a bird that do not fit together; the merger inherits the inconsistency. "Actions carry implicit decisions, and conflicting decisions carry bad results" [Cognition].
- **Superficial verification.** MAST finds verifiers commonly check compilation or leftover TODOs while missing runtime behavior; verification-related failures (premature termination, no/incomplete verification, incorrect verification) total about 23.5% of annotated failure instances [MAST].
- **Unguided multi-agent debate.** Homogeneous 7–8B agent teams showed sycophantic conformity up to 85.5%, contextual fragility up to 70%, and an oracle gap up to 32.3 pp, while consuming 2.1–3.4× more tokens than isolated self-correction for equal or lower accuracy [Cost-of-Consensus]. Scope limitation: small open models, reasoning benchmarks, not coding; treat as a warning about unstructured debate, not about every specialist review.
- **Too many agents.** Anthropic's early system spawned 50 subagents for simple queries and searched endlessly; explicit effort-scaling rules fixed this [Anthropic-MAS]. In BenchAgent, five of six multi-agent workflows trailed a single controller in pooled accuracy while spending up to 4.34× the tokens [BenchAgent].
- **The "more agents" myth.** Google's 180-configuration evaluation challenges the assumption that adding agents reliably helps; the optimal architecture depends on task decomposability and tool density [Google-Scaling]. OpenAI's guide likewise says maximize a single agent first and add agents only when complex logic or overlapping tools make one prompt unwieldy [OpenAI-Guide].

### 2.3 Coding-specific evidence

- **Simple pipelines can beat complex agents.** Agentless (localize → repair → validate) reached 32.00% on SWE-bench Lite at $0.70 per issue, outperforming the open-source software agents of its time; the lesson is that a disciplined, inspectable sequence with a validation phase can be stronger than elaborate autonomy [Agentless]. Caveat: 2024 benchmark and models; use as a design prior, not a claim about 2026 agents.
- **Harness-level gains are large.** The Harness Effect changed only orchestration and cut blended cost/task 41% and tokens 38% at quality parity (0.78 → 0.81, n=22); it also found subagent delegation was reliably usable only on the two strongest tested models (0.85–0.86) [Harness-Effect]. Caveat: single vendor-authored study, 22 enterprise tasks; directional.
- **Quality is model-dependent.** The same paper found harness quality gain correlates with baseline model capability (r=0.99): stronger models convert structure into quality, weaker models can be burdened by it [Harness-Effect]. A crew is not a substitute for a capable leader.
- **Do not read "parallel" from file count alone.** Disjoint files are necessary, not sufficient; changes that share an interface, a registry, a naming decision, or a data shape are dependent even if the file paths differ [Cognition; Anthropic-MAS].

---

## 3. Context: isolate or share?

This is the sharpest disagreement in the sources.

- **Isolation camp:** Anthropic treats context as a finite attention budget; subagents exist to explore with clean windows and return condensed results, avoiding context rot in the lead [Anthropic-CE]. Google ADK makes "scope by default" a principle: every model call and subagent sees the minimum context required; if an agent passes its full history down, context explodes [Google-ADK]. Claude Code's non-fork subagent starts with a fresh context window, does not see conversation history, and receives a delegation message plus system prompt, project instructions, and git status [CC-Subagents].
- **Sharing camp:** Cognition argues you should share context and full agent traces, not just individual messages, because actions carry implicit decisions; isolated agents will make inconsistent assumptions [Cognition].

**Resolution:** share *decisions*, not *transcripts*.

| Work | Context policy | Evidence |
|---|---|---|
| Read-only research, search, log scanning | Isolated fresh context; ask for 1–2k-token answer with file:line and unknowns | Anthropic 1–2k summaries; Claude Code Explore keeps output out of main [Anthropic-CE, CC-Subagents] |
| Implementation with settled spec | Fresh context, but brief must include interfaces, names, conventions, prior decisions, acceptance; leader owns integration | Cognition's implicit-decisions failure; Google "agents as tools" no history [Cognition, Google-ADK] |
| Implementation where decisions live in the conversation | Fork/session continuation or a decision ledger; full trace only when needed | Claude Code fork inherits conversation and shares parent prompt cache; costs less than fresh for same-context tasks [CC-Subagents] |
| Parallel writers | Disjoint write sets + frozen interface contract + no shared mutable files; leader integrates | Anthropic parallel guidance; Cognition conflict risk [Anthropic-MAS, Cognition] |
| Review | Fresh context, given spec + diff + test evidence, not the author's reasoning | Claude Code specifically values a reviewer that hasn't seen how code was written [CC-Best] |

Google's two handoff modes are useful vocabulary: **Agents as Tools** (focused prompt, no history) and **Agent Transfer** with scoped `include_contents` (full or none; the subagent gets a view over the session and can continue work) [Google-ADK]. Openhood's current subagents are "agents as tools"; adding a fork/continue mode is worth prototyping for implementation parts that need conversational decisions.

---

## 4. The brief: required fields and why

Anthropic's earliest failure was vague delegation ("research the semiconductor shortage"): subagents duplicated work, left gaps, and misinterpreted scope. The fix was to give every subagent an **objective, output format, guidance on tools/sources, and clear task boundaries** [Anthropic-MAS]. Claude Code adds: the child does not see the conversation, so the delegation message must stand alone; project rules reach it through CLAUDE.md, but a rule that *must* reach it should be restated in the prompt [CC-Subagents]. OpenAI's instruction guidance is the same: break tasks into clear steps, define specific actions and outputs, and capture edge cases [OpenAI-Guide].

### 4.1 Minimum brief (all roles)

```text
TITLE: <short, unique; visible in the UI>
ROLE: researcher | worker | designer | reviewer
GOAL: <1–3 sentences; what outcome the user will see>
DONE WHEN: <acceptance criteria; executable check + rubric>
FILES:
  read: <paths/globs>
  write: <exclusive ownership; worker only>
  do-not-touch: <paths/globs>
DECISIONS: <interfaces, names, data shapes, style/design tokens, prior conclusions>
CONSTRAINTS: <must / never; restate project rules that must bind this part>
EVIDENCE: <repro, failing test, logs, screenshots, commands the result must satisfy>
REPORT: <schema below>
BUDGET: <max steps/turns/tokens/time; return partial at limit>
IF BLOCKED: stop and report; do not guess, widen scope, or touch other files
```

Why each field:
- **Goal + done-when:** MAST's largest category is system-design/specification failure (FM-1.1 task requirements 11.8%, FM-1.5 not recognizing completion 12.4%); Anthropic's vague briefs produced duplicates and gaps [MAST, Anthropic-MAS].
- **Files/ownership:** parallel workers must not collide; "separate files" is the minimum condition, not a guarantee of independence [Anthropic-MAS, openhood prompt].
- **Decisions/interfaces:** prevents conflicting implicit choices; if the decisions are too large to write, use a fork instead [Cognition, CC-Subagents].
- **Acceptance + evidence:** gives the reviewer and leader something objective to check; MAST finds "no/incomplete verification" and "incorrect verification" together ~17.3% [MAST].
- **Budget + stop rule:** prevents the 50-subagent failure mode; OpenAI's run loop includes a maximum-turn exit condition [Anthropic-MAS, OpenAI-Guide].

### 4.2 Report schemas

Worker/researcher/designer:
```text
status: done | partial | blocked
changed_or_found: [{path, what, why}]
evidence: [{command_or_check, result}]   # or "not run; must run"
unverified: [...]
open_questions: [...]
next: ...
```
Reviewer:
```text
verdict: pass | changes
checked: [acceptance criterion ids]
blocking: [{file, line, issue, failing_scenario}]
non_blocking: [{file, line, suggestion}]   # optional, not to be applied automatically
not_checked: [...]
```
Claude Code's review guidance is explicit: review against the spec, report gaps that affect correctness, and **skip style**; "a reviewer that's asked to find problems will always find something" [CC-Best]. Making the verdict and blocking/non-blocking split explicit is how to prevent review from becoming an unbounded improvement loop.

---

## 5. Verification and review loops

- **Independent reviewer, fresh context.** `/code-review` runs in a fresh subagent that hasn't seen the conversation; `/verify` runs the app and looks at the result [CC-Best]. Anthropic's evaluator-optimizer pattern is appropriate when evaluation criteria are clear and iterative refinement adds value [Anthropic-BEA].
- **Executable checks beat reading.** MAST's intervention adding a high-level objective verification step improved task success +15.6% on ProgramDev; systems with explicit verifiers had fewer total failures, but verifiers still missed runtime bugs when they only checked compilation or TODOs [MAST]. Claude Code tells users to ask for evidence (command and output, or screenshot), not "all tests pass"; and to use harness-enforced Stop hooks for checks that must never be skipped [CC-Best].
- **Keep review narrow.** Scope review to the acceptance criteria and correctness; classify findings blocking vs non-blocking; cap rework at one cycle, then the leader decides. This follows from Claude Code's "skip style" warning and from the Cost of Consensus evidence against open-ended debate [CC-Best, Cost-of-Consensus].
- **No unguided debate/voting.** Homogeneous debate added tokens and induced conformity; isolated self-correction had a better cost-accuracy trade-off [Cost-of-Consensus]. If multiple solutions are sampled, gate them with tests rather than letting agents vote.
- **End-state evaluation.** Anthropic evaluates whether the agent achieved the correct final state rather than whether it followed a prescribed path [Anthropic-MAS]. For Openhood this matches the user's acceptance-trial rule: run the feature in a real project with a real model and read the output; unit tests are not the finish line.
- **Trace debugging is hard.** TRAIL's best model scored 11% on localizing errors in agent traces [TRAIL]. Do not plan to debug multi-agent failures by throwing the transcript at an LLM afterward; instrument structured events as you run.

---

## 6. Model routing by role

Evidence:
- **Same model is not a quality upgrade.** Claude Code: by default a subagent runs the same model (or smaller); "You get parallelism or a fresh pair of eyes out of it, but not a smarter answer" [CC-Best].
- **Heterogeneous roles help, direction matters.** AgentCARD finds heterogeneous planner–executor teams on the cost–accuracy frontier: up to +44% accuracy versus cost-equivalent homogeneous teams, or match the strongest homogeneous team at up to 12× lower per-task cost; reversing the assignment can reduce accuracy by 36%; the bottleneck role differs by domain [AgentCARD].
- **Cheap models for cheap work.** Anthropic's research system used Opus 4 lead + Sonnet 4 subagents to outperform single Opus 4 by 90.2% [Anthropic-MAS]. Claude Code routes simple subagent work to Haiku and restricts tools for reviewers [CC-Best].
- **Orchestration needs a capable leader.** The Harness Effect found delegation reliable only on the two strongest models tested; weaker models can be burdened by orchestration structure [Harness-Effect].
- **OpenAI's downshift rule:** prototype with the most capable model to establish a baseline, then replace with smaller models where accuracy holds; set evals first [OpenAI-Guide].

**Recommended Kadro routing (aligned with the user's role rules):**
- **Leader:** strongest reasoning model available for the session; do not enable fan-out on a weak leader model.
- **Worker (implementation/tests):** mid-tier fast model for ordinary work; escalate to the strong model for risky work (money, security, data isolation, irreversible writes), per user rule.
- **Researcher (read/search/summarize):** cheapest model that can faithfully summarize; read-only.
- **Reviewer:** independent and at least as strong as the strongest author on that diff; for risky work, a separate strong model. Do not let the reviewer be weaker than the worker.
- **Designer:** creative/design-capable model; used only when interface decisions are unsettled (skip if DESIGN.md already answers them).
- **Effort:** scale effort (not just model) to task risk; do not let a cheap model compensate with 3× the turns if a stronger model would finish in one pass.

---

## 7. Budgets, cost, and observability

- **Token economics.** Anthropic: agents use ~4× chat tokens; multi-agent systems ~15×; token usage alone explained 80% of BrowseComp variance (with tool calls and model choice, 95%) [Anthropic-MAS]. That was a research benchmark; do not assume token spend buys coding quality the same way.
- **Harness > model for cost.** Changing only orchestration cut cost/task 41%, tokens 38%, wall time 44% at quality parity; the orchestration layer's cost effect exceeded the full spread of model prices in that workload [Harness-Effect]. Implication: reduce context replay, compact, scope tool schemas, and avoid unnecessary part spawns before optimizing model choice.
- **Accuracy-only evaluation hides waste.** "AI Agents That Matter" argues agent benchmarks reward needlessly complex and costly agents; evaluate accuracy and cost jointly, use holdouts, and report reproducibility [AI-Agents-Matter]. BenchAgent adds token accounting across workflows and finds large token multipliers for no pooled gain [BenchAgent].
- **Accounting must include every agent.** Claude Code docs state subagents send their own requests and count toward the same usage limits as the main conversation, and `/usage` breaks usage down by subagent [CC-Subagents, CC-Best]. Openhood's session header currently excludes subagent tokens/steps/cost (e.g., $0.59 shown vs $1.23 crew total), which makes the cheaper-looking run the more expensive one [Openhood report]. Fix this before drawing cost conclusions.
- **Caps are design parameters, not afterthoughts.** OpenAI's run loop can terminate on a maximum number of turns [OpenAI-Guide]; Claude Code enforces `maxTurns` and can return a partial result at the limit [CC-Subagents]. Anthropic's explicit effort-scaling rules (1 agent/3–10 calls; 2–4 subagents/10–15 calls each; >10 subagents only for complex research) are a template for caps proportional to task size [Anthropic-MAS].

### 7.1 Trace record to emit per part

`task_id`, `part_id`, `role`, `harness`, `model`, `effort`, `started_at`, `ended_at`, `wall_ms`, `steps`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `cost_usd`, `status` (done/partial/failed/stopped), `budget_used_pct`, `rework_of`, `brief_version`, `report_summary`.

Aggregate at task and session level: total tokens, total cost, total steps, wall time, per-role breakdown, reviewer cost share, worker token share, overhead ratio (`subagent_tokens / leader_tokens`), and `cost_per_accepted_task`. Tag failures with MAST codes plus coding-specific tags (bad brief, missing context, conflicting decision, integration conflict, review scope creep, budget breach).

---

## 8. What MAST says about where multi-agent systems fail

MAST analyzed 1,642 traces across 7 MAS frameworks and 4 model families, with 14 failure modes in 3 categories (κ=0.88 human agreement) [MAST]. Reported prevalence in the paper's analysis (sums are approximate due to rounding):

| Category | Modes (prevalence) | Sum | Coding translation |
|---|---|---|---|
| FC1 System design issues | FM-1.1 disobey task requirements 11.8%; FM-1.2 disobey role 1.5%; FM-1.3 step repetition 15.7%; FM-1.4 context loss 2.8%; FM-1.5 not recognizing completion 12.4% | ~44.2% | Vague acceptance; role bleed; loops; lost interface context; "done" called early |
| FC2 Inter-agent misalignment | FM-2.1 conversation reset 2.2%; FM-2.2 wrong assumptions 6.8%; FM-2.3 task derailment 7.4%; FM-2.4 withheld info 0.85%; FM-2.5 ignored input 1.9%; FM-2.6 reasoning–action mismatch 13.2% | ~32.4% | Brief omits a decision; worker assumes; reviewer ignores constraints; plan says one thing, diff does another |
| FC3 Task verification | FM-3.1 premature termination 6.2%; FM-3.2 no/incomplete verification 8.2%; FM-3.3 incorrect verification 9.1% | ~23.5% | Tests never run; superficial checks; reviewer approves a bug |

Intervention case studies: fixing role specification/workflow gave +9.4% task success in ChatDev; adding high-level objective verification gave +15.6% on ProgramDev [MAST]. The paper's warning matters for Kadro: "explicit verifiers" reduce failures but are not a silver bullet if verification is shallow.

---

## 9. Where sources disagree

| Question | Position A | Position B | Evidence and resolution |
|---|---|---|---|
| Fan-out vs single-thread | Anthropic: orchestrator-workers; 3–5 parallel subagents; +90.2% research gain [Anthropic-MAS] | Cognition: single-threaded linear agent; avoid architectures that violate shared context and implicit decisions [Cognition] | Both agree on the mechanism: parallel work only when subtasks are independent and decisions are fully specified. Anthropic itself limits: "most coding tasks involve fewer truly parallelizable tasks than research" [Anthropic-MAS]. Google confirms +81% parallel vs −39–70% sequential [Google-Scaling]. Resolution: fan out for independent read/search/writes, never for dependent chains. |
| Context isolation vs shared trace | Anthropic/Google: clean context, scope by default, summaries are compression [Anthropic-CE, Google-ADK] | Cognition: share full traces; otherwise conflicting assumptions [Cognition] | Different needs: research needs compression; implementation needs decisions. Claude Code fork is a hybrid: inherits conversation and prompt cache, so it costs less for same-context tasks [CC-Subagents]. Resolution: isolate research, share decisions for implementation, fork when decisions live in the conversation. |
| Parallel workers vs sequential single agent | Anthropic/Claude Code: parallel subagents, agent teams, independent components [Anthropic-MAS, CC-Teams] | Cognition: parallelism creates inconsistency; Claude Code in June 2025 never ran subtasks in parallel and usually only asked questions [Cognition] | Claude Code has since added worktrees, parallel subagents, and agent teams, but its own docs still say sequential, same-file, and dependency-heavy work suits a single session/subagents, and teams use significantly more tokens [CC-Teams]. Resolution: parallel only with disjoint ownership and frozen interfaces; use worktrees when overlap is possible; join and verify before integration. |
| More agents vs single agent first | Early "more agents" literature and Anthropic fan-out show gains [Google-Scaling cites it; Anthropic-MAS] | OpenAI: maximize single agent first; multi-agent adds complexity [OpenAI-Guide]; Google: "more agents" often hits a ceiling [Google-Scaling]; MAST: 41–86.7% failure rates [MAST] | Resolution: single agent is the default baseline; add parts when a specific trigger (independent work, context overflow, fresh review) justifies the coordination cost. |
| Debate/multiple reviewers vs one fresh reviewer | Multi-agent debate assumes peer review filters errors [Cost-of-Consensus] | Cost of Consensus: conformity, fragility, 2.1–3.4× tokens; Claude Code: one fresh reviewer with "skip style" [Cost-of-Consensus, CC-Best] | Resolution: one structured, independent review against acceptance criteria plus executable checks; no open-ended debate or plurality voting. |
| Reviewer same model vs stronger model | Claude Code: same model gives fresh eyes, not a smarter answer [CC-Best]; demo reviewer caught real bugs [Openhood report] | AgentCARD/Harness Effect: role assignment and model capability determine quality; heterogeneous teams reach better cost/accuracy [AgentCARD, Harness-Effect] | Fresh context alone is valuable; pay for a stronger reviewer when the change is risky or the reviewer must reason beyond the author's level. |

---

## 10. Openhood Kadro: current state and what the evidence implies

### 10.1 What exists

- `prompts/subagents.md` tells the leader to split when: independent changes in different files (one worker each); an edit needs broad search/reading (researcher first); or a non-trivial change is finished (reviewer). It says do the task alone for a question, a small/single-file change, or dependent steps, because "a hand-over costs more than it saves." It requires a self-contained brief with goal, files, constraints, and what to report; parallel calls must use separate files; background only when there is other work; the leader owns the result, reads the diff, runs tests/checks, and fixes or hands back. Roles: worker, researcher, designer, reviewer; only workers write files; none can run commands [Openhood prompts].
- Crew view already records per-part cost and steps and totals cost across leader+parts [crew.py]. The session header (`tokens`, `steps`, `cost`) does not include subagents, while the crew view does [Openhood report]. This is an accounting bug/mismatch that directly distorts the delegation decision.

### 10.2 The two demo runs (n=1 each, not controlled)

| | Prompted crew run | Clean run (no nudge) |
|---|---|---|
| Task | Same bug: concurrent session close corrupts memory writes; user text explicitly tells the leader to use its crew | Same task without that sentence |
| Parts | 6: researcher → worker → reviewer → worker → worker → reviewer | 1: reviewer only |
| Wall time | 14:48 | 6:44 |
| Total steps | 147 (leader 39) | 65 (leader 55) |
| Total tokens | 6.07M (leader 1.49M) | 2.68M (leader 2.37M) |
| Cost | ~$1.23 (leader ~$0.59; reviewer ~$0.574 across two passes; worker 3 passes ~$0.043; researcher ~$0.029) | $1.138 (leader $0.928; reviewer $0.210) |
| Outcome | Tests pass; 6 changed + 2 new files; +656/−13; `go vet`, `go test`, `-race` pass | Tests pass; 9 files, +534/−8; reviewer found 2 Windows bugs, leader fixed; `go vet`, `go test` pass |
| Notes | Reviewer was called twice; a mistaken `git checkout` wiped a worker's changes and they were reapplied; 19 permission cards | Reviewer cost 18% of total; clean run leader spent more than prompted-run leader |

Observations (not causal claims):
- The 6-part run was a **dependent chain**, not parallel fan-out; no wall-time benefit, while steps and tokens roughly doubled. This matches the sequential penalty in [Google-Scaling] and Anthropic's synchronous bottleneck note [Anthropic-MAS].
- **Cost is hidden by model routing.** 3.14M worker tokens cost $0.043 on a cheap model, while the leader/reviewer on an expensive model dominated cost. Token totals and dollar totals tell different stories; track both, plus quota/cache effects. Reviewer two passes took ~46% of cost; a blocking-only review rule and one rework pass likely reduce that.
- **The clean run does not prove delegation is unnecessary.** It shows that on a single cohesive bug, the leader's context was sufficient and the mandatory reviewer paid off (found 2 Windows bugs). The product promise should be "the crew is used when its conditions are met," not "always more agents."
- **A prompt nudge is a confound.** The 6-part split appeared because the user's sentence ordered it; without it the leader followed `subagents.md` and used 1 part. The prompt rule is doing real work; it needs better observable decision criteria, not more nudges.

---

## 11. Recommended design for Kadro

These are design rules to test; exact caps should be tuned with the evaluation in §12.

### 11.1 Delegation decision

Keep the leader's current rule as the foundation, but make triggers observable and bounded:

| Trigger | Action | Default cap |
|---|---|---|
| Implementation exceeds small work (user rule: ~>2 files or >~30 lines or risky) | One worker owns the change (or several only if §11.2 says independent) | 1–4 workers; total parts ≤5 including reviewer |
| Exploration/reading is broad (multiple areas, or expected to flood leader context) and answer compresses | 1–N researchers, read-only, parallel search; leader edits from the brief | 1–3 researchers; 1 if one search area |
| Non-trivial change finished | 1 fresh reviewer (stronger/independent model when risk warrants); leader runs tests and gives evidence | 1 review pass per change; max 1 re-review after blocking fixes |
| UI work with unsettled design | Designer produces build-ready spec; worker implements | 1 designer, 1 worker |
| Question, small change, dependent steps, no clear acceptance | Leader alone (or same worker resumed sequentially) | 0 extra parts |
| Risky work (money, security, data isolation, irreversible write) | Strong-model worker + separate strong reviewer | No cheap worker; no same-model reviewer if another strong model available |

Hard guard: **do not split solely because files differ.** Split when the sub-results can be produced without waiting on each other *and* the brief can state the interface. If the answer to "what does the other part need to know?" is not writable in a few lines, keep it in one context or fork.

### 11.2 Execution topology

- **Read/search:** parallel, isolated, read-only, short structured reports.
- **Independent writes:** parallel only with exclusive file sets and a frozen interface/contract; use worktrees if any shared file or generated artifact is involved; include worktree path in the brief.
- **Dependent writes:** one worker, sequential; resume/continue the same worker for follow-ups (keeps context and avoids re-briefing). Do not spawn a new worker for each step.
- **Review:** after all parts join and the leader has run checks; reviewer starts fresh with diff + spec + test evidence. Do not run reviewer concurrently with writers on the same files.
- **Join:** leader waits for all parts (or handles partial/timeout explicitly). Background only when the leader has other useful work; collect every part before reporting.

### 11.3 Brief contract

Use the §4 template. Add role-specific lines:

- **Researcher:** "Answer only the questions listed; cite file:line for each fact; list what you could not confirm; do not propose edits."
- **Worker:** "You own only the listed write set. Preserve these interfaces/names. Report what must be run; do not claim tests passed unless you ran them. If the brief is insufficient, stop and list the missing decision."
- **Designer:** "Deliver a spec a worker can build without asking: files/components, layout, states, exact Turkish copy keys, and what you could not check by looking."
- **Reviewer:** "Check against the acceptance criteria; report only gaps that affect correctness or requirements; skip style; each finding needs file:line and a failing scenario; verdict pass/changes; if none, say none."

Project instruction nuance (from Claude Code docs): subagents that load project instructions still may not see task-specific constraints; restate any rule that must bind the child in the brief, or enforce it in the harness [CC-Subagents]. Openhood should verify which project/user instructions reach a child and test it; do not rely on prompt wording alone for hard constraints.

### 11.4 Verification protocol

1. Leader or worker runs tests/checks; leader captures command + output as evidence.
2. Reviewer gets: acceptance criteria, diff, test evidence, relevant files, and explicit "skip style / blocking only".
3. Reviewer's blocking findings go back to the same worker (resume) for one fix cycle; non-blocking suggestions are logged, not automatically applied.
4. Leader re-runs tests and the user-facing acceptance trial (real project, real model) before reporting.
5. For risky work, a second independent reviewer checks the final state; otherwise one review is the default.
6. Do not ask agents to "debate" or vote; tests and acceptance decide.

### 11.5 Budget policy

- Before spawning, leader states a budget plan: parts, model per part, max steps/tokens/cost per part and total. Default total envelope: reviewer-only ≈ +20–40% over leader-only (the clean Openhood run was +23% cost for the reviewer: $0.21 on $0.93); justified fan-out ≤ 2–3×; no silent overrun.
- Per-part hard caps: reviewer 1 pass + at most 1 blocking-fix re-review; researcher search/read budget; worker step/turn cap. On reaching a cap, return partial with what is known — do not retry in a loop (Anthropic "agents continuing when they already had sufficient results"; OpenAI max turns).
- The reviewer budget should be capped as a share of task cost (e.g., warn at 25%); in the prompted run the two reviewer passes were ~46% of cost, largely because the reviewer was the expensive model and was invoked twice [Openhood report].
- Escalate to the user only when a decision is a product/priority call, not for internal split approval (matches `subagents.md`: decide yourself; do not ask the user).

### 11.6 Observability and accounting

- Make the **session-level total include subagents** (tokens, steps, cost) and show leader vs crew breakdown; keep the existing per-part crew view. Current discrepancy: the prompted run's header says $0.59 while the crew total is $1.23; on the session screen the clean run's 2.37M leader tokens look higher than the prompted run's 1.49M, but with subagents the totals are 6.07M vs 2.68M [Openhood report].
- Emit the per-part schema in §7.1; log brief/report hashes or summaries; record model/effort per part and whether a fork/decision-ledger was used.
- Tag each failed/partial part with a failure code (MAST code + "bad brief", "missing decision", "integration conflict", "review rework", "budget"). Show "not split" with the leader's reason code (question/small/dependent/risky/no-acceptance) so decisions are auditable.

### 11.7 Failure playbook for the leader

- Part fails or returns partial: read the report; decide if the brief or the model was wrong; fix once (resume worker with a corrected brief) or take over if small; do not respawn blind.
- Two workers conflict: leader owns integration; use file ownership plus a fresh reviewer for the merge region; do not let workers negotiate directly (Openhood workers cannot message each other; this is consistent with centralized control that reduces error amplification [Google-Scaling]).
- Reviewer disagrees with author: leader adjudicates against acceptance criteria and tests; one reclaim/rework max; tests win.
- Budget nearly exhausted: stop spawning new parts; finish with the leader or report partial.

---

## 12. Prompt principles for `subagents.md` and role prompts

Concrete edits, in priority order:

1. **Add explicit effort scaling and caps.** Replace open-ended splitting with a small table like §11.1; include "at most one reviewer pass per finished change; at most one re-review after blocking fixes; no more than a few parts without a stated reason." This mirrors Anthropic's effort-scaling rules and prevents the 50-subagent failure [Anthropic-MAS].
2. **Define independence before splitting.** State: "Two parts are independent only if neither needs the other's output and their write sets are disjoint and their shared interfaces are already fixed in the brief. If you cannot write the interface in the brief, do not split; do it in one part or resume the same worker." [Cognition; Google-Scaling]
3. **Require a decision slice in every brief.** Add `DECISIONS` (interfaces, names, data shapes, style/design tokens, prior conclusions) and "the subagent does not see this conversation; restate rules that must bind it." Keep `DONE WHEN` (acceptance) and `EVIDENCE` mandatory [CC-Subagents; Anthropic-MAS].
4. **Add the report schema.** Worker/researcher/designer: status, changed/found, evidence, unverified, open questions. Reviewer: verdict, checked, blocking, non-blocking, not checked. Ask for short reports (Claude Code: short summaries prevent twenty results filling context) [CC-Best].
5. **Narrow the reviewer prompt.** "Review against the acceptance criteria and the request; report only problems that change correctness or requirements; skip style and optional refactors; each finding needs file:line and a failing scenario; say none if none." Put non-blocking suggestions in a separate optional list; do not re-run workers for them by default [CC-Best].
6. **Require evidence, not assertions.** "The leader runs the tests and checks and attaches the command output to the review brief. A reviewer finding without a reproduction is a question, not a blocking defect." [CC-Best; MAST]
7. **Require budget+stop rule.** "Each call has a max steps/tokens/time; if reached, stop and return partial with what is known and what remains. Do not silently retry or widen scope." [OpenAI-Guide; Anthropic-MAS]
8. **Route by role explicitly.** "Do not give the reviewer a weaker model than the worker; the crew needs a capable leader; use the cheap model for read/search and routine implementation, the strong model for risky work and review." [AgentCARD; Harness-Effect; CC-Best]
9. **No conversation-asking about splitting.** Keep "decide yourself; never ask the user whether to split." Only product decisions go to the user.
10. **Make the leader's ownership concrete.** "Before reporting: read every diff, run the checks yourself, run the acceptance trial in a real project, and collect every part. If a part is partial/failed, report that; do not hide it behind 'tests pass'." [Anthropic-MAS end-state; user rule]

A compact replacement paragraph for `subagents.md` (English, matching the file's language):

> Split only when the work has genuinely independent parts or the investigation would flood your context. Use at most a few workers; give each one a disjoint write set and a self-contained brief with goal, files, decisions/interfaces, constraints, acceptance checks, what to report, and a budget. If two parts depend on each other, keep them in one worker or do them yourself. A finished non-trivial change gets one fresh reviewer with the acceptance criteria and test evidence; ask for correctness gaps only, skip style, and make one blocking-fix pass at most. Prefer the cheapest model that can do a part; never give the reviewer a weaker model than the worker. Track every part's tokens, steps and cost; stop at budget and return partial rather than retrying.

Role prompt tweaks:
- `worker.md`: add "report exact commands that must be run and results you observed; do not claim success you could not verify; if the brief lacks a decision, stop and ask for it in your report."
- `researcher.md`: add "answer only the questions asked; cite file:line; list unknowns; do not propose edits."
- `reviewer.md`: add "check against the acceptance criteria; only correctness/requirements gaps count as blocking; skip style; give file:line + failing scenario; verdict pass/changes; say none."
- `designer.md`: add "exact files/components, states, copy keys, and what you could not verify."

---

## 13. Metrics and evaluation plan

### 13.1 Metrics

| Dimension | Metric | Definition |
|---|---|---|
| Quality | Acceptance pass rate | % of tasks whose end state passes the agreed acceptance trial (tests + real run + rubric) |
| Quality | Human rubric score | 1–5 on correctness, completeness, maintainability; blind to arm where possible |
| Quality | Reviewer precision | Share of blocking findings accepted as real defects; share of escaped defects |
| Quality | Rework rate | Mean fix cycles per task; % tasks needing >1 cycle |
| Cost | Total tokens | All agents, split leader/subagents; input/output/cache |
| Cost | Total cost (USD) | All agents; `cost_per_accepted_task` = total cost / accepted tasks |
| Cost | Orchestration overhead | Subagent tokens / leader tokens; reviewer cost share; worker cost share |
| Cost | Token multiplier | Total tokens / single-agent baseline for the same task |
| Efficiency | Wall time | Median and p95 time to accepted result; parallel speedup = single-agent wall / crew wall |
| Efficiency | Parallel efficiency | Sum of part wall times / (wall time × concurrent parts); idle/wait share |
| Decision quality | Parts per task; unnecessary-part rate | Parts whose output was not used or duplicated; split-preference accuracy |
| Failure analysis | MAST-tagged failure rate | FC1/FC2/FC3 prevalence in failed tasks; top modes |
| Accounting | Reconciliation | Session total == leader + sum(parts) for tokens/steps/cost (must be exact) |

### 13.2 Evaluation design

- **Paired, repeated.** Same task set, same leader model, two arms (leader-alone vs crew-allowed), same automation and permissions; repeat each task ≥3 times. Use a fixed mixed task set: small/single-file, cohesive bug, multi-file independent feature, broad search, UI change, risky change. The Openhood demo was one task, one run per arm, different prompt text; do not change defaults from it.
- **Statistical caution.** Single-run pass@1 on SWE-bench Verified varies 2.2–6.0 pp across runs even at temperature 0 (SD >1.5 pp) [Randomness]. With 6–30 tasks, only large effects are detectable; a 20 pp difference needs ~20 tasks at K=3 by one simulation in Openhood's research notes, and smaller effects need far more. Report CIs and pass^k, not a single score.
- **Cost-aware.** Report accuracy and cost/speed together; do not accept a crew that gains an insignificant quality delta at 2× tokens [AI-Agents-Matter; BenchAgent]. Include human acceptance-trial outcomes for UI quality, not just tests.
- **User-rule acceptance.** Run acceptance trials in a real project with a real model and read the output; do not consume the user's active subscription for long trials; state expected cost before starting [User rules].
- **Decision audit.** Log leader's "split / not split + reason" and whether a cheap model would have sufficed; sample weekly to see whether triggers are calibrated. Key questions: how often do natural runs open >1 part? How often is a reviewer finding blocking? What share of fan-out parts produce used output?

### 13.3 Early experiments worth running

1. **Reviewer-only vs leader-only** on cohesive bugs (the clean run baseline): measure defects caught and cost share. Expect positive ROI at ~20% cost.
2. **One worker + reviewer vs leader + reviewer** on 1–2-file changes: test whether delegation saves leader context/tokens without adding rework.
3. **Parallel workers vs one worker** on genuinely disjoint features: only arm where wall-time speedup is expected; measure integration defects and reviewer cost.
4. **Fork vs fresh brief** for implementation where decisions live in conversation: compare tokens, rework, and consistency.
5. **Reviewer scope** (blocking-only vs open-ended): measure findings, rework, and reviewer cost share; see whether the 46% cost share in the prompted run drops without losing real defects.

---

## 14. Limitations and open questions

- Most vendor guidance (Anthropic, OpenAI, Google, Claude Code docs) is not a controlled study of coding delegation; numbers such as 90.2% and 15× come from a research/search workload, not software engineering [Anthropic-MAS].
- Recent arXiv results (2026) are preprints and some are vendor-authored (e.g., Harness Effect); treat effect sizes as directional until replicated. Several studies use small open models (Cost of Consensus), non-coding benchmarks (Google-Scaling, BenchAgent), or enterprise tasks (Harness Effect).
- The best evidence for coding is indirect: Agentless (2024), MAST's coding traces, Claude Code's product guidance, and Openhood's own n=1 runs. There is no clean public RCT of "subagent crew vs single coding agent" on matched tasks; Openhood should generate that evidence itself.
- Open questions for Kadro: Does a fork/continue mode improve implementation consistency enough to justify its context cost? Can reviewers be given read-only test execution without weakening permission guarantees? What is the right reviewer model cutoff? How should quota-limited subscriptions be reflected in cost (tokens vs dollars vs remaining quota)?

---

## 15. References

[Anthropic-MAS] Anthropic. "How we built our multi-agent research system." 2025-06-13. https://www.anthropic.com/engineering/multi-agent-research-system

[Anthropic-BEA] Anthropic. "Building effective agents." 2024-12-19. https://www.anthropic.com/engineering/building-effective-agents

[Anthropic-CE] Anthropic. "Effective context engineering for AI agents." 2025-09-29. https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents

[CC-Subagents] Anthropic / Claude Code Docs. "Create custom subagents." Accessed 2026-12-28. https://code.claude.com/docs/en/sub-agents

[CC-Teams] Anthropic / Claude Code Docs. "Orchestrate teams of Claude Code sessions." Accessed 2026-12-28. https://code.claude.com/docs/en/agent-teams

[CC-Best] Anthropic / Claude Code Docs. "Best practices for Claude Code." Accessed 2026-12-28. https://code.claude.com/docs/en/best-practices

[Cognition] Walden Yan. "Don't Build Multi-Agents." Cognition, 2025-06-12. https://cognition.ai/blog/dont-build-multi-agents

[OpenAI-Guide] OpenAI. "A practical guide to building agents." April 2025; page updated 2026-01-15. https://openai.com/business/guides-and-resources/a-practical-guide-to-building-ai-agents/ ; PDF: https://cdn.openai.com/business-guides-and-resources/a-practical-guide-to-building-agents.pdf

[Google-ADK] Hangfei Lin. "Architecting efficient context-aware multi-agent framework for production." Google Developers Blog, 2025-12-04. https://developers.googleblog.com/architecting-efficient-context-aware-multi-agent-framework-for-production/

[Google-Patterns] Google Cloud Architecture Center. "Choose a design pattern for your agentic AI system." Accessed 2026-12-28. https://cloud.google.com/architecture/choose-design-pattern-agentic-ai-system

[Google-Scaling] Yubin Kim et al. "Towards a Science of Scaling Agent Systems." arXiv:2512.08296 (v1 2025-12-09; v3 2026-04-08). https://arxiv.org/abs/2512.08296 ; Google Research blog, 2026-01-28: https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/

[MAST] Mert Cemri et al. "Why Do Multi-Agent LLM Systems Fail?" arXiv:2503.13657 (v1 2025-03-17; v3 2025-10-26). https://arxiv.org/abs/2503.13657

[BenchAgent] Yuhang Fu et al. "Do More Agents Help? Evaluating Accuracy and Cost in LLM Multi-Agent Workflows." arXiv:2606.05670 (v1 2026-06-04; v2 2026-10-09). https://arxiv.org/abs/2606.05670

[Harness-Effect] Waseem AlShikh. "The Harness Effect: How Orchestration Design Sets the Token Economics of Enterprise Agentic AI." arXiv:2607.06906 (v1 2026-07-08; v2 2026-10-05). https://arxiv.org/abs/2607.06906

[AgentCARD] Yinsicheng Jiang et al. "Specialize Roles, Mix Deployments: Pushing the Cost–Accuracy Frontier of LLM Agent Teams." arXiv:2606.20629 (2026-05-28). https://arxiv.org/abs/2606.20629

[Cost-of-Consensus] Blaž Bertalanič, Carolina Fortuna. "The Cost of Consensus: Isolated Self-Correction Prevails Over Unguided Homogeneous Multi-Agent Debate." arXiv:2605.00914 (2026-04-29). https://arxiv.org/abs/2605.00914

[Agentless] Chunqiu Steven Xia et al. "Agentless: Demystifying LLM-based Software Engineering Agents." arXiv:2407.01489 (v1 2024-07-01; v2 2024-10-29). https://arxiv.org/abs/2407.01489

[AI-Agents-Matter] Sayash Kapoor et al. "AI Agents That Matter." arXiv:2407.01502 (2024-07-01). https://arxiv.org/abs/2407.01502

[TRAIL] Darshan Deshpande et al. "TRAIL: Trace Reasoning and Agentic Issue Localization." arXiv:2505.08638 (v1 2025-05-13; v3 2025-06-23). https://arxiv.org/abs/2505.08638

[Randomness] Bjarni Haukur Bjarnason, André Silva, Martin Monperrus. "On Randomness in Agentic Evals." arXiv:2602.07150 (v1 2026-02-06; v3 2026-03-25). https://arxiv.org/abs/2602.07150

[Openhood report] Openhood, `reports/kadro-demo-2026-12-28/README.md` and `chatgpt-degerlendirme.md` (2026-12-28). Local repo files; run data: prompted crew 6 parts/14:48/147 steps/6.07M tokens/$1.23 vs clean 1 reviewer/6:44/65 steps/2.68M tokens/$1.14.

[Openhood prompts] `src/openhood/prompts/subagents.md`, `src/openhood/prompts/roles/{worker,researcher,designer,reviewer}.md`, `src/openhood/core/crew.py`; local repo.

[User rules] `agent-context/profil/Kurallar.md` (delegation, model roles, acceptance trial, cost, naming).
