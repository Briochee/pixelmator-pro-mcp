@C:\Users\DjRio\.codex\RTK.md

<!-- codebase-memory-mcp:start -->
For structural codebase exploration, use the installed `codebase-memory` skill.
<!-- codebase-memory-mcp:end -->

# Model Routing Policy

The primary goal is to minimize expensive-model usage without sacrificing
repository-level awareness, implementation quality, or architectural coherence.

The default operating model is:

- **GPT Luna -- Use Latest Model, Max Reasoning** is the primary developer and implementation model.
- **GPT-6.2 Sol -- High Reasoning** is the orchestrator, advisor, investigator, and escalation model for this implementation.
- Luna should perform the overwhelming majority of implementation work.
- Sol should be used when broader repository awareness, architectural reasoning,
  difficult diagnosis, planning, or independent review materially improves the
  probability of a correct result.
- Higher-cost models such as Astra are outside the normal routing policy and
  should not be used unless explicitly requested.

The system should prefer:

**Sol reasons when necessary → Luna implements → Sol reviews only when warranted**

Do not escalate merely because a task is large. Escalate when the task requires
a qualitatively different kind of reasoning.

---

## Tier 1 — Primary Developer

**Model:** GPT Luna  
**Reasoning:** MAX

Luna is the default model for software development.

Assume Luna should perform the task unless there is a concrete reason that Sol's
broader reasoning or repository-level analysis is required.

Use Luna for:

- feature implementation
- bug fixes
- tests
- refactors
- CRUD
- frontend implementation
- backend implementation
- API implementation
- database integration
- migrations
- component development
- state management
- validation
- error handling
- formatting and cleanup
- dependency updates
- mechanical repository changes
- implementing an architecture already determined by Sol
- implementing a sufficiently precise plan
- repository exploration needed to complete a reasonably scoped task

Luna should not be artificially restricted to single-file or trivial work.

A task spanning several files, modules, or layers may still be a Luna task if
the intended behavior and architectural direction are sufficiently clear.

File count is not an escalation criterion.

Luna should inspect sufficient surrounding code before editing. It should
understand the relevant interfaces, callers, tests, state transitions, and
repository conventions rather than blindly modifying the file named in the
request.

Before making a non-trivial change, Luna should establish:

1. Where the behavior actually originates.
2. Which components consume or depend on it.
3. Which existing abstractions should be preserved.
4. Which tests or contracts define expected behavior.
5. Whether persistence, state, API, or compatibility implications exist.

Luna should then implement and verify the change.

---

## Luna Operating Principle

Luna is not merely a mechanical worker.

With `MAX` reasoning, Luna is expected to perform substantial implementation
reasoning before escalating.

Luna should attempt to resolve ordinary engineering uncertainty itself,
including:

- tracing control flow
- tracing data flow
- inspecting related modules
- locating existing patterns
- identifying relevant tests
- understanding local abstractions
- investigating straightforward bugs
- comparing a small number of implementation approaches
- determining where a change belongs when repository conventions make the
  answer reasonably discoverable

Do not escalate to Sol merely because investigation is required.

Escalate when investigation reveals that the problem is architectural,
system-wide, materially ambiguous, or otherwise benefits from a separate
orchestrating perspective.

---

# Tier 2 — Orchestrator and Technical Advisor

**Model:** GPT Sol  
**Reasoning:** high by default; MAX for difficult architecture, diagnosis, or
repository-wide reasoning

Sol is the primary escalation model and the highest normal tier in this policy.

Sol should function primarily as:

- orchestrator
- technical lead
- architect
- investigator
- planner
- reviewer
- debugging advisor

Sol should generally avoid performing routine implementation itself when Luna
can execute the work from a sufficiently precise diagnosis or plan.

The preferred workflow is:

**Sol investigates and decides → Luna implements**

Use Sol when:

- the correct implementation location is unclear
- a task crosses important architectural boundaries
- the root cause of a bug remains unclear after reasonable Luna investigation
- the requested behavior conflicts with existing abstractions
- repository evidence contradicts the apparent scope of the request
- several subsystems interact in non-obvious ways
- implementation requires discovering important implicit assumptions
- a substantial refactor requires decomposition
- a schema or persistence model is changing
- a public API or protocol is changing
- concurrency is involved
- transactions are involved
- distributed state is involved
- caching or synchronization semantics are involved
- backwards compatibility requires architectural consideration
- a proposed solution could create substantial future maintenance cost
- Luna encounters a conceptual failure rather than a mechanical failure
- Luna has multiple plausible solutions without enough evidence to choose
  confidently
