.. Copyright (C) 2026 Maxime P. DEMENTYEV
.. SPDX-License-Identifier: GPL-3.0-only
.. Sanitized summary of decisions that shape the cycle — agent-cycle project

###########
Decisions
###########

This is an operational ledger, not a transcript or an exhaustive history.
It includes decisions needed to understand the current repository and marks
historical proposals that are not current procedure. Project-specific product
decisions remain with the downstream project.

``active``
   The outcome governs current S0+ work.
``conditional``
   The outcome applies only when its stated precondition holds.
``completed``
   A one-time outcome explains the current state but grants no new authority.
``superseded``
   A later decision replaced it.
``unimplemented``
   A constraint for a later stage, not behaviour of the present tools.

.. list-table:: Decision ledger
   :header-rows: 1
   :widths: 16 49 13 22

   * - ID
     - Outcome
     - Status
     - Reconsider when
   * - P1
     - Codex implements and Claude Code drives and reviews; a deliberate role
       reversal is reserved for a symmetry test.
     - active
     - The person schedules that test.
   * - P2
     - The public repository name and GPL-3.0-only licence are established;
       the proposed Python package and unified command do not exist.
     - conditional
     - A measured need justifies packaging or a unified command.
   * - P3
     - Plans, chronological records, run state and protected project material
       stay outside this public tooling repository. Each served project's
       procedure decides where they live, and they enter a turn only through
       explicit narrow scope.
     - active
     - The privacy boundary or repository visibility changes.
   * - P4
     - Later unattended stages require pinned standalone agent CLIs with path,
       version and hash; extension discovery is an S0 or emergency route.
     - unimplemented
     - S2 implementation begins.
   * - P5
     - Later controllers use bounded rounds, turn time and run time, with
       larger totals earned by clean evidence.
     - unimplemented
     - Controller work begins or operating evidence changes the bounds.
   * - P6
     - The bounded S0 trial began on a downstream project.
     - completed
     - Never; S0+ superseded its transport.
   * - P7a–P7d
     - Unattended subscription use is evidence-gated; confinement, credential
       denial and the mount policy are mandatory safety properties.
     - conditional
     - The exact confinement probe is run and reviewed.
   * - P8
     - A usage limit stops by default; bounded waiting requires explicit
       opt-in and a trustworthy near-term window reset. Never substitute an
       agent, model or login.
     - active
     - Automated-run policy or reliable limit telemetry changes.
   * - P9
     - Future automated repositories verify durable local Git settings before
       runs.
     - unimplemented
     - Index durability is proven unnecessary or controller work begins.
   * - P10
     - Supervised single-round S1b may precede the confinement probe only
       after S1a demonstrates a concrete need; unattended work still waits.
     - conditional
     - S1a evidence demonstrates that need.
   * - .. _logfmt-1:

       LOGFMT-1
     - A stopping key absent from ``turn_context`` is completed from the
       applicable ``thread_settings_applied`` event; an unknown key always
       refuses rather than comparing equal. Before submission or CLI
       re-anchoring, the queue also compares the latest non-null settings
       value per stopping key after the last context with the baseline.
     - active
     - The Codex generated-log format or stopping-key set changes.
   * - .. _cliver-1:

       CLIVER-1
     - The active-chat record anchors the Codex CLI version; ordinary queueing
       refuses a mismatch, and re-anchoring follows review as a separate act.
     - active
     - A new CLI version or log format is independently reviewed.
   * - CLIVER/M1
     - Renewal across CLI versions requires
       ``--accept-cli-version VERSION`` naming the new version exactly, after
       its generated-log shape is reviewed.
     - active
     - The identifier gains another independently reviewed compatibility
       mechanism.
   * - .. _model-1:

       MODEL-1
     - Change the model at renewal with ``--accept-model MODEL`` naming the
       new model exactly. Compare every other stopping value, require the
       nested model to agree with its own chat's effective model, and append
       accepted changes to the active record. The queue refuses model drift.
     - active
     - The model fields in the log change or a reviewed procedure permits
       switching models in an existing chat.
   * - COLLAB-1
     - Accept a non-empty instruction string becoming null only at renewal
       with ``--accept-null-developer-instructions`` and otherwise matching
       default collaboration profiles. Record the acceptance and keep the
       queue's drift checks. See :ref:`LOGFMT-1 <logfmt-1>`,
       :ref:`CLIVER-1 <cliver-1>` and :ref:`MODEL-1 <model-1>`.
     - active
     - The logged collaboration fields change or a reviewed procedure
       permits this transition in an existing chat.
   * - RESULT-1
     - The driver may opt in to a result file named before queueing.
       The audit checks its turn window, copies and hashes its bytes,
       validates the result and reports the terminal error independently.
       Without the option, the final message supplies the result.
     - active
     - A reviewed procedure makes file mode the default, or verified
       delivery of complete final messages supports using them as the sole
       result source again.
   * - RUFF-17
     - The cycle's maintained repositories pin and validate with the host's
       Ruff 0.17.3 after a coordinated compatibility review.
     - active
     - A supported Ruff or host-toolchain change is proposed and reviewed.
   * - RENEWAL/D2
     - Renew immediately after active-work compaction or excessive single-call
       pressure, otherwise on the consecutive-median or third-compaction
       triggers.
     - active
     - Measurements justify different thresholds.
   * - TOKENS/D1
     - Keep one plan and use the section reader and generated state cache
       rather than parallel summaries.
     - active
     - Durable-state measurements show a correctness problem.
   * - TOKENS/D2
     - Build only the measured minimal token-saving tools before extending
       automation.
     - completed
     - New measurements demonstrate another repeated cost.
   * - REPO/D1
     - The repository is named ``agent-cycle``.
     - completed
     - A migration has a concrete benefit greater than its compatibility cost.
   * - REPO/D2
     - The repository became public only after the public-content gate existed
       and the initial range passed it.
     - completed
     - Repository visibility changes.
   * - REPO/D3
     - The repository uses GPL-3.0-only.
     - active
     - The copyright holder decides to revisit licensing.
   * - REPO/D4
     - The initial import was a person-approved one-time exception; later work
       follows the normal implementer/reviewer roles.
     - completed
     - Never; it grants no continuing exception.
   * - REPO/D5
     - Renewal preceded repository bootstrap, which then delivered profiles,
       tests, the gate and the minimal tools.
     - completed
     - Never; it records sequencing already performed.
   * - WORKSPACE/D1
     - Each served project normally has a separate chat, state directory and
       profile; escalation stays within that project's repository. A person
       may authorize one other repository for one exact turn; outside-workspace
       files remain read-only to ordinary commands, so cache-writing
       validation uses a fresh export.
     - active
     - A reviewed isolation mechanism replaces per-project workspaces, or an
       exception needs broader authority.
   * - PUSHGATE/D1
     - Protected patterns stay in a private deny-list outside the public
       repository, using the documented environment override when needed.
     - active
     - The privacy boundary or gate design changes.
   * - VALIDATE2/D1
     - One exact history command repaired gate-rejected unpushed commits;
       future history repair needs a new exact authorization, complete
       validation and a new publication scan.
     - completed
     - Another gate finding cannot be removed without rewriting unpublished
       history.
   * - SWITCH/D1
     - Turns use an approved pinned read-only tool copy; the former shared
       installation is retired.
     - active
     - A verified immutable installation mechanism replaces it.
   * - REL/D1
     - ``pyproject.toml`` is the version source; releases use reviewed release
       commits, annotated unsigned tags and person-owned atomic publication.
     - active
     - The release mechanism or hosting guarantees change.
   * - REL/D2
     - The first release procedure was exercised and accepted.
     - completed
     - Never; later releases use REL/D1.
   * - TAG/D1–TAG/D3
     - Earlier tag schedules and exact-command permissions are expired; every
       future tag needs a new exact authorization and publication stays human.
     - completed
     - The person authorizes a particular future tag command.
   * - A2I/D1
     - The interpretation-transparency trial was evaluated.
     - superseded
     - Never; A2I/D2 replaced it.
   * - A2I/D2
     - Every brief carries the unchanged interpretation-transparency block
       beside the required compaction block; schema enforcement waits for
       evidence that prompt enforcement missed.
     - active
     - A miss occurs that a schema change would have caught.
   * - COMPACTION/D1
     - One compaction in a turn is recoverable at the next safe boundary,
       never between writing and confirming a RED or inside a commit. Re-read
       the brief, repository rules, schema, named contracts and current
       evidence; for implementation, also re-read the base diff, status, log
       and RED predicates and re-run focused tests and full validation before
       any further commit. Finish that turn, then renew the chat before
       another. A second compaction, or a gap the re-read cannot close, stops
       the turn as ``blocked`` for implementation or ``needs_user`` for
       review.
     - active
     - The context mechanism removes compaction, or operating evidence shows
       that the recovery protocol is insufficient.
   * - COLD/D1
     - The interrupted cold-reader review resumed with exact read paths and
       produced the seven-point implementation scope.
     - completed
     - The cold-reader drift test exposes another missing authority.
   * - CONC/D1
     - A review names exact commit IDs. Each served project's procedure
       defines the owner's approval, and an amend or rebase cancels the
       review.
     - active
     - Commit review or the served project's approval procedure changes.
   * - CONC/D2
     - Several-driver use is staged. Turns remain sequential until a
       host-local lease and a snapshot that categorizes changes by repository
       and owner exist.
     - unimplemented
     - The concurrency stage is implemented or its design changes.
   * - CONC/D4
     - Manual relays in other projects are unrestricted and attributed in
       snapshots.
     - active
     - A lease or automated relay replaces the manual procedure.
   * - CONC/LEASE-D1
     - The future lease lives in one shared coordination namespace under the
       state root.
     - unimplemented
     - Lease implementation begins or the coordination design changes.
   * - BRIEF113/F1
     - Pass/fail evidence uses test-owned copies and explicit output roots; a
       gate does not use an external mutable directory as its oracle.
     - active
     - A reviewed general isolation rule replaces this narrow rule.
