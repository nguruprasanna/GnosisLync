# Adding knowledge

There are five ways to add knowledge. All of them create drafts in your Inbox (widgets and the API can also
send straight to review).

## 1. Widgets (Add knowledge)

Pick a kind of knowledge. Each widget asks for what reviewers need:

| Widget | Typical details |
|---|---|
| 📘 Glossary term | Term, meaning, synonyms, example |
| 💡 Banking concept | Concept, definition, related concepts, worked example |
| ⚖️ Business rule | Rule, *when* (condition), *then* (outcome), exceptions, policy reference |
| 🧮 Calculation | Formula, inputs, day count, rounding, worked example |
| 🔀 Process / procedure | Steps, actors/systems, frequency, controls |
| ⚙️ Site configuration rule | Application/table, setting, value, why |
| 🗄️ Table / file and 🏷️ Field / column | Table, data type, allowed values, example |
| 🔗 Data mapping | Source, target, transformation |
| 🏛️ Regulation / requirement | Regulator, reference, applies to |
| 💬 Question & answer | Question and the agreed answer |

Every widget also asks:

* **Where does this apply?** Our installation, a product, or generic banking.
* **Business domains** (Lending, Payments, GL…). Domains decide *which reviewers* may approve it.
* **Financial significance.** None, Low, Medium or High. If a mistake would change amounts or postings, say so:
  Medium and High need qualified reviewers, High needs two.
* **Kind of statement.** Fact, interpretation, implementation specific, or assumption.
* **Sensitivity.** Public, internal, confidential, restricted.

Buttons: **Save to Inbox** (send later, maybe together with other items) or **Send for review** (straight into
a change set).

If an item with the same name and kind already exists, sending it proposes an **update** to the existing item
(a new version) instead of a duplicate. If nothing changed, it is skipped.

## 2. Chat

Write what you know in plain sentences. Each statement becomes a draft:

* `DPD means days past due on the oldest unpaid instalment.` → glossary term
* `Interest is calculated as principal * rate * days / 360.` → calculation
* `Loans above 1,000,000 EUR must be approved by the credit committee.` → business rule
* `Rule: if a repayment date is a holiday, it moves to the next working day.` → business rule
* `Process: freeze postings; run accrual batch; reconcile GL` → process with steps
* `Q: Who approves write-offs? The credit committee.` → question & answer

Ask a question (`What is arrears?`) and the chat answers from the knowledge base, approved items first.
Type `help` for examples. Choose the scope (installation, product or generic) above the chat.

With AI assistance switched on (an administrator setting) the chat is conversational: it understands free text,
asks follow-up questions such as "which day count?", and marks its proposals as *AI inferred*. AI proposals are
always reviewed like everything else.

## 3. Documents

Upload PDF, Word (.docx), Markdown, text, CSV/TSV, HTML or JSON. GnosisLync extracts:

* glossary entries (`Term: meaning` lines, two-column term/definition tables, "X means Y" sentences),
* business rules (must / shall / not permitted / if … then),
* calculations ("calculated as", formulas),
* procedures (numbered steps under a heading such as "Month-end procedure").

Each candidate keeps the **exact passage** it came from, so reviewers can check it. Pick the **licence**
honestly: it records your rights to the document and decides whether AI processing is allowed. Scanned PDFs
without a text layer need OCR first.

After upload click **Review the candidates**. You land in the Inbox filtered to that document.

## 4. Database discovery

Administrators can connect a PostgreSQL database (Database discovery → Connect a database). GnosisLync reads
the schema on its own: tables, views, columns, data types, keys, relationships and comments. It never reads
table data and works in a read-only session. Each table and column becomes a draft. Comments written in the
database become definitions.

Running discovery again proposes only what changed. Pending drafts from an older run are closed as superseded.
Discovered facts are *source metadata*: when sent, plain facts with no financial significance are accepted
automatically (that is the platform's deterministic-verification rule); everything else goes to reviewers.

## 5. API

Everything above is also available through the REST API. See [API access](05-api.md).

Next: [Inbox and review](03-inbox-and-review.md).
