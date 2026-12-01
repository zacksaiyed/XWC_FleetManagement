# Fleet employee advances (POC integration)

Prepared against Fleet commit `444febe` and the installed ERPNext/HRMS v16
versions used by the Elite POC. No ERPNext or HRMS source files are modified.

## Behaviour

| Event | Result |
| --- | --- |
| A Trips fund row has Fund Type Employee Advance and is approved | Native Employee Advance inserted and submitted; status Unpaid |
| Disburse Funds | One linked Draft JE; never auto-submitted, even if the legacy Fleet setting is enabled |
| Accounts submits the JE | Native advance accounting; request paid totals include submitted JEs only |
| Retry approval or disbursement | Existing links reused; no additional financial document |
| Direct Accounts Approval / Accounts Cancel / Make Payment | Blocked for advance rows/requests to prevent overlapping posting paths |
| Return or claim | Native HRMS workflow; no automatic expense claim or fictitious receipts |

Approval needs Expense Approver or System Manager, Requested Payment write,
Trip read, and native Employee Advance create/submit permissions. Disbursement
needs Requested Payment write, Trip read and native Journal Entry create
permissions. Journal submission keeps native accounting permissions. Test with
the intended user roles before UAT; Administrator alone does not establish that
the operational role setup is correct.

Fund rows default to Expense. No existing row or master is automatically
reclassified. On Fixed Expenses, explicitly select Employee Advance for an
accountable advance; Trips copies this classification when generating new
fund rows. Existing pending rows can be classified explicitly on the trip.
The company default Employee Advance account supplies the debit account.
An optional budget expense account is not used as the disbursement debit.

Employee, company, account and currency must agree. This version deliberately
supports **company-currency advances only**. USD advances for a TZS company,
cross-company payments, partial-disbursement scheduling, and changed approved
amounts require a separate reviewed design. They are not guessed or silently
converted. Existing Fleet expense reports are not redesigned here; requested
advance budgets must not be interpreted as actual incurred expenses.

## Data and transactions

- Requested Fund Details: Fund Type, read-only Employee Advance link, existing JE link.
- Employee Advance: read-only Fleet Fund Row, Trip and Requested Payment references.
- Journal Entry: read-only Fleet Fund Row reference.
- Unique source references on advances and journals plus `SELECT ... FOR UPDATE`
  on the source fund row protect concurrent creation.
- Approve and disburse run inside the normal Frappe request transaction. There
  are no explicit commits or ignored permissions in the advance service.
- The approval actor is the signed-in user, not a browser-supplied name.
- Generated debit: company advance account, Employee party, native Employee
  Advance reference, Is Advance Yes. Credit: source bank/cash account. Both
  account currencies and exchange rates match company currency/rate 1.
- The posting date for a new advance or draft JE is the creation date; Accounts
  reviews the JE posting date when recording disbursement.

## Installation on the Mac

1. Back up the site with files and confirm a clean Fleet working tree.
2. Import the supplied Git bundle to a feature branch. This is normal Git
   history, not an exported text patch. Existing commits remain intact.
3. From the Docker Bench directory, run:

   ```bash
   bench --site elite-poc.localhost migrate
   bench --site elite-poc.localhost clear-cache
   ```

4. Restart the existing `bench start` processes and hard-refresh the browser.
   Do not start a second overlapping Bench session.
5. Migration adds source schema fields and creates native custom fields through
   an idempotent after-migrate hook. Fresh installations use the same setup.
   No existing payment is created, submitted, reclassified or cancelled by migration.

The custom fields are created through code in this fork. Do not export every
site customization as a side effect of this change.

## Adopt the existing paid POC advance once

The POC already has FRD0001 / REQP001 / HR-EAD-2026-00001 /
ACC-JV-2026-00001. Do not create a replacement payment. After migration and
verification of these document IDs, an Administrator/System Manager can run:

```bash
bench --site elite-poc.localhost execute vsd_fleet_ms.employee_advances.adopt_existing \
  --kwargs '{"requested_payment_name":"REQP001","fund_row":"FRD0001","employee_advance_name":"HR-EAD-2026-00001","journal_entry_name":"ACC-JV-2026-00001"}'
```

The operation checks the existing submitted native documents, employee,
company, amount, currency, advance account, JE rows and already-linked source
journal. It writes only integration metadata and a Trip comment. It never
changes ledger rows or creates another payment. A repeat is refused as already
adopted. If any guard fails, stop and inspect the actual records; do not bypass
the guard with SQL.

## Tests completed outside Bench

```bash
python -m unittest discover -s tests -p 'test_employee_advances_unit.py' -v
```

