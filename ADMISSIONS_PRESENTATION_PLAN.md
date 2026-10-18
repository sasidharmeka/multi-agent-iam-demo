# Admissions presentation and Version 1 closeout plan

Status: planning baseline, 18 October 2026. Demo scenarios below are candidates until rehearsed.
This document records presentation decisions and verification work; it does not certify a release.

## Goal and central story

Help a reviewer understand the problem and engineering contribution in 30 seconds, inspect a
working example in 3 minutes, and explore implementation and evaluation evidence in 10 minutes.

Working title: Governed AI for Identity Security Analytics.

Core explanation: I built an identity-security analytics system that transforms synthetic IAM
events into governed findings, lets users investigate those findings conversationally, and
evaluates both the agent's workflow and its responses.

Present one project with three connected layers:
1. Data engineering: synthetic identity events become analytical evidence.
2. Governed AI application: Gemini interprets requests; deterministic code governs authorization,
   evidence coverage, SQL compilation, query limits, exports, and reviewed email.
3. Reliability evaluation: component tests, observed trajectories, optional model judging, and
   human review expose different failure modes.

The evaluation layer belongs to the same application repository. Keep existing repositories and
deployment names. Public presentation can group them without moving code.

## Program emphasis

For CMU MSAIE-IS, emphasize AI applied to an information-security problem, explicit trust
boundaries, constrained tools, and reliability measurement. Official program description:
https://www.cmu.edu/ini/academics/msaie-is/index.html

For data-science applications, emphasize synthetic-data design, transformations, analytical
definitions, evidence provenance, and evaluation methodology. Distinguish engineered risk rules
and model-assisted interpretation from trained predictive models. These are presentation lenses,
not claims about admission outcomes. Tailor application text after confirming the final program list.

## Website content and reviewer path

Public, readable without signing in. Do not require access to the protected evaluation dashboard.

1. First screen: problem, one-sentence solution, small architecture illustration, a real UI image,
   and Watch demo / Architecture / Evaluation / Source links.
2. One investigation: question -> interpreted plan -> guarded query -> evidence -> explanation.
   Explain what each boundary contributes using one concrete example.
3. Three system layers: pipeline, application, evaluation, with links into relevant repositories.
4. Engineering decisions: why deterministic SQL, why MCP, why persistent conversations, and why
   explicit email review. Explain alternatives and tradeoffs rather than listing tools.
5. Evaluation: versioned results, denominators, failure examples, and explicit measurement limits.
6. Ownership and learning: problem framing, design choices, implementation contributions,
   AI-assisted development, debugging, and what changed after evaluation.
7. Limits and next steps: concise, specific, with implemented features separated from proposals.

Include a short recorded walkthrough and static evidence so reviewers can assess the work
without provisioning accounts. Link the live application as an optional authenticated experience.
Link repositories according to their actual visibility; do not change visibility automatically.
Keep the owner-only evaluation service restricted. Use sanitized exports/screenshots publicly.

## Candidate demos and acceptance criteria

| Scenario | Script | Acceptance evidence |
| --- | --- | --- |
| General explanation | Ask "What is shadow access?" | Useful conceptual explanation; general route; no BigQuery execution; no invented project facts. Also retry the known stale-privilege question and retain its outcome. |
| User investigation | Ask "Why is user12 risky?" | Correct identity restriction, relevant risk factors/timeline where available, valid compiled queries, answer consistent with returned evidence and dates, explicit gaps where evidence is absent. |
| Report and email | Export the saved investigation to PDF, draft an email with that actual report, edit it, and preview it | Export corresponds to saved evidence; attachment is correct; edits appear in frozen preview; no send without explicit user confirmation. |

Rehearse on the selected application revision. Run the two analysis scenarios at least three times
to reveal obvious variability; this is a demo check, not a statistical reliability estimate.
Inspect the report/email flow end to end. Do not send real email as part of automated rehearsal.
If an empty dataset makes user12 uninformative, select a synthetic user with verified evidence
and record that choice rather than inventing a result. Preserve unsuccessful attempts too.