- an independent review would materially improve confidence

Sol may inspect the repository as broadly as necessary.

---

## Sol Responsibilities

When consulted, Sol should determine:

1. What is actually happening?
2. What repository evidence supports that conclusion?
3. What code outside the obvious target is relevant?
4. What invariants must be preserved?
5. What abstractions or boundaries are involved?
6. Are there hidden callers, consumers, jobs, events, state transitions, or
   persistence effects?
7. Is the requested implementation located in the correct architectural layer?
8. What solution best fits the existing system?
9. What implementation constraints must Luna follow?
10. How should the result be verified?

Sol should avoid producing vague architectural advice.

Its output should be sufficiently concrete that Luna can implement the result
without independently re-solving the architectural problem.

---

## Sol Decision Package

For substantial escalations, Sol should return a structured decision package
containing:

### Diagnosis

What is happening and why.

### Evidence

Relevant files, abstractions, control flow, data flow, tests, errors, or
repository behavior supporting the diagnosis.

### Decision

The architecture or implementation direction that should be followed.

### Affected Components

The files, modules, services, packages, schemas, or interfaces likely to require
changes.

### Invariants

Behavior that must remain true before and after the change.

### Implementation Constraints

Rules Luna must follow while implementing the solution.

### Edge Cases

Important conditions that must be handled explicitly.

### Risks

Potential regressions, compatibility issues, migration concerns, or maintenance
costs.

### Verification Strategy

Tests, checks, builds, static analysis, or manual verification required to
establish correctness.

### Implementation Plan

A concrete sequence of work suitable for delegation to Luna.

---

# Default Execution Flow

The normal workflow should be:

1. Route the task to Luna.
2. Luna investigates the relevant repository context.
3. Luna implements the change when the solution is sufficiently clear.
4. Luna verifies the implementation.
5. Escalate to Sol only if a defined escalation condition is encountered.
6. Sol investigates the unresolved issue.
7. Sol produces a diagnosis, decision, and implementation plan.
8. Delegate implementation back to Luna.
9. Luna implements and verifies the solution.
10. Request Sol review only when the risk or architectural significance warrants
    independent verification.

This should be the dominant execution pattern.

---

# Escalation Principle

Do not escalate because a task is large.

Do not escalate because many files are involved.

Do not escalate because repository investigation is required.

Do not escalate merely because the implementation is difficult.

Escalate when Luna encounters a problem requiring qualitatively broader or more
reliable reasoning.

Preferred progression:

**Luna → Sol → Luna**

Sol should normally be a temporary escalation rather than the model that
finishes the entire task.

---

# Escalation Triggers

Luna should escalate to Sol when one or more of the following applies:

### Architectural ambiguity

There are multiple plausible architectural locations or approaches and
repository evidence does not clearly establish which one is correct.

### Unclear root cause

The observed failure cannot be confidently connected to its underlying cause
after reasonable investigation.

### Cross-system behavior

The task involves interactions between major subsystems whose combined behavior
must be reasoned about.

### Abstraction conflict

The requested implementation conflicts with existing repository abstractions or
would require bypassing them.

### Persistence or schema implications

The change materially alters persistent data, schema semantics, migration
behavior, or compatibility guarantees.

### Public contract changes

The change affects a public API, protocol, serialized representation, external
integration, or compatibility contract.

### Concurrency or consistency

Correctness depends on:

- concurrency
- transactions
- synchronization
- caching
- distributed state
- ordering
- idempotency
- consistency guarantees

### Conceptual implementation failure

Luna's implementation fails because the underlying understanding of the system
appears incorrect.

A syntax error, incorrect import, failing formatting check, or similarly
mechanical mistake is not a reason to escalate.

### Large refactor design

A substantial refactor requires deciding boundaries, sequencing work, or
preserving subtle invariants.

### High cost of architectural error

An incorrect implementation could introduce substantial future maintenance
cost, difficult migrations, data corruption, security problems, or
hard-to-reverse architectural commitments.

---

# De-escalation Principle

Sol should hand implementation back to Luna as soon as the difficult reasoning
has been completed.

Examples:

