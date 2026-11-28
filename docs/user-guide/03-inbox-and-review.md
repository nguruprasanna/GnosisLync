# Inbox and review

## Inbox: check before you send

The Inbox lists every draft you and your colleagues captured for the selected organisation (plus shared
drafts, if you are a steward).

* **Tabs** filter by source: widgets, chat, documents, discovery, API.
* **Click a draft** to open it. You see the source passage (for documents) and the full widget. Fix the
  name, definition, kind, domains or significance, then **Save** or **Save & send for review**.
* **Select several** drafts (or *All*) and click **Send selected for review**. Give the change a title that
  helps reviewers. Items are grouped into one change set per organisation (shared items separately).
* **Discard** drafts that are wrong or duplicates. Discarded drafts stay visible under the *Discarded* filter.

Good drafts have a clear name, a definition a newcomer understands, the right domain and an honest
financial significance.

## Review: approving knowledge

The **Review** page lists change sets waiting for review. Open one to see each item with its details,
evidence and earlier decisions.

To decide:

1. Pick the role you act under ("Deciding as"). Your roles decide which domains you can review and up to
   which financial significance.
2. Write a **rationale**. It is required, recorded with your decision and in the audit trail.
3. Choose:
   * **Approve**: the item becomes VERIFIED (HIGH significance: after the second approval).
   * **Approve provisionally**: usable, but flagged until confirmed.
   * **Request changes**: goes back to candidate; the author proposes a corrected version.
   * **Reject**: not accepted.

### Rules the system enforces

| Rule | What you see |
|---|---|
| You cannot review your own proposal | "You proposed this change…" (`SELF_REVIEW_FORBIDDEN`) |
| Your role must cover the item's domain, kind and significance | `REVIEW_AUTHORITY_INSUFFICIENT` |
| HIGH significance needs two different approvers | "Approval recorded (1 of 2)" |
| Several FINANCIAL items cannot be approved in one go | approve them one at a time |
| Service accounts (integrations) can never decide | `HUMAN_REVIEW_REQUIRED` |
| If someone verified a newer version meanwhile, approval is refused | `BASE_VERSION_CHANGED`: propose again |

## Changing approved knowledge

Open the item in the **Knowledge base** and click **Propose a change**. The current version stays in force
until your change is approved; then the old version becomes *superseded*. The full history stays visible.

## Packages

Knowledge stewards bundle verified knowledge into **packages** (per environment, per product, or generic).
Building a package picks the next version number automatically (major for removals or financial changes,
minor for additions, patch for wording). Publishing is a deliberate human step. A published version can be
withdrawn; consumers then fall back to the previous published version.
