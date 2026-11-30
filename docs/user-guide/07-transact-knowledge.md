# Temenos Transact knowledge

GnosisLync can learn how a Temenos Transact (TAFJ) installation stores its data: which applications exist,
their fields, and where each field sits in the stored record and in the database views. It reads the
installation's own dictionary. It never reads business data.

## Connect the Transact database

1. **Database discovery → Connect a database**: choose the environment and paste a connection URL for a
   **read-only** database user. To use the Transact pages, that user only needs to read the dictionary tables
   (`F_STANDARD_SELECTION`, `F_PGM_FILE`) and the catalogue. It never needs access to tables such as
   `FBNK_ACCOUNT`.
2. GnosisLync recognises a Transact database automatically: it has an `F_STANDARD_SELECTION` table. The
   source is listed with adapter *t24_tafj*. Over the API, set `adapter` to `t24_tafj` or `sql` to choose
   it yourself, and `t24_schema` when the tables are not in `public`.
3. **Record format.** Transact stores each record in the `xmlrecord` column, as **XML** or as **JSON**. Set
   `record_format` (`XML` or `JSON`) when you connect the source. If you leave it out, GnosisLync uses
   **JSON for environments on release R25 or later** and **XML for earlier releases**. If the database column
   looks different from the setting, discovery shows a warning; it never switches format on its own.
   Example: an R25 installation that still stores XML needs `record_format: XML`.

## What a discovery run learns

Without a list of applications, a run covers the **core set**: every application of product **EB** in
`PGM.FILE` that has a dictionary record. GnosisLync finds which field of `PGM.FILE` holds the product by
reading the dictionary itself. To choose applications, list them on the source (`applications`) or use
**Capture application** on the Transact page.

Each run proposes drafts in the Inbox:

| Draft | Key | Scope |
|---|---|---|
| Transact application | `t24:ACCOUNT` | Product knowledge of **this organisation only** |
| Standard (SYS) field | `t24:ACCOUNT>CATEGORY` | Product knowledge of **this organisation only** |
| User-defined field, local reference | `t24:ACCOUNT>MY.LOCAL.FIELD` | Site knowledge of the environment |

A field records its number, standard or user-defined, type (data, I-descriptor, J-descriptor), single,
multi- or sub-valued, local reference position, conversion, display format, related file, and where to find
it:

- **JSON path**: `$."2"` (single value), `$."3"[*]` (multi-value), `$."20"[0][*]` (local reference 1).
- **XML path**: `/row/c2`, `/row/c20[@s="1"]`. The XML layout is not yet confirmed on a real installation
  (marked [VERIFY-T24]).
- **View column**: the column of `V_<TABLE>` that reads the field.

GnosisLync also compares the dictionary with the view and lists every difference: a field missing from the
view, a view column without a dictionary entry, single or multi-value disagreements, and names that do not
match.

These are metadata facts read from the source, so sending them for review verifies them automatically. Run
discovery again at any time: unchanged items are skipped, and changes become update proposals. Capturing
one application never discards pending drafts of another.

## The Transact page

**Capture → Temenos Transact**:

- **Applications** (administrators): pick the Transact database, search for an application and open its
  field grid with JSON paths, view columns and differences. This reads the database live and stores
  nothing. **Capture application** sends its drafts to the Inbox.
- **Explain** a field or application (`t24:ACCOUNT>CATEGORY`): shows everything you can see with that key,
  meaning your organisation's own definition next to shared meaning, rules and mappings. It makes no AI call.
- **Record decoder**: paste a stored record (JSON or XML) to see its fields and values. With a database and
  application selected, field names come from that installation's dictionary. Nothing is stored or logged.
- **Starter knowledge** (Svarm stewards): Svarm's own descriptions of the JSON and XML record formats,
  sent for shared review.

## Client-licensed metadata

Field definitions read from a client's installation derive from that client's Transact licence. They are
recorded under the licence **"Temenos Transact metadata (client-licensed)"**, which does not allow
cross-client reuse by default.

- They stay with the client. **Share with all clients** (in Explain) is refused with `IP_NOT_CLEARED` until
  the licence allows reuse.
- The global licence is the default for every client. A client can have **its own terms** when its licence
  differs: **PUT `/v1/admin/licences/{licence}/tenants/{organisation}`** with `cross_client_reuse`
  (and optionally `disclosure_policy` and `external_llm_allowed`) overrides the global row for that client.
  **DELETE** on the same path restores the default. **PATCH `/v1/admin/licences/{licence}`** changes the
  global row. Every change is recorded in the audit trail with the values before and after.
- Shared copies are proposals: a person reviews them, and they keep evidence of the client they came
  from, so distribution keeps checking that client's licence (see [Distribution](08-distribution.md)).

Legal sign-off for sharing is a decision outside GnosisLync; these switches only record it.