23 isolated regression cases passed during preparation. These use an in-memory
test double and exercise the service's creation/retry decisions, mapping,
validation, status totals, cancellation guards and adoption. Python compilation
and JavaScript syntax checks also passed. They do **not** prove migration,
MariaDB lock behaviour, native permissions, GL posting or native cancellation
on the installed site. Those checks remain below.

## Required POC / test-site checks

Use a dedicated test site or clearly documented POC transactions. Keep the
existing paid request intact. Do not run broad Frappe test fixtures on an
unbacked-up business database.

1. Run migration twice; custom fields must not duplicate and existing documents
   must remain unchanged. Inspect the source and native fields.
2. Adopt the existing paid POC payment once. Verify no new advance or JE and
   unchanged GL totals; inspect the saved source links and request status.
3. Create a new pending Trips fund row classified Employee Advance, with an
   active matching employee, company currency and same-company bank account.
4. Approve: exactly one submitted advance, Unpaid, no journal or new GL.
5. Repeat the approval RPC and send two simultaneous approvals for the same
   test row. Exactly one advance must exist. Inspect database source links.
6. Disburse: exactly one Draft JE, correct employee/native advance reference,
   bank, cost center, amount and rate 1. Advance remains Unpaid and the request
   remains Waiting Payment. Repeat/concurrently retry; no duplicate JE.
7. In the test site, enable the legacy auto-submit setting and repeat for a
   new advance row; its journal must still be Draft. Restore the setting.
8. Submit the test JE through the normal UI. Verify docstatus 1, balanced native
   GL, advance paid_amount and Paid status, and correct request totals.
9. Test ordinary expense requests as a regression; test mixed requests. The
   integration summary counts submitted linked JEs, not the historical direct
   GL path. Mixed legacy direct-GL requests require accounts review.
10. Reject invalid company/employee/currency/account, Guest and unauthorized
    user actions. Verify a failed creation leaves neither an orphan advance
    nor an approved source row. Test the actual operational roles.
11. Cancel the submitted test JE through its native UI: native advance becomes
    Unpaid; request returns Waiting Payment. A retry must not silently create
    another journal. Preserve the cancelled journal link for history.
12. Test the cancellation sequence below, including draft deletion. Verify all
    native balances/links after each operation and under concurrent actions.
13. Configure an appropriate expense-claim payable liability account and test
    claim/unused return. The existing parent setting pointing to Allowances
    is unsuitable for that payable role. Do not fabricate receipts or payroll
    recovery policy to finish the example.

## Cancellation and corrections

- An unposted Draft JE can be deleted through the native UI by an authorized
  user. Its source journal link is cleared, and a Trip comment retains its ID.
  Disburse can then create a new draft against the still-unpaid advance.
- A submitted JE must be cancelled through native accounting. Retain the
  cancelled journal and source link; do not delete it or automatically issue
  another payment on retry.
- To abandon that request, cancel all native payment/settlement documents as
  required, cancel the Employee Advance, then reject the fund row. A fresh
  request uses a fresh source row. This version does not automate amendments.
- An active advance cannot be rejected or have approved financial instructions
  silently edited. A trip with active linked documents cannot be cancelled;
  source audit history cannot be deleted.
- Native claims/payments/returns may impose additional cancellation order.
  Respect their validations; do not delete GL entries directly.

## Delivery limits

This is a prepared feature branch pending site migration and the checks above,
not a production release. It does not fix all upstream Fleet guest endpoints,
accounting reports, multi-currency logic, tax/payroll policy or other unrelated
issues. It does not initiate an external bank transfer. The POC backup before
installation is `20261130_193243` (site elite-poc.localhost).

## Save correction after the first POC check

Fund Type on Requested Fund Details no longer uses `fetch_from` on the expense
master. Classification is an explicit row decision; Trips still copies the
master classification when generating new rows in `set_expenses`. This avoids
an expense master resetting the adopted/approved row's classification while a
trip is saved. Manual new rows must explicitly select Employee Advance.

The protection comparison normalizes numeric amount values and empty optional
values. It still blocks actual changes to approved financial instructions and
now identifies the source row and changed fields. A regression case adds a new
pending TZS 100 row beside an adopted TZS 250,000 row without changing the paid
row. Refresh an old Trip form after adopting links; stale forms must not erase
newly persisted links. This correction requires migration to update metadata.

## Cancellation cleanup correction

After native cancellation, Reject records cancelled advance/journal identifiers
in a Trip audit comment and clears their active child-row Link fields. The
cancelled native documents and their Fleet Fund Row references remain intact.
This avoids Frappe's cancelled-Link validation blocking later Trip saves. The
historical fund row cannot be repurposed and its Trip cannot be deleted. A new
request needs a new fund row. No migration is required for this Python-only
correction; restart Bench after importing it.
