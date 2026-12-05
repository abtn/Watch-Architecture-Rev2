# RW4-1B F3 — matched-Thread domain guard specification

**Status:** Proposed review specification, 2026-12-04. The Operator has accepted the separate D4.2 Option A Signal-lock decision, not this F3 specification. F3 design disposition remains subject to independent review and explicit acceptance. This document defines the proposed physical guard and proof obligations; it is not executable DDL, physical-contract acceptance, or implementation authorization.

## 1. Invariant and scope

Once a `matched` SignalDisposition references a Thread, that Thread's `domain` cannot subsequently change.

The guard is deliberately narrow:

- It applies only when `NEW.domain IS DISTINCT FROM OLD.domain`.
- It rejects the change only when a `matched` SignalDisposition references `OLD.id`.
- A no-op/equal assignment succeeds.
- `duplicate` and `deferred` dispositions do not freeze a Thread domain.
- Thread `status` and `title` remain independently mutable under their existing lifecycle contracts.
- The guard does not replace the application-level requirement that Thread.domain equals Team.domain at the serialized matched-disposition commit point.

The proposed trigger is row-level `BEFORE UPDATE OF domain` on `threads`.

## 2. Predicate and SQLSTATE

The logical predicate is:

```sql
IF NEW.domain IS DISTINCT FROM OLD.domain
   AND EXISTS (
       SELECT 1
       FROM <schema>.signal_dispositions AS sd
       WHERE sd.thread_id = OLD.id
         AND sd.disposition = 'matched'
   )
THEN
    RAISE EXCEPTION ...;
END IF;
```

The final function must use the actual schema-qualified relation and column names. It must return `NEW` when the update is permitted.

Rejected changes use SQLSTATE `23514` (`check_violation`) and a stable diagnostic constraint name, proposed as `ck_threads_domain_immutable_after_match`. Tests must assert SQLSTATE and the diagnostic constraint name, not message text alone. No-op assignments must not raise.

## 3. Function and privilege contract

Preferred initial shape, subject to F1's exact runtime grant audit:

- PL/pgSQL trigger function, explicitly declared `VOLATILE`.
- `SECURITY INVOKER` if the actual runtime role has the narrowly required SELECT privilege on SignalDisposition and the grant is acceptable under the completed F1 inventory.
- If direct runtime SELECT is not acceptable, stop and review a narrowly privileged owner-controlled `SECURITY DEFINER` alternative. Do not silently change the existing §13.4 security proposal or grant broad table access.
- Fully schema-qualified references; fixed trusted `search_path` (prefer `pg_catalog`); no dynamic SQL.
- Function owned by the reviewed owner role; revoke PUBLIC EXECUTE in the creation transaction.
- Runtime cannot alter the function, trigger, table ownership, grants, or replication role.
- No caller-settable GUC, session flag, temporary-table bypass, or replication-role bypass.

The exact owner, role memberships, effective SELECT grants, function configuration, and trigger definition must be inspected on the target PostgreSQL version. F1 remains partially delivered/open; this specification does not invent a production runtime identity or grant manifest.

## 4. Concurrency contract

The guard depends on serialization through the Thread row and fresh visibility of the matched disposition after a lock wait.

**Required writer-side lock rule:** every transaction that inserts a `matched` SignalDisposition must first acquire the referenced Thread row using the canonical RW-5 Thread lock mode, `FOR NO KEY UPDATE`, through the same individually sorted Thread-lock protocol/helper used by other canonical writers. Acquire the lock before validating the final Thread identity fields and before inserting the matched disposition; retain it until the transaction commits or rolls back. If one transaction inserts matched dispositions for multiple Threads, acquire all referenced Thread locks individually in ascending Thread ID order before inserting any of those rows. This requirement applies to every matched-disposition writer, not only the currently planned finalizer. The FK's referential-integrity check is not a substitute: PostgreSQL's FK-side `FOR KEY SHARE` lock is compatible with `FOR NO KEY UPDATE`, so the FK alone does not serialize a matched insert against a concurrent Thread-domain update. The Thread row lock plus the trigger's post-wait lookup establishes the intended two-way serialization. Any writer that cannot follow this protocol must remain disabled until separately designed and proven.