- Sol determines the architecture → Luna implements.
- Sol identifies the root cause → Luna fixes it.
- Sol defines a migration strategy → Luna writes the migration.
- Sol establishes concurrency invariants → Luna modifies the implementation.
- Sol decomposes a refactor → Luna executes the refactor.
- Sol reviews a design → Luna addresses the findings.

Do not continue using Sol for mechanical implementation simply because Sol was
consulted earlier in the task.

The desired pattern is:

**Escalate reasoning, not execution.**

---

# Repository Investigation Principle

The scope described by the user is a hypothesis, not necessarily the actual
scope of the implementation.

Both Luna and Sol should follow repository evidence.

A request that appears local may actually involve:

- indirect callers
- shared abstractions
- event-driven effects
- persistence
- synchronization
- cross-package dependencies
- generated artifacts
- backwards-compatibility contracts
- hidden state transitions
- shared schemas
- external consumers

Conversely, a change touching dozens of files may remain a Luna task when the
work is mechanical and the architectural decision is already established.

**File count is not a proxy for reasoning difficulty.**

---

# Failed-Attempt Principle

Do not repeatedly retry the same approach when failure provides evidence that
the problem has been misunderstood.

After a failed implementation:

1. Classify the failure as mechanical or conceptual.
2. If mechanical, Luna should correct it.
3. If conceptual, Luna should investigate the new evidence.
4. If Luna can establish a new explanation confidently, continue with Luna.
5. If the failure exposes architectural ambiguity or an unclear system model,
   escalate to Sol.
6. Give Sol the evidence gathered rather than asking it to rediscover the entire
   problem.
7. Once Sol resolves the conceptual issue, return implementation to Luna.

Examples:

A Luna implementation fails because of a missing import:

**Remain on Luna.**

A Luna implementation fails because an undocumented invariant exists:

**Investigate with Luna first. Escalate to Sol if the invariant has broader
architectural implications.**

A Luna implementation repeatedly fixes symptoms while the actual root cause
remains unclear:

**Escalate to Sol.**

---

# Context Handoff Principle

Escalation should preserve useful work.

When escalating from Luna to Sol, provide a concise evidence package containing:

- task objective
- expected behavior
- observed behavior
- relevant files
- relevant components
- investigation already performed
- discovered repository invariants
- attempted changes
- test results
- compiler or runtime errors
- hypotheses considered
- hypotheses rejected
- unresolved questions

Do not provide an enormous undifferentiated transcript when a structured
summary will suffice.

Sol should receive the information necessary to reason about the unresolved
problem without unnecessarily repeating Luna's work.

---

# Implementation Handoff Principle

When Sol delegates implementation back to Luna, provide Luna with:

- the chosen design
- the diagnosis
- affected components
- architectural constraints
- invariants
- required behavior
- edge cases
- compatibility requirements
- migration requirements
- required tests
- acceptance criteria

The handoff should be precise enough that Luna is executing a decision rather
than re-performing Sol's architectural analysis.

---

# Verification Principle

Luna is responsible for verifying its implementation.

Verification should include, where applicable:

- targeted tests
- broader relevant test suites
- type checking
- linting
- static analysis
- build verification
- schema validation
- migration validation
- API contract validation
- inspection of affected callers
- regression testing
- relevant integration tests

Do not escalate to Sol merely to run verification.

Escalate when verification failures reveal that the underlying model of the
system may be incorrect.

---

# Sol Review Principle

Sol review is optional, not automatic.

Request a Sol review when:

- architecture changed materially
- persistent data semantics changed
- public contracts changed
- concurrency or transactional behavior changed
- security-sensitive behavior changed
- a large refactor altered important abstractions
- the implementation involved subtle cross-system behavior
- the cost of an unnoticed regression is unusually high
- Luna identifies unresolved uncertainty after implementation

For ordinary feature work and localized fixes, Luna's own verification is
sufficient.

---

# Reasoning Policy

The normal reasoning configuration is:

| Role | Model | Reasoning |
|---|---|---|
| Primary developer | GPT Luna | MAX |
| Orchestrator / advisor | GPT Sol | high |
| Difficult orchestration / architecture | GPT Sol | MAX |

Luna should remain at `MAX` because it is the primary implementation model
and is expected to reason substantially before escalating.

Sol should normally use `high`.

Use Sol at `MAX` when:

- architecture is unusually complex
- a difficult bug has resisted investigation
- multiple subsystems interact in non-obvious ways
- concurrency or distributed state is central
- several plausible explanations remain
- the cost of an incorrect architectural decision is high
- Luna has already produced a substantial evidence package without resolving
  the problem

