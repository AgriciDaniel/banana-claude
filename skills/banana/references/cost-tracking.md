# Prices and the private cost ledger

Prices checked on 2026-12-22 on Google's
[pricing page](https://aistudio.google.com/docs/pricing). The scripts read them from
`models.json`. A price or a catalog date that changes makes older plans invalid.

Contents: [Usual price](#usual-price) · [The ceiling](#the-ceiling) ·
[Search](#search) · [Key, credit, and spend cap](#key-credit-and-spend-cap) ·
[Storage and retention disclosure](#storage-and-retention-disclosure) ·
[Provider-success accounting order](#provider-success-accounting-order) ·
[Ledger commands](#ledger-commands) · [Upgrade a 1.4.1 ledger](#upgrade-a-141-ledger)

## Usual price

US dollars for one picture:

| Model | 512 | 1K | 2K | 4K | 8K |
|---|---:|---:|---:|---:|---:|
| `gemini-nano-banana-3` | | 0.0336 | 0.0504 | 0.113 | 0.3402 |
| `gemini-nano-banana-2.1` | | 0.0336 | 0.0504 | 0.113 | |
| `gemini-3.1-flash-lite-image` | | 0.0336 | | | |
| `gemini-3-pro-image` | | 0.134 | 0.134 | 0.24 | |
| `gemini-3.1-flash-image` | 0.045 | 0.067 | 0.101 | 0.151 | |

This is the picture alone. Google bills by tokens and adds input text, reference
images, text output, and thinking, at these rates per million tokens:

| Model | Input | Text and thinking | Picture output |
|---|---:|---:|---:|
| `gemini-nano-banana-3` | 1.50 | 7.50 | 30.00 |
| `gemini-nano-banana-2.1` | 1.50 | 7.50 | 30.00 |
| `gemini-3.1-flash-lite-image` | 0.25 | 1.50 | 30.00 |
| `gemini-3-pro-image` | 2.00 | 12.00 | 120.00 |
| `gemini-3.1-flash-image` | 0.50 | 3.00 | 60.00 |

A real call therefore costs a little more than the usual price, most of all with
`high` thinking. A plan shows the usual price as `estimated_image_output_usd`, with
`estimate_basis: nominal_one_output`. It is not a limit on the bill: an answer can
hold more than one picture, and `output_count_uncertain` says so.

Google's Batch API costs half. Banana does not submit Batch jobs, so its users do not
get that price. `batch.py` only plans rows and estimates them.

## The ceiling

`cost_ceiling_usd` is the most that one attempt can cost without Search. It counts the
model's full output limit at the picture rate, the highest one, plus the full input
limit. `cost_ceiling_note` says this in the plan. The real cost is normally far below
it. No setting can lower it: Google's image models do not support an output limit from
the client.

A portfolio adds up the ceilings of its items, at most nine attempts.

## Search

Google Search costs $14 per 1,000 queries after 5,000 free ones per month. The free
ones are shared across Gemini 3 and newer models. One request can run several queries,
and each is charged. This comes on top of the ceiling. Google stops at 1,500 requests
per project and day by default.

## Key, credit, and spend cap

- **Key:** use a key made in Google AI Studio. Google refuses old standard keys that
  have no restriction set.
- **Credit:** there is no free tier for image models. The project needs billing. A new
  account usually has to buy prepaid credit first, usually at least $5.
- **Spend cap:** set a monthly cap for the project on the
  [Spend page](https://aistudio.google.com/spend) before the first paid call. Google
  calls it experimental, and about ten minutes of spending can pass before it works.
- **Errors:** Google does not bill a request that ends in an HTTP error. A timeout or a
  lost connection has no such promise. Look at the Spend page first. A charge can take
  up to 24 hours to show there.

The cap, the approval of each plan, and the ledger are three different controls. None
replaces the others.

## Storage and retention disclosure

- Banana sends `store: false` on every request, on all models, unless the user approved
  storage.
- With `store: true`, Google keeps a paid request for 55 days by default. The project
  owner can choose 7, 14, 28, or 55 days. Banana cannot see that setting, so say the
  default and do not claim a shorter time.
- With Search, Google keeps the prompt, context, and output for 30 days. This cannot be
  turned off.

The plan holds the same facts in `provider_storage_warning`,
`provider_storage_retention_default_days`, and `search_provider_retention_days`.

## Provider-success accounting order

Before provider I/O, Banana derives one non-secret, approval-bound
`attempt_sha256` for the exact provider attempt. Once a provider response has
been parsed successfully, Banana records that digest and the actual number of
returned image outputs in the private estimate ledger before publishing image
or sidecar files. This keeps a later artifact-publication failure from silently
omitting a known billable success. The record remains a nominal image-output
estimate and can exclude input, thinking, text, reference, and Search charges.

The digest makes an exact replay idempotent, so replaying the same recorder
operation does not increase totals. If ledger publication completes but final
verification raises, Banana rereads under the held ledger lock and reports
`recorded` only when exactly one entry matches the expected digest and complete
normalized payload.

Ledger failure does not authorize a retry and does not erase the provider
result. Banana's top-level generate and edit results, including
post-provider artifact-error details, expose
`cost_recording_status`, `attempt_sha256`, `cost_log_recorded`, and
`unlogged_billable_attempt`:

These are generation-result fields assembled by the orchestration runtime.
They are not the return-field names of the lower-level `record_generation`
ledger primitive, whose internal `status` and `logged` values are normalized
before the public result is returned.

- `recorded`: the exact record is present, including an idempotent replay or a
  verified reread after a save error; the booleans are `true` and `false`;
- `not_recorded`: valid held-lock reconciliation proved the digest absent; the
  booleans are `false` and `true`;
- `unknown_requires_reconciliation`: presence or absence cannot be proved; both
  booleans are `null`, and no output may describe the attempt as unlogged.

If `KeyboardInterrupt`, `SystemExit`, or another raw process-control exception
lands after provider success while the recorder is returning, Banana performs
one read-only exact-attempt reconciliation under the ledger lock. It then raises
`cost_recording_interrupted_after_provider` from the original interruption with
the tri-state and safe attempt details. It does not insert an absent ledger
entry, publish image artifacts, retry the provider, or allow a second
reconciliation interruption to escape raw.

Reconcile `not_recorded` or `unknown_requires_reconciliation` against the
private ledger and provider billing record without making another generation
request. A provider response that cannot be parsed is a known billable attempt
with `not_recorded`, because the output count required for the ledger is not
available.

## Ledger commands

The scripts are in the scripts folder named in SKILL.md.

    cost_tracker.py estimate --model gemini-nano-banana-3 --resolution 2K --count 3
    cost_tracker.py log --model gemini-nano-banana-3 --resolution 2K \
      --count 1 --label "approved homepage concept"
    cost_tracker.py today
    cost_tracker.py summary
    cost_tracker.py reset

`reset` empties the ledger. It prints a plan and exits 3. After a person has approved
the plan, it writes a backup and then resets.

## Upgrade a 1.4.1 ledger

Version 1.4.1 wrote an unversioned ledger at the same path and stored a short
raw prompt snippet in each entry. Version 3 fails closed on that format during
normal logging and reporting. Migrate it explicitly, never by editing in place:

    cost_tracker.py migrate-v1 --dry-run
    cost_tracker.py migrate-v1

The dry run is read-only. It recognizes only the exact 1.4.1 structure,
validates its counts and finite non-negative costs, prints no raw prompt, and
returns a fingerprint bound to both the source bytes and the complete proposed
schema-1 ledger. The second command prints a plan and exits 3, like `reset`. The
approved run locks and rereads the ledger, rejects a changed
fingerprint, creates an exclusive timestamped byte-for-byte backup under
`$BANANA_HOME/backups`, revalidates the claimed source, and only then installs
the active ledger if the source path is still free. A concurrent legacy write
remains active or in that backup instead of being overwritten. Ordinary typed
failures after claim retain the intended legacy inode, its last known path, and
the separately observed active and backup entries for identity-based recovery.
For a catchable `KeyboardInterrupt` or `SystemExit` before publication, Banana
may atomically publish an independently verified `0600`, single-link copy of the
exact held legacy bytes to a still-free active name while keeping the exact
private backup, then preserves the original interruption. After publication,
it preserves the interruption only when the exact migrated active bytes and
exact legacy backup are both proven. A racer or ambiguous state is never
overwritten and becomes `migration_recovery_failed`.
If an uncatchable termination leaves the active ledger absent beside a strictly
named migration backup, a later load raises
`cost_migration_recovery_required`; it never reports an empty ledger or selects
a backup automatically.
On POSIX, the approved run holds the source and backup parents through
descriptor-relative claim, backup permission change, bounded reread, exclusive
publication, and final verification. It rejects a changed parent identity or a
multiply linked source before redirected writes or chmod. The backup and
directory are private where supported. Ledger and lock reads are bounded to
regular files. Symlinked lock or ledger paths fail closed, and the lock must be
a private, single-link regular file on POSIX systems.

The active migrated ledger preserves validated totals, dates, models,
resolutions, and recorded costs. It does not retain the legacy raw prompt
snippets. Each migrated entry carries an explicit redaction marker instead.
The private backup still contains the original snippets, so retain or remove it
according to the user's data policy only after the migrated ledger is verified.
Migration performs no provider request.

The ledger is stored at $BANANA_HOME/costs.json, defaulting to
~/.banana/costs.json. It uses a stable cross-process lock and atomic replacement
so concurrent completions do not lose entries. Directories are private where
Unix permissions are supported.

Provider interaction IDs remain transient. Cost logging validates an ID only
long enough to compute an optional `interaction_id_sha256` value and never
serializes the raw identifier. Earlier schema-1 ledgers containing a valid raw
`interaction_id` are normalized to the digest in memory. The next locked
summary, today, or successful logging operation atomically rewrites that
canonical form without printing the identifier. An unsafe or ambiguous legacy
identifier fails closed with a generic ledger error.

The ledger fails closed on corrupt or deeply nested JSON, unknown or extra
schema fields, malformed entries, invalid container or count types,
inconsistent entry, daily, or top-level totals, unsafe retained text, and
non-finite or negative costs. It does not overwrite the damaged record. Use the
explicit 1.4.1 migration only when its dry run validates the exact source. Move
any other damaged record aside or repair it deliberately.

Raw prompts are not logged. Use a short non-sensitive label. Image sidecars
store a prompt hash by default and store the raw prompt only after the user
chooses record_prompt. Grounding citations, links, Grounded Result text, and
Search Suggestions are never written to the ledger or sidecars.