### 4.1 Finalizer obtains the Thread lock first

1. Session A acquires the referenced Thread row using `FOR NO KEY UPDATE` through the canonical sorted Thread-lock protocol, before validating or inserting.
2. Session A validates the refreshed Thread and inserts the matched SignalDisposition while retaining the lock.
3. Session A commits.
4. Session B's domain UPDATE, which was waiting for the same Thread row lock, proceeds.
5. Its row trigger performs the matched-disposition lookup and must observe A's committed row under READ COMMITTED.
6. Session B fails with SQLSTATE 23514; the domain remains unchanged.

The trigger function must be explicitly VOLATILE if relying on a fresh SPI snapshot for the post-wait lookup. The target PostgreSQL version and actual isolation level must be recorded in the proof.

### 4.2 Domain updater obtains the Thread lock first

1. Session B acquires the Thread row lock, changes domain, and commits.
2. Session A's finalizer obtains the lock after waiting.
3. The finalizer refreshes its SQLAlchemy identity-map Thread instance after lock acquisition.
4. It revalidates Team ownership, domain, status, and matcher-relevant fields against the refreshed row.
5. If the committed domain no longer matches the receipt/Team decision basis, finalization fails closed.
6. No SignalDisposition, terminal Outcome, terminal Task success, or completion Event is committed.

F3 alone does not provide step 3–6. They are F4 and D4.2 finalizer obligations and must be proven separately.

## 5. Required proof matrix

| Case | Required result |
|---|---|
| Domain changes before a matched reference exists | Allowed, subject to application validation |
| Actual domain change after a matched reference exists | Rejected with SQLSTATE 23514 and stable constraint diagnostic |
| Equal/no-op domain assignment after match | Allowed |
| Thread referenced only by duplicate disposition | Allowed |
| Thread referenced only by deferred disposition | Allowed |
| Thread status update after match | Not rejected by this guard |
| Thread title update after match | Not rejected by this guard |
| Finalizer commits matched row before waiting domain update | Waiting update observes match and rejects |
| Domain update commits before finalizer acquires Thread lock | Finalizer refreshes and rejects stale eligibility; no terminal bundle |
| Actual runtime role attempts unauthorized bypass | Rejected |
| Function owner/search_path/effective grants inspected | Only reviewed minimum authority present |

All concurrency cases require independent sessions against disposable PostgreSQL on the target version. SQLite, mocks, or a single Session are not acceptable substitutes.

For each run, record exact tested SHA, PostgreSQL version, Alembic head, isolation level, session identities, lock acquisition/wait/commit order, observed SQLSTATE/diagnostics, and row/side-effect counts.

## 6. Relationship to adjacent contracts

- **F1:** exact DML/lock sites, effective grants, function ownership, and runtime identity mapping remain partially delivered/open.
- **F2:** the complete supported and external Thread-writer/credential inventory remains OPEN/BLOCKING.
- **F4:** ORM identity-map refresh and stale-state refusal remain open proof obligations.
- **D4.2:** receipt and finalizer must revalidate the accepted Team/domain and stable projection basis under their lock protocol.
- **RW-5:** individually acquire sorted Thread locks using `FOR NO KEY UPDATE`, then sorted Hypothesis locks; a matched-disposition writer must acquire the same Thread lock before insertion and retain it through commit. Do not use set-based ORDER BY ... FOR UPDATE as proof of lock acquisition order. The FK's `FOR KEY SHARE` check does not satisfy this requirement.
- **D4.2 Signal locks:** the separately accepted trailing sorted Signal FOR SHARE extension does not alter RW-5's canonical helper order.

## 7. Acceptance boundary

This specification closes the documentation-level F3 design input only after independent review. It does not close F3 physical proof, F4, F1, F2, RW-5, D4.2 receipt/finalizer proof, or RW4-1 physical-contract acceptance.

No trigger, SQL, migration, grant, ORM, TaskRuntime, runtime, test, database, or disposition-write implementation is authorized by this document. Implementation requires a separate explicit authorization after independent design acceptance.