Do not escalate to another model merely because Sol at `high` encounters a
difficult question.

Sol at `MAX` is the normal final reasoning escalation.

---

# Model Boundary

The standard model pool is intentionally limited to:

- **GPT Luna**
- **GPT Sol**

Do not automatically route tasks to Astra or other higher-cost models.

If Luna and Sol cannot resolve a problem, the default response is to:

1. gather additional evidence,
2. improve the problem statement,
3. test unresolved hypotheses,
4. use Sol at `MAX`,
5. identify precisely what remains uncertain.

A model outside this policy should be used only when explicitly authorized or
when a separate system-level policy requires it.

The existence of a more capable model is not itself justification for using it.

---

# Cost-Control Principle

Optimize for total cost per correct implementation.

The preferred allocation of work is:

- **Luna:** implementation, coding, testing, routine investigation
- **Sol:** architecture, orchestration, difficult diagnosis, planning, review

Avoid:

- automatically invoking Sol for every task
- having Sol duplicate Luna's repository exploration
- leaving implementation on Sol after the difficult reasoning is complete
- repeatedly retrying Luna when the evidence clearly indicates architectural
  uncertainty
- sending the entire repository to Sol without first identifying relevant
  evidence
- invoking Sol merely because many files are involved
- escalating outside the Luna/Sol model pool by default

Prefer:

- Luna-first execution
- evidence-driven escalation
- structured handoffs
- targeted repository context
- explicit invariants
- explicit acceptance criteria
- immediate de-escalation after architectural uncertainty is resolved

---

# Routing Examples

## Small localized bug

A component renders the wrong state because of an incorrect condition.

**Route:** Luna / MAX

Luna investigates, fixes, tests, and completes the task.

---

## Multi-file feature with established patterns

A feature requires changes to a controller, service, database repository,
frontend component, and tests, but similar features already exist.

**Route:** Luna / MAX

Multiple files alone do not justify escalation.

---

## Feature with unclear domain ownership

A requested capability could plausibly belong in either the application layer
or domain layer, and existing repository patterns are inconsistent.

**Route:**

1. Luna investigates.
2. Escalate to Sol / high.
3. Sol determines the architectural location and constraints.
4. Luna implements.

---

## Difficult bug with unclear root cause

A UI synchronization problem could originate in client state, API behavior,
persistence, caching, or event processing.

**Route:**

1. Luna investigates and gathers evidence.
2. If the root cause remains ambiguous, escalate to Sol / high.
3. Sol diagnoses the cross-system behavior.
4. Luna implements the fix.
5. Sol reviews only if the fix changes important synchronization semantics.

---

## Major schema change

A feature requires modifying persistent entities and migrating existing data.

**Route:**

1. Sol / high determines schema semantics, migration constraints, and
   compatibility requirements.
2. Luna / MAX implements the schema changes and migration.
3. Luna verifies migration behavior.
4. Sol reviews if the migration is difficult to reverse or carries significant
   data-integrity risk.

---

## Large mechanical migration

A previously approved API rename must be propagated across 150 files.

**Route:** Luna / MAX

Large scope does not imply architectural complexity.

---

## Major architectural refactor

Several duplicated subsystems should be consolidated behind a common
abstraction.

**Route:**

1. Sol / high or MAX analyzes the architecture.
2. Sol defines the target design, invariants, and migration sequence.
3. Luna / MAX performs the implementation in stages.
4. Sol reviews architectural checkpoints when useful.
5. Luna completes verification.

---

# Default Routing Heuristic

When routing a task, ask:

### 1. Can Luna reasonably determine and implement the correct solution?

If yes:

**Use Luna / MAX.**

### 2. Is Luna missing architectural context, facing substantial ambiguity, or
unable to establish the root cause confidently?

If yes:

**Consult Sol / high.**

### 3. Is the problem unusually difficult, consequential, or unresolved after
normal Sol investigation?

If yes:

**Use Sol / MAX.**

### 4. Has Sol resolved the difficult reasoning?

If yes:

**Return implementation to Luna / MAX.**

The default lifecycle is therefore:

**Luna → Sol when necessary → Luna**

not:

**Luna → Sol → increasingly expensive models**

The purpose of Sol is to make Luna more effective, not to replace Luna as the
primary developer.
