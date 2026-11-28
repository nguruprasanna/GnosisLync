# Getting started

GnosisLync is your bank's knowledge base for banking, product and installation knowledge. People add what they
know; specialists approve it; consuming products (RIS Sense, ekSense and others) read only approved knowledge.

## The idea in one picture

```
 Widgets ─┐
 Chat ────┤                 ┌──────────┐   send    ┌──────────┐  approve  ┌───────────┐  publish  ┌──────────┐
 Documents├──▶ drafts ─────▶│  Inbox   │─────────▶ │  Review  │─────────▶ │ Knowledge │─────────▶ │ Packages │
 Database ┤                 └──────────┘           └──────────┘           │   base    │           └──────────┘
 API ─────┘                  you check & fix        specialists decide     └───────────┘           products read
```

1. **Capture** knowledge in whichever way suits you: a guided widget, a chat, a document upload, database
   discovery, or the API.
2. Everything lands in your **Inbox** as a *draft*. Nothing is knowledge yet. Check it, fix it, discard what is
   wrong.
3. **Send** a selection for review. It becomes a *change set*.
4. **Reviewers** with the right role approve or reject each item. You can never approve your own proposal.
   Items with HIGH financial significance need two approvers.
5. Approved items are **VERIFIED** and appear in the **Knowledge base**. Stewards publish them in
   **Packages**, which is what consuming products read.

## Your first ten minutes

1. Sign in with the account your administrator gave you. Change your password: click your name (top right).
2. Check the **Organisation** and **Environment** selectors in the top bar. Knowledge about *your
   installation* is recorded against the selected environment (for example `HQ / T24-PRIMARY / PROD`).
3. Open **Add knowledge**, pick **Glossary term**, enter a term you know well, choose a domain and click
   **Send for review**.
4. Open **Chat** and type: `Arrears means instalments past their due date and still unpaid.`
   The chat confirms the draft it captured. Open **Inbox** to see it.
5. Ask a colleague with a reviewer role to approve your item under **Review**.
6. Find the approved item in the **Knowledge base**.

## Where knowledge applies (scope)

| Scope | Use it for | Example |
|---|---|---|
| 🏦 **Our installation** (site) | How *your* system and bank work | "Field LOCAL.REF 12 holds the branch code at our bank" |
| 📦 **Product** | How a core-banking product behaves in general | "Temenos AA capitalises interest on the capitalisation date" |
| 🌐 **Generic banking** | True for any bank | "Principal outstanding excludes interest and fees" |

Generic and shared product knowledge can only be proposed by people with shared-write permission (stewards).

## Statuses you will see

| Status | Meaning |
|---|---|
| Pending (draft) | In an Inbox; not yet sent |
| Candidate / Observed | Proposed; not yet reviewed |
| Under review | Waiting for reviewers |
| Provisional | Approved for use, flagged as provisional |
| **Verified** | Approved; the current truth |
| Rejected | Not accepted |
| Superseded | Replaced by a newer verified version |

Next: [Adding knowledge](02-adding-knowledge.md).