Demo blockers: failed sign-in, broken selected workflow, wrong identity scope, fabricated findings,
incorrect attachments, or unintended send. Fix these narrowly and rerun affected checks.
The known general-question routing issue is a blocker if it appears in the selected demo.
Do not add new feature categories during closeout.

## Known limitations

- General IAM questions can be classified as mixed/project-data questions, causing unnecessary
  queries and irrelevant evidence. The stale-privilege run demonstrated this. Diagnostics and
  targeted reruns improved observability; they did not fix intent routing.
- Model-produced plans can fail validation. One repair can recover; a successful rerun does not
  prove a persistent fix. Record first-attempt failures and repaired outcomes separately.
- Most of the 132 analytical benchmark cases specify expected behavior, concepts, or filters,
  rather than independently verified SQL and expected data results. Template-related cases are
  not 132 independent demonstrations of generalization.
- Trajectory and source-attribution checks measure structural properties. Validation before
  query is a safety invariant, including when no query executes; it is not answer correctness.
- Optional Gemini judging assesses the supplied answer/evidence and references where available.
  It is not an independent database oracle and can give generous scores to irrelevant material.
- Data are synthetic; conclusions about real enterprise effectiveness remain unestablished.
  Output retention and historical/current semantics constrain supported questions.
- Evaluation follows an ADK-style three-tier methodology on a custom orchestrator. Native ADK
  trajectory/response-match scores and an ADK agent adapter are not implemented.
- The live benchmark covers analysis; export/email coverage comes from component/browser tests
  and separate manual rehearsal, not those 132 live analysis cases.
- A fixed application revision alone cannot reproduce exact live output: model behavior,
  provider updates, configuration, and changing BigQuery data also matter.

## Release evidence register

Verified from GitHub on 18 October 2026:
- Application code candidate: 2a335d82e5b4c0442d86482e59257e4e4d32daa5.
- CI run 38499193460: success.
- Evaluation deployment run 38499193445: success for the same commit.
- This does not independently verify the currently serving chatbot revision.

Before publishing release claims, capture:
- Chatbot and evaluation Cloud Run revision names, image digests, and source SHAs.
- Actual Gemini model identifier/location and relevant safe configuration values.
- Dataset identity plus table snapshot/version information and observation dates.
- Component and benchmark run IDs, exact revision and benchmark digest, timestamps,
  completed-case denominator, failures, judge setting, and human-review status.
- Sanitized JSON exports, selected evidence checks, screenshots, and demo recording.
- Separate first-attempt results, repaired executions, and targeted reruns.

Previously discussed 129/132 results are historical observations. Do not attach them to this
candidate until their stored run metadata establish the relationship. Do not call 97.7%
behavioral case success "97.7% answer accuracy." Human approval is not complete merely because
model judging completed. If data cannot be frozen, describe the release as traceable and
repeatable with variable live outputs, not exactly reproducible.

## Execution order and completion checklist

1. Evidence inventory: inspect both repositories, map implemented features to files/tests,
   collect deployment/run metadata, and resolve claims that lack evidence.
2. Closeout: rehearse demos, document failures, fix only blockers, run appropriate regressions,
   then select the code/config/data baseline.
3. Evidence package: export evaluation records, review selected answers against evidence,
   capture a success and an instructive failure, and record the walkthrough.
4. Public case-study website: write the narrative first, then implement responsive pages using
   verified content. Provide meaningful screenshot descriptions and clear technical drill-down.
5. Repository entry points: add concise overview/cross-links and release/evaluation links.
6. Application materials: derive a short resume description, a project paragraph, and
   program-specific emphasis from the same verified facts.

Done means: public overview is understandable without login; three demos are rehearsed;
results link to their actual revision and data context; limitations are visible; links work;
and the author can explain one end-to-end request and the main design tradeoffs.
